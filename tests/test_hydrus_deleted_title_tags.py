from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

from hydrusnetwork import HydrusNetwork as HydrusNetworkPlugin
from hydrusnetwork.store_backend import HydrusStoreOperations

MY_TAGS = "6c6f63616c2074616773"
DOWNLOADER = "646f776e6c6f616465722074616773"
ALL_KNOWN = "616c6c206b6e6f776e2074616773"
HASH_A = "844e2dec843427f72b520ca2697f15208297335e3e2b5ff4cbce3767529aa8ca"
HASH_B = "b" * 64


def _clean(tag: str) -> str:
    return " ".join(str(tag).split()).lower()


class FakeHydrus:
    """Minimal Hydrus tag model.

    - Tags are lowercased like HydrusTags.CleanTag.
    - Inside one service_keys_to_actions_to_tags request, deletes are applied
      after adds (worst-case ordering, which the API does not guarantee).
    - Adding a previously deleted tag makes it current again (API default
      override_previously_deleted_mappings=true).
    """

    def __init__(self):
        self.files: dict[str, dict[str, dict[str, set]]] = {}
        self.requests: list[dict] = []

    def add_local_file(self, h, tags_by_service):
        self.files[h] = {
            svc: {"0": {_clean(t) for t in cur}, "2": {_clean(t) for t in dele}}
            for svc, (cur, dele) in tags_by_service.items()
        }

    def get_services(self):
        return {
            "local_tags": [
                {"name": "my tags", "service_key": MY_TAGS},
                {"name": "downloader tags", "service_key": DOWNLOADER},
            ],
            "services_v2": [
                {"name": "my tags", "service_key": MY_TAGS, "type": 5},
                {"name": "downloader tags", "service_key": DOWNLOADER, "type": 5},
            ],
        }

    def _svc(self, h, key):
        return self.files[h].setdefault(key, {"0": set(), "2": set()})

    def _apply_add(self, h, key, tags):
        svc = self._svc(h, key)
        for t in tags:
            t = _clean(t)
            svc["2"].discard(t)
            svc["0"].add(t)

    def _apply_delete(self, h, key, tags):
        svc = self._svc(h, key)
        for t in tags:
            t = _clean(t)
            if t in svc["0"]:
                svc["0"].discard(t)
                svc["2"].add(t)

    def mutate_tags_by_key(self, h, service_key, *, add_tags=None, remove_tags=None):
        hashes = [h] if isinstance(h, str) else list(h)
        self.requests.append({"hashes": hashes, "service": service_key, "add": list(add_tags or []), "remove": list(remove_tags or [])})
        for one in hashes:
            self._apply_add(one, service_key, add_tags or [])
            self._apply_delete(one, service_key, remove_tags or [])
        return {}

    def add_tag(self, h, tags, service_name):
        key = {"my tags": MY_TAGS, "downloader tags": DOWNLOADER}[service_name]
        hashes = [h] if isinstance(h, str) else list(h)
        self.requests.append({"hashes": hashes, "service": key, "add": list(tags), "remove": []})
        for one in hashes:
            self._apply_add(one, key, tags)
        return {}

    def delete_tag(self, h, tags, service_name, **_kw):
        key = {"my tags": MY_TAGS, "downloader tags": DOWNLOADER}[service_name]
        hashes = [h] if isinstance(h, str) else list(h)
        for one in hashes:
            self._apply_delete(one, key, tags)
        return {}

    def _meta(self, h):
        services = self.files[h]
        tags = {}
        all_cur, all_del = set(), set()
        for key, name in ((MY_TAGS, "my tags"), (DOWNLOADER, "downloader tags")):
            svc = services.get(key, {"0": set(), "2": set()})
            entry = {}
            if svc["0"]:
                entry["0"] = sorted(svc["0"])
            if svc["2"]:
                entry["2"] = sorted(svc["2"])
            tags[key] = {"name": name, "type": 5, "storage_tags": dict(entry), "display_tags": dict(entry)}
            all_cur |= svc["0"]
            all_del |= svc["2"] - svc["0"]
        combined = {}
        if all_cur:
            combined["0"] = sorted(all_cur)
        if all_del:
            combined["2"] = sorted(all_del)
        tags[ALL_KNOWN] = {"name": "all known tags", "type": 10, "storage_tags": dict(combined), "display_tags": dict(combined)}
        return {
            "file_id": 1,
            "hash": h,
            "size": 100,
            "mime": "application/pdf",
            "ext": ".pdf",
            "tags": tags,
            "file_services": {"current": {"6c6f63616c2066696c6573": {"name": "my files", "type": 2}}},
        }

    def fetch_file_metadata(self, hashes=None, **_kw):
        return {"metadata": [self._meta(h) if h in self.files else {"hash": h} for h in hashes or []]}

    def undelete_files(self, hashes):
        return {}

    def add_file(self, path, **_kw):
        raise AssertionError("existing file must not be re-uploaded")

    def associate_url(self, h, url):
        return {}

    def current(self, h, key=MY_TAGS):
        return set(self.files[h].get(key, {"0": set()})["0"])


