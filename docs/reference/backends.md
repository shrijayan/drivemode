# Backends
> The interface every coding agent implements, and how the Claude Code backend fills it.

Code: [handsfri/backends/](../../handsfri/backends/).

## Interface (`base.py`)

- `Backend.open_session(cwd, mode, ask_permission, resume=None, fork=False) -> AgentSession`
- `Backend.list_sessions(cwd | None, limit) -> list[SessionInfo]`, most recent first
- `Backend.last_active(session_id, cwd) -> float | None`, the transcript's modification time
- `AgentSession.run_turn(text) -> str` (raises `AgentError` with a spoken message),
  `interrupt()`, `close()`, and `session_id`
- `AskPermission`: `async (sentence) -> bool`, supplied by the task manager

A new agent is a new module plus one branch in `create_backend()` (`backends/__init__.py`).

## Claude Code background sessions (`claude_bg.py`, the default)

`agent: claude` with `claude` on PATH. Why: [decisions/0006-real-background-sessions.md](../decisions/0006-real-background-sessions.md).

- **Start:** `claude --bg --name "voice: <request>" --permission-mode <mode> [--allow-dangerously-skip-permissions] --settings <hooks> --disallowedTools AskUserQuestion,ExitPlanMode --append-system-prompt <voice instructions> [--model] [--resume <id> [--fork-session]] <request>`, in the task's folder. The 8-character ID is read from `backgrounded · <id>`; `started a copy as <id>` (or `started a copy of that conversation as <id>`) means Claude Code continued a copy, and the voice reply says so.
- **Resume:** the same, without `--name` and with `--resume <id>` (plus `--fork-session` for a copy), so a resumed session keeps the name the owner knows it by. Exception: a background session this bridge started (the `respawnFlags` in `<claude config>/jobs/<short id>/state.json` contain the bridge's hook command) that is not working is continued itself, like a follow-up: `claude stop <id>`, then `claude --bg --resume <session id> <request>` without flags.
- **Hooks:** `PreToolUse` (every tool) and `Stop`, both running `<python> -m handsfri hook --home <settings folder>` ([handsfri/hook.py](../../handsfri/hook.py)). It posts the event to `http://127.0.0.1:<port>/hooks` with the secret from `hook.json` (new at every bridge start) and prints the answer. If the bridge is down, PreToolUse is denied with a spoken reason. PreToolUse also carries, as `additionalContext`, any follow-up the user sent while the agent works (main agent only: a subagent's calls carry `agent_id`).
- **Decisions:** `full` allows everything (permission mode `bypassPermissions`); `ask` allows the free tools and asks by voice for the rest; `read-only` allows Read, Grep and Glob only. `ask` and `read-only` add `SECRET_FILE_RULES` as deny rules.
- **Answer:** the Stop hook's `last_assistant_message`. Every 10 s `claude agents --json --all` is checked, so a session that fails, or shows `done` or `stopped` on two checks in a row without its Stop hook having arrived, fails the turn (pointing to `claude logs <id>`) instead of staying "still working".
- **Follow-up:** `claude stop <id>`, then `claude --bg --resume <session id> <message>` without flags. If that prints a different session ID, Claude Code made a copy that keeps none of the bridge's hooks (seen live: its answer never came back); the copy is stopped at once and the session is continued with the bridge's flags, as a copy that reports back, and the reply says a copy was continued.
- **Close / interrupt:** `claude stop <id>`; the conversation stays for `claude attach` and `/resume`.
- **Request text:** `@` becomes `＠` and a leading `/` gets a prefix, so text never attaches files or runs commands.
- **Not trusted:** if the folder is not trusted in `~/.claude.json` (a plain folder inherits trust from a parent; a git repository needs its own root, or a folder inside it, trusted, as `claude --bg` requires), the task runs on the SDK backend below and the reply says it won't show in `claude agents`.

## Claude Code through the SDK (`claude.py`)

Fallback, and `agent: claude-sdk`. One `ClaudeSDKClient` (one Claude Code process) per session. Its
sessions are tagged `sdk-py`, which Claude Code's `/resume` picker skips (resume by ID still works).
Options per access mode:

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
