# Scientific Data Cleaning Taxonomy, Guardrails, and Exception Matrix

This reference supplements `SKILL.md` with the exact classification rules, scientific guardrails, and edge-case protocols implemented in `scripts/`.

---

## 1. Published Aggregate Table Guardrails (Core Domain Contract)

Many scientific benchmarks and literature syntheses provide **transcriptions of published aggregate tables** (e.g., study-level means, medians, rates, counts, concentrations, or performance metrics) with injected storage/encoding/unit faults, paired with a data dictionary, per-metric unit/QC rules, and an explicit cleaning workorder.

| Invariant | Required Behavior | Forbidden Behavior |
|---|---|---|
| **No silent imputation** | Convert missing/sentinel/invalid tokens to structured `null` (`""` in CSV) + semantic status code in audit log; preserve original raw text in `change_log.jsonl`. | Mean/median/mode/KNN/regression imputation, forward-fill, or replacing `ND` / `<LOD` with `0` or `LOD/2` without explicit workorder authorization. |
| **No population inference on aggregate tables** | Report only factual descriptive counts, missing rates, observed min/max, and rule-based QC checks. Mark any IQR/MAD outlier check as strictly advisory screening. | Running pooled t-tests/ANOVA/z-tests or claiming population significance as if aggregate summary rows were independent subject-level observations. |
| **Dictionary & workorder supremacy** | Follow input data dictionary, per-metric QC rules, and explicit workorder for column aliases, primary keys, target units, bounds, and output filenames. | Guessing domain labels, overriding explicit workorder rules, or assuming an undocumented runtime file such as `quality-gold.md` exists. |
| **Non-destructive execution** | Never modify files under `/input/`; keep SHA-256 checksums of all raw inputs and write all artifacts to `/app/work` and `/app/output`. | In-place overwriting of raw source files. |

---

## 2. Semantic Missingness & Censoring Taxonomy

Never collapse distinct scientific states into a single undifferentiated missing value or `0`:

| `cell_status` | Typical Raw Tokens | Cleaned Numeric Cell | Audit & Downstream Meaning |
|---|---|---|---|
| `valid` (`is_true_zero=true`) | `0`, `0.0`, `0.00` | `0` | Genuine measured/reported zero. **Never conflate with missing or ND.** |
| `valid` | `12.5`, `1.2×10^-3`, `1,234.5` | Exact canonical `Decimal` | Valid numeric value after lossless formatting & unit conversion. |
| `not_detected` | `ND`, `n.d.`, `N.D.`, `not detected`, `未检出`, `未检测` | `""` (null) | Analyte tested but not detected; distinct from `0` and unreported missing. |
| `below_lod` | `<LOD`, `<LOQ`, `BLQ`, `BDL`, `<0.05`, `≤0.05` | `""` (null; or literal if `keep_censored_literal: true`) | Left-censored observation. Exact operator and unit-converted limit preserved in `cleaned_audit_rows.csv` (`censor_notes`). |
| `above_ulq` | `>1000`, `≥1000`, `>ULQ` | `""` (null; or literal if configured) | Right-censored observation. Exact operator and limit preserved in `censor_notes`. |
| `missing_blank` | `""`, whitespace only | `""` (null) | Empty cell in source table. |
| `missing_explicit` | `NA`, `N/A`, `NaN`, `null`, `NR`, `not reported`, `-`, `--`, `—`, `?`, `缺失` | `""` (null) | Explicitly reported missing/unreported entry. |
| `missing_sentinel` | Declared codes in dictionary/rules (e.g., `-999`, `-9999`, `99999`) | `""` (null) | Sentinel code matched strictly against declared sentinel list; undeclared `-999` is flagged `suspected_undeclared_sentinel` rather than silently deleted. |
| `invalid_excel_error` | `#N/A`, `#VALUE!`, `#REF!`, `#DIV/0!`, `#NAME?`, `#NUM!` | `""` (null) | Corrupted spreadsheet export formula error; queued for manual review. |
| `invalid_parse` | Unparseable text, unsplit `12.3 ± 1.4` in scalar column, ambiguous decimal comma | `""` (default `null_and_flag`) or row quarantined | Preserved raw in `change_log.jsonl` and queued in `manual_review_queue`. |
| `qc_nullified` | Value violating Layer-1 physical/domain bound when `on_qc_fail="null_and_flag"` | `""` (null) | Physically impossible value nulled per explicit QC rule; raw preserved in log. |

