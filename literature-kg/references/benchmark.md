# Synthetic Benchmark: Baseline vs `literature-kg`

## Regression and holdout protocol

Use the same papers and question wording to regression-test a correction. Open fresh work and output directories, rerun extraction, graph construction, query replay, and strict evidence audit, and keep source hashes and validation JSON with the results. Include mutations that swap an adjacent table cell, change a comparison operator, or substitute a denominator from the wrong population when those failure modes occur.

For a claim about generalisation, run an unseen corpus in a separate clean session with the same rubric, model configuration, and allowed tools. Score critical numbers and symbols, passage-level support, and executed query replay separately. Record case selection and results independently of the known regression cases.

> **Notice**: All cases in this benchmark are **synthetic fixtures** (`tests/fixtures/benchmark/cases.json`), **not** official Harbor evaluation cases.

## Coverage Design

Three synthetic cases exercise the four failure modes most common when an unassisted Agent constructs a cross-paper KG directly in JSON:

1. **`bench-1-homonym` (同名异物 + 数字漏洞)** — Two papers both mention `"validation split"` (500 clinical samples vs 2000 synthetic items) with paper-local accuracies (`91.5%` vs `84.0%`). Tests cohort separation, verbatim quote enforcement, self-loop rejection, and whole-token numeric grounding (blocking `"9"` from matching `"91.5%"`).
2. **`bench-2-synonym-conditions` (同物异名 + 同指标不同条件)** — Paper A refers to `"Graph Neural Network"` (`90.0%` on split A, `88.0%` under shared protocol) while Paper B uses `"GNN"` (`85.0%` on split B, `88%` under shared protocol). Tests acronym candidate detection (`acronym_match`), entity merge without losing paper-local `reports_value` conditions, and numeric normalization (`88.0` == `88`).
3. **`bench-3-unreported` (原文未报告 + 零冲突确认)** — Corpus omits parameter count while the task asks for it alongside a conflict check. Tests `--not-reported` and `--verified-empty` under `status: "success"`, preventing fabricated numbers (`"12M"`).

## Reproduce

To print the synthetic report from the skill root:

```bash
python3 -B scripts/run_benchmark.py
```

## Portable acceptance

From the directory containing `SKILL.md`, run the following with an operator-chosen, fresh evidence directory outside the skill tree. Use Python 3 with the standard library. The synthetic cases require no PDF extractor.

```bash
python3 -B scripts/check_benchmark.py --evidence-dir /absolute/path/to/kg-check
```

On Windows PowerShell:

```powershell
python -B scripts/check_benchmark.py --evidence-dir 'D:\runs\kg-check'
```

The command writes `benchmark.json` (per-case scores), `benchmark.log` (standard output and errors), and `command.json` (working directory, exact arguments, and exit statuses). Exit 0 requires all three fixture cases to pass validation with zero self-loops and full quote, numerical grounding, and alignment scores. These results cover the bundled synthetic workflow. Review live-corpus evidence and validate the actual case separately.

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
