"""Local/LAN expiring share links with optional PIN protection and download caps."""

from __future__ import annotations

import hashlib
import secrets
import shutil
import time
import uuid
from pathlib import Path
from typing import Any

from ..core.config import SHARES_DIR
from ..core.storage import get_db, sanitize_filename


def _hash_pin(pin: str) -> str:
    salt = secrets.token_hex(8)
    digest = hashlib.sha256(f"{salt}:{pin}".encode("utf-8")).hexdigest()
    return f"{salt}${digest}"


def _verify_pin(pin: str, stored_hash: str) -> bool:
    if "$" not in stored_hash:
        return False
    salt, expected = stored_hash.split("$", 1)
    actual = hashlib.sha256(f"{salt}:{pin}".encode("utf-8")).hexdigest()
    return secrets.compare_digest(actual, expected)


def create_share(
    src_path: Path,
    original_filename: str,
    *,
    expires_minutes: int = 120,
    pin: str | None = None,
    max_downloads: int | None = None,
) -> dict[str, Any]:
    """Persist an uploaded PDF under SHARES_DIR and issue an expiring share token."""
    token = uuid.uuid4().hex[:14]
    safe_name = sanitize_filename(original_filename, "shared.pdf")
    share_dir = SHARES_DIR / token
    share_dir.mkdir(parents=True, exist_ok=True)
    stored_path = share_dir / safe_name
    shutil.copy2(src_path, stored_path)

    now = time.time()
    expires_at = now + max(1, int(expires_minutes)) * 60
    pin_hash = _hash_pin(pin.strip()) if pin and pin.strip() else None

    with get_db() as db:
        db.execute(
            """
            INSERT INTO shares (token, filename, file_path, pin_hash, created_at, expires_at, download_count, max_downloads)
            VALUES (?, ?, ?, ?, ?, ?, 0, ?)
            """,
            (token, safe_name, str(stored_path), pin_hash, now, expires_at, max_downloads),
        )

    return {
        "token": token,
        "filename": safe_name,
        "requires_pin": pin_hash is not None,
        "expires_at": expires_at,
        "max_downloads": max_downloads,
    }


def get_share_metadata(token: str) -> dict[str, Any]:
    with get_db() as db:
        row = db.execute("SELECT * FROM shares WHERE token = ?", (token,)).fetchone()
        if not row:
            raise FileNotFoundError("Share link not found.")
        if time.time() > row["expires_at"]:
            raise PermissionError("This share link has expired.")
        if row["max_downloads"] is not None and row["download_count"] >= row["max_downloads"]:
            raise PermissionError("Download limit reached for this share link.")
        return {
            "token": row["token"],
            "filename": row["filename"],
            "requires_pin": row["pin_hash"] is not None,
            "expires_at": row["expires_at"],
            "download_count": row["download_count"],
            "max_downloads": row["max_downloads"],
        }


def resolve_share_download(token: str, pin: str | None = None) -> tuple[Path, str]:
    with get_db() as db:
        row = db.execute("SELECT * FROM shares WHERE token = ?", (token,)).fetchone()
        if not row:
            raise FileNotFoundError("Share link not found.")
        if time.time() > row["expires_at"]:
            raise PermissionError("This share link has expired.")
        if row["max_downloads"] is not None and row["download_count"] >= row["max_downloads"]:
            raise PermissionError("Download limit reached for this share link.")
        if row["pin_hash"] is not None:
            if not pin or not _verify_pin(pin.strip(), row["pin_hash"]):
                raise ValueError("Invalid PIN for this shared PDF.")

        file_path = Path(row["file_path"])
        if not file_path.exists():
            raise FileNotFoundError("Shared file is no longer on disk.")
        db.execute("UPDATE shares SET download_count = download_count + 1 WHERE token = ?", (token,))
        return file_path, row["filename"]
