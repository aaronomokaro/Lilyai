import type { Citation } from '@/types/api'
import { numberCitations } from './citationNumbers.ts'

// The file name for a downloaded output: its title and date, safe on every
// operating system, e.g. "Executive Briefing 2026-11-30.txt".
export function outputFilename(title: string, createdAt?: string | null): string {
  const safe = (title || 'Output')
    .replace(/[\\/:*?"<>|\u0000-\u001f]+/g, ' ')
    .replace(/\s+/g, ' ')
    .trim()
    .slice(0, 80) || 'Output'
  const date = createdAt && /^\d{4}-\d{2}-\d{2}/.test(createdAt) ? ` ${createdAt.slice(0, 10)}` : ''
  return `${safe}${date}.txt`
}

export const PREPARED_BY = 'Prepared by LilyAI for professional review'

const SOURCES_SEARCHED: Record<string, string> = {
  law: 'UK tax law library',
  documents: 'Your documents',
  both: 'UK tax law library and your documents',
}

const MONTHS = ['January', 'February', 'March', 'April', 'May', 'June', 'July',
  'August', 'September', 'October', 'November', 'December']

/** "2026-11-30T21:38:27" -> "30 November 2026" (the stored UTC date). */
export function longDate(iso?: string | null): string {
  const m = iso?.match(/^(\d{4})-(\d{2})-(\d{2})/)
  if (!m) return 'Not recorded'
  return `${Number(m[3])} ${MONTHS[Number(m[2]) - 1]} ${m[1]}`
}

/** One line of the Sources section. */
export function sourceLine(c: Citation, n: number): string {
  if (c.source === 'law') {
    const ref = c.reference ?? c.id ?? 'Source'
    // Only verified links are given (url is null otherwise).
    return c.url ? `[${n}] ${ref}\n    ${c.url}` : `[${n}] ${ref}${c.publisher ? ` (${c.publisher})` : ''}`
  }
  const status = c.document_status ? ` (document ${c.document_status})` : ''
  const page = c.page_number != null ? `, page ${c.page_number}` : ''
  return `[${n}] ${c.filename ?? 'Document'}${page}${status}`
}

export interface DownloadableOutput {
  title: string
  created_at?: string | null
  content: string
  citations: Citation[]
  sources?: string | null
}

/**
 * The text of a downloaded output: a short header, the content with the
 * app's citation numbers ([1], [2] ...), and a Sources section listing each
 * reference with its link (documents: filename and page).
 */
export function outputDocument(o: DownloadableOutput): string {
  const rule = '='.repeat(60)
  const header = [
    o.title || 'Output',
    `Date: ${longDate(o.created_at)}`,
    `Sources searched: ${(o.sources && SOURCES_SEARCHED[o.sources]) || 'Not recorded'}`,
    PREPARED_BY,
  ].join('\n')
  const body = numberCitations(o.content, o.citations)
    .replace(/[ \t]+([.,;:])/g, '$1') // a removed mark leaves no stray space
    .trim()
  const parts = [header, rule, body]
  if (o.citations.length > 0) {
    parts.push(rule, ['Sources', '', ...o.citations.map((c, i) => sourceLine(c, i + 1))].join('\n'))
  }
  return parts.join('\n\n') + '\n'
}
