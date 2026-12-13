"""Multi-provider Groq, Google Gemini, and local Ollama Vision/LLM service for FreePDF Studio."""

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
from PIL import Image, ImageChops, ImageFilter, ImageOps

from .organize import parse_page_ranges

GROQ_API_URL = "https://api.groq.com/openai/v1/chat/completions"
GEMINI_NATIVE_BASE = "https://generativelanguage.googleapis.com/v1beta/models"
DEFAULT_OLLAMA_URL = "http://127.0.0.1:11434"

# Verified active models on live keys + standard fallback slugs (fastest reliable models first)
GROQ_TEXT_MODELS = ["openai/gpt-oss-120b", "qwen/qwen3.8-27b", "openai/gpt-oss-20b"]
GROQ_VISION_MODELS = ["qwen/qwen3.8-27b"]

GEMINI_MODELS = ["gemini-3.1-flash-lite", "gemini-3.5-flash-lite", "gemini-flash-lite-latest"]

OLLAMA_VISION_FALLBACKS = ["llama3.2-vision", "qwen2.5vl", "gemma3", "llava"]
OLLAMA_TEXT_FALLBACKS = ["llama3.2", "llama3.1", "qwen2.5", "gemma3", "mistral"]

_IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".webp", ".bmp", ".tif", ".tiff"}


def _clean_ollama_url(raw_url: str | None) -> str:
    url = (raw_url or os.getenv("OLLAMA_BASE_URL") or DEFAULT_OLLAMA_URL).strip().rstrip("/")
    if not url.startswith(("http://", "https://")):
        return DEFAULT_OLLAMA_URL
    return url


async def list_ollama_models(ollama_url: str | None = None) -> list[str]:
    """Query local/custom Ollama daemon `/api/tags` for installed models."""
    base = _clean_ollama_url(ollama_url)
    try:
        async with httpx.AsyncClient(timeout=httpx.Timeout(1.5, connect=0.8)) as client:
            resp = await client.get(f"{base}/api/tags")
            if resp.status_code == 200:
                return [m.get("name", "") for m in (resp.json().get("models") or []) if m.get("name")]
    except Exception:
        pass
    return []


def resolve_ai_candidates(
    provider: str = "auto",
    groq_key: str | None = None,
    gemini_key: str | None = None,
    ollama_url: str | None = None,
    *,
    allow_ollama_auto: bool = False,
) -> list[tuple[str, str]]:
    """Return ordered (provider_name, credential_or_url) pairs based on preference and available keys."""
    gk = (groq_key or os.getenv("GROQ_API_KEY") or "").strip()
    mk = (gemini_key or os.getenv("GEMINI_API_KEY") or os.getenv("GOOGLE_API_KEY") or "").strip()
    ol = _clean_ollama_url(ollama_url) if (ollama_url or os.getenv("OLLAMA_BASE_URL")) else ""
    pref = (provider or "auto").strip().lower()

    candidates: list[tuple[str, str]] = []
    if pref == "groq":
        if gk:
            candidates.append(("groq", gk))
    elif pref == "gemini":
        if mk:
            candidates.append(("gemini", mk))
    elif pref == "ollama":
        candidates.append(("ollama", ol or DEFAULT_OLLAMA_URL))
    else:
        # Auto mode: prefer Gemini first (high TPM + native multi-image), then Groq, then local Ollama if configured/running
        if mk:
            candidates.append(("gemini", mk))
        if gk:
            candidates.append(("groq", gk))
        if ol or (allow_ollama_auto and not candidates and not (os.getenv("VERCEL") or os.getenv("VERCEL_ENV"))):
            candidates.append(("ollama", ol or DEFAULT_OLLAMA_URL))

    if not candidates:
        if pref in ("groq", "gemini"):
            label = "Groq" if pref == "groq" else "Google Gemini"
            raise PermissionError(
                f"No {label} API key configured. Click 'Add Free API Key' or set {pref.upper()}_API_KEY."
            )
        raise PermissionError(
            "No AI provider ready. Add a free Groq / Gemini API key or start local Ollama."
        )
    return candidates


_NOTEBOOK_RESPONSE_SCHEMA: dict[str, Any] = {
    "type": "OBJECT",
    "properties": {
        "document_title": {"type": "STRING"},
        "subject_area": {"type": "STRING"},
        "blocks": {
            "type": "ARRAY",
            "items": {
                "type": "OBJECT",
                "properties": {
                    "type": {"type": "STRING"},
                    "text": {"type": "STRING"},
                    "caption": {"type": "STRING"},
                    "box_2d": {"type": "ARRAY", "items": {"type": "INTEGER"}},
                    "headers": {"type": "ARRAY", "items": {"type": "STRING"}},
                    "rows": {"type": "ARRAY", "items": {"type": "ARRAY", "items": {"type": "STRING"}}},
                },
                "required": ["type"],
            },
        },
    },
    "required": ["blocks"],
}

_CONCEPT_RESPONSE_SCHEMA: dict[str, Any] = {
    "type": "OBJECT",
    "properties": {
        "title": {"type": "STRING"},
        "subtitle": {"type": "STRING"},
        "subject_area": {"type": "STRING"},
        "overview": {"type": "STRING"},
        "sections": {
            "type": "ARRAY",
            "items": {
                "type": "OBJECT",
                "properties": {
                    "heading": {"type": "STRING"},
                    "explanation": {"type": "STRING"},
                    "key_points": {"type": "ARRAY", "items": {"type": "STRING"}},
                    "formulas": {"type": "ARRAY", "items": {"type": "STRING"}},
                },
                "required": ["heading"],
            },
        },
        "tables": {
            "type": "ARRAY",
            "items": {
                "type": "OBJECT",
                "properties": {
                    "title": {"type": "STRING"},
                    "headers": {"type": "ARRAY", "items": {"type": "STRING"}},
                    "rows": {"type": "ARRAY", "items": {"type": "ARRAY", "items": {"type": "STRING"}}},
                },
                "required": ["headers", "rows"],
            },
        },
        "takeaways": {"type": "ARRAY", "items": {"type": "STRING"}},
    },
    "required": ["title", "sections"],
}


