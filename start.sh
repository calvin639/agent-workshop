#!/usr/bin/env bash
# Start (or restart) the Agent Console in the background and open it.
#   console/start.sh [port]        logs: ~/.agent-console/server.log
set -euo pipefail
DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
HOME_DIR="${AGENT_CONSOLE_HOME:-$HOME/.agent-console}"
PORT="${1:-8090}"
mkdir -p "$HOME_DIR"

if [ -f "$HOME_DIR/server.pid" ] && kill -0 "$(cat "$HOME_DIR/server.pid")" 2>/dev/null; then
  kill "$(cat "$HOME_DIR/server.pid")"
  sleep 0.5
fi
command -v herdr >/dev/null || command -v tmux >/dev/null \
  || echo "note: install Herdr (brew install herdr) so the console can start and answer agents" >&2

nohup python3 "$DIR/server.py" --port "$PORT" >"$HOME_DIR/server.log" 2>&1 &
echo $! >"$HOME_DIR/server.pid"
sleep 1
echo "Agent Console: http://127.0.0.1:$PORT   (log: $HOME_DIR/server.log)"
command -v open >/dev/null && open "http://127.0.0.1:$PORT" || true
