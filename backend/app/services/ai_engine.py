"""Multi-provider Groq & Google Gemini Vision/LLM service for FreePDF Studio."""

from __future__ import annotations

import asyncio
import base64
import io
import json
import os
import re
from pathlib import Path
from typing import Any

import httpx
import pymupdf
from PIL import Image, ImageOps

GROQ_API_URL = "https://api.groq.com/openai/v1/chat/completions"
GEMINI_OPENAI_URL = "https://generativelanguage.googleapis.com/v1beta/openai/chat/completions"

GROQ_TEXT_MODELS = ["llama-3.3-70b-versatile", "openai/gpt-oss-120b", "llama-3.1-8b-instant"]
GROQ_VISION_MODELS = ["qwen/qwen3.8-27b", "meta-models/muse-spark-open"]

GEMINI_MODELS = ["gemini-3.8-flash", "gemini-2.5-flash", "gemini-3.5-flash-lite"]

_IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".webp", ".bmp", ".tif", ".tiff"}


def resolve_ai_candidates(
    provider: str = "auto",
    groq_key: str | None = None,
    gemini_key: str | None = None,
) -> list[tuple[str, str]]:
    """Return ordered (provider_name, api_key) pairs to try based on preference and available keys."""
    gk = (groq_key or os.getenv("GROQ_API_KEY") or "").strip()
    mk = (gemini_key or os.getenv("GEMINI_API_KEY") or os.getenv("GOOGLE_API_KEY") or "").strip()
    pref = (provider or "auto").strip().lower()

    candidates: list[tuple[str, str]] = []
    if pref == "groq":
        if gk:
            candidates.append(("groq", gk))
    elif pref == "gemini":
        if mk:
            candidates.append(("gemini", mk))
    else:
        # Auto mode: prefer Gemini first when configured (higher TPM & native multi-image window), then Groq failover
        if mk:
            candidates.append(("gemini", mk))
        if gk:
            candidates.append(("groq", gk))

    if not candidates:
        target = "Groq or Google Gemini" if pref == "auto" else pref.title()
        raise PermissionError(
            f"No {target} API key configured. Click 'AI API Keys' to add your free Groq or Gemini key."
        )
    return candidates


def _extract_json_object(raw_text: str) -> dict[str, Any]:
    """Parse JSON safely from model output, stripping optional markdown code fences."""
    txt = (raw_text or "").strip()
    if not txt:
        raise ValueError("AI provider returned an empty response.")
    # Strip ```json ... ``` wrappers if present
    fence = re.search(r"```(?:json)?\s*(\{.*\})\s*```", txt, flags=re.DOTALL | re.IGNORECASE)
    if fence:
        txt = fence.group(1).strip()
    try:
        parsed = json.loads(txt)
        if isinstance(parsed, dict):
            return parsed
    except Exception:
        pass
    start = txt.find("{")
    end = txt.rfind("}")
    if start != -1 and end > start:
        parsed = json.loads(txt[start : end + 1])
        if isinstance(parsed, dict):
            return parsed
    raise ValueError("Could not parse structured JSON from AI response.")


