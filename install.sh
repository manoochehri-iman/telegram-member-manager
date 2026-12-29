#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"

echo "=== Telegram Member Manager - Guided Installer ==="

if ! command -v python3 >/dev/null 2>&1; then
    echo "[!] Python 3.11+ is required: https://www.python.org/downloads/"
    exit 1
fi

python3 -c 'import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)' || {
    echo "[!] Python 3.11+ is required: https://www.python.org/downloads/"
    exit 1
}
echo "[1/4] Python OK"

if [ ! -d .venv ]; then
    echo "[2/4] Creating virtual environment..."
    python3 -m venv .venv
else
    echo "[2/4] Virtual environment already exists"
fi

echo "[3/4] Installing dependencies..."
.venv/bin/python -m pip install --disable-pip-version-check -r requirements.txt

[ -f .env ] || cp .env.example .env

echo "[4/4] Starting guided setup..."
LANG_OPT="${1:-en}"
.venv/bin/python -m app.cli setup --lang "$LANG_OPT"

echo
echo "Setup complete. Start the bot with: .venv/bin/python -m app"
echo "Then send /start and /setup to your bot in Telegram."
