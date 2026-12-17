# `sci-data-viz` — Verifiable Scientific Data Visualization Skill

A reusable, zero-magic Agent Skill and CLI toolkit that transforms raw tabular (`CSV`/`TSV`/`JSON`/`JSONL`/`Excel`) and `SQLite` research datasets into **publication-grade, independently verifiable figures** with full computational provenance.

## Why This Skill Exists

Typical ad-hoc plotting scripts fail silently on real scientific datasets:
- Choosing misleading chart types (pie charts for unordered comparisons, dynamite bar+error plots hiding skewness/outliers, dual y-axes, connecting lines across missing temporal gaps).
- Omitting units, sample sizes (`n`), error-bar definitions (`SD` vs `SEM` vs `95% CI` vs `IQR`), statistical assumption checks, or multiplicity adjustments (`Holm-Bonferroni`).
- Using rainbow/default palettes that collapse in grayscale print or for color-vision-deficient (CVD) readers.
- Exporting low-DPI PNGs with clipped labels, Type 3 bitmap PDF fonts, or CJK tofu boxes (`□□□`).
- Leaving no audit trail proving plotted values match the underlying source file or SQLite query.

`sci-data-viz` turns the entire chain — from raw data inspection to independent post-render verification — into a deterministic, auditable 6-step workflow.

## Package Layout

```text
sci-data-viz/
├── SKILL.md                             # Lean Agent protocol (~118 lines): 1-cmd baseline + <1.2 KB --spec-patch
├── SUBMISSION.md                        # Challenge submission summary (好任务/好作品/好效果)
├── README.md                            # Architecture, installation, usage & maintenance guide
├── GITHUB_URL.txt                       # Public GitHub repository link
├── references/
│   ├── cli_and_spec_reference.md        # Detailed 6-step CLI flags, --spec-patch, cleaning_rules & 9 chart types
│   ├── rubric_16_and_antipatterns.md    # Reusable 16-item publication rubric & anti-pattern failure catalog
│   ├── chart_decision_matrix.json       # Rule-based chart selector & anti-pattern rejections
│   ├── journal_specs.json               # Nature/Science/Cell/IEEE/ACS/Report physical specs
│   ├── palettes.json                    # Okabe-Ito, Tol, Viridis/Cividis/RdBu_r + markers/linestyles
│   └── output_contract_guide.md         # Dynamic Harbor/Wenyon output_contract & 3-way exception taxonomy
├── scripts/
│   ├── __init__.py
│   ├── run_viz_pipeline.py              # One-command end-to-end 6-stage orchestrator (Quick Start)
│   ├── data_io.py                       # Encoding-safe tabular + multi-sheet Excel + read-only SQLite loader & cleaner
│   ├── color_audit.py                   # Pure-Python CIEDE2000 + Machado (2009) CVD + WCAG grayscale audit
│   ├── stats_engine.py                  # Assumption-checked tests, Holm-Bonferroni, OLS, VIF/corr, PCA, MK trend
│   ├── inspect_case.py                  # Step 1: Actual file/SQLite/contract/font/env profiler
│   ├── recommend_viz.py                 # Step 2: Chart recommender, anti-pattern rejector & spec drafter
│   ├── analyze_and_query.py             # Step 3: SQLite runner, non-silent cleaner, sensitivity & stats bundle
│   ├── pub_style.py                     # Journal theme, CJK glyph coverage check, renderer bbox overlap check
│   ├── stdlib_svg.py                    # Zero-dependency pure-Python editable SVG fallback renderer
│   ├── caption_builder.py               # Standalone bilingual (ZH/EN) scientific figure caption builder
│   ├── render_figure.py                 # Step 4: Multi-panel renderer, manifest, caption & standalone plot_*.py emitter
│   ├── verify_figure.py                 # Step 5: Independent raw-data fidelity, DPI/mm/font & CVD verifier
│   ├── build_result.py                  # Step 6: Dynamic output_contract result.json assembler
│   └── package_check.py                 # Submission hygiene checker (UTF-8, size/count, zero binaries/secrets)
└── examples/
    ├── minimal_example.md               # Step-by-step illustrative walkthrough
    ├── sample_case.json                 # Minimal synthetic case metadata
    ├── sample_data.csv                  # 24-row synthetic catalytic yield dataset (illustrative only)
    └── sample_spec.json                 # Illustrative 2-panel figure specification
```

