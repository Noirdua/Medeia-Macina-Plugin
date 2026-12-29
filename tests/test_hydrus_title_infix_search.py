from __future__ import annotations

import fnmatch
import json
from types import SimpleNamespace

import pytest

from hydrusnetwork.store_backend import HydrusStoreOperations

AUTHOR = "person:example author"


class _Hydrus:
    """Simulate Hydrus file searches: wildcards apply to the selected namespace."""

    def __init__(self, monkeypatch, metas, mode="native", autocomplete=None):
        self.metas = metas
        self.mode = mode
        self.autocomplete = list(autocomplete or [])
        self.file_calls = []
        self.tag_calls = []
        self.store = HydrusStoreOperations.__new__(HydrusStoreOperations)
        self.store.NAME = "hydrus_main"
        self.store.URL = "http://127.0.0.1:45869"
        self.store.API = "test-key"
        self.store._client = SimpleNamespace(timeout=5.0)
        self.store._last_search_total = None
        monkeypatch.setattr("hydrusnetwork.store_backend.get_shared_httpx_client", lambda **kw: self)

    @staticmethod
    def matches(pred, meta):
        if isinstance(pred, list):
            return any(_Hydrus.matches(p, meta) for p in pred)
        pred = pred.lower()
        if pred == "system:everything":
            return True
        if pred.startswith("-"):
            return not _Hydrus.matches(pred[1:], meta)
        tags = meta["tags"]["svc"]["display_tags"]["0"]
        ns, sep, value = pred.partition(":")
        if not sep:
            ns, value = "", pred
        for tag in tags:
            tns, tsep, tvalue = tag.lower().partition(":")
            if not tsep:
                tns, tvalue = "", tag.lower()
            if (ns == "*" or ns == tns) and fnmatch.fnmatchcase(tvalue, value):
                return True
        return False

    def get(self, url, params=None, headers=None, follow_redirects=True):
        params = params or {}
        status = 200
        if url.endswith("/add_tags/search_tags"):
            self.tag_calls.append(params["search"])
            payload = {"tags": [{"value": t, "count": 1} for t in self.autocomplete]}
        elif url.endswith("/get_files/search_files"):
            preds = json.loads(params["tags"])
            self.file_calls.append(preds)
            specific_title = any(
                isinstance(p, str) and p.startswith("title:*") and p != "title:*"
                for p in preds
            )
            any_ns = any(isinstance(p, str) and p.startswith("*:") for p in preds)
            if self.mode != "native" and specific_title:
                if self.mode == "direct_400":
                    status = 400
                payload = {"file_ids": []}
            elif self.mode != "native" and any_ns and self.mode in {"broad", "autocomplete"}:
                payload = {"file_ids": []}
            elif self.mode == "autocomplete" and "title:*" in preds:
                payload = {"file_ids": []}
            elif any(isinstance(p, list) for p in preds) and self.mode == "no_or":
                status = 400
                payload = {"error": "bad request"}
            else:
                payload = {
                    "file_ids": [
                        fid for fid, meta in self.metas.items()
                        if all(self.matches(p, meta) for p in preds)
                    ]
                }
        elif url.endswith("/get_files/file_metadata"):
            ids = json.loads(params["file_ids"])
            payload = {"metadata": [self.metas[i] for i in ids if i in self.metas]}
        else:
            raise AssertionError(url)
        return SimpleNamespace(status_code=status, text=json.dumps(payload), json=lambda: payload)

    def search(self, query):
        return sorted(row["file_id"] for row in self.store.search(query, limit=50))


def _file(fid, *tags):
    return {
        "file_id": fid,
        "hash": f"{fid:064x}",
        "size": 100,
        "ext": ".pdf",
        "mime": "application/pdf",
        "tags": {"svc": {"display_tags": {"0": list(tags)}}},
    }


