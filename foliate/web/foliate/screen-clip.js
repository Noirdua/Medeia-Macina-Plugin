// Screen clips: capture the current page or a selected region as a lossless PNG.
//
// PDF/DjVu (DjVu is converted to PDF by the API): the pdf.js page canvas is
// already rendered at devicePixelRatio, so it is copied (or cropped) directly.
// Fixed-layout image pages: the page image is drawn at its natural size.
// EPUB and other reflowable books: the visible part of the section iframe is
// drawn into an SVG <foreignObject> and rasterized at devicePixelRatio.
// Limits of the EPUB method: it redraws the page from its DOM and styles, so
// it matches the screen closely but is not a pixel copy of the compositor
// output; cross-origin images inside a book cannot be embedded; very large
// sections are limited by the browser canvas size.

const dpr = () => Math.max(1, window.devicePixelRatio || 1)

const canvasToPng = canvas => new Promise((resolve, reject) => {
    canvas.toBlob(blob => blob ? resolve(blob) : reject(new Error('Could not encode the PNG.')), 'image/png')
})

const makeCanvas = (width, height) => {
    const canvas = document.createElement('canvas')
    canvas.width = Math.max(1, Math.round(width))
    canvas.height = Math.max(1, Math.round(height))
    return canvas
}

// region is in viewport CSS pixels, or null for the whole visible page.
const intersect = (a, b) => {
    const left = Math.max(a.left, b.left)
    const top = Math.max(a.top, b.top)
    const right = Math.min(a.right, b.right)
    const bottom = Math.min(a.bottom, b.bottom)
    return right > left && bottom > top ? { left, top, right, bottom, width: right - left, height: bottom - top } : null
}

function cropCanvas(source, sx, sy, sw, sh) {
    const canvas = makeCanvas(sw, sh)
    canvas.getContext('2d').drawImage(source, sx, sy, sw, sh, 0, 0, canvas.width, canvas.height)
    return canvas
}

async function captureCanvasPage(doc, region) {
    const canvas = doc.querySelector('#canvas canvas') || doc.querySelector('canvas')
    if (!canvas) return null
    const rect = canvas.getBoundingClientRect()
    const frame = doc.defaultView?.frameElement?.getBoundingClientRect() || { left: 0, top: 0 }
    const pageRect = { left: rect.left + frame.left, top: rect.top + frame.top, right: rect.right + frame.left, bottom: rect.bottom + frame.top }
    const scaleX = canvas.width / rect.width
    const scaleY = canvas.height / rect.height
    if (!region) return cropCanvas(canvas, 0, 0, canvas.width, canvas.height)
    const part = intersect(region, pageRect)
    if (!part) return null
    return cropCanvas(canvas, (part.left - pageRect.left) * scaleX, (part.top - pageRect.top) * scaleY, part.width * scaleX, part.height * scaleY)
}

async function captureImagePage(doc, region) {
    const img = doc.querySelector('img')
    if (!img || !img.naturalWidth) return null
    const rect = img.getBoundingClientRect()
    const frame = doc.defaultView?.frameElement?.getBoundingClientRect() || { left: 0, top: 0 }
    const pageRect = { left: rect.left + frame.left, top: rect.top + frame.top, right: rect.right + frame.left, bottom: rect.bottom + frame.top }
    const full = makeCanvas(img.naturalWidth, img.naturalHeight)
    full.getContext('2d').drawImage(img, 0, 0)
    if (!region) return full
    const part = intersect(region, pageRect)
    if (!part) return null
    const sx = img.naturalWidth / rect.width
    const sy = img.naturalHeight / rect.height
    return cropCanvas(full, (part.left - pageRect.left) * sx, (part.top - pageRect.top) * sy, part.width * sx, part.height * sy)
}

const STYLE_SKIP = new Set(['transition', 'animation', 'cursor'])

function inlineStyles(source, target) {
    const view = source.ownerDocument.defaultView
    const computed = view.getComputedStyle(source)
    let css = ''
    for (let i = 0; i < computed.length; i++) {
        const prop = computed[i]
        if (STYLE_SKIP.has(prop) || prop.startsWith('animation-') || prop.startsWith('transition-')) continue
        css += prop + ':' + computed.getPropertyValue(prop) + ';'
    }
    target.setAttribute('style', css)
    const from = source.children
    const to = target.children
    for (let i = 0; i < from.length && i < to.length; i++) inlineStyles(from[i], to[i])
}

