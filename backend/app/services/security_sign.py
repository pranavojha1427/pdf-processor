"""PDF protection, unlocking, flattening, visual + cryptographic PKCS#7 signing, and self-hosted signature requests."""

from __future__ import annotations

import base64
import datetime
import hashlib
import io
import smtplib
import time
import uuid
from email.message import EmailMessage
from pathlib import Path
from typing import Any

import pymupdf
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.hazmat.primitives.serialization import pkcs7, pkcs12
from cryptography.x509.oid import NameOID
from PIL import Image

try:
    import cv2  # type: ignore
    import numpy as np  # type: ignore

    _HAS_CV2 = True
except ImportError:
    cv2 = None
    np = None
    _HAS_CV2 = False

from ..core.config import SIGN_REQUESTS_DIR, SMTP_FROM, SMTP_HOST, SMTP_PASS, SMTP_PORT, SMTP_USER
from ..core.storage import get_db


def protect_pdf(
    pdf_path: Path,
    out_path: Path,
    *,
    user_password: str = "",
    owner_password: str = "",
    allow_print: bool = True,
    allow_copy: bool = True,
    allow_modify: bool = False,
) -> Path:
    """Encrypt PDF with AES-256 and granular permission flags."""
    if not user_password and not owner_password:
        raise ValueError("Provide an open password and/or permissions owner password.")

    perms = pymupdf.PDF_PERM_ACCESSIBILITY
    if allow_print:
        perms |= pymupdf.PDF_PERM_PRINT
    if allow_copy:
        perms |= pymupdf.PDF_PERM_COPY
    if allow_modify:
        perms |= pymupdf.PDF_PERM_MODIFY | pymupdf.PDF_PERM_ANNOTATE | pymupdf.PDF_PERM_FORM

    effective_owner = owner_password or (user_password + "_owner")
    with pymupdf.open(pdf_path) as doc:
        doc.save(
            out_path,
            encryption=pymupdf.PDF_ENCRYPT_AES_256,
            user_pw=user_password or None,
            owner_pw=effective_owner,
            permissions=perms,
        )
    return out_path


def unlock_pdf(pdf_path: Path, out_path: Path, password: str = "") -> Path:
    """Decrypt a password-protected PDF (with known password) or strip owner restrictions."""
    with pymupdf.open(pdf_path) as doc:
        if doc.needs_pass:
            if not password or not doc.authenticate(password):
                raise ValueError("Incorrect password or PDF requires a valid user/owner password.")
        doc.save(out_path, encryption=pymupdf.PDF_ENCRYPT_NONE, garbage=2, deflate=True)
    return out_path


def flatten_pdf(
    pdf_path: Path,
    out_path: Path,
    *,
    flatten_annots: bool = True,
    flatten_widgets: bool = True,
) -> Path:
    """Bake annotations and interactive form fields permanently into static page graphics."""
    with pymupdf.open(pdf_path) as doc:
        doc.bake(annots=flatten_annots, widgets=flatten_widgets)
        doc.save(out_path, garbage=3, deflate=True)
    return out_path


def _clean_signature_transparency_pil(raw_bytes: bytes) -> bytes:
    """Pure-Pillow fallback converting near-white signature backgrounds into alpha transparency."""
    try:
        with Image.open(io.BytesIO(raw_bytes)) as src:
            rgba = src.convert("RGBA")
            alpha_orig = rgba.split()[3]
            if alpha_orig.getextrema()[0] < 250:
                return raw_bytes
            gray = rgba.convert("L")
            mask = gray.point(lambda p: 0 if p > 235 else 255)
            rgba.putalpha(mask)
            out = io.BytesIO()
            rgba.save(out, format="PNG")
            return out.getvalue()
    except Exception:
        return raw_bytes


