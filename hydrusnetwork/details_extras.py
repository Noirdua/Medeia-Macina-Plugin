"""Notes and file relationships for the item details page.

One metadata request (with notes) plus one relationships request per details
view. Related files' titles and types are fetched in a single batched metadata
request. Results are cached briefly so re-opening the same details page is
cheap.
"""

from __future__ import annotations

import json
import threading
import time
from typing import Any, Dict, List, Optional, Tuple

RELATION_KINDS = (
    ("8", "duplicates", "Duplicates"),
    ("3", "alternates", "Alternates"),
    ("0", "potential", "Potential duplicates"),
    ("1", "false_positive", "False positives"),
)
MAX_RELATED = 300
CACHE_TTL = 20.0
_CACHE: Dict[Tuple[str, str], Tuple[float, Dict[str, Any]]] = {}
_LOCK = threading.Lock()


def _is_hash(value: Any) -> bool:
    text = str(value or "").strip().lower()
    return len(text) == 64 and all(ch in "0123456789abcdef" for ch in text)


def _title_from_meta(meta: Dict[str, Any]) -> str:
    tags: List[str] = []
    services = meta.get("tags")
    if isinstance(services, dict):
        for service in services.values():
            if not isinstance(service, dict):
                continue
            for key in ("display_tags", "storage_tags"):
                groups = service.get(key)
                if isinstance(groups, dict):
                    for values in groups.values():
                        if isinstance(values, list):
                            tags.extend(str(v) for v in values)
    for tag in tags:
        if tag.lower().startswith("title:"):
            value = tag.split(":", 1)[1].strip()
            if value:
                return value
    return ""


def _notes_from_meta(meta: Dict[str, Any]) -> List[Dict[str, Any]]:
    notes = meta.get("notes")
    out: List[Dict[str, Any]] = []
    if isinstance(notes, dict):
        for name, content in notes.items():
            label = str(name or "").strip()
            if not label:
                continue
            out.append({"name": label, "content": str(content if content is not None else "")})
    out.sort(key=lambda item: item["name"].lower())
    return out


def parse_relationships(payload: Any, file_hash: str) -> Dict[str, Any]:
    """Normalize Hydrus get_file_relationships output for one hash."""
    result: Dict[str, Any] = {"is_king": False, "king": "", "groups": []}
    if not isinstance(payload, dict):
        return result
    rels = payload.get("file_relationships")
    if not isinstance(rels, dict):
        return result
    entry = rels.get(file_hash)
    if not isinstance(entry, dict):
        # Some responses key by the only hash present.
        values = [v for v in rels.values() if isinstance(v, dict)]
        entry = values[0] if len(values) == 1 else {}
    king = str(entry.get("king") or "").strip().lower()
    result["king"] = king if _is_hash(king) else ""
    result["is_king"] = bool(entry.get("is_king")) or (bool(result["king"]) and result["king"] == file_hash)
    for key, kind, label in RELATION_KINDS:
        raw = entry.get(key)
        hashes: List[str] = []
        if isinstance(raw, list):
            for value in raw:
                h = str(value or "").strip().lower()
                if _is_hash(h) and h not in hashes:
                    hashes.append(h)
        # A lone self entry is not a relationship.
        others = [h for h in hashes if h != file_hash]
        if not others:
            continue
        if file_hash not in hashes:
            hashes.insert(0, file_hash)
        result["groups"].append({"kind": kind, "label": label, "hashes": hashes[:MAX_RELATED], "count": len(others)})
    return result


def _fetch_meta(client: Any, hashes: List[str], include_notes: bool) -> Dict[str, Dict[str, Any]]:
    if not hashes:
        return {}
    query: Dict[str, Any] = {
        "hashes": json.dumps(hashes),
        "include_service_keys_to_tags": "true",
    }
    if include_notes:
        query["include_notes"] = "true"
    payload = client._get("/get_files/file_metadata", query=query)
    out: Dict[str, Dict[str, Any]] = {}
    items = payload.get("metadata") if isinstance(payload, dict) else None
    if isinstance(items, list):
        for meta in items:
            if isinstance(meta, dict):
                h = str(meta.get("hash") or "").strip().lower()
                if h:
                    out[h] = meta
    return out