def _store(client):
    store = HydrusStoreOperations.__new__(HydrusStoreOperations)
    store.NAME = "hydrus_main"
    store._client = client
    store._service_key_cache = {}
    return store


def _libgen_state(fake, h, title="title:tarot card meanings 2"):
    # Title already present (e.g. written at import), other tags current.
    fake.add_local_file(h, {
        MY_TAGS: (["author:paul foster case", "year:2009", title], []),
        DOWNLOADER: ([title], []),
    })


def test_version_bumped():
    assert HydrusNetworkPlugin.PLUGIN_VERSION == "1.0.10"


def test_replacing_title_with_itself_keeps_it_current():
    fake = FakeHydrus()
    _libgen_state(fake, HASH_A)
    store = _store(fake)
    assert store.add_tag(HASH_A, ["title:tarot card meanings 2"])
    assert "title:tarot card meanings 2" in fake.current(HASH_A)
    for req in fake.requests:
        assert not (set(map(_clean, req["add"])) & set(map(_clean, req["remove"])))


def test_replacing_title_with_same_title_different_case_keeps_it_current():
    fake = FakeHydrus()
    _libgen_state(fake, HASH_A)
    store = _store(fake)
    store.add_tag(HASH_A, ["title:Tarot Card Meanings 2"])
    assert "title:tarot card meanings 2" in fake.current(HASH_A)
    assert "title:tarot card meanings 2" not in fake.files[HASH_A][MY_TAGS]["2"]


def test_previously_deleted_identical_title_becomes_current_again():
    fake = FakeHydrus()
    # Exact state from Audrion's debug JSON: title only in status 2.
    fake.add_local_file(HASH_A, {
        MY_TAGS: (["author:paul foster case", "test:paul foster case", "year:2009"], ["title:tarot card meanings 2"]),
        DOWNLOADER: ([], ["title:tarot card meanings 2"]),
    })
    store = _store(fake)
    store.add_tag(HASH_A, ["title:tarot card meanings 2"])
    assert "title:tarot card meanings 2" in fake.current(HASH_A)


def test_different_new_title_replaces_old_everywhere():
    fake = FakeHydrus()
    _libgen_state(fake, HASH_A, "title:tarot card meanings")
    store = _store(fake)
    store.add_tag(HASH_A, ["title:tarot card meanings tarot"])
    assert "title:tarot card meanings tarot" in fake.current(HASH_A)
    assert "title:tarot card meanings" not in fake.current(HASH_A)
    assert "title:tarot card meanings" not in fake.current(HASH_A, DOWNLOADER)


