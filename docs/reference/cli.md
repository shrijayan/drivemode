# CLI
> The handsfri commands, the installers and what each one changes.

Code: [handsfri/cli.py](../../handsfri/cli.py),
[handsfri/onboarding.py](../../handsfri/onboarding.py),
[handsfri/tunnel.py](../../handsfri/tunnel.py),
[handsfri/service.py](../../handsfri/service.py).

## Installers

[install.sh](../../install.sh) (macOS, Linux) and [install.ps1](../../install.ps1) (Windows) install
uv if missing, run `uv tool install handsfri` (override the source with
`HANDSFRI_PACKAGE`, for example a git URL or a local folder), then start `setup` reading
from the terminal.

The npm package in [npm/](../../npm) bundles both installers (copied in at `npm pack`). Its
`handsfri` command runs the uv-installed `handsfri` with the same arguments, or the bundled
installer when that is missing.

## Releases

[release-please](https://github.com/googleapis/release-please) reads the conventional commits on
`main` and keeps one release pull request open. Merging it bumps the shared version in
`pyproject.toml`, `uv.lock` and `npm/package.json`, updates `CHANGELOG.md`, tags `vX.Y.Z` and
creates the GitHub release; [release.yml](../../.github/workflows/release.yml) then publishes the
npm package (trusted publishing, no token) and attaches the Python build to the release. Before
1.0, `feat:` bumps the minor version and `fix:` the patch. Settings live in
`release-please-config.json` and `.release-please-manifest.json`.

## Website

[site/index.html](../../site/index.html) is the landing page, a single static file with no build
step. [pages.yml](../../.github/workflows/pages.yml) publishes `site/` to GitHub Pages
(https://shrijayan.github.io/handsfri/) on every push to `main` that changes it.

## Commands

| Command | Effect |
|---|---|
| (none) | Settings menu: status, access mode, connect Claude or ChatGPT, start at login, automatic updates, update now, log, sign out. Each change is written to `config.json`; turning automatic updates on or off restarts the service. Starts setup when there is no `config.json`; prints help when stdin is not a terminal. |
| `setup [--mode] [--tunnel] [--public-url] [--home] [--projects …] [--model] [--port] [--yes] [--no-service]` | The five guided steps below; writes `config.json`. |
| `run [--log-file]` | Starts the tunnel (`tailscale funnel --bg --https=443 http://127.0.0.1:<port>`, or an `ngrok http --url=<domain>` child process), then the server. Sign-in codes go to stderr and a desktop notification (macOS `osascript`, Linux `notify-send`). With `--log-file`, stderr and the log go to that file. |
| `mode [value]` | Prints or sets `access_mode`. New tasks pick it up without a restart. |
| `sessions` | Reads `tasks.json` and prints each task with a quoted `cd <folder> && claude --resume <id>`. |
| `service install` / `uninstall` | macOS: `~/Library/LaunchAgents/dev.handsfri.plist` via `launchctl bootstrap`. Linux: `~/.config/systemd/user/handsfri.service`, enabled with `systemctl --user`. Windows: a Task Scheduler task `Handsfri` at logon. Each runs this install's Python with `-m handsfri run --log-file <settings folder>/bridge.log`, with the PATH from setup time. |
| `logs` | Prints the last 40 lines of `bridge.log`. |
| `token` | Prints a new non-expiring access token once. |
| `logout` | Deletes every registered app and token; a running bridge notices at once. |
| `update` | Installs the latest GitHub release at once (no 24-hour wait) and restarts the background bridge. On Windows prints the commands instead. |
| `--version` | Prints the installed version. |

## Updates

The installers install the latest GitHub release (`git+https://github.com/shrijayan/handsfri@vX.Y.Z`),
or `main` before the first release. The background bridge of a `uv tool` install checks
`api.github.com/repos/shrijayan/handsfri/releases/latest` 10 minutes after start and every 6 hours.
A newer release is installed once it is `update_delay_hours` old (default 24: time to pull a bad one) and no task is
working or waiting for a yes or no; otherwise it retries in 5 minutes. After `uv tool install` it
checks `handsfri --version`, then exits with code 75 so launchd (`KeepAlive`) or systemd
(`Restart=on-failure`) starts the new version. A failed check or install is logged and retried at
the next check. Windows cannot replace a running program, so there the bridge only notifies once
per release. A source checkout (`uv run`) never updates itself. After a version change the first tool
result the voice app gets starts with "Handsfri was updated from X to Y" (the last running version is
kept in `version.json`). Turn it off with
`"auto_update": false`.

## Setup steps

1. **Claude Code**: runs the SDK's bundled `claude auth status`; if not signed in, `claude auth login`.
2. **Public link**:
   - Tailscale found and running: "Using your existing Tailscale: <host>".
   - Not installed: explains why it is needed and asks to install it: `brew install --cask
     tailscale-app` (then opens the app once for macOS's VPN approval), Tailscale's official
     `install.sh` on Linux, `winget` on Windows, otherwise the download page.
   - Not signed in: `tailscale up`, opening its sign-in link in the browser.
   - If public port 443 already forwards somewhere else, replaces it and prints the old target.
   - `tailscale funnel` opens Tailscale's one-click "enable Funnel" link when needed, and is retried
     once after the user enables it.
   - Declining Tailscale offers ngrok or an own https address.
3. **Start at login**: `service install`.
4. **Voice app** (`--app`): Claude opens claude.ai's prefilled Add custom connector link; ChatGPT
   opens chatgpt.com/plugins with the URL on the clipboard and a note that its voice mode cannot use
   connectors. There the user clicks **+** > **Add custom MCP server**, enters the name `Handsfri`,
   the URL and authentication **OAuth**, and signs in with the 6-digit code (paid ChatGPT plan,
   typed chat on chatgpt.com only).

The access mode defaults to `full` (`--mode` overrides it). A re-run keeps the saved port unless
`--port` is given. Setup asks no folder questions: Claude Code starts in the home folder, and spoken project names
are searched under it (`--home` and `--projects` override both).

Finally the connector URL is copied to the clipboard and the chosen app's connector page opens.
`chatgpt.com` is in the default `allowed_redirect_hosts`; ChatGPT registers itself with a
`https://chatgpt.com/connector/oauth/<id>` redirect.

Tailscale Funnel stays on after the bridge stops; turn it off with `tailscale funnel --https=443 off`.
