#!/usr/bin/env python3
"""
watch_sessions.py —— 跟踪【所有】DSH 会话，把状态映射到状态点槽位

之前只跟最新会话，导致"另一个会话在等你选择"时屏幕毫无反应。现在：

- 枚举 ~/.dsh/sessions/**/session.v4.jsonl.zstd（只看 30 分钟内有改动的）
- 每个会话独立状态机：working(红) / question(橙闪) / done(绿,常驻)
- 按最近活跃排序分配槽位 0..7（第 1 个任务用最上面那颗点）
- 用户在某个会话里回话（user/message）→ 该会话视为"已查看"，熄灯

用法:
    python3 watch_sessions.py            # 前台
    python3 watch_sessions.py --daemon   # 后台，日志 ~/.dsh/agent-clock/watch.log
"""

import argparse
import json
import os
import subprocess
import sys
import time
import urllib.parse
import urllib.request
import threading

ZSTD = "/opt/homebrew/bin/zstd"
SESSIONS = os.path.expanduser("~/.dsh/sessions")
LOG_DIR = os.path.expanduser("~/.dsh/agent-clock")
STATUS = os.environ.get("STATUSD_URL", "http://127.0.0.1:7878")
MAX_SLOTS = 8
# 留给外部来源的槽位（MCode 桌面状态灯桥接）：不分配、不对账、不熄灭
# 可用环境变量 RESERVED_SLOTS 覆盖，逗号分隔，默认把第 5–8 颗留给 MCode
RESERVED_SLOTS = {
    int(x) for x in os.environ.get("RESERVED_SLOTS", "4,5,6,7").split(",")
    if x.strip().lstrip("-").isdigit()
}
DSH_SLOTS = MAX_SLOTS - len(RESERVED_SLOTS)
# HIDE_WORKING=1 → 只在"等你(橙)"和"完成待看(绿)"时点亮，纯在跑不亮（更安静）
HIDE_WORKING = os.environ.get("HIDE_WORKING", "0") == "1"
RECENT_S = 1800          # 只看 30 分钟内动过的会话
TAIL_LINES = 200
WORKSPACE_JSON = os.path.expanduser("~/.dsh/storages/workspace.json")

# 状态 → (颜色, 呼吸周期, 是否硬闪)
LOOK = {
    "working":  ("FF2020", 12, False),
    "question": ("FF8000", 4,  True),
    "approval": ("FF8000", 4,  True),
    "done":     ("00FF60", 26, False),
}

_sessions = {}       # path -> 每会话状态
_prev_viewing = None
_slot_owner = {}     # slot -> path（谁占着这一行）   # path -> {"mtime","last_seq","state","slot"}
_lock_kind = ""


def log(msg: str) -> None:
    print(f"{time.strftime('%H:%M:%S')} {msg}", flush=True)


def clock_hosts():
    """设备地址列表：先用 CLOCK_HOST（一般是 mDNS 名），再按 CLOCK_FALLBACK 依次兜底。"""
    hosts = [os.environ.get("CLOCK_HOST", "192.168.1.98")]
    for extra in os.environ.get("CLOCK_FALLBACK", "").split(","):
        extra = extra.strip()
        if extra and extra not in hosts:
            hosts.append(extra)
    return hosts


_CLOCK_HOST_CACHE = {"host": None}


def clock_get(path: str, timeout: float = 5.0):
    """依次尝试各个地址；成功的那个会被记住，后续调用直接走它。"""
    hosts = clock_hosts()
    cached = _CLOCK_HOST_CACHE.get("host")
    if cached and cached in hosts:
        hosts = [cached] + [h for h in hosts if h != cached]
    for host in hosts:
        try:
            with urllib.request.urlopen(f"http://{host}{path}", timeout=timeout) as r:
                _CLOCK_HOST_CACHE["host"] = host
                return r.read().decode("utf-8", "replace")
        except Exception:
            continue
    return None


def push_event(kind: str, slot: int, text: str = "") -> bool:
    body = json.dumps({"kind": kind, "text": text, "slot": slot}).encode()
    req = urllib.request.Request(f"{STATUS}/event", data=body,
                                 headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=5) as r:
            r.read()
        log(f"event {kind:8s} slot={slot} {text[:28]!r}")
        return True
    except Exception as e:  # noqa: BLE001
        log(f"event 失败 {kind} slot={slot}: {e}")
        return False


def clear_slot(slot: int, retries: int = 3) -> bool:
    for i in range(retries):
        if clock_get(f"/ack?idx={slot}") is not None:
            log(f"ack        slot={slot}")
            return True
        time.sleep(0.5 * (i + 1))
    log(f"ack 失败   slot={slot}（下轮重试）")
    return False


