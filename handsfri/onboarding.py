"""`handsfri setup`: from a fresh install to a URL to paste into the Claude app."""

from __future__ import annotations

import argparse
import json
import platform
import shutil
import subprocess
import urllib.parse
import webbrowser
from collections.abc import Callable
from pathlib import Path

import claude_agent_sdk

from . import service
from .config import CONFIG_FILE, AccessMode, ConfigError, Tunnel, config_from_dict, save_config
from .tunnel import (
    enable_funnel,
    install_tailscale,
    port_443_target,
    tailscale_cli,
    tailscale_host,
    tailscale_login,
    tailscale_status,
)

CONNECTOR_NAME = "Claude Code MCP"


def add_connector_link(public_url: str) -> str:
    """claude.ai's documented link that opens "Add custom connector" with the name and URL filled in."""
    query = urllib.parse.urlencode(
        {"modal": "add-custom-connector", "connectorName": CONNECTOR_NAME, "connectorUrl": public_url}
    )
    return f"https://claude.ai/customize/connectors?{query}"


CHATGPT_PLUGINS_PAGE = "https://chatgpt.com/plugins"
DEFAULT_PORT = 8765
APPS = ["claude", "chatgpt"]
APP_LABELS = {
    "claude": "Claude (works in voice mode, on the web, desktop and phone)",
    "chatgpt": "ChatGPT (typed chat on the web only: its voice mode cannot use connectors yet)",
}

MODE_LABELS = {
    AccessMode.ASK: "Ask by voice: reads are free, every command or edit is read out for your yes or no",
    AccessMode.READ_ONLY: "Read-only: reading and searching files only",
    AccessMode.FULL: "Full access: everything is approved automatically (no questions while you drive)",
}


class Prompter:
    """Questions on the terminal; with --yes every question takes its default."""

    def __init__(self, assume_yes: bool, read: Callable[[str], str] = input) -> None:
        self.assume_yes = assume_yes
        self.read = read

    def text(self, question: str, default: str) -> str:
        if self.assume_yes:
            return default
        return self.read(f"{question} [{default}]: ").strip() or default

    def confirm(self, question: str) -> bool:
        if self.assume_yes:
            return True
        return self.read(f"{question} [Y/n]: ").strip().lower() not in {"n", "no"}

    def pick(self, question: str, options: list, labels: dict):
        if self.assume_yes:
            return options[0]
        print(question)
        for number, option in enumerate(options, 1):
            print(f"  {number}. {labels[option]}")
        while True:
            answer = self.read(f"Choose 1-{len(options)} [1]: ").strip() or "1"
            if answer.isdigit() and 1 <= int(answer) <= len(options):
                return options[int(answer) - 1]

    def wait(self, message: str) -> None:
        if not self.assume_yes:
            self.read(message)


def run_setup(args: argparse.Namespace, folder: Path, prompter: Prompter | None = None) -> None:
    ask = prompter or Prompter(args.yes)
    print("Handsfri setup. Press Enter to accept the [default].\n")

    _step(1, "Claude Code")
    ensure_claude_login()

    # Defaults that are changed later in the settings, not asked here.
    mode = AccessMode(args.mode) if args.mode else AccessMode.FULL
    home = args.home or str(Path.home())
    projects = list(args.projects) if args.projects is not None else [home]
    args.port = args.port or saved_port(folder) or DEFAULT_PORT

    _step(2, "A public link your voice app can reach")
    tunnel, public_url = choose_public_link(args, ask)

    config = config_from_dict(
        {
            "public_url": public_url,
            "access_mode": str(mode),
            "tunnel": str(tunnel),
            "home_dir": home,
            "project_roots": projects,
            "port": args.port,
            "model": args.model or None,
        }
    )
    save_config(config, folder / CONFIG_FILE)
    print(f"Saved {folder / CONFIG_FILE}. Access mode: {MODE_LABELS[mode]} (change it: handsfri mode)")

    _step(3, "Start automatically")
    if not args.no_service:
        log_file = service.install(folder)
        print(f"Running in the background. Log: {log_file}  (stop: handsfri service uninstall)")
    else:
        print("Start it yourself with: handsfri run")

    _step(4, "Connect your voice app")
    app = args.app or ask.pick("Which app do you want to talk to?", APPS, APP_LABELS)
    finish(config.public_url, app, interactive=not args.yes)


def saved_port(folder: Path) -> int | None:
    """Re-running setup keeps the port of the existing settings."""
    try:
        port = json.loads((folder / CONFIG_FILE).read_text()).get("port")
    except (OSError, ValueError):
        return None
    return port if isinstance(port, int) else None


def ensure_claude_login(run=subprocess.run) -> None:
    cli = claude_cli()
    # No stdin: Claude Code (Bun) crashes on a stdin reopened from /dev/tty on macOS.
    done = run([cli, "auth", "status"], capture_output=True, text=True, timeout=30, stdin=subprocess.DEVNULL)
    try:
        logged_in = json.loads(done.stdout).get("loggedIn") is True
    except ValueError:
        detail = (done.stderr or done.stdout).strip()[-500:]
        raise ConfigError(f"Could not read Claude Code's sign-in status ({cli} auth status):\n{detail}") from None
    if logged_in:
        print("Claude Code is signed in.")
        return
    print("Sign in to Claude Code with your Claude account (a subscription works) in the browser that opens.")
    if run([cli, "auth", "login"], timeout=600).returncode != 0:
        raise ConfigError("Claude Code sign-in did not finish. Run setup again.")


