#!/usr/bin/env python3
"""
statusd.py —— DeepSeek Harness 状态 → Cyber clock 显示屏 的中继

设计目标：任何会"产生事件"的东西（DSH 插件、shell 脚本、cron、curl）都只需要
POST 一条 JSON 到 127.0.0.1:7878，屏幕由这里统一负责"怎么显示"。

用法:
    python3 statusd.py                      # 前台跑，日志打到 stdout
    python3 statusd.py --daemon             # 后台跑，日志写 ~/.dsh/agent-clock/statusd.log

接口:
    POST /event  {"kind":"approval|question|working|done|error|idle|say",
                  "text":"...",        # 可选，屏上显示的文字
                  "color":"FFC800",    # 可选，六位十六进制
                  "dur":0}             # 可选，0=常驻（直到下一条），>0=秒
    GET  /state                            # 当前状态（JSON）
    POST /say    {"text":"...","color":"..","dur":3}   # 直接推一条，不参与状态机
    GET  /health

屏幕协议（cyberclock 固件）:
    GET /say?text=<urlenc>&color=<RRGGBB>&dur=<秒>
    GET /clear
    GET /status

显示约定（32×8 只能放 5 个字符，所以只用短词 + 颜色 + 闪烁）:
    approval  → "!APPR" 黄闪 + 详情滚动（! 开头固件会自动闪）
    question  → "!ASK"  青闪
    working   → "RUN"   青
    done      → "OK"    绿，6 秒后回到价格/时钟
    error     → "ERR"   红，常驻
    idle      → 清屏，回价格/时钟
"""

import argparse
import json
import os
import re
import sys
import threading
import time
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

# 优先用 mDNS 主机名（IP 变了也不怕），失败再退回固定 IP
CLOCK = os.environ.get("CLOCK_HOST", "cyberclock.local")
CLOCK_FALLBACK = [x for x in os.environ.get("CLOCK_FALLBACK", "192.168.1.98").split(",") if x]
CLOCK_PORT = int(os.environ.get("CLOCK_PORT", "80"))
BIND = ("127.0.0.1", int(os.environ.get("STATUSD_PORT", "7878")))
LOG_DIR = os.path.expanduser("~/.dsh/agent-clock")
STATE_FILE = os.path.join(LOG_DIR, "state.json")

# 颜色
C_APPROVAL = "FFC800"   # 黄
C_QUESTION = "00C8FF"   # 青
C_WORKING  = "00C8FF"
C_DONE     = "00FF88"   # 绿
C_ERROR    = "FF3030"   # 红

# 状态 → 呼吸点：(颜色, 呼吸周期, 常驻/秒)
#   工作 = 红   待审批/待回答 = 橙   完成 = 绿（常驻，直到用户查看）
# (颜色, 呼吸周期, 是否硬闪, 常驻秒)
DOT = {
    "working":  ("FF2020", 12, False, 0),
    "approval": ("FF8000", 4,  True,  0),
    "question": ("FF8000", 4,  True,  0),
    "done":     ("00FF60", 26, False, 0),
    "error":    ("FF0000", 4,  True,  0),
}

_live = {
    "kind": "idle",
    "detail": "",
    "since": time.time(),
    "last_push": None,
    "last_error": None,
    "pushes": 0,
}
_lock = threading.Lock()


def log(msg: str) -> None:
    line = f"{time.strftime('%H:%M:%S')} {msg}"
    print(line, flush=True)


def clock_get(path: str, timeout: float = 6.0) -> str | None:
    hosts = [CLOCK] + [h for h in CLOCK_FALLBACK if h != CLOCK]
    last_err = None
    for host in hosts:
        url = f"http://{host}:{CLOCK_PORT}{path}"
        try:
            with urllib.request.urlopen(url, timeout=timeout) as r:
                return r.read().decode("utf-8", "replace")
        except Exception as e:  # noqa: BLE001 - 设备偶发丢包，重试交给上层
            last_err = f"{host}: {e}"
    if last_err:
        with _lock:
            _live["last_error"] = f"{time.strftime('%H:%M:%S')} {last_err}"
    return None


def clock_push(text: str, color: str, dur: int, retries: int = 3) -> bool:
    q = urllib.parse.urlencode({"text": text, "color": color, "dur": dur})
    for i in range(retries):
        if clock_get(f"/say?{q}") is not None:
            with _lock:
                _live["last_push"] = {"text": text, "color": color, "dur": dur,
                                      "at": time.time()}
                _live["pushes"] += 1
            log(f"push  {text!r} {color} dur={dur}")
            return True
        time.sleep(0.8 * (i + 1))
    log(f"push  FAILED {text!r}")
    return False


