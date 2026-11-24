import asyncio
import json
import logging
import time
from contextlib import asynccontextmanager
from pathlib import Path

import httpx2
import jwt
import pytest
import uvicorn
from claude_agent_sdk import ClaudeAgentOptions, CLIConnectionError, ResultMessage, SystemMessage
from cryptography.hazmat.primitives.asymmetric import rsa
from mcp import Client
from mcp.client.streamable_http import streamable_http_client
from mcp.server.mcpserver.exceptions import ToolError

import server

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

PUBLIC_URL = "https://box.example.ts.net/mcp"
ISSUER = "https://auth.example.com"
AUDIENCE = "401066624171376982"
CLIENT_ID = "401066671885844822"
USER_ID = "398612014039040342"


def make_env(tmp_path, **overrides):
    env = {
        "PROJECT_DIR": str(tmp_path),
        "PORT": "9000",
        "PUBLIC_URL": PUBLIC_URL,
        "AUTH_ISSUER": ISSUER,
        "AUTH_AUDIENCE": AUDIENCE,
        "AUTH_CLIENT_ID": CLIENT_ID,
        "ALLOWED_USER_ID": USER_ID,
        **overrides,
    }
    return {key: value for key, value in env.items() if value is not None}


def make_config(tmp_path):
    return server.load_config(make_env(tmp_path))


def test_load_config_accepts_valid_values(tmp_path):
    assert make_config(tmp_path) == server.Config(
        project_dir=tmp_path.resolve(),
        port=9000,
        public_url=PUBLIC_URL,
        auth_issuer=ISSUER,
        auth_audience=AUDIENCE,
        auth_client_id=CLIENT_ID,
        allowed_user_id=USER_ID,
    )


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
        ({"PORT": "http"}, "PORT"),
        ({"PORT": "70000"}, "PORT"),
        ({"PUBLIC_URL": None}, "PUBLIC_URL"),
        ({"PUBLIC_URL": "http://box.example.ts.net/mcp"}, "PUBLIC_URL"),
        ({"PUBLIC_URL": "https://box.example.ts.net"}, "MCP path"),
        ({"PUBLIC_URL": "https://box.example.ts.net/mcp/"}, "PUBLIC_URL"),
        # claude.ai only connects on 443; other ports fail with no request ever arriving.
        ({"PUBLIC_URL": "https://box.example.ts.net:8443/mcp"}, "port 443"),
        ({"PUBLIC_URL": "https://box.example.ts.net/mcp?token=x"}, "PUBLIC_URL"),
        ({"AUTH_ISSUER": None}, "AUTH_ISSUER"),
        ({"AUTH_ISSUER": "https://auth.example.com/"}, "AUTH_ISSUER"),
        ({"AUTH_AUDIENCE": None}, "AUTH_AUDIENCE"),
        ({"AUTH_CLIENT_ID": "a b"}, "AUTH_CLIENT_ID"),
        ({"ALLOWED_USER_ID": ""}, "ALLOWED_USER_ID"),
    ],
)
def test_load_config_rejects_bad_values(tmp_path, overrides, message):
    with pytest.raises(server.ConfigError, match=message):
        server.load_config(make_env(tmp_path, **overrides))


def test_options_give_full_access_and_ignore_local_settings(tmp_path):
    options = server.build_options(tmp_path)
    assert options.cwd == tmp_path
    # The owner chose full access: every tool, every call approved, no deny rules.
    assert options.tools == {"type": "preset", "preset": "claude_code"}
    assert options.permission_mode == "bypassPermissions"
    assert options.disallowed_tools == []
    assert options.verbatim_prompts is True
    assert options.setting_sources == []
    assert options.strict_mcp_config is True
    assert options.env["CLAUDE_CODE_DISABLE_AUTO_MEMORY"] == "1"
    assert options.system_prompt["preset"] == "claude_code"
    assert "read aloud" in options.system_prompt["append"]


# --- Token verification ----------------------------------------------------------------------

KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
OTHER_KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
KID = "key-1"


def jwks(*pairs):
    keys = []
    for key, kid in pairs:
        jwk = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(key.public_key()))
        keys.append({**jwk, "kid": kid, "use": "sig", "alg": "RS256"})
    return {"keys": keys}


