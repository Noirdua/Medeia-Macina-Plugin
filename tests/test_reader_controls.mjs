import test from 'node:test'
import assert from 'node:assert/strict'
import fs from 'node:fs'
import {
  DEFAULTS, HIDE_DELAY, ReaderControls, normalizeSetting, modeEnabled,
  mapPoint, tapAction, isQuickTap,
} from '../foliate/web/foliate/reader-controls.js'

const root = new URL('../foliate/web/', import.meta.url)
const read = name => fs.readFileSync(new URL(name, root), 'utf8')

test('defaults keep automatic layout and enable controls on mobile only', () => {
  assert.equal(DEFAULTS.page_layout, 'auto')
  assert.equal(DEFAULTS.auto_hide, 'mobile')
  assert.equal(DEFAULTS.tap_zones, 'mobile')
  assert.equal(DEFAULTS.cover_alone, 'on')
  assert.equal(HIDE_DELAY, 3000)
  assert.equal(normalizeSetting('page_layout', 'invalid'), 'auto')
  assert.equal(normalizeSetting('page_layout', 'spread'), 'spread')
  assert.equal(modeEnabled('mobile', true), true)
  assert.equal(modeEnabled('mobile', false), false)
  assert.equal(modeEnabled('on', false), true)
  assert.equal(modeEnabled('off', true), false)
})

test('tap zones use 30/40/30 areas and reverse for RTL', () => {
  const rect = { left: 10, width: 400 }
  assert.equal(tapAction(10 + 119, rect), 'prev')
  assert.equal(tapAction(10 + 120, rect), 'toggle')
  assert.equal(tapAction(10 + 280, rect), 'toggle')
  assert.equal(tapAction(10 + 281, rect), 'next')
  assert.equal(tapAction(20, rect, { rtl: true }), 'next')
  assert.equal(tapAction(400, rect, { rtl: true }), 'prev')
  assert.equal(tapAction(210, rect, { rtl: true }), 'toggle')
  assert.equal(tapAction(20, rect, { bothForward: true }), 'next')
  assert.equal(tapAction(20, rect, { tapZones: false }), 'toggle')
})

test('iframe coordinates account for offset and scaling', () => {
  const outer = {}
  const frame = {
    ownerDocument: outer, offsetWidth: 800, offsetHeight: 600,
    getBoundingClientRect: () => ({ left: -300, top: 40, width: 400, height: 300 }),
  }
  const inner = { defaultView: { frameElement: frame } }
  assert.deepEqual(mapPoint(inner, { clientX: 1000, clientY: 200 }, outer), { x: 200, y: 140 })
  assert.deepEqual(mapPoint(outer, { clientX: 12, clientY: 34 }, outer), { x: 12, y: 34 })
})

test('only quick taps without significant movement count', () => {
  const start = { x: 100, y: 100, time: 1000 }
  assert.equal(isQuickTap(start, { x: 104, y: 103, time: 1200 }), true)
  assert.equal(isQuickTap(start, { x: 100, y: 100, time: 1300 }), false)
  assert.equal(isQuickTap(start, { x: 110, y: 100, time: 1100 }), false)
  assert.equal(isQuickTap({ ...start, cancelled: true }, { x: 100, y: 100, time: 1100 }), false)
})

function controller(overrides = {}) {
  const c = Object.create(ReaderControls.prototype)
  Object.assign(c, {
    settings: { ...DEFAULTS },
    mobileMedia: { matches: true },
    narrowMedia: { matches: false },
    hidden: false, timer: null, pointers: new Set(),
    lastActivity: 0,
    clearTimer() { if (this.timer) clearTimeout(this.timer); this.timer = null },
  }, overrides)
  return c
}

test('active panels, selections and clip regions prevent hiding', () => {
  let hiddenCalls = 0
  let blocked = true
  const c = controller({
    isBlocked: () => blocked,
    setHidden(value) { this.hidden = value; if (value) hiddenCalls++ },
  })
  assert.equal(c.hide(), false)
  assert.equal(hiddenCalls, 0)
  blocked = false
  assert.equal(c.hide(), true)
  assert.equal(c.hidden, true)
  c.settings.auto_hide = 'off'
  let shown = 0
  c.show = () => { shown++; c.hidden = false }
  assert.equal(c.hide(), false)
  assert.equal(shown, 1)
})

test('taps never turn pages when blocked, and zoomed pages stay steady', () => {
  const calls = []
  const renderer = { isPannable: false }
  const c = controller({
    reader: { pdfZoomMode: 'fit' },
    view: {
      isFixedLayout: true, book: { dir: 'ltr' }, renderer,
      lastLocation: { cfi: 'a' },
      getBoundingClientRect: () => ({ left: 0, width: 390 }),
      next() { calls.push('next'); return Promise.resolve() },
      prev() { calls.push('prev'); return Promise.resolve() },
    },
    isBlocked: () => false,
    dismissPanels() { calls.push('dismiss') },
    releaseLayout() {},
    pageTurned() { calls.push('turned') },
    hide() {},
    toggle() { calls.push('toggle') },
  })
  globalThis.window ??= { visualViewport: { scale: 1 } }
  c.finishTap({ x: 370, blocked: true })
  c.finishTap({ x: 195 })
  c.finishTap({ x: 370 })
  c.finishTap({ x: 20 })
  c.view.book.dir = 'rtl'
  c.finishTap({ x: 20 })
  renderer.isPannable = true
  c.reader.pdfZoomMode = 'custom'
  c.finishTap({ x: 370 })
  assert.deepEqual(calls, [
    'dismiss', 'toggle', 'turned', 'next', 'turned', 'prev', 'turned', 'next', 'toggle',
  ])
})

test('multiple pointers cancel a tap', () => {
  const c = controller({
    hidden: true,
    highlightAt: () => false,
    isBlocked: () => false,
    view: { lastLocation: { cfi: 'a' } },
    consumeTap() { this.consumed = true },
  })
  const doc = globalThis.document = {}
  const event = (id, primary) => ({
    pointerId: id, isPrimary: primary, pointerType: 'touch',
    clientX: 20, clientY: 20, composedPath: () => [], target: null,
  })
  c.down(event(1, true), doc)
  assert.ok(c.gesture)
  c.down(event(2, false), doc)
  assert.equal(c.gesture.cancelled, true)
  assert.equal(c.gesture.multi, true)
  assert.equal(c.consumed, true)
})

test('reader integrates layout, persistence and safe areas', () => {
  const reader = read('ebook-reader.js')
  const html = read('reader.html')
  const paginator = read('foliate/paginator.js')
  const fixed = read('foliate/fixed-layout.js')
  assert.match(reader, /new ReaderControls\(this, readerSettings/)
  assert.match(reader, /saveReaderPref\(key, value\)/)
  assert.match(paginator, /setPageLayout\(layout\)/)
  assert.match(fixed, /setPageLayout\(layout, coverAlone = true\)/)
  assert.match(html, /viewport-fit=cover/)
  assert.match(html, /env\(safe-area-inset-top/)
  assert.match(html, /env\(safe-area-inset-bottom/)
  assert.match(html, /body\.reader-controls-hidden \.toolbar/)
})

test("narrow reader settings give dropdowns a full grid column", () => {
  const html = read("reader.html")
  assert.match(html, /.reader-view-row { display: grid/)
  assert.doesNotMatch(html, /.reader-view-row select {[^}]*width: 48%/)
})
