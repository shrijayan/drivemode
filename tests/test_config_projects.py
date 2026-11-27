import json

import pytest
from conftest import owner_only

from voice_agent_bridge.config import (
    AccessMode,
    ConfigError,
    config_from_dict,
    config_to_dict,
    load_config,
    save_config,
    set_access_mode,
)
from voice_agent_bridge.projects import resolve_place
from voice_agent_bridge.tasks import TaskError

URL = "https://laptop.tail1234.ts.net/mcp"


def test_defaults_and_round_trip(tmp_path):
    config = config_from_dict({"public_url": URL, "project_roots": [str(tmp_path)]})
    assert config.access_mode is AccessMode.ASK
    assert config.use_claude_settings is True
    assert config.allowed_redirect_hosts == ("claude.ai", "localhost", "127.0.0.1")
    assert config.issuer_url == "https://laptop.tail1234.ts.net"
    assert config.mcp_path == "/mcp"
    path = tmp_path / "config.json"
    save_config(config, path)
    assert load_config(path) == config
    assert owner_only(path)


def test_mode_can_be_changed_in_place(tmp_path):
    path = tmp_path / "config.json"
    save_config(config_from_dict({"public_url": URL}), path)
    set_access_mode(path, AccessMode.FULL)
    assert load_config(path).access_mode is AccessMode.FULL


def test_local_http_is_allowed_for_testing():
    assert config_from_dict({"public_url": "http://127.0.0.1:8765/mcp"}).issuer_url == "http://127.0.0.1:8765"


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"public_url": "http://laptop.ts.net/mcp"}, "https"),
        ({"public_url": "https://laptop.ts.net"}, "path"),
        ({"public_url": "https://laptop.ts.net/mcp/"}, "trailing slash"),
        ({"public_url": "https://laptop.ts.net:8443/mcp"}, "port 443"),
        ({"access_mode": "yolo"}, "access_mode"),
        ({"agent": "codex"}, "agent"),
        ({"port": "80"}, "whole number"),
        ({"reply_within_seconds": 40}, "from 1 to 25"),
        ({"home_dir": "/does/not/exist"}, "not a folder"),
        ({"model": "a b"}, "model"),
        ({"use_claude_settings": "yes"}, "true or false"),
        ({"allowed_redirect_hosts": ["evil.com/x"]}, "host names"),
        ({"surprise": 1}, "Unknown settings"),
    ],
)
def test_bad_settings_are_refused(changes, message):
    with pytest.raises(ConfigError, match=message):
        config_from_dict({"public_url": URL, **changes})


def test_missing_or_broken_file(tmp_path):
    with pytest.raises(ConfigError, match="voice-agent-bridge setup"):
        load_config(tmp_path / "nope.json")
    (tmp_path / "bad.json").write_text("[1]")
    with pytest.raises(ConfigError, match="JSON object"):
        load_config(tmp_path / "bad.json")


def test_round_trip_keeps_every_field():
    config = config_from_dict({"public_url": URL, "model": "sonnet", "access_mode": "full"})
    assert config_from_dict(json.loads(json.dumps(config_to_dict(config)))) == config


@pytest.fixture
def projects(tmp_path):
    for name in ["finance-platform", "health", "work/speaking-claw", "work/health-tracker", ".hidden/health"]:
        (tmp_path / name).mkdir(parents=True)
    return tmp_path


def test_spoken_names_find_folders(projects):
    assert resolve_place("finance platform", projects, [projects]) == (
        "finance-platform",
        projects / "finance-platform",
    )
    assert resolve_place("Speaking Claw", projects, [projects])[1] == projects / "work" / "speaking-claw"
    assert resolve_place("health", projects, [projects])[1] == projects / "health"


def test_no_project_means_home(projects):
    assert resolve_place(None, projects, [projects]) == ("home", projects)


def test_paths_are_accepted(projects):
    assert resolve_place(str(projects / "health"), projects, [])[1] == projects / "health"
    with pytest.raises(TaskError, match="no folder"):
        resolve_place(str(projects / "missing"), projects, [])


def test_ambiguous_and_unknown_names(projects):
    assert resolve_place("health t", projects, [projects / "work", projects])[1] == projects / "work" / "health-tracker"
    with pytest.raises(TaskError, match="Several folders"):
        resolve_place("heal", projects, [projects])
    with pytest.raises(TaskError, match="could not find"):
        resolve_place("banana", projects, [projects])
