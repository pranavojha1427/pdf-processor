"""Document format conversions: PDF <-> Office, OpenOffice, TXT/RTF/HWP/HTML/EPUB/ZIP/CSV, and Pages."""

from __future__ import annotations

import base64
import csv
import html
import ipaddress
import mimetypes
import re
import shutil
import socket
import struct
import subprocess
import sys
import uuid
import zipfile
import zlib
from pathlib import Path
from typing import Any
from urllib.parse import urlparse
from xml.sax.saxutils import escape as xml_escape

import lxml.etree as ET
import pandas as pd
import pymupdf
import pdfplumber
import xlsxwriter
from bs4 import BeautifulSoup
from pptx import Presentation
from pptx.util import Inches, Pt
from reportlab.lib.pagesizes import A4
from reportlab.pdfgen import canvas as rl_canvas

from ..core.capabilities import (
    detect_calibre,
    detect_chrome,
    detect_libreoffice,
    detect_ms_office,
    has_module,
)
from ..core.storage import safe_extract_zip
from .images import images_to_pdf
from .optimize_ocr import ocr_pdf
from .organize import merge_pdfs


# ---------------------------------------------------------------------------
# Shared HTML -> PDF (Headless Chrome / Edge), MS Office COM & LibreOffice
# ---------------------------------------------------------------------------

def _assert_safe_public_url(url: str) -> None:
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise ValueError("URL must start with http:// or https://.")
    host = parsed.hostname.lower()
    if host in ("localhost", "127.0.0.1", "::1") or host.endswith(".local"):
        raise ValueError("Blocked local/private hostname for URL conversion.")
    try:
        ip = ipaddress.ip_address(socket.gethostbyname(host))
        if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved:
            raise ValueError("Blocked private or loopback IP target.")
    except socket.gaierror:
        pass


def html_source_to_pdf(
    source_html_or_url: Path | str,
    out_pdf_path: Path,
    *,
    is_url: bool = False,
    landscape: bool = False,
) -> Path:
    """Render an HTML file or URL to PDF via installed Chrome/Edge headless."""
    chrome = detect_chrome()
    if not chrome:
        raise RuntimeError(
            "No headless Chromium browser (Chrome/Edge) found on PATH or standard install directories."
        )

    if is_url:
        _assert_safe_public_url(str(source_html_or_url))
        target_arg = str(source_html_or_url)
    else:
        src_path = Path(source_html_or_url).resolve()
        if landscape:
            content = src_path.read_text(encoding="utf-8", errors="replace")
            if "@page" not in content:
                style_inject = "<style>@page { size: A4 landscape; margin: 14mm; }</style>"
                content = content.replace("</head>", f"{style_inject}</head>") if "</head>" in content else f"{style_inject}{content}"
                src_path.write_text(content, encoding="utf-8")
        target_arg = src_path.as_uri()

    profile_dir = out_pdf_path.parent / f"_chrome_prof_{uuid.uuid4().hex[:8]}"
    profile_dir.mkdir(parents=True, exist_ok=True)
    cmd = [
        chrome,
        "--headless=new",
        "--disable-gpu",
        "--no-first-run",
        "--no-default-browser-check",
        "--disable-extensions",
        "--no-pdf-header-footer",
        "--print-to-pdf-no-header",
        f"--user-data-dir={profile_dir}",
        f"--print-to-pdf={out_pdf_path.resolve()}",
        target_arg,
    ]
    try:
        res = subprocess.run(cmd, capture_output=True, text=True, timeout=120, check=False)
        if res.returncode != 0 or not out_pdf_path.exists() or out_pdf_path.stat().st_size == 0:
            raise RuntimeError(f"Headless browser PDF print failed: {res.stderr.strip() or res.stdout.strip()}")
    finally:
        shutil.rmtree(profile_dir, ignore_errors=True)
    return out_pdf_path


def _html_string_to_pdf(html_text: str, out_pdf_path: Path, landscape: bool = False) -> Path:
    html_file = out_pdf_path.parent / f"_render_{uuid.uuid4().hex[:8]}.html"
    html_file.write_text(html_text, encoding="utf-8")
    return html_source_to_pdf(html_file, out_pdf_path, is_url=False, landscape=landscape)


