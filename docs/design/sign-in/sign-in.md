# Sign-in
> The built-in OAuth server: how a voice app gets a token with a 6-digit code, and the threat model.

Code: [voice_agent_bridge/auth.py](../../../voice_agent_bridge/auth.py). The MCP SDK provides the
OAuth endpoints (`/register`, `/authorize`, `/token`, `/revoke`, metadata); `BuiltInAuth` is the
provider behind them plus the `/login` page.

## Flow

```mermaid
sequenceDiagram
    participant App as Claude app
    participant B as Bridge
    participant O as Owner at the computer
    App->>B: POST /mcp (no token)
    B-->>App: 401, resource_metadata link
    App->>B: POST /register (redirect https://claude.ai/api/mcp/auth_callback)
    App->>B: GET /authorize (PKCE S256, state, resource)
    B->>O: 6-digit code in the terminal and a desktop notification
    B-->>App: redirect to /login?request=…
    O->>B: types the code on the /login page
    B-->>App: redirect to callback with code, state, iss
    App->>B: POST /token (code + PKCE verifier)
    B-->>App: access token (1 h) + refresh token (30 days, rotated)
```

## Threat model

- **Who can reach it:** anyone on the internet while the tunnel runs. Without a token, only the
  OAuth metadata, registration and the login page answer. `/mcp` returns 401.
- **What registration gives:** nothing. A registered app still needs the owner's code. Redirect
  URIs must be on `allowed_redirect_hosts` (default `claude.ai`, `localhost`, `127.0.0.1`; https, or
  http for localhost), checked at registration and again at authorization. At most 100 apps; unused
  ones are dropped first.
- **Guessing the code:** 6 digits, 5 minutes, 3 tries per login. After 10 wrong codes in total,
  sign-in locks until the bridge restarts, so an attacker's lifetime odds are at most 10 in a
  million. The cost: an attacker can lock sign-in, and the owner restarts.
- **Phishing the code:** an attacker can add the owner's URL to their own claude.ai account, which
  makes the bridge show a code. It reaches only the owner's screen. The login page names the app and
  warns to connect only what you started yourself.
- **Stored secrets:** `auth.json` (0600) holds app registrations and SHA-256 hashes of tokens; the
  tokens are 256-bit random values. Authorization codes and pending logins live only in memory.
  The file is the source of truth: the bridge reloads it whenever it changed on disk, so `logout`
  and `token` (separate processes) take effect on a running bridge at once.
- **Page hardening:** app names are HTML-escaped; `no-store`, `X-Frame-Options: DENY`, a strict CSP
  and `no-referrer` on every login response; form bodies over 2 KB are refused.
- **DNS rebinding:** only `localhost`, `127.0.0.1`, `::1` and the public host are accepted in `Host`.
- **What a token can do:** whatever the access mode allows, as the owner. In `full` that is
  everything the owner can do, including acting on prompt-injected instructions in files or web
  pages the agent reads.

Tokens are bound to the public URL (`resource`). `voice-agent-bridge logout` deletes every app and
token. `voice-agent-bridge token` creates a token that never expires, for clients that accept an
`Authorization` header; `logout` revokes it too.
