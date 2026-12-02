# Extended workflow


Answer the reading task with independently checkable claims. Use the supplied material as the source of evidence. Follow the requested pages, topics and output contract. A general summary or translation uses its own workflow.

See the [operator routes](../AGENTS.md) and use the [handoff template](../docs/state/HANDOFF.md) when resuming work. Outside the evaluator, keep case drafts, logs and outputs in a separate work directory outside the shared Skill.

## Read and extract

1. Read the task, the output contract and the actual material. In the evaluator, read `/input/case.json` and `/input/task.md`, use `/app/work` for drafts and write the bundle to `/app/output`. For a supplied PDF or passage outside the evaluator, use the user's paths. Set `SKILL_DIR` to the directory containing this file.
2. Run `python3 "$SKILL_DIR/scripts/np_extract.py" <material> --out text.txt --meta meta.json`. If the task specifies a page range, add `--pages 2,4-6` using physical PDF pages. Keep this text as the reference for quotes and offsets. Check `pages_without_text` even when extraction returns usable text. If you can OCR those pages, verify the OCR against the image and rerun with `--ocr-text 4=page4.txt` for each recovered page. The file must contain just that page's UTF-8 OCR text. The result records `ocr_pages`, and claims citing those pages have confidence at most medium. Pass `--text-meta meta.json` to the builder so it can report missing pages or a failed extraction.
3. Inspect `page_diagnostics` for affected pages and verify suspicious glyphs or reading order against the PDF image. Keep the extraction unchanged. Unknown private-use glyphs need visual review. Record verified spacing corrections as quote-relative `normalization_edits` and preserve the original quote.
4. For a batch, persist every supplied task and case descriptor before reading the first paper. Reload these inputs after a context reset. If a supplied task cannot be recovered, record the affected case as partial and continue the other cases.
5. Read the in-scope material and draft `assertions.yaml` or JSON. Copy each quote from the extracted text. Write `doc.json` from metadata printed in the source when available. Use [the field dictionary](field-dictionary.md) for field shapes and [the controlled vocabulary](controlled-vocabulary.md) for categories and relation directions.

## Write and verify claims

Use unique assertion IDs such as `A1`, `A2` and relation IDs such as `R1`, `R2`. Keep IDs stable during revisions. When splitting a claim, keep its ID with the part that retains its original meaning, give added claims unused IDs, and update their affected citations. Gaps are allowed. `claim_type` accepts `observation, definition, method, result, interpretation, limitation, hypothesis, question, other`. `narrative_role` accepts `background, gap, objective, method, result, conclusion, limitation, future_work, other`. Run `np_build.py preflight --assertions assertions.yaml --relations relations.json --case case.json` on the first draft to check schema fields, enums and relation targets before locating evidence. Omit `--relations` when unused.

For a sentence interrupted by a sidebar, caption or page break, use `evidence.fragments` and a `continuation_note` after checking the source continuation. Each fragment has its own verbatim `quote` and optional locator hints. The builder fills `evidence.quote` and `locator` from the first fragment for compatibility and preserves all fragments in the report and TriG. Their order and exact offsets are validated. Run `np_build.py locate --text text.txt --fragments evidence.json` with the draft evidence object to inspect the spans before building. Read [difficult evidence](difficult-evidence.md) for the fragment and trial-result formats.


When the PDF text layer drops a radical, fraction or exponent, preserve the original text quote and its offset. Inspect the printed formula and add `formula_evidence` with its physical `page`, `bbox` in PDF points from the top-left, and exact `transcription`. Use that transcription in the claim object and statement. The checker verifies the page and consistency of the record. Reading the printed formula requires visual review.

Keep `locator.table` on table claims. Quote the full row and attach the whole printed header as located supporting evidence for a vertical or merged header. Use `headers` for the verified columns in printed order, with an empty first label if the row-label column is unlabeled. Use the column-list format in [difficult evidence](difficult-evidence.md) for counted columns read vertically. Identify repeated row labels with `row_occurrence`. A table locator that cannot be verified fails the check. If the text layer cannot identify the cell, inspect the page image and record the unresolved evidence issue. Preserve the experimental split when a claim names training, validation or test data.

