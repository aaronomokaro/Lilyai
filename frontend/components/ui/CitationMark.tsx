import { useEffect, useId, useRef, useState } from 'react'
import { PopoverController, type PopoverState } from '@/lib/citationPopover'
import { MARK_RE, citationIndex } from '@/lib/citationNumbers'
import type { Citation } from '@/types/api'

// Citation marks in answer text, shown as numbered [n] with a preview
// (hover or focus to open, click to pin; see lib/citationPopover).
// Numbering aligns with the Sources list (citation index).
//  - [L1] / [D2]: referenced answers, matched to citations by id
//  - [Document: X, Page: Y, Chunk: Z]: older answers, matched by location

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

// One citation number with its preview. Opening and closing follow
// PopoverController: a short delay before closing so the pointer can reach
// the preview, pinned open by a click, closed by Escape or a click outside.
function Cite({ n, label, cited }: { n: number; label: string; cited: Citation }) {
  const [state, setState] = useState<PopoverState>({ open: false, pinned: false })
  const ref = useRef<HTMLSpanElement>(null)
  // One controller for the component's lifetime (setState is stable).
  const [c] = useState(() => new PopoverController(setState))
  const popId = useId()

  useEffect(() => () => c.dispose(), [c])

  // While open: a click outside or Escape anywhere closes it.
  useEffect(() => {
    if (!state.open) return
    function onPointerDown(e: PointerEvent) {
      if (ref.current && !ref.current.contains(e.target as Node)) c.dismiss()
    }
    function onKey(e: KeyboardEvent) {
      if (e.key === 'Escape') c.dismiss()
    }
    document.addEventListener('pointerdown', onPointerDown)
    document.addEventListener('keydown', onKey)
    return () => {
      document.removeEventListener('pointerdown', onPointerDown)
      document.removeEventListener('keydown', onKey)
    }
  }, [state.open, c])

  // Clicks inside the preview (its text, or the link) don't toggle it.
  const inPreview = (t: EventTarget) => (t as Element).closest?.('.cite-pop') != null

  return (
    <span
      ref={ref}
      className={`cite${state.open ? ' open' : ''}${state.pinned ? ' pinned' : ''}`}
      role="button"
      tabIndex={0}
      aria-label={`Source ${n}: ${label}`}
      aria-expanded={state.open}
      aria-controls={state.open ? popId : undefined}
      onPointerEnter={() => c.enter()}
      onPointerLeave={() => c.leave()}
      onFocus={() => c.enter()}
      onBlur={e => { if (!ref.current?.contains(e.relatedTarget as Node)) c.leave() }}
      onClick={e => { if (!inPreview(e.target)) c.toggle() }}
      onKeyDown={e => {
        if (e.key === 'Escape') { e.stopPropagation(); c.dismiss() }
        else if ((e.key === 'Enter' || e.key === ' ') && !inPreview(e.target)) { e.preventDefault(); c.toggle() }
      }}
    >
      [{n}]
      {state.open && <Popover c={cited} id={popId} />}
    </span>
  )
}

function Popover({ c, id }: { c: Citation; id?: string }) {
  if (c.source === 'law') {
    return (
      <span className="cite-pop" id={id} role="dialog" aria-label={c.reference ?? 'Source'}>
        <span className="cp-doc"><LawReference c={c} /></span>
        {c.text && <span className="cp-quote">{c.text}</span>}
        <span className="cp-loc">{[c.heading, c.publisher].filter(Boolean).join(' · ')}</span>
      </span>
    )
  }
  const status = documentStatusLabel(c)
  return (
    <span className="cite-pop" id={id} role="dialog" aria-label={c.filename ?? 'Source'}>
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

        // Same numbering as the downloaded file (lib/citationNumbers).
        const idx = citationIndex(part, citations)
        const c = idx >= 0 ? citations[idx] : null
        const doc = part.match(/\[Document: (.+?), Page: (\d+), Chunk: (\d+)\]/)
        const title = c
          ? (c.source === 'law' ? c.reference ?? c.id ?? part : `${c.filename} · p.${c.page_number}`)
          : doc ? `${doc[1]} · p.${doc[2]} §${doc[3]}` : part.slice(1, -1)
        const n = idx >= 0 ? idx + 1 : Math.floor(i / 2) + 1
        const cited = idx >= 0 ? citations[idx] : null
        if (!cited) {
          // Nothing to preview (mark not matched to a source).
          return <span key={i} className="cite" title={title}>[{n}]</span>
        }
        return <Cite key={i} n={n} label={title} cited={cited} />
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
