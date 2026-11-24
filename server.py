"""MCP server that lets a remote Claude client (claude.ai) ask questions about a local codebase.

Every question goes to ONE long-lived, read-only Claude Code session (Claude Agent SDK),
so follow-up questions keep their context. The MCP endpoint (Streamable HTTP) listens on
127.0.0.1 and answers only at /mcp/<SECRET_TOKEN>; every other path gets a 404.
"""

from __future__ import annotations

import asyncio
import hmac
import logging
import os
import re
import time
from collections.abc import AsyncIterator, Callable, Coroutine, Mapping
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated, Any

import uvicorn
from claude_agent_sdk import (
    ClaudeAgentOptions,
    ClaudeSDKClient,
    CLIConnectionError,
    ResultMessage,
    SystemMessage,
)
from dotenv import load_dotenv
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations
from pydantic import Field
from starlette.responses import PlainTextResponse
from starlette.types import ASGIApp, Receive, Scope, Send

log = logging.getLogger("ask_claude_code")

HOST = "127.0.0.1"
DEFAULT_PORT = 8765
INNER_MCP_PATH = "/mcp"
QUESTION_TIMEOUT_SECONDS = 120
CLEANUP_TIMEOUT_SECONDS = 15
MAX_QUESTION_CHARS = 4000
TOKEN_RE = re.compile(r"[A-Za-z0-9_-]{32,}")
# Path parts that may appear in the log for rejected requests; anything else is shown as its length.
LOGGABLE_PATH_PARTS = frozenset(
    {
        "",
        "mcp",
        "sse",
        "messages",
        ".well-known",
        "oauth-protected-resource",
        "oauth-authorization-server",
        "openid-configuration",
        "register",
        "authorize",
        "token",
        "favicon.ico",
        "robots.txt",
    }
)

