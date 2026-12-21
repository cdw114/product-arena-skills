---
name: scientific-data-cleaning
description: Declarative, checkpoint-reusable scientific tabular data cleaning and quality-reporting workflow (CSV/TSV/JSON/JSONL/XLSX/XLS/read-only SQLite). Handles multi-encoding audits (UTF-16 LE/BE, UTF-8, GB18030, Shift-JIS, Big5, CP1252), mojibake and preamble/footer faults, 10-class missing/censored/sentinel rules, 50-digit case-sensitive SI Decimal unit conversion with round-trip & rounding-to-zero verification, semantic CSV/SQLite mirror checks, batch-safe primary-key deduplication & conflict isolation, zero-drift disk reports, independent 8-gate arithmetic verification, and staged JSON Pointer contract binding.
---

# Scientific Data Cleaning (`scientific-data-cleaning`)

**Fast-Path Execution Rule (Read First)**:
- Treat `$S/scripts/*.py` as ready-to-run CLIs. **NEVER `cat`, `sed`, or `grep` `$S/scripts/*.py`** unless a script exits non-zero and its error text is unclear. Never run `selfcheck.py` during a case task (it is for offline skill maintenance only).
- Follow the 4 steps below in **8–14 tool calls total**: (1) run `io_probe.py inspect` + read `/input/` docs & `references/cleaning_guide.md` in 1–2 batched calls → (2) write `$W/plan.json` & run `pipeline.py run` immediately → (3) inspect `$CUR_RUN/report/quality_report.md` & `quality_report.json` keys → (4) write `$W/binding.json` & run `bind.py --build`.
- Every cleaned cell must trace to a verified raw source, an explicit rule from `/input/`, and an independently recomputed report. **Scripts never guess IDs, units, sentinels, or primary keys.**

## 1. Inspect Actual Inputs & Read Workorder (1–2 Batched Calls)

Read `/input/case.json`, `/input/task.md`, and every dictionary/QC/workorder file under `/input/` (including `/input/artifacts/*`), plus `$S/references/cleaning_guide.md` (which contains both wide-table and long-table+mirror `plan.json` templates and the exact `$ref` pointer table). Never mutate `/input/`.

```bash
S=/skills/weekly-skill
W=/app/work
O=/app/output
mkdir -p "$W" "$O"
python3 -B "$S/scripts/io_probe.py" inspect /input --out "$W/intake.json"
```

This single call audits all files, detects encodings (`UTF-8`, `UTF-16 LE/BE`, `GB18030`, `Shift-JIS`, `Big5`, `CP1252`), mojibake, preamble/footer/ragged lines, XLSX sheets & uncached formulas, SQLite `typeof()` mixed storage classes (isolating broken views), and summarizes `case.json`'s `output_contract`.

## 2. Write Declarative `$W/plan.json` & Run Pipeline Immediately

Author `$W/plan.json` directly from the rules in `/input/` and [references/cleaning_guide.md](references/cleaning_guide.md) (starter template: [examples/plan_template.json](examples/plan_template.json); no need to inspect scripts). If raw files require multi-level header flattening or wide↔long pivoting before ingestion, write a small deterministic script in `$W/` to emit a staged input directory `$W/staged_input/` (copying any `/input` rule files alongside the preprocessed table) and pass `$W/staged_input` as the input root to `pipeline.py` and `bind.py` (never mutate `/input/`).

