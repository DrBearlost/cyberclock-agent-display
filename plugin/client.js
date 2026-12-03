/**
 * agent-clock-bridge —— 浏览器侧半体
 *
 * DSH 的 approval/question 事件在 client 侧分发（UI 自己也是用 ctx.remote.$on 订阅的），
 * 所以真正的监听放在这里：事件一来就 POST 给本地中继，由中继点亮桌面状态灯。
 */

export const name = 'agent-clock-bridge'
export const inject = ['remote']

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

export function apply(ctx) {
  const rem = ctx.remote
  if (!rem || typeof rem.$on !== 'function') return

  // 加载标记：刷新页面后屏上会闪一行，用来确认 client 半体已生效
  post({ kind: 'say', text: 'UI BRIDGE', color: '00C8FF', dur: 5 })

  // 审批请求 → 橙点硬闪
  rem.$on('approval/request', (request, next) => {
    post({ kind: 'approval', text: String(request?.toolName ?? '') })
    return typeof next === 'function' ? next() : undefined
  })

  // 提问 → 同样橙点硬闪
  rem.$on('user-questions/request', (request, next) => {
    post({ kind: 'question', text: 'waiting' })
    return typeof next === 'function' ? next() : undefined
  })
}
