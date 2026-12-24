---
name: scientific-data-cleaning
description: Auditable, Brain-First scientific tabular data cleaning, reconciliation, and visual quality-reporting Skill (CSV/TSV/JSON/JSONL/XLSX/XLS/read-only SQLite). Enforces read-only physical probing first, explicit workorder- and dictionary-grounded rule authoring (zero blind guessing), 10-class missing/censored/sentinel separation without unauthorized imputation, 50-digit case-sensitive SI Decimal unit conversion with affine interval-width safety, fuzzy primary-key & order-invariant priority/completeness deduplication, CSV/SQLite mirror checks, 300-DPI PNG + vector SVG visual quality diagnostics, SQL field catalog generation, 8-gate independent arithmetic verification, and portable replay.
---

# Scientific Data Cleaning & Quality Reconciliation (`scientific-data-cleaning`)

Every cleaned cell must trace to a verified raw source, an explicit rule from `/input/` (`task.md`, data dictionary, QC rules, workorder), and an independently recomputed disk report. **Scripts never guess primary keys, table merges, units, sentinels, or report prose.**

- **Hard turn-budget & black-box discipline (target <= 15 tool calls)**: Always use `$INPUT_DIR`, `$WORK_DIR`, `$OUTPUT_DIR`, `$SKILL_DIR` env vars directly. **Never** open or read `$S/scripts/*.py` by any method (`cat`/`grep`/`sed`, `read_text_file`, or `python open()`) and **never** manually `mv`/`rm`/edit files inside `$OUTPUT_DIR`.
- **Verified built-in primitives**: `io_probe.py` + `cleaner.py` automatically strip `#`/`*` preamble/footer lines, repair UTF-8/Latin-1 mojibake (`Âµ`→`μ`, `Â°`→`°`, `Â±`→`±`) across data and `unit_column` cells, and `units.py` natively converts SI prefixes (`mg/L`, `ug/L`, `µg/L`, `μg/L`, `ng/L`, `pg/mL`, `mmol/L`, `mg/dL`, `pmol/L`) and affine temperatures (`K`, `°C`, `degC`, `°F`, `degF`) at 50-digit `Decimal` precision.

---

## Step 1 — Read-Only Physical Probe & Full Workorder / Dictionary Review

Inspect all files, encodings (`UTF-8`, `UTF-16 LE/BE`, `GB18030`, `Shift-JIS`, `Big5`, `CP1252`), mojibake, preamble/footer rows, XLSX sheets, SQLite tables/`typeof()`, and `output_contract`, while generating an unreviewed starter draft `$WORK/plan.json` (`/app/output` remains untouched):

```bash
INP="${INPUT_DIR:-/input}"
WORK="${WORK_DIR:-/app/work}"
OUT="${OUTPUT_DIR:-/app/output}"
S="${SKILL_DIR:-/skills/weekly-skill}"
[ -f "$S/scripts/io_probe.py" ] || S="$(pwd)"
mkdir -p "$WORK" "$OUT"
python3 -B "$S/scripts/io_probe.py" inspect "$INP" \
  --out "$WORK/intake.json" --draft "$WORK/plan.json"
```

Immediately read `/input/case.json`, `/input/task.md`, and **every** dictionary / QC / workorder document under `/input/` (JSON, YAML, Markdown, CSV, or TXT) in full so not a single numbered rule or edge constraint is missed.
*(If a raw table genuinely requires multi-row header flattening or wide↔long pivoting prior to ingestion, write a small deterministic preprocessor in `$WORK/` outputting `$WORK/staged_input/` alongside copies of `/input` rule docs, and pass `--input-dir "$WORK/staged_input"` without touching `$INP`.)*

---

## Step 2 — Author Explicit, Workorder-Grounded `$WORK/plan.json`

Edit `$WORK/plan.json` (remove `"_draft_requires_review": true`) to encode **every** rule from the case materials (full reference: [references/cleaning_guide.md](references/cleaning_guide.md); templates: [examples/plan_template.json](examples/plan_template.json), [examples/data_dictionary_template.json](examples/data_dictionary_template.json)):

