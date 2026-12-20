---
name: scientific-multistep-analysis
description: "Orchestrate end-to-end, auditable multi-step scientific data analysis across tabular files (CSV/TSV/JSON/JSONL/XLSX) and read-only multi-table SQLite databases, covering 1-call schema/typeof()/valid_range/cross-source probing, automatic read-only SQLite JOINs, rule-precedence cleaning (including <LOD left-censored handling and unary/binary derived transforms like log/sqrt/ratio), assumption-gated statistics (Shapiro-Wilk, Brown-Forsythe, parametric/nonparametric + Welch companion, Dunn/Games-Howell/Tukey Holm & BH-FDR, multi-model named OLS with AIC/BIC/HC3/VIF/Cook's D, 3-way + <LOD sensitivity), same-source publication plots, deterministic {{M:...}} back-fill across Markdown and JSON, portable external replay, and strict Harbor output_contract verification."
---

# Scientific Multi-Step Data Analysis (`scientific-multistep-analysis`)

You orchestrate a verifiable multi-stage scientific data analysis pipeline: **YOU supply the scientific domain brain** (interpreting anomalies, choosing physically meaningful derived variables and competing models, answering every task question with domain rigor), while **the deterministic Python 3.9+ scripts in `scripts/` handle all profiling, SQLite auditing, cleaning, statistics, plotting, `{{M:...}}` zero-drift back-fill, and Harbor contract verification**.

---

## HARD TURN-BUDGET GUARD (64 Calls / 900s / 16K Output Ceiling)

- **Target total tool calls: 5–12 calls** (never exceed 20).
- **STRICTLY FORBIDDEN**: Do **NOT** read, `cat`, `sed`, `head`, `tail`, or `grep` `scripts/*.py` source files! Every CLI flag, JSON patch schema, and `metrics_ledger.json` key pattern you need is documented verbatim below.
- **NO ad-hoc Python inspection loops**: Call `probe_data.py` FIRST — in **1 single call (~0.5s)** it reveals the merged `output_contract`, `task.md` questions, all SQLite schemas, non-fanout auto-JOINs, exact `typeof()` anomaly row IDs, exact `valid_range` violations, exact key-aligned cross-source cell diffs, non-ID replicates, and recommended clean primary source.
- **Anti-16K truncation**: Write compact `< 2 KB` patch JSON files (`rules_patch.json`, `plan_patch.json`, `sql_queries.json`, `extra_fields.json`), never hand-write giant monolithic scripts or reports.

---

## 4-Call Golden Workflow

Locate `PY` and `SKILL_DIR` (always use `-B` so zero `__pycache__` files are created):

```bash
PY="$(command -v python3 || command -v python)"
SKILL_DIR="${SKILL_DIR:-/skills/weekly-skill}"
[ -f "$SKILL_DIR/scripts/run_pipeline.py" ] || SKILL_DIR="$(pwd)"
mkdir -p /app/work /app/output
```

### Call 1 — 1-Call Intelligence Probe (`probe_data.py`)

Run this FIRST (plus read `/input/task.md` only if any question was long/detailed):

```bash
"$PY" -B "$SKILL_DIR/scripts/probe_data.py" \
  --case /input/case.json \
  --work /app/work
```

Read the printed `PROBE BRIEF`:
- `[CONTRACT]`: exact `required_fields` (with `type`, `minItems`, `enum`), `additionalProperties`, `required_artifacts`.
- `[SOURCES & PRIMARY RECOMMENDATION]`: `run_pipeline.py` automatically prefers clean multi-table SQLite auto-JOINs over corrupted CSV snapshots (zero fan-out verified!). Only pass `--primary-input` if you want to override that recommendation.
- `[SQLITE AUTO-JOINS & typeof() ANOMALIES]`, `[DICTIONARY VALID_RANGE VIOLATIONS]`, `[CROSS-SOURCE PARITY & EXACT CELL DIFFS]`: exact row keys and values ready to cite directly.

### Call 2 — Write Compact Domain Patch JSONs in `/app/work/`

Only write the patch files your task actually needs (omit unused flags!):