def _run_office_com_script(script: str, src: Path, dst: Path, timeout: int = 60) -> bool:
    """Run an isolated timeout-bounded COM conversion script so Office apps always close cleanly."""
    try:
        res = subprocess.run(
            [sys.executable, "-c", script, str(src.resolve()), str(dst.resolve())],
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
        return res.returncode == 0 and dst.exists() and dst.stat().st_size > 0
    except Exception:
        return False


def ms_office_to_pdf(src_path: Path, out_path: Path) -> Path | None:
    """Convert Word/Excel/PowerPoint/RTF via native Microsoft Office COM when installed."""
    office = detect_ms_office()
    ext = src_path.suffix.lower()

    if ext in (".docx", ".doc", ".rtf") and office.get("word"):
        script = """
import sys, pythoncom, win32com.client
src, dst = sys.argv[1], sys.argv[2]
pythoncom.CoInitialize()
app = win32com.client.DispatchEx("Word.Application")
app.Visible = False
app.DisplayAlerts = 0
doc = None
try:
    doc = app.Documents.Open(src, ConfirmConversions=False, ReadOnly=True, AddToRecentFiles=False)
    doc.ExportAsFixedFormat(dst, 17)
finally:
    if doc is not None:
        doc.Close(False)
    app.Quit(False)
    pythoncom.CoUninitialize()
"""
        if _run_office_com_script(script, src_path, out_path):
            return out_path

    if ext in (".xlsx", ".xls") and office.get("excel"):
        script = """
import sys, pythoncom, win32com.client
src, dst = sys.argv[1], sys.argv[2]
pythoncom.CoInitialize()
app = win32com.client.DispatchEx("Excel.Application")
app.Visible = False
app.DisplayAlerts = False
wb = None
try:
    wb = app.Workbooks.Open(src, ReadOnly=True)
    wb.ExportAsFixedFormat(0, dst)
finally:
    if wb is not None:
        wb.Close(False)
    app.Quit()
    pythoncom.CoUninitialize()
"""
        if _run_office_com_script(script, src_path, out_path):
            return out_path

    if ext in (".pptx", ".ppt") and office.get("powerpoint"):
        script = """
import sys, pythoncom, win32com.client
src, dst = sys.argv[1], sys.argv[2]
pythoncom.CoInitialize()
app = win32com.client.DispatchEx("PowerPoint.Application")
pres = None
try:
    pres = app.Presentations.Open(src, ReadOnly=True, Untitled=False, WithWindow=False)
    pres.SaveAs(dst, 32)
finally:
    if pres is not None:
        pres.Close()
    app.Quit()
    pythoncom.CoUninitialize()
"""
        if _run_office_com_script(script, src_path, out_path):
            return out_path

    return None


def libreoffice_convert(src_path: Path, out_dir: Path, target_fmt: str = "pdf") -> Path | None:
    """Convert a document using LibreOffice headless if installed; returns None if unavailable."""
    soffice = detect_libreoffice()
    if not soffice:
        return None
    out_dir.mkdir(parents=True, exist_ok=True)
    user_prof = out_dir / f"_lo_prof_{uuid.uuid4().hex[:6]}"
    cmd = [
        soffice,
        "--headless",
        "--norestore",
        f"-env:UserInstallation={user_prof.resolve().as_uri()}",
        "--convert-to",
        target_fmt,
        "--outdir",
        str(out_dir.resolve()),
        str(src_path.resolve()),
    ]
    try:
        res = subprocess.run(cmd, capture_output=True, text=True, timeout=180, check=False)
        expected = out_dir / f"{src_path.stem}.{target_fmt}"
        if res.returncode == 0 and expected.exists():
            return expected
    finally:
        shutil.rmtree(user_prof, ignore_errors=True)
    return None


def _wrap_html_doc(title: str, body_html: str, extra_css: str = "", page_css: str = "size: A4; margin: 16mm;") -> str:
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8" />
<title>{html.escape(title)}</title>
<style>
  @page {{ {page_css} }}
  body {{
    font-family: "Calibri", "Segoe UI", Arial, sans-serif;
    color: #0f172a;
    line-height: 1.25;
    font-size: 11pt;
    margin: 0;
  }}
  h1, h2, h3, h4 {{ color: #0f172a; margin: 0.5em 0 0.25em; line-height: 1.2; }}
  p {{ margin: 0; white-space: pre-wrap; }}
  table {{ border-collapse: collapse; width: 100%; margin: 6pt 0; font-size: 10pt; table-layout: fixed; }}
  th, td {{ border: 1px solid #94a3b8; padding: 4pt 6pt; text-align: left; vertical-align: top; word-wrap: break-word; overflow-wrap: break-word; }}
  th {{ background: #f1f5f9; font-weight: 600; }}
  img {{ max-width: 100%; height: auto; }}
  .page-break {{ page-break-before: always; }}
  {extra_css}
</style>
</head>
<body>
{body_html}
</body>
</html>"""


# ---------------------------------------------------------------------------
# PDF -> Office (Word / Excel / PPT)
# ---------------------------------------------------------------------------

def _build_minimal_docx(blocks_per_page: list[dict[str, Any]], out_path: Path) -> Path:
    """Create a valid OOXML .docx file directly via stdlib zipfile + XML (zero extra installs)."""
    ns_w = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
    ns_r = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
    ns_wp = "http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing"
    ns_a = "http://schemas.openxmlformats.org/drawingml/2006/main"
    ns_pic = "http://schemas.openxmlformats.org/drawingml/2006/picture"

    rels_entries: list[tuple[str, str, str]] = []
    media_files: list[tuple[str, bytes]] = []
    img_counter = 0

    body_parts: list[str] = []
    for p_idx, page_data in enumerate(blocks_per_page):
        if p_idx > 0:
            body_parts.append('<w:p><w:r><w:br w:type="page"/></w:r></w:p>')

        for item in page_data.get("items", []):
            kind = item["kind"]
            if kind == "paragraph":
                text = xml_escape(item["text"])
                size_half_pt = max(16, min(72, int(round(item.get("size", 11) * 2))))
                bold_xml = "<w:b/>" if item.get("bold") else ""
                italic_xml = "<w:i/>" if item.get("italic") else ""
                body_parts.append(
                    f'<w:p><w:r><w:rPr>{bold_xml}{italic_xml}<w:sz w:val="{size_half_pt}"/></w:rPr>'
                    f'<w:t xml:space="preserve">{text}</w:t></w:r></w:p>'
                )
            elif kind == "table":
                rows_xml = []
                for row in item["rows"]:
                    cells_xml = []
                    for cell in row:
                        c_txt = xml_escape((cell or "").strip())
                        cells_xml.append(
                            '<w:tc><w:tcPr><w:tcBorders>'
                            '<w:top w:val="single" w:sz="4" w:space="0" w:color="CBD5E1"/>'
                            '<w:left w:val="single" w:sz="4" w:space="0" w:color="CBD5E1"/>'
                            '<w:bottom w:val="single" w:sz="4" w:space="0" w:color="CBD5E1"/>'
                            '<w:right w:val="single" w:sz="4" w:space="0" w:color="CBD5E1"/>'
                            '</w:tcBorders></w:tcPr>'
                            f'<w:p><w:r><w:t xml:space="preserve">{c_txt}</w:t></w:r></w:p></w:tc>'
                        )
                    rows_xml.append(f"<w:tr>{''.join(cells_xml)}</w:tr>")
                body_parts.append(f"<w:tbl>{''.join(rows_xml)}</w:tbl>")
            elif kind == "image":
                img_counter += 1
                ext = item.get("ext", "png")
                rid = f"rIdImg{img_counter}"
                fname = f"media/image{img_counter}.{ext}"
                media_files.append((fname, item["bytes"]))
                rels_entries.append(
                    (rid, "http://schemas.openxmlformats.org/officeDocument/2006/relationships/image", fname)
                )
                cx = int(min(item.get("width_pt", 300), 450) * 12700)
                cy = int(min(item.get("height_pt", 200), 600) * 12700)
                body_parts.append(
                    f'<w:p><w:r><w:drawing><wp:inline><wp:extent cx="{cx}" cy="{cy}"/>'
                    f'<wp:docPr id="{img_counter}" name="Picture {img_counter}"/>'
                    '<a:graphic><a:graphicData uri="http://schemas.openxmlformats.org/drawingml/2006/picture">'
                    f'<pic:pic><pic:nvPicPr><pic:cNvPr id="{img_counter}" name="img{img_counter}.{ext}"/>'
                    f'<pic:cNvPicPr/></pic:nvPicPr><pic:blipFill><a:blip r:embed="{rid}"/>'
                    '<a:stretch><a:fillRect/></a:stretch></pic:blipFill>'
                    f'<pic:spPr><a:xfrm><a:off x="0" y="0"/><a:ext cx="{cx}" cy="{cy}"/></a:xfrm>'
                    '<a:prstGeom prst="rect"><a:avLst/></a:prstGeom></pic:spPr>'
                    '</pic:pic></a:graphicData></a:graphic></wp:inline></w:drawing></w:r></w:p>'
                )

    document_xml = (
        f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        f'<w:document xmlns:w="{ns_w}" xmlns:r="{ns_r}" xmlns:wp="{ns_wp}" '
        f'xmlns:a="{ns_a}" xmlns:pic="{ns_pic}">'
        f'<w:body>{"".join(body_parts)}<w:sectPr/></w:body></w:document>'
    )

    content_types = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
        '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        '<Default Extension="xml" ContentType="application/xml"/>'
        '<Default Extension="png" ContentType="image/png"/>'
        '<Default Extension="jpg" ContentType="image/jpeg"/>'
        '<Default Extension="jpeg" ContentType="image/jpeg"/>'
        '<Override PartName="/word/document.xml" '
        'ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>'
        '</Types>'
    )
    root_rels = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" '
        'Target="word/document.xml"/></Relationships>'
    )
    doc_rels = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        + "".join(
            f'<Relationship Id="{rid}" Type="{rtype}" Target="{target}"/>'
            for rid, rtype, target in rels_entries
        )
        + "</Relationships>"
    )

    with zipfile.ZipFile(out_path, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("[Content_Types].xml", content_types)
        zf.writestr("_rels/.rels", root_rels)
        zf.writestr("word/document.xml", document_xml.encode("utf-8"))
        zf.writestr("word/_rels/document.xml.rels", doc_rels.encode("utf-8"))
        for fname, data in media_files:
            zf.writestr(f"word/{fname}", data)
    return out_path


def pdf_to_word(pdf_path: Path, out_path: Path) -> Path:
    """Convert PDF to editable .docx (Microsoft Word COM when installed -> pdf2docx -> native OOXML builder)."""
    working_pdf = pdf_path
    with pymupdf.open(pdf_path) as doc:
        total_text = sum(len(p.get_text("text").strip()) for p in doc)
        if total_text < 15 and len(doc) > 0:
            ocr_tmp = out_path.parent / f"_ocr_pre_{uuid.uuid4().hex[:6]}.pdf"
            try:
                ocr_pdf(pdf_path, ocr_tmp)
                working_pdf = ocr_tmp
            except Exception:
                pass

    if detect_ms_office().get("word"):
        script = """
import sys, pythoncom, win32com.client
src, dst = sys.argv[1], sys.argv[2]
pythoncom.CoInitialize()
app = win32com.client.DispatchEx("Word.Application")
app.Visible = False
app.DisplayAlerts = 0
doc = None
try:
    doc = app.Documents.Open(src, ConfirmConversions=False, ReadOnly=True, AddToRecentFiles=False)
    doc.SaveAs2(dst, FileFormat=16)
finally:
    if doc is not None:
        doc.Close(False)
    app.Quit(False)
    pythoncom.CoUninitialize()
"""
        if _run_office_com_script(script, working_pdf, out_path, timeout=90):
            return out_path

    if has_module("pdf2docx"):
        from pdf2docx import Converter  # type: ignore

        cv = Converter(str(working_pdf))
        try:
            cv.convert(str(out_path))
            return out_path
        finally:
            cv.close()

    blocks_per_page: list[dict[str, Any]] = []
    with pymupdf.open(working_pdf) as mu_doc, pdfplumber.open(working_pdf) as plumb_doc:
        for idx, page in enumerate(mu_doc):
            items: list[dict[str, Any]] = []
            tables = plumb_doc.pages[idx].extract_tables() or []
            for tbl in tables:
                cleaned_rows = [[(c or "").replace("\n", " ") for c in row] for row in tbl if row]
                if cleaned_rows:
                    items.append({"kind": "table", "rows": cleaned_rows})

            page_dict = page.get_text("dict")
            for block in page_dict.get("blocks", []):
                if block.get("type") == 0:
                    lines_txt = []
                    max_size = 11.0
                    is_bold = False
                    is_italic = False
                    for line in block.get("lines", []):
                        span_strs = []
                        for sp in line.get("spans", []):
                            txt = sp.get("text", "")
                            if txt:
                                span_strs.append(txt)
                                max_size = max(max_size, float(sp.get("size", 11.0)))
                                flags = int(sp.get("flags", 0))
                                if flags & 16 or "bold" in str(sp.get("font", "")).lower():
                                    is_bold = True
                                if flags & 2 or "italic" in str(sp.get("font", "")).lower():
                                    is_italic = True
                        if span_strs:
                            lines_txt.append("".join(span_strs))
                    joined = "\n".join(lines_txt).strip()
                    if joined:
                        items.append(
                            {
                                "kind": "paragraph",
                                "text": joined,
                                "size": max_size,
                                "bold": is_bold,
                                "italic": is_italic,
                            }
                        )
                elif block.get("type") == 1 and block.get("image"):
                    ext = block.get("ext", "png")
                    if ext not in ("png", "jpg", "jpeg"):
                        ext = "png"
                    bx0, by0, bx1, by1 = block["bbox"]
                    items.append(
                        {
                            "kind": "image",
                            "bytes": block["image"],
                            "ext": ext,
                            "width_pt": max(40, bx1 - bx0),
                            "height_pt": max(40, by1 - by0),
                        }
                    )

            blocks_per_page.append({"items": items})

    return _build_minimal_docx(blocks_per_page, out_path)


def pdf_to_excel(pdf_path: Path, out_path: Path) -> Path:
    """Extract tables (with text-line fallback) from PDF into a formatted .xlsx workbook."""
    wb = xlsxwriter.Workbook(str(out_path))
    header_fmt = wb.add_format({"bold": True, "bg_color": "#E2E8F0", "border": 1})
    cell_fmt = wb.add_format({"border": 1, "text_wrap": True, "valign": "top"})

    with pdfplumber.open(pdf_path) as pdf:
        sheet_count = 0
        for p_idx, page in enumerate(pdf.pages, start=1):
            tables = page.extract_tables() or []
            if tables:
                for t_idx, table in enumerate(tables, start=1):
                    sheet_count += 1
                    name = f"Page{p_idx}_T{t_idx}"[:31]
                    ws = wb.add_worksheet(name)
                    col_widths: dict[int, int] = {}
                    for r_idx, row in enumerate(table):
                        for c_idx, val in enumerate(row or []):
                            txt = (val or "").strip()
                            ws.write(r_idx, c_idx, txt, header_fmt if r_idx == 0 else cell_fmt)
                            col_widths[c_idx] = min(50, max(col_widths.get(c_idx, 10), len(txt) + 3))
                    for c_idx, w in col_widths.items():
                        ws.set_column(c_idx, c_idx, w)
            else:
                text = (page.extract_text() or "").splitlines()
                if text:
                    sheet_count += 1
                    ws = wb.add_worksheet(f"Page{p_idx}_Text"[:31])
                    for r_idx, line in enumerate(text):
                        cols = re.split(r"\s{2,}|\t", line.strip())
                        for c_idx, col in enumerate(cols):
                            ws.write(r_idx, c_idx, col)
                    ws.set_column(0, 8, 22)

        if sheet_count == 0:
            ws = wb.add_worksheet("Empty")
            ws.write(0, 0, "No extractable tables or text found (try running PDF OCR first).")
    wb.close()
    return out_path


def pdf_to_ppt(pdf_path: Path, out_path: Path, mode: str = "editable") -> Path:
    """Convert PDF pages to PowerPoint (.pptx) in editable block mode or exact visual slide mode."""
    prs = Presentation()
    blank_layout = prs.slide_layouts[6]

    with pymupdf.open(pdf_path) as doc:
        if len(doc) == 0:
            raise ValueError("PDF has no pages.")
        first_rect = doc[0].rect
        prs.slide_width = Inches(min(16.0, max(5.0, first_rect.width / 72.0)))
        prs.slide_height = Inches(min(12.0, max(4.0, first_rect.height / 72.0)))

        temp_dir = out_path.parent / "_ppt_assets"
        temp_dir.mkdir(exist_ok=True)

        for idx, page in enumerate(doc):
            slide = prs.slides.add_slide(blank_layout)
            pw = max(float(page.rect.width), 1.0)
            ph = max(float(page.rect.height), 1.0)

            if mode == "visual":
                img_path = temp_dir / f"slide_{idx}.png"
                page.get_pixmap(dpi=180, alpha=False).save(img_path)
                slide.shapes.add_picture(str(img_path), 0, 0, width=prs.slide_width, height=prs.slide_height)
                continue

            sx = prs.slide_width / pw
            sy = prs.slide_height / ph
            img_n = 0
            for block in page.get_text("dict").get("blocks", []):
                bx0, by0, bx1, by1 = block["bbox"]
                left = int(bx0 * sx)
                top = int(by0 * sy)
                width = max(int((bx1 - bx0) * sx), int(Inches(0.4)))
                height = max(int((by1 - by0) * sy), int(Inches(0.25)))

                if block.get("type") == 1 and block.get("image"):
                    img_n += 1
                    ext = block.get("ext", "png")
                    img_p = temp_dir / f"s{idx}_i{img_n}.{ext}"
                    img_p.write_bytes(block["image"])
                    try:
                        slide.shapes.add_picture(str(img_p), left, top, width=width, height=height)
                    except Exception:
                        pass
                elif block.get("type") == 0:
                    tb = slide.shapes.add_textbox(left, top, width, height)
                    tf = tb.text_frame
                    tf.word_wrap = True
                    first_p = True
                    for line in block.get("lines", []):
                        line_txt = "".join(s.get("text", "") for s in line.get("spans", []))
                        if not line_txt.strip():
                            continue
                        p = tf.paragraphs[0] if first_p else tf.add_paragraph()
                        first_p = False
                        p.text = line_txt
                        span0 = line["spans"][0]
                        p.font.size = Pt(max(8, min(48, round(float(span0.get("size", 12))))))

    prs.save(str(out_path))
    return out_path


# ---------------------------------------------------------------------------
# Faithful OOXML DOCX -> HTML Parser (Fallback when Word/LibreOffice absent)
# ---------------------------------------------------------------------------

def _twips_to_pt(raw: str | None, default: float = 0.0) -> float:
    if not raw:
        return default
    try:
        return round(int(raw) / 20.0, 2)
    except ValueError:
        return default


def _parse_docx_styles(zf: zipfile.ZipFile, ns: dict[str, str]) -> tuple[dict[str, Any], dict[str, dict[str, Any]]]:
    defaults: dict[str, Any] = {"font_size": 11.0, "font_family": "Calibri, Segoe UI, Arial, sans-serif", "space_after": 0.0, "line_height": 1.15}
    styles_map: dict[str, dict[str, Any]] = {}
    if "word/styles.xml" not in zf.namelist():
        return defaults, styles_map

    root = ET.fromstring(zf.read("word/styles.xml"))
    w_ns = f"{{{ns['w']}}}"

    doc_def = root.find("w:docDefaults", ns)
    if doc_def is not None:
        sz = doc_def.find(".//w:sz", ns)
        if sz is not None and f"{w_ns}val" in sz.attrib:
            defaults["font_size"] = int(sz.attrib[f"{w_ns}val"]) / 2.0
        sp = doc_def.find(".//w:spacing", ns)
        if sp is not None:
            if f"{w_ns}after" in sp.attrib:
                defaults["space_after"] = _twips_to_pt(sp.attrib[f"{w_ns}after"])
            if f"{w_ns}line" in sp.attrib and sp.attrib.get(f"{w_ns}lineRule", "auto") == "auto":
                defaults["line_height"] = round(int(sp.attrib[f"{w_ns}line"]) / 240.0, 2)

    for st in root.findall("w:style", ns):
        sid = st.attrib.get(f"{w_ns}styleId")
        if not sid:
            continue
        info: dict[str, Any] = {}
        jc = st.find("./w:pPr/w:jc", ns)
        if jc is not None:
            info["jc"] = jc.attrib.get(f"{w_ns}val", "")
        sp = st.find("./w:pPr/w:spacing", ns)
        if sp is not None:
            if f"{w_ns}before" in sp.attrib:
                info["before"] = _twips_to_pt(sp.attrib[f"{w_ns}before"])
            if f"{w_ns}after" in sp.attrib:
                info["after"] = _twips_to_pt(sp.attrib[f"{w_ns}after"])
        sz = st.find("./w:rPr/w:sz", ns)
        if sz is not None and f"{w_ns}val" in sz.attrib:
            info["font_size"] = int(sz.attrib[f"{w_ns}val"]) / 2.0
        if st.find("./w:rPr/w:b", ns) is not None:
            info["bold"] = True
        styles_map[sid] = info
    return defaults, styles_map


def _render_docx_paragraph(
    p_el: Any,
    ns: dict[str, str],
    media_map: dict[str, str],
    defaults: dict[str, Any],
    styles_map: dict[str, dict[str, Any]],
) -> str:
    w_ns = f"{{{ns['w']}}}"
    ppr = p_el.find("w:pPr", ns)
    pstyle_el = ppr.find("w:pStyle", ns) if ppr is not None else None
    style_id = pstyle_el.attrib.get(f"{w_ns}val", "") if pstyle_el is not None else ""
    st = styles_map.get(style_id, {})

    jc_el = ppr.find("w:jc", ns) if ppr is not None else None
    jc = jc_el.attrib.get(f"{w_ns}val", st.get("jc", "left")) if jc_el is not None else st.get("jc", "left")
    if jc == "both":
        jc = "justify"

    sp_el = ppr.find("w:spacing", ns) if ppr is not None else None
    before_pt = _twips_to_pt(sp_el.attrib.get(f"{w_ns}before")) if sp_el is not None and f"{w_ns}before" in sp_el.attrib else st.get("before", 0.0)
    after_pt = _twips_to_pt(sp_el.attrib.get(f"{w_ns}after")) if sp_el is not None and f"{w_ns}after" in sp_el.attrib else st.get("after", defaults["space_after"])

    ind_el = ppr.find("w:ind", ns) if ppr is not None else None
    left_ind_pt = _twips_to_pt(ind_el.attrib.get(f"{w_ns}left")) if ind_el is not None and f"{w_ns}left" in ind_el.attrib else 0.0

    has_right_tab = False
    tabs_el = ppr.find("w:tabs", ns) if ppr is not None else None
    if tabs_el is not None:
        for tab_def in tabs_el.findall("w:tab", ns):
            if tab_def.attrib.get(f"{w_ns}val") == "right":
                has_right_tab = True

    segments: list[list[str]] = [[]]
    for child in p_el:
        ctag = ET.QName(child).localname
        if ctag == "r":
            rpr = child.find("w:rPr", ns)
            css_parts: list[str] = []
            sz_el = rpr.find("w:sz", ns) if rpr is not None else None
            if sz_el is not None and f"{w_ns}val" in sz_el.attrib:
                css_parts.append(f"font-size:{int(sz_el.attrib[f'{w_ns}val']) / 2.0}pt")
            elif "font_size" in st:
                css_parts.append(f"font-size:{st['font_size']}pt")
            if rpr is not None:
                b_el = rpr.find("w:b", ns)
                if b_el is not None and b_el.attrib.get(f"{w_ns}val", "1") not in ("0", "false"):
                    css_parts.append("font-weight:700")
                i_el = rpr.find("w:i", ns)
                if i_el is not None and i_el.attrib.get(f"{w_ns}val", "1") not in ("0", "false"):
                    css_parts.append("font-style:italic")
                u_el = rpr.find("w:u", ns)
                if u_el is not None and u_el.attrib.get(f"{w_ns}val", "single") != "none":
                    css_parts.append("text-decoration:underline")
                col_el = rpr.find("w:color", ns)
                if col_el is not None and col_el.attrib.get(f"{w_ns}val", "auto") not in ("auto", ""):
                    css_parts.append(f"color:#{col_el.attrib[f'{w_ns}val']}")
            elif st.get("bold"):
                css_parts.append("font-weight:700")

            style_attr = f' style="{";".join(css_parts)}"' if css_parts else ""

            for sub in child:
                stag = ET.QName(sub).localname
                if stag == "t" and sub.text:
                    segments[-1].append(f"<span{style_attr}>{html.escape(sub.text)}</span>")
                elif stag == "tab":
                    if has_right_tab:
                        segments.append([])
                    else:
                        segments[-1].append('<span style="display:inline-block;min-width:36pt;">&#9;</span>')
                elif stag == "br":
                    if sub.attrib.get(f"{w_ns}type") == "page":
                        segments[-1].append('<div class="page-break"></div>')
                    else:
                        segments[-1].append("<br/>")
                elif stag in ("drawing", "pict"):
                    for blip in sub.iter():
                        if ET.QName(blip).localname in ("blip", "imagedata"):
                            for k, v in blip.attrib.items():
                                if (k.endswith("embed") or k.endswith("id")) and v in media_map:
                                    segments[-1].append(f'<img src="{media_map[v]}" alt="" />')
        elif ctag == "hyperlink":
            htxt = "".join(t.text for t in child.findall(".//w:t", ns) if t.text)
            if htxt:
                segments[-1].append(f'<span style="color:#2563eb;text-decoration:underline;">{html.escape(htxt)}</span>')

    p_css = (
        f"text-align:{jc};margin-top:{before_pt}pt;margin-bottom:{after_pt}pt;"
        f"padding-left:{left_ind_pt}pt;min-height:1.1em;"
    )
    if has_right_tab and len(segments) >= 2:
        left_part = "".join(segments[0])
        right_part = "".join("".join(s) for s in segments[1:])
        return (
            f'<div style="display:flex;justify-content:space-between;align-items:baseline;{p_css}">'
            f"<span>{left_part}</span><span>{right_part}</span></div>"
        )

    inner = "".join("".join(s) for s in segments)
    if not inner.strip():
        inner = "&nbsp;"
    return f'<p style="{p_css}">{inner}</p>'


def _render_docx_table(
    tbl_el: Any,
    ns: dict[str, str],
    media_map: dict[str, str],
    defaults: dict[str, Any],
    styles_map: dict[str, dict[str, Any]],
) -> str:
    w_ns = f"{{{ns['w']}}}"
    col_widths_pt: list[float] = []
    tbl_grid = tbl_el.find("w:tblGrid", ns)
    if tbl_grid is not None:
        for gc in tbl_grid.findall("w:gridCol", ns):
            col_widths_pt.append(_twips_to_pt(gc.attrib.get(f"{w_ns}w"), 80.0))

    total_w = sum(col_widths_pt) or 460.0
    colgroup = ""
    if col_widths_pt:
        cols_html = "".join(
            f'<col style="width:{round((w / total_w) * 100, 2)}%;" />' for w in col_widths_pt
        )
        colgroup = f"<colgroup>{cols_html}</colgroup>"

    raw_rows = tbl_el.findall("w:tr", ns)
    rendered_rows: list[list[dict[str, Any]]] = []
    for tr in raw_rows:
        row_cells: list[dict[str, Any]] = []
        col_cursor = 0
        for tc in tr.findall("w:tc", ns):
            tcpr = tc.find("w:tcPr", ns)
            gs_el = tcpr.find("w:gridSpan", ns) if tcpr is not None else None
            colspan = int(gs_el.attrib.get(f"{w_ns}val", "1")) if gs_el is not None else 1

            vm_el = tcpr.find("w:vMerge", ns) if tcpr is not None else None
            vm_val = vm_el.attrib.get(f"{w_ns}val", "continue") if vm_el is not None else None

            shd_el = tcpr.find("w:shd", ns) if tcpr is not None else None
            fill_hex = shd_el.attrib.get(f"{w_ns}fill", "") if shd_el is not None else ""
            bg_css = f"background:#{fill_hex};" if fill_hex and fill_hex.lower() != "auto" else ""

            cell_html = "".join(
                _render_docx_paragraph(p, ns, media_map, defaults, styles_map)
                for p in tc.findall("w:p", ns)
            )
            row_cells.append(
                {
                    "col": col_cursor,
                    "colspan": colspan,
                    "rowspan": 1,
                    "vmerge": vm_val,
                    "skip": False,
                    "bg_css": bg_css,
                    "html": cell_html or "&nbsp;",
                }
            )
            col_cursor += colspan
        rendered_rows.append(row_cells)

    for r_i, row in enumerate(rendered_rows):
        for cell in row:
            if cell["vmerge"] == "restart":
                span = 1
                for nr in range(r_i + 1, len(rendered_rows)):
                    match = next((c for c in rendered_rows[nr] if c["col"] == cell["col"]), None)
                    if match and match["vmerge"] == "continue":
                        match["skip"] = True
                        span += 1
                    else:
                        break
                cell["rowspan"] = span
            elif cell["vmerge"] == "continue":
                cell["skip"] = True

    trs_html = []
    for row in rendered_rows:
        tds = []
        for cell in row:
            if cell["skip"]:
                continue
            attrs = []
            if cell["colspan"] > 1:
                attrs.append(f'colspan="{cell["colspan"]}"')
            if cell["rowspan"] > 1:
                attrs.append(f'rowspan="{cell["rowspan"]}"')
            if cell["bg_css"]:
                attrs.append(f'style="{cell["bg_css"]}"')
            attr_str = (" " + " ".join(attrs)) if attrs else ""
            tds.append(f"<td{attr_str}>{cell['html']}</td>")
        trs_html.append(f"<tr>{''.join(tds)}</tr>")

    return f"<table>{colgroup}{''.join(trs_html)}</table>"


def _docx_to_html(docx_path: Path) -> str:
    ns = {"w": "http://schemas.openxmlformats.org/wordprocessingml/2006/main"}
    w_ns = f"{{{ns['w']}}}"
    parts: list[str] = []
    media_map: dict[str, str] = {}

    with zipfile.ZipFile(docx_path, "r") as zf:
        defaults, styles_map = _parse_docx_styles(zf, ns)

        if "word/_rels/document.xml.rels" in zf.namelist():
            rels_root = ET.fromstring(zf.read("word/_rels/document.xml.rels"))
            for rel in rels_root:
                rid = rel.attrib.get("Id", "")
                target = rel.attrib.get("Target", "")
                media_path = target.lstrip("/")
                if not media_path.startswith("word/"):
                    media_path = f"word/{media_path}"
                if media_path in zf.namelist():
                    mime, _ = mimetypes.guess_type(media_path)
                    b64 = base64.b64encode(zf.read(media_path)).decode("ascii")
                    media_map[rid] = f"data:{mime or 'image/png'};base64,{b64}"

        doc_xml = ET.fromstring(zf.read("word/document.xml"))
        body = doc_xml.find("w:body", ns)
        if body is None:
            return _wrap_html_doc(docx_path.stem, "<p>(Empty document)</p>")

        page_css = "size: A4; margin: 18mm;"
        sect = body.find("w:sectPr", ns)
        if sect is not None:
            pg_sz = sect.find("w:pgSz", ns)
            pg_mar = sect.find("w:pgMar", ns)
            sz_css = "A4"
            if pg_sz is not None:
                pw = _twips_to_pt(pg_sz.attrib.get(f"{w_ns}w"), 595.0)
                ph = _twips_to_pt(pg_sz.attrib.get(f"{w_ns}h"), 842.0)
                sz_css = f"{pw}pt {ph}pt"
            mar_css = "36pt"
            if pg_mar is not None:
                mt = _twips_to_pt(pg_mar.attrib.get(f"{w_ns}top"), 54.0)
                mr = _twips_to_pt(pg_mar.attrib.get(f"{w_ns}right"), 54.0)
                mb = _twips_to_pt(pg_mar.attrib.get(f"{w_ns}bottom"), 54.0)
                ml = _twips_to_pt(pg_mar.attrib.get(f"{w_ns}left"), 54.0)
                mar_css = f"{mt}pt {mr}pt {mb}pt {ml}pt"
            page_css = f"size: {sz_css}; margin: {mar_css};"

        for child in body:
            tag = ET.QName(child).localname
            if tag == "p":
                parts.append(_render_docx_paragraph(child, ns, media_map, defaults, styles_map))
            elif tag == "tbl":
                parts.append(_render_docx_table(child, ns, media_map, defaults, styles_map))

    base_body_css = (
        f'body {{ font-family: {defaults["font_family"]}; font-size: {defaults["font_size"]}pt; '
        f'line-height: {defaults["line_height"]}; }}'
    )
    return _wrap_html_doc(docx_path.stem, "\n".join(parts), extra_css=base_body_css, page_css=page_css)


def _xlsx_to_html(xlsx_path: Path) -> tuple[str, bool]:
    sections: list[str] = []
    max_cols = 0
    with zipfile.ZipFile(xlsx_path, "r") as zf:
        shared: list[str] = []
        if "xl/sharedStrings.xml" in zf.namelist():
            sroot = ET.fromstring(zf.read("xl/sharedStrings.xml"))
            for si in sroot:
                shared.append("".join(t.text or "" for t in si.iter() if ET.QName(t).localname == "t"))

        wb_root = ET.fromstring(zf.read("xl/workbook.xml"))
        sheet_names = [
            s.attrib.get("name", f"Sheet{i+1}")
            for i, s in enumerate(wb_root.iter())
            if ET.QName(s).localname == "sheet"
        ]
        sheet_paths = sorted(
            n for n in zf.namelist() if re.match(r"xl/worksheets/sheet\d+\.xml$", n)
        )

        for idx, sp in enumerate(sheet_paths):
            sname = sheet_names[idx] if idx < len(sheet_names) else f"Sheet {idx + 1}"
            sroot = ET.fromstring(zf.read(sp))
            rows_html = []
            for r_idx, row in enumerate(sroot.iter()):
                if ET.QName(row).localname != "row":
                    continue
                cells = []
                for c in row:
                    if ET.QName(c).localname != "c":
                        continue
                    ctype = c.attrib.get("t", "")
                    val_text = ""
                    if ctype == "inlineStr":
                        val_text = "".join(t.text or "" for t in c.iter() if ET.QName(t).localname == "t")
                    else:
                        v_el = next((ch for ch in c if ET.QName(ch).localname == "v"), None)
                        if v_el is not None and v_el.text is not None:
                            if ctype == "s" and v_el.text.isdigit():
                                s_i = int(v_el.text)
                                val_text = shared[s_i] if s_i < len(shared) else v_el.text
                            else:
                                val_text = v_el.text
                    tag = "th" if r_idx == 0 else "td"
                    cells.append(f"<{tag}>{html.escape(val_text)}</{tag}>")
                max_cols = max(max_cols, len(cells))
                if cells:
                    rows_html.append(f"<tr>{''.join(cells)}</tr>")
            sections.append(f"<h2>{html.escape(sname)}</h2><table>{''.join(rows_html)}</table>")

    return _wrap_html_doc(xlsx_path.stem, "\n".join(sections)), max_cols > 6


def _pptx_to_html(pptx_path: Path) -> str:
    prs = Presentation(str(pptx_path))
    w_in = prs.slide_width.inches
    h_in = prs.slide_height.inches
    slides_html: list[str] = []

    for s_idx, slide in enumerate(prs.slides, start=1):
        blocks: list[str] = []
        for shape in slide.shapes:
            left_pct = (shape.left / prs.slide_width) * 100
            top_pct = (shape.top / prs.slide_height) * 100
            w_pct = (shape.width / prs.slide_width) * 100
            h_pct = (shape.height / prs.slide_height) * 100
            pos_css = f"position:absolute;left:{left_pct:.2f}%;top:{top_pct:.2f}%;width:{w_pct:.2f}%;height:{h_pct:.2f}%;"

            if shape.has_text_frame:
                paras = "".join(
                    f"<p style='margin:0 0 6px'>{html.escape(p.text)}</p>"
                    for p in shape.text_frame.paragraphs
                    if p.text.strip()
                )
                if paras:
                    blocks.append(f"<div style='{pos_css}overflow:hidden;'>{paras}</div>")
            elif shape.has_table:
                trs = []
                for r in shape.table.rows:
                    tds = "".join(f"<td>{html.escape(c.text)}</td>" for c in r.cells)
                    trs.append(f"<tr>{tds}</tr>")
                blocks.append(f"<div style='{pos_css}'><table>{''.join(trs)}</table></div>")
            elif shape.shape_type == 13:
                try:
                    img = shape.image
                    b64 = base64.b64encode(img.blob).decode("ascii")
                    blocks.append(
                        f"<img src='data:{img.content_type};base64,{b64}' "
                        f"style='{pos_css}object-fit:contain;' />"
                    )
                except Exception:
                    pass

        slides_html.append(
            f"<section class='slide'>{''.join(blocks)}"
            f"<span class='snum'>{s_idx}</span></section>"
        )

    css = f"""
      @page {{ size: {w_in:.2f}in {h_in:.2f}in; margin: 0; }}
      .slide {{ position: relative; width: {w_in:.2f}in; height: {h_in:.2f}in; page-break-after: always; overflow: hidden; background: #fff; padding: 12px; box-sizing: border-box; }}
      .snum {{ position: absolute; bottom: 8px; right: 14px; font-size: 9pt; color: #94a3b8; }}
    """
    return _wrap_html_doc(pptx_path.stem, "\n".join(slides_html), extra_css=css)


def _odf_to_html(odf_path: Path) -> str:
    parts: list[str] = []
    media_map: dict[str, str] = {}
    with zipfile.ZipFile(odf_path, "r") as zf:
        for name in zf.namelist():
            if name.startswith("Pictures/"):
                mime, _ = mimetypes.guess_type(name)
                b64 = base64.b64encode(zf.read(name)).decode("ascii")
                media_map[name] = f"data:{mime or 'image/png'};base64,{b64}"

        root = ET.fromstring(zf.read("content.xml"))
        for el in root.iter():
            local = ET.QName(el).localname
            if local == "h":
                txt = "".join(el.itertext()).strip()
                if txt:
                    parts.append(f"<h2>{html.escape(txt)}</h2>")
            elif local == "p":
                if any(ET.QName(anc).localname == "table" for anc in el.iterancestors()):
                    continue
                txt = "".join(el.itertext()).strip()
                if txt:
                    parts.append(f"<p style='margin:0 0 6pt'>{html.escape(txt)}</p>")
            elif local == "table":
                rows_html = []
                for row in el:
                    if ET.QName(row).localname != "table-row":
                        continue
                    cells = []
                    for cell in row:
                        if ET.QName(cell).localname in ("table-cell", "covered-table-cell"):
                            ctxt = " ".join("".join(cell.itertext()).split())
                            cells.append(f"<td>{html.escape(ctxt)}</td>")
                    if cells:
                        rows_html.append(f"<tr>{''.join(cells)}</tr>")
                if rows_html:
                    parts.append(f"<table>{''.join(rows_html)}</table>")
            elif local == "image":
                for k, v in el.attrib.items():
                    if k.endswith("href") and v in media_map:
                        parts.append(f'<img src="{media_map[v]}" alt="" />')
    return _wrap_html_doc(odf_path.stem, "\n".join(parts) or "<p>(Empty OpenDocument)</p>")


def office_or_odf_to_pdf(src_path: Path, out_path: Path) -> Path:
    """Convert Word, Excel, PowerPoint, or OpenOffice (ODT/ODS/ODP) files to PDF.

    Priority: Native MS Office COM (exact Word/Excel/PPT rendering) -> LibreOffice -> Faithful HTML/Chrome fallback.
    """
    com_res = ms_office_to_pdf(src_path, out_path)
    if com_res:
        return com_res

    converted = libreoffice_convert(src_path, out_path.parent, "pdf")
    if converted:
        if converted != out_path:
            converted.replace(out_path)
        return out_path

    ext = src_path.suffix.lower()
    if ext == ".docx":
        return _html_string_to_pdf(_docx_to_html(src_path), out_path)
    if ext == ".xlsx":
        html_doc, is_wide = _xlsx_to_html(src_path)
        return _html_string_to_pdf(html_doc, out_path, landscape=is_wide)
    if ext == ".pptx":
        return _html_string_to_pdf(_pptx_to_html(src_path), out_path)
    if ext in (".odt", ".ods", ".odp"):
        return _html_string_to_pdf(_odf_to_html(src_path), out_path, landscape=(ext == ".odp"))

    if ext in (".doc", ".xls", ".ppt"):
        head = src_path.read_bytes()[:16]
        if head.lstrip().startswith(b"{\\rtf"):
            return rtf_to_pdf(src_path, out_path)
        raise RuntimeError(
            f"Legacy binary '{ext}' conversion requires Microsoft Office or LibreOffice."
        )
    raise ValueError(f"Unsupported Office/OpenOffice format: '{ext}'")


def txt_to_pdf(
    src_path: Path | None,
    out_path: Path,
    raw_text: str | None = None,
    monospace: bool = False,
    font_size: int = 11,
) -> Path:
    """Convert plain text file or raw string to clean paged PDF."""
    content = raw_text if raw_text is not None else src_path.read_text(encoding="utf-8", errors="replace")  # type: ignore[union-attr]
    if detect_chrome():
        font_css = '"Consolas", "Courier New", monospace' if monospace else '"Segoe UI", Arial, sans-serif'
        escaped = html.escape(content)
        body = f'<pre style="font-family:{font_css};font-size:{font_size}pt;white-space:pre-wrap;word-break:break-word;margin:0;">{escaped}</pre>'
        return _html_string_to_pdf(_wrap_html_doc(src_path.stem if src_path else "text", body), out_path)

    c = rl_canvas.Canvas(str(out_path), pagesize=A4)
    w, h = A4
    y = h - 50
    c.setFont("Courier" if monospace else "Helvetica", font_size)
    for line in content.splitlines():
        if y < 50:
            c.showPage()
            c.setFont("Courier" if monospace else "Helvetica", font_size)
            y = h - 50
        c.drawString(48, y, line[:110])
        y -= font_size + 4
    c.save()
    return out_path


def _decode_rtf_text(rtf_raw: str) -> str:
    pattern = re.compile(
        r"\\([a-z]{1,32})(-?\d+)?[ ]?|\\'([0-9a-fA-F]{2})|\\([^a-z])|([{}])|([^\\{}]+)"
    )
    destinations = {
        "fonttbl", "colortbl", "stylesheet", "info", "pict", "object", "header",
        "footer", "headerl", "headerr", "headerf", "footerl", "footerr", "footerf",
        "fldinst", "xmlnstbl", "latentstyles", "datastore", "themedata", "colorschememapping",
    }
    stack: list[tuple[int, bool]] = []
    ignorable = False
    ucskip = 1
    curskip = 0
    out: list[str] = []

    for match in pattern.finditer(rtf_raw):
        word, arg, hexch, char, brace, tchar = match.groups()
        if brace == "{":
            stack.append((ucskip, ignorable))
        elif brace == "}":
            if stack:
                ucskip, ignorable = stack.pop()
            curskip = 0
        elif char:
            if char in ("{", "}", "\\") and not ignorable:
                out.append(char)
            elif char == "*" and stack:
                ignorable = True
        elif word:
            if word in destinations:
                ignorable = True
            elif ignorable:
                pass
            elif word in ("par", "line"):
                out.append("\n")
            elif word == "tab":
                out.append("\t")
            elif word == "uc":
                ucskip = int(arg) if arg else 1
            elif word == "u" and arg:
                c = int(arg)
                if c < 0:
                    c += 0x10000
                out.append(chr(c))
                curskip = ucskip
        elif hexch and not ignorable:
            if curskip > 0:
                curskip -= 1
            else:
                out.append(bytes.fromhex(hexch).decode("cp1252", errors="replace"))
        elif tchar and not ignorable:
            if curskip > 0:
                tchar = tchar[curskip:]
                curskip = 0
            out.append(tchar.replace("\r", "").replace("\n", ""))
    return "".join(out).strip()


def rtf_to_pdf(src_path: Path, out_path: Path) -> Path:
    """Convert RTF to PDF via MS Word COM / LibreOffice when available or pure-Python RTF parser."""
    com_res = ms_office_to_pdf(src_path, out_path)
    if com_res:
        return com_res
    converted = libreoffice_convert(src_path, out_path.parent, "pdf")
    if converted:
        if converted != out_path:
            converted.replace(out_path)
        return out_path
    raw = src_path.read_text(encoding="latin-1", errors="replace")
    plain = _decode_rtf_text(raw)
    return txt_to_pdf(src_path, out_path, raw_text=plain)


def csv_to_pdf(src_path: Path, out_path: Path) -> Path:
    """Convert CSV into an auto-formatted multi-page HTML table PDF."""
    try:
        df = pd.read_csv(src_path)
        headers = [str(c) for c in df.columns]
        rows = df.fillna("").astype(str).values.tolist()
    except Exception:
        with open(src_path, "r", encoding="utf-8", errors="replace", newline="") as f:
            all_rows = list(csv.reader(f))
        headers = all_rows[0] if all_rows else []
        rows = all_rows[1:] if len(all_rows) > 1 else []

    thead = "<thead><tr>" + "".join(f"<th>{html.escape(h)}</th>" for h in headers) + "</tr></thead>"
    tbody_rows = [
        "<tr>" + "".join(f"<td>{html.escape(cell)}</td>" for cell in row) + "</tr>"
        for row in rows
    ]
    table_html = f"<h2>{html.escape(src_path.stem)}</h2><table>{thead}<tbody>{''.join(tbody_rows)}</tbody></table>"
    extra_css = "table { table-layout: auto; } thead { display: table-header-group; } tr:nth-child(even) td { background: #f8fafc; }"
    return _html_string_to_pdf(
        _wrap_html_doc(src_path.stem, table_html, extra_css=extra_css),
        out_path,
        landscape=(len(headers) > 6),
    )


def epub_to_pdf(src_path: Path, out_path: Path) -> Path:
    """Convert EPUB to PDF via Calibre if installed or pure-Python OPF spine stitched HTML -> Chrome."""
    calibre = detect_calibre()
    if calibre:
        res = subprocess.run([calibre, str(src_path), str(out_path)], capture_output=True, text=True, timeout=180, check=False)
        if res.returncode == 0 and out_path.exists():
            return out_path

    chapters_html: list[str] = []
    with zipfile.ZipFile(src_path, "r") as zf:
        container_xml = ET.fromstring(zf.read("META-INF/container.xml"))
        rootfile = next(
            el.attrib["full-path"]
            for el in container_xml.iter()
            if ET.QName(el).localname == "rootfile" and "full-path" in el.attrib
        )
        opf_dir = str(Path(rootfile).parent).replace("\\", "/")
        if opf_dir == ".":
            opf_dir = ""

        opf_root = ET.fromstring(zf.read(rootfile))
        manifest: dict[str, tuple[str, str]] = {}
        for item in opf_root.iter():
            if ET.QName(item).localname == "item":
                iid = item.attrib.get("id", "")
                href = item.attrib.get("href", "")
                mtype = item.attrib.get("media-type", "")
                full_zip_path = f"{opf_dir}/{href}".lstrip("/")
                manifest[iid] = (full_zip_path, mtype)

        spine_paths: list[str] = []
        for itemref in opf_root.iter():
            if ET.QName(itemref).localname == "itemref":
                idref = itemref.attrib.get("idref", "")
                if idref in manifest:
                    spine_paths.append(manifest[idref][0])

        if not spine_paths:
            spine_paths = sorted(n for n in zf.namelist() if n.endswith((".xhtml", ".html", ".htm")))

        for sp in spine_paths:
            if sp not in zf.namelist():
                continue
            soup = BeautifulSoup(zf.read(sp), "lxml")
            sp_dir = str(Path(sp).parent).replace("\\", "/")
            for img in soup.find_all("img"):
                src = img.get("src", "")
                if src and not src.startswith(("data:", "http")):
                    candidate = str((Path(sp_dir) / src).as_posix())
                    parts: list[str] = []
                    for seg in candidate.split("/"):
                        if seg == "..":
                            if parts:
                                parts.pop()
                        elif seg and seg != ".":
                            parts.append(seg)
                    img_zip_path = "/".join(parts)
                    if img_zip_path in zf.namelist():
                        mime, _ = mimetypes.guess_type(img_zip_path)
                        b64 = base64.b64encode(zf.read(img_zip_path)).decode("ascii")
                        img["src"] = f"data:{mime or 'image/png'};base64,{b64}"
            body = soup.find("body")
            inner = "".join(str(c) for c in body.contents) if body else str(soup)
            chapters_html.append(f"<section class='chapter'>{inner}</section>")

    css = ".chapter { page-break-after: always; }"
    return _html_string_to_pdf(_wrap_html_doc(src_path.stem, "\n".join(chapters_html), extra_css=css), out_path)


def _extract_hwp_ole_prvtext(hwp_path: Path) -> str:
    data = hwp_path.read_bytes()
    if len(data) < 512 or data[:8] != b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1":
        raise ValueError("Not a valid OLE2 HWP file.")

    sector_shift = struct.unpack_from("<H", data, 30)[0]
    sector_size = 1 << sector_shift
    first_dir_sector = struct.unpack_from("<I", data, 48)[0]
    fat_sectors = [s for s in struct.unpack_from("<109I", data, 76) if s < 0xFFFFFFFC]

    fat: list[int] = []
    for fs in fat_sectors:
        off = (fs + 1) * sector_size
        if off + sector_size <= len(data):
            fat.extend(struct.unpack_from(f"<{sector_size // 4}I", data, off))

    def read_chain(start: int, max_len: int | None = None) -> bytes:
        chunks = []
        cur = start
        seen = set()
        while 0 <= cur < len(fat) and cur not in seen:
            seen.add(cur)
            off = (cur + 1) * sector_size
            chunks.append(data[off : off + sector_size])
            cur = fat[cur]
        raw = b"".join(chunks)
        return raw[:max_len] if max_len is not None else raw

    dir_bytes = read_chain(first_dir_sector)
    mini_stream = b""
    mini_fat: list[int] = []
    first_mini_fat = struct.unpack_from("<I", data, 60)[0]
    if first_mini_fat < 0xFFFFFFFC:
        mf_bytes = read_chain(first_mini_fat)
        mini_fat = list(struct.unpack_from(f"<{len(mf_bytes) // 4}I", mf_bytes))

    entries = []
    for off in range(0, len(dir_bytes), 128):
        entry = dir_bytes[off : off + 128]
        if len(entry) < 128:
            break
        nlen = struct.unpack_from("<H", entry, 64)[0]
        etype = entry[66]
        if etype == 0:
            continue
        name = entry[: max(0, nlen - 2)].decode("utf-16le", errors="ignore")
        start_sec = struct.unpack_from("<I", entry, 116)[0]
        size = struct.unpack_from("<I", entry, 120)[0]
        entries.append((name, etype, start_sec, size))
        if etype == 5 and start_sec < 0xFFFFFFFC:
            mini_stream = read_chain(start_sec, size)

    def read_entry(start_sec: int, size: int) -> bytes:
        if size < 4096 and mini_stream:
            out = []
            cur = start_sec
            seen = set()
            while 0 <= cur < len(mini_fat) and cur not in seen:
                seen.add(cur)
                off = cur * 64
                out.append(mini_stream[off : off + 64])
                cur = mini_fat[cur]
            return b"".join(out)[:size]
        return read_chain(start_sec, size)

    for name, etype, start_sec, size in entries:
        if name == "PrvText" and etype == 2:
            raw = read_entry(start_sec, size)
            return raw.decode("utf-16le", errors="ignore").replace("\r\n", "\n")

    texts = []
    for name, etype, start_sec, size in entries:
        if name.startswith("Section") and etype == 2:
            raw = read_entry(start_sec, size)
            try:
                raw = zlib.decompress(raw, -15)
            except Exception:
                pass
            decoded = raw.decode("utf-16le", errors="ignore")
            cleaned = "".join(ch if (ch >= " " or ch in "\n\t") else " " for ch in decoded)
            texts.append(re.sub(r"\s{3,}", "\n", cleaned).strip())
    return "\n\n".join(t for t in texts if t)


def hwp_to_pdf(src_path: Path, out_path: Path) -> Path:
    """Convert Korean HWPX (XML) or legacy HWP (OLE2) documents to PDF."""
    converted = libreoffice_convert(src_path, out_path.parent, "pdf")
    if converted:
        if converted != out_path:
            converted.replace(out_path)
        return out_path

    ext = src_path.suffix.lower()
    if ext == ".hwpx" or zipfile.is_zipfile(src_path):
        paragraphs: list[str] = []
        with zipfile.ZipFile(src_path, "r") as zf:
            sections = sorted(
                n for n in zf.namelist() if n.lower().startswith("contents/section") and n.lower().endswith(".xml")
            )
            for sec in sections:
                root = ET.fromstring(zf.read(sec))
                for el in root.iter():
                    if ET.QName(el).localname == "t" and el.text:
                        paragraphs.append(f"<p>{html.escape(el.text)}</p>")
        body = "\n".join(paragraphs) or "<p>(No text blocks found in HWPX archive)</p>"
        return _html_string_to_pdf(_wrap_html_doc(src_path.stem, body), out_path)

    extracted = _extract_hwp_ole_prvtext(src_path)
    if not extracted.strip():
        raise RuntimeError("Could not extract readable text from this legacy .hwp binary.")
    return txt_to_pdf(src_path, out_path, raw_text=extracted)


def pages_to_pdf(src_path: Path, out_path: Path) -> Path:
    """Convert Apple iWork .pages bundle to PDF by extracting QuickLook preview or using LibreOffice."""
    if zipfile.is_zipfile(src_path):
        with zipfile.ZipFile(src_path, "r") as zf:
            candidates = [
                n for n in zf.namelist()
                if n.lower() in ("quicklook/preview.pdf", "preview.pdf")
                or n.lower().endswith("/preview.pdf")
            ]
            if candidates:
                out_path.write_bytes(zf.read(candidates[0]))
                return out_path

    converted = libreoffice_convert(src_path, out_path.parent, "pdf")
    if converted:
        if converted != out_path:
            converted.replace(out_path)
        return out_path

    raise RuntimeError(
        "This Apple .pages file does not include an embedded QuickLook/Preview.pdf. "
        "Re-export from Apple Pages with preview enabled or install LibreOffice."
    )


def zip_to_pdf(src_path: Path, out_path: Path) -> Path:
    """Safely extract supported documents/images inside a ZIP archive and merge into a single PDF."""
    extract_dir = out_path.parent / "_zip_unpack"
    extract_dir.mkdir(parents=True, exist_ok=True)
    files = safe_extract_zip(src_path, extract_dir)

    pdf_parts: list[Path] = []
    conv_dir = out_path.parent / "_zip_pdfs"
    conv_dir.mkdir(parents=True, exist_ok=True)

    for idx, f in enumerate(files):
        if "__MACOSX" in f.parts or f.name.startswith("."):
            continue
        ext = f.suffix.lower()
        dest = conv_dir / f"{idx:04d}_{f.stem}.pdf"
        try:
            if ext == ".pdf":
                pdf_parts.append(f)
            elif ext in (".jpg", ".jpeg", ".png", ".webp", ".bmp", ".tif", ".tiff"):
                images_to_pdf([f], dest)
                pdf_parts.append(dest)
            elif ext in (".docx", ".doc", ".xlsx", ".xls", ".pptx", ".ppt", ".odt", ".ods", ".odp"):
                office_or_odf_to_pdf(f, dest)
                pdf_parts.append(dest)
            elif ext in (".txt", ".md", ".log", ".json", ".xml"):
                txt_to_pdf(f, dest)
                pdf_parts.append(dest)
            elif ext == ".csv":
                csv_to_pdf(f, dest)
                pdf_parts.append(dest)
            elif ext in (".html", ".htm"):
                html_source_to_pdf(f, dest)
                pdf_parts.append(dest)
            elif ext == ".rtf":
                rtf_to_pdf(f, dest)
                pdf_parts.append(dest)
            elif ext == ".epub":
                epub_to_pdf(f, dest)
                pdf_parts.append(dest)
            elif ext in (".hwp", ".hwpx"):
                hwp_to_pdf(f, dest)
                pdf_parts.append(dest)
            elif ext == ".pages":
                pages_to_pdf(f, dest)
                pdf_parts.append(dest)
        except Exception:
            continue

    if not pdf_parts:
        raise ValueError("ZIP archive contained no convertible documents, PDFs, or images.")
    return merge_pdfs(pdf_parts, out_path)
