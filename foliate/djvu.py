"""DjVu support for the foliate-js reader.

Browsers cannot display DjVu, and foliate-js has no DjVu renderer. This module
converts a DjVu book to PDF with DjVuLibre's ddjvu -format=pdf so the existing
PDF reader (PDF.js inside foliate-js) can show it with the same controls.
Converted PDFs are cached by the SHA-256 of the DjVu file, so a book is
converted only once. Text extraction uses djvutxt.

DjVuLibre is an external program. When it is missing, callers get a clear
message with install instructions instead of a failure.
"""

from __future__ import annotations

import hashlib
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import Any, Dict, Optional, Tuple

DJVU_EXTENSIONS = {"djvu", "djv"}
DJVU_MIME_TYPES = {
    "image/vnd.djvu",
    "image/x-djvu",
    "image/djvu",
    "application/vnd.djvu",
    "application/x-djvu",
    "application/djvu",
}

INSTALL_HINT = (
    "DjVu support needs DjVuLibre, which is not installed on the API computer. "
    "On Windows install it with: winget install --id DjVuLibre.DjView -e "
    "(the DjVuLibre + DjView installer from https://djvu.sourceforge.net/ also works, "
    "or run: choco install djvulibre). On Debian/Ubuntu/Raspberry Pi OS run: "
    "sudo apt install djvulibre-bin . Then try again; no restart is needed."
)

_CONVERT_TIMEOUT = 60 * 60
_TEXT_TIMEOUT = 10 * 60
_PAGE_RE = re.compile(rb"-{4,}\s*page\s+(\d+)\s*-{4,}", re.IGNORECASE)

_LOCK = threading.Lock()
_JOBS: Dict[str, Dict[str, Any]] = {}


class DjVuError(Exception):
    """A DjVu conversion or extraction problem with a user-facing message."""

    def __init__(self, message: str, *, status: int = 500, missing_tool: bool = False) -> None:
        super().__init__(message)
        self.status = status
        self.missing_tool = missing_tool


def _suffix(name: str) -> str:
    text = str(name or "").strip().lower().split("?", 1)[0].split("#", 1)[0]
    return Path(text).suffix.lower().lstrip(".")


def is_djvu_name(name: str) -> bool:
    return _suffix(name) in DJVU_EXTENSIONS


def is_djvu_mime(mime: str) -> bool:
    return str(mime or "").split(";", 1)[0].strip().lower() in DJVU_MIME_TYPES


def is_djvu_bytes(head: bytes) -> bool:
    head = bytes(head or b"")
    return head.startswith(b"AT&TFORM") and head[12:16] in {b"DJVU", b"DJVM"}


def looks_like_djvu(path: Path, *names: str) -> bool:
    """True when a filename/mime hint says DjVu or the file header is DjVu."""
    for name in names:
        if is_djvu_name(name) or is_djvu_mime(name):
            return True
    try:
        with Path(path).open("rb") as handle:
            return is_djvu_bytes(handle.read(16))
    except Exception:
        return False


def pdf_filename_for(name: str) -> str:
    text = str(name or "").strip() or "book.djvu"
    stem = text
    if _suffix(text) in DJVU_EXTENSIONS:
        stem = text[: text.rfind(".")]
    return f"{stem or 'book'}.pdf"


def _windows_candidates(tool: str) -> list:
    exe = f"{tool}.exe"
    roots = []
    for env in ("ProgramFiles(x86)", "ProgramFiles", "ProgramW6432", "LOCALAPPDATA"):
        value = os.environ.get(env)
        if value:
            roots.append(Path(value))
    roots.extend([Path(r"C:\Program Files (x86)"), Path(r"C:\Program Files")])
    out = []
    seen = set()
    for root in roots:
        for folder in (root / "DjVuLibre", root / "Programs" / "DjVuLibre"):
            for candidate in (folder / exe, folder / "bin" / exe):
                key = str(candidate).lower()
                if key not in seen:
                    seen.add(key)
                    out.append(candidate)
    return out


