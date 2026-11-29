"""Start the bridge when the user logs in: launchd (macOS), systemd --user (Linux), Task Scheduler (Windows)."""

from __future__ import annotations

import os
import platform
import plistlib
import subprocess
import sys
import time
from pathlib import Path

from .config import HOME_ENV, ConfigError

LABEL = "dev.handsfri"
UNLOAD_POLLS = 20
POLL_SECONDS = 0.5
BOOTSTRAP_ATTEMPTS = 3
LOG_FILE = "bridge.log"
WINDOWS_TASK = "Handsfri"


def run_command(folder: Path) -> list[str]:
    """The interpreter of this install, so the service runs exactly what setup ran."""
    return [sys.executable, "-m", "handsfri", "run", "--log-file", str(folder / LOG_FILE)]


def service_environment(folder: Path) -> dict[str, str]:
    # Services start with a bare PATH; keep the user's, so Tailscale and git are found.
    env = {"PATH": os.environ.get("PATH", ""), HOME_ENV: str(folder)}
    return env


def launchd_plist(folder: Path) -> bytes:
    return plistlib.dumps(
        {
            "Label": LABEL,
            "ProgramArguments": run_command(folder),
            "EnvironmentVariables": service_environment(folder),
            "RunAtLoad": True,
            "KeepAlive": {"SuccessfulExit": False},
            "ThrottleInterval": 10,
        }
    )


def systemd_unit(folder: Path) -> str:
    command = " ".join(_systemd_quote(part) for part in run_command(folder))
    env = "\n".join(f"Environment={_systemd_quote(f'{k}={v}')}" for k, v in service_environment(folder).items())
    return f"""[Unit]
Description=Handsfri
After=network-online.target

[Service]
ExecStart={command}
{env}
Restart=on-failure
RestartSec=10

[Install]
WantedBy=default.target
"""


def install(folder: Path, run=subprocess.run, sleep=time.sleep) -> str:
    """Install and start the service; returns where its log goes."""
    log_file = folder / LOG_FILE
    folder.mkdir(parents=True, exist_ok=True)
    os.close(os.open(log_file, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600))
    match platform.system():
        case "Darwin":
            path = Path.home() / "Library" / "LaunchAgents" / f"{LABEL}.plist"
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(launchd_plist(folder))
            _launchd_reload(path, run, sleep)
        case "Linux":
            path = Path.home() / ".config" / "systemd" / "user" / "handsfri.service"
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(systemd_unit(folder), encoding="utf-8")
            _check(run(["systemctl", "--user", "daemon-reload"], capture_output=True, text=True), "systemctl")
            command = ["systemctl", "--user", "enable", "--now", "handsfri.service"]
            _check(run(command, capture_output=True, text=True), "systemctl")
        case "Windows":
            command_line = subprocess.list2cmdline(run_command(folder))
            create = ["schtasks", "/Create", "/F", "/SC", "ONLOGON", "/TN", WINDOWS_TASK, "/TR", command_line]
            _check(run(create, capture_output=True, text=True), "schtasks")
            _check(run(["schtasks", "/Run", "/TN", WINDOWS_TASK], capture_output=True, text=True), "schtasks")
        case other:
            raise ConfigError(f"Starting at login is not supported on {other}. Run `handsfri run` instead.")
    return str(log_file)


def is_installed() -> bool:
    match platform.system():
        case "Darwin":
            return (Path.home() / "Library" / "LaunchAgents" / f"{LABEL}.plist").exists()
        case "Linux":
            return (Path.home() / ".config" / "systemd" / "user" / "handsfri.service").exists()
        case _:
            done = subprocess.run(["schtasks", "/Query", "/TN", WINDOWS_TASK], capture_output=True, check=False)
            return done.returncode == 0


def uninstall(run=subprocess.run) -> None:
    match platform.system():
        case "Darwin":
            run(["launchctl", "bootout", f"gui/{os.getuid()}/{LABEL}"], capture_output=True)
            (Path.home() / "Library" / "LaunchAgents" / f"{LABEL}.plist").unlink(missing_ok=True)
        case "Linux":
            command = ["systemctl", "--user", "disable", "--now", "handsfri.service"]
            run(command, capture_output=True)
            (Path.home() / ".config" / "systemd" / "user" / "handsfri.service").unlink(missing_ok=True)
        case "Windows":
            run(["schtasks", "/End", "/TN", WINDOWS_TASK], capture_output=True)
            run(["schtasks", "/Delete", "/F", "/TN", WINDOWS_TASK], capture_output=True)


def _launchd_reload(path: Path, run, sleep) -> None:
    """bootout returns before the old job is gone; bootstrap meanwhile fails with error 5. Wait, then retry."""
    domain = f"gui/{os.getuid()}"
    target = f"{domain}/{LABEL}"
    run(["launchctl", "bootout", target], capture_output=True)
    for _ in range(UNLOAD_POLLS):
        if run(["launchctl", "print", target], capture_output=True).returncode != 0:
            break
        sleep(POLL_SECONDS)
    for attempt in range(BOOTSTRAP_ATTEMPTS):
        done = run(["launchctl", "bootstrap", domain, str(path)], capture_output=True, text=True)
        if done.returncode == 0:
            return
        if attempt < BOOTSTRAP_ATTEMPTS - 1:
            sleep(POLL_SECONDS * 2)
    _check(done, "launchctl")


def _check(done: subprocess.CompletedProcess, name: str) -> None:
    if done.returncode != 0:
        raise ConfigError(f"{name} failed: {(done.stderr or done.stdout or '').strip()[:300]}")


def _systemd_quote(value: str) -> str:
    return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'
