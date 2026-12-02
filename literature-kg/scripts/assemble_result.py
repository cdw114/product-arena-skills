#!/usr/bin/env python3
"""Phase D: assemble /app/output/result.json (and kg_report.md) from the work files.

Usage:
  python3 scripts/assemble_result.py --work /app/work --out /app/output/result.json \
         [--case-id ID] [--status success|partial|not_determinable|refused] [--status-reason "..."] \
         [--queries queries/*.json ... | --query-batch queries_spec.json]
         [--incremental incremental.json] [--scope scope.json] \
         [--contract-values contract_values.json] [--report kg_report.md | --no-report]

Reads from <work>: graph.aligned.json (fallback graph.draft.json), sources.json, contract.json,
alignment summary (inside graph), queries/*.json, scope.json, incremental.json,
unreported.json / uncertainties.json (optional lists written by the agent).

Missing contract fields are recorded as null in a partial checkpoint. The validator
checks whether the result supports the requested completion status.
"""
from __future__ import annotations

import argparse
import datetime as dt
import glob
from html import escape
import json
import os
import platform
import shutil
import subprocess
import sys
import tempfile
sys.dont_write_bytecode = True
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from kg_common import evidence_anchor, evidence_sources, load_paragraphs, read_json, write_json  # noqa: E402
from evidence_review import claim_citation_matches, edge_conflict, render_observation
from pdf_region import sha256
from result_contract import contract_fields, contract_optional_properties, field_errors  # noqa: E402

CORE_STANDARD_FIELDS = {
    "case_id", "status", "status_reason", "scope", "sources", "nodes", "edges",
    "cross_paper_alignment", "queries", "incremental_update", "merge_conflicts",
    "uncertainties", "unreported", "change_log", "environment", "stats", "visual_reviews", "_meta",
}


def _dedup_evidence(result: dict) -> list[dict]:
    out, seen = [], set()
    for item in list(result.get("nodes", [])) + list(result.get("edges", [])):
        for ev in item.get("evidence", []):
            key = (item["id"], evidence_anchor(ev), ev.get("attribution"), ev.get("evidence_strength"), ev.get("visual_id"))
            if key in seen:
                continue
            seen.add(key)
            out.append({**ev, "attached_to": item["id"]})
    for q in result.get("queries", []):
        for ev in q.get("evidence", []):
            key = (ev.get("attached_to"), evidence_anchor(ev), ev.get("attribution"), ev.get("evidence_strength"), ev.get("visual_id"))
            if key in seen:
                continue
            seen.add(key)
            out.append(dict(ev))
    return out


def _synthesize_alias(key: str, rule, result: dict):
    if key == "result":
        return {
            "nodes": result["nodes"],
            "edges": result["edges"],
            "cross_paper_alignment": result["cross_paper_alignment"],
            "queries": result["queries"],
            "stats": result["stats"],
        }
    if key == "graph":
        return {"nodes": result["nodes"], "edges": result["edges"]}
    if key == "evidence":
        return _dedup_evidence(result)
    if key == "uncertainty":
        if isinstance(rule, dict) and rule.get("type") == "array":
            return result["uncertainties"]
        return {
            "uncertainties": result["uncertainties"],
            "unreported": result["unreported"],
            "merge_conflicts": result["merge_conflicts"],
        }
    if key == "changes":
        return result["change_log"]
    if key == "answers":
        return [
            {
                "id": q.get("id"),
                "question": q.get("question", ""),
                "answer": q.get("answer", ""),
                "status": q.get("status"),
                "support": q.get("support", []),
                "evidence": q.get("evidence", []),
            }
            for q in result["queries"]
        ]
    return None


def _md_cell(val) -> str:
    return str(val if val is not None else "").replace("\r\n", " ").replace("\n", " ").replace("\r", " ").replace("|", "\\|")


