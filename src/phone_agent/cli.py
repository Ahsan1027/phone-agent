"""Command line: list phones, run one task, or start the dashboard."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from dotenv import load_dotenv

from .actions import Action, Policy
from .agent import Step, run_task
from .device import AdbDevice, Device, DeviceError, adb_model_name, list_adb_devices
from .screen import Element
from .sim import NOTES, SETTINGS, SimDevice

SIM_APPS = (NOTES, SETTINGS)


def _policy(args: argparse.Namespace, simulated: bool) -> Policy:
    allowed = tuple(args.allow or ()) or (SIM_APPS if simulated else ())
    return Policy(allowed_packages=allowed, max_steps=args.max_steps)


def _ask(action: Action, element: Element) -> bool:
    if not sys.stdin.isatty():
        return False
    answer = input(f'  Approve tap on "{element.label}"? [y/N] ')
    return answer.strip().lower() in ("y", "yes")


def _print_step(step: Step, shot: tuple[bytes, str] | None) -> None:
    detail = f": {step.detail}" if step.detail else ""
    print(f"  {step.number:>2}. {step.action} -> {step.outcome}{detail}")


def cmd_devices(args: argparse.Namespace) -> int:
    try:
        found = list_adb_devices()
    except DeviceError as exc:
        print(f"Error: {exc}")
        return 1
    if not found:
        print("No Android phone or emulator is connected. Connect one, or use --sim.")
        return 0
    for serial, state in found:
        print(f"{serial}\t{'ready' if state == 'device' else state}")
    return 0


def cmd_run(args: argparse.Namespace) -> int:
    from .planner import ClaudePlanner, PlannerFatal

    device: Device
    if args.sim:
        device = SimDevice(serial="sim-1")
    else:
        ready = [serial for serial, state in list_adb_devices() if state == "device"]
        serial = args.device or (ready[0] if ready else "")
        if not serial:
            print("No Android phone is connected. Connect one, pass --device, or use --sim.")
            return 1
        device = AdbDevice(serial, name=adb_model_name(serial))
    print(f"Phone: {device.name} ({device.kind})\nTask: {args.task}")
    try:
        result = run_task(
            device, args.task, ClaudePlanner(), _policy(args, args.sim),
            approve=_ask, on_step=_print_step, vision=args.vision, settle=0.0 if args.sim else 0.8,
        )  # fmt: skip
    except (DeviceError, PlannerFatal) as exc:
        print(f"Error: {exc}")
        return 1
    tokens_in, tokens_out = result.tokens
    print(f"Result: {result.status} - {result.summary}")
    print(f"Steps: {len(result.steps)}, tokens: {tokens_in} in, {tokens_out} out")
    return 0 if result.ok else 2


def cmd_web(args: argparse.Namespace) -> int:
    import uvicorn

    from .farm import Farm
    from .planner import ClaudePlanner
    from .web import create_app

    devices: list[Device] = []
    if args.adb:
        ready = [serial for serial, state in list_adb_devices() if state == "device"]
        devices += [AdbDevice(serial, name=adb_model_name(serial)) for serial in ready]
    devices += [SimDevice(serial=f"sim-{i + 1}", delay=0.4) for i in range(args.sim)]
    if not devices:
        print("No phones. Use --sim 3 for simulated phones, or --adb with a phone connected.")
        return 1
    simulated_only = all(device.kind == "simulated" for device in devices)
    farm = Farm(
        devices,
        ClaudePlanner,
        _policy(args, simulated_only),
        Path(args.runs),
        vision=args.vision,
        settle=0.2 if simulated_only else 0.8,
    )
    farm.start()
    print(f"{len(devices)} phone(s): " + ", ".join(f"{d.name} ({d.kind})" for d in devices))
    try:
        uvicorn.run(create_app(farm), host="127.0.0.1", port=args.port, log_level="warning")
    finally:
        farm.close()
    return 0


def main(argv: list[str] | None = None) -> int:
    load_dotenv()
    parser = argparse.ArgumentParser(prog="phone-agent", description="AI agent that operates Android phones.")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("devices", help="list phones that adb can see").set_defaults(func=cmd_devices)

    def common(p: argparse.ArgumentParser) -> None:
        p.add_argument("--allow", action="append", metavar="PACKAGE", help="app the agent may use (repeat)")
        p.add_argument("--max-steps", type=int, default=25)
        p.add_argument("--vision", action="store_true", help="also send the screenshot to the model")

    run = sub.add_parser("run", help="run one task on one phone")
    run.add_argument("task")
    run.add_argument("--device", help="adb serial (default: the first ready phone)")
    run.add_argument("--sim", action="store_true", help="use the simulated phone")
    common(run)
    run.set_defaults(func=cmd_run)

    web = sub.add_parser("web", help="start the dashboard")
    web.add_argument("--sim", type=int, default=0, metavar="N", help="add N simulated phones")
    web.add_argument("--adb", action="store_true", help="add every phone adb can see")
    web.add_argument("--port", type=int, default=8010)
    web.add_argument("--runs", default="runs", help="folder for step logs and screenshots")
    common(web)
    web.set_defaults(func=cmd_web)

    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