# The only tools the session has. With permission_mode="dontAsk", Claude Code denies any
# read outside PROJECT_DIR (symlinks included) instead of asking, so reads stay in the project.
READ_ONLY_TOOLS = ["Read", "Grep", "Glob"]
# Already absent because of READ_ONLY_TOOLS; denied explicitly as a second lock.
BLOCKED_TOOLS = [
    "Bash",
    "Edit",
    "Write",
    "NotebookEdit",
    "WebFetch",
    "WebSearch",
    "Task",
    "Workflow",
    "Skill",
    "SendMessage",
    "RemoteTrigger",
    "CronCreate",
    "CronDelete",
    "ScheduleWakeup",
    "Monitor",
    "EnterWorktree",
    "ExitWorktree",
    "TaskStop",
]
SECRET_FILE_RULES = [
    "Read(**/.env)",
    "Read(**/.env.*)",
    "Read(**/.secrets/**)",
    "Read(**/*.pem)",
    "Read(**/*.key)",
    # Secret stores in the home folder; they matter when PROJECT_DIR is ~ or /.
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

VOICE_INSTRUCTIONS = """\
You answer questions about the codebase in the current working directory. Your answers are \
read aloud in a voice chat, so:
- Answer in plain spoken English, usually two to four short sentences. Lead with the answer.
- No markdown, lists, tables or code blocks. Name a file or function only when it helps, and \
say it naturally.
- Do not read out long paths, line numbers, URLs or code unless asked.
- You can only read and search files. If a question needs running or changing something, say so.
- Search narrowly, inside the folder the question is about. Searching the whole working directory \
can be very slow.
- If you are not sure, say so briefly instead of guessing.
- For orientation, check the README, AGENTS.md or CLAUDE.md first if they exist.
"""

SERVER_INSTRUCTIONS = (
    "Use ask_claude_code for any question about the user's local code and files. It runs Claude Code "
    "on the user's computer with read-only access to one folder and remembers earlier questions. "
    "Call reset_session when the user switches to an unrelated topic."
)

FRESH_SESSION_NOTICE = (
    "Note: the previous Claude Code session had ended, so this answer comes from a new session "
    "that does not remember earlier questions. "
)


class ConfigError(Exception):
    """Missing or invalid configuration."""


@dataclass(frozen=True)
class Config:
    project_dir: Path
    secret_token: str
    port: int


def load_config(env: Mapping[str, str] = os.environ) -> Config:
    """Read and validate PROJECT_DIR, SECRET_TOKEN and PORT."""
    project_raw = env.get("PROJECT_DIR", "").strip()
    if not project_raw:
        raise ConfigError("PROJECT_DIR is not set.")
    project_dir = Path(project_raw).expanduser().resolve()
    if not project_dir.is_dir():
        raise ConfigError(f"PROJECT_DIR is not a directory: {project_dir}")

    token = env.get("SECRET_TOKEN", "")
    if not TOKEN_RE.fullmatch(token):
        raise ConfigError(
            "SECRET_TOKEN must be at least 32 characters of A-Z, a-z, 0-9, '_' or '-'. Generate one with: "
            "python3 -c 'import secrets; print(secrets.token_urlsafe(32))'"
        )

    port_raw = env.get("PORT", str(DEFAULT_PORT)).strip()
    if not port_raw.isdigit() or not 1 <= int(port_raw) <= 65535:
        raise ConfigError(f"PORT must be a number from 1 to 65535, got {port_raw!r}.")
    return Config(project_dir=project_dir, secret_token=token, port=int(port_raw))


def build_options(project_dir: Path) -> ClaudeAgentOptions:
    """Options for a read-only Claude Code session confined to project_dir."""
    return ClaudeAgentOptions(
        cwd=project_dir,
        tools=READ_ONLY_TOOLS,
        permission_mode="dontAsk",
        disallowed_tools=BLOCKED_TOOLS + SECRET_FILE_RULES,
        # Questions are plain text: no @file mentions (they skip the project boundary), no slash commands.
        verbatim_prompts=True,
        # Ignore ~/.claude and project settings (hooks, permission rules, plugins, MCP servers).
        setting_sources=[],
        strict_mcp_config=True,
        # Blank SECRET_TOKEN so Claude Code's own environment never holds it.
        env={"CLAUDE_CODE_DISABLE_AUTO_MEMORY": "1", "SECRET_TOKEN": ""},
        system_prompt={"type": "preset", "preset": "claude_code", "append": VOICE_INSTRUCTIONS},
        stderr=lambda line: log.warning("Claude Code stderr: %s", line.rstrip()),
    )


def check_session_is_read_only(init_data: dict[str, Any]) -> None:
    """Refuse a session that offers more than the read-only tools or any MCP server."""
    tools = sorted(init_data.get("tools") or [])
    servers = init_data.get("mcp_servers") or []
    if not set(tools) <= set(READ_ONLY_TOOLS) or servers:
        raise RuntimeError(f"Refusing an unsafe Claude Code session: tools={tools}, mcp_servers={servers}")


def describe_usage(result: ResultMessage, turn_cost: float | None) -> str:
    """One-line summary of turns, models, cost and tokens, for the log."""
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


class ClaudeSession:
    """One long-lived Claude Code session shared by every MCP call, one question at a time."""

    def __init__(
        self,
        options: ClaudeAgentOptions,
        client_factory: Callable[[ClaudeAgentOptions], Any] = ClaudeSDKClient,
        timeout: float = QUESTION_TIMEOUT_SECONDS,
        cleanup_timeout: float = CLEANUP_TIMEOUT_SECONDS,
    ) -> None:
        self._options = options
        self._client_factory = client_factory
        self._timeout = timeout
        self._cleanup_timeout = cleanup_timeout
        self._lock = asyncio.Lock()
        self._client: Any = None
        self._turn_open = False  # a question was sent but its result was not read yet
        self._context_lost = False  # a session was replaced and the caller was not told yet
        self._session_cost = 0.0
        self._background: set[asyncio.Task[None]] = set()

    async def ask(self, question: str) -> str:
        async with self._lock:
            started = time.monotonic()
            log.info("Question: %r", question)
            try:
                async with asyncio.timeout(self._timeout):
                    await self._send(question)
                    result = await self._receive_result()
            except TimeoutError:
                log.warning("No answer after %.0fs; stopping the turn", time.monotonic() - started)
                await self._stop_turn()
                raise ToolError(
                    f"Claude Code did not answer within {self._timeout:.0f} seconds, so I stopped it. "
                    "Try a narrower question."
                ) from None
            except asyncio.CancelledError:
                if self._turn_open:
                    self._run_in_background(self._stop_turn_after_cancel())
                raise
            except Exception:
                log.exception("Claude Code session failed after %.1fs; resetting it", time.monotonic() - started)
                await self._discard(context_lost=False)
                raise ToolError(
                    "The Claude Code session failed and has been reset, so earlier context is lost. "
                    "Please ask again. Details are in the server log."
                ) from None
            answer = self._answer_from(result, started)
            notice = FRESH_SESSION_NOTICE if self._context_lost else ""
            self._context_lost = False
            return notice + answer

    async def reset(self) -> str:
        async with self._lock:
            await self._discard(context_lost=False)
            try:
                await self._connect()
            except Exception:
                log.exception("Could not start a new Claude Code session")
                raise ToolError("Could not start a new Claude Code session. Details are in the server log.") from None
        log.info("Session reset by the client")
        return "Started a fresh Claude Code session. Earlier questions are forgotten."

    async def close(self) -> None:
        for task in self._background:
            task.cancel()
        await self._discard(context_lost=False)

    async def _send(self, question: str) -> None:
        """Send the question, first stopping an abandoned turn and replacing a dead session."""
        if self._turn_open:
            await self._stop_turn()
        if self._client is None:
            await self._connect()
        try:
            await self._client.query(question)
        except CLIConnectionError:
            log.warning("The Claude Code session had ended; starting a new one")
            await self._discard(context_lost=True)
            await self._connect()
            await self._client.query(question)
        self._turn_open = True

    async def _receive_result(self) -> ResultMessage:
        async for message in self._client.receive_response():
            if isinstance(message, SystemMessage) and message.subtype == "init":
                check_session_is_read_only(message.data)
            elif isinstance(message, ResultMessage):
                self._turn_open = False
                return message
        raise RuntimeError("Claude Code stopped before it finished answering")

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
                "Claude Code returned an error after %.1fs: %s; errors=%s; result=%r (%s)",
                elapsed,
                reason,
                result.errors,
                result.result,
                usage,
            )
            raise ToolError(f"Claude Code could not answer ({reason}). Details are in the server log.")
        answer = (result.result or "").strip()
        if not answer:
            raise ToolError("Claude Code finished without an answer. Please rephrase the question.")
        log.info("Answered in %.1fs (%s)", elapsed, usage)
        return answer

    def _cost_of(self, result: ResultMessage) -> float | None:
        """This turn's cost. total_cost_usd is cumulative for the session."""
        if result.total_cost_usd is None:
            return None
        cost = result.total_cost_usd - self._session_cost
        self._session_cost = result.total_cost_usd
        return cost

    async def _stop_turn(self) -> None:
        """Interrupt the open turn and read its result, so it is not taken as the next answer."""
        if self._client is None or not self._turn_open:
            return
        try:
            # Drain while interrupting: a full SDK message buffer would block the interrupt's reply.
            async with asyncio.timeout(self._cleanup_timeout), asyncio.TaskGroup() as group:
                drain = group.create_task(self._receive_result())
                group.create_task(self._client.interrupt())
            result = drain.result()
            log.info("Stopped the unfinished turn (%s)", describe_usage(result, self._cost_of(result)))
        except Exception:
            log.exception("Could not stop the unfinished turn; resetting the session")
            await self._discard(context_lost=True)

    async def _stop_turn_after_cancel(self) -> None:
        async with self._lock:
            if self._turn_open:
                log.info("The caller went away; stopping the unfinished turn")
                await self._stop_turn()

    def _run_in_background(self, coro: Coroutine[Any, Any, None]) -> None:
        task = asyncio.create_task(coro)
        self._background.add(task)
        task.add_done_callback(self._background.discard)

    async def _connect(self) -> None:
        client = self._client_factory(self._options)
        await client.connect()
        self._client = client
        self._turn_open = False
        self._session_cost = 0.0
        log.info("Started a Claude Code session in %s", self._options.cwd)

    async def _discard(self, *, context_lost: bool) -> None:
        """Close the session. context_lost=True: the next answer must say that earlier context is gone."""
        client, self._client = self._client, None
        self._turn_open = False
        if client is None:
            return
        self._context_lost = context_lost
        try:
            await client.disconnect()
        except Exception:
            log.exception("Error while closing the old Claude Code session")


