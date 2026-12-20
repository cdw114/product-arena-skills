# Harbor Output Contract & Evidence Bundle Guide

## 1. Runtime Directory Convention

| Path | Role | Rule |
|---|---|---|
| `/skills/weekly-skill` (`$SKILL_DIR`) | Installed read-only Skill directory | Run via `"$PY" -B "$SKILL_DIR/scripts/run_stat_audit.py"`; never write temporary files into `$SKILL_DIR`. |
| `/input/*` | Read-only case inputs (`case.json`, `task.md`, `material.json`, CSV/TSV/JSON, SQLite `.db`/`.sqlite`, dictionaries) | Never mutate `/input/*`; SQLite opens strictly read-only (`?mode=ro` + `PRAGMA query_only = ON`). |
| `/app/work` | Intermediate workspace | Store `intake_manifest.json`, `auto_suite_plan.json`, `plan_patch.json`, `contract_values.json`, `verification_report.json`. |
| `/app/output` | Final deliverable bundle | Must contain valid RFC-8259 `result.json` (with `case_id` + all `output_contract` fields), `analysis_evidence.json`, `report.md`, `cleaned_data.csv`, `evidence/raw_snapshot.csv`, `audit/row_quality_audit.csv`, `run.log`, and figures. |

---

## 2. Dual-Track Evidence & Contract Architecture (`v3.1`)

To prevent accidental data loss under strict `additionalProperties: false` contracts and eliminate guessed placeholder blobs:

1. **`/app/output/analysis_evidence.json` (Canonical Untouched Evidence Store)**
   - Always preserves the complete, unpruned statistical evidence object: `sources` (with SHA-256), `descriptive_and_cleaning_summary`, `analysis_results` / `inferential_results`, `familywise_multiplicity`, `derived_columns`, `secondary_datasets`, `correlation_matrix`, `seven_scenario_coverage`, `uncertainty` (split into `missing_materials`, `cannot_determine`, `execution_failures`), `change_records`, `artifacts`, and `reproducibility`.
2. **`/app/output/result.json` (Contract-Compliant Deliverable)**
   - Automatically maps **only unambiguous** canonical and statistical contract keys (`primary_result`, `editable_source`, `export_artifact`, `content_map`, `compliance_checks`, `exceptions`, `p_value` / `primary_p_value`, `hedges_g`, `cohens_d`, `cliffs_delta`, `omega_squared`, `epsilon_squared`, `cramers_v`, `effect_size`, `mean_difference`, `mean_difference_ci` / `confidence_interval`, `statistic`, `df`, `r_squared`, `adjusted_r_squared`, `method`, `n_rows`, `cleaned_rows`, `duplicate_rows`, `interpretation`, etc.) after checking JSON Schema `type` and `enum`.
   - Any arbitrary or task-specific `output_contract` key is **never** stuffed with a guessed wrapper dictionary; instead it is listed transparently in `pending_contract_keys` (`contract_fill_status: "pending_finalize"`).
   - If `output_contract` sets `additionalProperties: false` or `allowed_top_level_keys`, `result.json` is strictly pruned to the permitted top-level keys while `analysis_evidence.json`, `cleaning_audit.json`, and `stats_summary.json` preserve full auditability on disk.

---

## 3. Completing Custom Contract Fields with `finalize`

When `auto-suite` or `run` reports non-empty `pending_contract_keys`:

1. Read the required keys and their schema types/descriptions from `/input/case.json`, and extract the exact computed numbers from `/app/output/analysis_evidence.json` or `/app/output/stats_summary.json`.
2. Write a compact JSON mapping `/app/work/contract_values.json` (see `templates/contract_values_template.json`):
   ```json
   {
     "primary_hypothesis_verdict": "Welch's ANOVA across 3 groups yielded F(2, 110.4) = 135.08, p = 1.12e-30 (<0.0001), omega^2 = 0.601 (95% CI [0.512, 0.684]); Games-Howell post-hoc confirmed all 3 pairwise differences (p_adj < 0.001). Observational cultivar separation does not imply causal mechanism.",
     "top_feature_r_squared": 0.744921
   }
   ```
3. Validate and commit atomically without re-running statistical bootstrap loops:
   ```bash
   python3 -B "$SKILL_DIR/scripts/run_stat_audit.py" finalize \
     --out /app/output \
     --values /app/work/contract_values.json \
     --case-json /input/case.json
   ```
   `finalize` keeps `analysis_evidence.json` byte-for-byte immutable, rejects contradictory overrides of verified statistical scalars or tampered artifact hashes, validates the candidate output against JSON Schema types/enums/`minItems`/`items`/`additionalProperties` before atomically replacing `result.json` and persisting `/app/output/contract_values.json`, and updates `run.log` + `verification_report.json` (`reproduce_analysis.py` automatically replays `finalize` whenever `/app/output/contract_values.json` is present, reproducing statistical summaries, contract fields, and verification pass status consistently).

---

## 4. Pre-Delivery Verification Checklist (`verify`)

- [ ] `result.json` is strict RFC-8259 JSON (zero `NaN` / `Infinity` tokens).
- [ ] `case_id` matches `/input/case.json`.
- [ ] `pending_contract_keys` is empty (`[]`), and every `output_contract` field satisfies its declared JSON Schema `type`, `enum`, and `minItems`.
- [ ] `additionalProperties: false` top-level key pruning is respected when declared.
- [ ] All 7 mandatory scenarios (`missing_values`, `outliers`, `duplicate_records`, `statistical_assumptions`, `chart_selection`, `code_execution`, `database_fields`) are checked and documented.
- [ ] Every file in `artifacts` and `expected_files` exists on disk, is non-empty, and matches its recorded SHA-256.
- [ ] `report.md` passes the Zero-Drift Gate (raw row count and every primary test `p_value` match `result.json` / `stats_summary.json` verbatim).
