---
name: scientific-multistep-analysis
description: "Orchestrate end-to-end, auditable multi-step scientific data analysis across tabular files (CSV/TSV/JSON/JSONL/XLSX) and read-only SQLite databases, covering schema/unit/dictionary alignment, cross-source parity checks, rule-precedence cleaning with row-level lineage, assumption-gated statistical testing (parametric/nonparametric routing, effect sizes, Holm/BH-FDR post-hoc, OLS diagnostics, raw-vs-cleaned sensitivity), same-source scientific plotting, deterministic metrics-ledger report back-fill, and Harbor output_contract verification. Use for any multi-step scientific tabular or SQLite data cleaning, statistical analysis, visualization, and reproducible reporting task."
---

# Scientific Multi-Step Data Analysis (`scientific-multistep-analysis`)

You orchestrate a verifiable 6-stage scientific data analysis pipeline where **every cleaned row traces back to its raw input, every statistical test is justified by explicit assumption checks, every chart binds to the exact analyzed dataset and post-conversion physical units, and every number in prose/tables/JSON is back-filled deterministically from one canonical `metrics_ledger.json`**.

All scripts in `scripts/` require **Python 3.9+ standard library only** (`sqlite3` and pure-stdlib `.xlsx` reader included, zero network calls) and automatically accelerate/enrich with `scipy` (Shapiro-Wilk, exact distributions) and `matplotlib` (300 DPI PNG + vector SVG with automatic writable `MPLCONFIGDIR` fallback) whenever preinstalled in the container.

---

## Six Non-Negotiable Iron Rules

1. **Read Actual Files First — Never Assume From Labels**: Always inspect `/input/case.json`, `task.md` (check `/input/task.md` and `./task.md`), data dictionaries, attribution notes, raw tables, and SQLite `sqlite_master`/`PRAGMA table_info` before forming hypotheses. Never assume standard row counts, column names, or dataset variants from memory.
2. **Never Mutate Raw Inputs or Drop Data Silently**: Open SQLite databases strictly read-only (`?mode=ro`), never modify `/input/*`, and never call silent `.dropna()` or `.drop_duplicates()`. Every rename, unit conversion, coercion, imputation, duplicate resolution, or outlier action must go through declarative `rules.json` with logged row deltas and `_raw_row_idx` lineage.
3. **Check Statistical Assumptions Before Choosing Tests**: Always verify subgroup `n`, zero variance, normality (Shapiro-Wilk / Jarque-Bera), and homogeneity of variance (Brown-Forsythe) before choosing Student `t` / Welch `t` / Mann-Whitney `U` or ANOVA / Welch ANOVA / Kruskal-Wallis. Always report effect sizes, multiple-testing corrections (Holm & BH-FDR), and **raw-vs-cleaned sensitivity checks** whenever cleaning alters rows or values.
4. **Single Source of Truth for Charts & Report Numbers**: Never type computed numbers from memory into reports or captions. Bind every figure to Stage 2's locked `cleaned_data.csv` and render every report number via `{{M:<metric_id>}}` from `metrics_ledger.json`, verified by Stage 5's zero-drift auditor.
5. **Surface Every Anomaly & Exception Honestly**: Empty tables, missing columns, encoding fallbacks, mixed types, divide-by-zero, zero-variance variables, SQL errors, and unexplainable anomalies must remain visible in `exceptions`/`warnings` and the final report. Never fabricate missing data, software state, or scores.
6. **Deliver a Complete Baseline Early, Then Refine**: Under Harbor limits (64 requests / 900 s), run `run_pipeline.py` on turn 1–2 to establish a complete, audited `/app/output/result.json` and evidence bundle immediately, then refine custom cleaning rules, SQL queries, statistical plans, and contract fields cleanly.

---

## Runtime Path Discovery

