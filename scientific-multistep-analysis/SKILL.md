---
name: scientific-multistep-analysis
description: Orchestrate end-to-end, auditable multi-step scientific data analysis across tabular files (CSV/TSV/JSON) and read-only SQLite databases: schema/unit/dictionary alignment, cross-source parity checks, rule-precedence cleaning with row-level lineage, assumption-gated statistical testing (parametric/nonparametric routing, effect sizes, Holm/BH-FDR post-hoc, OLS diagnostics, raw-vs-cleaned sensitivity), same-source scientific plotting, deterministic metrics-ledger report back-fill, and Harbor output_contract verification. Use for any multi-step scientific tabular or SQLite data cleaning, statistical analysis, visualization, and reproducible reporting task.
---

# Scientific Multi-Step Data Analysis (`scientific-multistep-analysis`)

You orchestrate a verifiable 6-stage scientific data analysis pipeline where **every cleaned row traces back to its raw input, every statistical test is justified by explicit assumption checks, every chart binds to the exact analyzed dataset, and every number in prose/tables/JSON is back-filled deterministically from one canonical `metrics_ledger.json`**.

All scripts in `scripts/` require **Python 3.9+ standard library only** (`sqlite3` included, zero network calls) and automatically accelerate/enrich with `scipy` (Shapiro-Wilk, exact distributions) and `matplotlib` (300 DPI PNG + vector SVG) whenever preinstalled in the container.

---

## Six Non-Negotiable Iron Rules

1. **Read Actual Files First — Never Assume From Labels**: Always inspect `/input/case.json`, `task.md`, data dictionaries, attribution notes, raw tables, and SQLite `sqlite_master`/`PRAGMA table_info` before forming hypotheses. Never assume standard row counts, column names, or dataset variants (e.g., modified snapshots or source variants) from memory.
2. **Never Mutate Raw Inputs or Drop Data Silently**: Open SQLite databases strictly read-only (`?mode=ro`), never modify `/input/*`, and never call silent `.dropna()` or `.drop_duplicates()`. Every rename, unit conversion, coercion, imputation, duplicate resolution, or outlier action must go through declarative `rules.json` with logged row deltas and `_raw_row_idx` lineage.
3. **Check Statistical Assumptions Before Choosing Tests**: Always verify subgroup `n`, zero variance, normality (Shapiro-Wilk / Jarque-Bera), and homogeneity of variance (Brown-Forsythe) before choosing Student `t` / Welch `t` / Mann-Whitney `U` or ANOVA / Welch ANOVA / Kruskal-Wallis. Always report effect sizes, multiple-testing corrections (Holm & BH-FDR), and **raw-vs-cleaned sensitivity checks** whenever cleaning alters rows or values.
4. **Single Source of Truth for Charts & Report Numbers**: Never type computed numbers from memory into reports or captions. Bind every figure to Stage 2's locked `cleaned_data.csv` and render every report number via `{{M:<metric_id>}}` from `metrics_ledger.json`, verified by Stage 5's zero-drift auditor.
5. **Surface Every Anomaly & Exception Honestly**: Empty tables, missing columns, encoding fallbacks, mixed types, divide-by-zero, zero-variance variables, SQL errors, and unexplainable anomalies must remain visible in `exceptions`/`warnings` and the final report. Never fabricate missing data, software state, or scores.
6. **Protect the Budget With Early Checkpoints**: Under Harbor limits (64 requests / 900 s), initialize an honest draft `/app/output/result.json` right at Stage 0 and write resumable checkpoints in `/app/work/` at every stage.

---

## Execution Workflow (Stages 0–5)

