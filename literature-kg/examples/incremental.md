# Incremental Update Example (Synthetic)

This **synthetic** example demonstrates updating an existing aligned graph (`base_graph.json`) with a newly arrived paper (`paper_c.json`) while preserving existing node IDs and generating `incremental.json`. It is not an official case input or result.

Suppose `work-v1/graph.aligned.json` already contains node `N:atlas` (`Atlas v1`, from `paper-a`) and `N:setx` (`Set X`). Now `inc-input/` contains `paper-a.json` and a new `paper-c.json`:

`inc-input/paper-a.json`:
```json
{"source_id": "paper-a", "paragraphs": [{"paragraph_id": "p1", "text": "We evaluated Atlas v1 on Set X."}]}
```

`inc-input/paper-c.json`:
```json
{"source_id": "paper-c", "paragraphs": [{"paragraph_id": "p1", "text": "Atlas-1 reached 91.2% accuracy on Set X under protocol C."}]}
```

1. Inventory both papers and initialize `work-v2/graph.draft.json` from the existing `work-v1/graph.aligned.json` (or exported `graph.json` / `result.json`):
```bash
python3 "$SKILL_DIR/scripts/inspect_inputs.py" --input inc-input --work work-v2
cp work-v1/graph.aligned.json work-v2/graph.draft.json
```

2. Add the new paper's nodes/edges via `graph_op.py batch`:
```json
{
  "nodes": [
    {"ref": "atlas_c", "id": "N:atlas-c", "type": "model", "name": "Atlas-1", "source": "paper-c", "paragraph": "p1", "quote": "Atlas-1 reached 91.2% accuracy on Set X under protocol C."},
    {"ref": "acc_c", "id": "N:acc-c", "type": "metric", "name": "accuracy", "source": "paper-c", "paragraph": "p1", "quote": "91.2% accuracy"}
  ],
  "edges": [
    {"id": "E:val-c", "type": "reports_value", "src": "atlas_c", "dst": "acc_c", "metric": "accuracy", "value": "91.2", "unit": "%", "conditions": "protocol C", "source": "paper-c", "paragraph": "p1", "quote": "91.2% accuracy on Set X under protocol C."}
  ]
}
```
```bash
python3 "$SKILL_DIR/scripts/graph_op.py" batch --graph work-v2/graph.draft.json --para-dir work-v2/paragraphs --spec work-v2/batch_inc.json
```

3. Align putting the **existing** node (`N:atlas`) first (`"a"`) so its ID is preserved, and pass `--base-graph` + `--incremental-out`:
```json
{
  "pairs": [
    {"a": "N:atlas", "b": "N:atlas-c", "decision": "merge", "merge_basis": ["same_explicit_name", "same_definition"]}
  ]
}
```
```bash
python3 "$SKILL_DIR/scripts/apply_alignment.py" \
  --graph work-v2/graph.draft.json \
  --alignment work-v2/alignment.json \
  --para-dir work-v2/paragraphs \
  --base-graph work-v1/graph.aligned.json \
  --incremental-out work-v2/incremental.json \
  --out work-v2/graph.aligned.json
```

`work-v2/incremental.json` records sorted ID lists for `added_nodes`, `added_edges`, and `preserved_ids` (including `N:atlas`), plus `merged_nodes` and `new_conflicts`, and `assemble_result.py` embeds it under `result.json.incremental_update`. When merging an existing `cited` (`As reported by ...`) node with primary `author` evidence from the new paper, `apply_alignment.py` automatically upgrades the definition (and optionally accepts `"canonical_name"` on the merge pair to update the surviving name while preserving the old name in `aliases`).
