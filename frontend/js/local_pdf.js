/**
 * Client-side 150 MB+ PDF preview, inspection, search, organize, and crop engine
 * powered by vendored pdf.js + pdf-lib + fflate (zero server uploads required).
 */

import { ensurePdfLibAndZip } from "./cloud_batch.js?v=20261213f";

let _pdfjsPromise = null;
const _sessions = new Map();

async function ensurePdfJs() {
  if (!_pdfjsPromise) {
    _pdfjsPromise = import("/js/vendor/pdf.min.mjs").then((lib) => {
      lib.GlobalWorkerOptions.workerSrc = "/js/vendor/pdf.worker.min.mjs";
      return lib;
    });
  }
  return _pdfjsPromise;
}

export function isLocalSessionId(sessionId) {
  return typeof sessionId === "string" && sessionId.startsWith("local_");
}

export function releaseLocalPdfSession(sessionId) {
  const s = _sessions.get(sessionId);
  if (!s) return;
  for (const url of s.thumbCache.values()) {
    try { URL.revokeObjectURL(url); } catch {}
  }
  if (s.objectUrl) {
    try { URL.revokeObjectURL(s.objectUrl); } catch {}
  }
  try { s.pdfDoc?.destroy(); } catch {}
  _sessions.delete(sessionId);
}

async function resolveOutlineEntries(pdfDoc, items, level = 1, acc = []) {
  if (!Array.isArray(items) || acc.length >= 120) return acc;
  for (const item of items) {
    if (acc.length >= 120) break;
    let pageNum = 1;
    try {
      let dest = item.dest;
      if (typeof dest === "string") dest = await pdfDoc.getDestination(dest);
      if (Array.isArray(dest) && dest[0]) {
        const idx = await pdfDoc.getPageIndex(dest[0]);
        pageNum = idx + 1;
      }
    } catch {}
    acc.push({ level, title: String(item.title || "Section").slice(0, 120), page: pageNum });
    if (item.items?.length) {
      await resolveOutlineEntries(pdfDoc, item.items, level + 1, acc);
    }
  }
  return acc;
}

export async function loadLocalPdfSession(file, password = "") {
  const pdfjs = await ensurePdfJs();
  const objectUrl = URL.createObjectURL(file);
  const loadingTask = pdfjs.getDocument({
    url: objectUrl,
    password: password || undefined,
    disableRange: false,
    disableStream: false,
  });

  let pdfDoc;
  try {
    pdfDoc = await loadingTask.promise;
  } catch (err) {
    try { URL.revokeObjectURL(objectUrl); } catch {}
    const msg = (err?.message || "").toLowerCase();
    if (err?.name === "PasswordException" || msg.includes("password")) {
      throw new Error("PDF is password-protected. Provide the password to inspect it.");
    }
    throw err;
  }

  const pageCount = pdfDoc.numPages;
  const pages = [];
  // Probe page 1 size immediately; for very large page counts avoid stalling UI opening 500 pages
  const probeLimit = Math.min(pageCount, 30);
  let fallbackW = 595;
  let fallbackH = 842;
  for (let i = 1; i <= pageCount; i++) {
    if (i <= probeLimit) {
      const p = await pdfDoc.getPage(i);
      const vp = p.getViewport({ scale: 1 });
      fallbackW = Math.round(vp.width * 100) / 100;
      fallbackH = Math.round(vp.height * 100) / 100;
      pages.push({ page_number: i, width_pt: fallbackW, height_pt: fallbackH, rotation: p.rotate || 0 });
    } else {
      pages.push({ page_number: i, width_pt: fallbackW, height_pt: fallbackH, rotation: 0 });
    }
  }

  let toc = [];
  try {
    const outline = await pdfDoc.getOutline();
    if (outline) toc = await resolveOutlineEntries(pdfDoc, outline);
  } catch {}

  let metaInfo = {};
  try {
    const m = await pdfDoc.getMetadata();
    metaInfo = m?.info || {};
  } catch {}

  const sessionId = `local_${Date.now().toString(36)}_${Math.random().toString(36).slice(2, 8)}`;
  _sessions.set(sessionId, {
    file,
    objectUrl,
    pdfDoc,
    pageCount,
    thumbCache: new Map(),
    inflight: new Map(),
  });

  return {
    session_id: sessionId,
    filename: file.name,
    page_count: pageCount,
    pages,
    toc,
    metadata: metaInfo,
    isLocal: true,
  };
}

