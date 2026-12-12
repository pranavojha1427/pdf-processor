"""PDF <-> Image and webcam/photo document scanner endpoints."""

from __future__ import annotations

import json

from fastapi import APIRouter, File, Form, UploadFile

from ..core.storage import make_job_dir, save_upload
from ..services import images as img_svc
from ._common import file_download, raise_mapped_error

router = APIRouter(prefix="/api/images", tags=["images"])


@router.post("/pdf-to-jpg")
async def pdf_to_jpg_endpoint(
    file: UploadFile = File(...),
    dpi: int = Form(default=150),
    quality: int = Form(default=90),
    pages_spec: str | None = Form(default=None),
):
    try:
        job_dir = make_job_dir("p2jpg")
        src = await save_upload(file, job_dir)
        result = img_svc.pdf_to_images(src, job_dir / "out", fmt="jpg", dpi=dpi, quality=quality, pages_spec=pages_spec)
        return file_download(result, result.name)
    except Exception as exc:
        raise_mapped_error(exc)


@router.post("/pdf-to-png")
async def pdf_to_png_endpoint(
    file: UploadFile = File(...),
    dpi: int = Form(default=150),
    pages_spec: str | None = Form(default=None),
    transparent: bool = Form(default=False),
):
    try:
        job_dir = make_job_dir("p2png")
        src = await save_upload(file, job_dir)
        result = img_svc.pdf_to_images(
            src, job_dir / "out", fmt="png", dpi=dpi, pages_spec=pages_spec, transparent=transparent
        )
        return file_download(result, result.name)
    except Exception as exc:
        raise_mapped_error(exc)


@router.post("/to-pdf")
async def images_to_pdf_endpoint(
    files: list[UploadFile] = File(...),
    page_size: str = Form(default="fit"),
    orientation: str = Form(default="auto"),
    margin_pt: float = Form(default=20.0),
):
    try:
        job_dir = make_job_dir("img2pdf")
        saved = [await save_upload(f, job_dir, f"{i:03d}_{f.filename or 'image.jpg'}") for i, f in enumerate(files)]
        out = job_dir / "images.pdf"
        img_svc.images_to_pdf(saved, out, page_size=page_size, orientation=orientation, margin_pt=margin_pt)
        return file_download(out, "images.pdf")
    except Exception as exc:
        raise_mapped_error(exc)


@router.post("/scan-process")
async def scan_process_endpoint(
    files: list[UploadFile] = File(...),
    options_json: str | None = Form(default=None),
    page_size: str = Form(default="a4"),
):
    try:
        job_dir = make_job_dir("scan")
        saved = [await save_upload(f, job_dir, f"{i:03d}_{f.filename or 'scan.jpg'}") for i, f in enumerate(files)]
        opts = json.loads(options_json) if options_json else []
        items = []
        for idx, p in enumerate(saved):
            item_opt = opts[idx] if idx < len(opts) else {}
            items.append(
                {
                    "path": p,
                    "quad_norm": item_opt.get("quad_norm"),
                    "filter": item_opt.get("filter", "enhance"),
                    "auto_crop": item_opt.get("auto_crop", True),
                }
            )
        out = job_dir / "scanned_document.pdf"
        img_svc.scan_process_images(items, out, page_size=page_size)
        return file_download(out, "scanned_document.pdf")
    except Exception as exc:
        raise_mapped_error(exc)