def make_token(*, key=KEY, headers=None, algorithm="RS256", drop=(), **overrides):
    now = int(time.time())
    claims = {
        "iss": ISSUER,
        "aud": [CLIENT_ID, AUDIENCE],
        "sub": USER_ID,
        "client_id": CLIENT_ID,
        "iat": now,
        "exp": now + 600,
        "scope": "openid offline_access",
        **overrides,
    }
    for name in drop:
        claims.pop(name)
    return jwt.encode(claims, key, algorithm=algorithm, headers={"kid": KID, **(headers or {})})


class FakeKeySource:
    def __init__(self, key_set):
        self.key_set = key_set
        self.calls = 0
        self.error = None

    async def __call__(self):
        self.calls += 1
        if self.error:
            raise self.error
        return self.key_set


def make_verifier(source=None):
    source = source or FakeKeySource(jwks((KEY, KID)))
    keys = server.SigningKeys(source)
    verifier = server.ZitadelTokenVerifier(
        issuer=ISSUER, audience=AUDIENCE, client_id=CLIENT_ID, allowed_user_id=USER_ID, keys=keys
    )
    return verifier, source


@pytest.mark.anyio
async def test_valid_token_is_accepted():
    verifier, _ = make_verifier()
    access = await verifier.verify_token(make_token())
    assert access.subject == USER_ID
    assert access.client_id == CLIENT_ID
    assert access.scopes == ["openid", "offline_access"]
    assert access.claims == {"iss": ISSUER}


@pytest.mark.anyio
async def test_azp_is_accepted_when_client_id_is_absent():
    verifier, _ = make_verifier()
    assert await verifier.verify_token(make_token(drop=("client_id",), azp=CLIENT_ID))


@pytest.mark.anyio
@pytest.mark.parametrize(
    "token_kwargs, reason",
    [
        ({"iss": "https://evil.example.com"}, "issuer"),
        ({"aud": [CLIENT_ID, "other-project"]}, "Audience"),
        ({"exp": int(time.time()) - 60}, "expired"),
        ({"sub": "someone-else"}, "is not allowed"),
        ({"client_id": "other-client"}, "client"),
        ({"drop": ("client_id",)}, "client"),
        ({"drop": ("exp",)}, "exp"),
        ({"drop": ("sub",)}, "sub"),
        ({"drop": ("iss",)}, "iss"),
        ({"drop": ("aud",)}, "aud"),
        ({"drop": ("iat",)}, "iat"),
        ({"headers": {"kid": "k" * 5000}}, "unknown key ID"),
        ({"key": OTHER_KEY}, "Signature"),
        ({"headers": {"kid": "unknown"}}, "unknown key ID"),
        ({"algorithm": "HS256", "key": "x" * 32}, "algorithm"),
        ({"algorithm": "none", "key": None}, "algorithm"),
    ],
)
async def test_bad_tokens_are_rejected_and_logged(token_kwargs, reason, caplog):
    verifier, _ = make_verifier()
    token = make_token(**token_kwargs)
    with caplog.at_level(logging.WARNING, logger="ask_claude_code"):
        assert await verifier.verify_token(token) is None
    assert reason in caplog.text
    assert token not in caplog.text
    assert all(len(record.getMessage()) < 200 for record in caplog.records)


@pytest.mark.anyio
@pytest.mark.parametrize("token", ["", "not-a-jwt", "a.b.c"])
async def test_garbage_is_rejected(token):
    verifier, _ = make_verifier()
    assert await verifier.verify_token(token) is None


@pytest.mark.anyio
async def test_key_fetch_failure_rejects_the_token(caplog):
    source = FakeKeySource(jwks((KEY, KID)))
    source.error = httpx2.ConnectError("down")
    verifier, _ = make_verifier(source)
    with caplog.at_level(logging.ERROR, logger="ask_claude_code"):
        assert await verifier.verify_token(make_token()) is None
    assert "Could not load the issuer's signing keys" in caplog.text


@pytest.mark.anyio
async def test_unknown_key_ids_refetch_at_most_once_per_interval():
    now = [1000.0]
    source = FakeKeySource(jwks((KEY, KID)))
    keys = server.SigningKeys(source, min_refresh_seconds=60, clock=lambda: now[0])
    assert await keys.get(KID) is not None
    assert await keys.get(KID) is not None
    for _ in range(5):
        assert await keys.get("random") is None
    assert source.calls == 1
    now[0] += 61
    source.key_set = jwks((KEY, KID), (OTHER_KEY, "key-2"))
    assert await keys.get("key-2") is not None
    assert source.calls == 2


