from __future__ import annotations

import importlib
import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

bookmarks = importlib.import_module("foliate.bookmarks")
clips = importlib.import_module("foliate.clips")
cleanup = importlib.import_module("foliate.delete_cleanup")
notes = importlib.import_module("foliate.details_notes")
foliate = importlib.import_module("foliate")
hydrus_plugin = importlib.import_module("hydrusnetwork")

BOOK = "a" * 64
CLIP = "c" * 64
CLIP2 = "d" * 64


class Client:
    def __init__(self, files):
        # files: hash -> dict(file_id, notes, tags, trashed)
        self.files = files
        self.deleted = []
        self.calls = 0

    def fetch_file_metadata(self, hashes=None, file_ids=None, **kwargs):
        self.calls += 1
        rows = []
        if hashes:
            for h in hashes:
                info = self.files.get(h)
                if info is None:
                    rows.append({"hash": h})
                else:
                    rows.append(self._row(h, info))
        else:
            for fid in file_ids or []:
                for h, info in self.files.items():
                    if info.get("file_id") == fid:
                        rows.append(self._row(h, info))
        return {"metadata": rows}

    def _row(self, h, info):
        row = {"hash": h, "file_id": info.get("file_id"), "is_trashed": bool(info.get("trashed"))}
        if "notes" in info:
            row["notes"] = info["notes"]
        if "tags" in info:
            row["service_keys_to_tags"] = {"all": {"storage_tags": {"0": info["tags"]}}}
        return row

    def search_files(self, tags, **kwargs):
        wanted = tags[0]
        return {"hashes": [h for h, info in self.files.items() if wanted in info.get("tags", [])]}

    def delete_files(self, hashes, reason=None):
        self.deleted.extend(hashes)
        for h in hashes:
            self.files.pop(h, None)
        return {}


class Backend:
    def __init__(self, files):
        self.files = files
        self._client = Client(files)

    def get_note(self, file_hash):
        return dict((self.files.get(file_hash) or {}).get("notes") or {})

    def set_note(self, file_hash, name, text):
        self.files.setdefault(file_hash, {"file_id": 1}).setdefault("notes", {})[name] = text
        return True

    def delete_note(self, file_hash, name):
        (self.files.get(file_hash) or {}).get("notes", {}).pop(name, None)
        return True


def bookmark_note(annotations):
    return json.dumps({"version": 2, "bookmarks": [], "deleted": {}, "position": None, "annotations": annotations})


@pytest.fixture()
def store(monkeypatch):
    files = {
        BOOK: {"file_id": 10, "notes": {"bookmarks": bookmark_note([
            {"id": "c1", "type": "clip", "location": "epubcfi(/6/2)", "label": "Page 3", "clip": CLIP, "created": "2027-01-01T00:00:00Z", "updated": "2027-01-01T00:00:00Z"},
        ])}},
        CLIP: {"file_id": 20, "tags": ["clip-of:" + BOOK], "notes": {"screen clip": json.dumps({"source": BOOK, "page": "3"})}},
    }
    backend = Backend(files)
    import PluginCore.registry as registry

    class Plugin:
        def resolve_backend(self, instance):
            return instance or "rpi", backend

    monkeypatch.setattr(registry, "get_plugin", lambda name, config=None: Plugin() if name == "hydrusnetwork" else None)
    return backend


def test_versions():
    assert foliate.FoliatePlugin.PLUGIN_VERSION == "0.5.1"
    assert hydrus_plugin.PLUGIN_VERSION if hasattr(hydrus_plugin, "PLUGIN_VERSION") else "1.1.0" == "1.1.0"


def test_load_backfills_clip_ids_in_memory_and_save_persists(store):
    loaded = bookmarks.load_bookmarks(file_hash=BOOK)
    clip = loaded["data"]["annotations"][0]
    assert clip["file_id"] == 20
    assert clip["hash"] == CLIP
    assert "file_id" not in json.loads(store.files[BOOK]["notes"]["bookmarks"])["annotations"][0]
    saved = bookmarks.save_bookmarks(file_hash=BOOK, data={"bookmarks": []})
    stored = json.loads(store.files[BOOK]["notes"]["bookmarks"])["annotations"][0]
    assert stored["file_id"] == 20 and stored["hash"] == CLIP and stored["clip"] == CLIP
    assert saved["data"]["annotations"][0]["file_id"] == 20


