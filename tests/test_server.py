import asyncio
import logging
from contextlib import asynccontextmanager
from pathlib import Path

import httpx2
import pytest
import uvicorn
from claude_agent_sdk import ClaudeAgentOptions, CLIConnectionError, ResultMessage, SystemMessage
from mcp import Client
from mcp.server.mcpserver.exceptions import ToolError

import server

TOKEN = "test-token-0123456789-abcdefghij-KLMNOP_"
SAFE_INIT = SystemMessage(subtype="init", data={"tools": ["Glob", "Grep", "Read"], "mcp_servers": []})


@pytest.fixture
def anyio_backend():
    return "asyncio"


def result(text="answer", *, is_error=False, subtype="success", cost=0.01, **fields):
    return ResultMessage(
        subtype=subtype,
        duration_ms=5,
        duration_api_ms=5,
        is_error=is_error,
        num_turns=1,
        session_id="s1",
        total_cost_usd=cost,
        usage={"input_tokens": 3, "output_tokens": 7},
        result=text,
        **fields,
    )


def normal_reply(question):
    return [SAFE_INIT, result(f"answer to {question}")]


def slow_reply(question):
    """'slow' never finishes on its own; it streams a few messages first."""
    if question == "slow":
        return [SAFE_INIT] + [SystemMessage(subtype="status", data={})] * 3
    return normal_reply(question)


class FakeClient:
    """Stands in for ClaudeSDKClient. `replies(question)` gives the messages; no ResultMessage = never ends."""

    def __init__(self, replies):
        self.replies = replies
        self.queue: asyncio.Queue = asyncio.Queue()
        self.queries = []
        self.interrupts = 0
        self.interrupt_error = None
        self.interrupted_cost = 0.02
        self.disconnected = False
        self.dead = False
        self.running = False
        self.in_flight = 0
        self.peak_in_flight = 0

    async def connect(self):
        pass

    async def query(self, question):
        if self.dead:
            raise CLIConnectionError("Cannot write to terminated process")
        self.queries.append(question)
        self.in_flight += 1
        self.peak_in_flight = max(self.peak_in_flight, self.in_flight)
        messages = self.replies(question)
        self.running = not any(isinstance(m, ResultMessage) for m in messages)
        for message in messages:
            self.queue.put_nowait(message)

    async def receive_response(self):
        while True:
            message = await self.queue.get()
            await asyncio.sleep(0.01)
            if isinstance(message, Exception):
                raise message
            if isinstance(message, ResultMessage):
                self.in_flight -= 1
            yield message
            if isinstance(message, ResultMessage):
                return

    async def interrupt(self):
        self.interrupts += 1
        if self.interrupt_error:
            raise self.interrupt_error
        if self.running:
            self.running = False
            self.queue.put_nowait(
                result("", is_error=True, subtype="error_during_execution", cost=self.interrupted_cost)
            )
        # Like the SDK with a full buffer: the interrupt's reply arrives only after queued messages are read.
        while not self.queue.empty():
            await asyncio.sleep(0.01)

    async def disconnect(self):
        self.disconnected = True


def make_session(replies=normal_reply, timeout=5.0):
    clients = []

    def factory(options):
        client = FakeClient(replies)
        clients.append(client)
        return client

    session = server.ClaudeSession(
        ClaudeAgentOptions(cwd="/project"), client_factory=factory, timeout=timeout, cleanup_timeout=1
    )
    return session, clients


# --- ClaudeSession ---------------------------------------------------------------------------


@pytest.mark.anyio
async def test_follow_up_questions_reuse_one_session():
    session, clients = make_session()
    assert await session.ask("q1") == "answer to q1"
    assert await session.ask("q2") == "answer to q2"
    assert len(clients) == 1
    assert clients[0].queries == ["q1", "q2"]


@pytest.mark.anyio
async def test_questions_are_answered_one_at_a_time():
    session, clients = make_session()
    answers = await asyncio.gather(*(session.ask(f"q{i}") for i in range(3)))
    assert answers == ["answer to q0", "answer to q1", "answer to q2"]
    assert clients[0].peak_in_flight == 1


@pytest.mark.anyio
async def test_timeout_stops_the_turn_and_keeps_the_session():
    session, clients = make_session(slow_reply, timeout=0.2)
    with pytest.raises(ToolError, match="did not answer within"):
        await session.ask("slow")
    assert clients[0].interrupts == 1
    assert clients[0].queue.empty()
    assert await session.ask("next") == "answer to next"
    assert len(clients) == 1


