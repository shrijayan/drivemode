# Agent instructions

Handsfri: an MCP server (package `handsfri/`) that lets the Claude app's voice
mode hand work to Claude Code on the owner's computer. Start with [README.md](README.md) and
[docs/index.md](docs/index.md).

## Commands

- Run: `uv run handsfri run` (settings from `handsfri setup`;
  `HANDSFRI_HOME` overrides the settings folder)
- Test: `uv run pytest`
- Lint and format: `uv run ruff check . && uv run ruff format .`
- Commits: conventional commits (`feat:`, `fix:`, `docs:`, `chore:`); release-please derives the
  version from them. Never edit versions or `CHANGELOG.md` by hand.

## Invariants (tests cover them; do not weaken)

- MCP tools never talk to Claude Code directly; they use `TaskManager` and the `Backend` /
  `AgentSession` interfaces in `handsfri/backends/base.py`. A new agent is a new backend.
- No tool call waits longer than `reply_within_seconds` (max 25): claude.ai cancelled calls at about
  29 s in practice. Work keeps running in a background task; a cancelled call never stops it.
- A question that waits for a yes or no is repeated by `check_tasks` until it is answered. A task
  keeps a queue of questions (parallel tool calls); stop and timeout answer all of them with no.
- Permission sentences are never truncated: one that is too long to read out is refused
  (`describe_request` returns None), so a spoken yes always covers the whole command.
- `auth.json` is the source of truth for apps and tokens; `AuthStore.sync()` runs before every read
  and write so the CLI's `logout` and `token` reach a running bridge.
- Default backend is `claude_bg.py`: real `claude --bg` sessions with bridge hooks in `--settings`.
  A follow-up must `claude stop` first and resume **without flags** (flags or no stop start a copy;
  verified live). A follow-up sent while a task works goes in as `additionalContext` of the next
  main-agent PreToolUse (never a subagent's: those carry `agent_id`); what is left is sent after the turn.
  A resume without flags that prints another session ID is a copy without the hooks: stop it and
  relaunch with flags (seen live). A turn whose session is `done`/`stopped` twice without a Stop hook
  fails; "still working" must mean a live turn.
- `TaskManager` reloads `tasks.json` at start, so task numbers survive a self-update. `/hooks` requires the per-start secret from `hook.json` (the tunnel exposes the
  path). When the bridge is down the hook denies PreToolUse. Request text is neutralised
  (`spoken_text`). Untrusted folders fall back to the SDK backend.
- Access modes (SDK backend; the background backend decides the same way in its PreToolUse hook): `full` = `bypassPermissions`; `read-only` = only Read/Grep/Glob with `dontAsk` and no
  own setup; `ask` = `default` mode plus a `PreToolUse` hook that forces "ask" for every tool outside
  `FREE_IN_ASK_MODE`, because the owner's own allow rules or `defaultMode` would otherwise skip the
  voice question (seen live). `SECRET_FILE_RULES` are denied in `ask` and `read-only`.
- `verbatim_prompts=True` in every mode: request text never attaches `@files` or runs `/commands`.
- `AskUserQuestion` and `ExitPlanMode` are disallowed: nobody is at the screen. Claude asks in its
  answer text instead.
- A session active in the last 10 minutes is continued as a fork (it may be open in a terminal);
  older ones are resumed in place. Exception, checked first: a background session the bridge started
  (its hook command in `respawnFlags` of Claude Code's `jobs/<id>/state.json`) that is not working is
  stopped and resumed in place without flags.
- Sign-in: `BuiltInAuth` is the only way to a token. Redirects only to `allowed_redirect_hosts`
  (https, or http for localhost). Tokens are stored as SHA-256 hashes in a 0600 file. After
  `MAX_FAILED_CODES` wrong codes, sign-in locks until restart. App names are HTML-escaped on the
  login page. Tokens and codes never go to the log (the code is printed to stderr for the owner).
- Every `ResultMessage` passes through `_cost_of` (cost is cumulative per session). An abandoned turn
  is interrupted and drained at the same time (`ClaudeSession.interrupt`).
- `mcp` is 2.x: the server class is `MCPServer` (FastMCP was renamed).

## Docs

Durable facts live in `docs/` (layout in [docs/index.md](docs/index.md)). Update the affected doc in
the same change as the code.
