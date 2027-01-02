"""Screen clips from the ebook reader, stored in Hydrus and linked to the book.

A clip is a lossless PNG of the current page or of a selected region. It is
uploaded to the same Hydrus instance as the book (/add_files/add_file) and
linked to the book in three ways:

* tags on the clip: clip-of:<book sha256>, title:<book title> - p.N,
  clip-page:<N> or clip-location:<percent>, media:screen clip
* a note "screen clip" on the clip with JSON {source, location, page, fraction, region, time}
* an alternates relationship (enum 3) between clip and book, so the clip shows
  under Relations on the details page. Alternates do not merge tags or change
  duplicate kings, unlike duplicate relationships.

The reader also records the clip in the book's "bookmarks" note as an
annotation of type "clip".
"""
from __future__ import annotations

import base64
import json
import logging
import re
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

CLIP_NOTE_NAME = "screen clip"
CLIP_TAG_PREFIX = "clip-of:"
ALTERNATE_RELATIONSHIP = 3
MAX_PNG_BYTES = 40 * 1024 * 1024
logger = logging.getLogger(__name__)
_HASH_RE = re.compile(r"^[0-9a-f]{64}$")
PNG_MAGIC = b"\x89PNG\r\n\x1a\n"


class ClipsError(Exception):
    def __init__(self, message: str, status: int = 400) -> None:
        super().__init__(message)
        self.status = status


def _hash(value: Any, what: str = "hash") -> str:
    text = str(value or "").strip().lower()
    if not _HASH_RE.match(text):
        raise ClipsError(f"Screen clips in Hydrus need a 64-character {what}.")
    return text


def _backend(instance: str):
    from .bookmarks import _hydrus_backend
    return _hydrus_backend(instance)


def _client(backend) -> Any:
    return getattr(backend, "_client", None) if backend is not None else None


def _now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _clean(value: Any, limit: int) -> str:
    return re.sub(r"\s+", " ", str(value if value is not None else "")).strip()[:limit]


def clip_tags(book_hash: str, title: str, page: str, fraction: Optional[float]) -> List[str]:
    tags = [CLIP_TAG_PREFIX + book_hash, "media:screen clip", "creator:medeia reader"]
    where = f"p.{page}" if page else (f"{round(fraction * 100)}%" if fraction is not None else "")
    if title or where:
        tags.append("title:" + (title or "Screen clip") + (f" - {where}" if where else ""))
    if page:
        tags.append("clip-page:" + page)
    elif fraction is not None:
        tags.append(f"clip-location:{round(fraction * 100)}%")
    return tags


def _fraction(value: Any) -> Optional[float]:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if number != number:
        return None
    return max(0.0, min(1.0, number))


def save_clip(*, file_hash: str, instance: str = "", png: Any = None, title: str = "", location: str = "",
              page: Any = "", fraction: Any = None, region: Any = None, kind: str = "") -> Dict[str, Any]:
    """Upload a PNG clip and link it to the book."""
    book_hash = _hash(file_hash, "book hash")
    if isinstance(png, str):
        data = png.split(",", 1)[1] if png.startswith("data:") else png
        try:
            raw = base64.b64decode(data, validate=False)
        except Exception as exc:
            raise ClipsError("Clip image must be base64 PNG data.") from exc
    elif isinstance(png, (bytes, bytearray)):
        raw = bytes(png)
    else:
        raise ClipsError("Clip image is missing.")
    if not raw.startswith(PNG_MAGIC):
        raise ClipsError("Clip image must be a PNG.")
    if len(raw) > MAX_PNG_BYTES:
        raise ClipsError("Clip image is too large.", status=413)
    backend = _backend(instance)
    client = _client(backend)
    if backend is None or client is None or not hasattr(client, "add_file"):
        return {"ok": True, "available": False, "message": "Hydrus is not available, so the clip was not uploaded."}

    page_text = _clean(page, 40)
    frac = _fraction(fraction)
    title_text = _clean(title, 200)
    folder = Path(tempfile.mkdtemp(prefix="medeia-clip-"))
    tmp = folder / "clip.png"
    try:
        tmp.write_bytes(raw)
        result = client.add_file(tmp)
    except Exception as exc:
        raise ClipsError(f"Hydrus did not accept the clip: {exc}", status=502) from exc
    finally:
        try:
            tmp.unlink(missing_ok=True)
            folder.rmdir()
        except OSError:
            pass
    clip_hash = str((result or {}).get("hash") or "").strip().lower()
    if not _HASH_RE.match(clip_hash):
        raise ClipsError("Hydrus did not return a hash for the clip.", status=502)

    from .clip_ids import clean_id, lookup_by_hashes
    ids = lookup_by_hashes(backend, [clip_hash, book_hash])
    clip_file_id = clean_id((result or {}).get("file_id")) or (ids.get(clip_hash) or {}).get("file_id")
    book_file_id = (ids.get(book_hash) or {}).get("file_id")

    warnings: List[str] = []
    tags = clip_tags(book_hash, title_text, page_text, frac)
    try:
        if hasattr(backend, "add_tags_bulk"):
            if not backend.add_tags_bulk([(clip_hash, tags)]):
                warnings.append("Could not tag the clip.")
    except Exception as exc:
        warnings.append(f"Could not tag the clip: {exc}")

    note = {
        "hash": clip_hash,
        "source": book_hash,
        "title": title_text,
        "location": _clean(location, 4000),
        "page": page_text,
        "fraction": frac,
        "region": region if isinstance(region, dict) else None,
        "kind": _clean(kind, 20),
        "time": _now(),
    }
    if clip_file_id:
        note["file_id"] = clip_file_id
    if book_file_id:
        note["source_file_id"] = book_file_id
    try:
        if not backend.set_note(clip_hash, CLIP_NOTE_NAME, json.dumps(note, ensure_ascii=False, indent=2) + "\n"):
            warnings.append("Could not write the clip note.")
    except Exception as exc:
        warnings.append(f"Could not write the clip note: {exc}")

    related = False
    try:
        if hasattr(client, "set_relationship"):
            client.set_relationship(clip_hash, book_hash, ALTERNATE_RELATIONSHIP)
            related = True
    except Exception as exc:
        warnings.append(f"Could not set the alternate relationship: {exc}")

    return {
        "ok": True,
        "available": True,
        "hash": clip_hash,
        "file_id": clip_file_id,
        "source_file_id": book_file_id,
        "status": (result or {}).get("status"),
        "tags": tags,
        "note": note,
        "related": related,
        "warnings": warnings,
    }


