# Worked example (illustrative synthetic fixture)

This is a complete, synthetic minimal example illustrating inputs, commands,
drafting, and outputs. It is not a real competition case or answer.

## 1. Sample inputs

**`paper.md`** (or an equivalent PDF):
```markdown
# Attention Without Recurrence

## 1 Introduction
Most sequence models rely on recurrence, which prevents parallel training within a sequence.
We propose a network architecture based solely on attention mechanisms.

## 2 Method and Results
Attention is computed as a softmax over scaled dot products of queries and keys.
On our synthetic benchmark (N=500), attention reached 92.4% accuracy vs 88.1% for LSTM.

Table 1: Benchmark comparison.
| Model | Accuracy |
|---|---|
| LSTM | 88.1% |
| Attention | 92.4% |
```

**`case.json`**:
```json
{
  "case_id": "demo-attention",
  "paper": "paper.md",
  "questions": [
    {"qid": "Q1", "question": "What accuracy does Attention achieve?"},
    {"qid": "Q2", "question": "What is the training learning rate?"}
  ],
  "output_contract": {
    "required": ["case_id", "status", "paper_title", "result"]
  }
}
```

## 2. Commands

```bash
python3 "$SKILL_DIR/scripts/run.py" prepare --case case.json --work work --checkpoint out
python3 "$SKILL_DIR/scripts/run.py" inspect work --overview
python3 "$SKILL_DIR/scripts/run.py" inspect work --tables
python3 "$SKILL_DIR/scripts/run.py" locate work "92.4% accuracy vs 88.1% for LSTM"
# Write work/notes_draft.json from work/notes_draft.template.json, then:
python3 "$SKILL_DIR/scripts/run.py" validate work out case.json
python3 "$SKILL_DIR/scripts/run.py" check out --case case.json
```

## 3. Illustrative `notes_draft.json`

```json
{
  "run_status": {"status": "success", "reason": null},
  "paper_type": "empirical",
  "paper_card": {
    "research_question": {"value": "Can attention replace recurrence in sequence models?", "source": "reported",
      "evidence": [{"anchor": "p1:b2", "quote": "We propose a network architecture based solely on attention mechanisms."}]},
    "data": {"value": "Synthetic benchmark (N=500).", "source": "reported",
      "evidence": [{"anchor": "p1:b5", "quote": "On our synthetic benchmark (N=500)"}]},
    "method": {"value": "Softmax over scaled dot products of queries and keys.", "source": "reported",
      "evidence": [{"anchor": "p1:b4", "quote": "softmax over scaled dot products"}]},
    "main_findings": {"value": "Attention achieved 92.4% accuracy vs 88.1% for LSTM.", "source": "reported",
      "evidence": [{"anchor": "p1:b5", "quote": "92.4% accuracy vs 88.1% for LSTM"}]},
    "conclusion": {"value": "Attention replaces recurrence on the synthetic benchmark.", "source": "reported",
      "evidence": [{"anchor": "p1:b2", "quote": "based solely on attention mechanisms"}]},
    "limitations": {"value": null, "source": "not_reported"},
    "scope_conditions": {"value": "Synthetic benchmark with N=500.", "source": "reported",
      "evidence": [{"anchor": "p1:b5", "quote": "synthetic benchmark (N=500)"}]},
    "open_questions": {"value": null, "source": "not_reported"}
  },
  "findings": [{
    "statement": "Attention outperformed LSTM on the synthetic benchmark.",
    "conditions": "Synthetic benchmark, N=500",
    "comparison": "LSTM (88.1%)",
    "metric": "Accuracy",
    "value": 92.4,
    "unit": "%",
    "review": "supported",
    "evidence": [{"anchor": "p1:b5", "quote": "92.4% accuracy vs 88.1% for LSTM"}]
  }],
  "sections": [
    {"sid": "s1", "purpose": "Motivate replacing recurrence with attention.",
     "conclusion": "Recurrence blocks parallel training.",
     "evidence": [{"anchor": "p1:b2", "quote": "prevents parallel training within a sequence"}]},
    {"sid": "s2", "purpose": "Define attention and evaluate against LSTM.",
     "link_to_previous": "Implements the attention architecture proposed in §1.",
     "method": "Scaled dot-product softmax attention on N=500.",
     "results": "92.4% accuracy vs 88.1% for LSTM.", "figures": ["T1"],
     "evidence": [{"anchor": "p1:b5", "quote": "92.4% accuracy vs 88.1% for LSTM"}]}
  ],
  "knowledge_points": [
    {"id": "KP-001", "term": "Scaled dot-product attention", "aliases": ["attention"], "type": "method",
     "statement": "Computed as softmax over scaled dot products of queries and keys.",
     "evidence": [{"anchor": "p1:b4", "quote": "softmax over scaled dot products"}]}
  ],
  "answers": [
    {"qid": "Q1", "answer": "92.4% accuracy.", "evidence": [{"anchor": "p1:b5", "quote": "92.4% accuracy vs 88.1% for LSTM"}]},
    {"qid": "Q2", "status": "not_reported", "reason": "The supplied text does not report the learning rate."}
  ],
  "case_outputs": {"paper_title": "Attention Without Recurrence"},
  "change_log": ["v1: verified draft"]
}
```

## 4. Expected check output

`validate` writes `out/result.json` (including auto-projected `status: "success"`),
`out/notes.md`, and `out/validation.json` (`anchors_failed: 0`, `sections: 2/2`,
`card: 8/8`). `check` exits with `0`.
