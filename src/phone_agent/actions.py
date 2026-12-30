"""The small, fixed set of things the agent may do, and the rules around them."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from .device import KEYCODES, Device
from .screen import Element, Screen

MAX_TEXT = 500


@dataclass(frozen=True)
class Action:
    name: str
    args: dict[str, Any] = field(default_factory=dict)

    def describe(self, screen: Screen | None = None) -> str:
        args = dict(self.args)
        element_id = args.pop("element_id", None)
        target = ""
        if element_id is not None:
            element = screen.get(element_id) if screen else None
            target = f' [{element_id}] "{element.label}"' if element else f" [{element_id}]"
        hidden = ("reason", "summary")  # shown elsewhere in the log
        rest = ", ".join(f"{k}={v!r}" for k, v in args.items() if k not in hidden and v not in ("", None))
        return f"{self.name}{target}" + (f" ({rest})" if rest else "")


class InvalidAction(ValueError):
    """The model asked for something that is not possible or not allowed on this screen."""


@dataclass(frozen=True)
class Policy:
    """Guard rails. The agent works inside these, whatever the task text says."""

    # Apps the agent may work in. Empty means any app. Home screens are always allowed.
    allowed_packages: tuple[str, ...] = ()
    max_steps: int = 25
    # A tap on anything whose label holds one of these words needs a person to approve it.
    confirm_words: tuple[str, ...] = (
        "pay", "buy", "purchase", "order", "delete", "remove", "reset", "erase", "wipe", "format",
        "factory", "uninstall", "revoke", "forget", "unpair", "restart", "reboot", "logout",
        "send", "post", "publish",
    )  # fmt: skip

    def package_allowed(self, package: str) -> bool:
        if not self.allowed_packages or is_home(package):
            return True
        return package in self.allowed_packages

    def needs_approval(self, action: Action, screen: Screen) -> Element | None:
        if action.name != "tap":
            return None
        element = screen.get(action.args.get("element_id", -1))
        if element is None:
            return None
        words = element.label.lower().replace("-", " ").split()
        return element if any(word in words for word in self.confirm_words) else None


def is_home(package: str) -> bool:
    return not package or "launcher" in package or package == "com.android.systemui"


def _reason() -> dict[str, Any]:
    return {"type": "string", "description": "One short sentence: why this step."}


def _tool(name: str, description: str, properties: dict[str, Any]) -> dict[str, Any]:
    properties = {**properties, "reason": _reason()}
    return {
        "name": name,
        "description": description,
        "strict": True,
        "input_schema": {
            "type": "object",
            "properties": properties,
            "required": list(properties),
            "additionalProperties": False,
        },
    }


_ELEMENT = {"type": "integer", "description": "The number in [brackets] of an element on the current screen."}

TOOLS: list[dict[str, Any]] = [
    _tool("tap", "Tap one element on the current screen.", {"element_id": _ELEMENT}),
    _tool(
        "type_text",
        "Tap an editable element to focus it, then type text into it.",
        {
            "element_id": _ELEMENT,
            "text": {"type": "string", "description": "Plain text to type."},
            "clear_first": {"type": "boolean", "description": "Delete the text already in the field first."},
        },
    ),
    _tool(
        "scroll",
        "Scroll the screen to see more content.",
        {"direction": {"type": "string", "enum": ["down", "up"]}},
    ),
    _tool("press_key", "Press a system key.", {"key": {"type": "string", "enum": sorted(KEYCODES)}}),
    _tool(
        "open_app",
        "Open an installed app by its package name. Only use a package you were told is allowed.",
        {"package": {"type": "string"}},
    ),
    _tool(
        "done",
        "Stop. Call this when the task is finished, or when it can not be done.",
        {
            "success": {"type": "boolean"},
            "summary": {"type": "string", "description": "What was done, or why it could not be done."},
        },
    ),
]
TOOL_NAMES = {tool["name"] for tool in TOOLS}


def validate(action: Action, screen: Screen, policy: Policy) -> None:
    """Raise InvalidAction if this action must not run on this screen."""
    args = action.args
    if action.name not in TOOL_NAMES:
        raise InvalidAction(f"unknown action: {action.name}")
    if action.name in ("tap", "type_text"):
        element = screen.get(args.get("element_id", -1))
        if element is None:
            raise InvalidAction(f"there is no element [{args.get('element_id')}] on this screen")
        if action.name == "type_text":
            if not element.editable:
                raise InvalidAction(f"element [{element.id}] is not a text field")
            text = args.get("text", "")
            if not isinstance(text, str) or len(text) > MAX_TEXT:
                raise InvalidAction(f"text must be a string of at most {MAX_TEXT} characters")
            if not text.isascii():
                raise InvalidAction(
                    "text must be plain ASCII letters, digits and symbols (for example use * not ×)"
                )
    elif action.name == "scroll" and args.get("direction") not in ("down", "up"):
        raise InvalidAction("direction must be down or up")
    elif action.name == "press_key" and args.get("key") not in KEYCODES:
        raise InvalidAction(f"key must be one of {sorted(KEYCODES)}")
    elif action.name == "open_app":
        package = str(args.get("package", ""))
        if not package or not policy.package_allowed(package):
            raise InvalidAction(f"app {package!r} is not in the allowed list")


def execute(action: Action, screen: Screen, device: Device) -> None:
    """Run one validated action on the device."""
    args = action.args
    if action.name == "tap":
        device.tap(*screen.get(args["element_id"]).center)
    elif action.name == "type_text":
        element = screen.get(args["element_id"])
        device.tap(*element.center)
        if args.get("clear_first") and element.text:
            device.clear_text(len(element.text))
        device.type_text(args["text"])
    elif action.name == "scroll":
        width, height = device.size()
        top, bottom = int(height * 0.3), int(height * 0.7)
        if args["direction"] == "down":
            device.swipe(width // 2, bottom, width // 2, top)
        else:
            device.swipe(width // 2, top, width // 2, bottom)
    elif action.name == "press_key":
        device.key(args["key"])
    elif action.name == "open_app":
        device.open_app(args["package"])
