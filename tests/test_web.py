import time

import pytest
from fastapi.testclient import TestClient
from helpers import ScriptedPlanner, by_label, done

from phone_agent.actions import Policy
from phone_agent.farm import Farm
from phone_agent.sim import NOTES, SETTINGS, SimDevice
from phone_agent.web import create_app


@pytest.fixture
def setup(tmp_path):
    def script():
        return [by_label("tap", "Settings"), by_label("tap", "Dark theme"), done(summary="dark theme is on")]

    devices = [SimDevice(serial="sim-1"), SimDevice(serial="sim-2")]
    farm = Farm(
        devices,
        lambda: ScriptedPlanner(script()),
        Policy(allowed_packages=(NOTES, SETTINGS)),
        tmp_path / "runs",
        settle=0,
    )
    farm.start()
    yield TestClient(create_app(farm)), farm
    farm.close()


def test_page_loads(setup):
    client, _ = setup
    page = client.get("/")
    assert page.status_code == 200 and "phone-agent" in page.text


def test_add_jobs_and_watch_them_finish(setup):
    client, farm = setup
    created = client.post("/api/jobs", json={"task": "turn on dark theme", "copies": 2}).json()
    assert created == {"jobs": ["job-0001", "job-0002"]}
    assert farm.wait(10)
    state = client.get("/api/state").json()
    assert [d["serial"] for d in state["devices"]] == ["sim-1", "sim-2"]
    assert {job["status"] for job in state["jobs"]} == {"done"}
    job = state["jobs"][-1]
    assert job["summary"] == "dark theme is on" and job["step_count"] == 3
    picture = client.get("/runs/" + job["steps"][0]["screenshot"])
    assert picture.status_code == 200 and picture.headers["content-type"].startswith("image/svg+xml")


def test_bad_input_is_rejected(setup):
    client, _ = setup
    assert client.post("/api/jobs", json={"task": "x"}).status_code == 422
    assert client.post("/api/jobs", json={"task": "fine task", "copies": 500}).status_code == 422
    assert client.post("/api/devices/nope/stop").status_code == 404
    assert client.post("/api/jobs/job-0001/approve").status_code == 409
    assert client.post("/api/jobs/job-0001/maybe").status_code == 404


def test_pictures_can_not_escape_the_runs_folder(setup, tmp_path):
    client, _ = setup
    (tmp_path / "secret.png").write_bytes(b"x")
    assert client.get("/runs/..%2F..%2Fsecret.png/x.png").status_code == 404
    assert client.get("/runs/job-0001/steps.jsonl").status_code == 404


def test_stop_button(setup):
    client, farm = setup
    for device in farm.devices.values():
        device.delay = 0.05
    client.post("/api/jobs", json={"task": "turn on dark theme"})
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline and not any(d["status"] == "busy" for d in farm.snapshot()["devices"]):
        time.sleep(0.01)
    busy = next(d["serial"] for d in farm.snapshot()["devices"] if d["status"] == "busy")
    assert client.post(f"/api/devices/{busy}/stop").json() == {"stopped": busy}
    assert farm.wait(10)
    assert farm.job("job-0001").status in ("stopped", "done")


def test_send_a_job_to_one_phone(setup):
    client, farm = setup
    assert client.post("/api/jobs", json={"task": "turn on dark theme", "device": "nope"}).status_code == 404
    client.post("/api/jobs", json={"task": "turn on dark theme", "device": "sim-2"})
    assert farm.wait(10)
    state = client.get("/api/state").json()
    assert state["jobs"][0]["device_name"] == "sim-2"
    assert state["devices"][1]["name"] == "sim-2"


def test_a_phone_keeps_its_last_picture_after_the_job_ends(setup):
    client, farm = setup
    client.post("/api/jobs", json={"task": "turn on dark theme", "device": "sim-1"})
    assert farm.wait(10)
    first, second = client.get("/api/state").json()["devices"]
    assert first["status"] == "idle" and first["screenshot"] == "job-0001/step-003.svg"
    assert second["screenshot"] == ""
