#!/usr/bin/env python3
"""contract_utils.py — resolve, project, and validate Harbor/case output contracts."""
from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

_META_KEYS = {
    "$schema", "$id", "$defs", "definitions", "type", "properties",
    "required", "required_fields", "fields", "schema", "description",
    "title", "additionalProperties", "artifacts",
}
_TYPES: dict[str, type | tuple[type, ...]] = {
    "object": dict,
    "array": list,
    "string": str,
    "integer": int,
    "number": (int, float),
    "boolean": bool,
    "null": type(None),
}
_FILE_TYPES = {"file", "path", "file-path", "filepath", "artifact"}
_RESERVED_TOP = {"run_status", "evidence", "uncertainty", "input"}


def read_json(path: str) -> Any:
    """JSON load tolerant of a UTF-8 BOM (files written by Windows tools)."""
    with open(path, encoding="utf-8-sig") as f:
        return json.load(f)


def filled_value(value: Any) -> bool:
    if isinstance(value, str):
        return bool(value.strip())
    if isinstance(value, (list, dict)):
        return bool(value)
    return value is not None


def normalize_spec(value: Any) -> dict[str, Any]:
    if isinstance(value, dict):
        return value
    if isinstance(value, str):
        low = value.strip().lower()
        if low in _TYPES or low in _FILE_TYPES:
            return {"type": low}
        return {"description": value}
    return {}


def contract_field_specs(case: dict | None) -> tuple[list[str], dict[str, dict]]:
    """Return (required_paths, specs_by_path) from supported output contract declarations."""
    case = case if isinstance(case, dict) else {}
    required_paths: list[str] = []
    specs: dict[str, dict] = {}

    def add_req(path: str, spec: dict | None = None) -> None:
        p = path.strip()
        if not p:
            return
        if p not in required_paths:
            required_paths.append(p)
        if spec:
            existing = specs.get(p, {})
            merged = {**existing, **spec}
            specs[p] = merged

    def add_spec(path: str, spec: dict | None) -> None:
        p = path.strip()
        if p and spec:
            specs[p] = {**specs.get(p, {}), **spec}

    def collect_list(declaration: Any, prefix: str = "") -> None:
        if isinstance(declaration, str):
            if declaration.strip():
                add_req(prefix + declaration.strip())
            return
        if isinstance(declaration, list):
            for item in declaration:
                if isinstance(item, dict):
                    if item.get("required") is False:
                        continue
                    name = item.get("name") or item.get("field") or item.get("path")
                    if isinstance(name, str) and name.strip():
                        spec = {k: v for k, v in item.items() if k not in ("name", "field", "path")}
                        add_req(prefix + name.strip(), spec)
                elif isinstance(item, str) and item.strip():
                    add_req(prefix + item.strip())

    def collect_schema(schema: Any, prefix: str = "", include_props_if_no_req: bool = True) -> None:
        if not isinstance(schema, dict):
            return
        props = schema.get("properties") if isinstance(schema.get("properties"), dict) else {}
        req_list = schema.get("required")
        if not isinstance(req_list, list):
            req_list = schema.get("required_fields") if isinstance(schema.get("required_fields"), list) else None

        if isinstance(req_list, list):
            for key in req_list:
                if isinstance(key, str) and key.strip():
                    k = key.strip()
                    child = props.get(k)
                    child_spec = normalize_spec(child) if child is not None else {}
                    add_req(f"{prefix}{k}", child_spec)
                    if isinstance(child, dict):
                        collect_schema(child, f"{prefix}{k}.", include_props_if_no_req=False)
        elif include_props_if_no_req and props:
            for key, child in props.items():
                if isinstance(key, str) and key.strip():
                    k = key.strip()
                    child_spec = normalize_spec(child) if child is not None else {}
                    if child_spec.get("required") is not False:
                        add_req(f"{prefix}{k}", child_spec)
                    if isinstance(child, dict):
                        collect_schema(child, f"{prefix}{k}.", include_props_if_no_req=True)

        # Register specs for all declared properties (including optional ones)
        for key, child in props.items():
            if isinstance(key, str) and key.strip():
                child_spec = normalize_spec(child)
                add_spec(f"{prefix}{key.strip()}", child_spec)
                if isinstance(child, dict) and not (isinstance(req_list, list) and key in req_list):
                    collect_schema(child, f"{prefix}{key.strip()}.", include_props_if_no_req=False)

    def collect_declared_map(declaration: Any, prefix: str = "") -> None:
        if isinstance(declaration, dict):
            for key, spec in declaration.items():
                if not isinstance(key, str) or not key.strip():
                    continue
                k = key.strip()
                nspec = normalize_spec(spec)
                if not (isinstance(spec, dict) and spec.get("required") is False):
                    add_req(f"{prefix}{k}", nspec)
                else:
                    add_spec(f"{prefix}{k}", nspec)
                if isinstance(spec, dict) and ("properties" in spec or "required" in spec):
                    collect_schema(spec, f"{prefix}{k}.", include_props_if_no_req=False)
        else:
            collect_list(declaration, prefix=prefix)

    contract = case.get("output_contract")
    if isinstance(contract, dict):
        # Plain key->type/description map (excluding schema meta keys)
        plain_entries = {k: v for k, v in contract.items() if k not in _META_KEYS}
        if plain_entries:
            collect_declared_map(plain_entries)

        schema = contract.get("schema") if isinstance(contract.get("schema"), dict) else contract
        collect_schema(schema, "", include_props_if_no_req=True)
        if "fields" in contract:
            collect_declared_map(contract.get("fields"))
    elif contract is not None:
        collect_list(contract)

    for key in ("output_fields", "required_fields", "expected_fields"):
        val = case.get(key)
        if val is not None:
            collect_declared_map(val)

    return required_paths, specs


