import html
import http.client
import json
import ntpath
import os
import re
import shutil
from pathlib import Path
from urllib.parse import quote_plus, urlparse
from urllib.error import URLError
from urllib.request import Request, urlopen

from .. import platform as plat
from ..core import appbook, paths
from ..core.intent import Intent
from ..core.registry import command
from ..core.result import NO_WORDS, Ask, Choice, Result, clean_answer
from ._common import (
    not_found, quote_hint, reject_options, resolve_chain_or_fail, selection_or_fail,
    sources_of,
)
from .trash import delete

ADD_USAGE = (
    'Try: add app "C:\\Program Files\\Spotify\\spotify.exe" as spotify\n'
    "  or: add website https://example.com as example"
)
SEARCH_ENGINES = [
    ("google", "https://www.google.com/search?q={query}"),
    ("duckduckgo", "https://duckduckgo.com/?q={query}"),
    ("bing", "https://www.bing.com/search?q={query}"),
    ("brave search", "https://search.brave.com/search?q={query}"),
]
_YOUTUBE_TIMEOUT = 5
_YOUTUBE_MAX_PAGE_BYTES = 4 * 1024 * 1024
_VIDEO_ID = re.compile(r"^[A-Za-z0-9_-]{11}$")
_INITIAL_DATA = re.compile(r"(?:var\s+)?ytInitialData\s*=\s*")


# --- open ------------------------------------------------------------------


@command("open")
def open_command(intent: Intent) -> Result:
    """open <app>   |   open <app> <action> <query>   |   open <site> in <browser>   |   open <file>"""
    if not intent.args:
        return Result.fail('Open what? For example: open youtube   or   open youtube search "lofi"')
    bad = reject_options(intent, {"volume", "in", "using"})
    if bad:
        return bad

    try:
        book = appbook.get_book()
    except appbook.AppConfigError as error:
        return Result.fail(str(error))

    if len(intent.args) == 1:
        selected = selection_or_fail(intent.args[0], intent.arg_is_quoted(0))
        if isinstance(selected, Result):
            return selected
        if selected is not None:
            try:
                plat.current().open_path(selected.resolve())
            except plat.PlatformError as error:
                return Result.fail(str(error))
            return Result.success(f"Opened {selected.resolve()}.")

    browser, chain, problem = _pick_browser(intent, book)
    if problem:
        return problem
    return _open_with_browser(intent, book, browser, chain)


def _open_with_browser(
    intent: Intent,
    book: appbook.AppBook,
    browser: appbook.App | None,
    chain: list[str],
) -> Result:
    targets = _multiple_open_targets(intent.args, book) if browser is None and not chain else None
    if isinstance(targets, Result):
        return targets
    if targets is not None:
        lines, failed = [], False
        for target in targets:
            try:
                message = _run(target, [], None)
            except plat.PlatformError as error:
                lines.append(str(error))
                failed = True
                continue
            if isinstance(message, Result):
                lines.append(message.message)
                failed = failed or not message.ok
                continue
            if "volume" in intent.options:
                message += f" (I noted volume {intent.options['volume']}, but volume control isn't built yet.)"
            lines.append(message)
        return Result(not failed, "\n".join(lines))

    prefix = book.find_prefix(intent.args)
    if prefix is None:
        return _open_unknown(intent, book, browser, chain)
    matches, consumed = prefix
    rest = intent.args[consumed:]
    if len(matches) > 1:
        return _choose_app(
            matches,
            " ".join(intent.args[:consumed]),
            lambda selected: _open_selected_app(
                intent, selected, rest, browser, chain
            ),
        )
    return _open_selected_app(intent, matches[0], rest, browser, chain)


