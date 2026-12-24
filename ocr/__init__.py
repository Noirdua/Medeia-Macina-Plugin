"""Extract text from screenshots and images."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, Optional

from PluginCore.base import Plugin

from .engine import extract_text, is_image_path


class Ocr(Plugin):
    PLUGIN_NAME = "ocr"
    PLUGIN_VERSION = "1.0.0"
    PLUGIN_AUTHOR = "Medeia"
    PLUGIN_DESCRIPTION = "Extract text from screenshots and images. Windows uses built-in OCR. Linux uses Tesseract."
    SUPPORTED_CMDLETS = frozenset()
    HTTP_ROUTES = {
        "POST /note": "http_note",
    }
    PLUGIN_TOOLS = (
        {
            "id": "extract",
            "label": "Extract text",
            "description": "Read text from a screenshot or image. Windows uses built-in OCR. Linux uses Tesseract.",
            "submit_label": "Extract text",
            "fields": [
                {
                    "key": "path",
                    "label": "Image path",
                    "type": "text",
                    "required": True,
                    "placeholder": r"C:\Pictures\screenshot.png",
                },
            ],
        },
    )

    def run_tool(self, tool_id: str, inputs: Dict[str, Any]) -> Dict[str, Any]:
        if str(tool_id or "") != "extract":
            raise ValueError(f"Unknown OCR tool: {tool_id}")
        path = Path(str((inputs or {}).get("path") or "").strip()).expanduser()
        if not is_image_path(path):
            raise ValueError("Choose a screenshot or image file.")
        text = extract_text(path)
        return {"ok": True, "text": text, "message": text or "No text found."}

    def http_note(self, request: Dict[str, Any]) -> Dict[str, Any]:
        body = request.get("body") if isinstance(request, dict) else {}
        if not isinstance(body, dict):
            body = {}
        return apply_library_ocr(
            str(body.get("hash") or ""),
            str(body.get("instance") or ""),
            str(body.get("path") or ""),
            str(body.get("note") or "OCR"),
        )


def save_ocr_note(file_hash: str, instance: str, text: str, note_name: str = "OCR") -> None:
    from PluginCore.registry import get_plugin
    from SYS.config import load_config

    hydrus = get_plugin("hydrusnetwork", load_config())
    if hydrus is None:
        raise RuntimeError("Hydrus is not available.")
    _, backend = hydrus.resolve_backend(instance or None)
    if backend is None or not hasattr(backend, "set_note"):
        raise RuntimeError("Hydrus instance is not configured.")
    if not backend.set_note(file_hash, note_name, text):
        raise RuntimeError("Could not save the OCR note.")


def apply_library_ocr(file_hash: str = "", instance: str = "", path: str = "", note_name: str = "OCR") -> Dict[str, Any]:
    image = image_for_library_item(file_hash, instance, path)
    text = extract_text(image)
    saved = False
    if file_hash:
        save_ocr_note(file_hash, instance, text, note_name or "OCR")
        saved = True
    return {"ok": True, "text": text, "saved": saved, "message": text or "No text found."}


def image_for_library_item(file_hash: str, instance: str, path: str) -> Path:
    local = Path(str(path or "").strip()).expanduser()
    if local.is_file() and is_image_path(local):
        return local
    from PluginCore.registry import get_plugin
    from SYS.config import load_config

    hydrus = get_plugin("hydrusnetwork", load_config())
    if hydrus is None:
        raise RuntimeError("No local image path and Hydrus is not available.")
    downloaded = hydrus.download_hash_to_temp(file_hash, store_name=instance or None)
    if downloaded is None:
        raise RuntimeError("Could not download the library image.")
    return Path(downloaded)
