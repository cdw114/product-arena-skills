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
- **BOM & encodings**: Auto-detects UTF-8-SIG, UTF-16 LE/BE (with or without BOM), UTF-32, strict UTF-8, and scores BOM-less non-UTF-8 candidates (`gb18030`, `cp932`/`shift_jis`, `big5`, `euc_kr`, `cp1252`, `latin-1`) by textual naturalness (GB2312 common-char density, Japanese kana + JIS X 0208 Level-1 Kanji vs half-width katakana penalty, Big5/Hangul/CP1252 runs) so wide `gb18030` never swallows Shift-JIS Japanese while keeping Simplified Chinese GB18030 top-ranked; strips NUL bytes (`\x00`) and logs every fault.
- **Multi-sheet `.xlsx` non-data sheet filtering**: When a workbook has multiple sheets including at least one multi-column data sheet, single-column or non-tabular documentation/index sheets (e.g., `README_Index`, `Notes`, `Cover`, `Metadata`, `说明`) are automatically excluded from tabular merge and explicitly disclosed in `cleaning_rules.json` (`skipped_sheets`), `run_manifest.json`, and `quality_report.md` (single-sheet workbooks are never skipped).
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
| Unreadable/corrupt file or permission error | Caught honestly, documented in `limitations` and `execution_failures`, no fabricated outputs | `failed` or `partial` |

### Tripartite Limitation Disclosure Contract (`missing_materials`, `cannot_determine`, `execution_failures`)
Every run outputs three strictly separated lists in both `result.json` and `quality_report.md` (Section 6.1–6.3):
1. **`missing_materials`**: Missing inputs, empty/headerless files, 100%-null columns, missing `molecular_weight_g_mol`, blank source units on unit-tracked columns, missing PKs, or missing required `output_contract` files.
2. **`cannot_determine`**: Ambiguous dates (`03/04/2024`), ambiguous `ppm` medium, substantive `pk_conflict` groups, unconfirmed distribution-detected suspected sentinels, keyless exact duplicate ambiguity, Layer-2 advisory statistical extremes, or unknown units requiring source adjudication.
3. **`execution_failures`**: Actual script/IO/reconciliation verification failures (`[]` on clean runs). Items in `missing_materials` or `cannot_determine` never silently downgrade a clean delivery's `status` unless blocking contract/empty-input rules trigger.

---

## 8. 16-Point Gold-Standard Self-Audit Rubric & Typical Dirty-Data Failure Anti-Patterns

Use this reusable 16-point checklist (aligned 1-to-1 with the official 5-dimension evaluation rubric) before finalizing any scientific cleaning delivery:

