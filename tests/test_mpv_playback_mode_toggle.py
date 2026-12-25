"""Collect the mpv playback-mode toggle tests in the CI test run.

The tests live in mpv/tests/, but `mpv/` is the mpv plugin package (its
__init__.py imports PluginCore), so pytest cannot collect files under
mpv/tests/ directly. Load that module by file path instead.
"""

from __future__ import annotations

import importlib.util
from pathlib import Path

_PATH = Path(__file__).resolve().parents[1] / "mpv" / "tests" / "test_playback_mode_toggle.py"
_spec = importlib.util.spec_from_file_location("medeia_mpv_playback_mode_toggle_tests", _PATH)
assert _spec is not None and _spec.loader is not None
_module = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_module)

for _name in dir(_module):
    if _name.startswith("test_"):
        globals()[_name] = getattr(_module, _name)
