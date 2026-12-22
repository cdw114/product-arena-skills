# Pipeline Configuration, Checkpoint Reuse & Contract Guide

## 1. CLI Reference (`scripts/run_analysis.py run`)

```bash
python3 -B scripts/run_analysis.py run \
  --case /input/case.json \
  --work /app/work/run1 \
  --out /app/output \
  [--spec /app/work/spec.json] \
  [--patch /app/work/patch.json] \
  [--reuse /app/work/prev_run] \
  [--extra-fields /app/work/extra.json] \
  [--binding /app/work/binding.json] \
  [--template /app/work/custom_report.md]
```

## 2. Compact `< 1 KB` `--patch` Schema

Any subset of keys in [assets/pipeline_spec_template.json](../assets/pipeline_spec_template.json) can be passed via `--patch` (deep-merged onto discovered defaults):
- `primary_input`: Relative filename (e.g. `"cohort.csv"`) or `"archive.sqlite::measurements"` when multiple tables exist.
- `ingest.drop_unmatched`: `false` (default `LEFT JOIN`) or `true` (`INNER JOIN`, logging dropped rows in `exclusion_ledger.json`).
- `sql_queries`: `[{"id": "batch_summary", "database": "lab.sqlite", "sql": "SELECT batch, COUNT(*) AS n FROM measurements GROUP BY batch"}]` (strictly read-only `SELECT`/`WITH`).
- `clean`:
  - `sentinels`: Global numeric missing codes (e.g. `[-999, 9999]`; `0` is blocked by the zero-unit sentinel guard unless `allow_zero_as_sentinel: true`).
  - `rename_columns`: `{"old_col": "new_col"}`.
  - `columns.<name>`: `{"type": "id"|"number"|"string", "source_unit": "...", "target_unit": "...", "scale_mode": "point"|"width", "sentinels": [...], "molecular_weight_g_mol": null, "max_decimals": null}`.
  - `unit_conversions.<col>`: `{"from_unit": "mV", "to_unit": "V", "factor": 0.001, "offset": 0}`.
  - `derived_columns`: `[{"name": "w_c_ratio", "op": "ratio"|"diff"|"sum"|"product", "left": "water", "right": "cement"}]`.
  - `duplicate_policy`: `{"action": "keep_flag"|"drop_exact"|"collapse", "primary_key": [...], "isolate_conflicts": true}`.
- `analysis`:
  - `target_columns`: Priority list of outcome variables.
  - `group_comparisons`: `[{"group_col": "arm", "value_col": "response"}]` (aliases `group`/`value` also accepted; pass `[]` to disable automatic group comparisons).
  - `regressions`: `[{"target": "strength", "features": ["cement", "water", "age_days", "curing_regime"]}]` (categorical features are automatically reference-coded alphabetically; reference levels are logged in `categorical_reference_levels`).
- `visual`: `{"disable_matplotlib": false, "title_prefix": "...", "titles": {"fig_id": "Custom Title"}}` (where `fig_id` matches `figure_manifest.json` `figures[*].id`).
- `report`: `{"title": "...", "note": "...", "missing_materials": [...], "cannot_determine": [...], "extra_files": {"notes/brief.md": "# Brief\n..."}}` (`extra_files` supports `{{M:...}}` backfill and replays byte-for-byte; reserved pipeline files such as `reproduce_analysis.py`, `result.json`, and `analysis_report.md` are managed automatically and skipped with a warning if listed).

### Comparing estimates on a common cohort

Set `analysis.regressions` to `[{"target":"response","features":["dose","age"],"adjust_for":"arm"}]` to fit both the specified model and a second model with categorical arm indicators. Leave arm out of the base features. Both use the same complete cases. Group-centered r subtracts the corresponding group means from each variable. This describes within-group association without controlling for other covariates. Use the model terms for covariate-adjusted estimates.

Simple named formulas and outcomes may be recognized from task text. An automatic exploratory group comparison is labeled as such. Use explicit features for designs with multiple possible outcomes or groups. Set `analysis.questions` to a mapping such as `{"Q1":["/regressions/0/r2","/regressions/1/r2"],"Q2":["/within_groups/0/within_r"]}`. Each path points into `stats_results.json`. A missing or null result keeps the run partial. Check the evidence against the actual question before delivery. For nested result contracts, the built-in checker covers required keys, types, enumerations, bounds, closed objects and array lengths. Check any additional schema keywords separately.

## 3. 5-Stage Content-Addressed Checkpoint Reuse & Failure Recovery (`--reuse`)

Each stage (`ingest → clean → analyze → visualize → report`) stamps a SHA-256 signature over upstream digest, stage settings, code snapshot, environment versions, and raw input hashes, and persists `state.json` immediately after every stage. If a stage fails mid-run, `state.json` records `"status": "failed"`, any stale `result.json` is cleared, and already-completed upstream stages remain reusable on the fixed retry:

| Modification / Recovery Scenario | Stage Actions (`ingest/clean/analyze/visualize/report`) | Recomputed Stages |
|---|---|---:|
| No change (identical rerun) | `HHHHH` | 0 / 5 |
| Edit `report.title` / `report.note` / `--template` | `HHHHR` | 1 / 5 |
| Edit `visual` settings (`title_prefix` / `titles`) | `HHHRR` | 2 / 5 |
| Edit `analysis` targets / regressions | `HHRRR` | 3 / 5 |
| Edit `clean` sentinels / units / dedup | `HRRRR` | 4 / 5 |
| Stage 2 (`clean`) fails on bad config → fix → `--reuse` failed work dir | `HRRRR` (Stage 1 preserved) | 4 / 5 |
| Raw input file bytes changed | `RRRRR` | 5 / 5 |

## 4. Flexible `output_contract` Delivery & Bespoke Scripts

- `result.json` is built automatically from verified provenance only (never fabricating placeholder numbers, booleans, or strings for unbound required fields; missing required fields are listed in `unresolved_fields` and set `delivery_ready: false` / `status: "partial"`). Closed contracts (`additionalProperties: false`) are enforced uniformly across both `properties` and `required_keys`.
- Pass `--extra-fields /app/work/extra.json` to add or overwrite editable top-level root keys (`answers`, `uncertainty`, `summary`, etc.; provide a complete `answers` object when replacing `answers`; protected machine-computed keys `primary_result`, `statistics`, `cleaning_summary`, `change_records`, `changes`, `exclusion_ledger`, `sensitivity`, `figures`, `tables`, `artifacts`, `provenance`, and `compliance_checks` cannot be overridden), or `--binding /app/work/binding.json` (`{"template": {"field": {"$ref": "/key_metrics/clean::cleaned_rows"}}}`) for a complete RFC 6901 JSON Pointer template. Always pass `--spec "$WORK/run1/effective_spec.json"` alongside `--reuse "$WORK/run1"` so previous patch settings are carried forward.
- Extra standalone deliverables required by `expected_files` should be generated via `report.extra_files` (for byte-exact replay) or a deterministic script in `/app/work/`; `verify_replay.py --other-out` verifies all expected files exist in `/app/output/` and discloses any unreplayed external files honestly.
