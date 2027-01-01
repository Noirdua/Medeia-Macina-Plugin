// Reader bookmarks: pure helpers for the bookmarks state stored in the Hydrus
// note "bookmarks" (or in this browser when Hydrus is not available).
//
// State shape (version 1):
//   { version: 1, bookmarks: [{id, location, label, page?, fraction?, created, updated}],
//     deleted: {id: isoTime}, position: {location, label, fraction?, updated} | null }

export const BOOKMARKS_VERSION = 1
export const NOTE_NAME = 'bookmarks'

export const emptyState = () => ({ version: BOOKMARKS_VERSION, bookmarks: [], deleted: {}, position: null })

const text = (value, limit) => String(value ?? '').trim().slice(0, limit)

export const timeKey = value => {
    const parsed = Date.parse(String(value ?? ''))
    return Number.isFinite(parsed) ? parsed : 0
}

export const nowIso = (date = new Date()) => date.toISOString().replace(/\.\d{3}Z$/, 'Z')

const fraction = value => {
    const number = Number(value)
    if (value === null || value === undefined || value === '' || !Number.isFinite(number)) return undefined
    return Math.round(Math.max(0, Math.min(1, number)) * 1e6) / 1e6
}

export function normalizeBookmark(raw) {
    if (!raw || typeof raw !== 'object') return null
    const id = text(raw.id, 80)
    const location = text(raw.location, 4000)
    if (!id || !location) return null
    const item = {
        id,
        location,
        label: text(raw.label, 300),
        created: text(raw.created, 40),
        updated: text(raw.updated, 40) || text(raw.created, 40),
    }
    if (typeof raw.page === 'number' && Number.isFinite(raw.page)) item.page = Math.trunc(raw.page)
    else if (typeof raw.page === 'string' && raw.page.trim()) item.page = raw.page.trim().slice(0, 40)
    const frac = fraction(raw.fraction)
    if (frac !== undefined) item.fraction = frac
    if (typeof raw.kind === 'string' && raw.kind.trim()) item.kind = raw.kind.trim().slice(0, 20)
    return item
}

export function normalizePosition(raw) {
    if (!raw || typeof raw !== 'object') return null
    const location = text(raw.location, 4000)
    if (!location) return null
    const item = { location, label: text(raw.label, 300), updated: text(raw.updated, 40) }
    const frac = fraction(raw.fraction)
    if (frac !== undefined) item.fraction = frac
    return item
}

export function normalizeState(raw) {
    const state = emptyState()
    if (!raw || typeof raw !== 'object') return state
    const seen = new Set()
    for (const entry of Array.isArray(raw.bookmarks) ? raw.bookmarks : []) {
        const item = normalizeBookmark(entry)
        if (!item || seen.has(item.id)) continue
        seen.add(item.id)
        state.bookmarks.push(item)
        if (state.bookmarks.length >= 2000) break
    }
    if (raw.deleted && typeof raw.deleted === 'object' && !Array.isArray(raw.deleted)) {
        for (const [key, value] of Object.entries(raw.deleted)) {
            const id = text(key, 80)
            if (id) state.deleted[id] = text(value, 40)
        }
    }
    state.position = normalizePosition(raw.position)
    return state
}

// Parse a note body. Returns null when the note is not reader bookmark JSON.
export function parseNote(body) {
    const value = String(body ?? '').trim()
    if (!value) return emptyState()
    let data
    try { data = JSON.parse(value) } catch { return null }
    if (!data || typeof data !== 'object' || Array.isArray(data)) return null
    if (data.bookmarks !== undefined && !Array.isArray(data.bookmarks)) return null
    return normalizeState(data)
}

// Merge two states: newest update wins per bookmark id and per tombstone.
export function mergeStates(a, b) {
    const left = normalizeState(a)
    const right = normalizeState(b)
    const deleted = { ...left.deleted }
    for (const [id, when] of Object.entries(right.deleted)) {
        if (!(id in deleted) || timeKey(when) >= timeKey(deleted[id])) deleted[id] = when
    }
    const items = new Map()
    for (const entry of [...left.bookmarks, ...right.bookmarks]) {
        const current = items.get(entry.id)
        if (!current || timeKey(entry.updated) >= timeKey(current.updated)) items.set(entry.id, entry)
    }
    const kept = []
    for (const [id, entry] of items) {
        if (id in deleted && timeKey(deleted[id]) >= timeKey(entry.updated)) continue
        kept.push(entry)
    }
    kept.sort((x, y) => (timeKey(x.created) - timeKey(y.created)) || (x.id < y.id ? -1 : x.id > y.id ? 1 : 0))
    const tombs = {}
    for (const [id, when] of Object.entries(deleted)) {
        const entry = items.get(id)
        if (!entry || timeKey(when) >= timeKey(entry.updated)) tombs[id] = when
    }
    let position = left.position
    if (right.position && (!position || timeKey(right.position.updated) >= timeKey(position.updated))) position = right.position
    return { version: BOOKMARKS_VERSION, bookmarks: kept.slice(0, 2000), deleted: tombs, position }
}

