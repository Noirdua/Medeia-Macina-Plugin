import './foliate/view.js'
import { createTOCView } from './foliate/ui/tree.js'
import { createMenu } from './foliate/ui/menu.js'
import { Overlayer } from './foliate/overlayer.js'
import { ReaderControls } from './foliate/reader-controls.js'

const getCSS = ({ spacing, justify, hyphenate, fontScale = 100 }) => `
    @namespace epub "http://www.idpf.org/2007/ops";
    html {
        color-scheme: light dark;
        font-size: ${Number(fontScale) || 100}%;
    }
    /* https://github.com/whatwg/html/issues/5426 */
    @media (prefers-color-scheme: dark) {
        a:link {
            color: lightblue;
        }
    }
    p, li, blockquote, dd {
        line-height: ${spacing};
        text-align: ${justify ? 'justify' : 'start'};
        -webkit-hyphens: ${hyphenate ? 'auto' : 'manual'};
        hyphens: ${hyphenate ? 'auto' : 'manual'};
        -webkit-hyphenate-limit-before: 3;
        -webkit-hyphenate-limit-after: 2;
        -webkit-hyphenate-limit-lines: 2;
        hanging-punctuation: allow-end last;
        widows: 2;
    }
    /* prevent the above from overriding the align attribute */
    [align="left"] { text-align: left; }
    [align="right"] { text-align: right; }
    [align="center"] { text-align: center; }
    [align="justify"] { text-align: justify; }

    pre {
        white-space: pre-wrap !important;
    }
    aside[epub|type~="endnote"],
    aside[epub|type~="footnote"],
    aside[epub|type~="note"],
    aside[epub|type~="rearnote"] {
        display: none;
    }
`

const $ = document.querySelector.bind(document)

const locales = 'en'
const percentFormat = new Intl.NumberFormat(locales, { style: 'percent' })
const listFormat = new Intl.ListFormat(locales, { style: 'short', type: 'conjunction' })

const formatLanguageMap = x => {
    if (!x) return ''
    if (typeof x === 'string') return x
    const keys = Object.keys(x)
    return x[keys[0]]
}

const formatOneContributor = contributor => typeof contributor === 'string'
    ? contributor : formatLanguageMap(contributor?.name)

const formatContributor = contributor => Array.isArray(contributor)
    ? listFormat.format(contributor.map(formatOneContributor))
    : formatOneContributor(contributor)

let readerSettings = {}
const READER_PREFS_KEY = 'medeia-reader-prefs'
const readReaderPrefs = () => {
    try {
        const data = JSON.parse(localStorage.getItem(READER_PREFS_KEY) || '{}')
        return data && typeof data === 'object' ? data : {}
    } catch { return {} }
}
const saveReaderPref = (key, value) => {
    try {
        const data = readReaderPrefs()
        data[key] = value
        localStorage.setItem(READER_PREFS_KEY, JSON.stringify(data))
    } catch {}
}

const applyReaderTheme = theme => {
    const chosen = ['light', 'dark', 'sepia'].includes(String(theme || '').toLowerCase())
        ? String(theme).toLowerCase()
        : (window.matchMedia?.('(prefers-color-scheme: dark)').matches ? 'dark' : 'light')
    document.documentElement.style.colorScheme = chosen === 'dark' ? 'dark' : 'light'
    document.body.style.background = chosen === 'sepia' ? '#f4ecd8' : chosen === 'dark' ? '#111315' : '#ffffff'
    document.body.style.color = chosen === 'sepia' ? '#3b2f1e' : chosen === 'dark' ? '#e6e6e6' : '#111111'
    document.documentElement.dataset.readerTheme = chosen
}

