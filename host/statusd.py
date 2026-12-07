#!/usr/bin/env python3
"""
statusd.py —— Agent 状态 → Cyber clock 显示屏 的中继（唯一直接碰设备的进程）

设计目标：任何会"产生事件"的东西（DSH 的 watcher、MCode 的插件、shell 脚本、cron、curl）
都只需要 POST 一条 JSON 到 127.0.0.1:7878，屏幕由这里统一负责"怎么显示"。

三个职责：
  1. 中继：把事件映射成设备上的状态点（颜色 + 节奏）。
  2. 自愈：每 2 秒读一次设备实际点阵，和"应该亮的"逐槽比对，不一致就补推。
     设备重启、WiFi 抖动、IP 变了、推送失败过一次 —— 都能自己恢复。
  3. 找设备：连不上就扫本机 LAN，认领 /status 里带 dots 的那台，缓存地址。

接口:
    POST /event  {"kind":"approval|question|working|done|idle|say",
                  "text":"...",        # 可选，屏上显示的文字
                  "color":"FFC800",    # 可选，六位十六进制
                  "dur":0,            # 可选，0=常驻（直到下一条），>0=秒
                  "slot":7,           # 可选，第几颗状态点（0-7），默认 0
                  "session":"...",    # 可选，带了才算"会话状态"，才受 TTL 约束
                  "at":1700000000000} # 可选，事件发生时间（毫秒），默认现在
    GET  /state                            # 当前状态（JSON）
    GET  /dots                             # 设备实际点阵（JSON）
    POST /say    {"text":"...","color":"..","dur":3}   # 直接推一条，不参与状态机
    GET  /health

显示约定（32×8 只能放 5 个字符，所以只用短词 + 颜色 + 闪烁）:
    approval  → 橙点硬闪   需要你拍板
    question  → 橙点硬闪   agent 在问你
    working   → 红色呼吸   正在干活
    done      → 绿色常亮   干完了，等你看
    error     → 红色硬闪
    idle      → 熄灭
"""

import argparse
import json
import os
import re
import subprocess
import sys
import threading
import time
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

# 优先用 mDNS 主机名（IP 变了也不怕），失败再退回固定 IP
CLOCK = os.environ.get("CLOCK_HOST", "cyberclock.local")
CLOCK_FALLBACK = [x for x in os.environ.get("CLOCK_FALLBACK", "192.168.1.98").split(",") if x]
CLOCK_PORT = int(os.environ.get("CLOCK_PORT", "80"))
BIND = ("127.0.0.1", int(os.environ.get("STATUSD_PORT", "7878")))
LOG_DIR = os.path.expanduser("~/.dsh/agent-clock")
STATE_FILE = os.environ.get("STATUSD_STATE_FILE", os.path.join(LOG_DIR, "state.json"))

# 状态点 TTL（秒）。只对"带 session 的事件"生效 —— MCode 的会话状态；
# DSH 的 watcher 事件不带 session，由它自己发 idle 来收尾，不受这里约束。
TTL = {
    "working": int(os.environ.get("STATUS_LIGHT_WORKING_TTL", "600")),
    "done": int(os.environ.get("STATUS_LIGHT_DONE_TTL", "300")),
}

# 颜色
C_APPROVAL = "FFC800"   # 黄
C_QUESTION = "00C8FF"   # 青
C_WORKING = "00C8FF"    # 青
C_DONE = "00FF88"       # 绿
C_ERROR = "FF3030"      # 红

# 状态 → 呼吸点：(颜色, 呼吸周期, 是否硬闪, 常驻秒)
DOT = {
    "working": ("FF2020", 12, False, 0),
    "approval": ("FF8000", 4, True, 0),
    "question": ("FF8000", 4, True, 0),
    "done": ("00FF60", 26, False, 0),
    "error": ("FF0000", 4, True, 0),
}

# 设备访问：永远直连，不经过任何本地代理
_opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

