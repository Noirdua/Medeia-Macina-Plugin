"""Foliate-js ebook reader plugin.

The reader itself is bundled with the Medeia GUI; this plugin advertises the
supported ebook formats and provides a lightweight connection/readiness check.
"""

from __future__ import annotations

from typing import Any, Dict, List

from PluginCore.base import Plugin


class FoliatePlugin(Plugin):
    PLUGIN_NAME = "foliate"
    PLUGIN_ALIASES = ("foliate-js", "ebook")
    PLUGIN_VERSION = "0.4.0"
    PLUGIN_DESCRIPTION = "Open EPUB, MOBI/AZW3, FB2, CBZ, PDF, and DjVu books in the built-in foliate-js ebook reader."
    PLUGIN_AUTHOR = "Medeia"
    SUPPORTED_CMDLETS = frozenset()
    EXPOSE_AS_FILE_PROVIDER = False
    HTTP_ROUTES = {
        "GET /config": "http_config",
        "POST /djvu-text": "http_djvu_text",
        "POST /text-note": "http_text_note",
        "GET /bookmarks": "http_bookmarks_get",
        "POST /bookmarks": "http_bookmarks_save",
        "POST /annotations/export": "http_annotations_export",
    }
    CONFIG_HELP = (
        "Foliate-js is bundled in the Medeia GUI. Click the book icon on a book file's detail card to open it in a reader tab.",
        "Supported formats: EPUB, MOBI, AZW/AZW3, PRC, FB2/FBZ, CBZ, PDF, and DjVu.",
        "DjVu books are converted to PDF on the API computer with DjVuLibre (ddjvu) and opened in the same reader. "
        "Windows: winget install --id DjVuLibre.DjView -e . Linux: sudo apt install djvulibre-bin.",
    )

    BOOK_EXTENSIONS = ("epub", "mobi", "azw", "azw3", "prc", "fb2", "fbz", "cbz", "pdf", "djvu", "djv")
    BOOK_MIME_TYPES = (
        "application/epub+zip",
        "application/pdf",
        "application/x-mobipocket-ebook",
        "application/vnd.amazon.ebook",
        "application/x-fictionbook+xml",
        "application/vnd.comicbook+zip",
        "application/x-cbz",
        "image/vnd.djvu",
        "image/x-djvu",
        "application/vnd.djvu",
    )

    @classmethod
    def config_schema(cls) -> List[Dict[str, Any]]:
        return [
            {
                "key": "theme",
                "label": "Reader Theme",
                "default": "auto",
                "choices": ["auto", "light", "dark", "sepia"],
                "help": "Color theme for the ebook reader tab.",
            },
            {
                "key": "default_flow",
                "label": "Reading Layout",
                "default": "paginated",
                "choices": ["paginated", "scrolled"],
                "help": "Paginated columns or continuous vertical scrolling.",
            },
            {
                "key": "font_scale",
                "label": "Font Scale (%)",
                "type": "integer",
                "default": 100,
                "help": "Base text size percentage (70-200).",
            },
            {
                "key": "line_spacing",
                "label": "Line Spacing",
                "default": "1.4",
                "choices": ["1.2", "1.4", "1.6", "1.8", "2.0"],
                "help": "Paragraph line height.",
            },
            {
                "key": "justify_text",
                "label": "Justify Text",
                "type": "boolean",
                "default": True,
                "help": "Align paragraphs to both margins.",
            },
            {
                "key": "hyphenate",
                "label": "Hyphenate Text",
                "type": "boolean",
                "default": True,
                "help": "Allow automatic hyphenation in justified text.",
            },
        ]

    def validate(self) -> bool:
        return True

    def http_config(self, request: Dict[str, Any] | None = None) -> Dict[str, Any]:
        _ = request
        from SYS.config import load_config
        from .reader_files import reader_settings

        return {"ok": True, "settings": reader_settings(load_config())}

    def http_djvu_text(self, request: Dict[str, Any] | None = None) -> Any:
        """Extract the embedded text layer of a DjVu book with djvutxt."""
        from .djvu import DjVuError, extract_djvu_text, looks_like_djvu
        from .reader_files import resolve_book_source

        body = (request or {}).get("body") if isinstance(request, dict) else {}
        if not isinstance(body, dict):
            body = {}
        try:
            source = resolve_book_source(
                path=str(body.get("path") or ""),
                url=str(body.get("url") or ""),
                file_hash=str(body.get("hash") or ""),
                instance=str(body.get("instance") or ""),
            )
            if not looks_like_djvu(source, str(body.get("path") or ""), str(body.get("url") or "")):
                return 400, {"ok": False, "error": "This file is not a DjVu book."}
            return 200, extract_djvu_text(source)
        except DjVuError as exc:
            return exc.status, {"ok": False, "error": str(exc), "missing_djvulibre": exc.missing_tool}
        except ValueError as exc:
            return 400, {"ok": False, "error": str(exc)}

    def http_text_note(self, request: Dict[str, Any] | None = None) -> Any:
        """Extract a PDF/EPUB/DjVu book's text and save it as the Hydrus note "text"."""
        from .text_note import TextNoteError, save_text_note

        body = (request or {}).get("body") if isinstance(request, dict) else {}
        if not isinstance(body, dict):
            body = {}
        overwrite = body.get("overwrite")
        if isinstance(overwrite, str):
            overwrite = overwrite.strip().lower() in {"1", "true", "yes"}
        try:
            return 200, save_text_note(
                file_hash=str(body.get("hash") or ""),
                instance=str(body.get("instance") or ""),
                path=str(body.get("path") or ""),
                url=str(body.get("url") or ""),
                overwrite=bool(overwrite),
            )
        except TextNoteError as exc:
            return exc.status, {"ok": False, "error": str(exc)}

    def http_bookmarks_get(self, request: Dict[str, Any] | None = None) -> Any:
        """Read the reader bookmarks stored in the Hydrus note "bookmarks"."""
        from .bookmarks import BookmarksError, load_bookmarks

        query = (request or {}).get("query") if isinstance(request, dict) else {}
        if not isinstance(query, dict):
            query = {}

        def first(key: str) -> str:
            value = query.get(key)
            if isinstance(value, (list, tuple)):
                value = value[0] if value else ""
            return str(value or "")

        try:
            return 200, load_bookmarks(
                file_hash=first("hash") or first("file_hash"),
                instance=first("instance") or first("store"),
            )
        except BookmarksError as exc:
            return exc.status, {"ok": False, "error": str(exc)}

    def http_annotations_export(self, request: Dict[str, Any] | None = None) -> Any:
        """Write bookmarks, reading notes and highlights as the Markdown Hydrus note "reading notes"."""
        from .bookmarks import BookmarksError, export_annotations

        body = (request or {}).get("body") if isinstance(request, dict) else {}
        if not isinstance(body, dict):
            body = {}
        try:
            return 200, export_annotations(
                file_hash=str(body.get("hash") or body.get("file_hash") or ""),
                instance=str(body.get("instance") or ""),
                data=body.get("data"),
                title=str(body.get("title") or "")[:300],
            )
        except BookmarksError as exc:
            return exc.status, {"ok": False, "error": str(exc)}

    def http_bookmarks_save(self, request: Dict[str, Any] | None = None) -> Any:
        """Merge reader bookmarks into the Hydrus note "bookmarks" and save it."""
        from .bookmarks import BookmarksError, save_bookmarks

        body = (request or {}).get("body") if isinstance(request, dict) else {}
        if not isinstance(body, dict):
            body = {}
        try:
            return 200, save_bookmarks(
                file_hash=str(body.get("hash") or body.get("file_hash") or ""),
                instance=str(body.get("instance") or ""),
                data=body.get("data"),
            )
        except BookmarksError as exc:
            return exc.status, {"ok": False, "error": str(exc)}

    def test_connection(
        self,
        *,
        instance: str | None = None,
        values: Dict[str, Any] | None = None,
        timeout: float = 5.0,
    ) -> Dict[str, Any]:
        _ = instance, values, timeout
        from .djvu import find_djvu_tool

        return {
            "ok": True,
            "plugin": "foliate",
            "status": "ok",
            "detail": (
                "foliate-js ebook reader is bundled with the Medeia GUI and ready."
                + ("" if find_djvu_tool("ddjvu") else " DjVu needs DjVuLibre (ddjvu), which was not found.")
            ),
            "formats": list(self.BOOK_EXTENSIONS),
        }