def _open_selected_app(
    intent: Intent,
    app: appbook.App,
    rest: list[str],
    browser: appbook.App | None,
    chain: list[str],
) -> Result:
    if chain:
        return Result.fail(
            f"'{app.name}' is an app, so 'in {chain[0]}' doesn't apply. "
            f"To open a site in a browser: open {app.name} using <browser>"
        )

    if len(rest) > 2:
        extra = " ".join(rest[1:])
        return Result.fail(
            f'That\'s a lot of words. If "{extra}" is one thing, put it in quotes: '
            f'open {app.name} {rest[0]} "{extra}"'
        )

    if (
        app.name == "youtube"
        and len(rest) > 0
        and rest[0].lower() == "play"
        and "play" in app.actions
    ):
        volume = _youtube_play_volume(intent)
        if isinstance(volume, Result):
            return volume
        return _play_youtube(
            app,
            rest[1] if len(rest) > 1 else None,
            browser,
            volume,
        )

    try:
        message = _run(app, rest, browser)
    except plat.PlatformError as error:
        return Result.fail(str(error))
    if isinstance(message, Result):
        return message

    if browser is not None:
        message += f" (in {browser.name})"
    if "volume" in intent.options:
        message += f" (I noted volume {intent.options['volume']}, but volume control isn't built yet.)"
    return Result.success(message)


def _youtube_play_volume(intent: Intent) -> int | None | Result:
    raw = intent.options.get("volume")
    if raw is None:
        return None
    value = raw.strip()
    if value.endswith("%"):
        value = value[:-1]
    if not value.isascii() or not value.isdigit() or not 0 <= int(value) <= 100:
        return Result.fail("Volume is a number from 0 to 100. Try: open youtube play \"something\" volume 50")
    return int(value)


def _play_youtube(
    app: appbook.App,
    query: str | None,
    browser: appbook.App | None,
    volume: int | None,
) -> Result:
    if query is None:
        return Result.fail('play needs something. Try: open youtube play "something"')

    system = plat.current()
    if browser is None:
        opener = system.open_url
    else:
        browser_name = browser.launch_name(system.key)
        opener = lambda url: system.open_url_in(browser_name, url)  # noqa: E731
    search_url = app.actions["play"].build(query)

    failure: str | None = None
    try:
        video_id, title = _youtube_top_video(query)
        target_url = f"https://www.youtube.com/watch?v={video_id}"
    except _YouTubeLookupError as error:
        failure = str(error)
        title = None
        target_url = search_url

    try:
        opener(target_url)
    except plat.PlatformError as error:
        if failure is None:
            failure = f"I couldn't open the video: {error}"
            try:
                opener(search_url)
            except plat.PlatformError as fallback_error:
                return Result.fail(
                    f"{failure} I couldn't open the search results either: {fallback_error}"
                )
        else:
            return Result.fail(
                f"I couldn't find a video because {failure}. "
                f"I couldn't open the search results either: {error}"
            )

    if failure is None:
        message = f'Opened YouTube video "{title}".' if title else "Opened the top YouTube video."
    else:
        message = f"Couldn't find a video because {failure}, so I opened the search results."

    if volume is not None:
        try:
            system.set_volume(volume, music_only=False)
            message += f" Set system volume to {volume}."
        except (plat.PlatformError, NotImplementedError, OSError) as error:
            message += f" I couldn't change system volume: {error}"
    return Result.success(message)


class _YouTubeLookupError(Exception):
    """A user-facing reason the YouTube search result could not be resolved."""


def _youtube_top_video(query: str) -> tuple[str, str | None]:
    url = f"https://www.youtube.com/results?search_query={quote_plus(query)}"
    request = Request(url, headers={"User-Agent": "Shelly"})
    try:
        with urlopen(request, timeout=_YOUTUBE_TIMEOUT) as response:
            page = response.read(_YOUTUBE_MAX_PAGE_BYTES + 1)
    except (OSError, URLError, TimeoutError, http.client.HTTPException) as error:
        raise _YouTubeLookupError(f"the search request failed ({error})") from error

    if len(page) > _YOUTUBE_MAX_PAGE_BYTES:
        raise _YouTubeLookupError("YouTube's search page was larger than the size limit")
    try:
        text = page.decode("utf-8")
    except UnicodeDecodeError as error:
        raise _YouTubeLookupError("YouTube returned unreadable search results") from error
    lowered = text.casefold()
    if "consent.youtube.com" in lowered or "before you continue to youtube" in lowered:
        raise _YouTubeLookupError("YouTube returned a consent page")

    try:
        data = _initial_data(text)
    except RecursionError as error:
        raise _YouTubeLookupError("YouTube's search results were too deeply nested") from error
    if data is None:
        raise _YouTubeLookupError("YouTube's search results layout has changed")
    try:
        for renderer in _video_renderers(data):
            if not _is_ad_video(renderer) and not _is_short_video(renderer):
                video_id = renderer.get("videoId")
                if isinstance(video_id, str) and _VIDEO_ID.fullmatch(video_id):
                    return video_id, _video_title(renderer)
    except RecursionError as error:
        raise _YouTubeLookupError("YouTube's search results were too deeply nested") from error
    raise _YouTubeLookupError("YouTube's results contained no regular video")


