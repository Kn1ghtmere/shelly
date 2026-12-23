"""Windows global-hotkey command box."""

import importlib
import queue
from types import ModuleType

from .. import platform
from ..platform.base import Platform, PlatformError

_BOX_WIDTH = 440
_BOX_HEIGHT = 56
_POLL_INTERVAL_MS = 20


def _geometry(width: int, height: int, x: int, y: int) -> str:
    x_offset = f"+{x}" if x >= 0 else str(x)
    y_offset = f"+{y}" if y >= 0 else str(y)
    return f"{width}x{height}{x_offset}{y_offset}"


def run_overlay(
    system: Platform | None = None, tkinter_module: ModuleType | None = None
) -> int:
    system = system or platform.current()
    events: queue.SimpleQueue[None] = queue.SimpleQueue()
    hotkey = None
    root = None
    exit_code = 0

    try:
        hotkey = system.create_overlay_hotkey(lambda: events.put(None))
        hotkey.start()
        if hotkey.error is not None:
            raise hotkey.error
        tk = tkinter_module or importlib.import_module("tkinter")

        root = tk.Tk()
        root.withdraw()
        window = tk.Toplevel(root)
        window.withdraw()
        window.title("Shelly")
        window.attributes("-topmost", True)
        entry = tk.Entry(window)
        entry.pack(fill="both", expand=True, padx=12, pady=10)
        visible = False
        overlay_error: PlatformError | None = None

        def hide() -> None:
            nonlocal visible
            window.withdraw()
            visible = False

        def on_escape(_event):
            hide()
            return "break"

        def toggle() -> None:
            nonlocal visible, overlay_error
            if visible:
                hide()
                return
            try:
                left, top, right, bottom = system.overlay_work_area(
                    root.winfo_pointerx(), root.winfo_pointery()
                )
            except PlatformError as error:
                overlay_error = error
                root.quit()
                return
            x = left + (right - left - _BOX_WIDTH) // 2
            y = top + (bottom - top - _BOX_HEIGHT) // 2
            window.geometry(_geometry(_BOX_WIDTH, _BOX_HEIGHT, x, y))
            window.deiconify()
            window.lift()
            window.focus_force()
            entry.focus_set()
            visible = True

        def poll_hotkey() -> None:
            nonlocal overlay_error
            if hotkey.error is not None:
                overlay_error = hotkey.error
                root.quit()
                return
            while not events.empty():
                events.get()
                toggle()
                if overlay_error is not None:
                    root.quit()
                    return
            root.after(_POLL_INTERVAL_MS, poll_hotkey)

        window.bind("<Escape>", on_escape)
        window.bind("<Return>", lambda _event: "break")
        window.protocol("WM_DELETE_WINDOW", hide)
        root.after(_POLL_INTERVAL_MS, poll_hotkey)
        try:
            root.mainloop()
        except tk.TclError as error:
            print(f"Couldn't run the Shelly overlay: {error}")
            exit_code = 1
        if overlay_error is not None:
            raise overlay_error
    except PlatformError as error:
        print(error)
        exit_code = 1
    except ImportError as error:
        print(f"Couldn't load the overlay UI: {error}")
        exit_code = 1
    except KeyboardInterrupt:
        print()
    finally:
        try:
            if hotkey is not None:
                try:
                    hotkey.stop()
                except PlatformError as error:
                    print(error)
                    exit_code = 1
                if hotkey.error is not None and exit_code == 0:
                    print(hotkey.error)
                    exit_code = 1
        finally:
            if root is not None:
                root.destroy()

    return exit_code
