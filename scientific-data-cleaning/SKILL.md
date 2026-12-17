---
name: scientific-data-cleaning
description: Deterministic, auditable scientific data cleaning and quality-reporting workflow for published aggregate table transcriptions and structured research datasets (CSV/TSV/JSON/multi-sheet XLSX/SQLite). Features one-command `auto-clean` orchestration with automatic encoding naturalness scoring (UTF-8/GB18030/Shift-JIS/Big5/CP1252), SQLite `typeof()` & metadata-table ingestion, multi-sheet non-data worksheet filtering, smart rule inference with negative-value protection and distribution-confirmed suspected sentinel review, keyless duplicate sensitivity retention, exact Decimal unit conversion with round-trip verification, zero-drift before/after summaries & diagnostics charts, standalone `reproduce_cleaning.py`, and 8-gate independent disk reconciliation verification.
---

# Scientific Data Cleaning & Processing (`scientific-data-cleaning`)

Use this Skill to clean scientific tabular datasets—including **published aggregate table transcriptions with injected storage/encoding faults, data dictionaries, per-metric unit/QC rules, and explicit cleaning workorders** as well as **multi-table SQLite and public benchmark datasets**—and deliver independently verified, reproducible outputs under `/app/output` (including `/app/output/result.json`).

All scripts under `scripts/` require **only Python 3.9+ standard library** (zero network calls, zero external LLM calls; automatically enhances with `openpyxl`, `PyYAML`, or `matplotlib` when installed without failing when absent).

---

## Quick Start — One-Command End-to-End Cleaning (`auto-clean`)

