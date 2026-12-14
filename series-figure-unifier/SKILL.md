---
name: series-figure-unifier
description: >-
  Unify visual style and reuse figure assets across a series of related scientific
  figures (consistent object drawing, icons, palette, strokes, and typography),
  while preserving original scientific content, layout orientation, and exact node
  counts, and supporting incremental addition or replacement of figures under locked
  reusable configs. Use for 科研绘图、系列图素材复用、风格统一、增补或替换系列图,
  scientific figure series unification, editable SVG + PNG preview generation, and
  style-locked image-generation workflows.
---

# 科研绘图｜G01 系列图的素材与风格统一

Deliver actually generated, style-unified series figures (editable SVG + PNG preview where required), a machine-readable reusable asset-to-stage mapping and style configuration, and a contract-compliant `/app/output/result.json`.

Let `SKILL_DIR` be the directory containing this `SKILL.md` (default `/skills/weekly-skill` in Harbor). Always run scripts with `python3 -B`.

## 1. Inspect Case & Environment

```bash
python3 -B "$SKILL_DIR/scripts/inspect_case.py" \
  --case /input/case.json --work /app/work
```

Read `/app/work/case_brief.json` and `/input/task.md` to confirm:
- `case_id`, `output_contract`, required output file names/formats (SVG, PNG preview, or raster).
- Input assets (`svg`/`png`), existing figures, reference style figure, and any existing locked configs.
- Available image-generation backends (Harness native image tool or `environment/resources.yaml`) and SVG-to-PNG rasterizers.

## 2. Lock Style Rules & Asset-to-Stage Mapping

- **New series** — extract locked visual tokens from the reference figure (or explicit case style rules) and register every provided asset + stage/object mapping:
  ```bash
  python3 -B "$SKILL_DIR/scripts/asset_unifier.py" extract-style \
    --ref /input/reference_style.svg --series-id "$CASE_ID" \
    --out /app/work/style_config.json

  python3 -B "$SKILL_DIR/scripts/asset_unifier.py" register-assets \
    --style /app/work/style_config.json --spec /app/work/asset_spec.json \
    --base-dir /input --out /app/work/asset_mapping.json
  ```
- **Incremental add or replace** — inherit the confirmed configs immutably so locked palette, typography, strokes, and existing `stage_to_asset` rules never drift:
  ```bash
  python3 -B "$SKILL_DIR/scripts/asset_unifier.py" inherit-config \
    --style /input/style_config.json --mapping /input/asset_mapping.json \
    --out-style /app/work/style_config.json --out-mapping /app/work/asset_mapping.json
  ```

Schema details: [style-and-asset-schema.md](references/style-and-asset-schema.md).

## 3. Generate Assets or Figures via Image Model (When Required & Available)

If the case requires invoking an image-generation model (custom scientific object motifs, illustrated panels, or raster restyling):
1. Check Harness native image tools first, or run `image_gen_client.py discover --resources /app/environment/resources.yaml`.
2. Compile a deterministic style-locked prompt from the locked configs:
   ```bash
   python3 -B "$SKILL_DIR/scripts/image_gen_client.py" build-prompt \
     --style /app/work/style_config.json --mapping /app/work/asset_mapping.json \
     --spec /app/work/target_spec.json --mode asset_icon \
     --out /app/work/target_prompt.json
   ```
3. Call the Harness tool or `image_gen_client.py generate` with `--ref` pointing to the reference style and asset images. Record every call in `/app/work/image_gen_ledger.json` (never fabricate runs if no backend exists).
4. Register newly generated icons/panels into `asset_mapping.json` so every figure in the series reuses the exact same asset.

Protocol & visual QA gates: [image-model-protocol.md](references/image-model-protocol.md).

## 4. Render Unified Series Figures (Editable SVG + PNG Preview)

Write `/app/work/series_plan.json` (template: [series_plan.template.json](templates/series_plan.template.json)) capturing every figure's exact `orientation`, `layout` (`horizontal`, `vertical`, `grid`, `cyclic`, `branching`, `custom_coords`), `expected_node_count`, verbatim scientific labels & `preserved_elements`, edges, and exact `(asset_id, count)` assignments. Honor any case-mandated filenames in `output_svg` / `output_png`.

```bash
python3 -B "$SKILL_DIR/scripts/render_series.py" compose \
  --plan /app/work/series_plan.json \
  --style /app/work/style_config.json \
  --mapping /app/work/asset_mapping.json \
  --out /app/output --work /app/work --base-dir /input --png
```

For existing detailed SVGs whose bespoke geometry should remain intact while unifying palette, typography, strokes, and tagged assets, use `render_series.py restyle-svg --src IN.svg --dst OUT.svg --style ... --mapping ... --png OUT.png`.

Decision rules: [workflow-and-rules.md](references/workflow-and-rules.md).

## 5. Audit Consistency & Scientific Preservation

```bash
python3 -B "$SKILL_DIR/scripts/audit_series.py" \
  --plan /app/work/series_plan.json \
  --style /app/work/style_config.json \
  --mapping /app/work/asset_mapping.json \
  --out /app/output --report /app/work/audit_report.json --require-png
```

Fix every error before finalizing:
- Exact asset mapping & counts (`expected == actual` per figure)
- Exact node counts & preserved layout orientation
- Verbatim scientific labels & `preserved_elements` (zero truncation or altered values)
- Single locked `font_family`, palette compliance, zero node overlap/clipping, valid non-blank PNG previews, and passing incremental-reuse dry-run.

## 6. Finalize & Validate `/app/output/result.json`

```bash
python3 -B "$SKILL_DIR/scripts/finalize_result.py" \
  --case /input/case.json \
  --style /app/work/style_config.json \
  --mapping /app/work/asset_mapping.json \
  --manifest /app/work/render_manifest.json \
  --audit /app/work/audit_report.json \
  --out /app/output
```

If `case.json` defines extra custom `output_contract` fields, supply `--patch-result /app/work/result_patch.json` and confirm with `--validate-only`. Contract rules: [harbor-contract.md](references/harbor-contract.md).
