# ask-claude-code-mcp

A small MCP server that lets Claude on claude.ai (including the mobile apps) ask questions about a
codebase on your computer. Each question goes to one long-lived Claude Code session (Claude Agent
SDK) that can only read and search files in one project folder. Answers come back short and
conversational, so they work when read aloud.

```
claude.ai ──HTTPS + Zitadel token──> Tailscale Funnel ──> 127.0.0.1:8765/mcp
                                                          └─> one read-only Claude Code session in PROJECT_DIR
```

Sign-in is OAuth through a Zitadel instance. claude.ai sends a Zitadel access token (a signed JWT) on
every request, and the server accepts it only if it was issued for one Zitadel project, one client
and one user.

## Tools

| Tool | What it does |
|---|---|
| `ask_claude_code(question)` | Sends the question to the running Claude Code session and returns only the final answer. Follow-up questions keep the context. |
| `reset_session()` | Closes the session and starts a fresh one. Use it when you switch topics or answers get slow because the session has grown large. |

Behaviour:

- **One session per server process.** It starts with the first question and keeps its context until
  `reset_session` or a restart.
- **One question at a time.** An `asyncio.Lock` queues concurrent calls.
- **120-second limit per question.** On timeout the turn is interrupted and the caller gets a clear
  error; the session normally keeps its context. If claude.ai gives up on a call, the turn is
  stopped in the background too.
- **Self-healing.** If the Claude Code process dies, the session is replaced automatically and the
  caller is told that earlier context is lost.
