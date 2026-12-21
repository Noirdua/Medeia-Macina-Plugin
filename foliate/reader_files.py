"""Book file resolution helpers for the GUI foliate-js reader."""

from __future__ import annotations

from pathlib import Path
from typing import Dict, Optional, Tuple
from urllib.parse import urlparse

import requests

BOOK_EXTENSIONS = {
    "epub", "mobi", "azw", "azw3", "prc", "fb2", "fbz", "cbz", "pdf",
}
BOOK_MIMES = {
    "epub": "application/epub+zip",
    "mobi": "application/x-mobipocket-ebook",
    "azw": "application/vnd.amazon.ebook",
    "azw3": "application/vnd.amazon.ebook",
    "prc": "application/x-mobipocket-ebook",
    "fb2": "application/x-fictionbook+xml",
    "fbz": "application/x-zip-compressed-fb2",
    "cbz": "application/vnd.comicbook+zip",
    "pdf": "application/pdf",
}
BOOK_MIME_TYPES = {
    "application/epub+zip",
    "application/pdf",
    "application/x-mobipocket-ebook",
    "application/vnd.amazon.ebook",
    "application/x-fictionbook+xml",
    "application/vnd.comicbook+zip",
    "application/x-cbz",
    "application/x-zip-compressed-fb2",
}


def book_extension(name: str) -> str:
    text = str(name or "").strip().lower()
    if text.endswith(".fb2.zip"):
        return "fbz"
    suffix = Path(text).suffix.lower().lstrip(".")
    return suffix if suffix in BOOK_EXTENSIONS else ""


def is_book_filename(name: str) -> bool:
    return bool(book_extension(name))


def book_mime_for_name(name: str) -> str:
    ext = book_extension(name)
    return BOOK_MIMES.get(ext, "application/octet-stream")


def _hydrus_headers_for_url(url: str, instance: str = "") -> Dict[str, str]:
    try:
        from SYS.config import load_config

        block = (load_config().get("plugin") or {}).get("hydrusnetwork") or {}
    except Exception:
        return {}
    if not isinstance(block, dict):
        return {}
    wanted = str(instance or "").strip()
    candidates = []
    if wanted:
        for name, cfg in block.items():
            if str(name).lower() == wanted.lower() and isinstance(cfg, dict):
                candidates.append(cfg)
    if not candidates:
        candidates = [cfg for cfg in block.values() if isinstance(cfg, dict)]
    target = str(url or "").lower()
    for cfg in candidates:
        base = str(cfg.get("URL") or cfg.get("url") or "").strip().rstrip("/")
        key = str(cfg.get("API") or cfg.get("api_key") or cfg.get("api") or "").strip()
        if not base or not key:
            continue
        if wanted or target.startswith(base.lower()):
            return {"Hydrus-Client-API-Access-Key": key}
    return {}


def fetch_remote_book(
    url: str,
    *,
    instance: str = "",
    filename_hint: str = "",
    timeout: float = 300.0,
) -> Tuple[bytes, str, str]:
    text = str(url or "").strip()
    parsed = urlparse(text)
    if parsed.scheme.lower() not in {"http", "https"}:
        raise ValueError("Book URL must be http(s).")
    path_lower = (parsed.path or "").lower()
    hydrus_file = path_lower.endswith("/get_files/file")
    hint_ext = book_extension(filename_hint)
    path_ext = book_extension(parsed.path or "")
    if not hydrus_file and not hint_ext and not path_ext:
        raise ValueError("URL is not a supported ebook file.")
    headers = {
        "User-Agent": "Medeia-Macina reader/1.0",
    }
    if hydrus_file:
        headers.update(_hydrus_headers_for_url(text, instance))
    try:
        response = requests.get(text, headers=headers, timeout=(15.0, max(30.0, float(timeout))), stream=True)
    except Exception as exc:
        raise ValueError(f"Could not fetch book URL: {exc}") from exc
    try:
        if response.status_code != 200:
            raise ValueError(f"Book URL returned HTTP {response.status_code}.")
        data = response.content
        content_type = str(response.headers.get("Content-Type") or "").split(";", 1)[0].strip()
    finally:
        try:
            response.close()
        except Exception:
            pass
    if not data:
        raise ValueError("Book URL returned an empty file.")
    ext = path_ext or hint_ext or "epub"
    if not content_type or content_type == "application/octet-stream":
        content_type = BOOK_MIMES.get(ext, "application/octet-stream")
    filename = str(filename_hint or "").strip()
    if not filename:
        filename = Path(parsed.path).name if path_ext else f"book.{ext}"
    if not filename:
        filename = f"book.{ext}"
    return data, content_type, filename


DEFAULT_READER_SETTINGS = {
    "theme": "auto",
    "default_flow": "paginated",
    "font_scale": 100,
    "line_spacing": "1.4",
    "justify_text": True,
    "hyphenate": True,
}


def reader_settings(config: Optional[dict] = None) -> dict:
    if config is None:
        try:
            from SYS.config import load_config
            config = load_config()
        except Exception:
            config = {}
    raw = ((config or {}).get("plugin") or {}).get("foliate")
    if not isinstance(raw, dict):
        raw = {}
    settings = dict(DEFAULT_READER_SETTINGS)
    theme = str(raw.get("theme") or settings["theme"]).strip().lower()
    if theme in {"auto", "light", "dark", "sepia"}:
        settings["theme"] = theme
    flow = str(raw.get("default_flow") or settings["default_flow"]).strip().lower()
    if flow in {"paginated", "scrolled"}:
        settings["default_flow"] = flow
    try:
        settings["font_scale"] = max(70, min(200, int(raw.get("font_scale", settings["font_scale"]) or 100)))
    except (TypeError, ValueError):
        settings["font_scale"] = 100
    spacing = str(raw.get("line_spacing") or settings["line_spacing"]).strip()
    if spacing in {"1.2", "1.4", "1.6", "1.8", "2.0"}:
        settings["line_spacing"] = spacing
    for key in ("justify_text", "hyphenate"):
        if key in raw:
            value = raw.get(key)
            if isinstance(value, bool):
                settings[key] = value
            elif isinstance(value, str):
                settings[key] = value.strip().lower() in {"1", "true", "yes", "on"}
            else:
                settings[key] = bool(value)
    return settings