1. **`/app/work/rules_patch.json`** (merges key-by-key onto smart dictionary/mixed-type defaults):
```json
{
  "censored_policy": "null",
  "missing_tokens": ["-999"],
  "valid_ranges": {"water": [50, 350]},
  "range_action": "flag",
  "duplicate_policy": {"action": "keep_flag"},
  "unit_conversions": {"eta_mv": {"from_unit": "mV", "to_unit": "V", "factor": 0.001}},
  "derived_columns": [
    {"name": "water_cement_ratio", "op": "ratio", "left": "water", "right": "cement", "unit": "mass ratio"},
    {"name": "log_age", "op": "log", "col": "age_days", "unit": "ln(days)"}
  ]
}
```
- Supported **`derived_columns` ops**:
  - Binary (`left` + `right`): `"ratio"`, `"diff"`, `"sum"`, `"product"` (divide-by-zero guarded -> `NULL` + warning).
  - Unary (`col`): `"log"` / `"ln"`, `"log10"`, `"log1p"`, `"sqrt"`, `"abs"`, `"power"` (with `"exponent": 2.0`). Domain errors guarded -> `NULL` + warning.
  - Derived columns chain in order (later items can reference earlier derived columns).
- Supported **`censored_policy`** for `<LOD` strings (e.g. `<0.05`): `"null"` (default conservative — Stage 3 automatically runs `NULL` vs `LOD/2` sensitivity!), `"lod_half"`, or `"lod_value"`.
- Supported **`range_action`**: `"flag"` (default), `"null"`, `"clip"`, `"drop_row"`.

2. **`/app/work/plan_patch.json`** (prepends your models/tests; supports **multiple named OLS models on the same target** with AIC/BIC comparison!):
```json
{
  "replace_group_comparisons": true,
  "group_comparisons": [
    {"group_col": "curing_regime", "value_col": "compressive_strength"},
    {"group_col": "lab_site", "value_col": "compressive_strength"}
  ],
  "regressions": [
    {"model_id": "linear_base", "target": "compressive_strength", "features": ["cement", "blast_furnace_slag", "fly_ash", "water", "superplasticizer", "coarse_aggregate", "fine_aggregate", "age_days"]},
    {"model_id": "log_age", "target": "compressive_strength", "features": ["cement", "blast_furnace_slag", "fly_ash", "water", "superplasticizer", "coarse_aggregate", "fine_aggregate", "log_age"]},
    {"model_id": "log_age_wc", "target": "compressive_strength", "features": ["cement", "blast_furnace_slag", "fly_ash", "water", "superplasticizer", "coarse_aggregate", "fine_aggregate", "log_age", "water_cement_ratio"]}
  ]
}
```
- Optional control flags: `"replace_defaults": true`, `"replace_group_comparisons": true`, `"replace_regressions": true`, `"replace_correlations": true`.
- When multiple `regressions` share a `target`, give each a distinct `model_id` (e.g., `linear_base`, `log_age`, `log_age_wc`): Stage 3 computes `R²`, `Adj-R²`, `RMSE`, `MAE`, `AIC`, `BIC`, `F`, `p`, classic + HC3 robust SE, standardized betas, VIF, and Cook's D for EVERY model, and Stage 5 renders a side-by-side comparison table!