export function getLocalRawPdfUrl(sessionId) {
  return _sessions.get(sessionId)?.objectUrl || "";
}

export async function renderLocalPageUrl(sessionId, pageNumber, dpi = 120) {
  const session = _sessions.get(sessionId);
  if (!session) throw new Error("Local PDF session not found.");
  const clampedDpi = Math.max(48, Math.min(220, Number(dpi) || 120));
  const key = `${pageNumber}_${clampedDpi}`;
  if (session.thumbCache.has(key)) return session.thumbCache.get(key);
  if (session.inflight.has(key)) return session.inflight.get(key);

  const job = (async () => {
    const page = await session.pdfDoc.getPage(pageNumber);
    const vp = page.getViewport({ scale: clampedDpi / 72 });
    const canvas = document.createElement("canvas");
    canvas.width = Math.max(1, Math.round(vp.width));
    canvas.height = Math.max(1, Math.round(vp.height));
    const ctx = canvas.getContext("2d", { alpha: false });
    ctx.fillStyle = "#ffffff";
    ctx.fillRect(0, 0, canvas.width, canvas.height);
    await page.render({ canvasContext: ctx, viewport: vp }).promise;

    const mime = clampedDpi <= 96 ? "image/jpeg" : "image/png";
    const quality = clampedDpi <= 96 ? 0.84 : undefined;
    const blob = await new Promise((resolve) => canvas.toBlob(resolve, mime, quality));
    canvas.width = 0;
    canvas.height = 0;
    const url = URL.createObjectURL(blob);
    session.thumbCache.set(key, url);
    session.inflight.delete(key);
    return url;
  })();

  session.inflight.set(key, job);
  return job;
}

export async function inspectLocalPage(sessionId, pageNumber) {
  const session = _sessions.get(sessionId);
  if (!session) throw new Error("Local PDF session not found.");
  const pdfjs = await ensurePdfJs();
  const page = await session.pdfDoc.getPage(pageNumber);
  const vp = page.getViewport({ scale: 1 });
  const w = Math.max(vp.width, 1);
  const h = Math.max(vp.height, 1);

  const lines = [];
  try {
    const tc = await page.getTextContent();
    const rowBuckets = [];
    for (const item of tc.items || []) {
      const txt = String(item.str || "");
      if (!txt.trim()) continue;
      const m = pdfjs.Util.transform(vp.transform, item.transform);
      const x = m[4];
      const baseY = m[5];
      const itemH = Math.max(6, Math.hypot(m[2], m[3]) || item.height || 11);
      const itemW = Math.max(4, item.width || txt.length * itemH * 0.5);
      const x0 = Math.max(0, Math.min(1, x / w));
      const y1 = Math.max(0, Math.min(1, baseY / h));
      const y0 = Math.max(0, Math.min(1, (baseY - itemH) / h));
      const x1 = Math.max(x0, Math.min(1, (x + itemW) / w));

      const prev = rowBuckets[rowBuckets.length - 1];
      if (prev && Math.abs(prev.yBase - baseY) <= itemH * 0.55) {
        prev.text += (prev.text.endsWith(" ") || txt.startsWith(" ") ? "" : " ") + txt;
        prev.x0 = Math.min(prev.x0, x0);
        prev.y0 = Math.min(prev.y0, y0);
        prev.x1 = Math.max(prev.x1, x1);
        prev.y1 = Math.max(prev.y1, y1);
      } else {
        rowBuckets.push({ text: txt, yBase: baseY, x0, y0, x1, y1 });
      }
    }
    for (const b of rowBuckets) {
      lines.push({
        text: b.text.trim(),
        bbox_norm: [b.x0, b.y0, b.x1, b.y1].map((v) => Math.round(v * 100000) / 100000),
      });
    }
  } catch {}

  const widgets = [];
  try {
    const annots = await page.getAnnotations();
    for (const a of annots || []) {
      if (a.subtype !== "Widget" || !Array.isArray(a.rect) || a.rect.length !== 4) continue;
      const vr = vp.convertToViewportRectangle(a.rect);
      const x0 = Math.max(0, Math.min(1, Math.min(vr[0], vr[2]) / w));
      const x1 = Math.max(x0, Math.min(1, Math.max(vr[0], vr[2]) / w));
      const y0 = Math.max(0, Math.min(1, Math.min(vr[1], vr[3]) / h));
      const y1 = Math.max(y0, Math.min(1, Math.max(vr[1], vr[3]) / h));
      const isCheck = a.fieldType === "Btn" && a.checkBox;
      widgets.push({
        field_name: a.fieldName || `field_${widgets.length + 1}`,
        field_label: a.alternativeText || a.fieldName || `Field ${widgets.length + 1}`,
        field_type: isCheck ? "CheckBox" : "Text",
        value: a.fieldValue ?? "",
        choice_values: Array.isArray(a.options) ? a.options.map((o) => o.displayValue || o.exportValue) : [],
        bbox_norm: [x0, y0, x1, y1].map((v) => Math.round(v * 100000) / 100000),
      });
    }
  } catch {}

  return {
    page_number: pageNumber,
    width_pt: Math.round(w * 100) / 100,
    height_pt: Math.round(h * 100) / 100,
    lines,
    widgets,
  };
}

