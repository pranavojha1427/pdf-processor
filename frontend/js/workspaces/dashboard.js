import { TOOL_COLUMNS, ALL_TOOLS, suggestToolsForExtension } from "../catalog.js?v=20261213f";
import { escapeHtml, setStagedFile, showToast } from "../api.js?v=20261213f";
import { renderToolIcon } from "../icons.js?v=20261213f";

const MOBILE_CAT_FILTERS = [
  { id: "all", label: "All Tools", titles: null },
  { id: "office", label: "Office & Convert", titles: ["Convert", "PDF to Office", "Office to PDF", "OpenOffice to PDF", "Convert to PDF", "iWork to PDF"] },
  { id: "organize", label: "Organize & Shrink", titles: ["Compress", "Organize"] },
  { id: "edit", label: "Edit & Sign", titles: ["Edit", "Fill & Sign"] },
  { id: "images", label: "Images & Scan", titles: ["PDF to Image", "Image to PDF", "Scan"] },
  { id: "protect", label: "Protect", titles: ["Protect", "AI PDF"] },
];

export function renderDashboard(root, capabilities, navigate) {
  let query = "";
  let activeMobileCat = "all";
  let suggestedSlugs = null;
  let droppedFileName = "";

  const activeCount = ALL_TOOLS.filter((t) => !t.onHold).length;

  root.innerHTML = `
    <section class="dash-hero" id="dash-hero">
      <div class="hero-copy">
        <div class="hero-kicker">
          <span class="kicker-dot"></span>
          <span>Spatial 3D PDF &amp; Office Engine</span>
        </div>
        <h1 class="hero-title">Every PDF Workflow, <span class="hero-accent">Rendered in 3D Depth</span></h1>
        <p class="hero-sub">Convert Word, Excel, PowerPoint &amp; HTML, organize pages, redact permanently, OCR scans, and cryptographically sign — 100% free with zero watermarks.</p>
        <div class="hero-metrics">
          <span class="hero-metric-pill"><strong>${activeCount}</strong> Active Tools</span>
          <span class="hero-metric-pill"><strong>Fidelity+</strong> Layout Engine</span>
          <span class="hero-metric-pill"><strong>Up to 150 MB</strong> Cloud &amp; Local</span>
        </div>
      </div>

      <div class="hero-3d-stage" aria-hidden="true">
        <div class="hero-3d-stack" id="hero-3d-stack">
          <div class="stack-layer stack-back">
            <span class="stack-badge stack-badge-amber">PPTX / XLSX</span>
            <div class="stack-lines">
              <span class="stack-line w70"></span>
              <span class="stack-line w90"></span>
              <span class="stack-line w55"></span>
            </div>
          </div>
          <div class="stack-layer stack-mid">
            <span class="stack-badge stack-badge-blue">DOCX</span>
            <div class="stack-lines">
              <span class="stack-line w80"></span>
              <span class="stack-line w60"></span>
              <span class="stack-line w85"></span>
            </div>
          </div>
          <div class="stack-layer stack-front">
            <div class="stack-front-head">
              <span class="stack-badge stack-badge-red">PDF</span>
              <span class="stack-seal">3D</span>
            </div>
            <div class="stack-lines">
              <span class="stack-line w90"></span>
              <span class="stack-line w65"></span>
              <span class="stack-line w75"></span>
              <span class="stack-line w45"></span>
            </div>
            <div class="stack-orb-chip">Ready</div>
          </div>
        </div>
      </div>
    </section>

    <section class="dash-toolbar">
      <div class="search-wrap">
        <svg class="search-icon" viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" stroke-width="2">
          <circle cx="11" cy="11" r="7"/><path d="m21 21-4.3-4.3"/>
        </svg>
        <input id="tool-search" class="search-input" type="search" placeholder="Search all ${ALL_TOOLS.length} PDF tools (e.g. concept ai, groq, gemini, redact, ocr, word)..." />
      </div>

      <label class="quick-drop-bar" id="quick-drop-bar">
        <input type="file" id="quick-drop-input" hidden />
        <svg viewBox="0 0 24 24" width="18" height="18" fill="none" stroke="currentColor" stroke-width="2">
          <path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"/><polyline points="17 8 12 3 7 8"/><line x1="12" y1="3" x2="12" y2="15"/>
        </svg>
        <span>Pick or drop a file to match tools</span>
      </label>
    </section>

    <div class="mobile-cat-bar" id="mobile-cat-bar" role="tablist" aria-label="Tool categories">
      ${MOBILE_CAT_FILTERS.map(
        (c) => `<button type="button" class="mcat-pill ${c.id === "all" ? "active" : ""}" data-mcat="${c.id}">${escapeHtml(c.label)}</button>`
      ).join("")}
    </div>

    <div id="smart-suggest-host"></div>
    <div id="tools-grid-host" class="tools-columns"></div>
  `;

  const heroEl = root.querySelector("#dash-hero");
  const heroStack = root.querySelector("#hero-3d-stack");
  const searchInput = root.querySelector("#tool-search");
  const quickDropBar = root.querySelector("#quick-drop-bar");
  const quickDropInput = root.querySelector("#quick-drop-input");
  const mobileCatBar = root.querySelector("#mobile-cat-bar");
  const suggestHost = root.querySelector("#smart-suggest-host");
  const gridHost = root.querySelector("#tools-grid-host");
  const reducedMotion = window.matchMedia?.("(prefers-reduced-motion: reduce)")?.matches;
  const finePointer = window.matchMedia?.("(hover: hover) and (pointer: fine)")?.matches;
  let activeHoverTile = null;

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
    activeMobileCat = "all";
    mobileCatBar.querySelectorAll(".mcat-pill").forEach((el) => el.classList.toggle("active", el.dataset.mcat === "all"));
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
    const catDef = MOBILE_CAT_FILTERS.find((c) => c.id === activeMobileCat);
    const allowedTitles = !q && catDef?.titles ? catDef.titles : null;

    gridHost.innerHTML = TOOL_COLUMNS.map((col) => {
      const groupsHtml = col.groups
        .map((grp) => {
          if (allowedTitles && !allowedTitles.includes(grp.title)) return "";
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
                : t.optionalBinary && t.slug !== "pdf-to-pdfa" && !capabilities?.binaries?.[t.optionalBinary]?.available
                  ? `<span class="badge badge-opt" title="Uses fallback engine; optional binary improves conformance">Fallback</span>`
                  : "";
              const suggestedClass = isSuggested ? " is-suggested" : "";
              return `
                <button type="button" class="tool-tile ${t.onHold ? "on-hold" : ""}${suggestedClass}" data-slug="${t.slug}" title="${escapeHtml(t.desc)}">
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
          showToast(`${tool.name} is coming soon.`, "info");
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

  mobileCatBar.addEventListener("click", (e) => {
    const btn = e.target.closest?.("[data-mcat]");
    if (!btn) return;
    activeMobileCat = btn.dataset.mcat;
    mobileCatBar.querySelectorAll(".mcat-pill").forEach((el) => el.classList.toggle("active", el === btn));
    renderGrid();
  });

  if (!reducedMotion && finePointer) {
    if (heroEl && heroStack) {
      heroEl.addEventListener("pointermove", (e) => {
        const rect = heroEl.getBoundingClientRect();
        const nx = (e.clientX - rect.left) / Math.max(rect.width, 1) - 0.5;
        const ny = (e.clientY - rect.top) / Math.max(rect.height, 1) - 0.5;
        heroStack.style.setProperty("--hero-rx", `${(12 - ny * 14).toFixed(2)}deg`);
        heroStack.style.setProperty("--hero-ry", `${(-20 + nx * 20).toFixed(2)}deg`);
      });
      heroEl.addEventListener("pointerleave", () => {
        heroStack.style.removeProperty("--hero-rx");
        heroStack.style.removeProperty("--hero-ry");
      });
    }

    const resetTileTilt = (tile) => {
      if (!tile) return;
      tile.style.removeProperty("--rx");
      tile.style.removeProperty("--ry");
      tile.style.removeProperty("--mx");
      tile.style.removeProperty("--my");
    };

    gridHost.addEventListener("pointermove", (e) => {
      const tile = e.target.closest?.(".tool-tile");
      if (activeHoverTile && activeHoverTile !== tile) {
        resetTileTilt(activeHoverTile);
      }
      activeHoverTile = tile || null;
      if (!tile) return;
      const rect = tile.getBoundingClientRect();
      const px = Math.min(1, Math.max(0, (e.clientX - rect.left) / Math.max(rect.width, 1)));
      const py = Math.min(1, Math.max(0, (e.clientY - rect.top) / Math.max(rect.height, 1)));
      const rx = ((0.5 - py) * 11).toFixed(2);
      const ry = ((px - 0.5) * 13).toFixed(2);
      tile.style.setProperty("--rx", `${rx}deg`);
      tile.style.setProperty("--ry", `${ry}deg`);
      tile.style.setProperty("--mx", `${(px * 100).toFixed(1)}%`);
      tile.style.setProperty("--my", `${(py * 100).toFixed(1)}%`);
    });

    gridHost.addEventListener("pointerleave", () => {
      resetTileTilt(activeHoverTile);
      activeHoverTile = null;
    });
  }

  renderGrid();
}