_order = {"mtime": 0.0, "rank": {}}


def sidebar_rank() -> dict:
    """返回 {sessionId: 边栏位置}，越小越靠上。钉住的在最前。"""
    try:
        m = os.path.getmtime(WORKSPACE_JSON)
    except OSError:
        return _order["rank"]
    if m == _order["mtime"]:
        return _order["rank"]

    try:
        d = json.load(open(WORKSPACE_JSON))
    except Exception:
        return _order["rank"]

    rank = {}
    g = d.get("global", {})
    for sid in g.get("pinnedSessionIds", []):
        rank.setdefault(sid, len(rank))
    tables = d.get("tables", {}).get("workspaces", {})
    for wid in g.get("workspaceIds", []):
        ws = tables.get(wid) or {}
        for sid in ws.get("sessionIds", []):
            rank.setdefault(sid, len(rank))
    _order["mtime"] = m
    _order["rank"] = rank
    return rank


_title_cache = {"title": None, "at": 0.0}


TITLE_SCRIPT = """
repeat
	try
		tell application "System Events" to tell process "DeepSeek Harness" to set t to name of window 1
		log t
	end try
	delay 0.5
end repeat
"""


def title_poller() -> None:
    """常驻 AppleScript，每 0.5 秒把前台窗口标题打到 stderr；Python 逐行读。

    每次单启 osascript 要 ~8 秒（System Events 冷启动），常驻后每行只要 ~0.2 秒，
    这样"你切到哪个会话"能在 1 秒内被感知。
    """
    script_path = os.path.join(LOG_DIR, "title_poll.applescript")
    try:
        os.makedirs(LOG_DIR, exist_ok=True)
        with open(script_path, "w") as f:
            f.write(TITLE_SCRIPT)
    except Exception:
        pass

    while True:
        try:
            proc = subprocess.Popen(["osascript", script_path],
                                    stdout=subprocess.DEVNULL,
                                    stderr=subprocess.PIPE, bufsize=1,
                                    text=True)
            assert proc.stderr is not None
            for line in proc.stderr:
                t = line.strip()
                if not t:
                    continue
                # 窗口标题是 "<会话名> — DeepSeek Harness"，要切掉后缀才能和会话名比对
                for sep in ("\u2014", " - ", " — "):
                    if sep in t:
                        t = t.split(sep)[0].strip()
                        break
                _title_cache["title"] = t
                _title_cache["at"] = time.time()
            proc.wait()
        except Exception as e:  # noqa: BLE001
            log(f"标题轮询异常: {e}")
        time.sleep(2)


def current_viewing() -> str | None:
    t = _title_cache["title"]
    if t and time.time() - _title_cache["at"] < 5:
        return t
    return None


def title_of(path: str) -> str:
    """从会话日志里取最后一个 session/title（启动时补一次，之后靠事件更新）。"""
    try:
        out = subprocess.run([ZSTD, "-dc", path], capture_output=True, timeout=20)
    except Exception:
        return ""
    title = ""
    for ln in out.stdout.decode("utf-8", "replace").splitlines():
        if '"session/title"' not in ln:
            continue
        try:
            ev = json.loads(ln)
        except Exception:
            continue
        t = (ev.get("data") or {}).get("title")
        if isinstance(t, str) and t.strip():
            title = t.strip()
    return title


def frontmost_session_title():
    """读 DSH 窗口标题（形如 "CyberClock — DeepSeek Harness"），拿到当前打开的会话名。"""
    try:
        out = subprocess.run(
            ["osascript", "-e",
             'tell application "System Events" to tell process "DeepSeek Harness" to get name of window 1'],
            capture_output=True, timeout=3)
    except Exception:
        return None
    if out.returncode != 0:
        return None
    raw = out.stdout.decode("utf-8", "replace").strip()
    for sep in (" \u2014 ", " - ", " — "):
        if sep in raw:
            return raw.split(sep)[0].strip()
    return raw or None


def device_dots():
    """读设备 /status 里的点阵位图（如 "11000000"），拿不到返回 None。"""
    raw = clock_get("/status")
    if not raw:
        return None
    try:
        m = json.loads(raw).get("dots", "")
    except Exception:
        return None
    if not isinstance(m, str) or len(m) < MAX_SLOTS:
        return None
    return [c == "1" for c in m[:MAX_SLOTS]]


def session_id_of(path: str) -> str:
    return os.path.basename(os.path.dirname(path))


