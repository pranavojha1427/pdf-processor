"""Organize PDF router: merge, split, rotate, delete, extract, and visual organize plans."""

from __future__ import annotations

import json
from pathlib import Path

from fastapi import APIRouter, File, Form, UploadFile

from ..core.storage import make_job_dir, save_upload
from ..services import organize as org_svc
from ._common import file_download, raise_mapped_error

router = APIRouter(prefix="/api/organize", tags=["organize"])


@router.post("/merge")
async def merge_endpoint(
    files: list[UploadFile] = File(...),
    ranges_json: str | None = Form(default=None),
):
    try:
        job_dir = make_job_dir("merge")
        saved = [await save_upload(f, job_dir, f"{i:03d}_{f.filename or 'doc.pdf'}") for i, f in enumerate(files)]
        ranges = json.loads(ranges_json) if ranges_json else None
        out = job_dir / "merged.pdf"
        org_svc.merge_pdfs(saved, out, per_file_ranges=ranges)
        return file_download(out, "merged.pdf")
    except Exception as exc:
        raise_mapped_error(exc)


@router.post("/split")
async def split_endpoint(
    file: UploadFile = File(...),
    mode: str = Form(default="single_pages"),
    ranges: str | None = Form(default=None),
    chunk_size: int = Form(default=1),
):
    try:
        job_dir = make_job_dir("split")
        src = await save_upload(file, job_dir)
        out_dir = job_dir / "out"
        result = org_svc.split_pdf(src, out_dir, mode=mode, ranges=ranges, chunk_size=chunk_size)
        return file_download(result, result.name)
    except Exception as exc:
        raise_mapped_error(exc)


@router.post("/rotate")
async def rotate_endpoint(
    file: UploadFile = File(...),
    angle: int = Form(default=90),
    pages_spec: str | None = Form(default=None),
    per_page_json: str | None = Form(default=None),
):
    try:
        job_dir = make_job_dir("rotate")
        src = await save_upload(file, job_dir)
        per_page = None
        if per_page_json:
            raw = json.loads(per_page_json)
            per_page = {int(k): int(v) for k, v in raw.items()}
        out = job_dir / f"{Path(src.name).stem}_rotated.pdf"
        org_svc.rotate_pdf(src, out, angle=angle, pages_spec=pages_spec, per_page_angles=per_page)
        return file_download(out, out.name)
    except Exception as exc:
        raise_mapped_error(exc)


@router.post("/delete")
async def delete_pages_endpoint(
    file: UploadFile = File(...),
    pages_spec: str = Form(...),
):
    try:
        job_dir = make_job_dir("del")
        src = await save_upload(file, job_dir)
        out = job_dir / f"{src.stem}_edited.pdf"
        org_svc.delete_pages(src, out, pages_spec=pages_spec)
        return file_download(out, out.name)
    except Exception as exc:
        raise_mapped_error(exc)


@router.post("/extract")
async def extract_pages_endpoint(
    file: UploadFile = File(...),
    pages_spec: str = Form(...),
    separate: bool = Form(default=False),
):
    try:
        job_dir = make_job_dir("extract")
        src = await save_upload(file, job_dir)
        result = org_svc.extract_pages(src, job_dir / "out", pages_spec=pages_spec, separate=separate)
        return file_download(result, result.name)
    except Exception as exc:
        raise_mapped_error(exc)


@router.post("/plan")
async def organize_plan_endpoint(
    files: list[UploadFile] = File(...),
    plan_json: str = Form(...),
):
    try:
        job_dir = make_job_dir("org_plan")
        saved = [await save_upload(f, job_dir, f"{i:03d}_{f.filename or 'doc.pdf'}") for i, f in enumerate(files)]
        plan = json.loads(plan_json)
        out = job_dir / "organized.pdf"
        org_svc.apply_organize_plan(saved, out, plan)
        return file_download(out, "organized.pdf")
    except Exception as exc:
        raise_mapped_error(exc)
