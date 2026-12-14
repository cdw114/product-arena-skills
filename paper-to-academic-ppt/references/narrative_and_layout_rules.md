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
