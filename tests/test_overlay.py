import queue
import sys
import threading
import time
from pathlib import Path

import pytest

from shelly import platform as plat
from shelly.core.engine import run_line
from shelly.core.intent import Intent
from shelly.core.result import Ask, Result
from shelly.platform.base import OverlayHotkey
from shelly.platform import windows_overlay
from shelly.platform.windows_overlay import WindowsHotkeyListener
from shelly.ui import overlay
from shelly.ui import terminal


class FakeHotkeyApi:
    def __init__(self, *, registered=True, error=0):
        self.registered = registered
        self.error = error
        self.messages = queue.Queue()
        self.registered_args = []
        self.unregistered = False
        self.thread_id = 42
        self.instance_acquired = True
        self.instance_released = False

    def acquire_instance(self):
        return self.instance_acquired

    def release_instance(self):
        self.instance_released = True

    def stop_requested(self):
        return False

    def current_thread_id(self):
        return self.thread_id

    def prepare_message_queue(self):
        pass

    def register_hotkey(self, modifiers, key):
        self.registered_args.append((modifiers, key))
        return self.registered

    def last_error(self):
        return self.error

    def wait_for_hotkey(self):
        return self.messages.get()

    def post_quit(self, thread_id):
        assert thread_id == self.thread_id
        self.messages.put(False)
        return True

    def unregister_hotkey(self):
        self.unregistered = True


class FakeOverlayHotkey(OverlayHotkey):
    def __init__(self, callback):
        self.callback = callback
        self._error = None
        self.started = False
        self.stopped = False

    @property
    def error(self):
        return self._error

    def start(self):
        self.started = True

    def stop(self):
        self.stopped = True

    def press(self):
        self.callback()


class FakeOverlayPlatform(plat.Platform):
    def __init__(self, work_area=(100, 50, 1100, 850)):
        self.work_area = work_area
        self.hotkey = None
        self.work_area_queries = []

    def create_overlay_hotkey(self, on_hotkey):
        self.hotkey = FakeOverlayHotkey(on_hotkey)
        return self.hotkey

    def overlay_work_area(self, x, y):
        self.work_area_queries.append((x, y))
        return self.work_area


class FakeEntry:
    def __init__(self, window):
        self.window = window
        self.focus_count = 0
        self.value = ""
        self.bindings = {}

    def pack(self, **kwargs):
        self.pack_options = kwargs

    def focus_set(self):
        self.focus_count += 1

    def bind(self, event, callback):
        self.bindings[event] = callback

    def get(self):
        return self.value

    def delete(self, _start, _end):
        self.value = ""

    def insert(self, index, value):
        if index == "end":
            self.value += value
        else:
            self.value = value + self.value

    def icursor(self, index):
        self.cursor = index


class FakeFrame:
    def __init__(self, _parent):
        self.packed = False

    def pack(self, **_kwargs):
        self.packed = True


class FakeText:
    def __init__(self, _parent, **kwargs):
        self.content = ""
        self.state = kwargs.get("state")
        self.see_calls = []
        self.y_scroll_command = None
        self.scroll_actions = []
        self.fraction = (0.0, 1.0)

    def configure(self, **kwargs):
        if "state" in kwargs:
            self.state = kwargs["state"]
        if "yscrollcommand" in kwargs:
            self.y_scroll_command = kwargs["yscrollcommand"]

    def pack(self, **_kwargs):
        pass

    def insert(self, _index, value):
        self.content += value
        if len(self.content) > 100:
            self.fraction = (0.0, 0.5)
        if self.y_scroll_command is not None:
            self.y_scroll_command(*self.fraction)

    def see(self, index):
        self.see_calls.append(index)

    def yview(self, *args):
        if args:
            self.scroll_actions.append(("yview", *args))
            return
        return tuple(str(value) for value in self.fraction)

    def yview_scroll(self, amount, unit):
        self.scroll_actions.append(("scroll", amount, unit))
        top, bottom = self.fraction
        delta = 0.6 if unit == "pages" else 0.1
        top = min(1.0, max(0.0, top + delta * (1 if amount > 0 else -1)))
        bottom = min(1.0, max(top, bottom + delta * (1 if amount > 0 else -1)))
        self.fraction = (top, bottom)
        if self.y_scroll_command is not None:
            self.y_scroll_command(*self.fraction)

    def yview_moveto(self, fraction):
        self.scroll_actions.append(("moveto", fraction))
        if fraction == 0.0:
            self.fraction = (0.0, 0.5)
        else:
            self.fraction = (1.0, 1.0)
        if self.y_scroll_command is not None:
            self.y_scroll_command(*self.fraction)

    def mark_set(self, name, index):
        self.scroll_actions.append(("mark", name, index))

    def mark_gravity(self, name, gravity):
        self.scroll_actions.append(("gravity", name, gravity))


