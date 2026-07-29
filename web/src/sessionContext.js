const SESSION_PREFIX = 'shijiang.session.'
const ACTIVE_SESSION_KEY = 'shijiang.active_session_id'

const getStorage = () => {
  try {
    return window.sessionStorage
  } catch {
    return null
  }
}

export function saveSessionContext(context) {
  const sessionId = context?.session_id
  const storage = getStorage()
  if (!sessionId || !storage) return context

  const previous = loadSessionContext(sessionId) || {}
  const next = { ...previous, session_id: sessionId }
  for (const key of ['topic', 'focus', 'phase']) {
    if (context[key] !== undefined) next[key] = context[key]
  }

  try {
    storage.setItem(`${SESSION_PREFIX}${sessionId}`, JSON.stringify(next))
    storage.setItem(ACTIVE_SESSION_KEY, sessionId)
  } catch {
    // sessionStorage 受限时仍允许当前页面继续使用路由 state。
  }
  return next
}

export function loadSessionContext(sessionId) {
  const storage = getStorage()
  if (!sessionId || !storage) return null
  try {
    const value = JSON.parse(storage.getItem(`${SESSION_PREFIX}${sessionId}`))
    return value && typeof value === 'object' ? value : null
  } catch {
    return null
  }
}

export function resolveSessionContext(location) {
  const storage = getStorage()
  const routeState = location?.state || {}
  const queryId = new URLSearchParams(location?.search || '').get('sid')
  let activeId = null
  try {
    activeId = storage?.getItem(ACTIVE_SESSION_KEY)
  } catch {
    // 无法访问存储时只依赖 URL 与路由 state。
  }
  const sessionId = routeState.session_id || queryId || activeId || null
  const stored = loadSessionContext(sessionId) || {}

  return {
    ...stored,
    ...routeState,
    session_id: sessionId,
    topic: routeState.topic ?? stored.topic ?? null,
    focus: routeState.focus ?? stored.focus ?? null,
  }
}

export const sessionRoute = (path, sessionId) => (
  sessionId ? `${path}?sid=${encodeURIComponent(sessionId)}` : path
)
