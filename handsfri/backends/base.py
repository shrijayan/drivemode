"""What every coding-agent backend provides. The MCP tools only ever talk to these interfaces."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from ..config import AccessMode

# Called when the agent wants to do something the access mode does not allow by itself.
# Receives one spoken sentence ("Claude Code wants to run: npm test") and returns the user's yes or no.
AskPermission = Callable[[str], Awaitable[bool]]

# Hands over, as one message, what the user said while the agent was working, and empties that queue.
# Returns None when nothing is waiting. A backend that can reach a running turn calls it between steps.
TakeMessages = Callable[[], str | None]


class AgentError(Exception):
    """A turn failed; the message is short enough to be read aloud."""


@dataclass(frozen=True)
class SessionInfo:
    """A conversation the agent already has on this computer, started anywhere (terminal, IDE, this bridge)."""

    id: str
    title: str
    cwd: Path | None
    last_active: float  # seconds since the epoch
    last_reply: str  # the last thing the agent said, shortened


class AgentSession(Protocol):
    session_id: str | None  # the agent's own ID for this conversation, once known
    note: str  # said once to the user when the backend had to change plans (e.g. continued a copy)

    async def run_turn(self, text: str) -> str:
        """Send one message and return the agent's final answer. Raises AgentError."""
        ...

    async def interrupt(self) -> None:
        """Stop the running turn (after a timeout or cancellation) and keep the session usable."""
        ...

    async def close(self) -> None: ...


class Backend(Protocol):
    display_name: str

    async def open_session(
        self,
        *,
        cwd: Path,
        mode: AccessMode,
        ask_permission: AskPermission,
        resume: str | None = None,
        fork: bool = False,
        take_messages: TakeMessages | None = None,
    ) -> AgentSession:
        """Start a conversation, or continue an existing one (resume); fork continues a copy of it."""
        ...

    async def continues_in_place(self, session_id: str) -> bool:
        """True when this session can be continued itself, not as a copy, even if it was active a moment ago."""
        ...

    async def list_sessions(self, cwd: Path | None, limit: int) -> list[SessionInfo]:
        """Most recent first; cwd None means every project."""
        ...

    async def search_sessions(
        self, query: str, near: Path | None, within_days: float | None, limit: int
    ) -> list[SessionInfo]:
        """Sessions from any folder whose conversation matches the spoken words; `near` ranks a project first."""
        ...

    async def last_active(self, session_id: str, cwd: Path) -> float | None:
        """When the session's transcript last changed (seconds since the epoch), or None if unknown."""
        ...
