"""PDF <-> Image conversions and OpenCV-powered document scanner processing."""

from __future__ import annotations

import math
import zipfile
from pathlib import Path
from typing import Any

import pymupdf
from PIL import Image, ImageEnhance, ImageFilter, ImageOps

try:
    import cv2  # type: ignore
    import numpy as np  # type: ignore

    _HAS_CV2 = True
except ImportError:
    cv2 = None
    np = None
    _HAS_CV2 = False

from .organize import parse_page_ranges

_PAGE_SIZES_PT = {
    "a4": (595.28, 841.89),
    "letter": (612.0, 792.0),
}


def pdf_to_images(
    pdf_path: Path,
    out_dir: Path,
    fmt: str = "jpg",
    dpi: int = 150,
    quality: int = 90,
    pages_spec: str | None = None,
    transparent: bool = False,
) -> Path:
    """Render PDF pages to JPG or PNG files, returning single image or ZIP archive."""
    out_dir.mkdir(parents=True, exist_ok=True)
    ext = "png" if fmt.lower() == "png" else "jpg"
    dpi = max(48, min(400, dpi))
    quality = max(20, min(100, quality))

    rendered: list[Path] = []
    with pymupdf.open(pdf_path) as doc:
        indices = parse_page_ranges(pages_spec, len(doc))
        for idx in indices:
            page = doc[idx]
            use_alpha = ext == "png" and transparent
            pix = page.get_pixmap(dpi=dpi, alpha=use_alpha)
            img_path = out_dir / f"{pdf_path.stem}_page_{idx + 1}.{ext}"
            if ext == "png":
                pix.save(img_path)
            else:
                mode = "RGBA" if pix.alpha else "RGB"
                im = Image.frombytes(mode, (pix.width, pix.height), pix.samples)
                if im.mode != "RGB":
                    bg = Image.new("RGB", im.size, (255, 255, 255))
                    bg.paste(im, mask=im.split()[-1] if im.mode == "RGBA" else None)
                    im = bg
                im.save(img_path, format="JPEG", quality=quality, optimize=True)
            rendered.append(img_path)

    if len(rendered) == 1:
        return rendered[0]

    zip_path = out_dir / f"{pdf_path.stem}_{ext}_pages.zip"
    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as zf:
        for file in rendered:
            zf.write(file, arcname=file.name)
    return zip_path


def _normalize_image_to_rgb_jpg_or_png(img_path: Path, temp_dir: Path) -> tuple[Path, int, int]:
    """Apply EXIF rotation and flatten alpha onto white so PDF insertion is reliable."""
    with Image.open(img_path) as raw:
        im = ImageOps.exif_transpose(raw)
        if im.mode in ("RGBA", "LA", "P"):
            rgba = im.convert("RGBA")
            white = Image.new("RGB", rgba.size, (255, 255, 255))
            white.paste(rgba, mask=rgba.split()[3])
            im = white
        elif im.mode != "RGB":
            im = im.convert("RGB")
        out = temp_dir / f"norm_{img_path.stem}.jpg"
        im.save(out, format="JPEG", quality=92)
        return out, im.width, im.height


def images_to_pdf(
    image_paths: list[Path],
    out_path: Path,
    page_size: str = "fit",
    orientation: str = "auto",
    margin_pt: float = 20.0,
) -> Path:
    """Convert one or more images (JPG/PNG/WEBP/BMP/TIFF) into a combined PDF."""
    if not image_paths:
        raise ValueError("Provide at least one image.")
    temp_dir = out_path.parent / "_img_norm"
    temp_dir.mkdir(exist_ok=True)
    margin = max(0.0, min(72.0, float(margin_pt)))

    doc = pymupdf.open()
    try:
        for raw_path in image_paths:
            norm_path, w_px, h_px = _normalize_image_to_rgb_jpg_or_png(raw_path, temp_dir)
            if page_size.lower() == "fit":
                # Convert pixel dimensions assuming 96 DPI -> points (72/96 = 0.75)
                pw = max(72.0, w_px * 0.75 + margin * 2)
                ph = max(72.0, h_px * 0.75 + margin * 2)
                page = doc.new_page(width=pw, height=ph)
                rect = pymupdf.Rect(margin, margin, pw - margin, ph - margin)
            else:
                base_w, base_h = _PAGE_SIZES_PT.get(page_size.lower(), _PAGE_SIZES_PT["a4"])
                is_landscape = (
                    orientation == "landscape"
                    or (orientation == "auto" and w_px > h_px)
                )
                pw, ph = (base_h, base_w) if is_landscape else (base_w, base_h)
                page = doc.new_page(width=pw, height=ph)
                avail_w = max(20.0, pw - 2 * margin)
                avail_h = max(20.0, ph - 2 * margin)
                scale = min(avail_w / w_px, avail_h / h_px)
                draw_w = w_px * scale
                draw_h = h_px * scale
                x0 = (pw - draw_w) / 2
                y0 = (ph - draw_h) / 2
                rect = pymupdf.Rect(x0, y0, x0 + draw_w, y0 + draw_h)

            page.insert_image(rect, filename=str(norm_path))
        doc.save(out_path, garbage=3, deflate=True)
    finally:
        doc.close()
    return out_path


