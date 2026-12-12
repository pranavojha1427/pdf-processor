"""Local/LAN expiring share links router."""

from __future__ import annotations

from fastapi import APIRouter, File, Form, Request, UploadFile

from ..core.storage import make_job_dir, save_upload
from ..services import share as share_svc
from ._common import file_download, raise_mapped_error

router = APIRouter(prefix="/api/share", tags=["share"])


@router.post("/create")
async def create_share_endpoint(
    request: Request,
    file: UploadFile = File(...),
    expires_minutes: int = Form(default=120),
    pin: str | None = Form(default=None),
    max_downloads: int | None = Form(default=None),
):
    try:
        job_dir = make_job_dir("share_up")
        src = await save_upload(file, job_dir)
        info = share_svc.create_share(
            src,
            file.filename or "shared.pdf",
            expires_minutes=expires_minutes,
            pin=pin,
            max_downloads=max_downloads,
        )
        base_url = str(request.base_url).rstrip("/")
        info["share_url"] = f"{base_url}/#/share/{info['token']}"
        info["direct_download_url"] = f"{base_url}/api/share/{info['token']}/download"
        return info
    except Exception as exc:
        raise_mapped_error(exc)


@router.get("/{token}")
def share_info_endpoint(token: str) -> dict:
    try:
        return share_svc.get_share_metadata(token)
    except Exception as exc:
        raise_mapped_error(exc)


@router.get("/{token}/download")
def share_download_get(token: str, pin: str | None = None):
    try:
        path, fname = share_svc.resolve_share_download(token, pin=pin)
        return file_download(path, fname)
    except Exception as exc:
        raise_mapped_error(exc)


@router.post("/{token}/download")
def share_download_post(token: str, pin: str | None = Form(default=None)):
    try:
        path, fname = share_svc.resolve_share_download(token, pin=pin)
        return file_download(path, fname)
    except Exception as exc:
        raise_mapped_error(exc)
