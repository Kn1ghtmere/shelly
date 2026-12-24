import queue
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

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

_get_overlay_theme = windows_overlay.get_overlay_theme
_get_overlay_box_theme = windows_overlay.get_overlay_box_theme
_capture_overlay_screenshot = windows_overlay.capture_overlay_screenshot
_capture_overlay_box_image = windows_overlay.capture_overlay_box_image
_enable_per_monitor_dpi_awareness = windows_overlay.enable_per_monitor_dpi_awareness
_place_overlay_window = windows_overlay.place_overlay_window


@pytest.fixture(autouse=True)
def fake_overlay_runtime(monkeypatch):
    monkeypatch.setattr(windows_overlay, "enable_per_monitor_dpi_awareness", lambda: None)
    monkeypatch.setattr(windows_overlay, "load_overlay_imaging", lambda: None)
    monkeypatch.setattr(windows_overlay, "get_overlay_theme", lambda *_args: "dim")
    monkeypatch.setattr(
        windows_overlay, "get_overlay_box_theme", lambda *_args: "smoke"
    )
    monkeypatch.setattr(
        windows_overlay, "capture_overlay_screenshot", lambda *_args: None
    )
    monkeypatch.setattr(
        windows_overlay,
        "capture_overlay_box_image",
        lambda *_args, **_kwargs: None,
    )
    monkeypatch.setattr(
        windows_overlay,
        "place_overlay_window",
        lambda window, x, y, width, height: (
            window.geometry(f"{width}x{height}{x:+d}{y:+d}"),
            window.update_idletasks(),
        ),
    )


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
    def __init__(
        self,
        work_area=(100, 50, 1100, 850),
        monitor_bounds=(100, 50, 1100, 850),
    ):
        self.work_area = work_area
        self.monitor_bounds = monitor_bounds
        self.hotkey = None
        self.work_area_queries = []
        self.monitor_queries = []

    def create_overlay_hotkey(self, on_hotkey):
        self.hotkey = FakeOverlayHotkey(on_hotkey)
        return self.hotkey

    def overlay_work_area(self, x, y):
        self.work_area_queries.append((x, y))
        return self.work_area

    def overlay_monitor_bounds(self, x, y):
        self.monitor_queries.append((x, y))
        return self.monitor_bounds


class FakeEntry:
    def __init__(self, window, **kwargs):
        self.window = window
        self.focus_count = 0
        self.value = ""
        self.bindings = {}
        self.options = kwargs

    def pack(self, **kwargs):
        self.pack_options = kwargs

    def pack_forget(self):
        pass

    def place(self, **kwargs):
        self.place_options = kwargs

    def place_forget(self):
        pass

    def configure(self, **kwargs):
        self.options.update(kwargs)

    def focus_set(self):
        self.focus_count += 1
        self.window.winfo_toplevel().current_focus = self

    def bind(self, event, callback, add=None):
        self.bindings[event] = callback

    def get(self):
        return self.value

    def delete(self, _start, _end):
        self.value = ""

    def insert(self, index, value):
        if index == "end":
            self.value += value
            self.cursor = len(self.value)
        else:
            self.value = value + self.value
            self.cursor = len(value)

    def icursor(self, index):
        self.cursor = len(self.value) if index == "end" else int(index)

    def index(self, index):
        if index == "insert":
            return getattr(self, "cursor", len(self.value))
        if index == "sel.first":
            return self.selection[0]
        if index == "sel.last":
            return self.selection[1]
        return int(index)

    def selection_present(self):
        return getattr(self, "selection", (0, 0))[0] != getattr(
            self, "selection", (0, 0)
        )[1]

    def selection_range(self, first, last):
        self.selection = (int(first), int(last))

    def selection_clear(self):
        self.selection = (0, 0)

    def winfo_toplevel(self):
        return self.window.winfo_toplevel()


class FakeFrame:
    def __init__(self, parent, **kwargs):
        self.parent = parent
        self.packed = False
        self.options = kwargs
        self.pack_options = {}

    def pack(self, **kwargs):
        self.packed = True
        self.pack_options = kwargs

    def pack_forget(self):
        self.packed = False

    def pack_configure(self, **kwargs):
        self.pack_options.update(kwargs)

    def place(self, **kwargs):
        self.place_options = kwargs

    def place_forget(self):
        pass

    def configure(self, **kwargs):
        self.options.update(kwargs)

    def winfo_toplevel(self):
        return self.parent.winfo_toplevel()

class FakeCanvas:
    def __init__(self, _parent, **kwargs):
        self.options = kwargs
        self.polygons = []
        self.window_options = {}
        self.items = {}
        self.bindings = {}
        self.next_item = 1
        self.image_count = 0

    def pack(self, **_kwargs):
        pass

    def place(self, **kwargs):
        self.place_options = kwargs

    def place_forget(self):
        pass

    def lift(self, tag_or_id):
        # Like tkinter: on a Canvas, lift() raises an item and needs its id.
        pass

    def configure(self, **kwargs):
        self.options.update(kwargs)

    def bind(self, event, callback):
        self.bindings[event] = callback

    def delete(self, target):
        self.polygons.clear()
        if isinstance(target, int):
            self.items.pop(target, None)
        elif target == "all":
            self.items.clear()
        else:
            self.items = {
                item_id: item
                for item_id, item in self.items.items()
                if target not in item["tags"]
            }

    def create_polygon(self, *points, **kwargs):
        self.polygons.append((points, kwargs))
        return self._create("polygon", points, kwargs)

    def create_image(self, x, y, **kwargs):
        self.image_count += 1
        return self._create("image", (x, y), kwargs)

    def create_text(self, x, y, **kwargs):
        return self._create("text", (x, y), kwargs)

    def create_line(self, *points, **kwargs):
        return self._create("line", points, kwargs)

    def create_rectangle(self, *points, **kwargs):
        return self._create("rectangle", points, kwargs)

    def _create(self, kind, coords, options):
        item_id = self.next_item
        self.next_item += 1
        self.items[item_id] = {
            "kind": kind,
            "coords": tuple(coords),
            "options": options,
            "tags": options.get("tags", ()),
        }
        return item_id

    def create_window(self, *_args, **kwargs):
        self.window_options = kwargs
        return 1

    def coords(self, item_id, *coords):
        if coords and item_id in self.items:
            self.items[item_id]["coords"] = tuple(coords)
        return self.items.get(item_id, {}).get("coords", ())

    def itemconfigure(self, _item, **kwargs):
        self.window_options.update(kwargs)

    def tag_lower(self, _item):
        pass

    def bbox(self, item_id):
        item = self.items.get(item_id)
        if item is None or item["kind"] != "text":
            return None
        text = item["options"].get("text", "")
        font = item["options"].get("font", ("Segoe UI", 10))
        size = font[1] if isinstance(font, tuple) else 10
        width = len(text) * (size * 0.6)
        height = size * 1.4
        x, y = item["coords"]
        return int(x), int(y), int(x + width + 1), int(y + height + 1)
