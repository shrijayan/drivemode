"""Coding-agent backends. Add a new agent by implementing Backend and listing it here."""

from __future__ import annotations

from ..config import Config, ConfigError
from .base import AgentError, AgentSession, AskPermission, Backend, SessionInfo

__all__ = ["AgentError", "AgentSession", "AskPermission", "Backend", "SessionInfo", "create_backend"]


def create_backend(config: Config) -> Backend:
    if config.agent == "claude":
        from .claude import ClaudeBackend

        return ClaudeBackend(model=config.model, use_claude_settings=config.use_claude_settings)
    raise ConfigError(f"Unknown agent {config.agent!r}.")
