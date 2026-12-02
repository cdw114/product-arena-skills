---
name: paper-structured-notes
description: >-
  Produce a source-aligned paper card, section notes, findings, knowledge points,
  and anchored task answers from a research paper. Use for 文献总结、结构化笔记、论文精读,
  paper summaries, or questions traceable to a paper.
---

# Paper structured notes

Write `notes.md`, `result.json` and `validation.json` in the requested language.
Use [run.py](scripts/run.py) from the Skill directory with explicit case paths.
The case governs source selection, IDs and output fields.

```sh
python -B scripts/run.py prepare --case INPUT/case.json --work WORK --checkpoint OUT
python -B scripts/run.py inspect WORK --overview
python -B scripts/run.py inspect WORK --section SID
# Fill WORK/notes_draft.json from WORK/notes_draft.template.json
python -B scripts/run.py validate WORK OUT INPUT/case.json INPUT/task.md
python -B scripts/run.py check OUT --case INPUT/case.json
```

1. **Confirm intake.** Compare `case_summary.json` and `questions.json` with the
   original request. Fix the primary source or question manifest before drafting.
   Check the extracted heading order against the paper. Recover any missing
   blocks or headings needed for the task.
2. **Draft.** Retain the eight card fields, content sections in source order,
   searchable knowledge points, atomic findings and answers under exact question
   IDs. Fill applicable section fields beyond purpose. Use the generated template
   and consult the [draft schema](references/notes_draft_schema.md) for field
   details. Anchor claims to short verbatim block quotes. State the study's
   actual model version and its relation to the family in the card when reported.
   To recover a missing or mislocated excerpt, run `run.py inspect WORK --search "distinctive words"`.
   Copy a continuous passage from the matching window with its displayed block ID,
   preserving intervening citations and the requested length limit.
3. **Review the meaning before validation.** For key claims, trace parameter
   identity to its defining row/group or model description. Match each value,
   uncertainty, unit and statistic to the same group, column, model or formula.
   Verify comparators, mechanism, actor, direction and conditions. Cross-check
   repeated claims in the paper card, section notes and answers. Record difficult
   or unresolved cases in `claim_reviews` with the claim, source-based reasoning
   and decisive excerpts. For easily confused prose estimates, use
   `measurement_binding` to check the condition and full estimate together.
   For a conversion, retain the source-scale values and
   show the calculation for the value and its uncertainty. For equations and
   ambiguous table cells, inspect the rendered page and follow the
   [source review details](references/source_review.md).
4. **Deliver.** Read validation failures, missing sections/questions, fidelity
   issues and contract errors, then repair and rerun. A matched quote locates
   text. The meaning review requires reading the source. Keep unresolved claims
   explicit and leave the result partial; for an unreadable source, retain the
   refusal checkpoint when recovery fails.

For standalone or multi-file intake, use the [operator options](references/operator_options.md).

Read each quantitative answer back from the final prose. Bind each reported measurement, uncertainty and interval endpoint to its own quantity with metric, signed value, unit, condition and exact evidence. For tables give the original row and column labels. Bind the operands of a derived result and show the arithmetic. Preserve the distinction between percentage points and percentages. Identifiers such as figure numbers, publication years and model versions do not constitute measurements.
When a cited block is a heading, inspect `validation.json` for `heading_anchor_repairs`. Each proposal gives the unchanged excerpt and its unique paragraph on that same page. Review the source and use `run.py validate WORK OUT CASE --repair-heading-anchors` to apply these block-ID corrections to the delivered result. The report records the submitted ID and the applied change. Run `check` and review remaining evidence failures.
See [AGENTS.md](AGENTS.md) for maintenance, verification and handoff.

### Draft field examples

Each evidence entry must be an object such as `{"anchor":"p2:b3","quote":"exact words from that block"}`. Bare IDs provide locations only. Findings use `statement`, `review:"supported"` and evidence. Assign every knowledge point a unique `id` and a `term`. Paper-card source labels are `reported`, `not_reported`, `uncertain`, or `conflicting`. For a quantitative answer, fill the structured values and separate conditions specified in references/notes_draft_schema.md.

For a calculated difference or range, show arithmetic in the answer and finding. Put the reported operands in their quantities arrays with evidence. Reserve formula_checks for equations printed in the source.

When the authors select “the former” or “the latter,” cite the passage naming the alternatives in order along with the selection sentence. Each quantitative finding needs its own quantities and supporting excerpts, including findings about experimental design or architecture.
