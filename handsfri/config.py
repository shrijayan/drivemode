"""The settings file: where it lives, what it holds and how it is checked."""

from __future__ import annotations

import json
import os
import re
from collections.abc import Mapping
from dataclasses import dataclass, field, fields, replace
from enum import StrEnum
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import platformdirs

APP_NAME = "handsfri"
HOME_ENV = "HANDSFRI_HOME"
CONFIG_FILE = "config.json"
AUTH_FILE = "auth.json"
LOCAL_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})
DEFAULT_REDIRECT_HOSTS = ("claude.ai", "chatgpt.com", "localhost", "127.0.0.1")
MODEL_RE = re.compile(r"[A-Za-z0-9._\[\]-]{1,64}")
HOST_RE = re.compile(r"[a-z0-9.-]{1,253}")


class ConfigError(Exception):
    """Missing or invalid settings."""


class AccessMode(StrEnum):
    ASK = "ask"  # reads are free; anything else is read to the user for a yes or no
    READ_ONLY = "read-only"
    FULL = "full"


class Tunnel(StrEnum):
    TAILSCALE = "tailscale"
    NGROK = "ngrok"
    NONE = "none"


@dataclass(frozen=True)
class Config:
    public_url: str  # the connector URL pasted into the voice app, e.g. https://laptop.tailnet.ts.net/mcp
    agent: str = "claude"
    access_mode: AccessMode = AccessMode.FULL
    tunnel: Tunnel = Tunnel.TAILSCALE
    home_dir: Path = field(default_factory=Path.home)
    project_roots: tuple[Path, ...] = ()
    port: int = 8765
    model: str | None = None
    use_claude_settings: bool = True  # load the owner's Claude Code settings, MCP servers, CLAUDE.md and skills
    reply_within_seconds: float = 20
    task_timeout_seconds: float = 1800
    max_running_tasks: int = 6
    idle_close_minutes: float = 30
    allowed_redirect_hosts: tuple[str, ...] = DEFAULT_REDIRECT_HOSTS
    auto_update: bool = True  # install a new release once it is update_delay_hours old and no task is running
    update_delay_hours: float = 24

    @property
    def issuer_url(self) -> str:
        parts = urlsplit(self.public_url)
        return f"{parts.scheme}://{parts.netloc}"

    @property
    def mcp_path(self) -> str:
        return urlsplit(self.public_url).path

    @property
    def public_host(self) -> str:
        return urlsplit(self.public_url).hostname or ""


def app_dir(env: Mapping[str, str] = os.environ) -> Path:
    if env.get(HOME_ENV):
        return Path(env[HOME_ENV]).expanduser()
    return Path(platformdirs.user_config_dir(APP_NAME, appauthor=False))


def config_from_dict(data: Mapping[str, Any]) -> Config:
    known = {f.name for f in fields(Config)}
    unknown = sorted(set(data) - known)
    if unknown:
        raise ConfigError(f"Unknown settings: {', '.join(unknown)}")
    if "public_url" not in data:
        raise ConfigError("public_url is not set.")
    defaults = Config(public_url="https://placeholder.invalid/mcp")
    return Config(
        public_url=_public_url(data["public_url"]),
        agent=_choice(data, "agent", {"claude", "claude-sdk"}, defaults.agent),
        access_mode=AccessMode(_choice(data, "access_mode", set(AccessMode), defaults.access_mode)),
        tunnel=Tunnel(_choice(data, "tunnel", set(Tunnel), defaults.tunnel)),
        home_dir=_folder(data.get("home_dir", str(defaults.home_dir)), "home_dir"),
        project_roots=tuple(_folder(p, "project_roots") for p in _list(data, "project_roots")),
        port=int(_number(data, "port", defaults.port, 1, 65535, integer=True)),
        model=_model(data.get("model")),
        use_claude_settings=_flag(data, "use_claude_settings", defaults.use_claude_settings),
        reply_within_seconds=_number(data, "reply_within_seconds", defaults.reply_within_seconds, 1, 25),
        task_timeout_seconds=_number(data, "task_timeout_seconds", defaults.task_timeout_seconds, 60, 86400),
        max_running_tasks=int(_number(data, "max_running_tasks", defaults.max_running_tasks, 1, 50, integer=True)),
        idle_close_minutes=_number(data, "idle_close_minutes", defaults.idle_close_minutes, 1, 1440),
        allowed_redirect_hosts=tuple(
            _host(h) for h in _list(data, "allowed_redirect_hosts", list(defaults.allowed_redirect_hosts))
        ),
        auto_update=_flag(data, "auto_update", defaults.auto_update),
        update_delay_hours=_number(data, "update_delay_hours", defaults.update_delay_hours, 0, 720),
    )


