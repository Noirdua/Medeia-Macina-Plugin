// Editable region selection for reader screen clips.

export const MIN_REGION_SIZE = 48
export const HANDLES = ['nw', 'n', 'ne', 'e', 'se', 's', 'sw', 'w']

const clamp = (v, lo, hi) => Math.min(hi, Math.max(lo, v))

export function rect(left, top, right, bottom) {
    return { left, top, right, bottom, width: right - left, height: bottom - top }
}

export function drawRegion(start, end, bounds) {
    const x1 = clamp(start.x, bounds.left, bounds.right)
    const y1 = clamp(start.y, bounds.top, bounds.bottom)
    const x2 = clamp(end.x, bounds.left, bounds.right)
    const y2 = clamp(end.y, bounds.top, bounds.bottom)
    return rect(Math.min(x1, x2), Math.min(y1, y2), Math.max(x1, x2), Math.max(y1, y2))
}

export function fitRegion(region, bounds, min = MIN_REGION_SIZE) {
    if (!region) return null
    const bw = bounds.right - bounds.left, bh = bounds.bottom - bounds.top
    const width = clamp(region.width, Math.min(min, bw), bw)
    const height = clamp(region.height, Math.min(min, bh), bh)
    const left = clamp(region.left, bounds.left, bounds.right - width)
    const top = clamp(region.top, bounds.top, bounds.bottom - height)
    return rect(left, top, left + width, top + height)
}

export function moveRegion(region, dx, dy, bounds) {
    return fitRegion(rect(region.left + dx, region.top + dy, region.right + dx, region.bottom + dy), bounds)
}

export function resizeRegion(region, handle, dx, dy, bounds, min = MIN_REGION_SIZE) {
    let { left, top, right, bottom } = region
    const mw = Math.min(min, bounds.right - bounds.left)
    const mh = Math.min(min, bounds.bottom - bounds.top)
    if (handle.includes('w')) left = clamp(left + dx, bounds.left, right - mw)
    if (handle.includes('e')) right = clamp(right + dx, left + mw, bounds.right)
    if (handle.includes('n')) top = clamp(top + dy, bounds.top, bottom - mh)
    if (handle.includes('s')) bottom = clamp(bottom + dy, top + mh, bounds.bottom)
    return fitRegion(rect(left, top, right, bottom), bounds, min)
}

export function enlargeDrawnRegion(region, start, end, bounds) {
    let { left, top, right, bottom } = region
    const mw = Math.min(MIN_REGION_SIZE, bounds.right - bounds.left)
    const mh = Math.min(MIN_REGION_SIZE, bounds.bottom - bounds.top)
    if (right - left < mw) {
        if (end.x < start.x) left = right - mw
        else right = left + mw
    }
    if (bottom - top < mh) {
        if (end.y < start.y) top = bottom - mh
        else bottom = top + mh
    }
    return fitRegion(rect(left, top, right, bottom), bounds)
}

