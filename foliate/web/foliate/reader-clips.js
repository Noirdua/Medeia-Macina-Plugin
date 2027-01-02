// Screen clips UI: Clip button, region selection, upload to Hydrus (or local
// download when the book is not in Hydrus), and a Clips list in the Notes panel.

import { addAnnotation, annotationsOf } from './bookmarks.js'
import { captureClip, clipPageBounds } from './screen-clip.js'
import { bindClipRegion } from './clip-region.js'
import { openClipDetails, rememberGuiUrl } from './gui-link.js'

const $ = sel => document.querySelector(sel)
const el = (tag, className, text) => {
    const node = document.createElement(tag)
    if (className) node.className = className
    if (text !== undefined) node.textContent = text
    return node
}

const blobToDataUrl = blob => new Promise((resolve, reject) => {
    const reader = new FileReader()
    reader.onload = () => resolve(reader.result)
    reader.onerror = reject
    reader.readAsDataURL(blob)
})

const LOCAL_KEY = key => 'medeia-reader-clips:' + key

export class ReaderClips {
    constructor(reader, bookmarks, notes) {
        this.reader = reader
        this.bookmarks = bookmarks
        this.notes = notes
        this.store = bookmarks.store
        this.identity = this.store.identity
        this.remoteClips = null
        this.urls = new Map()
    }

    get view() { return this.reader.view }

    init() {
        rememberGuiUrl(window)
        const controls = $('#bookmark-controls')
        if (!controls) return
        const button = el('button')
        button.id = 'clip-button'
        button.setAttribute('aria-label', 'Screen clip')
        button.title = 'Screen clip'
        button.setAttribute('aria-haspopup', 'true')
        const svg = document.createElementNS('http://www.w3.org/2000/svg', 'svg')
        svg.setAttribute('viewBox', '0 0 24 24')
        svg.setAttribute('width', '24')
        svg.setAttribute('height', '24')
        svg.setAttribute('aria-hidden', 'true')
        svg.classList.add('icon')
        const path = document.createElementNS('http://www.w3.org/2000/svg', 'path')
        // Material "crop" icon
        path.setAttribute('d', 'M17 15h2V7c0-1.1-.9-2-2-2H9v2h8v8zM7 17V1H5v4H1v2h4v10c0 1.1.9 2 2 2h10v4h2v-4h4v-2H7z')
        svg.append(path)
        button.append(svg)
        controls.insertBefore(button, $('#notes-button'))
        button.addEventListener('click', () => this.toggleMenu())

        const menu = el('div')
        menu.id = 'clip-menu'
        menu.setAttribute('role', 'menu')
        menu.innerHTML = '<button id="clip-page" role="menuitem">Clip this page</button>'
            + '<button id="clip-region" role="menuitem">Clip a region…</button>'
            + '<button id="clip-show" role="menuitem">Show clips</button>'
            + '<div id="clip-status" aria-live="polite"></div>'
        document.body.append(menu)
        $('#clip-page').addEventListener('click', () => { this.closeMenu(); void this.clip(null) })
        $('#clip-region').addEventListener('click', () => { this.closeMenu(); this.startRegion() })
        $('#clip-show').addEventListener('click', () => { this.closeMenu(); this.notes.openPanel(); this.refresh() })

        const overlay = el('div')
        overlay.id = 'clip-region-overlay'
        overlay.tabIndex = -1
        overlay.setAttribute('role', 'dialog')
        overlay.setAttribute('aria-label', 'Select a clip region')
        overlay.innerHTML = '<div id="clip-region-box"></div><div id="clip-region-bar"><span>Drag to select a region</span><div class="clip-region-actions"><button type="button" id="clip-region-cancel">Cancel</button><button type="button" id="clip-region-save">Capture</button></div></div>'
        document.body.append(overlay)
        this.bindRegion(overlay)

        const viewer = el('div')
        viewer.id = 'clip-viewer'
        viewer.setAttribute('role', 'dialog')
        viewer.setAttribute('aria-label', 'Screen clip')
        viewer.innerHTML = '<div id="clip-viewer-bar"><span id="clip-viewer-title"></span><button id="clip-viewer-jump">Go to location</button><button id="clip-viewer-open">Open details</button><button id="clip-viewer-close" aria-label="Close">&#x2715;</button></div><div id="clip-viewer-body"><img id="clip-viewer-img" alt="Screen clip"></div>'
        document.body.append(viewer)
        $('#clip-viewer-close').addEventListener('click', () => viewer.classList.remove('show'))
        viewer.addEventListener('click', event => { if (event.target === viewer || event.target.id === 'clip-viewer-body') viewer.classList.remove('show') })

        document.addEventListener('pointerdown', event => {
            if (!menu.contains(event.target) && event.target !== button && !button.contains(event.target)) this.closeMenu()
        })
        this.store.onChange(() => { if ($('#notes-panel')?.classList.contains('show')) this.renderList() })
    }

