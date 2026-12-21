"""Zero-built-in-key JSON Pointer contract binder with staged publish and manifest verification."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shlex
import shutil
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple

from io_probe import digest_file, loads_strict, read_json, require, write_json
from verify import validate_run

_SUPPORTED_SCHEMA_KEYS = {
    "type", "enum", "const", "required", "required_fields", "required_keys", "properties",
    "additionalProperties", "items", "minItems", "maxItems", "uniqueItems",
    "minimum", "maximum", "exclusiveMinimum", "exclusiveMaximum", "minLength", "maxLength", "pattern",
    "anyOf", "oneOf", "allOf", "not",
    "description", "title", "expected_files", "output_filename", "default", "examples", "$schema", "$id", "$comment",
}


def _norm_rel_file(raw: str) -> str:
    s = str(raw).strip().replace("\\", "/")
    for pref in ("/app/output/", "app/output/", "./output/", "output/", "./"):
        if s.startswith(pref):
            s = s[len(pref) :]
    require(not s.startswith("/") and ".." not in Path(s).parts, f"Unsafe relative output path: {raw!r}")
    return s


def resolve_pointer(obj: Any, ptr: str) -> Any:
    """RFC 6901 JSON Pointer resolver (supports empty root pointer '' and rejects leading-zero array indices)."""
    require(isinstance(ptr, str), f"JSON pointer must be str: {ptr!r}")
    if ptr == "":
        return obj
    require(ptr.startswith("/"), f"JSON pointer must start with '/': {ptr!r}")
    cur = obj
    for raw_part in ptr[1:].split("/"):
        part = raw_part.replace("~1", "/").replace("~0", "~")
        if isinstance(cur, list):
            require(part == "0" or (part.isascii() and part.isdigit() and not part.startswith("0")), f"Invalid RFC 6901 array index {part!r} in pointer {ptr}")
            idx = int(part)
            require(0 <= idx < len(cur), f"Array index {idx} out of range in pointer {ptr}")
            cur = cur[idx]
        elif isinstance(cur, dict):
            require(part in cur, f"Missing key {part!r} in pointer {ptr}; available keys: {sorted(cur.keys())[:24]}")
            cur = cur[part]
        else:
            raise ValueError(f"Cannot traverse into {type(cur).__name__} at {part!r} in {ptr}")
    return cur


def bind_template(node: Any, ctx: Dict[str, Any]) -> Any:
    if isinstance(node, list):
        return [bind_template(x, ctx) for x in node]
    if not isinstance(node, dict):
        return node
    if set(node.keys()) == {"$ref"}:
        return resolve_pointer(ctx, node["$ref"])
    return {k: bind_template(v, ctx) for k, v in node.items()}


def _is_json_type(val: Any, tname: str) -> bool:
    if tname == "object":
        return isinstance(val, dict)
    if tname == "array":
        return isinstance(val, list)
    if tname == "string":
        return isinstance(val, str)
    if tname == "boolean":
        return isinstance(val, bool)
    if tname == "null":
        return val is None
    if tname == "number":
        return isinstance(val, (int, float)) and not isinstance(val, bool)
    if tname == "integer":
        if isinstance(val, bool):
            return False
        return isinstance(val, int) or (isinstance(val, float) and val.is_integer())
    return True


def _json_equal(a: Any, b: Any) -> bool:
    """JSON instance equality: bool != int, 1 == 1.0, key-order-independent dicts, recursive lists."""
    if isinstance(a, bool) or isinstance(b, bool):
        return isinstance(a, bool) and isinstance(b, bool) and a is b
    if isinstance(a, (int, float)) and isinstance(b, (int, float)):
        return a == b
    if type(a) is not type(b):
        return False
    if isinstance(a, list):
        return len(a) == len(b) and all(_json_equal(x, y) for x, y in zip(a, b))
    if isinstance(a, dict):
        return a.keys() == b.keys() and all(_json_equal(a[k], b[k]) for k in a)
    return a == b


def validate_schema(val: Any, spec: Any, path: str = "", *, unsupported: Optional[Set[str]] = None) -> None:
    """Validate common JSON Schema constraints while transparently reporting any unrecognized keywords."""
    if spec is False:
        raise ValueError(f"{path or '/'}: forbidden by boolean schema `false`")
    if spec is True or not isinstance(spec, dict):
        return

    if unsupported is not None:
        for k in spec:
            if k not in _SUPPORTED_SCHEMA_KEYS:
                unsupported.add(f"{path or '/'}:{k}")

    if "const" in spec:
        require(_json_equal(spec["const"], val), f"{path or '/'}: value {val!r} != const {spec['const']!r}")
    if isinstance(spec.get("allOf"), list):
        for sub in spec["allOf"]:
            validate_schema(val, sub, path, unsupported=unsupported)
    if isinstance(spec.get("anyOf"), list):
        ok_any = False
        for sub in spec["anyOf"]:
            try:
                validate_schema(val, sub, path, unsupported=unsupported)
                ok_any = True
                break
            except ValueError:
                pass
        require(ok_any, f"{path or '/'}: value did not satisfy anyOf")
    if isinstance(spec.get("oneOf"), list):
        matches = 0
        for sub in spec["oneOf"]:
            try:
                validate_schema(val, sub, path, unsupported=unsupported)
                matches += 1
            except ValueError:
                pass
        require(matches == 1, f"{path or '/'}: value matched {matches} branches of oneOf (expected 1)")
    if "not" in spec:
        matched_not = False
        try:
            validate_schema(val, spec["not"], path, unsupported=unsupported)
            matched_not = True
        except ValueError:
            pass
        require(not matched_not, f"{path or '/'}: value must not satisfy `not` schema")

    typ = spec.get("type")
    if isinstance(typ, str):
        require(_is_json_type(val, typ), f"{path or '/'}: expected {typ}, got {type(val).__name__}")
    elif isinstance(typ, list):
        require(any(_is_json_type(val, t) for t in typ), f"{path or '/'}: expected one of {typ}, got {type(val).__name__}")

    if isinstance(spec.get("enum"), list):
        require(any(_json_equal(item, val) for item in spec["enum"]), f"{path or '/'}: value {val!r} not in enum {spec['enum']}")

    if isinstance(val, str):
        if "minLength" in spec:
            require(len(val) >= int(spec["minLength"]), f"{path or '/'}: string length < minLength {spec['minLength']}")
        if "maxLength" in spec:
            require(len(val) <= int(spec["maxLength"]), f"{path or '/'}: string length > maxLength {spec['maxLength']}")
        if isinstance(spec.get("pattern"), str):
            require(bool(re.search(spec["pattern"], val)), f"{path or '/'}: string does not match pattern {spec['pattern']!r}")

    if isinstance(val, (int, float)) and not isinstance(val, bool):
        if "minimum" in spec:
            require(val >= spec["minimum"], f"{path or '/'}: {val} < minimum {spec['minimum']}")
        if "maximum" in spec:
            require(val <= spec["maximum"], f"{path or '/'}: {val} > maximum {spec['maximum']}")
        if "exclusiveMinimum" in spec:
            require(val > spec["exclusiveMinimum"], f"{path or '/'}: {val} <= exclusiveMinimum {spec['exclusiveMinimum']}")
        if "exclusiveMaximum" in spec:
            require(val < spec["exclusiveMaximum"], f"{path or '/'}: {val} >= exclusiveMaximum {spec['exclusiveMaximum']}")

    if isinstance(val, dict):
        for rkey in ("required", "required_fields", "required_keys"):
            if isinstance(spec.get(rkey), list):
                for req_k in spec[rkey]:
                    if isinstance(req_k, str):
                        require(req_k in val, f"{path}/{req_k}: missing required key")
        props = spec.get("properties") if isinstance(spec.get("properties"), dict) else {}
        ap = spec.get("additionalProperties", True)
        extra = sorted(set(val.keys()) - set(props.keys()))
        if ap is False:
            require(not extra, f"{path or '/'}: unexpected additionalProperties {extra} (allowed: {sorted(props.keys())}; bind exact leaf $refs)")
        elif isinstance(ap, dict):
            for k in extra:
                validate_schema(val[k], ap, f"{path}/{k}", unsupported=unsupported)
        for k in val.keys() & props.keys():
            validate_schema(val[k], props[k], f"{path}/{k}", unsupported=unsupported)

    if isinstance(val, list):
        if "minItems" in spec:
            require(len(val) >= int(spec["minItems"]), f"{path or '/'}: array length {len(val)} < minItems {spec['minItems']}")
        if "maxItems" in spec:
            require(len(val) <= int(spec["maxItems"]), f"{path or '/'}: array length {len(val)} > maxItems {spec['maxItems']}")
        if spec.get("uniqueItems") is True:
            for i in range(len(val)):
                for j in range(i + 1, len(val)):
                    require(not _json_equal(val[i], val[j]), f"{path or '/'}: duplicate items at indices {i} and {j} violate uniqueItems=true")
        if "items" in spec:
            it_spec = spec["items"]
            for i, item in enumerate(val):
                validate_schema(item, it_spec, f"{path}/{i}", unsupported=unsupported)


def _published_replay_md(cleaned_fn: str) -> str:
    q_fn = shlex.quote(cleaned_fn)
    q_clean_dst = shlex.quote(f"/tmp/sdc_replay/clean/{cleaned_fn}")
    return (
        "# Published Output Replay Instructions\n\n"
        "This directory is a flat published delivery (`/app/output`). To independently reproduce and compare "
        "against original inputs under `DATA_ROOT`, run into a fresh work directory:\n\n"
        "```bash\n"
        "python3 -B code/pipeline.py run plan.json DATA_ROOT /tmp/sdc_replay\n"
        "python3 -B code/verify.py /tmp/sdc_replay --inputs DATA_ROOT\n"
        f"cmp {q_fn} {q_clean_dst}\n"
        "cmp quality_report.md /tmp/sdc_replay/report/quality_report.md\n"
        "```\n"
    )


def _stage_run_artifacts(run_dir: Path, stage_dir: Path) -> Tuple[List[Dict[str, Any]], Dict[str, str]]:
    """Copy verified run outputs into a clean staging directory and compute published SHA-256 manifest."""
    stage_dir.mkdir(parents=True, exist_ok=False)
    qsum = read_json(run_dir / "clean" / "quality_summary.json")
    cleaned_fn = qsum["cleaned_filename"]
    copy_pairs = [
        (run_dir / "clean" / cleaned_fn, cleaned_fn),
        (run_dir / "clean" / "row_decisions.csv", "row_decisions.csv"),
        (run_dir / "clean" / "change_log.jsonl", "change_log.jsonl"),
        (run_dir / "clean" / "unit_mapping.json", "unit_mapping.json"),
        (run_dir / "clean" / "duplicate_groups.json", "duplicate_groups.json"),
        (run_dir / "clean" / "conflicts.csv", "conflicts.csv"),
        (run_dir / "clean" / "quarantine.csv", "quarantine.csv"),
        (run_dir / "clean" / "mirrors.json", "mirrors.json"),
        (run_dir / "report" / "quality_report.json", "quality_report.json"),
        (run_dir / "report" / "quality_report.md", "quality_report.md"),
        (run_dir / "checks.json", "checks.json"),
        (run_dir / "state.json", "state.json"),
        (run_dir / "plan.json", "plan.json"),
    ]
    top_artifacts: List[Dict[str, Any]] = []
    full_hashes: Dict[str, str] = {}
    for src, rel in copy_pairs:
        if src.is_file():
            dst = stage_dir / rel
            shutil.copyfile(src, dst)
            h = digest_file(dst)
            full_hashes[rel] = h
            top_artifacts.append({"path": rel, "size_bytes": dst.stat().st_size, "sha256": h})

    replay_bytes = _published_replay_md(cleaned_fn).encode("utf-8")
    (stage_dir / "replay.md").write_bytes(replay_bytes)
    h_rep = hashlib.sha256(replay_bytes).hexdigest()
    full_hashes["replay.md"] = h_rep
    top_artifacts.append({"path": "replay.md", "size_bytes": len(replay_bytes), "sha256": h_rep})

    code_src = run_dir / "code"
    for cp in sorted(code_src.rglob("*")):
        if cp.is_file():
            rel = "code/" + cp.relative_to(code_src).as_posix()
            dst = stage_dir / rel
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(cp, dst)
            full_hashes[rel] = digest_file(dst)
    top_artifacts.sort(key=lambda x: x["path"])
    return top_artifacts, full_hashes


def _commit_staged(stage_dir: Path, out_dir: Path) -> None:
    """Copy validated staged files into out_dir without deleting unrelated extra files."""
    out_dir.mkdir(parents=True, exist_ok=True)
    for p in sorted(stage_dir.rglob("*")):
        if p.is_file():
            dst = out_dir / p.relative_to(stage_dir)
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(p, dst)


def _check_artifact_file(base_dir: Path, rel: str, change_events: int, *, fallback_dir: Optional[Path] = None) -> None:
    fp = (base_dir / rel).resolve()
    in_base = fp.is_relative_to(base_dir.resolve()) and fp.is_file()
    if not in_base and fallback_dir is not None:
        fp = (fallback_dir / rel).resolve()
        require(fp.is_relative_to(fallback_dir.resolve()) and fp.is_file(), f"Missing output artifact: {rel}")
    else:
        require(in_base, f"Missing output artifact: {rel}")
    if rel == "change_log.jsonl" and change_events == 0:
        return
    require(fp.stat().st_size > 0, f"Output artifact is empty (0 bytes): {rel}")


def deliver(
    case_path: Path,
    run_dir: Path,
    binding_path: Path,
    out_dir: Path,
    *,
    build: bool = False,
    inputs_root: Optional[Path] = None,
) -> Dict[str, Any]:
    """Verify run_dir, bind output_contract in a clean staging dir, commit to out_dir, and verify result.json parity."""
    validate_run(run_dir, inputs_root=inputs_root)
    case_obj = read_json(case_path)
    bind_spec = read_json(binding_path)
    idx = read_json(run_dir / "index.json")
    qsum = read_json(run_dir / "clean" / "quality_summary.json")
    qrep = read_json(run_dir / "report" / "quality_report.json")
    require(case_obj.get("case_id") == idx.get("case_id"), f"case_id mismatch: {case_obj.get('case_id')} vs {idx.get('case_id')}")

    stage_dir: Optional[Path] = None
    try:
        if build:
            out_dir.parent.mkdir(parents=True, exist_ok=True)
            stage_dir = out_dir.parent / f".stage_{out_dir.name}_{os.getpid()}"
            if stage_dir.exists():
                shutil.rmtree(stage_dir)
            artifacts_manifest, full_hashes = _stage_run_artifacts(run_dir, stage_dir)
            check_dir = stage_dir
        else:
            check_dir = out_dir
            pub_man_p = out_dir / "published_manifest.json"
            require(pub_man_p.is_file(), "published_manifest.json missing in output directory; re-run with --build.")
            pub_man = read_json(pub_man_p)
            require(pub_man.get("case_id") == case_obj["case_id"], f"published_manifest.json case_id mismatch: {pub_man.get('case_id')!r}")
            full_hashes = dict(pub_man.get("files") or {})
            for rel, expected_h in full_hashes.items():
                fp = (out_dir / rel).resolve()
                require(fp.is_relative_to(out_dir.resolve()) and fp.is_file(), f"Published file missing: {rel}")
                require(digest_file(fp) == expected_h, f"Published file tampered on disk: {rel}")
            artifacts_manifest = [
                {"path": rel, "size_bytes": (out_dir / rel).stat().st_size, "sha256": expected_h}
                for rel, expected_h in sorted(full_hashes.items())
                if "/" not in rel and rel not in ("result.json", "published_manifest.json")
            ]

        change_log_events = [
            loads_strict(ln)
            for ln in (run_dir / "clean" / "change_log.jsonl").read_text(encoding="utf-8").splitlines()
            if ln.strip()
        ]
        ctx = {
            "case": case_obj,
            "index": idx,
            "report": qrep,
            "summary": qsum,
            "units": read_json(run_dir / "clean" / "unit_mapping.json"),
            "duplicates": read_json(run_dir / "clean" / "duplicate_groups.json"),
            "mirrors": read_json(run_dir / "clean" / "mirrors.json"),
            "sources": read_json(run_dir / "ingest" / "catalog.json"),
            "state": read_json(run_dir / "state.json"),
            "checks": read_json(run_dir / "checks.json"),
            "change_log": change_log_events,
            "artifacts": artifacts_manifest,
        }
        expected = bind_template(bind_spec["template"], ctx)
        require(isinstance(expected, dict), "Bound result.json root must be a JSON object.")

        contract = case_obj.get("output_contract")
        if isinstance(contract, list):
            contract = {"required": contract}

        # Enforce root case_id
        if "case_id" not in expected:
            closed_no_cid = (
                isinstance(contract, dict)
                and contract.get("additionalProperties") is False
                and "case_id" not in (contract.get("properties") or {})
            )
            require(not closed_no_cid, "Contract conflict: root `case_id` is required, but closed additionalProperties:false schema forbids it.")
            expected = {"case_id": case_obj["case_id"], **expected}
        require(expected["case_id"] == case_obj["case_id"], "Bound result.json `case_id` mismatch.")

        # Propagate honest status when allowed by contract
        if "status" not in expected:
            closed_no_status = (
                isinstance(contract, dict)
                and contract.get("additionalProperties") is False
                and "status" not in (contract.get("properties") or {})
            )
            if not closed_no_status:
                expected["status"] = idx["status"]
        if idx.get("status") != "completed" and "status" in expected:
            norm_st = str(expected["status"]).strip().lower()
            require(norm_st not in ("ok", "complete", "completed", "success"), "Partial or failed run mislabeled as completed in result.json.")

        if isinstance(contract, dict) and contract.get("output_filename"):
            req_out_fn = _norm_rel_file(str(contract["output_filename"]))
            require(req_out_fn == qsum["cleaned_filename"], f"Contract output_filename {req_out_fn!r} != cleaned_filename {qsum['cleaned_filename']!r}.")

        extra_dir = out_dir if build else None
        unsupported_kw: Set[str] = set()
        if isinstance(contract, dict):
            validate_schema(expected, contract, "", unsupported=unsupported_kw)
            for exp_f in contract.get("expected_files") or []:
                rel = _norm_rel_file(exp_f)
                if rel == "result.json":
                    continue
                _check_artifact_file(check_dir, rel, len(change_log_events), fallback_dir=extra_dir)

        for ptr in bind_spec.get("required") or []:
            resolve_pointer(expected, ptr)
        for ptr in bind_spec.get("artifacts") or []:
            if isinstance(ptr, str) and not ptr.startswith("/"):
                rel = _norm_rel_file(ptr)
                if rel != "result.json":
                    _check_artifact_file(check_dir, rel, len(change_log_events), fallback_dir=extra_dir)
                continue
            val = resolve_pointer(expected, ptr)
            items = val if isinstance(val, list) else [val]
            for item in items:
                rel = _norm_rel_file(item["path"] if isinstance(item, dict) else str(item))
                if rel == "result.json":
                    continue
                _check_artifact_file(check_dir, rel, len(change_log_events), fallback_dir=extra_dir)

        expected_bytes = (json.dumps(expected, ensure_ascii=False, allow_nan=False, indent=2) + "\n").encode("utf-8")

        if build and stage_dir is not None:
            write_json(stage_dir / "published_manifest.json", {"case_id": case_obj["case_id"], "files": full_hashes})
            (stage_dir / "result.json").write_bytes(expected_bytes)
            _commit_staged(stage_dir, out_dir)

        target = out_dir / "result.json"
        require(target.is_file(), "result.json not found in output directory.")
        actual_bytes = target.read_bytes()
        require(actual_bytes == expected_bytes, "Disk result.json bytes differ from verified binding.")
        actual = loads_strict(actual_bytes.decode("utf-8"))
        return {
            "ok": True,
            "result_path": str(target),
            "artifacts_published": len(artifacts_manifest),
            "manifest_files_verified": len(full_hashes),
            "status": actual.get("status"),
            "unsupported_schema_keywords": sorted(unsupported_kw),
        }
    finally:
        if stage_dir is not None and stage_dir.exists():
            shutil.rmtree(stage_dir, ignore_errors=True)


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="Bind case.json output_contract to verified cleaning artifacts.")
    ap.add_argument("case_json", type=Path)
    ap.add_argument("run_dir", type=Path)
    ap.add_argument("binding_json", type=Path)
    ap.add_argument("out_dir", type=Path)
    ap.add_argument("--build", action="store_true", help="Stage, validate, and publish artifacts + result.json.")
    ap.add_argument("--inputs", type=Path, default=None, help="Optional original input root to re-verify raw & rule_sources hashes.")
    args = ap.parse_args(argv)
    try:
        res = deliver(args.case_json, args.run_dir, args.binding_json, args.out_dir, build=args.build, inputs_root=args.inputs)
    except Exception as exc:
        print(json.dumps({"ok": False, "error": f"{type(exc).__name__}: {exc}"}, ensure_ascii=False), file=sys.stderr)
        return 1
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
