#!/usr/bin/env python3
"""Apply reviewed alignment decisions while preserving source-local observations."""
from __future__ import annotations

import argparse
import json
import sys
sys.dont_write_bytecode = True
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from kg_common import (  # noqa: E402
    ATTRIBUTIONS, ATTR_RANK, CONF_RANK, STRENGTH_RANK, append_change_log,
    evidence_sources, load_graph, load_paragraphs, node_index, norm,
    normalize_number_str, quote_in_text, read_json, stable_token,
    suggest_quote_fix, write_json,
)
from evidence_review import edge_conflict


def append_unique(target, items):
    for item in items:
        if item not in target:
            target.append(item)


def conflicting_values(edges, a, b):
    def observations(node_id):
        values = {}
        for edge in edges:
            if edge["type"] != "reports_value" or edge["src"] != node_id or edge.get("value") is None:
                continue
            fields = edge.get("observation") or {}
            scope = tuple((field, norm(str(fields[field]["value"]))) for field in (
                "population", "group", "comparator", "timepoint", "method", "date", "denominator_basis", "effect_type"
            ) if field in fields)
            key = (norm(edge.get("metric") or edge["dst"]), norm(edge.get("unit", "")), norm(edge.get("conditions", "")), scope)
            raw_val = str(edge["value"]).strip()
            val_key = (normalize_number_str(raw_val) or norm(raw_val),
                       str(fields.get("operator", {}).get("value", "")),
                       str(fields.get("denominator", {}).get("value", "")))
            values.setdefault(key, set()).add(val_key)
        return values

    left, right = observations(a), observations(b)
    return any(left[key] != right[key] for key in left.keys() & right.keys())


def merge_edges(edges):
    facts = {}
    for edge in edges:
        # Reported values remain paper-local, even when two papers report identical values.
        key = (
            edge["type"], edge["src"], edge["dst"], edge.get("conditions", ""),
            edge.get("metric"), edge.get("value"), edge.get("unit", ""),
            tuple(evidence_sources(edge)) if edge["type"] == "reports_value" else (),
            json.dumps(edge.get("observation"), sort_keys=True),
            edge.get("claim_kind"), json.dumps(edge.get("conflict"), sort_keys=True),
        )
        if key in facts:
            kept = facts[key]
            append_unique(kept["evidence"], edge.get("evidence", []))
            if ATTR_RANK.get(edge.get("attribution", ""), 0) > ATTR_RANK.get(kept.get("attribution", ""), 0):
                kept["attribution"] = edge["attribution"]
            if STRENGTH_RANK.get(edge.get("evidence_strength", ""), 0) > STRENGTH_RANK.get(kept.get("evidence_strength", ""), 0):
                kept["evidence_strength"] = edge["evidence_strength"]
            if CONF_RANK.get(edge.get("confidence", ""), 0) > CONF_RANK.get(kept.get("confidence", ""), 0):
                kept["confidence"] = edge["confidence"]
        else:
            facts[key] = edge
    for edge in facts.values():
        edge["cross_paper"] = len(evidence_sources(edge)) >= 2
    return list(facts.values())


def _verify_relation_evidence(evidence, paras, label):
    if paras is None:
        return
    for idx, ev in enumerate(evidence):
        if not isinstance(ev, dict):
            raise ValueError(f"{label}: relation_evidence[{idx}] must be an object")
        sid, pid, quote = ev.get("source_id"), ev.get("paragraph_id"), ev.get("quote")
        p = paras.get((sid, pid))
        if p is None:
            raise ValueError(f"{label}: paragraph {sid}/{pid} not in store")
        if not quote_in_text(quote, p["text"]):
            hint = suggest_quote_fix(quote or "", p["text"])
            raise ValueError(f"{label}: quote not found in {sid}/{pid}: {str(quote)[:80]!r} | closest verbatim: {hint!r}")