def build_details_extras(backend: Any, file_hash: str, instance: str = "") -> Dict[str, Any]:
    file_hash = str(file_hash or "").strip().lower()
    if not _is_hash(file_hash):
        raise ValueError("A 64-character file hash is required.")
    cache_key = (str(instance or getattr(backend, "NAME", "") or ""), file_hash)
    now = time.monotonic()
    with _LOCK:
        cached = _CACHE.get(cache_key)
        if cached and now - cached[0] < CACHE_TTL:
            return dict(cached[1])

    client = getattr(backend, "_client", None)
    if client is None:
        raise RuntimeError("Hydrus client unavailable.")

    notes: List[Dict[str, Any]] = []
    notes_error = ""
    try:
        meta = _fetch_meta(client, [file_hash], include_notes=True).get(file_hash) or {}
        notes = _notes_from_meta(meta)
    except Exception as exc:
        notes_error = str(exc)

    relations: Dict[str, Any] = {"supported": True, "is_king": False, "king": "", "groups": []}
    try:
        payload = client.get_file_relationships(file_hash)
        parsed = parse_relationships(payload, file_hash)
        related: List[str] = []
        for group in parsed["groups"]:
            for h in group["hashes"]:
                if h not in related:
                    related.append(h)
        if parsed["king"] and parsed["groups"] and parsed["king"] not in related:
            related.append(parsed["king"])
        info: Dict[str, Dict[str, Any]] = {}
        if related:
            try:
                info = _fetch_meta(client, related[:MAX_RELATED], include_notes=False)
            except Exception:
                info = {}
        groups = []
        for group in parsed["groups"]:
            items = []
            for h in group["hashes"]:
                meta = info.get(h) or {}
                items.append({
                    "hash": h,
                    "title": _title_from_meta(meta),
                    "ext": str(meta.get("ext") or ""),
                    "mime": str(meta.get("mime") or ""),
                    "is_king": bool(parsed["king"]) and h == parsed["king"],
                    "is_self": h == file_hash,
                })
            # King first, then the current file, then the rest.
            items.sort(key=lambda item: (not item["is_king"], not item["is_self"]))
            groups.append({"kind": group["kind"], "label": group["label"], "count": group["count"], "items": items})
        relations.update({"is_king": parsed["is_king"], "king": parsed["king"], "groups": groups})
    except Exception as exc:
        relations = {"supported": False, "is_king": False, "king": "", "groups": [], "error": str(exc)}

    result = {
        "ok": True,
        "supported": True,
        "hash": file_hash,
        "instance": str(instance or getattr(backend, "NAME", "") or ""),
        "notes": notes,
        "relations": relations,
    }
    if notes_error:
        result["notes_error"] = notes_error
    with _LOCK:
        _CACHE[cache_key] = (now, dict(result))
        if len(_CACHE) > 200:
            for key in sorted(_CACHE, key=lambda k: _CACHE[k][0])[:100]:
                _CACHE.pop(key, None)
    return result


def fetch_thumbnail(backend: Any, file_hash: str) -> Tuple[bytes, str]:
    file_hash = str(file_hash or "").strip().lower()
    if not _is_hash(file_hash):
        raise ValueError("A 64-character file hash is required.")
    client = getattr(backend, "_client", None)
    if client is None:
        raise RuntimeError("Hydrus client unavailable.")
    import httpx

    headers: Dict[str, str] = {}
    if getattr(client, "_session_key", None):
        headers["Hydrus-Client-API-Session-Key"] = client._session_key
    elif getattr(client, "access_key", ""):
        headers["Hydrus-Client-API-Access-Key"] = client.access_key
    url = client.thumbnail_url(file_hash)
    response = httpx.get(url, headers=headers, timeout=15.0)
    if response.status_code == 404:
        raise FileNotFoundError("No thumbnail for this file.")
    response.raise_for_status()
    return response.content, str(response.headers.get("content-type") or "image/jpeg")


def clear_cache() -> None:
    with _LOCK:
        _CACHE.clear()
