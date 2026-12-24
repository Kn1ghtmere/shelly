import json
import subprocess
import sys
import ctypes
from ctypes import wintypes
from types import SimpleNamespace
from pathlib import Path, PurePosixPath
import pytest

from shelly.platform import base, linux, mac, windows
from shelly.platform.base import CloseAppError, PlatformError


class Runner:
    """Stands in for subprocess.run: records commands, returns a chosen exit code."""

    def __init__(self, code=lambda cmd: 0):
        self.calls, self.code = [], code

    def __call__(self, cmd, **kwargs):
        self.calls.append(cmd)
        return subprocess.CompletedProcess(cmd, self.code(cmd), "", "")


# --- Windows ---------------------------------------------------------------------------------------


@pytest.fixture
def win(monkeypatch):
    system = windows.WindowsPlatform()
    system.pressed = []
    monkeypatch.setattr(system, "_press", lambda code, times=1: system.pressed.append((code, times)))
    return system


@pytest.fixture
def no_window_focus(monkeypatch):
    monkeypatch.setattr(windows, "_safe_window_snapshot", lambda: {})
    monkeypatch.setattr(windows, "_focus_opened", lambda *_args: None)


def test_windows_media_keys(win):
    for action, key in [("play", 0xB3), ("pause", 0xB3), ("next", 0xB0), ("previous", 0xB1), ("stop", 0xB2)]:
        win.pressed.clear()
        win.media(action)
        assert win.pressed == [(key, 1)]


def test_windows_volume_goes_to_zero_then_up(win):
    assert win.set_volume(50, music_only=True) == "system volume"
    assert win.pressed == [(0xAE, 50), (0xAF, 25)]
    win.pressed.clear()
    win.set_volume(15, False)
    assert win.pressed == [(0xAE, 50), (0xAF, 8)]


def test_windows_close_uses_taskkill(monkeypatch):
    run = Runner()
    monkeypatch.setattr(windows.subprocess, "run", run)
    process_snapshots = iter([
        [(1, "notepad.exe")], [],
        [(2, "brave.exe")], [],
        [(3, "CalculatorApp.exe")], [],
    ])
    monkeypatch.setattr(windows, "_process_entries", lambda: next(process_snapshots))
    system = windows.WindowsPlatform()
    system.close_app("notepad")
    system.close_app(r"C:\Program Files\Brave\brave.exe")
    system.close_app("calc", "CalculatorApp.exe")
    assert [c[2] for c in run.calls] == ["notepad.exe", "brave.exe", "CalculatorApp.exe"]
    assert run.calls[0][:2] == ["taskkill", "/IM"]
    assert "/F" not in run.calls[0]  # politely, not by force


def test_windows_close_when_not_running(monkeypatch):
    monkeypatch.setattr(windows, "_process_entries", lambda: [])
    monkeypatch.setattr(
        windows.subprocess, "run",
        lambda *_args, **_kwargs: pytest.fail("must not taskkill an absent process"),
    )
    with pytest.raises(CloseAppError, match="notepad.exe") as error:
        windows.WindowsPlatform().close_app("notepad")
    assert error.value.reason == "not-running"


def test_windows_close_does_not_call_an_unreadable_process_list_not_running(monkeypatch):
    def unavailable():
        raise OSError(5, "access denied")

    monkeypatch.setattr(windows, "_process_entries", unavailable)

    with pytest.raises(CloseAppError, match="couldn't check") as error:
        windows.WindowsPlatform().close_app("Discord.exe")

    assert error.value.reason == "unknown"


def test_windows_close_distinguishes_access_denied_by_exit_code(monkeypatch):
    monkeypatch.setattr(
        windows, "_process_entries", lambda: [(21, "Discord.exe")]
    )
    monkeypatch.setattr(windows.subprocess, "run", Runner(lambda _cmd: 5))

    with pytest.raises(CloseAppError) as error:
        windows.WindowsPlatform().close_app("Discord.exe")

    assert error.value.reason == "access-denied"
    assert "don't see" not in str(error.value)


def test_windows_close_reports_other_taskkill_failures_numerically(monkeypatch):
    monkeypatch.setattr(
        windows, "_process_entries", lambda: [(21, "Discord.exe")]
    )
    monkeypatch.setattr(windows.subprocess, "run", Runner(lambda _cmd: 87))

    with pytest.raises(CloseAppError, match="exit code 87") as error:
        windows.WindowsPlatform().close_app("Discord.exe")

    assert error.value.reason == "failed"


