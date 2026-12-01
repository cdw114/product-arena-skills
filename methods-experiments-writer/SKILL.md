---
name: methods-experiments-writer
description: Draft, revise, or audit a research Methods, Experimental Setup, or 方法与实验 section from code, configurations, logs, protocols, dataset notes, or a draft. Trace claims to source files, distinguish configured and recorded run values, and identify the missing details that affect interpretation or reproducibility. Use for evidence-based methods writing across computational and experimental studies.
---

# Methods and Experiments writer

Read `/input/task.md` and `/input/case.json` (or the local case materials). Use the requested language, structure, and deliverables. Let `SKILL_DIR` be the directory containing this `SKILL.md` (usually `/skills/weekly-skill` in Harbor; never assume `cwd == SKILL_DIR`). When a platform provides `case.json`, carry `case_id` and every `output_contract` field through to top-level keys and `outputs` in `result.json`. For a wording-only edit with settled facts, edit the supplied prose directly and still emit `result.json` when delivering a platform case.

## Establish the evidence

1. Run `run_case.py --stage prepare` once to write the initial case checkpoint and scan the materials. Read `scan_report.md` and reopen relevant source files. Each ledger row has an evidence ID and a locator. Text/log locators use `path:line`, config locators use `path#/key`, PDFs use `path#page=N:LN`, and Office files use `path#pN` or `path#sheetN:RN`. Read surrounding context when a row contains only a value or excerpt.
2. Check which runs, datasets and code revisions the reported experiment refers to. Distinguish code defaults, config values, run records and author statements. A log that explicitly records an override establishes the value for that logged execution. Keep the before and after values with their own sources. If the link to the reported result is unknown, ask for the run log or checkpoint that establishes it. Preserve unexplained disagreements and ask for the record that settles them. Follow any case-specific instruction to retain both readings and obtain an author decision.
3. The scanner extracts `.docx`, `.xlsx`, `.jsonl`, `.csv`/`.tsv` (including vertical `parameter, value, unit` tables), `.pdf` (via PyMuPDF, `pypdf`, `pdftotext`, or `pdfminer`) into `<work>/extracted/`, and explicit physical/experimental measurements (`°C`, `MPa`, `mol/L`, `pH`, `h^-1`, `kV`, `mA`, `p < ...`, `XRD`/`BET`). Append missed facts with `scripts/add_evidence.py`: text uses `--line`; PDF uses `--page` and a verbatim `--quote`, with page-local lines and character offsets computed by the script. PDF reading, evidence and auditing share the source-hash-keyed cache indexed by `extracted/pdf_index.json`; use `pdf_sources.py --page N` to inspect its numbered lines. Read [PDF evidence and source scope](references/pdf_and_scope.md) when the inputs include papers or corrections. For scanned PDFs with no text layer, preserve any OCR conversion and its page mapping as secondary evidence, or record unreadable material as an open gap; `--extra-text` alone does not establish a verified PDF anchor.

## Draft and review

Write in the order the reader needs to understand and repeat the study. Use the six topics in [the outline](templates/section_outline.md) as an applicability checklist. For example, a numerical simulation usually needs its initial and boundary conditions, numerical scheme, discretization, stopping criterion and validation. A training study typically needs split design, model selection, and comparable evaluation conditions. Use headings, tables and numbered steps where they improve readability or the task asks for them.

Place each `[E####]` after the claim it supports, before the sentence ends. Mark computed values derived from cited operands with `[DERIVED from E####, ...]`. Check the parameter's identity, value, unit and scope. Two settings with the same value still require their own sources. Review nonnumeric statements against the original files, especially preprocessing, checkpoint selection, stopping rules, statistical decisions, and any claim about what a command or implementation actually does. A measured limitation requires evidence. An untested condition can be described as such when it matters.

Preserve the meaning of qualified values and coordinate settings. Cite a reagent's stated minimum purity with its inequality. For a numerical case, verify the velocity components in axis order and distinguish them from mesh dimensionality and boundary types. When a stated ratio disagrees with the value implied by its masses, cite both source values and explain the discrepancy before asking for confirmation.

