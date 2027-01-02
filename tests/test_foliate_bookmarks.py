from __future__ import annotations

import importlib
import json
import shutil
import sys
from pathlib import Path

import pytest

PLUGIN_REPO_ROOT = Path(__file__).resolve().parents[1]
if str(PLUGIN_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(PLUGIN_REPO_ROOT))

bookmarks = importlib.import_module("foliate.bookmarks")
foliate = importlib.import_module("foliate")

HASH = "b" * 64


class FakeBackend:
    def __init__(self, notes=None):
        self.notes = dict(notes or {})
        self.saved = []

    def get_note(self, file_hash):
        return dict(self.notes)

    def set_note(self, file_hash, name, text):
        self.notes[name] = text
        self.saved.append((file_hash, name, text))
        return True


class FakeHydrus:
    def __init__(self, backend):
        self.backend = backend

    def resolve_backend(self, instance):
        return instance or "rpi", self.backend


@pytest.fixture()
def hydrus(monkeypatch):
    backend = FakeBackend({"text": "book text", "comment": "keep me"})
    fake = FakeHydrus(backend)
    import PluginCore.registry as registry

    monkeypatch.setattr(registry, "get_plugin", lambda name, config=None: fake if name == "hydrusnetwork" else None)
    return backend


def _bm(ident, updated, label="", location=None):
    return {"id": ident, "location": location or f"epubcfi(/6/{ident})", "label": label, "created": updated, "updated": updated}


def test_load_empty_note(hydrus):
    result = bookmarks.load_bookmarks(file_hash=HASH, instance="rpi")
    assert result["available"] is True and result["exists"] is False
    assert result["data"]["bookmarks"] == [] and result["data"]["version"] == 1


def test_save_writes_only_bookmarks_note(hydrus):
    data = {"version": 1, "bookmarks": [_bm("a", "2026-12-31T10:00:00Z", "Chapter 1")], "position": {"location": "epubcfi(/6/2)", "updated": "2026-12-31T10:00:00Z"}}
    result = bookmarks.save_bookmarks(file_hash=HASH, instance="rpi", data=data)
    assert result["saved"] is True
    assert [name for _, name, _ in hydrus.saved] == ["bookmarks"]
    stored = json.loads(hydrus.notes["bookmarks"])
    assert stored["version"] == 1
    assert stored["bookmarks"][0]["label"] == "Chapter 1"
    assert stored["position"]["location"] == "epubcfi(/6/2)"
    assert "\n" in hydrus.notes["bookmarks"]  # readable, pretty printed
    assert hydrus.notes["text"] == "book text" and hydrus.notes["comment"] == "keep me"
    loaded = bookmarks.load_bookmarks(file_hash=HASH)
    assert loaded["data"]["bookmarks"][0]["id"] == "a"


def test_merge_last_write_wins_per_bookmark_and_tombstones(hydrus):
    bookmarks.save_bookmarks(file_hash=HASH, data={"bookmarks": [_bm("a", "2026-12-31T10:00:00Z", "old"), _bm("b", "2026-12-31T10:00:00Z", "bee")]})
    # Another device renamed "a" later, deleted "b", and added "c".
    incoming = {
        "bookmarks": [_bm("a", "2026-12-31T11:00:00Z", "new"), _bm("c", "2026-12-31T11:00:00Z", "cee")],
        "deleted": {"b": "2026-12-31T11:00:00Z"},
    }
    result = bookmarks.save_bookmarks(file_hash=HASH, data=incoming)
    labels = {item["id"]: item["label"] for item in result["data"]["bookmarks"]}
    assert labels == {"a": "new", "c": "cee"}
    # A stale device sends its old copy of "b" and an older "a": nothing comes back or regresses.
    stale = {"bookmarks": [_bm("a", "2026-12-31T10:30:00Z", "stale"), _bm("b", "2026-12-31T10:00:00Z", "bee")]}
    result = bookmarks.save_bookmarks(file_hash=HASH, data=stale)
    labels = {item["id"]: item["label"] for item in result["data"]["bookmarks"]}
    assert labels == {"a": "new", "c": "cee"}


def test_position_newest_wins(hydrus):
    bookmarks.save_bookmarks(file_hash=HASH, data={"position": {"location": "p2", "updated": "2026-12-31T12:00:00Z"}})
    result = bookmarks.save_bookmarks(file_hash=HASH, data={"position": {"location": "p1", "updated": "2026-12-31T11:00:00Z"}})
    assert result["data"]["position"]["location"] == "p2"


