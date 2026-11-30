import { create } from 'zustand'
import type { AttributionFlag } from '@/lib/attribution'
import type { Citation } from '@/types/api'

// A finished output from the Output Generation Agent (output_ready event)
export interface ReadyOutput {
  id: string
  label: string
  isPermanent: boolean
  expiresAt: string | null
  content: string
  citations: Citation[]
  attributionFlags?: AttributionFlag[]
}

interface StreamStore {
  tokens: string
  isStreaming: boolean
  queryId: string | null
  citations: Citation[]
  output: ReadyOutput | null
  // A query already answered from the HTTP response; late WebSocket events
  // for it are ignored so they don't re-render a partial stream.
  settledQueryId: string | null
  append: (token: string, queryId: string) => void
  // answer: the checked final answer (citations to unknown sources removed),
  // which replaces the streamed text.
  complete: (citations: Citation[], queryId?: string, answer?: string) => void
  outputReady: (output: ReadyOutput) => void
  settle: (queryId: string) => void
  clear: () => void
}

export const useStreamStore = create<StreamStore>((set) => ({
  tokens: '',
  isStreaming: false,
  queryId: null,
  citations: [],
  output: null,
  settledQueryId: null,

  append: (token, queryId) =>
    set((s) => s.settledQueryId === queryId
      ? s
      : { tokens: s.tokens + token, isStreaming: true, queryId }),

  complete: (citations, queryId, answer) =>
    set((s) => queryId && s.settledQueryId === queryId
      ? s
      : { isStreaming: false, citations, tokens: answer ?? s.tokens }),

  settle: (queryId) =>
    set({ tokens: '', isStreaming: false, queryId: null, citations: [], settledQueryId: queryId }),

  outputReady: (output) =>
    set({ isStreaming: false, output }),

  clear: () =>
    set({ tokens: '', isStreaming: false, queryId: null, citations: [], output: null }),
}))
