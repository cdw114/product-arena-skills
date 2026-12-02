#!/usr/bin/env python3
"""Validate graph evidence, task answers, contract fields, and completion status."""
from __future__ import annotations

import argparse
import re
import sys
sys.dont_write_bytecode = True
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parent))
from inspect_inputs import doi_key, extract_case_questions, parse_manifest  # noqa: E402
from kg_common import (  # noqa: E402
    ATTRIBUTIONS, EDGE_TYPES, NODE_TYPES, _normalize_math_text, evidence_anchor, evidence_sources,
    load_paragraphs, quote_in_text, read_json, value_grounded_in_quotes, write_json,
)
from query_kg import ARG_KEYS, Q, REQUIRED_ARGS  # noqa: E402
from evidence_review import (
    claim_citation_matches, compound_cell_location, edge_conflict, limitation_errors, observation_errors, resolve_claims,
)
from pdf_region import sha256
from result_contract import contract_fields, contract_optional_properties, field_errors  # noqa: E402

STATUSES = {"success", "partial", "not_determinable", "refused"}
QUERY_STATUSES = {"ok", "partial", "unresolvable", "not_reported"}
LIST_FIELDS = ("sources", "nodes", "edges", "queries", "uncertainties", "merge_conflicts", "change_log", "unreported")
_DEF_REPORTED_RE = re.compile(r"^As reported by [^:]+:\s*", re.I)
_DEF_DOI_RE = re.compile(r"\b10\.\d{4,9}/[^\s,;)]+")
_DEF_ARXIV_RE = re.compile(r"\barXiv:\d+\.\d+(?:v\d+)?", re.I)
_DEF_IUPAC_MID_RE = re.compile(r"(?<=[A-Za-z])-\d+(?:,\d+)*-(?=[A-Za-z])")
_DEF_IUPAC_LEAD_RE = re.compile(r"(?<![A-Za-z0-9_])\d+(?:,\d+)*-(?=[A-Za-z]{3,})")
_DEF_NUM_RE = re.compile(
    r"(?<![A-Za-z0-9_])\d+(?:\.\d+)?(?:[eE][+-]?\d+)?%?"
    r"|(?<=[A-Za-z0-9_]-)\d+(?:\.\d+)?%?"
)


def nonblank(value):
    return isinstance(value, str) and bool(value.strip())


def evidence_items(value):
    if isinstance(value, dict):
        if {"source_id", "paragraph_id", "quote"} <= value.keys():
            yield value
        else:
            for child in value.values():
                yield from evidence_items(child)
    elif isinstance(value, list):
        for child in value:
            yield from evidence_items(child)


