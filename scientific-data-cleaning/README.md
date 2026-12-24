# `scientific-data-cleaning` — Scientific Data Cleaning & Quality Reporting

Deterministic, checkpoint-reusable scientific data cleaning Skill for published aggregate table transcriptions and structured research tables (`CSV`, `TSV`, `JSON`, `JSONL`, `XLSX`, `XLS`, and read-only `SQLite`).

Entrypoint: [SKILL.md](SKILL.md) · Reference: [references/cleaning_guide.md](references/cleaning_guide.md) · Templates: [examples/plan_template.json](examples/plan_template.json), [examples/data_dictionary_template.json](examples/data_dictionary_template.json), [examples/quality_report_template.md](examples/quality_report_template.md) · Evaluation & Evidence: [SUBMISSION.md](SUBMISSION.md)

## Scope & Non-Goals

- **In scope**: Read-only `io_probe.py inspect` physical probing + unreviewed draft generation (zero blind table stacking or heuristic rule guessing), workorder-grounded declarative `plan.json` execution, multi-encoding audit (`UTF-8`, `UTF-16 LE/BE` + post-decode NUL/replacement/control checks, `GB18030`, `Shift-JIS`, `Big5`, `CP1252`), mojibake & preamble/footer/ragged-row separation, XLSX uncached-formula flagging & zero-padded integer preservation, SQLite read-only `typeof()` auditing (with broken-view isolation), semantic CSV/SQLite `mirrors` verification, 10-class missing/censored/sentinel handling (protecting true `0` globally and per metric), 50-digit case-sensitive SI `Decimal` unit conversion (`mPa` ≠ `MPa`) with affine interval-width safety (`± sd` / `ΔT` scaled by `|slope|` only) and `[a, b]` range splits, fuzzy primary-key normalization & order-invariant `keep_policy` (`priority` / `most_complete` / `latest` / `conflict_isolate`), disk-reread zero-drift bilingual quality reports with 300-DPI PNG + vector SVG visual diagnostics (`charts/quality_overview.{png,svg}`), relational `field_catalog.csv` & `schema.sql`, content-addressed checkpoint `--reuse`, independent 8-gate arithmetic verification, strict contract publishing, and portable replay (`reproduce_cleaning.py --execute`).
- **Out of scope**: Unauthorized imputation, population inference on aggregate tables, statistical modeling/hypothesis testing, figure beautification, database administration, and manuscript writing.

## Dependencies

Python 3.9+. Core CSV/TSV/JSON/SQLite cleaning and verification use the Python standard library only; optional readers for `.xlsx`/`.xls`/`.yaml` are listed in [requirements.txt](requirements.txt).

## Run the Minimal Synthetic Example

Brain-First probe + explicit `plan.json` build + portable replay:

```bash
python3 -B scripts/io_probe.py inspect examples/minimal_case --out /tmp/sdc_demo/intake.json
python3 -B scripts/pipeline.py run \
  --input-dir examples/minimal_case --case examples/minimal_case/case.json \
  --plan examples/minimal_case/plan.json \
  --work /tmp/sdc_demo/run1 --out /tmp/sdc_demo/out
(cd /tmp && python3 -B /tmp/sdc_demo/out/reproduce_cleaning.py --execute)
```

Explicit staged CLI (also supported for custom `binding.json` templates):

```bash
python3 -B scripts/io_probe.py inspect examples/minimal_case
python3 -B scripts/pipeline.py run examples/minimal_case/plan.json examples/minimal_case /tmp/sdc_demo/run_explicit
python3 -B scripts/verify.py /tmp/sdc_demo/run_explicit --inputs examples/minimal_case
python3 -B scripts/bind.py examples/minimal_case/case.json /tmp/sdc_demo/run_explicit examples/minimal_case/binding.json /tmp/sdc_demo/out_explicit --inputs examples/minimal_case --build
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

First rows of published `cleaned_data.csv` (preserving leading-zero `study_id`, true `0`, converted `250 Âµg/L -> 0.25 mg/L`, unit-harmonized censored inequality `<50 Âµg/L -> <0.05` with synchronized `mg/L` unit while strictly excluded from numeric means/SDs, and split `egfr_mean`/`egfr_sd`):

```csv
study_id,batch,arm,biomarker_conc,unit,temp_c,egfr_mean_sd,egfr_mean,egfr_sd
001,B1,Ctrl,0,mg/L,-20,94.2 ± 10.5,94.2,10.5
002,B1,Low,0.25,mg/L,-20,88.4 ± 11.2,88.4,11.2
002,B2,Low,0.28,mg/L,-19.5,87.0 ± 10.8,87,10.8
003,B1,High,<0.05,mg/L,-19,74.6 ± 12.1,74.6,12.1
```

## Known Limitations

- Molar ↔ mass concentration conversion requires explicit `molecular_weight_g_mol`; otherwise flagged `requires_molecular_weight` and withheld from target-unit QC.
- Ambiguous dates (`03/04/2024` without `date_format`) and undeclared European decimal commas (`12,34`) are flagged rather than guessed.
- Substantive primary-key conflicts (including distinct censor bounds, `ND` vs sentinel, or distinct pre-rounding decimals) are isolated to `conflicts.csv` for adjudication rather than silently overwritten.