class FakeText:
    def __init__(self, parent, **kwargs):
        self.parent = parent
        self.content = ""
        self.state = kwargs.get("state")
        self.options = kwargs
        self.see_calls = []
        self.y_scroll_command = None
        self.scroll_actions = []
        self.fraction = (0.0, 1.0)

    def configure(self, **kwargs):
        self.options.update(kwargs)
        if "state" in kwargs:
            self.state = kwargs["state"]
        if "yscrollcommand" in kwargs:
            self.y_scroll_command = kwargs["yscrollcommand"]

    def pack(self, **_kwargs):
        pass

    def pack_forget(self):
        pass

    def place(self, **_kwargs):
        pass

    def place_forget(self):
        pass

    def insert(self, _index, value):
        self.content += value
        if len(self.content) > 100:
            self.fraction = (0.0, 0.5)
        if self.y_scroll_command is not None:
            self.y_scroll_command(*self.fraction)

    def get(self, _start, _end):
        return self.content[:-1] if self.content.endswith("\n") else self.content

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

    def winfo_toplevel(self):
        return self.parent.winfo_toplevel()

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
        self.options = kwargs

    def configure(self, **kwargs):
        self.options.update(kwargs)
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
        self.options = {}
        self.update_count = 0
        self.current_focus = None

    def title(self, value):
        self.title_value = value

    def overrideredirect(self, value):
        self.overrideredirect_value = value

    def attributes(self, *values):
        self.attributes_set.append(values)

    def configure(self, **kwargs):
        self.options.update(kwargs)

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
        self.current_focus = self

    def focus_get(self):
        return self.current_focus

    def winfo_toplevel(self):
        return self

    def update_idletasks(self):
        self.update_count += 1

    def winfo_id(self):
        return 42

    def frame(self):
        return "0x1234"


