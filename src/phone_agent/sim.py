"""A simulated phone for tests and for demos without hardware.

It is NOT Android. It is a tiny fake phone with a launcher, a Notes app and a Settings
app. It writes its screen in the same XML format that `uiautomator dump` uses, so the
agent, the workers and the dashboard run the same code path as with a real phone.
"""

from __future__ import annotations

import random
import time
from dataclasses import dataclass, field
from html import escape

from .device import DeviceError
from .screen import Screen, parse_ui_dump

WIDTH, HEIGHT = 1080, 2400
LAUNCHER = "com.sim.launcher"
NOTES = "com.sim.notes"
SETTINGS = "com.sim.settings"


@dataclass
class _Node:
    cls: str
    bounds: tuple[int, int, int, int]
    text: str = ""
    desc: str = ""
    rid: str = ""
    clickable: bool = False
    checkable: bool = False
    checked: bool = False
    focused: bool = False
    action: str = ""  # what a tap on this node does


@dataclass
class SimDevice:
    serial: str = "sim-1"
    delay: float = 0.0  # seconds each command takes, to look like a real phone on the dashboard
    fail_rate: float = 0.0  # chance that reading the screen fails, to show retries
    seed: int | None = None
    kind: str = "simulated"

    app: str = LAUNCHER
    notes: list[dict[str, str]] = field(default_factory=list)
    settings: dict[str, bool] = field(
        default_factory=lambda: {"Wi-Fi": True, "Bluetooth": False, "Dark theme": False}
    )
    fail_next: int = 0  # the next N screen reads fail (used by tests)

    @property
    def name(self) -> str:
        return self.serial

    def __post_init__(self) -> None:
        self._rng = random.Random(self.seed)
        self._editing = False
        self._draft = {"Title": "", "Body": ""}
        self._focus = ""
        self._message = ""
        self.log: list[str] = []

    # ---------- what the phone shows ----------

    def _nodes(self) -> tuple[str, list[_Node]]:
        if self.app == NOTES:
            return NOTES, self._notes_nodes()
        if self.app == SETTINGS:
            return SETTINGS, self._settings_nodes()
        return LAUNCHER, [
            _Node(
                "android.widget.TextView",
                (90, 400, 450, 760),
                text="Notes",
                clickable=True,
                rid=f"{LAUNCHER}:id/icon_notes",
                action="open:notes",
            ),
            _Node(
                "android.widget.TextView",
                (630, 400, 990, 760),
                text="Settings",
                clickable=True,
                rid=f"{LAUNCHER}:id/icon_settings",
                action="open:settings",
            ),
        ]

    def _notes_nodes(self) -> list[_Node]:
        if self._editing:
            nodes = [_Node("android.widget.TextView", (60, 160, 1020, 280), text="New note")]
            y = 340
            for name in ("Title", "Body"):
                height = 160 if name == "Title" else 600
                nodes.append(
                    _Node(
                        "android.widget.EditText",
                        (60, y, 1020, y + height),
                        text=self._draft[name],
                        desc=name,
                        clickable=True,
                        focused=self._focus == name,
                        rid=f"{NOTES}:id/{name.lower()}",
                        action=f"focus:{name}",
                    )
                )
                y += height + 40
            if self._message:
                nodes.append(_Node("android.widget.TextView", (60, y, 1020, y + 100), text=self._message))
            nodes.append(
                _Node(
                    "android.widget.Button",
                    (60, 2100, 500, 2260),
                    text="Cancel",
                    clickable=True,
                    rid=f"{NOTES}:id/cancel",
                    action="notes:cancel",
                )
            )
            nodes.append(
                _Node(
                    "android.widget.Button",
                    (580, 2100, 1020, 2260),
                    text="Save",
                    clickable=True,
                    rid=f"{NOTES}:id/save",
                    action="notes:save",
                )
            )
            return nodes
        nodes = [_Node("android.widget.TextView", (60, 160, 1020, 280), text="Notes")]
        y = 340
        if not self.notes:
            nodes.append(_Node("android.widget.TextView", (60, y, 1020, y + 120), text="No notes yet"))
        for note in self.notes[-8:]:
            nodes.append(_Node("android.widget.TextView", (60, y, 1020, y + 120), text=note["title"]))
            y += 140
        nodes.append(
            _Node(
                "android.widget.Button",
                (300, 2100, 780, 2260),
                text="New note",
                clickable=True,
                rid=f"{NOTES}:id/new_note",
                action="notes:new",
            )
        )
        return nodes

    def _settings_nodes(self) -> list[_Node]:
        nodes = [_Node("android.widget.TextView", (60, 160, 1020, 280), text="Settings")]
        y = 340
        for name, on in self.settings.items():
            nodes.append(_Node("android.widget.TextView", (60, y, 700, y + 140), text=name))
            nodes.append(
                _Node(
                    "android.widget.Switch",
                    (820, y, 1020, y + 140),
                    desc=name,
                    clickable=True,
                    checkable=True,
                    checked=on,
                    rid=f"{SETTINGS}:id/switch",
                    action=f"toggle:{name}",
                )
            )
            y += 180
        if self._message:
            nodes.append(_Node("android.widget.TextView", (60, y, 1020, y + 100), text=self._message))
        nodes.append(
            _Node(
                "android.widget.Button",
                (60, 2100, 1020, 2260),
                text="Reset all settings",
                clickable=True,
                rid=f"{SETTINGS}:id/reset",
                action="settings:reset",
            )
        )
        return nodes

    def dump_xml(self) -> str:
        package, nodes = self._nodes()

        def attrs(node: _Node, index: int) -> str:
            x1, y1, x2, y2 = node.bounds
            flag = lambda value: "true" if value else "false"  # noqa: E731
            return (
                f'index="{index}" text="{escape(node.text, quote=True)}" resource-id="{node.rid}" '
                f'class="{node.cls}" package="{package}" content-desc="{escape(node.desc, quote=True)}" '
                f'checkable="{flag(node.checkable)}" checked="{flag(node.checked)}" '
                f'clickable="{flag(node.clickable)}" enabled="true" focusable="{flag(node.clickable)}" '
                f'focused="{flag(node.focused)}" scrollable="false" long-clickable="false" '
                f'password="false" selected="false" bounds="[{x1},{y1}][{x2},{y2}]"'
            )

        frame = _Node("android.widget.FrameLayout", (0, 0, WIDTH, HEIGHT))
        inner = "".join(f"<node {attrs(node, i)} />" for i, node in enumerate(nodes))
        return (
            "<?xml version='1.0' encoding='UTF-8' standalone='yes' ?>"
            f'<hierarchy rotation="0"><node {attrs(frame, 0)}>{inner}</node></hierarchy>'
        )

    # ---------- the Device methods ----------

    def _work(self) -> None:
        if self.delay:
            time.sleep(self.delay)

    def screen(self) -> Screen:
        self._work()
        if self.fail_next > 0:
            self.fail_next -= 1
            raise DeviceError(f"{self.serial}: device offline (simulated)")
        if self.fail_rate and self._rng.random() < self.fail_rate:
            raise DeviceError(f"{self.serial}: device offline (simulated)")
        return parse_ui_dump(self.dump_xml())

    def screenshot(self) -> tuple[bytes, str] | None:
        """A drawing of the simulated screen (SVG), so every step still has a picture."""
        package, nodes = self._nodes()
        dark = self.settings.get("Dark theme", False)
        bg, fg, box = ("#111827", "#f9fafb", "#374151") if dark else ("#f9fafb", "#111827", "#e5e7eb")
        parts = [
            f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {WIDTH} {HEIGHT}" '
            'font-family="sans-serif">',
            f'<rect width="{WIDTH}" height="{HEIGHT}" fill="{bg}"/>',
            f'<text x="60" y="100" font-size="44" fill="{fg}" opacity="0.6">{escape(package)}</text>',
        ]
        for node in nodes:
            x1, y1, x2, y2 = node.bounds
            label = node.text or node.desc
            if node.cls.endswith("Switch"):
                color = "#16a34a" if node.checked else "#9ca3af"
                parts.append(
                    f'<rect x="{x1}" y="{y1 + 30}" width="{x2 - x1}" height="{y2 - y1 - 60}" '
                    f'rx="40" fill="{color}"/>'
                )
                continue
            if node.clickable or node.cls.endswith("EditText"):
                stroke = "#2563eb" if node.focused else box
                parts.append(
                    f'<rect x="{x1}" y="{y1}" width="{x2 - x1}" height="{y2 - y1}" rx="24" '
                    f'fill="{box}" stroke="{stroke}" stroke-width="6"/>'
                )
            parts.append(
                f'<text x="{x1 + 30}" y="{y1 + 90}" font-size="56" fill="{fg}">{escape(label)}</text>'
            )
        parts.append("</svg>")
        return "".join(parts).encode(), "svg"

    def tap(self, x: int, y: int) -> None:
        self._work()
        self.log.append(f"tap {x} {y}")
        _, nodes = self._nodes()
        for node in reversed(nodes):
            x1, y1, x2, y2 = node.bounds
            if node.action and x1 <= x <= x2 and y1 <= y <= y2:
                self._do(node.action)
                return

    def _do(self, action: str) -> None:
        kind, _, arg = action.partition(":")
        self._message = ""
        if kind == "open":
            self.app = NOTES if arg == "notes" else SETTINGS
            self._editing = False
        elif kind == "focus":
            self._focus = arg
        elif kind == "toggle":
            self.settings[arg] = not self.settings[arg]
        elif action == "settings:reset":
            self.settings = {"Wi-Fi": True, "Bluetooth": False, "Dark theme": False}
            self._message = "All settings were reset"
        elif action == "notes:new":
            self._editing, self._draft, self._focus = True, {"Title": "", "Body": ""}, "Title"
        elif action == "notes:cancel":
            self._editing = False
        elif action == "notes:save":
            if not self._draft["Title"].strip():
                self._message = "Title is required"
                return
            self.notes.append({"title": self._draft["Title"].strip(), "body": self._draft["Body"]})
            self._editing = False

    def type_text(self, text: str) -> None:
        self._work()
        self.log.append(f"type {text}")
        if self.app == NOTES and self._editing and self._focus:
            self._draft[self._focus] += text

    def clear_text(self, length: int) -> None:
        self._work()
        if self.app == NOTES and self._editing and self._focus and length > 0:
            self._draft[self._focus] = self._draft[self._focus][:-length]

    def swipe(self, x1: int, y1: int, x2: int, y2: int, ms: int = 300) -> None:
        self._work()
        self.log.append("swipe")

    def key(self, name: str) -> None:
        self._work()
        self.log.append(f"key {name}")
        self._message = ""
        if name == "home":
            self.app, self._editing = LAUNCHER, False
        elif name == "back":
            if self.app == NOTES and self._editing:
                self._editing = False
            else:
                self.app = LAUNCHER

    def open_app(self, package: str) -> None:
        self._work()
        self.log.append(f"open {package}")
        if package not in (NOTES, SETTINGS, LAUNCHER):
            raise ValueError(f"app {package} is not installed on this phone")
        self.app, self._editing, self._message = package, False, ""

    def size(self) -> tuple[int, int]:
        return WIDTH, HEIGHT
