#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
if [[ ! -x ".venv/bin/python" ]]; then
    echo "[ERROR] Virtual environment not found at .venv/bin/python" >&2
    echo "Run ./setup_linux.sh first to create the environment." >&2
    exit 1
fi
exec ./.venv/bin/python server.py "$@"
