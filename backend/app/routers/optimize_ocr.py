"""Compress, OCR, and PDF/A archival endpoints."""

from __future__ import annotations

from fastapi import APIRouter, File, Form, UploadFile
from fastapi.responses import JSONResponse

from ..core.storage import make_job_dir, save_upload
from ..services import optimize_ocr as opt_svc
from ._common import file_download, raise_mapped_error

router = APIRouter(prefix="/api", tags=["optimize_ocr"])


@router.post("/compress")
async def compress_endpoint(
    file: UploadFile = File(...),
    level: str = Form(default="recommended"),
    engine: str = Form(default="auto"),
):
    try:
        job_dir = make_job_dir("compress")
        src = await save_upload(file, job_dir)
        out = job_dir / f"{src.stem}_compressed.pdf"
        stats = opt_svc.compress_pdf(src, out, level=level, engine=engine)
        headers = {
            "X-Original-Bytes": str(stats["original_bytes"]),
            "X-Compressed-Bytes": str(stats["compressed_bytes"]),
            "X-Saved-Percent": str(stats["saved_percent"]),
            "X-Engine": str(stats["engine"]),
            "Access-Control-Expose-Headers": "X-Original-Bytes, X-Compressed-Bytes, X-Saved-Percent, X-Engine",
        }
        return file_download(out, out.name, headers=headers)
    except Exception as exc:
        raise_mapped_error(exc)


@router.post("/ocr")
async def ocr_endpoint(
    file: UploadFile = File(...),
    lang: str = Form(default="en-US"),
    dpi: int = Form(default=200),
    skip_existing_text: bool = Form(default=True),
    output_mode: str = Form(default="pdf"),
):
    try:
        job_dir = make_job_dir("ocr")
        src = await save_upload(file, job_dir)
        out = job_dir / f"{src.stem}_searchable.pdf"
        res = opt_svc.ocr_pdf(src, out, lang=lang, dpi=dpi, skip_existing_text=skip_existing_text)
        if output_mode == "json":
            return JSONResponse(res)
        if output_mode == "txt":
            txt_path = job_dir / f"{src.stem}_ocr.txt"
            txt_path.write_text(res["text"], encoding="utf-8")
            return file_download(txt_path, txt_path.name)
        headers = {
            "X-Engine": str(res["engine"]),
            "X-Page-Count": str(res["pages"]),
            "Access-Control-Expose-Headers": "X-Engine, X-Page-Count",
        }
        return file_download(out, out.name, headers=headers)
    except Exception as exc:
        raise_mapped_error(exc)


@router.post("/convert/pdfa")
async def pdfa_endpoint(
    file: UploadFile = File(...),
    level: str = Form(default="2b"),
):
    try:
        job_dir = make_job_dir("pdfa")
        src = await save_upload(file, job_dir)
        out = job_dir / f"{src.stem}_pdfa.pdf"
        info = opt_svc.convert_to_pdfa(src, out, level=level)
        headers = {
            "X-Engine": str(info["engine"]),
            "X-Conformance": str(info["conformance"]),
            "Access-Control-Expose-Headers": "X-Engine, X-Conformance",
        }
        return file_download(out, out.name, headers=headers)
    except Exception as exc:
        raise_mapped_error(exc)
