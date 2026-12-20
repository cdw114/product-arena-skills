---
name: sci-stats-interpreter
description: "Evidence-first statistical analysis and calibrated result interpretation for scientific tables (CSV/TSV/JSON/inline JSON) and read-only SQLite databases: compile embedded case.json analysis_plan and derived/binned columns, audit missingness/sentinels/units/duplicates/outliers/SQLite typeof() with row-level quality ledgers, run assumption-gated group/paired/correlation/OLS(HC3+VIF+Cook's D)/contingency tests with exact effect sizes and CIs, render 300-DPI CJK-safe figures, and finalize strict Harbor output_contract bundles."
---

# Statistical Analysis & Result Interpretation (`sci-stats-interpreter` v3.1.2)

Use this Skill whenever a scientific task asks you to audit tabular/database measurements, summarize distributions, compare groups or paired conditions, quantify correlation/regression/contingency associations, compute effect sizes and confidence intervals, or deliver a reproducible statistical evidence bundle.

- **Scope boundary**: Covers data-quality & unit auditing, descriptive statistics, assumption-gated inferential statistics, matched effect sizes, confidence intervals, diagnostic figures, and guarded scientific interpretation. Does **not** perform prospective experimental design, power/sample-size planning, causal claims from observational data, or full manuscript drafting.

---

## Non-Negotiable Scientific & Operating Rules

