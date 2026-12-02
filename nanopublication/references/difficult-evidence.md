# Interrupted passages and trial comparisons

Copy separate source spans after reviewing the sentence on the PDF pages. Explain the intervening material in `continuation_note`. Every fragment belongs to the same source text supplied to the builder. The checker proves source locations and order. Reading is required to establish that the spans support one proposition.

```json
{"id":"A1","text":"Radiological outcomes were not collected.","claim_type":"limitation","subject":"Radiological outcomes","predicate":"were not","object":"collected","confidence":"high","evidence":{"relation":"direct","fragments":[{"quote":"Radiological outcomes were","locator":{"page":8}},{"quote":"not collected.","locator":{"page":9}}],"continuation_note":"Reviewed the sentence across the intervening figure caption."}}
```

For trial prose that reports `events (percent%) of total patients ...`, add `result_binding` to a single comparison assertion. Keep the group and its numbers together in the assertion text. Use the source clause or the label-and-value format below. This allows the checker to verify each group separately and reject swapped values. Use strings to preserve printed precision, replacing the numerical middle dot with a decimal point in structured numeric fields. Keep source quotation characters unchanged. Preserve the printed measure name, such as `rate ratio`, when describing the effect.

```json
{"arms":[{"label":"higher dose corticosteroids","events":"123","total":"659","percent":"19","evidence":{"quote":"123 (19%) of 659 patients allocated to higher dose corticosteroids"}},{"label":"usual care","events":"75","total":"613","percent":"12","evidence":{"quote":"75 (12%) of 613 patients allocated to usual care"}}],"effect":{"measure":"rate ratio","estimate":"1.59","level":"95","lower":"1.20","upper":"2.10","p":"0.0012","evidence":{"quote":"rate ratio 1·59 [95% CI 1·20–2·10]; p=0·0012"}}}
```

Place this object under `result_binding`. Its sub-evidence receives independent locators during finalisation. For values without printed denominators, omit `total` unless the arm's located clause or column header gives it. Omit `p` when the cited effect gives only an estimate and confidence interval.

For an unlabeled comparison such as `64 [10%] vs 37 [6%]`, verify the mapping against the located table row. Use the whole row as each arm's evidence and select the corresponding column. Use the same row and the effect column for an effect reported in that table. Supply the located printed header as supporting evidence. The checker verifies one outcome row, distinct comparator columns, the order of values in the source, and the group/value pairs in the assertion. Format the pairs explicitly.

```text
Pneumonia: higher dose steroids: 64 (10%) versus usual care: 37 (6%), absolute difference 3.7% [95% CI 0.7–6.6].
```

For stacked cell extraction the row quote can read `Pneumonia\n64 (10%)\n37 (6%)\n3·7% (0·7 to 6·6)`. The arm locator's table entry can use `{"row":"Pneumonia","column":"Higher dose steroids (n=659)","headers":["","Higher dose steroids (n=659)","Usual care (n=613)","Absolute difference (95% CI)"]}`. The located header can span multiple source lines. The empty first heading matches the row label position. When a reported value needs source context the citations must retain both the comparison and its scope.

For a visually confirmed spacing glyph, preserve the verbatim quote and record the specific character replacement. On the quote `41\uF0A0±2 μas` use `{"start":2,"end":3,"original":"\uF0A0","replacement":" ","reason":"Verified spacing in the page image"}` in `evidence.normalization_edits`. These edits can replace private-use spacing glyphs with space or empty text. Use the located formula transcription for missing or changed mathematical symbols, including comparison signs. For an aligned OCR error, record `formula_evidence.source_edits` with the quote-relative `start` and `end`, exact `original` OCR text and `replacement` confirmed in the transcription. The PDF box locates the visual evidence.

Extraction metadata contains `text_sha256`, the offset convention and page-level diagnostics. Diagnostic examples use page-local character offsets. Assertion locators use character offsets into the complete unchanged extracted text, including page markers. Private-use characters remain visible for review. `pages_reviewed` records explicitly reviewed pages and `pages_cited` records evidence pages. A batch summary is generated from each delivered `result.json`.


## Column-major and wrapped tables

For independently reportable endpoint counts, add one claim per setting. Select the cell using `locator.table`. State the result and denominator together. Use a located caption, selected header, or controlling quote to establish a deadline. Preserve the start and boundary from the methods when the question depends on them. A Markdown brief can be checked with `np_validate.py result.json --text text.txt --brief brief.md`. Keep the claim IDs on the same line or table row as the rate. The check compares recognizable fractions and deadlines, including complementary counts. Inspect unrecognized wording and follow-up windows against the study yourself.

When extraction emits complete table columns one after another, set `locator.table.layout: column_lists` only when the printed headings give item counts. Attach a located quote of the complete header on the same page. Use the full printed heading in `column`. To cite one textual entry, use its printed label as `row` and quote that entry. To cite the complete column as a group, use the heading without its count as `row` and quote the full group. Comma-separated numeric lists can span several source lines. The checker compares each column's actual count to its heading and verifies the selected position. Mark the evidence unresolved if the layout cannot be verified.

For row-major tables with wrapped labels, locate the complete printed row including the wrapped label, and retain the verified column. Preserve fold markers, capitalization and spelling in the quote. The builder resolves discretionary word breaks on a separate search representation and keeps the raw offsets.

If the PDF stacks each row's cells on separate lines, quote the complete row through the last cell's lower error. An estimate with an upper error on one line and its negative lower error on the next can be checked in place. Use the header tier that distinguishes the data columns for `headers` and its matching support quote. If another tier supplies the interval level or units, anchor that tier separately. Check each column's width and value against the printed page when the text layer leaves an empty cell.
