---
name: methods-experiments-writer
description: Draft, revise, or audit a research Methods, Experimental Setup, or 方法与实验 section from code, configurations, logs, protocols, dataset notes, or a draft. Trace claims to source files, distinguish configured and recorded run values, and identify the missing details that affect interpretation or reproducibility. Use for evidence-based methods writing across computational and experimental studies.
---

# Methods and Experiments writer

Read `/input/task.md` and `/input/case.json` (or the local case materials). Use the requested language, structure, and deliverables. Let `SKILL_DIR` be the directory containing this `SKILL.md` (usually `/skills/weekly-skill` in Harbor; never assume `cwd == SKILL_DIR`). When a platform provides `case.json`, carry `case_id` and every `output_contract` field through to top-level keys and `outputs` in `result.json`. For a wording-only edit with settled facts, edit the supplied prose directly and still emit `result.json` when delivering a platform case.

## Establish the evidence

1. Run the scan once. Read `scan_report.md` and reopen relevant source files. Each ledger row has an evidence ID and a locator. Text/log locators use `path:line`, config locators use `path#/key`, PDFs use `path#page=N:LN`, and Office files use `path#pN` or `path#sheetN:RN`. Read surrounding context when a row contains only a value or excerpt.
2. Check which runs, datasets and code revisions the reported experiment refers to. Distinguish code defaults, config values, run records and author statements. A log that explicitly records an override establishes the value for that logged execution. Keep the before and after values with their own sources. If the link to the reported result is unknown, ask for the run log or checkpoint that establishes it. Preserve unexplained disagreements and ask for the record that settles them. Follow any case-specific instruction to retain both readings and obtain an author decision.
3. The scanner extracts `.docx`, `.xlsx`, `.jsonl`, `.csv`/`.tsv` (including vertical `parameter, value, unit` tables), `.pdf` (via PyMuPDF, `pypdf`, `pdftotext`, or `pdfminer`) into `<work>/extracted/`, and explicit physical/experimental measurements (`°C`, `MPa`, `mol/L`, `pH`, `h^-1`, `kV`, `mA`, `p < ...`, `XRD`/`BET`). When you verify a prose fact the scan missed, append it with `scripts/add_evidence.py` (which verifies the value against the source file and line before issuing a new `[E####]`) instead of hand-editing `evidence.json`. For scanned PDFs with no text layer, extract text with OCR/`--extra-text` and tie it back to the original page, or record unreadable material as an open gap.

## Draft and review

Write in the order the reader needs to understand and repeat the study. Use the six topics in [the outline](templates/section_outline.md) as an applicability checklist. For example, a numerical simulation usually needs its initial and boundary conditions, numerical scheme, discretization, stopping criterion and validation. A training study typically needs split design, model selection, and comparable evaluation conditions. Use headings, tables and numbered steps where they improve readability or the task asks for them.

Place each `[E####]` after the claim it supports, before the sentence ends. Mark computed values derived from cited operands with `[DERIVED from E####, ...]`. Check the parameter's identity, value, unit and scope. Two settings with the same value still require their own sources. Review nonnumeric statements against the original files, especially preprocessing, checkpoint selection, stopping rules, statistical decisions, and any claim about what a command or implementation actually does. A measured limitation requires evidence. An untested condition can be described as such when it matters.

Use a separate draft note for each material question. For export to the author question list, use this format on its own paragraph:

```markdown
**TO-CONFIRM [steps] — Checkpoint selection.** Which rule selected the reported checkpoint? Check the selection code and evaluation log.
```

The element key is one of `steps`, `setup`, `params`, `datasets`, `baselines`, `repro`, or `limitations`. Ask which specific record can establish the fact. Place optional author notes after the manuscript prose. Record applicability for the study instead of filling an irrelevant slot with boilerplate.

## Run the pipeline

In Harbor, respect the 64-request / 900s budget: scan once, optionally save an early partial checkpoint with `--checkpoint`, draft once, audit once, and emit final outputs. Always invoke scripts via `$SKILL_DIR/scripts/...` and pass explicit `--input`, `--work`, and `--out` paths:

```bash
python3 "$SKILL_DIR/scripts/scan_case.py" --input /input --work /app/work
python3 "$SKILL_DIR/scripts/emit_outputs.py" --input /input --work /app/work --out /app/output --checkpoint
# Write /app/work/draft.md using the scanned evidence and original files.
python3 "$SKILL_DIR/scripts/audit_draft.py" --draft /app/work/draft.md --work /app/work --strict
python3 "$SKILL_DIR/scripts/emit_outputs.py" --input /input --work /app/work --out /app/output
```

The audit blocks unsupported numbers, missing local citations, recognised parameter mismatches, inconsistent table rows and unknown evidence IDs, while allowing `[DERIVED]`, ordinal labels, author-year citations, scientific unit exponents (`h^-1`), instrument models (`ASAP 2460`), and hyphenated model identifiers. Coverage adapts to ML training, `numerical simulation`, and `experimental` (wet-lab/chemistry/materials) studies; confirm study-specific content by reading the draft and report. If `case.json` identifies the exact log files behind the reported result, its optional `reported_run_logs` list avoids a redundant run-link question.

The output includes the section, parameter table, evidence map, coverage report, author questions, reproducibility checklist, change log, manifest and `result.json`. The result status describes delivery of the contract and blocking audit issues (`partial` if `--checkpoint`, unresolved fields, blocked audit, or unaudited draft). Open author questions remain visible even when the requested files are complete. An unresolved contract field is written as `null`. If the task requests Word, `--docx auto` uses the available renderer and reports missing preview tools.

See [writing rules](references/writing_rules.md) for source review and [the worked example](references/worked_example.md) for a logged override. Run `python3 "$SKILL_DIR/scripts/selftest.py"` to verify the pipeline.