Assume default platform mount `S=/skills/weekly-skill` (adjust to this Skill's directory if run locally). Always pass `-B` to `python3` to avoid writing `__pycache__` into the Skill directory.

```bash
S=/skills/weekly-skill
python3 -B "$S/scripts/run_cleaning.py" auto-clean \
  --input-dir /input \
  --out /app/output \
  --work /app/work
```

What this single command executes automatically:
1. **Multi-source recursive discovery & fault profiling**: Recursively scans `/input/` (including `/input/case.json`, `/input/material.json`, `/input/task.md`, `/input/artifacts/*` cleaning workorders, dictionaries in JSON/YAML/CSV/TSV/Markdown/SQLite metadata tables, QC rules, CSV/TSV/JSON/multi-sheet `.xlsx` with documentation-sheet filtering, and SQLite databases with `SELECT typeof()` storage-class auditing).
2. **Smart rule self-compilation**: Auto-infers column dtypes (protecting IDs/leading zeros), header units, physically safe advisory bounds (`[0, 100]` for `%`, `[0, 14]` for pH, `>= 0` for mass/concentration/strength/dimensions while **never** applying `>= 0` to temperature/potential/voltage/delta/log/coordinates), distribution-confirmed suspected sentinels (`-999`/`9999` flagged for review without blindly deleting legitimate values), and **keyless duplicate sensitivity retention** (preserving biological/replicate duplicates when no ID column exists, with full before/after deduplication comparison).
3. **Deterministic audited cleaning + zero-drift reporting**: Produces `<output_filename>` (default `cleaned_data.csv`), `cleaned_audit_rows.csv`, `change_log.jsonl`/`.csv`, `unit_mapping.json`, `duplicate_groups.json`, `conflicts.csv`, `quarantine.csv`, `before_after_summary.json`, `quality_report.json`/`.md`, cleaning diagnostics chart (`cleaning_diagnostics.svg` + high-DPI `cleaning_diagnostics.png` when `matplotlib` is installed), and standalone `reproduce_cleaning.py`.
4. **Contract-compliant packaging & 8-gate independent verification**: Validates every disk artifact (`reconciliation_verification.json`, 8/8 checks) and writes `/app/output/result.json` supporting list-type, dict-type, and JSON-Schema `output_contract` (mapping official root fields `editable_source`, `export_artifact`, `content_map`, `compliance_checks`, `exceptions` [allowing legitimate `[]`], `primary_result`, `change_records`, `provenance`, `uncertainty`, plus explicit tripartite `missing_materials` / `cannot_determine` / `execution_failures` disclosure, semantic synthesis for unseen domain-custom keys, and strict key pruning ONLY when `additionalProperties: false` is explicitly declared). Non-fatal advisories go to `warnings`/`manual_review_items` and **never** downgrade a clean delivery's `status` to `"partial"`.

### Mandatory Post-Baseline Workorder Cross-Check & Compact `--rules-override` (Anti-16K Truncation)

> **HARD TOKEN GUARDRAIL — NEVER REWRITE THE FULL ~12 KB `cleaning_rules.json`!**
> Auto-compiled `cleaning_rules.json` files commonly exceed **12 KB**. Rewriting the full file from scratch risks hitting the 16,384 output+reasoning token limit and truncating JSON. **Always write a compact 10–25 line (< 1 KB) `/app/work/rules_override.json`** containing **only** the columns, metrics, `composite_splits`, `cross_checks`, or `deduplication` keys that need adjustment—`auto-clean --rules-override` **deep-merges** by column/alias and key without wiping any untouched column or inferred rule!

**Do NOT stop blindly after the default `auto-clean` baseline when custom instructions exist.** After running the baseline, **always read `/input/task.md`, `/input/material.json`, every file under `/input/artifacts/`, and `/app/work/cleaning_rules.json` item-by-item** to check for any case-specific requirements:
- Explicit **composite column splits** (`mean ± SD`, `median (IQR)` → `composite_splits`),
- **Derived / cross-column consistency checks** (`ci_low <= estimate <= ci_high`, `part <= whole`, `sum_check` → `cross_checks`),
- **Molecular-weight-mediated conversions** (`molecular_weight_g_mol` for `mg/dL ↔ mmol/L` or `mg/L ↔ μmol/L`) or custom unit factors (`custom_unit_factors`),
- **Explicitly authorized deterministic imputation** (`guardrails.allow_imputation: true` + `workorder_authorized_imputation: true` + `imputation_justification` citing the workorder) or explicit **sentinel nullification** (`columns.<col>.sentinels: [-999]` or `sentinels.numeric_sentinels`),
- Explicit **deduplication or conflict policy** (`deduplication.mode: "drop_exact"` / `"preserve_keyless"`, `primary_key`, `unique_pk_required`, `on_conflict`),
- Any bespoke `output_contract` fields flagged in `contract_review_hint` / `synthesized_custom_fields`.

Example compact `< 1 KB` `/app/work/rules_override.json` (preserves all other columns intact):
```json
{
  "columns": {"conc_mg_l": {"target_unit": "mg/L", "sentinels": [-999]}},
  "deduplication": {"mode": "drop_exact"},
  "cross_checks": [{"id": "ci_order", "type": "order", "columns": ["ci_low", "estimate", "ci_high"]}]
}
```

Apply overrides and custom contract fields in **1 re-run**, then verify off-directory byte-exact reproducibility:

```bash
python3 -B "$S/scripts/run_cleaning.py" auto-clean \
  --input-dir /input --out /app/output --work /app/work \
  --rules-override /app/work/rules_override.json \
  --extra-fields /app/work/extra_fields.json
python3 -B /app/output/reproduce_cleaning.py
```

Useful optional flags: `--primary-table <sheet_or_sqlite_table>`, `--drop-keyless-duplicates`, `--preserve-keyless-duplicates`, `--no-plots`, `--partial-reason "<honest limitation>"`.

---

## Non-Negotiable Scientific & Engineering Guardrails

1. **Read Actual Files, Never Assume Labels**: Inspect `/input/case.json`, `/input/task.md`, and all actual files in `/input/`. Never assume undocumented files (e.g., `quality-gold.md`) exist. Never mutate `/input/` or copy Skill scripts into `/app/output/`.
2. **Zero Unauthorized Imputation & No Population Inference on Aggregate Tables**:
   - Published aggregate table transcriptions are **not** raw subject-level experiments. Do **not** infer population statistics across aggregate rows and do **not** impute missing, censored, sentinel, or invalid values unless the workorder explicitly authorizes a deterministic formula (`workorder_authorized_imputation: true` + `imputation_justification`).
   - Strictly separate **true zero (`0`)** ≠ **not detected (`ND`)** ≠ **below detection limit (`<LOD`/`<LOQ`)** ≠ **unreported missing (`NA`/blank)** ≠ **declared sentinel (`-999`)** ≠ **corrupted/invalid (`#VALUE!`)**.
3. **Batch-Safe PK Deduplication & Keyless Sensitivity Retention**:
   - When a primary key or ID exists, preserve all distinguishing dimensions (`batch`, `cohort`, `arm`, `timepoint`, `subgroup`, `metric`), drop exact/unit-consistent near-duplicates with logged survivorship, and **never silently pick a winner on substantive PK conflicts**—export to `conflicts.csv` (and isolate when `unique_pk_required: true`).
   - When a dataset has **no primary key / no ID column** (e.g., replicate measurements like UCI Iris / Concrete), preserve duplicate feature rows by default (`flag_and_preserve_with_sensitivity`), quantify them in `duplicate_groups.json`, and emit full before/after deduplication sensitivity stats in `before_after_summary.json` and `quality_report.md` (override with `--drop-keyless-duplicates` if the workorder explicitly requires deduplication).
4. **Lossless, Reversible Transformations**: Use exact 28-digit `Decimal` unit conversion (`scripts/units.py`) with round-trip verification (`unit_mapping.json`). Never convert molar ↔ mass concentration without explicit `molecular_weight_g_mol`. Preserve leading zeros on ID columns and log every cell edit in `change_log.jsonl`.
5. **Lenient Outside, Strict Inside**: Non-fatal advisories (`skipped_sheets`, `skipped_tables`, `suspected_sentinel_unconfirmed`, `keyless_exact_duplicate_preserved`, `advisory_statistical_extreme`, `matplotlib_unavailable`) stay in `warnings`/`manual_review_items` and never self-harm `status`. True failures (row conservation mismatch, silent unlogged edit, unauthorized imputation, tampering, missing required contract deliverables) always hard-fail with exit code `2`.

---

## Step-by-Step Pipeline Subcommands (Full Manual Control)

All granular Stage 0–4 subcommands remain 100% supported whenever manual rule authoring between stages is preferred:

```bash
# Stage 0: Discover inputs, encoding/SQLite typeof() faults, and output_contract
python3 -B "$S/scripts/run_cleaning.py" discover \
  --input-dir /input --out-manifest /app/work/case_manifest.json --init-result /app/output/result.json

# Stage 1: Compile rules (add --smart-infer for automatic dtype/unit/bound/sentinel inference), edit, and validate
python3 -B "$S/scripts/run_cleaning.py" compile-rules \
  --manifest /app/work/case_manifest.json --smart-infer --out /app/work/cleaning_rules.json
python3 -B "$S/scripts/run_cleaning.py" compile-rules --validate /app/work/cleaning_rules.json

# Stage 2-4: Deterministic clean -> report -> 8-gate verify -> contract-checked result.json
python3 -B "$S/scripts/run_cleaning.py" run \
  --rules /app/work/cleaning_rules.json --out-dir /app/output --work-dir /app/work --case-json /input/case.json

# Optional Stage 4 re-packaging after adding bespoke extra contract fields or files:
python3 -B "$S/scripts/run_cleaning.py" package \
  --out-dir /app/output --work-dir /app/work --case-json /input/case.json --extra-fields /app/work/extra_fields.json
```

*(Individual stages `clean`, `report`, `verify`, `package`, and `check-package` can also be invoked directly.)*

---

## Scope & Reference Documentation

- **In scope**: Missing/censored/sentinel classification, two-layer physical + advisory QC, batch-safe PK & keyless duplicate handling, encoding/mojibake/format/SQLite `typeof()`/Decimal unit conversion, zero-drift quality & before/after sensitivity reporting, diagnostic charts, and reproducible rule pipelines.
- **Out of scope**: Statistical hypothesis testing/modeling, manuscript writing, database IAM/administration, experimental design.
- Detailed taxonomy, guardrails & exception matrix: [references/cleaning_taxonomy_and_rules.md](references/cleaning_taxonomy_and_rules.md)
- Rule schema, reconciliation checks & contract guide: [references/rule_schema_and_contract.md](references/rule_schema_and_contract.md)
- Self-contained illustrative example: [examples/minimal_case/EXAMPLE_README.md](examples/minimal_case/EXAMPLE_README.md)