For paper-derived comparisons, preserve the subject, population, metric, statistic, denominator, uncertainty and version. A full pool and a common comparison subset are different scopes; counts alone do not establish a contradiction. Read supplied corrections and supplements before raising an author question. Apply each correction only to the statement or figure label it replaces, retaining the original and corrected evidence. A model-version citation cannot establish equal budgets, preprocessing or evaluation inputs. Keep detection probabilities distinct from physical error rates and other nearby metrics. Record verified scope with `--context` rather than relying on matching numbers.

Verify table cells, formula notation and plot labels on the original page when extraction drops layout. Keep an explicit page and panel reference for visually reviewed values and apply the [figure evidence workflow](references/pdf_and_scope.md#review-original-figure-and-table-layout). Check that the nearby evidence supports the conditions and comparison as well as the number.

Use a separate draft note for each material question. For export to the author question list, use this format on its own paragraph:

```markdown
**TO-CONFIRM [steps] — Checkpoint selection.** Which rule selected the reported checkpoint? Check the selection code and evaluation log.
```

The element key is one of `steps`, `setup`, `params`, `datasets`, `baselines`, `repro`, or `limitations`. Ask which specific record can establish the fact. The coverage report shows open questions alongside topics already covered. Numerical cases document their inputs and conditions, including initial and boundary conditions when applicable.

## Run the pipeline

In Harbor, respect the 64-request / 900s budget. Use the actual case mounted under `/input` and the output directory required by its task. `prepare` writes a `partial` `result.json` containing the case ID and contract fields before scanning. After writing the draft, `finalize` audits it, delivers the available outputs even when the audit blocks, and validates the delivery. Invoke the installed script with explicit paths:

```bash
python3 "$SKILL_DIR/scripts/run_case.py" --stage prepare --input /input --work /app/work --out /app/output
# Write /app/work/draft.md using the scanned evidence and original files.
python3 "$SKILL_DIR/scripts/run_case.py" --stage finalize --input /input --work /app/work --out /app/output
```

The audit blocks unsupported numbers, missing local citations, recognised parameter mismatches, inconsistent table rows, unknown evidence IDs, invalid cited PDF anchors and explicit scope/ratio mismatches. PDF checks establish page, span, value and source integrity; benchmark and scope rules check recognised expressions and reader-provided context. They do not establish arbitrary semantic entailment. Review `claim_scope.review` and the original source even when there are no blocking issues. Structural labels, author-year citations, scientific unit exponents (`h^-1`), instrument models (`ASAP 2460`), hyphenated model identifiers and properly sourced `[DERIVED]` claims remain supported. Coverage adapts to ML training, `numerical simulation`, and `experimental` studies; confirm study-specific content by reading the draft and report. If `case.json` identifies the exact log files behind the reported result, its optional `reported_run_logs` list avoids a redundant run-link question.

The output includes the section, parameter table, evidence map, coverage report, author questions, reproducibility checklist, change log, audit reports, manifest and `result.json`. `execution.stage`, `completed_stages` and `issues` record progress, blocked audit items and runtime exceptions. Exit 1 means a partial delivery with unresolved audit or validation issues. Exit 2 means a runtime failure whose stage and exception are recorded when the output directory is writable. Read `result.json` and the delivered `audit.json` to resolve the issue, then rerun `finalize`. For a delivery-only recheck, use `--stage validate`.

The result remains `partial` for checkpoints, missing contract values or attachments, a blocked audit, or an audit whose draft, evidence or cited PDF hash no longer matches. `finalize` and `validate` check these bindings, and `validate` reopens cited PDF anchors. Open author questions remain visible when the requested files are complete. An unresolved contract field is written as `null`. Pass `--only-contract` when the task requires only `result.json`. If the task requests Word, `--docx auto` uses the available renderer and reports missing preview tools.

When one evaluation request contains multiple cases, complete all cases in the same session with separate input/work/out directories. Use [the batch workflow](references/batch_workflow.md) and `run_batch.py` for sequential stage execution and persistent summaries. The runner does not write prose or call a model. A failed case leaves a partial checkpoint and does not prevent later cases from being attempted while budget remains. Apply the host's actual request/time/token limits to their stated scope; do not multiply a batch-wide limit by the number of cases.

See [writing rules](references/writing_rules.md) for source review and [the worked example](references/worked_example.md) for a logged override. Run `python3 "$SKILL_DIR/scripts/selftest.py"` to verify the pipeline.