def test_bulk_batch_with_titles_keeps_titles_current():
    fake = FakeHydrus()
    _libgen_state(fake, HASH_A)
    fake.add_local_file(HASH_B, {MY_TAGS: (["title:Other Book"], []), DOWNLOADER: ([], [])})
    store = _store(fake)
    ok = store.add_tags_bulk([
        (HASH_A, ["author:paul foster case", "title:Tarot Card Meanings 2"]),
        (HASH_B, ["year:1999", "title:Other Book"]),
    ])
    assert ok
    assert "title:tarot card meanings 2" in fake.current(HASH_A)
    assert "title:other book" in fake.current(HASH_B)
    assert "year:1999" in fake.current(HASH_B)


def test_add_file_existing_file_still_applies_tags(tmp_path: Path):
    fake = FakeHydrus()
    fake.add_local_file(HASH_A, {MY_TAGS: (["year:2009"], ["title:tarot card meanings 2"]), DOWNLOADER: ([], [])})
    store = _store(fake)
    src = tmp_path / "book.pdf"
    src.write_bytes(b"%PDF-1.4 test")
    result = store.add_file(src, file_hash=HASH_A, tag=["author:paul foster case"], title="tarot card meanings 2")
    assert result == HASH_A
    assert "title:tarot card meanings 2" in fake.current(HASH_A)
    assert "author:paul foster case" in fake.current(HASH_A)


def _audrion_meta():
    deleted_title = {"2": ["title:tarot card meanings 2"]}
    return {
        "file_id": 2303,
        "hash": HASH_A,
        "tags": {
            ALL_KNOWN: {
                "name": "all known tags",
                "storage_tags": {"0": ["author:paul foster case", "test:paul foster case", "year:2009"], **deleted_title},
                "display_tags": {"0": ["author:paul foster case", "test:paul foster case", "year:2009"], **deleted_title},
            },
            DOWNLOADER: {"name": "downloader tags", "storage_tags": dict(deleted_title), "display_tags": dict(deleted_title)},
            MY_TAGS: {
                "name": "my tags",
                "storage_tags": {"0": ["author:paul foster case", "test:paul foster case", "year:2009"], **deleted_title},
                "display_tags": {"0": ["author:paul foster case", "test:paul foster case", "year:2009"], **deleted_title},
            },
        },
    }


def test_extraction_ignores_deleted_and_petitioned_titles():
    meta = _audrion_meta()
    tags = HydrusStoreOperations._extract_tags_from_hydrus_meta(meta, None, None)
    assert "title:tarot card meanings 2" not in tags
    assert "author:paul foster case" in tags
    title, all_tags = HydrusStoreOperations._extract_title_and_tags(meta, 2303)
    assert title == "Hydrus File 2303"
    assert "title:tarot card meanings 2" not in all_tags
    my_tags = HydrusStoreOperations._extract_tags_from_hydrus_meta(meta, MY_TAGS, "my tags")
    assert "title:tarot card meanings 2" not in my_tags

    meta["tags"][MY_TAGS]["storage_tags"]["3"] = ["title:petitioned one"]
    meta["tags"][MY_TAGS]["storage_tags"]["1"] = ["pending:tag"]
    my_tags = HydrusStoreOperations._extract_tags_from_hydrus_meta(meta, MY_TAGS, "my tags")
    assert "title:petitioned one" not in my_tags
    assert "pending:tag" in my_tags


def test_extraction_keeps_current_title():
    meta = _audrion_meta()
    meta["tags"][MY_TAGS]["storage_tags"] = {"0": ["title:tarot card meanings 2", "year:2009"]}
    meta["tags"][MY_TAGS]["display_tags"] = {"0": ["title:tarot card meanings 2", "year:2009"]}
    title, _ = HydrusStoreOperations._extract_title_and_tags(meta, 2303)
    assert title == "tarot card meanings 2"


def test_debug_metadata_stays_raw():
    raw = {"metadata": [_audrion_meta()]}
    store = _store(SimpleNamespace(_get=lambda endpoint, query=None: raw))
    assert store.debug_metadata(HASH_A)["metadata"] is raw