For each question, record which claim IDs answer it and which requested items remain unresolved. Use the supplied question IDs in structured answers. If the task lists questions outside case.json, keep an equivalent local case descriptor with a questions list for coverage validation. Before finalising, read each answer alongside its cited clauses. Cite the anchored figure or table used by that claim. Keep its label in the quote or record its verified locator. Check the direction of the effect, comparison sign, population, baseline, and uncertainty in the submitted answer as well as in the assertions. Record explicit scope in `qualifiers` when the source establishes it. For a cautious claim, keep the same strength in translation, for example `unlikely` as “不太可能”. Record the physical pages actually reviewed in `meta.json` under `pages_read`. The bundle exposes these as `pages_reviewed` and separately records `pages_cited`. The extractor's `pages_with_text` is only a text-layer inventory. Use `numeric_convention: middle_dot_decimal` for a visually verified decimal convention in a numeric result. Formula multiplication retains its printed meaning.

- Give each claim one independently checkable proposition. Split independent coordinated statements and individual links in a causal chain. Keep the comparison, scope and units with the result they qualify. Preserve negation, hedging, authorship and vague quantifiers. Keep printed numeric precision and units. Use a quoted string for a magnitude with significant trailing zeros or other formatting to preserve.
- Use the smallest passage or reviewed set of fragments that establishes the claim. Include enough context to resolve pronouns and comparisons. Use a separate located `controlling_quote` if another sentence supplies a necessary limit. For body-level data, use the body passage. Put matching abstract wording in `supporting_evidence`. When sources disagree, preserve both spans, mark the conflict and explain how it limits the answer.
- Match each value to its entity, metric and experimental conditions. For example, if a sentence gives Group A 28.4 BLEU and Group B 24.1 BLEU, extract one result per group and cite the clause that establishes it. For tables, quote the source row and use the printed row and column labels in `locator.table`. The checker can use Markdown or fixed-layout text with separated columns. If a cell is blank or the text layer misaligns columns, verify against the original table and record ambiguity where the cell cannot be established. For figures, record `locator.figure` and locate the caption or accompanying text.
- Use `direct` for claims stated in the material. Use `inferred` for deductions with an explicit rationale and an acyclic chain of claim IDs grounded in direct evidence. Use `not_reported` only for a task item absent from the reviewed scope. Its quote is empty and its offset is null. Use unresolved reason `not_extracted` for an omitted reported item, `not_verified` for unread or unverified material, and `text_quality` for a source-text defect that prevents verification. Use `supplement_unavailable` with a detail for supplementary material outside the supplied files. Set `review_required: true` for evidence needed by a requested conclusion. A documented text-quality or optional verification limitation may use `review_required: false` when the delivered claims have independent evidence. Keep reported `associated with` wording and its association strength. Date names and time-unit variants are normalized by the checker.
- Provide page, paragraph, sentence or adjacent `prefix`/`suffix` hints when the same wording appears more than once. The builder searches across presentation ligatures, soft hyphens and wrapped words, then stores the exact original source slice and offsets, retaining PDF line breaks. If several matches survive, review the candidates. If the quote cannot be located, correct the draft from the source or keep the item in `unresolved`. A location failure supplies no premises for a deduction.
- Add relations when requested or needed to express a supported connection. Each edge requires a quote and two existing claim IDs. When an abstract restates an identical body claim, keep one assertion plus supplementary evidence. Keep distinct claims for different populations, conditions or metrics.

An overall pattern and a subgroup ranking can differ in truth even when the source joins them with “with”. Give them separate IDs. Keep the metric with its rank when it defines the rank. Read each edge with the full text of both endpoints. An exception to the overall pattern qualifies that claim alone. `Q2_atomic` flags some compound phrasing, and other phrasing still requires review.

A lower-bounded numerator divided by a known positive denominator gives a lower bound on the ratio. Preserve whether the bound is strict or inclusive. If the ratio matters, cite both premises, show the calculation and round in a direction that preserves the bound. The answer checks flag some unsupported conversions to point values and ratios. Check wording and arithmetic in answers and report notes against the source before delivery.

When estimates share observations, a difference in central values and a change in interval width describe different quantities. To report the significance of a difference, cite the authors' comparison or use an uncertainty for the difference that accounts for covariance. Combining marginal errors in quadrature requires established independence or zero covariance. Keep each data combination with its own estimate, and distinguish the authors' stated precision from your arithmetic.

A draft claim can use flat quote and locator fields. The builder will nest them under `evidence`.

```yaml
- id: A1
  text: Group A scored 28.4 BLEU on the English-to-German task.
  claim_type: result
  subject: Group A
  predicate: scored
  object: 28.4 BLEU
  qualifiers: {magnitude: 28.4, unit: BLEU, metric: BLEU, population: the English-to-German task}
  quote: "Group A scored 28.4 BLEU on the English-to-German task."
  locator: {page: 2, prefix: "Results."}
  relation: direct
  confidence: high
```