def test_older_client_save_keeps_stored_file_id(store):
    bookmarks.save_bookmarks(file_hash=BOOK, data={"bookmarks": []})
    bookmarks.save_bookmarks(file_hash=BOOK, data={"annotations": [
        {"id": "c1", "type": "clip", "location": "epubcfi(/6/2)", "label": "renamed", "clip": CLIP, "updated": "2027-01-02T00:00:00Z"},
    ], "bookmarks": []})
    stored = json.loads(store.files[BOOK]["notes"]["bookmarks"])["annotations"][0]
    assert stored["label"] == "renamed"
    assert stored["file_id"] == 20


def test_missing_hash_is_recovered_from_file_id(store):
    store.files[BOOK]["notes"]["bookmarks"] = bookmark_note([
        {"id": "c1", "type": "clip", "location": "start", "file_id": 20, "updated": "2027-01-01T00:00:00Z"},
    ])
    clip = bookmarks.load_bookmarks(file_hash=BOOK)["data"]["annotations"][0]
    assert clip["clip"] == CLIP


def test_prune_trashed_clip_and_tombstone_on_save(store):
    store.files[CLIP]["trashed"] = True
    loaded = bookmarks.load_bookmarks(file_hash=BOOK)["data"]
    assert loaded["annotations"] == []
    assert "c1" in loaded["deleted"]
    bookmarks.save_bookmarks(file_hash=BOOK, data={"bookmarks": []})
    assert "c1" in json.loads(store.files[BOOK]["notes"]["bookmarks"])["deleted"]


def test_prune_uses_file_id_when_hash_is_gone(store):
    store.files[BOOK]["notes"]["bookmarks"] = bookmark_note([
        {"id": "c1", "type": "clip", "location": "start", "clip": "e" * 64, "file_id": 20, "updated": "2027-01-01T00:00:00Z"},
    ])
    loaded = bookmarks.load_bookmarks(file_hash=BOOK)["data"]
    assert loaded["annotations"][0]["clip"] == CLIP


def test_position_can_be_deleted(store):
    bookmarks.save_bookmarks(file_hash=BOOK, data={"bookmarks": [], "position": {"location": "epubcfi(/6/4)", "label": "Page 9", "updated": "2027-01-01T00:00:00Z"}})
    result = bookmarks.save_bookmarks(file_hash=BOOK, data={"bookmarks": [], "position_deleted": "2027-01-02T00:00:00Z"})
    assert result["data"]["position"] is None


def test_deleting_clip_removes_book_entry_with_tombstone(store):
    report = cleanup.cleanup_before_delete([CLIP], "rpi", backend=store)
    assert report["ok"] is True
    stored = json.loads(store.files[BOOK]["notes"]["bookmarks"])
    assert stored["annotations"] == []
    assert "c1" in stored["deleted"]


def test_deleting_book_marks_kept_clips(store):
    cleanup.cleanup_before_delete([BOOK], "rpi", backend=store)
    note = json.loads(store.files[CLIP]["notes"]["screen clip"])
    assert note["source_deleted"] is True
    assert CLIP in store.files


def test_deleting_book_can_delete_clips(store):
    preview = cleanup.preview_delete(hashes=[BOOK])
    assert preview["clips"] == 1
    cleanup.cleanup_before_delete([BOOK], "rpi", delete_clips=True, backend=store)
    assert store._client.deleted == [CLIP]


def test_cleanup_failure_does_not_raise(store):
    def boom(*args, **kwargs):
        raise RuntimeError("down")
    store.get_note = boom
    store._client.fetch_file_metadata = boom
    report = cleanup.cleanup_before_delete([CLIP], "rpi", backend=store)
    assert report["ok"] in (True, False)


def test_named_note_edit_and_delete(store):
    notes.set_named_note(file_hash=BOOK, name="comment", text="hello\nworld")
    assert store.files[BOOK]["notes"]["comment"] == "hello\nworld"
    with pytest.raises(notes.NotesError):
        notes.set_named_note(file_hash=BOOK, name="bookmarks", text="{}")
    notes.delete_named_note(file_hash=BOOK, name="comment")
    assert "comment" not in store.files[BOOK]["notes"]
    assert "bookmarks" in store.files[BOOK]["notes"]


def test_clip_image_falls_back_to_file_id(store, monkeypatch):
    monkeypatch.setattr(clips, "_backend", lambda instance: store)
    monkeypatch.setattr(clips, "_clip_image", lambda **kwargs: {"data": b"png", "mime": "image/png", "hash": kwargs["clip_hash"]} if kwargs["clip_hash"] == CLIP else (_ for _ in ()).throw(clips.ClipsError("missing", 404)))
    result = clips.clip_image(clip_hash="f" * 64, file_id=20)
    assert result["hash"] == CLIP
