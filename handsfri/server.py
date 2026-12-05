"""The MCP tools a voice assistant uses, and the HTTP app that serves them behind the built-in sign-in."""

from __future__ import annotations

import hmac
import json
import logging
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from typing import Annotated, Any

from mcp.server.auth.settings import AuthSettings, ClientRegistrationOptions, RevocationOptions
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.server.transport_security import TransportSecuritySettings
from mcp.types import ToolAnnotations
from pydantic import Field
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.types import ASGIApp

from .auth import LOGIN_PATH, SCOPE, BuiltInAuth
from .backends import Backend, SessionInfo
from .config import Config
from .hook import HOOK_PATH, SECRET_HEADER
from .projects import resolve_place
from .tasks import TaskError, TaskManager

log = logging.getLogger(__name__)

HOST = "127.0.0.1"
MAX_TEXT_CHARS = 4000
SESSIONS_LISTED = 5
SESSIONS_SEARCHED = 200
SHORT_ID_CHARS = 8
LIVE_SESSION_SECONDS = 600
MAX_HOOK_BYTES = 1_000_000

INSTRUCTIONS = """\
These tools run {agent} on the user's own computer, so you can act as their hands-free assistant \
across all their projects. Several tasks can run at once.
- start_task: new work about the user's computer, code or projects. Name the project if the user does, \
and give the task a topic of a few words the user would call it by.
- reply_to_task: every follow-up, correction or extra detail about a task from this conversation, \
including one that continued an earlier session. Send it at once, even while the task is still \
working: Claude Code takes it in at its next step, so never wait for the task to finish first. \
Never start a second task for the same work.
- When the user speaks about several tasks at once, split what they said and send each part to its \
own task (reply_to_task for each, start_task for new work), all at once.
- Tool calls return within about 20 seconds. If a task is still working, tell the user once, \
briefly, then keep calling check_tasks to wait for it, silently, until it finishes or asks a \
question; then tell the user right away. If the user speaks while you wait, answer them, then go \
back to waiting. Stop waiting only when no task is running.
- When a task needs a yes or no, read the request to the user and call approve_task with their answer.
- find_sessions: when the user asks about work they started earlier (also in their terminal), \
what a session was doing or what it asked. To continue one, call start_task with its session ID.
- Speak results naturally and briefly. Name each result by its task's topic, one task after \
another, so the user knows which is which. Do not read out task IDs unless needed to tell tasks apart."""


FOLLOW_UP_HINT = (
    "For any follow-up, correction or extra detail about this, call reply_to_task with this task's ID "
    "(even while it is still working); do not start a new task."
)


def validate_text(text: str, what: str) -> str:
    text = text.strip()
    if not text:
        raise ToolError(f"The {what} is empty.")
    if len(text) > MAX_TEXT_CHARS:
        raise ToolError(f"The {what} is longer than {MAX_TEXT_CHARS} characters. Please shorten it.")
    return text


def ago(seconds: float) -> str:
    if seconds < 90:
        return "just now"
    if seconds < 5400:
        return f"{seconds / 60:.0f} minutes ago"
    if seconds < 129600:
        return f"{seconds / 3600:.0f} hours ago"
    return f"{seconds / 86400:.0f} days ago"


def describe_sessions(sessions: list[SessionInfo], now: float) -> str:
    if not sessions:
        return "No earlier sessions found."
    lines = []
    for info in sessions:
        where = info.cwd.name if info.cwd else "unknown folder"
        said = f" Last it said: {info.last_reply}" if info.last_reply else ""
        lines.append(
            f"Session {info.id[:SHORT_ID_CHARS]}: {info.title} ({where}), active {ago(now - info.last_active)}.{said}"
        )
    return "\n".join(lines)


def hook_endpoint(secret: str, handle_hook: Callable[[dict[str, Any]], Awaitable[dict[str, Any]]]):
    """Claude Code's hooks (through `handsfri hook`) report here. The public tunnel reaches this
    path too, so the per-start secret is required."""

    async def endpoint(request: Request) -> Response:
        given = request.headers.get(SECRET_HEADER, "")
        if not hmac.compare_digest(given.encode(), secret.encode()):
            log.warning("Rejected a hook call without the right secret")
            return JSONResponse({"error": "forbidden"}, status_code=403)
        if int(request.headers.get("content-length") or MAX_HOOK_BYTES + 1) > MAX_HOOK_BYTES:
            return JSONResponse({"error": "too large"}, status_code=413)
        try:
            event = json.loads(await request.body())
        except ValueError:
            return JSONResponse({"error": "not json"}, status_code=400)
        if not isinstance(event, dict):
            return JSONResponse({"error": "not an object"}, status_code=400)
        return JSONResponse(await handle_hook(event))

    return endpoint


