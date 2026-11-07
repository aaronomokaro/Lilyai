import type { WsEvent } from '@/types/api'
import { getToken, me } from '@/lib/api'

const API_URL = process.env.NEXT_PUBLIC_API_URL ?? ''

// Convert https:// → wss://, http:// → ws://
const wsBase = API_URL.replace(/^https/, 'wss').replace(/^http/, 'ws')

const RECONNECT_DELAY_MS = 2500

let socket: WebSocket | null = null
let internalUserId: string | null = null
let reconnectTimer: ReturnType<typeof setTimeout> | null = null
// Bumped on every connect/disconnect so stale async connects and old sockets'
// close handlers do nothing (e.g. React StrictMode mount → unmount → mount).
let generation = 0
let active = false

type MessageHandler = (event: WsEvent) => void
const handlers = new Set<MessageHandler>()

export function subscribeWs(fn: MessageHandler) {
  handlers.add(fn)
  return () => handlers.delete(fn)
}

/**
 * Open the user's event stream. The backend authenticates the handshake with
 * ?token= (browsers can't set headers on WebSockets) and registers/addresses
 * the socket by the internal database user ID, which comes from GET /me.
 */
export function connectWs() {
  if (active) return
  active = true
  generation++
  void _connect(generation)
}

async function _connect(gen: number) {
  if (!active || gen !== generation) return
  if (reconnectTimer) { clearTimeout(reconnectTimer); reconnectTimer = null }

  let token: string
  let userId: string
  try {
    // Fresh token on every (re)connect so an expired one isn't reused.
    ;[token, userId] = await Promise.all([
      getToken(),
      internalUserId ? Promise.resolve(internalUserId) : me.get().then(u => u.id),
    ])
  } catch {
    _scheduleReconnect(gen)
    return
  }
  if (!active || gen !== generation) return
  internalUserId = userId

  const ws = new WebSocket(
    `${wsBase}/ws/${encodeURIComponent(userId)}?token=${encodeURIComponent(token)}`,
  )
  socket = ws

  ws.onmessage = (e) => {
    try {
      const data: WsEvent = JSON.parse(e.data)
      handlers.forEach((fn) => fn(data))
    } catch {}
  }

  ws.onclose = () => {
    if (socket === ws) socket = null
    _scheduleReconnect(gen)
  }

  ws.onerror = () => {
    ws.close()
  }
}

function _scheduleReconnect(gen: number) {
  if (!active || gen !== generation || reconnectTimer) return
  reconnectTimer = setTimeout(() => {
    reconnectTimer = null
    void _connect(gen)
  }, RECONNECT_DELAY_MS)
}

export function disconnectWs() {
  active = false
  generation++
  if (reconnectTimer) { clearTimeout(reconnectTimer); reconnectTimer = null }
  const s = socket
  socket = null
  internalUserId = null
  s?.close()
}
