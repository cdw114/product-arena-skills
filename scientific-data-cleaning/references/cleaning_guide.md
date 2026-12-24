# Declarative Plan, Verification & Contract Binding Guide

## 1. `plan.json` Schema

Every run is driven by an explicit UTF-8 JSON `plan.json` (reusable starter template: [examples/plan_template.json](../examples/plan_template.json); runnable synthetic example: [examples/minimal_case/plan.json](../examples/minimal_case/plan.json)).

| Key | Required | Meaning |
|---|---|---|
| `case_id` | Yes | Exact `case_id` from `/input/case.json`. |
| `basis` | Yes | Non-empty citation (`>= 8` chars) of dictionary / QC rules / workorder authority (placeholders like `TODO` or `tbd` are rejected). |
| `rule_sources` | No | Relative paths under `/input/` of dictionary / QC / workorder files relied on; hashed into `state.json` so changes invalidate `clean`+`report` (`HRR`) while keeping `ingest` cached. |
| `output_filename` | No | Flat `.csv` filename under `clean/` and `/app/output/` (default `cleaned_data.csv`; reserved audit filenames are rejected). |
| `allow_empty_output` | No | Default `false`. Empty inputs or 0 surviving cleaned rows produce `status: "partial"` unless explicitly allowed. |
| `guardrails` | No | `{"data_granularity": "published_aggregate_table", "allow_imputation": false, "iqr_screening": false}`. Zero-imputation is enforced by `allow_imputation: false` (default); setting `allow_imputation: true` requires `workorder_authorized_imputation: true` and `imputation_justification`. Set `iqr_screening: true` only when the workorder explicitly requests distribution-based `1.5*IQR` outlier screening. |
| `sources` | Yes | Map `tag -> source_spec` (tags match `[A-Za-z0-9_-]{1,60}`): `{"file": "rel/path", "encoding": null, "delimiter": null, "skip_rows": 0, "footer_rows": 0, "auto_strip_preamble_footer": true, "sheet": "...", "table": "...", "query": "SELECT ...", "params": [], "array_key": "..."}`. Ambiguous non-UTF8 encodings emit `ambiguous_source_encoding` warnings (specify explicit `encoding` when known); unnamed or duplicate raw headers are deterministically normalized (`unnamed_<k>`, `<col>__2`) and logged in `header_fixes`; XLSX uncached formulas are flagged `xlsx_uncached_formula`. |
| `stack` | Yes | Ordered unique list of source tags to stack into the primary cleaned table. Never put both sides of a `mirrors` pair in `stack`. |
| `mirrors` | No | `[{"left": "db", "right": "csv", "fields": [...]}]`. Semantic multiset parity check distinguishing SQLite `NULL` vs `""`, distinct censor bounds, and pre-rounding values. **Omit `resolve_mismatch` when mirrors match**; only supply `resolve_mismatch` to document an actual mismatch. |
| `sentinels` | No | Global numeric missing sentinel codes (e.g., `[-999, 9999]`). Zero (`0`) is rejected globally and per metric unless `allow_zero_as_sentinel: true`. |
| `columns` | No | Map `canonical_name -> spec`: `type` (`id`/`number`/`decimal`/`integer`/`date`/`datetime`/`string`), `meaning`, `aliases`, `source_unit`, `target_unit`, `unit_column`, `scale_mode` (`"point"` default, or `"width"`/`"difference"` for SD/uncertainty/`ΔT` so affine conversions scale by `|slope|` only), `molecular_weight_g_mol`, `min`, `max`, `on_qc_fail` (`flag_only`/`null_and_flag`/`quarantine`), `on_unit_error` (`flag_and_preserve`/`null_and_flag`/`quarantine`), `allowed_values`, `sentinels`, `strip_footnote_markers`, `decimal_mark`, `date_format`, `max_decimals`. Do not put `allowed_values` on a raw `unit_column` before conversion. |
| `long_schema` & `metrics` | No | For long per-metric tables: `long_schema: {"metric_column": "...", "value_column": "...", "unit_column": "..."}` and `metrics: {"<metric>": {"aliases": [], "target_unit": "...", "scale_mode": "point", "molecular_weight_g_mol": null, "min": null, "max": null, "on_qc_fail": "flag_only", "on_unit_error": "flag_and_preserve", "sentinels": [], "max_decimals": null}}`. Metric names and aliases must be case-insensitively unique; unconfigured metrics are flagged `unknown_metric`. |
| `custom_unit_factors` | No | `[{"from": "...", "to": "...", "factor": 0.001, "offset": 0, "override_builtin": false}]`. Conflicting with built-in SI ratios is rejected unless `override_builtin: true`. Negative slopes flip censor inequalities (`<` ↔ `>`). |
| `composite_splits` | No | `[{"source_column": "egfr_mean_sd", "pattern": "mean_plus_minus_sd" | "median_iqr" | "range_interval", "target_columns": [...], "unit_column": null, "source_unit": null, "target_unit": null, "keep_source": true, "allow_overwrite": false}]`. Overwriting an existing physical column is blocked unless `allow_overwrite: true`. Supports unit conversion (from `unit_column`, `source_unit`, or embedded trailing unit like `298.15 ± 2.0 K`), automatically applying interval-width scaling (`|slope|` only, no affine offset) to `± sd` in `mean_plus_minus_sd`, and full point conversion to `[low, high]` in `range_interval`. |
| `cross_checks` | No | `[{"id": "ci_order", "type": "order" | "le" | "sum_check", "columns": [...], "tol": "1e-6"}]`. Columns with differing units are converted into a common unit before comparison or flagged `cross_check_unit_mismatch`. |
| `deduplication` | No | `{"mode": "collapse" | "retain" | "reject", "primary_key": [...], "normalize_key": true, "keep_policy": "conflict_isolate" | "most_complete" | {"strategy": "priority"|"most_complete"|"latest"|"earliest", "column": "...", "order": [...], "then": ...}, "on_conflict": "flag_and_isolate" | "keep_all_flagged"}`. Order-invariant winner selection resolves workorder priority/completeness/timestamp rules deterministically (`disposition: "duplicate_superseded"`), isolating true ties or unguided conflicts to `conflicts.csv`. |
| `drop_columns` | No | List of non-active column names (e.g. unnamed synthetic pandas row-index `unnamed_1`) excluded from `output_columns` and deduplication semantic signatures. Dropping active `primary_key`, `long_schema`, `unit_column`, `composite_splits`, `cross_checks`, or `mirrors` columns is rejected. |
| `report_options` | No | `{"language": "zh"|"en", "title": "...", "executive_findings": [...], "downstream_notes": [...], "note": "...", "missing_materials": [...], "cannot_determine": [...], "visual_audit": {"enabled": true, "filename_stem": "quality_overview", "domain_plot": {"chart_type": "group_bar"|"trend_line"|"scatter", "x": "...", "y": "...", "title": "...", "filename_stem": "...", "rationale": "..."}}, "extra_files": {"summary.md": "..."}}`. Renders language-matched `quality_report.md`, `field_catalog.csv`, `schema.sql`, 300-DPI `charts/*.png` + `.svg`, and `extra_files` (`HHR` reuse). Supported `{{M:...}}` tokens include `superseded_duplicate_removed` and `duplicate_removed_total` alongside all reconciliation/unit/column/metric tokens. |

