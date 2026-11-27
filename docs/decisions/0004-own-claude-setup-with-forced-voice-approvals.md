# 0004: Load the owner's Claude Code setup, but always ask in ask mode

Status: Accepted
Date: 2026-11-28

## Context

The voice assistant should be a thin layer: Claude Code on the laptop should have the same GitHub
access, MCP servers, CLAUDE.md and skills as in the owner's terminal. Earlier versions ignored all
local settings for predictability. When local settings were loaded, a live test showed the owner's
allow rules and default permission mode approved writes silently, so "ask" mode never asked.

## Decision

Load user, project and local settings by default (`use_claude_settings`), except in read-only mode.
In ask mode, a PreToolUse hook forces a permission question for every tool except reading, planning
and subagents, so the spoken yes or no always happens. Pop-up tools (AskUserQuestion,
ExitPlanMode) are disabled in every mode; Claude asks in its answer text instead.

## Alternatives considered

- Keep ignoring local settings: predictable, but no GitHub, MCP servers or project instructions.
- Respect the owner's allow rules in ask mode: fewer questions, but the mode would not mean what it says.

## Consequences

Ask mode asks more often than the owner's terminal does, including for harmless commands such as
`ls`. The owner's hooks and plugins run in bridge sessions.
