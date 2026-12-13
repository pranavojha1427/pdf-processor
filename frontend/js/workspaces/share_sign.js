import {
  consumeStagedFile,
  escapeHtml,
  postFormForDownload,
  postFormJson,
  showToast,
  triggerBlobDownload,
} from "../api.js?v=20261213f";
import { renderToolIcon } from "../icons.js?v=20261213f";

export function renderShareOrRequestSignWorkspace(root, tool) {
  if (tool.mode === "share") {
    renderShareCreate(root, tool);
  } else {
    renderRequestSignaturesCreate(root, tool);
  }
}

function renderShareCreate(root, tool) {
  let file = consumeStagedFile(".pdf");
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
        <div class="dropzone" id="sh-dz">
          <input type="file" id="sh-file" accept=".pdf" hidden />
          <div class="dropzone-title" id="sh-fname">${file ? escapeHtml(file.name) : "Drop or click to choose a PDF to share"}</div>
          <div class="dropzone-hint">Create an expiring share link with optional PIN and download limit</div>
        </div>
        <div id="sh-result" style="margin-top:16px;"></div>
      </div>

      <aside class="card">
        <h3>Share Settings</h3>
        <div class="form-field">
          <label class="form-label" for="sh-exp">Expires After (minutes)</label>
          <input class="input" type="number" id="sh-exp" value="120" min="1" />
        </div>
        <div class="form-field">
          <label class="form-label" for="sh-pin">Optional PIN Protection</label>
          <input class="input" type="password" id="sh-pin" placeholder="Leave blank for open link" />
        </div>
        <div class="form-field">
          <label class="form-label" for="sh-max">Max Downloads (optional)</label>
          <input class="input" type="number" id="sh-max" placeholder="Unlimited" min="1" />
        </div>
        <button type="button" class="btn btn-primary btn-full" id="sh-create-btn">Create Share Link</button>
      </aside>
    </div>
  `;

  const dz = root.querySelector("#sh-dz");
  const inp = root.querySelector("#sh-file");
  const fnameEl = root.querySelector("#sh-fname");
  const resHost = root.querySelector("#sh-result");

  dz.addEventListener("click", () => inp.click());
  inp.addEventListener("change", (e) => {
    if (e.target.files?.[0]) {
      file = e.target.files[0];
      fnameEl.textContent = file.name;
    }
  });

  root.querySelector("#sh-create-btn").addEventListener("click", async () => {
    if (!file) return showToast("Choose a PDF first.", "error");
    const fd = new FormData();
    fd.append("file", file);
    fd.append("expires_minutes", root.querySelector("#sh-exp").value || "120");
    const pin = root.querySelector("#sh-pin").value;
    if (pin) fd.append("pin", pin);
    const maxDl = root.querySelector("#sh-max").value;
    if (maxDl) fd.append("max_downloads", maxDl);

    try {
      const info = await postFormJson("/api/share/create", fd);
      resHost.innerHTML = `
        <div class="result-card">
          <div><strong>Share Link Ready</strong> (${info.requires_pin ? "PIN protected" : "No PIN"})</div>
          <div style="margin:8px 0;display:flex;gap:8px;">
            <input class="input" readonly value="${escapeHtml(info.share_url)}" id="sh-url-box" />
            <button type="button" class="btn btn-secondary btn-sm" id="sh-copy">Copy</button>
            <a class="btn btn-primary btn-sm" href="${escapeHtml(info.share_url)}">Open</a>
          </div>
          <div style="font-size:12px;color:var(--text-muted);">Expires at: ${new Date(info.expires_at * 1000).toLocaleString()}</div>
        </div>
      `;
      resHost.querySelector("#sh-copy").addEventListener("click", () => {
        navigator.clipboard?.writeText(info.share_url);
        showToast("Link copied!", "success");
      });
    } catch (err) {
      showToast(err.message, "error");
    }
  });
}

export async function renderShareLanding(root, token) {
  root.innerHTML = `<div class="card" style="max-width:520px;margin:30px auto;">Loading shared PDF...</div>`;
  try {
    const res = await fetch(`/api/share/${encodeURIComponent(token)}`);
    const data = await res.json();
    if (!res.ok) throw new Error(data.detail || "Share link unavailable.");

    root.innerHTML = `
      <div class="card" style="max-width:540px;margin:30px auto;">
        <h2 style="margin-top:0;">Shared PDF: ${escapeHtml(data.filename)}</h2>
        <p style="font-size:13px;color:var(--text-muted);">
          Downloads so far: ${data.download_count}${data.max_downloads ? ` / ${data.max_downloads}` : ""}<br />
          Expires: ${new Date(data.expires_at * 1000).toLocaleString()}
        </p>
        ${data.requires_pin ? `<div class="form-field"><label class="form-label">Enter PIN</label><input class="input" type="password" id="sh-dl-pin" /></div>` : ""}
        <button type="button" class="btn btn-primary btn-full" id="sh-dl-btn">Download PDF</button>
      </div>
    `;
    root.querySelector("#sh-dl-btn").addEventListener("click", async () => {
      const fd = new FormData();
      const pinEl = root.querySelector("#sh-dl-pin");
      if (pinEl) fd.append("pin", pinEl.value);
      try {
        const dl = await postFormForDownload(`/api/share/${encodeURIComponent(token)}/download`, fd);
        triggerBlobDownload(dl.blob, dl.filename);
        showToast("Download started!", "success");
      } catch (err) {
        showToast(err.message, "error");
      }
    });
  } catch (err) {
    root.innerHTML = `<div class="card" style="max-width:520px;margin:30px auto;"><h3>Unavailable</h3><p>${escapeHtml(err.message)}</p><a href="#/" class="btn btn-secondary">Back to All Tools</a></div>`;
  }
}

function renderRequestSignaturesCreate(root, tool) {
  let file = consumeStagedFile(".pdf");
  const signers = [{ name: "Signer 1", email: "", page_number: 1, x_norm: 0.1, y_norm: 0.78, w_norm: 0.25, h_norm: 0.1 }];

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
        <div class="dropzone" id="rq-dz">
          <input type="file" id="rq-file" accept=".pdf" hidden />
          <div class="dropzone-title" id="rq-fname">${file ? escapeHtml(file.name) : "Select PDF for Signature Request"}</div>
          <div class="dropzone-hint">Generates unique per-signer signing portals and appends a SHA-256 Audit Certificate</div>
        </div>
        <div id="rq-status" style="margin-top:16px;"></div>
      </div>

      <aside class="card">
        <h3>Signers &amp; Request Details</h3>
        <div class="form-field">
          <label class="form-label">Document Title</label>
          <input class="input" id="rq-title" placeholder="e.g. Service Agreement" />
        </div>
        <div id="rq-signers-list"></div>
        <button type="button" class="btn btn-secondary btn-sm" id="rq-add-signer" style="margin-bottom:12px;">+ Add Signer</button>
        <button type="button" class="btn btn-primary btn-full" id="rq-create-btn">Create Signing Workflow</button>
      </aside>
    </div>
  `;

  const dz = root.querySelector("#rq-dz");
  const inp = root.querySelector("#rq-file");
  const fnameEl = root.querySelector("#rq-fname");
  const listHost = root.querySelector("#rq-signers-list");
  const statusHost = root.querySelector("#rq-status");

  dz.addEventListener("click", () => inp.click());
  inp.addEventListener("change", (e) => {
    if (e.target.files?.[0]) {
      file = e.target.files[0];
      fnameEl.textContent = file.name;
    }
  });

  function renderSigners() {
    listHost.innerHTML = signers
      .map(
        (s, idx) => `
      <div style="border:1px solid var(--border);border-radius:8px;padding:10px;margin-bottom:8px;">
        <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:6px;">
          <strong style="font-size:12.5px;">Signer #${idx + 1}</strong>
          ${signers.length > 1 ? `<button type="button" class="icon-btn" data-rm="${idx}">&times;</button>` : ""}
        </div>
        <input class="input" placeholder="Name" value="${escapeHtml(s.name)}" data-sn="${idx}" style="margin-bottom:6px;" />
        <input class="input" placeholder="Email (optional, for SMTP)" value="${escapeHtml(s.email)}" data-se="${idx}" style="margin-bottom:6px;" />
        <input class="input" type="number" min="1" value="${s.page_number}" data-sp="${idx}" title="Target Page Number" />
      </div>`
      )
      .join("");
    listHost.querySelectorAll("[data-sn]").forEach((el) => el.addEventListener("input", () => { signers[Number(el.dataset.sn)].name = el.value; }));
    listHost.querySelectorAll("[data-se]").forEach((el) => el.addEventListener("input", () => { signers[Number(el.dataset.se)].email = el.value; }));
    listHost.querySelectorAll("[data-sp]").forEach((el) => el.addEventListener("input", () => { signers[Number(el.dataset.sp)].page_number = Number(el.value) || 1; }));
    listHost.querySelectorAll("[data-rm]").forEach((el) => el.addEventListener("click", () => { signers.splice(Number(el.dataset.rm), 1); renderSigners(); }));
  }

  root.querySelector("#rq-add-signer").addEventListener("click", () => {
    signers.push({ name: `Signer ${signers.length + 1}`, email: "", page_number: 1, x_norm: 0.1, y_norm: 0.65 - signers.length * 0.12, w_norm: 0.25, h_norm: 0.1 });
    renderSigners();
  });

  async function showRequestMonitor(requestId) {
    const res = await fetch(`/api/sign/requests/${encodeURIComponent(requestId)}`);
    const req = await res.json();
    const base = window.location.origin;
    statusHost.innerHTML = `
      <div class="result-card">
        <div style="display:flex;justify-content:space-between;align-items:center;">
          <strong>Request ${escapeHtml(req.request_id)} · Status: ${escapeHtml(req.status.toUpperCase())}</strong>
          <div>
            <button type="button" class="btn btn-secondary btn-sm" id="rq-refresh">Refresh</button>
            <a class="btn btn-primary btn-sm" href="/api/sign/requests/${encodeURIComponent(req.request_id)}/download">Download Current PDF</a>
          </div>
        </div>
        <div style="font-size:11.5px;color:var(--text-muted);margin:6px 0;">SHA-256: <code>${escapeHtml(req.sha256_current)}</code></div>
        ${req.signers
          .map((s) => {
            const url = `${base}/#/sign-portal/${s.signer_token}`;
            return `
              <div class="file-row" style="margin-top:6px;">
                <div><strong>${escapeHtml(s.name)}</strong> (${escapeHtml(s.status)}) — Page ${s.page_number}</div>
                <div style="display:flex;gap:6px;">
                  <a class="btn btn-secondary btn-sm" href="${escapeHtml(url)}">Open Sign Link</a>
                </div>
              </div>`;
          })
          .join("")}
      </div>
    `;
    statusHost.querySelector("#rq-refresh").addEventListener("click", () => showRequestMonitor(requestId));
  }

  root.querySelector("#rq-create-btn").addEventListener("click", async () => {
    if (!file) return showToast("Select a PDF first.", "error");
    const fd = new FormData();
    fd.append("file", file);
    fd.append("title", root.querySelector("#rq-title").value || file.name);
    fd.append("signers_json", JSON.stringify(signers));
    try {
      const created = await postFormJson("/api/sign/requests", fd);
      showToast("Signing request created!", "success");
      showRequestMonitor(created.request_id);
    } catch (err) {
      showToast(err.message, "error");
    }
  });

  renderSigners();
}

export async function renderSignerPortal(root, token) {
  root.innerHTML = `<div class="card" style="max-width:860px;margin:20px auto;">Loading signing portal...</div>`;
  try {
    const res = await fetch(`/api/sign/signer/${encodeURIComponent(token)}`);
    const data = await res.json();
    if (!res.ok) throw new Error(data.detail || "Invalid signing link.");
    const { signer, request } = data;

    root.innerHTML = `
      <div class="card" style="max-width:860px;margin:20px auto;">
        <h2 style="margin-top:0;">Sign Document: ${escapeHtml(request.title)}</h2>
        <p style="font-size:13px;color:var(--text-muted);">
          Signer: <strong>${escapeHtml(signer.name)}</strong> · Target Page: ${signer.page_number} · Status: <strong>${escapeHtml(signer.status)}</strong>
        </p>
        <iframe src="/api/sign/signer/${encodeURIComponent(token)}/pdf" style="width:100%;height:420px;border:1px solid var(--border);border-radius:8px;margin-bottom:14px;"></iframe>
        ${
          signer.status === "signed"
            ? `<div class="result-card">You have already signed this document.</div>`
            : `
              <div class="form-label">Draw Your Signature</div>
              <canvas id="sp-pad" class="sig-pad-canvas" width="420" height="140" style="max-width:420px;"></canvas>
              <div style="display:flex;gap:8px;margin-top:8px;">
                <button type="button" class="btn btn-secondary btn-sm" id="sp-clear">Clear</button>
                <button type="button" class="btn btn-primary btn-sm" id="sp-submit">Complete &amp; Sign PDF</button>
              </div>
            `
        }
      </div>
    `;
    const pad = root.querySelector("#sp-pad");
    if (pad) {
      const ctx = pad.getContext("2d");
      ctx.lineWidth = 2.6;
      ctx.lineCap = "round";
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
      root.querySelector("#sp-clear").addEventListener("click", () => ctx.clearRect(0, 0, pad.width, pad.height));
      root.querySelector("#sp-submit").addEventListener("click", async () => {
        const fd = new FormData();
        fd.append("signature_data_url", pad.toDataURL("image/png"));
        try {
          await postFormJson(`/api/sign/signer/${encodeURIComponent(token)}/submit`, fd);
          showToast("Signature submitted!", "success");
          renderSignerPortal(root, token);
        } catch (err) {
          showToast(err.message, "error");
        }
      });
    }
  } catch (err) {
    root.innerHTML = `<div class="card" style="max-width:600px;margin:20px auto;"><h3>Signing Error</h3><p>${escapeHtml(err.message)}</p></div>`;
  }
}
