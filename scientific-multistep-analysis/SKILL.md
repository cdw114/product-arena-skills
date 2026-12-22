---
name: scientific-multistep-analysis
description: Analyze scientific tables and read-only SQLite data when cleaning, group comparisons, regression, visualization and a reproducible report need to agree. Use for cross-source audits, censored observations, sensitivity checks and structured result contracts.
---

# Scientific multi-step analysis · 6.6.1

## Workflow · aim for 6–10 tool calls

1. **Turn 1 — Read inputs only**: Inspect `case.json`, `task.md`, dictionaries and the input file list together. Do **not** pre-inspect data rows with ad-hoc Python, import `statsmodels`, or read/grep/sed engine source files before running the CLI.
2. **Turn 2 — Run the analysis CLI immediately**: Always execute `run_analysis.py` as the primary engine (with a small `--patch` upfront if the task names specific models, `group_comparisons: []`, or `primary_input`). It handles multi-encoding CSV/TSV/XLSX, read-only SQLite `LEFT JOIN`, cross-source mirror parity (`parity_checks`), exact duplicate & censored (`<LOD`) audits, group comparisons, correlations, HC3 OLS, multi-axis sensitivity, figures, `report.md` (when expected), and a portable `reproduce_analysis.py` in one shot. Never bypass the CLI to hand-roll an analysis or overwrite `reproduce_analysis.py`.
3. **Turns 3–6 — Extract exact values & refine once**: Read the full-precision output JSONs in one batch, build `$WORK/extra.json` and `$WORK/patch.json` programmatically using `os.environ["OUTPUT_DIR"]` / `os.environ["WORK_DIR"]`, and run one `--reuse` refinement.
4. **Final turn — Verify replay & stop**: Run one external replay from `/tmp`. Once `delivery_ready` is true and replay reports `mismatches: 0`, **stop using tools** and return findings, limits and output paths.

## Start with the questions

Identify the primary source, unit of observation, group, and models from `task.md` and `case.json`. Preserve original inputs, censored bounds and replicates unless instructed otherwise. Keep sensitivity cohorts separate.

```bash
INP="${INPUT_DIR:-/input}"; WORK="${WORK_DIR:-/app/work}"
OUT="${OUTPUT_DIR:-/app/output}"; S="${SKILL_DIR:-/skills/weekly-skill}"
mkdir -p "$WORK" "$OUT"
python3 -B "$S/scripts/run_analysis.py" run --case "$INP/case.json" --work "$WORK/run1" --out "$OUT"
```

## Configure models & read full-precision outputs

Automatic choices are suggestions; compare every requested outcome, covariate, and group against the CLI `review` digest and `analysis_failures`. A pooled trend may reflect group differences; for before/after adjustment on identical rows, set `adjust_for` on the regression rather than adding the group to base `features`.

Example `--patch` (omit `adjust_for` for a single model; set `"group_comparisons": []` to disable auto group tests; use `clean.columns: {"batch": {"type": "category"}}` for numeric group codes):

```json
{"analysis":{"group_comparisons":[{"group_col":"arm","value_col":"response"}],"regressions":[{"target":"response","features":["dose","age"],"adjust_for":"arm"}],"correlations":[["dose","response"]],"questions":{"Q1":["/group_comparisons/0/n_total"],"Q2":["/regressions/0/r2","/regressions/1/r2","/within_groups/0/within_r"]}}}
```

For HC3, each residual is divided by `1 - h_ii` before squaring (not `n/(n-p)`). Two-sided t tests use the fitted model's actual residual degrees of freedom (`n - p - 1`). `statsmodels` is not required; the engine and built-in verifier compute and check exact OLS, HC3 SE, and F tests directly.

### Output JSON cheat sheet (use full precision; CLI `review` rounds for display)

- `ingest_catalog.json`: `join_audit` (`base_rows`, `joined_rows`, `unmatched_left_rows`), `parity_checks[*]` (`differing_row_indices` 1-based ascending, `positional_row_diffs`, `exact_multiset_match`).
- `cleaning_audit.json` & `denominator_provenance.json`: `duplicate_groups`, `duplicate_excess_rows`, `censor_records`; per-column `n_valid`, `n_censored`, `n_sentinel`, `n_missing`.
- `stats_results.json`: `descriptives[col]` (`n_valid`, `mean`, `sd`, `median`, `iqr`); lists `group_comparisons`, `correlations` (`pearson_r`, `spearman_rho`, `pearson_p`, `spearman_p`), `within_groups` (`pooled_r`, `within_r`), `regressions`, and `sensitivity` (`dedup_detail.overall_mean`, `lod_half_detail.overall_mean`, `no_outlier_detail.overall_mean`, `driving_outlier_raw_rows`).
- In `regressions[*]`: `n`, `r2`, `adj_r2`, `f_stat`, `p_value` (overall F test), `max_cooks_d_raw_row`, `high_influence_refit`, and `terms` (list keyed by `term`, with `estimate`, `se_classic`, `p_classic`, `se_hc3`, `p_hc3`).

Build `$WORK/extra.json` and `$WORK/patch.json` programmatically from these files (never hardcode `/d/...` paths or write helper files into `$OUTPUT_DIR`):

```python
import json, os
from pathlib import Path
out = Path(os.environ.get("OUTPUT_DIR", "/app/output"))
work = Path(os.environ.get("WORK_DIR", "/app/work"))
stats = json.loads((out / "stats_results.json").read_bytes())
cat = json.loads((out / "ingest_catalog.json").read_bytes())
def term(model, name):
    return next(t for t in model["terms"] if t["term"] == name)
```

## Refine once & verify replay

- `--extra-fields` accepts editable top-level fields (`answers`, `uncertainty`, `summary`, etc.) matching the contract's exact types, nesting, and array lengths. Machine-computed keys (`primary_result`, `statistics`, `cleaning_summary`, `change_records`, `changes`, `exclusion_ledger`, `sensitivity`, `figures`, `tables`, `artifacts`, `provenance`, `compliance_checks`) are protected and auto-verified; for renaming or a closed projection use `--binding` per the [configuration guide](references/analysis_guide.md).
- In `--patch`, use `report.note` for concise answers and limitations, `visual.titles` to map `figure_manifest.json` `figures[*].id` to custom titles, and `report.extra_files` for custom attachments (e.g. `{"notes/brief.md": "..."}`). Do not target reserved pipeline files (`reproduce_analysis.py`, `result.json`, `analysis_report.md`) in `report.extra_files`, and do not write literal `{{M:...}}` syntax in prose unless referencing an exact key in `metrics_ledger.json`.
- Reuse prior work in one pass (always keep `--spec "$WORK/run1/effective_spec.json"` with `--reuse "$WORK/run1"`):

```bash
python3 -B "$S/scripts/run_analysis.py" run --case "$INP/case.json" --out "$OUT" \
  --work "$WORK/run2" --reuse "$WORK/run1" --spec "$WORK/run1/effective_spec.json" \
  --patch "$WORK/patch.json" --extra-fields "$WORK/extra.json"
```

Verify from another directory once:

```bash
OUT="${OUTPUT_DIR:-/app/output}"
(cd /tmp && python3 -B "$OUT/reproduce_analysis.py" --execute)
```

Once `delivery_ready` is true and replay returns `mismatches: 0`, stop calling tools and present the findings, limitations, and output paths. See [statistical rules](references/stats_and_cleaning_rules.md) for assumptions and special cases.
