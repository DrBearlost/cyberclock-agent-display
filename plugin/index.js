/**
 * agent-clock-bridge —— 把 DSH 的审批 / 提问事件转发给桌面状态灯
 *
 * 只做一件事：订阅两个内存事件，POST 给本地 statusd（默认 127.0.0.1:7878）。
 * 不拦截、不改变审批结果：一定要调用 next() 让原本的流程继续。
 */

export const name = 'agent-clock-bridge'

/** 默认配置；patch 里可覆盖 */
const DEFAULTS = {
  statusdUrl: 'http://127.0.0.1:7878',
  enabled: true,
}

function makePoster(getCfg) {
  return function post(payload) {
    const cfg = getCfg()
    if (!cfg.enabled) return
    const ctrl = new AbortController()
    const timer = setTimeout(() => ctrl.abort(), 2000)
    fetch(`${cfg.statusdUrl}/event`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
      signal: ctrl.signal,
    })
      .catch(() => {})
      .finally(() => clearTimeout(timer))
  }
}

export function apply(ctx, config) {
  const cfg = { ...DEFAULTS, ...(config || {}) }
  const post = makePoster(() => cfg)

  // 主通道：remote 服务上的事件（DSH 的审批/提问都从这里分发）
  ctx.inject?.(['remote'], (r) => {
    const rem = r.remote || (r.$ && r.$remote)
    if (!rem || typeof rem.$on !== 'function') return
    rem.$on('approval/request', (request, next) => {
      try { post({ kind: 'approval', text: String(request?.toolName ?? '') }) } catch {}
      return typeof next === 'function' ? next() : undefined
    })
    rem.$on('user-questions/request', (request, next) => {
      try { post({ kind: 'question', text: 'waiting' }) } catch {}
      return typeof next === 'function' ? next() : undefined
    })
  })

  // 兜底：根上下文（某些 profile 在根上直接 emit）
  ctx.on('approval/request', (request, next) => {
    try {
      post({ kind: 'approval', text: String(request?.toolName ?? '') })
    } catch {}
    return typeof next === 'function' ? next() : undefined
  })

  // 提问：同样需要人介入，用橙点
  ctx.on('user-questions/request', (request, next) => {
    try {
      post({ kind: 'question', text: 'waiting' })
    } catch {}
    return typeof next === 'function' ? next() : undefined
  })

  // 加载标记：装好后立刻在屏上打一次 PLUGIN，用来确认模块真的被加载
  post({ kind: 'say', text: 'PLUGIN ON', color: '00C8FF', dur: 6 })

  // 注册即生效；不持有其它资源
  ctx.effect?.(() => () => {}, 'agent-clock-bridge: no-op teardown')
}
