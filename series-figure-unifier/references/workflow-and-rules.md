# Workflow Decision Tree & Unification Rules

## 1. Choosing the Right Execution Mode

Inspect `/app/work/case_brief.json` first and choose the mode matching the case inputs and `output_contract`:

| Case Profile | Recommended Mode | How Figures Are Produced |
|---|---|---|
| Editable SVG (+ optional PNG preview) required; assets are SVG, PNG, or schematic icons | **Mode A: Vector-First Unified SVG + Asset Library** | Extract/lock `style_config.json`, normalize all provided SVG/PNG assets into shared `<symbol>` defs via `asset_unifier.py`, compose editable SVGs with `render_series.py compose` (or restyle existing SVGs in-place via `restyle-svg`), rasterize PNG previews. |
| Case requires calling an image-generation model (for custom object motifs, illustrated panels, or raster restyling) AND an image backend or Harness image tool is available | **Mode B: Image-Model Anchored / Hybrid** | Lock `style_config.json` & `asset_mapping.json` first. Compile style-locked prompts via `image_gen_client.py build-prompt`. Generate missing icons/illustrations against the same reference image & locked style anchor. When editable SVG is also required, embed the generated text-free raster assets into unified editable SVG layouts (`<symbol>`/`<image>`) so labels, node counts, and fonts remain 100% exact; when direct raster figures are requested, visually verify orientation, node counts, asset counts, and verbatim labels before accepting. |
| Case asks to **add** a new figure or **replace** one figure in an existing series | **Mode C: Immutable Incremental Inheritance** | Run `asset_unifier.py inherit-config` on the confirmed `style_config.json` and `asset_mapping.json`. Keep all locked palette tokens, typography, stroke weights, and existing `stage_to_asset` mappings **byte-for-byte unchanged**. Extend `asset_mapping.json` only for genuinely new objects, generate the added/replaced figure under the locked rules, and audit it against the whole series. |

## 2. Four Core Scoring Rules (Never Violate)

1. **Specified Objects, Assets & Exact Counts**
   - Always reuse the exact assets provided by the case for their assigned stages/objects. Never substitute an unrelated icon or invent decorative duplicates.
   - When a node/panel specifies a count (e.g., 3 nanoparticles, 2 sensors), declare `"assets": [{"asset_id": "...", "count": 3}]` so `render_series.py` places **exact** `<use data-asset-id="..." data-instance="1..N"/>` instances and `audit_series.py` verifies `expected == actual`.
   - Legend icons MUST use `data-legend-asset` (not `data-asset-id`) so legend keys never distort node asset counts.

2. **Cross-Figure Visual Consistency**
   - Every figure in the series MUST share the exact same `style_config.json`:
     - Identical `font_family` (resolved against installed fonts so SVG and PNG preview match without tofu glyphs) and quantized size hierarchy (`title_size`, `panel_title_size`, `node_title_size`, `node_body_size`, `edge_label_size`).
     - Identical `palette` hex tokens (no unmapped stray hex colors).
     - Identical `geometry` (`node_corner_radius`, `node_stroke_width`, `arrow_stroke_width`, `arrow_head_size`, `icon_box_size`).
     - Identical asset rendering (`<symbol>` definition & color mapping) whenever the same object appears in Figure 1, Figure 2, or newly added Figure N.

3. **Preservation of Original Scientific Content, Orientation & Node Counts**
   - Copy all scientific terminology, chemical/mathematical formulas, numeric values, units, arrows/directions, and case-specified `preserved_elements` verbatim. Do NOT summarize away qualifiers, conditions, or units.
   - Preserve each figure's exact **layout orientation** (`horizontal` left-to-right, `vertical` top-to-bottom, `grid`, `cyclic`, `branching`) — never rotate a horizontal pipeline into vertical or vice versa unless the case explicitly asks for re-orientation.
   - Preserve each figure's exact **node count** (`expected_node_count == len(nodes)`). Never merge two stages or insert extra unlabeled boxes.

4. **Actual Generated Deliverables & Reusable Config**
   - Never deliver prompt text or style advice in place of generated figure files.
   - Always deliver BOTH the generated figure files (editable SVG + PNG preview where required) AND the reusable machine-readable configs (`config/style_config.json`, `config/asset_mapping.json`, plus any contract-specified config paths).
