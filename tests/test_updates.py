import subprocess
from datetime import UTC, datetime, timedelta

import pytest
from conftest import FakeBackend, make_manager

from handsfri import updates
from handsfri.config import config_from_dict
from handsfri.server import build_server
from handsfri.updates import AutoUpdater, Release, UpdateError

NOW = datetime(2026, 12, 1, 12, tzinfo=UTC)


def release_json(tag="v0.2.0", age=timedelta(hours=30)):
    return {"tag_name": tag, "published_at": (NOW - age).isoformat().replace("+00:00", "Z")}


class FakeRun:
    """Answers uv and `handsfri --version` like a successful install of `version`."""

    def __init__(self, version="0.2.0", install_code=0):
        self.version, self.install_code = version, install_code
        self.commands = []

    def __call__(self, command, **kwargs):
        self.commands.append(command[1:])
        if command[1:3] == ["tool", "install"]:
            return subprocess.CompletedProcess(command, self.install_code, "", "boom")
        if command[1:] == ["tool", "dir", "--bin"]:
            return subprocess.CompletedProcess(command, 0, "/bin-dir\n", "")
        if command[1:] == ["--version"]:
            return subprocess.CompletedProcess(command, 0, f"handsfri {self.version}\n", "")
        raise AssertionError(command)


def updater(monkeypatch, data, *, busy=False, run=None, system="Darwin"):
    monkeypatch.setattr(updates.platform, "system", lambda: system)
    events = []
    auto = AutoUpdater(
        lambda: busy,
        lambda: events.append("restart"),
        lambda text: events.append(text),
        "uv",
        fetch=lambda url: data,
        run=run or FakeRun(),
        now=lambda: NOW,
        installed=lambda: "0.1.0",
    )
    return auto, events


def test_versions_compare_as_numbers():
    assert updates.parse_version("v0.10.0") > updates.parse_version("0.9.9")
    with pytest.raises(UpdateError):
        updates.parse_version("v1.0.0-beta")


def test_latest_release_is_none_before_the_first_release():
    assert updates.latest_release(lambda url: None) is None
    assert updates.latest_release(lambda url: release_json()).version == "0.2.0"


def test_a_settled_release_is_installed_and_the_bridge_restarts(monkeypatch):
    run = FakeRun()
    auto, events = updater(monkeypatch, release_json(), run=run)
    auto.check_once()
    assert ["tool", "install", "--force", f"git+https://github.com/{updates.REPO}@v0.2.0"] in run.commands
    assert events == ["Updated to 0.2.0", "restart"]


def test_a_release_younger_than_24_hours_waits(monkeypatch):
    auto, events = updater(monkeypatch, release_json(age=timedelta(hours=23)))
    assert auto.check_once() == updates.CHECK_EVERY_SECONDS
    assert events == []


def test_a_running_task_postpones_the_update(monkeypatch):
    auto, events = updater(monkeypatch, release_json(), busy=True)
    assert auto.check_once() == updates.BUSY_RETRY_SECONDS
    assert events == []


def test_nothing_happens_when_up_to_date_or_unreleased(monkeypatch):
    for data in (release_json(tag="v0.1.0"), None):
        auto, events = updater(monkeypatch, data)
        auto.check_once()
        assert events == []


def test_a_failed_install_does_not_restart(monkeypatch):
    auto, events = updater(monkeypatch, release_json(), run=FakeRun(install_code=1))
    assert auto.check_once() == updates.CHECK_EVERY_SECONDS
    assert events == []


def test_an_install_that_reports_the_wrong_version_does_not_restart(monkeypatch):
    auto, events = updater(monkeypatch, release_json(), run=FakeRun(version="0.1.0"))
    auto.check_once()
    assert events == []


def test_windows_is_told_once_instead_of_installing(monkeypatch):
    run = FakeRun()
    auto, events = updater(monkeypatch, release_json(), run=run, system="Windows")
    auto.check_once()
    auto.check_once()
    assert events == ["Handsfri 0.2.0 is available: run handsfri update"]
    assert run.commands == []


def test_release_settles_after_24_hours():
    release = Release("v1.0.0", "1.0.0", NOW - timedelta(hours=24))
    assert updates.settled(release, NOW, timedelta(hours=24))


def test_update_notice_is_given_once_per_version_change(tmp_path):
    state = tmp_path / "version.json"
    assert updates.update_notice(state, "0.2.0") is None  # first start: nothing to announce
    assert updates.update_notice(state, "0.2.0") is None
    notice = updates.update_notice(state, "0.3.0")
    assert notice.startswith("Handsfri was updated from 0.2.0 to 0.3.0.")
    assert updates.update_notice(state, "0.3.0") is None


@pytest.mark.anyio
async def test_first_tool_result_after_an_update_carries_the_notice(tmp_path):
    backend = FakeBackend()
    config = config_from_dict({"public_url": "https://box.example/mcp", "home_dir": str(tmp_path)})
    server = build_server(config, make_manager(backend), backend, notice="Handsfri was updated.")
    first = await server.call_tool("check_tasks", {})
    second = await server.call_tool("check_tasks", {})
    assert "Handsfri was updated." in str(first)
    assert "Handsfri was updated." not in str(second)