def _repair_json_strings(txt: str) -> str:
    """Fix unescaped inner quotes, invalid escapes, and raw newlines inside LLM JSON strings."""
    out: list[str] = []
    in_str = False
    esc = False
    i = 0
    n = len(txt)
    while i < n:
        ch = txt[i]
        if not in_str:
            out.append(ch)
            if ch == '"':
                in_str = True
            i += 1
            continue

        if esc:
            if ch in '"\\/bfnrtu':
                out.append("\\" + ch)
            else:
                out.append("\\\\" + ch)
            esc = False
            i += 1
            continue

        if ch == "\\":
            esc = True
            i += 1
            continue
        if ch == "\n":
            out.append("\\n")
            i += 1
            continue
        if ch == "\r":
            i += 1
            continue
        if ch == "\t":
            out.append("\\t")
            i += 1
            continue
        if ch == '"':
            j = i + 1
            while j < n and txt[j] in " \t\r\n":
                j += 1
            if j >= n or txt[j] in (":", ",", "}", "]"):
                out.append('"')
                in_str = False
            elif txt[j] == '"' and re.match(r'^"[^"\n]{1,40}"\s*:', txt[j:]):
                out.append('",')
                in_str = False
            elif txt[j] == "{" and len(out) > 2:
                out.append('",')
                in_str = False
            else:
                out.append('\\"')
            i += 1
            continue
        out.append(ch)
        i += 1

    if in_str:
        out.append('"')
    return "".join(out)


def _close_truncated_json(cleaned: str) -> dict[str, Any] | None:
    """Close truncated arrays/objects cleanly if output hit maxOutputTokens mid-stream."""
    stack: list[str] = []
    ins = False
    es = False
    last_safe = 0
    for idx, ch in enumerate(cleaned):
        if ins:
            if es:
                es = False
            elif ch == "\\":
                es = True
            elif ch == '"':
                ins = False
            continue
        if ch == '"':
            ins = True
        elif ch == "{":
            stack.append("}")
        elif ch == "[":
            stack.append("]")
        elif ch in ("}", "]") and stack and stack[-1] == ch:
            stack.pop()
            if len(stack) <= 2:
                last_safe = idx + 1

    candidates = [cleaned]
    if last_safe > 10:
        candidates.append(cleaned[:last_safe])

    for cand in candidates:
        t = re.sub(r",\s*$", "", cand.rstrip())
        st: list[str] = []
        ins2 = False
        es2 = False
        for c in t:
            if ins2:
                if es2:
                    es2 = False
                elif c == "\\":
                    es2 = True
                elif c == '"':
                    ins2 = False
            elif c == '"':
                ins2 = True
            elif c == "{":
                st.append("}")
            elif c == "[":
                st.append("]")
            elif c in ("}", "]") and st and st[-1] == c:
                st.pop()
        if ins2:
            t += '"'
        t = re.sub(r",\s*$", "", t) + "".join(reversed(st))
        t = re.sub(r",\s*([}\]])", r"\1", t)
        try:
            parsed = json.loads(t)
            if isinstance(parsed, dict):
                return parsed
        except Exception:
            continue
    return None


def _extract_json_object(raw_text: str) -> dict[str, Any]:
    """Parse JSON safely from model output, repairing common missing-comma/quote/truncation issues."""
    txt = re.sub(r"<think>.*?</think>", "", str(raw_text or ""), flags=re.DOTALL | re.IGNORECASE).strip()
    if not txt:
        raise ValueError("AI provider returned an empty response.")
    fence = re.search(r"```(?:json)?\s*(\{.*\})\s*```", txt, flags=re.DOTALL | re.IGNORECASE)
    if fence:
        txt = fence.group(1).strip()
    else:
        open_fence = re.search(r"```(?:json)?\s*(\{.*)", txt, flags=re.DOTALL | re.IGNORECASE)
        if open_fence:
            txt = open_fence.group(1).strip()

    for cand in (txt,):
        try:
            parsed = json.loads(cand)
            if isinstance(parsed, dict):
                return parsed
        except Exception:
            pass

    start = txt.find("{")
    end = txt.rfind("}")
    if start != -1 and end > start:
        try:
            parsed = json.loads(txt[start : end + 1])
            if isinstance(parsed, dict):
                return parsed
        except Exception:
            pass

    core = txt[start:] if start != -1 else txt
    cleaned = _repair_json_strings(core)
    cleaned = re.sub(r'(\}|\]|"|true|false|null|-?\d+)[ \t]*\r?\n([ \t]*(?:"|\{|\[))', r"\1,\n\2", cleaned)
    cleaned = re.sub(r",\s*([}\]])", r"\1", cleaned)
    try:
        parsed = json.loads(cleaned)
        if isinstance(parsed, dict):
            return parsed
    except Exception:
        pass

    closed = _close_truncated_json(cleaned)
    if closed is not None:
        return closed
    raise ValueError("Could not parse structured JSON from AI response.")


