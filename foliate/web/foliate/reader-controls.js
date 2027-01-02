import { installPopoverPositioning } from './reader-popovers.js'

export const OPTIONS = {
    page_layout: ['auto', 'single', 'spread'],
    cover_alone: ['on', 'off'],
    auto_hide: ['on', 'off', 'mobile'],
    tap_zones: ['mobile', 'on', 'off'],
    left_tap_forward: ['off', 'on'],
}
export const DEFAULTS = {
    page_layout: 'auto',
    cover_alone: 'on',
    auto_hide: 'mobile',
    tap_zones: 'mobile',
    left_tap_forward: 'off',
}
export const HIDE_DELAY = 3000

export function normalizeSetting(key, value) {
    return OPTIONS[key]?.includes(value) ? value : DEFAULTS[key]
}

export function modeEnabled(mode, mobile) {
    return mode === 'on' || (mode === 'mobile' && mobile)
}

export function mapPoint(doc, event, root = document) {
    let x = event.clientX
    let y = event.clientY
    let current = doc
    while (current && current !== root) {
        const frame = current.defaultView?.frameElement
        if (!frame) break
        const rect = frame.getBoundingClientRect()
        const width = frame.offsetWidth || rect.width
        const height = frame.offsetHeight || rect.height
        x = rect.left + x * (width ? rect.width / width : 1)
        y = rect.top + y * (height ? rect.height / height : 1)
        current = frame.ownerDocument
    }
    return { x, y }
}

export function tapAction(x, rect, { rtl = false, bothForward = false, tapZones = true } = {}) {
    const width = rect.width || 1
    const ratio = (x - (rect.left || 0)) / width
    if (!tapZones) return 'toggle'
    if (ratio >= 0.3 && ratio <= 0.7) return 'toggle'
    if (bothForward) return 'next'
    const forward = rtl ? ratio < 0.3 : ratio > 0.7
    return forward ? 'next' : 'prev'
}

export function isQuickTap(start, end) {
    return Boolean(start && end && !start.cancelled
        && end.time - start.time < 300
        && Math.hypot(end.x - start.x, end.y - start.y) < 10)
}

const INTERACTIVE = 'a, area, button, input, select, textarea, label, summary, details, video, audio, '
    + '[role="button"], [role="link"], [role="doc-noteref"], [role="doc-biblioref"], '
    + '[epub\\:type~="noteref"], sup, [contenteditable="true"], [onclick], .annotationLayer section'
const PANELS = [
    '#side-bar.show', '#dimming-overlay.show', '#menu-button .menu.show',
    '#bookmarks-panel.show', '#notes-panel.show', '#clip-menu.show',
    '#clip-region-overlay.show', '#clip-viewer.show', '#highlight-popup.show',
    'dialog[open]', '[aria-modal="true"]:not([hidden])',
].join(',')

const elementOf = target => target?.nodeType === 1 ? target : target?.parentElement || null

function interactive(event) {
    const path = event.composedPath?.() || [event.target]
    for (const node of path) {
        const el = elementOf(node)
        if (!el || el.nodeType !== 1) continue
        if (el.localName === 'foliate-view' || el.localName === 'html' || el.localName === 'body') continue
        try {
            if (el.matches(INTERACTIVE)) return true
        } catch {}
        if (el.getAttributeNS?.('http://www.idpf.org/2007/ops', 'type')?.split(/\s+/).includes('noteref')) return true
    }
    return false
}

const hasSelection = doc => {
    try {
        const sel = doc?.getSelection?.()
        return Boolean(sel && !sel.isCollapsed && sel.rangeCount && String(sel).length)
    } catch { return false }
}

const SETTINGS = [
    ['page_layout', 'Page layout', [
        ['auto', 'Auto'], ['single', 'Single page'], ['spread', 'Two pages'],
    ]],
    ['cover_alone', 'Cover shown alone', [
        ['on', 'On'], ['off', 'Off'],
    ]],
    ['auto_hide', 'Auto-hide controls', [
        ['on', 'On'], ['off', 'Off'], ['mobile', 'Mobile only'],
    ]],
    ['tap_zones', 'Tap zones', [
        ['mobile', 'Mobile only'], ['on', 'Always on'], ['off', 'Off'],
    ]],
    ['left_tap_forward', 'Both side taps', [
        ['off', 'Back / forward'], ['on', 'Always forward'],
    ]],
]

