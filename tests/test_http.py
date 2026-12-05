"""The whole sign-in flow and the MCP tools, over real HTTP, with a fake agent."""

import asyncio
import base64
import hashlib
import secrets
import time
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import httpx2
import pytest
import uvicorn
from conftest import FakeBackend, make_manager, owner_only
from mcp import Client
from mcp.client.streamable_http import streamable_http_client

from handsfri.auth import MAX_FAILED_CODES, AuthStore, BuiltInAuth
from handsfri.backends import SessionInfo
from handsfri.config import config_from_dict
from handsfri.server import build_app

pytestmark = pytest.mark.anyio

PUBLIC_URL = "https://box.example.ts.net/mcp"
ISSUER = "https://box.example.ts.net"
CALLBACK = "https://claude.ai/api/mcp/auth_callback"
ACCEPT = {"Accept": "application/json, text/event-stream"}
INITIALIZE = {
    "jsonrpc": "2.0",
    "id": 1,
    "method": "initialize",
    "params": {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "t", "version": "1"}},
}


class Bridge:
    def __init__(self, tmp_path: Path, backend: FakeBackend | None = None):
        self.codes: list[str] = []
        self.backend = backend or FakeBackend()
        self.config = config_from_dict({"public_url": PUBLIC_URL, "home_dir": str(tmp_path)})
        self.store_path = tmp_path / "auth.json"
        self.auth = self.make_auth()
        self.manager = make_manager(self.backend)
        self.app = build_app(self.config, self.manager, self.backend, self.auth)

    def make_auth(self):
        return BuiltInAuth(
            AuthStore(self.store_path),
            issuer_url=self.config.issuer_url,
            resource_url=self.config.public_url,
            allowed_redirect_hosts=self.config.allowed_redirect_hosts,
            show_code=lambda name, code: self.codes.append(code),
        )


@asynccontextmanager
async def serve(app):
    config = uvicorn.Config(app, host="127.0.0.1", port=0, access_log=False, log_level="warning")
    server = uvicorn.Server(config)
    task = asyncio.create_task(server.serve())
    while not server.started:
        await asyncio.sleep(0.01)
    port = server.servers[0].sockets[0].getsockname()[1]
    try:
        yield f"http://127.0.0.1:{port}"
    finally:
        server.should_exit = True
        await task


def pkce():
    verifier = secrets.token_urlsafe(40)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
    return verifier, challenge


async def register(http, base, redirect=CALLBACK, name="Claude"):
    return await http.post(
        f"{base}/register",
        json={"redirect_uris": [redirect], "client_name": name, "token_endpoint_auth_method": "none"},
    )


async def start_login(http, base, client_id, challenge):
    response = await http.get(
        f"{base}/authorize",
        params={
            "response_type": "code",
            "client_id": client_id,
            "redirect_uri": CALLBACK,
            "code_challenge": challenge,
            "code_challenge_method": "S256",
            "state": "xyz",
            "resource": PUBLIC_URL,
        },
    )
    assert response.status_code == 302, response.text
    location = urlsplit(response.headers["location"])
    assert f"{location.scheme}://{location.netloc}{location.path}" == f"{ISSUER}/login"
    return parse_qs(location.query)["request"][0]


async def sign_in(http, base):
    """Register, approve with the code shown on the computer, and return the tokens."""
    client_id = (await register(http, base)).json()["client_id"]
    verifier, challenge = pkce()
    request_id = await start_login(http, base, client_id, challenge)
    return client_id, verifier, request_id


async def submit(http, base, request_id, code):
    return await http.post(f"{base}/login", data={"request": request_id, "code": code})


async def exchange(http, base, client_id, code, verifier):
    return await http.post(
        f"{base}/token",
        data={
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": CALLBACK,
            "client_id": client_id,
            "code_verifier": verifier,
            "resource": PUBLIC_URL,
        },
    )


async def full_sign_in(bridge, http, base):
    client_id, verifier, request_id = await sign_in(http, base)
    approved = await submit(http, base, request_id, bridge.codes[-1])
    code = parse_qs(urlsplit(approved.headers["location"]).query)["code"][0]
    tokens = (await exchange(http, base, client_id, code, verifier)).json()
    return client_id, tokens


