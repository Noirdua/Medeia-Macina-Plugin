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
    raw_king = entry.get("king")
    king = raw_king.strip().lower() if isinstance(raw_king, str) else ""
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

    # Hydrus reports the king of the file's duplicate group. Alternate files have
    # no common king, and a file without duplicates is only king of itself.
    duplicates = next((g for g in result["groups"] if g["kind"] == "duplicates"), None)
    if duplicates and _is_hash(king) and king in duplicates["hashes"]:
        result["king"] = king
        result["is_king"] = king == file_hash
    return result


def _active_tags(meta: Dict[str, Any]) -> List[str]:
    out: List[str] = []
    seen = set()
    services = meta.get("tags")
    if not isinstance(services, dict):
        return out
    for service in services.values():
        if not isinstance(service, dict):
            continue
        for key in ("display_tags", "storage_tags"):
            groups = service.get(key)
            if not isinstance(groups, dict):
                continue
            for status, values in groups.items():
                # Hydrus status 1 means a deleted tag.
                if str(status) == "1" or not isinstance(values, list):
                    continue
                for value in values:
                    tag = str(value).strip().lower()
                    if tag and tag not in seen:
                        seen.add(tag)
                        out.append(tag)
    return out


def _clip_info(meta: Dict[str, Any]) -> Optional[Dict[str, str]]:
    if not isinstance(meta, dict):
        return None
    tags = _active_tags(meta)
    notes = meta.get("notes")
    note: Dict[str, Any] = {}
    if isinstance(notes, dict):
        raw = notes.get("screen clip")
        if isinstance(raw, dict):
            note = raw
        elif isinstance(raw, str) and raw.strip():
            try:
                loaded = json.loads(raw)
                if isinstance(loaded, dict):
                    note = loaded
            except ValueError:
                pass

    sources = [tag.split(":", 1)[1].strip() for tag in tags if tag.startswith("clip-of:")]
    sources = [source for source in sources if _is_hash(source)]
    note_source = note.get("source")
    note_source = note_source.strip().lower() if isinstance(note_source, str) else ""
    if not _is_hash(note_source):
        note_source = ""
    if not sources and not note_source:
        return None

    result: Dict[str, str] = {}
    for source in [*sources, *([note_source] if note_source else [])]:
        page = ""
        if source == note_source and note.get("page") not in (None, ""):
            page = str(note.get("page")).strip()
        if not page:
            page = next((tag.split(":", 1)[1].strip() for tag in tags if tag.startswith("clip-page:")), "")
        location = next((tag.split(":", 1)[1].strip() for tag in tags if tag.startswith("clip-location:")), "")
        label = "Clip"
        if page:
            label += " · p." + page[:30]
        elif location:
            label += " · " + location[:30]
        result[source] = label
    return result


def _clip_label(item_hash: str, item_clips: Optional[Dict[str, str]], file_hash: str,
                current_clips: Optional[Dict[str, str]]) -> Tuple[str, str]:
    if item_hash == file_hash:
        return "", ""
    if item_clips and file_hash in item_clips:
        return "clip", item_clips[file_hash]
    if current_clips and item_hash in current_clips:
        return "source", "Source"
    return "", ""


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



def _enrich_note_ids(backend: Any, file_hash: str, notes: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Fill missing clip hash/file ids in memory for display. The next save persists them."""
    out = []
    for note in notes:
        name = str(note.get("name") or "").strip().lower()
        content = str(note.get("content") or "")
        try:
            if name == "bookmarks":
                try:
                    from plugins.foliate.bookmarks import format_note, parse_note
                    from plugins.foliate.clip_ids import backfill_state
                    from plugins.foliate.delete_cleanup import prune_missing_clips
                except ImportError:
                    from foliate.bookmarks import format_note, parse_note
                    from foliate.clip_ids import backfill_state
                    from foliate.delete_cleanup import prune_missing_clips
                state = parse_note(content)
                if state is not None:
                    backfill_state(backend, state)
                    prune_missing_clips(backend, state)
                    note = {**note, "content": format_note(state)}
            elif name == "screen clip":
                try:
                    from plugins.foliate.clip_ids import backfill_clip_note
                except ImportError:
                    from foliate.clip_ids import backfill_clip_note
                data = json.loads(content)
                if isinstance(data, dict):
                    backfill_clip_note(backend, data, file_hash)
                    note = {**note, "content": json.dumps(data, ensure_ascii=False, indent=2) + "\n"}
        except Exception:
            pass
        out.append(note)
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
    current_meta: Dict[str, Any] = {}
    notes_error = ""
    try:
        meta = _fetch_meta(client, [file_hash], include_notes=True).get(file_hash) or {}
        current_meta = meta
        notes = _notes_from_meta(meta)
        notes = _enrich_note_ids(backend, file_hash, notes)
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
                # Include notes in the same batch to recognize screen clips.
                info = _fetch_meta(client, related[:MAX_RELATED], include_notes=True)
            except Exception:
                info = {}
        current_clips = _clip_info(current_meta)
        clip_infos = {h: _clip_info(m) for h, m in info.items()}
        groups = []
        for group in parsed["groups"]:
            items = []
            for h in group["hashes"]:
                meta = info.get(h) or {}
                clip_role, clip_label = _clip_label(h, clip_infos.get(h), file_hash, current_clips)
                item = {
                    "hash": h,
                    "title": _title_from_meta(meta),
                    "ext": str(meta.get("ext") or ""),
                    "mime": str(meta.get("mime") or ""),
                    "is_king": group["kind"] == "duplicates" and bool(parsed["king"]) and h == parsed["king"],
                    "is_self": h == file_hash,
                }
                if clip_role:
                    item["clip_role"] = clip_role
                    item["clip_label"] = clip_label
                items.append(item)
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
