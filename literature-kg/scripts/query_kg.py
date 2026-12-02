#!/usr/bin/env python3
"""Phase C4: execute graph queries. Every result carries evidence copied from the graph.

Usage:
  python3 scripts/query_kg.py --graph graph.aligned.json --query NAME [args] --out queries/Q1.json
  python3 scripts/query_kg.py --graph graph.aligned.json --batch queries_spec.json --out-dir queries/

Queries:
  neighbors   --node ID [--edge-type T] [--hops 1|2]
  path        --src ID --dst ID [--undirected]
  by_source   --source SOURCE_ID [--edge-type T]
  cross_paper [--edge-type T]
  compare     --a ID --b ID [--edge-type T]
  conflicts
  used_by     --node METHOD_ID
  reports     --node ID [--source SOURCE_ID] [--report-condition TEXT] [--report-column LABEL]
  type        --type T
  search      --pattern REGEX [--type T] [--edge-type T]

Honest negative / zero-result flags:
  --verified-empty          confirm an empty query result (e.g., 0 conflicts) with a direct --answer
  --not-reported REASON     mark a planned question as legitimately unreported in the corpus
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
sys.dont_write_bytecode = True
from collections import deque
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parent))
from kg_common import load_graph, write_json, evidence_sources, evidence_anchor  # noqa: E402
from evidence_review import edge_conflict, limitation_errors, resolve_claims


def subgraph(g, node_ids, edge_ids):
    ns = [n for n in g["nodes"] if n["id"] in node_ids]
    es = [e for e in g["edges"] if e["id"] in edge_ids]
    return {"nodes": ns, "edges": es}


def collect_evidence(nodes, edges, source=None):
    out, seen = [], set()
    for item in list(nodes) + list(edges):
        for e in item.get("evidence", []):
            if source and e.get("source_id") != source:
                continue
            k = (item["id"], evidence_anchor(e), e.get("attribution"), e.get("evidence_strength"), e.get("visual_id"))
            if k in seen:
                continue
            seen.add(k)
            out.append({**e, "attached_to": item["id"]})
    return out


def result(nodes, edges, unresolvable, source=None):
    return {
        "nodes": [n["id"] for n in nodes],
        "edges": [e["id"] for e in edges],
        "node_details": [
            {"id": n["id"], "type": n["type"], "canonical_name": n["canonical_name"], "sources": evidence_sources(n)}
            for n in nodes
        ],
        "edge_details": [
            {"id": e["id"], "type": e["type"], "src": e["src"], "dst": e["dst"],
             "conditions": e.get("conditions", ""), "sources": evidence_sources(e)}
            for e in edges
        ],
        "evidence": collect_evidence(nodes, edges, source),
        "unresolvable": unresolvable or [],
    }


def q_neighbors(g, a):
    ni = {n["id"]: n for n in g["nodes"]}
    if a.node not in ni:
        return None, [f"node {a.node} not in graph"]
    frontier = {a.node}
    visited = set()
    hops = a.hops or 1
    picked_edges = set()
    for _ in range(hops):
        nxt = set()
        for e in g["edges"]:
            if a.edge_type and e["type"] != a.edge_type:
                continue
            if e["src"] in frontier and e["dst"] not in visited:
                nxt.add(e["dst"]); picked_edges.add(e["id"])
            if e["dst"] in frontier and e["src"] not in visited:
                nxt.add(e["src"]); picked_edges.add(e["id"])
        visited |= frontier
        frontier = nxt
        if not frontier:
            break
    visited |= frontier
    return subgraph(g, visited, picked_edges), []


def q_path(g, a):
    ni = {n["id"]: n for n in g["nodes"]}
    if a.src not in ni or a.dst not in ni:
        return None, [f"node(s) not in graph: {a.src if a.src not in ni else ''} {a.dst if a.dst not in ni else ''}"]
    undirected = bool(getattr(a, "undirected", False))
    adj = {}
    for e in g["edges"]:
        if getattr(a, "edge_type", None) and e["type"] != a.edge_type:
            continue
        adj.setdefault(e["src"], []).append((e["dst"], e["id"], e["type"], "forward"))
        if undirected:
            adj.setdefault(e["dst"], []).append((e["src"], e["id"], e["type"], "reverse"))
    prev = {a.src: (None, None, None, None)}
    dq = deque([a.src])
    while dq:
        u = dq.popleft()
        if u == a.dst:
            break
        for v, eid, etype, direction in adj.get(u, []):
            if v not in prev:
                prev[v] = (u, eid, etype, direction)
                dq.append(v)
    if a.dst not in prev:
        kind = "path" if undirected else "directed path"
        return subgraph(g, {a.src, a.dst}, set()), [f"no {kind} from {a.src} to {a.dst}"]
    path_e, steps, cur = [], [], a.dst
    while prev[cur][0] is not None:
        u, eid, etype, direction = prev[cur]
        path_e.append(eid)
        steps.append({"from": u, "to": cur, "edge": eid, "type": etype, "direction": direction})
        cur = u
    steps.reverse()
    path_e = set(path_e)
    node_ids = {a.src, a.dst} | {e["src"] for e in g["edges"] if e["id"] in path_e} | {e["dst"] for e in g["edges"] if e["id"] in path_e}
    sg = subgraph(g, node_ids, path_e)
    sg["path_steps"] = steps
    return sg, []


def _route_edge_ids(route, key):
    ids = route[key]
    if not isinstance(ids, list) or not ids or any(not isinstance(eid, str) or not eid for eid in ids):
        raise ValueError(f"route {key} must be a nonempty list of edge IDs")
    if len(ids) != len(set(ids)):
        raise ValueError(f"route {key} must not repeat an edge")
    return ids


def _ordered_route(graph, route, indexed_edges):
    src, dst = route["src"], route["dst"]
    steps, visited = [], {src}
    current = src
    edge_ids = _route_edge_ids(route, "edge_ids")
    for eid in edge_ids:
        edge = indexed_edges.get(eid)
        if not edge or edge["src"] != current or edge["dst"] in visited:
            raise ValueError(f"edge {eid} cannot continue the directed route from {current}")
        if route.get("edge_type") and edge["type"] != route["edge_type"]:
            raise ValueError(f"edge {eid} does not match route edge_type")
        steps.append({"from": current, "to": edge["dst"], "edge": eid, "type": edge["type"], "direction": "forward"})
        current = edge["dst"]
        visited.add(current)
    if current != dst:
        raise ValueError(f"directed route ends at {current}, expected {dst}")
    return {**subgraph(graph, visited, set(edge_ids)), "path_steps": steps}


def q_paths(g, a):
    if not isinstance(a.routes, list) or not a.routes:
        raise ValueError("paths requires a nonempty list of routes")
    nodes, edges, paths, gaps = set(), set(), [], []
    indexed_edges = {edge["id"]: edge for edge in g["edges"]}
    for route in a.routes:
        if not isinstance(route, dict) or not route.get("src") or not route.get("dst") or route["src"] == route["dst"]:
            raise ValueError("each directed route requires distinct src and dst")
        if "edge_ids" in route:
            sg, missing = _ordered_route(g, route, indexed_edges), []
        else:
            sg, missing = q_path(g, SimpleNamespace(src=route["src"], dst=route["dst"], edge_type=route.get("edge_type")))
        if sg:
            nodes.update(n["id"] for n in sg["nodes"])
            edges.update(e["id"] for e in sg["edges"])
        gaps.extend(missing)
        path = {"src": route["src"], "dst": route["dst"], "path_steps": (sg or {}).get("path_steps", [])}
        if "observation_edges" in route:
            observation_edges = _route_edge_ids(route, "observation_edges")
            route_nodes = {step[key] for step in path["path_steps"] for key in ("from", "to")}
            for eid in observation_edges:
                edge = indexed_edges.get(eid)
                if not edge or edge["type"] != "reports_value" or not edge.get("observation") or (
                    route_nodes.isdisjoint((edge["src"], edge["dst"]))
                ):
                    raise ValueError(f"observation edge {eid} must attach to a node on the directed route")
                nodes.update((edge["src"], edge["dst"]))
                edges.add(eid)
            path["observation_edges"] = observation_edges
        paths.append(path)
    result = subgraph(g, nodes, edges)
    result["paths"] = paths
    return result, gaps


def q_by_source(g, a):
    ns = [n for n in g["nodes"] if a.source in evidence_sources(n)]
    es = [e for e in g["edges"] if a.source in evidence_sources(e)
          and (not getattr(a, "edge_type", None) or e["type"] == a.edge_type)]
    if not ns and not es:
        return subgraph(g, set(), set()), [f"no node/edge with source {a.source}"]
    ids = {n["id"] for n in ns} | {e[key] for e in es for key in ("src", "dst")}
    return subgraph(g, ids, {e["id"] for e in es}), []


def q_cross_paper(g, a):
    ns = [n for n in g["nodes"] if len(evidence_sources(n)) >= 2]
    es = [e for e in g["edges"] if len(evidence_sources(e)) >= 2
          and (not getattr(a, "edge_type", None) or e["type"] == a.edge_type)]
    if getattr(a, "edge_type", None):
        ids = {e[key] for e in es for key in ("src", "dst")}
        return subgraph(g, ids, {e["id"] for e in es}), [] if es else [f"no cross-paper {a.edge_type} edge in the graph"]
    ids = {n["id"] for n in ns} | {e[key] for e in es for key in ("src", "dst")}
    return subgraph(g, ids, {e["id"] for e in es}), [] if ns or es else ["no cross-paper item in the graph"]


def q_compare(g, a):
    ni = {n["id"]: n for n in g["nodes"]}
    unres = [f"node {x} not in graph" for x in (a.a, a.b) if x not in ni]
    if unres:
        return None, unres
    ids = {a.a, a.b}
    es = [e for e in g["edges"] if (e["src"] in ids or e["dst"] in ids)
          and (not getattr(a, "edge_type", None) or e["type"] == a.edge_type)]
    sg = subgraph(g, ids | {e[key] for e in es for key in ("src", "dst")}, {e["id"] for e in es})
    table = {}
    for n in sg["nodes"]:
        if n["id"] not in ids:
            continue
        for ev in n["evidence"]:
            table.setdefault(ev["source_id"], {}).setdefault(n["id"], []).append(ev["quote"])
    sg["compare_table"] = table
    sg["per_source_values"] = [
        {
            "source_id": s,
            "edge": e["id"],
            "src": e["src"],
            "src_name": ni.get(e["src"], {}).get("canonical_name", ""),
            "dst": e["dst"],
            "dst_name": ni.get(e["dst"], {}).get("canonical_name", ""),
            "metric": e.get("metric"),
            "value": e.get("value"),
            "unit": e.get("unit", ""),
            "conditions": e.get("conditions", ""),
        }
        for e in es if e["type"] == "reports_value" for s in evidence_sources(e)
    ]
    sg["direct_edges"] = [
        {"id": e["id"], "type": e["type"], "src": e["src"], "dst": e["dst"], "conditions": e.get("conditions", "")}
        for e in es if {e["src"], e["dst"]} <= ids
    ]
    return sg, []


def q_conflicts(g, a):
    edge_records = [(e, entry) for e in g["edges"] if (entry := edge_conflict(e))]
    es = [e for e, _ in edge_records]
    ns = [n for n in g["nodes"] if n["id"] in {x for e in es for x in (e["src"], e["dst"])}]
    raw_conflicts = [entry for _, entry in edge_records] + list(g.get("alignment_summary", {}).get("conflicts", []))
    for c in g.get("merge_conflicts", []):
        if c not in raw_conflicts:
            raw_conflicts.append(c)
    seen_c, conflicts = set(), []
    for c in raw_conflicts:
        if c.get("kind") in ("value_conflict", "source_discrepancy") and (
            not c.get("evidence_a") or not c.get("evidence_b")
            or evidence_anchor(c["evidence_a"]) == evidence_anchor(c["evidence_b"])
        ):
            continue
        key = (c.get("a"), c.get("b"), c.get("kind"), c.get("description"))
        if key not in seen_c:
            seen_c.add(key)
            conflicts.append(c)
    involved = {c[k] for c in conflicts for k in ("a", "b") if c.get(k)}
    ids = {n["id"] for n in ns} | {
        n["id"] for n in g["nodes"]
        if n["id"] in involved or involved.intersection(n.get("merged_from", []))
    }
    sg = subgraph(g, ids, {e["id"] for e in es})
    sg["merge_conflicts"] = conflicts
    return sg, [] if es or conflicts else ["no conflict recorded in the graph"]


def q_used_by(g, a):
    ni = {n["id"]: n for n in g["nodes"]}
    if a.node not in ni:
        return None, [f"node {a.node} not in graph"]
    es = [e for e in g["edges"] if e["dst"] == a.node and e["type"] == "uses"]
    ns = [n for n in g["nodes"] if n["id"] == a.node or n["id"] in {e["src"] for e in es}]
    return subgraph(g, {n["id"] for n in ns}, {e["id"] for e in es}), [] if es else [f"no uses edge targets {a.node}"]


def q_reports(g, a):
    ni = {n["id"]: n for n in g["nodes"]}
    if a.node not in ni:
        return None, [f"node {a.node} not in graph"]
    conditions = getattr(a, "report_conditions", None)
    columns = getattr(a, "report_columns", None)
    source = getattr(a, "source", None)
    for name, values in (("report_conditions", conditions), ("report_columns", columns)):
        if values is not None and (not isinstance(values, list) or not values
                                   or any(not isinstance(v, str) or not v.strip() for v in values)):
            raise ValueError(f"{name} must be a nonempty list of exact labels")
    es = [
        e for e in g["edges"]
        if a.node in (e["src"], e["dst"]) and e["type"] == "reports_value"
        and (not source or source in evidence_sources(e))
        and (conditions is None or e.get("conditions", "") in conditions)
        and (columns is None or e.get("observation", {}).get("value", {}).get("table_cell", {}).get("column") in columns)
    ]
    ids = {a.node} | {x for e in es for x in (e["src"], e["dst"])}
    sg = subgraph(g, ids, {e["id"] for e in es})
    sg["per_source_values"] = [
        {
            "source_id": s,
            "edge": e["id"],
            "src": e["src"],
            "src_name": ni.get(e["src"], {}).get("canonical_name", ""),
            "dst": e["dst"],
            "dst_name": ni.get(e["dst"], {}).get("canonical_name", ""),
            "metric": e.get("metric"),
            "value": e.get("value"),
            "unit": e.get("unit", ""),
            "conditions": e.get("conditions", ""),
            **({"observation": e["observation"]} if "observation" in e else {}),
        }
        for e in es for s in evidence_sources(e) if not source or s == source
    ]
    suffix = " matching the requested filters" if source or conditions or columns else ""
    return sg, [] if es else [f"no reports_value edge for {a.node}{suffix}"]


def q_type(g, a):
    ns = [n for n in g["nodes"] if n["type"] == a.type]
    return subgraph(g, {n["id"] for n in ns}, set()), [] if ns else [f"no node of type {a.type}"]


def q_search(g, a):
    rx = re.compile(a.pattern, re.I)
    matched_ids = set()
    for n in g["nodes"]:
        if getattr(a, "type", None) and n["type"] != a.type:
            continue
        hay = [n.get("canonical_name", ""), *n.get("aliases", []), n.get("definition", "")]
        hay.extend(ev.get("quote", "") for ev in n.get("evidence", []))
        if any(rx.search(text) for text in hay if text):
            matched_ids.add(n["id"])
    if not matched_ids:
        return subgraph(g, set(), set()), [f"no node matching pattern {a.pattern!r}"]
    es = [
        e for e in g["edges"]
        if (e["src"] in matched_ids or e["dst"] in matched_ids)
        and (not getattr(a, "edge_type", None) or e["type"] == a.edge_type)
    ]
    all_ids = matched_ids | {e[k] for e in es for k in ("src", "dst")}
    return subgraph(g, all_ids, {e["id"] for e in es}), []


Q = {
    "neighbors": q_neighbors,
    "path": q_path,
    "paths": q_paths,
    "by_source": q_by_source,
    "cross_paper": q_cross_paper,
    "compare": q_compare,
    "conflicts": q_conflicts,
    "used_by": q_used_by,
    "reports": q_reports,
    "type": q_type,
    "search": q_search,
}
def batch_operation(item):
    name = item.get("query")
    if not isinstance(name, str) or name not in Q:
        allowed = ", ".join(sorted(Q))
        raise ValueError(f"query must be an operation name ({allowed}); put arguments such as node beside query")
    return name


REQUIRED_ARGS = {
    "neighbors": ("node",),
    "path": ("src", "dst"),
    "paths": ("routes",),
    "by_source": ("source",),
    "compare": ("a", "b"),
    "used_by": ("node",),
    "reports": ("node",),
    "type": ("type",),
    "search": ("pattern",),
}
ARG_KEYS = ("node", "src", "dst", "source", "a", "b", "type", "edge_type", "hops", "pattern", "undirected", "routes",
            "report_conditions", "report_columns")


def execute_single(g, a, error_fn):
    recovery = g.get("reviewed_partial")
    if recovery:
        citations = {cite.get("item") for claim in a.claims or [] if isinstance(claim, dict)
                     for cite in claim.get("citations", []) if isinstance(cite, dict)}
        missing = citations.intersection(recovery["rejected_ids"])
        if missing:
            error_fn("Required evidence was withheld: " + ", ".join(sorted(missing)))
        signature = recovery["reviewed_queries"].get(getattr(a, "id", None))
        if (not signature or signature != getattr(a, "review_signature", None)
                or not citations or a.verified_empty):
            error_fn("Insufficient reviewed support for this question on the partial graph")
    for key in REQUIRED_ARGS.get(a.query, ()):
        if not getattr(a, key, None):
            error_fn(f"{a.query} requires --{key}")
    if a.hops < 1:
        error_fn("--hops must be positive")
    if a.not_reported and a.verified_empty:
        error_fn("--not-reported and --verified-empty cannot be used together")
    if (a.not_reported or a.verified_empty) and not str(a.answer or "").strip():
        error_fn("--not-reported and --verified-empty require a non-blank --answer")

    sg, unres = Q[a.query](g, a)
    extra_unres = [item.strip() for item in (a.unresolvable or "").split(";") if item.strip()]
    limitations = getattr(a, "limitations", None)
    if limitations is not None:
        for message in limitation_errors(limitations):
            error_fn(message)
        extra_unres += [entry["statement"] for entry in limitations if entry["blocking"]]
    gaps = unres + extra_unres
    r = None
    if sg is not None:
        r = result(sg["nodes"], sg["edges"], gaps, a.source if a.query in {"by_source", "reports"} else None)
        r.update({k: v for k, v in sg.items() if k not in ("nodes", "edges")})
    evidence = r["evidence"] if r else []
    support = list(a.support or [])
    claims = getattr(a, "claims", None)
    if claims is not None:
        try:
            items = {item["id"]: item for item in g["nodes"] + g["edges"]}
            answer, derived_support = resolve_claims(claims, items, r, evidence)
        except (AttributeError, KeyError, TypeError, ValueError) as exc:
            error_fn(str(exc))
        if a.answer and a.answer != answer:
            error_fn("answer differs from the rendered claims")
        if support and set(support) != set(derived_support):
            error_fn("support differs from the claim citations")
        a.answer, support = answer, derived_support
    valid_ids = {item["attached_to"] for item in evidence}
    if not set(support) <= valid_ids:
        bad_ids = [s for s in support if s not in valid_ids]
        avail = sorted(valid_ids)
        error_fn(
            f"--support contains ID(s) not in returned graph items with evidence: {bad_ids}; "
            f"valid returned IDs ({len(avail)}): {avail[:25]}"
        )

    verified_empty = False
    not_reported_reason = None
    if a.verified_empty:
        if r is None or r["nodes"] or r["edges"]:
            error_fn("--verified-empty requires a query returning 0 nodes and 0 edges")
        gaps = []
        r["unresolvable"] = []
        status = "ok"
        verified_empty = True
    elif a.not_reported:
        not_reported_reason = a.not_reported.strip()
        if not_reported_reason and not_reported_reason not in gaps:
            gaps.append(not_reported_reason)
        if r is not None:
            r["unresolvable"] = gaps
        status = "not_reported"
    else:
        status = "ok"
        if gaps:
            status = "partial" if r and (r["nodes"] or r["edges"]) and (not unres or str(a.answer or "").strip()) else "unresolvable"

    query_args = {}
    for k in ARG_KEYS:
        v = getattr(a, k, None)
        if k == "undirected":
            if v:
                query_args[k] = True
        elif v is not None:
            query_args[k] = v

    out = {
        "query": {"name": a.query, "args": query_args},
        "question": a.question,
        "answer": a.answer,
        "support": support,
        "result": r,
        "evidence": evidence,
        "unresolvable": gaps,
        "status": status,
    }
    if verified_empty:
        out["verified_empty"] = True
    if not_reported_reason:
        out["not_reported_reason"] = not_reported_reason
    if claims is not None:
        out["claims"] = claims
    if limitations is not None:
        out["limitations"] = limitations
    if a.id:
        out["id"] = a.id
    return out


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--graph", required=True)
    ap.add_argument("--query", choices=sorted(Q))
    ap.add_argument("--out")
    ap.add_argument("--batch", help="JSON spec file (list of query objects or {'queries': [...]})")
    ap.add_argument("--out-dir", help="directory to write batch query files (<id>.json)")
    ap.add_argument("--question", default="", help="natural-language question, copied to output")
    ap.add_argument("--id", help="stable question ID from scope.json")
    ap.add_argument("--answer", default="", help="direct answer supported by the specified graph items")
    ap.add_argument("--support", action="append", default=[], help="node or edge ID supporting the answer (repeatable)")
    ap.add_argument("--unresolvable", default="", help="semicolon-separated extra unresolvable notes")
    ap.add_argument("--not-reported", default="", help="reason why the requested information is absent from the corpus")
    ap.add_argument("--verified-empty", action="store_true", help="confirm an empty result is an honest negative finding")
    ap.add_argument("--node"); ap.add_argument("--src"); ap.add_argument("--dst"); ap.add_argument("--source")
    ap.add_argument("--a"); ap.add_argument("--b"); ap.add_argument("--type"); ap.add_argument("--edge-type")
    ap.add_argument("--pattern")
    ap.add_argument("--report-condition", dest="report_conditions", action="append")
    ap.add_argument("--report-column", dest="report_columns", action="append")
    ap.add_argument("--undirected", action="store_true")
    ap.add_argument("--hops", type=int, default=1)
    ap.add_argument("--probe", action="store_true", help="preview returned IDs and support_candidates without writing final files")
    a = ap.parse_args()

    g = load_graph(a.graph)

    def _probe_single(ns):
        for key in REQUIRED_ARGS.get(ns.query, ()):
            if not getattr(ns, key, None):
                raise ValueError(f"{ns.query} requires --{key}")
        if ns.hops < 1:
            raise ValueError("--hops must be positive")
        sg, unres = Q[ns.query](g, ns)
        r = result(sg["nodes"], sg["edges"], unres, ns.source if ns.query in {"by_source", "reports"} else None) if sg is not None else {
            "nodes": [], "edges": [], "evidence": [], "unresolvable": unres or [],
        }
        if sg is not None:
            r.update({k: v for k, v in sg.items() if k not in ("nodes", "edges")})
        entry = {
            "id": getattr(ns, "id", None),
            "query": ns.query,
            "status": "ok" if not unres else "empty_or_unresolvable",
            "nodes": r["nodes"],
            "edges": r["edges"],
            "support_candidates": sorted({ev["attached_to"] for ev in r["evidence"]}),
            "unresolvable": unres,
        }
        for extra_key in ("per_source_values", "merge_conflicts", "direct_edges", "path_steps", "paths"):
            if extra_key in r:
                entry[extra_key] = r[extra_key]
        return entry

    if a.batch:
        if not a.out_dir and not a.probe:
            ap.error("--batch requires --out-dir (or --probe)")
        spec = json.loads(Path(a.batch).read_text(encoding="utf-8-sig"))
        items = spec if isinstance(spec, list) else spec.get("queries", [])
        if not isinstance(items, list) or not items:
            ap.error("--batch spec must contain a non-empty list of queries")
        ids = [(item.get("id") if isinstance(item, dict) else None) or f"Q{i}"
               for i, item in enumerate(items, 1)]
        if any(not isinstance(qid, str) or Path(qid).name != qid
               or any(ch in qid for ch in '/\\:\0') or qid in {".", ".."} for qid in ids):
            ap.error("batch query IDs must be single filename components")
        if len({qid.casefold() for qid in ids}) != len(ids):
            ap.error("batch query IDs must be unique")
        if a.probe:
            probe_out = []
            err_cnt = 0
            for idx, item in enumerate(items, 1):
                qid = (item.get("id") if isinstance(item, dict) else None) or f"Q{idx}"
                try:
                    if not isinstance(item, dict):
                        raise ValueError("batch query entry must be an object")
                    qname = batch_operation(item)
                    ns = argparse.Namespace(
                        query=qname,
                        id=qid,
                        node=item.get("node"),
                        src=item.get("src"),
                        dst=item.get("dst"),
                        source=item.get("source"),
                        a=item.get("a"),
                        b=item.get("b"),
                        type=item.get("type"),
                        edge_type=item.get("edge_type"),
                        pattern=item.get("pattern"),
                        routes=item.get("routes"),
                        report_conditions=item.get("report_conditions"),
                        report_columns=item.get("report_columns"),
                        undirected=bool(item.get("undirected", False)),
                        hops=int(item.get("hops", 1)),
                    )
                    probe_out.append(_probe_single(ns))
                except (ValueError, TypeError) as exc:
                    err_cnt += 1
                    probe_out.append({"id": qid, "status": "error", "message": str(exc)})
            print(json.dumps({"probe": True, "errors": err_cnt, "queries": probe_out}, ensure_ascii=False, indent=2))
            if err_cnt:
                sys.exit(1)
            return
        out_dir = Path(a.out_dir)
        out_dir.mkdir(parents=True, exist_ok=True)
        summary = []
        error_count = 0

        def batch_err(msg):
            raise ValueError(msg)

        for idx, item in enumerate(items, 1):
            qid = (item.get("id") if isinstance(item, dict) else None) or f"Q{idx}"
            try:
                if not isinstance(item, dict):
                    raise ValueError("batch query entry must be an object")
                qname = batch_operation(item)
                raw_support = item.get("support", [])
                if isinstance(raw_support, str):
                    support_list = [raw_support] if raw_support.strip() else []
                elif isinstance(raw_support, list):
                    support_list = list(raw_support)
                else:
                    raise ValueError("support must be a list of IDs or a string")
                ns = argparse.Namespace(
                    query=qname,
                    id=qid,
                    question=item.get("question", ""),
                    answer=item.get("answer", ""),
                    support=support_list,
                    unresolvable=item.get("unresolvable", ""),
                    not_reported=item.get("not_reported", ""),
                    claims=item.get("claims"),
                    limitations=item.get("limitations"),
                    verified_empty=bool(item.get("verified_empty", False)),
                    node=item.get("node"),
                    src=item.get("src"),
                    dst=item.get("dst"),
                    source=item.get("source"),
                    a=item.get("a"),
                    b=item.get("b"),
                    type=item.get("type"),
                    edge_type=item.get("edge_type"),
                    pattern=item.get("pattern"),
                    routes=item.get("routes"),
                    report_conditions=item.get("report_conditions"),
                    report_columns=item.get("report_columns"),
                    undirected=bool(item.get("undirected", False)),
                    hops=int(item.get("hops", 1)),
                )
                if g.get("reviewed_partial"):
                    ns.review_signature = hashlib.sha256(
                        json.dumps(item, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
                out = execute_single(g, ns, batch_err)
                write_json(out_dir / f"{qid}.json", out)
                summary.append({
                    "id": qid,
                    "status": out["status"],
                    "nodes": len(out["result"]["nodes"]) if out["result"] else 0,
                    "edges": len(out["result"]["edges"]) if out["result"] else 0,
                })
            except (ValueError, TypeError) as exc:
                error_count += 1
                err_obj = {
                    "id": qid,
                    "status": "error",
                    "message": str(exc),
                    "question": item.get("question", "") if isinstance(item, dict) else "",
                }
                write_json(out_dir / f"{qid}.json", err_obj)
                summary.append({"id": qid, "status": "error", "message": str(exc)})
        print(json.dumps({
            "executed": len(summary),
            "succeeded": len(summary) - error_count,
            "errors": error_count,
            "queries": summary,
        }, ensure_ascii=False))
        if error_count:
            sys.exit(1)
        return

    if a.probe:
        if not a.query:
            ap.error("--query is required with --probe")
        try:
            print(json.dumps(_probe_single(a), ensure_ascii=False, indent=2))
        except (ValueError, TypeError) as exc:
            ap.error(str(exc))
        return

    if not a.query or not a.out:
        ap.error("--query and --out are required (unless using --batch or --probe)")
    out = execute_single(g, a, ap.error)
    write_json(a.out, out)
    r = out["result"]
    print(json.dumps({
        "status": out["status"],
        "nodes": len(r["nodes"]) if r else 0,
        "edges": len(r["edges"]) if r else 0,
        "evidence_items": len(out["evidence"]),
        "unresolvable": out["unresolvable"],
    }, ensure_ascii=False))


if __name__ == "__main__":
    main()
