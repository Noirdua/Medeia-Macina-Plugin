"""OCR for screenshots and images.

Windows uses the built-in Windows.Media.Ocr engine. Linux uses Tesseract,
the small system OCR package, which is fast and accurate on clean screenshot text.
"""

from __future__ import annotations

import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

_IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".bmp", ".tif", ".tiff", ".webp", ".gif"}
_SCRIPT = r"""
param([string]$ImagePath)
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Runtime.WindowsRuntime
$asTask = ([System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object { $_.Name -eq 'AsTask' -and $_.IsGenericMethod -and $_.GetParameters().Count -eq 1 })[0]
function Await([object]$WinRtTask, [type]$ResultType) {
  $netTask = $asTask.MakeGenericMethod($ResultType).Invoke($null, @($WinRtTask))
  $netTask.Wait(-1) | Out-Null
  $netTask.Result
}
$null = [Windows.Storage.StorageFile,Windows.Storage,ContentType=WindowsRuntime]
$null = [Windows.Graphics.Imaging.BitmapDecoder,Windows.Graphics.Imaging,ContentType=WindowsRuntime]
$null = [Windows.Media.Ocr.OcrEngine,Windows.Media.Ocr,ContentType=WindowsRuntime]
$file = Await ([Windows.Storage.StorageFile]::GetFileFromPathAsync($ImagePath)) ([Windows.Storage.StorageFile])
$stream = Await ($file.OpenAsync([Windows.Storage.FileAccessMode]::Read)) ([Windows.Storage.Streams.IRandomAccessStream])
$decoder = Await ([Windows.Graphics.Imaging.BitmapDecoder]::CreateAsync($stream)) ([Windows.Graphics.Imaging.BitmapDecoder])
$bitmap = Await ($decoder.GetSoftwareBitmapAsync()) ([Windows.Graphics.Imaging.SoftwareBitmap])
$engine = [Windows.Media.Ocr.OcrEngine]::TryCreateFromUserProfileLanguages()
if ($null -eq $engine) { throw 'Windows OCR has no language pack installed.' }
$result = Await ($engine.RecognizeAsync($bitmap)) ([Windows.Media.Ocr.OcrResult])
Write-Output $result.Text
"""


def is_image_path(path: Path) -> bool:
    return path.suffix.lower() in _IMAGE_EXTS


def prepare_image(path: Path) -> Path:
    if path.suffix.lower() in {".png", ".jpg", ".jpeg", ".bmp", ".tif", ".tiff"}:
        return path
    from PIL import Image

    out = Path(tempfile.gettempdir()) / f"medeia-ocr-{path.stem}.png"
    with Image.open(path) as image:
        image.convert("RGB").save(out, "PNG")
    return out


def _tesseract_text(path: Path) -> str:
    binary = shutil.which("tesseract")
    if not binary:
        raise RuntimeError(
            "Tesseract is not installed. On Debian/Ubuntu install tesseract-ocr. "
            "On Fedora install tesseract."
        )
    completed = subprocess.run(
        [binary, str(path), "stdout", "--psm", "6", "-l", "eng"],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    if completed.returncode != 0 and "Failed loading language" in (completed.stderr or ""):
        completed = subprocess.run(
            [binary, str(path), "stdout", "--psm", "6"],
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )
    if completed.returncode != 0:
        detail = (completed.stderr or completed.stdout or "Tesseract failed").strip()
        raise RuntimeError(detail)
    return (completed.stdout or "").strip()


def _windows_text(path: Path) -> str:
    script = Path(tempfile.gettempdir()) / "medeia-ocr.ps1"
    script.write_text(_SCRIPT, encoding="utf-8")
    completed = subprocess.run(
        ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(script), "-ImagePath", str(path)],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    if completed.returncode != 0:
        detail = (completed.stderr or completed.stdout or "Windows OCR failed").strip()
        raise RuntimeError(detail)
    return (completed.stdout or "").strip()


def extract_text(path: Path) -> str:
    if not path.is_file():
        raise FileNotFoundError(f"Image not found: {path}")
    prepared = prepare_image(path)
    if sys.platform == "win32":
        return _windows_text(prepared)
    return _tesseract_text(prepared)
