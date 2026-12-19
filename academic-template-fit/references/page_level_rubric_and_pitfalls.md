# Page-Level 16-Point Gold-Standard Rubric & Pitfalls Handbook

Operational self-check checklist, typical counterexamples, and failure-recovery guide for `academic-template-fit` (aligned with the 16 evaluation criteria in `task.md`).

## 1. 16-Point Page-Level & Deck-Level Gold-Standard Self-Check

| # | Dimension / Criterion | Mandatory Check | Verification Artifact |
|---|---|---|---|
| 1 | **Task Completion (任务完成度)** | Real editable `.pptx` (`presentation.pptx` or contract filename) built strictly from target template + real PDF/PNG export when renderer exists | `presentation.pptx`, `render.json`, `verify.py` |
| 2 | **Template Master Inheritance (母版/版式真继承)** | 100% byte-exact SHA-256 match on all `slideMasters`, `slideLayouts`, `theme` XML & `.rels`; valid `slide → layout → master → theme` chain | `evidence.json["template_fidelity"]`, `verify.py --template` |
| 3 | **Factual & Metric Fidelity (文字/数字一致)** | Every slide metric, unit, sample size (`n`), and error bar (`± SD`, `95% CI`) matches the source paper/table verbatim without rounding drift or fabrication | `evidence.json["pages"]`, `claim_source_map` |
| 4 | **Figure/Table Numbering & Correspondence (图表对应)** | Figure/table numbers (`Fig. 2b`, `Table 1`) match body text and captions; schematics are never mislabeled as quantitative experimental plots | `content_map`, `evidence.json["pages"][*]["visuals"]` |
| 5 | **Six Core Structural Elements (六类要素覆盖)** | Full narrative arc covers paper spine, slide roles (cover → motivation → method → evidence → comparison → limitations/conclusion), figure refs, speaker notes, template rules, export audit | `plan`, `speaker.md`, `content_map` |
| 6 | **Export & Render Parity (导出渲染一致性)** | Exported PDF/PNG page count, visible text, and embedded images match `.pptx`; zero blank/collapsed pages; font substitutions logged via `fc-match` | `render.json["visual_audit"]`, `font_substitutions` |
| 7 | **Independent Replayability (可独立复跑核验)** | Input SHA-256 hashes, effective `replay.json`, `template_mapping_report.json`, and per-slide `changes`/`from` enable third-party reproduction | `replay.json`, `evidence.json["inputs"]`, `template_mapping_report.json` |
| 8 | **Layout & Overflow Discipline (版心约束与字号阶梯)** | Zero out-of-bounds shapes, zero element overlaps, zero unreadable micro-fonts (`title >= 22 pt`, `body >= 16 pt`, `table >= 12 pt`, `caption >= 11 pt`) | `evidence.json["flags"]`, `compliance_checks.layout_and_overflow` |
| 9 | **Dark/Light WCAG Contrast & Wide Tables (对比度与宽表)** | Theme-aware fills achieve WCAG `>= 4.5:1` on both dark & light templates; `>= 7` column tables tighten padding (`2.5 pt`) and prevent mid-word header breaks | `evidence.json["pages"][*]["tables"]`, `compliance_checks.contrast_checks` |
| 10 | **Aspect-Ratio-Locked & Multi-Figure Scaling (多图适配)** | Single and side-by-side `two_figures` maintain `ar_diff == 0.0`, equal heights, aligned caption baselines, and `>= 100 ppi` resolution | `visual_layout_mode`, `images[*]["rect_pt"]`, `ppi` |
| 11 | **Batch Consistency (整册批量一致性)** | Consistent `ftr`/`sldNum` placeholder binding (zero bottom-bar collision), consistent title geometry, margins, and typography across every slide | `footer_mode`, `template_mapping_report.json` |
| 12 | **Source Preservation & Time Budget (源稿保留与时长)** | Exact requested `count` and `seconds` match workorder; every starting-deck slide is traced via `from: [n]` or explicitly justified in `omissions` | `compliance_checks.slide_count_check`, `time_budget_check`, `source_preservation_check` |
| 13 | **Brain-First Zero-Placeholder Efficiency (紧凑规格防截断)** | Run `probe.py` once (extracts digest + 300 DPI figures + tables, ZERO dummy drafts), then author a compact (`3–6 KB`) `deck_spec.json` with `layout_type` components (`kpi_cards`, `figure_split`, `table_split`, `process_flow`, etc.) | `evidence.json`, `deck_spec.json` |
| 14 | **Three-Way Exception Disclosure (异常三分法)** | Explicitly separate `missing_materials` (missing source/figure), `cannot_determine` (unverified/uncertain scope), and `execution_failures` (tool/layout/export errors) | `compliance_checks.issue_classification`, `result.json` |
| 15 | **Strict Output Contract Compliance (交付契约零失误)** | Preserve original `case_id`; auto-populate all official list/dict contract keys (`editable_source`, `export_artifact`, `content_map`, `compliance_checks`, `exceptions`); allow legal `[]` lists; trim extra keys under `additionalProperties: false` | `result.json`, `verify.py` |
| 16 | **Honest Packaging & Reusability (生态规范与零造假)** | Pure UTF-8 text Skill (`<= 50` files, `<= 2 MB`, zero binaries/credentials), illustrative examples clearly labeled as non-formal, no fabricated PDFs or benchmark scores | `examples/minimal_example/README.md`, `SUBMISSION.md` |

