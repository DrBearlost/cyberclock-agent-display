/**
 * desk-status-light-bridge —— MCode hook 脚本
 *
 * 把 MCode 的会话状态映射到桌面状态灯（8×32 LED 点阵）上预留给 MCode 的几颗点：
 *
 *   运行中（红）        UserPromptSubmit / PreToolUse / PostToolUse / SubagentStart / SubagentStop
 *   需要你介入（橙硬闪） PermissionRequest（工具待审批）/ PreToolUse 且 tool_name=ask_user（agent 提问）
 *   结束待查看（绿）    Stop
 *   已查看 / 会话结束   SessionStart(source=resume) / SessionEnd → 该会话让出它的点
 *
 * 每个会话占一颗点，槽位固定不乱跳；点不够时按 橙 > 绿 > 红 保留最需要你注意的会话。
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

function parseSlots() {
  const raw = process.env.STATUS_LIGHT_SLOTS;
  const list = String(raw ?? '')
    .split(',')
    .map((part) => Number.parseInt(part.trim(), 10))
    .filter((value) => Number.isInteger(value) && value >= 0 && value <= 7);
  const unique = [...new Set(list)];
  if (unique.length > 0) return unique;
  const single = num(process.env.STATUS_LIGHT_SLOT, -1);
  return single >= 0 && single <= 7 ? [single] : [4, 5, 6, 7];
}

const STATUSD_URL = process.env.STATUS_LIGHT_URL || 'http://127.0.0.1:7878';
const SLOTS = parseSlots();
const WORKING_TTL_S = num(process.env.STATUS_LIGHT_WORKING_TTL, 600);
const DONE_TTL_S = num(process.env.STATUS_LIGHT_DONE_TTL, 300);
const REFRESH_S = 30;
const TIMEOUT_MS = 1500;
const DATA_DIR = process.env.PLUGIN_DATA || '';
const STATE_FILE = DATA_DIR ? join(DATA_DIR, 'pending.json') : '';

// 抢点优先级：需要介入 > 结束待查看 > 运行中
const RANK = { approval: 3, question: 3, done: 2, working: 1 };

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
  if (!STATE_FILE) return { sessions: {}, slots: {} };
  try {
    const raw = JSON.parse(readFileSync(STATE_FILE, 'utf8'));
    if (!raw || typeof raw !== 'object') return { sessions: {}, slots: {} };
    const sessions =
      raw.sessions && typeof raw.sessions === 'object' ? raw.sessions : {};
    const slots = raw.slots && typeof raw.slots === 'object' ? raw.slots : {};
    return { sessions: sessions, slots: slots };
  } catch {
    return { sessions: {}, slots: {} };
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

function post(kind, text, dur, slot) {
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
    // session / at 一起带上：中继据此判断状态是否过期，并在设备掉线、重启时自动补推
    const body = JSON.stringify({
      kind: kind,
      text: text || '',
      slot: slot,
      dur: dur,
      session: session,
      at: now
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
const lit = state.slots;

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
    delete sessions[session];
  }
} else if (event === 'SessionEnd') {
  delete sessions[session];
}

// 过期清理：运行中与结束待查看都会自己熄灭（见下面的 dur），审批 / 提问一直等到你处理
for (const key of Object.keys(sessions)) {
  const entry = sessions[key];
  if (!entry || typeof entry.at !== 'number' || !(entry.kind in RANK)) {
    delete sessions[key];
    continue;
  }
  const ttl =
    entry.kind === 'working'
      ? WORKING_TTL_S * 1000
      : entry.kind === 'done'
        ? DONE_TTL_S * 1000
        : Number.POSITIVE_INFINITY;
  if (now - entry.at > ttl) {
    delete sessions[key];
  }
}

// 选出该占点的会话：优先级高的优先；已经在点上的会话不换位置
const active = Object.entries(sessions)
  .map(([id, entry]) => ({ id: id, kind: entry.kind, text: entry.text, at: entry.at }))
  .sort((a, b) => RANK[b.kind] - RANK[a.kind] || b.at - a.at);
const winners = active.slice(0, SLOTS.length);
const winnerIds = new Set(winners.map((w) => w.id));

const owner = {};
// taken：已经被占掉的会话。一个会话只能占一颗点 —— 否则同一个会话
// 会同时占住好几颗点，别的会话反而一颗都没有。
const taken = new Set();
for (const slot of SLOTS) {
  const key = String(slot);
  const info = lit[key];
  if (info && typeof info.session === 'string' && winnerIds.has(info.session) && !taken.has(info.session)) {
    owner[key] = info.session;
    taken.add(info.session);
  }
}
for (const w of winners) {
  if (taken.has(w.id)) continue;
  const free = SLOTS.find((slot) => !(String(slot) in owner));
  if (free === undefined) break;
  owner[String(free)] = w.id;
  taken.add(w.id);
}

// 先熄灭不该亮的点，再点亮 / 更新该亮的点
const toAck = SLOTS.filter((slot) => !(String(slot) in owner) && lit[String(slot)]);
const ackResults = await Promise.all(
  toAck.map((slot) => post('idle', '', 0, slot).then((ok) => ({ slot: slot, ok: ok }))),
);
for (const result of ackResults) {
  if (result.ok) {
    delete lit[String(result.slot)];
  }
}

const pushes = [];
for (const slot of SLOTS) {
  const key = String(slot);
  const id = owner[key];
  if (!id) continue;
  const entry = sessions[id];
  const prev = lit[key];
  const changed = !prev || prev.kind !== entry.kind || prev.session !== id;
  // 橙 / 红需要保鲜（设备可能重启或漏推）；绿点只推一次，由设备按 dur 自己熄灭
  const refreshDue =
    entry.kind !== 'done' && prev && now - (typeof prev.at === 'number' ? prev.at : 0) > REFRESH_S * 1000;
  if (!changed && !refreshDue) continue;
  const dur = entry.kind === 'working' ? WORKING_TTL_S : entry.kind === 'done' ? DONE_TTL_S : 0;
  pushes.push(
    post(entry.kind, entry.text, dur, slot).then((ok) => ({
      slot: slot,
      ok: ok,
      record: { session: id, kind: entry.kind, at: now },
    })),
  );
}
for (const result of await Promise.all(pushes)) {
  if (result.ok) {
    lit[String(result.slot)] = result.record;
  }
}

saveState(state);
process.exit(0);
