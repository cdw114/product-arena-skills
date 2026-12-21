# `scientific-data-cleaning` — Scientific Data Cleaning & Quality Reporting

Deterministic, checkpoint-reusable scientific data cleaning Skill for published aggregate table transcriptions and structured research tables (`CSV`, `TSV`, `JSON`, `JSONL`, `XLSX`, `XLS`, and read-only `SQLite`).

Entrypoint: [SKILL.md](SKILL.md) · Reference: [references/cleaning_guide.md](references/cleaning_guide.md) · Starter Template: [examples/plan_template.json](examples/plan_template.json) · Evaluation & Evidence: [SUBMISSION.md](SUBMISSION.md)

## Scope & Non-Goals

- **In scope**: Multi-encoding audit (`UTF-8`, `UTF-16 LE/BE` + post-decode NUL/replacement/control checks, `GB18030`, `Shift-JIS`, `Big5`, `CP1252`), mojibake & conservative preamble/footer/ragged-row separation, XLSX uncached-formula flagging & zero-padded integer format preservation, SQLite read-only `typeof()` auditing (with broken-view fault isolation), semantic CSV/SQLite `mirrors` verification, 10-class missing/censored/sentinel handling (protecting true `0` globally and per metric), 50-digit case-sensitive SI `Decimal` unit conversion (`mPa` ≠ `MPa`) with affine interval-width safety (`± sd` / `ΔT` scaled by `|slope|` only), delivered round-trip & rounding-to-zero checks, overwrite-guarded composite splits, unit-harmonized cross-column checks, semantic batch-safe PK deduplication with sentinel/missing PK quarantine & conflict isolation, keyless replicate retention with sensitivity stats, disk-reread zero-drift quality reports (with non-pooled homogeneous-unit stats), content-addressed checkpoint `--reuse`, independent 8-gate arithmetic verification, and staged JSON Pointer contract binding.
- **Out of scope**: Unauthorized imputation, population inference on aggregate tables, statistical modeling/hypothesis testing, figure beautification, database administration, and manuscript writing.

## Dependencies

Python 3.9+. Core CSV/TSV/JSON/SQLite cleaning and verification use the Python standard library only; optional readers for `.xlsx`/`.xls`/`.yaml` are listed in [requirements.txt](requirements.txt).

## Run the Minimal Synthetic Example

```bash
python3 -B scripts/io_probe.py inspect examples/minimal_case
python3 -B scripts/pipeline.py run examples/minimal_case/plan.json examples/minimal_case /tmp/sdc_demo/run1
python3 -B scripts/verify.py /tmp/sdc_demo/run1 --inputs examples/minimal_case
python3 -B scripts/bind.py examples/minimal_case/case.json /tmp/sdc_demo/run1 examples/minimal_case/binding.json /tmp/sdc_demo/out --inputs examples/minimal_case --build
python3 -B scripts/bind.py examples/minimal_case/case.json /tmp/sdc_demo/run1 examples/minimal_case/binding.json /tmp/sdc_demo/out --inputs examples/minimal_case
python3 -B /tmp/sdc_demo/out/code/pipeline.py run /tmp/sdc_demo/out/plan.json examples/minimal_case /tmp/sdc_demo/replay
python3 -B scripts/verify.py /tmp/sdc_demo/run1 --inputs examples/minimal_case --other /tmp/sdc_demo/replay
```

### Run Summary Excerpt (Synthetic Minimal Case, Non-Benchmark)

Running the commands above on `examples/minimal_case/raw_published_table.csv` (11 raw data rows + 1 preamble + 1 footer) yields the following summary fields across `quality_report.json` and `checks.json` (while `examples/minimal_case/binding.json` binds the contract fields into `/tmp/sdc_demo/out/result.json`):

```json
{
  "case_id": "synthetic_aggregate_example",
  "status": "completed",
  "row_reconciliation": {
    "raw_data_rows": 11,
    "cleaned_rows": 8,
    "exact_duplicate_removed": 1,
    "conflict_isolated_rows": 2,
    "quarantined_rows": 0,
    "partition_exact_match": true
  },
  "checks": "8/8"
}
```

First rows of published `cleaned_data.csv` (preserving leading-zero `study_id`, true `0`, converted `250 Âµg/L -> 0.25 mg/L`, blanked censored `<50 Âµg/L` with synchronized `mg/L` unit and `<0.05 mg/L` logged in `unit_mapping.json` & `row_decisions.csv`, and split `egfr_mean`/`egfr_sd`):

```csv
study_id,batch,arm,biomarker_conc,unit,temp_c,egfr_mean_sd,egfr_mean,egfr_sd
001,B1,Ctrl,0,mg/L,-20,94.2 ± 10.5,94.2,10.5
002,B1,Low,0.25,mg/L,-20,88.4 ± 11.2,88.4,11.2
002,B2,Low,0.28,mg/L,-19.5,87.0 ± 10.8,87,10.8
003,B1,High,,mg/L,-19,74.6 ± 12.1,74.6,12.1
```

## Run the 94-Check Executable Self-Audit & 5-Condition Local Ablation

```bash
python3 -B scripts/selfcheck.py /tmp/sdc_selfcheck
python3 -B scripts/ablation.py
```

`selfcheck.py` verifies encoding detection & fail-closed corrupt decoding, case-sensitive SI (`mPa` vs `MPa`), affine interval-width safety (`298.15 ± 2.0 K -> 25 ± 2 degC`, `77 ± 9 degF -> 25 ± 5 degC`), authorized vs rounding-to-zero precision checks, `<LOQ (x)` & European `decimal_mark: ","`, negative-slope censor bounds, MW & `ppm` guards, global & per-metric zero-unit sentinel guards, strict full-token/integer/calendar-date parsing, shared `unit_column` order independence, overwrite-guarded composite splits & derived-column reporting, unit-harmonized cross-checks, non-pooled homogeneous-unit stats, semantic PK deduplication, sentinel/missing PK quarantine & SQLite `NULL` vs `""` mirror parity, broken-view isolation, `rule_sources` invalidation, cold/warm `--reuse` checkpoint parity, published-file tamper detection, staged `bind.py` verification, documented `$ref` pointer bindings, and starter template validation. `ablation.py` executes 5 local synthetic ablation conditions (naive `DictReader`, unharmonized/zero-imputed, keep-first dedup, affine-offset SD vs width-safe + PK quarantine, and full cold/warm checkpoint parity).

## Known Limitations

- Molar ↔ mass concentration conversion requires explicit `molecular_weight_g_mol`; otherwise flagged `requires_molecular_weight` and withheld from target-unit QC.
- Ambiguous dates (`03/04/2024` without `date_format`) and undeclared European decimal commas (`12,34`) are flagged rather than guessed.
- Substantive primary-key conflicts (including distinct censor bounds, `ND` vs sentinel, or distinct pre-rounding decimals) are isolated to `conflicts.csv` for adjudication rather than silently overwritten.
