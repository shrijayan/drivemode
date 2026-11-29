#!/bin/sh
# Handsfri installer for macOS and Linux:
#   curl -fsSL https://raw.githubusercontent.com/shrijayan/handsfri/main/install.sh | sh
# Installs uv (if missing) and handsfri, then starts the guided setup.
set -eu

REPO="https://github.com/shrijayan/handsfri"
if [ -n "${HANDSFRI_PACKAGE:-}" ]; then
    PACKAGE="$HANDSFRI_PACKAGE"
else
    # The latest release; before the first release GitHub lands on /releases and main is used.
    LATEST="$(curl -fsSLI -o /dev/null -w '%{url_effective}' "$REPO/releases/latest")"
    case "$LATEST" in
        */releases/tag/*) PACKAGE="git+$REPO@${LATEST##*/tag/}" ;;
        *)
            echo "No release published yet; installing the latest code."
            PACKAGE="git+$REPO"
            ;;
    esac
fi

if ! command -v uv >/dev/null 2>&1; then
    echo "Installing uv, the Python tool installer (https://docs.astral.sh/uv/)..."
    curl -LsSf https://astral.sh/uv/install.sh | sh
    PATH="$HOME/.local/bin:$PATH"
    export PATH
fi

echo "Installing Handsfri..."
uv tool install --force "$PACKAGE"
BIN="$(uv tool dir --bin)/handsfri"

# The script itself arrives on stdin, so the setup questions read from the terminal, opened by its
# device path: Claude Code (Bun) crashes on a stdin opened from /dev/tty on macOS.
TERMINAL="/dev/$(ps -o tty= -p $$ 2>/dev/null | tr -d ' ')"
if [ -c "$TERMINAL" ] && [ -r "$TERMINAL" ]; then
    "$BIN" setup < "$TERMINAL"
else
    echo "Installed. Run this to finish: handsfri setup"
fi
