#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
verify_delivery.py — Stage 5 final end-to-end delivery verifier for G04.

Checks:
1. /app/output/result.json exists, valid UTF-8 JSON, exact case_id match.
2. All output_contract required fields present & type/enum compliant.
3. All required artifact files exist inside /app/output/ (non-empty, safe paths).
4. Delivered output image(s) are valid, non-empty, and aspect-ratio consistent.
5. Language-variant exclusivity: flags extra unrequested language image files.
6. Label verification completeness, honesty (observed_text recorded, status matches actual pass/fail).
7. Non-target preservation metrics & zero leaked secrets in text outputs.

Python 3.9+ stdlib only. Exit codes: 0=pass, 2=warnings (with --strict -> 1), 1=blocking errors.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from contract_io import parse_output_contract, read_json, scan_for_secrets
from env_discover import IMAGE_EXTS, probe_image_metadata

_LANG_FILENAME_MARKERS = {
    "zh": re.compile(r"(?:^|[_\-.])(zh|cn|chinese|中文)(?:[_\-.]|$)", re.IGNORECASE),
    "en": re.compile(r"(?:^|[_\-.])(en|eng|english|英文)(?:[_\-.]|$)", re.IGNORECASE),
    "bilingual": re.compile(r"(?:^|[_\-.])(bilingual|zh[_\-]?en|en[_\-]?zh|双语)(?:[_\-.]|$)", re.IGNORECASE),
}


def _check_type(val: Any, spec: Dict[str, Any]) -> Optional[str]:
    t = str(spec.get("type", "")).lower()
    if not t:
        return None
    if t == "string" and not isinstance(val, str):
        return f"expected string, got {type(val).__name__}"
    if t == "array" and not isinstance(val, list):
        return f"expected array, got {type(val).__name__}"
    if t == "object" and not isinstance(val, dict):
        return f"expected object, got {type(val).__name__}"
    if t == "boolean" and not isinstance(val, bool):
        return f"expected boolean, got {type(val).__name__}"
    if t == "integer" and (not isinstance(val, int) or isinstance(val, bool)):
        return f"expected integer, got {type(val).__name__}"
    if t == "number" and (not isinstance(val, (int, float)) or isinstance(val, bool)):
        return f"expected number, got {type(val).__name__}"
    enum = spec.get("enum")
    if isinstance(enum, list) and val not in enum:
        return f"value {val!r} not in allowed enum {enum!r}"
    return None


def _safe_under(root: Path, rel_or_abs: str) -> Optional[Path]:
    try:
        p = Path(rel_or_abs)
        target = p.resolve() if p.is_absolute() else (root / p).resolve()
        r = root.resolve()
        if target != r and os.path.commonpath([str(r), str(target)]) == str(r):
            return target
    except Exception:
        pass
    return None


