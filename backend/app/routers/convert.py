"""Document conversions router: PDF <-> Office, OpenOffice, TXT/RTF/HWP/HTML/EPUB/ZIP/CSV, and Pages."""

from __future__ import annotations

from fastapi import APIRouter, File, Form, UploadFile

from ..core.storage import make_job_dir, save_upload
from ..services import doc_convert as conv_svc
from ..services import images as img_svc
from ..services import optimize_ocr as opt_svc
from ._common import file_download, raise_mapped_error

router = APIRouter(prefix="/api/convert", tags=["convert"])


@router.post("/pdf-to-word")
async def pdf_to_word_endpoint(
    file: UploadFile = File(...),
    mode: str = Form(default="flow"),
    ocr: str = Form(default="auto"),
    enhance_scans: bool = Form(default=False),
):
    try:
        job_dir = make_job_dir("p2doc")
        src = await save_upload(file, job_dir)
        out = job_dir / f"{src.stem}.docx"
        conv_svc.pdf_to_word(src, out, mode=mode, ocr=ocr, enhance_scans=enhance_scans)
        return file_download(out, out.name)
    except Exception as exc:
        raise_mapped_error(exc)


@router.post("/pdf-to-excel")
async def pdf_to_excel_endpoint(
    file: UploadFile = File(...),
    mode: str = Form(default="smart"),
):
    try:
        job_dir = make_job_dir("p2xls")
        src = await save_upload(file, job_dir)
        out = job_dir / f"{src.stem}.xlsx"
        conv_svc.pdf_to_excel(src, out, mode=mode)
        return file_download(out, out.name)
    except Exception as exc:
        raise_mapped_error(exc)


@router.post("/pdf-to-ppt")
async def pdf_to_ppt_endpoint(
    file: UploadFile = File(...),
    mode: str = Form(default="editable"),
):
    try:
        job_dir = make_job_dir("p2ppt")
        src = await save_upload(file, job_dir)
        out = job_dir / f"{src.stem}.pptx"
        conv_svc.pdf_to_ppt(src, out, mode=mode)
        return file_download(out, out.name)
    except Exception as exc:
        raise_mapped_error(exc)


@router.post("/office-to-pdf")
async def office_to_pdf_endpoint(file: UploadFile = File(...)):
    try:
        job_dir = make_job_dir("off2pdf")
        src = await save_upload(file, job_dir)
        out = job_dir / f"{src.stem}.pdf"
        conv_svc.office_or_odf_to_pdf(src, out)
        return file_download(out, out.name)
    except Exception as exc:
        raise_mapped_error(exc)


@router.post("/txt-to-pdf")
async def txt_to_pdf_endpoint(
    file: UploadFile | None = File(default=None),
    raw_text: str | None = Form(default=None),
    monospace: bool = Form(default=False),
    font_size: int = Form(default=11),
):
    try:
        job_dir = make_job_dir("txt2pdf")
        if file is not None:
            src = await save_upload(file, job_dir)
            out = job_dir / f"{src.stem}.pdf"
            conv_svc.txt_to_pdf(src, out, monospace=monospace, font_size=font_size)
        elif raw_text is not None:
            out = job_dir / "text_document.pdf"
            conv_svc.txt_to_pdf(None, out, raw_text=raw_text, monospace=monospace, font_size=font_size)
        else:
            raise ValueError("Upload a TXT file or provide text content.")
        return file_download(out, out.name)
    except Exception as exc:
        raise_mapped_error(exc)


@router.post("/rtf-to-pdf")
async def rtf_to_pdf_endpoint(file: UploadFile = File(...)):
    try:
        job_dir = make_job_dir("rtf2pdf")
        src = await save_upload(file, job_dir)
        out = job_dir / f"{src.stem}.pdf"
        conv_svc.rtf_to_pdf(src, out)
        return file_download(out, out.name)
    except Exception as exc:
        raise_mapped_error(exc)


@router.post("/html-to-pdf")
async def html_to_pdf_endpoint(
    file: UploadFile | None = File(default=None),
    html_code: str | None = Form(default=None),
    url: str | None = Form(default=None),
    landscape: bool = Form(default=False),
):
    try:
        job_dir = make_job_dir("html2pdf")
        if file is not None:
            src = await save_upload(file, job_dir)
            out = job_dir / f"{src.stem}.pdf"
            conv_svc.html_source_to_pdf(src, out, is_url=False, landscape=landscape)
        elif html_code and html_code.strip():
            src = job_dir / "snippet.html"
            src.write_text(html_code, encoding="utf-8")
            out = job_dir / "html_document.pdf"
            conv_svc.html_source_to_pdf(src, out, is_url=False, landscape=landscape)
        elif url and url.strip():
            out = job_dir / "webpage.pdf"
            conv_svc.html_source_to_pdf(url.strip(), out, is_url=True, landscape=landscape)
        else:
            raise ValueError("Provide an HTML file, HTML markup, or public URL.")
        return file_download(out, out.name)
    except Exception as exc:
        raise_mapped_error(exc)


@router.post("/csv-to-pdf")
async def csv_to_pdf_endpoint(file: UploadFile = File(...)):
    try:
        job_dir = make_job_dir("csv2pdf")
        src = await save_upload(file, job_dir)
        out = job_dir / f"{src.stem}.pdf"
        conv_svc.csv_to_pdf(src, out)
        return file_download(out, out.name)
    except Exception as exc:
        raise_mapped_error(exc)