class FakeScrollbar:
    def __init__(self, _parent, **kwargs):
        self.command = kwargs.get("command")

    def pack(self, **_kwargs):
        pass

    def set(self, *_args):
        pass


class FakeLabel:
    def __init__(self, _parent, **kwargs):
        self.text = kwargs.get("text", "")

    def configure(self, **kwargs):
        if "text" in kwargs:
            self.text = kwargs["text"]

    def pack(self, **_kwargs):
        pass


class FakeWindow:
    def __init__(self):
        self.visible = True
        self.bindings = {}
        self.attributes_set = []
        self.geometry_value = None
        self.lift_count = 0
        self.focus_count = 0
        self.protocols = {}

    def title(self, value):
        self.title_value = value

    def attributes(self, *values):
        self.attributes_set.append(values)

    def bind(self, event, callback):
        self.bindings[event] = callback

    def protocol(self, name, callback):
        self.protocols[name] = callback

    def pack(self, **_kwargs):
        pass

    def withdraw(self):
        self.visible = False

    def deiconify(self):
        self.visible = True

    def geometry(self, value):
        self.geometry_value = value

    def lift(self):
        self.lift_count += 1

    def focus_force(self):
        self.focus_count += 1

    def update_idletasks(self):
        pass


class FakeRoot:
    def __init__(
        self, platform, mainloop_action=None, loop_step=None, stop_when=None
    ):
        self.platform = platform
        self.window = FakeWindow()
        self.entry = None
        self.output = None
        self.hint = None
        self.after_callback = None
        self.destroyed = False
        self.quit_called = False
        self.mainloop_error = None
        self.mainloop_action = mainloop_action
        self.loop_step = loop_step
        self.stop_when = stop_when
        self.poll_count = 0

    def withdraw(self):
        pass

    def after(self, _milliseconds, callback):
        self.after_callback = callback

    def winfo_pointerx(self):
        return 620

    def winfo_pointery(self):
        return 310

    def quit(self):
        self.quit_called = True

    def mainloop(self):
        if self.mainloop_error:
            raise self.mainloop_error
        if self.mainloop_action is not None:
            self.mainloop_action(self)
            deadline = time.monotonic() + 3
            while not self.quit_called:
                if self.after_callback is not None:
                    callback = self.after_callback
                    self.after_callback = None
                    callback()
                    self.poll_count += 1
                if self.loop_step is not None:
                    self.loop_step(self)
                if self.stop_when is not None and self.stop_when(self):
                    return
                if time.monotonic() >= deadline:
                    raise AssertionError("overlay UI did not reach the expected state")
                time.sleep(0.001)
            return
        self.platform.hotkey.press()
        self.after_callback()
        assert self.window.visible
        assert self.window.geometry_value == "440x56+380+422"
        self.platform.hotkey.press()
        self.after_callback()
        assert not self.window.visible
        self.platform.hotkey.press()
        self.after_callback()
        assert self.window.visible
        assert self.window.bindings["<Escape>"](None) == "break"
        assert not self.window.visible
        assert self.entry.bindings["<Return>"](None) == "break"
        assert not self.window.visible

    def destroy(self):
        self.destroyed = True


class FakeTk:
    TclError = RuntimeError

    def __init__(
        self, platform, mainloop_action=None, loop_step=None, stop_when=None
    ):
        self.platform = platform
        self.root = None
        self.mainloop_action = mainloop_action
        self.loop_step = loop_step
        self.stop_when = stop_when

    def Tk(self):
        self.root = FakeRoot(
            self.platform, self.mainloop_action, self.loop_step, self.stop_when
        )
        return self.root

    def Toplevel(self, _root):
        return self.root.window

    def Entry(self, window):
        self.root.entry = FakeEntry(window)
        return self.root.entry

    def Frame(self, parent):
        return FakeFrame(parent)

    def Text(self, parent, **kwargs):
        self.root.output = FakeText(parent, **kwargs)
        return self.root.output

    def Scrollbar(self, parent, **kwargs):
        self.root.scrollbar = FakeScrollbar(parent, **kwargs)
        return self.root.scrollbar

    def Label(self, parent, **kwargs):
        self.root.hint = FakeLabel(parent, **kwargs)
        return self.root.hint


