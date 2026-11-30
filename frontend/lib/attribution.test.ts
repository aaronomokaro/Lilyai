import { test } from 'node:test'
import assert from 'node:assert/strict'

import { flaggedSentence, groupFlags, type AttributionFlag } from './attribution.ts'

const numberOf = (id: string) => ({ L1: 1, L3: 2, D1: 3 } as Record<string, number>)[id] ?? -1

test('ids in the flagged sentence use the app numbering', () => {
  assert.equal(
    flaggedSentence('HMRC confirmed in tribunal proceedings that it is a cake [L3].', ['L3'], numberOf),
    'HMRC confirmed in tribunal proceedings that it is a cake [2].',
  )
  assert.equal(flaggedSentence('A [L1, D1] and [L9].', [], numberOf), 'A [1][3] and .')
})

test('long sentences are shortened', () => {
  const s = flaggedSentence('x'.repeat(400), [], numberOf)
  assert.equal(s.length, 220)
  assert.ok(s.endsWith('…'))
})

test('one entry per sentence, each reason once', () => {
  const f = (sentence: string, message: string): AttributionFlag => ({ sentence, message, reason: 'r', cited: ['L1'] })
  assert.deepEqual(groupFlags([f('A.', 'm1'), f('A.', 'm2'), f('A.', 'm1'), f('B.', 'm1')]), [
    { sentence: 'A.', cited: ['L1'], messages: ['m1', 'm2'] },
    { sentence: 'B.', cited: ['L1'], messages: ['m1'] },
  ])
  assert.deepEqual(groupFlags(undefined), [])
})
