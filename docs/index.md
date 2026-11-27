# Docs index

- [overview.md](overview.md): what the bridge does, its scope, what it depends on, and the roadmap.
- [decisions/](decisions/): why each design choice was made, one file per decision.

## Design

How each subsystem works.

- **tasks/**: running agent work in the background so voice calls stay short.
  - [design/tasks/tasks.md](design/tasks/tasks.md): task lifecycle, the 20-second rule, approvals and parallel work.
- **sessions/**: finding, continuing and handing over agent sessions.
  - [design/sessions/sessions.md](design/sessions/sessions.md): finding earlier sessions, resume or fork, and continuing in the terminal.
- **sign-in/**: how a voice app gets a token.
  - [design/sign-in/sign-in.md](design/sign-in/sign-in.md): the built-in OAuth server, the pairing code and the threat model.

## Reference

What the code does, module by module.

- [reference/server.md](reference/server.md): the MCP tools the voice assistant calls.
- [reference/config.md](reference/config.md): every setting in `config.json`.
- [reference/cli.md](reference/cli.md): the `voice-agent-bridge` commands.
- [reference/backends.md](reference/backends.md): the backend interface, the background-session backend (default) and the SDK backend.