def attach_overlay(system, monkeypatch):
    def create_hotkey(callback):
        system.hotkey = FakeOverlayHotkey(callback)
        return system.hotkey

    monkeypatch.setattr(system, "create_overlay_hotkey", create_hotkey, raising=False)
    monkeypatch.setattr(
        system,
        "overlay_work_area",
        lambda _x, _y: (100, 50, 1100, 850),
        raising=False,
    )


def test_windows_hotkey_listener_registers_hotkey_and_dispatches_with_fake_api():
    api = FakeHotkeyApi()
    called = threading.Event()
    listener = WindowsHotkeyListener(called.set, api)

    listener.start()
    assert api.registered_args == [(0x0002 | 0x0001, 0x20)]

    api.messages.put(True)
    assert called.wait(timeout=1)
    listener.stop()

    assert api.unregistered
    assert listener.error is None


def test_windows_hotkey_taken_is_reported_without_listening():
    api = FakeHotkeyApi(registered=False, error=1409)
    listener = WindowsHotkeyListener(lambda: None, api)

    with pytest.raises(plat.PlatformError, match="already in use"):
        listener.start()

    assert not api.unregistered
    assert api.instance_released


def test_only_one_overlay_listener_can_acquire_the_instance():
    api = FakeHotkeyApi()
    listener = WindowsHotkeyListener(lambda: None, api)
    api.instance_acquired = False

    with pytest.raises(plat.PlatformError, match="already running"):
        listener.start()

    assert api.registered_args == []
    assert not api.instance_released


def test_windows_instance_file_lock_rejects_another_owner(tmp_path, monkeypatch):
    class FakeMsvcrt:
        LK_NBLCK = 1
        LK_UNLCK = 2

        def __init__(self):
            self.held = False

        def locking(self, _fd, mode, _length):
            if mode == self.LK_NBLCK:
                if self.held:
                    raise OSError("already locked")
                self.held = True
            else:
                self.held = False

    fake_msvcrt = FakeMsvcrt()
    monkeypatch.setitem(sys.modules, "msvcrt", fake_msvcrt)

    first = windows_overlay._acquire_lock(tmp_path)
    assert first is not None
    assert windows_overlay._acquire_lock(tmp_path) is None
    windows_overlay._release_lock(first)

    second = windows_overlay._acquire_lock(tmp_path)
    assert second is not None
    windows_overlay._release_lock(second)


def test_background_overlay_start_waits_for_hotkey_ready_and_uses_pythonw(
    tmp_path, monkeypatch
):
    monkeypatch.setattr(windows_overlay.sys, "platform", "win32")
    pythonw = tmp_path / "pythonw.exe"
    pythonw.touch()
    config_dir = tmp_path / "config"
    calls = []

    class Process:
        def poll(self):
            return None

    def fake_popen(command, **kwargs):
        calls.append((command, kwargs))
        token = command[-1]
        windows_overlay._write_start_status(token, True, config_dir=config_dir)
        return Process()

    ok, message = windows_overlay.start_overlay_background(
        str(tmp_path / "python.exe"),
        config_dir=config_dir,
        popen=fake_popen,
        sleep=lambda _seconds: None,
    )

    assert ok
    assert "started" in message
    command, kwargs = calls[0]
    assert command[:5] == [
        str(pythonw),
        "-m",
        "shelly",
        "overlay",
        "--background",
    ]
    assert kwargs["stdin"] is windows_overlay.subprocess.DEVNULL
    assert kwargs["stdout"] is windows_overlay.subprocess.DEVNULL
    assert kwargs["stderr"] is windows_overlay.subprocess.DEVNULL
    assert kwargs["creationflags"] == (
        windows_overlay._DETACHED_PROCESS | windows_overlay._NO_WINDOW
    )


def test_background_overlay_start_reports_hotkey_registration_failure(
    tmp_path, monkeypatch
):
    monkeypatch.setattr(windows_overlay.sys, "platform", "win32")
    pythonw = tmp_path / "pythonw.exe"
    pythonw.touch()
    config_dir = tmp_path / "config"

    class Process:
        def poll(self):
            return None

    def fake_popen(command, **_kwargs):
        windows_overlay._write_start_status(
            command[-1], False, "Ctrl+Alt+Space is already in use.", config_dir
        )
        return Process()

    ok, message = windows_overlay.start_overlay_background(
        str(tmp_path / "python.exe"),
        config_dir=config_dir,
        popen=fake_popen,
        sleep=lambda _seconds: None,
    )

    assert not ok
    assert message == "Ctrl+Alt+Space is already in use."


