# Source review

Read the manuscript at the decisive location with enough neighboring context.
For long tables inspect the grouping label, header, row and any footnotes
together. A paragraph can name an entity and a nearby equation without giving
them the identity or relationship intended in your notes.

- **Identity.** Copy the source definition or grouped table label alongside the
  symbol. Distinguish what was measured, fitted, held fixed, derived or inferred.
  When authors distinguish a family name from the model used for study results,
  put both names and their relationship in the card's method field with the
  source quote. Preserve any stated exception and keep comparison variants
  tied to their own result or experiment. Validation can add an explicit
  family and default pair from a matched section citation when both source
  statements appear in the same block and the method is still generic. Read
  other formulations in context and write the relationship in the card directly.
- **Quantity.** Read back the estimate, error/bounds, unit, statistic and
  conditions as one result. Preserve the actual source-scale numeric values
  in structured `value` or `quantities` and cite the matched quotes containing
  them. For tables, include exact `source_row` and `source_column`. If the user
  needs a converted quantity, explain the operation and scale the uncertainty
  or transform the bounds where appropriate. Label the derived display value
  as a conversion and keep that calculation with its source values.
- **Comparison and mechanism.** Read the sentence that connects the claims
  and resolve references such as “the former” to the intended group. Check what
  was changed between groups, which two estimates the author compares, the
  actor or population driving the mechanism, and whether the author reports
  a cause, assumption, association, or inference.

Put the decisive source mapping in `claim_reviews` for difficult claims. Use
`review: "confirmed"` after the source readback, or `"unresolved"` with the
specific missing link in `basis`. Rewrite or qualify unsupported prose and
reflect gaps wherever the claim occurs. The validator checks record
completeness, matched quotes, and unresolved status. It relies on the author's
readback to determine scientific meaning.

For equations, run `python -B scripts/run.py render PAPER.pdf WORK/visual --pages 3,4`.
Inspect signs, superscripts, units, and footnotes. Record in `formula_checks`
each used equation with its `qid`, `anchor`, `equation_id`, matching
`source_transcription` and `used_transcription`, the absolute `image_path`
and `review: "confirmed"`. Include the reviewed transcription in the answer
and explain rearrangements separately. Render only affected pages for unclear
table extraction.

Preserve inconsistent source statements side by side. Use
`source_discrepancies` with a description and matched excerpts in distinct
blocks. Put ordinary extraction errors in extraction notes.
