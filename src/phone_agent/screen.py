"""Turn an Android UI dump (uiautomator XML) into a short list the model can read."""

from __future__ import annotations

import hashlib
import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field

_BOUNDS = re.compile(r"\[(-?\d+),(-?\d+)\]\[(-?\d+),(-?\d+)\]")


@dataclass(frozen=True)
class Element:
    """One thing on the screen that has text or can be used."""

    id: int
    cls: str
    text: str
    desc: str
    resource_id: str
    bounds: tuple[int, int, int, int]
    clickable: bool = False
    editable: bool = False
    scrollable: bool = False
    checkable: bool = False
    checked: bool = False
    focused: bool = False

    @property
    def center(self) -> tuple[int, int]:
        x1, y1, x2, y2 = self.bounds
        return (x1 + x2) // 2, (y1 + y2) // 2

    @property
    def label(self) -> str:
        """The best name for this element: its text, else its description, else its id."""
        return self.text or self.desc or self.resource_id.rsplit("/", 1)[-1]

    def describe(self) -> str:
        kind = self.cls.rsplit(".", 1)[-1] or "View"
        parts = [f"[{self.id}] {kind}"]
        if self.text:
            parts.append(f'"{self.text}"')
        if self.desc and self.desc != self.text:
            parts.append(f'desc="{self.desc}"')
        flags = []
        if self.clickable:
            flags.append("clickable")
        if self.editable:
            flags.append("editable")
        if self.scrollable:
            flags.append("scrollable")
        if self.checkable:
            flags.append("checked" if self.checked else "unchecked")
        if self.focused:
            flags.append("focused")
        if flags:
            parts.append("(" + ", ".join(flags) + ")")
        return " ".join(parts)


@dataclass(frozen=True)
class Screen:
    """What is on the phone right now."""

    package: str
    elements: tuple[Element, ...] = field(default_factory=tuple)

    def get(self, element_id: int) -> Element | None:
        for element in self.elements:
            if element.id == element_id:
                return element
        return None

    def as_text(self) -> str:
        lines = [f"App in front: {self.package or 'unknown'}"]
        lines += [element.describe() for element in self.elements]
        if not self.elements:
            lines.append("(nothing readable on this screen)")
        return "\n".join(lines)

    def fingerprint(self) -> str:
        """Same screen content gives the same value. Used to see if an action changed anything."""
        raw = (
            self.package
            + "|"
            + "|".join(f"{e.cls}:{e.text}:{e.desc}:{e.checked}:{e.bounds}" for e in self.elements)
        )
        return hashlib.sha1(raw.encode()).hexdigest()[:12]


def _flag(node: ET.Element, name: str) -> bool:
    return node.get(name, "false") == "true"


def parse_ui_dump(xml: str) -> Screen:
    """Parse the XML that `uiautomator dump` writes.

    Only elements that carry text or can be used are kept, so the list stays small.
    """
    start = xml.find("<?xml")
    if start == -1:
        start = xml.find("<hierarchy")
    if start == -1:
        raise ValueError("not a UI dump: no <hierarchy> found")
    end = xml.rfind("</hierarchy>")
    xml = xml[start : end + len("</hierarchy>")] if end != -1 else xml[start:]
    root = ET.fromstring(xml)

    package = ""
    elements: list[Element] = []
    for node in root.iter("node"):
        if not package:
            package = node.get("package", "")
        match = _BOUNDS.fullmatch(node.get("bounds", ""))
        if not match:
            continue
        x1, y1, x2, y2 = (int(v) for v in match.groups())
        if x2 <= x1 or y2 <= y1:
            continue
        cls = node.get("class", "")
        text = node.get("text", "").strip()
        desc = node.get("content-desc", "").strip()
        clickable = _flag(node, "clickable")
        checkable = _flag(node, "checkable")
        scrollable = _flag(node, "scrollable")
        editable = cls.endswith("EditText")
        if not (text or desc or clickable or checkable or scrollable or editable):
            continue
        if not _flag(node, "enabled") and node.get("enabled") is not None:
            continue
        elements.append(
            Element(
                id=len(elements) + 1,
                cls=cls,
                text=text,
                desc=desc,
                resource_id=node.get("resource-id", ""),
                bounds=(x1, y1, x2, y2),
                clickable=clickable,
                editable=editable,
                scrollable=scrollable,
                checkable=checkable,
                checked=_flag(node, "checked"),
                focused=_flag(node, "focused"),
            )
        )
    return Screen(package=package, elements=tuple(elements))
