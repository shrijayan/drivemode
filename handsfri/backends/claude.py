"""Claude Code through the Claude Agent SDK: one SDK client (one Claude Code process) per task."""

from __future__ import annotations

import asyncio
import json
import logging
import re
import time
import warnings
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from typing import Any

from claude_agent_sdk import (
    ClaudeAgentOptions,
    ClaudeSDKClient,
    CLIConnectionError,
    HookMatcher,
    PermissionResultAllow,
    PermissionResultDeny,
    ResultMessage,
    ToolPermissionContext,
    get_session_info,
    get_session_messages,
    list_sessions,
    rename_session,
)

from ..config import AccessMode
from ..session_search import Candidate, rank
from .base import AgentError, AgentSession, AskPermission, SessionInfo, TakeMessages

log = logging.getLogger(__name__)
# Intended: Read, Grep and Glob are free in ask mode; every other tool reaches can_use_tool via the hook.
warnings.filterwarnings("ignore", message=r"can_use_tool will not be invoked for: Read, Grep, Glob\.")

CLEANUP_TIMEOUT_SECONDS = 15
MAX_PROMPT_CHARS = 400
TOO_LONG_TO_ASK = "That is too long to read aloud for the user's approval. Split it into shorter steps, one at a time."
PATH_START = r"(?<![\w.~/\\-])"
PATH_END = r"(?=$|[\s'\"`;|&)<>,:])"
MAX_REPLY_CHARS = 600
MAX_TITLE_CHARS = 60
SEARCHED_SESSIONS = 150
MAX_BLOCK_CHARS = 2000
MAX_SEARCH_CHARS = 200_000
STILL_RUNNING = "is running in the background"
SESSION_TITLE_PREFIX = "voice: "
READ_TOOLS = ["Read", "Grep", "Glob"]
# Free in ask mode: reading, planning and subagents (a subagent's own tool calls are checked too).
FREE_IN_ASK_MODE = frozenset(
    READ_TOOLS + ["LSP", "TodoWrite", "ToolSearch", "TaskCreate", "TaskGet", "TaskList", "TaskUpdate", "Agent", "Task"]
)
# Pop-up tools wait for someone at the screen; questions are asked in the answer text instead.
SCREEN_ONLY_TOOLS = ["AskUserQuestion", "ExitPlanMode"]
# Kept out of reach in the ask and read-only modes. Full access means full access.
SECRET_FILE_RULES = [
    "Read(**/.env)",
    "Read(**/.env.*)",
    "Read(**/.secrets/**)",
    "Read(**/*.pem)",
    "Read(**/*.key)",
    "Read(~/.ssh/**)",
    "Read(~/.aws/**)",
    "Read(~/.azure/**)",
    "Read(~/.kube/**)",
    "Read(~/.docker/**)",
    "Read(~/.gnupg/**)",
    "Read(~/.config/**)",
    "Read(~/.claude/**)",
    "Read(~/.claude.json)",
    "Read(~/Library/**)",
    "Read(~/.netrc)",
    "Read(~/.npmrc)",
    "Read(~/.pypirc)",
    "Read(~/.git-credentials)",
    "Read(~/.*_history)",
]

MODE_NOTES = {
    AccessMode.FULL: "You have full access: you can run commands, edit any file and use the web.",
    AccessMode.ASK: (
        "You can read and search files freely. Commands, edits and web access need the user's yes, "
        "which is asked by voice, so ask only when needed and keep each step clear."
    ),
    AccessMode.READ_ONLY: "You can only read and search files. If a request needs more, say so.",
}

VOICE_INSTRUCTIONS = """\
You are the user's assistant on their own computer, started from a voice assistant. The user is \
hands-free (for example driving) and cannot see the screen. {mode_note} Your final answer is read \
aloud, so:
- Answer in plain spoken English, usually two to four short sentences. Lead with the result.
- If you need a decision or information from the user, end your answer with one short question \
and stop; their reply comes as the next message.
- No markdown, lists, tables or code blocks. Do not read out long paths, URLs or code unless asked.
- To find files or folders by name, search narrowly; on macOS use Spotlight (mdfind -name).
- Delete, overwrite, push, send or make other hard-to-undo changes only when the request clearly asks.
- If you are not sure, say so briefly instead of guessing.
- In a project, check its README, AGENTS.md or CLAUDE.md first if they exist.
"""