export class ReaderControls {
    constructor(reader, settings, save) {
        this.reader = reader
        this.view = reader.view
        this.save = save
        this.settings = {}
        for (const key of Object.keys(OPTIONS)) this.settings[key] = normalizeSetting(key, settings[key])
        this.hidden = false
        this.timer = null
        this.tapTimer = null
        this.pendingTap = null
        this.gesture = null
        this.pointers = new Set()
        this.docs = new WeakSet()
        this.lastTouch = -Infinity
        this.lastActivity = performance.now()
        this.swipeAt = -Infinity
        this.layoutUntil = 0
        this.layoutPromise = Promise.resolve()
        this.layoutChanging = false
        this.mobileMedia = window.matchMedia('(pointer: coarse)')
        this.narrowMedia = window.matchMedia('(max-width: 600px) and (any-pointer: coarse)')
        this.buildSettings()
        this.popovers = installPopoverPositioning(reader)
        this.applyLayout(true)

        const view = this.view
        this.attach(view, document, true)
        view.addEventListener('load', e => this.attach(e.detail?.doc, e.detail?.doc, false))
        for (const c of view.renderer.getContents() || []) this.attach(c.doc, c.doc, false)

        const opt = { capture: true, passive: true }
        document.addEventListener('pointerdown', e => {
            if (e.pointerType !== 'mouse') this.lastTouch = performance.now()
            if (this.isOuterView(e)) return
            this.show()
        }, opt)
        document.addEventListener('pointerup', e => {
            if (!this.isOuterView(e) && !this.hidden) this.show()
        }, opt)
        document.addEventListener('selectionchange', () => this.syncBlocked())
        document.addEventListener('focusin', () => this.syncBlocked())
        document.addEventListener('focusout', () => setTimeout(() => this.syncBlocked(), 0))

        this.attachActivity(document)
        view.addEventListener('load', e => {
            const doc = e.detail?.doc
            if (doc && !doc.__medeiaControlsActivity) {
                doc.__medeiaControlsActivity = true
                this.attachActivity(doc)
            }
        })
        for (const c of view.renderer.getContents() || []) {
            if (c.doc && !c.doc.__medeiaControlsActivity) {
                c.doc.__medeiaControlsActivity = true
                this.attachActivity(c.doc)
            }
        }

        for (const id of ['left-button', 'right-button'])
            document.getElementById(id)?.addEventListener('click', () => this.pageTurned())
        document.getElementById('progress-slider')?.addEventListener('change', () => this.pageTurned())

        view.addEventListener('relocate', () => {
            if (performance.now() - this.swipeAt < 1500 && !this.layoutChanging) {
                this.swipeAt = -Infinity
                this.pageTurned()
            }
        })
        view.addEventListener('show-annotation', () => {
            this.consumeTap()
            this.show()
        })
        view.addEventListener('link', () => this.consumeTap())
        view.addEventListener('external-link', () => this.consumeTap())

        // Observe only the reader chrome, not the contents of the book.
        this.blocked = this.isBlocked()
        this.observer = new MutationObserver(records => {
            if (records.every(r => r.target === document.body)) return
            this.syncBlocked()
        })
        this.observer.observe(document.body, {
            subtree: true, attributes: true, attributeFilter: ['class', 'hidden', 'open'],
        })
        const changed = () => {
            this.updateMode()
            this.show()
        }
        this.mobileMedia.addEventListener?.('change', changed)
        this.narrowMedia.addEventListener?.('change', changed)
        document.addEventListener('visibilitychange', () => {
            if (document.visibilityState === 'visible') this.show()
            else this.clearTimer()
        })
        this.updateMode()
        this.show()
    }

    isOuterView(e) {
        return Boolean(this.view && (e.composedPath?.().includes(this.view) || e.target === this.view))
    }
    get mobile() {
        return Boolean(this.mobileMedia.matches || this.narrowMedia.matches)
    }
    get autoHide() {
        return modeEnabled(this.settings.auto_hide, this.mobile)
    }
    get tapZones() {
        return modeEnabled(this.settings.tap_zones, this.mobile)
    }

    buildSettings() {
        const menu = this.reader.menu?.element
        if (!menu) return
        const section = document.createElement('li')
        section.id = 'reader-view-settings'
        section.setAttribute('role', 'none')
        const title = document.createElement('div')
        title.className = 'reader-view-title'
        title.textContent = 'Reading view'
        section.append(title)
        this.inputs = {}
        for (const [key, label, choices] of SETTINGS) {
            const row = document.createElement('div')
            row.className = 'reader-view-row'
            const name = document.createElement('label')
            const select = document.createElement('select')
            select.id = 'reader-setting-' + key.replaceAll('_', '-')
            name.htmlFor = select.id
            name.textContent = label
            for (const [value, text] of choices) {
                const option = document.createElement('option')
                option.value = value
                option.textContent = text
                select.append(option)
            }
            select.value = this.settings[key]
            select.addEventListener('change', () => this.set(key, select.value))
            row.append(name, select)
            section.append(row)
            this.inputs[key] = { select, row }
        }
        menu.prepend(section)
        this.updateSettingRows()
    }

