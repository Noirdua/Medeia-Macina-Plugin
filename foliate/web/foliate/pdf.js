const pdfjsPath = path => new URL(`vendor/pdfjs/${path}`, import.meta.url).toString()

import './vendor/pdfjs/pdf.mjs'
const pdfjsLib = globalThis.pdfjsLib
pdfjsLib.GlobalWorkerOptions.workerSrc = pdfjsPath('pdf.worker.mjs')

const fetchText = async url => await (await fetch(url)).text()

// https://raw.githubusercontent.com/mozilla/pdf.js/refs/tags/v5.5.207/web/text_layer_builder.css
const textLayerBuilderCSS = await fetchText(pdfjsPath('text_layer_builder.css'))

// https://raw.githubusercontent.com/mozilla/pdf.js/refs/tags/v5.5.207/web/annotation_layer_builder.css
const annotationLayerBuilderCSS = await fetchText(pdfjsPath('annotation_layer_builder.css'))

const renderState = new WeakMap()

const render = async (page, doc, zoom) => {
    const state = renderState.get(doc) || { token: 0, task: null }
    const token = ++state.token
    if (state.task) {
        try { state.task.cancel() } catch {}
    }
    state.task = null
    renderState.set(doc, state)

    try {
        const dpr = Math.max(1, window.devicePixelRatio || 1)
        const baseViewport = page.getViewport({ scale: 1 })
        const wantedScale = Math.max(0.05, zoom * dpr)
        // Keep canvas dimensions within browser limits; CSS scaling handles the rest.
        const maxDimension = 8192
        const capScale = Math.min(
            maxDimension / Math.max(1, baseViewport.width),
            maxDimension / Math.max(1, baseViewport.height),
        )
        const pixelScale = Math.min(wantedScale, capScale)
        const displayScale = zoom / pixelScale
        doc.documentElement.style.transform = `scale(${displayScale})`
        doc.documentElement.style.transformOrigin = 'top left'
        doc.documentElement.style.setProperty('--scale-factor', pixelScale)
        const viewport = page.getViewport({ scale: pixelScale })

        // the canvas must be in the `PDFDocument`'s `ownerDocument`
        // (`globalThis.document` by default); that's where the fonts are loaded
        const canvas = document.createElement('canvas')
        canvas.height = Math.max(1, Math.floor(viewport.height))
        canvas.width = Math.max(1, Math.floor(viewport.width))
        canvas.style.width = `${viewport.width}px`
        canvas.style.height = `${viewport.height}px`
        const canvasContext = canvas.getContext('2d', { alpha: false })
        const task = page.render({ canvasContext, viewport })
        state.task = task
        try {
            await task.promise
        } catch (error) {
            if (error?.name === 'RenderingCancelledException' || state.token !== token) return
            throw error
        } finally {
            if (state.task === task) state.task = null
        }
        if (state.token !== token) return
        doc.querySelector('#canvas').replaceChildren(doc.adoptNode(canvas))

        const container = doc.querySelector('.textLayer')
        container.replaceChildren()
        const textLayer = new pdfjsLib.TextLayer({
            textContentSource: await page.streamTextContent(),
            container, viewport,
        })
        await textLayer.render()
        if (state.token !== token) return

        // hide "offscreen" canvases appended to docuemnt when rendering text layer
        // https://github.com/mozilla/pdf.js/blob/642b9a5ae67ef642b9a8808fd9efd447e8c350e2/web/pdf_viewer.css#L51-L58
        for (const canvas of document.querySelectorAll('.hiddenCanvasElement'))
            Object.assign(canvas.style, {
                position: 'absolute',
                top: '0',
                left: '0',
                width: '0',
                height: '0',
                display: 'none',
            })

        // fix text selection
        // https://github.com/mozilla/pdf.js/blob/642b9a5ae67ef642b9a8808fd9efd447e8c350e2/web/text_layer_builder.js#L105-L107
        const endOfContent = document.createElement('div')
        endOfContent.className = 'endOfContent'
        container.append(endOfContent)
        // TODO: this only works in Firefox; see https://github.com/mozilla/pdf.js/pull/17923
        container.onpointerdown = () => container.classList.add('selecting')
        container.onpointerup = () => container.classList.remove('selecting')

        const div = doc.querySelector('.annotationLayer')
        const linkService = {
            goToDestination: () => {},
            getDestinationHash: dest => JSON.stringify(dest),
            addLinkAttributes: (link, url) => link.href = url,
        }
        await new pdfjsLib.AnnotationLayer({ page, viewport, div, linkService })
            .render({ annotations: await page.getAnnotations() })
    } catch (error) {
        if (state.token === token && error?.name !== 'RenderingCancelledException') {
            console.error(error)
        }
    }
}

const renderPage = async (page, getImageBlob) => {
    const viewport = page.getViewport({ scale: 1 })
    if (getImageBlob) {
        const canvas = document.createElement('canvas')
        canvas.height = viewport.height
        canvas.width = viewport.width
        const canvasContext = canvas.getContext('2d')
        await page.render({ canvasContext, viewport }).promise
        return new Promise(resolve => canvas.toBlob(resolve))
    }
    const src = URL.createObjectURL(new Blob([`
        <!DOCTYPE html>
        <html lang="en">
        <meta charset="utf-8">
        <meta name="viewport" content="width=${viewport.width}, height=${viewport.height}">
        <style>
        html, body {
            margin: 0;
            padding: 0;
        }
        /*
        https://github.com/mozilla/pdf.js/commit/bd05b255fabfc313b194bfe9a17ccded4d90fb5a
        */
        :root {
          --user-unit: 1;
          --total-scale-factor: calc(var(--scale-factor) * var(--user-unit));
          --scale-round-x: 1px;
          --scale-round-y: 1px;
        }
        ${textLayerBuilderCSS}
        ${annotationLayerBuilderCSS}
        </style>
        <div id="canvas"></div>
        <div class="textLayer"></div>
        <div class="annotationLayer"></div>
    `], { type: 'text/html' }))
    const onZoom = ({ doc, scale }) => render(page, doc, scale)
    return { src, onZoom }
}

