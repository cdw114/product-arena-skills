---
name: scientific-multistep-analysis
description: "Orchestrate end-to-end, auditable multi-step scientific data analysis across tabular files (CSV/TSV/JSON/JSONL/XLSX) and read-only multi-table SQLite databases, covering schema/unit/dictionary alignment, typeof() storage auditing, automatic read-only SQLite JOINs, cross-source parity checks, rule-precedence cleaning with row-level lineage, assumption-gated statistical testing (parametric/nonparametric routing, Tukey/Games-Howell/Dunn Holm & BH-FDR post-hoc, effect sizes with 95% CI, OLS with HC3 robust SE and standardized betas, 3-way sensitivity robustness matrix), same-source publication plotting, deterministic metrics-ledger report back-fill, one-click replay verification, and Harbor output_contract compliance. Use for any multi-step scientific tabular or SQLite data cleaning, statistical analysis, visualization, and reproducible reporting task."
---

# Scientific Multi-Step Data Analysis (`scientific-multistep-analysis`)

You orchestrate a verifiable multi-stage scientific data analysis pipeline where **every cleaned row traces back to its raw input, every SQLite table is audited for `typeof()` anomalies and safely joined read-only, every statistical test is justified by explicit assumption checks with 3-way sensitivity verification, every chart binds to the exact analyzed dataset and post-conversion physical units, and every number in prose/tables/JSON is back-filled deterministically from one canonical `metrics_ledger.json`**.

All scripts in `scripts/` run on **Python 3.9+ standard library only** (`sqlite3` and pure-stdlib multi-sheet `.xlsx` reader included, zero network calls) and automatically accelerate with `scipy` (Shapiro-Wilk, exact distributions) and `matplotlib` (300 DPI PNG + vector SVG, automatic writable `MPLCONFIGDIR` fallback, CJK + MathTeX symbol protection) whenever installed.

---

## Six Non-Negotiable Iron Rules

