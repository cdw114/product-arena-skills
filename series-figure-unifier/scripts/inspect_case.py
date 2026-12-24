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
    "fields", "description", "title", "additionalProperties", "artifacts",
}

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


def parse_output_contract(case: Dict[str, Any]) -> Dict[str, Dict[str, Any]]:
    """Normalize Harbor output_contract across list, descriptor, and JSON-schema formats."""
    contract = case.get("output_contract")
    specs: Dict[str, Dict[str, Any]] = {"case_id": {"type": "string", "required": True}}

    def _to_spec(v: Any) -> Dict[str, Any]:
        if isinstance(v, dict):
            return dict(v)
        if isinstance(v, str):
            low = v.lower()
            if low in ("object", "array", "string", "integer", "number", "boolean", "null", "file", "path", "filepath", "artifact"):
                return {"type": low}
            return {"description": v}
        return {}

    entries: List[Any] = []
    if isinstance(contract, list):
        entries = contract
    elif isinstance(contract, dict):
        for k, v in contract.items():
            if k not in _CONTRACT_META:
                specs[k] = {**_to_spec(v), "required": True}
        props = contract.get("properties")
        req_list = contract.get("required", [])
        req_set = set(req_list) if isinstance(req_list, list) else set()
        if isinstance(props, dict):
            for k, v in props.items():
                sp = _to_spec(v)
                sp["required"] = (k in req_set) if req_set else sp.get("required", True)
                specs[k] = sp
        fields = contract.get("fields")
        if isinstance(fields, dict):
            for k, v in fields.items():
                specs[k] = {**_to_spec(v), "required": True}
        elif isinstance(fields, list):
            entries.extend(fields)
        if isinstance(req_list, list):
            entries.extend(req_list)

    for item in entries:
        if isinstance(item, str):
            specs.setdefault(item, {"required": True})
            specs[item]["required"] = True
        elif isinstance(item, dict):
            name = item.get("name") or item.get("field") or item.get("key")
            if isinstance(name, str):
                merged = {**specs.get(name, {}), **item}
                merged.setdefault("required", True)
                specs[name] = merged

    return specs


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

    if basename in ("case.json", "task.md", "resources.yaml", "input_manifest.json"):
        return "case_meta"
    if asset_basenames and (norm in asset_basenames or basename in asset_basenames):
        return "asset"
    if ext in (".csv", ".tsv") and any(k in basename for k in ("term", "glossary", "vocab", "lexicon", "alias", "dict")):
        return "terminology"
    if any(k in basename for k in ("assets_map", "asset_mapping", "asset_spec", "mapping.json")):
        return "asset_map"
    if any(k in basename for k in ("style.json", "style_config", "series_config", "style.yaml", "style.yml")):
        return "style_spec"
    if norm in case_hints:
        return case_hints[norm]
    if basename in case_hints:
        return case_hints[basename]
    # Check basename BEFORE directory name to avoid misclassifying files under inputs/series/
    if any(k in basename for k in ("ref", "reference", "style_ref", "template", "exemplar", "参考")):
        return "reference_style"
    if any(k in basename for k in ("asset", "icon", "motif", "symbol", "material", "sprite", "素材", "图标")):
        return "asset"
    if any(k in basename for k in ("fig", "panel", "draft", "series", "diagram", "scheme", "chart", "图")) and ext in (SVG_EXTS | IMAGE_EXTS):
        return "figure_input"
    if ext in (".csv", ".tsv"):
        return "terminology"
    if any(k in norm for k in ("ref", "reference", "style_ref", "template", "exemplar", "参考")):
        return "reference_style"
    if any(k in norm for k in ("asset", "icon", "motif", "symbol", "material", "sprite", "素材", "图标")):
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


def scan_input_files(input_dir: Path, case_hints: Dict[str, str]) -> List[Dict[str, Any]]:
    records: List[Dict[str, Any]] = []
    if not input_dir.exists():
        return records
    asset_basenames = _collect_asset_refs_from_maps(input_dir)
    for p in sorted(input_dir.rglob("*")):
        if not p.is_file():
            continue
        rel = p.relative_to(input_dir).as_posix()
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
        records.append(rec)
    return records


def build_case_brief(
    case_path: Optional[Path],
    task_path: Optional[Path],
    resources_path: Optional[Path],
    input_dir: Path,
) -> Dict[str, Any]:
    case: Dict[str, Any] = {}
    if case_path and case_path.exists():
        case = read_json(case_path)

    task_text = ""
    if task_path and task_path.exists():
        task_text = read_text(task_path)

    resources_data: Any = None
    if resources_path and resources_path.exists():
        try:
            resources_data = read_yaml_or_json(resources_path)
        except Exception as exc:
            resources_data = {"_parse_error": str(exc)}

    case_id = str(case.get("case_id") or case.get("id") or case.get("task_id") or input_dir.name or "unknown-case")
    contract_specs = parse_output_contract(case)
    hints = extract_case_file_hints(case)
    files = scan_input_files(input_dir, hints)
    signals = detect_task_signals(task_text, case, contract_specs)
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

    detected_inputs = {
        "style_spec": (by_role.get("style_spec") or [None])[0],
        "asset_map": (by_role.get("asset_map") or [None])[0],
        "terminology": (by_role.get("terminology") or [None])[0],
        "figure_inputs": by_role.get("figure_input", []),
        "assets": by_role.get("asset", []),
        "reference_styles": by_role.get("reference_style", []),
    }

    return {
        "schema_version": "series-case-brief/v1",
        "case_id": case_id,
        "paths": {
            "input_dir": str(input_dir.resolve()) if input_dir.exists() else str(input_dir),
            "case_json": str(case_path.resolve()) if case_path and case_path.exists() else None,
            "task_md": str(task_path.resolve()) if task_path and task_path.exists() else None,
            "resources_yaml": str(resources_path.resolve()) if resources_path and resources_path.exists() else None,
        },
        "task_signals": signals,
        "recommended_mode": recommended_mode,
        "detected_inputs": detected_inputs,
        "output_contract": contract_specs,
        "files_by_role": by_role,
        "input_files": files,
        "image_gen_environment": img_env,
        "svg_renderers": renderers,
        "system_fonts": fonts,
        "case_top_keys": sorted(case.keys()),
        "task_md_excerpt": task_text[:2000] if task_text else "",
        "raw_case": case,
    }


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="Inspect case inputs, assets, image-gen resources, and output_contract.")
    ap.add_argument("--case", default="/input/case.json", help="Path to case.json (default: /input/case.json)")
    ap.add_argument("--task", default=None, help="Path to task.md (default: sibling of case.json)")
    ap.add_argument("--input-dir", default=None, help="Input root directory (default: parent of case.json)")
    ap.add_argument("--resources", default=None, help="Path to environment/resources.yaml")
    ap.add_argument("--work", default="/app/work", help="Working directory to write case_brief.json")
    args = ap.parse_args(argv)

    case_path = Path(args.case) if args.case else None
    input_dir = Path(args.input_dir) if args.input_dir else (case_path.parent if case_path else Path("/input"))
    task_path = Path(args.task) if args.task else (input_dir / "task.md")
    if not task_path.exists() and Path("/input/task.md").exists():
        task_path = Path("/input/task.md")
    resources_path = locate_resources_yaml(args.resources, input_dir)

    brief = build_case_brief(case_path, task_path, resources_path, input_dir)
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
