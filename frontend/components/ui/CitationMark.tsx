import type { Citation } from '@/types/api'

// Citation marks in answer text, shown as numbered [n] with a hover popover.
// Numbering aligns with the Sources list (citation index).
//  - [L1] / [D2]: referenced answers, matched to citations by id
//  - [Document: X, Page: Y, Chunk: Z]: older answers, matched by location
const MARK_RE = /(\[Document:[^\]]+\]|\[[LD]\d+\])/g

// A law citation's formal reference, linked only when the backend gave a url
// (it does so only for links checked "ok", so a broken link is never shown).
export function LawReference({ c }: { c: Citation }) {
  const label = c.reference ?? c.id ?? 'Source'
  if (!c.url) return <>{label}</>
  return (
    <a href={c.url} target="_blank" rel="noopener noreferrer" onClick={e => e.stopPropagation()}>
      {label}
    </a>
  )
}

// "document deleted" / "document archived" when the cited document is gone.
export function documentStatusLabel(c: Citation): string | null {
  if (c.document_status === 'deleted') return 'document deleted'
  if (c.document_status === 'archived') return 'document archived'
  return null
}

// A document row in a Sources list. Opens the document only while it is
// active; an archived or deleted one shows its label and status, no link.
export function DocumentSourceRow({ c, n, onOpen }: { c: Citation; n: number; onOpen: (id: string) => void }) {
  const status = documentStatusLabel(c)
  const openable = !status && !!c.document_id
  return (
    <div
      className={`src-row${openable ? '' : ' unavailable'}`}
      onClick={() => openable && onOpen(c.document_id!)}
    >
      <span className="src-num">[{n}]</span>
      <span className="src-title">{c.filename}</span>
      <span className="src-loc">{status ?? `p.${c.page_number} §${c.chunk_index}`}</span>
    </div>
  )
}

// One row of a Sources list: a law source shows its formal reference (linked
// to the official page only when verified), a document source its filename.
export function SourceRow({ c, n, onOpen }: { c: Citation; n: number; onOpen: (id: string) => void }) {
  if (c.source === 'law') {
    return (
      <div className="src-row law">
        <span className="src-num">[{n}]</span>
        <span className="src-title"><LawReference c={c} /></span>
        <span className="src-loc">{c.publisher}</span>
      </div>
    )
  }
  return <DocumentSourceRow c={c} n={n} onOpen={onOpen} />
}

function Popover({ c }: { c: Citation }) {
  if (c.source === 'law') {
    return (
      <span className="cite-pop">
        <span className="cp-doc"><LawReference c={c} /></span>
        {c.text && <span className="cp-quote">{c.text}</span>}
        <span className="cp-loc">{[c.heading, c.publisher].filter(Boolean).join(' · ')}</span>
      </span>
    )
  }
  const status = documentStatusLabel(c)
  return (
    <span className="cite-pop">
      <span className="cp-doc">{c.filename}</span>
      {c.text && <span className="cp-quote">{c.text}</span>}
      <span className="cp-loc">
        Page {c.page_number} · Chunk {c.chunk_index}{status ? ` · ${status}` : ''}
      </span>
    </span>
  )
}

export function CitationMark({ text, citations }: { text: string; citations: Citation[] }) {
  const parts = text.split(MARK_RE)
  return (
    <>
      {parts.map((part, i) => {
        // marks sit at odd indices of the split array
        if (i % 2 === 0) return <span key={i}>{part}</span>

        const idMatch = part.match(/^\[([LD]\d+)\]$/)
        let idx = -1
        let title = part
        if (idMatch) {
          idx = citations.findIndex(c => c.id === idMatch[1])
          const c = citations[idx]
          title = c ? (c.source === 'law' ? c.reference ?? idMatch[1] : `${c.filename} · p.${c.page_number}`) : idMatch[1]
        } else {
          const m = part.match(/\[Document: (.+?), Page: (\d+), Chunk: (\d+)\]/)
          if (!m) return <span key={i}>{part}</span>
          const [, filename, page, chunk] = m
          idx = citations.findIndex(
            c => c.filename === filename && Number(c.page_number) === Number(page) && Number(c.chunk_index) === Number(chunk)
          )
          title = `${filename} · p.${page} §${chunk}`
        }
        const n = idx >= 0 ? idx + 1 : Math.floor(i / 2) + 1
        const cited = idx >= 0 ? citations[idx] : null
        return (
          <span key={i} className="cite" title={title}>
            [{n}]
            {cited && <Popover c={cited} />}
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
