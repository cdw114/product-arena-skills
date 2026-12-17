# Minimal End-to-End Invocation Example (仅示意示例 · Illustrative Only)

> **示意示例声明 / Illustrative Example Notice**: 本目录中的全部输入数据（`examples/sample_data.csv`，24 行合成数据）与示意输出**仅用于说明 CLI 接口、目录约定与复核流程，绝非正式平台评测案例或预先生成的正式答案**。  
> All input data (`examples/sample_data.csv`, 24 synthetic rows) and outputs shown below are **illustrative examples only** to demonstrate the CLI interface, artifacts, and verification workflow. They are **not** formal platform benchmark cases or pre-computed answers.

## 1. Input Files

- Case contract: `examples/sample_case.json` (`case_id: "synthetic-demo-catalysis-001"`)
- Synthetic data table: `examples/sample_data.csv` (24 rows × 5 columns: `Sample_ID`, `Catalyst`, `Temperature (C)`, `Yield (%)`, `Selectivity (%)`)
- Figure specification: `examples/sample_spec.json` (2-panel Nature double-column figure: Panel A grouped comparison with Holm-Bonferroni significance; Panel B scatter + OLS fit + 95% confidence band by catalyst)

## 2. Exact CLI Invocation

Run from the `sci-data-viz/` root directory (1-command baseline + optional `< 1.2 KB` `--spec-patch`):

```bash
# Recommended 1-command pipeline (with optional compact --spec-patch refinement)
python3 -B scripts/run_viz_pipeline.py \
  --input-dir examples \
  --out /tmp/demo_out \
  --work /tmp/demo_work \
  --figure-id demo_fig1 \
  --spec-patch '{"title":"Illustrative Catalyst Yield (Patched Demo)"}'

# Independent cross-directory reproduction test (works from ANY working directory)
cd /tmp && python3 -B /tmp/demo_out/reproduce_figure.py --out-dir /tmp/demo_replay
```

Or run the 6 modular stages individually:

```bash
# Step 1: Inspect input files, units, anomalies, contract, and environment
python3 scripts/inspect_case.py \
  --input-dir examples \
  --out /tmp/demo_work/case_profile.json

# Step 2: Recommend chart types, reject anti-patterns, and draft figure spec
python3 scripts/recommend_viz.py \
  --profile /tmp/demo_work/case_profile.json \
  --x Catalyst --y "Yield (%)" --hue Catalyst \
  --journal nature_double --figure-id demo_fig1 \
  --out /tmp/demo_work/viz_plan.json \
  --spec-out /tmp/demo_work/figure_spec_auto.json

# Step 3: Execute auditable cleaning & assumption-checked statistical bundle
python3 scripts/analyze_and_query.py \
  --data examples/sample_data.csv \
  --group-col Catalyst --x-col "Temperature (C)" --y-col "Yield (%)" \
  --cleaned-csv /tmp/demo_out/cleaned_data.csv \
  --out /tmp/demo_work/analysis_bundle.json

# Step 4: Render publication-grade PNG/PDF/SVG + manifest + caption + standalone plot script
python3 scripts/render_figure.py \
  --spec examples/sample_spec.json \
  --out-dir /tmp/demo_out

# Step 5: Independently verify data-to-figure fidelity, CVD/grayscale safety & export specs
python3 scripts/verify_figure.py \
  --manifest /tmp/demo_out/demo_fig1_manifest.json \
  --work-dir /tmp/demo_work \
  --out /tmp/demo_out/verification_report.json

# Step 6: Build contract-compliant result.json
python3 scripts/build_result.py \
  --profile /tmp/demo_work/case_profile.json \
  --viz-plan /tmp/demo_work/viz_plan.json \
  --analysis /tmp/demo_work/analysis_bundle.json \
  --manifest /tmp/demo_out/demo_fig1_manifest.json \
  --verification /tmp/demo_out/verification_report.json \
  --mode final \
  --out /tmp/demo_out/result.json
```

## 3. Illustrative Outputs Produced (Example Schema)

Under `/tmp/demo_out/`:
- `demo_fig1.png` (`2161 × 969 px`, `300.0 DPI`, `183.0 × 82.0 mm`), `demo_fig1.pdf` (TrueType embedded, zero Type 3 fonts), `demo_fig1.svg` (editable vector text)
- `demo_fig1_manifest.json`: records input SHA-256, `N_raw = 24`, `N_clean = 24`, per-group descriptives (`Cat-A`, `Cat-B`, `Cat-C`, `n=8` each), normality/Levene assumption checks, Holm-adjusted pairwise p-values, OLS slope/intercept/`R^2`, palette CVD/grayscale $\Delta E_{00}$ & $\Delta L^*$, font glyph audit, and renderer text-overlap audit
- `demo_fig1_caption.md`: standalone scientific caption ready for manuscript insertion
- `plot_demo_fig1.py`: deterministic standalone Python reproduction script (`seed=42`)
- `verification_report.json`: illustrative summary excerpt:

```json
{
  "figure_id": "demo_fig1",
  "overall_status": "pass",
  "summary": {
    "total_checks": 10,
    "passed": 10,
    "warnings": 0,
    "failed": 0,
    "max_numerical_relative_error": 0.0
  }
}
```

- `result.json`: top-level contract-compliant JSON linking all figures, statistics, chart recommendations + rejected anti-patterns, provenance, verification results, uncertainty, and `change_log`.
