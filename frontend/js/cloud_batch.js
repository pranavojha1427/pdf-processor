/**
 * Client-side large-PDF page batching & output stitching so multi-page files > 3.5 MB
 * bypass Vercel's 4.5 MB Serverless payload cap cleanly without losing pages.
 */

let _vendorReadyPromise = null;

function loadScriptOnce(src) {
  return new Promise((resolve, reject) => {
    const existing = document.querySelector(`script[src="${src}"]`);
    if (existing) {
      if (existing.dataset.loaded === "1") return resolve();
      existing.addEventListener("load", () => resolve(), { once: true });
      existing.addEventListener("error", () => reject(new Error(`Failed to load ${src}`)), { once: true });
      return;
    }
    const s = document.createElement("script");
    s.src = src;
    s.async = true;
    s.onload = () => {
      s.dataset.loaded = "1";
      resolve();
    };
    s.onerror = () => reject(new Error(`Failed to load ${src}`));
    document.head.appendChild(s);
  });
}

export async function ensurePdfLibAndZip() {
  if (window.PDFLib && window.fflate) return;
  if (!_vendorReadyPromise) {
    _vendorReadyPromise = Promise.all([
      loadScriptOnce("/js/vendor/pdf-lib.min.js"),
      loadScriptOnce("/js/vendor/fflate.min.js"),
    ]);
  }
  await _vendorReadyPromise;
}

const ensureVendors = ensurePdfLibAndZip;

export async function splitPdfFileIntoBatches(file, maxBatchBytes = 3_200_000, onProgress = null) {
  await ensureVendors();
  const { PDFDocument } = window.PDFLib;
  const raw = await file.arrayBuffer();
  let srcDoc;
  try {
    srcDoc = await PDFDocument.load(raw);
  } catch {
    throw new Error("NEEDS_BLOB_RELAY");
  }
  const totalPages = srcDoc.getPageCount();
  if (totalPages <= 1) {
    throw new Error("NEEDS_BLOB_RELAY");
  }

  const avgBytesPerPage = Math.max(50_000, raw.byteLength / totalPages);
  const batches = [];
  let cursor = 0;

  while (cursor < totalPages) {
    let take = Math.max(1, Math.min(totalPages - cursor, Math.floor((maxBatchBytes * 0.85) / avgBytesPerPage)));
    let savedBytes = null;

    while (take >= 1) {
      const subDoc = await PDFDocument.create();
      const idxs = Array.from({ length: take }, (_, i) => cursor + i);
      const copied = await subDoc.copyPages(srcDoc, idxs);
      copied.forEach((p) => subDoc.addPage(p));
      savedBytes = await subDoc.save({ useObjectStreams: true });
      if (savedBytes.byteLength <= maxBatchBytes || take === 1) {
        break;
      }
      take = Math.max(1, Math.floor(take * 0.65));
    }

    if (savedBytes.byteLength > 3_750_000) {
      throw new Error("NEEDS_BLOB_RELAY");
    }

    const blob = new Blob([savedBytes], { type: "application/pdf" });
    batches.push(new File([blob], `${file.name.replace(/\.pdf$/i, "")}_part${batches.length + 1}.pdf`, { type: "application/pdf" }));
    cursor += take;
    if (onProgress) onProgress({ stage: "split", donePages: cursor, totalPages });
  }

  return batches;
}