# 设备相关状态
_dev = {"host": None, "found_at": 0.0, "slow": set()}
_scan_lock = threading.Lock()
_last_scan = {"at": 0.0}

# 每个槽位"应该是什么"：slot -> {kind,text,dur,at,session,color}
_desired = {}
# 每颗点最后一次成功推送的内容，用来判断要不要补推
_pushed = {}
_lock = threading.Lock()
# 有新事件时唤醒对账线程，让灯尽快响应
_wake = threading.Event()

_live = {
    "kind": "idle",
    "detail": "",
    "since": time.time(),
    "last_push": None,
    "last_error": None,
    "pushes": 0,
}
_live_lock = threading.Lock()


def log(msg: str) -> None:
    line = f"{time.strftime('%H:%M:%S')} {msg}"
    print(line, flush=True)


def save_desired() -> None:
    """把"应该亮什么"落盘。

    statusd 自己重启（launchd 拉起、系统更新、崩溃）后，内存里的期望状态会丢，
    对账线程一跑就会把设备上现有的点当成"多余的"全 ack 掉 —— 灯就灭了。
    落盘后，重启能接着上一轮的状态继续亮。
    """
    try:
        with _lock:
            data = {str(k): v for k, v in _desired.items()}
        # tmp 文件名必须唯一：多线程同时落盘时共用一个名字会互相把对方的文件搬走
        tmp = f"{STATE_FILE}.tmp.{os.getpid()}.{threading.get_ident()}"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False)
        os.replace(tmp, STATE_FILE)
    except Exception as e:  # noqa: BLE001
        log(f"状态落盘失败：{e!r}")


def load_desired() -> None:
    """启动时把上次落盘的期望状态读回来（灯不会因为重启而灭）。"""
    try:
        with open(STATE_FILE, encoding="utf-8") as f:
            data = json.load(f)
    except FileNotFoundError:
        return
    except Exception as e:  # noqa: BLE001
        log(f"状态读取失败：{e!r}")
        return
    if not isinstance(data, dict):
        return
    with _lock:
        for k, v in data.items():
            try:
                slot = int(k)
            except (TypeError, ValueError):
                continue
            if not (0 <= slot <= 7) or not isinstance(v, dict) or "kind" not in v:
                continue
            v.setdefault("at", time.time())
            _desired[slot] = v
    log(f"恢复上轮状态：{sorted(_desired)}")


def device_hosts():
    """候选地址：快的优先。

    实测通过 mDNS 名访问设备要 5 秒多，直连 IP 只要 0.06 秒 —— 所以把"慢"
    （响应超过 1 秒）的主机排到最后：先试快的，都不通再回慢主机。
    """
    slow = _dev.get("slow") or set()
    order = []
    found = _dev.get("host")
    if found:
        order.append(found)
    for h in [CLOCK] + CLOCK_FALLBACK:
        if h and h not in order:
            order.append(h)
    return [h for h in order if h not in slow] + [h for h in order if h in slow]


def clock_get(path: str, timeout: float = 6.0) -> str | None:
    """向设备发一个 GET；逐个尝试候选地址，成功的那个会被记住。

    顺带记住"慢主机"：mDNS 名实测要 5 秒多，直连 IP 只要 0.06 秒，
    慢的排到最后，以后优先走快的。
    """
    for host in device_hosts():
        t0 = time.time()
        try:
            with _opener.open(f"http://{host}:{CLOCK_PORT}{path}", timeout=timeout) as r:
                body = r.read().decode("utf-8", "replace")
                _dev["host"] = host
                _dev["found_at"] = time.time()
                if time.time() - t0 > 1.0:
                    _dev.setdefault("slow", set()).add(host)
                else:
                    _dev.setdefault("slow", set()).discard(host)
                return body
        except Exception:
            continue
    return None