- **Logging.** Every request (uvicorn's access log), each question, its duration, turns, model, cost
  (per question and session total) and token counts, blocked tool calls, and every rejected access
  token with the reason (wrong user, expired, bad signature and so on). Tokens themselves are never
  logged.

## Requirements

- macOS or Linux, [uv](https://docs.astral.sh/uv/), Python 3.12 (uv installs it if needed).
- Claude Code logged in on this machine. No API key is needed: the Agent SDK runs its bundled Claude
  Code with the same login, so a Claude subscription works and questions count against its usage
  limits. The dollar amounts in the log are Claude Code's estimate at API prices. To use an API key
  instead, set `ANTHROPIC_API_KEY` in `.env`.
- A Zitadel instance reachable from the internet (this setup uses `https://auth.cpluz.com`).
- [Tailscale](https://tailscale.com/) with HTTPS certificates on and Funnel allowed for this machine.
- A claude.ai plan with custom connectors: Free (one custom connector), Pro, Max, Ultra, Team or
  Enterprise.

## Zitadel setup (once)

Zitadel has no dynamic client registration, so you create the client for claude.ai by hand and
claude.ai uses it as "your own OAuth client".

1. **Project.** Create a project (here `ask-claude-code`). Under **Roles** add a role such as
   `owner`, under **Role Assignments** give it to your user, and in **General** turn on **Only
   authorized users can authenticate**. Other Zitadel users then can't even get a token for it.
2. **Application.** In the project, add an application of type **Web** with authentication method
   **PKCE** (no client secret).
   - **Redirect Settings:** add `https://claude.ai/api/mcp/auth_callback`.
   - **Settings:** tick **Refresh Token** next to Grant Types and save.
   - **Token Settings:** set **Auth Token Type** to **JWT** and save. The default, Bearer Token, is
     opaque and this server can't check it.
3. **MFA.** In the organization's **Settings > Login Behavior and Security**, turn on **Force MFA**.
   This applies to every user in the organization.
4. Note the **project ID**, the application's **client ID** and your **user ID** (Users > you).
   None of these is a secret.

## Setup

```sh
cd ask-claude-code-mcp
uv sync
cp .env.example .env   # then fill in the values
```

| Setting | Meaning |
|---|---|
| `PROJECT_DIR` | Folder Claude Code may read. |
| `PORT` | Local port, default 8765. |
| `PUBLIC_URL` | The connector URL, exactly as you will enter it in claude.ai, for example `https://cz2.tailb75d54.ts.net/mcp`. Its path is where the server answers. It must use port 443 (no port in the URL): claude.ai does not connect to other ports. |
| `AUTH_ISSUER` | Zitadel URL, `https://auth.cpluz.com`, no trailing slash. |
| `AUTH_AUDIENCE` | Zitadel project ID. |
| `AUTH_CLIENT_ID` | Zitadel application client ID. |
| `ALLOWED_USER_ID` | The only Zitadel user ID that may connect. |

The server refuses to start if a value is missing or malformed, or if Zitadel's discovery document
can't be read or names a different issuer.

`PROJECT_DIR` can be one project, a folder of projects such as `~/projects`, your home folder, or
`/` for the whole disk. Broader is slower: searching by name across the whole disk often runs into
the 120-second limit, so name the folder in your question ("in my speaking-claw project…"). With `~`
or `/`, the server logs a warning at start, and everything except the blocked secret locations below
is readable by the signed-in user.

## Run

```sh
uv run server.py
```

You should see `Uvicorn running on http://127.0.0.1:8765`. The server only listens on 127.0.0.1;
Funnel is what makes it reachable. Stop it with Ctrl+C.

## Expose it with Tailscale Funnel

Funnel gives this machine a fixed public HTTPS address on `*.ts.net`, so the connector URL survives
restarts. Allow Funnel for the machine once in the Tailscale admin console (the `funnel` node
attribute in the access control policy), then:

```sh
tailscale funnel --bg --https=443 http://127.0.0.1:8765
tailscale funnel status
```

It has to be port 443: claude.ai only connects on 443, and a URL with another port fails with
"Couldn't reach" and no request ever reaching the server. Funnel exposes a whole port, every path on
it, so nothing else may be served on 443. On this machine, the tailnet-only Voice Claude app moved
from 443 to 8444 for that reason (`tailscale serve --bg --https=8444 http://127.0.0.1:8787`). To
stop: `tailscale funnel --https=443 off`.

## Add it to claude.ai

1. On claude.ai, open **Customize > Connectors** (in the desktop app it may be called **Plugins**),
   then **Add > Add custom connector**.
2. Enter a name and paste `PUBLIC_URL`.
3. Open **Advanced settings**, choose **Use your own OAuth client**, and enter the Zitadel client
   ID. Leave the client secret empty.
4. Click **Add**, then **Connect**. Sign in to Zitadel with the allowed user and its second factor.
5. In a chat, click **+**, open **Connectors**, and switch it on. Ask, for example, "Ask Claude Code
   what this project does." To skip the approval prompt each time (handy in voice), set
   `ask_claude_code` to **Always allow** on the connector's page.

claude.ai's connector auth settings can't be edited: to change the URL or client, remove the
connector and add it again. claude.ai refreshes the token by itself (the Refresh Token grant).
Connectors added on the web also appear in the iOS and Android apps. claude.ai allows up to 240
seconds per tool call; this server stops at 120.

## Security

**Who can reach it:** anyone on the internet can reach the URL while Funnel runs, but every MCP
request without a valid token gets a `401`. A token is accepted only if all of these hold:

- it is an RS256 JWT signed by a key from `AUTH_ISSUER`'s key set;
- `iss` is `AUTH_ISSUER`, `aud` contains `AUTH_AUDIENCE`, and `client_id` (or `azp`) is
  `AUTH_CLIENT_ID`;
- it has not expired (10 seconds of clock leeway);
- `sub` is `ALLOWED_USER_ID`.

Zitadel itself adds two more locks: only users with a role on the project can sign in to the app,
and MFA is required. An unknown key ID refetches Zitadel's key set at most once a minute, so forged
tokens can't flood Zitadel.

**What the signed-in user can do:**

- Ask questions. Claude Code has only the Read, Grep and Glob tools: no shell, no editing or writing
  files, no web access, no subagents and no MCP servers. Questions are passed as plain text
  (`verbatim_prompts=True`), so an `@/path` in a question does not attach a file and `/commands` do
  not run.
- Read files inside `PROJECT_DIR` only. Claude Code denies reads outside it, including through
  symlinks (`permission_mode="dontAsk"`).
- Never read these, even when `PROJECT_DIR` is `~` or `/` (`SECRET_FILE_RULES` in `server.py`,
  checked live): `.env`, `.env.*`, `.secrets/`, `*.pem` and `*.key` files anywhere, and `~/.ssh`,
  `~/.aws`, `~/.azure`, `~/.kube`, `~/.docker`, `~/.gnupg`, `~/.config`, `~/.claude`,
  `~/.claude.json`, `~/Library` (keychains, browser data, Mail, Messages), `~/.netrc`, `~/.npmrc`,
  `~/.pypirc`, `~/.git-credentials` and shell history (`~/.*_history`). Anything else in
  `PROJECT_DIR`, such as Documents, Desktop or secrets committed in a repo, can be read.
- Spend your Claude usage. Each question cost $0.005 to $0.06 in testing (see the log). Questions run
  one at a time, which caps the rate.

**What is isolated:** the session ignores your `~/.claude` settings, project `.claude/` settings,
hooks, plugins, MCP servers and auto memory (`setting_sources=[]`, `strict_mcp_config=True`). On
every turn the server checks the tool list Claude Code reports and refuses the session if it offers
anything beyond Read, Grep and Glob.

**Known limits:**

- Zitadel ignores the RFC 8707 `resource` parameter claude.ai sends, so tokens are bound to the
  Zitadel project (`aud`), not to this server's URL. Another app in the same Zitadel project could
  get tokens this server accepts; keep the project for this server only.
- The server trusts `AUTH_ISSUER`'s key set. Whoever administers Zitadel can mint tokens for any user.
- The DNS-rebinding check accepts `Host` values of localhost and `PUBLIC_URL`'s host only.

## How this differs from the original request

| Request | What was built, and why |
|---|---|
| FastMCP | The current MCP Python SDK is 2.x, where FastMCP was renamed `MCPServer` (`from mcp.server.mcpserver import MCPServer`). Same style of API. |
| `allowed_tools=["Read","Grep","Glob"]` | Not used. A bare allow rule approves those tools for any path, so Claude Code read files outside `PROJECT_DIR` in testing. Instead `tools=["Read","Grep","Glob"]` makes them the only tools, and `permission_mode="dontAsk"` denies anything outside the project. Bash, Edit, Write and other mutating tools are also in `disallowed_tools`. |
| Settings | `setting_sources=None` (the SDK default) loads all your Claude Code settings, hooks and plugins, so it is set to `[]`. CLAUDE.md is then not loaded automatically; the agent is told to read it if needed. |
| Not in the request: `@file` mentions and `/commands` | A review found that `@/any/path` in a question made Claude Code read that file, outside the project too, and that `/config` ran. Both were reproduced, then turned off with `verbatim_prompts=True` and checked again. |
| "Same async context" caveat | `ClaudeSDKClient`'s docstring still warns against using one client from different tasks, but 0.2.x uses detached tasks. Connecting, asking and disconnecting from different tasks was tested and works, so a shared client and a lock are enough. |
| Secret URL path | Replaced by Zitadel OAuth. The MCP SDK's own authorization-server helpers are discouraged for new servers, so the server is only a resource server: it checks Zitadel's JWTs and serves the protected resource metadata that points claude.ai at Zitadel. |
| `continue_session` / `--resume` | Removed. The persistent session replaces them. |

## Tuning

- **Model.** The session uses Claude Code's default model (Opus in testing; answers took 2 to 24
  seconds). For faster voice answers, add `model="sonnet"` to `build_options()` in `server.py`.
- **Timeout.** `QUESTION_TIMEOUT_SECONDS` in `server.py`.

## Troubleshooting

| Symptom | Fix |
|---|---|
| `Configuration error: …` at start | Fix the value it names in `.env`, or check that `AUTH_ISSUER` is reachable. |
| claude.ai says "Couldn't reach the MCP server" | The URL must be on port 443 (no `:8443` or other port). Check `tailscale funnel status` and that the server runs. `PUBLIC_URL` must equal the connector URL exactly. |
| Zitadel shows an error about the redirect URI or client | The connector must use the Zitadel client ID (Advanced settings), and the app must list `https://claude.ai/api/mcp/auth_callback`. |
| Log: `Rejected an access token: user '…' is not allowed` | You signed in with a different Zitadel user. Sign in as `ALLOWED_USER_ID`. |
| Log: `Rejected an access token: not a JWT` | The Zitadel app's Auth Token Type is still Bearer Token. Set it to JWT, then reconnect. |
| Log: `Rejected an access token: Audience doesn't match` | `AUTH_AUDIENCE` is not the Zitadel project ID of the app. |
| `421 Invalid Host header` | The request's Host is neither localhost nor `PUBLIC_URL`'s host. Check `PUBLIC_URL`. |
| Answers say Claude Code could not answer, and the log shows a login error | Run `claude` once and log in, or set `ANTHROPIC_API_KEY` in `.env`. |
| Answers get slow | Ask Claude to reset the session (`reset_session`). |
| "Did not answer within 120 seconds" when searching for something | The search covered too much (for example the whole disk). Name the folder in the question, or set `PROJECT_DIR` to a smaller folder such as `~/projects`. |

## Development

```sh
uv run pytest       # unit tests plus HTTP tests with a stub session and locally signed tokens, no Claude calls
ruff check . && ruff format .
```

## Sources

- claude.ai connector authentication (401, protected resource metadata, own OAuth client, callback
  URL): https://claude.com/docs/connectors/building/authentication
- claude.ai custom connectors: https://claude.com/docs/connectors/custom/add-unlisted.md ,
  https://claude.com/docs/connectors/building/index.md (240 s tool limit)
- Voice mode: https://support.claude.com/en/articles/11101966-using-voice-mode-on-claude-mobile-apps
- MCP Python SDK authorization (resource server, `TokenVerifier`, `validate_token_resource`):
  https://github.com/modelcontextprotocol/python-sdk/blob/main/docs/run/authorization.md
- Zitadel and RFC 8707: https://github.com/zitadel/zitadel/issues/12710
- Tailscale Funnel: https://tailscale.com/kb/1223/funnel
- Agent SDK options (`verbatim_prompts`, `setting_sources`, `tools`): the installed `claude_agent_sdk/types.py`
