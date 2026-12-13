import { escapeHtml, postFormForDownload, renderResultBox, showToast } from "../api.js?v=20261213f";
import { renderToolIcon } from "../icons.js?v=20261213f";

export function renderScannerWorkspace(root, tool, _caps, navigate) {
  const state = {
    pages: [], // { file, previewUrl, filter, autoCrop, quadNorm }
    activeIdx: -1,
    stream: null,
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
      <a href="#/" class="btn btn-secondary btn-sm">&larr; All Tools</a>
    </div>

    <div class="ws-grid">
      <div class="card">
        <div style="display:flex;flex-wrap:wrap;gap:8px;margin-bottom:14px;">
          <button type="button" class="btn btn-primary btn-sm" id="sc-cam-toggle">Start Camera</button>
          <button type="button" class="btn btn-secondary btn-sm hidden" id="sc-snap-btn">Capture Snapshot</button>
          <label class="btn btn-secondary btn-sm">
            <input type="file" id="sc-file-input" accept="image/*" multiple hidden />
            + Upload Photos
          </label>
        </div>

        <div id="sc-cam-wrap" class="hidden" style="margin-bottom:14px;text-align:center;background:#0f172a;border-radius:10px;padding:10px;">
          <video id="sc-video" autoplay playsinline style="max-width:100%;max-height:360px;border-radius:6px;"></video>
        </div>

        <div id="sc-editor-stage" style="display:none;margin-bottom:14px;text-align:center;">
          <div style="font-size:12px;color:var(--text-muted);margin-bottom:6px;">
            Drag the 4 blue corner handles to align document edges (or leave Auto Edge Crop enabled).
          </div>
          <div class="page-canvas-wrap" id="sc-crop-wrap" style="max-width:100%;">
            <img id="sc-active-img" class="base-page" style="max-height:460px;" alt="Scan preview" />
            <svg id="sc-quad-svg" class="overlay-svg" viewBox="0 0 1000 1000" preserveAspectRatio="none"></svg>
          </div>
        </div>

        <div id="sc-thumbs" class="thumb-grid"></div>
        <div id="sc-result"></div>
      </div>

      <aside class="card">
        <h3>Scan Enhancement &amp; Export</h3>
        <div id="sc-page-opts">
          <p style="font-size:13px;color:var(--text-muted);margin-top:0;">Capture or upload document photos to enable per-page crop &amp; contrast filters.</p>
        </div>
        <div class="form-field" style="margin-top:14px;">
          <label class="form-label" for="sc-page-size">Output PDF Size</label>
          <select class="select" id="sc-page-size">
            <option value="a4">A4</option>
            <option value="letter">US Letter</option>
            <option value="fit">Fit to Scanned Crop</option>
          </select>
        </div>
        <button type="button" class="btn btn-primary btn-full" id="sc-export-btn" disabled>Build Scanned PDF</button>
      </aside>
    </div>
  `;

  const camToggle = root.querySelector("#sc-cam-toggle");
  const snapBtn = root.querySelector("#sc-snap-btn");
  const camWrap = root.querySelector("#sc-cam-wrap");
  const video = root.querySelector("#sc-video");
  const fileInput = root.querySelector("#sc-file-input");
  const stage = root.querySelector("#sc-editor-stage");
  const activeImg = root.querySelector("#sc-active-img");
  const quadSvg = root.querySelector("#sc-quad-svg");
  const thumbs = root.querySelector("#sc-thumbs");
  const pageOpts = root.querySelector("#sc-page-opts");
  const exportBtn = root.querySelector("#sc-export-btn");
  const resultHost = root.querySelector("#sc-result");

  function stopCamera() {
    if (state.stream) {
      state.stream.getTracks().forEach((t) => t.stop());
      state.stream = null;
    }
    camWrap.classList.add("hidden");
    snapBtn.classList.add("hidden");
    camToggle.textContent = "Start Camera";
  }

  camToggle.addEventListener("click", async () => {
    if (state.stream) {
      stopCamera();
      return;
    }
    try {
      state.stream = await navigator.mediaDevices.getUserMedia({ video: { facingMode: "environment" } });
      video.srcObject = state.stream;
      camWrap.classList.remove("hidden");
      snapBtn.classList.remove("hidden");
      camToggle.textContent = "Stop Camera";
    } catch (err) {
      showToast("Camera access unavailable or denied. Use 'Upload Photos' instead.", "error");
    }
  });

  snapBtn.addEventListener("click", () => {
    if (!video.videoWidth) return;
    const canvas = document.createElement("canvas");
    canvas.width = video.videoWidth;
    canvas.height = video.videoHeight;
    canvas.getContext("2d").drawImage(video, 0, 0);
    canvas.toBlob((blob) => {
      if (!blob) return;
      const f = new File([blob], `camera_scan_${state.pages.length + 1}.jpg`, { type: "image/jpeg" });
      addScanFiles([f]);
    }, "image/jpeg", 0.92);
  });

  function addScanFiles(fileList) {
    for (const f of Array.from(fileList || [])) {
      state.pages.push({
        file: f,
        previewUrl: URL.createObjectURL(f),
        filter: "enhance",
        autoCrop: true,
        quadNorm: [
          [0.06, 0.06],
          [0.94, 0.06],
          [0.94, 0.94],
          [0.06, 0.94],
        ],
        manualQuad: false,
      });
    }
    if (state.activeIdx < 0 && state.pages.length) state.activeIdx = 0;
    renderAll();
  }

  function renderQuadOverlay() {
    const p = state.pages[state.activeIdx];
    if (!p) return;
    const ptsAttr = p.quadNorm.map(([x, y]) => `${x * 1000},${y * 1000}`).join(" ");
    quadSvg.innerHTML = `
      <polygon points="${ptsAttr}" fill="rgba(37,99,235,0.12)" stroke="#2563eb" stroke-width="4" />
      ${p.quadNorm
        .map(
          ([x, y], idx) =>
            `<circle cx="${x * 1000}" cy="${y * 1000}" r="18" fill="#2563eb" stroke="#fff" stroke-width="4" style="cursor:move;" data-corner="${idx}" />`
        )
        .join("")}
    `;

    let dragIdx = -1;
    quadSvg.querySelectorAll("[data-corner]").forEach((c) => {
      c.addEventListener("pointerdown", (e) => {
        e.preventDefault();
        dragIdx = Number(c.dataset.corner);
        quadSvg.setPointerCapture(e.pointerId);
      });
    });
    quadSvg.onpointermove = (e) => {
      if (dragIdx < 0) return;
      const rect = quadSvg.getBoundingClientRect();
      const nx = Math.max(0.01, Math.min(0.99, (e.clientX - rect.left) / rect.width));
      const ny = Math.max(0.01, Math.min(0.99, (e.clientY - rect.top) / rect.height));
      p.quadNorm[dragIdx] = [nx, ny];
      p.manualQuad = true;
      p.autoCrop = false;
      renderQuadOverlay();
      renderPageSidebar();
    };
    quadSvg.onpointerup = () => { dragIdx = -1; };
  }

  function renderPageSidebar() {
    const p = state.pages[state.activeIdx];
    if (!p) {
      pageOpts.innerHTML = `<p style="font-size:13px;color:var(--text-muted);margin-top:0;">Add or capture photos to adjust scan filters.</p>`;
      return;
    }
    pageOpts.innerHTML = `
      <div class="form-field">
        <label class="form-label">Active Scan: Page ${state.activeIdx + 1}</label>
        <select class="select" id="sc-filter-sel">
          <option value="enhance" ${p.filter === "enhance" ? "selected" : ""}>Magic Color Enhance</option>
          <option value="bw" ${p.filter === "bw" ? "selected" : ""}>B&amp;W Crisp Document</option>
          <option value="grayscale" ${p.filter === "grayscale" ? "selected" : ""}>Grayscale</option>
          <option value="color" ${p.filter === "color" ? "selected" : ""}>Original Color</option>
        </select>
      </div>
      <label class="checkbox-row">
        <input type="checkbox" id="sc-autocrop-chk" ${p.autoCrop ? "checked" : ""} />
        <span>Auto-detect document edges (override manual corners)</span>
      </label>
    `;
    pageOpts.querySelector("#sc-filter-sel").addEventListener("change", (e) => {
      p.filter = e.target.value;
    });
    pageOpts.querySelector("#sc-autocrop-chk").addEventListener("change", (e) => {
      p.autoCrop = e.target.checked;
      p.manualQuad = !e.target.checked;
    });
  }

  function renderAll() {
    exportBtn.disabled = state.pages.length === 0;
    if (state.activeIdx >= 0 && state.pages[state.activeIdx]) {
      stage.style.display = "block";
      activeImg.src = state.pages[state.activeIdx].previewUrl;
      renderQuadOverlay();
    } else {
      stage.style.display = "none";
    }
    renderPageSidebar();

    thumbs.innerHTML = state.pages
      .map(
        (p, idx) => `
        <div class="thumb-card ${idx === state.activeIdx ? "selected" : ""}" data-sc-idx="${idx}">
          <div class="thumb-img-wrap"><img src="${p.previewUrl}" alt="Scan ${idx + 1}" /></div>
          <div class="thumb-footer">
            <span>Scan #${idx + 1}</span>
            <button type="button" class="icon-btn" data-sc-del="${idx}">&times;</button>
          </div>
        </div>`
      )
      .join("");

    thumbs.querySelectorAll("[data-sc-idx]").forEach((card) =>
      card.addEventListener("click", (e) => {
        if (e.target.closest("[data-sc-del]")) return;
        state.activeIdx = Number(card.dataset.scIdx);
        renderAll();
      })
    );
    thumbs.querySelectorAll("[data-sc-del]").forEach((btn) =>
      btn.addEventListener("click", () => {
        const i = Number(btn.dataset.scDel);
        state.pages.splice(i, 1);
        state.activeIdx = state.pages.length ? Math.min(i, state.pages.length - 1) : -1;
        renderAll();
      })
    );
  }

  fileInput.addEventListener("change", (e) => addScanFiles(e.target.files));

  exportBtn.addEventListener("click", async () => {
    if (!state.pages.length) return;
    exportBtn.disabled = true;
    exportBtn.textContent = "Processing Scans...";
    resultHost.innerHTML = "";
    try {
      const fd = new FormData();
      const opts = state.pages.map((p) => ({
        filter: p.filter,
        auto_crop: p.autoCrop,
        quad_norm: p.manualQuad ? p.quadNorm : null,
      }));
      state.pages.forEach((p) => fd.append("files", p.file));
      fd.append("options_json", JSON.stringify(opts));
      fd.append("page_size", root.querySelector("#sc-page-size").value);
      const res = await postFormForDownload("/api/images/scan-process", fd);
      renderResultBox(resultHost, res, (slug) => navigate(`#/tool/${slug}`));
      showToast("Scanned PDF generated!", "success");
    } catch (err) {
      showToast(err.message || "Scan processing failed.", "error");
    } finally {
      exportBtn.disabled = false;
      exportBtn.textContent = "Build Scanned PDF";
    }
  });

  // Cleanup camera stream on navigation away
  return () => stopCamera();
}