def _initial_data(page: str) -> object | None:
    decoder = json.JSONDecoder()
    for match in _INITIAL_DATA.finditer(page):
        try:
            return decoder.raw_decode(page, match.end())[0]
        except json.JSONDecodeError:
            continue
    return None


def _video_renderers(node: object, blocked: bool = False):
    if isinstance(node, dict):
        for key, value in node.items():
            kind = key.casefold()
            excluded = blocked or any(
                marker in kind
                for marker in (
                    "adslot", "infeedad", "promoted", "sponsored", "playlist",
                    "channelrenderer", "radiorenderer", "reelitem", "shorts",
                )
            )
            if key == "videoRenderer" and isinstance(value, dict):
                if not excluded:
                    yield value
            else:
                yield from _video_renderers(value, excluded)
    elif isinstance(node, list):
        for value in node:
            yield from _video_renderers(value, blocked)


def _badge_texts(node: object):
    if isinstance(node, dict):
        for key, value in node.items():
            if key in {"label", "simpleText", "text", "style", "badgeStyle", "overlayStyle"}:
                if isinstance(value, str):
                    yield value.casefold()
            yield from _badge_texts(value)
    elif isinstance(node, list):
        for value in node:
            yield from _badge_texts(value)


def _is_ad_video(renderer: dict) -> bool:
    if renderer.get("isAd") or renderer.get("isPromoted"):
        return True
    texts = _badge_texts([renderer.get("badges", []), renderer.get("thumbnailOverlays", [])])
    return any(text in {"ad", "sponsored", "promoted"} or text.startswith("ad ·") for text in texts)


def _is_short_video(renderer: dict) -> bool:
    texts = _badge_texts([renderer.get("badges", []), renderer.get("thumbnailOverlays", [])])
    return any("short" in text or "reel" in text for text in texts)


def _video_title(renderer: dict) -> str | None:
    title = renderer.get("title")
    if not isinstance(title, dict):
        return None
    text = title.get("simpleText")
    if not isinstance(text, str):
        runs = title.get("runs")
        if isinstance(runs, list):
            text = "".join(
                run.get("text", "")
                for run in runs
                if isinstance(run, dict) and isinstance(run.get("text"), str)
            )
    if not isinstance(text, str):
        return None
    title_text = "".join(char for char in html.unescape(text) if char.isprintable()).strip()
    return title_text or None


def _multiple_open_targets(
    args: list[str], book: appbook.AppBook
) -> list[appbook.App] | Result | None:
    groups: list[list[str]] = []
    current: list[str] = []
    for word in args:
        if word.lower() == "and":
            if not current:
                return None
            groups.append(current)
            current = []
        else:
            current.append(word)
    if current:
        groups.append(current)
    if len(groups) < 2:
        return None

    matches_by_group = []
    for group in groups:
        prefix = book.find_prefix(group)
        if prefix is None or prefix[1] != len(group):
            return None
        matches_by_group.append(prefix[0])

    def resolve(index: int, chosen: list[appbook.App]):
        if index == len(groups):
            return chosen
        matches = matches_by_group[index]
        if len(matches) == 1:
            return resolve(index + 1, [*chosen, matches[0]])
        return _choose_app(
            matches,
            " ".join(groups[index]),
            lambda selected: resolve(index + 1, [*chosen, selected]),
        )

    return resolve(0, [])


def _choose_app(matches: list[appbook.App], word: str, on_choice) -> Result:
    choices = []
    lines = []
    for number, app in enumerate(matches, start=1):
        label = app.name.replace("-", " ").replace("_", " ")
        lines.append(f"  {number}. {label}")
        choices.append(Choice(
            str(number),
            frozenset({str(number), app.name.casefold(), label.casefold()}),
            lambda app=app: on_choice(app),
        ))
    return Result.asking(Ask(
        f"Which app did you mean by '{word}'?\n" + "\n".join(lines),
        choices,
        hint_text=" / ".join(choice.label for choice in choices),
    ))


