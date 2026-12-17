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

Turn a research paper into an **editable, template-compliant, evidence-traceable academic slide deck** under `/app/output`. Set `SKILL_DIR` to the directory containing this `SKILL.md` (Linux default `python3 -B`; portable fallback `PY=$(command -v python3 || command -v python)`).

## 3-Step Golden Path (Anti-16K-Truncation Workflow)

```sh
PY=$(command -v python3 || command -v python)

# 1. Index paper (+ companion SI/errata, material.json, slide-workorder.json), crop figures, inspect template,
#    AND auto-draft /app/work/deck_plan.draft.json
"$PY" -B "$SKILL_DIR/scripts/run.py" prepare --case /input/case.json --work /app/work --out /app/output

# 2. Inspect overview/visuals/key sections, then write a COMPACT (<2 KB, 30–50 lines) /app/work/plan_patch.json
#    rewriting slide titles/claims/bullets into crisp academic assertions (NEVER rewrite the full ~22 KB JSON!)
"$PY" -B "$SKILL_DIR/scripts/run.py" inspect --work /app/work --overview
"$PY" -B "$SKILL_DIR/scripts/run.py" inspect --work /app/work --visuals
# Optional: --section S2 | --tables | --template | --search "ablation" | manual `crop` | standalone `patch-plan`

# 3. Merge plan_patch.json onto deck_plan.draft.json (losslessly preserving real image_path, tables, pX:bY anchors
#    & time pacing), audit, build editable .pptx, export presentation.pdf + PNG previews, and verify Harbor contract
"$PY" -B "$SKILL_DIR/scripts/run.py" build --work /app/work --out /app/output --patch /app/work/plan_patch.json
"$PY" -B "$SKILL_DIR/scripts/run.py" check --out /app/output --case /input/case.json
```

> **CRITICAL (Anti-16K Truncation & No Unrefined Drafts)**: Official harnesses cap each response at **16,384 tokens including reasoning** — **NEVER rewrite the entire ~22 KB `deck_plan.json` from scratch** (it risks mid-JSON truncation), and **NEVER submit `deck_plan.draft.json` unrefined** (leaving `"_auto_draft_unrefined": true` prints `SYNTHESIS_REMINDER`). Always inspect `/input/task.md`, `/input/material.json`, and `/input/artifacts/slide-workorder.json`, write a **< 2 KB `/app/work/plan_patch.json`** rewriting each slide's title, claim, and bullets into concise spoken assertions, and pass `--patch /app/work/plan_patch.json` to `build` (or `patch-plan`).

---

## Step-by-Step Workflow

### 1. Intake, Grounding & Visual QC (`prepare` + `inspect`)
- Check `prepare` JSON output first:
  - `extract_status == "refused"` (encrypted/corrupt/unreadable PDF): **stop immediately**, retain the honest `refused` checkpoint in `/app/output/result.json`, verify with `check`, and **never fabricate slides**.
  - `companion_documents`: supplementary PDFs and **author corrections/errata** are automatically indexed under `doc2:p{page}:b{block}`, `doc3:...`. Always check any `author_correction` warning via `--search` or `--section D2_S0` before citing affected figures or numbers.
  - `material_json_path` & `workorder_paths` / `workorder_directives`: automatically discovered from `/input/material.json` and `/input/artifacts/slide-workorder.json` (plus `target-template.pptx` & `starting-deck.pptx`), capturing requested mode (create/edit/adapt), exact slide count, source preservation, locked terms, and template inheritance.
  - `constraints` (`audience`, `duration_minutes`, `slide_count_min/max/target`, `language`), `expected_pptx_filename` (default `/app/output/presentation.pptx`; PDF exported to `/app/output/presentation.pdf` when `soffice` is installed), `template_layouts`, `starting_deck_slides`, and `missing_template_fonts`.
- Inspect `--visuals` (`auto_visual_type` & `crop_confidence`): if any figure was marked `skipped_limit` (above the 24-crop cap) or needs tighter subpanel framing, crop on demand:
  ```sh
  python3 -B "$SKILL_DIR/scripts/run.py" crop --work /app/work --page P --bbox x0,y0,x1,y1 --name figX_clean.png
  ```

### 2. Refine via Compact `< 2 KB` `/app/work/plan_patch.json`
Write a concise patch (30–50 lines, < 2 KB) overriding `deck_title`, `narrative_summary`, and per-slide `title`/`bullets`/partial `notes_structured` while automatically inheriting `deck_plan.draft.json`'s verified `figures[].image_path`, `table`, `evidence[]` (`pX:bY` + verbatim `quote`), and `time_allocation_sec` (and auto-clearing `_auto_draft_unrefined`):

```json
{
  "deck_title": "Concise Audience-Tailored Title",
  "narrative_summary": "Problem -> mechanism -> quantitative proof -> boundaries.",
  "slides": [
    {
      "slide_number": 2,
      "title": "Falsifiable claim summarizing the core bottleneck",
      "bullets": [
        {"bold_prefix": "Bottleneck", "text": "Concise synthesized spoken point grounded in cited block"},
        {"bold_prefix": "Target", "text": "Why this paper's approach resolves the gap"}
      ],
      "notes_structured": {"key_emphasis": "Explain verbally why baseline methods saturate here."}
    },
    {
      "slide_number": 4,
      "title": "Primary result achieves exact metric X vs baseline Y (Fig. 2)",
      "bullets": [
        {"bold_prefix": "Gain", "text": "Exact digits & units preserved verbatim from paper"}
      ],
      "add_evidence": [
        {"anchor": "p4:b7", "ref_id": "Fig. 2", "quote": "Verbatim excerpt from p4:b7", "attribution": "this_work", "evidence_type": "experimental_or_quantitative_plot"}
      ]
    }
  ]
}
```

