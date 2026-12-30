"""Extract book text and save it to a Hydrus note named "text".

Supported books: PDF (pypdf), EPUB (the XHTML chapters, in spine order), and
DjVu (DjVuLibre's djvutxt). Only Hydrus items are supported because the text is
stored as a Hydrus note.
"""

from __future__ import annotations

import html
import posixpath
import re
import shutil
import subprocess
import zipfile
from html.parser import HTMLParser
from pathlib import Path
from typing import Any, Dict, List, Optional
from urllib.parse import unquote
from xml.etree import ElementTree

NOTE_NAME = "text"
TEXT_EXTENSIONS = {"pdf", "epub", "djvu", "djv"}


class TextNoteError(Exception):
    def __init__(self, message: str, *, status: int = 400) -> None:
        super().__init__(message)
        self.status = status


def _suffix(name: str) -> str:
    text = str(name or "").strip().lower().split("?", 1)[0].split("#", 1)[0]
    return Path(text).suffix.lower().lstrip(".")


def detect_book_kind(path: Path, *names: str) -> str:
    for name in names:
        ext = _suffix(name)
        if ext in TEXT_EXTENSIONS:
            return "djvu" if ext == "djv" else ext
        mime = str(name or "").lower()
        if "djvu" in mime:
            return "djvu"
        if mime == "application/pdf":
            return "pdf"
        if mime == "application/epub+zip":
            return "epub"
    try:
        with Path(path).open("rb") as handle:
            head = handle.read(16)
    except Exception:
        return ""
    if head.startswith(b"%PDF"):
        return "pdf"
    if head.startswith(b"AT&TFORM") and head[12:16] in {b"DJVU", b"DJVM"}:
        return "djvu"
    if head.startswith(b"PK") and zipfile.is_zipfile(path):
        try:
            with zipfile.ZipFile(path) as archive:
                if "META-INF/container.xml" in archive.namelist():
                    return "epub"
        except Exception:
            return ""
    return ""


