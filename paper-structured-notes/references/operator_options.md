# Operator options

- Standalone with no task questions: `python -B scripts/run.py extract PAPER WORK`,
  then draft against the extracted skeleton and validate without case/task
  arguments. Input formats include PDF, Markdown, TXT, JSON/JSONL, and JATS XML.
- With task questions, retain the full original list in `case.json` before
  preparing (for example, `{"case_id":"case01","questions":[{"qid":"01-Q1","question":"..."}]}`).
  If prose extraction missed questions, use draft `required_questions` with
  their original IDs. Use a separate case, work and output for each paper. An
  incorrect primary selection can be repaired using `prepare --pdf PAPER`.
- Use `inspect WORK --page N`, `--block BID`, `--tables`, `--figures` or
  `--search TERM` and `locate WORK QUOTE` for targeted reads. Use these when
  `sections.md` is truncated. Check `extract_report.json` when headings are
  missing. The coverage ratio counts content-bearing sections discovered by
  extraction; it excludes metadata, back matter and empty containers.
- On Harbor with default input files, pass `--work /app/work --checkpoint /app/output`
  to `prepare`. For explicit paths, including Windows, prefer the commands in
  SKILL.md. The flag form of validation accepts `--work`, `--out`,
  `--case-json` and `--task-md`.
- For a scan, try `--force-ocr` if available. Python 3.9+ powers the core
  workflow. PDF extraction tries PyMuPDF then pdfplumber, pypdf/PyPDF2 or
  pdftotext. See [troubleshooting](troubleshooting.md) for recovery.
- For custom case fields, see [output contract](output_contract.md). Record
  `null` and the reason in `case_output_reasons` for unavailable required
  fields. For an unreported question, use `not_reported` or `cannot_determine`
  with the reason and any supporting evidence.
