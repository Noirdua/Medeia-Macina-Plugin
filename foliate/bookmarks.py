"""Reader bookmarks stored in the Hydrus note "bookmarks".

The Medeia ebook reader keeps bookmarks and the last-read position for a Hydrus
book in a note named "bookmarks". The note is readable JSON:

    {
      "version": 1,
      "bookmarks": [
        {"id": "b1", "location": "epubcfi(/6/4!/4/2/2)", "label": "Chapter 2 - ...",
         "page": 12, "fraction": 0.31, "created": "2026-12-31T20:00:00Z",
         "updated": "2026-12-31T20:00:00Z"}
      ],
      "deleted": {"b0": "2026-12-31T21:00:00Z"},
      "position": {"location": "epubcfi(...)", "label": "Page 12", "fraction": 0.3,
                   "updated": "2026-12-31T21:05:00Z"}
    }

"deleted" holds tombstones so a bookmark deleted on one device is not brought
back by another device that still has it. When saving, the incoming state is
merged with whatever is in the note: per bookmark id (and per tombstone) the
newest "updated" time wins, and the newest "position" wins. Other notes on the
file are never touched.
"""

from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from typing import Any, Dict, Optional

NOTE_NAME = "bookmarks"
FORMAT_VERSION = 1
SCHEMA_VERSION = 2  # adds "annotations" (reading notes and highlights)
MAX_ANNOTATIONS = 2000
MAX_TEXT = 20000
EXPORT_NOTE_NAME = "reading notes"
ANNOTATION_TYPES = ("note", "highlight", "clip")
MAX_BOOKMARKS = 2000
MAX_LOCATION = 4000
MAX_LABEL = 300
_HASH_RE = re.compile(r"^[0-9a-f]{64}$")


class BookmarksError(Exception):
    def __init__(self, message: str, *, status: int = 400) -> None:
        super().__init__(message)
        self.status = status


def empty_state() -> Dict[str, Any]:
    return {"version": FORMAT_VERSION, "bookmarks": [], "deleted": {}, "position": None}


def _text(value: Any, limit: int) -> str:
    return str(value if value is not None else "").strip()[:limit]


def _time(value: Any) -> str:
    text = _text(value, 40)
    return text


def _time_key(value: Any) -> float:
    text = _time(value)
    if not text:
        return 0.0
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return 0.0
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.timestamp()


def _fraction(value: Any) -> Optional[float]:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if number != number:
        return None
    return max(0.0, min(1.0, number))


def normalize_bookmark(raw: Any) -> Optional[Dict[str, Any]]:
    if not isinstance(raw, dict):
        return None
    ident = _text(raw.get("id"), 80)
    location = _text(raw.get("location"), MAX_LOCATION)
    if not ident or not location:
        return None
    item: Dict[str, Any] = {
        "id": ident,
        "location": location,
        "label": _text(raw.get("label"), MAX_LABEL),
        "created": _time(raw.get("created")),
        "updated": _time(raw.get("updated")) or _time(raw.get("created")),
    }
    page = raw.get("page")
    if isinstance(page, (int, float)) and not isinstance(page, bool):
        item["page"] = int(page)
    elif isinstance(page, str) and page.strip():
        item["page"] = page.strip()[:40]
    fraction = _fraction(raw.get("fraction"))
    if fraction is not None:
        item["fraction"] = round(fraction, 6)
    kind = _text(raw.get("kind"), 20)
    if kind:
        item["kind"] = kind
    return item


def normalize_position(raw: Any) -> Optional[Dict[str, Any]]:
    if not isinstance(raw, dict):
        return None
    location = _text(raw.get("location"), MAX_LOCATION)
    if not location:
        return None
    item: Dict[str, Any] = {
        "location": location,
        "label": _text(raw.get("label"), MAX_LABEL),
        "updated": _time(raw.get("updated")),
    }
    fraction = _fraction(raw.get("fraction"))
    if fraction is not None:
        item["fraction"] = round(fraction, 6)
    return item