def list_files() -> list[str]:
    now = time.time()
    out = []
    for root, _dirs, files in os.walk(SESSIONS):
        if "session.v4.jsonl.zstd" not in files:
            continue
        p = os.path.join(root, "session.v4.jsonl.zstd")
        try:
            if now - os.path.getmtime(p) <= RECENT_S:
                out.append(p)
        except OSError:
            continue
    return out


def read_tail(path: str) -> list[dict]:
    try:
        out = subprocess.run([ZSTD, "-dc", path], capture_output=True, timeout=20)
    except Exception:
        return []
    evs = []
    for ln in out.stdout.decode("utf-8", "replace").splitlines()[-TAIL_LINES:]:
        try:
            evs.append(json.loads(ln))
        except Exception:
            continue
    return evs


# 这些事件说明 agent 还在动
ACTIVE_EVENTS = {
    "turn/start", "step/start", "step/end", "tool/call", "tool/result",
    "assistant/message", "assistant/attempt", "job/registered", "job/settled",
    "agent/inbox/spliced", "llm/retry",
}
STALE_ACT = 150.0      # 没有 turn/end 收尾时，动作超过这么久就不再算"在干"
TURN_GRACE = 0.0   # 不再需要观察期（turn/end 每轮只发一次）      # turn/end 之后这么久没新动作 = 这一轮真结束了（模型思考有时间差）
# 硬信号：还有未收尾的后台任务 / 未返回的工具调用，就一定是在跑
OPEN_JOB_TTL = 600.0   # 单个任务挂超过 30 分钟视为丢失，强制丢弃
DONE_WINDOW = 300.0    # 绿点保持 5 分钟


def _ev_time(ev: dict) -> float:
    t = ev.get("time")
    if isinstance(t, (int, float)) and t > 0:
        return t / 1000.0 if t > 1e12 else float(t)
    return time.time()


def apply_event(st: dict, ev: dict) -> None:
    etype = ev.get("type") or ""
    data = ev.get("data") or {}
    now = _ev_time(ev)          # 用事件自己的时间，重放历史时才不会把旧事件当成"刚刚"

    if etype in ACTIVE_EVENTS:
        st["last_act"] = now

    # 标题（用于和窗口标题比对，判断"你正在看哪个会话"）
    t = data.get("title")
    if isinstance(t, str) and t.strip():
        st["title"] = t.strip()

    # 按 ID 记账：未收尾的任务 / 未返回的工具调用（避免计数器漂移）
    if etype == "job/registered":
        jid = data.get("jobId") or data.get("label") or "?"
        st.setdefault("jobs_open", {})[str(jid)] = now
    elif etype == "job/settled":
        jid = data.get("jobId") or data.get("label") or "?"
        st.setdefault("jobs_open", {}).pop(str(jid), None)
    elif etype == "tool/call":
        cid = data.get("callId")
        if cid:
            st.setdefault("calls_open", {})[str(cid)] = now
    elif etype == "tool/result":
        cid = None
        msg = data.get("message") or {}
        src = msg.get("source") if isinstance(msg, dict) else None
        if isinstance(src, dict):
            cid = src.get("callId") or src.get("subCallId")
        calls = st.setdefault("calls_open", {})
        if cid and str(cid) in calls:
            calls.pop(str(cid), None)
        elif calls:                       # 拿不到 ID 就弹掉最早的一个
            calls.pop(next(iter(calls)), None)
    if etype == "tool/call" and str(data.get("name") or "") == "ask_user_question":
        st["question"] = True
        st["q_call"] = data.get("callId")
        st["last_act"] = now
    if etype == "turn/start":
        st["turn_open"] = True
        st["seen"] = False
    if etype == "turn/end":
        st["turn_open"] = False

    if etype in ("turn/start", "tool/call", "assistant/message"):
        st["seen"] = False        # 有新动作 → 重新需要提醒
    if etype == "turn/end":
        st["last_end"] = now
    # 提问一旦被回答，DSH 会继续跑：之后的 tool/result、user/message、assistant/message
    # 或 agent/inbox/spliced（界面里点选答案后，答案是通过收件箱塞回去的）
    # 都意味着"卡住的提问已经解除"（PTC 通道的 callId 与 subCallId 不一致，
    # 所以不按 ID 匹配，改为"后续事件即解除"，更稳）
    if st.get("question") and etype in ("tool/result", "user/message", "assistant/message",
                                        "agent/inbox/spliced"):
        st["question"] = False
        st["q_call"] = None
    if etype == "user/message":
        st["question"] = False      # 用户回话了 → 该会话视为已查看
        st["q_call"] = None
        st["last_end"] = 0.0
    st["last_time"] = now


