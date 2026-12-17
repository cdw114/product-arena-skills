# Minimal Synthetic Demo (Illustrative Only / 合成示意示例，非正式案例结果)

> **重要声明 / Notice**：本目录（`examples/minimal_demo/`）中的 19 行催化收率数据及预期示意说明**仅为说明接口与调用流程的合成示意示例，绝非官方正式评测案例或预制测试答案**。  
> All data in `examples/minimal_demo/` is a tiny **19-row synthetic catalysis yield dataset** created strictly to demonstrate the Skill's CLI interface and end-to-end audit workflow. It is **NOT** an official benchmark case or prepared test answer.

## Intentional Data Issues Seeded in `sample_experiment.csv`
1. Header mismatch with `sample_dictionary.json`: `Temp (C)` -> canonical `temperature_c`.
2. Exact duplicate row: `S06` appears twice (raw rows 5 and 6).
3. Missing value: `S10` has `yield_pct = NA`.
4. Physically impossible domain violation: `S17` has `yield_pct = 145.0` (> 100% physical upper bound).

## Minimal End-to-End Invocation (Standalone)

Run from the Skill root directory (resolve `python3` safely and always pass `-B` to avoid writing `__pycache__` into the Skill directory):

```bash
PY="$(command -v python3 || command -v python)"
S=.
D="$S/examples/minimal_demo"
W=/tmp/demo_work
O=/tmp/demo_out
mkdir -p "$W" "$O"

# Option A: One-command pipeline with declarative rules
"$PY" -B "$S/scripts/run_pipeline.py" \
  --input-dir "$D" \
  --dictionary "$D/sample_dictionary.json" \
  --rules "$D/sample_rules.json" \
  --key-cols sample_id \
  --work "$W" \
  --out "$O"

# Verify portable external-directory replay from /tmp
(cd /tmp && "$PY" -B "$O/reproduce_analysis.py" --execute)
```

Or run Stages 1–5 step-by-step:

```bash
"$PY" -B "$S/scripts/stage1_profile.py" \
  --input "$D/sample_experiment.csv" \
  --dictionary "$D/sample_dictionary.json" \
  --key-cols sample_id \
  --out-json "$W/stage1_profile.json" \
  --out-md "$W/stage1_profile.md"

"$PY" -B "$S/scripts/stage2_clean.py" \
  --input "$D/sample_experiment.csv" \
  --rules "$D/sample_rules.json" \
  --out-clean "$W/cleaned_data.csv" \
  --out-audited "$W/cleaned_data_audited.csv" \
  --out-audit "$W/stage2_cleaning_audit.json"

"$PY" -B "$S/scripts/stage3_stats.py" \
  --input "$W/cleaned_data.csv" \
  --raw-input "$D/sample_experiment.csv" \
  --cleaning-audit "$W/stage2_cleaning_audit.json" \
  --out-stats "$W/stage3_stats.json" \
  --out-ledger "$W/metrics_ledger.json"

"$PY" -B "$S/scripts/stage4_visualize.py" \
  --input "$W/cleaned_data.csv" \
  --stats "$W/stage3_stats.json" \
  --cleaning-audit "$W/stage2_cleaning_audit.json" \
  --out-dir "$O/figures" \
  --out-manifest "$W/figure_manifest.json"

"$PY" -B "$S/scripts/stage5_report_audit.py" \
  --profile "$W/stage1_profile.json" \
  --cleaning "$W/stage2_cleaning_audit.json" \
  --stats "$W/stage3_stats.json" \
  --ledger "$W/metrics_ledger.json" \
  --figures "$W/figure_manifest.json" \
  --out-dir "$O"
```

See `sample_expected_summary.md` for the illustrative output structure produced by this synthetic demo.