def normalize_state(raw: Any) -> Dict[str, Any]:
    state = empty_state()
    if not isinstance(raw, dict):
        return state
    seen = set()
    for entry in raw.get("bookmarks") or []:
        item = normalize_bookmark(entry)
        if item is None or item["id"] in seen:
            continue
        seen.add(item["id"])
        state["bookmarks"].append(item)
        if len(state["bookmarks"]) >= MAX_BOOKMARKS:
            break
    deleted = raw.get("deleted")
    if isinstance(deleted, dict):
        for key, value in deleted.items():
            ident = _text(key, 80)
            if ident:
                state["deleted"][ident] = _time(value)
    state["position"] = normalize_position(raw.get("position"))
    annotations = raw.get("annotations")
    if isinstance(annotations, list):
        state["annotations"] = []
        seen_ann = set()
        for entry in annotations:
            item = normalize_annotation(entry)
            if item is None or item["id"] in seen_ann:
                continue
            seen_ann.add(item["id"])
            state["annotations"].append(item)
            if len(state["annotations"]) >= MAX_ANNOTATIONS:
                break
        state["version"] = SCHEMA_VERSION
    return state


def normalize_annotation(raw: Any) -> Optional[Dict[str, Any]]:
    if not isinstance(raw, dict):
        return None
    ident = _text(raw.get("id"), 80)
    location = _text(raw.get("location"), MAX_LOCATION)
    if not ident or not location:
        return None
    kind = _text(raw.get("type"), 20).lower()
    if kind not in ANNOTATION_TYPES:
        kind = "note"
    item: Dict[str, Any] = {
        "id": ident,
        "type": kind,
        "location": location,
        "label": _text(raw.get("label"), MAX_LABEL),
        "text": str(raw.get("text") if raw.get("text") is not None else "")[:MAX_TEXT],
        "created": _time(raw.get("created")),
        "updated": _time(raw.get("updated")) or _time(raw.get("created")),
    }
    quote = str(raw.get("quote") if raw.get("quote") is not None else "").strip()[:2000]
    if quote:
        item["quote"] = quote
    color = _text(raw.get("color"), 20)
    if color:
        item["color"] = color
    fraction = _fraction(raw.get("fraction"))
    if fraction is not None:
        item["fraction"] = round(fraction, 6)
    book_kind = _text(raw.get("kind"), 20)
    if book_kind:
        item["kind"] = book_kind
    clip = _text(raw.get("clip"), 64).lower() or _text(raw.get("hash"), 64).lower()
    if clip:
        item["clip"] = clip
    if kind == "clip" or clip:
        clip_hash = _text(raw.get("hash"), 64).lower() or clip
        if clip_hash:
            item["hash"] = clip_hash
        file_id = raw.get("file_id")
        if not isinstance(file_id, bool):
            try:
                file_id = int(str(file_id).strip())
            except (TypeError, ValueError):
                file_id = 0
            if file_id > 0:
                item["file_id"] = file_id
    page = _text(raw.get("page"), 40)
    if page:
        item["page"] = page
    return item


def parse_note(text: str) -> Optional[Dict[str, Any]]:
    """Parse a bookmarks note. Returns None when the note is not our JSON."""
    body = str(text or "").strip()
    if not body:
        return empty_state()
    try:
        data = json.loads(body)
    except ValueError:
        return None
    if not isinstance(data, dict) or not isinstance(data.get("bookmarks", []), list):
        return None
    return normalize_state(data)


def _merge_annotations(stored, incoming, stored_has: bool, incoming_has: bool):
    """Merge annotations. None means neither side has any (keep version 1 output)."""
    if not stored_has and not incoming_has:
        return None
    if not incoming_has:
        return list(stored.get("annotations") or [])
    deleted = {}
    for source in (stored, incoming):
        for ident, when in (source.get("deleted") or {}).items():
            if ident not in deleted or _time_key(when) >= _time_key(deleted[ident]):
                deleted[ident] = when
    items: Dict[str, Dict[str, Any]] = {}
    for entry in list(stored.get("annotations") or []) + list(incoming.get("annotations") or []):
        current = items.get(entry["id"])
        if current is None or _time_key(entry["updated"]) >= _time_key(current["updated"]):
            items[entry["id"]] = entry
    kept = []
    for ident, entry in items.items():
        gone = deleted.get(ident)
        if gone is not None and _time_key(gone) >= _time_key(entry["updated"]):
            continue
        kept.append(entry)
    kept.sort(key=lambda item: (_time_key(item.get("created")), item["id"]))
    return kept[:MAX_ANNOTATIONS]


