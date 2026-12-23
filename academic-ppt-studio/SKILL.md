---
name: academic-ppt-studio
description: Generate, surgically edit, and iterate publication-grade academic presentations (.pptx/.potx) with strict evidence grounding. One-call 300-DPI paper & template probe, 9 native OOXML visual layouts (KPI cards, multi-column cards, process flows, cropped original figures, 300-DPI data-redrawn charts, WCAG AA academic tables), non-repetitive speaker notes, surgical in-place deck editing with byte-exact SHA-256 preservation of untouched slides/masters, slide-by-slide diff, lossless rollback, and render/contract verification.
---

# Academic PPT Studio (`academic-ppt-studio` v4.0)

You are the scientific editor and fact-checker for an academic presentation. Author claim-driven, evidence-grounded slides and non-repetitive speaker notes directly from the real input materials; use the bundled scripts under `$S/scripts/` for deterministic extraction, OOXML construction, surgical in-place editing, PDF/PNG rendering, and independent verification.

## Workflow Discipline (Target `5–10` Tool Calls Total)

- **STRICT PROHIBITION — Zero Script Inspection & Zero Post-Pass Unzipping**:
  - **NEVER read or inspect `$S/scripts/*.py` via ANY method** (`cat`, `sed`, `grep`, `read_text_file`, or `python open(...)`) — every supported `deck_spec.json` and `edit_patch.json` field is listed completely below, and any gate error returns exact JSON telling you what to fix.
  - **NEVER manually unzip `presentation.pptx` or write ad-hoc XML/PIL inspection scripts** after `studio_verify.py` passes (`studio_verify.py` already verifies XML integrity, template SHA-256 fidelity, contract schema, and `fact_check`).
  - Batch-read `$WORK/sources/pages.txt` in **1–2 calls max** (never 2 pages per turn).
- **Route cleanly by task intent** after Step 1:
  - **Track A (Generate / Rebuild / Template Migration from Paper + Template)**: Use when creating a new deck from source materials OR migrating/adapting `starting-deck.pptx` onto a **different** `target-template.pptx`. Author `$WORK/deck_spec.json` (`3–10 KB`) directly from the real paper/workorder, then run `studio_deck.py build && finalize --render --deliver && studio_verify.py` in **one** shell command.
  - **Track B (Surgical In-Place Edit & Iteration on `starting-deck.pptx`)**: Use when modifying `starting-deck.pptx` **in place** (condense/expand specific slides, switch audience/language, fix metrics, swap/insert figures or tables, reorder slides) while preserving untouched slides and master styling byte-for-byte. Author `$WORK/edit_patch.json` and run `studio_edit.py quick-edit` + `studio_verify.py`.
- **Scientific precision red lines**:
  1. Never splice metrics from incompatible experimental apparatuses, datasets, or conditions into one claim or KPI card; preserve exact significant figures, signs (`-`, `±`), error semantics (`SD`/`SEM`/`95% CI`), units (`%` vs `pp`), and `0`/`0.0`.
  2. Never invert figure axes, misread panel letters (`a/b/c`), or invent numbers from bitmap plots; in text-only environments without an image viewer, verify strictly from text/captions/tables, log the visual limitation under `cannot_determine` (never `execution_failures`), and never run ad-hoc `PIL` pixel-histogram scripts.
  3. Verify sub-item sums match headlines and distinguish pre-correction vs post-correction numbers when errata/corrections are present.
- **Honest environment boundaries**: If LibreOffice (`soffice`) is unavailable or no image-viewing tool exists, record it strictly under `cannot_determine` (never under `execution_failures`, and never downgrade a valid editable `.pptx` to `partial` just because `soffice` is absent). Never fabricate numbers, citations, or placeholder boxes.

---

## Step 1 — One-Call Full Probe (No Writes to `$OUT` Unless Source Is Corrupt/Refused)

```bash
INP="${INPUT_DIR:-/input}"
WORK="${WORK_DIR:-/app/work}"
OUT="${OUTPUT_DIR:-/app/output}"
S="${SKILL_DIR:-/skills/weekly-skill}"
[ -f "$S/scripts/studio_probe.py" ] || S="$(pwd)"
mkdir -p "$WORK" "$OUT"
python3 -B "$S/scripts/studio_probe.py" "$INP" "$WORK" --out "$OUT"
```