def test_windows_close_reports_success_only_after_process_exits(monkeypatch):
    snapshots = iter([[(21, "Discord.exe")], [(21, "Discord.exe")]])
    monkeypatch.setattr(windows, "_process_entries", lambda: next(snapshots))
    monkeypatch.setattr(windows.subprocess, "run", Runner())

    with pytest.raises(CloseAppError, match="still running") as error:
        windows.WindowsPlatform().close_app("Discord.exe")

    assert error.value.reason == "still-running"


def test_windows_force_close_uses_taskkill_force_and_verifies_exit(monkeypatch):
    snapshots = iter([[(21, "Discord.exe")], []])
    monkeypatch.setattr(windows, "_process_entries", lambda: next(snapshots))
    run = Runner()
    monkeypatch.setattr(windows.subprocess, "run", run)

    windows.WindowsPlatform().close_app_with_options("Discord.exe", force=True)

    assert run.calls == [["taskkill", "/F", "/T", "/IM", "Discord.exe"]]


def test_windows_force_close_waits_for_delayed_process_exit(monkeypatch):
    snapshots = iter([
        [(21, "Discord.exe")],
        [(21, "Discord.exe")],
        [(21, "Discord.exe")],
        [(21, "Discord.exe")],
        [],
    ])
    monkeypatch.setattr(windows, "_process_entries", lambda: next(snapshots))
    run = Runner()
    monkeypatch.setattr(windows.subprocess, "run", run)
    clock = [0.0]
    sleeps = []
    monkeypatch.setattr(windows.time, "monotonic", lambda: clock[0])

    def sleep(seconds):
        sleeps.append(seconds)
        clock[0] += seconds

    monkeypatch.setattr(windows.time, "sleep", sleep)

    windows.WindowsPlatform().close_app_with_options("Discord.exe", force=True)

    assert run.calls == [["taskkill", "/F", "/T", "/IM", "Discord.exe"]]
    assert sleeps == [0.2, 0.2, 0.2]


def test_windows_force_close_fails_clearly_after_timeout(monkeypatch):
    monkeypatch.setattr(
        windows, "_process_entries", lambda: [(21, "Discord.exe")]
    )
    monkeypatch.setattr(windows.subprocess, "run", Runner())
    clock = [0.0]
    sleeps = []
    monkeypatch.setattr(windows.time, "monotonic", lambda: clock[0])

    def sleep(seconds):
        sleeps.append(seconds)
        clock[0] += seconds

    monkeypatch.setattr(windows.time, "sleep", sleep)

    with pytest.raises(CloseAppError, match="still running.*restarted") as error:
        windows.WindowsPlatform().close_app_with_options("Discord.exe", force=True)

    assert error.value.reason == "still-running"
    assert len(sleeps) == 25


def test_windows_elevated_close_runs_only_the_confirmed_taskkill(monkeypatch):
    snapshots = iter([[(21, "Discord.exe")], []])
    monkeypatch.setattr(windows, "_process_entries", lambda: next(snapshots))
    calls = []
    monkeypatch.setattr(
        windows, "_run_elevated_taskkill",
        lambda image, force: calls.append((image, force)) or 0,
    )
    monkeypatch.setattr(
        windows.subprocess, "run",
        lambda *_args, **_kwargs: pytest.fail("elevated taskkill must use ShellExecute"),
    )

    windows.WindowsPlatform().close_app_with_options(
        "Discord.exe", elevated=True, force=True
    )

    assert calls == [("Discord.exe", True)]


def test_elevated_taskkill_uses_the_windows_runas_prompt(monkeypatch):
    captured = {}

    class Api:
        def __init__(self, function):
            self.function = function

        def __call__(self, *args):
            return self.function(*args)

    class Shell32:
        def __init__(self):
            self.ShellExecuteExW = Api(self._shell_execute)

        @staticmethod
        def _shell_execute(pointer):
            info = pointer._obj
            captured["verb"] = info.lpVerb
            captured["file"] = info.lpFile
            captured["parameters"] = info.lpParameters
            info.hProcess = 321
            return True

    class Kernel32:
        def __init__(self):
            self.WaitForSingleObject = Api(self._wait)
            self.GetExitCodeProcess = Api(self._get_exit_code)
            self.CloseHandle = Api(self._close_handle)

        @staticmethod
        def _wait(handle, timeout):
            captured["wait"] = (handle, timeout)
            return 0

        @staticmethod
        def _get_exit_code(_handle, pointer):
            ctypes.cast(pointer, ctypes.POINTER(wintypes.DWORD)).contents.value = 0
            return True

        @staticmethod
        def _close_handle(handle):
            captured["closed_handle"] = handle
            return True

    monkeypatch.setattr(
        ctypes, "WinDLL",
        lambda library, **_kwargs: Shell32() if library == "shell32" else Kernel32(),
        raising=False,
    )

    result = windows._run_elevated_taskkill("Discord.exe", force=True)

    assert result == 0
    assert captured["verb"] == "runas"
    assert captured["file"].lower().endswith(r"\system32\taskkill.exe")
    assert captured["parameters"] == '/F /T /IM Discord.exe'
    assert captured["wait"][1] == 0xFFFFFFFF