def lan_prefix() -> str | None:
    """本机 LAN 网段前三级。默认路由可能指向 TUN/VPN，所以按接口逐个找。"""
    candidates = []
    try:
        out = subprocess.run(["route", "-n", "get", "default"], capture_output=True,
                             text=True, timeout=5).stdout
        m = re.search(r"interface: (\S+)", out)
        if m:
            candidates.append(m.group(1))
    except Exception:
        pass
    candidates += [f"en{i}" for i in range(0, 10)]
    for name in candidates:
        if name.startswith(("utun", "bridge", "awdl", "llw", "gif", "stf")):
            continue
        try:
            ip = subprocess.run(["ipconfig", "getifaddr", name], capture_output=True,
                                text=True, timeout=5).stdout.strip()
        except Exception:
            continue
        if not ip:
            continue
        parts = ip.split(".")
        if len(parts) == 4 and (parts[0] == "192" and parts[1] == "168" or parts[0] == "10"):
            return ".".join(parts[:3])
    return None


def discover_device() -> str | None:
    """扫本机 LAN，找那台 /status 里带 dots 的设备。"""
    prefix = lan_prefix()
    if not prefix:
        return None
    log(f"扫描 {prefix}.0/24 找设备")

    def probe(ip):
        try:
            with _opener.open(f"http://{ip}:{CLOCK_PORT}/status", timeout=1.5) as r:
                body = r.read(512).decode("utf-8", "replace")
            if '"dots"' in body:
                return ip
        except Exception:
            pass
        return None

    found = []
    with ThreadPoolExecutor(max_workers=64) as pool:
        for res in pool.map(probe, [f"{prefix}.{i}" for i in range(1, 255)]):
            if res:
                found.append(res)
                break
    if found:
        _dev["host"] = found[0]
        _dev["found_at"] = time.time()
        log(f"找到设备 {found[0]}（原配置 {CLOCK}）")
        return found[0]
    log("扫描没找到设备")
    return None


def maybe_scan_device():
    """连不上时按需扫描；最多 60 秒一次，且同一时间只跑一个。"""
    if not _scan_lock.acquire(blocking=False):
        return
    try:
        now = time.time()
        if now - _last_scan["at"] < 60:
            return
        _last_scan["at"] = now
        discover_device()
    finally:
        _scan_lock.release()


def clock_push(text: str, color: str, dur: int, retries: int = 3) -> bool:
    q = urllib.parse.urlencode({"text": text, "color": color, "dur": dur})
    for i in range(retries):
        if clock_get(f"/say?{q}") is not None:
            with _live_lock:
                _live["last_push"] = {"text": text, "color": color, "dur": dur, "at": time.time()}
                _live["pushes"] += 1
            log(f"push  {text!r} {color} dur={dur}")
            return True
        time.sleep(0.8 * (i + 1))
    log(f"push  FAILED {text!r}")
    return False


def clock_dot(color: str, speed: int, dur: int = 0, slot: int = 0,
               blink: bool = False, retries: int = 3) -> bool:
    q = urllib.parse.urlencode({"color": color.lstrip("#"), "speed": speed, "dur": dur,
                                "idx": slot, "blink": 1 if blink else 0})
    for i in range(retries):
        if clock_get(f"/dot?{q}") is not None:
            with _live_lock:
                _live["last_push"] = {"dot": color, "speed": speed, "slot": slot, "at": time.time()}
                _live["pushes"] += 1
            log(f"dot   {color} period={speed} slot={slot} dur={dur}")
            return True
        time.sleep(0.5 * (i + 1))
        maybe_scan_device()
    log(f"dot   FAILED {color} slot={slot}")
    return False


def clock_ack(slot: int | None = None, retries: int = 3) -> bool:
    path = "/ack" if slot is None else f"/ack?idx={slot}"
    for i in range(retries):
        if clock_get(path) is not None:
            log(f"ack   slot={slot if slot is not None else '全部'} → 状态点熄灭")
            return True
        time.sleep(0.5 * (i + 1))
    log(f"ack   FAILED slot={slot}")
    return False


def clock_clear(retries: int = 3) -> bool:
    for i in range(retries):
        if clock_get("/clear") is not None:
            log("clear → 回到价格/时钟")
            return True
        time.sleep(0.8 * (i + 1))
    return False


