# Academic Slide Craft & Exception Rules

## 1. Narrative Structure & Density
- **One assertion per slide**: Title states the scientific takeaway (not generic labels like "Results 1"). Keep titles crisp (`<= 22` Chinese chars or `<= 55` English chars) so they stay on 1 clean line.
- **Anti-wall-of-text**: 3–5 concise bullets per slide (`<= 25–35` Chinese chars or `<= 15–20` English words per bullet). Move methodological nuance, caveat explanations, and oral transitions into `notes`.
- **Audience & time calibration**: Match `seconds` across slides to `constraints.duration_seconds` (~40s cover, 55–80s data/method slides, 45–60s limitations/conclusion).
- **Preserve scientific precision**: Keep exact numbers, error bars (`±`), units, experimental conditions (pH, potential, temperature, dataset split), and `preserve_terms` verbatim from the source.

## 2. Visual Selection Gate
- **`image` (original figure)**: Mandatory for micrographs, chemical structures, schematic mechanisms, multi-panel plots, and bitmap figures where raw numeric tables are absent. Never redraw qualitative figures or fabricate curves.
- **`table` (native editable table)**: Best for structured quantitative comparisons (metrics across systems/baselines/ablations) where exact numbers must remain editable.
- **`chart` (native editable OOXML plot)**: Use only when the source explicitly provides exact numeric arrays; builds true vector PowerPoint `<c:chart>` + `<c:errBars>` with zero `matplotlib` dependency. **One y-axis = one physical unit and compatible scale** (never mix `%` [0–100] and `mA cm-2` [0–3] on a single y-axis; split into separate visuals or use a native table).
- **One primary visual per slide**: Avoid cramming a wide figure underneath a multi-row table on the same slide, which shrinks axis labels below legibility.

## 3. Three-Way Exception Taxonomy (Honest Reporting)
Never silently fabricate missing materials or hide tool limitations:
1. **`missing_materials`**: Supporting Information, external figures, or datasets referenced in the paper but not supplied in `/input`.
2. **`cannot_determine`**: Bitmap-only plot values without tabular source data, low-confidence OCR pages, or unspecified experimental conditions.
3. **`execution_failures`**: Corrupt/unreadable source files (use `pptkit.py refuse` rather than inventing slides), missing `soffice` renderer, or missing optional packages.