@pytest.mark.anyio
async def test_cancelled_question_is_stopped_in_the_background():
    session, clients = make_session(slow_reply)
    task = asyncio.create_task(session.ask("slow"))
    await asyncio.sleep(0.02)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    await asyncio.sleep(0.2)
    assert clients[0].interrupts == 1
    assert not clients[0].running
    assert await session.ask("next") == "answer to next"
    assert clients[0].interrupts == 1
    assert len(clients) == 1


@pytest.mark.anyio
async def test_failed_stop_resets_and_the_next_answer_says_so():
    session, clients = make_session(slow_reply, timeout=0.2)
    task = asyncio.create_task(session.ask("slow"))
    await asyncio.sleep(0.05)
    clients[0].interrupt_error = RuntimeError("CLI is stuck")
    with pytest.raises(ToolError, match="did not answer within"):
        await task
    assert clients[0].disconnected
    assert await session.ask("next") == server.FRESH_SESSION_NOTICE + "answer to next"
    assert await session.ask("again") == "answer to again"


@pytest.mark.anyio
async def test_notice_survives_an_error_result_and_api_errors_are_named():
    api_error = result("", is_error=True, terminal_reason="api_error", api_error_status=529)
    session, clients = make_session(lambda q: [api_error] if q == "q2" else normal_reply(q))
    await session.ask("q1")
    clients[0].dead = True
    with pytest.raises(ToolError, match=r"api_error, HTTP 529"):
        await session.ask("q2")
    assert await session.ask("q3") == server.FRESH_SESSION_NOTICE + "answer to q3"


@pytest.mark.anyio
async def test_crash_resets_the_session_and_tells_the_caller():
    session, clients = make_session(lambda q: [RuntimeError("boom")] if q == "crash" else normal_reply(q))
    with pytest.raises(ToolError, match="has been reset"):
        await session.ask("crash")
    assert clients[0].disconnected
    assert await session.ask("again") == "answer to again"
    assert len(clients) == 2


@pytest.mark.anyio
async def test_session_that_died_while_idle_is_replaced_with_a_notice():
    session, clients = make_session()
    await session.ask("q1")
    clients[0].dead = True
    assert await session.ask("q2") == server.FRESH_SESSION_NOTICE + "answer to q2"
    assert clients[0].disconnected
    assert len(clients) == 2


@pytest.mark.anyio
async def test_error_result_is_reported_and_the_session_is_kept():
    session, clients = make_session(
        lambda q: [result("", is_error=True, subtype="error_max_turns")] if q == "bad" else normal_reply(q)
    )
    with pytest.raises(ToolError, match="error_max_turns"):
        await session.ask("bad")
    assert await session.ask("good") == "answer to good"
    assert len(clients) == 1


@pytest.mark.anyio
async def test_empty_answer_is_an_error():
    session, _ = make_session(lambda q: [SAFE_INIT, result("   ")])
    with pytest.raises(ToolError, match="without an answer"):
        await session.ask("q")


@pytest.mark.anyio
@pytest.mark.parametrize(
    "init_data",
    [
        {"tools": ["Read", "Grep", "Glob", "Bash"], "mcp_servers": []},
        {"tools": ["Read"], "mcp_servers": [{"name": "calendar", "status": "connected"}]},
    ],
)
async def test_session_with_more_than_read_only_tools_is_refused(init_data):
    unsafe_init = SystemMessage(subtype="init", data=init_data)
    session, clients = make_session(lambda q: [unsafe_init, result("must not be returned")])
    with pytest.raises(ToolError, match="has been reset"):
        await session.ask("q")
    assert clients[0].disconnected


@pytest.mark.anyio
async def test_reset_starts_a_new_session():
    session, clients = make_session()
    await session.ask("q1")
    assert "fresh" in await session.reset()
    assert clients[0].disconnected
    assert await session.ask("q2") == "answer to q2"
    assert len(clients) == 2
    assert clients[1].queries == ["q2"]


@pytest.mark.anyio
async def test_logs_question_duration_cost_and_tokens(caplog):
    session, _ = make_session(lambda q: [SAFE_INIT, result("a", cost=0.03 if q == "q2" else 0.01)])
    with caplog.at_level(logging.INFO, logger="ask_claude_code"):
        await session.ask("q1")
        await session.ask("q2")
    assert "Question: 'q1'" in caplog.text
    assert "Answered in" in caplog.text
    assert "$0.0100 (session $0.0100)" in caplog.text
    assert "$0.0200 (session $0.0300)" in caplog.text
    assert "tokens in=3 out=7" in caplog.text


@pytest.mark.anyio
async def test_cost_of_a_stopped_turn_is_logged_and_not_billed_to_the_next(caplog):
    session, _ = make_session(lambda q: slow_reply(q) if q == "slow" else [result("a", cost=0.05)], timeout=0.2)
    with caplog.at_level(logging.INFO, logger="ask_claude_code"):
        with pytest.raises(ToolError):
            await session.ask("slow")
        await session.ask("next")
    assert "Stopped the unfinished turn (turns=1; $0.0200 (session $0.0200)" in caplog.text
    assert "$0.0300 (session $0.0500)" in caplog.text


