// Reader notes panel: the file's Hydrus notes (same cards as the details page),
// reading notes at a location, and highlights made from selected text.
// Reading notes and highlights live in the "annotations" array of the bookmarks
// state (Hydrus note "bookmarks", or this browser for non-Hydrus books).

import {
    addAnnotation, annotationsMarkdown, annotationsOf, removeAnnotation, updateAnnotation,
} from './bookmarks.js'

const $ = sel => document.querySelector(sel)

const SVG_NS = 'http://www.w3.org/2000/svg'
// Material icon paths (same icons as the GUI's named MUI icons).
const ICONS = {
    notes: 'M3 18h12v-2H3zM3 6v2h18V6zm0 7h18v-2H3z',
    copy: 'M16 1H4c-1.1 0-2 .9-2 2v14h2V3h12zm3 4H8c-1.1 0-2 .9-2 2v14c0 1.1.9 2 2 2h11c1.1 0 2-.9 2-2V7c0-1.1-.9-2-2-2zm0 16H8V7h11z',
    expand: 'M16.59 8.59 12 13.17 7.41 8.59 6 10l6 6 6-6z',
    edit: 'M3 17.25V21h3.75L17.81 9.94l-3.75-3.75zM20.71 7.04c.39-.39.39-1.02 0-1.41l-2.34-2.34a.9959.9959 0 0 0-1.41 0l-1.83 1.83 3.75 3.75z',
    del: 'M6 19c0 1.1.9 2 2 2h8c1.1 0 2-.9 2-2V7H6zM19 4h-3.5l-1-1h-5l-1 1H5v2h14z',
    highlight: 'm6 14 3 3v5h6v-5l3-3V9H6zm5-12h2v3h-2zM3.5 5.88l1.41-1.41 2.12 2.12L5.62 8zM16.96 6.59l2.12-2.12 1.41 1.41L18.37 8z',
}

function icon(name) {
    const svg = document.createElementNS(SVG_NS, 'svg')
    svg.setAttribute('viewBox', '0 0 24 24')
    svg.setAttribute('width', '20')
    svg.setAttribute('height', '20')
    svg.setAttribute('aria-hidden', 'true')
    svg.classList.add('rn-icon')
    const path = document.createElementNS(SVG_NS, 'path')
    path.setAttribute('d', ICONS[name])
    svg.append(path)
    return svg
}

const el = (tag, className, text) => {
    const node = document.createElement(tag)
    if (className) node.className = className
    if (text !== undefined) node.textContent = text
    return node
}

// ---- Note text helpers (mirrors the GUI details page) -----------------------

