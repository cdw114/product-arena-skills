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
    "value", "path", "file", "filepath", "file_path", "output", "filename",
    "role", "kind", "artifact_kind", "fields", "outputs", "artifacts", "version",
    "table", "table_name", "input", "name", "field", "key", "id",
}
_EXTRA_JSON_SCHEMA_KEYWORDS = {
    "minProperties", "maxProperties", "patternProperties", "dependentRequired", "dependentSchemas",
    "dependencies", "propertyNames", "if", "then", "else", "$ref", "$defs", "definitions",
    "format", "multipleOf", "contains", "minContains", "maxContains", "prefixItems", "unevaluatedProperties",
    "unevaluatedItems", "contentEncoding", "contentMediaType", "readOnly", "writeOnly", "deprecated",
}
_SCHEMA_META_KEYS = frozenset(_SUPPORTED_SCHEMA_KEYS | _EXTRA_JSON_SCHEMA_KEYWORDS)


def _contains_unresolved_placeholder(obj: Any) -> bool:
    if isinstance(obj, str):
        return "{{M:" in obj
    if isinstance(obj, list):
        return any(_contains_unresolved_placeholder(v) for v in obj)
    if isinstance(obj, dict):
        return any(_contains_unresolved_placeholder(v) for v in obj.values())
    return False


def _contract_declared_keys(spec: Any) -> Tuple[List[str], Dict[str, Any], Optional[Set[str]]]:
    if isinstance(spec, list):
        r_list: List[str] = []
        p_map: Dict[str, Any] = {}
        for item in spec:
            if isinstance(item, str) and item not in r_list:
                r_list.append(item)
            elif isinstance(item, dict):
                nm = item.get("name") or item.get("field") or item.get("key") or item.get("id")
                if isinstance(nm, str) and nm:
                    if nm not in r_list:
                        r_list.append(nm)
                    p_map[nm] = item
        return r_list, p_map, None
    if not isinstance(spec, dict):
        return [], {}, None
    if isinstance(spec.get("result.json"), dict):
        spec = spec["result.json"]
    req_keys: List[str] = []
    for rkey in ("required", "required_fields", "required_keys"):
        for k in spec.get(rkey) or []:
            if isinstance(k, str) and k not in req_keys:
                req_keys.append(k)
    props: Dict[str, Any] = dict(spec.get("properties")) if isinstance(spec.get("properties"), dict) else {}
    fields_raw = spec.get("fields")
    if isinstance(fields_raw, dict):
        for fk, fv in fields_raw.items():
            if isinstance(fk, str):
                props.setdefault(fk, fv if isinstance(fv, dict) else {"type": str(fv)} if isinstance(fv, str) else {})
    elif isinstance(fields_raw, list):
        for item in fields_raw:
            if isinstance(item, str):
                if item not in req_keys:
                    req_keys.append(item)
            elif isinstance(item, dict):
                nm = item.get("name") or item.get("field") or item.get("key") or item.get("id")
                if isinstance(nm, str) and nm:
                    props.setdefault(nm, item)
                    if nm not in req_keys:
                        req_keys.append(nm)
    for out_container in ("outputs",):
        out_raw = spec.get(out_container)
        if isinstance(out_raw, dict):
            for ok_k, ok_v in out_raw.items():
                if isinstance(ok_k, str):
                    props.setdefault(ok_k, ok_v if isinstance(ok_v, dict) else {"type": "string", "value": ok_v} if isinstance(ok_v, str) else {})
        elif isinstance(out_raw, list):
            for item in out_raw:
                if isinstance(item, dict):
                    nm = item.get("name") or item.get("field") or item.get("key") or item.get("id")
                    if isinstance(nm, str) and nm:
                        props.setdefault(nm, item)
    if not props and not req_keys:
        for k, v in spec.items():
            if isinstance(k, str) and k not in _SCHEMA_META_KEYS:
                req_keys.append(k)
                if isinstance(v, dict):
                    props[k] = v
    allowed: Optional[Set[str]] = None
    if spec.get("additionalProperties") is False:
        if props:
            allowed = set(props.keys())
        elif req_keys:
            allowed = set(req_keys)
    return req_keys, props, allowed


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
    if tname in ("string", "file", "table", "path"):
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


_ARTIFACT_PATH_EXTS = {
    ".csv", ".tsv", ".txt", ".json", ".jsonl", ".ndjson", ".md",
    ".sql", ".png", ".svg", ".pdf", ".log", ".sqlite", ".db", ".py",
}
_ARTIFACT_KEY_NAMES = {
    "cleaned_table", "cleaned_csv", "cleaned_filename", "clean_data",
    "quality_report", "change_records", "change_log", "changes", "changelog",
    "verification", "checks", "duplicates", "duplicate_groups",
    "conflicts", "conflicts_csv", "quarantine", "quarantine_csv",
    "row_decisions", "row_decisions_csv", "field_catalog", "field_catalog_csv",
    "schema_sql", "sql_schema", "mirrors", "mirror_audit", "cross_table_alignment",
    "unit_mapping", "rules", "chart", "quality_overview",
}


def _declared_artifact_path(key: str, prop_spec: Any) -> Optional[str]:
    if not isinstance(prop_spec, dict):
        return None
    for pk in ("path", "file", "filepath", "file_path", "output", "filename"):
        v = prop_spec.get(pk)
        if isinstance(v, str) and v.strip() and "\n" not in v:
            return _norm_rel_file(v)
    cand = prop_spec.get("value")
    if isinstance(cand, str) and cand.strip() and "\n" not in cand:
        typ = prop_spec.get("type")
        ext = Path(cand.strip()).suffix.lower()
        k_norm = str(key or "").strip().lower().replace("-", "_")
        if typ in (None, "string", "file", "table", "path") and (
            ext in _ARTIFACT_PATH_EXTS or typ in ("file", "table", "path") or k_norm in _ARTIFACT_KEY_NAMES
        ):
            # Guard against scalar enum/status values like value="ok" when no file extension is present
            if ext in _ARTIFACT_PATH_EXTS or "/" in cand or "\\" in cand:
                return _norm_rel_file(cand)
    return None


