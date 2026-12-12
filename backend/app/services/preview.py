"""PDF preview session management: page rendering, text block/span lookup, search, and form inspection."""

from __future__ import annotations

import json
import uuid
from pathlib import Path
from typing import Any

import pymupdf

from ..core.config import JOBS_DIR
from ..core.storage import sanitize_filename


def _session_dir(session_id: str) -> Path:
    safe_id = sanitize_filename(session_id, "")
    if not safe_id.startswith("preview_"):
        raise ValueError("Invalid preview session ID.")
    path = (JOBS_DIR / safe_id).resolve()
    if not path.is_relative_to(JOBS_DIR.resolve()) or not path.exists():
        raise FileNotFoundError("Preview session expired or not found.")
    return path


def get_session_pdf_path(session_id: str) -> Path:
    """Return the stored PDF path for an existing preview session."""
    sdir = _session_dir(session_id)
    pdf_path = sdir / "document.pdf"
    if not pdf_path.exists():
        raise FileNotFoundError("Preview PDF not found.")
    return pdf_path


def create_preview_session(pdf_path: Path, original_name: str, password: str | None = None) -> dict[str, Any]:
    """Create a cached preview session directory and return document structure metadata."""
    session_id = f"preview_{uuid.uuid4().hex[:12]}"
    sdir = JOBS_DIR / session_id
    sdir.mkdir(parents=True, exist_ok=True)
    target = sdir / "document.pdf"
    target.write_bytes(pdf_path.read_bytes())

    with pymupdf.open(target) as doc:
        needs_pass = doc.needs_pass
        if needs_pass:
            if not password or not doc.authenticate(password):
                raise ValueError("PDF is password-protected. Provide the password to inspect it.")
            # Save unlocked copy for preview rendering within this temporary session
            unlocked = sdir / "unlocked.pdf"
            doc.save(unlocked)
            target.write_bytes(unlocked.read_bytes())
            unlocked.unlink(missing_ok=True)

    with pymupdf.open(target) as doc:
        pages = []
        for idx, page in enumerate(doc):
            rect = page.rect
            pages.append(
                {
                    "page_number": idx + 1,
                    "width_pt": round(float(rect.width), 2),
                    "height_pt": round(float(rect.height), 2),
                    "rotation": int(page.rotation),
                }
            )
        toc = [{"level": lvl, "title": title, "page": pno} for lvl, title, pno in doc.get_toc()]
        info = {
            "session_id": session_id,
            "filename": original_name,
            "page_count": len(doc),
            "pages": pages,
            "toc": toc,
            "metadata": doc.metadata or {},
        }
        (sdir / "meta.json").write_text(json.dumps(info), encoding="utf-8")
        return info


def render_page_png(session_id: str, page_number: int, dpi: int = 120) -> Path:
    """Render and cache a single PDF page to PNG at the requested DPI."""
    dpi = max(48, min(300, dpi))
    sdir = _session_dir(session_id)
    cache_path = sdir / f"p_{page_number}_dpi_{dpi}.png"
    if cache_path.exists():
        return cache_path

    pdf_path = get_session_pdf_path(session_id)
    with pymupdf.open(pdf_path) as doc:
        if page_number < 1 or page_number > len(doc):
            raise ValueError(f"Page number {page_number} out of range (1..{len(doc)}).")
        page = doc[page_number - 1]
        pix = page.get_pixmap(dpi=dpi, alpha=False)
        pix.save(cache_path)
    return cache_path


def inspect_page(session_id: str, page_number: int) -> dict[str, Any]:
    """Extract normalized text blocks/spans, AcroForm widgets, and existing annotations for a page."""
    pdf_path = get_session_pdf_path(session_id)
    with pymupdf.open(pdf_path) as doc:
        if page_number < 1 or page_number > len(doc):
            raise ValueError(f"Page number {page_number} out of range.")
        page = doc[page_number - 1]
        rect = page.rect
        w = max(float(rect.width), 1.0)
        h = max(float(rect.height), 1.0)

        blocks_out = []
        raw_dict = page.get_text("dict")
        for block in raw_dict.get("blocks", []):
            if block.get("type") != 0:
                continue
            for line in block.get("lines", []):
                line_text = "".join(s.get("text", "") for s in line.get("spans", []))
                if not line_text.strip():
                    continue
                bx0, by0, bx1, by1 = line["bbox"]
                blocks_out.append(
                    {
                        "text": line_text,
                        "bbox_norm": [
                            round(bx0 / w, 5),
                            round(by0 / h, 5),
                            round(bx1 / w, 5),
                            round(by1 / h, 5),
                        ],
                    }
                )

        widgets_out = []
        for widget in page.widgets() or []:
            wr = widget.rect
            widgets_out.append(
                {
                    "field_name": widget.field_name,
                    "field_label": widget.field_label or widget.field_name,
                    "field_type": widget.field_type_string,
                    "value": widget.field_value,
                    "choice_values": list(widget.choice_values or []),
                    "bbox_norm": [
                        round(wr.x0 / w, 5),
                        round(wr.y0 / h, 5),
                        round(wr.x1 / w, 5),
                        round(wr.y1 / h, 5),
                    ],
                }
            )

        return {
            "page_number": page_number,
            "width_pt": round(w, 2),
            "height_pt": round(h, 2),
            "lines": blocks_out,
            "widgets": widgets_out,
        }


def search_session_text(session_id: str, query: str) -> list[dict[str, Any]]:
    """Search for text occurrences across all pages and return normalized hit rects."""
    q = query.strip()
    if not q:
        return []
    pdf_path = get_session_pdf_path(session_id)
    hits: list[dict[str, Any]] = []
    with pymupdf.open(pdf_path) as doc:
        for idx, page in enumerate(doc):
            w = max(float(page.rect.width), 1.0)
            h = max(float(page.rect.height), 1.0)
            rects = page.search_for(q)
            if rects:
                hits.append(
                    {
                        "page_number": idx + 1,
                        "count": len(rects),
                        "rects_norm": [
                            [round(r.x0 / w, 5), round(r.y0 / h, 5), round(r.x1 / w, 5), round(r.y1 / h, 5)]
                            for r in rects
                        ],
                    }
                )
    return hits
