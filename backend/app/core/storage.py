"""Ephemeral job workspace management, secure ZIP unpacking, and SQLite state store."""

from __future__ import annotations

import contextvars
import re
import shutil
import sqlite3
import time
import uuid
import zipfile
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

from fastapi import HTTPException, UploadFile

from .config import (
    DB_PATH,
    JOB_TTL_SECONDS,
    JOBS_DIR,
    MAX_UPLOAD_BYTES,
    MAX_ZIP_EXTRACT_BYTES,
    PREVIEW_SESSION_TTL_SECONDS,
)

_SAFE_FILENAME_RE = re.compile(r"[^A-Za-z0-9._-]+")
_BLOB_STAGE: contextvars.ContextVar[dict[str, dict[str, Any]] | None] = contextvars.ContextVar(
    "_blob_stage", default=None
)


def set_blob_stage(mapping: dict[str, dict[str, Any]]) -> contextvars.Token:
    """Attach pre-fetched Vercel Blob files to the current request context."""
    return _BLOB_STAGE.set(mapping)


def reset_blob_stage(token: contextvars.Token) -> None:
    """Restore previous Blob staging context."""
    _BLOB_STAGE.reset(token)


def get_blob_stage() -> dict[str, dict[str, Any]]:
    """Return pre-fetched Blob map for the current request, or empty dict."""
    return _BLOB_STAGE.get() or {}


def ensure_tmp_headroom(
    exclude_dir: Path | None = None,
    max_jobs_bytes: int = 200 * 1024 * 1024,
) -> None:
    """Prune expired and oldest job directories if temporary workspace exceeds max_jobs_bytes."""
    cleanup_expired_jobs()
    if not JOBS_DIR.exists():
        return
    entries: list[tuple[float, int, Path]] = []
    total_size = 0
    exclude_resolved = exclude_dir.resolve() if exclude_dir else None
    for child in JOBS_DIR.iterdir():
        if not child.is_dir():
            continue
        if exclude_resolved and child.resolve() == exclude_resolved:
            continue
        dir_bytes = 0
        try:
            for p in child.rglob("*"):
                if p.is_file():
                    dir_bytes += p.stat().st_size
            mtime = child.stat().st_mtime
        except OSError:
            continue
        total_size += dir_bytes
        entries.append((mtime, dir_bytes, child))

    if total_size <= max_jobs_bytes:
        return
    entries.sort(key=lambda item: item[0])  # oldest first
    for _mtime, dir_bytes, child in entries:
        shutil.rmtree(child, ignore_errors=True)
        total_size -= dir_bytes
        if total_size <= max_jobs_bytes // 2:
            break


def sanitize_filename(name: str | None, fallback: str = "document.pdf") -> str:
    """Return a safe single-segment filename without directory components."""
    if not name:
        return fallback
    base = Path(name).name.strip()
    cleaned = _SAFE_FILENAME_RE.sub("_", base).strip("._")
    if not cleaned:
        return fallback
    return cleaned[:160]


def make_job_dir(prefix: str = "job") -> Path:
    """Allocate a fresh isolated job directory inside JOBS_DIR."""
    job_id = f"{prefix}_{uuid.uuid4().hex[:12]}"
    path = JOBS_DIR / job_id
    path.mkdir(parents=True, exist_ok=True)
    return path


async def save_upload(upload: UploadFile, dest_dir: Path, custom_name: str | None = None) -> Path:
    """Stream an UploadFile to disk while enforcing MAX_UPLOAD_BYTES (or move pre-fetched Blob file)."""
    blob_stage = get_blob_stage()
    raw_stub = upload.filename or ""
    if raw_stub and raw_stub in blob_stage:
        staged = blob_stage.pop(raw_stub)
        orig_name = staged.get("filename") or "upload.bin"
        staged_path = Path(staged["path"])
        resolved_custom = custom_name.replace(raw_stub, orig_name) if custom_name else orig_name
        filename = sanitize_filename(resolved_custom, "upload.bin")
        target = dest_dir / filename
        if target.exists():
            target = dest_dir / f"{target.stem}_{uuid.uuid4().hex[:6]}{target.suffix}"
        dest_dir.mkdir(parents=True, exist_ok=True)
        shutil.move(str(staged_path), str(target))
        try:
            upload.filename = orig_name
        except Exception:
            pass
        return target

    filename = sanitize_filename(custom_name or upload.filename, "upload.bin")
    target = dest_dir / filename
    if target.exists():
        stem = target.stem
        suffix = target.suffix
        target = dest_dir / f"{stem}_{uuid.uuid4().hex[:6]}{suffix}"

    total = 0
    chunk_size = 1024 * 1024
    with open(target, "wb") as out:
        while True:
            chunk = await upload.read(chunk_size)
            if not chunk:
                break
            total += len(chunk)
            if total > MAX_UPLOAD_BYTES:
                out.close()
                target.unlink(missing_ok=True)
                raise HTTPException(
                    status_code=413,
                    detail=f"Uploaded file '{filename}' exceeds limit of {MAX_UPLOAD_BYTES // (1024 * 1024)} MB.",
                )
            out.write(chunk)
    await upload.seek(0)
    return target


