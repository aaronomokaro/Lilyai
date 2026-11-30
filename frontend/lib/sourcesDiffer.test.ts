import { test } from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'

import { CONFLICT_SENTENCE, sourcesDiffer } from './sourcesDiffer.ts'

test('matches the backend sentence exactly', () => {
  const py = readFileSync(new URL('../../backend/app/services/answer_sources.py', import.meta.url), 'utf8')
  assert.ok(py.includes(`CONFLICT_SENTENCE = "${CONFLICT_SENTENCE}"`))
})

test('detects the sentence anywhere, across line breaks and case', () => {
  assert.ok(sourcesDiffer(`${CONFLICT_SENTENCE} Your guide says £85,000 [D1].`))
  assert.ok(sourcesDiffer('The law says X [L1].\n\nThe sources differ\non this point. ...'))
})

test('ordinary answers are not flagged', () => {
  assert.equal(sourcesDiffer('The threshold is £90,000 [L1].'), false)
  assert.equal(sourcesDiffer(''), false)
  assert.equal(sourcesDiffer(undefined), false)
})
