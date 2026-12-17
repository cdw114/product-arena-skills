# `deck_plan.json` Schema Reference

Write `/app/work/deck_plan.json` starting from the generated `/app/work/deck_plan.template.json`.

## Top-Level Fields

| Field | Type | Required | Description |
|---|---|---|---|
| `schema_version` | string | yes | `"deck-plan/v1"` |
| `deck_title` | string | yes | Presentation title (concise, aligned with paper) |
| `language` | string | yes | `"zh"`, `"en"`, or `"bilingual"` matching case requirement |
| `audience` | string | yes | Target audience from `intake.json` |
| `duration_minutes` | number | yes | Target talk duration in minutes |
| `footer_text` | string | no | Short footer string (only applied when template has footer placeholder or no template) |
| `narrative_summary` | string | yes | 2–3 sentences summarizing the narrative arc and why slides are ordered this way |
| `narrative_arc` | string[] | yes | Ordered list of major narrative beats |
| `slides` | Slide[] | yes | Ordered slide specifications respecting `slide_count_min..slide_count_max` |
| `uncertainty_declared` | string[] | no | Honest list of unresolved ambiguities, omitted/unextractable items, or font/render caveats |
| `status_override` | string | no | Optional explicit `"partial"`, `"cannot_determine"`, or `"refused"` (never promoted to `success`) |
| `status_reason` | string | no | Explanation when `status_override` is set |
| `case_outputs` | object | no | Custom key/value or dotted-path overrides for specialized Harbor `output_contract` fields |
| `case_output_reasons` | object | no | Reasons justifying `null` values for required contract fields when source cannot supply them |

## Slide Object Fields

```json
{
  "slide_number": 4,
  "action": "create_new",
  "source_slide_number": null,
  "layout_role": "text_plus_figure",
  "narrative_stage": "results",
  "title": "Transformer reaches 28.4 BLEU on WMT14 En-De at lower training cost",
  "subtitle": "",
  "slide_claim": "Self-attention alone outperforms prior RNN/CNN ensembles on WMT14 En-De while reducing training FLOPs.",
  "bullets": [
    {"bold_prefix": "En-De SOTA", "text": "28.4 BLEU (+2.0 BLEU over best prior ensemble)", "level": 0},
    {"bold_prefix": "Training budget", "text": "3.5 days on 8 P100 GPUs (2.3e19 FLOPs)", "level": 0},
    {"text": "Base model achieves 27.3 BLEU in 12 hours", "level": 1}
  ],
  "right_bullets": [],
  "key_takeaway": "Evidence: Table 2 (p.8) — both Base and Big variants establish new accuracy-compute Pareto frontier.",
  "figures": [
    {
      "ref_id": "Fig. 2",
      "page": 4,
      "visual_type": "schematic_or_diagram",
      "image_path": "/app/work/assets/fig_2_p4.png",
      "caption": "Scaled Dot-Product and Multi-Head Attention mechanism"
    }
  ],
  "table": null,
  "evidence": [
    {
      "anchor": "p8:b2",
      "ref_id": "Table 2",
      "quote": "On the WMT 2014 English-to-German translation task, the big transformer model outperforms the best previously reported models including ensembles by more than 2.0 BLEU, establishing a new state-of-the-art BLEU score of 28.4.",
      "attribution": "this_work",
      "evidence_type": "table_quantitative"
    }
  ],
  "notes_structured": {
    "opening_transition": "Having seen how multi-head attention removes recurrence, let's check whether this actually pays off on standard translation benchmarks.",
    "key_emphasis": [
      "Point listeners to the right-most column comparing training FLOPs against ConvS2S and GNMT+RL.",
      "Highlight that even the smaller Base model surpasses all prior single models."
    ],
    "conditions_and_caveats": "Evaluated with beam size 4, length penalty alpha=0.6, averaging the last 20 checkpoints for Big (5 for Base).",
    "qa_backup": "If asked about WMT14 En-Fr: Transformer (big) reaches 41.8 BLEU in 1/4 the training cost (Table 2, p.8).",
    "time_allocation_sec": 75
  }
}
```

### Supported `layout_role` Values
- `title_slide`: Cover slide (`title`, `subtitle`, `authors_or_meta`, `venue_or_context`)
- `section_header`: Optional transition divider for longer talks (≥ 14 slides)
- `content_single`: Single-column structured assertions (`bullets`)
- `two_content` / `comparison`: Side-by-side comparison (`bullets` left + `right_bullets` right)
- `text_plus_figure`: Left synthesized bullets + right cropped figure (`figures` length 1; **must** resolve via canonical `"image_path"` — aliases `asset_path`/`path`/`file_path`/`file`/`src` or `ref_id` lookup from `paper_index.json` are supported, while missing/broken images trigger a hard build error)
- `figure_focus`: Optional compact top bullets (≤ 2) + full-width dominant cropped figure (`figures` length 1; same hard image-existence requirement)
- `multi_figure`: Optional compact top bullets (≤ 3) + 2 or 3 side-by-side cropped figures (`figures` length 2–3; same hard image-existence requirement)
- `table_focus`: Optional compact top bullets (≤ 3) + distilled native editable `table` (`headers`, `rows`, `highlight_row`, `caption`)

### Edit / Adapt Mode (`action` field)
When `intake.json` includes a `starting_deck_pptx` and the task asks to revise/adapt an existing presentation:
- `"keep_existing"`: Keeps `source_slide_number` (1-based) intact; updates its speaker notes if `notes_structured` is supplied.
- `"update_existing"`: Updates title and speaker notes of `source_slide_number` in place while keeping its original layout and shapes.
- `"create_new"`: Appends a new slide built from the template's matching layout.
- Any existing slide number omitted from `slides` is cleanly removed and logged in `change_log`.

### Required `evidence[]` Fields
- `anchor`: Exact block ID from `paper_index.json` (`p{page}:b{block}`).
- `quote`: Short verbatim excerpt from that block (10–40 words / 15–80 Chinese chars) supporting the slide's claim and numbers.
- `ref_id`: Specific paper locator (`Fig. 1`, `Table 2`, `Eq. (3)`, `Sec. 3.1`, `Abstract`).
- `attribution`: One of `"this_work"`, `"prior_work"`, `"baseline"`, `"external_dataset"`, `"background"`.
- `evidence_type`: One of `"experimental_or_quantitative_plot"`, `"table_quantitative"`, `"schematic_or_diagram"`, `"qualitative_example"`, `"quantitative_text"`, `"text"`.
