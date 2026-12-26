---
name: academic-ppt-studio
description: >-
  Generate, surgically edit, and iterate evidence-grounded academic presentation decks (.pptx/.potx)
  from research papers, templates, and existing drafts. Supports one-call multi-source probing and
  high-DPI figure cropping, template-inheriting OOXML deck construction, byte-exact SHA-256 surgical
  in-place editing with slide diff and lossless rollback, headless PDF/PNG render verification, and
  strict output-contract delivery. Use for academic PPT generation, surgical slide editing, template
  adaptation, audience/language conversion, and versioned slide QA.
---

# Academic PPT Studio (`academic-ppt-studio`)

You are the scientific editor and presentation designer. Read the real input materials, decide slide claims, numbers, figures, tables, and spoken notes yourself, and run `$SKILL_DIR/scripts/pptkit.py` (`python3 -B`) as a **black-box CLI** for deterministic extraction, OOXML building/editing, rendering, and strict contract delivery.

## Strict Execution Discipline (Target `5–10` Tool Calls Total)

1. **Black-Box CLI — ZERO Source Reading**: **NEVER** run `cat`, `sed`, `grep`, `head`, `tail`, `ls`, `open()`, or `read_text_file` on `$SKILL_DIR/scripts/*`, `$SKILL_DIR/references/*`, or `$SKILL_DIR/examples/*` unless `pptkit.py` returns an actual error. Every command, flag, and JSON field you need is right below.
2. **ZERO Ad-Hoc Image/Pixel/XML Inspection Scripts**: **NEVER** write `PIL`, `numpy`, ASCII-art, `pdftoppm`, `pdftotext -bbox-layout`, or `zipfile` scripts to eyeball `cropped_figures`, inspect `preview-*.png`, or manually verify `presentation.pptx` / `result.json`. Trust `probe`'s `cropped_figures` directly (only call `pptkit.py crop` if a required figure is missing) and trust `build`/`edit`'s built-in LibreOffice render + geometry + SHA-256 + strict JSON Schema validator.
3. **Act Fast**: Finish reading sources by Turn 4, write `deck_spec.json` or `edit_patch.json` on Turn 5, and call `pptkit.py build` or `edit` on Turn 6.
4. **Stop Immediately on `STOP_NOW_DELIVERED`**: The instant `pptkit.py` prints `"verdict": "PASS"` / `"next_action": "STOP_NOW_DELIVERED"`, all deliverables (`presentation.pptx` or custom `deliverable_filename`, PDF, previews, `evidence_map`, `speaker_notes.md`, `slide_diff`, `versions.json`, `render_report.json`, `verify_report.json`, `talk_outline.md` if required, and schema-validated `result.json`) are already verified on disk in `$OUT`. **End tool calls immediately and output your concise final summary.**

---

## Step 1 — One-Call Probe & Source Extraction (Turn 1)

```bash
S="${SKILL_DIR:-/skills/weekly-skill}"
INP="${INPUT_DIR:-/input}"
WORK="${WORK_DIR:-/app/work}"
OUT="${OUTPUT_DIR:-/app/output}"
mkdir -p "$WORK" "$OUT"
python3 -B "$S/scripts/pptkit.py" probe --input "$INP" --work "$WORK"
```

`probe` prints one complete JSON briefing to stdout:
- `recommended_track`: `TRACK_A_BUILD`, `TRACK_B_SURGICAL_EDIT`, or `REFUSE_CORRUPT_SOURCE`.
- `contract`: exact `case_id`, `deliverable_filename`, `required_keys`, `status_enum`, `expected_files`, and `constraints` (slide count, duration, language, audience, `preserve_terms`).
- `template_deck` / `starting_deck`: canvas aspect (`16:9`/`4:3`), `.potx` flag, dark/light theme, every slide's `shape_id`/`name`/`text`/`notes`, and `extracted_media` paths.
- `pdfs` & `non_pdf_sources`: extracted `pages_txt` / `*_xml.txt` / `*_table.txt` paths, caption list, ready-to-use high-DPI `cropped_figures`, and `corrupt_sources`.

