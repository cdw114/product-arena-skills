# Harbor Runtime Contract, Output Binding & Checkpoint Protocol

## 1. Execution Environment Layout

When evaluated under Harbor / DeepSeek Harness, the Skill is installed at `/skills/weekly-skill` (or invoked from its local directory in standalone use):

- **Read-only Inputs**: `/input/case.json`, `/input/task.md` (and/or `./task.md`), raw data snapshots (`.csv`, `.tsv`, `.json`, `.jsonl`), SQLite databases (`.db`, `.sqlite`, `.sqlite3`), data dictionaries, attribution/provenance files, and `environment/resources.yaml`.
- **Working Directory**: `/app/work` — store intermediate checkpoints (`stage0_manifest.json` through `stage4_figures.json`), `cleaned_data.csv`, `cleaned_data_audited.csv`, `metrics_ledger.json`, SQL exports, and declarative specs (`rules.json`, `analysis_plan.json`, `sql_queries.json`).
- **Final Deliverables**: `/app/output` — must contain `/app/output/result.json`, `analysis_report.md`, `reproduce_analysis.py`, `stage5_audit_report.json`, final cleaned tables, and rendered figures (`PNG` + `SVG` when `matplotlib` is installed, or crisp vector `SVG` fallback) plus any exact filenames required by `case.json -> output_contract`.

## 2. Non-Negotiable Provenance & Anti-Fabrication Rules

1. **Read Actual Files, Never Assume From Labels**: Never assume column names, row counts, units, or canonical dataset variants (e.g., Fisher vs Bezdek variants, modified snapshots, subsetted tables) from filenames or prior memory. Always verify against Stage 1 profiling and SQLite `sqlite_master` / `PRAGMA table_info`.
2. **Never Mutate Raw Inputs**: Open SQLite databases strictly via URI read-only mode (`?mode=ro`) and never overwrite files under `/input`. Compute SHA-256 digests at Stage 0 and preserve row lineage (`_raw_row_idx`).
3. **Early Honest Partial Delivery**: Emit an honest `status: "partial"` draft of `/app/output/result.json` right at Stage 0, and upgrade it at Stage 5 after consistency auditing. Under tight budgets (64 requests / 900 seconds), an honest, verified partial deliverable is strictly superior to an empty or unverified output.
4. **Strict `output_contract` Binding**:
   - Bind `case_id` verbatim from `/input/case.json`.
   - Include EVERY field listed under `output_contract` (whether defined as a list, dict, `fields`, or JSON Schema `properties`/`required`).
   - Respect `additionalProperties: false` when declared.
   - Populate `status` (`completed` / `partial` / `failed`), `sources` (with SHA-256), `uncertainty`, `change_records`, and `exceptions` honestly.
   - If the case requires specific keys (e.g., `answers`, `key_metrics`, `sql_results`, `tables`), write them into `/app/work/extra_contract_fields.json` and pass `--extra-fields` to `stage5_report_audit.py`.

## 3. Checkpoint Sequence & Resumability

| Stage | Script | Primary Checkpoint | Resumes Cleanly From |
|---|---|---|---|
| Stage 0 | `stage0_discover.py` | `/app/work/stage0_manifest.json` + draft `/app/output/result.json` | `/input/` |
| Stage 1 | `stage1_profile.py` | `/app/work/stage1_profile.json` + `stage1_profile.md` | Raw files / SQLite DBs |
| Stage 2 | `stage2_clean.py` | `/app/work/cleaned_data.csv` + `stage2_cleaning_audit.json` | Raw files + `rules.json` + `sql_queries.json` |
| Stage 3 | `stage3_stats.py` | `/app/work/stage3_stats.json` + `metrics_ledger.json` | `cleaned_data.csv` + raw file + `analysis_plan.json` |
| Stage 4 | `stage4_visualize.py` | `/app/output/figures/*` + `/app/work/figure_manifest.json` | `cleaned_data.csv` + `stage3_stats.json` |
| Stage 5 | `stage5_report_audit.py` | `/app/output/analysis_report.md` + `result.json` + `stage5_audit_report.json` | Stages 0–4 checkpoints + `metrics_ledger.json` |

If any stage encounters an error or a rule revision is needed, update only the declarative config (`rules.json` / `analysis_plan.json` / `report_template.md`) and rerun from that stage forward — never restart from scratch or manually edit numbers inside final reports.