## 2. 10-Class Missing / Censored / Sentinel Taxonomy

1. **`true_zero` (`0`, `0.0`)**: Preserved intact; never treated as missing or sentinel. Across all numeric and censor paths, non-zero values that `max_decimals` would round to `0` are flagged `rounding_to_zero_loss` and retain exact unrounded precision instead of becoming `0` or `<0`.
2. **`not_detected` (`ND`, `N.D.`)**: Set to empty numeric cell after optional footnote stripping; recorded in `censor_notes` & `change_log.jsonl`.
3. **`below_lod` (`<LOD`, `<LOQ (0.05)`, `<50`, `<0.05 mg/L`)**: Detection-limit inequality converted via 50-digit `Decimal` to `target_unit` with `<` operator preserved directly in cleaned CSV (e.g. `<0.05`), strictly excluded from numeric point averages/SDs, recorded in `unit_mapping.json` (`kind: "censor_bound"`), and unit column synchronized.
4. **`above_ulq` (`>1000`)**: Handled symmetrically to `below_lod`.
5. **`missing_explicit` (`""`, `NA`, `NR`, `NULL`, `-`)**: Normalized to empty cell (checked *after* `allowed_values` so legitimate category `"NA"` is preserved); never imputed.
6. **`sentinel_numeric` (`-999`, `9999`)**: Nullified only when explicitly declared in global/column/metric `sentinels`.
7. **`excel_error` (`#DIV/0!`, `#N/A`, `#VALUE!`)**: Nullified and logged.
8. **`invalid_parse`**: Unverified trailing text (`12 ± 3`, `8 frogs`), embedded unit without `target_unit`/`unit_column` (`embedded_unit_without_target`), non-integer in `integer` column (`12.5`), invalid calendar date (`2023-02-29`), ambiguous `03/04/2024` date without `date_format`, or undeclared `12,34` decimal comma—flagged in `manual_review_items` rather than truncated or guessed. Setting `decimal_mark: ","` parses full-digit European decimal commas (`1,231` → `1.231`).
9. **`qc_hard_bound`**: Violates explicit physical/domain `[min, max]` *only after* successful unit harmonization (`flag_only`, `null_and_flag`, or `quarantine`). Failed unit conversions honor `on_unit_error` and stop before target-unit QC; unknown identity units are flagged `unverified_unit` and excluded from verified numeric summaries.
10. **`valid_*`**: Verified clean value; optional opt-in post-dedup IQR outlier screening (`guardrails.iqr_screening: true`, `n >= 6`, strictly within homogeneous verified units per column/metric) flags extremes and reports `mean_without_flagged` sensitivity without mutating values or polluting `cannot_determine`.

