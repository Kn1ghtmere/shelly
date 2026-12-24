import json
import ntpath
import os
import re
import shlex
import shutil
import subprocess
import time
import webbrowser
from pathlib import Path
from typing import Callable

from .base import CloseAppError, InstalledApp, OverlayHotkey, Platform, PlatformError

_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
_DETACHED_PROCESS = getattr(subprocess, "DETACHED_PROCESS", 0x00000008)

# Windows virtual-key codes for the media and volume keys.
_VK_MEDIA = {"play": 0xB3, "pause": 0xB3, "stop": 0xB2, "next": 0xB0, "previous": 0xB1}
_VK_VOLUME_DOWN = 0xAE
_VK_VOLUME_UP = 0xAF
_SHELL_LAUNCHERS = {"cmd.exe", "powershell.exe"}
_FORCE_CLOSE_TIMEOUT = 5.0
_FORCE_CLOSE_POLL_INTERVAL = 0.2


class WindowsPlatform(Platform):
    key = "windows"
    supports_uninstall = True

    def create_overlay_hotkey(self, on_hotkey: Callable[[], None]) -> OverlayHotkey:
        from .windows_overlay import WindowsHotkeyListener

        return WindowsHotkeyListener(on_hotkey)

    def overlay_work_area(self, x: int, y: int) -> tuple[int, int, int, int]:
        from .windows_overlay import monitor_work_area

        try:
            return monitor_work_area(x, y)
        except OSError as error:
            raise PlatformError(f"I couldn't find the current monitor: {error}") from error

    def overlay_monitor_bounds(self, x: int, y: int) -> tuple[int, int, int, int]:
        from .windows_overlay import monitor_bounds

        try:
            return monitor_bounds(x, y)
        except OSError as error:
            raise PlatformError(f"I couldn't find the current monitor: {error}") from error

    def detect_apps(self) -> list[InstalledApp]:
        apps: dict[str, InstalledApp] = {}
        self._detect_registry_apps(apps)
        self._detect_shortcut_apps(apps)
        return sorted(apps.values(), key=lambda app: (app.name.casefold(), str(app.path).casefold()))

    @staticmethod
    def _detect_registry_apps(apps: dict[str, InstalledApp]) -> None:
        try:
            import winreg
        except ImportError as error:
            raise PlatformError("I couldn't read the Windows installed-app registry.") from error

        uninstall_key = r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall"
        keys = (
            (winreg.HKEY_CURRENT_USER, uninstall_key),
            (winreg.HKEY_LOCAL_MACHINE, uninstall_key),
            (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall"),
        )
        for hive, key_path in keys:
            try:
                root = winreg.OpenKey(hive, key_path)
            except OSError:
                continue
            with root:
                index = 0
                while True:
                    try:
                        subkey_name = winreg.EnumKey(root, index)
                    except OSError:
                        break
                    index += 1
                    try:
                        with winreg.OpenKey(root, subkey_name) as subkey:
                            name, _ = winreg.QueryValueEx(subkey, "DisplayName")
                            icon, _ = winreg.QueryValueEx(subkey, "DisplayIcon")
                            try:
                                component, _ = winreg.QueryValueEx(subkey, "SystemComponent")
                            except OSError:
                                component = 0
                    except OSError:
                        continue
                    path = _display_icon_path(str(icon))
                    if name and not component and path is not None and path.is_file():
                        _add_detected_app(apps, str(name), path)

    @staticmethod
    def _detect_shortcut_apps(apps: dict[str, InstalledApp]) -> None:
        script = r"""
$ErrorActionPreference = 'Stop'
$shell = New-Object -ComObject WScript.Shell
$roots = @(
    (Join-Path $env:APPDATA 'Microsoft\Windows\Start Menu\Programs'),
    (Join-Path $env:ProgramData 'Microsoft\Windows\Start Menu\Programs')
)
$apps = @()
foreach ($root in $roots) {
    if (Test-Path -LiteralPath $root) {
        Get-ChildItem -LiteralPath $root -Filter '*.lnk' -Recurse -File -ErrorAction SilentlyContinue |
            ForEach-Object {
                $shortcut = $shell.CreateShortcut($_.FullName)
                $target = $shortcut.TargetPath
                if ($target -and [IO.Path]::GetExtension($target) -ieq '.exe' -and
                    (Test-Path -LiteralPath $target -PathType Leaf)) {
                    $apps += [pscustomobject]@{ name = $_.BaseName; path = $target }
                }
            }
    }
}
ConvertTo-Json -InputObject @($apps) -Compress
"""
        try:
            done = subprocess.run(
                ["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
                capture_output=True, text=True, creationflags=_NO_WINDOW,
            )
        except OSError as error:
            raise PlatformError(f"I couldn't scan the Start menu for apps: {error}") from error
        if done.returncode != 0:
            raise PlatformError("I couldn't scan the Start menu for installed apps.")
        try:
            rows = json.loads(done.stdout or "[]")
        except json.JSONDecodeError as error:
            raise PlatformError("Windows returned an unreadable app list.") from error
        if isinstance(rows, dict):
            rows = [rows]
        for row in rows:
            if not isinstance(row, dict):
                continue
            name, raw_path = row.get("name"), row.get("path")
            if name and raw_path:
                path = Path(str(raw_path))
                if path.is_file():
                    _add_detected_app(apps, str(name), path)

    def open_app(self, name: str) -> None:
        if name.casefold().endswith(".lnk"):
            before = _safe_window_snapshot()
            try:
                process_name = _shortcut_process_name(name)
            except CloseAppError:
                process_name = None
            try:
                os.startfile(name)  # type: ignore[attr-defined]
            except OSError as error:
                raise _launch_error(name, error) from error
            if process_name:
                _focus_process_name(process_name, before)
            return

        if _is_shell_target(name):
            executable = _focus_executable(name)
            before = _safe_window_snapshot() if executable else {}
            try:
                os.startfile(name)  # type: ignore[attr-defined]
            except OSError as error:
                raise _launch_error(name, error) from error
            if executable:
                _focus_opened(executable, before)
            return

        found = shutil.which(name)
        if found:
            before = _safe_window_snapshot()
            if ntpath.basename(found).casefold() in _SHELL_LAUNCHERS:
                try:
                    os.startfile(found)  # type: ignore[attr-defined]
                except OSError as error:
                    raise _launch_error(name, error) from error
                _focus_opened(found, before)
                return
            _launch_with_shell_on_elevation(
                [found],
                found,
                name,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=_DETACHED_PROCESS,
            )
            _focus_opened(found, before)
            return
        try:
            executable = _focus_executable(name)
        except Exception:
            executable = None
        before = _safe_window_snapshot() if executable else {}
        try:
            os.startfile(name)  # type: ignore[attr-defined]
        except OSError as error:
            raise _launch_error(name, error) from error
        if executable:
            _focus_opened(executable, before)

    def open_url_in(self, app: str, url: str) -> None:
        exe = _find_exe(app)
        if exe is None:
            raise PlatformError(f"I couldn't find '{app}'. Is it installed?")
        before = _safe_window_snapshot()
        _launch_with_shell_on_elevation(
            [exe, url],
            exe,
            app,
            arguments=subprocess.list2cmdline([url]),
        )
        _focus_opened(exe, before)

    def open_url(self, url: str) -> None:
        try:
            controller = webbrowser.get()
        except Exception:
            controller = None
        windows_default = getattr(webbrowser, "WindowsDefault", ())
        executable = (
            _default_url_executable()
            if windows_default and isinstance(controller, windows_default)
            else None
        )
        before = _safe_window_snapshot() if executable else {}
        super().open_url(url)
        if executable:
            _focus_opened(executable, before)

    def close_app(self, name: str, process: str | None = None) -> None:
        image = _close_process_name(name, process)
        if ntpath.basename(image).casefold() == "explorer.exe":
            raise PlatformError(
                "I won't close explorer.exe because Windows uses it for the desktop and taskbar."
            )
        self._close_image(image)

    def close_app_with_options(
        self, name: str, process: str | None = None, *, force: bool = False,
        elevated: bool = False,
    ) -> None:
        image = _close_process_name(name, process)
        if ntpath.basename(image).casefold() == "explorer.exe":
            raise PlatformError(
                "I won't close explorer.exe because Windows uses it for the desktop and taskbar."
            )
        self._close_image(image, force=force, elevated=elevated)

    @staticmethod
    def _close_image(image: str, *, force: bool = False, elevated: bool = False) -> None:
        if not _process_is_running(image):
            raise CloseAppError("not-running", f"I don't see {image} running.")
        if elevated:
            return_code = _run_elevated_taskkill(image, force=force)
        else:
            command = ["taskkill"]
            if force:
                command.extend(["/F", "/T"])
            command.extend(["/IM", image])
            try:
                done = subprocess.run(
                    command, capture_output=True, text=True, creationflags=_NO_WINDOW
                )
            except OSError as error:
                raise CloseAppError(
                    "failed", f"I couldn't run taskkill for {image}: {error}"
                ) from error
            return_code = done.returncode

        if not _process_is_running(image):
            return
        if return_code == 5:
            raise CloseAppError(
                "access-denied",
                f"Windows denied permission to close {image}.",
            )
        if force:
            if _wait_for_process_exit(image):
                return
            if return_code == 0:
                raise CloseAppError(
                    "still-running",
                    f"{image} is still running after force close; it may have restarted.",
                )
            raise CloseAppError(
                "failed",
                f"taskkill couldn't close {image} (Windows exit code {return_code}); "
                "the process is still running or restarted.",
            )
        if return_code == 0:
            raise CloseAppError(
                "still-running", f"{image} is still running after the close request."
            )
        raise CloseAppError(
            "failed",
            f"taskkill couldn't close {image} (Windows exit code {return_code}); "
            "the process is still running.",
        )

    def uninstall_app(
        self, name: str, launch: str | None = None, process: str | None = None
    ) -> None:
        command = _uninstall_command(name, launch, process)
        try:
            subprocess.Popen(
                command,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=_DETACHED_PROCESS,
            )
        except OSError as error:
            raise PlatformError(f"I couldn't start the uninstaller for '{name}': {error}") from error

    def open_path(self, path: Path) -> None:
        try:
            os.startfile(str(path))  # type: ignore[attr-defined]
        except OSError as error:
            raise PlatformError(f"I couldn't open {path}: {error}") from error

    def reveal(self, path: Path) -> None:
        # explorer reports exit code 1 even when it works, so don't check it.
        subprocess.Popen(
            f'explorer /select,"{path}"',
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=_DETACHED_PROCESS,
        )

    def trash(self, path: Path) -> None:
        method = "DeleteDirectory" if path.is_dir() else "DeleteFile"
        script = (
            "Add-Type -AssemblyName Microsoft.VisualBasic; "
            f"[Microsoft.VisualBasic.FileIO.FileSystem]::{method}"
            "($env:SHELLY_TRASH, 'OnlyErrorDialogs', 'SendToRecycleBin')"
        )
        done = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
            env={**os.environ, "SHELLY_TRASH": str(path)},
            capture_output=True, text=True, creationflags=_NO_WINDOW,
        )
        if done.returncode != 0:
            raise PlatformError(f"I couldn't move {path.name} to the Recycle Bin.")

    # --- music ---------------------------------------------------------

    def _press(self, key_code: int, times: int = 1) -> None:
        import ctypes

        user32 = ctypes.windll.user32  # type: ignore[attr-defined]
        for _ in range(times):
            user32.keybd_event(key_code, 0, 0, 0)  # key down
            user32.keybd_event(key_code, 0, 2, 0)  # key up
            time.sleep(0.003)

    def media(self, action: str) -> None:
        # Play and pause are one key on Windows: it flips between them.
        self._press(_VK_MEDIA[action])

    def set_volume(self, percent: int, music_only: bool) -> str:
        # Windows has no built-in way to set volume directly, but each volume
        # key press moves it 2%. So: all the way down, then up to the target.
        self._press(_VK_VOLUME_DOWN, 50)
        self._press(_VK_VOLUME_UP, round(percent / 2))
        return "system volume"


def _image_name(name: str) -> str:
    base = ntpath.basename(name)
    return base if base.lower().endswith(".exe") else base + ".exe"


def _close_process_name(name: str, process: str | None) -> str:
    shortcut = name if name.casefold().endswith(".lnk") else (
        process if process and process.casefold().endswith(".lnk") else None
    )
    if shortcut:
        return _shortcut_process_name(shortcut)
    return ntpath.basename(process) if process else _image_name(name)


def _shortcut_process_name(path: str) -> str:
    target, arguments = _shortcut_details(path)
    try:
        parsed = [part.strip('"') for part in shlex.split(arguments, posix=False)]
    except ValueError as error:
        raise CloseAppError(
            "process-unknown", f"I couldn't determine the process for shortcut '{path}'."
        ) from error

    process_start = None
    for index, argument in enumerate(parsed):
        if argument.casefold() == "--processstart" and index + 1 < len(parsed):
            process_start = parsed[index + 1]
            break
        if argument.casefold().startswith("--processstart="):
            process_start = argument.split("=", 1)[1]
            break

    executable = process_start or target
    image = ntpath.basename(executable.strip('"'))
    if not image or ntpath.splitext(image)[1].casefold() != ".exe":
        raise CloseAppError(
            "process-unknown", f"I couldn't determine the process for shortcut '{path}'."
        )
    if not process_start and image.casefold() == "update.exe":
        raise CloseAppError(
            "process-unknown",
            f"I couldn't determine the app process for shortcut '{path}'; "
            "I won't target the generic Update.exe launcher.",
        )
    return image


def _shortcut_details(path: str) -> tuple[str, str]:
    shortcut = path if os.path.isfile(path) else shutil.which(path)
    if not shortcut:
        raise CloseAppError(
            "process-unknown", f"I couldn't find shortcut '{path}' to determine its process."
        )
    script = r"""
$ErrorActionPreference = 'Stop'
$shell = New-Object -ComObject WScript.Shell
$link = $shell.CreateShortcut($env:SHELLY_SHORTCUT)
[pscustomobject]@{ target = $link.TargetPath; arguments = $link.Arguments } |
    ConvertTo-Json -Compress
"""
    try:
        done = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
            env={**os.environ, "SHELLY_SHORTCUT": shortcut},
            capture_output=True,
            text=True,
            creationflags=_NO_WINDOW,
        )
    except OSError as error:
        raise CloseAppError(
            "process-unknown", f"I couldn't read shortcut '{path}' to determine its process."
        ) from error
    if done.returncode != 0:
        raise CloseAppError(
            "process-unknown", f"I couldn't read shortcut '{path}' to determine its process."
        )
    try:
        details = json.loads(done.stdout)
        target = details["target"]
        arguments = details["arguments"] or ""
        if not isinstance(target, str) or not isinstance(arguments, str):
            raise TypeError
    except (json.JSONDecodeError, KeyError, TypeError, ValueError) as error:
        raise CloseAppError(
            "process-unknown", f"I couldn't determine the process for shortcut '{path}'."
        ) from error
    return target, arguments


