import { escapeHtml, fetchCapabilities } from "./api.js?v=20261213f";
import { findToolBySlug } from "./catalog.js?v=20261213f";
import { renderAiWorkspace } from "./workspaces/ai_workspace.js?v=20261213f";
import { renderDashboard } from "./workspaces/dashboard.js?v=20261213f";
import { renderOrganizeWorkspace } from "./workspaces/organize.js?v=20261213f";
import { renderPipelineWorkspace } from "./workspaces/pipeline.js?v=20261213f";
import { renderScannerWorkspace } from "./workspaces/scanner.js?v=20261213f";
import {
  renderShareLanding,
  renderShareOrRequestSignWorkspace,
  renderSignerPortal,
} from "./workspaces/share_sign.js?v=20261213f";
import { renderStudioWorkspace } from "./workspaces/studio.js?v=20261213f";

const appRoot = document.getElementById("app-root");
const capPill = document.getElementById("btn-capabilities");
const capPillLabel = document.getElementById("cap-pill-label");
const modalBackdrop = document.getElementById("modal-backdrop");
const modalBody = document.getElementById("modal-body");
const modalClose = document.getElementById("modal-close");

let capabilities = null;
let activeCleanup = null;

function navigate(hash) {
  window.location.hash = hash;
}

async function loadCapabilities(refresh = false) {
  try {
    capabilities = await fetchCapabilities(refresh);
    const hasChrome = capabilities.browsers?.headless_pdf;
    const hasWinOcr = capabilities.win_ocr?.available;
    const hasOffice = capabilities.ms_office?.word || capabilities.ms_office?.excel || capabilities.ms_office?.powerpoint;
    const optCount = ["libreoffice", "ghostscript", "tesseract"].filter(
      (k) => capabilities.binaries?.[k]?.available
    ).length;
    capPillLabel.textContent = `Core Ready${hasOffice ? " · MS Office" : ""}${hasChrome ? " · Chrome" : ""}${hasWinOcr ? " · WinOCR" : ""} · ${optCount}/3 Optional`;
  } catch (_) {
    capPillLabel.textContent = "Backend Offline";
  }
}

function openCapabilitiesModal() {
  const b = capabilities?.binaries || {};
  const mo = capabilities?.ms_office || {};
  const hasAnyOffice = Boolean(mo.word || mo.excel || mo.powerpoint);
  const row = (name, ok, detail) => `
    <div class="file-row" style="margin-bottom:8px;">
      <div><strong>${name}</strong><div class="file-row-size">${escapeHtml(detail)}</div></div>
      <span class="badge ${ok ? "badge-free" : "badge-opt"}">${ok ? "Available" : "Not Installed"}</span>
    </div>
  `;

  const rt = capabilities?.runtime || {};
  modalBody.innerHTML = `
    ${row("PyMuPDF + OpenCV + ReportLab + Cryptography", true, "Built-in core PDF, redaction, compression, signing & scanner engines")}
    ${row("ISO PDF/A Archival Builder (Built-in)", true, "sRGB ICC OutputIntent, XMP metadata, font subsetting & flattened forms")}
    ${row("AI Vision & Concept Engine (Groq + Gemini + Ollama)", true, (() => {
      const sk = capabilities?.ai?.server_keys || {};
      const ol = capabilities?.ai?.ollama || {};
      const ready = [
        sk.gemini ? "Gemini server key" : "",
        sk.groq ? "Groq server key" : "",
        ol.available ? `Ollama local (${(ol.models || []).length} models)` : "",
      ].filter(Boolean);
      return ready.length ? `${ready.join(" + ")} ready` : "Add free Groq/Gemini key or run local Ollama";
    })())}
    ${row("Large-File Engine (Up to " + (rt.max_upload_mb || 150) + " MB)", true, rt.blob_relay ? "Browser pdf.js/pdf-lib + Encrypted Private Cloud Relay active" : "Direct server streaming + in-browser pdf.js/pdf-lib")}
    ${row("Microsoft Office COM (Word / Excel / PPT)", hasAnyOffice, hasAnyOffice ? `Exact native Office rendering (${["word", "excel", "powerpoint"].filter((k) => mo[k]).join(", ")})` : "Uses LibreOffice or Chrome HTML fallback")}
    ${row("Headless Chrome / Edge", capabilities?.browsers?.headless_pdf, capabilities?.browsers?.path || "Required for HTML/EPUB/CSV -> PDF")}
    ${row("Windows Built-in OCR", capabilities?.win_ocr?.available, (capabilities?.win_ocr?.languages || []).join(", ") || "Fallback when Tesseract absent")}
    ${row("LibreOffice (Optional)", b.libreoffice?.available, b.libreoffice?.path || "Fallback engine for Office/OpenOffice")}
    ${row("Ghostscript (Optional)", b.ghostscript?.available, b.ghostscript?.path || "Optional CLI validator (Built-in ISO PDF/A active)")}
    ${row("Tesseract OCR (Optional)", b.tesseract?.available, b.tesseract?.path || "Multi-language OCR alternative to Windows OCR")}
    ${
      rt.cloud
        ? ""
        : `<p style="font-size:12.5px;color:var(--text-muted);margin:12px 0 6px;">Optional local helper tools installer (Windows):</p><pre class="code-block">powershell -ExecutionPolicy Bypass -File scripts/setup-tools.ps1</pre>`
    }
    <div style="margin-top:12px;display:flex;justify-content:flex-end;">
      <button type="button" class="btn btn-secondary btn-sm" id="cap-refresh-btn">Re-scan Installed Tools</button>
    </div>
  `;
  modalBody.querySelector("#cap-refresh-btn").addEventListener("click", async () => {
    await loadCapabilities(true);
    openCapabilitiesModal();
  });
  modalBackdrop.classList.remove("hidden");
}

