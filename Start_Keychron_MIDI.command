#!/bin/bash
set -euo pipefail

DIR="$( cd "$( dirname "${BASH_SOURCE[0]}" )" >/dev/null 2>&1 && pwd )"
cd "$DIR"

REQ_FILE="$DIR/requirements.txt"
VENV_DIR="$DIR/venv"
VENV_PYTHON="$VENV_DIR/bin/python"
VENV_PIP="$VENV_DIR/bin/pip"
STAMP_FILE="$VENV_DIR/.requirements.sha256"

SETUP_ONLY=0
BRIDGE_ARGS=()
for arg in "$@"; do
    if [ "$arg" = "--setup-only" ]; then
        SETUP_ONLY=1
    else
        BRIDGE_ARGS+=("$arg")
    fi
done

echo "=========================================================="
echo "  🎹 Keychron K17 Max Rotary Knob -> Virtual MIDI Bridge  "
echo "=========================================================="
echo ""

if [ ! -f "$REQ_FILE" ]; then
    echo "[ERROR] Missing requirements file: $REQ_FILE" >&2
    exit 1
fi

if ! command -v python3 >/dev/null 2>&1; then
    echo "[ERROR] python3 is required but was not found in PATH." >&2
    exit 1
fi

requirements_hash() {
    shasum -a 256 "$REQ_FILE" | awk '{print $1}'
}

venv_binaries_valid() {
    [ -x "$VENV_PYTHON" ] && [ -x "$VENV_PIP" ]
}

verify_imports() {
    "$VENV_PYTHON" -c "import mido, rtmidi, pynput" >/dev/null 2>&1
}

setup_venv() {
    if [ -d "$VENV_DIR" ] && ! venv_binaries_valid; then
        echo "[WARN] Incomplete virtual environment detected at $VENV_DIR. Recreating..."
        rm -rf "$VENV_DIR"
    fi

    if [ ! -d "$VENV_DIR" ]; then
        echo "Creating virtual environment..."
        python3 -m venv "$VENV_DIR"
    fi

    echo "Installing dependencies from requirements.txt..."
    "$VENV_PIP" install -r "$REQ_FILE"

    if ! verify_imports; then
        echo "[ERROR] Dependency verification failed (could not import mido, rtmidi, pynput)." >&2
        exit 1
    fi

    requirements_hash > "$STAMP_FILE"
    echo "[OK] Environment verified and ready."
}

EXPECTED_HASH="$(requirements_hash)"
CURRENT_HASH=""
if [ -f "$STAMP_FILE" ]; then
    CURRENT_HASH="$(cat "$STAMP_FILE")"
fi

if ! venv_binaries_valid || ! verify_imports; then
    setup_venv
elif [ "$CURRENT_HASH" != "$EXPECTED_HASH" ]; then
    echo "requirements.txt changed or stamp missing; syncing dependencies..."
    setup_venv
fi

if [ "$SETUP_ONLY" -eq 1 ]; then
    echo "[OK] Setup-only check completed."
    exit 0
fi

echo "Starting MIDI Bridge..."
echo "Press Ctrl+C to stop."
echo ""

if [ ${#BRIDGE_ARGS[@]} -gt 0 ]; then
    exec "$VENV_PYTHON" "$DIR/bridge.py" "${BRIDGE_ARGS[@]}"
else
    exec "$VENV_PYTHON" "$DIR/bridge.py"
fi
