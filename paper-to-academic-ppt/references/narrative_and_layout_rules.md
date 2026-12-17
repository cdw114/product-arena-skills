# Narrative Architecture, Layout & Speaker-Note Rules

## 1. Narrative Spine (Restructure, Never Dump Sections)

A research paper is linear prose; an academic talk is a paced argument. Map the paper into an **Assertion-Evidence** narrative spine adapted to the audience and time budget:

| Talk Length | Recommended Slides | Suggested Beat Allocation |
|---|---:|---|
| 5–8 min (Lightning / Pitch) | 6–8 | 1 Cover · 1 Problem/Gap · 2 Method · 2 Core Results · 1 Limits & Takeaway |
| 10–15 min (Conference / Group Meeting) | 9–13 | 1 Cover · 1–2 Motivation/Gap · 2–3 Method (+schematic) · 3–4 Quantitative Results & Ablations · 1 Limitations/Discussion · 1 Conclusion |
| 18–25 min (Seminar / Defense) | 14–20 | Add section dividers, deeper related-work contrast table, mechanism/error analysis, and future work |

Always respect exact `slide_count_min` / `slide_count_max` from `intake.json` above generic heuristics.

### Audience Calibration
- **Specialist conference / peer reviewers**: Spend less time on textbook background; emphasize exact gap vs closest baseline, key algorithmic/experimental novelty, ablations, failure modes, and exact metrics/error bars.
- **Interdisciplinary / general seminar**: Spend 1–2 slides on intuitive motivation and schematic overview; translate jargon and explain why the metric magnitude matters practically.
- **Lab group meeting / journal club**: Include explicit methodological assumptions, reproducibility details (hyperparameters, sample sizes, compute/reagent conditions), and critical limitations.

## 2. Page-Level Density & Assertion-Evidence Rules

1. **Assertion Titles**: Every content slide title states the takeaway claim (≤ 14 English words or ≤ 26 Chinese chars, fitting cleanly in ≤ 2 lines at ≥ 20pt). Never use bare labels like `"Experiments"` or `"Method"`.
2. **Bullet Compression**:
   - At most **4–5 bullets** per text column (≤ 6 across two columns).
   - Each bullet ≤ 20–25 English words or ≤ 45 Chinese characters, written as scannable spoken phrases (`bold_prefix` + concise point).
   - Never paste full sentences/paragraphs verbatim from the abstract or body text.
3. **Typography Floor**:
   - Title ≥ 20pt (cover ≥ 24pt); Body ≥ 14pt (never < 13pt); Table cells ≥ 11pt; Captions ≥ 10pt.
   - Never rely on PowerPoint auto-shrink to cram dense text; instead condense the wording or split across slides.
4. **Distilling Large Tables**:
   - Never dump a 12-row × 10-column paper table onto a slide.
   - Select the 3–6 decisive rows (proposed method + top 2–3 baselines + key ablation) and 3–5 decisive columns, preserve exact numbers/units/bolded best row, and note `"Excerpted from Table N (p.X); full rows in paper"` in the caption.
5. **Visual Integrity**:
   - Preserve natural aspect ratio (handled automatically by `deck_builder.py`).
   - Always label the visual's epistemic role: `[Schematic]` vs `[Data]` vs `[Qualitative]` vs `[Table]`.
   - Never treat an architecture schematic as quantitative experimental proof.

## 3. Non-Repetitive Speaker Notes Standard

Speaker notes are **presenter cues**, not a transcript of the slide bullets:
- **`opening_transition`**: 1 sentence bridging from the previous slide's claim to this slide.
- **`key_emphasis`**: 2–3 concrete cues telling the speaker what to point out verbally (e.g., axis trend, gap size, mechanism step) using phrasing distinct from on-screen bullets (token overlap with visible text should stay well below 60%).
- **`conditions_and_caveats`**: Dataset split, sample size `n`, measurement conditions, hyperparameters, or explicit limitations omitted from the slide for visual clarity.
- **`qa_backup`**: One likely tough question from the target audience plus the exact supporting number/citation from the paper.
- **`time_allocation_sec`**: Realistic seconds for this slide; the sum across all slides should fall within ±15% of `duration_minutes × 60`.

---

## 4. Reusable 16-Point Page-Level Quality Self-Check Rubric

Use this checklist before finalizing any academic deck (aligned with all 16 official evaluation criteria):

