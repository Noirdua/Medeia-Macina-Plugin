"""HiFi is the same Tidal proxy client under a second plugin name."""

from __future__ import annotations

try:
    from plugins.tidal import Tidal
except ModuleNotFoundError:
    import importlib.util as _ilu
    import sys as _sys
    from pathlib import Path as _Path
    _tidal_init = _Path(__file__).resolve().parent.parent / "tidal" / "__init__.py"
    _spec = _ilu.spec_from_file_location(
        "_mm_sibling_tidal", _tidal_init, submodule_search_locations=[str(_tidal_init.parent)]
    )
    if _spec is None or _spec.loader is None:
        raise
    _mod = _ilu.module_from_spec(_spec)
    _sys.modules[_spec.name] = _mod
    _spec.loader.exec_module(_mod)
    Tidal = _mod.Tidal


class HIFI(Tidal):
    PLUGIN_NAME = "hifi"
    PLUGIN_DEPENDS = ("tidal",)
    PLUGIN_VERSION = "1.0.0"
    PLUGIN_AUTHOR = "Medeia"
    PLUGIN_DESCRIPTION = "HiFi Tidal proxy (same client as Tidal)."
    TABLE_AUTO_STAGES = {
        "hifi.track": ["download-file"],
    }
    URL = Tidal.URL_DOMAINS
