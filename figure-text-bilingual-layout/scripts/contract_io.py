#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
contract_io.py — Generic Harbor output_contract parser, label verification
report generator (JSON + Markdown), and /app/output/result.json builder.

Python 3.9+ stdlib only. No network calls.
"""
from __future__ import annotations

import argparse
import datetime as _dt
import json
import os
import re
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

_METADATA_KEYS = {
    "$schema", "$id", "$defs", "definitions", "type", "properties",
    "required", "fields", "description", "title", "additionalProperties",
    "artifacts", "output_files", "files",
}
_FILE_TYPES = {"file", "path", "file-path", "filepath", "artifact", "image", "image_path"}

_SECRET_PATTERNS = [
    re.compile(r"\bsk-[A-Za-z0-9_\-]{16,}\b"),
    re.compile(r"\basp_[A-Za-z0-9_\-]{16,}\b"),
    re.compile(r"\bAIza[0-9A-Za-z_\-]{25,}\b"),
    re.compile(r"\bghp_[0-9A-Za-z]{20,}\b"),
    re.compile(r"Bearer\s+[A-Za-z0-9._\-]{20,}", re.IGNORECASE),
]


def read_json(path: str | Path) -> Any:
    with open(path, "r", encoding="utf-8-sig") as f:
        return json.load(f)


def write_json(path: str | Path, data: Any) -> None:
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    with open(p, "w", encoding="utf-8", newline="\n") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
        f.write("\n")


def write_text(path: str | Path, text: str) -> None:
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    with open(p, "w", encoding="utf-8", newline="\n") as f:
        f.write(text)


def scan_for_secrets(text: str) -> List[str]:
    hits: List[str] = []
    for pat in _SECRET_PATTERNS:
        if pat.search(text):
            hits.append(pat.pattern)
    return hits


def _norm_spec(val: Any) -> Dict[str, Any]:
    if isinstance(val, dict):
        return dict(val)
    if isinstance(val, str):
        low = val.lower().strip()
        if low in _FILE_TYPES or low in (
            "object", "array", "string", "integer", "number", "boolean", "null"
        ):
            return {"type": low}
        return {"description": val}
    return {}


def parse_output_contract(case: Dict[str, Any]) -> Tuple[Dict[str, Dict[str, Any]], List[str], bool]:
    """
    Parse Harbor case.json output_contract.

    Returns:
      (required_field_specs, required_artifact_paths, additional_properties_allowed)
    """
    contract = case.get("output_contract") if isinstance(case, dict) else None
    specs: Dict[str, Dict[str, Any]] = {}
    req_artifacts: List[str] = []
    additional_allowed = True

    if isinstance(contract, list):
        entries = list(contract)
    elif isinstance(contract, dict):
        if contract.get("additionalProperties") is False:
            additional_allowed = False
        for name, schema in contract.items():
            if name not in _METADATA_KEYS:
                specs[name] = _norm_spec(schema)
        props = contract.get("properties")
        req_list = contract.get("required")
        if isinstance(props, dict):
            for name, schema in props.items():
                if not isinstance(req_list, list) or name in req_list:
                    specs[name] = _norm_spec(schema)
        fields = contract.get("fields")
        if isinstance(fields, dict):
            for name, schema in fields.items():
                specs[name] = _norm_spec(schema)
        entries = list(fields) if isinstance(fields, list) else []
        if isinstance(req_list, list):
            entries.extend([r for r in req_list if isinstance(r, str)])
        for art_key in ("artifacts", "output_files", "files"):
            arts = contract.get(art_key)
            if isinstance(arts, list):
                for item in arts:
                    if isinstance(item, str):
                        req_artifacts.append(item)
                    elif isinstance(item, dict) and item.get("required", True):
                        p = item.get("path") or item.get("filename") or item.get("name")
                        if isinstance(p, str):
                            req_artifacts.append(p)
    else:
        entries = []

    for entry in entries:
        if isinstance(entry, str):
            specs.setdefault(entry, {})
        elif isinstance(entry, dict):
            name = entry.get("name") or entry.get("field")
            if isinstance(name, str) and entry.get("required", True):
                merged = dict(specs.get(name, {}))
                merged.update(entry)
                specs[name] = merged

    # Deduplicate required artifacts while preserving order
    dedup_artifacts: List[str] = []
    for a in req_artifacts:
        if a not in dedup_artifacts:
            dedup_artifacts.append(a)
    return specs, dedup_artifacts, additional_allowed


def _normalize_lines(text: str) -> str:
    return re.sub(r"\s+", " ", (text or "").replace("\r\n", "\n")).strip()


def build_label_verification(
    plan: Dict[str, Any],
    observations: Optional[Dict[str, Any]] = None,
    diff_metrics: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """
    Combine planned target labels with actual visual/OCR observations from the
    generated image. Strictly refuses to fabricate observed_text == expected_text.
    """
    obs_map: Dict[str, Dict[str, Any]] = {}
    if isinstance(observations, dict):
        items = observations.get("labels") or observations.get("observations") or []
        if isinstance(items, dict):
            for k, v in items.items():
                if isinstance(v, dict):
                    obs_map[str(k)] = v
        elif isinstance(items, list):
            for item in items:
                if isinstance(item, dict) and item.get("id") is not None:
                    obs_map[str(item["id"])] = item

    roi_diff_map: Dict[str, Dict[str, Any]] = {}
    if isinstance(diff_metrics, dict):
        for r in diff_metrics.get("roi_metrics", []):
            if isinstance(r, dict) and r.get("id") is not None:
                roi_diff_map[str(r["id"])] = r

    target_language = plan.get("target_language", "unknown")
    entries: List[Dict[str, Any]] = []
    counts = {
        "total_labels": 0,
        "observed_count": 0,
        "exact_match_count": 0,
        "normalized_match_count": 0,
        "symbol_unit_pass_count": 0,
        "language_pass_count": 0,
        "layout_pass_count": 0,
        "non_target_preserved_count": 0,
        "failed_ids": [],
        "unverified_ids": [],
    }

    for lbl in plan.get("labels", []):
        lid = str(lbl.get("id", f"L{counts['total_labels'] + 1:02d}"))
        counts["total_labels"] += 1
        expected_wrapped = str(lbl.get("wrapped_text") or lbl.get("target_text") or "")
        expected_flat = str(lbl.get("target_text") or expected_wrapped)
        obs = obs_map.get(lid)

        observed_text: Optional[str] = None
        verification_method = "unverified"
        layout_ok: Optional[bool] = None
        symbol_ok: Optional[bool] = None
        language_ok: Optional[bool] = None
        non_target_ok: Optional[bool] = None
        notes: List[str] = []

        if obs is not None:
            if obs.get("observed_text") is not None:
                observed_text = str(obs.get("observed_text"))
                counts["observed_count"] += 1
            verification_method = str(obs.get("verification_method") or "visual_crop_inspection")
            if "layout_readability_ok" in obs:
                layout_ok = bool(obs["layout_readability_ok"])
            if "symbol_unit_ok" in obs:
                symbol_ok = bool(obs["symbol_unit_ok"])
            if "language_ok" in obs:
                language_ok = bool(obs["language_ok"])
            if "non_target_preserved" in obs:
                non_target_ok = bool(obs["non_target_preserved"])
            if obs.get("notes"):
                notes.append(str(obs["notes"]))
        else:
            counts["unverified_ids"].append(lid)
            notes.append("No observation recorded yet; visual crop inspection required.")

        exact_match = False
        normalized_match = False
        if observed_text is not None:
            exact_match = (
                observed_text.replace("\r\n", "\n").strip()
                == expected_wrapped.replace("\r\n", "\n").strip()
                or observed_text.replace("\r\n", "\n").strip()
                == expected_flat.replace("\r\n", "\n").strip()
            )
            normalized_match = _normalize_lines(observed_text) == _normalize_lines(expected_flat)

        # Deterministic language & symbol audit on observed text if not explicitly set
        if observed_text is not None and language_ok is None:
            has_cjk = bool(re.search(r"[\u4e00-\u9fff\u3400-\u4dbf]", observed_text))
            has_latin = bool(re.search(r"[A-Za-z]", observed_text))
            if target_language == "en":
                language_ok = not has_cjk
            elif target_language in ("bilingual", "zh-en", "en-zh"):
                if lbl.get("universal_token"):
                    language_ok = True
                else:
                    language_ok = has_cjk and has_latin
            elif target_language == "zh":
                language_ok = has_cjk or bool(lbl.get("universal_token"))
            else:
                language_ok = True

        if observed_text is not None and symbol_ok is None:
            expected_syms = lbl.get("scientific_symbols", [])
            missing_syms = [s for s in expected_syms if s not in observed_text]
            symbol_ok = len(missing_syms) == 0
            if missing_syms:
                notes.append(f"Missing scientific symbols in observed text: {missing_syms}")

        if exact_match:
            counts["exact_match_count"] += 1
        if normalized_match:
            counts["normalized_match_count"] += 1
        if symbol_ok is True:
            counts["symbol_unit_pass_count"] += 1
        if language_ok is True:
            counts["language_pass_count"] += 1
        if layout_ok is True:
            counts["layout_pass_count"] += 1
        if non_target_ok is True:
            counts["non_target_preserved_count"] += 1

        passed = (
            observed_text is not None
            and (exact_match or normalized_match)
            and symbol_ok is True
            and language_ok is True
            and layout_ok is not False
            and non_target_ok is not False
            and len(lbl.get("blocking_errors", [])) == 0
        )
        if not passed:
            counts["failed_ids"].append(lid)

        entry: Dict[str, Any] = {
            "id": lid,
            "region_hint": lbl.get("region_hint", ""),
            "anchor_object": lbl.get("anchor_object", ""),
            "bbox_1000": lbl.get("bbox_1000"),
            "error_types": lbl.get("error_types", []),
            "original_text": lbl.get("original_text", ""),
            "expected_text": expected_flat,
            "expected_wrapped_text": expected_wrapped,
            "observed_text": observed_text,
            "verification_method": verification_method,
            "exact_match": exact_match,
            "normalized_text_match": normalized_match,
            "symbol_unit_ok": symbol_ok,
            "language_ok": language_ok,
            "layout_readability_ok": layout_ok,
            "non_target_preserved": non_target_ok,
            "layout_strategy": lbl.get("layout_strategy", ""),
            "expansion_ratio": lbl.get("expansion_ratio"),
            "font_spec": lbl.get("font_spec", {}),
            "passed": passed,
            "notes": notes,
        }
        if lid in roi_diff_map:
            entry["roi_pixel_diff"] = roi_diff_map[lid]
        entries.append(entry)

    non_target_summary = {}
    non_target_global_ok = True
    if isinstance(diff_metrics, dict):
        non_target_summary = {
            "aspect_ratio_delta": diff_metrics.get("aspect_ratio_delta"),
            "resolution_changed": diff_metrics.get("resolution_changed"),
            "outside_roi_mae": diff_metrics.get("outside_roi_mae"),
            "outside_roi_changed_pct": diff_metrics.get("outside_roi_changed_pct"),
            "outside_roi_luma_corr": diff_metrics.get("outside_roi_luma_corr"),
            "flags": diff_metrics.get("flags", []),
        }
        if "NON_TARGET_DRIFT_HIGH" in diff_metrics.get("flags", []):
            non_target_global_ok = False

    all_passed = (
        counts["total_labels"] > 0
        and len(counts["failed_ids"]) == 0
        and len(counts["unverified_ids"]) == 0
        and non_target_global_ok
    )

    return {
        "schema_version": "g04-label-verification/v1",
        "case_id": plan.get("case_id", ""),
        "target_language": target_language,
        "generated_at_utc": _dt.datetime.now(_dt.timezone.utc).isoformat(timespec="seconds"),
        "summary": {
            **counts,
            "non_target_global_ok": non_target_global_ok,
            "all_passed": all_passed,
        },
        "non_target_metrics": non_target_summary,
        "labels": entries,
    }


def render_label_verification_md(report: Dict[str, Any]) -> str:
    s = report.get("summary", {})
    lines = [
        f"# 标签核对报告 / Label Verification Report",
        "",
        f"- **Case ID**: `{report.get('case_id', '')}`",
        f"- **Target Language**: `{report.get('target_language', '')}`",
        f"- **Generated (UTC)**: `{report.get('generated_at_utc', '')}`",
        f"- **All Passed**: `{s.get('all_passed', False)}` "
        f"(Exact: {s.get('exact_match_count', 0)}/{s.get('total_labels', 0)}, "
        f"Normalized: {s.get('normalized_match_count', 0)}/{s.get('total_labels', 0)}, "
        f"Unverified: {len(s.get('unverified_ids', []))})",
        "",
    ]
    nt = report.get("non_target_metrics") or {}
    if nt:
        lines.extend([
            "## 非目标图形保持指标 / Non-Target Preservation",
            "",
            f"- `outside_roi_mae`: `{nt.get('outside_roi_mae')}`",
            f"- `outside_roi_changed_pct`: `{nt.get('outside_roi_changed_pct')}`",
            f"- `outside_roi_luma_corr`: `{nt.get('outside_roi_luma_corr')}`",
            f"- `aspect_ratio_delta`: `{nt.get('aspect_ratio_delta')}`",
            f"- `flags`: `{nt.get('flags', [])}`",
            "",
        ])

    lines.extend([
        "## 逐标签核对表 / Per-Label Verification",
        "",
        "| ID | 位置 / 锚点 | 原文本 | 期望文本 | 实测读取文本 | 精确匹配 | 符号/单位 | 语言 | 排版 | 结果 | 备注 |",
        "|---|---|---|---|---|---|---|---|---|---|---|",
    ])
    def _esc(val: Any) -> str:
        if val is None:
            return "—"
        return str(val).replace("|", "\\|").replace("\n", "<br>")

    for item in report.get("labels", []):
        loc = f"{item.get('region_hint', '')} / {item.get('anchor_object', '')}".strip(" /")
        note_str = "; ".join(item.get("notes", [])) if item.get("notes") else ""
        lines.append(
            f"| {_esc(item.get('id'))} | {_esc(loc)} | {_esc(item.get('original_text'))} "
            f"| {_esc(item.get('expected_wrapped_text'))} | {_esc(item.get('observed_text'))} "
            f"| {_esc(item.get('exact_match'))} | {_esc(item.get('symbol_unit_ok'))} "
            f"| {_esc(item.get('language_ok'))} | {_esc(item.get('layout_readability_ok'))} "
            f"| {'PASS' if item.get('passed') else 'FAIL'} | {_esc(note_str)} |"
        )
    lines.append("")
    return "\n".join(lines)


def _infer_field_value(
    field_name: str,
    spec: Dict[str, Any],
    context: Dict[str, Any],
) -> Any:
    """Heuristically map well-known G04 contract fields from pipeline context."""
    low = field_name.lower()
    ftype = str(spec.get("type", "")).lower()

    if low == "case_id":
        return context.get("case_id", "")
    if low in ("status", "run_status", "execution_status"):
        return context.get("status", "partial")
    if low in ("target_language", "language", "language_version", "output_language"):
        return context.get("target_language", "")
    if low in (
        "output_image", "edited_image", "updated_image", "figure_path",
        "image_path", "output_figure", "final_image", "result_image",
    ):
        return context.get("output_image", "")
    if low in ("output_images", "figures", "images", "generated_images"):
        imgs = context.get("output_images")
        if imgs is not None:
            return imgs
        return [context["output_image"]] if context.get("output_image") else []
    if low in (
        "label_verification", "label_check", "label_audit",
        "verification_report", "label_check_path", "label_verification_path",
    ):
        if ftype in _FILE_TYPES or low.endswith("_path") or low.endswith("_file"):
            return context.get("label_verification_json_path") or context.get("label_verification_md_path") or ""
        if ftype == "string":
            return context.get("label_verification_md_path") or context.get("label_verification_json_path") or ""
        if ftype == "array":
            return (context.get("label_verification") or {}).get("labels", [])
        return context.get("label_verification") or {}
    if low in ("labels", "label_checks", "label_results", "verified_labels", "edits"):
        return (context.get("label_verification") or {}).get("labels", [])
    if low in ("label_verification_md", "verification_md", "report_md", "report_path"):
        return context.get("label_verification_md_path", "")
    if low in ("non_target_metrics", "preservation_metrics", "diff_metrics", "graphics_preservation"):
        return context.get("diff_metrics") or {}
    if low in ("all_passed", "passed", "verified"):
        return bool((context.get("label_verification") or {}).get("summary", {}).get("all_passed", False))
    if low in ("model", "image_model", "model_used", "generator"):
        return context.get("model_used", "")
    if low in ("iterations", "rounds", "attempts"):
        return int(context.get("iterations", 0))
    if low in ("uncertainties", "limitations", "remaining_issues", "warnings"):
        if ftype == "string":
            return "; ".join(context.get("warnings", []))
        return context.get("warnings", [])
    if low in ("summary", "notes"):
        if ftype == "object":
            return (context.get("label_verification") or {}).get("summary", {})
        return context.get("summary_text", "")
    if low in ("artifacts", "outputs", "files"):
        return context.get("artifacts", {})

    # Fallback safe typed empty value (never fabricate metrics)
    if ftype == "array":
        return []
    if ftype == "object":
        return {}
    if ftype == "boolean":
        return False
    if ftype in ("integer", "number"):
        return 0
    return ""


def build_result_json(
    case: Dict[str, Any],
    context: Dict[str, Any],
    overrides: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """
    Build contract-compliant /app/output/result.json.
    Honors case.json output_contract, additionalProperties, and overrides.
    """
    specs, req_artifacts, additional_allowed = parse_output_contract(case)
    result: Dict[str, Any] = {}
    case_id = case.get("case_id") or context.get("case_id") or ""
    result["case_id"] = case_id

    for fname, fspec in specs.items():
        if overrides and fname in overrides:
            result[fname] = overrides[fname]
        else:
            result[fname] = _infer_field_value(fname, fspec, context)

    # Include core informative fields when additionalProperties is allowed
    if additional_allowed:
        defaults = {
            "status": context.get("status", "partial"),
            "target_language": context.get("target_language", ""),
            "output_image": context.get("output_image", ""),
            "label_verification_json": context.get("label_verification_json_path", ""),
            "label_verification_md": context.get("label_verification_md_path", ""),
            "verification_summary": (context.get("label_verification") or {}).get("summary", {}),
            "non_target_metrics": context.get("diff_metrics") or {},
            "provenance": context.get("provenance") or {},
            "limitations_and_warnings": context.get("warnings", []),
        }
        for k, v in defaults.items():
            if k not in result:
                result[k] = v

    if overrides:
        for k, v in overrides.items():
            if additional_allowed or k in specs or k == "case_id":
                result[k] = v

    if additional_allowed and req_artifacts and "required_artifacts" not in result:
        result["required_artifacts"] = req_artifacts

    return result


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="Build label verification artifacts and result.json.")
    ap.add_argument("--case", required=True, help="Path to /input/case.json")
    ap.add_argument("--plan", required=True, help="Path to /app/work/label_plan.json")
    ap.add_argument("--observations", help="Path to observations.json from visual/OCR check")
    ap.add_argument("--diff", help="Path to diff_metrics.json from image_tools.py diff")
    ap.add_argument("--output-dir", required=True, help="Target output directory (e.g. /app/output)")
    ap.add_argument("--output-image", default="", help="Relative or absolute path of delivered figure")
    ap.add_argument("--status", default="", help="Override status: completed|partial|failed|in_progress")
    ap.add_argument("--model-used", default="", help="Name of image model/tool invoked from resources.yaml")
    ap.add_argument("--iterations", type=int, default=1, help="Number of image-edit iterations run")
    ap.add_argument("--composite-used", action="store_true", help="Whether guard-composite was applied")
    ap.add_argument("--overrides", help="Optional JSON file with explicit field overrides for result.json")
    ap.add_argument("--verification-json-name", default="label_verification.json")
    ap.add_argument("--verification-md-name", default="label_verification.md")
    args = ap.parse_args(argv)

    case = read_json(args.case)
    plan = read_json(args.plan)
    obs = read_json(args.observations) if args.observations and Path(args.observations).is_file() else None
    diff = read_json(args.diff) if args.diff and Path(args.diff).is_file() else None
    overrides = read_json(args.overrides) if args.overrides and Path(args.overrides).is_file() else None

    out_dir = Path(args.output_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    verification = build_label_verification(plan, obs, diff)
    ver_json_path = out_dir / args.verification_json_name
    ver_md_path = out_dir / args.verification_md_name
    write_json(ver_json_path, verification)
    write_text(ver_md_path, render_label_verification_md(verification))

    # Determine honest status automatically if not overridden
    summary = verification.get("summary", {})
    status = args.status.strip()
    if not status:
        if summary.get("all_passed") and args.output_image:
            status = "completed"
        elif args.output_image:
            status = "partial"
        else:
            status = "failed"

    warnings: List[str] = []
    if summary.get("unverified_ids"):
        warnings.append(f"Unverified labels: {summary['unverified_ids']}")
    if summary.get("failed_ids"):
        warnings.append(f"Failed labels: {summary['failed_ids']}")
    if not summary.get("non_target_global_ok", True):
        warnings.append("High non-target pixel drift detected; inspect diff_heatmap.")
    if not args.output_image:
        warnings.append("No generated output image recorded.")

    rel_img = args.output_image
    if rel_img:
        try:
            rel_img = str(Path(rel_img).resolve().relative_to(out_dir.resolve())).replace("\\", "/")
        except Exception:
            rel_img = rel_img.replace("\\", "/")

    context = {
        "case_id": case.get("case_id") or plan.get("case_id") or "",
        "status": status,
        "target_language": plan.get("target_language", ""),
        "output_image": rel_img,
        "output_images": [rel_img] if rel_img else [],
        "label_verification": verification,
        "label_verification_json_path": args.verification_json_name,
        "label_verification_md_path": args.verification_md_name,
        "diff_metrics": verification.get("non_target_metrics", {}),
        "model_used": args.model_used,
        "iterations": args.iterations,
        "warnings": warnings,
        "summary_text": (
            f"status={status}; exact={summary.get('exact_match_count', 0)}/"
            f"{summary.get('total_labels', 0)}; all_passed={summary.get('all_passed', False)}"
        ),
        "artifacts": {
            "output_image": rel_img,
            "label_verification_json": args.verification_json_name,
            "label_verification_md": args.verification_md_name,
        },
        "provenance": {
            "model_used": args.model_used or "unspecified",
            "iterations": args.iterations,
            "guard_composite_applied": bool(args.composite_used),
            "generated_at_utc": _dt.datetime.now(_dt.timezone.utc).isoformat(timespec="seconds"),
        },
    }

    result = build_result_json(case, context, overrides)
    result_text = json.dumps(result, ensure_ascii=False, indent=2)
    secret_hits = scan_for_secrets(result_text)
    if secret_hits:
        sys.stderr.write(f"ERROR: potential secret pattern detected in result.json ({secret_hits}); aborting write.\n")
        return 1

    write_json(out_dir / "result.json", result)
    print(json.dumps({
        "status": status,
        "result_json": str(out_dir / "result.json"),
        "label_verification_json": str(ver_json_path),
        "label_verification_md": str(ver_md_path),
        "all_passed": summary.get("all_passed", False),
        "failed_ids": summary.get("failed_ids", []),
        "unverified_ids": summary.get("unverified_ids", []),
    }, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
