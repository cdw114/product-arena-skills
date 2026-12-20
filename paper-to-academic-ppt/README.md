# Paper to Academic Presentation (`paper-to-academic-ppt` v6)

Convert a research paper and presentation constraints (optional `.pptx`/`.potx` template, optional `starting-deck.pptx`, companion Supporting Information / Author Corrections, audience, duration, slide bounds) into an **editable, evidence-mapped, publication-grade academic presentation**.

## Architecture (4 Core Modules, Pure Stdlib OOXML Engine)

1. **`probe.py`** — One-call intelligence extractor:
   - Extracts physical-page-numbered text (`sources/pages.txt`) + concise `paper_digest.md` (8–15 KB).
   - Auto-crops all captioned figures at **300 DPI** (caption-excluded, whitespace-trimmed, supports *Nature* pipe `Fig. 1 |`, *Science*, *Lancet*, `Extended Data`, `Supplementary`), and auto-classifies each figure as `schematic_or_diagram` vs `experimental_or_quantitative_plot`.
   - Extracts genuine tables via physical y-coordinate 1-to-1 row alignment (`tables.json`), excludes figure-internal tables (attaching forest plot rows to `fig["embedded_rows"]`), and rejects page-1 two-column author-header false tables.
   - Isolates multi-PDF inputs (`doc_001` / `doc_002`), auto-detects `Author Correction / Erratum` companion PDFs, parses non-PDF sources (`.xml`, `.docx`, `.csv`, `.md`), inspects `.pptx`/`.potx` templates & `starting-deck.pptx`, and writes an honest `status="refused"` checkpoint on encrypted/corrupt PDFs without fabricating slides.
2. **`visual_components.py`** — 9 native OOXML visual layouts (`cover`, `kpi_cards`, `two_col_cards`, `three_col_cards`, `stacked_rows`, `process_flow`, `figure_split`, `two_figures`, `table_split`, plus 3-zone `figure_table_cards_split` / `figure_top_table_cards`) with zero silent dropping, WCAG AA >= 4.5:1 auto-contrast, zero-preserving table serialization (`0`/`0.0`/`False`), chemical/math subscripts/superscripts, dark/light auto-adaptation, and `[Schematic]`/`[示意图]` visual tagging.
3. **`deck.py`** — Pure stdlib OOXML builder + scientific red-line quality gate:
   - Rejects generic topic-only titles, phantom figure/table refs, schematic-as-data mislabeling, parroted speaker notes (`>82%` overlap), placeholder strings, and underfilled slides.
   - Supports `.pptx`/`.potx` master inheritance (SHA-256 verified), built-in clean 16:9 academic fallback template when no template is provided, and sequential zero-duplicate-ZIP-entry `keep_existing_slide` adapt mode.
   - Outputs `presentation.pptx`, `presentation.pdf`, `preview-*.png` (via real LibreOffice when installed), `evidence_map.md`, `evidence_map.json`, `speaker_notes.md`, `render_and_version_log.json`, `validation.json`, and contract-projected `result.json`.
4. **`verify.py`** — Independent auditor checking contract compliance, zero duplicate ZIP entries, template master/layout/theme SHA-256 fidelity, XML `<a:tbl>` & `<p:pic>` readback parity, `content_completeness`, WCAG AA contrast, companion deliverables, honest refusal behavior, and PDF text recall parity.

## Quick Run (Minimal Illustrative Example)

```bash
python3 -B probe.py examples/minimal_example /tmp/demo_work --out /tmp/demo_out
python3 -B deck.py build examples/minimal_example/deck_spec_sample.json /tmp/demo_work/rev1 --case examples/minimal_example/case_sample.json
python3 -B deck.py finalize examples/minimal_example/case_sample.json /tmp/demo_work/rev1 --render
python3 -B verify.py examples/minimal_example/case_sample.json /tmp/demo_work/rev1
```
