const MARGIN = 8
const clamp = (value, min, max) => Math.max(min, Math.min(value, Math.max(min, max)))

export function calculatePopoverPosition(anchor, size, viewport, margin = MARGIN) {
    const width = Math.min(size.width, Math.max(0, viewport.width - margin * 2))
    const alignLeft = anchor.left
    const alignRight = anchor.right - width
    let toRight = (anchor.left + anchor.right) / 2 < viewport.width / 2
    if (toRight && alignLeft + width > viewport.width - margin) {
        if (alignRight >= margin) toRight = false
    } else if (!toRight && alignRight < margin) {
        if (alignLeft + width <= viewport.width - margin) toRight = true
    }
    const left = clamp(toRight ? alignLeft : alignRight, margin, viewport.width - margin - width)

    const below = Math.max(margin, anchor.bottom + 4)
    const spaceBelow = Math.max(0, viewport.height - margin - below)
    const spaceAbove = Math.max(0, anchor.top - 4 - margin)
    if (size.height > spaceBelow && spaceAbove > spaceBelow) {
        const height = Math.min(size.height, spaceAbove)
        return { left, top: Math.max(margin, anchor.top - 4 - height), maxHeight: spaceAbove, direction: toRight ? 'right' : 'left' }
    }
    return { left, top: Math.min(below, Math.max(margin, viewport.height - margin)), maxHeight: spaceBelow, direction: toRight ? 'right' : 'left' }
}

const set = (el, prop, value) => {
    if (el.style[prop] !== value) el.style[prop] = value
}
const px = n => Math.round(n * 100) / 100 + 'px'

export function installPopoverPositioning(reader) {
    const narrow = window.matchMedia('(max-width: 600px)')
    const settings = reader.menu?.element
    const entries = () => [
        { el: settings, button: document.querySelector('#menu-button > button'), anchored: true, scroll: true },
        { el: document.getElementById('clip-menu'), button: document.getElementById('clip-button'), anchored: true, scroll: true },
        { el: document.getElementById('bookmarks-panel'), panel: true },
        { el: document.getElementById('notes-panel'), panel: true },
    ].filter(e => e.el)

    const reset = el => {
        if (!el.dataset.popoverPositioned) return
        for (const prop of ['position', 'left', 'right', 'top', 'bottom', 'maxWidth', 'maxHeight', 'overflowY', 'zIndex'])
            el.style[prop] = ''
        // The clip menu sets its own position; restore it if switching to mobile.
        if (el.id === 'clip-menu' && el.classList.contains('show')) {
            const rect = document.getElementById('clip-button')?.getBoundingClientRect()
            if (rect) {
                el.style.top = (rect.bottom + 4) + 'px'
                el.style.right = Math.max(6, window.innerWidth - rect.right) + 'px'
            }
        }
        delete el.dataset.popoverPositioned
    }

    const update = () => {
        const viewport = {
            width: document.documentElement.clientWidth || window.innerWidth,
            height: document.documentElement.clientHeight || window.innerHeight,
        }
        for (const entry of entries()) {
            const { el, button } = entry
            if (narrow.matches) {
                reset(el)
                continue
            }
            if (!el.classList.contains('show')) continue
            el.dataset.popoverPositioned = 'true'
            set(el, 'maxWidth', px(Math.max(0, viewport.width - MARGIN * 2)))
            if (entry.anchored) {
                if (!button) continue
                set(el, 'position', 'fixed')
                set(el, 'right', 'auto')
                set(el, 'bottom', 'auto')
                // Measure from the left edge so a right-side button cannot shrink the menu.
                set(el, 'left', px(MARGIN))
                const rect = el.getBoundingClientRect()
                const pos = calculatePopoverPosition(button.getBoundingClientRect(), {
                    width: rect.width,
                    height: Math.max(rect.height, entry.scroll ? el.scrollHeight + 2 : 0),
                }, viewport)
                set(el, 'left', px(pos.left))
                set(el, 'top', px(pos.top))
                set(el, 'maxHeight', px(pos.maxHeight))
                set(el, 'overflowY', 'auto')
                if (el === settings) set(el, 'zIndex', '8')
            } else {
                const rect = el.getBoundingClientRect()
                const left = clamp(viewport.width - MARGIN - rect.width, MARGIN,
                    viewport.width - MARGIN - rect.width)
                const header = document.getElementById('header-bar')?.getBoundingClientRect()
                const top = Math.max(52, (header?.bottom || 48) + 4)
                set(el, 'left', px(left))
                set(el, 'right', 'auto')
                set(el, 'top', px(top))
                set(el, 'maxHeight', px(Math.max(0, viewport.height - top - MARGIN)))
            }
        }
    }

    let frame = 0
    const schedule = () => {
        if (frame) return
        frame = requestAnimationFrame(() => {
            frame = 0
            update()
        })
    }

    document.querySelector('#menu-button > button')?.addEventListener('click', update)
    window.addEventListener('resize', update)
    window.visualViewport?.addEventListener('resize', schedule)
    narrow.addEventListener?.('change', update)

    const sidebar = document.getElementById('side-bar')
    sidebar?.addEventListener('transitionend', update)
    const observer = new MutationObserver(records => {
        let changed = false
        for (const record of records) {
            const t = record.target
            if (record.type === 'childList') {
                if ([...record.addedNodes].some(n => n.nodeType === 1 &&
                    ['clip-menu', 'bookmarks-panel', 'notes-panel'].includes(n.id))) changed = true
                continue
            }
            if (record.attributeName === 'style' && t.id !== 'header-bar') continue
            if (t === settings || t === sidebar ||
                ['clip-menu', 'bookmarks-panel', 'notes-panel', 'header-bar'].includes(t.id)) changed = true
        }
        if (changed) update()
    })
    observer.observe(document.body, {
        subtree: true, childList: true, attributes: true, attributeFilter: ['class', 'style'],
    })

    const header = document.getElementById('header-bar')
    if (header && globalThis.ResizeObserver) {
        const resize = new ResizeObserver(schedule)
        resize.observe(header)
        const menuButton = document.getElementById('menu-button')
        if (menuButton) resize.observe(menuButton)
        if (settings) resize.observe(settings)
    }
    update()
    return { update }
}