> **If `recommended_track == "REFUSE_CORRUPT_SOURCE"`** (primary PDF corrupt/unreadable and no valid fallback source): read `$INP/task.md` once to confirm, then call `refuse` and **stop immediately** (3–4 calls total):
> ```bash
> python3 -B "$S/scripts/pptkit.py" refuse \
>   --case "$INP/case.json" --deliver "$OUT" \
>   --reason "Primary PDF is corrupted/unreadable; refusing to fabricate scientific slides." \
>   --missing "Readable source manuscript PDF" \
>   --exec-failure "PDF stream truncated / unreadable by PyMuPDF and pdftotext"
> ```
> Flags supported by `refuse`: `--case`, `--deliver`, `--reason`, plus repeatable `--missing`, `--cannot-determine`, `--exec-failure`.

---

## Step 2 — Batch-Read Sources & Write Spec/Patch (Turns 2–5)

Read `$INP/task.md` and extracted source files (`$WORK/sources/*`) in **1–3 batched calls** (large chunks per call). Verify exact numbers, units, error bars, conditions, and `preserve_terms`. Only call `pptkit.py crop --pdf ... --page N --bbox x0,y0,x1,y1 --dpi 250 --out "$WORK/figs/figX.png"` if a needed figure is absent from `probe`'s `cropped_figures`.

### Track A — Build / Adapt / Migrate Deck (`$WORK/deck_spec.json`)

```json
{
  "template": "/input/target-template.pptx",
  "title": "Concise Talk Title",
  "language": "zh",
  "missing_materials": [],
  "cannot_determine": [],
  "slides": [
    {
      "role": "cover",
      "title": "Concise Title (<= 22 CJK or 55 EN chars)",
      "subtitle": "One-sentence main finding and audience context",
      "meta": "Authors, Journal Year | N slides / Ts",
      "bullets": ["**Highlight 1**: key verified metric", "**Highlight 2**: mechanism"],
      "notes": "Spoken opening and talk roadmap.",
      "seconds": 40,
      "sources": ["paper.pdf p.1"]
    },
    {
      "role": "content",
      "title": "Assertion-Driven Headline",
      "claim": "One crisp evidence-backed takeaway sentence.",
      "bullets": [
        "**Method**: Concise bullet with exact value and unit (3–5 bullets/slide).",
        "**Result**: 92 ± 1% vs 60 ± 3% under pH 5, -1.25 V vs. SCE."
      ],
      "visuals": [
        {
          "type": "image",
          "path": "/app/work/figs/paper_fig2_p3.png",
          "caption": "Fig. 2. Grounded caption.",
          "source": "paper.pdf p.3 Fig. 2"
        }
      ],
      "notes": "Spoken delivery cues, figure walk-through, caveats, and transition.",
      "seconds": 65,
      "sources": ["paper.pdf p.3 Fig. 2", "paper.pdf p.5 Table 1"],
      "from_slide": 2,
      "changes": "Replaced draft estimate with verified Table 1 data."
    }
  ]
}
```

