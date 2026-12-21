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
    PLUGIN_VERSION = "0.1.0"
    PLUGIN_DESCRIPTION = "Open EPUB, MOBI/AZW3, FB2, CBZ, and PDF books in the built-in foliate-js ebook reader."
    PLUGIN_AUTHOR = "Medeia"
    SUPPORTED_CMDLETS = frozenset()
    EXPOSE_AS_FILE_PROVIDER = False
    CONFIG_HELP = (
        "Foliate-js is bundled in the Medeia GUI. Click the book icon on a book file's detail card to open it in a reader tab.",
        "Supported formats: EPUB, MOBI, AZW/AZW3, PRC, FB2/FBZ, CBZ, and PDF.",
    )

    BOOK_EXTENSIONS = ("epub", "mobi", "azw", "azw3", "prc", "fb2", "fbz", "cbz", "pdf")
    BOOK_MIME_TYPES = (
        "application/epub+zip",
        "application/pdf",
        "application/x-mobipocket-ebook",
        "application/vnd.amazon.ebook",
        "application/x-fictionbook+xml",
        "application/vnd.comicbook+zip",
        "application/x-cbz",
    )

    @classmethod
    def config_schema(cls) -> List[Dict[str, Any]]:
        return []

    def validate(self) -> bool:
        return True

    def test_connection(
        self,
        *,
        instance: str | None = None,
        values: Dict[str, Any] | None = None,
        timeout: float = 5.0,
    ) -> Dict[str, Any]:
        _ = instance, values, timeout
        return {
            "ok": True,
            "plugin": "foliate",
            "status": "ok",
            "detail": "foliate-js ebook reader is bundled with the Medeia GUI and ready.",
            "formats": list(self.BOOK_EXTENSIONS),
        }
