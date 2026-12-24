"""Windows global-hotkey and monitor helpers for Shelly's overlay."""

import ast
import ctypes
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import uuid
from ctypes import wintypes
from pathlib import Path
from types import ModuleType
from typing import Any, Callable

from .base import OverlayHotkey, PlatformError

_HOTKEY_ID = 0x5348
_WM_HOTKEY = 0x0312
_WM_QUIT = 0x0012
_MOD_ALT = 0x0001
_MOD_CONTROL = 0x0002
_VK_SPACE = 0x20
_ERROR_HOTKEY_ALREADY_REGISTERED = 1409
_PM_NOREMOVE = 0x0000
_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
_DETACHED_PROCESS = getattr(subprocess, "DETACHED_PROCESS", 0x00000008)
_START_TIMEOUT = 8.0
_TOKEN_PATTERN = re.compile(r"^[0-9a-f]{32}$")
_SWP_NOZORDER = 0x0004
_SWP_NOACTIVATE = 0x0010
_AUTOSTART_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
_AUTOSTART_VALUE = "ShellyOverlay"
_OVERLAY_THEMES = ("frosted", "mist", "dim")
_OVERLAY_THEME_OPTIONS = "'frosted', 'mist', or 'dim'"
_OVERLAY_BOX_THEMES = ("glass", "smoke", "pearl")
_OVERLAY_BOX_THEME_OPTIONS = "'glass', 'smoke', or 'pearl'"
_SCREENSHOT_UNSET = object()


def _config_dir() -> Path:
    return Path.home() / ".shelly"


def get_overlay_theme(config_dir: str | Path | None = None) -> str:
    theme_path = (Path(config_dir) if config_dir is not None else _config_dir()) / (
        "overlay-theme"
    )
    try:
        theme = theme_path.read_text(encoding="ascii").strip().casefold()
    except FileNotFoundError:
        return "frosted"
    except (OSError, UnicodeError) as error:
        raise PlatformError(f"I couldn't read the saved overlay theme: {error}") from error
    if theme not in _OVERLAY_THEMES:
        raise PlatformError(
            f"The saved overlay theme is invalid. Choose {_OVERLAY_THEME_OPTIONS}."
        )
    return theme


def set_overlay_theme(
    theme: str, config_dir: str | Path | None = None
) -> tuple[bool, str]:
    if not sys.platform.startswith("win"):
        return False, "Overlay themes aren't supported on this platform yet."
    theme = theme.casefold()
    if theme not in _OVERLAY_THEMES:
        return False, f"Choose {_OVERLAY_THEME_OPTIONS} for the overlay theme."
    theme_path = (Path(config_dir) if config_dir is not None else _config_dir()) / (
        "overlay-theme"
    )
    try:
        theme_path.parent.mkdir(parents=True, exist_ok=True)
        theme_path.write_text(theme, encoding="ascii")
    except OSError as error:
        return False, f"I couldn't save the overlay theme: {error}"
    return True, f"Overlay theme set to {theme}."


def get_overlay_box_theme(config_dir: str | Path | None = None) -> str:
    theme_path = (
        Path(config_dir) if config_dir is not None else _config_dir()
    ) / "overlay-box-theme"
    try:
        theme = theme_path.read_text(encoding="ascii").strip().casefold()
    except FileNotFoundError:
        return "smoke"
    except (OSError, UnicodeError) as error:
        raise PlatformError(
            f"I couldn't read the saved overlay box theme: {error}"
        ) from error
    if theme not in _OVERLAY_BOX_THEMES:
        raise PlatformError(
            f"The saved overlay box theme is invalid. Choose "
            f"{_OVERLAY_BOX_THEME_OPTIONS}."
        )
    return theme


def set_overlay_box_theme(
    theme: str, config_dir: str | Path | None = None
) -> tuple[bool, str]:
    if not sys.platform.startswith("win"):
        return False, "Overlay box themes aren't supported on this platform yet."
    theme = theme.casefold()
    if theme not in _OVERLAY_BOX_THEMES:
        return False, f"Choose {_OVERLAY_BOX_THEME_OPTIONS} for the overlay box."
    theme_path = (
        Path(config_dir) if config_dir is not None else _config_dir()
    ) / "overlay-box-theme"
    try:
        theme_path.parent.mkdir(parents=True, exist_ok=True)
        theme_path.write_text(theme, encoding="ascii")
    except OSError as error:
        return False, f"I couldn't save the overlay box theme: {error}"
    return True, f"Overlay box theme set to {theme}."