def test_validate_question():
    assert server.validate_question("  where is main?  ") == "where is main?"
    with pytest.raises(ToolError, match="empty"):
        server.validate_question("   ")
    with pytest.raises(ToolError, match="longer than"):
        server.validate_question("x" * (server.MAX_QUESTION_CHARS + 1))


# --- Configuration and Claude Code options ---------------------------------------------------


def make_env(tmp_path, **overrides):
    env = {"PROJECT_DIR": str(tmp_path), "SECRET_TOKEN": TOKEN, "PORT": "9000", **overrides}
    return {key: value for key, value in env.items() if value is not None}


def test_load_config_accepts_valid_values(tmp_path):
    assert server.load_config(make_env(tmp_path)) == server.Config(tmp_path.resolve(), TOKEN, 9000)


def test_port_defaults_to_8765(tmp_path):
    assert server.load_config(make_env(tmp_path, PORT=None)).port == 8765


@pytest.mark.parametrize("folder", ["/", "~"])
def test_broad_project_dir_is_allowed(tmp_path, folder):
    assert server.load_config(make_env(tmp_path, PROJECT_DIR=folder)).project_dir == Path(folder).expanduser()


@pytest.mark.parametrize(
    "overrides, message",
    [
        ({"PROJECT_DIR": None}, "PROJECT_DIR is not set"),
        ({"PROJECT_DIR": "/does/not/exist"}, "not a directory"),
        ({"SECRET_TOKEN": None}, "SECRET_TOKEN"),
        ({"SECRET_TOKEN": "too-short"}, "SECRET_TOKEN"),
        ({"SECRET_TOKEN": "a" * 40 + "/../x"}, "SECRET_TOKEN"),
        ({"PORT": "http"}, "PORT"),
        ({"PORT": "70000"}, "PORT"),
    ],
)
def test_load_config_rejects_bad_values(tmp_path, overrides, message):
    with pytest.raises(server.ConfigError, match=message):
        server.load_config(make_env(tmp_path, **overrides))


def test_options_are_read_only_and_isolated(tmp_path):
    options = server.build_options(tmp_path)
    assert options.cwd == tmp_path
    assert options.tools == ["Read", "Grep", "Glob"]
    # Bare allow rules such as "Read" would approve reads outside the project.
    assert options.allowed_tools == []
    assert options.permission_mode == "dontAsk"
    # Without this, "@/any/path" in a question makes Claude Code read that file, outside the project too.
    assert options.verbatim_prompts is True
    assert {"Bash", "Edit", "Write"} <= set(options.disallowed_tools)
    assert "Read(**/.env)" in options.disallowed_tools
    # Verified live with PROJECT_DIR=/: these block reads of the home folder's secret stores.
    assert {"Read(~/.ssh/**)", "Read(~/.config/**)", "Read(~/Library/**)", "Read(~/.*_history)"} <= set(
        options.disallowed_tools
    )
    assert options.setting_sources == []
    assert options.strict_mcp_config is True
    assert options.env["CLAUDE_CODE_DISABLE_AUTO_MEMORY"] == "1"
    assert options.env["SECRET_TOKEN"] == ""
    assert options.system_prompt["preset"] == "claude_code"
    assert "read aloud" in options.system_prompt["append"]


# --- Secret path guard -----------------------------------------------------------------------


async def call_guard(path, scope_type="http"):
    seen, sent = [], []

    async def inner(scope, receive, send):
        seen.append(scope)
        if scope["type"] == "http":
            await send({"type": "http.response.start", "status": 200, "headers": []})
            await send({"type": "http.response.body", "body": b"ok"})

    async def receive():
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(message):
        sent.append(message)

    raw_path = path.encode("utf-8", "replace")
    scope = {"type": scope_type, "path": path, "raw_path": raw_path, "method": "POST", "headers": []}
    await server.SecretPathGuard(inner, f"/mcp/{TOKEN}")(scope, receive, send)
    return seen, sent


@pytest.mark.anyio
async def test_guard_forwards_the_secret_path_as_mcp():
    seen, sent = await call_guard(f"/mcp/{TOKEN}")
    assert [(s["path"], s["raw_path"]) for s in seen] == [("/mcp", b"/mcp")]
    assert sent[0]["status"] == 200


