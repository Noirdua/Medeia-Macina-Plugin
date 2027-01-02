"""Keep note links consistent when Hydrus files are deleted.

* Deleting a screen clip removes its entry from the source book's "bookmarks"
  note and writes a tombstone, so another device does not bring it back.
* Deleting a book marks the source as deleted in each kept clip's "screen clip"
  note, or deletes the clips too when asked.
* Lookups are batched, and a cleanup failure never blocks the delete.
"""
from __future__ import annotations

import json
import logging
from datetime import datetime, timezone
from typing import Any, Dict, Iterable, List, Optional, Tuple

from .clip_ids import clean_hash, clean_id

logger = logging.getLogger(__name__)
CLIP_NOTE = "screen clip"
BOOKMARKS_NOTE = "bookmarks"
CLIP_TAG = "clip-of:"


def _now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _backend(instance: str):
    from .bookmarks import _hydrus_backend
    return _hydrus_backend(instance)


def _client(backend: Any) -> Any:
    return getattr(backend, "_client", None) if backend is not None else None


def _meta_batch(backend: Any, *, hashes: Optional[List[str]] = None, ids: Optional[List[int]] = None,
                notes: bool = True, tags: bool = True, status: bool = False) -> List[Dict[str, Any]]:
    client = _client(backend)
    if client is None or not hasattr(client, "fetch_file_metadata"):
        return None
    if not hashes and not ids:
        return []
    kwargs: Dict[str, Any] = {"include_service_keys_to_tags": tags}
    if notes:
        kwargs["include_notes"] = True
    if status:
        kwargs["include_is_trashed"] = True
        kwargs["include_file_services"] = True
    if hashes:
        kwargs["hashes"] = sorted(set(hashes))
    else:
        kwargs["file_ids"] = sorted(set(ids or []))
    try:
        payload = client.fetch_file_metadata(**kwargs)
    except TypeError:
        # Older clients may not accept every flag.
        try:
            payload = client.fetch_file_metadata(**({"hashes": hashes} if hashes else {"file_ids": ids}))
        except Exception:
            return []
    except Exception:
        return None  # lookup failed; callers must not treat this as "missing"
    items = payload.get("metadata") if isinstance(payload, dict) else None
    return [m for m in items if isinstance(m, dict)] if isinstance(items, list) else []


def _notes(meta: Dict[str, Any]) -> Dict[str, str]:
    notes = meta.get("notes")
    if not isinstance(notes, dict):
        return {}
    out = {}
    for name, value in notes.items():
        if isinstance(value, dict):
            value = value.get("note", "")
        out[str(name)] = str(value if value is not None else "")
    return out


def _json(text: Any) -> Optional[Dict[str, Any]]:
    if isinstance(text, dict):
        return text
    try:
        data = json.loads(str(text or ""))
    except ValueError:
        return None
    return data if isinstance(data, dict) else None


def _tags(meta: Dict[str, Any]) -> List[str]:
    found: List[str] = []
    services = meta.get("service_keys_to_tags")
    if isinstance(services, dict):
        for value in services.values():
            if isinstance(value, dict):
                for key in ("storage_tags", "display_tags"):
                    items = value.get(key)
                    if isinstance(items, dict):
                        items = items.get("0") or []
                    if isinstance(items, list):
                        found.extend(str(t) for t in items)
            elif isinstance(value, list):
                found.extend(str(t) for t in value)
    for key in ("tags", "display_tags", "storage_tags"):
        items = meta.get(key)
        if isinstance(items, list):
            found.extend(str(t) for t in items)
    return found


def _clip_sources(meta: Dict[str, Any]) -> Tuple[List[str], Optional[int], Optional[Dict[str, Any]]]:
    note = _json(_notes(meta).get(CLIP_NOTE))
    sources: List[str] = []
    if note:
        src = clean_hash(note.get("source"))
        if src:
            sources.append(src)
    for tag in _tags(meta):
        if tag.startswith(CLIP_TAG):
            src = clean_hash(tag.split(":", 1)[1])
            if src and src not in sources:
                sources.append(src)
    source_id = clean_id(note.get("source_file_id")) if note else None
    return sources, source_id, note


def _gone(meta: Optional[Dict[str, Any]]) -> bool:
    if not meta or meta.get("file_id") is None:
        return True
    if meta.get("is_trashed") is True:
        return True
    if "is_local" in meta and not bool(meta.get("is_local")):
        return True
    services = meta.get("file_services")
    if isinstance(services, dict) and "current" in services:
        current = services.get("current")
        if isinstance(current, dict) and not any(bool(v) for v in current.values()):
            return True
        if isinstance(current, list) and not current:
            return True
    return False


