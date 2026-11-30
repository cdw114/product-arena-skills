# Graph schema (v2)

Graph file: a single JSON object `{"nodes": [...], "edges": [...]}`. Scripts in `scripts/` read and write this; `assemble_result.py` embeds it in `result.json`.

New node IDs use the entity type, name, and source ID. New edge IDs use the endpoints, source, and claim qualifiers. Explicit IDs (`--id`) and existing IDs are preserved. In a merge, the first node keeps its ID and absorbed IDs move into `merged_from`.

## Node

| field | type | required | meaning |
|---|---|---|---|
| `id` | string | yes | Stable node ID |
| `type` | enum | yes | `researcher` `institution` `material` `method` `task` `model` `metric` `dataset` `conclusion` `condition` `other` |
| `canonical_name` | string | yes | Name as it appears in the *first* paper that mentions it; no invented names |
| `aliases` | string[] | yes (may be `[]`) | Other attested surface forms of this entity |
| `definition` | string | yes (may be `""`) | One-sentence paraphrase; **no unquoted numbers**; for cited-only facts start with `As reported by <source_id>: ` |
| `evidence` | evidence[] | yes, ≥1 | See below |
| `sources` | string[] | yes | Distinct `source_id`s over `evidence` (maintained automatically by scripts) |
| `first_seen` | string | yes | `source_id` of the survivor's initial evidence (must be one of `sources`) |
| `attribution` | enum | yes | `author` (paper's own claim) / `cited` (paper reports others' work) / `background` (generic) |
| `confidence` | enum | yes | `high` / `medium` / `low` |
| `merged_from` | string[] | when merged | IDs absorbed by alignment (must not remain in active `nodes`) |
| `merge_basis` | string[] | when merged | Subset of `same_explicit_name` `same_definition` `same_citation` `compatible_conditions` `class_instance_pattern` |
| `provenance` | object | auto | `{"extraction": "llm", "verified_by": "scripts/graph_op.py"}` |

## Edge

| field | type | required | meaning |
|---|---|---|---|
| `id` | string | yes | Stable edge ID |
| `type` | enum | yes | See relation catalogue |
| `src`, `dst` | node id | yes | Direction: `src` is the grammatical subject of the evidence sentence (`src != dst`) |
| `evidence` | evidence[] | yes, ≥1 | Verbatim evidence items |
| `conditions` | string | yes (may be `""`) | Paper-local conditions copied from context (sample, hyper-params, population). **Never combined across papers** |
| `metric`, `value`, `unit` | string/number | for `reports_value` | Use `--metric`, `--value`, optional `--unit`, and optional `--uncertainty`. `value` accepts single numbers, `mean ± SD`, numeric ranges (`40-60`), or approximations (`>90`, `~0.3`), and must be grounded in its cited quote(s) (LaTeX `\sim`/`\%` and Unicode `−` supported) |
| `evidence_strength` | enum | yes | `direct` / `indirect` (`cooccurrence_only` is forbidden) |
| `attribution` | enum | yes | `author` / `cited` / `background` |
| `confidence` | enum | yes | `high` / `medium` / `low` |
| `cross_paper` | bool | auto | `true` when evidence spans ≥2 `source_id`s |

## Evidence item

```json
{"source_id": "10.xxx/yyy", "paragraph_id": "pa-012", "quote": "verbatim text", "attribution": "author", "evidence_strength": "direct"}
```

- `source_id`: ID from the source registry. Use the paper that contains the quoted paragraph.
- `paragraph_id`: Paragraph ID in the store (`md:`, `jats:`, `json:`, or `txt:` when generated). `page` and `page_source: "input"` are propagated automatically when the input paragraph has a `page`.
- `quote`: Exact nonempty substring of the stored paragraph text, including its punctuation and whitespace.
- Inline math is linearized in paragraph text; copy it as-is, verify against `WORK/jats-verification/` if available, and log ambiguities in `uncertainties.json` with `reason: linearized_math`.
- **Batch shorthand, anchors & upsert**: In `graph_op.py batch`, nodes and edges may either provide an `evidence: [...]` array or flat shorthand (`"source"`, `"paragraph"`, `"quote"`). Instead of copying long verbatim strings manually, pass `"quote_start"` (and optional `"quote_end"`) to slice exact verbatim text from the paragraph store, or pass `--snap-verbatim` to snap minor ligature (`ﬁ`/`ﬂ`), smart-quote, dash, or whitespace differences to a unique verbatim substring. For HTML/Markdown tables, use `find_paragraphs.py --tables --out WORK/tables.json` and cite `verbatim_row` (or `quote_start`/`quote_end`). By default `--upsert` appends evidence and fills empty definitions; pass `--overwrite-fields` to overwrite existing node `definition`, `canonical_name`, `attribution`, and `confidence`. `assemble_result.py` automatically appends `third_party_report`, `low_confidence_edge`, and `indirect_evidence` items to `uncertainties`.
- **Variants vs family nodes**: When a paper reports numbers for specific model configurations (e.g., `Transformer (big)` vs `Transformer (base)`), attach `reports_value` edges to the specific variant node and keep shared architectural edges (`uses`, `evaluated_on`) on the family or variant node as appropriate.

## Relation catalogue

| type | direction | example |
|---|---|---|
| `uses` | method → data/model | "we fine-tune RoBERTa on SST-2" |
| `evaluated_on` | model/method → dataset | |
| `proposed_by` | method/model → researcher (or paper) | |
| `compared_with` | A → B (A is the subject) | |
| `outperforms` | A → B, **requires a direct comparison statement** | |
| `supports` | evidence/result → conclusion | |
| `contradicts` | A ↔ B (conflicting values) | also listed in `merge_conflicts` |
| `extends` | B → A (B extends A) | |
| `cites` | paper/node → paper/node | |
| `reports_value` | node → metric (with `value`, `conditions`) | paper-local, never merged |
| `measures` | metric/task → thing measured | |
| `instance_of` | specific model/sample → class node | used for generic terms across papers |
| `related_to` | any, requires evidence for the relationship | confidence `low` when inferred during alignment |
| `hypothesizes` | author → claim | future work / "may" statements, confidence `low` |

Add a custom node or edge type only when `task.md` explicitly requires it; pass `--allow-custom-type` to `graph_op.py` and record an entry in `change_log.json` containing `custom_type: <name>` (or `"custom_type": "<name>"`). Empty or undeclared types fail `E01`.