async function renderRoute() {
  if (typeof activeCleanup === "function") {
    try { activeCleanup(); } catch (_) {}
    activeCleanup = null;
  }

  const hash = window.location.hash || "#/";
  if (!capabilities) await loadCapabilities(false);

  if (hash.startsWith("#/tool/")) {
    const slug = hash.slice("#/tool/".length).split("?")[0];
    const tool = findToolBySlug(slug);
    if (!tool || tool.onHold) {
      navigate("#/");
      return;
    }
    if (tool.workspace === "pipeline") {
      activeCleanup = renderPipelineWorkspace(appRoot, tool, capabilities, navigate);
    } else if (tool.workspace === "organize") {
      activeCleanup = renderOrganizeWorkspace(appRoot, tool, capabilities, navigate);
    } else if (tool.workspace === "studio") {
      activeCleanup = renderStudioWorkspace(appRoot, tool, capabilities, navigate);
    } else if (tool.workspace === "scanner") {
      activeCleanup = renderScannerWorkspace(appRoot, tool, capabilities, navigate);
    } else if (tool.workspace === "share_sign") {
      activeCleanup = renderShareOrRequestSignWorkspace(appRoot, tool, capabilities, navigate);
    } else if (tool.workspace === "ai") {
      activeCleanup = renderAiWorkspace(appRoot, tool, capabilities, navigate);
    } else {
      renderDashboard(appRoot, capabilities, navigate);
    }
    return;
  }

  if (hash.startsWith("#/share/")) {
    const token = hash.slice("#/share/".length).split("?")[0];
    await renderShareLanding(appRoot, token);
    return;
  }

  if (hash.startsWith("#/sign-portal/")) {
    const token = hash.slice("#/sign-portal/".length).split("?")[0];
    await renderSignerPortal(appRoot, token);
    return;
  }

  renderDashboard(appRoot, capabilities, navigate);
}

capPill.addEventListener("click", openCapabilitiesModal);
modalClose.addEventListener("click", () => modalBackdrop.classList.add("hidden"));
modalBackdrop.addEventListener("click", (e) => {
  if (e.target === modalBackdrop) modalBackdrop.classList.add("hidden");
});
window.addEventListener("hashchange", renderRoute);

renderRoute();
