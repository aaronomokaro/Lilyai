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
