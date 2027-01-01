from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from hydrusnetwork import HydrusNetwork as HydrusNetworkPlugin
from hydrusnetwork.store_backend import HydrusStoreOperations

FILE_HASH = "a" * 64

RAW = {
    "services": {"svc-a": {"name": "my tags", "type": 5}},
    "metadata": [
        {
            "file_id": 7,
            "hash": FILE_HASH,
            "tags": {
                "svc-a": {
                    "storage_tags": {"0": ["title:tarot card meanings"]},
                    "display_tags": {"0": ["title:tarot card meanings"]},
                }
            },
            "notes": {},
            "known_urls": [],
        }
    ],
}


def _store(client):
    store = HydrusStoreOperations.__new__(HydrusStoreOperations)
    store.NAME = "hydrus_main"
    store._client = client
    return store


def test_debug_metadata_requests_full_raw_hydrus_json():
    calls = []

    def _get(endpoint, *, query=None):
        calls.append((endpoint, dict(query or {})))
        return RAW

    result = _store(SimpleNamespace(_get=_get)).debug_metadata(FILE_HASH.upper())

    assert HydrusNetworkPlugin.PLUGIN_VERSION == "1.0.10"
    assert len(calls) == 1
    endpoint, query = calls[0]
    assert endpoint == "/get_files/file_metadata"
    assert json.loads(query["hashes"]) == [FILE_HASH]
    for flag in ("include_notes", "include_services_object", "detailed_url_information", "include_milliseconds"):
        assert query[flag] == "true"
    assert result["metadata"] is RAW
    assert result["hash"] == FILE_HASH
    assert result["instance"] == "hydrus_main"


def test_debug_metadata_requires_hash_and_client():
    with pytest.raises(ValueError):
        _store(SimpleNamespace()).debug_metadata("  ")
    with pytest.raises(RuntimeError):
        _store(None).debug_metadata(FILE_HASH)
