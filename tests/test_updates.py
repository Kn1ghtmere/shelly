import json
import subprocess
from pathlib import Path

import pytest

from shelly import commands  # noqa: F401
from shelly._version import __version__
from shelly.commands import update as update_module
from shelly.commands.scripts import run_script_file
from shelly.core.engine import answer, run_line


class FakeResponse:
    def __init__(self, body):
        self.body = json.dumps(body).encode("utf-8")

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def read(self):
        return self.body


def fake_releases(monkeypatch, npm_versions=None, github_tags=None):
    calls = []
    payloads = {
        update_module._NPM_URL: {"versions": {
            version: {} for version in (npm_versions or [])
        }},
        update_module._GITHUB_TAGS_URL: [
            {"name": version} for version in (github_tags or [])
        ],
    }

    def urlopen(request, timeout):
        calls.append((request.full_url, timeout))
        return FakeResponse(payloads[request.full_url])

    monkeypatch.setattr(update_module.urllib.request, "urlopen", urlopen)
    return calls


def test_version_matches_project_and_npm_metadata(work):
    import json
    import tomllib

    root = Path(__file__).resolve().parents[1]
    pyproject = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))
    package = json.loads((root / "package.json").read_text(encoding="utf-8"))
    lock = json.loads((root / "package-lock.json").read_text(encoding="utf-8"))

    assert run_line("version").message == f"Shelly {__version__}"
    assert pyproject["tool"]["setuptools"]["dynamic"]["version"]["attr"] == (
        "shelly._version.__version__"
    )
    assert (
        package["version"]
        == lock["version"]
        == lock["packages"][""]["version"]
        == __version__
    )


def test_update_checks_both_sources_only_when_requested(work, monkeypatch):
    calls = fake_releases(
        monkeypatch,
        npm_versions=[__version__, "0.4.0"],
        github_tags=[f"v{__version__}", "v0.4.0"],
    )
    monkeypatch.setenv("SHELLY_INSTALL_SOURCE", "npm")

    assert run_line("version").ok
    assert calls == []

    result = run_line("update")

    assert result.ask is not None
    assert len(calls) == 2
    assert all(timeout == update_module._TIMEOUT_SECONDS for _, timeout in calls)


def test_update_compares_numeric_versions_and_ignores_prereleases(work, monkeypatch):
    fake_releases(
        monkeypatch,
        npm_versions=["0.9.0", "0.10.0", "0.11.0-beta.1", __version__],
        github_tags=[f"v{__version__}", "v0.10.0", "v0.9.0-rc.1"],
    )
    monkeypatch.setenv("SHELLY_INSTALL_SOURCE", "npm")

    result = run_line("update")

    assert "0.10.0" in result.ask.prompt
    assert "0.9.0" in result.ask.prompt
    assert result.ask.prompt.index("0.10.0") < result.ask.prompt.index("0.9.0")
    assert "0.11.0" not in result.ask.prompt


def test_multiple_versions_are_newest_first_and_selection_is_confirmed(
    work, monkeypatch
):
    fake_releases(
        monkeypatch,
        npm_versions=["0.4.0", "0.10.0"],
        github_tags=["v0.4.0"],
    )
    monkeypatch.setenv("SHELLY_INSTALL_SOURCE", "npm")

    result = run_line("update")

    assert result.ask is not None
    assert result.ask.prompt.index("0.10.0") < result.ask.prompt.index("0.4.0")
    selected = answer(result.ask, "2")
    assert selected.ask is not None
    assert "0.4.0" in selected.ask.prompt


def test_update_latest_still_requires_confirmation(work, monkeypatch):
    fake_releases(
        monkeypatch,
        npm_versions=["0.4.0", "0.10.0"],
        github_tags=[],
    )
    monkeypatch.setenv("SHELLY_INSTALL_SOURCE", "npm")

    result = run_line("update latest")

    assert result.ask is not None
    assert "0.10.0" in result.ask.prompt


def test_latest_confirmation_decline_does_not_install(work, monkeypatch):
    fake_releases(monkeypatch, npm_versions=["0.4.0", "0.10.0"], github_tags=[])
    monkeypatch.setenv("SHELLY_INSTALL_SOURCE", "npm")
    calls = []
    monkeypatch.setattr(
        update_module.subprocess, "run", lambda *args, **kwargs: calls.append(args)
    )

    result = run_line("update latest")
    declined = answer(result.ask, "no")

    assert not declined.ok
    assert calls == []


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        ("npm", "@kn1ghtmere/shelly@0.4.0"),
        ("pipx", "git+https://github.com/Kn1ghtmere/shelly.git@v0.4.0"),
        ("pip", "git+https://github.com/Kn1ghtmere/shelly.git@v0.4.0"),
    ],
)
def test_update_only_offers_versions_from_detected_source(
    work, monkeypatch, source, expected
):
    fake_releases(
        monkeypatch,
        npm_versions=["0.4.0"],
        github_tags=["v0.4.0"],
    )
    monkeypatch.setenv("SHELLY_INSTALL_SOURCE", source)

    result = run_line("update")

    assert result.ask is not None
    expected_version = "0.4.0" if source == "npm" else "v0.4.0"
    assert expected_version in result.ask.prompt
    assert ("v0.4.0" in result.ask.prompt) == (source != "npm")


def test_failed_update_check_is_not_reported_as_current(work, monkeypatch):
    def unavailable(*_args, **_kwargs):
        raise OSError("offline")

    monkeypatch.setattr(update_module.urllib.request, "urlopen", unavailable)
    monkeypatch.setenv("SHELLY_INSTALL_SOURCE", "npm")

    result = run_line("update")

    assert not result.ok
    assert "Couldn't check" in result.message
    assert "up to date" not in result.message.lower()