class Reader {
    #tocView
    annotations = new Map()
    annotationsByValue = new Map()
    isPdf = false
    pdfZoomMode = 'fit'
    pdfZoom = 1
    menu = null
    closeSideBar() {
        $('#dimming-overlay').classList.remove('show')
        $('#side-bar').classList.remove('show')
    }
    applyStyles() {
        this.view?.renderer.setStyles?.(getCSS(this.style))
    }
    setFontScale(nextScale) {
        const scale = Math.max(70, Math.min(200, Math.round(Number(nextScale) || 100)))
        this.style.fontScale = scale
        readerSettings.font_scale = scale
        saveReaderPref('font_scale', scale)
        const label = $('#font-size-label')
        if (label) label.textContent = `${scale}%`
        this.applyStyles()
    }
    adjustFontScale(delta) {
        this.setFontScale((Number(this.style.fontScale) || 100) + delta)
    }
    updatePdfZoomLabel() {
        const label = $('#pdf-zoom-label')
        if (!label) return
        label.textContent = this.pdfZoomMode === 'fit'
            ? 'Fit'
            : `${Math.round(this.pdfZoom * 100)}%`
    }
    configurePdfMode(isPdf) {
        this.isPdf = Boolean(isPdf)
        document.body.classList.toggle('pdf-mode', this.isPdf)
        if (this.menu?.groups) {
            for (const name of ['fontSize', 'spacing', 'layout']) {
                const group = this.menu.groups[name]
                if (group?.element) group.element.style.display = this.isPdf ? 'none' : ''
            }
        }
        this.pdfZoomMode = 'fit'
        this.pdfZoom = 1
        if (this.isPdf) {
            const renderer = this.view?.renderer
            if (renderer) {
                renderer.addEventListener('zoomchange', event => {
                    const scale = Number(event.detail?.scale)
                    if (!Number.isFinite(scale)) return
                    this.pdfZoomMode = 'custom'
                    this.pdfZoom = scale
                    this.updatePdfZoomLabel()
                })
                renderer.setAttribute('zoom', 'fit-page')
            }
        }
        this.updatePdfZoomLabel()
    }
    adjustPdfZoom(direction) {
        if (!this.isPdf) return
        const renderer = this.view?.renderer
        if (!renderer) return
        if (this.pdfZoomMode === 'fit' || !Number.isFinite(this.pdfZoom)) {
            this.pdfZoom = Number(renderer.currentScale) || 1
            this.pdfZoomMode = 'custom'
        }
        const factor = direction > 0 ? 1.2 : 1 / 1.2
        this.pdfZoom = Math.max(0.25, Math.min(8, this.pdfZoom * factor))
        renderer.setAttribute('zoom', String(this.pdfZoom))
        this.updatePdfZoomLabel()
    }
    resetPdfZoom() {
        if (!this.isPdf) return
        this.pdfZoomMode = 'fit'
        this.pdfZoom = 1
        this.view?.renderer?.setAttribute('zoom', 'fit-page')
        this.updatePdfZoomLabel()
    }
    handlePdfResize() {
        if (!this.isPdf) return
        this.view?.renderer?.rerender?.()
        if (this.pdfZoomMode === 'fit') this.updatePdfZoomLabel()
    }
    setBookSearchVisible(visible) {
        const resultsWrap = $('#search-results-wrap')
        const tocView = $('#toc-view')
        const tocSearchWrap = $('#toc-search-wrap')
        const tocEmpty = $('#toc-empty')
        if (resultsWrap) resultsWrap.style.display = visible ? 'flex' : 'none'
        if (tocView) tocView.style.display = visible ? 'none' : ''
        if (tocSearchWrap) tocSearchWrap.style.display = visible ? 'none' : ''
        if (visible && tocEmpty) tocEmpty.style.display = 'none'
    }
    clearBookSearch() {
        this.searchGeneration = (this.searchGeneration || 0) + 1
        if (this.searchTimer) {
            clearTimeout(this.searchTimer)
            this.searchTimer = null
        }
        try { this.view?.clearSearch?.() } catch {}
        const results = $('#search-results')
        if (results) results.replaceChildren()
        this.searchGroups = new Map()
        const status = $('#search-status')
        if (status) status.textContent = ''
        this.setBookSearchVisible(false)
        const tocSearch = $('#toc-search')
        if (tocSearch && tocSearch.value.trim()) tocSearch.dispatchEvent(new Event('input'))
    }
    async runBookSearch(query) {
        const text = String(query || '').trim()
        if (!text) {
            this.clearBookSearch()
            return
        }
        if (!this.view) return
        const generation = (this.searchGeneration || 0) + 1
        this.searchGeneration = generation
        const resultsEl = $('#search-results')
        const statusEl = $('#search-status')
        if (resultsEl) resultsEl.replaceChildren()
        this.searchGroups = new Map()
        if (statusEl) statusEl.textContent = 'Searching…'
        this.setBookSearchVisible(true)
        try { this.view.clearSearch?.() } catch {}
        const options = {
            query: text,
            matchCase: Boolean($('#search-match-case')?.checked),
            matchWholeWords: Boolean($('#search-whole-words')?.checked),
            matchDiacritics: Boolean($('#search-match-diacritics')?.checked),
        }
        let count = 0
        try {
            const iterator = this.view.search(options)
            for await (const result of iterator) {
                if (generation !== this.searchGeneration) break
                if (result === 'done') {
                    if (statusEl) statusEl.textContent = count
                        ? `${count} result${count === 1 ? '' : 's'}`
                        : 'No matches found.'
                    break
                }
                if (result && typeof result.progress === 'number') {
                    if (statusEl) statusEl.textContent = `Searching… ${Math.round(result.progress * 100)}%`
                    continue
                }
                if (result?.subitems?.length) {
                    const groupLabel = result.label || 'Results'
                    let group = this.searchGroups.get(groupLabel)
                    if (!group) {
                        group = document.createElement('div')
                        group.className = 'search-group'
                        const heading = document.createElement('div')
                        heading.className = 'search-group-title'
                        heading.textContent = groupLabel
                        group.append(heading)
                        this.searchGroups.set(groupLabel, group)
                        resultsEl?.append(group)
                    }
                    for (const subitem of result.subitems) {
                        const excerpt = subitem.excerpt || {}
                        const button = document.createElement('button')
                        button.type = 'button'
                        button.className = 'search-result'
                        const pre = document.createElement('span')
                        pre.textContent = excerpt.pre || ''
                        const mark = document.createElement('mark')
                        mark.textContent = excerpt.match || ''
                        const post = document.createElement('span')
                        post.textContent = excerpt.post || ''
                        button.append(pre, mark, post)
                        button.title = subitem.cfi || ''
                        button.addEventListener('click', () => {
                            this.view.goTo(subitem.cfi).catch(error => console.error(error))
                            this.closeSideBar()
                        })
                        group.append(button)
                    }
                    count += result.subitems.length
                    if (statusEl) statusEl.textContent = `${count} result${count === 1 ? '' : 's'}`
                }
            }
        } catch (error) {
            if (generation === this.searchGeneration && statusEl) {
                statusEl.textContent = `Search failed: ${error?.message || error}`
            }
            console.error(error)
        }
    }
    constructor() {
        this.style = {
            spacing: parseFloat(readerSettings.line_spacing) || 1.4,
            justify: readerSettings.justify_text !== false,
            hyphenate: readerSettings.hyphenate !== false,
            fontScale: Number(readerSettings.font_scale) || 100,
        }
        applyReaderTheme(readerSettings.theme)
        $('#side-bar-button').addEventListener('click', () => {
            $('#dimming-overlay').classList.add('show')
            $('#side-bar').classList.add('show')
        })
        $('#dimming-overlay').addEventListener('click', () => this.closeSideBar())

        const menu = createMenu([
            {
                name: 'fontSize',
                label: 'Font Size',
                type: 'radio',
                items: [
                    ['Small (80%)', '80'],
                    ['Normal (100%)', '100'],
                    ['Large (120%)', '120'],
                    ['Extra Large (140%)', '140'],
                    ['Huge (160%)', '160'],
                ],
                onclick: value => this.setFontScale(Number(value)),
            },
            {
                name: 'spacing',
                label: 'Line Spacing',
                type: 'radio',
                items: [
                    ['Compact (1.2)', '1.2'],
                    ['Normal (1.4)', '1.4'],
                    ['Relaxed (1.6)', '1.6'],
                    ['Wide (1.8)', '1.8'],
                ],
                onclick: value => {
                    this.style.spacing = parseFloat(value) || 1.4
                    readerSettings.line_spacing = value
                    saveReaderPref('line_spacing', value)
                    this.applyStyles()
                },
            },
            {
                name: 'theme',
                label: 'Theme',
                type: 'radio',
                items: [
                    ['Auto', 'auto'],
                    ['Light', 'light'],
                    ['Dark', 'dark'],
                    ['Sepia', 'sepia'],
                ],
                onclick: value => {
                    readerSettings.theme = value
                    saveReaderPref('theme', value)
                    applyReaderTheme(value)
                },
            },
            {
                name: 'layout',
                label: 'Layout',
                type: 'radio',
                items: [
                    ['Paginated', 'paginated'],
                    ['Scrolled', 'scrolled'],
                ],
                onclick: value => {
                    this.view?.renderer.setAttribute('flow', value)
                    readerSettings.default_flow = value
                    saveReaderPref('default_flow', value)
                },
            },
        ])
        menu.element.classList.add('menu')
        this.menu = menu

        $('#menu-button').append(menu.element)
        $('#menu-button > button').addEventListener('click', () =>
            menu.element.classList.toggle('show'))
        const initialScale = String(Math.max(70, Math.min(200, Math.round(Number(this.style.fontScale) || 100))))
        const scaleChoices = ['80', '100', '120', '140', '160']
        const closestScale = scaleChoices.reduce((best, item) => (
            Math.abs(Number(item) - Number(initialScale)) < Math.abs(Number(best) - Number(initialScale)) ? item : best
        ), '100')
        menu.groups.fontSize?.select(closestScale)
        const spacingChoice = ['1.2', '1.4', '1.6', '1.8'].includes(String(readerSettings.line_spacing))
            ? String(readerSettings.line_spacing) : '1.4'
        menu.groups.spacing?.select(spacingChoice)
        menu.groups.theme?.select(['auto', 'light', 'dark', 'sepia'].includes(readerSettings.theme) ? readerSettings.theme : 'auto')
        menu.groups.layout.select(readerSettings.default_flow === 'scrolled' ? 'scrolled' : 'paginated')
        const label = $('#font-size-label')
        if (label) label.textContent = `${initialScale}%`
        $('#font-decrease')?.addEventListener('click', () => this.adjustFontScale(-10))
        $('#font-increase')?.addEventListener('click', () => this.adjustFontScale(10))
        $('#pdf-zoom-out')?.addEventListener('click', () => this.adjustPdfZoom(-1))
        $('#pdf-zoom-in')?.addEventListener('click', () => this.adjustPdfZoom(1))
        $('#pdf-fit')?.addEventListener('click', () => this.resetPdfZoom())
        window.addEventListener('resize', () => this.handlePdfResize())
        window.visualViewport?.addEventListener('resize', () => this.handlePdfResize())
    }
    async open(file) {
        this.view = document.createElement('foliate-view')
        document.body.append(this.view)
        await this.view.open(file)
        this.view.addEventListener('load', this.#onLoad.bind(this))
        this.view.addEventListener('relocate', this.#onRelocate.bind(this))

        const { book } = this.view
        this.configurePdfMode(book.format === 'pdf')
        book.transformTarget?.addEventListener('data', ({ detail }) => {
            detail.data = Promise.resolve(detail.data).catch(e => {
                console.error(new Error(`Failed to load ${detail.name}`, { cause: e }))
                return ''
            })
        })
        if (readerSettings.default_flow === 'scrolled') this.view.renderer.setAttribute('flow', 'scrolled')
        this.view.renderer.setStyles?.(getCSS(this.style))
        this.controls = new ReaderControls(this, readerSettings, (key, value) => {
            readerSettings[key] = value
            saveReaderPref(key, value)
        })
        this.view.renderer.next()
        this.view.addEventListener('draw-annotation', e => {
            const { draw, annotation } = e.detail
            if (annotation?.medeiaHighlight) draw(Overlayer.highlight, { color: annotation.color || '#f6d743' })
        })

        $('#header-bar').style.visibility = 'visible'
        $('#nav-bar').style.visibility = 'visible'
        $('#left-button').addEventListener('click', () => this.view.goLeft())
        $('#right-button').addEventListener('click', () => this.view.goRight())

        const slider = $('#progress-slider')
        slider.dir = book.dir
        slider.addEventListener('input', e =>
            this.view.goToFraction(parseFloat(e.target.value)))
        for (const fraction of this.view.getSectionFractions()) {
            const option = document.createElement('option')
            option.value = fraction
            $('#tick-marks').append(option)
        }

        document.addEventListener('keydown', this.#handleKeydown.bind(this))

        const title = formatLanguageMap(book.metadata?.title) || 'Untitled Book'
        document.title = title
        $('#side-bar-title').innerText = title
        $('#side-bar-author').innerText = formatContributor(book.metadata?.author)
        Promise.resolve(book.getCover?.())?.then(blob =>
            blob ? $('#side-bar-cover').src = URL.createObjectURL(blob) : null)

        const toc = book.toc
        if (toc) {
            this.#tocView = createTOCView(toc, href => {
                this.view.goTo(href).catch(e => console.error(e))
                this.closeSideBar()
            })
            $('#toc-view').append(this.#tocView.element)
            const searchInput = $('#toc-search')
            const emptyNotice = $('#toc-empty')
            const filterChapters = () => {
                const query = searchInput.value.trim().toLowerCase()
                const filterItem = li => {
                    const own = li.querySelector(':scope > a, :scope > span')
                    const ownMatch = !query || (own?.textContent || '').toLowerCase().includes(query)
                    let childMatch = false
                    for (const child of li.querySelectorAll(':scope > ol > li')) {
                        if (filterItem(child)) childMatch = true
                    }
                    const visible = ownMatch || childMatch
                    li.style.display = visible ? '' : 'none'
                    if (query && childMatch && own) own.setAttribute('aria-expanded', 'true')
                    return visible
                }
                const rootItems = Array.from(document.querySelectorAll('#toc-view > ol > li'))
                let anyVisible = false
                for (const item of rootItems) {
                    if (filterItem(item)) anyVisible = true
                }
                if (emptyNotice) emptyNotice.style.display = anyVisible || !query ? 'none' : 'block'
            }
            searchInput.addEventListener('input', filterChapters)
            searchInput.addEventListener('keydown', event => {
                if (event.key === 'Escape') {
                    searchInput.value = ''
                    filterChapters()
                }
            })
        } else {
            const searchWrap = $('#toc-search-wrap')
            if (searchWrap) searchWrap.style.display = 'none'
        }

        const bookSearch = $('#book-search')
        const rerunBookSearch = () => {
            if (this.searchTimer) clearTimeout(this.searchTimer)
            this.searchTimer = null
            void this.runBookSearch(bookSearch?.value || '')
        }
        if (bookSearch) {
            bookSearch.addEventListener('input', () => {
                if (this.searchTimer) clearTimeout(this.searchTimer)
                const value = bookSearch.value.trim()
                if (!value) {
                    this.clearBookSearch()
                    return
                }
                this.searchTimer = setTimeout(() => {
                    this.searchTimer = null
                    void this.runBookSearch(bookSearch.value)
                }, 350)
            })
            bookSearch.addEventListener('keydown', event => {
                if (event.key === 'Enter') {
                    event.preventDefault()
                    rerunBookSearch()
                } else if (event.key === 'Escape') {
                    event.preventDefault()
                    bookSearch.value = ''
                    this.clearBookSearch()
                }
            })
        }
        for (const id of ['search-match-case', 'search-whole-words', 'search-match-diacritics']) {
            $(`#${id}`)?.addEventListener('change', () => {
                if (bookSearch?.value.trim()) rerunBookSearch()
            })
        }

        // load and show highlights embedded in the file by Calibre
        const bookmarks = await book.getCalibreBookmarks?.()
        if (bookmarks) {
            const { fromCalibreHighlight } = await import('./foliate/epubcfi.js')
            for (const obj of bookmarks) {
                if (obj.type === 'highlight') {
                    const value = fromCalibreHighlight(obj)
                    const color = obj.style.which
                    const note = obj.notes
                    const annotation = { value, color, note }
                    const list = this.annotations.get(obj.spine_index)
                    if (list) list.push(annotation)
                    else this.annotations.set(obj.spine_index, [annotation])
                    this.annotationsByValue.set(value, annotation)
                }
            }
            this.view.addEventListener('create-overlay', e => {
                const { index } = e.detail
                const list = this.annotations.get(index)
                if (list) for (const annotation of list)
                    this.view.addAnnotation(annotation)
            })
            this.view.addEventListener('draw-annotation', e => {
                const { draw, annotation } = e.detail
                const { color } = annotation
                draw(Overlayer.highlight, { color })
            })
            this.view.addEventListener('show-annotation', e => {
                const annotation = this.annotationsByValue.get(e.detail.value)
                if (annotation?.note) alert(annotation.note)
            })
        }
    }
    #handleKeydown(event) {
        const k = event.key
        if (event.target instanceof HTMLElement && ['INPUT', 'TEXTAREA', 'SELECT'].includes(event.target.tagName)) return
        if (k === 'ArrowLeft' || k === 'h') this.view.goLeft()
        else if (k === 'ArrowRight' || k === 'l') this.view.goRight()
        else if (k === '+' || k === '=') {
            if (this.isPdf) this.adjustPdfZoom(1)
            else this.adjustFontScale(10)
        } else if (k === '-' || k === '_') {
            if (this.isPdf) this.adjustPdfZoom(-1)
            else this.adjustFontScale(-10)
        } else if (this.isPdf && k === '0') this.resetPdfZoom()
        else if (this.isPdf && !event.ctrlKey && !event.metaKey && !event.altKey) {
            const key = k.toLowerCase()
            const step = 90
            if (key === 'a') this.view?.renderer?.panBy?.(-step, 0)
            else if (key === 'd') this.view?.renderer?.panBy?.(step, 0)
            else if (key === 'w') this.view?.renderer?.panBy?.(0, -step)
            else if (key === 's') this.view?.renderer?.panBy?.(0, step)
        }
    }
    #onLoad({ detail: { doc } }) {
        doc.addEventListener('keydown', this.#handleKeydown.bind(this))
    }
    #onRelocate({ detail }) {
        const { fraction, location, section, tocItem, pageItem } = detail
        const percent = percentFormat.format(fraction || 0)
        const loc = pageItem
            ? `Page ${pageItem.label}`
            : `Loc ${location?.current ?? 0}`
        const slider = $('#progress-slider')
        slider.style.visibility = 'visible'
        slider.value = fraction
        slider.title = `${percent} · ${loc}`
        const indicator = $('#page-indicator')
        if (indicator) {
            if (this.view?.book?.format === 'pdf' && section?.total) {
                const pageLabel = pageItem?.label
                indicator.textContent = pageLabel
                    ? `Page ${pageLabel} of ${section.total}`
                    : `Page ${(section.current ?? 0) + 1} of ${section.total}`
            } else if (pageItem?.label) {
                indicator.textContent = `Page ${pageItem.label}`
            } else if (location?.total) {
                indicator.textContent = `${(location.current ?? 0) + 1} / ${location.total}`
            } else {
                indicator.textContent = percent
            }
        }
        if (indicator && indicator.textContent && !indicator.textContent.includes('%') && Number.isFinite(fraction)) {
            indicator.textContent += ' · ' + percent
        }
        if (tocItem?.href) this.#tocView?.setCurrentHref?.(tocItem.href)
    }
}

