"""Multi-format document exporter turning structured AI concepts into PDF, PDF/A, Word, PowerPoint, Excel, or Markdown."""

from __future__ import annotations

import base64
import io
import re
import zipfile
from html import escape as html_escape
from pathlib import Path
from typing import Any
from xml.sax.saxutils import escape as xml_escape

import pymupdf
import xlsxwriter
from PIL import Image
from pptx import Presentation
from pptx.dml.color import RGBColor
from pptx.enum.shapes import MSO_SHAPE
from pptx.util import Inches, Pt

from .optimize_ocr import convert_to_pdfa

SUPPORTED_AI_EXPORT_FORMATS = {"pdf", "pdfa", "docx", "pptx", "xlsx", "md", "txt"}


_LATEX_SYMBOL_MAP = (
    (r"\therefore", "∴"),
    (r"\because", "∵"),
    (r"\Rightarrow", "⇒"),
    (r"\rightarrow", "→"),
    (r"\approx", "≈"),
    (r"\simeq", "≃"),
    (r"\equiv", "≡"),
    (r"\neq", "≠"),
    (r"\leq", "≤"),
    (r"\geq", "≥"),
    (r"\le", "≤"),
    (r"\ge", "≥"),
    (r"\times", "×"),
    (r"\cdot", "·"),
    (r"\div", "÷"),
    (r"\pm", "±"),
    (r"\infty", "∞"),
    (r"\angle", "∠"),
    (r"\circ", "°"),
    (r"\alpha", "α"),
    (r"\beta", "β"),
    (r"\gamma", "γ"),
    (r"\Delta", "Δ"),
    (r"\delta", "δ"),
    (r"\theta", "θ"),
    (r"\phi", "φ"),
    (r"\varphi", "φ"),
    (r"\omega", "ω"),
    (r"\Omega", "Ω"),
    (r"\mu", "μ"),
    (r"\pi", "π"),
)


def _format_latex_frac(match: re.Match[str]) -> str:
    """Format a flat LaTeX fraction into readable inline Unicode notation."""
    num = match.group(1).strip()
    den = match.group(2).strip()
    num_s = f"({num})" if any(ch in num for ch in ("+", "-", " ")) else num
    den_s = den if (len(den) <= 3 and den.isalnum()) else f"({den})"
    return f"{num_s} / {den_s}"


def _normalize_math_unicode(text: str) -> str:
    """Normalize common ASCII/LaTeX math shorthands cleanly to standard Unicode symbols."""
    s = str(text or "")
    for _ in range(4):
        updated = re.sub(r"\\sqrt\{([^{}]+)\}", r"√(\1)", s)
        updated = re.sub(r"\\frac\{([^{}]+)\}\{([^{}]+)\}", _format_latex_frac, updated)
        if updated == s:
            break
        s = updated
    s = re.sub(r"\\mu\s+([FHAmVsWΩ])", r"μ\1", s)
    for cmd, sym in _LATEX_SYMBOL_MAP:
        s = s.replace(cmd, sym)
    s = s.replace(r"\%", "%")
    for old, new in (("=>", "⇒"), ("->", "→"), (">=", "≥"), ("<=", "≤"), ("!=", "≠"), ("+/-", "±"), ("~=", "≈")):
        s = s.replace(old, new)
    return s


def _split_math_tokens(text: str) -> list[tuple[str, str]]:
    """Split text into ('plain'|'sub'|'sup', content) tuples for sub/superscript formatting."""
    clean = _normalize_math_unicode(text)
    pattern = re.compile(
        r"(?P<base>[A-Za-z0-9\u0391-\u03C9])_(?:\{(?P<sub_b>[^}]{1,12})\}|(?P<sub_s>[A-Za-z0-9,]{1,4})\b)"
        r"|\^(?:\{(?P<sup_b>[^}]{1,12})\}|(?P<sup_s>[-+\u2212]?[A-Za-z0-9]{1,4})\b)"
    )
    tokens: list[tuple[str, str]] = []
    pos = 0
    for m in pattern.finditer(clean):
        if m.start() > pos:
            tokens.append(("plain", clean[pos : m.start()]))
        if m.group("base") is not None:
            tokens.append(("plain", m.group("base")))
            tokens.append(("sub", m.group("sub_b") or m.group("sub_s") or ""))
        else:
            tokens.append(("sup", m.group("sup_b") or m.group("sup_s") or ""))
        pos = m.end()
    if pos < len(clean):
        tokens.append(("plain", clean[pos:]))
    return tokens or [("plain", "")]


def _format_math_html(text: str) -> str:
    """Format Unicode math expressions with crisp HTML <sub>/<sup> subscripts and superscripts."""
    out: list[str] = []
    for kind, val in _split_math_tokens(text):
        esc = html_escape(val)
        if kind == "sub":
            out.append(f"<sub>{esc}</sub>")
        elif kind == "sup":
            out.append(f"<sup>{esc}</sup>")
        else:
            out.append(esc)
    return "".join(out)


def _decode_png_data_url(data_url: str) -> tuple[bytes, int, int] | None:
    """Decode a data:image/png;base64,... string cleanly into (bytes, width, height)."""
    raw = str(data_url or "")
    if not raw.startswith("data:image/"):
        return None
    try:
        _, b64 = raw.split(",", 1)
        png_bytes = base64.b64decode(b64)
        with Image.open(io.BytesIO(png_bytes)) as im:
            w, h = im.size
        return png_bytes, w, h
    except Exception:
        return None


