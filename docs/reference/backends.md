# Backends
> The interface every coding agent implements, and how the Claude Code backend fills it.

Code: [voice_agent_bridge/backends/](../../voice_agent_bridge/backends/).

## Interface (`base.py`)

- `Backend.open_session(cwd, mode, ask_permission, resume=None, fork=False) -> AgentSession`
- `Backend.list_sessions(cwd | None, limit) -> list[SessionInfo]`, most recent first
- `Backend.last_active(session_id, cwd) -> float | None`, the transcript's modification time
- `AgentSession.run_turn(text) -> str` (raises `AgentError` with a spoken message),
  `interrupt()`, `close()`, and `session_id`
- `AskPermission`: `async (sentence) -> bool`, supplied by the task manager

A new agent is a new module plus one branch in `create_backend()` (`backends/__init__.py`).

## Claude Code (`claude.py`)

One `ClaudeSDKClient` (one Claude Code process) per session. Options per access mode:

| | `full` | `ask` | `read-only` |
|---|---|---|---|
| Tools | Claude Code preset | Claude Code preset | Read, Grep, Glob |
| `permission_mode` | `bypassPermissions` | `default` + `can_use_tool` + a `PreToolUse` hook forcing "ask" | `dontAsk` |
| Free without asking | everything | Read, Grep, Glob, LSP, Todo/Task tracking, subagents | reads |
| Own setup (`use_claude_settings`) | yes | yes | no |
| Secret-file deny rules | no | yes | yes |

In every mode: `verbatim_prompts=True`, `AskUserQuestion` and `ExitPlanMode` disallowed, and a system
prompt addition that asks for short spoken answers and for questions at the end of the answer. New
sessions are renamed `voice: …` after their first turn.

Permission sentences say paths inside the project as relative and home-folder paths as `~/…`
(only at path boundaries). They are never cut short, since a yes must cover everything that runs: a
request longer than 400 characters is refused without asking, and Claude is told to split it.
