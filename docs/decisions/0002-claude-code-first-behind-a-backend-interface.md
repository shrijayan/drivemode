# 0002: Claude Code first, behind a backend interface

Status: Accepted
Date: 2026-11-28

## Context

The goal is any voice assistant driving any coding agent. All major agents (Claude Code via an
adapter, Codex, Cursor, Antigravity, Gemini, Copilot) now speak ACP, the Agent Client Protocol. The
first release targets one demo, Claude Code with the Claude app, and must feel fast.

## Decision

Ship Claude Code through the Claude Agent SDK, behind a small `Backend` / `AgentSession` interface
that the MCP tools use exclusively. Add other agents later as backends, most likely one ACP backend.

## Alternatives considered

- ACP only, from the start: one code path for every agent, but Claude Code would then need the Node
  adapter and lose SDK features used here (session listing, renaming, permission hooks).
- Wrapping each agent's CLI (`claude -p`, `codex exec`): different flags and output per agent.

## Consequences

The Claude backend uses SDK-specific features freely. A future ACP backend must provide session
listing and resume to support finding and continuing earlier sessions.