def compute_state(st: dict) -> str:
    """与 DSH 边栏对齐：
       1. 挂着提问                      → 橙点（选了/答了就消失）
       2. turn 进行中（start 未 end）    → 红点（= 边栏"进行中"）
       3. 这一轮结束了但你没看过        → 绿点
       4. 其它                          → 熄灭
    """
    now = time.time()
    if st.get("question"):
        return "question"

    act = st.get("last_act", 0.0)
    end = st.get("last_end", 0.0)

    if HIDE_WORKING:
        # 安静模式：只关心"等你"和"完成待看"
        if end and end >= act:
            return "done" if now - end < DONE_WINDOW else ""
        return ""

    if st.get("turn_open"):
        # 安全阀：一轮挂了超过 10 分钟没有动静，视为异常结束
        if now - act > 600:
            st["turn_open"] = False
        else:
            return "working"

    if end and end >= act:
        return "done" if now - end < DONE_WINDOW else ""

    if act > end and now - act < STALE_ACT:
        return "working"

    if st.get("jobs_open") or st.get("calls_open"):
        if now - act < STALE_ACT:
            return "working"

    return ""


def title_of(path: str) -> str:
    """从会话日志里取最后一个 session/title（启动时补一次，之后靠事件更新）。"""
    try:
        out = subprocess.run([ZSTD, "-dc", path], capture_output=True, timeout=20)
    except Exception:
        return ""
    title = ""
    for ln in out.stdout.decode("utf-8", "replace").splitlines():
        if '"session/title"' not in ln:
            continue
        try:
            ev = json.loads(ln)
        except Exception:
            continue
        t = (ev.get("data") or {}).get("title")
        if isinstance(t, str) and t.strip():
            title = t.strip()
    return title


def frontmost_session_title():
    """读 DSH 窗口标题（形如 "CyberClock — DeepSeek Harness"），拿到当前打开的会话名。"""
    try:
        out = subprocess.run(
            ["osascript", "-e",
             'tell application "System Events" to tell process "DeepSeek Harness" to get name of window 1'],
            capture_output=True, timeout=3)
    except Exception:
        return None
    if out.returncode != 0:
        return None
    raw = out.stdout.decode("utf-8", "replace").strip()
    for sep in (" \u2014 ", " - ", " — "):
        if sep in raw:
            return raw.split(sep)[0].strip()
    return raw or None


def device_dots():
    """读设备 /status 里的点阵位图（如 "11000000"），拿不到返回 None。"""
    raw = clock_get("/status")
    if not raw:
        return None
    try:
        m = json.loads(raw).get("dots", "")
    except Exception:
        return None
    if not isinstance(m, str) or len(m) < MAX_SLOTS:
        return None
    return [c == "1" for c in m[:MAX_SLOTS]]


def session_id_of(path: str) -> str:
    return os.path.basename(os.path.dirname(path))


def list_files() -> list[str]:
    now = time.time()
    out = []
    for root, _dirs, files in os.walk(SESSIONS):
        if "session.v4.jsonl.zstd" not in files:
            continue
        p = os.path.join(root, "session.v4.jsonl.zstd")
        try:
            if now - os.path.getmtime(p) <= RECENT_S:
                out.append(p)
        except OSError:
            continue
    return out


def read_tail(path: str) -> list[dict]:
    try:
        out = subprocess.run([ZSTD, "-dc", path], capture_output=True, timeout=20)
    except Exception:
        return []
    evs = []
    for ln in out.stdout.decode("utf-8", "replace").splitlines()[-TAIL_LINES:]:
        try:
            evs.append(json.loads(ln))
        except Exception:
            continue
    return evs


# 这些事件说明 agent 还在动
ACTIVE_EVENTS = {
    "turn/start", "step/start", "step/end", "tool/call", "tool/result",
    "assistant/message", "assistant/attempt", "job/registered", "job/settled",
    "agent/inbox/spliced", "llm/retry",
}
STALE_ACT = 150.0      # 没有 turn/end 收尾时，动作超过这么久就不再算"在干"
TURN_GRACE = 0.0   # 不再需要观察期（turn/end 每轮只发一次）      # turn/end 之后这么久没新动作 = 这一轮真结束了（模型思考有时间差）
# 硬信号：还有未收尾的后台任务 / 未返回的工具调用，就一定是在跑
OPEN_JOB_TTL = 600.0   # 单个任务挂超过 30 分钟视为丢失，强制丢弃
DONE_WINDOW = 300.0    # 绿点保持 5 分钟


