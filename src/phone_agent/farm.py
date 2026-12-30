"""The control layer: one queue of jobs, one worker per phone, retries, logs, approvals, stop."""

from __future__ import annotations

import json
import queue
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .actions import Action, Policy
from .agent import Result, Step, run_task
from .device import Device, DeviceError
from .planner import Planner, PlannerFatal
from .screen import Element

FINAL = {"done", "failed", "stopped", "max_steps", "stuck"}


@dataclass
class Job:
    id: str
    task: str
    status: str = "queued"  # queued, running, waiting_approval, or one of FINAL
    device: str = ""
    target: str = ""  # serial of the one phone that must run this job; empty means any free phone
    attempts: int = 0
    summary: str = ""
    steps: list[dict[str, Any]] = field(default_factory=list)
    pending: dict[str, Any] | None = None  # the risky tap that waits for a person
    input_tokens: int = 0
    output_tokens: int = 0
    created: float = field(default_factory=time.time)
    finished: float | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id, "task": self.task, "status": self.status, "device": self.device,
            "target": self.target, "attempts": self.attempts, "summary": self.summary,
            "steps": self.steps[-40:],
            "step_count": len(self.steps), "pending": self.pending,
            "input_tokens": self.input_tokens, "output_tokens": self.output_tokens,
            "created": self.created, "finished": self.finished,
        }  # fmt: skip