def test_background_overlay_start_terminates_if_hotkey_never_registers(
    tmp_path, monkeypatch
):
    monkeypatch.setattr(windows_overlay.sys, "platform", "win32")
    pythonw = tmp_path / "pythonw.exe"
    pythonw.touch()
    now = [0.0]

    class Process:
        terminated = False

        def poll(self):
            return None

        def terminate(self):
            self.terminated = True

    process = Process()
    ok, message = windows_overlay.start_overlay_background(
        str(tmp_path / "python.exe"),
        config_dir=tmp_path / "config",
        popen=lambda *_args, **_kwargs: process,
        sleep=lambda duration: now.__setitem__(0, now[0] + duration),
        monotonic=lambda: now[0],
        timeout=0.1,
    )

    assert not ok
    assert "before the timeout" in message
    assert process.terminated


def test_stop_waits_for_overlay_lock_to_be_released(tmp_path, monkeypatch):
    monkeypatch.setattr(windows_overlay.sys, "platform", "win32")
    running = iter([True, True, False])
    pauses = []

    ok, message = windows_overlay.request_overlay_stop(
        tmp_path,
        is_running=lambda _path: next(running),
        sleep=pauses.append,
        monotonic=iter([0.0, 0.1, 0.2, 0.3]).__next__,
    )

    assert ok
    assert message == "Shelly overlay stopped."
    assert (tmp_path / "overlay.stop").read_text(encoding="ascii") == "stop"
    assert pauses == [0.05]


def test_background_overlay_errors_are_logged_without_console_output(
    tmp_path, capsys, monkeypatch
):
    monkeypatch.setattr(windows_overlay, "_config_dir", lambda: tmp_path / ".shelly")
    system = FakeOverlayPlatform()

    class FailedHotkey(FakeOverlayHotkey):
        def start(self):
            raise plat.PlatformError("Ctrl+Alt+Space is already in use.")

    system.create_overlay_hotkey = lambda callback: FailedHotkey(callback)

    assert overlay.run_overlay(
        system, FakeTk(system), background_token="a" * 32
    ) == 1
    assert capsys.readouterr().out == ""
    assert "Ctrl+Alt+Space is already in use." in (
        tmp_path / ".shelly" / f"overlay-start-{'a' * 32}.json"
    ).read_text(encoding="utf-8")
    assert (tmp_path / ".shelly" / "overlay.log").exists()


def test_background_overlay_log_never_contains_typed_commands(
    tmp_path, monkeypatch
):
    monkeypatch.setattr(windows_overlay, "_config_dir", lambda: tmp_path / ".shelly")
    monkeypatch.setattr(
        overlay,
        "run_chain",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(
            RuntimeError("secret typed command")
        ),
    )
    system = FakeOverlayPlatform()
    tk = FakeTk(
        system,
        mainloop_action=lambda root: (
            setattr(root.entry, "value", "say secret typed command"),
            root.entry.bindings["<Return>"](None),
        ),
        stop_when=lambda root: "Couldn't run that command" in root.output.content,
    )

    assert overlay.run_overlay(
        system, tk, background_token="d" * 32
    ) == 0
    log = (tmp_path / ".shelly" / "overlay.log").read_text(encoding="utf-8")
    assert "secret typed command" not in log
    assert "RuntimeError" in log


def test_background_overlay_runtime_stop_closes_ui(tmp_path, monkeypatch):
    monkeypatch.setattr(windows_overlay, "_config_dir", lambda: tmp_path / ".shelly")
    system = FakeOverlayPlatform()

    class StopRequestedHotkey(FakeOverlayHotkey):
        def stop_requested(self):
            return True

    system.create_overlay_hotkey = lambda callback: StopRequestedHotkey(callback)
    tk = FakeTk(
        system,
        mainloop_action=lambda _root: None,
        stop_when=lambda root: root.quit_called,
    )
    assert overlay.run_overlay(
        system, tk, background_token="b" * 32
    ) == 0
    assert tk.root.quit_called


def test_foreground_overlay_runtime_stop_closes_ui():
    system = FakeOverlayPlatform()

    class StopRequestedHotkey(FakeOverlayHotkey):
        def stop_requested(self):
            return True

    system.create_overlay_hotkey = lambda callback: StopRequestedHotkey(callback)
    tk = FakeTk(
        system,
        mainloop_action=lambda _root: None,
        stop_when=lambda root: root.quit_called,
    )
    assert overlay.run_overlay(system, tk) == 0
    assert tk.root.quit_called


