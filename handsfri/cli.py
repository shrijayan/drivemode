"""handsfri: with no command, a settings menu. Commands: setup, run, mode, sessions, service, logs,
token, logout, update."""

from __future__ import annotations

import argparse
import json
import logging
import platform
import shlex
import shutil
import subprocess
import sys
import threading
from collections import deque
from datetime import timedelta
from pathlib import Path

import uvicorn

from . import service, updates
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
    load_config,
    set_access_mode,
)
from .hook import publish_hook_address, run_hook
from .menu import run_menu
from .onboarding import MODE_LABELS, run_setup
from .server import HOST, build_app
from .tasks import TaskManager
from .tunnel import start_ngrok, start_tailscale_funnel

log = logging.getLogger("handsfri")

TASKS_FILE = "tasks.json"
VERSION_FILE = "version.json"
LOG_LINES = 40


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="handsfri", description=__doc__)
    parser.add_argument("--version", action="version", version=f"handsfri {updates.current_version()}")
    commands = parser.add_subparsers(dest="command")

    setup = commands.add_parser(
        "setup", help="guided setup: Claude Code, public link, start at login, connect your voice app"
    )
    setup.add_argument("--mode", choices=[str(m) for m in AccessMode], help="access mode (default: full)")
    setup.add_argument("--app", choices=["claude", "chatgpt"], help="voice app to connect (default: ask)")
    setup.add_argument("--tunnel", choices=[str(t) for t in Tunnel])
    setup.add_argument("--public-url", help="with --tunnel ngrok or none: the https address, ending in /mcp")
    setup.add_argument("--home", help="folder for requests that name no project (default: your home folder)")
    setup.add_argument(
        "--projects", nargs="*", help="folders to search for projects by name (default: the --home folder)"
    )
    setup.add_argument("--model", help="Claude model, for example 'sonnet' for faster answers")
    setup.add_argument("--port", type=int, help="local port (default: the saved one, else 8765)")
    setup.add_argument("--yes", action="store_true", help="accept every default without asking")
    setup.add_argument("--no-service", action="store_true", help="do not start at login")

    run = commands.add_parser("run", help="start the bridge (and the tunnel) in this terminal")
    run.add_argument("--log-file", help="write the log to this file instead of the terminal")
    mode = commands.add_parser("mode", help="show or change the access mode")
    mode.add_argument("value", nargs="?", choices=[str(m) for m in AccessMode])
    commands.add_parser("sessions", help="list the bridge's tasks and how to continue each in a terminal")
    svc = commands.add_parser("service", help="start at login (install) or stop doing so (uninstall)")
    svc.add_argument("action", choices=["install", "uninstall"])
    commands.add_parser("logs", help="show the end of the background bridge's log")
    commands.add_parser("token", help="create a personal access token for MCP clients that accept a header")
    commands.add_parser("logout", help="sign out every connected app")
    commands.add_parser("update", help="install the latest release now and restart the background bridge")
    hook = commands.add_parser("hook", help="(used by Claude Code) forward a hook event to the running bridge")
    hook.add_argument("--home", help="the bridge's settings folder")

    args = parser.parse_args(argv)
    folder = app_dir()
    if args.command == "hook":
        raise SystemExit(run_hook(Path(args.home) if args.home else folder))
    try:
        match args.command:
            case None:
                if not (folder / CONFIG_FILE).exists():
                    print("Handsfri is not set up yet; starting setup.")
                    run_setup(parser.parse_args(["setup"]), folder)
                elif sys.stdin.isatty():
                    run_menu(folder, update_now=update_now, print_logs=print_logs)
                else:
                    parser.print_help()
            case "setup":
                run_setup(args, folder)
            case "run":
                run_bridge(folder, args.log_file)
            case "mode":
                show_or_set_mode(folder, args.value)
            case "sessions":
                print_sessions(folder)
            case "service":
                if args.action == "install":
                    load_config(folder / CONFIG_FILE)
                    print(f"Installed and started. Log: {service.install(folder)}")
                else:
                    service.uninstall()
                    print("Removed: the bridge no longer starts at login.")
            case "logs":
                print_logs(folder)
            case "token":
                print_token(folder)
            case "update":
                update_now(folder)
            case "logout":
                AuthStore(folder / AUTH_FILE).sign_out_everyone()
                print("Signed out every connected app. Each must connect again.")
    except ConfigError as error:
        raise SystemExit(f"Error: {error}") from None
    except KeyboardInterrupt:
        raise SystemExit(130) from None