## 3. Content-Addressed Checkpoints (`--reuse`) & 8-Gate Verification

Each stage (`ingest` → `clean` → `report`) is stamped with a SHA-256 signature of upstream digests, configuration, `rule_sources`, code snapshot, environment versions, and raw input hashes. `--reuse` re-hashes raw inputs and `rule_sources` to detect drift, then skips re-parsing or re-cleaning unchanged stages:
- Unchanged rerun: `HHH` (reuses all 3 stages; 12 core data/audit/report files match cold runs byte-for-byte while `state.json` records run metadata).
- `report_options` tweak: `HHR` (reuses `ingest` + `clean`, regenerates `report`).
- Cleaning rule update, `rule_sources` edit, or recovery after a `clean` failure: `HRR` (reuses `ingest`, reruns `clean` + `report`).
- Raw input byte change: `RRR` (recomputes full chain).
- `verify.py` enforces 8 independent disk gates: (1) checkpoint/code/rule hash chain, (2) raw & `rule_sources` SHA-256 + row snapshots, (3) `row_decisions.csv` + `cleaned_data.csv` + `quarantine.csv` + `conflicts.csv` partition conservation & `row_id` uniqueness, (4) independent per-column & per-metric stdlib arithmetic recomputation (withholding pooled means when units are heterogeneous or missing), (5) cell-level `change_log.jsonl` continuity & measurement-column zero unauthorized imputation, (6) independent `convert_decimal()` round-trip & rounding-to-zero verification, (7) PK uniqueness directly from `plan.json`, and (8) UTF-8 no-BOM + control/NUL/mojibake audit on `cleaned_data.csv` + byte-exact `quality_report.md` parity. `--other` compares all 12 core data/audit/report artifacts across two runs.

## 4. Zero-Ceremony Auto-Contract Publishing & Optional `binding.json` `$ref` Pointers

In unified v3.0 mode (`pipeline.py run --input-dir ... --case ... --work ... --out ...`), `bind.py`'s `publish_auto()` automatically resolves machine-computed fields directly from verified disk artifacts (supporting open, list, plain-dict, `required_keys`, and strict nested `additionalProperties: false` contracts with exact subkey projection), protects computed fields from conflicting `--extra-fields` overrides, rejects unresolved `{{M:...}}` placeholders, never fabricates unbound narrative/custom fields (reporting exact `unresolved_fields` and `pending_expected_files`), stages `report/extra_files/*` (unlinking stale prior extra files on re-publish), verifies `result.json["artifacts"]` SHA-256 against disk, and emits portable `$OUT/reproduce_cleaning.py --execute`.

For bespoke renamed/nested schemas (or standalone CLI use), `bind.py` also supports explicit RFC 6901 `binding.json` templates (`--binding` in `pipeline.py` or positional `bind.py case.json run_dir binding.json out_dir --inputs /input --build`):
- `template`: Exact output structure matching `/input/case.json["output_contract"]`, using `{"$ref": "/<root>/<path>"}` RFC 6901 JSON Pointers.
- `required`: List of JSON Pointers that must exist in bound `result.json`.
- `artifacts`: List of JSON Pointers pointing to relative filenames under `/app/output/` verified non-empty on disk (0-byte `change_log.jsonl` is allowed only when `0` edits occurred).

