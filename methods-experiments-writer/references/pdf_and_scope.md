# PDF evidence, corrections and numerical scope

Read this when the materials include papers, supplements or corrections. Use the supplied materials; do not search for answers or other runs during a blind test.

## Read the same page text that will be audited

`scan_case.py` and `pdf_sources.py` use the same page-preserving extraction backend. The canonical JSON cache key includes the full input-relative filename and source SHA-256. Chinese filenames and similarly named main/supplement/correction files therefore have separate caches. The source index is `<work>/extracted/pdf_index.json`; the flattened `.txt` files are reading aids, not PDF line-number authorities.

```bash
python "$SKILL_DIR/scripts/pdf_sources.py" --input /input --work /app/work --file paper.pdf --page 3
python "$SKILL_DIR/scripts/add_evidence.py" --input /input --work /app/work --file paper.pdf --page 3 --quote "The measured lifetime was 120 microseconds." --name measured_lifetime --value 120 --unit microseconds
```

`--page` is the physical PDF page, starting at 1, not the journal's printed page number. The quote must uniquely occur on that page. Whitespace and soft hyphens may normalize; punctuation, scientific symbols and signs are not silently repaired. Numeric matching accepts a complete numeric token, Unicode minus and standalone English number words from zero through twenty. It cannot turn a positive value into a negative one. If text extraction loses a sign, formula, subscript, table header or column order, inspect the original page and record the ambiguity. Do not invent an exact value from a curve.

The script computes `source_locator`, `source_sha256`, `page`, `line_start`, `line_end`, `quote_start` and `quote_end`. Character offsets are 0-based, inclusive/exclusive, in the cached page's raw text; the corresponding raw slice matches the quote after the stated normalization. A short repeated quote is rejected; extend it with the surrounding words. Do not manually append page numbers to locators or treat a successful substring match as proof of the claim's meaning.

Batch facts may be supplied with `--batch facts.json`, as a list or `{"facts": [...]}`. A PDF fact has `file`, `page`, `quote`, `name`, `value`, optional `unit` and optional `context`. All facts are checked before the ledger is saved. Repeating the same fact and locator reuses its evidence ID. Text/log facts retain `file` + `line` verification. Old PDF facts without a quote can be replayed only if their value resolves near their own page-local line; new PDF additions require page and quote.

If no PDF backend works or the PDF has no text layer, retain the extraction gap. Preserve any external conversion command, its output and page mapping. Text added with `--extra-text` supports claims about that secondary text, but it does not acquire an independently verified original-PDF page anchor.

## Review original figure and table layout

Open or render the relevant page at a readable scale. Check the row and column headers, axis direction, panel label, legend and units before transcribing a value. Classify each figure value as a printed label or an estimate read from the plotted coordinates. For an estimate, document the reading method and the precision supported by the axis. Preserve the source file, its SHA-256, the physical page, the panel or table and the exact row, column or plotted series in a source review note. Include the rendering command or a page crop when it helps reproduce the reading.

Register only text present in the page text layer as a PDF quote. A caption can establish a series, denominator or condition within its wording. Record a label or formula visible only in the page image in the source review, and point to the visual record from the affected claim or table. Describe the visual check separately from the script's text-anchor checks. For a formula with ambiguous extracted signs, subscripts or column order, verify the printed notation and cite the adjoining variable definitions for their stated meanings.

Compare prose, captions and plotted samples at their stated scope. If a timing boundary differs, record the unit, cadence and whether the endpoint is included in each source. Use the displayed sampling grid to explain which time points appear. A proposed link between two differently stated limits needs evidence from the evaluation protocol or the underlying records. When joining results across tables, use the identifiers actually shared. Matching time windows alone establish a time alignment. Claim-level attribution to one trial needs a trial identifier or equivalent documentation. Preserve each voltage sign and reference convention as reported, and check the circuit and sign convention before comparing magnitudes.

## Record what the number measures

Before drafting an important numerical comparison, establish:

- Subject and population: all attempted targets, originally reported successes, verified successes or a common comparison subset.
- Metric and statistic: detection probability versus physical error rate; mean versus median; best-performing baseline versus a typical baseline.
- Numerator and denominator: a success count over all attempts and a confirmed count over previously reported successes answer different questions.
- Uncertainty, unit and conditions: retain the stated interval/error, its definition and the aggregation protocol. Do not infer an averaging rule from a scalar alone.
- Version and attribution: distinguish author measurements, cited prior results, original wording and a supplied correction.

### Check measurement roles

