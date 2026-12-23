# Academic PPT Studio v4.0 — Playbook, Schemas & 16-Point Rubric

## 1. Scientific Grounding & Fact-Check Red Lines
1. **Claim-driven narrative**: Structure decks along `cover → problem → method → results → comparison/ablation → limitations/conclusion`. Every content slide title must state a verifiable claim (never generic `"Introduction"`, `"Method"`, `"Results"`).
2. **Exact numbers, signs, units, and conditions**: Preserve significant figures, signs (`-`, `±`), error semantics (`SD` vs `SEM` vs `95% CI`), units (`%` vs `pp`, `mV` vs `V`), and exact `0`/`0.0`. Never splice metrics from incompatible experimental apparatuses or operating conditions into a single claim.
3. **Attribution & physical page anchors**: Tag every slide `attribution` (`this_work` | `baseline` | `prior_work` | `mixed`). Cite exact input filenames, PDF physical page numbers (`p.X`), and Figure/Table labels (`Fig. 2`, `Table 1`). Check errata/corrections carefully (old vs corrected values).
4. **Non-repetitive speaker notes**: Use `notes_structured` (`transition`, `emphasis`, `caveats`, `qa_backup`, 1–2 crisp sentences each) so spoken notes extend slide content rather than parroting bullets verbatim (token overlap `> 82%` triggers the build gate).
5. **Chart 3-way gate**:
   - `cite_original`: Use 300-DPI cropped figures from `studio_probe.py` (`assets/fig_XX.png`) or `studio_edit.py crop`. Distinguish `schematic_or_diagram`, `experimental_or_quantitative_plot`, and `mixed_multi_panel`.
   - `redraw_from_data`: Allowed only when exact numbers are explicitly reported in the paper/tables; pass `"chart": {...}` to render a 300-DPI `matplotlib` chart (degrades cleanly to a native WCAG AA table if `matplotlib` is unavailable).
   - `native_table`: Native editable `<a:tbl>` with WCAG AA ≥ 4.5:1 contrast, auto-adapted for light or dark slide masters.

## 2. `deck_spec.json` Compact Example (Track A)
```json
{
  "deck_title": "Porous Membrane Selectivity Under Humid Feed",
  "language": "en",
  "audience": "Peer review committee",
  "slides": [
    {
      "layout_type": "cover",
      "narrative_stage": "cover",
      "attribution": "this_work",
      "kicker": "Research Seminar",
      "title": "Pore Polarity Tuning Doubles Humid-Gas Selectivity",
      "subtitle": "200 h continuous separation stability at 298 K without flux penalty",
      "kpis": [
        {"value": "42.3 ± 1.2", "label": "Selectivity (alpha)", "sub": "Table 1, 298 K"},
        {"value": "0.0%", "label": "Flux Drift", "sub": "200 h run"}
      ],
      "meta": ["Author et al. (2025)", "Duration: 6 min"],
      "claim": "Polar pore walls suppress competitive water uptake while preserving permeance",
      "sources": ["paper.pdf p.1 (Abstract)"],
      "seconds": 45,
      "notes_structured": {
        "transition": "Today we present how pore polarity governs humid-gas separation stability.",
        "emphasis": "Highlight the 200 h zero-drift benchmark against hydrophilic baselines.",
        "caveats": "Headline selectivity applies to 298 K humid feed; thermal limits appear on Slide 5.",
        "qa_backup": "Full synthesis and breakthrough protocols are documented in Methods (pp. 7–8)."
      }
    }
  ],
  "missing_materials": [],
  "cannot_determine": [],
  "execution_failures": []
}
```

## 3. `edit_patch.json` Supported Operations (Track B Surgical Edit)
- `update_title`: `{"op":"update_title","slide":2,"text":"...","reason":"..."}`
- `replace_body`: `{"op":"replace_body","slide":2,"paragraphs":["**Key**: ..."],"bullet_style":true,"min_pt":14,"reason":"..."}`
- `replace_text`: `{"op":"replace_text","slide":2,"find":"old","replace":"new","reason":"..."}`
- `update_notes`: `{"op":"update_notes","slide":2,"mode":"replace|append","notes":"...","reason":"..."}`
- `replace_image` / `insert_image`: `{"op":"replace_image","slide":3,"file":"/app/work/assets/fig_02.png","caption":"...","reason":"..."}`
- `insert_table`: `{"op":"insert_table","slide":3,"rows":[["Metric","Base","Ours"],["Err (%)","8.16","7.89"]],"reason":"..."}`
- `insert_chart`: `{"op":"insert_chart","slide":3,"chart":{"kind":"bar","categories":[...],"series":[...]},"reason":"..."}`
- `reorder_slides` / `delete_slides` / `insert_slide`: Structural slide operations recorded in `slide_diff.json` and `versions.json`.
- Always specify `locked_terms` and `locked_symbols` when metrics or terminology must remain intact across edits.

## 4. Tripartite Exception Taxonomy (Strict Separation)
- **`missing_materials`**: Missing referenced figures, absent companion files, or missing template slots → adapt cleanly without fabricating placeholder graphics.
- **`cannot_determine`**: Bitmap plots without raw tables, OCR low-confidence scans, or `renderer_unavailable` (no `soffice` in container) / text-only environment without visual preview tool. **Never put environment tool absences in `execution_failures`.**
- **`execution_failures`**: Only genuine unresolved build/edit/extraction errors (corrupt primary PDF, master corruption, locked-term violation, blank rendered page). When clean, keep `execution_failures: []` and `exceptions: []`.

## 5. 16-Point Page-Level Quality Rubric
1. Exact slide count matches workorder. 2. Exact duration budget (`seconds`) sums accurately. 3. Audience & language match. 4. Logical narrative arc. 5. Assertion-based titles (zero generic headings). 6. `≤ 5` concise bullets / `≤ 3` cards per slide. 7. Exact numbers, units, and error bars. 8. Zero fabricated figures or placeholder boxes. 9. Accurate `visual_type` & `attribution` per slide. 10. Non-repetitive structured speaker notes. 11. Complete page-level `evidence_map.md/json`. 12. Byte-exact template `slideMaster`/`slideLayout`/`theme` inheritance. 13. Zero untouched-slide mutation on surgical edits. 14. Zero text overflow, overlap, or WCAG `< 4.5:1` table contrast. 15. Clean version log (`versions.json`), `slide_diff.md/json`, and lossless rollback. 16. Universal `result.json` contract compliance with exact `case_id` and honest tripartite exceptions.
