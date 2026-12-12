import { TOOL_COLUMNS, ALL_TOOLS, suggestToolsForExtension } from "../catalog.js";
import { escapeHtml, setStagedFile, showToast } from "../api.js";
import { renderToolIcon } from "../icons.js";

export function renderDashboard(root, capabilities, navigate) {
  let query = "";
  let suggestedSlugs = null;
  let droppedFileName = "";

  root.innerHTML = `
    <section class="dash-toolbar">
      <div class="search-wrap">
        <svg class="search-icon" viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" stroke-width="2">
          <circle cx="11" cy="11" r="7"/><path d="m21 21-4.3-4.3"/>
        </svg>
        <input id="tool-search" class="search-input" type="search" placeholder="Search all 50 PDF tools (e.g. redact, ocr, word, merge, sign)..." />
      </div>

      <label class="quick-drop-bar" id="quick-drop-bar">
        <input type="file" id="quick-drop-input" hidden />
        <svg viewBox="0 0 24 24" width="18" height="18" fill="none" stroke="currentColor" stroke-width="2">
          <path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"/><polyline points="17 8 12 3 7 8"/><line x1="12" y1="3" x2="12" y2="15"/>
        </svg>
        <span>Drop any file here to auto-highlight compatible tools</span>
      </label>
    </section>

    <div id="smart-suggest-host"></div>
    <div id="tools-grid-host" class="tools-columns"></div>
  `;

  const searchInput = root.querySelector("#tool-search");
  const quickDropBar = root.querySelector("#quick-drop-bar");
  const quickDropInput = root.querySelector("#quick-drop-input");
  const suggestHost = root.querySelector("#smart-suggest-host");
  const gridHost = root.querySelector("#tools-grid-host");

  function handleSmartFile(file) {
    if (!file) return;
    setStagedFile(file);
    droppedFileName = file.name;
    suggestedSlugs = suggestToolsForExtension(file.name);
    if (!suggestedSlugs.length) {
      showToast(`No converter mapped for '${file.name}'.`, "error");
      suggestedSlugs = null;
    } else {
      showToast(`Staged '${file.name}' — pick a highlighted tool below!`, "success");
    }
    renderSuggestions();
    renderGrid();
  }

  function renderSuggestions() {
    if (!suggestedSlugs || !suggestedSlugs.length) {
      suggestHost.innerHTML = "";
      return;
    }
    const chips = suggestedSlugs
      .slice(0, 10)
      .map((slug) => ALL_TOOLS.find((t) => t.slug === slug))
      .filter(Boolean)
      .map((t) => `<button type="button" class="chip-btn" data-open="${t.slug}">${escapeHtml(t.name)}</button>`)
      .join("");

    suggestHost.innerHTML = `
      <div class="smart-suggest-banner">
        <div>
          <strong>Staged file:</strong> ${escapeHtml(droppedFileName)} — jump straight to a compatible tool:
        </div>
        <div class="chip-row">
          ${chips}
          <button type="button" class="icon-btn" id="clear-suggest">Clear</button>
        </div>
      </div>
    `;
    suggestHost.querySelectorAll("[data-open]").forEach((b) =>
      b.addEventListener("click", () => navigate(`#/tool/${b.dataset.open}`))
    );
    suggestHost.querySelector("#clear-suggest").addEventListener("click", () => {
      suggestedSlugs = null;
      droppedFileName = "";
      setStagedFile(null);
      renderSuggestions();
      renderGrid();
    });
  }

  function renderGrid() {
    const q = query.trim().toLowerCase();
    gridHost.innerHTML = TOOL_COLUMNS.map((col) => {
      const groupsHtml = col.groups
        .map((grp) => {
          const matching = grp.tools.filter((t) => {
            if (!q) return true;
            return t.name.toLowerCase().includes(q) || grp.title.toLowerCase().includes(q) || (t.desc || "").toLowerCase().includes(q);
          });
          if (!matching.length) return "";

          const itemsHtml = matching
            .map((t) => {
              const isSuggested = suggestedSlugs && suggestedSlugs.includes(t.slug);
              const badge = t.onHold
                ? `<span class="badge badge-hold">On Hold</span>`
                : t.optionalBinary && !capabilities?.binaries?.[t.optionalBinary]?.available
                  ? `<span class="badge badge-opt" title="Uses fallback engine; optional binary improves conformance">Fallback</span>`
                  : "";
              const highlightStyle = isSuggested ? `style="border-color:#2563eb;background:#eff6ff;"` : "";
              return `
                <button type="button" class="tool-tile ${t.onHold ? "on-hold" : ""}" data-slug="${t.slug}" ${highlightStyle} title="${escapeHtml(t.desc)}">
                  ${renderToolIcon(t)}
                  <span class="tool-name-wrap">
                    <span class="tool-name">${escapeHtml(t.name)}</span>
                    ${badge ? `<span class="tool-sub">${badge}</span>` : ""}
                  </span>
                </button>
              `;
            })
            .join("");

          return `
            <div class="cat-group">
              <h2 class="cat-group-title">${escapeHtml(grp.title)}</h2>
              <div class="tool-list">${itemsHtml}</div>
            </div>
          `;
        })
        .join("");
      return groupsHtml ? `<div class="col-stack">${groupsHtml}</div>` : "";
    }).join("");

    gridHost.querySelectorAll(".tool-tile").forEach((btn) => {
      btn.addEventListener("click", () => {
        const tool = ALL_TOOLS.find((x) => x.slug === btn.dataset.slug);
        if (!tool) return;
        if (tool.onHold) {
          showToast(`${tool.name} is currently on hold per your plan preference.`, "info");
          return;
        }
        navigate(`#/tool/${tool.slug}`);
      });
    });
  }

  searchInput.addEventListener("input", (e) => {
    query = e.target.value;
    renderGrid();
  });

  quickDropInput.addEventListener("change", (e) => {
    if (e.target.files?.[0]) handleSmartFile(e.target.files[0]);
  });
  quickDropBar.addEventListener("dragover", (e) => {
    e.preventDefault();
    quickDropBar.classList.add("dragover");
  });
  quickDropBar.addEventListener("dragleave", () => quickDropBar.classList.remove("dragover"));
  quickDropBar.addEventListener("drop", (e) => {
    e.preventDefault();
    quickDropBar.classList.remove("dragover");
    if (e.dataTransfer.files?.[0]) handleSmartFile(e.dataTransfer.files[0]);
  });

  renderGrid();
}
