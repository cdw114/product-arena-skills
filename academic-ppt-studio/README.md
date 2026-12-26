# `academic-ppt-studio`

A lean, orthogonal Agent Skill for generating, surgically editing, rendering, and verifying evidence-grounded academic presentation decks (`.pptx` / `.potx`) from research papers, multi-source scientific datasets, templates, and existing drafts.

---

## 1. Package Layout

```text
academic-ppt-studio/
├── SKILL.md                          # Agent entry guide (3-step black-box CLI workflow)
├── README.md                         # Usage, dependencies, CLI parameters, limits & known issues
├── SUBMISSION.md                     # Problem statement, design comparison, exception matrix & verification
├── GITHUB_URL.txt                    # Public GitHub repository link
├── scripts/
│   ├── pptkit.py                     # Unified CLI (probe, crop, build, edit, rollback, refuse, verify)
│   ├── sources.py                    # Multi-source ingestion, corrupt/scanned PDF detection, 220-DPI auto-crop
│   ├── builder.py                    # Template-inheriting OOXML builder + zero-matplotlib native <c:chart>
│   ├── editor.py                     # Byte-exact SHA-256 surgical ZIP/OOXML editor, diff & lossless rollback
│   └── verify.py                     # Headless LibreOffice render, geometry/font audit, strict schema delivery
├── references/
│   ├── plan-schema.md                # Full deck_spec.json & edit_patch.json field reference
│   └── slide-craft.md                # Academic slide density, visual selection gate & exception taxonomy
├── examples/minimal_example/         # Runnable synthetic build -> surgical edit -> rollback demo
└── benchmark/                        # Portable 7-scenario suite, slide-level golden checklists & evaluator
    ├── README.md
    ├── cases_catalog.json
    └── evaluate_deck.py
```

---

## 2. Templates & Dependencies

### Supported Input Templates & Sources
- **Templates & Starting Decks**: `.pptx` and `.potx` (converted in-memory to valid `.pptx` while preserving all `slideMasters`, `slideLayouts`, `themes`, color schemes, and master headers/footers), supporting both **16:9** and **4:3** canvases and **light/dark** master themes.
- **Scientific Sources**: Research paper `.pdf` (including multi-panel figure extraction, scanned image-only PDF detection, and corrupt-PDF detection), JATS `.xml`, `.tex` (LaTeX), `.docx`, `.csv` / `.tsv`, `.md`, `.json`, vector `.pdf` figures (auto-rasterized at 300 DPI PNG), and bitmap images (`.png`, `.jpg`, `.jpeg`, `.webp`).

### Runtime Environment
- **Required Python (3.10+)**: `python-pptx`, `lxml`, `Pillow`, `PyMuPDF` (`fitz`).
- **Rendering & Font Audit Tools (auto-detected, graceful degradation if absent)**:
  - `libreoffice` / `soffice` — isolated headless `.pptx` → `.pdf` conversion (`-env:UserInstallation` in `/tmp`, read-only `$HOME` safe).
  - `poppler-utils` (`pdftoppm`, `pdftotext`, `pdffonts`) — 150-DPI `preview-NNN.png` rasterization, `-bbox-layout` text overflow/overlap audit, and embedded font inventory.
  - `fontconfig` (`fc-match`) + Linux open-source fonts (`Noto Sans CJK SC` / `Source Han Sans` for Chinese; `Carlito` / `Liberation Sans` / `DejaVu Sans` for Latin).
  - `tesseract` (optional) — OCR fallback for scanned image-only PDFs.
- **Zero `matplotlib` Requirement**: Native editable PowerPoint charts (`bar`, `grouped_bar`, `hbar`, `line`, `scatter`) with embedded Excel data sheets and ECMA-376 `<c:errBars>` error bars are constructed directly in OOXML (`python-pptx` + `lxml`).

---

## 3. Quick Start (3-Step Pipeline)

