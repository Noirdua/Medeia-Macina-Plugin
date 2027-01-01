from __future__ import annotations

import base64
import http.client
import importlib
import json
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

clips = importlib.import_module("foliate.clips")
bookmarks = importlib.import_module("foliate.bookmarks")
HydrusNetwork = importlib.import_module("hydrusnetwork.api").HydrusNetwork

CLIP = "d" * 64
PNG = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNkYPhfDwAChwGA60e6kgAAAABJRU5ErkJggg==")
JPEG = bytes([0xFF, 0xD8, 0xFF, 0xE0]) + b"thumbnail" + bytes([0xFF, 0xD9])


@pytest.fixture()
def hydrus(monkeypatch):
    state = {"mode": "ok", "requests": [], "instances": []}

    class HydrusHandler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            u = urlparse(self.path)
            q = parse_qs(u.query)
            state["requests"].append({
                "path": u.path,
                "query": q,
                "key": self.headers.get("Hydrus-Client-API-Access-Key"),
                "session": self.headers.get("Hydrus-Client-API-Session-Key"),
            })
            status, body, ctype = 200, b"", "application/octet-stream"
            mode = state["mode"]
            session = self.headers.get("Hydrus-Client-API-Session-Key")
            if session == "expired":
                status, body, ctype = 419, b"Session expired", "text/plain"
            elif self.headers.get("Hydrus-Client-API-Access-Key") != "hydrus-test-key" and session != "session-ok":
                status, body, ctype = 403, b"Forbidden", "text/plain"
            elif mode == "error":
                status, body, ctype = 500, b"Hydrus error", "text/plain"
            elif mode == "invalid":
                status, body, ctype = 200, b'{"error": "unexpected"}', "application/json"
            elif q.get("hash") != [CLIP] or mode == "missing":
                status, body, ctype = 404, b"Not found", "text/plain"
            elif u.path == "/get_files/file":
                body, ctype = PNG, "image/png"
            elif u.path == "/get_files/thumbnail":
                if mode == "no-thumbnail":
                    status, body, ctype = 404, b"No thumbnail", "text/plain"
                else:
                    body, ctype = JPEG, "image/jpeg"
            else:
                status = 404
            self.send_response(status)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    server = ThreadingHTTPServer(("127.0.0.1", 0), HydrusHandler)
    threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True).start()
    url = "http://127.0.0.1:" + str(server.server_address[1])
    client = HydrusNetwork(url=url, access_key="hydrus-test-key")

    class RemoteBackend:
        _client = client

        def get_file(self, file_hash, **kwargs):
            # A remote Hydrus returns a browser URL instead of a local path.
            return url + "/get_files/file?hash=" + file_hash + "&Hydrus-Client-API-Access-Key=hydrus-test-key"

    backend = RemoteBackend()

    def resolve(instance=""):
        state["instances"].append(instance)
        return backend if instance in ("", "rpi") else None

    monkeypatch.setattr(bookmarks, "_hydrus_backend", resolve)

    state["client"] = client
    state["backend"] = backend
    
    try:
        yield state
    finally:
        
        server.shutdown()
        server.server_close()

def test_remote_hydrus_returns_original_png(hydrus):
    image = clips.clip_image(clip_hash=CLIP, instance="rpi")
    assert image == {"data": PNG, "mime": "image/png"}
    req = hydrus["requests"][-1]
    assert req["path"] == "/get_files/file"
    assert req["query"] == {"hash": [CLIP]}
    assert req["key"] == "hydrus-test-key"
    assert hydrus["instances"] == ["rpi"]


def test_thumbnail_endpoint_and_fallback_to_original(hydrus):
    assert clips.clip_image(clip_hash=CLIP, thumbnail=True) == {"data": JPEG, "mime": "image/jpeg"}
    assert hydrus["requests"][-1]["path"] == "/get_files/thumbnail"
    hydrus["mode"] = "no-thumbnail"
    assert clips.clip_image(clip_hash=CLIP, thumbnail=True) == {"data": PNG, "mime": "image/png"}


def test_session_keys_and_expired_session(hydrus):
    hydrus["client"]._session_key = "session-ok"
    assert clips.clip_image(clip_hash=CLIP)["data"] == PNG
    assert hydrus["requests"][-1]["session"] == "session-ok"
    hydrus["client"]._session_key = "expired"
    assert clips.clip_image(clip_hash=CLIP)["data"] == PNG
    assert hydrus["requests"][-1]["key"] == "hydrus-test-key"


@pytest.mark.parametrize("mode,status", [("missing", 404), ("error", 502), ("invalid", 502)])
def test_hydrus_failures_are_clear_errors(hydrus, mode, status, caplog):
    hydrus["mode"] = mode
    with pytest.raises(clips.ClipsError) as err:
        clips.clip_image(clip_hash=CLIP, instance="rpi")
    assert err.value.status == status
    assert "hydrus-test-key" not in str(err.value)
    assert caplog.records


def test_bad_hash_and_unknown_instance(hydrus):
    with pytest.raises(clips.ClipsError) as err:
        clips.clip_image(clip_hash="bad")
    assert err.value.status == 400
    with pytest.raises(clips.ClipsError) as err:
        clips.clip_image(clip_hash=CLIP, instance="other")
    assert err.value.status == 404
    assert hydrus["requests"] == []


def test_connection_failure_is_502(hydrus, monkeypatch):
    import httpx

    def down(*args, **kwargs):
        raise httpx.ConnectError("connection refused")

    monkeypatch.setattr(httpx, "get", down)
    with pytest.raises(clips.ClipsError) as err:
        clips.clip_image(clip_hash=CLIP)
    assert err.value.status == 502


def test_reader_builds_clip_urls_with_token_and_instance():
    web = ROOT / "foliate" / "web"
    js = (web / "foliate" / "reader-clips.js").read_text(encoding="utf-8")
    body = js[js.rindex("imageUrl(hash)"):][:900]
    assert "query.set('instance', this.identity.instance)" in body
    assert "query.set('token', this.identity.token)" in body
    assert "'/reader/clip?'" in body