def run_bridge(folder: Path, log_file: str | None = None) -> None:
    if log_file:
        # In the background service stderr is the log too, so the sign-in code lands next to the events.
        sys.stderr = open(log_file, "a", buffering=1, encoding="utf-8")  # noqa: SIM115
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s", stream=sys.stderr, force=True
    )
    config_path = folder / CONFIG_FILE
    config = load_config(config_path)
    backend = create_backend(config, folder)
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
    notice = updates.update_notice(folder / VERSION_FILE, updates.current_version())
    if notice:
        log.info(notice.split(". ")[0])
    hook_secret = publish_hook_address(folder, config.port)
    app = build_app(config, manager, backend, auth, hook_secret=hook_secret, notice=notice)
    ngrok = _start_tunnel(config)
    try:
        log.info("Connector URL for the Claude app: %s", config.public_url)
        log.info("Access mode: %s. Change it any time with: handsfri mode", MODE_LABELS[config.access_mode])
        server = uvicorn.Server(
            uvicorn.Config(
                app, host=HOST, port=config.port, access_log=True, timeout_graceful_shutdown=5, log_config=None
            )
        )
        restart = threading.Event()
        updater = _auto_updater(config, log_file, manager, server, restart)
        server.run()
        if updater is not None:
            updater.stop()
        if restart.is_set():
            raise SystemExit(updates.RESTART_EXIT_CODE)
    finally:
        if ngrok is not None:
            ngrok.terminate()


def _auto_updater(config, log_file, manager, server, restart) -> updates.AutoUpdater | None:
    """Only the background service of a `uv tool` install updates itself; a source checkout never does."""
    if not config.auto_update or log_file is None:
        return None
    try:
        uv = updates.uv_cli()
        if not updates.installed_as_tool(uv):
            log.info("Not a uv tool install; automatic updates are off")
            return None
    except (updates.UpdateError, OSError, subprocess.TimeoutExpired) as error:
        log.warning("Automatic updates are off: %s", error)
        return None

    def stop_for_restart() -> None:
        restart.set()
        server.should_exit = True

    delay = timedelta(hours=config.update_delay_hours)
    updater = updates.AutoUpdater(manager.busy, stop_for_restart, _notify, uv, delay=delay)
    updater.start()
    log.info(
        "Automatic updates are on (Handsfri %s, releases installed %.0f hours after publishing)",
        updates.current_version(),
        config.update_delay_hours,
    )
    return updater


def update_now(folder: Path) -> None:
    installed = updates.current_version()
    try:
        release = updates.latest_release()
        if release is None:
            print(f"No release is published yet; you have Handsfri {installed}.")
            return
        if not updates.is_newer(release, installed):
            print(f"Handsfri {installed} is up to date.")
            return
        if platform.system() == "Windows":
            source = f"git+https://github.com/{updates.REPO}@{release.tag}"
            print(f"Handsfri {release.version} is available. Windows cannot replace a running program, so run:")
            print(f"  handsfri service uninstall; uv tool install --force {source}; handsfri service install")
            return
        updates.install(release, updates.uv_cli())
    except updates.UpdateError as error:
        raise ConfigError(str(error)) from None
    print(f"Updated Handsfri {installed} -> {release.version}.")
    if service.is_installed():
        service.install(folder)
        print("Restarted the background bridge.")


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
        script = ["-e", "on run argv", "-e", 'display notification (item 1 of argv) with title "Handsfri"']
        command = ["osascript", *script, "-e", "end run", text]
    elif system == "Linux" and shutil.which("notify-send"):
        command = ["notify-send", "Handsfri", text]
    else:
        return
    try:
        subprocess.run(command, check=False, timeout=5, capture_output=True)
    except (OSError, subprocess.TimeoutExpired):
        log.warning("Could not show a desktop notification")


def show_or_set_mode(folder: Path, value: str | None) -> None:
    path = folder / CONFIG_FILE
    if value is None:
        print(MODE_LABELS[load_config(path).access_mode])
        return
    config = set_access_mode(path, AccessMode(value))
    print(f"{MODE_LABELS[config.access_mode]}. New tasks use it; running tasks keep their mode.")


def print_sessions(folder: Path) -> None:
    path = folder / TASKS_FILE
    rows = json.loads(path.read_text(encoding="utf-8")) if path.exists() else []
    if not rows:
        print("No tasks yet.")
        return
    for row in rows:
        print(f"Task {row['id']} ({row['place']}, {row['state']}): {row['request'][:70]}")
        if row["session_id"]:
            print(f"  watch or join live:     claude attach {shlex.quote(row['session_id'][:8])}")
            print(f"  continue in a terminal: {resume_command(row['cwd'], row['session_id'])}")


def resume_command(cwd: str, session_id: str) -> str:
    """A command the owner pastes into a terminal; the folder name comes from disk, so quote it."""
    if platform.system() == "Windows":
        return f'cd /d "{cwd}" && claude --resume "{session_id}"'
    return f"cd {shlex.quote(cwd)} && claude --resume {shlex.quote(session_id)}"


def print_logs(folder: Path) -> None:
    path = folder / service.LOG_FILE
    if not path.exists():
        print("No background log yet. Is the service installed? (handsfri service install)")
        return
    with path.open(encoding="utf-8", errors="replace") as file:
        print("".join(deque(file, maxlen=LOG_LINES)), end="")


def print_token(folder: Path) -> None:
    config = load_config(folder / CONFIG_FILE)
    auth = BuiltInAuth(
        AuthStore(folder / AUTH_FILE),
        issuer_url=config.issuer_url,
        resource_url=config.public_url,
        allowed_redirect_hosts=config.allowed_redirect_hosts,
        show_code=lambda *_: None,
    )
    print("Personal access token (shown once; `handsfri logout` revokes it):")
    print(auth.create_personal_token())
    print(f"Use it as: Authorization: Bearer <token>  against {config.public_url}")