def _canonical_source_for_artifact_key(key: str, target_rel: str, idx: Dict[str, Any], qrep: Dict[str, Any]) -> Optional[str]:
    k = str(key or "").strip().lower().replace("-", "_")
    ext = Path(target_rel).suffix.lower()
    if k in ("cleaned_table", "cleaned_csv", "cleaned_filename", "clean_data") or ("clean" in k and ext == ".csv"):
        return idx["cleaned_filename"]
    if k in ("quality_report", "report") or "quality_report" in k:
        return "quality_report.json" if ext == ".json" else "quality_report.md"
    if k in ("change_records", "change_log", "changes", "changelog") or "change" in k:
        return "change_log.jsonl"
    if k in ("verification", "checks", "self_check") or "verif" in k:
        return "checks.json"
    if k in ("duplicates", "duplicate_groups"):
        return "duplicate_groups.json"
    if k in ("conflicts", "conflicts_csv", "conflict_groups"):
        return "conflicts.csv" if ext == ".csv" else "duplicate_groups.json"
    if k in ("quarantine", "quarantine_csv"):
        return "quarantine.csv"
    if k in ("row_decisions", "row_decisions_csv", "audit", "cell_audit"):
        return "row_decisions.csv"
    if k in ("field_catalog", "field_catalog_csv"):
        return "field_catalog.csv"
    if k in ("schema_sql", "sql_schema", "schema") and ext == ".sql":
        return "schema.sql"
    if k in ("mirrors", "mirror_audit", "mirror_parity", "cross_table_alignment"):
        return "mirrors.json"
    if k in ("unit_conversions", "units", "unit_mapping") and ext == ".json":
        return "unit_mapping.json"
    if k in ("rules", "plan") and ext == ".json":
        return "plan.json"
    if any(tok in k for tok in ("chart", "visual", "overview", "plot", "figure")):
        vcs = [str(c) for c in (qrep.get("visual_charts") or []) if str(c).strip()]
        if ext == ".svg":
            return next((c for c in vcs if c.lower().endswith(".svg")), vcs[0] if vcs else None)
        return next((c for c in vcs if c.lower().endswith(".png")), vcs[0] if vcs else None)
    return None


def _materialize_contract_artifact_aliases(
    contract: Any,
    stage_dir: Path,
    idx: Dict[str, Any],
    qrep: Dict[str, Any],
    top_artifacts: List[Dict[str, Any]],
    full_hashes: Dict[str, str],
) -> None:
    """Materialize contract-requested relative file aliases (e.g. properties.<k>.value = 'deliverables/final.csv') from verified staged outputs."""
    def _copy_alias(src_rel: str, dst_rel: str) -> None:
        if not src_rel or not dst_rel or dst_rel == "result.json" or dst_rel == src_rel:
            return
        if dst_rel in full_hashes or dst_rel.startswith("code/"):
            return
        src_p = (stage_dir / src_rel).resolve()
        dst_p = (stage_dir / dst_rel).resolve()
        if not (src_p.is_relative_to(stage_dir.resolve()) and src_p.is_file()):
            return
        require(dst_p.is_relative_to(stage_dir.resolve()), f"Unsafe contract artifact target path: {dst_rel!r}")
        dst_p.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(src_p, dst_p)
        h = digest_file(dst_p)
        full_hashes[dst_rel] = h
        top_artifacts.append({"path": dst_rel, "size_bytes": dst_p.stat().st_size, "sha256": h})

    if isinstance(contract, dict) and contract.get("output_filename"):
        req_out = _norm_rel_file(str(contract["output_filename"]))
        if req_out != idx["cleaned_filename"] and Path(req_out).name == idx["cleaned_filename"]:
            _copy_alias(idx["cleaned_filename"], req_out)

    _, props, _ = _contract_declared_keys(contract)
    for k, p_spec in props.items():
        target_rel = _declared_artifact_path(k, p_spec)
        if not target_rel or target_rel == "result.json":
            continue
        if target_rel in full_hashes:
            continue
        src_rel = _canonical_source_for_artifact_key(k, target_rel, idx, qrep)
        if src_rel:
            _copy_alias(src_rel, target_rel)
    top_artifacts.sort(key=lambda x: x["path"])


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