def _clean_signature_transparency(raw_bytes: bytes) -> bytes:
    """Convert near-white background of a signature image into clean alpha transparency."""
    if not _HAS_CV2:
        return _clean_signature_transparency_pil(raw_bytes)
    arr = np.frombuffer(raw_bytes, dtype=np.uint8)
    img = cv2.imdecode(arr, cv2.IMREAD_UNCHANGED)
    if img is None:
        return raw_bytes
    if len(img.shape) == 3 and img.shape[2] == 4:
        # Already has alpha; keep existing non-white pixels if mostly transparent
        if np.any(img[:, :, 3] < 250):
            return raw_bytes
        bgr = img[:, :, :3]
    elif len(img.shape) == 2:
        bgr = cv2.cvtColor(img, cv2.COLOR_GRAY2BGR)
    else:
        bgr = img

    gray = cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY)
    alpha = np.where(gray > 235, 0, 255).astype(np.uint8)
    rgba = cv2.cvtColor(bgr, cv2.COLOR_BGR2BGRA)
    rgba[:, :, 3] = alpha
    ok, buf = cv2.imencode(".png", rgba)
    return buf.tobytes() if ok else raw_bytes


def _generate_self_signed_cert(common_name: str) -> tuple[rsa.RSAPrivateKey, x509.Certificate]:
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    subject = issuer = x509.Name(
        [
            x509.NameAttribute(NameOID.COMMON_NAME, common_name or "Local PDF Signer"),
            x509.NameAttribute(NameOID.ORGANIZATION_NAME, "Free PDF Suite (Self-Signed)"),
        ]
    )
    now = datetime.datetime.now(datetime.timezone.utc)
    cert = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(issuer)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(minutes=5))
        .not_valid_after(now + datetime.timedelta(days=365 * 3))
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
        .sign(key, hashes.SHA256())
    )
    return key, cert


