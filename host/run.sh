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

alive() {
  [ -n "$1" ] && kill -0 "$1" 2>/dev/null
}

start_statusd() {
  "$P" statusd.py --daemon & echo $! > "$D/statusd.pid"
}

start_watch() {
  "$P" watch_sessions.py --daemon & echo $! > "$D/watch.pid"
}

# 清掉上一轮的残留进程
for f in "$D"/*.pid; do
  [ -f "$f" ] && { kill "$(cat "$f")" 2>/dev/null; rm -f "$f"; }
done
sleep 1
start_statusd
sleep 1
start_watch

# 守护：launchd 的 KeepAlive 只管 run.sh 本身，statusd / watcher 崩了没人管。
# 这里每 5 秒查一次，掉了就拉起来 —— "用久了自己不亮"不用手动救。
while true; do
  sleep 5
  SPID=$(cat "$D/statusd.pid" 2>/dev/null)
  WPID=$(cat "$D/watch.pid" 2>/dev/null)
  if ! alive "$SPID"; then
    echo "$(date "+%H:%M:%S") statusd 掉了，重新拉起" >> "$D/run.log"
    start_statusd
  fi
  if ! alive "$WPID"; then
    echo "$(date "+%H:%M:%S") watcher 掉了，重新拉起" >> "$D/run.log"
    start_watch
  fi
done