Locate `SKILL_DIR` dynamically (defaults to `/skills/weekly-skill` under Harbor, or the directory containing this `SKILL.md` in standalone runs). Always pass `-B` to `python3` (or `python`) so no `__pycache__` files are written into the Skill directory.

```bash
SKILL_DIR="${SKILL_DIR:-/skills/weekly-skill}"
[ -f "$SKILL_DIR/scripts/run_pipeline.py" ] || SKILL_DIR="$(pwd)"
mkdir -p /app/work /app/output
```

---

## Fast Path — One-Command End-to-End Baseline & Refinement (`run_pipeline.py`)

### 1. Zero-Config Immediate Baseline (Run First After Reading `/input/case.json` & `task.md`)

```bash
python3 -B "$SKILL_DIR/scripts/run_pipeline.py" \
  --case /input/case.json \
  --work /app/work \
  --out /app/output
```

This single command automatically:
- Inventories `/input/` (CSV/TSV/JSON/JSONL/XLSX/SQLite + dictionaries) and parses all Harbor `output_contract` variants (`required`, `required_keys`, `required_fields`, `expected_files`, `artifacts`, `additionalProperties: false`);
- Profiles every table/sheet and runs **dictionary-alias-aligned cross-source parity checks** (e.g., CSV snapshot vs SQLite table);
- Applies safe non-destructive cleaning defaults (`keep_flag` duplicates/outliers, row lineage `_raw_row_idx`);
- Runs assumption-gated statistics, auto-excludes constant OLS predictors, runs raw-vs-cleaned sensitivity checks, and writes `metrics_ledger.json`;
- Renders same-source scientific plots (300 DPI PNG + SVG when `matplotlib` is installed, pure-stdlib SVG otherwise);
- Back-fills `/app/output/analysis_report.md` (plus `report.md` if required by `expected_files`), automatically bundles verified audit evidence (`cleaned_data.csv`, `cleaned_data_audited.csv`, `stage1_profile.json`, `stage2_cleaning_audit.json`, `stage3_stats.json`, `metrics_ledger.json`, `figure_manifest.json`, `sql_results/`) into `/app/output/`, generates executable `/app/output/reproduce_analysis.py`, and writes a contract-verified `/app/output/result.json`.

### 2. Tailored Refinement for Case-Specific Rules, SQL Queries & Contract Fields

After inspecting `/app/work/stage1_profile.md`, `/app/work/stage3_stats.json`, and `/input/task.md`, write any needed declarative configs in `/app/work/` and re-run `run_pipeline.py` with overrides:

```bash
python3 -B "$SKILL_DIR/scripts/run_pipeline.py" \
  --case /input/case.json \
  --work /app/work \
  --out /app/output \
  --primary-input /input/<data_or_db::table> \
  --rules /app/work/rules.json \
  --plan /app/work/analysis_plan.json \
  --sql-spec /app/work/sql_queries.json \
  --extra-fields /app/work/extra_contract_fields.json
```

*(Omit any optional flag you do not need. For custom narrative layouts, also pass `--template /app/work/report_template.md` using `{{M:<metric_id>}}` placeholders.)*

---

## Modular Stage-by-Stage Execution (Stages 0–5, When Fine-Grained Control Is Needed)

You may also invoke each stage independently (all checkpoints live under `/app/work/`):