Open the component definition and the paragraph, table header or protocol for the reported estimate. Confirm whether an input is defined on its own, included in one joint analysis, or documented as carrying sensitivity to a target. Describe a constraint as exclusive only if the source establishes that scope. Check the full set of fitted terms before attributing a reported estimate to one input or saying that a measurement constrains only one quantity.

For a claim where this distinction matters, annotate the cited evidence with source-checked `context.measurement_roles` in `add_evidence.py`. For example, a structural monitoring study might record:

```json
{
  "measurement_roles": {
    "component": "strain gauges",
    "joint_inputs": "strain gauges and laser displacement",
    "sensitivity": "strain gauges are most sensitive to local bending"
  }
}
```

Include `exclusive_constraint` only when the source explicitly supports it. Omit unknown fields and cite an additional evidence row if the source of the input definition differs from the source of the value. During finalize, the audit displays the cited claim, source locator and annotated roles together for human comparison. It gives a more specific review item for direct English assertions that the named component alone produced a joint estimate, or that it constrained only its documented sensitivity target. Other phrasings still receive source review. These items are nonblocking.

Pass these reader-verified annotations with `--context` (JSON object) or a batch fact's `context`:

```json
{
  "subject": "logical memory",
  "population": "the tested device and its physical-qubit benchmark",
  "metric": "lifetime ratio",
  "statistic": "ratio to the best physical qubit",
  "benchmark": "best",
  "source_role": "author",
  "version": "supplied corrected article",
  "scope_terms": ["最佳", "best physical qubit"],
  "forbidden_scope_terms": ["中位数", "median"],
  "uncertainty_eid": "E0012"
}
```

Use actual evidence IDs from the current case. `scope_terms` gives acceptable wording alternatives; absence produces a review item, since context may be in a heading. `forbidden_scope_terms` identifies explicitly incompatible nearby wording, not a list of terms that must never appear anywhere in the paper. Benchmark rules recognize common Chinese/English scalar comparisons. These rules have limited language coverage; human source review remains necessary.

For a reported ratio, `context.ratio` may reference `numerator` and `denominator` evidence IDs, with `scale: 1` for a fraction or `scale: 100` for a percentage. `relative_tolerance` defaults to 0.03 and may be set between 0 and 0.1 to reflect the source's rounding; do not increase tolerance to conceal a disagreement. A missing/nonnumeric operand, zero denominator or inconsistent ratio blocks the audit. Preserve cited operands and mark a computed value `[DERIVED from E####, E####]`; arithmetic agreement alone does not prove that the chosen operands measure the right population.

## Apply corrections at the scope they change

Check whether the supplied main PDF already incorporates the correction. If so, identify the earlier value from the amendment's account of the original report, and cite the revised main PDF for the current value.

Read supplied main text, supplementary methods and correction notices before asking the author to resolve a fact. Reopen the relevant source passage, not just a scanner excerpt.

A correction's context may carry `"source_role": "correction"` and `"supersedes": ["E0007"]`. Keep both evidence rows. Identify the same subject, population and metric on both; preserve the original version in a clearly labelled history note. The checker flags a cited superseded claim used as current when those scope fields match, and flags a replacement relationship across explicitly different scopes. A correction to a figure's axis label does not change an unrelated experimental result.

Do not create a replacement relationship merely because two numbers differ. A full evaluation pool and a common subset can both be valid; likewise, 24 confirmed successes among 40 attempts can coexist with 24 confirmed among 30 initially claimed successes. State each denominator. When version or counting rules still cannot reconcile a discrepancy, preserve both passages and ask a narrowly specified question. Do not recompute a missing category by subtraction unless the source establishes an exhaustive partition.

A software-version evidence row supports version identity. It does not establish equal inference budgets, shared input data, preprocessing, model-selection rules or fair comparison. Those claims need their own passage or an explicit limitation. Keep cited background results separate from author measurements even when the numbers match.

## Interpret the audit

`audit.json` contains `provenance` failures and `claim_scope.issues` (blocking), plus `claim_scope.review` (source review needed). `audit.md`, the evidence map and `result.json` preserve the scope annotations. Review items contribute to `needs_revision`; they do not turn missing semantic evidence into a proven fact.

The audit snapshots the draft, ledger and cited PDF hashes. Both emission and delivery validation reject a stale binding. Delivery validation also reopens cited PDF page/line/quote anchors, so an invalid page cannot pass simply because a previous output file exists. An older audit without the required PDF-source snapshot must be regenerated before a new successful delivery.

Zero blocking errors establishes that these checks passed. It is not a domain-level correctness score, a Harbor score, or evidence that a judge service is available.