def _normalize(text: str) -> str:
    text = str(text or "").replace("\r\n", "\n").replace("\r", "\n").replace("\xa0", " ")
    text = re.sub(r"[ \t]+\n", "\n", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def extract_pdf_text(path: Path) -> str:
    try:
        from pypdf import PdfReader
    except Exception:
        PdfReader = None  # type: ignore[assignment]
    if PdfReader is not None:
        try:
            reader = PdfReader(str(path))
            pages = []
            for page in reader.pages:
                try:
                    pages.append(page.extract_text() or "")
                except Exception:
                    pages.append("")
            return _normalize("\n\n".join(p.strip() for p in pages if p.strip()))
        except Exception as exc:
            pypdf_error: Optional[Exception] = exc
    else:
        pypdf_error = None
    tool = shutil.which("pdftotext")
    if tool:
        proc = subprocess.run([tool, "-enc", "UTF-8", str(path), "-"], capture_output=True, timeout=600)
        if proc.returncode == 0:
            return _normalize((proc.stdout or b"").decode("utf-8", "replace").replace("\x0c", "\n\n"))
    if pypdf_error is not None:
        raise TextNoteError(f"Could not read text from this PDF: {pypdf_error}", status=500)
    raise TextNoteError("PDF text extraction is not available (pypdf is missing).", status=501)


class _HtmlText(HTMLParser):
    BLOCK = {
        "p", "div", "br", "li", "h1", "h2", "h3", "h4", "h5", "h6", "tr", "section",
        "article", "blockquote", "pre", "hr", "table", "ul", "ol", "header", "footer",
    }
    SKIP = {"script", "style", "head", "noscript", "svg"}

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: List[str] = []
        self._skip = 0

    def handle_starttag(self, tag, attrs):
        if tag in self.SKIP:
            self._skip += 1
        elif tag in self.BLOCK:
            self.parts.append("\n")

    def handle_endtag(self, tag):
        if tag in self.SKIP and self._skip:
            self._skip -= 1
        elif tag in self.BLOCK:
            self.parts.append("\n")

    def handle_startendtag(self, tag, attrs):
        if tag in self.BLOCK:
            self.parts.append("\n")

    def handle_data(self, data):
        if not self._skip:
            self.parts.append(data)

    def text(self) -> str:
        joined = "".join(self.parts)
        lines = [re.sub(r"\s+", " ", line).strip() for line in joined.split("\n")]
        return "\n".join(line for line in lines if line)


def _html_to_text(markup: str) -> str:
    parser = _HtmlText()
    try:
        parser.feed(markup)
        parser.close()
    except Exception:
        return html.unescape(re.sub(r"<[^>]+>", " ", markup))
    return parser.text()


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def extract_epub_text(path: Path) -> str:
    try:
        archive = zipfile.ZipFile(path)
    except Exception as exc:
        raise TextNoteError(f"Could not open this EPUB: {exc}") from exc
    with archive:
        names = set(archive.namelist())
        ordered: List[str] = []
        try:
            container = ElementTree.fromstring(archive.read("META-INF/container.xml"))
            opf_path = ""
            for element in container.iter():
                if _local(element.tag) == "rootfile":
                    opf_path = unquote(element.attrib.get("full-path", ""))
                    break
            opf = ElementTree.fromstring(archive.read(opf_path))
            base = posixpath.dirname(opf_path)
            manifest = {}
            spine = []
            for element in opf.iter():
                name = _local(element.tag)
                if name == "item":
                    manifest[element.attrib.get("id", "")] = (
                        unquote(element.attrib.get("href", "")),
                        element.attrib.get("media-type", ""),
                    )
                elif name == "itemref":
                    spine.append(element.attrib.get("idref", ""))
            for idref in spine:
                href, media = manifest.get(idref, ("", ""))
                if not href or (media and "html" not in media):
                    continue
                full = posixpath.normpath(posixpath.join(base, href.split("#", 1)[0]))
                if full in names:
                    ordered.append(full)
        except Exception:
            ordered = []
        if not ordered:
            ordered = sorted(n for n in names if n.lower().endswith((".xhtml", ".html", ".htm")))
        chunks = []
        for name in ordered:
            try:
                markup = archive.read(name).decode("utf-8", "replace")
            except Exception:
                continue
            text = _html_to_text(markup)
            if text:
                chunks.append(text)
    return _normalize("\n\n".join(chunks))


def extract_book_text(path: Path, kind: str) -> str:
    if kind == "pdf":
        return extract_pdf_text(path)
    if kind == "epub":
        return extract_epub_text(path)
    if kind == "djvu":
        from .djvu import DjVuError, extract_djvu_text

        try:
            return extract_djvu_text(path)["text"]
        except DjVuError as exc:
            raise TextNoteError(str(exc), status=exc.status) from exc
    raise TextNoteError("Save text to note works for PDF, EPUB, and DjVu books.")


def _hydrus_backend(instance: str):
    from PluginCore.registry import get_plugin
    from SYS.config import load_config

    hydrus = get_plugin("hydrusnetwork", load_config())
    if hydrus is None:
        raise TextNoteError("Hydrus is not available.", status=404)
    _, backend = hydrus.resolve_backend(instance or None)
    if backend is None:
        raise TextNoteError("Hydrus instance is not configured.", status=404)
    return hydrus, backend


def save_text_note(
    *,
    file_hash: str,
    instance: str = "",
    path: str = "",
    url: str = "",
    overwrite: bool = False,
) -> Dict[str, Any]:
    file_hash = str(file_hash or "").strip().lower()
    if len(file_hash) != 64:
        raise TextNoteError("Save text to note only works for Hydrus files.")
    hydrus, backend = _hydrus_backend(instance)
    if not hasattr(backend, "set_note"):
        raise TextNoteError("This Hydrus instance cannot save notes.", status=501)

    existing = ""
    if hasattr(backend, "get_note"):
        notes = backend.get_note(file_hash) or {}
        if isinstance(notes, dict):
            existing = str(notes.get(NOTE_NAME) or "")
    if existing.strip() and not overwrite:
        return {
            "ok": True,
            "saved": False,
            "exists": True,
            "note": NOTE_NAME,
            "existing_length": len(existing),
            "message": 'This file already has a "text" note.',
        }

    from .reader_files import resolve_book_source

    try:
        source = resolve_book_source(path=path, url=url, file_hash=file_hash, instance=instance)
    except ValueError:
        downloaded = hydrus.download_hash_to_temp(file_hash, store_name=instance or None)
        if downloaded is None:
            raise TextNoteError("Could not download the book from Hydrus.", status=404)
        source = Path(downloaded)
    kind = detect_book_kind(source, path, url)
    if not kind:
        raise TextNoteError("Save text to note works for PDF, EPUB, and DjVu books.")
    text = extract_book_text(source, kind)
    if not text:
        return {
            "ok": True,
            "saved": False,
            "exists": bool(existing.strip()),
            "note": NOTE_NAME,
            "kind": kind,
            "chars": 0,
            "message": (
                "This DjVu has no embedded text layer, so there is no text to save."
                if kind == "djvu"
                else f"No text found in this {kind.upper()} (it may be scanned images only)."
            ),
        }
    if not backend.set_note(file_hash, NOTE_NAME, text):
        raise TextNoteError('Hydrus did not accept the "text" note.', status=502)
    return {
        "ok": True,
        "saved": True,
        "overwritten": bool(existing.strip()),
        "note": NOTE_NAME,
        "kind": kind,
        "chars": len(text),
        "message": f'Saved {len(text):,} characters to the Hydrus note "text".',
    }