def _is_file_spec(spec: dict) -> bool:
    for key in ("type", "format"):
        v = spec.get(key)
        if isinstance(v, str) and v.strip().lower() in _FILE_TYPES:
            return True
    return False


def _matches_type(value: Any, type_name: str) -> bool:
    tn = type_name.strip().lower()
    if tn in _FILE_TYPES:
        return isinstance(value, str)
    if tn in ("integer", "number") and isinstance(value, bool):
        return False
    expected = _TYPES.get(tn)
    if expected is None:
        return True
    return isinstance(value, expected)


def _artifact_exists(value: str, out_dir: str) -> bool:
    try:
        root = Path(out_dir).resolve()
        candidate = Path(value)
        if candidate.is_absolute():
            resolved = candidate.resolve()
        else:
            resolved = (root / candidate).resolve()
        return resolved.is_file() and (resolved == root or resolved.is_relative_to(root))
    except (OSError, ValueError, RuntimeError):
        return False


def validate_schema_value(
    value: Any,
    spec: Any,
    path: str,
    out_dir: str | None = None,
    required: bool = True,
) -> list[str]:
    """Validate value against JSON-Schema-like constraints."""
    spec = normalize_spec(spec)
    errors: list[str] = []

    raw_type = spec.get("type")
    types = [raw_type] if isinstance(raw_type, str) else (list(raw_type) if isinstance(raw_type, list) else [])
    types_l = [t.strip().lower() for t in types if isinstance(t, str)]
    enum_vals = spec.get("enum") if isinstance(spec.get("enum"), list) else None
    nullable = spec.get("nullable") is True or "null" in types_l or (enum_vals is not None and None in enum_vals)

    if value is None:
        if required and not nullable:
            errors.append(f"{path}: null value for non-nullable field")
        return errors

    if types_l and not any(_matches_type(value, t) for t in types_l):
        errors.append(f"{path}: expected type {' or '.join(types_l)}, got {type(value).__name__}")
        return errors

    if enum_vals is not None and value not in enum_vals:
        errors.append(f"{path}: value {value!r} not in allowed enum {enum_vals}")

    if "const" in spec and value != spec["const"]:
        errors.append(f"{path}: value differs from required const {spec['const']!r}")

    if _is_file_spec(spec) and out_dir:
        if not isinstance(value, str) or not value.strip() or not _artifact_exists(value, out_dir):
            errors.append(f"{path}: expected existing file under output directory ({value!r})")

    if isinstance(value, str):
        min_len = spec.get("minLength")
        max_len = spec.get("maxLength")
        if isinstance(min_len, int) and len(value) < min_len:
            errors.append(f"{path}: string length {len(value)} < minLength={min_len}")
        if isinstance(max_len, int) and len(value) > max_len:
            errors.append(f"{path}: string length {len(value)} > maxLength={max_len}")
    elif isinstance(value, list):
        min_items = spec.get("minItems")
        max_items = spec.get("maxItems")
        if isinstance(min_items, int) and len(value) < min_items:
            errors.append(f"{path}: array length {len(value)} < minItems={min_items}")
        if isinstance(max_items, int) and len(value) > max_items:
            errors.append(f"{path}: array length {len(value)} > maxItems={max_items}")
        if isinstance(spec.get("items"), dict):
            for idx, item in enumerate(value):
                errors.extend(validate_schema_value(item, spec["items"], f"{path}[{idx}]", out_dir=out_dir, required=False))
    elif isinstance(value, dict):
        min_props = spec.get("minProperties")
        if isinstance(min_props, int) and len(value) < min_props:
            errors.append(f"{path}: object has {len(value)} properties < minProperties={min_props}")
        sub_req = spec.get("required") if isinstance(spec.get("required"), list) else []
        sub_props = spec.get("properties") if isinstance(spec.get("properties"), dict) else {}
        for key in sub_req:
            if isinstance(key, str) and key not in value:
                errors.append(f"{path}.{key}: missing required property")
        for key, sub_spec in sub_props.items():
            if key in value:
                errors.extend(
                    validate_schema_value(
                        value[key],
                        sub_spec,
                        f"{path}.{key}",
                        out_dir=out_dir,
                        required=(key in sub_req),
                    )
                )
    return errors


