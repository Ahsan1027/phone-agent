import json
import time

from helpers import ScriptedPlanner, by_label, done

from phone_agent.actions import Policy
from phone_agent.farm import Farm
from phone_agent.planner import PlannerFatal
from phone_agent.sim import NOTES, SETTINGS, SimDevice

POLICY = Policy(allowed_packages=(NOTES, SETTINGS))


def note_script():
    return [
        by_label("tap", "Notes"),
        by_label("tap", "New note"),
        by_label("type_text", "Title", text="Groceries", clear_first=False),
        by_label("tap", "Save"),
        done(summary="note saved"),
    ]


def make_farm(tmp_path, devices, script=note_script, **kwargs):
    farm = Farm(devices, lambda: ScriptedPlanner(script()), POLICY, tmp_path / "runs", settle=0, **kwargs)
    farm.start()
    return farm


def test_jobs_are_spread_over_all_phones(tmp_path):
    devices = [SimDevice(serial=f"sim-{i}", delay=0.01) for i in range(3)]
    farm = make_farm(tmp_path, devices)
    jobs = [farm.submit("add a note") for _ in range(6)]
    assert farm.wait(20)
    farm.close()
    assert [job.status for job in jobs] == ["done"] * 6
    assert {job.device for job in jobs} == {"sim-0", "sim-1", "sim-2"}
    assert sum(len(device.notes) for device in devices) == 6


def test_each_step_is_logged_with_a_picture(tmp_path):
    farm = make_farm(tmp_path, [SimDevice()])
    job = farm.submit("add a note")
    assert farm.wait(10)
    farm.close()
    folder = tmp_path / "runs" / job.id
    lines = [json.loads(line) for line in (folder / "steps.jsonl").read_text().splitlines()]
    assert [line["number"] for line in lines] == [1, 2, 3, 4, 5]
    assert lines[0]["action"] == 'tap [1] "Notes"' and lines[0]["device"] == "sim-1"
    assert (folder / "step-001.svg").read_bytes().startswith(b"<svg")
    assert json.loads((folder / "result.json").read_text())["status"] == "done"
    assert (job.input_tokens, job.output_tokens) == (500, 50)


def test_a_device_error_is_retried(tmp_path):
    device = SimDevice(fail_next=2)
    farm = make_farm(tmp_path, [device])
    job = farm.submit("add a note")
    assert farm.wait(10)
    farm.close()
    assert job.status == "done" and job.attempts == 3
    assert [step["outcome"] for step in job.steps[:2]] == ["device error", "device error"]
    assert farm.snapshot()["devices"][0]["errors"] == 2


def test_gives_up_after_the_last_attempt(tmp_path):
    farm = make_farm(tmp_path, [SimDevice(fail_next=99)], max_attempts=2)
    job = farm.submit("add a note")
    assert farm.wait(10)
    farm.close()
    assert job.status == "failed" and job.attempts == 2
    assert "device error after 2 attempts" in job.summary


def test_a_bad_api_key_fails_the_job_without_retries(tmp_path):
    farm = make_farm(tmp_path, [SimDevice()], script=lambda: [PlannerFatal("the Claude API key is missing")])
    job = farm.submit("add a note")
    assert farm.wait(10)
    farm.close()
    assert job.status == "failed" and job.attempts == 1 and "API key" in job.summary


def wait_for(check, seconds=5.0):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if check():
            return True
        time.sleep(0.01)
    return False


def test_risky_tap_waits_for_a_person_then_runs(tmp_path):
    device = SimDevice(app=SETTINGS, settings={"Wi-Fi": False, "Bluetooth": True, "Dark theme": True})
    script = [by_label("tap", "Settings"), by_label("tap", "Reset all settings"), done()]
    farm = make_farm(tmp_path, [device], script=lambda: list(script))
    job = farm.submit("reset the settings")
    assert wait_for(lambda: job.status == "waiting_approval")
    assert job.pending["label"] == "Reset all settings"
    assert device.settings["Dark theme"] is True  # still waiting, nothing tapped
    assert farm.decide(job.id, True)
    assert farm.wait(10)
    farm.close()
    assert job.status == "done" and device.settings["Dark theme"] is False


def test_no_answer_means_no(tmp_path):
    device = SimDevice(app=SETTINGS, settings={"Wi-Fi": False, "Bluetooth": True, "Dark theme": True})
    script = [
        by_label("tap", "Settings"),
        by_label("tap", "Reset all settings"),
        done(success=False, summary="not approved"),
    ]
    farm = make_farm(tmp_path, [device], script=lambda: list(script), approval_timeout=0.05)
    job = farm.submit("reset the settings")
    assert farm.wait(10)
    farm.close()
    assert job.status == "failed" and device.settings["Dark theme"] is True
    assert [step["outcome"] for step in job.steps] == ["ok", "denied", "ok"]


def test_stop_ends_the_running_job_and_the_phone_takes_the_next(tmp_path):
    device = SimDevice(delay=0.05)
    farm = make_farm(tmp_path, [device])
    first = farm.submit("add a note")
    second = farm.submit("add a note")
    assert wait_for(lambda: len(first.steps) >= 1)
    farm.stop_device("sim-1")
    assert farm.wait(20)
    farm.close()
    assert first.status == "stopped"
    assert second.status == "done"


def test_decide_without_a_pending_approval(tmp_path):
    farm = make_farm(tmp_path, [SimDevice()])
    assert farm.decide("job-0001", True) is False
    farm.close()


def test_every_job_starts_from_the_home_screen(tmp_path):
    device = SimDevice(app=SETTINGS)  # the last user left Settings open
    farm = make_farm(tmp_path, [device])
    jobs = [farm.submit("add a note"), farm.submit("add a note")]
    assert farm.wait(10)
    farm.close()
    assert [job.status for job in jobs] == ["done", "done"]
    assert device.log.count("key home") == 2


def test_a_job_can_be_sent_to_one_chosen_phone(tmp_path):
    devices = [SimDevice(serial=f"sim-{i}", delay=0.01) for i in range(3)]
    farm = make_farm(tmp_path, devices)
    jobs = [farm.submit("add a note", device="sim-2") for _ in range(3)]
    assert farm.wait(20)
    farm.close()
    assert [job.device for job in jobs] == ["sim-2"] * 3
    assert [len(device.notes) for device in devices] == [0, 0, 3]
    assert farm.snapshot()["jobs"][0]["device_name"] == "sim-2"


def test_a_chosen_phone_keeps_its_job_through_a_retry(tmp_path):
    devices = [SimDevice(serial="sim-0"), SimDevice(serial="sim-1", fail_next=1)]
    farm = make_farm(tmp_path, devices)
    job = farm.submit("add a note", device="sim-1")
    assert farm.wait(10)
    farm.close()
    assert job.status == "done" and job.attempts == 2 and job.device == "sim-1"
    assert devices[0].notes == []


def test_unknown_phone_is_rejected(tmp_path):
    import pytest

    farm = make_farm(tmp_path, [SimDevice()])
    with pytest.raises(ValueError, match="no such phone"):
        farm.submit("add a note", device="nope")
    farm.close()
