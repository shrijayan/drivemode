"""Coding-agent backends. Add a new agent by implementing Backend and listing it here."""

from __future__ import annotations

import logging
from pathlib import Path

from ..config import Config, ConfigError
from .base import AgentError, AgentSession, AskPermission, Backend, SessionInfo, TakeMessages

__all__ = ["AgentError", "AgentSession", "AskPermission", "Backend", "SessionInfo", "TakeMessages", "create_backend"]

log = logging.getLogger(__name__)


def create_backend(config: Config, folder: Path) -> Backend:
    if config.agent not in {"claude", "claude-sdk"}:
        raise ConfigError(f"Unknown agent {config.agent!r}.")
    from .claude import ClaudeBackend

    sdk = ClaudeBackend(model=config.model, use_claude_settings=config.use_claude_settings)
    if config.agent == "claude-sdk":
        return sdk
    from .claude_bg import BackgroundBackend, find_claude, hook_command

    claude = find_claude()
    if claude is None:
        log.warning("`claude` is not on PATH; tasks run as hidden SDK sessions (not in claude agents)")
        return sdk
    return BackgroundBackend(
        claude=claude,
        fallback=sdk,
        hook=hook_command(folder),
        model=config.model,
        hook_timeout=config.task_timeout_seconds,
    )
