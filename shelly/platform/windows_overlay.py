"""Windows global-hotkey and monitor helpers for Shelly's overlay."""

import ctypes
import sys
import threading
from ctypes import wintypes
from typing import Callable

from .base import OverlayHotkey, PlatformError

_HOTKEY_ID = 0x5348
_WM_HOTKEY = 0x0312
_WM_QUIT = 0x0012
_MOD_ALT = 0x0001
_MOD_CONTROL = 0x0002
_VK_SPACE = 0x20
_ERROR_HOTKEY_ALREADY_REGISTERED = 1409
_PM_NOREMOVE = 0x0000


class _POINT(ctypes.Structure):
    _fields_ = [("x", wintypes.LONG), ("y", wintypes.LONG)]


class _MSG(ctypes.Structure):
    _fields_ = [
        ("hwnd", wintypes.HWND),
        ("message", wintypes.UINT),
        ("wParam", wintypes.WPARAM),
        ("lParam", wintypes.LPARAM),
        ("time", wintypes.DWORD),
        ("pt", _POINT),
    ]


class _RECT(ctypes.Structure):
    _fields_ = [
        ("left", wintypes.LONG),
        ("top", wintypes.LONG),
        ("right", wintypes.LONG),
        ("bottom", wintypes.LONG),
    ]


class _MONITORINFO(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD),
        ("rcMonitor", _RECT),
        ("rcWork", _RECT),
        ("dwFlags", wintypes.DWORD),
    ]


class _WindowsOverlayApi:
    def __init__(self):
        if not sys.platform.startswith("win"):
            raise PlatformError("The Shelly overlay isn't supported on this platform yet.")
        self.user32 = ctypes.WinDLL("user32", use_last_error=True)
        self.kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        self.user32.RegisterHotKey.argtypes = [
            wintypes.HWND, wintypes.INT, wintypes.UINT, wintypes.UINT
        ]
        self.user32.RegisterHotKey.restype = wintypes.BOOL
        self.user32.UnregisterHotKey.argtypes = [wintypes.HWND, wintypes.INT]
        self.user32.UnregisterHotKey.restype = wintypes.BOOL
        self.user32.PeekMessageW.argtypes = [
            ctypes.POINTER(_MSG), wintypes.HWND, wintypes.UINT, wintypes.UINT, wintypes.UINT
        ]
        self.user32.GetMessageW.argtypes = [
            ctypes.POINTER(_MSG), wintypes.HWND, wintypes.UINT, wintypes.UINT
        ]
        self.user32.GetMessageW.restype = ctypes.c_int
        self.user32.PostThreadMessageW.argtypes = [
            wintypes.DWORD, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM
        ]
        self.user32.PostThreadMessageW.restype = wintypes.BOOL
        self.user32.MonitorFromPoint.argtypes = [_POINT, wintypes.DWORD]
        self.user32.MonitorFromPoint.restype = wintypes.HANDLE
        self.user32.GetMonitorInfoW.argtypes = [
            wintypes.HANDLE, ctypes.POINTER(_MONITORINFO)
        ]
        self.user32.GetMonitorInfoW.restype = wintypes.BOOL
        self.kernel32.GetCurrentThreadId.restype = wintypes.DWORD

    def current_thread_id(self) -> int:
        return int(self.kernel32.GetCurrentThreadId())

    def prepare_message_queue(self) -> None:
        message = _MSG()
        self.user32.PeekMessageW(ctypes.byref(message), None, 0, 0, _PM_NOREMOVE)

    @staticmethod
    def last_error() -> int:
        return ctypes.get_last_error()

    def register_hotkey(self, modifiers: int, key: int) -> bool:
        ctypes.set_last_error(0)
        return bool(self.user32.RegisterHotKey(None, _HOTKEY_ID, modifiers, key))

    def unregister_hotkey(self) -> None:
        if not self.user32.UnregisterHotKey(None, _HOTKEY_ID):
            raise OSError(ctypes.get_last_error(), "UnregisterHotKey failed")

    def wait_for_hotkey(self) -> bool:
        message = _MSG()
        while True:
            result = self.user32.GetMessageW(ctypes.byref(message), None, 0, 0)
            if result == -1:
                raise OSError(ctypes.get_last_error(), "GetMessageW failed")
            if result == 0:
                return False
            if message.message == _WM_HOTKEY:
                return True

    def post_quit(self, thread_id: int) -> bool:
        return bool(self.user32.PostThreadMessageW(thread_id, _WM_QUIT, 0, 0))

    def monitor_work_area(self, x: int, y: int) -> tuple[int, int, int, int]:
        monitor = self.user32.MonitorFromPoint(_POINT(x, y), 2)
        if not monitor:
            raise OSError(ctypes.get_last_error(), "MonitorFromPoint failed")
        info = _MONITORINFO()
        info.cbSize = ctypes.sizeof(info)
        if not self.user32.GetMonitorInfoW(monitor, ctypes.byref(info)):
            raise OSError(ctypes.get_last_error(), "GetMonitorInfoW failed")
        rect = info.rcWork
        return rect.left, rect.top, rect.right, rect.bottom