| Pointer | Type | Value |
|---|---|---|
| `/case/case_id` | `string` | Exact case identifier from `case.json` |
| `/index/status` | `string` | `"completed"` / `"partial"` / `"failed"` |
| `/index/cleaned_filename` | `string` | Published cleaned CSV filename (e.g. `"cleaned_data.csv"`) |
| `/report/row_reconciliation` | `object` | `{raw_data_rows, cleaned_rows, exact_duplicate_removed, conflict_isolated_rows, quarantined_rows, conflicts_exported_total, partition_sum, partition_exact_match}` |
| `/report/cleaned_table` | `object` | `{filename, row_count, column_count, columns, sha256}` |
| `/report/column_stats` | `object` | Per-column disk-reread stats (no numeric means on `id` or pooled long value columns) |
| `/report/metric_unit_stats` | `object` | Per-metric non-pooled disk-reread stats for long tables |
| `/report/manual_review_summary` | `object` | `{total_items, by_issue, items}` |
| `/report/cannot_determine` / `/report/missing_materials` / `/report/execution_failures` | `array` | Three-way limitation disclosure lists |
| `/report/downstream_readiness` | `object` | `{data_granularity, statistical_assumption_guardrails, chart_selection_guardrails, database_schema_readiness}` |
| `/units/conversions` | `array` | Point & `censor_bound` exact Decimal conversion records |
| `/duplicates/groups` | `array` | All duplicate and conflict groups (`kind: "exact_duplicate"` or `"conflict"`) |
| `/duplicates/conflict_groups` | `array` | Filtered subset containing only isolated PK conflict groups (`kind: "conflict"`) |
| `/mirrors` | `array` | Source mirror parity check results |
| `/change_log` | `array` | Full cell-level `change_log.jsonl` event list |
| `/checks/checks` | `object` | 8 independent verification gate results |
| `/artifacts` | `array` | Top-level published artifact descriptors `[{path, size_bytes, sha256}, ...]` |

## 5. Compact Long-Table + SQLite Mirror `plan.json` Pattern

```json
{
  "case_id": "example_long_mirror",
  "basis": "Dictionary + workorder rules for UTF-16 long table and SQLite archive mirror.",
  "rule_sources": ["dictionary.json", "workorder.json"],
  "output_filename": "cleaned_long.csv",
  "guardrails": {"data_granularity": "published_aggregate_table", "allow_imputation": false, "allow_population_inference": false},
  "sources": {
    "csv_primary": {"file": "measurements_utf16.csv"},
    "sqlite_mirror": {"file": "archive.sqlite", "table": "measurements"}
  },
  "stack": ["csv_primary"],
  "mirrors": [{"left": "csv_primary", "right": "sqlite_mirror", "fields": ["sample_id", "batch", "analyte", "value", "unit"]}],
  "sentinels": [-999],
  "long_schema": {"metric_column": "analyte", "value_column": "value", "unit_column": "unit"},
  "columns": {"sample_id": {"type": "id"}, "batch": {"type": "string"}, "analyte": {"type": "string"}, "value": {"type": "number"}, "unit": {"type": "string"}},
  "metrics": {
    "AnalyteA": {"target_unit": "mmol/L", "molecular_weight_g_mol": 180.156, "min": 0},
    "AnalyteB": {"target_unit": "mg/L", "min": 0},
    "AnalyteC": {"target_unit": "mmol/L", "min": 0}
  },
  "deduplication": {"mode": "collapse", "primary_key": ["sample_id", "batch", "analyte"], "on_conflict": "flag_and_isolate"}
}
```
- Omit `resolve_mismatch` inside `mirrors` when both sides match.
- For wide tables with composite columns (`mean ± sd`), see [examples/minimal_case/plan.json](../examples/minimal_case/plan.json).
- Useful `/sources` pointers: `/sources/<tag>/encoding_audit/encoding`, `/sources/<tag>/encoding_audit/post_decode_nul_chars`, `/sources/<tag>/tables/<table>/mixed_typeof_columns`.
