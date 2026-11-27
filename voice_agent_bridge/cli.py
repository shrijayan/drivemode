"""voice-agent-bridge: setup, run, mode, sessions, token, logout."""

from __future__ import annotations

import argparse
import json
import logging
import platform
import shlex
import shutil
import subprocess
import sys
from pathlib import Path

import uvicorn

from .auth import AuthStore, BuiltInAuth
from .backends import create_backend
from .config import (
    AUTH_FILE,
    CONFIG_FILE,
    AccessMode,
    Config,
    ConfigError,
    Tunnel,
    app_dir,
    config_from_dict,
    load_config,
    save_config,
    set_access_mode,
)
from .server import HOST, build_app
from .tasks import TaskManager
from .tunnel import start_ngrok, start_tailscale_funnel, tailscale_host

log = logging.getLogger("voice_agent_bridge")

TASKS_FILE = "tasks.json"
MODE_HELP = {
    AccessMode.ASK: "Ask by voice: reads are free, every command or edit is read out for your yes or no",
    AccessMode.READ_ONLY: "Read-only: reading and searching files only",
    AccessMode.FULL: "Full access: everything is approved automatically (no questions while you drive)",
}


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="voice-agent-bridge", description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)

    setup = commands.add_parser("setup", help="choose the access mode and public address, then save the settings")
    setup.add_argument("--mode", choices=[str(m) for m in AccessMode])
    setup.add_argument("--tunnel", choices=[str(t) for t in Tunnel])
    setup.add_argument("--public-url", help="with --tunnel ngrok or none: the https address, ending in /mcp")
    setup.add_argument("--home", help="folder for tasks that name no project (default: your home folder)")
    setup.add_argument(
        "--projects", nargs="*", help="folders that hold your projects (default: ~/projects if it exists)"
    )
    setup.add_argument("--model", help="Claude model, for example 'sonnet' for faster answers")
    setup.add_argument("--port", type=int, default=8765)

    commands.add_parser("run", help="start the bridge (and the tunnel)")
    mode = commands.add_parser("mode", help="show or change the access mode")
    mode.add_argument("value", nargs="?", choices=[str(m) for m in AccessMode])
    commands.add_parser("sessions", help="list the bridge's tasks and how to continue each in a terminal")
    commands.add_parser("token", help="create a personal access token for MCP clients that accept a header")
    commands.add_parser("logout", help="sign out every connected app")

    args = parser.parse_args(argv)
    folder = app_dir()
    try:
        match args.command:
            case "setup":
                run_setup(args, folder)
            case "run":
                run_bridge(folder)
            case "mode":
                show_or_set_mode(folder, args.value)
            case "sessions":
                print_sessions(folder)
            case "token":
                print_token(folder)
            case "logout":
                AuthStore(folder / AUTH_FILE).sign_out_everyone()
                print("Signed out every connected app. Each must connect again.")
    except ConfigError as error:
        raise SystemExit(f"Error: {error}") from None
    except KeyboardInterrupt:
        raise SystemExit(130) from None


def run_setup(args: argparse.Namespace, folder: Path) -> None:
    print("Voice Agent Bridge setup. Press Enter to accept the [default].\n")
    mode = args.mode or _pick("How much may Claude Code do when you ask by voice?", list(AccessMode), MODE_HELP)
    home = args.home or _ask("Folder for tasks that name no project", str(Path.home()))
    default_projects = [str(p) for p in [Path.home() / "projects"] if p.is_dir()]
    projects = (
        args.projects if args.projects is not None else _ask_list("Folders that hold your projects", default_projects)
    )
    tunnel, public_url = _choose_address(args)
    model = (args.model if args.model is not None else _ask("Claude model (empty = Claude Code's default)", "")) or None
    config = config_from_dict(
        {
            "public_url": public_url,
            "access_mode": str(mode),
            "tunnel": str(tunnel),
            "home_dir": home,
            "project_roots": projects,
            "port": args.port,
            "model": model,
        }
    )
    save_config(config, folder / CONFIG_FILE)
    print(f"\nSaved {folder / CONFIG_FILE}")
    print("Next: run `voice-agent-bridge run`, then add this URL in the Claude app as a custom connector:")
    print(f"  {config.public_url}")


def _choose_address(args: argparse.Namespace) -> tuple[Tunnel, str]:
    tunnel = Tunnel(args.tunnel) if args.tunnel else None
    if tunnel is None:
        found = [t for t in (Tunnel.TAILSCALE, Tunnel.NGROK) if shutil.which(str(t))]
        tunnel = _pick(
            "How should the Claude app reach this computer?",
            found + [Tunnel.NONE],
            {
                Tunnel.TAILSCALE: "Tailscale Funnel: free, address never changes",
                Tunnel.NGROK: "ngrok: free static domain",
                Tunnel.NONE: "I have my own HTTPS address",
            },
        )
    if tunnel is Tunnel.TAILSCALE:
        return tunnel, args.public_url or f"https://{tailscale_host()}/mcp"
    if args.public_url:
        return tunnel, args.public_url
    if tunnel is Tunnel.NGROK:
        domain = _ask("Your ngrok static domain (from dashboard.ngrok.com/domains)", "")
        return tunnel, f"https://{domain.removeprefix('https://').strip('/')}/mcp"
    return tunnel, _ask("Public https address of this bridge, ending in /mcp", "")


