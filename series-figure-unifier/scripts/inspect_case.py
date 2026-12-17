#!/usr/bin/env python3
"""
inspect_case.py — Phase 1 intake & environment discovery for series-figure-unifier.

Reads:
- /input/case.json (or --case)
- /input/task.md (or --task)
- environment/resources.yaml (auto-located or --resources)
- All files under the input directory (figures, assets, reference styles, existing configs)

Writes:
- <work>/case_brief.json: structured summary of case requirements, discovered assets/figures,
  available image-generation backends, SVG->PNG rasterizers, system fonts, and output_contract.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

from common import (
    DATA_EXTS,
    DOC_EXTS,
    IMAGE_EXTS,
    SVG_EXTS,
    discover_system_fonts,
    inspect_image_file,
    inspect_svg_file,
    load_terms_csv,
    probe_svg_renderers,
    read_json,
    read_text,
    read_yaml_or_json,
    resolve_input_path,
    write_json,
)

BASE_CONTRACT_FIELDS = {"case_id"}
_CONTRACT_META = {
    "$schema", "$id", "$defs", "definitions", "type", "properties", "required",
    "required_keys", "required_top_level_keys", "required_fields",
    "allowed_keys", "allowed_top_level_keys",
    "fields", "description", "title", "additionalProperties", "additional_properties",
    "artifacts", "result_json", "result_schema", "schema",
}
_CONTRACT_CONTAINERS = ("result_json", "result_schema", "schema")

ENV_VAR_CANDIDATES = [
    "IMAGE_API_BASE",
    "IMAGE_API_URL",
    "IMAGE_API_KEY",
    "IMAGE_MODEL",
    "OPENAI_BASE_URL",
    "OPENAI_API_BASE",
    "OPENAI_API_KEY",
    "OPENAI_IMAGE_MODEL",
    "GEMINI_API_KEY",
    "GOOGLE_API_KEY",
    "DASHSCOPE_API_KEY",
    "ARK_API_KEY",
    "SILICONFLOW_API_KEY",
    "OPENROUTER_API_KEY",
    "BOHRIUM_IMAGE_API_URL",
    "BOHRIUM_API_KEY",
    "DEEPSEEK_API_KEY",
]


def parse_output_contract_policy(case: Dict[str, Any]) -> Dict[str, Any]:
    """Normalize Harbor output_contract across list, descriptor, and JSON-schema formats,
    and derive strict additionalProperties / allowed_keys policy when explicitly declared."""
    contract = case.get("output_contract")
    specs: Dict[str, Dict[str, Any]] = {}
    declared_keys: set = set()
    explicit_allowed: List[str] = []
    strict_ap = False

    def _to_spec(v: Any) -> Dict[str, Any]:
        if isinstance(v, dict):
            return dict(v)
        if isinstance(v, str):
            low = v.lower()
            if low in ("object", "array", "string", "integer", "number", "boolean", "null", "file", "path", "filepath", "artifact"):
                return {"type": low}
            return {"description": v}
        return {}

    def _add_entries(items: List[Any]) -> None:
        for item in items:
            if isinstance(item, str) and item.strip():
                specs.setdefault(item, {"required": True})
                specs[item]["required"] = True
                declared_keys.add(item)
            elif isinstance(item, dict):
                name = item.get("name") or item.get("field") or item.get("key")
                if isinstance(name, str) and name.strip():
                    merged = {**specs.get(name, {}), **item}
                    merged.setdefault("required", True)
                    specs[name] = merged
                    declared_keys.add(name)

    def _inspect_contract_node(node: Any) -> None:
        nonlocal strict_ap
        if isinstance(node, list):
            _add_entries(node)
            return
        if not isinstance(node, dict):
            return

        if node.get("additionalProperties") is False or node.get("additional_properties") is False:
            strict_ap = True

        for akey in ("allowed_top_level_keys", "allowed_keys"):
            aval = node.get(akey)
            if isinstance(aval, list):
                for item in aval:
                    if isinstance(item, str) and item.strip():
                        explicit_allowed.append(item)

        for k, v in node.items():
            if k not in _CONTRACT_META:
                specs[k] = {**_to_spec(v), "required": True}
                declared_keys.add(k)

        req_names: List[str] = []
        for rkey in ("required", "required_keys", "required_top_level_keys", "required_fields"):
            rval = node.get(rkey)
            if isinstance(rval, list):
                for item in rval:
                    if isinstance(item, str) and item.strip():
                        req_names.append(item)
        req_set = set(req_names)

        props = node.get("properties")
        if isinstance(props, dict):
            for k, v in props.items():
                sp = _to_spec(v)
                sp["required"] = (k in req_set) if req_set else sp.get("required", True)
                specs[k] = sp
                declared_keys.add(k)

        fields = node.get("fields")
        if isinstance(fields, dict):
            for k, v in fields.items():
                specs[k] = {**_to_spec(v), "required": True}
                declared_keys.add(k)
        elif isinstance(fields, list):
            _add_entries(fields)

        if req_names:
            _add_entries(req_names)

        for ckey in _CONTRACT_CONTAINERS:
            nested = node.get(ckey)
            if isinstance(nested, (dict, list)):
                _inspect_contract_node(nested)

    if isinstance(case, dict):
        if case.get("additionalProperties") is False or case.get("additional_properties") is False:
            strict_ap = True
        for akey in ("allowed_top_level_keys", "allowed_keys"):
            aval = case.get(akey)
            if isinstance(aval, list):
                for item in aval:
                    if isinstance(item, str) and item.strip():
                        explicit_allowed.append(item)

    _inspect_contract_node(contract)

    allowed_keys: Optional[List[str]] = None
    if explicit_allowed:
        allowed_keys = sorted(set(explicit_allowed))
        strict_ap = True
    elif strict_ap and declared_keys:
        allowed_keys = sorted(declared_keys)

    if strict_ap and allowed_keys is not None:
        if "case_id" in allowed_keys:
            specs.setdefault("case_id", {"type": "string", "required": True})
    else:
        if "case_id" not in specs:
            specs = {"case_id": {"type": "string", "required": True}, **specs}
        else:
            specs["case_id"].setdefault("type", "string")
            specs["case_id"].setdefault("required", True)

    return {
        "specs": specs,
        "strict_additional_properties": bool(strict_ap and allowed_keys is not None),
        "allowed_keys": allowed_keys,
    }


def parse_output_contract(case: Dict[str, Any]) -> Dict[str, Dict[str, Any]]:
    """Normalize Harbor output_contract across list, descriptor, and JSON-schema formats."""
    return parse_output_contract_policy(case)["specs"]


def locate_resources_yaml(explicit: Optional[str], input_dir: Path) -> Optional[Path]:
    if explicit:
        p = Path(explicit)
        return p if p.exists() else None
    candidates = [
        Path("/app/environment/resources.yaml"),
        Path("/environment/resources.yaml"),
        input_dir / "environment/resources.yaml",
        input_dir / "resources.yaml",
        Path("environment/resources.yaml"),
    ]
    for cand in candidates:
        if cand.exists():
            return cand
    return None


def classify_file_role(
    rel_path: str,
    case_hints: Dict[str, str],
    asset_basenames: Optional[set] = None,
) -> str:
    norm = rel_path.replace("\\", "/").lower()
    basename = Path(norm).name
    ext = Path(norm).suffix.lower()

    if basename in ("case.json", "material.json", "task.md", "resources.yaml", "input_manifest.json"):
        return "case_meta"
    if asset_basenames and (norm in asset_basenames or basename in asset_basenames):
        return "asset"
    if ext in (".csv", ".tsv") and any(k in basename for k in ("term", "glossary", "vocab", "lexicon", "alias", "dict")):
        return "terminology"
    if any(k in basename for k in ("assets_map", "asset_mapping", "asset_spec", "mapping.json")):
        return "asset_map"
    if any(k in basename for k in ("style.json", "style_config", "series_config", "style.yaml", "style.yml")):
        return "style_spec"
    if ext in DATA_EXTS and any(k in basename for k in ("workorder", "work_order", "brief")):
        return "workorder"
    if norm in case_hints:
        return case_hints[norm]
    if basename in case_hints:
        return case_hints[basename]
    # Check basename BEFORE directory name to avoid misclassifying files under inputs/series/
    if any(k in basename for k in ("ref", "reference", "style_ref", "template", "exemplar", "参考")):
        return "reference_style"
    if any(k in basename for k in ("asset", "icon", "motif", "symbol", "sprite", "素材", "图标")) or (
        "material" in basename and ext in (SVG_EXTS | IMAGE_EXTS)
    ):
        return "asset"
    if any(k in basename for k in ("fig", "panel", "draft", "series", "diagram", "scheme", "chart", "图")) and ext in (SVG_EXTS | IMAGE_EXTS):
        return "figure_input"
    if ext in (".csv", ".tsv"):
        return "terminology"
    if any(k in norm for k in ("ref", "reference", "style_ref", "template", "exemplar", "参考")):
        return "reference_style"
    if any(k in norm for k in ("asset", "icon", "motif", "symbol", "sprite", "素材", "图标")) or (
        "material" in norm and ext in (SVG_EXTS | IMAGE_EXTS)
    ):
        return "asset"
    if ext in (SVG_EXTS | IMAGE_EXTS):
        return "figure_input"
    return "unclassified"


def extract_case_file_hints(case: Dict[str, Any]) -> Dict[str, str]:
    hints: Dict[str, str] = {}

    def walk(obj: Any, role_hint: str = "") -> None:
        if isinstance(obj, dict):
            local_role = role_hint
            rval = str(obj.get("role") or obj.get("kind") or obj.get("category") or "").lower()
            if rval:
                if any(w in rval for w in ("ref", "style")):
                    local_role = "reference_style"
                elif any(w in rval for w in ("asset", "icon", "material", "symbol")):
                    local_role = "asset"
                elif any(w in rval for w in ("config", "mapping")):
                    local_role = "existing_config"
                elif any(w in rval for w in ("fig", "draft", "panel", "target", "add", "replace")):
                    local_role = "figure_input"
            for k, v in obj.items():
                kl = k.lower()
                next_role = local_role
                if any(w in kl for w in ("reference", "style_ref", "exemplar")):
                    next_role = "reference_style"
                elif any(w in kl for w in ("asset", "icon", "material", "symbol", "motif")):
                    next_role = "asset"
                elif any(w in kl for w in ("style_config", "asset_mapping", "existing_config")):
                    next_role = "existing_config"
                elif any(w in kl for w in ("figure", "draft", "panel", "series")):
                    next_role = "figure_input"
                if isinstance(v, str) and (
                    "/" in v or "\\" in v or Path(v).suffix.lower() in (IMAGE_EXTS | SVG_EXTS | DATA_EXTS)
                ):
                    if next_role:
                        norm = v.replace("\\", "/").lstrip("/").lower()
                        hints[norm] = next_role
                        hints[Path(norm).name] = next_role
                else:
                    walk(v, next_role)
        elif isinstance(obj, list):
            for item in obj:
                walk(item, role_hint)

    walk(case)
    return hints


def detect_task_signals(task_text: str, case: Dict[str, Any], contract_specs: Dict[str, Any]) -> Dict[str, Any]:
    combined = task_text + "\n" + json.dumps(case, ensure_ascii=False)
    low = combined.lower()

    requires_svg = bool(re.search(r"\bsvg\b|可编辑|矢量", combined, re.I))
    requires_png = bool(re.search(r"\bpng\b|预览|preview|raster", combined, re.I))
    mentions_image_model = bool(
        re.search(
            r"生图模型|image[\s_-]?gen|image[\s_-]?model|dall-e|gpt-image|imagen|flux|qwen-image|wanx|seedream|nano-banana",
            combined,
            re.I,
        )
    )
    mentions_add_replace = bool(
        re.search(r"新增|增补|替换|沿用|add(?:ed|ing)?\s+figure|replace(?:d|ment)?|incremental", combined, re.I)
    )
    mentions_preservation = bool(
        re.search(r"保留|不得篡改|节点数|方向|preserve|orientation|node\s*count", combined, re.I)
    )

    # Check if contract explicitly mentions svg/png
    contract_str = json.dumps(contract_specs, ensure_ascii=False).lower()
    if "svg" in contract_str:
        requires_svg = True
    if "png" in contract_str:
        requires_png = True

    return {
        "requires_svg": requires_svg,
        "requires_png": requires_png,
        "mentions_image_model": mentions_image_model,
        "mentions_add_replace": mentions_add_replace,
        "mentions_preservation": mentions_preservation,
        "default_delivery_formats": (["svg"] if requires_svg else []) + (["png"] if requires_png else []) or ["svg", "png"],
    }


def inspect_image_gen_environment(resources_data: Any) -> Dict[str, Any]:
    """Summarize image-generation configuration without exposing any secret values."""
    env_presence = {k: bool(os.environ.get(k)) for k in ENV_VAR_CANDIDATES if os.environ.get(k)}
    declared_models: List[Dict[str, Any]] = []

    def scan(obj: Any, trail: str = "") -> None:
        if isinstance(obj, dict):
            blob = json.dumps(obj, ensure_ascii=False).lower()
            is_img = any(
                w in blob
                for w in ("image", "vision", "draw", "gen", "dall", "imagen", "flux", "wanx", "seedream", "banana", "生图")
            )
            has_endpoint = any(k in obj for k in ("endpoint", "base_url", "api_base", "url", "model", "command", "cli"))
            if is_img and has_endpoint:
                sanitized = {}
                for k, v in obj.items():
                    if any(s in k.lower() for s in ("key", "token", "secret", "password")):
                        if isinstance(v, str) and v.isupper() and "_" in v:
                            sanitized[k] = f"env:{v} (set={bool(os.environ.get(v))})"
                        else:
                            sanitized[k] = "<redacted>"
                    elif not isinstance(v, (dict, list)):
                        sanitized[k] = v
                declared_models.append({"location": trail or "root", "config": sanitized})
            for k, v in obj.items():
                scan(v, f"{trail}.{k}" if trail else str(k))
        elif isinstance(obj, list):
            for idx, item in enumerate(obj):
                scan(item, f"{trail}[{idx}]")

    if resources_data:
        scan(resources_data)

    return {
        "env_vars_present": sorted(env_presence.keys()),
        "declared_image_resources": declared_models,
        "has_configured_backend": bool(declared_models or any(
            k in env_presence
            for k in (
                "IMAGE_API_BASE",
                "IMAGE_API_URL",
                "OPENAI_API_KEY",
                "GEMINI_API_KEY",
                "GOOGLE_API_KEY",
                "DASHSCOPE_API_KEY",
                "ARK_API_KEY",
                "SILICONFLOW_API_KEY",
                "OPENROUTER_API_KEY",
                "BOHRIUM_IMAGE_API_URL",
            )
        )),
    }


def _collect_asset_refs_from_maps(input_dir: Path) -> set:
    refs = set()
    if not input_dir.exists():
        return refs
    for p in sorted(input_dir.rglob("*.json")):
        bn = p.name.lower()
        if not any(k in bn for k in ("assets_map", "asset_mapping", "asset_spec", "mapping")):
            continue
        try:
            data = read_json(p)
        except Exception:
            continue
        if not isinstance(data, dict):
            continue
        raw_assets = data.get("assets")
        items = raw_assets.values() if isinstance(raw_assets, dict) else (raw_assets if isinstance(raw_assets, list) else [])
        for it in items:
            if isinstance(it, str):
                refs.add(Path(it).name.lower())
                refs.add(it.replace("\\", "/").lstrip("/").lower())
            elif isinstance(it, dict):
                for fk in ("file", "source_path", "path"):
                    fv = it.get(fk)
                    if isinstance(fv, str) and fv.strip():
                        refs.add(Path(fv).name.lower())
                        refs.add(fv.replace("\\", "/").lstrip("/").lower())
    return refs


def _locate_material_json(explicit: Optional[Path], input_dir: Path, case_path: Optional[Path]) -> Optional[Path]:
    if explicit:
        return explicit if explicit.exists() else None
    candidates: List[Path] = [input_dir / "material.json"]
    if case_path is not None:
        candidates.append(case_path.parent / "material.json")
    if str(input_dir).replace("\\", "/").rstrip("/") == "/input":
        candidates.append(Path("/input/material.json"))
    for cand in candidates:
        if cand.exists() and cand.is_file():
            return cand
    return None


def _locate_artifacts_dir(input_dir: Path, case_path: Optional[Path]) -> Optional[Path]:
    candidates: List[Path] = [input_dir / "artifacts"]
    if case_path is not None:
        candidates.append(case_path.parent / "artifacts")
    if str(input_dir).replace("\\", "/").rstrip("/") == "/input":
        candidates.append(Path("/input/artifacts"))
    for cand in candidates:
        if cand.exists() and cand.is_dir():
            return cand
    return None


def _scan_single_file(p: Path, rel: str, case_hints: Dict[str, str], asset_basenames: set) -> Dict[str, Any]:
    ext = p.suffix.lower()
    role = classify_file_role(rel, case_hints, asset_basenames=asset_basenames)
    rec: Dict[str, Any] = {
        "rel_path": rel,
        "abs_path": str(p.resolve()),
        "ext": ext,
        "size_bytes": p.stat().st_size,
        "role": role,
    }
    if ext in SVG_EXTS:
        rec["svg_info"] = inspect_svg_file(p)
    elif ext in IMAGE_EXTS:
        rec["image_info"] = inspect_image_file(p)
    elif role == "terminology" and ext in (".csv", ".tsv") and rec["size_bytes"] <= 200_000:
        try:
            rules = load_terms_csv(p)
            rec["term_rule_count"] = len(rules)
            rec["term_rules_preview"] = rules[:20]
        except Exception as exc:
            rec["parse_error"] = str(exc)
    elif ext in DATA_EXTS and rec["size_bytes"] <= 200_000:
        try:
            parsed = read_yaml_or_json(p)
            rec["top_keys"] = list(parsed.keys())[:25] if isinstance(parsed, dict) else f"list[{len(parsed)}]"
        except Exception as exc:
            rec["parse_error"] = str(exc)
    return rec


def scan_input_files(
    input_dir: Path,
    case_hints: Dict[str, str],
    extra_roots: Optional[List[Tuple[str, Path]]] = None,
) -> List[Dict[str, Any]]:
    records: List[Dict[str, Any]] = []
    seen_abs: set = set()
    asset_basenames = _collect_asset_refs_from_maps(input_dir)
    if extra_roots:
        for _, eroot in extra_roots:
            if eroot.exists() and eroot.is_dir():
                asset_basenames |= _collect_asset_refs_from_maps(eroot)

    if input_dir.exists():
        for p in sorted(input_dir.rglob("*")):
            if not p.is_file():
                continue
            rp = str(p.resolve())
            if rp in seen_abs:
                continue
            seen_abs.add(rp)
            rel = p.relative_to(input_dir).as_posix()
            records.append(_scan_single_file(p, rel, case_hints, asset_basenames))

    if extra_roots:
        for prefix, eroot in extra_roots:
            if not eroot.exists():
                continue
            if eroot.is_file():
                rp = str(eroot.resolve())
                if rp not in seen_abs:
                    seen_abs.add(rp)
                    rel = prefix or eroot.name
                    records.append(_scan_single_file(eroot, rel, case_hints, asset_basenames))
            elif eroot.is_dir():
                for p in sorted(eroot.rglob("*")):
                    if not p.is_file():
                        continue
                    rp = str(p.resolve())
                    if rp in seen_abs:
                        continue
                    seen_abs.add(rp)
                    sub_rel = p.relative_to(eroot).as_posix()
                    rel = f"{prefix.rstrip('/')}/{sub_rel}" if prefix else sub_rel
                    records.append(_scan_single_file(p, rel, case_hints, asset_basenames))

    return records


def build_case_brief(
    case_path: Optional[Path],
    task_path: Optional[Path],
    resources_path: Optional[Path],
    input_dir: Path,
    material_path: Optional[Path] = None,
) -> Dict[str, Any]:
    case: Dict[str, Any] = {}
    if case_path and case_path.exists():
        case = read_json(case_path)

    resolved_material = _locate_material_json(material_path, input_dir, case_path)
    material_data: Dict[str, Any] = {}
    if resolved_material and resolved_material.exists():
        try:
            loaded_mat = read_json(resolved_material)
            if isinstance(loaded_mat, dict):
                material_data = loaded_mat
        except Exception as exc:
            material_data = {"_parse_error": str(exc)}

    artifacts_dir = _locate_artifacts_dir(input_dir, case_path)

    task_text = ""
    if task_path and task_path.exists():
        task_text = read_text(task_path)

    resources_data: Any = None
    if resources_path and resources_path.exists():
        try:
            resources_data = read_yaml_or_json(resources_path)
        except Exception as exc:
            resources_data = {"_parse_error": str(exc)}

    effective_case = dict(case)
    if "output_contract" not in effective_case and "output_contract" in material_data:
        effective_case["output_contract"] = material_data["output_contract"]

    case_id = str(
        effective_case.get("case_id")
        or effective_case.get("id")
        or effective_case.get("task_id")
        or material_data.get("case_id")
        or input_dir.name
        or "unknown-case"
    )
    contract_policy = parse_output_contract_policy(effective_case)
    contract_specs = contract_policy["specs"]

    hints: Dict[str, str] = {}
    if material_data:
        hints.update(extract_case_file_hints(material_data))
    if artifacts_dir and artifacts_dir.is_dir():
        for wp in sorted(artifacts_dir.rglob("*.json")):
            if any(k in wp.name.lower() for k in ("workorder", "work_order", "brief")) and wp.stat().st_size <= 200_000:
                try:
                    wdata = read_json(wp)
                    if isinstance(wdata, dict):
                        hints.update(extract_case_file_hints(wdata))
                except Exception:
                    pass
    hints.update(extract_case_file_hints(case))

    extra_roots: List[Tuple[str, Path]] = []
    if resolved_material and resolved_material.exists():
        extra_roots.append((resolved_material.name, resolved_material))
    if artifacts_dir and artifacts_dir.is_dir():
        extra_roots.append(("artifacts", artifacts_dir))

    files = scan_input_files(input_dir, hints, extra_roots=extra_roots)
    signal_case = dict(effective_case)
    if material_data:
        signal_case["_material"] = material_data
    signals = detect_task_signals(task_text, signal_case, contract_specs)
    img_env = inspect_image_gen_environment(resources_data)
    renderers = probe_svg_renderers()
    fonts = discover_system_fonts()

    # Categorize files cleanly for the agent
    by_role: Dict[str, List[str]] = {}
    for f in files:
        by_role.setdefault(f["role"], []).append(f["rel_path"])

    # Determine recommended execution strategy
    has_svg_inputs = any(f["ext"] == ".svg" for f in files if f["role"] in ("figure_input", "asset", "reference_style"))
    has_raster_inputs = any(f["ext"] in IMAGE_EXTS for f in files if f["role"] in ("figure_input", "asset", "reference_style"))

    if signals["requires_svg"]:
        if img_env["has_configured_backend"] and signals["mentions_image_model"] and not has_svg_inputs:
            recommended_mode = "hybrid_image_gen_plus_editable_svg"
        else:
            recommended_mode = "vector_svg_unification_plus_png_preview"
    elif img_env["has_configured_backend"] and signals["mentions_image_model"]:
        recommended_mode = "image_model_anchored_plus_svg_fallback"
    elif has_raster_inputs and not has_svg_inputs:
        recommended_mode = "hybrid_raster_embedded_svg_plus_png_preview"
    else:
        recommended_mode = "vector_svg_unification_plus_png_preview"

    artifacts_files = [
        f["rel_path"]
        for f in files
        if f["rel_path"] == "artifacts" or f["rel_path"].startswith("artifacts/") or "/artifacts/" in f["rel_path"]
    ]
    material_rel = next(
        (f["rel_path"] for f in files if Path(f["rel_path"]).name.lower() == "material.json"),
        None,
    )

    detected_inputs = {
        "style_spec": (by_role.get("style_spec") or [None])[0],
        "asset_map": (by_role.get("asset_map") or [None])[0],
        "terminology": (by_role.get("terminology") or [None])[0],
        "material_json": material_rel,
        "workorders": by_role.get("workorder", []),
        "artifacts_files": artifacts_files,
        "figure_inputs": by_role.get("figure_input", []),
        "assets": by_role.get("asset", []),
        "reference_styles": by_role.get("reference_style", []),
    }

    mat_preview: Dict[str, Any] = {}
    if material_data and len(json.dumps(material_data, ensure_ascii=False)) <= 200_000:
        mat_preview = material_data

    return {
        "schema_version": "series-case-brief/v1",
        "case_id": case_id,
        "paths": {
            "input_dir": str(input_dir.resolve()) if input_dir.exists() else str(input_dir),
            "case_json": str(case_path.resolve()) if case_path and case_path.exists() else None,
            "material_json": str(resolved_material.resolve()) if resolved_material and resolved_material.exists() else None,
            "artifacts_dir": str(artifacts_dir.resolve()) if artifacts_dir and artifacts_dir.exists() else None,
            "task_md": str(task_path.resolve()) if task_path and task_path.exists() else None,
            "resources_yaml": str(resources_path.resolve()) if resources_path and resources_path.exists() else None,
        },
        "task_signals": signals,
        "recommended_mode": recommended_mode,
        "detected_inputs": detected_inputs,
        "output_contract": contract_specs,
        "output_contract_policy": {
            "strict_additional_properties": contract_policy["strict_additional_properties"],
            "allowed_keys": contract_policy["allowed_keys"],
        },
        "files_by_role": by_role,
        "input_files": files,
        "image_gen_environment": img_env,
        "svg_renderers": renderers,
        "system_fonts": fonts,
        "case_top_keys": sorted(case.keys()),
        "material_top_keys": sorted(material_data.keys()) if isinstance(material_data, dict) else [],
        "task_md_excerpt": task_text[:2000] if task_text else "",
        "raw_case": case,
        "raw_material": mat_preview,
    }


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="Inspect case inputs, assets, image-gen resources, and output_contract.")
    ap.add_argument("--case", default="/input/case.json", help="Path to case.json (default: /input/case.json)")
    ap.add_argument("--material", default=None, help="Optional path to material.json (default: sibling of case.json)")
    ap.add_argument("--task", default=None, help="Path to task.md (default: sibling of case.json)")
    ap.add_argument("--input-dir", default=None, help="Input root directory (default: parent of case.json)")
    ap.add_argument("--resources", default=None, help="Path to environment/resources.yaml")
    ap.add_argument("--work", default="/app/work", help="Working directory to write case_brief.json")
    args = ap.parse_args(argv)

    case_path = Path(args.case) if args.case else None
    input_dir = Path(args.input_dir) if args.input_dir else (case_path.parent if case_path else Path("/input"))
    material_path = Path(args.material) if args.material else None
    task_path = Path(args.task) if args.task else (input_dir / "task.md")
    if not task_path.exists() and Path("/input/task.md").exists():
        task_path = Path("/input/task.md")
    resources_path = locate_resources_yaml(args.resources, input_dir)

    brief = build_case_brief(case_path, task_path, resources_path, input_dir, material_path=material_path)
    work_dir = Path(args.work)
    work_dir.mkdir(parents=True, exist_ok=True)
    brief_path = write_json(work_dir / "case_brief.json", brief)

    # Concise terminal summary for the agent
    print(f"[inspect_case] case_id={brief['case_id']} mode={brief['recommended_mode']}")
    print(f"[inspect_case] brief_path={brief_path}")
    print(f"[inspect_case] files_by_role={json.dumps(brief['files_by_role'], ensure_ascii=False)}")
    print(f"[inspect_case] contract_fields={sorted(brief['output_contract'].keys())}")
    print(
        f"[inspect_case] image_gen_backend={brief['image_gen_environment']['has_configured_backend']} "
        f"svg_renderer={brief['svg_renderers']['preferred']} "
        f"font={brief['system_fonts']['recommended_font_family']}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
