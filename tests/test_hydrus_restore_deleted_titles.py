from __future__ import annotations

from hydrusnetwork import HydrusNetwork as HydrusNetworkPlugin
from hydrusnetwork.store_backend import HydrusStoreOperations

MY_TAGS = "6c6f63616c2074616773"
DOWNLOADER = "646f776e6c6f616465722074616773"
ALL_KNOWN = "616c6c206b6e6f776e2074616773"


def _clean(tag):
    return " ".join(str(tag).split()).lower()


class FakeHydrus:
    """Files keyed by id; tags per service per status. Adding a deleted tag makes it current."""

    def __init__(self):
        self.files = {}
        self.metadata_calls = []
        self.add_calls = []
        self.fail_hashes = set()

    def add(self, fid, h, services):
        self.files[fid] = (h, {k: {s: {_clean(t) for t in v} for s, v in st.items()} for k, st in services.items()})

    def get_services(self):
        return {"local_tags": [
            {"name": "my tags", "service_key": MY_TAGS},
            {"name": "downloader tags", "service_key": DOWNLOADER},
        ]}

    def search_files(self, tags, **kw):
        assert tags == ["system:everything"] and kw.get("return_file_ids") is True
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
        assert kw.get("include_service_keys_to_tags") is True
        if file_ids is not None:
            self.metadata_calls.append(len(file_ids))
            return {"metadata": [self._meta(f) for f in file_ids]}
        by_hash = {h: fid for fid, (h, _s) in self.files.items()}
        return {"metadata": [self._meta(by_hash[h]) for h in hashes or [] if h in by_hash]}

    def mutate_tags_by_key(self, hashes, service_key, *, add_tags=None, remove_tags=None):
        hashes = [hashes] if isinstance(hashes, str) else list(hashes)
        assert not remove_tags
        self.add_calls.append((tuple(hashes), service_key, tuple(add_tags or [])))
        if any(h in self.fail_hashes for h in hashes):
            raise RuntimeError("boom")
        by_hash = {h: fid for fid, (h, _s) in self.files.items()}
        for h in hashes:
            st = self.files[by_hash[h]][1].setdefault(service_key, {})
            for t in add_tags or []:
                t = _clean(t)
                st.setdefault("2", set()).discard(t)
                st.setdefault("0", set()).add(t)
        return {}

    def current(self, fid, key=MY_TAGS):
        return set(self.files[fid][1].get(key, {}).get("0", set()))


def _store(client):
    store = HydrusStoreOperations.__new__(HydrusStoreOperations)
    store.NAME = "rpi"
    store._client = client
    store._service_key_cache = {"my tags": MY_TAGS}
    return store


def _h(n):
    return f"{n:064x}"


def _fixture():
    fake = FakeHydrus()
    # Audrion's example: title deleted in both local services, nothing current.
    fake.add(1, _h(1), {
        MY_TAGS: {"0": ["author:paul foster case", "year:2009"], "2": ["title:tarot card meanings 2"]},
        DOWNLOADER: {"2": ["title:tarot card meanings 2"]},
    })
    # Has a current title: untouched even though another title is deleted.
    fake.add(2, _h(2), {MY_TAGS: {"0": ["title:current title"], "2": ["title:old title"]}})
    # Pending title counts as a title.
    fake.add(3, _h(3), {MY_TAGS: {"1": ["title:pending title"], "2": ["title:gone"]}})
    # No title at all.
    fake.add(4, _h(4), {MY_TAGS: {"0": ["author:x"]}})
    # Deleted only in downloader tags.
    fake.add(5, _h(5), {DOWNLOADER: {"2": ["title:only downloader"]}})
    # Two different deleted titles: prefer the one deleted in my tags.
    fake.add(6, _h(6), {MY_TAGS: {"2": ["title:mine"]}, DOWNLOADER: {"2": ["title:theirs"]}})
    return fake


def test_version_bumped():
    assert HydrusNetworkPlugin.PLUGIN_VERSION == "1.0.10"


def test_dry_run_finds_deleted_titles_without_writing():
    fake = _fixture()
    result = _store(fake).restore_deleted_titles(dry_run=True)
    assert result["dry_run"] is True
    assert result["files_total"] == 6
    assert result["count"] == 3
    by_hash = {s["hash"]: s for s in result["samples"]}
    assert set(by_hash) == {_h(1), _h(5), _h(6)}
    assert by_hash[_h(1)]["title"] == "tarot card meanings 2"
    assert by_hash[_h(1)]["deleted_in"] == ["downloader tags", "my tags"]
    assert by_hash[_h(6)]["title"] == "mine"
    assert result["multiple_deleted_titles"] == 1
    assert fake.add_calls == []


def test_apply_restores_titles_to_my_tags():
    fake = _fixture()
    result = _store(fake).restore_deleted_titles(dry_run=False)
    assert result["restored"] == 3 and result["failed"] == 0
    assert "title:tarot card meanings 2" in fake.current(1)
    assert "title:only downloader" in fake.current(5)
    assert "title:mine" in fake.current(6)
    assert "title:theirs" not in fake.current(6)
    assert all(call[1] == MY_TAGS for call in fake.add_calls)
    # Untouched files stay as they were.
    assert fake.current(2) == {"title:current title"}
    assert "title:gone" not in fake.current(3)
    # Second run finds nothing left.
    assert _store(fake).restore_deleted_titles(dry_run=True)["count"] == 0


def test_apply_reports_failures():
    fake = _fixture()
    fake.fail_hashes.add(_h(5))
    result = _store(fake).restore_deleted_titles(dry_run=False)
    assert result["restored"] == 2
    assert result["failed"] == 1
    assert result["failures"][0]["hash"] == _h(5)


def test_scan_batches_metadata_requests():
    fake = FakeHydrus()
    for i in range(1, 601):
        fake.add(i, _h(i), {MY_TAGS: {"2": ["title:t"]}})
    store = _store(fake)
    store._RESTORE_METADATA_BATCH = 256
    result = store.restore_deleted_titles(dry_run=True)
    assert result["count"] == 600
    assert len(result["samples"]) == 50
    assert fake.metadata_calls == [256, 256, 88]