def test_elevated_taskkill_maps_uac_cancellation(monkeypatch):
    class Api:
        argtypes = None
        restype = None

        @staticmethod
        def __call__(_pointer):
            return False

    class Shell32:
        ShellExecuteExW = Api()

    monkeypatch.setattr(
        ctypes, "WinDLL", lambda *_args, **_kwargs: Shell32(), raising=False
    )
    monkeypatch.setattr(ctypes, "get_last_error", lambda: 1223, raising=False)

    with pytest.raises(CloseAppError, match="Cancelled") as error:
        windows._run_elevated_taskkill("Discord.exe", force=False)

    assert error.value.reason == "cancelled"


def test_windows_close_explorer_will_not_kill_the_desktop(monkeypatch):
    monkeypatch.setattr(
        windows.subprocess, "run",
        lambda *_args, **_kwargs: pytest.fail("explorer must never be killed"),
    )

    with pytest.raises(PlatformError, match="desktop and taskbar"):
        windows.WindowsPlatform().close_app("explorer", "explorer.exe")


def test_windows_console_app_launch_is_detached(monkeypatch, no_window_focus):
    calls = []

    def startfile(name):
        pytest.fail("PATH command should launch without using the shell")

    monkeypatch.setattr(windows.os, "startfile", startfile, raising=False)
    monkeypatch.setattr(windows.shutil, "which", lambda name: r"C:\VS Code\bin\code.cmd")
    monkeypatch.setattr(windows.subprocess, "Popen", lambda *args, **kwargs: calls.append((args, kwargs)))

    windows.WindowsPlatform().open_app("code")

    assert calls[0][0] == ([r"C:\VS Code\bin\code.cmd"],)
    assert calls[0][1] == {
        "stdin": windows.subprocess.DEVNULL,
        "stdout": windows.subprocess.DEVNULL,
        "stderr": windows.subprocess.DEVNULL,
        "creationflags": windows._DETACHED_PROCESS,
    }


def test_windows_open_helpers_do_not_create_console_windows(monkeypatch, tmp_path):
    calls = []
    monkeypatch.setattr(
        windows.subprocess,
        "Popen",
        lambda *args, **kwargs: calls.append((args, kwargs)),
    )

    windows._launch_with_shell_on_elevation(
        ["browser.exe", "https://example.test"],
        "browser.exe",
        "browser",
    )
    windows.WindowsPlatform().reveal(tmp_path / "file.txt")

    assert len(calls) == 2
    for _args, kwargs in calls:
        assert kwargs["stdin"] is windows.subprocess.DEVNULL
        assert kwargs["stdout"] is windows.subprocess.DEVNULL
        assert kwargs["stderr"] is windows.subprocess.DEVNULL
        assert kwargs["creationflags"] == windows._DETACHED_PROCESS


def test_windows_app_uses_shell_when_not_on_path(monkeypatch, no_window_focus):
    opened = []
    monkeypatch.setattr(windows.shutil, "which", lambda name: None)
    monkeypatch.setattr(windows, "_find_exe", lambda name: None)
    monkeypatch.setattr(windows.os, "startfile", opened.append, raising=False)

    windows.WindowsPlatform().open_app("calculator")

    assert opened == ["calculator"]


def test_windows_resolves_discord_shortcut_launcher_process(monkeypatch, tmp_path):
    shortcut = tmp_path / "Discord.lnk"
    shortcut.touch()
    monkeypatch.setattr(
        windows, "_shortcut_details",
        lambda _path: (
            r"C:\Users\Dani\AppData\Local\Discord\Update.exe",
            '--processStart "Discord.exe"',
        ),
    )

    assert windows._shortcut_process_name(str(shortcut)) == "Discord.exe"