def render_markdown_report(result: dict) -> str:
    stats = result.get("stats", {})
    visual_reviews = {
        (review["source_id"], review["page"], review["id"]): review
        for review in result.get("visual_reviews", [])
    }
    lines = [
        f"# Literature Knowledge Graph Report (`{result.get('case_id')}`)",
        "",
        f"- **Status**: `{result.get('status')}` — {result.get('status_reason', '')}",
        f"- **Graph**: {stats.get('nodes', 0)} nodes ({stats.get('cross_paper_nodes', 0)} cross-paper), "
        f"{stats.get('edges', 0)} edges ({stats.get('cross_paper_edges', 0)} cross-paper)",
        f"- **Queries**: {stats.get('queries', 0)} | **Merged**: {stats.get('merged', 0)} | "
        f"**Kept separate**: {stats.get('kept_separate', 0)} | **Uncertain**: {stats.get('uncertain_pairs', 0)}",
        "",
        "## Sources",
        "",
        "| source_id | role | paragraphs | status | files |",
        "|---|---|---:|---|---|",
    ]
    for s in result.get("sources", []):
        lines.append(
            f"| `{_md_cell(s.get('source_id'))}` | {_md_cell(s.get('role', ''))} | {s.get('paragraph_count', 0)} | "
            f"{_md_cell(s.get('status', ''))} | {_md_cell(', '.join(s.get('files', [])))} |"
        )
    if not result.get("sources"):
        lines.append("| (none) | - | 0 | - | - |")

    lines += ["", "## Question Answers", ""]
    if not result.get("queries"):
        lines.append("_No queries executed yet._")
    for q in result.get("queries", []):
        lines.append(f"### {q.get('id', '?')}: {q.get('question') or '(unnamed query)'}")
        lines.append(f"- **Query**: `{q.get('query', {}).get('name')}` `{json.dumps(q.get('query', {}).get('args', {}), ensure_ascii=False)}`")
        lines.append(f"- **Status**: `{q.get('status')}`")
        if q.get("status") == "error":
            lines.append(f"- **Replay error**: {q.get('message', '')}")
        lines.append(f"- **Answer**: {q.get('answer') or '(none)'}")
        lines.append(f"- **Support**: {', '.join(f'`{s}`' for s in q.get('support', [])) or '(none)'}")
        returned = q.get("result") or {}
        if q.get("query", {}).get("name") == "reports":
            lines.extend(["", "| edge | source | entity | metric | reported value | unit | conditions | column |",
                          "|---|---|---|---|---|---|---|---|"])
            for row in returned.get("per_source_values", []):
                observation = row.get("observation") or {}
                value = render_observation(row) if observation else row.get("value")
                entry = observation.get("value") if isinstance(observation, dict) else None
                cell = entry.get("table_cell") if isinstance(entry, dict) else None
                column = cell.get("column", "") if isinstance(cell, dict) else ""
                fields = (row["edge"], row["source_id"], row["src_name"], row["metric"],
                          value, row["unit"], row["conditions"], column)
                lines.append("| " + " | ".join(map(_md_cell, fields)) + " |")
            lines.append("")
        routes = returned.get("paths", [{"path_steps": returned.get("path_steps", [])}])
        for route in routes:
            if route["path_steps"]:
                steps = ["`{from}` → `{edge}` ({type}, {direction}) → `{to}`".format(**step)
                         for step in route["path_steps"]]
                lines.append(f"- **Executed path**: {' / '.join(steps)}")
        if "direct_edges" in returned:
            relations = [f"`{edge['src']}` → `{edge['type']}` → `{edge['dst']}` (`{edge['id']}`)"
                         for edge in returned["direct_edges"]]
            lines.append(f"- **Returned direct relations**: {', '.join(relations) or '(none)'}")
        if q.get("unresolvable"):
            lines.append(f"- **Gaps / Unresolvable**: {'; '.join(q['unresolvable'])}")
        for limitation in q.get("limitations", []):
            lines.append(f"- **Limitation** (`{limitation['reason']}`): {limitation['statement']}")
        citations = [cite for claim in q.get("claims", []) for cite in claim["citations"]]
        support_ids = set(q.get("support", []))
        evs = q.get("evidence", [])
        if citations:
            prioritized = [ev for ev in evs if any(claim_citation_matches(cite, [ev]) for cite in citations)]
            remaining = []
        else:
            prioritized = [ev for ev in evs if ev.get("attached_to") in support_ids][:12]
            remaining = [ev for ev in evs if ev.get("attached_to") not in support_ids][: (4 if prioritized else 6)]
        for ev in prioritized + remaining:
            review = visual_reviews.get((ev.get("source_id"), ev.get("page"), ev.get("visual_id")))
            review_link = f" · [PDF review]({review['image']})" if review else ""
            lines.append(f"  - [{ev.get('source_id')} / {ev.get('paragraph_id')}] ({ev.get('attached_to')}): "
                         f"\"{ev.get('quote')}\"{review_link}")
        lines.append("")

    if visual_reviews:
        lines.extend(["## Reviewed PDF Regions", ""])
        for review in visual_reviews.values():
            page = f"PDF page {review['page']}"
            if review.get("printed_page"):
                page += f", printed page {review['printed_page']}"
            lines.append(f"- [{review['id']}]({review['image']}) · {review['source_id']} · "
                         f"{page} · {review['label']} · {review['region_px']}")
            if review.get("transcription"):
                lines.extend(["", "  <details>", "  <summary>Reviewed transcription</summary>",
                              f"  <pre>{escape(review['transcription'])}</pre>", "  </details>", ""])
        lines.append("")

    nodes_by_id = {n["id"]: n for n in result.get("nodes", [])}
    rep_edges = [e for e in result.get("edges", []) if e.get("type") == "reports_value"]
    lines += ["## Paper-Local Reported Values", ""]
    if rep_edges:
        lines += [
            "| entity | source | metric | value | unit | conditions | paragraph |",
            "|---|---|---|---|---|---|---|",
        ]
        for e in rep_edges:
            ent = nodes_by_id.get(e["src"], {}).get("canonical_name", e["src"])
            ev = (e.get("evidence") or [{}])[0]
            val_str = str(e.get("value", ""))
            if e.get("observation"):
                val_str = render_observation(e)
            unc_str = str(e.get("uncertainty") or "").strip()
            if unc_str and not e.get("observation"):
                if unc_str.startswith(("±", "+/-")):
                    val_str = f"{val_str} {unc_str}"
                else:
                    val_str = f"{val_str} ± {unc_str}"
            lines.append(
                f"| {_md_cell(ent)} | `{_md_cell(ev.get('source_id', ''))}` | {_md_cell(e.get('metric', ''))} | "
                f"{_md_cell(val_str)} | {_md_cell(e.get('unit', ''))} | {_md_cell(e.get('conditions', ''))} | `{_md_cell(ev.get('paragraph_id', ''))}` |"
            )
    else:
        lines.append("_No `reports_value` edges recorded._")

    align = result.get("cross_paper_alignment", {})
    lines += ["", "## Cross-Paper Alignment", ""]
    if align.get("pairs"):
        lines += ["| a | b | decision | basis / reason |", "|---|---|---|---|"]
        for p in align["pairs"]:
            detail = ", ".join(p.get("merge_basis", [])) if p.get("decision") == "merge" else (p.get("reason") or p.get("conflict") or "")
            lines.append(f"| `{_md_cell(p.get('a'))}` | `{_md_cell(p.get('b'))}` | `{_md_cell(p.get('decision'))}` | {_md_cell(detail)} |")
    else:
        lines.append("_No cross-paper alignment pairs recorded._")

    lines += ["", "## Conflicts, Unreported Items, and Uncertainties", ""]
    for c in result.get("merge_conflicts", []):
        lines.append(f"- **Conflict** (`{c.get('kind')}`, `{c.get('a')}` vs `{c.get('b')}`): {c.get('description')}")
    for u in result.get("unreported", []):
        if isinstance(u, dict):
            item_lbl = u.get("item") or u.get("id") or "item"
            reason_lbl = u.get("reason") or "unreported"
            stmt = u.get("statement") or u.get("question") or json.dumps(u, ensure_ascii=False)
            lines.append(f"- **Unreported** (`{item_lbl}` / `{reason_lbl}`): {stmt}")
        else:
            lines.append(f"- **Unreported**: {u}")
    for u in result.get("uncertainties", []):
        lines.append(f"- **Uncertainty** (`{u.get('reason')}` / `{u.get('item')}`): {u.get('statement')}")
    if not (result.get("merge_conflicts") or result.get("unreported") or result.get("uncertainties")):
        lines.append("_None recorded._")

    if result.get("incremental_update"):
        inc = result["incremental_update"]
        added_nodes = inc.get("added_nodes", [])
        merged_nodes = inc.get("merged_nodes", [])
        lines += [
            "", "## Incremental Update", "",
            f"- Base: {inc.get('base_nodes', 0)} nodes, {inc.get('base_edges', 0)} edges | "
            f"Preserved base node IDs: {len(inc.get('preserved_ids', []))}",
            f"- Added nodes: {len(added_nodes)} | Added edges: {len(inc.get('added_edges', []))} | "
            f"Merged: {len(merged_nodes)} | New conflicts: {len(inc.get('new_conflicts', []))}",
        ]
        if added_nodes:
            shown = ", ".join(f"`{nid}`" for nid in added_nodes[:20])
            more = f" (+{len(added_nodes) - 20} more)" if len(added_nodes) > 20 else ""
            lines.append(f"- Added node IDs: {shown}{more}")
        if merged_nodes:
            m_str = ", ".join(f"`{m.get('a')}` <- `{m.get('b')}`" for m in merged_nodes[:20])
            lines.append(f"- Merged pairs: {m_str}")
    return "\n".join(lines).rstrip() + "\n"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--work", default=os.environ.get("KG_WORK", "/app/work"))
    ap.add_argument("--out", required=True)
    ap.add_argument("--case-id", default=None)
    ap.add_argument("--status", default="partial", choices=("success", "partial", "not_determinable", "refused"))
    ap.add_argument("--status-reason", default="")
    ap.add_argument("--queries", nargs="*", default=None, help="query json files (default: <work>/queries/*.json)")
    ap.add_argument("--query-batch", help="run this spec against graph.json beside --out and include a portable replay")
    ap.add_argument("--incremental", default=None)
    ap.add_argument("--scope", default=None)
    ap.add_argument("--contract-values", default=None)
    ap.add_argument("--report", default=None, help="Markdown summary path (default: <out_dir>/kg_report.md)")
    ap.add_argument("--no-report", action="store_true", help="skip writing kg_report.md")
    ap.add_argument("--evidence-audit", action="store_true", help="mark this run for structured evidence validation")
    a = ap.parse_args()
    W = Path(a.work)
    output = Path(a.out).parent

    def load(p, default=None):
        p = Path(p)
        return read_json(p) if p.exists() else default

    graph = load(W / "graph.aligned.json") or load(W / "graph.draft.json") or {"nodes": [], "edges": []}
    if a.query_batch:
        if a.queries is not None:
            ap.error("--query-batch and --queries are mutually exclusive")
        delivered_graph = load(output / "graph.json")
        if delivered_graph != graph:
            ap.error("export the current work graph to graph.json beside --out before replaying queries")
    for n in graph.get("nodes", []):
        if "sources" not in n:
            n["sources"] = evidence_sources(n)
    sources = load(W / "sources.json", [])
    contract = load(W / "contract.json", {})
    inv = load(W / "input_inventory.json", {})
    scope = load(a.scope or W / "scope.json", {"focus": [], "out_of_scope": [], "assumptions": []})
    change_log = load(W / "change_log.json", [])
    unreported = load(W / "unreported.json", [])
    uncertainties_extra = load(W / "uncertainties.json", [])

    # queries
    qfiles = a.queries
    failed = []
    if a.query_batch:
        scripts = Path(__file__).resolve().parent
        replay = output / "query-replay"
        with tempfile.TemporaryDirectory(dir=output) as scratch:
            proc = subprocess.run(
                [sys.executable, "-B", str(scripts / "query_kg.py"), "--graph", str(output / "graph.json"),
                 "--batch", a.query_batch, "--out-dir", scratch],
                capture_output=True, text=True, encoding="utf-8", env={**os.environ, "PYTHONIOENCODING": "utf-8"},
            )
            try:
                summary = json.loads(proc.stdout)
            except ValueError:
                summary = {}
            rows = summary.get("queries", [])
            if proc.returncode and not (proc.returncode == 1 and rows and summary.get("errors") and
                                        summary.get("executed") == len(rows) and
                                        all((Path(scratch) / f"{row['id']}.json").is_file() for row in rows)):
                ap.error(f"query batch replay failed\n{proc.stderr}{proc.stdout}")
            if proc.returncode:
                if a.status == "success":
                    a.status = "partial"
                failed = [row for row in rows if row.get("status") == "error"]
                a.status_reason = "Query replay failed for " + ", ".join(row["id"] for row in failed)
                check = subprocess.run([sys.executable, "-B", str(scripts / "graph_op.py"), "check",
                                        "--graph", str(output / "graph.json"), "--para-dir", str(W / "paragraphs")],
                                       capture_output=True, text=True, encoding="utf-8",
                                       env={**os.environ, "PYTHONIOENCODING": "utf-8"})
                if check.returncode:
                    ap.error(f"cannot retain an invalid graph for partial replay\n{check.stdout}{check.stderr}")
                uncertainties_extra.extend({"item": row["id"], "reason": "validation_error",
                                            "statement": row["message"]} for row in failed)
            ids = [row["id"] for row in rows]
            replay.mkdir(exist_ok=True)
            for name in ("query_kg.py", "kg_common.py", "evidence_review.py"):
                shutil.copyfile(scripts / name, replay / name)
            spec = replay / "queries_spec.json"
            if Path(a.query_batch).resolve() != spec.resolve():
                shutil.copyfile(a.query_batch, spec)
            (replay / "README.md").write_text(
                "# Replay the delivered queries\n\n"
                "From the delivery directory, with Python 3, run the command below. "
                "Compare each JSON file in `replayed/` with its counterpart in `queries/`.\n\n"
                "```sh\npython -B query-replay/query_kg.py --graph graph.json "
                "--batch query-replay/queries_spec.json --out-dir replayed\n```\n",
                encoding="utf-8",
            )
            query_dir = output / "queries"
            query_dir.mkdir(exist_ok=True)
            qfiles = [query_dir / f"{qid}.json" for qid in ids]
            for path in qfiles:
                shutil.copyfile(Path(scratch) / path.name, path)
    if qfiles is None:
        qfiles = sorted(glob.glob(str(W / "queries" / "*.json")))
    queries = []
    for i, qf in enumerate(qfiles, 1):
        q = load(qf)
        if not q:
            continue
        q.setdefault("id", f"Q{i}")
        queries.append(q)

    # alignment summary lives inside the aligned graph
    alsum = graph.get("alignment_summary", {"merged": [], "kept_separate": [], "uncertain": [], "conflicts": []})
    pairs = alsum.get("pairs")
    if pairs is None:
        pairs = [{**m, "decision": "merge", "merge_basis": m["basis"]} for m in alsum["merged"]]
        pairs += [{**k, "decision": "keep_separate"} for k in alsum["kept_separate"]]
        pairs += [{**u, "decision": "uncertain"} for u in alsum["uncertain"]]

    # Deduplicate explicit, evidenced contradictions and alignment decisions.
    merge_conflicts = list(alsum.get("conflicts", []))
    seen_conflicts = {
        (c.get("a"), c.get("b"), c.get("kind"), c.get("description"))
        for c in merge_conflicts
    }
    for e in graph["edges"]:
        if conflict := edge_conflict(e):
            key = (conflict["a"], conflict["b"], conflict["kind"], conflict["description"])
            if key in seen_conflicts:
                continue
            seen_conflicts.add(key)
            merge_conflicts.append(conflict)

    visual_reviews = []
    review_dir = W / "pdf-reviews"
    for path in sorted(review_dir.glob("*.json")):
        review = read_json(path)
        if review.get("status") != "reviewed":
            continue
        image = path.parent / Path(review["image"]).name
        if not image.is_file() or sha256(image) != review["image_sha256"]:
            ap.error(f"review image {image.name} is missing or has changed")
        target = Path(a.out).parent / "pdf-evidence" / image.name
        target.parent.mkdir(parents=True, exist_ok=True)
        if image.resolve() != target.resolve():
            shutil.copyfile(image, target)
        visual_reviews.append({**review, "image": target.relative_to(Path(a.out).parent).as_posix()})

    # uncertainties from graph (low confidence nodes, cited/background-only nodes)
    unc = list(uncertainties_extra)
    for n in graph["nodes"]:
        ev_list = n.get("evidence") or []
        cited_only = bool(ev_list) and all(
            ev.get("attribution", n.get("attribution")) in ("cited", "background") for ev in ev_list
        )
        if n.get("confidence") == "low" or cited_only:
            ev = ev_list[0] if ev_list else {}
            reason = "third_party_report" if cited_only else "low_confidence_extraction"
            unc.append({
                "item": n["id"], "reason": reason,
                "location": {"source_id": ev.get("source_id"), "paragraph_id": ev.get("paragraph_id")},
                "statement": f"node '{n['canonical_name']}' rests on {n.get('attribution')} evidence; treat as reported, not measured",
            })
    for e in graph["edges"]:
        if e.get("evidence_strength") in ("indirect", "cooccurrence_only"):
            unc.append({
                "item": e["id"], "reason": "indirect_evidence",
                "statement": f"edge {e['type']} ({e['src']} -> {e['dst']}) has evidence_strength={e.get('evidence_strength')}",
            })
        elif e.get("confidence") == "low":
            attr = e.get("attribution", "author")
            reason = "third_party_report" if attr in ("cited", "background") else "low_confidence_edge"
            unc.append({
                "item": e["id"], "reason": reason,
                "statement": f"edge {e['type']} ({e['src']} -> {e['dst']}) has confidence=low (attribution={attr})",
            })
    for w in inv.get("warnings", []):
        unc.append({"item": "input", "reason": "input_warning", "statement": w})

    stats = {
        "nodes": len(graph["nodes"]), "edges": len(graph["edges"]),
        "cross_paper_nodes": sum(1 for n in graph["nodes"] if len(evidence_sources(n)) >= 2),
        "cross_paper_edges": sum(1 for e in graph["edges"] if len(evidence_sources(e)) >= 2),
        "queries": len(queries), "merged": len(alsum["merged"]), "kept_separate": len(alsum["kept_separate"]),
        "uncertain_pairs": len(alsum["uncertain"]),
        "nodes_by_type": {}, "edges_by_type": {},
    }
    for n in graph["nodes"]:
        stats["nodes_by_type"][n["type"]] = stats["nodes_by_type"].get(n["type"], 0) + 1
    for e in graph["edges"]:
        stats["edges_by_type"][e["type"]] = stats["edges_by_type"].get(e["type"], 0) + 1

    result = {
        "case_id": a.case_id or contract.get("case_id") or "unknown",
        "status": a.status,
        "status_reason": a.status_reason or (
            "graph built from the provided corpus; see stats and uncertainties"
            if a.status != "partial" else "partial: see uncertainties and unreported"
        ),
        "scope": scope,
        "sources": sources,
        "nodes": graph["nodes"],
        "edges": graph["edges"],
        "cross_paper_alignment": {
            "pairs": pairs,
            "merged": alsum["merged"],
            "kept_separate": alsum["kept_separate"],
            "uncertain": alsum["uncertain"],
        },
        "queries": queries,
        "incremental_update": load(a.incremental or W / "incremental.json"),
        "merge_conflicts": merge_conflicts,
        "visual_reviews": visual_reviews,
        "uncertainties": unc,
        "unreported": unreported,
        "change_log": change_log,
        "environment": {
            "python": platform.python_version(),
            "scripts": sorted(os.listdir(Path(__file__).resolve().parent)),
            "graph_format": "json",
            "work_dir": str(W),
        },
        "stats": stats,
    }

    # guarantee every output_contract key
    declared = contract.get("output_contract") or []
    fields = contract_fields(declared)
    optional = contract_optional_properties(declared)
    extra = load(a.contract_values or W / "contract_values.json", {})
    if not isinstance(extra, dict):
        ap.error("contract values must be a JSON object")
    for key, value in extra.items():
        if key in CORE_STANDARD_FIELDS or (key not in fields and key not in optional):
            ap.error(f"contract value cannot override a standard or undeclared field: {key}")
        result[key] = value

    # Auto-synthesize recognized Harbor aliases when declared and not explicitly overridden
    for key, rule in {**optional, **fields}.items():
        if key not in result:
            synthesized = _synthesize_alias(key, rule, result)
            if synthesized is not None:
                result[key] = synthesized

    missing = [k for k in fields if k not in result]
    for k in missing:
        result[k] = None
        result.setdefault("uncertainties", []).append({
            "item": k, "reason": "contract_field_unfilled",
            "statement": f"output_contract field '{k}' not produced by the standard pipeline; left null",
        })
    contract_errors = [
        error for key, rule in fields.items() if key not in missing
        for error in field_errors(result[key], rule, key)
    ]
    incomplete = missing + contract_errors
    if incomplete and a.status == "success":
        result["status"] = "partial"
        result["status_reason"] = "Required contract fields are incomplete: " + ", ".join(incomplete)

    report_path = None if a.no_report else (Path(a.report) if a.report else Path(a.out).parent / "kg_report.md")
    result["_meta"] = {
        "output_contract_keys": list(fields),
        "contract_keys_added_null": missing,
        "output_contract": declared,
        "profile": inv.get("profile", "general"),
        "evidence_audit": a.evidence_audit or scope.get("evidence_audit") is True,
        "pdf_hashes": {
            source["source_id"]: sorted({rec["sha256"] for rec in inv.get("files", [])
                if rec.get("role") == "pdf" and rec.get("sha256") and
                (rec.get("name") in source.get("files", []) or
                 any(Path(rec["path"]).as_posix().endswith("/" + name) for name in source.get("files", [])))})
            for source in sources
        },
        "report_path": str(report_path) if report_path else None,
        "assembled_at": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
    }
    if a.query_batch:
        result["_meta"]["query_replay"] = {
            "graph": "graph.json",
            "spec": "query-replay/queries_spec.json",
            "instructions": "query-replay/README.md",
            "results": [path.relative_to(output).as_posix() for path in qfiles],
        }
    if failed and result["_meta"]["evidence_audit"]:
        from validate_result import validate
        failures, _ = validate({**result, "status":"success"}, load_paragraphs(W / "paragraphs"),
                               None, [], 0, True, output)
        item_ids = {item["id"] for item in graph["nodes"] + graph["edges"]}
        # A failed answer can be retained as an explicit gap. An audited edge
        # or node which fails the graph checks cannot be presented as verified.
        invalid = [msg for msg in failures if msg.startswith("E09 ") or
                   len(msg.split(maxsplit=2)) >= 2 and msg.split(maxsplit=2)[1].rstrip(":") in item_ids]
        if invalid:
            ap.error("cannot retain graph with invalid evidence: " + " | ".join(invalid))
    if result["_meta"]["evidence_audit"] and result["status"] == "success":
        from validate_result import validate

        minimum = scope.get("min_queries", 3 if inv.get("profile") == "competition" else 0)
        failures, _ = validate(result, load_paragraphs(W / "paragraphs"), None, [], minimum, True,
                               Path(a.out).parent)
        if failures:
            result["status"] = "partial"
            result["status_reason"] = "Evidence audit found incomplete or invalid results"
            result["uncertainties"].extend({"item": "evidence_audit", "reason": "validation_error", "statement": line}
                                           for line in failures)
    if report_path:
        report_path.parent.mkdir(parents=True, exist_ok=True)
        report = render_markdown_report(result)
        if a.query_batch and report_path.parent.resolve() == output.resolve():
            report += "\n[Replay the delivered queries](query-replay/README.md)\n"
        report_path.write_text(report, encoding="utf-8", newline="\n")

    write_json(a.out, result)
    print(json.dumps({
        "written": str(a.out),
        "report": str(report_path) if report_path else None,
        "case_id": result["case_id"],
        "status": result["status"],
        **stats,
        "contract_keys_added_null": missing,
    }, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