def safe_extract_zip(zip_path: Path, dest_dir: Path, max_bytes: int = MAX_ZIP_EXTRACT_BYTES) -> list[Path]:
    """Extract ZIP safely with Zip-Slip path traversal and uncompressed size guards."""
    dest_root = dest_dir.resolve()
    extracted: list[Path] = []
    running_bytes = 0

    try:
        zf = zipfile.ZipFile(zip_path, "r")
    except zipfile.BadZipFile as exc:
        raise ValueError("Uploaded archive is not a valid ZIP file.") from exc

    with zf:
        for info in sorted(zf.infolist(), key=lambda i: i.filename.lower()):
            if info.is_dir():
                continue
            # Reject symlinks (external_attr Unix symlink bit 0o120000)
            if (info.external_attr >> 16) & 0o170000 == 0o120000:
                raise ValueError(f"Blocked symlink entry in archive: {info.filename}")
            running_bytes += info.file_size
            if running_bytes > max_bytes:
                raise ValueError("Archive uncompressed size exceeds allowed safety limit.")

            rel = Path(info.filename)
            if rel.is_absolute():
                raise ValueError(f"Blocked absolute path in archive: {info.filename}")
            target = (dest_root / rel).resolve()
            if not target.is_relative_to(dest_root):
                raise ValueError(f"Blocked unsafe zip path: {info.filename}")

            target.parent.mkdir(parents=True, exist_ok=True)
            with zf.open(info, "r") as src, open(target, "wb") as dst:
                shutil.copyfileobj(src, dst)
            extracted.append(target)

    return extracted


def cleanup_expired_jobs() -> int:
    """Remove stale job and preview directories past their TTL."""
    now = time.time()
    removed = 0
    if not JOBS_DIR.exists():
        return 0
    for child in JOBS_DIR.iterdir():
        if not child.is_dir():
            continue
        ttl = PREVIEW_SESSION_TTL_SECONDS if child.name.startswith("preview_") else JOB_TTL_SECONDS
        try:
            age = now - child.stat().st_mtime
            if age > ttl:
                shutil.rmtree(child, ignore_errors=True)
                removed += 1
        except OSError:
            continue
    return removed


def init_db() -> None:
    """Create SQLite tables for local share links and multi-party signature requests."""
    conn = sqlite3.connect(DB_PATH)
    try:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS shares (
                token TEXT PRIMARY KEY,
                filename TEXT NOT NULL,
                file_path TEXT NOT NULL,
                pin_hash TEXT,
                created_at REAL NOT NULL,
                expires_at REAL NOT NULL,
                download_count INTEGER NOT NULL DEFAULT 0,
                max_downloads INTEGER
            );

            CREATE TABLE IF NOT EXISTS sign_requests (
                request_id TEXT PRIMARY KEY,
                title TEXT NOT NULL,
                original_filename TEXT NOT NULL,
                current_pdf_path TEXT NOT NULL,
                sha256_initial TEXT NOT NULL,
                sha256_current TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'pending',
                created_at REAL NOT NULL
            );

            CREATE TABLE IF NOT EXISTS sign_request_signers (
                signer_token TEXT PRIMARY KEY,
                request_id TEXT NOT NULL,
                name TEXT NOT NULL,
                email TEXT NOT NULL,
                page_number INTEGER NOT NULL,
                x_norm REAL NOT NULL,
                y_norm REAL NOT NULL,
                w_norm REAL NOT NULL,
                h_norm REAL NOT NULL,
                signed_at REAL,
                signer_ip TEXT,
                status TEXT NOT NULL DEFAULT 'pending',
                FOREIGN KEY (request_id) REFERENCES sign_requests(request_id) ON DELETE CASCADE
            );
            """
        )
        conn.commit()
    finally:
        conn.close()


@contextmanager
def get_db() -> Iterator[sqlite3.Connection]:
    """Yield an initialized SQLite connection with Row factory."""
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    try:
        yield conn
        conn.commit()
    finally:
        conn.close()
