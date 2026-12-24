from ..core.intent import Intent
from ..core.registry import command
from ..core.result import Result


@command("overlay")
def overlay_command(intent: Intent) -> Result:
    if len(intent.args) != 2 or intent.options:
        return Result.fail(
            "Try: overlay theme frosted | mist | dim; "
            "overlay box glass | smoke | pearl"
        )

    from ..platform.windows_overlay import (
        set_overlay_box_theme,
        set_overlay_theme,
    )

    setting = intent.args[0].casefold()
    if setting == "theme":
        ok, message = set_overlay_theme(intent.args[1])
    elif setting == "box":
        ok, message = set_overlay_box_theme(intent.args[1])
    else:
        return Result.fail(
            "Try: overlay theme frosted | mist | dim; "
            "overlay box glass | smoke | pearl"
        )
    return Result.success(message) if ok else Result.fail(message)
