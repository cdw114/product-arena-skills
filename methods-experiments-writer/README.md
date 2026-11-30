# methods-experiments-writer

Turns scattered research materials into a Methods and Experiments section where every
number traces to a file, source conflicts are kept instead of silently resolved, and
gaps are handed back to the author as answerable questions.

Version **1.1.0**. `python3 scripts/selftest.py` is the bundled pipeline regression entry
point (positive run, negative run, contract check, resource budget). A successful static
check is not a behavioral validation or a platform score.

---

## What problem it solves

A methods section is usually written last, from memory, out of materials that disagree
with each other. The failure is always the same shape: a fluent paragraph containing a
value nobody can locate, a dataset version that moved, and a baseline that quietly got a
different budget. Reviewers cannot check it, and a reader cannot re-run it.

This skill makes the pipeline explicit:

```
materials ──scan──> evidence ledger (one row per fact, with a locator)
                          │
                          ├──> you draft, citing [E0001] as you go
                          │
                          └──> audit: every number sourced? table agrees? six elements?
                                        │
                                        └──> deliverables + result.json
```

Three properties do the work:

1. **Nothing enters the prose without a locator.** The audit tokenises the finished draft
   and checks each number against the ledger row its own paragraph cites. A number with no
   row is an error, not a warning.
2. **Disagreement survives.** When a config says `0.01` and the log says `0.1`, both rows
   are kept. Explicit runtime overrides and source corrections apply to their documented
   scope; unexplained disagreements remain open.
3. **Gaps are product, not failure.** A `TO-CONFIRM` block naming the file to open is the
   correct output when the materials are silent, and it is counted as such.

## Install

No install. Python 3.9+ standard library only, no network, no GPU.

```bash
cp -r methods-experiments-writer ~/.agents/skills/        # or wherever your harness looks
```

Optional, each detected at run time and each degrading to a recorded note:

| package | used for | without it |
|---|---|---|
| `PyYAML` | real YAML config parsing | a built-in indentation reader handles nested maps, inline comments, inline lists, and block lists; flow maps fall back to line scanning |
| `python-docx` | a `.docx` deliverable | markdown only; `previews.notes` records it (reading `.docx` inputs uses stdlib `zipfile` + XML and needs no package) |
| `PyMuPDF` / `pypdf` / `pdftotext` / `pdfminer` | PDF text with page locators | the PDF is recorded as an unreadable gap; extract text yourself and use `--extra-text` |
| LibreOffice (`soffice`) | PDF/PNG preview of the docx | docx is still produced; no preview, and that is stated |

## Use

```bash
python3 "$SKILL_DIR/scripts/run_case.py" --stage prepare --input /input --work /app/work --out /app/output
# read /app/work/scan_report.md; optionally verify and append missed facts:
# python3 "$SKILL_DIR/scripts/add_evidence.py" --input /input --work /app/work --file ... --line ... --name ... --value ...
# draft into /app/work/draft.md citing [E####]
python3 "$SKILL_DIR/scripts/run_case.py" --stage finalize --input /input --work /app/work --out /app/output
```

Minimal invocation on the bundled toy case (`examples/input/` with `materials/train-log.txt`):

```bash
python3 scripts/selftest.py --keep ./selftest_out
# Each run is kept in a unique mew-selftest-* directory under selftest_out.
```

### Command reference

`run_case.py` handles the normal case workflow. `--stage prepare` writes the initial
checkpoint before the scan. `--stage finalize` audits the written draft and emits the
delivery, including blocking audit details. `--stage validate` checks required values and
declared files on disk, audit hashes and cited PDF anchors. All stages accept `--input`, `--work` and `--out`. `--docx` and
`--only-contract` are passed to the emitter. `prepare` also accepts `--extra-text`.
Runtime failures leave a partial result with the failed stage and exception.

The low-level commands below remain available. An emitter checkpoint with an empty work
directory reads the original case controls directly. Audit reports contain the draft
and evidence hashes plus cited PDF hashes, which the emitter checks before accepting an audit.

For papers, use [PDF evidence and source scope](references/pdf_and_scope.md). The shared
page cache is indexed by `work/extracted/pdf_index.json`; its key includes the relative
filename and source SHA-256. Inspect it with `pdf_sources.py --input ... --work ...
--file paper.pdf --page N`. Append PDF facts with `add_evidence.py --page N --quote
"verbatim source passage" --name ... --value ...`; text/log inputs retain `--line`.
The script assigns page-local lines and character offsets. Optional `--context` records
subject, population, metric, statistic, attribution, correction relationships and ratios.

