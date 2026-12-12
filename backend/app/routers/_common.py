"""Shared router helpers for consistent error mapping and downloadable file responses."""

from __future__ import annotations

import mimetypes
from pathlib import Path

from fastapi import HTTPException
from fastapi.responses import FileResponse


def file_download(path: Path, download_name: str | None = None, headers: dict[str, str] | None = None) -> FileResponse:
    """Return a FileResponse with clean MIME type and downloadable filename."""
    fname = download_name or path.name
    media_type, _ = mimetypes.guess_type(fname)
    if fname.lower().endswith(".pdf"):
        media_type = "application/pdf"
    elif fname.lower().endswith(".zip"):
        media_type = "application/zip"
    elif fname.lower().endswith(".docx"):
        media_type = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
    elif fname.lower().endswith(".xlsx"):
        media_type = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    elif fname.lower().endswith(".pptx"):
        media_type = "application/vnd.openxmlformats-officedocument.presentationml.presentation"

    return FileResponse(
        path=path,
        media_type=media_type or "application/octet-stream",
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
