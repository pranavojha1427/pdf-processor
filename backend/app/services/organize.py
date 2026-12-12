"""PDF page organization operations: merge, split, rotate, delete, extract, and visual reorder plans."""

from __future__ import annotations

import zipfile
from pathlib import Path
from typing import Any

import pymupdf


def parse_page_ranges(spec: str | None, total_pages: int) -> list[int]:
    """Parse 1-based page range spec like '1-3, 5, 8-end' into ordered 0-based indices."""
    if total_pages <= 0:
        raise ValueError("PDF has no pages.")
    if not spec or not spec.strip() or spec.strip().lower() == "all":
        return list(range(total_pages))

    indices: list[int] = []
    for raw_part in spec.split(","):
        part = raw_part.strip().lower()
        if not part:
            continue
        if "-" in part:
            start_s, end_s = [p.strip() for p in part.split("-", 1)]
            start = 1 if start_s in ("start", "") else int(start_s)
            end = total_pages if end_s in ("end", "") else int(end_s)
            if start < 1 or end < 1 or start > total_pages or end > total_pages:
                raise ValueError(f"Page range '{raw_part}' is outside 1..{total_pages}.")
            step = 1 if start <= end else -1
            for p in range(start, end + step, step):
                indices.append(p - 1)
        else:
            p = total_pages if part == "end" else int(part)
            if p < 1 or p > total_pages:
                raise ValueError(f"Page number {p} is outside 1..{total_pages}.")
            indices.append(p - 1)

    if not indices:
        raise ValueError("No valid pages selected.")
    return indices


def merge_pdfs(pdf_paths: list[Path], out_path: Path, per_file_ranges: list[str] | None = None) -> Path:
    """Merge multiple PDFs into out_path, optionally slicing each file by range."""
    if not pdf_paths:
        raise ValueError("At least one PDF file is required to merge.")
    out_doc = pymupdf.open()
    try:
        for i, src_path in enumerate(pdf_paths):
            with pymupdf.open(src_path) as src:
                if src.needs_pass:
                    raise ValueError(f"'{src_path.name}' is encrypted. Unlock it before merging.")
                spec = per_file_ranges[i] if per_file_ranges and i < len(per_file_ranges) else None
                if spec and spec.strip():
                    for p_idx in parse_page_ranges(spec, len(src)):
                        out_doc.insert_pdf(src, from_page=p_idx, to_page=p_idx)
                else:
                    out_doc.insert_pdf(src)
        out_doc.save(out_path, garbage=3, deflate=True)
    finally:
        out_doc.close()
    return out_path


def split_pdf(
    pdf_path: Path,
    out_dir: Path,
    mode: str = "single_pages",
    ranges: str | None = None,
    chunk_size: int = 1,
) -> Path:
    """Split a PDF by single pages, fixed chunk size, or comma-separated range groups.

    Returns either a single PDF (if one group was requested) or a ZIP archive of PDFs.
    """
    out_dir.mkdir(parents=True, exist_ok=True)
    generated: list[Path] = []
    with pymupdf.open(pdf_path) as src:
        total = len(src)
        if total == 0:
            raise ValueError("Source PDF has 0 pages.")

        groups: list[tuple[str, list[int]]] = []
        if mode == "single_pages":
            groups = [(f"page_{i + 1}.pdf", [i]) for i in range(total)]
        elif mode == "every_n":
            n = max(1, int(chunk_size))
            for idx, start in enumerate(range(0, total, n), start=1):
                end = min(total, start + n)
                groups.append((f"part_{idx}_pages_{start + 1}-{end}.pdf", list(range(start, end))))
        elif mode == "ranges":
            if not ranges or not ranges.strip():
                raise ValueError("Provide page ranges (e.g. '1-3; 4-6' or '1-3,5').")
            raw_groups = [g.strip() for g in ranges.split(";") if g.strip()]
            for idx, grp in enumerate(raw_groups, start=1):
                idxs = parse_page_ranges(grp, total)
                groups.append((f"split_{idx}.pdf", idxs))
        else:
            raise ValueError(f"Unsupported split mode: {mode}")

        for filename, page_idxs in groups:
            dest = out_dir / filename
            part_doc = pymupdf.open()
            try:
                for p_idx in page_idxs:
                    part_doc.insert_pdf(src, from_page=p_idx, to_page=p_idx)
                part_doc.save(dest, garbage=2, deflate=True)
            finally:
                part_doc.close()
            generated.append(dest)

    if len(generated) == 1:
        return generated[0]

    zip_path = out_dir / f"{pdf_path.stem}_split.zip"
    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as zf:
        for item in generated:
            zf.write(item, arcname=item.name)
    return zip_path