def _append_pkcs7_signature(pdf_bytes: bytes, key: Any, cert: x509.Certificate, signer_name: str) -> bytes:
    """Append an incremental PDF AcroForm /Sig object with a byte-exact detached PKCS#7 CMS signature."""
    # Parse existing xref/trailer basics from the end of pdf_bytes cleanly via PyMuPDF metadata + incremental block
    # Create an invisible or placeholder signature field first via PyMuPDF? Instead, compute exact incremental update!
    import re

    trailer_match = re.findall(rb"startxref\s+(\d+)\s+%%EOF", pdf_bytes)
    if not trailer_match:
        raise ValueError("Could not locate PDF startxref for cryptographic signing.")
    prev_startxref = int(trailer_match[-1])

    size_matches = re.findall(rb"/Size\s+(\d+)", pdf_bytes)
    root_matches = re.findall(rb"/Root\s+(\d+)\s+\d+\s+R", pdf_bytes)
    if not size_matches or not root_matches:
        raise ValueError("Could not locate PDF /Size or /Root for cryptographic signing.")

    next_obj_num = int(size_matches[-1])
    root_num = int(root_matches[-1])

    # Inspect original Root catalog & first page object via PyMuPDF to clone entries safely
    with pymupdf.open(stream=pdf_bytes, filetype="pdf") as doc:
        first_page_xref = doc[0].xref
        root_xref = doc.pdf_catalog()
        root_obj_str = doc.xref_object(root_xref, compressed=False)
        page_obj_str = doc.xref_object(first_page_xref, compressed=False)

    sig_obj_num = next_obj_num
    field_obj_num = next_obj_num + 1
    new_size = next_obj_num + 2

    # Reserve fixed hex placeholder for PKCS#7 signature (16,384 hex chars = 8192 bytes)
    placeholder_hex_len = 16384
    placeholder_hex = b"0" * placeholder_hex_len
    br_marker = b"/ByteRange [0000000000 0000000000 0000000000 0000000000]"
    sign_time = datetime.datetime.now(datetime.timezone.utc).strftime("D:%Y%m%d%H%M%SZ")
    safe_name = signer_name.replace("(", "").replace(")", "")[:64]

    # Build updated Root with AcroForm referencing field_obj_num
    root_inner = root_obj_str.strip()
    if root_inner.startswith("<<") and root_inner.endswith(">>"):
        root_inner = root_inner[2:-2]
    root_inner = re.sub(r"/AcroForm\s+(\d+\s+\d+\s+R|<<.*?>>)", "", root_inner, flags=re.S)
    updated_root = f"{root_xref} 0 obj\n<<{root_inner} /AcroForm << /Fields [{field_obj_num} 0 R] /SigFlags 3 >> >>\nendobj\n".encode("latin-1")

    # Build updated Page 1 linking invisible signature widget
    page_inner = page_obj_str.strip()
    if page_inner.startswith("<<") and page_inner.endswith(">>"):
        page_inner = page_inner[2:-2]
    if "/Annots" in page_inner:
        page_inner = re.sub(r"/Annots\s*\[(.*?)\]", rf"/Annots [\1 {field_obj_num} 0 R]", page_inner, flags=re.S)
    else:
        page_inner += f" /Annots [{field_obj_num} 0 R]"
    updated_page = f"{first_page_xref} 0 obj\n<<{page_inner}>>\nendobj\n".encode("latin-1")

    sig_obj = (
        f"{sig_obj_num} 0 obj\n"
        f"<< /Type /Sig /Filter /Adobe.PPKLite /SubFilter /adbe.pkcs7.detached "
        f"/Name ({safe_name}) /M ({sign_time}) /Reason (Signed via Free PDF Suite) "
        .encode("latin-1")
        + br_marker
        + b" /Contents <"
        + placeholder_hex
        + b"> >>\nendobj\n"
    )
    field_obj = (
        f"{field_obj_num} 0 obj\n"
        f"<< /Type /Annot /Subtype /Widget /FT /Sig /T (Signature_{sig_obj_num}) "
        f"/F 132 /Rect [0 0 0 0] /P {first_page_xref} 0 R /V {sig_obj_num} 0 R >>\nendobj\n"
    ).encode("latin-1")

    base = pdf_bytes if pdf_bytes.endswith(b"\n") else pdf_bytes + b"\n"
    buf = bytearray(base)

    offsets: dict[int, int] = {}
    for obj_num, obj_bytes in [
        (root_xref, updated_root),
        (first_page_xref, updated_page),
        (sig_obj_num, sig_obj),
        (field_obj_num, field_obj),
    ]:
        offsets[obj_num] = len(buf)
        buf.extend(obj_bytes)

    xref_offset = len(buf)
    sorted_nums = sorted(offsets.keys())
    xref_lines = [b"xref\n", b"0 1\n", b"0000000000 65535 f \n"]
    for num in sorted_nums:
        xref_lines.append(f"{num} 1\n".encode("latin-1"))
        xref_lines.append(f"{offsets[num]:010d} 00000 n \n".encode("latin-1"))

    trailer = (
        f"trailer\n<< /Size {new_size} /Root {root_num} 0 R /Prev {prev_startxref} >>\n"
        f"startxref\n{xref_offset}\n%%EOF\n"
    ).encode("latin-1")
    buf.extend(b"".join(xref_lines))
    buf.extend(trailer)

    # Locate exact <0000...> /Contents hex span and patch ByteRange
    contents_tag = b"/Contents <"
    c_idx = buf.index(contents_tag, offsets[sig_obj_num])
    hex_start = c_idx + len(contents_tag) - 1  # includes '<'
    hex_end = hex_start + 1 + placeholder_hex_len + 1  # includes '>'

    part1_len = hex_start
    part2_start = hex_end
    part2_len = len(buf) - part2_start
    br_actual = f"/ByteRange [0 {part1_len} {part2_start} {part2_len}]".encode("latin-1")
    if len(br_actual) > len(br_marker):
        raise ValueError("ByteRange string exceeded reserved placeholder length.")
    br_padded = br_actual + b" " * (len(br_marker) - len(br_actual))
    br_idx = buf.index(br_marker, offsets[sig_obj_num])
    buf[br_idx : br_idx + len(br_marker)] = br_padded

    signed_payload = bytes(buf[:part1_len]) + bytes(buf[part2_start:])
    pkcs7_der = (
        pkcs7.PKCS7SignatureBuilder()
        .set_data(signed_payload)
        .add_signer(cert, key, hashes.SHA256())
        .sign(serialization.Encoding.DER, [pkcs7.PKCS7Options.DetachedSignature])
    )
    sig_hex = pkcs7_der.hex().encode("latin-1")
    if len(sig_hex) > placeholder_hex_len:
        raise ValueError("PKCS#7 signature exceeded reserved placeholder space.")
    padded_hex = sig_hex + b"0" * (placeholder_hex_len - len(sig_hex))
    buf[hex_start + 1 : hex_end - 1] = padded_hex
    return bytes(buf)


