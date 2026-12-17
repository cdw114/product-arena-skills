# Minimal Runnable Example (合成示意示例，非正式测试案例结果)

> **示例声明 / Illustrative Example Notice**：本目录仅为说明 `scientific-data-cleaning` 接口、规则结构与完整调用流程的**合成示意示例**，不代表也不冒充任何正式测试案例或平台评测结果。（This directory is a synthetic illustrative example only and is **NOT** a formal test case or official benchmark answer.）

This synthetic example demonstrates the complete pipeline of `scientific-data-cleaning` on a tiny published aggregate table transcription containing injected faults:

- **Storage/encoding faults**: Preamble title line, trailing `Note:` footer line, mojibake (`Âµg/mL`, `Â°C`).
- **Missingness & censoring taxonomy**: True zero (`0`), Not Detected (`ND`), Left-censored (`<50 ug/L` -> censoring metadata converted to `<0.05 mg/L`), declared sentinel (`-999`), and physical QC violation (`-5.2 mg/L` CRP -> nulled per `on_qc_fail: "null_and_flag"`). Zero imputation performed.
- **Unit conversions**: `Âµg/mL -> mg/L` (exact 1:1), `ug/L -> mg/L` (`×0.001`), `mg/dL -> mmol/L` via explicit Glucose MW `180.156 g/mol` (`90.078 mg/dL -> 5 mmol/L`), `K -> °C` (`310.15 K -> 37 °C`).
- **Batch-safe deduplication & conflicts**:
  - `001/B1/Control/CRP` (`12.5* Âµg/mL` vs `12500 ug/L`) unify to `12.5 mg/L` -> deduplicated as exact duplicate!
  - `001/B2/Control/CRP` (`12.5 mg/L`) has a **different batch (`B2`)** -> preserved as a distinct record!
  - `008/B1/Control/Temp` (`310.15 K` vs `37.0 Â°C`) unify to `37 °C` -> deduplicated cleanly!
  - `009/B1/Treatment/CRP` (`18.2 mg/L` vs `24.9 mg/L`) have **substantively conflicting values** on the same PK -> isolated into `conflicts.csv` (`on_conflict: "flag_and_isolate"`) without guessing!

## Invocation (Replace `$S` with Skill Directory)

One-command `auto-clean` (recommended):

```bash
python3 -B "$S/scripts/run_cleaning.py" auto-clean \
  --input-dir "$S/examples/minimal_case" \
  --out /tmp/ex_output \
  --work /tmp/ex_work
python3 -B /tmp/ex_output/reproduce_cleaning.py
```

Or granular Stage 0–4 subcommands:

```bash
python3 -B "$S/scripts/run_cleaning.py" discover \
  --input-dir "$S/examples/minimal_case" \
  --out-manifest /tmp/ex_work/case_manifest.json

python3 -B "$S/scripts/run_cleaning.py" compile-rules \
  --manifest /tmp/ex_work/case_manifest.json \
  --out /tmp/ex_work/cleaning_rules.json

python3 -B "$S/scripts/run_cleaning.py" run \
  --rules /tmp/ex_work/cleaning_rules.json \
  --out-dir /tmp/ex_output \
  --work-dir /tmp/ex_work \
  --case-json "$S/examples/minimal_case/case.json"
```

## Schematic Expected Output Summary (Illustrative Example)

- `raw_data_rows`: `13` (plus 1 preamble line & 1 footer line separated)
- `cleaned_rows`: `9` (PK-unique, BOM-free UTF-8 `cleaned_data.csv`, leading zeros `001`..`008` preserved)
- `exact_duplicate_removed`: `2` (rows for `001/B1` and `008/B1` after lossless unit unification)
- `conflict_isolated_rows`: `2` (both conflicting rows of `009/B1/Treatment/CRP` exported to `conflicts.csv`)
- `reconciliation_all_pass`: `true` (8/8 checks pass: row partition `9 + 2 + 0 + 0 + 2 == 13`, zero report drift, zero unlogged cell edits, zero unauthorized imputation)
