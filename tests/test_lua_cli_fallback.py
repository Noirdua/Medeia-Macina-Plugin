"""Verify mpv/LUA/main.lua falls back to sibling CLI directories when launched standalone."""

from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
LUA = (ROOT / "mpv" / "LUA" / "main.lua").read_text(encoding="utf-8")


def _extract_sibling_names() -> list[str]:
    match = re.search(
        r"local\s+_SIBLING_CLI_DIR_NAMES\s*=\s*\{(.*?)\}",
        LUA,
        flags=re.DOTALL,
    )
    assert match, "_SIBLING_CLI_DIR_NAMES table not found in main.lua"
    return re.findall(r"'([^']+)'", match.group(1))


def test_lua_sibling_cli_names_cover_case_variants() -> None:
    names = _extract_sibling_names()
    for expected in (
        "Medeia-Macina-CLI",
        "Medeia-Macina-cli",
        "medeia-macina-cli",
        "Medeia-Macina",
        "Medios-Macina",
    ):
        assert expected in names


def test_detect_repo_root_checks_sibling_cli_after_upward_search() -> None:
    fn_match = re.search(
        r"local function _detect_repo_root\(\)(.*?)\nend\n",
        LUA,
        flags=re.DOTALL,
    )
    assert fn_match, "_detect_repo_root() not found"
    body = fn_match.group(1)
    up_idx = body.find("find_up(base, 'CLI.py'")
    sib_idx = body.find("find_sibling_cli(base")
    assert up_idx != -1, "upward CLI.py lookup missing"
    assert sib_idx != -1, "sibling CLI fallback missing"
    assert up_idx < sib_idx, "upward lookup should run before sibling fallback"


def test_sibling_cli_fallback_simulation(tmp_path: Path) -> None:
    """Simulate the Lua find_sibling_cli walk from a sibling API repo."""
    names = _extract_sibling_names()
    api_lua_dir = tmp_path / "medeia-macina-api" / "plugins" / "mpv" / "LUA"
    api_lua_dir.mkdir(parents=True)
    cli_dir = tmp_path / "Medeia-Macina-cli"
    cli_dir.mkdir()
    (cli_dir / "CLI.py").write_text("# cli", encoding="utf-8")

    found: Path | None = None
    cur = api_lua_dir
    for _ in range(9):
        for name in names:
            if (cur / name / "CLI.py").exists():
                found = cur / name
                break
        if found is not None or cur.parent == cur:
            break
        cur = cur.parent

    assert found == cli_dir
