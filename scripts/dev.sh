#!/usr/bin/env bash
# Run POC Maker locally. `scripts/dev.sh` = backend (serves the built UI) on :8900.
# `scripts/dev.sh ui` also starts the Vite dev server on :5173 with hot reload.
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
export PATH="$HOME/.local/bin:$PATH"
# Coding agents and the deploy stage run npm/uv; make sure both are on PATH for the backend process.
export NVM_DIR="$HOME/.nvm"
[ -s "$NVM_DIR/nvm.sh" ] && . "$NVM_DIR/nvm.sh"
cd "$ROOT/backend"
uv sync -q
if [ "${1:-}" = "ui" ]; then
  (source ~/.nvm/nvm.sh 2>/dev/null || true; cd "$ROOT/frontend" && npm run dev -- --host 127.0.0.1) &
fi
exec uv run python -m pocmaker
