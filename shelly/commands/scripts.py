import sys
from pathlib import Path

from ..core.engine import current_script_stack, current_variables, run_script_text
from ..core.intent import Intent
from ..core.registry import command
from ..core.result import Result

_RECURSION_ERROR = "script-recursion"


def run_script_file(
    path_text: str, *, dry_run: bool = False, interactive: bool = False
) -> Result:
    path = Path(path_text).expanduser()
    if path.suffix.lower() != ".shy":
        return Result.fail("Script files must use the .shy extension.")
    resolved = path.resolve()
    stack = current_script_stack()
    if resolved in stack:
        return Result.fail("A script can't run itself.", data=_RECURSION_ERROR)
    try:
        text = path.read_text(encoding="utf-8-sig")
    except (OSError, UnicodeError) as error:
        return Result.fail(f"{path_text}: couldn't read script: {error}")
    return run_script_text(
        text,
        path_text,
        dry_run=dry_run,
        interactive=interactive,
        script_stack=(*stack, resolved),
        script_variables=dict(current_variables()),
    )


@command("run")
def run_script(intent: Intent) -> Result:
    """run <file.shy> [--dry-run]"""
    if len(intent.args) not in (1, 2):
        return Result.fail("Try: run file.shy   or: run file.shy --dry-run")
    dry_run = len(intent.args) == 2
    if dry_run and (
        intent.args[1] != "--dry-run" or intent.arg_is_quoted(1)
    ):
        return Result.fail("Try: run file.shy   or: run file.shy --dry-run")
    return run_script_file(
        intent.args[0], dry_run=dry_run, interactive=sys.stdin.isatty()
    )
