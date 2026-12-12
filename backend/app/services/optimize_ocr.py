"""PDF compression, searchable OCR (Tesseract / RapidOCR / Windows.Media.Ocr), and PDF/A archival."""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path
from typing import Any

import pymupdf

from ..core.capabilities import (
    detect_ghostscript,
    detect_tesseract,
    detect_win_ocr_languages,
    has_module,
)


_COMPRESS_PRESETS = {
    "less": {"dpi_threshold": 220, "dpi_target": 180, "quality": 85, "gs_setting": "/printer"},
    "recommended": {"dpi_threshold": 150, "dpi_target": 120, "quality": 65, "gs_setting": "/ebook"},
    "extreme": {"dpi_threshold": 100, "dpi_target": 72, "quality": 40, "gs_setting": "/screen"},
}


def compress_pdf(pdf_path: Path, out_path: Path, level: str = "recommended", engine: str = "auto") -> dict[str, Any]:
    """Compress a PDF by downsampling embedded images, subsetting fonts, and pruning unused objects."""
    preset = _COMPRESS_PRESETS.get(level, _COMPRESS_PRESETS["recommended"])
    orig_size = pdf_path.stat().st_size
    gs = detect_ghostscript() if engine in ("auto", "ghostscript") else None

    if gs and engine == "ghostscript":
        cmd = [
            gs,
            "-sDEVICE=pdfwrite",
            "-dCompatibilityLevel=1.5",
            f"-dPDFSETTINGS={preset['gs_setting']}",
            "-dNOPAUSE",
            "-dQUIET",
            "-dBATCH",
            f"-sOutputFile={out_path}",
            str(pdf_path),
        ]
        res = subprocess.run(cmd, capture_output=True, text=True, timeout=180, check=False)
        if res.returncode == 0 and out_path.exists():
            new_size = out_path.stat().st_size
            saved = round(((orig_size - new_size) / orig_size) * 100, 1) if orig_size else 0.0
            return {
                "original_bytes": orig_size,
                "compressed_bytes": new_size,
                "saved_percent": saved,
                "engine": "ghostscript",
            }

    # Native PyMuPDF compression (works offline with zero external tools)
    with pymupdf.open(pdf_path) as doc:
        doc.rewrite_images(
            dpi_threshold=preset["dpi_threshold"],
            dpi_target=preset["dpi_target"],
            quality=preset["quality"],
        )
        try:
            doc.subset_fonts()
        except Exception:
            pass
        doc.save(
            out_path,
            garbage=4,
            clean=True,
            deflate=True,
            deflate_images=True,
            deflate_fonts=True,
            use_objstms=1,
            compression_effort=100,
        )

    # Keep original if compressed version happened to grow on an already tiny vector PDF
    new_size = out_path.stat().st_size
    if new_size > orig_size and orig_size > 0:
        out_path.write_bytes(pdf_path.read_bytes())
        new_size = orig_size

    saved = round(((orig_size - new_size) / orig_size) * 100, 1) if orig_size else 0.0
    return {
        "original_bytes": orig_size,
        "compressed_bytes": new_size,
        "saved_percent": saved,
        "engine": "pymupdf",
    }