def load_overlay_imaging() -> (
    tuple[ModuleType, ModuleType, ModuleType, ModuleType, ModuleType] | None
):
    try:
        from PIL import Image, ImageEnhance, ImageFilter, ImageGrab, ImageTk
    except (ImportError, OSError):
        return None
    return Image, ImageEnhance, ImageFilter, ImageGrab, ImageTk


def capture_overlay_screenshot(
    imaging: tuple[ModuleType, ModuleType, ModuleType, ModuleType, ModuleType],
    bounds: tuple[int, int, int, int],
) -> Any:
    image_grab = imaging[3]
    return image_grab.grab(bbox=bounds, all_screens=True)


def capture_overlay_backdrop(
    imaging: tuple[ModuleType, ModuleType, ModuleType, ModuleType, ModuleType],
    bounds: tuple[int, int, int, int],
    *,
    master: object,
    theme: str,
    screenshot: Any = _SCREENSHOT_UNSET,
) -> object:
    if theme not in {"frosted", "mist"}:
        raise ValueError("Only frosted and mist themes capture a backdrop.")
    image, image_enhance, image_filter, _image_grab, image_tk = imaging
    left, top, right, bottom = bounds
    width, height = right - left, bottom - top
    if width <= 0 or height <= 0:
        raise ValueError("The current monitor has invalid dimensions.")

    if screenshot is _SCREENSHOT_UNSET:
        screenshot = capture_overlay_screenshot(imaging, bounds)
    elif screenshot is None:
        raise OSError("Screen capture is unavailable.")
    resampling = getattr(image, "Resampling", image)
    small = screenshot.resize(
        (max(1, width // 4), max(1, height // 4)), resampling.LANCZOS
    )
    if theme == "frosted":
        radius = max(1.75, min(width, height) / 224)
    else:
        radius = max(0.5, min(width, height) / 1024)
    blurred = small.filter(image_filter.GaussianBlur(radius=radius))
    if theme == "frosted":
        styled = image_enhance.Brightness(blurred).enhance(0.89)
    else:
        source = blurred.convert("RGB")
        haze = image.new("RGB", source.size, (205, 220, 238))
        styled = image.blend(source, haze, 0.12)
    backdrop = styled.resize((width, height), resampling.BILINEAR)
    return image_tk.PhotoImage(backdrop, master=master)


def _lens_mesh(width: int, height: int) -> list[tuple]:
    columns = 4
    rows = 3
    xs = [round(index * width / columns) for index in range(columns + 1)]
    ys = [round(index * height / rows) for index in range(rows + 1)]

    def refract(x: int, y: int) -> tuple[float, float]:
        dx = (x - width / 2) / max(1, width / 2)
        dy = (y - height / 2) / max(1, height / 2)
        scale = 1 + 0.045 * (dx * dx + dy * dy)
        source_x = min(width - 1, max(0, width / 2 + dx * width / 2 * scale))
        source_y = min(height - 1, max(0, height / 2 + dy * height / 2 * scale))
        return source_x, source_y

    mesh = []
    for row in range(rows):
        for column in range(columns):
            x0, x1 = xs[column], xs[column + 1]
            y0, y1 = ys[row], ys[row + 1]
            quad = (
                *refract(x0, y0),
                *refract(x0, y1),
                *refract(x1, y1),
                *refract(x1, y0),
            )
            mesh.append(((x0, y0, x1, y1), quad))
    return mesh


def capture_overlay_box_image(
    imaging: tuple[ModuleType, ModuleType, ModuleType, ModuleType, ModuleType],
    screenshot: Any,
    monitor_bounds: tuple[int, int, int, int],
    box_bounds: tuple[int, int, int, int],
    *,
    master: object,
    theme: str,
) -> object:
    if theme not in _OVERLAY_BOX_THEMES:
        raise ValueError("Choose 'glass', 'smoke', or 'pearl' for the box theme.")

    image, image_enhance, image_filter, _image_grab, image_tk = imaging
    monitor_left, monitor_top, _right, _bottom = monitor_bounds
    left, top, right, bottom = box_bounds
    width, height = right - left, bottom - top
    if width <= 0 or height <= 0:
        raise ValueError("The overlay box has invalid dimensions.")

    crop = screenshot.crop((
        left - monitor_left,
        top - monitor_top,
        right - monitor_left,
        bottom - monitor_top,
    )).convert("RGB")
    resampling = getattr(image, "Resampling", image)
    small_size = (max(1, width // 4), max(1, height // 4))
    small = crop.resize(small_size, resampling.LANCZOS)

    if theme == "glass":
        transform = getattr(image, "Transform", image)
        bicubic = getattr(resampling, "BICUBIC", resampling.BILINEAR)
        small = small.transform(
            small.size,
            transform.MESH,
            _lens_mesh(*small.size),
            resample=bicubic,
        )
        styled = small.filter(image_filter.GaussianBlur(0.65))
        styled = image_enhance.Brightness(styled).enhance(0.92)
    elif theme == "smoke":
        dark = image.new("RGB", small.size, (14, 17, 22))
        blended = image.blend(small, dark, 0.66)
        styled = blended.filter(image_filter.GaussianBlur(1.0))
    else:
        blurred = small.filter(image_filter.GaussianBlur(3.0))
        pearl = image.new("RGB", small.size, (174, 186, 202))
        milky = image.blend(blurred, pearl, 0.63)
        styled = image_enhance.Brightness(milky).enhance(0.78)

    surface = styled.resize((width, height), resampling.BILINEAR)
    return image_tk.PhotoImage(surface, master=master)


def enable_per_monitor_dpi_awareness() -> None:
    if not sys.platform.startswith("win"):
        return
    try:
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        set_context = getattr(user32, "SetProcessDpiAwarenessContext", None)
        if set_context is not None:
            set_context.argtypes = [wintypes.HANDLE]
            set_context.restype = wintypes.BOOL
            if set_context(ctypes.c_void_p(-4)):
                return
            get_context = getattr(user32, "GetThreadDpiAwarenessContext", None)
            get_awareness = getattr(user32, "GetAwarenessFromDpiAwarenessContext", None)
            if get_context is not None and get_awareness is not None:
                get_context.restype = wintypes.HANDLE
                get_awareness.argtypes = [wintypes.HANDLE]
                get_awareness.restype = ctypes.c_int
                if get_awareness(get_context()) == 2:
                    return

        shcore = ctypes.WinDLL("shcore", use_last_error=True)
        set_process_awareness = shcore.SetProcessDpiAwareness
        set_process_awareness.argtypes = [ctypes.c_int]
        set_process_awareness.restype = ctypes.c_long
        result = set_process_awareness(2)
        if result == 0:
            return
        if result & 0xFFFFFFFF == 0x80070005:
            get_process_awareness = shcore.GetProcessDpiAwareness
            awareness = ctypes.c_int()
            get_process_awareness.argtypes = [
                wintypes.HANDLE,
                ctypes.POINTER(ctypes.c_int),
            ]
            get_process_awareness.restype = ctypes.c_long
            if get_process_awareness(None, ctypes.byref(awareness)) == 0:
                if awareness.value == 2:
                    return
        raise PlatformError(
            "I couldn't enable per-monitor display scaling for the overlay "
            f"(Windows error 0x{result & 0xFFFFFFFF:08x})."
        )
    except (AttributeError, OSError) as error:
        raise PlatformError(
            f"I couldn't enable per-monitor display scaling for the overlay: {error}"
        ) from error


def place_overlay_window(
    window: Any, x: int, y: int, width: int, height: int
) -> None:
    if not sys.platform.startswith("win"):
        raise PlatformError("The Shelly overlay isn't supported on this platform yet.")
    window.geometry(f"{width}x{height}")
    window.update_idletasks()
    try:
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        set_window_pos = user32.SetWindowPos
        set_window_pos.argtypes = [
            wintypes.HWND,
            wintypes.HWND,
            wintypes.INT,
            wintypes.INT,
            wintypes.INT,
            wintypes.INT,
            wintypes.UINT,
        ]
        set_window_pos.restype = wintypes.BOOL
        frame = int(window.frame(), 0)
        if not set_window_pos(
            frame,
            None,
            x,
            y,
            width,
            height,
            _SWP_NOZORDER | _SWP_NOACTIVATE,
        ):
            raise OSError(ctypes.get_last_error(), "SetWindowPos failed")
    except (AttributeError, OSError) as error:
        raise PlatformError(f"I couldn't position the overlay window: {error}") from error


def round_overlay_window(window: Any, width: int, height: int, radius: int) -> None:
    """Clip a window to rounded corners. Cosmetic, so failures leave it square."""
    if not sys.platform.startswith("win"):
        return
    try:
        frame = int(window.frame(), 0)
        gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        create_region = gdi32.CreateRoundRectRgn
        create_region.argtypes = [wintypes.INT] * 6
        create_region.restype = wintypes.HANDLE
        delete_object = gdi32.DeleteObject
        delete_object.argtypes = [wintypes.HANDLE]
        set_region = user32.SetWindowRgn
        set_region.argtypes = [wintypes.HWND, wintypes.HANDLE, wintypes.BOOL]
        set_region.restype = wintypes.INT
        region = create_region(0, 0, width + 1, height + 1, radius * 2, radius * 2)
        # Windows owns the region once it has been set.
        if region and not set_region(frame, region, True):
            delete_object(region)
    except (AttributeError, OSError, ValueError, ctypes.ArgumentError):
        return


def _lock_path(config_dir: Path | None = None) -> Path:
    return (config_dir or _config_dir()) / "overlay.lock"


def _stop_path(config_dir: Path | None = None) -> Path:
    return (config_dir or _config_dir()) / "overlay.stop"


def _status_path(token: str, config_dir: Path | None = None) -> Path:
    if _TOKEN_PATTERN.fullmatch(token) is None:
        raise ValueError("The overlay startup token is invalid.")
    return (config_dir or _config_dir()) / f"overlay-start-{token}.json"


def _acquire_lock(config_dir: Path | None = None):
    import msvcrt

    path = _lock_path(config_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    handle = path.open("a+b")
    try:
        handle.seek(0, os.SEEK_END)
        if handle.tell() == 0:
            handle.write(b"\0")
            handle.flush()
        handle.seek(0)
        msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
    except OSError:
        handle.close()
        return None
    return handle


def _release_lock(handle) -> None:
    import msvcrt

    try:
        handle.seek(0)
        msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
    finally:
        handle.close()


def _overlay_is_running(config_dir: Path | None = None) -> bool:
    handle = _acquire_lock(config_dir)
    if handle is None:
        return True
    _release_lock(handle)
    return False


def request_overlay_stop(
    config_dir: Path | None = None,
    *,
    is_running: Callable[[Path | None], bool] | None = None,
    sleep: Callable[[float], None] | None = None,
    monotonic: Callable[[], float] | None = None,
    timeout: float = 5.0,
) -> tuple[bool, str]:
    if not sys.platform.startswith("win"):
        return False, "The Shelly overlay isn't supported on this platform yet."
    is_running = _overlay_is_running if is_running is None else is_running
    sleep = time.sleep if sleep is None else sleep
    monotonic = time.monotonic if monotonic is None else monotonic
    try:
        if not is_running(config_dir):
            return False, "The Shelly overlay isn't running."
        stop_path = _stop_path(config_dir)
        stop_path.parent.mkdir(parents=True, exist_ok=True)
        stop_path.write_text("stop", encoding="ascii")
        deadline = monotonic() + timeout
        while is_running(config_dir):
            if monotonic() >= deadline:
                return False, "The Shelly overlay didn't stop before the timeout."
            sleep(0.05)
    except OSError as error:
        return False, f"I couldn't stop the Shelly overlay: {error}"
    return True, "Shelly overlay stopped."


def _write_start_status(
    token: str, ready: bool, message: str = "", config_dir: Path | None = None
) -> None:
    status = _status_path(token, config_dir)
    status.parent.mkdir(parents=True, exist_ok=True)
    status.write_text(
        json.dumps({"ready": ready, "message": message}),
        encoding="utf-8",
    )


def log_overlay_error(
    context: str,
    error: BaseException | str,
    *,
    config_dir: Path | None = None,
) -> None:
    detail = error if isinstance(error, str) else type(error).__name__
    try:
        log_path = (config_dir or _config_dir()) / "overlay.log"
        log_path.parent.mkdir(parents=True, exist_ok=True)
        with log_path.open("a", encoding="utf-8") as handle:
            handle.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} {context}: {detail}\n")
    except OSError:
        pass


def _find_pythonw(python_executable: str) -> Path | None:
    python_path = Path(python_executable)
    pythonw = (
        python_path
        if python_path.name.casefold() == "pythonw.exe"
        else python_path.with_name("pythonw.exe")
    )
    if pythonw.is_file():
        return pythonw
    found = shutil.which("pythonw.exe")
    return Path(found) if found else None


def _build_overlay_autostart_command(
    pythonw: str | Path, launcher_script: str | Path
) -> str:
    return f'"{pythonw}" "{launcher_script}"'


def _overlay_autostart_script(package_root: str | Path) -> str:
    return (
        "import os\n"
        "import sys\n"
        f"_PACKAGE_ROOT = {str(package_root)!r}\n"
        "sys.path.insert(0, _PACKAGE_ROOT)\n"
        "os.environ['PYTHONPATH'] = os.pathsep.join(\n"
        "    filter(None, [_PACKAGE_ROOT, os.environ.get('PYTHONPATH', '')])\n"
        ")\n"
        "from shelly.ui.terminal import main\n"
        "raise SystemExit(main(['overlay', 'start']))\n"
    )


def overlay_autostart(
    action: str,
    *,
    registry=None,
    python_executable: str | None = None,
    package_root: str | Path | None = None,
    config_dir: str | Path | None = None,
) -> tuple[bool, str]:
    if not sys.platform.startswith("win"):
        return False, "Overlay autostart isn't supported on this platform yet."
    if action not in {"on", "off", "status"}:
        return False, "Usage: shelly overlay autostart [on | off | status]"

    if registry is None:
        try:
            import winreg as registry
        except ImportError:
            return False, "Windows registry access isn't available."

    try:
        if action == "on":
            python_executable = (
                sys.executable if python_executable is None else python_executable
            )
            pythonw = _find_pythonw(python_executable)
            if pythonw is None:
                return False, f"I couldn't find pythonw.exe beside {python_executable}."
            package_root = (
                Path(__file__).resolve().parents[2]
                if package_root is None
                else Path(package_root)
            )
            launcher_script = (Path(config_dir) if config_dir else _config_dir()) / (
                "overlay_autostart.py"
            )
            launcher_script.parent.mkdir(parents=True, exist_ok=True)
            launcher_script.write_text(
                _overlay_autostart_script(package_root), encoding="utf-8"
            )
            command = _build_overlay_autostart_command(pythonw, launcher_script)
            with registry.CreateKeyEx(
                registry.HKEY_CURRENT_USER,
                _AUTOSTART_KEY,
                0,
                registry.KEY_SET_VALUE,
            ) as key:
                registry.SetValueEx(
                    key, _AUTOSTART_VALUE, 0, registry.REG_SZ, command
                )
            return True, "Shelly overlay autostart enabled."

        if action == "off":
            try:
                with registry.OpenKey(
                    registry.HKEY_CURRENT_USER,
                    _AUTOSTART_KEY,
                    0,
                    registry.KEY_SET_VALUE,
                ) as key:
                    try:
                        registry.DeleteValue(key, _AUTOSTART_VALUE)
                    except FileNotFoundError:
                        pass
            except FileNotFoundError:
                pass
            return True, "Shelly overlay autostart disabled."

        try:
            with registry.OpenKey(
                registry.HKEY_CURRENT_USER,
                _AUTOSTART_KEY,
                0,
                registry.KEY_QUERY_VALUE,
            ) as key:
                command, value_type = registry.QueryValueEx(key, _AUTOSTART_VALUE)
        except FileNotFoundError:
            return True, "Shelly overlay autostart is off."

        if value_type != registry.REG_SZ or not isinstance(command, str):
            return False, "Shelly's overlay autostart entry isn't a valid command."
        paths_match = re.fullmatch(r'^"([^"]+)"\s+"([^"]+)"$', command)
        if paths_match is None:
            return False, "Shelly's overlay autostart entry isn't a valid command."
        missing_paths = [
            path
            for path in paths_match.groups()
            if not Path(path).is_file()
        ]
        if missing_paths:
            return True, (
                "Shelly overlay autostart is enabled, but a saved path no longer "
                f"exists: {missing_paths[0]}. Run 'shelly overlay autostart on' again."
            )
        try:
            script_lines = (
                Path(paths_match.group(2)).read_text(encoding="utf-8").splitlines()
            )
            package_line = next(
                line for line in script_lines if line.startswith("_PACKAGE_ROOT = ")
            )
            saved_package_root = ast.literal_eval(
                package_line.removeprefix("_PACKAGE_ROOT = ")
            )
        except (OSError, StopIteration, SyntaxError, ValueError):
            return False, "Shelly's overlay autostart script isn't valid."
        if not isinstance(saved_package_root, str):
            return False, "Shelly's overlay autostart script isn't valid."
        if not Path(saved_package_root).is_dir():
            return True, (
                "Shelly overlay autostart is enabled, but a saved path no longer "
                f"exists: {saved_package_root}. "
                "Run 'shelly overlay autostart on' again."
            )
        return True, "Shelly overlay autostart is enabled."
    except OSError as error:
        return False, f"I couldn't update Shelly overlay autostart: {error}"


def start_overlay_background(
    python_executable: str | None = None,
    *,
    config_dir: Path | None = None,
    popen: Callable[..., object] | None = None,
    sleep: Callable[[float], None] | None = None,
    monotonic: Callable[[], float] | None = None,
    timeout: float = _START_TIMEOUT,
) -> tuple[bool, str]:
    if not sys.platform.startswith("win"):
        return False, "The Shelly overlay isn't supported on this platform yet."

    def fail(message: str) -> tuple[bool, str]:
        log_overlay_error(
            "Background overlay startup failed", message, config_dir=config_dir
        )
        return False, message

    python_executable = sys.executable if python_executable is None else python_executable
    pythonw = _find_pythonw(python_executable)
    if pythonw is None:
        return fail(f"I couldn't find pythonw.exe beside {python_executable}.")

    popen = subprocess.Popen if popen is None else popen
    sleep = time.sleep if sleep is None else sleep
    monotonic = time.monotonic if monotonic is None else monotonic
    token = uuid.uuid4().hex
    status_path = _status_path(token, config_dir)
    try:
        status_path.unlink(missing_ok=True)
        process = popen(
            [
                str(pythonw),
                "-m",
                "shelly",
                "overlay",
                "--background",
                token,
            ],
            cwd=str(Path.cwd()),
            env=os.environ.copy(),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=_DETACHED_PROCESS | _NO_WINDOW,
            close_fds=True,
        )
    except (OSError, subprocess.SubprocessError) as error:
        return fail(f"I couldn't start Shelly's background overlay: {error}")

    deadline = monotonic() + timeout
    while monotonic() < deadline:
        try:
            if status_path.is_file():
                status = json.loads(status_path.read_text(encoding="utf-8"))
                status_path.unlink(missing_ok=True)
                if not isinstance(status, dict) or not isinstance(status.get("ready"), bool):
                    return fail("The background overlay returned an invalid startup status.")
                if status["ready"]:
                    return True, "Shelly overlay started. Press Ctrl+Alt+Space to show it."
                message = status.get("message")
                reason = str(message) if isinstance(message, str) and message else (
                    "The background overlay couldn't register its hotkey."
                )
                return fail(reason)
            if process.poll() is not None:
                return fail("The background overlay exited before registering its hotkey.")
        except (OSError, ValueError, json.JSONDecodeError) as error:
            try:
                status_path.unlink(missing_ok=True)
            except OSError:
                pass
            return fail(f"I couldn't check whether the background overlay started: {error}")
        sleep(0.05)
    try:
        if process.poll() is None:
            process.terminate()
    except (OSError, subprocess.SubprocessError) as error:
        return fail(
            "The background overlay didn't register its hotkey before the timeout; "
            f"I couldn't stop the process: {error}"
        )
    return fail("The background overlay didn't register its hotkey before the timeout.")


def run_background_overlay(token: str) -> int:
    if not sys.platform.startswith("win"):
        return 1
    try:
        _status_path(token)
    except ValueError as error:
        log_overlay_error("Invalid background startup request", error)
        return 1
    from .windows import WindowsPlatform
    from ..ui.overlay import run_overlay

    return run_overlay(WindowsPlatform(), background_token=token)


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
        self._instance_lock = None

    def acquire_instance(self) -> bool:
        self._instance_lock = _acquire_lock()
        if self._instance_lock is None:
            return False
        try:
            _stop_path().unlink(missing_ok=True)
        except OSError:
            _release_lock(self._instance_lock)
            self._instance_lock = None
            raise
        return True

    def release_instance(self) -> None:
        if self._instance_lock is not None:
            handle = self._instance_lock
            self._instance_lock = None
            _release_lock(handle)

    def stop_requested(self) -> bool:
        return _stop_path().is_file()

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

    def _monitor_info(self, x: int, y: int) -> _MONITORINFO:
        monitor = self.user32.MonitorFromPoint(_POINT(x, y), 2)
        if not monitor:
            raise OSError(ctypes.get_last_error(), "MonitorFromPoint failed")
        info = _MONITORINFO()
        info.cbSize = ctypes.sizeof(info)
        if not self.user32.GetMonitorInfoW(monitor, ctypes.byref(info)):
            raise OSError(ctypes.get_last_error(), "GetMonitorInfoW failed")
        return info

    def monitor_bounds(self, x: int, y: int) -> tuple[int, int, int, int]:
        rect = self._monitor_info(x, y).rcMonitor
        return rect.left, rect.top, rect.right, rect.bottom

    def monitor_work_area(self, x: int, y: int) -> tuple[int, int, int, int]:
        rect = self._monitor_info(x, y).rcWork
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
        self._instance_acquired = False

    @property
    def error(self) -> PlatformError | None:
        return self._error

    def start(self) -> None:
        if self._thread is not None:
            raise PlatformError("The overlay hotkey listener was already started.")
        acquire_instance = getattr(self._api, "acquire_instance", None)
        if acquire_instance is not None:
            try:
                if not acquire_instance():
                    raise PlatformError("The Shelly overlay is already running.")
                self._instance_acquired = True
            except PlatformError:
                raise
            except OSError as error:
                raise PlatformError(f"I couldn't reserve the Shelly overlay: {error}") from error
        self._thread = threading.Thread(
            target=self._listen, name="shelly-overlay-hotkey", daemon=True
        )
        try:
            self._thread.start()
        except RuntimeError as error:
            self._error = PlatformError(f"I couldn't start the overlay hotkey listener: {error}")
            self._release_instance()
            raise self._error from error
        if not self._ready.wait(timeout=5):
            if self._thread_id is not None:
                self._api.post_quit(self._thread_id)
                self._thread.join(timeout=2)
            if not self._thread.is_alive():
                self._release_instance()
            raise PlatformError("Windows didn't respond while registering the overlay hotkey.")
        if self._error is not None:
            self._thread.join()
            self._release_instance()
            raise self._error

    def stop(self) -> None:
        if self._thread is None or not self._thread.is_alive():
            self._release_instance()
            return
        if self._thread_id is None or not self._api.post_quit(self._thread_id):
            raise PlatformError("I couldn't stop the overlay hotkey listener.")
        self._thread.join(timeout=2)
        if self._thread.is_alive():
            raise PlatformError("The overlay hotkey listener didn't stop.")
        self._release_instance()

    def stop_requested(self) -> bool:
        stop_requested = getattr(self._api, "stop_requested", None)
        return bool(stop_requested()) if stop_requested is not None else False

    def _release_instance(self) -> None:
        if not self._instance_acquired:
            return
        self._instance_acquired = False
        release_instance = getattr(self._api, "release_instance", None)
        if release_instance is not None:
            release_instance()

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


def monitor_bounds(x: int, y: int) -> tuple[int, int, int, int]:
    return _WindowsOverlayApi().monitor_bounds(x, y)