def _solve_8x8(matrix: list[list[float]], rhs: list[float]) -> list[float]:
    """Solve an 8x8 linear system with partial pivoting using pure Python stdlib."""
    n = len(rhs)
    aug = [row[:] + [rhs[i]] for i, row in enumerate(matrix)]
    for col in range(n):
        piv = max(range(col, n), key=lambda r: abs(aug[r][col]))
        aug[col], aug[piv] = aug[piv], aug[col]
        denom = aug[col][col] or 1e-12
        for r in range(col + 1, n):
            factor = aug[r][col] / denom
            for c in range(col, n + 1):
                aug[r][c] -= factor * aug[col][c]
    sol = [0.0] * n
    for i in range(n - 1, -1, -1):
        s = aug[i][n] - sum(aug[i][j] * sol[j] for j in range(i + 1, n))
        sol[i] = s / (aug[i][i] or 1e-12)
    return sol


def _order_quad_list(pts: list[tuple[float, float]]) -> list[tuple[float, float]]:
    tl = min(pts, key=lambda p: p[0] + p[1])
    br = max(pts, key=lambda p: p[0] + p[1])
    tr = min(pts, key=lambda p: p[1] - p[0])
    bl = max(pts, key=lambda p: p[1] - p[0])
    return [tl, tr, br, bl]


def _perspective_coeffs_pil(
    src_quad: list[tuple[float, float]],
    dst_quad: list[tuple[float, float]],
) -> tuple[float, ...]:
    """Compute 8 coefficients mapping dst (output) coordinates to src (input) coordinates."""
    mat: list[list[float]] = []
    rhs: list[float] = []
    for (sx, sy), (dx, dy) in zip(src_quad, dst_quad):
        mat.append([dx, dy, 1.0, 0.0, 0.0, 0.0, -sx * dx, -sx * dy])
        rhs.append(sx)
        mat.append([0.0, 0.0, 0.0, dx, dy, 1.0, -sy * dx, -sy * dy])
        rhs.append(sy)
    return tuple(_solve_8x8(mat, rhs))


def _scan_process_single_pil(
    src_path: Path,
    out_img: Path,
    quad_norm: list[list[float]] | None,
    filter_mode: str,
) -> None:
    """Pure-Pillow perspective deskew and document enhancement fallback when OpenCV is absent."""
    with Image.open(src_path) as raw:
        im = ImageOps.exif_transpose(raw).convert("RGB")
        w, h = im.size
        if quad_norm and len(quad_norm) == 4:
            pts = _order_quad_list([(float(p[0]) * w, float(p[1]) * h) for p in quad_norm])
            tl, tr, br, bl = pts
            max_w = max(int(math.hypot(br[0] - bl[0], br[1] - bl[1])), int(math.hypot(tr[0] - tl[0], tr[1] - tl[1])), 100)
            max_h = max(int(math.hypot(tr[0] - br[0], tr[1] - br[1])), int(math.hypot(tl[0] - bl[0], tl[1] - bl[1])), 100)
            dst = [(0.0, 0.0), (float(max_w - 1), 0.0), (float(max_w - 1), float(max_h - 1)), (0.0, float(max_h - 1))]
            coeffs = _perspective_coeffs_pil(pts, dst)
            im = im.transform((max_w, max_h), Image.Transform.PERSPECTIVE, coeffs, Image.Resampling.BICUBIC)

        mode = filter_mode.lower()
        if mode == "grayscale":
            im = ImageOps.grayscale(im).convert("RGB")
        elif mode == "bw":
            gray = ImageOps.autocontrast(ImageOps.grayscale(im), cutoff=2)
            im = gray.point(lambda p: 255 if p > 145 else 0).convert("RGB")
        elif mode == "enhance":
            im = ImageOps.autocontrast(im, cutoff=1)
            im = ImageEnhance.Contrast(im).enhance(1.35)
            im = im.filter(ImageFilter.SHARPEN)

        im.save(out_img, format="JPEG", quality=92)


def _order_quad_points(pts: Any) -> Any:
    rect = np.zeros((4, 2), dtype="float32")
    s = pts.sum(axis=1)
    rect[0] = pts[np.argmin(s)]  # top-left
    rect[2] = pts[np.argmax(s)]  # bottom-right
    diff = np.diff(pts, axis=1)
    rect[1] = pts[np.argmin(diff)]  # top-right
    rect[3] = pts[np.argmax(diff)]  # bottom-left
    return rect


