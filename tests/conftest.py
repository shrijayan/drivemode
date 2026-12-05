import asyncio
import itertools
import os
from pathlib import Path

import pytest

from handsfri.backends import AgentError, SessionInfo
from handsfri.config import AccessMode
from handsfri.tasks import TaskManager

_ids = itertools.count(1)


@pytest.fixture
def anyio_backend():
    return "asyncio"


class FakeSession:
    """Plays a script chosen by the message text."""

    def __init__(self, backend, cwd, mode, ask_permission, resume, fork, take_messages=None):
        self.backend, self.cwd, self.mode, self.ask_permission = backend, cwd, mode, ask_permission
        self.resume, self.fork, self.take_messages = resume, fork, take_messages
        self.session_id = resume if resume and not fork else None
        self.note = ""
        self.interrupts = 0
        self.closed = False
        self.release = asyncio.Event()

    async def run_turn(self, text):
        self.backend.turns.append(text)
        if self.session_id is None:
            self.session_id = f"sid-{next(_ids)}"
        if text.startswith("slow:"):
            await asyncio.sleep(float(text.split(":")[1]))
        elif text == "forever":
            await self.release.wait()
        elif text.startswith("ask:"):
            allowed = await self.ask_permission(text.removeprefix("ask:"))
            return f"allowed={allowed}"
        elif text.startswith("asktwo:"):
            first, second = text.removeprefix("asktwo:").split("|")
            answers = await asyncio.gather(self.ask_permission(first), self.ask_permission(second))
            return f"allowed={answers}"
        elif text == "withdraw":
            question = asyncio.ensure_future(self.ask_permission("may I?"))
            await asyncio.sleep(0.05)
            question.cancel()  # the SDK cancels a permission callback the agent no longer needs
            await self.release.wait()
        elif text.startswith("steps:"):  # takes in the user's news between steps, like the PreToolUse hook
            heard = []
            for _ in range(int(text.split(":")[1])):
                await asyncio.sleep(0.05)
                if news := self.take_messages():
                    heard.append(news)
            return f"heard={heard}"
        elif text == "copied":  # a background session learns this only once launched, with a new ID
            self.note, self.session_id = "I continued a copy.", f"sid-{next(_ids)}"
        elif text.startswith("failafter:"):
            await asyncio.sleep(float(text.split(":")[1]))
            raise AgentError("Claude Code finished, but its answer never reached me.")
        elif text == "process died":
            raise AgentError("Claude Code stopped running. Start a new task.")
        elif text == "fail":
            raise AgentError("Claude Code could not finish.")
        elif text == "crash":
            raise RuntimeError("boom")
        return f"answer to {text}"

    async def interrupt(self):
        self.interrupts += 1

    async def close(self):
        self.closed = True


class FakeBackend:
    display_name = "Claude Code"

    def __init__(self):
        self.sessions: list[FakeSession] = []
        self.turns: list[str] = []
        self.listed: list[SessionInfo] = []
        self.changed_at: dict[str, float] = {}
        self.own_idle: set[str] = set()  # sessions this backend can continue itself

    async def open_session(self, *, cwd, mode, ask_permission, resume=None, fork=False, take_messages=None):
        session = FakeSession(self, cwd, mode, ask_permission, resume, fork, take_messages)
        self.sessions.append(session)
        return session

    async def continues_in_place(self, session_id):
        return session_id in self.own_idle

    async def list_sessions(self, cwd, limit):
        return [s for s in self.listed if cwd is None or s.cwd == cwd][:limit]

    async def search_sessions(self, query, near, within_days, limit):
        import time

        from handsfri.session_search import Candidate, rank

        candidates = [Candidate(s, f"{s.title}\n{s.last_reply}") for s in self.listed]
        return rank(candidates, query, near=near, within_days=within_days, now=time.time(), limit=limit)

    async def last_active(self, session_id, cwd):
        return self.changed_at.get(session_id)


@pytest.fixture
def backend():
    return FakeBackend()


def make_manager(backend, *, mode=AccessMode.ASK, reply_within=0.3, task_timeout=5.0, max_running=3, **kwargs):
    return TaskManager(
        backend,
        lambda: mode,
        reply_within=reply_within,
        task_timeout=task_timeout,
        max_running=max_running,
        idle_close_seconds=kwargs.pop("idle_close_seconds", 60),
        **kwargs,
    )


HOME = Path.home()


def owner_only(path: Path) -> bool:
    """POSIX permission bits; Windows has no equivalent, and its per-user folders are private already."""
    return os.name == "nt" or oct(path.stat().st_mode)[-3:] == "600"
