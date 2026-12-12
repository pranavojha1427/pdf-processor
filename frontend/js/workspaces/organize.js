import {
  consumeStagedFile,
  createPreviewSession,
  escapeHtml,
  postFormForDownload,
  renderResultBox,
  showToast,
} from "../api.js";
import { renderToolIcon } from "../icons.js";

export function renderOrganizeWorkspace(root, tool, _caps, navigate) {
  const mode = tool.mode || "organize";
  const allowMulti = mode === "merge" || mode === "organize";

  const state = {
    sources: [], // { file, sessionId, name }
    cards: [], // { id, sourceIndex, pageNumber, rotation, selected, blank, thumbUrl }
    dragCardId: null,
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
        <div style="display:flex;flex-wrap:wrap;gap:8px;justify-content:space-between;align-items:center;margin-bottom:14px;">
          <div style="display:flex;gap:8px;flex-wrap:wrap;">
            <label class="btn btn-secondary btn-sm">
              <input type="file" id="org-add-input" accept=".pdf" ${allowMulti ? "multiple" : ""} hidden />
              + Add PDF${allowMulti ? "(s)" : ""}
            </label>
            ${mode === "organize" ? `<button type="button" class="btn btn-secondary btn-sm" id="org-add-blank">+ Blank Page</button>` : ""}
            ${mode === "rotate" ? `
              <button type="button" class="btn btn-secondary btn-sm" id="org-rot-all-left">&#8634; All -90°</button>
              <button type="button" class="btn btn-secondary btn-sm" id="org-rot-all-right">&#8635; All +90°</button>
            ` : ""}
            ${["delete", "extract"].includes(mode) ? `
              <button type="button" class="btn btn-secondary btn-sm" id="org-select-all">Select All</button>
              <button type="button" class="btn btn-secondary btn-sm" id="org-clear-sel">Clear</button>
            ` : ""}
          </div>
          <span id="org-count-label" style="font-size:12.5px;color:var(--text-muted);">No pages loaded</span>
        </div>

        <div id="org-dropzone" class="dropzone">
          <div class="dropzone-title">Drop PDF file${allowMulti ? "s" : ""} here to inspect pages</div>
          <div class="dropzone-hint">Drag thumbnails to reorder, rotate individual pages, or click to select</div>
        </div>

        <div id="org-thumb-grid" class="thumb-grid" style="margin-top:14px;"></div>
        <div id="org-result"></div>
      </div>

      <aside class="card">
        <h3>${escapeHtml(tool.name)} Actions</h3>
        <div id="org-side-controls"></div>
        <button type="button" class="btn btn-primary btn-full" id="org-apply-btn" disabled style="margin-top:12px;">
          Export Result PDF
        </button>
      </aside>
    </div>
  `;

  const fileInput = root.querySelector("#org-add-input");
  const dropzone = root.querySelector("#org-dropzone");
  const grid = root.querySelector("#org-thumb-grid");
  const countLabel = root.querySelector("#org-count-label");
  const sideControls = root.querySelector("#org-side-controls");
  const applyBtn = root.querySelector("#org-apply-btn");
  const resultHost = root.querySelector("#org-result");

  function renderSideControls() {
    if (mode === "split") {
      sideControls.innerHTML = `
        <div class="form-field">
          <label class="form-label" for="split-mode">Split Method</label>
          <select class="select" id="split-mode">
            <option value="single_pages">Every page into a separate PDF (ZIP)</option>
            <option value="every_n">Fixed chunk size (every N pages)</option>
            <option value="ranges">Custom range groups (separated by ;)</option>
          </select>
        </div>
        <div class="form-field" id="split-chunk-wrap" style="display:none;">
          <label class="form-label" for="split-chunk">Pages per file</label>
          <input class="input" type="number" id="split-chunk" min="1" value="2" />
        </div>
        <div class="form-field" id="split-range-wrap" style="display:none;">
          <label class="form-label" for="split-ranges">Range Groups</label>
          <input class="input" type="text" id="split-ranges" placeholder="e.g. 1-3; 4-5; 6-end" />
        </div>
      `;
      const sm = sideControls.querySelector("#split-mode");
      sm.addEventListener("change", () => {
        sideControls.querySelector("#split-chunk-wrap").style.display = sm.value === "every_n" ? "block" : "none";
        sideControls.querySelector("#split-range-wrap").style.display = sm.value === "ranges" ? "block" : "none";
      });
    } else if (mode === "extract") {
      sideControls.innerHTML = `
        <p style="font-size:13px;color:var(--text-muted);margin-top:0;">Click page thumbnails to mark pages to extract.</p>
        <div class="form-field">
          <label class="form-label" for="ext-range">Or type page ranges</label>
          <input class="input" type="text" id="ext-range" placeholder="e.g. 1-3, 5" />
        </div>
        <label class="checkbox-row">
          <input type="checkbox" id="ext-separate" />
          <span>Save each extracted page as a separate PDF (ZIP)</span>
        </label>
      `;
    } else if (mode === "delete") {
      sideControls.innerHTML = `
        <p style="font-size:13px;color:var(--text-muted);margin-top:0;">Click pages to mark them for deletion (highlighted in blue).</p>
        <div class="form-field">
          <label class="form-label" for="del-range">Or type pages to delete</label>
          <input class="input" type="text" id="del-range" placeholder="e.g. 2, 4-6" />
        </div>
      `;
    } else {
      sideControls.innerHTML = `
        <p style="font-size:13px;color:var(--text-muted);margin-top:0;">
          Drag cards to reorder pages. Use the rotate, duplicate, or remove icons on each page before exporting.
        </p>
      `;
    }
  }

  async function loadPdfFiles(fileList) {
    const incoming = Array.from(fileList || []).filter((f) => f.name.toLowerCase().endsWith(".pdf"));
    if (!incoming.length) return;
    if (!allowMulti) {
      state.sources = [];
      state.cards = [];
    }
    for (const f of incoming) {
      try {
        const meta = await createPreviewSession(f);
        const sourceIndex = state.sources.length;
        state.sources.push({ file: f, sessionId: meta.session_id, name: f.name });
        for (const p of meta.pages) {
          state.cards.push({
            id: `${sourceIndex}_${p.page_number}_${Math.random().toString(36).slice(2, 7)}`,
            sourceIndex,
            pageNumber: p.page_number,
            rotation: 0,
            selected: false,
            blank: false,
            thumbUrl: `/api/preview/${meta.session_id}/page/${p.page_number}?dpi=72`,
          });
        }
      } catch (err) {
        showToast(`Could not load '${f.name}': ${err.message}`, "error");
      }
    }
    renderGrid();
  }

  function renderGrid() {
    dropzone.style.display = state.cards.length ? "none" : "block";
    applyBtn.disabled = state.cards.length === 0;
    countLabel.textContent = `${state.cards.length} page(s) in workspace`;

    grid.innerHTML = state.cards
      .map((card, idx) => {
        const label = card.blank ? `Blank` : `P${card.pageNumber}`;
        const srcBadge = state.sources.length > 1 && !card.blank ? ` (F${card.sourceIndex + 1})` : "";
        return `
          <div class="thumb-card ${card.selected ? "selected" : ""}" draggable="true" data-card-id="${card.id}">
            <div class="thumb-img-wrap">
              ${
                card.blank
                  ? `<span style="font-size:12px;color:var(--text-muted);">Blank Page</span>`
                  : `<img src="${card.thumbUrl}" alt="Page ${card.pageNumber}" style="transform:rotate(${card.rotation}deg);" />`
              }
            </div>
            <div class="thumb-footer">
              <span>#${idx + 1} · ${label}${srcBadge}</span>
              <div class="thumb-controls">
                ${!card.blank ? `<button type="button" class="icon-btn" data-act="rot" title="Rotate +90°">&#8635;</button>` : ""}
                ${mode === "organize" ? `<button type="button" class="icon-btn" data-act="dup" title="Duplicate">+</button>` : ""}
                <button type="button" class="icon-btn" data-act="del" title="Remove">&times;</button>
              </div>
            </div>
          </div>
        `;
      })
      .join("");

    grid.querySelectorAll(".thumb-card").forEach((el) => {
      const id = el.dataset.cardId;
      el.addEventListener("click", (e) => {
        if (e.target.closest("button")) return;
        if (["delete", "extract"].includes(mode)) {
          const c = state.cards.find((x) => x.id === id);
          if (c) {
            c.selected = !c.selected;
            renderGrid();
          }
        }
      });

      el.querySelectorAll("button[data-act]").forEach((btn) => {
        btn.addEventListener("click", (e) => {
          e.stopPropagation();
          const idx = state.cards.findIndex((x) => x.id === id);
          if (idx < 0) return;
          const act = btn.dataset.act;
          if (act === "rot") {
            state.cards[idx].rotation = (state.cards[idx].rotation + 90) % 360;
          } else if (act === "dup") {
            const copy = { ...state.cards[idx], id: `dup_${Math.random().toString(36).slice(2, 8)}` };
            state.cards.splice(idx + 1, 0, copy);
          } else if (act === "del") {
            state.cards.splice(idx, 1);
          }
          renderGrid();
        });
      });

      el.addEventListener("dragstart", () => {
        state.dragCardId = id;
        el.classList.add("dragging");
      });
      el.addEventListener("dragend", () => {
        state.dragCardId = null;
        el.classList.remove("dragging");
      });
      el.addEventListener("dragover", (e) => e.preventDefault());
      el.addEventListener("drop", (e) => {
        e.preventDefault();
        if (!state.dragCardId || state.dragCardId === id) return;
        const fromIdx = state.cards.findIndex((x) => x.id === state.dragCardId);
        const toIdx = state.cards.findIndex((x) => x.id === id);
        if (fromIdx < 0 || toIdx < 0) return;
        const [moved] = state.cards.splice(fromIdx, 1);
        state.cards.splice(toIdx, 0, moved);
        renderGrid();
      });
    });
  }

  fileInput.addEventListener("change", (e) => loadPdfFiles(e.target.files));
  dropzone.addEventListener("click", () => fileInput.click());
  dropzone.addEventListener("dragover", (e) => {
    e.preventDefault();
    dropzone.classList.add("dragover");
  });
  dropzone.addEventListener("dragleave", () => dropzone.classList.remove("dragover"));
  dropzone.addEventListener("drop", (e) => {
    e.preventDefault();
    dropzone.classList.remove("dragover");
    loadPdfFiles(e.dataTransfer.files);
  });

  root.querySelector("#org-add-blank")?.addEventListener("click", () => {
    state.cards.push({
      id: `blank_${Math.random().toString(36).slice(2, 8)}`,
      blank: true,
      width: 595,
      height: 842,
      rotation: 0,
      selected: false,
    });
    renderGrid();
  });
  root.querySelector("#org-rot-all-left")?.addEventListener("click", () => {
    state.cards.forEach((c) => { c.rotation = (c.rotation + 270) % 360; });
    renderGrid();
  });
  root.querySelector("#org-rot-all-right")?.addEventListener("click", () => {
    state.cards.forEach((c) => { c.rotation = (c.rotation + 90) % 360; });
    renderGrid();
  });
  root.querySelector("#org-select-all")?.addEventListener("click", () => {
    state.cards.forEach((c) => { c.selected = true; });
    renderGrid();
  });
  root.querySelector("#org-clear-sel")?.addEventListener("click", () => {
    state.cards.forEach((c) => { c.selected = false; });
    renderGrid();
  });

  applyBtn.addEventListener("click", async () => {
    if (!state.cards.length || !state.sources.length) return;
    applyBtn.disabled = true;
    applyBtn.textContent = "Processing...";
    resultHost.innerHTML = "";
    try {
      let res;
      if (mode === "split") {
        const fd = new FormData();
        fd.append("file", state.sources[0].file);
        const sm = sideControls.querySelector("#split-mode").value;
        fd.append("mode", sm);
        if (sm === "every_n") fd.append("chunk_size", sideControls.querySelector("#split-chunk").value || "1");
        if (sm === "ranges") fd.append("ranges", sideControls.querySelector("#split-ranges").value || "");
        res = await postFormForDownload("/api/organize/split", fd);
      } else if (mode === "extract") {
        const typed = sideControls.querySelector("#ext-range").value.trim();
        const selectedNums = state.cards.filter((c) => c.selected && !c.blank).map((c) => c.pageNumber);
        const spec = typed || selectedNums.join(",");
        if (!spec) throw new Error("Select pages or enter a page range to extract.");
        const fd = new FormData();
        fd.append("file", state.sources[0].file);
        fd.append("pages_spec", spec);
        fd.append("separate", sideControls.querySelector("#ext-separate").checked ? "true" : "false");
        res = await postFormForDownload("/api/organize/extract", fd);
      } else if (mode === "delete") {
        const typed = sideControls.querySelector("#del-range").value.trim();
        const selectedNums = state.cards.filter((c) => c.selected && !c.blank).map((c) => c.pageNumber);
        const spec = typed || selectedNums.join(",");
        if (!spec) throw new Error("Select pages or enter page numbers to delete.");
        const fd = new FormData();
        fd.append("file", state.sources[0].file);
        fd.append("pages_spec", spec);
        res = await postFormForDownload("/api/organize/delete", fd);
      } else {
        // Unified plan endpoint handles organize, rotate, and merge seamlessly
        const fd = new FormData();
        state.sources.forEach((s) => fd.append("files", s.file));
        const plan = state.cards.map((c) =>
          c.blank
            ? { blank: true, width: c.width || 595, height: c.height || 842 }
            : { sourceIndex: c.sourceIndex, pageNumber: c.pageNumber, rotation: c.rotation }
        );
        fd.append("plan_json", JSON.stringify(plan));
        res = await postFormForDownload("/api/organize/plan", fd);
      }

      renderResultBox(resultHost, res, (slug) => navigate(`#/tool/${slug}`));
      showToast(`${tool.name} finished!`, "success");
    } catch (err) {
      showToast(err.message || "Organize operation failed.", "error");
    } finally {
      applyBtn.disabled = false;
      applyBtn.textContent = "Export Result PDF";
    }
  });

  renderSideControls();
  const staged = consumeStagedFile(".pdf");
  if (staged) loadPdfFiles([staged]);
}
