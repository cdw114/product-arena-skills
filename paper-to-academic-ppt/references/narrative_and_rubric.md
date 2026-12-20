# Narrative Spine, Scientific Red Lines & 16-Point Page Rubric

## 1. Paper-to-Slides Narrative Spine (Restructure, Never Cut-and-Paste Paragraphs)
A paper reads linearly; a talk is a sequence of discrete, falsifiable slide claims tailored to audience and speaking time:
1. **Cover (`cover`)**: Concise claim-oriented title, 1-line breakthrough subtitle, optional 2–3 quantitative highlight KPIs, authors/venue/audience/duration metadata (never expose internal `case_id`).
2. **Problem & Gap (`problem`)**: Quantified bottleneck of prior work (`attribution: "prior_work"` / `"baseline"`), core research question, and why existing solutions saturate.
3. **Method & Mechanism (`method`)**: Core innovation, architecture/workflow (`process_flow` or `figure_split` with `visual_type: "schematic_or_diagram"`), and key experimental/modeling design choices.
4. **Primary Quantitative Proof (`results`)**: Hero experimental plot (`visual_type: "experimental_or_quantitative_plot"`) or native three-line table (`table_split`) with exact digits, units, sample size `n`, and uncertainty (`SD` / `SEM` / `95% CI`).
5. **Comparison & Ablation (`comparison` / `ablation`)**: Explicit `this_work` vs `baseline` / `prior_work` attribution (`attribution: "mixed"`), marking `baseline_rows` and `highlight_rows` cleanly.
6. **Limitations & Conclusion (`limitations` / `conclusion`)**: Scope boundaries, caveats (including any companion `Author Correction / Erratum` or unverified parameters), and synthesized takeaways (`stacked_rows`, never repeating the cover KPIs verbatim).

## 2. Five Hard Scientific Integrity Rules
1. **Assertion Titles Only**: Every content slide title states a concrete, verifiable claim — never `"Introduction"`, `"Method"`, `"Results"`, `"Conclusion"`, `"引言"`, `"方法"`, `"结果"`.
2. **Visually Inspect Figures & Never Mislabel Schematics/Apparatus as Experimental Data**: Open cropped PNG figures (`assets/fig_XX.png`) directly to verify x-axis vs y-axis labels, units, color/hatch legends, and panel letters (`a/b/c`) before writing slide claims or speaker notes. Distinguish `schematic_or_diagram`, `experimental_or_quantitative_plot`, and `mixed_multi_panel`. When a slide shows only a schematic or hardware diagram, any quantitative claim must cite an accompanying table or quantitative text anchor.
3. **Exact Attribution & Cross-Checked Provenance**: Use `attribution: "mixed"` whenever prior work and current study results share a slide. Verify `(filename, physical_PDF_page, main_vs_SI, fig_or_table_num)` across slide sources and speaker notes; never confuse physical PDF pages with print pages.
4. **Experimental Directionality, Thresholds, Denominators & Errata Fidelity**: Preserve `0`/`0.0`, signs, units, ramp/process directions, trigger thresholds vs final success criteria, exemplar vs cohort-average gains, and closed subgroup sums/denominators. When an `Author Correction / Erratum` updates figures without naming items in prose, inspect the updated figure directly rather than claiming items cannot be listed.
5. **Non-Repetitive Presenter Coaching Notes**: Speaker notes (`notes_structured` or `notes`) provide spoken transitions, emphasis cues, experimental conditions/caveats, and Q&A backups (< 70% token overlap with visible slide text; > 82% is hard-blocked).

## 3. 16-Point Pre-Delivery Self-Check
1. Exact slide count within requested `[min, max]` or `total_slide_count`.
2. Total allocated `seconds` aligns with `duration_minutes` / `duration_seconds`.
3. Narrative arc covers problem, method, quantitative results, and limitations/takeaways.
4. Zero generic topic titles; zero triple-repetition across title, cards, and takeaway bar.
5. Every content slide uses structured visual components (no naked 2-line white canvases; `visual_coverage >= 0.32`).
6. Zero silent dropping (`content_completeness.ok == true` for every slide's figures, tables, cards, steps).
7. Every figure preserves natural aspect ratio, excludes PDF caption text, and tags schematics clearly.
8. Every native table preserves `0`/`0.0`, distinguishes `baseline_rows` vs `highlight_rows`, and passes WCAG AA (`>= 4.5:1`).
9. Zero phantom figure/table references; multi-PDF assets use unambiguous `doc_001:fig_01` IDs.
10. Companion `Author Correction / Erratum` or `Supporting Information` caveats explicitly disclosed.
11. Target `.pptx`/`.potx` master/layout/theme SHA-256 preserved (or clean built-in 16:9 template documented when none supplied).
12. `starting-deck.pptx` migrations document `from`, `changes`, and `omissions`; in-place `keep_existing_slide` has zero duplicate ZIP entries.
13. Correct output language throughout (`language="en"` has zero CJK leakage).
14. Standalone `evidence_map.md`, `evidence_map.json`, `speaker_notes.md`, `render_and_version_log.json`, and `validation.json` all present.
15. Real LibreOffice PDF + PNG previews exported when `soffice` exists (honest `renderer_unavailable` without fabrication when absent).
16. `verify.py` exits `0` (`"status": "pass"` for structural/contract/hash parity) AND final Figure-Text-Notes scientific cross-read confirms zero axis, ramp-direction, threshold, or denominator inversions.
