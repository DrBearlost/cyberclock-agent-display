#!/bin/bash
# launchd 入口：用 pid 文件管理子进程，避免 pkill 误杀
P=/Users/mike/.dsh/dsh-runtimes/dsh-primary-runtime/dependencies/python/bin/python3
# 设备 IP 变了就改这里（或在 ~/.dsh/agent-clock/env 里覆盖）
# 用 set -a 把 env 里的所有变量都导出，否则 CLOCK_FALLBACK 传不进子进程
if [ -f "$(dirname "$0")/env" ]; then
  set -a
  . "$(dirname "$0")/env"
  set +a
fi
: "${CLOCK_HOST:=192.168.1.98}"
export CLOCK_HOST
D=$HOME/.dsh/agent-clock
cd "$D/bin" || exit 1
for f in "$D"/*.pid; do
  [ -f "$f" ] && { kill "$(cat "$f")" 2>/dev/null; rm -f "$f"; }
done
sleep 1
$P statusd.py --daemon & echo $! > "$D/statusd.pid"
sleep 1
$P watch_sessions.py --daemon & echo $! > "$D/watch.pid"
wait
