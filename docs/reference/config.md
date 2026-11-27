# Settings
> Every key in config.json, its default and its limits.

Code: [voice_agent_bridge/config.py](../../voice_agent_bridge/config.py). `voice-agent-bridge setup`
writes the file; it lives in the platform's config folder (macOS
`~/Library/Application Support/voice-agent-bridge/`, Linux `~/.config/voice-agent-bridge/`, Windows
`%LOCALAPPDATA%\voice-agent-bridge\`) or in `$VOICE_AGENT_BRIDGE_HOME`. The folder also holds
`auth.json` and `tasks.json`; all three are written 0600. Unknown keys and invalid values stop the
bridge with a message naming the key.

| Key | Default | Meaning |
|---|---|---|
| `public_url` | required | Connector URL, `https://<host>/mcp`. https and port 443 only (`http://localhost` allowed for testing). |
| `agent` | `claude` | `claude`: real background sessions with your `claude` (SDK sessions when `claude` is not on PATH or the folder is untrusted). `claude-sdk`: always SDK sessions. |
| `access_mode` | `ask` | `ask`, `read-only` or `full`; see the README. Read for every new task. |
| `tunnel` | `tailscale` | `tailscale`, `ngrok` or `none` (started by `run`). |
| `home_dir` | your home folder | Where tasks that name no project run. |
| `project_roots` | `[]` | Folders searched for spoken project names. |
| `port` | `8765` | Local port on 127.0.0.1. |
| `model` | `null` | Claude model, such as `sonnet` (faster answers). `null` = Claude Code's default. |
| `use_claude_settings` | `true` | Load your Claude Code settings, MCP servers, CLAUDE.md and skills (not in `read-only`). |
| `reply_within_seconds` | `20` | Longest wait in one tool call (1–25). |
| `task_timeout_seconds` | `1800` | Longest single turn, including waiting for approval (60–86400). |
| `max_running_tasks` | `6` | Tasks working at once (1–50). |
| `idle_close_minutes` | `30` | Close an idle task's process; it is resumed when needed. |
| `allowed_redirect_hosts` | `["claude.ai", "localhost", "127.0.0.1"]` | Where sign-in may send a code. Add `chatgpt.com` to try ChatGPT. |