def build_server(
    config: Config,
    manager: TaskManager,
    backend: Backend,
    *,
    auth_provider: BuiltInAuth | None = None,
    hook_secret: str | None = None,
    notice: str | None = None,
    clock=time.time,
) -> MCPServer:
    pending = [notice] if notice else []

    def note(result: str) -> str:
        """The first tool result after an update also carries the update notice."""
        return f"{pending.pop()}\n{result}" if pending else result

    @asynccontextmanager
    async def lifespan(_: MCPServer) -> AsyncIterator[None]:
        try:
            yield
        finally:
            await manager.close()

    auth = None
    if auth_provider is not None:
        auth = AuthSettings(
            issuer_url=config.issuer_url,
            resource_server_url=config.public_url,
            validate_token_resource=True,
            client_registration_options=ClientRegistrationOptions(
                enabled=True, valid_scopes=[SCOPE], default_scopes=[SCOPE]
            ),
            revocation_options=RevocationOptions(enabled=True),
        )
    server = MCPServer(
        name="handsfri",
        instructions=INSTRUCTIONS.format(agent=backend.display_name),
        lifespan=lifespan,
        auth=auth,
        auth_server_provider=auth_provider,
    )
    if auth_provider is not None:
        server.custom_route(LOGIN_PATH, methods=["GET", "POST"])(auth_provider.login_page)
    handle_hook = getattr(backend, "handle_hook", None)
    if hook_secret is not None and handle_hook is not None:
        server.custom_route(HOOK_PATH, methods=["POST"])(hook_endpoint(hook_secret, handle_hook))

    def place_of(project: str | None):
        return resolve_place(project, config.home_dir, config.project_roots)

    async def find_session(short_id: str) -> SessionInfo:
        wanted = short_id.strip().lower()
        if len(wanted) < 4:
            raise ToolError("Give at least the first 4 characters of the session ID.")
        matches = [s for s in await backend.list_sessions(None, SESSIONS_SEARCHED) if s.id.lower().startswith(wanted)]
        if not matches:
            raise ToolError(f"There is no recent session {short_id}. Call find_sessions to list them.")
        if len(matches) > 1:
            raise ToolError(f"Several sessions start with {short_id}. Give more of the ID.")
        return matches[0]

    @server.tool(annotations=ToolAnnotations(read_only_hint=False, destructive_hint=True, open_world_hint=True))
    async def start_task(
        request: Annotated[str, Field(description="What the user wants, as a clear, self-contained instruction.")],
        topic: Annotated[
            str,
            Field(description="A few words the user would call this task by, e.g. 'CEO deck slides'.", max_length=60),
        ],
        project: Annotated[
            str | None,
            Field(description="Project name as the user said it (e.g. 'finance platform') or a folder path."),
        ] = None,
        session: Annotated[
            str | None, Field(description="ID from find_sessions, to continue that earlier session.")
        ] = None,
    ) -> str:
        """Start NEW work on the user's computer, or continue an earlier session found with find_sessions.

        Not for follow-ups, corrections or extra details about a task from this conversation, even one
        still working: send those with reply_to_task so they stay in the same session.

        Returns the result if it is ready within about 20 seconds, otherwise says the task is still
        working; collect it later with check_tasks.
        """
        text = validate_text(request, "request")
        name = validate_text(topic, "topic")
        try:
            if session is None:
                place, cwd = place_of(project)
                return note(f"{await manager.start(text, place, cwd, topic=name)}\n{FOLLOW_UP_HINT}")
            info = await find_session(session)
            if info.cwd is None or not info.cwd.is_dir():
                raise ToolError("That session's folder no longer exists.")
            # A session this bridge runs and nothing is using right now is continued itself, not copied.
            in_place = await backend.continues_in_place(info.id)
            live = not in_place and clock() - info.last_active < LIVE_SESSION_SECONDS
            if live:
                intro = (
                    f"The session '{info.title}' was active a moment ago and may still be open in a terminal, "
                    "so I am continuing a copy of it."
                )
            else:
                intro = f"Continuing your earlier session '{info.title}'."
            result = await manager.start(
                text, info.cwd.name, info.cwd, resume=info.id, fork=live, intro=intro, topic=name
            )
            return note(f"{result}\n{FOLLOW_UP_HINT}")
        except TaskError as error:
            raise ToolError(str(error)) from None

    @server.tool(annotations=ToolAnnotations(read_only_hint=True, open_world_hint=False))
    async def check_tasks(
        task_id: Annotated[int | None, Field(ge=1, description="One task to check; leave empty for all.")] = None,
    ) -> str:
        """Hear what is new: finished results, questions that need a yes or no, and what is still working.

        Waits up to about 20 seconds for news when nothing has changed yet. While a task is still
        working, call it again to keep waiting.
        """
        try:
            return note(await manager.check(task_id))
        except TaskError as error:
            raise ToolError(str(error)) from None

    @server.tool(annotations=ToolAnnotations(read_only_hint=False, destructive_hint=True, open_world_hint=True))
    async def reply_to_task(
        task_id: Annotated[int, Field(ge=1)],
        message: Annotated[str, Field(description="The user's follow-up, correction or extra detail.")],
    ) -> str:
        """Continue a task in its own session: a follow-up, a correction or more detail from the user.

        Send it at once, even while the task is still working: the agent takes it in at its next step
        (or when its current answer ends), so never wait for the task to finish first. Also works after
        the task is done. For a yes or no to the task's question, use approve_task.
        """
        try:
            return note(await manager.reply(task_id, validate_text(message, "message")))
        except TaskError as error:
            raise ToolError(str(error)) from None

    @server.tool(annotations=ToolAnnotations(read_only_hint=False, destructive_hint=True, open_world_hint=True))
    async def approve_task(
        task_id: Annotated[int, Field(ge=1)],
        approve: Annotated[bool, Field(description="True if the user said yes, false if no.")],
    ) -> str:
        """Give the user's yes or no to a task that asked for permission."""
        try:
            return note(await manager.approve(task_id, approve))
        except TaskError as error:
            raise ToolError(str(error)) from None

    @server.tool(annotations=ToolAnnotations(read_only_hint=False, destructive_hint=False, open_world_hint=False))
    async def stop_task(task_id: Annotated[int, Field(ge=1)]) -> str:
        """Stop a task and close its session."""
        try:
            return note(await manager.stop(task_id))
        except TaskError as error:
            raise ToolError(str(error)) from None

    @server.tool(annotations=ToolAnnotations(read_only_hint=True, open_world_hint=False))
    async def find_sessions(
        search: Annotated[
            str | None,
            Field(description="Distinctive words about the work, e.g. 'upload four PDFs Hello Robbie'."),
        ] = None,
        project: Annotated[
            str | None, Field(description="Project it was about; ranked first, but other folders are searched too.")
        ] = None,
        within_days: Annotated[
            float | None, Field(ge=0, description="Only sessions active in the last N days (1 for 'yesterday').")
        ] = None,
    ) -> str:
        """Find earlier sessions on this computer, from any folder, including ones started in a terminal.

        Searches inside each session's conversation (requests, replies, commands it ran), not just
        titles. For each match: its ID, title, folder, when it was last active and the last thing it
        said (often a question waiting for the user). Use it for "what happened with ..." or "what is
        the status of ...". Without search words it lists the most recent sessions.
        """
        near, query = None, (search or "").strip()
        if project:
            try:
                near = place_of(project)[1]
            except TaskError:
                query = f"{query} {project}".strip()  # not a folder name: search for it instead
        if query:
            found = await backend.search_sessions(query, near, within_days, SESSIONS_LISTED)
            if not found:
                return note(
                    f"No session matched {query!r}. If it ran outside Claude Code, start_task can ask "
                    "Claude Code to search the computer's files and logs."
                )
        else:
            recent = await backend.list_sessions(near, SESSIONS_SEARCHED if within_days else SESSIONS_LISTED)
            cutoff = clock() - within_days * 86400 if within_days is not None else None
            found = [s for s in recent if cutoff is None or s.last_active >= cutoff][:SESSIONS_LISTED]
        return note(describe_sessions(found, clock()))

    return server


def build_app(
    config: Config,
    manager: TaskManager,
    backend: Backend,
    auth_provider: BuiltInAuth,
    hook_secret: str | None = None,
    notice: str | None = None,
) -> ASGIApp:
    host = config.public_host
    security = TransportSecuritySettings(
        allowed_hosts=["127.0.0.1:*", "localhost:*", "[::1]:*", host, f"{host}:443"],
        allowed_origins=["http://127.0.0.1:*", "http://localhost:*", "http://[::1]:*", f"https://{host}"],
    )
    server = build_server(config, manager, backend, auth_provider=auth_provider, hook_secret=hook_secret, notice=notice)
    return server.streamable_http_app(streamable_http_path=config.mcp_path, host=HOST, transport_security=security)