    toggleMenu() {
        const menu = $('#clip-menu')
        menu.classList.toggle('show')
        if (menu.classList.contains('show')) {
            const rect = $('#clip-button').getBoundingClientRect()
            menu.style.top = (rect.bottom + 4) + 'px'
            menu.style.right = Math.max(6, window.innerWidth - rect.right) + 'px'
        }
    }

    closeMenu() { $('#clip-menu')?.classList.remove('show') }

    status(text) {
        const node = $('#clip-status')
        if (node) node.textContent = text || ''
    }

    // ---- region selection ------------------------------------------------

    bindRegion(overlay) {
        this.regionEditor = bindClipRegion({
            overlay,
            getBounds: () => clipPageBounds(this.view),
            onCapture: region => { void this.clip(region) },
        })
    }

    get region() { return this.regionEditor?.region || null }

    startRegion() {
        const docs = (this.view?.renderer?.getContents?.() || []).map(c => c.doc)
        this.regionEditor?.start(docs)
    }

    endRegion() { this.regionEditor?.end() }

    // ---- capture and upload ----------------------------------------------

    place() {
        const info = this.bookmarks.describe?.() || {}
        const last = this.view?.lastLocation || {}
        let page = ''
        if (info.page) page = String(info.page).replace(/^Page\s+/i, '')
        else if (last.section && this.reader.isPdf) page = String((last.section.current ?? 0) + 1)
        return {
            location: this.bookmarks.location?.() || last.cfi || '',
            label: this.bookmarks.labelFor ? this.bookmarks.labelFor('') : (info.chapter || ''),
            fraction: typeof last.fraction === 'number' ? last.fraction : undefined,
            page,
        }
    }

    async clip(region) {
        this.notes?.closePanel?.()
        this.bookmarks.closePanel?.()
        let capture
        try {
            capture = await captureClip(this.view, region)
        } catch (error) {
            this.showMessage(error?.message || 'Could not capture the page.')
            return
        }
        const place = this.place()
        const title = new URLSearchParams(location.search).get('title') || document.title || ''
        if (this.identity.hash) {
            try {
                const base = this.identity.origin || location.origin
                const headers = { 'Content-Type': 'application/json' }
                if (this.identity.token) headers['X-Medeia-Token'] = this.identity.token
                const response = await fetch(base + '/reader/clips', {
                    method: 'POST', headers,
                    body: JSON.stringify({
                        hash: this.identity.hash, instance: this.identity.instance,
                        png: await blobToDataUrl(capture.blob), title,
                        location: place.location, page: place.page, fraction: place.fraction,
                        region: region ? { x: Math.round(region.left), y: Math.round(region.top), width: Math.round(region.width), height: Math.round(region.height) } : null,
                        kind: this.reader.isPdf ? 'pdf' : 'epub',
                    }),
                })
                const data = await response.json().catch(() => ({}))
                if (response.ok && data?.ok !== false && data.available && data.hash) {
                    const fields = { type: 'clip', location: place.location || 'start', label: place.label, clip: data.hash, hash: data.hash, ...(Number.isInteger(Number(data.file_id)) && Number(data.file_id) > 0 ? { file_id: Number(data.file_id) } : {}), kind: this.reader.isPdf ? 'pdf' : 'epub' }
                    if (place.page) fields.page = place.page
                    if (typeof place.fraction === 'number') fields.fraction = place.fraction
                    if (region) fields.text = 'Region clip'
                    const already = annotationsOf(this.store.state).some(a => a.type === 'clip' && a.clip === data.hash)
                    if (!already) this.store.update(addAnnotation(this.store.state, fields))
                    this.remoteClips = null
                    const warn = Array.isArray(data.warnings) && data.warnings.length ? ' ' + data.warnings.join(' ') : ''
                    this.showMessage('Clip saved to Hydrus (' + capture.width + '×' + capture.height + ' PNG).' + warn)
                    return
                }
                if (response.status !== 404 && data?.available !== false) throw new Error(data?.error || ('Upload failed (' + response.status + ').'))
            } catch (error) {
                console.warn(error)
            }
        }
        await this.saveLocal(capture.blob, place, region)
    }

