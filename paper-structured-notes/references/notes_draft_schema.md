# notes_draft.json — the file the agent writes

`prepare.py` writes `/app/work/notes_draft.template.json` pre-populated with
every body section ID, figure hints, required task question IDs, and custom
contract keys. Copy and complete it into `/app/work/notes_draft.json`.

```json
{
  "language": "en",
  "run_status": {"status": "success", "reason": null},
  "paper_type": "mixed",

  "paper_card": {
    "research_question": {"value": "...", "source": "reported",
                          "evidence": [{"anchor": "p1:b4", "quote": "..."}]},
    "data":             {"value": "...", "source": "reported", "evidence": [...]},
    "method":           {"value": "...", "source": "reported", "evidence": [...]},
    "main_findings":    {"value": "...", "source": "reported", "evidence": [...]},
    "conclusion":       {"value": "...", "source": "reported", "evidence": [...]},
    "limitations":      {"value": null, "source": "not_reported"},
    "scope_conditions": {"value": "...", "source": "reported", "evidence": [...]},
    "open_questions":   {"value": "...", "source": "reported", "evidence": [...]}
  },

  "findings": [
    {
      "statement": "The treated films had higher tensile strength than the untreated films.",
      "conditions": "Same film thickness and crosshead speed",
      "comparison": "Untreated films",
      "metric": "Tensile strength",
      "value": 18,
      "unit": "% relative increase",
      "evidence": [{"anchor": "p4:b2", "quote": "tensile strength increased by 18% relative to untreated films"}],
      "review": "supported"
    }
  ],

  "sections": [
    {
      "sid": "s3.2",
      "purpose": "Introduce attention as the sole mixing mechanism.",
      "link_to_previous": "Solves the sequential-computation cost raised in §3.1.",
      "method": "Compute scaled dot-product attention across all token pairs.",
      "results": "Reaches 28.4 BLEU on WMT14 En-De.",
      "conclusion": "Attention replaces recurrence entirely.",
      "limitations": "",
      "figures": ["F2"],
      "not_reported": null,
      "evidence": [{"anchor": "p3:b5", "quote": "..."}]
    }
  ],

  "knowledge_points": [
    {"id": "KP-001", "term": "Self-attention", "aliases": ["intra-attention"],
     "type": "concept", "statement": "...", "conditions": "...",
     "related": ["KP-002"], "evidence": [{"anchor": "p3:b7", "quote": "..."}]}
  ],

  "answers": [
    {"qid": "Q1", "question": "What replaces recurrence?",
     "answer": "...", "evidence": [{"anchor": "p2:b1", "quote": "..."}]}
  ],

  "case_outputs": {},
  "case_output_reasons": {},
  "uncertainty": ["Figure 3 was a raster image; the axis values could not be read."],
  "extraction_notes": ["Skeleton used the PDF outline."],
  "change_log": ["v1: initial notes", "v2: added §5.4 after re-reading p.8"]
}
```

## Field-by-field

| key | type | rules |
|---|---|---|
| `language` | string | optional `"zh"` \| `"en"`; auto-detected from task/notes if omitted |
| `run_status.status` | string | `success` \| `partial` \| `cannot_determine` \| `refused`. Validator downgrades `success` to `partial` on failed checks; never upgrades. |
| `run_status.reason` | string\|null | required when status is not `success` |
| `paper_card.*` | object | all eight fields from `field_dictionary.md`; each with `value`, `source`, `evidence` |
| `paper_card.*.source` | enum | `reported` \| `not_reported` \| `uncertain` \| `conflicting` |
| `sections[].sid` | string | must exist in `skeleton.json` (private `_title_hint`/`_pages_hint` scaffold keys are stripped on build) |
| `sections[].evidence` | array | matched excerpt(s); for missing expectations record `not_reported` |
| `findings[].value` | number\|string | when `review: "supported"`, numeric value must appear in the cited matched evidence |
| `knowledge_points[].id` | string | unique; `KP-001` style |
| `knowledge_points[].aliases` | array | absorbs synonyms and abbreviations to prevent duplicate terms |
| `answers[].qid` | string | exact task `qid` when provided, else `Q1`, `Q2`… |
| `case_outputs` | object | custom fields declared in `case.json.output_contract` (nested or dotted paths) |
| `case_output_reasons` | object | `{path: reason}` when a required `case_outputs` value is `null` |
| `uncertainty` | array | list of strings noting anything a human must confirm |

## Refusal draft

```json
{"run_status":{"status":"refused","reason":"PDF is a scan and OCR is unavailable"}}
```

Run validation even when extraction produced no skeleton (`prepare --checkpoint /app/output` does this automatically). It writes the three output files and exits with code 2.

## Quantities and visual source review

For a quantitative answer or finding, retain its structured value. Multiple values
use `quantities`, each with `metric`, `value`, `unit`, and its own
`evidence: [{anchor, quote}]`. Include point estimate and CI endpoints separately.
For a table quantity add `source_row` and `source_column` with the exact
source labels, and quote the value's row plus the header. Keep population,
comparison direction and statistic type in the claim. A value must occur in its
matched quote. Unrelated values elsewhere in a source block do not support it.

Save original task questions in case.json before preparation. The generated work
questions.json is a retained task manifest. Preserve it while repairing drafts.

Formula questions use top-level `formula_checks` as documented in
[source review](source_review.md).
A confirmed record includes qid, anchor, equation_id, source_transcription,
used_transcription and the absolute image_path of the inspected page.
Record every used equation and footnote condition separately. Matching records
support traceability; mathematical interpretation still requires visual review.

Top-level `source_discrepancies` contains objects with `description` and
`evidence` from at least two distinct source blocks or two separate complete sentences in one block. Both descriptions stay
visible in notes.md and result.json.

## Claim readback

For difficult or unresolved interpretations, add a top-level `claim_reviews`
entry with `claim` (the specific claim under review), `basis` (what connects
the source to the claim, or the missing link), `review` (`confirmed` or
`unresolved`), and `evidence` (decisive block quotes). For example:

```json
{
  "claim": "The coated specimen was compared with the polished reference.",
  "basis": "The results paragraph identifies the polished reference as the comparator for the coating test.",
  "review": "confirmed",
  "evidence": [{"anchor": "p4:b2", "quote": "We compared the coated specimen with the polished reference"}]
}
```

Existing drafts may omit the array. Validation verifies the quotes, retains
the records in `result.json`, and sends unresolved interpretations to the
partial result and the notes. The reviewer supplies the source reasoning.

For easily confused prose estimates, add a `measurement_binding` object to
the review. Its `source_condition` is the original condition label for the
claim, and `source_measurement` is the original estimate with its uncertainty
and unit as a single literal fragment, for example `2.4 ± 0.1 s`. Supply one
matched excerpt that contains both fragments and describes that result alone.
Use one such record per estimate. The validator checks the fragments within
each quote against the source block, retaining whole condition labels and the
printed unit's case (for example, `mM` versus `mm`). Interpret ranges, compare multi-result passages and review
conversions against the full source yourself. For tables, continue using the
structured row and column binding on quantities.

For arithmetic derived from source values, put the calculation and its result in the statement or answer, explicitly mark the result as calculated, and use `quantities` for the separately quoted source operands. A new derived result is absent from the source and cannot be cited as a reported value. Leave `formula_checks` empty for ordinary arithmetic; this field is for transcribing an equation printed in the source.