- **If exit code is `2` (`extract_status == "refused"`, e.g. encrypted/corrupt primary PDF)**: stop immediately and verify refusal outputs with `python3 -B "$S/scripts/studio_verify.py" "$INP/case.json" "$OUT"`.
- **Otherwise**: read `$WORK/paper_digest.md` (or `$WORK/source_digest.md`) and needed physical pages in `$WORK/sources/pages.txt` (in `1–2` batched reads) plus `$WORK/starting_deck_inspect.json` if `starting-deck.pptx` exists. Lock `case_id`, `output_contract`, slide count, duration budget (`seconds`), audience, language, locked terms/symbols, and any errata/corrections.

---

## Step 2A — Track A: Generate or Rebuild Deck (`studio_deck.py`)

Write a clean `$WORK/deck_spec.json` (`3–10 KB`, zero placeholder words) using the **9 native OOXML layouts** (all preserve target template `slideMaster`/`slideLayout`/`theme` byte-for-byte; wide figures auto-banner, white figures on dark themes get clean trays, multi-zone slides never drop elements):

| `layout_type` | Best Use | Key Fields |
|---|---|---|
| `cover` | Title slide (never expose `case_id`) | `kicker`, `title`, `subtitle`, optional `kpis` (2–3), `meta` |
| `kpi_cards` | Headline metric strip + takeaway cards | `kpis: [{"value","label","sub"}]` + `cards` (2–3) |
| `two_col_cards` / `three_col_cards` | Problem, method, comparison, or limitations | `cards: [{"tag","title","formula","highlight","bullets"}]` |
| `stacked_rows` | Horizontal evidence bands / synthesis | `cards` (2–3 wide rows with `tag`, `title`, `bullets`) |
| `process_flow` | 3–5 step experimental / algorithmic workflow | `steps: [{"step":"01","title","bullets"}]` + optional `cards` |
| `figure_split` | Single cropped paper figure or 300-DPI chart + cards | `figures: [{"id":"fig_01","visual_type","caption","source"}]` (or `{"chart":{...}}`) + `cards` |
| `two_figures` | 2–3 side-by-side figures/charts + comparison | `figures` (2–3) + optional `cards` / `table` |
| `table_split` | WCAG AA academic 3-line table + interpretation | `table: {"headers","rows","baseline_rows","highlight_rows","caption","source"}` + `cards` |

**Chart 3-Way Gate**:
- **`cite_original`**: Reference auto-cropped 300-DPI assets (`"id": "fig_01"` or `"doc_001:fig_01"`) or manual crops via `studio_edit.py crop`. Honor any explicit visual quota in the task/workorder (e.g., if the brief asks for at least 3 figures and 1 table, embed `≥ 3` distinct paper figures plus `≥ 1` native table). Always declare accurate `visual_type` (`schematic_or_diagram`, `experimental_or_quantitative_plot`, `mixed_multi_panel`) — never mislabel a schematic/hardware photo as quantitative data.
- **`redraw_from_data`**: Only when exact numeric series exist in the source, pass `"chart": {"kind":"bar|grouped_bar|line|scatter","title":"...","xlabel":"...","ylabel":"...","categories":[...],"series":[{"name":"...","values":[...],"errors":[...]}]}` inside `figures[]` (rendered at 300 DPI via `matplotlib`, automatically degrading to a native WCAG AA table if `matplotlib` is absent).
- **`native_table`**: Structured exact numeric comparisons with units and preserved `0`/`0.0`.

**Complete `deck_spec.json` Field Reference (do NOT open `.py` scripts to check fields)**:
- **Top-level**: `deck_title`, `language` (`"zh"`/`"en"`/`"bilingual"`), `audience`, `slides` (list), `omissions` (list), `missing_materials` (list), `cannot_determine` (list), `execution_failures` (`[]` unless an unrecovered build/extraction error occurred). Omit `template`/`starting`/`count`/`seconds`/`case_id` — `studio_deck.py` auto-populates them from `case_brief.json`!
- **Per-slide**: `layout_type`, `narrative_stage` (`cover|problem|method|results|comparison|ablation|limitations|conclusion`), `attribution` (`this_work|baseline|prior_work|mixed`), `kicker`, assertion `title` (never generic `"Introduction"`/`"Results"`), `subtitle`, `meta`, `kpis`, `cards` (`[{"tag","title","formula","highlight","bullets"}]`), `steps` (`[{"step","title","bullets"}]`), `figures` (`[{"id","visual_type","caption","source"}]` or `{"chart":{...}}`), `figure_side` (`"right"`/`"left"`), `table` (`{"headers","rows","baseline_rows","highlight_rows","caption","source"}`; keep dense `≥ 5`-row tables on `table_split` without stacking cards + figures together), `claim`/`takeaway`, `sources` (exact filename + physical page / Fig. / Table), `from` (list of starting-deck page ints when migrating), `keep_existing_slide` (optional int), `changes`, `uncertainty`, `seconds`, and non-repetitive `notes_structured` (`{"transition","emphasis","caveats","qa_backup"}`, 1–2 sentences each).