class Farm:
    """Runs jobs on a set of phones. Each phone has its own worker thread and does one job at a time."""

    def __init__(
        self,
        devices: list[Device],
        planner_factory: Callable[[], Planner],
        policy: Policy | None = None,
        runs_dir: str | Path = "runs",
        *,
        max_attempts: int = 3,
        approval_timeout: float = 120.0,
        settle: float = 0.6,
        vision: bool = False,
    ):
        self.devices = {device.serial: device for device in devices}
        self.policy = policy or Policy()
        self.runs_dir = Path(runs_dir)
        self.max_attempts = max_attempts
        self.approval_timeout = approval_timeout
        self._planner_factory = planner_factory
        self._settle = settle
        self._vision = vision
        self._queue: queue.Queue[Job] = queue.Queue()  # jobs for any free phone
        self._own = {serial: queue.Queue() for serial in self.devices}  # jobs for one chosen phone
        self._jobs: dict[str, Job] = {}
        self._lock = threading.Lock()
        self._counter = 0
        self._closing = threading.Event()
        self._stop = {serial: threading.Event() for serial in self.devices}
        self._decisions: dict[str, tuple[threading.Event, list[bool]]] = {}
        self._state = {
            serial: {"status": "idle", "job": "", "errors": 0, "screenshot": ""} for serial in self.devices
        }
        self._threads: list[threading.Thread] = []

    # ---------- public ----------

    def start(self) -> None:
        if self._threads:
            return
        for serial in self.devices:
            thread = threading.Thread(
                target=self._worker, args=(serial,), name=f"phone-{serial}", daemon=True
            )
            thread.start()
            self._threads.append(thread)

    def close(self) -> None:
        self._closing.set()
        for event in self._stop.values():
            event.set()
        for thread in self._threads:
            thread.join(timeout=5)

    def submit(self, task: str, device: str | None = None) -> Job:
        """Add a job. With `device` (a serial) only that phone runs it, else any free phone does."""
        task = task.strip()
        if not task:
            raise ValueError("task is empty")
        if device and device not in self.devices:
            raise ValueError(f"no such phone: {device}")
        with self._lock:
            self._counter += 1
            job = Job(id=f"job-{self._counter:04d}", task=task, target=device or "")
            self._jobs[job.id] = job
        self._enqueue(job)
        return job

    def _enqueue(self, job: Job) -> None:
        (self._own[job.target] if job.target else self._queue).put(job)

    def stop_device(self, serial: str) -> None:
        """Stop the job that is running on this phone. The phone then takes the next job."""
        self._stop[serial].set()
        with self._lock:
            waiting = [job_id for job_id, job in self._jobs.items() if job.device == serial and job.pending]
        for job_id in waiting:
            self.decide(job_id, False)

    def decide(self, job_id: str, approved: bool) -> bool:
        """A person answers a pending approval. Returns False if nothing was waiting."""
        entry = self._decisions.get(job_id)
        if entry is None:
            return False
        event, answer = entry
        answer.append(approved)
        event.set()
        return True

    def job(self, job_id: str) -> Job | None:
        return self._jobs.get(job_id)

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            jobs = [job.to_dict() for job in self._jobs.values()]
            devices = [
                {
                    "serial": serial,
                    "name": self.devices[serial].name,
                    "kind": self.devices[serial].kind,
                    **state,
                }
                for serial, state in self._state.items()
            ]
        for job in jobs:
            job["device_name"] = self.devices[job["device"]].name if job["device"] else ""
        queued = self._queue.qsize() + sum(own.qsize() for own in self._own.values())
        return {"devices": devices, "jobs": jobs[::-1], "queued": queued}

    def wait(self, timeout: float = 60.0) -> bool:
        """Block until every job has a final status. Returns False on timeout."""
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            with self._lock:
                if all(job.status in FINAL for job in self._jobs.values()):
                    return True
            time.sleep(0.02)
        return False

    # ---------- workers ----------

    def _worker(self, serial: str) -> None:
        device = self.devices[serial]
        while not self._closing.is_set():
            try:
                job = self._own[serial].get_nowait()  # jobs sent to this phone come first
            except queue.Empty:
                try:
                    job = self._queue.get(timeout=0.1)
                except queue.Empty:
                    continue
            self._stop[serial].clear()
            self._run(job, device)

    def _run(self, job: Job, device: Device) -> None:
        serial = device.serial
        with self._lock:
            job.status, job.device = "running", serial
            job.attempts += 1
            self._state[serial].update(status="busy", job=job.id)
        folder = self.runs_dir / job.id
        folder.mkdir(parents=True, exist_ok=True)
        offset = len(job.steps)

        def on_step(step: Step, shot: tuple[bytes, str] | None) -> None:
            entry = step.to_dict()
            entry["number"] = offset + step.number
            entry["attempt"] = job.attempts
            entry["device"] = serial
            if shot:
                name = f"step-{entry['number']:03d}.{shot[1]}"
                (folder / name).write_bytes(shot[0])
                entry["screenshot"] = f"{job.id}/{name}"
            with (folder / "steps.jsonl").open("a") as log:
                log.write(json.dumps(entry) + "\n")
            with self._lock:
                job.steps.append(entry)
                if "screenshot" in entry:
                    self._state[serial]["screenshot"] = entry["screenshot"]  # stays after the job ends
                job.input_tokens += step.input_tokens
                job.output_tokens += step.output_tokens

        def approve(action: Action, element: Element) -> bool:
            event, answer = threading.Event(), []
            self._decisions[job.id] = (event, answer)
            with self._lock:
                job.status = "waiting_approval"
                job.pending = {"action": f'{action.name} "{element.label}"', "label": element.label}
            event.wait(self.approval_timeout)
            self._decisions.pop(job.id, None)
            with self._lock:
                job.status, job.pending = "running", None
            return bool(answer and answer[0])

        try:
            # Every job starts from the home screen, whatever the last job left open.
            device.key("home")
            result = run_task(
                device, job.task, self._planner_factory(), self.policy,
                approve=approve, on_step=on_step, should_stop=self._stop[serial].is_set,
                settle=self._settle, vision=self._vision,
            )  # fmt: skip
        except DeviceError as exc:
            self._device_failed(job, serial, str(exc))
            return
        except PlannerFatal as exc:
            result = Result("failed", str(exc))
        except Exception as exc:  # a bug in one job must not kill the worker for this phone
            result = Result("failed", f"unexpected error: {type(exc).__name__}: {exc}")
        self._finish(job, serial, result.status, result.summary)

    def _device_failed(self, job: Job, serial: str, message: str) -> None:
        with self._lock:
            self._state[serial]["errors"] += 1
            retry = job.attempts < self.max_attempts
            job.steps.append({
                "number": len(job.steps) + 1, "action": "(device error)", "outcome": "device error",
                "detail": message + (" - will try again" if retry else ""), "device": serial,
                "attempt": job.attempts,
            })  # fmt: skip
        if retry:
            with self._lock:
                job.status = "queued"
                self._state[serial].update(status="idle", job="")
            time.sleep(min(0.2 * job.attempts, 2.0))
            self._enqueue(job)  # any free phone may pick it up, unless the job names one phone
        else:
            self._finish(job, serial, "failed", f"device error after {job.attempts} attempts: {message}")

    def _finish(self, job: Job, serial: str, status: str, summary: str) -> None:
        with self._lock:
            job.status, job.summary, job.finished = status, summary, time.time()
            self._state[serial].update(status="idle", job="")
        (self.runs_dir / job.id / "result.json").write_text(json.dumps(job.to_dict(), indent=2))
