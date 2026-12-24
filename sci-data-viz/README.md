# `sci-data-viz` — Verifiable Scientific Data Visualization Skill (v2.1.0)

A reusable, zero-magic Agent Skill and CLI toolkit that transforms raw tabular (`CSV`/`TSV`/`JSON`/`JSONL`/`Excel`) and `SQLite` research datasets into **publication-grade, independently verifiable figures** with full computational provenance and strict JSON Schema contract compliance.

## Why This Skill Exists

Typical ad-hoc plotting scripts fail silently on messy real-world scientific datasets:
- Crashing or corrupting values on GB18030 or BOM-less UTF-16 files, `#` preamble / `备注:` footer lines, `-999` sentinel codes, `<0.05`/`<LOD` left-censored readings, or mixed units (`mg/L` + `µg/L`).
- Crashing on SQLite databases with legacy broken views, silently coercing TEXT tokens stored in numeric SQLite columns, or stopping at row-count matching instead of cell-level reconciliation.
- Choosing misleading chart types (dynamite bar+error plots hiding small-`n` outliers, 12-color rainbow wraps, linear OLS lines drawn on log-x axes, colliding dense correlation matrices, bridging time gaps).
- Emitting invalid JSON (`NaN`), failing strict nested `additionalProperties: false` contracts, or lacking isolated cross-directory reproduction.

`sci-data-viz` turns the entire chain — from raw data audit to independent post-render verification — into a deterministic 3-step closed-loop workflow.

## Package Layout

```text
sci-data-viz/
├── SKILL.md                             # Lean Agent protocol (~80 lines): 3-step loop + strict stop discipline
├── SUBMISSION.md                        # Engineering architecture & verified dual-env/ablation report
├── README.md                            # Installation, usage, verification & maintenance guide
├── GITHUB_URL.txt                       # Public GitHub repository link
├── references/
│   ├── cli_and_spec_reference.md        # CLI flags, --spec-patch, --extra-fields/files, cleaning_rules & 9 chart types
│   ├── rubric_16_and_antipatterns.md    # 16-item publication rubric & anti-pattern failure catalog
│   ├── chart_decision_matrix.json       # Rule-based chart selector & anti-pattern rejections
│   ├── journal_specs.json               # Nature/Science/Cell/IEEE/ACS/Report physical specs
│   ├── palettes.json                    # Okabe-Ito, Tol, Viridis/Cividis/RdBu_r + markers/linestyles
│   └── output_contract_guide.md         # Strict JSON Schema contracts & 3-way exception taxonomy
├── scripts/
│   ├── __init__.py
│   ├── run_viz_pipeline.py              # One-command 6-stage orchestrator + compact stdout review summary
│   ├── data_io.py                       # Encoding/preamble/footer/censoring, 50-digit Decimal SI units, SQLite audit & cell-diff
│   ├── color_audit.py                   # Pure-Python CIEDE2000 + Machado (2009) CVD + WCAG grayscale audit
│   ├── stats_engine.py                  # Assumption-checked tests (incl. exact Welch ANOVA), Holm-Bonferroni, effect sizes, linear/log10-x OLS, PCA, MK trend
│   ├── inspect_case.py                  # Step 1: Actual file/SQLite/contract/font/env profiler
│   ├── recommend_viz.py                 # Step 2: Chart recommender, anti-pattern rejector, auto unit unification & spec drafter
│   ├── analyze_and_query.py             # Step 3: Read-only SQLite, auditable cleaning, dedup & IQR outlier sensitivity, >50% missing guard
│   ├── pub_style.py                     # Journal theme, CJK/MathTeX normalization, FT2Font glyph & renderer bbox layout audit
│   ├── stdlib_svg.py                    # Zero-dependency pure-Python editable SVG fallback renderer
│   ├── caption_builder.py               # Standalone manuscript-grade bilingual (ZH/EN) captions (group stats, assumption tests, stratified fits & Simpson guard)
│   ├── render_figure.py                 # Step 4: Multi-panel renderer (per-group OLS + Simpson guard, 4-corner auto-badge, log10-x fit, lower-tri heatmap, gap shade) & portable repro script
│   ├── verify_figure.py                 # Step 5: Independent raw-data fidelity (<=1e-4), DPI/blank-canvas/PDF, CVD, glyph & layout verifier
│   ├── build_result.py                  # Step 6: Compact strict-JSON (allow_nan=False) recursive JSON Schema validator & projector
│   ├── selfcheck.py                     # Dual-environment executable self-test suite
│   ├── ablation.py                      # 5-scenario local reproducible ablation benchmark (Naive vs sci-data-viz)
│   └── package_check.py                 # Submission hygiene checker (UTF-8, size/count, zero binaries/secrets)
└── examples/
    ├── minimal_example.md               # Illustrative walkthrough
    ├── sample_case.json                 # Minimal synthetic case metadata
    ├── sample_data.csv                  # 24-row synthetic catalytic yield dataset (illustrative only)
    └── sample_spec.json                 # Illustrative 2-panel figure specification
```

## Requirements & Dual-Environment Verification

- **Python**: `>= 3.10` (tested in both full scientific stack and pure stdlib `python -B -S`).
- **Full scientific stack**: `numpy`, `scipy`, `matplotlib`, `Pillow` (optional `openpyxl` for `.xlsx`).
- **Pure stdlib fallback**: Runs cleanly with zero third-party packages (`stdlib_svg.py` vector SVG + stdlib statistical approximations tagged transparently).

## Quick Verification Commands

```bash
# 1. One-command pipeline on bundled synthetic example
python3 -B scripts/run_viz_pipeline.py --input-dir examples --out /tmp/demo_out --work /tmp/demo_work --figure-id demo_fig1

# 2. Isolated cross-directory verification (never overwrites /tmp/demo_out)
(cd /tmp && python3 -B /tmp/demo_out/reproduce_figure.py --verify --input-dir examples)

# 3. Executable self-check & local ablation (works with full stack AND python3 -B -S)
python3 -B scripts/selfcheck.py
python3 -B scripts/ablation.py

# 4. Package hygiene audit
python3 -B scripts/package_check.py .
```

## Known Limitations

- **Chinese font rendering in minimal Linux containers**: If the host OS lacks installed CJK TrueType/OpenType fonts (`Noto Sans CJK SC`, `WenQuanYi Micro Hei`), Matplotlib cannot synthesize CJK glyphs; `inspect_case.py` and `audit_figure_glyphs` explicitly detect and report missing glyphs rather than silently producing tofu boxes.
- **Specialized domain plots**: Geographical choropleths, phylogenetic trees, 3D surfaces, or molecular structures are outside the 9 built-in declarative panel types; import `pub_style.py`, `color_audit.py`, `caption_builder.py`, and `verify_figure.py` in a bespoke Matplotlib script to retain full auditability.

## Maintenance

- Version: `2.1.0` (2026)
- Hygiene gate: `python3 -B scripts/package_check.py .`