def _process_entries() -> list[tuple[int, str]]:
    import ctypes
    from ctypes import wintypes

    class ProcessEntry32(ctypes.Structure):
        _fields_ = [
            ("dwSize", wintypes.DWORD),
            ("cntUsage", wintypes.DWORD),
            ("th32ProcessID", wintypes.DWORD),
            ("th32DefaultHeapID", ctypes.c_size_t),
            ("th32ModuleID", wintypes.DWORD),
            ("cntThreads", wintypes.DWORD),
            ("th32ParentProcessID", wintypes.DWORD),
            ("pcPriClassBase", wintypes.LONG),
            ("dwFlags", wintypes.DWORD),
            ("szExeFile", wintypes.WCHAR * 260),
        ]

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
    kernel32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    kernel32.Process32FirstW.argtypes = [wintypes.HANDLE, ctypes.POINTER(ProcessEntry32)]
    kernel32.Process32FirstW.restype = wintypes.BOOL
    kernel32.Process32NextW.argtypes = [wintypes.HANDLE, ctypes.POINTER(ProcessEntry32)]
    kernel32.Process32NextW.restype = wintypes.BOOL
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel32.CloseHandle.restype = wintypes.BOOL

    snapshot = kernel32.CreateToolhelp32Snapshot(0x00000002, 0)
    if snapshot == ctypes.c_void_p(-1).value:
        raise ctypes.WinError(ctypes.get_last_error())
    entries: list[tuple[int, str]] = []
    try:
        entry = ProcessEntry32()
        entry.dwSize = ctypes.sizeof(entry)
        if not kernel32.Process32FirstW(snapshot, ctypes.byref(entry)):
            error = ctypes.get_last_error()
            if error == 18:
                return entries
            raise ctypes.WinError(error)
        while True:
            entries.append((int(entry.th32ProcessID), entry.szExeFile))
            if not kernel32.Process32NextW(snapshot, ctypes.byref(entry)):
                error = ctypes.get_last_error()
                if error != 18:
                    raise ctypes.WinError(error)
                return entries
    finally:
        kernel32.CloseHandle(snapshot)