1. **Read Actual Files First — Never Assume From Labels**: Inspect `/input/case.json`, `task.md` (`/input/task.md` & `./task.md`), `/input/material.json`, `/input/artifacts/*` (workorders/specs/nested tables), data dictionaries, attribution notes, raw tables, and SQLite `sqlite_master`/`PRAGMA table_info`/`typeof()` before forming hypotheses. Never assume row counts, column names, or dataset variants (e.g., bezdek vs Fisher) from memory.
2. **Never Mutate Raw Inputs or Drop Data Silently**: Open SQLite strictly read-only (`?mode=ro`), never modify `/input/*`, and never silently drop rows. Every rename, unit conversion, coercion, imputation, duplicate resolution, or outlier rule goes through auditable `rules.json` with logged row deltas and `_raw_row_idx` lineage.
3. **Check Assumptions & Verify 3-Way Robustness**: Verify subgroup `n`, zero variance, normality (Shapiro-Wilk / Jarque-Bera), and Brown-Forsythe variance homogeneity before selecting Student `t`/Welch `t`/Mann-Whitney `U` or One-Way ANOVA/Welch ANOVA/Kruskal-Wallis (+ Tukey/Games-Howell/Dunn Holm & BH-FDR post-hoc, effect sizes & 95% CI, OLS with classic + HC3 robust SE + standardized betas + VIF + Cook's D). Report the **3-way sensitivity matrix** (Cleaned vs Raw vs IQR-outlier-filtered vs Deduplicated).
4. **Single Source of Truth for Charts & Report Numbers**: Bind every figure to Stage 2's locked `cleaned_data.csv` and render every report number via `{{M:<metric_id>}}` from `metrics_ledger.json`, verified by Stage 5's zero-drift gatekeeper.
5. **Honest Severity Separation ("外松内严") & Tripartite Limitations**: Non-fatal disclosures (encoding fallbacks, font fallbacks, benign sensitivity notes, auxiliary empty tables) belong in `warnings` and `uncertainty` without downgrading a complete deliverable's `status`. Real failures (missing required inputs/artifacts, SQL errors, blocking drift/contract violations) MUST remain visible in `exceptions` and downgrade `status` honestly. Stage 5 explicitly separates all limitations into **`missing_materials`**, **`cannot_determine`**, and **`execution_failures`** in both `analysis_report.md` Section 5 and `result.json`.
6. **Three-Step Golden Path Under Harbor Budgets (64 Requests / 900 s / 16,384 Output Tokens)**: Run `run_pipeline.py` immediately for a full verified baseline, refine with **compact `< 1 KB` incremental patches (`--rules-patch` / `--plan-patch` / `--extra-fields`)** so you never hit 16K token truncation, and verify portable reproducibility via `reproduce_analysis.py --execute`.

---

## Three-Step Golden Path

Locate `SKILL_DIR` dynamically (defaults to `/skills/weekly-skill` under Harbor, or this `SKILL.md`'s parent directory locally) and prefer `python3 -B` (never bare `python`, and always `-B` so zero `__pycache__` files are written inside the Skill directory):

```bash
PY="$(command -v python3 || command -v python)"
SKILL_DIR="${SKILL_DIR:-/skills/weekly-skill}"
[ -f "$SKILL_DIR/scripts/run_pipeline.py" ] || SKILL_DIR="$(pwd)"
mkdir -p /app/work /app/output
```

### Step 1 — One-Command Full 5-Stage Baseline (`run_pipeline.py`)

Run immediately after reading `/input/case.json`, `/input/task.md`, `/input/material.json`, and `/input/artifacts/*`:

```bash
"$PY" -B "$SKILL_DIR/scripts/run_pipeline.py" \
  --case /input/case.json \
  --work /app/work \
  --out /app/output
```

In a single turn, this automatically executes Stages 0–5:
- **Stage 0**: Parses all Harbor `output_contract` variants (official list-form `["case_id","status","editable_source","export_artifact","content_map","compliance_checks","exceptions",...]`, JSON Schema `required`/`required_keys`/`required_fields`/`expected_files`/`required_artifacts`/`additionalProperties: false`/`allowed_top_level_keys`), recursively inventories `/input` (including `/input/material.json`, `/input/artifacts/*.json` workorders, nested CSV/TSV/JSON/JSONL/XLSX/SQLite + dictionaries), and extracts `task.md`/workorder questions & column hints.
- **Stage 1**: Profiles every table/sheet, runs SQLite `typeof()` storage-class auditing, and executes **dictionary-alias-aligned cross-source parity checks** (e.g., CSV snapshot vs SQLite table).
- **Stage 1.5 & Stage 2**: Automatically discovers safe read-only multi-table SQLite `LEFT JOIN`s (declared FKs or shared unique lookup keys, zero silent fan-out); infers smart non-destructive cleaning rules from dictionary numeric types and `mixed_numeric_text` / extreme sentinel diagnostics (`<0.001`, `87.9*`, `-999`), preserving `_raw_row_idx` lineage.
- **Stage 3**: Runs assumption-gated group tests (+ Tukey/Games-Howell/Dunn Holm & BH-FDR + 95% CI), pairwise Pearson/Spearman correlations, multiple OLS (**classic + HC3 robust SE + standardized betas + VIF + Cook's D**, auto-excluding constant predictors), categorical Chi-square/Fisher tests, and the **3-way sensitivity robustness matrix** (`metrics_ledger.json`).
- **Stage 4**: Generates up to 4 same-source publication figures (group box+jitter, scatter+OLS, Spearman heatmap, **2-panel OLS Observed-vs-Predicted & Residuals diagnostic**) with converted physical units on axis labels (300 DPI PNG + SVG when `matplotlib` is installed, crisp vector SVG fallback otherwise).
- **Stage 5**: Back-fills `/app/output/analysis_report.md` (and mirrors `report.md` when required), bundles all verified evidence (`cleaned_data.csv`, `cleaned_data_audited.csv`, `stage1–3` JSONs, `metrics_ledger.json`, `figure_manifest.json`, `sql_results/*.csv`) into `/app/output/`, generates executable `/app/output/reproduce_analysis.py`, auto-populates official & common Harbor contract root fields (`editable_source`, `export_artifact`, `content_map`, `compliance_checks`, `exceptions` where empty `[]` is valid when clean, `primary_result`, `answers`, `statistics`, `key_metrics`, `changes`, `figures`, `tables`, plus semantic projection from `metrics_ledger.json` for domain-specific custom keys printed as `auto_synthesized_keys`), and runs the zero-drift contract gate (`stage5_audit_report.json`).

### Step 2 — Mandatory Item-by-Item Cross-Check & Compact `< 1 KB` Incremental Patches (Anti-16K Truncation)

With 64 requests / 900 s available, **always audit the Step 1 baseline item-by-item against `/input/task.md`, `/input/material.json`, and `/input/artifacts/*`** before finalizing. **IMPORTANT (16,384-token response ceiling)**: NEVER rewrite full multi-hundred-line `rules.json` or `analysis_plan.json` files. Instead, write **compact 10–25 line (`< 1 KB`) incremental patch JSONs** and pass `--rules-patch` / `--plan-patch` (or set `"merge_with_defaults": true` inside `--rules` / `--plan`) so untouched smart defaults are preserved automatically:

1. **Custom Cleaning / Units / Sentinels / Derived Columns**: Need 1–2 column unit conversions, sentinel values, deduplication mode, or derived formulas? → Write `< 1 KB` `/app/work/rules_patch.json` and pass `--rules-patch` (merges key-by-key onto smart inferred defaults!).
2. **Bespoke Read-Only SQL Queries**: Does the task request specific multi-table SQLite `JOIN`s, `GROUP BY` summaries, or cross-table checks beyond the auto-discovered JOIN? → Write `/app/work/sql_queries.json` and pass `--sql-spec`.
3. **Specific Statistical Tests or Predictors**: Need 1–2 extra regressions, covariate subsets, or group tests while keeping all default checks? → Write `< 1 KB` `/app/work/plan_patch.json` and pass `--plan-patch` (prepends your custom analyses and merges non-duplicate defaults!).
4. **Custom `output_contract` Keys / `auto_synthesized_keys`**: Check whether Stage 5 printed `auto_synthesized_keys=[...]` or whether `task.md`/`case.json` defines an exact sub-schema for any required key → Write compact `/app/work/extra_contract_fields.json` using strictly verified numbers from `/app/output/metrics_ledger.json` and pass `--extra-fields`.

If **any** item above needs case-specific refinement, write only the changed keys (`< 1 KB`, e.g. `rules_patch.json` / `plan_patch.json`) and re-run `run_pipeline.py`:

```json
// Compact rules_patch.json example (< 1 KB; merges onto smart defaults):
{
  "unit_conversions": {"eta_mv": {"from_unit": "mV", "to_unit": "V", "factor": 0.001}},
  "missing_tokens": ["-999"],
  "duplicate_policy": {"action": "keep_flag"},
  "derived_columns": [{"name": "w_c_ratio", "op": "ratio", "left": "water", "right": "cement"}]
}
// Compact plan_patch.json example (< 1 KB; prepends custom tests & keeps defaults):
{
  "group_comparisons": [{"group_col": "curing_regime", "value_col": "compressive_strength"}],
  "regressions": [{"target": "compressive_strength", "features": ["cement", "water", "age_days"]}]
}
```

```bash
"$PY" -B "$SKILL_DIR/scripts/run_pipeline.py" \
  --case /input/case.json \
  --work /app/work \
  --out /app/output \
  --primary-input /input/<data_or_db::table> \
  --rules-patch /app/work/rules_patch.json \
  --plan-patch /app/work/plan_patch.json \
  --sql-spec /app/work/sql_queries.json \
  --extra-fields /app/work/extra_contract_fields.json
```

*(Omit any optional flag not needed; use `--rules`/`--plan` for full replacement or add `"merge_with_defaults": true` inside them; pass `--template /app/work/report_template.md` for custom `{{M:...}}` narrative layouts. You can also invoke `stage0_discover.py` through `stage5_report_audit.py` individually for fine-grained debugging.)*

### Step 3 — Verify Zero-Drift Gate & Portable External-Directory Replay

Confirm `/app/output/stage5_audit_report.json` shows `"audit_passed": true, "exit_code": 0` (blocking failures exit `2` with `"audit_passed": false`), and verify exact end-to-end replay from an external directory (e.g., `/tmp`):

```bash
(cd /tmp && "$PY" -B /app/output/reproduce_analysis.py --execute)
```

Confirm `replay_passed=True` with `mismatches=0`.

---

## Reference Documentation & Boundaries

- **Harbor Runtime Contract & Checkpoints**: `references/workflow_contract.md`
- **Alignment, Cleaning Precedence & Read-Only SQL**: `references/cleaning_and_alignment.md`
- **Statistical Decision Tree, HC3 OLS & 3-Way Sensitivity**: `references/statistical_decision_tree.md`
- **Visualization Anti-Distortion & `{{M:...}}` Back-Fill**: `references/visualization_and_backfill.md`
- **Exception Taxonomy & Failure Recovery**: `references/failure_recovery_playbook.md`
- **16-Item Self-Check Rubric & Method Anti-Patterns**: `references/rubric_selfcheck_16.md`
- **Minimal Runnable Example (Synthetic Only)**: `examples/minimal_demo/README.md`
- **Out of Scope**: Distributed big-data engines (Spark/DuckDB clusters), Bayesian MCMC/mixed-effects models unless extended via custom script in `/app/work/` merged into `metrics_ledger.json`, and raw unstructured PDF/image OCR extraction.
