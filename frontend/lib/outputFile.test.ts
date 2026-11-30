import { test } from 'node:test'
import assert from 'node:assert/strict'

import { outputFilename } from './outputFile.ts'

test('title and date', () => {
  assert.equal(outputFilename('Executive Briefing', '2026-11-30T21:38:27'), 'Executive Briefing 2026-11-30.txt')
})

test('characters not allowed in file names are replaced', () => {
  assert.equal(outputFilename('VAT: biscuits / cakes?', null), 'VAT biscuits cakes.txt')
})

test('empty title falls back to Output', () => {
  assert.equal(outputFilename('', undefined), 'Output.txt')
  assert.equal(outputFilename('///', '2026-11-30'), 'Output 2026-11-30.txt')
})

// --- the downloaded file -------------------------------------------------- //

import { PREPARED_BY, longDate, outputDocument } from './outputFile.ts'
import type { Citation } from '../types/api.ts'

const law: Citation = {
  id: 'L4', source: 'law', reference: 'VAT Act 1994, Sch. 8, Group 1, excepted item 2',
  url: 'https://www.legislation.gov.uk/ukpga/1994/23/schedule/8', publisher: 'legislation.gov.uk',
}
const guidance: Citation = { id: 'L6', source: 'law', reference: 'HMRC VAT Food manual, VFOOD6240', url: null, publisher: 'gov.uk' }
const doc: Citation = { id: 'D1', source: 'documents', filename: 'client_guide.pdf', page_number: 4 }

const briefing = {
  title: 'Executive Briefing',
  created_at: '2026-11-30T21:38:27',
  sources: 'both',
  content: 'Chocolate biscuits are standard-rated [L4]. HMRC agrees [L6][L4]. The guide says so [D1].',
  citations: [law, guidance, doc],
}

test('citations use the app numbering, never the internal ids', () => {
  const out = outputDocument(briefing)
  assert.match(out, /standard-rated \[1\]\. HMRC agrees \[2\]\[1\]\. The guide says so \[3\]\./)
  assert.doesNotMatch(out, /\[[LD]\d+\]/)
})

test('header: title, date, sources searched, prepared by', () => {
  const head = outputDocument(briefing).split('\n').slice(0, 4)
  assert.deepEqual(head, [
    'Executive Briefing',
    'Date: 30 November 2026',
    'Sources searched: UK tax law library and your documents',
    PREPARED_BY,
  ])
  assert.equal(PREPARED_BY, 'Prepared by LilyAI for professional review')
})

test('ends with a Sources section: reference and URL, or filename and page', () => {
  const sources = outputDocument(briefing).split('Sources\n\n')[1]
  assert.equal(sources, [
    '[1] VAT Act 1994, Sch. 8, Group 1, excepted item 2',
    '    https://www.legislation.gov.uk/ukpga/1994/23/schedule/8',
    '[2] HMRC VAT Food manual, VFOOD6240 (gov.uk)',
    '[3] client_guide.pdf, page 4',
    '',
  ].join('\n'))
})

test('older outputs: [Document: ...] marks numbered, unmatched marks dropped, sources not recorded', () => {
  const out = outputDocument({
    title: 'Contract Risk Report', created_at: null, sources: null,
    content: 'Term is 5 years [Document: lease.pdf, Page: 2, Chunk: 7]. Unknown [L9].',
    citations: [{ filename: 'lease.pdf', page_number: 2, chunk_index: 7, document_status: 'deleted' }],
  })
  assert.match(out, /Term is 5 years \[1\]\. Unknown\./)
  assert.match(out, /Date: Not recorded\nSources searched: Not recorded/)
  assert.match(out, /\[1\] lease\.pdf, page 2 \(document deleted\)/)
})

test('no citations: no Sources section', () => {
  const out = outputDocument({ ...briefing, content: 'Nothing cited.', citations: [] })
  assert.doesNotMatch(out, /\nSources\n/)
})

test('long date', () => {
  assert.equal(longDate('2026-01-05'), '5 January 2026')
})
