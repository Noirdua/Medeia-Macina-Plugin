"""Client-side "Play with mpv" links.

When the Medeia GUI runs on another device (an iPhone over LAN/Tailscale, an
Android phone, or another desktop), mpv must open on that device, not on the
API host. This module builds a stream URL that the client device can reach
through the Medeia API and wraps it in the URL scheme the old API Media Player
(Noirdua/hydrusnetwork-player, src/utils/externalPlayers.ts) used:

- iPhone / iPad: VLC via ``vlc-x-callback://x-callback-url/stream?url=...``
- Android: mpv-android via ``intent://...#Intent;package=is.xyz.mpv;...;end``
- Desktop: mpv via ``mpv-handler://play/<base64url>``
"""

from __future__ import annotations

import base64
import re
from pathlib import Path
from typing import Any, Dict, List, Tuple
from urllib.parse import parse_qs, quote, unquote, urlencode, urlparse

STREAM_PATH = "/media/stream"

_MEDIA_EXTENSIONS = frozenset({
    "mp4", "m4v", "webm", "mkv", "mov", "avi", "flv", "wmv", "mpg", "mpeg",
    "ts", "m2ts", "3gp", "ogv", "m3u8", "mpd", "m3u", "pls",
    "mp3", "m4a", "aac", "flac", "ogg", "oga", "opus", "wav", "wma",
    "aiff", "ape", "mka",
})
_AUDIO_EXTENSIONS = frozenset({
    "mp3", "m4a", "aac", "flac", "ogg", "oga", "opus", "wav", "wma", "aiff", "ape", "mka",
})
_LOOPBACK_HOSTS = frozenset({"localhost", "127.0.0.1", "::1", "0.0.0.0", "[::1]"})


def _header(headers: Dict[str, Any], name: str) -> str:
    wanted = name.lower()
    for key, value in (headers or {}).items():
        if str(key).lower() == wanted:
            return str(value or "").strip()
    return ""


def _clean_base(value: str) -> str:
    text = str(value or "").strip().rstrip("/")
    if not text:
        return ""
    try:
        parsed = urlparse(text)
    except Exception:
        return ""
    if parsed.scheme.lower() not in ("http", "https") or not parsed.netloc:
        return ""
    if parsed.username or parsed.password:
        return ""
    return f"{parsed.scheme.lower()}://{parsed.netloc}{parsed.path.rstrip('/')}"


def client_base_url(body: Dict[str, Any], headers: Dict[str, Any]) -> str:
    """The API base URL as the client device sees it (never rewritten to 127.0.0.1)."""
    explicit = _clean_base(str(body.get("base_url") or ""))
    if explicit:
        return explicit
    # The Host header is the address the client used to reach the API.
    host = _header(headers, "X-Forwarded-Host") or _header(headers, "Host")
    proto = (_header(headers, "X-Forwarded-Proto") or "http").split(",")[0].strip().lower()
    if proto not in ("http", "https"):
        proto = "http"
    if host:
        from_host = _clean_base(f"{proto}://{host}")
        if from_host:
            return from_host
    return _clean_base(_header(headers, "Origin"))


def normalize_platform(value: Any, user_agent: str = "") -> str:
    text = str(value or "").strip().lower()
    if text in ("ios", "ipados", "iphone", "ipad", "apple"):
        return "ios"
    if text == "android":
        return "android"
    if text in ("desktop", "windows", "linux", "mac", "macos"):
        return "desktop"
    ua = str(user_agent or "")
    if re.search(r"iPhone|iPod|iPad", ua, re.I):
        return "ios"
    if re.search(r"Android", ua, re.I):
        return "android"
    return "desktop"


def _safe_name(value: str) -> str:
    text = re.sub(r'[\\/:*?"<>|\x00-\x1f]+', "_", str(value or "").strip())
    return text.strip(" .")[:150]


def _extension_of(name: str) -> str:
    suffix = Path(str(name or "")).suffix.lower().lstrip(".")
    return suffix if suffix in _MEDIA_EXTENSIONS else ""