def _pick_browser(intent: Intent, book: appbook.AppBook):
    """Which browser (if any) the user asked for: 'using x', or 'in x' when x is a browser."""
    chain = list(intent.containers.get("", []))
    using = intent.options.get("using")
    if using:
        matches = book.find_matches(using)
        if not matches:
            guess = book.suggest(using)
            hint = f" Did you mean '{guess}'?" if guess else ""
            return None, chain, Result.fail(f"I don't know a browser called '{using}'.{hint}")
        if len(matches) > 1:
            return None, chain, _choose_app(
                matches, using,
                lambda selected: (
                    _open_with_browser(intent, book, selected, chain)
                    if selected.role == "browser"
                    else Result.fail(
                        f"'{selected.name}' isn't a browser. "
                        "(When you add an app, choose 'browser' as its type.)"
                    )
                ),
            )
        browser = matches[0]
        if browser.role != "browser":
            return None, chain, Result.fail(
                f"'{browser.name}' isn't a browser. (When you add an app, choose 'browser' as its type.)"
            )
        return browser, chain, None
    if len(chain) == 1:
        matches = book.find_matches(chain[0])
        if len(matches) > 1:
            return None, [], _choose_app(
                matches,
                chain[0],
                lambda selected: _open_with_browser(
                    intent, book,
                    selected if selected.role == "browser" else None,
                    [] if selected.role == "browser" else chain,
                ),
            )
        if matches and matches[0].role == "browser":
            return matches[0], [], None
    return None, chain, None


def _run(app: appbook.App, rest: list[str], browser: appbook.App | None) -> "str | Result":
    system = plat.current()

    if app.kind == "app":
        if app.windows_only and system.key != "windows":
            return Result.fail(f"{app.name} is a Windows system app.")
        if browser is not None:
            return Result.fail(
                f"{app.name} is a program, not a website, so it can't open inside {browser.name}."
            )
        launch = app.launch_name(system.key)
        if not rest:
            system.open_app(launch)
            return f"Opened {app.name}."
        if not app.actions:
            return Result.fail(f"{app.name} doesn't take extra words. Just: open {app.name}")
        return _run_action(app, rest, lambda url: system.open_url_in(launch, url))

    if browser is None:
        opener = system.open_url
    else:
        browser_name = browser.launch_name(system.key)
        opener = lambda url: system.open_url_in(browser_name, url)  # noqa: E731

    if not rest:
        opener(app.home)
        return f"Opened {app.name}."
    return _run_action(app, rest, opener)


def _run_action(app: appbook.App, rest: list[str], opener) -> "str | Result":
    action = app.actions.get(rest[0].lower())
    if action is None:
        if not app.actions:
            return Result.fail(f"{app.name} doesn't have any actions yet. Just: open {app.name}")
        names = ", ".join(sorted(app.actions))
        return Result.fail(
            f"{app.name} can't '{rest[0]}'. It can: {names}. "
            f'Try: open {app.name} {sorted(app.actions)[0]} "something"'
        )
    if len(rest) < 2:
        return Result.fail(f'{action.name} needs something. Try: open {app.name} {action.name} "something"')

    query = rest[1]
    opener(action.build(query))
    return action.note or f'Opened {app.name}: {action.name} "{query}".'


def _open_unknown(intent: Intent, book: appbook.AppBook, browser, chain: list[str]) -> Result:
    name = intent.args[0]
    system = plat.current()

    if len(intent.args) == 1:
        try:
            if name.lower().startswith(("http://", "https://")):
                if browser is None:
                    system.open_url(name)
                else:
                    system.open_url_in(browser.launch_name(system.key), name)
                return Result.success(f"Opened {name}.")

            selected = selection_or_fail(name, intent.arg_is_quoted(0))
            if isinstance(selected, Result):
                return selected
            resolved_chain = resolve_chain_or_fail(
                chain, intent.quoted_containers.get("")
            )
            if isinstance(resolved_chain, Result):
                return resolved_chain
            found = selected if selected is not None else paths.locate(name, resolved_chain)
            if not isinstance(found, str):
                system.open_path(found.resolve())
                return Result.success(f"Opened {found.resolve()}.")
            if chain:
                return Result.fail(found)
        except plat.PlatformError as error:
            return Result.fail(str(error))

    message = f"I don't know an app called '{name}'."
    guess = book.suggest(name)
    if guess:
        message += f" Did you mean '{guess}'?"
    message += f" You can add it with: add app \"path\" as {name}"
    return Result.fail(message)