```bash
S=/path/to/academic-ppt-studio
INP=/path/to/input
WORK=/tmp/ppt_work
OUT=/tmp/ppt_output
mkdir -p "$WORK" "$OUT"

# Step 1: One-call probe (extracts text, captions, high-DPI cropped figures, template/deck structure & contract)
python3 -B "$S/scripts/pptkit.py" probe --input "$INP" --work "$WORK"

# Step 2: Author $WORK/deck_spec.json (Track A) or $WORK/edit_patch.json (Track B)
#         See references/plan-schema.md and examples/minimal_example/

# Step 3a (Track A — Build / Adapt): Build, render, audit, and deliver atomically
python3 -B "$S/scripts/pptkit.py" build \
  --spec "$WORK/deck_spec.json" --work "$WORK" --rev rev001 \
  --input "$INP" --case "$INP/case.json" --deliver "$OUT"

# Step 3b (Track B — Surgical Edit): Patch specific slides with SHA-256 unchanged untouched parts
python3 -B "$S/scripts/pptkit.py" edit \
  --source "$INP/starting-deck.pptx" --patch "$WORK/edit_patch.json" \
  --work "$WORK" --rev rev001 --input "$INP" --case "$INP/case.json" --deliver "$OUT"
```

> Always pass `-B` (also enforced internally via `sys.dont_write_bytecode = True`) so the skill directory remains read-only and free of `__pycache__` artifacts.

---

## 4. Complete CLI Reference (`scripts/pptkit.py`)

| Subcommand | Required Flags | Optional Flags | Purpose |
|---|---|---|---|
| `probe` | `--input DIR`, `--work DIR` | — | Inspect inputs, template/starting deck, contract constraints; extract text & 220-DPI cropped figures; recommend `TRACK_A_BUILD`, `TRACK_B_SURGICAL_EDIT`, or `REFUSE_CORRUPT_SOURCE`. |
| `crop` | `--pdf FILE`, `--page N`, `--bbox x0,y0,x1,y1`, `--out PNG` | `--dpi 250` | Manually crop a normalized `[0,1]` region from a PDF page at high DPI when a needed figure is not auto-cropped. |
| `build` | `--spec JSON`, `--work DIR` | `--rev rev001`, `--input DIR`, `--case JSON`, `--deliver DIR`, `--no-render`, `--patch-result JSON` | Track A: build template-inheriting PPTX + native tables/charts, record `versions.json`, render PDF/PNG, run verification, and deliver. |
| `edit` | `--source PPTX`, `--patch JSON`, `--work DIR` | `--rev rev001`, `--summary TEXT`, `--input DIR`, `--case JSON`, `--deliver DIR`, `--no-render`, `--patch-result JSON` | Track B: byte-exact ZIP/OOXML surgical patch, compute `slide_diff.json/md`, verify SHA-256 blast radius, render, and deliver. |
| `rollback` | `--work DIR`, `--to REV`, `--as-rev NEW_REV` | `--reason TEXT`, `--input DIR`, `--case JSON`, `--deliver DIR`, `--no-render` | Losslessly restore an earlier revision's `.pptx` in `versions.json`; if `--deliver` is given, re-render and deliver immediately. |
| `refuse` | `--case JSON`, `--deliver DIR`, `--reason TEXT` | `--missing TEXT`*, `--cannot-determine TEXT`*, `--exec-failure TEXT`* (*repeatable) | Emit an honest, schema-compliant refusal `result.json` when the primary source is corrupt/unreadable without fabricating any `.pptx`. |
| `verify` | (`--rev-dir DIR`) or (`--result-json JSON --case JSON`) | `--work DIR`, `--input DIR`, `--case JSON`, `--deliver DIR`, `--no-render` | Independently re-verify an existing revision or validate a standalone `result.json` against `output_schema` / `output_contract`. |

---

## 5. Runnable Examples & Portable Benchmark

- **Minimal Synthetic Demo** (`examples/minimal_example/`): Demonstrates end-to-end `build` → `edit` → `rollback` on synthetic data (see [examples/minimal_example/README.md](examples/minimal_example/README.md)).
- **Reusable Evaluation Suite** (`benchmark/`): Provides a 7-scenario portable benchmark catalog with slide-level golden checklists ([benchmark/cases_catalog.json](benchmark/cases_catalog.json)) and a standalone deck/output evaluator ([benchmark/evaluate_deck.py](benchmark/evaluate_deck.py)) that checks OOXML integrity, ECMA-376 `<c:errBars>` XSD sequence, decorative shape-over-text overlap, Track B SHA-256 blast radius, strict JSON Schema conformance, and run-log completeness.

---

## 6. Slide-Count, Timing & Density Limits