def config_to_dict(config: Config) -> dict[str, Any]:
    return {
        "public_url": config.public_url,
        "agent": config.agent,
        "access_mode": str(config.access_mode),
        "tunnel": str(config.tunnel),
        "home_dir": str(config.home_dir),
        "project_roots": [str(p) for p in config.project_roots],
        "port": config.port,
        "model": config.model,
        "use_claude_settings": config.use_claude_settings,
        "reply_within_seconds": config.reply_within_seconds,
        "task_timeout_seconds": config.task_timeout_seconds,
        "max_running_tasks": config.max_running_tasks,
        "idle_close_minutes": config.idle_close_minutes,
        "allowed_redirect_hosts": list(config.allowed_redirect_hosts),
        "auto_update": config.auto_update,
        "update_delay_hours": config.update_delay_hours,
    }


def load_config(path: Path) -> Config:
    if not path.exists():
        raise ConfigError(f"No settings at {path}. Run: handsfri setup")
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        raise ConfigError(f"Cannot read {path}: {error}") from None
    if not isinstance(data, dict):
        raise ConfigError(f"{path} must hold a JSON object.")
    return config_from_dict(data)


def save_config(config: Config, path: Path) -> None:
    write_private_json(path, config_to_dict(config))


def set_access_mode(path: Path, mode: AccessMode) -> Config:
    config = replace(load_config(path), access_mode=mode)
    save_config(config, path)
    return config


def write_private_json(path: Path, data: Any) -> None:
    """Write atomically, readable only by the owner."""
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(f".{path.name}.tmp")
    fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as file:
        json.dump(data, file, indent=2)
    os.replace(temp, path)


def _public_url(value: Any) -> str:
    if not isinstance(value, str):
        raise ConfigError("public_url must be a string.")
    parts = urlsplit(value)
    local = parts.hostname in LOCAL_HOSTS
    if parts.scheme != "https" and not (parts.scheme == "http" and local):
        raise ConfigError(f"public_url must be https:// (http:// only for localhost), got {value!r}.")
    if not parts.hostname or parts.query or parts.fragment or value.endswith("/") or not parts.path:
        raise ConfigError(f"public_url needs a path and no query, fragment or trailing slash, got {value!r}.")
    if not local and parts.port not in (None, 443):
        raise ConfigError("public_url must use port 443: claude.ai and ChatGPT do not connect to other ports.")
    return value


def _choice(data: Mapping[str, Any], name: str, allowed: set[str], default: str) -> str:
    value = data.get(name, str(default))
    if value not in allowed:
        raise ConfigError(f"{name} must be one of {', '.join(sorted(allowed))}, got {value!r}.")
    return value


def _folder(value: Any, name: str) -> Path:
    if not isinstance(value, str) or not value.strip():
        raise ConfigError(f"{name} must be a folder path.")
    path = Path(value).expanduser().resolve()
    if not path.is_dir():
        raise ConfigError(f"{name}: {path} is not a folder.")
    return path


def _list(data: Mapping[str, Any], name: str, default: list[Any] | None = None) -> list[Any]:
    value = data.get(name, default if default is not None else [])
    if not isinstance(value, list):
        raise ConfigError(f"{name} must be a list.")
    return value


def _number(data: Mapping[str, Any], name: str, default: float, low: float, high: float, *, integer=False) -> float:
    value = data.get(name, default)
    if isinstance(value, bool) or not isinstance(value, int | float) or (integer and not isinstance(value, int)):
        raise ConfigError(f"{name} must be a {'whole ' if integer else ''}number, got {value!r}.")
    if not low <= value <= high:
        raise ConfigError(f"{name} must be from {low:g} to {high:g}, got {value!r}.")
    return value


def _flag(data: Mapping[str, Any], name: str, default: bool) -> bool:
    value = data.get(name, default)
    if not isinstance(value, bool):
        raise ConfigError(f"{name} must be true or false, got {value!r}.")
    return value


def _model(value: Any) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str) or not MODEL_RE.fullmatch(value):
        raise ConfigError(f"model must be a model name such as 'sonnet', got {value!r}.")
    return value


def _host(value: Any) -> str:
    if not isinstance(value, str) or not HOST_RE.fullmatch(value):
        raise ConfigError(f"allowed_redirect_hosts must hold host names, got {value!r}.")
    return value