const open = async file => {
    document.body.removeChild($('#drop-target'))
    const reader = new Reader()
    globalThis.reader = reader
    await reader.open(file)
}

const dragOverHandler = e => e.preventDefault()
const dropHandler = e => {
    e.preventDefault()
    const item = Array.from(e.dataTransfer.items)
        .find(item => item.kind === 'file')
    if (item) {
        const entry = item.webkitGetAsEntry()
        open(entry.isFile ? item.getAsFile() : entry).catch(e => console.error(e))
    }
}
const dropTarget = $('#drop-target')
dropTarget.addEventListener('drop', dropHandler)
dropTarget.addEventListener('dragover', dragOverHandler)

$('#file-input').addEventListener('change', e =>
    open(e.target.files[0]).catch(e => console.error(e)))
$('#file-button').addEventListener('click', () => $('#file-input').click())

const fetchBookSource = async url => {
    let lastError = null
    for (let attempt = 0; attempt < 3; attempt++) {
        try {
            const response = await fetch(url, { cache: 'no-store' })
            if (!response.ok) {
                let detail = ''
                try {
                    const text = await response.text()
                    try {
                        const parsed = JSON.parse(text)
                        detail = parsed?.error || ''
                    } catch {
                        detail = text.trim().slice(0, 160)
                    }
                } catch {}
                throw new Error(`Could not load book (${response.status}${detail ? `: ${detail}` : ''})`)
            }
            return response
        } catch (error) {
            lastError = error
            if (attempt < 2) {
                await new Promise(resolve => setTimeout(resolve, 700 * (attempt + 1)))
            }
        }
    }
    throw lastError
}

