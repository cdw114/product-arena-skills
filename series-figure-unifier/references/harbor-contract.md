# Harbor Execution & Output Contract Reference

## 1. Standard Container Paths

| Item | Default Path |
|---|---|
| Mounted Skill directory (`SKILL_DIR`) | `/skills/weekly-skill` (or directory containing `SKILL.md`) |
| Case input JSON | `/input/case.json` |
| Case instructions | `/input/task.md` |
| Environment resource manifest | `/app/environment/resources.yaml` (fallback: `/environment/resources.yaml` or `/input/environment/resources.yaml`) |
| Working scratch directory | `/app/work` |
| Final deliverables directory | `/app/output` |
| Mandatory result metadata | `/app/output/result.json` |

Always pass `-B` (`python3 -B`) when invoking scripts so Python does not write `__pycache__` files into the Skill directory.

## 2. Budget Discipline (Official DeepSeek Harness)

Budget: **64 model requests, 900 seconds, <= 16,384 tokens per response**.
Keep turn count lean (~6–12 tool calls per case):
1. Turn 1: Run `inspect_case.py` and read `/app/work/case_brief.json` + `/input/task.md`.
2. Turn 2: Run `asset_unifier.py` (`extract-style` + `register-assets`, or `inherit-config` for incremental add/replace).
3. Turn 3–5: (If image model needed & available) compile prompts and invoke image model / Harness tool, inspect generated outputs. Write `/app/work/series_plan.json`.
4. Turn 6: Run `render_series.py compose --png` (or `restyle-svg` for in-place SVG unification).
5. Turn 7: Run `audit_series.py --require-png` (if PNGs required). Fix any flagged count/label/style/overlap errors immediately and re-render.
6. Turn 8: Run `finalize_result.py` and verify `valid=True` with `--validate-only`.

## 3. `output_contract` Compliance & Truthfulness

- `inspect_case.py` scans `/input/case.json`, `/input/material.json`, and all nested subdirectories including `/input/artifacts/*`.
- `finalize_result.py` inspects `case.json["output_contract"]` (list, descriptor, or JSON-schema formats) and automatically maps standard field aliases (`figures`, `unified_figures`, `svg_files`, `png_files`, `style_config_path`, `asset_mapping_path`, `asset_to_stage_mapping`, `reusable_config`, `editable_source`, `export_artifact`, `content_map`, `compliance_checks`, `exceptions`, `primary_result`, `change_records`, `result`, `evidence`, `uncertainty`, `summary`). When `additionalProperties: false` is explicitly declared, `finalize_result.py` trims undeclared top-level keys and strictly rejects extra keys during `--validate-only`.
- If a test case declares custom field names not covered by aliases, write a small `/app/work/result_patch.json` containing those exact keys and pass `--patch-result /app/work/result_patch.json` to `finalize_result.py`.
- If the case requires specific output filenames (e.g. `/app/output/fig1.svg` instead of `figures/fig1.svg`), set `"output_svg"` and `"output_png"` in `series_plan.json` to those exact relative paths before running `render_series.py`.
- Never fabricate check results, image-generation calls, or scientific data. `finalize_result.py` explicitly separates runtime limitations into `missing_materials`, `cannot_determine`, and `execution_failures` (as well as `limitation_details` and backwards-compatible `limitations`).
