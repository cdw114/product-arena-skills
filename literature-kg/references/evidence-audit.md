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

For a single comparative result with reported counts, use `numerator` and `comparator_numerator` on the same observation. Include `denominator` and `comparator_denominator` when both denominators are evidenced. Cite a separate group-named expression for each arm with its own count pair. Preserve randomisation denominators, completed follow-up, and outcome-record coverage as distinct observations when those populations differ. Record uncertain missing-data handling as a limitation. An approximate upper bound retains `≲` as its operator.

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

Each citation identifies an exact excerpt on a returned graph item. Add `source_id`, `quote`, or `visual_id` to disambiguate citations that share a paragraph. Claim kinds are `observation`, `path`, `quote`, and `interpretation`. Use observations or direct quotations for numbers. Interpretations are labelled for human review because verifying the cited passage alone cannot establish semantic entailment. When information is absent, use the query's `not_reported` result with a reason. Limitation reasons include `not_reported`, `unreadable`, `insufficient_evidence`, `out_of_scope`, and `source_discrepancy`. A blocking limitation goes into `unresolvable`.

Use batch `paths` with `routes: [{"src":"N:a","dst":"N:b","edge_type":"derives"}]` for multiple directed routes. The optional edge type filters traversal. Use `edge_ids` when a particular sequence must replay. In each `path` claim, select the zero-based `route` and cite every ordered edge. For a single `path` query omit `route`. Set `requires_path: true` to require a path claim and `required_observation_fields` to require field coverage. Use `min_visual_reviews` on questions that require original-page review. The audit counts distinct reviewed regions linked through the evidence of the question's claims. A render without a recorded transcription cannot count. Keep mandatory question constraints in `case.json` so they remain enforceable even if `scope.json` is edited.

Use `claim_kind` to distinguish `observed`, `derived`, `approximation`, `author_interpretation`, `conjecture` and `unconfirmed`. Use `derives` from a premise or intermediate step to its result, `requires` from a claim to its condition, and `interpreted_as` from an observation to its interpretation. A `contradicts` edge has `conflict: {"comparison":"the exact endpoint or claim","evidence_a":{...},"evidence_b":{...}}`; both distinct excerpts must also be on that edge. An unconfirmed feature belongs in the limitations or in an `unconfirmed` claim.

## Review a PDF page or crop

Inspect extraction diagnostics for task-critical symbols, table rows and figure captions. A page that mentions a figure may be different from the page with the caption.

```bash
python3 "$SKILL_DIR/scripts/pdf_region.py" render --pdf PAPER.pdf --source SOURCE_ID --page 31 --printed-page 30 --id figure25 --label "Figure 25 caption" --out-dir WORK/pdf-reviews
python3 "$SKILL_DIR/scripts/pdf_region.py" record --review WORK/pdf-reviews/figure25.json --transcription WORK/checked-caption.txt
```

Inspect the PNG before writing the transcription. Optionally pass `--dpi` and `--region X Y WIDTH HEIGHT` in pixels at that DPI. `--page` is the one-based PDF page. Record the printed page separately. The review stores both hashes and the pixel coordinates. When an extracted symbol or cell is damaged, keep the original excerpt in graph evidence and use `visual_id` and `paragraph_id` on the affected observation field. Evidence can also carry `visual_id` to link the reviewed figure caption or formula. Assembly copies reviewed images into `pdf-evidence/` beside the result.

For a wide or nested PDF table, inspect the relevant row and all levels of the column header on the same render. Include the date or row block and subgroup in the row or column label. Transcribe one line per audited cell in the form `row | column | raw`. On the field, set `table_cell: {"row": "...", "column": "..."}`, quote the complete line as `context`, and link its paragraph and visual review on both the field and its graph evidence. Check matching values cell by cell before flagging a source duplication. If prose and a table disagree, preserve their separately anchored claims and the exact endpoint being compared.

For a cell printed as `value ± dispersion`, put the whole expression in `table_cell.cell_raw` on both fields. Their `context` is the same `row | column | cell_raw` line. Each field's `raw` is its own component from that expression. Both fields must resolve to the same reviewed cell. Cite the original footnote for the dispersion type when the table supplies one. Set `requires_compound_cells: true` on a question to require this binding for its cited dispersion observations.

For text-layer evidence, a batch run with `--snap-verbatim` resolves unique quote and observation-context matches through ligatures, whitespace, and PDF word wraps. The stored `quote`, `raw`, and `context` retain the extracted text. This can rejoin a word broken by a wrap for matching purposes. Never join digits or infer missing words to repair an extraction; switch the extractor or review the original page.

For tasks that specify which papers an answer must use, put their exact source IDs in the question's optional required_sources list and provide source_id in each relevant claim citation. The audit checks sources supporting the assembled answer.

### Literal TeX percentages and physical page citations

If a source literally reads `The median error was \(7.25\%\) for Alloy A.`, a reports_value edge may use `"value":7.25, "unit":"%", "conditions":"Alloy A"`. Give each observation field its own object. Preserve the exact source markup in context. For a descriptive metric use observation.value. Use estimate only when an independently anchored effect_type is also specified. Here is valid JSON for the example:

```json
{"value":{"value":7.25,"raw":"7.25","context":"\\(7.25\\%\\) for Alloy A","paragraph_id":"p1"},"unit":{"value":"%","raw":"%","context":"\\(7.25\\%\\) for Alloy A","paragraph_id":"p1"}}
```

The raw percent character is an exact substring of the TeX source. Use an exact context containing the correct group and its number. A scalar observation.unit is invalid. To show page citations in the assembled answer, set `"include_page":true` on a quote claim. The renderer uses source_id and the actual page from indexed evidence. Markdown headings of the explicit form `Physical PDF page 4 – Results` supply this metadata. Unlabelled passages cannot produce a verified page citation.