    async saveLocal(blob, place, region) {
        const id = 'local-' + Date.now().toString(36)
        const dataUrl = await blobToDataUrl(blob)
        try {
            const key = LOCAL_KEY(this.identity.key)
            const list = JSON.parse(localStorage.getItem(key) || '[]')
            list.push({ id, dataUrl, location: place.location, label: place.label, page: place.page, fraction: place.fraction, created: new Date().toISOString(), region: Boolean(region) })
            localStorage.setItem(key, JSON.stringify(list))
        } catch {}
        const a = el('a')
        a.href = dataUrl
        const stamp = new Date().toISOString().slice(0, 19).replace(/[:T]/g, '-')
        a.download = 'clip-' + (place.page ? 'p' + place.page : 'loc') + '-' + stamp + '.png'
        document.body.append(a)
        a.click()
        a.remove()
        this.showMessage(this.identity.hash
            ? 'Could not upload the clip to Hydrus, so it was downloaded as a PNG and kept in this browser.'
            : 'This book is not in Hydrus, so the clip was downloaded as a PNG and kept in this browser.')
    }

    localClips() {
        try { return JSON.parse(localStorage.getItem(LOCAL_KEY(this.identity.key)) || '[]') } catch { return [] }
    }

    showMessage(text) {
        let toast = $('#clip-toast')
        if (!toast) {
            toast = el('div')
            toast.id = 'clip-toast'
            toast.setAttribute('role', 'status')
            document.body.append(toast)
        }
        toast.textContent = text
        toast.classList.add('show')
        clearTimeout(this.toastTimer)
        this.toastTimer = setTimeout(() => toast.classList.remove('show'), 5000)
    }

    // ---- list ------------------------------------------------------------

    async refresh() {
        if (this.identity.hash && this.remoteClips === null) {
            try {
                const base = this.identity.origin || location.origin
                const query = new URLSearchParams({ hash: this.identity.hash })
                if (this.identity.instance) query.set('instance', this.identity.instance)
                const records = annotationsOf(this.store.state).filter(a => a.type === 'clip').map(a => ({ clip: a.clip || a.hash, file_id: a.file_id, location: a.location, page: a.page, fraction: a.fraction, label: a.label, created: a.created }))
                if (records.length) query.set('records', JSON.stringify(records))
                const headers = {}
                if (this.identity.token) headers['X-Medeia-Token'] = this.identity.token
                const response = await fetch(base + '/reader/clips?' + query.toString(), { headers, cache: 'no-store' })
                const data = await response.json().catch(() => ({}))
                this.remoteClips = Array.isArray(data.clips) ? data.clips : []
            } catch { this.remoteClips = [] }
        }
        this.renderList()
    }

    imageUrl(hash, fileId) {
        const base = this.identity.origin || location.origin
        const query = new URLSearchParams({ hash: hash || '' })
        if (fileId) query.set('file_id', String(fileId))
        if (this.identity.instance) query.set('instance', this.identity.instance)
        if (this.identity.token) query.set('token', this.identity.token)
        return base + '/reader/clip?' + query.toString()
    }

