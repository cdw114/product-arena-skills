# Interrupted passages and trial comparisons

Copy separate source spans after reviewing the sentence on the PDF pages. Explain the intervening material in `continuation_note`. Every fragment belongs to the same source text supplied to the builder. The checker proves source locations and order. Reading is required to establish that the spans support one proposition.

```json
{"id":"A1","text":"Radiological outcomes were not collected.","claim_type":"limitation","subject":"Radiological outcomes","predicate":"were not","object":"collected","confidence":"high","evidence":{"relation":"direct","fragments":[{"quote":"Radiological outcomes were","locator":{"page":8}},{"quote":"not collected.","locator":{"page":9}}],"continuation_note":"Reviewed the sentence across the intervening figure caption."}}
```

For trial prose that reports `events (percent%) of total patients ...`, add `result_binding` to a single comparison assertion. Preserve both source arm clauses and the effect clause in the assertion text. This allows the checker to verify each group separately and reject swapped values. Use strings to preserve printed precision, replacing the numerical middle dot with a decimal point in structured numeric fields. Keep source quotation characters unchanged. Preserve the printed measure name, such as `rate ratio`, when describing the effect.

```json
{"arms":[{"label":"higher dose corticosteroids","events":"123","total":"659","percent":"19","evidence":{"quote":"123 (19%) of 659 patients allocated to higher dose corticosteroids"}},{"label":"usual care","events":"75","total":"613","percent":"12","evidence":{"quote":"75 (12%) of 613 patients allocated to usual care"}}],"effect":{"measure":"rate ratio","estimate":"1.59","level":"95","lower":"1.20","upper":"2.10","p":"0.0012","evidence":{"quote":"rate ratio 1·59 [95% CI 1·20–2·10]; p=0·0012"}}}
```

Place this object under `result_binding`. Its sub-evidence receives independent locators during finalisation. The supported prose shape is explicit above. For results expressed in tables, retain `locator.table` and located header evidence for each selected cell. For other reporting formats, retain located clauses with their labels and review any unresolved binding before completion.

Extraction metadata contains `text_sha256`, the offset convention and page-level diagnostics. Diagnostic examples use page-local character offsets. Assertion locators use character offsets into the complete unchanged extracted text, including page markers. Private-use characters remain visible for review. `pages_reviewed` records explicitly reviewed pages and `pages_cited` records evidence pages. A batch summary is generated from each delivered `result.json`.
