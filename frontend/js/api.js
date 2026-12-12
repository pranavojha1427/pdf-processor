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

export async function fetchCapabilities(refresh = false) {
  const res = await fetch(`/api/capabilities${refresh ? "?refresh=true" : ""}`);
  if (!res.ok) throw new Error("Failed to check system capabilities.");
  return res.json();
}

export function isCloudRuntime(capabilities) {
  if (!capabilities) return false;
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

export async function postFormForDownload(endpoint, formData, { timeoutMs = 115000 } = {}) {
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), timeoutMs);
  let res;
  try {
    res = await fetch(endpoint, { method: "POST", body: formData, signal: controller.signal });
  } catch (err) {
    if (err?.name === "AbortError") {
      throw new Error("Processing timed out. For large/scanned PDFs on cloud, turn OCR Off or compress/split first.");
    }
    throw err;
  } finally {
    clearTimeout(timer);
  }
  if (!res.ok) {
    let msg = res.status === 413
      ? "File exceeds cloud upload limit (4.5 MB). Compress or split the PDF first, or run locally."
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

export async function postFormJson(endpoint, formData) {
  const res = await fetch(endpoint, { method: "POST", body: formData });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(data.detail || `Request failed (${res.status})`);
  return data;
}

export async function createPreviewSession(file, password = "") {
  const fd = new FormData();
  fd.append("file", file);
  if (password) fd.append("password", password);
  return postFormJson("/api/preview/session", fd);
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

  const statsLines = [];
  if (result.headers.savedPercent !== null) {
    statsLines.push(
      `Compressed from ${formatBytes(Number(result.headers.originalBytes))} to ${formatBytes(Number(result.headers.compressedBytes))} (${result.headers.savedPercent}% saved, engine: ${result.headers.engine})`
    );
  }
  if (result.headers.conformance) statsLines.push(`Archival profile: ${result.headers.conformance}`);
  if (result.headers.engine && result.headers.savedPercent === null) statsLines.push(`Engine: ${result.headers.engine}`);
  if (result.headers.redactionCount !== null) statsLines.push(`Redactions applied permanently: ${result.headers.redactionCount}`);
  if (result.headers.cryptoSigned === "true") statsLines.push(`PKCS#7 cryptographic signature attached (${result.headers.certMode})`);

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