def short(detail: str, limit: int = 40) -> str:
    """把详情压成适合滚动的一行：去掉换行与多余空白，限长。"""
    s = re.sub(r"\s+", " ", detail or "").strip()
    return s[:limit]


def apply_event(kind: str, detail: str = "", color: str | None = None,
                dur: int | None = None, slot: int = 0, session: str | None = None,
                at: float | None = None) -> dict:
    """登记一个事件。

    除 \"say\"（一次性文字）外，这里**不直接访问设备**：只把"这颗点应该是什么"记下来，
    真正点灯交给对账线程。这样设备变慢或掉线时，HTTP 请求不会被设备 I/O 卡住。
    """
    kind = (kind or "").strip().lower()

    if kind == "say":                       # 手动推文字（保留，一次性）
        c = (color or C_WORKING).lstrip("#")
        d = 4 if dur is None else dur
        ok = clock_push(detail or " ", c, d)
        return {"ok": ok, "kind": kind}

    with _live_lock:
        prev = _live["kind"]
        _live["kind"] = kind
        _live["detail"] = detail
        if prev != kind:
            _live["since"] = time.time()

    with _lock:
        if kind in ("idle", "ack"):
            # 注意：slot=0 是合法槽位，不能用真值判断，否则会清掉全部点
            _desired.pop(slot, None)
        else:
            _desired[slot] = {
                "kind": kind,
                "text": detail,
                "dur": dur,
                "color": color,
                "session": session,
                "at": at if at is not None else time.time(),
            }
    save_desired()
    _wake.set()
    return {"ok": True, "kind": kind, "slot": slot, "queued": True}


def desired_state(now: float | None = None) -> dict:
    """当前应该亮的槽位（带 session 的事件才受 TTL 约束）。"""
    now = now if now is not None else time.time()
    out = {}
    with _lock:
        for slot, d in list(_desired.items()):
            ttl = TTL.get(d.get("kind"))
            if ttl is not None and d.get("session") and now - d.get("at", now) > ttl:
                continue
            out[slot] = dict(d)
    return out


def device_mask():
    """设备当前实际点阵；读不到返回 None。"""
    raw = clock_get("/status")
    if raw is None:
        return None
    try:
        data = json.loads(raw)
        bits = data.get("dots")
        if not isinstance(bits, str):
            return None
        return [c == "1" for c in bits]
    except Exception:
        return None


def reconcile_once():
    """把设备实际状态拉回期望状态：设备重启、掉线恢复、漏推都能自愈。"""
    mask = device_mask()
    if mask is None:
        maybe_scan_device()
        return
    now = time.time()
    want = desired_state(now)
    with _lock:
        pushed = dict(_pushed)

    for slot in range(8):
        lit = mask[slot] if slot < len(mask) else False
        d = want.get(slot)
        prev = pushed.get(slot)
        if d is None:
            if lit:
                clock_ack(slot)          # 不该亮却亮着 → 熄掉
            with _lock:
                _pushed.pop(slot, None)
            continue
        spec = DOT.get(d["kind"], DOT["working"])
        c, speed, blink, dd = spec
        if d.get("color"):
            c = d["color"].lstrip("#")
        if d.get("dur") is not None:
            dd = d["dur"]
        need = (
            not lit                       # 设备上这颗粒是灭的（重启 / 掉线恢复 / 漏推）
            or prev is None               # 从没推过
            or prev.get("kind") != d["kind"]   # 状态变了（红 → 橙 → 绿）
            or (d["kind"] != "done" and now - prev.get("at", 0) > 30)  # 补一遍，续上呼吸/硬闪
        )
        if need and clock_dot(c, speed, dd, slot, blink):
            with _lock:
                _pushed[slot] = {"kind": d["kind"], "at": time.time()}


