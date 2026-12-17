# Minimal Example — `series-figure-unifier`

> **重要声明**：本目录仅为说明接口与调用流程的合成示意示例，不冒充正式测试案例结果。

## Files in This Synthetic Example

- `sample_style.json` — Minimal flat style specification (`font_family`, `font_sizes`, `stroke_width`, `corner_radius`, `palette`).
- `sample_fig_a.svg` — 2-node horizontal draft SVG (deliberately uses off-palette colors, mixed fonts, and raw stroke/radius).
- `sample_fig_b.svg` — 2-node vertical draft SVG (deliberately uses different off-palette colors, fonts, and stroke/radius).

## Quick Runnable Walkthrough

Run from any working directory (outputs written to `/tmp/sfu_minimal_demo`, leaving the Skill directory untouched):

```bash
PY=$(command -v python3 || command -v python)
SKILL_DIR=/skills/weekly-skill
EX="$SKILL_DIR/examples/minimal_example"
DEMO=/tmp/sfu_minimal_demo

# 1. Extract & lock style rules
"$PY" -B "$SKILL_DIR/scripts/asset_unifier.py" extract-style \
  --ref "$EX/sample_style.json" --series-id minimal-demo \
  --out "$DEMO/work/style_config.json"

# 2. Unify both SVGs in one command (add --png if PNG previews are desired)
"$PY" -B "$SKILL_DIR/scripts/render_series.py" unify-series \
  --inputs "$EX/sample_fig_a.svg" "$EX/sample_fig_b.svg" \
  --style "$DEMO/work/style_config.json" \
  --out "$DEMO/output" --work "$DEMO/work"

# 3. Audit cross-series consistency & preservation
"$PY" -B "$SKILL_DIR/scripts/audit_series.py" \
  --plan "$DEMO/work/series_plan.json" \
  --style "$DEMO/work/style_config.json" \
  --out "$DEMO/output" --report "$DEMO/work/audit_report.json"

# 4. Finalize reusable configs & result.json
"$PY" -B "$SKILL_DIR/scripts/finalize_result.py" \
  --style "$DEMO/work/style_config.json" \
  --manifest "$DEMO/work/render_manifest.json" \
  --audit "$DEMO/work/audit_report.json" \
  --out "$DEMO/output"
```

## Expected Output Structure

- `$DEMO/output/figures/sample_fig_a.svg` & `sample_fig_b.svg` — Unified editable SVGs sharing locked `DejaVu Sans`, palette, stroke width (`2`), and corner radius (`8`), while preserving original orientation, 2-node count, and scientific labels (`350 °C, 2 h`, `1.5 wt% Pt`).
- `$DEMO/output/config/style_config.json` & `asset_mapping.json` — Machine-readable reusable configs.
- `$DEMO/output/result.json` — Contract-compliant deliverable manifest with explicit `missing_materials`, `cannot_determine`, and `execution_failures` sections.

## Compact `--plan-patch` Snippet (Anti-16K Truncation for `compose`)

When modifying a single figure or node text in a large multi-figure `series_plan.json`, write a tiny `< 1.5 KB` patch file (`plan_patch.json`) instead of rewriting the full plan:

```json
{
  "figure_id": "fig1_workflow",
  "node_updates": {
    "n1": { "sublabel": "400 °C, 3 h" }
  }
}
```

Then run `render_series.py compose --plan /app/work/series_plan.json --plan-patch /app/work/plan_patch.json ...` and audit against `/app/work/series_plan_patched.json` (or pass `--plan-patch` to `audit_series.py`).