def build_options(
    cwd: Path,
    mode: AccessMode,
    model: str | None,
    ask_permission: AskPermission,
    resume: str | None = None,
    fork: bool = False,
    use_claude_settings: bool = True,
) -> ClaudeAgentOptions:
    own_setup = use_claude_settings and mode is not AccessMode.READ_ONLY
    common: dict[str, Any] = {
        "cwd": cwd,
        "model": model,
        "resume": resume,
        "fork_session": fork,
        # Requests are plain text: no @file attachments or slash commands such as /config.
        "verbatim_prompts": True,
        # The owner's own Claude Code setup (settings, MCP servers, CLAUDE.md, skills), or none at all.
        "setting_sources": ["user", "project", "local"] if own_setup else [],
        "strict_mcp_config": not own_setup,
        "env": {} if own_setup else {"CLAUDE_CODE_DISABLE_AUTO_MEMORY": "1"},
        "system_prompt": {
            "type": "preset",
            "preset": "claude_code",
            "append": VOICE_INSTRUCTIONS.format(mode_note=MODE_NOTES[mode]),
        },
        "stderr": lambda line: log.warning("Claude Code stderr: %s", line.rstrip()),
    }
    if mode is AccessMode.FULL:
        return ClaudeAgentOptions(
            tools={"type": "preset", "preset": "claude_code"},
            disallowed_tools=SCREEN_ONLY_TOOLS,
            permission_mode="bypassPermissions",
            **common,
        )
    if mode is AccessMode.READ_ONLY:
        # A bare "Read" allow rule approves reads anywhere; dontAsk denies everything else.
        return ClaudeAgentOptions(
            tools=READ_TOOLS,
            allowed_tools=READ_TOOLS,
            disallowed_tools=SCREEN_ONLY_TOOLS + SECRET_FILE_RULES,
            permission_mode="dontAsk",
            **common,
        )

    async def can_use_tool(name: str, tool_input: dict[str, Any], context: ToolPermissionContext):
        prompt = describe_request(name, tool_input, context, cwd)
        if prompt is None:
            return PermissionResultDeny(message=TOO_LONG_TO_ASK)
        if await ask_permission(prompt):
            return PermissionResultAllow()
        return PermissionResultDeny(message="The user said no. Do not try another way; say what you would need.")

    return ClaudeAgentOptions(
        tools={"type": "preset", "preset": "claude_code"},
        allowed_tools=READ_TOOLS,
        disallowed_tools=SCREEN_ONLY_TOOLS + SECRET_FILE_RULES,
        permission_mode="default",
        can_use_tool=can_use_tool,
        # The owner's own allow rules (or defaultMode) must not skip the voice question.
        hooks={"PreToolUse": [HookMatcher(matcher=None, hooks=[always_ask])]},
        **common,
    )


