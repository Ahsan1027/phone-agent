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
    hint: str = ""  # words borrowed from inside the element or from its row, when it has none

    @property
    def center(self) -> tuple[int, int]:
        x1, y1, x2, y2 = self.bounds
        return (x1 + x2) // 2, (y1 + y2) // 2

    @property
    def label(self) -> str:
        """The best name for this element: its text, else its description, else its id."""
        return self.text or self.desc or self.hint or self.resource_id.rsplit("/", 1)[-1]

    def describe(self) -> str:
        kind = self.cls.rsplit(".", 1)[-1] or "View"
        parts = [f"[{self.id}] {kind}"]
        if self.text or self.hint:
            parts.append(f'"{self.text or self.hint}"')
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
            + "|".join(f"{e.cls}:{e.text}:{e.desc}:{e.hint}:{e.checked}:{e.bounds}" for e in self.elements)
        )
        return hashlib.sha1(raw.encode()).hexdigest()[:12]


def _flag(node: ET.Element, name: str) -> bool:
    return node.get(name, "false") == "true"


def _inner_texts(node: ET.Element, limit: int = 2) -> list[str]:
    """The first few texts found inside a node, in screen order."""
    found: list[str] = []
    for child in node.iter("node"):
        if child is node:
            continue
        value = (child.get("text", "") or child.get("content-desc", "")).strip()
        if value and value not in found:
            found.append(value)
            if len(found) == limit:
                break
    return found


def parse_ui_dump(xml: str) -> Screen:
    """Parse the XML that `uiautomator dump` writes.

    Only elements that carry text or can be used are kept, so the list stays small.
    On real phones a row is often a clickable box with the words in child nodes, and a
    switch often has no words of its own. So a box with no label borrows the words inside
    it, a switch borrows the words of its row, and those child texts are not listed twice.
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

    def walk(node: ET.Element, row: str, covered: frozenset[str]) -> None:
        nonlocal package
        if not package:
            package = node.get("package", "")
        cls = node.get("class", "")
        text = node.get("text", "").strip()
        desc = node.get("content-desc", "").strip()
        clickable = _flag(node, "clickable")
        checkable = _flag(node, "checkable")
        scrollable = _flag(node, "scrollable")
        editable = cls.endswith("EditText")
        usable = clickable or checkable or scrollable or editable

        hint = ""
        child_row, child_covered = row, covered
        if (clickable or checkable) and not (text or desc):
            inner = _inner_texts(node)
            if inner:
                hint = " - ".join(inner)
                child_row, child_covered = hint, covered | frozenset(inner)
            else:
                hint = row
        elif clickable and (text or desc):
            child_row = text or desc

        match = _BOUNDS.fullmatch(node.get("bounds", ""))
        visible = False
        if match:
            x1, y1, x2, y2 = (int(v) for v in match.groups())
            visible = x2 > x1 and y2 > y1
        enabled = node.get("enabled") is None or _flag(node, "enabled")
        repeated = not usable and (text or desc) in covered
        if visible and enabled and not repeated and (text or desc or usable):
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
                    hint=hint,
                )
            )
        for child in node:
            if child.tag == "node":
                walk(child, child_row, child_covered)

    for top in root:
        if top.tag == "node":
            walk(top, "", frozenset())
    return Screen(package=package, elements=tuple(elements))
