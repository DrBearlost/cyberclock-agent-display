/**
 * agent-clock-bridge —— 浏览器侧半体
 *
 * 设计要点：**不声明 inject**，否则插件会一直处于"等待服务"状态而不激活
 * （顶层代码也就不执行，屏上什么都看不到）。这里改成软获取 remote 服务：
 * 拿得到就订阅审批/提问事件，拿不到就只报一声，便于诊断。
 */

export const name = 'agent-clock-bridge'

const RELAY = 'http://127.0.0.1:7878/event'

function post(payload) {
  try {
    fetch(RELAY, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
      keepalive: true,
    }).catch(() => {})
  } catch {
    /* 中继没起来时静默，不影响 DSH */
  }
}

// 模块一被加载就报一声（用于确认 client 半体是否真的加载）
post({ kind: 'say', text: 'UI v3', color: '00C8FF', dur: 6 })

export function apply(ctx) {
  let rem
  try {
    rem = ctx.get?.('remote') ?? ctx.remote
  } catch {
    rem = undefined
  }

  if (!rem || typeof rem.$on !== 'function') {
    post({ kind: 'say', text: 'NO REMOTE', color: 'FF3030', dur: 6 })
    return
  }

  post({ kind: 'say', text: 'BRIDGE ON', color: '00FF88', dur: 6 })

  rem.$on('approval/request', (request, next) => {
    post({ kind: 'approval', text: String(request?.toolName ?? '') })
    return typeof next === 'function' ? next() : undefined
  })

  rem.$on('user-questions/request', (request, next) => {
    post({ kind: 'question', text: 'waiting' })
    return typeof next === 'function' ? next() : undefined
  })
}
