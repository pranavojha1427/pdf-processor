"""FastAPI application entrypoint serving all 45 active PDF tools + static ES-module frontend."""

from __future__ import annotations

import asyncio
import os
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from .core.config import FRONTEND_DIR
from .core.storage import cleanup_expired_jobs, init_db
from .routers import convert, edit, images, optimize_ocr, organize, security, share, system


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