def claude_cli() -> str:
    """The Claude Code the SDK will run: its bundled copy, else the one on PATH."""
    name = "claude.exe" if platform.system() == "Windows" else "claude"
    bundled = Path(claude_agent_sdk.__file__).parent / "_bundled" / name
    if bundled.exists():
        return str(bundled)
    found = shutil.which("claude")
    if found is None:
        raise ConfigError("Claude Code was not found. Install it from https://claude.com/claude-code")
    return found


def choose_public_link(args: argparse.Namespace, ask: Prompter) -> tuple[Tunnel, str]:
    if args.tunnel in (str(Tunnel.NGROK), str(Tunnel.NONE)):
        return _other_address(Tunnel(args.tunnel), args, ask)
    cli = tailscale_cli()
    if cli is None:
        print(
            "Handsfri uses Tailscale (free) to give this computer a public https link that the "
            "Claude app can reach. The link never changes."
        )
        if not ask.confirm("Install Tailscale now?"):
            choice = ask.pick(
                "How else should the Claude app reach this computer?",
                [Tunnel.NGROK, Tunnel.NONE],
                {Tunnel.NGROK: "ngrok (free static domain)", Tunnel.NONE: "My own https address or domain"},
            )
            return _other_address(choice, args, ask)
        install_tailscale(wait=ask.wait)
        cli = tailscale_cli()
        if cli is None:
            raise ConfigError("Tailscale still cannot be found. Open the Tailscale app once, then run setup again.")
    if tailscale_status(cli).get("BackendState") == "Running":
        print(f"Using your existing Tailscale: {tailscale_host(cli)}")
    else:
        print("Sign in to Tailscale, or create a free account, in the browser window that opens.")
        tailscale_login(cli)
    host = tailscale_host(cli)
    target = port_443_target(cli)
    ours = f"http://127.0.0.1:{args.port}"
    if target not in (None, ours):
        print(f"Public port 443 on {host} went to {target}; it now goes to Handsfri.")
    print("Turning on Tailscale Funnel. If a page opens, click Enable.")
    try:
        enable_funnel(cli, args.port)
    except ConfigError:
        ask.wait("If you just enabled Funnel in the browser, press Enter to try again: ")
        enable_funnel(cli, args.port)
    return Tunnel.TAILSCALE, f"https://{host}/mcp"


def finish(public_url: str, app: str = "claude", interactive: bool = True) -> None:
    """Hand over the URL. Scripted runs (--yes) leave the clipboard and browser alone."""
    copied = interactive and copy_to_clipboard(public_url)
    shown = public_url + (" (copied)" if copied else "")
    if app == "chatgpt":
        print("\nDone. Last step, on chatgpt.com/plugins (needs a paid ChatGPT plan):")
        print(f"  1. Click +, then Add custom MCP server. Name: {CONNECTOR_NAME}. Server URL: {shown}")
        print("  2. Authentication: OAuth. Tick 'I understand', click Create, then sign in.")
        print("  3. Type the 6-digit code that appears on this computer.")
        print("  ChatGPT uses it in typed chat on the web; its voice mode cannot use connectors yet.")
        link = CHATGPT_PLUGINS_PAGE
    else:
        print("\nDone. Last step, on the claude.ai page that opens (it reaches the Claude apps too):")
        print(f"  1. Add custom connector is filled in with {shown}: click Continue, then Connect.")
        print("  2. Type the 6-digit code that appears on this computer.")
        print("  3. Set the connector's tools to Always allow, so voice mode does not stop to confirm.")
        link = add_connector_link(public_url)
    if interactive:
        webbrowser.open(link)


def copy_to_clipboard(text: str) -> bool:
    commands = {"Darwin": [["pbcopy"]], "Windows": [["clip"]], "Linux": [["wl-copy"], ["xclip", "-selection", "c"]]}
    for command in commands.get(platform.system(), []):
        if shutil.which(command[0]):
            try:
                subprocess.run(command, input=text, text=True, check=True, timeout=5)
                return True
            except (OSError, subprocess.SubprocessError):
                continue
    return False


def _other_address(tunnel: Tunnel, args: argparse.Namespace, ask: Prompter) -> tuple[Tunnel, str]:
    if args.public_url:
        return tunnel, args.public_url
    if tunnel is Tunnel.NGROK:
        domain = ask.text("Your ngrok static domain (dashboard.ngrok.com/domains)", "")
        return tunnel, f"https://{domain.removeprefix('https://').strip('/')}/mcp"
    return tunnel, ask.text("Public https address of this bridge, ending in /mcp", "")


def _step(number: int, title: str) -> None:
    print(f"\n[{number}/4] {title}")