def _process_is_running(image: str) -> bool:
    try:
        return any(
            process_name.casefold() == ntpath.basename(image).casefold()
            for _, process_name in _process_entries()
        )
    except OSError as error:
        raise CloseAppError(
            "unknown", f"I couldn't check whether {image} is running: {error}"
        ) from error


def _wait_for_process_exit(image: str) -> bool:
    deadline = time.monotonic() + _FORCE_CLOSE_TIMEOUT
    while True:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return not _process_is_running(image)
        time.sleep(min(_FORCE_CLOSE_POLL_INTERVAL, remaining))
        if not _process_is_running(image):
            return True


def _run_elevated_taskkill(image: str, *, force: bool) -> int:
    import ctypes
    from ctypes import wintypes

    class ShellExecuteInfo(ctypes.Structure):
        _fields_ = [
            ("cbSize", wintypes.DWORD),
            ("fMask", wintypes.ULONG),
            ("hwnd", wintypes.HWND),
            ("lpVerb", wintypes.LPCWSTR),
            ("lpFile", wintypes.LPCWSTR),
            ("lpParameters", wintypes.LPCWSTR),
            ("lpDirectory", wintypes.LPCWSTR),
            ("nShow", ctypes.c_int),
            ("hInstApp", wintypes.HINSTANCE),
            ("lpIDList", ctypes.c_void_p),
            ("lpClass", wintypes.LPCWSTR),
            ("hkeyClass", wintypes.HKEY),
            ("dwHotKey", wintypes.DWORD),
            ("hIcon", wintypes.HANDLE),
            ("hProcess", wintypes.HANDLE),
        ]

    args = []
    if force:
        args.extend(["/F", "/T"])
    args.extend(["/IM", image])
    taskkill = ntpath.join(
        os.environ.get("SystemRoot", r"C:\Windows"), "System32", "taskkill.exe"
    )
    info = ShellExecuteInfo()
    info.cbSize = ctypes.sizeof(info)
    info.fMask = 0x00000040
    info.lpVerb = "runas"
    info.lpFile = taskkill
    info.lpParameters = subprocess.list2cmdline(args)
    info.nShow = 0
    shell32 = ctypes.WinDLL("shell32", use_last_error=True)
    shell32.ShellExecuteExW.argtypes = [ctypes.POINTER(ShellExecuteInfo)]
    shell32.ShellExecuteExW.restype = wintypes.BOOL
    if not shell32.ShellExecuteExW(ctypes.byref(info)):
        error = ctypes.get_last_error()
        if error == 1223:
            raise CloseAppError("cancelled", "Cancelled.")
        if error == 5:
            raise CloseAppError("access-denied", "Windows denied permission to run taskkill.")
        raise CloseAppError("failed", f"Windows couldn't start taskkill (error {error}).")

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    kernel32.WaitForSingleObject.restype = wintypes.DWORD
    kernel32.GetExitCodeProcess.argtypes = [
        wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)
    ]
    kernel32.GetExitCodeProcess.restype = wintypes.BOOL
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel32.CloseHandle.restype = wintypes.BOOL
    try:
        if kernel32.WaitForSingleObject(info.hProcess, 0xFFFFFFFF) != 0:
            raise CloseAppError("failed", "Windows couldn't wait for taskkill to finish.")
        exit_code = wintypes.DWORD()
        if not kernel32.GetExitCodeProcess(info.hProcess, ctypes.byref(exit_code)):
            error = ctypes.get_last_error()
            raise CloseAppError(
                "failed", f"Windows couldn't read taskkill's exit code (error {error})."
            )
        return int(exit_code.value)
    finally:
        kernel32.CloseHandle(info.hProcess)