def _reproduce_script_source() -> str:
    return '''#!/usr/bin/env python3
"""Portable one-command replay & byte-exact parity verifier for published cleaning outputs."""

from __future__ import annotations

import argparse
import hashlib
import json
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any, Dict, List


def _sha256(p: Path) -> str:
    h = hashlib.sha256()
    with p.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 16), b""):
            h.update(chunk)
    return h.hexdigest()


def main(argv: List[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Independently replay cleaning pipeline and verify byte-exact parity.")
    ap.add_argument("--execute", action="store_true", help="Execute full end-to-end replay and compare artifacts.")
    ap.add_argument("--input-dir", type=Path, default=None, help="Override original input directory.")
    ap.add_argument("--work-dir", type=Path, default=None, help="Optional scratch work directory (default: temp dir).")
    args = ap.parse_args(argv)

    out_dir = Path(__file__).resolve().parent
    recipe_path = out_dir / "publish_recipe.json"
    manifest_path = out_dir / "published_manifest.json"
    if not recipe_path.is_file() or not manifest_path.is_file():
        print(json.dumps({"ok": False, "passed": False, "error": "Missing publish_recipe.json or published_manifest.json"}, ensure_ascii=False))
        return 1

    recipe = json.loads(recipe_path.read_text(encoding="utf-8"))
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    orig_state = json.loads((out_dir / "state.json").read_text(encoding="utf-8")) if (out_dir / "state.json").is_file() else {}
    orig_plan = json.loads((out_dir / "plan.json").read_text(encoding="utf-8")) if (out_dir / "plan.json").is_file() else {}
    in_dir = (args.input_dir or Path(recipe["default_input_dir"])).resolve()

    # Resolve case.json prioritizing explicit --input-dir contents before any old external path
    case_path = None
    if recipe.get("case_rel") and (in_dir / recipe["case_rel"]).is_file():
        case_path = (in_dir / recipe["case_rel"]).resolve()
    elif (in_dir / "case.json").is_file():
        case_path = (in_dir / "case.json").resolve()
    elif args.input_dir is None and recipe.get("case_path") and Path(recipe["case_path"]).is_file():
        case_path = Path(recipe["case_path"]).resolve()

    if not args.execute:
        print(json.dumps({"ok": True, "mode": "dry_run", "out_dir": str(out_dir), "input_dir": str(in_dir), "manifest_files": len(manifest.get("files") or {})}, ensure_ascii=False))
        return 0

    # 1. Verify published_manifest.json and result.json["artifacts"] on disk
    disk_mismatches: List[str] = []
    for rel, expected_h in sorted((manifest.get("files") or {}).items()):
        fp = (out_dir / rel).resolve()
        if not (fp.is_relative_to(out_dir) and fp.is_file()) or _sha256(fp) != expected_h:
            disk_mismatches.append(f"manifest:{rel}")
    res_path = out_dir / "result.json"
    if not res_path.is_file():
        disk_mismatches.append("missing:result.json")
    else:
        res_obj = json.loads(res_path.read_text(encoding="utf-8"))
        arts = res_obj.get("artifacts")
        if isinstance(arts, list):
            for item in arts:
                rel_a = item.get("path") if isinstance(item, dict) else (item if isinstance(item, str) else None)
                if rel_a:
                    norm_a = str(rel_a).strip().replace("\\\\", "/")
                    for pref in ("/app/output/", "app/output/", "./output/", "output/", "./"):
                        if norm_a.startswith(pref):
                            norm_a = norm_a[len(pref):]
                    ap_f = (out_dir / norm_a).resolve()
                    if not (ap_f.is_relative_to(out_dir) and ap_f.is_file()):
                        disk_mismatches.append(f"result_artifact_missing:{rel_a}")
                    elif isinstance(item, dict):
                        if norm_a == "result.json" and (item.get("sha256") is not None or item.get("size_bytes") is not None):
                            disk_mismatches.append("result_artifact_self_hash_or_size:result.json")
                        else:
                            if item.get("sha256") is not None and _sha256(ap_f) != str(item["sha256"]):
                                disk_mismatches.append(f"result_artifact_sha:{rel_a}")
                            if item.get("size_bytes") is not None and (isinstance(item["size_bytes"], bool) or item["size_bytes"] != ap_f.stat().st_size):
                                disk_mismatches.append(f"result_artifact_size:{rel_a}")

    # 2. Verify original input & rule_sources SHA-256 against target --input-dir before replay
    src_cfg = orig_plan.get("sources") or {}
    for tag, orig_h in sorted((orig_state.get("inputs") or {}).items()):
        rel_f = (src_cfg.get(tag) or {}).get("file")
        if rel_f:
            fp = (in_dir / str(rel_f)).resolve()
            if not (fp.is_relative_to(in_dir) and fp.is_file()) or _sha256(fp) != orig_h:
                disk_mismatches.append(f"input_changed:{rel_f}")
    for r_rel, orig_rh in sorted((orig_state.get("rule_sources") or {}).items()):
        fp = (in_dir / str(r_rel)).resolve()
        if not (fp.is_relative_to(in_dir) and fp.is_file()) or _sha256(fp) != orig_rh:
            disk_mismatches.append(f"rule_source_changed:{r_rel}")

    if disk_mismatches:
        print(json.dumps({"ok": False, "passed": False, "mismatches": len(disk_mismatches), "details": disk_mismatches}, ensure_ascii=False))
        return 1

    # 3. Independent end-to-end replay into a fresh temp work/output directory using bundled code/
    tmp_ctx = None
    if args.work_dir is not None:
        base_tmp = args.work_dir.resolve()
        base_tmp.mkdir(parents=True, exist_ok=True)
    else:
        tmp_ctx = tempfile.TemporaryDirectory(prefix="sdc_replay_")
        base_tmp = Path(tmp_ctx.name)

    try:
        replay_work = base_tmp / "replay_run"
        replay_out = base_tmp / "replay_out"
        py_cmd = [sys.executable, "-B"]
        if sys.flags.no_site:
            py_cmd.append("-S")
        cmd = [
            *py_cmd,
            str(out_dir / "code" / "pipeline.py"),
            "run",
            "--input-dir", str(in_dir),
            "--plan", str(out_dir / "plan.json"),
            "--work", str(replay_work),
            "--out", str(replay_out),
        ]
        if case_path is not None:
            cmd.extend(["--case", str(case_path)])
        if recipe.get("extra_fields") is not None:
            ef_p = base_tmp / "replay_extra_fields.json"
            ef_p.write_text(json.dumps(recipe["extra_fields"], ensure_ascii=False, indent=2) + "\\n", encoding="utf-8")
            cmd.extend(["--extra-fields", str(ef_p)])
        if recipe.get("binding") is not None:
            bd_p = base_tmp / "replay_binding.json"
            bd_p.write_text(json.dumps(recipe["binding"], ensure_ascii=False, indent=2) + "\\n", encoding="utf-8")
            cmd.extend(["--binding", str(bd_p)])

        proc = subprocess.run(cmd, capture_output=True, text=True)
        if proc.returncode != 0:
            print(json.dumps({"ok": False, "passed": False, "error": "replay_pipeline_failed", "stderr": proc.stderr.strip()[:500]}, ensure_ascii=False))
            return 1

        replay_digest = json.loads(proc.stdout)
        if not replay_digest.get("delivery_ready") or not replay_digest.get("published"):
            print(json.dumps({
                "ok": False,
                "passed": False,
                "error": "replay_not_delivery_ready",
                "unresolved_fields": replay_digest.get("unresolved_fields", []),
                "pending_expected_files": replay_digest.get("pending_expected_files", []),
                "contract_errors": replay_digest.get("contract_errors", []),
            }, ensure_ascii=False))
            return 1

        v_cmd = [*py_cmd, str(out_dir / "code" / "verify.py"), str(replay_work), "--inputs", str(in_dir)]
        v_proc = subprocess.run(v_cmd, capture_output=True, text=True)
        if v_proc.returncode != 0:
            print(json.dumps({"ok": False, "passed": False, "error": "replay_verify_failed", "stderr": v_proc.stderr.strip()[:500]}, ensure_ascii=False))
            return 1

        if recipe.get("case_sha256") and case_path is not None and case_path.is_file() and _sha256(case_path) != str(recipe["case_sha256"]):
            print(json.dumps({"ok": False, "passed": False, "mismatches": 1, "details": [f"case_changed:{case_path.name}"]}, ensure_ascii=False))
            return 1

        compare_files = sorted(
            [
                rel for rel in (manifest.get("files") or {})
                if not rel.startswith("code/") and rel not in ("state.json", "checks.json", "publish_recipe.json")
            ]
            + ["result.json"]
        )
        mismatches: List[str] = []
        for rel in compare_files:
            p1 = out_dir / rel
            p2 = replay_out / rel
            if not p1.is_file() or not p2.is_file():
                mismatches.append(rel)
            elif rel.lower().endswith((".png", ".svg", ".pdf")):
                if p1.stat().st_size < 64 or p2.stat().st_size < 64:
                    mismatches.append(rel)
            elif _sha256(p1) != _sha256(p2):
                mismatches.append(rel)

        chk = json.loads(v_proc.stdout)
        res_out = json.loads((replay_out / "result.json").read_text(encoding="utf-8"))
        summary = {
            "ok": len(mismatches) == 0 and bool(chk.get("all_pass")),
            "passed": len(mismatches) == 0 and bool(chk.get("all_pass")),
            "mismatches": len(mismatches),
            "mismatched_files": mismatches,
            "files_compared": len(compare_files),
            "checks": f"{chk.get('checks_passed')}/{chk.get('checks_total')}",
            "status": res_out.get("status"),
        }
        print(json.dumps(summary, ensure_ascii=False))
        return 0 if summary["passed"] else 1
    finally:
        if tmp_ctx is not None:
            tmp_ctx.cleanup()


if __name__ == "__main__":
    raise SystemExit(main())
'''


