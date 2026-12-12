"""Visual PDF editing, native annotations, page numbering, cropping, irreversible redaction, watermarks, and forms."""

from __future__ import annotations

import base64
import io
import re
from pathlib import Path
from typing import Any

import pymupdf
from PIL import Image, ImageDraw, ImageFont


def _hex_to_rgb01(hex_color: str | None, default: tuple[float, float, float] = (0.0, 0.0, 0.0)) -> tuple[float, float, float]:
    if not hex_color:
        return default
    h = hex_color.strip().lstrip("#")
    if len(h) == 3:
        h = "".join(c * 2 for c in h)
    if len(h) != 6:
        return default
    try:
        return (int(h[0:2], 16) / 255.0, int(h[2:4], 16) / 255.0, int(h[4:6], 16) / 255.0)
    except ValueError:
        return default


def _decode_data_url(data_url: str) -> bytes:
    if "," in data_url:
        _, b64 = data_url.split(",", 1)
    else:
        b64 = data_url
    return base64.b64decode(b64)


def _norm_rect_to_pdf(page: pymupdf.Page, bbox_norm: list[float]) -> pymupdf.Rect:
    w = float(page.rect.width)
    h = float(page.rect.height)
    x0, y0, x1, y1 = [float(v) for v in bbox_norm]
    return pymupdf.Rect(min(x0, x1) * w, min(y0, y1) * h, max(x0, x1) * w, max(y0, y1) * h)


def apply_visual_edits(pdf_path: Path, out_path: Path, operations: list[dict[str, Any]]) -> Path:
    """Apply normalized page edits (text boxes, whiteout replacements, shapes, overlay images)."""
    with pymupdf.open(pdf_path) as doc:
        for op in operations:
            pno = int(op.get("page_number", 1))
            if pno < 1 or pno > len(doc):
                continue
            page = doc[pno - 1]
            pw = float(page.rect.width)
            ph = float(page.rect.height)
            kind = op.get("type", "text")
            color = _hex_to_rgb01(op.get("color"), (0.06, 0.09, 0.16))

            if kind in ("text", "replace_text"):
                rect = _norm_rect_to_pdf(page, op["bbox_norm"])
                if kind == "replace_text" or op.get("bg_color"):
                    bg = _hex_to_rgb01(op.get("bg_color"), (1.0, 1.0, 1.0))
                    if kind == "replace_text":
                        page.add_redact_annot(rect, fill=bg)
                        page.apply_redactions()
                    else:
                        page.draw_rect(rect, color=bg, fill=bg)
                text = str(op.get("text", ""))
                fontsize = float(op.get("font_size", 12))
                page.insert_textbox(rect, text, fontsize=fontsize, color=color, fontname="helv")

            elif kind == "image" and op.get("data_url"):
                rect = _norm_rect_to_pdf(page, op["bbox_norm"])
                img_bytes = _decode_data_url(op["data_url"])
                page.insert_image(rect, stream=img_bytes)

            elif kind in ("rect", "circle"):
                rect = _norm_rect_to_pdf(page, op["bbox_norm"])
                stroke_w = float(op.get("stroke_width", 2))
                fill_c = _hex_to_rgb01(op["fill_color"]) if op.get("fill_color") else None
                if kind == "rect":
                    page.draw_rect(rect, color=color, fill=fill_c, width=stroke_w)
                else:
                    page.draw_oval(rect, color=color, fill=fill_c, width=stroke_w)

            elif kind == "line":
                x0, y0, x1, y1 = [float(v) for v in op["points_norm"]]
                page.draw_line(
                    pymupdf.Point(x0 * pw, y0 * ph),
                    pymupdf.Point(x1 * pw, y1 * ph),
                    color=color,
                    width=float(op.get("stroke_width", 2)),
                )

        doc.save(out_path, garbage=3, deflate=True)
    return out_path


