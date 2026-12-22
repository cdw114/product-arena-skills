# Reviewer Verification Guide (`scientific-multistep-analysis`)

Run three local verification commands from the package root (temporary outputs stay inside system temp directories and never modify package files):

```bash
python3 -B examples/smoke_run.py
python3 -B -m unittest discover -s tests -v
python3 -B eval/run_local_checks.py
```

## Rubric Dimension Verification Map

| Evaluation Dimension | Concrete Artifacts & Executable Evidence |
|---|---|
| **Actual Effect — Completion & Correctness** | `scripts/run_analysis.py` runs all 5 stages (`ingest → clean → analyze → visualize → report`) in one command; `tests/test_clean_lineage.py` & `tests/test_stats_sensitivity.py` verify dictionary sentinels, unit-converted `<LOD` bounds, lossless derived precision, ID exclusion, `U=0`, constant-column `constant_no_variance`, HC3 OLS with categorical covariates, Holm/BH-FDR `pairwise_welch_t` / `pairwise_mann_whitney_u`, and single-row outlier direction-flip attribution. |
| **Actual Effect — Integrity & Verifiability** | `scripts/verify_replay.py` independently audits stage hashes, published-vs-stage byte parity, double-precision (`1e-9`) stdlib descriptive/group arithmetic, full `denominator_provenance.json` coverage, point-by-point `figures/<id>.data.json` alignment, exact `{{M:...}}` backfill, strict contract & `result.json` integrity, and byte-exact external-directory replay (`reproduce_analysis.py --execute`, including `result.json`, `stats_results.json`, `*.data.json`, and deterministic `.svg`). |
| **Usage Gain — Workflow, Efficiency & Boundaries** | Initial analysis emits a compact CLI `review` digest (`core_passed`, `delivery_ready`, `unresolved_fields`, `pending_expected_files`, joins, parity, stats, sensitivity) so callers patch only concrete gaps via `< 1 KB` `--patch` + `--reuse`; `eval/run_local_checks.py` & [eval/LOCAL_VALIDATION.md](eval/LOCAL_VALIDATION.md) verify local mechanisms only (explicitly separated from official Base-vs-Skill platform evaluation). |
| **Innovation Gain — Checkpoints & Recovery** | Per-stage incremental `state.json` persistence, 5-stage SHA-256 checkpoint cascade (`HHHHH`, `HHHHR`, `HHHRR`, `HHRRR`, `HRRRR`, `RRRRR`), true mid-pipeline failure recovery (including publish/verify failures, clearing stale `result.json` while preserving upstream checkpoints), row-level SQLite `compare_rows()` parity, 1:1 design-confounding detection, and single-row direction-flip attribution (`tests/test_checkpoints_contract.py`). |
| **Reliability — Invocation, Stability & Exceptions** | Concise [SKILL.md](SKILL.md) with copy-paste reuse/binding/patch templates, honest `status: "partial"` on empty tables, missing `scipy`, invalid explicit models, or unbound required contract fields (zero fake value fabrication), and strict closed-contract handling (`additionalProperties: false` with `properties` or `required_keys`). |
| **Ecosystem — Docs, Reusability & Sharing** | [README.md](README.md), [SUBMISSION.md](SUBMISSION.md), [LICENSE.txt](LICENSE.txt), [requirements.txt](requirements.txt), [assets/pipeline_spec_template.json](assets/pipeline_spec_template.json), [assets/report_template.md](assets/report_template.md), [references/analysis_guide.md](references/analysis_guide.md), [references/stats_and_cleaning_rules.md](references/stats_and_cleaning_rules.md), runnable [examples/smoke_run.py](examples/smoke_run.py), and 26 tests (two require scientific dependencies) under `tests/`. |