Key visual options (all handled automatically by `builder.py`):
- **Image**: `{"type": "image", "path": "<from probe cropped_figures, deck_media, or vector .pdf figure>", "caption": "...", "source": "..."}` (dark-theme white-card framing & 300-DPI `.pdf` figure rasterization activate automatically).
- **Native table**: `{"type": "table", "headers": ["Col1", "Col2"], "rows": [["A", "1.0"]], "caption": "Table 1 ...", "source": "..."}` (WCAG AA contrast + proportional widths automatic).
- **Native editable OOXML chart**: `{"type": "chart", "chart_type": "bar|grouped_bar|hbar|line|scatter", "title": "...", "categories": [...], "series": [{"name": "...", "values": [...], "errors": [...]}], "xlabel": "...", "ylabel": "...", "caption": "...", "source": "..."}` (builds true vector, PowerPoint-editable data-bound `<c:chart>` with theme styling & error bars — zero `matplotlib` dependency; **keep one physical unit/scale per y-axis** — never mix e.g. `%` and `mA cm-2` on one chart).
- **Text-only slide cards**: pass `"cards": [{"title": "...", "bullets": ["..."]}]` (2–3 cards) on slides without figures/tables (e.g., methods, boundaries, conclusions).
- **Prefer 1 primary visual per slide** (1 figure, 1 native editable chart, OR 1 native table) so every axis label and cell stays crisp — and embed `cropped_figures` on **all** key result/architecture slides instead of leaving result slides text-only.
- **Pre-Write Requirement Checklist**: Before saving `deck_spec.json`, count and verify every explicit requirement in `task.md` & `case.json` — exact `slides` count, every requested minimum original-figure count (`type: "image"`), every requested quantitative table (`type: "table"`) or data-redrawn chart (`type: "chart"`), `preserve_terms`, language, duration budget, and custom output files — double-check any self-derived arithmetic product, decomposition, or ratio (e.g., `variables × levels × lead_times`) explicitly before writing it into slides or notes so zero requested elements or calculations slip on the first build; record genuine source gaps in `missing_materials` / `cannot_determine`.
- **Track B Zero-Leak Rule**: Never mention a retired erroneous value (`forbidden_values`, e.g., `"was 8.99%"`) inside speaker notes (`set_notes`) either — state only the verified value in both slide body and speaker notes (`slide_sources.changes` already records the edit audit trail).

### Track B — Surgical In-Place Edit (`$WORK/edit_patch.json`)

Use when asked to edit specific slides of `starting-deck.pptx` in place while keeping untouched slides, masters, layouts, and themes **100% SHA-256 byte-identical** (shape names/IDs are already in `probe` stdout):

```json
{
  "locked_terms": ["GELU", "CIFAR-10", "CIFAR-100", "ReLU", "ELU"],
  "forbidden_values": ["8.99%"],
  "operations": [
    {"op": "replace_text", "slide": 2, "old": "8.99%", "new": "7.89%"},
    {"op": "set_title", "slide": 2, "text": "GELU Cuts Error to 7.89% (CIFAR-10) & 20.74% (CIFAR-100)"},
    {"op": "set_notes", "slide": 2, "text": "Spoken cues citing verified_metrics.md."}
  ],
  "slide_sources": {
    "2": {
      "claim": "GELU achieves 7.89% median error on CIFAR-10 and 20.74% on CIFAR-100.",
      "sources": ["verified_metrics.md"],
      "changes": "Corrected 8.99% -> 7.89%, updated title and speaker notes."
    }
  }
}
```

Supported ops: `replace_text` (`slide, old, new, shape_name?, shape_id?`), `set_title` (`slide, text`), `set_shape_text` (`slide, shape_name?|shape_id?, lines|text`), `patch_table` (`slide, updates:[{row,col,text}]`), `set_notes` (`slide, text`), `replace_image` (`slide, image_path, caption?, caption_shape_name?` — preserves aspect ratio & syncs caption), `add_slide` (`clone_from?, insert_after?, title?, bullets?, notes?` — keeps existing slides SHA-256 identical), `delete_slides` (`slides:[...]`), `reorder_slides` (`order:[...]`).

---

## Step 3 — Atomic Build/Edit, Render, Verify & Deliver (Turn 6)

**Track A:**
```bash
python3 -B "$S/scripts/pptkit.py" build \
  --spec "$WORK/deck_spec.json" --work "$WORK" --rev rev001 \
  --input "$INP" --case "$INP/case.json" --deliver "$OUT"
```

**Track B:**
```bash
python3 -B "$S/scripts/pptkit.py" edit \
  --source "$INP/starting-deck.pptx" --patch "$WORK/edit_patch.json" \
  --work "$WORK" --rev rev001 --input "$INP" --case "$INP/case.json" --deliver "$OUT"
```

- **If `"verdict": "PASS"` (`STOP_NOW_DELIVERED`)**: **STOP calling tools immediately** and write your concise summary.
- **If `"verdict": "FAIL"`**: fix all items in `errors` in one edit and re-run with `--rev rev002` (or revert & deliver via `pptkit.py rollback --work "$WORK" --to rev000_baseline --as-rev rev002 --input "$INP" --case "$INP/case.json" --deliver "$OUT"`).
