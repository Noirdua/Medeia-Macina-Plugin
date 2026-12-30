"""'Play with mpv' appends to a running mpv playlist instead of replacing it."""

from __future__ import annotations

import importlib
import importlib.util
import os
import sys
import types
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
def mpv_pkg(monkeypatch):
    monkeypatch.syspath_prepend(str(BASE))
    monkeypatch.syspath_prepend(str(API_ROOT))
    try:
        import plugins
    except Exception as exc:  # pragma: no cover
        pytest.skip("base plugins package not importable: %s" % exc)
    spec = importlib.util.spec_from_file_location(
        "plugins.mpv", ROOT / "mpv" / "__init__.py", submodule_search_locations=[str(ROOT / "mpv")]
    )
    pkg = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, "plugins.mpv", pkg)
    monkeypatch.setattr(plugins, "mpv", pkg, raising=False)
    spec.loader.exec_module(pkg)
    for name in ("plugins.mpv.commands", "plugins.mpv.mpv_ipc", "plugins.mpv.subtitle_config"):
        monkeypatch.delitem(sys.modules, name, raising=False)
    try:
        commands = importlib.import_module("plugins.mpv.commands")
        init = importlib.import_module("plugins.mpv")
    except Exception as exc:
        pytest.skip("mpv plugin not importable here: %s" % exc)
    return commands, init


class FakeMpv:
    """Records IPC commands and simulates mpv's playlist."""

    def __init__(self, running: bool, playlist=None):
        self.running = running
        self.playlist = list(playlist or [])
        self.sent = []
        self.started_with = []

    def send(self, cmd, silent=False, wait=True):
        command = list(cmd.get("command") or [])
        self.sent.append(command)
        if not self.running:
            return None
        if command and command[0] in ("loadfile", "loadlist"):
            mode = command[2] if len(command) > 2 else "replace"
            if mode == "replace":
                self.playlist = [command[1]]
            else:
                self.playlist.append(command[1])
        return {"error": "success"}

    def loads(self):
        return [c for c in self.sent if c and c[0] in ("loadfile", "loadlist")]


@pytest.fixture()
def env(mpv_pkg, monkeypatch):
    commands, init = mpv_pkg

    def make(running: bool, playlist=None):
        fake = FakeMpv(running, playlist)
        monkeypatch.setattr(commands, "_send_ipc_command", lambda cmd, silent=False, wait=True: fake.send(cmd, silent, wait))
        monkeypatch.setattr(commands, "_get_playlist", lambda silent=False: list(
            {"filename": f} for f in fake.playlist
        ) if fake.running else None)
        monkeypatch.setattr(commands, "_ensure_ytdl_cookies", lambda *a, **k: None)
        monkeypatch.setattr(commands, "_schedule_notes_prefetch", lambda *a, **k: None)
        monkeypatch.setattr(commands, "_start_mpv", lambda items, config=None, start_opts=None: fake.started_with.append(list(items)))
        monkeypatch.setattr(commands.MPV, "is_running", lambda self: fake.running, raising=False)
        return fake

    return commands, init, make


def _items(*paths):
    return [{"path": p} for p in paths]


def test_append_play_appends_without_replacing_current_playback(env):
    commands, _init, make = env
    fake = make(True, ["/media/current.mp4"])
    started = commands._queue_items(_items("/media/new.mp4"), clear_first=False, config={}, start_opts={}, wait=False, append_play=True)
    assert started is False
    loads = fake.loads()
    assert len(loads) == 1
    assert loads[0][2] == "append-play"
    assert fake.playlist[0] == "/media/current.mp4"
    assert len(fake.playlist) == 2
    assert not any(c[0] == "playlist-clear" for c in fake.sent)
    assert fake.started_with == []


def test_plain_append_is_unchanged_for_pipe_queueing(env):
    commands, _init, make = env
    fake = make(True, ["/media/current.mp4"])
    commands._queue_items(_items("/media/new.mp4"), config={}, start_opts={}, wait=False)
    assert fake.loads()[0][2] == "append"