export function describeNoteJson(content) {
    const text = String(content || '').trim()
    if (!text || !/^[[{]/.test(text)) return { isJson: false, pretty: content, summary: '' }
    let parsed
    try { parsed = JSON.parse(text) } catch { return { isJson: false, pretty: content, summary: '' } }
    if (!parsed || typeof parsed !== 'object') return { isJson: false, pretty: content, summary: '' }
    let summary = ''
    if (Array.isArray(parsed)) summary = parsed.length + (parsed.length === 1 ? ' item' : ' items')
    else if (Array.isArray(parsed.bookmarks)) {
        const n = parsed.bookmarks.length
        const h = Array.isArray(parsed.annotations) ? parsed.annotations.filter(a => a && a.type === 'highlight').length : 0
        const c = Array.isArray(parsed.annotations) ? parsed.annotations.filter(a => a && a.type === 'clip').length : 0
        const m = Array.isArray(parsed.annotations) ? parsed.annotations.filter(a => a && a.type !== 'highlight' && a.type !== 'clip').length : 0
        summary = n + (n === 1 ? ' bookmark' : ' bookmarks')
        if (m) summary += ', ' + m + (m === 1 ? ' note' : ' notes')
        if (h) summary += ', ' + h + (h === 1 ? ' highlight' : ' highlights')
        if (c) summary += ', ' + c + (c === 1 ? ' clip' : ' clips')
    } else {
        const keys = Object.keys(parsed)
        summary = keys.length + (keys.length === 1 ? ' field' : ' fields')
    }
    return { isJson: true, pretty: JSON.stringify(parsed, null, 2), summary }
}

export function splitNoteLinks(content) {
    const text = String(content || '')
    const parts = []
    const re = /https?:\/\/[^\s<>"']+/gi
    let last = 0
    for (const match of text.matchAll(re)) {
        const start = match.index ?? 0
        const url = match[0].replace(/[).,;:!?]+$/, '')
        if (start > last) parts.push({ text: text.slice(last, start) })
        parts.push({ text: url, href: url })
        last = start + url.length
    }
    if (last < text.length) parts.push({ text: text.slice(last) })
    return parts
}

function linkedText(container, content) {
    for (const part of splitNoteLinks(content)) {
        if (part.href) {
            const a = el('a', 'rn-link', part.text)
            a.href = part.href
            a.target = '_blank'
            a.rel = 'noopener noreferrer'
            container.append(a)
        } else container.append(document.createTextNode(part.text))
    }
}

async function copyText(text) {
    try {
        await navigator.clipboard.writeText(text)
        return true
    } catch {
        try {
            const area = el('textarea')
            area.value = text
            area.style.position = 'fixed'
            area.style.opacity = '0'
            document.body.append(area)
            area.select()
            const ok = document.execCommand('copy')
            area.remove()
            return ok
        } catch { return false }
    }
}

const formatTime = value => {
    const date = new Date(value)
    if (!value || Number.isNaN(date.getTime())) return ''
    return date.toLocaleString(undefined, { dateStyle: 'medium', timeStyle: 'short' })
}

const COLORS = { yellow: '#f6d743', green: '#7ed37e', blue: '#7fb8f0', pink: '#f29ac4' }

export class ReaderNotes {
    constructor(reader, bookmarks) {
        this.reader = reader
        this.bookmarks = bookmarks
        this.store = bookmarks.store
        this.identity = this.store.identity
        this.hydrusNotes = null
        this.hydrusMessage = ''
        this.drawn = new Set()
        this.pendingSelection = null
        this.editing = null
    }

    get view() { return this.reader.view }

    init() {
        const controls = $('#bookmark-controls')
        if (!controls) return
        const button = el('button')
        button.id = 'notes-button'
        button.setAttribute('aria-label', 'Show notes')
        button.title = 'Notes'
        button.setAttribute('aria-haspopup', 'true')
        button.setAttribute('aria-expanded', 'false')
        button.append(icon('notes'))
        controls.append(button)
        button.addEventListener('click', () => this.togglePanel())

        const panel = el('div')
        panel.id = 'notes-panel'
        panel.setAttribute('role', 'dialog')
        panel.setAttribute('aria-label', 'Notes')
        panel.innerHTML = [
            '<header><h2>Notes</h2><button id="notes-close" aria-label="Close notes">&#x2715;</button></header>',
            '<div class="rn-actions">',
            '<button id="notes-add">+ Note at this location</button>',
            '<button id="notes-export" title="Save bookmarks, notes and highlights as the Hydrus note &quot;reading notes&quot;">Export to Hydrus</button>',
            '</div>',
            '<div id="notes-editor" hidden>',
            '<div id="notes-editor-where"></div>',
            '<blockquote id="notes-editor-quote" hidden></blockquote>',
            '<textarea id="notes-editor-text" rows="4" placeholder="Write a note…" aria-label="Note text"></textarea>',
            '<div class="rn-editor-buttons"><button id="notes-editor-cancel">Cancel</button><button id="notes-editor-save">Save</button></div>',
            '</div>',
            '<div id="notes-status" aria-live="polite"></div>',
            '<div id="notes-body"></div>',
        ].join('')
        document.body.append(panel)

        const popup = el('div')
        popup.id = 'highlight-popup'
        popup.setAttribute('role', 'toolbar')
        popup.setAttribute('aria-label', 'Highlight selection')
        const hl = el('button', 'rn-popup-button')
        hl.id = 'highlight-add'
        hl.append(icon('highlight'), el('span', '', 'Highlight'))
        const hln = el('button', 'rn-popup-button', 'Highlight + note')
        hln.id = 'highlight-add-note'
        popup.append(hl, hln)
        document.body.append(popup)

        $('#notes-close').addEventListener('click', () => this.closePanel())
        $('#notes-add').addEventListener('click', () => this.startNote())
        $('#notes-export').addEventListener('click', () => this.exportNotes())
        $('#notes-editor-cancel').addEventListener('click', () => this.closeEditor())
        $('#notes-editor-save').addEventListener('click', () => this.saveEditor())
        hl.addEventListener('click', () => this.highlightSelection(false))
        hln.addEventListener('click', () => this.highlightSelection(true))

        document.addEventListener('pointerdown', event => {
            if (panel.classList.contains('show') && !panel.contains(event.target) && !button.contains(event.target)
                && !popup.contains(event.target)) this.closePanel()
            if (!popup.contains(event.target)) this.hidePopup()
        })
        document.addEventListener('keydown', event => {
            if (event.key === 'Escape') { this.closePanel(); this.hidePopup() }
        })
        this.store.onChange(() => { this.syncHighlights(); if (panel.classList.contains('show')) this.render() })

        const view = this.view
        view.addEventListener('load', ({ detail: { doc, index } }) => this.watchSelection(doc, index))
        view.addEventListener('create-overlay', () => this.syncHighlights(true))
        view.addEventListener('relocate', () => this.hidePopup())
        // Tapping a highlight opens it in the panel.
        view.addEventListener('show-annotation', event => {
            const value = event.detail?.value
            const item = annotationsOf(this.store.state).find(a => a.type === 'highlight' && a.location === value)
            if (!item) return
            event.stopImmediatePropagation?.()
            this.openPanel()
            this.render(item.id)
        })
        this.syncHighlights(true)
    }

    // ---- selection -------------------------------------------------------

    watchSelection(doc, index) {
        if (!doc || doc.__medeiaNotesSelection) return
        doc.__medeiaNotesSelection = true
        let timer = null
        const check = () => {
            clearTimeout(timer)
            timer = setTimeout(() => this.checkSelection(doc, index), 250)
        }
        doc.addEventListener('pointerup', check)
        doc.addEventListener('keyup', check)
        doc.addEventListener('selectionchange', check)
        doc.addEventListener('pointerdown', () => this.hidePopup())
    }

    checkSelection(doc, index) {
        let sel
        try { sel = doc.getSelection() } catch { return }
        if (!sel || sel.isCollapsed || !sel.rangeCount) { this.hidePopup(); return }
        const text = String(sel.toString() || '').replace(/\s+/g, ' ').trim()
        if (!text) { this.hidePopup(); return }
        const range = sel.getRangeAt(0).cloneRange()
        let cfi = ''
        try { cfi = this.view.getCFI(index, range) } catch {}
        if (!cfi) return
        let rect
        try { rect = range.getBoundingClientRect() } catch { return }
        const frame = doc.defaultView?.frameElement
        const offset = frame ? frame.getBoundingClientRect() : { left: 0, top: 0 }
        this.pendingSelection = { cfi, text: text.slice(0, 2000), index }
        this.showPopup(offset.left + rect.left + rect.width / 2, offset.top + rect.top, offset.top + rect.bottom)
    }

    showPopup(x, top, bottom) {
        const popup = $('#highlight-popup')
        popup.classList.add('show')
        const width = popup.offsetWidth || 220
        const left = Math.max(6, Math.min(window.innerWidth - width - 6, x - width / 2))
        let y = top - popup.offsetHeight - 10
        if (y < 52) y = Math.min(window.innerHeight - popup.offsetHeight - 60, bottom + 10)
        popup.style.left = left + 'px'
        popup.style.top = Math.max(6, y) + 'px'
    }

    hidePopup() {
        $('#highlight-popup')?.classList.remove('show')
    }

    highlightSelection(withNote) {
        const selection = this.pendingSelection
        this.hidePopup()
        if (!selection) return
        const info = this.bookmarks.describe?.() || {}
        const label = this.bookmarks.labelFor ? this.bookmarks.labelFor(selection.text) : (info.chapter || '')
        const fields = {
            type: 'highlight',
            location: selection.cfi,
            quote: selection.text,
            label: label || '',
            color: 'yellow',
            kind: this.reader.isPdf ? 'pdf' : 'epub',
        }
        if (typeof info.fraction === 'number') fields.fraction = info.fraction
        const before = new Set(annotationsOf(this.store.state).map(a => a.id))
        this.store.update(addAnnotation(this.store.state, fields))
        const created = annotationsOf(this.store.state).find(a => !before.has(a.id))
        this.clearSelections()
        this.pendingSelection = null
        if (withNote && created) {
            this.openPanel()
            this.startEdit(created)
        }
    }

    clearSelections() {
        for (const { doc } of this.view?.renderer?.getContents?.() || []) {
            try { doc.getSelection()?.removeAllRanges() } catch {}
        }
    }

    // ---- rendering highlights -------------------------------------------

    syncHighlights(redraw = false) {
        const view = this.view
        if (!view?.addAnnotation) return
        const wanted = new Map(annotationsOf(this.store.state).filter(a => a.type === 'highlight').map(a => [a.location, a]))
        for (const location of [...this.drawn]) {
            if (!wanted.has(location)) {
                this.drawn.delete(location)
                try { view.deleteAnnotation({ value: location }) } catch {}
            }
        }
        for (const [location, item] of wanted) {
            if (this.drawn.has(location) && !redraw) continue
            this.drawn.add(location)
            Promise.resolve(view.addAnnotation({ value: location, color: COLORS[item.color] || COLORS.yellow, medeiaHighlight: true }))
                .catch(() => {})
        }
    }

    // ---- panel -----------------------------------------------------------

    togglePanel() {
        if ($('#notes-panel').classList.contains('show')) this.closePanel()
        else this.openPanel()
    }

    openPanel() {
        this.bookmarks.closePanel?.()
        const panel = $('#notes-panel')
        panel.classList.add('show')
        $('#notes-button')?.setAttribute('aria-expanded', 'true')
        this.render()
        if (this.hydrusNotes === null) void this.loadHydrusNotes()
        void this.reader.clips?.refresh()
    }

    closePanel() {
        $('#notes-panel')?.classList.remove('show')
        $('#notes-button')?.setAttribute('aria-expanded', 'false')
    }

    status(text) {
        const node = $('#notes-status')
        if (node) node.textContent = text || ''
    }

    async loadHydrusNotes() {
        if (!this.identity.hash) {
            this.hydrusNotes = []
            this.hydrusMessage = 'This book is not a Hydrus file, so it has no Hydrus notes.'
            this.render()
            return
        }
        try {
            const base = this.identity.origin || location.origin
            const query = new URLSearchParams({ hash: this.identity.hash })
            if (this.identity.instance) query.set('instance', this.identity.instance)
            const headers = {}
            if (this.identity.token) headers['X-Medeia-Token'] = this.identity.token
            const response = await fetch(base + '/details/extras?' + query.toString(), { headers, cache: 'no-store' })
            if (response.status === 404) throw new Error('This Medeia API cannot show Hydrus notes yet. Update the API.')
            const data = await response.json().catch(() => ({}))
            if (!response.ok || data?.ok === false) throw new Error(data?.error || ('Could not load notes (' + response.status + ').'))
            this.hydrusNotes = Array.isArray(data.notes) ? data.notes : []
            this.hydrusMessage = this.hydrusNotes.length ? '' : 'This file has no Hydrus notes.'
        } catch (error) {
            this.hydrusNotes = []
            this.hydrusMessage = error?.message || 'Could not load Hydrus notes.'
        }
        this.render()
    }

    render(focusId = '') {
        const body = $('#notes-body')
        if (!body) return
        const open = new Set([...body.querySelectorAll('details[open]')].map(d => d.dataset.key))
        body.replaceChildren()
        const annotations = annotationsOf(this.store.state)
        const notes = annotations.filter(a => a.type === 'note')
        const highlights = annotations.filter(a => a.type === 'highlight')
        const byPlace = (x, y) => (x.fraction ?? 0) - (y.fraction ?? 0)

        body.append(this.section('Reading notes', notes.sort(byPlace), item => this.annotationCard(item, focusId),
            'No reading notes yet. Tap "+ Note at this location" to add one.'))
        body.append(this.section('Highlights', highlights.sort(byPlace), item => this.annotationCard(item, focusId),
            'No highlights yet. Select text in the book, then tap Highlight.'))

        const hydrus = el('section', 'rn-section')
        hydrus.append(el('h3', 'rn-heading', 'Hydrus notes'))
        if (this.hydrusNotes === null) hydrus.append(el('div', 'rn-empty', 'Loading…'))
        else if (!this.hydrusNotes.length) hydrus.append(el('div', 'rn-empty', this.hydrusMessage))
        else for (const note of this.hydrusNotes) hydrus.append(this.hydrusCard(note, open))
        body.append(hydrus)
        this.reader.clips?.renderList()

        const store = this.store
        const where = store.remote && store.remoteOk
            ? 'Reading notes and highlights are saved in the Hydrus note "bookmarks".'
            : 'Reading notes and highlights are kept in this browser.'
        if (!$('#notes-status').dataset.custom) this.status(where)
        $('#notes-export').hidden = !(this.identity.hash && store.remoteOk)
    }

    section(title, items, make, emptyText) {
        const section = el('section', 'rn-section')
        section.append(el('h3', 'rn-heading', title + (items.length ? ' (' + items.length + ')' : '')))
        if (!items.length) section.append(el('div', 'rn-empty', emptyText))
        for (const item of items) section.append(make(item))
        return section
    }

    annotationCard(item, focusId) {
        const card = el('article', 'rn-card rn-annotation' + (item.id === focusId ? ' rn-focus' : ''))
        card.dataset.id = item.id
        const jump = el('button', 'rn-jump')
        jump.type = 'button'
        const meta = []
        if (item.label) meta.push(item.label)
        if (typeof item.fraction === 'number') meta.push(Math.round(item.fraction * 100) + '%')
        const time = formatTime(item.updated || item.created)
        if (time) meta.push(time)
        if (item.type === 'highlight' && item.quote) jump.append(el('span', 'rn-quote', '“' + item.quote + '”'))
        if (item.text) {
            const text = el('span', 'rn-text')
            linkedText(text, item.text)
            jump.append(text)
        } else if (item.type !== 'highlight') jump.append(el('span', 'rn-text rn-muted', '(empty note)'))
        jump.append(el('span', 'rn-meta', meta.join(' · ')))
        jump.title = 'Go to this location'
        jump.addEventListener('click', event => {
            if (event.target.closest('a')) return
            this.jumpTo(item)
        })
        const actions = el('div', 'rn-card-actions')
        const edit = el('button', 'rn-icon-button')
        edit.type = 'button'
        edit.setAttribute('aria-label', 'Edit note')
        edit.title = 'Edit'
        edit.append(icon('edit'))
        edit.addEventListener('click', () => this.startEdit(item))
        const del = el('button', 'rn-icon-button')
        del.type = 'button'
        del.setAttribute('aria-label', item.type === 'highlight' ? 'Delete highlight' : 'Delete note')
        del.title = 'Delete'
        del.append(icon('del'))
        del.addEventListener('click', () => {
            this.store.update(removeAnnotation(this.store.state, item.id))
        })
        actions.append(edit, del)
        card.append(jump, actions)
        return card
    }

    hydrusCard(note, open) {
        const name = String(note?.name ?? '')
        const content = String(note?.content ?? '')
        const json = describeNoteJson(content)
        const details = el('details', 'rn-card rn-hydrus')
        details.dataset.key = name
        if (open.has(name) || open.size === 0) details.open = true
        const summary = el('summary')
        const title = el('span', 'rn-note-name', name || 'Note')
        summary.append(title)
        if (json.isJson && json.summary) summary.append(el('span', 'rn-chip', 'JSON · ' + json.summary))
        const copy = el('button', 'rn-icon-button rn-copy')
        copy.type = 'button'
        copy.setAttribute('aria-label', 'Copy note ' + name)
        copy.title = 'Copy'
        copy.append(icon('copy'))
        copy.addEventListener('click', async event => {
            event.preventDefault()
            event.stopPropagation()
            const ok = await copyText(content)
            copy.title = ok ? 'Copied' : 'Copy failed'
            setTimeout(() => { copy.title = 'Copy' }, 1500)
        })
        const arrow = icon('expand')
        arrow.classList.add('rn-expand')
        summary.append(copy, arrow)
        const pre = el('div', 'rn-note-content' + (json.isJson ? ' rn-json' : ''))
        linkedText(pre, json.isJson ? json.pretty : content)
        details.append(summary, pre)
        return details
    }

    jumpTo(item) {
        this.closePanel()
        const view = this.view
        Promise.resolve(view.goTo(item.location)).catch(() => {}).then(() => {
            const current = view.lastLocation?.cfi
            if (current !== item.location && typeof item.fraction === 'number' && !String(item.location).startsWith('epubcfi'))
                return view.goToFraction(item.fraction)
        })
    }

    // ---- editor ----------------------------------------------------------

    startNote() {
        const location = this.bookmarks.location?.() || this.view?.lastLocation?.cfi || ''
        if (!location) { this.status('The book is still loading.'); return }
        const info = this.bookmarks.describe?.() || {}
        const label = this.bookmarks.labelFor ? this.bookmarks.labelFor(info.snippet || '') : (info.chapter || '')
        this.editing = { mode: 'new', type: 'note', location, label: label || info.chapter || '', fraction: info.fraction, kind: this.reader.isPdf ? 'pdf' : 'epub' }
        this.showEditor('Note at ' + (this.editing.label || 'this location'), '')
    }

    startEdit(item) {
        this.editing = { mode: 'edit', id: item.id }
        this.showEditor((item.type === 'highlight' ? 'Note on highlight' : 'Edit note') + (item.label ? ' · ' + item.label : ''), item.text || '', item.quote)
    }

    showEditor(where, text, quote) {
        const editor = $('#notes-editor')
        editor.hidden = false
        $('#notes-editor-where').textContent = where
        const q = $('#notes-editor-quote')
        q.hidden = !quote
        q.textContent = quote ? '“' + quote + '”' : ''
        const area = $('#notes-editor-text')
        area.value = text
        setTimeout(() => area.focus(), 50)
        editor.scrollIntoView?.({ block: 'nearest' })
    }

    closeEditor() {
        this.editing = null
        $('#notes-editor').hidden = true
    }

    saveEditor() {
        const editing = this.editing
        if (!editing) return
        const text = $('#notes-editor-text').value.trim()
        if (editing.mode === 'new') {
            if (!text) { this.closeEditor(); return }
            const fields = { type: 'note', location: editing.location, label: editing.label, text, kind: editing.kind }
            if (typeof editing.fraction === 'number') fields.fraction = editing.fraction
            this.store.update(addAnnotation(this.store.state, fields))
        } else {
            this.store.update(updateAnnotation(this.store.state, editing.id, { text }))
        }
        this.closeEditor()
        this.render()
    }

    async exportNotes() {
        const title = document.title || ''
        if (this.identity.hash && this.store.remoteOk) {
            try {
                await this.store.save?.()
                const base = this.identity.origin || location.origin
                const headers = { 'Content-Type': 'application/json' }
                if (this.identity.token) headers['X-Medeia-Token'] = this.identity.token
                const response = await fetch(base + '/reader/annotations/export', {
                    method: 'POST', headers,
                    body: JSON.stringify({ hash: this.identity.hash, instance: this.identity.instance, data: this.store.state, title }),
                })
                const data = await response.json().catch(() => ({}))
                if (!response.ok || data?.ok === false) throw new Error(data?.error || 'Export failed (' + response.status + ').')
                if (data.saved) {
                    this.flash('Saved to the Hydrus note "reading notes".')
                    this.hydrusNotes = null
                    void this.loadHydrusNotes()
                    return
                }
                throw new Error(data.message || 'Export unavailable.')
            } catch (error) {
                this.flash(error?.message || 'Export failed.')
                return
            }
        }
        const ok = await copyText(annotationsMarkdown(this.store.state, title))
        this.flash(ok ? 'Copied notes as Markdown.' : 'Could not copy notes.')
    }

    flash(message) {
        const node = $('#notes-status')
        node.dataset.custom = '1'
        this.status(message)
        setTimeout(() => { delete node.dataset.custom; this.render() }, 4000)
    }
}
