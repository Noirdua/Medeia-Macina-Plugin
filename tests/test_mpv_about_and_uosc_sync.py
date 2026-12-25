"""uosc.conf shuffle -> playback-mode migration, version sync, and the About menu."""

from __future__ import annotations

import importlib.util
import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
MPV = ROOT / "mpv"
CONFIG = MPV / "portable_config"
MAIN_LUA = MPV / "LUA" / "main.lua"
NEW_VERSION = "2026-12-25.1"

_spec = importlib.util.spec_from_file_location("medeia_mpv_uosc_support", MPV / "uosc_support.py")
assert _spec is not None and _spec.loader is not None
uosc_support = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(uosc_support)

LUAC = shutil.which("luac") or shutil.which("luac5.2") or shutil.which("luac5.1")
LUA = shutil.which("lua") or shutil.which("lua5.2") or shutil.which("luajit") or shutil.which("lua5.1")


def _old_install(tmp_path: Path) -> tuple[Path, str]:
    """Simulate an install whose uosc.conf predates the playback-mode button."""
    portable = tmp_path / "portable_config"
    (portable / "script-opts").mkdir(parents=True)
    shutil.copy(CONFIG / "uosc.medeia.conf", portable / "uosc.medeia.conf")
    current = (CONFIG / "script-opts" / "uosc.conf").read_text(encoding="utf-8")
    old = current.replace("button:medeia-playback-mode", "shuffle")
    old = old.rstrip("\n") + "\n\n# user customization\nuser_custom_option=42\n"
    assert "medeia-image-screenshot" in old
    (portable / "script-opts" / "uosc.conf").write_text(old, encoding="utf-8")
    return portable, old


def _controls_line(text: str) -> str:
    return next(line for line in text.splitlines() if line.startswith("controls="))


def test_sync_upgrades_existing_shuffle_token(tmp_path: Path) -> None:
    portable, old = _old_install(tmp_path)
    dst = portable / "script-opts" / "uosc.conf"

    uosc_support.sync_medeia_uosc_config(portable)
    new = dst.read_text(encoding="utf-8")

    controls = [c.strip() for c in _controls_line(new)[len("controls="):].split(",")]
    assert "button:medeia-playback-mode" in controls
    assert "shuffle" not in controls
    # Every other line and the user's own settings are untouched.
    old_lines = old.splitlines()
    new_lines = new.splitlines()
    assert len(old_lines) == len(new_lines)
    for before, after in zip(old_lines, new_lines):
        if before.startswith("controls="):
            assert after == before.replace(",shuffle,", ",button:medeia-playback-mode,")
        else:
            assert after == before
    assert "user_custom_option=42" in new

    # Second run changes nothing.
    uosc_support.sync_medeia_uosc_config(portable)
    assert dst.read_text(encoding="utf-8") == new


@pytest.mark.parametrize(
    "value",
    [
        "shuffle,gap,prev",
        "gap,shuffle,gap",
        "gap,shuffle",
        "shuffle",
        "gap, shuffle ,gap",
    ],
)
def test_migrate_handles_token_positions(value: str) -> None:
    out = uosc_support.migrate_shuffle_control(f"controls={value}\n")
    tokens = [t.strip() for t in out[len("controls="):].strip().split(",")]
    assert "shuffle" not in tokens
    assert "button:medeia-playback-mode" in tokens


def test_migrate_leaves_non_bare_tokens_and_comments_alone() -> None:
    text = (
        "# controls=shuffle\n"
        "controls=button:medeia-playback-mode,gap\n"
        "controls=<stream>shuffle-x,loop-playlist\r\n"
        "other=shuffle\n"
    )
    assert uosc_support.migrate_shuffle_control(text) == text


def test_plugin_and_lua_versions_match() -> None:
    init_src = (MPV / "__init__.py").read_text(encoding="utf-8")
    plugin_version = re.search(r'PLUGIN_VERSION\s*=\s*"([^"]+)"', init_src).group(1)
    lua_src = MAIN_LUA.read_text(encoding="utf-8")
    lua_version = re.search(r"local MEDEIA_LUA_VERSION\s*=\s*'([^']+)'", lua_src).group(1)
    assert plugin_version == lua_version == NEW_VERSION


@pytest.mark.skipif(not (LUAC or LUA), reason="no Lua compiler available")
def test_main_lua_syntax() -> None:
    cmd = [LUAC, "-p", str(MAIN_LUA)] if LUAC else [LUA, "-e", f"assert(loadfile({json.dumps(str(MAIN_LUA))}))"]
    res = subprocess.run(cmd, capture_output=True, text=True)
    assert res.returncode == 0, res.stderr


def test_about_menu_is_wired() -> None:
    src = MAIN_LUA.read_text(encoding="utf-8")
    show_menu = src[src.index("function M.show_menu()"):]
    show_menu = show_menu[: show_menu.index("\nend\n")]
    assert re.search(r"title = [\"']About[\"'].*MEDEIA_LUA_VERSION.*'medios-about-menu'", show_menu)
    assert "mp.register_script_message('medios-about-menu'" in src
    about = src[src.index("function M.show_about_menu()"):]
    about = about[: about.index("\nend\n")]
    assert "'About Medeia Macina'" in about
    assert "'Plugin / Lua UI Version'" in about and "MEDEIA_LUA_VERSION" in about
    assert "'Playback Mode'" in about and "user-data/medeia/playback-mode" in about
    assert "'not loaded'" in about
    assert "'Config Directory'" in about and "'expand-path', '~~/'" in about
    assert "'Back'" in about and "'medios-show-menu'" in about


def test_broken_uosc_loader_shim_is_removed() -> None:
    """scripts/uosc.lua claimed the script name 'uosc' and pointed at a missing
    nested path, so the real uosc loaded as 'uosc2' and menu messages broke."""
    scripts = CONFIG / "scripts"
    assert not (scripts / "uosc.lua").exists()
    assert (scripts / "uosc" / "main.lua").is_file()


def test_uosc_loader_candidates_skip_removed_shim() -> None:
    ipc_src = (MPV / "mpv_ipc.py").read_text(encoding="utf-8")
    lua_src = MAIN_LUA.read_text(encoding="utf-8")
    assert '"scripts" / "uosc.lua"' not in ipc_src
    assert "'scripts/uosc.lua'" not in lua_src
    assert 'portable_config_dir / "scripts" / "uosc" / "main.lua"' in ipc_src
    assert "'scripts/uosc/main.lua'" in lua_src