    updateSettingRows() {
        if (!this.inputs) return
        const fixed = Boolean(this.view.isFixedLayout)
        // Cover pairing only changes two-page fixed-layout spreads.
        this.inputs.cover_alone.row.hidden = !fixed
        this.inputs.left_tap_forward.row.hidden = this.settings.tap_zones === 'off'
    }

    set(key, value) {
        if (!OPTIONS[key]) return
        const normalized = normalizeSetting(key, value)
        if (this.settings[key] === normalized) return
        this.settings[key] = normalized
        if (this.inputs?.[key]) this.inputs[key].select.value = normalized
        this.save(key, normalized)
        this.updateSettingRows()
        if (key === 'page_layout' || key === 'cover_alone') return this.applyLayout(false)
        this.updateMode()
        this.show()
    }

    applyLayout(initial = false) {
        const layout = this.settings.page_layout
        const cover = this.settings.cover_alone !== 'off'
        const renderer = this.view.renderer
        if (!renderer?.setPageLayout) return
        if (initial) {
            if (layout !== 'auto' || !cover) renderer.setPageLayout(layout, cover)
            return
        }
        this.layoutChanging = true
        this.layoutUntil = Infinity
        const task = this.layoutPromise.then(async () => {
            // Preserve the location that is visible when this change starts.
            try {
                await renderer.setPageLayout(this.settings.page_layout,
                    this.settings.cover_alone !== 'off')
            } catch (error) {
                console.error('Could not change page layout', error)
            }
        })
        this.layoutPromise = task
        return task.then(() => {
            if (this.layoutPromise === task) {
                this.layoutChanging = false
                this.layoutUntil = performance.now() + 1000
            }
        })
    }

    get suppressingLayout() {
        return this.layoutChanging || performance.now() < this.layoutUntil
    }
    releaseLayout() {
        if (!this.layoutChanging) this.layoutUntil = 0
    }

    updateMode() {
        document.body.classList.toggle('reader-autohide', this.autoHide)
        document.body.classList.toggle('reader-tap-zones', this.tapZones)
    }

    isBlocked() {
        for (const el of document.querySelectorAll(PANELS)) {
            if (el.hidden) continue
            if (el.checkVisibility && !el.checkVisibility({ visibilityProperty: true })) {
                // A menu inside a hidden toolbar still counts when its own class is shown.
                if (!el.classList.contains('show')) continue
            }
            return true
        }
        if (this.reader.clips?.regionEditor?.active || this.reader.clips?.capturing) return true
        const active = document.activeElement
        if (active?.matches?.('input:not([type="range"]):not([type="button"]), textarea, select, [contenteditable="true"]')) {
            // Only a focused field that is actually visible keeps the controls up.
            if (!active.checkVisibility || active.checkVisibility()) return true
        }
        if (this.view) {
            if (hasSelection(document)) return true
            for (const { doc } of this.view.renderer?.getContents?.() || []) {
                if (hasSelection(doc)) return true
                try {
                    const a = doc?.activeElement
                    if (a?.matches?.('input, textarea, select, [contenteditable="true"]')) return true
                } catch {}
            }
        }
        return false
    }

    syncBlocked() {
        const blocked = this.isBlocked()
        if (blocked === this.blocked) return
        this.blocked = blocked
        this.show()
    }

    clearTimer() {
        if (this.timer) clearTimeout(this.timer)
        this.timer = null
    }

    setHidden(hidden) {
        this.hidden = hidden
        document.body.classList.toggle('reader-controls-hidden', hidden)
        for (const id of ['header-bar', 'nav-bar']) {
            const el = document.getElementById(id)
            if (el) {
                el.inert = hidden
                if (hidden) el.setAttribute('aria-hidden', 'true')
                else el.removeAttribute('aria-hidden')
            }
        }
        this.view.renderer?.setControlsHidden?.(hidden)
    }

    show() {
        if (this.hidden) this.setHidden(false)
        this.lastActivity = performance.now()
        if (!this.autoHide) {
            this.clearTimer()
            return
        }
        if (!this.timer && document.visibilityState !== 'hidden') {
            this.timer = setTimeout(() => this.expire(), HIDE_DELAY)
        }
    }

