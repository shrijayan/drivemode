# Security

Voice Agent Bridge lets a remote voice app run a coding agent on your computer. Read
[docs/design/sign-in/sign-in.md](docs/design/sign-in/sign-in.md) for the threat model before
exposing it.

Good practice:

- Keep the tunnel on only while you use it (`tailscale funnel --https=443 off`).
- Use `ask` or `read-only` mode unless you need `full`. In `full`, text the agent reads (a web page,
  an issue, a file) can steer it, and it acts as you.
- If a token or this computer's sign-in may have leaked, run `voice-agent-bridge logout`.

## Reporting a vulnerability

Please report security problems privately through GitHub's **Security > Report a vulnerability**
on this repository, not in a public issue. Include steps to reproduce. You will get a reply within a
week.