def verify(
    case_path: Path,
    out_dir: Path,
    plan_path: Optional[Path] = None,
    orig_image_path: Optional[Path] = None,
) -> Dict[str, Any]:
    errors: List[str] = []
    warnings: List[str] = []
    checks: Dict[str, Any] = {}

    if not case_path.is_file():
        return {"passed": False, "errors": [f"case.json not found: {case_path}"], "warnings": [], "checks": {}}
    case = read_json(case_path)
    expected_case_id = str(case.get("case_id", ""))
    specs, req_artifacts, add_allowed = parse_output_contract(case)

    result_path = out_dir / "result.json"
    if not result_path.is_file():
        errors.append(f"Missing required result.json at {result_path}")
        return {"passed": False, "errors": errors, "warnings": warnings, "checks": checks}

    try:
        raw_result_text = result_path.read_text(encoding="utf-8-sig")
        result = json.loads(raw_result_text)
    except Exception as e:
        errors.append(f"Invalid JSON in result.json: {e}")
        return {"passed": False, "errors": errors, "warnings": warnings, "checks": checks}

    # 1. case_id & output_contract check
    if expected_case_id and str(result.get("case_id", "")) != expected_case_id:
        errors.append(f"case_id mismatch: expected {expected_case_id!r}, got {result.get('case_id')!r}")

    missing_fields = []
    type_errors = []
    for fname, fspec in specs.items():
        if fname not in result or result[fname] is None:
            missing_fields.append(fname)
            continue
        terr = _check_type(result[fname], fspec)
        if terr:
            type_errors.append(f"{fname}: {terr}")
        # If field is declared as file/path, verify file exists
        ft = str(fspec.get("type", "")).lower()
        if ft in ("file", "path", "file-path", "filepath", "artifact", "image", "image_path"):
            v = str(result[fname])
            tpath = _safe_under(out_dir, v)
            if not v or tpath is None or not tpath.is_file() or tpath.stat().st_size == 0:
                errors.append(f"Contract file field '{fname}' points to missing/empty file: {v!r}")

    if missing_fields:
        errors.append(f"Missing required output_contract fields in result.json: {missing_fields}")
    if type_errors:
        errors.append(f"output_contract type/enum violations: {type_errors}")

    if not add_allowed:
        allowed_keys = set(specs.keys()) | {"case_id"}
        extra_keys = sorted(set(result.keys()) - allowed_keys)
        if extra_keys:
            errors.append(f"additionalProperties=false violated by extra keys in result.json: {extra_keys}")

    # 2. Required artifacts existence check
    for rel in req_artifacts:
        tp = _safe_under(out_dir, rel)
        if tp is None or not tp.is_file() or tp.stat().st_size == 0:
            errors.append(f"Missing or empty required artifact: {rel!r}")

    # 3. Output images validation & language-variant exclusivity check
    out_images = [p for p in sorted(out_dir.rglob("*")) if p.is_file() and p.suffix.lower() in IMAGE_EXTS]
    checks["output_images_found"] = [str(p.relative_to(out_dir)).replace("\\", "/") for p in out_images]

    if not out_images:
        errors.append("No generated output image found in output directory.")

    orig_meta = probe_image_metadata(orig_image_path) if (orig_image_path and orig_image_path.is_file()) else None
    image_reports = []
    for img_p in out_images:
        meta = probe_image_metadata(img_p)
        image_reports.append({
            "file": str(img_p.relative_to(out_dir)).replace("\\", "/"),
            "width": meta["width"],
            "height": meta["height"],
            "format": meta["format"],
            "size_bytes": meta["size_bytes"],
        })
        if not meta["width"] or not meta["height"]:
            errors.append(f"Output image has unreadable/zero dimensions: {img_p.name}")
        if orig_meta and orig_meta["aspect_ratio"] and meta["aspect_ratio"]:
            ar_delta = abs(orig_meta["aspect_ratio"] - meta["aspect_ratio"])
            if ar_delta > 0.03:
                warnings.append(
                    f"Aspect ratio drift on {img_p.name}: orig={orig_meta['aspect_ratio']}, out={meta['aspect_ratio']} (delta={ar_delta:.4f})"
                )
    checks["image_reports"] = image_reports

    # Language exclusivity check against plan / result
    plan = read_json(plan_path) if (plan_path and plan_path.is_file()) else None
    target_lang = str((plan or {}).get("target_language") or result.get("target_language") or "").lower()
    if target_lang in ("en", "zh", "bilingual", "zh-en", "en-zh") and len(out_images) > 1 and len(req_artifacts) <= 1:
        warnings.append(
            f"Multiple output images ({len(out_images)}) present for single target_language='{target_lang}'; "
            "ensure no unrequested extra language version was left in /app/output."
        )
    if target_lang == "en":
        for img_p in out_images:
            if _LANG_FILENAME_MARKERS["zh"].search(img_p.stem) or _LANG_FILENAME_MARKERS["bilingual"].search(img_p.stem):
                errors.append(f"Unrequested non-English language variant filename in output for target_language='en': {img_p.name}")
    elif target_lang == "zh":
        for img_p in out_images:
            if _LANG_FILENAME_MARKERS["bilingual"].search(img_p.stem) or _LANG_FILENAME_MARKERS["en"].search(img_p.stem):
                warnings.append(f"Output filename suggests non-Chinese variant for target_language='zh': {img_p.name}")

    # 4. Label verification report audit & honesty consistency check
    ver_json = out_dir / "label_verification.json"
    if not ver_json.is_file():
        # Check if contract points to a custom verification file path
        for cand_key in ("label_verification_json", "label_verification", "label_check_path"):
            v = result.get(cand_key)
            if isinstance(v, str) and v.endswith(".json"):
                tp = _safe_under(out_dir, v)
                if tp and tp.is_file():
                    ver_json = tp
                    break

    if ver_json.is_file():
        ver = read_json(ver_json)
        s = ver.get("summary", {})
        checks["label_verification_summary"] = s
        if plan:
            expected_ids = {str(l["id"]) for l in plan.get("labels", [])}
            actual_ids = {str(l["id"]) for l in ver.get("labels", [])}
            missing_lids = sorted(expected_ids - actual_ids)
            if missing_lids:
                errors.append(f"label_verification missing planned labels: {missing_lids}")
        if s.get("unverified_ids"):
            warnings.append(f"Unverified labels remain in label_verification: {s['unverified_ids']}")
        if s.get("failed_ids"):
            warnings.append(f"Failed labels remain in label_verification: {s['failed_ids']}")
            if str(result.get("status", "")).lower() == "completed":
                errors.append(
                    "HONESTY_CONFLICT: result.json claims status='completed' while label_verification reports failed labels."
                )
        if s.get("all_passed") is False and result.get("all_passed") is True:
            errors.append("HONESTY_CONFLICT: result.json claims all_passed=true while label_verification says false.")
        if s.get("non_target_global_ok") is False:
            warnings.append("Non-target pixel drift exceeded threshold in diff_metrics; confirm visual fidelity.")
    else:
        warnings.append("No label_verification.json found in output directory (verify if contract requires a custom report name).")

    # 5. Secret / credential leak scan across all text files in output directory
    for p in sorted(out_dir.rglob("*")):
        if p.is_file() and p.suffix.lower() in (".json", ".md", ".txt", ".yaml", ".yml", ".csv", ".log"):
            try:
                txt = p.read_text(encoding="utf-8-sig", errors="ignore")
                hits = scan_for_secrets(txt)
                if hits:
                    errors.append(f"Potential credential/secret leaked in {p.name}: {hits}")
            except Exception:
                pass

    return {
        "passed": len(errors) == 0,
        "error_count": len(errors),
        "warning_count": len(warnings),
        "errors": errors,
        "warnings": warnings,
        "checks": checks,
    }


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="Verify G04 output directory against case.json contract and quality rules.")
    ap.add_argument("--case", required=True, help="Path to /input/case.json")
    ap.add_argument("--output-dir", required=True, help="Path to /app/output")
    ap.add_argument("--plan", default="", help="Optional path to /app/work/label_plan.json")
    ap.add_argument("--orig-image", default="", help="Optional path to original input image for aspect-ratio check")
    ap.add_argument("--strict", action="store_true", help="Treat warnings as exit code 1")
    args = ap.parse_args(argv)

    rep = verify(
        Path(args.case),
        Path(args.output_dir),
        Path(args.plan) if args.plan else None,
        Path(args.orig_image) if args.orig_image else None,
    )
    print(json.dumps(rep, ensure_ascii=False, indent=2))
    if rep["error_count"] > 0:
        return 1
    if rep["warning_count"] > 0:
        return 1 if args.strict else 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