def _card_as_dict(card_val: Any) -> dict[str, Any]:
    if isinstance(card_val, dict):
        return card_val
    out: dict[str, Any] = {}
    if isinstance(card_val, list):
        for item in card_val:
            if isinstance(item, dict) and item.get("field"):
                out[item["field"]] = {
                    "value": item.get("value"),
                    "source": item.get("source"),
                    "evidence": item.get("evidence", []),
                    "note": item.get("note"),
                    "status": item.get("status"),
                }
    return out


def auto_project_field(path: str, result: dict, spec: dict | None = None) -> tuple[bool, Any]:
    """Auto-synthesize standard Harbor fields from computed result structures."""
    spec = normalize_spec(spec)
    res_block = result.get("result") if isinstance(result.get("result"), dict) else {}
    run_status = result.get("run_status") if isinstance(result.get("run_status"), dict) else {}
    inp = result.get("input") if isinstance(result.get("input"), dict) else {}

    leaf = path.split(".")[-1]
    if path == "status":
        return True, run_status.get("status")
    if path == "status_reason":
        return True, run_status.get("reason")
    if path == "changes":
        return True, result.get("change_log", [])
    if path == "sources":
        src = inp.get("source_pdf")
        if src:
            return True, [{
                "source_id": os.path.basename(str(src)),
                "path": src,
                "pages": inp.get("pages", 0),
                "heading_method": inp.get("heading_method"),
            }]
        return True, []
    if path in ("paper_title", "title"):
        t = result.get("paper_title") or inp.get("paper_title")
        if isinstance(t, str) and t.strip():
            return True, t.strip()
        return False, None
    if path in ("paper_card", "result.paper_card"):
        card = res_block.get("paper_card")
        if spec.get("type") == "object":
            return True, _card_as_dict(card)
        if card is not None:
            return True, card
    if leaf in ("sections", "knowledge_points", "answers", "findings") and leaf in res_block:
        return True, res_block[leaf]
    if leaf == "qa" and "answers" in res_block:
        return True, res_block["answers"]
    if leaf == "key_findings" and "findings" in res_block:
        return True, res_block["findings"]
    if path in ("summary", "result.summary"):
        card_map = _card_as_dict(res_block.get("paper_card"))
        parts = []
        for k in ("research_question", "main_findings", "conclusion"):
            v = (card_map.get(k) or {}).get("value")
            if isinstance(v, str) and v.strip():
                parts.append(v.strip())
        if parts:
            return True, " ".join(parts)
        return False, None
    if path in ("notes_md", "report_md"):
        return True, "notes.md"
    if path == "artifacts":
        return True, {"result_json": "result.json", "notes_md": "notes.md", "validation_json": "validation.json"}
    return False, None


