// Open a reader at an explicit location chosen on the details page.
import * as CFI from './epubcfi.js'

const numeric = value => {
    if (value === null || value === undefined || value === '') return null
    const n = Number(value)
    return Number.isFinite(n) ? n : null
}
const fractionOf = value => {
    const n = numeric(value)
    return n !== null && n >= 0 && n <= 1 ? n : null
}

export function cfiIndex(value) {
    const text = String(value || '').trim()
    if (!CFI.isCFI.test(text)) return null
    try {
        const parsed = CFI.parse(text)
        const first = (parsed.parent ?? parsed)[0]
        const index = first?.at(-1)?.index / 2 - 1
        return Number.isInteger(index) && index >= 0 ? index : null
    } catch { return null }
}

// Read the requested location. Older GUI versions only send "goto", so fill in
// the page and fraction from the stored entry at the same location.
export function explicitTarget(search, state = {}) {
    const params = new URLSearchParams(search || '')
    const location = String(params.get('goto') || '').trim()
    if (!location && !params.has('goto_page') && !params.has('goto_fraction')) return null
    const entries = [...(state?.bookmarks || []), ...(state?.annotations || []), state?.position].filter(Boolean)
    const stored = location ? entries.find(e => e.location === location) : null
    let label = params.get('goto_label') || stored?.label || ''
    let page = params.get('goto_page') || stored?.page || ''
    if (!page) {
        const m = /^Page\s+(\d+)$/i.exec(String(label).trim())
        if (m) page = m[1]
    }
    const fraction = params.has('goto_fraction') ? fractionOf(params.get('goto_fraction')) : fractionOf(stored?.fraction)
    return {
        location,
        page: String(page || ''),
        fraction,
        kind: params.get('goto_kind') || stored?.kind || '',
        label: String(label || ''),
    }
}

export function isFixedLayout(view) {
    const book = view?.book
    return Boolean(book && (book.format === 'pdf' || book.rendition?.layout === 'pre-paginated'))
}

async function resolve(view, target) {
    try {
        const r = await view.resolveNavigation(target)
        if (!r) return null
        const index = r.index
        if (!Number.isInteger(index) || index < 0 || index >= (view.book?.sections?.length ?? 0)) return null
        return { index, anchor: r.anchor }
    } catch { return null }
}

export async function jumpCandidates(view, target) {
    const book = view.book
    const count = book?.sections?.length ?? 0
    const fixed = isFixedLayout(view)
    const list = []
    const add = (candidate) => {
        if (!candidate) return
        const key = candidate.index + ':' + (candidate.exact || '')
        if (fixed && list.some(c => c.index === candidate.index)) return
        if (!fixed && list.some(c => (c.index + ':' + (c.exact || '')) === key)) return
        list.push(candidate)
    }
    const location = String(target.location || '').trim()
    if (location && location !== 'start') {
        const isCfi = CFI.isCFI.test(location)
        if (fixed && isCfi) {
            const index = cfiIndex(location)
            if (index !== null && index < count) add({ index, source: 'location' })
        } else {
            let normalized = location
            if (isCfi) {
                try { normalized = CFI.collapse(location) } catch { /* use the original */ }
            }
            const r = await resolve(view, normalized)
            if (r) add({ ...r, exact: normalized, source: 'location' })
        }
    }
    if (fixed) {
        const page = String(target.page || '').trim()
        if (page) {
            // The reader stores the physical PDF page number.
            if (/^\d+$/.test(page)) {
                const index = Number(page) - 1
                if (index >= 0 && index < count) add({ index, source: 'page' })
            } else {
                const item = book?.pageList?.find(p => String(p.label) === page)
                if (item) {
                    const r = await resolve(view, item.href)
                    if (r) add({ index: r.index, source: 'page' })
                }
            }
        }
    } else {
        const page = String(target.page || '').trim()
        if (page && !list.length) {
            const item = book?.pageList?.find(p => String(p.label) === page)
            if (item) {
                const r = await resolve(view, item.href)
                if (r) add({ ...r, exact: 'page:' + page, source: 'page' })
            }
        }
        const index = cfiIndex(location)
        if (index !== null && index < count) add({ index, source: 'chapter' })
    }
    const fraction = fractionOf(target.fraction)
    if (fraction !== null) {
        if (fixed) {
            const index = Math.min(count - 1, Math.max(0, Math.floor(fraction * count + 1e-6)))
            if (index >= 0) add({ index, source: 'fraction' })
        } else {
            const r = await resolve(view, { fraction })
            if (r) add({ ...r, exact: 'fraction:' + fraction, source: 'fraction' })
        }
    }
    if (location === 'start' && !list.length && count) add({ index: 0, source: 'start' })
    return list
}