async def call_ai_completion(
    messages: list[dict[str, Any]],
    *,
    provider: str = "auto",
    needs_vision: bool = False,
    json_mode: bool = False,
    groq_key: str | None = None,
    gemini_key: str | None = None,
    groq_model: str | None = None,
    gemini_model: str | None = None,
    temperature: float = 0.25,
    max_tokens: int = 3200,
) -> dict[str, Any]:
    """Call Groq or Gemini OpenAI-compatible chat endpoint with model/provider failover and 429 retry."""
    candidates = resolve_ai_candidates(provider, groq_key=groq_key, gemini_key=gemini_key)
    last_error = "AI call failed."

    timeout = httpx.Timeout(110.0, connect=15.0)
    async with httpx.AsyncClient(timeout=timeout) as client:
        for prov, api_key in candidates:
            if prov == "groq":
                url = GROQ_API_URL
                defaults = GROQ_VISION_MODELS if needs_vision else GROQ_TEXT_MODELS
                preferred = (groq_model or "").strip()
                models = [preferred, *[m for m in defaults if m != preferred]] if preferred else list(defaults)
            else:
                url = GEMINI_OPENAI_URL
                preferred = (gemini_model or "").strip()
                models = [preferred, *[m for m in GEMINI_MODELS if m != preferred]] if preferred else list(GEMINI_MODELS)

            headers = {
                "Authorization": f"Bearer {api_key}",
                "Content-Type": "application/json",
            }

            for model in models:
                payload: dict[str, Any] = {
                    "model": model,
                    "messages": messages,
                    "temperature": temperature,
                    "max_tokens": max_tokens,
                }
                if json_mode:
                    payload["response_format"] = {"type": "json_object"}

                for attempt in range(3):
                    try:
                        resp = await client.post(url, headers=headers, json=payload)
                    except httpx.HTTPError as exc:
                        last_error = f"{prov} network error: {exc}"
                        await asyncio.sleep(1.0 * (attempt + 1))
                        continue

                    if resp.status_code == 200:
                        data = resp.json()
                        choices = data.get("choices") or []
                        content = ""
                        if choices:
                            content = choices[0].get("message", {}).get("content", "") or ""
                        if not content.strip():
                            last_error = f"{prov}/{model} returned blank output."
                            break
                        return {
                            "content": content,
                            "provider": prov,
                            "model": data.get("model") or model,
                            "usage": data.get("usage") or {},
                        }

                    err_detail = resp.text[:400]
                    try:
                        err_json = resp.json()
                        err_detail = (
                            err_json.get("error", {}).get("message")
                            or err_json.get("detail")
                            or err_detail
                        )
                    except Exception:
                        pass
                    last_error = f"{prov} ({model}) HTTP {resp.status_code}: {err_detail}"

                    if resp.status_code in (401, 403):
                        # Invalid key for this provider -> stop trying other models on this key, move to next provider
                        break
                    if resp.status_code == 404 or "not found" in err_detail.lower() or "decommissioned" in err_detail.lower():
                        # Try next model in fallback chain
                        break
                    if resp.status_code == 429:
                        wait_sec = 2.5 * (attempt + 1)
                        ra = resp.headers.get("retry-after")
                        if ra:
                            try:
                                wait_sec = min(10.0, max(1.0, float(ra)))
                            except ValueError:
                                pass
                        if attempt < 2:
                            await asyncio.sleep(wait_sec)
                            continue
                        break
                    if resp.status_code == 400 and json_mode:
                        # Some preview vision models reject response_format json_object; retry once cleanly without it
                        payload.pop("response_format", None)
                        json_mode = False
                        continue
                    break

                if last_error and ("HTTP 401" in last_error or "HTTP 403" in last_error):
                    break

    raise RuntimeError(last_error)


def _encode_pil_for_vision(im: Image.Image, max_edge: int = 1280) -> str:
    """Resize and JPEG-encode an image cleanly within AI payload limits."""
    work = ImageOps.exif_transpose(im)
    if work.mode != "RGB":
        bg = Image.new("RGB", work.size, (255, 255, 255))
        if work.mode in ("RGBA", "LA") or (work.mode == "P" and "transparency" in work.info):
            rgba = work.convert("RGBA")
            bg.paste(rgba, mask=rgba.getchannel("A"))
        else:
            bg.paste(work.convert("RGB"))
        work = bg
    w, h = work.size
    longest = max(w, h)
    if longest > max_edge:
        scale = max_edge / float(longest)
        work = work.resize((max(1, int(w * scale)), max(1, int(h * scale))), Image.Resampling.LANCZOS)
    buf = io.BytesIO()
    work.save(buf, format="JPEG", quality=82, optimize=True)
    b64 = base64.b64encode(buf.getvalue()).decode("ascii")
    return f"data:image/jpeg;base64,{b64}"


