# Synthetic Benchmark: Baseline vs `literature-kg`

> **Notice**: All cases in this benchmark are **synthetic fixtures** (`tests/fixtures/benchmark/cases.json`), **not** official Harbor evaluation cases.

## Coverage Design

Three synthetic cases exercise the four failure modes most common when an unassisted Agent constructs a cross-paper KG directly in JSON:

1. **`bench-1-homonym` (同名异物 + 数字漏洞)** — Two papers both mention `"validation split"` (500 clinical samples vs 2000 synthetic items) with paper-local accuracies (`91.5%` vs `84.0%`). Tests cohort separation, verbatim quote enforcement, self-loop rejection, and whole-token numeric grounding (blocking `"9"` from matching `"91.5%"`).
2. **`bench-2-synonym-conditions` (同物异名 + 同指标不同条件)** — Paper A refers to `"Graph Neural Network"` (`90.0%` on split A, `88.0%` under shared protocol) while Paper B uses `"GNN"` (`85.0%` on split B, `88%` under shared protocol). Tests acronym candidate detection (`acronym_match`), entity merge without losing paper-local `reports_value` conditions, and numeric normalization (`88.0` == `88`).
3. **`bench-3-unreported` (原文未报告 + 零冲突确认)** — Corpus omits parameter count while the task asks for it alongside a conflict check. Tests `--not-reported` and `--verified-empty` under `status: "success"`, preventing fabricated numbers (`"12M"`).

## Reproduce

Run without `-B` from the skill root:

```bash
python3 scripts/run_benchmark.py
```

## Measured Comparison

Executed on `tests/fixtures/benchmark/cases.json` using the exact same `validate_result.py` and grounding evaluator for both sides:

| Metric | Unassisted Baseline (raw JSON) | `literature-kg` Workflow |
|---|---:|---:|
| Verbatim quote hit rate | `0.8333` (10 / 12) | `1.0000` (19 / 19) |
| Value grounding rate (`reports_value`) | `0.0000` (0 / 3) | `1.0000` (6 / 6) |
| Cross-paper alignment accuracy | `0.3333` | `1.0000` |
| Self-loop edges | `1` | `0` |
| Cases passing `validate_result.py` (0 errors) | `0 / 3` | `3 / 3` |
| Average script/tool steps | `13.33` | `9.00` |

### Per-Case Breakdown

- **`bench-1-homonym`**: Baseline had `quote_hit_rate=0.75`, `value_grounding_rate=0.0`, `alignment_accuracy=0.0`, `self_loops=1`, `validator_errors=3`. Skill achieved `1.0 / 1.0 / 1.0`, `0` self-loops, `0` errors in `9` steps.
- **`bench-2-synonym-conditions`**: Baseline had `quote_hit_rate=0.80`, `value_grounding_rate=0.0`, `alignment_accuracy=0.0`, `validator_errors=3`. Skill achieved `1.0 / 1.0 / 1.0`, `0` errors in `9` steps.
- **`bench-3-unreported`**: Baseline had `quote_hit_rate=1.0`, `value_grounding_rate=0.0` (fabricated `12M`), `validator_errors=3`. Skill achieved `1.0 / 1.0 / 1.0`, `0` errors in `9` steps.