def prune_missing_clips(backend: Any, state: Dict[str, Any]) -> bool:
    """Drop clip annotations whose clip file is gone or trashed (in memory).

    Checks by hash first, then by file id. A failed lookup never prunes.
    """
    annotations = state.get("annotations") if isinstance(state, dict) else None
    if not isinstance(annotations, list):
        return False
    clips = [a for a in annotations if isinstance(a, dict) and a.get("type") == "clip"]
    if not clips:
        return False
    hashes = [h for h in (clean_hash(a.get("clip")) or clean_hash(a.get("hash")) for a in clips) if h]
    by_hash: Dict[str, Dict[str, Any]] = {}
    if hashes:
        rows = _meta_batch(backend, hashes=hashes, notes=False, tags=False, status=True)
        if rows is None:
            return False
        by_hash = {clean_hash(m.get("hash")): m for m in rows if clean_hash(m.get("hash"))}
    changed = False
    suspects: List[Dict[str, Any]] = []
    for a in clips:
        h = clean_hash(a.get("clip")) or clean_hash(a.get("hash"))
        if h and not _gone(by_hash.get(h)):
            continue
        suspects.append(a)
    if not suspects:
        return False
    ids = [clean_id(a.get("file_id")) for a in suspects if clean_id(a.get("file_id"))]
    by_id: Dict[int, Dict[str, Any]] = {}
    if ids:
        id_rows = _meta_batch(backend, ids=ids, notes=False, tags=False, status=True)
        if id_rows is None:
            return False
        by_id = {clean_id(m.get("file_id")): m for m in id_rows if clean_id(m.get("file_id"))}
    gone: List[Dict[str, Any]] = []
    for a in suspects:
        fid = clean_id(a.get("file_id"))
        meta = by_id.get(fid) if fid else None
        if meta is not None and not _gone(meta):
            new_hash = clean_hash(meta.get("hash"))
            if new_hash and new_hash != a.get("clip"):
                a["clip"] = new_hash
                a["hash"] = new_hash
                changed = True
            continue
        gone.append(a)
    if not gone:
        return changed
    gone_keys = {id(a) for a in gone}
    state["annotations"] = [a for a in annotations if id(a) not in gone_keys]
    deleted = state.setdefault("deleted", {})
    stamp = _now()
    for a in gone:
        if a.get("id"):
            deleted[a["id"]] = stamp
    return True


def _remove_clip_refs(backend: Any, book_hash: str, clip_hashes: set, clip_ids: set) -> bool:
    try:
        notes = backend.get_note(book_hash) or {}
    except Exception:
        return False
    text = str(notes.get(BOOKMARKS_NOTE) or "") if isinstance(notes, dict) else ""
    if not text.strip():
        return False
    from .bookmarks import format_note, parse_note
    state = parse_note(text)
    if not state or not isinstance(state.get("annotations"), list):
        return False
    keep = []
    removed = []
    for a in state["annotations"]:
        if isinstance(a, dict) and a.get("type") == "clip":
            h = clean_hash(a.get("clip")) or clean_hash(a.get("hash"))
            fid = clean_id(a.get("file_id"))
            if (h and h in clip_hashes) or (fid and fid in clip_ids):
                removed.append(a)
                continue
        keep.append(a)
    if not removed:
        return False
    state["annotations"] = keep
    stamp = _now()
    for a in removed:
        if a.get("id"):
            state.setdefault("deleted", {})[a["id"]] = stamp
    return bool(backend.set_note(book_hash, BOOKMARKS_NOTE, format_note(state)))


def _clips_of_book(backend: Any, book_hash: str) -> List[str]:
    client = _client(backend)
    found: List[str] = []
    if client is not None and hasattr(client, "search_files"):
        try:
            result = client.search_files([CLIP_TAG + book_hash], return_hashes=True, return_file_ids=False)
            for h in (result or {}).get("hashes") or []:
                h = clean_hash(h)
                if h and h not in found:
                    found.append(h)
        except Exception:
            pass
    try:
        notes = backend.get_note(book_hash) or {}
    except Exception:
        notes = {}
    from .bookmarks import parse_note
    state = parse_note(str(notes.get(BOOKMARKS_NOTE) or "")) if isinstance(notes, dict) else None
    for a in (state or {}).get("annotations") or []:
        if isinstance(a, dict) and a.get("type") == "clip":
            h = clean_hash(a.get("clip")) or clean_hash(a.get("hash"))
            if h and h not in found:
                found.append(h)
    return found


