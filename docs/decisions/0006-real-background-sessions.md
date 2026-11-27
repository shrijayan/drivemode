# 0006: Run tasks as real Claude Code background sessions

Status: Accepted
Date: 2026-11-28

## Context

The owner wants a voice task to be exactly the Claude Code they use in a terminal, and to find and
join it there. Sessions started through the Claude Agent SDK run the SDK's bundled copy of Claude
Code and are tagged as SDK sessions (entrypoint `sdk-py`, or `sdk-cli` when overridden); Claude Code's
session picker skips every session with those tags, so voice sessions never appeared in `/resume`.
Claude Code also has background sessions (`claude --bg`): listed by `claude agents`, joinable live
with `claude attach`, tagged `cli`, and listed by `/resume` after they stop. A spike showed that a
PreToolUse hook passed with `--settings` runs even when the owner's settings pre-approve the tool,
can wait at least 20 seconds for an answer, and that the Stop hook carries the final answer.

## Decision

Each task is a background session started with the owner's own `claude` binary: `claude --bg --name
"voice: ..."` with the access mode's permission mode, the voice instructions appended to the system
prompt, and bridge hooks in `--settings`. The hook command forwards each event to the bridge over
127.0.0.1 with a per-start secret. PreToolUse returns allow or deny after the spoken yes or no;
Stop delivers the answer. A follow-up runs `claude stop <id>` and then `claude --bg --resume <id>
<message>` without flags, which wakes the same session with its saved options (passing flags again,
or skipping the stop, starts a copy). The SDK backend remains for folders Claude Code does not trust
(background sessions refuse them), for machines without `claude` on PATH, and as `agent: claude-sdk`.

## Alternatives considered

- Keep SDK sessions and tell users to resume by ID: works, but voice sessions stay invisible in
  Claude Code and run a different binary.
- Rewrite the tags in SDK transcripts after each turn: edits Claude Code's private files and races
  with its own writes.
- Drive the interactive TUI in a terminal multiplexer: visible, but answers and prompts would have to
  be scraped from the screen.

## Consequences

Voice tasks behave exactly like the owner's terminal sessions, including hooks, plugins and MCP
servers. Each follow-up costs a stop and a wake (about 5 seconds in testing). Request text is passed
as a command-line prompt, so leading slashes and `@` mentions are neutralised before sending. The
bridge must run for approvals: if it is down, the hook denies tool calls with a message instead of
leaving a prompt nobody can answer.
