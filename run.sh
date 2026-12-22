#!/usr/bin/env bash
set -euo pipefail

cd "$(dirname "$0")"
PORT="${PORT:-8998}"
HOST="${HOST:-0.0.0.0}"

if [ ! -f "data/images/base-rootfs.ext4" ] || [ ! -x "data/bin/firecracker" ]; then
    echo "Artifacts not found in data/. Running ./scripts/setup.sh..."
    ./scripts/setup.sh
fi

echo "Starting Firecracker MicroVM Studio on http://127.0.0.1:${PORT}"
exec uv run uvicorn app.main:app --host "$HOST" --port "$PORT"
