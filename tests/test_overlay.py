import queue
import threading

import pytest

from shelly import platform as plat
from shelly.core.engine import run_line
from shelly.platform.base import OverlayHotkey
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

    def pack(self, **kwargs):
        self.pack_options = kwargs

    def focus_set(self):
        self.focus_count += 1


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


class FakeRoot:
    def __init__(self, platform):
        self.platform = platform
        self.window = FakeWindow()
        self.entry = None
        self.after_callback = None
        self.destroyed = False
        self.quit_called = False
        self.mainloop_error = None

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
        assert self.window.bindings["<Return>"](None) == "break"
        assert not self.window.visible

    def destroy(self):
        self.destroyed = True


class FakeTk:
    TclError = RuntimeError

    def __init__(self, platform):
        self.platform = platform
        self.root = None

    def Tk(self):
        self.root = FakeRoot(self.platform)
        return self.root

    def Toplevel(self, _root):
        return self.root.window

    def Entry(self, window):
        self.root.entry = FakeEntry(window)
        return self.root.entry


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


def test_terminal_overlay_rejects_extra_arguments(capsys):
    assert terminal.main(["overlay", "extra"]) == 2
    assert capsys.readouterr().out.strip() == "Usage: shelly overlay"


def test_overlay_help_topic_is_available():
    result = run_line("help overlay")

    assert result.ok
    assert "Ctrl+Alt+Space" in result.message


def test_overlay_geometry_supports_negative_monitor_coordinates():
    assert overlay._geometry(440, 56, -800, -120) == "440x56-800-120"
