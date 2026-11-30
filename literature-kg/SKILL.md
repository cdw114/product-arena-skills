---
name: literature-kg
description: Build or update an evidence-backed knowledge graph from paper passages in JSON, JSONL, Markdown, plain text, or JATS XML. Use for 文献知识图谱, cross-paper entity alignment, or questions that require graph traversal and citations to the supplied papers.
---

# Literature Knowledge Graph

Treat the supplied corpus as the strict evidence boundary. Identify each paper separately from its file format. Attach `source_id`, `paragraph_id`, and an exact verbatim excerpt to every substantive node and edge. Attribute claims to the paper that made or cited them, and add `page` only when supplied by the input.

Set `SKILL_DIR` to the directory containing this file (default `/skills/literature-kg` in Harbor; if unsure, locate with `ls /skills/*/SKILL.md`). Invoke scripts with `python3 "$SKILL_DIR/scripts/..."` (or `python` on Windows; avoid PowerShell `python -c` / here-strings — write `.json`/`.py` files instead). **Budget rule**: start executing directly from `SKILL.md`; open `references/*.md` only on demand when needed. See [the minimal worked example](examples/minimal.md), [the incremental update example](examples/incremental.md), and [the synthetic benchmark](references/benchmark.md).

## Harbor 64-Request Budget Allocation

Keep the full run near ~20 tool/script turns, reserving the remaining budget for retries and long corpora:

| Phase | Target turns | Budget-saving command |
|---|---|---|
| Inventory & scope | 1–2 | `inspect_inputs.py --profile competition` + read `task.md`/`case.json` |
| Early checkpoint | 1 | `assemble_result.py --status partial` |
| Read passages & tables | 2–5 | `find_paragraphs.py --overview`, `--dump --source ID --out WORK/paper.txt`, `--tables --out WORK/tables.json` |
| Build graph | 2–3 | `graph_op.py batch --spec batch.json --upsert --snap-verbatim` + `graph_op.py check` |
| Align entities | 0–3 | Skip `align_candidates.py` for single-paper corpora; otherwise `align_candidates.py` + `apply_alignment.py --para-dir` |
| Query & answer | 2 | `query_kg.py --batch queries_spec.json --probe`, then `--out-dir WORK/queries` |
| Assemble, export & validate | 2–3 | `export_graph.py --format graphml,json,cypher,mermaid --out-dir OUTPUT` + `assemble_result.py --evidence-audit` + `validate_result.py --json-out` |

## Budget-Efficient Workflow

For each independent run, use fresh WORK and OUTPUT directories. PDF files in INPUT are indexed through installed `pdftotext -raw`, with `pypdf` as an available fallback. Raw pages and numeric-line coverage are saved under `WORK/pdf-extraction/`. Before building the graph, verify task-critical tables against the PDF pages, including row labels, H/D pairs, units and footnotes. Record unresolved cell assignments in `uncertainties.json` and deliver partial if they prevent answering required questions. Empty/image-only pages require a readable page-labelled extraction. See [evidence rules](references/evidence-rules.md).

1. **Inventory inputs and scaffold scope.**
   Run `python3 "$SKILL_DIR/scripts/inspect_inputs.py" --input INPUT --work WORK` (add `--profile competition` in Harbor).
   Read `task.md` / `case.json` and check `WORK/scope.json` (auto-populated when `case.json.questions` exists, with `min_queries: 3` under `--profile competition`). Record deliverables and exact `questions` (`id`, `question`). See [the result contract](references/output-contract.md) and [the competition profile](references/competition.md).
2. **Save an early partial checkpoint.**
   Run `python3 "$SKILL_DIR/scripts/assemble_result.py" --work WORK --out RESULT --status partial --evidence-audit`. If inputs are missing or the run is interrupted, log gaps in `WORK/uncertainties.json` / `WORK/unreported.json` and rebuild.
3. **Inspect passages, extract tables, and build the draft graph in batches.**
   - Run `python3 "$SKILL_DIR/scripts/find_paragraphs.py" --para-dir WORK/paragraphs --overview` first. If `section_path` is empty (`(none)`), go straight to `--dump --source ID --out WORK/paper.txt` (optionally `--start N --limit M`). Whenever HTML or Markdown tables exist, run `find_paragraphs.py --para-dir WORK/paragraphs --tables --out WORK/tables.json` to get parsed headers, cell values, and exact `verbatim_row` quotes.
   - Draft a JSON spec (`{"nodes": [...], "edges": [...]}` with optional symbolic `"ref"` handles, flat `source`/`paragraph`/`quote` shorthand, `quote_start`/`quote_end` anchors, and optional `uncertainty` on `reports_value`) and load it in one atomic call:
     `python3 "$SKILL_DIR/scripts/graph_op.py" batch --graph WORK/graph.draft.json --para-dir WORK/paragraphs --spec WORK/batch.json --upsert --snap-verbatim`.
   - For numerical findings, bind an `observation` to exact excerpts with field-level context. Render and register any task-critical PDF operator, table cell, or caption that cannot be trusted from extracted text. Use explicit graph relations for derivations and distinguish approximations, conjectures, and unconfirmed claims. See [evidence audit examples](references/evidence-audit.md).
   - Note: `batch --upsert` appends evidence and fills empty definitions without overwriting existing definitions unless `--overwrite-fields` is also passed. Use `add-node` / `add-edge` / `update-node` / `delete-node` / `delete-edge` for targeted edits, then run `graph_op.py check --graph WORK/graph.draft.json --para-dir WORK/paragraphs`.