def _merge_supplied(target: dict, supplied: dict, prefix: str, allowed_override_paths: set[str]) -> None:
    """Recursively merge case_outputs (supporting both nested dicts and dotted keys)."""
    for raw_key, val in supplied.items():
        if not isinstance(raw_key, str) or not raw_key.strip():
            continue
        if "." in raw_key:
            parts = raw_key.split(".")
            if parts[0] in _RESERVED_TOP:
                continue
            cur = target
            for part in parts[:-1]:
                if part not in cur or not isinstance(cur[part], dict):
                    cur[part] = {}
                cur = cur[part]
            full_path = f"{prefix}.{raw_key}" if prefix else raw_key
            leaf = parts[-1]
            if leaf not in cur or full_path in allowed_override_paths:
                cur[leaf] = val
            continue

        full_path = f"{prefix}.{raw_key}" if prefix else raw_key
        if not prefix and raw_key in _RESERVED_TOP:
            continue
        if isinstance(val, dict) and isinstance(target.get(raw_key), dict):
            _merge_supplied(target[raw_key], val, full_path, allowed_override_paths)
        elif raw_key not in target or full_path in allowed_override_paths or not prefix:
            # Top-level custom fields or declared contract overrides can be set cleanly
            if prefix == "" and raw_key == "result" and isinstance(val, dict) and isinstance(target.get("result"), dict):
                _merge_supplied(target["result"], val, "result", allowed_override_paths)
            elif prefix == "" and raw_key in ("case_id", "change_log"):
                if raw_key not in target:
                    target[raw_key] = val
            elif raw_key not in target or full_path in allowed_override_paths:
                target[raw_key] = val


def _get_nested(obj: dict, keys: list[str]) -> tuple[bool, Any]:
    cur: Any = obj
    for k in keys:
        if not isinstance(cur, dict) or k not in cur:
            return False, None
        cur = cur[k]
    return True, cur


def _set_nested(obj: dict, keys: list[str], value: Any) -> bool:
    cur: Any = obj
    for k in keys[:-1]:
        if k not in cur:
            cur[k] = {}
        if not isinstance(cur[k], dict):
            return False
        cur = cur[k]
    cur[keys[-1]] = value
    return True


def apply_case_outputs(
    result: dict,
    supplied: dict,
    required: list[str],
    reasons: dict,
    specs: dict[str, dict] | None = None,
    out_dir: str | None = None,
) -> tuple[list[str], list[str]]:
    """Apply case_outputs, auto-project standard Harbor fields, and validate contract schema."""
    specs = specs or {}
    supplied = supplied if isinstance(supplied, dict) else {}
    reasons = reasons if isinstance(reasons, dict) else {}

    allowed_override_paths = set(required) | set(specs.keys())
    _merge_supplied(result, supplied, "", allowed_override_paths)

    missing: list[str] = []
    schema_errors: list[str] = []
    for path in sorted(required, key=lambda p: p.count(".")):
        keys = path.split(".")
        exists, val = _get_nested(result, keys)
        spec = specs.get(path, {})

        # If computed paper_card is a list but contract requires object, convert unless supplied
        if exists and path in ("paper_card", "result.paper_card") and normalize_spec(spec).get("type") == "object" and isinstance(val, list):
            val = _card_as_dict(val)
            _set_nested(result, keys, val)

        if not exists or not filled_value(val):
            proj_ok, proj_val = auto_project_field(path, result, spec)
            if proj_ok and (not exists or proj_val is not None):
                if _set_nested(result, keys, proj_val):
                    exists, val = True, proj_val
            elif not exists:
                if not _set_nested(result, keys, None):
                    missing.append(path)
                    continue
                val = None

        reason = reasons.get(path)
        has_reason = val is None and isinstance(reason, str) and bool(reason.strip())
        if not filled_value(val) and not has_reason:
            missing.append(path)

        if path in specs and not has_reason:
            schema_errors.extend(validate_schema_value(val, specs[path], path, out_dir=out_dir, required=True))

    return missing, schema_errors


def sync_status_fields(result: dict, required: list[str]) -> None:
    """Keep projected top-level status/status_reason in sync with finalized run_status."""
    run_status = result.get("run_status") if isinstance(result.get("run_status"), dict) else {}
    final_status = run_status.get("status")
    final_reason = run_status.get("reason")
    if "status" in result or "status" in required:
        result["status"] = final_status
    if "status_reason" in result or "status_reason" in required:
        result["status_reason"] = final_reason