const fetchRange = async (url, start, end) => {
    let lastError = null
    for (let attempt = 0; attempt < 3; attempt++) {
        try {
            const headers = {}
            if (end > start) headers.Range = `bytes=${start}-${end - 1}`
            const response = await fetch(url, { headers, cache: 'no-store' })
            if (!response.ok && response.status !== 206) {
                let detail = ''
                try {
                    const text = await response.text()
                    detail = text.trim().slice(0, 160)
                } catch {}
                throw new Error(`Could not load book (${response.status}${detail ? `: ${detail}` : ''})`)
            }
            return response
        } catch (error) {
            lastError = error
            if (attempt < 2) await new Promise(resolve => setTimeout(resolve, 700 * (attempt + 1)))
        }
    }
    throw lastError
}

const createRangeFile = async (url, filename, mime) => {
    const probe = await fetchRange(url, 0, 1)
    let total = 0
    const contentRange = probe.headers.get('Content-Range') || ''
    const match = /\/(\d+)\s*$/.exec(contentRange)
    if (match) {
        total = Number(match[1])
        try { await probe.arrayBuffer() } catch {}
    } else {
        const buffer = await probe.arrayBuffer()
        total = buffer.byteLength
    }
    if (!total) throw new Error('Could not determine PDF size.')
    return {
        name: filename,
        size: total,
        type: mime || probe.headers.get('Content-Type') || 'application/pdf',
        slice(start, end) {
            const from = Math.max(0, Number(start) || 0)
            const to = Math.max(from, Math.min(total, Number(end) || 0))
            return {
                async arrayBuffer() {
                    if (to <= from) return new ArrayBuffer(0)
                    const response = await fetchRange(url, from, to)
                    const buffer = await response.arrayBuffer()
                    if (response.status === 200) return buffer.slice(from, to)
                    return buffer
                },
            }
        },
    }
}


