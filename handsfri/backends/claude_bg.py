"""Claude Code as real background sessions (`claude --bg`): exactly what the owner runs in a terminal.

Each task is a background session with the owner's own `claude`, settings, MCP servers and skills.
It shows in `claude agents`, can be joined live with `claude attach <id>`, and in `/resume` later.
Claude Code hooks report back to the bridge: PreToolUse asks for the spoken yes or no, Stop hands
over the final answer. A follow-up stops the idle session and wakes it with the next message.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import shlex
import shutil
import sys
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

from claude_agent_sdk import ToolPermissionContext

from ..config import AccessMode
from .base import AgentError, AgentSession, AskPermission, Backend, SessionInfo, TakeMessages
from .claude import (
    FREE_IN_ASK_MODE,
    MAX_TITLE_CHARS,
    MODE_NOTES,
    READ_TOOLS,
    SCREEN_ONLY_TOOLS,
    SECRET_FILE_RULES,
    SESSION_TITLE_PREFIX,
    TOO_LONG_TO_ASK,
    VOICE_INSTRUCTIONS,
    describe_request,
)

log = logging.getLogger(__name__)

Runner = Callable[[list[str], Path], Awaitable[tuple[int, str]]]

LAUNCHED_RE = re.compile(r"backgrounded · ([0-9a-f]{8})")
COPY_RE = re.compile(r"started a copy (?:of that conversation )?as ([0-9a-f]{8})")
COPY_NOTE = "Claude Code could not continue that session itself, so I continued a copy of it."
NOT_TRUSTED = "Workspace not trusted"
REGISTRATION_WAIT_SECONDS = 15
WATCH_INTERVAL_SECONDS = 10
FINISHED_STATES = {"done", "stopped"}  # `claude agents` states of a session whose turn is over
PERMISSION_MODES = {AccessMode.FULL: "bypassPermissions", AccessMode.ASK: "default", AccessMode.READ_ONLY: "default"}


async def run_claude(args: list[str], cwd: Path) -> tuple[int, str]:
    process = await asyncio.create_subprocess_exec(
        *args, cwd=cwd, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT
    )
    output, _ = await process.communicate()
    return process.returncode or 0, output.decode("utf-8", "replace")


def hook_command(folder: Path) -> str:
    """How Claude Code calls back into this install of the bridge (its settings folder named explicitly,
    since background sessions may not inherit the bridge's environment)."""
    return f"{shlex.quote(sys.executable)} -m handsfri hook --home {shlex.quote(str(folder))}"


def claude_jobs_dir() -> Path:
    """Where Claude Code keeps each background session's state, including the flags it was started with."""
    return Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude") / "jobs"


def spoken_text(text: str) -> str:
    """Request text stays plain text: no /slash commands and no @file attachments."""
    text = text.replace("@", "＠")
    return f"Voice request: {text}" if text.startswith("/") else text


def is_trusted(cwd: Path, config_file: Path | None = None) -> bool:
    """Claude Code starts background sessions only in folders it trusts.

    A plain folder inherits trust from a parent; a git repository must be trusted itself (its root or a
    folder inside it), as seen with `claude --bg`.
    """
    path = config_file or Path(os.environ.get("CLAUDE_CONFIG_DIR", Path.home())) / ".claude.json"
    try:
        projects = json.loads(path.read_text(encoding="utf-8")).get("projects", {})
    except (OSError, ValueError):
        return True  # cannot tell; the launch itself reports an untrusted folder
    folder = cwd.resolve()
    chain = [folder, *folder.parents]
    repo = next((p for p in chain if (p / ".git").exists()), None)
    if repo is not None:
        chain = chain[: chain.index(repo) + 1]
    return any(projects.get(str(p), {}).get("hasTrustDialogAccepted") for p in chain)


class BackgroundBackend:
    display_name = "Claude Code"

    def __init__(
        self,
        *,
        claude: str,
        fallback: Backend,
        hook: str,
        model: str | None = None,
        hook_timeout: float = 1800,
        runner: Runner = run_claude,
        trusted: Callable[[Path], bool] = is_trusted,
        jobs_dir: Path | None = None,
    ) -> None:
        self._claude = claude
        self._fallback = fallback
        self._model = model
        self._hook_timeout = hook_timeout
        self._runner = runner
        self._hook = hook
        self._trusted = trusted
        self._jobs = jobs_dir or claude_jobs_dir()
        self._sessions: dict[str, BackgroundSession] = {}
        self._registered = asyncio.Event()
        self.launches = 0  # `claude --bg` calls that have not printed their session ID yet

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
        if not self._trusted(cwd):
            log.info("%s is not a trusted Claude Code folder; using a hidden SDK session", cwd)
            session = await self._fallback.open_session(
                cwd=cwd, mode=mode, ask_permission=ask_permission, resume=resume, fork=fork, take_messages=take_messages
            )
            session.note = (
                "Claude Code has not been opened in that folder yet, so this runs as a session you "
                "won't see in claude agents."
            )
            return session
        return BackgroundSession(
            self,
            cwd=cwd,
            mode=mode,
            ask_permission=ask_permission,
            resume=resume,
            fork=fork,
            take_messages=take_messages,
        )

    def own_session_state(self, session_id: str) -> str | None:
        """The state ('working', 'done', ...) of a background session this bridge started, else None.

        Claude Code saves each background session's start flags; ours carry this bridge's hook command.
        """
        path = self._jobs / session_id[:8] / "state.json"
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        if not isinstance(data, dict) or data.get("sessionId") != session_id:
            return None
        hook = json.dumps(self._hook)[1:-1]  # as it appears inside the --settings JSON
        if not any(isinstance(flag, str) and hook in flag for flag in data.get("respawnFlags") or []):
            return None
        return str(data.get("state") or "")

    async def continues_in_place(self, session_id: str) -> bool:
        state = self.own_session_state(session_id)
        return state is not None and state != "working"

    async def list_sessions(self, cwd: Path | None, limit: int) -> list[SessionInfo]:
        return await self._fallback.list_sessions(cwd, limit)

    async def search_sessions(
        self, query: str, near: Path | None, within_days: float | None, limit: int
    ) -> list[SessionInfo]:
        return await self._fallback.search_sessions(query, near, within_days, limit)

    async def last_active(self, session_id: str, cwd: Path) -> float | None:
        return await self._fallback.last_active(session_id, cwd)

    async def handle_hook(self, event: dict[str, Any]) -> dict[str, Any]:
        """Called by the bridge's /hooks endpoint for every hook Claude Code runs."""
        session = await self._session_for(str(event.get("session_id") or ""))
        if session is None:
            return {}  # the owner's own use of the session (e.g. after claude attach)
        return await session.on_hook(event)

    def register(self, short_id: str, session: BackgroundSession) -> None:
        self._sessions[short_id] = session
        self._registered.set()
        self._registered = asyncio.Event()

    def unregister(self, short_id: str) -> None:
        self._sessions.pop(short_id, None)

    async def _session_for(self, session_id: str) -> BackgroundSession | None:
        short = session_id[:8]
        loop = asyncio.get_running_loop()
        deadline = loop.time() + REGISTRATION_WAIT_SECONDS
        while short not in self._sessions:
            # The first hook can arrive before `claude --bg` has printed the session's ID.
            if self.launches == 0:
                return None
            remaining = deadline - loop.time()
            if remaining <= 0:
                return None
            try:
                await asyncio.wait_for(self._registered.wait(), remaining)
            except TimeoutError:
                return None
        return self._sessions[short]

    def settings(self, mode: AccessMode) -> str:
        hook = [{"type": "command", "command": self._hook, "timeout": int(self._hook_timeout)}]
        data: dict[str, Any] = {"hooks": {"PreToolUse": [{"matcher": "*", "hooks": hook}], "Stop": [{"hooks": hook}]}}
        if mode is not AccessMode.FULL:
            data["permissions"] = {"deny": SECRET_FILE_RULES}
        return json.dumps(data)

    def launch_args(self, mode: AccessMode, title: str, text: str, resume: str | None, fork: bool) -> list[str]:
        args = [self._claude, "--bg"]
        if not resume:  # a resumed session keeps the name the owner knows it by
            args += ["--name", title]
        args += ["--permission-mode", PERMISSION_MODES[mode]]
        if mode is AccessMode.FULL:
            args.append("--allow-dangerously-skip-permissions")
        args += ["--settings", self.settings(mode), "--disallowedTools", ",".join(SCREEN_ONLY_TOOLS)]
        args += ["--append-system-prompt", VOICE_INSTRUCTIONS.format(mode_note=MODE_NOTES[mode])]
        if self._model:
            args += ["--model", self._model]
        if resume:
            args += ["--resume", resume] + (["--fork-session"] if fork else [])
        return [*args, text]


class BackgroundSession:
    def __init__(
        self,
        backend: BackgroundBackend,
        *,
        cwd: Path,
        mode: AccessMode,
        ask_permission: AskPermission,
        resume: str | None,
        fork: bool,
        take_messages: TakeMessages | None = None,
    ) -> None:
        self.session_id: str | None = None if fork else resume
        self.note = ""
        self._backend = backend
        self._cwd = cwd
        self._mode = mode
        self._ask = ask_permission
        self._resume = resume
        self._fork = fork
        self._take_messages = take_messages
        self._short: str | None = None
        self._answer: asyncio.Future[str] | None = None

    async def run_turn(self, text: str) -> str:
        text = spoken_text(text)
        self._answer = asyncio.get_running_loop().create_future()
        if (
            self._short is None
            and self._resume
            and self._backend.own_session_state(self._resume) not in {None, "working"}
        ):
            # One of ours, idle: it keeps its saved options and hooks, so it is continued itself, like a follow-up.
            await self._backend._runner([self._backend._claude, "stop", self._resume[:8]], self._cwd)
            self.session_id, self._fork = self._resume, False
            await self._resume_without_flags(self._resume, text)
        elif self._short is None:
            title = SESSION_TITLE_PREFIX + " ".join(text.split())[:MAX_TITLE_CHARS]
            await self._launch(self._backend.launch_args(self._mode, title, text, self._resume, self._fork))
        else:
            # An idle background session must be stopped first, or Claude Code starts a copy.
            await self._backend._runner([self._backend._claude, "stop", self._short], self._cwd)
            await self._resume_without_flags(self.session_id or self._short, text)
        watcher = asyncio.create_task(self._watch())
        try:
            return await self._answer
        finally:
            watcher.cancel()

    async def interrupt(self) -> None:
        if self._short is not None:
            await self._backend._runner([self._backend._claude, "stop", self._short], self._cwd)
        if self._answer is not None and not self._answer.done():
            self._answer.cancel()

    async def close(self) -> None:
        """Stop the process; the conversation stays (claude --resume, claude attach)."""
        if self._short is not None:
            await self._backend._runner([self._backend._claude, "stop", self._short], self._cwd)
            self._backend.unregister(self._short)

    async def on_hook(self, event: dict[str, Any]) -> dict[str, Any]:
        self.session_id = str(event.get("session_id") or self.session_id)
        kind = event.get("hook_event_name")
        if kind == "Stop":
            answer = str(event.get("last_assistant_message") or "").strip()
            if self._answer is not None and not self._answer.done():
                if answer:
                    self._answer.set_result(answer)
                else:
                    self._answer.set_exception(AgentError("Claude Code finished without an answer."))
            return {}
        if kind != "PreToolUse":
            return {}
        verdict = await self._decide(str(event.get("tool_name")), event.get("tool_input") or {})
        # A subagent's tool call (agent_id set) would hand the user's words to the subagent, not the main agent.
        news = self._take_messages() if self._take_messages is not None and not event.get("agent_id") else None
        return _decision(verdict, news)

    async def _decide(self, tool: str, tool_input: dict[str, Any]) -> tuple[bool, str]:
        if self._mode is AccessMode.FULL or tool in FREE_IN_ASK_MODE:
            return True, ""
        if self._mode is AccessMode.READ_ONLY:
            return tool in READ_TOOLS, "Read-only mode: only reading and searching files is allowed."
        prompt = describe_request(tool, tool_input, ToolPermissionContext(), self._cwd)
        if prompt is None:
            return False, TOO_LONG_TO_ASK
        allowed = await self._ask(prompt)
        return allowed, "" if allowed else "The user said no. Do not try another way; say what you would need."

    async def _resume_without_flags(self, session_id: str, text: str) -> None:
        """Wake a session with its own saved options, the bridge's hooks among them.

        If Claude Code starts a copy instead (seen live: the copy kept none of the hooks, so its answer never
        came back), that copy is stopped and the session is continued with the bridge's flags.
        """
        expected = session_id[:8]
        await self._launch([self._backend._claude, "--bg", "--resume", session_id, text])
        if self._short == expected:
            return
        log.warning("Resuming %s started %s without the bridge's hooks; continuing with them", expected, self._short)
        await self._backend._runner([self._backend._claude, "stop", str(self._short)], self._cwd)
        await self._launch(self._backend.launch_args(self._mode, "", text, session_id, False))
        self.note = COPY_NOTE

    async def _launch(self, args: list[str]) -> None:
        self._backend.launches += 1
        try:
            code, output = await self._backend._runner(args, self._cwd)
        finally:
            self._backend.launches -= 1
        copy = COPY_RE.search(output)
        launched = LAUNCHED_RE.search(output)
        if code != 0 or launched is None:
            log.error("claude --bg failed (%d): %s", code, output.strip()[-500:])
            if NOT_TRUSTED in output:
                raise AgentError("Claude Code does not trust that folder yet. Open it once with claude in a terminal.")
            raise AgentError("Claude Code could not start. Details are in the bridge log.")
        new_short = launched.group(1)
        if copy and self._short is None and self._resume:
            self.note = COPY_NOTE
        if self._short and self._short != new_short:
            self._backend.unregister(self._short)
        self._short = new_short
        self._backend.register(new_short, self)
        log.info("Background session %s running in %s (claude attach %s)", new_short, self._cwd, new_short)

    async def _watch(self) -> None:
        """If the session fails, or ends without its Stop hook reaching the bridge, fail the turn instead of
        saying "still working" forever. A finished state gets one more check, for a Stop hook still on its way."""
        finished_checks = 0
        while True:
            await asyncio.sleep(WATCH_INTERVAL_SECONDS)
            state = await self._state()
            if self._answer is None or self._answer.done():
                return
            if state == "failed":
                error = f"Claude Code stopped with an error. See: claude logs {self._short}"
            else:
                finished_checks = finished_checks + 1 if state in FINISHED_STATES else 0
                if finished_checks < 2:
                    continue
                error = f"Claude Code finished, but its answer never reached me. See: claude logs {self._short}"
            log.warning("Session %s: %s", self._short, error)
            self._answer.set_exception(AgentError(error))
            return

    async def _state(self) -> str | None:
        code, output = await self._backend._runner([self._backend._claude, "agents", "--json", "--all"], self._cwd)
        if code != 0:
            return None
        try:
            rows = json.loads(output)
        except ValueError:
            return None
        row = next((r for r in rows if r.get("id") == self._short), None)
        return row.get("state") if row else None


def _decision(verdict: tuple[bool, str], news: str | None = None) -> dict[str, Any]:
    allowed, reason = verdict
    output: dict[str, Any] = {"hookEventName": "PreToolUse", "permissionDecision": "allow" if allowed else "deny"}
    if reason:
        output["permissionDecisionReason"] = reason
    if news:
        output["additionalContext"] = news  # reaches the agent before its next step
    return {"hookSpecificOutput": output}


def find_claude() -> str | None:
    return shutil.which("claude")
