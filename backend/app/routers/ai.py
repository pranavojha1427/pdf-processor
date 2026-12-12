"""AI PDF and Vision Concept Conversion router backed by Groq & Google Gemini."""

from __future__ import annotations

import json
import os
from typing import Any

from fastapi import APIRouter, Body, File, Form, Header, UploadFile

from ..core.storage import make_job_dir, save_upload
from ..services import ai_engine, ai_export
from ._common import file_download, raise_mapped_error

router = APIRouter(prefix="/api/ai", tags=["ai"])


@router.get("/status")
def ai_status() -> dict[str, Any]:
    return {
        "providers": ["auto", "gemini", "groq"],
        "server_keys": {
            "groq": bool((os.getenv("GROQ_API_KEY") or "").strip()),
            "gemini": bool((os.getenv("GEMINI_API_KEY") or os.getenv("GOOGLE_API_KEY") or "").strip()),
        },
        "models": {
            "groq_text": ai_engine.GROQ_TEXT_MODELS,
            "groq_vision": ai_engine.GROQ_VISION_MODELS,
            "gemini": ai_engine.GEMINI_MODELS,
        },
    }


@router.post("/analyze")
async def ai_analyze_endpoint(
    files: list[UploadFile] = File(default=[]),
    task: str = Form(default="concept"),
    provider: str = Form(default="auto"),
    instructions: str = Form(default=""),
    summary_style: str = Form(default="executive"),
    target_language: str = Form(default="Hindi"),
    question_type: str = Form(default="mcq"),
    question_count: int = Form(default=10),
    difficulty: str = Form(default="medium"),
    question: str = Form(default=""),
    history_json: str = Form(default="[]"),
    cached_pages_json: str | None = Form(default=None),
    force_vision: bool = Form(default=False),
    x_groq_key: str | None = Header(default=None),
    x_gemini_key: str | None = Header(default=None),
):
    """Run AI Vision/Text analysis, Q&A, summary, translation, or quiz generation."""
    try:
        # Verify keys up front before scanning large PDFs or images
        ai_engine.resolve_ai_candidates(provider, groq_key=x_groq_key, gemini_key=x_gemini_key)

        pages: list[dict[str, Any]]
        vision_pages_processed = 0
        if cached_pages_json and cached_pages_json.strip():
            pages = json.loads(cached_pages_json)
        else:
            if not files:
                raise ValueError("Please upload at least one PDF or image file.")
            job_dir = make_job_dir("ai_job")
            saved = [
                await save_upload(f, job_dir, f"{i:03d}_{f.filename or 'input.pdf'}")
                for i, f in enumerate(files)
            ]
            # Validate page extraction & vision reading
            is_concept_task = task in ("concept", "assistant")
            extracted = await ai_engine.extract_pages_hybrid(
                saved,
                provider=provider,
                groq_key=x_groq_key,
                gemini_key=x_gemini_key,
                max_vision_pages=10 if is_concept_task else 8,
                force_vision=force_vision or (task == "concept"),
            )
            pages = extracted["pages"]
            vision_pages_processed = extracted["vision_pages_processed"]

        if task == "chat":
            hist = json.loads(history_json) if history_json else []
            chat_res = await ai_engine.chat_with_pages(
                pages,
                question=question,
                history=hist,
                provider=provider,
                groq_key=x_groq_key,
                gemini_key=x_gemini_key,
            )
            return {
                **chat_res,
                "pages": pages,
                "vision_pages_processed": vision_pages_processed,
            }

        if task == "summarize":
            res = await ai_engine.summarize_pages(
                pages,
                style=summary_style,
                custom_focus=instructions,
                provider=provider,
                groq_key=x_groq_key,
                gemini_key=x_gemini_key,
            )
        elif task == "translate":
            res = await ai_engine.translate_pages(
                pages,
                target_language=target_language,
                provider=provider,
                groq_key=x_groq_key,
                gemini_key=x_gemini_key,
            )
        elif task == "questions":
            res = await ai_engine.generate_questions_from_pages(
                pages,
                question_type=question_type,
                count=question_count,
                difficulty=difficulty,
                provider=provider,
                groq_key=x_groq_key,
                gemini_key=x_gemini_key,
            )
        else:
            # Handles both `concept` (Image/Notes -> Concept -> Any Format) and `assistant`
            res = await ai_engine.analyze_concept_structured(
                pages,
                instructions=instructions,
                provider=provider,
                groq_key=x_groq_key,
                gemini_key=x_gemini_key,
            )

        res["markdown"] = ai_export.format_analysis_markdown(res["analysis"])
        res["vision_pages_processed"] = vision_pages_processed
        return res
    except Exception as exc:
        raise_mapped_error(exc)


@router.post("/export")
def ai_export_endpoint(payload: dict[str, Any] = Body(...)):
    """Export an analyzed concept JSON into PDF, PDF/A, Word (.docx), PowerPoint (.pptx), Excel (.xlsx), or MD/TXT."""
    try:
        analysis = payload.get("analysis")
        if not isinstance(analysis, dict):
            raise ValueError("Missing structured analysis data to export.")
        fmt = str(payload.get("format") or "pdf").strip().lower().lstrip(".")
        stem = str(payload.get("filename_stem") or analysis.get("title") or "ai_document")
        safe_stem = "".join(c if c.isalnum() or c in "-_" else "_" for c in stem).strip("_")[:80] or "ai_document"

        job_dir = make_job_dir("ai_exp")
        ext = "pdf" if fmt == "pdfa" else fmt
        suffix = "_pdfa.pdf" if fmt == "pdfa" else f".{ext}"
        out = job_dir / f"{safe_stem}{suffix}"
        out_path, extra_headers = ai_export.export_structured_document(analysis, fmt, out)
        return file_download(out_path, out_path.name, headers=extra_headers)
    except Exception as exc:
        raise_mapped_error(exc)