def _stage_run_artifacts(
    run_dir: Path,
    stage_dir: Path,
    *,
    recipe_doc: Optional[Dict[str, Any]] = None,
) -> Tuple[List[Dict[str, Any]], Dict[str, str], List[str]]:
    """Copy verified run outputs (plus any generated report/extra_files and replay script) into a clean staging directory."""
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
        (run_dir / "report" / "field_catalog.csv", "field_catalog.csv"),
        (run_dir / "report" / "schema.sql", "schema.sql"),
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
            if rel != "state.json":
                top_artifacts.append({"path": rel, "size_bytes": dst.stat().st_size, "sha256": h})

    # Stage rendered visual QC charts verified by report metadata
    qrep_meta = read_json(run_dir / "report" / "quality_report.json")
    for vc_rel in qrep_meta.get("visual_charts") or []:
        rel_c = str(vc_rel).strip()
        if not rel_c:
            continue
        cp_src = (run_dir / "report" / rel_c).resolve()
        require(cp_src.is_relative_to((run_dir / "report").resolve()) and cp_src.is_file(), f"Missing declared visual chart: {rel_c}")
        dst_c = (stage_dir / rel_c).resolve()
        require(dst_c.is_relative_to(stage_dir.resolve()), f"Unsafe staged visual chart path: {rel_c}")
        dst_c.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(cp_src, dst_c)
        hc = digest_file(dst_c)
        full_hashes[rel_c] = hc
        top_artifacts.append({"path": rel_c, "size_bytes": dst_c.stat().st_size, "sha256": hc})

    # Stage ONLY declared extra report files verified by report metadata (never stray files)
    extra_files_published: List[str] = []
    extra_src_root = run_dir / "report" / "extra_files"
    for item in qrep_meta.get("extra_files") or []:
        rel = str(item.get("path") or "").strip()
        if not rel:
            continue
        ep = (extra_src_root / rel).resolve()
        require(ep.is_relative_to(extra_src_root.resolve()) and ep.is_file(), f"Missing declared extra file: {rel}")
        dst = (stage_dir / rel).resolve()
        require(dst.is_relative_to(stage_dir.resolve()), f"Unsafe staged extra file path: {rel}")
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(ep, dst)
        h = digest_file(dst)
        full_hashes[rel] = h
        extra_files_published.append(rel)
        top_artifacts.append({"path": rel, "size_bytes": dst.stat().st_size, "sha256": h})

    replay_bytes = _published_replay_md(cleaned_fn).encode("utf-8")
    (stage_dir / "replay.md").write_bytes(replay_bytes)
    h_rep = hashlib.sha256(replay_bytes).hexdigest()
    full_hashes["replay.md"] = h_rep
    top_artifacts.append({"path": "replay.md", "size_bytes": len(replay_bytes), "sha256": h_rep})

    if recipe_doc is not None:
        rep_py_bytes = _reproduce_script_source().encode("utf-8")
        (stage_dir / "reproduce_cleaning.py").write_bytes(rep_py_bytes)
        h_rpy = hashlib.sha256(rep_py_bytes).hexdigest()
        full_hashes["reproduce_cleaning.py"] = h_rpy
        top_artifacts.append({"path": "reproduce_cleaning.py", "size_bytes": len(rep_py_bytes), "sha256": h_rpy})

        write_json(stage_dir / "publish_recipe.json", recipe_doc)
        full_hashes["publish_recipe.json"] = digest_file(stage_dir / "publish_recipe.json")

    code_src = run_dir / "code"
    for cp in sorted(code_src.rglob("*")):
        if cp.is_file():
            rel = "code/" + cp.relative_to(code_src).as_posix()
            dst = stage_dir / rel
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(cp, dst)
            full_hashes[rel] = digest_file(dst)
    top_artifacts.sort(key=lambda x: x["path"])
    return top_artifacts, full_hashes, sorted(extra_files_published)


def _commit_staged(
    stage_dir: Path,
    out_dir: Path,
    *,
    current_extra_files: Optional[List[str]] = None,
    current_managed_files: Optional[Set[str]] = None,
) -> None:
    """Copy validated staged files into out_dir and unlink stale unmodified managed files from prior publishes."""
    out_dir.mkdir(parents=True, exist_ok=True)
    prior_man_p = out_dir / "published_manifest.json"
    if prior_man_p.is_file() and (current_managed_files is not None or current_extra_files is not None):
        try:
            prior_man = read_json(prior_man_p)
            prior_files: Dict[str, str] = dict(prior_man.get("files") or {})
            keep_set = set(current_managed_files) if current_managed_files is not None else set(prior_files.keys())
            if current_extra_files is not None:
                for old_extra in prior_man.get("extra_files") or []:
                    if str(old_extra) not in set(current_extra_files):
                        keep_set.discard(str(old_extra))
            for old_rel, old_sha in prior_files.items():
                if old_rel in keep_set:
                    continue
                old_fp = (out_dir / str(old_rel)).resolve()
                if old_fp.is_relative_to(out_dir.resolve()) and old_fp.is_file():
                    # Only unlink stale managed files that were NOT manually modified since prior publish
                    if digest_file(old_fp) == str(old_sha):
                        old_fp.unlink()
                        parent = old_fp.parent
                        while parent != out_dir.resolve() and parent.is_dir():
                            try:
                                parent.rmdir()
                            except OSError:
                                break
                            parent = parent.parent
        except Exception:
            pass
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