## Requirements & Graceful Fallbacks

- **Python**: `>= 3.10` (tested on Python 3.12 and Python 3.14).
- **Recommended full stack (`scientific-python`)**: `numpy`, `scipy`, `matplotlib`, `Pillow` (plus optional `pandas`/`openpyxl` for `.xlsx`).
  - Install example: `pip install numpy scipy matplotlib pillow` (or run ephemerally with `uv run --with numpy --with scipy --with matplotlib --with pillow python3 ...`).
- **Zero-dependency fallback**: Every script runs cleanly on pure Python stdlib (`sqlite3`, `csv`, `json`, `math`, `struct`). When `matplotlib` is absent, `render_figure.py` gracefully falls back to `stdlib_svg.py` (editable vector SVG) and explicitly records the fallback in `warnings` and `uncertainty`. When `scipy` is absent, `stats_engine.py` uses documented stdlib statistical approximations tagged with `"backend": "stdlib_approx"`.

## Quick Verification with the Bundled Synthetic Example

One-command full pipeline:

```bash
python3 scripts/run_viz_pipeline.py --input-dir examples --out /tmp/demo_out --work /tmp/demo_work --figure-id demo_fig1
```

Or run each of the 6 modular stages individually:

```bash
python3 scripts/inspect_case.py --input-dir examples --out /tmp/demo_work/case_profile.json
python3 scripts/recommend_viz.py --profile /tmp/demo_work/case_profile.json --figure-id demo_fig1 --out /tmp/demo_work/viz_plan.json --spec-out /tmp/demo_work/figure_spec.json
python3 scripts/analyze_and_query.py --data examples/sample_data.csv --group-col Catalyst --x-col "Temperature (C)" --y-col "Yield (%)" --cleaned-csv /tmp/demo_out/cleaned_data.csv --out /tmp/demo_work/analysis_bundle.json
python3 scripts/render_figure.py --spec examples/sample_spec.json --out-dir /tmp/demo_out
python3 scripts/verify_figure.py --manifest /tmp/demo_out/demo_fig1_manifest.json --work-dir /tmp/demo_work --out /tmp/demo_out/verification_report.json
python3 scripts/build_result.py --profile /tmp/demo_work/case_profile.json --viz-plan /tmp/demo_work/viz_plan.json --analysis /tmp/demo_work/analysis_bundle.json --manifest /tmp/demo_out/demo_fig1_manifest.json --verification /tmp/demo_out/verification_report.json --mode final --out /tmp/demo_out/result.json
```

## Reuse & Customization

- **Importable modules**: Researchers and downstream Agents can import `pub_style.configure_matplotlib`, `color_audit.audit_palette`, `stats_engine.compare_groups`, `caption_builder.build_caption`, and `verify_figure.verify_manifest` directly in custom Matplotlib scripts.
- **Adding new journal presets**: Append a preset entry to `references/journal_specs.json` with `width_mm`, `default_height_mm`, `dpi`, `min_font_pt`, `axis_spine_pt`, and `font_embedding`.
- **Adding custom palettes**: Append hex palettes to `references/palettes.json` and audit them with `python3 scripts/color_audit.py --colors #... #...`.

## Known Limitations

- **Chinese font rendering in minimal Linux containers**: If the host OS lacks installed CJK TrueType/OpenType fonts (e.g., `Noto Sans CJK SC`, `WenQuanYi Micro Hei`), Matplotlib cannot invent Chinese glyphs. `inspect_case.py` and `pub_style.audit_figure_glyphs` explicitly detect and report missing glyphs rather than silently producing tofu boxes (`□□□`).
- **Complex non-standard layouts**: Domain-specific plots such as geographical choropleths, phylogenetic trees, 3D surfaces, or molecular structures are outside the 9 built-in declarative panel types; use the custom Matplotlib escape hatch documented in `SKILL.md` while keeping `pub_style.py` and `verify_figure.py`.
- **Excel multi-sheet workbooks**: Supported via `openpyxl` (when installed) AND a zero-dependency pure-Python `zipfile`+XML fallback (`data_io.py`); select any sheet via `--table <sheet_name>`.

## Maintenance & License

- Version: `1.0.0` (2026)
- Package validation: `python3 scripts/package_check.py .`
