---
name: sci-data-viz
description: End-to-end verifiable scientific data visualization Skill for tabular (CSV/TSV/JSON/Excel) and SQLite research datasets. Enforces reading actual files and data dictionaries first, non-silent data cleaning with sensitivity checks, assumption-checked statistical testing, evidence-backed chart selection with anti-pattern rejection, colorblind/grayscale-audited visual encoding, publication-grade multi-format export (PNG >=300 DPI, TrueType PDF, editable SVG, standalone code & captions), and independent data-to-figure numerical fidelity verification.
---

# Scientific Data Visualization (`sci-data-viz`)

Turn raw research tables and SQLite databases into **publication-ready, independently verifiable scientific figures** with full provenance, explicit cleaning rules, assumption-checked statistics, standalone captions, cross-directory reproducible code, and contract-compliant `/app/output/result.json`.

- **In scope**: Inspection (CSV/TSV/JSON/JSONL/multi-sheet Excel/SQLite), non-silent cleaning & sensitivity checks, read-only SQLite querying, assumption-checked statistics (Holm-Bonferroni), chart selection + anti-pattern rejection, CVD/grayscale-audited encoding, ≥300 DPI PNG + TrueType PDF + editable SVG export, captions, reproducible code, and raw-data-to-figure verification.
- **Out of scope**: Experimental design, new statistical theory, full manuscript prose, or decorative retouching. Never fabricate measurements or unverified software state.

## 6 Hard Invariants (Never Violate)

1. **Read actual files first**: Inspect `/input/case.json`, `/input/task.md`, `/input/material.json`, `/input/artifacts/*` (workorders/contracts), `environment/resources.yaml`, and actual data/SQLite files before assuming schema, units, or row counts.
2. **Never silently drop or mutate data**: Keep raw rows by default; log missingness, sentinels, mixed-type coercions, exact duplicates, and IQR/MAD outliers in `change_log` and report raw-vs-deduplicated sensitivity.
3. **Save early, finalize atomically**: Write an honest early partial `/app/output/result.json` before rendering, then atomically finalize after verification.
4. **Always pair chart selection with rejected anti-patterns**: Document both WHY each chart/encoding fits and WHY anti-patterns (dynamite bars, pie charts, truncated baselines, `jet`/rainbow colormaps, bridging time gaps) are rejected.
5. **Every plotted number must reconcile (`<= 1e-4`)**: Show units (or log `unit_absent_in_source`), exact per-group `n`, explicit error-bar definitions, assumption-checked tests, and pass `verify_figure.py`.
6. **Zero hidden font/library assumptions**: Probe CJK/Latin fonts and libraries first; auto-promote CJK fonts when text contains Chinese, convert sub/superscripts & symbols (`CO₂`, `M⊙`, `mA·cm⁻²`) to MathTeX, and gracefully fall back to `stdlib_svg.py` when Matplotlib is absent.

## Runtime Paths

- Scripts: `SKILL_SCRIPTS=/skills/weekly-skill/scripts` (or `<this_skill_dir>/scripts`). Prefer `python3 -B` (fallback `python -B`).
- Inputs: `/input/` (recursive: `case.json`, `task.md`, `material.json`, `artifacts/*`, CSV/Excel/SQLite).
- Work: `/app/work/` (`case_profile.json`, `viz_plan.json`, `figure_spec.json`, `spec_patch.json`, `*_cvd_audit.png`).
- Deliverables: `/app/output/` (`result.json`, `*.png`/`*.pdf`/`*.svg`, `*_manifest.json`, `*_caption.md`, `reproduce_figure.py`, `plot_*.py`, `cleaned_data.csv`, `summary_stats.json`, `verification_report.json`).

---

## Step 1 — 1-Command End-to-End Baseline

Run one command to execute all 6 stages deterministically (recursive inspection, `task.md`/workorder-aware multi-panel Nature/Science composite planning, read-only SQLite + auditable cleaning + stats, ≥300 DPI PNG/PDF/SVG + bilingual caption + `reproduce_figure.py`, independent verification with 1-shot layout reflow, and contract-compliant `result.json`):

```bash
PY=$(command -v python3 || command -v python)
$PY -B "${SKILL_SCRIPTS}/run_viz_pipeline.py" \
  --input-dir /input \
  --out /app/output \
  --work /app/work
```

## Step 2 — MANDATORY Task Audit & `< 1.2 KB` Incremental Refinement (DO NOT SKIP!)

> **Official budget is 64 calls / 16,384 output+reasoning tokens per response. NEVER submit right after Step 1 without reading `/input/task.md` in full, and NEVER rewrite the full `figure_spec.json` or `viz_plan.json` (risks 16K token truncation)!**

1. **Read `/input/task.md`, `/input/case.json`, `/input/material.json`, and `/input/artifacts/*` in full**, and inspect the JSON printed by Step 1 (`contract_audit`, `auto_synthesized_custom_keys`, `defects`, `verification_summary`).
2. **Apply all task-specific requirements in 1 refinement call** using a compact **10–25 line (`< 1.2 KB`) `/app/work/spec_patch.json`** (deep-merges `title`, `journal_preset`, `language`, `cleaning_rules`, `sql`, `caption_context`, and individual `panels` by ID/index) and/or a compact `--extra-fields-json` for any domain-specific `output_contract` keys listed in `auto_synthesized_custom_keys`:

