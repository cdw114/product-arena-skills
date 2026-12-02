---
name: methods-experiments-writer
description: Draft, revise, or audit a research Methods, Experimental Setup, or 方法与实验 section from code, configurations, logs, protocols, dataset notes, papers, or a draft. Trace claims to their sources, distinguish configured and recorded values, and identify what is missing for reproducibility.
---

# Methods and Experiments writer

Read the task, contract and sources. For wording-only edits, edit directly and provide the required manifest.

For labeled excerpts supplied inline, cite their original labels. If a deliverable uses numbered evidence IDs instead, include an explicit mapping from each ID to its source label or file locator.

Set `SKILL_DIR` to this skill's directory. In Harbor use the actual input/output paths and the 64-request / 900-second budget.

```bash
python3 "$SKILL_DIR/scripts/run_case.py" --stage prepare --input /input --work /app/work --out /app/output
# Use scan_report.md and original sources to write /app/work/draft.md.
python3 "$SKILL_DIR/scripts/run_case.py" --stage finalize --input /input --work /app/work --out /app/output
```

- Link each result to its run, dataset and revision. Distinguish defaults, configuration and observed settings. Apply logged overrides to their recorded run. If its identity is unclear, retain both values and ask for the linking record.
- Cover steps, setup, parameters, datasets, baselines, reproducibility and limitations. See the [outline](templates/section_outline.md). Distinguish reported findings from what you verified or reran. Link gaps to the steps they prevent.
- For measurement claims, read both the estimate and the input definitions. Cite the component, joint inputs and documented sensitivities separately. Verify exclusivity explicitly.
- Bind each value and unit to its parameter, run or comparison. Preserve headers, estimator, population and denominator. Check base value, multiplier, effective value and paired endpoints against the same passage across files.
- Match attribution across text, tables, appendices and summaries. Report confounded differences as observations. State fixed-input assumptions and cite completed matching controls for causes. Pass separate authored files as `--companion PATH` to finalize.
- Cite `[E####]` before punctuation and `[DERIVED from E####, ...]` for calculations. Add evidence with `scripts/add_evidence.py` and the [PDF and scope guide](references/pdf_and_scope.md). Put questions on their own paragraph, e.g. `**TO-CONFIRM [steps] — Checkpoint selection.** Which rule did the log record?` Keys are `steps`, `setup`, `params`, `datasets`, `baselines`, `repro`, and `limitations`.

Resolve audit findings against the sources. Check measurement roles in context. List the requested files and case ID in `result.json`. Run `--stage validate` on the exact delivery directory. Fix any `execution.issues` before delivery.

Read [operations](references/operations.md) for optional inputs, output switches and status details, [batch workflow](references/batch_workflow.md) for multiple cases, or [AGENTS.md](AGENTS.md) for maintenance and handoff.
