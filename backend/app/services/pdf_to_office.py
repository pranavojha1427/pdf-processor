"""High-fidelity PDF -> Word (.docx), PowerPoint (.pptx), and Excel (.xlsx) converters."""

from __future__ import annotations

import hashlib
import io
import math
import os
import re
import shutil
import uuid
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from xml.sax.saxutils import escape as xml_escape

import lxml.etree as ET
import pymupdf
import xlsxwriter
from PIL import Image, ImageEnhance, ImageOps
from pptx import Presentation
from pptx.dml.color import RGBColor
from pptx.enum.text import MSO_ANCHOR, PP_ALIGN
from pptx.oxml.ns import qn
from pptx.util import Inches, Pt

from ..core.capabilities import detect_tesseract, detect_win_ocr_languages, has_module
from .optimize_ocr import ocr_pdf

_RAWDICT_TEXT_ONLY_FLAGS = pymupdf.TEXTFLAGS_RAWDICT & ~pymupdf.TEXT_PRESERVE_IMAGES


# ---------------------------------------------------------------------------
# Data structures & font / color normalization helpers
# ---------------------------------------------------------------------------

@dataclass
class TextRun:
    text: str
    x0: float
    y0: float
    x1: float
    y1: float
    origin_y: float
    size: float
    font: str
    bold: bool = False
    italic: bool = False
    underline: bool = False
    color: str = "000000"  # 6-hex uppercase without '#'
    script: str = ""       # "", "superscript", "subscript"


@dataclass
class TextLine:
    runs: list[TextRun]
    x0: float
    y0: float
    x1: float
    y1: float
    origin_y: float
    dominant_size: float
    align: str = "left"    # "left" | "center" | "right"

    @property
    def text(self) -> str:
        return "".join(r.text for r in self.runs)


@dataclass
class TableCellData:
    row_start: int
    row_end: int
    col_start: int
    col_end: int
    bbox: tuple[float, float, float, float]
    lines: list[TextLine]
    bg_hex: str | None = None
    border_hex: str | None = "94A3B8"
    valign: str = "top"

    @property
    def rowspan(self) -> int:
        return max(1, self.row_end - self.row_start)

    @property
    def colspan(self) -> int:
        return max(1, self.col_end - self.col_start)


@dataclass
class TableData:
    bbox: tuple[float, float, float, float]
    col_widths_pt: list[float]
    row_heights_pt: list[float]
    cells: list[TableCellData]
    num_rows: int
    num_cols: int


@dataclass
class ImageData:
    bbox: tuple[float, float, float, float]
    data: bytes
    ext: str = "png"


def _int_color_to_hex(color_val: int | None) -> str:
    if color_val is None:
        return "000000"
    r = (int(color_val) >> 16) & 0xFF
    g = (int(color_val) >> 8) & 0xFF
    b = int(color_val) & 0xFF
    return f"{r:02X}{g:02X}{b:02X}"


def _rgb_tuple_to_hex(rgb: tuple[float, ...] | list[float] | None) -> str | None:
    if not rgb or len(rgb) < 3:
        return None
    r, g, b = [max(0, min(255, int(round(c * 255)))) for c in rgb[:3]]
    return f"{r:02X}{g:02X}{b:02X}"


_FONT_ALIASES: list[tuple[str, str]] = [
    ("cambriamath", "Cambria Math"),
    ("cambria", "Cambria"),
    ("calibri", "Calibri"),
    ("segoeui", "Segoe UI"),
    ("timesnewroman", "Times New Roman"),
    ("times", "Times New Roman"),
    ("arial", "Arial"),
    ("helvetica", "Arial"),
    ("couriernew", "Courier New"),
    ("courier", "Courier New"),
    ("consolas", "Consolas"),
    ("verdana", "Verdana"),
    ("tahoma", "Tahoma"),
    ("georgia", "Georgia"),
    ("trebuchet", "Trebuchet MS"),
    ("garamond", "Garamond"),
    ("palatino", "Palatino Linotype"),
    ("symbol", "Symbol"),
]


def _normalize_font(raw_font: str, flags: int = 0) -> tuple[str, bool, bool]:
    cleaned = re.sub(r"^[A-Z]{6}\+", "", raw_font or "").strip()
    low = cleaned.lower().replace(" ", "").replace("-", "").replace("_", "")
    is_bold = bool(flags & 16) or any(k in low for k in ("bold", "black", "heavy", "semibold", "demibold"))
    is_italic = bool(flags & 2) or any(k in low for k in ("italic", "oblique", "slanted"))

    mapped = "Calibri"
    for prefix, canonical in _FONT_ALIASES:
        if prefix in low:
            mapped = canonical
            break
    else:
        base = re.split(r"[-,_]", cleaned)[0].strip()
        if base:
            mapped = base
    return mapped, is_bold, is_italic


def _is_visible_drawing(d: dict[str, Any], page_rect: pymupdf.Rect) -> bool:
    r = d.get("rect")
    # Note: zero-width vertical lines and zero-height horizontal lines have r.is_empty == True in PyMuPDF
    if r is None or (r.width < 0.2 and r.height < 0.2):
        return False
    stroke = d.get("color")
    fill = d.get("fill")
    stroke_op = float(d.get("stroke_opacity") if d.get("stroke_opacity") is not None else 1.0)
    fill_op = float(d.get("fill_opacity") if d.get("fill_opacity") is not None else 1.0)

    has_stroke = stroke is not None and stroke_op > 0.02 and not all(c >= 0.985 for c in stroke[:3])
    has_fill = fill is not None and fill_op > 0.02 and not all(c >= 0.965 for c in fill[:3])
    if not has_stroke and not has_fill:
        return False

    # Skip near-full-page white or subtle canvas wipe rects
    area_ratio = (r.width * r.height) / max(1.0, page_rect.width * page_rect.height)
    if area_ratio >= 0.92 and not has_stroke and fill is not None and min(fill[:3]) >= 0.94:
        return False
    return True


def _detect_underline_rects(
    page: pymupdf.Page,
    visible_drawings: list[dict[str, Any]],
) -> list[pymupdf.Rect]:
    underlines: list[pymupdf.Rect] = []
    pw = page.rect.width
    # Treat 0.0 <= thickness <= 2.6 horizontal strokes with width >= 6pt as potential underlines
    for d in visible_drawings:
        r = d["rect"]
        if r.height <= 2.6 and 6.0 <= r.width <= pw * 0.85:
            underlines.append(pymupdf.Rect(r.x0, r.y0, r.x1, max(r.y0 + 0.5, r.y1)))
    return underlines


def _rects_overlap(a: tuple[float, float, float, float], b: tuple[float, float, float, float], pad: float = 0.0) -> bool:
    return not (a[2] + pad <= b[0] or b[2] + pad <= a[0] or a[3] + pad <= b[1] or b[3] + pad <= a[1])


def _point_in_rect(px: float, py: float, r: tuple[float, float, float, float], pad: float = 1.5) -> bool:
    return (r[0] - pad) <= px <= (r[2] + pad) and (r[1] - pad) <= py <= (r[3] + pad)


def _split_span_by_rawdict(sp: dict[str, Any]) -> list[TextRun]:
    """Use per-character bounding boxes so leading spaces & tab gaps resolve to exact X coordinates."""
    chars = sp.get("chars")
    flags = int(sp.get("flags", 0))
    font_name, is_bold, is_italic = _normalize_font(sp.get("font", ""), flags)
    size = float(sp.get("size", 11.0))
    color = _int_color_to_hex(sp.get("color"))
    script = "superscript" if (flags & 1) else ""
    oy = float(sp.get("origin", (0.0, sp["bbox"][3]))[1])

    if not chars:
        txt = sp.get("text", "")
        if not txt or not txt.strip():
            return []
        bx0, by0, bx1, by1 = [float(v) for v in sp["bbox"]]
        return [
            TextRun(
                text=txt, x0=bx0, y0=by0, x1=bx1, y1=by1,
                origin_y=oy, size=size, font=font_name,
                bold=is_bold, italic=is_italic, color=color, script=script,
            )
        ]

    # Segment characters wherever 3+ consecutive spaces OR a wide visual jump occurs
    chunks: list[list[dict[str, Any]]] = []
    cur_chars: list[dict[str, Any]] = []
    ws_streak = 0
    for ch in chars:
        c = ch.get("c", "")
        is_ws = c == " "
        if is_ws:
            ws_streak += 1
            if cur_chars:
                cur_chars.append(ch)
        else:
            prev_non_ws = next((p for p in reversed(cur_chars) if p.get("c", "") != " "), None)
            if cur_chars and (
                ws_streak >= 3
                or (prev_non_ws is not None and (ch["bbox"][0] - prev_non_ws["bbox"][2]) >= max(12.0, 1.15 * size))
            ):
                # Trim trailing spaces on closed chunk and start fresh chunk at exact char x0
                while cur_chars and cur_chars[-1].get("c", "") == " ":
                    cur_chars.pop()
                if cur_chars:
                    chunks.append(cur_chars)
                cur_chars = [ch]
            else:
                if not cur_chars and ws_streak > 0:
                    cur_chars = [ch]
                else:
                    cur_chars.append(ch)
            ws_streak = 0

    while cur_chars and cur_chars[-1].get("c", "") == " ":
        cur_chars.pop()
    if cur_chars:
        chunks.append(cur_chars)

    out: list[TextRun] = []
    for chunk in chunks:
        # Preserve trailing single space only if useful? Keep exact trimmed chunk text with exact char bounds
        txt = "".join(c.get("c", "") for c in chunk)
        if not txt.strip():
            continue
        non_ws = [c for c in chunk if c.get("c", "") != " "]
        if not non_ws:
            continue
        cx0 = float(min(c["bbox"][0] for c in non_ws))
        cy0 = float(min(c["bbox"][1] for c in non_ws))
        cx1 = float(max(c["bbox"][2] for c in non_ws))
        cy1 = float(max(c["bbox"][3] for c in non_ws))
        c_oy = float(non_ws[0].get("origin", (cx0, oy))[1])
        out.append(
            TextRun(
                text=txt,
                x0=cx0,
                y0=cy0,
                x1=cx1,
                y1=cy1,
                origin_y=c_oy,
                size=size,
                font=font_name,
                bold=is_bold,
                italic=is_italic,
                underline=False,
                color=color,
                script=script,
            )
        )
    return out


def _extract_raw_runs(page: pymupdf.Page) -> list[TextRun]:
    runs: list[TextRun] = []
    pdict = page.get_text("rawdict", flags=_RAWDICT_TEXT_ONLY_FLAGS)
    for blk in pdict.get("blocks", []):
        if blk.get("type") != 0:
            continue
        for line in blk.get("lines", []):
            for sp in line.get("spans", []):
                runs.extend(_split_span_by_rawdict(sp))
    return runs


