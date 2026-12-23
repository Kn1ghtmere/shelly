from pathlib import Path

from .. import platform as plat
from ..core import appbook, paths, transfer
from ..core.intent import Intent
from ..core.registry import command
from ..core.result import Ask, Choice, Result
from ._common import locate_or_fail, reject_options, source_items_of


@command("delete")
def delete(intent: Intent) -> Result:
    """delete <thing> [and <thing>]   -- moves it to the trash, after asking"""
    if intent.args and intent.args[0].lower() in ("app", "website", "link"):
        from .apps import remove

        return remove(intent)

    bad = reject_options(intent, {"in"})
    if bad:
        return bad
    if (
        len(intent.args) == 1
        and not intent.containers.get("")
        and not intent.arg_is_quoted(0)
        and not (intent.args[0].isascii() and intent.args[0].isdigit())
    ):
        try:
            apps = [
                app for app in appbook.get_book().find_matches(intent.args[0])
                if app.kind == "app"
            ]
        except appbook.AppConfigError as error:
            return Result.fail(str(error))
        if apps:
            from .apps import _ask_uninstall, _choose_app

            found = paths.locate(intent.args[0])
            if isinstance(found, Path):
                if len(apps) == 1 and apps[0].system:
                    return _delete_items(intent)
                if len(apps) > 1:
                    choices = [
                        Choice(
                            str(index),
                            frozenset({str(index), app.name.casefold(),
                                       app.name.replace("-", " ").replace("_", " ").casefold()}),
                            lambda app=app: _ask_uninstall(app),
                        )
                        for index, app in enumerate(apps, start=1)
                    ]
                    choices.append(Choice(
                        "file or folder",
                        frozenset({
                            str(len(apps) + 1), "file", "folder", "file or folder"
                        }),
                        lambda: _delete_items(intent),
                    ))
                    app_lines = [
                        f"  {index}. {app.name.replace('-', ' ').replace('_', ' ')}"
                        for index, app in enumerate(apps, start=1)
                    ]
                    return Result.asking(Ask(
                        f"I found apps and a file or folder named '{found.name}'. "
                        "Which one do you mean?\n"
                        + "\n".join([*app_lines, f"  {len(apps) + 1}. file or folder"]),
                        choices,
                        hint_text=" / ".join(choice.label for choice in choices),
                    ))
                return Result.asking(Ask(
                    f"I found both the app '{apps[0].name}' and a file or folder named "
                    f"'{found.name}'. Which one do you mean?",
                    [
                        Choice("app", frozenset({"app", "program", "uninstall"}),
                               lambda: _ask_uninstall(apps[0])),
                        Choice("file or folder", frozenset({"file", "folder", "file or folder"}),
                               lambda: _delete_items(intent)),
                    ],
                    hint_text="app / file or folder",
                ))
            if len(apps) > 1:
                return _choose_app(apps, intent.args[0], _ask_uninstall)
            return _ask_uninstall(apps[0])
    return _delete_items(intent)


def _delete_items(intent: Intent) -> Result:
    names = source_items_of(intent)
    if isinstance(names, Result):
        return names
    if not names:
        return Result.fail("Delete what? For example: delete old.txt")

    items: list[Path] = []
    for name, quoted in names:
        found = locate_or_fail(
            name, intent.containers.get("", []),
            quoted=quoted,
            chain_quoted=intent.quoted_containers.get(""),
        )
        if isinstance(found, Result):
            return found
        item = transfer.absolute(found)
        if paths.is_protected(item):
            return Result.fail(f"'{item.name}' is an important folder, so I won't delete it.")
        items.append(item)

    if len(items) == 1:
        what = f"the folder '{items[0].name}' and everything in it" if items[0].is_dir() else f"'{items[0].name}'"
    else:
        what = f"these {len(items)} things ({', '.join(i.name for i in items)})"
    return Result.asking(Ask.yes_no(f"Move {what} to the trash?", lambda: _trash(items)))


def _trash(items: list[Path]) -> Result:
    done = []
    for item in items:
        try:
            plat.current().trash(item)
        except plat.PlatformError as error:
            lines = [f"Moved {i.name} to the trash." for i in done]
            return Result.fail("\n".join([*lines, str(error)]))
        done.append(item)
    names = items[0].name if len(items) == 1 else f"{len(items)} things"
    return Result.success(f"Moved {names} to the trash. You can restore it from there.")
