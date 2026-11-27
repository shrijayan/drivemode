"""Built-in sign-in: the bridge is its own small OAuth server, so no identity provider is needed.

A voice app (claude.ai, ChatGPT) registers itself, sends the user to /login, and the user types the
6-digit code the bridge shows on this computer. Only then is an access token issued.
"""

from __future__ import annotations

import hashlib
import hmac
import html
import json
import logging
import secrets
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

from mcp.server.auth.provider import (
    AccessToken,
    AuthorizationCode,
    AuthorizationParams,
    AuthorizeError,
    RefreshToken,
    RegistrationError,
    TokenError,
    construct_redirect_uri,
)
from mcp.shared.auth import OAuthClientInformationFull, OAuthToken
from starlette.requests import Request
from starlette.responses import HTMLResponse, RedirectResponse, Response

from .config import LOCAL_HOSTS, write_private_json

log = logging.getLogger(__name__)

SCOPE = "mcp"
OWNER = "owner"
LOGIN_PATH = "/login"
ACCESS_TOKEN_SECONDS = 3600
REFRESH_TOKEN_SECONDS = 30 * 86400
AUTH_CODE_SECONDS = 300
LOGIN_SECONDS = 300
ATTEMPTS_PER_LOGIN = 3
# Wrong codes in total before sign-in locks until restart: caps an attacker's lifetime odds at 10 in a million.
MAX_FAILED_CODES = 10
MAX_PENDING_LOGINS = 10
MAX_CLIENTS = 100
MAX_FORM_BYTES = 2048
SECURITY_HEADERS = {
    "Cache-Control": "no-store",
    "X-Frame-Options": "DENY",
    "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; frame-ancestors 'none'",
    "Referrer-Policy": "no-referrer",
}

ShowCode = Callable[[str, str], None]  # (client name, code)


def token_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


@dataclass
class PendingLogin:
    client_id: str
    client_name: str
    params: AuthorizationParams
    code: str
    expires_at: float
    attempts_left: int = ATTEMPTS_PER_LOGIN


class AuthStore:
    """Registered apps and hashed tokens, kept in a file only the owner can read.

    The file is the source of truth: `logout` and `token` change it from another process, so every
    read and write first reloads it when it changed on disk.
    """

    def __init__(self, path: Path) -> None:
        self._path = path
        self._stamp: tuple[int, int] | None = None
        self.clients: dict[str, dict[str, Any]] = {}
        self.access: dict[str, dict[str, Any]] = {}
        self.refresh: dict[str, dict[str, Any]] = {}
        self.sync()

    def sync(self) -> None:
        stamp = self._file_stamp()
        if stamp == self._stamp and stamp is not None:
            return
        data = json.loads(self._path.read_text(encoding="utf-8")) if stamp is not None else {}
        self.clients = data.get("clients", {})
        self.access = data.get("access", {})
        self.refresh = data.get("refresh", {})
        self._stamp = stamp

    def save(self) -> None:
        now = time.time()
        for table in (self.access, self.refresh):
            for key in [k for k, v in table.items() if v["expires_at"] is not None and v["expires_at"] < now]:
                del table[key]
        write_private_json(self._path, {"clients": self.clients, "access": self.access, "refresh": self.refresh})
        self._stamp = self._file_stamp()

    def _file_stamp(self) -> tuple[int, int] | None:
        try:
            info = self._path.stat()
        except FileNotFoundError:
            return None
        return info.st_mtime_ns, info.st_size

    def sign_out_everyone(self) -> None:
        self.clients.clear()
        self.access.clear()
        self.refresh.clear()
        self.save()