def _launch_error(name: str, error: OSError) -> PlatformError:
    if getattr(error, "winerror", None) == 1223:
        return PlatformError("Cancelled.")
    return PlatformError(f"I couldn't start '{name}': {error}")


def _launch_with_shell_on_elevation(
    command: list[str],
    shell_target: str,
    display_name: str,
    *,
    arguments: str | None = None,
    **popen_options,
) -> None:
    popen_options.setdefault("stdin", subprocess.DEVNULL)
    popen_options.setdefault("stdout", subprocess.DEVNULL)
    popen_options.setdefault("stderr", subprocess.DEVNULL)
    popen_options.setdefault("creationflags", _DETACHED_PROCESS)
    try:
        subprocess.Popen(command, **popen_options)
    except OSError as error:
        if getattr(error, "winerror", None) != 740:
            raise _launch_error(display_name, error) from error
        try:
            if arguments is None:
                os.startfile(shell_target)  # type: ignore[attr-defined]
            else:
                os.startfile(  # type: ignore[attr-defined]
                    shell_target, arguments=arguments
                )
        except OSError as shell_error:
            raise _launch_error(display_name, shell_error) from shell_error


def _display_icon_path(value: str) -> Path | None:
    value = os.path.expandvars(value.strip())
    quoted = re.match(r'^"([^"]+)"(?:,\s*-?\d+)?$', value)
    if quoted:
        value = quoted.group(1)
    else:
        executable = re.match(r"^(.+?\.exe)(?:,\s*-?\d+)?$", value, re.IGNORECASE)
        if executable:
            value = executable.group(1)
    path = Path(value)
    return path if path.suffix.lower() == ".exe" else None