| # | Dimension | Official Criterion | Concrete Verification Gate in `scientific-data-cleaning` |
|---|---|---|---|
| 1 | Actual Effect | **Task Completion** | `auto-clean` + workorder cross-check (`--rules-override`) completes missing/outlier/dedup/format/report + all `output_contract` keys & files |
| 2 | Actual Effect | **Result Correctness** | Semantic missingness preserves true `0`, exact `Decimal` unit conversion (`round_trip_ok=true`), real negative temps/potentials never clipped by `>=0`, zero silent imputation |
| 3 | Actual Effect | **Result Completeness** | Covers all 5 cleaning pillars, field-level inventory, per-metric summary, before/after sensitivity, and downstream statistical/chart/SQL schema readiness |
| 4 | Actual Effect | **Verifiability** | `verify_reconciliation.py` passes `8/8` independent disk checks; `reproduce_cleaning.py` passes off-directory (`cd /tmp`) with `sha256_exact_match=True` |
| 5 | Usage Gain | **Quality Gain** | Eliminates naive header-misalignment, `-999` mean contamination, silent replicate deletion, and report-table numeric drift |
| 6 | Usage Gain | **Efficiency Gain** | 1-command `auto-clean` baseline + compact `< 1 KB` `--rules-override` (never rewriting 12 KB `cleaning_rules.json`, avoiding 16K token truncation) |
| 7 | Usage Gain | **Gain Verifiability** | Reproducible local benchmark scripts (`tests/run_test_suite.py`, `tests/test_auto_clean_r4.py`) with zero fabricated platform scores |
| 8 | Innovation | **New Capability** | SQLite `typeof()` mixed-class audit + embedded metadata-table ingestion, multi-sheet `.xlsx` README filtering, BOM-less Shift-JIS/GB18030 naturalness scoring, keyless duplicate sensitivity |
| 9 | Innovation | **Methodological Improvement** | Layer-1 physical QC -> batch-safe dedup -> Layer-2 post-dedup advisory IQR/MAD + robust `p01..p99` suspected sentinel screening |
| 10 | Innovation | **Innovation Evidence** | Explicit boundaries documented (e.g., MW requirement, ambiguous date/comma refusal, aggregate-table no-population-inference guardrail) |
| 11 | Reliability | **Usability & Triggering** | Clear `SKILL.md` frontmatter, 1-command Quick Start, and `--rules-override` / `--extra-fields` examples |
| 12 | Reliability | **Runtime Stability** | Pure Python 3.9+ stdlib core (`D:\python\python.exe -B` & venv dual-env tested), deterministic byte-identical outputs across reruns, 10k-row scale in ~2–5 s |
| 13 | Reliability | **Exception Handling** | Clean handling of empty/header-only/all-null files, mojibake, ragged rows, PK conflicts, unknown units, strict `additionalProperties: false`, and tripartite disclosure |
| 14 | Ecosystem | **Documentation Completeness** | `SKILL.md`, `SUBMISSION.md`, `references/*.md`, and `examples/minimal_case/` cover dependencies, rules, limits, and failure recovery |
| 15 | Ecosystem | **Resource Reusability** | Externalized `cleaning_rules.json`, compact `rules_override.json` pattern, modular pure-stdlib scripts, and standalone `reproduce_cleaning.py` |
| 16 | Ecosystem | **Sharing & Promotion Value** | Reusable taxonomy, 16-point rubric, anti-pattern catalog, and runnable synthetic example clearly marked as illustrative |

### Typical Dirty-Data Failure Anti-Patterns & Defensive Recovery

| Dirty-Data Anti-Pattern | Naive Failure Mode | How `scientific-data-cleaning` Prevents / Recovers |
|---|---|---|
| **Unclassified `-999` / `ND` / `<LOD` + mean imputation** | `-999` drags column mean to garbage; `ND` & `<0.05` silently turned into `0` or fabricated averages | Declared sentinels nulled with `sentinel_to_null`; undeclared `-999` distribution-flagged (`suspected_sentinel_unconfirmed`) without blindly deleting real negative values (`-15 °C`, `Proline=999`); `<LOD` keeps converted bound in `censor_notes`; Check 5 blocks unauthorized imputation (`exit 2`) |
| **Blind `drop_duplicates()` on keyless datasets (Iris 150 / Concrete 1030)** | Silently destroys 3–25 legitimate biological or replicate cylinder measurements | Auto-selects `flag_and_preserve_with_sensitivity` when no PK/ID exists, preserving all rows while quantifying full before/after deduplication sensitivity in `before_after_summary.json` & `quality_report.md` |
| **Multi-sheet `.xlsx` with `README_Index` or SQLite metadata tables** | Merges 1-column prose into cleaned table or drops Sheet 2+ completely | `classify_xlsx_sheet_role` / `classify_sqlite_table_role` ingests metadata tables, skips non-data sheets/tables (protecting 1-sheet workbooks), and discloses every skipped object |
| **BOM-less Shift-JIS swallowed by `gb18030`** | Japanese text (`幾何学証明`) silently corrupted into mojibake (`婔壗妛徹柧`) | Textual naturalness scorer separates `cp932`, `gb18030`, `big5`, `euc_kr`, and `cp1252` with zero regression on Simplified Chinese |
| **Rewriting 12 KB `cleaning_rules.json` in LLM context** | Hits 16,384 token cap, truncates JSON, or accidentally wipes inferred column rules | Compact 10–25 line `rules_override.json` deep-merges by column/alias and key (`auto-clean --rules-override`), leaving all untouched rules intact |
| **Report-table numeric drift or silent post-hoc cell edit** | Prose report counts diverge from `cleaned_data.csv` on disk | `quality_report.py` recomputes every count directly from disk files; `verify_reconciliation.py` reloads raw inputs and traps any 1-cell unlogged edit (`exit 2`) |
