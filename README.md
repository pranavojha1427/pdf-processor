# FreePDF Studio

A 100% free, local-first web application replicating a full-featured PDF suite on your own machine—no subscriptions, no upload limits, and no files leaving your computer.

## Features

**45 Local PDF Tools** across 11 categories (with 5 AI PDF tools intentionally marked **On Hold**):

- **Compress**: Compress PDF (`PyMuPDF` image/font optimization + optional Ghostscript)
- **Convert & OCR**: Universal PDF Converter hub, Searchable PDF OCR (Tesseract / RapidOCR / Windows built-in WinRT OCR), PDF to PDF/A
- **PDF to Image / Image to PDF**: PDF to JPG, PDF to PNG, JPG/Images to PDF (with EXIF auto-orientation)
- **PDF to Office & Office to PDF**: PDF ↔ Word (`.docx`), PDF → Excel (`.xlsx`), PDF → PowerPoint (`.pptx`), Word / Excel / PowerPoint to PDF (native MS Office COM automation on Windows with LibreOffice & OOXML-to-Chrome headless fallbacks)
- **OpenOffice & iWork to PDF**: ODT, ODS, ODP, Apple Pages (`QuickLook/Preview.pdf`) to PDF
- **Convert to PDF**: TXT, RTF, HWP / HWPX, HTML / Web URL, EPUB, ZIP-to-PDF bundle (with Zip-Slip protection), CSV to PDF
- **Organize**: Merge, Split, Rotate, Delete Pages, Extract Pages, and interactive Multi-PDF Visual Page Organizer
- **Edit & Studio**: Visual PDF Editor, PDF Annotator, PDF Reader (search + text layer inspection), Page / Bates Numbering, Crop PDF, True Irreversible Redaction (text/regex/box + metadata scrub), Watermark PDF, Form Filler, Local Share Links (expiring PIN + download limit)
- **Fill, Sign & Protect**: Visual + PKCS#7 X.509 Digital Signing, Self-Hosted Request Signatures (with SHA-256 Audit Certificate), Unlock PDF, Protect PDF (AES-256), Flatten PDF
- **Scan**: Camera / Image PDF Scanner with OpenCV 4-corner perspective warp and enhancement filters

## Quick Start (Windows)

```powershell
.\start.ps1
```

This creates `backend\.venv` if needed, launches the FastAPI + Uvicorn server on `http://127.0.0.1:8000`, and opens FreePDF Studio in your browser.

### Manual Run

```powershell
python -m venv --system-site-packages backend\.venv
.\backend\.venv\Scripts\python.exe -m pip install -r backend\requirements.txt
.\backend\.venv\Scripts\python.exe -m uvicorn backend.app.main:app --host 127.0.0.1 --port 8000
```

### Optional Open-Source Engines

Core tools work out of the box with Chrome/Edge, Microsoft Office (if installed), Windows OCR, and Python libraries (`pymupdf`, `pdfplumber`, `opencv-python`, `cryptography`, etc.). You can optionally install LibreOffice, Ghostscript, and Tesseract via:

```powershell
.\scripts\setup-tools.ps1
```

## Architecture

- **Backend**: Modular FastAPI service ([backend/app/main.py](backend/app/main.py)) with clean router/service separation, SQLite persistence for share links and signature requests, and automatic temp job TTL cleanup.
- **Frontend**: Zero-build ES6+ SPA ([frontend/index.html](frontend/index.html)) with dedicated workspaces for the tool dashboard, conversion pipeline, visual page organizer, interactive PDF studio, camera scanner, and signing/sharing portals.

## Tests

```powershell
.\backend\.venv\Scripts\python.exe -m unittest backend/tests/test_suite.py -v
```
