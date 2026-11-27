"""A public HTTPS address for the bridge: Tailscale Funnel (stable, free) or ngrok (one free static domain)."""

from __future__ import annotations

import json
import logging
import platform
import re
import shutil
import subprocess
import webbrowser
from collections.abc import Callable
from pathlib import Path
from typing import Any

from .config import ConfigError

log = logging.getLogger(__name__)

COMMAND_TIMEOUT_SECONDS = 20
INTERACTIVE_TIMEOUT_SECONDS = 600
TAILSCALE_LINK_RE = re.compile(r"https://login\.tailscale\.com/\S+")
# The desktop apps ship their CLI inside the app instead of on PATH.
APP_CLIS = {
    "Darwin": ["/Applications/Tailscale.app/Contents/MacOS/Tailscale"],
    "Windows": [r"C:\Program Files\Tailscale\tailscale.exe"],
}
DOWNLOAD_PAGE = "https://tailscale.com/download"


def tailscale_cli() -> str | None:
    found = shutil.which("tailscale")
    if found:
        return found
    return next((p for p in APP_CLIS.get(platform.system(), []) if Path(p).exists()), None)


def tailscale_status(cli: str, run=subprocess.run) -> dict[str, Any]:
    output = _run(run, [cli, "status", "--json"], "Tailscale", check=False)
    try:
        return json.loads(output)
    except ValueError:
        return {}


def tailscale_host(cli: str | None = None, run=subprocess.run) -> str:
    """This machine's Funnel host name, such as laptop.tail1234.ts.net."""
    cli = cli or _require_cli()
    try:
        name = tailscale_status(cli, run)["Self"]["DNSName"].rstrip(".")
    except (KeyError, TypeError, AttributeError):
        raise ConfigError("Could not read this machine's name from `tailscale status --json`.") from None
    if not name.endswith(".ts.net"):
        raise ConfigError("Tailscale has no *.ts.net name for this machine. Turn on MagicDNS in the admin console.")
    return name


def port_443_target(cli: str, run=subprocess.run) -> str | None:
    """Where this machine's public port 443 forwards today (another app may already use it)."""
    output = _run(run, [cli, "serve", "status", "--json"], "Tailscale", check=False)
    try:
        web = json.loads(output).get("Web") or {}
    except ValueError:
        return None
    for host_port, config in web.items():
        if host_port.endswith(":443"):
            handler = (config.get("Handlers") or {}).get("/") or {}
            return handler.get("Proxy") or "another service"
    return None


def install_command(system: str | None = None) -> list[str] | None:
    """The platform's package manager command for Tailscale, or None when there is none to use."""
    system = system or platform.system()
    if system == "Darwin" and shutil.which("brew"):
        return ["brew", "install", "--cask", "tailscale-app"]
    if system == "Linux":
        # Tailscale's official script picks apt, dnf, pacman and so on, adds its repository and starts tailscaled.
        return ["sh", "-c", "curl -fsSL https://tailscale.com/install.sh | sh"]
    if system == "Windows" and shutil.which("winget"):
        return ["winget", "install", "--id", "tailscale.tailscale", "-e", "--accept-package-agreements"]
    return None


def install_tailscale(run=subprocess.run, wait: Callable[[str], object] = input) -> None:
    """Install Tailscale with the platform's package manager (the user already said yes)."""
    command = install_command()
    if command is None:
        print(f"Opening {DOWNLOAD_PAGE}. Install Tailscale, open it once, then come back here.")
        webbrowser.open(DOWNLOAD_PAGE)
        wait("Press Enter when Tailscale is installed: ")
        return
    print(f"Running: {' '.join(command)}")
    done = run(command, timeout=INTERACTIVE_TIMEOUT_SECONDS)
    if done.returncode != 0:
        raise ConfigError(f"Installing Tailscale failed. Install it from {DOWNLOAD_PAGE} and run setup again.")
    if platform.system() == "Darwin":
        # The app must run once so macOS can approve its VPN extension.
        run(["open", "-a", "Tailscale"], timeout=COMMAND_TIMEOUT_SECONDS)
        wait("Tailscale opened. Allow its VPN configuration if macOS asks, then press Enter: ")


def tailscale_login(cli: str, popen=subprocess.Popen) -> None:
    """`tailscale up`, opening its sign-in link in the browser."""
    if _stream(popen, [cli, "up"]) != 0:
        raise ConfigError("Tailscale sign-in did not finish. Run setup again.")


def enable_funnel(cli: str, port: int, popen=subprocess.Popen) -> None:
    """Publish the bridge on port 443. If Funnel is off, Tailscale prints a one-click link; open it."""
    command = [cli, "funnel", "--bg", "--https=443", f"http://127.0.0.1:{port}"]
    if _stream(popen, command) != 0:
        raise ConfigError(
            "Tailscale Funnel could not start. Approve Funnel for this machine in the link that opened "
            "(or at https://login.tailscale.com/admin/acls), then run setup again."
        )


def start_tailscale_funnel(port: int, run=subprocess.run) -> None:
    """At every start, non-interactive: Funnel keeps this until turned off."""
    cli = _require_cli()
    _run(run, [cli, "funnel", "--bg", "--https=443", f"http://127.0.0.1:{port}"], "Tailscale Funnel")
    log.info("Tailscale Funnel publishes 127.0.0.1:%d on port 443 (stop it: tailscale funnel --https=443 off)", port)


def start_ngrok(domain: str, port: int) -> subprocess.Popen[bytes]:
    if shutil.which("ngrok") is None:
        raise ConfigError("ngrok is not installed. See https://ngrok.com/download")
    log.info("Starting ngrok for https://%s", domain)
    return subprocess.Popen(
        ["ngrok", "http", f"--url={domain}", f"127.0.0.1:{port}", "--log=stdout"],
        stdout=subprocess.DEVNULL,
    )


def _require_cli() -> str:
    cli = tailscale_cli()
    if cli is None:
        raise ConfigError(f"Tailscale is not installed. Run `voice-agent-bridge setup` or see {DOWNLOAD_PAGE}")
    return cli


def _stream(popen, command: list[str]) -> int:
    """Run a command the user is part of: show its output and open Tailscale's links for them."""
    process = popen(command, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    opened: set[str] = set()
    for line in process.stdout:
        print(f"  {line.rstrip()}")
        for link in TAILSCALE_LINK_RE.findall(line):
            if link not in opened:
                opened.add(link)
                webbrowser.open(link)
    return process.wait(timeout=INTERACTIVE_TIMEOUT_SECONDS)


def _run(run, command: list[str], name: str, *, check: bool = True) -> str:
    try:
        done = run(command, capture_output=True, text=True, timeout=COMMAND_TIMEOUT_SECONDS)
    except FileNotFoundError:
        raise ConfigError(f"{name} is not installed. See {DOWNLOAD_PAGE}") from None
    except subprocess.TimeoutExpired:
        raise ConfigError(f"`{' '.join(command)}` did not finish in {COMMAND_TIMEOUT_SECONDS} seconds.") from None
    if check and done.returncode != 0:
        detail = (done.stderr or done.stdout).strip()[:500]
        raise ConfigError(f"`{' '.join(command)}` failed: {detail}")
    return done.stdout
