# Evidence audit

Use `--evidence-audit` when assembling a new run. It requires structured answers and measurements and records the requirement in `result.json`. Use `validate_result.py --evidence-audit` to apply the same checks to an older artifact. Archived free-text answers may need migration before they pass.

## Measurements

In a batch `reports_value` edge, keep the usual `metric`, `value` and `evidence`. Add an `observation` whose fields each have `value` and `raw`, with `paragraph_id` and an exact `context` when needed. Keep numeric conditions in those fields so the validator and the report can use them.

For example, if an evidence quote from `p7` reads `123 (19%) of 659 participants`:

```json
{
  "numerator": {"value": 123, "raw": "123", "context": "123 (19%) of 659 participants", "paragraph_id": "p7"},
  "denominator": {"value": 659, "raw": "659", "context": "123 (19%) of 659 participants", "paragraph_id": "p7"}
}
```

Use `population`, `group`, `comparator`, `outcome`, `timepoint`, `method` and `date` to distinguish measurements. If the denominator appears in a separate passage, cite excerpts that both state the denominator basis. Select a narrow `context` in each excerpt with the group name and exactly one count. Percentages alongside the count are allowed. Use `basis_raw` on the count field when the passage phrases the same basis differently, such as “follow-up form was completed” and “completed follow-up form”. For intervals, anchor `effect_type`, `estimate`, `interval_type` and `interval` to their common expression. Keep the original `1·59` in `raw`, with numeric `1.59` in `value`. A qualified value such as an upper bound needs a matching `operator` next to the number. Use `dispersion` and `dispersion_type` for spreads, and use the interval fields when the authors give a confidence interval.

## Answers and limitations

Provide arrays named `claims` and `limitations` in each batch query. The answer and its support list are generated from the claims.

```json
{
  "id": "Q1",
  "question": "What does the paper report for this group?",
  "query": "reports",
  "node": "N:group",
  "claims": [{"kind": "observation", "edge": "E:result", "citations": [{"item": "E:result", "paragraph_id": "p7"}]}],
  "limitations": [{"reason": "out_of_scope", "statement": "Other populations were outside this analysis.", "blocking": false}]
}
```

Each citation identifies an exact excerpt on a returned graph item. Add `source_id` or `quote` when the item and paragraph are ambiguous. Claim kinds are `observation`, `path`, `quote`, and `interpretation`. Use observations or direct quotations for numbers. Interpretations are labelled for human review because verifying the cited passage alone cannot establish semantic entailment. When information is absent, use the query's `not_reported` result with a reason. Limitation reasons include `not_reported`, `unreadable`, `insufficient_evidence`, `out_of_scope`, and `source_discrepancy`. A blocking limitation goes into `unresolvable`.

Use batch `paths` with `routes: [{"src":"N:a","dst":"N:b","edge_type":"derives"}]` for multiple directed routes. The optional edge type filters traversal. In each `path` claim, select the zero-based `route` and cite every ordered edge. For a single `path` query omit `route`. On a planned question in `scope.json`, `requires_path: true` requires an ordered path claim and `required_observation_fields` specifies fields the cited observations must cover.

Use `claim_kind` to distinguish `observed`, `derived`, `approximation`, `author_interpretation`, `conjecture` and `unconfirmed`. Use `derives` from a premise or intermediate step to its result, `requires` from a claim to its condition, and `interpreted_as` from an observation to its interpretation. A `contradicts` edge has `conflict: {"comparison":"the exact endpoint or claim","evidence_a":{...},"evidence_b":{...}}`; both distinct excerpts must also be on that edge. An unconfirmed feature belongs in the limitations or in an `unconfirmed` claim.

## Review a PDF page or crop

Inspect extraction diagnostics for task-critical symbols, table rows and figure captions. A page that mentions a figure may be different from the page with the caption.

```bash
python3 "$SKILL_DIR/scripts/pdf_region.py" render --pdf PAPER.pdf --source SOURCE_ID --page 31 --printed-page 30 --id figure25 --label "Figure 25 caption" --out-dir WORK/pdf-reviews
python3 "$SKILL_DIR/scripts/pdf_region.py" record --review WORK/pdf-reviews/figure25.json --transcription WORK/checked-caption.txt
```

Inspect the PNG before writing the transcription. Optionally pass `--dpi` and `--region X Y WIDTH HEIGHT` in pixels at that DPI. `--page` is the one-based PDF page. Record the printed page separately. The review stores both hashes and the pixel coordinates. When an extracted symbol or cell is damaged, keep the original excerpt in graph evidence and use `visual_id` and `paragraph_id` on the affected observation field. Evidence can also carry `visual_id` to link the reviewed figure caption or formula. Assembly copies reviewed images into `pdf-evidence/` beside the result.
