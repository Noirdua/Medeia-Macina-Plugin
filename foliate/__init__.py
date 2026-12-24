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
    HTTP_ROUTES = {
        "GET /config": "http_config",
    }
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
