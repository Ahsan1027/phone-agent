"""Shared test helpers: a planner that follows a fixed script, and a fake adb."""

from __future__ import annotations

from collections.abc import Callable, Sequence

from phone_agent.actions import Action, Policy
from phone_agent.device import Completed
from phone_agent.planner import Decision, PlannerError
from phone_agent.screen import Screen

# A script entry is an Action, an exception to raise, or a function that looks at the
# screen and returns an Action (so a test can find an element by its label).
Entry = Action | Exception | Callable[[Screen], Action]


def by_label(name: str, label: str, **args) -> Callable[[Screen], Action]:
    def pick(screen: Screen) -> Action:
        for element in screen.elements:
            if label in (element.label, element.desc) and (element.clickable or element.editable):
                return Action(name, {"element_id": element.id, **args})
        raise AssertionError(f"no usable element labelled {label!r} in:\n{screen.as_text()}")

    return pick


def done(success: bool = True, summary: str = "finished") -> Action:
    return Action("done", {"success": success, "summary": summary})


class ScriptedPlanner:
    def __init__(self, script: Sequence[Entry], tokens: tuple[int, int] = (100, 10)):
        self.script = list(script)
        self.calls: list[tuple[str, Screen, list[str]]] = []
        self.tokens = tokens

    def next_action(self, task, screen, history, policy: Policy, screenshot=None) -> Decision:
        self.calls.append((task, screen, list(history)))
        if not self.script:
            raise PlannerError("script is empty")
        entry = self.script.pop(0)
        if isinstance(entry, Exception):
            raise entry
        action = entry(screen) if callable(entry) else entry
        return Decision(action, *self.tokens)


class FakeAdb:
    """Stands in for the adb program. Records every command and answers from a table."""

    def __init__(self, answers: dict[str, bytes | tuple[int, bytes]] | None = None):
        self.calls: list[list[str]] = []
        self.answers = answers or {}

    def __call__(self, args: Sequence[str], timeout: float) -> Completed:
        self.calls.append(list(args))
        line = " ".join(args)
        for needle, answer in self.answers.items():
            if needle in line:
                if isinstance(answer, tuple):
                    return Completed(answer[0], b"", answer[1])
                return Completed(0, answer, b"")
        return Completed(0, b"", b"")

    def shell_commands(self) -> list[str]:
        return [call[-1] for call in self.calls if "shell" in call]


# A real-format dump, like `uiautomator dump` writes on an Android phone (Settings screen).
ANDROID_DUMP = (
    "<?xml version='1.0' encoding='UTF-8' standalone='yes' ?>"
    '<hierarchy rotation="0">'
    '<node index="0" text="" resource-id="" class="android.widget.FrameLayout" package="com.android.settings" '
    'content-desc="" checkable="false" checked="false" clickable="false" enabled="true" focusable="false" '
    'focused="false" scrollable="false" long-clickable="false" password="false" selected="false" '
    'bounds="[0,0][1080,2400]">'
    '<node index="0" text="" resource-id="com.android.settings:id/recycler_view" '
    'class="androidx.recyclerview.widget.RecyclerView" package="com.android.settings" content-desc="" '
    'checkable="false" checked="false" clickable="false" enabled="true" focusable="true" focused="false" '
    'scrollable="true" long-clickable="false" password="false" selected="false" bounds="[0,210][1080,2337]">'
    '<node index="0" text="Network &amp; internet" resource-id="android:id/title" '
    'class="android.widget.TextView" package="com.android.settings" content-desc="" checkable="false" '
    'checked="false" clickable="true" enabled="true" focusable="true" focused="false" scrollable="false" '
    'long-clickable="false" password="false" selected="false" bounds="[189,263][1017,337]" />'
    '<node index="1" text="" resource-id="android:id/switch_widget" class="android.widget.Switch" '
    'package="com.android.settings" content-desc="Dark theme" checkable="true" checked="true" '
    'clickable="true" enabled="true" focusable="true" focused="false" scrollable="false" '
    'long-clickable="false" password="false" selected="false" bounds="[891,600][1038,726]" />'
    '<node index="2" text="Search settings" resource-id="com.android.settings:id/search" '
    'class="android.widget.EditText" package="com.android.settings" content-desc="" checkable="false" '
    'checked="false" clickable="true" enabled="true" focusable="true" focused="true" scrollable="false" '
    'long-clickable="false" password="false" selected="false" bounds="[42,800][1038,926]" />'
    '<node index="3" text="Greyed out" resource-id="" class="android.widget.Button" '
    'package="com.android.settings" content-desc="" checkable="false" checked="false" clickable="true" '
    'enabled="false" focusable="true" focused="false" scrollable="false" long-clickable="false" '
    'password="false" selected="false" bounds="[42,1000][1038,1126]" />'
    '<node index="4" text="" resource-id="" class="android.view.View" package="com.android.settings" '
    'content-desc="" checkable="false" checked="false" clickable="false" enabled="true" focusable="false" '
    'focused="false" scrollable="false" long-clickable="false" password="false" selected="false" '
    'bounds="[0,0][0,0]" />'
    "</node></node></hierarchy>"
)