def _run_windows_ocr_batch(image_paths: list[Path], language: str = "en-US") -> list[dict[str, Any]]:
    """Run Windows 10/11 built-in WinRT OcrEngine in one PowerShell invocation over PNG page renders."""
    if not image_paths:
        return []

    lang_escaped = language.replace("'", "''")
    paths_json = json.dumps([str(p.resolve()) for p in image_paths])
    script_path = image_paths[0].parent / "run_win_ocr.ps1"

    ps_script = f"""
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Runtime.WindowsRuntime
[Windows.Media.Ocr.OcrEngine, Windows.Foundation, ContentType=WindowsRuntime] | Out-Null
[Windows.Graphics.Imaging.BitmapDecoder, Windows.Foundation, ContentType=WindowsRuntime] | Out-Null
[Windows.Storage.StorageFile, Windows.Foundation, ContentType=WindowsRuntime] | Out-Null
[Windows.Globalization.Language, Windows.Foundation, ContentType=WindowsRuntime] | Out-Null

$asTaskGeneric = ([System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {{
    $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1'
}})[0]

function Await-WinRT($WinRtTask, $ResultType) {{
    $netTask = $asTaskGeneric.MakeGenericMethod($ResultType).Invoke($null, @($WinRtTask))
    $netTask.Wait(-1) | Out-Null
    return $netTask.Result
}}

$lang = New-Object Windows.Globalization.Language('{lang_escaped}')
$engine = [Windows.Media.Ocr.OcrEngine]::TryCreateFromLanguage($lang)
if ($null -eq $engine) {{
    $engine = [Windows.Media.Ocr.OcrEngine]::TryCreateFromUserProfileLanguages()
}}
if ($null -eq $engine) {{
    throw "No Windows OCR language pack available."
}}

$inputs = @'
{paths_json}
'@ | ConvertFrom-Json

$results = @()
foreach ($imgPath in $inputs) {{
    $file = Await-WinRT ([Windows.Storage.StorageFile]::GetFileFromPathAsync($imgPath)) ([Windows.Storage.StorageFile])
    $stream = Await-WinRT ($file.OpenAsync([Windows.Storage.FileAccessMode]::Read)) ([Windows.Storage.Streams.IRandomAccessStream])
    $decoder = Await-WinRT ([Windows.Graphics.Imaging.BitmapDecoder]::CreateAsync($stream)) ([Windows.Graphics.Imaging.BitmapDecoder])
    $bitmap = Await-WinRT ($decoder.GetSoftwareBitmapAsync()) ([Windows.Graphics.Imaging.SoftwareBitmap])
    $ocr = Await-WinRT ($engine.RecognizeAsync($bitmap)) ([Windows.Media.Ocr.OcrResult])
    $words = @()
    foreach ($line in $ocr.Lines) {{
        foreach ($w in $line.Words) {{
            $words += [PSCustomObject]@{{
                text = $w.Text
                x = $w.BoundingRect.X
                y = $w.BoundingRect.Y
                w = $w.BoundingRect.Width
                h = $w.BoundingRect.Height
            }}
        }}
    }}
    $results += [PSCustomObject]@{{
        text = $ocr.Text
        words = $words
    }}
    $stream.Dispose()
}}
$results | ConvertTo-Json -Depth 5 -Compress
"""
    script_path.write_text(ps_script, encoding="utf-8")
    res = subprocess.run(
        ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(script_path)],
        capture_output=True,
        text=True,
        timeout=240,
        check=False,
    )
    if res.returncode != 0:
        raise RuntimeError(f"Windows OCR failed: {res.stderr.strip() or res.stdout.strip()}")

    parsed = json.loads(res.stdout.strip() or "[]")
    if isinstance(parsed, dict):
        parsed = [parsed]
    return parsed


