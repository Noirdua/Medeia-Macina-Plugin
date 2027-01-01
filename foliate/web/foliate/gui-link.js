// Find the GUI that opened this reader. The reader itself is served by the API.
const SESSION_KEY = 'medeia-reader-gui'

export function normalizeGuiUrl(value) {
    if (!value || typeof value !== 'string') return ''
    try {
        const url = new URL(value)
        if (url.protocol !== 'http:' && url.protocol !== 'https:') return ''
        if (url.username || url.password) return ''
        let path = url.pathname || '/'
        if (!path.endsWith('/')) path = path.slice(0, path.lastIndexOf('/') + 1)
        return url.origin + path
    } catch {
        return ''
    }
}

const originOf = value => {
    try { return new URL(value).origin } catch { return '' }
}

export function resolveGuiUrl(win, apiOrigin = '') {
    const loc = win.location
    const params = new URLSearchParams(loc.search || '')
    const explicit = normalizeGuiUrl(params.get('gui') || '')
    if (explicit) {
        try { win.sessionStorage.setItem(SESSION_KEY, explicit) } catch {}
        try { win.localStorage.setItem(SESSION_KEY, explicit) } catch {}
        return explicit
    }

    const apiOrigins = new Set([loc.origin, apiOrigin].filter(Boolean))
    const external = value => {
        const url = normalizeGuiUrl(value || '')
        if (!url) return ''
        if (apiOrigins.has(originOf(url))) return ''
        return url
    }

    const referrer = external(win.document && win.document.referrer)
    if (referrer) return referrer

    for (const getWindow of [() => win.opener, () => win.parent !== win ? win.parent : null]) {
        try {
            const other = getWindow()
            if (other && !other.closed) {
                const url = external(other.location.href)
                if (url) return url
            }
        } catch {
            // Cross-origin windows cannot be inspected directly.
        }
    }

    try {
        const saved = normalizeGuiUrl(win.sessionStorage.getItem(SESSION_KEY) || '')
        if (saved) return saved
    } catch {}
    return ''
}

export function detailsUrl(base, hash, instance = '') {
    const url = new URL(base)
    url.search = ''
    url.hash = ''
    url.searchParams.set('details', hash)
    if (instance) url.searchParams.set('instance', instance)
    return url.toString()
}

export function clipDetailsUrl(win, hash, identity = {}) {
    const api = win.location.origin
    let gui = resolveGuiUrl(win, identity.origin || '')
    if (!gui) {
        // Let the API redirect to its configured GUI. If it does not know one,
        // use a GUI previously remembered by this browser.
        try {
            const saved = normalizeGuiUrl(win.localStorage.getItem(SESSION_KEY) || '')
            if (saved && originOf(saved) !== api) gui = saved
        } catch {}
    }
    return detailsUrl(gui || api + '/', hash, identity.instance || '')
}

export function openClipDetails(win, hash, identity = {}) {
    const url = clipDetailsUrl(win, hash, identity)
    // Same-tab navigation avoids popup blockers and extra tabs on iPhone.
    // The Back button returns to the reader, which saves its position on exit.
    let target = win
    try {
        if (win.parent && win.parent !== win && originOf(win.parent.location.href) === win.location.origin) {
            target = win.top || win
        }
    } catch {}
    target.location.assign(url)
    return url
}

export function rememberGuiUrl(win) {
    return resolveGuiUrl(win)
}
