"""Tests for plugin boundary hygiene: lazy optional deps, public mpv helpers, and PLUGIN_DEPENDS."""

from __future__ import annotations

import importlib
import importlib.util
import sys
from pathlib import Path
from unittest import mock

import pytest

ROOT = Path(__file__).resolve().parents[1]


def _load_plugin_pkg(name: str):
    init_file = ROOT / name / "__init__.py"
    mod_name = f'_mm_hygiene_{name}'
    spec = importlib.util.spec_from_file_location(
        mod_name, init_file, submodule_search_locations=[str(init_file.parent)]
    )
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[mod_name] = mod
    spec.loader.exec_module(mod)
    return mod


def test_scp_imports_cleanly_without_paramiko(monkeypatch):
    monkeypatch.setitem(sys.modules, "paramiko", None)
    monkeypatch.setitem(sys.modules, "scp", None)
    mod = _load_plugin_pkg("scp")
    plugin = mod.SCP({})
    assert plugin.PLUGIN_NAME == "scp"
    assert any("paramiko" in r for r in plugin.PLUGIN_REQUIRES)
    conn_mod = importlib.import_module('_mm_hygiene_scp._connection')
    with pytest.raises(RuntimeError, match="paramiko"):
        conn_mod.connect_ssh('localhost', 22, 'u', 'p', '', 5, False, False)


def test_mpv_public_extension_helpers(monkeypatch):
    mpv_mod = _load_plugin_pkg("mpv")
    ipc_mod = importlib.import_module('_mm_hygiene_mpv.mpv_ipc')
    helper_mod = importlib.import_module('_mm_hygiene_mpv.pipeline_helper')

    assert callable(ipc_mod.check_mpv_availability)
    assert callable(helper_mod.run_op)

    with mock.patch.object(ipc_mod, "_check_mpv_availability", return_value=(True, None)) as m_avail:
        assert ipc_mod.check_mpv_availability() == (True, None)
        m_avail.assert_called_once_with()

    with mock.patch.object(helper_mod, "_run_op", return_value={"ok": True, "op": "ping"}) as m_op:
        assert helper_mod.run_op("ping", {"a": 1}) == {"ok": True, "op": "ping"}
        m_op.assert_called_once_with("ping", {"a": 1})

    assert 'ytdlp' in getattr(mpv_mod.Mpv, 'PLUGIN_DEPENDS', ())


@pytest.mark.parametrize(
    ("folder", "class_name", "expected_deps"),
    [
        ("hifi", "HIFI", ("tidal",)),
        ("metadata_plus", "MetadataPlus", ("tidal", "ytdlp")),
        ("libgen", "Libgen", ("metadata_plus",)),
        ("archiveorg", "ArchiveOrg", ("metadata_plus",)),
        ("matrix", "Matrix", ("hydrusnetwork",)),
        ("mpv", "Mpv", ("ytdlp",)),
    ],
)
def test_cross_plugin_depends_declared(folder: str, class_name: str, expected_deps: tuple[str, ...]):
    mod = _load_plugin_pkg(folder)
    cls = getattr(mod, class_name)
    deps = tuple(getattr(cls, "PLUGIN_DEPENDS", ()) or ())
    for dep in expected_deps:
        assert dep in deps, f'{folder}.{class_name} missing PLUGIN_DEPENDS entry {dep!r}'
