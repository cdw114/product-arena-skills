# Declarative Rule Schema, Verification Contracts & Minimal Example Guide

## 1. `cleaning_rules.json` Schema (`sdc-cleaning-rules/v1`)

All cleaning decisions are externalized into a single human-readable JSON file saved both in `/app/work/cleaning_rules.json` and `/app/output/cleaning_rules.json` so any third party can reproduce the exact cleaned artifacts via:

```bash
python3 -B "$S/scripts/run_cleaning.py" run \
  --rules /app/output/cleaning_rules.json \
  --out-dir /app/output \
  --case-json /input/case.json
```

### Top-Level Structure

```json
{
  "schema_version": "sdc-cleaning-rules/v1",
  "case_id": "example-case-001",
  "guardrails": {
    "data_granularity": "published_aggregate_table",
    "allow_imputation": false,
    "workorder_authorized_imputation": false,
    "imputation_justification": null,
    "allow_population_inference": false,
    "advisory_statistical_outliers": true,
    "advisory_min_group_n": 6,
    "preserve_raw_provenance": true
  },
  "inputs": [
    {
      "table_id": "primary",
      "path": "/input/raw_table.csv",
      "sheet": null,
      "sqlite_table": null,
      "delimiter": null,
      "encoding": null
    }
  ],
  "io_options": {
    "repair_mojibake": true,
    "skip_preamble": true,
    "detect_footers": true,
    "quarantine_ragged_overflow": false,
    "keep_censored_literal": false,
    "output_filename": "cleaned_data.csv",
    "output_schema_mode": "strict_canonical_with_sidecar_audit"
  },
  "layout": "long_per_metric",
  "long_schema": {
    "metric_column": "metric",
    "value_column": "value",
    "unit_column": "unit"
  },
  "sentinels": {
    "not_detected": ["ND", "N.D.", "n.d.", "not detected", "未检出", "未检测"],
    "below_lod_tokens": ["<LOD", "<LOQ", "BLQ", "BDL", "低于检出限"],
    "missing_explicit": ["NA", "N/A", "NaN", "null", "NR", "-", "--", "—", "?", "缺失"],
    "excel_errors": ["#N/A", "#VALUE!", "#REF!", "#DIV/0!", "#NAME?", "#NUM!"],
    "numeric_sentinels": ["-999", "-9999"]
  },
  "columns": {
    "sample_id": {
      "canonical_name": "sample_id",
      "aliases": ["SampleID", "sample"],
      "dtype": "id",
      "nullable": false
    },
    "batch": {
      "canonical_name": "batch",
      "aliases": ["Batch_No"],
      "dtype": "string",
      "nullable": false
    },
    "metric": {
      "canonical_name": "metric",
      "aliases": ["analyte", "indicator"],
      "dtype": "string"
    },
    "value": {
      "canonical_name": "value",
      "aliases": ["reported_value", "val"],
      "dtype": "decimal",
      "strip_footnote_markers": true,
      "on_invalid": "null_and_flag"
    },
    "unit": {
      "canonical_name": "unit",
      "aliases": ["raw_unit"],
      "dtype": "unit"
    }
  },
  "metrics": {
    "CRP": {
      "canonical_metric": "CRP",
      "aliases": ["C-reactive protein", "hs-CRP"],
      "target_unit": "mg/L",
      "min_value": 0.0,
      "max_value": 500.0,
      "non_negative": true,
      "on_qc_fail": "flag_only"
    },
    "Glucose": {
      "canonical_metric": "Glucose",
      "aliases": ["FPG"],
      "target_unit": "mmol/L",
      "molecular_weight_g_mol": 180.156,
      "min_value": 0.5,
      "max_value": 60.0,
      "on_qc_fail": "null_and_flag"
    }
  },
  "custom_unit_factors": [
    {"from": "ppm", "to": "mg/L", "factor": "1", "offset": "0"}
  ],
  "composite_splits": [
    {
      "source_column": "mean_sd",
      "primary_target": "estimate",
      "secondary_target": "sd",
      "pattern": "pm"
    }
  ],
  "cross_checks": [
    {"id": "ci_bounds", "type": "order", "columns": ["ci_low", "estimate", "ci_high"], "op": "<="},
    {"id": "subgroup_n", "type": "subset_count", "part": "n_sub", "whole": "n_total"},
    {"id": "pct_sum", "type": "sum_check", "columns": ["pct_a", "pct_b"], "target": 100, "tolerance": 0.5}
  ],
  "deduplication": {
    "primary_key": ["sample_id", "batch", "metric"],
    "unique_pk_required": true,
    "on_conflict": "flag_and_isolate",
    "drop_exact_duplicates": true,
    "merge_consistent_near_duplicates": true,
    "pk_normalization": {
      "trim": true,
      "nfkc": true,
      "collapse_spaces": true,
      "case_fold": false
    },
    "near_duplicate_numeric_rel_tol": 1e-9,
    "survivorship": ["completeness_desc", "no_storage_fault", "canonical_unit_match", "first_seen"]
  }
}
```

### Schema Mode Choice (`io_options.output_schema_mode`)
- **`strict_canonical_with_sidecar_audit` (default)**: `cleaned_data.csv` contains strictly the canonical dictionary columns (preventing schema mismatch against exact-column verifiers), while `cleaned_audit_rows.csv` stores the 1-to-1 `raw_row_id`, `disposition`, `survivor_raw_row_id`, `qc_flags`, and `censor_notes`.
- **`clean_plus_flags`**: Appends `_raw_row_id`, `_qc_flags`, `_censor_notes` directly to `cleaned_data.csv` when downstream consumers want inline flags.