def _messages_to_gemini_payload(
    messages: list[dict[str, Any]],
    *,
    temperature: float,
    max_tokens: int,
    json_mode: bool,
    response_schema: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Convert OpenAI-style messages into Gemini Native generateContent payload."""
    sys_parts: list[dict[str, str]] = []
    contents: list[dict[str, Any]] = []

    for msg in messages:
        role = msg.get("role", "user")
        content = msg.get("content", "")
        if role == "system":
            if isinstance(content, str) and content.strip():
                sys_parts.append({"text": content})
            continue
        gem_role = "model" if role == "assistant" else "user"
        parts: list[dict[str, Any]] = []
        if isinstance(content, str):
            parts.append({"text": content})
        elif isinstance(content, list):
            for item in content:
                if item.get("type") == "text":
                    parts.append({"text": str(item.get("text") or "")})
                elif item.get("type") == "image_url":
                    url = str((item.get("image_url") or {}).get("url") or "")
                    m = re.match(r"^data:([^;]+);base64,(.+)$", url, flags=re.DOTALL)
                    if m:
                        parts.append({"inline_data": {"mime_type": m.group(1), "data": m.group(2)}})
        if parts:
            contents.append({"role": gem_role, "parts": parts})

    payload: dict[str, Any] = {
        "contents": contents,
        "generationConfig": {
            "temperature": temperature,
            "maxOutputTokens": max_tokens,
        },
    }
    if sys_parts:
        payload["systemInstruction"] = {"parts": sys_parts}
    if json_mode:
        payload["generationConfig"]["responseMimeType"] = "application/json"
        if response_schema:
            payload["generationConfig"]["responseSchema"] = response_schema
    return payload


async def call_ai_completion(
    messages: list[dict[str, Any]],
    *,
    provider: str = "auto",
    needs_vision: bool = False,
    json_mode: bool = False,
    response_schema: dict[str, Any] | None = None,
    groq_key: str | None = None,
    gemini_key: str | None = None,
    ollama_url: str | None = None,
    groq_model: str | None = None,
    gemini_model: str | None = None,
    ollama_model: str | None = None,
    temperature: float = 0.25,
    max_tokens: int = 3200,
) -> dict[str, Any]:
    """Call Gemini (Native REST), Groq, or local Ollama with model/provider failover and 429 retry."""
    candidates = resolve_ai_candidates(
        provider,
        groq_key=groq_key,
        gemini_key=gemini_key,
        ollama_url=ollama_url,
        allow_ollama_auto=(provider == "auto"),
    )
    last_error = "AI call failed."

    has_ollama = any(p == "ollama" for p, _ in candidates)
    timeout = httpx.Timeout(90.0 if has_ollama else 24.0, connect=8.0)
    async with httpx.AsyncClient(timeout=timeout) as client:
        for prov, cred in candidates:
            if prov == "gemini":
                preferred = (gemini_model or "").strip()
                models = [preferred, *[m for m in GEMINI_MODELS if m != preferred]] if preferred else list(GEMINI_MODELS)
                for model in models:
                    url = f"{GEMINI_NATIVE_BASE}/{model}:generateContent"
                    headers = {"x-goog-api-key": cred, "Content-Type": "application/json"}
                    use_json = json_mode
                    use_schema = response_schema
                    for attempt in range(2):
                        payload = _messages_to_gemini_payload(
                            messages,
                            temperature=temperature,
                            max_tokens=max_tokens,
                            json_mode=use_json,
                            response_schema=use_schema,
                        )
                        try:
                            resp = await client.post(url, headers=headers, json=payload)
                        except httpx.HTTPError as exc:
                            last_error = f"gemini ({model}) network error: {exc}"
                            if isinstance(exc, httpx.TimeoutException) or attempt >= 1:
                                break
                            await asyncio.sleep(0.4)
                            continue

                        if resp.status_code == 200:
                            data = resp.json()
                            cands = data.get("candidates") or []
                            parts = ((cands[0].get("content") or {}).get("parts") or []) if cands else []
                            text_out = "".join(p.get("text", "") for p in parts if isinstance(p, dict))
                            if text_out.strip():
                                return {
                                    "content": text_out,
                                    "provider": "gemini",
                                    "model": model,
                                    "usage": data.get("usageMetadata") or {},
                                }
                            last_error = f"gemini ({model}) returned empty content."
                            break

                        err_detail = resp.text[:350]
                        try:
                            err_detail = resp.json().get("error", {}).get("message") or err_detail
                        except Exception:
                            pass
                        last_error = f"gemini ({model}) HTTP {resp.status_code}: {err_detail}"

                        if resp.status_code in (401, 403):
                            break
                        if resp.status_code == 404 or "not found" in err_detail.lower() or "no longer available" in err_detail.lower():
                            break
                        if resp.status_code in (500, 502, 503, 504):
                            break
                        if resp.status_code == 429 and attempt < 1:
                            await asyncio.sleep(2.0)
                            continue
                        if resp.status_code == 400 and (use_schema or use_json):
                            if use_schema:
                                use_schema = None
                            else:
                                use_json = False
                            continue
                        break

                    if "HTTP 401" in last_error or "HTTP 403" in last_error:
                        break
                continue

            if prov == "ollama":
                base = _clean_ollama_url(cred)
                installed = await list_ollama_models(base)
                if not installed and not (ollama_model or "").strip():
                    last_error = (
                        f"Ollama not running or no models installed at {base}. "
                        "Run `ollama serve` and pull a model (e.g. `ollama pull llama3.2-vision` or `ollama pull llama3.2`)."
                    )
                    continue
                vision_hits = [m for m in installed if any(k in m.lower() for k in ("vision", "vl", "llava", "gemma3", "minicpm"))]
                preferred = (ollama_model or "").strip()
                if preferred:
                    models = [preferred]
                elif needs_vision:
                    models = vision_hits or installed or OLLAMA_VISION_FALLBACKS
                else:
                    models = installed or OLLAMA_TEXT_FALLBACKS
                url = f"{base}/v1/chat/completions"
                headers = {"Authorization": "Bearer ollama", "Content-Type": "application/json"}
            else:
                # Groq
                url = GROQ_API_URL
                defaults = GROQ_VISION_MODELS if needs_vision else GROQ_TEXT_MODELS
                preferred = (groq_model or "").strip()
                models = [preferred, *[m for m in defaults if m != preferred]] if preferred else list(defaults)
                headers = {"Authorization": f"Bearer {cred}", "Content-Type": "application/json"}

            for model in models:
                payload = {
                    "model": model,
                    "messages": messages,
                    "temperature": temperature,
                    "max_tokens": max_tokens,
                }
                if json_mode and prov != "ollama":
                    payload["response_format"] = {"type": "json_object"}

                for attempt in range(2):
                    try:
                        resp = await client.post(url, headers=headers, json=payload)
                    except httpx.HTTPError as exc:
                        last_error = f"{prov} ({model}) network error: {exc}"
                        if prov == "ollama" or isinstance(exc, httpx.TimeoutException) or attempt >= 1:
                            break
                        await asyncio.sleep(0.5)
                        continue

                    if resp.status_code == 200:
                        data = resp.json()
                        choices = data.get("choices") or []
                        content = choices[0].get("message", {}).get("content", "") or "" if choices else ""
                        if not content.strip():
                            last_error = f"{prov}/{model} returned blank output."
                            break
                        return {
                            "content": content,
                            "provider": prov,
                            "model": data.get("model") or model,
                            "usage": data.get("usage") or {},
                        }

                    err_detail = resp.text[:350]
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
                        break
                    if resp.status_code == 404 or "not found" in err_detail.lower() or "decommissioned" in err_detail.lower():
                        break
                    if resp.status_code == 429 and attempt < 2:
                        wait_sec = 2.5 * (attempt + 1)
                        ra = resp.headers.get("retry-after")
                        if ra:
                            try:
                                wait_sec = min(10.0, max(1.0, float(ra)))
                            except ValueError:
                                pass
                        await asyncio.sleep(wait_sec)
                        continue
                    if resp.status_code == 400 and payload.get("response_format"):
                        payload.pop("response_format", None)
                        continue
                    break

                if prov != "ollama" and ("HTTP 401" in last_error or "HTTP 403" in last_error):
                    break

    raise RuntimeError(last_error)


def _encode_pil_for_vision(im: Image.Image, max_edge: int = 1280, quality: int = 82) -> str:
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
    work.save(buf, format="JPEG", quality=quality, optimize=True)
    b64 = base64.b64encode(buf.getvalue()).decode("ascii")
    return f"data:image/jpeg;base64,{b64}"


async def extract_pages_hybrid(
    paths: list[Path],
    *,
    provider: str = "auto",
    groq_key: str | None = None,
    gemini_key: str | None = None,
    ollama_url: str | None = None,
    ollama_model: str | None = None,
    max_vision_pages: int = 30,
    force_vision: bool = False,
    page_range: str | None = None,
) -> dict[str, Any]:
    """Extract clean per-page text & visual descriptions from PDFs and/or raw images."""
    pages_out: list[dict[str, Any]] = []
    vision_queue: list[dict[str, Any]] = []
    used_providers: list[str] = []
    used_models: list[str] = []
    total_source_pages = 0

    for p in paths:
        ext = p.suffix.lower()
        if ext in _IMAGE_EXTS:
            total_source_pages += 1
            if len(vision_queue) < max_vision_pages:
                with Image.open(p) as im:
                    page_num = len(pages_out) + 1
                    vision_queue.append({"page": page_num, "source": p.name, "data_url": _encode_pil_for_vision(im)})
                    pages_out.append({"page": page_num, "source": p.name, "text": "", "is_vision": True})
        elif ext == ".pdf":
            with pymupdf.open(p) as doc:
                if doc.needs_pass:
                    raise ValueError(f"PDF '{p.name}' is password-protected. Unlock it first.")
                total_source_pages += len(doc)
                target_indices = list(dict.fromkeys(parse_page_ranges(page_range, len(doc))))
                dense_multi = len(target_indices) > 2
                render_dpi = 115 if dense_multi else 135
                edge_limit = 1080 if dense_multi else 1280
                jpeg_q = 78 if dense_multi else 82

                for idx in target_indices:
                    page = doc[idx]
                    raw_txt = (page.get_text("text") or "").strip()
                    pno = idx + 1 if len(paths) == 1 else len(pages_out) + 1
                    needs_scan_ai = force_vision or len(raw_txt) < 40
                    if needs_scan_ai and len(vision_queue) < max_vision_pages:
                        pix = page.get_pixmap(dpi=render_dpi, alpha=False)
                        with Image.frombytes("RGB", [pix.width, pix.height], pix.samples) as im:
                            vision_queue.append({
                                "page": pno,
                                "source": p.name,
                                "data_url": _encode_pil_for_vision(im, max_edge=edge_limit, quality=jpeg_q),
                            })
                        pages_out.append({"page": pno, "source": p.name, "text": raw_txt, "is_vision": True})
                    elif not needs_scan_ai:
                        pages_out.append({"page": pno, "source": p.name, "text": raw_txt, "is_vision": False})
        else:
            raise ValueError(f"Unsupported file type '{ext}'. Upload PDF or image files (JPG/PNG/WebP).")

    if not pages_out:
        raise ValueError("No readable pages or images found.")

    if vision_queue:
        candidates = resolve_ai_candidates(
            provider,
            groq_key=groq_key,
            gemini_key=gemini_key,
            ollama_url=ollama_url,
            allow_ollama_auto=True,
        )
        batch_size = 3 if candidates[0][0] == "gemini" else 1
        max_concurrency = 4 if candidates[0][0] == "gemini" else 1
        page_lookup = {entry["page"]: entry for entry in pages_out}
        batches = [vision_queue[start : start + batch_size] for start in range(0, len(vision_queue), batch_size)]
        sem = asyncio.Semaphore(max_concurrency)

        async def _run_vision_batch(batch: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], dict[str, Any]]:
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

            async with sem:
                res = await call_ai_completion(
                    [{"role": "user", "content": content_parts}],
                    provider=provider,
                    needs_vision=True,
                    groq_key=groq_key,
                    gemini_key=gemini_key,
                    ollama_url=ollama_url,
                    ollama_model=ollama_model,
                    max_tokens=3600,
                    temperature=0.15,
                )
            return batch, res

        batch_results = await asyncio.gather(*(_run_vision_batch(b) for b in batches))
        for batch, res in batch_results:
            used_providers.append(res["provider"])
            used_models.append(res["model"])
            txt = res["content"].strip()
            if len(batch) == 1:
                entry = page_lookup[batch[0]["page"]]
                entry["text"] = f"{entry['text']}\n\n{txt}".strip() if entry["text"] else txt
            else:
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
        "total_source_pages": total_source_pages,
        "providers_used": sorted(set(used_providers)),
        "models_used": sorted(set(used_models)),
    }


def _rank_relevant_pages(pages: list[dict[str, Any]], query: str, top_k: int = 6, max_chars: int = 10000) -> str:
    """Rank extracted pages against user query via lightweight token scoring."""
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


def _collapse_pages_text(pages: list[dict[str, Any]], max_chars: int = 24000) -> str:
    """Join extracted pages evenly within context/TPM guardrails."""
    non_empty = [(p, (p.get("text") or "").strip()) for p in pages if (p.get("text") or "").strip()]
    if not non_empty:
        return ""
    blocks = [f"### Page {p['page']}\n{txt}" for p, txt in non_empty]
    joined = "\n\n".join(blocks)
    if len(joined) <= max_chars:
        return joined

    per_page = max(320, (max_chars - 24 * len(non_empty)) // len(non_empty))
    parts: list[str] = []
    for p, txt in non_empty:
        body = txt if len(txt) <= per_page else txt[:per_page].rstrip() + "..."
        parts.append(f"### Page {p['page']}\n{body}")
    return "\n\n".join(parts)[:max_chars]


def _ensure_non_empty_concept_structure(
    concept: dict[str, Any],
    *,
    default_title: str,
    source_text: str,
) -> dict[str, Any]:
    """Ensure parsed concept/summary JSON always has a non-empty title and usable content sections."""
    if not isinstance(concept, dict):
        concept = {}
    if not str(concept.get("title") or "").strip():
        concept["title"] = default_title
    concept["subtitle"] = str(concept.get("subtitle") or "").strip()
    concept["subject_area"] = str(concept.get("subject_area") or "").strip()
    concept["overview"] = str(concept.get("overview") or "").strip()
    sections = concept.get("sections") if isinstance(concept.get("sections"), list) else []
    tables = concept.get("tables") if isinstance(concept.get("tables"), list) else []
    takeaways = concept.get("takeaways") if isinstance(concept.get("takeaways"), list) else []

    has_sec = any(
        isinstance(s, dict)
        and (
            str(s.get("heading") or "").strip()
            or str(s.get("explanation") or "").strip()
            or s.get("key_points")
            or s.get("formulas")
        )
        for s in sections
    )
    if not (has_sec or concept["overview"] or tables or takeaways):
        # Auto-recover structured sections directly from extracted page text so exports are never blank
        raw = str(source_text or "").strip()
        chunks = re.split(r"(?:^|\n)###\s+(Page\s+\d+[^\n]*)\n", raw)
        recovered: list[dict[str, Any]] = []
        if len(chunks) >= 3:
            for idx in range(1, len(chunks) - 1, 2):
                body = chunks[idx + 1].strip()
                if body:
                    recovered.append({"heading": chunks[idx].strip(), "explanation": body, "key_points": [], "formulas": []})
        if not recovered and raw:
            for start in range(0, len(raw), 2400):
                part = raw[start : start + 2400].strip()
                if part:
                    recovered.append({"heading": f"Section {len(recovered) + 1}", "explanation": part, "key_points": [], "formulas": []})
        sections = recovered
        if not concept["overview"] and recovered:
            concept["overview"] = f"Extracted and organized {len(recovered)} page section(s) from the uploaded document."

    concept["sections"] = sections
    concept["tables"] = tables
    concept["takeaways"] = takeaways
    return concept


async def analyze_concept_structured(
    pages: list[dict[str, Any]],
    *,
    instructions: str = "",
    provider: str = "auto",
    groq_key: str | None = None,
    gemini_key: str | None = None,
    ollama_url: str | None = None,
    ollama_model: str | None = None,
) -> dict[str, Any]:
    """Turn extracted image/PDF notes into analyzed, export-ready structured JSON."""
    is_groq = (provider or "").strip().lower() == "groq"
    combined = _collapse_pages_text(pages, max_chars=20000 if is_groq else 36000)
    if not combined.strip():
        raise ValueError("No text or visual content could be extracted from the uploaded file(s).")

    focus_line = f"\nUser special instructions: {instructions.strip()}" if instructions.strip() else ""
    prompt = f"""Analyze the following extracted text/notes/diagrams from the user's images or PDF.
Understand the underlying concept deeply, cover EVERY question, problem, and topic from Page 1 through the very last page without stopping halfway or skipping later questions (e.g. if Q1 through Q16 exist across pages, include all of them cleanly), fix broken OCR/handwriting typos where clear from technical context, and return ONE valid JSON object matching this exact schema:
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
        response_schema=_CONCEPT_RESPONSE_SCHEMA,
        groq_key=groq_key,
        gemini_key=gemini_key,
        ollama_url=ollama_url,
        ollama_model=ollama_model,
        max_tokens=4096 if is_groq else (6500 if len(pages) > 10 else 3600),
    )
    concept = _extract_json_object(res["content"])
    concept = _ensure_non_empty_concept_structure(
        concept,
        default_title="AI Concept Analysis",
        source_text=combined,
    )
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
    ollama_url: str | None = None,
    ollama_model: str | None = None,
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
                ollama_url=ollama_url,
                ollama_model=ollama_model,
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
                    f"Create a {style_desc}{focus_hint} Cover all pages and questions from beginning to end. Return JSON with keys: "
                    "`title`, `subtitle`, `overview`, `sections` ([{heading, explanation, key_points, formulas}]), "
                    "`tables` ([{title, headers, rows}]), `takeaways` ([...]).\n\nSOURCE:\n" + synthesis_source[:32000]
                ),
            },
        ],
        provider=provider,
        json_mode=True,
        response_schema=_CONCEPT_RESPONSE_SCHEMA,
        groq_key=groq_key,
        gemini_key=gemini_key,
        ollama_url=ollama_url,
        ollama_model=ollama_model,
        max_tokens=4800,
    )
    concept = _extract_json_object(res["content"])
    concept = _ensure_non_empty_concept_structure(
        concept,
        default_title="Document Summary",
        source_text=synthesis_source,
    )
    return {"analysis": concept, "provider": res["provider"], "model": res["model"], "pages": pages}