@command("apps")
def list_apps(intent: Intent) -> Result:
    """Shows every app Shelly knows."""
    try:
        book = appbook.get_book()
    except appbook.AppConfigError as error:
        return Result.fail(str(error))

    lines = [f"Apps I know (your own are saved in {appbook.USER_FILE}):"]
    for app in book.all():
        label = app.name + (f" ({', '.join(app.aliases)})" if app.aliases else "")
        launch = app.launch_name(plat.current().key)
        if ntpath.isabs(launch) or Path(launch).is_absolute():
            label += f" — {launch}"
        extra = f"  - {', '.join(sorted(app.actions))}" if app.actions else ""
        lines.append(f"  {label}{extra}")
    return Result.success("\n".join(lines))


@command("detect", "scan")
def detect_apps(intent: Intent) -> Result:
    """detect apps [once]"""
    bad = reject_options(intent, set())
    if bad:
        return bad
    if intent.args not in ([], ["apps"], ["apps", "once"]):
        return Result.fail("Try: detect apps")
    try:
        system = plat.current()
        detected = system.detect_apps()
        book = appbook.get_book()
    except (plat.PlatformError, appbook.AppConfigError) as error:
        return Result.fail(str(error))

    known_paths = {
        os.path.normcase(os.path.normpath(app.launch_name(system.key)))
        for app in book.all()
        if os.path.isabs(app.launch_name(system.key))
        or (system.key == "windows" and ntpath.isabs(app.launch_name(system.key)))
    }
    sections: dict[str, dict[str, str]] = {}
    added: list[tuple[str, Path]] = []
    for app in detected:
        path_key = os.path.normcase(os.path.normpath(str(app.path)))
        if path_key in known_paths:
            continue
        base = re.sub(r"[^a-z0-9]+", "-", app.name.casefold()).strip("-") or "app"
        name, suffix = base, 2
        while book.find(name) or name in sections:
            name = f"{base}-{suffix}"
            suffix += 1
        sections[name] = {"type": "app", system.key: str(app.path)}
        known_paths.add(path_key)
        added.append((name, app.path))

    try:
        appbook.append_user_sections(sections)
    except OSError as error:
        return Result.fail(f"I couldn't save the detected apps: {error}")
    if not added:
        return Result.success("I didn't find any new apps to add. Your app list is up to date.")
    lines = [f"Added {len(added)} app(s) to {appbook.USER_FILE}:"]
    lines.extend(f"  {name} — {path}" for name, path in added)
    return Result.success("\n".join(lines))


# --- close -------------------------------------------------------------------


@command("close")
def close(intent: Intent) -> Result:
    """close <app> [and <app>]"""
    bad = reject_options(intent, set())
    if bad:
        return bad
    names = sources_of(intent)
    if isinstance(names, Result):
        return names
    if not names:
        return Result.fail("Close what? For example: close notepad")

    try:
        book = appbook.get_book()
    except appbook.AppConfigError as error:
        return Result.fail(str(error))

    def continue_close(index: int, lines: list[str], failed: bool) -> Result:
        if index == len(names):
            return Result(not failed, "\n".join(lines))
        name = names[index]
        matches = book.find_matches(name)
        if not matches:
            guess = book.suggest(name)
            message = f"I don't know an app called '{name}'."
            if guess:
                message += f" Did you mean '{guess}'?"
            return continue_close(index + 1, [*lines, message], True)

        def close_selected(app: appbook.App) -> Result:
            if app.kind == "web":
                message = (
                    f"{app.name} is a website, so it's a tab, not a program. "
                    "I can't close tabs yet."
                )
                return continue_close(index + 1, [*lines, message], True)
            system = plat.current()
            process = app.process if system.key == "windows" else None
            if system.key == "windows":
                success_message = f"Closed {app.name}."
            else:
                success_message = (
                    f"Asked {app.name} to close. "
                    "(If it has unsaved work, it will ask you first.)"
                )
            closed = lambda: continue_close(  # noqa: E731
                index + 1, [*lines, success_message], failed
            )
            try:
                system.close_app(app.launch_name(system.key), process or None)
                return closed()
            except plat.CloseAppError as error:
                return _handle_close_error(
                    app, error, closed, force=False, elevated=False
                )
            except plat.PlatformError as error:
                return continue_close(index + 1, [*lines, str(error)], True)

        if len(matches) > 1:
            return _choose_app(matches, name, close_selected)
        return close_selected(matches[0])

    return continue_close(0, [], False)


