#!/bin/sh
# Handsfree installer for macOS and Linux:
#   curl -fsSL https://raw.githubusercontent.com/shrijayan/handsfree/main/install.sh | sh
# Installs uv (if missing) and handsfree, then starts the guided setup.
set -eu

PACKAGE="${HANDSFREE_PACKAGE:-git+https://github.com/shrijayan/handsfree}"

if ! command -v uv >/dev/null 2>&1; then
    echo "Installing uv, the Python tool installer (https://docs.astral.sh/uv/)..."
    curl -LsSf https://astral.sh/uv/install.sh | sh
    PATH="$HOME/.local/bin:$PATH"
    export PATH
fi

echo "Installing Handsfree..."
uv tool install --force "$PACKAGE"
BIN="$(uv tool dir --bin)/handsfree"

# The script itself arrives on stdin, so the setup questions read from the terminal.
if [ -r /dev/tty ]; then
    "$BIN" setup < /dev/tty
else
    echo "Installed. Run this to finish: handsfree setup"
fi
