from __future__ import annotations

import base64
import importlib
import json
import sys
from pathlib import Path

PLUGIN_REPO_ROOT = Path(__file__).resolve().parents[1]
if str(PLUGIN_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(PLUGIN_REPO_ROOT))

bookmarks = importlib.import_module("foliate.bookmarks")
clips = importlib.import_module("foliate.clips")
foliate = importlib.import_module("foliate")

BOOK = "a" * 64
PNG = base64.b64encode(b"\x89PNG\r\n\x1a\n" + b"fake").decode()


def ann(ident, updated, kind="note", **extra):
    item = {"id": ident, "type": kind, "location": "epubcfi(/6/2)", "text": ident, "created": "2026-01-01T00:00:00Z", "updated": updated}
    item.update(extra)
    return item


def test_version_one_note_stays_version_one_without_annotations():
    merged = bookmarks.merge_states({"version": 1, "bookmarks": []}, {"version": 1, "bookmarks": []})
    assert merged["version"] == 1
    assert "annotations" not in merged


def test_annotations_merge_newest_wins_and_tombstones():
    stored = {"version": 2, "bookmarks": [], "deleted": {}, "annotations": [ann("n1", "2026-01-02T00:00:00Z"), ann("h1", "2026-01-01T00:00:00Z", "highlight", quote="q")]}
    incoming = {"version": 2, "bookmarks": [], "deleted": {"h1": "2026-01-03T00:00:00Z"}, "annotations": [ann("n1", "2026-01-04T00:00:00Z", text="newer"), ann("c1", "2026-01-01T00:00:00Z", "clip", clip="c" * 64)]}
    merged = bookmarks.merge_states(stored, incoming)
    assert merged["version"] == 2
    by_id = {a["id"]: a for a in merged["annotations"]}
    assert by_id["n1"]["text"] == "newer"
    assert "h1" not in by_id
    assert by_id["c1"]["clip"] == "c" * 64
    assert by_id["c1"]["type"] == "clip"


def test_old_reader_save_keeps_annotations():
    stored = {"version": 2, "bookmarks": [], "deleted": {}, "annotations": [ann("n1", "2026-01-02T00:00:00Z")]}
    old_client = {"version": 1, "bookmarks": [{"id": "b1", "location": "epubcfi(/6/4)"}], "deleted": {}, "position": None}
    merged = bookmarks.merge_states(stored, old_client, incoming_has_annotations=False)
    assert [a["id"] for a in merged["annotations"]] == ["n1"]
    assert [b["id"] for b in merged["bookmarks"]] == ["b1"]


def test_deleted_annotation_can_be_readded_later():
    stored = {"version": 2, "bookmarks": [], "deleted": {"n1": "2026-01-02T00:00:00Z"}, "annotations": []}
    incoming = {"version": 2, "bookmarks": [], "deleted": {}, "annotations": [ann("n1", "2026-01-03T00:00:00Z")]}
    merged = bookmarks.merge_states(stored, incoming)
    assert [a["id"] for a in merged["annotations"]] == ["n1"]
    assert "n1" not in merged["deleted"]


class Backend:
    def __init__(self):
        self.notes = {BOOK: {"comment": "keep me", "bookmarks": json.dumps({"version": 1, "bookmarks": [], "deleted": {}, "position": None})}}
        self.tags = {}
        self.files = {}
        self.rels = []
        self._client = self

    def get_note(self, h):
        return dict(self.notes.get(h, {}))

    def set_note(self, h, name, text):
        self.notes.setdefault(h, {})[name] = text
        return True

    def add_tags_bulk(self, items, service_name=None):
        for h, tags in items:
            self.tags.setdefault(h, []).extend(tags)
        return True

    def add_file(self, path):
        import hashlib
        data = Path(path).read_bytes()
        h = hashlib.sha256(data).hexdigest()
        self.files[h] = data
        return {"hash": h, "status": 1}

    def search_files(self, tags, **kw):
        return {"hashes": [h for h, t in self.tags.items() if tags[0] in t]}

    def set_relationship(self, a, b, rel):
        self.rels.append((a, b, rel))
        return {}

    def get_file(self, h, **kw):
        return None


