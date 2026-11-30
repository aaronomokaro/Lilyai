// The backend's fixed sentence for conflicting sources
// (backend/app/services/answer_sources.py CONFLICT_SENTENCE). Detected from
// the answer text, so it works for past answers loaded from history too.
export const CONFLICT_SENTENCE = 'The sources differ on this point.'

export const SOURCES_DIFFER_NOTE =
  'Sources differ: this answer sets out more than one version. Check each cited source before relying on it.'

export function sourcesDiffer(text: string | null | undefined): boolean {
  if (!text) return false
  return text.split(/\s+/).join(' ').toLowerCase().includes(CONFLICT_SENTENCE.toLowerCase())
}
