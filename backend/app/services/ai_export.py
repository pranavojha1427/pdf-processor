"""Multi-format document exporter turning structured AI concepts into PDF, PDF/A, Word, PowerPoint, Excel, or Markdown."""

from __future__ import annotations

import zipfile
from html import escape as html_escape
from pathlib import Path
from typing import Any
from xml.sax.saxutils import escape as xml_escape

import pymupdf
import xlsxwriter
from pptx import Presentation
from pptx.dml.color import RGBColor
from pptx.enum.shapes import MSO_SHAPE
from pptx.util import Inches, Pt

from .optimize_ocr import convert_to_pdfa

SUPPORTED_AI_EXPORT_FORMATS = {"pdf", "pdfa", "docx", "pptx", "xlsx", "md", "txt"}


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


def _export_pdf(data: dict[str, Any], out_path: Path) -> Path:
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


def _export_docx(data: dict[str, Any], out_path: Path) -> Path:
    """Create a rich styled editable Word (.docx) document directly via OOXML."""
    body_xml: list[str] = []

    def add_para(text: str, *, style: str = "Normal", color: str = "0F172A", size_half_pt: int = 22, bold: bool = False, italic: bool = False, shade: str | None = None, left_border: str | None = None, space_after: int = 120) -> None:
        ppr = [f'<w:pStyle w:val="{style}"/>', f'<w:spacing w:after="{space_after}" w:line="276" w:lineRule="auto"/>']
        if shade:
            ppr.append(f'<w:shd w:val="clear" w:color="auto" w:fill="{shade}"/>')
        if left_border:
            ppr.append(f'<w:pBdr><w:left w:val="single" w:sz="18" w:space="8" w:color="{left_border}"/></w:pBdr>')
        rpr = [f'<w:color w:val="{color}"/>', f'<w:sz w:val="{size_half_pt}"/>', f'<w:szCs w:val="{size_half_pt}"/>']
        if bold:
            rpr.append("<w:b/>")
        if italic:
            rpr.append("<w:i/>")
        lines = str(text or "").split("\n")
        runs = []
        for idx, line in enumerate(lines):
            if idx > 0:
                runs.append("<w:r><w:br/></w:r>")
            runs.append(f"<w:r><w:rPr>{''.join(rpr)}</w:rPr><w:t xml:space=\"preserve\">{xml_escape(line)}</w:t></w:r>")
        body_xml.append(f"<w:p><w:pPr>{''.join(ppr)}</w:pPr>{''.join(runs)}</w:p>")

    subject = str(data.get("subject_area") or "").strip()
    if subject:
        add_para(subject.upper(), color="2563EB", size_half_pt=18, bold=True, space_after=40)
    add_para(str(data.get("title") or "AI Document Analysis"), color="0F172A", size_half_pt=40, bold=True, space_after=80)
    if data.get("subtitle"):
        add_para(str(data["subtitle"]), color="475569", size_half_pt=24, italic=True, space_after=180)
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
        rows = tbl.get("rows") or []
        if not headers:
            continue
        if tbl.get("title"):
            add_para(str(tbl["title"]), color="1E3A8A", size_half_pt=26, bold=True, space_after=80)
        col_w = max(1200, int(9000 / max(1, len(headers))))
        tbl_rows = []
        hdr_cells = "".join(
            f'<w:tc><w:tcPr><w:tcW w:w="{col_w}" w:type="dxa"/><w:shd w:val="clear" w:color="auto" w:fill="1E3A8A"/></w:tcPr>'
            f'<w:p><w:r><w:rPr><w:b/><w:color w:val="FFFFFF"/><w:sz w:val="20"/></w:rPr>'
            f'<w:t xml:space="preserve">{xml_escape(h)}</w:t></w:r></w:p></w:tc>'
            for h in headers
        )
        tbl_rows.append(f"<w:tr>{hdr_cells}</w:tr>")
        for r_idx, row in enumerate(rows):
            fill = "F8FAFC" if r_idx % 2 == 1 else "FFFFFF"
            cells = "".join(
                f'<w:tc><w:tcPr><w:tcW w:w="{col_w}" w:type="dxa"/><w:shd w:val="clear" w:color="auto" w:fill="{fill}"/></w:tcPr>'
                f'<w:p><w:r><w:rPr><w:color w:val="0F172A"/><w:sz w:val="20"/></w:rPr>'
                f'<w:t xml:space="preserve">{xml_escape(str(row[i])) if i < len(row) else ""}</w:t></w:r></w:p></w:tc>'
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
        add_para("", space_after=100)

    takeaways = [str(t).strip() for t in (data.get("takeaways") or []) if str(t).strip()]
    if takeaways:
        add_para("Key Takeaways", color="065F46", size_half_pt=26, bold=True, space_after=80)
        for tk in takeaways:
            add_para(f"✓  {tk}", color="064E3B", size_half_pt=21, shade="ECFDF5", left_border="10B981", space_after=60)

    document_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
        f'<w:body>{"".join(body_xml)}'
        '<w:sectPr><w:pgSz w:w="11906" w:h="16838"/><w:pgMar w:top="1080" w:right="1080" w:bottom="1080" w:left="1080"/></w:sectPr>'
        '</w:body></w:document>'
    )
    content_types = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
        '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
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
    doc_rels = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" Target="styles.xml"/>'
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


def export_structured_document(data: dict[str, Any], fmt: str, out_path: Path) -> tuple[Path, dict[str, str]]:
    """Export structured AI concept JSON into requested format and return (path, extra_headers)."""
    clean_fmt = (fmt or "pdf").strip().lower().lstrip(".")
    if clean_fmt not in SUPPORTED_AI_EXPORT_FORMATS:
        raise ValueError(f"Unsupported AI export format '{fmt}'.")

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
