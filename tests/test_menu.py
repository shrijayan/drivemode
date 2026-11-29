import json

from handsfri import menu
from handsfri.config import AccessMode, load_config
from handsfri.onboarding import Prompter


def settings(tmp_path):
    folder = tmp_path / "settings"
    folder.mkdir()
    config = {"public_url": "https://box.example/mcp", "home_dir": str(tmp_path), "access_mode": "full"}
    (folder / "config.json").write_text(json.dumps(config))
    return folder


def drive(folder, monkeypatch, *choices, installed=False):
    monkeypatch.setattr(menu.service, "is_installed", lambda: installed)
    restarts = []
    monkeypatch.setattr(menu.service, "install", lambda f: restarts.append(f) or "log")
    queue = [str(c) for c in choices]
    ask = Prompter(False, read=lambda prompt: queue.pop(0))
    calls = []
    menu.run_menu(
        folder,
        update_now=lambda f: calls.append("update"),
        print_logs=lambda f: calls.append("logs"),
        ask=ask,
        running=lambda port: True,
    )
    return calls, restarts


def number(action):
    return menu.ACTIONS.index(action) + 1


def test_access_mode_is_changed_from_the_menu(tmp_path, monkeypatch):
    folder = settings(tmp_path)
    drive(folder, monkeypatch, number("mode"), list(AccessMode).index(AccessMode.ASK) + 1, number("quit"))
    assert load_config(folder / "config.json").access_mode is AccessMode.ASK


def test_turning_off_automatic_updates_restarts_the_service(tmp_path, monkeypatch):
    folder = settings(tmp_path)
    _, restarts = drive(folder, monkeypatch, number("auto_update"), number("quit"), installed=True)
    assert load_config(folder / "config.json").auto_update is False
    assert restarts == [folder]


def test_update_and_logs_are_reachable(tmp_path, monkeypatch):
    folder = settings(tmp_path)
    calls, _ = drive(folder, monkeypatch, number("update"), number("logs"), number("quit"))
    assert calls == ["update", "logs"]


def test_status_shows_url_mode_and_updates(tmp_path):
    from handsfri.config import config_from_dict

    config = config_from_dict({"public_url": "https://box.example/mcp", "auto_update": False})
    text = "\n".join(menu.status_lines(config, running=False, at_login=True))
    assert "not running" in text and "https://box.example/mcp" in text and "Automatic updates: off" in text
