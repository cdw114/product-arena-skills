# Local Synthetic Ablation, Checkpoint & Failure-Recovery Benchmark

> **Scope & Honesty Notice**: All measurements below are executed locally on synthetic fixtures via `python3 -B eval/run_local_checks.py`. They verify internal mechanics only and do **not** represent or substitute for official platform evaluation on hidden cases.

## 1. Six-Condition Local Ablation Results

| Condition | Executed Outcome | Scientific / Engineering Risk Verified |
|---|---|---|
| **1. Naive `DictReader` + `float()`** | Preamble line corrupts header; after manual skip, `-999` sentinel shifts `biomarker_conc` mean to **`-58.8625`** (clean mean **`3.8133`**); computes meaningless `sample_id` mean = `9.5`; automated verification gate **`not_executed_under_gate`** | Unchecked parsing, sentinel contamination, and ID averaging distort downstream conclusions |
| **2. Row-Count Parity vs Row-Level `compare_rows()`** | `row_count_match = true` (`4 == 4`), yet `compare_rows()` aligns `Petal_Width (cm)` ↔ `petal_width`, flags `exact_multiset_match = false`, and pinpoints differing rows **`[2, 3]`** | Row-count checks alone miss variant or transcription drift between CSV snapshots and SQLite mirrors |
| **3. Outlier Direction-Flip Row Locator** | With 1 extreme outlier, `mean(B) - mean(A) = +59.3625`; excluding IQR outlier flips difference to **`-2.1214`** (`direction_flipped_detected = true`, `verdict = direction_reversed`, single-row driver `driving_outlier_raw_rows = [16]`) | Tests each flagged outlier individually and locates the exact raw record reversing the conclusion direction without silently deleting data |
| **4. Edge Guards (`U = 0`, Empty IQR, Messy Headers)** | Pandas unnamed index `,id,...` and trailing comma normalized; `id` & `unnamed_1` excluded from stats; `n < 6` routes to Mann-Whitney `U = 0` (`rank_biserial_r = -1.0`); constant `flat_col` handled with `primary_test = "constant_no_variance"` and `iqr_degenerate = true`; **`6/6`** gates pass | Prevents `NaN` failures, spurious IQR flags, and ID contamination on edge tables |
| **5. Full 5-Stage Checkpointed Skill** | Clean `biomarker_conc` mean **`3.8133`**, `sample_id` excluded, `0` unauthorized imputations, **`6/6`** pure-stdlib double-precision (`1e-9`) gates pass, and `HHHHH` rerun matches cold core outputs, `result.json`, `figures/*.data.json`, and deterministic `.svg` files byte-for-byte | Confirms end-to-end arithmetic reproducibility, same-source figures, and zero-drift backfill |
| **6. Mid-Pipeline Failure Recovery (`--reuse`)** | Bad `duplicate_policy.primary_key` fails Stage 2 (`clean`): `state.json` records `status = "failed"`, `failed_phase = "clean"`, preserves Stage 1 (`ingest`), and blocks stale `result.json`; fixed retry with `--reuse` executes **`HRRRR`** and matches a fresh cold run byte-for-byte (`diffs: []`) | Demonstrates real mid-pipeline checkpoint preservation and deterministic failure recovery |

## 2. Five-Stage Content-Addressed Checkpoint Cascade (`--reuse`)

Measured locally on `examples/minimal_demo` (`18` rows, cold + 5 incremental edits + Stage-2 recovery):

| Scenario | Stage Actions (`ingest/clean/analyze/visualize/report`) | Stages Recomputed | Measured Time (ms) | Parity |
|---|---|---:|---:|---|
| Cold run | `RRRRR` | 5 / 5 | `990.7` | Baseline (`6/6`) |
| Unchanged rerun | `HHHHH` | 0 / 5 | `370.8` (`2.7×` faster) | Byte-exact (`0` diffs incl. `result.json`, `.data.json` & `.svg`) |
| Report-only edit (`report.note`) | `HHHHR` | 1 / 5 | `413.3` (`2.4×` faster) | Verified `6/6` |
| Chart title edit (`visual.title_prefix`) | `HHHRR` | 2 / 5 | `1003.4` | Verified `6/6` |
| Analysis target edit | `HHRRR` | 3 / 5 | `1038.9` | Verified `6/6` |
| Cleaning dedup policy edit | `HRRRR` | 4 / 5 | `1025.3` | Verified `6/6` |
| Stage-2 failure → fix → `--reuse` failed work dir | `HRRRR` | 4 / 5 (Stage 1 reused) | Verified | Byte-exact vs cold (`0` diffs) |

## Reproduce Locally

```bash
python3 -B eval/run_local_checks.py
python3 -B -m unittest discover -s tests -v
python3 -B examples/smoke_run.py
```
