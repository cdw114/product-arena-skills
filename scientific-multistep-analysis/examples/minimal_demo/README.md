# Minimal Synthetic Demo (Illustrative Only)

> **Notice**: All data in `examples/minimal_demo/` is a tiny **19-row synthetic catalysis yield dataset** created strictly to demonstrate the Skill's CLI interface and end-to-end audit workflow. It is **NOT** an official benchmark case or prepared test answer.

## Intentional Data Issues Seeded in `sample_experiment.csv`
1. Header mismatch with `sample_dictionary.json`: `Temp (C)` -> canonical `temperature_c`.
2. Exact duplicate row: `S06` appears twice (raw rows 5 and 6).
3. Missing value: `S10` has `yield_pct = NA`.
4. Physically impossible domain violation: `S17` has `yield_pct = 145.0` (> 100% physical upper bound).

## Minimal End-to-End Invocation (Standalone)

Run from the Skill root directory (use `python3 -B` to avoid writing `__pycache__` into the Skill directory):

```bash
S=.
D="$S/examples/minimal_demo"
W=/tmp/demo_work
O=/tmp/demo_out
mkdir -p "$W" "$O"

python3 -B "$S/scripts/stage1_profile.py" \
  --input "$D/sample_experiment.csv" \
  --dictionary "$D/sample_dictionary.json" \
  --key-cols sample_id \
  --out-json "$W/stage1_profile.json" \
  --out-md "$W/stage1_profile.md"

python3 -B "$S/scripts/stage2_clean.py" \
  --input "$D/sample_experiment.csv" \
  --rules "$D/sample_rules.json" \
  --out-clean "$W/cleaned_data.csv" \
  --out-audited "$W/cleaned_data_audited.csv" \
  --out-audit "$W/stage2_cleaning_audit.json"

python3 -B "$S/scripts/stage3_stats.py" \
  --input "$W/cleaned_data.csv" \
  --raw-input "$D/sample_experiment.csv" \
  --cleaning-audit "$W/stage2_cleaning_audit.json" \
  --out-stats "$W/stage3_stats.json" \
  --out-ledger "$W/metrics_ledger.json"

python3 -B "$S/scripts/stage4_visualize.py" \
  --input "$W/cleaned_data.csv" \
  --stats "$W/stage3_stats.json" \
  --out-dir "$O/figures" \
  --out-manifest "$W/figure_manifest.json"

python3 -B "$S/scripts/stage5_report_audit.py" \
  --profile "$W/stage1_profile.json" \
  --cleaning "$W/stage2_cleaning_audit.json" \
  --stats "$W/stage3_stats.json" \
  --ledger "$W/metrics_ledger.json" \
  --figures "$W/figure_manifest.json" \
  --out-dir "$O"
```

See `sample_expected_summary.md` for the illustrative output structure produced by this demo.
