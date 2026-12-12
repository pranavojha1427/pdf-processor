"""Runtime detection of installed browsers, CLI binaries, Windows OCR, and optional Python modules."""

from __future__ import annotations

import glob
import importlib.util
import os
import shutil
import subprocess
from functools import lru_cache
from pathlib import Path
from typing import Any


def _find_executable(names: list[str], extra_paths: list[str]) -> str | None:
    for name in names:
        found = shutil.which(name)
        if found:
            return found
    for raw in extra_paths:
        if "*" in raw:
            matches = [m for m in sorted(glob.glob(raw), reverse=True) if Path(m).is_file()]
            if matches:
                return matches[0]
        elif Path(raw).is_file():
            return raw
    return None


@lru_cache(maxsize=1)
def detect_chrome() -> str | None:
    """Return path to Google Chrome or Microsoft Edge for headless PDF printing."""
    return _find_executable(
        ["chrome", "msedge", "chromium", "chromium-browser", "google-chrome"],
        [
            r"C:\Program Files\Google\Chrome\Application\chrome.exe",
            r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
            os.path.expandvars(r"%LOCALAPPDATA%\Google\Chrome\Application\chrome.exe"),
            r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
            r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
            "/usr/bin/chromium",
            "/usr/bin/chromium-browser",
            "/usr/bin/google-chrome",
        ],
    )


@lru_cache(maxsize=1)
def detect_libreoffice() -> str | None:
    """Return path to LibreOffice soffice executable if installed."""
    return _find_executable(
        ["soffice", "libreoffice"],
        [
            r"C:\Program Files\LibreOffice\program\soffice.exe",
            r"C:\Program Files (x86)\LibreOffice\program\soffice.exe",
        ],
    )


@lru_cache(maxsize=1)
def detect_ghostscript() -> str | None:
    """Return path to Ghostscript executable if installed."""
    local_app = os.getenv("LOCALAPPDATA", "")
    user_home = os.getenv("USERPROFILE", "")
    extra = [
        r"C:\Program Files\gs\gs*\bin\gswin64c.exe",
        r"C:\Program Files\gs\gs*\bin\gswin64.exe",
        r"C:\Program Files (x86)\gs\gs*\bin\gswin32c.exe",
        r"C:\Program Files (x86)\gs\gs*\bin\gswin32.exe",
        r"C:\gs\gs*\bin\gswin64c.exe",
        r"C:\ProgramData\chocolatey\bin\gswin64c.exe",
    ]
    if local_app:
        extra.append(str(Path(local_app) / "Programs" / "gs" / "gs*" / "bin" / "gswin64c.exe"))
    if user_home:
        extra.append(str(Path(user_home) / "scoop" / "apps" / "ghostscript" / "current" / "bin" / "gswin64c.exe"))
    return _find_executable(["gswin64c", "gswin64", "gswin32c", "gs"], extra)


@lru_cache(maxsize=1)
def detect_tesseract() -> str | None:
    """Return path to Tesseract OCR executable if installed."""
    return _find_executable(
        ["tesseract"],
        [
            r"C:\Program Files\Tesseract-OCR\tesseract.exe",
            r"C:\Program Files (x86)\Tesseract-OCR\tesseract.exe",
        ],
    )


@lru_cache(maxsize=1)
def detect_calibre() -> str | None:
    """Return path to Calibre ebook-convert executable if installed."""
    return _find_executable(
        ["ebook-convert"],
        [
            r"C:\Program Files\Calibre2\ebook-convert.exe",
            r"C:\Program Files (x86)\Calibre2\ebook-convert.exe",
        ],
    )