def apply_decisions(graph, pairs, allow_conflict, paras=None):
    prior_summary = graph.get("alignment_summary") or {}
    nodes = node_index(graph)
    originals = nodes.copy()
    absorbed = {}
    summary = {key: [] for key in ("pairs", "merged", "kept_separate", "uncertain", "conflicts", "dropped_self_loops")}
    pre_self_loops = {e["id"] for e in graph["edges"] if e["src"] == e["dst"]}

    def survivor(node_id):
        while node_id in absorbed:
            node_id = absorbed[node_id]
        return node_id

    for pair in pairs:
        a, b, decision = pair["a"], pair["b"], pair["decision"]
        if a not in originals or b not in originals or a == b:
            raise ValueError(f"invalid alignment pair {a} / {b}")
        if decision not in ("merge", "keep_separate", "uncertain"):
            raise ValueError(f"invalid alignment decision: {decision}")
        if decision == "merge":
            basis = pair.get("merge_basis")
            if not isinstance(basis, list) or not basis or not all(isinstance(item, str) and item.strip() for item in basis):
                raise ValueError(f"merge {a} / {b} requires a nonempty merge_basis")
        elif not (pair.get("reason") or pair.get("conflict")):
            raise ValueError(f"{decision} {a} / {b} requires a reason")
        recorded = dict(pair)
        for side, node_id in (("a", a), ("b", b)):
            observed = originals[node_id].get("evidence", [])
            if observed:
                recorded.setdefault(f"evidence_{side}", observed[0])
        summary["pairs"].append(recorded)

    for pair in summary["pairs"]:
        if pair["decision"] != "merge":
            continue
        a, b = survivor(pair["a"]), survivor(pair["b"])
        if a == b:
            continue
        left, right = nodes[a], nodes[b]
        if left["type"] != right["type"]:
            raise ValueError(f"cannot merge different entity types: {a} / {b}")
        if conflicting_values(graph["edges"], a, b) and not (allow_conflict and pair.get("conflict")):
            raise ValueError(f"comparable reports_value edges disagree for {a} / {b}; record the conflict and use --allow-conflict")
        append_unique(
            left.setdefault("aliases", []),
            [name for name in [right["canonical_name"], *right.get("aliases", [])]
             if name != left["canonical_name"]],
        )
        append_unique(left["evidence"], right["evidence"])
        left["sources"] = evidence_sources(left)
        replaced_def = None
        if right.get("definition"):
            if not left.get("definition"):
                left["definition"] = right["definition"]
            elif (
                ATTR_RANK.get(right.get("attribution", ""), 0) > ATTR_RANK.get(left.get("attribution", ""), 0)
                and left["definition"].startswith("As reported by ")
            ):
                replaced_def = left["definition"]
                left["definition"] = right["definition"]
        if ATTR_RANK.get(right.get("attribution", ""), 0) > ATTR_RANK.get(left.get("attribution", ""), 0):
            left["attribution"] = right["attribution"]
        if CONF_RANK.get(right.get("confidence", ""), 0) > CONF_RANK.get(left.get("confidence", ""), 0):
            left["confidence"] = right["confidence"]
        left["merged_from"] = sorted(set(left.get("merged_from", []) + [b] + right.get("merged_from", [])) - {a})
        append_unique(left.setdefault("merge_basis", []), pair["merge_basis"])
        note_entry = {"merged": b, "basis": pair["merge_basis"], "conflict": pair.get("conflict")}
        new_cname = pair.get("canonical_name")
        if isinstance(new_cname, str) and new_cname.strip() and new_cname.strip() != left["canonical_name"]:
            old_cname = left["canonical_name"]
            new_cname = new_cname.strip()
            append_unique(left.setdefault("aliases", []), [old_cname])
            left["canonical_name"] = new_cname
            left["aliases"] = [al for al in left["aliases"] if al != new_cname]
            note_entry["renamed_from"] = old_cname
        if replaced_def:
            note_entry["replaced_cited_definition"] = replaced_def
        left.setdefault("merge_notes", []).append(note_entry)
        for edge in graph["edges"]:
            for endpoint in ("src", "dst"):
                if edge[endpoint] == b:
                    edge[endpoint] = a
        absorbed[b] = a
        del nodes[b]
        summary["merged"].append({"a": a, "b": b, "basis": pair["merge_basis"], "conflict": pair.get("conflict")})

    for pair in summary["pairs"]:
        a, b, decision = pair["a"], pair["b"], pair["decision"]
        left, right = survivor(a), survivor(b)
        reason = pair.get("reason") or pair.get("conflict")
        resolution = {
            "merge": "merged_with_conditions_recorded",
            "keep_separate": "kept_separate",
            "uncertain": "unresolved",
        }[decision]
        if decision != "merge":
            if left == right:
                raise ValueError(f"merge would override {decision} decision for {a} / {b}")
            summary["kept_separate" if decision == "keep_separate" else "uncertain"].append(
                {"a": a, "b": b, "reason": reason, "relation": pair.get("relation")})
        if decision == "keep_separate" and pair.get("relation"):
            relation = pair["relation"]
            evidence = pair.get("relation_evidence")
            allowed_rels = ("related_to", "instance_of", "contradicts", "compared_with", "extends", "outperforms")
            if relation not in allowed_rels or not isinstance(evidence, list) or not evidence:
                raise ValueError(f"{a} / {b}: explicit relation requires a supported type {allowed_rels} and relation_evidence")
            _verify_relation_evidence(evidence, paras, f"{a} / {b}")
            ev_attr = evidence[0].get("attribution", "author")
            edge_attr = ev_attr if ev_attr in ATTRIBUTIONS else "author"
            edge_id = f"E:{relation}:{stable_token(json.dumps([left, right]))}"
            relation_edge = {
                "id": edge_id,
                "type": relation,
                "src": left,
                "dst": right,
                "evidence": evidence,
                "conditions": "",
                "confidence": "low",
                "evidence_strength": "indirect",
                "attribution": edge_attr,
                "provenance": {"extraction": "alignment"},
                "note": reason,
            }
            if relation == "contradicts":
                relation_edge["conflict"] = pair.get("relation_conflict")
                if not edge_conflict(relation_edge):
                    raise ValueError(f"{a} / {b}: contradicts requires relation_conflict with both comparable citations")
            graph["edges"].append(relation_edge)
        if pair.get("conflict") or pair.get("conflict_kind"):
            kind = {"merge": "value_conflict", "keep_separate": "different_object", "uncertain": "ambiguous_alias"}[decision]
            summary["conflicts"].append({
                "a": a, "b": b,
                "kind": pair.get("conflict_kind", kind),
                "description": pair.get("conflict") or reason,
                "evidence_a": pair.get("evidence_a"),
                "evidence_b": pair.get("evidence_b"),
                "resolution": resolution,
            })

    kept_edges = []
    for edge in graph["edges"]:
        if edge["src"] == edge["dst"] and edge["id"] not in pre_self_loops:
            summary["dropped_self_loops"].append({"id": edge["id"], "type": edge["type"], "node": edge["src"]})
            if conflict := edge_conflict(edge):
                summary["conflicts"].append({**conflict, "resolution": "merged_with_conditions_recorded"})
            continue
        kept_edges.append(edge)

    graph["nodes"] = list(nodes.values())
    graph["edges"] = merge_edges(kept_edges)

    def _pair_key(p):
        return frozenset((p.get("a"), p.get("b")))

    new_final_keys = {
        _pair_key(p) for p in summary["pairs"] if p.get("decision") in ("merge", "keep_separate")
    }
    combined = {key: [] for key in ("pairs", "merged", "kept_separate", "uncertain", "conflicts", "dropped_self_loops")}
    for p in prior_summary.get("pairs", []):
        if p.get("decision") == "uncertain" and _pair_key(p) in new_final_keys:
            continue
        combined["pairs"].append(p)
    for p in summary["pairs"]:
        if not any(_pair_key(existing) == _pair_key(p) and existing.get("decision") == p.get("decision")
                   for existing in combined["pairs"]):
            combined["pairs"].append(p)
    for key in ("merged", "kept_separate", "conflicts", "dropped_self_loops"):
        append_unique(combined[key], prior_summary.get(key, []))
        append_unique(combined[key], summary[key])
    for u in prior_summary.get("uncertain", []):
        if _pair_key(u) not in new_final_keys:
            append_unique(combined["uncertain"], [u])
    append_unique(combined["uncertain"], summary["uncertain"])

    graph["alignment_summary"] = combined
    return summary