@pytest.mark.anyio
async def test_keys_are_reloaded_after_max_age_so_retired_keys_stop_working():
    now = [1000.0]
    source = FakeKeySource(jwks((KEY, KID)))
    keys = server.SigningKeys(source, min_refresh_seconds=60, max_age_seconds=3600, clock=lambda: now[0])
    assert await keys.get(KID) is not None
    now[0] += 3601
    source.key_set = jwks((OTHER_KEY, "key-2"))
    assert await keys.get(KID) is None
    assert source.calls == 2


@pytest.mark.anyio
async def test_a_failed_fetch_keeps_cached_keys_and_retries_after_the_interval():
    now = [1000.0]
    source = FakeKeySource(jwks((KEY, KID)))
    keys = server.SigningKeys(source, min_refresh_seconds=60, clock=lambda: now[0])
    assert await keys.get(KID) is not None
    source.error = httpx2.ConnectError("down")
    now[0] += 61
    with pytest.raises(httpx2.ConnectError):
        await keys.get("key-2")
    assert await keys.get(KID) is not None
    source.error = None
    source.key_set = jwks((KEY, KID), (OTHER_KEY, "key-2"))
    now[0] += 61
    assert await keys.get("key-2") is not None


class FakeResponse:
    def __init__(self, body):
        self.body = body

    def raise_for_status(self):
        pass

    def json(self):
        return self.body


@pytest.mark.parametrize(
    "body, message",
    [
        ({"issuer": "https://auth.example.com/", "jwks_uri": "https://auth.example.com/keys"}, "calls itself"),
        ({"issuer": ISSUER, "jwks_uri": "http://auth.example.com/keys"}, "jwks_uri"),
        ({"issuer": ISSUER}, "jwks_uri"),
    ],
)
def test_discovery_rejects_a_mismatched_issuer_or_insecure_keys(body, message):
    with pytest.raises(server.ConfigError, match=message):
        server.discover_jwks_uri(ISSUER, http_get=lambda url, timeout: FakeResponse(body))


def test_discovery_returns_the_key_set_url():
    seen = []

    def http_get(url, timeout):
        seen.append(url)
        return FakeResponse({"issuer": ISSUER, "jwks_uri": f"{ISSUER}/oauth/v2/keys"})

    assert server.discover_jwks_uri(ISSUER, http_get=http_get) == f"{ISSUER}/oauth/v2/keys"
    assert seen == [f"{ISSUER}/.well-known/openid-configuration"]


# --- MCP tools and the HTTP endpoint ---------------------------------------------------------


class StubSession:
    """`slow` questions wait until `release` is set; `fail` questions raise a ToolError."""

    def __init__(self):
        self.questions = []
        self.resets = 0
        self.closed = False
        self.cancelled = 0
        self.release = asyncio.Event()

    async def ask(self, question):
        self.questions.append(question)
        if question.startswith("slow"):
            try:
                await self.release.wait()
            except asyncio.CancelledError:
                self.cancelled += 1
                raise
        if question == "fail":
            raise ToolError("it failed")
        return f"answer to {question}"

    async def reset(self):
        self.resets += 1
        return "reset done"

    async def close(self):
        self.closed = True


@pytest.mark.anyio
async def test_quick_answers_come_back_in_the_same_call():
    jobs = server.BackgroundAsk(StubSession(), reply_within=1)
    assert await jobs.ask("q1") == "answer to q1"
    with pytest.raises(ToolError, match="No request is waiting"):
        await jobs.get_answer()


@pytest.mark.anyio
async def test_slow_answers_are_collected_with_get_answer():
    stub = StubSession()
    jobs = server.BackgroundAsk(stub, reply_within=0.05)
    assert await jobs.ask("slow") == server.STILL_WORKING
    assert await jobs.get_answer() == server.STILL_WORKING
    with pytest.raises(ToolError, match="still working on the previous request"):
        await jobs.ask("another")
    stub.release.set()
    assert await jobs.get_answer() == "answer to slow"
    assert stub.questions == ["slow"]


@pytest.mark.anyio
async def test_a_cancelled_call_leaves_the_work_running():
    stub = StubSession()
    jobs = server.BackgroundAsk(stub, reply_within=5)
    call = asyncio.create_task(jobs.ask("slow"))
    await asyncio.sleep(0.02)
    call.cancel()
    with pytest.raises(asyncio.CancelledError):
        await call
    assert stub.cancelled == 0
    stub.release.set()
    assert await jobs.get_answer() == "answer to slow"