class BuiltInAuth:
    """OAuthAuthorizationServerProvider for the MCP SDK, with one user: the owner of this computer."""

    def __init__(
        self,
        store: AuthStore,
        *,
        issuer_url: str,
        resource_url: str,
        allowed_redirect_hosts: tuple[str, ...],
        show_code: ShowCode,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self._store = store
        self._issuer = issuer_url
        self._resource = resource_url
        self._redirect_hosts = frozenset(allowed_redirect_hosts)
        self._show_code = show_code
        self._clock = clock
        self._pending: dict[str, PendingLogin] = {}
        self._codes: dict[str, AuthorizationCode] = {}
        self._failed_codes = 0

    # --- client registration -------------------------------------------------------------

    async def get_client(self, client_id: str) -> OAuthClientInformationFull | None:
        self._store.sync()
        data = self._store.clients.get(client_id)
        return OAuthClientInformationFull.model_validate(data) if data else None

    async def register_client(self, client_info: OAuthClientInformationFull) -> None:
        for uri in client_info.redirect_uris or []:
            if not self.redirect_allowed(str(uri)):
                log.warning("Refused to register an app with redirect %s", urlsplit(str(uri)).hostname)
                raise RegistrationError("invalid_redirect_uri", "This redirect address is not allowed.")
        self._store.sync()
        if len(self._store.clients) >= MAX_CLIENTS:
            self._drop_unused_clients()
        if len(self._store.clients) >= MAX_CLIENTS:
            raise RegistrationError("invalid_client_metadata", "Too many apps are registered.")
        self._store.clients[client_info.client_id] = client_info.model_dump(mode="json", exclude_none=True)
        self._store.save()
        log.info("Registered app %r", _short(client_info.client_name or client_info.client_id))

    def redirect_allowed(self, uri: str) -> bool:
        parts = urlsplit(uri)
        if parts.hostname not in self._redirect_hosts:
            return False
        return parts.scheme == "https" or (parts.scheme == "http" and parts.hostname in LOCAL_HOSTS)

    # --- authorization: the /login page --------------------------------------------------

    async def authorize(self, client: OAuthClientInformationFull, params: AuthorizationParams) -> str:
        if not self.redirect_allowed(str(params.redirect_uri)):
            raise AuthorizeError("unauthorized_client", "This redirect address is not allowed.")
        self._drop_expired_logins()
        if len(self._pending) >= MAX_PENDING_LOGINS:
            del self._pending[next(iter(self._pending))]
        request_id = secrets.token_urlsafe(24)
        name = client.client_name or "an app"
        code = f"{secrets.randbelow(10**6):06d}"
        self._pending[request_id] = PendingLogin(client.client_id, name, params, code, self._clock() + LOGIN_SECONDS)
        self._show_code(name, code)
        return f"{self._issuer}{LOGIN_PATH}?request={request_id}"

    async def login_page(self, request: Request) -> Response:
        if request.method == "GET":
            pending = self._pending.get(request.query_params.get("request", ""))
            if pending is None or pending.expires_at < self._clock():
                return _page("This sign-in link has expired. Go back to the app and connect again.", status=400)
            return _page(_login_form(request.query_params["request"], pending.client_name))
        if int(request.headers.get("content-length") or MAX_FORM_BYTES + 1) > MAX_FORM_BYTES:
            return _page("Request too large.", status=413)
        form = parse_qs((await request.body()).decode("utf-8", "replace"))
        request_id = (form.get("request") or [""])[0]
        typed = (form.get("code") or [""])[0].strip().replace(" ", "")
        return self._check_code(request_id, typed)

    def _check_code(self, request_id: str, typed: str) -> Response:
        if self._failed_codes >= MAX_FAILED_CODES:
            log.error("Sign-in is locked after %d wrong codes. Restart the bridge to unlock it.", MAX_FAILED_CODES)
            return _page("Sign-in is locked. Restart the bridge on your computer, then try again.", status=429)
        pending = self._pending.get(request_id)
        if pending is None or pending.expires_at < self._clock():
            return _page("This sign-in link has expired. Go back to the app and connect again.", status=400)
        if not hmac.compare_digest(typed.encode(), pending.code.encode()):
            self._failed_codes += 1
            pending.attempts_left -= 1
            log.warning(
                "Wrong sign-in code for %r (%d wrong in total)", _short(pending.client_name), self._failed_codes
            )
            if pending.attempts_left <= 0:
                del self._pending[request_id]
                return _page("Too many wrong codes. Go back to the app and connect again.", status=400)
            return _page(_login_form(request_id, pending.client_name, wrong=True), status=400)
        del self._pending[request_id]
        code = secrets.token_urlsafe(32)
        params = pending.params
        self._codes[code] = AuthorizationCode(
            code=code,
            scopes=params.scopes or [SCOPE],
            expires_at=self._clock() + AUTH_CODE_SECONDS,
            client_id=pending.client_id,
            code_challenge=params.code_challenge,
            redirect_uri=params.redirect_uri,
            redirect_uri_provided_explicitly=params.redirect_uri_provided_explicitly,
            resource=self._resource,
            subject=OWNER,
        )
        log.info("Signed in %r", _short(pending.client_name))
        target = construct_redirect_uri(str(params.redirect_uri), code=code, state=params.state, iss=self._issuer)
        return RedirectResponse(target, status_code=302, headers=SECURITY_HEADERS)

    # --- tokens ----------------------------------------------------------------------------

    async def load_authorization_code(
        self, client: OAuthClientInformationFull, authorization_code: str
    ) -> AuthorizationCode | None:
        code = self._codes.get(authorization_code)
        return code if code is not None and code.client_id == client.client_id else None

    async def exchange_authorization_code(
        self, client: OAuthClientInformationFull, authorization_code: AuthorizationCode
    ) -> OAuthToken:
        self._codes.pop(authorization_code.code, None)
        return self._issue(client.client_id, authorization_code.scopes)

    async def load_refresh_token(self, client: OAuthClientInformationFull, refresh_token: str) -> RefreshToken | None:
        self._store.sync()
        entry = self._store.refresh.get(token_hash(refresh_token))
        if entry is None or entry["client_id"] != client.client_id or entry["expires_at"] < self._clock():
            return None
        return RefreshToken(
            token=refresh_token,
            client_id=entry["client_id"],
            scopes=entry["scopes"],
            expires_at=int(entry["expires_at"]),
            resource=self._resource,
            subject=OWNER,
        )

    async def exchange_refresh_token(
        self, client: OAuthClientInformationFull, refresh_token: RefreshToken, scopes: list[str]
    ) -> OAuthToken:
        self._store.sync()
        if self._store.refresh.pop(token_hash(refresh_token.token), None) is None:
            raise TokenError("invalid_grant", "This refresh token was revoked.")
        return self._issue(client.client_id, scopes or refresh_token.scopes)

    async def load_access_token(self, token: str) -> AccessToken | None:
        self._store.sync()
        entry = self._store.access.get(token_hash(token))
        if entry is None or (entry["expires_at"] is not None and entry["expires_at"] < self._clock()):
            return None
        return AccessToken(
            token=token,
            client_id=entry["client_id"],
            scopes=entry["scopes"],
            expires_at=None if entry["expires_at"] is None else int(entry["expires_at"]),
            resource=self._resource,
            subject=OWNER,
        )

    async def revoke_token(self, token: AccessToken | RefreshToken) -> None:
        self._store.sync()
        key = token_hash(token.token)
        self._store.access.pop(key, None)
        self._store.refresh.pop(key, None)
        self._store.save()

    def create_personal_token(self) -> str:
        """A token that does not expire, for MCP clients that let you set an Authorization header."""
        token = secrets.token_urlsafe(32)
        self._store.sync()
        self._store.access[token_hash(token)] = {"client_id": "personal", "scopes": [SCOPE], "expires_at": None}
        self._store.save()
        return token

    def _issue(self, client_id: str, scopes: list[str]) -> OAuthToken:
        access, refresh = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
        now = self._clock()
        self._store.sync()
        self._store.access[token_hash(access)] = {
            "client_id": client_id,
            "scopes": scopes,
            "expires_at": now + ACCESS_TOKEN_SECONDS,
        }
        self._store.refresh[token_hash(refresh)] = {
            "client_id": client_id,
            "scopes": scopes,
            "expires_at": now + REFRESH_TOKEN_SECONDS,
        }
        self._store.save()
        return OAuthToken(
            access_token=access,
            token_type="Bearer",
            expires_in=ACCESS_TOKEN_SECONDS,
            refresh_token=refresh,
            scope=" ".join(scopes),
        )

    def _drop_expired_logins(self) -> None:
        now = self._clock()
        for key in [k for k, p in self._pending.items() if p.expires_at < now]:
            del self._pending[key]

    def _drop_unused_clients(self) -> None:
        used = {e["client_id"] for e in [*self._store.access.values(), *self._store.refresh.values()]}
        for client_id in [c for c in self._store.clients if c not in used]:
            del self._store.clients[client_id]


def _short(text: str) -> str:
    return text[:60]


def _login_form(request_id: str, client_name: str, *, wrong: bool = False) -> str:
    note = '<p class="err">That code was wrong. Try again.</p>' if wrong else ""
    return f"""<h1>Connect {html.escape(client_name)}?</h1>
<p>Type the 6-digit code shown on your computer, where Voice Agent Bridge is running.</p>
{note}<form method="post" action="{LOGIN_PATH}">
<input type="hidden" name="request" value="{html.escape(request_id)}">
<input name="code" inputmode="numeric" autocomplete="one-time-code" maxlength="7" required autofocus>
<button type="submit">Connect</button></form>
<p class="small">Only connect if you started this from your own Claude or ChatGPT account.</p>"""


def _page(body: str, *, status: int = 200) -> HTMLResponse:
    if not body.startswith("<"):
        body = f"<p>{html.escape(body)}</p>"
    document = f"""<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1"><title>Voice Agent Bridge</title>
<style>body{{font:17px system-ui,sans-serif;max-width:28rem;margin:3rem auto;padding:0 1rem;color:#222}}
input{{font-size:1.6rem;letter-spacing:.3em;width:9ch;padding:.3rem}}button{{font-size:1.1rem;margin-left:.5rem;padding:.4rem 1rem}}
.err{{color:#b00}}.small{{color:#666;font-size:.85rem}}</style></head><body>{body}</body></html>"""
    return HTMLResponse(document, status_code=status, headers=SECURITY_HEADERS)