def find_djvu_tool(tool: str) -> Optional[str]:
    """Locate ddjvu/djvutxt on PATH or in common DjVuLibre install folders."""
    override = os.environ.get("MEDEIA_DJVULIBRE_DIR", "").strip()
    if override:
        for candidate in (Path(override) / tool, Path(override) / f"{tool}.exe"):
            if candidate.is_file():
                return str(candidate)
    found = shutil.which(tool)
    if found:
        return found
    if os.name == "nt":
        for candidate in _windows_candidates(tool):
            try:
                if candidate.is_file():
                    return str(candidate)
            except Exception:
                continue
    else:
        for candidate in (Path("/usr/bin") / tool, Path("/usr/local/bin") / tool, Path("/opt/homebrew/bin") / tool):
            if candidate.is_file():
                return str(candidate)
    return None


def _no_window_kwargs() -> Dict[str, Any]:
    if os.name == "nt":
        return {"creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)}
    return {}


def djvu_cache_dir() -> Path:
    cache = Path(tempfile.gettempdir()) / "medeia-reader-cache" / "djvu"
    cache.mkdir(parents=True, exist_ok=True)
    return cache


def file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with Path(path).open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _valid_pdf(path: Path) -> bool:
    try:
        if not path.is_file() or path.stat().st_size < 8:
            return False
        with path.open("rb") as handle:
            if not handle.read(5).startswith(b"%PDF"):
                return False
            handle.seek(max(0, path.stat().st_size - 2048))
            return b"%%EOF" in handle.read()
    except Exception:
        return False


def cached_pdf_for(source: Path) -> Tuple[str, Path]:
    key = file_sha256(source)
    return key, djvu_cache_dir() / f"{key}.pdf"


def _page_count(source: Path) -> int:
    tool = find_djvu_tool("djvused")
    if not tool:
        return 0
    try:
        proc = subprocess.run(
            [tool, str(source), "-e", "n"],
            capture_output=True,
            timeout=120,
            **_no_window_kwargs(),
        )
        return int((proc.stdout or b"").decode("ascii", "ignore").strip() or 0)
    except Exception:
        return 0


def _convert_worker(key: str, source: Path, target: Path) -> None:
    job = _JOBS[key]
    ddjvu = find_djvu_tool("ddjvu")
    tmp_out = target.with_name(f"{key}.{os.getpid()}.{threading.get_ident()}.part.pdf")
    try:
        if not ddjvu:
            raise DjVuError(INSTALL_HINT, status=501, missing_tool=True)
        pages = _page_count(source)
        with _LOCK:
            job["pages"] = pages
        proc = subprocess.Popen(
            [ddjvu, "-verbose", "-format=pdf", str(source), str(tmp_out)],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            **_no_window_kwargs(),
        )
        tail = bytearray()
        started = time.monotonic()
        assert proc.stderr is not None
        buffer = b""
        while True:
            chunk = proc.stderr.read(4096)
            if not chunk:
                break
            buffer += chunk
            tail.extend(chunk)
            del tail[:-2000]
            found = _PAGE_RE.findall(buffer)
            if found:
                with _LOCK:
                    job["page"] = max(int(job.get("page") or 0), max(int(n) for n in found))
                buffer = buffer[-64:]
            if time.monotonic() - started > _CONVERT_TIMEOUT:
                proc.kill()
                raise DjVuError("Converting this DjVu to PDF took too long and was stopped.")
        code = proc.wait()
        if code != 0 or not _valid_pdf(tmp_out):
            detail = bytes(tail).decode("utf-8", "replace").strip().splitlines()
            detail_text = detail[-1] if detail else f"exit code {code}"
            raise DjVuError(f"Could not convert the DjVu file to PDF: {detail_text}")
        os.replace(tmp_out, target)
        with _LOCK:
            job["state"] = "ready"
            job["page"] = job.get("pages") or job.get("page") or 0
    except DjVuError as exc:
        with _LOCK:
            job["state"] = "error"
            job["error"] = str(exc)
            job["status"] = exc.status
            job["missing_tool"] = exc.missing_tool
    except Exception as exc:
        with _LOCK:
            job["state"] = "error"
            job["error"] = f"Could not convert the DjVu file to PDF: {exc}"
            job["status"] = 500
    finally:
        try:
            if tmp_out.exists():
                tmp_out.unlink()
        except Exception:
            pass


def _public_job(key: str, job: Dict[str, Any]) -> Dict[str, Any]:
    out: Dict[str, Any] = {
        "state": job.get("state"),
        "key": key,
        "page": int(job.get("page") or 0),
        "pages": int(job.get("pages") or 0),
    }
    if job.get("state") == "error":
        out["error"] = job.get("error") or "DjVu conversion failed."
        out["status"] = int(job.get("status") or 500)
        out["missing_tool"] = bool(job.get("missing_tool"))
    return out


def prepare_djvu_pdf(source: Path, *, start: bool = True, retry: bool = False) -> Dict[str, Any]:
    """Return conversion status for a DjVu file, starting conversion if needed.

    States: ready (pdf_path set), converting (page/pages progress), error.
    A previous failure is kept until retry=True so polling does not loop.
    """
    source = Path(source)
    if not source.is_file():
        raise DjVuError("DjVu file not found.", status=404)
    key, target = cached_pdf_for(source)
    if _valid_pdf(target):
        return {"state": "ready", "key": key, "pdf_path": target, "cached": True}
    with _LOCK:
        job = _JOBS.get(key)
        if job and job.get("state") == "converting":
            return _public_job(key, job)
        if job and job.get("state") == "error" and not retry:
            return _public_job(key, job)
        if not start:
            return {"state": "idle", "key": key, "page": 0, "pages": 0}
        if not find_djvu_tool("ddjvu"):
            job = {"state": "error", "error": INSTALL_HINT, "status": 501, "missing_tool": True}
            _JOBS[key] = job
            return _public_job(key, job)
        job = {"state": "converting", "page": 0, "pages": 0, "started": time.time()}
        _JOBS[key] = job
        thread = threading.Thread(
            target=_convert_worker,
            args=(key, source, target),
            name=f"medeia-djvu-{key[:8]}",
            daemon=True,
        )
        thread.start()
        return _public_job(key, job)


def wait_for_djvu_pdf(source: Path, timeout: float = _CONVERT_TIMEOUT) -> Path:
    """Convert (or reuse the cache) and block until the PDF is ready."""
    source = Path(source)
    status = prepare_djvu_pdf(source, start=True, retry=True)
    deadline = time.monotonic() + timeout
    while status.get("state") == "converting":
        if time.monotonic() > deadline:
            raise DjVuError("Converting this DjVu to PDF took too long.", status=504)
        time.sleep(0.2)
        status = prepare_djvu_pdf(source, start=False)
    if status.get("state") == "ready":
        _, target = cached_pdf_for(source)
        if _valid_pdf(target):
            return target
    raise DjVuError(
        str(status.get("error") or "DjVu conversion failed."),
        status=int(status.get("status") or 500),
        missing_tool=bool(status.get("missing_tool")),
    )


def _clean_djvu_text(raw: str) -> str:
    text = raw.replace("\r\n", "\n").replace("\r", "\n")
    text = text.replace("\x1f", "\n").replace("\x0b", "\n").replace("\x1d", "\n")
    pages = [page.strip() for page in text.split("\x0c")]
    pages = [re.sub(r"[ \t]+\n", "\n", page) for page in pages if page.strip()]
    return "\n\n".join(pages).strip()


def extract_djvu_text(source: Path) -> Dict[str, Any]:
    source = Path(source)
    if not source.is_file():
        raise DjVuError("DjVu file not found.", status=404)
    tool = find_djvu_tool("djvutxt")
    if not tool:
        raise DjVuError(INSTALL_HINT, status=501, missing_tool=True)
    try:
        proc = subprocess.run(
            [tool, str(source)],
            capture_output=True,
            timeout=_TEXT_TIMEOUT,
            **_no_window_kwargs(),
        )
    except subprocess.TimeoutExpired as exc:
        raise DjVuError("Extracting text from this DjVu took too long.", status=504) from exc
    if proc.returncode != 0:
        detail = (proc.stderr or b"").decode("utf-8", "replace").strip().splitlines()
        raise DjVuError(f"Could not extract text from the DjVu file: {detail[-1] if detail else proc.returncode}")
    text = _clean_djvu_text((proc.stdout or b"").decode("utf-8", "replace"))
    if not text:
        return {
            "ok": True,
            "text": "",
            "has_text": False,
            "message": "This DjVu has no embedded text layer (it is scanned images only), so there is no text to extract.",
        }
    return {"ok": True, "text": text, "has_text": True, "message": text}
