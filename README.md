# Handsfri

Talk to Claude Code on your computer from the Claude app's voice mode, hands-free.

Ask a question while you drive. Claude Code does the work on your laptop, with your files and your
setup. When it needs a yes or no, the question is read to you and your spoken answer goes back.

**Website:** [shrijayan.github.io/handsfri](https://shrijayan.github.io/handsfri/)

## What you can say

- "What is the finance platform session doing?"
- "In speaking claw, run the tests." … "Yes, go ahead."
- "Anything new?"

## Install

```sh
# macOS and Linux
curl -fsSL https://raw.githubusercontent.com/shrijayan/handsfri/main/install.sh | sh
```

```powershell
# Windows (PowerShell)
irm https://raw.githubusercontent.com/shrijayan/handsfri/main/install.ps1 | iex
```

Or, with Node.js: `npx handsfri`. Setup asks a few questions, then opens claude.ai with the
connector already filled in. You need a Claude plan with custom connectors (Free allows one).

Handsfri updates itself in the background; `handsfri update` installs the latest release now. Run
`handsfri` on its own for a settings menu (status, access mode, connect an app, updates, log).

## Connect the Claude app

1. Click **Continue**, then **Connect**.
2. Type the 6-digit code that pops up on your computer.
3. On the connector's settings page, set the tools to **Always allow**, so voice mode does not stop
   to confirm.

That's it. The connector works in the Claude web, desktop and mobile apps. ChatGPT works too, in
typed chat on chatgpt.com only (setup's last step offers it).

## Is it safe?

- Only an app you approved with the 6-digit code can connect.
- The default `full` mode approves everything automatically (Claude Code runs with bypass
  permissions), so nothing stops to ask while you drive. For a spoken yes or no before every command
  or edit, use `handsfri mode ask`; for reading only, `handsfri mode read-only`.
- Details: [SECURITY.md](SECURITY.md) and [how sign-in works](docs/design/sign-in/sign-in.md).

## More

- [All commands](docs/reference/cli.md) (`handsfri logs`, `handsfri sessions`, …)
- [Access modes and settings](docs/reference/config.md)
- [Continue a voice task in your terminal](docs/design/sessions/sessions.md)
- [How it works](docs/overview.md) and the [docs index](docs/index.md)
- [Contributing](CONTRIBUTING.md)
- [MIT license](LICENSE)