    renderList() {
        const body = $('#notes-body')
        if (!body) return
        let section = $('#clips-section')
        if (!section) {
            section = el('section', 'rn-section')
            section.id = 'clips-section'
        }
        section.replaceChildren(el('h3', 'rn-heading', 'Screen clips'))
        const records = annotationsOf(this.store.state).filter(a => a.type === 'clip')
        const merged = new Map()
        for (const clip of this.remoteClips || []) merged.set(clip.hash, { ...clip })
        for (const rec of records) {
            const recHash = rec.clip || rec.hash
            if (!recHash && !rec.file_id) continue
            const key = recHash || ('id:' + rec.file_id)
            const prev = merged.get(key) || {}
            merged.set(key, { ...prev, hash: recHash || prev.hash || '', file_id: prev.file_id || rec.file_id, location: rec.location, page: rec.page, fraction: rec.fraction, label: rec.label, created: rec.created, text: rec.text })
        }
        const clips = [...merged.values()]
        const locals = this.localClips()
        if (!clips.length && !locals.length) section.append(el('div', 'rn-empty', this.remoteClips === null && this.identity.hash ? 'Loading…' : 'No screen clips yet. Tap the crop button to clip this page or a region.'))
        const grid = el('div', 'clip-grid')
        for (const clip of clips) grid.append(this.thumb(this.imageUrl(clip.hash, clip.file_id), clip, false))
        for (const clip of locals) grid.append(this.thumb(clip.dataUrl, { ...clip, local: true }, true))
        if (grid.children.length) section.append(grid)
        const hydrus = body.querySelector('.rn-section:last-child')
        if (hydrus && hydrus !== section) body.insertBefore(section, hydrus)
        else if (!section.parentNode) body.append(section)
    }

    thumb(src, clip, local) {
        const item = el('button', 'clip-thumb')
        item.type = 'button'
        const img = el('img')
        img.loading = 'lazy'
        img.alt = 'Screen clip'
        img.src = src
        const caption = []
        if (clip.page) caption.push('p. ' + clip.page)
        else if (typeof clip.fraction === 'number') caption.push(Math.round(clip.fraction * 100) + '%')
        if (clip.text === 'Region clip') caption.push('region')
        if (local) caption.push('this browser')
        item.append(img, el('span', 'clip-caption', caption.join(' · ') || 'Clip'))
        item.addEventListener('click', () => this.openViewer(src, clip))
        return item
    }

    openViewer(src, clip) {
        const viewer = $('#clip-viewer')
        $('#clip-viewer-img').src = src
        const title = []
        if (clip.label) title.push(clip.label)
        if (clip.page) title.push('p. ' + clip.page)
        $('#clip-viewer-title').textContent = title.join(' · ')
        const jump = $('#clip-viewer-jump')
        jump.hidden = !clip.location
        jump.onclick = () => {
            viewer.classList.remove('show')
            this.notes.closePanel()
            Promise.resolve(this.view.goTo(clip.location)).catch(() => {})
        }
        const open = $('#clip-viewer-open')
        open.hidden = Boolean(clip.local) || !(clip.hash || clip.file_id)
        open.onclick = () => {
            if (clip.hash) openClipDetails(window, clip.hash, this.identity)
        }
        let ids = viewer.querySelector('#clip-viewer-ids')
        if (!ids) {
            ids = el('div', 'clip-viewer-ids')
            ids.id = 'clip-viewer-ids'
            viewer.querySelector('#clip-viewer-bar')?.after(ids)
        }
        ids.replaceChildren()
        if (!clip.local && (clip.hash || clip.file_id)) {
            const short = clip.hash ? clip.hash.slice(0, 12) + '…' : ''
            ids.append(el('span', 'clip-ids-text', [short ? 'Hash ' + short : '', clip.file_id ? 'File id ' + clip.file_id : ''].filter(Boolean).join(' · ')))
            if (clip.hash) {
                const copy = el('button', 'clip-ids-copy', 'Copy hash')
                copy.type = 'button'
                copy.addEventListener('click', () => { navigator.clipboard?.writeText(clip.hash).catch(() => {}) })
                ids.append(copy)
            }
        }
        viewer.classList.add('show')
    }
}