async def always_ask(hook_input: Any, tool_use_id: str | None, context: Any) -> dict[str, Any]:
    if hook_input.get("tool_name") in FREE_IN_ASK_MODE:
        return {}
    return {"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "ask"}}


def describe_request(
    name: str, tool_input: dict[str, Any], context: ToolPermissionContext, cwd: Path | None = None
) -> str | None:
    """One sentence the user hears before saying yes, or None when it is too long to read out whole.

    Never shortened by cutting: a yes must cover everything that runs.
    """
    if name == "Bash" and isinstance(tool_input.get("command"), str):
        text = f"Claude Code wants to run: {tool_input['command']}"
    elif context.title:
        text = context.title
    elif isinstance(tool_input.get("file_path"), str):
        text = f"Claude Code wants to use {name} on {tool_input['file_path']}"
    else:
        text = f"Claude Code wants to use {name}"
    text = shorten_paths(text, cwd)
    return text if len(text) <= MAX_PROMPT_CHARS else None


def shorten_paths(text: str, cwd: Path | None) -> str:
    """Say paths inside the project as relative and paths in the home folder as ~/..."""
    for folder, inside, itself in [(cwd, "", "this folder"), (Path.home(), "~/", "~")]:
        if folder is None or folder.parent == folder:
            continue
        base = PATH_START + re.escape(str(folder))
        text = re.sub(base + r"[/\\]", inside, text)
        text = re.sub(base + PATH_END, itself, text)
    return text


def describe_usage(result: ResultMessage, turn_cost: float | None) -> str:
    parts = [f"turns={result.num_turns}"]
    if result.model_usage:
        parts.append(", ".join(result.model_usage))
    if turn_cost is not None:
        parts.append(f"${turn_cost:.4f} (session ${result.total_cost_usd:.4f})")
    usage = result.usage or {}
    labels = {
        "input_tokens": "in",
        "output_tokens": "out",
        "cache_read_input_tokens": "cache_read",
        "cache_creation_input_tokens": "cache_write",
    }
    tokens = [f"{label}={usage[key]}" for key, label in labels.items() if usage.get(key) is not None]
    if tokens:
        parts.append("tokens " + " ".join(tokens))
    return "; ".join(parts)


class ClaudeBackend:
    display_name = "Claude Code"

    def __init__(
        self,
        model: str | None = None,
        use_claude_settings: bool = True,
        client_factory: Callable[[ClaudeAgentOptions], Any] = ClaudeSDKClient,
        cleanup_timeout: float = CLEANUP_TIMEOUT_SECONDS,
    ) -> None:
        self._model = model
        self._use_claude_settings = use_claude_settings
        self._client_factory = client_factory
        self._cleanup_timeout = cleanup_timeout

    async def open_session(
        self,
        *,
        cwd: Path,
        mode: AccessMode,
        ask_permission: AskPermission,
        resume: str | None = None,
        fork: bool = False,
        take_messages: TakeMessages | None = None,  # unused: queued messages go in after the turn
    ) -> AgentSession:
        started = time.monotonic()
        options = build_options(cwd, mode, self._model, ask_permission, resume, fork, self._use_claude_settings)
        stderr: list[str] = []
        options.stderr = lambda line: (stderr.append(line), log.warning("Claude Code stderr: %s", line.rstrip()))
        client = self._client_factory(options)
        try:
            await client.connect()
        except Exception:
            if not (resume and not fork and any(STILL_RUNNING in line for line in stderr)):
                raise
            # A `claude --bg` session (or another live one) refuses a second writer: continue a copy.
            log.info("Session %s is still running elsewhere; continuing a copy", resume)
            session = await self.open_session(
                cwd=cwd, mode=mode, ask_permission=ask_permission, resume=resume, fork=True
            )
            session.note = "That session is still running in the background, so I continued a copy of it."
            return session
        how = f"{'forking' if fork else 'resuming'} {resume}" if resume else "new"
        log.info("Started Claude Code in %s (%s mode, %s) in %.1fs", cwd, mode, how, time.monotonic() - started)
        return ClaudeSession(client, self._cleanup_timeout, None if fork else resume, cwd=cwd, name_it=resume is None)

    async def continues_in_place(self, session_id: str) -> bool:
        return False

    async def list_sessions(self, cwd: Path | None, limit: int) -> list[SessionInfo]:
        return await asyncio.to_thread(read_sessions, cwd, limit)

    async def search_sessions(
        self, query: str, near: Path | None, within_days: float | None, limit: int
    ) -> list[SessionInfo]:
        return await asyncio.to_thread(search_sessions, query, near, within_days, limit)

    async def last_active(self, session_id: str, cwd: Path) -> float | None:
        info = await asyncio.to_thread(get_session_info, session_id, str(cwd))
        return info.last_modified / 1000 if info is not None else None


def read_sessions(cwd: Path | None, limit: int) -> list[SessionInfo]:
    return [
        SessionInfo(
            id=info.session_id,
            title=info.custom_title or info.summary or info.first_prompt or "untitled",
            cwd=Path(info.cwd) if info.cwd else None,
            last_active=info.last_modified / 1000,
            last_reply=last_reply(info.session_id, info.cwd),
        )
        for info in list_sessions(directory=str(cwd) if cwd else None, limit=limit)
    ]


_TEXT_CACHE: dict[tuple[str, int], str] = {}


def transcript_text(session_id: str, cwd: str | None, last_modified: int) -> str:
    """Searchable text of a session: requests, replies and tool inputs (commands, file paths).
    Cached per version of the file, so repeated searches only read changed sessions."""
    key = (session_id, last_modified)
    if key in _TEXT_CACHE:
        return _TEXT_CACHE[key]
    parts: list[str] = []
    size = 0
    for message in get_session_messages(session_id, directory=cwd):
        content = message.message.get("content") if isinstance(message.message, dict) else None
        blocks = [{"type": "text", "text": content}] if isinstance(content, str) else content or []
        for block in blocks if isinstance(blocks, list) else []:
            if not isinstance(block, dict):
                continue
            if block.get("type") == "text":
                piece = str(block.get("text") or "")
            elif block.get("type") == "tool_use":
                piece = json.dumps(block.get("input") or {}, ensure_ascii=False)
            else:
                continue
            piece = piece[:MAX_BLOCK_CHARS]
            parts.append(piece)
            size += len(piece)
        if size > MAX_SEARCH_CHARS:
            break
    _TEXT_CACHE[key] = text = "\n".join(parts)
    return text


def search_candidates(limit: int) -> list[Candidate]:
    candidates = []
    for info in list_sessions(limit=limit):
        session = SessionInfo(
            id=info.session_id,
            title=info.custom_title or info.summary or info.first_prompt or "untitled",
            cwd=Path(info.cwd) if info.cwd else None,
            last_active=info.last_modified / 1000,
            last_reply="",
        )
        heading = f"{session.title}\n{info.first_prompt or ''}\n{info.cwd or ''}\n"
        candidates.append(Candidate(session, heading + transcript_text(info.session_id, info.cwd, info.last_modified)))
    return candidates


def search_sessions(query: str, near: Path | None, within_days: float | None, limit: int) -> list[SessionInfo]:
    found = rank(
        search_candidates(SEARCHED_SESSIONS),
        query,
        near=near,
        within_days=within_days,
        demote_prefix=SESSION_TITLE_PREFIX,
        now=time.time(),
        limit=limit,
    )
    return [replace(s, last_reply=last_reply(s.id, str(s.cwd) if s.cwd else None)) for s in found]


def last_reply(session_id: str, cwd: str | None) -> str:
    """The last text the agent wrote in a transcript, shortened from the front."""
    for message in reversed(get_session_messages(session_id, directory=cwd)):
        content = message.message.get("content") if isinstance(message.message, dict) else None
        if message.type != "assistant" or not isinstance(content, list):
            continue
        text = " ".join(
            b["text"].strip() for b in content if isinstance(b, dict) and b.get("type") == "text" and b.get("text")
        ).strip()
        if text:
            return text if len(text) <= MAX_REPLY_CHARS else "…" + text[-(MAX_REPLY_CHARS - 1) :]
    return ""


class ClaudeSession:
    def __init__(
        self,
        client: Any,
        cleanup_timeout: float,
        session_id: str | None = None,
        *,
        cwd: Path | None = None,
        name_it: bool = False,
    ) -> None:
        self.session_id = session_id
        self.note = ""
        self._client = client
        self._cleanup_timeout = cleanup_timeout
        self._cwd = cwd
        self._name_it = name_it  # title a new session "voice: ..." so it stands out in claude --resume
        self._turn_open = False  # a message was sent but its result was not read yet
        self._session_cost = 0.0

    async def run_turn(self, text: str) -> str:
        started = time.monotonic()
        try:
            await self._client.query(text)
            self._turn_open = True
            result = await self._receive_result()
        except CLIConnectionError:
            log.exception("Claude Code stopped running")
            raise AgentError("Claude Code stopped running. Start a new task.") from None
        if self._name_it and self.session_id:
            self._name_it = False
            await self._rename(f"{SESSION_TITLE_PREFIX}{' '.join(text.split())[:MAX_TITLE_CHARS]}")
        return self._answer_from(result, started)

    async def _rename(self, title: str) -> None:
        try:
            await asyncio.to_thread(rename_session, self.session_id, title, str(self._cwd) if self._cwd else None)
        except (OSError, ValueError):
            log.exception("Could not name session %s", self.session_id)

    async def interrupt(self) -> None:
        """Interrupt the open turn and read its result, so it is not taken as the next answer."""
        if not self._turn_open:
            return
        try:
            # Drain while interrupting: a full SDK message buffer would block the interrupt's reply.
            async with asyncio.timeout(self._cleanup_timeout), asyncio.TaskGroup() as group:
                drain = group.create_task(self._receive_result())
                group.create_task(self._client.interrupt())
            result = drain.result()
            log.info("Stopped an unfinished turn (%s)", describe_usage(result, self._cost_of(result)))
        except Exception:
            log.exception("Could not stop the unfinished turn")
            raise AgentError("Claude Code could not be stopped cleanly. Start a new task.") from None

    async def close(self) -> None:
        try:
            await self._client.disconnect()
        except Exception:
            log.exception("Error while closing a Claude Code session")

    async def _receive_result(self) -> ResultMessage:
        async for message in self._client.receive_response():
            if isinstance(message, ResultMessage):
                self._turn_open = False
                self.session_id = message.session_id or self.session_id
                return message
        raise AgentError("Claude Code stopped before it finished.")

    def _answer_from(self, result: ResultMessage, started: float) -> str:
        elapsed = time.monotonic() - started
        usage = describe_usage(result, self._cost_of(result))
        for denial in result.permission_denials or []:
            log.warning("Blocked tool call: %s %s", denial.get("tool_name"), denial.get("tool_input"))
        if result.is_error:
            reason = result.terminal_reason or result.subtype
            if result.api_error_status:
                reason = f"{reason}, HTTP {result.api_error_status}"
            log.error(
                "Claude Code returned an error after %.1fs: %s; errors=%s (%s)", elapsed, reason, result.errors, usage
            )
            raise AgentError(f"Claude Code could not finish ({reason}). Details are in the bridge log.")
        answer = (result.result or "").strip()
        if not answer:
            raise AgentError("Claude Code finished without an answer.")
        log.info("Answered in %.1fs (%s)", elapsed, usage)
        return answer

    def _cost_of(self, result: ResultMessage) -> float | None:
        """This turn's cost. total_cost_usd is cumulative for the session."""
        if result.total_cost_usd is None:
            return None
        cost = result.total_cost_usd - self._session_cost
        self._session_cost = result.total_cost_usd
        return cost
