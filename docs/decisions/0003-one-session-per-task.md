# 0003: One agent session per task, tool calls capped at 20 seconds

Status: Accepted
Date: 2026-11-28

## Context

The voice assistant is an orchestrator across projects. claude.ai cancelled MCP tool calls after
about 29 seconds in testing, while agent work often takes minutes. An earlier version used one shared
session and one request at a time.

## Decision

Every request is a background task with its own agent session, so tasks run in parallel, even in the
same project. A tool call waits at most 20 seconds (configurable up to 25), then reports "still
working"; a status tool collects results and waiting questions later.

## Alternatives considered

- One shared session: shared context, but one request at a time.
- Queueing requests per project: no conflicting edits, but no parallel work in one project.

## Consequences

Each task costs one agent process while it is open; idle ones are closed and resumed on demand.
Two tasks in one project can edit the same files; the owner chose parallel work over that risk.
