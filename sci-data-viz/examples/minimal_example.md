# Minimal Runnable Example (Illustrative Only)

Synthetic catalytic dataset (`sample_data.csv`, 24 rows) and metadata (`sample_case.json`).

```bash
# 1. Probe input directory (inspects schemas, distributions & contracts; renders zero default plots)
python3 -B scripts/run_viz_pipeline.py probe \
  --input-dir examples \
  --work /tmp/demo_work

# 2. Author an explicit viz_plan.json & render verified 300 DPI PNG/PDF/SVG + result.json
cat << 'EOF' > /tmp/demo_work/viz_plan.json
{
  "research_questions": ["Compare catalytic yield across ligands and test within-ligand temperature slopes"],
  "figures": [
    {
      "figure_id": "demo_fig1",
      "title": "Ligand Selection Governs Catalytic Yield Across Reaction Temperatures (N = 24)",
      "journal_preset": "nature_double",
      "panels": [
        {"panel_id": "A", "chart_type": "group_comparison", "x": "ligand", "y": "yield_pct"},
        {"panel_id": "B", "chart_type": "scatter_regression", "x": "temp_c", "y": "yield_pct", "hue": "ligand", "fit_mode": "by_group"}
      ]
    }
  ]
}
EOF

python3 -B scripts/run_viz_pipeline.py render \
  --input-dir examples \
  --work /tmp/demo_work \
  --out /tmp/demo_out \
  --plan /tmp/demo_work/viz_plan.json

# 3. Isolated cross-directory reproduction check
(cd /tmp && python3 -B /tmp/demo_out/reproduce_figure.py --verify --input-dir examples)
```