function currentIndex(view) {
    const current = view.lastLocation?.section?.current
    if (Number.isInteger(current)) return current
    if (Number.isInteger(view.renderer?.index)) return view.renderer.index
    return cfiIndex(view.lastLocation?.cfi)
}

// Whether the anchor of an exact EPUB location is currently on screen.
function anchorVisible(view, candidate) {
    if (!candidate.anchor || typeof candidate.anchor !== 'function') return true
    try {
        const content = view.renderer?.getContents?.().find(c => c.index === candidate.index)
        const doc = content?.doc
        if (!doc) return true
        const anchor = candidate.anchor(doc)
        if (!anchor || typeof anchor === 'number') return true
        const visible = view.lastLocation?.range
        if (!visible) return true
        let probe = anchor.ownerDocument ? doc.createRange() : anchor
        if (anchor.ownerDocument) probe.selectNodeContents(anchor)
        // Intersecting the visible range means the saved point is displayed.
        if (probe.intersectsNode && visible.intersectsNode) {
            return probe.compareBoundaryPoints(3 /* END_TO_START */, visible) <= 0
                && probe.compareBoundaryPoints(1 /* START_TO_END */, visible) >= 0
        }
        return true
    } catch { return false }
}

export function reached(view, candidate, strict = true) {
    if (!view.lastLocation) return false
    const index = currentIndex(view)
    if (index !== candidate.index) {
        // A two-page spread reports one of its pages.
        if (isFixedLayout(view)) {
            try {
                const section = view.book.sections[candidate.index]
                const spread = view.renderer.getSpreadOf?.(section)
                if (spread && Number.isInteger(index)) {
                    const current = view.book.sections[index]
                    if (view.renderer.getSpreadOf(current)?.index === spread.index) return true
                }
            } catch {}
        }
        return false
    }
    if (isFixedLayout(view) || !strict) return true
    // Fraction and chapter fallbacks don't need point-level precision.
    if (candidate.source !== 'location') return true
    return anchorVisible(view, candidate)
}

export async function openExplicitTarget(ui, target) {
    const view = ui.reader.view
    if (!view) return null
    await ui.waitForFirstRelocate()
    const sleep = ms => new Promise(r => setTimeout(r, ms))
    const candidates = await jumpCandidates(view, target)
    for (const candidate of candidates) {
        const attempts = candidate.source === 'location' ? 5 : 3
        for (let attempt = 0; attempt < attempts; attempt++) {
            if (ui.cancelExplicit) return null
            try {
                // A collapsed range or a stale inner CFI may not resolve; detect that here.
                await view.renderer.goTo({ index: candidate.index, anchor: candidate.anchor })
            } catch (error) {
                console.warn('Could not open the requested location', error)
            }
            await sleep(250)
            if (ui.cancelExplicit) return null
            if (reached(view, candidate)) {
                // Make sure a late initial render did not move the reader away.
                await sleep(200)
                if (reached(view, candidate)) return candidate
            }
        }
    }
    return null
}

export function openedMessage(ui, target) {
    const last = ui.reader.view
    let where = ''
    if (isFixedLayout(last)) {
        const idx = currentIndex(last)
        if (Number.isInteger(idx)) where = 'Page ' + (last.book?.pageList?.[idx]?.label ?? (idx + 1))
    }
    if (!where) {
        const label = String(target.label || '').trim()
        // Keep toast short; custom labels can be long.
        if (label) where = label.length > 60 ? label.slice(0, 57) + '…' : label
    }
    if (!where) where = ui.placeText?.() || 'saved location'
    return 'Opened at ' + where
}
