import { create } from 'zustand'

// Bumped whenever a conversation is created or gets new turns, so the
// sidebar's Recent list refetches (new titles, last-activity order).
interface ConversationStore {
  version: number
  changed: () => void
}

export const useConversationStore = create<ConversationStore>((set) => ({
  version: 0,
  changed: () => set((s) => ({ version: s.version + 1 })),
}))
