#!/usr/bin/env bash
# jocasta-wrapper.sh — symlinked to ~/.local/bin/jocasta.
# Activates the managed venv and execs the real jocasta CLI.

OPENJARVIS_HOME="${OPENJARVIS_HOME:-$HOME/.openjarvis}"
VENV="$OPENJARVIS_HOME/.venv"

if [[ ! -d "$VENV" ]]; then
    echo "jocasta: venv not found at $VENV" >&2
    echo "Re-run the installer: curl -fsSL https://codeWithNitish01.github.io/OpenJocasta/install.sh | bash" >&2
    exit 1
fi

exec "$VENV/bin/jocasta" "$@"
