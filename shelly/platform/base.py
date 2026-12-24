import webbrowser
from dataclasses import dataclass
from pathlib import Path
from typing import Callable


class PlatformError(Exception):
    """Something the operating system couldn't do. The message is for humans."""


class CloseAppError(PlatformError):
    """A close failure with a stable reason for the command layer."""

    def __init__(self, reason: str, message: str):
        super().__init__(message)
        self.reason = reason


@dataclass(frozen=True)
class InstalledApp:
    name: str
    path: Path


class OverlayHotkey:
    def start(self) -> None:
        raise NotImplementedError

    def stop(self) -> None:
        raise NotImplementedError

    @property
    def error(self) -> PlatformError | None:
        return None


class Platform:
    """What Shelly needs from an operating system. One subclass per OS.

    Commands never check which OS they're on. They call these methods and
    the right subclass does the OS-specific part.
    """

    key = "linux"  # used to pick the right app name from apps.toml
    supports_uninstall = False

    def open_url(self, url: str) -> None:
        if not webbrowser.open(url):
            raise PlatformError("I couldn't open a web browser.")

    def open_url_in(self, app: str, url: str) -> None:
        """Open a web address in one specific browser."""
        raise NotImplementedError

    def open_app(self, name: str) -> None:
        raise NotImplementedError

    def detect_apps(self) -> list[InstalledApp]:
        raise PlatformError("App detection isn't supported on this platform yet.")

    def close_app(self, name: str, process: str | None = None) -> None:
        """Politely ask a program to close (it may still ask about unsaved work)."""
        raise NotImplementedError

    def close_app_with_options(
        self, name: str, process: str | None = None, *, force: bool = False,
        elevated: bool = False,
    ) -> None:
        if force or elevated:
            raise PlatformError("This platform can't close apps with elevated permissions.")
        self.close_app(name, process)

    def uninstall_app(
        self, name: str, launch: str | None = None, process: str | None = None
    ) -> None:
        raise PlatformError("App uninstall isn't supported on this platform yet.")

    def open_path(self, path: Path) -> None:
        raise NotImplementedError

    def reveal(self, path: Path) -> None:
        """Show a file in the file explorer (highlighted where the OS can)."""
        self.open_path(path.parent)

    def trash(self, path: Path) -> None:
        """Move a file or folder to the trash / Recycle Bin."""
        raise NotImplementedError

    def media(self, action: str) -> None:
        """action: play, pause, stop, next or previous."""
        raise NotImplementedError

    def set_volume(self, percent: int, music_only: bool) -> str:
        """Set the volume. Returns what was changed, like 'system volume'."""
        raise NotImplementedError

    def create_overlay_hotkey(self, on_hotkey: Callable[[], None]) -> OverlayHotkey:
        raise PlatformError("The Shelly overlay isn't supported on this platform yet.")

    def overlay_work_area(self, x: int, y: int) -> tuple[int, int, int, int]:
        raise PlatformError("The Shelly overlay isn't supported on this platform yet.")

    def overlay_monitor_bounds(self, x: int, y: int) -> tuple[int, int, int, int]:
        raise PlatformError("The Shelly overlay isn't supported on this platform yet.")