export async function searchLocalSession(sessionId, query) {
  const q = String(query || "").trim().toLowerCase();
  if (!q) return [];
  const session = _sessions.get(sessionId);
  if (!session) return [];
  const hits = [];
  for (let pno = 1; pno <= session.pageCount; pno++) {
    const info = await inspectLocalPage(sessionId, pno);
    const rects = [];
    for (const line of info.lines) {
      if (line.text.toLowerCase().includes(q)) {
        rects.push(line.bbox_norm);
      }
    }
    if (rects.length) {
      hits.push({ page_number: pno, count: rects.length, rects_norm: rects });
    }
  }
  return hits;
}

export function parsePageSpec(spec, maxPage) {
  const cleaned = String(spec || "").trim();
  if (!cleaned) return [];
  const out = [];
  const seen = new Set();
  for (const part of cleaned.split(",")) {
    const token = part.trim().toLowerCase();
    if (!token) continue;
    if (token.includes("-")) {
      const [rawA, rawB] = token.split("-", 2).map((s) => s.trim());
      const start = rawA === "end" ? maxPage : parseInt(rawA, 10);
      const end = rawB === "end" ? maxPage : parseInt(rawB, 10);
      if (Number.isNaN(start) || Number.isNaN(end)) {
        throw new Error(`Invalid page range '${part}'.`);
      }
      const step = start <= end ? 1 : -1;
      for (let p = start; step > 0 ? p <= end : p >= end; p += step) {
        if (p < 1 || p > maxPage) throw new Error(`Page ${p} out of range (1-${maxPage}).`);
        if (!seen.has(p)) {
          seen.add(p);
          out.push(p);
        }
      }
    } else {
      const p = token === "end" ? maxPage : parseInt(token, 10);
      if (Number.isNaN(p) || p < 1 || p > maxPage) {
        throw new Error(`Invalid page '${part}' (valid: 1-${maxPage}).`);
      }
      if (!seen.has(p)) {
        seen.add(p);
        out.push(p);
      }
    }
  }
  return out;
}

async function loadPdfLibDoc(file) {
  await ensurePdfLibAndZip();
  const { PDFDocument, degrees } = window.PDFLib;
  const bytes = await file.arrayBuffer();
  try {
    const doc = await PDFDocument.load(bytes);
    return { doc, PDFDocument, degrees };
  } catch (err) {
    const msg = (err?.message || "").toLowerCase();
    if (msg.includes("encrypt") || msg.includes("password")) {
      throw new Error("ENCRYPTED_NEEDS_SERVER");
    }
    throw err;
  }
}

export async function localOrganizePlan(files, plan) {
  await ensurePdfLibAndZip();
  const { PDFDocument, degrees } = window.PDFLib;
  const loaded = [];
  for (const f of files) {
    const { doc } = await loadPdfLibDoc(f);
    loaded.push(doc);
  }
  const outDoc = await PDFDocument.create();
  for (const item of plan) {
    if (item.blank) {
      outDoc.addPage([Number(item.width) || 595, Number(item.height) || 842]);
      continue;
    }
    const srcDoc = loaded[item.sourceIndex];
    if (!srcDoc) continue;
    const pIdx = Number(item.pageNumber) - 1;
    if (pIdx < 0 || pIdx >= srcDoc.getPageCount()) continue;
    const [copied] = await outDoc.copyPages(srcDoc, [pIdx]);
    const extraRot = Number(item.rotation || 0);
    if (extraRot) {
      const curAngle = copied.getRotation()?.angle || 0;
      copied.setRotation(degrees((curAngle + extraRot) % 360));
    }
    outDoc.addPage(copied);
  }
  const outBytes = await outDoc.save({ useObjectStreams: true });
  return {
    blob: new Blob([outBytes], { type: "application/pdf" }),
    filename: "organized.pdf",
    headers: {},
  };
}

