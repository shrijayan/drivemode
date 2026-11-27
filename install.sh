#!/bin/sh
# Voice Agent Bridge installer for macOS and Linux:
#   curl -fsSL https://raw.githubusercontent.com/<owner>/voice-agent-bridge/main/install.sh | sh
# Installs uv (if missing) and voice-agent-bridge, then starts the guided setup.
set -eu

PACKAGE="${VOICE_AGENT_BRIDGE_PACKAGE:-voice-agent-bridge}"

if ! command -v uv >/dev/null 2>&1; then
    echo "Installing uv, the Python tool installer (https://docs.astral.sh/uv/)..."
    curl -LsSf https://astral.sh/uv/install.sh | sh
    PATH="$HOME/.local/bin:$PATH"
    export PATH
fi

echo "Installing Voice Agent Bridge..."
uv tool install --force "$PACKAGE"
BIN="$(uv tool dir --bin)/voice-agent-bridge"

# The script itself arrives on stdin, so the setup questions read from the terminal.
if [ -r /dev/tty ]; then
    "$BIN" setup < /dev/tty
else
    echo "Installed. Run this to finish: voice-agent-bridge setup"
fi
