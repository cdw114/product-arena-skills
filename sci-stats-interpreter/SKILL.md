---
name: sci-stats-interpreter
description: >-
  Scientific statistical analysis, data quality auditing, design-first & assumption-audited
  inference, matched effect sizes with 95% confidence intervals, publication-grade visualization,
  and calibrated result interpretation. Supports CSV/TSV (UTF-8, UTF-16, GB18030, Shift-JIS),
  Excel (.xlsx), JSON, and read-only SQLite databases with multi-source content parity,
  >50% missingness blocking, strict nested output contracts, zero-drift reports, and
  off-site reproducible replay.
---

# Scientific Statistical Analysis & Result Interpretation (`sci-stats-interpreter`)

## Core Workflow Discipline

1. **NEVER read Skill internals (shell or Python)**: Do NOT `cat`, `head`, `sed`, `grep`, `ls`, or Python `open()`/`inspect` any file under `$S/scripts/`, `$S/references/`, `$S/SUBMISSION.md`, or `$S/README.md`, and **NEVER** run `--help`. Everything needed is here.
2. **Run `auto-suite` FIRST & trust `$O/report.md`**: It handles multi-encoding, `.xlsx`, read-only SQLite (WAL-safe, `typeof()`, broken views), multi-source parity, units, `<LOD`/sentinels, `>50%` missingness blocking, figures, and nested contracts. After `auto-suite`, read `$O/report.md` ONCE and write `$W/plan_patch.json` directly with your file-write tool — do **NOT** run ad-hoc Python probes on `stats_summary.json`, `result.json`, `correlation_matrix.json`, or `cleaning_audit.json` when `report.md` already has the numbers.
3. **Design-First & Strict Extensibility Gate**: Lock a pre-specified test via `"method"` in `plan_patch.json`. Write a `$W` script **ONLY** when `task.md` explicitly demands an unmodeled estimator (mixed-effects, repeated-measures ANOVA, logistic/Poisson/Cox, survival) — **NEVER** for standard group, paired, correlation, OLS, or contingency tasks. Use `"contract_bindings"` (`{"$from": "/..."}`) **ONLY** when `auto-suite` reports non-empty `unresolved_fields` or `schema_errors`.
4. **Zero-Drift Number & Extra-File Discipline**: Copy numbers in `"report_note"`, `"extra_files"`, or `"extra_fields"` verbatim from `$O/report.md`, `metrics_ledger.json` (`{{M:...}}`), or a verified `$W` script; never hand-edit `$O/report.md`. **NEVER** write contract extra deliverables (e.g., `executive_brief.md`) directly into `$O/` — always pass them inside `plan_patch.json["extra_files"]` so `auto-suite` expands `{{M:...}}` and embeds them into `reproduce_analysis.py`.
5. **STOP IMMEDIATELY once replay passes**: When `reproduce_analysis.py --execute` prints `"passed": true` and `"mismatches": 0`, emit **zero** further tool calls and deliver your concise final response in `task.md`'s language.

## Exact 3-Step Workflow (Target: 6–10 Tool Calls Total)

### Step 1 — Read Contract, Task & Environment Only (1 call)
Check input filenames in `${INPUT_DIR:-/input}` and read ONLY `case.json`, `task.md`, `material.json` / `environment/resources.yaml` (if present), and any `artifacts/*` workorder JSON/MD.

### Step 2 — Run `auto-suite`, Then Apply ONE Unified `--plan-patch` (2–4 calls)
```bash
S="${SKILL_DIR:-/skills/weekly-skill}"; I="${INPUT_DIR:-/input}"; W="${WORK_DIR:-/app/work}"; O="${OUTPUT_DIR:-/app/output}"
mkdir -p "$W" "$O"
python3 -B "$S/scripts/run_stat_audit.py" auto-suite --input-dir "$I" --out "$O" --work "$W" --alpha 0.05 --seed 42
```

