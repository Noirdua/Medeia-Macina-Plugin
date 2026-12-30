from __future__ import annotations

import importlib
import shutil
import sys
import zipfile
from pathlib import Path

import pytest

PLUGIN_REPO_ROOT = Path(__file__).resolve().parents[1]
if str(PLUGIN_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(PLUGIN_REPO_ROOT))

text_note = importlib.import_module("foliate.text_note")

HASH = "a" * 64


class FakeBackend:
    def __init__(self, notes=None):
        self.notes = dict(notes or {})
        self.saved = []

    def get_note(self, file_hash):
        return dict(self.notes)

    def set_note(self, file_hash, name, text):
        self.notes[name] = text
        self.saved.append((file_hash, name, text))
        return True


class FakeHydrus:
    def __init__(self, backend):
        self.backend = backend

    def resolve_backend(self, instance):
        return instance or "rpi", self.backend

    def download_hash_to_temp(self, file_hash, store_name=None):
        return None


def _epub(path: Path) -> Path:
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("mimetype", "application/epub+zip")
        z.writestr(
            "META-INF/container.xml",
            '<?xml version="1.0"?><container xmlns="urn:oasis:names:tc:opendocument:xmlns:container">'
            '<rootfiles><rootfile full-path="OEBPS/content.opf" media-type="application/oebps-package+xml"/></rootfiles></container>',
        )
        z.writestr(
            "OEBPS/content.opf",
            '<?xml version="1.0"?><package xmlns="http://www.idpf.org/2007/opf"><manifest>'
            '<item id="c2" href="ch2.xhtml" media-type="application/xhtml+xml"/>'
            '<item id="c1" href="ch1.xhtml" media-type="application/xhtml+xml"/>'
            '</manifest><spine><itemref idref="c1"/><itemref idref="c2"/></spine></package>',
        )
        z.writestr("OEBPS/ch1.xhtml", "<html><head><title>x</title><style>p{}</style></head><body><h1>Chapter One</h1><p>Hello &amp; welcome</p></body></html>")
        z.writestr("OEBPS/ch2.xhtml", "<html><body><p>Second chapter<br/>next line</p></body></html>")
    return path


def _pdf(path: Path) -> Path:
    from pypdf import PdfWriter
    from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

    writer = PdfWriter()
    page = writer.add_blank_page(width=300, height=300)
    font = DictionaryObject({NameObject("/Type"): NameObject("/Font"), NameObject("/Subtype"): NameObject("/Type1"), NameObject("/BaseFont"): NameObject("/Helvetica")})
    page[NameObject("/Resources")] = DictionaryObject({NameObject("/Font"): DictionaryObject({NameObject("/F1"): writer._add_object(font)})})
    stream = DecodedStreamObject()
    stream.set_data(b"BT /F1 18 Tf 20 200 Td (Tarot PDF text) Tj ET")
    page[NameObject("/Contents")] = writer._add_object(stream)
    with path.open("wb") as handle:
        writer.write(handle)
    return path


@pytest.fixture()
def hydrus(monkeypatch):
    backend = FakeBackend()
    fake = FakeHydrus(backend)
    import PluginCore.registry as registry

    monkeypatch.setattr(registry, "get_plugin", lambda name, config=None: fake if name == "hydrusnetwork" else None)
    return backend


def test_epub_text_follows_spine_order(tmp_path):
    text = text_note.extract_epub_text(_epub(tmp_path / "b.epub"))
    assert "Chapter One" in text and "Hello & welcome" in text
    assert text.index("Chapter One") < text.index("Second chapter")
    assert "next line" in text
    assert "<" not in text


def test_pdf_text(tmp_path):
    pytest.importorskip("pypdf")
    text = text_note.extract_pdf_text(_pdf(tmp_path / "b.pdf"))
    assert "Tarot PDF text" in text


def test_save_epub_text_to_note(tmp_path, hydrus):
    book = _epub(tmp_path / "b.epub")
    result = text_note.save_text_note(file_hash=HASH, instance="rpi", path=str(book))
    assert result["saved"] is True
    assert hydrus.saved[0][1] == "text"
    assert "Chapter One" in hydrus.notes["text"]


def test_existing_text_note_requires_overwrite(tmp_path, hydrus):
    hydrus.notes["text"] = "old text"
    book = _epub(tmp_path / "b.epub")
    result = text_note.save_text_note(file_hash=HASH, path=str(book))
    assert result["exists"] is True and result["saved"] is False
    assert hydrus.notes["text"] == "old text"
    result = text_note.save_text_note(file_hash=HASH, path=str(book), overwrite=True)
    assert result["saved"] is True and result["overwritten"] is True
    assert "Chapter One" in hydrus.notes["text"]


def test_detect_kinds(tmp_path):
    assert text_note.detect_book_kind(tmp_path / "none", "Book.PDF") == "pdf"
    assert text_note.detect_book_kind(tmp_path / "none", "image/vnd.djvu") == "djvu"
    assert text_note.detect_book_kind(_epub(tmp_path / "cached.bin")) == "epub"


def test_non_hydrus_rejected(hydrus):
    with pytest.raises(text_note.TextNoteError):
        text_note.save_text_note(file_hash="", path="/tmp/x.pdf")


@pytest.mark.skipif(not shutil.which("djvutxt"), reason="DjVuLibre not installed")
def test_save_djvu_text_to_note(tmp_path, hydrus):
    src = Path("/tmp/djvu-text-sample.djvu")
    if not src.is_file():
        pytest.skip("sample missing")
    book = tmp_path / "book.djvu"
    shutil.copy(src, book)
    result = text_note.save_text_note(file_hash=HASH, path=str(book))
    assert result["saved"] is True and result["kind"] == "djvu"
    assert "Hello DjVu text layer" in hydrus.notes["text"]


def test_route_registered():
    plugin = importlib.import_module("foliate").FoliatePlugin({})
    assert "POST /text-note" in plugin.HTTP_ROUTES
    code, payload = plugin.handle_http_route("POST", "/text-note", body={"hash": ""})
    assert code == 400 and payload["ok"] is False