def _ev_time(ev: dict) -> float:
    t = ev.get("time")
    if isinstance(t, (int, float)) and t > 0:
        return t / 1000.0 if t > 1e12 else float(t)
    return time.time()


def apply_event(st: dict, ev: dict) -> None:
    etype = ev.get("type") or ""
    data = ev.get("data") or {}
    now = _ev_time(ev)          # 用事件自己的时间，重放历史时才不会把旧事件当成"刚刚"

    if etype in ACTIVE_EVENTS:
        st["last_act"] = now

    # 标题（用于和窗口标题比对，判断"你正在看哪个会话"）
    t = data.get("title")
    if isinstance(t, str) and t.strip():
        st["title"] = t.strip()

    # 按 ID 记账：未收尾的任务 / 未返回的工具调用（避免计数器漂移）
    if etype == "job/registered":
        jid = data.get("jobId") or data.get("label") or "?"
        st.setdefault("jobs_open", {})[str(jid)] = now
    elif etype == "job/settled":
        jid = data.get("jobId") or data.get("label") or "?"
        st.setdefault("jobs_open", {}).pop(str(jid), None)
    elif etype == "tool/call":
        cid = data.get("callId")
        if cid:
            st.setdefault("calls_open", {})[str(cid)] = now
    elif etype == "tool/result":
        cid = None
        msg = data.get("message") or {}
        src = msg.get("source") if isinstance(msg, dict) else None
        if isinstance(src, dict):
            cid = src.get("callId") or src.get("subCallId")
        calls = st.setdefault("calls_open", {})
        if cid and str(cid) in calls:
            calls.pop(str(cid), None)
        elif calls:                       # 拿不到 ID 就弹掉最早的一个
            calls.pop(next(iter(calls)), None)
    if etype == "tool/call" and str(data.get("name") or "") == "ask_user_question":
        st["question"] = True
        st["q_call"] = data.get("callId")
        st["last_act"] = now
    if etype == "turn/start":
        st["turn_open"] = True
        st["seen"] = False
    if etype == "turn/end":
        st["turn_open"] = False

    if etype in ("turn/start", "tool/call", "assistant/message"):
        st["seen"] = False        # 有新动作 → 重新需要提醒
    if etype == "turn/end":
        st["last_end"] = now
    # 提问一旦被回答，DSH 会继续跑：之后的 tool/result、user/message、assistant/message
    # 或 agent/inbox/spliced（界面里点选答案后，答案是通过收件箱塞回去的）
    # 都意味着"卡住的提问已经解除"（PTC 通道的 callId 与 subCallId 不一致，
    # 所以不按 ID 匹配，改为"后续事件即解除"，更稳）
    if st.get("question") and etype in ("tool/result", "user/message", "assistant/message",
                                        "agent/inbox/spliced"):
        st["question"] = False
        st["q_call"] = None
    if etype == "user/message":
        st["question"] = False      # 用户回话了 → 该会话视为已查看
        st["q_call"] = None
        st["last_end"] = 0.0
    st["last_time"] = now


def compute_state(st: dict) -> str:
    """判定顺序（与 DSH 边栏的未读语义对齐）：
       1. 挂着提问                      → 橙点
       2. turn/end 之后没有新动作        → 绿点（立即可见，不再等观察期）
       3. 结束之后又有动作 / 有未收尾任务 → 红点
       4. 其它                          → 熄灭
    """
    now = time.time()
    if st.get("question"):
        return "question"

    act = st.get("last_act", 0.0)
    end = st.get("last_end", 0.0)

    # 这一轮真的结束了（且之后没有新动作）→ 立刻绿，和边栏一样及时
    if end and end >= act:
        return "done" if now - end < DONE_WINDOW else ""

    # 结束之后还有动作，或仍有未收尾的任务/调用（且最近还在动）→ 红
    if act > end:
        if now - act < STALE_ACT:
            return "working"
        return "done" if now - act < DONE_WINDOW else ""

    if st.get("jobs_open") or st.get("calls_open"):
        if now - act < STALE_ACT:
            return "working"

    return ""


def title_of(path: str) -> str:
    """从会话日志里取最后一个 session/title（启动时补一次，之后靠事件更新）。"""
    try:
        out = subprocess.run([ZSTD, "-dc", path], capture_output=True, timeout=20)
    except Exception:
        return ""
    title = ""
    for ln in out.stdout.decode("utf-8", "replace").splitlines():
        if '"session/title"' not in ln:
            continue
        try:
            ev = json.loads(ln)
        except Exception:
            continue
        t = (ev.get("data") or {}).get("title")
        if isinstance(t, str) and t.strip():
            title = t.strip()
    return title