def _validate_artifacts_entries(
    expected: Dict[str, Any],
    base_dir: Path,
    change_events: int,
    *,
    fallback_dir: Optional[Path] = None,
) -> List[str]:
    """Validate every entry in result.json['artifacts'] (existence, non-empty, SHA-256, size_bytes, no self-hash on result.json)."""
    errs: List[str] = []
    arts = expected.get("artifacts")
    if isinstance(arts, list):
        art_items = arts
    elif isinstance(arts, dict):
        art_items = [arts] if "path" in arts else list(arts.values())
    else:
        return errs
    for item in art_items:
        raw_rel = item.get("path") if isinstance(item, dict) else (item if isinstance(item, str) else None)
        if raw_rel is None:
            continue
        try:
            rel = _norm_rel_file(str(raw_rel))
            if rel == "result.json":
                if isinstance(item, dict):
                    if item.get("sha256") is not None:
                        errs.append("Artifact entry for 'result.json' cannot declare a self-referential 'sha256'.")
                    if item.get("size_bytes") is not None:
                        errs.append("Artifact entry for 'result.json' cannot declare a self-referential 'size_bytes'.")
            else:
                _check_artifact_file(base_dir, rel, change_events, fallback_dir=fallback_dir)
                fp = (base_dir / rel).resolve()
                if not (fp.is_relative_to(base_dir.resolve()) and fp.is_file()) and fallback_dir is not None:
                    fp = (fallback_dir / rel).resolve()
                if isinstance(item, dict):
                    if item.get("sha256") is not None and digest_file(fp) != str(item["sha256"]):
                        errs.append(f"Artifact SHA-256 mismatch in result.json: {rel}")
                    if item.get("size_bytes") is not None:
                        actual_sz = fp.stat().st_size
                        if isinstance(item["size_bytes"], bool) or item["size_bytes"] != actual_sz:
                            errs.append(f"Artifact size_bytes mismatch in result.json for {rel}: got {item['size_bytes']!r}, actual {actual_sz}.")
        except ValueError as exc:
            errs.append(str(exc))
    return errs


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
    extra_files_published: List[str] = []
    try:
        if build:
            out_dir.parent.mkdir(parents=True, exist_ok=True)
            stage_dir = out_dir.parent / f".stage_{out_dir.name}_{os.getpid()}"
            if stage_dir.exists():
                shutil.rmtree(stage_dir)
            artifacts_manifest, full_hashes, extra_files_published = _stage_run_artifacts(run_dir, stage_dir)
            raw_c = case_obj.get("output_contract")
            if isinstance(raw_c, dict) and isinstance(raw_c.get("result.json"), dict):
                raw_c = raw_c["result.json"]
            _materialize_contract_artifact_aliases(raw_c, stage_dir, idx, qrep, artifacts_manifest, full_hashes)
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
                if not rel.startswith("code/") and rel not in ("result.json", "published_manifest.json", "publish_recipe.json", "state.json")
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
            "plan": read_json(run_dir / "plan.json"),
            "units": read_json(run_dir / "clean" / "unit_mapping.json"),
            "duplicates": read_json(run_dir / "clean" / "duplicate_groups.json"),
            "mirrors": read_json(run_dir / "clean" / "mirrors.json"),
            "sources": read_json(run_dir / "ingest" / "catalog.json"),
            "state": read_json(run_dir / "state.json"),
            "checks": read_json(run_dir / "checks.json"),
            "change_log": change_log_events,
            "artifacts": artifacts_manifest,
            "full_hashes": full_hashes,
        }
        expected = bind_template(bind_spec["template"], ctx)
        require(isinstance(expected, dict), "Bound result.json root must be a JSON object.")

        contract = case_obj.get("output_contract")
        if isinstance(contract, dict) and isinstance(contract.get("result.json"), dict):
            contract = contract["result.json"]
        if isinstance(contract, list):
            rk_l, pr_l, _ = _contract_declared_keys(contract)
            contract = {"required": rk_l, "properties": pr_l}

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
            require(
                req_out_fn == qsum["cleaned_filename"] or (Path(req_out_fn).name == qsum["cleaned_filename"] and req_out_fn in full_hashes),
                f"Contract output_filename {req_out_fn!r} != cleaned_filename {qsum['cleaned_filename']!r}.",
            )

        extra_dir = out_dir if build else None
        unsupported_kw: Set[str] = set()
        if isinstance(contract, dict):
            validate_schema(expected, contract, "", unsupported=unsupported_kw)
            require(
                not unsupported_kw,
                f"Contract uses unsupported JSON Schema keyword(s) that cannot be verified automatically: {sorted(unsupported_kw)}",
            )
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

        art_errs = _validate_artifacts_entries(expected, check_dir, len(change_log_events), fallback_dir=extra_dir)
        require(not art_errs, "; ".join(art_errs))

        expected_bytes = (json.dumps(expected, ensure_ascii=False, allow_nan=False, indent=2) + "\n").encode("utf-8")

        if build and stage_dir is not None:
            write_json(
                stage_dir / "published_manifest.json",
                {"case_id": case_obj["case_id"], "extra_files": extra_files_published, "files": full_hashes},
            )
            (stage_dir / "result.json").write_bytes(expected_bytes)
            _commit_staged(stage_dir, out_dir, current_extra_files=extra_files_published)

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


def _project_object_from_pool(pool: Dict[str, Any], prop_spec: Any, default_keys: Optional[List[str]] = None) -> Dict[str, Any]:
    """Project only verified provenance keys matching schema `properties` (never fabricating unknown keys)."""
    if isinstance(prop_spec, dict) and isinstance(prop_spec.get("properties"), dict) and prop_spec["properties"]:
        out: Dict[str, Any] = {}
        for sub_k, sub_s in prop_spec["properties"].items():
            if sub_k in pool and pool[sub_k] is not None:
                val = pool[sub_k]
                if isinstance(val, dict) and isinstance(sub_s, dict) and isinstance(sub_s.get("properties"), dict):
                    val = _project_object_from_pool(val, sub_s)
                out[sub_k] = val
        return out
    if default_keys is not None:
        return {k: pool[k] for k in default_keys if k in pool}
    return dict(pool)


