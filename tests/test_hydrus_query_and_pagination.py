from __future__ import annotations

import json
from types import SimpleNamespace
from typing import Any, Dict, List

import pytest

from hydrusnetwork import HydrusNetwork as HydrusPlugin
from hydrusnetwork.store_backend import (
    HydrusStoreOperations,
    _broaden_wildcard_tags,
    _item_matches_wildcard_globs,
    _split_structured_tag_query,
    _text_hits_excludes,
)


class _FakeResponse:
    def __init__(self, status_code: int, payload: Any) -> None:
        self.status_code = status_code
        self._payload = payload
        self.text = json.dumps(payload) if not isinstance(payload, str) else payload

    def json(self) -> Any:
        if isinstance(self._payload, str):
            return json.loads(self._payload)
        return self._payload


def _make_meta(file_id: int, titles: List[str], extra_tags: List[str] | None = None, ext: str = ".mp3") -> Dict[str, Any]:
    tags = [f"title:{t}" for t in titles] + list(extra_tags or [])
    return {
        "file_id": file_id,
        "hash": f"{file_id:064x}",
        "size": 1000 + file_id,
        "ext": ext,
        "mime": "audio/mpeg",
        "tags": {
            "svc": {
                "storage_tags": {"0": tags},
                "display_tags": {"0": tags},
            }
        },
        "known_urls": [f"https://example.invalid/file/{file_id}"],
    }


def _make_store(monkeypatch: pytest.MonkeyPatch, responder) -> HydrusStoreOperations:
    store = HydrusStoreOperations.__new__(HydrusStoreOperations)
    store.NAME = "hydrus_main"
    store.URL = "http://127.0.0.1:45869"
    store.API = "test-key"
    store._client = SimpleNamespace(timeout=5.0)
    store._last_search_total = None

    class _FakeHttpx:
        def get(self, url: str, params: dict | None = None, headers: dict | None = None, follow_redirects: bool = True):
            return responder(url, params or {})

    monkeypatch.setattr("hydrusnetwork.store_backend.get_shared_httpx_client", lambda **kw: _FakeHttpx())
    return store


def test_split_structured_tag_query_commas_and_mixed():
    assert _split_structured_tag_query("person:manly p hall,title:*cell*") == [
        "person:manly p hall",
        "title:*cell*",
    ]
    assert _split_structured_tag_query("person:manly p hall, title:*cell*") == [
        "person:manly p hall",
        "title:*cell*",
    ]
    assert _split_structured_tag_query("person:manly p hall, adepts") == [
        "person:manly p hall",
        "adepts",
    ]
    assert _split_structured_tag_query("adepts, person:manly p hall") == [
        "adepts",
        "person:manly p hall",
    ]
    assert _split_structured_tag_query("title:*adepts*") == ["title:*adepts*"]
    assert _split_structured_tag_query("person:manly p hall title:*cell*") == [
        "person:manly p hall",
        "title:*cell*",
    ]
    assert _split_structured_tag_query("manly, hall") == []


def test_item_matches_wildcard_globs_checks_secondary_title_tags():
    all_tags = ["title:first lecture", "title:secret adepts of antiquity", "person:manly p hall"]
    assert _item_matches_wildcard_globs("first lecture", all_tags, ["title:*adepts*"]) is True
    assert _item_matches_wildcard_globs("first lecture", all_tags, ["title:*nonexistent*"]) is False


def test_text_hits_excludes_supports_wildcards():
    tags = ["title:intro", "title:the cell of knowledge", "person:manly p hall"]
    assert _text_hits_excludes("intro", tags, ["title:*cell*"]) is True
    assert _text_hits_excludes("intro", tags, ["title:*adepts*"]) is False
    assert _text_hits_excludes("cell biology", ["person:manly p hall"], ["title:*cell*"]) is True
    assert _text_hits_excludes("intro", ["person:manly p hall", "alchemy"], ["*chem*"]) is True


def test_broaden_wildcard_tags():
    assert _broaden_wildcard_tags(["title:*adepts*"]) == ["title:*"]
    assert _broaden_wildcard_tags(["person:manly p hall", "title:*cell*"]) == [
        "person:manly p hall",
        "title:*",
    ]
    assert _broaden_wildcard_tags(["person:manly p hall", "-title:*cell*"]) == [
        "person:manly p hall",
    ]


def test_title_wildcard_falls_back_to_broad_namespace_on_empty_result(monkeypatch: pytest.MonkeyPatch):
    metas = {
        1: _make_meta(1, ["Ancient Mysteries"]),
        2: _make_meta(2, ["First Tag", "The Adepts in the Western Tradition"]),
        3: _make_meta(3, ["Philosophy of Plato"]),
    }
    search_calls: List[List[str]] = []

    def responder(url: str, params: dict) -> _FakeResponse:
        if url.endswith("/get_files/search_files"):
            tags = json.loads(params["tags"])
            search_calls.append(tags)
            if tags == ["title:*adepts*"]:
                return _FakeResponse(200, {"file_ids": []})
            if tags == ["title:*"]:
                return _FakeResponse(200, {"file_ids": [1, 2, 3]})
            return _FakeResponse(200, {"file_ids": []})
        if url.endswith("/get_files/file_metadata"):
            ids = json.loads(params["file_ids"])
            return _FakeResponse(200, {"metadata": [metas[i] for i in ids if i in metas]})
        raise AssertionError(f"Unexpected URL: {url}")

    store = _make_store(monkeypatch, responder)
    rows = store.search("title:*adepts*", limit=50)
    assert [r["file_id"] for r in rows] == [2]
    assert store._last_search_total == 1
    assert search_calls == [["title:*adepts*"], ["title:*"]]


