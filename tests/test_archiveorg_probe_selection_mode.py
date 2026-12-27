"""Archive.org probe rows are distinct files, so multi-file items advertise multi-select."""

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

import archiveorg.ia as ia_mod  # noqa: E402
from archiveorg import ArchiveOrg  # noqa: E402


class _FakeResponse:
    def __init__(self, payload, status_code=200):
        self._payload = payload
        # The Open Library edition probe checks status_code before reading JSON.
        self.status_code = status_code

    def raise_for_status(self):
        return None

    def json(self):
        return self._payload


def _install_metadata(monkeypatch, payload):
    class _FakeSession:
        def get(self, url, timeout=15):
            return _FakeResponse(payload)

        def close(self):
            return None

    monkeypatch.setattr(ia_mod, "PageSession", _FakeSession)


MULTI_AUDIO = {
    "metadata": {"title": "Live set", "mediatype": "audio"},
    "files": [
        {"name": "set 1.flac", "format": "Flac", "source": "original", "size": "1000"},
        {"name": "set 2.flac", "format": "Flac", "source": "original", "size": "2000"},
        {"name": "set 1.mp3", "format": "VBR MP3", "source": "derivative", "size": "500"},
        {"name": "set 1.png", "format": "PNG", "source": "derivative", "size": "50"},
        {"name": "live_meta.xml", "format": "Metadata", "source": "metadata"},
        {"name": "live_archive.torrent", "format": "Archive BitTorrent", "source": "metadata"},
    ],
}

SINGLE_AUDIO = {
    "metadata": {"title": "One recording", "mediatype": "audio"},
    "files": [
        {"name": "one.mp3", "format": "VBR MP3", "source": "original", "size": "1000"},
        {"name": "one_meta.xml", "format": "Metadata", "source": "metadata"},
    ],
}


def test_multi_file_archive_probe_advertises_multiple_selection(monkeypatch):
    _install_metadata(monkeypatch, MULTI_AUDIO)
    result = ArchiveOrg({}).probe_url("https://archive.org/details/live-set")
    assert result is not None
    labels = {row["label"] for row in result["formats"]}
    assert {"set 1.flac", "set 2.flac", "set 1.mp3", "set 1.png"} <= labels
    assert "live_meta.xml" not in labels
    assert result["selection_mode"] == "multiple"
    # Every row is its own downloadable file URL, which multi-download relies on.
    for row in result["formats"]:
        assert row["url"].startswith("https://archive.org/download/live-set/")
    urls = [row["url"] for row in result["formats"]]
    assert len(urls) == len(set(urls))
    assert "https://archive.org/download/live-set/set%201.flac" in urls


def test_single_file_archive_probe_stays_single_selection(monkeypatch):
    _install_metadata(monkeypatch, SINGLE_AUDIO)
    result = ArchiveOrg({}).probe_url("https://archive.org/details/one")
    assert result is not None
    assert len(result["formats"]) == 1
    assert result["selection_mode"] == "single"


def test_openlibrary_edition_probe_reports_selection_mode(monkeypatch):
    plugin = ArchiveOrg({})
    base = {
        "formats": [
            {"id": "book:a.pdf", "label": "a.pdf", "url": "https://archive.org/download/book/a.pdf"},
            {"id": "book:a.epub", "label": "a.epub", "url": "https://archive.org/download/book/a.epub"},
        ],
        "fields": [],
    }
    monkeypatch.setattr(ia_mod.InternetArchiveOps, "probe_url", lambda self, url: dict(base))

    class _Session:
        def get(self, url, timeout=15):
            return _FakeResponse({"title": "Book", "ocaid": "book"})

        def close(self):
            return None

    import archiveorg as archive_pkg

    monkeypatch.setattr(archive_pkg, "PageSession", _Session, raising=False)
    result = plugin._probe_openlibrary_edition(_Session(), "OL1M", "https://openlibrary.org/books/OL1M")
    assert isinstance(result, dict)
    assert len(result.get("formats") or []) == 2, result
    assert result.get("selection_mode") == "multiple"

    single = {"formats": [base["formats"][0]], "fields": []}
    monkeypatch.setattr(ia_mod.InternetArchiveOps, "probe_url", lambda self, url: dict(single))
    result = plugin._probe_openlibrary_edition(_Session(), "OL1M", "https://openlibrary.org/books/OL1M")
    assert len(result.get("formats") or []) == 1
    assert result.get("selection_mode") == "single"