export async function mergeDocxBlobs(blobs) {
  await ensureVendors();
  const { unzipSync, zipSync, strFromU8, strToU8 } = window.fflate;
  const parser = new DOMParser();
  const serializer = new XMLSerializer();

  const NS_W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main";
  const NS_R = "http://schemas.openxmlformats.org/officeDocument/2006/relationships";
  const NS_WP = "http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing";
  const NS_REL = "http://schemas.openxmlformats.org/package/2006/relationships";

  const firstFiles = unzipSync(new Uint8Array(await blobs[0].arrayBuffer()));
  if (blobs.length === 1) return blobs[0];

  const mergedZip = {};
  for (const [k, v] of Object.entries(firstFiles)) {
    if (k !== "word/document.xml" && k !== "word/_rels/document.xml.rels" && !k.startsWith("word/media/")) {
      mergedZip[k] = v;
    }
  }

  const baseDoc = parser.parseFromString(strFromU8(firstFiles["word/document.xml"]), "application/xml");
  const baseBody = baseDoc.getElementsByTagNameNS(NS_W, "body")[0];
  let finalSectPr = null;
  for (let i = baseBody.childNodes.length - 1; i >= 0; i--) {
    const ch = baseBody.childNodes[i];
    if (ch.localName === "sectPr") {
      finalSectPr = ch.cloneNode(true);
      baseBody.removeChild(ch);
      break;
    }
  }
  while (baseBody.firstChild) baseBody.removeChild(baseBody.firstChild);

  const relDoc = parser.parseFromString(strFromU8(firstFiles["word/_rels/document.xml.rels"]), "application/xml");
  const relRoot = relDoc.documentElement;
  while (relRoot.firstChild) relRoot.removeChild(relRoot.firstChild);

  let globalRelId = 1;
  let globalMediaId = 1;
  let globalDocPrId = 1;

  for (let bi = 0; bi < blobs.length; bi++) {
    const files = bi === 0 ? firstFiles : unzipSync(new Uint8Array(await blobs[bi].arrayBuffer()));
    const chunkRelDoc = parser.parseFromString(strFromU8(files["word/_rels/document.xml.rels"]), "application/xml");
    const idMap = {};

    for (const relEl of Array.from(chunkRelDoc.getElementsByTagNameNS(NS_REL, "Relationship"))) {
      const oldId = relEl.getAttribute("Id") || "";
      const type = relEl.getAttribute("Type") || "";
      const target = relEl.getAttribute("Target") || "";
      if (target === "styles.xml") {
        if (bi === 0) {
          const newRel = relDoc.createElementNS(NS_REL, "Relationship");
          newRel.setAttribute("Id", oldId);
          newRel.setAttribute("Type", type);
          newRel.setAttribute("Target", target);
          relRoot.appendChild(newRel);
        }
        idMap[oldId] = oldId;
        continue;
      }

      const newRelId = `rIdBatch${globalRelId++}`;
      idMap[oldId] = newRelId;
      let newTarget = target;
      const srcMediaPath = target.startsWith("word/") ? target : `word/${target}`;
      if (files[srcMediaPath]) {
        const ext = srcMediaPath.includes(".") ? srcMediaPath.split(".").pop() : "bin";
        newTarget = `media/img_batch_${globalMediaId++}.${ext}`;
        mergedZip[`word/${newTarget}`] = files[srcMediaPath];
      }
      const newRel = relDoc.createElementNS(NS_REL, "Relationship");
      newRel.setAttribute("Id", newRelId);
      newRel.setAttribute("Type", type);
      newRel.setAttribute("Target", newTarget);
      relRoot.appendChild(newRel);
    }

    const chunkDoc = parser.parseFromString(strFromU8(files["word/document.xml"]), "application/xml");
    const chunkBody = chunkDoc.getElementsByTagNameNS(NS_W, "body")[0];

    if (bi > 0) {
      const pbP = baseDoc.createElementNS(NS_W, "w:p");
      const pbR = baseDoc.createElementNS(NS_W, "w:r");
      const pbBr = baseDoc.createElementNS(NS_W, "w:br");
      pbBr.setAttributeNS(NS_W, "w:type", "page");
      pbR.appendChild(pbBr);
      pbP.appendChild(pbR);
      baseBody.appendChild(pbP);
    }

    for (const ch of Array.from(chunkBody.childNodes)) {
      if (ch.nodeType !== 1) continue;
      if (ch.localName === "sectPr") {
        finalSectPr = baseDoc.importNode(ch, true);
        continue;
      }
      const imported = baseDoc.importNode(ch, true);
      const els = [imported, ...Array.from(imported.getElementsByTagName("*"))];
      for (const el of els) {
        for (const attr of Array.from(el.attributes || [])) {
          if (
            (attr.namespaceURI === NS_R || attr.name.startsWith("r:")) &&
            idMap[attr.value]
          ) {
            attr.value = idMap[attr.value];
          }
        }
      }
      const docPrs = imported.getElementsByTagNameNS ? imported.getElementsByTagNameNS(NS_WP, "docPr") : [];
      for (const dp of Array.from(docPrs)) {
        dp.setAttribute("id", String(globalDocPrId++));
      }
      baseBody.appendChild(imported);
    }
  }

  if (finalSectPr) baseBody.appendChild(finalSectPr);
  mergedZip["word/document.xml"] = strToU8(serializer.serializeToString(baseDoc));
  mergedZip["word/_rels/document.xml.rels"] = strToU8(serializer.serializeToString(relDoc));

  const outBytes = zipSync(mergedZip, { level: 6 });
  return new Blob([outBytes], {
    type: "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
  });
}

export async function mergePdfBlobs(blobs) {
  await ensureVendors();
  const { PDFDocument } = window.PDFLib;
  const outDoc = await PDFDocument.create();
  for (const b of blobs) {
    const src = await PDFDocument.load(await b.arrayBuffer(), { ignoreEncryption: true });
    const pages = await outDoc.copyPages(src, src.getPageIndices());
    pages.forEach((p) => outDoc.addPage(p));
  }
  const bytes = await outDoc.save({ useObjectStreams: true });
  return new Blob([bytes], { type: "application/pdf" });
}

export async function mergeZipBlobs(blobs) {
  await ensureVendors();
  const { unzipSync, zipSync } = window.fflate;
  const out = {};
  let idx = 1;
  for (const b of blobs) {
    const bytes = new Uint8Array(await b.arrayBuffer());
    const isZip = bytes.length >= 2 && bytes[0] === 0x50 && bytes[1] === 0x4b;
    if (!isZip) {
      const ext = b.type.includes("png") ? "png" : "jpg";
      out[`page_${String(idx++).padStart(3, "0")}.${ext}`] = bytes;
      continue;
    }
    const entries = unzipSync(bytes);
    for (const [name, data] of Object.entries(entries)) {
      const ext = name.includes(".") ? name.split(".").pop() : "jpg";
      out[`page_${String(idx++).padStart(3, "0")}.${ext}`] = data;
    }
  }
  return new Blob([zipSync(out, { level: 3 })], { type: "application/zip" });
}

export async function mergeTxtBlobs(blobs) {
  const parts = [];
  for (const b of blobs) {
    parts.push(await b.text());
  }
  return new Blob([parts.join("\n\n--- Page Break ---\n\n")], { type: "text/plain;charset=utf-8" });
}
