"""Application configuration, directories, and operational limits."""

from __future__ import annotations

import os
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parents[3]  # .../pdf processor
BACKEND_DIR = BASE_DIR / "backend"
FRONTEND_DIR = BASE_DIR / "frontend"
_default_data_dir = Path("/tmp/freepdf-data") if (os.getenv("VERCEL") or os.getenv("VERCEL_ENV")) else (BASE_DIR / "data")
DATA_DIR = Path(os.getenv("PDF_SUITE_DATA_DIR", str(_default_data_dir)))
JOBS_DIR = DATA_DIR / "jobs"
SHARES_DIR = DATA_DIR / "shares"
SIGN_REQUESTS_DIR = DATA_DIR / "sign_requests"
DB_PATH = DATA_DIR / "app.db"

# Ensure working directories exist at import time
for _d in (DATA_DIR, JOBS_DIR, SHARES_DIR, SIGN_REQUESTS_DIR):
    _d.mkdir(parents=True, exist_ok=True)

MAX_UPLOAD_BYTES = int(os.getenv("PDF_SUITE_MAX_UPLOAD_MB", "150")) * 1024 * 1024
MAX_ZIP_EXTRACT_BYTES = int(os.getenv("PDF_SUITE_MAX_ZIP_MB", "250")) * 1024 * 1024
JOB_TTL_SECONDS = int(os.getenv("PDF_SUITE_JOB_TTL_SEC", "3600"))
PREVIEW_SESSION_TTL_SECONDS = int(os.getenv("PDF_SUITE_PREVIEW_TTL_SEC", "7200"))

SMTP_HOST = os.getenv("SMTP_HOST", "")
SMTP_PORT = int(os.getenv("SMTP_PORT", "587"))
SMTP_USER = os.getenv("SMTP_USER", "")
SMTP_PASS = os.getenv("SMTP_PASS", "")
SMTP_FROM = os.getenv("SMTP_FROM", "")