def _project_array_from_pool(items: List[Any], prop_spec: Any) -> List[Any]:
    """Project array item objects to schema `items.properties` when declared (never fabricating unknown keys)."""
    items_spec = prop_spec.get("items") if isinstance(prop_spec, dict) and isinstance(prop_spec.get("items"), dict) else {}
    if isinstance(items_spec.get("properties"), dict) and items_spec["properties"]:
        return [
            _project_object_from_pool(it, items_spec) if isinstance(it, dict) else it
            for it in items
        ]
    return list(items)


def _find_missing_required_fields(val: Any, spec: Any, path: str = "") -> List[str]:
    """Collect exact missing required key paths without fabricating placeholder values."""
    missing: List[str] = []
    if isinstance(spec, list):
        spec = {"required": [str(x) for x in spec]}
    if not isinstance(spec, dict) or not isinstance(val, dict):
        return missing
    req_keys, props, _ = _contract_declared_keys(spec)
    for rk in req_keys:
        full_p = f"{path}.{rk}" if path else rk
        if rk not in val:
            missing.append(full_p)
        elif rk in props and isinstance(props[rk], dict) and isinstance(val[rk], dict):
            missing.extend(_find_missing_required_fields(val[rk], props[rk], full_p))
    return missing


def _build_provenance_ctx(
    run_dir: Path,
    case_obj: Dict[str, Any],
    artifacts_manifest: List[Dict[str, Any]],
    full_hashes: Optional[Dict[str, str]] = None,
) -> Tuple[Dict[str, Any], List[Dict[str, Any]]]:
    idx = read_json(run_dir / "index.json")
    qsum = read_json(run_dir / "clean" / "quality_summary.json")
    qrep = read_json(run_dir / "report" / "quality_report.json")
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
        "plan": read_json(run_dir / "plan.json"),
        "units": read_json(run_dir / "clean" / "unit_mapping.json"),
        "duplicates": read_json(run_dir / "clean" / "duplicate_groups.json"),
        "mirrors": read_json(run_dir / "clean" / "mirrors.json"),
        "sources": read_json(run_dir / "ingest" / "catalog.json"),
        "state": read_json(run_dir / "state.json"),
        "checks": read_json(run_dir / "checks.json"),
        "change_log": change_log_events,
        "artifacts": artifacts_manifest,
        "full_hashes": dict(full_hashes or {}),
    }
    return ctx, change_log_events


def _resolve_auto_key(key: str, prop_spec: Any, ctx: Dict[str, Any]) -> Tuple[bool, Any]:
    """Resolve one contract field strictly from verified disk provenance (returns (found, value))."""
    prop_spec = prop_spec if isinstance(prop_spec, dict) else {}
    typ = prop_spec.get("type")
    qrep = ctx["report"]
    idx = ctx["index"]
    rr = qrep["row_reconciliation"]
    chk_imp = ((ctx["checks"].get("checks") or {}).get("change_log_and_zero_imputation") or {})
    row_pool = {
        **rr,
        "raw_rows": rr["raw_data_rows"],
        "unauthorized_imputations": chk_imp.get("unauthorized_imputations", 0),
        "unlogged_diffs": chk_imp.get("unlogged_diffs", 0),
        "broken_chains": chk_imp.get("broken_chains", 0),
    }

    stack_tags = list((ctx.get("plan") or {}).get("stack") or [])
    prim_enc = None
    if stack_tags:
        prim_src = (ctx["sources"] or {}).get(stack_tags[0]) or {}
        if isinstance(prim_src.get("encoding_audit"), dict):
            prim_enc = {**prim_src["encoding_audit"], "detected_encoding": prim_src["encoding_audit"].get("encoding")}

    deliverables_pool = {
        "cleaned_csv": idx["cleaned_filename"],
        "cleaned_table": idx["cleaned_filename"],
        "quality_report": "quality_report.md",
        "quality_report_md": "quality_report.md",
        "quality_report_json": "quality_report.json",
        "field_catalog": "field_catalog.csv",
        "field_catalog_csv": "field_catalog.csv",
        "schema_sql": "schema.sql",
        "sql_schema": "schema.sql",
        "conflicts_csv": "conflicts.csv",
        "quarantine_csv": "quarantine.csv",
        "row_decisions_csv": "row_decisions.csv",
        "change_log_jsonl": "change_log.jsonl",
        "result_json": "result.json",
        "visual_charts": qrep.get("visual_charts", []),
    }

    if key == "case_id":
        return True, ctx["case"].get("case_id") or idx["case_id"]
    if key == "status":
        return True, idx["status"]

    decl_rel = _declared_artifact_path(key, prop_spec)
    if decl_rel and decl_rel in (ctx.get("full_hashes") or {}):
        return True, decl_rel

    if key == "cleaned_filename":
        return True, idx["cleaned_filename"]
    if key in ("cleaned_table", "cleaned_csv"):
        if typ in ("string", "file", "table", "path"):
            return True, idx["cleaned_filename"]
        return True, _project_object_from_pool(qrep["cleaned_table"], prop_spec)
    if key == "quality_report":
        if typ in (None, "string", "file", "path"):
            return True, "quality_report.md"
        return True, _project_object_from_pool(qrep, prop_spec)
    if key == "summary":
        if typ == "string":
            return True, f"Cleaned {rr['cleaned_rows']}/{rr['raw_data_rows']} rows into {idx['cleaned_filename']} (status={idx['status']})."
        summary_pool = {
            "case_id": idx["case_id"],
            "status": idx["status"],
            "cleaned_filename": idx["cleaned_filename"],
            "row_reconciliation": rr,
            "raw_data_rows": rr["raw_data_rows"],
            "cleaned_rows": rr["cleaned_rows"],
            "unit_conversions_total": int((ctx.get("units") or {}).get("conversions_count", 0)),
        }
        return True, _project_object_from_pool(summary_pool, prop_spec)
    if key == "verification":
        if typ in ("string", "file", "path"):
            return True, "checks.json"
        return True, _project_object_from_pool(ctx["checks"], prop_spec)
    if key == "rules":
        if typ in ("string", "file", "path"):
            return True, "plan.json"
        return True, _project_object_from_pool(ctx["plan"], prop_spec)
    if key == "unresolved":
        return True, qrep["cannot_determine"]
    if key in ("row_reconciliation", "reconciliation", "cleaning_counts", "cleaning_audit_summary"):
        return True, _project_object_from_pool(row_pool, prop_spec, default_keys=list(rr.keys()))
    if key == "artifacts":
        items_spec = prop_spec.get("items") if isinstance(prop_spec.get("items"), dict) else {}
        if items_spec.get("type") == "string":
            return True, [a["path"] for a in ctx["artifacts"]]
        return True, _project_array_from_pool(ctx["artifacts"], prop_spec)
    if key in ("change_records", "change_log"):
        if typ in ("string", "file", "path"):
            return True, "change_log.jsonl"
        return True, _project_array_from_pool(ctx["change_log"], prop_spec)
    if key in ("unit_conversions", "units"):
        if typ == "array":
            return True, _project_array_from_pool(ctx["units"].get("conversions", []), prop_spec)
        return True, _project_object_from_pool(qrep["unit_conversions"], prop_spec)
    if key == "deduplication":
        return True, _project_object_from_pool(qrep["deduplication"], prop_spec)
    if key == "duplicate_groups":
        return True, _project_array_from_pool(ctx["duplicates"].get("groups", []), prop_spec)
    if key == "conflict_groups":
        return True, _project_array_from_pool(ctx["duplicates"].get("conflict_groups", []), prop_spec)
    if key in ("mirrors", "mirror_audit"):
        return True, _project_array_from_pool(ctx["mirrors"], prop_spec)
    if key == "mirror_parity":
        if typ == "object" and len(ctx["mirrors"]) == 1:
            return True, _project_object_from_pool(ctx["mirrors"][0], prop_spec)
        if typ in (None, "array"):
            return True, _project_array_from_pool(ctx["mirrors"], prop_spec)
        return False, None
    if key == "encoding_audit":
        if typ == "object" or len(stack_tags) == 1:
            if prim_enc is not None:
                return True, _project_object_from_pool(prim_enc, prop_spec)
            return False, None
        return True, {t: (ctx["sources"].get(t) or {}).get("encoding_audit") for t in stack_tags}
    if key == "deliverables":
        return True, _project_object_from_pool(deliverables_pool, prop_spec, default_keys=["cleaned_csv", "quality_report"])
    if key == "manual_review_summary":
        return True, _project_object_from_pool(qrep["manual_review_summary"], prop_spec)
    if key == "column_stats":
        return True, _project_object_from_pool(qrep["column_stats"], prop_spec)
    if key == "metric_unit_stats":
        return True, _project_object_from_pool(qrep["metric_unit_stats"], prop_spec)
    if key == "outlier_sensitivity":
        return True, qrep["outlier_sensitivity"]
    if key == "keyless_dedup_sensitivity":
        return True, qrep["keyless_dedup_sensitivity"]
    if key == "missing_materials":
        return True, qrep["missing_materials"]
    if key in ("cannot_determine", "uncertainty"):
        return True, qrep["cannot_determine"]
    if key == "execution_failures":
        return True, qrep["execution_failures"]
    if key == "downstream_readiness":
        return True, _project_object_from_pool(qrep["downstream_readiness"], prop_spec)
    if key == "checks":
        return True, ctx["checks"]["checks"]
    return False, None