def test_overlay_toggles_centered_window_and_esc_hides_it():
    system = FakeOverlayPlatform()
    tk = FakeTk(system)

    assert overlay.run_overlay(system, tk) == 0

    assert system.hotkey.started and system.hotkey.stopped
    assert system.work_area_queries == [(620, 310), (620, 310)]
    assert tk.root.window.attributes_set == [("-topmost", True)]
    assert tk.root.entry.focus_count == 2
    assert tk.root.window.focus_count == 2
    assert tk.root.destroyed


def test_overlay_ctrl_c_stops_listener_and_closes_window():
    system = FakeOverlayPlatform()

    class ExistingRootTk(FakeTk):
        def __init__(self, platform):
            super().__init__(platform)
            self.root = FakeRoot(platform)
            self.root.mainloop_error = KeyboardInterrupt()

        def Tk(self):
            return self.root

    fake_tk = ExistingRootTk(system)

    assert overlay.run_overlay(system, fake_tk) == 0
    assert system.hotkey.stopped
    assert fake_tk.root.destroyed


def test_overlay_is_unsupported_on_other_platforms(capsys):
    assert overlay.run_overlay(plat.Platform()) == 1
    assert "isn't supported on this platform yet" in capsys.readouterr().out


def test_overlay_reports_taken_hotkey_and_exits_before_creating_ui(capsys):
    system = FakeOverlayPlatform()

    class BusyHotkey(FakeOverlayHotkey):
        def start(self):
            raise plat.PlatformError("Ctrl+Alt+Space is already in use.")

    def busy_hotkey(on_hotkey):
        system.hotkey = BusyHotkey(on_hotkey)
        return system.hotkey

    system.create_overlay_hotkey = busy_hotkey

    assert overlay.run_overlay(system) == 1
    assert "Ctrl+Alt+Space is already in use" in capsys.readouterr().out
    assert system.hotkey.stopped


def test_terminal_starts_overlay_from_cli(monkeypatch):
    calls = []
    monkeypatch.setattr(overlay, "run_overlay", lambda: calls.append(True) or 0)

    assert terminal.main(["overlay"]) == 0
    assert calls == [True]


@pytest.mark.parametrize(
    ("action", "runner", "expected"),
    [
        ("start", "start_overlay_background", (True, "started")),
        ("stop", "request_overlay_stop", (True, "stopped")),
    ],
)
def test_terminal_overlay_lifecycle_commands(monkeypatch, capsys, action, runner, expected):
    monkeypatch.setattr(windows_overlay, runner, lambda: expected)

    assert terminal.main(["overlay", action]) == 0
    assert capsys.readouterr().out.strip() == expected[1]


class FakeRegistryKey:
    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False


class FakeRunRegistry:
    HKEY_CURRENT_USER = object()
    KEY_QUERY_VALUE = 1
    KEY_SET_VALUE = 2
    REG_SZ = 1

    def __init__(self):
        self.values = {}
        self.key_exists = True
        self.registry_access = []

    def CreateKeyEx(self, hive, key, reserved, access):
        self.registry_access.append(("create", hive, key, access))
        return FakeRegistryKey()

    def OpenKey(self, hive, key, reserved, access):
        self.registry_access.append(("open", hive, key, access))
        if not self.key_exists:
            raise FileNotFoundError
        return FakeRegistryKey()

    def SetValueEx(self, _key, name, reserved, value_type, value):
        self.values[name] = (value, value_type)

    def QueryValueEx(self, _key, name):
        if name not in self.values:
            raise FileNotFoundError
        return self.values[name]

    def DeleteValue(self, _key, name):
        if name not in self.values:
            raise FileNotFoundError
        del self.values[name]


