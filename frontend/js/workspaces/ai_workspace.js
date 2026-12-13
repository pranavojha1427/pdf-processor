import {
  consumeStagedFile,
  escapeHtml,
  formatBytes,
  getAiSettings,
  getMaxUploadBytes,
  postAiAnalyze,
  postAiExport,
  renderResultBox,
  saveAiSettings,
  showToast,
  triggerBlobDownload,
} from "../api.js?v=20261213f";
import { renderToolIcon } from "../icons.js?v=20261213f";

const FORMAT_BUTTONS = [
  { fmt: "pdf", label: "PDF (.pdf)" },
  { fmt: "docx", label: "Word (.docx)" },
  { fmt: "pptx", label: "PPT (.pptx)" },
  { fmt: "pdfa", label: "PDF/A (.pdf)" },
  { fmt: "xlsx", label: "Excel (.xlsx)" },
  { fmt: "md", label: "Markdown (.md)" },
];

export function renderAiWorkspace(root, tool, capabilities, navigate) {
  const mode = tool.mode || "concept";
  const maxBytes = getMaxUploadBytes(capabilities);
  const maxMbLabel = Math.round(maxBytes / (1024 * 1024));
  const serverKeys = capabilities?.ai?.server_keys || {};
  const serverOllama = capabilities?.ai?.ollama || {};

  let settings = getAiSettings();
  let files = [];
  const staged = consumeStagedFile(tool.accept || "");
  if (staged) files.push(staged);

  let currentAnalysis = null;
  let cachedPages = null;
  let chatHistory = [];
  let keyDrawerOpen = false;
  let showQuizAnswers = true;

  function hasAnyKey() {
    return Boolean(
      settings.groqKey ||
      settings.geminiKey ||
      settings.ollamaUrl ||
      serverKeys.groq ||
      serverKeys.gemini ||
      serverOllama.available
    );
  }

  function keyBadgeText() {
    const active = [];
    if (settings.geminiKey || serverKeys.gemini) active.push("Gemini");
    if (settings.groqKey || serverKeys.groq) active.push("Groq");
    if (serverOllama.available || settings.ollamaUrl) active.push("Ollama");
    if (!active.length) return "Add Free API Key";
    return `Ready: ${active.join(" + ")}`;
  }

  function buildSidebarControlsHtml() {
    const ollamaLabel = serverOllama.available
      ? `Ollama Local (Ready: ${(serverOllama.models || []).slice(0, 2).join(", ") || "running"})`
      : "Ollama (Local PC Offline — Free)";
    const provSelect = `
      <div class="form-field">
        <label class="form-label" for="ai-provider">AI Engine</label>
        <select class="select" id="ai-provider">
          <option value="auto" ${settings.provider === "auto" ? "selected" : ""}>Auto (Gemini + Groq + Ollama)</option>
          <option value="gemini" ${settings.provider === "gemini" ? "selected" : ""}>Google Gemini (Vision + Long PDF)</option>
          <option value="groq" ${settings.provider === "groq" ? "selected" : ""}>Groq (GPT-OSS 120B &amp; Qwen Vision)</option>
          <option value="ollama" ${settings.provider === "ollama" ? "selected" : ""}>${escapeHtml(ollamaLabel)}</option>
        </select>
      </div>
    `;

    const isPdfDefault = mode === "concept";
    const exportFormatSelect = `
      <div class="form-field">
        <label class="form-label" for="ai-target-fmt">Convert Output Format</label>
        <select class="select" id="ai-target-fmt">
          <option value="pdf" ${isPdfDefault ? "selected" : ""}>Embedded-Text PDF (.pdf)</option>
          <option value="docx" ${!isPdfDefault ? "selected" : ""}>Editable Word (.docx)</option>
          <option value="pptx">PowerPoint Deck (.pptx)</option>
          <option value="pdfa">Archival PDF/A (.pdf)</option>
          <option value="xlsx">Structured Excel (.xlsx)</option>
          <option value="md">Markdown Notes (.md)</option>
        </select>
      </div>
    `;

    if (mode === "concept" || mode === "assistant") {
      return `
        ${provSelect}
        <div class="form-field">
          <label class="form-label" for="ai-task-mode">AI Output Mode</label>
          <select class="select" id="ai-task-mode">
            <option value="notebook" ${mode === "concept" ? "selected" : ""}>Digital Notebook (Full Page Text + Diagrams)</option>
            <option value="concept" ${mode !== "concept" ? "selected" : ""}>Concept Breakdown (Summary &amp; Study Tables)</option>
          </select>
        </div>
        <div class="form-field">
          <label class="form-label" for="ai-paper-style">PDF Paper Style</label>
          <select class="select" id="ai-paper-style">
            <option value="ruled" selected>Ruled Notebook Paper (Lines + Margin)</option>
            <option value="clean">Clean White Academic Paper</option>
          </select>
        </div>
        ${exportFormatSelect}
        <div class="form-field">
          <label class="form-label" for="ai-instructions">Instructions / Focus (optional)</label>
          <textarea class="textarea" id="ai-instructions" placeholder="${
            mode === "concept"
              ? "e.g. Preserve every derivation step, clarify unclear abbreviations, or keep original notation..."
              : "e.g. Extract key decisions, summarize into executive slides, or rewrite clearly..."
          }"></textarea>
        </div>
        <div class="form-field">
          <label class="form-label" for="ai-page-range">Pages to Analyze (optional PDF range)</label>
          <input class="input" id="ai-page-range" placeholder="All (up to 30 scans), or e.g. 1-12" />
        </div>
        ${
          mode === "concept"
            ? `<label class="checkbox-row"><input type="checkbox" id="ai-force-vision" checked /><span>Analyze page visuals, handwriting &amp; diagrams</span></label>`
            : `<label class="checkbox-row"><input type="checkbox" id="ai-force-vision" /><span>Include page Vision analysis for diagrams/scans</span></label>`
        }
        <button type="button" class="btn btn-primary btn-full" id="ai-run-btn">
          ${mode === "concept" ? "Transcribe &amp; Build PDF" : "Run AI Assistant"}
        </button>
      `;
    }

    if (mode === "summarize") {
      return `
        ${provSelect}
        <div class="form-field">
          <label class="form-label" for="ai-sum-style">Summary Style</label>
          <select class="select" id="ai-sum-style">
            <option value="executive">Executive Summary</option>
            <option value="study">Detailed Study Notes</option>
            <option value="bullets">Scannable Key Bullets</option>
            <option value="outline">Section-by-Section Outline</option>
          </select>
        </div>
        ${exportFormatSelect}
        <div class="form-field">
          <label class="form-label" for="ai-instructions">Focus Topic (optional)</label>
          <input class="input" id="ai-instructions" placeholder="e.g. Core equations or financial risks" />
        </div>
        <button type="button" class="btn btn-primary btn-full" id="ai-run-btn">Summarize &amp; Export</button>
      `;
    }

    if (mode === "translate") {
      return `
        ${provSelect}
        <div class="form-field">
          <label class="form-label" for="ai-lang">Target Language</label>
          <select class="select" id="ai-lang">
            <option value="Hindi">Hindi</option>
            <option value="Spanish" selected>Spanish</option>
            <option value="French">French</option>
            <option value="German">German</option>
            <option value="Japanese">Japanese</option>
            <option value="Arabic">Arabic</option>
            <option value="Chinese (Simplified)">Chinese (Simplified)</option>
            <option value="Portuguese">Portuguese</option>
            <option value="Korean">Korean</option>
            <option value="English">English</option>
          </select>
        </div>
        ${exportFormatSelect}
        <button type="button" class="btn btn-primary btn-full" id="ai-run-btn">Translate &amp; Export</button>
      `;
    }

    if (mode === "questions") {
      return `
        ${provSelect}
        <div class="form-field">
          <label class="form-label" for="ai-qtype">Question Type</label>
          <select class="select" id="ai-qtype">
            <option value="mcq">Multiple Choice (MCQs + Answer Key)</option>
            <option value="short_answer">Short Answer / Exam Questions</option>
            <option value="flashcard">Flashcards (Q &amp; A)</option>
            <option value="viva">Viva / Interview Prep</option>
          </select>
        </div>
        <div class="form-field">
          <label class="form-label" for="ai-qcount">Question Count</label>
          <input class="input" type="number" id="ai-qcount" min="3" max="25" value="10" />
        </div>
        <div class="form-field">
          <label class="form-label" for="ai-qdiff">Difficulty</label>
          <select class="select" id="ai-qdiff">
            <option value="easy">Easy</option>
            <option value="medium" selected>Medium</option>
            <option value="hard">Hard / Exam Level</option>
          </select>
        </div>
        ${exportFormatSelect}
        <button type="button" class="btn btn-primary btn-full" id="ai-run-btn">Generate Questions</button>
      `;
    }

    // Chat mode
    return `
      ${provSelect}
      <p style="font-size:12.5px;color:var(--text-muted);margin-top:0;">
        Upload a PDF or note images on the left, then ask questions directly below or export your Q&amp;A session.
      </p>
      <div id="ai-chat-export-wrap" class="hidden" style="margin-top:12px;">
        <div class="form-label" style="margin-bottom:6px;">Export Chat Q&amp;A</div>
        <div style="display:flex;gap:6px;flex-wrap:wrap;">
          <button type="button" class="btn btn-secondary btn-sm" data-chat-exp="pdf">PDF</button>
          <button type="button" class="btn btn-secondary btn-sm" data-chat-exp="docx">Word</button>
          <button type="button" class="btn btn-secondary btn-sm" data-chat-exp="pdfa">PDF/A</button>
        </div>
      </div>
    `;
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
      <div style="display:flex;gap:8px;align-items:center;flex-wrap:wrap;">
        <button type="button" class="btn btn-secondary btn-sm" id="ai-keys-toggle">
          <span class="dot ${hasAnyKey() ? "ok" : "warn"}" id="ai-key-dot"></span>
          <span id="ai-key-badge-text">${escapeHtml(keyBadgeText())}</span>
        </button>
        <a href="#/" class="btn btn-secondary btn-sm">&larr; All Tools</a>
      </div>
    </div>

    <div class="card ai-key-drawer ${!hasAnyKey() ? "" : "hidden"}" id="ai-key-drawer" style="margin-bottom:16px;">
      <div class="ai-key-grid">
        <div>
          <label class="form-label" for="ai-groq-key">Groq API Key (Free at console.groq.com)</label>
          <input class="input" type="password" id="ai-groq-key" value="${escapeHtml(settings.groqKey)}" placeholder="${serverKeys.groq ? "Server key active (optional override: gsk_...)" : "gsk_..."}" />
        </div>
        <div>
          <label class="form-label" for="ai-gemini-key">Google Gemini Key (Free at aistudio.google.com)</label>
          <input class="input" type="password" id="ai-gemini-key" value="${escapeHtml(settings.geminiKey)}" placeholder="${serverKeys.gemini ? "Server key active (optional override)" : "Gemini API key"}" />
        </div>
        <div class="ai-key-actions">
          <button type="button" class="btn btn-primary btn-sm" id="ai-save-keys">Save Settings</button>
          <button type="button" class="btn btn-secondary btn-sm" id="ai-clear-keys">Clear</button>
        </div>
      </div>
      <div class="ai-key-grid" style="margin-top:10px;">
        <div>
          <label class="form-label" for="ai-ollama-url">Ollama Base URL (Local offline / optional)</label>
          <input class="input" type="text" id="ai-ollama-url" value="${escapeHtml(settings.ollamaUrl)}" placeholder="${escapeHtml(serverOllama.url || "http://127.0.0.1:11434")}" />
        </div>
        <div>
          <label class="form-label" for="ai-ollama-model">Ollama Model Override (optional)</label>
          <input class="input" type="text" id="ai-ollama-model" value="${escapeHtml(settings.ollamaModel)}" placeholder="${escapeHtml((serverOllama.models || [])[0] || "llama3.2-vision / qwen2.5vl")}" />
        </div>
        <div style="font-size:12px;color:var(--text-muted);align-self:center;">
          ${serverOllama.available ? `Ollama detected (${(serverOllama.models || []).length} model(s))` : "No API key needed locally with Ollama"}
        </div>
      </div>
      <div style="font-size:12px;color:var(--text-muted);margin-top:8px;">
        Overrides entered here are stored only in your browser&apos;s local storage and forwarded strictly with your AI requests.
      </div>
    </div>

    <div class="ws-grid">
      <div style="display:flex;flex-direction:column;gap:16px;">
        <div class="card">
          <div class="dropzone" id="ai-dropzone">
            <input type="file" id="ai-file-input" ${tool.multiple !== false ? "multiple" : ""} accept="${escapeHtml(tool.accept || "*")}" hidden />
            <svg viewBox="0 0 24 24" width="36" height="36" fill="none" stroke="#60a5fa" stroke-width="1.8">
              <path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"/><polyline points="17 8 12 3 7 8"/><line x1="12" y1="3" x2="12" y2="15"/>
            </svg>
            <div class="dropzone-title">Tap or drop images or PDFs here</div>
            <div class="dropzone-hint">Supports JPG, PNG, WebP, scanned &amp; typed PDFs &middot; Up to ${maxMbLabel} MB</div>
          </div>
          <div id="ai-file-queue" class="file-queue"></div>
          <div id="ai-export-result"></div>
        </div>

        ${
          mode === "chat"
            ? `
          <div class="card">
            <div id="ai-chat-feed" class="ai-chat-feed">
              <div class="ai-chat-empty">Upload a PDF or handwritten/printed page image above, then ask any question below.</div>
            </div>
            <form id="ai-chat-form" class="ai-chat-input-row">
              <input class="input" id="ai-chat-input" placeholder="Ask a question about the document..." autocomplete="off" />
              <button type="submit" class="btn btn-primary" id="ai-chat-send">Ask AI</button>
            </form>
          </div>`
            : `<div id="ai-output-host"></div>`
        }
      </div>

      <aside class="card" id="ai-sidebar">${buildSidebarControlsHtml()}</aside>
    </div>
  `;

  const keyDrawer = root.querySelector("#ai-key-drawer");
  const keyToggle = root.querySelector("#ai-keys-toggle");
  const keyDot = root.querySelector("#ai-key-dot");
  const keyBadge = root.querySelector("#ai-key-badge-text");
  const groqInput = root.querySelector("#ai-groq-key");
  const geminiInput = root.querySelector("#ai-gemini-key");
  const ollamaUrlInput = root.querySelector("#ai-ollama-url");
  const ollamaModelInput = root.querySelector("#ai-ollama-model");
  const provSelectEl = root.querySelector("#ai-provider");
  const dz = root.querySelector("#ai-dropzone");
  const fileInput = root.querySelector("#ai-file-input");
  const queueHost = root.querySelector("#ai-file-queue");
  const outputHost = root.querySelector("#ai-output-host");
  const exportResultHost = root.querySelector("#ai-export-result");
  const sidebar = root.querySelector("#ai-sidebar");

  if (!hasAnyKey()) keyDrawerOpen = true;

  keyToggle.addEventListener("click", () => {
    keyDrawerOpen = !keyDrawerOpen;
    keyDrawer.classList.toggle("hidden", !keyDrawerOpen);
  });

  function syncKeyIndicators() {
    keyDot.className = `dot ${hasAnyKey() ? "ok" : "warn"}`;
    keyBadge.textContent = keyBadgeText();
  }

  root.querySelector("#ai-save-keys").addEventListener("click", () => {
    settings = saveAiSettings({
      provider: provSelectEl.value,
      groqKey: groqInput.value,
      geminiKey: geminiInput.value,
      ollamaUrl: ollamaUrlInput.value,
      ollamaModel: ollamaModelInput.value,
    });
    syncKeyIndicators();
    keyDrawerOpen = false;
    keyDrawer.classList.add("hidden");
    showToast("AI provider settings saved in browser.", "success");
  });

  root.querySelector("#ai-clear-keys").addEventListener("click", () => {
    groqInput.value = "";
    geminiInput.value = "";
    ollamaUrlInput.value = "";
    ollamaModelInput.value = "";
    settings = saveAiSettings({ provider: provSelectEl.value, groqKey: "", geminiKey: "", ollamaUrl: "", ollamaModel: "" });
    syncKeyIndicators();
    showToast("Saved browser API settings cleared.", "info");
  });

  provSelectEl.addEventListener("change", () => {
    settings = saveAiSettings({ ...settings, provider: provSelectEl.value });
  });

  sidebar.querySelector("#ai-paper-style")?.addEventListener("change", (ev) => {
    const isRuled = ev.target.value !== "clean";
    outputHost.querySelectorAll(".ai-nb-page").forEach((el) => el.classList.toggle("ai-nb-ruled", isRuled));
  });

  function renderQueue() {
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
        <button type="button" class="icon-btn" data-ai-remove="${i}" title="Remove">&times;</button>
      </div>`
      )
      .join("");
    queueHost.querySelectorAll("[data-ai-remove]").forEach((b) =>
      b.addEventListener("click", () => {
        files.splice(Number(b.dataset.aiRemove), 1);
        cachedPages = null;
        currentAnalysis = null;
        renderQueue();
      })
    );
  }

  function addFiles(list) {
    const incoming = Array.from(list || []);
    if (!incoming.length) return;
    if (tool.multiple === false) files = incoming.slice(0, 1);
    else files.push(...incoming);
    cachedPages = null;
    currentAnalysis = null;
    exportResultHost.innerHTML = "";
    renderQueue();
  }

  dz.addEventListener("click", () => fileInput.click());
  fileInput.addEventListener("change", (e) => addFiles(e.target.files));
  dz.addEventListener("dragover", (e) => { e.preventDefault(); dz.classList.add("dragover"); });
  dz.addEventListener("dragleave", () => dz.classList.remove("dragover"));
  dz.addEventListener("drop", (e) => {
    e.preventDefault();
    dz.classList.remove("dragover");
    addFiles(e.dataTransfer.files);
  });

  function formatMathHtml(raw) {
    return escapeHtml(String(raw || ""))
      .replaceAll("=&gt;", "&rArr;")
      .replaceAll("-&gt;", "&rarr;")
      .replace(/([A-Za-z0-9\u0391-\u03C9])_\{([^}]{1,12})\}/g, "$1<sub>$2</sub>")
      .replace(/([A-Za-z\u0391-\u03C9])_([A-Za-z0-9,]{1,4})\b/g, "$1<sub>$2</sub>")
      .replace(/\^\{([^}]{1,12})\}/g, "<sup>$1</sup>")
      .replace(/\^([-+\u2212]?[A-Za-z0-9]{1,4})\b/g, "<sup>$1</sup>");
  }

  function hasExportableAnalysis(a) {
    if (!a || typeof a !== "object") return false;
    return Boolean(
      (a.notebook_pages || []).some((pg) => (pg?.blocks || []).length > 0) ||
      (a.sections || []).length > 0 ||
      (a.questions || []).length > 0 ||
      (a.tables || []).length > 0 ||
      (a.takeaways || []).length > 0 ||
      String(a.overview || "").trim() ||
      String(a.extracted_raw_text || "").trim()
    );
  }

  async function runExportFormat(fmt, triggerBtn = null) {
    if (!hasExportableAnalysis(currentAnalysis)) {
      showToast("No structured analysis content to export. Please run AI analysis first.", "error");
      return;
    }
    const orig = triggerBtn?.textContent;
    if (triggerBtn) {
      triggerBtn.disabled = true;
      triggerBtn.textContent = "Building...";
    }
    try {
      const stem = (files[0]?.name || currentAnalysis.title || "ai_concept").replace(/\.[^.]+$/, "");
      const paperStyle = sidebar.querySelector("#ai-paper-style")?.value || currentAnalysis.paper_style || "ruled";
      const res = await postAiExport({ analysis: currentAnalysis, format: fmt, filenameStem: stem, paperStyle });
      renderResultBox(exportResultHost, res, (slug) => navigate(`#/tool/${slug}`));
      triggerBlobDownload(res.blob, res.filename);
      showToast(`Exported ${res.filename}`, "success");
    } catch (err) {
      showToast(err.message || "Export failed.", "error");
    } finally {
      if (triggerBtn) {
        triggerBtn.disabled = false;
        triggerBtn.textContent = orig;
      }
    }
  }

  function renderStructuredOutput(resp) {
    const a = resp.analysis || {};
    currentAnalysis = a;
    const questions = a.questions || [];
    const nbPages = a.notebook_pages || [];
    const paperStyle = sidebar.querySelector("#ai-paper-style")?.value || a.paper_style || "ruled";

    const exportBarHtml = `
      <div class="ai-export-bar">
        <span class="ai-export-label">Convert &amp; Download As:</span>
        <div class="ai-export-btns">
          ${FORMAT_BUTTONS.map(
            (fb) => `<button type="button" class="btn btn-secondary btn-sm" data-ai-export="${fb.fmt}">${fb.label}</button>`
          ).join("")}
        </div>
      </div>
    `;

    let bodyHtml = "";
    if (nbPages.length) {
      bodyHtml = `
        <div class="ai-nb-list">
          ${nbPages
            .map((pg, idx) => {
              const blksHtml = (pg.blocks || [])
                .map((b) => {
                  const bt = b.type || "text";
                  if (bt === "diagram" && b.image_data_url) {
                    return `<div class="ai-nb-diag"><img src="${b.image_data_url}" alt="${escapeHtml(b.caption || "Diagram")}" /></div>`;
                  }
                  if (bt === "table" && (b.headers || []).length) {
                    return `
                      <div class="ai-table-wrap" style="margin:6px 0;">
                        <table class="ai-nb-table">
                          <thead><tr>${b.headers.map((h) => `<th>${formatMathHtml(h)}</th>`).join("")}</tr></thead>
                          <tbody>${(b.rows || []).map((r) => `<tr>${b.headers.map((_, i) => `<td>${formatMathHtml(r[i] ?? "")}</td>`).join("")}</tr>`).join("")}</tbody>
                        </table>
                      </div>`;
                  }
                  const txt = b.text || "";
                  if (!txt) return "";
                  if (bt === "heading") return `<div class="ai-nb-q">${formatMathHtml(txt)}</div>`;
                  if (bt === "label") return `<div class="ai-nb-ans">${formatMathHtml(txt)}</div>`;
                  if (bt === "bullet") return `<div class="ai-nb-bullet">${formatMathHtml(txt)}</div>`;
                  if (bt === "note") return `<div class="ai-nb-note">${formatMathHtml(txt)}</div>`;
                  return `<div class="ai-nb-line">${formatMathHtml(txt)}</div>`;
                })
                .join("");
              return `
                <div class="ai-nb-page ${paperStyle === "clean" ? "" : "ai-nb-ruled"}">
                  <div class="ai-nb-head">
                    <span>${escapeHtml(a.title || "Digital Notebook")}</span>
                    <span>Page ${pg.page || idx + 1}</span>
                  </div>
                  <div class="ai-nb-body">${blksHtml}</div>
                </div>`;
            })
            .join("")}
        </div>
      `;
    } else if (questions.length) {
      bodyHtml = `
        <div style="display:flex;justify-content:space-between;align-items:center;margin:10px 0;">
          <span style="font-size:13px;color:var(--text-muted);">${questions.length} generated items</span>
          <button type="button" class="btn btn-secondary btn-sm" id="ai-toggle-answers">
            ${showQuizAnswers ? "Hide Answers" : "Reveal Answers"}
          </button>
        </div>
        <div class="ai-quiz-list">
          ${questions
            .map(
              (q, idx) => `
            <div class="ai-quiz-item">
              <div class="ai-quiz-q">Q${q.number || idx + 1}. ${escapeHtml(q.question || "")}</div>
              ${
                (q.options || []).length
                  ? `<ul class="ai-quiz-opts">${q.options.map((o) => `<li>${escapeHtml(o)}</li>`).join("")}</ul>`
                  : ""
              }
              <div class="ai-quiz-ans ${showQuizAnswers ? "" : "hidden"}">
                <strong>Answer:</strong> ${escapeHtml(q.answer || "")}
                ${q.explanation ? `<div style="margin-top:3px;color:var(--text-muted);">${escapeHtml(q.explanation)}</div>` : ""}
              </div>
            </div>`
            )
            .join("")}
        </div>
      `;
    } else {
      const secsHtml = (a.sections || [])
        .map(
          (sec) => `
        <div class="ai-sec-card">
          <h4>${escapeHtml(sec.heading || "Section")}</h4>
          ${sec.explanation ? `<p>${escapeHtml(sec.explanation)}</p>` : ""}
          ${
            (sec.key_points || []).length
              ? `<ul>${sec.key_points.map((k) => `<li>${escapeHtml(k)}</li>`).join("")}</ul>`
              : ""
          }
          ${(sec.formulas || []).map((fm) => `<div class="ai-formula-box">${escapeHtml(fm)}</div>`).join("")}
        </div>`
        )
        .join("");

      const tablesHtml = (a.tables || [])
        .map((tbl) => {
          const headers = tbl.headers || [];
          if (!headers.length) return "";
          return `
            <div class="ai-sec-card">
              <h4>${escapeHtml(tbl.title || "Structured Table")}</h4>
              <div class="ai-table-wrap">
                <table class="ai-table">
                  <thead><tr>${headers.map((h) => `<th>${escapeHtml(h)}</th>`).join("")}</tr></thead>
                  <tbody>
                    ${(tbl.rows || [])
                      .map((r) => `<tr>${headers.map((_, i) => `<td>${escapeHtml(r[i] ?? "")}</td>`).join("")}</tr>`)
                      .join("")}
                  </tbody>
                </table>
              </div>
            </div>`;
        })
        .join("");

      const takeawaysHtml = (a.takeaways || []).length
        ? `<div class="ai-takeaways-box"><strong>Key Takeaways</strong><ul>${a.takeaways.map((t) => `<li>${escapeHtml(t)}</li>`).join("")}</ul></div>`
        : "";

      bodyHtml = `${secsHtml}${tablesHtml}${takeawaysHtml}`;
    }

    const rawExtract = a.extracted_raw_text
      ? `<details class="ai-raw-details"><summary>View Raw Extracted Text &amp; Vision Transcription</summary><pre>${escapeHtml(a.extracted_raw_text)}</pre></details>`
      : "";

    outputHost.innerHTML = `
      <div class="card ai-output-card">
        <div class="ai-out-head">
          <div>
            ${a.subject_area ? `<div class="ai-subject-pill">${escapeHtml(a.subject_area)}</div>` : ""}
            <h2 style="margin:4px 0 4px;">${escapeHtml(a.title || "AI Result")}</h2>
            ${a.subtitle ? `<p style="margin:0;color:var(--text-muted);font-size:13.5px;">${escapeHtml(a.subtitle)}</p>` : ""}
          </div>
          <span class="badge badge-free">${resp.vision_pages_processed ? `${resp.vision_pages_processed}${resp.total_source_pages ? `/${resp.total_source_pages}` : ""}p &middot; ` : ""}${escapeHtml((resp.provider || "ai").toUpperCase())} &middot; ${escapeHtml(resp.model || "")}</span>
        </div>

        ${exportBarHtml}
        ${a.overview ? `<div class="ai-overview-box"><strong>Concept Overview:</strong> ${escapeHtml(a.overview)}</div>` : ""}
        ${bodyHtml}
        ${rawExtract}
      </div>
    `;

    outputHost.querySelectorAll("[data-ai-export]").forEach((btn) =>
      btn.addEventListener("click", () => runExportFormat(btn.dataset.aiExport, btn))
    );
    outputHost.querySelector("#ai-toggle-answers")?.addEventListener("click", () => {
      showQuizAnswers = !showQuizAnswers;
      renderStructuredOutput(resp);
    });
  }

  // Pipeline analyze & export button for non-chat modes
  const runBtn = sidebar.querySelector("#ai-run-btn");
  if (runBtn) {
    runBtn.addEventListener("click", async () => {
      if (!files.length) return showToast("Upload a PDF or image first.", "error");
      const totalBytes = files.reduce((a, f) => a + (f.size || 0), 0);
      if (totalBytes > maxBytes) return showToast(`Files exceed ${maxMbLabel} MB limit.`, "error");

      settings = saveAiSettings({
        provider: provSelectEl.value,
        groqKey: groqInput.value,
        geminiKey: geminiInput.value,
        ollamaUrl: ollamaUrlInput.value,
        ollamaModel: ollamaModelInput.value,
      });
      if (!hasAnyKey() && provSelectEl.value !== "ollama") {
        keyDrawerOpen = true;
        keyDrawer.classList.remove("hidden");
        return showToast("Add a free Groq or Google Gemini API key first.", "error");
      }

      const origText = runBtn.textContent;
      runBtn.disabled = true;
      runBtn.textContent = "Analyzing with AI...";
      exportResultHost.innerHTML = "";
      try {
        const fd = new FormData();
        files.forEach((f) => fd.append("files", f));
        const selectedTaskMode = sidebar.querySelector("#ai-task-mode")?.value || mode;
        const selectedPaperStyle = sidebar.querySelector("#ai-paper-style")?.value || "ruled";
        fd.append("task", selectedTaskMode);
        fd.append("paper_style", selectedPaperStyle);
        fd.append("provider", provSelectEl.value);

        const instrEl = sidebar.querySelector("#ai-instructions");
        if (instrEl?.value) fd.append("instructions", instrEl.value);

        const rangeEl = sidebar.querySelector("#ai-page-range");
        if (rangeEl?.value?.trim()) fd.append("page_range", rangeEl.value.trim());

        const visionEl = sidebar.querySelector("#ai-force-vision");
        if (visionEl) fd.append("force_vision", visionEl.checked ? "true" : "false");

        const sumEl = sidebar.querySelector("#ai-sum-style");
        if (sumEl) fd.append("summary_style", sumEl.value);

        const langEl = sidebar.querySelector("#ai-lang");
        if (langEl) fd.append("target_language", langEl.value);

        const qtEl = sidebar.querySelector("#ai-qtype");
        if (qtEl) fd.append("question_type", qtEl.value);

        const qcEl = sidebar.querySelector("#ai-qcount");
        if (qcEl) fd.append("question_count", qcEl.value);

        const qdEl = sidebar.querySelector("#ai-qdiff");
        if (qdEl) fd.append("difficulty", qdEl.value);

        const resp = await postAiAnalyze(fd, {
          onProgress: (p) => {
            runBtn.textContent = p.stage === "upload" ? `Uploading... ${p.percent}%` : "Analyzing with AI...";
          },
          groqKey: settings.groqKey,
          geminiKey: settings.geminiKey,
          ollamaUrl: settings.ollamaUrl,
          ollamaModel: settings.ollamaModel,
        });
        if (!hasExportableAnalysis(resp?.analysis)) {
          throw new Error("AI analysis returned empty content. Please retry with fewer pages or switch AI Engine.");
        }
        cachedPages = resp.pages || null;
        renderStructuredOutput(resp);

        const targetFmt = sidebar.querySelector("#ai-target-fmt")?.value;
        if (targetFmt) {
          runBtn.textContent = `Building ${targetFmt.toUpperCase()}...`;
          await runExportFormat(targetFmt);
        }
        showToast("AI analysis complete!", "success");
      } catch (err) {
        if ((err?.message || "").toLowerCase().includes("api key")) {
          keyDrawerOpen = true;
          keyDrawer.classList.remove("hidden");
        }
        showToast(err.message || "AI request failed.", "error");
      } finally {
        runBtn.disabled = false;
        runBtn.textContent = origText;
      }
    });
  }

  // Interactive Chat with PDF mode
  if (mode === "chat") {
    const feed = root.querySelector("#ai-chat-feed");
    const chatForm = root.querySelector("#ai-chat-form");
    const chatInput = root.querySelector("#ai-chat-input");
    const chatSend = root.querySelector("#ai-chat-send");
    const chatExportWrap = root.querySelector("#ai-chat-export-wrap");

    function renderChat() {
      if (!chatHistory.length) {
        feed.innerHTML = `<div class="ai-chat-empty">Upload a PDF or image above, then ask any question below.</div>`;
        chatExportWrap.classList.add("hidden");
        return;
      }
      chatExportWrap.classList.remove("hidden");
      feed.innerHTML = chatHistory
        .map(
          (m) => `
        <div class="${m.role === "user" ? "ai-bubble-user" : "ai-bubble-ai"}">
          <div class="ai-bubble-meta">${m.role === "user" ? "You" : `AI (${escapeHtml(m.model || "Groq/Gemini")})`}</div>
          <div class="ai-bubble-text">${escapeHtml(m.content).replaceAll("\n", "<br/>")}</div>
        </div>`
        )
        .join("");
      feed.scrollTop = feed.scrollHeight;
    }

    sidebar.querySelectorAll("[data-chat-exp]").forEach((btn) =>
      btn.addEventListener("click", async () => {
        if (!chatHistory.length) return;
        currentAnalysis = {
          title: `Q&A Notes — ${files[0]?.name || "Document"}`,
          subtitle: "Generated from interactive AI document chat",
          overview: `Session with ${Math.ceil(chatHistory.length / 2)} question(s).`,
          sections: chatHistory
            .reduce((acc, m) => {
              if (m.role === "user") acc.push({ heading: m.content, explanation: "", key_points: [], formulas: [] });
              else if (acc.length) acc[acc.length - 1].explanation = m.content;
              return acc;
            }, []),
          tables: [],
          takeaways: [],
        };
        await runExportFormat(btn.dataset.chatExp, btn);
      })
    );

    chatForm.addEventListener("submit", async (e) => {
      e.preventDefault();
      const q = chatInput.value.trim();
      if (!q) return;
      if (!files.length && !cachedPages) return showToast("Upload a PDF or image first.", "error");
      settings = saveAiSettings({
        provider: provSelectEl.value,
        groqKey: groqInput.value,
        geminiKey: geminiInput.value,
        ollamaUrl: ollamaUrlInput.value,
        ollamaModel: ollamaModelInput.value,
      });
      if (!hasAnyKey() && provSelectEl.value !== "ollama") {
        keyDrawerOpen = true;
        keyDrawer.classList.remove("hidden");
        return showToast("Add a free Groq or Google Gemini API key first.", "error");
      }

      chatInput.value = "";
      chatHistory.push({ role: "user", content: q });
      renderChat();
      chatSend.disabled = true;
      chatSend.textContent = "Thinking...";

      try {
        const fd = new FormData();
        if (cachedPages) {
          fd.append("cached_pages_json", JSON.stringify(cachedPages));
        } else {
          files.forEach((f) => fd.append("files", f));
        }
        fd.append("task", "chat");
        fd.append("provider", provSelectEl.value);
        fd.append("question", q);
        fd.append("history_json", JSON.stringify(chatHistory.slice(-7, -1)));

        const resp = await postAiAnalyze(fd, {
          onProgress: (p) => {
            chatSend.textContent = p.stage === "upload" ? `${p.percent}%` : "Thinking...";
          },
          groqKey: settings.groqKey,
          geminiKey: settings.geminiKey,
          ollamaUrl: settings.ollamaUrl,
          ollamaModel: settings.ollamaModel,
        });
        if (resp.pages) cachedPages = resp.pages;
        chatHistory.push({ role: "assistant", content: resp.answer || "", model: resp.model });
        renderChat();
      } catch (err) {
        chatHistory.pop();
        renderChat();
        showToast(err.message || "Chat request failed.", "error");
      } finally {
        chatSend.disabled = false;
        chatSend.textContent = "Ask AI";
      }
    });
  }

  renderQueue();
}
