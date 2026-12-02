# Acceptance with retained evidence

From the case's run directory, use the same `work`, case manifest, and task brief used to produce the draft. `work` must contain `skeleton.json` and `notes_draft.json`. Set `SKILL_DIR` to the absolute path of the skill and select a fresh evidence directory outside the skill and original output directory.

```bash
python3 -B "$SKILL_DIR/scripts/verify_run.py" work ./acceptance --case input/case.json --task input/task.md
```

```powershell
python -B "$SKILL_DIR\scripts\verify_run.py" work .\acceptance --case input\case.json --task input\task.md
```

Omit `--task` when there is no separate task brief. For a standalone paper without required questions or a case contract, omit both flags. Paths are relative to the current run directory unless absolute paths are supplied. The evidence directory must not already exist.

The [replay tool](../scripts/verify_run.py) runs `run.py validate` on the retained draft, then `run.py check` on the replay output. `commands.json` records both argument lists, the working directory, and each command's exit status. See `validate.log` and `check.log` for combined output, and `output/` for the newly generated `result.json`, `notes.md`, and `validation.json`.

Replay exit `0` requires both commands to exit `0` and validation status `success`. Exit `1` means that at least one command failed or validation did not declare `success`. A valid `partial`, `cannot_determine`, or `refused` result stays available with its reason. A `validate` exit of `0` alone can accompany a partial result. Review warnings even on a `success` result, including any supplied question IDs with an explicit source gap. Keep the work directory available because the audit uses the retained skeleton path.

Compare heading order, quantitative claims and required answers with the paper. Review formula images and ambiguous table cells when applicable. The replay checks the retained draft against its skeleton and task contract. `run.py selftest` exercises synthetic regressions and reports skill maintenance results only.