def reconcile_loop():
    while True:
        _wake.clear()
        try:
            reconcile_once()
        except Exception as e:              # noqa: BLE001 - 自愈线程不能死
            log(f"对账异常：{e!r}")
        _wake.wait(timeout=2)


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):   # 静音默认访问日志
        pass

    def _send(self, code: int, obj) -> None:
        body = json.dumps(obj, ensure_ascii=False).encode()
        try:
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            # 允许其它本地页面直接 POST 过来
            self.send_header("Access-Control-Allow-Origin", "*")
            self.send_header("Access-Control-Allow-Headers", "Content-Type")
            self.send_header("Access-Control-Allow-Methods", "POST, GET, OPTIONS")
            self.end_headers()
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass    # 客户端提前断开（比如对方超时了），不用刷栈

    def do_OPTIONS(self):  # noqa: N802 CORS 预检
        self.send_response(204)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_GET(self):  # noqa: N802
        if self.path.startswith("/health"):
            return self._send(200, {"ok": True})
        if self.path.startswith("/state"):
            with _live_lock:
                state = dict(_live)
            with _lock:
                state["desired"] = {str(k): {"kind": v["kind"], "at": v["at"]}
                                    for k, v in _desired.items()}
            return self._send(200, state)
        if self.path.startswith("/dots"):
            mask = device_mask()
            if mask is None:
                return self._send(200, {"ok": False, "dots": None})
            return self._send(200, {"ok": True, "dots": "".join("1" if b else "0" for b in mask)})
        return self._send(404, {"ok": False, "error": "not found"})

    def do_POST(self):  # noqa: N802
        n = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(n) if n else b"{}"
        try:
            data = json.loads(raw or b"{}")
        except Exception:
            return self._send(400, {"ok": False, "error": "bad json"})

        if self.path.startswith("/event"):
            kind = data.get("kind", "say")
            detail = data.get("text", "")
            color = data.get("color")
            dur = data.get("dur")
            slot = int(data.get("slot", 0) or 0)
            session = data.get("session")
            at = data.get("at")
            if isinstance(at, (int, float)):
                at = at / 1000.0 if at > 1e12 else float(at)
            else:
                at = time.time()
            # 已经过期的状态就别再点亮了，直接当熄灭处理
            ttl = TTL.get((kind or "").strip().lower())
            if ttl is not None and session and at and (time.time() - at) > ttl:
                kind = "idle"
            r = apply_event(kind, detail, color, dur, slot, session, at)
            return self._send(200, r)
        if self.path.startswith("/say"):
            r = apply_event("say", data.get("text", ""), data.get("color"), data.get("dur"))
            return self._send(200, r)
        return self._send(404, {"ok": False, "error": "not found"})


def main() -> None:
    global CLOCK
    ap = argparse.ArgumentParser()
    ap.add_argument("--daemon", action="store_true", help="后台跑，日志写 ~/.dsh/agent-clock/statusd.log")
    ap.add_argument("--clock", default=CLOCK)
    args = ap.parse_args()
    CLOCK = args.clock

    os.makedirs(LOG_DIR, exist_ok=True)
    if args.daemon:
        logf = open(os.path.join(LOG_DIR, "statusd.log"), "a", buffering=1)
        sys.stdout = logf          # type: ignore[assignment]
        sys.stderr = logf          # type: ignore[assignment]

    log(f"statusd 启动  bind={BIND[0]}:{BIND[1]}  clock={CLOCK}:{CLOCK_PORT}  fallback={CLOCK_FALLBACK}")
    load_desired()

    # 绑定并开始服务（构造函数就完成 listen，serve_forever 立刻开始收请求），
    # 探路放到后台线程：探路可能要几秒，这几秒里 watcher / 插件发来的
    # 事件照样能进来，不会被拒。
    srv = ThreadingHTTPServer(BIND, Handler)

    def _boot():
        st = clock_get("/status")
        log(f"clock /status → {str(st)[:120]}")
        threading.Thread(target=reconcile_loop, daemon=True).start()

    threading.Thread(target=_boot, daemon=True).start()

    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        log("statusd 退出")


if __name__ == "__main__":
    main()