For multiple cases in one model session, follow [the batch workflow](references/batch_workflow.md).
`run_batch.py --spec batch.json --stage prepare|finalize|validate --out batch-summary`
runs a mechanical stage sequentially, preserves per-invocation logs and updates JSON/Markdown
summaries after each case. Drafting remains the model's work. A failed case does not stop
later cases while budget remains. Script timeouts do not meter model requests or drafting time.

`scan_case.py`

| flag | default | meaning |
|---|---|---|
| `--input` | `/input` | case directory: `case.json`, `task.md`, and the materials |
| `--work` | `/app/work` | where the ledger and reports go |
| `--extra-text` | – | a text file you extracted yourself (e.g. PDF text), merged as prose evidence |
| `--max-files` | `400` | stop after this many material files |

`audit_draft.py`

| flag | default | meaning |
|---|---|---|
| `--draft` | required | the markdown to check |
| `--input` | scan inventory | original sources used for PDF provenance checks |
| `--work` | `/app/work` | reads `evidence.json`, writes `audit.json` / `audit.md` |
| `--strict` | off | exit 1 when a number is unsourced or a table row disagrees |
| `--language` | detected | `zh` or `en`, for the report wording |

`emit_outputs.py`

| flag | default | meaning |
|---|---|---|
| `--input` | `/input` | read `case.json` for `output_contract` |
| `--work` | `/app/work` | ledger, audit, optional `output_plan.json` |
| `--out` | `/app/output` | where deliverables and `result.json` are written |
| `--docx` | `auto` | `auto` builds docx + preview when the image supports it; `none` skips |
| `--only-contract` | off | write `result.json` only, without extra deliverable files |
| `--checkpoint` | off | emit an honest `partial` `result.json` before `draft.md` exists |

## What it outputs

`result.json` carries `case_id` and **every field the case's `output_contract` names**
(both at the top level and under `outputs`, including JSON-Schema or list contracts and
native fields like `sources` or `status`), plus the fields the task asks of any writing skill:

| field | content |
|---|---|
| `outputs` | one entry per contract field, filled with the deliverable text |
| `field_manifest` | which deliverable backed each contract field |
| `fact_source_map` | every ledger row: fact, value, locator, confidence |
| `version_and_boundaries` | counts, conflicts, audit verdict, limitations of the run |
| `sources` | input files with class, size and SHA-256 |
| `uncertainty` | gaps, conflicts, assumptions — each with `resolve_by` |
| `change_log` | what the run did, in order, plus revisions the audit forced |
| `status` / `status_detail` | `success` / `partial` / `failed`, and why |

Alongside it: the section, the parameter table (md + csv), the evidence map, the coverage
report, the question list (md + json), the reproducibility checklist and a manifest with
SHA-256 for every file.

## Design notes

**Why a ledger and not a template.** A template produces a section that is complete in
shape and empty in content — the paragraph on "datasets" exists, and says nothing a reader
can use. The ledger inverts the order: extract first, then write only what the extraction
supports. Coverage is then a property of the materials plus the questions asked, not of
the template.

**Config and run values.** When a log explicitly documents an override, the reports retain
the configured value and the value recorded for the logged execution. The author question
asks which run produced the result if that link is still missing. Unexplained disagreements
remain in the conflict list with both sources.

**Citation locality.** The numeric scan handles hard-wrapped paragraphs and table rows.
For recognised scalar claims, the audit also checks the nearby citation against the named
parameter and its scope. The writer reviews the surrounding source for all claims.

**Why numbers that label structure are masked.** Section numbers, ordered-list markers,
figures, citation brackets, versions and timestamps are all digits. Masking them is what
lets `unsourced_numbers: 0` mean something.

## Limits

- Rule-based extraction. It finds things that look like parameters; it does not know what
  the experiment means. `confidence: low` rows are prose and are not numbers.
- PDF anchors and explicit ratio/benchmark rules establish only their stated invariants.
  They cannot prove arbitrary semantic entailment, comparison fairness or scientific validity.
  Review `claim_scope.review`, source context and correction scope separately.
- A config default is not evidence of what ran. Only a log line or the author is.
- Coverage is keyword-based and can be satisfied superficially. Treat it as a floor.
- Splits, seeds and preprocessing are the most-missing facts in real materials, so expect
  several `TO-CONFIRM` blocks. That is the correct output.

## Maintaining it

- Adding a parameter vocabulary entry: `scripts/mew_lib.py`, `PARAM_VOCAB`.
- Adding an extraction rule: `scripts/scan_case.py`, one `add_*_rows` function per file
  class. Every rule must set a `source_locator`; a row without one is a bug.
- Adding a coverage element or piece: `scripts/audit_draft.py`, `ELEMENT_SPECS`. Both
  Chinese and English patterns are required, because cases arrive in both.
- Run `python3 scripts/selftest.py` to check numeric provenance, same-valued parameters,
  explicit overrides, unanswered author questions, bilingual contracts and simulation coverage.
