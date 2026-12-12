import {
  CLOUD_DIRECT_LIMIT,
  consumeStagedFile,
  escapeHtml,
  formatBytes,
  getMaxUploadBytes,
  isCloudRuntime,
  postFormForDownload,
  renderResultBox,
  showToast,
} from "../api.js";
import { renderToolIcon } from "../icons.js";

export function renderPipelineWorkspace(root, tool, capabilities, navigate) {
  let files = [];
  const isCloud = isCloudRuntime(capabilities);
  const maxBytes = getMaxUploadBytes(capabilities);
  const maxMbLabel = Math.round(maxBytes / (1024 * 1024));
  const staged = consumeStagedFile(tool.accept || "");
  if (staged) files.push(staged);

  const optsHtml = (tool.options || [])
    .map((opt) => {
      const id = `opt-${opt.key}`;
      if (opt.type === "select") {
        const choices = opt.choices
          .map((c) => `<option value="${escapeHtml(c.value)}" ${c.value === opt.default ? "selected" : ""}>${escapeHtml(c.label)}</option>`)
          .join("");
        return `
          <div class="form-field">
            <label class="form-label" for="${id}">${escapeHtml(opt.label)}</label>
            <select class="select" id="${id}" data-opt="${opt.key}">${choices}</select>
          </div>
        `;
      }
      if (opt.type === "checkbox") {
        return `
          <label class="checkbox-row">
            <input type="checkbox" id="${id}" data-opt="${opt.key}" ${opt.default ? "checked" : ""} />
            <span>${escapeHtml(opt.label)}</span>
          </label>
        `;
      }
      if (opt.type === "textarea") {
        return `
          <div class="form-field">
            <label class="form-label" for="${id}">${escapeHtml(opt.label)}</label>
            <textarea class="textarea" id="${id}" data-opt="${opt.key}" placeholder="${escapeHtml(opt.placeholder || "")}">${escapeHtml(opt.default || "")}</textarea>
          </div>
        `;
      }
      return `
        <div class="form-field">
          <label class="form-label" for="${id}">${escapeHtml(opt.label)}</label>
          <input class="input" type="${opt.type || "text"}" id="${id}" data-opt="${opt.key}" value="${escapeHtml(opt.default || "")}" placeholder="${escapeHtml(opt.placeholder || "")}" />
        </div>
      `;
    })
    .join("");

  let noticeHtml = "";
  const mo = capabilities?.ms_office || {};
  if (tool.slug === "pdf-to-word") {
    noticeHtml = `<div class="alert-info">Printed PDFs extract as editable paragraphs &amp; tables. Real pen-on-paper handwritten copy pages embed cleanly as images inside <code>.docx</code> &mdash; enable <strong>Clean Notebook / Scan Contrast</strong> below for brighter paper &amp; sharper ink (full human handwriting transcription requires AI Vision, which is currently On Hold).</div>`;
  } else if (tool.slug === "pdf-to-pdfa" && !capabilities?.binaries?.ghostscript?.available) {
    noticeHtml = isCloud
      ? `<div class="alert-info">Built-in ISO PDF/A archival builder is active (flattens annotations &amp; forms, scrubs active scripts, subsets fonts, embeds IEC sRGB ICC OutputIntent &amp; synchronized XMP metadata).</div>`
      : `<div class="alert-info">Built-in ISO PDF/A archival builder is active (sRGB ICC OutputIntent, XMP metadata, font subsetting, flattened forms). Optionally install Ghostscript via <code>scripts/setup-tools.ps1</code> for strict Ghostscript CLI conformance.</div>`;
  } else if (
    ["word-to-pdf", "excel-to-pdf", "ppt-to-pdf"].includes(tool.slug) &&
    !capabilities?.binaries?.libreoffice?.available &&
    !(tool.slug === "word-to-pdf" ? mo.word : tool.slug === "excel-to-pdf" ? mo.excel : mo.powerpoint)
  ) {
    noticeHtml = `<div class="alert-warn">Modern OOXML (<code>.docx</code>, <code>.xlsx</code>, <code>.pptx</code>) converts via built-in Chrome headless. Legacy binary <code>.doc/.xls/.ppt</code> requires Microsoft Office or LibreOffice (see Engine Status).</div>`;
  }

  root.innerHTML = `
    <div class="ws-header">
      <div class="ws-title-row">
        ${renderToolIcon(tool)}
        <div>
          <h1>${escapeHtml(tool.name)}</h1>
          <p class="ws-desc">${escapeHtml(tool.desc)}</p>
        </div>
      </div>
      <a href="#/" class="btn btn-secondary btn-sm">&larr; All Tools</a>
    </div>

    <div class="ws-grid">
      <div class="card">
        <div class="dropzone" id="pl-dropzone">
          <input type="file" id="pl-file-input" ${tool.multiple ? "multiple" : ""} accept="${escapeHtml(tool.accept || "*")}" hidden />
          <svg viewBox="0 0 24 24" width="36" height="36" fill="none" stroke="#2563eb" stroke-width="1.8">
            <path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"/><polyline points="17 8 12 3 7 8"/><line x1="12" y1="3" x2="12" y2="15"/>
          </svg>
          <div class="dropzone-title">Tap or drag &amp; drop ${tool.multiple ? "files" : "a file"} here</div>
          <div class="dropzone-hint">Accepted: ${escapeHtml(tool.accept || "any supported file")} &middot; Up to ${maxMbLabel} MB</div>
        </div>
        <div id="pl-cloud-size-warn"></div>
        <div id="pl-file-queue" class="file-queue"></div>
        <div id="pl-result"></div>
      </div>

      <aside class="card">
        <h3>Options</h3>
        ${noticeHtml}
        <form id="pl-options-form">
          ${optsHtml || `<p style="font-size:13px;color:var(--text-muted);margin-top:0;">Ready to process with default quality settings.</p>`}
          <button type="submit" class="btn btn-primary btn-full" id="pl-run-btn" style="margin-top:10px;">
            Run ${escapeHtml(tool.name)}
          </button>
        </form>
      </aside>
    </div>
  `;

  const dz = root.querySelector("#pl-dropzone");
  const fileInput = root.querySelector("#pl-file-input");
  const cloudSizeWarn = root.querySelector("#pl-cloud-size-warn");
  const queueHost = root.querySelector("#pl-file-queue");
  const resultHost = root.querySelector("#pl-result");
  const form = root.querySelector("#pl-options-form");
  const runBtn = root.querySelector("#pl-run-btn");

  const CLOUD_BATCH_OUTPUTS = {
    "pdf-to-word": { kind: "docx", ext: ".docx" },
    "compress-pdf": { kind: "pdf", ext: "_compressed.pdf" },
    "pdf-to-jpg": { kind: "zip", ext: "_jpg.zip" },
    "pdf-to-png": { kind: "zip", ext: "_png.zip" },
    "pdf-ocr": { kind: "ocr", ext: "_searchable.pdf" },
  };

  function renderQueue() {
    const totalBytes = files.reduce((acc, f) => acc + (f.size || 0), 0);
    const canCloudBatch =
      isCloud &&
      files.length === 1 &&
      files[0].name.toLowerCase().endsWith(".pdf") &&
      CLOUD_BATCH_OUTPUTS[tool.slug] &&
      totalBytes > CLOUD_DIRECT_LIMIT;
    if (totalBytes > maxBytes) {
      cloudSizeWarn.innerHTML = `<div class="alert-warn" style="margin-top:12px;margin-bottom:0;">Total size is ${formatBytes(totalBytes)}, exceeding the ${maxMbLabel} MB per-job limit.</div>`;
    } else if (canCloudBatch) {
      cloudSizeWarn.innerHTML = `<div class="alert-info" style="margin-top:12px;margin-bottom:0;">Large PDF (${formatBytes(totalBytes)}): auto-splits into parallel batches (with secure ${maxMbLabel} MB cloud relay fallback for huge single pages).</div>`;
    } else if (isCloud && totalBytes > CLOUD_DIRECT_LIMIT) {
      cloudSizeWarn.innerHTML = `<div class="alert-info" style="margin-top:12px;margin-bottom:0;">Large file (${formatBytes(totalBytes)}): uses encrypted multipart cloud upload (supports up to ${maxMbLabel} MB).</div>`;
    } else {
      cloudSizeWarn.innerHTML = "";
    }
    if (!files.length) {
      queueHost.innerHTML = "";
      return;
    }
    queueHost.innerHTML = files
      .map(
        (f, i) => `
      <div class="file-row">
        <div class="file-row-meta">
          <div class="file-row-name">${escapeHtml(f.name)}</div>
          <div class="file-row-size">${formatBytes(f.size)}</div>
        </div>
        <button type="button" class="icon-btn" data-remove="${i}" title="Remove">&times;</button>
      </div>`
      )
      .join("");
    queueHost.querySelectorAll("[data-remove]").forEach((btn) =>
      btn.addEventListener("click", () => {
        files.splice(Number(btn.dataset.remove), 1);
        renderQueue();
      })
    );
  }

  function addFiles(list) {
    const incoming = Array.from(list || []);
    if (!incoming.length) return;
    if (tool.multiple) {
      files.push(...incoming);
    } else {
      files = [incoming[0]];
    }
    renderQueue();
  }

  dz.addEventListener("click", () => fileInput.click());
  fileInput.addEventListener("change", (e) => addFiles(e.target.files));
  dz.addEventListener("dragover", (e) => {
    e.preventDefault();
    dz.classList.add("dragover");
  });
  dz.addEventListener("dragleave", () => dz.classList.remove("dragover"));
  dz.addEventListener("drop", (e) => {
    e.preventDefault();
    dz.classList.remove("dragover");
    addFiles(e.dataTransfer.files);
  });

  form.addEventListener("submit", async (e) => {
    e.preventDefault();
    if (!files.length && !tool.optionalFile) {
      showToast("Please select a file first.", "error");
      return;
    }
    const fd = new FormData();
    if (tool.multiple || tool.fieldName === "files") {
      files.forEach((f) => fd.append("files", f));
    } else if (files[0]) {
      fd.append("file", files[0]);
    }

    form.querySelectorAll("[data-opt]").forEach((el) => {
      const k = el.dataset.opt;
      if (el.type === "checkbox") {
        fd.append(k, el.checked ? "true" : "false");
      } else if (el.value !== "") {
        fd.append(k, el.value);
      }
    });

    runBtn.disabled = true;
    const origText = runBtn.textContent;
    const startedAt = Date.now();
    let statusOverride = "";
    runBtn.textContent = "Processing...";
    const tick = setInterval(() => {
      if (statusOverride) {
        runBtn.textContent = statusOverride;
        return;
      }
      const secs = Math.floor((Date.now() - startedAt) / 1000);
      if (secs >= 1) runBtn.textContent = `Processing... ${secs}s`;
    }, 1000);
    resultHost.innerHTML = "";
    try {
      const totalBytes = files.reduce((acc, f) => acc + (f.size || 0), 0);
      if (totalBytes > maxBytes) {
        throw new Error(`Upload exceeds maximum limit of ${maxMbLabel} MB.`);
      }
      const batchSpec = CLOUD_BATCH_OUTPUTS[tool.slug];
      const useCloudBatch =
        isCloud &&
        batchSpec &&
        files.length === 1 &&
        files[0].name.toLowerCase().endsWith(".pdf") &&
        files[0].size > CLOUD_DIRECT_LIMIT;

      const onRelayProgress = (p) => {
        if (p.stage === "upload") {
          statusOverride = `Uploading... ${p.percent}%`;
        } else {
          statusOverride = "Processing...";
        }
        runBtn.textContent = statusOverride;
      };

      let res = null;
      if (tool.slug === "jpg-to-pdf" && isCloud && totalBytes > CLOUD_DIRECT_LIMIT) {
        const allClientSafeImgs = files.every((f) => /\.(jpe?g|png|webp|bmp)$/i.test(f.name));
        if (allClientSafeImgs) {
          statusOverride = "Building PDF in browser...";
          runBtn.textContent = statusOverride;
          const { localImagesToPdf } = await import("../local_pdf.js");
          const pageSize = form.querySelector('[data-opt="page_size"]')?.value || "fit";
          const orientation = form.querySelector('[data-opt="orientation"]')?.value || "auto";
          res = await localImagesToPdf(files, pageSize, orientation);
        }
      }

      if (!res && useCloudBatch) {
        statusOverride = "Splitting large PDF in browser...";
        runBtn.textContent = statusOverride;
        const {
          splitPdfFileIntoBatches,
          mergeDocxBlobs,
          mergePdfBlobs,
          mergeZipBlobs,
          mergeTxtBlobs,
        } = await import("../cloud_batch.js");
        let chunks = null;
        try {
          chunks = await splitPdfFileIntoBatches(files[0]);
        } catch (splitErr) {
          if (splitErr?.message === "NEEDS_BLOB_RELAY") {
            chunks = null;
          } else {
            throw splitErr;
          }
        }

        if (chunks) {
          const outBlobs = [];
          let lastHeaders = {};
          const ocrOutputMode = form.querySelector('[data-opt="output_mode"]')?.value || "pdf";
          for (let ci = 0; ci < chunks.length; ci++) {
            statusOverride = `Processing batch ${ci + 1} / ${chunks.length}...`;
            runBtn.textContent = statusOverride;
            const bfd = new FormData();
            bfd.append("file", chunks[ci]);
            form.querySelectorAll("[data-opt]").forEach((el) => {
              const k = el.dataset.opt;
              if (el.type === "checkbox") {
                bfd.append(k, el.checked ? "true" : "false");
              } else if (el.value !== "") {
                bfd.append(k, el.value);
              }
            });
            const partRes = await postFormForDownload(tool.endpoint, bfd);
            outBlobs.push(partRes.blob);
            lastHeaders = partRes.headers;
          }
          statusOverride = "Stitching final file...";
          runBtn.textContent = statusOverride;
          let finalBlob;
          let outExt = batchSpec.ext;
          if (batchSpec.kind === "docx") {
            finalBlob = await mergeDocxBlobs(outBlobs);
          } else if (batchSpec.kind === "pdf") {
            finalBlob = await mergePdfBlobs(outBlobs);
          } else if (batchSpec.kind === "ocr") {
            if (ocrOutputMode === "txt") {
              finalBlob = await mergeTxtBlobs(outBlobs);
              outExt = "_ocr.txt";
            } else {
              finalBlob = await mergePdfBlobs(outBlobs);
              outExt = "_searchable.pdf";
            }
          } else {
            finalBlob = await mergeZipBlobs(outBlobs);
          }
          const baseStem = files[0].name.replace(/\.[^.]+$/, "");
          res = {
            blob: finalBlob,
            filename: `${baseStem}${outExt}`,
            headers: lastHeaders,
          };
        }
      }

      if (!res) {
        res = await postFormForDownload(tool.endpoint, fd, { onProgress: onRelayProgress });
      }
      renderResultBox(resultHost, res, (slug) => navigate(`#/tool/${slug}`));
      showToast(`${tool.name} completed!`, "success");
    } catch (err) {
      showToast(err.message || "Operation failed.", "error");
    } finally {
      clearInterval(tick);
      runBtn.disabled = false;
      runBtn.textContent = origText;
    }
  });

  renderQueue();
}
