# Overview
> What Handsfri does, its scope, its dependencies and the roadmap.

## What it does

The bridge lets a voice assistant act as a hands-free personal assistant and orchestrator for the
coding agents on one computer. The motivating case: a six-hour drive during which Claude Code on the
laptop stops to ask questions nobody can answer. With the bridge, the Claude app's voice mode starts
tasks, hears results and questions, gives yes-or-no approvals and continues earlier sessions, while
Claude Code does the work with the owner's own setup.

```mermaid
flowchart LR
    U((User, speaking)) --> A[Claude app voice mode]
    A -- MCP over HTTPS, bearer token --> T[Tailscale Funnel / ngrok]
    T --> B[handsfri<br/>127.0.0.1]
    B -- sign-in page, tokens --> A
    B --> M[TaskManager]
    M --> S1[Claude Code session<br/>task 1, project A]
    M --> S2[Claude Code session<br/>task 2, project B]
    B -. find and resume .-> H[(~/.claude/projects<br/>session transcripts)]
    S1 --> H
    S2 --> H
    TERM[Terminal: claude --resume] --> H
```

## Scope

In scope now:

- Claude Code as the agent, through the Claude Agent SDK.
- The Claude app (web, desktop, mobile) as the voice assistant, connected as a custom connector.
- Built-in sign-in, a Tailscale Funnel or ngrok tunnel, macOS, Linux and Windows.

Not in scope yet (roadmap, in order):

1. Menu-bar / tray icon: on/off, access-mode dropdown, sign-in codes, live tasks with "Open in
   terminal". (Start at login already exists: `handsfri service install`.)
2. "Do you have your own domain?" in setup: a Cloudflare named tunnel on the user's domain, as an
   alternative to Tailscale.
3. Publish to PyPI as `handsfri` once the PyPI account is available; until then releases go to npm and GitHub only, and the installers install from the GitHub URL.
4. Hands-free for sessions started in the owner's own terminal: Claude Code hooks
   (`PermissionRequest`, `Notification`, `Stop`) that forward prompts to the bridge and wait for the
   spoken answer.
5. More voice apps (ChatGPT: add `chatgpt.com` to `allowed_redirect_hosts` and test) and more agents
   (Codex, Cursor, Antigravity, Gemini), most likely through one ACP (Agent Client Protocol) backend.

Known limit: voice apps cannot be pushed to. While a task is working, the voice assistant is told
to keep calling `check_tasks` (each call waits up to 20 seconds for news) and to speak the result
as soon as it arrives, answering the user in between if they speak.

## Depends on

- Claude Agent SDK (`claude-agent-sdk`): runs Claude Code, lists and resumes sessions.
- MCP Python SDK 2.x (`mcp`): Streamable HTTP server and the OAuth endpoints.
- A tunnel for a public HTTPS address: Tailscale Funnel (default) or ngrok.
- Claude Code's login on the computer (a Claude subscription or `ANTHROPIC_API_KEY`).

Nothing depends on the bridge; it is an end-user tool.
