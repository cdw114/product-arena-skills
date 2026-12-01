# Multiple cases in one execution session

Use this workflow when the task supplies several cases that must be completed together. Keep one model session and the host's actual budget scope. Do not reset the budget for each case or treat three separately launched model runs as one batch evaluation.

## Directories and batch specification

Give each case a separate `input`, `work` and `out` directory. Neither work nor output may overlap an input or another case's work/output. A summary directory is a sibling, not a parent of those case directories.

```json
{
  "cases": [
    {"case_id": "case-a", "input": "case-a/input", "work": "case-a/work", "out": "case-a/output"},
    {"case_id": "case-b", "input": "case-b/input", "work": "case-b/work", "out": "case-b/output"},
    {"case_id": "case-c", "input": "case-c/input", "work": "case-c/work", "out": "case-c/output"}
  ]
}
```

Paths resolve relative to the specification file. The actual case controls supply each result's case ID and contract; the optional specification ID labels a pending case. The runner rejects overlapping paths before processing any case.

## Complete all cases sequentially

1. Prepare the cases once. `run_batch.py --stage prepare` runs the mechanical preparation stages sequentially, with full scanner output in separate logs.
2. For the first case, inspect the source index and relevant pages, add verified evidence, write the entire draft and finalize it with `run_case.py --stage finalize`. Resolve concrete audit failures within the remaining budget. Record concise progress, completed outputs and unresolved questions in that case's work directory.
3. Repeat writing and finalization for the remaining cases in the same model session. Evidence IDs belong to their own case; never reuse a previous case's ledger, draft, correction decisions or citations. Read page ranges and relevant excerpts rather than dumping all papers into context. Finish each case's delivery before moving on.
4. At the end, use `run_batch.py --stage validate` to create an aggregate result covering every case. A middle-case failure must remain visible while later cases are still attempted when time remains. Deliver available outputs for a partial case; do not replace it with a success claim.

```bash
python "$SKILL_DIR/scripts/run_batch.py" --spec /app/batch.json --stage prepare --out /app/batch-summary
# The model writes and finalizes each case sequentially using run_case.py.
python "$SKILL_DIR/scripts/run_batch.py" --spec /app/batch.json --stage validate --out /app/batch-summary
```

The runner executes an existing pipeline stage; it does not generate drafts, call a model, spawn another agent or reconstruct missing material. `--stage finalize` is useful only after all listed cases already have drafts. It defaults to `--docx none` internally. Use per-case `run_case.py` if the task needs Word output.

Use `--spec` for the batch configuration and `--out` for the summary directory in both commands. `add_evidence.py --batch` accepts a facts file for one case. Check `--help` on the installed script when adapting a command to another shell.

## Persistence and budget boundaries

`batch_summary.json` and `batch_summary.md` enumerate every case before execution and update after each case. They record result status, execution stage, script wall time and individual result paths. Each invocation keeps uniquely named logs and a final summary snapshot under `logs/<run-id>/`; a later stage does not overwrite earlier logs.

When reporting multiple stages, read each stage's snapshot for its return codes and wall time. Before marking a case complete, check the case contract, attachment paths and any task-specific requirements alongside the recorded audit and the source review. After a draft or ledger edit, finalize again and validate the delivered copy.

`--timeout` limits one subprocess and `--total-timeout` limits the current batch stage; both default to 900 seconds. These limits do not include time spent reading, drafting or making model requests outside the runner. The host must enforce the actual evaluation's request/time/token ceilings across their stated scope. Record request counts and token use only from host measurements; unavailable values remain `null`. A 16,384-token response limit is not the same as a session's total token use.

Nonzero exits, launch failures and timeouts remain visible. A launch failure or timeout records a partial checkpoint so an old successful result is not reported as this stage's success. The runner continues with later cases while total time remains; cases reached after the total budget expires receive timeout/partial records without being launched. If writing a checkpoint itself fails, the batch summary records that failure too. A successful `prepare` means preparation completed and normally leaves a partial case result; it does not mean the writing task is finished.
