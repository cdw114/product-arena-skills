# Query the graph

Single query:

```bash
python3 "$SKILL_DIR/scripts/query_kg.py" --graph WORK/graph.aligned.json --query reports --node MODEL_ID \
  --id Q1 --question "Which accuracy did each paper report?" \
  --answer "Paper A reports 90% and paper B reports 88% on a different split." \
  --support EDGE_A --support EDGE_B --out WORK/queries/Q1.json
```

Batch mode (probe first, then execute all planned queries in one command):

```bash
python3 "$SKILL_DIR/scripts/query_kg.py" --graph WORK/graph.aligned.json --batch WORK/queries_spec.json --probe
python3 "$SKILL_DIR/scripts/query_kg.py" --graph WORK/graph.aligned.json --batch WORK/queries_spec.json --out-dir WORK/queries
```

Use the exact ID and wording from `scope.questions`. Run `--probe` (with `--batch` or single `--query`) to preview returned `nodes`/`edges` (ID string arrays), `support_candidates` (the exact set of `evidence[].attached_to` IDs allowed in `--support`), and `per_source_values` before writing `answer` and `support`. Note that `result.nodes` and `result.edges` are ID string arrays, while `result.node_details` and `result.edge_details` hold metadata objects. Use `reports --node METRIC_ID` (or `type --type metric`) to retrieve all methods' `reports_value` edges attached to a metric. Note that `search` matches regex against node `canonical_name`, `aliases`, `definition`, and `evidence[].quote` only, and returns incident edges of those matched nodes. Use `--unresolvable` for incomplete gaps (yields `partial`/`unresolvable`). Use `--verified-empty` when a query genuinely returns 0 items (e.g., `conflicts` on a conflict-free graph), or `--not-reported "reason"` when the corpus omits the requested fact (including when a term appears only in a cited reference title rather than as an experimental result); both require a direct `--answer` and pass under `status: "success"`.

| Query | Arguments | Returns |
|---|---|---|
| `neighbors` | `--node ID [--edge-type TYPE] [--hops N]` | Neighborhood |
| `path` | `--src ID --dst ID [--edge-type TYPE] [--undirected]` | Shortest path with ordered `path_steps` |
| `paths` | Batch only, `routes: [{"src":"ID","dst":"ID"}]` | Multiple ordered directed paths in one query |
| `by_source` | `--source ID [--edge-type TYPE]` | Items with evidence from that paper, their endpoints, and that paper's evidence |
| `cross_paper` | `[--edge-type TYPE]` | Items supported by multiple papers and their endpoints |
| `compare` | `--a ID --b ID [--edge-type TYPE]` | Side-by-side node evidence, incident edges, `direct_edges`, and `per_source_values` |
| `conflicts` | | Contradiction edges and recorded alignment/merge conflicts |
| `used_by` | `--node ID` | Incoming `uses` edges |
| `reports` | `--node ID [--source ID] [--report-condition TEXT] [--report-column LABEL]` | Paper-local values and structured observations |
| `type` | `--type TYPE` | Nodes of a requested type |
| `search` | `--pattern REGEX [--type T] [--edge-type T]` | Nodes matching regex in name/aliases/definition/quotes and their incident edges |

For a particular route, supply `edge_ids` in traversal order. The query checks continuity, direction, endpoints, and any requested edge type. A route can also include `observation_edges` listing structured `reports_value` edges incident to any node on that route. They return with the query for observation claims and do not add steps to the route.

For a requested subset of reported values, use `source` and `report_conditions` or `report_columns` in the batch spec. The latter two are lists of exact labels, corresponding to repeatable CLI flags. Labels within a list are alternatives. When both lists are present, a result must satisfy both. A column matches the structured value's `observation.value.table_cell.column`. For example, an irradiation study might query `{"id":"Q2","query":"reports","node":"n:hardness","source":"alloy-study","report_columns":["10 minutes","30 minutes"]}`. Keep distinct conditions in the graph even when their reported values match. Check the actual returned row count and conditions before writing any interpretation.

Export JSON and assemble with `--query-batch WORK/queries_spec.json` to execute the spec on the delivered `graph.json`. Assembly includes standalone replay instructions, the exact spec, Python code and query JSON files. The report displays the replayed rows, routes and direct relations alongside any authored answers. For comparison questions, cite the relevant evidence of data and method provenance when interpreting direct relations. A comparison relation alone establishes neither shared data nor measurement identity.

The validator replays every query against `result.json`, verifies `per_source_values` and `compare_table`, and confirms that `support` points to returned graph items with matching verbatim citations.