class WindowsHotkeyListener(OverlayHotkey):
    def __init__(
        self,
        on_hotkey: Callable[[], None],
        api: _WindowsOverlayApi | None = None,
    ):
        self._on_hotkey = on_hotkey
        self._api = api if api is not None else _WindowsOverlayApi()
        self._thread: threading.Thread | None = None
        self._thread_id: int | None = None
        self._ready = threading.Event()
        self._error: PlatformError | None = None
        self._registered = False

    @property
    def error(self) -> PlatformError | None:
        return self._error

    def start(self) -> None:
        if self._thread is not None:
            raise PlatformError("The overlay hotkey listener was already started.")
        self._thread = threading.Thread(
            target=self._listen, name="shelly-overlay-hotkey", daemon=True
        )
        try:
            self._thread.start()
        except RuntimeError as error:
            self._error = PlatformError(f"I couldn't start the overlay hotkey listener: {error}")
            raise self._error from error
        if not self._ready.wait(timeout=5):
            if self._thread_id is not None:
                self._api.post_quit(self._thread_id)
                self._thread.join(timeout=2)
            raise PlatformError("Windows didn't respond while registering the overlay hotkey.")
        if self._error is not None:
            self._thread.join()
            raise self._error

    def stop(self) -> None:
        if self._thread is None or not self._thread.is_alive():
            return
        if self._thread_id is None or not self._api.post_quit(self._thread_id):
            raise PlatformError("I couldn't stop the overlay hotkey listener.")
        self._thread.join(timeout=2)
        if self._thread.is_alive():
            raise PlatformError("The overlay hotkey listener didn't stop.")

    def _listen(self) -> None:
        try:
            self._thread_id = self._api.current_thread_id()
            self._api.prepare_message_queue()
            if not self._api.register_hotkey(_MOD_CONTROL | _MOD_ALT, _VK_SPACE):
                if self._api.last_error() == _ERROR_HOTKEY_ALREADY_REGISTERED:
                    self._error = PlatformError("Ctrl+Alt+Space is already in use.")
                else:
                    self._error = PlatformError("I couldn't register Ctrl+Alt+Space.")
                return
            self._registered = True
        except Exception as error:
            self._error = PlatformError(f"I couldn't register Ctrl+Alt+Space: {error}")
            return
        finally:
            self._ready.set()

        try:
            while self._api.wait_for_hotkey():
                self._on_hotkey()
        except Exception as error:
            self._error = PlatformError(f"The overlay hotkey listener stopped: {error}")
        finally:
            if self._registered:
                try:
                    self._api.unregister_hotkey()
                except Exception as error:
                    self._error = PlatformError(f"I couldn't unregister the overlay hotkey: {error}")


def monitor_work_area(x: int, y: int) -> tuple[int, int, int, int]:
    return _WindowsOverlayApi().monitor_work_area(x, y)
