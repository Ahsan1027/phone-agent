"""The agent loop for one task on one phone: read the screen, pick a step, do it, check it."""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from typing import Any

from .actions import Action, InvalidAction, Policy, execute, validate
from .device import Device
from .planner import Planner, PlannerError
from .screen import Element, Screen

# Asked before a risky tap. Gets the action and the element, returns True to allow it.
Approver = Callable[[Action, Element], bool]
# Called after every step, so the caller can log it and save the picture.
StepHook = Callable[["Step", tuple[bytes, str] | None], None]

STUCK_AFTER = 3  # the same step on the same screen this many times means the agent is stuck
MAX_PLANNER_ERRORS = 3


@dataclass
class Step:
    number: int
    action: str
    name: str
    args: dict[str, Any]
    reason: str
    outcome: str  # "ok", "no change", "invalid", "denied", "blocked", "planner error"
    detail: str = ""
    package: str = ""
    input_tokens: int = 0
    output_tokens: int = 0
    seconds: float = 0.0

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    def history_line(self) -> str:
        line = f"{self.number}. {self.action} -> {self.outcome}"
        return f"{line}: {self.detail}" if self.detail else line


@dataclass
class Result:
    status: str  # "done", "failed", "stopped", "max_steps", "stuck"
    summary: str
    steps: list[Step] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return self.status == "done"

    @property
    def tokens(self) -> tuple[int, int]:
        return sum(s.input_tokens for s in self.steps), sum(s.output_tokens for s in self.steps)


def deny_all(action: Action, element: Element) -> bool:
    return False


def run_task(
    device: Device,
    task: str,
    planner: Planner,
    policy: Policy | None = None,
    *,
    approve: Approver = deny_all,
    on_step: StepHook | None = None,
    should_stop: Callable[[], bool] = lambda: False,
    settle: float = 0.6,
    vision: bool = False,
) -> Result:
    """Run one task. Device errors (DeviceError) are not caught here: the caller decides to retry."""
    policy = policy or Policy()
    steps: list[Step] = []
    history: list[str] = []
    repeats: dict[tuple[str, str], int] = {}
    planner_errors = 0
    screen: Screen = device.screen()
    # The picture always matches `screen`: it is taken again after every action on the phone,
    # so each logged step carries a picture of its result.
    shot = device.screenshot()

    def record(step: Step, shot: tuple[bytes, str] | None) -> None:
        steps.append(step)
        history.append(step.history_line())
        if on_step:
            on_step(step, shot)

    for number in range(1, policy.max_steps + 1):
        if should_stop():
            return Result("stopped", "stopped by a person", steps)
        started = time.monotonic()

        # Guard rail: if the phone is in an app outside the allowed list, go home first.
        if not policy.package_allowed(screen.package):
            device.key("home")
            time.sleep(settle)
            left = screen.package
            screen, shot = device.screen(), device.screenshot()
            record(
                Step(
                    number,
                    "press_key (key='home')",
                    "press_key",
                    {"key": "home"},
                    "guard rail",
                    "blocked",
                    f"{left} is not an allowed app, went back to the home screen",
                    screen.package,
                    seconds=time.monotonic() - started,
                ),
                shot,
            )
            continue

        png = shot[0] if (vision and shot and shot[1] == "png") else None
        try:
            decision = planner.next_action(task, screen, history, policy, png)
        except PlannerError as exc:
            planner_errors += 1
            record(
                Step(
                    number,
                    "(no step)",
                    "",
                    {},
                    "",
                    "planner error",
                    str(exc),
                    screen.package,
                    seconds=time.monotonic() - started,
                ),
                shot,
            )
            if planner_errors >= MAX_PLANNER_ERRORS:
                return Result("failed", f"the planner failed {planner_errors} times: {exc}", steps)
            continue

        action = decision.action
        reason = str(action.args.get("reason", ""))
        text = action.describe(screen)

        base = {
            "number": number, "action": text, "name": action.name, "args": dict(action.args),
            "reason": reason, "input_tokens": decision.input_tokens, "output_tokens": decision.output_tokens,
        }  # fmt: skip

        def make(
            outcome: str,
            detail: str = "",
            package: str = "",
            base=base,
            started=started,
            current=screen.package,
        ) -> Step:
            return Step(
                **base,
                outcome=outcome,
                detail=detail,
                package=package or current,
                seconds=time.monotonic() - started,
            )

        if action.name == "done":
            success = bool(action.args.get("success"))
            summary = str(action.args.get("summary", "")) or (
                "task finished" if success else "task not finished"
            )
            record(make("ok", summary), shot)
            return Result("done" if success else "failed", summary, steps)

        try:
            validate(action, screen, policy)
        except InvalidAction as exc:
            record(make("invalid", str(exc)), shot)
            continue

        key = (screen.fingerprint(), text)
        repeats[key] = repeats.get(key, 0) + 1
        if repeats[key] >= STUCK_AFTER:
            record(make("no change", "same step on the same screen again"), shot)
            return Result("stuck", f"stuck: repeated '{text}' {STUCK_AFTER} times with no progress", steps)

        risky = policy.needs_approval(action, screen)
        if risky is not None and not approve(action, risky):
            record(make("denied", f'a person did not approve the tap on "{risky.label}"'), shot)
            continue

        try:
            execute(action, screen, device)
        except ValueError as exc:  # the phone can not do this, for example the app is not installed
            record(make("invalid", str(exc)), shot)
            continue
        time.sleep(settle)
        after = device.screen()
        changed = after.fingerprint() != screen.fingerprint()
        notes = []
        if risky is not None:
            notes.append("approved by a person")
        if not changed:
            notes.append("the screen looks the same")
        screen, shot = after, device.screenshot()
        record(make("ok" if changed else "no change", ", ".join(notes), after.package), shot)

    return Result("max_steps", f"not finished after {policy.max_steps} steps", steps)