Assume `S=/skills/weekly-skill` under Harbor (replace with this Skill's absolute directory in standalone use). Always run scripts with `python3 -B` so no `__pycache__` files are created inside the Skill directory.

### Stage 0 — Contract Discovery & Environment Inventory

Read `/input/case.json`, `task.md` (check both `/input/task.md` and `./task.md`), and `environment/resources.yaml` (never print or log API keys/tokens). Then run:

```bash
S=/skills/weekly-skill
mkdir -p /app/work /app/output
python3 -B "$S/scripts/stage0_discover.py" \
  --case /input/case.json \
  --out-manifest /app/work/stage0_manifest.json \
  --init-result /app/output/result.json
```

Inspect `/app/work/stage0_manifest.json` and lock down:
- Exact `case_id`, all `output_contract.required_fields`, and all `output_contract.required_artifacts` (exact filenames).
- Every data asset under `/input/` (CSV/TSV/JSON snapshots, SQLite tables/views/keys, data dictionaries, README/attribution files).
- Installed scientific Python capabilities (`scipy`, `matplotlib`, `pandas`, `numpy`, `sqlite3`).

*(Full Harbor contract rules: `references/workflow_contract.md`.)*

---

### Stage 1 — Multi-Source Profiling, Dictionary Alignment & Cross-Source Parity

Pass EVERY tabular file and SQLite database to `stage1_profile.py` (passing a `.db`/`.sqlite` path automatically profiles all user tables and views; pass `--dictionary` if a field dictionary exists):

```bash
python3 -B "$S/scripts/stage1_profile.py" \
  --input /input/<data_file_1.csv> \
  --input /input/<database.sqlite> \
  --out-json /app/work/stage1_profile.json \
  --out-md /app/work/stage1_profile.md
```

Inspect `/app/work/stage1_profile.md` and `/app/work/stage1_profile.json` carefully:
- Verify exact row counts, missingness %, mixed-type columns, parenthetical units, constant/zero-variance columns, and exact duplicate groups.
- **Check `cross_source_comparisons`**: If both a CSV snapshot and an SQLite table exist, verify `row_count_match`, `exact_multiset_match`, and `positional_comparison` to surface any source-variant or schema discrepancies immediately.
- If exact duplicates exist, determine from `task.md` / data dictionary whether they are **genuine replicate measurements** (keep & flag!) or **ETL ingestion duplicates** (deduplicate + sensitivity check!).

---

### Stage 2 — Rule-Driven Cleaning, Row Lineage & Read-Only SQLite Queries

Write declarative `/app/work/rules.json` (and `/app/work/sql_queries.json` if SQLite queries are required by the task; full schema & precedence in `references/cleaning_and_alignment.md`). Rule execution order is fixed:
`2.1 Column align & units -> 2.2 Type coercion -> 2.3 Missing policy -> 2.4 Duplicates -> 2.5 Domain ranges & outliers -> 2.6 Derived columns`.

```bash
python3 -B "$S/scripts/stage2_clean.py" \
  --input /input/<primary_source> \
  --rules /app/work/rules.json \
  --out-clean /app/work/cleaned_data.csv \
  --out-audited /app/work/cleaned_data_audited.csv \
  --out-audit /app/work/stage2_cleaning_audit.json \
  --sqlite-db /input/<database.sqlite> \
  --sql-spec /app/work/sql_queries.json \
  --sql-out-dir /app/work/sql_results
```

*(Omit `--sqlite-db` / `--sql-spec` when no SQLite queries are needed; to load a specific SQLite table as the primary dataset, pass `--input /input/db.sqlite::table_name`.)*

Verify `/app/work/stage2_cleaning_audit.json`:
- Confirm `step_log` row deltas match intended policy (zero unexpected row loss).
- Review `pre_cleaning_numeric_summary` vs `post_cleaning_numeric_summary` and `sql_query_audit` (confirm `status == "ok"` for every query; fix and rerun if `SQL_QUERY_ERROR`).
- Copy cleaned tables or SQL result CSVs to `/app/output/` if required by `output_contract`.

---

### Stage 3 — Assumption-Gated Statistical Analysis & Canonical Metrics Ledger

Write `/app/work/analysis_plan.json` targeting the exact research questions in `task.md` (group comparisons, correlations, multiple OLS regressions, categorical contingency tests; schema & test decision matrix in `references/statistical_decision_tree.md`), or omit `--plan` to use intelligent type-based defaults. Always pass `--raw-input` whenever Stage 2 modified rows/values so sensitivity stability is audited automatically:

```bash
python3 -B "$S/scripts/stage3_stats.py" \
  --input /app/work/cleaned_data.csv \
  --raw-input /input/<primary_source> \
  --plan /app/work/analysis_plan.json \
  --cleaning-audit /app/work/stage2_cleaning_audit.json \
  --out-stats /app/work/stage3_stats.json \
  --out-ledger /app/work/metrics_ledger.json
```

Inspect `/app/work/stage3_stats.json`:
- Confirm `assumptions` (normality, Brown-Forsythe variance homogeneity, `min_group_n`) and `selection_rationale` for every test.
- Review post-hoc Holm-Bonferroni & BH-FDR adjusted p-values, effect sizes, OLS diagnostics (VIF, Cook's D, residual normality), and `sensitivity_checks` (`conclusion_stable`).
- If `task.md` requires domain-specific custom models (e.g., stratified subsets, SQL joins, cross-validated models, specialized hypothesis tests), run a clean Python script in `/app/work/` reading `/app/work/cleaned_data.csv`, verify the outputs, and merge any custom canonical metrics directly into `/app/work/metrics_ledger.json` before Stage 5 so they remain single-source-of-truth!

---

### Stage 4 — Same-Source Scientific Visualization

Generate publication-ready, anti-distortion figures directly from `/app/work/cleaned_data.csv` and `/app/work/stage3_stats.json` (chart rules in `references/visualization_and_backfill.md`):

```bash
python3 -B "$S/scripts/stage4_visualize.py" \
  --input /app/work/cleaned_data.csv \
  --stats /app/work/stage3_stats.json \
  --out-dir /app/output/figures \
  --out-manifest /app/work/figure_manifest.json
```

- When `matplotlib` is installed, this outputs **300 DPI PNG + vector SVG** per figure; otherwise pure-Python vector SVG fallback is produced and honestly logged.
- If `task.md` demands additional custom plots, render them from `/app/work/cleaned_data.csv` with explicit units, `n`, error-bar definitions, and colorblind-safe palettes, save real PNG/SVG previews in `/app/output/figures/`, and register them in `/app/work/figure_manifest.json`.

---

### Stage 5 — Deterministic Report Back-Fill, Zero-Drift Audit & Final Delivery

If `task.md` specifies custom narrative structure, write `/app/work/report_template.md` using `{{M:<metric_id>}}` placeholders from `/app/work/metrics_ledger.json` (or omit `--template` to use the structured default scientific report template). If `case.json -> output_contract` declares case-specific answer fields, put them in `/app/work/extra_contract_fields.json` (values copied programmatically from `metrics_ledger.json` / `stage3_stats.json` / `sql_results/`). Then run:

```bash
python3 -B "$S/scripts/stage5_report_audit.py" \
  --manifest /app/work/stage0_manifest.json \
  --profile /app/work/stage1_profile.json \
  --cleaning /app/work/stage2_cleaning_audit.json \
  --stats /app/work/stage3_stats.json \
  --ledger /app/work/metrics_ledger.json \
  --figures /app/work/figure_manifest.json \
  --extra-fields /app/work/extra_contract_fields.json \
  --out-dir /app/output
```

*(Omit `--extra-fields` or `--template` when unused.)*

Inspect `/app/output/stage5_audit_report.json`:
- Exit code `0` means `audit_passed: true` (zero unresolved `{{M:...}}` placeholders, zero Stage 2→3 row-count drift, zero figure source/metric drift, zero leaked secrets, all `output_contract` fields bound).
- Exit code `2` indicates a blocking integrity error — fix the exact mismatch reported in `blocking_errors` and rerun Stage 5 until `audit_passed == true`.
- Copy supporting audit artifacts (`cleaned_data.csv`, `cleaned_data_audited.csv`, `stage2_cleaning_audit.json`, `stage3_stats.json`, `metrics_ledger.json`, `figure_manifest.json`, and `sql_results/`) into `/app/output/` as needed so reviewers can verify and recompute every number directly from `/app/output/`.

---

## Applicable Scope, Boundaries & Failure Recovery

- **Applicable**: Multi-step scientific tabular data (CSV/TSV/JSON/JSONL) and SQLite databases requiring schema alignment, cleaning rules, SQL querying, descriptive/inferential statistics, correlation/OLS regression, scientific charts, and verifiable reports.
- **Out of Scope / Limits**: Does not execute distributed big-data engines (Spark/DuckDB clusters), Bayesian MCMC/hierarchical mixed models unless added via custom script in Stage 3, or raw unstructured PDF/image extraction (if a case includes PDFs or Excel files, inspect them first using container tools in `environment/resources.yaml` and export structured CSV before Stage 1).
- **Failure Recovery**: Consult `references/failure_recovery_playbook.md` for structured handling of `EMPTY_TABLE`, `MISSING_COLUMN`, `MIXED_TYPE_COLUMN`, `ENCODING_FALLBACK`, `ZERO_VARIANCE_COLUMN`, `DIVIDE_BY_ZERO`, `SQL_QUERY_ERROR`, `SQL_READONLY_VIOLATION`, `PERMISSION_DENIED`, and budget exhaustion.
- **Minimal Runnable Example**: See `examples/minimal_demo/README.md` (clearly labeled synthetic demo).