def sign_pdf(
    pdf_path: Path,
    out_path: Path,
    placements: list[dict[str, Any]],
    *,
    remove_bg: bool = True,
    add_crypto_signature: bool = False,
    signer_name: str = "Local Signer",
    pfx_bytes: bytes | None = None,
    pfx_password: str | None = None,
) -> dict[str, Any]:
    """Place drawn/typed/uploaded visual signatures and optionally append a PKCS#7 digital signature."""
    if not placements and not add_crypto_signature:
        raise ValueError("Place at least one signature or enable cryptographic signing.")

    with pymupdf.open(pdf_path) as doc:
        for item in placements:
            pno = int(item.get("page_number", 1))
            if pno < 1 or pno > len(doc):
                continue
            page = doc[pno - 1]
            w = float(page.rect.width)
            h = float(page.rect.height)
            x0, y0, x1, y1 = [float(v) for v in item["bbox_norm"]]
            rect = pymupdf.Rect(min(x0, x1) * w, min(y0, y1) * h, max(x0, x1) * w, max(y0, y1) * h)

            data_url = item.get("data_url", "")
            raw = base64.b64decode(data_url.split(",", 1)[-1])
            if remove_bg or item.get("remove_bg"):
                raw = _clean_signature_transparency(raw)
            page.insert_image(rect, stream=raw, overlay=True)

        temp_visual = out_path.parent / f"_vis_signed_{uuid.uuid4().hex[:6]}.pdf"
        doc.save(temp_visual, garbage=2, deflate=True, use_objstms=0)

    if not add_crypto_signature:
        temp_visual.replace(out_path)
        return {"crypto_signed": False}

    try:
        raw_pdf = temp_visual.read_bytes()
    finally:
        temp_visual.unlink(missing_ok=True)
    if pfx_bytes:
        pw = pfx_password.encode("utf-8") if pfx_password else None
        key, cert, _chain = pkcs12.load_key_and_certificates(pfx_bytes, pw)
        if key is None or cert is None:
            raise ValueError("Invalid PKCS#12 (.pfx/.p12) certificate or password.")
        cert_mode = "user-pfx"
    else:
        key, cert = _generate_self_signed_cert(signer_name)
        cert_mode = "self-signed-x509"

    signed_bytes = _append_pkcs7_signature(raw_pdf, key, cert, signer_name)
    out_path.write_bytes(signed_bytes)
    return {
        "crypto_signed": True,
        "certificate_mode": cert_mode,
        "sha256": hashlib.sha256(signed_bytes).hexdigest(),
    }


# ---------------------------------------------------------------------------
# Self-Hosted Multi-Party Request Signatures
# ---------------------------------------------------------------------------

def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _try_send_signer_email(to_email: str, signer_name: str, title: str, sign_url: str) -> bool:
    if not SMTP_HOST or not SMTP_USER or not to_email:
        return False
    try:
        msg = EmailMessage()
        msg["Subject"] = f"Signature requested: {title}"
        msg["From"] = SMTP_FROM or SMTP_USER
        msg["To"] = to_email
        msg.set_content(
            f"Hello {signer_name},\n\nYou have been asked to sign '{title}'.\n"
            f"Open your signing link:\n{sign_url}\n"
        )
        with smtplib.SMTP(SMTP_HOST, SMTP_PORT, timeout=10) as server:
            server.starttls()
            if SMTP_PASS:
                server.login(SMTP_USER, SMTP_PASS)
            server.send_message(msg)
        return True
    except Exception:
        return False