def validate_question(question: str) -> str:
    question = question.strip()
    if not question:
        raise ToolError("The question is empty.")
    if len(question) > MAX_QUESTION_CHARS:
        raise ToolError(f"The question is longer than {MAX_QUESTION_CHARS} characters. Please shorten it.")
    return question


def build_server(session: ClaudeSession) -> MCPServer:
    """The MCP server with its two tools. Closes the Claude session on shutdown."""

    @asynccontextmanager
    async def lifespan(_: MCPServer) -> AsyncIterator[None]:
        try:
            yield
        finally:
            await session.close()

    server = MCPServer(name="ask-claude-code", instructions=SERVER_INSTRUCTIONS, lifespan=lifespan)

    @server.tool(annotations=ToolAnnotations(read_only_hint=True, open_world_hint=False))
    async def ask_claude_code(
        question: Annotated[str, Field(description="A clear, self-contained question about the codebase.")],
    ) -> str:
        """Ask Claude Code, running on the user's computer, a question about their local codebase.

        It can read and search the project's files (read-only) and remembers earlier questions,
        so follow-ups can refer to them. Returns a short, conversational answer meant to be read
        aloud. Can take up to two minutes.
        """
        return await session.ask(validate_question(question))

    @server.tool(
        annotations=ToolAnnotations(
            read_only_hint=False, destructive_hint=False, idempotent_hint=True, open_world_hint=False
        )
    )
    async def reset_session() -> str:
        """Start a fresh Claude Code session that forgets earlier questions.

        Use it when the user switches to an unrelated topic or the session has grown large.
        """
        return await session.reset()

    return server