async def translate_pages(
    pages: list[dict[str, Any]],
    *,
    target_language: str = "Spanish",
    provider: str = "auto",
    groq_key: str | None = None,
    gemini_key: str | None = None,
    ollama_url: str | None = None,
    ollama_model: str | None = None,
) -> dict[str, Any]:
    """Translate extracted pages into target language cleanly while preserving headings and bullets."""
    non_empty = [p for p in pages if (p.get("text") or "").strip()]
    if not non_empty:
        raise ValueError("No readable text found to translate.")

    translated_sections: list[dict[str, Any]] = []
    last_prov = ""
    last_model = ""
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
            ollama_url=ollama_url,
            ollama_model=ollama_model,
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

    targets = non_empty[:30]
    for p in targets:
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
        "subtitle": f"Translated across {len(targets)} page(s)",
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
    ollama_url: str | None = None,
    ollama_model: str | None = None,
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
        ollama_url=ollama_url,
        ollama_model=ollama_model,
        max_tokens=3400,
    )
    quiz = _extract_json_object(res["content"])
    questions = quiz.get("questions") or []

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
    ollama_url: str | None = None,
    ollama_model: str | None = None,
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
        ollama_url=ollama_url,
        ollama_model=ollama_model,
        temperature=0.25,
        max_tokens=2000,
    )
    return {"answer": res["content"].strip(), "provider": res["provider"], "model": res["model"]}


