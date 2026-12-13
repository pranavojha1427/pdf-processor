/**
 * Complete 50-tool catalog structured into the exact 7 columns and 15 groups
 * from the reference suite. The 5 AI tools are marked onHold: true per user direction.
 */

export const TOOL_COLUMNS = [
  {
    groups: [
      {
        title: "Compress",
        tools: [
          {
            slug: "compress-pdf",
            name: "Compress PDF",
            desc: "Reduce PDF size via image downsampling, font subsetting, and object stream compression.",
            workspace: "pipeline",
            endpoint: "/api/compress",
            accept: ".pdf",
            color: "#ef4444",
            glyph: "compress",
            options: [
              {
                key: "level",
                label: "Compression Level",
                type: "select",
                default: "recommended",
                choices: [
                  { value: "less", label: "Less compression (High quality, ~180 DPI)" },
                  { value: "recommended", label: "Recommended (Balanced, ~120 DPI)" },
                  { value: "extreme", label: "Extreme compression (Smallest size, ~72 DPI)" },
                ],
              },
            ],
          },
        ],
      },
      {
        title: "Convert",
        tools: [
          {
            slug: "pdf-converter",
            name: "PDF Converter",
            desc: "Universal converter: convert PDFs to Office/Images/PDF-A or convert any document to PDF.",
            workspace: "pipeline",
            endpoint: "/api/convert/auto",
            accept: ".pdf,.docx,.doc,.xlsx,.xls,.pptx,.ppt,.odt,.ods,.odp,.txt,.rtf,.html,.htm,.csv,.epub,.zip,.hwp,.hwpx,.pages,.jpg,.jpeg,.png,.webp",
            color: "#ef4444",
            glyph: "convert",
            options: [
              {
                key: "target_format",
                label: "Target Format (for PDF inputs; non-PDFs convert to PDF)",
                type: "select",
                default: "pdf",
                choices: [
                  { value: "pdf", label: "To PDF (when uploading Word/Image/CSV/HTML/etc.)" },
                  { value: "docx", label: "PDF to Word (.docx)" },
                  { value: "xlsx", label: "PDF to Excel (.xlsx)" },
                  { value: "pptx", label: "PDF to PowerPoint (.pptx)" },
                  { value: "jpg", label: "PDF to JPG" },
                  { value: "png", label: "PDF to PNG" },
                  { value: "pdfa", label: "PDF to PDF/A" },
                  { value: "txt", label: "PDF to Text (.txt)" },
                ],
              },
            ],
          },
          {
            slug: "pdf-ocr",
            name: "PDF OCR",
            desc: "Convert scanned PDFs into searchable documents or extract plain text.",
            workspace: "pipeline",
            endpoint: "/api/ocr",
            accept: ".pdf",
            color: "#ef4444",
            badgeText: "OCR",
            options: [
              {
                key: "output_mode",
                label: "Output Format",
                type: "select",
                default: "pdf",
                choices: [
                  { value: "pdf", label: "Searchable PDF (invisible text layer)" },
                  { value: "txt", label: "Plain Extracted Text (.txt)" },
                ],
              },
              {
                key: "dpi",
                label: "Recognition DPI",
                type: "select",
                default: "200",
                choices: [
                  { value: "150", label: "150 DPI (Fast)" },
                  { value: "200", label: "200 DPI (Balanced)" },
                  { value: "300", label: "300 DPI (High accuracy)" },
                ],
              },
              { key: "skip_existing_text", label: "Skip pages that already contain selectable text", type: "checkbox", default: true },
            ],
          },
          {
            slug: "pdf-to-pdfa",
            name: "PDF to PDF/A",
            desc: "Build archival PDF/A files with embedded sRGB ICC OutputIntent, XMP metadata, font subsetting, and flattened forms.",
            workspace: "pipeline",
            endpoint: "/api/convert/pdfa",
            accept: ".pdf",
            color: "#ef4444",
            badgeText: "PDF/A",
            optionalBinary: "ghostscript",
            options: [
              {
                key: "level",
                label: "Conformance Level",
                type: "select",
                default: "2b",
                choices: [
                  { value: "2b", label: "PDF/A-2b (Recommended)" },
                  { value: "1b", label: "PDF/A-1b (Legacy archival)" },
                ],
              },
            ],
          },
        ],
      },
      {
        title: "PDF to Image",
        tools: [
          {
            slug: "pdf-to-jpg",
            name: "PDF to JPG",
            desc: "Render PDF pages as crisp JPG images (single image or ZIP archive).",
            workspace: "pipeline",
            endpoint: "/api/images/pdf-to-jpg",
            accept: ".pdf",
            color: "#f59e0b",
            glyph: "image",
            options: [
              {
                key: "dpi",
                label: "Resolution",
                type: "select",
                default: "150",
                choices: [
                  { value: "72", label: "72 DPI (Web)" },
                  { value: "150", label: "150 DPI (Standard)" },
                  { value: "300", label: "300 DPI (Print)" },
                ],
              },
              { key: "pages_spec", label: "Page Range (blank = all)", type: "text", placeholder: "e.g. 1-3, 5" },
            ],
          },
          {
            slug: "pdf-to-png",
            name: "PDF to PNG",
            desc: "Export lossless PNG renders from every PDF page with optional transparent background.",
            workspace: "pipeline",
            endpoint: "/api/images/pdf-to-png",
            accept: ".pdf",
            color: "#f59e0b",
            badgeText: "PNG",
            options: [
              {
                key: "dpi",
                label: "Resolution",
                type: "select",
                default: "150",
                choices: [
                  { value: "72", label: "72 DPI" },
                  { value: "150", label: "150 DPI" },
                  { value: "300", label: "300 DPI" },
                ],
              },
              { key: "pages_spec", label: "Page Range (blank = all)", type: "text", placeholder: "e.g. 1-3" },
              { key: "transparent", label: "Transparent background (no white fill)", type: "checkbox", default: false },
            ],
          },
        ],
      },
      {
        title: "Image to PDF",
        tools: [
          {
            slug: "jpg-to-pdf",
            name: "JPG to PDF",
            desc: "Combine JPG, PNG, WebP, BMP, or TIFF images into one properly sized PDF.",
            workspace: "pipeline",
            endpoint: "/api/images/to-pdf",
            accept: ".jpg,.jpeg,.png,.webp,.bmp,.tif,.tiff",
            multiple: true,
            fieldName: "files",
            color: "#f59e0b",
            glyph: "image",
            options: [
              {
                key: "page_size",
                label: "Page Size",
                type: "select",
                default: "fit",
                choices: [
                  { value: "fit", label: "Fit to Image Dimensions" },
                  { value: "a4", label: "A4" },
                  { value: "letter", label: "US Letter" },
                ],
              },
              {
                key: "orientation",
                label: "Orientation",
                type: "select",
                default: "auto",
                choices: [
                  { value: "auto", label: "Auto" },
                  { value: "portrait", label: "Portrait" },
                  { value: "landscape", label: "Landscape" },
                ],
              },
            ],
          },
        ],
      },
    ],
  },
  {
    groups: [
      {
        title: "PDF to Office",
        tools: [
          {
            slug: "pdf-to-word",
            name: "PDF to Word",
            desc: "Convert PDF pages into editable .docx with preserved typography, tables, images, and layout.",
            workspace: "pipeline",
            endpoint: "/api/convert/pdf-to-word",
            accept: ".pdf",
            color: "#2563eb",
            badgeText: "W",
            options: [
              {
                key: "mode",
                label: "Layout Reconstruction",
                type: "select",
                default: "flow",
                choices: [
                  { value: "flow", label: "Smart Flow Layout — Editable Paragraphs, Tabs & Tables" },
                  { value: "exact", label: "Exact Page Layout — Positioned Text Boxes & Graphics" },
                ],
              },
              {
                key: "ocr",
                label: "Scanned Page OCR",
                type: "select",
                default: "auto",
                choices: [
                  { value: "auto", label: "Auto (Extract text from scanned pages)" },
                  { value: "off", label: "Off (Keep scanned pages as clean images)" },
                  { value: "on", label: "Force OCR (All pages)" },
                ],
              },
              {
                key: "enhance_scans",
                label: "Clean Scan Contrast (Brighten paper & sharpen ink)",
                type: "checkbox",
                default: false,
              },
            ],
          },
          {
            slug: "pdf-to-excel",
            name: "PDF to Excel",
            desc: "Extract PDF tables (with merged cells), metadata, and column-aligned data into .xlsx sheets.",
            workspace: "pipeline",
            endpoint: "/api/convert/pdf-to-excel",
            accept: ".pdf",
            color: "#16a34a",
            badgeText: "X",
            options: [
              {
                key: "mode",
                label: "Workbook Mode",
                type: "select",
                default: "smart",
                choices: [
                  { value: "smart", label: "Full Structured Sheets (Tables + Page Content)" },
                  { value: "tables_only", label: "Extracted Bordered Tables Only" },
                ],
              },
            ],
          },
          {
            slug: "pdf-to-ppt",
            name: "PDF to PPT",
            desc: "Convert PDF pages into editable PowerPoint (.pptx) slides with tables, graphics, and styled text.",
            workspace: "pipeline",
            endpoint: "/api/convert/pdf-to-ppt",
            accept: ".pdf",
            color: "#ea580c",
            badgeText: "P",
            options: [
              {
                key: "mode",
                label: "Conversion Mode",
                type: "select",
                default: "editable",
                choices: [
                  { value: "editable", label: "Editable Slides (Tables, Vector Art & Styled Text)" },
                  { value: "visual", label: "Exact Visual Slide Images" },
                ],
              },
            ],
          },
        ],
      },
      {
        title: "Office to PDF",
        tools: [
          {
            slug: "word-to-pdf",
            name: "Word to PDF",
            desc: "Convert Word (.docx, .doc) files into PDF.",
            workspace: "pipeline",
            endpoint: "/api/convert/office-to-pdf",
            accept: ".docx,.doc",
            color: "#2563eb",
            badgeText: "W",
          },
          {
            slug: "excel-to-pdf",
            name: "Excel to PDF",
            desc: "Convert Excel (.xlsx, .xls) workbooks into formatted PDF tables.",
            workspace: "pipeline",
            endpoint: "/api/convert/office-to-pdf",
            accept: ".xlsx,.xls",
            color: "#16a34a",
            badgeText: "X",
          },
          {
            slug: "ppt-to-pdf",
            name: "PPT to PDF",
            desc: "Convert PowerPoint (.pptx, .ppt) decks into paged PDFs.",
            workspace: "pipeline",
            endpoint: "/api/convert/office-to-pdf",
            accept: ".pptx,.ppt",
            color: "#ea580c",
            badgeText: "P",
          },
        ],
      },
      {
        title: "OpenOffice to PDF",
        tools: [
          {
            slug: "odt-to-pdf",
            name: "ODT to PDF",
            desc: "Convert OpenDocument Text (.odt) files to PDF.",
            workspace: "pipeline",
            endpoint: "/api/convert/office-to-pdf",
            accept: ".odt",
            color: "#2563eb",
            badgeText: "ODT",
          },
          {
            slug: "ods-to-pdf",
            name: "ODS to PDF",
            desc: "Convert OpenDocument Spreadsheets (.ods) to PDF.",
            workspace: "pipeline",
            endpoint: "/api/convert/office-to-pdf",
            accept: ".ods",
            color: "#16a34a",
            badgeText: "ODS",
          },
          {
            slug: "odp-to-pdf",
            name: "ODP to PDF",
            desc: "Convert OpenDocument Presentations (.odp) to PDF.",
            workspace: "pipeline",
            endpoint: "/api/convert/office-to-pdf",
            accept: ".odp",
            color: "#ea580c",
            badgeText: "ODP",
          },
        ],
      },
    ],
  },
  {
    groups: [
      {
        title: "Convert to PDF",
        tools: [
          {
            slug: "txt-to-pdf",
            name: "TXT to PDF",
            desc: "Convert plain text files or pasted text snippets into clean formatted PDFs.",
            workspace: "pipeline",
            endpoint: "/api/convert/txt-to-pdf",
            accept: ".txt,.md,.log,.json",
            optionalFile: true,
            color: "#0284c7",
            badgeText: "TXT",
            options: [
              { key: "raw_text", label: "Or Paste Text Directly (optional)", type: "textarea", placeholder: "Paste text here if not uploading a .txt file..." },
              { key: "monospace", label: "Use monospace code font", type: "checkbox", default: false },
            ],
          },
          {
            slug: "rtf-to-pdf",
            name: "RTF to PDF",
            desc: "Convert Rich Text Format (.rtf) files to PDF.",
            workspace: "pipeline",
            endpoint: "/api/convert/rtf-to-pdf",
            accept: ".rtf",
            color: "#0284c7",
            badgeText: "RTF",
          },
          {
            slug: "hwp-to-pdf",
            name: "HWP to PDF",
            desc: "Convert Hangul Word Processor (.hwpx XML and legacy .hwp text/preview) files to PDF.",
            workspace: "pipeline",
            endpoint: "/api/convert/hwp-to-pdf",
            accept: ".hwp,.hwpx",
            color: "#0284c7",
            badgeText: "HWP",
          },
          {
            slug: "html-to-pdf",
            name: "HTML to PDF",
            desc: "Render HTML files, pasted HTML markup, or public web URLs via headless Chromium.",
            workspace: "pipeline",
            endpoint: "/api/convert/html-to-pdf",
            accept: ".html,.htm",
            optionalFile: true,
            color: "#0284c7",
            badgeText: "HTML",
            options: [
              { key: "url", label: "Or Enter Public URL (optional)", type: "text", placeholder: "https://example.com" },
              { key: "html_code", label: "Or Paste Raw HTML (optional)", type: "textarea", placeholder: "<h1>Hello PDF</h1><p>Styled HTML...</p>" },
              { key: "landscape", label: "Landscape orientation", type: "checkbox", default: false },
            ],
          },
          {
            slug: "epub-to-pdf",
            name: "EPUB to PDF",
            desc: "Convert e-books (.epub) with spine chapters and embedded images to PDF.",
            workspace: "pipeline",
            endpoint: "/api/convert/epub-to-pdf",
            accept: ".epub",
            color: "#0284c7",
            badgeText: "EPUB",
          },
          {
            slug: "zip-to-pdf",
            name: "ZIP to PDF",
            desc: "Safely unpack a ZIP archive and merge all supported docs/images/PDFs into one PDF.",
            workspace: "pipeline",
            endpoint: "/api/convert/zip-to-pdf",
            accept: ".zip",
            color: "#0284c7",
            badgeText: "ZIP",
          },
          {
            slug: "csv-to-pdf",
            name: "CSV to PDF",
            desc: "Convert CSV data files into clean auto-sized multi-page PDF tables.",
            workspace: "pipeline",
            endpoint: "/api/convert/csv-to-pdf",
            accept: ".csv",
            color: "#16a34a",
            badgeText: "CSV",
          },
        ],
      },
      {
        title: "iWork to PDF",
        tools: [
          {
            slug: "pages-to-pdf",
            name: "Pages to PDF",
            desc: "Convert Apple Pages (.pages) documents into PDF.",
            workspace: "pipeline",
            endpoint: "/api/convert/pages-to-pdf",
            accept: ".pages",
            color: "#2563eb",
            glyph: "pen",
          },
        ],
      },
    ],
  },
  {
    groups: [
      {
        title: "Organize",
        tools: [
          { slug: "merge-pdf", name: "Merge PDF", desc: "Combine multiple PDFs and reorder pages visually.", workspace: "organize", mode: "merge", accept: ".pdf", color: "#7c3aed", glyph: "merge" },
          { slug: "split-pdf", name: "Split PDF", desc: "Split a PDF into individual pages, fixed intervals, or custom ranges.", workspace: "organize", mode: "split", accept: ".pdf", color: "#7c3aed", glyph: "split" },
          { slug: "rotate-pdf", name: "Rotate PDF", desc: "Rotate individual pages or the whole PDF 90°, 180°, or 270°.", workspace: "organize", mode: "rotate", accept: ".pdf", color: "#7c3aed", glyph: "rotate" },
          { slug: "delete-pdf-pages", name: "Delete PDF Pages", desc: "Click pages to drop and export a clean PDF.", workspace: "organize", mode: "delete", accept: ".pdf", color: "#7c3aed", glyph: "trash" },
          { slug: "extract-pdf-pages", name: "Extract PDF Pages", desc: "Select specific pages to extract as one PDF or separate files.", workspace: "organize", mode: "extract", accept: ".pdf", color: "#7c3aed", glyph: "grid" },
          { slug: "organize-pdf", name: "Organize PDF", desc: "Full visual page manager: drag-reorder, rotate, duplicate, delete, and insert blank pages.", workspace: "organize", mode: "organize", accept: ".pdf", color: "#7c3aed", glyph: "grid" },
        ],
      },
    ],
  },
  {
    groups: [
      {
        title: "Edit",
        tools: [
          { slug: "edit-pdf", name: "Edit PDF", desc: "Add text boxes, replace text blocks, insert images, and draw shapes directly on pages.", workspace: "studio", mode: "edit", accept: ".pdf", color: "#0d9488", glyph: "edit" },
          { slug: "pdf-annotator", name: "PDF Annotator", desc: "Highlight, freehand draw, add sticky notes, callouts, and shapes.", workspace: "studio", mode: "annotate", accept: ".pdf", color: "#0d9488", glyph: "pen" },
          { slug: "pdf-reader", name: "PDF Reader", desc: "Read PDFs with high-DPI zoom, outlines, and instant full-text search.", workspace: "studio", mode: "reader", accept: ".pdf", color: "#0d9488", glyph: "doc" },
          {
            slug: "number-pages",
            name: "Number Pages",
            desc: "Stamp page numbers, Roman numerals, or Bates numbering onto pages.",
            workspace: "pipeline",
            endpoint: "/api/edit/number-pages",
            accept: ".pdf",
            color: "#0d9488",
            glyph: "hash",
            options: [
              {
                key: "position",
                label: "Position",
                type: "select",
                default: "bottom-center",
                choices: [
                  { value: "bottom-center", label: "Bottom Center" },
                  { value: "bottom-right", label: "Bottom Right" },
                  { value: "bottom-left", label: "Bottom Left" },
                  { value: "top-center", label: "Top Center" },
                  { value: "top-right", label: "Top Right" },
                  { value: "top-left", label: "Top Left" },
                ],
              },
              { key: "pattern", label: "Format ({n}, {total}, {roman}, {ROMAN}, {bates})", type: "text", default: "Page {n} of {total}" },
              { key: "start_number", label: "Starting Number", type: "number", default: "1" },
              { key: "skip_first", label: "Skip cover page (page 1)", type: "checkbox", default: false },
            ],
          },
          { slug: "crop-pdf", name: "Crop PDF", desc: "Visually drag a crop box over a page and apply to all, odd, even, or selected pages.", workspace: "studio", mode: "crop", accept: ".pdf", color: "#0d9488", glyph: "crop" },
          { slug: "redact-pdf", name: "Redact PDF", desc: "Irreversibly erase sensitive text, images, and metadata via black-box or keyword/regex redaction.", workspace: "studio", mode: "redact", accept: ".pdf", color: "#0d9488", glyph: "redact" },
          {
            slug: "watermark-pdf",
            name: "Watermark PDF",
            desc: "Stamp custom translucent text watermarks across pages (center or tiled).",
            workspace: "pipeline",
            endpoint: "/api/edit/watermark",
            accept: ".pdf",
            color: "#0d9488",
            glyph: "stamp",
            options: [
              { key: "text", label: "Watermark Text", type: "text", default: "CONFIDENTIAL" },
              { key: "opacity", label: "Opacity (0.1 - 1.0)", type: "text", default: "0.25" },
              { key: "angle", label: "Angle (degrees)", type: "number", default: "45" },
              { key: "color_hex", label: "Color", type: "color", default: "#64748b" },
              { key: "tile", label: "Tile watermark across entire page", type: "checkbox", default: false },
            ],
          },
          { slug: "pdf-form-filler", name: "PDF Form Filler", desc: "Fill interactive AcroForm fields or place text/checkmarks on flat PDF forms.", workspace: "studio", mode: "forms", accept: ".pdf", color: "#0d9488", glyph: "form" },
          { slug: "share-pdf", name: "Share PDF", desc: "Generate an expiring share link with optional PIN and QR code.", workspace: "share_sign", mode: "share", accept: ".pdf", color: "#0d9488", glyph: "share" },
        ],
      },
    ],
  },
  {
    groups: [
      {
        title: "Fill & Sign",
        tools: [
          { slug: "sign-pdf", name: "Sign PDF", desc: "Draw, type, or upload a signature and optionally add a PKCS#7 digital certificate.", workspace: "studio", mode: "sign", accept: ".pdf", color: "#db2777", glyph: "sign" },
          { slug: "request-signatures", name: "Request Signatures", desc: "Self-hosted multi-party signing workflow with signer links and SHA-256 audit certificate.", workspace: "share_sign", mode: "request_sign", accept: ".pdf", color: "#1e293b", glyph: "pen" },
        ],
      },
      {
        title: "Protect",
        tools: [
          {
            slug: "unlock-pdf",
            name: "Unlock PDF",
            desc: "Remove permission locks or decrypt a PDF using its known password.",
            workspace: "pipeline",
            endpoint: "/api/security/unlock",
            accept: ".pdf",
            color: "#e11d48",
            glyph: "unlock",
            options: [
              { key: "password", label: "PDF Password (blank if only owner-restricted)", type: "password", placeholder: "Enter PDF password if encrypted" },
            ],
          },
          {
            slug: "protect-pdf",
            name: "Protect PDF",
            desc: "Encrypt PDFs with AES-256 password protection and permission controls.",
            workspace: "pipeline",
            endpoint: "/api/security/protect",
            accept: ".pdf",
            color: "#e11d48",
            glyph: "lock",
            options: [
              { key: "user_password", label: "Open Password (required to view PDF)", type: "password", placeholder: "Enter open password" },
              { key: "owner_password", label: "Owner / Permissions Password (optional)", type: "password", placeholder: "Optional permissions password" },
              { key: "allow_print", label: "Allow printing", type: "checkbox", default: true },
              { key: "allow_copy", label: "Allow copying text & images", type: "checkbox", default: true },
              { key: "allow_modify", label: "Allow editing", type: "checkbox", default: false },
            ],
          },
          {
            slug: "flatten-pdf",
            name: "Flatten PDF",
            desc: "Bake form fields, annotations, and signatures permanently into static page content.",
            workspace: "pipeline",
            endpoint: "/api/security/flatten",
            accept: ".pdf",
            color: "#e11d48",
            glyph: "flatten",
            options: [
              { key: "flatten_annots", label: "Flatten annotations & markups", type: "checkbox", default: true },
              { key: "flatten_widgets", label: "Flatten interactive form fields", type: "checkbox", default: true },
            ],
          },
        ],
      },
    ],
  },
  {
    groups: [
      {
        title: "AI PDF",
        tools: [
          {
            slug: "ai-concept-converter",
            name: "Image / Concept AI",
            desc: "Convert handwritten notes, circuit sketches & scans into clean selectable Digital Notebook PDFs with isolated diagrams, Word, PPT, or PDF/A.",
            workspace: "ai",
            mode: "concept",
            accept: ".pdf,.jpg,.jpeg,.png,.webp,.bmp,.tif,.tiff",
            multiple: true,
            color: "#1d4ed8",
            badgeText: "AI+",
          },
          {
            slug: "ai-pdf-assistant",
            name: "AI PDF Assistant",
            desc: "Ask custom instructions over any PDF or scan and convert the structured output to PDF, Word, PPT, or PDF/A.",
            workspace: "ai",
            mode: "assistant",
            accept: ".pdf,.jpg,.jpeg,.png,.webp,.bmp",
            multiple: true,
            color: "#1d4ed8",
            badgeText: "AI",
          },
          {
            slug: "chat-with-pdf",
            name: "Chat with PDF",
            desc: "Interactive multi-turn Q&A with page citations powered by Groq, Gemini & Ollama.",
            workspace: "ai",
            mode: "chat",
            accept: ".pdf,.jpg,.jpeg,.png,.webp,.bmp",
            color: "#1d4ed8",
            glyph: "ai",
          },
          {
            slug: "ai-pdf-summarizer",
            name: "AI PDF Summarizer",
            desc: "Generate executive summaries, study guides, and concept outlines exportable as PDF, Word, PPT, or PDF/A.",
            workspace: "ai",
            mode: "summarize",
            accept: ".pdf,.jpg,.jpeg,.png,.webp,.bmp",
            color: "#1d4ed8",
            glyph: "ai",
          },
          {
            slug: "translate-pdf",
            name: "Translate PDF",
            desc: "Translate PDFs and scans into another language and download as Word, PDF, PPT, or PDF/A.",
            workspace: "ai",
            mode: "translate",
            accept: ".pdf,.jpg,.jpeg,.png,.webp,.bmp",
            color: "#1d4ed8",
            glyph: "ai",
          },
          {
            slug: "ai-question-generator",
            name: "AI Question Generator",
            desc: "Create MCQs, exam questions, and flashcards with answer keys exportable to PDF, Word, PPT, or Excel.",
            workspace: "ai",
            mode: "questions",
            accept: ".pdf,.jpg,.jpeg,.png,.webp,.bmp",
            color: "#1d4ed8",
            glyph: "ai",
          },
        ],
      },
      {
        title: "Scan",
        tools: [
          { slug: "pdf-scanner", name: "PDF Scanner", desc: "Capture from webcam or upload photos, crop 4 corners, apply document filters, and save as PDF.", workspace: "scanner", accept: "image/*", color: "#2563eb", glyph: "camera" },
        ],
      },
    ],
  },
];

export const ALL_TOOLS = TOOL_COLUMNS.flatMap((col) =>
  col.groups.flatMap((g) => g.tools.map((t) => ({ ...t, group: g.title })))
);

export function findToolBySlug(slug) {
  return ALL_TOOLS.find((t) => t.slug === slug);
}

export function suggestToolsForExtension(filename) {
  const ext = "." + (filename.split(".").pop() || "").toLowerCase();
  if (ext === ".pdf") {
    return ["compress-pdf", "merge-pdf", "organize-pdf", "edit-pdf", "redact-pdf", "sign-pdf", "pdf-to-word", "pdf-ocr", "ai-concept-converter", "chat-with-pdf"];
  }
  return ALL_TOOLS.filter((t) => !t.onHold && (t.accept || "").split(",").includes(ext)).map((t) => t.slug);
}
