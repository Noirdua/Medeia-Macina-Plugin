"""Synchronize MPV plugin subtitle settings into Lua script options."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple


# (config key, lua key, kind, default)
SUBTITLE_OPTIONS: List[Tuple[str, str, str, Any]] = [
    ("subtitle_font", "sub_font", "text", ""),
    ("subtitle_font_size", "sub_font_size", "number", ""),
    ("subtitle_color", "sub_color", "color", "#ffffff"),
    ("subtitle_outline_color", "sub_outline_color", "color", "#000000"),
    ("subtitle_back_color", "sub_back_color", "color", ""),
    ("subtitle_outline_size", "sub_outline_size", "number", ""),
    ("subtitle_shadow_offset", "sub_shadow_offset", "number", ""),
    ("subtitle_margin_x", "sub_margin_x", "number", ""),
    ("subtitle_margin_y", "sub_margin_y", "number", ""),
    ("subtitle_align_x", "sub_align_x", "choice", "center"),
    ("subtitle_align_y", "sub_align_y", "choice", "bottom"),
    ("subtitle_bold", "sub_bold", "bool", False),
    ("subtitle_italic", "sub_italic", "bool", False),
    ("subtitle_scale", "sub_scale", "number", ""),
    ("subtitle_spacing", "sub_spacing", "number", ""),
    ("subtitle_blur", "sub_blur", "number", ""),
    ("subtitle_ass_override", "sub_ass_override", "text", ""),
]


def plugin_config_root(config: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    if not isinstance(config, dict):
        try:
            from SYS.config import load_config

            config = load_config() or {}
        except Exception:
            config = {}
    plugin = config.get("plugin") if isinstance(config, dict) else {}
    if not isinstance(plugin, dict):
        return {}
    for name in ("mpv", ".mpv", ".pipe"):
        block = plugin.get(name)
        if isinstance(block, dict):
            merged: Dict[str, Any] = dict(block)
            nested = block.get("default")
            if isinstance(nested, dict):
                merged.update(nested)
            return merged
    return {}


def _folded_lookup(block: Dict[str, Any], key: str) -> Tuple[bool, Any]:
    wanted = str(key or "").strip().lower()
    for existing, value in block.items():
        if str(existing or "").strip().lower() == wanted:
            return True, value
    return False, None


def _normalize_color(value: str) -> str:
    text = str(value or "").strip()
    if not text:
        return ""
    stripped = text.lstrip("#")
    if len(stripped) in {6, 8} and all(ch in "0123456789abcdefABCDEF" for ch in stripped):
        return f"#{stripped.upper()}"
    return text


def _config_to_lua_value(kind: str, value: Any) -> str:
    if isinstance(value, bool):
        return "yes" if value else "no"
    text = str(value if value is not None else "").strip()
    if kind == "bool":
        if not text:
            return ""
        return "yes" if text.lower() in {"1", "true", "yes", "on"} else "no"
    if kind == "color":
        return _normalize_color(text)
    if kind == "number":
        if not text:
            return ""
        try:
            float(text)
        except Exception:
            return ""
        return text
    return text


def subtitle_conf_path() -> Path:
    return Path(__file__).resolve().parent / "portable_config" / "script-opts" / "medeia.conf"


def sync_subtitle_lua_options(
    config: Optional[Dict[str, Any]] = None,
    *,
    conf_path: Optional[Path] = None,
) -> Path:
    """Write configured subtitle appearance options to medeia.conf.

    Only keys explicitly present in the plugin config are touched so manual
    edits in medeia.conf remain intact and empty config values clear the key.
    """
    path = Path(conf_path) if conf_path is not None else subtitle_conf_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    block = plugin_config_root(config)
    existing_lines: List[str] = []
    if path.is_file():
        try:
            existing_lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
        except Exception:
            existing_lines = []

    managed: Dict[str, str] = {}
    for config_key, lua_key, kind, _default in SUBTITLE_OPTIONS:
        present, raw_value = _folded_lookup(block, config_key)
        if not present:
            continue
        lua_value = _config_to_lua_value(kind, raw_value)
        if lua_value:
            managed[lua_key] = lua_value
        else:
            managed[lua_key] = ""

    if not managed:
        return path

    written: set[str] = set()
    output: List[str] = []
    for line in existing_lines:
        stripped = line.lstrip()
        if stripped.startswith("#") or "=" not in line:
            output.append(line)
            continue
        key = line.split("=", 1)[0].strip()
        if key in managed:
            if key in written:
                continue
            written.add(key)
            value = managed[key]
            if value:
                output.append(f"{key}={value}")
            # empty value removes the line (use mpv/Lua default)
            continue
        output.append(line)

    additions = [f"{key}={value}" for key, value in managed.items() if value and key not in written]
    if additions:
        if output and output[-1].strip():
            output.append("")
        output.extend(additions)

    text = "\n".join(output).rstrip() + "\n"
    try:
        path.write_text(text, encoding="utf-8")
    except Exception:
        pass
    return path