1. **Provenance & Granularity Lock**:
   - Set exact `case_id`, `output_filename` (matching `output_contract` if specified), `rule_sources` (relative paths of `/input/` rule files), and non-empty `basis` (`>= 8` chars citing the workorder/dictionary).
   - Keep `guardrails: {"data_granularity": "published_aggregate_table", "allow_imputation": false}` when imputation is forbidden (`allow_imputation` defaults to `false`; `iqr_screening` defaults to `false` and is set `true` only when the workorder explicitly asks for distribution-based IQR outlier screening).
2. **Exact Source Classification (`sources`, `stack`, `mirrors`)**:
   - Put **only** the true data table(s)/shard(s) in `stack`. **Exclude** auxiliary codebook/lookup CSVs from `stack`. When CSV and SQLite mirror the same table, put **only one** in `stack` and declare `mirrors: [{"left": "...", "right": "...", "fields": [...]}]` (include `resolve_mismatch` only when documenting a real discrepancy). Use `drop_columns` only for verified synthetic row-index columns (e.g. `unnamed_1`).
3. **Field / Metric Rules, Units & Composite Splits**:
   - For each column (`columns.<col>`): set `type` (`id` | `number` | `integer` | `date` | `datetime` | `string`), `meaning`, `basis` (exact rule ID/clause), `aliases`, `sentinels` (zero `0` is protected against sentinel deletion unless `allow_zero_as_sentinel: true`), `min` / `max`, `on_qc_fail` (`flag_only` | `null_and_flag` | `quarantine`), `case_transform` (`"upper"` | `"lower"` on `id` or `string`), `collapse_whitespace`, `strip_footnote_markers`, `decimal_mark`, `date_format` (optional `str` or `list[str]`; ISO `YYYY-MM-DD` and unambiguous `YYYY/MM/DD` / `YYYY.MM.DD` normalize to `YYYY-MM-DD` automatically when `date_format` is omitted!), `max_decimals`.
   - **Built-in 10-Class Semantics (no extra config needed)**: `""`/`NA`/`N/A`/`NULL`/`None`/`NaN`/`-`/`--` → `""` (`missing_explicit`); `ND`/`N.D.`/`not detected` → `""` (`not_detected`, unless column has `allowed_values` containing `"ND"`, e.g. state code `"ND"`!); censored inequalities `<40`/`<=0.5`/`>100` → threshold converted to `target_unit` with `<`/`>` preserved directly in cleaned CSV (e.g. `"<0.04"`), while strictly excluded from quantitative `mean`/`median`/`sd`; `0`/`0.0` → preserved as `"0"` (`true_zero`); declared `sentinels` → `""` (`sentinel_numeric`).
   - **Units & Affine Width Safety**: Set `target_unit` + `unit_column` or `source_unit` (+ `molecular_weight_g_mol` when molar↔mass conversion is authorized; when MW is missing, omit `molecular_weight_g_mol` and `on_unit_error: "flag_and_preserve"` automatically preserves raw value+unit, sets `status="partial"`, and populates `uncertainty`!). Companion `unit_column` auto-syncs to canonical `target_unit` on converted rows. Set `scale_mode: "width"` on standalone SD/uncertainty/`ΔT` columns so affine units (`K`/`°F` → `°C`) scale by `|slope|` only. Do **not** set `allowed_values` on a raw `unit_column` before conversion. For long tables, set `long_schema: {"metric_column": "...", "value_column": "...", "unit_column": "..."}` and per-metric rules in `metrics`.
   - **Composite Splits**: `composite_splits` supports `"mean_plus_minus_sd"` (`[mean_col, sd_col]`, auto-applying affine width safety to `± sd`), `"median_iqr"` (`[med_col, q1_col, q3_col]`), and `"range_interval"` (`[low_col, high_col]` for `[a, b]` / `a–b`).
