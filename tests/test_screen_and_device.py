import pytest
from helpers import ANDROID_DUMP, FakeAdb

from phone_agent.device import AdbDevice, DeviceError, list_adb_devices, shell_quote_for_input
from phone_agent.screen import parse_ui_dump


def test_parse_keeps_only_useful_elements():
    screen = parse_ui_dump(ANDROID_DUMP)
    assert screen.package == "com.android.settings"
    labels = [element.label for element in screen.elements]
    # The plain frame, the disabled button and the zero-size view are dropped.
    assert labels == ["recycler_view", "Network & internet", "Dark theme", "Search settings"]


def test_parse_reads_flags_and_center():
    screen = parse_ui_dump(ANDROID_DUMP)
    scroller, title, switch, search = screen.elements
    assert scroller.scrollable and not scroller.clickable
    assert title.clickable and title.center == (603, 300)
    assert switch.checkable and switch.checked and switch.desc == "Dark theme"
    assert search.editable and search.focused
    assert [element.id for element in screen.elements] == [1, 2, 3, 4]


def test_screen_text_is_short_and_numbered():
    text = parse_ui_dump(ANDROID_DUMP).as_text()
    assert text.splitlines()[0] == "App in front: com.android.settings"
    assert '[2] TextView "Network & internet" (clickable)' in text
    assert '[3] Switch desc="Dark theme" (clickable, checked)' in text
    assert '[4] EditText "Search settings" (clickable, editable, focused)' in text


def test_parse_ignores_text_after_the_xml():
    screen = parse_ui_dump(ANDROID_DUMP + "UI hierchary dumped to: /dev/tty")
    assert len(screen.elements) == 4


def test_parse_rejects_non_xml():
    with pytest.raises(ValueError):
        parse_ui_dump("ERROR: could not get idle state.")


def test_fingerprint_changes_when_a_switch_changes():
    before = parse_ui_dump(ANDROID_DUMP)
    after = parse_ui_dump(ANDROID_DUMP.replace('checked="true"', 'checked="false"'))
    assert before.fingerprint() != after.fingerprint()
    assert before.fingerprint() == parse_ui_dump(ANDROID_DUMP).fingerprint()


def test_quote_for_input_text():
    assert shell_quote_for_input("Milk and eggs") == "'Milk%sand%seggs'"
    assert shell_quote_for_input("it's; rm -rf /") == "'it'\\''s;%srm%s-rf%s/'"


def test_adb_commands_for_each_action():
    adb = FakeAdb()
    device = AdbDevice("emulator-5554", runner=adb)
    device.tap(540, 1200)
    device.type_text("Milk and eggs")
    device.key("back")
    device.swipe(540, 1680, 540, 720)
    device.open_app("com.android.settings")
    device.clear_text(3)
    assert all(call[:3] == ["adb", "-s", "emulator-5554"] for call in adb.calls)
    assert adb.shell_commands() == [
        "input tap 540 1200",
        "input text 'Milk%sand%seggs'",
        "input keyevent KEYCODE_BACK",
        "input swipe 540 1680 540 720 300",
        "monkey -p com.android.settings -c android.intent.category.LAUNCHER 1",
        "input keyevent KEYCODE_MOVE_END",
        "input keyevent KEYCODE_DEL KEYCODE_DEL KEYCODE_DEL",
    ]


def test_adb_reads_the_screen_from_a_dump():
    adb = FakeAdb(
        {
            "uiautomator dump": b"UI hierchary dumped to: /sdcard/window_dump.xml\n",
            "cat /sdcard/window_dump.xml": ANDROID_DUMP.encode(),
        }
    )
    screen = AdbDevice("abc", runner=adb).screen()
    assert screen.package == "com.android.settings"
    assert len(screen.elements) == 4


def test_adb_screen_gives_up_after_three_bad_dumps():
    adb = FakeAdb({"uiautomator dump": b"ERROR: could not get idle state.\n"})
    with pytest.raises(DeviceError, match="could not read the screen"):
        AdbDevice("abc", runner=adb).screen()
    assert len(adb.calls) == 3