def apply_annotations(
    pdf_path: Path,
    out_path: Path,
    annotations: list[dict[str, Any]],
    flatten: bool = False,
) -> Path:
    """Insert native PDF annotations (highlight, ink, sticky note, callout, shapes)."""
    with pymupdf.open(pdf_path) as doc:
        for ann in annotations:
            pno = int(ann.get("page_number", 1))
            if pno < 1 or pno > len(doc):
                continue
            page = doc[pno - 1]
            pw = float(page.rect.width)
            ph = float(page.rect.height)
            kind = ann.get("type", "highlight")
            color = _hex_to_rgb01(ann.get("color"), (0.98, 0.8, 0.08))
            opacity = float(ann.get("opacity", 0.45 if kind == "highlight" else 1.0))

            if kind == "highlight":
                rect = _norm_rect_to_pdf(page, ann["bbox_norm"])
                a = page.add_highlight_annot(rect)
                a.set_colors(stroke=color)
                a.set_opacity(opacity)
                a.update()
            elif kind == "underline":
                rect = _norm_rect_to_pdf(page, ann["bbox_norm"])
                a = page.add_underline_annot(rect)
                a.set_colors(stroke=color)
                a.update()
            elif kind == "strikeout":
                rect = _norm_rect_to_pdf(page, ann["bbox_norm"])
                a = page.add_strikeout_annot(rect)
                a.set_colors(stroke=color)
                a.update()
            elif kind == "note":
                x, y = [float(v) for v in ann.get("point_norm", [0.1, 0.1])]
                a = page.add_text_annot(pymupdf.Point(x * pw, y * ph), str(ann.get("text", "Note")))
                a.set_colors(stroke=color)
                a.update()
            elif kind == "freetext":
                rect = _norm_rect_to_pdf(page, ann["bbox_norm"])
                a = page.add_freetext_annot(
                    rect,
                    str(ann.get("text", "")),
                    fontsize=float(ann.get("font_size", 11)),
                    text_color=color,
                    fill_color=(1.0, 0.99, 0.9),
                )
                a.update()
            elif kind == "ink":
                strokes = [
                    [pymupdf.Point(float(pt[0]) * pw, float(pt[1]) * ph) for pt in stroke]
                    for stroke in ann.get("strokes_norm", [])
                    if len(stroke) >= 2
                ]
                if strokes:
                    a = page.add_ink_annot(strokes)
                    a.set_colors(stroke=color)
                    a.set_border(width=float(ann.get("stroke_width", 2.5)))
                    a.set_opacity(opacity)
                    a.update()
            elif kind in ("square", "circle"):
                rect = _norm_rect_to_pdf(page, ann["bbox_norm"])
                a = page.add_rect_annot(rect) if kind == "square" else page.add_circle_annot(rect)
                a.set_colors(stroke=color)
                a.set_border(width=float(ann.get("stroke_width", 2)))
                a.update()

        if flatten:
            doc.bake(annots=True, widgets=False)
        doc.save(out_path, garbage=3, deflate=True)
    return out_path


def _to_roman(num: int) -> str:
    vals = [
        (1000, "M"), (900, "CM"), (500, "D"), (400, "CD"),
        (100, "C"), (90, "XC"), (50, "L"), (40, "XL"),
        (10, "X"), (9, "IX"), (5, "V"), (4, "IV"), (1, "I"),
    ]
    out = []
    n = max(1, num)
    for v, sym in vals:
        while n >= v:
            out.append(sym)
            n -= v
    return "".join(out)


def number_pages(
    pdf_path: Path,
    out_path: Path,
    *,
    position: str = "bottom-center",
    pattern: str = "{n} / {total}",
    start_number: int = 1,
    skip_first: bool = False,
    font_size: float = 10.0,
    color_hex: str = "#334155",
    margin_pt: float = 24.0,
    bates_prefix: str = "",
) -> Path:
    """Stamp dynamic page numbers or Bates stamps onto PDF pages."""
    color = _hex_to_rgb01(color_hex, (0.2, 0.25, 0.33))
    with pymupdf.open(pdf_path) as doc:
        total = len(doc)
        for idx, page in enumerate(doc):
            if skip_first and idx == 0:
                continue
            n = start_number + idx - (1 if skip_first else 0)
            roman = _to_roman(n)
            bates = f"{bates_prefix}{n:04d}" if bates_prefix else f"{n:04d}"
            label = (
                pattern.replace("{n}", str(n))
                .replace("{total}", str(total - (1 if skip_first else 0)))
                .replace("{roman}", roman.lower())
                .replace("{ROMAN}", roman)
                .replace("{bates}", bates)
            )
            w = float(page.rect.width)
            h = float(page.rect.height)
            text_w = pymupdf.get_text_length(label, fontname="helv", fontsize=font_size)

            if "left" in position:
                x = margin_pt
            elif "right" in position:
                x = max(margin_pt, w - margin_pt - text_w)
            else:
                x = max(0.0, (w - text_w) / 2.0)

            y = (margin_pt + font_size) if "top" in position else (h - margin_pt)
            page.insert_text(pymupdf.Point(x, y), label, fontsize=font_size, fontname="helv", color=color)

        doc.save(out_path, garbage=3, deflate=True)
    return out_path