Build, render, deliver, and verify in **one** shell command:

```bash
INP="${INPUT_DIR:-/input}"; WORK="${WORK_DIR:-/app/work}"; OUT="${OUTPUT_DIR:-/app/output}"; S="${SKILL_DIR:-/skills/weekly-skill}"
R="$WORK/rev001"
TMPL=$(python3 -B -c "import json; p=(json.load(open('$WORK/case_brief.json')).get('target_template') or {}).get('path',''); print('' if p=='__builtin__' else p)")
python3 -B "$S/scripts/studio_deck.py" build "$WORK/deck_spec.json" "$R" --case "$INP/case.json" && \
python3 -B "$S/scripts/studio_deck.py" finalize "$INP/case.json" "$R" --render --deliver "$OUT" && \
if [ -n "$TMPL" ]; then
  python3 -B "$S/scripts/studio_verify.py" "$INP/case.json" "$OUT" --template "$TMPL" --work "$WORK"
else
  python3 -B "$S/scripts/studio_verify.py" "$INP/case.json" "$OUT" --work "$WORK"
fi
```

---

## Step 2B — Track B: Surgical In-Place Edit & Versioned Iteration (`studio_edit.py`)

When editing `starting-deck.pptx` in place (so untouched slides, slideMasters, slideLayouts, and themes remain **100% byte-identical**), write `$WORK/edit_patch.json` with `summary`, `locked_terms`, `locked_symbols`, `operations` (`update_title`, `replace_body`, `replace_text`, `update_notes`, `replace_image`, `insert_image`, `insert_table`, `insert_chart`, `delete_slides`, `reorder_slides`, `insert_slide`), and `slide_evidence_updates`, then run:

```bash
INP="${INPUT_DIR:-/input}"; WORK="${WORK_DIR:-/app/work}"; OUT="${OUTPUT_DIR:-/app/output}"; S="${SKILL_DIR:-/skills/weekly-skill}"
START=$(python3 -B -c "import json; print((json.load(open('$WORK/case_brief.json')).get('starting_deck') or {}).get('path',''))")
python3 -B "$S/scripts/studio_edit.py" quick-edit \
  --source "$START" --patch "$WORK/edit_patch.json" \
  --input "$INP" --work "$WORK" --out "$OUT" && \
python3 -B "$S/scripts/studio_verify.py" "$INP/case.json" "$OUT" --template "$START" --work "$WORK"
```

- Emits `presentation.pptx`, `presentation.pdf` + `preview-*.png` (when `soffice` is installed), `slide_diff.md/json`, `edit_report.json` (SHA-256 blast-radius proof), `evidence_map.md/json`, `speaker_notes.md`, `versions.json`, `render_and_version_log.json`, and contract-compliant `result.json`.
- **Lossless rollback anytime**: `python3 -B "$S/scripts/studio_edit.py" rollback --work "$WORK" --to rev000_baseline --out "$OUT"`.

---

## Step 3 — Check `fact_check` & Stop Immediately On `"status": "pass"`

Check `studio_verify.py`'s `fact_check` output: if any `unverified_pct_or_pval` or `unbacked_fig_table_ref` reflects a genuine transcription/rounding typo (not an explicit derived ratio), fix it in **at most 1** revision (`rev002`). As soon as `studio_verify.py` returns `"status": "pass"` with clean factual grounding, **STOP CALLING TOOLS IMMEDIATELY** (do NOT unzip `presentation.pptx`, do NOT re-read `result.json`, do NOT run extra bash checks) and write your final summary.

**References & Examples**: [references/studio_playbook.md](references/studio_playbook.md) · [examples/minimal_example/README.md](examples/minimal_example/README.md) · Out of scope: literature review synthesis, novel statistical algorithm development, and PPT software engineering.
