"""Commands built by the mpv Lua script must use names the base CLI registers.

Set MEDEIA_MACINA_ROOT to the base checkout to also run them through
`CLI.py pipeline` (skipped when the base repo is not available).
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
LUA = (ROOT / "mpv" / "LUA" / "main.lua").read_text(encoding="utf-8")

BASE = Path(os.environ.get("MEDEIA_MACINA_ROOT", str(ROOT.parent / "Medeia-Macina")))


def _find_api_root() -> Path:
    env_api = os.environ.get("MEDEIA_API_ROOT", "").strip()
    if env_api:
        return Path(env_api)
    if (BASE / "SYS").is_dir():
        return BASE
    for name in ("medeia-macina-api", "Medeia-Macina-API", "Medeia-Macina-Api"):
        cand = ROOT.parent / name
        if (cand / "SYS").is_dir():
            return cand
    return BASE


API_ROOT = _find_api_root()


def test_no_stale_tag_command() -> None:
    assert not re.search(r"['|]\s*tag -(add|get|delete)", LUA)
    assert "' | metadata -add -tag '" in LUA


def test_no_stale_relationship_flags() -> None:
    assert "-to-hash" not in LUA
    assert "add-relationship -store" not in LUA


def test_screenshot_and_trim_pass_path_flag() -> None:
    assert "' -path ' .. quote_pipeline_arg((tostring(out_path)" in LUA
    assert "' ' .. quote_pipeline_arg(output_path)" not in LUA


def _registered_names() -> set[str]:
    sys.path.insert(0, str(API_ROOT))
    from SYS.cmdlet_catalog import list_cmdlet_names  # type: ignore

    return {n.lower() for n in list_cmdlet_names()}


needs_base = pytest.mark.skipif(
    not (BASE / "CLI.py").exists() or not (API_ROOT / "SYS").is_dir(),
    reason="base Medeia-Macina CLI or API checkout not found",
)


@needs_base
def test_every_command_head_used_by_lua_is_registered() -> None:
    heads = set()
    for literal in re.findall(r"'([^'\n]*)'", LUA):
        for stage in literal.split("|"):
            words = stage.strip().split()
            if words and re.fullmatch(r"\.?[a-z][a-z\-]*", words[0]):
                if words[0] in {"file", "metadata", "tag", "add-relationship", "get-metadata", ".mpv"}:
                    heads.add(words[0])
    assert heads, "no pipeline commands found"
    unknown = heads - _registered_names()
    assert not unknown, f"unregistered commands used by mpv: {sorted(unknown)}"


def _run(command: str) -> subprocess.CompletedProcess:
    env = {**os.environ, "PYTHONPATH": os.pathsep.join([str(API_ROOT), str(BASE)])}
    return subprocess.run(
        [sys.executable, str(BASE / "CLI.py"), "pipeline", "--pipeline", command],
        cwd=str(BASE),
        capture_output=True,
        text=True,
        timeout=120,
        env=env,
    )


@needs_base
@pytest.mark.parametrize(
    "command",
    [
        'metadata -add -tag "test"',
        'metadata -add -tag "a,b"',
        'metadata -relationship -add -instance "rpi" -king ' + "a" * 64,
    ],
)
def test_current_syntax_is_known(command: str) -> None:
    result = _run(command)
    assert "Unknown command" not in (result.stdout + result.stderr)


@needs_base
def test_old_tag_command_is_unknown() -> None:
    result = _run('tag -add "test"')
    assert re.search(r"Unknown (?:Medeia )?command: tag", result.stdout + result.stderr)


def test_mpv_start_returns_the_popen() -> None:
    src = (ROOT / "mpv" / "mpv_ipc.py").read_text(encoding="utf-8")
    start = src[src.index("    def start("):src.index("def get_ipc_pipe_path")]
    assert "-> Optional[subprocess.Popen]" in start
    assert "return subprocess.Popen(" in start
