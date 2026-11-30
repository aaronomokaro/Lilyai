import { test } from 'node:test'
import assert from 'node:assert/strict'

import { CLOSE_DELAY_MS, PopoverController, type PopoverState, type Timers } from './citationPopover.ts'

// A manual clock: timers fire only when the test advances time.
function fakeTimers() {
  let now = 0
  let next = 1
  const pending = new Map<number, { at: number; fn: () => void }>()
  const timers: Timers = {
    set: (fn, ms) => { const id = next++; pending.set(id, { at: now + ms, fn }); return id },
    clear: id => { pending.delete(id as number) },
  }
  function advance(ms: number) {
    now += ms
    for (const [id, t] of [...pending].sort((a, b) => a[1].at - b[1].at)) {
      if (t.at <= now) { pending.delete(id); t.fn() }
    }
  }
  return { timers, advance, pendingCount: () => pending.size }
}

function setup() {
  const clock = fakeTimers()
  const changes: PopoverState[] = []
  const c = new PopoverController(s => changes.push(s), clock.timers)
  return { c, clock, changes }
}

test('the close delay is about 300 ms', () => {
  assert.equal(CLOSE_DELAY_MS, 300)
})

test('hover opens; leaving closes only after the delay', () => {
  const { c, clock } = setup()
  c.enter()
  assert.equal(c.state.open, true)
  c.leave()
  clock.advance(CLOSE_DELAY_MS - 1)
  assert.equal(c.state.open, true, 'still open just before the delay')
  clock.advance(1)
  assert.equal(c.state.open, false)
})

test('moving from the number onto the preview keeps it open', () => {
  const { c, clock } = setup()
  c.enter()        // over the number
  c.leave()        // crossing the gap
  clock.advance(150)
  c.enter()        // over the preview
  clock.advance(1000)
  assert.equal(c.state.open, true)
  assert.equal(clock.pendingCount(), 0)
})

test('clicking the number pins it: leaving does not close it', () => {
  const { c, clock } = setup()
  c.enter()
  c.toggle()
  assert.deepEqual(c.state, { open: true, pinned: true })
  c.leave()
  clock.advance(5000)
  assert.equal(c.state.open, true)
})

test('clicking the number again unpins and closes', () => {
  const { c } = setup()
  c.toggle()
  c.toggle()
  assert.deepEqual(c.state, { open: false, pinned: false })
})

test('a click outside closes a pinned preview', () => {
  const { c } = setup()
  c.toggle()
  c.dismiss()
  assert.deepEqual(c.state, { open: false, pinned: false })
})

test('keyboard: focus opens, Escape closes at once', () => {
  const { c, clock } = setup()
  c.enter()                // focus
  assert.equal(c.state.open, true)
  c.dismiss()              // Escape
  assert.equal(c.state.open, false)
  assert.equal(clock.pendingCount(), 0)
})

test('tabbing from the number to the link inside keeps it open', () => {
  const { c, clock } = setup()
  c.enter()   // focus on the number
  c.leave()   // focus leaves the number...
  c.enter()   // ...and lands on the link in the preview
  clock.advance(1000)
  assert.equal(c.state.open, true)
})

test('Escape cancels a pending close and a later timer does nothing', () => {
  const { c, clock, changes } = setup()
  c.enter()
  c.leave()
  c.dismiss()
  const count = changes.length
  clock.advance(1000)
  assert.equal(changes.length, count)
})

test('dispose drops a pending close (no update after unmount)', () => {
  const { c, clock, changes } = setup()
  c.enter()
  c.leave()
  c.dispose()
  const count = changes.length
  clock.advance(1000)
  assert.equal(changes.length, count)
  assert.equal(c.state.open, true)
})

test('only real changes are reported', () => {
  const { c, changes } = setup()
  c.enter()
  c.enter()
  c.leave()   // schedules, doesn't change yet
  c.dismiss()
  c.dismiss()
  assert.deepEqual(changes, [{ open: true, pinned: false }, { open: false, pinned: false }])
})
