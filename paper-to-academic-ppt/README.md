# Paper to Academic Presentation (`paper-to-academic-ppt` v7)

Convert a research paper and presentation constraints (optional `.pptx`/`.potx` template, optional `starting-deck.pptx`, companion Supporting Information / Author Corrections, audience, duration, slide bounds, strict nested output contracts) into an **editable, evidence-mapped, publication-grade academic presentation**.

## Architecture (4 Orthogonal Modules, Pure Stdlib OOXML Engine)

1. **`probe.py`** — One-call source intelligence extractor:
   - Extracts physical-page-numbered text (`sources/pages.txt`) + concise `paper_digest.md`, with optional container `tesseract` OCR fallback for scanned image-only PDFs and native LaTeX `.tex` / `.tar.gz` parsing alongside `.xml`, `.docx`, `.csv`, and `.md`.
   - Auto-crops captioned figures at **300 DPI** (caption-excluded, bottom axis labels preserved, whitespace-trimmed) and exposes `probe.py crop --pdf ... --page N --bbox x0,y0,x1,y1 --out ...` (sub-panel / garbled formula zoom) and `probe.py page --pdf ... --page N --out ...` (full-page render).
   - Extracts tables via physical y-coordinate row alignment (`tables.json`), isolates multi-PDF bundles (`doc_001` / `doc_002`), flags companion `Author Correction / Erratum` updates, inspects `.pptx`/`.potx` templates & `starting-deck.pptx`, prints full strict/nested `output_contract` requirements, and detects encrypted/corrupt/truncated PDFs (including MuPDF page-tree errors) to emit an honest refusal with zero fabricated slides.
2. **`visual_components.py`** — Native OOXML visual component engine:
   - 9+ publication layouts (`cover`, `kpi_cards`, `two_col_cards`, `three_col_cards`, `stacked_rows`, `process_flow`, `figure_split`, `two_figures`, `table_split`, 3-zone combos) with zero silent dropping and dynamic compact inline card-header expansion.
   - Master/layout non-placeholder safe-zone detection (automatically avoids overlapping top conference ribbons and master footers), per-figure `crop_frac` sub-panel zoom, verified tabular `chart` primitive (with lossless native-table fallback), language-clean visible footers for non-Latin companion filenames, smooth 4:3/compact table scaling (`min_pt=7.5`), WCAG AA `>= 4.5:1` auto-contrast, and zero-preserving cell serialization (`0`/`0.0`).
3. **`deck.py`** — Pure stdlib OOXML builder, verbatim provenance & one-shot `deliver` pipeline:
   - `deck.py deliver DECK_SPEC CASE_JSON REV_DIR OUT_DIR [--existing-pdf PATH]` executes `build -> render -> finalize --deliver -> verify.py` in a single command, with conditional visual QA (`visual_qa_recommended: true` on `rev1` when real `preview-*.png` exist; immediate `STOP_NOW: true` when no previews or on `rev2+`) and automatic cross-revision `revision_history` tracking.
   - Verifies structured verbatim `evidence[]` quotes against extracted source pages (`quote_grounding`), emitting full quotes/locators/caveats into `evidence_map.md` and compact verified provenance into `result.json`.
   - Supports `.pptx`/`.potx` master inheritance (SHA-256 verified), clean built-in 16:9 academic template (with detected container Latin + CJK fonts), sequential `keep_existing_slide` migration, `extra_result_fields` (with recursive strict `additionalProperties: false` schema projection), `extra_files` atomic delivery, and slim duplicate-free `result.json` + clean `OUT_DIR`.
4. **`verify.py`** — Independent structural, contract & fidelity auditor:
   - Supports `--work-dir REV_DIR` (and SHA-256 auto-discovery) for slim `OUT_DIR` verification and surfaces `quote_grounding` coverage.
   - Recursively validates nested JSON contracts (`required`, `properties`, `additionalProperties: false`, `enum`, `const`, `type`, `minItems`), verifies zero duplicate ZIP entries, unique `cNvPr/@id`, canvas bounds, template SHA-256 fidelity, XML `<a:tbl>`/`<p:pic>`/notes parity, live input hashes, and honest refusal against live unreadable sources.

## Quick Run (Minimal Illustrative Example)

```bash
python3 -B probe.py examples/minimal_example /tmp/demo_work --out /tmp/demo_out
python3 -B deck.py deliver examples/minimal_example/deck_spec_sample.json examples/minimal_example/case_sample.json /tmp/demo_work/rev1 /tmp/demo_out
```
