import test from 'node:test'
import assert from 'node:assert/strict'
import { calculatePopoverPosition } from '../foliate/web/foliate/reader-popovers.js'

test('left-side settings button opens the popover to the right', () => {
  const p = calculatePopoverPosition({ left: 44, right: 74, top: 6, bottom: 40 },
    { width: 330, height: 415 }, { width: 1280, height: 800 })
  assert.equal(p.left, 44)
  assert.equal(p.top, 44)
  assert.equal(p.direction, 'right')
  assert.equal(p.maxHeight, 748)
})

test('right-side button flips the popover to the left', () => {
  const p = calculatePopoverPosition({ left: 1200, right: 1230, top: 6, bottom: 40 },
    { width: 330, height: 415 }, { width: 1280, height: 800 })
  assert.equal(p.direction, 'left')
  assert.equal(p.left, 900)
})

test('popovers remain within every viewport edge', () => {
  for (const width of [320, 390, 800, 1024, 1280, 1920]) {
    for (const x of [-20, 0, 8, width / 2 - 10, width / 2 + 10, width - 30, width + 10]) {
      for (const y of [0, 100, 380]) {
        const viewport = { width, height: 400 }
        const size = { width: 330, height: 500 }
        const p = calculatePopoverPosition({ left: x, right: x + 30, top: y, bottom: y + 30 }, size, viewport)
        assert.ok(p.left >= 8, JSON.stringify({ width, x, y, p }))
        assert.ok(p.left + Math.min(size.width, width - 16) <= width - 8 + .001)
        assert.ok(p.top >= 8)
        assert.ok(p.top + Math.min(size.height, p.maxHeight) <= viewport.height - 8 + .001,
          JSON.stringify({ width, x, y, p }))
      }
    }
  }
})

test('popover opens upward when the button is near the bottom', () => {
  const p = calculatePopoverPosition({ left: 20, right: 50, top: 700, bottom: 730 },
    { width: 200, height: 300 }, { width: 1024, height: 768 })
  assert.equal(p.top, 396)
})
