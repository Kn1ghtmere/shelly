import sys

from .. import commands  # noqa: F401  (registers commands)
from ..core.engine import answer, run_chain
from ..core.result import Ask, Result
from . import completion


def main(argv: list[str] | None = None) -> int:
    arguments = sys.argv[1:] if argv is None else argv
    if arguments:
        if arguments[0].casefold() == "overlay":
            if len(arguments) == 2 and arguments[1].casefold() in {"start", "stop"}:
                from ..platform.windows_overlay import (
                    request_overlay_stop,
                    start_overlay_background,
                )

                if arguments[1].casefold() == "start":
                    ok, message = start_overlay_background()
                else:
                    ok, message = request_overlay_stop()
                print(message)
                return 0 if ok else 1
            if (
                len(arguments) == 3
                and arguments[1].casefold() == "autostart"
                and arguments[2].casefold() in {"on", "off", "status"}
            ):
                from ..platform.windows_overlay import overlay_autostart

                ok, message = overlay_autostart(arguments[2].casefold())
                print(message)
                return 0 if ok else 1
            if len(arguments) == 3 and arguments[1].casefold() == "theme":
                from ..platform.windows_overlay import set_overlay_theme

                ok, message = set_overlay_theme(arguments[2].casefold())
                print(message)
                return 0 if ok else 1
            if len(arguments) == 3 and arguments[1].casefold() == "box":
                from ..platform.windows_overlay import set_overlay_box_theme

                ok, message = set_overlay_box_theme(arguments[2].casefold())
                print(message)
                return 0 if ok else 1
            if (
                len(arguments) == 3
                and arguments[1] == "--background"
            ):
                from ..platform.windows_overlay import run_background_overlay

                return run_background_overlay(arguments[2])
            if len(arguments) != 1:
                print(
                    "Usage: shelly overlay [start | stop | autostart on | "
                    "autostart off | autostart status | "
                    "theme frosted | theme mist | theme dim | "
                    "box glass | box smoke | box pearl]"
                )
                return 2
            from .overlay import run_overlay

            return run_overlay()
        from ..commands.scripts import run_script_file

        dry_run = len(arguments) == 2 and arguments[1] == "--dry-run"
        if len(arguments) not in (1, 2) or (len(arguments) == 2 and not dry_run):
            print("Usage: shelly [overlay | file.shy [--dry-run]]")
            return 2
        interactive = sys.stdin.isatty()
        result = run_script_file(
            arguments[0], dry_run=dry_run, interactive=interactive
        )
        while result.ask is not None and interactive:
            result = ask_person(result.ask)
        if result.message:
            print(result.message)
        return 0 if result.ok else 1

    completion.setup()
    print("Shelly here. Try 'hello', 'help' or 'bye'.")
    while True:
        try:
            line = input("shelly> ")
        except (EOFError, KeyboardInterrupt):
            print()
            break
        if not line.strip():
            continue
        if any(result.should_exit for result in run_chain(line, settle)):
            break
    return 0


def settle(result: Result) -> Result:
    """Show a result, asking any questions it raises. Returns the final result."""
    while result.ask is not None:
        result = ask_person(result.ask)
    if result.message:
        print(result.message)
    return result


def show(result: Result) -> bool:
    """Like settle, but returns True when Shelly should exit."""
    return settle(result).should_exit


def ask_person(ask: Ask) -> Result:
    for _ in range(3):
        try:
            reply = input(f"{ask.prompt} ({ask.hint}) ")
        except (EOFError, KeyboardInterrupt):
            print()
            return Result.success("Okay, cancelled. Nothing was changed.")
        outcome = answer(ask, reply)
        if outcome is not None:
            return outcome
        print(f"I didn't catch that. Please say: {ask.hint}")
    return Result.success("Okay, I'll leave it there. Nothing was changed.")
