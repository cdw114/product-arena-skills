# series-figure-unifier

Reusable Skill for **科研绘图｜G01 系列图的素材与风格统一** (`challenge-c6011c12`).

## Purpose

Guides an AI agent (and provides pure-stdlib Python automation) to:
1. Reuse case-supplied SVG/PNG assets (or image-model-generated scientific icons/illustrations) consistently across a multi-figure scientific series with exact per-node/per-figure counts.
2. Unify visual style across the entire series (locked color palette, CJK+Latin safe font stack & size hierarchy, stroke weights, corner radii, arrowhead markers, and icon rendering).
3. Preserve each figure's original scientific content, layout orientation (`horizontal`, `vertical`, `grid`, `cyclic`, `branching`, `custom_coords`), and exact node counts.
4. Emit reusable machine-readable configs (`config/style_config.json`, `config/asset_mapping.json`) that can be immutably inherited when adding or replacing figures in the series.
5. Produce actual editable SVGs, PNG previews (via auto-discovered rasterizers), an automated consistency audit report, and a contract-validated `/app/output/result.json`.

## Package Layout

- `SKILL.md` — Concise runtime entry point with YAML frontmatter.
- `SUBMISSION.md` — Mandatory submission overview (`好任务`, `好作品`, `好效果`).
- `references/` — Operational guides (`workflow-and-rules.md`, `image-model-protocol.md`, `style-and-asset-schema.md`, `harbor-contract.md`).
- `templates/` — Starter JSON templates (`style_config.template.json`, `asset_mapping.template.json`, `series_plan.template.json`).
- `scripts/` — Zero-external-dependency Python 3 modules:
  - `common.py` — Tolerant JSON/YAML parser, SVG/PNG inspection, color & WCAG contrast math, font detection, CJK+Latin text wrapping.
  - `inspect_case.py` — Case intake, input file inventory, image-gen & rasterizer environment discovery, `output_contract` parser.
  - `image_gen_client.py` — Backend discovery, deterministic style-locked prompt compiler, multi-protocol image-generation client (OpenAI `/images/generations` & `/images/edits`, multimodal `/chat/completions`, Gemini REST, local CLI) with truthful provenance ledger.
  - `asset_unifier.py` — Reference style extraction, SVG `<symbol>` normalization & palette remapping, raster data-URI `<symbol>` wrapping, and immutable config inheritance.
  - `render_series.py` — Multi-layout editable SVG composer, in-place SVG restyler, and multi-backend SVG-to-PNG preview rasterizer (`rsvg-convert` -> `cairosvg` -> `resvg` -> `inkscape` -> ImageMagick -> `pycairo` fallback).
  - `audit_series.py` — Quantitative consistency auditor (asset counts, node counts, orientation, verbatim scientific text, palette/font/stroke unity, anti-overlap/clipping, PNG validity, incremental reuse dry-run).
  - `finalize_result.py` — `output_contract` projection, `/app/output/result.json` writer, and strict read-only validator.
  - `package_check.py` — Preflight validator verifying Harbor text-only file rules, size/count limits, secret hygiene, and Python/JSON syntax.

## Requirements & Compatibility

- Core workflow runs on **Python 3.10+ standard library only** (no third-party packages required for inspection, style/asset unification, editable SVG composition, HTTP image-model calls, auditing, or result contract validation).
- PNG preview rasterization automatically uses whichever backend is present in the runtime environment (`rsvg-convert`, `cairosvg`, `resvg`, `inkscape`, `magick`/`convert`, or `pycairo` + `Pillow`).
- Optional Pillow enables raster dominant-palette extraction and pixel-level non-blank/background checks.
