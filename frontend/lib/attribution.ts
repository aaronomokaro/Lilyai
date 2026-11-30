// Attribution post-check results from the backend
// (backend/app/services/attribution.py): sentences whose wording may
// attribute a statement to the wrong authority. Flagged for review only; the
// answer text is never changed.

export interface AttributionFlag {
  sentence: string
  reason: string
  message: string
  cited: string[]
}

export const ATTRIBUTION_NOTE_TITLE = 'Check attribution'
export const ATTRIBUTION_NOTE_INTRO =
  'These sentences may attribute a statement to the wrong authority (for example a tribunal decision to HMRC). Check them against the cited sources.'

const MAX_SENTENCE = 220

/** The flagged sentence as shown in the note: [L3] ids as the app's [n], shortened. */
export function flaggedSentence(sentence: string, _ids: string[], numberOf: (id: string) => number): string {
  let s = sentence.replace(/\[\s*([LD]\d+(?:\s*[,;]\s*[LD]\d+)*)\s*\]/g, (_, group: string) =>
    group.split(/\s*[,;]\s*/).map(id => {
      const n = numberOf(id)
      return n > 0 ? `[${n}]` : ''
    }).join(''),
  ).trim()
  if (s.length > MAX_SENTENCE) s = s.slice(0, MAX_SENTENCE - 1).trimEnd() + '…'
  return s
}

/** One entry per sentence (a sentence can be flagged for more than one reason). */
export function groupFlags(flags: AttributionFlag[] | null | undefined): { sentence: string; cited: string[]; messages: string[] }[] {
  const out: { sentence: string; cited: string[]; messages: string[] }[] = []
  for (const f of flags ?? []) {
    const hit = out.find(o => o.sentence === f.sentence)
    if (hit) { if (!hit.messages.includes(f.message)) hit.messages.push(f.message) }
    else out.push({ sentence: f.sentence, cited: f.cited, messages: [f.message] })
  }
  return out
}
