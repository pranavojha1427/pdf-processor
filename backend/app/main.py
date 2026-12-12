"""FastAPI application entrypoint serving all 45 active PDF tools + static ES-module frontend."""

from __future__ import annotations

import asyncio
import json
import os
import shutil
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

if not (os.getenv("VERCEL") or os.getenv("VERCEL_ENV")):
    for _env_file in (Path(__file__).resolve().parents[2] / ".env.local", Path(__file__).resolve().parents[2] / ".env"):
        if _env_file.is_file():
            for _line in _env_file.read_text(encoding="utf-8").splitlines():
                _s = _line.strip()
                if not _s or _s.startswith("#") or "=" not in _s:
                    continue
                _k, _v = _s.split("=", 1)
                os.environ.setdefault(_k.strip(), _v.strip().strip('"').strip("'"))

from .core.blob_relay import delete_blobs, stream_blob_to_file, validate_blob_url
from .core.config import FRONTEND_DIR
from .core.storage import (
    cleanup_expired_jobs,
    ensure_tmp_headroom,
    init_db,
    make_job_dir,
    reset_blob_stage,
    sanitize_filename,
    set_blob_stage,
)
from .routers import ai, convert, edit, images, optimize_ocr, organize, security, share, system


async def _periodic_cleanup() -> None:
    while True:
        await asyncio.sleep(900)
        try:
            cleanup_expired_jobs()
        except Exception:
            pass


@asynccontextmanager
async def lifespan(_app: FastAPI):
    init_db()
    cleanup_expired_jobs()
    task = asyncio.create_task(_periodic_cleanup())
    try:
        yield
    finally:
        task.cancel()


app = FastAPI(
    title="Free Local PDF Suite",
    description="Open-source, local-first all-in-one PDF processing platform.",
    version="1.0.0",
    lifespan=lifespan,
)


@app.middleware("http")
async def blob_relay_middleware(request: Request, call_next):
    raw_header = request.headers.get("x-blob-inputs")
    if not raw_header:
        return await call_next(request)

    try:
        items = json.loads(raw_header)
    except Exception:
        return JSONResponse(status_code=400, content={"detail": "Invalid X-Blob-Inputs header."})

    if not isinstance(items, list) or len(items) > 20:
        return JSONResponse(status_code=400, content={"detail": "Invalid or oversized blob manifest."})

    stage_dir = make_job_dir("blobstage")
    uploaded_urls: list[str] = []
    stage_map: dict[str, dict[str, object]] = {}
    token = None
    try:
        ensure_tmp_headroom(exclude_dir=stage_dir)
        for idx, item in enumerate(items):
            if not isinstance(item, dict):
                raise ValueError("Invalid blob input entry.")
            stub = str(item.get("stub") or "")
            raw_url = str(item.get("url") or "")
            orig_name = sanitize_filename(str(item.get("filename") or "upload.bin"), "upload.bin")
            if not stub or not raw_url:
                raise ValueError("Blob manifest entry missing stub or url.")
            safe_url = validate_blob_url(raw_url)
            uploaded_urls.append(safe_url)
            dest = stage_dir / f"{idx:02d}_{orig_name}"
            await stream_blob_to_file(safe_url, dest)
            stage_map[stub] = {"path": dest, "filename": orig_name}

        token = set_blob_stage(stage_map)
        return await call_next(request)
    except Exception as exc:
        status_code = getattr(exc, "status_code", None)
        detail = getattr(exc, "detail", str(exc))
        return JSONResponse(
            status_code=status_code if isinstance(status_code, int) else 400,
            content={"detail": detail},
        )
    finally:
        if token is not None:
            reset_blob_stage(token)
        shutil.rmtree(stage_dir, ignore_errors=True)
        if uploaded_urls:
            await delete_blobs(uploaded_urls)

_extra_origins = [o.strip() for o in os.getenv("PDF_SUITE_ALLOWED_ORIGINS", "").split(",") if o.strip()]
app.add_middleware(
    CORSMiddleware,
    allow_origins=[
        "http://127.0.0.1:8000",
        "http://localhost:8000",
        "http://localhost:5173",
        "https://pranavojha1427.github.io",
        *_extra_origins,
    ],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

for _router in (
    system.router,
    ai.router,
    organize.router,
    optimize_ocr.router,
    images.router,
    convert.router,
    edit.router,
    security.router,
    share.router,
):
    app.include_router(_router)

if (FRONTEND_DIR / "css").exists():
    app.mount("/css", StaticFiles(directory=FRONTEND_DIR / "css"), name="css")
if (FRONTEND_DIR / "js").exists():
    app.mount("/js", StaticFiles(directory=FRONTEND_DIR / "js"), name="js")


@app.get("/", include_in_schema=False)
def serve_spa():
    index_path = FRONTEND_DIR / "index.html"
    if index_path.exists():
        return FileResponse(index_path, media_type="text/html")
    return {"message": "Free Local PDF Suite API running. Frontend files not found."}