def render_vision_frames(
    paths: list[Path],
    *,
    max_pages: int = 12,
    dpi: int = 135,
) -> list[dict[str, Any]]:
    """Collect normalized JPEG data-URLs from uploaded images and/or scanned PDF pages."""
    frames: list[dict[str, Any]] = []
    for p in paths:
        if len(frames) >= max_pages:
            break
        ext = p.suffix.lower()
        if ext in _IMAGE_EXTS:
            with Image.open(p) as im:
                frames.append({
                    "page": len(frames) + 1,
                    "source": p.name,
                    "data_url": _encode_pil_for_vision(im),
                })
        elif ext == ".pdf":
            with pymupdf.open(p) as doc:
                if doc.needs_pass:
                    raise ValueError(f"PDF '{p.name}' is password-protected. Unlock it first.")
                for idx, page in enumerate(doc):
                    if len(frames) >= max_pages:
                        break
                    pix = page.get_pixmap(dpi=dpi, alpha=False)
                    with Image.frombytes("RGB", [pix.width, pix.height], pix.samples) as im:
                        frames.append({
                            "page": idx + 1,
                            "source": p.name,
                            "data_url": _encode_pil_for_vision(im),
                        })
    return frames


async def extract_pages_hybrid(
    paths: list[Path],
    *,
    provider: str = "auto",
    groq_key: str | None = None,
    gemini_key: str | None = None,
    max_vision_pages: int = 10,
    force_vision: bool = False,
) -> dict[str, Any]:
    """Extract clean per-page text & visual descriptions from PDFs and/or raw images."""
    pages_out: list[dict[str, Any]] = []
    vision_queue: list[dict[str, Any]] = []
    used_providers: list[str] = []
    used_models: list[str] = []

    for p in paths:
        ext = p.suffix.lower()
        if ext in _IMAGE_EXTS:
            if len(vision_queue) < max_vision_pages:
                with Image.open(p) as im:
                    page_num = len(pages_out) + 1
                    vision_queue.append({"page": page_num, "source": p.name, "data_url": _encode_pil_for_vision(im)})
                    pages_out.append({"page": page_num, "source": p.name, "text": "", "is_vision": True})
        elif ext == ".pdf":
            with pymupdf.open(p) as doc:
                if doc.needs_pass:
                    raise ValueError(f"PDF '{p.name}' is password-protected. Unlock it first.")
                for idx, page in enumerate(doc):
                    raw_txt = (page.get_text("text") or "").strip()
                    pno = len(pages_out) + 1
                    needs_scan_ai = force_vision or len(raw_txt) < 40
                    if needs_scan_ai and len(vision_queue) < max_vision_pages:
                        pix = page.get_pixmap(dpi=135, alpha=False)
                        with Image.frombytes("RGB", [pix.width, pix.height], pix.samples) as im:
                            vision_queue.append({
                                "page": pno,
                                "source": p.name,
                                "data_url": _encode_pil_for_vision(im),
                            })
                        pages_out.append({"page": pno, "source": p.name, "text": raw_txt, "is_vision": True})
                    else:
                        pages_out.append({"page": pno, "source": p.name, "text": raw_txt, "is_vision": False})
        else:
            raise ValueError(f"Unsupported file type '{ext}'. Upload PDF or image files (JPG/PNG/WebP).")

    if not pages_out:
        raise ValueError("No readable pages or images found.")

    if vision_queue:
        # Check whether Gemini is selected/available so we pick safe batch size (1-2 on Groq free 8K TPM, 3 on Gemini)
        candidates = resolve_ai_candidates(provider, groq_key=groq_key, gemini_key=gemini_key)
        batch_size = 3 if candidates[0][0] == "gemini" else 1
        page_lookup = {entry["page"]: entry for entry in pages_out}

        for start in range(0, len(vision_queue), batch_size):
            batch = vision_queue[start : start + batch_size]
            page_labels = ", ".join(f"Page {item['page']}" for item in batch)
            content_parts: list[dict[str, Any]] = [
                {
                    "type": "text",
                    "text": (
                        f"Transcribe ALL handwritten and printed text accurately from {page_labels}. "
                        "Also describe any diagrams, circuits, graphs, tables, or formulas clearly in Markdown "
                        "so nothing conceptual is lost. Group clearly by heading `### Page N`."
                    ),
                }
            ]
            for item in batch:
                content_parts.append({"type": "image_url", "image_url": {"url": item["data_url"]}})

            res = await call_ai_completion(
                [{"role": "user", "content": content_parts}],
                provider=provider,
                needs_vision=True,
                groq_key=groq_key,
                gemini_key=gemini_key,
                max_tokens=2600,
                temperature=0.15,
            )
            used_providers.append(res["provider"])
            used_models.append(res["model"])
            txt = res["content"].strip()
            if len(batch) == 1:
                entry = page_lookup[batch[0]["page"]]
                entry["text"] = f"{entry['text']}\n\n{txt}".strip() if entry["text"] else txt
            else:
                # Split by "### Page X" markers or assign cleanly
                chunks = re.split(r"(?:^|\n)#{1,3}\s*Page\s+(\d+)\b[^\n]*", txt, flags=re.IGNORECASE)
                assigned = set()
                if len(chunks) >= 3:
                    for i in range(1, len(chunks) - 1, 2):
                        try:
                            pno = int(chunks[i])
                            body = chunks[i + 1].strip()
                            if pno in page_lookup and body:
                                page_lookup[pno]["text"] = body
                                assigned.add(pno)
                        except ValueError:
                            continue
                for item in batch:
                    if item["page"] not in assigned:
                        entry = page_lookup[item["page"]]
                        entry["text"] = entry["text"] or txt

    return {
        "pages": pages_out,
        "vision_pages_processed": len(vision_queue),
        "providers_used": sorted(set(used_providers)),
        "models_used": sorted(set(used_models)),
    }


