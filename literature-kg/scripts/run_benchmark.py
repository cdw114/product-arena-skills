#!/usr/bin/env python3
"""Reproducible synthetic benchmark comparing unassisted baseline vs literature-kg Skill.

All fixtures are synthetic (not official Harbor evaluation cases).
Usage:
  python3 -B scripts/run_benchmark.py [--json-out benchmark_results.json]
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
import tempfile
from pathlib import Path

sys.dont_write_bytecode = True

SKILL_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = SKILL_ROOT / "scripts"
sys.path.insert(0, str(SCRIPTS))

from kg_common import load_paragraphs, quote_in_text, value_grounded_in_quotes, write_json  # noqa: E402
from validate_result import validate  # noqa: E402


def _run_step(script: str, *args):
    proc = subprocess.run(
        [sys.executable, "-B", str(SCRIPTS / f"{script}.py"), *map(str, args)],
        capture_output=True, encoding="utf-8", errors="replace",
    )
    if proc.returncode != 0:
        raise RuntimeError(f"{script} failed:\n{proc.stdout}\n{proc.stderr}")
    return proc.stdout


def _score_result(result: dict, paras: dict, case: dict, expected_align: dict, actual_align: dict, requests_used: int):
    # 1. Verbatim quote hit rate across all node/edge evidence items
    ev_items = []
    for item in result.get("nodes", []) + result.get("edges", []):
        ev_items.extend(item.get("evidence", []))
    quote_hits = sum(
        1 for ev in ev_items
        if (p := paras.get((ev.get("source_id"), ev.get("paragraph_id")))) is not None
        and quote_in_text(ev.get("quote", ""), p["text"])
    )
    quote_rate = (quote_hits / len(ev_items)) if ev_items else 0.0

    # 2. Numeric/value grounding rate across reports_value edges
    rv_edges = [e for e in result.get("edges", []) if e.get("type") == "reports_value"]
    rv_hits = sum(
        1 for e in rv_edges
        if value_grounded_in_quotes(
            e.get("value"), [ev.get("quote", "") for ev in e.get("evidence", [])], e.get("unit", "")
        )
    )
    value_rate = (rv_hits / len(rv_edges)) if rv_edges else 1.0

    # 3. Cross-paper alignment decision accuracy
    if expected_align:
        align_hits = sum(1 for k, v in expected_align.items() if actual_align.get(k) == v)
        align_acc = align_hits / len(expected_align)
    else:
        align_acc = 1.0

    # 4. Structural hygiene: self-loops & validator errors
    self_loops = sum(1 for e in result.get("edges", []) if e.get("src") == e.get("dst"))
    errors, warnings = validate(result, paras, case, [], 0)
    return {
        "quote_hits": quote_hits,
        "quote_total": len(ev_items),
        "quote_hit_rate": round(quote_rate, 4),
        "value_hits": rv_hits,
        "value_total": len(rv_edges),
        "value_grounding_rate": round(value_rate, 4),
        "alignment_accuracy": round(align_acc, 4),
        "self_loops": self_loops,
        "validator_errors": len(errors),
        "validator_warnings": len(warnings),
        "requests_used": requests_used,
    }


def evaluate_case(fx: dict) -> dict:
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        inp = root / "input"
        work = root / "work"
        out = root / "output" / "result.json"
        inp.mkdir(parents=True)
        work.mkdir(parents=True)

        (inp / "case.json").write_text(json.dumps(fx["case"], ensure_ascii=False), encoding="utf-8")
        for fname, content in fx["papers"].items():
            (inp / fname).write_text(json.dumps(content, ensure_ascii=False), encoding="utf-8")

        steps = 0
        _run_step("inspect_inputs", "--input", inp, "--work", work); steps += 1
        _run_step("find_paragraphs", "--para-dir", work / "paragraphs", "--overview"); steps += 1
        _run_step("graph_op", "init", "--graph", work / "graph.draft.json"); steps += 1

        batch_path = work / "batch.json"
        batch_path.write_text(json.dumps(fx["batch"], ensure_ascii=False), encoding="utf-8")
        _run_step("graph_op", "batch", "--graph", work / "graph.draft.json", "--para-dir", work / "paragraphs", "--spec", batch_path); steps += 1

        _run_step("align_candidates", "--graph", work / "graph.draft.json", "--out", work / "align_candidates.json"); steps += 1
        align_path = work / "alignment.json"
        align_path.write_text(json.dumps(fx["alignment"], ensure_ascii=False), encoding="utf-8")
        _run_step("apply_alignment", "--graph", work / "graph.draft.json", "--alignment", align_path, "--para-dir", work / "paragraphs", "--out", work / "graph.aligned.json"); steps += 1

        qspec_path = work / "queries_spec.json"
        qspec_path.write_text(json.dumps(fx["queries"], ensure_ascii=False), encoding="utf-8")
        _run_step("query_kg", "--graph", work / "graph.aligned.json", "--batch", qspec_path, "--out-dir", work / "queries"); steps += 1

        _run_step("assemble_result", "--work", work, "--out", out, "--status", "success"); steps += 1
        _run_step("validate_result", "--result", out, "--paragraphs", work / "paragraphs", "--case", inp / "case.json"); steps += 1

        paras = load_paragraphs(work / "paragraphs")
        skill_result = json.loads(out.read_text(encoding="utf-8"))
        skill_align = {
            f"{p['a']}|{p['b']}": p["decision"]
            for p in skill_result.get("cross_paper_alignment", {}).get("pairs", [])
        }
        skill_metrics = _score_result(skill_result, paras, fx["case"], fx["expected_alignment"], skill_align, steps)
        base_metrics = _score_result(
            fx["baseline_result"], paras, fx["case"], fx["expected_alignment"],
            fx["baseline_alignment"], fx["baseline_requests"],
        )
        return {"id": fx["id"], "baseline": base_metrics, "skill": skill_metrics}


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--fixtures", default=str(SKILL_ROOT / "tests" / "fixtures" / "benchmark" / "cases.json"))
    ap.add_argument("--json-out")
    args = ap.parse_args()

    cases = json.loads(Path(args.fixtures).read_text(encoding="utf-8"))
    per_case = [evaluate_case(fx) for fx in cases]

    def aggregate(side: str):
        q_hits = sum(c[side]["quote_hits"] for c in per_case)
        q_tot = sum(c[side]["quote_total"] for c in per_case)
        v_hits = sum(c[side]["value_hits"] for c in per_case)
        v_tot = sum(c[side]["value_total"] for c in per_case)
        aligns = [c[side]["alignment_accuracy"] for c in per_case]
        return {
            "quote_hit_rate": round(q_hits / q_tot, 4) if q_tot else 0.0,
            "value_grounding_rate": round(v_hits / v_tot, 4) if v_tot else 0.0,
            "alignment_accuracy": round(sum(aligns) / len(aligns), 4),
            "total_self_loops": sum(c[side]["self_loops"] for c in per_case),
            "cases_passing_validator": sum(1 for c in per_case if c[side]["validator_errors"] == 0),
            "total_cases": len(per_case),
            "avg_requests": round(sum(c[side]["requests_used"] for c in per_case) / len(per_case), 2),
        }

    summary = {"synthetic_disclaimer": "Synthetic fixtures only; not official Harbor cases.", "per_case": per_case,
               "aggregate": {"baseline": aggregate("baseline"), "skill": aggregate("skill")}}
    if args.json_out:
        write_json(args.json_out, summary)
    print(json.dumps(summary, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