def rotate_pdf(
    pdf_path: Path,
    out_path: Path,
    angle: int = 90,
    pages_spec: str | None = None,
    per_page_angles: dict[int, int] | None = None,
) -> Path:
    """Rotate selected pages (relative delta) or apply explicit per-page rotation deltas."""
    with pymupdf.open(pdf_path) as doc:
        if per_page_angles:
            for page_no, delta in per_page_angles.items():
                if 1 <= page_no <= len(doc):
                    page = doc[page_no - 1]
                    page.set_rotation((page.rotation + int(delta)) % 360)
        else:
            targets = parse_page_ranges(pages_spec, len(doc))
            for idx in targets:
                page = doc[idx]
                page.set_rotation((page.rotation + int(angle)) % 360)
        doc.save(out_path, garbage=2, deflate=True)
    return out_path


def delete_pages(pdf_path: Path, out_path: Path, pages_spec: str) -> Path:
    """Delete specified 1-based pages from a PDF while ensuring at least one page remains."""
    with pymupdf.open(pdf_path) as doc:
        total = len(doc)
        to_delete = sorted(set(parse_page_ranges(pages_spec, total)), reverse=True)
        if len(to_delete) >= total:
            raise ValueError("Cannot delete all pages from a PDF.")
        for idx in to_delete:
            doc.delete_page(idx)
        doc.save(out_path, garbage=3, deflate=True)
    return out_path


def extract_pages(pdf_path: Path, out_dir: Path, pages_spec: str, separate: bool = False) -> Path:
    """Extract chosen pages into a single new PDF or individual PDFs packed in a ZIP."""
    out_dir.mkdir(parents=True, exist_ok=True)
    with pymupdf.open(pdf_path) as src:
        indices = parse_page_ranges(pages_spec, len(src))
        if not separate:
            out_path = out_dir / f"{pdf_path.stem}_extracted.pdf"
            out_doc = pymupdf.open()
            try:
                for idx in indices:
                    out_doc.insert_pdf(src, from_page=idx, to_page=idx)
                out_doc.save(out_path, garbage=3, deflate=True)
            finally:
                out_doc.close()
            return out_path

        zip_path = out_dir / f"{pdf_path.stem}_extracted_pages.zip"
        with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as zf:
            for pos, idx in enumerate(indices, start=1):
                single = out_dir / f"page_{idx + 1}_{pos}.pdf"
                pdoc = pymupdf.open()
                try:
                    pdoc.insert_pdf(src, from_page=idx, to_page=idx)
                    pdoc.save(single, deflate=True)
                finally:
                    pdoc.close()
                zf.write(single, arcname=f"page_{idx + 1}.pdf")
        return zip_path


def apply_organize_plan(pdf_paths: list[Path], out_path: Path, plan_items: list[dict[str, Any]]) -> Path:
    """Assemble a custom PDF from an ordered list of page operations across one or more source PDFs.

    Each item is either:
      - {"sourceIndex": 0, "pageNumber": 2, "rotation": 90}
      - {"blank": True, "width": 595, "height": 842}
    """
    if not plan_items:
        raise ValueError("Organize plan contains no pages.")

    opened_docs = [pymupdf.open(p) for p in pdf_paths]
    out_doc = pymupdf.open()
    try:
        for item in plan_items:
            if item.get("blank"):
                w = float(item.get("width", 595))
                h = float(item.get("height", 842))
                out_doc.new_page(width=w, height=h)
                continue

            src_idx = int(item.get("sourceIndex", 0))
            page_num = int(item["pageNumber"])
            rot_delta = int(item.get("rotation", 0))

            if src_idx < 0 or src_idx >= len(opened_docs):
                raise ValueError(f"Invalid sourceIndex {src_idx} in organize plan.")
            src_doc = opened_docs[src_idx]
            if page_num < 1 or page_num > len(src_doc):
                raise ValueError(f"Invalid pageNumber {page_num} for source {src_idx}.")

            out_doc.insert_pdf(src_doc, from_page=page_num - 1, to_page=page_num - 1)
            if rot_delta % 360 != 0:
                new_page = out_doc[-1]
                new_page.set_rotation((new_page.rotation + rot_delta) % 360)

        out_doc.save(out_path, garbage=3, deflate=True)
    finally:
        out_doc.close()
        for d in opened_docs:
            d.close()
    return out_path