---

## 3. Storage, Encoding & Mojibake Repair Rules

`scripts/encoding_io.py` inspects raw bytes before parsing:
- **BOM & encodings**: Auto-detects UTF-8-SIG, UTF-16 LE/BE (with or without BOM), UTF-32, strict UTF-8, GB18030/GBK, CP1252, Latin-1; strips NUL bytes (`\x00`) and logs every fault.
- **Reversible mojibake repair**: Fixes confirmed double-encoded UTF-8-in-Latin1/CP1252 scientific symbols (`Âµ` -> `μ`, `Î¼` -> `μ`, `Â±` -> `±`, `Â°` -> `°`, `âˆ’` -> `−`, `â‰¤` -> `≤`, `â‰¥` -> `≥`, `Ã—` -> `×`, `â€°` -> `‰`, `ï»¿` -> `""`) and records exact `{before, after, mechanism}` in `change_log.jsonl`.
- **Table framing**: Separates preamble titles/comments (`#`, `Table 1...`, `Source:`) and trailing footnote/legend rows (`Note:`, `Abbreviations:`, `* p < 0.05`) without corrupting header or row counts.
- **Ragged rows**: Trims harmless trailing empty delimiters (`trailing_empty_delimiter_trimmed`), pads short rows (`ragged_short`), and preserves extra overflow cells (`ragged_overflow`) in `manual_review_queue` (or quarantines when `quarantine_ragged_overflow: true`).
- **Format hygiene**: Normalizes Unicode minus (`−`, `–`, `—`), *Lancet*/journal middle-dot decimals between digits (`1·59` -> `1.59`, `0·0012` -> `0.0012`, guarded against unit dots like `mA·cm⁻²`), full-width digits/punctuation (`０-９`, `．`, `％`), zero-width spaces, NBSP, scientific notation (`1.23 × 10^-4`), and thousands separators (`1,234.56`). Multi-sheet `.xlsx` workbooks are enumerated across all non-empty worksheets (both via `openpyxl` and pure-stdlib XML fallback supporting `/xl/...` absolute relationship targets). Never guesses ambiguous `MM/DD/YYYY` vs `DD/MM/YYYY` dates or undeclared European decimal commas (`12,34`); flags them honestly.

---

## 4. Lossless Decimal Unit Conversion Rules

`scripts/units.py` performs all arithmetic in 28-digit `decimal.Decimal` and checks exact round-trip reversibility (`reverse(convert(x)) == x` within `max(1e-18, |x|*1e-15)`):
- **Spelling canonicalization**: Unifies micro sign (`\u00b5`) -> Greek mu (`μ` `\u03bc`), `℃` -> `°C`, `ug/mL` -> `μg/mL`, `mg L^-1` / `mg·L⁻¹` -> `mg/L`, while keeping case-sensitive distinctions (`mM` molar vs `mm` millimeter, `uM` vs `um`, `MW` vs `mW`).
- **Equivalence examples**: `1 mg/L == 1 μg/mL`, `1 μg/L == 1 ng/mL`, `1 mg/mL == 1 g/L == 1 kg/m^3`, `1 mg/kg == 1 μg/g`, `1 mA/cm^2 == 10 A/m^2` (electrochemical current density), `1000 mV == 1 V`.
- **Temperature (affine)**: Exact conversions among `°C`, `K` (`+ 273.15`), and `°F`.
- **Molar <-> Mass concentration**: Executed **ONLY** when `molecular_weight_g_mol` is explicitly supplied in the dictionary or per-metric rules (`g/L = (mol/L) * MW`). Otherwise flagged `requires_molecular_weight` without fabricating a conversion.
- **Unknown or incompatible units**: Flagged `unknown_unit` or `dimension_mismatch`, logged in `unit_mapping.json` and `manual_review_queue`, and left unconverted (or nulled/quarantined only if workorder rule explicitly sets `on_unit_error`).

