"""A public HTTPS address for the bridge: Tailscale Funnel (stable, free) or ngrok (one free static domain)."""

from __future__ import annotations

import json
import logging
import shutil
import subprocess
from typing import Any

from .config import ConfigError

log = logging.getLogger(__name__)

COMMAND_TIMEOUT_SECONDS = 20


def tailscale_host(run=subprocess.run) -> str:
    """This machine's Funnel host name, such as laptop.tail1234.ts.net."""
    output = _run(run, ["tailscale", "status", "--json"], "Tailscale")
    try:
        status: dict[str, Any] = json.loads(output)
        name = status["Self"]["DNSName"].rstrip(".")
    except (ValueError, KeyError, TypeError, AttributeError):
        raise ConfigError("Could not read this machine's name from `tailscale status --json`.") from None
    if not name.endswith(".ts.net"):
        raise ConfigError("Tailscale has no *.ts.net name for this machine. Turn on MagicDNS and HTTPS certificates.")
    return name


def start_tailscale_funnel(port: int, run=subprocess.run) -> None:
    """Publish 127.0.0.1:<port> on https://<host>:443. Funnel keeps this until turned off."""
    _run(run, ["tailscale", "funnel", "--bg", "--https=443", f"http://127.0.0.1:{port}"], "Tailscale Funnel")
    log.info("Tailscale Funnel publishes 127.0.0.1:%d on port 443 (stop it: tailscale funnel --https=443 off)", port)


def start_ngrok(domain: str, port: int) -> subprocess.Popen[bytes]:
    if shutil.which("ngrok") is None:
        raise ConfigError("ngrok is not installed. See https://ngrok.com/download")
    log.info("Starting ngrok for https://%s", domain)
    return subprocess.Popen(
        ["ngrok", "http", f"--url={domain}", f"127.0.0.1:{port}", "--log=stdout"],
        stdout=subprocess.DEVNULL,
    )


def _run(run, command: list[str], name: str) -> str:
    if shutil.which(command[0]) is None:
        raise ConfigError(f"{name} is not installed. See https://tailscale.com/download")
    try:
        done = run(command, capture_output=True, text=True, timeout=COMMAND_TIMEOUT_SECONDS)
    except subprocess.TimeoutExpired:
        raise ConfigError(f"`{' '.join(command)}` did not finish in {COMMAND_TIMEOUT_SECONDS} seconds.") from None
    if done.returncode != 0:
        detail = (done.stderr or done.stdout).strip()[:500]
        raise ConfigError(f"`{' '.join(command)}` failed: {detail}")
    return done.stdout
