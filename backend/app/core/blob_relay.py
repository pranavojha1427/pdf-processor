"""Private Vercel Blob ephemeral relay for >4.5 MB uploads up to MAX_UPLOAD_BYTES."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import time
import uuid
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import httpx
from fastapi import HTTPException

from .config import MAX_UPLOAD_BYTES
from .storage import sanitize_filename

_BLOB_API_URL = "https://vercel.com/api/blob"
_BLOB_API_VERSION = "11"
_RW_PREFIX = "vercel_blob_rw_"


def _read_write_token() -> str | None:
    tok = (
        os.getenv("BLOB_READ_WRITE_TOKEN")
        or os.getenv("VERCEL_BLOB_READ_WRITE_TOKEN")
        or ""
    ).strip()
    return tok or None


def get_blob_store_id() -> str | None:
    """Extract raw case-preserved Vercel Blob store ID from BLOB_READ_WRITE_TOKEN."""
    tok = _read_write_token()
    if not tok or not tok.startswith(_RW_PREFIX):
        return None
    parts = tok[len(_RW_PREFIX) :].split("_", 1)
    if len(parts) != 2:
        return None
    store_id = parts[0].strip()
    if not store_id or not parts[1].strip():
        return None
    return store_id


def blob_relay_available() -> bool:
    """Return True when Vercel Blob relay credentials are configured."""
    return get_blob_store_id() is not None


def issue_client_upload_token(
    filename: str,
    *,
    size_bytes: int = 0,
) -> dict[str, Any]:
    """Sign a short-lived scoped Vercel Blob client token for direct browser PUT/multipart upload."""
    tok = _read_write_token()
    store_id = get_blob_store_id()
    if not tok or not store_id:
        raise HTTPException(
            status_code=503,
            detail="Cloud large-file relay is not configured on this server.",
        )

    if size_bytes < 0:
        raise ValueError("Invalid file size.")
    if size_bytes > MAX_UPLOAD_BYTES:
        limit_mb = MAX_UPLOAD_BYTES // (1024 * 1024)
        raise HTTPException(
            status_code=413,
            detail=f"File exceeds maximum supported size of {limit_mb} MB.",
        )

    safe_name = sanitize_filename(filename, "upload.bin")
    pathname = f"tmp/{uuid.uuid4().hex}/{safe_name}"
    payload_obj = {
        "pathname": pathname,
        "access": "private",
        "addRandomSuffix": False,
        "allowOverwrite": True,
        "maximumSizeInBytes": MAX_UPLOAD_BYTES,
        "validUntil": int((time.time() + 900) * 1000),
    }
    payload_b64 = base64.b64encode(
        json.dumps(payload_obj, separators=(",", ":")).encode("utf-8")
    ).decode("ascii")
    sig_hex = hmac.new(tok.encode("utf-8"), payload_b64.encode("ascii"), hashlib.sha256).hexdigest()
    inner_b64 = base64.b64encode(f"{sig_hex}.{payload_b64}".encode("ascii")).decode("ascii")
    client_token = f"vercel_blob_client_{store_id}_{inner_b64}"

    return {
        "clientToken": client_token,
        "pathname": pathname,
        "apiUrl": _BLOB_API_URL,
        "apiVersion": _BLOB_API_VERSION,
        "access": "private",
        "maxBytes": MAX_UPLOAD_BYTES,
    }


def validate_blob_url(url: str) -> str:
    """Ensure a Blob URL strictly points to this app's configured Vercel Blob store."""
    store_id = get_blob_store_id()
    if not store_id:
        raise HTTPException(status_code=503, detail="Blob relay is not configured.")
    store_host = store_id.lower()
    parsed = urlparse((url or "").strip())
    host = (parsed.hostname or "").lower()
    allowed_hosts = {
        f"{store_host}.private.blob.vercel-storage.com",
        f"{store_host}.public.blob.vercel-storage.com",
    }
    if parsed.scheme != "https" or host not in allowed_hosts or not parsed.path.startswith("/tmp/"):
        raise HTTPException(status_code=400, detail="Rejected untrusted blob reference URL.")
    return parsed.geturl()


async def stream_blob_to_file(url: str, dest_path: Path) -> int:
    """Download a temporary private Vercel Blob directly to disk within MAX_UPLOAD_BYTES."""
    safe_url = validate_blob_url(url)
    tok = _read_write_token()
    if not tok:
        raise HTTPException(status_code=503, detail="Missing Blob credentials.")

    dest_path.parent.mkdir(parents=True, exist_ok=True)
    headers = {
        "authorization": f"Bearer {tok}",
        "x-api-version": _BLOB_API_VERSION,
    }
    total = 0
    timeout = httpx.Timeout(180.0, connect=15.0)
    try:
        async with httpx.AsyncClient(timeout=timeout, follow_redirects=True) as client:
            async with client.stream("GET", safe_url, headers=headers) as resp:
                if resp.status_code >= 400:
                    raise HTTPException(
                        status_code=502,
                        detail=f"Failed to retrieve uploaded file from temporary cloud buffer (HTTP {resp.status_code}).",
                    )
                with dest_path.open("wb") as out:
                    async for chunk in resp.aiter_bytes(262144):
                        total += len(chunk)
                        if total > MAX_UPLOAD_BYTES:
                            out.close()
                            dest_path.unlink(missing_ok=True)
                            limit_mb = MAX_UPLOAD_BYTES // (1024 * 1024)
                            raise HTTPException(
                                status_code=413,
                                detail=f"Uploaded file exceeds limit of {limit_mb} MB.",
                            )
                        out.write(chunk)
    except HTTPException:
        raise
    except Exception as exc:
        dest_path.unlink(missing_ok=True)
        raise HTTPException(status_code=502, detail=f"Cloud buffer download failed: {exc}") from exc
    return total


async def delete_blobs(urls: list[str]) -> None:
    """Best-effort immediate cleanup of temporary uploaded Vercel Blobs."""
    clean_urls = [u for u in urls if u]
    if not clean_urls:
        return
    tok = _read_write_token()
    if not tok:
        return
    try:
        async with httpx.AsyncClient(timeout=httpx.Timeout(15.0, connect=8.0)) as client:
            await client.post(
                f"{_BLOB_API_URL}/delete",
                json={"urls": clean_urls},
                headers={
                    "authorization": f"Bearer {tok}",
                    "x-api-version": _BLOB_API_VERSION,
                },
            )
    except Exception:
        pass