4. **Align cross-paper entities with evidence.**
   - **Single-paper fast path**: if `WORK/sources.json` has only 1 source, you may skip `align_candidates.py` and `apply_alignment.py` (`assemble_result.py` automatically falls back to `WORK/graph.draft.json`).
   - Otherwise run `python3 "$SKILL_DIR/scripts/align_candidates.py" --graph WORK/graph.draft.json --out WORK/align_candidates.json`. Each candidate includes embedded definitions, sample quotes, and reported values plus T1–T4 checks.
   - Write `merge`, `keep_separate`, or `uncertain` decisions to `WORK/alignment.json`. You may also add manual pairs beyond `align_candidates.json` (e.g., distinct mechanisms or model-vs-class pairs). Never merge nodes with conflicting comparable values unless documented in `conflict` and passed with `--allow-conflict`. Log within-paper inconsistencies and preprint revision notes in `WORK/uncertainties.json`.
   - Apply decisions: `python3 "$SKILL_DIR/scripts/apply_alignment.py" --graph WORK/graph.draft.json --alignment WORK/alignment.json --para-dir WORK/paragraphs --out WORK/graph.aligned.json` (pass `--base-graph` and `--incremental-out WORK/incremental.json` for update tasks). See [evidence and alignment rules](references/evidence-rules.md).
5. **Query the graph to answer all planned questions.**
   - Preview returned IDs and `support_candidates` in one command before drafting answers:
     `python3 "$SKILL_DIR/scripts/query_kg.py" --graph WORK/graph.aligned.json --batch WORK/queries_spec.json --probe`.
   - Fill `claims` with item-and-passage citations and record `limitations` (use `[]` if none). The script renders `answer` and derives `support`. For an ordered chain use `path` or batch `paths`; mark questions that require a path or specific observation fields in `scope.json`. Then execute `query_kg.py --graph WORK/graph.aligned.json --batch WORK/queries_spec.json --out-dir WORK/queries`.
   - Use `--verified-empty` for legitimate zero-result checks (e.g., `conflicts` on a conflict-free graph) and `--not-reported "reason"` when the corpus genuinely omits a requested fact; both validate cleanly under `status: "success"`. See [query commands](references/queries.md).
6. **Assemble, export, and validate.**
   - Write any custom contract fields not auto-synthesized from standard fields to `WORK/contract_values.json`.
   - Export requested graph formats in one command: `python3 "$SKILL_DIR/scripts/export_graph.py" --graph WORK/graph.aligned.json --format graphml,json,cypher,mermaid --out-dir OUTPUT` (or `--format all`).
   - Run `assemble_result.py --work WORK --out RESULT --status success --evidence-audit` (writes `kg_report.md` alongside `result.json`), then run `validate_result.py --result RESULT --paragraphs WORK/paragraphs --case INPUT/case.json --json-out WORK/validation.json`. Omit `--case` if no case file exists.
   - Fix validation errors and review every interpretation against its evidence. Deliver `partial` with specific reasons when required questions or sources remain unresolved.

## Extraction Coverage & Evidence Rules

- **Core entities & relations**: Extract key `model`, `method`, `material`, `dataset`, `task`, `metric`, `condition`, `researcher`, `institution`, and `conclusion` nodes; link them via `uses`, `evaluated_on`, `proposed_by`, `compared_with`, `outperforms`, `supports`, `contradicts`, `extends`, `cites`, `measures`, `instance_of`, `related_to`, and `hypothesizes`. See [graph schema](references/schema.md).
- **Paper-local measurements**: Keep every metric, numeric value, unit, and condition on paper-local `reports_value` edges (`--metric`, `--value`, `--unit`, `--conditions`). Never invent numbers or merge `reports_value` across papers.
- **Verbatim quotes**: Copy an exact substring of the stored paragraph (including math linearization and punctuation). Check JATS XML (`WORK/jats-verification/`) when an index JSON flattens formulas, and log ambiguities in `WORK/uncertainties.json`.
- **Attribution**: Use `author` for the paper's own findings, `cited` for third-party reports, and `background` for general facts. Never create edges from `cooccurrence_only`.
