import difflib
from collections.abc import Callable
from contextvars import ContextVar
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from . import registry
from .aliases import ALIASES
from .errors import ParseError
from .intent import Intent
from .parser import parse_chain, parse_line
from .result import ANSWER_WORDS, CLEAR_ANSWERS, Ask, Choice, Result, clean_answer
from . import session

_SCRIPT_STACK: ContextVar[tuple[Path, ...]] = ContextVar("shelly_script_stack", default=())
_SCRIPT_VARIABLES: ContextVar[dict[str, str] | None] = ContextVar(
    "shelly_script_variables", default=None
)


def current_script_stack() -> tuple[Path, ...]:
    return _SCRIPT_STACK.get()


def current_variables() -> dict[str, str]:
    variables = _SCRIPT_VARIABLES.get()
    return variables if variables is not None else session.variables()


def set_variable(name: str, value: str) -> None:
    current_variables()[name] = value


class _ScriptRun:
    def __init__(
        self,
        text: str,
        source: str,
        *,
        dry_run: bool,
        interactive: bool,
        script_stack: tuple[Path, ...],
        script_variables: dict[str, str],
    ) -> None:
        self.source = source
        self.dry_run = dry_run
        self.interactive = interactive
        self.script_stack = script_stack
        self.script_variables = script_variables
        self.lines = [
            (number, raw.strip())
            for number, raw in enumerate(text.splitlines(), start=1)
            if raw.strip() and not raw.strip().startswith("#")
        ]
        self.index = 0
        self.output: list[str] = []

    def run(self) -> Result:
        return self._next_line()

    def _next_line(self) -> Result:
        while self.index < len(self.lines):
            line_number, line = self.lines[self.index]
            self.index += 1
            try:
                chain = parse_chain(line, variables=self.script_variables)
            except ParseError as error:
                return self._fail(line_number, str(error))

            if self.dry_run:
                self.output.append(f"{self.source}:{line_number}: would run {line}")
                continue

            commands = [intent for stage in chain.stages for intent in stage]
            return self._run_commands(commands, 0, line_number)
        return Result.success("\n".join(self.output))

    def _run_commands(
        self, commands: list[Intent], index: int, line_number: int
    ) -> Result:
        while index < len(commands):
            token = _SCRIPT_STACK.set(self.script_stack)
            variables_token = _SCRIPT_VARIABLES.set(self.script_variables)
            try:
                result = _execute(commands[index])
            finally:
                _SCRIPT_STACK.reset(token)
                _SCRIPT_VARIABLES.reset(variables_token)
            if result.ask is not None:
                if not self.interactive:
                    return self._fail(
                        line_number, "confirmation needed; scripts don't confirm actions."
                    )
                return Result.asking(self._located_ask(
                    result.ask,
                    line_number,
                    lambda answer: self._resume(answer, commands, index + 1, line_number),
                ))
            if not result.ok:
                if result.data == "script-recursion":
                    return result
                return self._fail(line_number, result.message)
            if result.message:
                self.output.append(result.message)
            if result.should_exit:
                return Result.success("\n".join(self.output))
            index += 1
        return self._next_line()

    def _resume(
        self,
        result: Result | None,
        commands: list[Intent],
        next_index: int,
        line_number: int,
    ) -> Result | None:
        if result is None:
            return None
        if result.ask is not None:
            return Result.asking(self._located_ask(
                result.ask,
                line_number,
                lambda answer: self._resume(answer, commands, next_index, line_number),
            ))
        if not result.ok:
            if result.data == "script-recursion":
                return result
            return self._fail(line_number, result.message)
        if result.message:
            self.output.append(result.message)
        if result.should_exit:
            return Result.success("\n".join(self.output))
        return self._run_commands(commands, next_index, line_number)

    def _located_ask(
        self, ask: Ask, line_number: int, resume: Callable[[Result | None], Result | None]
    ) -> Ask:
        choices = [
            Choice(choice.label, choice.words, lambda choice=choice: resume(choice.run()))
            for choice in ask.choices
        ]
        read = None
        if ask.read is not None:
            read = lambda text: resume(ask.read(text))
        return Ask(
            f"{self.source}:{line_number}: {ask.prompt}",
            choices,
            read,
            ask.hint_text,
        )

    def _fail(self, line_number: int, reason: str) -> Result:
        return Result.fail(f"{self.source}:{line_number}: {reason}")