def _add_detected_app(apps: dict[str, InstalledApp], name: str, path: Path) -> None:
    key = ntpath.normcase(ntpath.normpath(str(path)))
    apps.setdefault(key, InstalledApp(name.strip(), path))


def _find_exe(name: str) -> str | None:
    """Find a program's .exe: a full path, something on PATH, or Windows' App Paths list."""
    if os.path.isfile(name):
        return name
    found = shutil.which(name)
    if found:
        return found
    try:
        import winreg
    except ImportError:
        return None
    exe = name if name.lower().endswith(".exe") else name + ".exe"
    key_path = rf"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\{exe}"
    for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
        try:
            with winreg.OpenKey(hive, key_path) as key:
                value, _ = winreg.QueryValueEx(key, "")
        except OSError:
            continue
        value = str(value).strip('"')
        if os.path.isfile(value):
            return value
    return None


def _focus_executable(name: str) -> str | None:
    executable = _find_exe(name)
    if executable is None and name.casefold().endswith(".msc"):
        return _find_exe("mmc.exe")
    return executable


def _is_shell_target(name: str) -> bool:
    return name.casefold().endswith(".msc") or bool(
        re.match(r"^[a-z][a-z0-9+.-]*:", name, re.IGNORECASE)
    )


_FOCUS_TIMEOUT = 0.75
_FOCUS_POLL_INTERVAL = 0.05
_SW_RESTORE = 9