def format_analysis_markdown(data: dict[str, Any]) -> str:
    """Render structured concept JSON cleanly as Markdown."""
    lines: list[str] = []
    title = (data.get("title") or "AI Document Analysis").strip()
    subtitle = (data.get("subtitle") or "").strip()
    subject = (data.get("subject_area") or "").strip()

    lines.append(f"# {title}")
    if subtitle:
        lines.append(f"*{subtitle}*")
    if subject:
        lines.append(f"**Subject:** {subject}")
    lines.append("")

    if data.get("overview"):
        lines.append("## Overview")
        lines.append(str(data["overview"]).strip())
        lines.append("")

    if data.get("notebook_pages"):
        for pg in data["notebook_pages"]:
            lines.append(f"---")
            lines.append(f"### Source Page {pg.get('page', '')}")
            for blk in pg.get("blocks") or []:
                bt = blk.get("type")
                if bt == "heading":
                    lines.append(f"#### {blk.get('text', '')}")
                elif bt == "label":
                    lines.append(f"**{blk.get('text', '')}**")
                elif bt == "diagram":
                    cap = blk.get("caption") or "Inline Diagram"
                    lines.append(f"> *[Diagram: {cap}]*")
                elif bt == "math":
                    lines.append(f"`{_normalize_math_unicode(blk.get('text', ''))}`  ")
                elif bt == "bullet":
                    lines.append(f"- {blk.get('text', '')}")
                elif bt == "table":
                    headers = [str(h).strip() for h in (blk.get("headers") or [])]
                    rows = blk.get("rows") or []
                    if headers:
                        lines.append("| " + " | ".join(headers) + " |")
                        lines.append("| " + " | ".join(["---"] * len(headers)) + " |")
                        for r in rows:
                            padded = [str(r[i]).strip() if i < len(r) else "" for i in range(len(headers))]
                            lines.append("| " + " | ".join(padded) + " |")
                elif blk.get("text"):
                    lines.append(str(blk["text"]))
            lines.append("")
        return "\n".join(lines).strip() + "\n"

    for sec in data.get("sections") or []:
        heading = (sec.get("heading") or "Section").strip()
        lines.append(f"## {heading}")
        if sec.get("explanation"):
            lines.append(str(sec["explanation"]).strip())
            lines.append("")
        for kp in sec.get("key_points") or []:
            lines.append(f"- {str(kp).strip()}")
        if sec.get("key_points"):
            lines.append("")
        for fm in sec.get("formulas") or []:
            lines.append(f"> **Formula / Key Note:** `{str(fm).strip()}`")
        if sec.get("formulas"):
            lines.append("")

    for tbl in data.get("tables") or []:
        t_title = (tbl.get("title") or "Structured Table").strip()
        headers = [str(h).strip() for h in (tbl.get("headers") or [])]
        rows = tbl.get("rows") or []
        if headers:
            lines.append(f"## {t_title}")
            lines.append("| " + " | ".join(headers) + " |")
            lines.append("| " + " | ".join(["---"] * len(headers)) + " |")
            for row in rows:
                padded = [str(row[i]).replace("\n", " ").strip() if i < len(row) else "" for i in range(len(headers))]
                lines.append("| " + " | ".join(padded) + " |")
            lines.append("")

    if data.get("takeaways"):
        lines.append("## Key Takeaways")
        for tk in data["takeaways"]:
            lines.append(f"- {str(tk).strip()}")
        lines.append("")

    return "\n".join(lines).strip() + "\n"


def _build_story_html(data: dict[str, Any]) -> str:
    """Build clean styled HTML for multi-page PyMuPDF Story PDF generation."""
    title = html_escape(str(data.get("title") or "AI Document Analysis"))
    subtitle = html_escape(str(data.get("subtitle") or ""))
    subject = html_escape(str(data.get("subject_area") or ""))
    overview = html_escape(str(data.get("overview") or "")).replace("\n", "<br/>")

    parts = [
        """<!DOCTYPE html><html><head><meta charset="utf-8"/><style>
        body { font-family: sans-serif; font-size: 10.5pt; line-height: 1.5; color: #0f172a; }
        .banner { background-color: #0f172a; color: #f8fafc; padding: 14px 18px; border-left: 6px solid #3b82f6; margin-bottom: 14px; }
        .badge { color: #93c5fd; font-size: 8.5pt; font-weight: bold; text-transform: uppercase; letter-spacing: 0.6px; }
        h1 { font-size: 18pt; margin: 4px 0 4px 0; color: #ffffff; }
        .sub { font-size: 10pt; color: #cbd5e1; margin: 0; }
        h2 { font-size: 13pt; color: #1e3a8a; border-bottom: 1.5px solid #cbd5e1; padding-bottom: 3px; margin-top: 14px; margin-bottom: 6px; }
        .overview { background-color: #eff6ff; border-left: 4px solid #2563eb; padding: 10px 12px; margin-bottom: 12px; }
        .formula { background-color: #f1f5f9; border: 1px solid #cbd5e1; border-left: 4px solid #0d9488; padding: 7px 10px; font-family: monospace; font-size: 9.8pt; margin: 6px 0; }
        ul { margin: 4px 0 10px 18px; padding: 0; }
        li { margin-bottom: 4px; }
        table { width: 100%; border-collapse: collapse; margin: 10px 0 14px 0; font-size: 9.5pt; }
        th { background-color: #1e3a8a; color: #ffffff; padding: 6px 8px; text-align: left; border: 1px solid #1e3a8a; }
        td { padding: 6px 8px; border: 1px solid #cbd5e1; vertical-align: top; }
        .alt { background-color: #f8fafc; }
        .takeaways { background-color: #ecfdf5; border-left: 4px solid #10b981; padding: 10px 12px; margin-top: 10px; }
        </style></head><body>""",
        '<div class="banner">',
    ]
    if subject:
        parts.append(f'<div class="badge">{subject}</div>')
    parts.append(f"<h1>{title}</h1>")
    if subtitle:
        parts.append(f'<p class="sub">{subtitle}</p>')
    parts.append("</div>")

    if overview:
        parts.append(f'<div class="overview"><strong>Concept Overview:</strong><br/>{overview}</div>')

    for sec in data.get("sections") or []:
        heading = html_escape(str(sec.get("heading") or "Section"))
        parts.append(f"<h2>{heading}</h2>")
        if sec.get("explanation"):
            exp = html_escape(str(sec["explanation"])).replace("\n", "<br/>")
            parts.append(f"<p>{exp}</p>")
        kps = [str(k).strip() for k in (sec.get("key_points") or []) if str(k).strip()]
        if kps:
            parts.append("<ul>" + "".join(f"<li>{html_escape(k)}</li>" for k in kps) + "</ul>")
        for fm in sec.get("formulas") or []:
            if str(fm).strip():
                parts.append(f'<div class="formula">{html_escape(str(fm).strip())}</div>')

    for tbl in data.get("tables") or []:
        headers = [str(h).strip() for h in (tbl.get("headers") or [])]
        rows = tbl.get("rows") or []
        if not headers:
            continue
        if tbl.get("title"):
            parts.append(f"<h2>{html_escape(str(tbl['title']))}</h2>")
        parts.append("<table><thead><tr>" + "".join(f"<th>{html_escape(h)}</th>" for h in headers) + "</tr></thead><tbody>")
        for r_idx, row in enumerate(rows):
            cls = ' class="alt"' if r_idx % 2 == 1 else ""
            cells = "".join(
                f"<td>{html_escape(str(row[i]).strip()) if i < len(row) else ''}</td>"
                for i in range(len(headers))
            )
            parts.append(f"<tr{cls}>{cells}</tr>")
        parts.append("</tbody></table>")

    takeaways = [str(t).strip() for t in (data.get("takeaways") or []) if str(t).strip()]
    if takeaways:
        parts.append('<div class="takeaways"><strong>Key Takeaways</strong><ul>')
        parts.extend(f"<li>{html_escape(tk)}</li>" for tk in takeaways)
        parts.append("</ul></div>")

    parts.append("</body></html>")
    return "".join(parts)


