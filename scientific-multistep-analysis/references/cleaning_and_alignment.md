# Data Alignment, Cleaning Precedence & Read-Only SQLite Protocol

## 1. Multi-Source Ingestion & Field Alignment (Stage 1)

Before writing any cleaning rule, run `stage1_profile.py` across ALL provided tabular files and SQLite databases (passing `--input` once per file; a bare `.db`/`.sqlite` path automatically profiles every table and view):

1. **Encoding & Delimiter Tolerance**: Automatic cascade `utf-8-sig -> utf-8 -> gb18030 -> latin-1`, plus automatic delimiter sniffing (`,`, `\t`, `;`, `|`). Any non-UTF-8 fallback emits `ENCODING_FALLBACK` (never silent).
2. **Header Hygiene**: Duplicate headers are disambiguated (`col__dup2`) with `DUPLICATE_HEADER`; ragged CSV rows are flagged (`RAGGED_ROW_WIDTH`); parenthetical units (e.g., `Strength (MPa)`) are extracted into `detected_unit`.
3. **Dictionary Reconciliation**: Pass `--dictionary` to match columns via exact name -> alias -> normalized snake_case fuzzy key, automatically detecting unit mismatches, out-of-range values, invalid categories, missing required columns, and unexpected extra columns.
4. **Cross-Source & Snapshot-vs-SQLite Parity**: When multiple sources share `>= 2` normalized columns (e.g., a CSV snapshot and an SQLite table), Stage 1 automatically runs:
   - Row-count parity check (`row_count_match`);
   - Multiset parity check (`rows_only_in_left`, `rows_only_in_right`);
   - Positional row-by-row diff when row counts match — explicitly surfacing source-variant discrepancies (such as corrected reference observations between dataset editions!).

## 2. Strict Cleaning Rule Precedence (Stage 2)

`stage2_clean.py` enforces a fixed, auditable 6-step precedence so rule order is never ambiguous:

| Order | Step | Default Safe Behavior | Supported Declarative Actions |
|---|---|---|---|
| 2.1 | Column alignment & unit conversion | No-op unless specified | `column_mapping: {old: new}`, `unit_conversions: [{column, factor, offset, from_unit, to_unit}]` |
| 2.2 | Missing-token normalization & strict type coercion | Standardize `NA/N/A/null/?/-` to NULL; coerce declared numeric/int cols | `on_coercion_error`: `"null"` (default), `"drop_row"`, `"flag"` |
| 2.3 | Missing-value policy | `"keep_flag"` (never silent drop!) | `"keep_flag"`, `"drop_row"`, `"impute_median"`, `"impute_mean"`, `"impute_mode"`, `"impute_constant"` (global or `per_column` + `drop_subset`) |
| 2.4 | Duplicate policy | `"keep_flag"` (tags `_is_exact_duplicate` without silently deleting!) | `"keep_flag"`, `"drop_exact_keep_first"`, `"drop_by_keys_keep_first"` |
| 2.5 | Domain range & statistical outliers | `"flag"` (tags `_outlier_flags`, preserves rows!) | `valid_ranges` + `range_action` (`flag`/`drop_row`/`clip`); `outlier_policy` (`iqr`/`mad`/`zscore` + `flag`/`drop_row`/`winsorize`) |
| 2.6 | Derived columns | Safe arithmetic | `derived_columns: [{name, op: ratio|diff|sum|product, left, right}]` with automatic `DIVIDE_BY_ZERO` capture |

### Scientific Guardrails Against Silent Data Loss
- **Exact Duplicates in Scientific Datasets**: Identical rows in physical/biological tables (e.g., quantized measurements or replicate material mixes) may be *genuine independent replicates* rather than ETL duplicates. Unless the task or primary-key constraint explicitly instructs deduplication, default to `"keep_flag"` OR run both raw and deduplicated datasets through Stage 3 (`--raw-input`) to verify conclusion stability!
- **Outliers**: Never silently delete statistical outliers (`IQR`/`MAD`/`Z`) unless physically impossible (violates domain `valid_ranges`, e.g., negative concentration or age < 0) or explicitly instructed by the task. Prefer `"flag"` + sensitivity check.
- **Row-Level Lineage**: Always inspect `cleaned_data_audited.csv` (`_raw_row_idx`, `_is_exact_duplicate`, `_outlier_flags`, `_cleaning_notes`) and `stage2_cleaning_audit.json` (`pre_cleaning_numeric_summary` vs `post_cleaning_numeric_summary`).

## 3. Declarative `rules.json` Schema Example

```json
{
  "missing_tokens": ["", "NA", "N/A", "?", "-999"],
  "column_mapping": {"Temp (C)": "temperature_c"},
  "unit_conversions": [
    {"column": "temperature_c", "factor": 1.0, "offset": 273.15, "from_unit": "C", "to_unit": "K"}
  ],
  "numeric_columns": ["temperature_c", "yield_pct"],
  "on_coercion_error": "null",
  "missing_policy": {
    "default": "keep_flag",
    "per_column": {"yield_pct": "impute_median"}
  },
  "duplicate_policy": {"action": "keep_flag"},
  "valid_ranges": {"yield_pct": [0, 100]},
  "range_action": "flag",
  "outlier_policy": {"method": "iqr", "threshold": 1.5, "action": "flag"}
}
```

## 4. Read-Only SQLite Query Audit Protocol

- Pass `--sqlite-db <path.db>` and `--sql-spec <sql_queries.json>` to `stage2_clean.py`.
- The executor enforces dual read-only protection: SQLite URI `?mode=ro` PLUS lexical rejection of mutating SQL keywords (`INSERT`, `UPDATE`, `DELETE`, `DROP`, `ALTER`, `CREATE`, `REPLACE`, `ATTACH`, `VACUUM`, mutating `PRAGMA`, stacked `;` statements).
- Every query saves an immutable CSV (`sql_<id>.csv`), its SHA-256, column list, row count, elapsed time, and full SQL text into `stage2_cleaning_audit.json -> sql_query_audit`. Failed queries record `SQL_QUERY_ERROR` without aborting valid queries.
