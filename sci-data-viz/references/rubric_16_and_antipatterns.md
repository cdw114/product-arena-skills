# Reusable 16-Item Scientific Data Visualization Rubric & Anti-Pattern Catalog

A standalone, reusable quality checklist aligned with publication standards and the 5-dimension / 16-criterion scientific visualization rubric.

## Part A — 16-Item Publication & Reproducibility Self-Audit Rubric

| # | Dimension | Criterion | Objective Pass Condition in `sci-data-viz` |
|---:|---|---|---|
| 1 | Actual Effect | Task completion | Real figures (PNG/PDF/SVG), standalone caption (`*_caption.md`), reproduction script (`reproduce_figure.py` + `plot_*.py`), and `result.json` exist on disk — never prose advice only. |
| 2 | Actual Effect | Numerical & visual accuracy | `verify_figure.py` independently reloads raw CSV/SQLite + SHA-256 and recomputes every plotted mean/median/IQR/r/rho/OLS/PCA statistic with `max_numerical_relative_error <= 1e-4` (target `0.0`). |
| 3 | Actual Effect | Element completeness | Axes have labels + explicit units (or logged `unit_absent_in_source`), exact per-group `n`, explicit error-bar definition (`mean ± 95% CI` / `IQR`), Holm-adjusted significance, zero-centered diverging colorbar range, panel letters (`A/B/C/D`), ≥300 DPI. |
| 4 | Actual Effect | Independent verifiability | Running `python3 -B /app/output/reproduce_figure.py` from **any working directory** regenerates matching figures and manifest without hidden manual steps (`seed=42`). |
| 5 | Usage Gain | Quality gain vs baseline | Replaces dynamite bars, overplotted scatters, rainbow colormaps, and unverified stats with assumption-checked, CVD-safe multi-panel composites. |
| 6 | Usage Gain | Efficiency gain | 1-command `run_viz_pipeline.py` delivers verified baseline in 1 step; compact `< 1.2 KB` `--spec-patch` refines any panel/rule in 1 step without 16K token truncation. |
| 7 | Usage Gain | Verifiable gain evidence | `viz_plan.json` logs both recommended chart rationale and explicit rejected anti-patterns; `verification_report.json` logs quantitative DPI/CVD/error metrics. |
| 8 | Innovation Gain | New deterministic capability | Automated raw-data-to-manifest reconciliation, Machado (2009) CIEDE2000 CVD + grayscale audit with 2×2 contact sheet, and text-driven CJK/MathTeX glyph verification. |
| 9 | Innovation Gain | Methodological improvement | Log-axis-aware `cividis` hexbin for `n > 500`, PCA loading collision repulsion, adaptive narrow-column title wrapping, and 1-shot height reflow on layout grazing. |
| 10 | Innovation Gain | Clear value boundaries | Explicit scope vs non-goals (does not invent experimental designs or fabricate missing measurements); bespoke Matplotlib escape hatch documented. |
| 11 | Reliable Experience | Ease of invocation | Lean `SKILL.md` (~120 lines) with 1-command Quick Start + explicit Step 2 checklist + `< 1.2 KB` `--spec-patch` workflow. |
| 12 | Reliable Experience | Cross-format & scale stability | Verified on CSV/TSV/JSON/JSONL/multi-sheet `.xlsx`/SQLite, Chinese UTF-8-BOM/GB18030 headers, `n = 3` to `n = 1030+`, and pure-stdlib fallback without Matplotlib. |
| 13 | Reliable Experience | 3-way exception handling | Explicitly separates `missing_materials`, `cannot_determine`, and `execution_failures` (plus `exceptions=[]` when clean); soft warnings never downgrade clean `status`. |
| 14 | Ecosystem Value | Documentation completeness | `SKILL.md`, `README.md`, `SUBMISSION.md`, `references/` (6 reusable specs/guides), and clearly labeled illustrative `examples/`. |
| 15 | Ecosystem Value | Reusable assets | Pure JSON decision matrix (`chart_decision_matrix.json`), journal mm specs (`journal_specs.json`), CVD-audited palettes (`palettes.json`), and this 16-item rubric. |
| 16 | Ecosystem Value | Practical transferability | Modular scripts (`pub_style.py`, `color_audit.py`, `verify_figure.py`) can be imported directly into arbitrary third-party scientific plotting pipelines. |

---

## Part B — Common Scientific Visualization Anti-Patterns & Failure Case Catalog

| Anti-Pattern / Failure Mode | Why It Misleads or Breaks Publication | How `sci-data-viz` Prevents & Documents It |
|---|---|---|
| **Dynamite plot** (bar + unlabeled error bar for continuous groups) | Hides skewness, bimodality, outliers, and sample size `n`; ambiguous whether error bar is SD, SEM, or 95% CI. | Rejected in `viz_plan.json`; replaced by `group_comparison` (IQR box + all jittered observations + assumption-matched `mean ± 95% CI` or `median + IQR` + per-group `n`). |
| **Pie chart / 3D chart** for multi-category comparison | Human perception judges angles/areas far less accurately than aligned position along a common scale. | Rejected in `chart_decision_matrix.json`; replaced by sorted horizontal `ranked_dot` / `lollipop` with strict zero baseline. |
| **Truncated bar baseline** (non-zero origin on length encoding) | Visually exaggerates small relative differences by distorting bar length ratios. | `bar_zero` / `ranked_dot` / `distribution` enforce `zero_baseline_enforced: true` and audit it in manifest. |
| **Rainbow / `jet` colormap** | Non-monotonic luminance creates false visual boundaries and collapses completely in grayscale/CVD. | Hard-blocked by `verify_figure.py`; continuous density uses `cividis`/`viridis` and correlation uses zero-centered `RdBu_r`/`PuOr` (`[-1, 1]`). |
| **Overplotted scatter (`n > 500`)** | Solid markers saturate into an opaque blob, hiding true data density and modal structure. | Automatically switches to `cividis` hexbin (`xscale`/`yscale` log-aware) + OLS 95% confidence band. |
| **Unchecked parametric tests & unadjusted multiple testing** | Inflates false positives on skewed/heteroscedastic groups. | Runs Shapiro-Wilk/Jarque-Bera + Brown-Forsythe Levene first, routes parametric vs non-parametric test, and applies Holm-Bonferroni correction. |
| **High-cardinality `hue` (`> 7` categories)** | Color palette wraps or becomes indistinguishable under Deuteranopia/Protanopia/grayscale. | Auto-excluded from `hue` (or preserved safely via Top-6+`Other` / monochrome position encoding in `group_comparison` when explicitly requested). |
| **Silently bridging missing time-series gaps** | Implies smooth continuity over unmeasured intervals. | Inserts `NaN` line breaks whenever interval `> 1.8x` median step and discloses gap count. |
| **Tofu boxes (`□□□`), `Type 3` bitmap PDF fonts, or blank exports** | Fails journal pre-flight and renders symbols (`CO₂`, `M⊙`, `mA·cm⁻²`, CJK) unreadable. | Text-driven CJK font promotion, MathTeX symbol fallback, `pdf.fonttype=42`, `FT2Font` glyph audit, and `blank_canvas_detected` pixel guard. |
| **Silent data mutation or fabricated SQL rows** | Silently dropping duplicates/outliers or masking SQL errors corrupts reproducibility. | Read-only SQLite URI (`mode=ro`), structured `sql_log`, explicit opt-in `cleaning_rules`, raw-vs-dedup sensitivity table, and `change_log`. |