const makeTOCItem = item => ({
    label: item.title,
    href: JSON.stringify(item.dest),
    subitems: item.items.length ? item.items.map(makeTOCItem) : null,
})

export const makePDF = async file => {
    const transport = new pdfjsLib.PDFDataRangeTransport(file.size, [])
    transport.requestDataRange = (begin, end) => {
        file.slice(begin, end).arrayBuffer().then(chunk => {
            transport.onDataRange(begin, chunk)
        })
    }
    const pdf = await pdfjsLib.getDocument({
        range: transport,
        cMapUrl: pdfjsPath('cmaps/'),
        standardFontDataUrl: pdfjsPath('standard_fonts/'),
        isEvalSupported: false,
    }).promise

    const book = { rendition: { layout: 'pre-paginated' } }

    const { metadata, info } = await pdf.getMetadata() ?? {}
    // TODO: for better results, parse `metadata.getRaw()`
    book.metadata = {
        title: metadata?.get('dc:title') ?? info?.Title,
        author: metadata?.get('dc:creator') ?? info?.Author,
        contributor: metadata?.get('dc:contributor'),
        description: metadata?.get('dc:description') ?? info?.Subject,
        language: metadata?.get('dc:language'),
        publisher: metadata?.get('dc:publisher'),
        subject: metadata?.get('dc:subject'),
        identifier: metadata?.get('dc:identifier'),
        source: metadata?.get('dc:source'),
        rights: metadata?.get('dc:rights'),
    }

    book.format = 'pdf'
    book.pageCount = pdf.numPages

    let pageLabels = []
    try {
        pageLabels = (await pdf.getPageLabels()) || []
    } catch {
        pageLabels = []
    }
    const pageLabel = index => String(pageLabels[index] ?? (index + 1))
    const pageHref = index => JSON.stringify(index)

    const resolvePageIndex = async parsed => {
        if (typeof parsed === 'number') return parsed
        const dest = typeof parsed === 'string'
            ? await pdf.getDestination(parsed) : parsed
        if (!Array.isArray(dest) || !dest.length) return 0
        return await pdf.getPageIndex(dest[0])
    }

    const outline = await pdf.getOutline()
    if (outline?.length) {
        book.toc = outline.map(makeTOCItem)
    } else {
        const chunkSize = 10
        const groups = []
        for (let start = 0; start < pdf.numPages; start += chunkSize) {
            const end = Math.min(pdf.numPages, start + chunkSize)
            const items = Array.from({ length: end - start }, (_, offset) => {
                const pageIndex = start + offset
                return {
                    label: `Page ${pageLabel(pageIndex)}`,
                    href: pageHref(pageIndex),
                    subitems: null,
                }
            })
            const firstLabel = pageLabel(start)
            const lastLabel = pageLabel(end - 1)
            groups.push({
                label: end - start === 1
                    ? `Page ${firstLabel}`
                    : `Pages ${firstLabel}–${lastLabel}`,
                href: pageHref(start),
                subitems: items.length > 1 ? items : null,
            })
        }
        book.toc = groups
    }
    if (pageLabels.length) {
        book.pageList = pageLabels.map((label, index) => ({
            label: String(label ?? (index + 1)),
            href: pageHref(index),
        }))
    }

    const cache = new Map()
    const docCache = new Map()
    book.sections = Array.from({ length: pdf.numPages }).map((_, i) => ({
        id: i,
        load: async () => {
            const cached = cache.get(i)
            if (cached) return cached
            const url = await renderPage(await pdf.getPage(i + 1))
            cache.set(i, url)
            return url
        },
        createDocument: async () => {
            const cached = docCache.get(i)
            if (cached) return cached
            const page = await pdf.getPage(i + 1)
            const content = await page.getTextContent()
            const doc = document.implementation.createHTMLDocument(`Page ${i + 1}`)
            const container = doc.createElement('div')
            container.className = 'pdf-text-layer'
            let paragraph = doc.createElement('p')
            for (const item of content.items || []) {
                const text = String(item.str || '')
                if (!text) continue
                paragraph.append(doc.createTextNode(text))
                if (item.hasEOL) {
                    container.append(paragraph)
                    paragraph = doc.createElement('p')
                } else {
                    paragraph.append(doc.createTextNode(' '))
                }
            }
            if (paragraph.textContent.trim()) container.append(paragraph)
            doc.body.append(container)
            docCache.set(i, doc)
            return doc
        },
        size: 1000,
    }))
    book.isExternal = uri => /^\w+:/i.test(uri)
    book.resolveHref = async href => {
        const parsed = JSON.parse(href)
        const index = await resolvePageIndex(parsed)
        return { index }
    }
    book.splitTOCHref = async href => {
        const parsed = JSON.parse(href)
        const index = await resolvePageIndex(parsed)
        return [index, null]
    }
    book.getTOCFragment = doc => doc.documentElement
    book.getCover = async () => renderPage(await pdf.getPage(1), true)
    book.destroy = () => pdf.destroy()
    return book
}