def ocr_pdf(
    pdf_path: Path,
    out_path: Path,
    lang: str = "en-US",
    dpi: int = 200,
    skip_existing_text: bool = True,
) -> dict[str, Any]:
    """Perform OCR on PDF pages and embed an invisible searchable text layer."""
    tesseract_exe = detect_tesseract()
    win_langs = detect_win_ocr_languages()
    has_rapidocr = has_module("rapidocr_onnxruntime")

    if not tesseract_exe and not has_rapidocr and not win_langs:
        raise RuntimeError(
            "No local OCR engine found. Install Tesseract OCR (via scripts/setup-tools.ps1) "
            "or rapidocr-onnxruntime."
        )

    extracted_pages: list[str] = []
    engine_used = "windows-ocr"
    dpi = max(120, min(300, dpi))

    with pymupdf.open(pdf_path) as doc:
        # Try Tesseract via PyMuPDF native OCR when installed
        if tesseract_exe:
            tess_lang = "eng" if lang.lower().startswith("en") else lang
            tessdata_candidates = [
                os.getenv("TESSDATA_PREFIX", ""),
                str(Path(tesseract_exe).parent / "tessdata"),
                "/usr/share/tesseract-ocr/5/tessdata",
                "/usr/share/tesseract-ocr/4.00/tessdata",
            ]
            tessdata_dir = next((d for d in tessdata_candidates if d and Path(d).is_dir()), None)
            if tessdata_dir or not (has_rapidocr or win_langs):
                try:
                    tess_pages: list[str] = []
                    for p_idx in range(len(doc)):
                        page = doc[p_idx]
                        existing = page.get_text("text").strip()
                        if skip_existing_text and len(existing) > 25:
                            tess_pages.append(existing)
                            continue
                        tp_kw: dict[str, Any] = {"language": tess_lang, "dpi": dpi, "full": True}
                        if tessdata_dir:
                            tp_kw["tessdata"] = tessdata_dir
                        tp = page.get_textpage_ocr(**tp_kw)
                        txt_out = page.get_text("text", textpage=tp)
                        words = page.get_text("words", textpage=tp)
                        for w in words:
                            wx0, wy0, wx1, wy1, wtxt = float(w[0]), float(w[1]), float(w[2]), float(w[3]), str(w[4])
                            if wtxt.strip():
                                page.insert_text(
                                    pymupdf.Point(wx0, wy1),
                                    wtxt,
                                    fontsize=min(48.0, max(6.0, (wy1 - wy0) * 0.85)),
                                    render_mode=3,
                                )
                        tess_pages.append(txt_out)
                    doc.save(out_path, garbage=3, deflate=True)
                    return {
                        "engine": "tesseract",
                        "pages": len(doc),
                        "text": "\n\n--- Page Break ---\n\n".join(tess_pages),
                    }
                except Exception:
                    if not (has_rapidocr or win_langs):
                        raise
                    extracted_pages.clear()

        # Fallback 1: RapidOCR (if installed via pip)
        if has_rapidocr:
            from rapidocr_onnxruntime import RapidOCR  # type: ignore

            engine_used = "rapidocr"
            ocr_runner = RapidOCR()
            temp_dir = out_path.parent / "_ocr_imgs"
            temp_dir.mkdir(exist_ok=True)
            for idx, page in enumerate(doc):
                existing = page.get_text("text").strip()
                if skip_existing_text and len(existing) > 25:
                    extracted_pages.append(existing)
                    continue
                pix = page.get_pixmap(dpi=dpi, alpha=False)
                img_path = temp_dir / f"p_{idx}.png"
                pix.save(img_path)
                scale_x = page.rect.width / max(pix.width, 1)
                scale_y = page.rect.height / max(pix.height, 1)
                res_list, _ = ocr_runner(str(img_path))
                page_lines: list[str] = []
                for box, txt, _score in res_list or []:
                    page_lines.append(txt)
                    x0 = min(pt[0] for pt in box) * scale_x
                    y1 = max(pt[1] for pt in box) * scale_y
                    h_pt = max(6.0, (max(pt[1] for pt in box) - min(pt[1] for pt in box)) * scale_y)
                    page.insert_text(
                        pymupdf.Point(x0, y1),
                        txt,
                        fontsize=min(36.0, h_pt * 0.85),
                        render_mode=3,
                    )
                extracted_pages.append("\n".join(page_lines))
            doc.save(out_path, garbage=3, deflate=True)
            return {
                "engine": engine_used,
                "pages": len(doc),
                "text": "\n\n--- Page Break ---\n\n".join(extracted_pages),
            }

        # Fallback 2 (Zero-install built-in on Windows 10/11): Windows.Media.Ocr
        temp_dir = out_path.parent / "_win_ocr"
        temp_dir.mkdir(exist_ok=True)
        ocr_targets: list[tuple[int, Path, float, float]] = []
        page_texts: dict[int, str] = {}

        for idx, page in enumerate(doc):
            existing = page.get_text("text").strip()
            if skip_existing_text and len(existing) > 25:
                page_texts[idx] = existing
                continue
            pix = page.get_pixmap(dpi=dpi, alpha=False)
            img_path = temp_dir / f"page_{idx + 1}.png"
            pix.save(img_path)
            scale_x = page.rect.width / max(pix.width, 1)
            scale_y = page.rect.height / max(pix.height, 1)
            ocr_targets.append((idx, img_path, scale_x, scale_y))

        if ocr_targets:
            chosen_lang = lang if lang in win_langs else (win_langs[0] if win_langs else "en-US")
            ocr_outputs = _run_windows_ocr_batch([t[1] for t in ocr_targets], language=chosen_lang)
            for (idx, _img, sx, sy), res in zip(ocr_targets, ocr_outputs):
                page = doc[idx]
                page_texts[idx] = res.get("text", "")
                for word in res.get("words", []) or []:
                    wtxt = (word.get("text") or "").strip()
                    if not wtxt:
                        continue
                    x = float(word.get("x", 0)) * sx
                    y = float(word.get("y", 0)) * sy
                    h_pt = max(6.0, float(word.get("h", 10)) * sy)
                    baseline_y = y + h_pt * 0.85
                    page.insert_text(
                        pymupdf.Point(x, baseline_y),
                        wtxt,
                        fontsize=min(42.0, h_pt * 0.85),
                        render_mode=3,  # invisible searchable text overlay
                    )

        doc.save(out_path, garbage=3, deflate=True)
        ordered_text = [page_texts.get(i, "") for i in range(len(doc))]
        return {
            "engine": "windows-ocr",
            "pages": len(doc),
            "text": "\n\n--- Page Break ---\n\n".join(ordered_text),
        }