def test_and_wildcard_fallback_on_http_400_and_no_prefilter_50_cap(monkeypatch: pytest.MonkeyPatch):
    # 120 files by manly p hall; only file_ids 75 and 110 contain "cell" in title
    metas = {
        i: _make_meta(
            i,
            [f"Lecture {i} about Cell Structure" if i in (75, 110) else f"Lecture {i} general"],
            extra_tags=["person:manly p hall"],
        )
        for i in range(1, 121)
    }
    search_calls: List[List[str]] = []

    def responder(url: str, params: dict) -> _FakeResponse:
        if url.endswith("/get_files/search_files"):
            tags = json.loads(params["tags"])
            search_calls.append(tags)
            if "title:*cell*" in tags:
                return _FakeResponse(400, {"error": "leading wildcard unsupported"})
            if tags == ["person:manly p hall", "title:*"]:
                return _FakeResponse(200, {"file_ids": list(range(1, 121))})
            return _FakeResponse(200, {"file_ids": []})
        if url.endswith("/get_files/file_metadata"):
            ids = json.loads(params["file_ids"])
            return _FakeResponse(200, {"metadata": [metas[i] for i in ids if i in metas]})
        raise AssertionError(f"Unexpected URL: {url}")

    store = _make_store(monkeypatch, responder)
    rows = store.search("person:manly p hall,title:*cell*", limit=50)
    assert [r["file_id"] for r in rows] == [75, 110]
    assert store._last_search_total == 2
    assert search_calls == [
        ["person:manly p hall", "title:*cell*"],
        ["person:manly p hall", "title:*"],
    ]

    # Pagination over filtered results
    page2 = store.search("person:manly p hall,title:*cell*", limit=1, offset=1)
    assert [r["file_id"] for r in page2] == [110]
    assert store._last_search_total == 2


def test_single_store_offset_pagination(monkeypatch: pytest.MonkeyPatch):
    metas = {i: _make_meta(i, [f"Lecture {i}"], extra_tags=["person:manly p hall"]) for i in range(1, 121)}
    fetched_batches: List[List[int]] = []

    def responder(url: str, params: dict) -> _FakeResponse:
        if url.endswith("/get_files/search_files"):
            return _FakeResponse(200, {"file_ids": list(range(1, 121))})
        if url.endswith("/get_files/file_metadata"):
            ids = json.loads(params["file_ids"])
            fetched_batches.append(ids)
            return _FakeResponse(200, {"metadata": [metas[i] for i in ids if i in metas]})
        raise AssertionError(f"Unexpected URL: {url}")

    store = _make_store(monkeypatch, responder)
    p1 = store.search("person:manly p hall", limit=50, offset=0)
    assert [r["file_id"] for r in p1] == list(range(1, 51))
    assert store._last_search_total == 120

    p2 = store.search("person:manly p hall", limit=50, offset=50)
    assert [r["file_id"] for r in p2] == list(range(51, 101))
    assert store._last_search_total == 120

    p3 = store.search("person:manly p hall", limit=50, offset=100)
    assert [r["file_id"] for r in p3] == list(range(101, 121))
    assert store._last_search_total == 120

    # Fast path only hydrated the requested slice per page
    assert fetched_batches == [list(range(1, 51)), list(range(51, 101)), list(range(101, 121))]


def test_multi_instance_offset_pagination():
    class _StubBackend:
        def __init__(self, name: str, count: int) -> None:
            self._name = name
            self._items = [
                {
                    "hash": f"{idx:064x}",
                    "name": f"{name}-{idx}",
                    "title": f"{name}-{idx}",
                    "size": 100,
                    "store": name,
                    "tag": ["person:manly p hall"],
                    "file_id": idx,
                    "url": f"hydrus://{name}/{idx:064x}",
                }
                for idx in range(count)
            ]
            self._last_search_total = 0

        def search(self, query: str, limit: int = 50, offset: int = 0, **kwargs: Any) -> List[Dict[str, Any]]:
            self._last_search_total = len(self._items)
            return self._items[offset : offset + limit]

    plugin = HydrusPlugin()
    stores = [
        ("store_a", _StubBackend("store_a", 30)),
        ("store_b", _StubBackend("store_b", 60)),
        ("store_c", _StubBackend("store_c", 20)),
    ]
    plugin.iter_backends = lambda target=None: iter(stores)  # type: ignore[method-assign]

    p1 = plugin.search("person:manly p hall", limit=50, filters={"instance": "*"}, offset=0)
    assert len(p1) == 50
    assert p1[0].title == "store_a-0"
    assert p1[29].title == "store_a-29"
    assert p1[30].title == "store_b-0"
    assert p1[49].title == "store_b-19"
    assert plugin.last_search_total == 110

    p2 = plugin.search("person:manly p hall", limit=50, filters={"instance": "*"}, offset=40)
    assert len(p2) == 50
    assert p2[0].title == "store_b-10"
    assert p2[49].title == "store_b-59"
    assert plugin.last_search_total == 110

    p3 = plugin.search("person:manly p hall", limit=50, filters={"instance": "*"}, offset=95)
    assert len(p3) == 15
    assert p3[0].title == "store_c-5"
    assert p3[14].title == "store_c-19"
    assert plugin.last_search_total == 110
