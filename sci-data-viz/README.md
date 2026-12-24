# `sci-data-viz` — Verifiable Scientific Data Visualization Skill (v3.2.0)

A lightweight Agent Skill and CLI toolkit providing clean, orthogonal primitives to inspect tabular (`CSV`/`TSV`/`JSON`/`JSONL`/`Excel`) and `SQLite` datasets, execute explicit visualization plans, render publication-grade Matplotlib figures (`>=300 DPI` PNG + Type 42 PDF + editable SVG), verify `<= 1e-4` numerical fidelity, and validate strict JSON Schema contracts.

## Package Layout (16 Text Files)

```text
sci-data-viz/
├── SKILL.md                       # 3-step Agent workflow: probe -> bespoke viz_plan.json -> render & --verify
├── SUBMISSION.md                  # Architecture, primitive boundaries & verification summary
├── README.md                      # Quickstart & requirements
├── GITHUB_URL.txt                 # Public GitHub repository URL
├── references/
│   ├── guide.md                   # Operator reference & multi-figure / SQL JOIN viz_plan.json example
│   └── viz_specs.json             # Journal physical presets & CVD-safe palettes
├── scripts/
│   ├── run_viz_pipeline.py        # Factual metadata probe & strict plan-driven renderer
│   ├── data_io.py                 # Multi-encoding loader, censoring parser, Decimal SI units & read-only SQLite
│   ├── stats_engine.py            # Standard statistical primitives (ANOVA/Welch/Kruskal, OLS/log10-x, PCA, MK)
│   ├── pub_style.py               # Journal theme, CJK/MathTeX normalizer, FT2Font glyph/layout & CVD audit
│   ├── render_figure.py           # Multi-figure/panel Matplotlib renderer, factual captions & repro script
│   ├── verify_figure.py           # Independent <=1e-4 raw-data fidelity, DPI/PDF/SVG, CVD & layout verifier
│   └── build_result.py            # Strict RFC 8259 JSON (allow_nan=False) & recursive JSON Schema validator
└── examples/
    ├── minimal_example.md         # Runnable synthetic probe -> viz_plan.json -> render -> verify walkthrough
    ├── sample_case.json           # Minimal synthetic case contract
    └── sample_data.csv            # 24-row synthetic catalytic yield dataset
```

## Requirements & Quick Verification

- **Python `>= 3.10`** with `numpy`, `scipy`, `matplotlib`, `Pillow` (optional `openpyxl`).

```bash
python3 -B scripts/run_viz_pipeline.py probe --input-dir examples --work /tmp/demo_work
```