def _group_runs_into_lines(
    runs: list[TextRun],
    underline_rects: list[pymupdf.Rect],
    page_width: float = 595.0,
) -> list[TextLine]:
    if not runs:
        return []

    # Mark underlined runs from thin horizontal strokes beneath them
    if underline_rects:
        for r in runs:
            for ur in underline_rects:
                if (
                    ur.x0 <= r.x1 + 2.0
                    and ur.x1 >= r.x0 - 2.0
                    and (r.origin_y - 1.5) <= ur.y0 <= (r.origin_y + 5.0)
                ):
                    r.underline = True
                    break

    # Partition primary baseline runs vs small superscript/subscript glyphs BEFORE grouping
    # so raised superscripts (smaller origin_y) never sort ahead of their host line.
    primary_runs: list[TextRun] = []
    script_runs: list[TextRun] = []
    for r in runs:
        has_taller_neighbor = any(
            o is not r
            and o.size >= r.size * 1.25
            and o.x0 - 10.0 <= r.x1
            and o.x1 + 10.0 >= r.x0
            and abs(o.origin_y - r.origin_y) <= max(6.0, 0.55 * o.size)
            for o in runs
        )
        if r.script or (has_taller_neighbor and r.size <= 0.78 * max(o.size for o in runs if o is not r and o.x0 - 10 <= r.x1 and o.x1 + 10 >= r.x0) and any(
            o is not r and o.size >= r.size * 1.25 and abs(o.origin_y - r.origin_y) >= 1.4 and o.x0 - 10 <= r.x1 and o.x1 + 10 >= r.x0 and abs(o.origin_y - r.origin_y) <= max(6.0, 0.55 * o.size)
            for o in runs
        )):
            script_runs.append(r)
        else:
            primary_runs.append(r)

    if not primary_runs:
        primary_runs = list(runs)
        script_runs = []

    sorted_primary = sorted(primary_runs, key=lambda r: (round(r.origin_y, 1), r.x0))
    rows: list[list[TextRun]] = []
    row_baselines: list[float] = []
    row_sizes: list[float] = []

    for r in sorted_primary:
        placed = False
        for i in range(len(rows) - 1, -1, -1):
            base_y = row_baselines[i]
            base_sz = row_sizes[i]
            if abs(r.origin_y - base_y) <= max(2.2, 0.22 * max(base_sz, r.size)):
                rows[i].append(r)
                placed = True
                break
        if not placed:
            rows.append([r])
            row_baselines.append(r.origin_y)
            row_sizes.append(r.size)

    # Pass 2: attach every superscript/subscript run to its matching host baseline row
    for sr in script_runs:
        best_i = -1
        best_score = float("inf")
        for i, row in enumerate(rows):
            base_y = row_baselines[i]
            base_sz = row_sizes[i]
            dy = abs(sr.origin_y - base_y)
            if dy > max(6.5, 0.60 * base_sz):
                continue
            row_x0 = min(er.x0 for er in row)
            row_x1 = max(er.x1 for er in row)
            if sr.x1 < row_x0 - 12.0 or sr.x0 > row_x1 + 12.0:
                continue
            horiz_dist = min(
                abs(sr.x0 - er.x1) if sr.x0 >= er.x0 else abs(er.x0 - sr.x1)
                for er in row
            )
            score = dy + horiz_dist * 0.5
            if score < best_score:
                best_score = score
                best_i = i
        if best_i >= 0:
            base_y = row_baselines[best_i]
            if not sr.script:
                if sr.origin_y < base_y - 1.0:
                    sr.script = "superscript"
                elif sr.origin_y > base_y + 1.0:
                    sr.script = "subscript"
            elif sr.origin_y > base_y + 1.5:
                sr.script = "subscript"
            rows[best_i].append(sr)
        else:
            rows.append([sr])
            row_baselines.append(sr.origin_y)
            row_sizes.append(sr.size)

    lines: list[TextLine] = []
    for row in rows:
        row.sort(key=lambda r: (r.x0, r.origin_y))
        sizes = sorted(r.size for r in row)
        dom_size = sizes[len(sizes) // 2]
        # Also detect flags bit 0 (superscript) or size-relative vertical offset within same line
        normal_origins = [r.origin_y for r in row if not r.script and r.size >= 0.82 * dom_size]
        ref_origin = sum(normal_origins) / len(normal_origins) if normal_origins else row[0].origin_y
        for r in row:
            if not r.script and r.size <= 0.78 * dom_size:
                if r.origin_y < ref_origin - 1.2:
                    r.script = "superscript"
                elif r.origin_y > ref_origin + 1.2:
                    r.script = "subscript"

        lx0 = min(r.x0 for r in row)
        ly0 = min(r.y0 for r in row)
        lx1 = max(r.x1 for r in row)
        ly1 = max(r.y1 for r in row)
        align = "left"
        mid = (lx0 + lx1) / 2.0
        if page_width > 0 and (lx1 - lx0) < page_width * 0.78:
            if abs(mid - page_width / 2.0) <= 10.0 and lx0 > page_width * 0.14:
                align = "center"
            elif lx0 > page_width * 0.58 and (page_width - lx1) <= page_width * 0.15:
                align = "right"

        lines.append(
            TextLine(
                runs=row,
                x0=lx0,
                y0=ly0,
                x1=lx1,
                y1=ly1,
                origin_y=ref_origin,
                dominant_size=dom_size,
                align=align,
            )
        )

        # Attach every chunk and return sorted lines
    lines.sort(key=lambda ln: (ln.y0, ln.x0))
    return lines


def _prepare_raster_image(
    data: bytes,
    ext: str,
    *,
    enhance_scan: bool = False,
    max_dim: int = 1900,
    quality: int = 82,
    force_compress: bool = False,
) -> tuple[bytes, str]:
    """Optimize oversized photographic scans / rotated PNGs and optionally boost notebook scan contrast."""
    needs_work = (
        enhance_scan
        or force_compress
        or (ext == "png" and len(data) > 140_000)
        or len(data) > 650_000
    )
    if not needs_work:
        return data, ext

    try:
        with Image.open(io.BytesIO(data)) as raw_im:
            if raw_im.mode in ("RGBA", "LA", "P"):
                rgba = raw_im.convert("RGBA")
                min_alpha = rgba.getchannel("A").getextrema()[0]
                if min_alpha < 250 and not enhance_scan and not force_compress:
                    return data, ext
                rgb = Image.new("RGB", rgba.size, (255, 255, 255))
                rgb.paste(rgba, mask=rgba.getchannel("A"))
                im = rgb
            else:
                im = raw_im.convert("RGB")

            if max(im.size) > max_dim:
                im.thumbnail((max_dim, max_dim), Image.Resampling.LANCZOS)

            if enhance_scan:
                im = ImageOps.autocontrast(im, cutoff=1)
                im = ImageEnhance.Contrast(im).enhance(1.24)
                im = ImageEnhance.Sharpness(im).enhance(1.22)

            buf = io.BytesIO()
            im.save(buf, format="JPEG", quality=quality, optimize=True)
            cand = buf.getvalue()
            if enhance_scan or force_compress or len(cand) < len(data):
                return cand, "jpg"
    except Exception:
        pass
    return data, ext


def _extract_images(page: pymupdf.Page, doc: pymupdf.Document | None = None) -> list[ImageData]:
    images: list[ImageData] = []
    seen_boxes: list[tuple[float, float, float, float]] = []

    def _is_seen(box: tuple[float, float, float, float]) -> bool:
        return any(
            _rects_overlap(box, s, pad=-2.0) and abs(box[0] - s[0]) < 2 and abs(box[1] - s[1]) < 2
            for s in seen_boxes
        )

    needs_dict_fallback = False
    if doc is not None:
        img_infos = page.get_image_info(xrefs=True)
        if not img_infos:
            return []
        smask_map = {item[0]: item[1] for item in page.get_images(full=False)}
        rot = int(page.rotation or 0) % 360
        for info in img_infos:
            bx0, by0, bx1, by1 = [float(v) for v in info["bbox"]]
            bw, bh = bx1 - bx0, by1 - by0
            if bw < 6 or bh < 6:
                continue
            box = (bx0, by0, bx1, by1)
            if _is_seen(box):
                continue
            xref = int(info.get("xref") or 0)
            t = info.get("transform") or ()
            upright = (
                len(t) >= 4
                and abs(float(t[1])) < 1e-3
                and abs(float(t[2])) < 1e-3
                and float(t[0]) > 0
                and float(t[3]) > 0
            )
            if xref > 0 and smask_map.get(xref, 0) == 0 and not info.get("has-mask", False) and (rot == 0 and upright):
                extracted = doc.extract_image(xref)
                raw_ext = str((extracted or {}).get("ext", "")).lower()
                ext = "jpg" if raw_ext == "jpeg" else raw_ext
                cs = int((extracted or {}).get("colorspace", 0) or 0)
                iw = max(1, int((extracted or {}).get("width", 1) or 1))
                ih = max(1, int((extracted or {}).get("height", 1) or 1))
                aspect_ok = abs((iw / ih) / max(bw / bh, 1e-4) - 1.0) <= 0.15
                if extracted and ext in ("png", "jpg") and cs in (1, 3) and aspect_ok and extracted.get("image"):
                    seen_boxes.append(box)
                    images.append(ImageData(bbox=box, data=bytes(extracted["image"]), ext=ext))
                    continue
            if xref > 0 and smask_map.get(xref, 0) == 0 and not info.get("has-mask", False) and rot in (90, 180, 270):
                extracted = doc.extract_image(xref)
                raw_ext = str((extracted or {}).get("ext", "")).lower()
                cs = int((extracted or {}).get("colorspace", 0) or 0)
                if extracted and raw_ext in ("png", "jpeg", "jpg") and cs in (1, 3) and extracted.get("image"):
                    try:
                        with Image.open(io.BytesIO(bytes(extracted["image"]))) as rim:
                            rotated = rim.rotate(-rot, expand=True).convert("RGB")
                            rw, rh = rotated.size
                            if abs((rw / max(1, rh)) / max(bw / bh, 1e-4) - 1.0) <= 0.18:
                                out_buf = io.BytesIO()
                                rotated.save(out_buf, format="JPEG", quality=84, optimize=True)
                                seen_boxes.append(box)
                                images.append(ImageData(bbox=box, data=out_buf.getvalue(), ext="jpg"))
                                continue
                    except Exception:
                        pass
            needs_dict_fallback = True
    else:
        needs_dict_fallback = True

    if needs_dict_fallback:
        pdict = page.get_text("dict")
        for blk in pdict.get("blocks", []):
            if blk.get("type") != 1 or not blk.get("image"):
                continue
            bx0, by0, bx1, by1 = [float(v) for v in blk["bbox"]]
            if (bx1 - bx0) < 6 or (by1 - by0) < 6:
                continue
            ext = str(blk.get("ext", "png")).lower()
            if ext == "jpeg":
                ext = "jpg"
            if ext not in ("png", "jpg"):
                ext = "png"
            box = (bx0, by0, bx1, by1)
            if _is_seen(box):
                continue
            seen_boxes.append(box)
            opt_data, opt_ext = _prepare_raster_image(bytes(blk["image"]), ext)
            images.append(ImageData(bbox=box, data=opt_data, ext=opt_ext))
    return images


def _cluster_coords(vals: list[float], tol: float = 2.5) -> list[float]:
    if not vals:
        return []
    s = sorted(vals)
    clusters = [[s[0]]]
    for v in s[1:]:
        if v - clusters[-1][-1] <= tol:
            clusters[-1].append(v)
        else:
            clusters.append([v])
    return [sum(c) / len(c) for c in clusters]


def _find_edge_idx(val: float, edges: list[float]) -> int:
    best_i = 0
    best_d = abs(val - edges[0])
    for i, e in enumerate(edges[1:], start=1):
        d = abs(val - e)
        if d < best_d:
            best_d = d
            best_i = i
    return best_i


def _extract_tables_clean(
    page: pymupdf.Page,
    all_runs: list[TextRun],
    visible_drawings: list[dict[str, Any]],
    underline_rects: list[pymupdf.Rect],
) -> list[TableData]:
    """Detect real ruled tables accurately without falling for invisible white background boxes."""
    if not all_runs or len(visible_drawings) < 2:
        return []
    cand_tables = list(page.find_tables(strategy="lines_strict").tables)
    if not cand_tables and visible_drawings:
        for t in page.find_tables(strategy="lines").tables:
            tb = tuple(float(v) for v in t.bbox)
            hits = sum(1 for d in visible_drawings if _rects_overlap(tb, tuple(d["rect"]), pad=2.0))
            if hits >= 3:
                cand_tables.append(t)

    tables: list[TableData] = []
    for tab in cand_tables:
        tb = tuple(float(v) for v in tab.bbox)
        # Expand slightly for 0-height/0-width lines inside table bounds
        has_vis = any(_rects_overlap(tb, (d["rect"].x0, d["rect"].y0, d["rect"].x1, d["rect"].y1), pad=2.5) for d in visible_drawings)
        if not has_vis:
            continue

        raw_cells = list(tab.cells or [])
        if not raw_cells:
            continue

        x_edges = _cluster_coords([float(c[0]) for c in raw_cells] + [float(c[2]) for c in raw_cells], tol=2.5)
        y_edges = _cluster_coords([float(c[1]) for c in raw_cells] + [float(c[3]) for c in raw_cells], tol=2.5)
        if len(x_edges) < 2 or len(y_edges) < 2:
            continue

        num_cols = len(x_edges) - 1
        num_rows = len(y_edges) - 1
        col_widths = [max(8.0, x_edges[i + 1] - x_edges[i]) for i in range(num_cols)]
        row_heights = [max(10.0, y_edges[i + 1] - y_edges[i]) for i in range(num_rows)]

        # Also pull table-border stroke/fill color
        border_hex = "94A3B8"
        for d in visible_drawings:
            dr = tuple(float(v) for v in d["rect"])
            if _rects_overlap(tb, dr, pad=2.0):
                if (dr[2] - dr[0] <= 2.5 or dr[3] - dr[1] <= 2.5):
                    bh = _rgb_tuple_to_hex(d.get("color")) or _rgb_tuple_to_hex(d.get("fill"))
                    if bh and bh not in ("FFFFFF", "FEFEFE"):
                        border_hex = bh
                        break

        cells_data: list[TableCellData] = []
        seen_slots: set[tuple[int, int]] = set()
        for cbox in raw_cells:
            cx0, cy0, cx1, cy1 = [float(v) for v in cbox]
            cs = _find_edge_idx(cx0, x_edges)
            ce = max(cs + 1, _find_edge_idx(cx1, x_edges))
            rs = _find_edge_idx(cy0, y_edges)
            re_idx = max(rs + 1, _find_edge_idx(cy1, y_edges))
            if (rs, cs) in seen_slots:
                continue
            for rr in range(rs, re_idx):
                for cc in range(cs, ce):
                    seen_slots.add((rr, cc))

            # Collect runs whose midpoint lies inside this cell rect
            cell_runs = [
                r
                for r in all_runs
                if _point_in_rect((r.x0 + r.x1) / 2.0, (r.y0 + r.y1) / 2.0, (cx0, cy0, cx1, cy1), pad=1.0)
            ]
            cell_lines = _group_runs_into_lines(cell_runs, underline_rects, page_width=0.0)
            # Determine local horizontal alignment inside cell
            cw = max(1.0, cx1 - cx0)
            for ln in cell_lines:
                lpad = ln.x0 - cx0
                rpad = cx1 - ln.x1
                if (ln.x1 - ln.x0) < cw * 0.72:
                    if abs(lpad - rpad) <= 6.0 and lpad > 8.0:
                        ln.align = "center"
                    elif lpad > cw * 0.45 and rpad <= 12.0:
                        ln.align = "right"

            # Check cell background fill
            cell_mid_x = (cx0 + cx1) / 2.0
            cell_mid_y = (cy0 + cy1) / 2.0
            bg_hex: str | None = None
            for d in visible_drawings:
                dr = d["rect"]
                if d.get("fill") is not None and dr.width > 6.0 and dr.height > 6.0:
                    if dr.x0 <= cell_mid_x <= dr.x1 and dr.y0 <= cell_mid_y <= dr.y1:
                        hx = _rgb_tuple_to_hex(d["fill"])
                        if hx and hx not in ("FFFFFF", "FEFEFE"):
                            bg_hex = hx

            cells_data.append(
                TableCellData(
                    row_start=rs,
                    row_end=re_idx,
                    col_start=cs,
                    col_end=ce,
                    bbox=(cx0, cy0, cx1, cy1),
                    lines=cell_lines,
                    bg_hex=bg_hex,
                    border_hex=border_hex,
                )
            )

        if cells_data:
            tables.append(
                TableData(
                    bbox=(x_edges[0], y_edges[0], x_edges[-1], y_edges[-1]),
                    col_widths_pt=col_widths,
                    row_heights_pt=row_heights,
                    cells=cells_data,
                    num_rows=num_rows,
                    num_cols=num_cols,
                )
            )
    return tables


def _render_vector_backdrop_png(
    src_doc: pymupdf.Document,
    page_idx: int,
    exclude_rects: list[tuple[float, float, float, float]] | None = None,
    *,
    dpi: int = 180,
    alpha: bool = True,
) -> bytes:
    """Render page graphics/drawings only (all PDF text removed via non-destructive redaction)."""
    tmp_doc = pymupdf.open()
    try:
        tmp_doc.insert_pdf(src_doc, from_page=page_idx, to_page=page_idx)
        page = tmp_doc[0]
        # Strip all text spans
        for b in page.get_text("dict").get("blocks", []):
            if b.get("type") == 0:
                for ln in b.get("lines", []):
                    r = pymupdf.Rect(ln["bbox"])
                    if not r.is_empty:
                        page.add_redact_annot(r, fill=False)
        page.apply_redactions(
            images=pymupdf.PDF_REDACT_IMAGE_NONE,
            graphics=pymupdf.PDF_REDACT_LINE_ART_NONE,
        )
        if exclude_rects:
            # Cover already-extracted raster images or tables with transparent/white mask via second pass
            for xr in exclude_rects:
                rr = pymupdf.Rect(xr)
                if not rr.is_empty:
                    page.add_redact_annot(rr, fill=False)
            page.apply_redactions(
                images=pymupdf.PDF_REDACT_IMAGE_REMOVE,
                graphics=pymupdf.PDF_REDACT_LINE_ART_REMOVE_IF_TOUCHED,
            )
        pix = page.get_pixmap(dpi=dpi, alpha=alpha)
        return pix.tobytes("png")
    finally:
        tmp_doc.close()


def _cluster_vector_regions(
    page: pymupdf.Page,
    visible_drawings: list[dict[str, Any]],
    exclude_rects: list[tuple[float, float, float, float]],
    underline_rects: list[pymupdf.Rect],
) -> list[tuple[float, float, float, float]]:
    """Cluster non-table, non-underline visible vector artwork into crisp crop bounding boxes."""
    kept: list[pymupdf.Rect] = []
    for d in visible_drawings:
        r = pymupdf.Rect(d["rect"])
        t = (r.x0, r.y0, r.x1, r.y1)
        if any(_rects_overlap(t, ex, pad=2.0) for ex in exclude_rects):
            continue
        if any(abs(r.x0 - u.x0) < 2 and abs(r.y0 - u.y0) < 2 and abs(r.x1 - u.x1) < 2 for u in underline_rects):
            continue
        kept.append(r)

    if not kept:
        return []

    # Bucket dense stylus/CAD paths in O(N) before pairwise merging
    if len(kept) > 80:
        buckets: dict[tuple[int, int], pymupdf.Rect] = {}
        for r in kept:
            key = (int(r.x0 // 24.0), int(r.y0 // 24.0))
            if key in buckets:
                buckets[key].include_rect(r)
            else:
                buckets[key] = pymupdf.Rect(r)
        boxes = list(buckets.values())
    else:
        boxes = [pymupdf.Rect(r) for r in kept]

    changed = True
    while changed:
        changed = False
        merged: list[pymupdf.Rect] = []
        while boxes:
            cur = boxes.pop(0)
            i = 0
            while i < len(boxes):
                expanded = pymupdf.Rect(cur.x0 - 8, cur.y0 - 8, cur.x1 + 8, cur.y1 + 8)
                if expanded.intersects(boxes[i]):
                    cur.include_rect(boxes.pop(i))
                    changed = True
                else:
                    i += 1
            merged.append(cur)
        boxes = merged

    return [
        (max(0.0, b.x0 - 2.0), max(0.0, b.y0 - 2.0), min(page.rect.width, b.x1 + 2.0), min(page.rect.height, b.y1 + 2.0))
        for b in boxes
        if b.width >= 4.0 and b.height >= 2.0
    ]


# ---------------------------------------------------------------------------
# PDF -> Word (.docx) Reconstruction Engine ("flow" and "exact")
# ---------------------------------------------------------------------------

def _docx_run_xml(run: TextRun, *, default_font: str = "Calibri") -> str:
    txt = xml_escape(run.text)
    sz = max(12, min(144, int(round(run.size * 2.0))))
    font_esc = xml_escape(run.font or default_font)
    rpr_parts = [f'<w:rFonts w:ascii="{font_esc}" w:hAnsi="{font_esc}" w:cs="{font_esc}"/>']
    if run.bold:
        rpr_parts.append("<w:b/>")
    if run.italic:
        rpr_parts.append("<w:i/>")
    if run.underline:
        rpr_parts.append('<w:u w:val="single"/>')
    if run.color and run.color != "000000":
        rpr_parts.append(f'<w:color w:val="{run.color}"/>')
    rpr_parts.append(f'<w:sz w:val="{sz}"/><w:szCs w:val="{sz}"/>')
    if run.script == "superscript":
        rpr_parts.append('<w:vertAlign w:val="superscript"/>')
    elif run.script == "subscript":
        rpr_parts.append('<w:vertAlign w:val="subscript"/>')
    return f'<w:r><w:rPr>{"".join(rpr_parts)}</w:rPr><w:t xml:space="preserve">{txt}</w:t></w:r>'


def _group_line_segments_by_tab(line: TextLine) -> list[list[TextRun]]:
    """Split a baseline row into horizontally separated column chunks for tab alignment."""
    if not line.runs:
        return []
    segments: list[list[TextRun]] = [[line.runs[0]]]
    for prev, cur in zip(line.runs, line.runs[1:]):
        gap = cur.x0 - prev.x1
        # Wide horizontal jump (> ~1.4x font size or >= 13pt) becomes a tab stop
        thresh = max(13.0, 1.35 * max(prev.size, cur.size))
        if gap >= thresh:
            segments.append([cur])
        else:
            segments[-1].append(cur)
    return segments


def _line_to_paragraph_xml(
    line: TextLine,
    *,
    margin_left_pt: float,
    body_right_pt: float,
    space_before_pt: float = 0.0,
    line_height_pt: float | None = None,
    hanging_body_x_pt: float | None = None,
    right_tab_last: bool = False,
) -> str:
    segments = _group_line_segments_by_tab(line)
    first_x = line.x0
    left_indent_twips = max(0, int(round((first_x - margin_left_pt) * 20)))

    tabs_xml = ""
    ind_xml = f'<w:ind w:left="{left_indent_twips}"/>'

    if hanging_body_x_pt is not None and hanging_body_x_pt > first_x + 4.0:
        body_twips = max(0, int(round((hanging_body_x_pt - margin_left_pt) * 20)))
        hang_twips = max(0, body_twips - left_indent_twips)
        ind_xml = f'<w:ind w:left="{body_twips}" w:hanging="{hang_twips}"/>'

    tab_defs: list[str] = []
    if len(segments) > 1:
        for idx, seg in enumerate(segments[1:], start=1):
            seg_x = seg[0].x0
            is_last_right = right_tab_last and idx == len(segments) - 1 and (body_right_pt - seg[-1].x1) <= 14.0
            if is_last_right:
                pos_twips = max(240, int(round((body_right_pt - margin_left_pt) * 20)))
                tab_defs.append(f'<w:tab w:val="right" w:pos="{pos_twips}"/>')
            else:
                pos_twips = max(240, int(round((seg_x - margin_left_pt) * 20)))
                tab_defs.append(f'<w:tab w:val="left" w:pos="{pos_twips}"/>')
    elif hanging_body_x_pt is not None:
        pos_twips = max(240, int(round((hanging_body_x_pt - margin_left_pt) * 20)))
        tab_defs.append(f'<w:tab w:val="left" w:pos="{pos_twips}"/>')

    if tab_defs:
        tabs_xml = f"<w:tabs>{''.join(tab_defs)}</w:tabs>"

    before_twips = max(0, int(round(space_before_pt * 20)))
    if line_height_pt is not None and line_height_pt > 6.0:
        line_twips = int(round(line_height_pt * 20))
        sp_xml = f'<w:spacing w:before="{before_twips}" w:after="0" w:line="{line_twips}" w:lineRule="atLeast"/>'
    else:
        sp_xml = f'<w:spacing w:before="{before_twips}" w:after="0" w:line="252" w:lineRule="auto"/>'

    jc_xml = f'<w:jc w:val="{line.align}"/>' if line.align in ("center", "right", "both") else ""
    if line.align in ("center", "right"):
        ind_xml = ""

    runs_xml: list[str] = []
    for s_idx, seg in enumerate(segments):
        if s_idx > 0:
            runs_xml.append("<w:r><w:tab/></w:r>")
        # Strip pure trailing spaces only at segment boundaries to keep alignment crisp
        for r_idx, r in enumerate(seg):
            cur_r = r
            if r_idx == 0 and s_idx > 0 and r.text.startswith(" "):
                cur_r = TextRun(**{**r.__dict__, "text": r.text.lstrip(" ")})
            if cur_r.text:
                runs_xml.append(_docx_run_xml(cur_r))

    return f'<w:p><w:pPr>{sp_xml}{tabs_xml}{ind_xml}{jc_xml}</w:pPr>{"".join(runs_xml)}</w:p>'


def _merged_prose_paragraph_xml(
    lines: list[TextLine],
    *,
    margin_left_pt: float,
    space_before_pt: float,
    line_height_pt: float,
    hanging_body_x_pt: float | None = None,
) -> str:
    """Emit multiple contiguous wrapped PDF lines as one cleanly reflowable Word paragraph."""
    first = lines[0]
    first_x = first.x0
    left_twips = max(0, int(round((first_x - margin_left_pt) * 20)))

    tabs_xml = ""
    ind_xml = f'<w:ind w:left="{left_twips}"/>'
    segments0 = _group_line_segments_by_tab(first)
    tab_defs: list[str] = []
    if len(segments0) > 1:
        for seg in segments0[1:]:
            pos_twips = max(240, int(round((seg[0].x0 - margin_left_pt) * 20)))
            tab_defs.append(f'<w:tab w:val="left" w:pos="{pos_twips}"/>')
        if hanging_body_x_pt is not None and hanging_body_x_pt > first_x + 4.0:
            body_twips = max(0, int(round((hanging_body_x_pt - margin_left_pt) * 20)))
            hang_twips = max(0, body_twips - left_twips)
            ind_xml = f'<w:ind w:left="{body_twips}" w:hanging="{hang_twips}"/>'
    elif hanging_body_x_pt is not None and hanging_body_x_pt > first_x + 4.0:
        body_twips = max(0, int(round((hanging_body_x_pt - margin_left_pt) * 20)))
        hang_twips = max(0, body_twips - left_twips)
        ind_xml = f'<w:ind w:left="{body_twips}" w:hanging="{hang_twips}"/>'
        tab_defs.append(f'<w:tab w:val="left" w:pos="{body_twips}"/>')

    if tab_defs:
        tabs_xml = f"<w:tabs>{''.join(tab_defs)}</w:tabs>"

    before_twips = max(0, int(round(space_before_pt * 20)))
    line_twips = max(200, int(round(line_height_pt * 20)))
    sp_xml = f'<w:spacing w:before="{before_twips}" w:after="0" w:line="{line_twips}" w:lineRule="atLeast"/>'

    runs_xml: list[str] = []
    for ln_idx, ln in enumerate(lines):
        if ln_idx == 0:
            segs = segments0
            for s_idx, seg in enumerate(segs):
                if s_idx > 0:
                    runs_xml.append("<w:r><w:tab/></w:r>")
                for r_idx, r in enumerate(seg):
                    cur_r = TextRun(**{**r.__dict__, "text": r.text.lstrip(" ")}) if (r_idx == 0 and s_idx > 0) else r
                    if cur_r.text:
                        runs_xml.append(_docx_run_xml(cur_r))
        else:
            # Ensure a joining space between wrapped lines unless hyphenated or already spaced
            if runs_xml and not lines[ln_idx - 1].text.endswith((" ", "-")):
                runs_xml.append('<w:r><w:t xml:space="preserve"> </w:t></w:r>')
            for r in ln.runs:
                runs_xml.append(_docx_run_xml(r))

    return f'<w:p><w:pPr>{sp_xml}{tabs_xml}{ind_xml}</w:pPr>{"".join(runs_xml)}</w:p>'


def _docx_table_xml(table: TableData, *, margin_left_pt: float) -> str:
    total_w_twips = max(240, int(round(sum(table.col_widths_pt) * 20)))
    indent_twips = max(0, int(round((table.bbox[0] - margin_left_pt) * 20)))
    grid_cols = "".join(f'<w:gridCol w:w="{max(120, int(round(w * 20)))}"/>' for w in table.col_widths_pt)
    tbl_pr = (
        f'<w:tblPr>'
        f'<w:tblW w:w="{total_w_twips}" w:type="dxa"/>'
        f'<w:tblInd w:w="{indent_twips}" w:type="dxa"/>'
        f'<w:tblLayout w:type="fixed"/>'
        f'<w:tblCellMar><w:top w:w="28" w:type="dxa"/><w:left w:w="64" w:type="dxa"/>'
        f'<w:bottom w:w="28" w:type="dxa"/><w:right w:w="64" w:type="dxa"/></w:tblCellMar>'
        f'</w:tblPr>'
    )

    # Index cells by (row_start, col_start) plus vMerge continuations
    grid_map: dict[tuple[int, int], tuple[str, TableCellData]] = {}
    for cell in table.cells:
        grid_map[(cell.row_start, cell.col_start)] = ("start", cell)
        for r in range(cell.row_start + 1, cell.row_end):
            grid_map[(r, cell.col_start)] = ("continue", cell)

    rows_xml: list[str] = []
    for r_idx in range(table.num_rows):
        rh_twips = max(180, int(round(max(10.0, table.row_heights_pt[r_idx] - 2.0) * 20)))
        tr_pr = f'<w:trPr><w:trHeight w:val="{rh_twips}" w:hRule="atLeast"/></w:trPr>'
        c_idx = 0
        cells_xml: list[str] = []
        while c_idx < table.num_cols:
            entry = grid_map.get((r_idx, c_idx))
            if entry is None:
                c_idx += 1
                continue
            kind, cell = entry
            w_pt = sum(table.col_widths_pt[cell.col_start : cell.col_end])
            w_twips = max(120, int(round(w_pt * 20)))
            bcolor = cell.border_hex or "94A3B8"
            borders_xml = (
                f'<w:tcBorders>'
                f'<w:top w:val="single" w:sz="4" w:space="0" w:color="{bcolor}"/>'
                f'<w:left w:val="single" w:sz="4" w:space="0" w:color="{bcolor}"/>'
                f'<w:bottom w:val="single" w:sz="4" w:space="0" w:color="{bcolor}"/>'
                f'<w:right w:val="single" w:sz="4" w:space="0" w:color="{bcolor}"/>'
                f'</w:tcBorders>'
            )
            span_xml = f'<w:gridSpan w:val="{cell.colspan}"/>' if cell.colspan > 1 else ""
            if kind == "start":
                vmerge_xml = '<w:vMerge w:val="restart"/>' if cell.rowspan > 1 else ""
                shd_xml = f'<w:shd w:val="clear" w:color="auto" w:fill="{cell.bg_hex}"/>' if cell.bg_hex else ""
                tc_pr = f'<w:tcPr><w:tcW w:w="{w_twips}" w:type="dxa"/>{span_xml}{vmerge_xml}{borders_xml}{shd_xml}</w:tcPr>'
                if cell.lines:
                    p_parts = []
                    for ln in cell.lines:
                        jc = f'<w:jc w:val="{ln.align}"/>' if ln.align in ("center", "right") else ""
                        runs = "".join(_docx_run_xml(rn) for rn in ln.runs)
                        p_parts.append(f'<w:p><w:pPr><w:spacing w:before="0" w:after="0" w:line="225" w:lineRule="auto"/>{jc}</w:pPr>{runs}</w:p>')
                    inner_xml = "".join(p_parts)
                else:
                    inner_xml = '<w:p><w:pPr><w:spacing w:before="0" w:after="0"/></w:pPr></w:p>'
            else:
                tc_pr = f'<w:tcPr><w:tcW w:w="{w_twips}" w:type="dxa"/>{span_xml}<w:vMerge/>{borders_xml}</w:tcPr>'
                inner_xml = '<w:p><w:pPr><w:spacing w:before="0" w:after="0"/></w:pPr></w:p>'
            cells_xml.append(f"<w:tc>{tc_pr}{inner_xml}</w:tc>")
            c_idx = cell.col_end
        rows_xml.append(f"<w:tr>{tr_pr}{''.join(cells_xml)}</w:tr>")
    return f"<w:tbl>{tbl_pr}<w:tblGrid>{grid_cols}</w:tblGrid>{''.join(rows_xml)}</w:tbl>"


def _detect_overlapping_column_cluster(
    lines: list[TextLine],
    start_idx: int,
) -> tuple[int, list[list[TextLine]]] | None:
    """Detect localized horizontal+vertical column clusters (like stacked matrices M=( ... ))."""
    if start_idx + 1 >= len(lines):
        return None
    l0 = lines[start_idx]
    env_y0, env_y1 = l0.y0, l0.y1
    end_idx = start_idx
    cluster_lines = [l0]
    j = start_idx + 1
    while j < len(lines) and j - start_idx < 10:
        cand = lines[j]
        # Require meaningful vertical overlap (>= 3pt) rather than touching normal line boundaries
        overlap_y = min(env_y1, cand.y1) - max(env_y0, cand.y0)
        if overlap_y >= 3.0 and (cand.y1 - cand.y0) <= 22.0:
            distinct_x = any(cand.x0 >= cl.x1 - 2.0 or cand.x1 <= cl.x0 + 2.0 for cl in cluster_lines)
            same_baseline = any(abs(cand.origin_y - cl.origin_y) <= 2.5 for cl in cluster_lines)
            if distinct_x and not same_baseline:
                cluster_lines.append(cand)
                env_y0 = min(env_y0, cand.y0)
                env_y1 = max(env_y1, cand.y1)
                end_idx = j
                j += 1
                continue
        break

    if len(cluster_lines) < 3:
        return None
    # Group fragments by horizontal X-bucket
    all_frags: list[TextLine] = []
    for cl in cluster_lines:
        for seg in _group_line_segments_by_tab(cl):
            all_frags.append(
                TextLine(
                    runs=seg,
                    x0=min(r.x0 for r in seg),
                    y0=min(r.y0 for r in seg),
                    x1=max(r.x1 for r in seg),
                    y1=max(r.y1 for r in seg),
                    origin_y=cl.origin_y,
                    dominant_size=cl.dominant_size,
                )
            )
    all_frags.sort(key=lambda f: f.x0)
    cols: list[list[TextLine]] = []
    for f in all_frags:
        placed = False
        for col in cols:
            cx0 = min(c.x0 for c in col)
            cx1 = max(c.x1 for c in col)
            if f.x0 <= cx1 + 4.0 and f.x1 >= cx0 - 4.0:
                col.append(f)
                placed = True
                break
        if not placed:
            cols.append([f])

    if len(cols) < 2 or max(len(c) for c in cols) < 2:
        return None
    for col in cols:
        col.sort(key=lambda c: c.y0)
    return end_idx, cols


def _borderless_cluster_table_xml(cols: list[list[TextLine]], *, margin_left_pt: float, space_before_pt: float) -> str:
    col_x0 = min(min(c.x0 for c in col) for col in cols)
    indent_twips = max(0, int(round((col_x0 - margin_left_pt) * 20)))
    col_widths = [max(14.0, max(c.x1 for c in col) - min(c.x0 for c in col) + 8.0) for col in cols]
    total_w = max(240, int(round(sum(col_widths) * 20)))
    grid = "".join(f'<w:gridCol w:w="{int(round(w * 20))}"/>' for w in col_widths)
    no_b = (
        '<w:tcBorders><w:top w:val="none"/><w:left w:val="none"/>'
        '<w:bottom w:val="none"/><w:right w:val="none"/></w:tcBorders>'
    )
    cells_xml: list[str] = []
    for w_pt, col in zip(col_widths, cols):
        w_twips = int(round(w_pt * 20))
        valign = '<w:vAlign w:val="center"/>'
        ps = []
        for ln in col:
            runs = "".join(_docx_run_xml(r) for r in ln.runs)
            ps.append(f'<w:p><w:pPr><w:spacing w:before="0" w:after="0" w:line="215" w:lineRule="exact"/><w:jc w:val="center"/></w:pPr>{runs}</w:p>')
        cells_xml.append(f'<w:tc><w:tcPr><w:tcW w:w="{w_twips}" w:type="dxa"/>{no_b}{valign}</w:tcPr>{"".join(ps)}</w:tc>')
    spacer = f'<w:p><w:pPr><w:spacing w:before="{max(0, int(round(space_before_pt * 20)))}" w:after="0" w:line="20" w:lineRule="exact"/></w:pPr></w:p>' if space_before_pt >= 1.5 else ""
    return (
        f'{spacer}<w:tbl><w:tblPr><w:tblW w:w="{total_w}" w:type="dxa"/>'
        f'<w:tblInd w:w="{indent_twips}" w:type="dxa"/><w:tblLayout w:type="fixed"/>'
        f'<w:tblCellMar><w:top w:w="0" w:type="dxa"/><w:left w:w="30" w:type="dxa"/>'
        f'<w:bottom w:w="0" w:type="dxa"/><w:right w:w="30" w:type="dxa"/></w:tblCellMar>'
        f'</w:tblPr><w:tblGrid>{grid}</w:tblGrid><w:tr>{"".join(cells_xml)}</w:tr></w:tbl>'
    )


def _inline_image_xml(
    rid: str,
    img_id: int,
    ext: str,
    width_pt: float,
    height_pt: float,
    *,
    indent_twips: int = 0,
    space_before_pt: float = 0.0,
) -> str:
    cx = max(12700, int(round(width_pt * 12700)))
    cy = max(12700, int(round(height_pt * 12700)))
    before_twips = max(0, int(round(space_before_pt * 20)))
    return (
        f'<w:p><w:pPr><w:spacing w:before="{before_twips}" w:after="0"/><w:ind w:left="{max(0, indent_twips)}"/></w:pPr>'
        f'<w:r><w:drawing><wp:inline distT="0" distB="0" distL="0" distR="0">'
        f'<wp:extent cx="{cx}" cy="{cy}"/>'
        f'<wp:effectExtent l="0" t="0" r="0" b="0"/>'
        f'<wp:docPr id="{img_id}" name="Picture {img_id}"/>'
        f'<wp:cNvGraphicFramePr><a:graphicFrameLocks xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" noChangeAspect="1"/></wp:cNvGraphicFramePr>'
        f'<a:graphic><a:graphicData uri="http://schemas.openxmlformats.org/drawingml/2006/picture">'
        f'<pic:pic><pic:nvPicPr><pic:cNvPr id="{img_id}" name="img{img_id}.{ext}"/><pic:cNvPicPr/></pic:nvPicPr>'
        f'<pic:blipFill><a:blip r:embed="{rid}"/><a:stretch><a:fillRect/></a:stretch></pic:blipFill>'
        f'<pic:spPr><a:xfrm><a:off x="0" y="0"/><a:ext cx="{cx}" cy="{cy}"/></a:xfrm>'
        f'<a:prstGeom prst="rect"><a:avLst/></a:prstGeom></pic:spPr>'
        f'</pic:pic></a:graphicData></a:graphic></wp:inline></w:drawing></w:r></w:p>'
    )


def _anchored_image_xml(
    rid: str,
    img_id: int,
    ext: str,
    x_pt: float,
    y_pt: float,
    width_pt: float,
    height_pt: float,
    *,
    behind_doc: bool = False,
) -> str:
    x_emu = int(round(x_pt * 12700))
    y_emu = int(round(y_pt * 12700))
    cx = max(12700, int(round(width_pt * 12700)))
    cy = max(12700, int(round(height_pt * 12700)))
    bh = "1" if behind_doc else "0"
    return (
        f'<w:r><w:drawing><wp:anchor distT="0" distB="0" distL="0" distR="0" simplePos="0" '
        f'relativeHeight="{251658240 + img_id}" behindDoc="{bh}" locked="0" layoutInCell="1" allowOverlap="1">'
        f'<wp:simplePos x="0" y="0"/>'
        f'<wp:positionH relativeFrom="page"><wp:posOffset>{x_emu}</wp:posOffset></wp:positionH>'
        f'<wp:positionV relativeFrom="page"><wp:posOffset>{y_emu}</wp:posOffset></wp:positionV>'
        f'<wp:extent cx="{cx}" cy="{cy}"/>'
        f'<wp:effectExtent l="0" t="0" r="0" b="0"/>'
        f'<wp:wrapNone/>'
        f'<wp:docPr id="{img_id}" name="Picture {img_id}"/>'
        f'<wp:cNvGraphicFramePr><a:graphicFrameLocks xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" noChangeAspect="1"/></wp:cNvGraphicFramePr>'
        f'<a:graphic><a:graphicData uri="http://schemas.openxmlformats.org/drawingml/2006/picture">'
        f'<pic:pic><pic:nvPicPr><pic:cNvPr id="{img_id}" name="img{img_id}.{ext}"/><pic:cNvPicPr/></pic:nvPicPr>'
        f'<pic:blipFill><a:blip r:embed="{rid}"/><a:stretch><a:fillRect/></a:stretch></pic:blipFill>'
        f'<pic:spPr><a:xfrm><a:off x="0" y="0"/><a:ext cx="{cx}" cy="{cy}"/></a:xfrm>'
        f'<a:prstGeom prst="rect"><a:avLst/></a:prstGeom></pic:spPr>'
        f'</pic:pic></a:graphicData></a:graphic></wp:anchor></w:drawing></w:r>'
    )


def _anchored_textbox_xml(
    box_id: int,
    x_pt: float,
    y_pt: float,
    w_pt: float,
    h_pt: float,
    paragraphs_xml: str,
) -> str:
    """Emit an exact-positioned DrawingML Word TextBox anchored relative to page."""
    x_emu = max(0, int(round(x_pt * 12700)))
    y_emu = max(0, int(round(y_pt * 12700)))
    # Extra width buffer prevents minor font metric mismatch wrapping
    cx = max(127000, int(round((w_pt + 8.0) * 12700)))
    cy = max(63500, int(round((h_pt + 4.0) * 12700)))
    return (
        f'<w:r><mc:AlternateContent><mc:Choice Requires="wps">'
        f'<w:drawing><wp:anchor distT="0" distB="0" distL="0" distR="0" simplePos="0" '
        f'relativeHeight="{251660000 + box_id}" behindDoc="0" locked="0" layoutInCell="1" allowOverlap="1">'
        f'<wp:simplePos x="0" y="0"/>'
        f'<wp:positionH relativeFrom="page"><wp:posOffset>{x_emu}</wp:posOffset></wp:positionH>'
        f'<wp:positionV relativeFrom="page"><wp:posOffset>{y_emu}</wp:posOffset></wp:positionV>'
        f'<wp:extent cx="{cx}" cy="{cy}"/>'
        f'<wp:effectExtent l="0" t="0" r="0" b="0"/>'
        f'<wp:wrapNone/>'
        f'<wp:docPr id="{box_id}" name="TextBox {box_id}"/>'
        f'<wp:cNvGraphicFramePr><a:graphicFrameLocks noChangeArrowheads="1"/></wp:cNvGraphicFramePr>'
        f'<a:graphic><a:graphicData uri="http://schemas.microsoft.com/office/word/2010/wordprocessingShape">'
        f'<wps:wsp><wps:cNvSpPr txBox="1"/><wps:spPr>'
        f'<a:xfrm><a:off x="0" y="0"/><a:ext cx="{cx}" cy="{cy}"/></a:xfrm>'
        f'<a:prstGeom prst="rect"><a:avLst/></a:prstGeom>'
        f'<a:noFill/><a:ln><a:noFill/></a:ln>'
        f'</wps:spPr>'
        f'<wps:txbx><w:txbxContent>{paragraphs_xml}</w:txbxContent></wps:txbx>'
        f'<wps:bodyPr rot="0" vert="horz" wrap="square" lIns="0" tIns="0" rIns="0" bIns="0" anchor="t">'
        f'<a:noAutofit/></wps:bodyPr>'
        f'</wps:wsp></a:graphicData></a:graphic></wp:anchor></w:drawing>'
        f'</mc:Choice></mc:AlternateContent></w:r>'
    )


def _should_merge_prose_lines(
    prev_line: TextLine,
    cur_line: TextLine,
    *,
    body_left_x: float,
    right_margin_edge: float,
) -> bool:
    """Decide whether cur_line is a soft-wrapped continuation of prev_line."""
    gap = cur_line.y0 - prev_line.y1
    if gap < -2.0 or gap > max(5.5, 0.45 * prev_line.dominant_size):
        return False
    # Never merge centered/right-aligned lines or tabbed multi-column lines on cur_line
    if prev_line.align != "left" or cur_line.align != "left":
        return False
    if len(_group_line_segments_by_tab(cur_line)) > 1:
        return False
    # cur_line must align closely with body_left_x (not further indented like code blocks)
    if abs(cur_line.x0 - body_left_x) > 6.5:
        return False
    # Font size shouldn't jump abruptly
    if abs(cur_line.dominant_size - prev_line.dominant_size) > 1.2:
        return False
    # Don't merge short standalone headers/code lines ending well before right edge unless prev line reached near margin
    content_span = max(120.0, right_margin_edge - body_left_x)
    prev_fill_ratio = (prev_line.x1 - body_left_x) / content_span
    if prev_fill_ratio < 0.72:
        return False
    cur_txt = cur_line.text.strip()
    if re.match(r"^(?:\(\s*[a-zivx]+\s*\)|\d+[\.\)]|\{|\}|#)", cur_txt, re.IGNORECASE):
        return False
    return True


def _write_docx_package(
    body_xml: str,
    sect_pr_xml: str,
    media_files: list[tuple[str, bytes]],
    rels_entries: list[tuple[str, str, str]],
    out_path: Path,
) -> Path:
    ns_w = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
    ns_r = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
    ns_wp = "http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing"
    ns_a = "http://schemas.openxmlformats.org/drawingml/2006/main"
    ns_pic = "http://schemas.openxmlformats.org/drawingml/2006/picture"
    ns_mc = "http://schemas.openxmlformats.org/markup-compatibility/2006"
    ns_wps = "http://schemas.microsoft.com/office/word/2010/wordprocessingShape"

    document_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        f'<w:document xmlns:w="{ns_w}" xmlns:r="{ns_r}" xmlns:wp="{ns_wp}" '
        f'xmlns:a="{ns_a}" xmlns:pic="{ns_pic}" xmlns:mc="{ns_mc}" xmlns:wps="{ns_wps}" '
        f'mc:Ignorable="wps">'
        f'<w:body>{body_xml}{sect_pr_xml}</w:body></w:document>'
    )
    styles_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        f'<w:styles xmlns:w="{ns_w}">'
        '<w:docDefaults><w:rPrDefault><w:rPr>'
        '<w:rFonts w:ascii="Calibri" w:hAnsi="Calibri" w:cs="Calibri"/>'
        '<w:sz w:val="22"/><w:szCs w:val="22"/>'
        '</w:rPr></w:rPrDefault>'
        '<w:pPrDefault><w:pPr><w:spacing w:before="0" w:after="0" w:line="240" w:lineRule="auto"/></w:pPr></w:pPrDefault>'
        '</w:docDefaults>'
        '<w:style w:type="paragraph" w:default="1" w:styleId="Normal"><w:name w:val="Normal"/></w:style>'
        '<w:style w:type="table" w:default="1" w:styleId="TableNormal"><w:name w:val="Normal Table"/></w:style>'
        '</w:styles>'
    )
    content_types = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
        '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        '<Default Extension="xml" ContentType="application/xml"/>'
        '<Default Extension="png" ContentType="image/png"/>'
        '<Default Extension="jpg" ContentType="image/jpeg"/>'
        '<Default Extension="jpeg" ContentType="image/jpeg"/>'
        '<Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>'
        '<Override PartName="/word/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.styles+xml"/>'
        '</Types>'
    )
    root_rels = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="word/document.xml"/>'
        '</Relationships>'
    )
    all_doc_rels = [
        ("rIdStyles", "http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles", "styles.xml"),
        *rels_entries,
    ]
    doc_rels = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        + "".join(f'<Relationship Id="{rid}" Type="{rt}" Target="{tgt}"/>' for rid, rt, tgt in all_doc_rels)
        + "</Relationships>"
    )

    with zipfile.ZipFile(out_path, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("[Content_Types].xml", content_types)
        zf.writestr("_rels/.rels", root_rels)
        zf.writestr("word/document.xml", document_xml.encode("utf-8"))
        zf.writestr("word/styles.xml", styles_xml.encode("utf-8"))
        zf.writestr("word/_rels/document.xml.rels", doc_rels.encode("utf-8"))
        for fname, data in media_files:
            zf.writestr(f"word/{fname}", data)
    return out_path


def _sect_pr_xml(pw_pt: float, ph_pt: float, ml_pt: float, mt_pt: float, mr_pt: float, mb_pt: float) -> str:
    w = int(round(pw_pt * 20))
    h = int(round(ph_pt * 20))
    orient = ' w:orient="landscape"' if pw_pt > ph_pt else ""
    return (
        f'<w:sectPr><w:pgSz w:w="{w}" w:h="{h}"{orient}/>'
        f'<w:pgMar w:top="{int(round(mt_pt * 20))}" w:right="{int(round(mr_pt * 20))}" '
        f'w:bottom="{int(round(mb_pt * 20))}" w:left="{int(round(ml_pt * 20))}" '
        f'w:header="0" w:footer="0" w:gutter="0"/></w:sectPr>'
    )


def pdf_to_word(
    pdf_path: Path,
    out_path: Path,
    mode: str = "flow",
    ocr: str = "auto",
    enhance_scans: bool = False,
) -> Path:
    """Convert PDF to editable .docx using geometry-aware reconstruction ('flow' or 'exact')."""
    mode = (mode or "flow").lower().strip()
    if mode not in ("flow", "exact"):
        mode = "flow"
    ocr = (ocr or "auto").lower().strip()
    if ocr not in ("auto", "off", "on"):
        ocr = "auto"

    working_pdf = pdf_path
    ocr_tmp: Path | None = None
    if ocr != "off":
        has_ocr_engine = bool(
            detect_tesseract() or detect_win_ocr_languages() or has_module("rapidocr_onnxruntime")
        )
        if has_ocr_engine:
            with pymupdf.open(pdf_path) as doc:
                page_count = len(doc)
                if page_count > 0 and (ocr == "on" or page_count <= 6):
                    total_text = sum(len(p.get_text("text").strip()) for p in doc)
                    if total_text < 15:
                        ocr_tmp = out_path.parent / f"_ocr_pre_{uuid.uuid4().hex[:6]}.pdf"
                        try:
                            ocr_pdf(pdf_path, ocr_tmp)
                            working_pdf = ocr_tmp
                        except Exception:
                            ocr_tmp = None

    media_files: list[tuple[str, bytes]] = []
    rels_entries: list[tuple[str, str, str]] = []
    media_by_hash: dict[str, tuple[str, str, int]] = {}
    img_counter = 0
    docpr_counter = 0
    box_counter = 0
    body_parts: list[str] = []

    def _register_media(raw_data: bytes, raw_ext: str, *, is_vector: bool = False) -> tuple[str, str, int]:
        nonlocal img_counter, docpr_counter
        docpr_counter += 1
        data, ext = _prepare_raster_image(
            raw_data,
            raw_ext,
            enhance_scan=bool(enhance_scans and not is_vector),
        )
        digest = hashlib.sha1(data).hexdigest()
        if digest in media_by_hash:
            rid, _fname, _ = media_by_hash[digest]
            return rid, ext, docpr_counter
        img_counter += 1
        rid = f"rIdImg{img_counter}"
        fname = f"media/image{img_counter}.{ext}"
        media_files.append((fname, data))
        rels_entries.append((rid, "http://schemas.openxmlformats.org/officeDocument/2006/relationships/image", fname))
        media_by_hash[digest] = (rid, fname, docpr_counter)
        return rid, ext, docpr_counter

    try:
        with pymupdf.open(working_pdf) as mu_doc:
            if len(mu_doc) == 0:
                raise ValueError("PDF has no pages.")

            last_sect = ""
            for p_idx, page in enumerate(mu_doc):
                pw = float(page.rect.width)
                ph = float(page.rect.height)
                visible_drawings = [d for d in page.get_drawings() if _is_visible_drawing(d, page.rect)]
                underlines = _detect_underline_rects(page, visible_drawings)
                all_runs = _extract_raw_runs(page)
                tables = _extract_tables_clean(page, all_runs, visible_drawings, underlines)
                table_rects = [t.bbox for t in tables]
                images = _extract_images(page, mu_doc)

                # Separate non-table text runs and group into crisp baseline rows
                body_runs = [
                    r
                    for r in all_runs
                    if not any(_point_in_rect((r.x0 + r.x1) / 2.0, (r.y0 + r.y1) / 2.0, tr, pad=1.0) for tr in table_rects)
                ]
                lines = _group_runs_into_lines(body_runs, underlines, page_width=pw)

                # Non-table, non-image vector artwork regions rendered crisply as transparent PNG graphics
                vec_excludes = table_rects + [im.bbox for im in images]
                vec_regions = _cluster_vector_regions(page, visible_drawings, vec_excludes, underlines)
                vector_imgs: list[ImageData] = []
                if vec_regions:
                    bg_png = _render_vector_backdrop_png(mu_doc, p_idx, exclude_rects=vec_excludes, dpi=180, alpha=True)
                    from PIL import Image
                    import io as _io
                    full_im = Image.open(_io.BytesIO(bg_png)).convert("RGBA")
                    scale_x = full_im.width / max(1.0, pw)
                    scale_y = full_im.height / max(1.0, ph)
                    for vx0, vy0, vx1, vy1 in vec_regions:
                        crop_box = (
                            max(0, int(vx0 * scale_x)),
                            max(0, int(vy0 * scale_y)),
                            min(full_im.width, int(math.ceil(vx1 * scale_x))),
                            min(full_im.height, int(math.ceil(vy1 * scale_y))),
                        )
                        if crop_box[2] > crop_box[0] + 2 and crop_box[3] > crop_box[1] + 2:
                            cropped = full_im.crop(crop_box)
                            buf = _io.BytesIO()
                            cropped.save(buf, format="PNG")
                            vector_imgs.append(ImageData(bbox=(vx0, vy0, vx1, vy1), data=buf.getvalue(), ext="png"))

                # Page margins tuned slightly relaxed on bottom/right so native fonts never wrap prematurely
                content_boxes = [*(t.bbox for t in tables), *(im.bbox for im in images), *((l.x0, l.y0, l.x1, l.y1) for l in lines)]
                if content_boxes:
                    min_x0 = min(b[0] for b in content_boxes)
                    max_x1 = max(b[2] for b in content_boxes)
                    min_y0 = min(b[1] for b in content_boxes)
                    max_y1 = max(b[3] for b in content_boxes)
                    ml = max(12.0, min(54.0, min_x0 - 2.0))
                    mr = max(12.0, min(54.0, pw - max_x1 - 6.0))
                    mt = max(12.0, min(54.0, min_y0 - 4.0))
                    mb = max(8.0, min(30.0, ph - max_y1 - 12.0))
                else:
                    ml = mr = mt = mb = 36.0
                body_right_pt = pw - mr

                cur_sect = _sect_pr_xml(pw, ph, ml, mt, mr, mb)
                if p_idx > 0:
                    if cur_sect != last_sect:
                        body_parts.append(f'<w:p><w:pPr>{last_sect}</w:pPr></w:p>')
                    else:
                        body_parts.append('<w:p><w:pPr><w:spacing w:before="0" w:after="0" w:line="20" w:lineRule="exact"/></w:pPr><w:r><w:br w:type="page"/></w:r></w:p>')
                last_sect = cur_sect

                if mode == "exact":
                    anchor_runs: list[str] = []
                    # 1. Graphics & Raster Images anchored relative to page
                    for im in [*vector_imgs, *images]:
                        is_vec = im in vector_imgs
                        rid, ext_used, docpr_id = _register_media(im.data, im.ext, is_vector=is_vec)
                        anchor_runs.append(
                            _anchored_image_xml(
                                rid,
                                docpr_id,
                                ext_used,
                                im.bbox[0],
                                im.bbox[1],
                                im.bbox[2] - im.bbox[0],
                                im.bbox[3] - im.bbox[1],
                                behind_doc=is_vec,
                            )
                        )
                    # 2. Tables anchored as single-item border-exact frames
                    for t in tables:
                        box_counter += 1
                        tbl_xml = _docx_table_xml(t, margin_left_pt=t.bbox[0])
                        anchor_runs.append(
                            _anchored_textbox_xml(
                                10000 + box_counter,
                                t.bbox[0],
                                t.bbox[1],
                                t.bbox[2] - t.bbox[0] + 6.0,
                                t.bbox[3] - t.bbox[1] + 6.0,
                                tbl_xml,
                            )
                        )
                    # 3. Line-by-line positioned editable text boxes
                    for ln in lines:
                        box_counter += 1
                        lh = max(ln.y1 - ln.y0, ln.dominant_size * 1.15)
                        p_xml = _line_to_paragraph_xml(
                            ln,
                            margin_left_pt=ln.x0,
                            body_right_pt=ln.x1,
                            space_before_pt=0.0,
                            line_height_pt=lh,
                        )
                        anchor_runs.append(
                            _anchored_textbox_xml(
                                10000 + box_counter,
                                ln.x0,
                                ln.y0,
                                ln.x1 - ln.x0 + 12.0,
                                lh + 2.0,
                                p_xml,
                            )
                        )
                    body_parts.append(f'<w:p><w:pPr><w:spacing w:before="0" w:after="0" w:line="20" w:lineRule="exact"/></w:pPr>{"".join(anchor_runs)}</w:p>')
                    continue

                # ---- FLOW MODE (Smart Paragraphs, Tabs, Clusters, Tables & Images) ----
                flow_items: list[tuple[float, str, Any]] = []
                idx_l = 0
                while idx_l < len(lines):
                    cluster = _detect_overlapping_column_cluster(lines, idx_l)
                    if cluster is not None:
                        end_i, cols = cluster
                        c_y0 = min(c.y0 for col in cols for c in col)
                        c_y1 = max(c.y1 for col in cols for c in col)
                        flow_items.append((c_y0, "cluster", (c_y0, c_y1, cols)))
                        idx_l = end_i + 1
                        continue
                    ln = lines[idx_l]
                    flow_items.append((ln.y0, "line", ln))
                    idx_l += 1

                for t in tables:
                    flow_items.append((t.bbox[1], "table", t))
                for im in [*vector_imgs, *images]:
                    flow_items.append((im.bbox[1], "image", im))
                flow_items.sort(key=lambda x: x[0])

                # Coalesce consecutive soft-wrapped prose lines cleanly
                grouped_flow: list[tuple[str, Any]] = []
                fi = 0
                while fi < len(flow_items):
                    y_pos, kind, payload = flow_items[fi]
                    if kind == "line":
                        ln: TextLine = payload
                        segs = _group_line_segments_by_tab(ln)
                        body_x = segs[-1][0].x0 if len(segs) > 1 else ln.x0
                        run_lines = [ln]
                        while fi + 1 < len(flow_items) and flow_items[fi + 1][1] == "line":
                            nxt: TextLine = flow_items[fi + 1][2]
                            if _should_merge_prose_lines(run_lines[-1], nxt, body_left_x=body_x, right_margin_edge=body_right_pt):
                                run_lines.append(nxt)
                                fi += 1
                            else:
                                break
                        grouped_flow.append(("para_lines", (run_lines, body_x if len(segs) > 1 else None)))
                    else:
                        grouped_flow.append((kind, payload))
                    fi += 1

                cursor_y = mt
                pending_anchors: list[str] = []

                # Estimate Word rendered height on this page and compress excess gaps slightly to prevent 1-line page overflow
                avail_h = max(120.0, ph - mt - mb - 16.0)
                est_content_h = 0.0
                est_gap_h = 0.0
                sim_y = mt
                for kind, payload in grouped_flow:
                    if kind == "para_lines":
                        p_lines, _ = payload
                        est_gap_h += max(0.0, p_lines[0].y0 - sim_y)
                        n_ln = len(p_lines)
                        word_lh = max(p_lines[0].dominant_size * 1.22, (p_lines[-1].y1 - p_lines[0].y0) / max(1, n_ln))
                        est_content_h += n_ln * word_lh
                        sim_y = max(sim_y, p_lines[-1].y1)
                    elif kind == "cluster":
                        cy0, cy1, _ = payload
                        est_gap_h += max(0.0, cy0 - sim_y)
                        est_content_h += (cy1 - cy0) + 6.0
                        sim_y = max(sim_y, cy1)
                    elif kind == "table":
                        tbl: TableData = payload
                        est_gap_h += max(0.0, tbl.bbox[1] - sim_y)
                        est_content_h += (tbl.bbox[3] - tbl.bbox[1]) + 6.0 * tbl.num_rows
                        sim_y = max(sim_y, tbl.bbox[3])
                    elif kind == "image":
                        im: ImageData = payload
                        if not any(not (ln.y1 <= im.bbox[1] + 2 or ln.y0 >= im.bbox[3] - 2) for ln in lines):
                            est_gap_h += max(0.0, im.bbox[1] - sim_y)
                            est_content_h += im.bbox[3] - im.bbox[1]
                            sim_y = max(sim_y, im.bbox[3])

                overflow = (est_content_h + est_gap_h) - avail_h
                gap_scale = 1.0
                if overflow > 0 and est_gap_h > 10.0:
                    gap_scale = max(0.35, min(1.0, (est_gap_h - overflow - 4.0) / est_gap_h))

                for kind, payload in grouped_flow:
                    if kind == "para_lines":
                        p_lines, hang_x = payload
                        p_y0 = p_lines[0].y0
                        p_y1 = p_lines[-1].y1
                        gap = max(0.0, p_y0 - cursor_y) * gap_scale
                        raw_lh = (p_y1 - p_y0) / max(1, len(p_lines))
                        tight_lh = min(raw_lh, p_lines[0].dominant_size * 1.12)
                        if len(p_lines) == 1:
                            p_xml = _line_to_paragraph_xml(
                                p_lines[0],
                                margin_left_pt=ml,
                                body_right_pt=body_right_pt,
                                space_before_pt=gap,
                                line_height_pt=tight_lh,
                                hanging_body_x_pt=hang_x,
                                right_tab_last=True,
                            )
                        else:
                            p_xml = _merged_prose_paragraph_xml(
                                p_lines,
                                margin_left_pt=ml,
                                space_before_pt=gap,
                                line_height_pt=min(raw_lh, p_lines[0].dominant_size * 1.18),
                                hanging_body_x_pt=hang_x,
                            )
                        body_parts.append(p_xml)
                        cursor_y = max(cursor_y, p_y1)

                    elif kind == "cluster":
                        cy0, cy1, cols = payload
                        gap = max(0.0, cy0 - cursor_y) * gap_scale
                        body_parts.append(_borderless_cluster_table_xml(cols, margin_left_pt=ml, space_before_pt=gap))
                        cursor_y = max(cursor_y, cy1)

                    elif kind == "table":
                        tbl: TableData = payload
                        gap = max(0.0, tbl.bbox[1] - cursor_y) * gap_scale
                        if gap >= 2.0:
                            body_parts.append(f'<w:p><w:pPr><w:spacing w:before="{int(round(gap * 20))}" w:after="0" w:line="20" w:lineRule="exact"/></w:pPr></w:p>')
                        body_parts.append(_docx_table_xml(tbl, margin_left_pt=ml))
                        cursor_y = max(cursor_y, tbl.bbox[3])

                    elif kind == "image":
                        im: ImageData = payload
                        is_vec = im in vector_imgs
                        rid, ext_used, docpr_id = _register_media(im.data, im.ext, is_vector=is_vec)

                        iw = im.bbox[2] - im.bbox[0]
                        ih = im.bbox[3] - im.bbox[1]
                        overlaps_text = any(not (ln.y1 <= im.bbox[1] + 2 or ln.y0 >= im.bbox[3] - 2) for ln in lines)
                        if overlaps_text:
                            pending_anchors.append(
                                _anchored_image_xml(rid, docpr_id, ext_used, im.bbox[0], im.bbox[1], iw, ih, behind_doc=True)
                            )
                        else:
                            max_w = max(24.0, pw - ml - mr - 2.0)
                            max_h = max(24.0, ph - mt - mb - 4.0)
                            scale_fit = min(1.0, max_w / max(1.0, iw), max_h / max(1.0, ih))
                            fit_w = iw * scale_fit
                            fit_h = ih * scale_fit
                            gap = max(0.0, im.bbox[1] - cursor_y) * gap_scale
                            ind = max(0, int(round((im.bbox[0] - ml) * 20)))
                            body_parts.append(_inline_image_xml(rid, docpr_id, ext_used, fit_w, fit_h, indent_twips=ind, space_before_pt=gap))
                            cursor_y = max(cursor_y, im.bbox[1] + fit_h)

                if pending_anchors:
                    body_parts.append(f'<w:p><w:pPr><w:spacing w:before="0" w:after="0" w:line="20" w:lineRule="exact"/></w:pPr>{"".join(pending_anchors)}</w:p>')

            body_xml_str = "".join(body_parts)
            _write_docx_package(body_xml_str, last_sect, media_files, rels_entries, out_path)
            if (os.getenv("VERCEL") or os.getenv("VERCEL_ENV")) and media_files and out_path.stat().st_size > 3_700_000:
                comp_media: list[tuple[str, bytes]] = []
                for fname, mdata in media_files:
                    m_ext = fname.rsplit(".", 1)[-1].lower()
                    if m_ext == "jpg":
                        new_data, _ = _prepare_raster_image(
                            mdata,
                            "jpg",
                            max_dim=1350,
                            quality=66,
                            force_compress=True,
                        )
                        comp_media.append((fname, new_data))
                    else:
                        comp_media.append((fname, mdata))
                _write_docx_package(body_xml_str, last_sect, comp_media, rels_entries, out_path)
            return out_path
    finally:
        if ocr_tmp is not None:
            ocr_tmp.unlink(missing_ok=True)


# ---------------------------------------------------------------------------
# PDF -> PowerPoint (.pptx) Reconstruction Engine
# ---------------------------------------------------------------------------

def _ppt_set_run_script(run: Any, script: str) -> None:
    if script == "superscript":
        run._r.get_or_add_rPr().set("baseline", "30000")
    elif script == "subscript":
        run._r.get_or_add_rPr().set("baseline", "-25000")


def _ppt_set_tc_borders(cell: Any, border_hex: str | None, *, visible: bool = True) -> None:
    """Insert DrawingML table cell borders strictly BEFORE fill children per ECMA-376 tcPr order."""
    tc_pr = cell._tc.get_or_add_tcPr()
    for tag in ("lnL", "lnR", "lnT", "lnB"):
        for existing in tc_pr.findall(qn(f"a:{tag}")):
            tc_pr.remove(existing)
    # Insert borders at indices 0..3 so solidFill / noFill remains strictly after lnL..lnB
    for pos, tag in enumerate(("lnL", "lnR", "lnT", "lnB")):
        ln = ET.Element(qn(f"a:{tag}"), w="12700" if visible else "0", cap="flat", cmpd="sng", algn="ctr")
        if visible:
            sf = ET.SubElement(ln, qn("a:solidFill"))
            ET.SubElement(sf, qn("a:srgbClr"), val=border_hex or "94A3B8")
            ET.SubElement(ln, qn("a:prstDash"), val="solid")
        else:
            ET.SubElement(ln, qn("a:noFill"))
        tc_pr.insert(pos, ln)


def _ppt_clear_table_style(ppt_tbl: Any) -> None:
    """Apply 'No Style, No Grid' and clear unused cells so ragged tables don't inherit borders/fills."""
    tbl_pr = ppt_tbl._tbl.tblPr
    for attr in ("firstRow", "firstCol", "lastRow", "lastCol", "bandRow", "bandCol"):
        if attr in tbl_pr.attrib:
            del tbl_pr.attrib[attr]
    style_el = None
    for child in list(tbl_pr):
        if ET.QName(child).localname == "tableStyleId":
            style_el = child
            break
    if style_el is None:
        style_el = ET.SubElement(tbl_pr, qn("a:tableStyleId"))
    style_el.text = "{2D5ABB26-0587-4C30-8999-92F81FD0307C}"  # No Style, No Grid

    for row in ppt_tbl.rows:
        for cell in row.cells:
            cell.fill.background()
            _ppt_set_tc_borders(cell, None, visible=False)


def _ppt_set_cell_border_and_fill(cell: Any, bg_hex: str | None, border_hex: str | None) -> None:
    cell.fill.solid()
    cell.fill.fore_color.rgb = RGBColor.from_string(bg_hex if bg_hex else "FFFFFF")
    _ppt_set_tc_borders(cell, border_hex, visible=True)


def pdf_to_ppt(pdf_path: Path, out_path: Path, mode: str = "editable") -> Path:
    """Convert PDF pages to PowerPoint (.pptx) with native tables, vector graphics, images, and styled text."""
    prs = Presentation()
    blank_layout = prs.slide_layouts[6]
    temp_dir = out_path.parent / f"_ppt_assets_{uuid.uuid4().hex[:6]}"
    temp_dir.mkdir(parents=True, exist_ok=True)

    try:
        with pymupdf.open(pdf_path) as doc:
            if len(doc) == 0:
                raise ValueError("PDF has no pages.")

            first_rect = doc[0].rect
            prs.slide_width = Inches(min(50.0, max(3.0, first_rect.width / 72.0)))
            prs.slide_height = Inches(min(50.0, max(3.0, first_rect.height / 72.0)))

            for idx, page in enumerate(doc):
                slide = prs.slides.add_slide(blank_layout)
                pw = max(float(page.rect.width), 1.0)
                ph = max(float(page.rect.height), 1.0)

                if mode == "visual":
                    img_path = temp_dir / f"slide_{idx}.png"
                    page.get_pixmap(dpi=200, alpha=False).save(img_path)
                    slide.shapes.add_picture(str(img_path), 0, 0, width=prs.slide_width, height=prs.slide_height)
                    continue

                sx = prs.slide_width / pw
                sy = prs.slide_height / ph

                visible_drawings = [d for d in page.get_drawings() if _is_visible_drawing(d, page.rect)]
                underlines = _detect_underline_rects(page, visible_drawings)
                all_runs = _extract_raw_runs(page)
                tables = _extract_tables_clean(page, all_runs, visible_drawings, underlines)
                table_rects = [t.bbox for t in tables]
                images = _extract_images(page, doc)

                # 1. Background vector art layer (non-table, non-image drawings only)
                vec_excludes = table_rects + [im.bbox for im in images]
                non_table_drawings = [
                    d for d in visible_drawings
                    if not any(_rects_overlap(tuple(d["rect"]), ex, pad=2.0) for ex in vec_excludes)
                ]
                if non_table_drawings:
                    bg_bytes = _render_vector_backdrop_png(doc, idx, exclude_rects=vec_excludes, dpi=180, alpha=True)
                    bg_p = temp_dir / f"s{idx}_bg.png"
                    bg_p.write_bytes(bg_bytes)
                    try:
                        slide.shapes.add_picture(str(bg_p), 0, 0, width=prs.slide_width, height=prs.slide_height)
                    except Exception:
                        pass

                # 2. Editable raster pictures
                for im_i, im in enumerate(images, start=1):
                    img_p = temp_dir / f"s{idx}_i{im_i}.{im.ext}"
                    img_p.write_bytes(im.data)
                    ix0, iy0, ix1, iy1 = im.bbox
                    try:
                        slide.shapes.add_picture(
                            str(img_p),
                            int(ix0 * sx),
                            int(iy0 * sy),
                            width=max(int(Inches(0.1)), int((ix1 - ix0) * sx)),
                            height=max(int(Inches(0.1)), int((iy1 - iy0) * sy)),
                        )
                    except Exception:
                        pass

                # 3. Native editable PowerPoint tables with merged cells & fills
                for tbl in tables:
                    tx0, ty0, tx1, ty1 = tbl.bbox
                    t_shape = slide.shapes.add_table(
                        tbl.num_rows,
                        tbl.num_cols,
                        int(tx0 * sx),
                        int(ty0 * sy),
                        max(int(Inches(0.5)), int((tx1 - tx0) * sx)),
                        max(int(Inches(0.3)), int((ty1 - ty0) * sy)),
                    )
                    ppt_tbl = t_shape.table
                    _ppt_clear_table_style(ppt_tbl)
                    for c_i, cw in enumerate(tbl.col_widths_pt):
                        ppt_tbl.columns[c_i].width = max(int(Inches(0.15)), int(cw * sx))
                    for r_i, rh in enumerate(tbl.row_heights_pt):
                        ppt_tbl.rows[r_i].height = max(int(Inches(0.15)), int(rh * sy))

                    for cell_data in tbl.cells:
                        tl_cell = ppt_tbl.cell(cell_data.row_start, cell_data.col_start)
                        if cell_data.rowspan > 1 or cell_data.colspan > 1:
                            br_cell = ppt_tbl.cell(cell_data.row_end - 1, cell_data.col_end - 1)
                            tl_cell.merge(br_cell)
                        _ppt_set_cell_border_and_fill(tl_cell, cell_data.bg_hex, cell_data.border_hex)
                        tl_cell.vertical_anchor = MSO_ANCHOR.TOP
                        tl_cell.margin_left = Pt(3)
                        tl_cell.margin_right = Pt(3)
                        tl_cell.margin_top = Pt(2)
                        tl_cell.margin_bottom = Pt(2)
                        tf = tl_cell.text_frame
                        tf.word_wrap = True
                        for l_i, ln in enumerate(cell_data.lines):
                            p = tf.paragraphs[0] if l_i == 0 else tf.add_paragraph()
                            if ln.align == "center":
                                p.alignment = PP_ALIGN.CENTER
                            elif ln.align == "right":
                                p.alignment = PP_ALIGN.RIGHT
                            for r in ln.runs:
                                pr = p.add_run()
                                pr.text = r.text
                                pr.font.name = r.font
                                pr.font.size = Pt(max(6, min(48, round(r.size, 1))))
                                pr.font.bold = r.bold
                                pr.font.italic = r.italic
                                pr.font.underline = r.underline
                                pr.font.color.rgb = RGBColor.from_string(r.color)
                                _ppt_set_run_script(pr, r.script)

                # 4. Split lines horizontally by column segments & place zero-margin rich editable text boxes
                body_runs = [
                    r
                    for r in all_runs
                    if not any(_point_in_rect((r.x0 + r.x1) / 2.0, (r.y0 + r.y1) / 2.0, tr, pad=1.0) for tr in table_rects)
                ]
                raw_lines = _group_runs_into_lines(body_runs, underlines, page_width=pw)
                seg_lines: list[TextLine] = []
                for ln in raw_lines:
                    segs = _group_line_segments_by_tab(ln)
                    if len(segs) <= 1:
                        seg_lines.append(ln)
                    else:
                        for seg in segs:
                            seg_x0 = min(r.x0 for r in seg)
                            seg_x1 = max(r.x1 for r in seg)
                            seg_y0 = min(r.y0 for r in seg)
                            seg_y1 = max(r.y1 for r in seg)
                            seg_lines.append(
                                TextLine(
                                    runs=seg,
                                    x0=seg_x0,
                                    y0=seg_y0,
                                    x1=seg_x1,
                                    y1=seg_y1,
                                    origin_y=ln.origin_y,
                                    dominant_size=ln.dominant_size,
                                    align="left",
                                )
                            )
                seg_lines.sort(key=lambda l: (round(l.y0, 1), l.x0))

                for ln in seg_lines:
                    bx0, by0, bx1, by1 = ln.x0, ln.y0, ln.x1, ln.y1
                    left = int(bx0 * sx)
                    top = int(by0 * sy)
                    width = max(int(Inches(0.18)), int((bx1 - bx0 + 14.0) * sx))
                    height = max(int(Inches(0.14)), int((by1 - by0 + 2.0) * sy))

                    tb = slide.shapes.add_textbox(left, top, width, height)
                    tf = tb.text_frame
                    tf.margin_left = 0
                    tf.margin_right = 0
                    tf.margin_top = 0
                    tf.margin_bottom = 0
                    tf.word_wrap = False

                    p = tf.paragraphs[0]
                    # Textbox left already matches exact PDF x0, so keep paragraph left-aligned inside box
                    p.alignment = PP_ALIGN.LEFT
                    for r_i, r in enumerate(ln.runs):
                        pr = p.add_run()
                        pr.text = r.text.lstrip(" ") if r_i == 0 and len(ln.runs) >= 1 and ln.x0 > 40 else r.text
                        pr.font.name = r.font
                        pr.font.size = Pt(max(6, min(72, round(r.size, 1))))
                        pr.font.bold = r.bold
                        pr.font.italic = r.italic
                        pr.font.underline = r.underline
                        pr.font.color.rgb = RGBColor.from_string(r.color)
                        _ppt_set_run_script(pr, r.script)

        prs.save(str(out_path))
        return out_path
    finally:
        shutil.rmtree(temp_dir, ignore_errors=True)


# ---------------------------------------------------------------------------
# PDF -> Excel (.xlsx) Reconstruction Engine
# ---------------------------------------------------------------------------

def _parse_excel_value(raw: str) -> tuple[Any, str | None]:
    """Convert pure numeric strings cleanly to int/float without altering formatted text like '50,000/-' or dates."""
    s = (raw or "").strip()
    if not s:
        return "", None
    # Preserve leading zeros (e.g. '08', '00123') except plain '0'
    if re.fullmatch(r"0\d+", s):
        return s, None
    # Percentage: e.g. 12.5%
    m_pct = re.fullmatch(r"(-?\d+(?:,\d{3})*(?:\.\d+)?)\s*%", s)
    if m_pct:
        try:
            return float(m_pct.group(1).replace(",", "")) / 100.0, "0.0%"
        except ValueError:
            return s, None
    # Integer or float with optional thousand commas
    m_num = re.fullmatch(r"(-?\d{1,3}(?:,\d{3})+|-?\d+)(?:\.(\d+))?", s)
    if m_num:
        cleaned = s.replace(",", "")
        try:
            if "." in cleaned:
                return float(cleaned), "#,##0.##"
            val = int(cleaned)
            return (val, "#,##0") if "," in s else (val, None)
        except ValueError:
            pass
    return s, None


def _cluster_borderless_columns(lines: list[TextLine], page_width: float) -> tuple[list[tuple[float, float]], list[dict[int, str]]]:
    """Discover persistent X-column slots on borderless tabular pages so empty cells never shift left."""
    frags: list[tuple[int, TextLine]] = []
    for row_i, ln in enumerate(lines):
        for seg in _group_line_segments_by_tab(ln):
            fx0 = min(r.x0 for r in seg)
            fx1 = max(r.x1 for r in seg)
            frags.append(
                (
                    row_i,
                    TextLine(
                        runs=seg,
                        x0=fx0,
                        y0=ln.y0,
                        x1=fx1,
                        y1=ln.y1,
                        origin_y=ln.origin_y,
                        dominant_size=ln.dominant_size,
                    ),
                )
            )
    if not frags:
        return [(0.0, page_width)], []

    # Build 1D horizontal occupancy histogram at 1pt resolution
    w_bins = max(100, int(math.ceil(page_width)) + 2)
    occ = [0] * w_bins
    for _, seg_ln in frags:
        a = max(0, int(math.floor(seg_ln.x0)))
        b = min(w_bins - 1, int(math.ceil(seg_ln.x1)))
        for k in range(a, b + 1):
            occ[k] += 1

    # Gaps of >= 6pt between occupied X bands define column boundaries
    col_ranges: list[tuple[float, float]] = []
    in_col = False
    c_start = 0
    zero_run = 0
    for x in range(w_bins):
        if occ[x] > 0:
            if not in_col:
                in_col = True
                c_start = x
            zero_run = 0
        else:
            if in_col:
                zero_run += 1
                if zero_run >= 8:
                    col_ranges.append((float(c_start), float(x - zero_run + 1)))
                    in_col = False
    if in_col:
        col_ranges.append((float(c_start), float(w_bins - 1)))

    if not col_ranges:
        col_ranges = [(0.0, page_width)]

    rows_mapped: list[dict[int, str]] = [{} for _ in range(len(lines))]
    for row_i, seg_ln in frags:
        mid = (seg_ln.x0 + seg_ln.x1) / 2.0
        best_c = 0
        best_dist = float("inf")
        for c_i, (rx0, rx1) in enumerate(col_ranges):
            if rx0 - 2 <= mid <= rx1 + 2:
                best_c = c_i
                best_dist = 0.0
                break
            d = min(abs(mid - rx0), abs(mid - rx1))
            if d < best_dist:
                best_dist = d
                best_c = c_i
        cur = rows_mapped[row_i].get(best_c, "")
        txt = seg_ln.text.strip()
        rows_mapped[row_i][best_c] = f"{cur} {txt}".strip() if cur else txt

    return col_ranges, rows_mapped


def pdf_to_excel(pdf_path: Path, out_path: Path, mode: str = "smart") -> Path:
    """Convert PDF tables and page content cleanly into formatted .xlsx sheets with merged cells & numeric typing."""
    mode = (mode or "smart").lower().strip()
    if mode not in ("smart", "tables_only"):
        mode = "smart"

    wb = xlsxwriter.Workbook(str(out_path))
    fmt_cache: dict[tuple[Any, ...], Any] = {}

    def get_fmt(**kw: Any) -> Any:
        key = tuple(sorted(kw.items()))
        if key not in fmt_cache:
            fmt_cache[key] = wb.add_format(kw)
        return fmt_cache[key]

    sheet_count = 0
    used_sheet_names: set[str] = set()

    def unique_sheet(base_name: str) -> Any:
        nonlocal sheet_count
        sheet_count += 1
        base = re.sub(r"[\\/*?:\[\]]", "_", base_name)[:28] or f"Sheet{sheet_count}"
        name = base
        suffix = 2
        while name in used_sheet_names:
            name = f"{base[:25]}_{suffix}"
            suffix += 1
        used_sheet_names.add(name)
        ws = wb.add_worksheet(name)
        ws.fit_to_pages(1, 0)
        ws.set_margins(left=0.35, right=0.35, top=0.4, bottom=0.4)
        return ws

    def write_table_to_sheet(
        ws: Any,
        tbl: TableData,
        start_row: int,
        col_widths: dict[int, int],
    ) -> int:
        # Infer cell text, boldness, alignment, background fill
        for cell in tbl.cells:
            r0 = start_row + cell.row_start
            r1 = start_row + cell.row_end - 1
            c0 = cell.col_start
            c1 = cell.col_end - 1
            line_strs = [ln.text.strip() for ln in cell.lines if ln.text.strip()]
            raw_val = "\n".join(line_strs)
            val, num_fmt = _parse_excel_value(raw_val) if len(line_strs) <= 1 else (raw_val, None)

            is_header_row = cell.row_start == 0
            any_bold = is_header_row or any(rn.bold for ln in cell.lines for rn in ln.runs)
            align = "left"
            if cell.lines:
                align = cell.lines[0].align
            if isinstance(val, (int, float)) and align == "left":
                align = "right"

            fmt_kw: dict[str, Any] = {
                "border": 1,
                "text_wrap": True,
                "valign": "vcenter" if cell.rowspan > 1 else "top",
                "align": align,
            }
            if cell.border_hex and cell.border_hex not in ("FFFFFF",):
                fmt_kw["border_color"] = f"#{cell.border_hex}"
            if cell.bg_hex:
                fmt_kw["bg_color"] = f"#{cell.bg_hex}"
            elif is_header_row:
                fmt_kw["bg_color"] = "#E2E8F0"
            if any_bold:
                fmt_kw["bold"] = True
            if num_fmt:
                fmt_kw["num_format"] = num_fmt

            fmt = get_fmt(**fmt_kw)
            if r1 > r0 or c1 > c0:
                ws.merge_range(r0, c0, r1, c1, val, fmt)
            else:
                ws.write(r0, c0, val, fmt)

            if c0 == c1:
                max_line = max((len(s) for s in line_strs), default=4)
                col_widths[c0] = min(58, max(col_widths.get(c0, 10), max_line + 4))
            else:
                # Spread width modestly across merged columns
                per_col = max(10, int(math.ceil(max((len(s) for s in line_strs), default=8) / (c1 - c0 + 1))))
                for cc in range(c0, c1 + 1):
                    col_widths[cc] = min(58, max(col_widths.get(cc, 10), per_col + 2))

        # Dynamic row heights per row
        for rr in range(tbl.num_rows):
            row_cells = [c for c in tbl.cells if c.row_start == rr]
            max_lines = 1
            for rc in row_cells:
                lines_n = max(1, sum(max(1, len(ln.text) // 36 + 1) for ln in rc.lines) if rc.lines else 1)
                max_lines = max(max_lines, min(8, lines_n // max(1, rc.rowspan)))
            ws.set_row(start_row + rr, max(20, max_lines * 16 + 6))

        return start_row + tbl.num_rows

    with pymupdf.open(pdf_path) as mu_doc:
        for p_idx, page in enumerate(mu_doc, start=1):
            pw = float(page.rect.width)
            visible_drawings = [d for d in page.get_drawings() if _is_visible_drawing(d, page.rect)]
            underlines = _detect_underline_rects(page, visible_drawings)
            all_runs = _extract_raw_runs(page)
            tables = _extract_tables_clean(page, all_runs, visible_drawings, underlines)
            table_rects = [t.bbox for t in tables]

            if mode == "tables_only":
                for t_idx, tbl in enumerate(tables, start=1):
                    ws = unique_sheet(f"Page{p_idx}_T{t_idx}")
                    col_w: dict[int, int] = {}
                    write_table_to_sheet(ws, tbl, 0, col_w)
                    for ci, w in col_w.items():
                        ws.set_column(ci, ci, w)
                continue

            # SMART MODE: Preserve full page context + tables + borderless aligned rows in Y order
            body_runs = [
                r
                for r in all_runs
                if not any(_point_in_rect((r.x0 + r.x1) / 2.0, (r.y0 + r.y1) / 2.0, tr, pad=1.0) for tr in table_rects)
            ]
            lines = _group_runs_into_lines(body_runs, underlines, page_width=pw)
            if not tables and not lines:
                continue

            ws = unique_sheet(f"Page{p_idx}" if tables else f"Page{p_idx}_Data")
            col_widths: dict[int, int] = {}

            # Segment non-table lines into vertical groups relative to tables
            sorted_tables = sorted(tables, key=lambda t: t.bbox[1])
            events: list[tuple[str, Any]] = []
            li = 0
            for tbl in sorted_tables:
                before_lines: list[TextLine] = []
                while li < len(lines) and lines[li].y0 < tbl.bbox[1]:
                    before_lines.append(lines[li])
                    li += 1
                if before_lines:
                    events.append(("lines", before_lines))
                events.append(("table", tbl))
            if li < len(lines):
                events.append(("lines", lines[li:]))

            row_cursor = 0
            for kind, payload in events:
                if kind == "table":
                    if row_cursor > 0:
                        row_cursor += 1
                    row_cursor = write_table_to_sheet(ws, payload, row_cursor, col_widths)
                else:
                    grp_lines: list[TextLine] = payload
                    # Use X-column clustering only when rows form multi-column tabular layout
                    multi_col_rows = sum(1 for ln in grp_lines if len(_group_line_segments_by_tab(ln)) > 1)
                    if multi_col_rows >= 2 or (not tables and multi_col_rows >= 1):
                        _, mapped_rows = _cluster_borderless_columns(grp_lines, pw)
                        for ln, row_dict in zip(grp_lines, mapped_rows):
                            is_b = any(r.bold for r in ln.runs) or ln.dominant_size >= 14.0
                            for ci, txt in row_dict.items():
                                val, nf = _parse_excel_value(txt)
                                fmt_kw: dict[str, Any] = {"valign": "top"}
                                if is_b:
                                    fmt_kw["bold"] = True
                                if nf:
                                    fmt_kw["num_format"] = nf
                                ws.write(row_cursor, ci, val, get_fmt(**fmt_kw) if fmt_kw else None)
                                col_widths[ci] = min(58, max(col_widths.get(ci, 10), len(txt) + 4))
                            row_cursor += 1
                    else:
                        # Single-column metadata/headings & inline tab splits
                        for ln in grp_lines:
                            segs = _group_line_segments_by_tab(ln)
                            is_b = any(r.bold for r in ln.runs) or ln.dominant_size >= 14.0
                            for ci, seg in enumerate(segs):
                                txt = "".join(r.text for r in seg).strip()
                                val, nf = _parse_excel_value(txt)
                                fmt_kw = {"valign": "top"}
                                if is_b:
                                    fmt_kw["bold"] = True
                                if ln.dominant_size >= 15.0:
                                    fmt_kw["font_size"] = min(18, int(round(ln.dominant_size * 0.85)))
                                if nf:
                                    fmt_kw["num_format"] = nf
                                ws.write(row_cursor, ci, val, get_fmt(**fmt_kw))
                                col_widths[ci] = min(65, max(col_widths.get(ci, 12), len(txt) + 4))
                            row_cursor += 1

            for ci, w in col_widths.items():
                ws.set_column(ci, ci, w)

        if sheet_count == 0:
            ws = wb.add_worksheet("Empty")
            ws.write(0, 0, "No extractable tables or text found (try running PDF OCR first).")

    wb.close()
    return out_path