export function bindClipRegion({ overlay, getBounds, onCapture }) {
    const box = overlay.querySelector('#clip-region-box')
    const bar = overlay.querySelector('#clip-region-bar')
    const label = bar.querySelector('span')
    const save = bar.querySelector('#clip-region-save')
    const cancel = bar.querySelector('#clip-region-cancel')
    for (const name of HANDLES) {
        const handle = document.createElement('span')
        handle.className = 'clip-region-handle'
        handle.dataset.handle = name
        handle.setAttribute('aria-hidden', 'true')
        const visual = document.createElement('span')
        visual.className = 'clip-region-handle-mark'
        handle.append(visual)
        box.append(handle)
    }
    const handles = [...box.querySelectorAll('.clip-region-handle')]

    let active = false
    let region = null
    let bounds = null
    let drag = null
    let frame = 0
    let base = { left: 0, top: 0 }

    const position = name => ({
        x: name.includes('w') ? region.left : name.includes('e') ? region.right : (region.left + region.right) / 2,
        y: name.includes('n') ? region.top : name.includes('s') ? region.bottom : (region.top + region.bottom) / 2,
    })

    function render() {
        frame = 0
        overlay.classList.toggle('has-region', Boolean(region))
        overlay.classList.toggle('editing', Boolean(region) && (!drag || drag.mode !== 'draw'))
        save.disabled = !region
        if (!region) {
            box.style.display = 'none'
            label.textContent = 'Drag to select a region'
            return
        }
        box.style.display = 'block'
        box.style.width = region.width + 'px'
        box.style.height = region.height + 'px'
        box.style.transform = 'translate(' + (region.left - base.left) + 'px,' + (region.top - base.top) + 'px)'

        // Keep each 44px touch target on screen when the selection touches an edge.
        const vw = window.innerWidth, vh = window.innerHeight
        for (const handle of handles) {
            const p = position(handle.dataset.handle)
            const x = clamp(p.x, 22, Math.max(22, vw - 22))
            const y = clamp(p.y, 22, Math.max(22, vh - 22))
            handle.style.transform = 'translate(' + (x - region.left - 22) + 'px,' + (y - region.top - 22) + 'px)'
            handle.firstElementChild.style.transform = 'translate(' + (p.x - x) + 'px,' + (p.y - y) + 'px)'
        }
        label.textContent = 'Move or resize the region'
    }

    function schedule() {
        if (!frame) frame = requestAnimationFrame(render)
    }

    function flush() {
        if (frame) cancelAnimationFrame(frame)
        render()
    }

    function placeBar() {
        // Choose the side that covers less of the selection, once per gesture.
        if (!region) {
            bar.classList.remove('at-top')
            return
        }
        const height = bar.offsetHeight || 64
        const top = Math.max(8, bounds.top + 8)
        const bottom = Math.min(window.innerHeight - 64, bounds.bottom - 8) 
        const overlapTop = Math.max(0, Math.min(region.bottom, top + height) - Math.max(region.top, top))
        const overlapBottom = Math.max(0, Math.min(region.bottom, bottom) - Math.max(region.top, bottom - height))
        bar.style.setProperty('--clip-bar-top', top + 'px')
        bar.style.setProperty('--clip-bar-bottom', Math.max(8, window.innerHeight - bottom) + 'px')
        const currentTop = bar.classList.contains('at-top')
        if (overlapTop < overlapBottom) bar.classList.add('at-top')
        else if (overlapBottom < overlapTop) bar.classList.remove('at-top')
        else bar.classList.toggle('at-top', currentTop)
    }

    function hitHandle(x, y) {
        if (!region) return null
        let best = null, distance = Infinity
        for (const name of HANDLES) {
            const p = position(name)
            const hx = clamp(p.x, 22, Math.max(22, window.innerWidth - 22))
            const hy = clamp(p.y, 22, Math.max(22, window.innerHeight - 22))
            if (Math.abs(x - hx) <= 22 && Math.abs(y - hy) <= 22) {
                // Prefer corners when distances are equal.
                const d = (x - p.x) ** 2 + (y - p.y) ** 2 - (name.length === 2 ? 0.1 : 0)
                if (d < distance) {
                    distance = d
                    best = name
                }
            }
        }
        return best
    }

    function update() {
        if (!drag) return
        const dx = drag.last.x - drag.start.x
        const dy = drag.last.y - drag.start.y
        if (drag.mode === 'draw') {
            if (Math.abs(dx) >= 4 || Math.abs(dy) >= 4) drag.changed = true
            region = drag.changed ? drawRegion(drag.start, drag.last, bounds) : drag.previous
        } else if (drag.mode === 'move') {
            region = moveRegion(drag.previous, dx, dy, bounds)
        } else {
            region = resizeRegion(drag.previous, drag.mode, dx, dy, bounds)
        }
    }

    overlay.addEventListener('pointerdown', event => {
        if (!active || drag || event.target.closest('#clip-region-bar')) return
        if (event.isPrimary === false || (event.pointerType === 'mouse' && event.button !== 0)) return
        event.preventDefault()
        overlay.focus({ preventScroll: true })
        const p = { x: event.clientX, y: event.clientY }
        let mode = hitHandle(p.x, p.y)
        if (!mode) {
            if (region && p.x >= region.left && p.x <= region.right && p.y >= region.top && p.y <= region.bottom) mode = 'move'
            else mode = 'draw'
        }
        drag = { id: event.pointerId, mode, start: p, last: p, previous: region, changed: false }
        try { overlay.setPointerCapture(event.pointerId) } catch {}
        overlay.classList.add('dragging')
    })

    overlay.addEventListener('pointermove', event => {
        if (drag) {
            if (event.pointerId !== drag.id) return
            event.preventDefault()
            drag.last = { x: event.clientX, y: event.clientY }
            update()
            schedule()
        } else if (active && event.pointerType === 'mouse' && !event.target.closest('#clip-region-bar')) {
            const h = hitHandle(event.clientX, event.clientY)
            const cursors = { nw: 'nwse-resize', se: 'nwse-resize', ne: 'nesw-resize', sw: 'nesw-resize', n: 'ns-resize', s: 'ns-resize', e: 'ew-resize', w: 'ew-resize' }
            const inside = region && event.clientX >= region.left && event.clientX <= region.right && event.clientY >= region.top && event.clientY <= region.bottom
            box.style.cursor = h ? cursors[h] : 'move'
            overlay.style.cursor = h ? cursors[h] : inside ? 'move' : 'crosshair'
        }
    })

    function finish(event, cancelled = false) {
        if (!drag || event.pointerId !== drag.id) return
        if (!cancelled) {
            drag.last = { x: event.clientX, y: event.clientY }
            update()
        }
        const done = drag
        drag = null
        if (cancelled) {
            region = done.previous
        } else if (done.mode === 'draw' && done.changed) {
            const drawn = drawRegion(done.start, done.last, bounds)
            region = drawn.width < 8 || drawn.height < 8
                ? done.previous
                : enlargeDrawnRegion(drawn, done.start, done.last, bounds)
        }
        try {
            if (overlay.hasPointerCapture?.(done.id)) overlay.releasePointerCapture(done.id)
        } catch {}
        overlay.classList.remove('dragging')
        flush()
        placeBar()
    }

    overlay.addEventListener('pointerup', event => finish(event))
    overlay.addEventListener('pointercancel', event => finish(event, true))
    overlay.addEventListener('lostpointercapture', event => {
        if (drag && event.pointerId === drag.id) finish(event, true)
    })

    const prevent = event => {
        if (event.cancelable) event.preventDefault()
    }
    overlay.addEventListener('touchmove', prevent, { passive: false })
    overlay.addEventListener('wheel', prevent, { passive: false })

    function resize() {
        if (!active) return
        if (drag) {
            region = drag.previous
            try { overlay.releasePointerCapture(drag.id) } catch {}
            drag = null
            overlay.classList.remove('dragging')
        }
        bounds = getBounds()
        base = overlay.getBoundingClientRect()
        region = fitRegion(region, bounds)
        flush()
        placeBar()
    }

    function capture() {
        if (!active || drag) return
        flush()
        if (!region) return
        const selected = fitRegion(region, getBounds())
        end()
        onCapture(selected)
    }

    function keydown(event) {
        if (!active) return
        if (event.key === 'Escape') {
            event.preventDefault()
            event.stopImmediatePropagation()
            end()
        } else if (event.key === 'Enter') {
            event.preventDefault()
            event.stopImmediatePropagation()
            if (event.repeat) return
            if (event.target === cancel) end()
            else capture()
        } else if (['ArrowLeft', 'ArrowRight', 'ArrowUp', 'ArrowDown', 'PageUp', 'PageDown', 'Home', 'End', ' '].includes(event.key)) {
            const onButton = event.target === cancel || event.target === save
            if (event.key === ' ' && onButton) return
            event.preventDefault()
            event.stopImmediatePropagation()
        }
    }

    let keyDocs = []
    function start(docs = []) {
        end()
        active = true
        region = null
        overlay.classList.add('show')
        bounds = getBounds()
        base = overlay.getBoundingClientRect()
        bar.classList.remove('at-top')
        flush()
        placeBar()
        window.addEventListener('keydown', keydown, true)
        window.addEventListener('resize', resize)
        keyDocs = docs.filter(Boolean)
        for (const doc of keyDocs) doc.addEventListener('keydown', keydown, true)
        overlay.focus({ preventScroll: true })
    }

    function end() {
        if (drag) {
            try { overlay.releasePointerCapture(drag.id) } catch {}
        }
        drag = null
        active = false
        region = null
        if (frame) cancelAnimationFrame(frame)
        frame = 0
        overlay.classList.remove('show', 'has-region', 'editing', 'dragging')
        box.style.display = 'none'
        window.removeEventListener('keydown', keydown, true)
        window.removeEventListener('resize', resize)
        for (const doc of keyDocs) doc.removeEventListener('keydown', keydown, true)
        keyDocs = []
    }

    cancel.addEventListener('click', end)
    save.addEventListener('click', capture)

    return {
        start,
        end,
        get region() { return region },
        get active() { return active },
    }
}
