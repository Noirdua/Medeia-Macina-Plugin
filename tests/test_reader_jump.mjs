import test from 'node:test'
import assert from 'node:assert/strict'
import fs from 'node:fs'
import { cfiIndex, explicitTarget, jumpCandidates, openExplicitTarget } from '../foliate/web/foliate/reader-jump.js'

function fakeView({ pdf = false, count = 230, fail = false } = {}) {
  const view = {
    book: { format: pdf ? 'pdf' : 'epub', sections: Array.from({ length: count }, (_, i) => ({ id: i })), resolveHref: href => ({ index: Number(href) }) },
    lastLocation: { cfi: 'epubcfi(/6/2)', section: { current: 0 }, fraction: 0 },
    calls: [],
    resolveNavigation(target) {
      if (typeof target === 'number') return { index: target }
      if (typeof target === 'object') {
        const index = Math.min(count - 1, Math.floor(target.fraction * count))
        return { index, anchor: 0 }
      }
      const index = cfiIndex(target)
      if (index === null) return view.book.resolveHref(target)
      return { index }
    },
    renderer: {
      async goTo({ index }) {
        view.calls.push(index)
        if (fail && view.calls.length === 1) return
        view.lastLocation = { cfi: 'x', section: { current: index } }
      },
      getContents() { return [] },
    },
  }
  return view
}

test('PDF bookmark CFI resolves to its page', async () => {
  const entry = { location: 'epubcfi(/6/186)', label: 'Page 93', page: 93, fraction: 0.40, kind: 'pdf' }
  assert.equal(cfiIndex(entry.location), 92)
  const q = new URLSearchParams({ goto: entry.location })
  const target = explicitTarget('?' + q, { bookmarks: [entry] })
  assert.deepEqual(target, { location: entry.location, page: '93', fraction: 0.4, kind: 'pdf', label: 'Page 93' })
  const view = fakeView({ pdf: true, fail: true })
  const ui = { reader: { view }, waitForFirstRelocate: async () => {} }
  const got = await openExplicitTarget(ui, target)
  assert.equal(got.index, 92)
  assert.deepEqual(view.calls, [92, 92])
  assert.equal(view.lastLocation.section.current, 92)
})

test('PDF falls back to page and then fraction', async () => {
  const view = fakeView({ pdf: true, count: 100 })
  let c = await jumpCandidates(view, { location: 'epubcfi(/6/9999)', page: '41', fraction: 0.4 })
  assert.equal(c[0].index, 40)
  assert.equal(c[0].source, 'page')
  assert.deepEqual(c.map(x => x.source), ['page'])
  c = await jumpCandidates(view, { location: 'start', page: '', fraction: 0.25 })
  assert.equal(c[0].index, 25)
  assert.equal(c[0].source, 'fraction')
})

test('EPUB uses the CFI and does not treat printed pages as sections', async () => {
  const view = fakeView({ count: 5 })
  const c = await jumpCandidates(view, { location: 'epubcfi(/6/6!/4,/2,/8)', page: '5', fraction: 0.8 })
  assert.equal(c[0].index, 2)
  assert.deepEqual(c.map(x => x.source), ['location', 'chapter', 'fraction'])
  assert.equal(c[2].index, 4)
})

test('normal reading has no explicit target; fallback-only links work', () => {
  assert.equal(explicitTarget('?filename=book.pdf'), null)
  assert.equal(explicitTarget('?goto_page=7&goto_kind=pdf').page, '7')
  assert.equal(explicitTarget('?goto_fraction=0').fraction, 0)
})

test('reader gives an explicit target priority and holds the saved position until user input', () => {
  const js = fs.readFileSync(new URL('../foliate/web/ebook-reader.js', import.meta.url), 'utf8')
  const start = js.indexOf('async startNormal()')
  const body = js.slice(start, js.indexOf('waitForFirstRelocate(timeout', start))
  assert.ok(body.indexOf('if (target)') < body.indexOf('const position = this.store.state.position'))
  assert.match(body, /openExplicitTarget\(this, target\)/)
  assert.match(js, /if \(!this\.ready \|\| this\.resuming \|\| this\.resumePending \|\| this\.explicitHold\) return/)
  assert.match(js, /if \(this\.initialOpening\)/)
})