def test_overlay_autostart_on_is_idempotent_and_quotes_saved_paths(
    monkeypatch, tmp_path
):
    monkeypatch.setattr(windows_overlay.sys, "platform", "win32")
    python_dir = tmp_path / "Dani Bhoi" / "Python"
    python_dir.mkdir(parents=True)
    python_executable = python_dir / "python.exe"
    pythonw = python_dir / "pythonw.exe"
    python_executable.touch()
    pythonw.touch()
    package_root = tmp_path / "Shelly npm package"
    package_root.mkdir()
    config_dir = tmp_path / "Dani Bhoi" / ".shelly"
    registry = FakeRunRegistry()
    registry.values["OtherApp"] = ("other command", registry.REG_SZ)

    for _ in range(2):
        ok, message = windows_overlay.overlay_autostart(
            "on",
            registry=registry,
            python_executable=str(python_executable),
            package_root=package_root,
            config_dir=config_dir,
        )
        assert ok
        assert message == "Shelly overlay autostart enabled."

    command, value_type = registry.values["ShellyOverlay"]
    assert value_type == registry.REG_SZ
    launcher_script = config_dir / "overlay_autostart.py"
    assert command == f'"{pythonw}" "{launcher_script}"'
    script = launcher_script.read_text(encoding="utf-8")
    assert repr(str(package_root)) in script
    assert "os.environ['PYTHONPATH']" in script
    assert "main(['overlay', 'start'])" in script
    assert registry.values["OtherApp"] == ("other command", registry.REG_SZ)
    assert len([access for access in registry.registry_access if access[0] == "create"]) == 2
    assert all(
        access[1] is registry.HKEY_CURRENT_USER
        and access[2] == r"Software\Microsoft\Windows\CurrentVersion\Run"
        for access in registry.registry_access
    )


def test_overlay_autostart_status_warns_when_saved_path_is_missing(
    monkeypatch, tmp_path
):
    monkeypatch.setattr(windows_overlay.sys, "platform", "win32")
    pythonw = tmp_path / "Python with spaces" / "pythonw.exe"
    pythonw.parent.mkdir()
    pythonw.touch()
    package_root = tmp_path / "Shelly package with spaces"
    package_root.mkdir()
    registry = FakeRunRegistry()
    config_dir = tmp_path / "config"
    ok, _ = windows_overlay.overlay_autostart(
        "on",
        registry=registry,
        python_executable=str(pythonw),
        package_root=package_root,
        config_dir=config_dir,
    )
    assert ok
    package_root.rmdir()

    ok, message = windows_overlay.overlay_autostart("status", registry=registry)

    assert ok
    assert "saved path no longer exists" in message
    assert str(package_root) in message


def test_overlay_autostart_status_warns_when_launcher_script_is_missing(
    monkeypatch, tmp_path
):
    monkeypatch.setattr(windows_overlay.sys, "platform", "win32")
    pythonw = tmp_path / "Python with spaces" / "pythonw.exe"
    pythonw.parent.mkdir()
    pythonw.touch()
    package_root = tmp_path / "Shelly package"
    package_root.mkdir()
    config_dir = tmp_path / "config"
    registry = FakeRunRegistry()
    ok, _ = windows_overlay.overlay_autostart(
        "on",
        registry=registry,
        python_executable=str(pythonw),
        package_root=package_root,
        config_dir=config_dir,
    )
    assert ok
    (config_dir / "overlay_autostart.py").unlink()

    ok, message = windows_overlay.overlay_autostart("status", registry=registry)

    assert ok
    assert "saved path no longer exists" in message
    assert "overlay_autostart.py" in message


def test_overlay_autostart_off_only_deletes_shelly_entry(monkeypatch):
    monkeypatch.setattr(windows_overlay.sys, "platform", "win32")
    registry = FakeRunRegistry()
    registry.values.update(
        {
            "ShellyOverlay": ('"pythonw.exe" -c "..." "package"', registry.REG_SZ),
            "OtherApp": ("other command", registry.REG_SZ),
        }
    )

    ok, message = windows_overlay.overlay_autostart("off", registry=registry)

    assert ok
    assert message == "Shelly overlay autostart disabled."
    assert registry.values == {"OtherApp": ("other command", registry.REG_SZ)}


@pytest.mark.parametrize("platform", ["linux", "darwin"])
def test_overlay_autostart_is_unsupported_off_windows(monkeypatch, platform):
    monkeypatch.setattr(windows_overlay.sys, "platform", platform)
    registry = FakeRunRegistry()

    ok, message = windows_overlay.overlay_autostart("status", registry=registry)

    assert not ok
    assert "isn't supported on this platform yet" in message
    assert registry.registry_access == []


def test_terminal_overlay_autostart_command(monkeypatch, capsys):
    calls = []
    monkeypatch.setattr(
        windows_overlay,
        "overlay_autostart",
        lambda action: calls.append(action) or (True, f"autostart {action}"),
    )

    assert terminal.main(["overlay", "autostart", "STATUS"]) == 0

    assert calls == ["status"]
    assert capsys.readouterr().out.strip() == "autostart status"