def _keep_clip_ids(winner: Dict[str, Any], other: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """A newer clip record from an older client may lack hash/file_id; keep the stored ones."""
    if not isinstance(other, dict) or winner.get("type") != "clip":
        return winner
    win_hash = winner.get("clip") or winner.get("hash")
    other_hash = other.get("clip") or other.get("hash")
    if win_hash and other_hash and win_hash != other_hash:
        return winner
    merged = dict(winner)
    for key in ("clip", "hash", "file_id"):
        if not merged.get(key) and other.get(key):
            merged[key] = other[key]
    return merged


def merge_states(
    stored: Dict[str, Any],
    incoming: Dict[str, Any],
    *,
    stored_has_annotations: Optional[bool] = None,
    incoming_has_annotations: Optional[bool] = None,
) -> Dict[str, Any]:
    """Merge two states: newest update wins per bookmark/annotation id and tombstone.

    A client that does not know about annotations (older reader) sends no
    "annotations" key; in that case the stored annotations are kept as they are.
    """
    stored_has = isinstance(stored, dict) and isinstance(stored.get("annotations"), list) if stored_has_annotations is None else stored_has_annotations
    incoming_has = isinstance(incoming, dict) and isinstance(incoming.get("annotations"), list) if incoming_has_annotations is None else incoming_has_annotations
    stored = normalize_state(stored)
    incoming = normalize_state(incoming)
    deleted: Dict[str, str] = dict(stored["deleted"])
    for ident, when in incoming["deleted"].items():
        if ident not in deleted or _time_key(when) >= _time_key(deleted[ident]):
            deleted[ident] = when
    items: Dict[str, Dict[str, Any]] = {}
    for entry in stored["bookmarks"] + incoming["bookmarks"]:
        current = items.get(entry["id"])
        if current is None or _time_key(entry["updated"]) >= _time_key(current["updated"]):
            items[entry["id"]] = entry
    kept = []
    for ident, entry in items.items():
        gone = deleted.get(ident)
        if gone is not None and _time_key(gone) >= _time_key(entry["updated"]):
            continue
        kept.append(entry)
    kept.sort(key=lambda item: (_time_key(item.get("created")), item["id"]))
    annotation_items = {}
    for entry in list(stored.get("annotations") or []) + list(incoming.get("annotations") or []):
        current = annotation_items.get(entry["id"])
        if current is None:
            annotation_items[entry["id"]] = entry
        elif _time_key(entry["updated"]) >= _time_key(current["updated"]):
            annotation_items[entry["id"]] = _keep_clip_ids(entry, current)
        else:
            annotation_items[entry["id"]] = _keep_clip_ids(current, entry)
    # Drop tombstones that a newer re-add has superseded, keep the rest bounded.
    deleted = {
        ident: when
        for ident, when in deleted.items()
        if (ident not in items or _time_key(when) >= _time_key(items[ident]["updated"]))
        and (ident not in annotation_items or _time_key(when) >= _time_key(annotation_items[ident]["updated"]))
    }
    merged_annotations = _merge_annotations(stored, incoming, stored_has, incoming_has)
    position = stored["position"]
    other = incoming["position"]
    if other is not None and (position is None or _time_key(other["updated"]) >= _time_key(position["updated"])):
        position = other
    result = {
        "version": FORMAT_VERSION,
        "bookmarks": kept[:MAX_BOOKMARKS],
        "deleted": deleted,
        "position": position,
    }
    if merged_annotations is not None:
        result["version"] = SCHEMA_VERSION
        result["annotations"] = merged_annotations
    return result


def format_note(state: Dict[str, Any]) -> str:
    return json.dumps(state, ensure_ascii=False, indent=2) + "\n"


def _hydrus_backend(instance: str):
    from PluginCore.registry import get_plugin
    from SYS.config import load_config

    try:
        hydrus = get_plugin("hydrusnetwork", load_config())
    except Exception:
        hydrus = None
    if hydrus is None:
        return None
    try:
        _, backend = hydrus.resolve_backend(instance or None)
    except Exception:
        return None
    return backend


def _clean_hash(file_hash: str) -> str:
    value = str(file_hash or "").strip().lower()
    if not _HASH_RE.match(value):
        raise BookmarksError("Bookmarks in Hydrus only work for Hydrus files (a 64-character hash is required).")
    return value


def _unavailable(reason: str) -> Dict[str, Any]:
    return {
        "ok": True,
        "available": False,
        "note": NOTE_NAME,
        "data": empty_state(),
        "message": reason,
    }


def load_bookmarks(*, file_hash: str, instance: str = "") -> Dict[str, Any]:
    file_hash = _clean_hash(file_hash)
    backend = _hydrus_backend(instance)
    if backend is None or not hasattr(backend, "get_note"):
        return _unavailable("Hydrus is not available; bookmarks are kept on this device only.")
    try:
        notes = backend.get_note(file_hash) or {}
    except Exception as exc:
        return _unavailable(f"Could not read Hydrus notes: {exc}")
    text = str(notes.get(NOTE_NAME) or "") if isinstance(notes, dict) else ""
    state = parse_note(text)
    if state is not None:
        # Fill missing clip ids in memory only; the next save writes them.
        try:
            from .clip_ids import backfill_state
            backfill_state(backend, state)
        except Exception:
            pass
        try:
            from .delete_cleanup import prune_missing_clips
            prune_missing_clips(backend, state)
        except Exception:
            pass
    if state is None:
        return {
            "ok": True,
            "available": False,
            "note": NOTE_NAME,
            "data": empty_state(),
            "message": 'This file already has a "bookmarks" note that was not written by the reader, so it is left unchanged.',
        }
    return {"ok": True, "available": True, "note": NOTE_NAME, "exists": bool(text.strip()), "data": state}


def save_bookmarks(*, file_hash: str, instance: str = "", data: Any = None) -> Dict[str, Any]:
    file_hash = _clean_hash(file_hash)
    if isinstance(data, str):
        try:
            data = json.loads(data)
        except ValueError as exc:
            raise BookmarksError("Bookmarks data must be a JSON object.") from exc
    if not isinstance(data, dict):
        raise BookmarksError("Bookmarks data must be a JSON object.")
    backend = _hydrus_backend(instance)
    if backend is None or not hasattr(backend, "get_note") or not hasattr(backend, "set_note"):
        return _unavailable("Hydrus is not available; bookmarks are kept on this device only.")
    try:
        notes = backend.get_note(file_hash) or {}
    except Exception as exc:
        return _unavailable(f"Could not read Hydrus notes: {exc}")
    text = str(notes.get(NOTE_NAME) or "") if isinstance(notes, dict) else ""
    stored = parse_note(text)
    if stored is None:
        return {
            "ok": True,
            "available": False,
            "saved": False,
            "note": NOTE_NAME,
            "data": normalize_state(data),
            "message": 'This file already has a "bookmarks" note that was not written by the reader, so it is left unchanged.',
        }
    merged = merge_states(stored, data, incoming_has_annotations=isinstance(data.get("annotations"), list))
    if data.get("position_deleted") and merged.get("position") is not None:
        if _time_key(data.get("position_deleted")) >= _time_key(merged["position"].get("updated")):
            merged["position"] = None
    try:
        from .clip_ids import backfill_state
        backfill_state(backend, merged)
    except Exception:
        pass
    try:
        from .delete_cleanup import prune_missing_clips
        prune_missing_clips(backend, merged)
    except Exception:
        pass
    body = format_note(merged)
    if body.strip() != text.strip():
        try:
            ok = backend.set_note(file_hash, NOTE_NAME, body)
        except Exception as exc:
            raise BookmarksError(f"Could not save the Hydrus note: {exc}", status=502) from exc
        if not ok:
            raise BookmarksError('Hydrus did not accept the "bookmarks" note.', status=502)
    return {"ok": True, "available": True, "saved": True, "note": NOTE_NAME, "data": merged}


def annotations_markdown(state: Dict[str, Any], title: str = "") -> str:
    """Readable Markdown export of bookmarks, reading notes and highlights."""
    state = normalize_state(state)
    lines = [f"# Reading notes{': ' + title if title else ''}", ""]
    bookmarks = sorted(state["bookmarks"], key=lambda item: item.get("fraction", 0))
    if bookmarks:
        lines += ["## Bookmarks", ""]
        for item in bookmarks:
            where = f" ({round(item['fraction'] * 100)}%)" if "fraction" in item else ""
            lines.append(f"- {item.get('label') or 'Bookmark'}{where}")
        lines.append("")
    annotations = sorted(state.get("annotations") or [], key=lambda item: item.get("fraction", 0))
    highlights = [a for a in annotations if a["type"] == "highlight"]
    notes = [a for a in annotations if a["type"] != "highlight"]
    if highlights:
        lines += ["## Highlights", ""]
        for item in highlights:
            where = f" ({round(item['fraction'] * 100)}%)" if "fraction" in item else ""
            quote = (item.get("quote") or "").replace("\n", " ")
            lines.append(f"- {item.get('label') or 'Highlight'}{where}: \u201c{quote}\u201d" if quote else f"- {item.get('label') or 'Highlight'}{where}")
            if item.get("text"):
                for part in item["text"].splitlines() or [""]:
                    lines.append(f"  - Note: {part}")
        lines.append("")
    if notes:
        lines += ["## Notes", ""]
        for item in notes:
            where = f" ({round(item['fraction'] * 100)}%)" if "fraction" in item else ""
            lines.append(f"### {item.get('label') or 'Note'}{where}")
            lines.append("")
            if item.get("quote"):
                lines.append(f"> {item['quote']}")
                lines.append("")
            lines.append(item.get("text") or "")
            lines.append("")
    if not (bookmarks or highlights or notes):
        lines.append("No bookmarks, highlights or notes yet.")
    return "\n".join(lines).rstrip() + "\n"


def export_annotations(*, file_hash: str, instance: str = "", data: Any = None, title: str = "") -> Dict[str, Any]:
    """Write bookmarks, reading notes and highlights as the Markdown note "reading notes"."""
    file_hash = _clean_hash(file_hash)
    backend = _hydrus_backend(instance)
    if backend is None or not hasattr(backend, "get_note") or not hasattr(backend, "set_note"):
        return {"ok": True, "available": False, "saved": False, "note": EXPORT_NOTE_NAME, "message": "Hydrus is not available, so nothing was exported."}
    try:
        notes = backend.get_note(file_hash) or {}
    except Exception as exc:
        return {"ok": True, "available": False, "saved": False, "note": EXPORT_NOTE_NAME, "message": f"Could not read Hydrus notes: {exc}"}
    text = str(notes.get(NOTE_NAME) or "") if isinstance(notes, dict) else ""
    stored = parse_note(text) or empty_state()
    if isinstance(data, dict):
        state = merge_states(stored, data, incoming_has_annotations=isinstance(data.get("annotations"), list))
    else:
        state = stored
    body = annotations_markdown(state, title)
    try:
        ok = backend.set_note(file_hash, EXPORT_NOTE_NAME, body)
    except Exception as exc:
        raise BookmarksError(f"Could not save the Hydrus note: {exc}", status=502) from exc
    if not ok:
        raise BookmarksError('Hydrus did not accept the "reading notes" note.', status=502)
    return {"ok": True, "available": True, "saved": True, "note": EXPORT_NOTE_NAME, "markdown": body, "message": 'Saved to the Hydrus note "reading notes".'}