def frontmost_session_title():
    """读 DSH 窗口标题（形如 "CyberClock — DeepSeek Harness"），拿到当前打开的会话名。"""
    try:
        out = subprocess.run(
            ["osascript", "-e",
             'tell application "System Events" to tell process "DeepSeek Harness" to get name of window 1'],
            capture_output=True, timeout=3)
    except Exception:
        return None
    if out.returncode != 0:
        return None
    raw = out.stdout.decode("utf-8", "replace").strip()
    for sep in (" \u2014 ", " - ", " — "):
        if sep in raw:
            return raw.split(sep)[0].strip()
    return raw or None


def device_dots():
    """读设备 /status 里的点阵位图（如 "11000000"），拿不到返回 None。"""
    raw = clock_get("/status")
    if not raw:
        return None
    try:
        m = json.loads(raw).get("dots", "")
    except Exception:
        return None
    if not isinstance(m, str) or len(m) < MAX_SLOTS:
        return None
    return [c == "1" for c in m[:MAX_SLOTS]]


def session_id_of(path: str) -> str:
    return os.path.basename(os.path.dirname(path))


def list_files() -> list[str]:
    now = time.time()
    out = []
    for root, _dirs, files in os.walk(SESSIONS):
        if "session.v4.jsonl.zstd" not in files:
            continue
        p = os.path.join(root, "session.v4.jsonl.zstd")
        try:
            if now - os.path.getmtime(p) <= RECENT_S:
                out.append(p)
        except OSError:
            continue
    return out


def read_tail(path: str) -> list[dict]:
    try:
        out = subprocess.run([ZSTD, "-dc", path], capture_output=True, timeout=20)
    except Exception:
        return []
    evs = []
    for ln in out.stdout.decode("utf-8", "replace").splitlines()[-TAIL_LINES:]:
        try:
            evs.append(json.loads(ln))
        except Exception:
            continue
    return evs


# 这些事件说明 agent 还在动
ACTIVE_EVENTS = {
    "turn/start", "step/start", "step/end", "tool/call", "tool/result",
    "assistant/message", "assistant/attempt", "job/registered", "job/settled",
    "agent/inbox/spliced", "llm/retry",
}
STALE_ACT = 150.0      # 没有 turn/end 收尾时，动作超过这么久就不再算"在干"
TURN_GRACE = 0.0   # 不再需要观察期（turn/end 每轮只发一次）      # turn/end 之后这么久没新动作 = 这一轮真结束了（模型思考有时间差）
# 硬信号：还有未收尾的后台任务 / 未返回的工具调用，就一定是在跑
OPEN_JOB_TTL = 600.0   # 单个任务挂超过 30 分钟视为丢失，强制丢弃
DONE_WINDOW = 300.0    # 绿点保持 5 分钟


def _ev_time(ev: dict) -> float:
    t = ev.get("time")
    if isinstance(t, (int, float)) and t > 0:
        return t / 1000.0 if t > 1e12 else float(t)
    return time.time()


def apply_event(st: dict, ev: dict) -> None:
    etype = ev.get("type") or ""
    data = ev.get("data") or {}
    now = _ev_time(ev)          # 用事件自己的时间，重放历史时才不会把旧事件当成"刚刚"

    if etype in ACTIVE_EVENTS:
        st["last_act"] = now

    # 标题（用于和窗口标题比对，判断"你正在看哪个会话"）
    t = data.get("title")
    if isinstance(t, str) and t.strip():
        st["title"] = t.strip()

    # 按 ID 记账：未收尾的任务 / 未返回的工具调用（避免计数器漂移）
    if etype == "job/registered":
        jid = data.get("jobId") or data.get("label") or "?"
        st.setdefault("jobs_open", {})[str(jid)] = now
    elif etype == "job/settled":
        jid = data.get("jobId") or data.get("label") or "?"
        st.setdefault("jobs_open", {}).pop(str(jid), None)
    elif etype == "tool/call":
        cid = data.get("callId")
        if cid:
            st.setdefault("calls_open", {})[str(cid)] = now
    elif etype == "tool/result":
        cid = None
        msg = data.get("message") or {}
        src = msg.get("source") if isinstance(msg, dict) else None
        if isinstance(src, dict):
            cid = src.get("callId") or src.get("subCallId")
        calls = st.setdefault("calls_open", {})
        if cid and str(cid) in calls:
            calls.pop(str(cid), None)
        elif calls:                       # 拿不到 ID 就弹掉最早的一个
            calls.pop(next(iter(calls)), None)
    if etype == "tool/call" and str(data.get("name") or "") == "ask_user_question":
        st["question"] = True
        st["q_call"] = data.get("callId")
        st["last_act"] = now
    if etype == "turn/start":
        st["turn_open"] = True
        st["seen"] = False
    if etype == "turn/end":
        st["turn_open"] = False

    if etype in ("turn/start", "tool/call", "assistant/message"):
        st["seen"] = False        # 有新动作 → 重新需要提醒
    if etype == "turn/end":
        st["last_end"] = now
    # 提问一旦被回答，DSH 会继续跑：之后的 tool/result、user/message、assistant/message
    # 或 agent/inbox/spliced（界面里点选答案后，答案是通过收件箱塞回去的）
    # 都意味着"卡住的提问已经解除"（PTC 通道的 callId 与 subCallId 不一致，
    # 所以不按 ID 匹配，改为"后续事件即解除"，更稳）
    if st.get("question") and etype in ("tool/result", "user/message", "assistant/message",
                                        "agent/inbox/spliced"):
        st["question"] = False
        st["q_call"] = None
    if etype == "user/message":
        st["question"] = False      # 用户回话了 → 该会话视为已查看
        st["q_call"] = None
        st["last_end"] = 0.0
    st["last_time"] = now