def compute_incremental_diff(base_graph, aligned_graph, summary):
    base_nids = {n["id"] for n in base_graph.get("nodes", [])}
    base_eids = {e["id"] for e in base_graph.get("edges", [])}
    aligned_nids = {n["id"] for n in aligned_graph.get("nodes", [])}
    aligned_eids = {e["id"] for e in aligned_graph.get("edges", [])}
    return {
        "base_nodes": len(base_nids),
        "base_edges": len(base_eids),
        "added_nodes": sorted(aligned_nids - base_nids),
        "added_edges": sorted(aligned_eids - base_eids),
        "preserved_ids": sorted(base_nids & aligned_nids),
        "merged_nodes": summary.get("merged", []),
        "kept_separate": summary.get("kept_separate", []),
        "new_conflicts": summary.get("conflicts", []),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--graph", required=True)
    parser.add_argument("--alignment", required=True)
    parser.add_argument("--out", required=True)
    parser.add_argument("--para-dir", default=None, help="optional paragraph store to verify relation_evidence")
    parser.add_argument("--base-graph", default=None, help="optional prior graph for incremental diff")
    parser.add_argument("--incremental-out", default=None, help="optional path to write incremental.json")
    parser.add_argument("--allow-conflict", action="store_true")
    args = parser.parse_args()
    graph = load_graph(args.graph)
    alignment = read_json(args.alignment)
    pairs = alignment if isinstance(alignment, list) else alignment["pairs"]
    paras = load_paragraphs(args.para_dir) if args.para_dir else None
    try:
        summary = apply_decisions(graph, pairs, args.allow_conflict, paras=paras)
    except (ValueError, KeyError) as exc:
        sys.exit(f"REFUSED: {exc}")
    write_json(args.out, graph)
    if args.incremental_out:
        base = load_graph(args.base_graph) if args.base_graph else {"nodes": [], "edges": []}
        write_json(args.incremental_out, compute_incremental_diff(base, graph, summary))
    work_dir = Path(args.out).parent
    if (work_dir / "input_inventory.json").exists():
        append_change_log(
            work_dir,
            "apply_alignment",
            f"merged={len(summary['merged'])}, kept_separate={len(summary['kept_separate'])}, uncertain={len(summary['uncertain'])}",
        )
    print(json.dumps({key: len(value) for key, value in summary.items()}))


if __name__ == "__main__":
    main()
