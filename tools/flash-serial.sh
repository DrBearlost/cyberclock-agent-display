#!/bin/bash
# USB 串口刷写（推荐）——自动找串口，把 firmware/.pio 里的完整镜像写到 0x0
set -u
cd "$(dirname "$0")/.."
BIN=firmware/.pio/build/d1_mini/firmware.bin
[ -f "$BIN" ] || { echo "找不到 $BIN，先跑：cd firmware && pio run"; exit 1; }

PORT=${1:-}
if [ -z "$PORT" ]; then
  for p in /dev/cu.usbserial* /dev/cu.wchusbserial* /dev/cu.SLAB_USBtoUART* /dev/cu.usbmodem*; do
    [ -e "$p" ] && PORT=$p && break
  done
fi
if [ -z "${PORT:-}" ]; then
  echo "没找到串口。检查："
  echo "  1) 用的是不是【能传数据】的 Micro USB 线（一拖三线通常只有电源）"
  echo "  2) CH340 驱动装了吗（macOS 11+ 需要 DriverKit 版）"
  echo "  3) 用 system_profiler SPUSBHostDataType 看设备在不在总线上"
  exit 1
fi

echo "串口: $PORT"
echo "镜像: $BIN ($(du -h "$BIN" | cut -f1))"
python3 -m esptool --port "$PORT" --baud 460800 --before default_reset --after hard_reset \
  write_flash --flash_mode dio --flash_freq 40m --flash_size 4MB 0x0 "$BIN"
echo ">>> 完成。拔插电源，首次会以 CyberClock-Setup 热点启动"
