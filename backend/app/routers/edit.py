"""Edit PDF router: visual edits, annotations, page numbering, crop, redaction, watermarks, forms."""

from __future__ import annotations

import json

from fastapi import APIRouter, File, Form, UploadFile

from ..core.storage import make_job_dir, save_upload
from ..services import edit as edit_svc
from ._common import file_download, raise_mapped_error

router = APIRouter(prefix="/api/edit", tags=["edit"])


@router.post("/apply")
async def edit_apply_endpoint(
    file: UploadFile = File(...),
    operations_json: str = Form(...),
):
    try:
        job_dir = make_job_dir("edit")
        src = await save_upload(file, job_dir)
        ops = json.loads(operations_json)
        out = job_dir / f"{src.stem}_edited.pdf"
        edit_svc.apply_visual_edits(src, out, ops)
        return file_download(out, out.name)
    except Exception as exc:
        raise_mapped_error(exc)


@router.post("/annotate")
async def annotate_endpoint(
    file: UploadFile = File(...),
    annotations_json: str = Form(...),
    flatten: bool = Form(default=False),
):
    try:
        job_dir = make_job_dir("annot")
        src = await save_upload(file, job_dir)
        anns = json.loads(annotations_json)
        out = job_dir / f"{src.stem}_annotated.pdf"
        edit_svc.apply_annotations(src, out, anns, flatten=flatten)
        return file_download(out, out.name)
    except Exception as exc:
        raise_mapped_error(exc)


@router.post("/number-pages")
async def number_pages_endpoint(
    file: UploadFile = File(...),
    position: str = Form(default="bottom-center"),
    pattern: str = Form(default="{n} / {total}"),
    start_number: int = Form(default=1),
    skip_first: bool = Form(default=False),
    font_size: float = Form(default=10.0),
    color_hex: str = Form(default="#334155"),
    margin_pt: float = Form(default=24.0),
    bates_prefix: str = Form(default=""),
):
    try:
        job_dir = make_job_dir("num")
        src = await save_upload(file, job_dir)
        out = job_dir / f"{src.stem}_numbered.pdf"
        edit_svc.number_pages(
            src,
            out,
            position=position,
            pattern=pattern,
            start_number=start_number,
            skip_first=skip_first,
            font_size=font_size,
            color_hex=color_hex,
            margin_pt=margin_pt,
            bates_prefix=bates_prefix,
        )
        return file_download(out, out.name)
    except Exception as exc:
        raise_mapped_error(exc)


@router.post("/crop")
async def crop_endpoint(
    file: UploadFile = File(...),
    crop_norm_json: str = Form(...),
    apply_to: str = Form(default="all"),
    pages_spec: str | None = Form(default=None),
):
    try:
        job_dir = make_job_dir("crop")
        src = await save_upload(file, job_dir)
        crop_norm = json.loads(crop_norm_json)
        out = job_dir / f"{src.stem}_cropped.pdf"
        edit_svc.crop_pdf(src, out, crop_norm=crop_norm, apply_to=apply_to, pages_spec=pages_spec)
        return file_download(out, out.name)
    except Exception as exc:
        raise_mapped_error(exc)


@router.post("/redact")
async def redact_endpoint(
    file: UploadFile = File(...),
    boxes_json: str = Form(default="[]"),
    keywords_json: str = Form(default="[]"),
    regex_json: str = Form(default="[]"),
    fill_color_hex: str = Form(default="#000000"),
    scrub_metadata: bool = Form(default=True),
):
    try:
        job_dir = make_job_dir("redact")
        src = await save_upload(file, job_dir)
        boxes = json.loads(boxes_json)
        keywords = json.loads(keywords_json)
        regexes = json.loads(regex_json)
        out = job_dir / f"{src.stem}_redacted.pdf"
        res = edit_svc.redact_pdf(
            src,
            out,
            boxes=boxes,
            keywords=keywords,
            regex_patterns=regexes,
            fill_color_hex=fill_color_hex,
            scrub_metadata=scrub_metadata,
        )
        headers = {
            "X-Redaction-Count": str(res["redaction_count"]),
            "Access-Control-Expose-Headers": "X-Redaction-Count",
        }
        return file_download(out, out.name, headers=headers)
    except Exception as exc:
        raise_mapped_error(exc)


@router.post("/watermark")
async def watermark_endpoint(
    file: UploadFile = File(...),
    text: str | None = Form(default=None),
    image: UploadFile | None = File(default=None),
    opacity: float = Form(default=0.25),
    angle: float = Form(default=45.0),
    font_size: int = Form(default=40),
    color_hex: str = Form(default="#64748b"),
    tile: bool = Form(default=False),
    overlay: bool = Form(default=True),
):
    try:
        job_dir = make_job_dir("wm")
        src = await save_upload(file, job_dir)
        img_path = await save_upload(image, job_dir, f"wm_{image.filename or 'logo.png'}") if image else None
        out = job_dir / f"{src.stem}_watermarked.pdf"
        edit_svc.watermark_pdf(
            src,
            out,
            text=text,
            image_path=img_path,
            opacity=opacity,
            angle=angle,
            font_size=font_size,
            color_hex=color_hex,
            tile=tile,
            overlay=overlay,
        )
        return file_download(out, out.name)
    except Exception as exc:
        raise_mapped_error(exc)


@router.post("/forms/fill")
async def forms_fill_endpoint(
    file: UploadFile = File(...),
    field_values_json: str = Form(default="{}"),
    flat_entries_json: str = Form(default="[]"),
    flatten: bool = Form(default=False),
):
    try:
        job_dir = make_job_dir("form")
        src = await save_upload(file, job_dir)
        fvals = json.loads(field_values_json)
        flats = json.loads(flat_entries_json)
        out = job_dir / f"{src.stem}_filled.pdf"
        edit_svc.fill_pdf_forms(src, out, field_values=fvals, flat_entries=flats, flatten=flatten)
        return file_download(out, out.name)
    except Exception as exc:
        raise_mapped_error(exc)
