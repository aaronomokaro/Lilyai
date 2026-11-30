import { test } from 'node:test'
import assert from 'node:assert/strict'

import { DOCS_LOAD_ERROR, NO_DOCUMENTS_HINT, sourceAvailability } from './sourcePicker.ts'

test('failed load shows an error, not the upload hint', () => {
  const a = sourceAvailability('error', 0)
  assert.equal(a.hint, DOCS_LOAD_ERROR)
  assert.equal(a.isError, true)
  assert.notEqual(a.hint, NO_DOCUMENTS_HINT)
  assert.equal(a.documentsSelectable, false)
})

test('loaded with no ready documents shows the upload hint', () => {
  assert.deepEqual(sourceAvailability('loaded', 0), {
    documentsSelectable: false,
    hint: NO_DOCUMENTS_HINT,
    isError: false,
  })
})

test('loaded with ready documents makes documents selectable, no hint', () => {
  assert.deepEqual(sourceAvailability('loaded', 1), {
    documentsSelectable: true,
    hint: null,
    isError: false,
  })
})

test('still loading shows nothing yet', () => {
  assert.deepEqual(sourceAvailability('loading', 0), {
    documentsSelectable: false,
    hint: null,
    isError: false,
  })
})
