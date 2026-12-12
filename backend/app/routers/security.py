"""Security, signing, and self-hosted signature request endpoints."""

from __future__ import annotations

import json
from pathlib import Path

from fastapi import APIRouter, File, Form, Request, UploadFile

from ..core.storage import make_job_dir, save_upload
from ..services import security_sign as sec_svc
from ._common import file_download, raise_mapped_error

router = APIRouter(prefix="/api", tags=["security_sign"])


@router.post("/security/protect")
async def protect_endpoint(
    file: UploadFile = File(...),
    user_password: str = Form(default=""),
    owner_password: str = Form(default=""),
    allow_print: bool = Form(default=True),
    allow_copy: bool = Form(default=True),
    allow_modify: bool = Form(default=False),
):
    try:
        job_dir = make_job_dir("protect")
        src = await save_upload(file, job_dir)
        out = job_dir / f"{src.stem}_protected.pdf"
        sec_svc.protect_pdf(
            src,
            out,
            user_password=user_password,
            owner_password=owner_password,
            allow_print=allow_print,
            allow_copy=allow_copy,
            allow_modify=allow_modify,
        )
        return file_download(out, out.name)
    except Exception as exc:
        raise_mapped_error(exc)


@router.post("/security/unlock")
async def unlock_endpoint(
    file: UploadFile = File(...),
    password: str = Form(default=""),
):
    try:
        job_dir = make_job_dir("unlock")
        src = await save_upload(file, job_dir)
        out = job_dir / f"{src.stem}_unlocked.pdf"
        sec_svc.unlock_pdf(src, out, password=password)
        return file_download(out, out.name)
    except Exception as exc:
        raise_mapped_error(exc)


@router.post("/security/flatten")
async def flatten_endpoint(
    file: UploadFile = File(...),
    flatten_annots: bool = Form(default=True),
    flatten_widgets: bool = Form(default=True),
):
    try:
        job_dir = make_job_dir("flatten")
        src = await save_upload(file, job_dir)
        out = job_dir / f"{src.stem}_flattened.pdf"
        sec_svc.flatten_pdf(src, out, flatten_annots=flatten_annots, flatten_widgets=flatten_widgets)
        return file_download(out, out.name)
    except Exception as exc:
        raise_mapped_error(exc)


@router.post("/sign/apply")
async def sign_apply_endpoint(
    file: UploadFile = File(...),
    placements_json: str = Form(default="[]"),
    remove_bg: bool = Form(default=True),
    add_crypto_signature: bool = Form(default=False),
    signer_name: str = Form(default="Local Signer"),
    cert_pfx: UploadFile | None = File(default=None),
    cert_password: str | None = Form(default=None),
):
    try:
        job_dir = make_job_dir("sign")
        src = await save_upload(file, job_dir)
        placements = json.loads(placements_json)
        pfx_bytes = await cert_pfx.read() if cert_pfx else None
        out = job_dir / f"{src.stem}_signed.pdf"
        info = sec_svc.sign_pdf(
            src,
            out,
            placements=placements,
            remove_bg=remove_bg,
            add_crypto_signature=add_crypto_signature,
            signer_name=signer_name,
            pfx_bytes=pfx_bytes,
            pfx_password=cert_password,
        )
        headers = {
            "X-Crypto-Signed": str(info.get("crypto_signed", False)).lower(),
            "X-Cert-Mode": str(info.get("certificate_mode", "none")),
            "Access-Control-Expose-Headers": "X-Crypto-Signed, X-Cert-Mode",
        }
        return file_download(out, out.name, headers=headers)
    except Exception as exc:
        raise_mapped_error(exc)


@router.post("/sign/requests")
async def create_sign_request_endpoint(
    request: Request,
    file: UploadFile = File(...),
    title: str = Form(default=""),
    signers_json: str = Form(...),
):
    try:
        job_dir = make_job_dir("sigreq")
        src = await save_upload(file, job_dir)
        signers = json.loads(signers_json)
        base_url = str(request.base_url).rstrip("/")
        return sec_svc.create_signature_request(
            src, file.filename or "document.pdf", title=title, signers=signers, base_url=base_url
        )
    except Exception as exc:
        raise_mapped_error(exc)


@router.get("/sign/requests/{request_id}")
def get_sign_request_endpoint(request_id: str) -> dict:
    try:
        return sec_svc.get_signature_request(request_id)
    except Exception as exc:
        raise_mapped_error(exc)


@router.get("/sign/requests/{request_id}/download")
def download_sign_request_pdf(request_id: str):
    try:
        req = sec_svc.get_signature_request(request_id)
        from ..core.config import SIGN_REQUESTS_DIR

        pdf_path = SIGN_REQUESTS_DIR / request_id / "current.pdf"
        return file_download(pdf_path, f"{Path(req['original_filename']).stem}_workflow.pdf")
    except Exception as exc:
        raise_mapped_error(exc)


@router.get("/sign/signer/{signer_token}")
def get_signer_portal_endpoint(signer_token: str) -> dict:
    try:
        return sec_svc.get_signer_portal(signer_token)
    except Exception as exc:
        raise_mapped_error(exc)


@router.get("/sign/signer/{signer_token}/pdf")
def get_signer_pdf(signer_token: str):
    try:
        data = sec_svc.get_signer_portal(signer_token)
        pdf_path = Path(data["request"]["current_pdf_path"])
        return file_download(pdf_path, data["request"]["original_filename"])
    except Exception as exc:
        raise_mapped_error(exc)


@router.post("/sign/signer/{signer_token}/submit")
def submit_signer_endpoint(
    signer_token: str,
    request: Request,
    signature_data_url: str = Form(...),
):
    try:
        ip = request.client.host if request.client else "127.0.0.1"
        return sec_svc.submit_signer_signature(signer_token, signature_data_url, signer_ip=ip)
    except Exception as exc:
        raise_mapped_error(exc)
