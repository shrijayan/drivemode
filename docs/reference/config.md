# Settings
> Every key in config.json, its default and its limits.

Code: [handsfri/config.py](../../handsfri/config.py). `handsfri setup`
writes the file; it lives in the platform's config folder (macOS
`~/Library/Application Support/handsfri/`, Linux `~/.config/handsfri/`, Windows
`%LOCALAPPDATA%\handsfri\`) or in `$HANDSFRI_HOME`. The folder also holds
`auth.json` and `tasks.json`; all three are written 0600. Unknown keys and invalid values stop the
bridge with a message naming the key.

| Key | Default | Meaning |
|---|---|---|
| `public_url` | required | Connector URL, `https://<host>/mcp`. https and port 443 only (`http://localhost` allowed for testing). |
| `agent` | `claude` | `claude`: real background sessions with your `claude` (SDK sessions when `claude` is not on PATH or the folder is untrusted). `claude-sdk`: always SDK sessions. |
| `access_mode` | `full` | `ask`, `read-only` or `full`; see [Access modes](#access-modes). Read for every new task. |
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
| `allowed_redirect_hosts` | `["claude.ai", "chatgpt.com", "localhost", "127.0.0.1"]` | Where sign-in may send a code. |
| `auto_update` | `true` | The background bridge installs a new release once it is `update_delay_hours` old and no task is running, then restarts. Windows only notifies. |
| `update_delay_hours` | `24` | How old a release must be before it is installed by itself (0–720). `handsfri update` does not wait. |

## Access modes

Set during setup; change any time with `handsfri mode <mode>`. New tasks use the new mode.

| Mode | What Claude Code may do |
|---|---|
| `ask` | Read and search freely. Every command, edit or web request is read to you for a yes or no. |
| `read-only` | Read and search only. |
| `full` (default) | Everything, approved automatically: sessions run with `bypassPermissions` and nothing is asked by voice. |

With `use_claude_settings`, your own Claude Code setup (settings, MCP servers, CLAUDE.md, skills) is
loaded in `ask` and `full`, but `ask` always asks, even where your settings would allow a tool. How
each mode maps to Claude Code permissions: [backends.md](backends.md).
