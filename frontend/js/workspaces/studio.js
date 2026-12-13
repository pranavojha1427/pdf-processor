import {
  CLOUD_DIRECT_LIMIT,
  consumeStagedFile,
  createPreviewSession,
  escapeHtml,
  formatBytes,
  getMaxUploadBytes,
  inspectPreviewPage,
  isCloudRuntime,
  postFormForDownload,
  renderResultBox,
  resolvePreviewPageUrl,
  resolveRawPreviewPdfUrl,
  searchPreviewSession,
  showToast,
  triggerBlobDownload,
} from "../api.js?v=20261213f";
import { renderToolIcon } from "../icons.js?v=20261213f";

const PII_REGEX_PRESETS = {
  email: "[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\\.[A-Za-z]{2,}",
  phone: "(?:\\+?\\d{1,3}[\\s.-]?)?(?:\\(\\d{3}\\)|\\d{3})[\\s.-]?\\d{3}[\\s.-]?\\d{4}",
  ssn: "\\b\\d{3}-\\d{2}-\\d{4}\\b",
};

export function renderStudioWorkspace(root, tool, capabilities, navigate) {
  const mode = tool.mode || "reader";
  const isCloud = isCloudRuntime(capabilities);
  const maxBytes = getMaxUploadBytes(capabilities);
  const maxMbLabel = Math.round(maxBytes / (1024 * 1024));
  let studioThumbObserver = null;

  const state = {
    file: null,
    session: null,
    currentPage: 1,
    zoomPct: 100,
    pageDetails: {}, // cache of /inspect/{pno}
    searchHits: [],
    // Mode-specific collections
    subTool: mode === "edit" ? "text" : mode === "annotate" ? "highlight" : mode === "redact" ? "box" : "default",
    color: mode === "annotate" ? "#eab308" : "#0f172a",
    fontSize: 12,
    ops: [],       // edit items
    annots: [],    // annotation items
    redactBoxes: [],
    cropNorm: [0.05, 0.05, 0.95, 0.95],
    formValues: {},
    flatFormEntries: [],
    signDataUrl: "",
    signPlacements: [],
    imageDataUrl: "",
    dragState: null,
  };

  root.innerHTML = `
    <div class="ws-header">
      <div class="ws-title-row">
        ${renderToolIcon(tool)}
        <div>
          <h1>${escapeHtml(tool.name)}</h1>
          <p class="ws-desc">${escapeHtml(tool.desc)}</p>
        </div>
      </div>
      <div style="display:flex;gap:8px;align-items:center;">
        <label class="btn btn-secondary btn-sm">
          <input type="file" id="st-file-input" accept=".pdf" hidden />
          Load PDF
        </label>
        <a href="#/" class="btn btn-secondary btn-sm">&larr; All Tools</a>
      </div>
    </div>

    <div id="st-dropzone" class="dropzone">
      <div class="dropzone-title">Drop a PDF here to open ${escapeHtml(tool.name)}</div>
      <div class="dropzone-hint">High-DPI interactive page workspace running in-browser &middot; Up to ${maxMbLabel} MB</div>
    </div>

    <div id="st-studio-shell" class="studio-shell hidden">
      <aside class="card" style="padding:10px;">
        <div style="font-size:12px;font-weight:700;margin-bottom:8px;color:var(--text-muted);">PAGES</div>
        <div id="st-thumbs" class="studio-thumbs"></div>
      </aside>

      <section class="studio-stage" id="st-stage">
        <div class="studio-pager">
          <button type="button" class="icon-btn" id="st-prev-pg">&larr;</button>
          <span id="st-pg-indicator">Page 1 / 1</span>
          <button type="button" class="icon-btn" id="st-next-pg">&rarr;</button>
          <span style="color:var(--border-strong);">|</span>
          <button type="button" class="icon-btn" id="st-zoom-out">-</button>
          <span id="st-zoom-label">100%</span>
          <button type="button" class="icon-btn" id="st-zoom-in">+</button>
        </div>

        <div class="page-canvas-wrap" id="st-canvas-wrap">
          <img id="st-page-img" class="base-page" alt="PDF Page" />
          <svg id="st-overlay-svg" class="overlay-svg" viewBox="0 0 1000 1000" preserveAspectRatio="none"></svg>
          <div id="st-form-layer" class="form-overlay-layer"></div>
        </div>

        <div id="st-result" style="width:100%;max-width:720px;"></div>
      </section>

      <aside class="card" id="st-sidebar"></aside>
    </div>
  `;

  const dropzone = root.querySelector("#st-dropzone");
  const fileInput = root.querySelector("#st-file-input");
  const shell = root.querySelector("#st-studio-shell");
  const thumbs = root.querySelector("#st-thumbs");
  const pageImg = root.querySelector("#st-page-img");
  const overlaySvg = root.querySelector("#st-overlay-svg");
  const formLayer = root.querySelector("#st-form-layer");
  const canvasWrap = root.querySelector("#st-canvas-wrap");
  const sidebar = root.querySelector("#st-sidebar");
  const pgIndicator = root.querySelector("#st-pg-indicator");
  const zoomLabel = root.querySelector("#st-zoom-label");
  const resultHost = root.querySelector("#st-result");

  async function runStudioSave(btn, idleLabel, successMsg, endpoint, buildFormData) {
    if (!state.file || !btn) return;
    btn.disabled = true;
    btn.textContent = "Preparing...";
    try {
      const fd = buildFormData();
      const res = await postFormForDownload(endpoint, fd, {
        onProgress: (p) => {
          btn.textContent = p.stage === "upload" ? `Uploading... ${p.percent}%` : "Processing...";
        },
      });
      renderResultBox(resultHost, res, (s) => navigate(`#/tool/${s}`));
      showToast(successMsg, "success");
    } catch (err) {
      showToast(err.message || "Operation failed.", "error");
    } finally {
      btn.disabled = false;
      btn.textContent = idleLabel;
    }
  }

  async function loadPdf(file) {
    if (!file) return;
    if (file.size > maxBytes) {
      showToast(`File (${formatBytes(file.size)}) exceeds maximum supported limit of ${maxMbLabel} MB.`, "error");
      return;
    }
    try {
      if (state.session?.isLocal) {
        const { releaseLocalPdfSession } = await import("../local_pdf.js");
        releaseLocalPdfSession(state.session.session_id);
      }
      pgIndicator.textContent = "Loading PDF...";
      let pw = "";
      let session;
      try {
        session = await createPreviewSession(file);
      } catch (err) {
        if ((err.message || "").toLowerCase().includes("password")) {
          pw = window.prompt("This PDF is password-protected. Enter password:") || "";
          if (!pw) return;
          session = await createPreviewSession(file, pw);
        } else {
          throw err;
        }
      }
      state.file = file;
      state.session = session;
      state.currentPage = 1;
      state.pageDetails = {};
      state.searchHits = [];
      state.ops = [];
      state.annots = [];
      state.redactBoxes = [];
      state.signPlacements = [];
      state.flatFormEntries = [];
      state.formValues = {};
      resultHost.innerHTML = "";

      dropzone.classList.add("hidden");
      shell.classList.remove("hidden");
      renderThumbs();
      renderSidebar();
      await loadActivePage();
    } catch (err) {
      showToast(err.message || "Failed to load PDF.", "error");
    }
  }

  function renderThumbs() {
    if (!state.session) return;
    if (studioThumbObserver) {
      studioThumbObserver.disconnect();
      studioThumbObserver = null;
    }
    const isLocal = Boolean(state.session.isLocal);
    thumbs.innerHTML = state.session.pages
      .map(
        (p) => `
      <div class="studio-thumb-item ${p.page_number === state.currentPage ? "active" : ""}" data-pno="${p.page_number}">
        ${
          isLocal
            ? `<img class="st-lazy-thumb" data-thumb-pno="${p.page_number}" alt="Page ${p.page_number}" style="min-height:76px;background:rgba(148,163,184,0.12);" />`
            : `<img src="/api/preview/${state.session.session_id}/page/${p.page_number}?dpi=64" alt="Page ${p.page_number}" />`
        }
        <div style="margin-top:4px;">Page ${p.page_number}</div>
      </div>`
      )
      .join("");
    thumbs.querySelectorAll("[data-pno]").forEach((el) =>
      el.addEventListener("click", () => goToPage(Number(el.dataset.pno)))
    );
    if (isLocal) {
      const sid = state.session.session_id;
      const imgs = thumbs.querySelectorAll("img[data-thumb-pno]");
      const loadThumb = async (imgEl) => {
        const pno = Number(imgEl.dataset.thumbPno);
        try {
          const url = await resolvePreviewPageUrl(sid, pno, 64);
          if (imgEl.isConnected) imgEl.src = url;
        } catch {}
      };
      if ("IntersectionObserver" in window) {
        studioThumbObserver = new IntersectionObserver(
          (entries) => {
            for (const entry of entries) {
              if (entry.isIntersecting) {
                studioThumbObserver?.unobserve(entry.target);
                loadThumb(entry.target);
              }
            }
          },
          { root: thumbs, rootMargin: "180px" }
        );
        imgs.forEach((im) => studioThumbObserver.observe(im));
      } else {
        imgs.forEach((im) => loadThumb(im));
      }
    }
  }

  async function goToPage(pno) {
    if (!state.session) return;
    state.currentPage = Math.max(1, Math.min(state.session.page_count, pno));
    renderThumbs();
    await loadActivePage();
  }

  async function ensurePageDetails(pno) {
    if (!state.session) return null;
    if (!state.pageDetails[pno]) {
      const info = await inspectPreviewPage(state.session.session_id, pno);
      if (info) state.pageDetails[pno] = info;
    }
    return state.pageDetails[pno];
  }

  async function loadActivePage() {
    if (!state.session) return;
    const pno = state.currentPage;
    pgIndicator.textContent = `Page ${pno} / ${state.session.page_count}`;
    zoomLabel.textContent = `${state.zoomPct}%`;

    const baseWidth = Math.round(680 * (state.zoomPct / 100));
    canvasWrap.style.width = `${baseWidth}px`;
    try {
      pageImg.src = await resolvePreviewPageUrl(state.session.session_id, pno, 150);
    } catch (err) {
      showToast(err.message || "Could not render page preview.", "error");
    }

    if (["edit", "redact", "forms"].includes(mode)) {
      await ensurePageDetails(pno);
    }
    renderOverlays();
    if (mode === "forms") renderSidebar();
  }

  function renderOverlays() {
    const pno = state.currentPage;
    const svgParts = [];

    // Search hits (Reader)
    for (const hit of state.searchHits) {
      if (hit.page_number === pno) {
        for (const [x0, y0, x1, y1] of hit.rects_norm) {
          svgParts.push(
            `<rect x="${x0 * 1000}" y="${y0 * 1000}" width="${(x1 - x0) * 1000}" height="${(y1 - y0) * 1000}" fill="rgba(250, 204, 21, 0.45)" stroke="#ca8a04" stroke-width="2" />`
          );
        }
      }
    }

    // Visual Edits
    if (mode === "edit") {
      const details = state.pageDetails[pno];
      if (state.subTool === "replace_text" && details) {
        for (const line of details.lines) {
          const [x0, y0, x1, y1] = line.bbox_norm;
          svgParts.push(
            `<rect x="${x0 * 1000}" y="${y0 * 1000}" width="${(x1 - x0) * 1000}" height="${(y1 - y0) * 1000}" fill="rgba(37,99,235,0.06)" stroke="#93c5fd" stroke-width="1.2" class="hover-line" data-line-text="${escapeHtml(line.text)}" data-bbox="${line.bbox_norm.join(",")}" style="cursor:pointer;" />`
          );
        }
      }
      for (const op of state.ops.filter((o) => o.page_number === pno)) {
        if (op.type === "line") {
          const [x0, y0, x1, y1] = op.points_norm;
          svgParts.push(`<line x1="${x0 * 1000}" y1="${y0 * 1000}" x2="${x1 * 1000}" y2="${y1 * 1000}" stroke="${op.color}" stroke-width="4" />`);
        } else {
          const [x0, y0, x1, y1] = op.bbox_norm;
          const x = Math.min(x0, x1) * 1000;
          const y = Math.min(y0, y1) * 1000;
          const w = Math.abs(x1 - x0) * 1000;
          const h = Math.abs(y1 - y0) * 1000;
          if (op.type === "circle") {
            svgParts.push(`<ellipse cx="${x + w / 2}" cy="${y + h / 2}" rx="${w / 2}" ry="${h / 2}" fill="none" stroke="${op.color}" stroke-width="3" />`);
          } else if (op.type === "image" && op.data_url) {
            svgParts.push(`<image href="${op.data_url}" x="${x}" y="${y}" width="${w}" height="${h}" preserveAspectRatio="none" />`);
          } else {
            svgParts.push(`<rect x="${x}" y="${y}" width="${w}" height="${h}" fill="${op.type === "replace_text" ? "rgba(255,255,255,0.9)" : "rgba(37,99,235,0.08)"}" stroke="${op.color}" stroke-width="2" />`);
            if (op.text) {
              svgParts.push(`<text x="${x + 6}" y="${y + 22}" font-size="20" fill="${op.color}">${escapeHtml(op.text.slice(0, 42))}</text>`);
            }
          }
        }
      }
    }

    // Annotations
    if (mode === "annotate") {
      for (const a of state.annots.filter((x) => x.page_number === pno)) {
        if (a.type === "ink") {
          for (const st of a.strokes_norm) {
            const d = st.map((pt, i) => `${i === 0 ? "M" : "L"}${pt[0] * 1000} ${pt[1] * 1000}`).join(" ");
            svgParts.push(`<path d="${d}" fill="none" stroke="${a.color}" stroke-width="4" stroke-linecap="round" stroke-linejoin="round" />`);
          }
        } else if (a.type === "note") {
          const [x, y] = a.point_norm;
          svgParts.push(`<rect x="${x * 1000 - 12}" y="${y * 1000 - 12}" width="24" height="24" rx="4" fill="${a.color}" stroke="#0f172a" stroke-width="2" />`);
        } else {
          const [x0, y0, x1, y1] = a.bbox_norm;
          const x = Math.min(x0, x1) * 1000;
          const y = Math.min(y0, y1) * 1000;
          const w = Math.abs(x1 - x0) * 1000;
          const h = Math.abs(y1 - y0) * 1000;
          if (a.type === "circle") {
            svgParts.push(`<ellipse cx="${x + w / 2}" cy="${y + h / 2}" rx="${w / 2}" ry="${h / 2}" fill="none" stroke="${a.color}" stroke-width="3" />`);
          } else {
            const fill = a.type === "highlight" ? a.color : "none";
            const fop = a.type === "highlight" ? "0.35" : "0";
            svgParts.push(`<rect x="${x}" y="${y}" width="${w}" height="${h}" fill="${fill}" fill-opacity="${fop}" stroke="${a.color}" stroke-width="2" />`);
          }
        }
      }
    }

    // Crop Box
    if (mode === "crop") {
      const [x0, y0, x1, y1] = state.cropNorm;
      const x = Math.min(x0, x1) * 1000;
      const y = Math.min(y0, y1) * 1000;
      const w = Math.abs(x1 - x0) * 1000;
      const h = Math.abs(y1 - y0) * 1000;
      svgParts.push(
        `<rect x="${x}" y="${y}" width="${w}" height="${h}" fill="rgba(13,148,136,0.12)" stroke="#0d9488" stroke-width="3" stroke-dasharray="10 6" />`
      );
    }

    // Redactions
    if (mode === "redact") {
      const details = state.pageDetails[pno];
      if (state.subTool === "click_text" && details) {
        for (const line of details.lines) {
          const [x0, y0, x1, y1] = line.bbox_norm;
          svgParts.push(
            `<rect x="${x0 * 1000}" y="${y0 * 1000}" width="${(x1 - x0) * 1000}" height="${(y1 - y0) * 1000}" fill="rgba(220,38,38,0.08)" stroke="#fca5a5" stroke-width="1.2" data-redact-line="${line.bbox_norm.join(",")}" style="cursor:pointer;" />`
          );
        }
      }
      for (const r of state.redactBoxes.filter((b) => b.page_number === pno)) {
        const [x0, y0, x1, y1] = r.bbox_norm;
        svgParts.push(
          `<rect x="${Math.min(x0, x1) * 1000}" y="${Math.min(y0, y1) * 1000}" width="${Math.abs(x1 - x0) * 1000}" height="${Math.abs(y1 - y0) * 1000}" fill="rgba(0,0,0,0.78)" stroke="#ef4444" stroke-width="2" />`
        );
      }
    }

    // Sign placements
    if (mode === "sign") {
      for (const sp of state.signPlacements.filter((s) => s.page_number === pno)) {
        const [x0, y0, x1, y1] = sp.bbox_norm;
        const x = Math.min(x0, x1) * 1000;
        const y = Math.min(y0, y1) * 1000;
        const w = Math.abs(x1 - x0) * 1000;
        const h = Math.abs(y1 - y0) * 1000;
        svgParts.push(
          `<rect x="${x}" y="${y}" width="${w}" height="${h}" fill="rgba(219,39,119,0.08)" stroke="#db2777" stroke-width="2" />` +
          `<image href="${sp.data_url}" x="${x}" y="${y}" width="${w}" height="${h}" preserveAspectRatio="xMidYMid meet" />`
        );
      }
    }

    // Flat Form Entries preview
    if (mode === "forms") {
      for (const fe of state.flatFormEntries.filter((f) => f.page_number === pno)) {
        const [x0, y0, x1, y1] = fe.bbox_norm;
        svgParts.push(
          `<rect x="${x0 * 1000}" y="${y0 * 1000}" width="${(x1 - x0) * 1000}" height="${(y1 - y0) * 1000}" fill="rgba(13,148,136,0.12)" stroke="#0d9488" stroke-width="1.5" />` +
          `<text x="${x0 * 1000 + 4}" y="${y0 * 1000 + 18}" font-size="18" fill="#0f172a">${escapeHtml(fe.is_check ? "✓" : fe.text)}</text>`
        );
      }
    }

    // Active drag preview rectangle
    if (state.dragState && state.dragState.cur) {
      const { start, cur, kind } = state.dragState;
      if (kind === "ink" && state.dragState.points?.length > 1) {
        const d = state.dragState.points.map((pt, i) => `${i === 0 ? "M" : "L"}${pt[0] * 1000} ${pt[1] * 1000}`).join(" ");
        svgParts.push(`<path d="${d}" fill="none" stroke="${state.color}" stroke-width="4" />`);
      } else {
        const x = Math.min(start[0], cur[0]) * 1000;
        const y = Math.min(start[1], cur[1]) * 1000;
        const w = Math.abs(cur[0] - start[0]) * 1000;
        const h = Math.abs(cur[1] - start[1]) * 1000;
        svgParts.push(`<rect x="${x}" y="${y}" width="${w}" height="${h}" fill="rgba(37,99,235,0.18)" stroke="#2563eb" stroke-width="2" stroke-dasharray="6 4" />`);
      }
    }

    overlaySvg.innerHTML = svgParts.join("");

    // Bind click-to-replace-text & click-to-redact lines
    overlaySvg.querySelectorAll("[data-line-text]").forEach((el) => {
      el.addEventListener("click", (e) => {
        e.stopPropagation();
        const oldTxt = el.dataset.lineText;
        const bbox = el.dataset.bbox.split(",").map(Number);
        const replacement = window.prompt("Replace selected text with:", oldTxt);
        if (replacement !== null) {
          state.ops.push({
            page_number: pno,
            type: "replace_text",
            bbox_norm: bbox,
            text: replacement,
            color: state.color,
            bg_color: "#ffffff",
            font_size: state.fontSize,
          });
          renderOverlays();
        }
      });
    });

    overlaySvg.querySelectorAll("[data-redact-line]").forEach((el) => {
      el.addEventListener("click", (e) => {
        e.stopPropagation();
        const bbox = el.dataset.redactLine.split(",").map(Number);
        state.redactBoxes.push({ page_number: pno, bbox_norm: bbox });
        renderOverlays();
        renderSidebar();
      });
    });

    // Interactive AcroForm widgets on page
    formLayer.innerHTML = "";
    if (mode === "forms") {
      const details = state.pageDetails[pno];
      for (const w of details?.widgets || []) {
        const [x0, y0, x1, y1] = w.bbox_norm;
        const curVal = state.formValues[w.field_name] !== undefined ? state.formValues[w.field_name] : (w.value ?? "");
        const style = `left:${x0 * 100}%;top:${y0 * 100}%;width:${Math.max(2, (x1 - x0) * 100)}%;height:${Math.max(2, (y1 - y0) * 100)}%;`;
        if (w.field_type === "CheckBox") {
          const inp = document.createElement("input");
          inp.type = "checkbox";
          inp.className = "form-widget-input";
          inp.style.cssText = style;
          inp.checked = Boolean(curVal && curVal !== "Off");
          inp.addEventListener("change", () => {
            state.formValues[w.field_name] = inp.checked;
            renderSidebar();
          });
          formLayer.appendChild(inp);
        } else {
          const inp = document.createElement("input");
          inp.type = "text";
          inp.className = "form-widget-input";
          inp.style.cssText = style;
          inp.value = String(curVal);
          inp.addEventListener("input", () => {
            state.formValues[w.field_name] = inp.value;
          });
          formLayer.appendChild(inp);
        }
      }
    }
  }

  function normPointFromEvent(e) {
    const r = overlaySvg.getBoundingClientRect();
    return [
      Math.max(0, Math.min(1, (e.clientX - r.left) / r.width)),
      Math.max(0, Math.min(1, (e.clientY - r.top) / r.height)),
    ];
  }

  overlaySvg.addEventListener("pointerdown", (e) => {
    if (!state.session || mode === "reader") return;
    if (e.target.closest("[data-line-text],[data-redact-line]")) return;
    const pt = normPointFromEvent(e);
    if (mode === "annotate" && state.subTool === "note") {
      const noteTxt = window.prompt("Sticky note text:", "Review this section");
      if (noteTxt !== null) {
        state.annots.push({ page_number: state.currentPage, type: "note", point_norm: pt, text: noteTxt, color: state.color });
        renderOverlays();
      }
      return;
    }
    if (mode === "forms") {
      const text = window.prompt("Place text on form (leave '✓' for checkmark):", "✓");
      if (text !== null) {
        state.flatFormEntries.push({
          page_number: state.currentPage,
          bbox_norm: [pt[0], pt[1], Math.min(1, pt[0] + 0.22), Math.min(1, pt[1] + 0.04)],
          text,
          is_check: text.trim() === "✓",
        });
        renderOverlays();
      }
      return;
    }
    if (mode === "sign" && !state.signDataUrl) {
      showToast("Create or upload a signature on the right panel first.", "error");
      return;
    }
    overlaySvg.setPointerCapture(e.pointerId);
    state.dragState = {
      start: pt,
      cur: pt,
      kind: mode === "annotate" && state.subTool === "ink" ? "ink" : "box",
      points: [pt],
    };
  });

  overlaySvg.addEventListener("pointermove", (e) => {
    if (!state.dragState) return;
    const pt = normPointFromEvent(e);
    state.dragState.cur = pt;
    if (state.dragState.kind === "ink") {
      state.dragState.points.push(pt);
    }
    renderOverlays();
  });

  overlaySvg.addEventListener("pointerup", () => {
    if (!state.dragState) return;
    const { start, cur, kind, points } = state.dragState;
    state.dragState = null;
    const pno = state.currentPage;

    if (kind === "ink") {
      if (points.length >= 2) {
        state.annots.push({ page_number: pno, type: "ink", strokes_norm: [points], color: state.color, stroke_width: 2.5 });
      }
      renderOverlays();
      return;
    }

    let x0 = Math.min(start[0], cur[0]);
    let y0 = Math.min(start[1], cur[1]);
    let x1 = Math.max(start[0], cur[0]);
    let y1 = Math.max(start[1], cur[1]);
    // Support single-click default box sizes
    if (x1 - x0 < 0.02 && y1 - y0 < 0.02) {
      x1 = Math.min(0.98, x0 + 0.22);
      y1 = Math.min(0.98, y0 + 0.06);
    }
    const bbox = [x0, y0, x1, y1];

    if (mode === "edit") {
      if (state.subTool === "text" || state.subTool === "replace_text") {
        const txt = window.prompt("Enter text:", "New Text");
        if (txt !== null) {
          state.ops.push({
            page_number: pno,
            type: state.subTool,
            bbox_norm: bbox,
            text: txt,
            color: state.color,
            bg_color: state.subTool === "replace_text" ? "#ffffff" : null,
            font_size: state.fontSize,
          });
        }
      } else if (state.subTool === "image") {
        if (!state.imageDataUrl) {
          showToast("Choose an image file in the right panel first.", "error");
        } else {
          state.ops.push({ page_number: pno, type: "image", bbox_norm: bbox, data_url: state.imageDataUrl });
        }
      } else if (state.subTool === "line") {
        state.ops.push({ page_number: pno, type: "line", points_norm: [start[0], start[1], cur[0], cur[1]], color: state.color });
      } else {
        state.ops.push({ page_number: pno, type: state.subTool, bbox_norm: bbox, color: state.color });
      }
    } else if (mode === "annotate") {
      if (state.subTool === "freetext") {
        const txt = window.prompt("Callout text:", "Note");
        if (txt !== null) state.annots.push({ page_number: pno, type: "freetext", bbox_norm: bbox, text: txt, color: state.color });
      } else {
        state.annots.push({ page_number: pno, type: state.subTool, bbox_norm: bbox, color: state.color });
      }
    } else if (mode === "crop") {
      state.cropNorm = bbox;
      renderSidebar();
    } else if (mode === "redact") {
      state.redactBoxes.push({ page_number: pno, bbox_norm: bbox });
      renderSidebar();
    } else if (mode === "sign" && state.signDataUrl) {
      state.signPlacements.push({ page_number: pno, bbox_norm: bbox, data_url: state.signDataUrl });
    }
    renderOverlays();
  });

  function renderSidebar() {
    if (!state.session) return;

    if (mode === "reader") {
      const tocHtml = (state.session.toc || []).length
        ? state.session.toc.map((t) => `<button type="button" class="chip-btn" data-jump="${t.page}" style="margin:2px;">${escapeHtml(t.title)} (p.${t.page})</button>`).join("")
        : `<span style="font-size:12px;color:var(--text-muted);">No embedded bookmarks.</span>`;
      sidebar.innerHTML = `
        <h3>Reader Navigation</h3>
        <div class="form-field">
          <label class="form-label" for="rd-search">Search Document</label>
          <div style="display:flex;gap:6px;">
            <input class="input" id="rd-search" placeholder="Find text..." />
            <button type="button" class="btn btn-primary btn-sm" id="rd-search-btn">Find</button>
          </div>
          <div id="rd-search-results" style="margin-top:8px;font-size:12px;"></div>
        </div>
        <div class="form-field">
          <div class="form-label">Bookmarks / Outline</div>
          <div style="display:flex;flex-wrap:wrap;gap:4px;">${tocHtml}</div>
        </div>
        <button type="button" class="btn btn-secondary btn-full" id="rd-open-native">Open Raw PDF in Browser Tab</button>
      `;
      sidebar.querySelectorAll("[data-jump]").forEach((b) => b.addEventListener("click", () => goToPage(Number(b.dataset.jump))));
      sidebar.querySelector("#rd-open-native").addEventListener("click", async () => {
        const rawUrl = await resolveRawPreviewPdfUrl(state.session.session_id);
        if (rawUrl) window.open(rawUrl, "_blank");
      });
      sidebar.querySelector("#rd-search-btn").addEventListener("click", async () => {
        const q = sidebar.querySelector("#rd-search").value.trim();
        const data = await searchPreviewSession(state.session.session_id, q);
        state.searchHits = data.hits || [];
        const host = sidebar.querySelector("#rd-search-results");
        if (!state.searchHits.length) {
          host.textContent = "No matches found.";
        } else {
          host.innerHTML = state.searchHits
            .map((h) => `<button type="button" class="chip-btn" data-hit-pg="${h.page_number}" style="margin:2px;">Page ${h.page_number} (${h.count})</button>`)
            .join("");
          host.querySelectorAll("[data-hit-pg]").forEach((b) => b.addEventListener("click", () => goToPage(Number(b.dataset.hitPg))));
          goToPage(state.searchHits[0].page_number);
        }
        renderOverlays();
      });
      return;
    }

    if (mode === "edit") {
      sidebar.innerHTML = `
        <h3>Edit Tools</h3>
        <div class="form-field">
          <label class="form-label">Tool Mode (drag on page)</label>
          <select class="select" id="ed-tool">
            <option value="text" ${state.subTool === "text" ? "selected" : ""}>Add Text Box</option>
            <option value="replace_text" ${state.subTool === "replace_text" ? "selected" : ""}>Click / Whiteout Replace Text</option>
            <option value="rect" ${state.subTool === "rect" ? "selected" : ""}>Draw Rectangle</option>
            <option value="circle" ${state.subTool === "circle" ? "selected" : ""}>Draw Circle / Oval</option>
            <option value="line" ${state.subTool === "line" ? "selected" : ""}>Draw Line</option>
            <option value="image" ${state.subTool === "image" ? "selected" : ""}>Insert Image Overlay</option>
          </select>
        </div>
        <div class="form-field">
          <label class="form-label">Color &amp; Font Size</label>
          <div style="display:flex;gap:8px;">
            <input type="color" id="ed-color" value="${state.color}" style="width:46px;height:36px;" />
            <input type="number" class="input" id="ed-fsize" value="${state.fontSize}" min="6" max="72" />
          </div>
        </div>
        <div class="form-field">
          <label class="form-label">Overlay Image (for Image tool)</label>
          <input type="file" id="ed-img-file" accept="image/*" class="input" />
        </div>
        <div style="display:flex;gap:8px;margin-bottom:10px;">
          <button type="button" class="btn btn-secondary btn-sm" id="ed-undo">Undo Last</button>
          <button type="button" class="btn btn-secondary btn-sm" id="ed-clear">Clear All</button>
        </div>
        <button type="button" class="btn btn-primary btn-full" id="ed-apply">Save Edited PDF</button>
      `;
      sidebar.querySelector("#ed-tool").addEventListener("change", (e) => {
        state.subTool = e.target.value;
        renderOverlays();
      });
      sidebar.querySelector("#ed-color").addEventListener("input", (e) => { state.color = e.target.value; });
      sidebar.querySelector("#ed-fsize").addEventListener("change", (e) => { state.fontSize = Number(e.target.value) || 12; });
      sidebar.querySelector("#ed-img-file").addEventListener("change", (e) => {
        const f = e.target.files?.[0];
        if (!f) return;
        const r = new FileReader();
        r.onload = () => { state.imageDataUrl = r.result; showToast("Image loaded — drag on page to place!", "success"); };
        r.readAsDataURL(f);
      });
      sidebar.querySelector("#ed-undo").addEventListener("click", () => { state.ops.pop(); renderOverlays(); });
      sidebar.querySelector("#ed-clear").addEventListener("click", () => { state.ops = []; renderOverlays(); });
      const edApply = sidebar.querySelector("#ed-apply");
      edApply.addEventListener("click", () =>
        runStudioSave(edApply, "Save Edited PDF", "PDF edits saved!", "/api/edit/apply", () => {
          const fd = new FormData();
          fd.append("file", state.file);
          fd.append("operations_json", JSON.stringify(state.ops));
          return fd;
        })
      );
      return;
    }

    if (mode === "annotate") {
      sidebar.innerHTML = `
        <h3>Annotator Tools</h3>
        <div class="form-field">
          <label class="form-label">Annotation Type</label>
          <select class="select" id="an-tool">
            <option value="highlight" ${state.subTool === "highlight" ? "selected" : ""}>Highlight</option>
            <option value="ink" ${state.subTool === "ink" ? "selected" : ""}>Freehand Pen</option>
            <option value="note" ${state.subTool === "note" ? "selected" : ""}>Sticky Note (Click)</option>
            <option value="freetext" ${state.subTool === "freetext" ? "selected" : ""}>Text Callout</option>
            <option value="square" ${state.subTool === "square" ? "selected" : ""}>Rectangle Markup</option>
            <option value="circle" ${state.subTool === "circle" ? "selected" : ""}>Circle Markup</option>
          </select>
        </div>
        <div class="form-field">
          <label class="form-label">Color</label>
          <input type="color" id="an-color" value="${state.color}" style="width:60px;height:36px;" />
        </div>
        <label class="checkbox-row">
          <input type="checkbox" id="an-flatten" />
          <span>Flatten annotations into static graphics</span>
        </label>
        <div style="display:flex;gap:8px;margin-bottom:10px;">
          <button type="button" class="btn btn-secondary btn-sm" id="an-undo">Undo</button>
          <button type="button" class="btn btn-secondary btn-sm" id="an-clear">Clear</button>
        </div>
        <button type="button" class="btn btn-primary btn-full" id="an-apply">Save Annotated PDF</button>
      `;
      sidebar.querySelector("#an-tool").addEventListener("change", (e) => { state.subTool = e.target.value; });
      sidebar.querySelector("#an-color").addEventListener("input", (e) => { state.color = e.target.value; });
      sidebar.querySelector("#an-undo").addEventListener("click", () => { state.annots.pop(); renderOverlays(); });
      sidebar.querySelector("#an-clear").addEventListener("click", () => { state.annots = []; renderOverlays(); });
      const anApply = sidebar.querySelector("#an-apply");
      anApply.addEventListener("click", () =>
        runStudioSave(anApply, "Save Annotated PDF", "Annotations saved!", "/api/edit/annotate", () => {
          const fd = new FormData();
          fd.append("file", state.file);
          fd.append("annotations_json", JSON.stringify(state.annots));
          fd.append("flatten", sidebar.querySelector("#an-flatten").checked ? "true" : "false");
          return fd;
        })
      );
      return;
    }

    if (mode === "crop") {
      const [x0, y0, x1, y1] = state.cropNorm.map((v) => Math.round(v * 100));
      sidebar.innerHTML = `
        <h3>Crop PDF</h3>
        <p style="font-size:12.5px;color:var(--text-muted);margin-top:0;">Drag across the page to set the crop rectangle: <strong>${x0}%, ${y0}%</strong> to <strong>${x1}%, ${y1}%</strong>.</p>
        <div class="form-field">
          <label class="form-label">Apply Crop To</label>
          <select class="select" id="cr-apply-to">
            <option value="all">All Pages</option>
            <option value="odd">Odd Pages Only</option>
            <option value="even">Even Pages Only</option>
            <option value="custom">Custom Page Range</option>
          </select>
        </div>
        <div class="form-field hidden" id="cr-range-wrap">
          <label class="form-label">Page Range</label>
          <input class="input" id="cr-pages" placeholder="e.g. 1-3, 5" />
        </div>
        <button type="button" class="btn btn-primary btn-full" id="cr-apply">Apply Crop &amp; Export</button>
      `;
      const sel = sidebar.querySelector("#cr-apply-to");
      sel.addEventListener("change", () => sidebar.querySelector("#cr-range-wrap").classList.toggle("hidden", sel.value !== "custom"));
      const crApply = sidebar.querySelector("#cr-apply");
      crApply.addEventListener("click", async () => {
        const pagesSpec = sel.value === "custom" ? sidebar.querySelector("#cr-pages").value : "";
        if (isCloud && state.file && state.file.size > CLOUD_DIRECT_LIMIT) {
          crApply.disabled = true;
          crApply.textContent = "Cropping in browser...";
          try {
            const { localCropPdf } = await import("../local_pdf.js");
            const res = await localCropPdf(state.file, state.cropNorm, sel.value, pagesSpec);
            renderResultBox(resultHost, res, (s) => navigate(`#/tool/${s}`));
            showToast("Cropped PDF ready!", "success");
            return;
          } catch (err) {
            if (err?.message !== "ENCRYPTED_NEEDS_SERVER") {
              showToast(err.message || "Crop failed.", "error");
              return;
            }
          } finally {
            crApply.disabled = false;
            crApply.textContent = "Apply Crop & Export";
          }
        }
        await runStudioSave(crApply, "Apply Crop & Export", "Cropped PDF ready!", "/api/edit/crop", () => {
          const fd = new FormData();
          fd.append("file", state.file);
          fd.append("crop_norm_json", JSON.stringify(state.cropNorm));
          fd.append("apply_to", sel.value);
          if (sel.value === "custom") fd.append("pages_spec", pagesSpec);
          return fd;
        });
      });
      return;
    }

    if (mode === "redact") {
      sidebar.innerHTML = `
        <h3>True Irreversible Redact</h3>
        <div class="alert-warn">Underlying text, vectors, and clipped pixels are permanently stripped — not merely covered with a black rectangle.</div>
        <div class="form-field">
          <label class="form-label">Selection Mode</label>
          <select class="select" id="rd-mode">
            <option value="box" ${state.subTool === "box" ? "selected" : ""}>Draw Redaction Boxes (Drag)</option>
            <option value="click_text" ${state.subTool === "click_text" ? "selected" : ""}>Click Text Lines to Redact</option>
          </select>
        </div>
        <div style="font-size:12px;margin-bottom:10px;">Queued manual boxes: <strong>${state.redactBoxes.length}</strong></div>
        <div class="form-field">
          <label class="form-label">Also Redact Exact Words / Phrases (comma-separated)</label>
          <input class="input" id="rd-keywords" placeholder="e.g. John Doe, Confidential" />
        </div>
        <div class="form-field">
          <div class="form-label">Auto-Redact PII Patterns</div>
          <label class="checkbox-row"><input type="checkbox" data-pii="email" /><span>Email Addresses</span></label>
          <label class="checkbox-row"><input type="checkbox" data-pii="phone" /><span>Phone Numbers</span></label>
          <label class="checkbox-row"><input type="checkbox" data-pii="ssn" /><span>US SSNs (XXX-XX-XXXX)</span></label>
        </div>
        <label class="checkbox-row">
          <input type="checkbox" id="rd-scrub" checked />
          <span>Scrub hidden PDF metadata &amp; thumbnails</span>
        </label>
        <div style="display:flex;gap:8px;margin-bottom:10px;">
          <button type="button" class="btn btn-secondary btn-sm" id="rd-undo">Undo Box</button>
          <button type="button" class="btn btn-secondary btn-sm" id="rd-clear">Clear</button>
        </div>
        <button type="button" class="btn btn-danger btn-full" id="rd-apply">Apply Permanent Redaction</button>
      `;
      sidebar.querySelector("#rd-mode").addEventListener("change", (e) => {
        state.subTool = e.target.value;
        renderOverlays();
      });
      sidebar.querySelector("#rd-undo").addEventListener("click", () => { state.redactBoxes.pop(); renderOverlays(); renderSidebar(); });
      sidebar.querySelector("#rd-clear").addEventListener("click", () => { state.redactBoxes = []; renderOverlays(); renderSidebar(); });
      const rdApply = sidebar.querySelector("#rd-apply");
      rdApply.addEventListener("click", () =>
        runStudioSave(rdApply, "Apply Permanent Redaction", "Redactions permanently applied!", "/api/edit/redact", () => {
          const kws = sidebar.querySelector("#rd-keywords").value.split(",").map((s) => s.trim()).filter(Boolean);
          const regexes = [];
          sidebar.querySelectorAll("[data-pii]:checked").forEach((c) => regexes.push(PII_REGEX_PRESETS[c.dataset.pii]));
          const fd = new FormData();
          fd.append("file", state.file);
          fd.append("boxes_json", JSON.stringify(state.redactBoxes));
          fd.append("keywords_json", JSON.stringify(kws));
          fd.append("regex_json", JSON.stringify(regexes));
          fd.append("scrub_metadata", sidebar.querySelector("#rd-scrub").checked ? "true" : "false");
          return fd;
        })
      );
      return;
    }

    if (mode === "forms") {
      const widgets = state.pageDetails[state.currentPage]?.widgets || [];
      const fieldsHtml = widgets.length
        ? widgets
            .map((w) => {
              const val = state.formValues[w.field_name] !== undefined ? state.formValues[w.field_name] : (w.value ?? "");
              if (w.field_type === "CheckBox") {
                return `<label class="checkbox-row"><input type="checkbox" data-wf="${escapeHtml(w.field_name)}" ${val && val !== "Off" ? "checked" : ""} /><span>${escapeHtml(w.field_label)}</span></label>`;
              }
              return `<div class="form-field"><label class="form-label">${escapeHtml(w.field_label)}</label><input class="input" data-wf="${escapeHtml(w.field_name)}" value="${escapeHtml(val)}" /></div>`;
            })
            .join("")
        : `<p style="font-size:12.5px;color:var(--text-muted);margin-top:0;">No interactive AcroForm fields on this page. Click anywhere on the page to place flat text or checkmarks (✓).</p>`;

      sidebar.innerHTML = `
        <h3>PDF Form Filler</h3>
        ${fieldsHtml}
        <label class="checkbox-row" style="margin-top:10px;">
          <input type="checkbox" id="fm-flatten" />
          <span>Flatten form fields when saving</span>
        </label>
        <button type="button" class="btn btn-primary btn-full" id="fm-apply">Save Filled Form</button>
      `;
      sidebar.querySelectorAll("[data-wf]").forEach((el) => {
        el.addEventListener("input", () => {
          state.formValues[el.dataset.wf] = el.type === "checkbox" ? el.checked : el.value;
          renderOverlays();
        });
      });
      const fmApply = sidebar.querySelector("#fm-apply");
      fmApply.addEventListener("click", () =>
        runStudioSave(fmApply, "Save Filled Form", "Form saved!", "/api/edit/forms/fill", () => {
          const fd = new FormData();
          fd.append("file", state.file);
          fd.append("field_values_json", JSON.stringify(state.formValues));
          fd.append("flat_entries_json", JSON.stringify(state.flatFormEntries));
          fd.append("flatten", sidebar.querySelector("#fm-flatten").checked ? "true" : "false");
          return fd;
        })
      );
      return;
    }

    if (mode === "sign") {
      sidebar.innerHTML = `
        <h3>Signature Studio</h3>
        <div style="display:flex;gap:4px;margin-bottom:10px;">
          <button type="button" class="btn btn-secondary btn-sm" id="sg-tab-draw">Draw</button>
          <button type="button" class="btn btn-secondary btn-sm" id="sg-tab-type">Type</button>
          <button type="button" class="btn btn-secondary btn-sm" id="sg-tab-upload">Upload</button>
        </div>

        <div id="sg-panel-draw">
          <canvas id="sg-pad" class="sig-pad-canvas" width="280" height="140"></canvas>
          <div style="display:flex;gap:8px;margin-top:6px;">
            <button type="button" class="btn btn-secondary btn-sm" id="sg-pad-clear">Clear</button>
            <button type="button" class="btn btn-primary btn-sm" id="sg-pad-use">Use Drawn Signature</button>
          </div>
        </div>

        <div id="sg-panel-type" class="hidden">
          <input class="input" id="sg-type-text" placeholder="Type your full name..." />
          <button type="button" class="btn btn-primary btn-sm" id="sg-type-use" style="margin-top:8px;">Generate Typed Signature</button>
        </div>

        <div id="sg-panel-upload" class="hidden">
          <input type="file" id="sg-up-file" accept="image/*" class="input" />
        </div>

        <div id="sg-preview-box" style="margin:12px 0;font-size:12px;color:var(--text-muted);">
          ${state.signDataUrl ? `<img src="${state.signDataUrl}" style="max-height:48px;border:1px solid var(--border);border-radius:4px;" /> <span>Drag on page to place!</span>` : "Create a signature above, then drag on any PDF page to place."}
        </div>

        <hr style="border:none;border-top:1px solid var(--border);margin:12px 0;" />
        <label class="checkbox-row">
          <input type="checkbox" id="sg-crypto" />
          <span>Attach PKCS#7 Digital Signature (self-signed X.509 or .pfx)</span>
        </label>
        <div id="sg-crypto-opts" class="hidden">
          <div class="form-field">
            <label class="form-label">Signer Name</label>
            <input class="input" id="sg-signer-name" value="Local Signer" />
          </div>
          <div class="form-field">
            <label class="form-label">Optional .pfx / .p12 Certificate</label>
            <input type="file" id="sg-pfx" accept=".pfx,.p12" class="input" />
          </div>
          <div class="form-field">
            <label class="form-label">Certificate Password</label>
            <input type="password" id="sg-pfx-pw" class="input" />
          </div>
        </div>
        <div style="display:flex;gap:8px;margin-bottom:10px;">
          <button type="button" class="btn btn-secondary btn-sm" id="sg-undo">Undo Placement</button>
        </div>
        <button type="button" class="btn btn-primary btn-full" id="sg-apply">Sign &amp; Download PDF</button>
      `;

      const pDraw = sidebar.querySelector("#sg-panel-draw");
      const pType = sidebar.querySelector("#sg-panel-type");
      const pUp = sidebar.querySelector("#sg-panel-upload");
      const showTab = (w) => {
        pDraw.classList.toggle("hidden", w !== "draw");
        pType.classList.toggle("hidden", w !== "type");
        pUp.classList.toggle("hidden", w !== "upload");
      };
      sidebar.querySelector("#sg-tab-draw").addEventListener("click", () => showTab("draw"));
      sidebar.querySelector("#sg-tab-type").addEventListener("click", () => showTab("type"));
      sidebar.querySelector("#sg-tab-upload").addEventListener("click", () => showTab("upload"));

      // Smooth Signature Pad
      const pad = sidebar.querySelector("#sg-pad");
      const ctx = pad.getContext("2d");
      ctx.lineWidth = 2.5;
      ctx.lineCap = "round";
      ctx.strokeStyle = "#0f172a";
      let drawing = false;
      pad.addEventListener("pointerdown", (e) => {
        drawing = true;
        const r = pad.getBoundingClientRect();
        ctx.beginPath();
        ctx.moveTo(((e.clientX - r.left) / r.width) * pad.width, ((e.clientY - r.top) / r.height) * pad.height);
      });
      pad.addEventListener("pointermove", (e) => {
        if (!drawing) return;
        const r = pad.getBoundingClientRect();
        ctx.lineTo(((e.clientX - r.left) / r.width) * pad.width, ((e.clientY - r.top) / r.height) * pad.height);
        ctx.stroke();
      });
      pad.addEventListener("pointerup", () => { drawing = false; });
      sidebar.querySelector("#sg-pad-clear").addEventListener("click", () => ctx.clearRect(0, 0, pad.width, pad.height));
      sidebar.querySelector("#sg-pad-use").addEventListener("click", () => {
        state.signDataUrl = pad.toDataURL("image/png");
        showToast("Signature active! Drag on the PDF page to place.", "success");
        renderSidebar();
      });

      sidebar.querySelector("#sg-type-use").addEventListener("click", () => {
        const txt = sidebar.querySelector("#sg-type-text").value.trim() || "Signed";
        const c = document.createElement("canvas");
        c.width = 420;
        c.height = 110;
        const tctx = c.getContext("2d");
        tctx.fillStyle = "#0f172a";
        tctx.font = "italic 46px Georgia, serif";
        tctx.textBaseline = "middle";
        tctx.fillText(txt, 16, 56);
        state.signDataUrl = c.toDataURL("image/png");
        showToast("Typed signature ready! Drag on page to place.", "success");
        renderSidebar();
      });

      sidebar.querySelector("#sg-up-file").addEventListener("change", (e) => {
        const f = e.target.files?.[0];
        if (!f) return;
        const r = new FileReader();
        r.onload = () => {
          state.signDataUrl = r.result;
          showToast("Signature image loaded! Drag on page to place.", "success");
          renderSidebar();
        };
        r.readAsDataURL(f);
      });

      const cryptoChk = sidebar.querySelector("#sg-crypto");
      cryptoChk.addEventListener("change", () => sidebar.querySelector("#sg-crypto-opts").classList.toggle("hidden", !cryptoChk.checked));
      sidebar.querySelector("#sg-undo").addEventListener("click", () => { state.signPlacements.pop(); renderOverlays(); });
      const sgApply = sidebar.querySelector("#sg-apply");
      sgApply.addEventListener("click", () =>
        runStudioSave(sgApply, "Apply Signature & Save", "Signed PDF ready!", "/api/sign/apply", () => {
          const fd = new FormData();
          fd.append("file", state.file);
          fd.append("placements_json", JSON.stringify(state.signPlacements));
          fd.append("add_crypto_signature", cryptoChk.checked ? "true" : "false");
          fd.append("signer_name", sidebar.querySelector("#sg-signer-name").value || "Local Signer");
          const pfxFile = sidebar.querySelector("#sg-pfx").files?.[0];
          if (pfxFile) fd.append("cert_pfx", pfxFile);
          const pfxPw = sidebar.querySelector("#sg-pfx-pw").value;
          if (pfxPw) fd.append("cert_password", pfxPw);
          return fd;
        })
      );
    }
  }

  root.querySelector("#st-prev-pg").addEventListener("click", () => goToPage(state.currentPage - 1));
  root.querySelector("#st-next-pg").addEventListener("click", () => goToPage(state.currentPage + 1));
  root.querySelector("#st-zoom-in").addEventListener("click", () => {
    state.zoomPct = Math.min(200, state.zoomPct + 20);
    loadActivePage();
  });
  root.querySelector("#st-zoom-out").addEventListener("click", () => {
    state.zoomPct = Math.max(60, state.zoomPct - 20);
    loadActivePage();
  });

  fileInput.addEventListener("change", (e) => loadPdf(e.target.files?.[0]));
  dropzone.addEventListener("click", () => fileInput.click());
  dropzone.addEventListener("dragover", (e) => { e.preventDefault(); dropzone.classList.add("dragover"); });
  dropzone.addEventListener("dragleave", () => dropzone.classList.remove("dragover"));
  dropzone.addEventListener("drop", (e) => {
    e.preventDefault();
    dropzone.classList.remove("dragover");
    if (e.dataTransfer.files?.[0]) loadPdf(e.dataTransfer.files[0]);
  });

  const staged = consumeStagedFile(".pdf");
  if (staged) loadPdf(staged);
}