def _auto_detect_document_quad(img: Any) -> Any | None:
    h, w = img.shape[:2]
    ratio = 800.0 / max(h, w, 1)
    resized = cv2.resize(img, (max(1, int(w * ratio)), max(1, int(h * ratio)))) if ratio < 1.0 else img.copy()
    scale = 1.0 / (ratio if ratio < 1.0 else 1.0)

    gray = cv2.cvtColor(resized, cv2.COLOR_BGR2GRAY)
    blur = cv2.GaussianBlur(gray, (5, 5), 0)
    edged = cv2.Canny(blur, 60, 180)
    contours, _ = cv2.findContours(edged, cv2.RETR_LIST, cv2.CHAIN_APPROX_SIMPLE)
    contours = sorted(contours, key=cv2.contourArea, reverse=True)[:8]

    min_area = (resized.shape[0] * resized.shape[1]) * 0.2
    for c in contours:
        if cv2.contourArea(c) < min_area:
            continue
        peri = cv2.arcLength(c, True)
        approx = cv2.approxPolyDP(c, 0.02 * peri, True)
        if len(approx) == 4:
            return _order_quad_points(approx.reshape(4, 2).astype("float32") * scale)
    return None


def _apply_scan_filter(img: Any, filter_mode: str) -> Any:
    mode = filter_mode.lower()
    if mode == "grayscale":
        return cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
    if mode == "bw":
        gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
        return cv2.adaptiveThreshold(
            gray, 255, cv2.ADAPTIVE_THRESH_GAUSSIAN_C, cv2.THRESH_BINARY, 21, 11
        )
    if mode == "enhance":
        lab = cv2.cvtColor(img, cv2.COLOR_BGR2LAB)
        l, a, b = cv2.split(lab)
        clahe = cv2.createCLAHE(clipLimit=2.2, tileGridSize=(8, 8))
        l2 = clahe.apply(l)
        merged = cv2.merge((l2, a, b))
        boosted = cv2.cvtColor(merged, cv2.COLOR_LAB2BGR)
        kernel = np.array([[0, -0.4, 0], [-0.4, 2.6, -0.4], [0, -0.4, 0]])
        return cv2.filter2D(boosted, -1, kernel)
    return img


def scan_process_images(
    items: list[dict[str, Any]],
    out_path: Path,
    page_size: str = "a4",
) -> Path:
    """Apply optional/auto perspective deskew + document enhancement filters and assemble into PDF.

    items: [{"path": Path, "quad_norm": [[x,y], ...] | None, "filter": "enhance|bw|grayscale|color", "auto_crop": bool}]
    """
    if not items:
        raise ValueError("No scanned pages provided.")

    processed_paths: list[Path] = []
    temp_dir = out_path.parent / "_scan_proc"
    temp_dir.mkdir(exist_ok=True)

    for idx, item in enumerate(items):
        src_path: Path = item["path"]
        out_img = temp_dir / f"scan_{idx + 1}.jpg"
        if not _HAS_CV2:
            _scan_process_single_pil(src_path, out_img, item.get("quad_norm"), item.get("filter", "enhance"))
            processed_paths.append(out_img)
            continue

        img = cv2.imread(str(src_path))
        if img is None:
            raise ValueError(f"Could not decode scanned image '{src_path.name}'.")

        h, w = img.shape[:2]
        quad_norm = item.get("quad_norm")
        pts = None
        if quad_norm and len(quad_norm) == 4:
            pts = _order_quad_points(np.array([[p[0] * w, p[1] * h] for p in quad_norm], dtype="float32"))
        elif item.get("auto_crop", True):
            pts = _auto_detect_document_quad(img)

        if pts is not None:
            (tl, tr, br, bl) = pts
            max_w = max(int(np.linalg.norm(br - bl)), int(np.linalg.norm(tr - tl)), 100)
            max_h = max(int(np.linalg.norm(tr - br)), int(np.linalg.norm(tl - bl)), 100)
            dst = np.array([[0, 0], [max_w - 1, 0], [max_w - 1, max_h - 1], [0, max_h - 1]], dtype="float32")
            matrix = cv2.getPerspectiveTransform(pts, dst)
            img = cv2.warpPerspective(img, matrix, (max_w, max_h))

        filtered = _apply_scan_filter(img, item.get("filter", "enhance"))
        cv2.imwrite(str(out_img), filtered, [int(cv2.IMWRITE_JPEG_QUALITY), 92])
        processed_paths.append(out_img)

    return images_to_pdf(processed_paths, out_path, page_size=page_size, orientation="auto", margin_pt=14.0)
