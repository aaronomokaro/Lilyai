import type { Citation } from '@/types/api'

// Citation marks in answer and output text: [L1] / [D2] ids (referenced
// answers) or the older [Document: name, Page: n, Chunk: n] marks. Shared by
// the app (CitationMark) and the downloaded file (outputFile), so both show
// the same numbers: [n] is the cited source's position in the Sources list.
export const MARK_RE = /(\[Document:[^\]]+\]|\[[LD]\d+\])/g

const ID_RE = /^\[([LD]\d+)\]$/
const DOC_MARK_RE = /\[Document: (.+?), Page: (\d+), Chunk: (\d+)\]/

/** Index of the citation a mark refers to, or -1 if it matches none. */
export function citationIndex(mark: string, citations: Citation[]): number {
  const id = mark.match(ID_RE)
  if (id) return citations.findIndex(c => c.id === id[1])
  const m = mark.match(DOC_MARK_RE)
  if (!m) return -1
  const [, filename, page, chunk] = m
  return citations.findIndex(
    c => c.filename === filename && Number(c.page_number) === Number(page) && Number(c.chunk_index) === Number(chunk),
  )
}

/** The text with each mark as [n]. Marks that match no source are removed. */
export function numberCitations(text: string, citations: Citation[]): string {
  return text.replace(MARK_RE, mark => {
    const idx = citationIndex(mark, citations)
    return idx >= 0 ? `[${idx + 1}]` : ''
  })
}