async function toDataUrl(url) {
    const response = await fetch(url)
    const blob = await response.blob()
    return await new Promise((resolve, reject) => {
        const reader = new FileReader()
        reader.onload = () => resolve(reader.result)
        reader.onerror = reject
        reader.readAsDataURL(blob)
    })
}

async function embedImages(sourceRoot, cloneRoot) {
    const sources = [...sourceRoot.querySelectorAll('img, image')]
    const clones = [...cloneRoot.querySelectorAll('img, image')]
    for (let i = 0; i < sources.length && i < clones.length; i++) {
        const src = sources[i].currentSrc || sources[i].getAttribute('src') || sources[i].getAttribute('href') || sources[i].getAttribute('xlink:href')
        if (!src || src.startsWith('data:')) continue
        try {
            const data = await toDataUrl(new URL(src, sources[i].baseURI).href)
            if (clones[i].tagName.toLowerCase() === 'img') clones[i].setAttribute('src', data)
            else { clones[i].setAttribute('href', data); clones[i].setAttributeNS('http://www.w3.org/1999/xlink', 'xlink:href', data) }
        } catch {}
    }
}

async function renderElement(doc, rect, scale) {
    // rect: area of the document to draw, in document CSS pixels.
    // Render the whole section at devicePixelRatio, then crop the visible
    // rectangle. Clipping inside the SVG before scaling cut off the right
    // side of paginated (CSS column) pages, so cropping happens on the canvas.
    const clone = doc.documentElement.cloneNode(true)
    inlineStyles(doc.documentElement, clone)
    await embedImages(doc.documentElement, clone)
    clone.setAttribute('xmlns', 'http://www.w3.org/1999/xhtml')
    // The paginator sizes <html> to one page but lays columns out past it.
    const fullWidth = Math.max(doc.documentElement.scrollWidth, doc.documentElement.getBoundingClientRect().width)
    const fullHeight = Math.max(doc.documentElement.scrollHeight, doc.documentElement.getBoundingClientRect().height)
    clone.style.setProperty('width', fullWidth + 'px', 'important')
    clone.style.setProperty('overflow', 'visible', 'important')
    const html = new XMLSerializer().serializeToString(clone)
    const maxSide = 16384
    const fit = Math.min(scale, maxSide / Math.max(1, fullWidth), maxSide / Math.max(1, fullHeight))
    const svg = '<svg xmlns="http://www.w3.org/2000/svg" width="' + Math.round(fullWidth * fit) + '" height="' + Math.round(fullHeight * fit) + '">'
        + '<foreignObject width="100%" height="100%"><div xmlns="http://www.w3.org/1999/xhtml" style="transform:scale(' + fit + ');transform-origin:0 0;width:' + fullWidth + 'px;">'
        + html + '</div></foreignObject></svg>'
    const url = 'data:image/svg+xml;charset=utf-8,' + encodeURIComponent(svg)
    const image = new Image()
    image.decoding = 'sync'
    await new Promise((resolve, reject) => { image.onload = resolve; image.onerror = () => reject(new Error('Could not render the page.')); image.src = url })
    const full = makeCanvas(fullWidth * fit, fullHeight * fit)
    const fctx = full.getContext('2d')
    const bg = doc.defaultView.getComputedStyle(doc.body || doc.documentElement).backgroundColor
    fctx.fillStyle = bg && bg !== 'rgba(0, 0, 0, 0)' ? bg : (getComputedStyle(document.body).backgroundColor || '#fff')
    fctx.fillRect(0, 0, full.width, full.height)
    fctx.drawImage(image, 0, 0, full.width, full.height)
    const canvas = makeCanvas(rect.width * scale, rect.height * scale)
    const ctx = canvas.getContext('2d')
    ctx.fillStyle = fctx.fillStyle
    ctx.fillRect(0, 0, canvas.width, canvas.height)
    ctx.drawImage(full, rect.left * fit, rect.top * fit, rect.width * fit, rect.height * fit, 0, 0, canvas.width, canvas.height)
    return canvas
}

