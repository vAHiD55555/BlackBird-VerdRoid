#!/usr/bin/env bash
# BlackBird Parallel — one-command start (paper only).
# Uses .env next to this file when present.
cd "$(dirname "$0")" || exit 1
if [ -z "$PORT" ] && [ -z "$BLACKBIRD_PORT" ]; then
  export PORT=20089
  export BLACKBIRD_PORT=20089
fi
exec python run_dashboard.py
