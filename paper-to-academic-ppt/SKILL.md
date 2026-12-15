---
name: paper-to-academic-ppt
description: >-
  Convert a research paper and presentation constraints (template, starting deck,
  audience, duration, slide bounds) into an editable, evidence-mapped academic
  presentation (.pptx) with non-repetitive speaker notes, page-level source
  traceability, and rendered PDF/PNG previews. Use for 论文转学术 PPT、学术汇报、
  论文汇报幻灯片, paper-to-slides, or adapting academic decks with strict evidence grounding.
---

# Paper to Academic Presentation (`paper-to-academic-ppt`)

Turn a research paper into an **editable, template-compliant, evidence-traceable academic slide deck** under `/app/output`. Set `SKILL_DIR` to the directory containing this `SKILL.md` and pass explicit case paths.

```sh
python -B "$SKILL_DIR/scripts/run.py" prepare --case /input/case.json --work /app/work --out /app/output
python -B "$SKILL_DIR/scripts/run.py" inspect --work /app/work --overview
python -B "$SKILL_DIR/scripts/run.py" inspect --work /app/work --visuals
python -B "$SKILL_DIR/scripts/run.py" inspect --work /app/work --template
# Read key sections with --section SID / --search "terms", then write /app/work/deck_plan.json
python -B "$SKILL_DIR/scripts/run.py" build --work /app/work --out /app/output
python -B "$SKILL_DIR/scripts/run.py" check --out /app/output --case /input/case.json
```

## Workflow

1. **Intake & Grounding (`prepare` + `inspect`)**
   - Always inspect the actual extracted files (`paper_index.json`, `intake.json`, `template_profile.json`); never guess paper claims from filenames or domain labels.
   - Check `prepare` output for: `extract_status` (`refused` if PDF is encrypted/unreadable — retain refusal checkpoint rather than fabricating), `companion_documents` (supplementary PDFs or author corrections/errata indexed under `doc2:p{page}:b{block}`, `doc3:...` — always verify errata warnings before citing corrected figures/numbers), `constraints` (`audience`, `duration_minutes`, `slide_count_min/max/target`, `language`), `expected_pptx_filename`, `template_layouts`, `starting_deck_slides`, and `missing_template_fonts`.
   - Read core sections (`--section S0`, `S1`, ... or `--search "ablation"` / `--tables`) to identify the paper's true problem, gap, method mechanism, quantitative evidence, baselines, and limitations.
   - Review `--visuals` carefully: check each figure's `auto_visual_type` (`schematic_or_diagram` vs `experimental_or_quantitative_plot` vs `table_quantitative` vs `qualitative_example`) and `crop_confidence`. If an auto-cropped PNG clips labels/subpanels or an equation is an image, refine it with:
     `python -B "$SKILL_DIR/scripts/run.py" crop --work /app/work --page P --bbox x0,y0,x1,y1 --name figX_clean.png`

2. **Narrative Architecture & Plan (`work/deck_plan.json`)**
   - Follow [deck_plan_schema.md](references/deck_plan_schema.md) and [narrative_and_layout_rules.md](references/narrative_and_layout_rules.md).
   - **Rewrite structure, never dump paragraphs**: Design an assertion-evidence arc tailored to `audience`, `duration_minutes`, and `slide_count_min..max` (Cover -> Problem/Gap -> Core Method -> Key Quantitative Results -> Comparison/Ablation -> Limitations & Takeaway).
   - **One slide = one falsifiable assertion**: Avoid generic titles (`Introduction`, `Method`, `Experiments`). Keep bullets crisp (≤ 5 bullets/column, ≤ 6 across two columns; concise spoken phrases, no copied prose paragraphs).
   - **Strict Evidence Binding**: Every non-cover slide must include `evidence[]` entries with exact `anchor` (`p{page}:b{block}`, or `doc2:p{page}:b{block}` when citing indexed supplementary/erratum companion documents), short verbatim `quote` from that block, `ref_id` (`Fig. 2`, `Table 1`, `Sec. 3.2`), `evidence_type`, and explicit `attribution` (`this_work` | `prior_work` | `baseline` | `external_dataset`).
   - **Zero Hallucinated Visuals or Altered Numbers**: Only cite figures/tables present in `visual_registry`. Never present a `schematic_or_diagram` as quantitative experimental proof. Preserve exact digits, signs, units (`%` vs `pp`, `mV` vs `V`), and error bars. Clearly separate prior-work / baseline numbers from this paper's own numbers.
   - **Non-Repetitive Speaker Notes**: Populate `notes_structured` (`opening_transition`, `key_emphasis`, `conditions_and_caveats`, `qa_backup`, `time_allocation_sec`) so notes guide oral delivery instead of parroting on-screen bullets. Ensure total `time_allocation_sec` matches `duration_minutes`.
   - **Template & Edit/Adapt Fidelity**: Use layout roles matching the template (`title_slide`, `content_single`, `two_content`, `text_plus_figure`, `multi_figure`, `table_focus`). If adapting a `starting_deck_pptx`, set per-slide `action` (`keep_existing`, `update_existing`, `create_new`) with `source_slide_number` to preserve untouched slides and master styling.

3. **Build, Render & Audit (`build`)**
   - Run `run.py build --work /app/work --out /app/output` (add `--fallback-fonts` only if missing template fonts cause severe LibreOffice reflow and substitution is acceptable).
   - `build` deterministically verifies: (a) verbatim anchors & quotes, (b) zero phantom figure/table IDs, (c) schematic-vs-data discipline, (d) numeric/unit fidelity, (e) baseline attribution, (f) bullet density & anti-paragraph-dump, (g) speaker-note anti-parrot & pacing, (h) `.pptx` re-openability, native editability, zero out-of-bounds/overlap/aspect-ratio distortion, (i) real `soffice` PDF + PNG preview rendering and pixel edge-clip/blank checks, and (j) Harbor `output_contract` compliance.

4. **Inspect & Repair (`validation.json` + previews -> `check`)**
   - Read `build` summary and `/app/output/validation.json`. Fix every `evidence_errors`, `geometry_issues`, `overflow_risk_slides`, `png_warnings`, and `contract_missing` error in `deck_plan.json` and rerun `build`.
   - When previews exist (`/app/output/previews/slide_XX.png`), inspect flagged slides to catch clipped legends, tight margins, or awkward crops.
   - Run `run.py check --out /app/output --case /input/case.json`. Keep any genuinely unresolved extraction/rendering gaps explicit in `uncertainty_declared` and never fake `success` or fabricated preview files.

## Reference Guides
- Plan schema & adapt mode: [references/deck_plan_schema.md](references/deck_plan_schema.md)
- Assertion-evidence pacing & visual rules: [references/narrative_and_layout_rules.md](references/narrative_and_layout_rules.md)
- Output contract & Harbor auto-projection: [references/output_contract.md](references/output_contract.md)
- Edge cases (encrypted/scanned PDFs, formula images, missing fonts/placeholders): [references/edge_cases_and_recovery.md](references/edge_cases_and_recovery.md)