def validate(result, paragraphs, case, manifest, min_queries, evidence_audit=False, artifact_root=None):
    errors, warnings = [], []
    success = result.get("status") == "success"
    completion = errors if success else warnings
    metadata = result.get("_meta", {})
    evidence_audit = evidence_audit or metadata.get("evidence_audit") is True
    declared = metadata.get("output_contract", metadata.get("output_contract_keys", []))
    if case is not None:
        declared = case.get("output_contract") or case.get("contract") or []
        case_id = case.get("case_id") or case.get("id") or case.get("caseId")
        if case_id and result.get("case_id") != case_id:
            errors.append(f"E01 case_id must match {case_id}")
    fields = contract_fields(declared)
    properties = {**fields, **contract_optional_properties(declared)}
    for name, rule in properties.items():
        if name not in result:
            if name in fields:
                errors.append(f"E01 missing contract field {name}")
            continue
        required = name in fields
        for error in field_errors(result[name], rule, name, required=required):
            completion.append(f"Contract: {error}")
    for name in LIST_FIELDS:
        if not isinstance(result.get(name), list):
            errors.append(f"E01 {name} must be an array")
    if not nonblank(result.get("case_id")) or result.get("status") not in STATUSES:
        errors.append("E01 case_id or status missing/invalid")
    if errors:
        return errors, warnings

    sources = {source["source_id"]: source for source in result["sources"]}
    nodes = {node["id"]: node for node in result["nodes"]}
    edges = {edge["id"]: edge for edge in result["edges"]}
    graph_items = nodes | edges
    review_text = {}
    pdf_hashes = metadata.get("pdf_hashes", {})
    source_pages = {(sid, paragraph.get("page")) for (sid, _), paragraph in paragraphs.items()}
    for review in result.get("visual_reviews", []):
        sid, page, rid = review.get("source_id"), review.get("page"), review.get("id")
        region = review.get("region_px")
        key = (sid, page, rid)
        if (sid not in sources or type(page) is not int or page < 1 or not nonblank(rid)
            or type(region) is not list or len(region) != 4 or any(type(n) is not int for n in region)
            or min(region[:2]) < 0 or min(region[2:]) < 1
            or not nonblank(review.get("label")) or not nonblank(review.get("transcription"))
            or review.get("status") != "reviewed" or key in review_text
            or (sid, page) not in source_pages
            or not all(re.fullmatch(r"[0-9a-f]{64}", review.get(name, "")) for name in ("pdf_sha256", "image_sha256"))):
            errors.append(f"E09 invalid or unreviewed PDF region {key}")
            continue
        if pdf_hashes.get(sid) and review["pdf_sha256"] not in pdf_hashes[sid]:
            errors.append(f"E09 region {key} was rendered from a different PDF")
            continue
        if artifact_root is not None:
            image = Path(review.get("image", ""))
            if len(image.parts) != 2 or image.parts[0] != "pdf-evidence" or image.suffix.lower() != ".png":
                errors.append(f"E09 invalid image path for PDF region {key}")
                continue
            if not (artifact_root / image).is_file() or sha256(artifact_root / image) != review["image_sha256"]:
                errors.append(f"E09 missing or changed image for PDF region {key}")
                continue
        review_text[key] = review["transcription"]
    for name, items in (("sources", sources), ("nodes", nodes), ("edges", edges)):
        if len(items) != len(result[name]):
            errors.append(f"E08 duplicate IDs in {name}")
    if nodes.keys() & edges.keys():
        errors.append("E08 IDs shared by nodes and edges")

    declared_custom_types = set()
    for entry in result.get("change_log", []):
        if isinstance(entry, dict):
            if nonblank(entry.get("custom_type")):
                declared_custom_types.add(entry["custom_type"].strip())
            for field in ("what_changed", "step"):
                val = entry.get(field)
                if isinstance(val, str):
                    declared_custom_types.update(re.findall(r"custom_type:\s*([A-Za-z0-9_:-]+)", val))
        elif isinstance(entry, str):
            declared_custom_types.update(re.findall(r"custom_type:\s*([A-Za-z0-9_:-]+)", entry))

    def check_evidence(evidence, where):
        sid, pid, quote = evidence_anchor(evidence)
        if sid not in sources:
            errors.append(f"E05 {where}: unknown source {sid}")
        if "attribution" in evidence and evidence["attribution"] not in ATTRIBUTIONS:
            errors.append(f"E01 {where}: invalid evidence attribution {evidence['attribution']!r}")
        if evidence.get("evidence_strength") == "cooccurrence_only":
            errors.append(f"E04 {where}: cooccurrence_only evidence is forbidden")
        paragraph = paragraphs.get((sid, pid))
        if paragraph is None:
            errors.append(f"E03 {where}: paragraph {sid}/{pid} not found")
            return
        if not quote_in_text(quote, paragraph["text"]):
            errors.append(f"E02 {where}: quote is not an exact substring of {sid}/{pid}")
        if "page" in evidence and (
            paragraph.get("page") is None or evidence["page"] != paragraph["page"]
            or evidence.get("page_source") != "input"
        ):
            errors.append(f"E09 {where}: page must match the input and be marked page_source=input")
        if evidence.get("visual_id") and (sid, paragraph.get("page"), evidence["visual_id"]) not in review_text:
            errors.append(f"E09 {where}: visual review must refer to the same PDF page")

    by_doi = {doi_key(s.get("doi")): sid for sid, s in sources.items() if s.get("doi")}
    for identifier, item in graph_items.items():
        evidence = item.get("evidence") or []
        if not evidence and item.get("status") != "not_reported":
            errors.append(f"E04 {identifier} has no evidence")
        if item.get("evidence_strength") == "cooccurrence_only":
            errors.append(f"E04 {identifier}: cooccurrence_only is forbidden")
        if item.get("attribution") not in ATTRIBUTIONS:
            errors.append(f"E01 {identifier}: invalid attribution {item.get('attribution')!r}")
        if "claim_kind" in item and item["claim_kind"] not in (
            "observed", "derived", "approximation", "author_interpretation", "conjecture", "unconfirmed"
        ):
            errors.append(f"E01 {identifier}: invalid claim_kind")
        for citation in evidence:
            check_evidence(citation, identifier)
        observed = set(evidence_sources(item))
        if identifier in nodes:
            ntype = item.get("type")
            if not nonblank(ntype) or (ntype not in NODE_TYPES and ntype not in declared_custom_types):
                errors.append(f"E01 {identifier}: invalid node type {ntype!r}")
            if "sources" not in item:
                warnings.append(f"{identifier}: node missing 'sources' array")
            elif set(item["sources"]) != observed:
                errors.append(f"E05 {identifier}: declared sources differ from evidence sources")
            for field in ("source_id", "first_seen"):
                if item.get(field) and observed and item[field] not in observed:
                    errors.append(f"E05 {identifier}: {field} is outside its evidence")
            for field in ("doi", "title", "authors"):
                value = item.get(field)
                if not value:
                    continue
                owners = (
                    {by_doi[doi_key(value)]} if field == "doi" and doi_key(value) in by_doi
                    else {sid for sid, s in sources.items() if s.get(field) == value}
                )
                if owners and owners.isdisjoint(observed):
                    errors.append(f"E05 {identifier}: {field} is attributed to a different source")
            if set(item.get("merged_from", [])) & nodes.keys():
                errors.append(f"E07 {identifier}: merged_from references active node(s)")
            if len(observed) >= 2 and not item.get("merge_basis"):
                warnings.append(f"{identifier}: multi-paper node has no merge_basis")
            cited_only = bool(evidence) and all(
                ev.get("attribution", item.get("attribution")) in ("cited", "background") for ev in evidence
            )
            if item.get("confidence") == "high" and cited_only:
                warnings.append(f"{identifier}: cited/background evidence with high confidence")
            defn = item.get("definition") or ""
            if cited_only and defn.strip() and item.get("attribution") == "cited" and not defn.startswith("As reported by "):
                warnings.append(f"{identifier}: cited-only node definition should start with 'As reported by <source_id>: '")
            if defn.strip() and evidence:
                quotes_list = [ev.get("quote", "") for ev in evidence]
                defn_scan = _normalize_math_text(
                    _DEF_IUPAC_LEAD_RE.sub(
                        "",
                        _DEF_IUPAC_MID_RE.sub(
                            "-",
                            _DEF_ARXIV_RE.sub("", _DEF_DOI_RE.sub("", _DEF_REPORTED_RE.sub("", defn))),
                        ),
                    )
                )
                for num_tok in _DEF_NUM_RE.findall(defn_scan):
                    if not value_grounded_in_quotes(num_tok, quotes_list):
                        warnings.append(f"{identifier}: definition contains unquoted number {num_tok!r}")
                        break
        else:
            etype = item.get("type")
            if not nonblank(etype) or (etype not in EDGE_TYPES and etype not in declared_custom_types):
                errors.append(f"E01 {identifier}: invalid edge type {etype!r}")
            if item["src"] not in nodes or item["dst"] not in nodes:
                errors.append(f"E06 {identifier} references unknown endpoint(s)")
            if (etype == "outperforms"
                    and nodes.get(item["src"], {}).get("type") in {"method", "model"}
                    and nodes.get(item["dst"], {}).get("type") == "conclusion"):
                completion.append(
                    f"E10 {identifier}: outperforms targets conclusion {item['dst']}; "
                    "link to the evaluated comparator and keep the conclusion as a separate claim"
                )
            if item["src"] == item["dst"]:
                warnings.append(f"{identifier}: self-loop edge on {item['src']}")
            if item.get("cross_paper") and len(observed) < 2:
                errors.append(f"E05 {identifier}: cross_paper but fewer than two sources")
            if item["type"] == "reports_value":
                if len(observed) != 1:
                    errors.append(f"E05 {identifier}: reports_value must be paper-local")
                if not nonblank(item.get("metric")) or type(item.get("value")) not in (str, int, float) or item["value"] == "":
                    errors.append(f"E01 {identifier}: reports_value requires metric and value")
                elif evidence and not item.get("observation") and not value_grounded_in_quotes(
                    item["value"], [ev.get("quote", "") for ev in evidence], item.get("unit", "")
                ):
                    errors.append(f"E02 {identifier}: reports_value value {item['value']!r} is not grounded in its cited quote(s)")
                if "observation" in item:
                    errors.extend(f"E10 {identifier}: {message}" for message in observation_errors(item, review_text))
                elif evidence_audit:
                    completion.append(f"E10 {identifier}: audited reports_value requires anchored observation fields")
            if item["type"] in ("contradicts", "conflicts_with") and not edge_conflict(item):
                destination = completion if evidence_audit else warnings
                destination.append(f"E10 {identifier}: contradiction requires two distinct passages and their comparison")

    for pair in result.get("cross_paper_alignment", {}).get("pairs", []):
        if pair.get("decision") == "merge" and not pair.get("merge_basis"):
            errors.append(f"E07 merge {pair.get('a')}/{pair.get('b')} without merge_basis")
        if pair.get("decision") in ("keep_separate", "uncertain") and not (pair.get("reason") or pair.get("conflict")):
            errors.append(f"E07 {pair.get('a')}/{pair.get('b')} decision without reason")
        for evidence in evidence_items(pair):
            check_evidence(evidence, "alignment decision")
    for conflict in result["merge_conflicts"]:
        if evidence_audit and conflict.get("kind") in ("value_conflict", "source_discrepancy"):
            left, right = conflict.get("evidence_a"), conflict.get("evidence_b")
            if not left or not right or evidence_anchor(left) == evidence_anchor(right):
                errors.append("E10 conflict requires two distinct evidence anchors")
        for evidence in evidence_items(conflict):
            check_evidence(evidence, "merge conflict")
    for name in fields.keys() - set(LIST_FIELDS):
        if name in ("cross_paper_alignment", "scope"):
            continue
        for evidence in evidence_items(result.get(name)):
            check_evidence(evidence, f"contract field {name}")

    stats = result.get("stats") or {}
    if stats:
        if stats.get("nodes") != len(nodes) or stats.get("edges") != len(edges) or stats.get("queries") != len(result["queries"]):
            warnings.append("stats counts differ from result nodes/edges/queries lengths")

    found, executed = {}, set()
    for query in result["queries"]:
        identifier = query.get("id")
        if not nonblank(identifier) or identifier in found:
            errors.append(f"E08 missing or duplicate query ID {identifier}")
        found[identifier] = query
        query_result = query.get("result") or {}
        returned_nodes = set(query_result.get("nodes", []))
        returned_edges = set(query_result.get("edges", []))
        if returned_nodes - nodes.keys() or returned_edges - edges.keys():
            errors.append(f"E06 {identifier} references missing graph items")
        status = query.get("status")
        if status == "error" and result.get("status") == "partial":
            if (set(query) != {"id", "status", "question", "message"}
                    or not nonblank(query.get("message"))):
                errors.append(f"E01 {identifier}: a failed replay may only report its question and error")
            else:
                warnings.append(f"{identifier}: replay failed: {query['message']}")
            continue
        gaps = query.get("unresolvable", [])
        verified_empty = bool(query.get("verified_empty"))
        if status not in QUERY_STATUSES or not isinstance(gaps, list):
            errors.append(f"E01 {identifier}: invalid query status or gaps")
        elif status == "not_reported":
            if not nonblank(query.get("answer")) or not (nonblank(query.get("not_reported_reason")) or any(nonblank(g) for g in gaps)):
                errors.append(f"E01 {identifier}: not_reported query requires answer and reason")
        elif (status == "ok" and gaps) or (status in ("partial", "unresolvable") and not any(nonblank(gap) for gap in gaps)):
            errors.append(f"E01 {identifier}: query status and gaps disagree")
        descriptor = query.get("query") or {}
        operation = descriptor.get("name")
        if query_result.get("evidence", query.get("evidence", [])) != query.get("evidence", []):
            errors.append(f"E02 {identifier}: query evidence differs from its result evidence")
        if operation in Q and not (returned_nodes - nodes.keys() or returned_edges - edges.keys()):
            args = {
                key: (False if key == "undirected" else None)
                for key in ARG_KEYS
            }
            args.update(descriptor.get("args", {}))
            try:
                if any(not args[key] for key in REQUIRED_ARGS.get(operation, ())):
                    raise ValueError("required query arguments are missing")
                replayed, _ = Q[operation](result, SimpleNamespace(**args))
            except (TypeError, KeyError, ValueError) as exc:
                errors.append(f"E06 {identifier}: query cannot be replayed: {exc}")
            else:
                expected = replayed or {"nodes": [], "edges": []}
                if returned_nodes != {item["id"] for item in expected["nodes"]} or returned_edges != {item["id"] for item in expected["edges"]}:
                    errors.append(f"E06 {identifier}: query result differs from graph replay")
                elif any(
                    query_result.get(key) != expected[key]
                    for key in ("per_source_values", "compare_table") if key in expected
                ):
                    errors.append(f"E06 {identifier}: per-source query details differ from graph replay")
                elif operation == "path" and query_result.get("path_steps", []) != expected.get("path_steps", []):
                    errors.append(f"E06 {identifier}: ordered path differs from graph replay")
                elif operation == "paths" and query_result.get("paths") != expected.get("paths"):
                    errors.append(f"E06 {identifier}: ordered paths differ from graph replay")
                elif operation == "compare" and query_result.get("direct_edges") != expected.get("direct_edges"):
                    errors.append(f"E06 {identifier}: direct relations differ from graph replay")
                elif operation == "conflicts" and query_result.get("merge_conflicts", []) != expected.get("merge_conflicts", []):
                    errors.append(f"E06 {identifier}: conflicts differ from graph replay")
                elif verified_empty and (expected["nodes"] or expected["edges"] or status != "ok" or not nonblank(query.get("answer"))):
                    errors.append(f"E06 {identifier}: verified_empty requires empty replay, status=ok, and direct answer")
                else:
                    executed.add(identifier)
        selected = {i: graph_items[i] for i in returned_nodes | returned_edges if i in graph_items}
        anchored = set()
        query_source = descriptor.get("args", {}).get("source") if operation in ("by_source", "reports") else None
        for citation in query.get("evidence", []):
            target = citation.get("attached_to")
            candidates = selected.items() if target is None else [(target, selected.get(target, {}))]
            matches = [item_id for item_id, item in candidates if any(
                evidence_anchor(ev) == evidence_anchor(citation) and ev.get("visual_id") == citation.get("visual_id")
                for ev in item.get("evidence", [])
            )]
            if not matches:
                errors.append(f"E02 {identifier}: evidence was not copied from a returned graph item")
            if query_source and citation.get("source_id") != query_source:
                errors.append(f"E05 {identifier}: evidence outside queried source")
            check_evidence(citation, f"query {identifier}")
            anchored.update(matches)
        support = query.get("support", [])
        if not isinstance(support, list) or set(support) - anchored:
            errors.append(f"E06 {identifier}: support must point to returned items with evidence")
        if (status == "ok" or support) and not anchored and not verified_empty:
            completion.append(f"{identifier}: query has no supporting graph evidence")
        if "claims" in query:
            try:
                answer, expected_support = resolve_claims(query["claims"], graph_items, query_result, query.get("evidence", []))
            except (AttributeError, KeyError, ValueError, TypeError) as exc:
                errors.append(f"E10 {identifier}: {exc}")
            else:
                if query.get("answer") != answer or support != expected_support:
                    errors.append(f"E10 {identifier}: answer or support differs from rendered claims")
        elif evidence_audit and status in ("ok", "partial") and not verified_empty:
            completion.append(f"E10 {identifier}: audited answer requires claims with passage-level citations")
        if "limitations" in query:
            invalid = limitation_errors(query["limitations"])
            errors.extend(f"E10 {identifier}: {message}" for message in invalid)
            if not invalid and any(item["blocking"] and item["statement"] not in gaps for item in query["limitations"]):
                errors.append(f"E10 {identifier}: blocking limitations must appear in unresolvable")
        elif evidence_audit:
            completion.append(f"E10 {identifier}: audited query requires a limitations array")

    scope = result.get("scope", {})
    if success and scope.get("requires_graph", True) and not any(node.get("evidence") for node in nodes.values()):
        errors.append("Completion: task requires an evidence-backed graph")
    if success and any(source.get("status") in ("missing", "unreadable") for source in sources.values()):
        errors.append("Completion: declared corpus sources are missing or unreadable")
    planned = scope.get("questions", [])
    declared_questions = {q["id"]: q for q in extract_case_questions(case or {})}
    planned_ids = set()
    for question in planned:
        identifier = question.get("id")
        if not nonblank(identifier) or identifier in planned_ids or not nonblank(question.get("question")):
            errors.append("E01 scope.questions must contain distinct IDs and question text")
            continue
        planned_ids.add(identifier)
        declared_question = declared_questions.get(identifier, {})
        if declared_question and declared_question["question"] != question["question"]:
            completion.append(f"E10 {identifier}: question text differs from the case specification")
        query = found.get(identifier, {})
        if identifier not in executed or query.get("question") != question["question"]:
            completion.append(f"{identifier}: planned question missing a matching executed query")
            continue
        q_status = query.get("status")
        if q_status in ("partial", "unresolvable"):
            completion.append(f"{identifier}: planned question has unresolved gaps")
        if q_status in ("ok", "partial") and not query.get("verified_empty") and (not nonblank(query.get("answer")) or not query.get("support")):
            completion.append(f"{identifier}: planned question requires a direct answer and supporting graph IDs")
        claims = query.get("claims") or []
        required_sources = set(question.get("required_sources", [])) | set(declared_question.get("required_sources", []))
        if required_sources:
            cited_sources = {
                citation.get("source_id") for claim in claims for citation in claim.get("citations", [])
                if isinstance(citation, dict)
            }
            missing_sources = required_sources - cited_sources
            if missing_sources:
                completion.append(f"E10 {identifier}: answer claims lack required source citations {sorted(missing_sources)}")
        if (question.get("requires_path") or declared_question.get("requires_path")) and not any(
            claim.get("kind") == "path" for claim in claims
        ):
            completion.append(f"E10 {identifier}: planned question requires a replayed path claim")
        required_fields = set(question.get("required_observation_fields", [])) | set(
            declared_question.get("required_observation_fields", [])
        )
        observations = [edges.get(claim.get("edge"), {}).get("observation", {})
                        for claim in claims if claim.get("kind") == "observation"]
        actual_fields = {field for observation in observations for field in observation}
        if required_fields - actual_fields:
            completion.append(f"E10 {identifier}: missing observation fields {sorted(required_fields - actual_fields)}")
        if question.get("requires_compound_cells") or declared_question.get("requires_compound_cells"):
            with_dispersion = [obs for obs in observations if "dispersion" in obs]
            if not with_dispersion or any(
                not (location := compound_cell_location(obs.get("value", {})))
                or location != compound_cell_location(obs["dispersion"]) for obs in with_dispersion
            ):
                completion.append(f"E10 {identifier}: cited values with dispersion require the same reviewed table cell")
        minima = (question.get("min_visual_reviews", 0), declared_question.get("min_visual_reviews", 0))
        if any(type(number) is not int or number < 0 for number in minima):
            errors.append(f"E01 {identifier}: min_visual_reviews must be a nonnegative integer")
        elif minimum_reviews := max(minima):
            cited_reviews = set()
            for claim in claims:
                for cite in claim.get("citations", []):
                    matches = claim_citation_matches(cite, query.get("evidence", []))
                    if len(matches) == 1:
                        ev = matches[0]
                        key = (ev.get("source_id"), ev.get("page"), ev.get("visual_id"))
                        if key in review_text:
                            cited_reviews.add(key)
            if len(cited_reviews) < minimum_reviews:
                completion.append(f"E10 {identifier}: requires {minimum_reviews} cited PDF reviews, found {len(cited_reviews)}")
    for missing_id in sorted(declared_questions.keys() - planned_ids):
        completion.append(f"E10 {missing_id}: question from case specification is absent from scope")
    if len(executed) < min_queries:
        completion.append(f"Only {len(executed)} verified queries (minimum {min_queries})")
    for record in manifest:
        doi = doi_key(record.get("doi"))
        if doi and doi not in by_doi:
            warnings.append(f"manifest DOI {doi} missing from result.sources")
    return errors, warnings


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--result", required=True)
    parser.add_argument("--paragraphs", required=True)
    parser.add_argument("--manifest")
    parser.add_argument("--case")
    parser.add_argument("--min-queries", type=int)
    parser.add_argument("--evidence-audit", action="store_true", help="require structured claims, observations and limitations")
    parser.add_argument("--json-out", help="optional path to write structured validation.json")
    args = parser.parse_args()
    result_stats = {}
    try:
        result = read_json(args.result)
        result_stats = result.get("stats", {}) if isinstance(result, dict) else {}
        case = read_json(args.case) if args.case else None
        manifest = parse_manifest(Path(args.manifest)) if args.manifest else []
        minimum = args.min_queries
        if minimum is None:
            minimum = result.get("scope", {}).get(
                "min_queries", 3 if result.get("_meta", {}).get("profile") == "competition" else 0
            )
        if type(minimum) is not int or minimum < 0:
            raise ValueError("min_queries must be a nonnegative integer")
        errors, warnings = validate(result, load_paragraphs(args.paragraphs), case, manifest, minimum,
                                    args.evidence_audit, Path(args.result).parent)
    except (ValueError, OSError, TypeError, KeyError, AttributeError) as exc:
        errors, warnings = [f"Invalid result or inputs: {exc}"], []

    if args.json_out:
        write_json(args.json_out, {
            "valid": len(errors) == 0,
            "error_count": len(errors),
            "warning_count": len(warnings),
            "errors": errors,
            "warnings": warnings,
            "stats": result_stats,
        })
    print(f"validate_result: {len(errors)} error(s), {len(warnings)} warning(s)")
    for error in errors:
        print("  ERROR", error)
    for warning in warnings:
        print("  WARN ", warning)
    sys.exit(1 if errors else 0)


if __name__ == "__main__":
    main()