class FakeRoot:
    def __init__(
        self, platform, mainloop_action=None, loop_step=None, stop_when=None
    ):
        self.platform = platform
        self.window = FakeWindow()
        self.backdrop = FakeWindow()
        self.toplevel_count = 0
        self.entry = None
        self.output = None
        self.hint = None
        self.canvas = None
        self.frames = []
        self.pointer_x = 620
        self.pointer_y = 310
        self.after_callback = None
        self.destroyed = False
        self.quit_called = False
        self.mainloop_error = None
        self.idle_update_count = 0
        self.mainloop_action = mainloop_action
        self.loop_step = loop_step
        self.stop_when = stop_when
        self.poll_count = 0

    def withdraw(self):
        pass

    def after(self, _milliseconds, callback):
        self.after_callback = callback

    def after_idle(self, callback):
        callback()

    def update_idletasks(self):
        self.idle_update_count += 1

    def winfo_pointerx(self):
        return self.pointer_x

    def winfo_pointery(self):
        return self.pointer_y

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
        assert self.backdrop.visible
        assert self.window.geometry_value == "600x112+300+394"
        self.platform.hotkey.press()
        self.after_callback()
        assert not self.window.visible
        assert not self.backdrop.visible
        self.platform.hotkey.press()
        self.after_callback()
        assert self.window.visible
        assert self.window.bindings["<Escape>"](None) == "break"
        assert not self.window.visible
        assert not self.backdrop.visible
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
        self.root.toplevel_count += 1
        return self.root.window if self.root.toplevel_count == 1 else self.root.backdrop

    def Entry(self, window, **kwargs):
        self.root.entry = FakeEntry(window, **kwargs)
        return self.root.entry

    def Frame(self, parent, **kwargs):
        frame = FakeFrame(parent, **kwargs)
        self.root.frames.append(frame)
        return frame

    def Canvas(self, parent, **kwargs):
        self.root.canvas = FakeCanvas(parent, **kwargs)
        return self.root.canvas

    def Text(self, parent, **kwargs):
        self.root.output = FakeText(parent, **kwargs)
        return self.root.output

    def Scrollbar(self, parent, **kwargs):
        self.root.scrollbar = FakeScrollbar(parent, **kwargs)
        return self.root.scrollbar

    def Label(self, parent, **kwargs):
        if parent is self.root.backdrop:
            self.root.backdrop_label = FakeLabel(parent, **kwargs)
            return self.root.backdrop_label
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
    monkeypatch.setattr(
        system,
        "overlay_monitor_bounds",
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


@pytest.mark.parametrize("theme", ("frosted", "mist", "dim"))
def test_overlay_toggles_centered_window_and_esc_hides_it(theme, monkeypatch):
    monkeypatch.setattr(windows_overlay, "get_overlay_theme", lambda: theme)
    if theme in {"frosted", "mist"}:
        monkeypatch.setattr(
            windows_overlay, "load_overlay_imaging", lambda: (object(),)
        )
        monkeypatch.setattr(
            windows_overlay,
            "capture_overlay_backdrop",
            lambda *_args, **_kwargs: object(),
        )
    system = FakeOverlayPlatform()
    tk = FakeTk(system)

    assert overlay.run_overlay(system, tk) == 0

    assert system.hotkey.started and system.hotkey.stopped
    assert system.work_area_queries == [(620, 310), (620, 310)]
    assert system.monitor_queries == [(620, 310), (620, 310)]
    assert tk.root.window.overrideredirect_value
    assert tk.root.entry.options["font"] == ("Segoe UI", 15)
    assert tk.root.canvas is None
    assert tk.root.window.options["bg"] == "#1b1d22"
    assert tk.root.entry.options["bg"] == "#292c32"
    assert tk.root.entry.options["fg"] == "#f2f3f5"
    assert tk.root.entry.options["highlightthickness"] == 0
    assert tk.root.output.options["highlightthickness"] == 0
    assert tk.root.window.attributes_set == [("-topmost", True)]
    assert tk.root.entry.focus_count == 2
    assert tk.root.window.focus_count == 2
    assert tk.root.destroyed


def test_backdrop_click_hides_box_and_backdrop_together():
    system = FakeOverlayPlatform()

    def reveal_then_click_backdrop(root):
        system.hotkey.press()
        root.after_callback()
        assert root.window.visible and root.backdrop.visible
        assert root.backdrop.bindings["<Button-1>"](None) == "break"

    tk = FakeTk(
        system,
        mainloop_action=reveal_then_click_backdrop,
        stop_when=lambda root: not root.window.visible and not root.backdrop.visible,
    )

    assert overlay.run_overlay(system, tk) == 0
    assert not tk.root.window.visible
    assert not tk.root.backdrop.visible


def test_focus_leaving_overlay_hides_box_and_backdrop_together():
    system = FakeOverlayPlatform()

    def reveal_then_switch_app(root):
        system.hotkey.press()
        root.after_callback()
        assert root.window.visible and root.backdrop.visible
        root.window.current_focus = root.output
        root.window.bindings["<FocusOut>"](None)
        assert root.window.visible and root.backdrop.visible
        root.window.current_focus = None
        root.window.bindings["<FocusOut>"](None)

    tk = FakeTk(
        system,
        mainloop_action=reveal_then_switch_app,
        stop_when=lambda root: not root.window.visible and not root.backdrop.visible,
    )

    assert overlay.run_overlay(system, tk) == 0
    assert not tk.root.window.visible
    assert not tk.root.backdrop.visible


def test_overlay_output_resize_keeps_monitor_center_and_entry_focus(monkeypatch):
    system = FakeOverlayPlatform()
    system.work_area = (100, 50, 1100, 850)

    def run_list(_command, settle, *, on_result):
        result = Result.success("safe result")
        on_result(Intent("say"), result)
        settle(result)

    monkeypatch.setattr(overlay, "run_chain", run_list)

    def reveal_and_submit(root):
        system.hotkey.press()
        root.after_callback()
        system.work_area = (1100, 100, 2100, 900)
        root.entry.value = "list"
        root.entry.bindings["<Return>"](None)

    tk = FakeTk(
        system,
        mainloop_action=reveal_and_submit,
        stop_when=lambda root: "safe result" in root.output.content,
    )

    assert overlay.run_overlay(system, tk) == 0

    assert tk.root.window.geometry_value == "600x340+300+280"
    assert system.work_area_queries == [(620, 310)]
    assert tk.root.output.content == "safe result\n"
    assert tk.root.entry.value == ""
    assert tk.root.entry.focus_count == 2
    assert tk.root.window.update_count >= 2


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


def test_overlay_theme_defaults_and_persists(monkeypatch, tmp_path):
    monkeypatch.setattr(windows_overlay.sys, "platform", "win32")

    assert _get_overlay_theme(tmp_path) == "frosted"
    ok, message = windows_overlay.set_overlay_theme("DIM", tmp_path)

    assert ok
    assert message == "Overlay theme set to dim."
    assert _get_overlay_theme(tmp_path) == "dim"

    ok, message = windows_overlay.set_overlay_theme("MIST", tmp_path)

    assert ok
    assert message == "Overlay theme set to mist."
    assert _get_overlay_theme(tmp_path) == "mist"

    for unsupported in ("rain", "box"):
        ok, message = windows_overlay.set_overlay_theme(unsupported, tmp_path)
        assert not ok
        assert all(name in message for name in ("frosted", "mist", "dim"))
        assert _get_overlay_theme(tmp_path) == "mist"


def test_overlay_box_theme_defaults_and_persists_separately(monkeypatch, tmp_path):
    monkeypatch.setattr(windows_overlay.sys, "platform", "win32")

    assert _get_overlay_box_theme(tmp_path) == "smoke"
    assert windows_overlay.set_overlay_theme("mist", tmp_path)[0]

    ok, message = windows_overlay.set_overlay_box_theme("GLASS", tmp_path)

    assert ok
    assert message == "Overlay box theme set to glass."
    assert _get_overlay_box_theme(tmp_path) == "glass"
    assert _get_overlay_theme(tmp_path) == "mist"

    ok, message = windows_overlay.set_overlay_box_theme("rain", tmp_path)

    assert not ok
    assert all(name in message for name in ("glass", "smoke", "pearl"))
    assert _get_overlay_box_theme(tmp_path) == "glass"


def test_interactive_shell_overlay_theme_command(monkeypatch, tmp_path):
    monkeypatch.setattr(windows_overlay.sys, "platform", "win32")
    monkeypatch.setattr(windows_overlay, "_config_dir", lambda: tmp_path)

    result = run_line("overlay theme mist")

    assert result is not None and result.ok
    assert result.message == "Overlay theme set to mist."
    assert _get_overlay_theme(tmp_path) == "mist"

    result = run_line("overlay theme rain")

    assert result is not None and not result.ok
    assert all(name in result.message for name in ("frosted", "mist", "dim"))
    assert _get_overlay_theme(tmp_path) == "mist"


@pytest.mark.parametrize("theme", ("frosted", "mist", "dim"))
def test_terminal_overlay_theme_command(monkeypatch, capsys, theme):
    calls = []
    monkeypatch.setattr(
        windows_overlay,
        "set_overlay_theme",
        lambda selected: calls.append(selected) or (True, f"theme {selected}"),
    )

    assert terminal.main(["overlay", "theme", theme.upper()]) == 0

    assert calls == [theme]
    assert capsys.readouterr().out.strip() == f"theme {theme}"


@pytest.mark.parametrize("box_theme", ("glass", "smoke", "pearl"))
def test_terminal_overlay_box_command(monkeypatch, capsys, box_theme):
    calls = []
    monkeypatch.setattr(
        windows_overlay,
        "set_overlay_box_theme",
        lambda selected: calls.append(selected) or (True, f"box {selected}"),
    )

    assert terminal.main(["overlay", "box", box_theme.upper()]) == 0

    assert calls == [box_theme]
    assert capsys.readouterr().out.strip() == f"box {box_theme}"


def test_interactive_shell_overlay_box_command(monkeypatch, tmp_path):
    monkeypatch.setattr(windows_overlay.sys, "platform", "win32")
    monkeypatch.setattr(windows_overlay, "_config_dir", lambda: tmp_path)

    result = run_line("overlay box pearl")

    assert result is not None and result.ok
    assert result.message == "Overlay box theme set to pearl."
    assert _get_overlay_box_theme(tmp_path) == "pearl"

    result = run_line("overlay box rain")

    assert result is not None and not result.ok
    assert all(name in result.message for name in ("glass", "smoke", "pearl"))
    assert _get_overlay_box_theme(tmp_path) == "pearl"


def test_overlay_theme_command_reopens_after_hiding_and_keeps_state(
    work, fake, monkeypatch, tmp_path
):
    attach_overlay(fake, monkeypatch)
    child = work / "child"
    child.mkdir()
    captured_themes = []
    config_dir = tmp_path / "config"
    monkeypatch.setattr(windows_overlay.sys, "platform", "win32")
    monkeypatch.setattr(windows_overlay, "_config_dir", lambda: config_dir)
    monkeypatch.setattr(
        windows_overlay,
        "get_overlay_theme",
        lambda: _get_overlay_theme(config_dir),
    )
    monkeypatch.setattr(
        windows_overlay, "load_overlay_imaging", lambda: (object(),)
    )

    def capture_backdrop(*_args, **kwargs):
        master = kwargs["master"]
        assert not master.window.visible
        assert not master.backdrop.visible
        if kwargs["theme"] == "mist":
            assert master.idle_update_count > 0
        captured_themes.append(kwargs["theme"])
        return object()

    monkeypatch.setattr(
        windows_overlay, "capture_overlay_backdrop", capture_backdrop
    )

    stage = 0

    def reveal_and_go_to_child(root):
        fake.hotkey.press()
        root.after_callback()
        root.entry.value = "go child"
        root.entry.bindings["<Return>"](None)

    def advance(root):
        nonlocal stage
        if stage == 0 and "Now in" in root.output.content:
            root.entry.value = "overlay theme mist"
            root.entry.bindings["<Return>"](None)
            stage = 1
        elif stage == 1 and "Overlay theme set to mist." in root.output.content:
            assert root.window.visible
            assert root.backdrop.visible
            assert root.window.current_focus is root.entry
            root.entry.bindings["<Up>"](None)
            assert root.entry.value == "overlay theme mist"
            root.entry.bindings["<Up>"](None)
            assert root.entry.value == "go child"
            root.entry.bindings["<Down>"](None)
            assert root.entry.value == "overlay theme mist"
            root.entry.bindings["<Down>"](None)
            assert root.entry.value == ""
            root.theme_reopened = True
            stage = 2

    tk = FakeTk(
        fake,
        mainloop_action=reveal_and_go_to_child,
        loop_step=advance,
        stop_when=lambda root: stage == 2,
    )

    assert overlay.run_overlay(fake, tk) == 0

    assert captured_themes == ["frosted", "mist"]
    assert tk.root.window.visible
    assert tk.root.backdrop.visible
    assert Path.cwd() == child


def test_invalid_overlay_theme_does_not_hide_or_reopen(monkeypatch, tmp_path):
    system = FakeOverlayPlatform()
    captured_themes = []
    config_dir = tmp_path / "config"
    monkeypatch.setattr(windows_overlay.sys, "platform", "win32")
    monkeypatch.setattr(windows_overlay, "_config_dir", lambda: config_dir)
    monkeypatch.setattr(
        windows_overlay,
        "get_overlay_theme",
        lambda: _get_overlay_theme(config_dir),
    )
    monkeypatch.setattr(
        windows_overlay, "load_overlay_imaging", lambda: (object(),)
    )

    def capture_backdrop(*_args, **kwargs):
        captured_themes.append(kwargs["theme"])
        assert not kwargs["master"].window.visible
        assert not kwargs["master"].backdrop.visible
        return object()

    monkeypatch.setattr(
        windows_overlay, "capture_overlay_backdrop", capture_backdrop
    )

    def reveal_and_submit_invalid_theme(root):
        system.hotkey.press()
        root.after_callback()
        root.entry.value = "overlay theme rain"
        root.entry.bindings["<Return>"](None)

    tk = FakeTk(
        system,
        mainloop_action=reveal_and_submit_invalid_theme,
        stop_when=lambda root: "Choose 'frosted'" in root.output.content,
    )

    assert overlay.run_overlay(system, tk) == 0

    assert captured_themes == ["frosted"]
    assert tk.root.window.visible
    assert tk.root.backdrop.visible
    assert tk.root.window.current_focus is tk.root.entry
    assert _get_overlay_theme(config_dir) == "frosted"


def test_overlay_box_command_reopens_with_new_box_and_focus(
    monkeypatch, tmp_path
):
    system = FakeOverlayPlatform()
    config_dir = tmp_path / "config"
    screenshot_themes = []
    box_themes = []
    monkeypatch.setattr(windows_overlay.sys, "platform", "win32")
    monkeypatch.setattr(windows_overlay, "_config_dir", lambda: config_dir)
    monkeypatch.setattr(windows_overlay, "get_overlay_theme", lambda: "dim")
    monkeypatch.setattr(
        windows_overlay,
        "get_overlay_box_theme",
        lambda: _get_overlay_box_theme(config_dir),
    )
    monkeypatch.setattr(
        windows_overlay, "load_overlay_imaging", lambda: (object(),) * 5
    )

    def capture_screenshot(_imaging, bounds):
        screenshot_themes.append(bounds)
        if len(screenshot_themes) == 2:
            assert not tk.root.window.visible
            assert not tk.root.backdrop.visible
            assert tk.root.idle_update_count > 0
        return object()

    def capture_box(_imaging, screenshot, _bounds, box_bounds, *, master, theme):
        assert screenshot is not None
        assert box_bounds[2] - box_bounds[0] == overlay._BOX_WIDTH
        assert not master.window.visible
        assert not master.backdrop.visible
        box_themes.append(theme)
        return SimpleNamespace(theme=theme)

    monkeypatch.setattr(
        windows_overlay, "capture_overlay_screenshot", capture_screenshot
    )
    monkeypatch.setattr(
        windows_overlay, "capture_overlay_box_image", capture_box
    )

    def reveal_and_submit_box_theme(root):
        system.hotkey.press()
        root.after_callback()
        root.entry.value = "overlay box pearl"
        root.entry.bindings["<Return>"](None)

    tk = FakeTk(
        system,
        mainloop_action=reveal_and_submit_box_theme,
        stop_when=lambda root: (
            "Overlay box theme set to pearl." in root.output.content
            and root.window.visible
        ),
    )

    assert overlay.run_overlay(system, tk) == 0

    assert box_themes == ["smoke", "pearl"]
    assert len(screenshot_themes) == 2
    assert tk.root.window.visible and tk.root.backdrop.visible
    assert tk.root.window.current_focus is tk.root.entry
    assert tk.root.canvas.image_count == 2
    text_colors = {
        item["options"].get("fill")
        for item in tk.root.canvas.items.values()
        if item["kind"] == "text"
    }
    assert {"#ffffff", "#20242a", "#343a43"} <= text_colors
    tk.root.entry.bindings["<Up>"](None)
    assert tk.root.entry.value == "overlay box pearl"


def test_invalid_box_name_keeps_current_overlay_open(monkeypatch, tmp_path):
    system = FakeOverlayPlatform()
    config_dir = tmp_path / "config"
    monkeypatch.setattr(windows_overlay.sys, "platform", "win32")
    monkeypatch.setattr(windows_overlay, "_config_dir", lambda: config_dir)
    monkeypatch.setattr(windows_overlay, "get_overlay_theme", lambda: "dim")
    monkeypatch.setattr(
        windows_overlay,
        "get_overlay_box_theme",
        lambda: _get_overlay_box_theme(config_dir),
    )

    def reveal_and_submit_invalid_box(root):
        system.hotkey.press()
        root.after_callback()
        root.entry.value = "overlay box rain"
        root.entry.bindings["<Return>"](None)

    tk = FakeTk(
        system,
        mainloop_action=reveal_and_submit_invalid_box,
        stop_when=lambda root: (
            "Choose 'glass', 'smoke', or 'pearl'" in root.output.content
        ),
    )

    assert overlay.run_overlay(system, tk) == 0

    assert tk.root.window.visible and tk.root.backdrop.visible
    assert tk.root.idle_update_count == 0
    assert _get_overlay_box_theme(config_dir) == "smoke"


@pytest.mark.parametrize(
    ("imaging", "reason"),
    [
        (None, "Pillow isn't installed"),
        ((object(),) * 5, "screen capture unavailable"),
    ],
)
def test_box_theme_falls_back_to_solid_smoke(
    monkeypatch, imaging, reason
):
    monkeypatch.setattr(windows_overlay, "get_overlay_theme", lambda: "dim")
    monkeypatch.setattr(
        windows_overlay, "get_overlay_box_theme", lambda: "glass"
    )
    monkeypatch.setattr(
        windows_overlay, "load_overlay_imaging", lambda: imaging
    )
    monkeypatch.setattr(
        windows_overlay, "capture_overlay_screenshot", lambda *_args: None
    )
    system = FakeOverlayPlatform()
    tk = FakeTk(
        system,
        mainloop_action=lambda root: (
            system.hotkey.press(),
            root.after_callback(),
        ),
        stop_when=lambda root: (
            "Glass box unavailable" in root.output.content
        ),
    )

    assert overlay.run_overlay(system, tk) == 0

    assert reason in tk.root.output.content
    assert tk.root.canvas is None
    assert tk.root.entry.options["bg"] == "#292c32"
    assert tk.root.window.visible
    assert tk.root.window.current_focus is tk.root.entry


@pytest.mark.parametrize("box_theme", ("glass", "smoke", "pearl"))
def test_overlay_box_surface_transforms_screenshot(box_theme):
    operations = []

    class FakeImage:
        def __init__(self, size):
            self.size = size

        def crop(self, bounds):
            operations.append(("crop", bounds))
            return FakeImage((bounds[2] - bounds[0], bounds[3] - bounds[1]))

        def convert(self, mode):
            operations.append(("convert", mode))
            return self

        def resize(self, size, resample):
            operations.append(("resize", size, resample))
            return FakeImage(size)

        def transform(self, size, method, mesh, resample):
            operations.append(("transform", size, method, len(mesh), resample))
            return FakeImage(size)

        def filter(self, effect):
            operations.append(("filter", effect))
            return self

    class FakeBrightness:
        def __init__(self, image):
            self.image = image

        def enhance(self, factor):
            operations.append(("brightness", factor))
            return self.image

    resampling = SimpleNamespace(
        LANCZOS="lanczos", BILINEAR="bilinear", BICUBIC="bicubic"
    )
    image = SimpleNamespace(
        Resampling=resampling,
        Transform=SimpleNamespace(MESH="mesh"),
        new=lambda mode, size, color: (
            operations.append(("new", mode, size, color)) or FakeImage(size)
        ),
        blend=lambda source, tint, alpha: (
            operations.append(("blend", source.size, tint.size, alpha))
            or FakeImage(source.size)
        ),
    )
    image_enhance = SimpleNamespace(Brightness=FakeBrightness)
    image_filter = SimpleNamespace(GaussianBlur=lambda radius: ("blur", radius))
    image_tk = SimpleNamespace(
        PhotoImage=lambda source, master: (source, master)
    )
    imaging = (image, image_enhance, image_filter, object(), image_tk)
    screenshot = FakeImage((1920, 1080))
    monitor_bounds = (-1920, 0, 0, 1080)
    box_bounds = (-1500, 100, -900, 440)
    master = object()

    surface, surface_master = _capture_overlay_box_image(
        imaging,
        screenshot,
        monitor_bounds,
        box_bounds,
        master=master,
        theme=box_theme,
    )

    assert surface.size == (600, 340)
    assert surface_master is master
    assert ("crop", (420, 100, 1020, 440)) in operations
    assert ("resize", (150, 85), "lanczos") in operations
    assert operations[-1] == ("resize", (600, 340), "bilinear")
    if box_theme == "glass":
        assert any(operation[0] == "transform" for operation in operations)
        assert ("brightness", 0.92) in operations
    elif box_theme == "smoke":
        assert any(operation[0] == "blend" for operation in operations)
    else:
        assert ("filter", ("blur", 3.0)) in operations
        assert any(operation[0] == "blend" for operation in operations)


def test_overlay_box_surface_only_builds_once_per_open(monkeypatch):
    system = FakeOverlayPlatform()
    screenshot_calls = []
    backdrop_screenshots = []
    box_calls = []
    monkeypatch.setattr(windows_overlay, "get_overlay_theme", lambda: "frosted")
    monkeypatch.setattr(
        windows_overlay, "get_overlay_box_theme", lambda: "glass"
    )
    monkeypatch.setattr(
        windows_overlay, "load_overlay_imaging", lambda: (object(),) * 5
    )
    def capture_screenshot(*_args):
        assert not tk.root.window.visible
        assert not tk.root.backdrop.visible
        screenshot = object()
        screenshot_calls.append(screenshot)
        return screenshot

    def capture_backdrop(*_args, screenshot, **_kwargs):
        backdrop_screenshots.append(screenshot)
        return object()

    def capture_box(_imaging, screenshot, *_args, **_kwargs):
        box_calls.append(screenshot)
        return object()

    monkeypatch.setattr(
        windows_overlay, "capture_overlay_screenshot", capture_screenshot
    )
    monkeypatch.setattr(
        windows_overlay, "capture_overlay_backdrop", capture_backdrop
    )
    monkeypatch.setattr(
        windows_overlay, "capture_overlay_box_image", capture_box
    )

    def type_hide_and_reopen(root):
        system.hotkey.press()
        root.after_callback()
        root.entry.value = "typed input"
        root.entry.bindings["<KeyRelease>"](None)
        assert len(screenshot_calls) == 1
        assert tk.root.canvas.image_count == 1
        canvas = tk.root.canvas
        canvas.bindings["<Button-1>"](SimpleNamespace(x=30, y=24))
        canvas.bindings["<B1-Motion>"](SimpleNamespace(x=66, y=24))
        assert root.entry.selection_present()
        canvas.bindings["<ButtonRelease-1>"](SimpleNamespace(x=66, y=24))
        root.entry.bindings["<<Paste>>"](None)
        root.entry.value = "x" * 100
        root.entry.icursor("end")
        root.entry.bindings["<KeyRelease>"](None)
        input_items = [
            item
            for item in canvas.items.values()
            if item["kind"] == "text"
            and item["options"].get("font") == ("Segoe UI", 15)
        ]
        assert input_items
        assert all(len(item["options"].get("text", "")) < 100 for item in input_items)
        assert len(screenshot_calls) == 1
        system.hotkey.press()
        root.after_callback()
        system.hotkey.press()
        root.after_callback()

    tk = FakeTk(
        system,
        mainloop_action=type_hide_and_reopen,
        stop_when=lambda root: len(screenshot_calls) == 2 and root.window.visible,
    )

    assert overlay.run_overlay(system, tk) == 0

    assert len(screenshot_calls) == 2
    assert len(box_calls) == 2
    assert backdrop_screenshots == screenshot_calls
    assert box_calls == screenshot_calls
    assert tk.root.canvas.image_count == 2
    assert any(
        item["kind"] == "polygon"
        and item["options"].get("outline") == "#f4fbff"
        for item in tk.root.canvas.items.values()
    )


def test_box_panel_displays_and_scrolls_output_after_resizing(monkeypatch):
    system = FakeOverlayPlatform()
    screenshot_calls = []
    monkeypatch.setattr(windows_overlay, "get_overlay_theme", lambda: "dim")
    monkeypatch.setattr(
        windows_overlay, "get_overlay_box_theme", lambda: "smoke"
    )
    monkeypatch.setattr(
        windows_overlay, "load_overlay_imaging", lambda: (object(),) * 5
    )
    monkeypatch.setattr(
        windows_overlay,
        "capture_overlay_screenshot",
        lambda *_args: screenshot_calls.append(True) or object(),
    )
    monkeypatch.setattr(
        windows_overlay,
        "capture_overlay_box_image",
        lambda *_args, **_kwargs: object(),
    )
    output_text = "\n".join(f"line {index}" for index in range(30))

    def run_output(_command, settle, *, on_result):
        result = Result.success(output_text)
        on_result(Intent("say"), result)
        settle(result)

    monkeypatch.setattr(overlay, "run_chain", run_output)
    verified = False

    def reveal_and_submit(root):
        system.hotkey.press()
        root.after_callback()
        root.entry.value = "harmless"
        root.entry.bindings["<Return>"](None)

    def check_output_panel(root):
        nonlocal verified
        if verified or output_text not in root.output.content:
            return
        assert root.window.geometry_value == "600x340+300+280"
        assert screenshot_calls == [True]
        assert root.canvas.image_count == 1
        image_item = next(
            item_id
            for item_id, item in root.canvas.items.items()
            if item["kind"] == "image"
        )
        assert root.canvas.coords(image_item) == (0, 0)
        text = {
            item["options"].get("text")
            for item in root.canvas.items.values()
            if item["kind"] == "text"
        }
        assert "line 0" in text  # a new result starts at the top
        assert "line 29" not in text
        root.entry.bindings["<Next>"](None)
        assert "line 0" not in {
            item["options"].get("text")
            for item in root.canvas.items.values()
            if item["kind"] == "text"
        }
        root.entry.bindings["<Control-End>"](None)
        assert "line 29" in {
            item["options"].get("text")
            for item in root.canvas.items.values()
            if item["kind"] == "text"
        }
        assert root.window.current_focus is root.entry
        verified = True

    tk = FakeTk(
        system,
        mainloop_action=reveal_and_submit,
        loop_step=check_output_panel,
        stop_when=lambda _root: verified,
    )

    assert overlay.run_overlay(system, tk) == 0

    assert verified
    assert screenshot_calls == [True]


@pytest.mark.parametrize("theme", ("frosted", "mist"))
def test_overlay_backdrop_captures_downscaled_monitor_screenshot(
    theme, monkeypatch
):
    operations = []

    class FakeImage:
        def __init__(self, size):
            self.size = size

        def resize(self, size, resample):
            operations.append(("resize", size, resample))
            return FakeImage(size)

        def filter(self, blur):
            operations.append(("filter", blur))
            return self

        def convert(self, mode):
            operations.append(("convert", mode))
            return FakeImage(self.size)

    class FakeImageGrab:
        @staticmethod
        def grab(**kwargs):
            operations.append(("grab", kwargs))
            return FakeImage((1920, 1080))

    class FakeBrightness:
        def __init__(self, image):
            self.image = image

        def enhance(self, factor):
            operations.append(("brightness", factor))
            return self.image

    resampling = SimpleNamespace(LANCZOS="lanczos", BILINEAR="bilinear")
    image_enhance = SimpleNamespace(Brightness=FakeBrightness)
    image_filter = SimpleNamespace(GaussianBlur=lambda radius: ("blur", radius))
    image = SimpleNamespace(
        Resampling=resampling,
        new=lambda mode, size, color: (
            operations.append(("new", mode, size, color)) or FakeImage(size)
        ),
        blend=lambda source, haze, alpha: (
            operations.append(("blend", source.size, haze.size, alpha))
            or FakeImage(source.size)
        ),
    )
    image_tk = SimpleNamespace(PhotoImage=lambda source, master: (source, master))
    bounds = (-1920, 0, 0, 1080)
    master = object()
    monkeypatch.setattr(
        windows_overlay, "capture_overlay_screenshot", _capture_overlay_screenshot
    )

    photo, photo_master = windows_overlay.capture_overlay_backdrop(
        (image, image_enhance, image_filter, FakeImageGrab, image_tk),
        bounds,
        master=master,
        theme=theme,
    )

    assert photo.size == (1920, 1080)
    assert photo_master is master
    expected = [
        ("grab", {"bbox": bounds, "all_screens": True}),
        ("resize", (480, 270), "lanczos"),
    ]
    if theme == "frosted":
        expected.extend(
            [
                ("filter", ("blur", 1080 / 224)),
                ("brightness", 0.89),
            ]
        )
    else:
        expected.extend(
            [
                ("filter", ("blur", 1080 / 1024)),
                ("convert", "RGB"),
                ("new", "RGB", (480, 270), (205, 220, 238)),
                ("blend", (480, 270), (480, 270), 0.12),
            ]
        )
    expected.append(("resize", (1920, 1080), "bilinear"))
    assert operations == expected


def test_native_monitor_bounds_use_pointer_monitor_with_negative_origin():
    api = object.__new__(windows_overlay._WindowsOverlayApi)
    pointer_calls = []

    def monitor_from_point(point, _flags):
        pointer_calls.append((point.x, point.y))
        return 7

    def get_monitor_info(monitor, info_pointer):
        assert monitor == 7
        info = windows_overlay.ctypes.cast(
            info_pointer,
            windows_overlay.ctypes.POINTER(windows_overlay._MONITORINFO),
        ).contents
        info.rcMonitor.left = -1920
        info.rcMonitor.top = 0
        info.rcMonitor.right = 0
        info.rcMonitor.bottom = 1080
        info.rcWork.left = -1920
        info.rcWork.top = 40
        info.rcWork.right = 0
        info.rcWork.bottom = 1080
        return True

    api.user32 = SimpleNamespace(
        MonitorFromPoint=monitor_from_point,
        GetMonitorInfoW=get_monitor_info,
    )

    assert api.monitor_bounds(-900, 300) == (-1920, 0, 0, 1080)
    assert api.monitor_work_area(-900, 300) == (-1920, 40, 0, 1080)
    assert pointer_calls == [(-900, 300), (-900, 300)]


def test_dpi_awareness_requests_per_monitor_v2(monkeypatch):
    monkeypatch.setattr(windows_overlay.sys, "platform", "win32")
    calls = []

    class FakeWindowsFunction:
        def __call__(self, context):
            calls.append(context.value)
            return True

    user32 = SimpleNamespace(
        SetProcessDpiAwarenessContext=FakeWindowsFunction()
    )
    monkeypatch.setattr(
        windows_overlay.ctypes, "WinDLL", lambda *_args, **_kwargs: user32, raising=False
    )

    _enable_per_monitor_dpi_awareness()

    assert calls == [windows_overlay.ctypes.c_void_p(-4).value]


def test_overlay_window_uses_absolute_native_monitor_coordinates(monkeypatch):
    monkeypatch.setattr(windows_overlay.sys, "platform", "win32")
    calls = []

    class FakeWindowsFunction:
        def __call__(self, *args):
            calls.append(args)
            return True

    user32 = SimpleNamespace(SetWindowPos=FakeWindowsFunction())
    monkeypatch.setattr(
        windows_overlay.ctypes, "WinDLL", lambda *_args, **_kwargs: user32, raising=False
    )
    window = FakeWindow()

    _place_overlay_window(window, -1920, 0, 1920, 1080)

    assert window.geometry_value == "1920x1080"
    assert calls == [
        (0x1234, None, -1920, 0, 1920, 1080, 0x0004 | 0x0010)
    ]


@pytest.mark.parametrize("theme", ("frosted", "mist"))
def test_image_theme_falls_back_to_dim_when_pillow_is_missing(
    monkeypatch, capsys, theme
):
    monkeypatch.setattr(windows_overlay, "get_overlay_theme", lambda: theme)
    system = FakeOverlayPlatform(monitor_bounds=(-1920, 0, 0, 1080))
    tk = FakeTk(
        system,
        mainloop_action=lambda root: (
            system.hotkey.press(),
            root.after_callback(),
        ),
        stop_when=lambda root: (
            f"{theme.title()} theme unavailable" in root.output.content
        ),
    )

    assert overlay.run_overlay(system, tk) == 0

    assert tk.root.backdrop.geometry_value == "1920x1080-1920+0"
    assert tk.root.backdrop.visible
    assert f"{theme.title()} theme unavailable" in tk.root.output.content
    assert "Pillow isn't installed" in tk.root.output.content
    assert "py -3 -m pip install Pillow" in tk.root.output.content
    assert "pipx inject shelly Pillow" in tk.root.output.content
    assert tk.root.backdrop.attributes_set[-1] == ("-alpha", 0.31)
    assert capsys.readouterr().out == ""


@pytest.mark.parametrize("theme", ("frosted", "mist"))
def test_image_theme_capture_failure_falls_back_to_dim(monkeypatch, theme):
    monkeypatch.setattr(windows_overlay, "get_overlay_theme", lambda: theme)
    monkeypatch.setattr(windows_overlay, "load_overlay_imaging", lambda: (object(),))

    def fail_capture(*_args, **_kwargs):
        raise OSError("screen unavailable")

    monkeypatch.setattr(windows_overlay, "capture_overlay_backdrop", fail_capture)
    system = FakeOverlayPlatform()
    tk = FakeTk(
        system,
        mainloop_action=lambda root: (
            system.hotkey.press(),
            root.after_callback(),
        ),
        stop_when=lambda root: "screen unavailable" in root.output.content,
    )

    assert overlay.run_overlay(system, tk) == 0

    assert "screen unavailable" in tk.root.output.content
    assert "pipx inject shelly Pillow" in tk.root.output.content
    assert tk.root.backdrop.attributes_set[-1] == ("-alpha", 0.31)


def test_dim_theme_does_not_capture_a_screenshot(monkeypatch):
    monkeypatch.setattr(windows_overlay, "get_overlay_theme", lambda: "dim")
    monkeypatch.setattr(
        windows_overlay,
        "capture_overlay_backdrop",
        lambda *_args, **_kwargs: pytest.fail("dim theme must not capture"),
    )
    system = FakeOverlayPlatform()
    tk = FakeTk(
        system,
        mainloop_action=lambda root: (
            system.hotkey.press(),
            root.after_callback(),
        ),
        stop_when=lambda root: root.window.visible,
    )

    assert overlay.run_overlay(system, tk) == 0

    assert tk.root.backdrop.visible
    assert tk.root.backdrop.attributes_set[-1] == ("-alpha", 0.31)
    assert tk.root.output.content == ""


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
        "autostart off | autostart status | "
        "theme frosted | theme mist | theme dim | "
        "box glass | box smoke | box pearl]"
    )


def test_overlay_help_topic_is_available():
    result = run_line("help overlay")

    assert result.ok
    assert "Ctrl+Alt+Space" in result.message
    assert "mist" in result.message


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
    assert not tk.root.backdrop.visible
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


def test_rounding_corners_never_breaks_the_overlay(monkeypatch):
    monkeypatch.setattr(windows_overlay.sys, "platform", "win32")
    # A window without a native handle just stays square.
    windows_overlay.round_overlay_window(object(), 600, 112, 28)