def crop_pdf(
    pdf_path: Path,
    out_path: Path,
    crop_norm: list[float],
    apply_to: str = "all",
    pages_spec: str | None = None,
) -> Path:
    """Apply normalized crop box [x0, y0, x1, y1] across all, odd, even, or custom pages."""
    from .organize import parse_page_ranges

    x0, y0, x1, y1 = [max(0.0, min(1.0, float(v))) for v in crop_norm]
    if abs(x1 - x0) < 0.02 or abs(y1 - y0) < 0.02:
        raise ValueError("Crop region is too small.")

    with pymupdf.open(pdf_path) as doc:
        total = len(doc)
        if apply_to == "odd":
            targets = [i for i in range(total) if (i + 1) % 2 == 1]
        elif apply_to == "even":
            targets = [i for i in range(total) if (i + 1) % 2 == 0]
        elif apply_to == "custom" and pages_spec:
            targets = parse_page_ranges(pages_spec, total)
        else:
            targets = list(range(total))

        for idx in targets:
            page = doc[idx]
            mb = page.mediabox
            rect = pymupdf.Rect(
                mb.x0 + min(x0, x1) * mb.width,
                mb.y0 + min(y0, y1) * mb.height,
                mb.x0 + max(x0, x1) * mb.width,
                mb.y0 + max(y0, y1) * mb.height,
            )
            page.set_cropbox(rect)

        doc.save(out_path, garbage=3, deflate=True)
    return out_path


def redact_pdf(
    pdf_path: Path,
    out_path: Path,
    boxes: list[dict[str, Any]] | None = None,
    keywords: list[str] | None = None,
    regex_patterns: list[str] | None = None,
    fill_color_hex: str = "#000000",
    scrub_metadata: bool = True,
) -> dict[str, Any]:
    """Irreversibly redact text, images, and metadata within selected boxes or matching patterns."""
    fill = _hex_to_rgb01(fill_color_hex, (0.0, 0.0, 0.0))
    boxes = boxes or []
    keywords = [k.strip() for k in (keywords or []) if k and k.strip()]
    compiled_res = [re.compile(pat) for pat in (regex_patterns or []) if pat and pat.strip()]

    redaction_count = 0
    with pymupdf.open(pdf_path) as doc:
        for b in boxes:
            pno = int(b.get("page_number", 1))
            if 1 <= pno <= len(doc):
                page = doc[pno - 1]
                rect = _norm_rect_to_pdf(page, b["bbox_norm"])
                page.add_redact_annot(rect, fill=fill)
                redaction_count += 1

        if keywords or compiled_res:
            for page in doc:
                for kw in keywords:
                    for r in page.search_for(kw):
                        page.add_redact_annot(r, fill=fill)
                        redaction_count += 1
                if compiled_res:
                    words = page.get_text("words")
                    page_text = page.get_text("text")
                    for regex in compiled_res:
                        for match in regex.finditer(page_text):
                            token = match.group(0).strip()
                            if token:
                                for r in page.search_for(token):
                                    page.add_redact_annot(r, fill=fill)
                                    redaction_count += 1
                    _ = words

        for page in doc:
            page.apply_redactions(images=pymupdf.PDF_REDACT_IMAGE_PIXELS)

        if scrub_metadata:
            try:
                doc.scrub(
                    attached_files=False,
                    clean_pages=False,
                    embedded_files=False,
                    hidden_text=True,
                    javascript=True,
                    metadata=True,
                    redactions=False,
                    remove_links=False,
                    reset_fields=False,
                    reset_responses=False,
                    thumbnails=True,
                    xml_metadata=True,
                )
            except Exception:
                doc.set_metadata({})

        doc.save(out_path, garbage=4, deflate=True, clean=True)
    return {"redaction_count": redaction_count}


