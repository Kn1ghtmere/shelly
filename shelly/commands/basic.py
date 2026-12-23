import math
import time

from ..core.errors import ParseError
from ..core.intent import Intent
from ..core.parser import parse_line
from ..core.registry import command
from ..core.result import Result
from ..core.engine import set_variable

FAREWELLS = {
    "bye": "Bye!",
    "goodbye": "Goodbye! See you soon.",
    "exit": "Closing Shelly.",
    "quit": "Closing Shelly.",
    "end": "All done. See you!",
}


@command("hello", "hi")
def hello(intent: Intent) -> Result:
    return Result.success("Hello! I'm Shelly.")


@command(*FAREWELLS)
def leave(intent: Intent) -> Result:
    return Result(True, FAREWELLS.get(intent.verb, "Bye!"), should_exit=True)


@command("say")
def say(intent: Intent) -> Result:
    return Result.success(intent.text)


@command("set")
def set_value(intent: Intent) -> Result:
    """set <name> to <value>"""
    if len(intent.args) != 1 or "to" not in intent.options:
        return Result.fail('Try: set name to "value"')
    name = intent.args[0]
    if not name.isidentifier():
        return Result.fail("Variable names must be valid identifiers.")
    set_variable(name, intent.options["to"])
    return Result.success(f"Set {name}.")


@command("wait")
def wait(intent: Intent) -> Result:
    """wait <seconds>"""
    if len(intent.args) != 1:
        return Result.fail("Try: wait 5")
    try:
        seconds = float(intent.args[0])
    except ValueError:
        return Result.fail("Wait time must be a non-negative number of seconds.")
    if not math.isfinite(seconds) or seconds < 0:
        return Result.fail("Wait time must be a non-negative number of seconds.")
    try:
        time.sleep(seconds)
    except KeyboardInterrupt:
        return Result.fail("Wait cancelled.")
    return Result.success()


@command("parse")
def parse_debug(intent: Intent) -> Result:
    """Shows how Shelly reads a line. Handy for learning the grammar."""
    parts = intent.raw.split(None, 1)
    if len(parts) < 2:
        return Result.fail("Type 'parse' then a line, e.g. parse open youtube play lofi volume 50")
    try:
        shown = parse_line(parts[1])
    except ParseError as error:
        return Result.fail(str(error))
    return Result.success(
        f"verb:    {shown.verb}\nargs:    {shown.args}\noptions: {shown.options}"
    )