def setup(monkeypatch):
    backend = Backend()
    monkeypatch.setattr(bookmarks, "_hydrus_backend", lambda instance: backend)
    return backend


def test_save_keeps_other_notes_and_exports_markdown(monkeypatch):
    backend = setup(monkeypatch)
    result = bookmarks.save_bookmarks(file_hash=BOOK, data={"version": 2, "bookmarks": [], "deleted": {}, "annotations": [ann("h1", "2026-01-01T00:00:00Z", "highlight", quote="Hello", label="Ch 1")]})
    assert result["saved"] is True
    assert backend.notes[BOOK]["comment"] == "keep me"
    stored = json.loads(backend.notes[BOOK]["bookmarks"])
    assert stored["version"] == 2 and stored["annotations"][0]["quote"] == "Hello"
    exported = bookmarks.export_annotations(file_hash=BOOK, title="Book")
    assert exported["saved"] is True
    assert "## Highlights" in backend.notes[BOOK]["reading notes"]
    assert "Hello" in backend.notes[BOOK]["reading notes"]
    assert backend.notes[BOOK]["comment"] == "keep me"


def test_clip_upload_tags_note_and_alternate(monkeypatch):
    backend = setup(monkeypatch)
    result = clips.save_clip(file_hash=BOOK, png=PNG, title="Sample", page="3", location="epubcfi(/6/2)")
    assert result["available"] is True
    clip = result["hash"]
    assert "clip-of:" + BOOK in backend.tags[clip]
    assert "title:Sample - p.3" in backend.tags[clip]
    assert "clip-page:3" in backend.tags[clip]
    note = json.loads(backend.notes[clip]["screen clip"])
    assert note["source"] == BOOK and note["page"] == "3"
    assert backend.rels == [(clip, BOOK, 3)]
    listed = clips.list_clips(file_hash=BOOK)
    assert [c["hash"] for c in listed["clips"]] == [clip]
    assert listed["clips"][0]["page"] == "3"
    # Records from the bookmarks note are merged even if the tag search misses them.
    merged = clips.list_clips(file_hash=BOOK, records=[{"clip": "d" * 64, "location": "x"}])
    assert {c["hash"] for c in merged["clips"]} == {clip, "d" * 64}


def test_clip_rejects_non_png(monkeypatch):
    setup(monkeypatch)
    try:
        clips.save_clip(file_hash=BOOK, png=base64.b64encode(b"\xff\xd8jpeg").decode())
    except clips.ClipsError as exc:
        assert "PNG" in str(exc)
    else:
        raise AssertionError("expected ClipsError")


def test_plugin_version_and_routes():
    assert foliate.FoliatePlugin.PLUGIN_VERSION == "0.5.0"
    routes = foliate.FoliatePlugin.HTTP_ROUTES if hasattr(foliate.FoliatePlugin, "HTTP_ROUTES") else None
    if routes is not None:
        assert "POST /annotations/export" in routes


def test_reader_assets_include_notes_and_clips():
    web = PLUGIN_REPO_ROOT / "foliate" / "web"
    html = (web / "reader.html").read_text(encoding="utf-8")
    assert "#notes-panel" in html and "#clip-menu" in html
    reader = (web / "ebook-reader.js").read_text(encoding="utf-8")
    assert "reader-notes.js" in reader and "reader-clips.js" in reader
    assert "medeia-reader-prefs" in reader
    clip = (web / "foliate" / "screen-clip.js").read_text(encoding="utf-8")
    assert "image/png" in clip and "image/jpeg" not in clip
    assert "__clipDebug" not in clip
    clips_ui = (web / "foliate" / "reader-clips.js").read_text(encoding="utf-8")
    assert "openClipDetails(window, clip.hash, this.identity)" in clips_ui