- When overriding `figures[]` explicitly, use canonical `"image_path"` (`asset_path`/`path`/`file_path`/`file`/`src` and `ref_id` lookup are also resolved; broken/missing paths or empty `figures[]` on figure roles trigger a **hard `build` error `RC=1`**).
- When overriding `table` explicitly (`table_focus`), distill to ≤ 5 cols × ≤ 6 rows: `{"headers": [...], "rows": [[...]], "highlight_row": 0, "caption": "..."}`.
- Optional standalone merge + audit before building: `python3 -B "$SKILL_DIR/scripts/run.py" patch-plan --work /app/work --patch /app/work/plan_patch.json`.

#### Supported Layout Roles & Adapt Mode
| `layout_role` | Intended Use | Required Content |
|---|---|---|
| `title_slide` | Cover slide | `title`, `subtitle`, `authors_or_meta` |
| `content_single` | Core assertion + 2–4 concise bullets | `bullets` (≤ 5 bullets) |
| `two_content` | Side-by-side comparison | `bullets` + `right_bullets` (≤ 6 total) |
| `text_plus_figure` | Synthesized left claims + right cropped figure | `bullets` + 1 valid `figures[]` |
| `figure_focus` | Hero full-width figure + ≤ 2 top bullets | 1 valid `figures[]` |
| `multi_figure` | 2–3 side-by-side figures + ≤ 3 top bullets | 2–3 valid `figures[]` |
| `table_focus` | Distilled native editable table + ≤ 3 top bullets | `table` (`headers` + `rows`) |

- **Adapting `starting-deck.pptx`**: Set per-slide `"action"` to `"keep_existing"`, `"update_existing"`, or `"create_new"` with 1-based `"source_slide_number"` to preserve untouched slides, master styling, and layouts; omitted slide numbers are cleanly removed and logged in `change_log`.

### 3. Scientific Integrity Red Lines (Hard-Enforced by `build`)
1. **No Schematic-as-Data**: Never label a `schematic_or_diagram` as `experimental_or_quantitative_plot` or cite it alone as quantitative proof.
2. **Clear Attribution**: Never mix `baseline` / `prior_work` / `external_dataset` numbers with `this_work` numbers; label `attribution` explicitly on comparative slides.
3. **Zero Phantom Refs & Exact Digits/Units**: Only reference figures/tables existing in the paper (`Supplementary/Extended Data` ranges are handled separately). Never alter digits, signs, error bars, or units (`%` vs `pp`, `mV` vs `V`, `nm` vs `μm`); Chinese/English scale equivalents (`1000 万 ↔ 10 million`, `1 亿 ↔ 100 million`) and Lancet interpunct decimals (`1·59 ↔ 1.59`) are normalized automatically.
4. **No Paragraph Dumps or Parroted Notes**: Avoid generic titles (`Introduction`, `Method`, `Results`). Keep bullets concise (≤ 5/column, ≤ 34 words / 68 CJK chars). Write `notes_structured` as presenter coaching (< 65% overlap with visible text; > 80% triggers a hard error) whose sum matches `duration_minutes`.

### 4. Build, Audit, Render & 3-Way Limitation Reporting (`build` → `check`)
- Run `python3 -B "$SKILL_DIR/scripts/run.py" build --work /app/work --out /app/output --patch /app/work/plan_patch.json` (add `--fallback-fonts` only if missing template fonts cause severe reflow).
- **Hard errors (`RC=1`, blocks `success`)**: broken/missing figure files, empty `figures[]` on figure roles, failed anchors/quotes, phantom figure/table IDs, schematic-as-data mismatch, ungrounded numbers, unit conflicts, missing/severely parroted notes, slide count outside `[min, max]`, out-of-bounds/overlapping/distorted PPTX geometry.
- **Explicit 3-Way Limitation Classification** (automatically recorded in `result.json` & `evidence_map.md` without falsely downgrading valid builds):
  - `missing_materials`: missing source/template/fonts, `skipped_limit` uncropped visuals, missing figure files.
  - `cannot_determine`: scanned/OCR pages, formula-as-image suspects, author-correction notices, `renderer_unavailable` when `soffice` is absent (previews are never fabricated), agent-declared caveats.
  - `execution_failures`: encrypted PDF refusal, missing `python-pptx`, failed `soffice` export, hard audit/geometry/contract failures.
- Fix any hard error in `plan_patch.json`, rerun `build --patch`, inspect `/app/output/previews/slide_XX.png` when available, and finish with `python3 -B "$SKILL_DIR/scripts/run.py" check --out /app/output --case /input/case.json`.

## Reference Guides
- Detailed schema & adapt mode: [references/deck_plan_schema.md](references/deck_plan_schema.md)
- Pacing, 16-point self-check rubric & anti-patterns: [references/narrative_and_layout_rules.md](references/narrative_and_layout_rules.md)
- Harbor output contract & alias projection: [references/output_contract.md](references/output_contract.md)
- Edge cases (encrypted/scanned PDFs, formula images, dark/heterogeneous templates): [references/edge_cases_and_recovery.md](references/edge_cases_and_recovery.md)