_NOTEBOOK_BLOCK_CSS = """
body { font-family: sans-serif; font-style: italic; font-size: 10.5pt; line-height: 18pt; color: #1b3668; margin: 0; }
p { margin: 0; }
.qhead { color: #1e293b; font-size: 10.8pt; font-weight: bold; }
.ans { color: #1d4ed8; text-decoration: underline; }
.mline { color: #1b3668; }
.tline { color: #1b3668; }
.bline { color: #1b3668; }
.nline { color: #475569; font-size: 9.8pt; }
table { width: 100%; border-collapse: collapse; margin: 0; font-size: 9.5pt; font-style: normal; }
th { background-color: #eef2ff; color: #1e3a8a; padding: 4pt 6pt; text-align: left; border: 0.75pt solid #94a3b8; }
td { padding: 4pt 6pt; border: 0.75pt solid #cbd5e1; color: #1e293b; vertical-align: top; }
"""


def _export_notebook_pdf(data: dict[str, Any], out_path: Path) -> Path:
    """Render transcribed notebook pages block-by-block so MuPDF never overflows or drops pages."""
    paper_style = str(data.get("paper_style") or "ruled").strip().lower()
    is_ruled = paper_style != "clean"
    header_title = str(data.get("title") or "Digital Notebook").strip()[:72]

    top_y, bottom_y = 52.0, 806.0
    left_x, right_x = 58.0, 554.0
    mediabox = pymupdf.paper_rect("a4")
    raw_buf = io.BytesIO()
    writer = pymupdf.DocumentWriter(raw_buf)

    dev = None
    cur_page_idx = -1
    cur_y = top_y
    pending_images: list[tuple[int, pymupdf.Rect, bytes]] = []

    def _begin_new_page() -> None:
        nonlocal dev, cur_page_idx, cur_y
        if dev is not None:
            writer.end_page()
        dev = writer.begin_page(mediabox)
        cur_page_idx += 1
        cur_y = top_y

    _begin_new_page()
    try:
        for pg in data.get("notebook_pages") or []:
            for blk in pg.get("blocks") or []:
                bt = str(blk.get("type") or "text").lower()
                if bt == "diagram":
                    dec = _decode_png_data_url(blk.get("image_data_url", ""))
                    if not dec:
                        continue
                    png_bytes, w, h = dec
                    sc = min(390.0 / max(1, w), 220.0 / max(1, h), 1.0)
                    w_pt = max(20.0, round(w * sc, 1))
                    h_pt = max(20.0, round(h * sc, 1))
                    if cur_y + h_pt + 10.0 > bottom_y and cur_y > top_y:
                        _begin_new_page()
                    x_img = (left_x + right_x - w_pt) / 2.0
                    pending_images.append(
                        (cur_page_idx, pymupdf.Rect(x_img, cur_y + 4.0, x_img + w_pt, cur_y + 4.0 + h_pt), png_bytes)
                    )
                    cur_y += h_pt + 10.0
                    continue

                if bt == "table":
                    headers = [str(h).strip() for h in (blk.get("headers") or [])]
                    rows = blk.get("rows") or []
                    if not headers:
                        continue
                    html_snip = (
                        "<table><thead><tr>"
                        + "".join(f"<th>{_format_math_html(h)}</th>" for h in headers)
                        + "</tr></thead><tbody>"
                        + "".join(
                            "<tr>"
                            + "".join(
                                f"<td>{_format_math_html(str(r[i])) if i < len(r) else ''}</td>"
                                for i in range(len(headers))
                            )
                            + "</tr>"
                            for r in rows
                        )
                        + "</tbody></table>"
                    )
                    x0 = left_x
                else:
                    txt = str(blk.get("text") or "").strip()
                    if not txt:
                        continue
                    cls = {
                        "heading": "qhead",
                        "label": "ans",
                        "math": "mline",
                        "bullet": "bline",
                        "note": "nline",
                    }.get(bt, "tline")
                    html_snip = f'<p class="{cls}">{_format_math_html(txt)}</p>'
                    x0 = left_x + (12.0 if bt == "bullet" else 0.0)

                block_html = f"<!DOCTYPE html><html><head><meta charset='utf-8'/><style>{_NOTEBOOK_BLOCK_CSS}</style></head><body>{html_snip}</body></html>"
                st = pymupdf.Story(html=block_html)
                try:
                    more_m, filled_m = st.place(pymupdf.Rect(x0, cur_y, right_x, bottom_y))
                    if (more_m or float(filled_m[3]) > bottom_y) and cur_y > top_y:
                        del st
                        _begin_new_page()
                        st = pymupdf.Story(html=block_html)
                        more_m, filled_m = st.place(pymupdf.Rect(x0, cur_y, right_x, bottom_y))
                    st.draw(dev, None)
                    cur_y = float(filled_m[3]) + (4.0 if bt in ("heading", "table") else 2.5)
                    while more_m:
                        _begin_new_page()
                        more_m, filled_m = st.place(pymupdf.Rect(x0, cur_y, right_x, bottom_y))
                        st.draw(dev, None)
                        cur_y = float(filled_m[3]) + 2.5
                finally:
                    del st
    finally:
        if dev is not None:
            writer.end_page()
        writer.close()
        del writer

    with pymupdf.open(stream=raw_buf.getvalue(), filetype="pdf") as doc:
        for p_idx, page in enumerate(doc, start=1):
            sh = page.new_shape()
            if is_ruled:
                sh.draw_line((46, 44), (46, 820))
                sh.finish(color=(0.91, 0.72, 0.75), width=0.8)
                for y in range(66, 816, 20):
                    sh.draw_line((48, y), (566, y))
                    sh.finish(color=(0.86, 0.90, 0.96), width=0.55)
            sh.draw_line((58, 44), (554, 44))
            sh.finish(color=(0.82, 0.87, 0.94), width=0.6)
            sh.commit(overlay=False)
            page.insert_text((58, 34), header_title, fontsize=9.5, color=(0.35, 0.42, 0.52))
            num_str = str(p_idx)
            page.insert_text((554 - len(num_str) * 6, 34), num_str, fontsize=9.5, color=(0.35, 0.42, 0.52))
        for page_idx, rect, png_bytes in pending_images:
            if 0 <= page_idx < len(doc):
                doc[page_idx].insert_image(rect, stream=png_bytes)
        doc.save(str(out_path), garbage=3, deflate=True)
    return out_path


