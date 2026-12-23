from dataclasses import dataclass
from collections.abc import Mapping

from . import registry
from .aliases import ALIASES, LEADING_POLITE, OPTION_KEYWORDS, TRAILING_POLITE
from .errors import ParseError
from .intent import Intent
from .nodes import Block, Line, Node
from .tokenizer import Token, tokenize

BLOCK_OPENERS = {"if", "repeat", "for", "define"}


@dataclass
class Chain:
    """Commands joined by 'and' / 'and then'.

    Each stage runs after the one before it ('and then'). Inside a stage the
    commands run at the same time ('and')."""

    stages: list[list[Intent]]


def parse_line(
    line: str,
    *,
    aliases: dict[str, str] = ALIASES,
    option_keywords: set[str] = OPTION_KEYWORDS,
    line_number: int | None = None,
    variables: Mapping[str, str] | None = None,
) -> Intent:
    """Turn one command's text into an Intent."""
    try:
        return parse_tokens(
            expand_tokens(tokenize(line), variables), line.strip(),
            aliases=aliases, option_keywords=option_keywords, line_number=line_number,
        )
    except ParseError as error:
        if error.line_number is None:
            error.line_number = line_number
        raise


def parse_tokens(
    tokens: list[Token],
    raw: str,
    *,
    aliases: dict[str, str] = ALIASES,
    option_keywords: set[str] = OPTION_KEYWORDS,
    line_number: int | None = None,
) -> Intent:
    tokens = _strip_polite(tokens)
    if not tokens:
        raise ParseError("Tell me what to do, for example: open firefox")
    tokens = _apply_aliases(tokens, aliases)
    tokens = _normalize_open_browser_order(tokens)
    args, options, containers, quoted_args, quoted_options, quoted_containers = _split_options(
        tokens[1:], option_keywords
    )
    return Intent(
        verb=tokens[0].text.lower(),
        args=args,
        options=options,
        raw=raw,
        line_number=line_number,
        containers=containers,
        quoted_args=quoted_args,
        quoted_options=quoted_options,
        quoted_containers=quoted_containers,
    )


def _normalize_open_browser_order(tokens: list[Token]) -> list[Token]:
    if (
        len(tokens) < 5
        or tokens[0].text.lower() != "open"
        or tokens[2].quoted
        or tokens[2].text.lower() != "in"
    ):
        return tokens
    return [*tokens[:2], *tokens[4:], Token("using"), tokens[3]]


def parse_chain(
    line: str,
    *,
    aliases: dict[str, str] = ALIASES,
    option_keywords: set[str] = OPTION_KEYWORDS,
    is_command=None,
    variables: Mapping[str, str] | None = None,
) -> Chain:
    """Split a line at 'and then' (always) and at 'and' (only when a real
    command follows, so 'copy a and b' and 'play rock and roll' stay whole)."""
    tokens = expand_tokens(tokenize(line), variables)
    if not tokens:
        return Chain([])
    check = is_command or (lambda rest: _is_known_command(rest, aliases))

    stages: list[list[Intent]] = []
    for separator, group in _split_segments(tokens, check):
        raw = line[group[0].start:group[-1].end]
        intent = parse_tokens(group, raw, aliases=aliases, option_keywords=option_keywords)
        if separator == "and" and stages:
            stages[-1].append(intent)
        else:
            stages.append([intent])
    return Chain(stages)


def expand_tokens(
    tokens: list[Token], variables: Mapping[str, str] | None
) -> list[Token]:
    if variables is None:
        return tokens
    expanded: list[Token] = []
    for token in tokens:
        text: list[str] = []
        substituted = False
        index = 0
        while index < len(token.text):
            if token.text.startswith("{{", index):
                text.append("{")
                index += 2
                continue
            if token.text[index] == "{":
                end = token.text.find("}", index + 1)
                if end != -1:
                    name = token.text[index + 1:end]
                    if name.isidentifier():
                        if name not in variables:
                            raise ParseError(f"Unknown variable '{name}'.")
                        text.append(variables[name])
                        substituted = True
                        index = end + 1
                        continue
            text.append(token.text[index])
            index += 1
        expanded.append(
            Token("".join(text), token.quoted or substituted, token.start, token.end)
        )
    return expanded