def _render_text_watermark_png(
    text: str,
    font_size: int,
    color_hex: str,
    opacity: float,
    angle: float,
    tile: bool,
    width_px: int,
    height_px: int,
) -> bytes:
    r, g, b = [int(c * 255) for c in _hex_to_rgb01(color_hex, (0.4, 0.45, 0.55))]
    alpha = max(12, min(255, int(opacity * 255)))
    layer = Image.new("RGBA", (width_px, height_px), (255, 255, 255, 0))

    try:
        font = ImageFont.truetype("arial.ttf", max(14, font_size * 2))
    except Exception:
        font = ImageFont.load_default()

    # Render single rotated text stamp first
    probe = ImageDraw.Draw(layer)
    bbox = probe.textbbox((0, 0), text, font=font)
    tw = max(40, bbox[2] - bbox[0] + 24)
    th = max(24, bbox[3] - bbox[1] + 24)
    stamp = Image.new("RGBA", (tw, th), (255, 255, 255, 0))
    sdraw = ImageDraw.Draw(stamp)
    sdraw.text((12, 12), text, fill=(r, g, b, alpha), font=font)
    rotated = stamp.rotate(angle, expand=True, resample=Image.Resampling.BICUBIC)

    if tile:
        step_x = max(120, rotated.width + 80)
        step_y = max(100, rotated.height + 80)
        for y in range(20, height_px, step_y):
            for x in range(20, width_px, step_x):
                layer.alpha_composite(rotated, (x, y))
    else:
        cx = max(0, (width_px - rotated.width) // 2)
        cy = max(0, (height_px - rotated.height) // 2)
        layer.alpha_composite(rotated, (cx, cy))

    buf = io.BytesIO()
    layer.save(buf, format="PNG")
    return buf.getvalue()


def watermark_pdf(
    pdf_path: Path,
    out_path: Path,
    *,
    text: str | None = None,
    image_path: Path | None = None,
    opacity: float = 0.25,
    angle: float = 45.0,
    font_size: int = 40,
    color_hex: str = "#64748b",
    tile: bool = False,
    overlay: bool = True,
) -> Path:
    """Apply semi-transparent text or logo watermark across all pages."""
    if not text and not image_path:
        raise ValueError("Provide watermark text or a watermark image.")

    opacity = max(0.05, min(1.0, float(opacity)))
    with pymupdf.open(pdf_path) as doc:
        for page in doc:
            rect = page.rect
            pw = max(200, int(rect.width * 1.5))
            ph = max(200, int(rect.height * 1.5))
            if image_path:
                with Image.open(image_path) as raw:
                    im = raw.convert("RGBA")
                    r, g, b, a = im.split()
                    a = a.point(lambda px: int(px * opacity))
                    im = Image.merge("RGBA", (r, g, b, a))
                    max_dim = int(min(pw, ph) * 0.45)
                    im.thumbnail((max_dim, max_dim))
                    if angle % 360 != 0:
                        im = im.rotate(angle, expand=True, resample=Image.Resampling.BICUBIC)
                    layer = Image.new("RGBA", (pw, ph), (255, 255, 255, 0))
                    if tile:
                        for y in range(20, ph, im.height + 80):
                            for x in range(20, pw, im.width + 80):
                                layer.alpha_composite(im, (x, y))
                    else:
                        layer.alpha_composite(im, ((pw - im.width) // 2, (ph - im.height) // 2))
                    buf = io.BytesIO()
                    layer.save(buf, format="PNG")
                    wm_bytes = buf.getvalue()
            else:
                wm_bytes = _render_text_watermark_png(
                    text=str(text),
                    font_size=int(font_size),
                    color_hex=color_hex,
                    opacity=opacity,
                    angle=angle,
                    tile=tile,
                    width_px=pw,
                    height_px=ph,
                )
            page.insert_image(rect, stream=wm_bytes, overlay=overlay)

        doc.save(out_path, garbage=3, deflate=True)
    return out_path


def fill_pdf_forms(
    pdf_path: Path,
    out_path: Path,
    field_values: dict[str, Any] | None = None,
    flat_entries: list[dict[str, Any]] | None = None,
    flatten: bool = False,
) -> Path:
    """Fill interactive AcroForm fields and/or flat form entries, with optional flattening."""
    field_values = field_values or {}
    flat_entries = flat_entries or []

    with pymupdf.open(pdf_path) as doc:
        if field_values:
            for page in doc:
                for widget in page.widgets() or []:
                    fname = widget.field_name
                    if fname in field_values:
                        val = field_values[fname]
                        if widget.field_type == pymupdf.PDF_WIDGET_TYPE_CHECKBOX:
                            widget.field_value = bool(val)
                        else:
                            widget.field_value = str(val)
                        widget.update()

        for entry in flat_entries:
            pno = int(entry.get("page_number", 1))
            if 1 <= pno <= len(doc):
                page = doc[pno - 1]
                rect = _norm_rect_to_pdf(page, entry["bbox_norm"])
                txt = "✓" if entry.get("is_check") else str(entry.get("text", ""))
                page.insert_textbox(
                    rect,
                    txt,
                    fontsize=float(entry.get("font_size", 11)),
                    fontname="helv",
                    color=_hex_to_rgb01(entry.get("color"), (0.06, 0.09, 0.16)),
                )

        if flatten:
            doc.bake(annots=False, widgets=True)
        doc.save(out_path, garbage=3, deflate=True)
    return out_path
