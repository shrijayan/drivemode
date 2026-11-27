# CLI
> The voice-agent-bridge commands and what each one changes.

Code: [voice_agent_bridge/cli.py](../../voice_agent_bridge/cli.py) and
[voice_agent_bridge/tunnel.py](../../voice_agent_bridge/tunnel.py).

| Command | Effect |
|---|---|
| `setup [--mode] [--tunnel] [--public-url] [--home] [--projects …] [--model] [--port]` | Asks for anything not given as a flag and writes `config.json`. With Tailscale, reads the machine name from `tailscale status --json`. |
| `run` | Starts the tunnel (`tailscale funnel --bg --https=443 http://127.0.0.1:<port>`, or an `ngrok http --url=<domain>` child process), then the server. Logs the connector URL and access mode. Sign-in codes are printed to stderr and shown as a desktop notification (macOS `osascript`, Linux `notify-send`). |
| `mode [value]` | Prints or sets `access_mode`. New tasks pick it up without a restart. |
| `sessions` | Reads `tasks.json` and prints each task with `cd <folder> && claude --resume <id>`. |
| `token` | Prints a new non-expiring access token once. |
| `logout` | Deletes every registered app and token. |

Tailscale Funnel stays on after the bridge stops; turn it off with `tailscale funnel --https=443 off`.
