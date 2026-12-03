#!/bin/bash
# OTA 刷写（备用）——走设备自带的 /update，免密
# 注意：这类设备单连接 + 丢包，实测成功率低；写坏只能靠 USB 救回，优先用 flash-serial.sh
set -u
cd "$(dirname "$0")/.."
IP=${1:-192.168.1.98}
SRC=firmware/.pio/build/d1_mini/firmware.bin
OUT=firmware/firmware-ota.bin
[ -f "$SRC" ] || { echo "找不到 $SRC，先跑：cd firmware && pio run"; exit 1; }

python3 - "$SRC" "$OUT" <<'PY'
import struct, sys
src, out = sys.argv[1], sys.argv[2]
d = open(src, 'rb').read()
# PlatformIO 的 bin 前面裹了 4KB eboot 引导头，OTA 必须剥掉，否则刷成砖
off = 4096 if (len(d) > 4096 and d[0] == 0xE9 and d[4096] == 0xE9) else 0
app = d[off:]
segs = app[1]; p = 8
for _ in range(segs):
    a, l = struct.unpack('<II', app[p:p+8]); p += 8 + l
body = bytearray(app[:p])
while len(body) % 16 != 15: body.append(0)
x = 0xEF
for b in body: x ^= b
body.append(x)
open(out, 'wb').write(bytes(body))
print(f"   源 {len(d)}B 剥头 {off} 输出 {len(body)}B checksum={hex(x)}")
PY

for i in 1 2 3 4 5 6; do
  echo "--- 第 $i 次"
  code=$(curl -s -m 120 -o /tmp/_ota -w "%{http_code}" \
        -F "update=@$OUT;filename=firmware.bin" "http://$IP/update")
  echo "    HTTP $code"
  case "$code" in 200*) echo ">>> 上传完成，设备重启中"; exit 0;; esac
  sleep 5
done
echo ">>> 失败。改用 tools/flash-serial.sh"
exit 1
