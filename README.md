# ask-claude-code-mcp

A small MCP server that lets Claude on claude.ai (including the mobile apps) ask questions about a
codebase on your computer. Each question goes to one long-lived Claude Code session (Claude Agent
SDK) that can only read and search files in one project folder. Answers come back short and
conversational, so they work when read aloud.

```
claude.ai ──HTTPS──> Cloudflare Tunnel / ngrok ──> 127.0.0.1:8765/mcp/<SECRET_TOKEN>
                                                    └─> one read-only Claude Code session in PROJECT_DIR
```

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
- **Logging.** Each question, its duration, turns, model, cost (per question and session total) and
  token counts are logged to the console, plus blocked tool calls and rejected requests. The token
  never is.

## Requirements

- macOS or Linux, [uv](https://docs.astral.sh/uv/), Python 3.12 (uv installs it if needed).
- Claude Code logged in on this machine. No API key is needed: the Agent SDK runs its bundled Claude
  Code with the same login, so a Claude subscription works and questions count against its usage
  limits. The dollar amounts in the log are Claude Code's estimate at API prices. To use an API key
  instead, set `ANTHROPIC_API_KEY` in `.env`.
- `cloudflared` (or `ngrok`) to give claude.ai a public HTTPS URL.
- A claude.ai plan with custom connectors: Free (one custom connector), Pro, Max, Ultra, Team or
  Enterprise.

## Setup

```sh
cd ask-claude-code-mcp
uv sync
```

Write `.env` with a fresh token. Change the folder at the end of the second line to your codebase:

```sh
TOKEN=$(python3 -c 'import secrets; print(secrets.token_urlsafe(32))')
printf 'PROJECT_DIR=%s\nSECRET_TOKEN=%s\nPORT=8765\n' "$HOME/projects/personal/ask-claude-code-mcp" "$TOKEN" > .env
unset TOKEN
```

The token is 43 random URL-safe characters (256 bits) and is never printed. The server refuses to
start with a token shorter than 32 characters or with characters outside `A-Z a-z 0-9 _ -`, or with
a `PROJECT_DIR` that does not exist. `.env.example` lists the same settings if you prefer to edit by
hand.

`PROJECT_DIR` can be one project, a folder of projects such as `~/projects`, your home folder, or
`/` for the whole disk. Broader is slower: searching by name across the whole disk often runs into
the 120-second limit, so name the folder in your question ("in my speaking-claw project…"). With `~`
or `/`, the server logs a warning at start, and everything except the blocked secret locations below
is readable by anyone with the URL.

Never paste the token, or the connector URL that contains it, into chats or screenshots. To replace
it, run this, restart the server and add the connector again:

```sh
sed -i '' "s|^SECRET_TOKEN=.*|SECRET_TOKEN=$(python3 -c 'import secrets; print(secrets.token_urlsafe(32))')|" .env
```

## Run

```sh
uv run server.py
```

You should see `Uvicorn running on http://127.0.0.1:8765`. The server only listens on 127.0.0.1;
the tunnel is what makes it reachable. Stop it with Ctrl+C.

## Test locally with the MCP Inspector

Run these in the project folder. They read the token from `.env`, so it is not typed or shown.

```sh
# Web UI, already pointed at the server:
npx @modelcontextprotocol/inspector --transport http \
  --server-url "http://localhost:8765/mcp/$(grep '^SECRET_TOKEN=' .env | cut -d= -f2)"

# Command line:
npx @modelcontextprotocol/inspector --cli "http://localhost:8765/mcp/$(grep '^SECRET_TOKEN=' .env | cut -d= -f2)" \
  --transport http --method tools/call --tool-name ask_claude_code \
  --tool-args-json '{"question": "What does this project do?"}'
```

Notes:

- Open the URL the Inspector prints; it contains its own access token.
- The Inspector 2.x needs Node 22.23.4+, 24.22.1+ or 26.12.1+. On an older Node, update it or use
  `npx @modelcontextprotocol/inspector@v1-latest` (there, choose transport Streamable HTTP, paste the
  URL and click Connect).
- The Inspector gives up on a call after 60 seconds by default, so test with short questions.

## Expose it with Cloudflare Tunnel

In a second terminal (leave it running):

```sh
cloudflared tunnel --url http://localhost:8765 --http-host-header localhost:8765 2>&1 | tee /tmp/cloudflared.log
```

When it shows `Registered tunnel connection`, copy your connector URL
(`https://<random-words>.trycloudflare.com/mcp/<SECRET_TOKEN>`) straight to the clipboard. Run this
in the project folder; the URL is not shown, and the terminal's line wrapping cannot cut it:

```sh
echo -n "$(grep -o 'https://[a-z0-9-]*\.trycloudflare\.com' /tmp/cloudflared.log | tail -1)/mcp/$(grep '^SECRET_TOKEN=' .env | cut -d= -f2)" | pbcopy
```

Good to know:

- **Why `--http-host-header`:** the MCP SDK protects servers on 127.0.0.1 against DNS rebinding by
  only accepting a `Host` header of `localhost:<port>` or `127.0.0.1:<port>`, port included. Without
  the flag, cloudflared forwards the public `*.trycloudflare.com` host and every request fails with
  `421 Invalid Host header`.
- **Long answers work.** Cloudflare's docs say quick tunnels don't support Server-Sent Events, but
  through a real quick tunnel, tool calls of 40 and 130 seconds both returned correctly (the server
  sends a keep-alive every 15 seconds, which also beats Cloudflare's 125-second idle limit).
- **The URL changes every time cloudflared starts.** A claude.ai connector's URL can't be edited,
  so remove the connector and add it again. For a stable URL, use ngrok's free static domain (below)
  or a named Cloudflare tunnel on your own domain (`cloudflared tunnel create`, with
  `originRequest: { httpHostHeader: localhost:8765 }` on its ingress rule).
- The `Failed to initialize DNS local resolver` error that cloudflared may log does not matter here.

### Alternative: ngrok

ngrok's free plan gives you one domain that stays the same across restarts, so the connector URL
does not change. Save this as `ngrok-policy.yml`:

```yaml
on_http_request:
  - actions:
      - type: add-headers
        config:
          headers:
            host: "localhost:8765"
```

Then run `ngrok http 8765 --traffic-policy-file ngrok-policy.yml` and use
`https://<your-domain>.ngrok-free.app/mcp/<SECRET_TOKEN>`. (`--host-header=rewrite` still works but
is deprecated.)

## Add it to claude.ai

1. Copy the connector URL with the `pbcopy` command above.
2. On claude.ai, open **Customize > Connectors** (in the desktop app it may be called **Plugins**),
   then **Add > Add custom connector**. On Team or Enterprise, an Owner adds it under
   **Organization settings > Connectors**.
3. Enter a name (for example "My codebase"), paste the URL, and click **Continue**.
4. For authentication choose **No sign-in**. If claude.ai first says it couldn't check the server or
   couldn't determine how it signs in, choose **Continue anyway** and then **No sign-in**. Click
   **Add**, then **Connect** if it shows.
5. In a chat, click **+**, open **Connectors**, and switch it on. Ask, for example, "Ask Claude Code
   what this project does." To skip the approval prompt each time (handy in voice), set
   `ask_claude_code` to **Always allow** on the connector's page.

Connectors added on the web also appear in the iOS and Android apps. Anthropic says connectors work
in voice mode the same way as in text chat, but its examples only name its own connectors, so
custom connectors in voice mode are not confirmed; try it. claude.ai allows up to 240 seconds per
tool call; this server stops at 120.

## Security

**Who can reach it:** anyone who knows the full URL, while the tunnel runs. The secret path is the
only credential; any other path gets a plain 404 before Claude Code is involved.

**What a caller can do:**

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
hooks, plugins, MCP servers and auto memory (`setting_sources=[]`, `strict_mcp_config=True`). Claude
Code's environment gets an empty `SECRET_TOKEN`. On every turn the server checks the tool list
Claude Code reports and refuses the session if it offers anything beyond Read, Grep and Glob.

**Weak points:**

- The token is in the URL. claude.ai stores it, and Cloudflare or ngrok see it because they end TLS.
  If your claude.ai organization has the beta **Request headers** option for custom connectors, a
  header token would be safer, but this server does not support that yet.
- Only run the tunnel while you use it.
- The server never logs the token: uvicorn's access log is off, the MCP SDK only ever sees the path
  `/mcp`, and rejected paths are logged with anything token-like replaced by its length, for
  example `Rejected POST /mcp/<42 chars>`.

## How this differs from the original request

| Request | What was built, and why |
|---|---|
| FastMCP | The current MCP Python SDK is 2.x, where FastMCP was renamed `MCPServer` (`from mcp.server.mcpserver import MCPServer`). Same style of API. |
| `allowed_tools=["Read","Grep","Glob"]` | Not used. A bare allow rule approves those tools for any path, so Claude Code read files outside `PROJECT_DIR` in testing. Instead `tools=["Read","Grep","Glob"]` makes them the only tools, and `permission_mode="dontAsk"` denies anything outside the project. Bash, Edit, Write and other mutating tools are also in `disallowed_tools`. |
| Settings | `setting_sources=None` (the SDK default) loads all your Claude Code settings, hooks and plugins, so it is set to `[]`. CLAUDE.md is then not loaded automatically; the agent is told to read it if needed. |
| Not in the request: `@file` mentions and `/commands` | A review found that `@/any/path` in a question made Claude Code read that file, outside the project too, and that `/config` ran. Both were reproduced, then turned off with `verbatim_prompts=True` and checked again. |
| "Same async context" caveat | `ClaudeSDKClient`'s docstring still warns against using one client from different tasks, but 0.2.x uses detached tasks. Connecting, asking and disconnecting from different tasks was tested and works, so a shared client and a lock are enough. |
| Tunnel command | Needs `--http-host-header localhost:8765` (or the ngrok policy file), see above. |
| `continue_session` / `--resume` | Removed. The persistent session replaces them. |

## Tuning

- **Model.** The session uses Claude Code's default model (Opus in testing; answers took 2 to 24
  seconds). For faster voice answers, add `model="sonnet"` to `build_options()` in `server.py`.
- **Timeout.** `QUESTION_TIMEOUT_SECONDS` in `server.py`.

## Troubleshooting

| Symptom | Fix |
|---|---|
| `Configuration error: …` at start | Fix the value it names in `.env`. |
| claude.ai can't connect; the log shows `Rejected POST /` or another path | The connector URL is wrong. It must end in `/mcp/<SECRET_TOKEN>` with nothing after it; `/mcp/<43 chars>` with a different length means the token was cut. Copy it again with the `pbcopy` command, then remove and re-add the connector. |
| `421 Invalid Host header` | Start cloudflared with `--http-host-header localhost:8765` (or use the ngrok policy file). |
| HTTP 530 from the tunnel URL | cloudflared is not running. Start it again; the URL will be new. |
| Answers say Claude Code could not answer, and the log shows a login error | Run `claude` once and log in, or set `ANTHROPIC_API_KEY` in `.env`. |
| Answers get slow | Ask Claude to reset the session (`reset_session`). |
| "Did not answer within 120 seconds" when searching for something | The search covered too much (for example the whole disk). Name the folder in the question, or set `PROJECT_DIR` to a smaller folder such as `~/projects`. |

## Development

```sh
uv run pytest       # unit tests plus an HTTP test with a stub session, no Claude calls
ruff check . && ruff format .
```

## Sources

- claude.ai custom connectors: https://claude.com/docs/connectors/custom/add-unlisted.md ,
  https://support.claude.com/en/articles/11175166-get-started-with-custom-connectors-using-remote-mcp ,
  https://claude.com/docs/connectors/building/index.md (240 s tool limit)
- Voice mode: https://support.claude.com/en/articles/11101966-using-voice-mode-on-claude-mobile-apps
- Cloudflare quick tunnels and timeouts: https://developers.cloudflare.com/tunnel/get-started/quick-tunnels/ ,
  https://developers.cloudflare.com/fundamentals/reference/connection-limits/
- ngrok: https://ngrok.com/docs/agent/cli , https://ngrok.com/docs/gateway/endpoints/http ,
  https://ngrok.com/docs/pricing-limits/free-plan-limits
- MCP Inspector: https://github.com/modelcontextprotocol/inspector ,
  https://modelcontextprotocol.io/docs/2026-07-28/tools/inspector/cli.md
- Agent SDK options (`verbatim_prompts`, `setting_sources`, `tools`): the installed `claude_agent_sdk/types.py`
