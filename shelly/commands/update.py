"""Check Shelly releases and offer a source-appropriate update."""

import http.client
import json
import os
import re
import subprocess
import sys
import urllib.request
from pathlib import Path

from .._version import __version__
from ..core.intent import Intent
from ..core.registry import command
from ..core.result import Ask, Result, clean_answer

_TIMEOUT_SECONDS = 4
_NPM_URL = "https://registry.npmjs.org/%40kn1ghtmere%2fshelly"
_GITHUB_TAGS_URL = "https://api.github.com/repos/Kn1ghtmere/shelly/tags"
_GIT_URL = "https://github.com/Kn1ghtmere/shelly.git"
_VERSION_PATTERN = re.compile(
    r"^v?(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)(?:-([0-9A-Za-z.-]+))?(?:\+[0-9A-Za-z.-]+)?$"
)


def _version_key(version: str) -> tuple[int, int, int] | None:
    match = _VERSION_PATTERN.fullmatch(version)
    if match is None or match.group(4) is not None:
        return None
    return int(match.group(1)), int(match.group(2)), int(match.group(3))


def _fetch_json(url: str) -> object:
    request = urllib.request.Request(
        url, headers={"User-Agent": "Shelly", "Accept": "application/json"}
    )
    with urllib.request.urlopen(request, timeout=_TIMEOUT_SECONDS) as response:
        return json.loads(response.read().decode("utf-8"))


def _available_versions() -> tuple[list[str], list[str]]:
    npm_data = _fetch_json(_NPM_URL)
    github_data = _fetch_json(_GITHUB_TAGS_URL)
    if not isinstance(npm_data, dict) or not isinstance(npm_data.get("versions"), dict):
        raise ValueError("npm returned an unexpected response.")
    if not isinstance(github_data, list):
        raise ValueError("GitHub returned an unexpected response.")

    npm_versions = [
        version for version in npm_data["versions"]
        if isinstance(version, str) and _version_key(version) is not None
    ]
    github_versions = [
        tag["name"] for tag in github_data
        if isinstance(tag, dict)
        and isinstance(tag.get("name"), str)
        and _version_key(tag["name"]) is not None
    ]
    return _newer(npm_versions), _newer(github_versions)


def _newer(versions: list[str]) -> list[str]:
    current = _version_key(__version__)
    assert current is not None
    by_version: dict[tuple[int, int, int], str] = {}
    for version in versions:
        key = _version_key(version)
        if key is not None and key > current:
            by_version.setdefault(key, version)
    return [by_version[key] for key in sorted(by_version, reverse=True)]


def _install_source() -> str:
    forced = os.environ.get("SHELLY_INSTALL_SOURCE")
    if forced in {"npm", "pipx", "pip"}:
        return forced

    if _is_git_checkout():
        return "git"

    prefix_parts = {part.lower() for part in Path(sys.prefix).parts}
    if "pipx" in prefix_parts:
        return "pipx"
    return "pip"


def _is_git_checkout() -> bool:
    package_root = Path(__file__).resolve().parents[2]
    return (package_root / ".git").exists()


def _install_command(source: str, version: str) -> list[str]:
    if source == "npm":
        return ["npm", "install", "--global", f"@kn1ghtmere/shelly@{version}"]
    spec = f"git+{_GIT_URL}@{version}"
    if source == "pipx":
        return ["pipx", "install", "--force", spec]
    return [sys.executable, "-m", "pip", "install", "--upgrade", spec]


def _display_command(command_line: list[str]) -> str:
    if sys.platform == "win32":
        return subprocess.list2cmdline(command_line)
    return " ".join(command_line)


def _do_install(source: str, version: str) -> Result:
    command_line = _install_command(source, version)
    rendered = _display_command(command_line)
    if sys.platform == "win32":
        return Result.success(
            f"Close Shelly, then run this command to install {version} safely:\n{rendered}\n"
            "Restart Shelly after it finishes."
        )
    try:
        completed = subprocess.run(
            command_line,
            capture_output=True,
            text=True,
            timeout=120,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as error:
        return Result.fail(f"Couldn't install {version}: {error}\nRun: {rendered}")
    if completed.returncode != 0:
        detail = completed.stderr.strip() or completed.stdout.strip()
        message = f"Couldn't install {version} (exit code {completed.returncode})."
        if detail:
            message += f"\n{detail}"
        return Result.fail(f"{message}\nRun: {rendered}")
    return Result.success(f"Installed Shelly {version}. Restart Shelly to use it.")


def _confirm(source: str, version: str) -> Result:
    return Result.asking(
        Ask.yes_no(
            f"Install Shelly {version} from {source}?",
            lambda: _do_install(source, version),
        )
    )


def _select_version(source: str, versions: list[str], latest_only: bool) -> Result:
    if not versions:
        return Result.success(f"No newer {source} version is available.")
    if latest_only or len(versions) == 1:
        return _confirm(source, versions[0])

    choices = "\n".join(
        f"  {index}. {version}" for index, version in enumerate(versions, start=1)
    )

    def choose(reply: str) -> Result | None:
        answer = clean_answer(reply)
        if answer in {"cancel", "no", "n", "stop"}:
            return Result.fail("Update cancelled.")
        if answer == "latest":
            return _confirm(source, versions[0])
        try:
            index = int(answer)
        except ValueError:
            return None
        if 1 <= index <= len(versions):
            return _confirm(source, versions[index - 1])
        return None

    return Result.asking(
        Ask.text(
            f"Newer {source} versions, newest first:\n{choices}\n"
            "Pick a number, type latest, or cancel.",
            choose,
            "a listed number / latest / cancel",
        )
    )


@command("version")
def show_version(intent: Intent) -> Result:
    """Show the installed Shelly version."""
    if intent.args:
        return Result.fail("Try: version")
    return Result.success(f"Shelly {__version__}")


@command("update")
def update(intent: Intent) -> Result:
    """Check for and install a newer Shelly release."""
    if len(intent.args) > 1 or (intent.args and intent.args[0].lower() != "latest"):
        return Result.fail("Try: update   or: update latest")
    source = _install_source()
    if source == "git":
        return Result.success("Shelly is running from a git checkout. Use git pull to update it.")

    try:
        npm_versions, github_versions = _available_versions()
    except (OSError, ValueError, TimeoutError, http.client.HTTPException) as error:
        return Result.fail(f"Couldn't check for Shelly updates: {error}")
    versions = npm_versions if source == "npm" else github_versions
    return _select_version(source, versions, bool(intent.args))