def compute_state(st: dict) -> str:
    """判定顺序：
       1. 挂着提问 → 橙点（最高优先级）
       2. turn/end 之后又出现动作 → 还在干（红）
       3. turn/end 之后安静不到 6 秒 → 仍在干（红，吸收"每个工具调用后的假 end"）
       4. turn/end 之后安静超过 6 秒 → 这一轮真结束（绿，保持 5 分钟）
       5. 其它 → 熄灭
    """
    now = time.time()
    if st.get("question"):
        return "question"

    # 安全阀：太久没动静的挂起项视为丢失（设备无关，纯数据卫生）
    for key in ("jobs_open", "calls_open"):
        d = st.get(key) or {}
        for k in [k for k, t in d.items() if now - t > OPEN_JOB_TTL]:
            d.pop(k, None)

    # 硬信号：有未收尾的任务 / 未返回的调用，且这个会话最近确实还在动 → 在干
    # （不加"最近有动静"这个门，进程被中断留下的僵尸 job 会让它永远红）
    if (st.get("jobs_open") or st.get("calls_open")) and now - st.get("last_act", 0) < 300:
        return "working"

    act = st.get("last_act", 0.0)
    end = st.get("last_end", 0.0)

    if act > end:                       # 结束之后还有新动作
        # 但必须有时间上限：某些会话最后一条是 job/* 之类，没有 turn/end 收尾，
        # 不设上限就会永远亮红点（实测踩过）
        return "working" if now - act < STALE_ACT else "done" if now - act < DONE_WINDOW else ""
    if end and now - end < TURN_GRACE:  # 刚结束，给它 6 秒看看还会不会继续
        return "working"
    if end and now - end < DONE_WINDOW:
        return "done"
    return ""


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--daemon", action="store_true")
    args = ap.parse_args()

    os.makedirs(LOG_DIR, exist_ok=True)
    if args.daemon:
        f = open(os.path.join(LOG_DIR, "watch.log"), "a", buffering=1)
        sys.stdout = f          # type: ignore[assignment]
        sys.stderr = f          # type: ignore[assignment]

    log(f"监听所有会话：{SESSIONS}（近 {RECENT_S//60} 分钟内有改动）")
    threading.Thread(target=title_poller, daemon=True).start()
    # 启动时先清空 DSH 自己的槽位，避免上一轮遗留的点假装还在工作
    # RESERVED_SLOTS 留给外部来源，不动它
    _cleared = 0
    for _slot in range(MAX_SLOTS):
        if _slot in RESERVED_SLOTS:
            continue
        if clear_slot(_slot):
            _cleared += 1
    log(f"启动清理：DSH 槽位已熄灭 {_cleared} 颗（保留 {sorted(RESERVED_SLOTS)}）")
    first = True

    while True:
        files = list_files()
        changed = False

        for p in files:
            try:
                mtime = os.path.getmtime(p)
            except OSError:
                continue
            st = _sessions.get(p)
            if st is None:
                st = {"mtime": 0.0, "last_seq": -1, "state": "", "slot": None,
                      "warm": True, "last_act": 0.0, "last_end": 0.0, "question": False,
                      "jobs_open": {}, "calls_open": {}, "turn_open": False, "q_call": None}
                _sessions[p] = st
            if mtime <= st["mtime"] and st["last_seq"] >= 0:
                continue                       # 没变化，跳过

            evs = read_tail(p)
            st["mtime"] = mtime
            for ev in evs:
                seq = ev.get("seq")
                if not isinstance(seq, int) or seq <= st["last_seq"]:
                    continue
                st["last_seq"] = seq
                apply_event(st, ev)
                t = ev.get("time")
                if isinstance(t, (int, float)):
                    st["last_time"] = t / 1000.0 if t > 1e12 else float(t)
                changed = True
            if not st.get("title"):
                st["title"] = title_of(p)
            if st["warm"]:
                st["warm"] = False
                log(f"接入会话 {os.path.basename(os.path.dirname(p))[:20]} "
                    f"seq={st['last_seq']} state={st['state'] or '-'}")

        global _prev_viewing
        viewing = current_viewing()
        if viewing != _prev_viewing:
            if _prev_viewing:
                # 刚切走 → 那个会话视为已读：标记 seen 并立刻熄灯
                for _p, _st in _sessions.items():
                    if _st.get("title") != _prev_viewing:
                        continue
                    _st["seen"] = True
                    # 只有"绿点（已完成待看）"才因为切走而熄灭；
                    # 正在跑的会话（红点）不该被误熄，否则下一轮又会亮回来 → 看起来闪一下
                    if _st.get("posted") == "done":
                        slot = _st.get("slot")
                        if slot is not None and clear_slot(slot):
                            _st["slot"] = None
                            _st["posted"] = None
                        log(f"切走   {_prev_viewing[:16]} → 已读，绿点熄灭")
                    else:
                        log(f"切走   {_prev_viewing[:16]} → 已读（当前是 {_st.get('posted') or '无'}，不动灯）")
            if viewing:
                log(f"正在看 {viewing[:20]}")
            _prev_viewing = viewing
        for st in _sessions.values():
            if viewing and st.get("title") == viewing:
                st["seen"] = True          # 你正看着它 → 不需要绿点提醒
            st["state"] = compute_state(st)
            if st["state"] == "done" and st.get("seen"):
                st["state"] = ""           # 看过了就不再亮绿点
        # ---- 分配槽位 ----
        rank = sidebar_rank()
        active = [(p, s) for p, s in _sessions.items()
                  if s.get("state") in LOOK and os.path.exists(p)]
        # 与边栏一致：按 workspace + session 在边栏里的位置排，未知的排最后
        active.sort(key=lambda kv: (rank.get(session_id_of(kv[0]), 10 ** 6),
                                    -kv[1]["mtime"]))

        # ---- 分配槽位（紧凑：永远从 0 开始连续，前面空了自动补位）----
        desired = []
        for idx, (p, st) in enumerate(active[:DSH_SLOTS]):
            desired.append((idx, p, st))

        for idx, p, st in desired:
            owner = _slot_owner.get(idx)
            if owner != p:
                if owner is not None:            # 这行原来是别人的 → 先清掉
                    clear_slot(idx)
                _slot_owner[idx] = p

            kind = st["state"]
            prev = st.get("posted")
            if prev != kind:
                now_t = time.time()
                log(f"迁移 {st.get('title','?')[:16]:16s} {prev or '(熄)':9s} → {kind or '(熄)':9s}"
                    f"  turn_open={st.get('turn_open')} 提问={st.get('question')}"
                    f" 动作={int(now_t-st.get('last_act',0))}s前 end={int(now_t-st['last_end']) if st.get('last_end') else '-'}s前")
            stale = time.time() - st.get("posted_at", 0) > 30
            if st.get("slot") != idx or st.get("posted") != kind or stale:
                if push_event(kind, idx):
                    st["slot"] = idx
                    st["posted"] = kind
                    st["posted_at"] = time.time()

        # ---- 与设备真实状态对账：多出来的熄灭，该亮没亮的重推 ----
        want = {idx for idx, _p, _st in desired}
        mask = device_dots()
        if mask is not None:
            for slot in range(MAX_SLOTS):
                if slot in RESERVED_SLOTS:
                    continue                   # 留给外部来源（见 RESERVED_SLOTS）
                if mask[slot] and slot not in want:
                    if clear_slot(slot):          # 熄灭多出来的（含外部点亮的）
                        _slot_owner[slot] = None
        # 该亮却没亮（设备重启/漏推）→ 清掉记录让它下轮重推
        for idx, p, st in desired:
            if mask is not None and not mask[idx]:
                st["posted"] = None
                st["posted_at"] = 0

        if first:
            first = False
            log("初始化完成，开始跟踪")
        time.sleep(1.5)


if __name__ == "__main__":
    main()
