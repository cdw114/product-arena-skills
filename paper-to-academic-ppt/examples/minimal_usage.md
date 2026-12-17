# Minimal End-to-End Usage Walkthrough (Illustrative Example)

> **Note / 说明**: This walkthrough illustrates the interface and workflow using a synthetic demo template and illustrative plan (`examples/minimal_case.json`). **仅示意接口与调用流程，不冒充正式测试案例结果** (NOT a formal benchmark result).

## Step 1: Optional Demo Template Generation (for local standalone trials)

```sh
python3 -B scripts/make_demo_template.py --out /tmp/demo_case/seminar_template.pptx --institution "Department Seminar"
```

## Step 2: Prepare Paper Index, Visual Registry, Template Profile & Auto-Draft

```sh
python3 -B scripts/run.py prepare \
  --case /input/case.json \
  --work /app/work \
  --out /app/output
```

Inspect extracted paper structure, visual types (`schematic_or_diagram` vs `experimental_or_quantitative_plot`), and template layouts:

```sh
python3 -B scripts/run.py inspect --work /app/work --overview
python3 -B scripts/run.py inspect --work /app/work --visuals
python3 -B scripts/run.py inspect --work /app/work --template
python3 -B scripts/run.py inspect --work /app/work --section S1
python3 -B scripts/run.py inspect --work /app/work --search "ablation"
```

Optional figure crop refinement if an automatic crop clips axes or subpanels:

```sh
python3 -B scripts/run.py crop \
  --work /app/work \
  --page 3 \
  --bbox 0.06,0.08,0.94,0.46 \
  --name fig2_refined.png
```

## Step 3: Refine via Compact `< 2 KB` `/app/work/plan_patch.json`

Write a compact 30–50 line `/app/work/plan_patch.json` overriding titles, slide claims, concise spoken bullets, and presenter notes (losslessly inheriting `deck_plan.draft.json`'s verified `figures[].image_path`, distilled tables, `evidence[]` anchors, and pacing without rewriting ~22 KB JSON). See `examples/minimal_deck_plan.json` for full schema structure.

## Step 4: Patch, Build Editable `.pptx`, Export PDF/PNG Previews & Audit

```sh
python3 -B scripts/run.py build \
  --work /app/work \
  --out /app/output \
  --patch /app/work/plan_patch.json
```

Review `/app/output/validation.json` and rendered PNGs under `/app/output/previews/`; fix any flagged evidence, overflow, or crop warnings in `plan_patch.json` and re-run `build --patch`.

## Step 5: Final Contract & Geometry Check

```sh
python3 -B scripts/run.py check \
  --out /app/output \
  --case /input/case.json
```

Expected illustrative output shape: see `examples/minimal_result_example.json`.
