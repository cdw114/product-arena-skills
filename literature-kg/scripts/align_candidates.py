#!/usr/bin/env python3
"""Phase C3 step 1: propose cross-paper alignment candidates (deterministic, no LLM).

Usage:
  python3 scripts/align_candidates.py --graph graph.draft.json --out align_candidates.json [--min-jaccard 0.6]

Candidate signals:
  exact_alias        normalised alias/canonical match across two nodes from different sources
  acronym_match      initialism / acronym match (e.g. "GNN" <-> "Graph Neural Network")
  containment        one name is a substring of the other (e.g. "RoBERTa" ⊂ "RoBERTa-large") -> FLAG: may be different object
  jaccard            token Jaccard on canonical names >= threshold, same type
  same_type_token    same type + one shared distinctive token (len>=4 or CJK bigram)
  cross_type_exact   exact normalized name match across different entity types -> FLAG: reconcile type

Same-source pairs are never proposed. Each pair appears at most once (with all triggered signals
listed in `signals`), along with embedded definitions, sample quotes, and reported values for T1..T4.
"""
from __future__ import annotations

import argparse
import itertools
import json
import re
import sys
sys.dont_write_bytecode = True
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from kg_common import load_graph, norm, write_json  # noqa: E402

GENERIC_TERMS = {
    "cnn", "rnn", "lstm", "transformer", "bert", "gpt", "gnn", "svm", "random forest", "xgboost",
    "pla", "pva", "peg", "pet", "plga", "hydrogel", "serum", "plasma", "blood", "water", "saline",
    "_dataset", "corpus", "benchmark", "encoder", "decoder", "resnet", "vit", "mae", "mse", "rmse",
    "accuracy", "precision", "recall", "f1", "auc", "cross-validation", "k-fold",
}
STOP = {
    "the", "of", "a", "an", "and", "or", "in", "on", "for", "with", "by", "to",
    "via", "using", "based", "from", "at", "as",
}
_CJK_RUN = re.compile(r"[\u4e00-\u9fff]+")


def _has_cjk(s: str) -> bool:
    return bool(_CJK_RUN.search(s or ""))


def toks(s: str) -> set[str]:
    out = set()
    for t in norm(s).split():
        if t in STOP:
            continue
        if _has_cjk(t):
            if len(t) >= 2:
                out.add(t)
                for run in _CJK_RUN.findall(t):
                    for i in range(len(run) - 1):
                        out.add(run[i:i + 2])
        elif len(t) > 1:
            out.add(t)
    return out


def acronym_of(s: str) -> set[str]:
    """Generate candidate lowercase initialisms from multi-word names."""
    words = [w for w in norm(s).split() if w]
    if len(words) < 2:
        return set()
    acrs = set()
    full_init = "".join(w[0] for w in words if w[0].isalnum())
    if len(full_init) >= 2 and full_init not in STOP:
        acrs.add(full_init)
    nostop = [w for w in words if w not in STOP]
    if len(nostop) >= 2:
        ns_init = "".join(w[0] for w in nostop if w[0].isalnum())
        if len(ns_init) >= 2 and ns_init not in STOP:
            acrs.add(ns_init)
    return acrs


def jaccard(a: set[str], b: set[str]) -> float:
    if not a or not b:
        return 0.0
    return len(a & b) / len(a | b)