def test_windows_reads_shortcut_details_without_launching_them(monkeypatch, tmp_path):
    shortcut = tmp_path / "Discord.lnk"
    shortcut.touch()
    output = json.dumps({
        "target": r"C:\Apps\Update.exe",
        "arguments": "--processStart Discord.exe",
    })
    calls = []

    def run(command, **kwargs):
        calls.append((command, kwargs))
        return subprocess.CompletedProcess(command, 0, output, "")

    monkeypatch.setattr(windows.subprocess, "run", run)

    details = windows._shortcut_details(str(shortcut))

    assert details == (r"C:\Apps\Update.exe", "--processStart Discord.exe")
    assert calls[0][0][:3] == ["powershell", "-NoProfile", "-NonInteractive"]
    assert calls[0][1]["env"]["SHELLY_SHORTCUT"] == str(shortcut)


def test_windows_never_guesses_generic_update_exe_from_shortcut(monkeypatch, tmp_path):
    shortcut = tmp_path / "Discord.lnk"
    shortcut.touch()
    monkeypatch.setattr(
        windows, "_shortcut_details",
        lambda _path: (r"C:\Apps\Update.exe", ""),
    )

    with pytest.raises(CloseAppError, match="generic Update.exe") as error:
        windows._close_process_name(str(shortcut), None)
    assert error.value.reason == "process-unknown"


def test_windows_shortcut_open_focuses_the_real_app_process(monkeypatch, tmp_path):
    shortcut = tmp_path / "Discord.lnk"
    shortcut.touch()
    opened, focused = [], []
    monkeypatch.setattr(
        windows, "_shortcut_details",
        lambda _path: (r"C:\Apps\Update.exe", "--processStart Discord.exe"),
    )
    monkeypatch.setattr(windows, "_safe_window_snapshot", lambda: {1: 2})
    monkeypatch.setattr(
        windows, "_focus_process_name",
        lambda name, before: focused.append((name, before)),
    )
    monkeypatch.setattr(
        windows.os, "startfile", opened.append, raising=False
    )

    windows.WindowsPlatform().open_app(str(shortcut))

    assert opened == [str(shortcut)]
    assert focused == [("Discord.exe", {1: 2})]


def test_windows_retries_elevation_launch_through_shell_and_focuses(monkeypatch):
    executable = r"C:\Windows\System32\taskmgr.exe"
    opened, focused = [], []

    def requires_elevation(*_args, **_kwargs):
        error = OSError(740, "The requested operation requires elevation")
        error.winerror = 740
        raise error

    monkeypatch.setattr(windows.shutil, "which", lambda _name: executable)
    monkeypatch.setattr(windows.subprocess, "Popen", requires_elevation)
    monkeypatch.setattr(
        windows.os, "startfile", lambda path: opened.append(path), raising=False
    )
    monkeypatch.setattr(windows, "_safe_window_snapshot", lambda: {1: 2})
    monkeypatch.setattr(
        windows, "_focus_opened", lambda path, before: focused.append((path, before))
    )

    windows.WindowsPlatform().open_app("taskmgr.exe")

    assert opened == [executable]
    assert focused == [(executable, {1: 2})]


def test_windows_elevation_prompt_cancellation_is_plain(monkeypatch):
    def requires_elevation(*_args, **_kwargs):
        error = OSError(740, "requires elevation")
        error.winerror = 740
        raise error

    def cancelled(_path):
        error = OSError(1223, "The operation was canceled by the user")
        error.winerror = 1223
        raise error

    monkeypatch.setattr(windows.shutil, "which", lambda _name: "taskmgr.exe")
    monkeypatch.setattr(windows.subprocess, "Popen", requires_elevation)
    monkeypatch.setattr(windows.os, "startfile", cancelled, raising=False)

    with pytest.raises(PlatformError, match="^Cancelled\\.$"):
        windows.WindowsPlatform().open_app("taskmgr")


def test_windows_other_launch_error_is_readable(monkeypatch):
    def denied(*_args, **_kwargs):
        raise OSError(5, "Access is denied")

    monkeypatch.setattr(windows.shutil, "which", lambda _name: "taskmgr.exe")
    monkeypatch.setattr(windows.subprocess, "Popen", denied)

    with pytest.raises(PlatformError, match="I couldn't start 'taskmgr'.*Access is denied"):
        windows.WindowsPlatform().open_app("taskmgr")


