# 0001: Built-in sign-in with a pairing code

Status: Accepted
Date: 2026-11-28

## Context

The bridge exposes an agent that can act on the owner's computer, so it must not be usable by
anyone who learns its URL. Earlier versions used a secret token in the URL path (the URL is the
password, stored by the voice app and seen by the tunnel provider) and then Zitadel OAuth (secure,
but every new user must first run an identity provider). For an open-source tool aimed at anyone with
Claude Code, the first setup must take minutes.

## Decision

The bridge is its own OAuth authorization server, using the MCP SDK's endpoints with a custom
provider. Voice apps register dynamically. Authorization requires a 6-digit code that is shown only
on the owner's computer and typed into the bridge's login page. Tokens are opaque random values,
stored hashed; access tokens last an hour and refresh tokens rotate.

## Alternatives considered

- Secret URL path: one-minute setup, but the URL is a long-lived bearer secret.
- External OIDC (Zitadel, Auth0, Keycloak): strongest, but too much setup for most users.
- Approving sign-in by clicking on the computer instead of typing a code: needs a UI on the
  computer; possible once the tray exists.

## Consequences

No account anywhere is needed. The login page and the code display are new attack surface, handled
with redirect allowlists, short-lived codes, a global lockout after ten wrong codes, and an escaped,
frame-blocked page. An attacker can lock sign-in until the owner restarts the bridge.
