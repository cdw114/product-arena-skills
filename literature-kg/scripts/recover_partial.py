"""Inspect a failed one-paper batch and deliver a reviewed subgraph in a fresh directory."""
import argparse
from hashlib import sha256
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

from kg_common import read_json, write_json
from evidence_review import edge_conflict, observation_errors


def audit_edge(edge):
    if edge["type"] == "reports_value":
        return observation_errors(edge)
    if edge["type"] in ("contradicts", "conflicts_with") and not edge_conflict(edge):
        return ["A conflict needs two distinct passages and their comparison"]
    return []


def native(script, *args):
    return subprocess.run(
        [sys.executable, "-B", str(Path(__file__).with_name(script + ".py")), *map(str, args)],
        capture_output=True, text=True, encoding="utf-8",
        env={**os.environ, "PYTHONIOENCODING": "utf-8"})


def require(proc):
    if proc.returncode:
        raise ValueError((proc.stderr + proc.stdout).strip())


def recover(source, target, review_path):
    if target.exists():
        raise ValueError("Choose a new output directory for this checkpoint")
    spec_path = source / "batch.json"
    query_path = source / "queries_spec.json"
    spec = read_json(spec_path)
    queries = read_json(query_path)
    queries = queries if isinstance(queries, list) else queries.get("queries")
    if not isinstance(queries, list) or any(not isinstance(q, dict) or not q.get("id") for q in queries):
        raise ValueError("Reviewed recovery requires explicit query IDs")
    query_ids = [q["id"] for q in queries]
    if len(set(query_ids)) != len(query_ids):
        raise ValueError("Reviewed query IDs must be unique")
    fingerprints = {p.name: sha256(p.read_bytes()).hexdigest() for p in [spec_path, query_path]}
    for path in sorted((source / "paragraphs").glob("*.jsonl")):
        fingerprints["paragraphs/" + path.name] = sha256(path.read_bytes()).hexdigest()
    items = [item for kind in ("nodes", "edges") for item in spec[kind]]
    ids = [item.get("id") for item in items]
    if any(not isinstance(i, str) or not i for i in ids) or len(set(ids)) != len(ids):
        raise ValueError("Reviewed recovery requires distinct explicit item IDs")
    if any(item.get("ref") for item in items):
        raise ValueError("Use explicit node IDs in the submitted batch for reviewed recovery")
    if len(read_json(source / "sources.json")) != 1:
        raise ValueError("Reviewed recovery currently supports single-source batches")
    review = read_json(review_path) if review_path else None
    if review is not None:
        if review.get("fingerprints") != fingerprints:
            raise ValueError("Review does not match the graph, queries and paragraphs")
        for key in ("items", "queries"):
            decisions = review.get(key)
            if not isinstance(decisions, dict) or not all(isinstance(v, str) and v.strip() for v in decisions.values()):
                raise ValueError(f"Reviewed {key} must map IDs to explicit reasons")
        if set(review["items"]) - set(ids):
            raise ValueError("Unknown reviewed item ID")
        if set(review["queries"]) - set(query_ids):
            raise ValueError("Unknown reviewed question ID")
    target.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=target.parent) as temporary:
        stage = Path(temporary) / "checkpoint"
        stage.mkdir()
        work = Path(temporary) / "work"
        work.mkdir()
        for name in ("contract.json", "input_inventory.json", "scope.json", "sources.json", "change_log.json"):
            if (source / name).is_file():
                shutil.copyfile(source / name, work / name)
        shutil.copytree(source / "paragraphs", work / "paragraphs")
        graph = work / "graph.draft.json"
        para = work / "paragraphs"
        require(native("graph_op", "init", "--graph", graph))
        def submit(path):
            return native("graph_op", "batch", "--graph", graph, "--para-dir", para, "--spec", path, "--snap-verbatim")
        empty_graph = graph.read_bytes()
        original = submit(spec_path)
        original_error = (original.stderr + original.stdout).strip()
        if not original.returncode:
            raw = read_json(graph)
            audit_failures = [f"{edge['id']}: {msg}" for edge in raw["edges"] for msg in audit_edge(edge)]
            if not audit_failures:
                raise ValueError("The full batch passed. Use the regular all-or-nothing workflow.")
            original_error = "\n".join(audit_failures)
            graph.write_bytes(empty_graph)
        if any(read_json(graph).get(k) for k in ("nodes","edges")):
            raise ValueError("Unexpected partial mutation during the full batch check")
        rejected = {}
        retained = []
        for kind in ("nodes", "edges"):
            for item in spec[kind]:
                item_id = item["id"]
                if kind == "edges":
                    missing = [item.get(k) for k in ("src", "dst") if item.get(k) not in retained]
                    if missing:
                        rejected[item_id] = f"Required endpoint unavailable: {missing}"
                        continue
                single = work / "item.json"
                write_json(single, {kind: [item]})
                before = graph.read_bytes()
                proc = submit(single)
                if not proc.returncode:
                    proc = native("graph_op", "check", "--graph", graph, "--para-dir", para)
                if proc.returncode:
                    graph.write_bytes(before)
                    rejected[item_id] = (proc.stderr + proc.stdout).strip()
                elif kind == "edges" and (findings := audit_edge(read_json(graph)["edges"][-1])):
                    graph.write_bytes(before)
                    rejected[item_id] = " | ".join(findings)
                elif review is not None and item_id not in review["items"]:
                    graph.write_bytes(before)
                    rejected[item_id] = "Item has no confirmed semantic review"
                else:
                    retained.append(item_id)
        ledger = {"fingerprints": fingerprints, "retained_items": retained, "rejected_items": rejected,
                  "semantic_review": review, "full_batch_error": original_error}
        write_json(stage / "recovery.json", ledger)
        if review is not None:
            if not retained:
                raise ValueError("No independently supported graph items remain")
            data = read_json(graph)
            signatures = {q["id"]: sha256(json.dumps(q, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
                          for q in queries if q["id"] in review["queries"]}
            data["reviewed_partial"] = {"rejected_ids": sorted(rejected), "reviewed_queries": signatures}
            write_json(graph, data)
            require(native("export_graph", "--graph", graph, "--format", "json", "--out-dir", stage))
            write_json(work / "uncertainties.json", [{"item": k, "reason": "validation_error", "statement": v}
                                                     for k,v in rejected.items()])
            require(native("assemble_result", "--work", work, "--out", stage/"result.json", "--status", "partial",
                           "--status-reason", "Original batch failed; see recovery.json for withheld evidence.",
                           "--query-batch", query_path, "--evidence-audit"))
            require(native("validate_result", "--result", stage/"result.json", "--paragraphs", para,
                           "--evidence-audit", "--json-out", stage/"validation.json"))
            if read_json(stage/"result.json")["status"] != "partial":
                raise ValueError("Recovery must always remain partial")
        stage.rename(target)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--work", type=Path, required=True)
    parser.add_argument("--out-dir", type=Path, required=True)
    parser.add_argument("--review", type=Path, help="Reviewed item/query IDs and reasons with intake fingerprints")
    args = parser.parse_args()
    try:
        recover(args.work, args.out_dir, args.review)
    except (ValueError, KeyError, TypeError) as error:
        parser.exit(1, f"Recovery refused: {error}\n")