1. **Stage 0 (`stage0_discover.py`)**: `--case /input/case.json --out-manifest /app/work/stage0_manifest.json --init-result /app/output/result.json` *(full Harbor contract rules: `references/workflow_contract.md`)*.
2. **Stage 1 (`stage1_profile.py`)**: `--input <file1> [--input <db.sqlite>] [--dictionary <dict.json>] --out-json /app/work/stage1_profile.json --out-md /app/work/stage1_profile.md`. Passing `--dictionary` aligns aliased column names across CSV/SQLite/XLSX before cross-source parity diffing.
3. **Stage 2 (`stage2_clean.py`)**: `--input <source> --rules /app/work/rules.json --out-clean /app/work/cleaned_data.csv --out-audited /app/work/cleaned_data_audited.csv --out-audit /app/work/stage2_cleaning_audit.json [--sqlite-db <db.sqlite> --sql-spec /app/work/sql_queries.json --sql-out-dir /app/work/sql_results]` *(precedence & read-only SQL protocol: `references/cleaning_and_alignment.md`)*.
4. **Stage 3 (`stage3_stats.py`)**: `--input /app/work/cleaned_data.csv --raw-input <source> --cleaning-audit /app/work/stage2_cleaning_audit.json [--plan /app/work/analysis_plan.json] --out-stats /app/work/stage3_stats.json --out-ledger /app/work/metrics_ledger.json` *(decision tree & sensitivity rules: `references/statistical_decision_tree.md`)*.
   - Automatically reverse-maps renamed Stage 2 columns for raw-vs-cleaned sensitivity checks (`SENSITIVITY_COLUMN_UNMAPPED` emitted explicitly if a derived column cannot map) and automatically excludes zero-variance/constant predictors from OLS (`ZERO_VARIANCE_COLUMN` warning + `excluded_constant_features`).
5. **Stage 4 (`stage4_visualize.py`)**: `--input /app/work/cleaned_data.csv --stats /app/work/stage3_stats.json --cleaning-audit /app/work/stage2_cleaning_audit.json --out-dir /app/output/figures --out-manifest /app/work/figure_manifest.json` *(anti-distortion & converted-unit axis labels: `references/visualization_and_backfill.md`)*.
6. **Stage 5 (`stage5_report_audit.py`)**: `--manifest /app/work/stage0_manifest.json --profile /app/work/stage1_profile.json --cleaning /app/work/stage2_cleaning_audit.json --stats /app/work/stage3_stats.json --ledger /app/work/metrics_ledger.json --figures /app/work/figure_manifest.json [--template ...] [--extra-fields ...] --out-dir /app/output`.
   - `audit_passed: true` (`exit_code: 0`) confirms zero unresolved `{{M:...}}` placeholders, zero Stage 2→3 row-count drift, zero figure source/metric drift, zero leaked secrets, and all `output_contract` fields bound.
   - Blocking integrity failures exit with process code `2` and record `"audit_passed": false, "exit_code": 2` inside `/app/output/stage5_audit_report.json` (treat `stage5_audit_report.json -> audit_passed` as the primary machine-readable gate).
   - Verify exact numerical reproducibility anytime via `python3 -B /app/output/reproduce_analysis.py --execute`.

---

## Applicable Scope, Boundaries & Failure Recovery

- **Applicable**: Multi-step scientific tabular data (CSV/TSV/JSON/JSONL/XLSX) and read-only SQLite databases requiring schema/dictionary alignment, auditable cleaning, SQL querying, assumption-gated statistics, correlation/OLS regression, scientific charts, and reproducible zero-drift reports.
- **Out of Scope / Limits**: Distributed big-data engines (Spark/DuckDB clusters), Bayesian MCMC/hierarchical mixed models unless added via custom script in `/app/work/` and merged into `metrics_ledger.json`, or raw unstructured PDF/image extraction (use container tools in `environment/resources.yaml` to extract structured tables before Stage 1).
- **Failure Recovery**: Consult `references/failure_recovery_playbook.md` for structured handling of `EMPTY_TABLE`, `MISSING_COLUMN`, `MIXED_TYPE_COLUMN`, `ENCODING_FALLBACK`, `ZERO_VARIANCE_COLUMN`, `DIVIDE_BY_ZERO`, `SQL_QUERY_ERROR`, `SQL_READONLY_VIOLATION`, `SENSITIVITY_COLUMN_UNMAPPED`, `PERMISSION_DENIED`, and budget pressure.
- **Minimal Runnable Example**: See `examples/minimal_demo/README.md` (clearly labeled synthetic demo).
