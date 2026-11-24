# Agent instructions

A single-file MCP server (`server.py`) that lets claude.ai ask read-only questions about a local
codebase through one long-lived Claude Code session (Claude Agent SDK). Setup is in `README.md`.

## Commands

- Run: `uv run server.py` (reads `.env` next to `server.py`)
- Test: `uv run pytest`
- Lint and format: `ruff check . && ruff format .`

## Invariants (tests cover them; do not weaken)

- Claude Code options: `tools=["Read", "Grep", "Glob"]`, `permission_mode="dontAsk"`, no `allowed_tools`,
  `verbatim_prompts=True`, `setting_sources=[]`, `strict_mcp_config=True`, auto memory off.
  A bare allow rule such as `"Read"` approves reads
  anywhere on disk, and without `verbatim_prompts` an `@/any/path` in a question makes Claude Code read
  that file (outside the project too) and `/commands` run. Both were verified live.
- `PROJECT_DIR` may be broad (`~` or `/`, the owner's choice); `main()` then logs a warning. The
  home-folder secret stores in `SECRET_FILE_RULES` (`~/.ssh`, `~/.config`, `~/Library`, shell
  history and others) must stay denied; the `~/` rule form was verified live with `PROJECT_DIR=/`.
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
- Every `ResultMessage` passes through `_cost_of` (cost is cumulative per session). A turn that is
  abandoned (timeout or cancelled call) is interrupted and drained at the same time (`_stop_turn`).
- One `ClaudeSDKClient` is shared under an `asyncio.Lock`. Using it from different tasks is fine with
  claude-agent-sdk 0.2.x (detached reader tasks); the "same async context" caveat in its docstring is stale.
- `mcp` is 2.x: the server class is `MCPServer` (FastMCP was renamed).