def _filename_for(title: str, source_name: str, ext_hint: str = "") -> str:
    source_ext = _extension_of(source_name)
    hint = str(ext_hint or "").strip().lower().lstrip(".")
    ext = source_ext or (hint if hint in _MEDIA_EXTENSIONS else "")
    base = _safe_name(title) or _safe_name(source_name) or "media"
    if ext and not base.lower().endswith("." + ext):
        base = f"{base}.{ext}"
    return base


def _b64url(text: str) -> str:
    return base64.urlsafe_b64encode(text.encode("utf-8")).decode("ascii").rstrip("=")


def _encode_uri_component(value: str) -> str:
    """Encode exactly like JavaScript's encodeURIComponent."""
    return quote(value, safe="!'()*")


def _vlc_filename(title: str, source: Dict[str, Any]) -> str:
    """Use the title itself, as hydrusnetwork-player did for VLC on iOS."""
    trimmed = str(title or "").strip()
    usable = bool(trimmed) and not re.fullmatch(r"(?:file|hydrus(?:[\s-]+file)?)\s*[-:#]*\s*\d+", trimmed, re.I)
    if usable:
        try:
            parsed = urlparse(trimmed)
            if parsed.scheme.lower() in ("http", "https") and (parsed.netloc or trimmed.lower().startswith(("http:", "https:"))):
                usable = False
        except ValueError:
            pass
    if usable:
        return trimmed
    raw = str(source.get("url") or source.get("path") or "")
    try:
        parsed = urlparse(raw)
        file_id = (parse_qs(parsed.query).get("file_id") or [""])[0]
        if file_id:
            return f"Hydrus File {file_id}"
        segments = [part for part in parsed.path.split("/") if part]
        return unquote(segments[-1]) if segments else "Media"
    except ValueError:
        return "Media"


def build_vlc_url(stream_url: str, filename: str = "") -> str:
    # Keep byte-for-byte compatible with hydrusnetwork-player src/utils/externalPlayers.ts.
    url = f"vlc-x-callback://x-callback-url/stream?url={_encode_uri_component(stream_url)}"
    if not filename:
        return url
    return f"{url}&filename={_encode_uri_component(filename)}"


def build_android_intent_url(stream_url: str, title: str = "", mime_hint: str = "") -> str:
    try:
        parsed = urlparse(stream_url)
    except Exception:
        return stream_url
    scheme = (parsed.scheme or "http").lower()
    intent_path = f"{parsed.netloc}{parsed.path}"
    if parsed.query:
        intent_path += f"?{parsed.query}"
    mime = str(mime_hint or "").strip().lower()
    if not mime.startswith(("video/", "audio/")):
        name = parsed.path.rsplit("/", 1)[-1]
        ext = _extension_of(name) or _extension_of(title)
        if ext in _AUDIO_EXTENSIONS:
            mime = "audio/*"
        elif ext:
            mime = "video/*"
        else:
            mime = "video/any"
    extra = f";S.title={quote(title, safe='')}" if str(title or "").strip() else ""
    return (
        f"intent://{intent_path}#Intent;scheme={scheme};package=is.xyz.mpv;"
        f"action=android.intent.action.VIEW;type={mime}{extra};end"
    )


def build_mpv_handler_url(stream_url: str, title: str = "") -> str:
    url = f"mpv-handler://play/{_b64url(stream_url)}"
    if str(title or "").strip():
        url += f"?v_title={_b64url(str(title).strip())}"
    return url


def wrap_for_platform(platform: str, stream_url: str, title: str = "", filename: str = "", mime: str = "") -> Tuple[str, str]:
    if platform == "ios":
        return build_vlc_url(stream_url, title or filename), "VLC"
    if platform == "android":
        return build_android_intent_url(stream_url, title or filename, mime), "mpv"
    return build_mpv_handler_url(stream_url, title or filename), "mpv"


def _is_loopback_url(url: str) -> bool:
    try:
        host = (urlparse(url).hostname or "").lower()
    except Exception:
        return False
    return host in _LOOPBACK_HOSTS or host.startswith("127.")


