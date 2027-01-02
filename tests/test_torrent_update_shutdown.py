from __future__ import annotations

import importlib
import importlib.util
import os
import sys
import threading
import types
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
API = Path(os.environ.get("MEDEIA_API_ROOT") or ROOT.parent / "medeia-macina-api")
for entry in (str(API),):
    if entry not in sys.path:
        sys.path.insert(0, entry)

pytestmark = pytest.mark.skipif(
    not (API / "PluginCore" / "plugin_update_lifecycle.py").is_file(),
    reason="API with plugin update hooks is not available",
)


def test_torrent_shutdown_saves_session_and_restarts(tmp_path, monkeypatch):
    pytest.importorskip("PluginCore")
    name = "_mm_torrent_update_test"
    spec = importlib.util.spec_from_file_location(
        name, ROOT / "torrent" / "__init__.py", submodule_search_locations=[str(ROOT / "torrent")]
    )
    plugin = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, name, plugin)
    spec.loader.exec_module(plugin)
    engine_mod = importlib.import_module(name + ".engine")
    monkeypatch.setitem(sys.modules, name + ".engine", engine_mod)

    events = []

    class Process:
        alive = True

        def poll(self):
            return None if self.alive else 0

        def wait(self, timeout=None):
            self.alive = False

    class Rpc:
        def call(self, method, params, timeout=None):
            events.append(method)

    monkeypatch.setattr(
        engine_mod,
        "default_dirs",
        lambda: (tmp_path / "incomplete", tmp_path / "complete", tmp_path / "state"),
    )
    engine = engine_mod.TorrentEngine()
    process = Process()
    engine._process = process
    engine._rpc = Rpc()
    engine._restored = True
    engine._thread = threading.Thread(target=lambda: engine._stop.wait(5), daemon=True)
    engine._thread.start()
    monkeypatch.setattr(engine_mod, "_ENGINE", engine)

    plugin.before_update()

    assert events == ["aria2.saveSession", "aria2.shutdown"]
    assert not process.alive
    assert engine_mod._ENGINE is None
    assert (tmp_path / "state" / "jobs.json").is_file()
    with pytest.raises(RuntimeError, match="updated"):
        engine._rpc_client()

    restarted = types.SimpleNamespace()
    monkeypatch.setattr(engine_mod, "get_engine", lambda: events.append("restart") or restarted)
    plugin.after_update()
    plugin.after_update()
    assert events[-1] == "restart"
    assert events.count("restart") == 1