def _isolate_diagram_png(
    source_img: Image.Image,
    box_2d: list[Any],
    *,
    max_width: int = 580,
    ink_rgb: tuple[int, int, int] = (20, 44, 102),
) -> str | None:
    """Crop a detected figure via normalized [ymin, xmin, ymax, xmax] and strip lined paper into transparent PNG."""
    if not isinstance(box_2d, (list, tuple)) or len(box_2d) != 4:
        return None
    try:
        ymin, xmin, ymax, xmax = [float(v) for v in box_2d]
    except (TypeError, ValueError):
        return None

    ymin = max(0.0, min(1000.0, ymin))
    xmin = max(0.0, min(1000.0, xmin))
    ymax = max(0.0, min(1000.0, ymax))
    xmax = max(0.0, min(1000.0, xmax))
    if (ymax - ymin) < 35 or (xmax - xmin) < 35:
        return None
    if (ymax - ymin) > 940 and (xmax - xmin) > 940:
        return None

    # Pad tightly vertically so adjacent text lines aren't captured while horizontal edge labels stay intact
    xmin_p = max(0.0, xmin - 28.0)
    xmax_p = min(1000.0, xmax + 28.0)
    ymin_p = max(0.0, ymin - 12.0)
    ymax_p = min(1000.0, ymax + 12.0)

    rgb = ImageOps.exif_transpose(source_img).convert("RGB")
    w, h = rgb.size
    left = int(xmin_p * w / 1000.0)
    top = int(ymin_p * h / 1000.0)
    right = int(xmax_p * w / 1000.0)
    bottom = int(ymax_p * h / 1000.0)
    if (right - left) < 24 or (bottom - top) < 24:
        return None

    crop = rgb.crop((left, top, right, bottom))
    cw, ch = crop.size
    sm_w, sm_h = max(4, cw // 14), max(4, ch // 14)
    bg = (
        crop.resize((sm_w, sm_h), Image.Resampling.BILINEAR)
        .filter(ImageFilter.GaussianBlur(2))
        .resize((cw, ch), Image.Resampling.BICUBIC)
    )
    diff = ImageChops.subtract(bg.convert("L"), crop.convert("L"))
    _lo_val, hi_val = diff.getextrema()
    if hi_val < 36:
        return None

    thresh = max(28, min(42, int(hi_val * 0.18)))
    gain = 255.0 / max(36.0, float(hi_val) * 0.45 - thresh)
    lut = [0 if v < thresh else min(255, int((v - thresh) * gain)) for v in range(256)]
    alpha = diff.point(lut)
    bbox = alpha.getbbox()
    if not bbox or (bbox[2] - bbox[0]) < 20 or (bbox[3] - bbox[1]) < 20:
        return None

    t_left = max(0, bbox[0] - 6)
    t_top = max(0, bbox[1] - 6)
    t_right = min(cw, bbox[2] + 6)
    t_bottom = min(ch, bbox[3] + 6)
    alpha = alpha.crop((t_left, t_top, t_right, t_bottom))

    ink = Image.new("RGBA", alpha.size, (*ink_rgb, 255))
    ink.putalpha(alpha)
    if ink.width > max_width:
        scale = max_width / float(ink.width)
        ink = ink.resize((max_width, max(1, int(ink.height * scale))), Image.Resampling.LANCZOS)

    # Quantize monochrome anti-aliased RGBA ink into 16 palette entries (shrinks PNG ~85% while keeping sharp edges)
    ink_q = ink.quantize(colors=16, method=Image.Quantize.FASTOCTREE)
    buf = io.BytesIO()
    ink_q.save(buf, format="PNG", optimize=True)
    return "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode("ascii")


async def transcribe_notebook_structured(
    paths: list[Path],
    *,
    instructions: str = "",
    provider: str = "auto",
    groq_key: str | None = None,
    gemini_key: str | None = None,
    ollama_url: str | None = None,
    ollama_model: str | None = None,
    max_vision_pages: int = 30,
    force_vision: bool = True,
    page_range: str | None = None,
    paper_style: str = "ruled",
) -> dict[str, Any]:
    """Perform faithful page-by-page transcription + cleaned inline diagram extraction into Digital Notebook format."""
    candidates = resolve_ai_candidates(
        provider,
        groq_key=groq_key,
        gemini_key=gemini_key,
        ollama_url=ollama_url,
        allow_ollama_auto=True,
    )
    primary_prov = candidates[0][0]
    preferred_gemini = GEMINI_MODELS[0] if primary_prov == "gemini" else None

    # Collect target source items (lightweight 115 DPI Vision payloads; high-res kept lazy on disk for diagram crops)
    work_items: list[dict[str, Any]] = []
    total_source_pages = 0

    for path in paths:
        ext = path.suffix.lower()
        if ext in _IMAGE_EXTS:
            total_source_pages += 1
            if len(work_items) < max_vision_pages:
                with Image.open(path) as im:
                    pno = len(work_items) + 1
                    work_items.append({
                        "page": pno,
                        "source": path.name,
                        "kind": "image",
                        "path": path,
                        "raw_text": "",
                        "data_url": _encode_pil_for_vision(im, max_edge=1240, quality=82),
                    })
        elif ext == ".pdf":
            with pymupdf.open(path) as doc:
                if doc.needs_pass:
                    raise ValueError(f"PDF '{path.name}' is password-protected. Unlock it first.")
                total_source_pages += len(doc)
                target_indices = list(dict.fromkeys(parse_page_ranges(page_range, len(doc))))
                dense = len(target_indices) > 2
                v_dpi = 115 if dense else 135
                v_edge = 1120 if dense else 1280
                v_q = 80 if dense else 84
                for idx in target_indices:
                    if len(work_items) >= max_vision_pages:
                        break
                    page = doc[idx]
                    raw_txt = (page.get_text("text") or "").strip()
                    pno = idx + 1 if len(paths) == 1 else len(work_items) + 1
                    has_visuals = force_vision or len(raw_txt) < 60 or bool(page.get_images()) or len(page.get_drawings()) > 4
                    data_url = None
                    if has_visuals:
                        pix = page.get_pixmap(dpi=v_dpi, alpha=False)
                        with Image.frombytes("RGB", [pix.width, pix.height], pix.samples) as im:
                            data_url = _encode_pil_for_vision(im, max_edge=v_edge, quality=v_q)
                    work_items.append({
                        "page": pno,
                        "source": path.name,
                        "kind": "pdf",
                        "path": path,
                        "pdf_idx": idx,
                        "raw_text": raw_txt,
                        "data_url": data_url,
                    })
        else:
            raise ValueError(f"Unsupported file type '{ext}'. Upload PDF or image files (JPG/PNG/WebP).")

    if not work_items:
        raise ValueError("No readable pages or images found.")

    focus_extra = f"\nUser focus note: {instructions.strip()}" if instructions.strip() else ""
    max_concurrency = 4 if primary_prov == "gemini" else 1
    sem = asyncio.Semaphore(max_concurrency)

    async def _transcribe_one(item: dict[str, Any]) -> dict[str, Any]:
        pno = item["page"]
        if not item.get("data_url"):
            lines = [ln.strip() for ln in item["raw_text"].splitlines() if ln.strip()]
            blocks = [{"type": "text", "text": ln} for ln in lines]
            return {
                "page": pno,
                "source": item["source"],
                "document_title": "",
                "blocks": blocks,
                "provider": "pymupdf",
                "model": "text-layer",
                "raw_text": item["raw_text"],
            }

        prompt = f"""Transcribe THIS single page (Page {pno}) completely, faithfully, and in exact top-to-bottom reading order into structured digital notebook blocks, PLUS detect bounding boxes for any drawn diagrams, circuits, graphs, or waveforms.
Return ONE strict JSON object:
{{
  "document_title": "Course code / header / topic name if visible on page, else empty string",
  "subject_area": "Short subject label e.g. Analog Circuits, Physics, Mathematics",
  "blocks": [
    {{"type": "heading", "text": "Question number/title or major section heading verbatim"}},
    {{"type": "label", "text": "e.g. Answer: or Proof: or Derivation:"}},
    {{"type": "diagram", "box_2d": [ymin, xmin, ymax, xmax], "caption": "Short figure description"}},
    {{"type": "text", "text": "Paragraph, definition, explanation, or subpoint"}},
    {{"type": "math", "text": "Formula, equation step, or numerical substitution line using clean Unicode (α β γ Δ θ φ ω Ω μ π √ ≈ ≃ ≤ ≥ ≠ ± × ÷ · → ⇒ ∴ ∵ ∫ ∂ ∠ ° ∞ −) and _ / ^ for sub/superscripts like I_B, V_CC, R_C, 10^-5"}},
    {{"type": "bullet", "text": "(i) Bullet or numbered item"}},
    {{"type": "table", "headers": ["Col 1", "Col 2"], "rows": [["Val 1", "Val 2"]]}}
  ]
}}
CRITICAL RULES:
1. Transcribe EVERY question number verbatim — look carefully in the left/top margin for faint question numbers (e.g. `1) a)`, `9) a)`, `10) a)`, `11) a)`, `12) b)`, `15) a)`, `16) a)`) and keep leading digits exact (do not drop digits or misread `1) a)` as `Da)`), plus EVERY equation step, numerical calculation, and sentence completely — NEVER summarize or drop steps.
2. Put math/equations cleanly as separate `"math"` blocks line-by-line using pure Unicode math (`α β γ Δ θ φ ω Ω μ π √ ≈ ≃ ≤ ≥ ≠ ± × ÷ · → ⇒ ∴ ∵ ∠ ° ∞ −`, `a / b`, and `X_Y` / `X^Z`) — NEVER emit raw LaTeX backslashes like `\\frac`, `\\mu`, `\\times`, or `$...$`.
3. For every hand-drawn circuit, schematic, waveform plot, graph, or block diagram, emit `{{"type": "diagram", "box_2d": [ymin, xmin, ymax, xmax], "caption": "..."}}` right where it belongs in reading order.
4. `box_2d` MUST be 4 integers `[top, left, bottom, right]` in `0..1000` normalized page scale enclosing the complete drawing + its component/axis labels cleanly without capturing prose paragraphs.{focus_extra}"""

        vision_msg = [
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": prompt},
                    {"type": "image_url", "image_url": {"url": item["data_url"]}},
                ],
            }
        ]
        parsed: dict[str, Any] | None = None
        res: dict[str, Any] | None = None
        last_json_err = ""

        async with sem:
            # Attempt 1: Primary fast model with strict Gemini responseSchema
            try:
                res = await call_ai_completion(
                    vision_msg,
                    provider=provider,
                    needs_vision=True,
                    json_mode=True,
                    response_schema=_NOTEBOOK_RESPONSE_SCHEMA,
                    groq_key=groq_key,
                    gemini_key=gemini_key,
                    ollama_url=ollama_url,
                    groq_model=None,
                    gemini_model=preferred_gemini,
                    ollama_model=ollama_model,
                    temperature=0.1,
                    max_tokens=4096,
                )
                cand_parsed = _extract_json_object(res["content"])
                if not isinstance(cand_parsed.get("blocks"), list) or not cand_parsed["blocks"]:
                    raise ValueError("AI returned empty blocks array.")
                parsed = cand_parsed
            except Exception as jexc:
                last_json_err = str(jexc)

            # Attempt 2: Retry with alternate fast Gemini model / Groq if JSON still failed
            if parsed is None:
                alt_gemini = GEMINI_MODELS[1] if len(GEMINI_MODELS) > 1 and primary_prov == "gemini" else None
                try:
                    res = await call_ai_completion(
                        vision_msg,
                        provider=provider,
                        needs_vision=True,
                        json_mode=True,
                        response_schema=_NOTEBOOK_RESPONSE_SCHEMA,
                        groq_key=groq_key,
                        gemini_key=gemini_key,
                        ollama_url=ollama_url,
                        gemini_model=alt_gemini,
                        ollama_model=ollama_model,
                        temperature=0.05,
                        max_tokens=4096,
                    )
                    cand_parsed = _extract_json_object(res["content"])
                    if not isinstance(cand_parsed.get("blocks"), list) or not cand_parsed["blocks"]:
                        raise ValueError("AI returned empty blocks array on retry.")
                    parsed = cand_parsed
                except Exception as jexc2:
                    last_json_err = str(jexc2)

            # Attempt 3: Plain-text Vision transcription fallback (guaranteed readable lines, never a parse error)
            if parsed is None:
                txt_prompt = (
                    f"Transcribe Page {pno} completely and line-by-line in clean Unicode math notation "
                    "(α β Ω μ π √ ≈ ∴ ⇒ − ° ≤ ≥ and I_B / V_CC / 10^-5). "
                    "Do not return JSON, just clear line-by-line transcribed notes."
                )
                res = await call_ai_completion(
                    [
                        {
                            "role": "user",
                            "content": [
                                {"type": "text", "text": txt_prompt},
                                {"type": "image_url", "image_url": {"url": item["data_url"]}},
                            ],
                        }
                    ],
                    provider=provider,
                    needs_vision=True,
                    json_mode=False,
                    groq_key=groq_key,
                    gemini_key=gemini_key,
                    ollama_url=ollama_url,
                    gemini_model="gemini-3.1-flash-lite" if primary_prov == "gemini" else None,
                    ollama_model=ollama_model,
                    temperature=0.1,
                    max_tokens=3600,
                )
                lines = [ln.strip() for ln in res["content"].splitlines() if ln.strip()]
                parsed = {
                    "document_title": "",
                    "subject_area": "",
                    "blocks": [{"type": "text", "text": ln} for ln in lines]
                    or [{"type": "note", "text": f"Page {pno}: no readable text extracted ({last_json_err})."}],
                }
        raw_blocks = parsed.get("blocks") if isinstance(parsed.get("blocks"), list) else []

        # Lazily crop diagrams from sharp high-res image only when this page actually has diagrams
        diag_blocks = [b for b in raw_blocks if isinstance(b, dict) and b.get("type") == "diagram" and b.get("box_2d")]
        hi_img: Image.Image | None = None
        if diag_blocks:
            try:
                if item["kind"] == "image":
                    hi_img = Image.open(item["path"]).convert("RGB")
                else:
                    with pymupdf.open(item["path"]) as pdf_doc:
                        pix = pdf_doc[item["pdf_idx"]].get_pixmap(dpi=190, alpha=False)
                        hi_img = Image.frombytes("RGB", [pix.width, pix.height], pix.samples)
            except Exception:
                hi_img = None

        clean_blocks: list[dict[str, Any]] = []
        plain_lines: list[str] = []
        try:
            for b in raw_blocks:
                if not isinstance(b, dict):
                    continue
                btype = str(b.get("type") or "text").strip().lower()
                if btype == "diagram":
                    png_uri = _isolate_diagram_png(hi_img, b.get("box_2d")) if hi_img is not None else None
                    if png_uri:
                        cap = str(b.get("caption") or "").strip()
                        clean_blocks.append({"type": "diagram", "image_data_url": png_uri, "caption": cap})
                        if cap:
                            plain_lines.append(f"[Diagram: {cap}]")
                elif btype == "table":
                    headers = [str(h).strip() for h in (b.get("headers") or []) if str(h).strip()]
                    rows = [[str(c).strip() for c in r] for r in (b.get("rows") or []) if isinstance(r, list)]
                    if headers:
                        clean_blocks.append({"type": "table", "headers": headers, "rows": rows})
                        plain_lines.append(" | ".join(headers))
                else:
                    txt = str(b.get("text") or "").strip()
                    if txt:
                        norm_type = btype if btype in ("heading", "label", "text", "math", "bullet", "note") else "text"
                        clean_blocks.append({"type": norm_type, "text": txt})
                        plain_lines.append(txt)
        finally:
            if hi_img is not None:
                hi_img.close()

        return {
            "page": pno,
            "source": item["source"],
            "document_title": str(parsed.get("document_title") or "").strip(),
            "subject_area": str(parsed.get("subject_area") or "").strip(),
            "blocks": clean_blocks,
            "provider": res["provider"],
            "model": res["model"],
            "raw_text": "\n".join(plain_lines).strip() or item["raw_text"],
        }

    # Execute pages concurrently while ensuring partial resilience if one call ever fails
    tasks = [_transcribe_one(it) for it in work_items]
    results_raw = await asyncio.gather(*tasks, return_exceptions=True)

    notebook_pages: list[dict[str, Any]] = []
    pages_for_chat: list[dict[str, Any]] = []
    used_providers: list[str] = []
    used_models: list[str] = []
    doc_title = ""
    subject_area = ""
    sections_compat: list[dict[str, Any]] = []
    tables_compat: list[dict[str, Any]] = []

    for it, outcome in zip(work_items, results_raw):
        if isinstance(outcome, Exception):
            # If EVERY single page failed (e.g., bad API key or 403), propagate cleanly
            err_msg = str(outcome)
            if all(isinstance(r, Exception) for r in results_raw):
                raise outcome
            notebook_pages.append({
                "page": it["page"],
                "source": it["source"],
                "blocks": [{"type": "note", "text": f"Page {it['page']} could not be transcribed cleanly ({err_msg})."}],
            })
            pages_for_chat.append({"page": it["page"], "source": it["source"], "text": it["raw_text"], "is_vision": False})
            continue

        cand_title = (outcome["document_title"] or "").strip()
        if (
            not doc_title
            and len(cand_title) >= 4
            and not cand_title.isdigit()
            and not re.match(r"^(?:page|pg|p)\.?\s*\d+$", cand_title, re.I)
        ):
            doc_title = cand_title
        if not subject_area and outcome["subject_area"]:
            subject_area = outcome["subject_area"]
        if outcome["provider"] != "pymupdf":
            used_providers.append(outcome["provider"])
            used_models.append(outcome["model"])

        notebook_pages.append({
            "page": outcome["page"],
            "source": outcome["source"],
            "blocks": outcome["blocks"],
        })
        pages_for_chat.append({
            "page": outcome["page"],
            "source": outcome["source"],
            "text": outcome["raw_text"],
            "is_vision": bool(it.get("data_url")),
        })

        # Build compatibility sections for multi-format previews/Excel/PPT fallbacks
        cur_sec: dict[str, Any] = {
            "heading": f"Page {outcome['page']}",
            "explanation": "",
            "key_points": [],
            "formulas": [],
        }
        exp_lines: list[str] = []
        for blk in outcome["blocks"]:
            bt = blk.get("type")
            if bt == "heading":
                cur_sec["heading"] = blk["text"]
            elif bt in ("text", "note"):
                exp_lines.append(blk["text"])
            elif bt == "bullet":
                cur_sec["key_points"].append(blk["text"])
            elif bt == "math":
                cur_sec["formulas"].append(blk["text"])
            elif bt == "table":
                tables_compat.append({"title": cur_sec["heading"], "headers": blk["headers"], "rows": blk["rows"]})
        cur_sec["explanation"] = "\n".join(exp_lines)
        sections_compat.append(cur_sec)

    stem_title = Path(paths[0].name).stem.replace("_", " ").strip() if paths else "Digital Notebook"
    resolved_title = doc_title or stem_title or "Digital Notebook"
    resolved_prov = used_providers[0] if used_providers else primary_prov
    resolved_model = used_models[0] if used_models else ""
    vision_count = sum(1 for it in work_items if it.get("data_url"))

    analysis = {
        "mode": "notebook",
        "paper_style": "clean" if (paper_style or "").strip().lower() == "clean" else "ruled",
        "title": resolved_title,
        "subtitle": f"Transcribed Digital Notebook ({len(notebook_pages)} pages, selectable text & cleaned diagrams)",
        "subject_area": subject_area or "Handwritten Notes",
        "overview": "",
        "notebook_pages": notebook_pages,
        "sections": sections_compat,
        "tables": tables_compat,
        "takeaways": [],
        "extracted_raw_text": "\n\n".join(f"### Page {p['page']}\n{p['text']}" for p in pages_for_chat if p["text"]),
    }
    return {
        "analysis": analysis,
        "provider": resolved_prov,
        "model": resolved_model,
        "pages": pages_for_chat,
        "vision_pages_processed": vision_count,
        "total_source_pages": total_source_pages,
    }
