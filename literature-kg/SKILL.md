---
name: literature-kg
description: Build or update an evidence-backed knowledge graph from supplied papers in PDF, JSON, JSONL, Markdown, plain text, or JATS XML. Use for 阅读15 / 文献知识图谱, cross-paper entity alignment, or questions that require graph traversal and citations to supplied papers.
---

# Literature Knowledge Graph

Use fresh WORK and OUTPUT directories. Commands below are relative to this skill's directory (use `python3` where needed). In Harbor, use `/skills/literature-kg` and add `--profile competition` at intake. Preserve case and question IDs, wording, requested formats, and evidence locations. Harbor allows 64 model requests and 900 seconds. Batch graph edits and queries.

1. **Intake.** Run `python -B scripts/inspect_inputs.py --input INPUT --work WORK`. Read the task and `WORK/scope.json`, then save a checkpoint with `python -B scripts/assemble_result.py --work WORK --out OUTPUT/result.json --status partial --evidence-audit`.
2. **Ground and build.** Use `python -B scripts/find_paragraphs.py --para-dir WORK/paragraphs --overview`. Use `--dump --source ID` for unsectioned text and `--tables` for HTML/Markdown tables. Verify PDF rows, columns, units, footnotes and formulas against the pages. Write node/edge batches, then run `python -B scripts/graph_op.py batch --graph WORK/graph.draft.json --para-dir WORK/paragraphs --spec WORK/batch.json --upsert --snap-verbatim` and `graph_op.py check` on the draft with the same paragraph directory.
3. **Resolve identity.** Use the draft directly for one paper. For multiple papers, run `align_candidates.py`, record evidence-backed `merge`, `keep_separate`, or `uncertain` decisions, and apply them with `apply_alignment.py --para-dir WORK/paragraphs`. Use the resulting aligned graph in subsequent steps. A shared metric, a comparison, or a joint analysis does not establish observation identity.
4. **Query.** Draft `WORK/queries_spec.json`. Run `python -B scripts/query_kg.py --graph GRAPH --batch WORK/queries_spec.json --probe`. Put requested source and exact condition/column filters in the query for reported values. Confirm the returned rows, ordered edges, and direct relations match the question. Add claims citing the exact returned passages and record limitations.
5. **Deliver and validate.**
   ```sh
   python -B scripts/export_graph.py --graph GRAPH --format json --out-dir OUTPUT
   python -B scripts/assemble_result.py --work WORK --out OUTPUT/result.json --status success --evidence-audit --query-batch WORK/queries_spec.json
   python -B scripts/validate_result.py --result OUTPUT/result.json --paragraphs WORK/paragraphs --evidence-audit --json-out WORK/validation.json
   ```
   Add requested export formats, `--report OUTPUT/report.md` if required, and `--case INPUT/case.json` to validation when available. Assembly runs the batch on delivered `graph.json`, includes the standalone replay under `query-replay/`, and renders paths, reported rows, and direct relations from the query results. Review the delivered report and replay outputs. Record gaps in `WORK/uncertainties.json` or `WORK/unreported.json` and deliver `partial` when required evidence or answers remain unresolved.

Every substantive node and edge needs a source ID, paragraph ID, and exact excerpt from the supplied corpus. Add page numbers only when established. Preserve paper-local observations and distinguish the authors' claims, cited findings, and background. Check that each specific comparison edge cites the passage comparing its actual endpoints. Record conflicts between result labels and the source's reported values without moving values between conditions.

For a failed single-paper batch with explicit item IDs, inspect independent evidence using `python -B scripts/recover_partial.py --work WORK --out-dir INSPECTION`. Review the possible items in `INSPECTION/recovery.json` against the source, including the actual endpoints and direction of every edge. Create a review JSON containing the unchanged `fingerprints` and two objects, `items` and `queries`, mapping the IDs you can independently support to short reasons. Approve a question only if its complete answer follows from the remaining citations. Then run the same command with `--out-dir NEW_OUTPUT --review REVIEW.json`. The partial delivery includes the original-batch error, withheld item IDs and reasons, tested graph, individual query outcomes and portable replay. Missing endpoints or support remain explicit failures. An answer about the absence of evidence needs the complete corpus.

## Open as needed

First select short exact passages with their source and paragraph IDs. Then build each edge from the passage's actual subject, predicate and object. For comparisons, identify the evaluated comparator. For measurements, bind the reported value, units and condition to the observation. Submit the checked graph and replay each question against it. A failed query is recorded beside the successful queries in the partial delivery; inspect its ID and error message, repair its specification, and replay the entire batch before claiming success.

If a batch reports `REVIEW_QUOTE`, inspect the source and the complete `source_quote` in the diagnostic. Copied PDF text can contain a hyphen and spaces where a word wrapped across lines. A reviewed replacement goes into the indicated node or edge evidence field. Re-run the batch and queries; a proposed excerpt has no effect on graph validation.

For `REVIEW_LOCATION`, read the submitted and suggested passages in context. The complete quotation occurs once in a different paragraph of the same paper. Verify the entity, condition and attribution, then update the paragraph ID on the relevant graph item and query citation. Run the batch and queries again.

- [Minimal batch and query example](examples/minimal.md) · [Schema](references/schema.md) · [Query filters, claims, and replay](references/queries.md)
- [Evidence rules and alignment](references/evidence-rules.md) · [PDF checks and observation audit](references/evidence-audit.md) · [Extraction and update options](references/workflow-options.md)
- [Harbor profile](references/competition.md) · [Output contract](references/output-contract.md)
- [Maintenance and handoff](AGENTS.md) · [Offline acceptance](references/benchmark.md#portable-acceptance)

### Query batch syntax

A batch entry takes the operation name as a string, with its arguments beside it: `{"id":"Q1","question":"...","query":"by_source","source":"paper-a","claims":[{"kind":"quote","citations":[{"item":"N:sample","source_id":"paper-a","paragraph_id":"p1"}]}],"limitations":[]}`. Use a node ID for `neighbors` and `reports` queries. Any nonempty limitation requires `reason`, `statement`, and boolean `blocking`; consult references/evidence-rules.md for permitted reasons. Choose a query whose returned graph items cover every claim in your answer.

Use each task question ID exactly once in the query batch. To compare two subjects from different papers in one answer, use `"query":"compare","a":"N:first","b":"N:second"`; it returns the two nodes, their incident edges and per-source evidence. A by_source query is appropriate for an answer restricted to a single paper.

Audit the answer embedded in result.json against the task after assembly. The text in a separate report cannot supply evidence missing from the replayed query. If a question asks for a correction or comparison, cite every requested source in that one query. With --evidence-audit, every reports_value edge needs an observation object, for example `"observation":{"estimate":{"value":2,"raw":"2","context":"2 ohm","paragraph_id":"p1"}}` using the actual source excerpt. See references/evidence-audit.md.

For a question requiring two papers, put both source IDs in its WORK/scope.json question under required_sources before assembly, even when the case gives them in prose. Use a single compare query with both nodes, or another query returning both passages. Cite both source IDs in its claims. A nonnumeric conclusion such as a limitation belongs in a supported interpretation claim; a separate prose answer will not enter the replay bundle.

In an audited measurement, conditions is a text field. Keep its numeric conditions as anchored observation fields. Copy context character-for-character from the indexed paragraph, including preserved markup, and give units their own anchored field. Inspect validation.json errors before declaring success.

For an exact TeX percentage use separate structured observation.value (numeric only) and observation.unit objects, each with raw and exact context. For requested physical pages, set include_page:true on each quote claim. See the JSON example under “Literal TeX percentages and physical page citations” in references/evidence-audit.md.
