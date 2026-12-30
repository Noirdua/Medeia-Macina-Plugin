from __future__ import annotations

import importlib
import os
import shutil
import sys
import time
from pathlib import Path

import pytest

PLUGIN_REPO_ROOT = Path(__file__).resolve().parents[1]
if str(PLUGIN_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(PLUGIN_REPO_ROOT))

djvu = importlib.import_module("foliate.djvu")
reader_files = importlib.import_module("foliate.reader_files")

needs_ddjvu = pytest.mark.skipif(not shutil.which("ddjvu"), reason="DjVuLibre not installed")
posix_only = pytest.mark.skipif(os.name == "nt", reason="fake shell tools are POSIX only")


def _sample(tmp_path: Path, name: str = "book.djvu", source: str = "/tmp/djvu-text-sample.djvu") -> Path:
    src = Path(source)
    if not src.is_file():
        pytest.skip("sample DjVu missing")
    target = tmp_path / name
    shutil.copy(src, target)
    return target


def _script(path: Path, body: str) -> None:
    path.write_text("#!/bin/sh\n" + body + "\n")
    path.chmod(0o755)


def test_djvu_is_a_supported_book_format():
    assert reader_files.is_book_filename("Some Book.djvu")
    assert reader_files.is_book_filename("scan.DJV")
    assert reader_files.book_mime_for_name("book.djvu") == "image/vnd.djvu"
    plugin = importlib.import_module("foliate").FoliatePlugin({})
    assert "djvu" in plugin.BOOK_EXTENSIONS
    assert "POST /djvu-text" in plugin.HTTP_ROUTES


def test_djvu_detection(tmp_path):
    sample = _sample(tmp_path)
    assert djvu.looks_like_djvu(sample)
    cached = tmp_path / "abc.bin"
    shutil.copy(sample, cached)
    assert djvu.looks_like_djvu(cached)  # detected by header
    assert djvu.looks_like_djvu(tmp_path / "missing", "image/vnd.djvu")
    other = tmp_path / "x.pdf"
    other.write_bytes(b"%PDF-1.4\n")
    assert not djvu.looks_like_djvu(other, "x.pdf")
    assert djvu.pdf_filename_for("Title.djvu") == "Title.pdf"


def test_missing_djvulibre_gives_install_hint(tmp_path, monkeypatch):
    monkeypatch.setattr(djvu.tempfile, "gettempdir", lambda: str(tmp_path / "cache"))
    sample = _sample(tmp_path)
    monkeypatch.setattr(djvu, "find_djvu_tool", lambda tool: None)
    status = djvu.prepare_djvu_pdf(sample, retry=True)
    assert status["state"] == "error"
    assert status["missing_tool"] is True
    assert "winget install --id DjVuLibre.DjView" in status["error"]
    with pytest.raises(djvu.DjVuError) as info:
        djvu.extract_djvu_text(sample)
    assert info.value.missing_tool


def test_windows_install_paths_are_checked(monkeypatch):
    monkeypatch.setenv("ProgramFiles(x86)", r"C:\Program Files (x86)")
    paths = [str(p).lower().replace("/", "\\") for p in djvu._windows_candidates("ddjvu")]
    assert any(p.endswith(r"program files (x86)\djvulibre\ddjvu.exe") for p in paths)


@posix_only
def test_convert_with_fake_tools_and_cache(tmp_path, monkeypatch):
    bindir = tmp_path / "fakebin"
    bindir.mkdir()
    real = shutil.which("ddjvu")
    if real:
        _script(bindir / "ddjvu", f'exec "{real}" "$@"')
    else:
        _script(
            bindir / "ddjvu",
            'for last; do :; done\necho "-------- page 1 -------" >&2\nprintf "%%PDF-1.4 fake\\n%%%%EOF\\n" > "$last"',
        )
    _script(bindir / "djvused", "echo 2")
    monkeypatch.setenv("PATH", f"{bindir}{os.pathsep}{os.environ.get('PATH', '')}")
    monkeypatch.delenv("MEDEIA_DJVULIBRE_DIR", raising=False)
    monkeypatch.setattr(djvu.tempfile, "gettempdir", lambda: str(tmp_path / "cache"))
    sample = _sample(tmp_path)
    pdf = djvu.wait_for_djvu_pdf(sample)
    assert pdf.read_bytes().startswith(b"%PDF")
    status = djvu.prepare_djvu_pdf(sample)
    assert status["state"] == "ready" and status["cached"] is True


@posix_only
def test_failed_conversion_is_reported_once(tmp_path, monkeypatch):
    bindir = tmp_path / "badbin"
    bindir.mkdir()
    _script(bindir / "ddjvu", "echo 'ddjvu: broken file' >&2\nexit 10")
    monkeypatch.setenv("PATH", str(bindir))
    monkeypatch.setattr(djvu.tempfile, "gettempdir", lambda: str(tmp_path / "cache"))
    sample = _sample(tmp_path)
    with pytest.raises(djvu.DjVuError) as info:
        djvu.wait_for_djvu_pdf(sample)
    assert "broken file" in str(info.value)
    status = djvu.prepare_djvu_pdf(sample)
    assert status["state"] == "error"


@needs_ddjvu
def test_convert_djvu_to_pdf_and_cache(tmp_path, monkeypatch):
    monkeypatch.setattr(djvu.tempfile, "gettempdir", lambda: str(tmp_path / "cache"))
    sample = _sample(tmp_path)
    status = djvu.prepare_djvu_pdf(sample, retry=True)
    assert status["state"] in {"converting", "ready"}
    deadline = time.time() + 60
    while status["state"] == "converting" and time.time() < deadline:
        time.sleep(0.1)
        status = djvu.prepare_djvu_pdf(sample)
    assert status["state"] == "ready", status
    pdf = djvu.wait_for_djvu_pdf(sample)
    assert pdf.read_bytes().startswith(b"%PDF")
    again = djvu.prepare_djvu_pdf(sample)
    assert again["cached"] is True
    assert again["pdf_path"] == pdf


@needs_ddjvu
def test_extract_djvu_text(tmp_path):
    sample = _sample(tmp_path)
    result = djvu.extract_djvu_text(sample)
    assert result["has_text"] is True
    assert "Hello DjVu text layer" in result["text"]
    assert "Page two of the book" in result["text"]
    assert "\x1f" not in result["text"] and "\x0c" not in result["text"]
    plugin = importlib.import_module("foliate").FoliatePlugin({})
    code, payload = plugin.handle_http_route("POST", "/djvu-text", body={"path": str(sample)})
    assert code == 200 and "tarot" in payload["text"]


@needs_ddjvu
def test_djvu_without_text_layer_explains(tmp_path):
    target = _sample(tmp_path, "scan.djvu", "/tmp/djvu-notext-sample.djvu")
    result = djvu.extract_djvu_text(target)
    assert result["has_text"] is False
    assert "no embedded text layer" in result["message"]


def test_djvu_text_route_rejects_non_djvu(tmp_path):
    other = tmp_path / "note.txt"
    other.write_text("hello")
    plugin = importlib.import_module("foliate").FoliatePlugin({})
    code, payload = plugin.handle_http_route("POST", "/djvu-text", body={"path": str(other)})
    assert code == 400
    assert payload["ok"] is False
