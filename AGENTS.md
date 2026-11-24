# Agent instructions

A single-file MCP server (`server.py`) that lets claude.ai hand questions and tasks to one
long-lived Claude Code session (Claude Agent SDK) with full access to the owner's computer. Setup is
in `README.md`.

## Commands

- Run: `uv run server.py` (reads `.env` next to `server.py`)
- Test: `uv run pytest`
- Lint and format: `ruff check . && ruff format .`

## Invariants (tests cover them; do not weaken)

- Full access is the owner's explicit decision (2026-11-25): all Claude Code tools
  (`tools` preset `claude_code`), `permission_mode="bypassPermissions"`, no deny rules, no sandbox.
  Do not add restrictions without asking the owner. Login (Zitadel, MFA, one user) is the only lock,
  so never weaken the auth invariants below.
- Kept on purpose: `verbatim_prompts=True` (no `@file` attachments or `/commands` from request text),
  `setting_sources=[]` and `strict_mcp_config=True` (the owner's local hooks, plugins and MCP servers
  are not loaded), auto memory off. `PROJECT_DIR` is only the starting folder.
- Auth is Zitadel OAuth; this server is only a resource server (no `auth_server_provider`, which the
  MCP SDK discourages). `ZitadelTokenVerifier` accepts only RS256 JWTs and checks signature, `iss`,
  `aud` (Zitadel project ID), `client_id`/`azp`, `exp` and `sub == ALLOWED_USER_ID`. Zitadel ignores
  the RFC 8707 `resource` parameter, so `validate_token_resource=False` and the audience check stands
  in for it. Unknown key IDs refetch Zitadel's keys at most once per `JWKS_MIN_REFRESH_SECONDS`, and
  cached keys expire after `JWKS_MAX_AGE_SECONDS` so retired keys stop working.
- claude.ai needs a `401` with `WWW-Authenticate: Bearer resource_metadata=...`, and the metadata's
  `resource` must equal `PUBLIC_URL` exactly (the connector URL). Tests cover both.
- Access tokens never reach a log; rejections log only the reason.
- The DNS-rebinding check allows only localhost and `PUBLIC_URL`'s host.
- No tool call may run past `REPLY_WITHIN_SECONDS` (25 s): claude.ai cancelled calls at ~29 s in
  practice, though its docs say 240 s. `BackgroundAsk` runs each request as a task; `get_answer`
  collects it, and only `reset_session` or shutdown cancels it.
- Every `ResultMessage` passes through `_cost_of` (cost is cumulative per session). A turn that is
  abandoned (timeout or cancelled call) is interrupted and drained at the same time (`_stop_turn`).
- One `ClaudeSDKClient` is shared under an `asyncio.Lock`. Using it from different tasks is fine with
  claude-agent-sdk 0.2.x (detached reader tasks); the "same async context" caveat in its docstring is stale.
- `mcp` is 2.x: the server class is `MCPServer` (FastMCP was renamed).
