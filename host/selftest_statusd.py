#!/usr/bin/env python3
"""
selftest_statusd.py —— 不碰真实设备，把 statusd 的整条链路确定性跑一遍。

用一个跑在 127.0.0.1 上的假设备替代真灯，另起一个被测中继（临时端口），验证：
  1. 事件接口立即返回（不等设备推送，不会把发送方拖到超时）
  2. 事件后 2 秒内点亮对应槽位
  3. 设备"重启"（点阵清零）后自动补亮 —— 这就是"用久了自己不亮"的修复点
  4. idle 事件熄灭
  5. 过期事件不点亮
  6. 不带 session 的事件不受 TTL 约束（DSH 侧由 watcher 自己收尾）
  7. /dots /state /health 与状态落盘都正常

用法：python3 host/selftest_statusd.py     （全绿才算通过）
"""

import json
import os
import socket
import subprocess
import sys
import threading
import time
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs

HERE = os.path.dirname(os.path.abspath(__file__))
BITS = [0] * 8
COLORS = [""] * 8
BLINK = [0] * 8
STEPS = []


def check(name, ok, detail=""):
    STEPS.append((name, bool(ok), detail))
    print(("  PASS  " if ok else "  FAIL  ") + name + ("   " + detail if detail else ""), flush=True)


def free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


