import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


def test_clip_region_geometry():
    node = shutil.which("node")
    if not node:
        pytest.skip("node is not installed")
    result = subprocess.run(
        [node, "--test", str(ROOT / "tests" / "test_clip_region.mjs")],
        capture_output=True, text=True, timeout=30,
    )
    assert result.returncode == 0, result.stdout + result.stderr


def test_clip_region_editor_is_wired_into_reader():
    web = ROOT / "foliate" / "web"
    clips = (web / "foliate" / "reader-clips.js").read_text(encoding="utf-8")
    editor = (web / "foliate" / "clip-region.js").read_text(encoding="utf-8")
    html = (web / "reader.html").read_text(encoding="utf-8")
    assert "bindClipRegion" in clips
    assert ">Capture</button>" in clips and ">Cancel</button>" in clips
    assert "requestAnimationFrame" in editor
    css = html[html.index("#clip-region-overlay {"):html.index("#clip-toast {")]
    assert "touch-action: none" in css
    assert ".clip-region-handle {" in css
