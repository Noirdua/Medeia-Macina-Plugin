import test from 'node:test'
import assert from 'node:assert/strict'
import { HANDLES, MIN_REGION_SIZE, rect, drawRegion, moveRegion, resizeRegion, fitRegion, enlargeDrawnRegion } from '../foliate/web/foliate/clip-region.js'

const bounds = rect(10, 50, 310, 550)
const initial = rect(80, 150, 220, 350)

function inside(r) {
  assert.ok(r.left >= bounds.left && r.top >= bounds.top, JSON.stringify(r))
  assert.ok(r.right <= bounds.right && r.bottom <= bounds.bottom, JSON.stringify(r))
  assert.ok(r.width >= MIN_REGION_SIZE && r.height >= MIN_REGION_SIZE, JSON.stringify(r))
  assert.equal(r.width, r.right - r.left)
  assert.equal(r.height, r.bottom - r.top)
}

test('draws in any direction and clamps to the page', () => {
  assert.deepEqual(drawRegion({ x: 220, y: 350 }, { x: 80, y: 150 }, bounds), initial)
  assert.deepEqual(drawRegion({ x: -100, y: -100 }, { x: 900, y: 900 }, bounds), bounds)
})

test('moving preserves size and stays within the page', () => {
  assert.deepEqual(moveRegion(initial, 20, -30, bounds), rect(100, 120, 240, 320))
  assert.deepEqual(moveRegion(initial, -1000, -1000, bounds), rect(10, 50, 150, 250))
  assert.deepEqual(moveRegion(initial, 1000, 1000, bounds), rect(170, 350, 310, 550))
})

test('eight handles resize independently and respect limits', () => {
  assert.equal(new Set(HANDLES).size, 8)
  for (const h of HANDLES) {
    for (const delta of [-1000, -10, 10, 1000]) {
      const r = resizeRegion(initial, h, delta, delta, bounds)
      inside(r)
      if (!h.includes('w')) assert.equal(r.left, initial.left)
      if (!h.includes('e')) assert.equal(r.right, initial.right)
      if (!h.includes('n')) assert.equal(r.top, initial.top)
      if (!h.includes('s')) assert.equal(r.bottom, initial.bottom)
    }
  }
  assert.deepEqual(resizeRegion(initial, 'se', 30, 40, bounds), rect(80, 150, 250, 390))
  assert.deepEqual(resizeRegion(initial, 'nw', -20, -30, bounds), rect(60, 120, 220, 350))
})

test('small selections grow to the minimum size and fit smaller screens', () => {
  const small = resizeRegion(initial, 'w', 1000, 0, bounds)
  assert.equal(small.width, MIN_REGION_SIZE)
  assert.equal(small.right, initial.right)
  const corner = enlargeDrawnRegion(rect(300, 540, 310, 550), { x: 310, y: 550 }, { x: 300, y: 540 }, bounds)
  inside(corner)
  assert.equal(corner.right, 310)
  const tiny = rect(0, 0, 30, 20)
  assert.deepEqual(fitRegion(initial, tiny), tiny)
})