const escapeHtml = value => String(value ?? '').replace(/[&<>"']/g, ch => ({
    '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;',
}[ch]))

const showReaderMessage = (heading, detail) => {
    dropTarget.style.visibility = 'visible'
    dropTarget.innerHTML = `<div><h1>${escapeHtml(heading)}</h1><p style="max-width:34em;margin:0.5em auto;padding:0 16px;overflow-wrap:anywhere">${escapeHtml(detail)}</p></div>`
}

const waitForDjvuConversion = async src => {
    const statusUrl = new URL(src, location.href)
    if (!/\/reader\/file\/?$/.test(statusUrl.pathname)) {
        throw new Error('DjVu books can only be opened through the Medeia API reader.')
    }
    statusUrl.pathname = statusUrl.pathname.replace(/\/reader\/file\/?$/, '/reader/djvu-status')
    let first = true
    const started = Date.now()
    for (;;) {
        if (first) statusUrl.searchParams.set('retry', '1')
        else statusUrl.searchParams.delete('retry')
        let response
        try {
            response = await fetch(statusUrl.toString(), { cache: 'no-store' })
        } catch (error) {
            throw new Error(`Could not reach the API to convert this DjVu book: ${error?.message || error}`)
        }
        first = false
        let data = {}
        try { data = await response.json() } catch {}
        if (response.status === 404 && !data?.state) {
            throw new Error('This Medeia API does not support DjVu yet. Update the API and the foliate plugin.')
        }
        if (data?.state === 'ready') {
            showReaderMessage('Opening book…', '')
            return
        }
        if (data?.state === 'error' || (!response.ok && data?.state !== 'converting')) {
            throw new Error(data?.error || `Could not convert this DjVu book (${response.status}).`)
        }
        const page = Number(data?.page) || 0
        const pages = Number(data?.pages) || 0
        const seconds = Math.round((Date.now() - started) / 1000)
        const progress = pages ? `page ${Math.min(pages, Math.max(1, page))} of ${pages}` : 'starting'
        showReaderMessage('Converting DjVu…', `Preparing this book for the reader (${progress}, ${seconds}s). Large books can take a while; the result is cached for next time.`)
        await new Promise(resolve => setTimeout(resolve, 1000))
    }
}

const params = new URLSearchParams(location.search)
const src = params.get('src') || params.get('url')
const filename = params.get('filename') || 'book.epub'
const mime = params.get('mime') || ''
const readerTitle = params.get('title') || ''
if (src) {
    ;(async () => {
        try {
            const parsedSrc = new URL(src, location.href)
            const apiToken = parsedSrc.searchParams.get('token') || ''
            const configResponse = await fetch(`${parsedSrc.origin}/reader/config?token=${encodeURIComponent(apiToken)}`)
            if (configResponse.ok) {
                const configData = await configResponse.json().catch(() => ({}))
                if (configData && configData.settings) readerSettings = configData.settings
            }
        } catch {
            readerSettings = {}
        }
        readerSettings = { ...(readerSettings || {}), ...readReaderPrefs() }
        const directFallbackUrl = () => {
            try {
                const value = new URL(src, location.href).searchParams.get('url') || ''
                return /^https?:\/\//i.test(value) ? value : ''
            } catch {
                return ''
            }
        }
        let lowerName = String(filename || '').toLowerCase()
        let readerMime = String(mime || '')
        const isDjvu = lowerName.endsWith('.djvu') || lowerName.endsWith('.djv')
            || readerMime.toLowerCase().includes('djvu')
        if (isDjvu) {
            // DjVu is converted to PDF by the API (DjVuLibre) and then opened
            // with the normal PDF reader and its usual controls.
            await waitForDjvuConversion(src)
            readerMime = 'application/pdf'
            lowerName = lowerName.replace(/\.djvu?$/, '') + '.pdf'
        }
        const isPdf = readerMime.toLowerCase() === 'application/pdf'
            || lowerName.endsWith('.pdf')
        if (isPdf) {
            // Load PDFs through byte-range requests instead of one large fetch.
            // This keeps the initial transfer tiny and lets PDF.js stream pages.
            let rangeFile
            try {
                rangeFile = await createRangeFile(src, filename, mime || 'application/pdf')
            } catch (proxyError) {
                const direct = directFallbackUrl()
                if (direct) {
                    try {
                        rangeFile = await createRangeFile(direct, filename, mime || 'application/pdf')
                    } catch {
                        throw proxyError
                    }
                } else {
                    throw proxyError
                }
            }
            const { makeBook } = await import('./foliate/view.js')
            await open(await makeBook(rangeFile))
            if (isDjvu && readerTitle) document.title = readerTitle
        } else {
            let response
            try {
                response = await fetchBookSource(src)
            } catch (proxyError) {
                const direct = directFallbackUrl()
                if (direct) {
                    try {
                        response = await fetchBookSource(direct)
                    } catch {
                        throw proxyError
                    }
                } else {
                    throw proxyError
                }
            }
            const blob = await response.blob()
            const file = new File([blob], filename, { type: mime || blob.type || '' })
            await open(file)
        }
        if (readerTitle) document.title = readerTitle
        if (globalThis.reader) setupBookmarks(globalThis.reader)
    })().catch(error => {
        console.error(error)
        dropTarget.style.visibility = 'visible'
        dropTarget.innerHTML = `<div><h1>Could not open book</h1><p>${String(error?.message || error)}</p></div>`
    })
} else {
    dropTarget.style.visibility = 'visible'
}

// ---- Bookmarks -------------------------------------------------------------
// Bookmarks and the last-read position are stored in the Hydrus note
// "bookmarks" (JSON) for Hydrus books, and in this browser otherwise.
import {
    addBookmark, bookmarkAt, bookIdentity, defaultLabel, emptyState, localStorageKey,
    mergeStates, normalizeState, nowIso, parseNote, removeBookmark, renameBookmark, setPosition,
} from './foliate/bookmarks.js'
import { ReaderNotes } from './foliate/reader-notes.js'
import { ReaderClips } from './foliate/reader-clips.js'
import { explicitTarget, openExplicitTarget, openedMessage, reached } from './foliate/reader-jump.js'

