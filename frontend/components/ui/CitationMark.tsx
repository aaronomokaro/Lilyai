import type { Citation } from '@/types/api'

// Parse [Document: X, Page: Y, Chunk: Z] marks out of answer text.
// Numbering aligns with the Sources list (citation index); shows a hover popover.
export function CitationMark({ text, citations }: { text: string; citations: Citation[] }) {
  const parts = text.split(/(\[Document:[^\]]+\])/g)
  return (
    <>
      {parts.map((part, i) => {
        const match = part.match(/\[Document: (.+?), Page: (\d+), Chunk: (\d+)\]/)
        if (!match) return <span key={i}>{part}</span>
        const [, filename, page, chunk] = match
        const idx = citations.findIndex(
          c => c.filename === filename && Number(c.page_number) === Number(page) && Number(c.chunk_index) === Number(chunk)
        )
        // marks sit at odd indices of the split array → derive their ordinal without mutation
        const n = idx >= 0 ? idx + 1 : Math.floor(i / 2) + 1
        const cited = idx >= 0 ? citations[idx] : null
        return (
          <span key={i} className="cite" title={`${filename} · p.${page} §${chunk}`}>
            [{n}]
            {cited && (
              <span className="cite-pop">
                <span className="cp-doc">{cited.filename}</span>
                {cited.text && <span className="cp-quote">{cited.text}</span>}
                <span className="cp-loc">Page {cited.page_number} · Chunk {cited.chunk_index}</span>
              </span>
            )}
          </span>
        )
      })}
    </>
  )
}

// Paragraphs (split on blank lines) with citation marks.
export function CitedText({ text, citations }: { text: string; citations: Citation[] }) {
  return (
    <>
      {text.split('\n\n').map((para, pi) => (
        <p key={pi} style={{ whiteSpace: 'pre-line' }}>
          <CitationMark text={para} citations={citations} />
        </p>
      ))}
    </>
  )
}