export async function localSplitPdf(file, mode, { chunkSize = 1, ranges = "" } = {}) {
  const { doc: srcDoc, PDFDocument } = await loadPdfLibDoc(file);
  const total = srcDoc.getPageCount();
  const stem = file.name.replace(/\.pdf$/i, "");
  let groups = [];

  if (mode === "single_pages") {
    groups = Array.from({ length: total }, (_, i) => [i + 1]);
  } else if (mode === "every_n") {
    const n = Math.max(1, parseInt(chunkSize, 10) || 1);
    for (let i = 1; i <= total; i += n) {
      const g = [];
      for (let k = i; k < Math.min(total + 1, i + n); k++) g.push(k);
      groups.push(g);
    }
  } else if (mode === "ranges") {
    const rawParts = String(ranges || "").split(";").map((s) => s.trim()).filter(Boolean);
    if (!rawParts.length) throw new Error("Provide range groups separated by ';' (e.g. 1-3; 4-end).");
    groups = rawParts.map((part) => parsePageSpec(part, total));
  } else {
    throw new Error(`Unsupported split mode '${mode}'.`);
  }

  const zipMap = {};
  for (let gi = 0; gi < groups.length; gi++) {
    const subDoc = await PDFDocument.create();
    const copied = await subDoc.copyPages(srcDoc, groups[gi].map((p) => p - 1));
    copied.forEach((p) => subDoc.addPage(p));
    const bytes = await subDoc.save({ useObjectStreams: true });
    if (groups.length === 1) {
      return {
        blob: new Blob([bytes], { type: "application/pdf" }),
        filename: `${stem}_part1.pdf`,
        headers: {},
      };
    }
    zipMap[`${stem}_part${String(gi + 1).padStart(3, "0")}.pdf`] = new Uint8Array(bytes);
  }

  const zipped = window.fflate.zipSync(zipMap, { level: 1 });
  return {
    blob: new Blob([zipped], { type: "application/zip" }),
    filename: `${stem}_split.zip`,
    headers: {},
  };
}

export async function localExtractPages(file, pagesSpec, separate = false) {
  const { doc: srcDoc, PDFDocument } = await loadPdfLibDoc(file);
  const total = srcDoc.getPageCount();
  const nums = parsePageSpec(pagesSpec, total);
  if (!nums.length) throw new Error("No valid pages selected for extraction.");
  const stem = file.name.replace(/\.pdf$/i, "");

  if (separate) {
    const zipMap = {};
    for (const pno of nums) {
      const subDoc = await PDFDocument.create();
      const [copied] = await subDoc.copyPages(srcDoc, [pno - 1]);
      subDoc.addPage(copied);
      zipMap[`${stem}_page_${String(pno).padStart(3, "0")}.pdf`] = new Uint8Array(
        await subDoc.save({ useObjectStreams: true })
      );
    }
    const zipped = window.fflate.zipSync(zipMap, { level: 1 });
    return {
      blob: new Blob([zipped], { type: "application/zip" }),
      filename: `${stem}_extracted.zip`,
      headers: {},
    };
  }

  const outDoc = await PDFDocument.create();
  const copied = await outDoc.copyPages(srcDoc, nums.map((n) => n - 1));
  copied.forEach((p) => outDoc.addPage(p));
  const outBytes = await outDoc.save({ useObjectStreams: true });
  return {
    blob: new Blob([outBytes], { type: "application/pdf" }),
    filename: `${stem}_extracted.pdf`,
    headers: {},
  };
}

export async function localDeletePages(file, pagesSpec) {
  const { doc: srcDoc, PDFDocument } = await loadPdfLibDoc(file);
  const total = srcDoc.getPageCount();
  const dropSet = new Set(parsePageSpec(pagesSpec, total));
  const keepIndices = [];
  for (let i = 1; i <= total; i++) {
    if (!dropSet.has(i)) keepIndices.push(i - 1);
  }
  if (!keepIndices.length) throw new Error("Cannot delete every page of the document.");
  const outDoc = await PDFDocument.create();
  const copied = await outDoc.copyPages(srcDoc, keepIndices);
  copied.forEach((p) => outDoc.addPage(p));
  const outBytes = await outDoc.save({ useObjectStreams: true });
  const stem = file.name.replace(/\.pdf$/i, "");
  return {
    blob: new Blob([outBytes], { type: "application/pdf" }),
    filename: `${stem}_edited.pdf`,
    headers: {},
  };
}