def _export_pdf(data: dict[str, Any], out_path: Path) -> Path:
    if data.get("notebook_pages"):
        return _export_notebook_pdf(data, out_path)
    html = _build_story_html(data)
    story = pymupdf.Story(html=html)
    writer = pymupdf.DocumentWriter(str(out_path))
    mediabox = pymupdf.paper_rect("a4")
    where = mediabox + (42, 42, -42, -42)
    try:
        more = True
        while more:
            dev = writer.begin_page(mediabox)
            more, _ = story.place(where)
            story.draw(dev, None)
            writer.end_page()
    finally:
        writer.close()
        del writer
        del story
    return out_path


def _docx_math_runs(text: str, *, color: str = "0F172A", size_half_pt: int = 22, bold: bool = False, italic: bool = False) -> str:
    """Build Word OOXML <w:r> elements preserving sub/superscripts and line breaks."""
    base_flags = f'<w:color w:val="{color}"/><w:sz w:val="{size_half_pt}"/><w:szCs w:val="{size_half_pt}"/>'
    if bold:
        base_flags += "<w:b/>"
    if italic:
        base_flags += "<w:i/>"

    lines = str(text or "").split("\n")
    runs: list[str] = []
    for idx, line in enumerate(lines):
        if idx > 0:
            runs.append("<w:r><w:br/></w:r>")
        for kind, val in _split_math_tokens(line):
            va = '<w:vertAlign w:val="subscript"/>' if kind == "sub" else ('<w:vertAlign w:val="superscript"/>' if kind == "sup" else "")
            runs.append(f'<w:r><w:rPr>{base_flags}{va}</w:rPr><w:t xml:space="preserve">{xml_escape(val)}</w:t></w:r>')
    return "".join(runs)