def _note_json(backend, clip_hash: str) -> Dict[str, Any]:
    try:
        notes = backend.get_note(clip_hash) or {}
    except Exception:
        return {}
    text = notes.get(CLIP_NOTE_NAME) if isinstance(notes, dict) else None
    if not text:
        return {}
    try:
        data = json.loads(text)
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


def list_clips(*, file_hash: str, instance: str = "", records: Any = None) -> Dict[str, Any]:
    """Find clips of a book by the clip-of tag, merged with clip records from the bookmarks note."""
    book_hash = _hash(file_hash, "book hash")
    backend = _backend(instance)
    client = _client(backend)
    found: Dict[str, Dict[str, Any]] = {}
    available = backend is not None and client is not None
    message = ""
    if available:
        try:
            result = client.search_files([CLIP_TAG_PREFIX + book_hash], return_hashes=True, return_file_ids=False)
            for h in (result or {}).get("hashes") or []:
                h = str(h or "").strip().lower()
                if _HASH_RE.match(h):
                    found[h] = {"hash": h, "source": "tag"}
        except Exception as exc:
            message = f"Could not search Hydrus for clips: {exc}"
    else:
        message = "Hydrus is not available."
    if isinstance(records, list):
        for rec in records:
            if not isinstance(rec, dict):
                continue
            from .clip_ids import clean_id, lookup_by_ids
            h = str(rec.get("clip") or rec.get("hash") or "").strip().lower()
            rec_id = clean_id(rec.get("file_id"))
            if not _HASH_RE.match(h) and rec_id and available:
                # The record lost its hash; recover it from the stored file id.
                h = str((lookup_by_ids(backend, [rec_id]).get(rec_id) or {}).get("hash") or "")
            if not _HASH_RE.match(h):
                continue
            entry = found.setdefault(h, {"hash": h, "source": "note"})
            if rec_id and not entry.get("file_id"):
                entry["file_id"] = rec_id
            for key in ("location", "page", "fraction", "label", "created"):
                if rec.get(key) not in (None, ""):
                    entry[key] = rec.get(key)
    if available and hasattr(backend, "get_note"):
        for h, entry in found.items():
            info = _note_json(backend, h)
            if info:
                for key in ("location", "page", "fraction", "time", "region", "kind"):
                    if entry.get(key) in (None, "") and info.get(key) not in (None, ""):
                        entry[key] = info.get(key)
    if available:
        from .clip_ids import lookup_by_hashes
        missing = [h for h, entry in found.items() if not entry.get("file_id")]
        ids = lookup_by_hashes(backend, missing) if missing else {}
        for h, entry in found.items():
            if not entry.get("file_id") and (ids.get(h) or {}).get("file_id"):
                entry["file_id"] = ids[h]["file_id"]
    clips = sorted(found.values(), key=lambda c: (c.get("fraction") if isinstance(c.get("fraction"), (int, float)) else 2, str(c.get("time") or c.get("created") or "")))
    return {"ok": True, "available": available, "clips": clips, "message": message}


def _image_mime(data: bytes, allow_thumbnail: bool = False) -> str:
    if data.startswith(PNG_MAGIC):
        return "image/png"
    if allow_thumbnail:
        if data[:3] == bytes([0xFF, 0xD8, 0xFF]):
            return "image/jpeg"
        if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
            return "image/webp"
    raise ClipsError("Hydrus returned data that is not a clip image.", status=502)