    expire() {
        this.timer = null
        if (!this.autoHide || document.visibilityState === 'hidden') return
        const remaining = HIDE_DELAY - (performance.now() - this.lastActivity)
        if (remaining > 20) {
            this.timer = setTimeout(() => this.expire(), remaining)
            return
        }
        this.hide()
    }

    hide() {
        this.clearTimer()
        if (!this.autoHide) {
            this.show()
            return false
        }
        if (this.isBlocked() || this.pointers.size > 1) {
            this.showKeeping()
            return false
        }
        this.setHidden(true)
        return true
    }

    showKeeping() {
        if (this.hidden) this.setHidden(false)
        this.lastActivity = performance.now()
        // Blocked by an active gesture rather than a panel: try again later.
        if (!this.isBlocked()) this.show()
    }

    toggle() {
        if (!this.autoHide) return
        if (this.hidden) this.show()
        else this.hide()
    }

    pageTurned() {
        this.releaseLayout()
        if (this.autoHide) this.hide()
    }

    attachActivity(doc) {
        const opt = { capture: true, passive: true }
        doc.addEventListener('pointermove', e => {
            if (e.pointerType !== 'mouse' || !this.autoHide) return
            if (performance.now() - this.lastTouch < 1000) return
            if (!e.movementX && !e.movementY) return
            const now = performance.now()
            if (!this.hidden && now - this.lastActivity < 250) return
            this.show()
        }, opt)
        doc.addEventListener('keydown', e => {
            const target = elementOf(e.target)
            if (target?.closest?.('input, textarea, select')) return
            if (['ArrowLeft', 'ArrowRight', 'PageUp', 'PageDown', 'h', 'l'].includes(e.key)) {
                // Allow the reader's own handler to run first.
                setTimeout(() => {
                    if (!this.reader.clips?.regionEditor?.active) this.pageTurned()
                }, 0)
            } else {
                this.show()
            }
        }, opt)
        doc.addEventListener('selectionchange', () => this.syncBlocked())
    }

    attach(target, doc, outer) {
        if (!target || !doc || this.docs.has(target)) return
        this.docs.add(target)
        const opt = { capture: true, passive: true }
        target.addEventListener('pointerdown', e => this.down(e, doc), opt)
        target.addEventListener('pointermove', e => {
            const g = this.gesture
            if (!g || g.cancelled || g.id !== e.pointerId) return
            const p = mapPoint(doc, e)
            if (Math.hypot(p.x - g.x, p.y - g.y) >= 10) {
                g.cancelled = true
                g.moved = true
            }
        }, opt)
        target.addEventListener('pointerup', e => this.up(e, doc), opt)
        target.addEventListener('pointercancel', e => {
            this.pointers.delete(e.pointerId)
            if (this.gesture) this.cancelGesture()
        }, opt)
        target.addEventListener('touchstart', e => {
            this.lastTouch = performance.now()
            if (e.touches.length > 1 && this.gesture) this.gesture.cancelled = true
        }, opt)
        target.addEventListener('touchend', () => { this.lastTouch = performance.now() }, opt)
        target.addEventListener('contextmenu', () => {
            if (this.gesture) this.gesture.cancelled = true
            this.consumeTap()
        }, opt)
        target.addEventListener('click', e => {
            if (!this.pendingTap) return
            if (interactive(e) || this.highlightAt(doc, e, outer)) this.consumeTap()
            else if (e.pointerType !== 'touch' && e.detail >= 2 && this.pendingTap.pointerType === 'mouse'
                && hasSelection(doc)) this.consumeTap()
        }, opt)
    }

    highlightAt(doc, e, outer = false) {
        if (outer || doc === document) return false
        for (const c of this.view.renderer.getContents() || []) {
            if (c.doc !== doc || !c.overlayer) continue
            const [value] = c.overlayer.hitTest({ x: e.clientX, y: e.clientY }) || []
            if (value && !String(value).startsWith('foliate-search:')) return true
        }
        return false
    }

    down(e, doc) {
        if (e.pointerType !== 'mouse') this.lastTouch = performance.now()
        // If a previous pointer ended outside the reader, a new primary pointer clears it.
        if (e.isPrimary) {
            this.pointers.clear()
            this.gesture = null
        }
        if (!this.hidden) this.show()
        this.pointers.add(e.pointerId)
        if (this.pointers.size > 1 || (e.isPrimary === false)) {
            if (this.gesture) {
                this.gesture.cancelled = true
                this.gesture.multi = true
            }
            this.consumeTap()
            return
        }
        const p = mapPoint(doc, e)
        const blocked = this.isBlocked()
        this.gesture = {
            id: e.pointerId,
            x: p.x, y: p.y,
            time: performance.now(),
            doc,
            startLocation: this.view.lastLocation?.cfi,
            pointerType: e.pointerType,
            cancelled: (e.pointerType === 'mouse' && e.button !== 0)
                || e.altKey || e.ctrlKey || e.metaKey || e.shiftKey
                || interactive(e) || this.highlightAt(doc, e, doc === document),
            blocked,
            multi: false,
            moved: false,
        }
    }

