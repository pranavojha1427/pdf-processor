"""Comprehensive end-to-end automated tests for all 45 active PDF Suite tools."""

from __future__ import annotations

import base64
import io
import json
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path

import cv2
import numpy as np
import pymupdf
import xlsxwriter
from fastapi.testclient import TestClient
from PIL import Image, ImageDraw, ImageFont
from pptx import Presentation

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from backend.app.core.storage import init_db, safe_extract_zip  # noqa: E402
from backend.app.main import app  # noqa: E402


def _make_sample_pdf(pages_text: list[str], with_table: bool = False, with_acroform: bool = False) -> bytes:
    doc = pymupdf.open()
    for idx, text in enumerate(pages_text):
        page = doc.new_page(width=595, height=842)
        page.insert_text(pymupdf.Point(50, 72), text, fontsize=14, fontname="helv")
        if with_table and idx == 0:
            # Draw bordered grid table for pdfplumber extraction
            x_cols = [50, 200, 350]
            y_rows = [120, 150, 180]
            for y in y_rows:
                page.draw_line(pymupdf.Point(x_cols[0], y), pymupdf.Point(x_cols[-1], y))
            for x in x_cols:
                page.draw_line(pymupdf.Point(x, y_rows[0]), pymupdf.Point(x, y_rows[-1]))
            page.insert_text(pymupdf.Point(60, 140), "Item", fontsize=11)
            page.insert_text(pymupdf.Point(210, 140), "Price", fontsize=11)
            page.insert_text(pymupdf.Point(60, 170), "Widget", fontsize=11)
            page.insert_text(pymupdf.Point(210, 170), "$25", fontsize=11)
        if with_acroform and idx == 0:
            w1 = pymupdf.Widget()
            w1.field_name = "full_name"
            w1.field_type = pymupdf.PDF_WIDGET_TYPE_TEXT
            w1.rect = pymupdf.Rect(50, 220, 260, 248)
            w1.field_value = ""
            page.add_widget(w1)

            w2 = pymupdf.Widget()
            w2.field_name = "agree_terms"
            w2.field_type = pymupdf.PDF_WIDGET_TYPE_CHECKBOX
            w2.rect = pymupdf.Rect(50, 265, 70, 285)
            page.add_widget(w2)

    data = doc.tobytes()
    doc.close()
    return data


def _make_png_bytes(text: str = "SCAN OCR TEST 2026", color=(255, 255, 255)) -> bytes:
    im = Image.new("RGB", (640, 220), color)
    draw = ImageDraw.Draw(im)
    try:
        font = ImageFont.truetype("arial.ttf", 34)
    except Exception:
        font = ImageFont.load_default()
    draw.text((30, 80), text, fill=(0, 0, 0), font=font)
    buf = io.BytesIO()
    im.save(buf, format="PNG")
    return buf.getvalue()


def _make_scanned_pdf(text: str = "INVOICE NUMBER 90421") -> bytes:
    png = _make_png_bytes(text)
    doc = pymupdf.open()
    page = doc.new_page(width=640, height=220)
    page.insert_image(pymupdf.Rect(0, 0, 640, 220), stream=png)
    data = doc.tobytes()
    doc.close()
    return data


def _make_docx_bytes(paragraph_text: str) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(
            "[Content_Types].xml",
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
            '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
            '<Default Extension="xml" ContentType="application/xml"/>'
            '<Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>'
            "</Types>",
        )
        zf.writestr(
            "_rels/.rels",
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="word/document.xml"/>'
            "</Relationships>",
        )
        zf.writestr(
            "word/document.xml",
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
            f"<w:body><w:p><w:r><w:t>{paragraph_text}</w:t></w:r></w:p></w:body></w:document>",
        )
    return buf.getvalue()


def _make_xlsx_bytes() -> bytes:
    with tempfile.NamedTemporaryFile(suffix=".xlsx", delete=False) as tf:
        tmp_path = Path(tf.name)
    try:
        wb = xlsxwriter.Workbook(str(tmp_path))
        ws = wb.add_worksheet("Sales")
        ws.write(0, 0, "Product")
        ws.write(0, 1, "Amount")
        ws.write(1, 0, "Alpha")
        ws.write(1, 1, 500)
        wb.close()
        return tmp_path.read_bytes()
    finally:
        tmp_path.unlink(missing_ok=True)


def _make_pptx_bytes() -> bytes:
    prs = Presentation()
    slide = prs.slides.add_slide(prs.slide_layouts[1])
    slide.shapes.title.text = "Deck Title"
    slide.placeholders[1].text = "Slide body text"
    buf = io.BytesIO()
    prs.save(buf)
    return buf.getvalue()


def _make_odf_bytes(text: str) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(
            "content.xml",
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<office:document-content xmlns:office="urn:oasis:names:tc:opendocument:xmlns:office:1.0" '
            'xmlns:text="urn:oasis:names:tc:opendocument:xmlns:text:1.0">'
            f"<office:body><office:text><text:p>{text}</text:p></office:text></office:body>"
            "</office:document-content>",
        )
    return buf.getvalue()


def _make_epub_bytes(text: str) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(
            "META-INF/container.xml",
            '<?xml version="1.0"?><container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container">'
            '<rootfiles><rootfile full-path="OEBPS/content.opf" media-type="application/oebps-package+xml"/></rootfiles></container>',
        )
        zf.writestr(
            "OEBPS/content.opf",
            '<?xml version="1.0"?><package xmlns="http://www.idpf.org/2007/opf" version="2.0">'
            '<manifest><item id="c1" href="chap1.xhtml" media-type="application/xhtml+xml"/></manifest>'
            '<spine><itemref idref="c1"/></spine></package>',
        )
        zf.writestr("OEBPS/chap1.xhtml", f"<html><body><h1>Chapter 1</h1><p>{text}</p></body></html>")
    return buf.getvalue()


def _make_hwpx_bytes(text: str) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(
            "Contents/section0.xml",
            f'<?xml version="1.0" encoding="UTF-8"?><hs:sec xmlns:hs="http://www.hancom.co.kr/hwpml/2011/section"><hp:p xmlns:hp="http://www.hancom.co.kr/hwpml/2011/paragraph"><hp:t>{text}</hp:t></hp:p></hs:sec>',
        )
    return buf.getvalue()


def _make_pages_bytes(embedded_pdf: bytes) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("QuickLook/Preview.pdf", embedded_pdf)
    return buf.getvalue()


class PdfSuiteEndToEndTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        init_db()
        cls.client = TestClient(app)
        cls.pdf3 = _make_sample_pdf(
            ["Page One TOP_SECRET_SSN_123-45-6789 email test@example.com", "Page Two Hello", "Page Three End"],
            with_table=True,
            with_acroform=True,
        )
        cls.pdf1 = _make_sample_pdf(["Single Page Doc"])
        cls.png_bytes = _make_png_bytes("PHOTO TEXT")

    def test_01_system_and_spa(self) -> None:
        r = self.client.get("/")
        self.assertEqual(r.status_code, 200)
        self.assertIn("FreePDF", r.text)

        h = self.client.get("/api/health")
        self.assertEqual(h.status_code, 200)
        self.assertEqual(h.json()["status"], "ok")

        c = self.client.get("/api/capabilities")
        self.assertEqual(c.status_code, 200)
        caps = c.json()
        self.assertEqual(caps["ai_tools_status"], "ready")
        self.assertIn("ai", caps)
        self.assertTrue(caps["browsers"]["headless_pdf"])

    def test_02_preview_inspect_and_search(self) -> None:
        r = self.client.post("/api/preview/session", files={"file": ("doc.pdf", self.pdf3, "application/pdf")})
        self.assertEqual(r.status_code, 200, r.text)
        meta = r.json()
        self.assertEqual(meta["page_count"], 3)
        sid = meta["session_id"]

        img_r = self.client.get(f"/api/preview/{sid}/page/1?dpi=72")
        self.assertEqual(img_r.status_code, 200)
        self.assertTrue(img_r.content.startswith(b"\x89PNG"))

        ins = self.client.get(f"/api/preview/{sid}/inspect/1").json()
        self.assertTrue(len(ins["lines"]) >= 1)
        self.assertEqual(len(ins["widgets"]), 2)

        sr = self.client.get(f"/api/preview/{sid}/search?q=TOP_SECRET").json()
        self.assertEqual(sr["hits"][0]["page_number"], 1)

    def test_03_organize_tools(self) -> None:
        # Merge
        m = self.client.post(
            "/api/organize/merge",
            files=[("files", ("a.pdf", self.pdf3, "application/pdf")), ("files", ("b.pdf", self.pdf1, "application/pdf"))],
        )
        self.assertEqual(m.status_code, 200)
        with pymupdf.open(stream=m.content, filetype="pdf") as d:
            self.assertEqual(len(d), 4)

        # Split
        sp = self.client.post(
            "/api/organize/split",
            files={"file": ("a.pdf", self.pdf3, "application/pdf")},
            data={"mode": "single_pages"},
        )
        self.assertEqual(sp.status_code, 200)
        with zipfile.ZipFile(io.BytesIO(sp.content)) as zf:
            self.assertEqual(len(zf.namelist()), 3)

        # Rotate
        rot = self.client.post(
            "/api/organize/rotate",
            files={"file": ("a.pdf", self.pdf3, "application/pdf")},
            data={"angle": "90", "pages_spec": "2"},
        )
        self.assertEqual(rot.status_code, 200)
        with pymupdf.open(stream=rot.content, filetype="pdf") as d:
            self.assertEqual(d[1].rotation, 90)

        # Delete
        dl = self.client.post(
            "/api/organize/delete",
            files={"file": ("a.pdf", self.pdf3, "application/pdf")},
            data={"pages_spec": "2"},
        )
        self.assertEqual(dl.status_code, 200)
        with pymupdf.open(stream=dl.content, filetype="pdf") as d:
            self.assertEqual(len(d), 2)

        # Extract
        ex = self.client.post(
            "/api/organize/extract",
            files={"file": ("a.pdf", self.pdf3, "application/pdf")},
            data={"pages_spec": "3,1", "separate": "false"},
        )
        self.assertEqual(ex.status_code, 200)
        with pymupdf.open(stream=ex.content, filetype="pdf") as d:
            self.assertEqual(len(d), 2)
            self.assertIn("Page Three", d[0].get_text())

        # Organize Plan
        plan = json.dumps([{"sourceIndex": 0, "pageNumber": 2, "rotation": 180}, {"blank": True, "width": 500, "height": 700}])
        op = self.client.post(
            "/api/organize/plan",
            files=[("files", ("a.pdf", self.pdf3, "application/pdf"))],
            data={"plan_json": plan},
        )
        self.assertEqual(op.status_code, 200)
        with pymupdf.open(stream=op.content, filetype="pdf") as d:
            self.assertEqual(len(d), 2)
            self.assertEqual(d[0].rotation, 180)

    def test_04_compress_ocr_pdfa(self) -> None:
        scanned = _make_scanned_pdf("INVOICE NUMBER 90421")
        comp = self.client.post(
            "/api/compress",
            files={"file": ("scan.pdf", scanned, "application/pdf")},
            data={"level": "extreme"},
        )
        self.assertEqual(comp.status_code, 200)
        self.assertTrue(comp.content.startswith(b"%PDF-"))

        ocr = self.client.post(
            "/api/ocr",
            files={"file": ("scan.pdf", scanned, "application/pdf")},
            data={"output_mode": "pdf", "dpi": "200", "skip_existing_text": "false"},
        )
        self.assertEqual(ocr.status_code, 200, ocr.text)
        with pymupdf.open(stream=ocr.content, filetype="pdf") as d:
            txt = d[0].get_text()
            self.assertIn("90421", txt)

        pdfa = self.client.post(
            "/api/convert/pdfa",
            files={"file": ("doc.pdf", self.pdf1, "application/pdf")},
            data={"level": "2b"},
        )
        self.assertEqual(pdfa.status_code, 200)
        with pymupdf.open(stream=pdfa.content, filetype="pdf") as d:
            self.assertIn("pdfaid:part", d.get_xml_metadata())

    def test_05_images_and_scanner(self) -> None:
        r_jpg = self.client.post("/api/images/pdf-to-jpg", files={"file": ("a.pdf", self.pdf3, "application/pdf")})
        self.assertEqual(r_jpg.status_code, 200)
        with zipfile.ZipFile(io.BytesIO(r_jpg.content)) as zf:
            self.assertEqual(len(zf.namelist()), 3)

        r_png = self.client.post("/api/images/pdf-to-png", files={"file": ("a.pdf", self.pdf1, "application/pdf")})
        self.assertEqual(r_png.status_code, 200)
        self.assertTrue(r_png.content.startswith(b"\x89PNG"))

        r_i2p = self.client.post(
            "/api/images/to-pdf",
            files=[("files", ("img.png", self.png_bytes, "image/png"))],
            data={"page_size": "a4"},
        )
        self.assertEqual(r_i2p.status_code, 200)
        self.assertTrue(r_i2p.content.startswith(b"%PDF-"))

        # Scanner: white document rectangle on dark backdrop
        canvas_img = np.zeros((500, 400, 3), dtype=np.uint8)
        cv2.rectangle(canvas_img, (40, 40), (360, 460), (245, 245, 245), -1)
        cv2.putText(canvas_img, "RECEIPT", (90, 140), cv2.FONT_HERSHEY_SIMPLEX, 1.1, (10, 10, 10), 2)
        ok, enc = cv2.imencode(".jpg", canvas_img)
        self.assertTrue(ok)
        r_scan = self.client.post(
            "/api/images/scan-process",
            files=[("files", ("cam.jpg", enc.tobytes(), "image/jpeg"))],
            data={"options_json": json.dumps([{"filter": "bw", "auto_crop": True}])},
        )
        self.assertEqual(r_scan.status_code, 200, r_scan.text)
        self.assertTrue(r_scan.content.startswith(b"%PDF-"))

        # Verify pure-Pillow fallback (used on slim serverless builds without OpenCV)
        from backend.app.services.images import _scan_process_single_pil
        from backend.app.services.security_sign import _clean_signature_transparency_pil

        with tempfile.TemporaryDirectory() as td:
            src_jpg = Path(td) / "cam.jpg"
            out_jpg = Path(td) / "pil_out.jpg"
            src_jpg.write_bytes(enc.tobytes())
            _scan_process_single_pil(src_jpg, out_jpg, [[0.1, 0.1], [0.9, 0.1], [0.9, 0.9], [0.1, 0.9]], "enhance")
            self.assertTrue(out_jpg.exists() and out_jpg.stat().st_size > 100)
        cleaned_sig = _clean_signature_transparency_pil(self.png_bytes)
        self.assertTrue(cleaned_sig.startswith(b"\x89PNG"))

    def test_06_conversions_suite(self) -> None:
        # PDF -> Word (flow and exact) / Excel (smart and tables_only) / PPT (editable and visual)
        for w_mode in ("flow", "exact"):
            w = self.client.post(
                "/api/convert/pdf-to-word",
                files={"file": ("doc.pdf", self.pdf3, "application/pdf")},
                data={"mode": w_mode},
            )
            self.assertEqual(w.status_code, 200, w.text)
            with zipfile.ZipFile(io.BytesIO(w.content)) as zf:
                doc_xml = zf.read("word/document.xml").decode("utf-8")
                self.assertIn("Page One", doc_xml)
                self.assertIn("<w:tbl>", doc_xml)
                self.assertIn("Widget", doc_xml)
                # Ensure table text was not duplicated outside table
                self.assertEqual(doc_xml.count("Widget"), 1, f"Duplicate table text in mode={w_mode}")

        for xl_mode in ("smart", "tables_only"):
            xl = self.client.post(
                "/api/convert/pdf-to-excel",
                files={"file": ("doc.pdf", self.pdf3, "application/pdf")},
                data={"mode": xl_mode},
            )
            self.assertEqual(xl.status_code, 200, xl.text)
            self.assertTrue(zipfile.is_zipfile(io.BytesIO(xl.content)))

        for ppt_mode in ("editable", "visual"):
            ppt = self.client.post(
                "/api/convert/pdf-to-ppt",
                files={"file": ("doc.pdf", self.pdf3, "application/pdf")},
                data={"mode": ppt_mode},
            )
            self.assertEqual(ppt.status_code, 200, ppt.text)
            self.assertTrue(zipfile.is_zipfile(io.BytesIO(ppt.content)))

        # Office, OpenOffice & Convert-to-PDF formats
        format_cases = [
            ("/api/convert/office-to-pdf", "sample.docx", _make_docx_bytes("Hello DOCX PDF"), "application/vnd.openxmlformats-officedocument.wordprocessingml.document"),
            ("/api/convert/office-to-pdf", "sheet.xlsx", _make_xlsx_bytes(), "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"),
            ("/api/convert/office-to-pdf", "deck.pptx", _make_pptx_bytes(), "application/vnd.openxmlformats-officedocument.presentationml.presentation"),
            ("/api/convert/office-to-pdf", "doc.odt", _make_odf_bytes("ODT Content"), "application/vnd.oasis.opendocument.text"),
            ("/api/convert/office-to-pdf", "calc.ods", _make_odf_bytes("ODS Content"), "application/vnd.oasis.opendocument.spreadsheet"),
            ("/api/convert/office-to-pdf", "pres.odp", _make_odf_bytes("ODP Content"), "application/vnd.oasis.opendocument.presentation"),
            ("/api/convert/txt-to-pdf", "note.txt", b"Plain text line 1\nLine 2", "text/plain"),
            ("/api/convert/rtf-to-pdf", "doc.rtf", rb"{\rtf1\ansi Hello RTF World\par Second Line}", "application/rtf"),
            ("/api/convert/html-to-pdf", "page.html", b"<html><body><h1>HTML Render</h1></body></html>", "text/html"),
            ("/api/convert/csv-to-pdf", "data.csv", b"Name,Score\nAlice,95\nBob,88", "text/csv"),
            ("/api/convert/epub-to-pdf", "book.epub", _make_epub_bytes("EPUB Chapter Text"), "application/epub+zip"),
            ("/api/convert/hwp-to-pdf", "hangul.hwpx", _make_hwpx_bytes("HWPX Korean Doc"), "application/octet-stream"),
            ("/api/convert/pages-to-pdf", "apple.pages", _make_pages_bytes(self.pdf1), "application/octet-stream"),
        ]
        for endpoint, fname, payload, mime in format_cases:
            with self.subTest(endpoint=endpoint, fname=fname):
                resp = self.client.post(endpoint, files={"file": (fname, payload, mime)})
                self.assertEqual(resp.status_code, 200, f"{fname}: {resp.text}")
                self.assertTrue(resp.content.startswith(b"%PDF-"))

        # ZIP -> PDF + Zip-Slip protection check
        zbuf = io.BytesIO()
        with zipfile.ZipFile(zbuf, "w") as zf:
            zf.writestr("01.txt", "Inside zip txt")
            zf.writestr("02.pdf", self.pdf1)
        zresp = self.client.post("/api/convert/zip-to-pdf", files={"file": ("bundle.zip", zbuf.getvalue(), "application/zip")})
        self.assertEqual(zresp.status_code, 200, zresp.text)
        with pymupdf.open(stream=zresp.content, filetype="pdf") as d:
            self.assertEqual(len(d), 2)

        with tempfile.TemporaryDirectory() as td:
            evil_zip = Path(td) / "evil.zip"
            with zipfile.ZipFile(evil_zip, "w") as zf:
                zf.writestr("../../outside.txt", "blocked")
            with self.assertRaises(ValueError):
                safe_extract_zip(evil_zip, Path(td) / "out")

        # Hub endpoint
        hub = self.client.post(
            "/api/convert/auto",
            files={"file": ("doc.pdf", self.pdf1, "application/pdf")},
            data={"target_format": "png"},
        )
        self.assertEqual(hub.status_code, 200)
        self.assertTrue(hub.content.startswith(b"\x89PNG"))

    def test_07_edit_redact_crop_watermark_forms(self) -> None:
        # True Redaction: keyword + regex + box
        red = self.client.post(
            "/api/edit/redact",
            files={"file": ("doc.pdf", self.pdf3, "application/pdf")},
            data={
                "boxes_json": json.dumps([{"page_number": 2, "bbox_norm": [0.05, 0.05, 0.5, 0.2]}]),
                "keywords_json": json.dumps(["TOP_SECRET_SSN_123-45-6789"]),
                "regex_json": json.dumps([r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}"]),
                "scrub_metadata": "true",
            },
        )
        self.assertEqual(red.status_code, 200, red.text)
        with pymupdf.open(stream=red.content, filetype="pdf") as d:
            p1_txt = d[0].get_text()
            self.assertNotIn("TOP_SECRET", p1_txt)
            self.assertNotIn("test@example.com", p1_txt)

        # Page Numbers
        num = self.client.post(
            "/api/edit/number-pages",
            files={"file": ("doc.pdf", self.pdf3, "application/pdf")},
            data={"pattern": "Pg {n}/{total}", "position": "bottom-right"},
        )
        self.assertEqual(num.status_code, 200)
        with pymupdf.open(stream=num.content, filetype="pdf") as d:
            self.assertIn("Pg 2/3", d[1].get_text())

        # Crop
        crop = self.client.post(
            "/api/edit/crop",
            files={"file": ("doc.pdf", self.pdf1, "application/pdf")},
            data={"crop_norm_json": json.dumps([0.1, 0.1, 0.9, 0.9]), "apply_to": "all"},
        )
        self.assertEqual(crop.status_code, 200)
        with pymupdf.open(stream=crop.content, filetype="pdf") as d:
            self.assertLess(d[0].cropbox.width, 500)

        # Watermark
        wm = self.client.post(
            "/api/edit/watermark",
            files={"file": ("doc.pdf", self.pdf1, "application/pdf")},
            data={"text": "CONFIDENTIAL", "opacity": "0.3", "tile": "true"},
        )
        self.assertEqual(wm.status_code, 200)
        self.assertTrue(wm.content.startswith(b"%PDF-"))

        # Edit + Annotate
        ed = self.client.post(
            "/api/edit/apply",
            files={"file": ("doc.pdf", self.pdf1, "application/pdf")},
            data={"operations_json": json.dumps([{"page_number": 1, "type": "text", "bbox_norm": [0.1, 0.4, 0.6, 0.5], "text": "Inserted Stamp"}])},
        )
        self.assertEqual(ed.status_code, 200)
        with pymupdf.open(stream=ed.content, filetype="pdf") as d:
            self.assertIn("Inserted Stamp", d[0].get_text())

        an = self.client.post(
            "/api/edit/annotate",
            files={"file": ("doc.pdf", self.pdf1, "application/pdf")},
            data={"annotations_json": json.dumps([{"page_number": 1, "type": "highlight", "bbox_norm": [0.05, 0.05, 0.5, 0.15]}])},
        )
        self.assertEqual(an.status_code, 200)
        with pymupdf.open(stream=an.content, filetype="pdf") as d:
            self.assertGreaterEqual(len(list(d[0].annots())), 1)

        # Forms Fill + Flatten
        fm = self.client.post(
            "/api/edit/forms/fill",
            files={"file": ("form.pdf", self.pdf3, "application/pdf")},
            data={
                "field_values_json": json.dumps({"full_name": "Jane Doe", "agree_terms": True}),
                "flatten": "true",
            },
        )
        self.assertEqual(fm.status_code, 200)
        with pymupdf.open(stream=fm.content, filetype="pdf") as d:
            self.assertEqual(len(list(d[0].widgets())), 0)

    def test_08_security_sign_and_share(self) -> None:
        # Protect + Unlock round-trip
        prot = self.client.post(
            "/api/security/protect",
            files={"file": ("doc.pdf", self.pdf1, "application/pdf")},
            data={"user_password": "secret123", "allow_print": "true"},
        )
        self.assertEqual(prot.status_code, 200)
        with pymupdf.open(stream=prot.content, filetype="pdf") as d:
            self.assertTrue(d.needs_pass)

        bad_unlock = self.client.post(
            "/api/security/unlock",
            files={"file": ("locked.pdf", prot.content, "application/pdf")},
            data={"password": "wrong"},
        )
        self.assertEqual(bad_unlock.status_code, 400)

        ok_unlock = self.client.post(
            "/api/security/unlock",
            files={"file": ("locked.pdf", prot.content, "application/pdf")},
            data={"password": "secret123"},
        )
        self.assertEqual(ok_unlock.status_code, 200)
        with pymupdf.open(stream=ok_unlock.content, filetype="pdf") as d:
            self.assertFalse(d.needs_pass)

        # Flatten
        fl = self.client.post("/api/security/flatten", files={"file": ("form.pdf", self.pdf3, "application/pdf")})
        self.assertEqual(fl.status_code, 200)
        with pymupdf.open(stream=fl.content, filetype="pdf") as d:
            self.assertEqual(len(list(d[0].widgets())), 0)

        # Sign PDF (visual + PKCS#7 digital signature)
        sig_b64 = "data:image/png;base64," + base64.b64encode(self.png_bytes).decode("ascii")
        sg = self.client.post(
            "/api/sign/apply",
            files={"file": ("doc.pdf", self.pdf1, "application/pdf")},
            data={
                "placements_json": json.dumps([{"page_number": 1, "bbox_norm": [0.1, 0.7, 0.4, 0.85], "data_url": sig_b64}]),
                "add_crypto_signature": "true",
                "signer_name": "Alex Signer",
            },
        )
        self.assertEqual(sg.status_code, 200, sg.text)
        self.assertIn(b"/SubFilter /adbe.pkcs7.detached", sg.content)
        with pymupdf.open(stream=sg.content, filetype="pdf") as d:
            self.assertGreaterEqual(len(d), 1)

        # Self-Hosted Request Signatures workflow
        rq = self.client.post(
            "/api/sign/requests",
            files={"file": ("contract.pdf", self.pdf1, "application/pdf")},
            data={
                "title": "NDA",
                "signers_json": json.dumps([{"name": "Alice", "email": "", "page_number": 1, "x_norm": 0.1, "y_norm": 0.7, "w_norm": 0.25, "h_norm": 0.1}]),
            },
        )
        self.assertEqual(rq.status_code, 200, rq.text)
        req_data = rq.json()
        stoken = req_data["signers"][0]["signer_token"]
        sub = self.client.post(f"/api/sign/signer/{stoken}/submit", data={"signature_data_url": sig_b64})
        self.assertEqual(sub.status_code, 200, sub.text)
        self.assertEqual(sub.json()["status"], "completed")

        dl_req = self.client.get(f"/api/sign/requests/{req_data['request_id']}/download")
        self.assertEqual(dl_req.status_code, 200)
        with pymupdf.open(stream=dl_req.content, filetype="pdf") as d:
            self.assertEqual(len(d), 2)  # Original + Audit Certificate page
            self.assertIn("Signature Audit Certificate", d[1].get_text())

        # Share PDF with PIN + max download cap
        sh = self.client.post(
            "/api/share/create",
            files={"file": ("shared.pdf", self.pdf1, "application/pdf")},
            data={"expires_minutes": "15", "pin": "4321", "max_downloads": "1"},
        )
        self.assertEqual(sh.status_code, 200)
        token = sh.json()["token"]
        bad_dl = self.client.post(f"/api/share/{token}/download", data={"pin": "0000"})
        self.assertEqual(bad_dl.status_code, 400)
        ok_dl = self.client.post(f"/api/share/{token}/download", data={"pin": "4321"})
        self.assertEqual(ok_dl.status_code, 200)
        self.assertTrue(ok_dl.content.startswith(b"%PDF-"))
        cap_dl = self.client.post(f"/api/share/{token}/download", data={"pin": "4321"})
        self.assertEqual(cap_dl.status_code, 403)

    def test_09_invoice_docx_fidelity(self) -> None:
        from backend.app.services.doc_convert import _docx_to_html

        doc_xml = (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
            '<w:body>'
            '<w:p><w:r><w:rPr><w:b/><w:sz w:val="22"/></w:rPr><w:t>ACME CONSULTING CORP.</w:t></w:r></w:p>'
            '<w:p><w:pPr><w:jc w:val="center"/><w:spacing w:before="80" w:after="80"/></w:pPr>'
            '<w:r><w:rPr><w:b/><w:u w:val="single"/><w:sz w:val="28"/></w:rPr><w:t>INVOICE</w:t></w:r></w:p>'
            '<w:p><w:pPr><w:tabs><w:tab w:val="right" w:pos="9000"/></w:tabs></w:pPr>'
            '<w:r><w:t>NORTHWIND TRADERS LTD.</w:t></w:r><w:r><w:tab/></w:r><w:r><w:t>Date: 05.12.2026</w:t></w:r></w:p>'
            '<w:tbl><w:tblGrid><w:gridCol w:w="900"/><w:gridCol w:w="4500"/><w:gridCol w:w="1800"/><w:gridCol w:w="2100"/></w:tblGrid>'
            '<w:tr><w:tc><w:p><w:r><w:t>Sl No</w:t></w:r></w:p></w:tc><w:tc><w:p><w:r><w:t>PARTICULAR</w:t></w:r></w:p></w:tc>'
            '<w:tc><w:p><w:r><w:t>RATE/DAY</w:t></w:r></w:p></w:tc><w:tc><w:p><w:r><w:t>AMOUNT</w:t></w:r></w:p></w:tc></w:tr>'
            '<w:tr><w:tc><w:p><w:r><w:t>1</w:t></w:r></w:p></w:tc><w:tc><w:p><w:r><w:t>RAW MATERIAL FEEDING</w:t></w:r></w:p></w:tc>'
            '<w:tc><w:p><w:r><w:t>1666.66</w:t></w:r></w:p></w:tc><w:tc><w:p><w:r><w:t>50,000/-</w:t></w:r></w:p></w:tc></w:tr>'
            '<w:tr><w:tc><w:p><w:r><w:t></w:t></w:r></w:p></w:tc>'
            '<w:tc><w:tcPr><w:gridSpan w:val="2"/></w:tcPr><w:p><w:r><w:t>TOTAL</w:t></w:r></w:p></w:tc>'
            '<w:tc><w:p><w:r><w:t>50,000.00/-</w:t></w:r></w:p></w:tc></w:tr>'
            '<w:tr><w:tc><w:tcPr><w:gridSpan w:val="4"/></w:tcPr><w:p><w:r><w:t>In Words: Fifty Thousand only/-</w:t></w:r></w:p></w:tc></w:tr>'
            '<w:tr><w:tc><w:tcPr><w:gridSpan w:val="4"/></w:tcPr><w:p><w:r><w:t>Bank Details: SAMPLE IFSC- TEST0001234</w:t></w:r></w:p></w:tc></w:tr>'
            '</w:tbl>'
            '<w:p><w:pPr><w:jc w:val="center"/></w:pPr><w:r><w:rPr><w:b/></w:rPr><w:t>BILL SUMMARY</w:t></w:r></w:p>'
            '<w:p><w:r><w:t>Total payable amount : 50,000/-</w:t></w:r></w:p>'
            '<w:sectPr><w:pgSz w:w="11906" w:h="16838"/><w:pgMar w:top="720" w:right="720" w:bottom="720" w:left="720"/></w:sectPr>'
            '</w:body></w:document>'
        )

        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
            zf.writestr(
                "[Content_Types].xml",
                '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
                '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
                '<Default Extension="xml" ContentType="application/xml"/>'
                '<Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>'
                "</Types>",
            )
            zf.writestr(
                "_rels/.rels",
                '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="word/document.xml"/>'
                "</Relationships>",
            )
            zf.writestr("word/document.xml", doc_xml)

        invoice_bytes = buf.getvalue()
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "invoice.docx"
            p.write_bytes(invoice_bytes)
            html_out = _docx_to_html(p)
            self.assertIn('colspan="2"', html_out)
            self.assertIn('colspan="4"', html_out)
            self.assertIn("<colgroup>", html_out)
            self.assertIn("text-align:center", html_out)
            self.assertIn("justify-content:space-between", html_out)

        resp = self.client.post(
            "/api/convert/office-to-pdf",
            files={"file": ("invoice.docx", invoice_bytes, "application/vnd.openxmlformats-officedocument.wordprocessingml.document")},
        )
        self.assertEqual(resp.status_code, 200, resp.text)
        with pymupdf.open(stream=resp.content, filetype="pdf") as d:
            self.assertEqual(len(d), 1)
            txt = d[0].get_text()
            self.assertIn("ACME CONSULTING CORP.", txt)
            self.assertIn("BILL SUMMARY", txt)
            self.assertIn("50,000.00/-", txt)

    def test_10_pdf_to_office_layout_fidelity(self) -> None:
        from pptx import Presentation as PptxReader
        from backend.app.services.pdf_to_office import pdf_to_excel, pdf_to_ppt, pdf_to_word

        # Build a realistic PDF with centered heading, right-aligned date, superscript, merged table, footer, and PNG
        doc = pymupdf.open()
        page = doc.new_page(width=595, height=842)
        page.insert_text(pymupdf.Point(240, 60), "REPORT", fontsize=18, fontname="hebo")
        page.insert_text(pymupdf.Point(50, 95), "Client Name", fontsize=11, fontname="helv")
        page.insert_text(pymupdf.Point(450, 95), "Date: 12.12.2026", fontsize=11, fontname="helv")
        # Superscript simulation: "O(n" at y=120 size 11 + "3" raised at y=116 size 7
        page.insert_text(pymupdf.Point(50, 120), "Complexity O(n", fontsize=11, fontname="helv")
        page.insert_text(pymupdf.Point(125, 116), "3", fontsize=7, fontname="helv")
        page.insert_text(pymupdf.Point(130, 120), ")", fontsize=11, fontname="helv")
        # Bordered 2x2 table where bottom row spans both columns
        xs = [50, 260, 420]
        ys = [150, 180, 210]
        for y in ys:
            page.draw_line(pymupdf.Point(xs[0], y), pymupdf.Point(xs[-1], y))
        page.draw_line(pymupdf.Point(50, 150), pymupdf.Point(50, 210))
        page.draw_line(pymupdf.Point(260, 150), pymupdf.Point(260, 180))
        page.draw_line(pymupdf.Point(420, 150), pymupdf.Point(420, 210))
        page.insert_text(pymupdf.Point(60, 168), "Metric", fontsize=10, fontname="hebo")
        page.insert_text(pymupdf.Point(270, 168), "1,250.50", fontsize=10, fontname="helv")
        page.insert_text(pymupdf.Point(60, 198), "Merged Summary Note", fontsize=10, fontname="helv")
        page.insert_text(pymupdf.Point(50, 250), "Approved Footer", fontsize=11, fontname="helv")
        page.insert_image(pymupdf.Rect(50, 280, 250, 350), stream=self.png_bytes)

        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            src_pdf = td_p / "layout_sample.pdf"
            src_pdf.write_bytes(doc.tobytes())
            doc.close()

            # 1. Word flow & exact
            docx_flow = pdf_to_word(src_pdf, td_p / "out_flow.docx", mode="flow")
            with zipfile.ZipFile(docx_flow) as zf:
                xml_flow = zf.read("word/document.xml").decode("utf-8")
                self.assertIn("REPORT", xml_flow)
                self.assertIn("superscript", xml_flow)
                self.assertIn('w:gridSpan w:val="2"', xml_flow)
                self.assertTrue(any(n.startswith("word/media/") for n in zf.namelist()))

            docx_exact = pdf_to_word(src_pdf, td_p / "out_exact.docx", mode="exact")
            with zipfile.ZipFile(docx_exact) as zf:
                xml_exact = zf.read("word/document.xml").decode("utf-8")
                self.assertIn("<wps:wsp>", xml_exact)
                self.assertIn("<wp:anchor", xml_exact)

            # 2. PowerPoint editable
            pptx_out = pdf_to_ppt(src_pdf, td_p / "out.pptx", mode="editable")
            prs = PptxReader(str(pptx_out))
            self.assertEqual(len(prs.slides), 1)
            slide_shapes = list(prs.slides[0].shapes)
            self.assertTrue(any(sh.has_table for sh in slide_shapes))
            with zipfile.ZipFile(pptx_out) as zf:
                slide_xml = zf.read("ppt/slides/slide1.xml").decode("utf-8")
                self.assertIn("{2D5ABB26-0587-4C30-8999-92F81FD0307C}", slide_xml)
                self.assertIn('baseline="30000"', slide_xml)
                self.assertIn("Approved Footer", slide_xml)

            # 3. Excel smart mode preserves header, footer, numeric value & merged range
            xlsx_out = pdf_to_excel(src_pdf, td_p / "out.xlsx", mode="smart")
            with zipfile.ZipFile(xlsx_out) as zf:
                sheet_xml = zf.read("xl/worksheets/sheet1.xml").decode("utf-8")
                shared_xml = zf.read("xl/sharedStrings.xml").decode("utf-8")
                self.assertIn("Approved Footer", shared_xml)
                self.assertIn("Merged Summary Note", shared_xml)
                self.assertIn("<mergeCell ", sheet_xml)
                self.assertIn(">1250.5<", sheet_xml)

    def test_11_pdfa_iso_archival_and_blob_relay(self) -> None:
        from backend.app.services.optimize_ocr import convert_to_pdfa

        # 1. Upgraded built-in ISO PDF/A archival builder (sRGB ICC OutputIntent, XMP pdfaid, baked widgets)
        raw_acro = _make_sample_pdf(["Archive Page 1"], with_acroform=True)
        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            src = td_p / "src.pdf"
            out = td_p / "out_pdfa.pdf"
            src.write_bytes(raw_acro)
            info = convert_to_pdfa(src, out, level="2b")
            self.assertIn("PDF/A-2B", info["conformance"])
            with pymupdf.open(out) as check:
                self.assertGreater(len(check), 0)
                if info["engine"] != "ghostscript":
                    cat = check.pdf_catalog()
                    oi_kind, _ = check.xref_get_key(cat, "OutputIntents")
                    self.assertEqual(oi_kind, "array")
                    xmp = check.get_xml_metadata()
                    self.assertIn("<pdfaid:part>2</pdfaid:part>", xmp)
                    self.assertEqual(list(check[0].widgets() or []), [])

            # Encrypted PDF rejected cleanly before PDF/A
            enc = td_p / "enc.pdf"
            with pymupdf.open(src) as d:
                d.save(enc, encryption=pymupdf.PDF_ENCRYPT_AES_256, user_pw="secret", owner_pw="owner")
            with self.assertRaises(ValueError):
                convert_to_pdfa(enc, td_p / "enc_out.pdf", level="1b")

        # 2. Capabilities + Blob token 100 MB acceptance + SSRF URL guard
        caps = self.client.get("/api/capabilities").json()
        self.assertEqual(caps["runtime"]["max_upload_mb"], 150)

        prev_tok = None
        import os
        prev_tok = os.environ.get("BLOB_READ_WRITE_TOKEN")
        os.environ["BLOB_READ_WRITE_TOKEN"] = "vercel_blob_rw_TestStoreId123_secretvalue"
        try:
            r_ok = self.client.post("/api/blob/token", json={"filename": "book_120mb.pdf", "sizeBytes": 120 * 1024 * 1024})
            self.assertEqual(r_ok.status_code, 200)
            tok_data = r_ok.json()
            self.assertTrue(tok_data["clientToken"].startswith("vercel_blob_client_TestStoreId123_"))

            r_big = self.client.post("/api/blob/token", json={"filename": "huge_200mb.pdf", "sizeBytes": 200 * 1024 * 1024})
            self.assertEqual(r_big.status_code, 413)

            r_ssrf = self.client.post(
                "/api/convert/pdfa",
                files={"file": ("__blob_ref_0__", b"", "application/pdf")},
                headers={"X-Blob-Inputs": json.dumps([{"stub": "__blob_ref_0__", "url": "https://evil.example.com/payload.pdf", "filename": "evil.pdf"}])},
            )
            self.assertEqual(r_ssrf.status_code, 400)
        finally:
            if prev_tok is None:
                os.environ.pop("BLOB_READ_WRITE_TOKEN", None)
            else:
                os.environ["BLOB_READ_WRITE_TOKEN"] = prev_tok

    def test_12_ai_concept_groq_gemini_and_exports(self) -> None:
        import os
        from unittest.mock import patch
        import httpx
        from pptx import Presentation as PptxReader
        from backend.app.services.ai_engine import resolve_ai_candidates

        # 1. AI status & credential resolution checks
        st = self.client.get("/api/ai/status")
        self.assertEqual(st.status_code, 200)
        st_data = st.json()
        self.assertIn("groq", st_data["providers"])
        self.assertIn("gemini", st_data["providers"])
        self.assertIn("ollama", st_data["providers"])

        cands = resolve_ai_candidates("auto", groq_key="gsk_demo", gemini_key="AIza_demo", allow_ollama_auto=False)
        self.assertEqual(cands[0][0], "gemini")
        self.assertEqual(cands[1][0], "groq")
        self.assertEqual(resolve_ai_candidates("groq", groq_key="gsk_demo", gemini_key="AIza_demo"), [("groq", "gsk_demo")])
        self.assertEqual(
            resolve_ai_candidates("ollama", ollama_url="http://127.0.0.1:11434"),
            [("ollama", "http://127.0.0.1:11434")],
        )

        # Missing API key returns clear 403 error
        prev_gk = os.environ.pop("GROQ_API_KEY", None)
        prev_mk = os.environ.pop("GEMINI_API_KEY", None)
        try:
            r_no_key = self.client.post(
                "/api/ai/analyze",
                files=[("files", ("note.png", self.png_bytes, "image/png"))],
                data={"task": "concept", "provider": "groq"},
            )
            self.assertEqual(r_no_key.status_code, 403)
        finally:
            if prev_gk is not None:
                os.environ["GROQ_API_KEY"] = prev_gk
            if prev_mk is not None:
                os.environ["GEMINI_API_KEY"] = prev_mk

        # 2. Mock Groq Vision, Gemini Native generateContent, and Ollama local completions
        concept_json = {
            "title": "Fourier Transform Fundamentals",
            "subtitle": "Handwritten Lecture Notes Conversion",
            "subject_area": "Signal Processing",
            "overview": "Explains time-to-frequency decomposition for continuous signals.",
            "sections": [
                {
                    "heading": "Continuous Fourier Transform",
                    "explanation": "Maps f(t) to frequency spectrum F(w).",
                    "key_points": ["Orthogonal complex exponentials", "Parseval energy theorem"],
                    "formulas": ["F(w) = integral f(t) exp(-iwt) dt"],
                }
            ],
            "tables": [
                {"title": "Transform Pairs", "headers": ["Time", "Frequency"], "rows": [["delta(t)", "1"], ["1", "2pi delta(w)"]]}
            ],
            "takeaways": ["Converts convolution into multiplication"],
        }

        async def fake_get(self_client, url, headers=None, **kwargs):
            req = httpx.Request("GET", url)
            if "/api/tags" in url:
                return httpx.Response(
                    200,
                    request=req,
                    json={"models": [{"name": "llama3.2-vision:latest"}, {"name": "qwen2.5:7b"}]},
                )
            return httpx.Response(404, request=req, json={"error": "not found"})

        notebook_json = {
            "document_title": "ECE 2101 / Analog Circuits",
            "subject_area": "Analog Circuits",
            "blocks": [
                {"type": "heading", "text": "1. (c) Collector-to-base bias circuit (β = 50, V_CC = 10V)"},
                {"type": "label", "text": "Answer:"},
                {"type": "diagram", "box_2d": [150, 120, 480, 880], "caption": "Collector-to-base bias circuit"},
                {"type": "math", "text": "I_B = 4.67 × 10^−5 A = 46.5 μA, R_C = 2 kΩ"},
                {"type": "bullet", "text": "(i) Q-point stability factor S = 25.5"},
            ],
        }

        async def fake_post(self_client, url, headers=None, json=None, **kwargs):
            req = httpx.Request("POST", url)
            if "generativelanguage.googleapis.com" in url:
                contents = (json or {}).get("contents", [])
                prompt_txt = " ".join(
                    str(p.get("text") or "")
                    for c in contents
                    if isinstance(c.get("parts"), list)
                    for p in c["parts"]
                )
                has_img = any(
                    isinstance(c.get("parts"), list) and any("inlineData" in p for p in c["parts"])
                    for c in contents
                )
                if "box_2d" in prompt_txt:
                    self.assertIn("responseSchema", (json or {}).get("generationConfig", {}))
                    body_text = "NOT_VALID_JSON_AT_ALL" if "FORCE_JSON_FAIL" in prompt_txt else __import__("json").dumps(notebook_json)
                elif "Do not return JSON" in prompt_txt:
                    body_text = "Fallback line 1: V_o = 0\nFallback line 2: I_C = β I_B"
                elif has_img:
                    body_text = "### Page 1\nContinuous Fourier Transform: F(w) = integral f(t) exp(-iwt) dt"
                else:
                    body_text = __import__("json").dumps(concept_json)
                return httpx.Response(
                    200,
                    request=req,
                    json={"candidates": [{"content": {"parts": [{"text": body_text}]}}]},
                )

            model = (json or {}).get("model", "")
            msgs = (json or {}).get("messages", [])
            prompt_txt = " ".join(
                str(p.get("text") or "") if isinstance(p, dict) else ""
                for m in msgs
                for p in (m.get("content") if isinstance(m.get("content"), list) else [{"text": m.get("content", "")}])
            )
            has_img = any(
                isinstance(m.get("content"), list) and any(p.get("type") == "image_url" for p in m["content"])
                for m in msgs
            )
            if "box_2d" in prompt_txt:
                body_text = __import__("json").dumps(notebook_json)
            elif has_img:
                body_text = "### Page 1\nContinuous Fourier Transform: F(w) = integral f(t) exp(-iwt) dt"
            else:
                body_text = __import__("json").dumps(concept_json)
            return httpx.Response(200, request=req, json={"model": model, "choices": [{"message": {"content": body_text}}]})

        with patch("httpx.AsyncClient.get", new=fake_get), patch("httpx.AsyncClient.post", new=fake_post):
            r_an = self.client.post(
                "/api/ai/analyze",
                files=[("files", ("notes.png", self.png_bytes, "image/png"))],
                data={"task": "concept", "provider": "groq"},
                headers={"X-Groq-Key": "gsk_mock_valid"},
            )
            self.assertEqual(r_an.status_code, 200, r_an.text)
            payload = r_an.json()
            self.assertEqual(payload["provider"], "groq")
            self.assertEqual(payload["analysis"]["title"], "Fourier Transform Fundamentals")
            self.assertEqual(payload["vision_pages_processed"], 1)

            # Test multi-turn Chat using Gemini Native generateContent endpoint
            r_chat = self.client.post(
                "/api/ai/analyze",
                data={
                    "task": "chat",
                    "provider": "gemini",
                    "question": "What is the Fourier transform?",
                    "cached_pages_json": json.dumps(payload["pages"]),
                },
                headers={"X-Gemini-Key": "AQ.mock_valid"},
            )
            self.assertEqual(r_chat.status_code, 200, r_chat.text)
            self.assertEqual(r_chat.json()["provider"], "gemini")

            # Test local Ollama Concept conversion without cloud API keys
            r_ol = self.client.post(
                "/api/ai/analyze",
                files=[("files", ("notes.png", self.png_bytes, "image/png"))],
                data={"task": "concept", "provider": "ollama"},
                headers={"X-Ollama-Url": "http://127.0.0.1:11434", "X-Ollama-Model": "llama3.2-vision:latest"},
            )
            self.assertEqual(r_ol.status_code, 200, r_ol.text)
            self.assertEqual(r_ol.json()["provider"], "ollama")
            self.assertEqual(r_ol.json()["analysis"]["title"], "Fourier Transform Fundamentals")

            # Test PDF page_range filtering & even multi-page budget collapsing (e.g. 23-page notes)
            from backend.app.services.ai_engine import _collapse_pages_text
            multi_doc = pymupdf.open()
            for i in range(4):
                mp = multi_doc.new_page()
                mp.insert_text((40, 60), f"Topic {i + 1}", fontsize=14)
            multi_bytes = multi_doc.tobytes()
            multi_doc.close()

            r_rng = self.client.post(
                "/api/ai/analyze",
                files=[("files", ("analog_notes.pdf", multi_bytes, "application/pdf"))],
                data={"task": "concept", "provider": "gemini", "force_vision": "true", "page_range": "2-3"},
                headers={"X-Gemini-Key": "AQ.mock_valid"},
            )
            self.assertEqual(r_rng.status_code, 200, r_rng.text)
            rng_data = r_rng.json()
            self.assertEqual(rng_data["vision_pages_processed"], 2)
            self.assertEqual(rng_data["total_source_pages"], 4)
            self.assertEqual([p["page"] for p in rng_data["pages"]], [2, 3])

            collapsed = _collapse_pages_text(
                [{"page": i, "text": f"Page {i} " + ("x" * 1500)} for i in range(1, 24)],
                max_chars=12000,
            )
            self.assertIn("### Page 1", collapsed)
            self.assertIn("### Page 23", collapsed)

            # Verify JSON repair handles missing comma at line 8 col 6, unescaped quotes/backslashes, and truncation
            from backend.app.services.ai_engine import _extract_json_object
            broken_comma = (
                '{\n  "document_title": "Analog",\n  "subject_area": "ECE",\n  "blocks": [\n'
                '    {\n      "type": "heading",\n      "text": "6. (a) Clipper circuit"\n'
                '      "caption": "ok"\n    }\n  ]\n}'
            )
            repaired_1 = _extract_json_object(broken_comma)
            self.assertEqual(repaired_1["blocks"][0]["text"], "6. (a) Clipper circuit")

            broken_quote = '{"document_title": "Analog", "blocks": [{"type": "text", "text": "Use "ideal" diode and \\alpha = 0.98"}]}'
            repaired_2 = _extract_json_object(broken_quote)
            self.assertIn("ideal", repaired_2["blocks"][0]["text"])

            broken_trunc = '{"document_title": "Analog", "blocks": [{"type": "heading", "text": "Q7"}, {"type": "math", "text": "V = I * R"}, {"type": "text", "text": "partial'
            repaired_3 = _extract_json_object(broken_trunc)
            self.assertGreaterEqual(len(repaired_3["blocks"]), 2)

            # Test Digital Notebook reconstruction (box_2d diagram ink isolation -> Ruled PDF + DOCX with inline diagram)
            diag_doc = pymupdf.open()
            dp = diag_doc.new_page(width=600, height=800)
            dp.draw_rect(pymupdf.Rect(140, 180, 440, 340), color=(0.08, 0.16, 0.42), width=3)
            dp.insert_text((210, 265), "Circuit RC RB", fontsize=18, color=(0.08, 0.16, 0.42))
            diag_pdf = diag_doc.tobytes()
            diag_doc.close()

            r_nb = self.client.post(
                "/api/ai/analyze",
                files=[("files", ("analog_scan.pdf", diag_pdf, "application/pdf"))],
                data={"task": "notebook", "provider": "gemini", "force_vision": "true", "paper_style": "ruled"},
                headers={"X-Gemini-Key": "AQ.mock_valid"},
            )
            self.assertEqual(r_nb.status_code, 200, r_nb.text)
            nb_payload = r_nb.json()
            nb_analysis = nb_payload["analysis"]
            self.assertEqual(nb_analysis["mode"], "notebook")
            nb_blocks = nb_analysis["notebook_pages"][0]["blocks"]
            diag_blk = next((b for b in nb_blocks if b["type"] == "diagram"), None)
            self.assertIsNotNone(diag_blk)
            self.assertTrue(diag_blk["image_data_url"].startswith("data:image/png;base64,"))

            r_nb_pdf = self.client.post(
                "/api/ai/export",
                json={"analysis": nb_analysis, "format": "pdf", "filename_stem": "analog_digital_notebook"},
            )
            self.assertEqual(r_nb_pdf.status_code, 200, r_nb_pdf.text)
            with pymupdf.open(stream=r_nb_pdf.content, filetype="pdf") as d:
                self.assertGreater(len(d), 0)
                txt = d[0].get_text()
                self.assertIn("ECE 2101", txt)
                self.assertIn("46.5 μA", txt)
                self.assertGreater(len(d[0].get_images()), 0)

            r_nb_docx = self.client.post(
                "/api/ai/export",
                json={"analysis": nb_analysis, "format": "docx", "filename_stem": "analog_digital_notebook"},
            )
            self.assertEqual(r_nb_docx.status_code, 200, r_nb_docx.text)
            with zipfile.ZipFile(io.BytesIO(r_nb_docx.content)) as zf:
                self.assertIn("word/media/diag_1.png", zf.namelist())
                doc_xml = zf.read("word/document.xml").decode("utf-8")
                self.assertIn("46.5 μA", doc_xml)
                self.assertIn('<w:vertAlign w:val="superscript"/>', doc_xml)

            r_nb_pptx = self.client.post(
                "/api/ai/export",
                json={"analysis": nb_analysis, "format": "pptx", "filename_stem": "analog_digital_notebook"},
            )
            self.assertEqual(r_nb_pptx.status_code, 200, r_nb_pptx.text)

            # Verify <think> tags and empty sections recovery produce usable concept output
            thought_json = '<think>{"draft": true}</think> {"title": "", "sections": []}'
            parsed_thought = _extract_json_object(thought_json)
            self.assertEqual(parsed_thought["title"], "")
            from backend.app.services.ai_engine import _ensure_non_empty_concept_structure
            recovered = _ensure_non_empty_concept_structure(
                parsed_thought,
                default_title="AI Concept Analysis",
                source_text="### Page 1\nCollector-to-base bias formula V_CE = V_CC - I_C R_C",
            )
            self.assertEqual(recovered["title"], "AI Concept Analysis")
            self.assertEqual(len(recovered["sections"]), 1)

            # Verify empty analysis payload is rejected cleanly instead of exporting a blank 'AI Document Analysis' PDF
            r_empty_exp = self.client.post(
                "/api/ai/export",
                json={"analysis": {}, "format": "pdf", "filename_stem": "empty_doc"},
            )
            self.assertEqual(r_empty_exp.status_code, 400, r_empty_exp.text)

            # Verify 24-page notebook PDF with many diagrams & LaTeX shorthands exports Q1..Q16 with zero Story overflow drops
            multi_nb = {
                "mode": "notebook",
                "paper_style": "ruled",
                "title": "Analog Circuits Complete",
                "notebook_pages": [
                    {
                        "page": qn,
                        "blocks": [
                            {"type": "heading", "text": f"{qn}) Question {qn} Heading"},
                            {"type": "diagram", "image_data_url": diag_blk["image_data_url"], "caption": f"Fig {qn}"},
                            {"type": "math", "text": r"f_o = \frac{1}{2\pi\sqrt{L C}}, C = 10 \mu F, \therefore \beta = 50"},
                            {"type": "text", "text": f"Complete derivation body line for Question {qn} up to final answer {qn}."},
                        ],
                    }
                    for qn in range(1, 17)
                ],
            }
            r_all16 = self.client.post(
                "/api/ai/export",
                json={"analysis": multi_nb, "format": "pdf", "filename_stem": "analog_all_16"},
            )
            self.assertEqual(r_all16.status_code, 200, r_all16.text)
            with pymupdf.open(stream=r_all16.content, filetype="pdf") as d16:
                full16 = "\n".join(p.get_text() for p in d16).replace("\ufb01", "fi").replace("\ufb02", "fl")
                for qn in range(1, 17):
                    self.assertIn(f"{qn}) Question {qn} Heading", full16)
                    self.assertIn(f"Question {qn} up to final answer {qn}.", full16)
                self.assertIn("1 / (2π√(L C))", full16)
                self.assertIn("10 μF", full16)
                self.assertIn("∴ β = 50", full16)
                self.assertNotIn(r"\frac", full16)
                self.assertNotIn(r"\sqrt", full16)

            # Verify Attempt 3 plain-text fallback recovers when all JSON attempts emit unparseable text
            r_nb_fb = self.client.post(
                "/api/ai/analyze",
                files=[("files", ("fallback_note.pdf", diag_pdf, "application/pdf"))],
                data={"task": "notebook", "provider": "gemini", "force_vision": "true", "instructions": "FORCE_JSON_FAIL"},
                headers={"X-Gemini-Key": "AQ.mock_valid"},
            )
            self.assertEqual(r_nb_fb.status_code, 200, r_nb_fb.text)
            fb_texts = [b.get("text", "") for b in r_nb_fb.json()["analysis"]["notebook_pages"][0]["blocks"]]
            self.assertIn("Fallback line 1: V_o = 0", fb_texts)

        # 3. Export structured analysis cleanly to ALL target formats: PDF, DOCX, PPTX, PDF/A, XLSX, MD
        for fmt in ("pdf", "docx", "pptx", "pdfa", "xlsx", "md"):
            r_exp = self.client.post(
                "/api/ai/export",
                json={"analysis": concept_json, "format": fmt, "filename_stem": "fourier_notes"},
            )
            self.assertEqual(r_exp.status_code, 200, f"Export failed for {fmt}: {r_exp.text}")
            if fmt in ("pdf", "pdfa"):
                with pymupdf.open(stream=r_exp.content, filetype="pdf") as d:
                    self.assertGreater(len(d), 0)
                    self.assertIn("Fourier Transform", d[0].get_text())
                    if fmt == "pdfa" and r_exp.headers.get("X-Engine") != "ghostscript":
                        oi_kind, _ = d.xref_get_key(d.pdf_catalog(), "OutputIntents")
                        self.assertEqual(oi_kind, "array")
            elif fmt == "docx":
                with zipfile.ZipFile(io.BytesIO(r_exp.content)) as zf:
                    xml = zf.read("word/document.xml").decode("utf-8")
                    self.assertIn("Fourier Transform Fundamentals", xml)
                    self.assertIn("<w:tbl>", xml)
            elif fmt == "pptx":
                prs = PptxReader(io.BytesIO(r_exp.content))
                self.assertGreaterEqual(len(prs.slides), 4)
            elif fmt == "xlsx":
                with zipfile.ZipFile(io.BytesIO(r_exp.content)) as zf:
                    self.assertIn("xl/sharedStrings.xml", zf.namelist())
            elif fmt == "md":
                self.assertIn("# Fourier Transform Fundamentals", r_exp.text)


if __name__ == "__main__":
    unittest.main(verbosity=2)
