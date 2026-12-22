from pathlib import Path

from ..core import paths, session
from ..core.intent import Intent
from ..core.result import Result


def quote_hint(intent: Intent, words: list[str]) -> Result:
    """The 'put it in quotes' error, showing the user's own line fixed."""
    joined = " ".join(words)
    if joined in intent.raw:
        fixed = intent.raw.replace(joined, f'"{joined}"', 1)
    else:
        fixed = f'{intent.verb} "{joined}"'
    return Result.fail(
        f'That\'s {len(words)} words. If "{joined}" is one thing, put it in quotes: {fixed}'
    )


def not_found(text: str, *, folders_only: bool = False) -> Result:
    return Result.fail(paths.missing_message(text, folders_only=folders_only))


def reject_options(intent: Intent, allowed: set[str]) -> Result | None:
    for name in intent.options:
        if name not in allowed:
            return Result.fail(f"'{intent.verb}' doesn't use '{name}'.")
    return None


def selection_or_fail(name: str, quoted: bool = False) -> Path | Result | None:
    if quoted or not name.isascii() or not name.isdigit():
        return None
    number = int(name)
    selected = session.selection_item(number)
    if selected is None:
        if session.selection_count() == 0:
            return Result.fail("I haven't listed anything to choose a number from.")
        return Result.fail(f"There isn't a number {number} in the last listing.")
    if not selected.exists():
        return Result.fail(f"The item numbered {number} in the last listing isn't there anymore.")
    return selected


def locate_or_fail(
    name: str | None,
    chain: list[str],
    *,
    folders_only: bool = False,
    quoted: bool = False,
    chain_quoted: list[bool] | None = None,
) -> Path | Result:
    """paths.locate, but with a failed Result instead of a message string."""
    if name is not None:
        selected = selection_or_fail(name, quoted)
        if selected is not None:
            if isinstance(selected, Result):
                return selected
            if folders_only and not selected.is_dir():
                return Result.fail(f"'{selected.name}' is a file, not a folder.")
            return selected
    resolved_chain = resolve_chain_or_fail(chain, chain_quoted)
    if isinstance(resolved_chain, Result):
        return resolved_chain
    found = paths.locate(name, resolved_chain, folders_only=folders_only)
    return Result.fail(found) if isinstance(found, str) else found


def resolve_chain_or_fail(
    chain: list[str], quoted: list[bool] | None = None
) -> list[str] | Result:
    resolved = []
    for index, name in enumerate(chain):
        is_quoted = quoted is not None and index < len(quoted) and quoted[index]
        selected = selection_or_fail(name, is_quoted)
        if isinstance(selected, Result):
            return selected
        resolved.append(str(selected) if selected is not None else name)
    return resolved


def selection_text_or_fail(name: str, quoted: bool = False) -> str | Result:
    selected = selection_or_fail(name, quoted)
    if isinstance(selected, Result):
        return selected
    return str(selected) if selected is not None else name


def source_items_of(intent: Intent) -> list[tuple[str, bool]] | Result:
    """The named sources and whether each one was quoted."""
    if not intent.args:
        return []
    items = intent.items_with_quotes()
    if len(items) > 1:
        return items
    if len(intent.args) > 1:
        return quote_hint(intent, intent.args)
    return items


def sources_of(intent: Intent) -> list[str] | Result:
    """The things the user named: one word, or several joined by 'and'.
    Without 'and', more than one word means they forgot quotes."""
    items = source_items_of(intent)
    return items if isinstance(items, Result) else [name for name, _ in items]