async def test_unauthenticated_requests_point_to_sign_in(tmp_path):
    bridge = Bridge(tmp_path)
    async with serve(bridge.app) as base, httpx2.AsyncClient() as http:
        missing = await http.post(f"{base}/mcp", json=INITIALIZE, headers=ACCEPT)
        assert missing.status_code == 401
        assert (
            f'resource_metadata="{ISSUER}/.well-known/oauth-protected-resource/mcp"'
            in missing.headers["www-authenticate"]
        )
        bad = await http.post(f"{base}/mcp", json=INITIALIZE, headers={**ACCEPT, "Authorization": "Bearer nope"})
        assert bad.status_code == 401
        resource = (await http.get(f"{base}/.well-known/oauth-protected-resource/mcp")).json()
        assert resource["resource"] == PUBLIC_URL and resource["authorization_servers"] == [ISSUER]
        server = (await http.get(f"{base}/.well-known/oauth-authorization-server")).json()
        assert server["registration_endpoint"] == f"{ISSUER}/register"
        assert server["code_challenge_methods_supported"] == ["S256"]


async def test_sign_in_with_the_code_then_use_the_tools(tmp_path):
    bridge = Bridge(tmp_path)
    async with serve(bridge.app) as base, httpx2.AsyncClient() as http:
        client_id, verifier, request_id = await sign_in(http, base)
        page = await http.get(f"{base}/login", params={"request": request_id})
        assert page.status_code == 200 and "Connect Claude?" in page.text
        assert page.headers["x-frame-options"] == "DENY" and page.headers["cache-control"] == "no-store"
        assert len(bridge.codes) == 1 and bridge.codes[0].isdigit() and len(bridge.codes[0]) == 6

        wrong = "000000" if bridge.codes[0] != "000000" else "111111"
        assert (await submit(http, base, request_id, wrong)).status_code == 400
        approved = await submit(http, base, request_id, bridge.codes[0])
        assert approved.status_code == 302
        target = urlsplit(approved.headers["location"])
        assert f"{target.scheme}://{target.netloc}{target.path}" == CALLBACK
        query = parse_qs(target.query)
        assert query["state"] == ["xyz"] and query["iss"] == [ISSUER]
        assert (await submit(http, base, request_id, bridge.codes[0])).status_code == 400  # used up

        tokens = (await exchange(http, base, client_id, query["code"][0], verifier)).json()
        assert tokens["token_type"] == "Bearer" and tokens["refresh_token"]
        assert (await exchange(http, base, client_id, query["code"][0], verifier)).status_code == 400  # one use

        headers = {"Authorization": f"Bearer {tokens['access_token']}"}
        async with (
            httpx2.AsyncClient(headers=headers) as authed,
            Client(streamable_http_client(f"{base}/mcp", http_client=authed)) as client,
        ):
            names = {tool.name for tool in (await client.list_tools()).tools}
            assert names == {"start_task", "check_tasks", "reply_to_task", "approve_task", "stop_task", "find_sessions"}
            answer = await client.call_tool(
                "start_task", {"request": "  what is in my health repo?  ", "topic": " health  repo "}
            )
            text = answer.content[0].text
            assert text.startswith('Task 1 (home, "health repo") is done: answer to what is in my health repo?\n')
            assert "reply_to_task" in text
            empty = await client.call_tool("start_task", {"request": " ", "topic": "x"})
            assert empty.is_error and "empty" in empty.content[0].text
            untitled = await client.call_tool("start_task", {"request": "hi"})
            assert untitled.is_error and "topic" in untitled.content[0].text
            missing = await client.call_tool("check_tasks", {"task_id": 7})
            assert missing.is_error and "no task 7" in missing.content[0].text


