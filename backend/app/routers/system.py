"""System health, capabilities probe, and PDF preview session endpoints."""

from __future__ import annotations

from fastapi import APIRouter, File, Form, Query, UploadFile
from fastapi.responses import FileResponse
from pydantic import BaseModel

from ..core.blob_relay import issue_client_upload_token
from ..core.capabilities import get_capabilities
from ..core.storage import make_job_dir, save_upload
from ..services import preview as preview_svc
from ._common import raise_mapped_error

router = APIRouter(prefix="/api", tags=["system"])


class BlobTokenRequest(BaseModel):
    filename: str
    sizeBytes: int = 0


@router.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


@router.get("/capabilities")
def capabilities(refresh: bool = Query(default=False)) -> dict:
    return get_capabilities(refresh=refresh)


@router.post("/blob/token")
def create_blob_token(payload: BlobTokenRequest) -> dict:
    try:
        return issue_client_upload_token(payload.filename, size_bytes=payload.sizeBytes)
    except Exception as exc:
        raise_mapped_error(exc)


@router.post("/preview/session")
async def create_preview(
    file: UploadFile = File(...),
    password: str | None = Form(default=None),
) -> dict:
    try:
        job_dir = make_job_dir("pre_up")
        saved = await save_upload(file, job_dir, "input.pdf")
        return preview_svc.create_preview_session(saved, file.filename or "document.pdf", password=password)
    except Exception as exc:
        raise_mapped_error(exc)


@router.get("/preview/{session_id}/page/{page_number}")
def get_preview_page(
    session_id: str,
    page_number: int,
    dpi: int = Query(default=120, ge=48, le=300),
) -> FileResponse:
    try:
        png_path = preview_svc.render_page_png(session_id, page_number, dpi=dpi)
        return FileResponse(png_path, media_type="image/png")
    except Exception as exc:
        raise_mapped_error(exc)


@router.get("/preview/{session_id}/inspect/{page_number}")
def inspect_preview_page(session_id: str, page_number: int) -> dict:
    try:
        return preview_svc.inspect_page(session_id, page_number)
    except Exception as exc:
        raise_mapped_error(exc)


@router.get("/preview/{session_id}/search")
def search_preview(session_id: str, q: str = Query(default="")) -> dict:
    try:
        return {"query": q, "hits": preview_svc.search_session_text(session_id, q)}
    except Exception as exc:
        raise_mapped_error(exc)


@router.get("/preview/{session_id}/pdf")
def get_preview_pdf(session_id: str) -> FileResponse:
    try:
        pdf_path = preview_svc.get_session_pdf_path(session_id)
        return FileResponse(pdf_path, media_type="application/pdf")
    except Exception as exc:
        raise_mapped_error(exc)