def run_script_text(
    text: str,
    source: str,
    *,
    dry_run: bool = False,
    interactive: bool = False,
    script_stack: tuple[Path, ...] = (),
    script_variables: dict[str, str] | None = None,
) -> Result:
    """Run script lines, pausing for user input on confirmations when interactive."""
    return _ScriptRun(
        text,
        source,
        dry_run=dry_run,
        interactive=interactive,
        script_stack=script_stack,
        script_variables=script_variables if script_variables is not None else {},
    ).run()


def run_line(line: str) -> Result | None:
    """Run ONE command. (Use run_chain for lines with 'and' / 'and then'.)"""
    if not line.strip():
        return None
    try:
        intent = parse_line(line, variables=current_variables())
    except ParseError as error:
        return Result.fail(str(error))
    return _execute(intent)


def run_chain(
    line: str,
    settle: Callable[[Result], Result],
    *,
    on_result: Callable[[Intent, Result], None] | None = None,
) -> list[Result]:
    """Run a line that may hold several commands.

    `settle` belongs to the front end: it shows a result, asks any question
    the result raises, and returns the final Result. Commands joined by
    'and' run at the same time; 'and then' waits for the one before it and
    stops the line if that one failed. `on_result`, when supplied, is called
    as each command finishes, including commands running in parallel.
    """
    try:
        chain = parse_chain(line, variables=current_variables())
    except ParseError as error:
        return [settle(Result.fail(str(error)))]

    finals: list[Result] = []
    for index, stage in enumerate(chain.stages):
        failed = False
        for intent, result in zip(stage, _run_stage(stage, on_result)):
            final = settle(result)
            finals.append(final)
            if final.should_exit:
                return finals
            failed = failed or not final.ok
        if failed and index < len(chain.stages) - 1:
            finals.append(settle(Result.fail("I stopped there, so the commands after 'and then' didn't run.")))
            break
    return finals


def answer(ask: Ask, text: str) -> Result | None:
    """Act on someone's reply to a question. None means 'I didn't understand'."""
    return ask.reply(text)


def suggest_command(word: str) -> str | None:
    names = set(registry.all_names()) | {phrase for phrase in ALIASES if " " not in phrase}
    match = difflib.get_close_matches(word, sorted(names), n=1, cutoff=0.7)
    return match[0] if match else None


# --- internals ------------------------------------------------------------


def _run_stage(
    stage: list[Intent],
    on_result: Callable[[Intent, Result], None] | None = None,
) -> list[Result]:
    def execute(intent: Intent) -> Result:
        result = _execute(intent)
        if on_result is not None:
            on_result(intent, result)
        return result

    if len(stage) == 1:
        return [execute(stage[0])]
    with ThreadPoolExecutor(max_workers=len(stage)) as pool:
        return list(pool.map(execute, stage))


def _execute(intent: Intent) -> Result:
    handler = registry.find(intent.verb)
    if handler is None:
        return Result.fail(_unknown(intent))
    try:
        return handler(intent)
    except Exception as error:  # a bug in one command shouldn't end the shell
        return Result.fail(f"Something went wrong inside '{intent.verb}': {error}")


def _unknown(intent: Intent) -> str:
    said = clean_answer(intent.raw)
    if said and (said in ANSWER_WORDS or said.split()[0] in CLEAR_ANSWERS):
        return f"I'm not asking anything right now, so '{intent.raw}' doesn't mean anything yet."
    message = f"I don't know '{intent.verb}' yet."
    guess = suggest_command(intent.verb)
    if guess:
        message += f" Did you mean '{guess}'?"
    return message + " Type help to see what I can do."
