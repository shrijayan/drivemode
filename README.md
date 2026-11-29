# Handsfri

Talk to Claude Code on your computer from the Claude app's voice mode, hands-free.

Ask "what is the status of my finance platform?" while you drive. The Claude app (your voice
assistant) hands the work to Claude Code on your laptop, which has your files, your GitHub login and
your MCP servers. When Claude Code needs a yes or no, or asks which folder to use, the question is
read to you and your spoken answer goes back. Several projects can run at once, and every session
can be continued later in your terminal with `claude --resume`.

```
Claude app (voice) ──HTTPS──> Tailscale Funnel / ngrok ──> handsfri (127.0.0.1)
                                                            └─> one Claude Code session per task, in your projects
```

Status: first release, built and tested for **Claude Code + the Claude app** (web, desktop, iOS,
Android). ChatGPT can connect too, in typed chat on the web only (its voice mode cannot use
connectors yet). Other agents (Codex, Cursor, Gemini) are planned; see
[docs/overview.md](docs/overview.md).

## What you can say

- "What is the finance platform session doing? What was it asking me?" (finds sessions you started
  in your terminal, too)
- "Clone my health repo from GitHub, then tell me when it's ready."
- "In speaking claw, run the tests." … "Yes, go ahead." (approval by voice)
- "Anything new?" (results and questions from every running task)

## Install

You need a Claude plan with custom connectors (Free allows one). Everything else the installer sets up.

```sh
# macOS and Linux
curl -fsSL https://raw.githubusercontent.com/shrijayan/handsfri/main/install.sh | sh
```

```powershell
# Windows (PowerShell)
irm https://raw.githubusercontent.com/shrijayan/handsfri/main/install.ps1 | iex
```

If you have Node.js, `npx handsfri` does the same: it runs the installer above the first time and
the installed `handsfri` after that.

The installer adds [uv](https://docs.astral.sh/uv/) if needed, installs the bridge and starts the
guided setup:

1. **Claude Code**: checks it is signed in, or opens the sign-in.
2. **Public link**: if you already use [Tailscale](https://tailscale.com), it says so and uses it.
   If not, it explains why it needs it and asks to install it (Homebrew on macOS, Tailscale's
   official script on Linux, winget on Windows). The browser then opens to sign in (or create a free
   account) and to enable Funnel with one click. The link (`https://<machine>.<tailnet>.ts.net/mcp`)
   never changes. ngrok or your own https address work too.
3. **Start at login**: runs the bridge in the background now and after every login.
4. **Voice app**: Claude (default) or ChatGPT; its connector page opens.

The access mode starts as `ask` (see below); change it with `handsfri mode`.

At the end the connector URL is on your clipboard and claude.ai's connector page is open.

Already have uv? `uv tool install git+https://github.com/shrijayan/handsfri && handsfri setup`.

## Connect the Claude app

1. Setup opens claude.ai's **Add custom connector** with the name and URL already filled in; click
   **Continue**, then **Connect**. (By hand: **Customize > Connectors > Add custom connector**.) A
   connector added on claude.ai also appears in the Claude desktop and mobile apps.
2. A page asks for a 6-digit code. It appears as a desktop notification (and in
   `handsfri logs`). Type it in. The app stays signed in from then on.
3. In a chat, turn the connector on. On its settings page, set the tools to **Always allow** so voice
   mode does not stop for confirmations.

Connectors added on the web also appear in the mobile apps.

## Connect ChatGPT

Needs a paid ChatGPT plan. Works in typed chat on chatgpt.com; ChatGPT's voice mode and mobile apps
cannot use custom MCP servers yet.

1. On [chatgpt.com/plugins](https://chatgpt.com/plugins) click **+**, then **Add custom MCP server**.
2. Name `Handsfri`, server URL from setup, authentication **OAuth**. Tick **I understand**, click
   **Create**, then sign in with the 6-digit code shown on your computer.

## Access modes

Chosen during setup; change any time with `handsfri mode <mode>`. New tasks use the new mode.

| Mode | What Claude Code may do |
|---|---|
| `ask` (default) | Read and search freely. Every command, edit or web request is read to you for a yes or no. |
| `read-only` | Read and search only. |
| `full` | Everything, approved automatically. Best while driving if you trust your requests. |

Your own Claude Code setup (settings, MCP servers, CLAUDE.md, skills) is loaded in `ask` and `full`
(`use_claude_settings` in the settings file), but `ask` always asks, even where your settings would
allow a tool.

## Same Claude Code as your terminal

Every voice task is a real Claude Code background session, started with your own `claude` and your
settings, MCP servers and skills, and named `voice: …`:

```sh
claude agents                 # see every voice task next to your own sessions
claude attach <id>            # jump into one live, in your terminal
handsfri sessions   # the attach and resume command for each task
```

After a task stops, `/resume` lists it like any other session. If you continue one in the terminal
and go back to voice, the bridge picks up what you did there.

## Commands

| Command | Does |
|---|---|
| `setup` | Guided setup (every answer also has a flag, `--yes` takes all defaults; see `setup --help`). |
| `run` | Starts the bridge and the tunnel in this terminal. |
| `service install\|uninstall` | Starts the bridge at login (launchd, systemd, Task Scheduler), or stops doing so. |
| `logs` | Shows the end of the background bridge's log. |
| `mode [ask\|read-only\|full]` | Shows or changes the access mode. |
| `sessions` | Lists the bridge's tasks with the `claude --resume` command for each. |
| `token` | Creates a personal access token for MCP clients that accept a header (MCP Inspector, scripts). |
| `logout` | Signs out every connected app. |
| `update` | Installs the latest release now and restarts the bridge. |

Updates install themselves: the background bridge installs a new release 24 hours after it is
published, when no task is running (Windows shows a notification instead). Turn it off with
`"auto_update": false` in the settings.

## Security in short

Anyone on the internet can reach the URL while the tunnel runs, but only an app that was approved
with the 6-digit code shown on your computer gets a token. Ten wrong codes lock sign-in until the
bridge restarts. Sign-in redirects only to claude.ai and localhost. Tokens are stored hashed, in a
file only you can read. Whoever holds a token can do what the access mode allows, as you. Details:
[docs/design/sign-in/sign-in.md](docs/design/sign-in/sign-in.md) and [SECURITY.md](SECURITY.md).

## Development

```sh
uv sync
uv run pytest
uv run ruff check . && uv run ruff format .
```

Documentation starts at [docs/index.md](docs/index.md). Contributions: [CONTRIBUTING.md](CONTRIBUTING.md).

## License

[MIT](LICENSE)
