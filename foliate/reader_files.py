"""Book file resolution helpers for the GUI foliate-js reader."""

from __future__ import annotations

import hashlib
import json
import tempfile
from pathlib import Path
from typing import Dict, Optional, Tuple
from urllib.parse import urlparse

import requests

BOOK_EXTENSIONS = {
    "epub", "mobi", "azw", "azw3", "prc", "fb2", "fbz", "cbz", "pdf",
    "djvu", "djv",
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
    "djvu": "image/vnd.djvu",
    "djv": "image/vnd.djvu",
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
    "image/vnd.djvu",
    "image/x-djvu",
    "application/vnd.djvu",
    "application/x-djvu",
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
    path, content_type, filename = cached_remote_book(
        url,
        instance=instance,
        filename_hint=filename_hint,
        timeout=timeout,
    )
    return path.read_bytes(), content_type, filename


def _reader_cache_dir():
    cache = Path(tempfile.gettempdir()) / "medeia-reader-cache"
    cache.mkdir(parents=True, exist_ok=True)
    return cache


def cached_remote_book(
    url: str,
    *,
    instance: str = "",
    filename_hint: str = "",
    timeout: float = 300.0,
) -> Tuple[Path, str, str]:
    """Download a remote book once into a temp cache and return (path, mime, filename)."""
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
    ext = path_ext or hint_ext or "epub"
    filename = str(filename_hint or "").strip()
    if not filename:
        filename = Path(parsed.path).name if path_ext else f"book.{ext}"
    if not filename:
        filename = f"book.{ext}"
    cache = _reader_cache_dir()
    key = hashlib.sha256(f"{text}|{instance}|{filename}".encode("utf-8", errors="ignore")).hexdigest()[:32]
    data_path = cache / f"{key}.bin"
    meta_path = cache / f"{key}.json"
    if data_path.is_file() and data_path.stat().st_size > 0:
        content_type = BOOK_MIMES.get(ext, "application/octet-stream")
        try:
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
            if isinstance(meta, dict) and meta.get("content_type"):
                content_type = str(meta["content_type"])
            if isinstance(meta, dict) and meta.get("filename"):
                filename = str(meta["filename"])
        except Exception:
            pass
        return data_path, content_type, filename

    headers = {"User-Agent": "Medeia-Macina reader/1.0"}
    if hydrus_file:
        headers.update(_hydrus_headers_for_url(text, instance))
    try:
        response = requests.get(
            text,
            headers=headers,
            timeout=(15.0, max(30.0, float(timeout))),
            stream=True,
        )
    except Exception as exc:
        raise ValueError(f"Could not fetch book URL: {exc}") from exc
    part_path = cache / f"{key}.part"
    try:
        if response.status_code != 200:
            raise ValueError(f"Book URL returned HTTP {response.status_code}.")
        content_type = str(response.headers.get("Content-Type") or "").split(";", 1)[0].strip()
        if not content_type or content_type == "application/octet-stream":
            content_type = BOOK_MIMES.get(ext, "application/octet-stream")
        with part_path.open("wb") as handle:
            for chunk in response.iter_content(chunk_size=262144):
                if chunk:
                    handle.write(chunk)
        if not part_path.is_file() or part_path.stat().st_size <= 0:
            raise ValueError("Book URL returned an empty file.")
        part_path.replace(data_path)
        try:
            meta_path.write_text(
                json.dumps({"content_type": content_type, "filename": filename}),
                encoding="utf-8",
            )
        except Exception:
            pass
        return data_path, content_type, filename
    except ValueError:
        raise
    except Exception as exc:
        raise ValueError(f"Could not cache book URL: {exc}") from exc
    finally:
        try:
            response.close()
        except Exception:
            pass
        try:
            if part_path.exists():
                part_path.unlink()
        except Exception:
            pass


def _cfg_lookup(mapping, key, default=None):
    if not isinstance(mapping, dict):
        return default
    wanted = str(key or "").strip().lower()
    for existing, value in mapping.items():
        if str(existing or "").strip().lower() == wanted:
            return value
    return default


def reader_settings(config=None) -> dict:
    """Return normalized reader settings from plugin config plus defaults."""
    defaults = {
        "theme": "auto",
        "default_flow": "paginated",
        "font_scale": 100,
        "line_spacing": "1.4",
        "justify_text": True,
        "hyphenate": True,
    }
    plugin_section = {}
    if isinstance(config, dict):
        plugin_section = config.get("plugin")
    if not isinstance(plugin_section, dict):
        plugin_section = {}
    raw = {}
    folded = {str(key).strip().lower(): value for key, value in plugin_section.items()}
    for name in ("foliate", "foliate-js", "ebook"):
        block = folded.get(name)
        if isinstance(block, dict):
            raw = block
            break
    settings = dict(defaults)
    theme = str(_cfg_lookup(raw, "theme", defaults["theme"]) or defaults["theme"]).strip().lower()
    if theme not in {"auto", "light", "dark", "sepia"}:
        theme = defaults["theme"]
    settings["theme"] = theme
    flow = str(_cfg_lookup(raw, "default_flow", defaults["default_flow"]) or defaults["default_flow"]).strip().lower()
    if flow not in {"paginated", "scrolled"}:
        flow = defaults["default_flow"]
    settings["default_flow"] = flow
    try:
        scale = int(float(_cfg_lookup(raw, "font_scale", defaults["font_scale"])))
    except Exception:
        scale = defaults["font_scale"]
    settings["font_scale"] = max(70, min(200, scale))
    spacing_raw = _cfg_lookup(raw, "line_spacing", defaults["line_spacing"])
    try:
        spacing = float(spacing_raw)
    except Exception:
        spacing = float(defaults["line_spacing"])
    spacing = max(1.0, min(2.5, spacing))
    settings["line_spacing"] = f"{spacing:g}" if spacing != int(spacing) else f"{spacing:.1f}"
    for key in ("justify_text", "hyphenate"):
        value = _cfg_lookup(raw, key, defaults[key])
        if isinstance(value, str):
            value = value.strip().lower() not in {"", "0", "false", "no", "off"}
        settings[key] = bool(value) if value is not None else defaults[key]
    return settings


def resolve_book_source(
    *,
    path: str = "",
    url: str = "",
    file_hash: str = "",
    instance: str = "",
    filename_hint: str = "",
) -> Path:
    """Find a local copy of a book from a path, an http(s) URL, or a Hydrus hash.

    Remote files are downloaded once into the reader cache. Raises ValueError
    when the book cannot be found.
    """
    raw_path = str(path or "").strip()
    raw_url = str(url or "").strip()
    if raw_path and not raw_url and raw_path.lower().startswith(("http://", "https://")):
        raw_url, raw_path = raw_path, ""
    if raw_path:
        target = Path(raw_path).expanduser()
        if target.is_file():
            return target
        if not file_hash:
            raise ValueError("Book file not found.")
    if raw_url:
        file_path, _content_type, _filename = cached_remote_book(
            raw_url,
            instance=instance,
            filename_hint=filename_hint,
        )
        return file_path
    if file_hash:
        from PluginCore.registry import get_plugin
        from SYS.config import load_config

        hydrus = get_plugin("hydrusnetwork", load_config())
        if hydrus is None:
            raise ValueError("Hydrus is not available to fetch this book.")
        downloaded = hydrus.download_hash_to_temp(file_hash, store_name=instance or None)
        if downloaded is None:
            raise ValueError("Could not download the book from Hydrus.")
        return Path(downloaded)
    raise ValueError("A book path, URL, or hash is required.")