def clock_dot(color: str, speed: int, dur: int = 0, slot: int = 0,
              blink: bool = False, retries: int = 3) -> bool:
    q = urllib.parse.urlencode({"color": color.lstrip("#"), "speed": speed,
                                "dur": dur, "idx": slot,
                                "blink": 1 if blink else 0})
    for i in range(retries):
        if clock_get(f"/dot?{q}") is not None:
            with _lock:
                _live["last_push"] = {"dot": color, "speed": speed, "at": time.time()}
                _live["pushes"] += 1
            log(f"dot   {color} period={speed} dur={dur}")
            return True
        time.sleep(0.5 * (i + 1))
    log(f"dot   FAILED {color}")
    return False


def clock_ack(slot: int | None = None, retries: int = 3) -> bool:
    path = "/ack" if slot is None else f"/ack?idx={slot}"
    for i in range(retries):
        if clock_get(path) is not None:
            log("ack   → 状态点熄灭")
            return True
        time.sleep(0.5 * (i + 1))
    log("ack FAILED")
    return False


def clock_clear(retries: int = 3) -> bool:
    for i in range(retries):
        if clock_get("/clear") is not None:
            log("clear → 回到价格/时钟")
            return True
        time.sleep(0.8 * (i + 1))
    log("clear FAILED")
    return False


def short(detail: str, limit: int = 40) -> str:
    """把详情压成适合滚动的一行：去掉换行与多余空白，限长。"""
    s = re.sub(r"\s+", " ", detail or "").strip()
    return s[:limit]


def apply_event(kind: str, detail: str = "", color: str | None = None,
                dur: int | None = None, slot: int = 0) -> dict:
    kind = (kind or "").strip().lower()
    with _lock:
        prev = _live["kind"]
        _live["kind"] = kind
        _live["detail"] = detail
        if prev != kind:
            _live["since"] = time.time()

    if kind in ("idle", "ack"):
        clock_ack(slot if slot else None)
        with _lock:
            _live["kind"] = "idle"
        return {"ok": True, "kind": "idle"}

    if kind == "say":                       # 手动推文字（保留）
        c = (color or C_WORKING).lstrip("#")
        d = 4 if dur is None else dur
        ok = clock_push(detail or " ", c, d)
        return {"ok": ok, "kind": kind}

    spec = DOT.get(kind)
    if spec is None:                        # 未知类型 → 当工作中处理
        spec = DOT["working"]
    c, speed, blink, d = spec
    if color:
        c = color.lstrip("#")
    if dur is not None:
        d = dur
    ok = clock_dot(c, speed, d, slot, blink)
    return {"ok": ok, "kind": kind, "color": c, "period": speed}


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):   # 静音默认访问日志
        pass

    def _send(self, code: int, obj) -> None:
        body = json.dumps(obj, ensure_ascii=False).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        # 允许 DSH 的 Web UI（另一个端口）直接 POST 过来
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")
        self.send_header("Access-Control-Allow-Methods", "POST, GET, OPTIONS")
        self.end_headers()
        self.wfile.write(body)

    def do_OPTIONS(self):  # noqa: N802  CORS 预检
        self.send_response(204)
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")
        self.send_header("Access-Control-Allow-Methods", "POST, GET, OPTIONS")
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_GET(self):  # noqa: N802
        if self.path.startswith("/health"):
            return self._send(200, {"ok": True})
        if self.path.startswith("/state"):
            with _lock:
                return self._send(200, dict(_live))
        return self._send(404, {"ok": False, "error": "not found"})

    def do_POST(self):  # noqa: N802
        n = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(n) if n else b"{}"
        try:
            data = json.loads(raw or b"{}")
        except Exception:
            return self._send(400, {"ok": False, "error": "bad json"})

        if self.path.startswith("/event"):
            r = apply_event(data.get("kind", "say"), data.get("text", ""),
                            data.get("color"), data.get("dur"),
                            int(data.get("slot", 0) or 0))
            return self._send(200, r)
        if self.path.startswith("/say"):
            r = apply_event("say", data.get("text", ""), data.get("color"), data.get("dur"))
            return self._send(200, r)
        return self._send(404, {"ok": False, "error": "not found"})


def main() -> None:
    global CLOCK
    ap = argparse.ArgumentParser()
    ap.add_argument("--daemon", action="store_true", help="后台运行并写日志文件")
    ap.add_argument("--clock", default=CLOCK)
    args = ap.parse_args()
    CLOCK = args.clock

    os.makedirs(LOG_DIR, exist_ok=True)
    if args.daemon:
        logf = open(os.path.join(LOG_DIR, "statusd.log"), "a", buffering=1)
        sys.stdout = logf          # type: ignore[assignment]
        sys.stderr = logf          # type: ignore[assignment]

    log(f"statusd 启动  bind={BIND[0]}:{BIND[1]}  clock={CLOCK}:{CLOCK_PORT}")
    st = clock_get("/status")
    log(f"clock /status → {st}")

    srv = ThreadingHTTPServer(BIND, Handler)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        log("statusd 退出")


if __name__ == "__main__":
    main()