def _rank_relevant_pages(pages: list[dict[str, Any]], query: str, top_k: int = 6, max_chars: int = 10000) -> str:
    """Rank extracted pages against user query via lightweight token scoring for TPM-safe Q&A."""
    tokens = {w.lower() for w in re.findall(r"[A-Za-z0-9]{2,}", query or "")}
    scored: list[tuple[int, int, str]] = []
    for p in pages:
        txt = (p.get("text") or "").strip()
        if not txt:
            continue
        low = txt.lower()
        score = sum(low.count(t) * (3 if len(t) > 4 else 1) for t in tokens) if tokens else 0
        scored.append((score, int(p["page"]), txt))

    if not scored:
        return ""

    # Keep highest scoring pages; fallback to earliest pages when scores tie at 0
    scored.sort(key=lambda item: (-item[0], item[1]))
    chosen = sorted(scored[:top_k], key=lambda item: item[1])

    parts: list[str] = []
    total = 0
    for _score, pno, txt in chosen:
        snippet = txt[: max(600, max_chars // len(chosen))]
        block = f"[Page {pno}]\n{snippet}"
        if total + len(block) > max_chars and parts:
            break
        parts.append(block)
        total += len(block)
    return "\n\n".join(parts)


def _collapse_pages_text(pages: list[dict[str, Any]], max_chars: int = 16000) -> str:
    """Join extracted pages cleanly within context/TPM guardrails."""
    parts: list[str] = []
    total = 0
    for p in pages:
        txt = (p.get("text") or "").strip()
        if not txt:
            continue
        block = f"### Page {p['page']}\n{txt}"
        if total + len(block) > max_chars:
            remaining = max(0, max_chars - total)
            if remaining > 200:
                parts.append(block[:remaining] + "\n...[truncated for token limit]")
            break
        parts.append(block)
        total += len(block)
    return "\n\n".join(parts)


async def analyze_concept_structured(
    pages: list[dict[str, Any]],
    *,
    instructions: str = "",
    provider: str = "auto",
    groq_key: str | None = None,
    gemini_key: str | None = None,
) -> dict[str, Any]:
    """Turn raw extracted image/PDF notes into deeply analyzed, presentation/document-ready structured JSON."""
    combined = _collapse_pages_text(pages, max_chars=15000)
    if not combined.strip():
        raise ValueError("No text or visual content could be extracted from the uploaded file(s).")

    focus_line = f"\nUser special instructions: {instructions.strip()}" if instructions.strip() else ""
    prompt = f"""Analyze the following extracted text/notes/diagrams from the user's images or PDF.
Understand the underlying concept deeply, fix broken OCR/handwriting typos cleanly where clear from technical context, and return ONE valid JSON object matching this exact schema:
{{
  "title": "Clear concise document/presentation title",
  "subtitle": "Concise topic or subject subtitle",
  "subject_area": "e.g. Electronics, Mathematics, Business, Biology, Computer Science",
  "overview": "2-4 sentence clear conceptual overview explaining the big picture",
  "sections": [
    {{
      "heading": "Section or Concept Name",
      "explanation": "Clear well-written explanation (2-4 sentences)",
      "key_points": ["Concise bullet takeaway 1", "Concise bullet takeaway 2"],
      "formulas": ["Optional equation or syntax snippet cleanly formatted"]
    }}
  ],
  "tables": [
    {{
      "title": "Optional summary/comparison/data table title",
      "headers": ["Col 1", "Col 2"],
      "rows": [["Val 1", "Val 2"]]
    }}
  ],
  "takeaways": ["Key conclusion or revision point 1", "Key conclusion 2"]
}}
{focus_line}

EXTRACTED CONTENT:
{combined}"""

    res = await call_ai_completion(
        [
            {"role": "system", "content": "You are an expert technical writer and educator. Always output strict valid JSON."},
            {"role": "user", "content": prompt},
        ],
        provider=provider,
        needs_vision=False,
        json_mode=True,
        groq_key=groq_key,
        gemini_key=gemini_key,
        max_tokens=3400,
    )
    concept = _extract_json_object(res["content"])
    concept.setdefault("title", "AI Concept Analysis")
    concept.setdefault("subtitle", "")
    concept.setdefault("subject_area", "")
    concept.setdefault("overview", "")
    concept.setdefault("sections", [])
    concept.setdefault("tables", [])
    concept.setdefault("takeaways", [])
    concept["extracted_raw_text"] = combined
    return {
        "analysis": concept,
        "provider": res["provider"],
        "model": res["model"],
        "pages": pages,
    }


async def summarize_pages(
    pages: list[dict[str, Any]],
    *,
    style: str = "executive",
    custom_focus: str = "",
    provider: str = "auto",
    groq_key: str | None = None,
    gemini_key: str | None = None,
) -> dict[str, Any]:
    """Summarize PDF pages cleanly with map-reduce chunking on long PDFs."""
    full_text = _collapse_pages_text(pages, max_chars=36000)
    if not full_text:
        raise ValueError("Document contains no readable content.")

    chunk_size = 11000
    if len(full_text) > chunk_size:
        partial_notes: list[str] = []
        for idx in range(0, len(full_text), chunk_size):
            chunk = full_text[idx : idx + chunk_size]
            r = await call_ai_completion(
                [
                    {"role": "system", "content": "Summarize all core arguments, definitions, facts, and data accurately."},
                    {"role": "user", "content": f"Summarize this excerpt concisely:\n\n{chunk}"},
                ],
                provider=provider,
                groq_key=groq_key,
                gemini_key=gemini_key,
                max_tokens=1400,
            )
            partial_notes.append(r["content"].strip())
        synthesis_source = "\n\n---\n\n".join(partial_notes)
    else:
        synthesis_source = full_text

    style_desc = {
        "executive": "Executive summary with top takeaways, metrics, and structured thematic sections.",
        "study": "Comprehensive study guide explaining each core concept clearly with formulas/examples.",
        "bullets": "Ultra-scannable bullet breakdown grouped by theme.",
        "outline": "Structured chapter-by-chapter / section-by-section outline.",
    }.get(style, "Structured summary")

    focus_hint = f" Focus specifically on: {custom_focus}." if custom_focus.strip() else ""
    res = await call_ai_completion(
        [
            {"role": "system", "content": "Output valid JSON matching the requested summary document schema."},
            {
                "role": "user",
                "content": (
                    f"Create a {style_desc}{focus_hint} Return JSON with keys: "
                    "`title`, `subtitle`, `overview`, `sections` ([{heading, explanation, key_points, formulas}]), "
                    "`tables` ([{title, headers, rows}]), `takeaways` ([...]).\n\nSOURCE:\n" + synthesis_source[:14000]
                ),
            },
        ],
        provider=provider,
        json_mode=True,
        groq_key=groq_key,
        gemini_key=gemini_key,
        max_tokens=3200,
    )
    concept = _extract_json_object(res["content"])
    concept.setdefault("title", "Document Summary")
    concept.setdefault("overview", "")
    concept.setdefault("sections", [])
    concept.setdefault("tables", [])
    concept.setdefault("takeaways", [])
    return {"analysis": concept, "provider": res["provider"], "model": res["model"], "pages": pages}


async def translate_pages(
    pages: list[dict[str, Any]],
    *,
    target_language: str = "Spanish",
    provider: str = "auto",
    groq_key: str | None = None,
    gemini_key: str | None = None,
) -> dict[str, Any]:
    """Translate extracted pages into target language cleanly while preserving headings and bullets."""
    non_empty = [p for p in pages if (p.get("text") or "").strip()]
    if not non_empty:
        raise ValueError("No readable text found to translate.")

    translated_sections: list[dict[str, Any]] = []
    last_prov = ""
    last_model = ""
    # Process in <= 3,500 char batches for clean pacing within free-tier TPM limits
    batch: list[dict[str, Any]] = []
    batch_chars = 0

    async def flush_batch(items: list[dict[str, Any]]) -> None:
        nonlocal last_prov, last_model
        joined = "\n\n".join(f"=== PAGE {x['page']} ===\n{x['text'][:3400]}" for x in items)
        res = await call_ai_completion(
            [
                {
                    "role": "system",
                    "content": (
                        f"You are a professional translator. Translate accurately into {target_language}. "
                        "Preserve meaning, math symbols, formatting, and numbered items. Return plain clear translated text."
                    ),
                },
                {"role": "user", "content": joined},
            ],
            provider=provider,
            groq_key=groq_key,
            gemini_key=gemini_key,
            temperature=0.15,
            max_tokens=3000,
        )
        last_prov = res["provider"]
        last_model = res["model"]
        label = (
            f"Page {items[0]['page']}"
            if len(items) == 1
            else f"Pages {items[0]['page']}–{items[-1]['page']}"
        )
        translated_sections.append(
            {
                "heading": label,
                "explanation": res["content"].strip(),
                "key_points": [],
                "formulas": [],
            }
        )

    for p in non_empty[:16]:
        txt = p["text"].strip()
        if batch and batch_chars + len(txt) > 3600:
            await flush_batch(batch)
            batch = []
            batch_chars = 0
        batch.append(p)
        batch_chars += len(txt)
    if batch:
        await flush_batch(batch)

    analysis = {
        "title": f"Translated Document ({target_language})",
        "subtitle": f"Translated across {len(non_empty[:16])} page(s)",
        "overview": f"Complete translation into {target_language}.",
        "sections": translated_sections,
        "tables": [],
        "takeaways": [],
    }
    return {"analysis": analysis, "provider": last_prov, "model": last_model, "pages": pages}


async def generate_questions_from_pages(
    pages: list[dict[str, Any]],
    *,
    question_type: str = "mcq",
    count: int = 10,
    difficulty: str = "medium",
    provider: str = "auto",
    groq_key: str | None = None,
    gemini_key: str | None = None,
) -> dict[str, Any]:
    """Generate structured exam questions / flashcards + downloadable concept sheet."""
    combined = _collapse_pages_text(pages, max_chars=14000)
    if not combined:
        raise ValueError("No content available to generate questions.")
    n = max(3, min(25, int(count)))

    prompt = f"""Generate exactly {n} {difficulty}-difficulty study questions of type '{question_type}' from the source material below.
Return ONE valid JSON object matching:
{{
  "title": "Practice Quiz / Study Questions Title",
  "subtitle": "{n} Questions ({question_type.upper()}, {difficulty.title()})",
  "overview": "Brief summary of tested topics",
  "questions": [
    {{
      "number": 1,
      "type": "{question_type}",
      "question": "Question prompt?",
      "options": ["A) ...", "B) ...", "C) ...", "D) ..."],
      "answer": "Correct option or concise model answer",
      "explanation": "Why this answer is correct"
    }}
  ]
}}
Note: For short_answer / viva / flashcard, `options` may be `[]`.

SOURCE MATERIAL:
{combined}"""

    res = await call_ai_completion(
        [
            {"role": "system", "content": "You are an academic exam designer. Output valid JSON only."},
            {"role": "user", "content": prompt},
        ],
        provider=provider,
        json_mode=True,
        groq_key=groq_key,
        gemini_key=gemini_key,
        max_tokens=3400,
    )
    quiz = _extract_json_object(res["content"])
    questions = quiz.get("questions") or []

    # Map cleanly into unified export schema so user can export directly as PDF/DOCX/PPTX/XLSX/PDF-A!
    q_sections = []
    answer_rows = []
    for i, q in enumerate(questions, start=1):
        opts = [str(o) for o in (q.get("options") or [])]
        q_sections.append(
            {
                "heading": f"Q{i}. {q.get('question', '')}",
                "explanation": f"Answer: {q.get('answer', '')}" + (f" — {q['explanation']}" if q.get("explanation") else ""),
                "key_points": opts,
                "formulas": [],
            }
        )
        answer_rows.append([str(i), str(q.get("question", ""))[:90], str(q.get("answer", "")), str(q.get("explanation", ""))[:120]])

    analysis = {
        "title": quiz.get("title") or "AI Practice Questions",
        "subtitle": quiz.get("subtitle") or f"{len(questions)} {difficulty.title()} Questions",
        "overview": quiz.get("overview") or "",
        "sections": q_sections,
        "tables": [{"title": "Answer Key & Explanations", "headers": ["#", "Question", "Answer", "Explanation"], "rows": answer_rows}] if answer_rows else [],
        "takeaways": [f"Total generated questions: {len(questions)}"],
        "questions": questions,
    }
    return {"analysis": analysis, "provider": res["provider"], "model": res["model"], "pages": pages}


async def chat_with_pages(
    pages: list[dict[str, Any]],
    *,
    question: str,
    history: list[dict[str, str]] | None = None,
    provider: str = "auto",
    groq_key: str | None = None,
    gemini_key: str | None = None,
) -> dict[str, Any]:
    """Answer user Q&A grounded in ranked PDF/image excerpts with page citations."""
    q = (question or "").strip()
    if not q:
        raise ValueError("Enter a question to ask about the document.")
    context = _rank_relevant_pages(pages, q, top_k=6, max_chars=9500)
    if not context:
        raise ValueError("Document has no extracted text.")

    messages: list[dict[str, Any]] = [
        {
            "role": "system",
            "content": (
                "You are FreePDF Studio's grounded document assistant. Answer concisely and accurately using the "
                "provided document excerpts, citing `[Page X]` wherever relevant. If the answer isn't present, say so honestly."
            ),
        }
    ]
    for turn in (history or [])[-6:]:
        role = "assistant" if turn.get("role") == "assistant" else "user"
        msg = (turn.get("content") or "").strip()
        if msg:
            messages.append({"role": role, "content": msg[:1800]})

    messages.append(
        {
            "role": "user",
            "content": f"DOCUMENT EXCERPTS:\n{context}\n\nQUESTION: {q}",
        }
    )

    res = await call_ai_completion(
        messages,
        provider=provider,
        groq_key=groq_key,
        gemini_key=gemini_key,
        temperature=0.25,
        max_tokens=2000,
    )
    return {"answer": res["content"].strip(), "provider": res["provider"], "model": res["model"]}
