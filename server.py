"""MCP server that lets a remote Claude client (claude.ai) ask questions about a local codebase.

Every question goes to ONE long-lived Claude Code session (Claude Agent SDK) with full access,
so follow-up questions keep their context. The MCP endpoint (Streamable HTTP) listens on
127.0.0.1 and accepts only Zitadel access tokens (JWT) issued to one client for one user.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import re
import time
from collections.abc import AsyncIterator, Awaitable, Callable, Coroutine, Mapping
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated, Any
from urllib.parse import urlsplit

import httpx2
import jwt
import uvicorn
from claude_agent_sdk import (
    ClaudeAgentOptions,
    ClaudeSDKClient,
    CLIConnectionError,
    ResultMessage,
)
from dotenv import load_dotenv
from mcp.server.auth.provider import AccessToken
from mcp.server.auth.settings import AuthSettings
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.server.transport_security import TransportSecuritySettings
from mcp.types import ToolAnnotations
from pydantic import Field
from starlette.types import ASGIApp

log = logging.getLogger("ask_claude_code")

HOST = "127.0.0.1"
DEFAULT_PORT = 8765
QUESTION_TIMEOUT_SECONDS = 600
# claude.ai cancels a tool call after about 30 seconds, so a call returns within this many seconds and
# unfinished work keeps running for get_answer to collect.
REPLY_WITHIN_SECONDS = 25
CLEANUP_TIMEOUT_SECONDS = 15
MAX_QUESTION_CHARS = 4000
ID_RE = re.compile(r"[A-Za-z0-9@._-]{1,128}")
JWT_ALGORITHMS = ["RS256"]
JWT_LEEWAY_SECONDS = 10
JWKS_MIN_REFRESH_SECONDS = 60
JWKS_MAX_AGE_SECONDS = 3600
MAX_LOGGED_CHARS = 80
HTTP_TIMEOUT_SECONDS = 10

VOICE_INSTRUCTIONS = """\
You are the user's assistant on their own computer, with full access: you can run terminal \
commands, read and edit any file, and use the web. Your answers are read aloud in a voice chat, so:
- Answer in plain spoken English, usually two to four short sentences. Lead with the answer.
- No markdown, lists, tables or code blocks. Name a file or function only when it helps, and \
say it naturally.
- Do not read out long paths, line numbers, URLs or code unless asked.
- To find files or folders by name on macOS, use Spotlight (mdfind -name) instead of walking the \
disk, which is very slow. Each request has a ten-minute limit.
- Delete, overwrite, push, send or otherwise make changes that are hard to undo only when the \
request clearly asks for it.
- If you are not sure, say so briefly instead of guessing.
- For orientation in a project, check the README, AGENTS.md or CLAUDE.md first if they exist.
"""

SERVER_INSTRUCTIONS = (
    "Use ask_claude_code for any question or task about the user's computer, code and files. It runs "
    "Claude Code on the user's computer with full access (terminal, file editing, web) and remembers "
    "earlier requests. Call reset_session when the user switches to an unrelated topic."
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
    port: int
    public_url: str  # the connector URL entered in claude.ai, e.g. https://host.ts.net/mcp
    auth_issuer: str  # Zitadel instance URL
    auth_audience: str  # Zitadel project ID
    auth_client_id: str  # Zitadel application client ID
    allowed_user_id: str  # the only Zitadel user ID that may connect


def load_config(env: Mapping[str, str] = os.environ) -> Config:
    """Read and validate the settings from the environment (.env)."""
    project_raw = env.get("PROJECT_DIR", "").strip()
    if not project_raw:
        raise ConfigError("PROJECT_DIR is not set.")
    project_dir = Path(project_raw).expanduser().resolve()
    if not project_dir.is_dir():
        raise ConfigError(f"PROJECT_DIR is not a directory: {project_dir}")

    port_raw = env.get("PORT", str(DEFAULT_PORT)).strip()
    if not port_raw.isdigit() or not 1 <= int(port_raw) <= 65535:
        raise ConfigError(f"PORT must be a number from 1 to 65535, got {port_raw!r}.")

    return Config(
        project_dir=project_dir,
        port=int(port_raw),
        public_url=_https_url(env, "PUBLIC_URL", path_required=True),
        auth_issuer=_https_url(env, "AUTH_ISSUER", path_required=False),
        auth_audience=_identifier(env, "AUTH_AUDIENCE"),
        auth_client_id=_identifier(env, "AUTH_CLIENT_ID"),
        allowed_user_id=_identifier(env, "ALLOWED_USER_ID"),
    )


def _https_url(env: Mapping[str, str], name: str, *, path_required: bool) -> str:
    value = env.get(name, "").strip()
    parts = urlsplit(value)
    if parts.scheme != "https" or not parts.hostname or parts.query or parts.fragment or value.endswith("/"):
        raise ConfigError(f"{name} must be an https:// URL without a query, fragment or trailing slash, got {value!r}.")
    if path_required and not parts.path:
        raise ConfigError(f"{name} must include the MCP path, for example https://host.ts.net/mcp.")
    if parts.port not in (None, 443):
        raise ConfigError(f"{name} must use port 443: claude.ai does not connect to other ports.")
    return value


def _identifier(env: Mapping[str, str], name: str) -> str:
    value = env.get(name, "").strip()
    if not ID_RE.fullmatch(value):
        raise ConfigError(f"{name} must be a Zitadel ID (letters, digits, '@', '.', '_' or '-'), got {value!r}.")
    return value


def build_options(project_dir: Path) -> ClaudeAgentOptions:
    """Options for a Claude Code session with full access to the computer, started in project_dir."""
    return ClaudeAgentOptions(
        cwd=project_dir,
        # The owner's choice: every Claude Code tool, every call approved, no deny rules or sandbox.
        tools={"type": "preset", "preset": "claude_code"},
        permission_mode="bypassPermissions",
        # Requests are plain text: no @file attachments or slash commands such as /config.
        verbatim_prompts=True,
        # Ignore ~/.claude and project settings (hooks, plugins, MCP servers) so behaviour is predictable.
        setting_sources=[],
        strict_mcp_config=True,
        env={"CLAUDE_CODE_DISABLE_AUTO_MEMORY": "1"},
        system_prompt={"type": "preset", "preset": "claude_code", "append": VOICE_INSTRUCTIONS},
        stderr=lambda line: log.warning("Claude Code stderr: %s", line.rstrip()),
    )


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
            if isinstance(message, ResultMessage):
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


STILL_WORKING = (
    "Claude Code is still working on this. Call get_answer to wait for the result; "
    f"each call waits up to {REPLY_WITHIN_SECONDS} seconds."
)


class BackgroundAsk:
    """Runs each request as a background job so a tool call never outlives claude.ai's ~30 s limit.

    ask() and get_answer() wait at most reply_within seconds. A cancelled tool call leaves the job
    running; only reset() and close() stop it.
    """

    def __init__(self, session: ClaudeSession, reply_within: float = REPLY_WITHIN_SECONDS) -> None:
        self._session = session
        self._reply_within = reply_within
        self._job: asyncio.Task[str] | None = None

    async def ask(self, question: str) -> str:
        if self._job is not None and not self._job.done():
            raise ToolError("Claude Code is still working on the previous request. Call get_answer first.")
        self._drop_unclaimed_answer()
        self._job = asyncio.create_task(self._session.ask(question))
        return await self._wait()

    async def get_answer(self) -> str:
        if self._job is None:
            raise ToolError("No request is waiting for an answer. Ask a new question.")
        return await self._wait()

    async def reset(self) -> str:
        await self._cancel_job()
        return await self._session.reset()

    async def close(self) -> None:
        await self._cancel_job()
        await self._session.close()

    async def _wait(self) -> str:
        job = self._job
        assert job is not None
        done, _ = await asyncio.wait({job}, timeout=self._reply_within)
        if not done:
            log.info("Still working after %.0fs; the caller will collect the answer later", self._reply_within)
            return STILL_WORKING
        self._job = None
        return job.result()

    def _drop_unclaimed_answer(self) -> None:
        if self._job is not None:
            error = self._job.exception()
            log.info("Dropping an answer that was never collected%s", f" (it failed: {error})" if error else "")
            self._job = None

    async def _cancel_job(self) -> None:
        job, self._job = self._job, None
        if job is not None and not job.done():
            job.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await job


def validate_question(question: str) -> str:
    question = question.strip()
    if not question:
        raise ToolError("The question is empty.")
    if len(question) > MAX_QUESTION_CHARS:
        raise ToolError(f"The question is longer than {MAX_QUESTION_CHARS} characters. Please shorten it.")
    return question


def discover_jwks_uri(issuer: str, http_get: Callable[..., Any] = httpx2.get) -> str:
    """Read the issuer's OpenID discovery document and return its key-set URL."""
    response = http_get(f"{issuer}/.well-known/openid-configuration", timeout=HTTP_TIMEOUT_SECONDS)
    response.raise_for_status()
    metadata = response.json()
    if metadata.get("issuer") != issuer:
        raise ConfigError(f"AUTH_ISSUER is {issuer!r} but the server calls itself {metadata.get('issuer')!r}.")
    jwks_uri = metadata.get("jwks_uri")
    if not isinstance(jwks_uri, str) or not jwks_uri.startswith("https://"):
        raise ConfigError(f"The issuer's discovery document has no https jwks_uri: {jwks_uri!r}")
    return jwks_uri