def run_bridge(folder: Path) -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    config_path = folder / CONFIG_FILE
    config = load_config(config_path)
    backend = create_backend(config)
    manager = TaskManager(
        backend,
        lambda: load_config(config_path).access_mode,
        reply_within=config.reply_within_seconds,
        task_timeout=config.task_timeout_seconds,
        max_running=config.max_running_tasks,
        idle_close_seconds=config.idle_close_minutes * 60,
        state_file=folder / TASKS_FILE,
    )
    auth = BuiltInAuth(
        AuthStore(folder / AUTH_FILE),
        issuer_url=config.issuer_url,
        resource_url=config.public_url,
        allowed_redirect_hosts=config.allowed_redirect_hosts,
        show_code=show_sign_in_code,
    )
    app = build_app(config, manager, backend, auth)
    ngrok = _start_tunnel(config)
    try:
        log.info("Connector URL for the Claude app: %s", config.public_url)
        log.info("Access mode: %s. Change it any time with: voice-agent-bridge mode", MODE_HELP[config.access_mode])
        uvicorn.run(app, host=HOST, port=config.port, access_log=True, timeout_graceful_shutdown=5)
    finally:
        if ngrok is not None:
            ngrok.terminate()


def _start_tunnel(config: Config) -> subprocess.Popen[bytes] | None:
    if config.tunnel is Tunnel.TAILSCALE:
        start_tailscale_funnel(config.port)
    elif config.tunnel is Tunnel.NGROK:
        return start_ngrok(config.public_host, config.port)
    return None


def show_sign_in_code(client_name: str, code: str) -> None:
    """Shown only on this computer: the person signing in must be able to see this screen."""
    name = "".join(ch for ch in client_name if ch.isprintable())[:60]
    print(f"\n*** Sign-in code for {name!r}: {code}  (valid 5 minutes) ***\n", file=sys.stderr, flush=True)
    _notify(f"Sign-in code: {code}")


def _notify(text: str) -> None:
    system = platform.system()
    if system == "Darwin":
        script = ["-e", "on run argv", "-e", 'display notification (item 1 of argv) with title "Voice Agent Bridge"']
        command = ["osascript", *script, "-e", "end run", text]
    elif system == "Linux" and shutil.which("notify-send"):
        command = ["notify-send", "Voice Agent Bridge", text]
    else:
        return
    try:
        subprocess.run(command, check=False, timeout=5, capture_output=True)
    except (OSError, subprocess.TimeoutExpired):
        log.warning("Could not show a desktop notification")


def show_or_set_mode(folder: Path, value: str | None) -> None:
    path = folder / CONFIG_FILE
    if value is None:
        print(MODE_HELP[load_config(path).access_mode])
        return
    config = set_access_mode(path, AccessMode(value))
    print(f"{MODE_HELP[config.access_mode]}. New tasks use it; running tasks keep their mode.")


def print_sessions(folder: Path) -> None:
    path = folder / TASKS_FILE
    rows = json.loads(path.read_text(encoding="utf-8")) if path.exists() else []
    if not rows:
        print("No tasks yet.")
        return
    for row in rows:
        print(f"Task {row['id']} ({row['place']}, {row['state']}): {row['request'][:70]}")
        if row["session_id"]:
            print(f"  continue in a terminal: {resume_command(row['cwd'], row['session_id'])}")


def resume_command(cwd: str, session_id: str) -> str:
    """A command the owner pastes into a terminal; the folder name comes from disk, so quote it."""
    if platform.system() == "Windows":
        return f'cd /d "{cwd}" && claude --resume "{session_id}"'
    return f"cd {shlex.quote(cwd)} && claude --resume {shlex.quote(session_id)}"


def print_token(folder: Path) -> None:
    config = load_config(folder / CONFIG_FILE)
    auth = BuiltInAuth(
        AuthStore(folder / AUTH_FILE),
        issuer_url=config.issuer_url,
        resource_url=config.public_url,
        allowed_redirect_hosts=config.allowed_redirect_hosts,
        show_code=lambda *_: None,
    )
    print("Personal access token (shown once; `voice-agent-bridge logout` revokes it):")
    print(auth.create_personal_token())
    print(f"Use it as: Authorization: Bearer <token>  against {config.public_url}")


def _ask(question: str, default: str) -> str:
    answer = input(f"{question} [{default}]: ").strip()
    return answer or default


def _ask_list(question: str, default: list[str]) -> list[str]:
    answer = input(f"{question}, comma separated [{', '.join(default)}]: ").strip()
    return [p.strip() for p in answer.split(",") if p.strip()] if answer else default


def _pick(question, options, labels):
    print(question)
    for number, option in enumerate(options, 1):
        print(f"  {number}. {labels[option]}")
    while True:
        answer = input(f"Choose 1-{len(options)} [1]: ").strip() or "1"
        if answer.isdigit() and 1 <= int(answer) <= len(options):
            return options[int(answer) - 1]
