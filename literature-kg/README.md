# literature-kg

Build, align, query, export, and validate an evidence-backed cross-paper knowledge graph from research papers in JSON, JSONL, Markdown, plain text, or JATS XML. Every node, edge, alignment decision, and query answer is anchored to exact verbatim quotes with `(source_id, paragraph_id)` provenance.

> **Dependencies**: Python 3.9+ standard library only (zero external `pip` packages required).

## Directory Structure

```text
SKILL.md                       Agent workflow, evidence rules, and extraction checklist
references/
  competition.md               Harbor / Reading 15 input conventions, quotas, and budgets
  schema.md                    Node/edge/evidence schema and relation catalogue
  evidence-rules.md            Verbatim quote, attribution, and T1–T4 alignment rules
  queries.md                   10 graph query operations, batch mode, and honest negatives
  output-contract.md           result.json fields, contract rules, and validation codes
scripts/
  kg_common.py                 Shared I/O, normalization, schema enums, quote/number helpers
  result_contract.py           JSON Schema & Harbor output_contract resolver
  inspect_inputs.py            Phase A: corpus inventory, paragraph store, sources, scope scaffold
  find_paragraphs.py           Budget-friendly corpus overview, regex search, full-paragraph read
  graph_op.py                  Single & batch graph editing with upfront quote/enum verification
  align_candidates.py          Deterministic cross-paper candidate finder (alias/acronym/token)
  apply_alignment.py           Merge/keep-separate/uncertain engine + conflict & incremental diff
  query_kg.py                  10 replayable graph queries + batch execution + honest negatives
  assemble_result.py           Builds result.json (with contract aliases) and kg_report.md
  validate_result.py           Strict E01–E09 validator + query replay + validation.json
  export_graph.py              GraphML / JSON / Cypher / Mermaid / DOT exporter
examples/
  minimal.md                   End-to-end two-paper synthetic walkthrough and sample output
  incremental.md               Incremental graph update walkthrough (--base-graph / --incremental-out)
references/
  benchmark.md                 Synthetic baseline vs Skill comparison and reproducibility command
tests/
  test_literature_kg.py        Regression test suite
  fixtures/benchmark/cases.json Synthetic benchmark fixtures (non-official)
scripts/
  run_benchmark.py             Reproducible baseline vs Skill benchmark runner
GITHUB_URL.txt                 Public repository URL
```

## Quick Start

Set `SKILL_DIR` to this directory and `KG_WORK` (default `/app/work`) to your working directory:

```bash
python3 "$SKILL_DIR/scripts/inspect_inputs.py" --profile competition --input /input --work /app/work
python3 "$SKILL_DIR/scripts/find_paragraphs.py" --para-dir /app/work/paragraphs --overview
python3 "$SKILL_DIR/scripts/graph_op.py" batch --graph /app/work/graph.draft.json --para-dir /app/work/paragraphs --spec /app/work/batch.json
python3 "$SKILL_DIR/scripts/align_candidates.py" --graph /app/work/graph.draft.json --out /app/work/align_candidates.json
python3 "$SKILL_DIR/scripts/apply_alignment.py" --graph /app/work/graph.draft.json --alignment /app/work/alignment.json --para-dir /app/work/paragraphs --out /app/work/graph.aligned.json
python3 "$SKILL_DIR/scripts/query_kg.py" --graph /app/work/graph.aligned.json --batch /app/work/queries_spec.json --out-dir /app/work/queries
python3 "$SKILL_DIR/scripts/assemble_result.py" --work /app/work --out /app/output/result.json --status success
python3 "$SKILL_DIR/scripts/validate_result.py" --result /app/output/result.json --paragraphs /app/work/paragraphs --case /input/case.json --json-out /app/work/validation.json
```

## Key Guarantees

- **Strict Evidence Grounding**: `graph_op.py` and `validate_result.py` enforce exact verbatim substrings in the paragraph store, propagate input `page` numbers (`page_source: "input"`), reject `cooccurrence_only`, and verify that `reports_value` numbers appear in their cited quotes.
- **Source Isolation & Honest Attribution**: Each paper keeps separate source-local nodes until explicitly aligned; `reports_value` edges are never merged across papers; `author` vs `cited` vs `background` attribution is preserved.
- **Cross-Paper Alignment Audit**: `align_candidates.py` surfaces exact aliases, acronyms (`GNN` ↔ `Graph Neural Network`), containment, Jaccard, CJK bigrams, and cross-type matches with embedded context; `apply_alignment.py` guards against unflagged numeric conflicts and merge-induced self-loops.
- **Replayable Queries & Honest Negatives**: `validate_result.py` replays every query against the output graph and supports `--verified-empty` and `--not-reported` findings under `status: "success"`.
- **Harbor Contract Compatibility**: Supports `output_contract` as list, `{required: [...]}`, full JSON Schema, or field map, auto-synthesizing standard aliases (`result`, `evidence`, `uncertainty`, `changes`, `answers`) and emitting `kg_report.md` and `validation.json`.

## Scope, Limitations & Failure Handling

- **In scope**: Paragraph-level scientific corpora in JSON, JSONL, Markdown, plain text, or JATS XML (1–N papers, English or CJK).
- **Known limitations**:
  - Raw scanned/binary PDFs without an external OCR text extraction layer are not supported.
  - Numeric values visible solely inside raster figure pixels (not in captions/text/tables) cannot be extracted and should be marked `--not-reported`.
  - Cross-paper entity identity (`merge` vs `keep_separate`) still requires LLM judgment on T1–T4; deterministic scripts supply candidates and enforce audit rules.
