# Logged delivery validation

From the operator's run directory, copy [acceptance-case.json](../templates/acceptance-case.json) there and point it at the finalized case's input, work and output directories. Relative entries resolve from the spec file. Set `SKILL_DIR` to the full path of the installed skill and `EVIDENCE_DIR` to an operator-chosen directory separate from the input, work, output and shared skill. Finalization uses the normal [case workflow](../SKILL.md).

```bash
python3 -B "$SKILL_DIR/scripts/run_batch.py" --spec acceptance-case.json --stage validate --out "$EVIDENCE_DIR"
```

```powershell
python -B "$env:SKILL_DIR/scripts/run_batch.py" --spec acceptance-case.json --stage validate --out "$env:EVIDENCE_DIR"
```

Under the evidence directory, open `logs/<run-id>/batch_summary.json` for the recorded command arguments, working directory, case exit code and log path. `logs/<run-id>/case-1.log` contains combined output and can be empty on successful validation. The root `batch_summary.json` reflects the latest invocation. The wrapper exits `0` when every case stage exits `0`, or `1` when a case fails, including timeouts.

For acceptance, require case return code `0` and `out/result.json` with `status: success`. Check the task's required files, review `claim_scope.review` where present, and reopen the cited sources where automated checks need reading judgment. Validation checks delivery and audit bindings. Invalid bindings may update `result.json` to partial. After fixing the underlying draft or evidence, run `finalize` again before revalidating. The bundled self-test measures pipeline behavior with synthetic inputs.

To exercise the commands with the bundled sample, copy `examples/input/` to the run directory's `input/`, run `prepare` using the normal case command, copy `examples/reference/draft.md` to `work/draft.md`, then run `finalize` and the logged `validate` command. Inspect the delivered methods section and parameter table for both weight decay values and their separate evidence.
