import { create } from 'zustand'
import type { Citation } from '@/types/api'

// A finished output from the Output Generation Agent (output_ready event)
export interface ReadyOutput {
  id: string
  label: string
  isPermanent: boolean
  expiresAt: string | null
  content: string
  citations: Citation[]
}

interface StreamStore {
  tokens: string
  isStreaming: boolean
  queryId: string | null
  citations: Citation[]
  output: ReadyOutput | null
  append: (token: string, queryId: string) => void
  complete: (citations: Citation[]) => void
  outputReady: (output: ReadyOutput) => void
  clear: () => void
}

export const useStreamStore = create<StreamStore>((set) => ({
  tokens: '',
  isStreaming: false,
  queryId: null,
  citations: [],
  output: null,

  append: (token, queryId) =>
    set((s) => ({ tokens: s.tokens + token, isStreaming: true, queryId })),

  complete: (citations) =>
    set({ isStreaming: false, citations }),

  outputReady: (output) =>
    set({ isStreaming: false, output }),

  clear: () =>
    set({ tokens: '', isStreaming: false, queryId: null, citations: [], output: null }),
}))