class FakeDevice(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _json(self, obj):
        body = json.dumps(obj).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        path = self.path.split("?")[0]
        q = parse_qs(self.path.split("?", 1)[1]) if "?" in self.path else {}
        if path == "/status":
            self._json({"dots": "".join(str(b) for b in BITS), "ip": "127.0.0.1", "wifi": "FAKE"})
            return
        if path == "/dot":
            idx = int(q.get("idx", ["0"])[0])
            if 0 <= idx < 8:
                BITS[idx] = 1
                COLORS[idx] = q.get("color", [""])[0]
                BLINK[idx] = int(q.get("blink", ["0"])[0] or 0)
            self._json({"ok": True})
            return
        if path == "/ack":
            if "idx" in q:
                idx = int(q["idx"][0])
                if 0 <= idx < 8:
                    BITS[idx] = 0
            else:
                for i in range(8):
                    BITS[i] = 0
            self._json({"ok": True})
            return
        if path == "/reboot":
            for i in range(8):
                BITS[i] = 0
            self._json({"ok": True})
            return
        self._json({"ok": False})


def http_json(url, payload=None, timeout=6):
    if payload is None:
        req = urllib.request.Request(url)
    else:
        req = urllib.request.Request(url, data=json.dumps(payload).encode(),
                                     headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode() or "{}")


def wait_bits(slot, want, timeout):
    start = time.time()
    while time.time() - start < timeout:
        if BITS[slot] == want:
            return time.time() - start
        time.sleep(0.1)
    return None


def main():
    dev_port = free_port()
    relay_port = free_port()
    state_file = os.path.join("/tmp", "statusd_selftest_state.json")
    if os.path.exists(state_file):
        os.remove(state_file)

    dev = ThreadingHTTPServer(("127.0.0.1", dev_port), FakeDevice)
    threading.Thread(target=dev.serve_forever, daemon=True).start()

    env = dict(os.environ)
    env.update({
        "STATUSD_PORT": str(relay_port),
        "CLOCK_HOST": "127.0.0.1",
        "CLOCK_PORT": str(dev_port),
        "CLOCK_FALLBACK": "",
        "STATUSD_STATE_FILE": state_file,
        "MCODE_PLUGIN_STATE": os.path.join("/tmp", "statusd_selftest_mcode_state.json"),
    })
    proc = subprocess.Popen([sys.executable, os.path.join(HERE, "statusd.py")], env=env,
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    base = "http://127.0.0.1:" + str(relay_port)
    try:
        up = False
        for _ in range(100):
            try:
                if http_json(base + "/health", timeout=1).get("ok"):
                    up = True
                    break
            except Exception:
                time.sleep(0.1)
        check("中继启动并开始监听", up)
        if not up:
            return 1

        t0 = time.time()
        res = http_json(base + "/event", {"kind": "working", "slot": 4, "session": "s1"})
        dt = time.time() - t0
        check("事件接口立即返回（不阻塞在设备 I/O）", dt < 0.5 and res.get("queued") is True,
              str(round(dt, 3)) + "s " + str(res))

        took = wait_bits(4, 1, 4)
        check("事件后 2 秒内点亮槽位 4", took is not None and took < 2.5, str(took))

        http_json("http://127.0.0.1:" + str(dev_port) + "/reboot")
        took = wait_bits(4, 1, 10)
        check("设备重启（点阵清零）后自动补亮", took is not None, str(took))

        # 会话级的熄点要带 session（不带 session 的 slot 事件是 DSH 那一路）
        http_json(base + "/event", {"kind": "idle", "session": "s1"})
        took = wait_bits(4, 0, 10)
        check("idle 事件熄灭槽位 4", took is not None, str(took))

        old_ms = int((time.time() - 99999) * 1000)
        http_json(base + "/event", {"kind": "working", "slot": 5, "session": "s2", "at": old_ms})
        time.sleep(3)
        check("过期事件不点亮", BITS[5] == 0, str(BITS))

        http_json(base + "/event", {"kind": "working", "slot": 0})
        took = wait_bits(0, 1, 4)
        check("无 session 事件能点亮（DSH 侧）", took is not None, str(took))
        st = http_json(base + "/state")
        check("无 session 事件不受 TTL 约束", "0" in st.get("desired", {}), str(st.get("desired")))

        d = http_json(base + "/dots")
        check("/dots 返回设备真实点阵", d.get("dots") == "".join(str(b) for b in BITS), str(d))

        check("期望状态已落盘（重启不灭灯）", os.path.exists(state_file), state_file)

        # 10) 会话级事件：自动分配槽位，一个会话一颗点
        http_json(base + "/event", {"kind": "working", "session": "m1"})
        took = wait_bits(4, 1, 6)
        check("会话事件自动占一颗点（slot 4）", took is not None, str(took))
        http_json(base + "/event", {"kind": "working", "session": "m2"})
        took = wait_bits(5, 1, 6)
        check("第二个会话占另一颗点（slot 5）", took is not None, str(took))
        st = http_json(base + "/state")
        assign = st.get("assign", {})
        slots = list(assign.values())
        check("一个会话只有一颗点", len(set(slots)) == len(slots), str(assign))
        check("槽位都落在 MCode 预留区", all(s >= 4 for s in slots), str(slots))

        # 11) 审批优先：橙点硬闪
        http_json(base + "/event", {"kind": "approval", "session": "m3"})
        time.sleep(3)
        st = http_json(base + "/state")
        check("审批会话也拿到槽位", "m3" in st.get("assign", {}), str(st.get("assign")))
        check("审批点为硬闪（blink=1）", any(b == 1 for b in BLINK), str(BLINK))

        # 12) idle 让出：会话释放它的点
        st = http_json(base + "/state")
        m1_slot = st.get("assign", {}).get("m1")
        http_json(base + "/event", {"kind": "idle", "session": "m1"})
        took = wait_bits(m1_slot, 0, 8) if m1_slot is not None else None
        check("idle 后会话让出点", took is not None, str(took))
        st = http_json(base + "/state")
        check("让出后会话不再占槽位", "m1" not in st.get("assign", {}), str(st.get("assign")))

    finally:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except Exception:
            proc.kill()

    bad = [n for n, ok, _ in STEPS if not ok]
    print("")
    if bad:
        print("自检失败 " + str(len(bad)) + " 项：" + ", ".join(bad))
        return 1
    print("自检全部通过（" + str(len(STEPS)) + " 项）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
