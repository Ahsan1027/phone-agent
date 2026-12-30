import pytest
from helpers import ScriptedPlanner, by_label, done

from phone_agent.actions import Action, InvalidAction, Policy, validate
from phone_agent.agent import run_task
from phone_agent.device import DeviceError
from phone_agent.planner import PlannerError
from phone_agent.sim import LAUNCHER, NOTES, SETTINGS, SimDevice

POLICY = Policy(allowed_packages=(NOTES, SETTINGS))
ADD_NOTE = [
    by_label("tap", "Notes"),
    by_label("tap", "New note"),
    by_label("type_text", "Title", text="Groceries", clear_first=False),
    by_label("type_text", "Body", text="Milk and eggs", clear_first=False),
    by_label("tap", "Save"),
    done(summary="note saved"),
]


def run(device, script, policy=POLICY, **kwargs):
    planner = ScriptedPlanner(script)
    return run_task(device, "test task", planner, policy, settle=0, **kwargs), planner


def test_adds_a_note_start_to_finish():
    device = SimDevice()
    result, _ = run(device, ADD_NOTE)
    assert result.status == "done" and result.summary == "note saved"
    assert device.notes == [{"title": "Groceries", "body": "Milk and eggs"}]
    assert [step.outcome for step in result.steps] == ["ok"] * 6
    assert result.tokens == (600, 60)


def test_the_model_sees_the_result_of_each_step():
    _, planner = run(SimDevice(), ADD_NOTE)
    history = planner.calls[2][2]
    assert history == ['1. tap [1] "Notes" -> ok', '2. tap [3] "New note" -> ok']
    assert planner.calls[2][1].package == NOTES


def test_toggle_a_setting():
    device = SimDevice()
    result, _ = run(device, [by_label("tap", "Settings"), by_label("tap", "Dark theme"), done()])
    assert result.ok and device.settings["Dark theme"] is True


def test_done_with_failure_is_reported_as_failed():
    result, _ = run(SimDevice(), [done(success=False, summary="there is no camera app")])
    assert result.status == "failed" and result.summary == "there is no camera app"


def test_unknown_element_is_refused_and_told_to_the_model():
    device = SimDevice()
    result, planner = run(device, [Action("tap", {"element_id": 99}), done()])
    assert result.steps[0].outcome == "invalid"
    assert "no element [99]" in planner.calls[1][2][0]
    assert device.log == []  # nothing was sent to the phone


def test_typing_into_a_button_is_refused():
    screen = SimDevice().screen()
    with pytest.raises(InvalidAction, match="not a text field"):
        validate(Action("type_text", {"element_id": 1, "text": "x"}), screen, POLICY)


def test_opening_an_app_outside_the_list_is_refused():
    device = SimDevice()
    result, _ = run(device, [Action("open_app", {"package": "com.bank.app"}), done()])
    assert result.steps[0].outcome == "invalid" and "not in the allowed list" in result.steps[0].detail
    assert device.app == LAUNCHER


def test_phone_in_a_foreign_app_is_sent_home_first():
    device = SimDevice(app=SETTINGS)
    result, planner = run(device, [done()], policy=Policy(allowed_packages=(NOTES,)))
    assert result.steps[0].outcome == "blocked"
    assert device.app == LAUNCHER
    assert planner.calls[0][1].package == LAUNCHER  # the model only ever saw the home screen


def test_risky_tap_needs_a_person_and_is_denied_by_default():
    device = SimDevice(app=SETTINGS, settings={"Wi-Fi": False, "Bluetooth": True, "Dark theme": True})
    result, _ = run(
        device, [by_label("tap", "Reset all settings"), done(success=False, summary="not approved")]
    )
    assert result.steps[0].outcome == "denied"
    assert device.settings["Dark theme"] is True  # the tap never happened


def test_risky_tap_runs_after_approval():
    device = SimDevice(app=SETTINGS, settings={"Wi-Fi": False, "Bluetooth": True, "Dark theme": True})
    asked = []

    def approve(action, element):
        asked.append(element.label)
        return True

    result, _ = run(device, [by_label("tap", "Reset all settings"), done()], approve=approve)
    assert asked == ["Reset all settings"]
    assert result.ok and device.settings == {"Wi-Fi": True, "Bluetooth": False, "Dark theme": False}


def test_only_whole_words_trigger_an_approval():
    screen = SimDevice().screen()
    notes_icon = next(e for e in screen.elements if e.label == "Notes")
    assert Policy().needs_approval(Action("tap", {"element_id": notes_icon.id}), screen) is None


