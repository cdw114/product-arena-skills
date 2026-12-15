---
name: scientific-data-cleaning
description: Deterministic, auditable scientific data cleaning and quality-reporting workflow for published aggregate table transcriptions and structured research datasets. Handles storage/encoding/mojibake faults, dictionary-driven schema normalization, semantic missingness/censoring classification (true 0 vs ND vs <LOD vs NA vs -999 without silent imputation), exact Decimal per-metric unit conversion with reversibility checks, two-layer physical/advisory QC, batch-safe PK deduplication with conflict isolation, zero-drift quality reports, and independent disk-level reconciliation verification.
---

# Scientific Data Cleaning & Processing (`scientific-data-cleaning`)

Use this Skill to clean scientific tabular datasets (especially **published aggregate table transcriptions with injected storage/encoding faults, data dictionaries, per-metric unit/QC rules, and explicit cleaning workorders**) and produce fully reproducible, independently reconciled outputs under `/app/output` (including `/app/output/result.json`).

All scripts under `scripts/` require **only Python 3.9+ standard library** (no network, no external LLM calls; automatically accelerates with `openpyxl`/`PyYAML` when installed).

---

## Non-Negotiable Scientific & Engineering Rules

1. **Read Actual Files, Never Assume Labels**: Inspect `/input/case.json`, `/input/task.md` (and `./task.md`), all dictionary/rule/workorder/data files under `/input/`, and `environment/resources.yaml` (if present). Do **not** assume any undocumented runtime file (such as `quality-gold.md`) exists. If a source PDF is supplied and referenced by the workorder, extract real text/tables from the PDF instead of guessing.
2. **Never Mutate `/input/`**: Raw inputs are read-only provenance. Perform intermediate work in `/app/work/` and write final deliverables to `/app/output/`. Do not copy Skill scripts into `/app/output/`.
3. **Zero Unauthorized Imputation & No Population Inference on Aggregate Tables**:
   - Published aggregate table transcriptions are **not** raw subject-level experiments. Do **not** infer population statistics (e.g., pooled t-tests/ANOVA across aggregate rows) and do **not** impute missing, censored, sentinel, or invalid source values unless the explicit cleaning workorder explicitly authorizes a deterministic formula.
   - Strictly distinguish: **true zero (`0`)** ≠ **not detected (`ND`)** ≠ **below detection limit (`<LOD`/`<LOQ`)** ≠ **unreported missing (`NA`/blank)** ≠ **declared sentinel (`-999`)** ≠ **corrupted/invalid (`#VALUE!`, unparseable)**.
4. **Batch-Safe Primary-Key Deduplication**: Build deduplication keys strictly from the dictionary and workorder, preserving all distinguishing dimensions (`batch`, `cohort`, `arm`, `timepoint`, `subgroup`, `metric`, `table_id`). Deduplicate exact duplicates and unit-verified consistent near-duplicates with logged survivorship rationale; **never silently pick a winner on substantive PK conflicts**—export them to `conflicts.csv` (and isolate when `unique_pk_required: true`).
5. **Lossless, Reversible Transformations**: Use exact `Decimal` unit conversion (`scripts/units.py`) with round-trip verification (`unit_mapping.json`). Never convert molar ↔ mass concentration without an explicit `molecular_weight_g_mol` from the dictionary/rules. Preserve leading zeros on ID columns and log every cell edit in `change_log.jsonl`.
6. **Zero-Drift Report & Reconciliation Gate**: Generate `quality_report.json` and `quality_report.md` directly from the saved output files on disk, then pass all 8 independent checks in `verify_reconciliation.py` before finalizing `/app/output/result.json`.

---

## Stage 0 — Discover Inputs, Profile Faults & Lock Output Contract