def parse_script(text: str) -> list[Node]:
    """Turn a whole script into a list of Lines and Blocks."""
    root: list[Node] = []
    stack: list[Block] = []

    def current() -> list[Node]:
        if not stack:
            return root
        block = stack[-1]
        return block.else_body if block.in_else else block.body

    for number, raw in enumerate(text.splitlines(), start=1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue

        intent = parse_line(line, line_number=number)

        if intent.verb in BLOCK_OPENERS:
            block = Block(header=intent)
            current().append(block)
            stack.append(block)
        elif intent.verb == "else":
            if not stack or stack[-1].header.verb != "if":
                raise ParseError("'else' only belongs inside an 'if'.", number)
            if stack[-1].in_else:
                raise ParseError("This 'if' already has an 'else'.", number)
            stack[-1].in_else = True
        elif intent.verb == "end":
            if not stack:
                raise ParseError("'end' doesn't close anything.", number)
            stack.pop()
        else:
            current().append(Line(intent))

    if stack:
        opener = stack[-1].header
        raise ParseError(
            f"'{opener.verb}' never ends. Add an 'end' after it.", opener.line_number
        )
    return root


# --- helpers -----------------------------------------------------------


def _is_word(token: Token, words: set[str]) -> bool:
    # Quoted text is never a keyword, so quotes are the escape hatch.
    return not token.quoted and token.text.lower() in words


def _strip_polite(tokens: list[Token]) -> list[Token]:
    start, end = 0, len(tokens)
    while start < end and _is_word(tokens[start], LEADING_POLITE):
        start += 1
    while end > start and _is_word(tokens[end - 1], TRAILING_POLITE):
        end -= 1
    return tokens[start:end]


def _match_alias(tokens: list[Token], aliases: dict[str, str]) -> tuple[int, str] | None:
    phrases = sorted(
        ((tuple(p.lower().split()), verb) for p, verb in aliases.items()),
        key=lambda item: len(item[0]),
        reverse=True,
    )
    for words, verb in phrases:
        size = len(words)
        if len(tokens) >= size and all(
            not t.quoted and t.text.lower() == w for t, w in zip(tokens, words)
        ):
            return size, verb
    return None


def _apply_aliases(tokens: list[Token], aliases: dict[str, str]) -> list[Token]:
    hit = _match_alias(tokens, aliases)
    if hit is None:
        return tokens
    size, verb = hit
    return [Token(verb)] + tokens[size:]


def _is_known_command(rest: list[Token], aliases: dict[str, str]) -> bool:
    rest = _strip_polite(rest)
    if not rest or rest[0].quoted:
        return False
    return _match_alias(rest, aliases) is not None or registry.find(rest[0].text) is not None


def _split_segments(tokens: list[Token], is_command) -> list[tuple[str, list[Token]]]:
    segments: list[tuple[str, list[Token]]] = []
    current: list[Token] = []
    separator = "start"
    i = 0
    while i < len(tokens):
        token = tokens[i]
        if current and _is_word(token, {"and"}):
            j = i + 1
            then = j < len(tokens) and _is_word(tokens[j], {"then"})
            k = j + 1 if then else j
            if then and k >= len(tokens):
                raise ParseError("'and then' needs another command after it.")
            if k < len(tokens) and (then or is_command(tokens[k:])):
                segments.append((separator, current))
                current, separator, i = [], ("then" if then else "and"), k
                continue
        current.append(token)
        i += 1
    segments.append((separator, current))
    return segments


def _split_options(
    tokens: list[Token], keywords: set[str]
) -> tuple[
    list[str], dict[str, str], dict[str, list[str]], list[bool],
    dict[str, bool], dict[str, list[bool]],
]:
    args: list[str] = []
    quoted_args: list[bool] = []
    options: dict[str, str] = {}
    quoted_options: dict[str, bool] = {}
    containers: dict[str, list[str]] = {}
    quoted_containers: dict[str, list[bool]] = {}
    current: str | None = None
    values: list[str] = []
    value_quotes: list[bool] = []
    owner = ""  # what an 'in' belongs to: the args, or the last option before it

    def flush() -> None:
        if current is None:
            return
        if not values:
            raise ParseError(
                f"'{current}' needs something after it. "
                f"(If it's part of what you're typing, put it in quotes.)"
            )
        if len(values) > 1:
            joined = " ".join(values)
            raise ParseError(
                f"'{current}' takes one thing, but I got {len(values)} words: {joined}. "
                f'If it\'s one thing, put it in quotes: {current} "{joined}"'
            )
        options[current] = values[0]
        quoted_options[current] = value_quotes[0]
        if current == "in":
            containers.setdefault(owner, []).append(values[0])
            quoted_containers.setdefault(owner, []).append(value_quotes[0])

    for token in tokens:
        if _is_word(token, keywords):
            flush()
            current = token.text.lower()
            values = []
            value_quotes = []
            if current != "in":
                owner = current
        elif current is None:
            args.append(token.text)
            quoted_args.append(token.quoted)
        else:
            values.append(token.text)
            value_quotes.append(token.quoted)
    flush()
    return args, options, containers, quoted_args, quoted_options, quoted_containers
