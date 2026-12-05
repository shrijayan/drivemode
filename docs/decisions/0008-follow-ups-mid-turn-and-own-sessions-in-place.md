# 0008: Hand follow-ups over mid-turn and continue the bridge's own sessions in place

Status: Accepted
Date: 2026-12-05

## Context

Voice tasks run as Claude Code background sessions (`claude --bg`) with the bridge's hooks passed in
`--settings`. Two things went wrong in real use.

A follow-up sent while a task was working ("make it six slides" right after "make five slides") was
queued until the whole turn ended, so Claude Code finished the old request before it heard the new one.

Continuing an earlier voice session from a new voice conversation always made a copy with a new ID.
Claude Code keeps a background session's own start options; passing any flags on resume starts a copy
(its message, seen live with Claude Code 2.1.337: "keeps its own saved options, so the flags you passed
started a copy … Without flags, the same command continues it itself"). The bridge always passed its
flags, and sessions active in the last 10 minutes were forked on purpose in case a terminal had them
open. The copy message had also changed wording, so the voice reply no longer said a copy was made.

Live checks with Claude Code 2.1.337: a PreToolUse hook's `additionalContext` reaches the agent before
its next step, also next to a permission decision; a subagent's tool calls fire the same hook with an
`agent_id` field. Claude Code records each background session's start flags as `respawnFlags` in
`jobs/<short id>/state.json` under its config folder, together with its state.

## Decision

A follow-up sent while a task works stays in the task's queue. The PreToolUse hook takes the whole
queue at the main agent's next tool call (never a subagent's) and returns it as `additionalContext`.
Whatever is still queued when the turn ends is sent as the next turn, as before.

When `start_task` continues a session that the bridge itself started (its `respawnFlags` contain this
install's hook command) and that is not working, the bridge stops it and resumes it without flags,
exactly like a follow-up. This is checked before the 10-minute fork rule. Every other session keeps the
old behaviour, and the voice reply says when Claude Code made a copy (both message wordings).

Each task also carries a short topic from `start_task`, said in every report, and the voice assistant
is told to split a request about several tasks and to send follow-ups at once.

## Alternatives considered

- Interrupt the running turn and restart it with the new message: loses work in progress.
- Add a PostToolUse hook for the hand-over: works too, but costs a second hook process per tool call
  and does not reach sessions started before the change.
- Keep a list of sessions the bridge started in its own settings folder: works without reading Claude
  Code's files, but is more state to keep in step and is lost with the settings folder.
- Always resume without flags: a session the bridge did not start has none of its hooks, so the
  answer would never come back.

## Consequences

Corrections reach Claude Code within one tool call. When the agent makes no more tool calls, the
follow-up still waits for the end of the turn. A session continued in place keeps its saved permission
mode and system prompt, while the bridge's hook still decides each tool call by the current access
mode. Reading `state.json` depends on a Claude Code file that is not a public interface: if it moves or
changes shape, sessions are copied again, as before this change.
