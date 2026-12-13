/**
 * Shared API client, toast notifications, and in-memory output handoff store
 * so users can chain processed PDFs directly between tools.
 */

let _stagedFile = null;

export function setStagedFile(file) {
  _stagedFile = file;
}

export function consumeStagedFile(acceptStr = "") {
  if (!_stagedFile) return null;
  if (!acceptStr || acceptStr === "*" || acceptStr === "image/*") {
    const f = _stagedFile;
    _stagedFile = null;
    return f;
  }
  const ext = "." + (_stagedFile.name.split(".").pop() || "").toLowerCase();
  const allowed = acceptStr.split(",").map((s) => s.trim().toLowerCase());
  if (allowed.includes(ext)) {
    const f = _stagedFile;
    _stagedFile = null;
    return f;
  }
  return null;
}

export function formatBytes(bytes) {
  if (!bytes && bytes !== 0) return "";
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(2)} MB`;
}

export function showToast(msg, kind = "info") {
  const host = document.getElementById("toast-container");
  if (!host) return;
  const el = document.createElement("div");
  el.className = `toast ${kind}`;
  el.textContent = msg;
  host.appendChild(el);
  setTimeout(() => el.remove(), 3600);
}

export const CLOUD_DIRECT_LIMIT = 3.5 * 1024 * 1024;
export const MAX_UPLOAD_LIMIT_BYTES = 150 * 1024 * 1024;

let _cachedCaps = null;

export async function fetchCapabilities(refresh = false) {
  const res = await fetch(`/api/capabilities${refresh ? "?refresh=true" : ""}`);
  if (!res.ok) throw new Error("Failed to check system capabilities.");
  _cachedCaps = await res.json();
  return _cachedCaps;
}

export function getMaxUploadBytes(capabilities = _cachedCaps) {
  const mb = capabilities?.runtime?.max_upload_mb;
  return Number.isFinite(mb) && mb > 0 ? mb * 1024 * 1024 : MAX_UPLOAD_LIMIT_BYTES;
}

export function isCloudRuntime(capabilities = _cachedCaps) {
  if (!capabilities) return false;
  if (capabilities.runtime && typeof capabilities.runtime.cloud === "boolean") {
    return capabilities.runtime.cloud;
  }
  const b = capabilities.binaries || {};
  const mo = capabilities.ms_office || {};
  return Boolean(
    !capabilities.browsers?.headless_pdf &&
    !capabilities.win_ocr?.available &&
    !mo.word &&
    !mo.excel &&
    !mo.powerpoint &&
    !b.libreoffice?.available &&
    !b.ghostscript?.available &&
    !b.tesseract?.available
  );
}

function xhrSend({ method, url, headers = {}, body = null, onUploadProgress = null, timeoutMs = 120000 }) {
  return new Promise((resolve, reject) => {
    const xhr = new XMLHttpRequest();
    xhr.open(method, url, true);
    xhr.timeout = timeoutMs;
    for (const [k, v] of Object.entries(headers)) {
      xhr.setRequestHeader(k, v);
    }
    if (xhr.upload && onUploadProgress) {
      xhr.upload.onprogress = (ev) => {
        if (ev.lengthComputable) onUploadProgress(ev.loaded, ev.total);
      };
    }
    xhr.onload = () => {
      if (xhr.status >= 200 && xhr.status < 300) {
        try {
          resolve(xhr.responseText ? JSON.parse(xhr.responseText) : {});
        } catch {
          resolve({});
        }
      } else {
        reject(new Error(`Cloud upload failed (HTTP ${xhr.status}): ${xhr.responseText || xhr.statusText}`));
      }
    };
    xhr.onerror = () => reject(new Error("Network error while uploading large file."));
    xhr.ontimeout = () => reject(new Error("Upload timed out while transferring part."));
    xhr.send(body);
  });
}

export async function uploadFileToBlobRelay(file, onByteProgress = null) {
  const caps = _cachedCaps || (await fetchCapabilities().catch(() => null));
  const maxBytes = getMaxUploadBytes(caps);
  if (file.size > maxBytes) {
    throw new Error(`File exceeds maximum supported size of ${Math.round(maxBytes / (1024 * 1024))} MB.`);
  }

  const tokRes = await fetch("/api/blob/token", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ filename: file.name || "upload.bin", sizeBytes: file.size }),
  });
  const tok = await tokRes.json().catch(() => ({}));
  if (!tokRes.ok) {
    throw new Error(tok.detail || `Could not authorize cloud upload (${tokRes.status}).`);
  }

  const qs = `pathname=${encodeURIComponent(tok.pathname)}`;
  const baseHeaders = {
    authorization: `Bearer ${tok.clientToken}`,
    "x-api-version": tok.apiVersion,
    "x-vercel-blob-access": tok.access || "private",
    "x-content-type": file.type || "application/octet-stream",
  };

  if (file.size <= 12 * 1024 * 1024) {
    const out = await xhrSend({
      method: "PUT",
      url: `${tok.apiUrl}/?${qs}`,
      headers: baseHeaders,
      body: file,
      onUploadProgress: onByteProgress ? (loaded) => onByteProgress(loaded) : null,
      timeoutMs: 180000,
    });
    if (onByteProgress) onByteProgress(file.size);
    return out.url;
  }

  // 8 MB S3/Vercel multipart upload (>5 MB non-final part rule) with concurrency & retry
  const mpu = await xhrSend({
    method: "POST",
    url: `${tok.apiUrl}/mpu?${qs}`,
    headers: { ...baseHeaders, "x-mpu-action": "create" },
  });

  const CHUNK_SIZE = 8 * 1024 * 1024;
  const totalParts = Math.ceil(file.size / CHUNK_SIZE);
  const partLoaded = new Array(totalParts).fill(0);
  const etags = new Array(totalParts);
  const reportBytes = () => {
    if (!onByteProgress) return;
    onByteProgress(partLoaded.reduce((a, b) => a + b, 0));
  };

  let nextIdx = 0;
  async function worker() {
    while (nextIdx < totalParts) {
      const idx = nextIdx++;
      const start = idx * CHUNK_SIZE;
      const end = Math.min(file.size, start + CHUNK_SIZE);
      const slice = file.slice(start, end);
      let attempt = 0;
      while (true) {
        try {
          const partRes = await xhrSend({
            method: "POST",
            url: `${tok.apiUrl}/mpu?${qs}`,
            headers: {
              ...baseHeaders,
              "x-mpu-action": "upload",
              "x-mpu-key": encodeURIComponent(mpu.key),
              "x-mpu-upload-id": mpu.uploadId,
              "x-mpu-part-number": String(idx + 1),
            },
            body: slice,
            onUploadProgress: (loaded) => {
              partLoaded[idx] = loaded;
              reportBytes();
            },
            timeoutMs: 180000,
          });
          partLoaded[idx] = slice.size;
          reportBytes();
          etags[idx] = { partNumber: idx + 1, etag: partRes.etag };
          break;
        } catch (err) {
          attempt++;
          partLoaded[idx] = 0;
          reportBytes();
          if (attempt > 2) throw err;
          await new Promise((r) => setTimeout(r, 800 * attempt));
        }
      }
    }
  }

  await Promise.all(Array.from({ length: Math.min(3, totalParts) }, () => worker()));

  const done = await xhrSend({
    method: "POST",
    url: `${tok.apiUrl}/mpu?${qs}`,
    headers: {
      ...baseHeaders,
      "content-type": "application/json",
      "x-mpu-action": "complete",
      "x-mpu-upload-id": mpu.uploadId,
      "x-mpu-key": encodeURIComponent(mpu.key),
    },
    body: JSON.stringify(etags),
  });
  return done.url;
}

async function prepareFormSubmission(formData, onProgress = null) {
  const caps = _cachedCaps || (await fetchCapabilities().catch(() => null));
  const maxBytes = getMaxUploadBytes(caps);
  const entries = Array.from(formData.entries());
  const fileEntries = entries.filter(([, val]) => val instanceof Blob && val.size > 0);
  const totalBytes = fileEntries.reduce((acc, [, val]) => acc + val.size, 0);

  if (totalBytes > maxBytes) {
    throw new Error(`Upload size (${formatBytes(totalBytes)}) exceeds maximum supported limit of ${Math.round(maxBytes / (1024 * 1024))} MB.`);
  }

  // Verify browser File handles still exist on disk before serializing FormData (prevents opaque ERR_FILE_NOT_FOUND -> "Failed to fetch")
  for (const [, val] of fileEntries) {
    try {
      await val.slice(0, 1).arrayBuffer();
    } catch (_) {
      const label = val.name || "selected file";
      throw new Error(`File "${label}" is no longer readable (it may have been moved, deleted, or expired). Please re-select it and try again.`);
    }
  }

  const useRelay = isCloudRuntime(caps) && caps?.runtime?.blob_relay && totalBytes > CLOUD_DIRECT_LIMIT;
  if (!useRelay) {
    return { body: formData, headers: {}, usedRelay: false };
  }

  const outFd = new FormData();
  const manifest = [];
  let completedBytes = 0;
  let blobIdx = 0;

  for (const [key, val] of entries) {
    if (val instanceof Blob && val.size > 0) {
      const idx = blobIdx++;
      const stub = `__blob_ref_${idx}__`;
      const origName = val.name || `upload_${idx}.bin`;
      const baseDone = completedBytes;
      const url = await uploadFileToBlobRelay(val, (loadedInFile) => {
        if (onProgress) {
          const totalLoaded = Math.min(totalBytes, baseDone + loadedInFile);
          onProgress({
            stage: "upload",
            loaded: totalLoaded,
            total: totalBytes,
            percent: Math.round((totalLoaded / totalBytes) * 100),
          });
        }
      });
      completedBytes += val.size;
      manifest.push({ stub, url, filename: origName });
      outFd.append(key, new File([new Uint8Array(0)], stub, { type: val.type || "application/octet-stream" }));
    } else {
      outFd.append(key, val);
    }
  }

  if (onProgress) onProgress({ stage: "processing", loaded: totalBytes, total: totalBytes, percent: 100 });
  return {
    body: outFd,
    headers: { "X-Blob-Inputs": JSON.stringify(manifest) },
    usedRelay: true,
  };
}

export async function postFormForDownload(endpoint, formData, { timeoutMs = 260000, onProgress = null } = {}) {
  const prep = await prepareFormSubmission(formData, onProgress);
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), timeoutMs);
  let res;
  try {
    res = await fetch(endpoint, {
      method: "POST",
      body: prep.body,
      headers: prep.headers,
      signal: controller.signal,
    });
  } catch (err) {
    if (err?.name === "AbortError") {
      throw new Error("Processing timed out on server. For huge scanned PDFs, try Compress PDF or batch tools first.");
    }
    throw err;
  } finally {
    clearTimeout(timer);
  }
  if (!res.ok) {
    let msg = res.status === 413
      ? "Payload exceeded direct serverless limit (use a multi-page PDF batch or check file size <= 150 MB)."
      : `Request failed (${res.status})`;
    try {
      const err = await res.json();
      if (err.detail) msg = err.detail;
    } catch (_) {}
    throw new Error(msg);
  }
  const blob = await res.blob();
  const cd = res.headers.get("content-disposition") || "";
  let filename = "output.pdf";
  const m = cd.match(/filename\*?=(?:UTF-8'')?["']?([^"';]+)["']?/i);
  if (m && m[1]) filename = decodeURIComponent(m[1]);

  return {
    blob,
    filename,
    headers: {
      originalBytes: res.headers.get("X-Original-Bytes"),
      compressedBytes: res.headers.get("X-Compressed-Bytes"),
      savedPercent: res.headers.get("X-Saved-Percent"),
      engine: res.headers.get("X-Engine"),
      conformance: res.headers.get("X-Conformance"),
      redactionCount: res.headers.get("X-Redaction-Count"),
      cryptoSigned: res.headers.get("X-Crypto-Signed"),
      certMode: res.headers.get("X-Cert-Mode"),
    },
  };
}

export async function postFormJson(endpoint, formData, { timeoutMs = 280000, onProgress = null, extraHeaders = {} } = {}) {
  const prep = await prepareFormSubmission(formData, onProgress);
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), timeoutMs);
  let res;
  try {
    res = await fetch(endpoint, {
      method: "POST",
      body: prep.body,
      headers: { ...prep.headers, ...extraHeaders },
      signal: controller.signal,
    });
  } catch (err) {
    if (err?.name === "AbortError") {
      throw new Error("Request timed out while waiting for the server. Try fewer pages at once.");
    }
    const msg = String(err?.message || "");
    if (msg.toLowerCase().includes("failed to fetch")) {
      throw new Error("Connection interrupted before the server responded. Re-check your selected file or internet connection and try again.");
    }
    throw err;
  } finally {
    clearTimeout(timer);
  }
  const rawText = await res.text();
  let data = null;
  if (rawText && rawText.trim()) {
    try {
      data = JSON.parse(rawText);
    } catch (_) {
      if (!res.ok) {
        throw new Error(`Request failed (${res.status}): ${rawText.slice(0, 180)}`);
      }
      throw new Error("Server returned an incomplete or non-JSON response. Please retry with fewer pages or check your connection.");
    }
  }
  if (!res.ok) throw new Error(data?.detail || `Request failed (${res.status})`);
  if (!data || typeof data !== "object" || Array.isArray(data)) {
    throw new Error("Server returned an empty or unexpected JSON payload.");
  }
  return data;
}

const AI_SETTINGS_STORAGE_KEY = "freepdf_ai_settings_v1";

export function getAiSettings() {
  try {
    const raw = JSON.parse(localStorage.getItem(AI_SETTINGS_STORAGE_KEY) || "{}");
    return {
      provider: raw.provider || "auto",
      groqKey: raw.groqKey || "",
      geminiKey: raw.geminiKey || "",
      ollamaUrl: raw.ollamaUrl || "",
      ollamaModel: raw.ollamaModel || "",
    };
  } catch {
    return { provider: "auto", groqKey: "", geminiKey: "", ollamaUrl: "", ollamaModel: "" };
  }
}

export function saveAiSettings({ provider, groqKey, geminiKey, ollamaUrl, ollamaModel }) {
  const next = {
    provider: provider || "auto",
    groqKey: String(groqKey || "").trim(),
    geminiKey: String(geminiKey || "").trim(),
    ollamaUrl: String(ollamaUrl || "").trim(),
    ollamaModel: String(ollamaModel || "").trim(),
  };
  try {
    localStorage.setItem(AI_SETTINGS_STORAGE_KEY, JSON.stringify(next));
  } catch {}
  return next;
}

export async function postAiAnalyze(formData, { onProgress = null, groqKey = "", geminiKey = "", ollamaUrl = "", ollamaModel = "" } = {}) {
  const settings = getAiSettings();
  const gk = String(groqKey || settings.groqKey || "").trim();
  const mk = String(geminiKey || settings.geminiKey || "").trim();
  const ou = String(ollamaUrl || settings.ollamaUrl || "").trim();
  const om = String(ollamaModel || settings.ollamaModel || "").trim();
  const extraHeaders = {};
  if (gk) extraHeaders["X-Groq-Key"] = gk;
  if (mk) extraHeaders["X-Gemini-Key"] = mk;
  if (ou) extraHeaders["X-Ollama-Url"] = ou;
  if (om) extraHeaders["X-Ollama-Model"] = om;
  return postFormJson("/api/ai/analyze", formData, { onProgress, extraHeaders });
}

export async function postAiExport({ analysis, format, filenameStem, paperStyle = null }) {
  const compactAnalysis = analysis && typeof analysis === "object" ? { ...analysis } : analysis;
  if (compactAnalysis && (compactAnalysis.notebook_pages?.length || compactAnalysis.sections?.length)) {
    delete compactAnalysis.extracted_raw_text;
  }
  const payload = { analysis: compactAnalysis, format, filename_stem: filenameStem };
  if (paperStyle) payload.paper_style = paperStyle;
  const res = await fetch("/api/ai/export", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
  if (!res.ok) {
    const err = await res.json().catch(() => ({}));
    throw new Error(err.detail || `Export failed (${res.status})`);
  }
  const blob = await res.blob();
  const cd = res.headers.get("content-disposition") || "";
  let filename = `ai_export.${format === "pdfa" ? "pdf" : format}`;
  const m = cd.match(/filename\*?=(?:UTF-8'')?["']?([^"';]+)["']?/i);
  if (m && m[1]) filename = decodeURIComponent(m[1]);
  return {
    blob,
    filename,
    headers: {
      engine: res.headers.get("X-Engine"),
      conformance: res.headers.get("X-Conformance"),
    },
  };
}

export async function createPreviewSession(file, password = "") {
  const caps = _cachedCaps || (await fetchCapabilities().catch(() => null));
  const maxBytes = getMaxUploadBytes(caps);
  if (file.size > maxBytes) {
    throw new Error(`File exceeds maximum supported size of ${Math.round(maxBytes / (1024 * 1024))} MB.`);
  }
  if (isCloudRuntime(caps) && file.size > CLOUD_DIRECT_LIMIT) {
    const { loadLocalPdfSession } = await import("./local_pdf.js");
    return loadLocalPdfSession(file, password);
  }
  const fd = new FormData();
  fd.append("file", file);
  if (password) fd.append("password", password);
  try {
    return await postFormJson("/api/preview/session", fd);
  } catch (err) {
    if ((err?.message || "").includes("413") || (err?.message || "").toLowerCase().includes("limit")) {
      const { loadLocalPdfSession } = await import("./local_pdf.js");
      return loadLocalPdfSession(file, password);
    }
    throw err;
  }
}

export async function resolvePreviewPageUrl(sessionId, pageNumber, dpi = 120) {
  if (String(sessionId || "").startsWith("local_")) {
    const { renderLocalPageUrl } = await import("./local_pdf.js");
    return renderLocalPageUrl(sessionId, pageNumber, dpi);
  }
  return `/api/preview/${sessionId}/page/${pageNumber}?dpi=${dpi}`;
}

export async function inspectPreviewPage(sessionId, pageNumber) {
  if (String(sessionId || "").startsWith("local_")) {
    const { inspectLocalPage } = await import("./local_pdf.js");
    return inspectLocalPage(sessionId, pageNumber);
  }
  const res = await fetch(`/api/preview/${sessionId}/inspect/${pageNumber}`);
  return res.ok ? res.json() : null;
}

export async function searchPreviewSession(sessionId, query) {
  if (String(sessionId || "").startsWith("local_")) {
    const { searchLocalSession } = await import("./local_pdf.js");
    return { query, hits: await searchLocalSession(sessionId, query) };
  }
  const res = await fetch(`/api/preview/${sessionId}/search?q=${encodeURIComponent(query)}`);
  return res.json();
}

export async function resolveRawPreviewPdfUrl(sessionId) {
  if (String(sessionId || "").startsWith("local_")) {
    const { getLocalRawPdfUrl } = await import("./local_pdf.js");
    return getLocalRawPdfUrl(sessionId);
  }
  return `/api/preview/${sessionId}/pdf`;
}

export function triggerBlobDownload(blob, filename) {
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = filename;
  document.body.appendChild(a);
  a.click();
  a.remove();
  setTimeout(() => URL.revokeObjectURL(url), 10000);
}

export function renderResultBox(container, result, onHandoffTool) {
  const file = new File([result.blob], result.filename, { type: result.blob.type || "application/octet-stream" });
  const isPdf = result.filename.toLowerCase().endsWith(".pdf");

  const headers = result.headers || {};
  const statsLines = [];
  if (headers.savedPercent != null) {
    statsLines.push(
      `Compressed from ${formatBytes(Number(headers.originalBytes))} to ${formatBytes(Number(headers.compressedBytes))} (${headers.savedPercent}% saved, engine: ${headers.engine})`
    );
  }
  if (headers.conformance) statsLines.push(`Archival profile: ${headers.conformance}`);
  if (headers.engine && headers.savedPercent == null) statsLines.push(`Engine: ${headers.engine}`);
  if (headers.redactionCount != null) statsLines.push(`Redactions applied permanently: ${headers.redactionCount}`);
  if (headers.cryptoSigned === "true") statsLines.push(`PKCS#7 cryptographic signature attached (${headers.certMode})`);

  container.innerHTML = `
    <div class="result-card">
      <div><strong>Ready:</strong> ${escapeHtml(result.filename)} (${formatBytes(result.blob.size)})</div>
      ${statsLines.length ? `<div class="result-stats">${statsLines.map(escapeHtml).join(" · ")}</div>` : ""}
      <div class="result-actions">
        <button type="button" class="btn btn-primary btn-sm" id="res-dl-btn">Download ${escapeHtml(result.filename)}</button>
        ${isPdf ? `
          <button type="button" class="btn btn-secondary btn-sm" data-handoff="compress-pdf">Compress</button>
          <button type="button" class="btn btn-secondary btn-sm" data-handoff="protect-pdf">Protect</button>
          <button type="button" class="btn btn-secondary btn-sm" data-handoff="sign-pdf">Sign</button>
          <button type="button" class="btn btn-secondary btn-sm" data-handoff="organize-pdf">Organize</button>
        ` : ""}
      </div>
    </div>
  `;
  container.querySelector("#res-dl-btn").addEventListener("click", () => triggerBlobDownload(result.blob, result.filename));
  container.querySelectorAll("[data-handoff]").forEach((btn) => {
    btn.addEventListener("click", () => {
      setStagedFile(file);
      onHandoffTool(btn.dataset.handoff);
    });
  });
}

export function escapeHtml(str) {
  return String(str ?? "")
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;");
}