def test_git_checkout_is_told_to_pull_without_network(work, monkeypatch):
    called = []
    monkeypatch.setattr(update_module, "_install_source", lambda: "git")
    monkeypatch.setattr(update_module.urllib.request, "urlopen", lambda *_a, **_k: called.append(True))

    result = run_line("update")

    assert result.ok
    assert "git pull" in result.message
    assert called == []


@pytest.mark.parametrize(
    ("prefix_parts", "expected"),
    [
        (("root", "pipx", "venvs", "shelly"), "pipx"),
        (("root", "venvs", "shelly"), "pip"),
    ],
)
def test_install_source_detects_pipx_versus_other_python_env(
    work, monkeypatch, prefix_parts, expected
):
    monkeypatch.delenv("SHELLY_INSTALL_SOURCE", raising=False)
    monkeypatch.setattr(update_module, "_is_git_checkout", lambda: False)
    monkeypatch.setattr(
        update_module.sys, "prefix", str(Path(*prefix_parts).resolve())
    )

    assert update_module._install_source() == expected


def test_yes_installs_exact_version_and_says_to_restart(work, monkeypatch):
    fake_releases(monkeypatch, npm_versions=["0.4.0"], github_tags=[])
    monkeypatch.setenv("SHELLY_INSTALL_SOURCE", "npm")
    monkeypatch.setattr(update_module.sys, "platform", "linux")
    calls = []

    def fake_run(command, **kwargs):
        calls.append((command, kwargs))
        return subprocess.CompletedProcess(command, 0, "", "")

    monkeypatch.setattr(update_module.subprocess, "run", fake_run)
    result = run_line("update")
    installed = answer(result.ask, "yes")

    assert installed.ok
    assert "Restart Shelly" in installed.message
    assert calls[0][0] == ["npm", "install", "--global", "@kn1ghtmere/shelly@0.4.0"]
    assert calls[0][1]["timeout"] == 120


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        ("pipx", ["pipx", "install", "--force", "git+https://github.com/Kn1ghtmere/shelly.git@v0.4.0"]),
        ("pip", ["python", "-m", "pip", "install", "--upgrade", "git+https://github.com/Kn1ghtmere/shelly.git@v0.4.0"]),
    ],
)
def test_python_install_commands_target_exact_github_tag(
    work, source, expected
):
    if source == "pip":
        expected[0] = update_module.sys.executable

    assert update_module._install_command(source, "v0.4.0") == expected


def test_python_install_preserves_unprefixed_github_tag(work):
    command = update_module._install_command("pip", "0.4.0")

    assert command[-1].endswith("@0.4.0")


def test_multiple_versions_accept_latest_and_cancel(work, monkeypatch):
    fake_releases(
        monkeypatch,
        npm_versions=["0.4.0", "0.5.0"],
        github_tags=[],
    )
    monkeypatch.setenv("SHELLY_INSTALL_SOURCE", "npm")

    result = run_line("update")
    latest = answer(result.ask, "latest")
    assert latest.ask is not None
    assert "0.5.0" in latest.ask.prompt

    result = run_line("update")
    cancelled = answer(result.ask, "cancel")
    assert not cancelled.ok
    assert cancelled.message == "Update cancelled."


def test_no_does_not_install(work, monkeypatch):
    fake_releases(monkeypatch, npm_versions=["0.4.0"], github_tags=[])
    monkeypatch.setenv("SHELLY_INSTALL_SOURCE", "npm")
    calls = []
    monkeypatch.setattr(update_module.subprocess, "run", lambda *a, **k: calls.append(a))

    result = run_line("update")
    declined = answer(result.ask, "no")

    assert not declined.ok
    assert calls == []


def test_windows_prints_safe_command_without_running_installer(work, monkeypatch):
    fake_releases(monkeypatch, npm_versions=["0.4.0"], github_tags=[])
    monkeypatch.setenv("SHELLY_INSTALL_SOURCE", "npm")
    monkeypatch.setattr(update_module.sys, "platform", "win32")
    calls = []
    monkeypatch.setattr(update_module.subprocess, "run", lambda *a, **k: calls.append(a))

    result = run_line("update")
    deferred = answer(result.ask, "yes")

    assert deferred.ok
    assert "Close Shelly" in deferred.message
    assert "npm install --global @kn1ghtmere/shelly@0.4.0" in deferred.message
    assert calls == []


def test_update_latest_picks_newest_and_confirmation_happens_in_script(
    work, tmp_path, monkeypatch
):
    fake_releases(monkeypatch, npm_versions=["0.4.0"], github_tags=[])
    monkeypatch.setenv("SHELLY_INSTALL_SOURCE", "npm")
    script = tmp_path / "update.shy"
    script.write_text("update latest\n", encoding="utf-8")

    result = run_script_file(str(script), interactive=True)

    assert result.ask is not None
    assert "update.py" not in result.ask.prompt
    assert "0.4.0" in result.ask.prompt


def test_noninteractive_script_update_does_not_install(work, tmp_path, monkeypatch):
    fake_releases(monkeypatch, npm_versions=["0.4.0"], github_tags=[])
    monkeypatch.setenv("SHELLY_INSTALL_SOURCE", "npm")
    calls = []
    monkeypatch.setattr(
        update_module.subprocess, "run", lambda *args, **kwargs: calls.append(args)
    )
    script = tmp_path / "update.shy"
    script.write_text("update latest\n", encoding="utf-8")

    result = run_script_file(str(script), interactive=False)

    assert not result.ok
    assert "confirmation needed" in result.message
    assert calls == []


@pytest.mark.parametrize("topic", ["update", "version"])
def test_update_and_version_have_help_topics(work, topic):
    result = run_line(f"help {topic}")

    assert result.ok
    assert topic in result.message
