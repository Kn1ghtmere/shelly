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

from .base import InstalledApp, Platform, PlatformError

_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
_DETACHED_PROCESS = getattr(subprocess, "DETACHED_PROCESS", 0x00000008)

# Windows virtual-key codes for the media and volume keys.
_VK_MEDIA = {"play": 0xB3, "pause": 0xB3, "stop": 0xB2, "next": 0xB0, "previous": 0xB1}
_VK_VOLUME_DOWN = 0xAE
_VK_VOLUME_UP = 0xAF


class WindowsPlatform(Platform):
    key = "windows"
    supports_uninstall = True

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
        found = shutil.which(name)
        if found:
            before = _safe_window_snapshot()
            subprocess.Popen(
                [found],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=_DETACHED_PROCESS,
            )
            _focus_opened(found, before)
            return
        try:
            executable = _find_exe(name)
        except Exception:
            executable = None
        before = _safe_window_snapshot() if executable else {}
        try:
            os.startfile(name)  # type: ignore[attr-defined]
            if executable:
                _focus_opened(executable, before)
            return
        except OSError:
            raise PlatformError(f"I couldn't start '{name}'. Is it installed?")

    def open_url_in(self, app: str, url: str) -> None:
        exe = _find_exe(app)
        if exe is None:
            raise PlatformError(f"I couldn't find '{app}'. Is it installed?")
        before = _safe_window_snapshot()
        subprocess.Popen([exe, url])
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
        image = process or _image_name(name)
        done = subprocess.run(
            ["taskkill", "/IM", image], capture_output=True, text=True, creationflags=_NO_WINDOW
        )
        if done.returncode != 0:
            raise PlatformError(f"I don't see {image} running.")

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
        subprocess.Popen(f'explorer /select,"{path}"')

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
    try:
        target = _path_key(executable)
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
                if image_paths.get(process_id)
                and _path_key(image_paths[process_id]) == target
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