---

## 5. Two-Layer QC & Anomaly Handling

1. **Layer 1 — Deterministic Physical & Domain QC Rules (Primary)**:
   - Per-column and per-metric `[min_value, max_value]`, `inclusive_min/max`, `non_negative`, `allow_zero`, `allowed_values`, and cross-column invariants (`ci_low <= estimate <= ci_high`, `min <= max`, `subgroup_n <= total_n`, `sum_check`).
   - Action strictly obeys rule (`flag_only` default, `null_and_flag`, `quarantine`, or `cap_winsorize` ONLY if explicitly ordered by workorder).
2. **Layer 2 — Advisory Descriptive Outlier Screening (Secondary, Non-Destructive)**:
   - Runs within homogeneous `(metric, target_unit)` or numeric-column groups with `n >= 6` using Tukey `1.5*IQR` and MAD Modified Z-score (`|z| > 3.5`).
   - **Never alters or drops a value.** Emits `advisory_statistical_extreme` with explicit caveat that rows are aggregate summaries and true biological/study extremes must be checked against the source publication.

---

## 6. Batch-Safe Deduplication & Primary-Key Conflict Policy

- **Exact duplicates**: All canonical columns match after hygiene & unit normalization -> keep deterministic survivor (`completeness_desc`, `no_storage_fault`, `canonical_unit_match`, `first_seen`), log every dropped `raw_row_id -> survivor_raw_row_id`.
- **Consistent near-duplicates**: Same canonicalized PK (including ALL distinguishing dimensions such as `batch`, `cohort`, `arm`, `timepoint`, `table_id`, `metric`, `subgroup` so distinct batches are **never** merged!), with identical or complementary non-key values after unit conversion -> keep highest-completeness survivor, fill strictly non-contradictory blanks from donor with logged `near_duplicate_field_merged` citing `donor_raw_row_id`.
- **Substantive PK conflicts (`pk_conflict`)**: Same canonical PK with conflicting non-null values after unit conversion -> **never pick a winner silently!**
  - `on_conflict = "keep_all_flagged"` (default when unique PK not mandated): retain all rows in `cleaned_data.csv` with `pk_conflict:CONFLICT_xxx` flag AND export full conflict group to `conflicts.csv`.
  - `on_conflict = "flag_and_isolate"` (default when `unique_pk_required: true`): isolate conflicting rows out of `cleaned_data.csv` into `conflicts.csv` (`disposition="conflict_isolated"`) so `cleaned_data.csv` remains PK-unique and row partition accounting remains exact.

---

## 7. Exception Handling Matrix

| Edge Case | Detection & Handling | Final `result.json` Status |
|---|---|---|
| Empty file (0 bytes) or no header | `empty_status="empty_file"` / `"empty_no_header"`, writes valid 0-row outputs + zero-drift report, records limitation | `partial` |
| Header-only table (0 data rows) | `empty_status="header_only"`, writes valid header-only outputs + exact 0-row reconciliation | `completed` (with uncertainty note) |
| All-null column | Preserved cleanly (`all_null_column: true`, `missing_rate_pct: 100.0`), zero division-by-zero | `completed` |
| Corrupt encoding / mojibake / mixed CRLF | Decoded via fallback chain + reversible mojibake repair + full storage fault log | `completed` |
| Unknown unit / dimension mismatch / missing MW | Flagged in `unit_mapping.json` & `manual_review_items`; never fabricated | `completed` (with explicit uncertainty) |
| Ambiguous date (`03/04/2024` without rule) | Flagged `ambiguous_date_format` & queued; never guessed | `completed` (with explicit uncertainty) |
| PK conflict (conflicting measurements) | Exported to `conflicts.csv` & `duplicate_groups.json`; isolated or flagged per workorder | `completed` (with explicit uncertainty) |
| Unreadable/corrupt file or permission error | Caught honestly, documented in `limitations`, no fabricated outputs | `failed` or `partial` |
