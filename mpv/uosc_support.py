"""Protect Medeia's uosc customizations across uosc updates.

uosc's built-in updater can replace the scripts/uosc tree and move/update its
fonts, which previously left mpv.conf pointing at the old font path and could
lose Medeia's custom control bar. This module keeps a canonical Medeia template
and re-applies the managed settings if the updater overwrites them.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Dict, List, Optional


MANAGED_UOSC_KEYS = ("controls", "autohide")
_MEDEIA_UOSC_MARKER = "medeia-image-screenshot"


def _plugin_mpv_dir() -> Path:
    return Path(__file__).resolve().parent


def _template_path(portable_config_dir: Path) -> Path:
    bundled = portable_config_dir / "uosc.medeia.conf"
    if bundled.is_file():
        return bundled
    legacy = _plugin_mpv_dir() / "portable_config" / "uosc.medeia.conf"
    return legacy


def _read_key_values(text: str) -> Dict[str, str]:
    values: Dict[str, str] = {}
    for raw_line in str(text or "").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        values[key.strip()] = value.strip()
    return values


_PLAYBACK_MODE_CONTROL = "button:medeia-playback-mode"
# A bare `shuffle` control token: comma-delimited, ignoring commas inside <...> conditions.
_BARE_SHUFFLE_TOKEN = re.compile(r"^(\s*)shuffle(\s*)$")


def _split_control_tokens(value: str) -> List[str]:
    """Split a uosc controls= value on commas that are outside <...> conditions."""
    tokens: List[str] = []
    depth = 0
    current: List[str] = []
    for ch in value:
        if ch == "<":
            depth += 1
        elif ch == ">" and depth:
            depth -= 1
        if ch == "," and depth == 0:
            tokens.append("".join(current))
            current = []
            continue
        current.append(ch)
    tokens.append("".join(current))
    return tokens


def migrate_shuffle_control(text: str) -> str:
    """Replace a bare `shuffle` token in controls= lines with the playback-mode button.

    Idempotent: lines already using `button:medeia-playback-mode` and every other
    line are returned unchanged (including original line endings).
    """
    out: List[str] = []
    for raw_line in str(text or "").splitlines(keepends=True):
        body = raw_line.rstrip("\r\n")
        ending = raw_line[len(body):]
        stripped = body.lstrip()
        if stripped.startswith("#") or "=" not in body:
            out.append(raw_line)
            continue
        key, value = body.split("=", 1)
        if key.strip() != "controls":
            out.append(raw_line)
            continue
        tokens = _split_control_tokens(value)
        changed = False
        for i, token in enumerate(tokens):
            match = _BARE_SHUFFLE_TOKEN.match(token)
            if match:
                tokens[i] = f"{match.group(1)}{_PLAYBACK_MODE_CONTROL}{match.group(2)}"
                changed = True
        out.append(f"{key}={','.join(tokens)}{ending}" if changed else raw_line)
    return "".join(out)


def sync_medeia_uosc_config(portable_config_dir: Path) -> Optional[Path]:
    """Restore missing Medeia uosc overrides without clobbering other user settings."""
    portable_config_dir = Path(portable_config_dir)
    dst = portable_config_dir / "script-opts" / "uosc.conf"
    template = _template_path(portable_config_dir)
    if not template.is_file():
        return dst if dst.is_file() else None
    try:
        dst.parent.mkdir(parents=True, exist_ok=True)
        template_text = template.read_text(encoding="utf-8", errors="replace")
        if not dst.is_file():
            dst.write_text(template_text, encoding="utf-8")
            return dst
        current_text = dst.read_text(encoding="utf-8", errors="replace")
        if _MEDEIA_UOSC_MARKER in current_text:
            # Medeia controls are present, but an older install may still carry the
            # bare `shuffle` toggle. Upgrade just that token to the playback-mode button.
            migrated = migrate_shuffle_control(current_text)
            if migrated != current_text:
                dst.write_text(migrated, encoding="utf-8")
            return dst
        template_values = _read_key_values(template_text)
        managed = {
            key: template_values[key]
            for key in MANAGED_UOSC_KEYS
            if key in template_values
        }
        if not managed:
            return dst
        lines = current_text.splitlines()
        written: set[str] = set()
        output: List[str] = []
        for line in lines:
            stripped = line.lstrip()
            if stripped.startswith("#") or "=" not in line:
                output.append(line)
                continue
            key = line.split("=", 1)[0].strip()
            if key in managed:
                if key in written:
                    continue
                written.add(key)
                output.append(f"{key}={managed[key]}")
                continue
            output.append(line)
        for key, value in managed.items():
            if key not in written:
                output.append(f"{key}={value}")
        dst.write_text("\n".join(output).rstrip() + "\n", encoding="utf-8")
        return dst
    except Exception:
        return dst if dst.is_file() else None


def ensure_uosc_fonts(portable_config_dir: Path) -> Optional[Path]:
    """Return the active uosc font directory, migrating legacy fonts if needed."""
    portable_config_dir = Path(portable_config_dir)
    new_fonts = portable_config_dir / "fonts"
    legacy_fonts = portable_config_dir / "scripts" / "uosc" / "fonts"
    icon_name = "uosc_icons.otf"
    if (new_fonts / icon_name).is_file():
        return new_fonts
    if (legacy_fonts / icon_name).is_file():
        try:
            new_fonts.mkdir(parents=True, exist_ok=True)
            for source in legacy_fonts.iterdir():
                if source.is_file() and not (new_fonts / source.name).exists():
                    (new_fonts / source.name).write_bytes(source.read_bytes())
            if (new_fonts / icon_name).is_file():
                return new_fonts
        except Exception:
            pass
        return legacy_fonts
    if new_fonts.is_dir():
        return new_fonts
    return None


def prepare_uosc_runtime(portable_config_dir: Path) -> Optional[Path]:
    """Keep uosc fonts and Medeia controls working after uosc updates."""
    sync_medeia_uosc_config(portable_config_dir)
    return ensure_uosc_fonts(portable_config_dir)