def test_foreign_bookmarks_note_is_not_overwritten(hydrus):
    hydrus.notes["bookmarks"] = "my own handwritten bookmarks"
    loaded = bookmarks.load_bookmarks(file_hash=HASH)
    assert loaded["available"] is False
    saved = bookmarks.save_bookmarks(file_hash=HASH, data={"bookmarks": [_bm("a", "2026-12-31T10:00:00Z")]})
    assert saved["available"] is False and saved["saved"] is False
    assert hydrus.notes["bookmarks"] == "my own handwritten bookmarks"


def test_no_hydrus_reports_unavailable(monkeypatch):
    import PluginCore.registry as registry

    monkeypatch.setattr(registry, "get_plugin", lambda name, config=None: None)
    assert bookmarks.load_bookmarks(file_hash=HASH)["available"] is False
    assert bookmarks.save_bookmarks(file_hash=HASH, data={})["available"] is False


def test_bad_hash_rejected():
    with pytest.raises(bookmarks.BookmarksError):
        bookmarks.load_bookmarks(file_hash="nope")


def test_plugin_routes(hydrus):
    plugin = foliate.FoliatePlugin()
    assert foliate.FoliatePlugin.PLUGIN_VERSION == "0.6.1"
    status, payload = plugin.handle_http_route("POST", "/bookmarks", body={"hash": HASH, "data": {"bookmarks": [_bm("a", "2026-12-31T10:00:00Z")]}})
    assert status == 200 and payload["saved"] is True
    status, payload = plugin.handle_http_route("GET", "/bookmarks", query={"hash": [HASH], "instance": ["rpi"]})
    assert status == 200 and payload["data"]["bookmarks"][0]["id"] == "a"
    status, payload = plugin.handle_http_route("GET", "/bookmarks", query={"hash": ["x"]})
    assert status == 400


def test_reader_assets_include_bookmarks_ui():
    web = PLUGIN_REPO_ROOT / "foliate" / "web"
    html = (web / "reader.html").read_text(encoding="utf-8")
    js = (web / "ebook-reader.js").read_text(encoding="utf-8")
    assert 'id="bookmark-toggle"' in html and 'id="bookmarks-panel"' in html
    assert "/reader/bookmarks" in js
    assert (web / "foliate" / "bookmarks.js").is_file()


def test_bookmarks_js_merge_matches_python(tmp_path):
    node = shutil.which("node")
    if not node:
        pytest.skip("node not installed")
    import subprocess

    module = (PLUGIN_REPO_ROOT / "foliate" / "web" / "foliate" / "bookmarks.js").as_uri()
    script = f"""
    import * as b from {json.dumps(module)};
    const a = {{bookmarks: [{{id:'a', location:'x', label:'old', created:'2026-12-31T10:00:00Z', updated:'2026-12-31T10:00:00Z'}}, {{id:'b', location:'y', created:'2026-12-31T10:00:00Z', updated:'2026-12-31T10:00:00Z'}}]}};
    const c = {{bookmarks: [{{id:'a', location:'x', label:'new', created:'2026-12-31T10:00:00Z', updated:'2026-12-31T11:00:00Z'}}], deleted: {{b: '2026-12-31T11:00:00Z'}}}};
    const m = b.mergeStates(a, c);
    const ident = b.bookIdentity('?src=' + encodeURIComponent('http://api:8000/reader/file?token=t&url=http://h/x&hash={HASH}&instance=rpi') + '&filename=x.epub');
    const label = b.defaultLabel({{chapter: 'Chapter 2', snippet: '  It was   the best of times '}});
    console.log(JSON.stringify({{ids: m.bookmarks.map(x => [x.id, x.label]), ident, label, bad: b.parseNote('hand written')}}));
    """
    out = subprocess.run([node, "--input-type=module", "-e", script], capture_output=True, text=True, check=True)
    data = json.loads(out.stdout)
    assert data["ids"] == [["a", "new"]]
    assert data["ident"]["hash"] == HASH and data["ident"]["instance"] == "rpi"
    assert data["label"] == "Chapter 2 — It was the best of times"
    assert data["bad"] is None
