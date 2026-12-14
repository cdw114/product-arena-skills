# Style Config, Asset Mapping & Series Plan Schemas

## 1. `style_config.json` (`series-style-config/v1`)

Reusable visual specification shared across every figure in the series:
- `series_id`: Canonical identifier for the figure series.
- `locked`: `true` once confirmed; incremental add/replace figures must inherit without mutating locked tokens.
- `canvas`: `default_width`, `default_height`, `vertical_width`, `vertical_height`, `margin`, `header_height`, `footer_height`, `background`, `dpi`.
- `palette`: `primary`, `secondary`, `accent`, `highlight`, `background`, `panel_fill`, `panel_stroke`, `node_fill`, `node_stroke`, `badge_fill`, `badge_text`, `text_primary`, `text_secondary`, `arrow_color`, `category_colors`, `allowed_hex_set`.
- `typography`: `font_family` (resolved against installed Latin + CJK fonts), `title_size`, `subtitle_size`, `panel_title_size`, `node_title_size`, `node_body_size`, `edge_label_size`, `badge_size`, `legend_size`, `title_weight`, `node_title_weight`, `body_weight`, `line_height`.
- `geometry`: `node_corner_radius`, `panel_corner_radius`, `node_stroke_width`, `panel_stroke_width`, `arrow_stroke_width`, `arrow_head_size`, `icon_box_size`, `icon_stroke_width`, `connector_style`.
- `rendering_rules`: `icon_style`, `preserve_asset_aspect_ratio`, `recolor_svg_assets` (`role_mapped` | `preserve`), `svg_asset_exempt_colors`, `prompt_style_anchor`.

## 2. `asset_mapping.json` (`series-asset-mapping/v1`)

Reusable registry mapping scientific objects/stages to concrete assets:
- `assets`: Dict keyed by `asset_id`. Each entry stores `symbol_id`, `semantic_role`, `description`, `source_path`, `kind` (`svg` | `raster` | `builtin_vector`), `recolor_mode`, `accent_color`, `viewBox`, `natural_width`, `natural_height`, `sha256`, `color_map`.
- `stage_to_asset`: Dict mapping canonical stage/object key -> `{"asset_id": "...", "default_count": 1, "display_label": "..."}` (or list of asset entries for multi-asset stages).
- `figure_asset_usage`: Populated automatically by `render_series.py compose`, recording exact `(node_id, stage_id, asset_id, count)` rendered in each figure.

## 3. `series_plan.json` (`series-plan/v1`)

Per-figure structural blueprint fed to `render_series.py compose` and `audit_series.py`:
- `figures`: Array of figure objects:
  - `figure_id` (string), `role` (`existing_unified` | `added` | `replaced`), `title`, `subtitle`
  - `orientation`: `"horizontal"` | `"vertical"` | `"grid"` | `"cyclic"`
  - `layout`: `"horizontal"` | `"vertical"` | `"grid"` | `"cyclic"` | `"branching"` | `"custom_coords"`
  - `expected_node_count`: integer matching `len(nodes)`
  - `output_svg`, `output_png`, `render_png` (bool), `show_legend` (bool), `columns` (for `grid`), `center_label` (for `cyclic`)
  - `preserved_elements`: List of verbatim scientific strings that `audit_series.py` verifies in the rendered SVG
  - `nodes`: Array of `{id, stage_id, badge, label, sublabel, color_role, category_index, layer, x, y, w, h, assets: [{asset_id, count}]}`
  - `edges`: Array of `{from, to, label, dashed, accent, feedback}`
  - `panels`: Array of `{label, node_ids: [...]}` (draws a unified dashed group panel framing those nodes)
  - `annotations`: Array of `{text, x, y, anchor}` for standalone formulas/footnotes