def names_of(n) -> list[str]:
    return [n["canonical_name"]] + list(n.get("aliases", []))


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--graph", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--min-jaccard", type=float, default=0.6)
    ap.add_argument("--include-decided", action="store_true", help="include pairs already decided in alignment_summary")
    a = ap.parse_args()
    g = load_graph(a.graph)

    decided_pairs = set()
    if not a.include_decided:
        for pair in g.get("alignment_summary", {}).get("pairs", []):
            if pair.get("decision") in ("merge", "keep_separate") and pair.get("a") and pair.get("b"):
                decided_pairs.add(frozenset((pair["a"], pair["b"])))

    def sources_of(n):
        return {e["source_id"] for e in n.get("evidence", [])}

    values_by_node = {}
    for e in g.get("edges", []):
        if e.get("type") == "reports_value":
            values_by_node.setdefault(e["src"], []).append({
                "metric": e.get("metric"),
                "value": e.get("value"),
                "unit": e.get("unit", ""),
                "conditions": e.get("conditions", ""),
                "source_id": (e.get("evidence") or [{}])[0].get("source_id"),
            })

    cands = []
    for x, y in itertools.combinations(g["nodes"], 2):
        if frozenset((x["id"], y["id"])) in decided_pairs:
            continue
        if sources_of(x) & sources_of(y):
            continue  # already co-sourced (already aligned or same paper)
        nx = {norm(s) for s in names_of(x) if norm(s)}
        ny = {norm(s) for s in names_of(y) if norm(s)}

        if x["type"] != y["type"]:
            shared_exact = sorted(nx & ny)
            if shared_exact:
                cands.append({
                    "a": x["id"], "b": y["id"], "type": x["type"], "type_b": y["type"],
                    "signal": "cross_type_exact", "signals": ["cross_type_exact"],
                    "name_a": x["canonical_name"], "name_b": y["canonical_name"],
                    "sources_a": sorted(sources_of(x)), "sources_b": sorted(sources_of(y)),
                    "definition_a": x.get("definition", ""), "definition_b": y.get("definition", ""),
                    "sample_quote_a": (x.get("evidence") or [{}])[0].get("quote", "")[:240],
                    "sample_quote_b": (y.get("evidence") or [{}])[0].get("quote", "")[:240],
                    "values_a": values_by_node.get(x["id"], []),
                    "values_b": values_by_node.get(y["id"], []),
                    "hint": "FLAG_type_mismatch_reconcile_before_merge",
                    "detail": f"shared normalized name {shared_exact} across types {x['type']} vs {y['type']}",
                    "tests_to_answer": [
                        "T1_same_real_world_object", "T2_conditions_samples_equivalent",
                        "T3_definitions_agree", "T4_value_conflict",
                    ],
                })
            continue

        triggers = []  # list of (signal, hint, detail)

        # 1. exact alias
        if nx & ny:
            triggers.append(("exact_alias", "likely_merge_if_T1_T2_pass", f"shared alias: {sorted(nx & ny)}"))

        # 2. acronym <-> full name
        acrx = set().union(*(acronym_of(s) for s in names_of(x)))
        acry = set().union(*(acronym_of(s) for s in names_of(y)))
        toks_x = set().union(*(toks(s) for s in names_of(x))) | nx
        toks_y = set().union(*(toks(s) for s in names_of(y))) | ny
        acr_hits = sorted((acrx & toks_y) | (acry & toks_x))
        if acr_hits and not (nx & ny):
            triggers.append(("acronym_match", "check_T1_acronym_vs_full_name", f"acronym match: {acr_hits}"))

        # 3. containment (require word-boundary match or length >= 5 to avoid short acronym substrings like ELU in ReLU)
        if not (nx & ny):
            for p, q in itertools.product(nx, ny):
                if len(p) >= 3 and len(q) >= 3 and p != q and (p in q or q in p):
                    sh, lg = (p, q) if len(p) <= len(q) else (q, p)
                    if len(sh) < 5 and not re.search(rf"(?<!\w){re.escape(sh)}(?!\w)", lg):
                        continue
                    generic = sh in GENERIC_TERMS or any(sh.startswith(gt) for gt in GENERIC_TERMS if gt.isalpha())
                    triggers.append((
                        "containment",
                        "FLAG_possible_different_object" if not generic else "FLAG_generic_term_class_instance_candidate",
                        f"'{sh}' is contained in both names" + (" (generic term)" if generic else ""),
                    ))
                    break

        # 4. jaccard
        j = jaccard(toks(x["canonical_name"]), toks(y["canonical_name"]))
        if j >= a.min_jaccard and not (nx & ny):
            triggers.append(("jaccard", "check_T1", f"token jaccard={j:.2f}"))

        # 5. same type + shared distinctive token
        shared_toks = toks(x["canonical_name"]) & toks(y["canonical_name"])
        distinctive = {t for t in shared_toks if (len(t) >= 4 or (_has_cjk(t) and len(t) >= 2)) and not t.startswith("_")}
        if distinctive and not (nx & ny):
            generic = {t for t in distinctive if t in GENERIC_TERMS}
            triggers.append((
                "same_type_token",
                "FLAG_generic_term_class_instance_candidate" if generic else "weak_check_T1",
                f"shared tokens: {sorted(distinctive)}" + (f" generic: {sorted(generic)}" if generic else ""),
            ))

        if not triggers:
            continue

        primary_signal, primary_hint, primary_detail = triggers[0]
        cands.append({
            "a": x["id"], "b": y["id"], "type": x["type"], "type_b": y["type"],
            "signal": primary_signal,
            "signals": [sig for sig, _, _ in triggers],
            "name_a": x["canonical_name"], "name_b": y["canonical_name"],
            "sources_a": sorted(sources_of(x)), "sources_b": sorted(sources_of(y)),
            "definition_a": x.get("definition", ""), "definition_b": y.get("definition", ""),
            "sample_quote_a": (x.get("evidence") or [{}])[0].get("quote", "")[:240],
            "sample_quote_b": (y.get("evidence") or [{}])[0].get("quote", "")[:240],
            "values_a": values_by_node.get(x["id"], []),
            "values_b": values_by_node.get(y["id"], []),
            "hint": primary_hint,
            "detail": "; ".join(det for _, _, det in triggers),
            "tests_to_answer": [
                "T1_same_real_world_object", "T2_conditions_samples_equivalent",
                "T3_definitions_agree", "T4_value_conflict",
            ],
        })

    out = {
        "graph": a.graph,
        "n_candidates": len(cands),
        "candidates": cands,
        "note": "Candidates only. Decide each with the LLM using the quotes; not every alias must merge.",
    }
    write_json(a.out, out)
    by = {}
    for c in cands:
        by[c["signal"]] = by.get(c["signal"], 0) + 1
    print(json.dumps({"n_candidates": len(cands), "by_signal": by}, ensure_ascii=False))
    for c in cands:
        print(f"  [{c['signal']:<16}] {c['name_a']!r}  <->  {c['name_b']!r}   ({c['hint']})")


if __name__ == "__main__":
    main()