def create_signature_request(
    pdf_path: Path,
    original_filename: str,
    title: str,
    signers: list[dict[str, Any]],
    base_url: str = "",
) -> dict[str, Any]:
    """Create a self-hosted multi-party signature request with unique per-signer tokens."""
    if not signers:
        raise ValueError("At least one signer is required.")

    request_id = uuid.uuid4().hex[:14]
    req_dir = SIGN_REQUESTS_DIR / request_id
    req_dir.mkdir(parents=True, exist_ok=True)
    stored_pdf = req_dir / "current.pdf"
    stored_pdf.write_bytes(pdf_path.read_bytes())
    (req_dir / "original.pdf").write_bytes(pdf_path.read_bytes())
    initial_hash = _sha256_file(stored_pdf)
    now = time.time()

    signer_rows = []
    with get_db() as db:
        db.execute(
            """
            INSERT INTO sign_requests
            (request_id, title, original_filename, current_pdf_path, sha256_initial, sha256_current, status, created_at)
            VALUES (?, ?, ?, ?, ?, ?, 'pending', ?)
            """,
            (request_id, title or original_filename, original_filename, str(stored_pdf), initial_hash, initial_hash, now),
        )
        for s in signers:
            token = uuid.uuid4().hex[:16]
            db.execute(
                """
                INSERT INTO sign_request_signers
                (signer_token, request_id, name, email, page_number, x_norm, y_norm, w_norm, h_norm, status)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'pending')
                """,
                (
                    token,
                    request_id,
                    s.get("name", "Signer"),
                    s.get("email", ""),
                    int(s.get("page_number", 1)),
                    float(s.get("x_norm", 0.1)),
                    float(s.get("y_norm", 0.78)),
                    float(s.get("w_norm", 0.25)),
                    float(s.get("h_norm", 0.1)),
                ),
            )
            sign_link = f"{base_url.rstrip('/')}/#/sign-portal/{token}" if base_url else f"/#/sign-portal/{token}"
            emailed = _try_send_signer_email(s.get("email", ""), s.get("name", "Signer"), title, sign_link)
            signer_rows.append(
                {
                    "signer_token": token,
                    "name": s.get("name", "Signer"),
                    "email": s.get("email", ""),
                    "page_number": int(s.get("page_number", 1)),
                    "status": "pending",
                    "sign_url": sign_link,
                    "emailed": emailed,
                }
            )

    return {
        "request_id": request_id,
        "title": title or original_filename,
        "sha256_initial": initial_hash,
        "status": "pending",
        "signers": signer_rows,
    }


def get_signature_request(request_id: str) -> dict[str, Any]:
    with get_db() as db:
        req = db.execute("SELECT * FROM sign_requests WHERE request_id = ?", (request_id,)).fetchone()
        if not req:
            raise FileNotFoundError("Signature request not found.")
        signers = db.execute(
            "SELECT * FROM sign_request_signers WHERE request_id = ? ORDER BY rowid", (request_id,)
        ).fetchall()
    return {
        "request_id": req["request_id"],
        "title": req["title"],
        "original_filename": req["original_filename"],
        "sha256_initial": req["sha256_initial"],
        "sha256_current": req["sha256_current"],
        "status": req["status"],
        "created_at": req["created_at"],
        "signers": [dict(s) for s in signers],
    }


def get_signer_portal(signer_token: str) -> dict[str, Any]:
    with get_db() as db:
        signer = db.execute(
            "SELECT * FROM sign_request_signers WHERE signer_token = ?", (signer_token,)
        ).fetchone()
        if not signer:
            raise FileNotFoundError("Signing link is invalid or expired.")
        req = db.execute(
            "SELECT * FROM sign_requests WHERE request_id = ?", (signer["request_id"],)
        ).fetchone()
    return {"signer": dict(signer), "request": dict(req)}