async def test_logout_and_token_from_the_cli_reach_a_running_bridge(tmp_path):
    bridge = Bridge(tmp_path)
    async with serve(bridge.app) as base, httpx2.AsyncClient() as http:
        client_id, tokens = await full_sign_in(bridge, http, base)
        cli_token = bridge.make_auth().create_personal_token()  # `handsfri token`, another process
        assert await bridge.auth.load_access_token(cli_token) is not None

        AuthStore(bridge.store_path).sign_out_everyone()  # `handsfri logout`
        for token in (tokens["access_token"], cli_token):
            rejected = await http.post(
                f"{base}/mcp", json=INITIALIZE, headers={**ACCEPT, "Authorization": f"Bearer {token}"}
            )
            assert rejected.status_code == 401
        refresh = {"grant_type": "refresh_token", "refresh_token": tokens["refresh_token"], "client_id": client_id}
        assert (await http.post(f"{base}/token", data=refresh)).status_code in (400, 401)

        await register(http, base)  # the running bridge writes the file again
    assert await bridge.make_auth().load_access_token(tokens["access_token"]) is None


async def test_refresh_rotates_and_tokens_survive_a_restart(tmp_path):
    bridge = Bridge(tmp_path)
    async with serve(bridge.app) as base, httpx2.AsyncClient() as http:
        client_id, tokens = await full_sign_in(bridge, http, base)
        refresh = {"grant_type": "refresh_token", "refresh_token": tokens["refresh_token"], "client_id": client_id}
        renewed = await http.post(f"{base}/token", data=refresh)
        assert renewed.status_code == 200 and renewed.json()["access_token"] != tokens["access_token"]
        assert (await http.post(f"{base}/token", data=refresh)).status_code == 400  # rotated
    restarted = bridge.make_auth()
    assert await restarted.load_access_token(renewed.json()["access_token"]) is not None
    assert "access_token" not in bridge.store_path.read_text()
    assert tokens["access_token"] not in bridge.store_path.read_text()
    assert owner_only(bridge.store_path)


async def test_expired_tokens_are_refused(tmp_path):
    bridge = Bridge(tmp_path)
    async with serve(bridge.app) as base, httpx2.AsyncClient() as http:
        _, tokens = await full_sign_in(bridge, http, base)
    later = bridge.make_auth()
    later._clock = lambda: time.time() + 7200
    assert await later.load_access_token(tokens["access_token"]) is None


async def test_only_allowed_redirects_can_register(tmp_path):
    bridge = Bridge(tmp_path)
    async with serve(bridge.app) as base, httpx2.AsyncClient() as http:
        for redirect in ["https://evil.example/cb", "http://claude.ai/cb", "https://claude.ai.evil.example/cb"]:
            refused = await register(http, base, redirect=redirect)
            assert refused.status_code == 400, redirect
            assert refused.json()["error"] == "invalid_redirect_uri"
        assert (await register(http, base, redirect="http://localhost:6274/oauth/callback")).status_code == 201
        chatgpt = "https://chatgpt.com/connector/oauth/abc123"
        assert (await register(http, base, redirect=chatgpt, name="ChatGPT")).status_code == 201


async def test_app_names_are_escaped_on_the_login_page(tmp_path):
    bridge = Bridge(tmp_path)
    async with serve(bridge.app) as base, httpx2.AsyncClient() as http:
        client_id = (await register(http, base, name="<script>alert(1)</script>")).json()["client_id"]
        request_id = await start_login(http, base, client_id, pkce()[1])
        page = await http.get(f"{base}/login", params={"request": request_id})
        assert "<script>" not in page.text and "&lt;script&gt;" in page.text


async def test_sign_in_locks_after_too_many_wrong_codes(tmp_path):
    bridge = Bridge(tmp_path)
    async with serve(bridge.app) as base, httpx2.AsyncClient() as http:
        for _ in range(MAX_FAILED_CODES):
            _, _, request_id = await sign_in(http, base)
            wrong = "000000" if bridge.codes[-1] != "000000" else "111111"
            assert (await submit(http, base, request_id, wrong)).status_code == 400
        _, _, request_id = await sign_in(http, base)
        locked = await submit(http, base, request_id, bridge.codes[-1])
        assert locked.status_code == 429