def test_terminal_internal_background_mode_does_not_print(monkeypatch, capsys):
    calls = []
    monkeypatch.setattr(
        windows_overlay,
        "run_background_overlay",
        lambda token: calls.append(token) or 0,
    )

    assert terminal.main(["overlay", "--background", "c" * 32]) == 0
    assert calls == ["c" * 32]
    assert capsys.readouterr().out == ""


def test_terminal_overlay_rejects_extra_arguments(capsys):
    assert terminal.main(["overlay", "extra"]) == 2
    assert capsys.readouterr().out.strip() == (
        "Usage: shelly overlay [start | stop | autostart on | "
        "autostart off | autostart status]"
    )


def test_overlay_help_topic_is_available():
    result = run_line("help overlay")

    assert result.ok
    assert "Ctrl+Alt+Space" in result.message


def test_overlay_geometry_supports_negative_monitor_coordinates():
    assert overlay._geometry(440, 56, -800, -120) == "440x56-800-120"


def test_overlay_runs_slow_command_in_background_and_blocks_second_submission(
    monkeypatch,
):
    system = FakeOverlayPlatform()
    started = threading.Event()
    release = threading.Event()
    calls = []
    main_thread = threading.get_ident()

    def fake_run_chain(command, settle, *, on_result):
        calls.append((command, threading.get_ident()))
        started.set()
        assert release.wait(timeout=2)
        first = Result.success("first result")
        on_result(Intent("say"), first)
        settle(first)
        result = Result.success("slow finished\n" + ("long output " * 500))
        on_result(Intent("say"), result)
        settle(result)

    monkeypatch.setattr(overlay, "run_chain", fake_run_chain)

    def submit_commands(root):
        root.entry.value = "say slow"
        root.entry.bindings["<Return>"](None)
        assert started.wait(timeout=1)
        root.entry.value = "say second"
        root.entry.bindings["<Return>"](None)

    history_browsed = False

    def keep_ui_responsive(root):
        nonlocal history_browsed
        if root.poll_count >= 3:
            release.set()
        if "slow finished" in root.output.content and not history_browsed:
            focus_count = root.entry.focus_count
            assert root.hint.text == "PgDn for more"
            root.entry.bindings["<Prior>"](None)
            root.entry.bindings["<Next>"](None)
            root.entry.bindings["<Control-Up>"](None)
            root.entry.bindings["<Control-Down>"](None)
            root.entry.bindings["<Control-Home>"](None)
            assert root.hint.text == "PgDn for more"
            root.entry.bindings["<Control-End>"](None)
            assert root.hint.text == ""
            root.entry.bindings["<Up>"](None)
            assert root.entry.value == "say slow"
            root.entry.bindings["<Down>"](None)
            assert root.entry.value == ""
            assert root.entry.focus_count == focus_count
            history_browsed = True

    tk = FakeTk(
        system,
        mainloop_action=submit_commands,
        loop_step=keep_ui_responsive,
        stop_when=lambda root: history_browsed and "slow finished" in root.output.content,
    )

    assert overlay.run_overlay(system, tk) == 0

    assert calls == [("say slow", calls[0][1])]
    assert calls[0][1] != main_thread
    assert tk.root.poll_count >= 3
    assert len(tk.root.output.content) > 5000
    assert tk.root.output.scroll_actions.count(("yview", "result_start")) == 2
    assert ("scroll", -1, "pages") in tk.root.output.scroll_actions
    assert ("scroll", 1, "pages") in tk.root.output.scroll_actions
    assert ("scroll", -3, "units") in tk.root.output.scroll_actions
    assert ("scroll", 3, "units") in tk.root.output.scroll_actions
    assert ("moveto", 0.0) in tk.root.output.scroll_actions
    assert ("moveto", 1.0) in tk.root.output.scroll_actions
    assert tk.root.scrollbar.command == tk.root.output.yview