4. **Fuzzy Primary Key & Order-Invariant Deduplication (`deduplication`)**:
   - When a true PK exists: `"mode": "collapse"`, `"primary_key": [...]`, `"normalize_key": true` (matches case/whitespace/Unicode variants cleanly; blank/missing/sentinel PKs are auto-quarantined while valid codes like `"ND"` are preserved if in `allowed_values` or non-missing ID).
   - Set **`"keep_policy"`** strictly per workorder:
     - Workorder specifies priority column (e.g. `final > draft`): `{"strategy": "priority", "column": "revision", "order": ["final", "draft"], "then": "most_complete"}`;
     - Workorder specifies keeping most complete row: `"most_complete"`;
     - Workorder specifies timestamp order: `{"strategy": "latest", "column": "updated_at"}` (or `"earliest"`);
     - No winner rule given: `"conflict_isolate"` with `"on_conflict": "flag_and_isolate"` (isolates unresolved conflicts to `conflicts.csv`) or `"keep_all_flagged"`.
   - On keyless replicate tables: `"mode": "retain", "primary_key": []`.
5. **Visual Quality Dashboard & Case-Specific Report (`report_options`)**:
   - Set `"language": "zh"` when `task.md` is Chinese (`"en"` when English), a domain-specific `"title"`, `"executive_findings"` (3–6 concrete bullets summarizing discovered storage/encoding faults, unit/censoring actions, and PK adjudications), and `"downstream_notes"` (statistical assumption & chart guardrails tailored to this dataset).
   - Keep `"visual_audit": {"enabled": true}` (renders 300-DPI CJK-ready `charts/quality_overview.png` + `.svg`); if `task.md` requests a domain plot, configure `"domain_plot": {"chart_type": "group_bar"|"trend_line"|"scatter", "x": "...", "y": "...", "title": "...", "filename_stem": "...", "rationale": "..."}` (outputs 300-DPI `charts/<filename_stem>.png` + `.svg`, plotting retained valid + QC-flagged points and excluding censored/ND rows).
   - **Only** when `output_contract.expected_files` explicitly requires an extra Markdown file, define `"extra_files": {"<filename>": "..."}` using verified `{{M:...}}` tokens (`raw_data_rows`, `cleaned_rows`, `exact_duplicate_removed`, `superseded_duplicate_removed`, `duplicate_removed_total`, `conflict_isolated_rows`, `quarantined_rows`, `unit_conversions_total`, `col::<c>::<mean|median|sd|min|max|valid_point_count|non_null_count|censored_count>`, `metric::<m>::<mean|median|valid_point_count>`). Do **not** add unrequested `extra_files`.

---

## Step 3 — Execute Pipeline, Audit Report, Verify `/tmp` Replay & Finish Cleanly

```bash
python3 -B "$S/scripts/pipeline.py" run \
  --plan "$WORK/plan.json" \
  --input-dir "$INP" --case "$INP/case.json" \
  --work "$WORK/run1" --out "$OUT"
```

1. **Audit deliverables**: Check stdout JSON (`passed: true`, `checks: "8/8"`, `delivery_ready`, `unresolved_fields`, `pending_expected_files`, `review`) and read `$OUT/quality_report.md` + `$OUT/result.json`. (`bind.py` auto-materializes nested `output_contract` paths alongside the root cleaned CSV; `visual_qc.py` auto-configures verified CJK fonts and Gate 8 verifies PNG/SVG integrity, so do **not** run manual PIL/SVG/font-probing scripts or move files in `$OUT`.)
2. **Resolve any remaining contract or rule gap in 1 `--reuse` pass** (only if `delivery_ready` is `false` or an audit finding needs adjustment):
   - Supply custom top-level or nested keys in `unresolved_fields` via `--extra-fields "$WORK/extra.json"` (or `--binding "$WORK/binding.json"`), re-running into `--work "$WORK/run2" --reuse "$WORK/run1"`.
3. **Portable cross-directory replay & immediate completion**:
   ```bash
   (cd /tmp && python3 -B "$OUT/reproduce_cleaning.py" --execute)
   ```
   **HARD STOP RULE**: Immediately once `reproduce_cleaning.py --execute` prints `"passed": true`, `"checks": "8/8"`, and `"mismatches": 0`, **emit your final text answer on the very next turn with ZERO further tool calls** (summarize reconciliation counts, remediated faults, honest limitations, and output paths in the language of `task.md`).

**Out of scope**: unauthorized imputation, population hypothesis testing/modeling, decorative figure retouching, database IAM, and manuscript writing.