class BookmarkStore {
    constructor(identity) {
        this.identity = identity
        this.state = emptyState()
        this.remote = Boolean(identity.hash)
        this.remoteOk = false
        this.message = ''
        this.saveTimer = null
        this.saving = null
        this.dirty = false
        this.listeners = new Set()
    }
    get storageKey() { return localStorageKey(this.identity.key) }
    onChange(fn) { this.listeners.add(fn) }
    emit() { for (const fn of this.listeners) { try { fn(this) } catch (e) { console.error(e) } } }
    readLocal() {
        try {
            const raw = localStorage.getItem(this.storageKey)
            return raw ? parseNote(raw) : null
        } catch { return null }
    }
    writeLocal() {
        try { localStorage.setItem(this.storageKey, JSON.stringify(this.state)) } catch {}
    }
    endpoint(extra = '') {
        const base = this.identity.origin || location.origin
        return base + '/reader/bookmarks' + extra
    }
    headers(json = false) {
        const headers = {}
        if (this.identity.token) headers['X-Medeia-Token'] = this.identity.token
        if (json) headers['Content-Type'] = 'application/json'
        return headers
    }
    async load() {
        const local = this.readLocal()
        if (local) this.state = local
        if (this.remote) {
            try {
                const query = new URLSearchParams({ hash: this.identity.hash })
                if (this.identity.instance) query.set('instance', this.identity.instance)
                const response = await fetch(this.endpoint('?' + query.toString()), { headers: this.headers(), cache: 'no-store' })
                if (response.status === 404) throw new Error('This Medeia API cannot store bookmarks in Hydrus yet. Update the API and the foliate plugin.')
                const data = await response.json().catch(() => ({}))
                if (!response.ok || data?.ok === false) throw new Error(data?.error || ('Could not load bookmarks (' + response.status + ').'))
                if (data.available) {
                    this.remoteOk = true
                    this.state = mergeStates(data.data, local || emptyState())
                    this.message = 'Saved in the Hydrus note "bookmarks".'
                } else {
                    this.remote = false
                    this.message = (data.message || 'Hydrus is not available.') + ' Bookmarks are kept in this browser.'
                }
            } catch (error) {
                this.remoteOk = false
                this.message = (error?.message || 'Could not reach Hydrus.') + ' Bookmarks are kept in this browser for now.'
            }
        } else {
            this.message = 'This book is not a Hydrus file, so bookmarks are kept in this browser.'
        }
        this.writeLocal()
        this.emit()
        return this.state
    }
    update(next) {
        this.state = normalizeState(next)
        this.dirty = true
        this.writeLocal()
        this.emit()
        this.scheduleSave()
    }
    scheduleSave(delay = 800) {
        if (!this.remote) return
        if (this.saveTimer) clearTimeout(this.saveTimer)
        this.saveTimer = setTimeout(() => { this.saveTimer = null; void this.save() }, delay)
    }
    async save() {
        if (!this.remote || !this.dirty) return
        if (this.saving) { await this.saving; if (this.dirty) return this.save(); return }
        this.dirty = false
        const snapshot = this.state
        this.saving = (async () => {
            try {
                const response = await fetch(this.endpoint(), {
                    method: 'POST',
                    headers: this.headers(true),
                    body: JSON.stringify({ hash: this.identity.hash, instance: this.identity.instance, data: snapshot }),
                    keepalive: true,
                })
                const data = await response.json().catch(() => ({}))
                if (!response.ok || data?.ok === false) throw new Error(data?.error || ('Could not save bookmarks (' + response.status + ').'))
                if (data.available) {
                    this.remoteOk = true
                    // Merge the server result with anything changed while saving.
                    this.state = mergeStates(data.data, this.state)
                    this.message = 'Saved in the Hydrus note "bookmarks".'
                } else {
                    this.remoteOk = false
                    this.message = (data.message || 'Hydrus is not available.') + ' Bookmarks are kept in this browser.'
                }
                this.writeLocal()
            } catch (error) {
                this.remoteOk = false
                this.dirty = true
                this.message = (error?.message || 'Could not save to Hydrus.') + ' Bookmarks are kept in this browser and retried later.'
                this.scheduleSave(15000)
            } finally {
                this.saving = null
                this.emit()
            }
        })()
        await this.saving
        if (this.dirty && this.remoteOk) this.scheduleSave()
    }
    flush() {
        if (this.saveTimer) { clearTimeout(this.saveTimer); this.saveTimer = null }
        if (!this.remote || !this.dirty) return
        try {
            const query = new URLSearchParams({ hash: this.identity.hash })
            if (this.identity.instance) query.set('instance', this.identity.instance)
            const body = JSON.stringify({ hash: this.identity.hash, instance: this.identity.instance, data: this.state })
            fetch(this.endpoint('?' + query.toString()), {
                method: 'POST', headers: this.headers(true), body, keepalive: true,
            }).catch(() => {})
        } catch {}
    }
}

const bookmarkSnippet = range => {
    try {
        if (!range) return ''
        const doc = range.startContainer?.ownerDocument
        if (!doc) return ''
        const probe = range.cloneRange()
        probe.collapse(true)
        const end = doc.createRange()
        end.selectNodeContents(doc.body || doc.documentElement)
        probe.setEnd(end.endContainer, end.endOffset)
        return String(probe.toString() || '').replace(/\s+/g, ' ').trim().slice(0, 160)
    } catch { return '' }
}

