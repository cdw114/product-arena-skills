---
name: sci-data-viz
description: End-to-end verifiable scientific data visualization Skill for tabular (CSV/TSV/JSON/Excel) and SQLite research datasets. Handles dirty encodings (UTF-8/GB18030/BOM-less UTF-16), preamble/footer stripping, censored readings, exact Decimal SI unit unification, read-only SQLite broken-view/typeof/cell-level reconciliation, assumption-checked statistics with Holm-Bonferroni & outlier/duplicate sensitivity, CVD/grayscale-audited multi-panel publication export (PNG >=300 DPI, TrueType PDF, editable SVG, captions, portable reproduce_figure.py), strict nested JSON Schema contract validation, and independent raw-data fidelity verification.
---

# Scientific Data Visualization (`sci-data-viz` v2.0)

Produce **publication-ready, independently verifiable scientific figures** and strictly contract-compliant `result.json` in **3 fast steps (target: <= 12 tool calls total)**.

- **Paths**: Use existing env vars `"${SKILL_DIR:-/skills/weekly-skill}"`, `"${INPUT_DIR:-/input}"`, `"${OUTPUT_DIR:-/app/output}"`, `"${WORK_DIR:-/app/work}"` directly (never rewrite or hardcode them). Always invoke `python3 -B` (fallback `python -B`).

## Hard Efficiency & Integrity Red Lines (NEVER Violate)

1. **NEVER read `$SKILL_DIR/scripts/*.py` source files** (`cat`, `sed`, `grep`, `head`, `read_text_file`). You do not need to inspect script internals; every CLI flag is listed below.
2. **NEVER call `read_text_file` on `.png`/`.pdf` files** or write PIL/SVG inspection scripts. DPI, blank-canvas, glyph, layout, and CVD checks run automatically inside `verify_figure.py`.
3. **NEVER write redundant audit scripts to re-read `result.json`, `fig1_main_manifest.json`, `viz_plan.json`, `figure_spec.json`, `verification_report.json`, or raw CSV/SQLite** once `run_viz_pipeline.py` succeeds. Its stdout JSON ALREADY prints `delivery_ready`, `panels_rendered`, `data_audit`, `sqlite_audit`, `rejected_antipatterns`, `key_metrics`, `verification`, and `contract_gate`.
4. **NEVER fabricate measurement units, numbers, or rows** absent from source headers/metadata, and **NEVER chase non-blocking `warnings`** when `hard_failed == 0` and `delivery_ready == true`.
5. **STOP IMMEDIATELY once `delivery_ready: true` AND `reproduce_figure.py --verify` prints `"passed": true, "mismatches": 0`.**

---

## 3-Step Closed-Loop Workflow

### Step 1 — Read `case.json` & `task.md`, Then Run One-Command Pipeline (2–3 calls)

Read `${INPUT_DIR:-/input}/case.json` and `${INPUT_DIR:-/input}/task.md` (and `material.json` if present), then run:

```bash
PY=$(command -v python3 || command -v python)
$PY -B "${SKILL_DIR:-/skills/weekly-skill}/scripts/run_viz_pipeline.py" \
  --input-dir "${INPUT_DIR:-/input}" \
  --out "${OUTPUT_DIR:-/app/output}" \
  --work "${WORK_DIR:-/app/work}"
```

This single command automatically handles:
- Encodings (UTF-8/BOM, GB18030, BOM-less UTF-16 LE/BE, Shift-JIS), preamble/footer stripping, `<0.05`/`<LOD` censoring preservation, confirmed sentinel (`-999`) logging, and 50-digit `Decimal` SI unit unification (`mg/L` ↔ `µg/L`).
- Read-only SQLite broken-view isolation, `typeof()` TEXT-in-numeric audit, and cell-by-cell CSV-vs-SQLite reconciliation.
- Assumption-checked statistics (normality/variance, Holm-Bonferroni, effect sizes, `log10(x)` OLS on log-x axes, dedup & IQR outlier sensitivity, blocking `>50%` missing & constant columns).
- Publication-grade multi-panel export (4-corner auto-placed scatter badges/legends, lower-triangle heatmaps for `m>=8`, shaded time-series gap breaks, CVD/grayscale palettes, ≥300 DPI PNG + TrueType PDF + editable SVG + localized caption + `reproduce_figure.py`), independent fidelity verification (`<= 1e-4`), and compact strict-JSON (`allow_nan=False`) `result.json`.

### Step 2 — Optional Single Refinement (SKIP If `delivery_ready == true` & Task Met!)

**If `delivery_ready == true`, `hard_failed == 0`, and `panels_rendered` satisfies `task.md`, SKIP Step 2 completely and jump straight to Step 3!**

Run **AT MOST ONE** refinement pass ONLY when:
- `contract_gate.unresolved_fields` or `contract_gate.schema_errors` is non-empty -> write exact computed values into `${WORK_DIR:-/app/work}/extra_fields.json` (`--extra-fields-json`).
- `contract_gate.pending_expected_files` is non-empty (e.g., `qc_brief.md`) -> write `{filename: content}` into `${WORK_DIR:-/app/work}/extra_files.json` (`--extra-files-json`).
- `task.md` explicitly requires a different title, journal preset, SQL query, panel columns, or cleaning rule -> write a compact `< 1.2 KB` `${WORK_DIR:-/app/work}/spec_patch.json` (`--spec-patch`).

```bash
$PY -B "${SKILL_DIR:-/skills/weekly-skill}/scripts/run_viz_pipeline.py" \
  --input-dir "${INPUT_DIR:-/input}" \
  --out "${OUTPUT_DIR:-/app/output}" \
  --work "${WORK_DIR:-/app/work}" \
  --spec-patch "${WORK_DIR:-/app/work}/spec_patch.json" \
  --extra-fields-json "${WORK_DIR:-/app/work}/extra_fields.json" \
  --extra-files-json "${WORK_DIR:-/app/work}/extra_files.json"
```

### Step 3 — Isolated Cross-Directory Replay Verification & STOP (1 call)

Run the generated reproduction script from `/tmp` in `--verify` mode (recomputes in an isolated temp directory without modifying outputs):

```bash
(cd /tmp && $PY -B "${OUTPUT_DIR:-/app/output}/reproduce_figure.py" --verify --input-dir "${INPUT_DIR:-/input}")
```

As soon as stdout prints `"passed": true` and `"mismatches": 0`, **STOP calling tools immediately** and write a concise final response citing the verified metrics, audit findings (duplicates/outliers/units/censoring/SQLite diffs), rejected anti-patterns, and output paths from Step 1/2 stdout.

---

## Reference Index (Consult ONLY If Needed for Edge CLI Options)

- [CLI, `--spec-patch`, `--extra-fields-json`, `--extra-files-json` & 9 Chart Types](references/cli_and_spec_reference.md)
- [16-Item Visualization Rubric & Anti-Pattern Catalog](references/rubric_16_and_antipatterns.md)
- [Output Contract & 3-Way Exception Taxonomy Guide](references/output_contract_guide.md)
