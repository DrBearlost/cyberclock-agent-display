#!/bin/bash
# locate-clock.sh —— 在局域网里找出 ESP 系设备（Cyber clock / D1 mini / 各类 IoT）
# 用法: ./locate-clock.sh [网段前缀，默认自动取默认网卡前三级]
set -u
IFACE=$(route -n get default 2>/dev/null | awk '/interface:/{print $2}')
IP=$(ipconfig getifaddr "$IFACE" 2>/dev/null)
PREFIX=${1:-$(echo "$IP" | awk -F. '{print $1"."$2"."$3}')}
echo "网卡: $IFACE  本机: $IP  扫描网段: $PREFIX.0/24"
echo

echo "=== 1) mDNS 找 ArduinoOTA / ESP 设备（最快最准）"
(dns-sd -B _arduino._tcp local. > /tmp/_ota.txt 2>&1 &
 dns-sd -B _http._tcp   local. > /tmp/_http.txt 2>&1 &
 sleep 8; kill %1 %2 2>/dev/null) >/dev/null 2>&1
grep -E "Add" /tmp/_ota.txt 2>/dev/null | awk '{print "  OTA 设备: "$NF}' | sort -u
echo

echo "=== 2) ping 扫一遍，填 ARP 表"
for i in $(seq 1 254); do ping -c1 -W200 "$PREFIX.$i" >/dev/null 2>&1 & done
wait
echo

echo "=== 3) 按 MAC 厂商筛 ESP（Espressif OUI 片段）"
arp -a | grep -iE "24:0a:c4|84:f3:eb|3c:61:05|3c:71:bf|40:91:51|48:3f:da|4c:11:ae|4c:75:25|54:5a:a6|5c:cf:7f|60:01:94|68:c6:3a|7c:9e:bd|7c:df:a1|84:0d:8e|8c:aa:b5|90:38:0c|a0:20:a6|a4:cf:12|ac:67:b2|b4:e6:2d|c4:4f:33|cc:50:e3|d8:a0:1d|dc:4f:22|e8:68:e7|ec:fa:bc|f0:08:d1|f4:cf:a2|08:3a:f2|10:52:1c|24:6f:28|34:94:54|94:b5:55|c8:c9:a3|d4:8a:fc" \
  | sed 's/^/  /'
echo

echo "=== 4) 探 80 端口上的 ESP 配置/更新页"
nmap -p 80 --open -Pn -T4 "$PREFIX.0/24" 2>/dev/null | awk '/Nmap scan report/{gsub(/[()]/,"",$NF); ip=$NF} /^80\/tcp/{print ip}' | sort -u | while read h; do
  body=""
  for _t in 1 2 3 4; do
    body=$(curl -s -m 8 "http://$h/" 2>/dev/null)
    [ -n "$body" ] && break
    sleep 3   # ESP 单连接 + WiFi 省电，常常要试几次
  done
  case "$body" in
    *"action='/update'"*) echo "  >>> $h  = ESP8266 WebUpdater（免密，可直接刷固件）";;
    *) echo "  -   $h  = 有 80 端口，页面非 WebUpdater（可能是别的设备）";;
  esac
done