def _handle_close_error(
    app: appbook.App,
    error: plat.CloseAppError,
    on_closed,
    *,
    force: bool,
    elevated: bool,
) -> Result:
    if error.reason == "cancelled":
        return Result.fail("Cancelled.")
    if error.reason == "access-denied":
        if elevated:
            return Result.fail(str(error))
        return Result.asking(Ask.yes_no(
            f"Windows denied permission to close {app.name}. "
            "Run only this taskkill through the normal Windows UAC prompt?",
            lambda: _retry_close_app(
                app, on_closed, force=force, elevated=True
            ),
            lambda: Result.fail("Cancelled."),
        ))
    if error.reason == "still-running":
        if force:
            return Result.fail(str(error))
        return Result.asking(Ask.yes_no(
            f"{app.name} is still running. Force close it?",
            lambda: _retry_close_app(
                app, on_closed, force=True, elevated=False
            ),
            lambda: Result.fail("Cancelled."),
        ))
    return Result.fail(str(error))


def _retry_close_app(
    app: appbook.App,
    on_closed,
    *,
    force: bool,
    elevated: bool,
) -> Result:
    system = plat.current()
    process = app.process if system.key == "windows" else None
    try:
        system.close_app_with_options(
            app.launch_name(system.key),
            process or None,
            force=force,
            elevated=elevated,
        )
    except plat.CloseAppError as error:
        return _handle_close_error(
            app, error, on_closed, force=force, elevated=elevated
        )
    except plat.PlatformError as error:
        return Result.fail(str(error))
    return on_closed()


# --- adding and removing your own apps ----------------------------------------


def _valid_name(name: str) -> bool:
    return bool(name) and not any(ch in name for ch in "[]\".'\\/ ")


@command("add")
def add(intent: Intent) -> Result:
    """add app <path or link> [as <name>]   |   add website <url> [as <name>]"""
    bad = reject_options(intent, {"as"})
    if bad:
        return bad
    what = intent.args[0].lower() if intent.args else ""
    if what not in ("app", "website", "link") or len(intent.args) < 2:
        return Result.fail(ADD_USAGE)
    if len(intent.args) > 2:
        return quote_hint(intent, intent.args[1:])

    target, name = intent.args[1], intent.options.get("as")
    if what in ("website", "link") or "://" in target:
        return _add_website(target, name)
    return _add_app(target, name)


def _prepare(name: str) -> "tuple[str, str] | Result":
    name = name.strip().lower()
    if not _valid_name(name):
        return Result.fail(f"'{name}' isn't a name I can use. Pick one simple word, like: as spotify")
    try:
        mine = appbook.AppBook.load([appbook.USER_FILE])
        builtin = appbook.get_book().find(name)
    except appbook.AppConfigError as error:
        return Result.fail(str(error))
    if mine.find(name):
        return Result.fail(f"You already added '{name}'. To replace it: remove app {name}")
    return name, (" This replaces the built-in one." if builtin else "")


def _save(name: str, fields: dict[str, str], actions: dict[str, str] | None, note: str) -> Result:
    try:
        appbook.append_user_section(name, fields, actions)
    except OSError as error:
        return Result.fail(f"I couldn't save that: {error}")
    hint = f"Try: open {name}"
    if actions and "search" in actions:
        hint += f'   or: open {name} search "something"'
    if fields.get("role") == "browser":
        hint += f"   or: open youtube in {name}"
    return Result.success(f"Added {name}. {hint}.{note}")


