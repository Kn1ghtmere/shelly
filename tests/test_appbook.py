import pytest

from shelly.core import appbook
from shelly.core.appbook import DEFAULT_FILE, Action, AppBook, AppConfigError


@pytest.fixture
def book():
    return AppBook.load([DEFAULT_FILE])


def test_default_apps_load(book):
    youtube = book.find("youtube")
    assert youtube.kind == "web"
    assert set(youtube.actions) == {"search", "play"}


def test_aliases_and_case(book):
    assert book.find("YT").name == "youtube"


def test_app_lookup_ignores_case_spaces_hyphens_and_underscores(book):
    assert book.find("TASK MANAGER").name == "task-manager"
    assert book.find("taskmanager").name == "task-manager"
    assert book.find("task-manager").name == "task-manager"
    assert book.find("task_manager").name == "task-manager"


def test_exact_app_spelling_wins_over_normalized_collision(tmp_path):
    file = tmp_path / "apps.toml"
    file.write_text(
        '[task-manager]\ntype = "app"\n'
        '[taskmanager]\ntype = "app"\n',
        encoding="utf-8",
    )
    book = AppBook.load([file])

    assert book.find("task-manager").name == "task-manager"
    assert book.find_matches("task_manager") == [
        book.find("task-manager"), book.find("taskmanager")
    ]
    assert book.find("task_manager") is None


def test_exact_app_name_wins_over_an_exact_alias_collision(tmp_path):
    file = tmp_path / "apps.toml"
    file.write_text(
        '[task-manager]\ntype = "app"\n'
        '[other]\ntype = "app"\naliases = ["task-manager"]\n',
        encoding="utf-8",
    )
    book = AppBook.load([file])

    assert book.find("task-manager").name == "task-manager"


def test_find_prefix_resolves_multiword_app_alias(book):
    matches, consumed = book.find_prefix(["task", "manager", "search"])
    assert [app.name for app in matches] == ["task-manager"]
    assert consumed == 2


def test_windows_system_apps_are_builtin_and_marked(book):
    expected = {
        "task-manager": ("taskmgr.exe", ("taskmgr",)),
        "file-explorer": ("explorer.exe", ("explorer", "file manager", "files")),
        "settings": ("ms-settings:", ("windows settings",)),
        "control-panel": ("control.exe", ("control panel",)),
        "notepad": ("notepad", ("editor",)),
        "calculator": ("calc", ("calc",)),
        "paint": ("mspaint.exe", ()),
        "command-prompt": ("cmd.exe", ("cmd", "command prompt")),
        "powershell": ("powershell.exe", ()),
        "snipping-tool": ("SnippingTool.exe", ("snippingtool", "snip")),
        "registry-editor": ("regedit.exe", ("regedit", "registry editor")),
        "device-manager": ("devmgmt.msc", ("devmgmt", "device manager")),
    }
    for name, (launch, aliases) in expected.items():
        app = book.find(name)
        assert app.system
        assert app.windows_only == (name not in {"notepad", "calculator"})
        assert app.launch_name("windows") == launch
        for alias in aliases:
            assert book.find(alias) is app


def test_desktop_app_names_differ_per_os(book):
    chrome = book.find("chrome")
    assert chrome.launch_name("windows") == "chrome"
    assert chrome.launch_name("mac") == "Google Chrome"
    assert book.find("firefox").launch_name("linux") == "firefox"


def test_query_is_url_encoded():
    action = Action("search", "https://x.test/?q={query}")
    assert action.build("ben 10 & friends") == "https://x.test/?q=ben+10+%26+friends"


def test_suggests_close_names(book):
    assert book.suggest("yotube") == "youtube"
    assert book.suggest("zzzzzz") is None


def test_user_file_overrides_and_adds(tmp_path):
    mine = tmp_path / "apps.toml"
    mine.write_text(
        '[youtube]\ntype = "web"\nhome = "https://mine.test"\n\n'
        '[notes]\ntype = "app"\nname = "obsidian"\n'
    )
    book = AppBook.load([DEFAULT_FILE, mine])
    assert book.find("youtube").home == "https://mine.test"
    assert book.find("notes").launch_name("windows") == "obsidian"
    assert book.find("google") is not None


def test_missing_user_file_is_fine(tmp_path):
    assert AppBook.load([DEFAULT_FILE, tmp_path / "nope.toml"]).find("youtube")


def test_broken_toml_names_the_file(tmp_path):
    bad = tmp_path / "apps.toml"
    bad.write_text("[youtube\n")
    with pytest.raises(AppConfigError, match="apps.toml"):
        AppBook.load([bad])


def test_web_app_needs_a_home(tmp_path):
    bad = tmp_path / "apps.toml"
    bad.write_text('[thing]\ntype = "web"\n')
    with pytest.raises(AppConfigError, match="home"):
        AppBook.load([bad])


def test_action_needs_a_url(tmp_path):
    bad = tmp_path / "apps.toml"
    bad.write_text('[thing]\ntype = "web"\nhome = "https://x.test"\n[thing.actions.go]\nnote = "hi"\n')
    with pytest.raises(AppConfigError, match="needs a url"):
        AppBook.load([bad])


def test_update_user_app_settings_preserves_other_app_fields(tmp_path):
    file = tmp_path / "apps.toml"
    file.write_text(
        "[custom]\n"
        "type = 'app'\n"
        "windows = 'custom.exe'\n"
        "aliases = ['mine']\n"
        "process = 'custom.exe'\n\n"
        "[other]\n"
        "type = 'app'\n"
        "windows = 'other.exe'\n"
    )

    assert appbook.update_user_app_settings(
        "custom", browser=True, search_url="https://example.test/?q={query}", file=file
    )
    updated = AppBook.load([file]).find("mine")
    assert updated.role == "browser"
    assert updated.launch_name("windows") == "custom.exe"
    assert updated.process == "custom.exe"
    assert updated.actions["search"].url == "https://example.test/?q={query}"

    assert appbook.update_user_app_settings(
        "custom", browser=False, search_url=None, file=file
    )
    updated = AppBook.load([file]).find("custom")
    assert updated.role == ""
    assert updated.actions == {}
    assert AppBook.load([file]).find("other").launch_name("windows") == "other.exe"


def test_update_user_app_settings_missing_entry(tmp_path):
    file = tmp_path / "apps.toml"
    file.write_text("[other]\ntype = 'app'\n")
    assert not appbook.update_user_app_settings(
        "missing", browser=True, search_url=None, file=file
    )
