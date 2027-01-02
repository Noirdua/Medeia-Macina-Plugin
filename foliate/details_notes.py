"""Edit or delete one named Hydrus note from the details page."""
from __future__ import annotations

import re
from typing import Any, Dict

_HASH_RE = re.compile(r"^[0-9a-f]{64}$")
PROTECTED = {"bookmarks"}
MAX_NOTE = 200000


class NotesError(Exception):
    def __init__(self, message: str, status: int = 400) -> None:
        super().__init__(message)
        self.status = status


def _target(file_hash: str, instance: str):
    h = str(file_hash or "").strip().lower()
    if not _HASH_RE.match(h):
        raise NotesError("A 64-character file hash is required.")
    from .bookmarks import _hydrus_backend
    backend = _hydrus_backend(instance)
    if backend is None:
        raise NotesError("Hydrus is not available for this instance.", 404)
    return h, backend


def _name(name: Any) -> str:
    text = str(name or "").strip()
    if not text:
        raise NotesError("A note name is required.")
    if len(text) > 200:
        raise NotesError("Note name is too long.")
    return text


def set_named_note(*, file_hash: str, instance: str = "", name: str = "", text: Any = "") -> Dict[str, Any]:
    h, backend = _target(file_hash, instance)
    note_name = _name(name)
    if note_name.lower() in PROTECTED:
        raise NotesError('The "bookmarks" note is edited one entry at a time.')
    body = str(text if text is not None else "")
    if len(body) > MAX_NOTE:
        raise NotesError("Note is too long.")
    if not hasattr(backend, "set_note"):
        raise NotesError("This Hydrus backend cannot write notes.", 404)
    if not backend.set_note(h, note_name, body):
        raise NotesError("Hydrus did not accept the note.", 502)
    return {"ok": True, "saved": True, "name": note_name}


def delete_named_note(*, file_hash: str, instance: str = "", name: str = "") -> Dict[str, Any]:
    h, backend = _target(file_hash, instance)
    note_name = _name(name)
    if not hasattr(backend, "delete_note"):
        raise NotesError("This Hydrus backend cannot delete notes.", 404)
    if not backend.delete_note(h, note_name):
        raise NotesError("Hydrus did not delete the note.", 502)
    return {"ok": True, "deleted": True, "name": note_name}
