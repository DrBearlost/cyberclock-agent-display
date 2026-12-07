/**
 * desk-status-light-bridge —— MCode hook 脚本
 *
 * 把 MCode 的会话状态映射到桌面状态灯（8×32 LED 点阵）上预留给 MCode 的几颗点：
 *
 *   运行中（红）        UserPromptSubmit / PreToolUse / PostToolUse / SubagentStart / SubagentStop
 *   需要你介入（橙硬闪） PermissionRequest（工具待审批）/ PreToolUse 且 tool_name=ask_user（agent 提问）
 *   结束待查看（绿）    Stop
 *   已查看 / 会话结束   SessionStart(source=resume) / SessionEnd → 让出这颗点
 *
 * 槽位由中继（statusd）统一分配：一个会话一颗点，位置粘住不乱跳。
 * 这里只报告"我这个会话现在什么状态" —— 插件自己算槽位的话，多个会话
 * （甚至同一插件的多个版本）会各算各的、互相抢点，灯就乱了。
 *
 * 约定：只做旁路观察。永远不写 stdout、永远以 0 退出，不影响 MCode 的任何决定。
 */
import { mkdirSync, readFileSync, renameSync, writeFileSync } from 'node:fs';
import { request } from 'node:http';
import { join } from 'node:path';

function num(value, fallback) {
  const parsed = Number.parseInt(String(value ?? ''), 10);
  return Number.isFinite(parsed) && parsed >= 0 ? parsed : fallback;
}

const STATUSD_URL = process.env.STATUS_LIGHT_URL || 'http://127.0.0.1:7878';
const WORKING_TTL_S = num(process.env.STATUS_LIGHT_WORKING_TTL, 600);
const DONE_TTL_S = num(process.env.STATUS_LIGHT_DONE_TTL, 300);
const TIMEOUT_MS = 1500;
const DATA_DIR = process.env.PLUGIN_DATA || '';
const STATE_FILE = DATA_DIR ? join(DATA_DIR, 'pending.json') : '';

// 已知状态（清理时用）
const KINDS = { approval: 1, question: 1, done: 1, working: 1 };

function readStdin() {
  try {
    return readFileSync(0, 'utf8');
  } catch {
    return '';
  }
}

function parseInput(raw) {
  try {
    const value = JSON.parse(raw || '{}');
    return value && typeof value === 'object' ? value : {};
  } catch {
    return {};
  }
}

function loadState() {
  if (!STATE_FILE) return { sessions: {} };
  try {
    const raw = JSON.parse(readFileSync(STATE_FILE, 'utf8'));
    if (!raw || typeof raw !== 'object') return { sessions: {} };
    const sessions =
      raw.sessions && typeof raw.sessions === 'object' ? raw.sessions : {};
    return { sessions: sessions };
  } catch {
    return { sessions: {} };
  }
}

function saveState(state) {
  if (!STATE_FILE) return;
  try {
    mkdirSync(DATA_DIR, { recursive: true });
    const tmp = STATE_FILE + '.' + process.pid + '.tmp';
    writeFileSync(tmp, JSON.stringify(state));
    renameSync(tmp, STATE_FILE);
  } catch {
    /* 状态写不进去也不影响点灯 */
  }
}

function post(kind, text, sessionId, atMs) {
  return new Promise((resolve) => {
    let url;
    try {
      url = new URL('/event', STATUSD_URL);
    } catch {
      resolve(false);
      return;
    }
    if (url.protocol !== 'http:') {
      resolve(false);
      return;
    }
    // session：这个点属于谁。at：它最后有动静的时间（不是"现在"），
    // 中继据此算 TTL —— 安静下来的会话会自己熄灭，不会被别人有动静就续命。
    const body = JSON.stringify({
      kind: kind,
      text: text || '',
      session: sessionId || '',
      at: atMs || Date.now()
    });
    const req = request(
      {
        hostname: url.hostname,
        port: url.port || 80,
        path: url.pathname,
        method: 'POST',
        headers: {
          'Content-Type': 'application/json',
          'Content-Length': Buffer.byteLength(body),
        },
      },
      (res) => {
        res.resume();
        res.on('end', () => resolve(res.statusCode >= 200 && res.statusCode < 300));
      },
    );
    req.setTimeout(TIMEOUT_MS, () => {
      req.destroy();
      resolve(false);
    });
    req.on('error', () => resolve(false));
    req.end(body);
  });
}

const input = parseInput(readStdin());
const event = String(input.hook_event_name || '');
const session = String(input.session_id || 'unknown');
const tool = String(input.tool_name || '');
const now = Date.now();

const state = loadState();
const sessions = state.sessions;

// 让出这颗点的会话（结束 / 看过了 / 过期）
const released = [];
function release(id) {
  delete sessions[id];
  released.push(id);
}

function mark(kind, text) {
  sessions[session] = { kind: kind, text: text, at: now };
}

if (event === 'PermissionRequest') {
  mark('approval', tool);
} else if (event === 'PreToolUse') {
  if (tool === 'ask_user') {
    mark('question', 'waiting');
  } else {
    mark('working', tool);
  }
} else if (
  event === 'PostToolUse' ||
  event === 'SubagentStart' ||
  event === 'SubagentStop' ||
  event === 'UserPromptSubmit'
) {
  mark('working', '');
} else if (event === 'Stop') {
  mark('done', '');
} else if (event === 'SessionStart') {
  // 打开 / 恢复这个会话 = 已经看到了，结束待查看的绿点不再需要
  if (String(input.source || '') === 'resume') {
    release(session);
  }
} else if (event === 'SessionEnd') {
  release(session);
}

// 过期清理：运行中与结束待查看都会自己熄灭（TTL 与中继保持一致）
for (const key of Object.keys(sessions)) {
  const entry = sessions[key];
  if (!entry || typeof entry.at !== 'number' || !(entry.kind in KINDS)) {
    release(key);
    continue;
  }
  const ttl =
    entry.kind === 'working'
      ? WORKING_TTL_S * 1000
      : entry.kind === 'done'
        ? DONE_TTL_S * 1000
        : Number.POSITIVE_INFINITY;
  if (now - entry.at > ttl) {
    release(key);
  }
}

// 先通知中继：这些会话让出它们的点
await Promise.all(released.map((id) => post('idle', '', id, now)));

// 再把每个会话当前状态报上去。每次都报全 —— 中继丢过状态（重启、清空文件）
// 时，下一次 hook 就自动补上，不用人工干预。
await Promise.all(
  Object.entries(sessions).map(([id, entry]) =>
    post(entry.kind, entry.text, id, entry.at).then((ok) => ({ id: id, ok: ok })),
  ),
);

saveState(state);
process.exit(0);
