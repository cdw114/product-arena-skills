# Minimal End-to-End Usage Walkthrough (Illustrative Example)

> **Note**: This walkthrough illustrates the interface and workflow using a synthetic demo template and illustrative plan (`examples/minimal_case.json`). It is **not** a formal benchmark result.

## Step 1: Optional Demo Template Generation (for local standalone trials)

```sh
python -B scripts/make_demo_template.py --out /tmp/demo_case/seminar_template.pptx --institution "Department Seminar"
```

## Step 2: Prepare Paper Index, Visual Registry & Template Profile

```sh
python -B scripts/run.py prepare \
  --case /input/case.json \
  --work /app/work \
  --out /app/output
```

Inspect extracted paper structure, visual types (`schematic_or_diagram` vs `experimental_or_quantitative_plot`), and template layouts:

```sh
python -B scripts/run.py inspect --work /app/work --overview
python -B scripts/run.py inspect --work /app/work --visuals
python -B scripts/run.py inspect --work /app/work --template
python -B scripts/run.py inspect --work /app/work --section S1
python -B scripts/run.py inspect --work /app/work --search "ablation"
```

Optional figure crop refinement if an automatic crop clips axes or subpanels:

```sh
python -B scripts/run.py crop \
  --work /app/work \
  --page 3 \
  --bbox 0.06,0.08,0.94,0.46 \
  --name fig2_refined.png
```

## Step 3: Write `/app/work/deck_plan.json`

Use `/app/work/deck_plan.template.json` and `examples/minimal_deck_plan.json` as the blueprint, ensuring every content slide carries:
- Assertion title (not generic `"Method"` / `"Experiments"`)
- Concise spoken bullets (≤ 5 per column)
- Verbatim `evidence[]` entries (`anchor`, `quote`, `ref_id`, `attribution`, `evidence_type`)
- Structured non-repetitive `notes_structured` matching target duration

## Step 4: Build Editable `.pptx`, Render Previews & Audit

```sh
python -B scripts/run.py build \
  --work /app/work \
  --out /app/output
```

Review `/app/output/validation.json` and rendered PNGs under `/app/output/previews/`; fix any flagged evidence, overflow, or crop warnings and re-run `build`.

## Step 5: Final Contract & Geometry Check

```sh
python -B scripts/run.py check \
  --out /app/output \
  --case /input/case.json
```

Expected illustrative output shape: see `examples/minimal_result_example.json`.
