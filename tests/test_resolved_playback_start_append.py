"""The extension's start-time and queue options reach mpv's loadfile through the helper."""

from __future__ import annotations

import importlib.util
import os
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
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

pytestmark = pytest.mark.skipif(
    not (API_ROOT / "plugins").is_dir(), reason="base Medeia-Macina API checkout not found"
)


@pytest.fixture()
def helper(monkeypatch):
    monkeypatch.syspath_prepend(str(BASE))
    monkeypatch.syspath_prepend(str(API_ROOT))
    # The plugin normally lives at <base>/plugins/mpv; point that package at this checkout.
    import types

    import plugins  # base package

    pkg = types.ModuleType("plugins.mpv")
    pkg.__path__ = [str(ROOT / "mpv")]
    monkeypatch.setitem(sys.modules, "plugins.mpv", pkg)
    monkeypatch.setattr(plugins, "mpv", pkg, raising=False)
    spec = importlib.util.spec_from_file_location("pipeline_helper_under_test", ROOT / "mpv" / "pipeline_helper.py")
    mod = importlib.util.module_from_spec(spec)
    try:
        spec.loader.exec_module(mod)  # type: ignore[union-attr]
    except Exception as exc:  # base deps (httpx, ...) missing in this interpreter
        pytest.skip("pipeline_helper not importable here: %s" % exc)
    sent = []
    monkeypatch.setattr(mod, "_helper_send", lambda cmd, label="": sent.append(list(cmd)) or True)
    monkeypatch.setattr(mod, "_append_helper_log", lambda *a, **k: None)
    mod._sent = sent
    return mod


def _loadfile(mod):
    return [c for c in mod._sent if c and c[0] == "loadfile"][0]


def test_replace_is_the_default_and_unpauses(helper):
    assert helper._load_resolved_playback({"url": "https://h/v.mp4", "title": "T"})
    cmd = _loadfile(helper)
    assert cmd[2] == "replace" and "start" not in cmd[4]
    assert ["set_property", "pause", "no"] in helper._sent


def test_start_becomes_a_loadfile_option(helper):
    helper._load_resolved_playback({"url": "https://h/v.mp4"}, start=621)
    assert _loadfile(helper)[4]["start"] == "621"
    helper._sent.clear()
    helper._load_resolved_playback({"url": "https://h/v.mp4"}, start=12.5)
    assert _loadfile(helper)[4]["start"] == "12.5"
    helper._sent.clear()
    helper._load_resolved_playback({"url": "https://h/v.mp4"}, start=0)
    assert "start" not in _loadfile(helper)[4]


def test_append_queues_without_unpausing(helper):
    helper._load_resolved_playback({"url": "https://h/v.mp4"}, append=True)
    assert _loadfile(helper)[2] == "append-play"
    assert ["set_property", "pause", "no"] not in helper._sent
