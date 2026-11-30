#!/usr/bin/env python3
"""Export the graph to a readable, round-trippable file (GraphML / JSON / Cypher / Mermaid / DOT).

Usage:
  python3 scripts/export_graph.py --graph graph.aligned.json --format graphml|json|cypher|mermaid|dot \
         --out /app/output/graph.<ext>
  python3 scripts/export_graph.py --graph graph.aligned.json --format graphml,json,cypher,mermaid --out-dir /app/output/

JSON, GraphML and Cypher preserve complete evidence records. Mermaid and DOT are diagram views.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
sys.dont_write_bytecode = True
import xml.etree.ElementTree as ET
from pathlib import Path
from xml.dom import minidom

sys.path.insert(0, str(Path(__file__).resolve().parent))
from kg_common import load_graph, evidence_sources  # noqa: E402

_XML_ILLEGAL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ufffe\uffff]")


def _xml_safe(value) -> str:
    return _XML_ILLEGAL.sub("", str(value if value is not None else ""))


def evidence_json(item):
    return json.dumps(item.get("evidence", []), ensure_ascii=False)


def to_graphml(g):
    root = ET.Element("graphml", xmlns="http://graphml.graphdrawing.org/xmlns")
    for kid, name, typ in [
        ("n_type", "type", "string"), ("n_name", "canonical_name", "string"), ("n_aliases", "aliases", "string"),
        ("n_sources", "sources", "string"), ("n_pids", "paragraph_ids", "string"), ("n_quotes", "quotes", "string"),
        ("n_first", "first_seen", "string"), ("n_merge", "merge_basis", "string"), ("n_conf", "confidence", "string"),
        ("e_type", "type", "string"), ("e_sources", "sources", "string"), ("e_pids", "paragraph_ids", "string"),
        ("e_quotes", "quotes", "string"), ("e_cond", "conditions", "string"), ("e_strength", "evidence_strength", "string"),
        ("e_cross", "cross_paper", "string"), ("n_evidence", "evidence_json", "string"),
        ("e_evidence", "evidence_json", "string"), ("e_metric", "metric", "string"),
        ("e_value", "value", "string"), ("e_unit", "unit", "string"),
        ("n_claim_kind", "claim_kind", "string"), ("e_claim_kind", "claim_kind", "string"),
        ("e_obs", "observation_json", "string"), ("e_conflict", "conflict_json", "string"),
    ]:
        ET.SubElement(root, "key", id=kid, **{"for": "node" if kid.startswith("n_") else "edge", "attr.name": name, "attr.type": typ})
    graph = ET.SubElement(root, "graph", id="kg", edgedefault="directed")
    for n in g["nodes"]:
        node = ET.SubElement(graph, "node", id=_xml_safe(n["id"]))
        d = {
            "n_type": n["type"],
            "n_name": n["canonical_name"],
            "n_aliases": " | ".join(n.get("aliases", [])),
            "n_sources": ",".join(evidence_sources(n)),
            "n_pids": ",".join(sorted({e["paragraph_id"] for e in n.get("evidence", [])})),
            "n_quotes": " || ".join(e["quote"] for e in n.get("evidence", [])),
            "n_first": n.get("first_seen", ""),
            "n_merge": ",".join(n.get("merge_basis", [])),
            "n_conf": n.get("confidence", ""),
            "n_evidence": evidence_json(n),
            "n_claim_kind": n.get("claim_kind", ""),
        }
        for k, v in d.items():
            ET.SubElement(node, "data", key=k).text = _xml_safe(v)
    for e in g["edges"]:
        ed = ET.SubElement(graph, "edge", id=_xml_safe(e["id"]), source=_xml_safe(e["src"]), target=_xml_safe(e["dst"]))
        d = {
            "e_type": e["type"],
            "e_sources": ",".join(evidence_sources(e)),
            "e_pids": ",".join(sorted({x["paragraph_id"] for x in e.get("evidence", [])})),
            "e_quotes": " || ".join(x["quote"] for x in e.get("evidence", [])),
            "e_cond": e.get("conditions", ""),
            "e_strength": e.get("evidence_strength", ""),
            "e_cross": str(bool(e.get("cross_paper"))),
            "e_evidence": evidence_json(e),
            "e_claim_kind": e.get("claim_kind", ""),
        }
        if e["type"] == "reports_value":
            d.update(e_metric=e.get("metric", ""), e_value=str(e.get("value", "")), e_unit=e.get("unit", ""))
        for name, key in (("observation", "e_obs"), ("conflict", "e_conflict")):
            if name in e:
                d[key] = json.dumps(e[name], ensure_ascii=False)
        for k, v in d.items():
            ET.SubElement(ed, "data", key=k).text = _xml_safe(v)
    return minidom.parseString(ET.tostring(root, encoding="utf-8")).toprettyxml(indent="  ")


def to_cypher(g):
    lines = []
    variables = {n["id"]: f"n{i}" for i, n in enumerate(g["nodes"])}

    def literal(value):
        return json.dumps(value, ensure_ascii=False)

    def label(value):
        return "`" + value.replace("`", "``") + "`"

    for n in g["nodes"]:
        variable = variables[n["id"]]
        lines.append(f"MERGE ({variable}:{label(n['type'])} {{id: {literal(n['id'])}}})")
        properties = {"name": n["canonical_name"], "evidence_json": evidence_json(n)}
        if "claim_kind" in n:
            properties["claim_kind"] = n["claim_kind"]
        lines.append("SET " + ", ".join(f"{variable}.{key} = {literal(value)}" for key, value in properties.items()))
    for i, e in enumerate(g["edges"]):
        variable = f"r{i}"
        lines.append(f"MERGE ({variables[e['src']]})-[{variable}:{label(e['type'])} {{id: {literal(e['id'])}}}]->({variables[e['dst']]})")
        properties = {"conditions": e.get("conditions", ""), "evidence_json": evidence_json(e)}
        if e["type"] == "reports_value":
            properties.update(metric=e.get("metric"), value=e.get("value"), unit=e.get("unit", ""))
        if "claim_kind" in e:
            properties["claim_kind"] = e["claim_kind"]
        for name in ("observation", "conflict"):
            if name in e:
                properties[f"{name}_json"] = json.dumps(e[name], ensure_ascii=False)
        lines.append("SET " + ", ".join(f"{variable}.{key} = {literal(value)}" for key, value in properties.items()))
    return "\n".join(lines) + "\n"


def _mermaid_clean(s: str) -> str:
    return (
        s.replace("\r", " ")
        .replace("\n", " ")
        .replace('"', "'")
        .replace("[", "(")
        .replace("]", ")")
        .replace("|", "/")
    )


def _edge_label(e: dict) -> str:
    if e.get("type") == "reports_value":
        metric = e.get("metric") or "value"
        val = e.get("value", "")
        unit = e.get("unit", "")
        u_sep = "" if not unit or unit == "%" else " "
        return f"reports_value: {metric}={val}{u_sep}{unit}"[:42]
    return e["type"]


def to_mermaid(g):
    out = ["graph LR"]
    for n in g["nodes"]:
        lbl = _mermaid_clean(n["canonical_name"])[:40]
        srcs = _mermaid_clean(",".join(evidence_sources(n)))
        out.append(f"  {node_mid(n['id'])}[\"{lbl}<br/>{n['type']} · {srcs}\"]")
    for e in g["edges"]:
        etype = _mermaid_clean(_edge_label(e))
        out.append(f"  {node_mid(e['src'])} -->|{etype}| {node_mid(e['dst'])}")
    return "\n".join(out) + "\n"


def _dot_clean(s: str) -> str:
    return s.replace("\\", "\\\\").replace('"', '\\"').replace("\r", " ").replace("\n", " ")


def to_dot(g):
    out = ["digraph kg {", "  rankdir=LR;", '  node [shape=box, style="rounded,filled", fillcolor="#eef", fontsize=10];']
    for n in g["nodes"]:
        lbl = _dot_clean(n["canonical_name"])[:35]
        out.append(f'  "{_dot_clean(n["id"])}" [label="{lbl}\\n{_dot_clean(n["type"])} · {len(evidence_sources(n))}src"];')
    for e in g["edges"]:
        out.append(f'  "{_dot_clean(e["src"])}" -> "{_dot_clean(e["dst"])}" [label="{_dot_clean(_edge_label(e))}"];')
    out.append("}")
    return "\n".join(out) + "\n"


def node_mid(i):
    return "n_" + "".join(c if c.isalnum() else "_" for c in i)


def to_json(g):
    return json.dumps(g, ensure_ascii=False, indent=2) + "\n"


EXT = {"graphml": "graphml", "json": "json", "cypher": "cypher", "mermaid": "mmd", "dot": "dot"}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--graph", required=True)
    ap.add_argument("--format", required=True, help="format(s): graphml|json|cypher|mermaid|dot, comma-separated, or 'all'")
    ap.add_argument("--out", default=None)
    ap.add_argument("--out-dir", default=None, help="output directory for single or multi-format export")
    ap.add_argument("--prefix", default="graph", help="filename prefix when using --out-dir (default: graph)")
    a = ap.parse_args()

    raw_fmt = (a.format or "").strip().lower()
    if raw_fmt == "all":
        formats = list(EXT.keys())
    else:
        formats = [tok.strip().lower() for tok in raw_fmt.split(",") if tok.strip()]
    if not formats:
        ap.error("--format must specify at least one format")
    unknown = [f for f in formats if f not in EXT]
    if unknown:
        ap.error(f"unknown format(s) {unknown}; expected one of {sorted(EXT)} or 'all'")
    formats = list(dict.fromkeys(formats))

    g = load_graph(a.graph)
    renderers = {"graphml": to_graphml, "json": to_json, "cypher": to_cypher, "mermaid": to_mermaid, "dot": to_dot}

    if len(formats) == 1 and not a.out_dir:
        fmt = formats[0]
        txt = renderers[fmt](g)
        out = Path(a.out) if a.out else Path(a.graph).with_suffix("." + EXT[fmt])
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(txt, encoding="utf-8", newline="\n")
        print(json.dumps({
            "written": str(out),
            "format": fmt,
            "nodes": len(g["nodes"]),
            "edges": len(g["edges"]),
            "bytes": len(txt.encode("utf-8")),
        }, ensure_ascii=False))
        return

    out_dir = Path(a.out_dir) if a.out_dir else (Path(a.out).parent if a.out else Path(a.graph).parent)
    out_dir.mkdir(parents=True, exist_ok=True)
    exports = []
    for fmt in formats:
        txt = renderers[fmt](g)
        out = out_dir / f"{a.prefix}.{EXT[fmt]}"
        out.write_text(txt, encoding="utf-8", newline="\n")
        exports.append({"written": str(out), "format": fmt, "bytes": len(txt.encode("utf-8"))})
    print(json.dumps({
        "exports": exports,
        "nodes": len(g["nodes"]),
        "edges": len(g["edges"]),
    }, ensure_ascii=False))


if __name__ == "__main__":
    main()