```bash
$PY -B "${SKILL_SCRIPTS}/run_viz_pipeline.py" \
  --input-dir /input --out /app/output --work /app/work \
  --spec-patch /app/work/spec_patch.json \
  --extra-fields-json /app/work/extra_fields.json
```

Minimal `/app/work/spec_patch.json` example (deep-merged without touching other panels):
```json
{
  "title": "Custom Task Title",
  "journal_preset": "nature_double",
  "cleaning_rules": {"replace_sentinels_with_null": {"Value": [-999, "BDL"]}},
  "panels": {"B": {"x": "Age (day)", "x_scale": "log"}}
}
```

Useful direct CLI overrides (combine freely with `--spec-patch`): `--table`, `--sql`, `--goal`, `--x`, `--y`, `--hue`, `--journal`, `--language`, `--figure-id`, `--rules-json`. Full patch schema & examples: [cli_and_spec_reference.md](references/cli_and_spec_reference.md).

3. **Verify rendered figures & standalone replay**: Inspect the rendered PNG(s) visually and confirm `result.json["status"] == "ok"` (or matching contract `status_enum`), `unpopulated_contract_fields == []`, `hard_failed == 0`, `max_numerical_relative_error == 0.0`, and `/app/output/reproduce_figure.py` runs cleanly from any directory.

---

## 3-Way Exception Taxonomy & Verification Policy

`build_result.py` and `verify_figure.py` separate **3 exception classes** explicitly in `result.json` (`missing_materials`, `cannot_determine`, `execution_failures`, plus unified `uncertainty` and blocking `exceptions`):

| Class | Meaning & Examples | Impact on `status` |
|---|---|---|
| `missing_materials` | Absent data files/columns, missing optional Matplotlib/CJK font causing stdlib SVG fallback, unpopulated contract keys | Soft `warn` unless required contract key is `null` or no data exists |
| `cannot_determine` | Units absent in headers (`unit_absent_in_source`), small sample (`n < 5`), assumption violations, suspected sentinels, exact duplicates/outliers, high-cardinality guardrails | Never silent; logged transparently without downgrading clean `status` |
| `execution_failures` | SQLite query error (`mode=ro`), corrupt/blank PNG (`blank_canvas_detected`), `max_numerical_relative_error > 1e-4`, broken script syntax, PUA/mass unrenderable glyphs | **Hard blocking (`blocking=true`)**: populates `exceptions[]` and sets `status="partial"`/`"failed"` |

- Non-blocking soft warnings (safe font fallback, redundant-channel CVD pass, optional raster skipped in stdlib mode, minor layout note) **never** downgrade `result.json["status"]`, while every non-pass check emits an actionable `fix_hint`.
- When `output_contract` declares `additionalProperties: false`, `build_result.py` prunes non-contract top-level keys strictly and archives full audit details to `/app/work/result_contract_audit.json`.

## Modular 6-Script Quick Index (For Multi-Figure or Bespoke Workflows)

| Step | Script | Role |
|---|---|---|
| 1 | `scripts/inspect_case.py` | Recursive `/input` scan (`case.json`, `material.json`, `artifacts/*`, CSV/Excel/SQLite), SHA-256, fonts |
| 2 | `scripts/recommend_viz.py` | Data-driven multi-panel chart selection + anti-pattern rejections + `figure_spec.json` draft |
| 3 | `scripts/analyze_and_query.py` | Read-only SQLite `SELECT`/`WITH`, auditable `cleaning_rules`, assumption-checked stats & sensitivity |
| 4 | `scripts/render_figure.py` | Renders 9 declarative chart types (supports `--spec-patch`), PNG/PDF/SVG, manifest, caption, `plot_*.py` |
| 5 | `scripts/verify_figure.py` | Independent raw-data recomputation (`<= 1e-4`), DPI/blank-canvas/PDF, CIEDE2000 CVD, glyph & layout audit |
| 6 | `scripts/build_result.py` | Contract mapping (Wenyon list/dict + token synthesizer + `additionalProperties: false`) & 3-way taxonomy |

## Final Self-Check Before Finishing

- [ ] `/app/output/result.json` is valid UTF-8 JSON with exact `case_id`, all `output_contract` fields populated (`unpopulated_contract_fields == []`), and honest `missing_materials` / `cannot_determine` / `execution_failures`.
- [ ] Real figures (`.png` ≥300 DPI + `.pdf` + `.svg`, or stdlib `.svg`), `*_caption.md`, `reproduce_figure.py`, and `verification_report.json` exist under `/app/output/` with `hard_failed == 0` and `max_numerical_relative_error <= 1e-4`.

## References & Examples

- [CLI, `--spec-patch`, `cleaning_rules` & Chart Types](references/cli_and_spec_reference.md)
- [16-Item Visualization Rubric & Anti-Pattern Catalog](references/rubric_16_and_antipatterns.md)
- [Output Contract & Anomaly Taxonomy Guide](references/output_contract_guide.md)
- [Chart Decision Matrix](references/chart_decision_matrix.json) | [Journal Specs](references/journal_specs.json) | [CVD Palettes](references/palettes.json)
- [Minimal Illustrative Example (Synthetic, Non-Benchmark)](examples/minimal_example.md)