export async function localCropPdf(file, cropNorm, applyTo = "all", pagesSpec = "") {
  const { doc } = await loadPdfLibDoc(file);
  const [nx0, ny0, nx1, ny1] = cropNorm;
  const total = doc.getPageCount();
  let targetSet;
  if (applyTo === "odd") {
    targetSet = new Set(Array.from({ length: total }, (_, i) => i + 1).filter((n) => n % 2 === 1));
  } else if (applyTo === "even") {
    targetSet = new Set(Array.from({ length: total }, (_, i) => i + 1).filter((n) => n % 2 === 0));
  } else if (applyTo === "custom") {
    targetSet = new Set(parsePageSpec(pagesSpec, total));
  } else {
    targetSet = new Set(Array.from({ length: total }, (_, i) => i + 1));
  }

  for (let i = 0; i < total; i++) {
    if (!targetSet.has(i + 1)) continue;
    const page = doc.getPage(i);
    const box = page.getCropBox() || page.getMediaBox();
    const x = box.x + nx0 * box.width;
    const w = Math.max(10, (nx1 - nx0) * box.width);
    const h = Math.max(10, (ny1 - ny0) * box.height);
    const y = box.y + (1 - ny1) * box.height;
    page.setCropBox(x, y, w, h);
    page.setMediaBox(x, y, w, h);
  }

  const outBytes = await doc.save({ useObjectStreams: true });
  const stem = file.name.replace(/\.pdf$/i, "");
  return {
    blob: new Blob([outBytes], { type: "application/pdf" }),
    filename: `${stem}_cropped.pdf`,
    headers: {},
  };
}

export async function localImagesToPdf(files, pageSize = "fit", orientation = "auto", marginPt = 20) {
  await ensurePdfLibAndZip();
  const { PDFDocument } = window.PDFLib;
  const outDoc = await PDFDocument.create();

  for (const f of files) {
    let embeddedImg;
    const low = f.name.toLowerCase();
    if (low.endsWith(".jpg") || low.endsWith(".jpeg")) {
      embeddedImg = await outDoc.embedJpg(await f.arrayBuffer());
    } else if (low.endsWith(".png")) {
      embeddedImg = await outDoc.embedPng(await f.arrayBuffer());
    } else {
      // Transcode WebP/BMP cleanly via canvas -> JPEG in-browser
      const bmp = await createImageBitmap(f);
      const canvas = document.createElement("canvas");
      canvas.width = bmp.width;
      canvas.height = bmp.height;
      const ctx = canvas.getContext("2d", { alpha: false });
      ctx.fillStyle = "#ffffff";
      ctx.fillRect(0, 0, canvas.width, canvas.height);
      ctx.drawImage(bmp, 0, 0);
      bmp.close();
      const jpgBlob = await new Promise((resolve) => canvas.toBlob(resolve, "image/jpeg", 0.92));
      canvas.width = 0;
      canvas.height = 0;
      embeddedImg = await outDoc.embedJpg(await jpgBlob.arrayBuffer());
    }

    const iw = embeddedImg.width;
    const ih = embeddedImg.height;
    let pw = iw;
    let ph = ih;
    let pad = 0;
    if (pageSize === "a4" || pageSize === "letter") {
      const baseW = pageSize === "a4" ? 595.28 : 612;
      const baseH = pageSize === "a4" ? 841.89 : 792;
      const isLand = orientation === "landscape" || (orientation === "auto" && iw > ih);
      pw = isLand ? baseH : baseW;
      ph = isLand ? baseW : baseH;
      pad = marginPt;
    }

    const page = outDoc.addPage([pw, ph]);
    const availW = Math.max(10, pw - pad * 2);
    const availH = Math.max(10, ph - pad * 2);
    const scale = Math.min(availW / iw, availH / ih);
    const drawW = iw * scale;
    const drawH = ih * scale;
    page.drawImage(embeddedImg, {
      x: (pw - drawW) / 2,
      y: (ph - drawH) / 2,
      width: drawW,
      height: drawH,
    });
  }

  const outBytes = await outDoc.save({ useObjectStreams: true });
  return {
    blob: new Blob([outBytes], { type: "application/pdf" }),
    filename: "images.pdf",
    headers: {},
  };
}
