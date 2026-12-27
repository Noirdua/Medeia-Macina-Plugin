"""Archive.org probes must list every downloadable file, not stop at 200 rows."""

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
    status_code = 200

    def __init__(self, payload):
        self._payload = payload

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


def _large_audio_item(recordings: int):
    files = []
    for i in range(recordings):
        stem = f"Lecture {i:04d}"
        files.append({"name": f"{stem}.mp3", "format": "VBR MP3", "source": "derivative", "size": "1000"})
        files.append({"name": f"{stem}.png", "format": "PNG", "source": "derivative", "size": "100"})
        files.append({"name": f"{stem}_spectrogram.png", "format": "Spectrogram", "source": "derivative", "size": "100"})
    files.extend([
        {"name": "lectures_meta.xml", "format": "Metadata", "source": "metadata"},
        {"name": "lectures_files.xml", "format": "Metadata", "source": "metadata"},
        {"name": "lectures_archive.torrent", "format": "Archive BitTorrent", "source": "metadata"},
    ])
    return {"metadata": {"title": "Big lecture collection", "mediatype": "audio"}, "files": files}


@pytest.mark.parametrize("recordings", [120, 350])
def test_archive_probe_returns_every_file_beyond_200(monkeypatch, recordings):
    payload = _large_audio_item(recordings)
    _install_metadata(monkeypatch, payload)
    result = ArchiveOrg({}).probe_url("https://archive.org/details/big-lectures")
    assert result is not None
    expected = {f["name"] for f in payload["files"] if f.get("source") != "metadata"}
    assert len(expected) == recordings * 3 > 200
    labels = [row["label"] for row in result["formats"]]
    assert len(labels) == len(expected)
    assert set(labels) == expected
    assert len({row["url"] for row in result["formats"]}) == len(expected)
    fields = {field["label"]: field["value"] for field in result["fields"]}
    assert fields["Files"] == str(len(expected))
    assert result["selection_mode"] == "multiple"


def test_archive_probe_keeps_files_listed_after_the_200th_metadata_entry(monkeypatch):
    # The old cap stopped while iterating the metadata file list, before sorting,
    # so files that appear late in the item were dropped entirely.
    payload = _large_audio_item(300)
    _install_metadata(monkeypatch, payload)
    result = ArchiveOrg({}).probe_url("https://archive.org/details/big-lectures")
    labels = {row["label"] for row in result["formats"]}
    assert "Lecture 0299.mp3" in labels
    assert "Lecture 0299_spectrogram.png" in labels
