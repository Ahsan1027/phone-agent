"""The device layer: how the code reads and touches one Android phone.

`AdbDevice` talks to a real phone or emulator through the `adb` command.
`SimDevice` (in sim.py) has the same methods, so the agent does not care which one it gets.
"""

from __future__ import annotations

import subprocess
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Protocol

from .screen import Screen, parse_ui_dump

KEYCODES = {"back": "KEYCODE_BACK", "home": "KEYCODE_HOME", "enter": "KEYCODE_ENTER"}
_DUMP_PATH = "/sdcard/window_dump.xml"


class DeviceError(RuntimeError):
    """The phone did not answer or a command failed. The job can be tried again."""


class Device(Protocol):
    serial: str
    name: str
    kind: str  # "android" or "simulated"

    def screen(self) -> Screen: ...
    def screenshot(self) -> tuple[bytes, str] | None: ...
    def tap(self, x: int, y: int) -> None: ...
    def type_text(self, text: str) -> None: ...
    def clear_text(self, length: int) -> None: ...
    def swipe(self, x1: int, y1: int, x2: int, y2: int, ms: int = 300) -> None: ...
    def key(self, name: str) -> None: ...
    def open_app(self, package: str) -> None: ...
    def size(self) -> tuple[int, int]: ...


@dataclass(frozen=True)
class Completed:
    returncode: int
    stdout: bytes
    stderr: bytes


Runner = Callable[[Sequence[str], float], Completed]


def _run(args: Sequence[str], timeout: float) -> Completed:
    try:
        done = subprocess.run(list(args), capture_output=True, timeout=timeout, check=False)
    except FileNotFoundError as exc:
        raise DeviceError("adb is not installed or not on PATH") from exc
    except subprocess.TimeoutExpired as exc:
        raise DeviceError(f"adb timed out after {timeout:.0f}s: {' '.join(args[:4])}") from exc
    return Completed(done.returncode, done.stdout, done.stderr)


def shell_quote_for_input(text: str) -> str:
    """Make text safe for `adb shell input text`.

    `input text` reads %s as a space, and the phone's shell would otherwise act on
    characters like & or ;. So spaces become %s and the whole thing is single quoted.
    """
    return "'" + text.replace(" ", "%s").replace("'", "'\\''") + "'"


class AdbDevice:
    """One real Android phone or emulator, driven with adb."""

    kind = "android"

    def __init__(
        self,
        serial: str,
        runner: Runner = _run,
        adb: str = "adb",
        timeout: float = 20.0,
        name: str | None = None,
    ):
        self.serial = serial
        self.name = name or serial  # what people see on the dashboard
        self._runner = runner
        self._adb = adb
        self._timeout = timeout
        self._size: tuple[int, int] | None = None

    def _adb_call(self, *args: str) -> bytes:
        done = self._runner([self._adb, "-s", self.serial, *args], self._timeout)
        if done.returncode != 0:
            message = (done.stderr or done.stdout).decode(errors="replace").strip()
            raise DeviceError(f"{self.serial}: adb {' '.join(args[:3])} failed: {message[:200]}")
        return done.stdout

    def _shell(self, command: str) -> str:
        return self._adb_call("shell", command).decode(errors="replace")

    def screen(self) -> Screen:
        # The dump can fail while the screen is still moving, so try a few times.
        last = ""
        for _ in range(3):
            out = self._shell(f"uiautomator dump {_DUMP_PATH}")
            last = out.strip()
            if "dumped to" in out:
                xml = self._adb_call("exec-out", "cat", _DUMP_PATH).decode(errors="replace")
                try:
                    return parse_ui_dump(xml)
                except (ValueError, SyntaxError) as exc:
                    last = f"bad dump: {exc}"
        raise DeviceError(f"{self.serial}: could not read the screen ({last[:120]})")

    def screenshot(self) -> tuple[bytes, str] | None:
        png = self._adb_call("exec-out", "screencap", "-p")
        if not png.startswith(b"\x89PNG"):
            raise DeviceError(f"{self.serial}: screenshot was not a PNG")
        return png, "png"

    def tap(self, x: int, y: int) -> None:
        self._shell(f"input tap {int(x)} {int(y)}")

    def type_text(self, text: str) -> None:
        if not text:
            return
        if not text.isascii():
            raise DeviceError("adb input text only supports plain ASCII text")
        self._shell(f"input text {shell_quote_for_input(text)}")

    def clear_text(self, length: int) -> None:
        if length <= 0:
            return
        self._shell("input keyevent KEYCODE_MOVE_END")
        remaining = length
        while remaining > 0:
            batch = min(remaining, 40)
            self._shell("input keyevent " + " ".join(["KEYCODE_DEL"] * batch))
            remaining -= batch

    def swipe(self, x1: int, y1: int, x2: int, y2: int, ms: int = 300) -> None:
        self._shell(f"input swipe {int(x1)} {int(y1)} {int(x2)} {int(y2)} {int(ms)}")

    def key(self, name: str) -> None:
        if name not in KEYCODES:
            raise ValueError(f"unknown key: {name}")
        self._shell(f"input keyevent {KEYCODES[name]}")

    def open_app(self, package: str) -> None:
        if not package.replace(".", "").replace("_", "").isalnum():
            raise ValueError(f"not a package name: {package}")
        out = self._shell(f"monkey -p {package} -c android.intent.category.LAUNCHER 1")
        if "No activities found" in out:
            raise ValueError(f"app {package} is not installed on this phone")

    def size(self) -> tuple[int, int]:
        if self._size is None:
            out = self._shell("wm size")
            # "Physical size: 1080x2400", sometimes followed by "Override size: ..."
            last = out.strip().splitlines()[-1] if out.strip() else ""
            try:
                width, height = last.rsplit(":", 1)[-1].strip().split("x")
                self._size = (int(width), int(height))
            except ValueError as exc:
                raise DeviceError(f"{self.serial}: could not read screen size from {out!r}") from exc
        return self._size


def list_adb_devices(runner: Runner = _run, adb: str = "adb") -> list[tuple[str, str]]:
    """Return (serial, state) for each phone adb can see. State "device" means ready."""
    done = runner([adb, "devices"], 10.0)
    if done.returncode != 0:
        raise DeviceError("adb devices failed: " + done.stderr.decode(errors="replace")[:200])
    found = []
    for line in done.stdout.decode(errors="replace").splitlines()[1:]:
        parts = line.split()
        if len(parts) >= 2 and not line.startswith("*"):
            found.append((parts[0], parts[1]))
    return found


def adb_model_name(serial: str, runner: Runner = _run, adb: str = "adb") -> str:
    """A friendly name for a phone: its model plus the last 4 characters of its serial."""
    done = runner([adb, "-s", serial, "shell", "getprop ro.product.model"], 10.0)
    model = done.stdout.decode(errors="replace").strip() if done.returncode == 0 else ""
    return f"{model or 'Android'} ..{serial[-4:]}"