def test_stuck_when_the_same_step_changes_nothing():
    # Tapping Save with an empty title keeps showing the same screen.
    device = SimDevice(app=NOTES)
    script = [by_label("tap", "New note")] + [by_label("tap", "Save")] * 4
    result, _ = run(device, script)
    assert result.status == "stuck"
    assert device.notes == []


def test_stops_at_the_step_limit():
    device = SimDevice()
    script = [by_label("tap", "Settings"), Action("press_key", {"key": "back"})] * 5
    result, _ = run(device, script, policy=Policy(allowed_packages=(SETTINGS,), max_steps=4))
    assert result.status == "max_steps" and len(result.steps) == 4


def test_a_person_can_stop_the_run():
    flags = iter([False, True])
    result, _ = run(SimDevice(), ADD_NOTE, should_stop=lambda: next(flags))
    assert result.status == "stopped" and len(result.steps) == 1


def test_planner_errors_are_retried_then_fail():
    result, _ = run(SimDevice(), [PlannerError("rate limited"), by_label("tap", "Notes"), done()])
    assert result.ok and result.steps[0].outcome == "planner error"

    result, _ = run(SimDevice(), [PlannerError("down")] * 3)
    assert result.status == "failed" and "3 times" in result.summary


def test_device_errors_are_left_to_the_caller():
    device = SimDevice(fail_next=1)
    with pytest.raises(DeviceError):
        run(device, ADD_NOTE)


def test_every_step_is_reported_with_a_picture():
    seen = []
    run(SimDevice(), ADD_NOTE, on_step=lambda step, shot: seen.append((step.number, shot[1])))
    assert seen == [(n, "svg") for n in range(1, 7)]


def test_scroll_and_clear_first_reach_the_device():
    device = SimDevice(app=NOTES)
    script = [
        by_label("tap", "New note"),
        by_label("type_text", "Title", text="Old", clear_first=False),
        by_label("type_text", "Title", text="New", clear_first=True),
        Action("scroll", {"direction": "down"}),
        by_label("tap", "Save"),
        done(),
    ]
    result, _ = run(device, script)
    assert result.ok and device.notes[0]["title"] == "New"
    assert "swipe" in device.log


def test_the_model_is_told_that_a_person_approved():
    device = SimDevice(app=SETTINGS, settings={"Wi-Fi": False, "Bluetooth": True, "Dark theme": True})
    _, planner = run(device, [by_label("tap", "Reset all settings"), done()], approve=lambda a, e: True)
    assert planner.calls[1][2] == ['1. tap [8] "Reset all settings" -> ok: approved by a person']
    assert any(e.text == "All settings were reset" for e in planner.calls[1][1].elements)


def test_each_step_picture_shows_the_result_of_that_step():
    pictures = []
    run(SimDevice(), ADD_NOTE, on_step=lambda step, shot: pictures.append(shot[0].decode()))
    assert "com.sim.notes" in pictures[0]  # after "tap Notes" the picture already shows the Notes app
    assert "Groceries" in pictures[2]  # after typing the title, the picture shows it


def test_a_row_that_borrows_a_risky_word_also_needs_approval():
    from test_screen_and_device import SAMSUNG_ROW

    from phone_agent.screen import parse_ui_dump

    xml = SAMSUNG_ROW.replace("USB debugging", "Factory data reset")
    screen = parse_ui_dump(xml)
    assert Policy().needs_approval(Action("tap", {"element_id": 1}), screen) is not None


def test_text_the_phone_can_not_type_is_refused_before_it_reaches_the_phone():
    device = SimDevice(app=NOTES)
    script = [
        by_label("tap", "New note"),
        by_label("type_text", "Title", text="128×46", clear_first=False),
        done(),
    ]
    result, planner = run(device, script)
    assert result.steps[1].outcome == "invalid" and "plain ASCII" in result.steps[1].detail
    assert "type 128×46" not in device.log


def test_an_app_that_is_not_installed_is_told_to_the_model_not_retried():
    device = SimDevice()
    policy = Policy(allowed_packages=(NOTES, "com.example.missing"))
    script = [
        Action("open_app", {"package": "com.example.missing"}),
        done(success=False, summary="no such app"),
    ]
    result, planner = run(device, script, policy=policy)
    assert result.steps[0].outcome == "invalid" and "not installed" in result.steps[0].detail
    assert result.status == "failed"