@pytest.fixture
def library():
    return {
        1: _file(1, "Title:Tarot Card Meanings 2", AUTHOR),
        2: _file(2, "title:a first title", "title:The Complete TAROT Guide", AUTHOR),
        3: _file(3, "title:unrelated", "topic:historical tarot decks"),
        4: _file(4, "title:unrelated too", "vintage tarot"),
        5: _file(5, "title:tarot introduction"),
        6: _file(6, "title:playing cards", "series:tarot history"),
        7: _file(7, "series:secret adepts of antiquity", "title:other"),
        8: _file(8, "title:first", "title:the secret adepts", AUTHOR),
        9: _file(9, "title:alchemy"),
        10: _file(10, "title:binder", "cards", "topic:tarot"),
    }


@pytest.mark.parametrize("query", ["tarot", "TAROT", "TaRoT", "*tarot*"])
def test_plain_search_matches_infix_in_every_title_and_namespace(monkeypatch, library, query):
    h = _Hydrus(monkeypatch, library)
    assert h.search(query) == [1, 2, 3, 4, 5, 6, 10]
    assert ["title:*tarot*"] in h.file_calls
    assert ["*:*tarot*"] in h.file_calls
    assert ["*tarot*"] in h.file_calls
    assert ["system:everything"] not in h.file_calls
    assert h.store._last_search_total == 7


@pytest.mark.parametrize("title", ["tarot card meanings 2", "my tarot card meanings 2", "my pretarot notes"])
def test_plain_search_finds_second_title_alongside_other_results(monkeypatch, title):
    # Another matching result ensures the full-library fallback cannot hide the bug.
    h = _Hydrus(monkeypatch, {
        1: _file(1, "title:tarot first"),
        2: _file(2, "title:aaaa", f"title:{title}"),
        3: _file(3, "title:unrelated"),
    })
    assert h.search("tarot") == [1, 2]
    assert ["system:everything"] not in h.file_calls


def test_plain_search_does_not_match_namespace_names(monkeypatch, library):
    h = _Hydrus(monkeypatch, library)
    assert h.search("topic") == []


@pytest.mark.parametrize("mode", ["native", "no_or"])
def test_plain_multiword_search_matches_terms_across_tags(monkeypatch, library, mode):
    h = _Hydrus(monkeypatch, library, mode=mode)
    assert h.search("TAROT meanings") == [1]
    assert h.search("card tarot") == [1, 6, 10]


@pytest.mark.parametrize("mode", ["native", "direct_empty", "direct_400", "broad", "autocomplete"])
@pytest.mark.parametrize("query", ["title:*tarot*", "Title:*TAROT*", "title:TAROT"])
def test_title_wildcard_does_not_depend_on_autocomplete(monkeypatch, library, query, mode):
    h = _Hydrus(monkeypatch, library, mode=mode)
    assert h.search(query) == [1, 2, 5]
    assert h.file_calls[0] == ["title:*tarot*"]
    if mode != "autocomplete":
        assert h.tag_calls == []
    else:
        assert h.tag_calls


@pytest.mark.parametrize("mode", ["native", "broad", "autocomplete"])
def test_partial_autocomplete_does_not_hide_matches(monkeypatch, library, mode):
    h = _Hydrus(monkeypatch, library, mode=mode, autocomplete=["title:tarot introduction"])
    assert h.search("title:*tarot*") == [1, 2, 5]


@pytest.mark.parametrize("mode", ["native", "direct_empty", "broad", "autocomplete"])
@pytest.mark.parametrize("query", [
    "Person:Example Author, Title:*TAROT*",
    "person:example author title:*tarot*",
])
def test_and_queries_keep_all_predicates(monkeypatch, library, query, mode):
    h = _Hydrus(monkeypatch, library, mode=mode)
    assert h.search(query) == [1, 2]
    assert h.file_calls[0] == [AUTHOR, "title:*tarot*"]
    assert all(AUTHOR in call for call in h.file_calls)


@pytest.mark.parametrize("mode", ["native", "direct_empty", "broad"])
def test_multiple_wildcards_and_adepts_remain_intersections(monkeypatch, library, mode):
    h = _Hydrus(monkeypatch, library, mode=mode)
    assert h.search("title:*adepts*") == [8]
    assert h.search("title:*adepts*,title:*secret*") == [8]
    assert h.search("title:*adepts*,title:*tarot*") == []