3. **`/app/work/sql_queries.json`** (optional custom read-only SQLite `SELECT`/`WITH`/`PRAGMA` queries; SQLite's string function `REPLACE(x, y, z)` inside `SELECT` is allowed; all DML/DDL is strictly blocked by regex + `?mode=ro` + `PRAGMA query_only = ON`):
```json
[
  {"id": "curing_summary", "description": "Strength summary by curing regime", "sql": "SELECT b.curing_regime, COUNT(*) AS n, ROUND(AVG(m.compressive_strength), 2) AS mean_mpa FROM mix_measurements m LEFT JOIN mix_batches b ON m.batch_code = b.batch_code GROUP BY b.curing_regime"}
]
```

### Call 3 — Run Full 5-Stage Pipeline (`run_pipeline.py`)

```bash
"$PY" -B "$SKILL_DIR/scripts/run_pipeline.py" \
  --case /input/case.json \
  --work /app/work \
  --out /app/output \
  --rules-patch /app/work/rules_patch.json \
  --plan-patch /app/work/plan_patch.json \
  --sql-spec /app/work/sql_queries.json
```
*(Omit any `--rules-patch` / `--plan-patch` / `--sql-spec` flag not created; pass `--primary-input <spec>` only if overriding the auto-selected source.)*

`run_pipeline.py` prints a JSON summary containing `audit_passed`, `blocking_errors`, **`key_ledger_ids_for_backfill`**, and writes a 1-line-per-metric `/app/work/ledger_index.txt` plus `/app/output/analysis_report.md` (which ALREADY contains every Shapiro-Wilk, Brown-Forsythe, post-hoc, HC3 coefficient, VIF, Cook's D, and sensitivity table!).

**Efficiency tip**: Read `/app/output/analysis_report.md` (and `/app/work/ledger_index.txt` if you need extra IDs) in **1 single read** instead of writing multiple ad-hoc `python -c` JSON inspection one-liners!

### Call 4 — Inject Domain Synthesis via `extra_fields.json` + Re-Run Stage 5 (0.3s) & Verify External Replay

Write `/app/work/extra_fields.json` with domain-grounded scientific synthesis using **`{{M:<metric_id>}}`** placeholders (Stage 5 deterministically back-fills every `{{M:...}}` inside BOTH `analysis_report.md` Section 0 AND `result.json`, and blocks if any placeholder is unresolved!):

```json
{
  "summary": "Concise 2-sentence headline citing {{M:dataset.analyzed_rows}}, {{M:ols.compressive_strength.log_age.r_squared}}, etc.",
  "executive_summary": [
    "Key finding 1 with exact {{M:...}} citation and domain mechanism.",
    "Key finding 2 comparing competing models via Adj-R², AIC, BIC, and VIF."
  ],
  "answers": [
    {"id": "Q1", "question": "...", "answer": "Direct domain answer citing {{M:...}} and exact anomaly row IDs."},
    {"id": "Q2", "question": "...", "answer": "..."}
  ]
}
```
- Note: `executive_summary` and `question_answers` render Section 0 of `analysis_report.md` and are automatically omitted from `result.json` if `additionalProperties: false` forbids them. If the contract requires `answers` (e.g., `minItems=5`), putting your structured Q&A list in `answers` populates BOTH `analysis_report.md` Section 0 AND `result.json["answers"]`!
- **Canonical `metrics_ledger.json` ID patterns** (all indexed in `/app/work/ledger_index.txt` — never write `python -c` loops on `stage3_stats.json`):
  - Dataset & Cleaning: `dataset.analyzed_rows`, `dataset.column_count`, `clean.raw_rows`, `clean.clean_rows`, `clean.dropped_rows`, `clean.retention_pct`
  - Descriptives: `desc.<col>.n|mean|sd|median|iqr|min|max`
  - Group Tests: `group.<val>_by_<grp>.primary_test|primary_stat|primary_p|effect_name|effect_value|bf_stat|bf_p|welch_stat|welch_p`, per-group `group.<val>_by_<grp>.g_<level>.n|mean|sd|median|iqr|norm_p`, and post-hoc `group.<val>_by_<grp>.ph_<a>_vs_<b>.p_adj|p_holm|p_bh_fdr` (bind Games-Howell/Tukey/Dunn primary adjusted p to `.p_adj`, Holm to `.p_holm`, and BH-FDR strictly to `.p_bh_fdr` — never label `.p_adj` as BH-FDR!)
  - Correlations: `corr.<x>_vs_<y>.n|pearson_r|pearson_p|spearman_rho|spearman_p`
  - Named OLS Models: `ols.<target>.<model_id>.n|r_squared|adj_r_squared|rmse|mae|aic|bic|f_stat|f_p|max_cooks_d|high_influence_count`, per-term `ols.<target>.<model_id>.coef.<term>.est|se_hc3|p_hc3|vif` (and `ols.<target>.*` for the first model)
  - Sensitivity: `sensitivity.overall_robustness_verdict`, `sensitivity.<key>.conclusion_stable|raw_stable|no_out_stable|dedup_stable`, `sensitivity.lod_half.n_substituted|status|conclusion_stable|aic_rank_stable|ols_r_squared|ols_r2_delta`, and per-model `<LOD` comparisons `sensitivity.lod.<model_id>.null_n|lod_half_n|null_r_squared|lod_half_r_squared|r2_delta|null_key_p_hc3|lod_half_key_p_hc3|null_delta_aic|lod_half_delta_aic|stable` (IMPORTANT: whenever `conclusion_stable` is `false` or `aic_rank_stable` is `false`, explicitly report which predictor HC3 significance or within-policy AIC model ranking reverses under `NULL` vs `LOD/2` rather than claiming unconditional robustness; when any Raw comparison is `not_evaluated`, state "evaluated comparisons are stable" and enumerate unevaluated items; report per-metric statistics and exact group mean vs median without conflation, note `_raw_row_idx` lives in `cleaned_data_audited.csv`, avoid unverified "corrupted" speculation, and phrase non-significant results as "no statistically significant difference detected / 未检出差异" rather than asserting zero difference!)

Re-run Stage 5 (takes < 0.3s) and verify external-directory replay in ONE shell command:

```bash
"$PY" -B "$SKILL_DIR/scripts/stage5_report_audit.py" \
  --manifest /app/work/stage0_manifest.json \
  --profile /app/work/stage1_profile.json \
  --cleaning /app/work/stage2_cleaning_audit.json \
  --stats /app/work/stage3_stats.json \
  --ledger /app/work/metrics_ledger.json \
  --figures /app/work/figure_manifest.json \
  --extra-fields /app/work/extra_fields.json \
  --out-dir /app/output \
&& (cd /tmp && "$PY" -B /app/output/reproduce_analysis.py --execute --replay-dir /app/work/replay_check)
```

Confirm:
1. `stage5_report_audit`: `audit_passed=True`, `exit_code=0`, `unresolved=0`, `blocking_errors=0`.
2. `reproduce_analysis`: `replay_passed=True`, `mismatches=0`.
3. Deliver a concise final response summarizing all verified findings and output files.

---

## Core Scientific & Audit Standards

1. **Read Actual Files, Never Mutate `/input/*`**: SQLite opens strictly with `?mode=ro` + `PRAGMA query_only = ON`. Never silently drop rows; preserve `_raw_row_idx` lineage in `cleaned_data_audited.csv`.
2. **Assumption-Gated Testing & Robustness**: Check subgroup `n`, zero variance, normality (Shapiro-Wilk / Jarque-Bera), and Brown-Forsythe variance homogeneity; report both the assumption-gated test (e.g., Kruskal-Wallis + Dunn Holm/BH-FDR, One-Way ANOVA + true Tukey HSD via `studentized_range`, Welch ANOVA + true Games-Howell via `studentized_range`, honestly falling back to `pairwise_student_t_holm` / `pairwise_welch_t_holm` when `scipy` is absent) AND parametric Welch companion when applicable, standardized QR/SVD multi-model OLS with HC3 robust SE + VIF + Cook's D + AIC/BIC, 3-way sensitivity (Raw / No-IQR-Outliers / Deduplicated non-ID replicates), and automatic `<LOD` (`NULL` vs `LOD/2`) sensitivity.
3. **Zero Numeric Drift & Tripartite Limitations**: Every number traces to `metrics_ledger.json` via `{{M:...}}`. All output paths in `analysis_report.md` and `result.json` are portable relative paths inside `/app/output/` (never leaking `/app/work/`). Limitations separate cleanly into `missing_materials`, `cannot_determine`, and `execution_failures`.

## Reference Documentation & Boundaries

- Detailed methodology & rubrics: `references/workflow_contract.md`, `references/cleaning_and_alignment.md`, `references/statistical_decision_tree.md`, `references/visualization_and_backfill.md`, `references/failure_recovery_playbook.md`, `references/rubric_selfcheck_16.md`.
- Minimal synthetic demo: `examples/minimal_demo/README.md`.
- Out of scope: Distributed big-data engines (Spark/DuckDB clusters), Bayesian MCMC/mixed-effects models, and raw PDF/image OCR.
