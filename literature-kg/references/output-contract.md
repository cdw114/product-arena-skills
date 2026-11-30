# Result contract

Run `python3 "$SKILL_DIR/scripts/assemble_result.py" --work WORK --out RESULT --status partial|success`. The assembler loads the graph, inputs, queries, and task plan, writes `kg_report.md` alongside `RESULT` (unless `--no-report`), and resolves `output_contract` requirements. Use `--status-reason` to describe unfinished work or why the requested result is unavailable.

## Task plan

```json
{
  "focus": ["paper-local measurements and cross-paper comparison"],
  "out_of_scope": [],
  "assumptions": [],
  "questions": [{"id": "Q1", "question": "Which accuracy did each paper report?"}]
}
```

Save this as `WORK/scope.json` (auto-created by `inspect_inputs.py` when `case.json` provides `questions`). Add `min_queries` if the task requires a specific count. An alignment-only or status-only deliverable that explicitly does not require evidence-backed nodes can set `requires_graph: false`.

## Required fields

Standard output contains `case_id`, `status`, `status_reason`, `scope`, `sources`, `nodes`, `edges`, `cross_paper_alignment`, `queries`, `incremental_update`, `merge_conflicts`, `uncertainties`, `unreported`, `change_log`, `environment`, `stats`, and `_meta`.

- `case.json.output_contract` can be an array of field names, a name-to-type/description map, `{"required": [...]}`, or a full JSON Schema object with `properties` and `required`. The validator checks `type`, `nullable`, `enum`, `minLength`, `minItems`, `minProperties`, `items`, and nested `properties`/`required`.
- Standard Harbor contract aliases (`result`, `graph`, `evidence`, `uncertainty`, `changes`, `answers`) are auto-synthesized by `assemble_result.py` when declared in `output_contract` and not overridden in `WORK/contract_values.json`. Put any task-specific custom fields in `WORK/contract_values.json`. Missing required fields are filled with `null` in checkpoints and downgrade `success` to `partial`.
- Query records carry `id`, `question`, `answer`, `support` IDs, executed `query` name and arguments, `result`, `evidence`, `unresolvable`, and `status` (`ok`, `partial`, `unresolvable`, `not_reported`). Under `status: "success"`, planned questions accept `ok` (including `verified_empty: true` with a direct answer) or `not_reported` (with `answer` and reason). Questions with `partial` or `unresolvable` keep overall completion at `partial`.
- Use `WORK/uncertainties.json` for objects with `item`, `reason`, `statement`, and optionally `location`. Use `WORK/unreported.json` for requested information absent from the corpus. Use `WORK/change_log.json` for entries with `step`, `what_changed`, and `timestamp`.
- For incremental updates, pass `--base-graph PREV_GRAPH --incremental-out WORK/incremental.json` to `apply_alignment.py` to record `added_nodes`, `added_edges`, `merged_nodes`, `kept_separate`, `new_conflicts`, and `preserved_ids`. Use GraphML, JSON, or Cypher via `export_graph.py` for portable evidence records.

## Validation

Run `python3 "$SKILL_DIR/scripts/validate_result.py" --result RESULT --paragraphs WORK/paragraphs --case INPUT/case.json --json-out WORK/validation.json`. Omit `--case` if none was provided and add `--manifest` to check the source registry against a supplied manifest. Error codes: `E01` schema/type/enum, `E02` ungrounded quote or ungrounded `reports_value` number, `E03` missing paragraph, `E04` missing or `cooccurrence_only` evidence, `E05` source/paper-locality violation, `E06` broken endpoint or query replay mismatch, `E07` alignment rule violation or `merged_from` leakage, `E08` duplicate IDs, `E09` unverified `page` number.