def redact_path(path: str) -> str:
    """Keep known path words; replace any other part (it could hold most of the token) by its length."""
    return "/".join(part if part in LOGGABLE_PATH_PARTS else f"<{len(part)} chars>" for part in path.split("/"))


class SecretPathGuard:
    """ASGI wrapper: only the secret path reaches the MCP app (rewritten to /mcp); all else is 404."""

    def __init__(self, app: ASGIApp, secret_path: str) -> None:
        self._app = app
        self._secret_path = secret_path.encode()

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "lifespan":
            await self._app(scope, receive, send)
            return
        path = scope.get("path", "")
        if scope["type"] == "http" and hmac.compare_digest(path.encode("utf-8", "replace"), self._secret_path):
            inner_scope = {**scope, "path": INNER_MCP_PATH, "raw_path": INNER_MCP_PATH.encode()}
            await self._app(inner_scope, receive, send)
            return
        log.warning("Rejected %s %s: not the secret path", scope.get("method", scope["type"]), redact_path(path))
        if scope["type"] == "http":
            await PlainTextResponse("Not Found", status_code=404)(scope, receive, send)
        else:
            await send({"type": "websocket.close", "code": 1008})


def build_app(secret_token: str, session: ClaudeSession) -> ASGIApp:
    # host=127.0.0.1 turns on the SDK's DNS-rebinding check: the Host header must be localhost:<port>.
    mcp_app = build_server(session).streamable_http_app(streamable_http_path=INNER_MCP_PATH, host=HOST)
    return SecretPathGuard(mcp_app, secret_path=f"/mcp/{secret_token}")


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    load_dotenv(Path(__file__).with_name(".env"))
    try:
        config = load_config()
    except ConfigError as error:
        raise SystemExit(f"Configuration error: {error}") from None
    app = build_app(config.secret_token, ClaudeSession(build_options(config.project_dir)))
    log.info("Serving %s at http://%s:%d/mcp/<SECRET_TOKEN>", config.project_dir, HOST, config.port)
    home = Path.home().resolve()
    if config.project_dir == home or config.project_dir in home.parents:
        log.warning(
            "PROJECT_DIR is %s: anyone with the URL can read everything under it except SECRET_FILE_RULES.",
            config.project_dir,
        )
    # access_log=False: uvicorn's access log would print the secret path.
    uvicorn.run(app, host=HOST, port=config.port, access_log=False, timeout_graceful_shutdown=5)


if __name__ == "__main__":
    main()
