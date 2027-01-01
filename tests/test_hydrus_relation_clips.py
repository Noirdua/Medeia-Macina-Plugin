import importlib
import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

extras = importlib.import_module("hydrusnetwork.details_extras")
BOOK = "a" * 64
CLIP = "b" * 64
NOTE_CLIP = "c" * 64
ALT = "d" * 64
UNKNOWN = "e" * 64


class Client:
    def __init__(self):
        self.calls = []
        self.rels = {
            BOOK: {"is_king": True, "king": BOOK, "8": [], "3": [CLIP, NOTE_CLIP, ALT]},
            CLIP: {"is_king": True, "king": CLIP, "8": [], "3": [BOOK, ALT]},
        }
        self.meta = {
            BOOK: {"tags": {"s": {"display_tags": {"0": ["title:book"]}}}},
            CLIP: {"tags": {"s": {"display_tags": {"0": ["title:book - p.76", "clip-of:" + BOOK, "clip-page:76"]}}}},
            NOTE_CLIP: {"notes": {"screen clip": json.dumps({"source": BOOK, "page": "80"})}},
            ALT: {"tags": {"s": {"display_tags": {"0": ["title:other"]}}}},
        }

    def _get(self, endpoint, query=None):
        self.calls.append((endpoint, dict(query or {})))
        result = []
        for h in json.loads(query["hashes"]):
            data = dict(self.meta.get(h) or {})
            data["hash"] = h
            if query.get("include_notes") != "true":
                data.pop("notes", None)
            result.append(data)
        return {"metadata": result}

    def get_file_relationships(self, h):
        self.calls.append(("relationships", h))
        return {"file_relationships": {h: self.rels[h]}}


@pytest.fixture
def client():
    extras.clear_cache()
    yield Client()
    extras.clear_cache()


def build(client, h):
    extras.clear_cache()
    backend = type("Backend", (), {"_client": client, "NAME": "rpi"})()
    return extras.build_details_extras(backend, h, "rpi")["relations"]


@pytest.mark.parametrize("current", [BOOK, CLIP])
def test_file_without_duplicates_is_not_king(client, current):
    rel = build(client, current)
    assert rel["is_king"] is False
    assert rel["king"] == ""
    group = rel["groups"][0]
    assert group["kind"] == "alternates"
    assert not any(item["is_king"] for item in group["items"])
    assert any(item["is_self"] for item in group["items"])


def test_king_is_marked_only_in_duplicates(client):
    client.rels[BOOK] = {"is_king": True, "king": BOOK, "8": [BOOK, NOTE_CLIP], "3": [CLIP, ALT, BOOK], "0": [ALT]}
    rel = build(client, BOOK)
    assert rel["is_king"] is True
    for group in rel["groups"]:
        kings = [item["hash"] for item in group["items"] if item["is_king"]]
        assert kings == ([BOOK] if group["kind"] == "duplicates" else [])

    client.rels[BOOK] = {"is_king": False, "king": NOTE_CLIP, "8": [BOOK, NOTE_CLIP], "3": [CLIP]}
    rel = build(client, BOOK)
    assert rel["is_king"] is False
    assert rel["king"] == NOTE_CLIP


@pytest.mark.parametrize("king", [None, "", "unknown", 123, UNKNOWN, [BOOK]])
def test_unknown_king_is_not_displayed(client, king):
    client.rels[BOOK] = {"is_king": True, "king": king, "8": [BOOK, ALT], "3": [CLIP]}
    rel = build(client, BOOK)
    assert rel["is_king"] is False
    assert rel["king"] == ""
    assert not any(item["is_king"] for group in rel["groups"] for item in group["items"])
    assert not any(UNKNOWN in json.loads(q["hashes"]) for endpoint, q in client.calls if endpoint != "relationships")


def test_missing_king_and_self_only_duplicates(client):
    client.rels[BOOK] = {"is_king": False, "8": [BOOK, ALT]}
    assert build(client, BOOK)["king"] == ""
    client.rels[BOOK] = {"is_king": True, "king": BOOK, "8": [BOOK], "3": [CLIP]}
    assert build(client, BOOK)["is_king"] is False


def test_screen_clips_are_labeled_from_batched_tags_and_notes(client):
    rel = build(client, BOOK)
    items = {item["hash"]: item for item in rel["groups"][0]["items"]}
    assert items[CLIP]["clip_label"] == "Clip · p.76"
    assert items[CLIP]["clip_role"] == "clip"
    assert items[NOTE_CLIP]["clip_label"] == "Clip · p.80"
    assert "clip_label" not in items[ALT]
    assert "clip_label" not in items[BOOK]
    assert len(client.calls) == 3

    client.calls.clear()
    rel = build(client, CLIP)
    items = {item["hash"]: item for item in rel["groups"][0]["items"]}
    assert items[BOOK]["clip_label"] == "Source"
    assert items[BOOK]["clip_role"] == "source"
    assert "clip_label" not in items[ALT]
    assert len(client.calls) == 3

    # A clip known only by its note also identifies its source.
    client.rels[NOTE_CLIP] = {"king": NOTE_CLIP, "3": [BOOK]}
    rel = build(client, NOTE_CLIP)
    assert next(i for i in rel["groups"][0]["items"] if i["hash"] == BOOK)["clip_label"] == "Source"


def test_deleted_clip_tags_and_invalid_notes_are_ignored(client):
    client.meta[CLIP] = {
        "tags": {"s": {"display_tags": {"1": ["clip-of:" + BOOK]}}},
        "notes": {"screen clip": "not json"},
    }
    client.meta[NOTE_CLIP] = {"tags": {"s": {"storage_tags": {"0": ["clip-of:" + BOOK]}}}}
    items = {item["hash"]: item for item in build(client, BOOK)["groups"][0]["items"]}
    assert "clip_label" not in items[CLIP]
    assert items[NOTE_CLIP]["clip_label"] == "Clip"