### `composite_splits` & `cross_checks` Validation Rules
- **`composite_splits`** items require `source_column` (or alias `column`), target columns via either `primary_target` + `secondary_target` OR 2-element `target_columns: ["estimate", "sd"]`, and `pattern` in `{"pm", "paren", "auto"}` (also accepts aliases `"mean_plus_minus_sd"`, `"mean_pm_sd"`, `"plus_minus"`, `"mean_paren_sd"`, `"median_iqr"`). Invalid/missing required fields fail `compile-rules --validate` with exit code `2` instead of being silently skipped.
- **`cross_checks`** items require `type` in `{"order", "subset_count", "sum_check"}`:
  - `order`: accepts either `left` + `right` OR an ordered `columns: ["ci_low", "estimate", "ci_high"]` chain (`op`: `"<="` or `"<"`).
  - `subset_count`: requires `part` and `whole` (`part <= whole`).
  - `sum_check`: requires non-empty `columns`, `target` (default `100`), and `tolerance` (default `0.5`).

### CSV/TSV Dictionary & Rules Ingestion
- `case_discovery.py` and `rule_compiler.py` natively ingest tabular `.csv`/`.tsv` dictionaries (e.g., `field_dict.csv`, `data_dict.tsv`) recognizing case-insensitive column keys (`canonical_name`/`column_name`/`field_name`/`name`, `aliases`/`synonyms`, `dtype`/`type`, `is_pk`/`primary_key`/`role`, `target_unit`, `min_value`, `max_value`, `sentinels`) and pipe/semicolon/comma-delimited lists.

### Medium-Aware `ppm`/`ppb` & Bracketed Censoring (`<LOQ (0.05)`)
- Left/right censoring handles both numeric inequalities (`<0.05`, `≤ 0.1`, `>1000`) and bracketed tokens (`<LOQ (0.05)`, `<LOD(0.05 ug/L)`, `BDL (0.1)`, `>ULQ (1000)`), converting bounds to the metric's target unit in audit metadata without fabricating point values.
- Bare `ppm`/`ppb`/`ppt` converts cleanly to `mass_fraction` (`1 ppm = 1 mg/kg`) and `dimensionless_ratio` (`1 ppm = 1e-6`); for `mass_concentration` (`mg/L`), it emits `ambiguous_unit_medium` unless the workorder confirms the aqueous density assumption via `custom_unit_factors` or explicit `ppm (w/v)`.

---

## 2. Independent Zero-Drift Reconciliation Checks (`Stage 3`)

`scripts/verify_reconciliation.py` checks 8 invariants directly from disk and exits `0` only if all pass (`2` otherwise):

1. `row_partition_conservation`: `raw_data_rows == kept + exact_duplicate_removed + near_duplicate_removed + quarantined + conflict_isolated`, with every `raw_row_id` in `1..raw_data_rows` appearing exactly once.
2. `report_table_numeric_identity`: Recomputes row counts, per-column non-empty/empty counts, missing rates, and true-zero counts from `cleaned_data.csv` on disk and verifies exact equality against `quality_report.json` and `quality_report.md`.
3. `cell_change_log_completeness`: Reloads raw input table(s) from disk and verifies every cell difference on surviving rows has a corresponding record in `change_log.jsonl`.
4. `unit_reversibility`: Confirms every unit conversion in `unit_mapping.json` has `round_trip_ok: true` and an explicit formula.
5. `zero_unauthorized_imputation`: Confirms no missing/censored/invalid raw cell became a non-empty value in `cleaned_data.csv` unless logged as a provenance-backed consistent near-duplicate merge (`donor_raw_row_id`) or explicitly authorized by workorder.
6. `pk_integrity_and_conflict_accounting`: Confirms zero unaccounted duplicate PKs remain in `cleaned_data.csv`.
7. `utf8_and_encoding_cleanliness`: Confirms all output files are valid BOM-free, NUL-free UTF-8 without residual mojibake.
8. `contract_and_artifact_integrity`: Confirms `result.json` satisfies `case_id`, all `output_contract` fields/files, and SHA-256 matches on all declared artifacts.

---

## 3. Custom `output_contract` Mapping (`Stage 4`)

If `/input/case.json` requires additional custom keys or filenames beyond the defaults:
1. Check `output_contract_check.missing_fields` and `missing_files` emitted by `result_packager.py`.
2. If a specific output filename is required (e.g. `cleaned_table.csv` instead of `cleaned_data.csv`), set `io_options.output_filename` in `cleaning_rules.json` before Stage 2.
3. If bespoke `result.json` keys are required (e.g. `workorder_checklist`, `table_notes`), write them to `/app/work/extra_contract_fields.json` and pass `--extra-fields /app/work/extra_contract_fields.json` to `package` or `run`.

---

## 4. Minimal Runnable Example

A self-contained synthetic example (labeled clearly as an illustrative example, **not** a formal test case) is included under `examples/minimal_case/`:
- `examples/minimal_case/raw_published_table.csv`: Synthetic published aggregate biomarker table transcription with UTF-8 BOM/mojibake (`Âµg/mL`, `Â°C`), preamble/footer lines, `-999`, `ND`, `<0.05`, true `0`, footnote `12.4*`, mixed `mg/L`/`μg/mL`/`μg/L`/`mg/dL` (with glucose MW), a physical QC bound violation, an exact duplicate, a consistent near-duplicate, a distinct-batch non-duplicate, and a substantive PK conflict.
- `examples/minimal_case/dictionary.json`, `qc_rules.json`, `workorder.json`, `case.json`
- `examples/minimal_case/EXAMPLE_README.md`: Exact CLI invocation and illustrative expected summary.