async def test_expired_and_unknown_login_links(tmp_path):
    bridge = Bridge(tmp_path)
    async with serve(bridge.app) as base, httpx2.AsyncClient() as http:
        assert (await http.get(f"{base}/login", params={"request": "nope"})).status_code == 400
        _, _, request_id = await sign_in(http, base)
        bridge.auth._clock = lambda: time.time() + 600
        assert (await submit(http, base, request_id, bridge.codes[-1])).status_code == 400
        big = await http.post(f"{base}/login", content=b"x" * 5000)
        assert big.status_code == 413


async def test_dns_rebinding_check(tmp_path):
    bridge = Bridge(tmp_path)
    token = bridge.auth.create_personal_token()
    async with serve(bridge.app) as base, httpx2.AsyncClient() as http:
        auth = {**ACCEPT, "Authorization": f"Bearer {token}"}
        for host, status in [("box.example.ts.net", 200), ("box.example.ts.net:443", 200), ("evil.example", 421)]:
            response = await http.post(f"{base}/mcp", json=INITIALIZE, headers={**auth, "Host": host})
            assert response.status_code == status, host


async def test_find_and_continue_an_earlier_session(tmp_path):
    backend = FakeBackend()
    now = time.time()
    project = tmp_path / "finance"
    project.mkdir()
    backend.listed = [
        SessionInfo("aaaa1111-0000", "Finance platform", project, now - 3600, "Should I use Postgres or SQLite?"),
        SessionInfo("bbbb2222-0000", "Health notes", tmp_path, now - 30, "Done."),
        SessionInfo("cccc3333-0000", "CEO deck", tmp_path, now - 30, "Done."),
    ]
    bridge = Bridge(tmp_path, backend)
    token = bridge.auth.create_personal_token()
    async with (
        serve(bridge.app) as base,
        httpx2.AsyncClient(headers={"Authorization": f"Bearer {token}"}) as http,
        Client(streamable_http_client(f"{base}/mcp", http_client=http)) as client,
    ):
        listed = (await client.call_tool("find_sessions", {"search": "finance"})).content[0].text
        assert listed == (
            "Session aaaa1111: Finance platform (finance), active 60 minutes ago. "
            "Last it said: Should I use Postgres or SQLite?"
        )

        async def start(request, session):
            return await client.call_tool("start_task", {"request": request, "topic": "db", "session": session})

        resumed = (await start("Postgres", "aaaa1111")).content[0]
        assert resumed.text.startswith(
            "Continuing your earlier session 'Finance platform'. Task 1 (finance, \"db\") is done: answer to Postgres\n"
        )
        assert backend.sessions[0].resume == "aaaa1111-0000" and not backend.sessions[0].fork

        live = (await start("status?", "bbbb")).content[0].text
        assert "may still be open in a terminal, so I am continuing a copy" in live
        assert backend.sessions[1].fork

        backend.own_idle.add("cccc3333-0000")  # one of the bridge's own, idle: continued itself
        ours = (await start("next slide", "cccc")).content[0].text
        assert ours.startswith("Continuing your earlier session 'CEO deck'.") and not backend.sessions[2].fork

        unknown = await start("x", "zzzz")
        assert unknown.is_error and "no recent session" in unknown.content[0].text


async def test_hooks_endpoint_needs_the_per_start_secret(tmp_path):
    class HookBackend(FakeBackend):
        async def handle_hook(self, event):
            return {"seen": event["hook_event_name"]}

    backend = HookBackend()
    config = config_from_dict({"public_url": PUBLIC_URL, "home_dir": str(tmp_path)})
    app = build_app(config, make_manager(backend), backend, Bridge(tmp_path).auth, hook_secret="s3cret-value")
    async with serve(app) as base, httpx2.AsyncClient() as http:
        event = {"hook_event_name": "Stop"}
        assert (await http.post(f"{base}/hooks", json=event)).status_code == 403
        wrong = await http.post(f"{base}/hooks", json=event, headers={"X-Bridge-Secret": "guess"})
        assert wrong.status_code == 403
        right = await http.post(f"{base}/hooks", json=event, headers={"X-Bridge-Secret": "s3cret-value"})
        assert right.status_code == 200 and right.json() == {"seen": "Stop"}
        bad = await http.post(f"{base}/hooks", content=b"[1]", headers={"X-Bridge-Secret": "s3cret-value"})
        assert bad.status_code == 400
