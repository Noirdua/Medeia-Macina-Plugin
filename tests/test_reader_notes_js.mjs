import test from 'node:test'
import assert from 'node:assert/strict'
import * as b from '../foliate/web/foliate/bookmarks.js'
import { describeNoteJson, splitNoteLinks } from '../foliate/web/foliate/reader-notes.js'

test('annotations survive bookmark edits and old states', () => {
  let s = b.addAnnotation(b.emptyState(), { type: 'highlight', location: 'epubcfi(/6/2)', quote: 'hello' })
  s = b.addBookmark(s, { location: 'epubcfi(/6/4)', label: 'bm' })
  assert.equal(s.annotations.length, 1)
  assert.equal(s.version, 2)
  const merged = b.mergeStates(s, { version: 1, bookmarks: [], deleted: {}, position: null })
  assert.equal(merged.annotations.length, 1)
  const id = s.annotations[0].id
  s = b.removeAnnotation(s, id)
  assert.equal(s.annotations.length, 0)
  assert.ok(s.deleted[id])
})

test('note helpers summarize JSON and split links', () => {
  assert.equal(describeNoteJson('{"bookmarks":[1]}').summary, '1 bookmark')
  const parts = splitNoteLinks('see https://example.com/a and more')
  assert.equal(parts[1].href, 'https://example.com/a')
})

test('bookmark summary counts screen clips separately from notes', () => {
  const body = JSON.stringify({ version: 2, bookmarks: [], annotations: [{ type: 'note' }, { type: 'highlight' }, { type: 'clip' }, { type: 'clip' }] })
  assert.equal(describeNoteJson(body).summary, '0 bookmarks, 1 note, 1 highlight, 2 clips')
})
