#!/usr/bin/env python3
"""Graph operations with built-in evidence verification and batching.

Commands
  init                                           create empty graph
  add-node    --type T --name "..." --source S --paragraph P --quote "..."
              [--alias A ...] [--definition "..."] [--attribution author|cited|background]
              [--strength direct|indirect] [--confidence high|medium|low] [--id ID] [--allow-custom-type]
  add-edge    --type T --src ID --dst ID --source S --paragraph P --quote "..."
              [--conditions "..."] [--metric M --value V [--unit U]] [--strength ...] [--confidence ...] [--id ID] [--allow-custom-type]
  add-evidence --node ID | --edge ID --source S --paragraph P --quote "..."
  batch       --spec draft.json [--upsert] [--allow-custom-type]
  update-node --id ID [--name "..."] [--definition "..."] [--alias A ...] [--attribution ...] [--confidence ...]
  delete-node --id ID [--cascade]
  delete-edge --id ID
  list        [--type T] [--source S]
  show        --node ID | --edge ID
  check                                          verify all quotes, enums, endpoints, and IDs

Every add/verify command requires an exact substring of the referenced paragraph.
Work dir default: $KG_WORK or /app/work.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
sys.dont_write_bytecode = True
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from kg_common import (  # noqa: E402
    ATTRIBUTIONS, ATTR_RANK, CONFIDENCES, CONF_RANK, EDGE_TYPES, EVIDENCE_STRENGTHS,
    NODE_TYPES, STRENGTH_RANK, WORK, edge_index, eprint, evidence_sources, load_graph,
    load_paragraphs, node_index, quote_in_text, read_json, resolve_quote_anchors,
    snap_verbatim_quote, stable_token, suggest_flattened_wrap, suggest_quote_fix, value_grounded_in_quotes,
    write_json,
)
from evidence_review import snap_observation_fields  # noqa: E402


def default_confidence(attribution: str, strength: str) -> str:
    if attribution == "author" and strength == "direct":
        return "high"
    if attribution == "author":
        return "medium"
    return "low"


def _append_unique(target, items):
    for item in items:
        if item not in target:
            target.append(item)


def unique_other_passage(source, submitted, quote, paras):
    """Suggest a location for a complete literal sentence, without admitting it as evidence."""
    if not isinstance(quote, str) or len(quote.strip()) < 48 or not re.search(r"[.!?。！？][)\]”’\"']*\s*$", quote):
        return None
    words = re.findall(r"[^\W\d_]{2,}", quote)
    if len(set(words)) < 6 and len(set(re.findall(r"[\u3400-\u9fff]", quote))) < 16:
        return None
    match = None
    for (sid, pid), record in paras.items():
        text = record.get("text", "")
        pos = text.find(quote)
        if pos < 0:
            continue
        if sid != source or pid == submitted or match is not None or text.find(quote, pos + 1) >= 0:
            return None
        if pos and quote[0].isalnum() and text[pos-1].isalnum():
            return None
        after = text[pos + len(quote):pos + len(quote) + 1]
        if after.isdigit() and re.search(r"\d[.]$", quote):
            return None
        match = {"paragraph_id": pid}
        if type(record.get("page")) is int:
            match["page"] = record["page"]
    return match


def build_evidence(
    source, paragraph, quote, paras, attribution=None, strength=None, where="evidence",
    snap_verbatim: bool = False, quote_start: str | None = None, quote_end: str | None = None,
    stats: dict | None = None,
):
    attr = attribution or "author"
    strg = strength or "direct"
    errs = []
    if attr not in ATTRIBUTIONS:
        errs.append(f"{where}: invalid attribution {attr!r}; expected one of {ATTRIBUTIONS}")
    if strg == "cooccurrence_only":
        errs.append(f"{where}: cooccurrence_only is forbidden; use 'direct' or 'indirect' with supporting text")
    elif strg not in EVIDENCE_STRENGTHS:
        errs.append(f"{where}: invalid evidence_strength {strg!r}; expected one of {EVIDENCE_STRENGTHS}")
    if not isinstance(source, str) or not source.strip():
        errs.append(f"{where}: source_id is required")
    if not isinstance(paragraph, str) or not paragraph.strip():
        errs.append(f"{where}: paragraph_id is required")
    if errs:
        return None, errs
    p = paras.get((source, paragraph))
    if p is None:
        return None, [f"{where}: paragraph {source}/{paragraph} not in store"]
    pdf_wrap = snap_verbatim and paragraph.startswith("pdf:")
    if (not isinstance(quote, str) or not quote.strip()) and isinstance(quote_start, str) and quote_start.strip():
        resolved, anchor_err = resolve_quote_anchors(p["text"], quote_start, quote_end, pdf_wrap=pdf_wrap)
        if anchor_err:
            hint = suggest_quote_fix(quote_start, p["text"])
            return None, [f"{where}: {anchor_err} in {source}/{paragraph} | closest verbatim: {hint!r}"]
        quote = resolved
    if not quote_in_text(quote, p["text"]):
        if snap_verbatim:
            snapped = snap_verbatim_quote(quote, p["text"], pdf_wrap=pdf_wrap)
            if snapped is not None:
                quote = snapped
                if stats is not None:
                    stats["snapped"] = stats.get("snapped", 0) + 1
        if not quote_in_text(quote, p["text"]):
            candidate = suggest_flattened_wrap(quote, p["text"])
            if candidate:
                proposal = {"field": where, "source_id": source, "paragraph_id": paragraph,
                            "submitted_quote": quote, "source_quote": candidate}
                return None, [f"{where}: quote not found; verify the alphabetic split against the source "
                              "before replacing the quote. REVIEW_QUOTE " + json.dumps(proposal, ensure_ascii=False)]
            location = unique_other_passage(source, paragraph, quote, paras)
            if location:
                proposal = {"field": where, "source_id": source, "submitted_paragraph": paragraph,
                            "candidate_location": location, "quote": quote}
                return None, [f"{where}: quote is absent from its cited paragraph; review the literal passage "
                              "and its context before changing a citation. REVIEW_LOCATION " + json.dumps(proposal, ensure_ascii=False)]
            hint = suggest_quote_fix(quote or "", p["text"])
            return None, [f"{where}: quote not found in {source}/{paragraph}: {str(quote)[:80]!r} | closest verbatim: {hint!r}"]
    ev_obj = {
        "source_id": source,
        "paragraph_id": paragraph,
        "quote": quote,
        "attribution": attr,
        "evidence_strength": strg,
    }
    if p.get("page") is not None:
        ev_obj["page"] = p["page"]
        ev_obj["page_source"] = "input"
    return ev_obj, []


def verify(evidences, paras, where):
    bad = []
    for e in evidences:
        attr = e.get("attribution", "author")
        strg = e.get("evidence_strength", "direct")
        if attr not in ATTRIBUTIONS:
            bad.append(f"{where}: invalid attribution {attr!r}")
        if strg == "cooccurrence_only" or strg not in EVIDENCE_STRENGTHS:
            bad.append(f"{where}: invalid evidence_strength {strg!r}")
        p = paras.get((e.get("source_id"), e.get("paragraph_id")))
        if p is None:
            bad.append(f"{where}: paragraph {e.get('source_id')}/{e.get('paragraph_id')} not in store")
        elif not quote_in_text(e.get("quote"), p["text"]):
            hint = suggest_quote_fix(e.get("quote") or "", p["text"])
            bad.append(f"{where}: quote not found in {e['source_id']}/{e['paragraph_id']}: {str(e.get('quote'))[:80]!r} | closest verbatim: {hint!r}")
    return bad


def cmd_init(a):
    g = {"nodes": [], "edges": []}
    write_json(a.graph, g)
    print(f"initialised {a.graph}")


def cmd_add_node(a):
    g = load_graph(a.graph)
    paras = load_paragraphs(a.para_dir)
    if not a.allow_custom_type and a.type not in NODE_TYPES:
        sys.exit(f"REFUSED: unknown node type {a.type!r}; expected one of {NODE_TYPES} (or pass --allow-custom-type)")
    if a.confidence and a.confidence not in CONFIDENCES:
        sys.exit(f"REFUSED: invalid confidence {a.confidence!r}; expected one of {CONFIDENCES}")
    ev_obj, bad = build_evidence(
        a.source, a.paragraph, a.quote, paras, a.attribution, a.strength, "add-node",
        snap_verbatim=getattr(a, "snap_verbatim", False),
    )
    if bad:
        sys.exit("REFUSED (quote verification failed):\n  " + "\n  ".join(bad))
    nid = a.id or f"N:{a.type}:{stable_token(a.name)}@{stable_token(a.source)}"
    if nid in node_index(g):
        sys.exit(f"REFUSED: node id already exists: {nid}")
    attr = ev_obj["attribution"]
    strg = ev_obj["evidence_strength"]
    g["nodes"].append({
        "id": nid,
        "type": a.type,
        "canonical_name": a.name,
        "aliases": a.alias or [],
        "definition": a.definition or "",
        "evidence": [ev_obj],
        "sources": [a.source],
        "first_seen": a.source,
        "attribution": attr,
        "confidence": a.confidence or default_confidence(attr, strg),
        "provenance": {"extraction": "llm", "verified_by": "scripts/graph_op.py"},
    })
    write_json(a.graph, g)
    print(f"added node {nid}")


def cmd_add_edge(a):
    g = load_graph(a.graph)
    paras = load_paragraphs(a.para_dir)
    if not a.allow_custom_type and a.type not in EDGE_TYPES:
        sys.exit(f"REFUSED: unknown edge type {a.type!r}; expected one of {EDGE_TYPES} (or pass --allow-custom-type)")
    if a.confidence and a.confidence not in CONFIDENCES:
        sys.exit(f"REFUSED: invalid confidence {a.confidence!r}; expected one of {CONFIDENCES}")
    ni = node_index(g)
    if a.src not in ni or a.dst not in ni:
        sys.exit(f"REFUSED: unknown node(s): {a.src not in ni and a.src} {a.dst not in ni and a.dst}")
    if (a.type == "outperforms" and ni[a.src]["type"] in ("method", "model")
            and ni[a.dst]["type"] == "conclusion"):
        sys.exit("REFUSED: outperforms needs an evaluated comparator, not a conclusion")
    ev_obj, bad = build_evidence(
        a.source, a.paragraph, a.quote, paras, a.attribution, a.strength, "add-edge",
        snap_verbatim=getattr(a, "snap_verbatim", False),
    )
    if bad:
        sys.exit("REFUSED (quote verification failed):\n  " + "\n  ".join(bad))
    if a.type == "reports_value":
        if not (a.metric and a.metric.strip()) or a.value is None or str(a.value).strip() == "":
            sys.exit("REFUSED: reports_value requires --metric and --value")
        if not value_grounded_in_quotes(a.value, [ev_obj["quote"]], a.unit or ""):
            sys.exit(f"REFUSED: reports_value value {a.value!r} was not matched numerically in quote")
    fact = [a.src, a.dst, a.source, a.conditions or "", a.metric, a.value, a.unit]
    eid = a.id or f"E:{a.type}:{stable_token(json.dumps(fact, ensure_ascii=False))}"
    if eid in edge_index(g):
        sys.exit(f"REFUSED: edge id already exists: {eid}")
    attr = ev_obj["attribution"]
    strg = ev_obj["evidence_strength"]
    edge = {
        "id": eid,
        "type": a.type,
        "src": a.src,
        "dst": a.dst,
        "evidence": [ev_obj],
        "conditions": a.conditions or "",
        "confidence": a.confidence or default_confidence(attr, strg),
        "evidence_strength": strg,
        "attribution": attr,
        "cross_paper": False,
    }
    if a.type == "reports_value":
        edge.update(metric=a.metric, value=a.value, unit=a.unit or "")
        if getattr(a, "uncertainty", None):
            edge["uncertainty"] = str(a.uncertainty).strip()
    g["edges"].append(edge)
    write_json(a.graph, g)
    print(f"added edge {eid}")


def cmd_add_evidence(a):
    g = load_graph(a.graph)
    paras = load_paragraphs(a.para_dir)
    if not a.node and not a.edge:
        sys.exit("REFUSED: add-evidence requires --node or --edge")
    e_new, bad = build_evidence(
        a.source, a.paragraph, a.quote, paras, a.attribution, a.strength, "add-evidence",
        snap_verbatim=getattr(a, "snap_verbatim", False),
    )
    if bad:
        sys.exit("REFUSED (quote verification failed):\n  " + "\n  ".join(bad))
    if a.node:
        n = node_index(g).get(a.node) or sys.exit(f"no node {a.node}")
        if e_new not in n["evidence"]:
            n["evidence"].append(e_new)
        srcs = sorted({x["source_id"] for x in n["evidence"]})
        n["sources"] = srcs
        if ATTR_RANK.get(e_new["attribution"], 0) > ATTR_RANK.get(n.get("attribution", ""), 0):
            n["attribution"] = e_new["attribution"]
        print(f"node {a.node} now has evidence from {srcs}")
    else:
        ed = edge_index(g).get(a.edge) or sys.exit(f"no edge {a.edge}")
        if ed["type"] == "reports_value" and any(e["source_id"] != a.source for e in ed["evidence"]):
            sys.exit("REFUSED: reports_value is paper-local; add a separate edge")
        if e_new not in ed["evidence"]:
            ed["evidence"].append(e_new)
        ed["cross_paper"] = len({x["source_id"] for x in ed["evidence"]}) >= 2
        if ATTR_RANK.get(e_new["attribution"], 0) > ATTR_RANK.get(ed.get("attribution", ""), 0):
            ed["attribution"] = e_new["attribution"]
        if STRENGTH_RANK.get(e_new["evidence_strength"], 0) > STRENGTH_RANK.get(ed.get("evidence_strength", ""), 0):
            ed["evidence_strength"] = e_new["evidence_strength"]
        print(f"edge {a.edge} cross_paper={ed['cross_paper']}")
    write_json(a.graph, g)


def _extract_spec_evidences(item, paras, default_attr, default_strg, where, snap_verbatim=False, stats=None):
    raw_evs = item.get("evidence")
    if raw_evs is None:
        src = item.get("source") or item.get("source_id")
        pid = item.get("paragraph") or item.get("paragraph_id")
        quote = item.get("quote")
        q_start = item.get("quote_start")
        q_end = item.get("quote_end")
        raw_evs = [{"source_id": src, "paragraph_id": pid, "quote": quote,
                    "quote_start": q_start, "quote_end": q_end,
                    "attribution": default_attr, "evidence_strength": default_strg}]
    elif not isinstance(raw_evs, list) or not raw_evs:
        return [], [f"{where}: evidence must be a non-empty list"]
    built, errs = [], []
    for idx, ev_raw in enumerate(raw_evs):
        if not isinstance(ev_raw, dict):
            errs.append(f"{where}: evidence[{idx}] must be an object")
            continue
        src = ev_raw.get("source_id") or ev_raw.get("source")
        pid = ev_raw.get("paragraph_id") or ev_raw.get("paragraph")
        quote = ev_raw.get("quote")
        q_start = ev_raw.get("quote_start")
        q_end = ev_raw.get("quote_end")
        attr = ev_raw.get("attribution") or default_attr
        strg = ev_raw.get("evidence_strength") or ev_raw.get("strength") or default_strg
        ev_obj, ev_errs = build_evidence(
            src, pid, quote, paras, attr, strg, f"{where}.evidence[{idx}]",
            snap_verbatim=snap_verbatim, quote_start=q_start, quote_end=q_end, stats=stats,
        )
        if ev_errs:
            errs.extend(ev_errs)
        else:
            if ev_raw.get("visual_id"):
                ev_obj["visual_id"] = ev_raw["visual_id"]
            built.append(ev_obj)
    return built, errs


def cmd_batch(a):
    g = load_graph(a.graph) if Path(a.graph).exists() else {"nodes": [], "edges": []}
    paras = load_paragraphs(a.para_dir)
    spec = read_json(a.spec)
    if not isinstance(spec, dict):
        sys.exit("REFUSED: batch spec must be a JSON object with 'nodes' and/or 'edges'")
    raw_nodes = spec.get("nodes", [])
    raw_edges = spec.get("edges", [])
    if not isinstance(raw_nodes, list) or not isinstance(raw_edges, list):
        sys.exit("REFUSED: batch spec 'nodes' and 'edges' must be lists")

    ni = node_index(g)
    ei = edge_index(g)
    errors = []
    ref_map = {}
    prepared_nodes = []
    seen_new_nids = set()
    snap = bool(getattr(a, "snap_verbatim", False))
    snap_stats = {"snapped": 0}

    for i, item in enumerate(raw_nodes):
        where = f"nodes[{i}]"
        if not isinstance(item, dict):
            errors.append(f"{where}: must be an object")
            continue
        ntype = item.get("type")
        name = item.get("canonical_name") or item.get("name")
        if not ntype or not name or not str(name).strip():
            errors.append(f"{where}: requires 'type' and 'name'/'canonical_name'")
            continue
        if not a.allow_custom_type and ntype not in NODE_TYPES:
            errors.append(f"{where}: unknown node type {ntype!r}")
        conf = item.get("confidence")
        if conf and conf not in CONFIDENCES:
            errors.append(f"{where}: invalid confidence {conf!r}")
        attr = item.get("attribution") or "author"
        strg = item.get("evidence_strength") or item.get("strength") or "direct"
        evs, ev_errs = _extract_spec_evidences(item, paras, attr, strg, where, snap_verbatim=snap, stats=snap_stats)
        if ev_errs:
            errors.extend(ev_errs)
            continue
        first_src = evs[0]["source_id"]
        nid = item.get("id") or f"N:{ntype}:{stable_token(name)}@{stable_token(first_src)}"
        ref = item.get("ref")
        if ref:
            if ref in ref_map:
                errors.append(f"{where}: duplicate ref {ref!r}")
            ref_map[ref] = nid
        if nid in seen_new_nids and not a.upsert:
            errors.append(f"{where}: duplicate node id in batch: {nid}")
        if nid in ni and not a.upsert:
            errors.append(f"{where}: node id already exists: {nid} (pass --upsert to merge)")
        seen_new_nids.add(nid)
        best_attr = max((e["attribution"] for e in evs), key=lambda x: ATTR_RANK.get(x, 0))
        best_strg = max((e["evidence_strength"] for e in evs), key=lambda x: STRENGTH_RANK.get(x, 0))
        node_obj = {
            "id": nid,
            "type": ntype,
            "canonical_name": name,
            "aliases": list(item.get("aliases") or item.get("alias") or []),
            "definition": item.get("definition") or "",
            "evidence": evs,
            "sources": sorted({e["source_id"] for e in evs}),
            "first_seen": first_src,
            "attribution": best_attr,
            "confidence": conf or default_confidence(best_attr, best_strg),
            "provenance": {"extraction": "llm", "verified_by": "scripts/graph_op.py"},
        }
        if "claim_kind" in item:
            node_obj["claim_kind"] = item["claim_kind"]
        prepared_nodes.append((ref or name, node_obj))

    all_node_ids = set(ni.keys()) | seen_new_nids
    node_types = {nid: node.get("type") for nid, node in ni.items()}
    node_types.update({node["id"]: node["type"] for _, node in prepared_nodes})
    prepared_edges = []
    seen_new_eids = set()
    ungrounded_warns = []
    for i, item in enumerate(raw_edges):
        where = f"edges[{i}]"
        if not isinstance(item, dict):
            errors.append(f"{where}: must be an object")
            continue
        etype = item.get("type")
        src_ref = item.get("src")
        dst_ref = item.get("dst")
        if not etype or not src_ref or not dst_ref:
            errors.append(f"{where}: requires 'type', 'src', and 'dst'")
            continue
        if not a.allow_custom_type and etype not in EDGE_TYPES:
            errors.append(f"{where}: unknown edge type {etype!r}")
        src_id = ref_map.get(src_ref, src_ref)
        dst_id = ref_map.get(dst_ref, dst_ref)
        if src_id not in all_node_ids:
            errors.append(f"{where}: unknown src node {src_ref!r}")
        if dst_id not in all_node_ids:
            errors.append(f"{where}: unknown dst node {dst_ref!r}")
        conf = item.get("confidence")
        if conf and conf not in CONFIDENCES:
            errors.append(f"{where}: invalid confidence {conf!r}")
        attr = item.get("attribution") or "author"
        strg = item.get("evidence_strength") or item.get("strength") or "direct"
        evs, ev_errs = _extract_spec_evidences(item, paras, attr, strg, where, snap_verbatim=snap, stats=snap_stats)
        if ev_errs:
            errors.extend(ev_errs)
            continue
        ev_srcs = sorted({e["source_id"] for e in evs})
        cond = item.get("conditions") or ""
        metric = item.get("metric")
        val = item.get("value")
        unit = item.get("unit") or ""
        unc = item.get("uncertainty")
        if etype == "outperforms" and node_types.get(src_id) in ("model", "method") and node_types.get(dst_id) == "conclusion":
            errors.append(f"{where}: outperforms needs an evaluated comparator, not a conclusion")
        if etype == "reports_value":
            if len(ev_srcs) != 1:
                errors.append(f"{where}: reports_value edge must have evidence from exactly one source")
            if not (isinstance(metric, str) and metric.strip()) or val is None or str(val).strip() == "":
                errors.append(f"{where}: reports_value requires 'metric' and 'value'")
            elif not value_grounded_in_quotes(val, [e["quote"] for e in evs], unit):
                wmsg = f"{where} reports_value value {val!r} was not matched numerically in quote"
                if not item.get("observation"):
                    errors.append(wmsg)
                else:
                    ungrounded_warns.append(wmsg)
                    eprint(f"WARNING: {wmsg}")
        fact = [src_id, dst_id, ev_srcs[0], cond, metric, val, unit or None]
        if isinstance(item.get("observation"), dict):
            fact.append({name: specification.get("value") for name, specification in sorted(item["observation"].items())
                         if isinstance(specification, dict)})
        eid = item.get("id") or f"E:{etype}:{stable_token(json.dumps(fact, ensure_ascii=False))}"
        if eid in seen_new_eids and not a.upsert:
            errors.append(f"{where}: duplicate edge id in batch: {eid}")
        if eid in ei and not a.upsert:
            errors.append(f"{where}: edge id already exists: {eid} (pass --upsert to merge)")
        seen_new_eids.add(eid)
        best_attr = max((e["attribution"] for e in evs), key=lambda x: ATTR_RANK.get(x, 0))
        best_strg = max((e["evidence_strength"] for e in evs), key=lambda x: STRENGTH_RANK.get(x, 0))
        edge_obj = {
            "id": eid,
            "type": etype,
            "src": src_id,
            "dst": dst_id,
            "evidence": evs,
            "conditions": cond,
            "confidence": conf or default_confidence(best_attr, best_strg),
            "evidence_strength": best_strg,
            "attribution": best_attr,
            "cross_paper": len(ev_srcs) >= 2,
        }
        if etype == "reports_value":
            edge_obj.update(metric=metric, value=val, unit=unit)
            if unc is not None and str(unc).strip():
                edge_obj["uncertainty"] = str(unc).strip()
        for field in ("observation", "conflict", "claim_kind"):
            if field in item:
                edge_obj[field] = item[field]
        if snap and isinstance(edge_obj.get("observation"), dict):
            edge_obj["observation"] = snap_observation_fields(edge_obj["observation"], evs)
        prepared_edges.append(edge_obj)

    if errors:
        sys.exit("REFUSED (batch validation failed):\n  " + "\n  ".join(errors))

    added_n, updated_n, added_e, updated_e = 0, 0, 0, 0
    out_node_map = {}
    for handle, node_obj in prepared_nodes:
        nid = node_obj["id"]
        out_node_map[handle] = nid
        if nid in ni:
            existing = ni[nid]
            overwrite = bool(getattr(a, "overwrite_fields", False))
            if overwrite and node_obj["canonical_name"] != existing["canonical_name"]:
                _append_unique(existing.setdefault("aliases", []), [existing["canonical_name"]])
                existing["canonical_name"] = node_obj["canonical_name"]
            _append_unique(existing.setdefault("aliases", []),
                           [al for al in [node_obj["canonical_name"], *node_obj["aliases"]]
                            if al != existing["canonical_name"]])
            _append_unique(existing["evidence"], node_obj["evidence"])
            existing["sources"] = evidence_sources(existing)
            if node_obj.get("definition") and (overwrite or not existing.get("definition")):
                existing["definition"] = node_obj["definition"]
            if overwrite:
                existing["attribution"] = node_obj["attribution"]
                existing["confidence"] = node_obj["confidence"]
            if node_obj.get("claim_kind") and (overwrite or not existing.get("claim_kind")):
                existing["claim_kind"] = node_obj["claim_kind"]
            if not overwrite:
                if ATTR_RANK.get(node_obj["attribution"], 0) > ATTR_RANK.get(existing.get("attribution", ""), 0):
                    existing["attribution"] = node_obj["attribution"]
                if CONF_RANK.get(node_obj["confidence"], 0) > CONF_RANK.get(existing.get("confidence", ""), 0):
                    existing["confidence"] = node_obj["confidence"]
            updated_n += 1
        else:
            g["nodes"].append(node_obj)
            ni[nid] = node_obj
            added_n += 1

    out_edge_ids = []
    for edge_obj in prepared_edges:
        eid = edge_obj["id"]
        out_edge_ids.append(eid)
        if eid in ei:
            existing = ei[eid]
            if existing["type"] == "reports_value" and any(
                e["source_id"] != edge_obj["evidence"][0]["source_id"] for e in existing["evidence"]
            ):
                sys.exit(f"REFUSED: cannot upsert cross-source evidence onto reports_value edge {eid}")
            _append_unique(existing["evidence"], edge_obj["evidence"])
            for field in ("observation", "conflict", "claim_kind"):
                if field in edge_obj and (getattr(a, "overwrite_fields", False) or field not in existing):
                    existing[field] = edge_obj[field]
            existing["cross_paper"] = len(evidence_sources(existing)) >= 2
            if ATTR_RANK.get(edge_obj["attribution"], 0) > ATTR_RANK.get(existing.get("attribution", ""), 0):
                existing["attribution"] = edge_obj["attribution"]
            if STRENGTH_RANK.get(edge_obj["evidence_strength"], 0) > STRENGTH_RANK.get(existing.get("evidence_strength", ""), 0):
                existing["evidence_strength"] = edge_obj["evidence_strength"]
            if CONF_RANK.get(edge_obj["confidence"], 0) > CONF_RANK.get(existing.get("confidence", ""), 0):
                existing["confidence"] = edge_obj["confidence"]
            updated_e += 1
        else:
            g["edges"].append(edge_obj)
            ei[eid] = edge_obj
            added_e += 1

    write_json(a.graph, g)
    print(json.dumps({
        "added_nodes": added_n,
        "updated_nodes": updated_n,
        "added_edges": added_e,
        "updated_edges": updated_e,
        "snapped_quotes": snap_stats["snapped"],
        "ungrounded_value_warnings": ungrounded_warns,
        "node_ids": out_node_map,
        "edge_ids": out_edge_ids,
    }, ensure_ascii=False))


def cmd_update_node(a):
    g = load_graph(a.graph)
    n = node_index(g).get(a.id) or sys.exit(f"REFUSED: unknown node {a.id}")
    if a.name is not None:
        if n["canonical_name"] != a.name:
            _append_unique(n.setdefault("aliases", []), [n["canonical_name"]])
            n["canonical_name"] = a.name
    if a.definition is not None:
        n["definition"] = a.definition
    if a.alias:
        _append_unique(n.setdefault("aliases", []), [al for al in a.alias if al != n["canonical_name"]])
    if a.attribution:
        if a.attribution not in ATTRIBUTIONS:
            sys.exit(f"REFUSED: invalid attribution {a.attribution!r}")
        n["attribution"] = a.attribution
    if a.confidence:
        if a.confidence not in CONFIDENCES:
            sys.exit(f"REFUSED: invalid confidence {a.confidence!r}")
        n["confidence"] = a.confidence
    write_json(a.graph, g)
    print(f"updated node {a.id}")


def cmd_delete_node(a):
    g = load_graph(a.graph)
    ni = node_index(g)
    if a.id not in ni:
        sys.exit(f"REFUSED: unknown node {a.id}")
    incident = [e["id"] for e in g["edges"] if e["src"] == a.id or e["dst"] == a.id]
    if incident and not a.cascade:
        sys.exit(f"REFUSED: node {a.id} has incident edge(s) {incident}; pass --cascade to delete them too")
    g["nodes"] = [n for n in g["nodes"] if n["id"] != a.id]
    g["edges"] = [e for e in g["edges"] if e["src"] != a.id and e["dst"] != a.id]
    write_json(a.graph, g)
    print(f"deleted node {a.id} (removed {len(incident)} edge(s))")


def cmd_delete_edge(a):
    g = load_graph(a.graph)
    if a.id not in edge_index(g):
        sys.exit(f"REFUSED: unknown edge {a.id}")
    g["edges"] = [e for e in g["edges"] if e["id"] != a.id]
    write_json(a.graph, g)
    print(f"deleted edge {a.id}")


def cmd_list(a):
    g = load_graph(a.graph)
    rows = []
    for n in g["nodes"]:
        if a.type and n["type"] != a.type:
            continue
        if a.source and a.source not in [e["source_id"] for e in n["evidence"]]:
            continue
        rows.append(f"{n['id']:<45} {n['type']:<12} src={sorted({e['source_id'] for e in n['evidence']})}")
    for e in g["edges"]:
        if a.type and e["type"] != a.type:
            continue
        if a.source and a.source not in [ev["source_id"] for ev in e["evidence"]]:
            continue
        rows.append(f"{e['id']:<45} {e['type']:<12} {e['src']} -> {e['dst']}")
    print("\n".join(rows) if rows else "(empty)")
    print(f"\n{len(g['nodes'])} nodes, {len(g['edges'])} edges")


def cmd_show(a):
    g = load_graph(a.graph)
    if a.node:
        print(json.dumps(node_index(g).get(a.node), ensure_ascii=False, indent=2))
    elif a.edge:
        print(json.dumps(edge_index(g).get(a.edge), ensure_ascii=False, indent=2))


def cmd_check(a):
    g = load_graph(a.graph)
    paras = load_paragraphs(a.para_dir)
    errs = []
    ni = node_index(g)
    for n in g["nodes"]:
        errs += verify(n.get("evidence", []), paras, f"node {n['id']}")
        if not n.get("evidence"):
            errs.append(f"node {n['id']} has no evidence")
        observed = evidence_sources(n)
        if "sources" in n and sorted(n["sources"]) != observed:
            errs.append(f"node {n['id']}: sources {n['sources']} differ from evidence sources {observed}")
        if n.get("attribution") not in ATTRIBUTIONS:
            errs.append(f"node {n['id']}: invalid attribution {n.get('attribution')!r}")
    for e in g["edges"]:
        errs += verify(e.get("evidence", []), paras, f"edge {e['id']}")
        if not e.get("evidence"):
            errs.append(f"edge {e['id']} has no evidence")
        if e["src"] not in ni or e["dst"] not in ni:
            errs.append(f"edge {e['id']} references unknown endpoint(s): {e['src']} -> {e['dst']}")
        if e["src"] == e["dst"]:
            errs.append(f"edge {e['id']} is a self-loop on {e['src']}")
            if e.get("type") == "reports_value":
                errs.append("reports_value should link the studied subject to a separate metric node")
        if e.get("attribution") not in ATTRIBUTIONS:
            errs.append(f"edge {e['id']}: invalid attribution {e.get('attribution')!r}")
        if (e.get("type") == "outperforms" and ni.get(e["src"], {}).get("type") in ("model", "method")
                and ni.get(e["dst"], {}).get("type") == "conclusion"):
            errs.append(f"edge {e['id']}: outperforms requires a comparator, not a conclusion")
        if e.get("type") == "reports_value":
            if len(evidence_sources(e)) != 1:
                errs.append(f"edge {e['id']}: reports_value must be paper-local")
            if not e.get("metric") or e.get("value") in (None, ""):
                errs.append(f"edge {e['id']}: reports_value missing metric or value")
            elif not e.get("observation") and not value_grounded_in_quotes(
                    e["value"], [item.get("quote","") for item in e.get("evidence",[])], e.get("unit","")):
                errs.append(f"edge {e['id']}: reports_value not grounded in cited evidence")
    nids = [n["id"] for n in g["nodes"]]
    dups = {i for i in nids if nids.count(i) > 1}
    if dups:
        errs.append(f"duplicate node ids: {sorted(dups)}")
    eids = [e["id"] for e in g["edges"]]
    ed_dups = {i for i in eids if eids.count(i) > 1}
    if ed_dups:
        errs.append(f"duplicate edge ids: {sorted(ed_dups)}")
    if errs:
        print("\n".join(errs))
        sys.exit(1)
    print(f"OK: {len(g['nodes'])} nodes, {len(g['edges'])} edges, all quotes verified")


def common_parser():
    cp = argparse.ArgumentParser(add_help=False)
    cp.add_argument("--graph", default=argparse.SUPPRESS)
    cp.add_argument("--para-dir", default=argparse.SUPPRESS)
    return cp


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter,
                                 parents=[common_parser()])
    sub = ap.add_subparsers(dest="cmd", required=True)

    sub.add_parser("init", parents=[common_parser()]).set_defaults(fn=cmd_init)

    p = sub.add_parser("add-node", parents=[common_parser()]); p.set_defaults(fn=cmd_add_node)
    for arg in ("--type", "--name", "--source", "--paragraph", "--quote"):
        p.add_argument(arg, required=True)
    p.add_argument("--alias", action="append")
    for arg in ("--definition", "--attribution", "--strength", "--confidence", "--id"):
        p.add_argument(arg)
    p.add_argument("--allow-custom-type", action="store_true")
    p.add_argument("--snap-verbatim", action="store_true")

    p = sub.add_parser("add-edge", parents=[common_parser()]); p.set_defaults(fn=cmd_add_edge)
    for arg in ("--type", "--src", "--dst", "--source", "--paragraph", "--quote"):
        p.add_argument(arg, required=True)
    for arg in ("--conditions", "--attribution", "--strength", "--confidence", "--id"):
        p.add_argument(arg)
    for arg in ("--metric", "--value", "--unit", "--uncertainty"):
        p.add_argument(arg)
    p.add_argument("--allow-custom-type", action="store_true")
    p.add_argument("--snap-verbatim", action="store_true")

    p = sub.add_parser("add-evidence", parents=[common_parser()]); p.set_defaults(fn=cmd_add_evidence)
    p.add_argument("--node"); p.add_argument("--edge")
    for arg in ("--source", "--paragraph", "--quote"):
        p.add_argument(arg, required=True)
    for arg in ("--attribution", "--strength"):
        p.add_argument(arg)
    p.add_argument("--snap-verbatim", action="store_true")

    p = sub.add_parser("batch", parents=[common_parser()]); p.set_defaults(fn=cmd_batch)
    p.add_argument("--spec", required=True)
    p.add_argument("--upsert", action="store_true")
    p.add_argument("--overwrite-fields", action="store_true", help="with --upsert, overwrite existing node definition/name/attribution/confidence")
    p.add_argument("--allow-custom-type", action="store_true")
    p.add_argument("--snap-verbatim", action="store_true")

    p = sub.add_parser("update-node", parents=[common_parser()]); p.set_defaults(fn=cmd_update_node)
    p.add_argument("--id", required=True)
    p.add_argument("--name"); p.add_argument("--definition")
    p.add_argument("--alias", action="append")
    p.add_argument("--attribution"); p.add_argument("--confidence")

    p = sub.add_parser("delete-node", parents=[common_parser()]); p.set_defaults(fn=cmd_delete_node)
    p.add_argument("--id", required=True)
    p.add_argument("--cascade", action="store_true")

    p = sub.add_parser("delete-edge", parents=[common_parser()]); p.set_defaults(fn=cmd_delete_edge)
    p.add_argument("--id", required=True)

    p = sub.add_parser("list", parents=[common_parser()]); p.set_defaults(fn=cmd_list)
    p.add_argument("--type"); p.add_argument("--source")

    p = sub.add_parser("show", parents=[common_parser()]); p.set_defaults(fn=cmd_show)
    p.add_argument("--node"); p.add_argument("--edge")

    sub.add_parser("check", parents=[common_parser()]).set_defaults(fn=cmd_check)

    a = ap.parse_args()
    a.graph = getattr(a, "graph", None) or str(WORK / "graph.draft.json")
    a.para_dir = getattr(a, "para_dir", None) or str(WORK / "paragraphs")
    a.fn(a)


if __name__ == "__main__":
    main()