## Build the bundle

Save a partial bundle once useful evidence is available.

```sh
python3 "$SKILL_DIR/scripts/np_build.py" finalise \
  --assertions assertions.yaml --text text.txt --text-meta meta.json \
  --case /input/case.json --out /app/output --status partial --log /app/work/finalise-01.json
```

Pass `--doc doc.json`, `--relations relations.json` or `--unresolved unresolved.json` when you have them. Inspect a disputed quote with `np_build.py locate --text text.txt --quote "..." --page 2`. Omit `--page` to list candidates when its location is unknown.

Use a new `--log` path for each build. The complete JSON records the Skill version, source hashes, physical page scope and first-pass failures independently of console capture. Review the answers, claims and quotes in `report.md`. Check units, which entity each value describes, negation, uncertainty and conditions. The script detects common mismatches in numbers, unit pairs, parallel clauses and table cells. Review cases involving pronouns, distant context, multiple clauses, or other associations that require reading the passage. Fix the input drafts and rerun.

Write `fields.json` using the shape in the case's output contract. For prose, use `{"answer":"Group A scored 28.4 BLEU [A1]."}`. For per-question objects, link answers using the contract's evidence fields, for example `"claim_ids":["A1"]` when allowed. After reviewing the scope and evidence, rerun `finalise` with `--fields fields.json --status success`. Pending evidence, missing required fields, invalid claim references or failed checks keep the result partial. Use `--status partial` when work remains even if automated checks pass. When the source is unavailable, pass the extractor metadata and an empty assertion array to produce a failed result with a source diagnostic. Use `--unresolved` for gaps identified during reading. The builder writes one status to JSON, the report and CLI output.

| Output | Contents |
|---|---|
| `result.json` | Case ID, status, task fields, sources and the `nanopub` block |
| `assertions.json` | Assertions, relations and unresolved items |
| `assertions.md` | Claims with quotes and locators |
| `report.md` | Submitted answers in their original language, checks, scope and evidence |
| `nanopubs.trig` | Optional RDF export via `np_build.py trig --assertions /app/output/result.json --text text.txt --case /input/case.json --out /app/output/nanopubs.trig`. Export revalidates the evidence and case contract. An installed RDFLib also parses the serialization. The command reports that outcome in `rdf_parse`. If it reads `not_run`, use another available TriG reader or report parsing as unverified. Pass `--orcid` only for a known publication creator. |

Report pages and topics reviewed, any gaps and the OCR pages where applicable. For a separate structural and contract check, run `np_validate.py /app/output/result.json --text text.txt --case /input/case.json`. Without a case, pass `--schema "$SKILL_DIR/schemas/nanopub.schema.json"` to check the result schema.

If the same conclusion appears in a JSON answer and a reader-facing summary, verify the citations in both places. Cite the count claims next to reported rates and the method claims next to endpoint definitions. A shared denominator does not identify individual transitions; preserve any such uncertainty when interpreting marginal results.

For a requested inline TriG excerpt, a graph label does not supply the subject of its first triple. Write explicit subjects inside each graph, for example `ex:pubinfo { ex:unit dct:identifier "unit-1" . }`. Omit unknown RDF metadata. Include the directed edge itself as well as its statement ID. Link each provenance record to the claim and retain the supplied page and sentence identifiers. Character offsets require the actual extracted text. In JSON-LD use `{"@id":"ex:A1"}` for an IRI-valued endpoint unless its context coerces strings to `@id`. Inspect queried terms and graph contents after parsing.

When resuming after an edit, list the parser action in the handoff. If regeneration again returns `rdf_parse=not_run`, parse the new file with a local TriG reader before recording successful verification. If no reader is available, keep that specific check pending.

Use the [synthetic example](minimal-example.md) to check a local installation. The development checkout also includes regression tests. Run them with `python3 -B -m unittest discover -s "$SKILL_DIR/tests" -v`.

For a batch of cases, complete all requested cases in the same session and keep each case's drafts, metadata and outputs in its own directory. Build a final batch summary with `python3 "$SKILL_DIR/scripts/np_batch.py" <case1/result.json> <case2/result.json> <case3/result.json> --out batch_summary.json`. This reads status, question coverage, assertion counts and unresolved counts from the delivered JSON. Compare each answer with every requested subitem before reporting completion.