def test_windows_browser_elevation_retry_keeps_focus_best_effort(monkeypatch):
    executable = r"C:\Apps\Browser\browser.exe"
    opened, focused = [], []

    def requires_elevation(*_args, **_kwargs):
        error = OSError(740, "requires elevation")
        error.winerror = 740
        raise error

    monkeypatch.setattr(windows, "_find_exe", lambda _app: executable)
    monkeypatch.setattr(windows.subprocess, "Popen", requires_elevation)
    monkeypatch.setattr(
        windows.os, "startfile",
        lambda path, arguments=None: opened.append((path, arguments)),
        raising=False,
    )
    monkeypatch.setattr(windows, "_safe_window_snapshot", lambda: {})
    monkeypatch.setattr(
        windows, "_focus_opened", lambda path, before: focused.append((path, before))
    )

    windows.WindowsPlatform().open_url_in("browser", "https://example.com")

    assert opened == [(executable, "https://example.com")]
    assert focused == [(executable, {})]


def test_windows_shell_launches_uri_and_msc_targets(monkeypatch, no_window_focus):
    opened = []
    monkeypatch.setattr(windows.shutil, "which", lambda _name: None)
    monkeypatch.setattr(windows, "_find_exe", lambda _name: None)
    monkeypatch.setattr(windows.os, "startfile", opened.append, raising=False)

    system = windows.WindowsPlatform()
    system.open_app("ms-settings:")
    system.open_app("devmgmt.msc")

    assert opened == ["ms-settings:", "devmgmt.msc"]


def test_windows_msc_focus_uses_the_mmc_window_process(monkeypatch):
    mmc = r"C:\Windows\System32\mmc.exe"
    focused = []
    monkeypatch.setattr(
        windows, "_find_exe", lambda name: mmc if name == "mmc.exe" else None
    )
    monkeypatch.setattr(windows, "_safe_window_snapshot", lambda: {1: 2})
    monkeypatch.setattr(
        windows, "_focus_opened", lambda path, before: focused.append((path, before))
    )
    monkeypatch.setattr(windows.os, "startfile", lambda _path: None, raising=False)

    windows.WindowsPlatform().open_app("devmgmt.msc")

    assert focused == [(mmc, {1: 2})]


def test_windows_console_system_apps_use_shell(monkeypatch, no_window_focus):
    opened = []
    monkeypatch.setattr(
        windows.shutil, "which",
        lambda name: r"C:\Windows\System32\cmd.exe" if name == "cmd.exe" else None,
    )
    monkeypatch.setattr(windows.os, "startfile", opened.append, raising=False)
    monkeypatch.setattr(
        windows.subprocess, "Popen",
        lambda *_args, **_kwargs: pytest.fail("console apps should use the shell"),
    )

    windows.WindowsPlatform().open_app("cmd.exe")

    assert opened == [r"C:\Windows\System32\cmd.exe"]


def test_windows_open_url_in_focuses_matching_browser(monkeypatch):
    calls = []
    executable = r"C:\Apps\Brave\brave.exe"
    monkeypatch.setattr(windows, "_find_exe", lambda _app: executable)
    monkeypatch.setattr(windows, "_safe_window_snapshot", lambda: {1: 10})
    monkeypatch.setattr(
        windows, "_focus_opened", lambda path, before: calls.append((path, before))
    )
    monkeypatch.setattr(windows.subprocess, "Popen", lambda *args, **kwargs: None)

    windows.WindowsPlatform().open_url_in("brave", "https://example.com")

    assert calls == [(executable, {1: 10})]


def test_windows_default_web_open_focuses_resolved_default_browser(monkeypatch):
    calls = []
    executable = r"C:\Apps\Browser\browser.exe"

    class FakeWindowsDefault:
        pass

    monkeypatch.setattr(
        windows.webbrowser, "WindowsDefault", FakeWindowsDefault, raising=False
    )
    monkeypatch.setattr(windows.webbrowser, "get", lambda: FakeWindowsDefault())
    monkeypatch.setattr(windows, "_default_url_executable", lambda: executable)
    monkeypatch.setattr(windows, "_safe_window_snapshot", lambda: {})
    monkeypatch.setattr(
        windows, "_focus_opened", lambda path, before: calls.append((path, before))
    )
    monkeypatch.setattr(base.webbrowser, "open", lambda url: calls.append(url) or True)

    windows.WindowsPlatform().open_url("https://example.com")

    assert calls == ["https://example.com", (executable, {})]