def preview_delete(*, hashes: Iterable[str], instance: str = "") -> Dict[str, Any]:
    """Count screen clips belonging to books about to be deleted."""
    wanted = [h for h in (clean_hash(x) for x in hashes) if h]
    backend = _backend(instance)
    if backend is None or not wanted:
        return {"ok": True, "available": False, "clips": 0, "books": []}
    books = []
    total = 0
    for book in wanted:
        clips = [c for c in _clips_of_book(backend, book) if c not in wanted]
        if clips:
            books.append({"hash": book, "clips": len(clips)})
            total += len(clips)
    return {"ok": True, "available": True, "clips": total, "books": books}


def cleanup_before_delete(hashes: Iterable[str], instance: str = "", *, delete_clips: bool = False,
                          backend: Any = None) -> Dict[str, Any]:
    """Clean note links for files about to be deleted. Never raises."""
    report: Dict[str, Any] = {"ok": True, "cleaned": 0, "clips_deleted": 0, "warnings": []}
    try:
        wanted = [h for h in (clean_hash(x) for x in hashes) if h]
        if not wanted:
            return report
        if backend is None:
            backend = _backend(instance)
        if backend is None or not hasattr(backend, "get_note"):
            return report
        rows = _meta_batch(backend, hashes=wanted, notes=True, tags=True) or []
        by_hash = {clean_hash(m.get("hash")): m for m in rows}
        deleting = set(wanted)
        # 1. Deleted clips: remove their entries from source books.
        per_book: Dict[str, Tuple[set, set]] = {}
        for h in wanted:
            meta = by_hash.get(h)
            if not meta:
                continue
            sources, source_id, _note = _clip_sources(meta)
            if not sources and source_id:
                resolved = _meta_batch(backend, ids=[source_id], notes=False, tags=False) or []
                for m in resolved:
                    src = clean_hash(m.get("hash"))
                    if src:
                        sources.append(src)
            for src in sources:
                if src in deleting:
                    continue
                entry = per_book.setdefault(src, (set(), set()))
                entry[0].add(h)
                fid = clean_id(meta.get("file_id"))
                if fid:
                    entry[1].add(fid)
        for src, (clip_hashes, clip_ids) in per_book.items():
            try:
                if _remove_clip_refs(backend, src, clip_hashes, clip_ids):
                    report["cleaned"] += len(clip_hashes)
            except Exception as exc:
                report["warnings"].append(f"Could not update bookmarks of {src[:12]}: {exc}")
        # 2. Deleted books: handle their clips.
        clip_targets: List[str] = []
        for book in wanted:
            if book in per_book and not _clips_of_book(backend, book):
                continue
            for clip in _clips_of_book(backend, book):
                if clip in deleting or clip in clip_targets:
                    continue
                clip_targets.append(clip)
        if clip_targets and delete_clips:
            client = _client(backend)
            try:
                if client is not None and hasattr(client, "delete_files"):
                    client.delete_files(clip_targets, reason="Deleted with source book from Medeia")
                    report["clips_deleted"] = len(clip_targets)
                else:
                    report["warnings"].append("Could not delete screen clips: Hydrus delete is unavailable.")
            except Exception as exc:
                report["warnings"].append(f"Could not delete screen clips: {exc}")
        elif clip_targets:
            clip_rows = {clean_hash(m.get("hash")): m for m in (_meta_batch(backend, hashes=clip_targets, notes=True, tags=False) or [])}
            for clip in clip_targets:
                note = _json(_notes(clip_rows.get(clip) or {}).get(CLIP_NOTE))
                if note is None:
                    continue
                if note.get("source_deleted"):
                    continue
                note["source_deleted"] = True
                note["source_deleted_at"] = _now()
                try:
                    if backend.set_note(clip, CLIP_NOTE, json.dumps(note, ensure_ascii=False, indent=2) + "\n"):
                        report["cleaned"] += 1
                except Exception as exc:
                    report["warnings"].append(f"Could not mark clip {clip[:12]}: {exc}")
    except Exception as exc:
        logger.warning("Note cleanup before delete failed: %s", exc, exc_info=True)
        report["ok"] = False
        report["warnings"].append(f"Note cleanup failed: {exc}")
    for warning in report["warnings"]:
        logger.warning("Note cleanup before delete: %s", warning)
    return report
