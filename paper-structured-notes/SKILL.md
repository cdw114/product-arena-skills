---
name: paper-structured-notes
description: >-
  Read a research paper (PDF, Markdown, TXT, JSON/JSONL, or JATS XML) and produce
  a source-aligned paper card, claim-by-claim findings, section notes, knowledge
  points, and task answers with block-level anchors. Use for 文献总结、结构化笔记、
  论文精读, paper summary, reading notes, and questions traceable to the paper.
---

# Paper structured notes

Produce `result.json`, `notes.md`, and `validation.json`. Keep the original
section order and support each material finding with the block that states the
result. Write notes in the user's requested language.

Set `SKILL_DIR` to the directory containing this file (for example
`/skills/weekly-skill` in Harbor) and run scripts via `python3 "$SKILL_DIR/scripts/run.py"`
(on Windows PowerShell use `python -B "$SKILL_DIR\scripts\run.py"` and pass explicit
`--case`, `--work`, `--checkpoint` paths; set `$env:PYTHONIOENCODING="utf-8"` if running
ad-hoc Python one-liners on Windows consoles).

## 1. Resolve the task, source, and early checkpoint

Read `/input/case.json` and `/input/task.md` when provided. The case's declared
output field names, schema rules, and required questions take precedence over
the defaults.

```bash
# Case mode (Harbor / Linux): resolves primary vs supplementary files, extracts skeleton,
# writes notes_draft.template.json, and saves an immediate partial/refused checkpoint.
python3 "$SKILL_DIR/scripts/run.py" prepare --work /app/work --checkpoint /app/output

# Windows / custom workspace example (pass explicit paths so defaults under /app are not used)
python -B "$SKILL_DIR\scripts\run.py" prepare --case input\case.json --work work --checkpoint output

# Standalone paper (PDF, .md, .txt, .json/.jsonl, or JATS .xml)
python3 "$SKILL_DIR/scripts/run.py" extract /path/to/paper.pdf /app/work
```

`prepare` reports both `sections_total` and `body_sections_expected` (plus
`excluded_sections` for `s0` Preamble, `References`, and empty `container` parent
sections), which matches `body_sections_total` in `validation.json`.

Check `/app/work/case_summary.json` against the original task before drafting.
If multiple files exist and a different file is the primary paper, rerun
`prepare --pdf /path/to/file --work /app/work`. For a standalone task with questions supplied in chat, first save the complete original
question list with exact IDs to a per-case `case.json` using
`{"case_id":"case01","questions":[{"qid":"01-Q1","question":"..."}]}`.
Pass that file to prepare, validate and check. For multiple papers, create a
separate case, work and output directory per paper and finish all cases in one run.
Keep the external question list fixed during repairs. An empty list with answers
is an incomplete task setup. Preparation also saves `questions.json` in work.

For questions embedded in prose
that the script missed, add `required_questions` to the draft with distinct IDs
and preserve every supplied question ID. Use `references/output_contract.md` to
map case-specific fields to `case_outputs`.

Inspect `extract_report.json` and read the paper efficiently without dumping
raw `skeleton.json` into context:

```bash
python3 "$SKILL_DIR/scripts/run.py" inspect /app/work --overview
python3 "$SKILL_DIR/scripts/run.py" inspect /app/work --section s3.1
python3 "$SKILL_DIR/scripts/run.py" inspect /app/work --block p9:b3
python3 "$SKILL_DIR/scripts/run.py" inspect /app/work --tables
python3 "$SKILL_DIR/scripts/run.py" inspect /app/work --figures
python3 "$SKILL_DIR/scripts/run.py" inspect /app/work --search "dropout"
python3 "$SKILL_DIR/scripts/run.py" locate /app/work "median test set error is 12.57%"
```

If `sections.md` shows `[TRUNCATED]`, read the full section with `inspect --section SID`
or `--page N` (and `--block BID` for an individual block with neighbors). Empty
container-only parent sections (labeled `container` in `--overview`) are omitted
from mandatory body coverage so you only need notes for sections with actual text. For a PDF without a usable text layer, try OCR if available
(`--force-ocr`); otherwise keep the `refused` deliverable emitted by `--checkpoint`
(or validate a `refused` draft so the three output files exist).

## 2. Draft the paper card, section notes, and knowledge points

Start from `/app/work/notes_draft.template.json` when available, saving your
completed draft to `/app/work/notes_draft.json`. Use `references/notes_draft_schema.md`
and `references/field_dictionary.md`.

- Complete all eight paper-card fields (`research_question`, `data`, `method`,
  `main_findings`, `conclusion`, `limitations`, `scope_conditions`, `open_questions`)
  and record `note` when `uncertain` or `conflicting`. Use `not_reported` (`value: null`)
  only after checking body text, tables, captions, and supplied appendices.
- Cover every content section in original order. Do not write one-line
  `purpose`-only stubs when the section reports methods, experimental setup,
  sample sizes, derivations, quantitative results, limitations, or figures/tables:
  fill the applicable fields (`link_to_previous`, `method`, `results`, `conclusion`,
  `limitations`, `figures`, and `paper_type`-specific fields).
