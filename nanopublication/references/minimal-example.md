# Local acceptance on a synthetic passage

From the directory containing `SKILL.md`, run this command with Python 3.8 or later. Replace the output path with a new directory outside the Skill. Relative paths are resolved from the launch directory.

```sh
python -B -X utf8 scripts/np_acceptance.py --out "../nanopub-sample-run"
```

Use `python3` if that is your Python 3 command. The bundled [passage](../examples/text-case/passage.txt), [assertions](../examples/text-case/assertions.json), [case contract](../examples/text-case/case.json), and [answer fields](../examples/text-case/fields.json) double as editable input templates. The runner stages copies in the new directory and runs text extraction, assertion preflight, finalisation, and independent schema, evidence and contract validation. The sample uses the Python standard library. YAML drafts require PyYAML. PDF extraction uses an available backend such as PyMuPDF, Poppler's `pdftotext`, pypdf or pdfplumber.

Review `commands.json` for each command's argument list, working directory, exit code and combined output log. A nonzero stage stops the runner and preserves its logs. The expected sample has four zero exit codes, a successful `bundle/result.json`, an answer referencing `A1`, and a quote whose end-exclusive locator slices the same sentence from `text.txt`. Inspect `finalise.json`, `validation.json` and `bundle/report.md` for details. This run covers the synthetic text and JSON path. Each actual delivery needs its own source, scope, fidelity and contract review with the [normal workflow](../SKILL.md).
