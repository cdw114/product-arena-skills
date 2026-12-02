# Troubleshooting paper variants

Check `extract_report.json` and `run.py inspect /app/work --overview` **before**
writing notes.

## 1. Scanned / image-only PDF

Symptom: `status: refused`, anomaly `NO_TEXT_LAYER` / `OCR_UNAVAILABLE`.

- With OCR available (`pytesseract`, `Pillow`, and the `tesseract` binary on PATH):
  `python3 "$SKILL_DIR/scripts/run.py" extract in.pdf work --force-ocr --ocr-lang eng+chi_sim`.
- Without OCR (or missing `tesseract` binary): emit `refused` with reason
  `no text layer and OCR unavailable` (`prepare --checkpoint` does this
  automatically). Do **not** fabricate content from filename or prior knowledge.
- OCR anchors are coarser; record OCR limitations in `uncertainty`.

## 2. Encrypted / permission-restricted PDF

Symptom: `status: refused`, anomaly `ENCRYPTED`.

- `pdf_extract.py` first tries an empty user password.
- If still locked, emit `refused` with reason `encrypted PDF requires a password`.
- Copy-protected PDFs with an owner password only extract normally.

## 3. Multi-column reading order

Symptom: text jumps between columns mid-sentence.

- The extractor detects columns per page, avoids misclassifying centered
  single-column pages with side-by-side author blocks as multi-column, and sorts
  column-major around full-width and centered bands.
- Running headers, venue/proceedings footers, standalone page numbers, and
  vertical `arXiv` stamps are tagged `artifact` (`K_NOISE`); page-bottom
  footnotes are tagged `footnote`.
- Never reorder `skeleton.json` by hand — block IDs are the anchors.

## 4. Figures, tables, and equations

Symptom: `sections.md` has axis tick noise, flattened tables, or missing image numbers.

- Vector-chart axis ticks/legends (above `Figure N:` captions or overlapping
  vector drawing clusters) are tagged `figure_text` and collapsed in
  `sections.md` and `inspect` (still valid `pN:bM` IDs if ever needed).
- Grid tables (filtered to reject diagram/heatmap grids, with aligned multi-line
  `booktabs` cell groups auto-expanded into separate rows) and multi-block
  borderless tables (captions either above or below the table) are extracted as
  `kind: "table"` with Markdown in `skeleton.tables`. View all tables cleanly with:
  `python3 "$SKILL_DIR/scripts/run.py" inspect /app/work --tables`
- Both Markdown rows copied from `--tables` and raw ` ; `-delimited table block
  text are accepted by `validate`; scientific notation (`2.5e6`, `2.5×10^6`)
  also matches PDF-spaced forms (`2.5 · 10 6`).
- If a complex multi-level header or sparse spanning column leaves column
  alignment ambiguous in text extraction, render that page to PNG (e.g., via
  `pdftoppm` or `fitz.Page.get_pixmap()`) to verify visual column ownership
  before claiming which column holds a value, and note any text-layer ambiguity
  in `uncertainty`.
- View a single block and its neighbors with `--block BID`.
- View figure/table captions and which sections mention them:
  `python3 "$SKILL_DIR/scripts/run.py" inspect /app/work --figures`
- If a number only appears inside a raster plot and not in text/tables, record it
  as `uncertain` or cite the caption and state which value is from visual inspection.

## 5. Very long or truncated sections

Symptom: `sections.md` shows `[TRUNCATED]` after 6,000 characters.

- Read the full section without truncation:
  `python3 "$SKILL_DIR/scripts/run.py" inspect /app/work --section s3.2`
- Or inspect by page or search keyword:
  `python3 "$SKILL_DIR/scripts/run.py" inspect /app/work --page 5`
  `python3 "$SKILL_DIR/scripts/run.py" inspect /app/work --search "<source term>"`

## 6. Non-PDF inputs and missing PyMuPDF

- Native structured inputs (`.md`, `.txt`, `.json`, `.jsonl`, JATS `.xml`) are
  supported directly by `prepare.py` and `pdf_extract.py` into the same `skeleton.json`
  schema (preserving `source_para_id` on JSON inputs).
- If `pymupdf` is unavailable, `pdf_extract.py` automatically falls back to
  `pdfplumber`, `pypdf`/`PyPDF2`, or `pdftotext`.

## 7. Chinese and bilingual papers

- Chinese headings (`一、引言`, `第3章 方法`, `第一章引言`, `（一）...`) and
  captions (`图3`, `表1`) are supported; CJK line wraps are joined without spurious spaces.
- Write note text in the task's language (`"language": "zh"` or auto-detected),
  while keeping `quote` in the original paper language so anchor checks pass.

## 8. Headings missing (`heading_method: none`)

- If no headings are detected, `build_notes.py` forces `status: partial` when
  `success` was requested so section-alignment limitations are honestly surfaced.

## 9. Budget or time constraints

- Run `prepare --work /app/work --checkpoint /app/output` first so `/app/output`
  immediately holds valid `result.json`, `notes.md`, and `validation.json`.
- Update `/app/work/notes_draft.json` incrementally and re-run `validate` + `check`.