class BookmarksUI {
    constructor(reader, store) {
        this.reader = reader
        this.store = store
        this.last = null
        this.ready = false
        this.userMoved = false
        this.positionTimer = null
        this.toastTimer = null
    }
    location() {
        const last = this.reader.view?.lastLocation
        return last?.cfi || ''
    }
    describe() {
        const last = this.reader.view?.lastLocation || {}
        const book = this.reader.view?.book
        const isPdf = book?.format === 'pdf'
        let page = ''
        if (isPdf && last.section) page = 'Page ' + ((last.section.current ?? 0) + 1)
        else if (last.pageItem?.label) page = 'Page ' + last.pageItem.label
        const chapter = String(last.tocItem?.label || '').trim()
        const percent = typeof last.fraction === 'number' ? Math.round(last.fraction * 100) + '%' : ''
        return { chapter, page, percent, fraction: last.fraction, snippet: bookmarkSnippet(last.range), isPdf }
    }
    labelFor(snippet = '') {
        const info = this.describe()
        return defaultLabel({ chapter: info.chapter, page: info.page, snippet, percent: info.percent })
    }
    placeText() {
        const info = this.describe()
        return info.page || info.chapter || info.percent
    }
    init() {
        const toggle = $('#bookmark-toggle')
        const listButton = $('#bookmarks-button')
        toggle?.addEventListener('click', () => this.toggleCurrent())
        listButton?.addEventListener('click', () => this.togglePanel())
        $('#bookmarks-close')?.addEventListener('click', () => this.closePanel())
        $('#bookmarks-add')?.addEventListener('click', () => {
            const existing = bookmarkAt(this.store.state, this.location())
            if (existing) this.store.update(removeBookmark(this.store.state, existing.id))
            else this.addCurrent(true)
        })
        $('#resume-toast-close')?.addEventListener('click', () => this.hideToast())
        $('#resume-toast-start')?.addEventListener('click', () => {
            this.hideToast()
            this.reader.view?.goToFraction(0).catch(e => console.error(e))
        })
        document.addEventListener('pointerdown', event => {
            const panel = $('#bookmarks-panel')
            if (!panel?.classList.contains('show')) return
            if (panel.contains(event.target) || listButton?.contains(event.target)) return
            this.closePanel()
        })
        document.addEventListener('keydown', event => {
            if (event.key === 'Escape') this.closePanel()
        })
        this.store.onChange(() => this.render())
        window.addEventListener('pagehide', () => { this.recordPosition(true); this.store.flush() })
        document.addEventListener('visibilitychange', () => {
            if (document.visibilityState === 'hidden') { this.recordPosition(true); this.store.flush() }
        })
        this.render()
    }
    watchExplicitInput() {
        // Only real user input ends the hold on the saved reading position.
        const mark = event => {
            if (!event.isTrusted) return
            const target = event.target
            const type = event.type
            if (type === 'keydown') {
                const k = event.key
                if (!['ArrowLeft','ArrowRight','ArrowUp','ArrowDown','PageUp','PageDown','Home','End',' ','h','l','Enter'].includes(k)) return
                const el = target?.closest ? target : null
                if (el?.closest?.('input:not(#progress-slider), textarea, select')) return
            } else if (type === 'pointerdown' || type === 'touchstart' || type === 'click') {
                // Wait to see whether this interaction actually navigates.
                this.explicitInputAt = Date.now()
                return
            }
            this.explicitInputAt = Date.now()
            if (type === 'wheel' || type === 'touchmove' || type === 'keydown') {
                if (this.initialOpening) this.userMoved = true
                this.releaseExplicitHold()
            }
        }
        const attach = doc => {
            if (!doc || doc.__medeiaExplicitInput) return
            doc.__medeiaExplicitInput = true
            for (const type of ['pointerdown','touchstart','touchmove','wheel','keydown','click'])
                doc.addEventListener(type, mark, { capture: true, passive: true })
        }
        this.attachInputDocs = () => {
            for (const c of this.reader.view?.renderer?.getContents?.() || []) attach(c.doc)
        }
        attach(document)
        this.reader.view?.addEventListener('load', e => attach(e.detail?.doc))
        this.attachInputDocs()
    }
    releaseExplicitHold() {
        if (!this.explicitHold) return
        if (this.resumePending) this.cancelExplicit = true
        this.explicitHold = false
        this.explicitCandidate = null
        this.userMoved = true
    }
    async start() {
        const params = new URLSearchParams(location.search)
        const hasExplicit = Boolean(params.get('goto')) || params.has('goto_page') || params.has('goto_fraction')
        if (hasExplicit) {
            this.explicitHold = true
            this.resumePending = true
            this.watchExplicitInput()
        }
        else {
            this.initialOpening = true
            this.watchExplicitInput()
        }
        try {
            await this.store.load()
            await this.startNormal()
        } finally {
            this.initialOpening = false
        }
    }
    async startNormal() {
        this.ready = true
        const target = explicitTarget(location.search, this.store.state)
        if (target) {
            this.resumePending = true
            let candidate = null
            try {
                this.resuming = true
                candidate = await openExplicitTarget(this, target)
            } catch (error) {
                console.error('Could not open the requested location', error)
            } finally {
                this.resuming = false
                this.resumePending = false
            }
            this.explicitCandidate = candidate
            const message = candidate ? openedMessage(this, target) : 'Could not open the saved location.'
            this.showToast(message)
            if (candidate) {
                const view = this.reader.view
                try {
                    view?.animate?.([
                        { boxShadow: 'inset 0 0 0 4px rgba(255, 196, 0, .9)' },
                        { boxShadow: 'inset 0 0 0 4px rgba(255, 196, 0, 0)' },
                    ], { duration: 1200 })
                } catch {}
            }
            this.explicitDone = true
            this.render()
            return
        }
        const position = this.store.state.position
        if (position?.location && !this.userMoved && (position.fraction ?? 0) > 0.001) {
            this.resumePending = true
            try {
                if (await this.resumeTo(position)) this.showToast()
            } catch (error) {
                console.error('Could not resume reading position', error)
            } finally {
                this.resumePending = false
            }
        }
        this.render()
    }
    // Resolves once the book has rendered its first location.
    waitForFirstRelocate(timeout = 8000) {
        const view = this.reader.view
        if (!view) return Promise.resolve()
        if (view.lastLocation?.cfi) return Promise.resolve()
        return new Promise(resolve => {
            const done = () => { clearTimeout(timer); view.removeEventListener('relocate', done); resolve() }
            const timer = setTimeout(done, timeout)
            view.addEventListener('relocate', done)
        })
    }
    async resumeTo(position) {
        const view = this.reader.view
        if (!view) return false
        await this.waitForFirstRelocate()
        this.resuming = true
        try {
            return await this.resumeAttempts(position)
        } finally {
            this.resuming = false
        }
    }
    async resumeAttempts(position) {
        const view = this.reader.view
        const target = position.location
        const fraction = typeof position.fraction === 'number' ? position.fraction : null
        const before = view.lastLocation?.cfi || ''
        const sleep = ms => new Promise(r => setTimeout(r, ms))
        // The paginator ignores navigation while it is still settling after the
        // first render, so retry until the location actually changes.
        for (let attempt = 0; attempt < 12; attempt++) {
            if (this.userMoved) return false
            try {
                if (attempt > 0 && attempt % 4 === 3 && fraction !== null && fraction > 0.001) {
                    await view.goToFraction(fraction)
                } else {
                    await view.goTo(target)
                }
            } catch (error) {
                console.warn('Could not resume reading position', error)
            }
            await sleep(250)
            const now = view.lastLocation?.cfi || ''
            if (now && now !== before) return true
            // Already at the saved spot (for example the start of the book).
            if (now && fraction !== null && Math.abs((view.lastLocation?.fraction ?? -1) - fraction) < 0.002 && attempt >= 2) return true
            await sleep(250)
        }
        if (fraction !== null && fraction > 0.001) {
            try {
                await view.goToFraction(fraction)
                await sleep(300)
                const now = view.lastLocation?.cfi || ''
                if (now && now !== before) return true
            } catch (error) {
                console.warn('Could not resume reading position', error)
            }
        }
        return false
    }
    showToast(message = '') {
        const toast = $('#resume-toast')
        if (!toast) return
        const text = $('#resume-toast-text')
        if (text) text.textContent = message || 'Resumed where you left off.'
        const start = $('#resume-toast-start')
        if (start) start.hidden = Boolean(message)
        toast.classList.add('show')
        if (this.toastTimer) clearTimeout(this.toastTimer)
        this.toastTimer = setTimeout(() => this.hideToast(), 8000)
    }
    hideToast() {
        $('#resume-toast')?.classList.remove('show')
        if (this.toastTimer) { clearTimeout(this.toastTimer); this.toastTimer = null }
    }
    onRelocate() {
        this.attachInputDocs?.()
        if (this.reader.controls?.suppressingLayout) {
            this.renderToggle()
            return
        }
        if (this.initialOpening) {
            const recent = this.explicitInputAt && Date.now() - this.explicitInputAt < 3000
            if (recent && !this.resuming) this.userMoved = true
            this.renderToggle()
            if (this.userMoved && this.ready && !this.resuming) {
                if (this.positionTimer) clearTimeout(this.positionTimer)
                this.positionTimer = setTimeout(() => { this.positionTimer = null; this.recordPosition() }, 1500)
            }
            return
        }
        if (this.explicitHold) {
            // Ignore automatic relocations while showing a requested location.
            // A relocation shortly after the user touched the reader is user navigation.
            if (this.explicitDone && this.explicitInputAt && Date.now() - this.explicitInputAt < 3000
                && (!this.explicitCandidate || !reached(this.reader.view, this.explicitCandidate))) {
                this.releaseExplicitHold()
            } else {
                this.renderToggle()
                return
            }
        } else if (this.ready && !this.resuming) this.userMoved = true
        this.renderToggle()
        if (!this.ready) return
        if (this.positionTimer) clearTimeout(this.positionTimer)
        this.positionTimer = setTimeout(() => { this.positionTimer = null; this.recordPosition() }, 1500)
    }
    recordPosition(immediate = false) {
        if (!this.ready || this.resuming || this.resumePending || this.explicitHold) return
        if (this.initialOpening && !this.userMoved) return
        const location = this.location()
        if (!location) return
        const previous = this.store.state.position
        if (previous?.location === location) return
        const info = this.describe()
        const next = setPosition(this.store.state, {
            location,
            label: this.placeText(),
            fraction: info.fraction,
        })
        if (immediate) {
            this.store.state = next
            this.store.dirty = true
            this.store.writeLocal()
            return
        }
        this.store.update(next)
    }
    toggleCurrent() {
        const location = this.location()
        if (!location) return
        const existing = bookmarkAt(this.store.state, location)
        if (existing) this.store.update(removeBookmark(this.store.state, existing.id))
        else this.addCurrent(false)
    }
    addCurrent(askLabel) {
        const location = this.location()
        if (!location) return
        const existing = bookmarkAt(this.store.state, location)
        if (existing) {
            if (askLabel) this.rename(existing)
            return
        }
        const info = this.describe()
        let label = defaultLabel(info)
        if (askLabel) {
            const answer = window.prompt('Bookmark label', label)
            if (answer === null) return
            if (answer.trim()) label = answer.trim()
        }
        this.store.update(addBookmark(this.store.state, {
            location,
            label,
            page: info.isPdf && info.page ? Number(info.page.replace(/\D+/g, '')) || undefined : (info.page ? info.page.replace(/^Page\s+/, '') : undefined),
            fraction: info.fraction,
            kind: info.isPdf ? 'pdf' : 'epub',
        }))
    }
    rename(item) {
        const answer = window.prompt('Bookmark label', item.label || '')
        if (answer === null) return
        this.store.update(renameBookmark(this.store.state, item.id, answer.trim() || item.label))
    }
    togglePanel() {
        const panel = $('#bookmarks-panel')
        if (!panel) return
        if (panel.classList.contains('show')) this.closePanel()
        else {
            panel.classList.add('show')
            $('#bookmarks-button')?.setAttribute('aria-expanded', 'true')
            this.reader.closeSideBar()
            this.render()
        }
    }
    closePanel() {
        $('#bookmarks-panel')?.classList.remove('show')
        $('#bookmarks-button')?.setAttribute('aria-expanded', 'false')
    }
    renderToggle() {
        const toggle = $('#bookmark-toggle')
        if (!toggle) return
        const marked = Boolean(bookmarkAt(this.store.state, this.location()))
        toggle.setAttribute('aria-pressed', marked ? 'true' : 'false')
        const label = marked ? 'Remove bookmark at this page' : 'Bookmark this page'
        toggle.setAttribute('aria-label', label)
        toggle.title = label
    }
    render() {
        this.renderToggle()
        const list = $('#bookmarks-list')
        if (!list) return
        const state = this.store.state
        const items = [...state.bookmarks].sort((a, b) => (a.fraction ?? 0) - (b.fraction ?? 0))
        list.replaceChildren()
        for (const item of items) {
            const li = document.createElement('li')
            const jump = document.createElement('button')
            jump.type = 'button'
            jump.className = 'bookmark-jump'
            const label = document.createElement('span')
            label.className = 'bookmark-label'
            label.textContent = item.label || 'Bookmark'
            const meta = document.createElement('span')
            meta.className = 'bookmark-meta'
            const parts = []
            if (typeof item.fraction === 'number') parts.push(Math.round(item.fraction * 100) + '%')
            if (item.created) {
                const date = new Date(item.created)
                if (!Number.isNaN(date.getTime())) parts.push(date.toLocaleDateString())
            }
            meta.textContent = parts.join(' · ')
            jump.append(label, meta)
            jump.addEventListener('click', () => {
                this.closePanel()
                this.reader.view?.goTo(item.location).catch(error => console.error(error))
            })
            const edit = document.createElement('button')
            edit.type = 'button'
            edit.className = 'bookmark-action'
            edit.textContent = '✎'
            edit.setAttribute('aria-label', 'Rename bookmark ' + (item.label || ''))
            edit.title = 'Rename'
            edit.addEventListener('click', () => this.rename(item))
            const del = document.createElement('button')
            del.type = 'button'
            del.className = 'bookmark-action'
            del.textContent = '🗑'
            del.setAttribute('aria-label', 'Delete bookmark ' + (item.label || ''))
            del.title = 'Delete'
            del.addEventListener('click', () => {
                if (window.confirm('Delete this bookmark?')) this.store.update(removeBookmark(this.store.state, item.id))
            })
            li.append(jump, edit, del)
            list.append(li)
        }
        const empty = $('#bookmarks-empty')
        if (empty) empty.style.display = items.length ? 'none' : 'block'
        const add = $('#bookmarks-add')
        if (add) {
            const marked = Boolean(bookmarkAt(state, this.location()))
            add.textContent = marked ? 'Remove bookmark at this page' : '+ Bookmark this page'
        }
        const status = $('#bookmarks-status')
        if (status) status.textContent = this.store.message
    }
}

const setupBookmarks = reader => {
    const identity = bookIdentity(location.search, location.href)
    const store = new BookmarkStore(identity)
    const ui = new BookmarksUI(reader, store)
    reader.bookmarks = ui
    ui.init()
    reader.view?.addEventListener('relocate', () => ui.onRelocate())
    void ui.start()
    const notes = new ReaderNotes(reader, ui)
    reader.notes = notes
    notes.init()
    const clips = new ReaderClips(reader, ui, notes)
    reader.clips = clips
    clips.init()
}
