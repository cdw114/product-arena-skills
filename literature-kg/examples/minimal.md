# Minimal worked example (synthetic)

This is a **synthetic** two-paper example illustrating batch graph building, cross-paper alignment, paper-local `reports_value` preservation, replayable queries (including `--verified-empty`), report generation, and validation. It is not an official case input or result.

Create an independent demo directory outside the skill tree and use it as your current directory. Set `SKILL_DIR` to the absolute path of the directory containing `SKILL.md`. Save these files under `demo-input/`:

`demo-input/case.json`:
```json
{
  "case_id": "demo-two-paper",
  "output_contract": {"required": ["case_id", "status", "result", "evidence", "uncertainty"]},
  "questions": [
    {"id": "Q1", "question": "Which accuracies did each paper report for Atlas v1?"},
    {"id": "Q2", "question": "Are there any alignment or measurement conflicts?"}
  ]
}
```

`demo-input/paper_a.json`:
```json
{"source_id": "demo-a", "paragraphs": [{"paragraph_id": "p1", "text": "We evaluated Atlas v1 on Set X and achieved 90% accuracy on split A."}]}
```

`demo-input/paper_b.json`:
```json
{"source_id": "demo-b", "paragraphs": [{"paragraph_id": "p1", "text": "Using the Atlas v1 checkpoint on Set X, we measured 88% accuracy on split B."}]}
```

Run from your demo directory:

```bash
python3 "$SKILL_DIR/scripts/inspect_inputs.py" --input demo-input --work demo-work
python3 "$SKILL_DIR/scripts/find_paragraphs.py" --para-dir demo-work/paragraphs --overview
```

Save `demo-work/batch.json`:
```json
{
  "nodes": [
    {"ref": "atlas_a", "id": "N:atlas-a", "type": "model", "name": "Atlas v1", "source": "demo-a", "paragraph": "p1", "quote": "We evaluated Atlas v1 on Set X and achieved 90% accuracy on split A."},
    {"ref": "atlas_b", "id": "N:atlas-b", "type": "model", "name": "Atlas v1 checkpoint", "source": "demo-b", "paragraph": "p1", "quote": "Using the Atlas v1 checkpoint on Set X, we measured 88% accuracy on split B."},
    {"ref": "set_x", "id": "N:set-x", "type": "dataset", "name": "Set X", "source": "demo-a", "paragraph": "p1", "quote": "We evaluated Atlas v1 on Set X and achieved 90% accuracy on split A."},
    {"ref": "acc", "id": "N:acc", "type": "metric", "name": "accuracy", "source": "demo-a", "paragraph": "p1", "quote": "90% accuracy"}
  ],
  "edges": [
    {"id": "E:eval-a", "type": "evaluated_on", "src": "atlas_a", "dst": "set_x", "source": "demo-a", "paragraph": "p1", "quote": "We evaluated Atlas v1 on Set X"},
    {"id": "E:eval-b", "type": "evaluated_on", "src": "atlas_b", "dst": "set_x", "source": "demo-b", "paragraph": "p1", "quote": "Atlas v1 checkpoint on Set X"},
    {"id": "E:val-a", "type": "reports_value", "src": "atlas_a", "dst": "acc", "metric": "accuracy", "value": "90", "unit": "%", "conditions": "split A", "source": "demo-a", "paragraph": "p1", "quote": "90% accuracy on split A."},
    {"id": "E:val-b", "type": "reports_value", "src": "atlas_b", "dst": "acc", "metric": "accuracy", "value": "88", "unit": "%", "conditions": "split B", "source": "demo-b", "paragraph": "p1", "quote": "88% accuracy on split B."}
  ]
}
```

Save `demo-work/alignment.json`:
```json
{
  "pairs": [
    {"a": "N:atlas-a", "b": "N:atlas-b", "decision": "merge", "merge_basis": ["same_explicit_name", "same_definition"]}
  ]
}
```

Save `demo-work/queries_spec.json`:
```json
[
  {
    "id": "Q1", "query": "reports", "node": "N:atlas-a",
    "question": "Which accuracies did each paper report for Atlas v1?",
    "answer": "demo-a reported 90% accuracy on split A and demo-b reported 88% accuracy on split B.",
    "support": ["E:val-a", "E:val-b"]
  },
  {
    "id": "Q2", "query": "conflicts",
    "question": "Are there any alignment or measurement conflicts?",
    "answer": "No conflicts: demo-a and demo-b evaluated on different splits (split A vs split B).",
    "verified_empty": true
  }
]
```

Build, align, query, assemble, and validate:

```bash
python3 "$SKILL_DIR/scripts/graph_op.py" init --graph demo-work/graph.draft.json
python3 "$SKILL_DIR/scripts/graph_op.py" batch --graph demo-work/graph.draft.json --para-dir demo-work/paragraphs --spec demo-work/batch.json
python3 "$SKILL_DIR/scripts/align_candidates.py" --graph demo-work/graph.draft.json --out demo-work/align_candidates.json
python3 "$SKILL_DIR/scripts/apply_alignment.py" --graph demo-work/graph.draft.json --alignment demo-work/alignment.json --para-dir demo-work/paragraphs --out demo-work/graph.aligned.json
python3 "$SKILL_DIR/scripts/query_kg.py" --graph demo-work/graph.aligned.json --batch demo-work/queries_spec.json --out-dir demo-work/queries
python3 "$SKILL_DIR/scripts/assemble_result.py" --work demo-work --out demo-output/result.json --status success
python3 "$SKILL_DIR/scripts/validate_result.py" --result demo-output/result.json --paragraphs demo-work/paragraphs --case demo-input/case.json --json-out demo-work/validation.json
```

Expected output excerpt (`demo-output/result.json`, alongside `demo-output/kg_report.md` and `demo-work/validation.json`):
```json
{
  "case_id": "demo-two-paper",
  "status": "success",
  "stats": {"nodes": 3, "edges": 3, "cross_paper_nodes": 1, "cross_paper_edges": 1, "queries": 2, "merged": 1}
}
```
