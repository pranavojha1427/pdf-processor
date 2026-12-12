"""Shared router helpers for consistent error mapping and downloadable file responses."""

from __future__ import annotations

import mimetypes
import os
import shutil
from pathlib import Path
from urllib.parse import quote

from fastapi import HTTPException
from fastapi.responses import FileResponse, StreamingResponse

from ..core.config import JOBS_DIR


def _guess_media_type(fname: str) -> str:
    low = fname.lower()
    if low.endswith(".pdf"):
        return "application/pdf"
    if low.endswith(".zip"):
        return "application/zip"
    if low.endswith(".docx"):
        return "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
    if low.endswith(".xlsx"):
        return "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    if low.endswith(".pptx"):
        return "application/vnd.openxmlformats-officedocument.presentationml.presentation"
    media_type, _ = mimetypes.guess_type(fname)
    return media_type or "application/octet-stream"


def file_download(
    path: Path,
    download_name: str | None = None,
    headers: dict[str, str] | None = None,
) -> FileResponse | StreamingResponse:
    """Return a FileResponse or StreamingResponse (streamed for large/cloud downloads)."""
    fname = download_name or path.name
    media_type = _guess_media_type(fname)
    is_cloud = bool(os.getenv("VERCEL") or os.getenv("VERCEL_ENV"))
    size = path.stat().st_size if path.exists() else 0

    if is_cloud or size > 2_000_000:
        ascii_name = fname.encode("ascii", "ignore").decode("ascii").replace('"', "") or "download"
        resp_headers = {
            **(headers or {}),
            "Content-Disposition": f"attachment; filename=\"{ascii_name}\"; filename*=UTF-8''{quote(fname)}",
        }

        def _iterfile():
            try:
                with path.open("rb") as fh:
                    while chunk := fh.read(65536):
                        yield chunk
            finally:
                if is_cloud:
                    try:
                        if path.parent.resolve().is_relative_to(JOBS_DIR.resolve()):
                            shutil.rmtree(path.parent, ignore_errors=True)
                    except OSError:
                        pass

        return StreamingResponse(_iterfile(), media_type=media_type, headers=resp_headers)

    return FileResponse(
        path=path,
        media_type=media_type,
        filename=fname,
        headers=headers or {},
    )


def raise_mapped_error(exc: Exception) -> None:
    """Convert service-layer exceptions into clean HTTPException responses."""
    if isinstance(exc, HTTPException):
        raise exc
    if isinstance(exc, FileNotFoundError):
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    if isinstance(exc, PermissionError):
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    if isinstance(exc, ValueError):
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if isinstance(exc, RuntimeError):
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    raise HTTPException(status_code=500, detail=f"Processing failed: {exc}") from exc
