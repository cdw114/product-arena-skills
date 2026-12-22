# `scientific-multistep-analysis` — Multi-Step Scientific Data Analysis Skill · v6.6.1

Deterministic, 5-stage checkpoint-reusable scientific data analysis workflow for tabular files (`CSV`, `TSV`, `JSON`, `JSONL`, `XLSX`, `XLS`) and read-only multi-table `SQLite` databases.

Entrypoint: [SKILL.md](SKILL.md) · Reviewer Checklist: [EVALUATION_NOTES.md](EVALUATION_NOTES.md) · Submission Notes: [SUBMISSION.md](SUBMISSION.md) · Local Mechanism Checks: [eval/LOCAL_VALIDATION.md](eval/LOCAL_VALIDATION.md)

## Interpreting the checks

Use `analysis.regressions[].adjust_for` for paired estimates on identical observations. The [configuration guide](references/analysis_guide.md) shows how to link questions to model evidence. The verifier checks the overall F statistic for every OLS fit and independently recalculates simple-regression HC3 errors. It cannot decide whether the chosen model answers a natural-language question. Inspect the actual predictors and sample before drawing a conclusion.

## Architecture (3 Core Scripts)

- [scripts/io_contract.py](scripts/io_contract.py): Pure-stdlib audited multi-encoding loader (`UTF-8`, `UTF-16 LE/BE`, `GB18030`, `Shift-JIS`, `Big5`, `CP1252`), unnamed/duplicate header normalization, pure-stdlib + `openpyxl` `.xlsx` and optional `xlrd` `.xls` readers, read-only SQLite `typeof()` audit (composite-FK safe), row-level `compare_rows()` parity, 50-digit exact `Decimal` unit conversion (including censored bounds & affine interval widths), 10-class missing/censored/sentinel classification, ID-column detection, and unified `output_contract` construction/validation (never fabricating unbound scientific values).
- [scripts/run_analysis.py](scripts/run_analysis.py): 5-stage content-addressed checkpointed pipeline (`ingest → clean → analyze → visualize → report`) with per-stage `state.json` persistence, mid-pipeline failure recovery (`--reuse`), zero-fanout SQLite `LEFT JOIN` (reporting `unmatched_left_rows`), step-level `exclusion_ledger.json` & `denominator_provenance.json`, dual-track assumption-gated statistics (Holm-Bonferroni & BH-FDR, pairwise Welch `t` / Mann-Whitney `U`, HC3 OLS with categorical covariates & Cook's D exploratory refit, 1:1 design-confounding detection, single-row outlier direction-flip attribution), per-figure `figures/<id>.data.json` + 300-DPI PNG + deterministic SVG, single-source `{{M:...}}` backfill (including optional `report.extra_files`), compact CLI `review` digest, and portable `reproduce_analysis.py`.
- [scripts/verify_replay.py](scripts/verify_replay.py): Independent pure-stdlib double-precision (`1e-9`) verifier auditing stage hashes, published-vs-stage byte parity, row conservation, descriptive/group arithmetic, point-by-point figure `*.data.json` alignment, backfill integrity, contract compliance (`delivery_ready`), and byte-exact replay (`--other-out`, covering `result.json`, `stats_results.json`, `report.md`, `*.data.json`, and `.svg`).

## Installation & Dependencies

Python 3.9+ required.
- **Standard library only**: ingestion (`CSV`/`TSV`/`JSON`/`JSONL`/stdlib `.xlsx`/`SQLite`), cleaning, lineage ledgers, descriptive statistics, rank Spearman correlation, fallback SVG charts, and independent verification. Without `scipy`/`numpy`, inferential p-values and multiple OLS are omitted and runs honestly return `"status": "partial"`.
- **Full analysis & high-DPI plotting**: install dependencies listed in [requirements.txt](requirements.txt):

```bash
python3 -m pip install -r requirements.txt
```

## Quick Local Verification (Synthetic Fixtures Only)

```bash
# 1. Minimal synthetic demo (cold RRRRR -> warm HHHHR -> /tmp replay)
python3 -B examples/smoke_run.py

# 2. Modular unit-test suite (26 tests; passes both full environment and stdlib-only `-S`)
python3 -B -m unittest discover -s tests -v

# 3. Six-condition local mechanism, checkpoint-reuse & failure-recovery check
python3 -B eval/run_local_checks.py
```

*Illustrative synthetic demo output (`examples/minimal_demo`, 18 rows, non-benchmark)*: cleans `18/18` rows (`sample_id` excluded, `-999` sentinel and `<0.05` left-censored cell preserved without imputation), yields clean `biomarker_conc` mean `3.8133` (`n_valid = 15`), passes `6/6` independent checks, and replays from `/tmp` with `mismatches: 0`. Replay requires access to the original read-only input directory (`--input-dir`).

## Scope, Limitations & Maintenance

- **In scope**: End-to-end tabular & read-only SQLite ingestion, cross-source row parity, audited non-imputing cleaning, assumption-gated descriptive/group/correlation/OLS/sensitivity analysis, same-source plots, single-source report backfill, portable replay verification, and structured contract delivery.
- **Out of scope**: Distributed clusters (Spark/Dask), unrequested Bayesian MCMC or hierarchical mixed models (extend via a short deterministic script in `/app/work/` if requested), database write administration, and raw PDF/image OCR.
- **Known limitations**: Molar ↔ mass conversion requires explicit `molecular_weight_g_mol`; primary-key conflicts are isolated rather than silently overwritten; observational associations and confounded 1:1 group/batch designs are disclosed as non-causal / inseparable.
- **License & maintenance**: MIT ([LICENSE.txt](LICENSE.txt)); report issues or updates via the public repository listed in [GITHUB_URL.txt](GITHUB_URL.txt).