- **Slide Count Constraints**: Parsed automatically from `case.json` `constraints` (exact: `total_slide_count` / `slide_count` / `exact_slides`; bounds: `slide_count_min` / `min_slides` and `slide_count_max` / `max_slides`). Any violation is flagged as a blocking `slide_count_mismatch` error in `verify_report.json` while still delivering a `partial` artifact so nothing is silently lost.
- **Duration & Pacing**: Target speaking time (`duration_seconds` or `duration_minutes`) is checked against the sum of per-slide `seconds` (~40s cover, 55–80s data/method slides, 45–60s conclusion); drift exceeding `±25%` emits a `duration_budget_drift` advisory.
- **Visual Density Limits**:
  - Titles: `<= 22` CJK chars or `<= 55` Latin chars (auto-sized to avoid single-char orphan wraps).
  - Bullets: 3–5 concise points per slide (`<= 25–35` CJK chars or `<= 15–20` English words each); oral transitions and caveats go to speaker `notes`.
  - Visuals: Prefer **1 primary visual per slide** (1 original figure, 1 native editable chart, or 1 native table). Tables with `>= 6` columns automatically expand to full slide width to prevent cell crushing.
  - Charts: Keep **one physical unit and compatible scale per y-axis**; series exceeding a `10×` cross-series scale spread emit a `mixed_chart_scale_notice` advisory.

---

## 7. Export, Rendering & Audit Requirements

Every successful or partial delivery into `$OUT` produces a self-contained, independently auditable bundle:

| Artifact | Purpose |
|---|---|
| `presentation.pptx` (or contract `deliverable_filename`) | Editable PowerPoint deck preserving template masters/layouts/themes and native tables/charts |
| `*.pdf` + `preview-001.png` … `preview-NNN.png` | Real headless LibreOffice PDF export + 150-DPI per-slide PNG previews (stale previews cleared before each write) |
| `evidence_map.json` / `evidence_map.md` | Slide-by-slide claims, source citations (`paper.pdf p.X Fig. Y`), speaking times, and change notes |
| `speaker_notes.md` | Full talk script aligned with slide speaker notes |
| `slide_diff.json` / `slide_diff.md` | Unified per-slide before/after text, notes, image, and SHA-256 blast-radius audit (Track B) |
| `versions.json` | Full revision lineage (`rev000_baseline` → `rev001` → `rev002` / rollback) with SHA-256 hashes |
| `render_report.json` | Portable render log: `status`, `pdf_sha256`, `preview_images`, `blank_png_pages`, `fonts` (`pdffonts`), and `bbox_audit` |
| `verify_report.json` | Machine-readable verification verdict, `errors`, `advisories`, `visual_inventory`, `blast_radius`, and `delivered_files` |
| `result.json` | Strict contract-projected structured output validated against `output_schema` / `output_contract` (including nested `additionalProperties: false`) |

---

## 8. Known Issues & Explicit Boundaries

1. **Scientific Judgment Remains with the Author/Agent**: Scripts execute deterministic extraction, OOXML assembly/patching, and verification; they do not substitute for critical scientific review of paper claims or experimental limitations.
2. **Animations, VBA Macros & Complex SmartArt**: Track A (`build`) targets clean, static academic presentation layouts and does not migrate legacy animations, transitions, or VBA macros. Use Track B (`edit`) whenever existing animations, charts, or untouched slides must stay byte-identical.
3. **Scanned Image-Only PDFs**: Detected automatically (`scanned_pdf: true`). If `tesseract` is installed, OCR text is extracted; otherwise pages are rendered to PNGs and flagged so the Agent can inspect or record `cannot_determine` honestly without inventing numbers.
4. **Bitmap-Only Plots Without Numeric Tables**: Original figures are cited verbatim (`type: "image"` / `cite_original`) rather than digitized by guesswork; missing underlying tables are reported in `cannot_determine`.
5. **Renderer / Font Availability**: If `libreoffice`/`soffice` is unavailable or fails in a stripped environment, `verify.py` records `render_status: "renderer_unavailable"` or `"failed"` in `render_report.json` and `execution_failures` while still delivering the valid editable `.pptx` (never fabricating placeholder PDFs/PNGs).
6. **Untouched Legacy Deck Contrast (Track B)**: Because Track B preserves untouched slides 100% SHA-256 byte-identical, pre-existing visual issues on untouched slides (e.g., light text on an omitted `<p:bg>` in a starting deck) are intentionally left unmutated and excluded from false-positive overlap errors.
