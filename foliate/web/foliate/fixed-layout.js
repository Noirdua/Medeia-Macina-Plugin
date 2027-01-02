const parseViewport = str => str
    ?.split(/[,;\s]/) // NOTE: technically, only the comma is valid
    ?.filter(x => x)
    ?.map(x => x.split('=').map(x => x.trim()))

const getViewport = (doc, viewport) => {
    // use `viewBox` for SVG
    if (doc.documentElement.localName === 'svg') {
        const [, , width, height] = doc.documentElement
            .getAttribute('viewBox')?.split(/\s/) ?? []
        return { width, height }
    }

    // get `viewport` `meta` element
    const meta = parseViewport(doc.querySelector('meta[name="viewport"]')
        ?.getAttribute('content'))
    if (meta) return Object.fromEntries(meta)

    // fallback to book's viewport
    if (typeof viewport === 'string') return parseViewport(viewport)
    if (viewport?.width && viewport.height) return viewport

    // if no viewport (possibly with image directly in spine), get image size
    const img = doc.querySelector('img')
    if (img) return { width: img.naturalWidth, height: img.naturalHeight }

    // just show *something*, i guess...
    console.warn(new Error('Missing viewport properties'))
    return { width: 1000, height: 2000 }
}

export class FixedLayout extends HTMLElement {
    static observedAttributes = ['zoom']
    #root = this.attachShadow({ mode: 'closed' })
    #observer = new ResizeObserver(() => this.#render())
    #spreads
    #index = -1
    defaultViewport
    spread
    #portrait = false
    #left
    #right
    #center
    #side
    #zoom
    currentScale = 1
    #pointers = new Map()
    #drag = null
    #pinch = null
    #pinchFrame = 0
    #suppressClick = false
    #pageLayout = 'auto'
    #coverAlone = true
    #originalSpreads
    #spreadsKey = ''
    #layoutQueue = Promise.resolve()
    constructor() {
        super()

        const sheet = new CSSStyleSheet()
        this.#root.adoptedStyleSheets = [sheet]
        sheet.replaceSync(`:host {
            width: 100%;
            height: 100%;
            display: flex;
            justify-content: center;
            justify-content: safe center;
            align-items: center;
            align-items: safe center;
            overflow: auto;
            overscroll-behavior: contain;
            touch-action: none;
            cursor: grab;
            user-select: none;
        }
        :host(.panning) {
            cursor: grabbing;
        }`)

        this.addEventListener('pointerdown', this.#hostPointerDown)
        this.addEventListener('pointermove', this.#hostPointerMove, { passive: false })
        this.addEventListener('pointerup', this.#hostPointerUp)
        this.addEventListener('pointercancel', this.#hostPointerUp)
        this.addEventListener('wheel', this.#hostWheel, { passive: false })
        this.#observer.observe(this)
    }
    #hostPointerDown = event => this.#onPointerDown(event, { type: 'host' })
    #hostPointerMove = event => this.#onPointerMove(event, { type: 'host' })
    #hostPointerUp = event => this.#onPointerUp(event, { type: 'host' })
    #hostWheel = event => this.#onWheel(event, { type: 'host' })
    #eventPoint(source, event) {
        if (source.type === 'iframe') {
            const rect = source.iframe.getBoundingClientRect()
            const cssWidth = source.iframe.offsetWidth || rect.width || 1
            const cssHeight = source.iframe.offsetHeight || rect.height || 1
            return {
                x: rect.left + event.clientX * (rect.width / cssWidth),
                y: rect.top + event.clientY * (rect.height / cssHeight),
            }
        }
        return { x: event.clientX, y: event.clientY }
    }
    #clearSelection(source) {
        try {
            const doc = source.type === 'iframe' ? source.iframe.contentDocument : document
            doc?.getSelection?.()?.removeAllRanges()
        } catch {}
    }
    #setPanningCursor(active) {
        this.classList.toggle('panning', active)
        for (const iframe of this.#root.querySelectorAll('iframe')) {
            try {
                iframe.contentDocument.documentElement.style.cursor = active ? 'grabbing' : 'grab'
            } catch {}
        }
    }
    #attachFrameInput(doc, iframe) {
        if (!doc) return
        const source = { type: 'iframe', iframe }
        const down = event => this.#onPointerDown(event, source)
        const move = event => this.#onPointerMove(event, source)
        const up = event => this.#onPointerUp(event, source)
        const wheel = event => this.#onWheel(event, source)
        const click = event => {
            if (!this.#suppressClick) return
            event.preventDefault()
            event.stopPropagation()
        }
        doc.addEventListener('pointerdown', down)
        doc.addEventListener('pointermove', move, { passive: false })
        doc.addEventListener('pointerup', up)
        doc.addEventListener('pointercancel', up)
        doc.addEventListener('wheel', wheel, { passive: false })
        doc.addEventListener('click', click, true)
        try {
            Object.assign(doc.documentElement.style, {
                cursor: 'grab',
                touchAction: 'none',
                userSelect: 'none',
            })
        } catch {}
    }
    #onPointerDown(event, source) {
        if (event.pointerType === 'mouse' && event.button !== 0 && event.button !== 1) return
        const point = this.#eventPoint(source, event)
        this.#pointers.set(event.pointerId, { ...point, source })
        try {
            if (source.type === 'host') this.setPointerCapture(event.pointerId)
            else event.target?.setPointerCapture?.(event.pointerId)
        } catch {}
        if (this.#pointers.size === 1) {
            this.#pinch = null
            this.#drag = {
                pointerId: event.pointerId,
                startX: point.x,
                startY: point.y,
                scrollLeft: this.scrollLeft,
                scrollTop: this.scrollTop,
                moved: false,
                source,
            }
        } else if (this.#pointers.size === 2) {
            this.#drag = null
            this.#startPinch()
        }
    }
    #onPointerMove(event, source) {
        const tracked = this.#pointers.get(event.pointerId)
        if (!tracked) return
        const point = this.#eventPoint(source, event)
        tracked.x = point.x
        tracked.y = point.y
        if (this.#pointers.size >= 2) {
            if (event.cancelable) event.preventDefault()
            if (!this.#pinchFrame) {
                this.#pinchFrame = requestAnimationFrame(() => {
                    this.#pinchFrame = 0
                    this.#updatePinch()
                })
            }
            return
        }
        const drag = this.#drag
        if (!drag || drag.pointerId !== event.pointerId) return
        const dx = point.x - drag.startX
        const dy = point.y - drag.startY
        if (!drag.moved) {
            if (event.pointerType === 'mouse' && Math.hypot(dx, dy) < 4) return
            drag.moved = true
            this.#setPanningCursor(true)
            this.#clearSelection(source)
            this.#clearSelection({ type: 'host' })
        }
        if (event.cancelable) event.preventDefault()
        this.scrollLeft = drag.scrollLeft - dx
        this.scrollTop = drag.scrollTop - dy
    }
    #onPointerUp(event, source) {
        const tracked = this.#pointers.get(event.pointerId)
        if (!tracked) return
        const drag = this.#drag
        if (drag?.pointerId === event.pointerId && drag.moved) {
            this.#suppressClick = true
            setTimeout(() => { this.#suppressClick = false }, 0)
        }
        this.#pointers.delete(event.pointerId)
        try {
            if (source.type === 'host') this.releasePointerCapture?.(event.pointerId)
            else event.target?.releasePointerCapture?.(event.pointerId)
        } catch {}
        if (this.#pointers.size === 1) {
            this.#pinch = null
            const [id, remaining] = [...this.#pointers.entries()][0]
            this.#drag = {
                pointerId: id,
                startX: remaining.x,
                startY: remaining.y,
                scrollLeft: this.scrollLeft,
                scrollTop: this.scrollTop,
                moved: false,
                source: remaining.source,
            }
        } else if (this.#pointers.size === 0) {
            if (this.#pinchFrame) {
                cancelAnimationFrame(this.#pinchFrame)
                this.#pinchFrame = 0
            }
            this.#drag = null
            this.#pinch = null
            this.#setPanningCursor(false)
        }
    }
    #startPinch() {
        const points = [...this.#pointers.values()].slice(0, 2)
        if (points.length < 2) return
        const [a, b] = points
        const rect = this.getBoundingClientRect()
        const scale = Number(this.currentScale) || 1
        const focalX = (a.x + b.x) / 2
        const focalY = (a.y + b.y) / 2
        const localX = focalX - rect.left
        const localY = focalY - rect.top
        this.#pinch = {
            distance: Math.hypot(b.x - a.x, b.y - a.y) || 1,
            scale,
            contentX: (this.scrollLeft + localX) / scale,
            contentY: (this.scrollTop + localY) / scale,
            startMidX: focalX,
            startMidY: focalY,
        }
    }
    #updatePinch() {
        const pinch = this.#pinch
        if (!pinch) return
        const points = [...this.#pointers.values()].slice(0, 2)
        if (points.length < 2) return
        const [a, b] = points
        const distance = Math.hypot(b.x - a.x, b.y - a.y) || 1
        const nextScale = Math.max(0.25, Math.min(8, pinch.scale * distance / pinch.distance))
        const midX = (a.x + b.x) / 2
        const midY = (a.y + b.y) / 2
        const rect = this.getBoundingClientRect()
        const localX = midX - rect.left
        const localY = midY - rect.top
        const changed = Math.abs(nextScale - (Number(this.currentScale) || 1)) > 0.001
        if (changed) {
            this.setAttribute('zoom', String(nextScale))
            this.dispatchEvent(new CustomEvent('zoomchange', { detail: { scale: nextScale } }))
        }
        this.scrollLeft = Math.max(0, pinch.contentX * nextScale - localX)
        this.scrollTop = Math.max(0, pinch.contentY * nextScale - localY)
    }
    #applyZoomAt(nextScale, clientX, clientY) {
        const oldScale = Number(this.currentScale) || 1
        const scale = Math.max(0.25, Math.min(8, nextScale))
        if (Math.abs(scale - oldScale) < 0.001) return
        const rect = this.getBoundingClientRect()
        const localX = clientX - rect.left
        const localY = clientY - rect.top
        const contentX = (this.scrollLeft + localX) / oldScale
        const contentY = (this.scrollTop + localY) / oldScale
        this.setAttribute('zoom', String(scale))
        this.scrollLeft = Math.max(0, contentX * scale - localX)
        this.scrollTop = Math.max(0, contentY * scale - localY)
        this.dispatchEvent(new CustomEvent('zoomchange', { detail: { scale } }))
    }
    #onWheel(event, source) {
        if (event.ctrlKey || event.metaKey) {
            if (event.cancelable) event.preventDefault()
            const point = this.#eventPoint(source, event)
            const oldScale = Number(this.currentScale) || 1
            const factor = Math.max(0.75, Math.min(1.35, Math.exp(-event.deltaY * 0.0015)))
            this.#applyZoomAt(oldScale * factor, point.x, point.y)
            return
        }
        if (event.cancelable) event.preventDefault()
        const unit = event.deltaMode === 1 ? 16 : event.deltaMode === 2 ? this.clientHeight : 1
        this.scrollLeft += event.deltaX * unit
        this.scrollTop += event.deltaY * unit
    }
    panBy(dx, dy) {
        this.scrollLeft += dx
        this.scrollTop += dy
    }
    attributeChangedCallback(name, _, value) {
        switch (name) {
            case 'zoom':
                this.#zoom = value !== 'fit-width' && value !== 'fit-page'
                    ? parseFloat(value) : value
                this.#render()
                break
        }
    }
    async #createFrame({ index, src: srcOption }) {
        const srcOptionIsString = typeof srcOption === 'string'
        const src = srcOptionIsString ? srcOption : srcOption?.src
        const onZoom = srcOptionIsString ? null : srcOption?.onZoom
        const element = document.createElement('div')
        element.setAttribute('dir', 'ltr')
        const iframe = document.createElement('iframe')
        element.append(iframe)
        Object.assign(iframe.style, {
            border: '0',
            display: 'none',
            overflow: 'hidden',
            touchAction: 'none',
        })
        // `allow-scripts` is needed for events because of WebKit bug
        // https://bugs.webkit.org/show_bug.cgi?id=218086
        iframe.setAttribute('sandbox', 'allow-same-origin allow-scripts')
        iframe.setAttribute('scrolling', 'no')
        iframe.setAttribute('part', 'filter')
        this.#root.append(element)
        if (!src) return { blank: true, element, iframe }
        return new Promise(resolve => {
            iframe.addEventListener('load', () => {
                const doc = iframe.contentDocument
                this.#attachFrameInput(doc, iframe)
                this.dispatchEvent(new CustomEvent('load', { detail: { doc, index } }))
                const { width, height } = getViewport(doc, this.defaultViewport)
                resolve({
                    element, iframe,
                    width: parseFloat(width),
                    height: parseFloat(height),
                    onZoom,
                })
            }, { once: true })
            iframe.src = src
        })
    }
    #render(side = this.#side) {
        if (!side) return
        const left = this.#left ?? {}
        const right = this.#center ?? this.#right ?? {}
        const target = side === 'left' ? left : right
        const { width, height } = this.getBoundingClientRect()
        const portrait = this.#pageLayout === 'single' ? true
            : this.#pageLayout === 'spread' ? false
            : this.spread !== 'both' && this.spread !== 'portrait'
            && height > width
        this.#portrait = portrait
        const blankWidth = left.width ?? right.width ?? 0
        const blankHeight = left.height ?? right.height ?? 0

        const scale = typeof this.#zoom === 'number' && !isNaN(this.#zoom)
            ? this.#zoom
            : (this.#zoom === 'fit-width'
                ? (portrait || this.#center
                    ? width / (target.width ?? blankWidth)
                    : width / ((left.width ?? blankWidth) + (right.width ?? blankWidth)))
                : (portrait || this.#center
                    ? Math.min(
                        width / (target.width ?? blankWidth),
                        height / (target.height ?? blankHeight))
                    : Math.min(
                        width / ((left.width ?? blankWidth) + (right.width ?? blankWidth)),
                        height / Math.max(
                            left.height ?? blankHeight,
                            right.height ?? blankHeight)))
            ) || 1

        this.currentScale = scale
        const transform = frame => {
            let { element, iframe, width, height, blank, onZoom } = frame
            if (!iframe) return
            if (onZoom) onZoom({ doc: frame.iframe.contentDocument, scale })
            const iframeScale = onZoom ? scale : 1
            Object.assign(iframe.style, {
                width: `${width * iframeScale}px`,
                height: `${height * iframeScale}px`,
                transform: onZoom ? 'none' : `scale(${scale})`,
                transformOrigin: 'top left',
                display: blank ? 'none' : 'block',
            })
            Object.assign(element.style, {
                width: `${(width ?? blankWidth) * scale}px`,
                height: `${(height ?? blankHeight) * scale}px`,
                overflow: 'hidden',
                display: 'block',
                flexShrink: '0',
                marginBlock: 'auto',
            })
            if (portrait && frame !== target) {
                element.style.display = 'none'
            }
        }
        if (this.#center) {
            transform(this.#center)
        } else {
            transform(left)
            transform(right)
        }
    }
    async #showSpread({ left, right, center, side }) {
        this.#root.replaceChildren()
        this.#left = null
        this.#right = null
        this.#center = null
        if (center) {
            this.#center = await this.#createFrame(center)
            this.#side = 'center'
            this.#render()
        } else {
            this.#left = await this.#createFrame(left)
            this.#right = await this.#createFrame(right)
            this.#side = this.#left.blank ? 'right'
                : this.#right.blank ? 'left' : side
            this.#render()
        }
    }
    #goLeft() {
        if (this.#center || this.#left?.blank) return
        if (this.#portrait && this.#left?.element?.style?.display === 'none') {
            this.#side = 'left'
            this.#render()
            this.#reportLocation('page')
            return true
        }
    }
    #goRight() {
        if (this.#center || this.#right?.blank) return
        if (this.#portrait && this.#right?.element?.style?.display === 'none') {
            this.#side = 'right'
            this.#render()
            this.#reportLocation('page')
            return true
        }
    }
    open(book) {
        this.book = book
        const { rendition } = book
        this.spread = rendition?.spread
        this.defaultViewport = rendition?.viewport

        const rtl = book.dir === 'rtl'
        const ltr = !rtl
        this.rtl = rtl

        if (rendition?.spread === 'none')
            this.#spreads = book.sections.map(section => ({ center: section }))
        else this.#spreads = book.sections.reduce((arr, section, i) => {
            const last = arr[arr.length - 1]
            const { pageSpread } = section
            const newSpread = () => {
                const spread = {}
                arr.push(spread)
                return spread
            }
            if (pageSpread === 'center') {
                const spread = last.left || last.right ? newSpread() : last
                spread.center = section
            }
            else if (pageSpread === 'left') {
                const spread = last.center || last.left || ltr && i ? newSpread() : last
                spread.left = section
            }
            else if (pageSpread === 'right') {
                const spread = last.center || last.right || rtl && i ? newSpread() : last
                spread.right = section
            }
            else if (ltr) {
                if (last.center || last.right) newSpread().left = section
                else if (last.left || !i) last.right = section
                else last.left = section
            }
            else {
                if (last.center || last.left) newSpread().right = section
                else if (last.right || !i) last.left = section
                else last.right = section
            }
            return arr
        }, [{}])
        this.#originalSpreads = this.#spreads
        this.#spreadsKey = 'original'
    }
    #spreadsFor(layout, coverAlone) {
        const { book } = this
        const none = book.rendition?.spread === 'none'
        if (coverAlone && !(layout === 'spread' && none)) return [this.#originalSpreads, 'original']
        const sections = book.sections
        const spreads = []
        let i = 0
        if (coverAlone && sections.length) spreads.push({ center: sections[i++] })
        for (; i < sections.length; i += 2) {
            const first = sections[i]
            const second = sections[i + 1]
            if (!second) spreads.push({ center: first })
            else spreads.push(this.rtl ? { right: first, left: second } : { left: first, right: second })
        }
        return [spreads.length ? spreads : [{}], coverAlone ? 'cover' : 'paired']
    }
    setPageLayout(layout, coverAlone = true) {
        const run = async () => {
            if (!this.book) return
            if (layout === this.#pageLayout && coverAlone === this.#coverAlone) return
            const current = this.#index >= 0 ? this.index : -1
            const resetZoom = this.#zoom === 'fit-page' || this.#zoom === 'fit-width' || this.#zoom == null
            this.#pageLayout = layout
            this.#coverAlone = coverAlone
            const [spreads, key] = this.#spreadsFor(layout, coverAlone)
            const changed = key !== this.#spreadsKey
            if (changed) {
                this.#spreads = spreads
                this.#spreadsKey = key
            }
            if (current < 0) return
            const target = this.getSpreadOf(this.book.sections[current])
            if (!target) return
            if (changed) {
                this.#index = -1
                await this.goToSpread(target.index, target.side, 'layout')
            } else {
                this.#side = target.side
                this.#render(target.side)
                this.#reportLocation('layout')
            }
            if (resetZoom) this.scrollLeft = 0
        }
        const result = this.#layoutQueue.then(run)
        this.#layoutQueue = result.catch(() => {})
        return result
    }
    get isPannable() {
        return this.scrollWidth > this.clientWidth + 2 || this.scrollHeight > this.clientHeight + 2
    }
    get index() {
        const spread = this.#spreads[this.#index]
        const section = spread?.center ?? (this.#side === 'left'
            ? spread.left ?? spread.right : spread.right ?? spread.left)
        return this.book.sections.indexOf(section)
    }
    #reportLocation(reason) {
        this.dispatchEvent(new CustomEvent('relocate', { detail:
            { reason, range: null, index: this.index, fraction: 0, size: 1 } }))
    }
    getSpreadOf(section) {
        const spreads = this.#spreads
        for (let index = 0; index < spreads.length; index++) {
            const { left, right, center } = spreads[index]
            if (left === section) return { index, side: 'left' }
            if (right === section) return { index, side: 'right' }
            if (center === section) return { index, side: 'center' }
        }
    }
    async goToSpread(index, side, reason) {
        if (index < 0 || index > this.#spreads.length - 1) return
        if (index === this.#index) {
            this.#render(side)
            return
        }
        this.#index = index
        const spread = this.#spreads[index]
        if (spread.center) {
            const index = this.book.sections.indexOf(spread.center)
            const src = await spread.center?.load?.()
            await this.#showSpread({ center: { index, src } })
        } else {
            const indexL = this.book.sections.indexOf(spread.left)
            const indexR = this.book.sections.indexOf(spread.right)
            const srcL = await spread.left?.load?.()
            const srcR = await spread.right?.load?.()
            const left = { index: indexL, src: srcL }
            const right = { index: indexR, src: srcR }
            await this.#showSpread({ left, right, side })
        }
        this.#reportLocation(reason)
    }
    async select(target) {
        await this.goTo(target)
        // TODO
    }
    async goTo(target) {
        const { book } = this
        const resolved = await target
        const section = book.sections[resolved.index]
        if (!section) return
        const { index, side } = this.getSpreadOf(section)
        await this.goToSpread(index, side)
    }
    async next() {
        const s = this.rtl ? this.#goLeft() : this.#goRight()
        if (!s) return this.goToSpread(this.#index + 1, this.rtl ? 'right' : 'left', 'page')
    }
    async prev() {
        const s = this.rtl ? this.#goRight() : this.#goLeft()
        if (!s) return this.goToSpread(this.#index - 1, this.rtl ? 'left' : 'right', 'page')
    }
    rerender() {
        this.#render()
    }
    getContents() {
        return Array.from(this.#root.querySelectorAll('iframe'), frame => ({
            doc: frame.contentDocument,
            // TODO: index, overlayer
        }))
    }
    destroy() {
        this.#observer.unobserve(this)
        this.removeEventListener('pointerdown', this.#hostPointerDown)
        this.removeEventListener('pointermove', this.#hostPointerMove)
        this.removeEventListener('pointerup', this.#hostPointerUp)
        this.removeEventListener('pointercancel', this.#hostPointerUp)
        this.removeEventListener('wheel', this.#hostWheel)
        if (this.#pinchFrame) cancelAnimationFrame(this.#pinchFrame)
        this.#pointers.clear()
        this.#drag = null
        this.#pinch = null
    }
}

customElements.define('foliate-fxl', FixedLayout)