**Step 2b — Single Unified `--plan-patch` Pass (1 pass max)**:
1. Read `$O/report.md` with your file-read tool (read `$O/metrics_ledger.json` only if `pending_expected_files` / `unresolved_fields` require `{{M:...}}` tokens).
2. Write **ONE** `$W/plan_patch.json` containing:
   - **`"report_note"`** (4–6 crisp Markdown bullets strictly in `task.md`'s language — pure academic Chinese when Chinese, pure English when English — rendered as `§0.3`): answer every research question in domain context citing verbatim estimates, pointwise/simultaneous 95% CIs, p-values, permutation p (if small-N), and sensitivity (`direction_flip` / `outside_primary_ci`); calibrate non-significance (`p >= alpha` ≠ equivalence/zero effect), distinguish pooled vs within-group/adjusted associations from causation, and note that Mann-Whitney / Kruskal-Wallis compare rank distributions rather than medians if shapes differ.
   - Plus (in the **same** JSON, **ONLY** if required by `task.md`/workorders or if `auto-suite` reported `unresolved_fields`/`pending_expected_files`): `"units"`, `"categorical_columns"`, `"group_order"`, confirmed `"missing_sentinels"`, `"sql_query"`, `"derive"`, `"add_analyses"`, `"extra_files"`, `"extra_fields"`, or `"contract_bindings"`. Do NOT add redundant `add_analyses` when §3 / §3.M / §3.S already cover them.
3. Re-run `auto-suite` **ONCE** adding `--plan-patch "$W/plan_patch.json"`.

### Step 3 — Off-Site Reproducibility Replay & Hard Stop (1 call)
```bash
O="${OUTPUT_DIR:-/app/output}"
cd /tmp && python3 -B "$O/reproduce_analysis.py" --execute
```
When stdout prints `{"passed": true, ..., "mismatches": 0}` → **STOP IMMEDIATELY** and write your calibrated final summary in `task.md`'s language.

## Compact JSON Cheat Sheet (`plan_patch.json`)

```json
{
  "sql_query": "SELECT ... FROM t1 JOIN t2 ON ... WHERE ...",
  "missing_sentinels": [-999, 9999],
  "id_column": "record_id",
  "units": {"col_without_header_unit": "mm^3"},
  "categorical_columns": ["integer_tier_col"],
  "group_order": ["Control", "Low", "Mid", "High"],
  "derive": [{"name": "ratio_ab", "op": "ratio", "left": "a", "right": "b", "unit": "ratio"}],
  "add_analyses": [
    {"name": "paired_long", "design": "paired", "pair_col": "subject_id", "group": "visit", "outcome": "score", "group_order": ["Post", "Pre"], "method": "paired_t"},
    {"name": "ols_sub", "design": "ols", "outcome": "y", "predictors": ["x1", "g"], "where": {"cohort": ["A"]}}
  ],
  "drop_analyses": ["unneeded_name"],
  "report_note": "- **核心效应与量纲意义**：...\n- **非显著结果与不确定性边界**：...\n- **分层/混杂与因果边界**：...",
  "extra_files": {"executive_brief.md": "# Brief\n- Encoding: {{M:source_encoding}}, N={{M:raw_row_count}}\n"},
  "extra_fields": {"custom_contract_key": "verified_value"},
  "contract_bindings": {"custom_nested": {"p": {"$from": "/stats/analyses/0/result/primary_test/p_value"}}}
}
```
- `derive.op`: `ratio`, `diff`, `sum`, `product`, `log`, `log10`, `zscore`, or arithmetic `formula`.
- `design` specs (all accept optional `"where": {"col": ["v1"]}` & `"method"` lock):
  - `group`: `outcome`, `group` (opt `group_order`, `method`: `welch`/`student`/`mann_whitney`/`anova`/`welch_anova`/`kruskal`)
  - `paired` / `friedman`: wide (`col1`, `col2`, opt `group`) **or** long (`pair_col`, `group`, `outcome`, opt `group_order`; 2 levels -> `paired_t`/`wilcoxon`, `>=3` levels -> Friedman + pairwise Wilcoxon)
  - `one_sample`: `outcome`, `mu0` (`method`: `t`/`wilcoxon`) **or** proportion `outcome`, `p0`, `success_level`
  - `corr`: `x`, `y` (opt `group`, `method`: `pearson`/`spearman`); `ols`: `outcome`, `predictors` (supports `"a:b"`/`"a*b"` interactions, opt `adjust_for`); `contingency`: `row_var`, `col_var`.
- `{{M:...}}` tokens expand strictly from `metrics_ledger.json`. Fallback subcommands: `inspect`, `query`, `run`, `verify`.

## Built-In Statistical & Calibration Guardrails

- **Data Hygiene**: Never zero-impute missing or `<LOD` censored values; >50% missing numeric columns are blocked from inference; dual IQR+MAD outliers and keyless exact duplicates are retained in primary tables and audited in sensitivity matrices (including `direction_flip`, `outside_primary_ci`, and full `Cook's D > 4/n` refit).
- **Diagnostics & Multiplicity**: Shapiro-Wilk + Brown-Forsythe Levene + small-N permutation checks (Kruskal `min(n)<10`, Spearman `n<30`), matched effect sizes with 95% pointwise CIs plus simultaneous Bonferroni CIs for multi-test families, and Holm / BH-FDR control.
- **Calibrated Wording**: `p < alpha` ≠ causation or practical significance; `p >= alpha` ≠ equivalence; 95% CIs bound parameter precision, not individual spread; separate missing materials, ambiguous/cannot-determine items, and execution failures cleanly.