def convert_to_pdfa(pdf_path: Path, out_path: Path, level: str = "2b") -> dict[str, Any]:
    """Convert PDF to archival PDF/A using Ghostscript when present or PyMuPDF archival flattening fallback."""
    gs = detect_ghostscript()
    pdfa_num = "1" if level.startswith("1") else "2"

    if gs:
        cmd = [
            gs,
            f"-dPDFA={pdfa_num}",
            "-dBATCH",
            "-dNOPAUSE",
            "-dQUIET",
            "-sProcessColorModel=DeviceRGB",
            "-sColorConversionStrategy=RGB",
            "-dPDFACompatibilityPolicy=1",
            "-sDEVICE=pdfwrite",
            f"-sOutputFile={out_path}",
            str(pdf_path),
        ]
        res = subprocess.run(cmd, capture_output=True, text=True, timeout=180, check=False)
        if res.returncode == 0 and out_path.exists():
            return {"engine": "ghostscript", "conformance": f"PDF/A-{level.upper()}"}

    # Zero-install archival preparation: flatten widgets/annots, subset fonts, attach PDF/A XMP metadata
    part_num = "1" if pdfa_num == "1" else "2"
    xmp = f"""<?xpacket begin="\ufeff" id="W5M0MpCehiHzreSzNTczkc9d"?>
<x:xmpmeta xmlns:x="adobe:ns:meta/">
 <rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">
  <rdf:Description rdf:about="" xmlns:pdfaid="http://www.aiim.org/pdfa/ns/id/">
   <pdfaid:part>{part_num}</pdfaid:part>
   <pdfaid:conformance>B</pdfaid:conformance>
  </rdf:Description>
  <rdf:Description rdf:about="" xmlns:dc="http://purl.org/dc/elements/1.1/">
   <dc:format>application/pdf</dc:format>
  </rdf:Description>
 </rdf:RDF>
</x:xmpmeta>
<?xpacket end="w"?>"""

    with pymupdf.open(pdf_path) as doc:
        try:
            doc.bake(annots=True, widgets=True)
        except Exception:
            pass
        try:
            doc.subset_fonts()
        except Exception:
            pass
        doc.set_xml_metadata(xmp)
        doc.save(out_path, garbage=4, clean=True, deflate=True)

    return {
        "engine": "pymupdf-archival",
        "conformance": f"PDF/A-{part_num}B (metadata + flattened; install Ghostscript for strict ISO validation)",
    }