def test_replace_still_replaces_when_requested(env):
    commands, _init, make = env
    fake = make(True, ["/media/current.mp4"])
    commands._queue_items(_items("/media/new.mp4"), clear_first=True, config={}, start_opts={}, wait=False, append_play=True)
    loads = fake.loads()
    assert loads[0][2] == "replace"
    assert fake.playlist == ["/media/new.mp4"]


def test_multi_item_append_play_queues_all_in_order(env):
    commands, _init, make = env
    fake = make(True, ["/media/current.mp4"])
    commands._queue_items(
        _items("/media/a.mp4", "/media/b.mp4", "/media/c.mp4"),
        clear_first=False, config={}, start_opts={}, wait=False, append_play=True,
    )
    loads = fake.loads()
    assert [c[2] for c in loads] == ["append-play", "append-play", "append-play"]
    assert [c[1] for c in loads] == ["/media/a.mp4", "/media/b.mp4", "/media/c.mp4"]
    assert fake.playlist[0] == "/media/current.mp4"
    assert len(fake.playlist) == 4


def test_titled_items_use_loadlist_append_play(env):
    commands, _init, make = env
    fake = make(True, ["/media/current.mp4"])
    commands._queue_items([{"path": "/media/new.mp4", "title": "New"}], clear_first=False, config={}, start_opts={}, wait=False, append_play=True)
    loads = fake.loads()
    assert loads[0][0] == "loadlist"
    assert loads[0][2] == "append-play"
    assert "New" in loads[0][1]


def test_idle_running_mpv_gets_append_play(env):
    commands, _init, make = env
    fake = make(True, [])
    commands._queue_items(_items("/media/new.mp4"), clear_first=False, config={}, start_opts={}, wait=False, append_play=True)
    assert fake.loads()[0][2] == "append-play"
    assert fake.started_with == []


def test_mpv_not_running_launches_with_items_in_order(env):
    commands, _init, make = env
    fake = make(False)
    started = commands._queue_items(
        _items("/media/a.mp4", "/media/b.mp4"),
        clear_first=False, config={}, start_opts={}, wait=False, append_play=True,
    )
    assert started is True
    assert len(fake.started_with) == 1
    assert [i["path"] for i in fake.started_with[0]] == ["/media/a.mp4", "/media/b.mp4"]


def test_plugin_version_bumped(mpv_pkg):
    _commands, init = mpv_pkg
    assert init.Mpv.PLUGIN_VERSION == "2026-12-30.1"


def test_http_play_defaults_to_append_and_honours_replace(mpv_pkg, monkeypatch):
    _commands, init = mpv_pkg
    import medeia_api.file_access as file_access
    import medeia_api.media_playback as media_playback

    calls = []

    def fake_file(target, **kwargs):
        calls.append(("file", str(target), kwargs))
        return {"ok": True}

    def fake_url(url, **kwargs):
        calls.append(("url", url, kwargs))
        return {"ok": True}

    monkeypatch.setattr(media_playback, "play_mpv_file", fake_file)
    monkeypatch.setattr(media_playback, "play_mpv_url", fake_url)
    monkeypatch.setattr(file_access, "resolve_view_file", lambda raw: Path("/media/song.mp3"))

    plugin = init.Mpv.__new__(init.Mpv)
    assert plugin.http_play({"body": {"path": "song.mp3"}})[0] == 200
    assert plugin.http_play({"body": {"path": "https://example.com/a.mp4"}})[0] == 200
    assert plugin.http_play({"body": {"path": "song.mp3", "replace": True}})[0] == 200
    assert plugin.http_play({"body": {"path": "https://example.com/a.mp4", "mode": "replace"}})[0] == 200
    assert plugin.http_play({"body": {"path": "song.mp3", "replace": "false"}})[0] == 200

    assert calls[0][0] == "file" and not calls[0][2].get("replace")
    assert calls[1][0] == "url" and not calls[1][2].get("replace")
    assert calls[2][2].get("replace") is True
    assert calls[3][2].get("replace") is True
    assert not calls[4][2].get("replace")
