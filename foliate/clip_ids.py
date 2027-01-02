"""Hydrus file ids for screen clips, so a clip can still be found if a hash lookup fails.

Clip references store the clip's sha256 (clip and hash) and its Hydrus file_id.
The clip's own "screen clip" note also stores the source book's hash and file id.
Older records without ids are filled in when they are read (in memory) and
written back on the next save.
"""
from __future__ import annotations

import re
from typing import Any, Dict, Iterable, List, Optional

_HASH_RE = re.compile(r"^[0-9a-f]{64}$")


def clean_hash(value: Any) -> str:
    text = str(value or "").strip().lower()
    return text if _HASH_RE.match(text) else ""


def clean_id(value: Any) -> Optional[int]:
    if isinstance(value, bool):
        return None
    try:
        number = int(str(value).strip())
    except (TypeError, ValueError):
        return None
    return number if number > 0 else None


def _client(backend: Any) -> Any:
    return getattr(backend, "_client", None) if backend is not None else None


def _rows(payload: Any) -> List[Dict[str, Any]]:
    items = payload.get("metadata") if isinstance(payload, dict) else None
    return [m for m in items if isinstance(m, dict)] if isinstance(items, list) else []


def lookup_by_hashes(backend: Any, hashes: Iterable[str]) -> Dict[str, Dict[str, Any]]:
    """One metadata request for all hashes. Returns hash -> {hash, file_id}."""
    wanted = sorted({h for h in (clean_hash(x) for x in hashes) if h})
    client = _client(backend)
    if not wanted or client is None or not hasattr(client, "fetch_file_metadata"):
        return {}
    try:
        payload = client.fetch_file_metadata(hashes=wanted, include_service_keys_to_tags=False)
    except Exception:
        return {}
    out: Dict[str, Dict[str, Any]] = {}
    for meta in _rows(payload):
        h = clean_hash(meta.get("hash"))
        if h:
            out[h] = {"hash": h, "file_id": clean_id(meta.get("file_id"))}
    return out


def lookup_by_ids(backend: Any, ids: Iterable[Any]) -> Dict[int, Dict[str, Any]]:
    wanted = sorted({i for i in (clean_id(x) for x in ids) if i})
    client = _client(backend)
    if not wanted or client is None or not hasattr(client, "fetch_file_metadata"):
        return {}
    try:
        payload = client.fetch_file_metadata(file_ids=wanted, include_service_keys_to_tags=False)
    except Exception:
        return {}
    out: Dict[int, Dict[str, Any]] = {}
    for meta in _rows(payload):
        fid = clean_id(meta.get("file_id"))
        h = clean_hash(meta.get("hash"))
        if fid and h:
            out[fid] = {"hash": h, "file_id": fid}
    return out


def resolve_clip(backend: Any, clip_hash: Any = "", file_id: Any = None) -> Dict[str, Any]:
    """Find a clip by hash, falling back to its file id (or the reverse)."""
    h = clean_hash(clip_hash)
    fid = clean_id(file_id)
    if h:
        found = lookup_by_hashes(backend, [h]).get(h)
        if found:
            return found
    if fid:
        found = lookup_by_ids(backend, [fid]).get(fid)
        if found:
            return found
    return {"hash": h, "file_id": fid}


def clip_hash_of(entry: Dict[str, Any]) -> str:
    return clean_hash(entry.get("clip")) or clean_hash(entry.get("hash"))


def backfill_state(backend: Any, state: Dict[str, Any]) -> bool:
    """Fill missing clip hash/file_id in a bookmarks state. Returns True if changed."""
    annotations = state.get("annotations") if isinstance(state, dict) else None
    if not isinstance(annotations, list):
        return False
    clips = [a for a in annotations if isinstance(a, dict) and a.get("type") == "clip"]
    if not clips:
        return False
    changed = False
    need_hash = [clean_id(a.get("file_id")) for a in clips if not clip_hash_of(a) and clean_id(a.get("file_id"))]
    by_id = lookup_by_ids(backend, need_hash) if need_hash else {}
    for a in clips:
        if not clip_hash_of(a):
            found = by_id.get(clean_id(a.get("file_id")) or 0)
            if found:
                a["clip"] = found["hash"]
                changed = True
        h = clip_hash_of(a)
        if h and a.get("clip") != h:
            a["clip"] = h
            changed = True
        if h and a.get("hash") != h:
            a["hash"] = h
            changed = True
    missing = [clip_hash_of(a) for a in clips if clip_hash_of(a) and not clean_id(a.get("file_id"))]
    by_hash = lookup_by_hashes(backend, missing) if missing else {}
    for a in clips:
        if clean_id(a.get("file_id")):
            continue
        found = by_hash.get(clip_hash_of(a))
        if found and found.get("file_id"):
            a["file_id"] = found["file_id"]
            changed = True
    return changed


def backfill_clip_note(backend: Any, note: Dict[str, Any], clip_hash: str) -> bool:
    changed = False
    ids = {
        "hash": clean_hash(note.get("hash")) or clean_hash(clip_hash),
        "file_id": clean_id(note.get("file_id")),
        "source": clean_hash(note.get("source")),
        "source_file_id": clean_id(note.get("source_file_id")),
    }
    if not ids["hash"] and ids["file_id"]:
        found = lookup_by_ids(backend, [ids["file_id"]]).get(ids["file_id"])
        if found:
            ids["hash"] = found["hash"]
    if not ids["source"] and ids["source_file_id"]:
        found = lookup_by_ids(backend, [ids["source_file_id"]]).get(ids["source_file_id"])
        if found:
            ids["source"] = found["hash"]
    wanted = []
    if ids["hash"] and not ids["file_id"]:
        wanted.append(ids["hash"])
    if ids["source"] and not ids["source_file_id"]:
        wanted.append(ids["source"])
    found = lookup_by_hashes(backend, wanted) if wanted else {}
    if ids["hash"] and not ids["file_id"] and found.get(ids["hash"], {}).get("file_id"):
        ids["file_id"] = found[ids["hash"]]["file_id"]
    if ids["source"] and not ids["source_file_id"] and found.get(ids["source"], {}).get("file_id"):
        ids["source_file_id"] = found[ids["source"]]["file_id"]
    for key, value in ids.items():
        if value and note.get(key) != value:
            note[key] = value
            changed = True
    return changed