def test_windows_does_not_guess_when_custom_url_handler_is_selected(monkeypatch):
    calls = []
    monkeypatch.setattr(windows.webbrowser, "get", lambda: object())
    monkeypatch.setattr(
        windows, "_default_url_executable",
        lambda: pytest.fail("custom handlers must not use the Windows default"),
    )
    monkeypatch.setattr(windows, "_safe_window_snapshot", lambda: {})
    monkeypatch.setattr(
        windows, "_focus_opened", lambda *args: calls.append(args)
    )
    monkeypatch.setattr(base.webbrowser, "open", lambda _url: True)

    windows.WindowsPlatform().open_url("https://example.com")

    assert calls == []


def test_windows_open_succeeds_when_focus_apis_fail(monkeypatch):
    def unavailable():
        raise OSError("focus unavailable")

    monkeypatch.setattr(windows, "_find_exe", lambda _app: r"C:\Apps\app.exe")
    monkeypatch.setattr(windows.subprocess, "Popen", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(windows, "_window_processes", unavailable)

    windows.WindowsPlatform().open_url_in("app", "https://example.com")


def test_focus_chooses_a_new_window_for_the_matching_executable(monkeypatch):
    executable = r"C:\Apps\Browser\browser.exe"
    snapshots = iter([{100: 10, 200: 20}])
    monkeypatch.setattr(windows, "_window_processes", lambda: next(snapshots))
    monkeypatch.setattr(
        windows,
        "_process_image_path",
        lambda process_id: executable if process_id in {10, 20} else None,
    )
    focused = []
    monkeypatch.setattr(windows, "_activate_window", focused.append)

    windows._focus_opened(executable, {100: 10})

    assert focused == [200]


def test_focus_does_not_guess_between_multiple_matching_new_windows(monkeypatch):
    executable = r"C:\Apps\Browser\browser.exe"
    monkeypatch.setattr(windows, "_window_processes", lambda: {200: 20, 300: 30})
    monkeypatch.setattr(
        windows, "_process_image_path", lambda _process_id: executable
    )
    focused = []
    monkeypatch.setattr(windows, "_activate_window", focused.append)

    windows._focus_opened(executable, {})

    assert focused == []


def test_windows_activation_restores_only_minimised_windows(monkeypatch):
    calls = []
    state = {"minimised": True}
    user32 = SimpleNamespace(
        IsIconic=lambda _hwnd: state["minimised"],
        ShowWindow=lambda hwnd, command: calls.append(
            ("restore", hwnd, command)
        ),
        SetForegroundWindow=lambda hwnd: calls.append(("foreground", hwnd)) or True,
    )
    monkeypatch.setattr(windows, "_user32", lambda: user32)

    windows._activate_window(42)
    state["minimised"] = False
    windows._activate_window(43)

    assert calls == [
        ("restore", 42, windows._SW_RESTORE),
        ("foreground", 42),
        ("foreground", 43),
    ]


def test_windows_uninstall_uses_registry_command_without_shell(monkeypatch):
    class Key:
        def __init__(self, values=None, children=None):
            self.values = values or {}
            self.children = children or []

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    entry = Key({
        "DisplayName": "Brave",
        "UninstallString": '"C:\\Windows\\System32\\msiexec.exe" /I{BRAVE-ID}',
        "DisplayIcon": r"C:\Program Files\Brave\brave.exe",
    })
    root = Key(children=["BraveEntry"])

    class Winreg:
        HKEY_CURRENT_USER = 1
        HKEY_LOCAL_MACHINE = 2

        @staticmethod
        def OpenKey(hive, key):
            if key.endswith("Uninstall"):
                return root if hive == 1 else Key()
            if key == "BraveEntry":
                return entry
            raise OSError

        @staticmethod
        def EnumKey(key, index):
            if index >= len(key.children):
                raise OSError
            return key.children[index]

        @staticmethod
        def QueryValueEx(key, name):
            if name not in key.values:
                raise OSError
            return key.values[name], 1

    calls = []
    monkeypatch.setitem(sys.modules, "winreg", Winreg)
    monkeypatch.setattr(windows.subprocess, "Popen", lambda *args, **kwargs: calls.append((args, kwargs)))

    windows.WindowsPlatform().uninstall_app("brave", "brave", "brave.exe")

    assert calls[0][0] == (["C:\\Windows\\System32\\msiexec.exe", "/x{BRAVE-ID}"],)
    assert calls[0][1]["creationflags"] == windows._DETACHED_PROCESS


def test_windows_trash_uses_the_recycle_bin(monkeypatch, tmp_path):
    run = Runner()
    monkeypatch.setattr(windows.subprocess, "run", run)
    folder = tmp_path / "d"
    folder.mkdir()
    windows.WindowsPlatform().trash(folder)
    assert "SendToRecycleBin" in run.calls[0][-1] and "DeleteDirectory" in run.calls[0][-1]


def test_windows_trash_failure(monkeypatch, tmp_path):
    monkeypatch.setattr(windows.subprocess, "run", Runner(lambda cmd: 1))
    f = tmp_path / "f.txt"
    f.write_text("x")
    with pytest.raises(PlatformError, match="Recycle Bin"):
        windows.WindowsPlatform().trash(f)


def test_image_names():
    assert windows._image_name("notepad") == "notepad.exe"
    assert windows._image_name(r"C:\x\Brave.exe") == "Brave.exe"


def test_windows_display_icon_path_removes_icon_index():
    assert str(windows._display_icon_path(r'"C:\Apps\Cool App.exe",0')) == r"C:\Apps\Cool App.exe"
    assert str(windows._display_icon_path(r"C:\Apps\Cool.exe,-1")) == r"C:\Apps\Cool.exe"
    assert windows._display_icon_path("C:\\Apps\\readme.txt") is None


def test_windows_detects_start_menu_shortcut_targets(monkeypatch, tmp_path):
    executable = tmp_path / "Cool App.exe"
    executable.write_text("x")
    output = json.dumps([{"name": "Cool App", "path": str(executable)}])
    monkeypatch.setattr(
        windows.subprocess,
        "run",
        lambda command, **kwargs: subprocess.CompletedProcess(command, 0, output, ""),
    )
    system = windows.WindowsPlatform()
    monkeypatch.setattr(system, "_detect_registry_apps", lambda apps: None)

    detected = system.detect_apps()

    assert [(app.name, app.path) for app in detected] == [("Cool App", executable)]


# --- macOS --------------------------------------------------------------------------------------------


def test_mac_media_needs_a_running_player(monkeypatch):
    monkeypatch.setattr(mac.subprocess, "run", Runner(lambda cmd: 1))
    with pytest.raises(PlatformError, match="Spotify or Music"):
        mac.MacPlatform().media("play")


def test_mac_media_talks_to_spotify(monkeypatch):
    run = Runner(lambda cmd: 1 if cmd[0] == "pgrep" and cmd[2] != "Spotify" else 0)
    monkeypatch.setattr(mac.subprocess, "run", run)
    mac.MacPlatform().media("next")
    assert run.calls[-1] == ["osascript", "-e", 'tell application "Spotify" to next track']


def test_mac_music_volume_targets_the_player(monkeypatch):
    run = Runner()
    monkeypatch.setattr(mac.subprocess, "run", run)
    assert mac.MacPlatform().set_volume(30, music_only=True) == "Spotify volume"
    assert "set sound volume to 30" in run.calls[-1][-1]


def test_mac_system_volume(monkeypatch):
    run = Runner()
    monkeypatch.setattr(mac.subprocess, "run", run)
    assert mac.MacPlatform().set_volume(30, music_only=False) == "system volume"
    assert run.calls[-1][-1] == "set volume output volume 30"


def test_mac_close_and_trash(monkeypatch):
    run = Runner()
    monkeypatch.setattr(mac.subprocess, "run", run)
    system = mac.MacPlatform()
    system.close_app("/Applications/Brave Browser.app")
    assert run.calls[-1][-1] == 'tell application "Brave Browser" to quit'
    system.trash(PurePosixPath('/tmp/a "b".txt'))
    assert r'POSIX file "/tmp/a \"b\".txt"' in run.calls[-1][-1]


# --- Linux ----------------------------------------------------------------------------------------------


def test_linux_media_with_playerctl(monkeypatch):
    run = Runner()
    monkeypatch.setattr(linux.subprocess, "run", run)
    monkeypatch.setattr(linux.shutil, "which", lambda name: f"/usr/bin/{name}")
    for action, word in [("play", "play"), ("pause", "pause"), ("stop", "pause"),
                         ("next", "next"), ("previous", "previous")]:
        linux.LinuxPlatform().media(action)
        assert run.calls[-1] == ["/usr/bin/playerctl", word]


def test_linux_media_without_playerctl(monkeypatch):
    monkeypatch.setattr(linux.shutil, "which", lambda name: None)
    with pytest.raises(PlatformError, match="playerctl"):
        linux.LinuxPlatform().media("play")


def test_linux_music_volume_prefers_the_player(monkeypatch):
    run = Runner()
    monkeypatch.setattr(linux.subprocess, "run", run)
    monkeypatch.setattr(linux.shutil, "which", lambda name: f"/usr/bin/{name}")
    assert linux.LinuxPlatform().set_volume(30, music_only=True) == "music player volume"
    assert run.calls[-1] == ["/usr/bin/playerctl", "volume", "0.30"]


def test_linux_system_volume_falls_back(monkeypatch):
    run = Runner()
    monkeypatch.setattr(linux.subprocess, "run", run)
    monkeypatch.setattr(linux.shutil, "which", lambda name: "/usr/bin/pactl" if name == "pactl" else None)
    assert linux.LinuxPlatform().set_volume(30, music_only=True) == "system volume"
    assert run.calls[-1][1:] == ["set-sink-volume", "@DEFAULT_SINK@", "30%"]


def test_linux_volume_with_no_tools(monkeypatch):
    monkeypatch.setattr(linux.shutil, "which", lambda name: None)
    with pytest.raises(PlatformError, match="volume"):
        linux.LinuxPlatform().set_volume(30, False)


def test_linux_close(monkeypatch):
    run = Runner()
    monkeypatch.setattr(linux.subprocess, "run", run)
    monkeypatch.setattr(linux.shutil, "which", lambda name: f"/usr/bin/{name}")
    linux.LinuxPlatform().close_app("/usr/bin/gedit")
    assert run.calls[-1] == ["/usr/bin/pkill", "-x", "gedit"]


def test_linux_close_not_running(monkeypatch):
    monkeypatch.setattr(linux.subprocess, "run", Runner(lambda cmd: 1))
    monkeypatch.setattr(linux.shutil, "which", lambda name: f"/usr/bin/{name}")
    with pytest.raises(PlatformError, match="running"):
        linux.LinuxPlatform().close_app("gedit")


@pytest.fixture
def no_gio(monkeypatch, tmp_path):
    monkeypatch.setattr(linux.shutil, "which", lambda name: None)
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "share"))
    return tmp_path / "share" / "Trash"