@lru_cache(maxsize=1)
def detect_win_ocr_languages() -> list[str]:
    """Return installed Windows.Media.Ocr languages on Windows 10/11."""
    if os.name != "nt":
        return []
    ps_cmd = (
        "Add-Type -AssemblyName System.Runtime.WindowsRuntime; "
        "[Windows.Media.Ocr.OcrEngine, Windows.Foundation, ContentType=WindowsRuntime] | Out-Null; "
        "[Windows.Media.Ocr.OcrEngine]::AvailableRecognizerLanguages | "
        "Select-Object -ExpandProperty LanguageTag"
    )
    try:
        res = subprocess.run(
            ["powershell", "-NoProfile", "-Command", ps_cmd],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
        if res.returncode == 0:
            return [line.strip() for line in res.stdout.splitlines() if line.strip()]
    except Exception:
        pass
    return []


def has_module(module_name: str) -> bool:
    """Check whether an optional Python package is importable."""
    return importlib.util.find_spec(module_name) is not None


@lru_cache(maxsize=1)
def detect_ms_office() -> dict[str, bool]:
    """Detect installed Microsoft Office desktop apps usable via COM on Windows."""
    if os.name != "nt" or not has_module("win32com"):
        return {"word": False, "excel": False, "powerpoint": False}

    word_exe = _find_executable(
        ["winword"],
        [
            r"C:\Program Files\Microsoft Office\root\Office16\WINWORD.EXE",
            r"C:\Program Files (x86)\Microsoft Office\root\Office16\WINWORD.EXE",
            r"C:\Program Files\Microsoft Office\Office15\WINWORD.EXE",
        ],
    )
    excel_exe = _find_executable(
        ["excel"],
        [
            r"C:\Program Files\Microsoft Office\root\Office16\EXCEL.EXE",
            r"C:\Program Files (x86)\Microsoft Office\root\Office16\EXCEL.EXE",
            r"C:\Program Files\Microsoft Office\Office15\EXCEL.EXE",
        ],
    )
    ppt_exe = _find_executable(
        ["powerpnt"],
        [
            r"C:\Program Files\Microsoft Office\root\Office16\POWERPNT.EXE",
            r"C:\Program Files (x86)\Microsoft Office\root\Office16\POWERPNT.EXE",
            r"C:\Program Files\Microsoft Office\Office15\POWERPNT.EXE",
        ],
    )
    return {
        "word": word_exe is not None,
        "excel": excel_exe is not None,
        "powerpoint": ppt_exe is not None,
    }


@lru_cache(maxsize=1)
def detect_ollama() -> dict[str, Any]:
    """Probe local Ollama daemon if running outside serverless environments."""
    base = (os.getenv("OLLAMA_BASE_URL") or "http://127.0.0.1:11434").strip().rstrip("/")
    if (os.getenv("VERCEL") or os.getenv("VERCEL_ENV")) and not os.getenv("OLLAMA_BASE_URL"):
        return {"available": False, "url": base, "models": []}
    try:
        import httpx

        resp = httpx.get(f"{base}/api/tags", timeout=0.6)
        if resp.status_code == 200:
            models = [m.get("name", "") for m in (resp.json().get("models") or []) if m.get("name")]
            return {"available": True, "url": base, "models": models}
    except Exception:
        pass
    return {"available": False, "url": base, "models": []}


def get_capabilities(refresh: bool = False) -> dict[str, Any]:
    """Return live capability matrix for UI status indicators and tool routing."""
    if refresh:
        detect_chrome.cache_clear()
        detect_libreoffice.cache_clear()
        detect_ghostscript.cache_clear()
        detect_tesseract.cache_clear()
        detect_calibre.cache_clear()
        detect_win_ocr_languages.cache_clear()
        detect_ms_office.cache_clear()
        detect_ollama.cache_clear()

    chrome = detect_chrome()
    soffice = detect_libreoffice()
    gs = detect_ghostscript()
    tesseract = detect_tesseract()
    calibre = detect_calibre()
    win_langs = detect_win_ocr_languages()
    office = detect_ms_office()

    from .blob_relay import blob_relay_available
    from .config import MAX_UPLOAD_BYTES

    return {
        "browsers": {"headless_pdf": chrome is not None, "path": chrome},
        "ms_office": office,
        "binaries": {
            "libreoffice": {"available": soffice is not None, "path": soffice},
            "ghostscript": {"available": gs is not None, "path": gs},
            "tesseract": {"available": tesseract is not None, "path": tesseract},
            "calibre": {"available": calibre is not None, "path": calibre},
        },
        "win_ocr": {"available": len(win_langs) > 0, "languages": win_langs},
        "optional_python": {
            "pikepdf": has_module("pikepdf"),
            "pdf2docx": has_module("pdf2docx"),
            "rapidocr_onnxruntime": has_module("rapidocr_onnxruntime"),
            "pyhanko": has_module("pyhanko"),
            "openpyxl": has_module("openpyxl"),
            "docx": has_module("docx"),
        },
        "runtime": {
            "cloud": bool(os.getenv("VERCEL") or os.getenv("VERCEL_ENV")),
            "blob_relay": blob_relay_available(),
            "max_upload_mb": MAX_UPLOAD_BYTES // (1024 * 1024),
        },
        "ai": {
            "providers": ["auto", "gemini", "groq", "ollama"],
            "server_keys": {
                "groq": bool((os.getenv("GROQ_API_KEY") or "").strip()),
                "gemini": bool((os.getenv("GEMINI_API_KEY") or os.getenv("GOOGLE_API_KEY") or "").strip()),
            },
            "ollama": detect_ollama(),
        },
        "ai_tools_status": "ready",
    }