async function captureReflowable(doc, region) {
    const frame = doc.defaultView?.frameElement
    if (!frame) return null
    const frameRect = frame.getBoundingClientRect()
    const view = { left: 0, top: 0, right: window.innerWidth, bottom: window.innerHeight }
    // Visible part of the iframe on screen, inset by the reader toolbars.
    const header = document.getElementById('header-bar')?.getBoundingClientRect()
    const nav = document.getElementById('nav-bar')?.getBoundingClientRect()
    if (header && header.height) view.top = Math.max(view.top, header.bottom)
    if (nav && nav.height) view.bottom = Math.min(view.bottom, nav.top)
    const visible = intersect({ left: frameRect.left, top: frameRect.top, right: frameRect.right, bottom: frameRect.bottom }, view)
    if (!visible) return null
    const area = region ? intersect(region, visible) : visible
    if (!area) return null
    const rect = {
        left: area.left - frameRect.left,
        top: area.top - frameRect.top,
        width: area.width,
        height: area.height,
    }
    return renderElement(doc, rect, dpr())
}

// Visible bounds of the book page(s), in viewport CSS pixels.
export function clipPageBounds(view) {
    const viewport = { left: 0, top: 0, right: window.innerWidth, bottom: window.innerHeight }
    const header = document.getElementById('header-bar')?.getBoundingClientRect()
    const nav = document.getElementById('nav-bar')?.getBoundingClientRect()
    if (header && header.height) viewport.top = Math.max(viewport.top, Math.min(window.innerHeight, header.bottom))
    if (nav && nav.height) viewport.bottom = Math.min(viewport.bottom, nav.top)
    if (viewport.bottom <= viewport.top) {
        viewport.top = 0
        viewport.bottom = window.innerHeight
    }
    const areas = []
    for (const { doc } of view?.renderer?.getContents?.() || []) {
        if (!doc) continue
        const frame = doc.defaultView?.frameElement
        if (!frame) continue
        let canvas = doc.querySelector('#canvas canvas')
        if (!canvas && view.renderer?.tagName?.toLowerCase() === 'foliate-fxl') canvas = doc.querySelector('img')
        let area
        if (canvas) {
            const r = canvas.getBoundingClientRect()
            const f = frame.getBoundingClientRect()
            area = { left: r.left + f.left, top: r.top + f.top, right: r.right + f.left, bottom: r.bottom + f.top }
        } else {
            area = frame.getBoundingClientRect()
        }
        const visible = intersect(area, viewport)
        if (visible) areas.push(visible)
    }
    if (!areas.length) return { ...viewport, width: viewport.right - viewport.left, height: viewport.bottom - viewport.top }
    const left = Math.min(...areas.map(a => a.left)), top = Math.min(...areas.map(a => a.top))
    const right = Math.max(...areas.map(a => a.right)), bottom = Math.max(...areas.map(a => a.bottom))
    return { left, top, right, bottom, width: right - left, height: bottom - top }
}

export async function captureClip(view, region = null) {
    const contents = view?.renderer?.getContents?.() || []
    if (!contents.length) throw new Error('The book is still loading.')
    const format = String(view.book?.format || '')
    const canvases = []
    for (const { doc } of contents) {
        if (!doc) continue
        let canvas = null
        if (doc.querySelector('#canvas canvas')) canvas = await captureCanvasPage(doc, region)
        else if (view.renderer?.tagName?.toLowerCase() === 'foliate-fxl' && doc.querySelector('img'))
            canvas = await captureImagePage(doc, region)
        if (!canvas) canvas = await captureReflowable(doc, region)
        if (canvas) canvases.push(canvas)
    }
    if (!canvases.length) throw new Error('Nothing visible to clip.')
    let result = canvases[0]
    if (canvases.length > 1) {
        // Two-page spreads: put the pages side by side.
        const width = canvases.reduce((sum, c) => sum + c.width, 0)
        const height = Math.max(...canvases.map(c => c.height))
        result = makeCanvas(width, height)
        const ctx = result.getContext('2d')
        let x = 0
        for (const c of canvases) { ctx.drawImage(c, x, 0); x += c.width }
    }
    const blob = await canvasToPng(result)
    return { blob, width: result.width, height: result.height }
}
