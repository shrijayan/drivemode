"""Background tasks, one agent session each, so tool calls return fast and tasks run in parallel.

Voice apps cancel a tool call after about 30 seconds, so no call waits longer than reply_within.
Work keeps running after a call returns or is cancelled; check_tasks collects it later.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path

from .backends import AgentError, AgentSession, Backend
from .config import AccessMode, write_private_json

log = logging.getLogger(__name__)

SWEEP_INTERVAL_SECONDS = 60
MAX_KEPT_TASKS = 50
OUTSIDE_CHANGE_MARGIN_SECONDS = 10
KEEP_WAITING = (
    "After passing on any news above, call check_tasks again now to keep waiting, without saying more. "
    "If the user speaks, answer them first, then go back to waiting."
)


class TaskError(Exception):
    """A request the caller has to change; the message is meant to be read aloud."""


class State(StrEnum):
    WORKING = "working"
    NEEDS_APPROVAL = "needs approval"
    DONE = "done"
    FAILED = "failed"
    STOPPED = "stopped"
    CLOSED = "closed"


ACTIVE = {State.WORKING, State.NEEDS_APPROVAL}
ENDED = {State.STOPPED, State.CLOSED}


@dataclass(eq=False)
class Task:
    id: int
    place: str
    cwd: Path
    request: str
    started_at: float
    topic: str = ""  # a few words the user knows the task by ("CEO deck"), said in every report
    resume: str | None = None
    fork: bool = False
    intro: str = ""  # said once, before the first result ("Continuing your session ...")
    state: State = State.WORKING
    outcome: str = ""
    delivered: bool = True
    last_active: float = 0.0
    last_active_wall: float = 0.0  # seconds since the epoch, comparable with transcript times
    session: AgentSession | None = None
    runner: asyncio.Task[None] | None = None
    # Follow-ups sent while the agent was working: handed to it at its next step if the backend can,
    # otherwise passed on, in order, when its turn ends.
    queued: list[str] = field(default_factory=list)
    # Questions waiting for a yes or no, oldest first; the agent can ask several at once.
    approvals: list[tuple[str, asyncio.Future[bool]]] = field(default_factory=list, repr=False)


class TaskManager:
    def __init__(
        self,
        backend: Backend,
        access_mode: Callable[[], AccessMode],
        *,
        reply_within: float,
        task_timeout: float,
        max_running: int,
        idle_close_seconds: float,
        state_file: Path | None = None,
        clock: Callable[[], float] = time.monotonic,
        wall_clock: Callable[[], float] = time.time,
    ) -> None:
        self._backend = backend
        self._access_mode = access_mode
        self._reply_within = reply_within
        self._task_timeout = task_timeout
        self._max_running = max_running
        self._idle_close = idle_close_seconds
        self._state_file = state_file
        self._clock = clock
        self._wall_clock = wall_clock
        self._tasks: dict[int, Task] = {}
        self._next_id = 1
        self._changed = asyncio.Event()
        self._sweeper: asyncio.Task[None] | None = None
        self._restore()

    def _restore(self) -> None:
        """Tasks from before a restart (a self-update, a reboot) keep their numbers and can be continued."""
        if self._state_file is None or not self._state_file.exists():
            return
        try:
            rows = json.loads(self._state_file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            log.exception("Could not read %s; earlier tasks are not restored", self._state_file)
            return
        now, wall = self._clock(), self._wall_clock()
        for row in rows if isinstance(rows, list) else []:
            try:
                task = Task(
                    id=int(row["id"]),
                    place=str(row["place"]),
                    cwd=Path(row["cwd"]),
                    request=str(row["request"]),
                    started_at=now,
                    topic=str(row.get("topic") or ""),
                    resume=row.get("session_id") or None,
                    state=State.STOPPED if row.get("state") == State.STOPPED else State.DONE,
                    last_active=now,
                    last_active_wall=wall,
                )
            except (KeyError, TypeError, ValueError):
                log.warning("Skipping an unreadable task in %s: %r", self._state_file, row)
                continue
            self._tasks[task.id] = task
        if self._tasks:
            self._next_id = max(self._tasks) + 1
            log.info("Restored %d earlier task(s); a follow-up continues their sessions", len(self._tasks))

    async def start(
        self,
        request: str,
        place: str,
        cwd: Path,
        *,
        resume: str | None = None,
        fork: bool = False,
        intro: str = "",
        topic: str = "",
    ) -> str:
        if sum(t.state in ACTIVE for t in self._tasks.values()) >= self._max_running:
            raise TaskError(f"{self._max_running} tasks are already running. Wait for one to finish or stop one first.")
        if resume is not None and (owner := self.task_holding(resume)) is not None:
            raise TaskError(f"Task {owner.id} is already in that session. Use reply_to_task with task {owner.id}.")
        now = self._clock()
        task = Task(
            id=self._next_id,
            place=place,
            cwd=cwd,
            request=request,
            started_at=now,
            topic=" ".join(topic.split()),
            last_active=now,
            resume=resume,
            fork=fork,
            intro=intro,
        )
        self._next_id += 1
        self._tasks[task.id] = task
        self._forget_old_tasks()
        self._ensure_sweeper()
        log.info("Task %d started in %s: %r", task.id, cwd, request)
        task.runner = asyncio.create_task(self._run(task, request))
        return await self._report_when_settled(task)

    async def reply(self, task_id: int, message: str) -> str:
        task = self._get(task_id)
        if task.state is State.NEEDS_APPROVAL:
            raise TaskError(f"Task {task.id} is waiting for a yes or no. Answer it with approve_task first.")
        if task.state is State.WORKING:
            task.queued.append(message)
            log.info("Task %d follow-up queued for its next step: %r", task.id, message)
            return await self._report_when_settled(task)
        if task.state in ENDED or (task.session is None and task.resume is None):
            raise TaskError(f"Task {task.id} has ended. Start a new task instead.")
        await self._pick_up_outside_changes(task)
        log.info("Task %d follow-up: %r", task.id, message)
        task.request, task.started_at = message, self._clock()
        self._set(task, State.WORKING, "", delivered=True)
        task.runner = asyncio.create_task(self._run(task, message))
        return await self._report_when_settled(task)

    async def approve(self, task_id: int, allow: bool) -> str:
        task = self._get(task_id)
        if not task.approvals:
            raise TaskError(f"Task {task.id} is not waiting for approval.")
        prompt, future = task.approvals.pop(0)
        log.info("Task %d: the user said %s to: %s", task.id, "yes" if allow else "no", prompt)
        future.set_result(allow)
        self._show_next_question(task, delivered=True)
        return await self._report_when_settled(task)

    async def check(self, task_id: int | None = None) -> str:
        if task_id is not None:
            return await self._report_when_settled(self._get(task_id))
        if not self._news() and any(t.state is State.WORKING for t in self._tasks.values()):
            await self._wait_for_change(self._reply_within)
        lines = [self._deliver(t) for t in self._news()]
        working = [self._still_working(t) for t in self._tasks.values() if t.state is State.WORKING]
        if working:
            lines += [*working, KEEP_WAITING]
        return "\n".join(lines) if lines else "No tasks are running and there is nothing new."

    async def stop(self, task_id: int) -> str:
        task = self._get(task_id)
        if task.state in ENDED:
            return f"Task {task.id} had already ended."
        await self._end(task, State.STOPPED)
        log.info("Task %d stopped by the user", task.id)
        return f"Stopped task {task.id}."

    def task_holding(self, session_id: str) -> Task | None:
        """The task that has this agent session open, if any."""
        for task in self._tasks.values():
            if task.state in ENDED:
                continue
            held = task.session.session_id if task.session is not None else None
            if session_id in {held, None if task.fork else task.resume}:
                return task
        return None

    def busy(self) -> bool:
        return any(t.state in ACTIVE for t in self._tasks.values())

    async def close(self) -> None:
        if self._sweeper is not None:
            self._sweeper.cancel()
        for task in list(self._tasks.values()):
            if task.state not in ENDED:
                await self._end(task, State.CLOSED)

    async def close_idle_sessions(self) -> None:
        cutoff = self._clock() - self._idle_close
        for task in list(self._tasks.values()):
            if task.state in {State.DONE, State.FAILED} and task.session is not None and task.last_active <= cutoff:
                log.info("Task %d idle; closing its session", task.id)
                await self._drop_session(task)
                self._save_state()

    async def _run(self, task: Task, text: str) -> None:
        try:
            async with asyncio.timeout(self._task_timeout):
                if task.session is None:
                    task.session = await self._backend.open_session(
                        cwd=task.cwd,
                        mode=self._access_mode(),
                        ask_permission=lambda p: self._ask_user(task, p),
                        resume=task.resume,
                        fork=task.fork,
                        take_messages=lambda: self._take_queued(task),
                    )
                    self._adopt_note(task)
                answer = await task.session.run_turn(text)
                self._adopt_note(task)  # a background session learns it became a copy only once launched
                while task.queued:
                    follow_ups, task.queued = task.queued, []
                    log.info("Task %d: passing on %d queued follow-up(s)", task.id, len(follow_ups))
                    answer = await task.session.run_turn(_follow_up_text(follow_ups))
                    self._adopt_note(task)
            self._set(task, State.DONE, answer)
        except TimeoutError:
            log.warning("Task %d hit the %.0fs limit; stopping it", task.id, self._task_timeout)
            self._release_approval(task)
            minutes = self._task_timeout / 60
            outcome = f"It did not finish within {minutes:.0f} minutes, so I stopped it."
            await self._interrupt_or_drop(task)
            self._set(task, State.FAILED, outcome + _unsent(task))
        except AgentError as error:
            # The process may be gone; a follow-up reopens the conversation from its transcript.
            await self._drop_session(task)
            self._set(task, State.FAILED, str(error) + _unsent(task))
        except Exception:
            log.exception("Task %d failed", task.id)
            await self._drop_session(task)
            self._set(task, State.FAILED, "It failed unexpectedly. Details are in the bridge log." + _unsent(task))

    async def _ask_user(self, task: Task, prompt: str) -> bool:
        future: asyncio.Future[bool] = asyncio.get_running_loop().create_future()
        entry = (prompt, future)
        task.approvals.append(entry)
        log.info("Task %d asks: %s", task.id, prompt)
        if len(task.approvals) == 1:
            self._set(task, State.NEEDS_APPROVAL, prompt)
        try:
            return await future
        finally:
            # The agent can withdraw a question (it cancels the callback); never leave it waiting.
            if entry in task.approvals:
                task.approvals.remove(entry)
                if task.state is State.NEEDS_APPROVAL:
                    self._show_next_question(task, delivered=False)

    def _show_next_question(self, task: Task, *, delivered: bool) -> None:
        if task.approvals:
            self._set(task, State.NEEDS_APPROVAL, task.approvals[0][0])
        else:
            self._set(task, State.WORKING, "", delivered=delivered)

    async def _report_when_settled(self, task: Task) -> str:
        deadline = self._clock() + self._reply_within
        while task.state is State.WORKING:
            remaining = deadline - self._clock()
            if remaining <= 0:
                return f"{self._still_working(task)} {KEEP_WAITING}"
            await self._wait_for_change(remaining)
        return self._deliver(task)

    def _deliver(self, task: Task) -> str:
        task.delivered = True
        label = f"{self._take_intro(task)}{_label(task)}"
        match task.state:
            case State.DONE:
                return f"{label} is done: {task.outcome}"
            case State.NEEDS_APPROVAL:
                return f"{label} needs a yes or no. {task.outcome}. Ask the user, then call approve_task."
            case State.FAILED:
                return f"{label} failed: {task.outcome}"
            case _:
                return f"{label} was stopped."

    def _still_working(self, task: Task) -> str:
        seconds = self._clock() - task.started_at
        spent = f"{seconds / 60:.0f} minutes" if seconds >= 90 else f"{seconds:.0f} seconds"
        return f"{self._take_intro(task)}{_label(task)} is still working, {spent} so far."

    @staticmethod
    def _take_intro(task: Task) -> str:
        intro, task.intro = task.intro, ""
        return f"{intro} " if intro else ""

    @staticmethod
    def _adopt_note(task: Task) -> None:
        """A note from the backend (e.g. it continued a copy) is said once, before the next report."""
        if task.session is not None and task.session.note:
            task.intro, task.fork = task.session.note, True
            task.session.note = ""

    @staticmethod
    def _take_queued(task: Task) -> str | None:
        """Hands the agent, mid-turn, what the user said since; the rest is passed on when the turn ends."""
        if not task.queued:
            return None
        follow_ups, task.queued = task.queued, []
        log.info("Task %d: handed %d follow-up(s) to the agent while it works", task.id, len(follow_ups))
        return _follow_up_text(follow_ups)

    def _news(self) -> list[Task]:
        """Unheard results, plus questions that are still waiting (repeated until answered)."""
        return [
            t
            for t in self._tasks.values()
            if (not t.delivered and t.state is not State.WORKING) or t.state is State.NEEDS_APPROVAL
        ]

    async def _pick_up_outside_changes(self, task: Task) -> None:
        """If the user continued this session elsewhere (their terminal), reopen it from the transcript."""
        session_id = task.session.session_id if task.session is not None else None
        if session_id is None:
            return
        changed = await self._backend.last_active(session_id, task.cwd)
        if changed is not None and changed > task.last_active_wall + OUTSIDE_CHANGE_MARGIN_SECONDS:
            log.info("Task %d: session %s changed outside the bridge; reopening it", task.id, session_id)
            await self._drop_session(task)
            task.resume, task.fork = session_id, False
            task.intro = "You continued this session somewhere else, so I picked up from there."

    def _set(self, task: Task, state: State, outcome: str, *, delivered: bool = False) -> None:
        task.state, task.outcome, task.delivered = state, outcome, delivered
        task.last_active = self._clock()
        task.last_active_wall = self._wall_clock()
        self._save_state()
        self._changed.set()
        self._changed = asyncio.Event()

    def _save_state(self) -> None:
        """What `handsfri sessions` shows: each task and how to continue it in a terminal."""
        if self._state_file is None:
            return
        rows = [
            {
                "id": t.id,
                "place": t.place,
                "topic": t.topic,
                "cwd": str(t.cwd),
                "state": str(t.state),
                "request": t.request,
                "session_id": (t.session.session_id if t.session is not None else None) or t.resume,
            }
            for t in self._tasks.values()
        ]
        try:
            write_private_json(self._state_file, rows)
        except OSError:
            log.exception("Could not write %s", self._state_file)

    async def _wait_for_change(self, timeout: float) -> None:
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(self._changed.wait(), timeout)

    def _get(self, task_id: int) -> Task:
        task = self._tasks.get(task_id)
        if task is None:
            raise TaskError(f"There is no task {task_id}. Call check_tasks to hear the current tasks.")
        return task

    def _release_approval(self, task: Task) -> None:
        """Answer every waiting question with no, so the agent never waits forever."""
        approvals, task.approvals = task.approvals, []
        for _, future in approvals:
            if not future.done():
                future.set_result(False)

    async def _end(self, task: Task, state: State) -> None:
        self._release_approval(task)
        runner = task.runner
        if runner is not None and not runner.done():
            runner.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await runner
        await self._drop_session(task)
        self._set(task, state, "", delivered=True)

    async def _interrupt_or_drop(self, task: Task) -> None:
        if task.session is None:
            return
        try:
            await task.session.interrupt()
        except AgentError:
            await self._drop_session(task)

    async def _drop_session(self, task: Task) -> None:
        """Close the agent process; the conversation stays on disk and can be resumed later."""
        session, task.session = task.session, None
        if session is not None:
            if session.session_id:
                task.resume, task.fork = session.session_id, False
            await session.close()

    def _forget_old_tasks(self) -> None:
        finished = [t for t in self._tasks.values() if t.state in ENDED or (t.delivered and t.session is None)]
        for task in finished[: max(0, len(self._tasks) - MAX_KEPT_TASKS)]:
            del self._tasks[task.id]

    def _ensure_sweeper(self) -> None:
        if self._sweeper is None or self._sweeper.done():
            self._sweeper = asyncio.create_task(self._sweep())

    async def _sweep(self) -> None:
        while True:
            await asyncio.sleep(SWEEP_INTERVAL_SECONDS)
            try:
                await self.close_idle_sessions()
            except Exception:
                log.exception("Closing idle sessions failed")


def _label(task: Task) -> str:
    """How every report names a task, so tasks in the same folder are told apart by their topic."""
    topic = f', "{task.topic}"' if task.topic else ""
    return f"Task {task.id} ({task.place}{topic})"


def _unsent(task: Task) -> str:
    """Empties the queue of a task that failed, naming what never reached the agent so it is not lost silently."""
    unsent, task.queued = task.queued, []
    if not unsent:
        return ""
    log.warning("Task %d failed with %d follow-up(s) not passed on", task.id, len(unsent))
    return " These later messages were not passed on; send them again with reply_to_task: " + " | ".join(unsent)


def _follow_up_text(messages: list[str]) -> str:
    if len(messages) == 1:
        return f"The user added this while you were working:\n{messages[0]}"
    listed = "\n".join(f"- {m}" for m in messages)
    return f"The user added these, in order, while you were working:\n{listed}"