def test_overlay_answers_follow_up_questions_and_never_answers_automatically(
    monkeypatch,
):
    system = FakeOverlayPlatform()
    confirmed = []

    follow_up = Ask.yes_no(
        "Continue with notes?",
        lambda: confirmed.append(True) or Result.success("Confirmed."),
    )
    first_question = Ask.text(
        "Which item?",
        lambda _reply: Result.asking(follow_up),
        "type an item",
    )

    def fake_run_chain(_command, settle, *, on_result):
        initial = Result.asking(first_question)
        on_result(Intent("delete"), initial)
        settle(initial)

    monkeypatch.setattr(overlay, "run_chain", fake_run_chain)
    answers = []

    def answer_questions(root):
        if "Which item?" in root.output.content and not answers:
            assert confirmed == []
            answers.append("item")
            root.entry.value = "notes"
            root.entry.bindings["<Return>"](None)
        elif "Continue with notes?" in root.output.content and len(answers) == 1:
            assert confirmed == []
            answers.append("yes")
            root.entry.value = "yes"
            root.entry.bindings["<Return>"](None)

    tk = FakeTk(
        system,
        mainloop_action=lambda root: (
            setattr(root.entry, "value", "delete notes"),
            root.entry.bindings["<Return>"](None),
        ),
        loop_step=answer_questions,
        stop_when=lambda root: "Confirmed." in root.output.content,
    )

    assert overlay.run_overlay(system, tk) == 0
    assert answers == ["item", "yes"]
    assert confirmed == [True]


def test_overlay_escape_cancels_pending_confirmation(monkeypatch):
    system = FakeOverlayPlatform()
    performed = []
    ask = Ask.yes_no(
        "Delete this?",
        lambda: performed.append(True) or Result.success("Deleted."),
    )

    def fake_run_chain(_command, settle, *, on_result):
        initial = Result.asking(ask)
        on_result(Intent("delete"), initial)
        settle(initial)

    monkeypatch.setattr(overlay, "run_chain", fake_run_chain)

    def cancel_question(root):
        if "Delete this?" in root.output.content and not getattr(
            root.window, "escaped", False
        ):
            root.window.escaped = True
            root.window.bindings["<Escape>"](None)

    tk = FakeTk(
        system,
        mainloop_action=lambda root: (
            setattr(root.entry, "value", "delete file")
            or root.entry.bindings["<Return>"](None)
        ),
        loop_step=cancel_question,
        stop_when=lambda root: "Cancelled." in root.output.content,
    )

    assert overlay.run_overlay(system, tk) == 0
    assert performed == []
    assert "Cancelled." in tk.root.output.content


def test_successful_open_hides_overlay_without_showing_result(
    work, fake, monkeypatch
):
    attach_overlay(fake, monkeypatch)

    def start_open(root):
        fake.hotkey.press()
        root.entry.value = "open youtube"
        root.entry.bindings["<Return>"](None)

    tk = FakeTk(
        fake,
        mainloop_action=start_open,
        stop_when=lambda root: bool(fake.urls) and not root.window.visible,
    )

    assert overlay.run_overlay(fake, tk) == 0
    assert not tk.root.window.visible
    assert fake.urls == ["https://www.youtube.com"]
    assert "Opened" not in tk.root.output.content


def test_overlay_keeps_current_folder_and_browses_command_history(
    work, fake, monkeypatch
):
    attach_overlay(fake, monkeypatch)
    child = work / "child"
    child.mkdir()
    stage = 0

    def advance(root):
        nonlocal stage
        if stage == 0 and root.window.visible:
            root.entry.value = "go child"
            root.entry.bindings["<Return>"](None)
            stage = 1
        elif stage == 1 and "Now in" in root.output.content:
            root.entry.bindings["<Up>"](None)
            assert root.entry.value == "go child"
            root.entry.bindings["<Down>"](None)
            assert root.entry.value == ""
            root.entry.value = "where"
            root.entry.bindings["<Return>"](None)
            stage = 2

    tk = FakeTk(
        fake,
        mainloop_action=lambda _root: fake.hotkey.press(),
        loop_step=advance,
        stop_when=lambda root: stage == 2 and str(child) in root.output.content,
    )

    assert overlay.run_overlay(fake, tk) == 0
    assert Path.cwd() == child
    assert str(child) in tk.root.output.content


def test_overlay_shows_engine_errors_and_bye_closes_it():
    system = FakeOverlayPlatform()
    tk = FakeTk(
        system,
        mainloop_action=lambda root: (
            setattr(root.entry, "value", "nonsense-command"),
            root.entry.bindings["<Return>"](None),
        ),
        stop_when=lambda root: "I don't know" in root.output.content,
    )

    assert overlay.run_overlay(system, tk) == 0
    assert "I don't know 'nonsense-command'" in tk.root.output.content
    assert tk.root.destroyed

    system = FakeOverlayPlatform()
    tk = FakeTk(
        system,
        mainloop_action=lambda root: (
            setattr(root.entry, "value", "bye"),
            root.entry.bindings["<Return>"](None),
        ),
        stop_when=lambda root: root.quit_called,
    )

    assert overlay.run_overlay(system, tk) == 0
    assert tk.root.quit_called
    assert tk.root.destroyed