@router.post("/epub-to-pdf")
async def epub_to_pdf_endpoint(file: UploadFile = File(...)):
    try:
        job_dir = make_job_dir("epub2pdf")
        src = await save_upload(file, job_dir)
        out = job_dir / f"{src.stem}.pdf"
        conv_svc.epub_to_pdf(src, out)
        return file_download(out, out.name)
    except Exception as exc:
        raise_mapped_error(exc)


@router.post("/hwp-to-pdf")
async def hwp_to_pdf_endpoint(file: UploadFile = File(...)):
    try:
        job_dir = make_job_dir("hwp2pdf")
        src = await save_upload(file, job_dir)
        out = job_dir / f"{src.stem}.pdf"
        conv_svc.hwp_to_pdf(src, out)
        return file_download(out, out.name)
    except Exception as exc:
        raise_mapped_error(exc)


@router.post("/pages-to-pdf")
async def pages_to_pdf_endpoint(file: UploadFile = File(...)):
    try:
        job_dir = make_job_dir("pages2pdf")
        src = await save_upload(file, job_dir)
        out = job_dir / f"{src.stem}.pdf"
        conv_svc.pages_to_pdf(src, out)
        return file_download(out, out.name)
    except Exception as exc:
        raise_mapped_error(exc)


@router.post("/zip-to-pdf")
async def zip_to_pdf_endpoint(file: UploadFile = File(...)):
    try:
        job_dir = make_job_dir("zip2pdf")
        src = await save_upload(file, job_dir)
        out = job_dir / f"{src.stem}_bundle.pdf"
        conv_svc.zip_to_pdf(src, out)
        return file_download(out, out.name)
    except Exception as exc:
        raise_mapped_error(exc)


@router.post("/auto")
async def universal_converter_endpoint(
    file: UploadFile = File(...),
    target_format: str = Form(default="pdf"),
):
    """Unified PDF Converter hub endpoint routing based on input extension and target format."""
    try:
        job_dir = make_job_dir("hub")
        src = await save_upload(file, job_dir)
        ext = src.suffix.lower()
        tgt = target_format.lower().lstrip(".")

        if ext == ".pdf":
            if tgt in ("docx", "word"):
                out = job_dir / f"{src.stem}.docx"
                conv_svc.pdf_to_word(src, out)
                return file_download(out, out.name)
            if tgt in ("xlsx", "excel"):
                out = job_dir / f"{src.stem}.xlsx"
                conv_svc.pdf_to_excel(src, out)
                return file_download(out, out.name)
            if tgt in ("pptx", "ppt"):
                out = job_dir / f"{src.stem}.pptx"
                conv_svc.pdf_to_ppt(src, out)
                return file_download(out, out.name)
            if tgt in ("jpg", "jpeg"):
                res = img_svc.pdf_to_images(src, job_dir / "out", fmt="jpg")
                return file_download(res, res.name)
            if tgt == "png":
                res = img_svc.pdf_to_images(src, job_dir / "out", fmt="png")
                return file_download(res, res.name)
            if tgt == "pdfa":
                out = job_dir / f"{src.stem}_pdfa.pdf"
                opt_svc.convert_to_pdfa(src, out)
                return file_download(out, out.name)
            if tgt == "txt":
                out_pdf = job_dir / f"{src.stem}_ocr.pdf"
                ocr_res = opt_svc.ocr_pdf(src, out_pdf, skip_existing_text=True)
                txt_p = job_dir / f"{src.stem}.txt"
                txt_p.write_text(ocr_res["text"], encoding="utf-8")
                return file_download(txt_p, txt_p.name)
            raise ValueError(f"Unsupported PDF target conversion '{tgt}'.")

        # Converting non-PDF -> PDF
        if tgt != "pdf":
            raise ValueError("Non-PDF inputs currently convert to PDF. Select 'pdf' as target format.")
        out = job_dir / f"{src.stem}.pdf"
        if ext in (".jpg", ".jpeg", ".png", ".webp", ".bmp", ".tif", ".tiff"):
            img_svc.images_to_pdf([src], out)
        elif ext in (".docx", ".doc", ".xlsx", ".xls", ".pptx", ".ppt", ".odt", ".ods", ".odp"):
            conv_svc.office_or_odf_to_pdf(src, out)
        elif ext in (".txt", ".md", ".log", ".json", ".xml"):
            conv_svc.txt_to_pdf(src, out)
        elif ext == ".rtf":
            conv_svc.rtf_to_pdf(src, out)
        elif ext in (".html", ".htm"):
            conv_svc.html_source_to_pdf(src, out)
        elif ext == ".csv":
            conv_svc.csv_to_pdf(src, out)
        elif ext == ".epub":
            conv_svc.epub_to_pdf(src, out)
        elif ext in (".hwp", ".hwpx"):
            conv_svc.hwp_to_pdf(src, out)
        elif ext == ".pages":
            conv_svc.pages_to_pdf(src, out)
        elif ext == ".zip":
            conv_svc.zip_to_pdf(src, out)
        else:
            raise ValueError(f"Unsupported source extension '{ext}'.")
        return file_download(out, out.name)
    except Exception as exc:
        raise_mapped_error(exc)