def publish_auto(
    case_obj: Dict[str, Any],
    run_dir: Path,
    out_dir: Path,
    *,
    inputs_root: Path,
    case_path: Optional[Path] = None,
    extra_fields: Optional[Dict[str, Any]] = None,
    binding_spec: Optional[Dict[str, Any]] = None,
    commit_if_ready: bool = True,
) -> Dict[str, Any]:
    """Zero-ceremony contract publisher: verifies 8 gates, projects contract from disk provenance, stages, and commits only if delivery_ready."""
    validate_run(run_dir, inputs_root=inputs_root)
    idx = read_json(run_dir / "index.json")
    qsum = read_json(run_dir / "clean" / "quality_summary.json")
    case_id = str(case_obj.get("case_id") or idx["case_id"])
    require(case_id == idx.get("case_id"), f"case_id mismatch: {case_id!r} vs {idx.get('case_id')!r}")

    case_rel: Optional[str] = None
    if case_path is not None:
        try:
            case_rel = case_path.resolve().relative_to(inputs_root.resolve()).as_posix()
        except ValueError:
            case_rel = None
    recipe_doc: Dict[str, Any] = {
        "schema_version": "sdc-publish-recipe/v3.1.3",
        "default_input_dir": str(inputs_root.resolve()),
        "case_rel": case_rel,
        "case_path": str(case_path.resolve()) if (case_path is not None and case_rel is None) else None,
        "case_sha256": digest_file(case_path) if (case_path is not None and case_path.is_file()) else None,
        "extra_fields": extra_fields,
        "binding": binding_spec,
    }

    stage_dir: Optional[Path] = None
    try:
        out_dir.parent.mkdir(parents=True, exist_ok=True)
        stage_dir = out_dir.parent / f".stage_{out_dir.name}_{os.getpid()}"
        if stage_dir.exists():
            shutil.rmtree(stage_dir)
        artifacts_manifest, full_hashes, extra_files_published = _stage_run_artifacts(run_dir, stage_dir, recipe_doc=recipe_doc)
        qrep_doc = read_json(run_dir / "report" / "quality_report.json")
        contract = case_obj.get("output_contract")
        if isinstance(contract, dict) and isinstance(contract.get("result.json"), dict):
            contract = contract["result.json"]
        _materialize_contract_artifact_aliases(contract, stage_dir, idx, qrep_doc, artifacts_manifest, full_hashes)
        ctx, change_log_events = _build_provenance_ctx(run_dir, {**case_obj, "case_id": case_id}, artifacts_manifest, full_hashes=full_hashes)

        if isinstance(contract, list):
            req_keys, props, allowed = _contract_declared_keys(contract)
            contract = {"required": req_keys, "properties": props}
        else:
            req_keys, props, allowed = _contract_declared_keys(contract)

        conflict_errors: List[str] = []
        has_template = isinstance(binding_spec, dict) and isinstance(binding_spec.get("template"), dict)
        if has_template:
            expected = bind_template(binding_spec["template"], ctx)
            require(isinstance(expected, dict), "Bound result.json root must be a JSON object.")
        else:
            expected = {}
            if isinstance(contract, dict) and (req_keys or props):
                target_keys = list(dict.fromkeys(["case_id", "status", *req_keys, *props.keys()]))
                for k in target_keys:
                    if allowed is not None and k not in allowed:
                        continue
                    ok_k, val_k = _resolve_auto_key(k, props.get(k), ctx)
                    if ok_k:
                        expected[k] = val_k
            else:
                for k in (
                    "case_id", "status", "cleaned_filename", "row_reconciliation",
                    "unit_conversions", "deduplication", "manual_review_summary",
                    "missing_materials", "cannot_determine", "execution_failures", "artifacts",
                ):
                    ok_k, val_k = _resolve_auto_key(k, None, ctx)
                    if ok_k:
                        expected[k] = val_k

        # Merge caller extra_fields cleanly (allowing Agent to shape custom contract fields freely while guarding case_id & honest status below)
        if extra_fields:
            require(isinstance(extra_fields, dict), "--extra-fields must contain a JSON object.")
            for k, v in extra_fields.items():
                expected[k] = v

        if _contains_unresolved_placeholder(expected):
            conflict_errors.append("Unresolved {{M:...}} placeholder found in result.json; render templates in report_options.extra_files, not --extra-fields.")

        # Enforce case_id & honest status
        if "case_id" not in expected:
            if allowed is not None and "case_id" not in allowed:
                conflict_errors.append("Contract conflict: root `case_id` is required, but additionalProperties:false schema forbids it.")
            else:
                expected = {"case_id": case_id, **expected}
        elif expected["case_id"] != case_id:
            conflict_errors.append(f"result.json case_id mismatch: {expected['case_id']!r} != {case_id!r}")

        if "status" not in expected and (allowed is None or "status" in allowed):
            expected["status"] = idx["status"]
        if idx.get("status") != "completed" and "status" in expected:
            if str(expected["status"]).strip().lower() in ("ok", "complete", "completed", "success"):
                conflict_errors.append("Partial or failed run cannot be labeled completed in result.json.")

        if allowed is not None:
            expected = {k: v for k, v in expected.items() if k in allowed}

        # Check output_filename match (allowing nested subdir alias when staged identically)
        if isinstance(contract, dict) and contract.get("output_filename"):
            req_out_fn = _norm_rel_file(str(contract["output_filename"]))
            if req_out_fn != qsum["cleaned_filename"] and not (
                Path(req_out_fn).name == qsum["cleaned_filename"] and req_out_fn in full_hashes
            ):
                conflict_errors.append(f"Contract output_filename {req_out_fn!r} != cleaned_filename {qsum['cleaned_filename']!r}.")

        # Find unbound required fields (never fabricated!) and pending expected_files
        unresolved_fields = _find_missing_required_fields(expected, contract)
        pending_expected_files: List[str] = []
        if isinstance(contract, dict):
            for exp_f in contract.get("expected_files") or []:
                rel = _norm_rel_file(exp_f)
                if rel == "result.json":
                    continue
                fp = (stage_dir / rel).resolve()
                ok_f = fp.is_relative_to(stage_dir.resolve()) and fp.is_file() and (
                    fp.stat().st_size > 0 or (rel == "change_log.jsonl" and len(change_log_events) == 0)
                )
                if not ok_f:
                    pending_expected_files.append(rel)

        # Schema & binding pointer validation
        schema_errors: List[str] = list(conflict_errors)
        unsupported_kw: Set[str] = set()
        if isinstance(contract, dict):
            try:
                validate_schema(expected, contract, "", unsupported=unsupported_kw)
            except ValueError as exc:
                schema_errors.append(str(exc))
            if unsupported_kw:
                schema_errors.append(
                    f"Unsupported JSON Schema constraint(s) require explicit verification before auto-publishing: {sorted(unsupported_kw)}"
                )

        if binding_spec is not None:
            for ptr in binding_spec.get("required") or []:
                try:
                    resolve_pointer(expected, ptr)
                except ValueError as exc:
                    schema_errors.append(str(exc))
            for ptr in binding_spec.get("artifacts") or []:
                try:
                    if isinstance(ptr, str) and not ptr.startswith("/"):
                        rel = _norm_rel_file(ptr)
                        if rel != "result.json":
                            _check_artifact_file(stage_dir, rel, len(change_log_events))
                    else:
                        val = resolve_pointer(expected, ptr)
                        for item in (val if isinstance(val, list) else [val]):
                            rel = _norm_rel_file(item["path"] if isinstance(item, dict) else str(item))
                            if rel != "result.json":
                                _check_artifact_file(stage_dir, rel, len(change_log_events))
                except ValueError as exc:
                    schema_errors.append(str(exc))

        # Uniformly verify EVERY entry in result.json["artifacts"] (string paths, path-only dicts, SHA-256, and size_bytes)
        schema_errors.extend(_validate_artifacts_entries(expected, stage_dir, len(change_log_events)))

        delivery_ready = (not unresolved_fields) and (not pending_expected_files) and (not schema_errors)
        published = False
        if delivery_ready and commit_if_ready:
            expected_bytes = (json.dumps(expected, ensure_ascii=False, allow_nan=False, indent=2) + "\n").encode("utf-8")
            write_json(
                stage_dir / "published_manifest.json",
                {"case_id": case_id, "extra_files": extra_files_published, "files": full_hashes},
            )
            (stage_dir / "result.json").write_bytes(expected_bytes)
            _commit_staged(
                stage_dir,
                out_dir,
                current_extra_files=extra_files_published,
                current_managed_files=set(full_hashes.keys()),
            )
            require((out_dir / "result.json").read_bytes() == expected_bytes, "Published result.json bytes differ after commit.")
            published = True

        unresolved_top = {u.split(".", 1)[0] for u in unresolved_fields}
        return {
            "ok": True,
            "delivery_ready": delivery_ready,
            "published": published,
            "status": expected.get("status", idx["status"]),
            "auto_resolved_fields": sorted(k for k in expected.keys() if k not in unresolved_top),
            "unresolved_fields": unresolved_fields,
            "pending_expected_files": pending_expected_files,
            "contract_errors": schema_errors,
            "extra_files_published": extra_files_published,
            "artifacts_count": len(artifacts_manifest),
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
