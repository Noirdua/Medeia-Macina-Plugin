from __future__ import annotations

import importlib
import sys
from pathlib import Path

PLUGIN_REPO_ROOT = Path(__file__).resolve().parents[1]
if str(PLUGIN_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(PLUGIN_REPO_ROOT))

extras = importlib.import_module("hydrusnetwork.details_extras")

A = "a" * 64
B = "b" * 64
C = "c" * 64
D = "d" * 64


class FakeClient:
    def __init__(self):
        self.calls = []

    def _get(self, endpoint, query=None):
        import json

        self.calls.append((endpoint, dict(query or {})))
        hashes = json.loads(query["hashes"])
        meta = []
        for h in hashes:
            item = {
                "hash": h,
                "ext": ".jpg",
                "mime": "image/jpeg",
                "tags": {"abc": {"display_tags": {"0": [f"title:picture {h[0]}", "artist:someone"]}}},
            }
            if query.get("include_notes") == "true" and h == A:
                item["notes"] = {"comment": "hello\nworld", "bookmarks": '{"version": 1, "bookmarks": []}'}
            meta.append(item)
        return {"metadata": meta}

    def get_file_relationships(self, file_hash):
        self.calls.append(("relationships", file_hash))
        return {
            "file_relationships": {
                A: {"is_king": False, "king": B, "8": [A, B], "3": [C], "0": [], "1": [D]},
            }
        }


class FakeBackend:
    NAME = "rpi"

    def __init__(self):
        self._client = FakeClient()


def test_parse_relationships_groups_and_king():
    parsed = extras.parse_relationships(
        {"file_relationships": {A: {"is_king": False, "king": B, "8": [A, B], "3": [C], "0": [], "1": []}}}, A
    )
    assert parsed["king"] == B and parsed["is_king"] is False
    kinds = {g["kind"]: g for g in parsed["groups"]}
    assert set(kinds) == {"duplicates", "alternates"}
    assert kinds["duplicates"]["count"] == 1
    assert kinds["alternates"]["hashes"] == [A, C]


def test_lone_self_duplicate_is_not_a_relation():
    parsed = extras.parse_relationships({"file_relationships": {A: {"is_king": True, "king": A, "8": [A]}}}, A)
    assert parsed["groups"] == [] and parsed["is_king"] is False


def test_build_details_extras_batches_and_caches():
    extras.clear_cache()
    backend = FakeBackend()
    result = extras.build_details_extras(backend, A, "rpi")
    assert [n["name"] for n in result["notes"]] == ["bookmarks", "comment"]
    groups = {g["kind"]: g for g in result["relations"]["groups"]}
    assert set(groups) == {"duplicates", "alternates", "false_positive"}
    dup = groups["duplicates"]["items"]
    assert dup[0]["hash"] == B and dup[0]["is_king"] is True
    assert any(item["is_self"] for item in dup)
    assert dup[0]["title"] == "picture b"
    # one notes metadata call, one relationships call, one batched related metadata call
    assert len(backend._client.calls) == 3
    extras.build_details_extras(backend, A, "rpi")
    assert len(backend._client.calls) == 3  # cached


def test_bad_hash():
    import pytest

    with pytest.raises(ValueError):
        extras.build_details_extras(FakeBackend(), "nope", "rpi")


def test_version_bumped():
    plugin = importlib.import_module("hydrusnetwork")
    versions = [getattr(obj, "PLUGIN_VERSION", None) for obj in vars(plugin).values() if isinstance(obj, type)]
    assert "1.0.10" in versions
