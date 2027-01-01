import shutil
import subprocess
from pathlib import Path

import pytest


def test_reader_gui_link_javascript():
    node = shutil.which("node")
    if not node:
        pytest.skip("node is not installed")
    script = Path(__file__).with_name("test_reader_gui_link.mjs")
    result = subprocess.run([node, "--test", str(script)], capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stdout + result.stderr


def test_clip_viewer_opens_gui_details():
    root = Path(__file__).resolve().parents[1] / "foliate" / "web" / "foliate"
    clips = (root / "reader-clips.js").read_text(encoding="utf-8")
    assert "openClipDetails(window, clip.hash, this.identity)" in clips
    assert "details" in (root / "gui-link.js").read_text(encoding="utf-8")