def resolve_stream_source(body: Dict[str, Any]) -> Tuple[int, Dict[str, Any]]:
    """Validate the requested item and describe where the API should stream it from."""
    from medeia_api.file_access import resolve_view_file
    from medeia_api.media_playback import is_mpv_media_file, is_mpv_media_url

    raw_target = str(body.get("path") or "").strip()
    if not raw_target:
        return 400, {"ok": False, "error": "Missing path."}
    title = str(body.get("title") or "").strip()
    if raw_target.lower().startswith(("http://", "https://")):
        if not is_mpv_media_url(raw_target):
            return 400, {"ok": False, "error": "URL is not an mpv-compatible media URL."}
        parsed = urlparse(raw_target)
        file_hash = str(body.get("hash") or "").strip().lower()
        if not file_hash and (parsed.path or "").lower().endswith("/get_files/file"):
            file_hash = str((parse_qs(parsed.query).get("hash") or [""])[0]).strip().lower()
        return 200, {
            "kind": "url",
            "url": raw_target,
            "instance": str(body.get("instance") or body.get("store") or "").strip(),
            "hash": file_hash,
            "title": title,
            "filename": _filename_for(title, Path(parsed.path or "").name, str(body.get("ext") or "")),
            "mime": str(body.get("mime") or "").strip(),
        }
    target = resolve_view_file(raw_target)
    if target is None:
        return 404, {"ok": False, "error": "File not found or outside allowed media folders."}
    if not is_mpv_media_file(target):
        return 400, {"ok": False, "error": "Not an mpv-compatible media file."}
    return 200, {
        "kind": "file",
        "path": str(target),
        "title": title,
        "filename": _filename_for(title, target.name, str(body.get("ext") or "")),
        "mime": str(body.get("mime") or "").strip(),
    }


def build_stream_url(base_url: str, source: Dict[str, Any], token: str = "") -> str:
    filename = str(source.get("filename") or "media")
    params: List[Tuple[str, str]] = []
    if source.get("kind") == "file":
        params.append(("path", str(source.get("path") or "")))
    else:
        params.append(("url", str(source.get("url") or "")))
        if source.get("instance"):
            params.append(("instance", str(source["instance"])))
        if source.get("hash"):
            params.append(("hash", str(source["hash"])))
    if token:
        params.append(("token", token))
    return f"{base_url}{STREAM_PATH}/{quote(filename, safe='')}?{urlencode(params, quote_via=quote)}"


def client_link_payload(request: Dict[str, Any]) -> Tuple[int, Dict[str, Any]]:
    body = request.get("body") if isinstance(request, dict) else {}
    if not isinstance(body, dict):
        body = {}
    headers = request.get("headers") if isinstance(request, dict) else {}
    if not isinstance(headers, dict):
        headers = {}

    status, source = resolve_stream_source(body)
    if status != 200:
        return status, source

    base_url = client_base_url(body, headers)
    if not base_url:
        return 400, {"ok": False, "error": "Could not determine the API address the client uses."}
    token = _header(headers, "X-Medeia-Token")
    platform = normalize_platform(body.get("platform"), _header(headers, "User-Agent"))
    stream_url = build_stream_url(base_url, source, token)
    title = source.get("title") or ""
    filename = source.get("filename") or ""
    mime = source.get("mime") or ""
    vlc_link = build_vlc_url(stream_url, _vlc_filename(title, source))
    if platform == "ios":
        href, app_name = vlc_link, "VLC"
    else:
        href, app_name = wrap_for_platform(platform, stream_url, title, filename, mime)
    payload: Dict[str, Any] = {
        "ok": True,
        "target": "client",
        "platform": platform,
        "href": href,
        "app": app_name,
        "stream_url": stream_url,
        "filename": filename,
        "title": title or filename,
        "links": {
            "ios": vlc_link,
            "android": build_android_intent_url(stream_url, title or filename, mime),
            "desktop": build_mpv_handler_url(stream_url, title or filename),
        },
    }
    if platform != "desktop" and _is_loopback_url(base_url):
        payload["warning"] = (
            "The stream link points at localhost, which on a phone means the phone itself. "
            "Connect the GUI with the API computer's LAN or Tailscale address."
        )
    return 200, payload