1. **Inspect actual runtime files first.** Read `/input/task.md`, `/input/case.json`, `/input/material.json`, and any `/input/artifacts/*` or `environment/resources.yaml`. Never substitute memorized values for UCI Concrete, Iris, Wine, or any named dataset; every reported number must come from executing code on the supplied files.
2. **Zero silent cleaning.** Never impute missing values with `0`. Retain missing/unparseable tokens as `NA` with 0-based row-level provenance (`audit/row_quality_audit.csv` and `evidence/raw_snapshot.csv` share identical 0-based `_raw_row_index`). Flag Tukey-IQR and MAD outliers without silently deleting them. Without a unique primary-key ID, retain exact-duplicate feature rows in the primary table and report exact-deduplicated sensitivity alongside.
3. **Distinguish confirmatory vs. exploratory mode.** When `case.json`, `material.json`, or `--plan` specifies an explicit `analysis_plan` operation (or `--plan-patch` sets `"replace_analyses": true`), execute in **`confirmatory`** mode (still auditing assumptions and reporting sensitivity counterparts). Standalone `group_order` without an `analysis_plan` orders group contrasts while keeping **`exploratory`** screening mode, where familywise Holm and BH-FDR adjusted $p$-values must be reported without shopping across tests.
4. **Always pair $p$-values with magnitude, direction, units, and CIs.** Report test statistic, degrees of freedom, exact $p$-value, raw-unit estimate with 95% CI, and design-matched standardized effect size with 95% CI (Hedges' $g$ with noncentral-$t$ numerical inversion CI under SciPy or Johnson–Welch analytical approximation under pure-stdlib fallback; Hodges–Lehmann shift with exact untied Mann–Whitney $U$ order-statistic CI for $N \le 28$, asymptotic normal rank approximation otherwise, plus bootstrap CI; $\omega^2$ / $\epsilon^2$; Cramér's $V$; or OLS $B$ / $\beta$ with Breusch–Pagan $\to$ HC3 robust SE, VIF, and Cook's $D$).
5. **Calibrated, non-overstated interpretation.** $p < \alpha$ is evidence against the null model, **not** proof of causal efficacy or practical importance. $p \ge \alpha$ is absence of decisive evidence, **not** proof of zero difference or equivalence. A 95% parameter CI is **not** a 95% range of individual observations. Two-sided Mann–Whitney $U$ and Kruskal–Wallis $H$ detect distribution or rank-sum differences (significance does **not** automatically prove first-order stochastic dominance, and reflects a pure location/median shift only under similar distribution shapes); paired Wilcoxon targets the symmetry center of paired differences. Missingness mechanisms (MCAR/MAR/MNAR) cannot be identified from observed values alone.
6. **Complete the exact `output_contract` without fabrication.** Never leave `pending_contract_keys` unresolved. Map custom contract keys from `/app/output/analysis_evidence.json` via `finalize`, and confirm `verify` exits `0` (`all_pass: true`) before answering.

---

## 3-Step Golden Workflow (Budget-Safe: Typically 5–20 Tool Calls, Well Under 64 Cap)

> **4 Operational & Budget Rules**:
> 1. **Do NOT read, `grep`, or `sed` `$SKILL_DIR/scripts/*.py` source files**, and **never** write custom Python scripts or extra `.py`/`.json` files into `/app/output/`. Always invoke `"$PY" -B "$SKILL_DIR/scripts/run_stat_audit.py" ...` directly after inspecting `/input` (`ls /input`, `/input/task.md`, `/input/case.json`).
> 2. After Step 1, inspect `status`, `sql_object` (actual table/query loaded), primary question, and valid `n` **before** `pending_contract_keys`, and read **`/app/work/evidence_digest.json`** (a compact `< 8 KB` target digest of all test statistics, exact $p$-values, familywise Holm/BH $p$-values & `familywise_extremes`, primary-test-matched effect sizes, `unit_conversions`, SQLite `storage_classes` anomalies, and SQLite-vs-CSV parity, with full details indexed in `stats_summary.json`) in **1 call** instead of writing multi-turn scripts to explore `analysis_evidence.json` (Tukey/Games-Howell deep tails $< 10^{-11}$ already use cancellation-free saddle-point integration down to $\sim 10^{-305}$; do not write external quadrature scripts).
> 3. Use `finalize` **immediately** once the statistical run is complete and only contract fields remain pending — lock a valid `verify`-passing `/app/output/result.json` **first**! If `status` is `failed`/`partial` due to missing columns, wrong SQL table, or blocked required operations, fix via `--plan-patch` / `--sql-table` / `--sql-query` first (`--plan` belongs to `run`; `auto-suite` uses `--plan-patch`; `< 1 KB` is a conciseness guideline, not a hard size cap; use `"replace_analyses": true` + `"analyses"` when a specific test must become `analyses[0]` for primary scalar auto-mapping).
> 4. After `verify` exits `0`, run `cd /tmp && "$PY" -B /app/output/reproduce_analysis.py` (or check `status`, `case_id`, key numbers, and chart `font_audit_status` warnings) and respond immediately.

Set `SKILL_DIR` (installed at `/skills/weekly-skill` in Harbor) and `PY` (`python3 -B` so zero `.pyc` files are written):

```bash
PY="$(command -v python3 || command -v python)"
SKILL_DIR="${SKILL_DIR:-/skills/weekly-skill}"
[ -f "$SKILL_DIR/scripts/run_stat_audit.py" ] || SKILL_DIR="$(pwd)"
mkdir -p /app/work /app/output
```

### Step 1 — Run `auto-suite` on the Actual Input

```bash
"$PY" -B "$SKILL_DIR/scripts/run_stat_audit.py" auto-suite \
  --input-dir /input \
  --out /app/output \
  --work /app/work \
  --alpha 0.05 \
  --seed 42
```

What this single command automatically executes and writes to `/app/output`:
- Recursively discovers `/input/case.json`, `/input/task.md`, `/input/material.json`, `/input/artifacts/*`, all CSV/TSV/JSON/inline tables, data dictionaries, and read-only SQLite databases (with per-column `SELECT typeof(col)` affinity auditing and SQLite-vs-CSV parity checks).
- Compiles any embedded `case.json` `analysis_plan` (`confirmatory` mode), declarative `derive` columns (interval/quantile bins, ratios, logs, safe arithmetic formulas), `group_order`, and embedded read-only SQL queries; otherwise runs the full schema-adapted `exploratory` statistical battery across all numeric/categorical features (up to 25 outcomes, integer-coded class auto-promotion, pairwise Spearman/Pearson correlation matrix + heatmap, multiple OLS + HC3 + VIF + Cook's $D$, paired tests, and contingency tables with 2×2 zero-cell Fisher supplement).
- Emits `analysis_evidence.json` (untouched full evidence store), `result.json`, `report.md` (with Section 0 Executive Evidence Summary), `cleaned_data.csv`, `evidence/raw_snapshot.csv`, `audit/row_quality_audit.csv`, `cleaning_audit.json`, `stats_summary.json`, `figures/fig*.png|svg`, `reproduce_analysis.py`, and `run.log`.

### Step 2 — Align with `task.md` & Refine via `< 1 KB` Patch (Only If Needed)

Read `/input/task.md`, `/input/case.json`, `/app/output/report.md`, and the JSON summary printed by Step 1:
- If the task asks for a specific subgroup filter (`SELECT ... WHERE ...`), custom SQLite `JOIN`, explicit missing sentinel (e.g. `-999`), explicit deduplication policy, derived ratio/bin, or a specific model/comparison not yet in `stats_summary.json`, write a compact **`< 1 KB` `/app/work/plan_patch.json`** (never rewrite a giant plan from scratch!):
  ```json
  {
    "missing_sentinels": [-999],
    "derive": [{"name": "wc_ratio", "op": "ratio", "left": "water", "right": "cement", "unit": "mass_ratio"}],
    "add_analyses": [
      {"name": "primary_comparison", "design": "group", "outcome": "actual_outcome", "group": "actual_group", "requested_method": "auto", "group_order": ["control", "treatment"]}
    ]
  }
  ```
  Then re-run Step 1 adding `--plan-patch /app/work/plan_patch.json` (or `--sql-query "SELECT ..."`).

### Step 3 — Finalize Custom `output_contract` Keys & Verify (`all_pass: true`)

Check `contract_fill_status` and `pending_contract_keys` in Step 1's stdout (and inspect `/input/case.json`'s `output_contract`):
- Unambiguous standard/statistical contract fields (`primary_result`, `p_value` / `primary_p_value`, `hedges_g`, `mean_difference_ci`, `cleaned_rows`, `descriptives`, `exceptions`, etc.) are auto-mapped with strict JSON Schema type checking.
- **Whenever `pending_contract_keys` is non-empty** (or you want to refine any top-level contract field with exact domain answers), pull the real computed numbers from `/app/output/analysis_evidence.json` into `/app/work/contract_values.json` and run **`finalize`**:

```bash
"$PY" -B "$SKILL_DIR/scripts/run_stat_audit.py" finalize \
  --out /app/output \
  --values /app/work/contract_values.json \
  --case-json /input/case.json
```

Finally, confirm independent verification passes (`exit 0`, `"all_pass": true`):

```bash
"$PY" -B "$SKILL_DIR/scripts/run_stat_audit.py" verify \
  --out /app/output \
  --case-json /input/case.json
```

### Granular Subcommands (Advanced / Standalone Inspection & SQL)

```bash
# Schema & contract discovery only (no hypothesis testing)
"$PY" -B "$SKILL_DIR/scripts/run_stat_audit.py" inspect --input-dir /input --out /app/work/intake_manifest.json

# Audited read-only SQLite query (SELECT / WITH / PRAGMA only; ?mode=ro enforced)
"$PY" -B "$SKILL_DIR/scripts/run_stat_audit.py" query \
  --db /input/<db.sqlite> --sql "SELECT ..." \
  --out-csv /app/work/extracted.csv --audit-json /app/work/query_audit.json

# Explicit single-dataset or declarative plan.json execution
"$PY" -B "$SKILL_DIR/scripts/run_stat_audit.py" run \
  --data /input/<table_or_db> --case-json /input/case.json --plan /app/work/plan.json \
  --out /app/output --work /app/work --alpha 0.05 --seed 42
```

---

## Companion References, Templates & Illustrative Demo

- Statistical routing, assumption gates, exact effect-size CIs & chart rules: [references/statistical_decision_rules.md](references/statistical_decision_rules.md)
- Calibrated interpretation rules, 12 pitfall guards & 16-item rubric: [references/reporting_and_pitfalls.md](references/reporting_and_pitfalls.md)
- Harbor contract mapping, `finalize` workflow & zero-drift verification: [references/output_contract_guide.md](references/output_contract_guide.md)
- Declarative plan & contract overlay templates: [templates/analysis_plan_template.json](templates/analysis_plan_template.json), [templates/contract_values_template.json](templates/contract_values_template.json), [templates/analysis_report_template.md](templates/analysis_report_template.md)
- Runnable synthetic interface demo (marked illustrative only): [examples/minimal_demo/README.md](examples/minimal_demo/README.md)