- **Provenance & guardrails**: Cite the dictionary/workorder in `basis` (`>= 8` chars) and list relied-upon `/input/` rule files in `rule_sources`. Keep default `guardrails: {"data_granularity": "published_aggregate_table", "allow_imputation": false, "allow_population_inference": false}` for published aggregate tables (both imputation and population inference are blocked).
- **10-class separation**: True `0` (protected by zero-unit sentinel guard) ≠ `ND` ≠ `<LOD`/`<LOQ (0.05)`/`<50 μg/L` (exact 50-digit `Decimal` bound converted without fabricating point values or rounding non-zero to `0`) ≠ `NA`/blank ≠ declared `sentinels` (`-999`) ≠ Excel error (`#N/A`).
- **Units & affine interval safety**: Declare `target_unit` (+ `unit_column` / `source_unit` / `molecular_weight_g_mol` / `on_unit_error`) on wide columns or `long_schema` + `metrics` on long tables; set `scale_mode: "width"` on standalone SD/uncertainty/`ΔT` columns so affine units scale by `|slope|` only (never subtracting `273.15` or `32`). **Do not set `allowed_values` on a raw `unit_column` before conversion.** SI prefixes are case-sensitive (`mPa` ≠ `MPa`); failed conversions preserve raw values/units and skip target-unit QC automatically.
- **Mirrors, splits & PKs**: When CSV and SQLite mirror the same table, put **only one** in `stack` and declare `mirrors` (**omit `resolve_mismatch` when mirrors match**). Exclude schema-disjoint auxiliary lookup tables from `stack`. `composite_splits` splits `mean ± sd` (auto-applying interval-width scaling on `± sd` when converting units) or `median (q1-q3)` without overwriting existing columns unless `allow_overwrite: true`. Use `deduplication.mode: "collapse"` + `on_conflict: "flag_and_isolate"` when a true PK exists (empty/missing/sentinel PK rows are quarantined automatically unless whitelisted in `allowed_values`); use `mode: "retain"` + `primary_key: []` on keyless replicates.

## 3. Execute Checkpoint Pipeline (Built-In 8-Gate Verification)

```bash
CUR_RUN="$W/run1"
python3 -B "$S/scripts/pipeline.py" run "$W/plan.json" /input "$CUR_RUN"
```

`pipeline.py run` automatically runs all 8 independent verification gates against `/input` before exiting `0` (skip redundant standalone `verify.py` when `pipeline.py` exits `0`). Inspect `$CUR_RUN/report/quality_report.md`, `$CUR_RUN/clean/conflicts.csv`, and `$CUR_RUN/clean/row_decisions.csv` in a single command.
- If a rule needs tweaking or a stage failed (exit `1`), edit `$W/plan.json`, re-run into `$W/run2` with `--reuse "$CUR_RUN"` (`HHH`/`HHR`/`HRR`/`RRR`), and update `CUR_RUN="$W/run2"` once it exits `0`.
- Never hand-edit files inside `$CUR_RUN`. If inputs are empty or 0 rows survive, bind an honest `"partial"` result matching `output_contract`.

## 4. Bind Exact `output_contract` & Publish to `/app/output`

Write `$W/binding.json` (model: [examples/minimal_case/binding.json](examples/minimal_case/binding.json); `$ref` pointer leaves in [references/cleaning_guide.md](references/cleaning_guide.md)) mapping every field of `/input/case.json["output_contract"]` via RFC 6901 `{"$ref": "/..."}` roots (`/case`, `/index`, `/report`, `/summary`, `/units`, `/duplicates`, `/mirrors`, `/sources`, `/state`, `/checks`, `/change_log`, `/artifacts`). When any nested contract object sets `additionalProperties: false`, bind its exact allowed leaf fields explicitly (e.g. `{"raw_data_rows": {"$ref": "/report/row_reconciliation/raw_data_rows"}, ...}`) instead of `$ref`-ing a superset object:

```bash
python3 -B "$S/scripts/bind.py" /input/case.json "$CUR_RUN" "$W/binding.json" "$O" --inputs /input --build && \
python3 -B "$S/scripts/bind.py" /input/case.json "$CUR_RUN" "$W/binding.json" "$O" --inputs /input
```

`bind.py --build` runs all 8 verification gates against `/input`, stages outputs cleanly before committing to `/app/output/` (exiting `1` with a concise 1-line JSON error on stderr and leaving existing outputs untouched on any mismatch), enforces root `case_id` and honest `status`, checks `output_contract` constraints, writes `published_manifest.json` + flat `replay.md`, and verifies byte-exact parity on `/app/output/result.json`.

**Out of scope**: statistical hypothesis testing/modeling, publication figure styling, database IAM, and manuscript writing.