@pytest.mark.anyio
@pytest.mark.parametrize(
    "path",
    [
        "/",
        "/mcp",
        "/mcp/",
        f"/mcp/{TOKEN}/",
        f"/mcp/{TOKEN}x",
        f"/mcp/{TOKEN[:-1]}",
        f"/MCP/{TOKEN}",
        f"/x/mcp/{TOKEN}",
        "/mcp/é\udcff",
    ],
)
async def test_guard_returns_404_for_any_other_path_without_logging_it(path, caplog):
    with caplog.at_level(logging.DEBUG):
        seen, sent = await call_guard(path)
    assert seen == []
    assert sent[0]["status"] == 404
    assert TOKEN[:12] not in caplog.text


@pytest.mark.anyio
async def test_guard_logs_rejected_paths_with_token_parts_redacted(caplog):
    with caplog.at_level(logging.WARNING, logger="ask_claude_code"):
        await call_guard(f"/.well-known/oauth-protected-resource/mcp/{TOKEN}")
        await call_guard(f"/mcp/{TOKEN}/")
    assert f"Rejected POST /.well-known/oauth-protected-resource/mcp/<{len(TOKEN)} chars>" in caplog.text
    assert f"Rejected POST /mcp/<{len(TOKEN)} chars>/" in caplog.text
    assert TOKEN not in caplog.text


@pytest.mark.anyio
async def test_guard_passes_lifespan_and_closes_websockets():
    seen, _ = await call_guard("", scope_type="lifespan")
    assert [s["type"] for s in seen] == ["lifespan"]
    seen, sent = await call_guard(f"/mcp/{TOKEN}", scope_type="websocket")
    assert seen == []
    assert sent == [{"type": "websocket.close", "code": 1008}]


# --- MCP tools and the HTTP endpoint ---------------------------------------------------------


class StubSession:
    def __init__(self):
        self.questions = []
        self.resets = 0
        self.closed = False

    async def ask(self, question):
        self.questions.append(question)
        return f"answer to {question}"

    async def reset(self):
        self.resets += 1
        return "reset done"

    async def close(self):
        self.closed = True


@pytest.mark.anyio
async def test_tools_are_listed_and_validate_input():
    stub = StubSession()
    async with Client(server.build_server(stub)) as client:
        tools = {tool.name: tool for tool in (await client.list_tools()).tools}
        assert set(tools) == {"ask_claude_code", "reset_session"}
        assert tools["ask_claude_code"].annotations.read_only_hint is True
        answer = await client.call_tool("ask_claude_code", {"question": "  where is main?  "})
        assert not answer.is_error
        assert answer.content[0].text == "answer to where is main?"
        empty = await client.call_tool("ask_claude_code", {"question": " "})
        assert empty.is_error
        assert "empty" in empty.content[0].text
        reset = await client.call_tool("reset_session", {})
        assert reset.content[0].text == "reset done"
    assert stub.questions == ["where is main?"]
    assert stub.resets == 1


@asynccontextmanager
async def serve(app):
    config = uvicorn.Config(app, host="127.0.0.1", port=0, access_log=False, log_level="warning")
    uv_server = uvicorn.Server(config)
    task = asyncio.create_task(uv_server.serve())
    while not uv_server.started:
        await asyncio.sleep(0.01)
    port = uv_server.servers[0].sockets[0].getsockname()[1]
    try:
        yield f"http://127.0.0.1:{port}"
    finally:
        uv_server.should_exit = True
        await task


@pytest.mark.anyio
async def test_http_endpoint_answers_only_at_the_secret_path():
    stub = StubSession()
    async with serve(server.build_app(TOKEN, stub)) as base:
        async with Client(f"{base}/mcp/{TOKEN}") as client:
            answer = await client.call_tool("ask_claude_code", {"question": "hi"})
            assert answer.content[0].text == "answer to hi"
        async with httpx2.AsyncClient() as http:
            assert (await http.post(f"{base}/mcp/wrong-token", json={})).status_code == 404
            assert (await http.post(f"{base}/mcp", json={})).status_code == 404
            assert (await http.get(f"{base}/")).status_code == 404
            # DNS-rebinding check: a tunnel must rewrite Host to localhost:<port> (--http-host-header).
            port = base.rsplit(":", 1)[1]
            initialize = {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {
                    "protocolVersion": "2025-06-18",
                    "capabilities": {},
                    "clientInfo": {"name": "t", "version": "1"},
                },
            }
            accept = {"Accept": "application/json, text/event-stream"}
            public_host = await http.post(
                f"{base}/mcp/{TOKEN}", json=initialize, headers={**accept, "Host": "abc.trycloudflare.com"}
            )
            assert public_host.status_code == 421
            rewritten_host = await http.post(
                f"{base}/mcp/{TOKEN}", json=initialize, headers={**accept, "Host": f"localhost:{port}"}
            )
            assert rewritten_host.status_code == 200
    assert stub.questions == ["hi"]
    assert stub.closed
