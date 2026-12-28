"""Hydrus search must explain missing API keys / unknown instances instead of returning []."""

from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

PLUGIN_REPO = Path(__file__).resolve().parents[1]


def _api_root() -> Path:
    env_api = os.environ.get("MEDEIA_API_ROOT", "").strip()
    if env_api:
        return Path(env_api)
    return PLUGIN_REPO.parent / "medeia-macina-api"


API_ROOT = _api_root()
for path in (str(API_ROOT), str(PLUGIN_REPO)):
    if path not in sys.path:
        sys.path.insert(0, path)

pytestmark = pytest.mark.skipif(not (API_ROOT / "SYS").is_dir(), reason="API checkout not available")

from hydrusnetwork import HydrusNetwork  # noqa: E402

KEYLESS = {"plugin": {"hydrusnetwork": {"rpi": {"URL": "http://127.0.0.1:9", "NAME": "rpi"}}}}
TWO_KEYLESS = {"plugin": {"hydrusnetwork": {"rpi": {"URL": "http://a"}, "other": {"URL": "http://b"}}}}
VALID_PLUS_KEYLESS = {
    "plugin": {"hydrusnetwork": {"rpi": {"URL": "http://127.0.0.1:9", "API": "key"}, "other": {"URL": "http://b"}}}
}


class FakeBackend:
    def __init__(self, rows):
        self.rows = rows
        self._last_search_total = len(rows)

    def search(self, query, limit=50):
        return list(self.rows)[:limit]


def _stub_valid_backends(provider, valid):
    real_get = provider._get_backend_instance

    def fake_get(name):
        if str(name).lower() in valid:
            return str(name).lower(), FakeBackend([{"hash": "a" * 64, "mime": "image/png"}])
        return real_get(name)

    provider._get_backend_instance = fake_get
    provider._search_result_from_backend_row = lambda store, row: {"store": store, **row}


@pytest.mark.parametrize("filters", [None, {"instance": "rpi"}, {"instance": "*"}, {"all_instances": True}])
def test_missing_api_key_raises_clear_error(filters):
    provider = HydrusNetwork(config=KEYLESS)
    with pytest.raises(RuntimeError) as exc:
        provider.search("cat", limit=10, filters=filters)
    assert str(exc.value) == "Hydrus instance 'rpi' is missing an API key. Add it in Plugin Settings."


def test_multiple_instances_missing_keys():
    provider = HydrusNetwork(config=TWO_KEYLESS)
    with pytest.raises(RuntimeError) as exc:
        provider.search("cat", limit=10)
    assert str(exc.value) == "Hydrus instances (rpi, other) are missing API keys. Add them in Plugin Settings."


def test_unknown_instance_raises_clear_error():
    provider = HydrusNetwork(config={"plugin": {"hydrusnetwork": {"rpi": {"URL": "http://a", "API": "k"}}}})
    with pytest.raises(RuntimeError) as exc:
        provider.search("cat", limit=10, filters={"instance": "nope"})
    assert str(exc.value) == "Unknown Hydrus instance 'nope'. Check your configured instances in Plugin Settings."


def test_no_configured_instances_raises_clear_error():
    provider = HydrusNetwork(config={"plugin": {}})
    with pytest.raises(RuntimeError) as exc:
        provider.search("cat", limit=10)
    assert str(exc.value) == "No Hydrus Network instances are configured. Add one in Plugin Settings."


def test_valid_instance_search_still_works():
    provider = HydrusNetwork(config={"plugin": {"hydrusnetwork": {"rpi": {"URL": "http://a", "API": "k"}}}})
    _stub_valid_backends(provider, {"rpi"})
    results = provider.search("cat", limit=10, filters={"instance": "rpi"})
    assert len(results) == 1
    results = provider.search("cat", limit=10)
    assert len(results) == 1


def test_star_search_with_one_valid_and_one_keyless_instance_returns_results():
    provider = HydrusNetwork(config=VALID_PLUS_KEYLESS)
    _stub_valid_backends(provider, {"rpi"})
    results = provider.search("cat", limit=10, filters={"instance": "*"})
    assert len(results) == 1
    results = provider.search("cat", limit=10)
    assert len(results) == 1


def test_explicit_keyless_instance_raises_even_if_another_is_valid():
    provider = HydrusNetwork(config=VALID_PLUS_KEYLESS)
    _stub_valid_backends(provider, {"rpi"})
    with pytest.raises(RuntimeError) as exc:
        provider.search("cat", limit=10, filters={"instance": "other"})
    assert str(exc.value) == "Hydrus instance 'other' is missing an API key. Add it in Plugin Settings."


def test_valid_instance_with_no_matches_returns_empty_without_error():
    provider = HydrusNetwork(config={"plugin": {"hydrusnetwork": {"rpi": {"URL": "http://a", "API": "k"}}}})
    _stub_valid_backends(provider, {"rpi"})
    provider._get_backend_instance = lambda name: ("rpi", FakeBackend([]))
    assert provider.search("nothing", limit=10) == []


def test_version_bumped():
    assert tuple(int(p) for p in HydrusNetwork.PLUGIN_VERSION.split(".")) >= (1, 0, 2)
