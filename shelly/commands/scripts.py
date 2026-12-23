import sys
from pathlib import Path

from ..core.engine import run_script_text
from ..core.intent import Intent
from ..core.registry import command
from ..core.result import Result


def run_script_file(
    path_text: str, *, dry_run: bool = False, interactive: bool = False
) -> Result:
    path = Path(path_text).expanduser()
    if path.suffix.lower() != ".shy":
        return Result.fail("Script files must use the .shy extension.")
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeError) as error:
        return Result.fail(f"{path_text}: couldn't read script: {error}")
    return run_script_text(
        text, path_text, dry_run=dry_run, interactive=interactive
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
