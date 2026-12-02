# Extraction and update options

## PDF extraction

The default PDF extractor uses installed `pdftotext -raw` or falls back to `pypdf`. If word spacing or column order is damaged, try `--pdf-extractor pypdf` or `--pdf-extractor pdftotext-layout` with a fresh WORK directory. Read the selected engine, raw pages and numeric-line coverage under `WORK/pdf-extraction/`. Anchor quotes to the selected extraction. For empty or image-only pages, obtain readable page-labelled text before using them as evidence. If flattened index text alters formulas, inspect `WORK/jats-verification/` when available. See [evidence audit](evidence-audit.md) for recording reviewed PDF regions and distinguishing ambiguous cell assignments.

## Graph updates

Batch specs support symbolic `ref` handles, flat `source`/`paragraph`/`quote` shorthand, `quote_start`/`quote_end` anchors and optional `uncertainty` on `reports_value`. Batch upsert appends evidence and fills empty definitions unless `--overwrite-fields` is passed. Use explicit node/edge update and deletion commands for targeted edits. Check the updated graph with the chosen paragraph directory.

Review whole passages for scope, qualifiers and negation before joining claims. Record incompatible comparable values as conflicts, and use `apply_alignment.py --allow-conflict` only for a documented conflict. For changes to a prior corpus, use `--base-graph` and `--incremental-out` as shown in the [incremental example](../examples/incremental.md).
