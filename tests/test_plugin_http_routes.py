from __future__ import annotations

import importlib
import sys
from pathlib import Path

PLUGIN_REPO_ROOT = Path(__file__).resolve().parents[1]
if str(PLUGIN_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(PLUGIN_REPO_ROOT))


def test_ocr_plugin_http_route_post_note(monkeypatch):
    ocr_mod = importlib.import_module("ocr")
    called = {}

    def fake_apply(file_hash="", instance="", path="", note_name="OCR"):
        called.update({
            "hash": file_hash,
            "instance": instance,
            "path": path,
            "note": note_name,
        })
        return {"ok": True, "text": "hello", "saved": bool(file_hash)}

    monkeypatch.setattr(ocr_mod, "apply_library_ocr", fake_apply)
    plugin = ocr_mod.Ocr({})
    assert "POST /note" in plugin.HTTP_ROUTES

    res = plugin.handle_http_route(
        "POST",
        "/note",
        body={"hash": "abc123", "instance": "main", "path": "/tmp/a.png", "note": "MyOCR"},
    )
    assert res == (200, {"ok": True, "text": "hello", "saved": True})
    assert called == {"hash": "abc123", "instance": "main", "path": "/tmp/a.png", "note": "MyOCR"}

    # Default note name is "OCR"
    plugin.handle_http_route("POST", "/note", body={"path": "/tmp/b.png"})
    assert called["note"] == "OCR"


def test_mpv_plugin_http_route_post_play(monkeypatch, tmp_path):
    mpv_mod = importlib.import_module("mpv")
    import medeia_api.file_access as file_access
    import medeia_api.media_playback as media_playback

    plugin = mpv_mod.Mpv({})
    assert "POST /play" in plugin.HTTP_ROUTES

    # Non-media URL -> 400
    st, payload = plugin.handle_http_route("POST", "/play", body={"path": "https://example.com/page.html"})
    assert st == 400 and payload["ok"] is False

    # Media URL -> 200
    monkeypatch.setattr(
        media_playback,
        "play_mpv_url",
        lambda url, title="", instance="", file_hash="": {
            "ok": True,
            "started": True,
            "path": url,
            "title": title,
            "instance": instance,
            "hash": file_hash,
        },
    )
    st, payload = plugin.handle_http_route(
        "POST",
        "/play",
        body={
            "path": "https://example.com/video.mp4",
            "title": "Demo",
            "instance": "inst1",
            "hash": "deadbeef",
        },
    )
    assert st == 200 and payload["ok"] is True and payload["title"] == "Demo" and payload["instance"] == "inst1"

    # Missing/disallowed local file -> 404
    monkeypatch.setattr(file_access, "resolve_view_file", lambda raw: None)
    st, payload = plugin.handle_http_route("POST", "/play", body={"path": "/not/allowed.mp4"})
    assert st == 404 and payload["ok"] is False

    # Allowed non-media file -> 400
    txt = tmp_path / "notes.txt"
    txt.write_text("hi")
    monkeypatch.setattr(file_access, "resolve_view_file", lambda raw: txt)
    st, payload = plugin.handle_http_route("POST", "/play", body={"path": str(txt)})
    assert st == 400 and payload["ok"] is False

    # Allowed media file -> 200
    vid = tmp_path / "clip.mp4"
    vid.write_bytes(b"00")
    monkeypatch.setattr(file_access, "resolve_view_file", lambda raw: vid)
    monkeypatch.setattr(
        media_playback,
        "play_mpv_file",
        lambda target, title="": {"ok": True, "started": True, "path": str(target), "title": title or target.name},
    )
    st, payload = plugin.handle_http_route("POST", "/play", body={"path": str(vid), "title": "Clip"})
    assert st == 200 and payload == {"ok": True, "started": True, "path": str(vid), "title": "Clip"}


def test_foliate_plugin_http_route_get_config(monkeypatch):
    foliate_mod = importlib.import_module("foliate")
    reader_files = importlib.import_module("foliate.reader_files")

    monkeypatch.setattr(reader_files, "reader_settings", lambda cfg: {"theme": "dark", "font_scale": 110})
    plugin = foliate_mod.FoliatePlugin({})
    assert "GET /config" in plugin.HTTP_ROUTES

    res = plugin.handle_http_route("GET", "/config")
    assert res == (200, {"ok": True, "settings": {"theme": "dark", "font_scale": 110}})