def http_key_fetcher(jwks_uri: str) -> Callable[[], Awaitable[dict[str, Any]]]:
    async def fetch() -> dict[str, Any]:
        async with httpx2.AsyncClient(timeout=HTTP_TIMEOUT_SECONDS) as http:
            response = await http.get(jwks_uri)
            response.raise_for_status()
            return response.json()

    return fetch


class SigningKeys:
    """The issuer's signing keys by key ID, reloaded when older than max_age_seconds so retired keys
    stop working. An unknown key ID refetches at most once per min_refresh_seconds, so forged tokens
    with random key IDs cannot flood the issuer with requests."""

    def __init__(
        self,
        fetch: Callable[[], Awaitable[dict[str, Any]]],
        min_refresh_seconds: float = JWKS_MIN_REFRESH_SECONDS,
        max_age_seconds: float = JWKS_MAX_AGE_SECONDS,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._fetch = fetch
        self._min_refresh = min_refresh_seconds
        self._max_age = max_age_seconds
        self._clock = clock
        self._keys: dict[str, jwt.PyJWK] = {}
        self._loaded_at: float | None = None
        self._attempted_at: float | None = None
        self._lock = asyncio.Lock()

    async def get(self, kid: str) -> jwt.PyJWK | None:
        if kid in self._keys and not self._stale():
            return self._keys[kid]
        async with self._lock:
            if kid in self._keys and not self._stale():
                return self._keys[kid]
            now = self._clock()
            if self._attempted_at is not None and now - self._attempted_at < self._min_refresh:
                return None if self._stale() else self._keys.get(kid)
            self._attempted_at = now
            key_set = jwt.PyJWKSet.from_dict(await self._fetch())
            self._keys = {key.key_id: key for key in key_set.keys if key.key_id}
            self._loaded_at = now
            log.info("Loaded %d signing keys from the issuer", len(self._keys))
            return self._keys.get(kid)

    def _stale(self) -> bool:
        return self._loaded_at is None or self._clock() - self._loaded_at >= self._max_age


class ZitadelTokenVerifier:
    """Accept only RS256 JWT access tokens from one issuer, for one project, client and user."""

    def __init__(
        self,
        *,
        issuer: str,
        audience: str,
        client_id: str,
        allowed_user_id: str,
        keys: SigningKeys,
        leeway: float = JWT_LEEWAY_SECONDS,
    ) -> None:
        self._issuer = issuer
        self._audience = audience
        self._client_id = client_id
        self._allowed_user_id = allowed_user_id
        self._keys = keys
        self._leeway = leeway

    async def verify_token(self, token: str) -> AccessToken | None:
        try:
            header = jwt.get_unverified_header(token)
        except jwt.InvalidTokenError:
            return self._reject("not a JWT")
        if header.get("alg") not in JWT_ALGORITHMS:
            return self._reject(f"algorithm {header.get('alg')!r}")
        kid = header.get("kid")
        if not isinstance(kid, str):
            return self._reject("no key ID")
        try:
            key = await self._keys.get(kid)
        except Exception:
            log.exception("Could not load the issuer's signing keys; rejecting the token")
            return None
        if key is None:
            return self._reject(f"unknown key ID {kid!r}")
        try:
            claims = jwt.decode(
                token,
                key=key,
                algorithms=JWT_ALGORITHMS,
                audience=self._audience,
                issuer=self._issuer,
                leeway=self._leeway,
                options={"require": ["exp", "iat", "iss", "aud", "sub"]},
            )
        except jwt.InvalidTokenError as error:
            return self._reject(str(error))
        client_id = claims.get("client_id", claims.get("azp"))
        if client_id != self._client_id:
            return self._reject(f"client {client_id!r}")
        if claims["sub"] != self._allowed_user_id:
            return self._reject(f"user {claims['sub']!r} is not allowed")
        scope = claims.get("scope")
        return AccessToken(
            token=token,
            client_id=client_id,
            scopes=scope.split() if isinstance(scope, str) else [],
            expires_at=int(claims["exp"]),
            subject=claims["sub"],
            claims={"iss": claims["iss"]},
        )

    @staticmethod
    def _reject(reason: str) -> None:
        # Reasons can quote token header values chosen by the caller; keep log lines short.
        log.warning("Rejected an access token: %s", reason[:MAX_LOGGED_CHARS])


def build_server(
    session: ClaudeSession,
    *,
    auth: AuthSettings | None = None,
    token_verifier: ZitadelTokenVerifier | None = None,
    reply_within: float = REPLY_WITHIN_SECONDS,
) -> MCPServer:
    """The MCP server with its three tools. Closes the Claude session on shutdown."""
    jobs = BackgroundAsk(session, reply_within=reply_within)

    @asynccontextmanager
    async def lifespan(_: MCPServer) -> AsyncIterator[None]:
        try:
            yield
        finally:
            await jobs.close()

    server = MCPServer(
        name="ask-claude-code",
        instructions=SERVER_INSTRUCTIONS,
        lifespan=lifespan,
        auth=auth,
        token_verifier=token_verifier,
    )

    @server.tool(annotations=ToolAnnotations(read_only_hint=False, destructive_hint=True, open_world_hint=True))
    async def ask_claude_code(
        question: Annotated[
            str, Field(description="A clear, self-contained question or task for Claude Code on the user's computer.")
        ],
    ) -> str:
        """Ask Claude Code, running on the user's computer, a question or give it a task.

        It has full access to the computer: it can run terminal commands, read and edit files and
        use the web. It remembers earlier requests, so follow-ups can refer to them. Returns a
        short, conversational answer meant to be read aloud. If the work takes longer than about
        25 seconds, it returns a "still working" note instead: then call get_answer, repeatedly if
        needed, until the answer arrives.
        """
        return await jobs.ask(validate_question(question))

    @server.tool(annotations=ToolAnnotations(read_only_hint=True, open_world_hint=False))
    async def get_answer() -> str:
        """Wait for the answer to the request ask_claude_code is still working on.

        Waits up to about 25 seconds. If the work is still not done, it says so again; call it
        again until the answer arrives.
        """
        return await jobs.get_answer()

    @server.tool(
        annotations=ToolAnnotations(
            read_only_hint=False, destructive_hint=False, idempotent_hint=True, open_world_hint=False
        )
    )
    async def reset_session() -> str:
        """Start a fresh Claude Code session that forgets earlier questions.

        Use it when the user switches to an unrelated topic or the session has grown large. It also
        stops a request that is still running.
        """
        return await jobs.reset()

    return server


def build_verifier(config: Config, keys: SigningKeys) -> ZitadelTokenVerifier:
    return ZitadelTokenVerifier(
        issuer=config.auth_issuer,
        audience=config.auth_audience,
        client_id=config.auth_client_id,
        allowed_user_id=config.allowed_user_id,
        keys=keys,
    )


def build_app(config: Config, session: ClaudeSession, verifier: ZitadelTokenVerifier) -> ASGIApp:
    """MCP at PUBLIC_URL's path, bearer-token protected, plus its protected resource metadata for claude.ai."""
    public = urlsplit(config.public_url.lower())
    auth = AuthSettings(
        issuer_url=config.auth_issuer,
        resource_server_url=config.public_url,
        # Zitadel ignores the RFC 8707 resource parameter; the verifier checks the project audience instead.
        validate_token_resource=False,
    )
    # DNS-rebinding check: only localhost and the public tunnel host may appear in the Host header.
    security = TransportSecuritySettings(
        allowed_hosts=["127.0.0.1:*", "localhost:*", "[::1]:*", public.hostname, f"{public.hostname}:443"],
        allowed_origins=["http://127.0.0.1:*", "http://localhost:*", "http://[::1]:*", f"https://{public.netloc}"],
    )
    server = build_server(session, auth=auth, token_verifier=verifier)
    return server.streamable_http_app(streamable_http_path=public.path, host=HOST, transport_security=security)


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    load_dotenv(Path(__file__).with_name(".env"))
    try:
        config = load_config()
        jwks_uri = discover_jwks_uri(config.auth_issuer)
    except (ConfigError, httpx2.HTTPError, ValueError) as error:
        raise SystemExit(f"Configuration error: {error}") from None
    verifier = build_verifier(config, SigningKeys(http_key_fetcher(jwks_uri)))
    app = build_app(config, ClaudeSession(build_options(config.project_dir)), verifier)
    log.info(
        "Serving at %s (local port %d); only Zitadel user %s may connect",
        config.public_url,
        config.port,
        config.allowed_user_id,
    )
    log.warning(
        "Claude Code has FULL ACCESS to this computer (all tools, bypassPermissions), starting in %s.",
        config.project_dir,
    )
    # Paths hold no secrets now (tokens travel in the Authorization header), so the access log stays on.
    uvicorn.run(app, host=HOST, port=config.port, access_log=True, timeout_graceful_shutdown=5)


if __name__ == "__main__":
    main()