def _user32():
    import ctypes

    return ctypes.windll.user32


def _window_processes() -> dict[int, int]:
    import ctypes
    from ctypes import wintypes

    user32 = _user32()
    callback_type = ctypes.WINFUNCTYPE(
        wintypes.BOOL, wintypes.HWND, wintypes.LPARAM
    )
    windows: dict[int, int] = {}

    user32.IsWindowVisible.argtypes = [wintypes.HWND]
    user32.IsWindowVisible.restype = wintypes.BOOL
    user32.GetWindow.argtypes = [wintypes.HWND, wintypes.UINT]
    user32.GetWindow.restype = wintypes.HWND
    user32.GetWindowThreadProcessId.argtypes = [
        wintypes.HWND, ctypes.POINTER(wintypes.DWORD)
    ]
    user32.GetWindowThreadProcessId.restype = wintypes.DWORD
    user32.EnumWindows.argtypes = [callback_type, wintypes.LPARAM]
    user32.EnumWindows.restype = wintypes.BOOL

    @callback_type
    def collect(hwnd, _parameter):
        if user32.IsWindowVisible(hwnd) and not user32.GetWindow(hwnd, 4):
            process_id = wintypes.DWORD()
            user32.GetWindowThreadProcessId(hwnd, ctypes.byref(process_id))
            if process_id.value:
                windows[int(hwnd)] = int(process_id.value)
        return True

    user32.EnumWindows(collect, 0)
    return windows


