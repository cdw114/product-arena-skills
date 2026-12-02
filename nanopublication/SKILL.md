---
name: nanopublication
description: Extract atomic scientific claims from supplied papers or passages when the task calls for nanopublications, quote-backed claim-evidence pairs, or provenance-aware claim graphs. Produces verifiable source locators and machine-readable JSON, with optional TriG.
metadata:
  version: "13"
---

# Nanopublication

Read the case and task in `/input`. Draft in `/app/work`; deliver to `/app/output`. Set `SKILL_DIR` to this directory.

## Extract and draft

```sh
python3 "$SKILL_DIR/scripts/np_extract.py" <source> --out text.txt --meta meta.json
```

Use `--pages` for physical PDF pages. Check `pages_without_text` and `page_diagnostics`; verify suspect layout, glyphs and formulas against the image. Keep offsets, set `pages_read` in `meta.json`, and mark unread or unverifiable items unresolved. For OCR or fragments see [difficult evidence](references/difficult-evidence.md).

Draft [assertions](references/field-dictionary.md) with stable IDs and short quotes. If one fact could change alone, split it: one ID per arm count (even if equal) or distinct omission. Keep joint endpoint criteria together. At the claim limit prioritize facts needed for answers and edges. Preserve endpoint, denominator, window, units, precision, uncertainty and attribution. Ground inferences in an acyclic chain with rationale; use `not_reported` for absences in reviewed material.

Read each subject, predicate and object together without the prose gloss. Compare that statement with the evidence for the identity of the measured quantity, the direction of the relation and the author’s degree of certainty. Repeat this check on the exported graph.

Cite methods in the answer: units and reuse across settings, endpoint start, criterion and boundary. For separate endpoints include apparatus and collection details relevant to combining tests.

For a source-reported trial comparison with arm counts and a joint effect, use the [result binding](references/difficult-evidence.md) when drafting. Locate each arm’s label, events, denominator and the reported effect interval before finalising the comparison.

When adjacent experiments report the same metric, bind the named dataset or task to its section heading or methods sentence. Match that scope in both the claim and the answer, including when a figure from the next experiment interrupts a paragraph across pages.

For the same N units with binary successes a and b, net gain is a−b; A-only successes range from max(0,a−b) to min(a,N−b). Apply per stratum. Distinguish a forced count from knowing which units changed. Paired uncertainty needs joint data or justified bounds.

When a requested derived quantity uses a bounded input, propagate both ends of its interval through the operation. Keep open endpoints open, state any unbounded side and check the denominator's sign or zero crossing before taking a ratio. Carry the resulting range into the answer and brief.

Quote table rows; locate every cell used, including separate estimate and uncertainty columns, with its full header path. Use `supporting_evidence` for a second cell. Verify caption and footnotes. Use `context_only: true` for backdrop and `controlling_quote` for restrictions. Keep group deadlines and individual observation cutoffs distinct throughout.

Give [relations](references/controlled-vocabulary.md) a quote and point from the supporting or limiting claim to its target. For improved precision, link the revised estimate to the baseline with `refines`; use the source's precision statement as edge evidence. Quantify the change in interval width or half-width separately from any change in point estimate. Significance with shared observations needs covariance-aware uncertainty or a source comparison.

## Build the bundle

```sh
python3 "$SKILL_DIR/scripts/np_build.py" finalise \
  --assertions assertions.yaml --text text.txt --text-meta meta.json \
  --case /input/case.json --out /app/output --status partial --log finalise-01.json
```

Pass `--doc`, `--relations` or `--unresolved` when available. Use `preflight` for draft shape, `locate` for disputed spans and a fresh log per build. Fill `fields.json` per the contract, citing claim IDs per answer. Review `report.md` against the source for scope and precision, including bounds in ratios and notes. Rerun with `--fields fields.json --status success` after review. Incomplete work stays partial.

For TriG run `np_build.py trig --assertions /app/output/result.json --text text.txt --case /input/case.json --out /app/output/nanopubs.trig`. Check `rdf_parse`; compare IDs, edge direction, quotes and physical locations with JSON. If `not_run`, use an RDF parser or report unverified. Cite IDs on relevant brief lines. After final edits run `np_validate.py /app/output/result.json --text text.txt --case /input/case.json`; this checks adjacent `report.md`. Pass other briefs via `--brief`.

See the [extended workflow](references/extended-workflow.md) for recovery and batches and the [operator routes](AGENTS.md) for resumption.
