import test from 'node:test'
import assert from 'node:assert/strict'
import { clipDetailsUrl, openClipDetails, rememberGuiUrl } from '../foliate/web/foliate/gui-link.js'

const hash = 'b'.repeat(64)
const storage = () => {
  const m = new Map()
  return { getItem: k => m.has(k) ? m.get(k) : null, setItem: (k, v) => m.set(k, String(v)) }
}
function win(base, params = {}, extra = {}) {
  const url = new URL(base + '/reader.html')
  for (const [k, v] of Object.entries(params)) url.searchParams.set(k, v)
  const w = {
    location: { origin: url.origin, search: url.search, href: url.href, assigned: '', assign(v) { this.assigned = v } },
    document: { referrer: '' },
    sessionStorage: storage(),
    localStorage: storage(),
    opener: null,
    ...extra,
  }
  w.parent = extra.parent || w
  w.top = w.parent
  return w
}

test('Open details uses the GUI passed by the GUI, including LAN and Tailscale hosts', () => {
  for (const host of ['localhost', '192.168.1.20', 'desktop.tail1234.ts.net']) {
    const api = 'http://' + host + ':8765'
    const gui = 'http://' + host + ':5174/'
    const w = win(api, { gui })
    assert.equal(clipDetailsUrl(w, hash, { origin: api, instance: 'rpi' }), gui + '?details=' + hash + '&instance=rpi')
  }
})

test('supports GUI subpaths and a GUI served on the API origin', () => {
  const w = win('https://example.com', { gui: 'https://example.com/medeia/' })
  assert.equal(clipDetailsUrl(w, hash), 'https://example.com/medeia/?details=' + hash)
  const root = win('http://localhost:8765', { gui: 'http://localhost:8765/' })
  assert.equal(clipDetailsUrl(root, hash), 'http://localhost:8765/?details=' + hash)
})

test('falls back to referrer, then opener, without using the API or unsafe URLs', () => {
  const api = 'http://localhost:8765'
  const a = win(api, {}, { document: { referrer: 'http://localhost:5174/?token=secret' } })
  assert.equal(clipDetailsUrl(a, hash), 'http://localhost:5174/?details=' + hash)

  const b = win(api, {}, {
    document: { referrer: api + '/reader.html' },
    opener: { closed: false, location: { href: 'http://localhost:6000/' } },
  })
  assert.equal(clipDetailsUrl(b, hash), 'http://localhost:6000/?details=' + hash)

  const blocked = { closed: false, get location() { throw new Error('cross-origin') } }
  const c = win(api, { gui: 'javascript:alert(1)' }, { opener: blocked })
  assert.equal(clipDetailsUrl(c, hash, { instance: 'my rpi' }), api + '/?details=' + hash + '&instance=my+rpi')
})

test('remembers the GUI across reloads and opens details in the same tab', () => {
  const api = 'http://192.168.1.20:8765'
  const first = win(api, { gui: 'http://192.168.1.20:5174/', token: 'secret' })
  rememberGuiUrl(first)
  const reloaded = win(api, {}, { sessionStorage: first.sessionStorage, localStorage: first.localStorage })
  const url = openClipDetails(reloaded, hash)
  assert.equal(url, 'http://192.168.1.20:5174/?details=' + hash)
  assert.equal(reloaded.location.assigned, url)
  assert.ok(!url.includes('secret'))

  const unavailable = { getItem() { throw new Error('denied') }, setItem() { throw new Error('denied') } }
  const privateWin = win(api, { gui: 'http://192.168.1.20:5174/' }, { sessionStorage: unavailable, localStorage: unavailable })
  assert.equal(clipDetailsUrl(privateWin, hash), 'http://192.168.1.20:5174/?details=' + hash)
})