export function newId() {
    try {
        if (globalThis.crypto?.randomUUID) return globalThis.crypto.randomUUID()
    } catch {}
    return 'b' + Date.now().toString(36) + Math.random().toString(36).slice(2, 10)
}

export function addBookmark(state, { location, label = '', page, fraction: frac, kind }, now = nowIso()) {
    const next = normalizeState(state)
    const item = normalizeBookmark({ id: newId(), location, label, page, fraction: frac, kind, created: now, updated: now })
    if (!item) return next
    next.bookmarks.push(item)
    delete next.deleted[item.id]
    return next
}

export function removeBookmark(state, id, now = nowIso()) {
    const next = normalizeState(state)
    next.bookmarks = next.bookmarks.filter(item => item.id !== id)
    next.deleted[id] = now
    return next
}

export function renameBookmark(state, id, label, now = nowIso()) {
    const next = normalizeState(state)
    next.bookmarks = next.bookmarks.map(item => item.id === id ? { ...item, label: text(label, 300), updated: now } : item)
    return next
}

export function setPosition(state, position, now = nowIso()) {
    const next = normalizeState(state)
    const item = normalizePosition({ ...position, updated: now })
    if (item) next.position = item
    return next
}

// Find the bookmark at the current location, if any.
export function bookmarkAt(state, location) {
    const target = String(location ?? '').trim()
    if (!target) return null
    return normalizeState(state).bookmarks.find(item => item.location === target) || null
}

const squash = value => String(value || '').replace(/\s+/g, ' ').trim()

export function defaultLabel({ chapter = '', page = '', snippet = '', percent = '' } = {}) {
    const chapterText = squash(chapter)
    const pageText = squash(page)
    const head = chapterText || pageText || squash(percent)
    let body = squash(snippet)
    // Drop a leading chapter/page heading (sometimes repeated) so the label
    // reads "Chapter 2 — Chapter 2, paragraph 1 ..." only once, or just the text.
    const norm = value => value.toLowerCase().replace(/[^\p{L}\p{N}]+/gu, '')
    for (const prefix of [chapterText, pageText]) {
        if (!prefix) continue
        const want = norm(prefix)
        if (!want) continue
        for (let guard = 0; guard < 3; guard++) {
            // Find the shortest leading slice of body whose normalized form equals the prefix.
            let cut = -1
            for (let i = 1; i <= Math.min(body.length, prefix.length * 3 + 8); i++) {
                const piece = norm(body.slice(0, i))
                if (piece === want) { cut = i; break }
                if (piece.length > want.length) break
            }
            if (cut < 0) break
            const rest = body.slice(cut)
            // Only a whole heading counts: the next character must not continue a word.
            if (/^[\p{L}\p{N}]/u.test(rest) && !norm(rest).startsWith(want)) break
            body = rest.replace(/^[\s:;.\-]+/, '').trim()
        }
    }
    if (body.length > 80) body = body.slice(0, 79).trimEnd() + '…'
    if (head && body && norm(head) === norm(body)) return head.slice(0, 300)
    // Keep the snippet's own punctuation, e.g. "Chapter 2, paragraph 1 …".
    if (head && body) return (head + (/^[,.;:!?)]/.test(body) ? '' : ' — ') + body).slice(0, 300)
    return (head || body || 'Bookmark').slice(0, 300)
}

// Work out which Hydrus file (if any) the reader is showing, from the reader URL.
export function bookIdentity(search, base = 'http://localhost/') {
    const params = new URLSearchParams(search || '')
    let hash = String(params.get('hash') || '').trim().toLowerCase()
    let instance = String(params.get('instance') || '').trim()
    const src = params.get('src') || params.get('url') || ''
    let srcUrl = null
    try { srcUrl = src ? new URL(src, base) : null } catch {}
    if (srcUrl) {
        if (!hash) hash = String(srcUrl.searchParams.get('hash') || '').trim().toLowerCase()
        if (!instance) instance = String(srcUrl.searchParams.get('instance') || '').trim()
    }
    const token = srcUrl ? String(srcUrl.searchParams.get('token') || '') : String(params.get('token') || '')
    const origin = srcUrl ? srcUrl.origin : ''
    let key = ''
    if (/^[0-9a-f]{64}$/.test(hash)) key = 'hydrus:' + (instance || '') + ':' + hash
    else if (srcUrl) {
        const copy = new URL(srcUrl.href)
        copy.searchParams.delete('token')
        key = 'src:' + copy.pathname + '?' + copy.searchParams.toString() + '|' + (params.get('filename') || '')
    } else key = 'local:' + (params.get('filename') || 'book')
    return { hash: /^[0-9a-f]{64}$/.test(hash) ? hash : '', instance, token, origin, key }
}

export const localStorageKey = key => 'medeia-reader-bookmarks:' + key