    cancelGesture() {
        const g = this.gesture
        this.gesture = null
        if (g && g.moved && !g.multi && !g.blocked && this.view.renderer?.scrolled)
            this.swipeAt = performance.now()
    }

    up(e, doc) {
        this.pointers.delete(e.pointerId)
        const g = this.gesture
        if (!g) return
        if (g.id !== e.pointerId) {
            if (this.pointers.size === 0) this.gesture = null
            return
        }
        this.gesture = null
        const p = mapPoint(doc, e)
        const end = { x: p.x, y: p.y, time: performance.now() }
        if (Math.hypot(p.x - g.x, p.y - g.y) >= 10) g.moved = true
        if (!isQuickTap(g, end)) {
            if (g.moved && !g.multi && !g.blocked) {
                this.swipeAt = performance.now()
                // The swipe may already have relocated before the finger lifted.
                if (this.view.renderer?.scrolled || !this.view.isFixedLayout) {
                    const current = this.view.lastLocation?.cfi
                    if (g.startLocation && current !== g.startLocation) {
                        this.swipeAt = -Infinity
                        this.pageTurned()
                    }
                }
            }
            if (!this.hidden && !this.autoHide) this.show()
            return
        }
        this.consumeTap()
        const tap = { ...g, x: p.x, y: p.y, consumed: false }
        this.pendingTap = tap
        this.tapTimer = setTimeout(() => {
            this.tapTimer = null
            this.pendingTap = null
            if (!tap.consumed) this.finishTap(tap)
        }, 0)
    }

    consumeTap() {
        if (this.pendingTap) this.pendingTap.consumed = true
        if (this.tapTimer) clearTimeout(this.tapTimer)
        this.tapTimer = null
        this.pendingTap = null
    }

    finishTap(tap) {
        if (this.pointers.size || tap.blocked) {
            // The first tap on the book dismisses an open panel without turning a page.
            if (tap.blocked && !this.reader.clips?.regionEditor?.active) this.dismissPanels()
            return
        }
        if (this.isBlocked()) return
        const renderer = this.view.renderer
        const zoomed = (window.visualViewport?.scale || 1) > 1.01
            || (this.view.isFixedLayout && renderer?.isPannable && this.reader.pdfZoomMode === 'custom')
        const action = tapAction(tap.x, this.view.getBoundingClientRect(), {
            rtl: this.view.book?.dir === 'rtl',
            bothForward: this.settings.left_tap_forward === 'on',
            tapZones: this.tapZones,
        })
        if (action === 'toggle') {
            this.toggle()
            return
        }
        if (zoomed) {
            // Keep a zoomed page steady; a plain tap still reveals the controls.
            this.toggle()
            return
        }
        const before = this.view.lastLocation?.cfi
        this.releaseLayout()
        const bookmarks = this.reader.bookmarks
        if (bookmarks) {
            bookmarks.explicitInputAt = Date.now()
            bookmarks.releaseExplicitHold?.()
            if (bookmarks.initialOpening) bookmarks.userMoved = true
        }
        this.pageTurned()
        const movement = action === 'next' ? this.view.next() : this.view.prev()
        Promise.resolve(movement).then(() => {
            if (bookmarks && this.view.lastLocation?.cfi !== before && !bookmarks.positionTimer && bookmarks.ready
                && !bookmarks.explicitHold && !bookmarks.resuming) {
                bookmarks.positionTimer = setTimeout(() => {
                    bookmarks.positionTimer = null
                    bookmarks.recordPosition()
                }, 1500)
            }
            if (this.autoHide) this.hide()
        }).catch(error => console.error(error))
    }

    dismissPanels() {
        const r = this.reader
        if (document.getElementById('clip-region-overlay')?.classList.contains('show')) return
        document.getElementById('clip-menu')?.classList.remove('show')
        r.menu?.element?.classList.remove('show')
        if (document.getElementById('side-bar')?.classList.contains('show')) r.closeSideBar()
        if (document.getElementById('bookmarks-panel')?.classList.contains('show')) r.bookmarks?.closePanel()
        if (document.getElementById('notes-panel')?.classList.contains('show')) r.notes?.closePanel()
    }
}

