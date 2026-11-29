"""`handsfri` with no command: a numbered settings menu that writes config.json and restarts as needed."""

from __future__ import annotations

import urllib.error
import urllib.request
from collections.abc import Callable
from pathlib import Path

from . import service, updates
from .auth import AuthStore
from .config import (
    AUTH_FILE,
    CONFIG_FILE,
    AccessMode,
    Config,
    config_from_dict,
    config_to_dict,
    load_config,
    save_config,
)
from .onboarding import APP_LABELS, APPS, MODE_LABELS, Prompter, finish

ACTIONS = [
    "status",
    "mode",
    "connect",
    "startup",
    "auto_update",
    "update",
    "logs",
    "logout",
    "quit",
]
LABELS = {
    "status": "Status",
    "mode": "Access mode",
    "connect": "Connect a voice app (Claude or ChatGPT)",
    "startup": "Start at login: on or off",
    "auto_update": "Automatic updates: on or off",
    "update": "Update now",
    "logs": "Show the log",
    "logout": "Sign out every connected app",
    "quit": "Quit",
}


def is_running(port: int) -> bool:
    try:
        urllib.request.urlopen(f"http://127.0.0.1:{port}/", timeout=2)
    except urllib.error.HTTPError:
        return True  # it answered
    except OSError:
        return False
    return True


def status_lines(config: Config, running: bool, at_login: bool) -> list[str]:
    updates_text = f"on ({config.update_delay_hours:.0f} h after a release)" if config.auto_update else "off"
    return [
        f"Handsfri {updates.current_version()}: {'running' if running else 'not running'}",
        f"Connector URL: {config.public_url}",
        f"Access mode: {MODE_LABELS[config.access_mode]}",
        f"Start at login: {'on' if at_login else 'off'}",
        f"Automatic updates: {updates_text}",
    ]


def run_menu(
    folder: Path,
    *,
    update_now: Callable[[Path], None],
    print_logs: Callable[[Path], None],
    ask: Prompter | None = None,
    running: Callable[[int], bool] = is_running,
) -> None:
    ask = ask or Prompter(False)
    path = folder / CONFIG_FILE
    while True:
        config = load_config(path)
        print()
        print("\n".join(status_lines(config, running(config.port), service.is_installed())))
        print()
        action = ask.pick("What do you want to do?", ACTIONS, LABELS)
        match action:
            case "status":
                continue
            case "mode":
                mode = ask.pick("Access mode for new tasks:", list(AccessMode), MODE_LABELS)
                save_config(_with(config, access_mode=str(mode)), path)
                print(f"{MODE_LABELS[mode]}. New tasks use it; running tasks keep their mode.")
            case "connect":
                finish(config.public_url, ask.pick("Which app?", APPS, APP_LABELS))
            case "startup":
                if service.is_installed():
                    service.uninstall()
                    print("Handsfri stopped and no longer starts at login. Run it with: handsfri run")
                else:
                    print(f"Running in the background. Log: {service.install(folder)}")
            case "auto_update":
                save_config(_with(config, auto_update=not config.auto_update), path)
                print(f"Automatic updates are {'off' if config.auto_update else 'on'}.")
                _restart_if_installed(folder)
            case "update":
                update_now(folder)
            case "logs":
                print_logs(folder)
            case "logout":
                if ask.confirm("Sign out Claude, ChatGPT and every other connected app?"):
                    AuthStore(folder / AUTH_FILE).sign_out_everyone()
                    print("Signed out every connected app. Each must connect again.")
            case "quit":
                return


def _with(config: Config, **changes) -> Config:
    return config_from_dict({**config_to_dict(config), **changes})


def _restart_if_installed(folder: Path) -> None:
    if service.is_installed():
        service.install(folder)
        print("Restarted the background bridge.")