Assume default platform mount `S=/skills/weekly-skill` (adjust to this file's directory if run locally). Always pass `-B` to `python3` to avoid writing `__pycache__` into the Skill directory.

```bash
S=/skills/weekly-skill
mkdir -p /app/work /app/output
python3 -B "$S/scripts/run_cleaning.py" discover \
  --input-dir /input \
  --out-manifest /app/work/case_manifest.json \
  --init-result /app/output/result.json
```

Immediately read `/app/work/case_manifest.json`, `/input/case.json`, `/input/task.md`, and every file listed under `role_index` (`dictionary`, `qc_rules`, `workorder`, `markdown_doc`, `structured_doc`). Lock down:
- Exact `case_id` and every required field & artifact filename in `output_contract`;
- Whether the dataset is **wide** (each column is a metric) or **long/per-metric** (`metric` + `value` + `unit` columns);
- Exact primary key columns, column aliases, declared numeric sentinels (e.g., `-999`), target units, molecular weights (if any), physical QC bounds, allowed enums, cross-column checks, and required conflict/QC actions (`flag_only` vs `null_and_flag` vs `quarantine` vs `flag_and_isolate`);
- Storage/encoding faults already detected (`bom`, non-UTF-8 encoding, mojibake repairs, delimiter, preamble/footer lines, ragged rows, empty/all-null columns).

---

## Stage 1 — Compile, Review & Validate Externalized Cleaning Rules

Draft `/app/work/cleaning_rules.json` automatically from the discovered manifest (or pass explicit `--input-table`, `--dictionary`, `--qc-rules`, `--workorder` flags if filenames are non-standard):

```bash
python3 -B "$S/scripts/run_cleaning.py" compile-rules \
  --manifest /app/work/case_manifest.json \
  --out /app/work/cleaning_rules.json
```

**Mandatory Agent Review Step** (do not skip):
Inspect `/app/work/cleaning_rules.json` line-by-line against `/input/task.md` and any prose workorder/dictionary files! Refine the JSON to capture every explicit case requirement:
- `io_options.output_filename` (match exact cleaned table filename requested by `output_contract`/workorder);
- `io_options.output_schema_mode` (`strict_canonical_with_sidecar_audit` when exact canonical columns are required; `clean_plus_flags` when inline flag columns are requested);
- `columns.<name>` (`aliases`, `dtype`, `target_unit`, `unit_column`, `min_value`, `max_value`, `allowed_values`, `sentinels`, `date_format`, `decimal_mark`, `strip_footnote_markers`, `on_qc_fail`, `on_invalid`);
- `long_schema` & `metrics.<name>` (`aliases`, `target_unit`, `molecular_weight_g_mol`, `min_value`, `max_value`, `non_negative`, `on_qc_fail`, `on_unit_error`, `max_decimals`);
- `custom_unit_factors` (e.g. confirming aqueous `ppm -> mg/L`), `composite_splits` (`source_column`, `primary_target`/`secondary_target` or `target_columns`, `pattern: "pm"|"paren"|"auto"` ONLY when explicitly ordered), and `cross_checks` (`order` with `left`/`right` or `columns` chain, `subset_count`, `sum_check`);
- Note: `.csv`/`.tsv` dictionaries (e.g. `field_dict.csv`) and `output_contract.output_filename` are auto-ingested during Stage 0–1; prose `.md` rules/workorders must still be transcribed into `cleaning_rules.json` during this review step;
- `deduplication` (`primary_key`, `unique_pk_required`, `on_conflict`, `pk_normalization`);
- Confirm `guardrails.allow_imputation` remains `false` and `guardrails.allow_population_inference` remains `false` for published aggregate tables.

Validate the compiled rules (must exit `0`):

```bash
python3 -B "$S/scripts/run_cleaning.py" compile-rules \
  --validate /app/work/cleaning_rules.json
```

---

## Stage 2 & Stage 3 — Execute Deterministic Cleaning, Zero-Drift Report & Independent Verification

Run the end-to-end deterministic pipeline (`clean` -> `report` -> `verify` -> `package`):

```bash
python3 -B "$S/scripts/run_cleaning.py" run \
  --rules /app/work/cleaning_rules.json \
  --out-dir /app/output \
  --work-dir /app/work \
  --case-json /input/case.json
```

*(You may also invoke `clean`, `report`, `verify`, and `package` individually for debugging.)*

What this produces under `/app/output/`:
- `<output_filename>` (default `cleaned_data.csv`): BOM-free UTF-8 cleaned table ready for downstream use.
- `cleaned_audit_rows.csv`: 1-to-1 disposition mapping for every `raw_row_id` (`kept`, `exact_duplicate_removed`, `near_duplicate_removed`, `quarantined`, `conflict_isolated`), survivor ID, QC flags, and censoring bounds.
- `quality_report.json` & `quality_report.md`: Field-level and per-metric quality report computed directly from disk artifacts, plus downstream statistical/chart/database readiness guardrails.
- `cleaning_rules.json` & `run_manifest.json`: Externalized rules + SHA-256 input/output provenance for exact third-party reproduction.
- `change_log.jsonl` & `change_log.csv`: Complete cell-, header-, storage-, and row-level edit history with raw values and rule rationales.
- `unit_mapping.json`: Every unit normalization & conversion formula with round-trip verification error.
- `duplicate_groups.json`, `conflicts.csv`, `quarantine.csv`: Full deduplication survivorship, PK conflict groups, and quarantined rows.
- `reconciliation_verification.json`: Independent 8-check verification audit.
- `result.json`: Final structured metadata matching `case_id` and `output_contract`.

---

## Stage 4 — Inspect Verification, Fulfill Custom Contract Items & Finalize

1. Inspect `/app/output/reconciliation_verification.json` and `/app/output/result.json`:
   - Confirm `reconciliation_verification.all_pass == true` (`8/8` checks passed). If any check fails (exit code `2`), inspect `errors`, fix `/app/work/cleaning_rules.json` or contract mapping, and re-run Stage 2–4 cleanly.
   - Check `output_contract_check.missing_fields` and `missing_files`.
2. If the case's `output_contract` or workorder requires **bespoke extra files** (e.g., an extra per-table summary CSV, a SQL check output, or an explicit workorder-specific chart/report) or **custom `result.json` fields**:
   - Generate the extra file deterministically from `/app/output/<cleaned_table>` and `/app/output/quality_report.json` (never hand-type divergent numbers!).
   - Write custom fields to `/app/work/extra_contract_fields.json` and re-run `package`:
     ```bash
     python3 -B "$S/scripts/run_cleaning.py" package \
       --out-dir /app/output \
       --case-json /input/case.json \
       --extra-fields /app/work/extra_contract_fields.json
     ```
3. **Inspect `manual_review_items` and `quality_report.md`** to verify every unresolved issue (`pk_conflict`, `unknown_unit`, `requires_molecular_weight`, `ambiguous_date_format`, `qc_bound_violation`, `ragged_overflow`) is honestly explained rather than silently masked.
4. **Honest Partial/Failed Reporting**: If an input file is unreadable, empty, corrupted beyond recovery, or lacks required units/MW to complete a requested conversion, pass `--partial-reason "<exact reason>"` to `package` and keep `status: "partial"` or `"failed"` honestly.

---

## Scope & Reference Documentation

- **In scope**: Missing/censored/sentinel classification, two-layer physical + advisory anomaly QC, batch-safe duplicate/near-duplicate/conflict resolution, encoding/mojibake/format/unit conversion, zero-drift quality reporting, and reproducible rule pipelines.
- **Out of scope**: Statistical hypothesis testing/modeling, publication-grade figure styling, database administration/IAM, experimental design, manuscript writing.
- Detailed taxonomy, guardrails & exception matrix: [references/cleaning_taxonomy_and_rules.md](references/cleaning_taxonomy_and_rules.md)
- Rule schema, reconciliation checks & minimal example guide: [references/rule_schema_and_contract.md](references/rule_schema_and_contract.md)
- Self-contained illustrative example: [examples/minimal_case/EXAMPLE_README.md](examples/minimal_case/EXAMPLE_README.md)
