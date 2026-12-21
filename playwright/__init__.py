"""Playwright plugin: browser automation and file -screenshot."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, List

from PluginCore.base import Plugin

from .runtime import USER_AGENT

__all__ = [
    "USER_AGENT",
    "PlaywrightTimeoutError",
    "PlaywrightTool",
    "PlaywrightDefaults",
    "PlaywrightDownloadResult",
    "config_schema",
    "Playwright",
]

_MODULE_ATTRS = {
    "PlaywrightTimeoutError": ".runtime",
    "PlaywrightTool": ".runtime",
    "PlaywrightDefaults": ".runtime",
    "PlaywrightDownloadResult": ".runtime",
    "config_schema": ".runtime",
}


def __getattr__(name: str) -> object:
    submod = _MODULE_ATTRS.get(name)
    if submod is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    from importlib import import_module

    mod = import_module(submod, package=__name__)
    obj = getattr(mod, name)
    globals()[name] = obj
    return obj


class Playwright(Plugin):
    PLUGIN_NAME = "playwright"
    PLUGIN_VERSION = "1.0.0"
    PLUGIN_AUTHOR = "Medeia"
    PLUGIN_DESCRIPTION = "Browser automation and page screenshots."
    SUPPORTED_CMDLETS = frozenset()
    PLUGIN_TOOLS = (
        {
            "id": "screenshot",
            "label": "Webpage Screenshot",
            "description": "Capture a webpage with Chromium/Playwright. Supports element selectors, full-page or viewport capture, formats, quality, ad blocking, and archive submission.",
            "submit_label": "Capture screenshot",
            "history": True,
            "fields": [
                {
                    "key": "url",
                    "label": "Page URL",
                    "type": "text",
                    "required": True,
                    "placeholder": "https://example.com/article",
                    "help": "HTTP(S) page URL to capture.",
                },
                {
                    "key": "selector",
                    "label": "CSS selector (optional)",
                    "type": "text",
                    "required": False,
                    "placeholder": "article, main, #content, .post",
                    "help": "Capture just this element instead of the whole page. Leave blank for a page capture.",
                },
                {
                    "key": "format",
                    "label": "Format",
                    "type": "select",
                    "required": False,
                    "default": "webp",
                    "choices": ["webp", "png", "jpeg", "pdf", "mhtml"],
                    "help": "WebP/PNG/JPEG images, PDF, or single-file MHTML archive.",
                },
                {
                    "key": "quality",
                    "label": "Quality (1-10)",
                    "type": "select",
                    "required": False,
                    "default": "8",
                    "choices": ["1", "2", "3", "4", "5", "6", "7", "8", "9", "10"],
                    "help": "10 uses lossless WebP / maximum JPEG quality.",
                },
                {
                    "key": "full_page",
                    "label": "Full page",
                    "type": "select",
                    "required": False,
                    "default": "true",
                    "choices": ["true", "false"],
                    "help": "Capture the full scrollable page. False captures the visible viewport (or <article> when present).",
                },
                {
                    "key": "wait_after_load",
                    "label": "Wait after load (seconds)",
                    "type": "number",
                    "required": False,
                    "default": "6",
                    "placeholder": "6",
                    "help": "Extra time for late-loading content. Clamped to 0–10 seconds.",
                },
                {
                    "key": "adblock",
                    "label": "Block ads/trackers",
                    "type": "select",
                    "required": False,
                    "default": "true",
                    "choices": ["true", "false"],
                    "help": "Block known ad/tracker requests and remove common ad elements.",
                },
                {
                    "key": "archive",
                    "label": "Submit to web archives",
                    "type": "select",
                    "required": False,
                    "default": "false",
                    "choices": ["true", "false"],
                    "help": "Also submit the URL to Wayback/archive.today/archive.ph and include archive URLs.",
                },
                {
                    "key": "output_name",
                    "label": "Output filename (optional)",
                    "type": "text",
                    "required": False,
                    "placeholder": "article-shot",
                    "help": "Optional filename (extension adjusted to the chosen format). Leave blank for an automatic timestamped name.",
                },
            ],
        },
    )
    FILE_ACTIONS: Dict[str, Dict[str, Any]] = {
        "screenshot": {
            "flags": (
                "-screenshot",
                "--screenshot",
                "-screen-shot",
                "--screen-shot",
                "-shot",
                "--shot",
            ),
            "module": "plugins.playwright.screenshot",
            "cmdlet": "screen-shot",
            "description": "Capture a screenshot",
            "alias": "shot",
        }
    }

    def validate(self) -> bool:
        return True

    def run_tool(self, tool_id: str, inputs: Dict[str, Any]) -> Dict[str, Any]:
        if str(tool_id or "").strip() != "screenshot":
            raise ValueError(f"Unknown Playwright tool: {tool_id}")
        from plugins.playwright import screenshot as shot

        values = inputs if isinstance(inputs, dict) else {}

        def _value(key: str, default: Any = "") -> Any:
            raw = values.get(key, default)
            return default if raw is None else raw

        url = str(_value("url", "")).strip()
        if not url or not url.lower().startswith(("http://", "https://", "file://")):
            raise ValueError("Enter an http(s) or file URL to screenshot.")

        format_name = shot._normalize_format(str(_value("format", "webp") or "webp"))
        quality = shot._normalize_quality(_value("quality", 8))
        full_page = shot._normalize_bool(_value("full_page", True), default=True)
        adblock = shot._normalize_bool(_value("adblock", True), default=True)
        archive = shot._normalize_bool(_value("archive", False), default=False)
        try:
            wait_after_load = float(_value("wait_after_load", 6) or 0)
        except (TypeError, ValueError):
            wait_after_load = 6.0
        wait_after_load = max(0.0, min(10.0, wait_after_load))
        selector = str(_value("selector", "")).strip()
        output_name = str(_value("output_name", "")).strip()

        try:
            from SYS.config import resolve_output_dir
            from SYS.utils import ensure_directory

            output_dir = resolve_output_dir(self.config)
        except Exception:
            import tempfile
            output_dir = Path(tempfile.gettempdir())
        ensure_directory(output_dir)
        output_path = Path(output_name) if output_name else None

        config = self.config if isinstance(self.config, dict) else {}
        plugin_block = dict(config.get("plugin") or {})
        pw_block = dict(plugin_block.get("playwright") or {})
        pw_block["browser"] = "chromium"
        pw_block["user_agent"] = "native"
        pw_block.setdefault("viewport_width", int(shot.DEFAULT_VIEWPORT.get("width", 1920)))
        pw_block.setdefault("viewport_height", int(shot.DEFAULT_VIEWPORT.get("height", 1080)))
        plugin_block["playwright"] = pw_block
        pw_local_cfg = dict(config)
        pw_local_cfg["plugin"] = plugin_block
        try:
            tool = shot.PlaywrightTool(pw_local_cfg)
        except Exception:
            tool = None

        options = shot.ScreenshotOptions(
            output_dir=output_dir,
            url=url,
            output_path=output_path,
            full_page=full_page,
            headless=True,
            wait_after_load=wait_after_load,
            wait_for_article=False,
            replace_video_posters=True,
            tag=(),
            archive=archive,
            output_format=format_name,
            prefer_platform_target=bool(selector),
            target_selectors=[selector] if selector else None,
            selector_timeout_ms=10_000,
            interactive_pick=False,
            quality=quality,
            adblock=adblock,
            playwright_tool=tool,
        )

        class _NullProgress:
            def begin_steps(self, *args: Any, **kwargs: Any) -> None:
                return None

            def step(self, *args: Any, **kwargs: Any) -> None:
                return None

            def on_emit(self, *args: Any, **kwargs: Any) -> None:
                return None

        try:
            result = shot._capture_screenshot(options, _NullProgress())
        except shot.ScreenshotError as exc:
            raise ValueError(str(exc)) from exc
        except Exception as exc:
            raise ValueError(f"Screenshot failed: {exc}") from exc

        path = Path(result.path)
        file_size = None
        try:
            file_size = int(path.stat().st_size)
        except Exception:
            file_size = None
        summary = f"{url} → {path.name}"
        if result.capture_mode:
            summary += f" ({result.capture_mode})"
        self.append_tool_history("screenshot", {
            "summary": summary,
            "path": str(path),
            "url": url,
            "format": format_name,
            "capture_mode": result.capture_mode,
            "capture_target": result.capture_target,
        })
        data: Dict[str, Any] = {
            "path": str(path),
            "url": url,
            "format": format_name,
            "size": file_size,
            "capture_mode": result.capture_mode,
            "capture_target": result.capture_target,
            "archive_urls": result.archive_url,
            "warnings": result.warnings,
        }
        message = f"Screenshot saved to {path}"
        if result.warnings:
            message += f" ({len(result.warnings)} warning(s))"
        return {"ok": True, "message": message, "data": data}

    @classmethod
    def config_schema(cls) -> List[Dict[str, Any]]:
        from .runtime import config_schema as runtime_schema

        return list(runtime_schema() or [])