@pytest.mark.anyio
async def test_errors_reach_the_caller_and_unclaimed_answers_are_dropped():
    stub = StubSession()
    jobs = server.BackgroundAsk(stub, reply_within=0.05)
    with pytest.raises(ToolError, match="it failed"):
        await jobs.ask("fail")
    assert await jobs.ask("slow") == server.STILL_WORKING
    stub.release.set()
    await asyncio.sleep(0.01)
    assert await jobs.ask("next") == "answer to next"


@pytest.mark.anyio
async def test_reset_and_close_stop_a_running_job():
    stub = StubSession()
    jobs = server.BackgroundAsk(stub, reply_within=0.05)
    assert await jobs.ask("slow") == server.STILL_WORKING
    assert await jobs.reset() == "reset done"
    assert stub.cancelled == 1
    with pytest.raises(ToolError, match="No request is waiting"):
        await jobs.get_answer()
    assert await jobs.ask("slow again") == server.STILL_WORKING
    await jobs.close()
    assert stub.cancelled == 2
    assert stub.closed


@pytest.mark.anyio
async def test_tools_are_listed_and_validate_input():
    stub = StubSession()
    async with Client(server.build_server(stub)) as client:
        tools = {tool.name: tool for tool in (await client.list_tools()).tools}
        assert set(tools) == {"ask_claude_code", "get_answer", "reset_session"}
        assert tools["ask_claude_code"].annotations.read_only_hint is False
        assert tools["ask_claude_code"].annotations.destructive_hint is True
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


INITIALIZE = {
    "jsonrpc": "2.0",
    "id": 1,
    "method": "initialize",
    "params": {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "t", "version": "1"}},
}
ACCEPT = {"Accept": "application/json, text/event-stream"}


@pytest.mark.anyio
async def test_http_endpoint_requires_a_valid_token(tmp_path):
    stub = StubSession()
    verifier, _ = make_verifier()
    app = server.build_app(make_config(tmp_path), stub, verifier)
    async with serve(app) as base:
        headers = {"Authorization": f"Bearer {make_token()}"}
        async with (
            httpx2.AsyncClient(headers=headers) as http,
            Client(streamable_http_client(f"{base}/mcp", http_client=http)) as client,
        ):
            answer = await client.call_tool("ask_claude_code", {"question": "hi"})
            assert answer.content[0].text == "answer to hi"

        async with httpx2.AsyncClient() as http:
            missing = await http.post(f"{base}/mcp", json=INITIALIZE, headers=ACCEPT)
            assert missing.status_code == 401
            # claude.ai starts sign-in only from a 401 that points at the protected resource metadata.
            metadata_url = "https://box.example.ts.net/.well-known/oauth-protected-resource/mcp"
            assert f'resource_metadata="{metadata_url}"' in missing.headers["www-authenticate"]
            assert (await http.get(f"{base}/mcp", headers=ACCEPT)).status_code == 401
            assert (await http.delete(f"{base}/mcp")).status_code == 401

            for bad in [make_token(sub="someone-else"), make_token(key=OTHER_KEY), "garbage"]:
                rejected = await http.post(
                    f"{base}/mcp", json=INITIALIZE, headers={**ACCEPT, "Authorization": f"Bearer {bad}"}
                )
                assert rejected.status_code == 401

            metadata = (await http.get(f"{base}/.well-known/oauth-protected-resource/mcp")).json()
            assert metadata["resource"] == PUBLIC_URL
            assert metadata["authorization_servers"] == [ISSUER]

            assert (await http.get(f"{base}/")).status_code == 404
            assert (await http.post(f"{base}/mcp/extra", json={})).status_code == 404
    assert stub.questions == ["hi"]
    assert stub.closed


@pytest.mark.anyio
async def test_only_local_and_public_hosts_pass_the_dns_rebinding_check(tmp_path):
    verifier, _ = make_verifier()
    app = server.build_app(make_config(tmp_path), StubSession(), verifier)
    async with serve(app) as base:
        auth = {**ACCEPT, "Authorization": f"Bearer {make_token()}"}
        async with httpx2.AsyncClient() as http:
            for host, status in [
                ("box.example.ts.net", 200),
                ("box.example.ts.net:443", 200),
                ("evil.example.com", 421),
            ]:
                response = await http.post(f"{base}/mcp", json=INITIALIZE, headers={**auth, "Host": host})
                assert response.status_code == status, host
