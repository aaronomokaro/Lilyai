import { ATTRIBUTION_NOTE_INTRO, ATTRIBUTION_NOTE_TITLE, flaggedSentence, groupFlags, type AttributionFlag } from '@/lib/attribution'
import { citationIndex } from '@/lib/citationNumbers'
import type { Citation } from '@/types/api'

// Shown under an answer or output when the attribution post-check flagged
// sentences for review. Nothing in the answer itself is changed.
export function AttributionNote({ flags, citations }: { flags?: AttributionFlag[] | null; citations: Citation[] }) {
  const groups = groupFlags(flags)
  if (groups.length === 0) return null
  const numberOf = (id: string) => citationIndex(`[${id}]`, citations) + 1
  return (
    <div className="attribution-note" role="note">
      <div className="an-title">{ATTRIBUTION_NOTE_TITLE}</div>
      <div className="an-intro">{ATTRIBUTION_NOTE_INTRO}</div>
      <ul>
        {groups.map((g, i) => (
          <li key={i}>
            <span className="an-sentence">“{flaggedSentence(g.sentence, g.cited, numberOf)}”</span>
            <span className="an-why">{g.messages.join(' ')}</span>
          </li>
        ))}
      </ul>
    </div>
  )
}