def _process_image_path(process_id: int) -> str | None:
    import ctypes
    from ctypes import wintypes

    kernel32 = ctypes.windll.kernel32
    kernel32.OpenProcess.argtypes = [
        wintypes.DWORD, wintypes.BOOL, wintypes.DWORD
    ]
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel32.CloseHandle.restype = wintypes.BOOL
    handle = kernel32.OpenProcess(0x1000, False, process_id)
    if not handle:
        return None
    try:
        buffer = ctypes.create_unicode_buffer(32768)
        size = wintypes.DWORD(len(buffer))
        kernel32.QueryFullProcessImageNameW.argtypes = [
            wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR,
            ctypes.POINTER(wintypes.DWORD),
        ]
        kernel32.QueryFullProcessImageNameW.restype = wintypes.BOOL
        if kernel32.QueryFullProcessImageNameW(
            handle, 0, buffer, ctypes.byref(size)
        ):
            return buffer.value
        return None
    finally:
        kernel32.CloseHandle(handle)


def _safe_window_snapshot() -> dict[int, int]:
    try:
        return _window_processes()
    except Exception:
        return {}


def _path_key(path: str) -> str:
    return ntpath.normcase(ntpath.normpath(os.path.abspath(path)))


def _focus_opened(executable: str, before: dict[int, int]) -> None:
    """Focus a unique window for this executable; focusing never fails an open."""
    _focus_matching(before, target_path=_path_key(executable))


def _focus_process_name(process_name: str, before: dict[int, int]) -> None:
    _focus_matching(before, target_name=ntpath.basename(process_name).casefold())


def _focus_matching(
    before: dict[int, int],
    *,
    target_path: str | None = None,
    target_name: str | None = None,
) -> None:
    try:
        image_paths = {
            process_id: _process_image_path(process_id)
            for process_id in set(before.values())
        }
        deadline = time.monotonic() + _FOCUS_TIMEOUT
        while True:
            current = _window_processes()
            for process_id in set(current.values()).difference(image_paths):
                image_paths[process_id] = _process_image_path(process_id)
            matching = [
                hwnd for hwnd, process_id in current.items()
                if _matches_focus_target(
                    image_paths.get(process_id), target_path, target_name
                )
            ]
            new_windows = [hwnd for hwnd in matching if hwnd not in before]
            if len(new_windows) == 1:
                _activate_window(new_windows[0])
                return
            if len(new_windows) > 1:
                return
            if time.monotonic() >= deadline:
                old_windows = [hwnd for hwnd in matching if hwnd in before]
                if len(old_windows) == 1 and len(matching) == 1:
                    _activate_window(old_windows[0])
                return
            time.sleep(_FOCUS_POLL_INTERVAL)
    except Exception:
        return


def _matches_focus_target(
    image_path: str | None, target_path: str | None, target_name: str | None
) -> bool:
    if image_path is None:
        return False
    if target_path is not None:
        return _path_key(image_path) == target_path
    return bool(target_name and ntpath.basename(image_path).casefold() == target_name)


