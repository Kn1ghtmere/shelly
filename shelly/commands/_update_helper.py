"""Standalone Windows helper for updating Shelly after its console closes."""

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Callable

_VERSION_PATTERN = re.compile(
    r"^v?(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)"
    r"(?:\+[0-9A-Za-z.-]+)?$"
)
_NPM_VERSION_PATTERN = re.compile(
    r"^(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)"
    r"(?:\+[0-9A-Za-z.-]+)?$"
)
_SHELLY_PROCESS = re.compile(
    r"(?:^|\s)-m\s+shelly(?:\s|$)|(?:^|[\\/\s\"])shelly(?:\.exe|\.js)(?:[\"\s]|$)",
    re.IGNORECASE,
)


def build_install_command(
    source: str, version: str, python_executable: str, *, windows: bool = False
) -> list[str]:
    if _VERSION_PATTERN.fullmatch(version) is None:
        raise ValueError("The update version isn't a valid release number.")
    if source == "npm":
        if _NPM_VERSION_PATTERN.fullmatch(version) is None:
            raise ValueError("npm releases must use a plain version number.")
        npm = "npm.cmd" if windows else "npm"
        return [npm, "install", "--global", f"@kn1ghtmere/shelly@{version}"]
    spec = f"git+https://github.com/Kn1ghtmere/shelly.git@{version}"
    if source == "pipx":
        return ["pipx", "install", "--force", spec]
    if source == "pip":
        return [python_executable, "-m", "pip", "install", "--upgrade", spec]
    raise ValueError("Unknown Shelly installation source.")


def _process_exists(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False
    return True


def wait_for_processes(
    pids: list[int],
    process_exists: Callable[[int], bool],
    sleep: Callable[[float], None],
    *,
    timeout: float = 30,
) -> None:
    remaining = set(pids)
    deadline = time.monotonic() + timeout
    while remaining:
        remaining = {pid for pid in remaining if process_exists(pid)}
        if remaining:
            if time.monotonic() >= deadline:
                raise TimeoutError("Shelly did not close in time.")
            sleep(0.2)


def find_shelly_process_ids(
    run: Callable[..., subprocess.CompletedProcess[str]] | None = None,
) -> list[int]:
    run = subprocess.run if run is None else run
    powershell = (
        "$ErrorActionPreference = 'Stop'; "
        "Get-CimInstance Win32_Process | "
        "Select-Object ProcessId, CommandLine | ConvertTo-Json -Compress"
    )
    completed = run(
        [
            "powershell.exe",
            "-NoProfile",
            "-NonInteractive",
            "-Command",
            powershell,
        ],
        capture_output=True,
        text=True,
        timeout=10,
        check=False,
    )
    if completed.returncode != 0:
        raise OSError("Windows couldn't check for other Shelly processes.")
    if not completed.stdout.strip():
        return []
    rows = json.loads(completed.stdout)
    if isinstance(rows, dict):
        rows = [rows]
    if not isinstance(rows, list):
        raise ValueError("Windows returned an unreadable process list.")
    return [
        int(row["ProcessId"])
        for row in rows
        if isinstance(row, dict)
        and isinstance(row.get("ProcessId"), int)
        and isinstance(row.get("CommandLine"), str)
        and _SHELLY_PROCESS.search(row["CommandLine"])
    ]


def _install_command_for_windows(command: list[str]) -> list[str]:
    if command[0].lower().endswith((".cmd", ".bat")):
        return ["cmd.exe", "/d", "/s", "/c", subprocess.list2cmdline(command)]
    return command


def run_update(
    config: dict[str, object],
    *,
    process_exists: Callable[[int], bool] | None = None,
    find_processes: Callable[[], list[int]] | None = None,
    run_command: Callable[..., subprocess.CompletedProcess[str]] | None = None,
    write: Callable[[str], None] = print,
    sleep: Callable[[float], None] | None = None,
) -> int:
    process_exists = _process_exists if process_exists is None else process_exists
    find_processes = find_shelly_process_ids if find_processes is None else find_processes
    run_command = subprocess.run if run_command is None else run_command
    sleep = time.sleep if sleep is None else sleep

    source = config.get("source")
    version = config.get("version")
    python_executable = config.get("python_executable")
    wait_pids = config.get("wait_pids")
    if (
        not isinstance(source, str)
        or not isinstance(version, str)
        or not isinstance(python_executable, str)
        or not isinstance(wait_pids, list)
        or any(not isinstance(pid, int) for pid in wait_pids)
    ):
        write("Couldn't read the update settings.")
        return 1

    try:
        command = build_install_command(
            source, version, python_executable, windows=True
        )
    except ValueError as error:
        write(f"Couldn't prepare the update: {error}")
        return 1
    manual = subprocess.list2cmdline(command)

    try:
        wait_for_processes(wait_pids, process_exists, sleep)
    except TimeoutError as error:
        write(f"{error}\nRun this command manually:\n{manual}")
        return 1

    try:
        other_pids = set(find_processes()) - set(wait_pids) - {os.getpid()}
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        write(
            f"Couldn't check whether another Shelly is running: {error}\n"
            f"Run this command manually:\n{manual}"
        )
        return 1
    if other_pids:
        write(
            "Another Shelly is still running. Close it before updating.\n"
            f"Run this command manually:\n{manual}"
        )
        return 1

    write(f"Installing Shelly {version}...")
    try:
        completed = run_command(
            _install_command_for_windows(command),
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as error:
        write(f"Couldn't install Shelly {version}: {error}\nRun this command manually:\n{manual}")
        return 1
    if completed.returncode != 0:
        write(
            f"Couldn't install Shelly {version} (exit code {completed.returncode}). "
            "Another Shelly may still be running and blocking the install.\n"
            f"Run this command manually:\n{manual}"
        )
        return 1

    write(f"Updated to {version}, open shelly again.")
    return 0


def _wait_for_key() -> None:
    try:
        import msvcrt
    except ImportError:
        input("Press Enter to close this window.")
    else:
        print("Press any key to close this window.")
        msvcrt.getch()


def main() -> int:
    config_path = Path(sys.argv[1])
    try:
        config = json.loads(config_path.read_text(encoding="utf-8"))
        if not isinstance(config, dict):
            raise ValueError("The update settings aren't a JSON object.")
        return run_update(config)
    except (OSError, ValueError, json.JSONDecodeError) as error:
        print(f"Couldn't run the Shelly update helper: {error}")
        return 1
    finally:
        _wait_for_key()
        helper_dir = config_path.parent.resolve()
        temp_root = Path(tempfile.gettempdir()).resolve()
        if helper_dir.parent == temp_root and helper_dir.name.startswith("shelly-update-"):
            os.chdir(temp_root)
            shutil.rmtree(helper_dir, ignore_errors=True)


if __name__ == "__main__":
    raise SystemExit(main())
