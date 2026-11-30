'use client'

import { useEffect } from 'react'
import { connectWs, disconnectWs, subscribeWs } from '@/lib/websocket'
import { useStreamStore } from '@/stores/streamStore'
import { useProgressStore } from '@/stores/progressStore'
import type { WsEvent } from '@/types/api'

interface WebSocketProviderProps {
  userId: string
  children: React.ReactNode
}

// userId (the Auth0 sub) only keys the effect so the socket reconnects if the
// signed-in user changes; the socket itself uses the internal ID from /me.
export function WebSocketProvider({ userId, children }: WebSocketProviderProps) {
  useEffect(() => {
    connectWs()

    const unsub = subscribeWs((event: WsEvent) => {
      if (event.event === 'orchestrator_progress') {
        useProgressStore.getState().setProgress(event.step, event.intent)
      } else if (event.event === 'query_token') {
        useStreamStore.getState().append(event.token, event.query_id)
      } else if (event.event === 'query_complete') {
        useStreamStore.getState().complete(event.citations, event.query_id, event.answer)
        useProgressStore.getState().clear()
      } else if (event.event === 'output_progress') {
        useProgressStore.getState().setProgress(event.step)
      } else if (event.event === 'output_ready') {
        useStreamStore.getState().outputReady({
          id: event.output_id,
          label: event.output_type_label,
          isPermanent: event.is_permanent,
          expiresAt: event.expires_at,
          content: event.content,
          citations: event.citations ?? [],
          attributionFlags: event.attribution_flags ?? [],
        })
        useProgressStore.getState().clear()
      }
    })

    return () => {
      unsub()
      disconnectWs()
    }
  }, [userId])

  return <>{children}</>
}
