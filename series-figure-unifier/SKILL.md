---
name: series-figure-unifier
description: >-
  Unify visual style, terminology, and reusable assets across a series of related
  scientific figures (consistent object drawing, icons, palette, strokes, corner
  radii, and typography), while preserving original scientific content, layout
  orientation, and exact node counts, and supporting incremental addition or
  replacement under locked reusable configs. Use for 科研绘图、系列图素材复用、风格统一、
  增补或替换系列图, scientific figure series unification, editable SVG + PNG preview
  generation, terminology normalization (terms.csv), and style-locked image-generation.
---

# 科研绘图｜G01 系列图的素材与风格统一

Deliver actually generated, style-unified series figures (editable SVG + PNG preview where required), machine-readable reusable style and asset-mapping configs, and a contract-compliant `/app/output/result.json`.

Let `SKILL_DIR` be the directory containing this `SKILL.md` (default `/skills/weekly-skill` in Harbor). Always run scripts with `python3 -B`.

## 1. Inspect Case & Environment

```bash
python3 -B "$SKILL_DIR/scripts/inspect_case.py" \
  --case /input/case.json --work /app/work
```

Read `/app/work/case_brief.json` (`detected_inputs`, `output_contract`, `image_gen_environment`, `svg_renderers`) and `/input/task.md` to confirm:
- `case_id`, required `output_contract` fields, and exact output filenames/paths.
- Detected `style_spec` (`style.json`), `asset_map` (`assets_map.json`), `terminology` (`terms.csv`), `figure_inputs` (`series_*.svg`), `assets` (`*.svg`/`*.png`), and any `reference_styles`.
- Whether an image-generation backend is declared in `environment/resources.yaml`.

## 2. Lock Style Rules & Asset Mapping

- **From `style.json` or reference SVG/PNG** (`--ref` accepts `.json`, `.yaml`, `.svg`, or `.png`; flat `style.json` keys `font_family`, `font_sizes`, `stroke_width`, `corner_radius`, and `palette.*` are bridged and strictly locked):
  ```bash
  python3 -B "$SKILL_DIR/scripts/asset_unifier.py" extract-style \
    --ref /input/<style.json-or-ref.svg> --series-id "$CASE_ID" \
    --out /app/work/style_config.json
  ```
- **When assets or `assets_map.json` exist** (`register-assets` natively accepts both dict-based `assets_map.json` with `file`/`required_counts` and list-based `asset_spec.json`; refuses silent placeholder fallback if any declared file is missing):
  ```bash
  python3 -B "$SKILL_DIR/scripts/asset_unifier.py" register-assets \
    --style /app/work/style_config.json \
    --spec /input/<assets_map.json> \
    --base-dir /input/<assets_dir> \
    --out /app/work/asset_mapping.json
  ```
- **Incremental add or replace** (immutably inherits confirmed configs; `--mapping` is optional if the series has no assets):
  ```bash
  python3 -B "$SKILL_DIR/scripts/asset_unifier.py" inherit-config \
    --style /input/<style_config.json> \
    [--mapping /input/<asset_mapping.json>] \
    --out-style /app/work/style_config.json \
    --out-mapping /app/work/asset_mapping.json
  ```

Schema details: [style-and-asset-schema.md](references/style-and-asset-schema.md).

## 3. Choose Execution Path & Render Unified Series

### Path A — Existing Input SVG Series (Default when `figure_inputs` are `.svg`)

Use `unify-series` to restyle all input SVGs in-place in one command: it strips/inlines legacy `<style>` CSS, enforces exact `font_family`, `font_sizes`, `stroke_width`, `corner_radius`, and strict `palette`, injects recolored `<symbol>`/`<use>` assets per `stage_to_asset` + `required_counts`, applies idempotent `terms.csv` normalization, rasterizes PNG previews, and emits both `/app/work/series_plan.json` and `/app/work/render_manifest.json`:

```bash
python3 -B "$SKILL_DIR/scripts/render_series.py" unify-series \
  --inputs /input/inputs/series/series_a.svg /input/inputs/series/series_b.svg \
  --style /app/work/style_config.json \
  [--mapping /app/work/asset_mapping.json] \
  [--terms /input/inputs/series/terms.csv] \
  --out /app/output --work /app/work --png
```

Add `--flat-out` if `task.md`/`output_contract` expects `<figure_id>.svg` directly at `/app/output/` root instead of `/app/output/figures/`. For single-file restyling, use `render_series.py restyle-svg --src IN.svg --dst OUT.svg --style ... [--mapping ...] [--terms ...] [--base-dir ...] [--png OUT.png]`.

### Path B — Plan-Based New or Custom Figure Composition

When creating brand-new figures from structured specs (no input SVG geometry to preserve), write `/app/work/series_plan.json` (template: [series_plan.template.json](templates/series_plan.template.json)) and run:

```bash
python3 -B "$SKILL_DIR/scripts/render_series.py" compose \
  --plan /app/work/series_plan.json \
  --style /app/work/style_config.json \
  [--mapping /app/work/asset_mapping.json] \
  [--terms /input/<terms.csv>] \
  --out /app/output --work /app/work --base-dir /input --png
```

### Path C — Image-Generation Model / Hybrid (When Required & Backend Available)

1. Check Harness native image tools or `image_gen_client.py discover --resources /app/environment/resources.yaml`.
2. Compile a style-locked prompt via `image_gen_client.py build-prompt`, generate with `--ref` pointing to reference style + asset images, log every call to `/app/work/image_gen_ledger.json`, and register generated icons into `asset_mapping.json` so every sibling figure reuses the exact same asset.

Protocol & visual QA gates: [image-model-protocol.md](references/image-model-protocol.md). Decision rules: [workflow-and-rules.md](references/workflow-and-rules.md).

## 4. Audit Consistency, Assets, Terminology & Scientific Preservation

```bash
python3 -B "$SKILL_DIR/scripts/audit_series.py" \
  --plan /app/work/series_plan.json \
  --style /app/work/style_config.json \
  [--mapping /app/work/asset_mapping.json] \
  [--terms /input/<terms.csv>] \
  --out /app/output --report /app/work/audit_report.json --require-png
```

Fix every error before finalizing (`passed` must be `true`, `errors == 0`):
- Exact asset counts (`required_counts` / `expected == actual`) and zero broken `<use>` symbol refs.
- Exact node counts, preserved layout orientation, and verbatim scientific labels/values.
- Zero remaining standalone non-canonical aliases from `terms.csv` (verified idempotently).
- Single locked `font_family`, zero off-palette hex leaks (including zero legacy `<style>` CSS), zero node overlap/clipping, valid non-blank PNG previews, and passing incremental-reuse dry-run.

## 5. Finalize & Validate `/app/output/result.json`

```bash
python3 -B "$SKILL_DIR/scripts/finalize_result.py" \
  --case /input/case.json \
  --style /app/work/style_config.json \
  [--mapping /app/work/asset_mapping.json] \
  --manifest /app/work/render_manifest.json \
  --audit /app/work/audit_report.json \
  [--ledger /app/work/image_gen_ledger.json] \
  --out /app/output
```

If `case.json` defines extra custom `output_contract` fields, pass `--patch-result /app/work/result_patch.json` and confirm with `--validate-only`. Contract rules: [harbor-contract.md](references/harbor-contract.md).