def _export_docx(data: dict[str, Any], out_path: Path) -> Path:
    """Create a rich styled editable Word (.docx) document directly via OOXML, with inline diagrams."""
    body_xml: list[str] = []
    media_files: list[tuple[str, bytes]] = []

    def add_para(text: str, *, style: str = "Normal", color: str = "0F172A", size_half_pt: int = 22, bold: bool = False, italic: bool = False, underline: bool = False, shade: str | None = None, left_border: str | None = None, indent_left: int = 0, space_after: int = 100) -> None:
        ppr = [f'<w:pStyle w:val="{style}"/>', f'<w:spacing w:after="{space_after}" w:line="276" w:lineRule="auto"/>']
        if indent_left > 0:
            ppr.append(f'<w:ind w:left="{indent_left}"/>')
        if shade:
            ppr.append(f'<w:shd w:val="clear" w:color="auto" w:fill="{shade}"/>')
        if left_border:
            ppr.append(f'<w:pBdr><w:left w:val="single" w:sz="18" w:space="8" w:color="{left_border}"/></w:pBdr>')
        runs_xml = _docx_math_runs(text, color=color, size_half_pt=size_half_pt, bold=bold, italic=italic)
        if underline:
            runs_xml = runs_xml.replace("<w:rPr>", '<w:rPr><w:u w:val="single"/>')
        body_xml.append(f"<w:p><w:pPr>{''.join(ppr)}</w:pPr>{runs_xml}</w:p>")

    def add_table(headers: list[str], rows: list[list[Any]]) -> None:
        col_w = max(1200, int(9000 / max(1, len(headers))))
        tbl_rows = []
        hdr_cells = "".join(
            f'<w:tc><w:tcPr><w:tcW w:w="{col_w}" w:type="dxa"/><w:shd w:val="clear" w:color="auto" w:fill="1E3A8A"/></w:tcPr>'
            f'<w:p>{_docx_math_runs(h, color="FFFFFF", size_half_pt=20, bold=True)}</w:p></w:tc>'
            for h in headers
        )
        tbl_rows.append(f"<w:tr>{hdr_cells}</w:tr>")
        for r_idx, row in enumerate(rows):
            fill = "F8FAFC" if r_idx % 2 == 1 else "FFFFFF"
            cells = "".join(
                f'<w:tc><w:tcPr><w:tcW w:w="{col_w}" w:type="dxa"/><w:shd w:val="clear" w:color="auto" w:fill="{fill}"/></w:tcPr>'
                f'<w:p>{_docx_math_runs(str(row[i]) if i < len(row) else "", color="0F172A", size_half_pt=20)}</w:p></w:tc>'
                for i in range(len(headers))
            )
            tbl_rows.append(f"<w:tr>{cells}</w:tr>")
        body_xml.append(
            '<w:tbl><w:tblPr><w:tblW w:w="9000" w:type="dxa"/>'
            '<w:tblBorders>'
            '<w:top w:val="single" w:sz="6" w:color="CBD5E1"/><w:bottom w:val="single" w:sz="6" w:color="CBD5E1"/>'
            '<w:left w:val="single" w:sz="6" w:color="CBD5E1"/><w:right w:val="single" w:sz="6" w:color="CBD5E1"/>'
            '<w:insideH w:val="single" w:sz="4" w:color="CBD5E1"/><w:insideV w:val="single" w:sz="4" w:color="CBD5E1"/>'
            '</w:tblBorders></w:tblPr>' + "".join(tbl_rows) + "</w:tbl>"
        )
        add_para("", space_after=80)

    def add_image(png_bytes: bytes, w_px: int, h_px: int) -> None:
        img_idx = len(media_files) + 1
        media_name = f"diag_{img_idx}.png"
        rid = f"rIdImg{img_idx}"
        media_files.append((media_name, png_bytes))
        max_w_emu = 4900000
        max_h_emu = 3200000
        cx = int(max(1, w_px) * 9525)
        cy = int(max(1, h_px) * 9525)
        scale = min(1.0, max_w_emu / cx, max_h_emu / cy)
        cx = max(100000, int(cx * scale))
        cy = max(100000, int(cy * scale))
        body_xml.append(
            f'<w:p><w:pPr><w:jc w:val="center"/><w:spacing w:after="100"/></w:pPr><w:r><w:drawing>'
            f'<wp:inline xmlns:wp="http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing">'
            f'<wp:extent cx="{cx}" cy="{cy}"/><wp:docPr id="{img_idx}" name="Diagram{img_idx}"/>'
            f'<a:graphic xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main">'
            f'<a:graphicData uri="http://schemas.openxmlformats.org/drawingml/2006/picture">'
            f'<pic:pic xmlns:pic="http://schemas.openxmlformats.org/drawingml/2006/picture">'
            f'<pic:nvPicPr><pic:cNvPr id="{img_idx}" name="{media_name}"/><pic:cNvPicPr/></pic:nvPicPr>'
            f'<pic:blipFill><a:blip r:embed="{rid}"/><a:stretch><a:fillRect/></a:stretch></pic:blipFill>'
            f'<pic:spPr><a:xfrm><a:off x="0" y="0"/><a:ext cx="{cx}" cy="{cy}"/></a:xfrm>'
            f'<a:prstGeom prst="rect"><a:avLst/></a:prstGeom></pic:spPr>'
            f'</pic:pic></a:graphicData></a:graphic></wp:inline></w:drawing></w:r></w:p>'
        )

    subject = str(data.get("subject_area") or "").strip()
    if subject:
        add_para(subject.upper(), color="2563EB", size_half_pt=18, bold=True, space_after=40)
    add_para(str(data.get("title") or "AI Document Analysis"), color="0F172A", size_half_pt=36, bold=True, space_after=80)
    if data.get("subtitle"):
        add_para(str(data["subtitle"]), color="475569", size_half_pt=22, italic=True, space_after=160)

    if data.get("notebook_pages"):
        for pg in data["notebook_pages"]:
            for blk in pg.get("blocks") or []:
                bt = str(blk.get("type") or "text").lower()
                if bt == "diagram":
                    dec = _decode_png_data_url(blk.get("image_data_url", ""))
                    if dec:
                        add_image(dec[0], dec[1], dec[2])
                elif bt == "table":
                    headers = [str(h).strip() for h in (blk.get("headers") or [])]
                    if headers:
                        add_table(headers, blk.get("rows") or [])
                else:
                    txt = str(blk.get("text") or "").strip()
                    if not txt:
                        continue
                    if bt == "heading":
                        add_para(txt, color="1E293B", size_half_pt=24, italic=True, space_after=60)
                    elif bt == "label":
                        add_para(txt, color="1D4ED8", size_half_pt=22, italic=True, underline=True, space_after=40)
                    elif bt == "math":
                        add_para(txt, color="1B3668", size_half_pt=21, italic=True, space_after=40)
                    elif bt == "bullet":
                        add_para(txt, color="1B3668", size_half_pt=21, italic=True, indent_left=320, space_after=40)
                    elif bt == "note":
                        add_para(txt, color="475569", size_half_pt=20, italic=True, space_after=60)
                    else:
                        add_para(txt, color="1B3668", size_half_pt=21, italic=True, space_after=60)
    else:
        if data.get("overview"):
            add_para(f"Concept Overview\n{data['overview']}", color="1E293B", size_half_pt=22, shade="EFF6FF", left_border="2563EB", space_after=180)

        for sec in data.get("sections") or []:
            add_para(str(sec.get("heading") or "Section"), color="1E3A8A", size_half_pt=28, bold=True, space_after=80)
            if sec.get("explanation"):
                add_para(str(sec["explanation"]), color="1E293B", size_half_pt=22, space_after=100)
            for kp in sec.get("key_points") or []:
                if str(kp).strip():
                    add_para(f"•  {str(kp).strip()}", color="1E293B", size_half_pt=21, space_after=60)
            for fm in sec.get("formulas") or []:
                if str(fm).strip():
                    add_para(f"Formula / Note:  {str(fm).strip()}", color="0F172A", size_half_pt=21, bold=True, shade="F1F5F9", left_border="0D9488", space_after=100)

        for tbl in data.get("tables") or []:
            headers = [str(h).strip() for h in (tbl.get("headers") or [])]
            if not headers:
                continue
            if tbl.get("title"):
                add_para(str(tbl["title"]), color="1E3A8A", size_half_pt=26, bold=True, space_after=80)
            add_table(headers, tbl.get("rows") or [])

        takeaways = [str(t).strip() for t in (data.get("takeaways") or []) if str(t).strip()]
        if takeaways:
            add_para("Key Takeaways", color="065F46", size_half_pt=26, bold=True, space_after=80)
            for tk in takeaways:
                add_para(f"✓  {tk}", color="064E3B", size_half_pt=21, shade="ECFDF5", left_border="10B981", space_after=60)

    document_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main" '
        'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
        f'<w:body>{"".join(body_xml)}'
        '<w:sectPr><w:pgSz w:w="11906" w:h="16838"/><w:pgMar w:top="1080" w:right="1080" w:bottom="1080" w:left="1080"/></w:sectPr>'
        '</w:body></w:document>'
    )
    png_default = '<Default Extension="png" ContentType="image/png"/>' if media_files else ""
    content_types = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
        f'<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>{png_default}'
        '<Default Extension="xml" ContentType="application/xml"/>'
        '<Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>'
        '<Override PartName="/word/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.styles+xml"/>'
        "</Types>"
    )
    rels_root = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="word/document.xml"/>'
        "</Relationships>"
    )
    img_rels = "".join(
        f'<Relationship Id="rIdImg{idx}" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/image" Target="media/{name}"/>'
        for idx, (name, _bytes) in enumerate(media_files, start=1)
    )
    doc_rels = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        f'<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" Target="styles.xml"/>{img_rels}'
        "</Relationships>"
    )
    styles_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<w:styles xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
        '<w:style w:type="paragraph" w:default="1" w:styleId="Normal">'
        '<w:name w:val="Normal"/><w:rPr><w:rFonts w:ascii="Calibri" w:hAnsi="Calibri" w:cs="Calibri"/></w:rPr>'
        '</w:style></w:styles>'
    )

    with zipfile.ZipFile(out_path, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("[Content_Types].xml", content_types)
        zf.writestr("_rels/.rels", rels_root)
        zf.writestr("word/_rels/document.xml.rels", doc_rels)
        zf.writestr("word/styles.xml", styles_xml)
        zf.writestr("word/document.xml", document_xml.encode("utf-8"))
        for media_name, media_bytes in media_files:
            zf.writestr(f"word/media/{media_name}", media_bytes)
    return out_path


def _add_slide_header(slide, title: str, badge: str = "") -> None:
    bar = slide.shapes.add_shape(MSO_SHAPE.RECTANGLE, Inches(0), Inches(0), Inches(13.333), Inches(1.15))
    bar.fill.solid()
    bar.fill.fore_color.rgb = RGBColor(15, 23, 42)
    bar.line.fill.background()

    accent = slide.shapes.add_shape(MSO_SHAPE.RECTANGLE, Inches(0), Inches(1.12), Inches(13.333), Inches(0.06))
    accent.fill.solid()
    accent.fill.fore_color.rgb = RGBColor(59, 130, 246)
    accent.line.fill.background()

    tb = slide.shapes.add_textbox(Inches(0.55), Inches(0.22), Inches(12.2), Inches(0.8))
    tf = tb.text_frame
    tf.word_wrap = True
    p = tf.paragraphs[0]
    p.text = f"{badge + ' · ' if badge else ''}{title}"
    p.font.size = Pt(24)
    p.font.bold = True
    p.font.color.rgb = RGBColor(248, 250, 252)


def _export_pptx(data: dict[str, Any], out_path: Path) -> Path:
    """Create a polished 16:9 PowerPoint presentation deck from structured AI concepts."""
    prs = Presentation()
    prs.slide_width = Inches(13.333)
    prs.slide_height = Inches(7.5)
    blank = prs.slide_layouts[6]

    # 1. Hero Cover Slide
    cover = prs.slides.add_slide(blank)
    bg = cover.shapes.add_shape(MSO_SHAPE.RECTANGLE, Inches(0), Inches(0), Inches(13.333), Inches(7.5))
    bg.fill.solid()
    bg.fill.fore_color.rgb = RGBColor(11, 18, 34)
    bg.line.fill.background()

    stripe = cover.shapes.add_shape(MSO_SHAPE.RECTANGLE, Inches(0.75), Inches(1.75), Inches(0.14), Inches(3.8))
    stripe.fill.solid()
    stripe.fill.fore_color.rgb = RGBColor(59, 130, 246)
    stripe.line.fill.background()

    tb = cover.shapes.add_textbox(Inches(1.15), Inches(1.7), Inches(11.3), Inches(4.5))
    tf = tb.text_frame
    tf.word_wrap = True
    if data.get("subject_area"):
        p_sub = tf.paragraphs[0]
        p_sub.text = str(data["subject_area"]).upper()
        p_sub.font.size = Pt(14)
        p_sub.font.bold = True
        p_sub.font.color.rgb = RGBColor(96, 165, 250)
        p_title = tf.add_paragraph()
    else:
        p_title = tf.paragraphs[0]
    p_title.text = str(data.get("title") or "AI Concept Presentation")
    p_title.font.size = Pt(38)
    p_title.font.bold = True
    p_title.font.color.rgb = RGBColor(248, 250, 252)
    p_title.space_before = Pt(8)

    if data.get("subtitle"):
        p2 = tf.add_paragraph()
        p2.text = str(data["subtitle"])
        p2.font.size = Pt(18)
        p2.font.color.rgb = RGBColor(203, 213, 225)
        p2.space_before = Pt(14)

    # 2. Concept Overview Slide
    if data.get("overview"):
        s = prs.slides.add_slide(blank)
        _add_slide_header(s, "Concept Overview", badge="OVERVIEW")
        box = s.shapes.add_textbox(Inches(0.65), Inches(1.55), Inches(12.0), Inches(5.4))
        tf2 = box.text_frame
        tf2.word_wrap = True
        p = tf2.paragraphs[0]
        p.text = str(data["overview"])
        p.font.size = Pt(20)
        p.font.color.rgb = RGBColor(15, 23, 42)

    # 2b. Notebook Page Slides (when Digital Notebook pages + diagrams are present)
    if data.get("notebook_pages"):
        for pg in data["notebook_pages"]:
            pno = pg.get("page", "")
            blks = pg.get("blocks") or []
            heading = next((b.get("text") for b in blks if b.get("type") == "heading" and b.get("text")), f"Notes — Page {pno}")
            diags = [dec for b in blks if b.get("type") == "diagram" for dec in [_decode_png_data_url(b.get("image_data_url", ""))] if dec]
            s = prs.slides.add_slide(blank)
            _add_slide_header(s, str(heading)[:90], badge=f"PAGE {pno}")
            txt_w = Inches(7.3) if diags else Inches(12.0)
            box = s.shapes.add_textbox(Inches(0.55), Inches(1.38), txt_w, Inches(5.7))
            tf2 = box.text_frame
            tf2.word_wrap = True
            first = True
            for b in blks:
                bt = b.get("type")
                if bt in ("heading", "diagram", "table"):
                    continue
                txt = _normalize_math_unicode(b.get("text") or "").strip()
                if not txt:
                    continue
                p = tf2.paragraphs[0] if first else tf2.add_paragraph()
                first = False
                p.text = f"• {txt}" if bt == "bullet" else txt
                p.font.size = Pt(13)
                p.font.bold = bt == "label"
                p.font.color.rgb = RGBColor(29, 78, 216) if bt == "label" else RGBColor(27, 54, 104)
                p.space_after = Pt(4)
            if diags:
                png_bytes, dw, dh = diags[0]
                max_w_in, max_h_in = 4.9, 5.2
                scale = min(max_w_in / max(1, dw / 96.0), max_h_in / max(1, dh / 96.0))
                w_in = max(1.2, (dw / 96.0) * scale)
                s.shapes.add_picture(io.BytesIO(png_bytes), Inches(8.0), Inches(1.45), width=Inches(w_in))
        prs.save(str(out_path))
        return out_path

    # 3. Section Slides (cleanly paginated so bullets never clip)
    for sec in data.get("sections") or []:
        heading = str(sec.get("heading") or "Concept")
        exp = str(sec.get("explanation") or "").strip()
        kps = [str(k).strip() for k in (sec.get("key_points") or []) if str(k).strip()]
        fms = [str(f).strip() for f in (sec.get("formulas") or []) if str(f).strip()]

        s = prs.slides.add_slide(blank)
        _add_slide_header(s, heading)
        body = s.shapes.add_textbox(Inches(0.65), Inches(1.42), Inches(12.0), Inches(5.6))
        btf = body.text_frame
        btf.word_wrap = True
        first = True
        if exp:
            p = btf.paragraphs[0]
            first = False
            p.text = exp[:750]
            p.font.size = Pt(16)
            p.font.color.rgb = RGBColor(30, 41, 59)
            p.space_after = Pt(10)
        for kp in kps[:7]:
            p = btf.paragraphs[0] if first else btf.add_paragraph()
            first = False
            p.text = f"•  {kp}"
            p.font.size = Pt(15)
            p.font.color.rgb = RGBColor(15, 23, 42)
            p.space_after = Pt(6)
        for fm in fms[:3]:
            p = btf.paragraphs[0] if first else btf.add_paragraph()
            first = False
            p.text = f"Formula: {fm}"
            p.font.size = Pt(15)
            p.font.bold = True
            p.font.color.rgb = RGBColor(15, 118, 110)
            p.space_before = Pt(8)

    # 4. Tables Slides
    for tbl in data.get("tables") or []:
        headers = [str(h).strip() for h in (tbl.get("headers") or [])]
        rows = (tbl.get("rows") or [])[:10]
        if not headers:
            continue
        s = prs.slides.add_slide(blank)
        _add_slide_header(s, str(tbl.get("title") or "Structured Table"), badge="DATA")
        tshape = s.shapes.add_table(len(rows) + 1, len(headers), Inches(0.55), Inches(1.5), Inches(12.2), Inches(5.3)).table
        for c_idx, h in enumerate(headers):
            cell = tshape.cell(0, c_idx)
            cell.fill.solid()
            cell.fill.fore_color.rgb = RGBColor(30, 58, 138)
            cell.text = h
            for p in cell.text_frame.paragraphs:
                p.font.bold = True
                p.font.size = Pt(12)
                p.font.color.rgb = RGBColor(255, 255, 255)
        for r_idx, row in enumerate(rows):
            for c_idx in range(len(headers)):
                cell = tshape.cell(r_idx + 1, c_idx)
                cell.text = str(row[c_idx]) if c_idx < len(row) else ""
                for p in cell.text_frame.paragraphs:
                    p.font.size = Pt(11)
                    p.font.color.rgb = RGBColor(15, 23, 42)

    # 5. Takeaways Slide
    takeaways = [str(t).strip() for t in (data.get("takeaways") or []) if str(t).strip()]
    if takeaways:
        s = prs.slides.add_slide(blank)
        _add_slide_header(s, "Key Takeaways", badge="SUMMARY")
        box = s.shapes.add_textbox(Inches(0.65), Inches(1.5), Inches(12.0), Inches(5.5))
        ttf = box.text_frame
        ttf.word_wrap = True
        for i, tk in enumerate(takeaways[:8]):
            p = ttf.paragraphs[0] if i == 0 else ttf.add_paragraph()
            p.text = f"✓  {tk}"
            p.font.size = Pt(17)
            p.font.color.rgb = RGBColor(6, 78, 59)
            p.space_after = Pt(8)

    prs.save(str(out_path))
    return out_path


def _export_xlsx(data: dict[str, Any], out_path: Path) -> Path:
    """Create a clean structured Excel workbook (.xlsx) from AI concept data / tables / questions."""
    wb = xlsxwriter.Workbook(str(out_path))
    hdr_fmt = wb.add_format({"bold": True, "bg_color": "#1E3A8A", "font_color": "#FFFFFF", "border": 1, "text_wrap": True})
    wrap_fmt = wb.add_format({"border": 1, "text_wrap": True, "valign": "top"})
    title_fmt = wb.add_format({"bold": True, "font_size": 14, "font_color": "#0F172A"})

    ws = wb.add_worksheet("Concept_Summary")
    ws.set_column(0, 0, 28)
    ws.set_column(1, 1, 56)
    ws.set_column(2, 2, 42)
    ws.write(0, 0, str(data.get("title") or "AI Concept Analysis"), title_fmt)
    ws.write(1, 0, "Overview", hdr_fmt)
    ws.write(1, 1, str(data.get("overview") or ""), wrap_fmt)

    row_i = 3
    ws.write(row_i, 0, "Section / Topic", hdr_fmt)
    ws.write(row_i, 1, "Explanation & Formulas", hdr_fmt)
    ws.write(row_i, 2, "Key Points", hdr_fmt)
    row_i += 1
    for sec in data.get("sections") or []:
        fms = "\n".join(str(f) for f in (sec.get("formulas") or []))
        exp = str(sec.get("explanation") or "") + (f"\nFormulas:\n{fms}" if fms else "")
        kps = "\n".join(f"- {k}" for k in (sec.get("key_points") or []))
        ws.write(row_i, 0, str(sec.get("heading") or ""), wrap_fmt)
        ws.write(row_i, 1, exp.strip(), wrap_fmt)
        ws.write(row_i, 2, kps, wrap_fmt)
        row_i += 1

    for t_idx, tbl in enumerate(data.get("tables") or [], start=1):
        headers = [str(h).strip() for h in (tbl.get("headers") or [])]
        rows = tbl.get("rows") or []
        if not headers:
            continue
        sheet_name = f"Table_{t_idx}"[:31]
        tws = wb.add_worksheet(sheet_name)
        for c_idx, h in enumerate(headers):
            tws.set_column(c_idx, c_idx, 26)
            tws.write(0, c_idx, h, hdr_fmt)
        for r_idx, r in enumerate(rows, start=1):
            for c_idx in range(len(headers)):
                tws.write(r_idx, c_idx, str(r[c_idx]) if c_idx < len(r) else "", wrap_fmt)

    wb.close()
    return out_path


def _normalize_and_validate_export_data(data: dict[str, Any]) -> dict[str, Any]:
    """Ensure export data is non-empty and recover fallback sections from raw text if structured arrays are empty."""
    if not isinstance(data, dict):
        raise ValueError("Missing structured analysis data to export.")

    has_nb = any(isinstance(pg, dict) and bool(pg.get("blocks")) for pg in (data.get("notebook_pages") or []))
    has_secs = any(
        isinstance(s, dict)
        and (str(s.get("heading") or "").strip() or str(s.get("explanation") or "").strip() or s.get("key_points") or s.get("formulas"))
        for s in (data.get("sections") or [])
    )
    has_tables = any(isinstance(t, dict) and bool(t.get("headers")) for t in (data.get("tables") or []))
    has_takeaways = any(str(t).strip() for t in (data.get("takeaways") or []))
    has_overview = bool(str(data.get("overview") or "").strip())

    if has_nb or has_secs or has_tables or has_takeaways or has_overview:
        return data

    raw = str(data.get("extracted_raw_text") or "").strip()
    if raw:
        chunks = re.split(r"(?:^|\n)###\s+(Page\s+\d+[^\n]*)\n", raw)
        recovered: list[dict[str, Any]] = []
        if len(chunks) >= 3:
            for idx in range(1, len(chunks) - 1, 2):
                body = chunks[idx + 1].strip()
                if body:
                    recovered.append({"heading": chunks[idx].strip(), "explanation": body, "key_points": [], "formulas": []})
        if not recovered:
            for start in range(0, len(raw), 2400):
                part = raw[start : start + 2400].strip()
                if part:
                    recovered.append({"heading": f"Page Section {len(recovered) + 1}", "explanation": part, "key_points": [], "formulas": []})
        if recovered:
            return {
                **data,
                "title": str(data.get("title") or "").strip() or "Transcribed Document",
                "sections": recovered,
            }

    raise ValueError("AI returned empty analysis content — nothing to export. Please try analyzing again.")


def export_structured_document(data: dict[str, Any], fmt: str, out_path: Path) -> tuple[Path, dict[str, str]]:
    """Export structured AI concept JSON into requested format and return (path, extra_headers)."""
    clean_fmt = (fmt or "pdf").strip().lower().lstrip(".")
    if clean_fmt not in SUPPORTED_AI_EXPORT_FORMATS:
        raise ValueError(f"Unsupported AI export format '{fmt}'.")

    data = _normalize_and_validate_export_data(data)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    if clean_fmt == "pdf":
        return _export_pdf(data, out_path), {}
    if clean_fmt == "pdfa":
        tmp_pdf = out_path.parent / f"_{out_path.stem}_pre_pdfa.pdf"
        _export_pdf(data, tmp_pdf)
        info = convert_to_pdfa(tmp_pdf, out_path, level="2b")
        return out_path, {
            "X-Engine": str(info.get("engine", "")),
            "X-Conformance": str(info.get("conformance", "")),
            "Access-Control-Expose-Headers": "X-Engine, X-Conformance",
        }
    if clean_fmt == "docx":
        return _export_docx(data, out_path), {}
    if clean_fmt == "pptx":
        return _export_pptx(data, out_path), {}
    if clean_fmt == "xlsx":
        return _export_xlsx(data, out_path), {}

    md = format_analysis_markdown(data)
    out_path.write_text(md, encoding="utf-8")
    return out_path, {}