def _add_app(target: str, name: str | None) -> Result:
    path = paths.resolve_existing(target)
    if path is not None and (path.is_file() or path.suffix == ".app"):
        launch, default = str(path.resolve()), path.stem
    elif shutil.which(target):
        launch, default = target, Path(target).stem
    else:
        return not_found(target)

    prepared = _prepare(name or default.replace(" ", "-"))
    if isinstance(prepared, Result):
        return prepared
    chosen, note = prepared
    key = plat.current().key

    def as_browser() -> Result:
        return _ask_search_engine(chosen, {"type": "app", key: launch, "role": "browser"}, note)

    def as_other() -> Result:
        return _save(chosen, {"type": "app", key: launch}, None, note)

    return Result.asking(Ask(
        f"Please choose an app type for {chosen}:\n  1. browser\n  2. other app",
        [
            Choice("1", frozenset({"1", "one", "browser", "a browser"}), as_browser),
            Choice("2", frozenset({"2", "two", "other", "other app", "app", "none", "normal"}), as_other),
        ],
        hint_text="1 / 2",
    ))


def _ask_search_engine(name: str, fields: dict[str, str], note: str) -> Result:
    lines = [f"  {i}. {label}" for i, (label, _) in enumerate(SEARCH_ENGINES, start=1)]
    lines.append(f"  {len(SEARCH_ENGINES) + 1}. none")
    choices = []
    for number, (label, url) in enumerate(SEARCH_ENGINES, start=1):
        words = frozenset({str(number), label, label.split()[0]})
        choices.append(Choice(str(number), words, lambda url=url: _save(name, fields, {"search": url}, note)))
    none = frozenset({str(len(SEARCH_ENGINES) + 1), "none", "no", "skip", "nope"})
    choices.append(Choice(str(len(SEARCH_ENGINES) + 1), none, lambda: _save(name, fields, None, note)))
    hint = " / ".join(c.label for c in choices)
    return Result.asking(Ask(
        f"Which search should 'open {name} search ...' use?\n" + "\n".join(lines), choices, hint_text=hint
    ))


@command("uninstall")
def uninstall(intent: Intent) -> Result:
    """uninstall <app>"""
    bad = reject_options(intent, set())
    if bad:
        return bad
    if len(intent.args) != 1:
        return Result.fail("Try: uninstall <app>")
    try:
        book = appbook.get_book()
    except appbook.AppConfigError as error:
        return Result.fail(str(error))
    matches = book.find_matches(intent.args[0])
    if not matches:
        guess = book.suggest(intent.args[0])
        hint = f" Did you mean '{guess}'?" if guess else ""
        return Result.fail(f"I don't know an app called '{intent.args[0]}'.{hint}")
    if len(matches) > 1:
        return _choose_app(matches, intent.args[0], _ask_uninstall)
    app = matches[0]
    return _ask_uninstall(app)


@command("app")
def app_settings(intent: Intent) -> Result:
    """app settings <name>   |   app config <name>"""
    bad = reject_options(intent, set())
    if bad:
        return bad
    if len(intent.args) != 2 or intent.args[0].lower() not in {"settings", "config"}:
        return Result.fail("Try: app settings <name>")
    try:
        book = appbook.get_book()
        user_book = appbook.AppBook.load([appbook.USER_FILE])
    except appbook.AppConfigError as error:
        return Result.fail(str(error))
    matches = book.find_matches(intent.args[1])
    if not matches:
        guess = book.suggest(intent.args[1])
        hint = f" Did you mean '{guess}'?" if guess else ""
        return Result.fail(f"I don't know an app called '{intent.args[1]}'.{hint}")
    if len(matches) > 1:
        return _choose_app(
            matches, intent.args[1],
            lambda selected: _configure_app(selected, user_book),
        )
    return _configure_app(matches[0], user_book)


def _configure_app(app: appbook.App, user_book: appbook.AppBook) -> Result:
    if app.kind != "app":
        return Result.fail(f"{app.name} is a website, not an app.")
    if user_book.find(app.name) is None:
        return Result.fail(f"I can only change settings for apps you added yourself.")

    current = "browser" if app.role == "browser" else "other app"
    return Result.asking(Ask(
        f"Please choose a type for {app.name} (currently {current}):\n"
        "  1. browser\n  2. other app",
        [
            Choice("browser", frozenset({"1", "one", "browser"}),
                   lambda: _ask_settings_search_engine(app)),
            Choice("other app", frozenset({"2", "two", "other", "other app", "app"}),
                   lambda: _save_app_settings(app.name, browser=False, search_url=None)),
        ],
        hint_text="browser / other app",
    ))