def _activate_window(hwnd: int) -> None:
    import ctypes
    from ctypes import wintypes

    user32 = _user32()
    user32.IsIconic.argtypes = [wintypes.HWND]
    user32.IsIconic.restype = wintypes.BOOL
    user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
    user32.ShowWindow.restype = wintypes.BOOL
    user32.SetForegroundWindow.argtypes = [wintypes.HWND]
    user32.SetForegroundWindow.restype = wintypes.BOOL
    if user32.IsIconic(hwnd):
        user32.ShowWindow(hwnd, _SW_RESTORE)
    user32.SetForegroundWindow(hwnd)


def _default_url_executable() -> str | None:
    try:
        import winreg

        for protocol in ("https", "http"):
            try:
                with winreg.OpenKey(
                    winreg.HKEY_CURRENT_USER,
                    rf"Software\Microsoft\Windows\Shell\Associations\UrlAssociations\{protocol}\UserChoice",
                ) as choice:
                    prog_id, _ = winreg.QueryValueEx(choice, "ProgId")
                with winreg.OpenKey(
                    winreg.HKEY_CLASSES_ROOT,
                    rf"{prog_id}\shell\open\command",
                ) as command_key:
                    command, _ = winreg.QueryValueEx(command_key, "")
            except OSError:
                continue
            quoted = re.search(r'"([^"]+\.exe)"', str(command), re.IGNORECASE)
            unquoted = re.match(r"\s*(.+?\.exe)(?:\s|$)", str(command), re.IGNORECASE)
            executable = quoted.group(1) if quoted else (
                unquoted.group(1) if unquoted else None
            )
            if executable:
                executable = os.path.expandvars(executable)
                if os.path.isfile(executable):
                    return executable
    except Exception:
        return None
    return None


def _uninstall_command(name: str, launch: str | None, process: str | None) -> list[str]:
    try:
        import winreg
    except ImportError as error:
        raise PlatformError("I couldn't read the Windows installed-app registry.") from error

    identifiers = {name.casefold()}
    for value in (launch, process):
        if value:
            identifiers.add(ntpath.splitext(ntpath.basename(value))[0].casefold())

    uninstall_key = r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall"
    roots = (
        (winreg.HKEY_CURRENT_USER, uninstall_key),
        (winreg.HKEY_CURRENT_USER, r"SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall"),
        (winreg.HKEY_LOCAL_MACHINE, uninstall_key),
        (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall"),
    )
    matches: set[str] = set()
    for hive, key_path in roots:
        try:
            root = winreg.OpenKey(hive, key_path)
        except OSError:
            continue
        with root:
            index = 0
            while True:
                try:
                    subkey_name = winreg.EnumKey(root, index)
                except OSError:
                    break
                index += 1
                try:
                    with winreg.OpenKey(root, subkey_name) as subkey:
                        display_name, _ = winreg.QueryValueEx(subkey, "DisplayName")
                        uninstall, _ = winreg.QueryValueEx(subkey, "UninstallString")
                        try:
                            icon, _ = winreg.QueryValueEx(subkey, "DisplayIcon")
                        except OSError:
                            icon = ""
                except OSError:
                    continue
                identifiers_in_entry = {str(display_name).casefold()}
                icon_path = _display_icon_path(str(icon))
                if icon_path is not None:
                    identifiers_in_entry.add(icon_path.stem.casefold())
                if identifiers.intersection(identifiers_in_entry):
                    matches.add(str(uninstall))

    if len(matches) != 1:
        if not matches:
            raise PlatformError(f"I couldn't find a Windows uninstaller for '{name}'.")
        raise PlatformError(f"I found more than one Windows uninstaller for '{name}', so I didn't choose one.")

    command = next(iter(matches))
    try:
        args = [
            part[1:-1] if part.startswith('"') and part.endswith('"') else part
            for part in shlex.split(command, posix=False)
        ]
    except ValueError as error:
        raise PlatformError(f"The Windows uninstaller command for '{name}' is unreadable.") from error
    if not args:
        raise PlatformError(f"The Windows uninstaller command for '{name}' is empty.")

    if ntpath.basename(args[0]).casefold() in {"msiexec", "msiexec.exe"}:
        for index, arg in enumerate(args[1:], start=1):
            if arg.casefold() == "/i":
                args[index] = "/x"
                break
            if arg.casefold().startswith("/i{"):
                args[index] = "/x" + arg[2:]
                break
    return args
