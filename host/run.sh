#!/bin/bash
# 一起拉起中继 + 会话监听；用 pid 文件管理，避免 pkill 误杀
set -u
DIR="$(cd "$(dirname "$0")" && pwd)"
PY=${PYTHON:-python3}
LOG=${AGENT_CLOCK_LOG:-$HOME/.dsh/agent-clock}
mkdir -p "$LOG"

for f in "$LOG"/*.pid; do
  [ -f "$f" ] && { kill "$(cat "$f")" 2>/dev/null; rm -f "$f"; }
done
sleep 1

cd "$DIR" || exit 1
$PY statusd.py --daemon & echo $! > "$LOG/statusd.pid"
sleep 1
$PY watch_sessions.py --daemon & echo $! > "$LOG/watch.pid"
wait