- Capture searchable concepts, variables, methods, metrics, datasets, and key
  findings as `knowledge_points` (aim for thorough coverage across the paper).
  Merge synonyms and abbreviations into `aliases` under one ID.

## 3. Tie each finding and answer to verified evidence

Use top-level `findings` for headline results and `sections[].findings` for
section-level results (one claim per entry with `conditions`, `comparison`,
`metric`, `value`, and `unit` where reported). For `review: "supported"`, the
numeric `value` (including scientific notation such as `3.3e18` or `3.3×10^18`
matching PDF text `3.3 · 10 18`) must appear in the cited matched evidence;
Keep every quantitative answer and headline finding in `value`, or use `quantities`
for multiple measurements. Each quantity has `metric`, `value`, `unit` and
its own `evidence`. Include CI bounds as separate quantities. For table values,
also record `source_row` and `source_column`, quoting the actual cell's row
and the header as needed. Preserve the population, endpoint, group direction and
statistic type. Never remove a value or shorten away its numeric evidence to pass
validation. Decimal middle dots and known PDF space glyphs are normalized only
for matching; source text remains intact. Numeric matching checks the actual
quotation, not unrelated numbers elsewhere in the source block.
If a quantity cannot be verified, mark the result partial and explain it;
otherwise rewrite or mark `review: "uncertain"` with `reason`. When the paper
itself contains an internal numerical discrepancy (e.g., prose vs. table value),
keep `review: "supported"` by citing **both** conflicting anchors verbatim,
noting the discrepancy explicitly in `statement` and `uncertainty`.

Copy a verbatim excerpt (12–300 chars in English, 6–300 chars in Chinese;
ASCII case-insensitive, and Markdown rows from `inspect --tables` are accepted)
into `evidence` at the matching `pN:bM` anchor. Use `locate` whenever an anchor
fails or a quote is split across blocks. A figure/table ID (`F1`, `T1`) is a
valid location, but a key claim also needs a matched block quote from its
caption, extracted table block, or describing text.

Answer every question in `answers` under its exact `qid`. If the paper does not
report the requested item (including negative-verification questions such as
"does the paper report X?"), set `status` to `not_reported` (or `cannot_determine`)
with an explicit `reason` and supporting `evidence` (and an optional concise
`answer`). For unavailable required contract fields, set `null` and record the
reason in `case_output_reasons`. Standard Harbor fields (`status`, `changes`,
`sources`) are auto-projected if declared in `output_contract`.

## 4. Review formulas and ambiguous tables

For questions requesting equations or formulas, render the relevant pages:
`python3 "$SKILL_DIR/scripts/run.py" render PAPER.pdf WORK/visual --pages 3,4`.
Inspect the images, including superscripts, inequality signs, units and footnotes.
Record each formula and condition used in the answer in `formula_checks`:
`{"qid":"01-Q2","anchor":"p4:b1","equation_id":"2.3","source_transcription":"...","used_transcription":"...","image_path":"/absolute/path/page-4.png","review":"confirmed"}`.
Both transcriptions must match. Copy the reviewed transcription into the answer;
record algebraic rearrangements separately and explain the transformation.
A script checks record completeness and equality; the agent must actually inspect
the rendered source to assess mathematical correctness. Keep unresolved items partial.
Render only affected pages for broken table cells and cite row/column context.

Use `source_discrepancies` to record apparent source inconsistencies with both
evidence excerpts, the conflicting statements and an explanation of what remains
unresolved. Preserve both source statements. Keep ordinary extraction errors in
extraction notes. Audit original section order before drafting; rejected heading
candidates remain continuation blocks and are listed in the extraction report.

## 5. Validate, fix, and deliver

```bash
python3 "$SKILL_DIR/scripts/run.py" validate /app/work /app/output /input/case.json /input/task.md
# Flag form is also accepted:
# python -B "$SKILL_DIR\scripts\run.py" validate --work work --out output --case-json input\case.json --task-md input\task.md
python3 "$SKILL_DIR/scripts/run.py" check /app/output --case /input/case.json
```

Omit the case/task arguments only for a standalone paper without questions. Inspect `validation.json`
for `failures` (including `suggested_anchor` hints), `fidelity_issues`,
`sections_missing`, `questions_missing`, `output_fields_missing`, and
`output_schema_errors`. Fix `/app/work/notes_draft.json`, re-run `validate` and
`check`, and preserve declared `partial`, `cannot_determine`, or `refused`
statuses when gaps remain.

Python 3.9+ standard library powers `prepare`, `inspect`, `locate`, `validate`,
and `check`. PDF extraction uses PyMuPDF when installed and falls back to
`pdfplumber`, `pypdf`/`PyPDF2`, or `pdftotext` (plus native readers for `.md`,
`.txt`, `.json`/`.jsonl`, and JATS `.xml`).
