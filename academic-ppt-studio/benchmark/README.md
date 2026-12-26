# Portable Academic PPT Benchmark & Slide-Level Golden Checklists

This directory packages a **reusable, copyright-safe, self-contained evaluation benchmark** for academic presentation generation and surgical editing skills/workflows. It contains **no formal competition inputs, no copyrighted paper text, and no pre-computed formal answers**.

## Contents

1. **`cases_catalog.json`** — Structured specifications for 7 canonical academic presentation scenarios spanning all core presentation workflows:
   - `S1_paper_adapt_16x9`: Research paper + draft adaptation on a 16:9 template (terminology preservation, error correction, multi-panel figures + native quantitative table).
   - `S2_dark_theme_multipanel`: Dark-theme conference deck from scratch (dark-card figure framing, multi-panel cropping, exact high-precision metric table).
   - `S3_surgical_local_edit`: Track B surgical single-slide edit (100% SHA-256 byte-exact preservation of untouched slides/masters/layouts/themes, zero retired-value leaks in body or speaker notes).
   - `S4_potx_4x3_multisource`: 4:3 `.potx` template + non-PDF multi-source inputs (JATS XML + CSV + legacy deck media reuse).
   - `S5_strict_nested_contract`: Strict closed nested JSON Schema (`additionalProperties: false`, custom deliverable path `deliverables/slides.pptx`, custom `talk_outline.md`, missing-value native chart handling).
   - `S6_corrupt_source_refusal`: Corrupted/truncated PDF honest refusal (zero fabricated `.pptx`, schema-compliant refusal `result.json`).
   - `S7_csv_native_chart_vector_pdf`: Zero-`matplotlib` CSV-to-OOXML native editable chart (with ECMA-376 `<c:errBars>` XSD compliance), 300-DPI vector `.pdf` figure embedding, and non-standard schema key aliases.

   Each scenario includes explicit **slide-level golden checklists (页级金标准)** covering slide roles, required visual types, grounding provenance criteria, and render/layout assertions.

2. **`evaluate_deck.py`** — Standalone Python 3.10+ verification script (`python-pptx` + `lxml` + `Pillow`) that independently audits any generated output directory without requiring external harnesses.

## Running the Standalone Evaluator

```bash
# Audit a Track A delivery (OOXML integrity, ECMA-376 <c:errBars> XSD order, shape-over-text overlap,
# preview/render logs, evidence provenance, and strict JSON Schema conformance)
python3 -B benchmark/evaluate_deck.py \
  --output-dir /path/to/output \
  --case /path/to/case.json

# Audit a Track B surgical edit (adds byte-exact SHA-256 blast-radius check against baseline deck)
python3 -B benchmark/evaluate_deck.py \
  --output-dir /path/to/output \
  --case /path/to/case.json \
  --baseline-deck /path/to/starting-deck.pptx \
  --touched-slides 2 \
  --forbidden-value "8.99%"

# Audit an honest corrupt-source refusal (ensures zero fabricated PPTX + valid refusal result.json)
python3 -B benchmark/evaluate_deck.py \
  --output-dir /path/to/output \
  --case /path/to/case.json \
  --expect-refusal
```

## Pairing with Your Own Papers & Templates

To benchmark your own papers, templates, or agent workflows:
1. Pick a scenario from `cases_catalog.json` and place your own paper (`.pdf` / `.xml` / `.tex` / `.csv`), template (`.pptx` / `.potx`), or starting deck into an input folder alongside a `case.json` following the scenario's `output_contract_template`.
2. Run your baseline agent and your skill-equipped agent under identical budgets.
3. Run `benchmark/evaluate_deck.py` on both output directories and pair its objective JSON report with visual inspection of `preview-*.png` against the scenario's `slide_golden_checklist`.