| # | Dimension | Pass Criterion (Verify Deterministically + Visually) |
|---|---|---|
| 1 | **Narrative Spine** | Restructures the paper into Problem → Method → Primary Results → Comparison/Ablation → Limitations & Conclusion instead of pasting linear paragraphs. |
| 2 | **Audience & Duration Fit** | Technical depth, slide count (`slide_count_min..max`), and total speaking seconds match `audience` and `duration_minutes`. |
| 3 | **Assertion Titles** | Every content slide title states a falsifiable claim (≤ 14 English words / ≤ 26 CJK chars); zero generic labels (`Method`, `Results`). |
| 4 | **Information Density** | ≤ 5 bullets per column (≤ 6 across 2 columns); concise spoken phrases, zero verbatim paragraph dumps. |
| 5 | **Numeric & Unit Fidelity** | Exact digits, signs, error bars, and units (`%` vs `pp`, `mV` vs `V`, `nm` vs `μm`) match the paper; no fabricated numbers. |
| 6 | **Visual Reference Integrity** | Every cited `Fig. N` / `Table N` exists in `visual_registry` or companion SI; zero phantom IDs and zero unembedded/silently dropped figures. |
| 7 | **Epistemic Role Honesty** | Schematics (`[Schematic]`) are never labeled or presented as quantitative experimental proof (`[Data]`). |
| 8 | **Attribution Separation** | `this_work` results are clearly distinguished from `baseline`, `prior_work`, and `external_dataset` numbers. |
| 9 | **Page-Level Evidence Map** | Every content slide has verified `pX:bY` (or `doc2:pX:bY`) anchors + verbatim excerpts exported in `evidence_map.md/json`. |
| 10 | **Companion & Erratum Check** | Indexed supplementary files and `author_correction` errata (`doc2:`) are checked before citing corrected figures/labels. |
| 11 | **Non-Repetitive Speaker Notes** | Structured 4-part notes (`opening_transition`, `key_emphasis`, `conditions_and_caveats`, `qa_backup`) stay < 65% token overlap with on-screen text. |
| 12 | **Template & Master Fidelity** | Inherits target `SlideMaster`, `SlideLayouts`, colors, and footers (or preserves untouched slides in `starting-deck.pptx` adapt mode); zero residual empty placeholders. |
| 13 | **Typography & Geometry** | Native editable text/tables (no full-slide raster dumps), ≥ 13.5–14pt body, WCAG ≥ 4.5:1 dark/light contrast, zero out-of-bounds/overlap/aspect distortion. |
| 14 | **Real Export & Render Check** | Exports real `/app/output/presentation.pptx` + `/app/output/presentation.pdf` + `previews/slide_XX.png` when `soffice` is installed, or honestly logs `renderer_unavailable`. |
| 15 | **3-Way Limitation Transparency** | Explicitly separates `missing_materials`, `cannot_determine`, and `execution_failures` in `result.json` and `evidence_map.md`. |
| 16 | **Contract & Reproducibility** | `result.json` satisfies all `output_contract` fields (including list contracts, empty `exceptions: []`, and `additionalProperties: false` pruning) and `check` passes cleanly. |

---

## 5. Typical Failure Anti-Patterns vs Corrected Patterns

| Anti-Pattern (Common Baseline Failure) | Corrected Pattern (`paper-to-academic-ppt`) |
|---|---|
| **Pasting raw abstract/body paragraphs** into bullets (`"Experiments"` + 90-word wall of text). | Write `< 2 KB` `plan_patch.json` rewriting title into a falsifiable claim + 3 crisp spoken bullets (`≤ 16` words each). |
| **Rewriting entire 22 KB `deck_plan.json` in one LLM turn** → truncated mid-JSON at 16,384-token cap. | Keep `deck_plan.draft.json` intact and apply a 30–50 line `< 2 KB` `plan_patch.json` via `build --patch`, preserving all verified `image_path` & `evidence[]`. |
| **Silent dropped image** (using `"asset_path"` alias or broken path → half-blank slide returning `RC=0`). | Unified path resolver handles 6 aliases + `ref_id` lookup, and hard-blocks (`RC=1`) any missing/unresolvable image on figure slides. |
| **Presenting architecture diagram as proof** (`Fig. 1 [Schematic]` on a quantitative claim slide with no numeric anchor). | Keep `visual_type: "schematic_or_diagram"` and pair quantitative claims with exact experimental plot/table anchors. |
| **Unit/attribution drift** (`-12.5 mV` → `-12.5 V`; `15.7 pp` → `15.7%`; baseline score attributed to `this_work`). | Bidirectional boundary-aware unit conflict error + explicit `attribution: "baseline"` vs `"this_work"`. |
| **Parroting slide bullets in speaker notes** (> 80% token overlap) or omitting notes entirely. | Structured oral coaching (`opening_transition`, `key_emphasis`, `conditions_and_caveats`, `qa_backup`) with exact `time_allocation_sec`. |
| **Dark-template invisible text / duplicate `idx=0` overlap**. | `ph._element` identity tracking + explicit `<a:xfrm>` coordinate pinning + luminance-adapted high-contrast dark table/callout palettes. |
