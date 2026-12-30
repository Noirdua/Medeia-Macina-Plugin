import base64
import importlib
import sys
from pathlib import Path

PLUGIN_REPO_ROOT = Path(__file__).resolve().parents[1]
if str(PLUGIN_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(PLUGIN_REPO_ROOT))
from urllib.parse import parse_qs, unquote, urlparse

HYDRUS = "http://127.0.0.1:45869/get_files/file?hash=" + "a" * 64


def _plugin():
    return importlib.import_module("mpv").Mpv({})


def _links():
    return importlib.import_module("mpv.client_links")


def _decode(segment):
    return base64.urlsafe_b64decode(segment + "=" * (-len(segment) % 4)).decode()


def test_plugin_declares_client_link_route_and_version():
    plugin = _plugin()
    assert plugin.HTTP_ROUTES["POST /client-link"] == "http_client_link"
    assert plugin.PLUGIN_VERSION == "2026-12-30.1"


def test_ios_link_uses_vlc_x_callback_with_client_visible_base():
    st, payload = _plugin().handle_http_route(
        "POST",
        "/client-link",
        body={"path": HYDRUS, "title": "Tarot meanings", "instance": "rpi", "platform": "ios",
              "base_url": "http://100.115.180.25:8765/"},
        headers={"Host": "100.115.180.25:8765", "X-Medeia-Token": "s3cret"},
    )
    assert st == 200 and payload["ok"] is True
    assert payload["platform"] == "ios" and payload["app"] == "VLC"
    stream = payload["stream_url"]
    assert stream.startswith("http://100.115.180.25:8765/media/stream/Tarot%20meanings?")
    query = parse_qs(urlparse(stream).query)
    assert query["url"] == [HYDRUS]
    assert query["instance"] == ["rpi"]
    assert query["hash"] == ["a" * 64]
    assert query["token"] == ["s3cret"]
    assert payload["href"].startswith("vlc-x-callback://x-callback-url/stream?url=")
    inner = parse_qs(urlparse(payload["href"]).query)
    assert inner["url"] == [stream]
    assert inner["filename"] == ["Tarot meanings"]
    assert "warning" not in payload


def test_android_link_uses_mpv_android_intent(tmp_path, monkeypatch):
    import medeia_api.file_access as file_access

    clip = tmp_path / "clip.mp4"
    clip.write_bytes(b"00")
    monkeypatch.setattr(file_access, "resolve_view_file", lambda raw: clip)
    st, payload = _plugin().handle_http_route(
        "POST",
        "/client-link",
        body={"path": str(clip), "platform": "android", "base_url": "http://192.168.1.50:8765"},
        headers={},
    )
    assert st == 200
    href = payload["href"]
    assert href.startswith("intent://192.168.1.50:8765/media/stream/clip.mp4?path=")
    assert href.endswith("#Intent;scheme=http;package=is.xyz.mpv;action=android.intent.action.VIEW;type=video/*;S.title=clip.mp4;end")
    assert "token=" not in payload["stream_url"]
    assert parse_qs(urlparse(payload["stream_url"]).query)["path"] == [str(clip)]


def test_desktop_link_uses_mpv_handler_base64url():
    st, payload = _plugin().handle_http_route(
        "POST",
        "/client-link",
        body={"path": HYDRUS, "title": "Demo", "platform": "desktop"},
        headers={"Host": "desktop.tail1234.ts.net:8765"},
    )
    assert st == 200
    href = payload["href"]
    assert href.startswith("mpv-handler://play/")
    encoded, _, query = href[len("mpv-handler://play/"):].partition("?")
    assert _decode(encoded) == payload["stream_url"]
    assert payload["stream_url"].startswith("http://desktop.tail1234.ts.net:8765/media/stream/")
    assert _decode(parse_qs(query)["v_title"][0]) == "Demo"
    assert set(payload["links"]) == {"ios", "android", "desktop"}


def test_platform_falls_back_to_user_agent_and_warns_on_localhost():
    st, payload = _plugin().handle_http_route(
        "POST",
        "/client-link",
        body={"path": HYDRUS},
        headers={"Host": "localhost:8765", "User-Agent": "Mozilla/5.0 (iPhone; CPU iPhone OS 18_0 like Mac OS X)"},
    )
    assert st == 200 and payload["platform"] == "ios"
    assert "localhost" in payload["warning"]


def test_client_link_rejects_bad_targets(monkeypatch, tmp_path):
    import medeia_api.file_access as file_access

    plugin = _plugin()
    st, payload = plugin.handle_http_route("POST", "/client-link", body={"path": "https://example.com/page.html"})
    assert st == 400 and payload["ok"] is False
    monkeypatch.setattr(file_access, "resolve_view_file", lambda raw: None)
    st, payload = plugin.handle_http_route("POST", "/client-link", body={"path": "/nope.mp4"})
    assert st == 404
    txt = tmp_path / "notes.txt"
    txt.write_text("x")
    monkeypatch.setattr(file_access, "resolve_view_file", lambda raw: txt)
    st, payload = plugin.handle_http_route("POST", "/client-link", body={"path": str(txt)})
    assert st == 400


def test_filename_sanitised():
    links = _links()
    assert links._filename_for("a/b:c?", "x.mkv") == "a_b_c_.mkv"
    assert unquote("Tarot%20meanings") == "Tarot meanings"


def test_ios_link_matches_original_javascript_encoding():
    import json
    import shutil
    import subprocess

    links = _links()
    title = "Tarot (Part 1)! It's *special*? / 日本語 & more"
    st, payload = _plugin().handle_http_route(
        "POST", "/client-link",
        body={"path": HYDRUS, "title": title, "platform": "ios",
              "base_url": "http://100.115.180.25:8765"},
        headers={"Host": "127.0.0.1:8765", "X-Medeia-Token": "token!'()*"},
    )
    assert st == 200
    assert payload["stream_url"].startswith("http://100.115.180.25:8765/media/stream/")
    assert parse_qs(urlparse(payload["stream_url"]).query)["token"] == ["token!'()*"]
    assert parse_qs(urlparse(payload["href"]).query)["filename"] == [title]
    assert payload["links"]["ios"] == payload["href"]

    node = shutil.which("node")
    if node:
        script = (
            "const [u,f]=JSON.parse(process.argv[1]);"
            "process.stdout.write('vlc-x-callback://x-callback-url/stream?url='+encodeURIComponent(u)"
            "+(f?'&filename='+encodeURIComponent(f):''));"
        )
        expected = subprocess.check_output(
            [node, "-e", script, json.dumps([payload["stream_url"], title])], text=True
        )
        assert payload["href"] == expected

    assert links.build_vlc_url("http://host/a?x=1&y=2", "") == (
        "vlc-x-callback://x-callback-url/stream?url=http%3A%2F%2Fhost%2Fa%3Fx%3D1%26y%3D2"
    )
    assert links._vlc_filename("", {"url": "http://host/folder/My%20Video.mp4"}) == "My Video.mp4"
