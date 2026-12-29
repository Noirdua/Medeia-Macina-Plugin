from __future__ import annotations

import pytest

from hydrusnetwork.store_backend import HydrusStoreOperations

MY_TAGS = "6c6f63616c2074616773"
DOWNLOADER = "646f776e6c6f616465722074616773"
ALL_KNOWN = "616c6c206b6e6f776e2074616773"


def _clean(tag):
    return " ".join(str(tag).split()).lower()


class FakeHydrus:
    def __init__(self):
        self.files = {}
        self.searches = []
        self.writes = []  # (kind, hashes, service, tags)

    def add(self, fid, h, services):
        self.files[fid] = (h, {k: {s: {_clean(t) for t in v} for s, v in st.items()} for k, st in services.items()})

    def get_services(self):
        return {"local_tags": [
            {"name": "my tags", "service_key": MY_TAGS},
            {"name": "downloader tags", "service_key": DOWNLOADER},
        ]}

    def search_files(self, tags, **kw):
        self.searches.append(tags)
        return {"file_ids": sorted(self.files)}

    def _meta(self, fid):
        h, services = self.files[fid]
        tags = {}
        names = {MY_TAGS: "my tags", DOWNLOADER: "downloader tags"}
        combined = {}
        for key, st in services.items():
            entry = {s: sorted(v) for s, v in st.items() if v}
            tags[key] = {"name": names.get(key, key), "type": 5, "storage_tags": entry, "display_tags": dict(entry)}
            for s, v in st.items():
                combined.setdefault(s, set()).update(v)
        cur = combined.get("0", set())
        tags[ALL_KNOWN] = {"name": "all known tags", "type": 10, "storage_tags": {s: sorted(v - cur if s == "2" else v) for s, v in combined.items()}}
        return {"file_id": fid, "hash": h, "tags": tags}

    def fetch_file_metadata(self, file_ids=None, hashes=None, **kw):
        if file_ids is not None:
            return {"metadata": [self._meta(f) for f in file_ids]}
        by_hash = {h: fid for fid, (h, _s) in self.files.items()}
        return {"metadata": [self._meta(by_hash[h]) for h in hashes or [] if h in by_hash]}

    def _svc(self, h, key):
        by_hash = {hh: fid for fid, (hh, _s) in self.files.items()}
        return self.files[by_hash[h]][1].setdefault(key, {})

    def mutate_tags_by_key(self, hashes, service_key, *, add_tags=None, remove_tags=None):
        hashes = [hashes] if isinstance(hashes, str) else list(hashes)
        assert len(hashes) <= 100
        assert not (add_tags and remove_tags), "adds and deletes must be separate requests"
        self.writes.append(("add" if add_tags else "remove", tuple(hashes), service_key, tuple(add_tags or remove_tags or [])))
        for h in hashes:
            st = self._svc(h, service_key)
            for t in add_tags or []:
                t = _clean(t)
                st.setdefault("2", set()).discard(t)
                st.setdefault("0", set()).add(t)
            for t in remove_tags or []:
                t = _clean(t)
                if t in st.get("0", set()):
                    st["0"].discard(t)
                    st.setdefault("2", set()).add(t)
        return {}

    def delete_tags_by_key(self, hashes, tags, service_key):
        return self.mutate_tags_by_key(hashes, service_key, remove_tags=tags)

    def current(self, fid, key=MY_TAGS):
        return set(self.files[fid][1].get(key, {}).get("0", set()))


def _store(client):
    store = HydrusStoreOperations.__new__(HydrusStoreOperations)
    store.NAME = "rpi"
    store._client = client
    store._service_key_cache = {}
    return store


def _h(n):
    return f"{n:064x}"


def _fixture():
    fake = FakeHydrus()
    fake.add(1, _h(1), {MY_TAGS: {"0": ["creator:jane", "year:2009"], "2": ["title:deleted title"]}})
    fake.add(2, _h(2), {MY_TAGS: {"0": ["title:tarot card meanings 2"]}, DOWNLOADER: {"0": ["creator:bob", "series:x"]}})
    fake.add(3, _h(3), {MY_TAGS: {"0": ["author:done"]}})
    return fake


def test_query_translation():
    store = _store(FakeHydrus())
    assert store._bulk_query_tags("*") == ["system:everything"]
    assert store._bulk_query_tags("title:*tarot*") == ["title:*tarot*"]
    assert store._bulk_query_tags("author:paul foster case") == ["author:paul foster case"]
    assert store._bulk_query_tags("tarot") == [["title:*tarot*", "*tarot*", "*:*tarot*"]]
    with pytest.raises(ValueError):
        store._bulk_query_tags("")


def test_dry_run_add_previews_without_writing():
    fake = _fixture()
    result = _store(fake).bulk_edit_tags("title:*tarot*", "add", ["Reviewed", "year:2009"], dry_run=True)
    assert fake.searches == [["title:*tarot*"]]
    assert result["matched"] == 3
    assert result["count"] == 3
    assert result["tag_services"] == ["my tags", "downloader tags"]
    s1 = next(s for s in result["samples"] if s["hash"] == _h(1))
    assert s1["add"] == ["reviewed"]
    assert "title:deleted title" not in s1["before"]  # deleted tags are ignored
    assert "reviewed" in s1["after"]
    assert fake.writes == []


def test_remove_deletes_from_local_services_where_current():
    fake = _fixture()
    result = _store(fake).bulk_edit_tags("*", "remove", "creator:bob", dry_run=False)
    assert result["changed"] == 1 and result["failed"] == 0 and result["verified"] == 1
    assert fake.writes == [("remove", (_h(2),), DOWNLOADER, ("creator:bob",))]
    assert "creator:bob" not in fake.current(2, DOWNLOADER)


def test_rename_adds_after_delete_and_namespace_rename():
    fake = _fixture()
    result = _store(fake).bulk_edit_tags("*", "rename", ["creator:*"], new_tag="author:", dry_run=False)
    assert result["count"] == 2 and result["changed"] == 2 and result["failed"] == 0
    kinds = [w[0] for w in fake.writes]
    assert kinds == sorted(kinds, key=lambda k: 0 if k == "remove" else 1)
    assert "author:jane" in fake.current(1) and "creator:jane" not in fake.current(1)
    assert "author:bob" in fake.current(2) and "creator:bob" not in fake.current(2, DOWNLOADER)


def test_rename_case_only_change_never_deletes_added_tag():
    fake = _fixture()
    fake.add(4, _h(4), {MY_TAGS: {"0": ["Studio:Foo"]}})
    # Same tag after Hydrus lowercasing: rejected, so it can never be added and deleted at once.
    with pytest.raises(ValueError):
        _store(fake).bulk_edit_tags("*", "rename", ["studio:foo"], new_tag="STUDIO:FOO", dry_run=False)
    assert fake.writes == []
    fake2 = _fixture()
    fake2.add(4, _h(4), {MY_TAGS: {"0": ["a:x"]}})
    with pytest.raises(ValueError):
        _store(fake2).bulk_edit_tags("*", "rename", ["a:*"], new_tag="A:", dry_run=False)
    assert fake2.writes == []


def test_invalid_requests():
    store = _store(_fixture())
    with pytest.raises(ValueError):
        store.bulk_edit_tags("*", "merge", ["a"])
    with pytest.raises(ValueError):
        store.bulk_edit_tags("*", "add", [])
    with pytest.raises(ValueError):
        store.bulk_edit_tags("*", "rename", ["a"])