def _fetch_hydrus(client: Any, clip_hash: str, thumbnail: bool) -> bytes:
    import httpx

    url = client.thumbnail_url(clip_hash) if thumbnail else client.file_url(clip_hash)

    def headers(use_session: bool = True) -> Dict[str, str]:
        if use_session and getattr(client, "_session_key", None):
            return {"Hydrus-Client-API-Session-Key": client._session_key}
        key = getattr(client, "access_key", "") or ""
        return {"Hydrus-Client-API-Access-Key": key} if key else {}

    try:
        response = httpx.get(url, headers=headers(), timeout=30.0)
        # An expired Hydrus session can use the access key directly.
        if response.status_code in (401, 419) and getattr(client, "_session_key", None) and getattr(client, "access_key", ""):
            response.close()
            response = httpx.get(url, headers=headers(False), timeout=30.0)
    except httpx.HTTPError as exc:
        raise ClipsError(f"Could not reach Hydrus to load the clip ({type(exc).__name__}).", status=502) from exc
    try:
        if response.status_code == 404:
            raise ClipsError("Clip not found in Hydrus.", status=404)
        if response.status_code in (401, 403, 419):
            raise ClipsError(
                f"Hydrus refused access to the clip (HTTP {response.status_code}). Check that the Hydrus access key can fetch files.",
                status=502,
            )
        if response.status_code < 200 or response.status_code >= 300:
            raise ClipsError(f"Hydrus could not return the clip (HTTP {response.status_code}).", status=502)
        data = response.content
    finally:
        response.close()
    if not isinstance(data, (bytes, bytearray)):
        raise ClipsError("Hydrus returned an invalid clip response.", status=502)
    if len(data) > MAX_PNG_BYTES:
        raise ClipsError("Clip image is too large.", status=413)
    return bytes(data)


def clip_image(*, clip_hash: str = "", instance: str = "", thumbnail: bool = False, file_id: Any = None) -> Dict[str, Any]:
    """Load a clip by hash; if that fails, find it by its Hydrus file id (and vice versa)."""
    from .clip_ids import clean_hash, clean_id, lookup_by_ids
    given = clean_hash(clip_hash)
    fid = clean_id(file_id)
    if not given and not fid:
        raise ClipsError("Screen clips in Hydrus need a 64-character clip hash or a file id.")
    if given:
        try:
            return _clip_image(clip_hash=given, instance=instance, thumbnail=thumbnail)
        except ClipsError as exc:
            if not fid or exc.status == 413:
                raise
            logger.warning("Clip %s failed to load (%s); trying file id %s", given, exc, fid)
    backend = _backend(instance)
    resolved = str((lookup_by_ids(backend, [fid]).get(fid) or {}).get("hash") or "") if fid else ""
    if not resolved or resolved == given:
        raise ClipsError("Clip not found in Hydrus.", status=404)
    return _clip_image(clip_hash=resolved, instance=instance, thumbnail=thumbnail)


def _clip_image(*, clip_hash: str, instance: str = "", thumbnail: bool = False) -> Dict[str, Any]:
    """Return clip image bytes from Hydrus without changing the original image.

    For a Hydrus on another machine, get_file returns a remote URL rather than a
    local path. Fetch through the Hydrus client, as /details/thumbnail does.
    """
    clip_hash = _hash(clip_hash, "clip hash")
    try:
        backend = _backend(instance)
        if backend is None:
            raise ClipsError("Hydrus is not available for this instance.", status=404)
        client = _client(backend)
        if client is not None and hasattr(client, "file_url"):
            use_thumb = thumbnail and hasattr(client, "thumbnail_url")
            try:
                data = _fetch_hydrus(client, clip_hash, use_thumb)
                mime = _image_mime(data, allow_thumbnail=use_thumb)
            except ClipsError as exc:
                if not use_thumb or exc.status == 413:
                    raise
                # Show the original lossless image if Hydrus has no thumbnail yet.
                logger.warning("Clip thumbnail unavailable, loading original: %s", exc)
                data = _fetch_hydrus(client, clip_hash, False)
                mime = _image_mime(data)
        else:
            # Backends without an HTTP client expose local files or bytes.
            if not hasattr(backend, "get_file"):
                raise ClipsError("Hydrus is not available.", status=404)
            result = backend.get_file(clip_hash)
            if result is None or (isinstance(result, (str, bytes, bytearray)) and not result):
                raise ClipsError("Clip not found.", status=404)
            if isinstance(result, (bytes, bytearray)):
                data = bytes(result)
            else:
                text = str(result)
                if text.lower().startswith(("http://", "https://")):
                    raise ClipsError("This Hydrus backend cannot download remote clips.", status=502)
                local = Path(result)
                if not local.is_file():
                    raise ClipsError("Clip not found.", status=404)
                data = local.read_bytes()
            mime = _image_mime(data)
        return {"data": data, "mime": mime}
    except ClipsError:
        logger.warning("Could not load reader clip %s (instance %r)", clip_hash, instance, exc_info=True)
        raise
    except Exception as exc:
        logger.exception("Unexpected error loading reader clip %s (instance %r)", clip_hash, instance)
        raise ClipsError(f"Could not load the clip ({type(exc).__name__}). See the API log.", status=502) from exc
