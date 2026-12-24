from ..core.intent import Intent
from ..core.registry import command
from ..core.result import Result


@command("overlay")
def overlay_command(intent: Intent) -> Result:
    if (
        len(intent.args) != 2
        or intent.args[0].casefold() != "theme"
        or intent.options
    ):
        return Result.fail("Try: overlay theme frosted | mist | dim")

    from ..platform.windows_overlay import set_overlay_theme

    ok, message = set_overlay_theme(intent.args[1])
    return Result.success(message) if ok else Result.fail(message)