def test_adb_failure_becomes_device_error():
    adb = FakeAdb({"input tap": (1, b"error: device offline")})
    with pytest.raises(DeviceError, match="device offline"):
        AdbDevice("abc", runner=adb).tap(1, 1)


def test_adb_rejects_bad_input():
    device = AdbDevice("abc", runner=FakeAdb())
    with pytest.raises(ValueError):
        device.open_app("com.x; reboot")
    with pytest.raises(ValueError):
        device.key("power")
    with pytest.raises(DeviceError, match="ASCII"):
        device.type_text("چائے")


def test_adb_screen_size_and_screenshot():
    adb = FakeAdb({"wm size": b"Physical size: 1080x2400\n", "screencap": b"\x89PNG\r\n\x1a\nrest"})
    device = AdbDevice("abc", runner=adb)
    assert device.size() == (1080, 2400)
    assert device.screenshot() == (b"\x89PNG\r\n\x1a\nrest", "png")


def test_list_devices():
    out = b"List of devices attached\nemulator-5554\tdevice\nR58M123\tunauthorized\n\n"
    assert list_adb_devices(FakeAdb({"devices": out})) == [
        ("emulator-5554", "device"),
        ("R58M123", "unauthorized"),
    ]


SAMSUNG_ROW = (
    '<hierarchy rotation="0"><node index="0" text="" resource-id="" class="android.widget.FrameLayout" '
    'package="com.android.settings" content-desc="" checkable="false" checked="false" clickable="false" '
    'enabled="true" scrollable="false" focused="false" bounds="[0,0][1080,2340]">'
    '<node index="0" text="" resource-id="" class="android.widget.LinearLayout" '
    'package="com.android.settings" '
    'content-desc="" checkable="false" checked="false" clickable="true" enabled="true" scrollable="false" '
    'focused="false" bounds="[0,300][1080,480]">'
    '<node index="0" text="USB debugging" resource-id="android:id/title" class="android.widget.TextView" '
    'package="com.android.settings" content-desc="" checkable="false" checked="false" clickable="false" '
    'enabled="true" scrollable="false" focused="false" bounds="[60,320][800,380]" />'
    '<node index="1" text="Debug mode when USB is connected" resource-id="android:id/summary" '
    'class="android.widget.TextView" package="com.android.settings" content-desc="" checkable="false" '
    'checked="false" clickable="false" enabled="true" scrollable="false" focused="false" '
    'bounds="[60,390][800,450]" />'
    '<node index="2" text="" resource-id="android:id/switch_widget" class="android.widget.Switch" '
    'package="com.android.settings" content-desc="" checkable="true" checked="true" clickable="true" '
    'enabled="true" scrollable="false" focused="false" bounds="[880,340][1040,440]" />'
    "</node>"
    '<node index="1" text="Reset options" resource-id="" class="android.widget.TextView" '
    'package="com.android.settings" content-desc="" checkable="false" checked="false" clickable="false" '
    'enabled="true" scrollable="false" focused="false" bounds="[60,600][800,660]" />'
    "</node></hierarchy>"
)


def test_rows_and_switches_without_words_borrow_them():
    screen = parse_ui_dump(SAMSUNG_ROW)
    assert screen.as_text().splitlines()[1:] == [
        '[1] LinearLayout "USB debugging - Debug mode when USB is connected" (clickable)',
        '[2] Switch "USB debugging - Debug mode when USB is connected" (clickable, checked)',
        '[3] TextView "Reset options"',
    ]
    assert screen.get(2).label.startswith("USB debugging")


def test_phone_name_is_model_plus_end_of_serial():
    from phone_agent.device import adb_model_name

    assert (
        adb_model_name("R58M12345678", FakeAdb({"getprop ro.product.model": b"SM-S938B\n"}))
        == "SM-S938B ..5678"
    )
    assert AdbDevice("abc", runner=FakeAdb()).name == "abc"