def _ask_settings_search_engine(app: appbook.App) -> Result:
    lines = [f"  {i}. {label}" for i, (label, _) in enumerate(SEARCH_ENGINES, start=1)]
    lines.append(f"  {len(SEARCH_ENGINES) + 1}. none")
    choices = []
    for number, (label, url) in enumerate(SEARCH_ENGINES, start=1):
        words = frozenset({str(number), label, label.split()[0]})
        choices.append(Choice(
            label,
            words,
            lambda url=url: _save_app_settings(app.name, browser=True, search_url=url),
        ))
    none = frozenset({str(len(SEARCH_ENGINES) + 1), "none", "no", "skip", "nope"})
    choices.append(Choice(
        "none", none,
        lambda: _save_app_settings(app.name, browser=True, search_url=None),
    ))
    return Result.asking(Ask(
        f"Which search should 'open {app.name} search ...' use?\n" + "\n".join(lines),
        choices,
    ))


def _save_app_settings(name: str, *, browser: bool, search_url: str | None) -> Result:
    try:
        saved = appbook.update_user_app_settings(
            name, browser=browser, search_url=search_url
        )
    except OSError as error:
        return Result.fail(f"I couldn't save those settings: {error}")
    if not saved:
        return Result.fail(f"I couldn't find an app you added called '{name}'.")
    return Result.success(f"Updated settings for {name}.")


def _ask_uninstall(app: appbook.App) -> Result:
    if app.kind != "app":
        return Result.fail(f"{app.name} is a website, not an installed app.")
    system = plat.current()
    if app.system and system.key == "windows":
        return Result.fail(f"I can't uninstall the Windows system app {app.name}.")
    if not system.supports_uninstall:
        platform_name = {"linux": "Linux", "mac": "macOS"}.get(system.key, system.key)
        return Result.fail(f"App uninstall isn't supported on {platform_name}.")

    def run() -> Result:
        system = plat.current()
        try:
            system.uninstall_app(
                app.name, app.launch_name(system.key), app.process or None
            )
        except plat.PlatformError as error:
            return Result.fail(str(error))
        return Result.success(f"Started the system uninstaller for {app.name}.")

    return Result.asking(Ask.yes_no(
        f"Uninstall {app.name} using the system uninstaller?", run
    ))


def _add_website(target: str, name: str | None) -> Result:
    url = target if "://" in target else f"https://{target}"
    host = urlparse(url).hostname
    if not host:
        return Result.fail(f"'{target}' doesn't look like a web address.")

    prepared = _prepare(name or host.removeprefix("www.").split(".")[0])
    if isinstance(prepared, Result):
        return prepared
    chosen, note = prepared
    fields = {"type": "web", "home": url}

    prompt = (
        f"Does {chosen} have a search page? Paste its search address, using {{query}} "
        f"where the search words go (like https://example.com/search?q={{query}}), or say no."
    )

    def read(text: str) -> Result:
        if clean_answer(text) in NO_WORDS:
            return _save(chosen, fields, None, note)
        address = text.strip()
        if "{query}" in address and "://" in address:
            return _save(chosen, fields, {"search": address}, note)
        return Result.asking(Ask.text(
            "That address needs {query} in it, where the search words go. Try again, or say no.", read
        ))

    return Result.asking(Ask.text(prompt, read))


@command("remove")
def remove(intent: Intent) -> Result:
    """remove app <name>   |   remove <file>  (same as delete)"""
    if not (intent.args and intent.args[0].lower() in ("app", "website", "link")):
        return delete(intent)

    bad = reject_options(intent, set())
    if bad:
        return bad
    if len(intent.args) != 2:
        return Result.fail("Try: remove app spotify")

    name = intent.args[1].lower()
    try:
        book = appbook.get_book()
        matches = book.find_matches(name)
    except appbook.AppConfigError as error:
        return Result.fail(str(error))

    if len(matches) > 1:
        return _choose_app(matches, name, _remove_selected_app)
    if matches:
        return _remove_selected_app(matches[0])
    return Result.fail(f"I don't have an app called '{name}'.")


def _remove_selected_app(app: appbook.App) -> Result:
    if app.system:
        return Result.fail("Windows system apps can't be removed from Shelly.")
    if appbook.remove_user_section(app.name):
        return Result.success(f"Removed {app.name}.")
    return Result.fail(
        f"'{app.name}' is built in, so I can only remove apps you added yourself."
    )