- **Failure handling**: Missing or unreadable files are flagged in `sources.json` and `input_inventory.json`; unquoted edits fail fast with closest-verbatim hints; single-item errors in `query_kg.py --batch` write structured error records without aborting valid queries; unanswerable tasks produce a schema-valid `partial` or `not_determinable` bundle.

## Common Validation Errors & Fixes (`E01`–`E09`)

| Code | Cause | Fix |
|---|---|---|
| `E01` | Missing/invalid contract field, blank/undeclared type, or invalid query status | Check `contract.json`, pass valid `NODE_TYPES`/`EDGE_TYPES` (or declare `custom_type: <name>` in `change_log.json`), and supply `answer` + reason for `not_reported`. |
| `E02` | Quote not an exact substring, or `reports_value.value` not grounded in quote | Re-read full text via `find_paragraphs.py --id <pid>`, copy exact substring (including punctuation/math), and verify exact number/unit in quote. |
| `E03` | `(source_id, paragraph_id)` missing from paragraph store | Run `find_paragraphs.py --overview` to check canonical `source_id` and paragraph IDs. |
| `E04` | Missing evidence or forbidden `cooccurrence_only` | Attach ≥1 `direct` or `indirect` quote; never use `cooccurrence_only`. |
| `E05` | Source mismatch, cross-paper `reports_value`, or `query by_source` leakage | Keep `reports_value` single-source; ensure `first_seen`/`sources` match attached evidence. |
| `E06` | Broken node endpoint, `support` mismatch, or query replay mismatch | Run `graph_op.py check`, rerun `query_kg.py` on the final `graph.aligned.json`, and ensure `--support` lists returned item IDs. |
| `E07` | `merge` without `merge_basis`, `keep_separate` without `reason`, or `merged_from` leakage | Fix `alignment.json` and rerun `apply_alignment.py`. |
| `E08` | Duplicate node/edge/source/query IDs | Deduplicate IDs or omit `--id` to let `graph_op.py` generate stable unique IDs. |
| `E09` | `page` modified or fabricated when paragraph has no input `page` | Omit `page` unless supplied by the paragraph store (`page_source: "input"`). |

## Changelog & Maintenance

- **v2.4.0**: Added `find_paragraphs.py --tables [--json]` HTML/Markdown table parser (expanding `rowspan`/`colspan` and emitting exact `verbatim_row` quotes); added `resourceId`, split-block ID disambiguation (`#2`), `document_title`, and table/caption/equation `section_path` fallbacks in `inspect_inputs.py`; configured UTF-8 stdout/stderr in `kg_common.py` for Windows GBK consoles; upgraded numeric grounding for LaTeX `\sim`/`\%`, `−`, `mean ± SD`, ranges (`40-60`), and approximations (`>90`); added optional `uncertainty` on `reports_value` and `--overwrite-fields` on `batch --upsert`; suppressed IUPAC locant number false positives (`poly-4-vinylpyridine`) in `validate_result.py`; escaped `|` in `kg_report.md` Markdown tables; and documented single-paper fast path and `search` matching scope.
- **v2.3.0**: Added `find_paragraphs.py --dump [--start N] [--limit M] [--out]` for sequential full-paper reading; added `quote_start`/`quote_end` anchor slicing and `--snap-verbatim` ligature/smart-quote/whitespace snapping in `graph_op.py`; added `query_kg.py --probe` and actionable `--support` error hints; added multi-format `export_graph.py --format a,b --out-dir` (`all`); added optional `canonical_name` override on merge and expanded `keep_separate` relations in `apply_alignment.py`; recognized `v1.1`-style version numbers in `value_grounded_in_quotes`; fixed direct low-confidence edge uncertainty labeling and enriched Incremental Update reporting in `assemble_result.py`; auto-set `min_queries: 3` in `scope.json` under `--profile competition`.
- **v2.2.0**: Fixed hyphenated numbers (`CIFAR-10`) and Unicode scientific notation (`10⁻⁹` ↔ `1e-9`) in numeric grounding, stripped `As reported by <DOI>: ` prefix before checking definition numbers, preserved historical `alignment_summary` across incremental updates and upgraded `cited` → `author` definitions on merge, skipped already-decided pairs and short-acronym substring noise in `align_candidates.py`, prioritized `support` evidence quotes in `kg_report.md`, added `reports_value` labels in Mermaid/DOT, added multi-ID `find_paragraphs.py --id a,b`, and mapped nested `sections` trees onto `blocks` for `pdfparse/v1` JSON inputs.
- **v2.1.0**: Fixed `value_grounded_in_quotes` whole-token numeric matching, paper-title `section_path` leakage, synthetic JSON ID cross-file deduplication, `sys.dont_write_bytecode = True` across all scripts, fault-tolerant `query_kg.py --batch`, explicit `custom_type: <name>` validation, and added synthetic gain benchmark (`scripts/run_benchmark.py`).
- **v2.0.0**: Fixed `{"required": [...]}` contract resolution, added `graph_op.py batch`/CRUD, upgraded JATS `<table-wrap>`/`<fig>`/`<alternatives>`, added acronym/cross-type/CJK alignment, `search` & undirected `path` queries, honest `--verified-empty`/`--not-reported`, and `kg_report.md` + `validation.json`.
- **v1.0.0**: Initial `literature-kg` release.

Run the full regression suite and synthetic benchmark from this directory:

```bash
python3 -B -m unittest discover -s tests -v
python3 -B scripts/run_benchmark.py
```

Keep `SKILL.md`, `references/*.md`, and `validate_result.py` synchronized whenever modifying schema fields or query operations.