## 2. Page-Role Quick Checklist

| Slide Role | Mandatory Evidence & Structure Checks |
|---|---|
| **Cover** | Exact study title, concise framing claim, venue/author/condition line, source pointer, opening speaker note |
| **Motivation / Problem** | Clear gap vs. prior work, quantified baseline limitation with source page/section, transition note |
| **Method / Architecture** | High-res diagram (`>= 100 ppi`, natural aspect ratio) or structured steps, key parameters, schematic vs. data distinction |
| **Main Evidence / Figures** | Exact figure/panel number (`Fig. 2b`) matching text, units & error bars, multi-line caption with source |
| **Comparison / Wide Tables** | Native editable OOXML `table`, proportional widths, unbroken header tokens, WCAG `>= 4.5:1` contrast |
| **Limitations & Conclusion** | Bounded takeaway matching paper scope, explicit caveats/failure modes, next-step implication, source pointers |

## 3. Typical Counterexamples (典型反例与纠偏)

| Counterexample (Anti-Pattern) | Failure Impact | Correct Fix in `academic-template-fit` |
|---|---|---|
| **Rebuilding blank PPTX with matching background hex** | Destroys real `slideMaster`/`slideLayout` inheritance; fails template fidelity | Always build directly on target `.pptx`/`.potx` via `deck.py build` and verify SHA-256 with `verify.py --template` |
| **Pasting whole paper abstract into a slide and shrinking font to 8 pt** | Unreadable slide; triggers `overflow risk at floor` | Distill into 3–5 concise bullets (`>= 16 pt`) and place narration in `notes` |
| **Light-tinted zebra fills under white text on dark 16:9 masters** | Contrast collapses below 2:1; illegible table cells | Rely on `deck.py` theme-aware dark table fills (verified WCAG `>= 7:1`) |
| **Placing two different-ratio figures side by side by forcing equal box dimensions** | Distorts curves/micrographs (`ar_diff > 0`) | Use `role: "two_figures"` / `figures: [img1, img2]` for equal-height `ar_diff == 0.0` scaling |
| **Hand-writing verbose 15 KB raw XML/JSON or shipping unedited skeleton placeholders** | Hits 16,384-token truncation OR renders broken `"TBD / refine via patch"` boilerplate | Run `probe.py` once (zero dummy drafts), then write a compact `3–6 KB` `deck_spec.json` using short figure IDs (`"fig_01"`); `deck.py build` hard-rejects (`exit 2`) any placeholder phrase |
| **Treating missing LibreOffice as a fatal failure or faking a PDF** | Self-sabotages `status="partial"` on clean PPTX, or violates honesty | Keep `status="completed"` & `exceptions=[]` when PPTX is clean, honestly log `renderer_unavailable` in `export_artifact` and `execution_failures` |
| **Leaving `exceptions: []` rejected as "empty" or lumping missing files with render errors** | Breaks official list-style `output_contract` or fails 3-way disclosure rubric | Separate `missing_materials`, `cannot_determine`, `execution_failures`; allow legal empty lists `[]` in `verify.py` |

## 4. Diagnostic & Failure Recovery Matrix

| Symptom / Flag | Root Cause | Recommended Recovery |
|---|---|---|
| `missing title/content placeholder: textbox fallback` | Chosen layout (e.g., `Blank`) lacks standard placeholders | Pick a real `obj`/`twoObj` layout path from `layout.json` via `slide.layout` |
| `body: overflow risk at floor` | Too many words/lines for target canvas (e.g., 16:9 → 4:3) | Trim bullets in `deck_spec.json`, move detail to `notes`, or split across slides |
| `visual1: box too small for caption` | Custom `box[3]` too short for both visual and caption | Enlarge `box[3]`, omit manual `box` to use auto-layout, or shorten caption |
| `image below 100 ppi` | Source bitmap resolution too low for target container | Re-crop from vector PDF at `>= 300 DPI` or reduce visual width |
| `missing/invalid image ... SVG/WebP/TIFF` | Non-PNG/JPEG visual passed to `build` | Convert to PNG (`rsvg-convert` / `PIL` / `pdftoppm`) and rebuild in a fresh revision folder |
| `table header word-wrap risk at floor` | Ultra-wide table (`>= 10` long headers) exceeds 4:3 width even at `12 pt` | Shorten verbose headers (keep full names in caption/notes) or split into 2 tables |
| `unmapped starting pages [...]` | Starting deck pages omitted without `omissions` rationale | Add `from: [page_idx]` on target slides or explain removed pages in top-level `omissions` |
| `disallowed extra top-level keys` | Contract sets `additionalProperties: false` or `allowed_top_level_keys` | Re-run `deck.py finalize CASE OUT` (auto-trims top-level keys while keeping sidecar `evidence.json`) |
| `renderer_unavailable` | Container lacks `libreoffice`/`soffice` | Honest state: disclose in `export_artifact`, `cannot_determine`, `execution_failures`; never fabricate PDFs |
| `template fidelity failed` | Output master/layout/theme XML or `.rels` diverged from template | Rebuild from unmodified template with `deck.py build` and re-verify SHA-256 |
| `blank/collapsed preview page N` | Exported PNG preview is monochrome/empty | Check slide background vs. text colors, font availability (`font_substitutions`), and rebuild |