def submit_signer_signature(signer_token: str, signature_data_url: str, signer_ip: str = "127.0.0.1") -> dict[str, Any]:
    """Apply a signer's visual signature, update SHA-256 audit state, and append audit page when all finish."""
    with get_db() as db:
        signer = db.execute(
            "SELECT * FROM sign_request_signers WHERE signer_token = ?", (signer_token,)
        ).fetchone()
        if not signer:
            raise FileNotFoundError("Signing token not found.")
        if signer["status"] == "signed":
            raise ValueError("This signer has already completed signing.")
        req = db.execute(
            "SELECT * FROM sign_requests WHERE request_id = ?", (signer["request_id"],)
        ).fetchone()
        pdf_path = Path(req["current_pdf_path"])

        x0 = float(signer["x_norm"])
        y0 = float(signer["y_norm"])
        w_n = float(signer["w_norm"])
        h_n = float(signer["h_norm"])
        signed_tmp = pdf_path.parent / f"signed_{signer_token}.pdf"
        sign_pdf(
            pdf_path,
            signed_tmp,
            placements=[
                {
                    "page_number": int(signer["page_number"]),
                    "bbox_norm": [x0, y0, x0 + w_n, y0 + h_n],
                    "data_url": signature_data_url,
                }
            ],
            remove_bg=True,
            add_crypto_signature=False,
        )
        pdf_path.write_bytes(signed_tmp.read_bytes())
        signed_tmp.unlink(missing_ok=True)

        now = time.time()
        db.execute(
            "UPDATE sign_request_signers SET status = 'signed', signed_at = ?, signer_ip = ? WHERE signer_token = ?",
            (now, signer_ip, signer_token),
        )
        remaining = db.execute(
            "SELECT COUNT(*) AS cnt FROM sign_request_signers WHERE request_id = ? AND status != 'signed'",
            (req["request_id"],),
        ).fetchone()["cnt"]

        new_status = "completed" if remaining == 0 else "in_progress"
        if remaining == 0:
            # Append tamper-evident Audit Trail Certificate page
            all_signers = db.execute(
                "SELECT * FROM sign_request_signers WHERE request_id = ? ORDER BY rowid", (req["request_id"],)
            ).fetchall()
            with pymupdf.open(pdf_path) as doc:
                page = doc.new_page(width=595, height=842)
                y = 64
                page.insert_text(pymupdf.Point(48, y), "Signature Audit Certificate", fontsize=18, fontname="helv")
                y += 28
                page.insert_text(pymupdf.Point(48, y), f"Document: {req['title']} ({req['original_filename']})", fontsize=10.5)
                y += 18
                page.insert_text(pymupdf.Point(48, y), f"Request ID: {req['request_id']}", fontsize=10.5)
                y += 18
                page.insert_text(pymupdf.Point(48, y), f"Initial SHA-256: {req['sha256_initial']}", fontsize=9.5)
                y += 28
                page.insert_text(pymupdf.Point(48, y), "Completed Signers:", fontsize=12, fontname="helv")
                y += 20
                for s in all_signers:
                    ts = datetime.datetime.fromtimestamp(s["signed_at"], datetime.timezone.utc).isoformat()
                    page.insert_text(
                        pymupdf.Point(48, y),
                        f"- {s['name']} <{s['email'] or 'no-email'}> | Page {s['page_number']} | {ts} | IP {s['signer_ip']}",
                        fontsize=9.5,
                    )
                    y += 18
                doc.save(signed_tmp, garbage=2, deflate=True)
            pdf_path.write_bytes(signed_tmp.read_bytes())
            signed_tmp.unlink(missing_ok=True)

        new_hash = _sha256_file(pdf_path)
        db.execute(
            "UPDATE sign_requests SET status = ?, sha256_current = ? WHERE request_id = ?",
            (new_status, new_hash, req["request_id"]),
        )

    return get_signature_request(req["request_id"])