def test_linux_trash_follows_the_freedesktop_standard(no_gio, tmp_path):
    f = tmp_path / "old file.txt"
    f.write_text("bye")
    linux.LinuxPlatform().trash(f)
    assert not f.exists()
    assert (no_gio / "files" / "old file.txt").read_text() == "bye"
    info = (no_gio / "info" / "old file.txt.trashinfo").read_text()
    assert info.startswith("[Trash Info]\nPath=") and "old%20file.txt" in info and "DeletionDate=" in info


def test_linux_trash_handles_name_clashes_and_folders(no_gio, tmp_path):
    system = linux.LinuxPlatform()
    for _ in range(2):
        f = tmp_path / "a.txt"
        f.write_text("x")
        system.trash(f)
    folder = tmp_path / "d"
    (folder / "inner").mkdir(parents=True)
    system.trash(folder)
    names = sorted(p.name for p in (no_gio / "files").iterdir())
    assert names == ["a (2).txt", "a.txt", "d"]


def test_linux_trash_prefers_gio(monkeypatch, tmp_path):
    run = Runner()
    monkeypatch.setattr(linux.subprocess, "run", run)
    monkeypatch.setattr(linux.shutil, "which", lambda name: "/usr/bin/gio")
    f = tmp_path / "a.txt"
    f.write_text("x")
    linux.LinuxPlatform().trash(f)
    assert run.calls == [["/usr/bin/gio", "trash", str(f)]]
    assert f.exists()  # gio (not us) does the moving


def test_linux_detects_desktop_launcher_executables(monkeypatch, tmp_path):
    applications = tmp_path / "applications"
    applications.mkdir()
    (applications / "cool.desktop").write_text(
        "[Desktop Entry]\n"
        "Type=Application\n"
        "Name=Cool App\n"
        "Exec=env APP_MODE=1 cool-app --open %U\n"
    )
    (applications / "duplicate.desktop").write_text(
        "[Desktop Entry]\nType=Application\nName=Another Name\nExec=cool-app %U\n"
    )
    (applications / "hidden.desktop").write_text(
        "[Desktop Entry]\nType=Application\nName=Hidden\nExec=hidden-app\nNoDisplay=true\n"
    )
    monkeypatch.setattr(linux, "_application_dirs", lambda: [applications])
    monkeypatch.setattr(
        linux.shutil, "which", lambda name: "/usr/bin/cool-app" if name == "cool-app" else None
    )

    detected = linux.LinuxPlatform().detect_apps()

    assert len(detected) == 1
    assert detected[0].path == Path("/usr/bin/cool-app")
    assert detected[0].name in {"Cool App", "Another Name"}
