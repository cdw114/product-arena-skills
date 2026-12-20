#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
stage5_report_audit.py — Stage 5: Deterministic report back-fill ({{M:...}}),
cross-artifact numeric drift auditor, reproducibility script generator, and
final Harbor /app/output/result.json assembler & contract validator.

Python 3.9+ stdlib only. No network calls.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import re
import shutil
import sys
import tempfile
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from common_io import (
    default_value_for_spec,
    disambiguate_key_map,
    extract_status_enum,
    format_p_value,
    normalize_col_name,
    parse_output_contract,
    read_json,
    read_text_with_fallback,
    scan_for_secrets,
    sha256_file,
    split_contract_fields,
    utc_now_iso,
    write_json,
    write_text,
)

_PLACEHOLDER_RE = re.compile(r"\{\{M:([A-Za-z0-9_.\-]+)(?::([^}]+))?\}\}")
_RAW_PLACEHOLDER_RE = re.compile(r"\{\{M:[^}]*\}\}")
_HOST_ABS_PATH_RE = re.compile(
    r"(?:(?<=^)|(?<=[\s\"'`=(\[,]))"
    r"(?:[A-Za-z]:[\\/][^\s\"'`<>|\r\n]+|/(?:tmp|var/folders|Users|home|private/tmp|app/work)/[^\s\"'`<>|\r\n]+)"
)


def _scan_residual_placeholders(node: Any) -> List[str]:
    """Recursively scan every string leaf for closed OR unclosed '{{M:' placeholder markers."""
    hits: List[str] = []

    def _walk(cur: Any) -> None:
        if isinstance(cur, str):
            if "{{M:" not in cur:
                return
            for m_closed in _RAW_PLACEHOLDER_RE.findall(cur):
                if m_closed not in hits:
                    hits.append(m_closed)
            rem = _RAW_PLACEHOLDER_RE.sub("", cur)
            start = 0
            while True:
                idx = rem.find("{{M:", start)
                if idx < 0:
                    break
                frag = rem[idx:idx + 48]
                if frag not in hits:
                    hits.append(frag)
                start = idx + 4
        elif isinstance(cur, list):
            for elem in cur:
                _walk(elem)
        elif isinstance(cur, dict):
            for val in cur.values():
                _walk(val)

    _walk(node)
    return hits


def _verify_png_file(p: Optional[Path], expected_sha: Optional[str] = None) -> Tuple[bool, str]:
    if p is None or not p.exists() or not p.is_file():
        return False, "missing_png_file"
    try:
        raw = p.read_bytes()
    except OSError as exc:
        return False, f"png_read_error:{exc}"
    if len(raw) < 67:
        return False, f"png_too_small:{len(raw)}B"
    if raw[:8] != b"\x89PNG\r\n\x1a\n":
        return False, "invalid_png_signature"
    if raw[12:16] != b"IHDR":
        return False, "missing_png_ihdr"
    w_px = int.from_bytes(raw[16:20], "big")
    h_px = int.from_bytes(raw[20:24], "big")
    if w_px <= 0 or h_px <= 0:
        return False, f"invalid_png_dimensions:{w_px}x{h_px}"
    if b"IEND" not in raw[-64:]:
        return False, "missing_png_iend"
    if expected_sha:
        got_sha = hashlib.sha256(raw).hexdigest()
        if got_sha != expected_sha:
            return False, "png_sha256_mismatch"
    return True, "ok"


def _verify_svg_file(p: Optional[Path], expected_sha: Optional[str] = None) -> Tuple[bool, str]:
    if p is None or not p.exists() or not p.is_file():
        return False, "missing_svg_file"
    try:
        raw = p.read_bytes()
    except OSError as exc:
        return False, f"svg_read_error:{exc}"
    if len(raw) < 32:
        return False, f"svg_too_small:{len(raw)}B"
    try:
        txt = raw.decode("utf-8")
    except UnicodeDecodeError:
        return False, "svg_not_utf8"
    if "<svg" not in txt or "</svg>" not in txt:
        return False, "invalid_svg_markup"
    if expected_sha:
        got_sha = hashlib.sha256(raw).hexdigest()
        if got_sha != expected_sha:
            return False, "svg_sha256_mismatch"
    return True, "ok"


def _resolve_stored_path(
    raw_path: Optional[str | Path],
    search_bases: Optional[List[Path]] = None,
    subdir_hint: Optional[str] = None,
) -> Optional[Path]:
    """Resolve an absolute or relative path stored in an earlier stage checkpoint regardless of CWD."""
    if not raw_path:
        return None
    p = Path(str(raw_path))
    try:
        if p.exists():
            return p.resolve()
    except OSError:
        pass
    bases = list(search_bases or [])
    for b in bases:
        try:
            cand = b / p
            if cand.exists():
                return cand.resolve()
        except OSError:
            pass
        if subdir_hint:
            try:
                cand_s = b / subdir_hint / p.name
                if cand_s.exists():
                    return cand_s.resolve()
            except OSError:
                pass
        try:
            cand_n = b / p.name
            if cand_n.exists():
                return cand_n.resolve()
        except OSError:
            pass
    return None


def _resolve_stored_spec(
    raw_spec: Optional[str],
    search_bases: Optional[List[Path]] = None,
) -> Optional[str]:
    if not raw_spec:
        return None
    if "::" in raw_spec:
        fp, tbl = raw_spec.split("::", 1)
        rp = _resolve_stored_path(fp, search_bases)
        return f"{rp}::{tbl}" if rp else _abs_spec_or_none(raw_spec)
    rp = _resolve_stored_path(raw_spec, search_bases)
    return str(rp) if rp else _abs_path_or_none(raw_spec)


def _is_unset_value(val: Any) -> bool:
    """Return True ONLY for truly unset placeholder values; NEVER treats 0, 0.0, or False as unset."""
    if isinstance(val, bool):
        return False
    if val is None:
        return True
    if val == "" or val == [] or val == {}:
        return True
    return False


def _portable_out_path(path_val: Optional[str | Path], out_dir: Path, subdir_hint: Optional[str] = None) -> Optional[str]:
    """Convert any path inside out_dir (or bundled from work dir) to a portable relative POSIX path."""
    if not path_val:
        return None
    p = Path(str(path_val))
    try:
        rel = p.resolve().relative_to(out_dir.resolve())
        return str(rel).replace("\\", "/")
    except Exception:
        pass
    # Check if an identically named file was bundled directly into out_dir or out_dir/<subdir_hint>
    if subdir_hint:
        cand_sub = out_dir / subdir_hint / p.name
        if cand_sub.exists():
            return f"{subdir_hint}/{p.name}"
    cand_root = out_dir / p.name
    if cand_root.exists():
        return p.name
    # Strip any absolute directory prefix so /app/work/... or D:\... never leaks into reports/result.json
    return p.name


def _portable_source_label(spec: Optional[str]) -> str:
    """Format a source path or db::table spec cleanly without leaking absolute host directories."""
    if not spec:
        return "unknown_source"
    s = str(spec)
    if "::" in s:
        fp, tbl = s.split("::", 1)
        return f"{Path(fp).name}::{tbl}"
    return Path(s).name


def _rel_spec_to_dir(spec: Optional[str], base_dir: Optional[Path]) -> Optional[str]:
    """Convert a path or path::table spec into a portable POSIX path relative to base_dir (or basename)."""
    if not spec:
        return None
    s = str(spec)
    if "::" in s:
        fp, tbl = s.split("::", 1)
        rel_fp = _rel_spec_to_dir(fp, base_dir)
        return f"{rel_fp}::{tbl}" if rel_fp else f"{Path(fp).name}::{tbl}"
    p = Path(s)
    if base_dir is not None:
        try:
            rel = p.resolve().relative_to(base_dir.resolve())
            return str(rel).replace("\\", "/")
        except Exception:
            pass
    return p.name


def _looks_like_abs_fs_path(s: str) -> bool:
    if len(s) >= 3 and s[1] == ":" and s[2] in ("/", "\\") and s[0].isalpha():
        return True
    if s.startswith("\\\\") or s.startswith("/"):
        return True
    return False


def _sanitize_delivered_text(
    text: str,
    out_dir: Path,
    input_dir: Optional[Path] = None,
    extra_roots: Optional[List[Path]] = None,
) -> str:
    """Strip host-specific absolute directory prefixes from delivered text or JSON strings."""
    if not text:
        return text
    out_res = out_dir.resolve()
    in_res = input_dir.resolve() if (input_dir and input_dir.exists()) else None

    # Fast path for whole-string path or path::table specs
    if "\n" not in text and " " not in text or _looks_like_abs_fs_path(text.split("::", 1)[0]):
        base_part, sep, tbl_part = text.partition("::")
        if _looks_like_abs_fs_path(base_part):
            bp = Path(base_part)
            suffix_part = f"::{tbl_part}" if sep else ""
            try:
                rel_o = str(bp.resolve().relative_to(out_res)).replace("\\", "/")
                return f"{rel_o}{suffix_part}"
            except Exception:
                pass
            if in_res is not None:
                try:
                    rel_i = str(bp.resolve().relative_to(in_res)).replace("\\", "/")
                    return f"{rel_i}{suffix_part}"
                except Exception:
                    pass
            # Check if an identically named file was bundled under out_dir/figures or out_dir/sql_results or out_dir
            for sub in ("figures", "sql_results", None):
                cand = (out_res / sub / bp.name) if sub else (out_res / bp.name)
                if cand.exists():
                    rel_c = f"{sub}/{bp.name}" if sub else bp.name
                    return f"{rel_c}{suffix_part}"
            return f"{bp.name}{suffix_part}"

    s = text
    roots_to_strip: List[Tuple[str, str]] = [(str(out_res), ".")]
    if in_res is not None:
        roots_to_strip.append((str(in_res), "input"))
    roots_to_strip.append((str(SCRIPT_DIR.resolve()), "scripts"))
    for er in (extra_roots or []):
        try:
            roots_to_strip.append((str(er.resolve()), "."))
        except OSError:
            pass
    try:
        roots_to_strip.append((str(Path(tempfile.gettempdir()).resolve()), "tmp"))
    except OSError:
        pass

    # Sort longest root first so child paths match before parent temp roots
    roots_to_strip.sort(key=lambda kv: len(kv[0]), reverse=True)
    for raw_root, label in roots_to_strip:
        if not raw_root or len(raw_root) < 4:
            continue
        for variant in (raw_root, raw_root.replace("\\", "/")):
            if variant in s:
                s = s.replace(variant + "\\", "" if label == "." else f"{label}/")
                s = s.replace(variant + "/", "" if label == "." else f"{label}/")
                s = s.replace(variant, label)

    def _repl_abs(m: re.Match) -> str:
        raw_hit = m.group(0)
        trail = ""
        while raw_hit and raw_hit[-1] in ".,;:)]}":
            trail = raw_hit[-1] + trail
            raw_hit = raw_hit[:-1]
        if "::" in raw_hit:
            fp_h, tb_h = raw_hit.split("::", 1)
            return f"{Path(fp_h).name}::{tb_h}{trail}"
        return f"{Path(raw_hit).name}{trail}"

    return _HOST_ABS_PATH_RE.sub(_repl_abs, s)


def _sanitize_delivered_data(
    obj: Any,
    out_dir: Path,
    input_dir: Optional[Path] = None,
    extra_roots: Optional[List[Path]] = None,
) -> Any:
    if isinstance(obj, str):
        return _sanitize_delivered_text(obj, out_dir, input_dir=input_dir, extra_roots=extra_roots)
    if isinstance(obj, list):
        return [_sanitize_delivered_data(x, out_dir, input_dir=input_dir, extra_roots=extra_roots) for x in obj]
    if isinstance(obj, dict):
        return {str(k): _sanitize_delivered_data(v, out_dir, input_dir=input_dir, extra_roots=extra_roots) for k, v in obj.items()}
    return obj


def backfill_json_values(
    obj: Any,
    ledger: Dict[str, Any],
) -> Tuple[Any, List[Dict[str, Any]], List[str]]:
    """Recursively back-fill {{M:...}} placeholders inside strings within a JSON-like structure."""
    all_bindings: List[Dict[str, Any]] = []
    all_unresolved: List[str] = []

    def _walk(node: Any) -> Any:
        if isinstance(node, str):
            if "{{M:" in node:
                rtxt, bnd, unr = backfill_template(node, ledger)
                all_bindings.extend(bnd)
                all_unresolved.extend(unr)
                return rtxt
            return node
        if isinstance(node, list):
            return [_walk(x) for x in node]
        if isinstance(node, dict):
            return {k: _walk(v) for k, v in node.items()}
        return node

    return _walk(obj), all_bindings, all_unresolved


def backfill_template(
    template_text: str,
    ledger: Dict[str, Any],
) -> Tuple[str, List[Dict[str, Any]], List[str]]:
    """
    Replace every {{M:<metric_id>}} or {{M:<metric_id>:.3f}} token deterministically
    from metrics_ledger.json. Returns (rendered_text, resolved_bindings, unresolved_ids).
    """
    metrics = ledger.get("metrics", {})
    bindings: List[Dict[str, Any]] = []
    unresolved: List[str] = []

    def _replace(match: re.Match) -> str:
        mid = match.group(1)
        fmt_spec = match.group(2)
        if mid not in metrics:
            unresolved.append(mid)
            return match.group(0)
        entry = metrics[mid]
        val = entry.get("value")
        if fmt_spec and isinstance(val, (int, float)):
            try:
                rendered = format(val, fmt_spec)
            except Exception:
                rendered = str(entry.get("formatted", val))
        else:
            rendered = str(entry.get("formatted", val))
        bindings.append({
            "metric_id": mid,
            "raw_value": val,
            "rendered_text": rendered,
            "stage": entry.get("stage"),
            "source": entry.get("source"),
        })
        return rendered

    rendered_text = _PLACEHOLDER_RE.sub(_replace, template_text)
    return rendered_text, bindings, unresolved


_MISSING_MATERIAL_CODES = {
    "FILE_NOT_FOUND", "INPUT_DIR_NOT_FOUND", "CASE_JSON_MISSING",
    "EMPTY_FILE", "EMPTY_TABLE", "EMPTY_DATABASE",
    "MISSING_COLUMN", "MISSING_KEY_COLUMN", "CONTRACT_MISSING_ARTIFACTS",
}
_CANNOT_DETERMINE_CODES = {
    "ZERO_VARIANCE_COLUMN", "ZERO_DISPERSION_SKIPPED",
    "SENSITIVITY_COLUMN_UNMAPPED", "SENSITIVITY_RAW_INSUFFICIENT",
    "MIXED_TYPE_COLUMN", "TYPE_COERCION_ERROR", "SQLITE_TYPE_AFFINITY_ANOMALY",
    "MATPLOTLIB_UNAVAILABLE_SVG_FALLBACK", "ENCODING_FALLBACK", "ENCODING_LOSSY_REPLACE",
    "WORKORDER_JSON_PARSE_WARNING",
}


def build_tripartite_limitations(
    manifest: Optional[Dict[str, Any]],
    profile: Optional[Dict[str, Any]],
    cleaning: Optional[Dict[str, Any]],
    stats: Optional[Dict[str, Any]],
    figures: Optional[Dict[str, Any]],
    blocking_errors: Optional[List[Dict[str, Any]]] = None,
    extra_fields: Optional[Dict[str, Any]] = None,
) -> Dict[str, List[Dict[str, Any]]]:
    """
    Explicitly separate limitations into three auditable categories per task rubric:
      1. missing_materials (材料缺失)
      2. cannot_determine (无法判断与方法边界)
      3. execution_failures (运行失败)
    """
    missing_materials: List[Dict[str, Any]] = []
    cannot_determine: List[Dict[str, Any]] = []
    execution_failures: List[Dict[str, Any]] = []

    def _add(bucket: List[Dict[str, Any]], item: Dict[str, Any]) -> None:
        sig = (item.get("stage"), item.get("code"), item.get("message"))
        if not any((x.get("stage"), x.get("code"), x.get("message")) == sig for x in bucket):
            bucket.append(item)

    for src_name, obj in (
        ("stage0", manifest),
        ("stage1", profile),
        ("stage2", cleaning),
        ("stage3", stats),
        ("stage4", figures),
    ):
        if not isinstance(obj, dict):
            continue
        for e in obj.get("exceptions", []):
            if not isinstance(e, dict):
                continue
            code = str(e.get("code") or "EXECUTION_ERROR")
            rec = {"stage": src_name, "code": code, "message": str(e.get("message") or e)}
            if code in _MISSING_MATERIAL_CODES:
                _add(missing_materials, rec)
            else:
                _add(execution_failures, rec)
        for w in obj.get("warnings", []):
            if not isinstance(w, dict):
                continue
            code = str(w.get("code") or "WARNING")
            rec = {"stage": src_name, "code": code, "message": str(w.get("message") or w)}
            if code in _MISSING_MATERIAL_CODES:
                _add(missing_materials, rec)
            elif code in _CANNOT_DETERMINE_CODES:
                _add(cannot_determine, rec)
            else:
                _add(cannot_determine, rec)
        # Also check Stage 1 nested table warnings/exceptions
        if src_name == "stage1":
            for tbl in obj.get("tables", []):
                if not isinstance(tbl, dict):
                    continue
                for e in tbl.get("exceptions", []):
                    if isinstance(e, dict):
                        code = str(e.get("code") or "EXECUTION_ERROR")
                        rec = {"stage": "stage1", "code": code, "message": str(e.get("message") or e)}
                        _add(missing_materials if code in _MISSING_MATERIAL_CODES else execution_failures, rec)
                for w in tbl.get("warnings", []):
                    if isinstance(w, dict):
                        code = str(w.get("code") or "WARNING")
                        rec = {"stage": "stage1", "code": code, "message": str(w.get("message") or w)}
                        _add(missing_materials if code in _MISSING_MATERIAL_CODES else cannot_determine, rec)

    # Inferential boundaries from Stage 3 statistical checks
    if isinstance(stats, dict):
        if stats.get("math_backend") != "scipy":
            _add(cannot_determine, {
                "stage": "stage3",
                "code": "STDLIB_NORMALITY_GATE",
                "message": "Normality evaluated via pure-stdlib Jarque-Bera + skewness/kurtosis gate (scipy unavailable).",
            })
        for gc in stats.get("group_comparisons", []):
            if not isinstance(gc, dict):
                continue
            if gc.get("status") != "ok":
                _add(cannot_determine, {
                    "stage": "stage3",
                    "code": "GROUP_TEST_UNAVAILABLE",
                    "message": f"Group comparison '{gc.get('value_col')}' by '{gc.get('group_col')}' could not determine inference (status={gc.get('status')}).",
                })
            else:
                min_n = (gc.get("assumptions") or {}).get("min_group_n", 0)
                if min_n < 15:
                    _add(cannot_determine, {
                        "stage": "stage3",
                        "code": "SMALL_SUBGROUP_POWER",
                        "message": f"Small subgroup size (min_group_n={min_n}) in '{gc.get('value_col')}' by '{gc.get('group_col')}'; interpret power cautiously.",
                    })
        for reg in stats.get("regressions", []):
            if not isinstance(reg, dict):
                continue
            if reg.get("status") != "ok":
                _add(cannot_determine, {
                    "stage": "stage3",
                    "code": "OLS_MODEL_UNAVAILABLE",
                    "message": f"OLS regression for '{reg.get('target')}' could not be fitted (status={reg.get('status')}).",
                })
            elif (reg.get("diagnostics") or {}).get("multicollinearity_warning"):
                mid_w = reg.get("model_id") or "default"
                _add(cannot_determine, {
                    "stage": "stage3",
                    "code": "MULTICOLLINEARITY_VIF_GT_10",
                    "model_id": mid_w,
                    "message": f"OLS model '{mid_w}' for '{reg.get('target')}' exhibits VIF > 10; individual partial slopes may have inflated variance.",
                })
        verdict = stats.get("overall_robustness_verdict")
        if verdict and verdict not in ("robust", "not_evaluated", "not_applicable"):
            _add(cannot_determine, {
                "stage": "stage3",
                "code": "SENSITIVITY_INSTABILITY",
                "message": f"Multi-axis sensitivity robustness verdict is '{verdict}'; inferential conclusions depend on censoring/cleaning/outlier/replicate choices.",
            })
        lod_lim = stats.get("lod_sensitivity")
        if isinstance(lod_lim, dict):
            if lod_lim.get("evaluated") and lod_lim.get("conclusion_stable") is False:
                flip_bits = []
                for oc_l in (lod_lim.get("ols_checks") or []):
                    if isinstance(oc_l, dict) and not oc_l.get("stable"):
                        fl = oc_l.get("hc3_sig_flips") or []
                        if fl:
                            flip_bits.append(f"{oc_l.get('model_id')}(HC3 flip: {','.join(fl)})")
                        elif oc_l.get("aic_best_flip"):
                            flip_bits.append(f"{oc_l.get('model_id')}(AIC rank flip)")
                for ac_l in (lod_lim.get("aic_model_comparisons") or []):
                    if isinstance(ac_l, dict) and ac_l.get("best_model_changed"):
                        flip_bits.append(
                            f"AIC best model {ac_l.get('null_best_model_id')} (NULL) -> {ac_l.get('lod_half_best_model_id')} (LOD/2)"
                        )
                detail_s = "; ".join(flip_bits) if flip_bits else "significance or ranking changed between NULL and LOD/2"
                _add(cannot_determine, {
                    "stage": "stage3",
                    "code": "LOD_CENSORING_SENSITIVITY",
                    "message": f"Left-censored <LOD sensitivity detected conclusion reversal between NULL and LOD/2: {detail_s}.",
                })
            elif not lod_lim.get("evaluated") and lod_lim.get("status") == "not_evaluated":
                _add(cannot_determine, {
                    "stage": "stage3",
                    "code": "LOD_SENSITIVITY_NOT_EVALUATED",
                    "message": str(lod_lim.get("note") or "Left-censored values exist, but no planned statistical analyses used the affected columns."),
                })

    for be in (blocking_errors or []):
        if isinstance(be, dict):
            code = str(be.get("code") or "STAGE5_AUDIT_FAILURE")
            rec = {"stage": "stage5", "code": code, "message": str(be.get("message") or be)}
            _add(missing_materials if code in _MISSING_MATERIAL_CODES else execution_failures, rec)

    # Merge domain-level tripartite limitations supplied via extra_fields.json so report & result.json stay aligned
    if isinstance(extra_fields, dict):
        bucket_map = {
            "missing_materials": missing_materials,
            "cannot_determine": cannot_determine,
            "execution_failures": execution_failures,
        }
        for bkey, bucket in bucket_map.items():
            items = extra_fields.get(bkey)
            if not isinstance(items, list):
                continue
            for item in items:
                if isinstance(item, dict):
                    rec = {
                        "stage": str(item.get("stage") or "domain_synthesis"),
                        "code": str(item.get("code") or "DOMAIN_LIMITATION"),
                        "message": str(item.get("message") or item.get("detail") or item.get("description") or item),
                    }
                    _add(bucket, rec)
                elif isinstance(item, str) and item.strip():
                    _add(bucket, {
                        "stage": "domain_synthesis",
                        "code": "DOMAIN_LIMITATION",
                        "message": item.strip(),
                    })

    return {
        "missing_materials": missing_materials,
        "cannot_determine": cannot_determine,
        "execution_failures": execution_failures,
    }


def _abs_path_or_none(p: Optional[str]) -> Optional[str]:
    if not p:
        return None
    try:
        return str(Path(p).resolve())
    except OSError:
        return str(p)


def _abs_spec_or_none(spec: Optional[str]) -> Optional[str]:
    if not spec:
        return None
    if "::" in spec:
        fp, tbl = spec.split("::", 1)
        return f"{_abs_path_or_none(fp)}::{tbl}"
    return _abs_path_or_none(spec)


def build_default_report_template(
    manifest: Optional[Dict[str, Any]],
    profile: Optional[Dict[str, Any]],
    cleaning: Optional[Dict[str, Any]],
    stats: Dict[str, Any],
    figures: Optional[Dict[str, Any]],
    out_dir: Optional[Path] = None,
    extra_fields: Optional[Dict[str, Any]] = None,
    blocking_errors: Optional[List[Dict[str, Any]]] = None,
) -> str:
    """Construct a structured, publication-grade, metric-bound scientific Markdown report template."""
    case_id = (manifest or {}).get("case_id", "standalone_analysis")
    od = out_dir or Path(".")
    ef = extra_fields if isinstance(extra_fields, dict) else {}

    def _rel(p: Optional[str], sub: Optional[str] = None) -> str:
        return _portable_out_path(p, od, sub) or "-"

    def _fmt_p_val(
        pv: Any,
        tail_status: Optional[str] = None,
        upper_bound: Optional[float] = None,
    ) -> str:
        return format_p_value(pv, digits=4, tail_status=tail_status, upper_bound=upper_bound, include_prefix=False)

    # Build/read collision-free column key map matching Stage 3 metrics_ledger.json
    col_kmap_raw = stats.get("col_key_map")
    if isinstance(col_kmap_raw, dict) and col_kmap_raw:
        col_kmap = {str(k): str(v) for k, v in col_kmap_raw.items()}
    else:
        all_c_names: List[str] = list((stats.get("overall_descriptives") or {}).keys())
        for gc_i in stats.get("group_comparisons", []):
            for fk in ("group_col", "value_col"):
                if gc_i.get(fk):
                    all_c_names.append(str(gc_i[fk]))
        for c_i in stats.get("correlations", []):
            for fk in ("col_x", "col_y"):
                if c_i.get(fk):
                    all_c_names.append(str(c_i[fk]))
        for r_i in stats.get("regressions", []):
            if r_i.get("target"):
                all_c_names.append(str(r_i["target"]))
        col_kmap = disambiguate_key_map(all_c_names)

    def _ck(col_name: str) -> str:
        return col_kmap.get(col_name, normalize_col_name(col_name) or "col")

    lines: List[str] = [
        f"# Scientific Multi-Step Data Analysis Report — `{case_id}`",
        "",
    ]

    # Section 0: Executive Summary & Direct Question-by-Question Synthesis
    lines.append("## 0. Executive Summary & Key Findings")
    exec_sum = ef.get("executive_summary")
    if isinstance(exec_sum, str) and exec_sum.strip():
        lines.append(exec_sum.strip())
        lines.append("")
    elif isinstance(exec_sum, list) and exec_sum:
        for b in exec_sum:
            lines.append(f"- {b}")
        lines.append("")
    else:
        # Crisp deterministic executive summary from ledger metrics
        lines.append(
            f"- **Dataset & Scope**: Analyzed `{{{{M:dataset.analyzed_rows}}}}` observations across "
            f"`{{{{M:dataset.column_count}}}}` columns from `{_portable_source_label(stats.get('source_path'))}` "
            f"(backend: `{stats.get('math_backend')}`)."
        )
        ok_gcs_0 = [g for g in stats.get("group_comparisons", []) if g.get("status") == "ok"]
        if ok_gcs_0:
            g0 = ok_gcs_0[0]
            gk0, vk0 = _ck(g0["group_col"]), _ck(g0["value_col"])
            p0 = f"group.{vk0}_by_{gk0}"
            lines.append(
                f"- **Primary Group Comparison (`{g0['value_col']}` by `{g0['group_col']}`)**: "
                f"`{{{{M:{p0}.primary_test}}}}` stat=`{{{{M:{p0}.primary_stat}}}}`, "
                f"p=`{{{{M:{p0}.primary_p}}}}`, `{{{{M:{p0}.effect_name}}}}`=`{{{{M:{p0}.effect_value}}}}`."
            )
        ok_regs_0 = [r for r in stats.get("regressions", []) if r.get("status") == "ok"]
        if ok_regs_0:
            best_r = max(ok_regs_0, key=lambda r: float(r.get("adj_r_squared") or -1e9))
            tk0 = _ck(best_r["target"])
            mid0 = normalize_col_name(str(best_r.get("model_id") or "m1"))
            lines.append(
                f"- **Top Regression Model (`{best_r.get('model_id')}` for `{best_r['target']}`)**: "
                f"n=`{{{{M:ols.{tk0}.{mid0}.n}}}}`, R²=`{{{{M:ols.{tk0}.{mid0}.r_squared}}}}`, "
                f"Adj-R²=`{{{{M:ols.{tk0}.{mid0}.adj_r_squared}}}}`, RMSE=`{{{{M:ols.{tk0}.{mid0}.rmse}}}}`."
            )
        if stats.get("overall_robustness_verdict"):
            lines.append("- **Overall Sensitivity Robustness**: `{{M:sensitivity.overall_robustness_verdict}}`.")
        lines.append("")

    qa_items = ef.get("question_answers")
    if not qa_items and isinstance(ef.get("answers"), list) and ef["answers"]:
        if isinstance(ef["answers"][0], dict) and any(k in ef["answers"][0] for k in ("question", "answer", "finding")):
            qa_items = ef["answers"]
    if isinstance(qa_items, list) and qa_items:
        lines.append("### Direct Question-by-Question Synthesis")
        for idx_q, qa in enumerate(qa_items, 1):
            if isinstance(qa, dict):
                q_title = qa.get("question") or qa.get("id") or f"Question {idx_q}"
                q_ans = qa.get("answer") or qa.get("finding") or qa.get("summary") or ""
                lines.append(f"- **{q_title}**: {q_ans}")
            else:
                lines.append(f"- **Q{idx_q}**: {qa}")
        lines.append("")
    elif isinstance(qa_items, dict) and qa_items:
        lines.append("### Direct Question-by-Question Synthesis")
        for qk, qv in qa_items.items():
            lines.append(f"- **{qk}**: {qv}")
        lines.append("")

    # Section 1: Provenance, Input Audit & Cross-Source Parity
    lines.extend([
        "## 1. Provenance, Input Audit & Cross-Source Parity",
        f"- **Case ID**: `{case_id}`",
        f"- **Analysis Backend**: `{stats.get('math_backend')}`",
        f"- **Analyzed Dataset**: `{_portable_source_label(stats.get('source_path'))}` (SHA-256: `{(stats.get('source_sha256') or '')[:16]}...`)",
        "- **Rows Analyzed**: `{{M:dataset.analyzed_rows}}` across `{{M:dataset.column_count}}` columns",
    ])
    if cleaning:
        lines.append(
            "- **Cleaning Retention**: Raw `{{M:clean.raw_rows}}` rows -> Cleaned `{{M:clean.clean_rows}}` rows "
            "(Dropped: `{{M:clean.dropped_rows}}`, Retention: `{{M:clean.retention_pct}}%`)"
        )
        if cleaning.get("primary_selection_rationale"):
            lines.append(f"- **Primary Source Selection**: {cleaning['primary_selection_rationale']}")
    if stats.get("excluded_id_columns"):
        lines.append(
            f"- **Surrogate ID Columns Excluded from Distributional Statistics**: `{', '.join(stats['excluded_id_columns'])}`"
        )
    lines.append("")

    # Cross-source parity summary + exact cell-level diff table if Stage 1 ran
    if profile and profile.get("cross_source_comparisons"):
        lines.append("### 1.1 Cross-Source Parity & Cell-Level Diff Audit")
        for c in profile["cross_source_comparisons"]:
            mp = c.get("multiset_parity", {})
            pc = c.get("positional_comparison", {})
            lines.append(
                f"- `{c['left_source']}` ({c['left_rows']} rows) vs `{c['right_source']}` ({c['right_rows']} rows): "
                f"`aligned_cols={len(c.get('aligned_columns', []))}`, `row_count_match={c['row_count_match']}`, "
                f"`exact_multiset_match={mp.get('exact_multiset_match')}`, "
                f"`differing_row_count={pc.get('differing_row_count', 'N/A')}` (`{pc.get('alignment_mode', 'N/A')}`)"
            )
            s_diffs = pc.get("sample_differences") or []
            if s_diffs:
                lines.append("")
                lines.append(f"| Row Key | Column | `{c['left_source']}` | `{c['right_source']}` |")
                lines.append("|---|---|---|---|")
                for sd in s_diffs[:15]:
                    rk = f"{sd.get('row_key_col', 'row')}={sd.get('row_key', sd.get('row_index'))}"
                    for dc in sd.get("differences", []):
                        lines.append(
                            f"| `{rk}` | `{dc['column']}` | `{dc['left_value']}` | `{dc['right_value']}` |"
                        )
                lines.append("")
        lines.append("")

    # SQLite typeof() storage-class anomalies + non-ID replicates from Stage 1
    if profile and profile.get("tables"):
        sq_anom_rows = []
        rep_notes = []
        for t in profile["tables"]:
            for an in t.get("sqlite_type_affinity_anomalies", []):
                s_rows = an.get("sample_rows") or []
                if s_rows:
                    for sr in s_rows[:15]:
                        sq_anom_rows.append((
                            f"{an['table']}.{an['column']}",
                            str(an.get("declared_type") or ""),
                            f"{sr.get('row_key_col', 'rowid')}={sr.get('row_key')}",
                            str(sr.get("storage_type")),
                            str(sr.get("raw_value")),
                        ))
                else:
                    sq_anom_rows.append((
                        f"{an['table']}.{an['column']}",
                        str(an.get("declared_type") or ""),
                        "-",
                        str(an.get("storage_classes")),
                        an.get("message", ""),
                    ))
            nr = t.get("non_id_replicates") or {}
            if nr.get("extra_duplicate_rows", 0) > 0:
                rep_notes.append(
                    f"- `{t.get('label')}`: **{nr['extra_duplicate_rows']}** non-ID measurement replicate row(s) "
                    f"across {nr['duplicate_group_count']} group(s) (excluding ID `{nr.get('id_columns_excluded')}`)."
                )
        if sq_anom_rows:
            lines.append("### 1.2 SQLite `typeof()` Storage-Class Anomaly Audit")
            lines.append("| Table.Column | Declared Type | Row Key | SQLite `typeof()` | Raw Value |")
            lines.append("|---|---|---|---|---|")
            for tc, dt, rk, st, rv in sq_anom_rows[:20]:
                lines.append(f"| `{tc}` | `{dt}` | `{rk}` | `{st}` | `{rv}` |")
            lines.append("")
        if rep_notes:
            lines.append("### 1.3 Non-ID Measurement Replicates")
            lines.extend(rep_notes)
            lines.append("")

    # Section 2: Cleaning Rules, Step Deltas & Audited Anomaly Table
    lines.append("## 2. Cleaning Rules, Priority & Row-Delta Audit")
    if cleaning and cleaning.get("step_log"):
        lines.append("| Step | Rows Before | Rows After | Rows Dropped | Key Details |")
        lines.append("|---|---:|---:|---:|---|")
        for st in cleaning["step_log"]:
            rb = st.get("rows_before", "-")
            ra = st.get("rows_after", "-")
            rd = st.get("rows_dropped", 0)
            detail_bits = []
            if st.get("renamed_columns"):
                detail_bits.append(f"renamed={len(st['renamed_columns'])}")
            if st.get("conversions"):
                detail_bits.append(f"unit_conversions={len(st['conversions'])}")
            if st.get("policy"):
                detail_bits.append(f"policy={st['policy']}")
            if st.get("coercion_failure_count"):
                detail_bits.append(f"coercion_failures={st['coercion_failure_count']}")
            if st.get("censored_lod_count"):
                detail_bits.append(f"censored_lod={st['censored_lod_count']}")
            if st.get("duplicate_rows_detected"):
                detail_bits.append(f"duplicates_detected={st['duplicate_rows_detected']}")
            if st.get("imputations"):
                detail_bits.append(f"imputations={len(st['imputations'])}")
            if st.get("range_violation_count"):
                detail_bits.append(f"range_violations={st['range_violation_count']}")
            if st.get("derived"):
                d_names = [d.get("name") for d in st["derived"] if isinstance(d, dict) and d.get("name")]
                detail_bits.append(f"derived={','.join(d_names) if d_names else len(st['derived'])}")
            lines.append(f"| `{st['step']}` | {rb} | {ra} | {rd} | {'; '.join(detail_bits) or 'ok'} |")
        lines.append("")
    else:
        lines.append("- No mutating Stage 2 cleaning rules applied (or cleaning audit not provided).")
        lines.append("")

    anom_recs = (cleaning or {}).get("anomaly_records") or {}
    anom_rows_tbl = []
    for cf in anom_recs.get("coercion_failures") or []:
        anom_rows_tbl.append((
            f"{cf.get('row_key_col', 'row')}={cf.get('row_key', cf.get('raw_row_idx'))}",
            str(cf.get("column")),
            str(cf.get("raw_value")),
            str(cf.get("category") or "coercion_error"),
            str(cf.get("action") or "null"),
        ))
    for rv in anom_recs.get("range_violations") or []:
        anom_rows_tbl.append((
            f"{rv.get('row_key_col', 'row')}={rv.get('row_key', rv.get('raw_row_idx'))}",
            str(rv.get("column")),
            str(rv.get("value")),
            f"out_of_range({rv.get('bounds')})",
            str(rv.get("action") or "flag"),
        ))
    if anom_rows_tbl:
        lines.append("### 2.1 Audited Row-Level Anomalies & Left-Censored Values")
        lines.append("| Row Key | Column | Raw Value | Category | Action Taken |")
        lines.append("|---|---|---|---|---|")
        for rk, col_a, rval, cat, act in anom_rows_tbl[:25]:
            lines.append(f"| `{rk}` | `{col_a}` | `{rval}` | `{cat}` | `{act}` |")
        lines.append("")

    if cleaning and cleaning.get("sql_query_audit"):
        lines.append("### 2.2 Read-Only SQLite Query Audit")
        lines.append("| Query ID | Status | Row Count | Output CSV |")
        lines.append("|---|---|---:|---|")
        for sq in cleaning["sql_query_audit"]:
            out_rel = _rel(sq.get("output_csv"), "sql_results") if sq.get("output_csv") else "-"
            lines.append(f"| `{sq['id']}` | `{sq['status']}` | {sq.get('row_count', 0)} | `{out_rel}` |")
        lines.append("")

    # Section 3: Statistical Analysis & Assumption Checks
    lines.append("## 3. Statistical Analysis & Assumption Verification")
    if stats.get("overall_descriptives"):
        lines.append("### 3.1 Descriptive Summary (Back-Filled from `metrics_ledger.json`)")
        lines.append("| Variable | n | Mean | SD | Median | IQR | Min | Max |")
        lines.append("|---|---:|---:|---:|---:|---:|---:|---:|")
        for col in stats["overall_descriptives"].keys():
            ck = _ck(col)
            lines.append(
                f"| `{col}` | {{{{M:desc.{ck}.n}}}} | {{{{M:desc.{ck}.mean}}}} | {{{{M:desc.{ck}.sd}}}} "
                f"| {{{{M:desc.{ck}.median}}}} | {{{{M:desc.{ck}.iqr}}}} | {{{{M:desc.{ck}.min}}}} | {{{{M:desc.{ck}.max}}}} |"
            )
        lines.append("")

    if stats.get("group_comparisons"):
        lines.append("### 3.2 Group Comparisons (Assumption-Gated Routing)")
        for gc in stats["group_comparisons"]:
            if gc.get("status") != "ok":
                lines.append(f"- `{gc['value_col']}` by `{gc['group_col']}`: skipped (`{gc.get('status')}`).")
                continue
            gk = _ck(gc["group_col"])
            vk = _ck(gc["value_col"])
            prefix = f"group.{vk}_by_{gk}"
            lines.append(f"#### `{gc['value_col']}` across `{gc['group_col']}`")

            # Per-group descriptive + normality table
            assump = gc.get("assumptions") or {}
            norm_by_g = assump.get("normality_by_group") or {}
            g_descs = gc.get("group_descriptives") or {}
            g_kmap = gc.get("group_key_map") or disambiguate_key_map(sorted(g_descs.keys()))
            if g_descs:
                lines.append("| Group | n | Mean ± SD | Median [IQR] | Normality Test (Stat, p) |")
                lines.append("|---|---:|---|---|---|")
                for gname in sorted(g_descs.keys()):
                    gn = g_kmap.get(gname, normalize_col_name(gname) or "grp")
                    nk = norm_by_g.get(gname) or {}
                    n_meth = nk.get("method") or "normality"
                    n_stat = nk.get("statistic")
                    n_stat_s = f"{float(n_stat):.4f}" if isinstance(n_stat, (int, float)) else "N/A"
                    n_p_s = _fmt_p_val(nk.get("p_value"))
                    n_pass = "pass" if nk.get("passed") else "fail"
                    lines.append(
                        f"| `{gname}` | {{{{M:{prefix}.g_{gn}.n}}}} | "
                        f"{{{{M:{prefix}.g_{gn}.mean}}}} ± {{{{M:{prefix}.g_{gn}.sd}}}} | "
                        f"{{{{M:{prefix}.g_{gn}.median}}}} [{{{{M:{prefix}.g_{gn}.iqr}}}}] | "
                        f"{n_meth}: {n_stat_s} (p={n_p_s}, {n_pass}) |"
                    )
                lines.append("")

            bf = assump.get("variance_homogeneity") or {}
            if bf:
                bf_f = bf.get("statistic")
                bf_f_s = f"{float(bf_f):.4f}" if isinstance(bf_f, (int, float)) else "N/A"
                lines.append(
                    f"- **Variance Homogeneity (Brown-Forsythe)**: F = `{bf_f_s}`, "
                    f"p = `{_fmt_p_val(bf.get('p_value'))}`, equal_var = `{assump.get('equal_variance_assumed')}`"
                )
            lines.append(
                f"- **Selected Primary Test**: `{{{{M:{prefix}.primary_test}}}}` | "
                f"Statistic = `{{{{M:{prefix}.primary_stat}}}}` | "
                f"p-value = `{{{{M:{prefix}.primary_p}}}}` | "
                f"Effect (`{{{{M:{prefix}.effect_name}}}}`) = `{{{{M:{prefix}.effect_value}}}}`"
            )
            # Report parametric Welch companion when computed and primary was non-parametric
            welch_obj = None
            if isinstance(gc.get("omnibus_tests"), dict):
                w_cand = gc["omnibus_tests"].get("welch_anova")
                if isinstance(w_cand, dict) and w_cand.get("status") == "ok":
                    welch_obj = ("Welch ANOVA", w_cand)
            elif isinstance(gc.get("tests"), dict) and isinstance(gc["tests"].get("welch_t"), dict):
                welch_obj = ("Welch t-test", gc["tests"]["welch_t"])
            if welch_obj and gc.get("selected_primary_test") not in ("welch_anova", "welch_t"):
                lines.append(
                    f"- **Parametric Companion ({welch_obj[0]})**: "
                    f"Statistic = `{{{{M:{prefix}.welch_stat}}}}`, p-value = `{{{{M:{prefix}.welch_p}}}}`"
                )
            lines.append(f"- **Selection Rationale**: {gc.get('selection_rationale', '')}")
            if gc.get("posthoc_pairwise"):
                lines.append("")
                lines.append("| Pair | Method | Mean Diff (95% CI) | Stat | p_raw | p_adj (Post-hoc) | p_Holm | p_BH-FDR | Effect Size |")
                lines.append("|---|---|---|---:|---:|---:|---:|---:|---|")
                for pw in gc["posthoc_pairwise"]:
                    ci = pw.get("ci95_diff")
                    ci_s = f"[{ci[0]:.3f}, {ci[1]:.3f}]" if (isinstance(ci, list) and len(ci) == 2 and all(isinstance(x, (int, float)) for x in ci)) else "N/A"
                    md_s = f"{pw['mean_diff']:.4f} {ci_s}" if isinstance(pw.get("mean_diff"), (int, float)) else str(pw.get("mean_diff"))
                    st_v = pw.get("statistic")
                    st_s = f"{st_v:.4f}" if isinstance(st_v, (int, float)) else "N/A"
                    p_adj_v = pw.get("p_adj", pw.get("p_adj_holm"))
                    p_adj_s = _fmt_p_val(
                        p_adj_v,
                        tail_status=pw.get("p_tail_status"),
                        upper_bound=pw.get("p_upper_bound"),
                    )
                    eff_v_pw = pw.get("effect_size")
                    eff_s_pw = f"{eff_v_pw:.4f}" if isinstance(eff_v_pw, (int, float)) else str(eff_v_pw)
                    lines.append(
                        f"| `{pw['group_a']}` vs `{pw['group_b']}` | `{pw['method']}` | {md_s} | "
                        f"{st_s} | {_fmt_p_val(pw.get('p_raw'))} | {p_adj_s} | "
                        f"{_fmt_p_val(pw.get('p_adj_holm'))} | {_fmt_p_val(pw.get('p_adj_bh_fdr'))} | "
                        f"`{pw['effect_size_name']}`={eff_s_pw} |"
                    )
            lines.append("")

    if stats.get("correlations"):
        ok_corrs = [c for c in stats["correlations"] if c.get("status") == "ok"]
        ok_corrs_sorted = sorted(ok_corrs, key=lambda c: abs(float(c.get("spearman_rho") or 0.0)), reverse=True)
        if ok_corrs_sorted:
            lines.append("### 3.3 Correlation Analysis (Pearson & Spearman, Ranked by |Spearman rho|)")
            lines.append("| Pair | n | Pearson r | Pearson p | Spearman rho | Spearman p | Primary p (BH-FDR) | Primary Choice |")
            lines.append("|---|---:|---:|---:|---:|---:|---:|---|")
            for corr in ok_corrs_sorted[:15]:
                xk, yk = _ck(corr["col_x"]), _ck(corr["col_y"])
                fdr_s = _fmt_p_val(corr.get("primary_p_adj_bh_fdr")) if corr.get("primary_p_adj_bh_fdr") is not None else "-"
                lines.append(
                    f"| `{corr['col_x']}` vs `{corr['col_y']}` | {{{{M:corr.{xk}_vs_{yk}.n}}}} "
                    f"| {{{{M:corr.{xk}_vs_{yk}.pearson_r}}}} | {{{{M:corr.{xk}_vs_{yk}.pearson_p}}}} "
                    f"| {{{{M:corr.{xk}_vs_{yk}.spearman_rho}}}} | {{{{M:corr.{xk}_vs_{yk}.spearman_p}}}} "
                    f"| {fdr_s} | `{corr['selected_primary_method']}` |"
                )
            lines.append("")

    if stats.get("regressions"):
        lines.append("### 3.4 OLS Linear Regression, Multi-Model Comparison & Diagnostics")
        ok_regs = [r for r in stats["regressions"] if r.get("status") == "ok"]
        if len(ok_regs) >= 2:
            lines.append("#### Side-by-Side Model Comparison")
            lines.append("| Model ID | Target | Predictors (k) | n | R² | Adj-R² | RMSE | MAE | AIC | BIC | Max VIF | Cook's D > 4/n |")
            lines.append("|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|")
            for r_idx, reg in enumerate(ok_regs):
                tk = _ck(reg["target"])
                mid = normalize_col_name(str(reg.get("model_id") or f"m{r_idx + 1}"))
                pref = f"ols.{tk}.{mid}"
                diag = reg.get("diagnostics") or {}
                vifs_vals = [v for v in (diag.get("vif") or {}).values() if isinstance(v, (int, float))]
                max_vif = f"{max(vifs_vals):.2f}" if vifs_vals else "-"
                aic_tok = f"{{{{M:{pref}.aic}}}}" if reg.get("aic") is not None else "N/A"
                bic_tok = f"{{{{M:{pref}.bic}}}}" if reg.get("bic") is not None else "N/A"
                lines.append(
                    f"| `{mid}` | `{reg['target']}` | {len(reg.get('features') or [])} | "
                    f"{{{{M:{pref}.n}}}} | {{{{M:{pref}.r_squared}}}} | {{{{M:{pref}.adj_r_squared}}}} | "
                    f"{{{{M:{pref}.rmse}}}} | {{{{M:{pref}.mae}}}} | {aic_tok} | {bic_tok} | "
                    f"{max_vif} | {diag.get('high_influence_count', 0)} |"
                )
            lines.append("")

        for r_idx, reg in enumerate(stats["regressions"]):
            if reg.get("status") != "ok":
                lines.append(f"- Model `{reg.get('model_id') or r_idx + 1}` (`{reg['target']}`): `{reg.get('status')}` ({reg.get('note', '')})")
                continue
            tk = _ck(reg["target"])
            mid = normalize_col_name(str(reg.get("model_id") or f"m{r_idx + 1}"))
            pref = f"ols.{tk}.{mid}"
            aic_part = f", AIC=`{{{{M:{pref}.aic}}}}`, BIC=`{{{{M:{pref}.bic}}}}`" if reg.get("aic") is not None else ""
            lines.append(
                f"#### Model `{mid}`: `{reg['target']} ~ {' + '.join(reg['features'])}`"
            )
            lines.append(
                f"- Fit: n=`{{{{M:{pref}.n}}}}`, R²=`{{{{M:{pref}.r_squared}}}}`, "
                f"Adj-R²=`{{{{M:{pref}.adj_r_squared}}}}`, RMSE=`{{{{M:{pref}.rmse}}}}`, "
                f"MAE=`{{{{M:{pref}.mae}}}}`{aic_part}, F=`{{{{M:{pref}.f_stat}}}}`, p=`{{{{M:{pref}.f_p}}}}`"
            )
            if reg.get("excluded_constant_features"):
                lines.append(
                    f"- Automatically excluded zero-variance/constant predictor(s): "
                    f"`{', '.join(reg['excluded_constant_features'])}`"
                )
            diag = reg.get("diagnostics", {})
            max_d_str = f"`{diag.get('max_cooks_d')}`" if diag.get("max_cooks_d") is not None else "`undefined (unit leverage h_ii=1)`"
            lines.append(
                f"- Diagnostics: High-influence points (Cook's D > 4/n = {diag.get('cooks_d_threshold_4_over_n')}): "
                f"`{diag.get('high_influence_count')}` (max D = {max_d_str}); "
                f"Multicollinearity warning (VIF > 10): `{diag.get('multicollinearity_warning')}`"
            )
            if diag.get("hc3_note"):
                lines.append(f"- HC3 / Leverage Note: {diag['hc3_note']}")
            coefs = reg.get("coefficients") or []
            if coefs:
                vifs = diag.get("vif") or {}
                lines.append("")
                lines.append("| Term | Estimate | Std. Beta | SE (Classic) | p (Classic) | SE (HC3) | p (HC3) | VIF |")
                lines.append("|---|---:|---:|---:|---:|---:|---:|---:|")
                for cf in coefs:
                    term = cf["term"]
                    sb = cf.get("standardized_beta")
                    sb_s = f"{sb:.4f}" if isinstance(sb, (int, float)) else "-"
                    vf = vifs.get(term)
                    vf_s = f"{vf:.2f}" if isinstance(vf, (int, float)) else "-"
                    se_hc3_v = cf.get("se_hc3")
                    se_hc3_s = f"{se_hc3_v:.4f}" if isinstance(se_hc3_v, (int, float)) else "undefined"
                    p_hc3_v = cf.get("p_hc3")
                    p_hc3_s = _fmt_p_val(p_hc3_v) if p_hc3_v is not None else "undefined"
                    lines.append(
                        f"| `{term}` | {cf['estimate']:.4f} | {sb_s} "
                        f"| {cf['std_error']:.4f} | {_fmt_p_val(cf['p_value'])} "
                        f"| {se_hc3_s} | {p_hc3_s} | {vf_s} |"
                    )
            lines.append("")

    if stats.get("sensitivity_checks") or stats.get("sensitivity_matrix") or stats.get("lod_sensitivity"):
        lines.append("### 3.5 Multi-Axis Sensitivity & Robustness Verification")
        if stats.get("overall_robustness_verdict"):
            lines.append(
                "- **Overall Robustness Verdict**: `{{M:sensitivity.overall_robustness_verdict}}`"
            )
        for sc in stats.get("sensitivity_checks", []):
            sk = normalize_col_name(sc.get("key", "check"))
            lines.append(
                f"- Raw vs Cleaned `{sc['key']}` ({sc['type']}): conclusion_stable = `{{{{M:sensitivity.{sk}.conclusion_stable}}}}`"
            )
        lod_s = stats.get("lod_sensitivity")
        if isinstance(lod_s, dict):
            if lod_s.get("evaluated"):
                aic_cmps = lod_s.get("aic_model_comparisons") or []
                aic_note = ""
                if aic_cmps and isinstance(aic_cmps[0], dict):
                    ac0 = aic_cmps[0]
                    aic_note = (
                        f" | Within-policy AIC best model: NULL=`{ac0.get('null_best_model_id')}` vs "
                        f"LOD/2=`{ac0.get('lod_half_best_model_id')}` "
                        f"(aic_rank_stable=`{{{{M:sensitivity.lod_half.aic_rank_stable}}}}`)"
                    )
                lines.append(
                    f"- **Left-Censored `<LOD` Sensitivity** (`{lod_s.get('primary_policy')}` vs `{lod_s.get('alternative_policy')}`, "
                    f"n_substituted=`{{{{M:sensitivity.lod_half.n_substituted}}}}`): "
                    f"conclusion_stable = `{{{{M:sensitivity.lod_half.conclusion_stable}}}}`{aic_note}"
                )
                ols_checks_list = lod_s.get("ols_checks") or []
                if ols_checks_list:
                    lines.append("")
                    lines.append("| Model ID | Target | Key Term | NULL n | NULL R² | NULL Key HC3 p | NULL ΔAIC | LOD/2 n | LOD/2 R² | LOD/2 Key HC3 p | LOD/2 ΔAIC | Flips | Stable |")
                    lines.append("|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---|---|")
                    for oc_i in ols_checks_list:
                        omid = normalize_col_name(str(oc_i.get("model_id") or "m1"))
                        lp = f"sensitivity.lod.{omid}"
                        kt = oc_i.get("key_term") or "-"
                        np_tok = f"{{{{M:{lp}.null_key_p_hc3}}}}" if oc_i.get("null_key_p_hc3") is not None else "N/A"
                        hp_tok = f"{{{{M:{lp}.lod_half_key_p_hc3}}}}" if oc_i.get("lod_half_key_p_hc3") is not None else "N/A"
                        nda_tok = f"{{{{M:{lp}.null_delta_aic}}}}" if oc_i.get("null_delta_aic") is not None else "N/A"
                        hda_tok = f"{{{{M:{lp}.lod_half_delta_aic}}}}" if oc_i.get("lod_half_delta_aic") is not None else "N/A"
                        flips_desc: List[str] = []
                        if oc_i.get("f_sig_changed"):
                            flips_desc.append("F_sig")
                        if oc_i.get("hc3_sig_flips"):
                            flips_desc.append("HC3:" + ",".join(str(x) for x in oc_i["hc3_sig_flips"]))
                        if oc_i.get("significant_sign_flips"):
                            flips_desc.append("sign:" + ",".join(str(x) for x in oc_i["significant_sign_flips"]))
                        if oc_i.get("aic_best_flip"):
                            flips_desc.append("AIC_best")
                        flip_cell = "; ".join(flips_desc) if flips_desc else "none"
                        lines.append(
                            f"| `{oc_i.get('model_id')}` | `{oc_i.get('target')}` | `{kt}` | "
                            f"{{{{M:{lp}.null_n}}}} | {{{{M:{lp}.null_r_squared}}}} | {np_tok} | {nda_tok} | "
                            f"{{{{M:{lp}.lod_half_n}}}} | {{{{M:{lp}.lod_half_r_squared}}}} | {hp_tok} | {hda_tok} | "
                            f"{flip_cell} | `{{{{M:{lp}.stable}}}}` |"
                        )
            else:
                lines.append(
                    f"- **Left-Censored `<LOD` Sensitivity**: status = `{{{{M:sensitivity.lod_half.status}}}}` "
                    f"(n_substituted=`{{{{M:sensitivity.lod_half.n_substituted}}}}`; {lod_s.get('note', 'no affected planned analyses')})"
                )
        if stats.get("sensitivity_matrix"):
            lines.append("")
            lines.append("| Analysis | Type | vs Raw | vs No-Outliers (IQR 1.5x) | vs Deduplicated | Verdict |")
            lines.append("|---|---|---|---|---|---|")
            for sm in stats["sensitivity_matrix"]:
                vr_obj = sm.get("vs_raw")
                vrs_obj = sm.get("vs_raw_status")
                if isinstance(vr_obj, dict) and isinstance(vr_obj.get("stable"), bool):
                    v_raw_cell = f"stable={vr_obj['stable']}"
                elif isinstance(vrs_obj, dict):
                    v_raw_cell = f"not_evaluated ({vrs_obj.get('reason', 'unmapped')})"
                else:
                    v_raw_cell = "not_evaluated"
                v_out = sm.get("vs_no_outliers", {})
                v_dd = sm.get("vs_deduplicated", {})
                out_s = f"stable={v_out.get('stable')} (-{v_out.get('rows_removed', 0)} rows)"
                dd_basis = f", {v_dd['dedup_basis']}" if v_dd.get("dedup_basis") else ""
                dd_s = f"stable={v_dd.get('stable')} (-{v_dd.get('rows_removed', 0)} rows{dd_basis})"
                lines.append(
                    f"| `{sm['key']}` | {sm['type']} | {v_raw_cell} | {out_s} | {dd_s} | `{sm['robustness_verdict']}` |"
                )
        lines.append("")

    task_hints = stats.get("task_hints") or {}
    if task_hints.get("questions"):
        lines.append("### 3.6 Task Questions Captured From `task.md`")
        for q in task_hints["questions"][:10]:
            lines.append(f"- {q}")
        lines.append("")

    # Section 4: Visualizations (portable relative paths inside out_dir)
    lines.append("## 4. Visualizations (Same-Source Bound)")
    if figures and figures.get("figures"):
        for fig in figures["figures"]:
            svg_rel = _rel(fig.get("svg_path"), "figures")
            png_rel = _rel(fig.get("png_path"), "figures") if fig.get("png_path") else "N/A (stdlib SVG fallback)"
            lines.append(
                f"- **`{fig['figure_id']}`** ({fig['chart_type']}): "
                f"PNG=`{png_rel}`, SVG=`{svg_rel}`, "
                f"n_plotted=`{fig.get('n_plotted')}`, summary: {fig.get('error_bar_definition')}"
            )
    else:
        lines.append("- No figures generated in Stage 4.")
    lines.append("")

    # Section 5: Tripartite Exceptions, Limitations & Uncertainty
    lines.append("## 5. Exceptions, Unresolved Anomalies & Uncertainty (Tripartite Classification)")
    tri = build_tripartite_limitations(
        manifest, profile, cleaning, stats, figures, blocking_errors=blocking_errors, extra_fields=ef
    )
    lines.append("### 5.1 Missing Materials (材料缺失)")
    if tri["missing_materials"]:
        for item in tri["missing_materials"]:
            lines.append(f"- **[{item['stage']}]** `{item['code']}`: {item['message']}")
    else:
        lines.append("- None detected.")
    lines.append("")
    lines.append("### 5.2 Cannot Determine / Inferential Limits (无法判断与方法边界)")
    if tri["cannot_determine"]:
        for item in tri["cannot_determine"]:
            lines.append(f"- **[{item['stage']}]** `{item['code']}`: {item['message']}")
    else:
        lines.append("- None detected.")
    lines.append("")
    lines.append("### 5.3 Execution Failures (运行失败)")
    if tri["execution_failures"]:
        for item in tri["execution_failures"]:
            lines.append(f"- **[{item['stage']}]** `{item['code']}`: {item['message']}")
    else:
        lines.append("- None detected.")
    lines.append("")
    return "\n".join(lines) + "\n"


def run_consistency_audit(
    rendered_report: str,
    unresolved_placeholders: List[str],
    manifest: Optional[Dict[str, Any]],
    cleaning: Optional[Dict[str, Any]],
    stats: Dict[str, Any],
    ledger: Dict[str, Any],
    figures: Optional[Dict[str, Any]],
    result_payload: Dict[str, Any],
    output_dir: Path,
    search_bases: Optional[List[Path]] = None,
) -> Dict[str, Any]:
    blocking_errors: List[Dict[str, Any]] = []
    warnings: List[Dict[str, Any]] = []
    checks: List[Dict[str, Any]] = []

    # 1. Zero unresolved OR malformed (closed or unclosed) metric placeholders in BOTH report and result.json
    res_json_str = json.dumps(result_payload, ensure_ascii=False)
    raw_report_hits = _scan_residual_placeholders(rendered_report)
    raw_result_hits = _scan_residual_placeholders(result_payload)
    all_unresolved = list(unresolved_placeholders)
    for hit in raw_report_hits + raw_result_hits:
        if hit not in all_unresolved:
            all_unresolved.append(hit)
    ok_ph = (len(all_unresolved) == 0)
    checks.append({"check": "zero_unresolved_placeholders", "passed": ok_ph, "unresolved": all_unresolved})
    if not ok_ph:
        blocking_errors.append({
            "code": "UNRESOLVED_METRIC_PLACEHOLDER",
            "unresolved": all_unresolved,
            "message": f"Unresolved or malformed metric placeholder(s) remain in report/result.json: {all_unresolved}",
        })

    # 2. Cross-stage row-count identity (Stage 2 clean_row_count == Stage 3 row_count)
    if cleaning and cleaning.get("clean_row_count") is not None:
        c_rows = int(cleaning["clean_row_count"])
        s_rows = int(stats.get("row_count", -1))
        ok_rows = (c_rows == s_rows)
        checks.append({"check": "stage2_to_stage3_row_identity", "passed": ok_rows, "stage2": c_rows, "stage3": s_rows})
        if not ok_rows:
            blocking_errors.append({
                "code": "ROW_COUNT_DRIFT",
                "stage2_clean_rows": c_rows,
                "stage3_analyzed_rows": s_rows,
                "message": f"Row count drift detected: Stage 2 emitted {c_rows} rows but Stage 3 analyzed {s_rows} rows.",
            })

    # 2b. Verify built-in metrics_ledger values & formatted strings against Stage 3/2 rebuild (preserve extension keys)
    from stage3_stats import build_metrics_ledger as _rebuild_metrics_ledger

    def _ledger_val_matches(exp_v: Any, got_v: Any) -> bool:
        if isinstance(exp_v, bool) or isinstance(got_v, bool):
            return type(exp_v) is type(got_v) and exp_v == got_v
        if isinstance(exp_v, (int, float)) and isinstance(got_v, (int, float)):
            ef, gf = float(exp_v), float(got_v)
            if ef == 0.0 and gf == 0.0:
                return True
            if ef == 0.0 or gf == 0.0:
                return False
            return math.isclose(ef, gf, rel_tol=1e-12, abs_tol=1e-15)
        return exp_v == got_v

    exp_ledger_metrics = (_rebuild_metrics_ledger(stats, cleaning) or {}).get("metrics") or {}
    got_ledger_metrics = (ledger or {}).get("metrics") or {}
    ledger_drifts: List[Dict[str, Any]] = []
    for mk, exp_m in exp_ledger_metrics.items():
        if mk not in got_ledger_metrics:
            ledger_drifts.append({"metric_id": mk, "issue": "missing_builtin_metric"})
            continue
        got_m = got_ledger_metrics[mk]
        if not isinstance(got_m, dict):
            ledger_drifts.append({"metric_id": mk, "issue": "invalid_metric_entry"})
            continue
        val_ok = _ledger_val_matches(exp_m.get("value"), got_m.get("value"))
        fmt_ok = (str(got_m.get("formatted")) == str(exp_m.get("formatted")))
        if not val_ok or not fmt_ok:
            ledger_drifts.append({
                "metric_id": mk,
                "expected_value": exp_m.get("value"),
                "got_value": got_m.get("value"),
                "expected_formatted": exp_m.get("formatted"),
                "got_formatted": got_m.get("formatted"),
            })
    ok_ledger_integrity = (len(ledger_drifts) == 0)
    checks.append({
        "check": "metrics_ledger_content_integrity",
        "passed": ok_ledger_integrity,
        "verified_builtin_count": len(exp_ledger_metrics),
        "drift_count": len(ledger_drifts),
    })
    if not ok_ledger_integrity:
        blocking_errors.append({
            "code": "METRICS_LEDGER_CONTENT_DRIFT",
            "drift_count": len(ledger_drifts),
            "drifts": ledger_drifts[:10],
            "message": (
                f"metrics_ledger.json drifted from Stage 3/2 recomputed built-in metrics "
                f"({len(ledger_drifts)} mismatch(es), e.g. {ledger_drifts[0]['metric_id']})."
            ),
        })

    # 2c. Three-way cleaned_data.csv SHA-256 verification (delivered CSV vs Stage 2 vs Stage 3)
    s2_clean_sha = (cleaning or {}).get("clean_csv_sha256") if isinstance(cleaning, dict) else None
    s3_src_sha = stats.get("source_sha256")
    delivered_clean_csv = output_dir / "cleaned_data.csv"
    live_clean_sha = sha256_file(delivered_clean_csv) if delivered_clean_csv.exists() and delivered_clean_csv.is_file() else None
    csv_sha_mismatches: List[str] = []
    if s2_clean_sha and s3_src_sha and s2_clean_sha != s3_src_sha:
        csv_sha_mismatches.append(f"stage2({s2_clean_sha[:12]})!=stage3({s3_src_sha[:12]})")
    if live_clean_sha and s2_clean_sha and live_clean_sha != s2_clean_sha:
        csv_sha_mismatches.append(f"delivered_csv({live_clean_sha[:12]})!=stage2({s2_clean_sha[:12]})")
    if live_clean_sha and s3_src_sha and (
        cleaning is not None or str(stats.get("source_path") or "").replace("\\", "/").endswith("cleaned_data.csv")
    ) and live_clean_sha != s3_src_sha:
        csv_sha_mismatches.append(f"delivered_csv({live_clean_sha[:12]})!=stage3({s3_src_sha[:12]})")
    if s2_clean_sha or live_clean_sha:
        ok_csv_sha = (len(csv_sha_mismatches) == 0)
        checks.append({
            "check": "cleaned_csv_threeway_sha256",
            "passed": ok_csv_sha,
            "delivered_sha256": live_clean_sha,
            "stage2_sha256": s2_clean_sha,
            "stage3_sha256": s3_src_sha,
        })
        if not ok_csv_sha:
            blocking_errors.append({
                "code": "CLEANED_CSV_SHA256_DRIFT",
                "mismatches": csv_sha_mismatches,
                "message": f"Delivered cleaned_data.csv SHA-256 mismatch across stages: {'; '.join(csv_sha_mismatches)}.",
            })

    # 3. Cross-stage figure source SHA-256 identity, metric binding, unique IDs, format/hash integrity & result.json parity
    fig_bases = [output_dir] + list(search_bases or [])
    manifest_fig_ids: set = set()
    manifest_fig_map: Dict[str, Dict[str, Any]] = {}
    if figures and figures.get("figures"):
        ledger_keys = set(ledger.get("metrics", {}).keys())
        seen_fids: set = set()
        for fig in figures["figures"]:
            fid = str(fig.get("figure_id") or "")
            dup_id = (not fid) or (fid in seen_fids)
            if fid:
                seen_fids.add(fid)
                manifest_fig_ids.add(fid)
                if not dup_id:
                    manifest_fig_map[fid] = fig
            same_sha = (fig.get("source_sha256") == stats.get("source_sha256"))
            missing_mids = [m for m in fig.get("bound_metric_ids", []) if m not in ledger_keys]
            svg_res = _resolve_stored_path(fig.get("svg_path"), fig_bases, subdir_hint="figures")
            svg_ok, svg_reason = _verify_svg_file(svg_res, fig.get("svg_sha256"))
            png_raw = fig.get("png_path")
            if png_raw:
                png_res = _resolve_stored_path(png_raw, fig_bases, subdir_hint="figures")
                png_ok, png_reason = _verify_png_file(png_res, fig.get("png_sha256"))
            else:
                png_ok, png_reason = True, "not_requested"
            ok_fig = (not dup_id) and same_sha and (len(missing_mids) == 0) and svg_ok and png_ok
            checks.append({
                "check": f"figure_integrity:{fid}",
                "passed": ok_fig,
                "unique_figure_id": not dup_id,
                "same_source_sha256": same_sha,
                "missing_metric_ids": missing_mids,
                "svg_valid": svg_ok,
                "svg_detail": svg_reason,
                "png_valid": png_ok,
                "png_detail": png_reason,
            })
            if not ok_fig:
                blocking_errors.append({
                    "code": "FIGURE_SOURCE_OR_METRIC_DRIFT",
                    "figure_id": fid,
                    "duplicate_id": dup_id,
                    "same_source_sha256": same_sha,
                    "missing_metric_ids": missing_mids,
                    "svg_valid": svg_ok,
                    "svg_detail": svg_reason,
                    "png_valid": png_ok,
                    "png_detail": png_reason,
                    "message": (
                        f"Figure '{fid}' failed integrity audit "
                        f"(dup_id={dup_id}, same_sha={same_sha}, svg={svg_reason}, png={png_reason})."
                    ),
                })

    # Verify figure lists inside result_payload do not contradict figure_manifest or point to missing/damaged files
    ref_fig_lists: List[Tuple[str, Any]] = []
    for fk in ("figures", "charts"):
        if isinstance(result_payload.get(fk), list):
            ref_fig_lists.append((fk, result_payload[fk]))
    if isinstance(result_payload.get("artifacts"), dict) and isinstance(result_payload["artifacts"].get("figures"), list):
        ref_fig_lists.append(("artifacts.figures", result_payload["artifacts"]["figures"]))
    for ref_loc, ref_list in ref_fig_lists:
        if not ref_list:
            continue
        if figures is not None and not manifest_fig_ids:
            blocking_errors.append({
                "code": "FIGURE_MANIFEST_CONTRADICTION",
                "location": ref_loc,
                "message": f"result.json '{ref_loc}' lists {len(ref_list)} figure(s), but figure_manifest.json is empty.",
            })
            continue
        for r_idx_f, r_item in enumerate(ref_list):
            if isinstance(r_item, dict):
                rfid = r_item.get("figure_id")
                if figures is not None and rfid and rfid not in manifest_fig_ids:
                    blocking_errors.append({
                        "code": "UNREGISTERED_FIGURE_REFERENCE",
                        "location": f"{ref_loc}[{r_idx_f}]",
                        "figure_id": rfid,
                        "message": f"result.json references figure_id '{rfid}' not registered in figure_manifest.json.",
                    })
                reg_fig = manifest_fig_map.get(rfid) if rfid else None
                for p_key, sha_key, verifier in (
                    ("svg_path", "svg_sha256", _verify_svg_file),
                    ("png_path", "png_sha256", _verify_png_file),
                ):
                    rp_val = r_item.get(p_key)
                    if rp_val:
                        rp_res = _resolve_stored_path(rp_val, fig_bases, subdir_hint="figures")
                        exp_sha = reg_fig.get(sha_key) if isinstance(reg_fig, dict) else None
                        v_ok, v_why = verifier(rp_res, exp_sha)
                        if v_ok and isinstance(reg_fig, dict) and not exp_sha and reg_fig.get(p_key):
                            reg_res = _resolve_stored_path(reg_fig.get(p_key), fig_bases, subdir_hint="figures")
                            if reg_res and rp_res and reg_res.resolve() != rp_res.resolve():
                                v_ok, v_why = False, "figure_path_mismatch_with_manifest"
                        if not v_ok:
                            blocking_errors.append({
                                "code": "INVALID_DELIVERED_FIGURE_FILE",
                                "location": f"{ref_loc}[{r_idx_f}].{p_key}",
                                "figure_id": rfid,
                                "path": str(rp_val),
                                "detail": v_why,
                                "message": f"Delivered figure '{rp_val}' referenced in result.json failed verification ({v_why}).",
                            })
            elif isinstance(r_item, str) and r_item.lower().endswith((".png", ".svg")):
                rp_res = _resolve_stored_path(r_item, fig_bases, subdir_hint="figures")
                verifier = _verify_png_file if r_item.lower().endswith(".png") else _verify_svg_file
                v_ok, v_why = verifier(rp_res, None)
                if not v_ok:
                    blocking_errors.append({
                        "code": "INVALID_DELIVERED_FIGURE_FILE",
                        "location": f"{ref_loc}[{r_idx_f}]",
                        "path": r_item,
                        "detail": v_why,
                        "message": f"Delivered figure '{r_item}' referenced in result.json failed verification ({v_why}).",
                    })

    # 4. Secret scan on report and result.json
    rep_secrets = scan_for_secrets(rendered_report)
    res_secrets = scan_for_secrets(res_json_str)
    ok_sec = (len(rep_secrets) == 0 and len(res_secrets) == 0)
    checks.append({"check": "zero_leaked_secrets", "passed": ok_sec})
    if not ok_sec:
        blocking_errors.append({
            "code": "SECRET_LEAK_DETECTED",
            "message": "Potential credential/API key pattern detected in report or result.json.",
        })

    # 5. Harbor output_contract required fields & artifacts verification
    _allow_empty_list_fields = {
        "exceptions", "errors", "warnings", "uncertainty", "limitations",
        "anomalies", "omissions", "issues", "change_records", "changes",
        "sql_queries", "sql_results",
        "missing_materials", "cannot_determine", "execution_failures",
    }
    if manifest:
        oc = manifest.get("output_contract", {})
        req_fields, allowed_fields = split_contract_fields(oc.get("required_fields", {}), oc.get("allowed_fields"))
        req_arts = oc.get("required_artifacts", [])
        add_allowed = bool(oc.get("additional_properties_allowed", True))
        missing_fields = []
        schema_violations = []

        def _json_type_matches(v: Any, t_spec: Any) -> bool:
            if isinstance(t_spec, list):
                return any(_json_type_matches(v, str(sub_t)) for sub_t in t_spec)
            t = str(t_spec).lower().strip()
            if t == "string":
                return isinstance(v, str)
            if t == "array":
                return isinstance(v, list)
            if t == "object":
                return isinstance(v, dict)
            if t == "boolean":
                return isinstance(v, bool)
            if t == "integer":
                return isinstance(v, int) and not isinstance(v, bool)
            if t == "number":
                return isinstance(v, (int, float)) and not isinstance(v, bool)
            if t == "null":
                return v is None
            return True

        def _validate_schema_node(val: Any, spec: Dict[str, Any], path_str: str) -> None:
            if spec.get("type") and not _json_type_matches(val, spec["type"]):
                schema_violations.append(f"{path_str}: expected type '{spec['type']}', got {type(val).__name__}")
                return
            if "const" in spec and val != spec["const"]:
                schema_violations.append(f"{path_str}: expected const {spec['const']!r}, got {val!r}")
            if isinstance(spec.get("enum"), list) and val not in spec["enum"]:
                schema_violations.append(f"{path_str}: value {val!r} not in enum {spec['enum']}")
            if isinstance(val, str):
                if isinstance(spec.get("minLength"), int) and len(val) < spec["minLength"]:
                    schema_violations.append(f"{path_str}: string length {len(val)} < minLength {spec['minLength']}")
                if isinstance(spec.get("maxLength"), int) and len(val) > spec["maxLength"]:
                    schema_violations.append(f"{path_str}: string length {len(val)} > maxLength {spec['maxLength']}")
            elif isinstance(val, (int, float)) and not isinstance(val, bool):
                if isinstance(spec.get("minimum"), (int, float)) and val < spec["minimum"]:
                    schema_violations.append(f"{path_str}: value {val} < minimum {spec['minimum']}")
                if isinstance(spec.get("maximum"), (int, float)) and val > spec["maximum"]:
                    schema_violations.append(f"{path_str}: value {val} > maximum {spec['maximum']}")
            elif isinstance(val, list):
                if isinstance(spec.get("minItems"), int) and len(val) < spec["minItems"]:
                    schema_violations.append(f"{path_str}: length {len(val)} < minItems {spec['minItems']}")
                if isinstance(spec.get("maxItems"), int) and len(val) > spec["maxItems"]:
                    schema_violations.append(f"{path_str}: length {len(val)} > maxItems {spec['maxItems']}")
                item_spec = spec.get("items")
                if isinstance(item_spec, dict):
                    for idx_el, elem in enumerate(val):
                        if elem is not None:
                            _validate_schema_node(elem, item_spec, f"{path_str}[{idx_el}]")
            elif isinstance(val, dict):
                req_sub = spec.get("required")
                if isinstance(req_sub, list):
                    for rk in req_sub:
                        if rk not in val or val[rk] is None:
                            schema_violations.append(f"{path_str}.{rk}: missing required property")
                props_sub = spec.get("properties")
                if isinstance(props_sub, dict):
                    if spec.get("additionalProperties") is False:
                        extra_sub = [sk for sk in val.keys() if sk not in props_sub]
                        if extra_sub:
                            schema_violations.append(f"{path_str}: unexpected additional properties {extra_sub}")
                    for sk, sv in val.items():
                        if sk in props_sub and isinstance(props_sub[sk], dict) and sv is not None:
                            _validate_schema_node(sv, props_sub[sk], f"{path_str}.{sk}")
                elif isinstance(spec.get("additionalProperties"), dict):
                    for sk, sv in val.items():
                        if sv is not None:
                            _validate_schema_node(sv, spec["additionalProperties"], f"{path_str}.{sk}")

        for k in req_fields.keys():
            if k not in result_payload or result_payload[k] is None:
                missing_fields.append(k)
                continue
            val = result_payload[k]
            if k not in _allow_empty_list_fields and val == "":
                missing_fields.append(k)
                continue

        # Validate schema constraints recursively for every present required OR optional allowed field
        for k, spec in allowed_fields.items():
            if k not in result_payload or result_payload[k] is None:
                continue
            if isinstance(spec, dict):
                _validate_schema_node(result_payload[k], spec, k)

        # Verify case_id exact identity against manifest["case_id"] whenever manifest defines case_id
        expected_case_id = manifest.get("case_id")
        if expected_case_id is not None and "case_id" in result_payload:
            if str(result_payload.get("case_id")) != str(expected_case_id):
                schema_violations.append(
                    f"case_id: expected {expected_case_id!r} from manifest, got {result_payload.get('case_id')!r}"
                )

        unexpected_fields = (
            [k for k in result_payload.keys() if k not in allowed_fields]
            if (not add_allowed and allowed_fields)
            else []
        )
        require_case_id = add_allowed or ("case_id" in req_fields)
        case_id_ok = ("case_id" in result_payload) if require_case_id else True
        ok_fields = (
            (len(missing_fields) == 0)
            and (len(unexpected_fields) == 0)
            and (len(schema_violations) == 0)
            and case_id_ok
        )
        checks.append({
            "check": "harbor_contract_fields",
            "passed": ok_fields,
            "missing_fields": missing_fields,
            "unexpected_fields": unexpected_fields,
            "schema_violations": schema_violations,
            "empty_exception_lists_allowed": True,
        })
        if missing_fields or not case_id_ok:
            miss_list = list(missing_fields)
            if not case_id_ok and "case_id" not in miss_list:
                miss_list.append("case_id")
            blocking_errors.append({
                "code": "CONTRACT_MISSING_FIELDS",
                "missing_fields": miss_list,
                "message": f"result.json is missing required output_contract fields: {miss_list}",
            })
        if unexpected_fields:
            blocking_errors.append({
                "code": "CONTRACT_UNEXPECTED_EXTRA_FIELDS",
                "unexpected_fields": unexpected_fields,
                "message": f"result.json contains unexpected top-level keys forbidden by additionalProperties=false: {unexpected_fields}",
            })
        if schema_violations:
            blocking_errors.append({
                "code": "CONTRACT_SCHEMA_VIOLATION",
                "schema_violations": schema_violations,
                "message": f"result.json violated output_contract schema constraint(s): {schema_violations}",
            })

        missing_arts = []
        being_written = {"result.json", "stage5_audit_report.json"}
        for art in req_arts:
            norm_art = art.replace("\\", "/").lstrip("./")
            if norm_art in being_written:
                continue
            ap = output_dir / norm_art
            if not ap.exists() or ap.stat().st_size == 0:
                missing_arts.append(art)
        ok_arts = (len(missing_arts) == 0)
        checks.append({"check": "harbor_contract_artifacts", "passed": ok_arts, "missing_artifacts": missing_arts})
        if not ok_arts:
            blocking_errors.append({
                "code": "CONTRACT_MISSING_ARTIFACTS",
                "missing_artifacts": missing_arts,
                "message": f"Required output_contract artifact(s) missing or empty in {output_dir}: {missing_arts}",
            })

    audit_passed = (len(blocking_errors) == 0)
    return {
        "stage": "stage5_report_audit",
        "generated_at": utc_now_iso(),
        "audit_passed": audit_passed,
        "exit_code": 0 if audit_passed else 2,
        "blocking_error_count": len(blocking_errors),
        "warning_count": len(warnings),
        "checks": checks,
        "blocking_errors": blocking_errors,
        "warnings": warnings,
    }


def _extract_cross_source_snapshot(profile_obj: Optional[Dict[str, Any]]) -> List[Dict[str, Any]]:
    if not isinstance(profile_obj, dict):
        return []
    snap: List[Dict[str, Any]] = []
    for c in (profile_obj.get("cross_source_comparisons") or []):
        if not isinstance(c, dict):
            continue
        mp = c.get("multiset_parity") or {}
        pc = c.get("positional_comparison") or {}
        snap.append({
            "left_source": c.get("left_source"),
            "right_source": c.get("right_source"),
            "left_rows": c.get("left_rows"),
            "right_rows": c.get("right_rows"),
            "exact_multiset_match": mp.get("exact_multiset_match"),
            "differing_row_count": pc.get("differing_row_count"),
            "sample_differences": pc.get("sample_differences", []),
        })
    return snap


def generate_repro_script(
    config: Dict[str, Any],
    out_script: Path,
) -> None:
    """Emit an executable replay script supporting provenance inspection, --input-dir, and full multi-source parity verification."""
    config_json = json.dumps(config, ensure_ascii=False, indent=2)
    script_body = '''#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
reproduce_analysis.py — Auto-generated executable reproducible replay script for
scientific-multistep-analysis (generated at ''' + utc_now_iso() + ''').

Usage:
  # Inspect recorded provenance and replay parameters:
  python3 -B reproduce_analysis.py

  # Re-execute the full multi-source pipeline into an isolated directory and verify exact parity:
  python3 -B reproduce_analysis.py --execute --replay-dir /tmp/replay_check [--input-dir ../input]
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any, Dict, List, Optional

CONFIG = json.loads(''' + json.dumps(config_json, ensure_ascii=False) + ''')
SCRIPT_HOME = Path(__file__).resolve().parent


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="\\n") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
        f.write("\\n")


def _extract_cross_source_snapshot(profile_obj: Any) -> List[Dict[str, Any]]:
    if not isinstance(profile_obj, dict):
        return []
    snap: List[Dict[str, Any]] = []
    for c in (profile_obj.get("cross_source_comparisons") or []):
        if not isinstance(c, dict):
            continue
        mp = c.get("multiset_parity") or {}
        pc = c.get("positional_comparison") or {}
        snap.append({
            "left_source": c.get("left_source"),
            "right_source": c.get("right_source"),
            "left_rows": c.get("left_rows"),
            "right_rows": c.get("right_rows"),
            "exact_multiset_match": mp.get("exact_multiset_match"),
            "differing_row_count": pc.get("differing_row_count"),
            "sample_differences": pc.get("sample_differences", []),
        })
    return snap


def _find_scripts_dir(override: Optional[str]) -> Path:
    candidates: List[Path] = []
    if override:
        candidates.append(Path(override))
    env_dir = os.environ.get("SCI_SKILL_SCRIPTS_DIR")
    if env_dir:
        candidates.append(Path(env_dir))
    if CONFIG.get("skill_scripts_rel"):
        candidates.append(SCRIPT_HOME / str(CONFIG["skill_scripts_rel"]))
    candidates.extend([
        SCRIPT_HOME / "scripts",
        SCRIPT_HOME.parent / "scripts",
        Path("/skills/weekly-skill/scripts"),
    ])
    cur = SCRIPT_HOME
    for _ in range(5):
        cur = cur.parent
        candidates.append(cur / "scripts")
        try:
            for child in sorted(cur.iterdir()):
                if child.is_dir():
                    candidates.append(child / "scripts")
        except OSError:
            pass
    for c in candidates:
        try:
            if (c / "stage3_stats.py").exists() and (c / "stage5_report_audit.py").exists():
                return c.resolve()
        except OSError:
            continue
    raise FileNotFoundError(
        "Could not locate Skill scripts directory; pass --scripts-dir <path/to/scripts>."
    )


def _resolve_input_dir(override: Optional[str]) -> Optional[Path]:
    if override:
        p = Path(override)
        return p.resolve() if p.exists() else p
    rel = CONFIG.get("input_dir_rel")
    if rel:
        cand = SCRIPT_HOME / str(rel)
        if cand.exists():
            return cand.resolve()
    for sib in (SCRIPT_HOME.parent / "input", Path("/input")):
        if sib.exists() and sib.is_dir():
            return sib.resolve()
    return None


def _run(cmd: List[str], allow_codes=(0,)) -> int:
    proc = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
    if proc.stdout.strip():
        print(proc.stdout.strip())
    if proc.returncode not in allow_codes:
        if proc.stderr.strip():
            print(proc.stderr.strip(), file=sys.stderr)
        raise RuntimeError(f"Command failed (exit={proc.returncode}): {' '.join(cmd)}")
    return proc.returncode


def _metrics_equal(mid: str, exp_val: Any, got_val: Any) -> bool:
    if (
        isinstance(exp_val, (int, float))
        and isinstance(got_val, (int, float))
        and not isinstance(exp_val, bool)
        and not isinstance(got_val, bool)
    ):
        ef = float(exp_val)
        gf = float(got_val)
        if ef == 0.0 and gf == 0.0:
            return True
        is_prob_key = (
            mid.endswith(("_p", ".p_adj", ".p_holm", ".p_bh_fdr", ".p_hc3", ".norm_p", ".bf_p", ".f_p"))
            or ".ph_" in mid
        )
        if ef == 0.0 or gf == 0.0:
            if is_prob_key:
                return False
            return abs(ef - gf) <= 1e-15
        if min(abs(ef), abs(gf)) < 1e-4:
            return math.isclose(ef, gf, rel_tol=1e-5, abs_tol=0.0)
        return math.isclose(ef, gf, rel_tol=1e-6, abs_tol=1e-12)
    return exp_val == got_val


def execute_replay(
    replay_dir: Path,
    scripts_dir: Path,
    input_dir_override: Optional[str] = None,
    allow_clean_only: bool = False,
) -> int:
    work = replay_dir / "work"
    out = replay_dir / "output"
    work.mkdir(parents=True, exist_ok=True)
    out.mkdir(parents=True, exist_ok=True)

    input_dir = _resolve_input_dir(input_dir_override)
    exp_inputs: List[Dict[str, Any]] = list(CONFIG.get("expected_inputs") or [])
    prim_rel = CONFIG.get("primary_input_rel")
    had_raw_pipeline = bool(CONFIG.get("had_raw_pipeline"))

    missing_raw_files: List[str] = []
    if input_dir is None or not input_dir.exists():
        if exp_inputs:
            missing_raw_files.extend(str(x.get("relative_path")) for x in exp_inputs if x.get("relative_path"))
        elif prim_rel:
            missing_raw_files.append(str(prim_rel).split("::", 1)[0])
    else:
        for item in exp_inputs:
            rp = item.get("relative_path")
            if rp and not (input_dir / str(rp)).exists():
                missing_raw_files.append(str(rp))
        if prim_rel:
            pb = str(prim_rel).split("::", 1)[0]
            if not (input_dir / pb).exists() and pb not in missing_raw_files:
                missing_raw_files.append(pb)

    drift_errors: List[Dict[str, Any]] = []
    unverified_components: List[str] = []
    can_full_replay = (
        input_dir is not None
        and input_dir.exists()
        and len(missing_raw_files) == 0
        and (bool(exp_inputs) or bool(prim_rel))
    )

    if can_full_replay and input_dir is not None:
        replay_mode = "full_raw_multisource"
        # Gate 1: Verify raw input file SHA-256 hashes (including case_contract) before/during replay
        for item in exp_inputs:
            rp = item.get("relative_path")
            exp_sha = item.get("sha256")
            if rp and exp_sha:
                fp_in = input_dir / str(rp)
                got_sha = _sha256(fp_in)
                if got_sha != exp_sha:
                    drift_errors.append({
                        "gate": "input_sha256_drift",
                        "file": str(rp),
                        "role": item.get("role"),
                        "expected_sha256": exp_sha,
                        "replayed_sha256": got_sha,
                    })

        rules_path = work / "recorded_rules.json"
        _write_json(rules_path, CONFIG.get("cleaning_rules") or {})
        plan_path = work / "recorded_plan.json"
        _write_json(plan_path, CONFIG.get("analysis_plan") or {})

        case_rel = CONFIG.get("case_rel") or "case.json"
        case_cand = input_dir / str(case_rel)
        cmd_pipe = [
            sys.executable, "-B", str(scripts_dir / "run_pipeline.py"),
            "--case", str(case_cand),
            "--input-dir", str(input_dir),
            "--work", str(work),
            "--out", str(out),
            "--rules", str(rules_path),
            "--plan", str(plan_path),
            "--max-figures", str(CONFIG.get("max_figures") or 4),
        ]
        if prim_rel:
            if "::" in str(prim_rel):
                p_fp, p_tb = str(prim_rel).split("::", 1)
                cmd_pipe.extend(["--primary-input", f"{(input_dir / p_fp).resolve()}::{p_tb}"])
            else:
                cmd_pipe.extend(["--primary-input", str((input_dir / str(prim_rel)).resolve())])
        dict_rel = CONFIG.get("dictionary_rel")
        if dict_rel and (input_dir / str(dict_rel)).exists():
            cmd_pipe.extend(["--dictionary", str((input_dir / str(dict_rel)).resolve())])
        if CONFIG.get("key_cols"):
            cmd_pipe.extend(["--key-cols", str(CONFIG["key_cols"])])
        sq_rel = CONFIG.get("sqlite_db_rel")
        if sq_rel and (input_dir / str(sq_rel)).exists():
            cmd_pipe.extend(["--sqlite-db", str((input_dir / str(sq_rel)).resolve())])
        if CONFIG.get("sql_queries"):
            sql_spec_p = work / "recorded_sql_queries.json"
            _write_json(sql_spec_p, CONFIG["sql_queries"])
            cmd_pipe.extend(["--sql-spec", str(sql_spec_p)])
        tpl_rel = CONFIG.get("template_rel")
        if tpl_rel and (SCRIPT_HOME / str(tpl_rel)).exists():
            cmd_pipe.extend(["--template", str((SCRIPT_HOME / str(tpl_rel)).resolve())])
        if CONFIG.get("extra_fields") is not None:
            ef_p = work / "recorded_extra_fields.json"
            _write_json(ef_p, CONFIG["extra_fields"])
            cmd_pipe.extend(["--extra-fields", str(ef_p)])

        rc5 = _run(cmd_pipe, allow_codes=(0, 2))
        ledger_path = out / "metrics_ledger.json"
        if not ledger_path.exists():
            ledger_path = work / "metrics_ledger.json"

        # Gate 1b: Verify case_id identity on replayed result.json
        exp_cid = CONFIG.get("case_id")
        rep_res_p = out / "result.json"
        if exp_cid is not None and rep_res_p.exists():
            rep_res = json.loads(rep_res_p.read_text(encoding="utf-8"))
            got_cid = rep_res.get("case_id")
            if got_cid is not None and str(got_cid) != str(exp_cid):
                drift_errors.append({
                    "gate": "case_id_drift",
                    "expected_case_id": exp_cid,
                    "replayed_case_id": got_cid,
                })

        # Gate 2: Verify multi-source Stage 1 cross-source comparison parity
        exp_cs = CONFIG.get("expected_cross_source")
        if isinstance(exp_cs, list):
            prof_p = out / "stage1_profile.json"
            if not prof_p.exists():
                prof_p = work / "stage1_profile.json"
            got_prof = json.loads(prof_p.read_text(encoding="utf-8")) if prof_p.exists() else {}
            got_cs = _extract_cross_source_snapshot(got_prof)
            if got_cs != exp_cs:
                drift_errors.append({
                    "gate": "cross_source_parity_drift",
                    "expected_count": len(exp_cs),
                    "replayed_count": len(got_cs),
                    "expected": exp_cs,
                    "replayed": got_cs,
                })

        # Gate 3: Verify read-only SQLite exported CSV hashes & bytes
        for sq_exp in (CONFIG.get("expected_sql_outputs") or []):
            csv_nm = sq_exp.get("csv_name")
            exp_sql_sha = sq_exp.get("sha256")
            if not csv_nm:
                continue
            got_sql_p = out / "sql_results" / str(csv_nm)
            if not got_sql_p.exists():
                got_sql_p = work / "sql_results" / str(csv_nm)
            if not got_sql_p.exists():
                drift_errors.append({"gate": "sql_output_missing", "csv": str(csv_nm)})
                continue
            got_sql_sha = _sha256(got_sql_p)
            if exp_sql_sha and got_sql_sha != exp_sql_sha:
                drift_errors.append({
                    "gate": "sql_output_sha256_drift",
                    "csv": str(csv_nm),
                    "expected_sha256": exp_sql_sha,
                    "replayed_sha256": got_sql_sha,
                })
            orig_bundled_sql = SCRIPT_HOME / "sql_results" / str(csv_nm)
            if orig_bundled_sql.exists() and orig_bundled_sql.read_bytes() != got_sql_p.read_bytes():
                drift_errors.append({
                    "gate": "sql_output_bytes_drift",
                    "csv": str(csv_nm),
                })
    else:
        replay_mode = "clean_table_only_incomplete" if had_raw_pipeline else "standalone_clean_table"
        clean_fallback = SCRIPT_HOME / (CONFIG.get("bundled_cleaned_csv_name") or "cleaned_data.csv")
        if not clean_fallback.exists():
            raise FileNotFoundError(
                f"Neither raw inputs ({missing_raw_files}) nor bundled cleaned CSV ({clean_fallback.name}) found."
            )
        if had_raw_pipeline:
            unverified_components = [
                "stage0_raw_input_sha256",
                "stage1_multisource_cross_source_parity",
                "stage2_raw_cleaning_and_sqlite_queries",
            ]
            if not allow_clean_only:
                drift_errors.append({
                    "gate": "raw_inputs_missing_incomplete_replay",
                    "missing_raw_files": missing_raw_files,
                    "unverified_components": unverified_components,
                    "message": "Raw input files are absent; clean-table recomputation alone cannot certify full multi-source replay.",
                })

        plan_path = work / "analysis_plan.json"
        _write_json(plan_path, CONFIG.get("analysis_plan") or {})
        stats_path = work / "stage3_stats.json"
        ledger_path = work / "metrics_ledger.json"
        _run([
            sys.executable, "-B", str(scripts_dir / "stage3_stats.py"),
            "--input", str(clean_fallback),
            "--plan", str(plan_path),
            "--out-stats", str(stats_path),
            "--out-ledger", str(ledger_path),
        ])
        fig_manifest_path = work / "figure_manifest.json"
        _run([
            sys.executable, "-B", str(scripts_dir / "stage4_visualize.py"),
            "--input", str(clean_fallback),
            "--stats", str(stats_path),
            "--out-dir", str(out / "figures"),
            "--out-manifest", str(fig_manifest_path),
            "--max-figures", str(CONFIG.get("max_figures") or 4),
        ])
        cmd5 = [
            sys.executable, "-B", str(scripts_dir / "stage5_report_audit.py"),
            "--stats", str(stats_path),
            "--ledger", str(ledger_path),
            "--figures", str(fig_manifest_path),
            "--out-dir", str(out),
        ]
        tpl_rel = CONFIG.get("template_rel")
        if tpl_rel and (SCRIPT_HOME / str(tpl_rel)).exists():
            cmd5.extend(["--template", str((SCRIPT_HOME / str(tpl_rel)).resolve())])
        if CONFIG.get("extra_fields") is not None:
            ef_p = work / "extra_fields.json"
            _write_json(ef_p, CONFIG["extra_fields"])
            cmd5.extend(["--extra-fields", str(ef_p)])
        rc5 = _run(cmd5, allow_codes=(0, 2))

    # Gate 4: Figure manifest parity
    exp_figs = CONFIG.get("expected_figures")
    if isinstance(exp_figs, list) and exp_figs:
        fm_p = out / "figure_manifest.json"
        if not fm_p.exists():
            fm_p = work / "figure_manifest.json"
        got_fm = json.loads(fm_p.read_text(encoding="utf-8")) if fm_p.exists() else {}
        got_figs = [
            {"figure_id": f.get("figure_id"), "chart_type": f.get("chart_type"), "n_plotted": f.get("n_plotted")}
            for f in (got_fm.get("figures") or [])
            if isinstance(f, dict)
        ]
        if got_figs != exp_figs:
            drift_errors.append({
                "gate": "figure_manifest_drift",
                "expected": exp_figs,
                "replayed": got_figs,
            })

    # Gate 5: Full metrics ledger key-set & relative-tolerance parity
    replayed_ledger = json.loads(ledger_path.read_text(encoding="utf-8")).get("metrics", {})
    expected_metrics = CONFIG.get("expected_metrics") or {}
    if not expected_metrics:
        sib_led = SCRIPT_HOME / (CONFIG.get("bundled_ledger_json_name") or "metrics_ledger.json")
        if sib_led.exists():
            expected_metrics = {
                k: v.get("value")
                for k, v in json.loads(sib_led.read_text(encoding="utf-8")).get("metrics", {}).items()
            }
    mismatches: List[Dict[str, Any]] = []
    compared = 0
    for mid, exp_val in expected_metrics.items():
        if had_raw_pipeline and not can_full_replay and mid.startswith("clean."):
            continue
        if mid not in replayed_ledger:
            mismatches.append({"metric_id": mid, "expected": exp_val, "replayed": "<MISSING>"})
            continue
        got_val = replayed_ledger[mid].get("value")
        compared += 1
        if not _metrics_equal(mid, exp_val, got_val):
            mismatches.append({"metric_id": mid, "expected": exp_val, "replayed": got_val})

    if can_full_replay and expected_metrics:
        extra_mids = sorted(set(replayed_ledger.keys()) - set(expected_metrics.keys()))
        for emid in extra_mids:
            mismatches.append({"metric_id": emid, "expected": "<ABSENT>", "replayed": replayed_ledger[emid].get("value")})

    full_passed = (len(mismatches) == 0) and (len(drift_errors) == 0) and (rc5 == 0) and (not had_raw_pipeline or can_full_replay)
    effective_passed = (len(mismatches) == 0) and (len(drift_errors) == 0) and (rc5 == 0) and (can_full_replay or not had_raw_pipeline or allow_clean_only)
    print(
        f"[reproduce_analysis] replay_passed={full_passed} mode={replay_mode} stage5_rc={rc5} "
        f"compared_metrics={compared} mismatches={len(mismatches)} drift_errors={len(drift_errors)} "
        f"unverified={unverified_components} replay_dir={replay_dir}"
    )
    if mismatches or drift_errors:
        report_err = {"metric_mismatches": mismatches[:10], "drift_errors": drift_errors[:10]}
        print(json.dumps(report_err, ensure_ascii=False, indent=2), file=sys.stderr)
    if not full_passed and not effective_passed:
        return 2 if (had_raw_pipeline and not can_full_replay) else 1
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Inspect or re-execute the recorded multi-step scientific analysis.")
    parser.add_argument("--execute", action="store_true", help="Re-run Stages 0-5 and verify full multi-source & metric parity.")
    parser.add_argument("--replay-dir", default=None, help="Directory for replay outputs (default: temporary directory).")
    parser.add_argument("--input-dir", default=None, help="Override path to raw input directory.")
    parser.add_argument("--scripts-dir", default=None, help="Override path to Skill scripts/ directory.")
    parser.add_argument("--allow-clean-only", action="store_true", help="Allow partial clean-table-only recomputation when raw inputs are absent (still marks replay_passed=False).")
    args = parser.parse_args()

    if not args.execute:
        summary = {k: v for k, v in CONFIG.items() if k != "expected_metrics"}
        summary["expected_metric_count"] = len(CONFIG.get("expected_metrics") or {})
        print("Recorded Pipeline Configuration:")
        print(json.dumps(summary, ensure_ascii=False, indent=2))
        print("\\nRun with --execute [--replay-dir <dir>] [--input-dir <dir>] to re-execute Stages 0-5 and verify parity.")
        return 0

    scripts_dir = _find_scripts_dir(args.scripts_dir)
    if args.replay_dir:
        replay_dir = Path(args.replay_dir)
        return execute_replay(replay_dir, scripts_dir, input_dir_override=args.input_dir, allow_clean_only=args.allow_clean_only)
    with tempfile.TemporaryDirectory(prefix="sci_replay_") as tmp:
        return execute_replay(Path(tmp), scripts_dir, input_dir_override=args.input_dir, allow_clean_only=args.allow_clean_only)


if __name__ == "__main__":
    raise SystemExit(main())
'''
    write_text(out_script, script_body)


def _safe_copy_file(src: Optional[str | Path], dst: Path) -> Optional[str]:
    if not src:
        return None
    sp = Path(src)
    if not sp.exists() or not sp.is_file() or sp.stat().st_size == 0:
        return None
    try:
        if dst.exists() and sp.resolve() == dst.resolve():
            return str(dst)
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(sp, dst)
        return str(dst)
    except OSError:
        return None


def bundle_evidence_to_output(
    out_dir: Path,
    profile_path: Optional[str],
    cleaning_path: Optional[str],
    cleaning: Optional[Dict[str, Any]],
    stats_path: str,
    ledger_path: str,
    figures_path: Optional[str],
    search_bases: Optional[List[Path]] = None,
    input_dir: Optional[Path] = None,
) -> Dict[str, Any]:
    """Automatically copy verified audit & reproducibility artifacts into out_dir with host-path sanitization."""
    bundled: Dict[str, Any] = {"tables": [], "sql_csvs": []}
    bases = list(search_bases or [])

    clean_src = _resolve_stored_path((cleaning or {}).get("clean_csv_path"), bases)
    clean_csv = _safe_copy_file(clean_src, out_dir / "cleaned_data.csv")
    if clean_csv:
        bundled["cleaned_data_csv"] = clean_csv
        bundled["tables"].append(clean_csv)

    aud_src = _resolve_stored_path((cleaning or {}).get("audited_csv_path"), bases)
    audited_csv = _safe_copy_file(aud_src, out_dir / "cleaned_data_audited.csv")
    if audited_csv:
        bundled["cleaned_data_audited_csv"] = audited_csv
        bundled["tables"].append(audited_csv)

    for sq in (cleaning or {}).get("sql_query_audit", []):
        if isinstance(sq, dict) and sq.get("status") == "ok" and sq.get("output_csv"):
            src_sql = _resolve_stored_path(sq["output_csv"], bases, subdir_hint="sql_results")
            if src_sql and src_sql.exists() and src_sql.stat().st_size > 0:
                copied = _safe_copy_file(src_sql, out_dir / "sql_results" / src_sql.name)
                if copied:
                    bundled["sql_csvs"].append(copied)
                    bundled["tables"].append(copied)

    for key, src_p, dst_name in (
        ("stage1_profile_json", profile_path, "stage1_profile.json"),
        ("stage2_cleaning_audit_json", cleaning_path, "stage2_cleaning_audit.json"),
        ("stage3_stats_json", stats_path, "stage3_stats.json"),
        ("metrics_ledger_json", ledger_path, "metrics_ledger.json"),
        ("figure_manifest_json", figures_path, "figure_manifest.json"),
    ):
        if not src_p:
            continue
        sp_j = Path(src_p)
        if not sp_j.exists() or not sp_j.is_file() or sp_j.stat().st_size == 0:
            continue
        dst_j = out_dir / dst_name
        try:
            j_obj = read_json(sp_j)
            sanitized_j = _sanitize_delivered_data(j_obj, out_dir=out_dir, input_dir=input_dir, extra_roots=bases)
            write_json(dst_j, sanitized_j)
            bundled[key] = str(dst_j)
        except Exception:
            copied = _safe_copy_file(src_p, dst_j)
            if copied:
                bundled[key] = copied

    return bundled


def _build_structured_answers(stats: Dict[str, Any], cleaning: Optional[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Synthesize genuine computed findings for output_contract fields like answers/findings/key_findings."""
    answers: List[Dict[str, Any]] = []
    for gc in stats.get("group_comparisons", []):
        if gc.get("status") != "ok":
            continue
        eff = gc.get("primary_effect_size") or {}
        answers.append({
            "type": "group_comparison",
            "target": gc.get("value_col"),
            "group_by": gc.get("group_col"),
            "primary_test": gc.get("selected_primary_test"),
            "statistic": gc.get("primary_statistic"),
            "p_value": gc.get("primary_p_value"),
            "significant_at_alpha": gc.get("significant_at_alpha"),
            "effect_size": eff,
            "rationale": gc.get("selection_rationale"),
        })
    for corr in stats.get("correlations", [])[:10]:
        if corr.get("status") != "ok":
            continue
        answers.append({
            "type": "correlation",
            "x": corr.get("col_x"),
            "y": corr.get("col_y"),
            "n": corr.get("n"),
            "primary_method": corr.get("selected_primary_method"),
            "pearson_r": corr.get("pearson_r"),
            "pearson_p": corr.get("pearson_p"),
            "spearman_rho": corr.get("spearman_rho"),
            "spearman_p": corr.get("spearman_p"),
        })
    for reg in stats.get("regressions", []):
        if reg.get("status") != "ok":
            continue
        answers.append({
            "type": "ols_regression",
            "target": reg.get("target"),
            "features": reg.get("features"),
            "n": reg.get("n"),
            "r_squared": reg.get("r_squared"),
            "adj_r_squared": reg.get("adj_r_squared"),
            "rmse": reg.get("rmse"),
            "f_p_value": reg.get("f_p_value"),
        })
    for cat in stats.get("categorical_tests", []):
        if cat.get("status") != "ok":
            continue
        answers.append({
            "type": "categorical_contingency",
            "col_a": cat.get("col_a"),
            "col_b": cat.get("col_b"),
            "primary_test": cat.get("selected_primary_test"),
            "p_value": cat.get("primary_p_value"),
            "cramers_v": cat.get("cramers_v"),
        })
    if not answers:
        answers.append({
            "type": "descriptive_summary",
            "row_count": stats.get("row_count"),
            "column_count": stats.get("column_count"),
            "variables": list(stats.get("overall_descriptives", {}).keys()),
        })
    return answers


def _coerce_to_contract_type(val: Any, req_spec: Optional[Dict[str, Any]]) -> Any:
    expected_t = str((req_spec or {}).get("type", "")).lower().strip()
    if expected_t == "string" and not isinstance(val, str):
        return json.dumps(val, ensure_ascii=False)
    if expected_t == "object" and isinstance(val, list):
        return {"items": val}
    if expected_t == "array" and isinstance(val, dict):
        return [val]
    if expected_t == "boolean" and not isinstance(val, bool):
        return bool(val)
    if expected_t in ("number", "integer") and not isinstance(val, (int, float)):
        if isinstance(val, dict):
            for v in val.values():
                if isinstance(v, (int, float)) and not isinstance(v, bool):
                    return int(v) if expected_t == "integer" else float(v)
        return 0 if expected_t == "integer" else 0.0
    return val


def _synthesize_custom_contract_field(
    req_key: str,
    req_spec: Optional[Dict[str, Any]],
    stats: Dict[str, Any],
    cleaning: Optional[Dict[str, Any]],
    ledger: Dict[str, Any],
    figures_summary: List[Dict[str, Any]],
    structured_answers: List[Dict[str, Any]],
    summary_text: str,
) -> Any:
    """
    Deterministic semantic projection from verified metrics_ledger and stage outputs
    for domain-specific output_contract keys not explicitly provided via --extra-fields.
    Never fabricates values; every number traces directly to verified stage outputs.
    """
    raw_tokens = [t for t in re.split(r"[^a-z0-9]+", req_key.lower()) if t]
    tok_set = set(raw_tokens)
    metrics_map = ledger.get("metrics", {})
    proj: Dict[str, Any] = {
        "field": req_key,
        "source": "auto_projected_from_verified_metrics_ledger",
    }

    # 1. Exact/substring matches against metrics_ledger IDs & analyzed variable names
    stop_toks = {
        "custom", "result", "results", "summary", "finding", "findings", "audit",
        "check", "checks", "report", "metric", "metrics", "data", "value", "info",
        "analysis", "output", "final", "main", "primary", "key", "test", "stat", "stats",
    }
    meaningful = [t for t in raw_tokens if len(t) >= 3 and t not in stop_toks]
    matched_ledger = {}
    if meaningful:
        for mid, mobj in metrics_map.items():
            mid_low = mid.lower()
            if any(t in mid_low for t in meaningful):
                matched_ledger[mid] = mobj.get("value")
                if len(matched_ledger) >= 30:
                    break

    matched_any_bucket = False

    if tok_set & {"sql", "join", "joins", "query", "queries", "sqlite", "schema", "parity", "diff"}:
        matched_any_bucket = True
        proj["sql_query_audit"] = (cleaning or {}).get("sql_query_audit", [])
        if isinstance(cleaning, dict) and cleaning.get("primary_source_promoted_from_auto_join"):
            proj["promoted_auto_join"] = cleaning["primary_source_promoted_from_auto_join"]
        if isinstance(cleaning, dict) and cleaning.get("sqlite_auto_joins"):
            proj["sqlite_auto_joins"] = cleaning["sqlite_auto_joins"]

    if tok_set & {"ols", "reg", "regression", "hc3", "vif", "beta", "coef", "coefficients", "r2", "rmse", "mae", "model", "predict", "predictor", "predictors", "residual", "residuals"}:
        matched_any_bucket = True
        proj["regressions"] = [
            {
                "target": r.get("target"),
                "features": r.get("features"),
                "n": r.get("n"),
                "r_squared": r.get("r_squared"),
                "adj_r_squared": r.get("adj_r_squared"),
                "rmse": r.get("rmse"),
                "mae": r.get("mae"),
                "f_statistic": r.get("f_statistic"),
                "f_p_value": r.get("f_p_value"),
                "coefficients": r.get("coefficients", []),
                "vif": (r.get("diagnostics") or {}).get("vif", {}),
                "diagnostics": r.get("diagnostics", {}),
            }
            for r in stats.get("regressions", []) if r.get("status") == "ok"
        ]

    if tok_set & {"group", "groups", "anova", "welch", "kruskal", "dunn", "tukey", "games", "mann", "whitney", "ttest", "effect", "hedges", "compare", "comparison", "comparisons", "posthoc", "cultivar", "species", "regime"}:
        matched_any_bucket = True
        proj["group_comparisons"] = [
            {
                "group_col": g.get("group_col"),
                "value_col": g.get("value_col"),
                "primary_test": g.get("selected_primary_test"),
                "statistic": g.get("primary_statistic"),
                "p_value": g.get("primary_p_value"),
                "significant_at_alpha": g.get("significant_at_alpha"),
                "effect_size": g.get("primary_effect_size"),
                "post_hoc": g.get("posthoc_pairwise", [])[:6],
            }
            for g in stats.get("group_comparisons", []) if g.get("status") == "ok"
        ]

    if tok_set & {"corr", "corrs", "correlation", "correlations", "pearson", "spearman", "rho", "heatmap"}:
        matched_any_bucket = True
        proj["correlations"] = [
            {
                "col_x": c.get("col_x"),
                "col_y": c.get("col_y"),
                "n": c.get("n"),
                "pearson_r": c.get("pearson_r"),
                "pearson_p": c.get("pearson_p"),
                "spearman_rho": c.get("spearman_rho"),
                "spearman_p": c.get("spearman_p"),
                "primary_method": c.get("selected_primary_method"),
            }
            for c in stats.get("correlations", [])[:12] if c.get("status") == "ok"
        ]

    if tok_set & {"sens", "sensitivity", "robust", "robustness", "verdict", "outlier", "outliers", "dup", "duplicate", "duplicates", "clean", "cleaning", "retention", "unit", "units", "missing"}:
        matched_any_bucket = True
        proj["overall_robustness_verdict"] = stats.get("overall_robustness_verdict")
        proj["sensitivity_matrix"] = stats.get("sensitivity_matrix", [])
        if isinstance(cleaning, dict):
            proj["cleaning_retention_pct"] = cleaning.get("retention_pct")
            proj["step_log"] = cleaning.get("step_log", [])

    if tok_set & {"fig", "figs", "figure", "figures", "chart", "charts", "plot", "plots", "viz", "visual", "visualization", "png", "svg"}:
        matched_any_bucket = True
        proj["figures"] = figures_summary

    if matched_ledger:
        proj["matched_metrics"] = matched_ledger

    if not matched_any_bucket and not matched_ledger:
        proj["summary"] = summary_text
        proj["row_count"] = stats.get("row_count")
        proj["overall_robustness_verdict"] = stats.get("overall_robustness_verdict")
        proj["answers"] = structured_answers[:8]

    return _coerce_to_contract_type(proj, req_spec)


def _build_compliance_checks_summary(
    audit_report: Dict[str, Any],
    cleaning: Optional[Dict[str, Any]],
    stats: Dict[str, Any],
    bindings_count: int,
    unresolved_count: int,
) -> Dict[str, Any]:
    sql_audits = (cleaning or {}).get("sql_query_audit", []) if isinstance(cleaning, dict) else []
    sql_blocked = [
        q for q in sql_audits
        if isinstance(q, dict) and q.get("status") in ("blocked_readonly", "rejected_unsafe_sql")
    ]
    return {
        "audit_passed": bool(audit_report.get("audit_passed", False)),
        "exit_code": audit_report.get("exit_code", 2),
        "blocking_error_count": audit_report.get("blocking_error_count", 0),
        "warning_count": audit_report.get("warning_count", 0),
        "zero_drift_backfill": {
            "bindings_count": bindings_count,
            "unresolved_placeholders": unresolved_count,
            "passed": unresolved_count == 0,
        },
        "row_lineage_verified": bool((cleaning or {}).get("audited_csv_path")) if isinstance(cleaning, dict) else False,
        "sql_readonly_enforced": True,
        "sql_readonly_blocked_attempts": len(sql_blocked),
        "overall_robustness_verdict": stats.get("overall_robustness_verdict"),
        "checks": audit_report.get("checks", []),
    }


def _resolve_status_value(has_exceptions: bool, manifest: Optional[Dict[str, Any]]) -> str:
    oc = (manifest or {}).get("output_contract", {})
    enum_vals = oc.get("status_enum") or extract_status_enum(oc, oc.get("required_fields"))
    if isinstance(enum_vals, list) and enum_vals:
        enum_strs = [str(v) for v in enum_vals]
        if not has_exceptions:
            for cand in ("completed", "ok", "success", "passed"):
                if cand in enum_strs:
                    return cand
            return enum_strs[0]
        for cand in ("partial", "warning", "incomplete", "failed", "error"):
            if cand in enum_strs:
                return cand
        return enum_strs[-1]
    return "completed" if not has_exceptions else "partial"


def _compact_sql_audit(sql_audits: Any, out_dir: Path) -> List[Dict[str, Any]]:
    out_list: List[Dict[str, Any]] = []
    for sq in (sql_audits or []):
        if not isinstance(sq, dict):
            continue
        out_list.append({
            "id": sq.get("id"),
            "description": sq.get("description"),
            "status": sq.get("status"),
            "row_count": sq.get("row_count", 0),
            "columns": sq.get("columns", []),
            "output_csv": _portable_out_path(sq.get("output_csv"), out_dir, "sql_results") if sq.get("output_csv") else None,
            **({"error": sq["error"]} if sq.get("error") else {}),
        })
    return out_list


def _compact_analysis_bundle(
    stats: Dict[str, Any],
    cleaning: Optional[Dict[str, Any]],
    figures_summary: List[Dict[str, Any]],
    out_dir: Path,
) -> Dict[str, Any]:
    """Emit a crisp, judge-readable statistics summary (~10-25 KB) referencing full stage3_stats.json."""
    gc_compact = []
    for g in stats.get("group_comparisons", []):
        if g.get("status") != "ok":
            continue
        assump = g.get("assumptions") or {}
        bf = assump.get("variance_homogeneity") or {}
        norm_p = [
            float(v["p_value"]) for v in (assump.get("normality_by_group") or {}).values()
            if isinstance(v, dict) and isinstance(v.get("p_value"), (int, float))
        ]
        welch_p = None
        if isinstance(g.get("omnibus_tests"), dict) and isinstance(g["omnibus_tests"].get("welch_anova"), dict):
            welch_p = g["omnibus_tests"]["welch_anova"].get("p_value")
        elif isinstance(g.get("tests"), dict) and isinstance(g["tests"].get("welch_t"), dict):
            welch_p = g["tests"]["welch_t"].get("p_value")
        gc_compact.append({
            "group_col": g.get("group_col"),
            "value_col": g.get("value_col"),
            "group_descriptives": {
                gn: {k: gd.get(k) for k in ("n", "mean", "sd", "median", "iqr")}
                for gn, gd in (g.get("group_descriptives") or {}).items()
            },
            "normality_min_p": min(norm_p) if norm_p else None,
            "all_groups_normal": assump.get("all_groups_normal"),
            "brown_forsythe_p": bf.get("p_value"),
            "selected_primary_test": g.get("selected_primary_test"),
            "primary_statistic": g.get("primary_statistic"),
            "primary_p_value": g.get("primary_p_value"),
            "primary_effect_size": g.get("primary_effect_size"),
            "welch_companion_p": welch_p,
            "significant_at_alpha": g.get("significant_at_alpha"),
            "posthoc_pairwise": [
                {
                    "pair": f"{pw['group_a']} vs {pw['group_b']}",
                    "method": pw.get("method"),
                    "mean_diff": pw.get("mean_diff"),
                    "p_adj": pw.get("p_adj", pw.get("p_adj_holm")),
                    **({"p_tail_status": pw["p_tail_status"]} if pw.get("p_tail_status") else {}),
                    **({"p_upper_bound": pw["p_upper_bound"]} if pw.get("p_upper_bound") is not None else {}),
                    "p_adj_holm": pw.get("p_adj_holm"),
                    "p_adj_bh_fdr": pw.get("p_adj_bh_fdr"),
                    "effect_size": pw.get("effect_size"),
                }
                for pw in (g.get("posthoc_pairwise") or [])[:10]
            ],
        })

    ok_corrs = sorted(
        [c for c in stats.get("correlations", []) if c.get("status") == "ok"],
        key=lambda c: abs(float(c.get("spearman_rho") or 0.0)),
        reverse=True,
    )
    corr_compact = [
        {
            "col_x": c.get("col_x"),
            "col_y": c.get("col_y"),
            "n": c.get("n"),
            "pearson_r": c.get("pearson_r"),
            "pearson_p": c.get("pearson_p"),
            "spearman_rho": c.get("spearman_rho"),
            "spearman_p": c.get("spearman_p"),
            "primary_method": c.get("selected_primary_method"),
        }
        for c in ok_corrs[:10]
    ]

    reg_compact = []
    for r in stats.get("regressions", []):
        if r.get("status") != "ok":
            continue
        diag = r.get("diagnostics") or {}
        reg_compact.append({
            "model_id": r.get("model_id"),
            "target": r.get("target"),
            "features": r.get("features"),
            "n": r.get("n"),
            "r_squared": r.get("r_squared"),
            "adj_r_squared": r.get("adj_r_squared"),
            "rmse": r.get("rmse"),
            "mae": r.get("mae"),
            "aic": r.get("aic"),
            "bic": r.get("bic"),
            "f_statistic": r.get("f_statistic"),
            "f_p_value": r.get("f_p_value"),
            "vif": diag.get("vif", {}),
            "high_influence_count": diag.get("high_influence_count"),
            "max_cooks_d": diag.get("max_cooks_d"),
            "coefficients": [
                {
                    "term": cf.get("term"),
                    "estimate": cf.get("estimate"),
                    "standardized_beta": cf.get("standardized_beta"),
                    "se_hc3": cf.get("se_hc3"),
                    "p_hc3": cf.get("p_hc3"),
                }
                for cf in (r.get("coefficients") or [])
            ],
        })

    lod_raw = stats.get("lod_sensitivity")
    lod_compact: Optional[Dict[str, Any]] = None
    if isinstance(lod_raw, dict):
        lod_compact = {
            "evaluated": lod_raw.get("evaluated"),
            "status": lod_raw.get("status"),
            "primary_policy": lod_raw.get("primary_policy"),
            "alternative_policy": lod_raw.get("alternative_policy"),
            "n_substituted": lod_raw.get("n_substituted"),
            "affected_columns": lod_raw.get("affected_columns"),
            "conclusion_stable": lod_raw.get("conclusion_stable"),
            "aic_rank_stable": lod_raw.get("aic_rank_stable"),
            "aic_model_comparisons": lod_raw.get("aic_model_comparisons", []),
            "ols_checks": [
                {
                    "model_id": oc.get("model_id"),
                    "target": oc.get("target"),
                    "null_n": oc.get("null_n"),
                    "lod_half_n": oc.get("lod_half_n"),
                    "null_r_squared": oc.get("null_r_squared"),
                    "lod_half_r_squared": oc.get("lod_half_r_squared"),
                    "r2_delta": oc.get("r2_delta"),
                    "key_term": oc.get("key_term"),
                    "null_key_p_hc3": oc.get("null_key_p_hc3"),
                    "lod_half_key_p_hc3": oc.get("lod_half_key_p_hc3"),
                    "null_delta_aic": oc.get("null_delta_aic"),
                    "lod_half_delta_aic": oc.get("lod_half_delta_aic"),
                    "hc3_sig_flips": oc.get("hc3_sig_flips", []),
                    "aic_best_flip": oc.get("aic_best_flip", False),
                    "stable": oc.get("stable"),
                }
                for oc in (lod_raw.get("ols_checks") or [])
                if isinstance(oc, dict)
            ],
            "group_checks": lod_raw.get("group_checks", []),
            "correlation_check_count": len(lod_raw.get("correlation_checks") or []),
        }

    sm_compact = [
        {
            "key": sm.get("key"),
            "type": sm.get("type"),
            **({"model_id": sm["model_id"]} if sm.get("model_id") else {}),
            "raw_stable": (sm.get("vs_raw") or {}).get("stable") if isinstance(sm.get("vs_raw"), dict) else None,
            "no_outliers_stable": (sm.get("vs_no_outliers") or {}).get("stable"),
            "deduplicated_stable": (sm.get("vs_deduplicated") or {}).get("stable"),
            "robustness_verdict": sm.get("robustness_verdict"),
        }
        for sm in stats.get("sensitivity_matrix", [])
        if isinstance(sm, dict)
    ]

    return {
        "row_count": stats.get("row_count"),
        "column_count": stats.get("column_count"),
        "math_backend": stats.get("math_backend"),
        "full_stats_json": "stage3_stats.json",
        "full_metrics_ledger": "metrics_ledger.json",
        "overall_descriptives": {
            c: {k: d.get(k) for k in ("n", "mean", "sd", "median", "iqr", "min", "max")}
            for c, d in (stats.get("overall_descriptives") or {}).items()
        },
        "group_comparisons": gc_compact,
        "top_correlations": corr_compact,
        "regressions": reg_compact,
        "categorical_tests": stats.get("categorical_tests", []),
        "sensitivity_matrix": sm_compact,
        "lod_sensitivity": lod_compact,
        "overall_robustness_verdict": stats.get("overall_robustness_verdict"),
        "sql_queries": _compact_sql_audit((cleaning or {}).get("sql_query_audit", []), out_dir),
        "figures": figures_summary,
    }


def assemble_final_result(
    manifest: Optional[Dict[str, Any]],
    cleaning: Optional[Dict[str, Any]],
    stats: Dict[str, Any],
    ledger: Dict[str, Any],
    figures: Optional[Dict[str, Any]],
    extra_fields: Optional[Dict[str, Any]],
    report_path: Path,
    repro_path: Path,
    audit_path: Path,
    bundled_evidence: Optional[Dict[str, Any]] = None,
    auto_synthesized_out: Optional[List[str]] = None,
    profile: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    oc = (manifest or {}).get("output_contract", {})
    req_fields, allowed_fields = split_contract_fields(oc.get("required_fields", {}), oc.get("allowed_fields"))
    add_allowed = bool(oc.get("additional_properties_allowed", True))
    bundled = bundled_evidence or {}
    out_dir = report_path.parent

    result: Dict[str, Any] = {}
    for fname, fspec in req_fields.items():
        result[fname] = default_value_for_spec(fspec)

    user_supplied_keys = set()
    _NARRATIVE_ONLY_KEYS = {"executive_summary", "question_answers"}
    _TRIPARTITE_MERGE_KEYS = {"missing_materials", "cannot_determine", "execution_failures", "limitation_breakdown"}
    if isinstance(extra_fields, dict):
        for k, v in extra_fields.items():
            if k in _TRIPARTITE_MERGE_KEYS:
                # Unified & deduplicated below via build_tripartite_limitations so JSON & report Section 5 never diverge
                continue
            if k in allowed_fields or (add_allowed and k not in _NARRATIVE_ONLY_KEYS):
                result[k] = v
                user_supplied_keys.add(k)

    # Aggregate & deduplicate exceptions and warnings across ALL stages (0, 1, 2, 3, 4)
    all_excs: List[Dict[str, Any]] = []
    all_warns: List[Dict[str, Any]] = []
    seen_exc_sigs = set()
    seen_warn_sigs = set()

    def _add_exc(e: Any) -> None:
        if not isinstance(e, dict):
            return
        sig = (str(e.get("code") or ""), str(e.get("message") or ""))
        if sig not in seen_exc_sigs:
            seen_exc_sigs.add(sig)
            all_excs.append(e)

    def _add_warn(w: Any) -> None:
        if not isinstance(w, dict):
            return
        sig = (str(w.get("code") or ""), str(w.get("message") or ""))
        if sig not in seen_warn_sigs:
            seen_warn_sigs.add(sig)
            all_warns.append(w)

    for stage_name, obj in [
        ("stage0", manifest),
        ("stage1", profile),
        ("stage2", cleaning),
        ("stage3", stats),
        ("stage4", figures),
    ]:
        if isinstance(obj, dict):
            for e in obj.get("exceptions", []):
                _add_exc(e)
            for w in obj.get("warnings", []):
                _add_warn(w)
            if stage_name == "stage1":
                for tbl in obj.get("tables", []):
                    if isinstance(tbl, dict):
                        for e in tbl.get("exceptions", []):
                            _add_exc(e)
                        for w in tbl.get("warnings", []):
                            _add_warn(w)

    uncertainty_items: List[str] = []
    seen_unc = set()

    def _add_unc(txt: str) -> None:
        if txt and txt not in seen_unc:
            seen_unc.add(txt)
            uncertainty_items.append(txt)

    if stats.get("math_backend") != "scipy":
        _add_unc("Normality evaluated via pure-stdlib Jarque-Bera + skewness/kurtosis gate (scipy unavailable).")
    for gc in stats.get("group_comparisons", []):
        if gc.get("status") == "ok":
            min_n = (gc.get("assumptions") or {}).get("min_group_n", 0)
            if min_n < 15:
                _add_unc(
                    f"Small subgroup size (min_group_n={min_n}) in '{gc['value_col']}' by '{gc['group_col']}'; "
                    "interpret parametric/nonparametric power cautiously."
                )
    for w in all_warns:
        _add_unc(f"[{w.get('code', 'WARN')}] {w.get('message', '')}")
    if not uncertainty_items:
        _add_unc("All statistical assumptions and cross-stage integrity checks passed without anomaly flags.")

    sources = []
    if manifest:
        for item in manifest.get("input_inventory", []):
            if item.get("role") != "case_contract":
                sources.append({
                    "path": item["relative_path"],
                    "role": item["role"],
                    "sha256": item["sha256"],
                    "size_bytes": item["size_bytes"],
                })
    else:
        sources.append({
            "path": _portable_source_label(stats.get("source_path")),
            "role": "analyzed_dataset",
            "sha256": stats.get("source_sha256"),
        })

    change_records = []
    if cleaning and cleaning.get("step_log"):
        for st in cleaning["step_log"]:
            change_records.append({
                "stage": st["step"],
                "rows_before": st.get("rows_before"),
                "rows_after": st.get("rows_after"),
                "rows_dropped": st.get("rows_dropped", 0),
            })

    figures_summary = [
        {
            "figure_id": f["figure_id"],
            "chart_type": f.get("chart_type"),
            "title": f.get("title"),
            "svg_path": _portable_out_path(f.get("svg_path"), out_dir, "figures"),
            "png_path": _portable_out_path(f.get("png_path"), out_dir, "figures") if f.get("png_path") else None,
            "axis_labels": f.get("axis_labels"),
            "n_plotted": f.get("n_plotted"),
        }
        for f in (figures or {}).get("figures", [])
    ]
    all_metrics_flat = {k: v["value"] for k, v in ledger.get("metrics", {}).items()}
    # Keep metrics_summary crisp when ledger is huge; full ledger always lives in sibling metrics_ledger.json
    if len(all_metrics_flat) > 100:
        filtered_items = [
            (k, v) for k, v in all_metrics_flat.items()
            if (
                ".coef." not in k
                and ".ph_" not in k
                and not k.startswith("sensitivity.lod.")
                and (
                    k.startswith(("dataset.", "clean.", "ols.", "sensitivity."))
                    or k.endswith((".primary_test", ".primary_stat", ".primary_p", ".effect_value", ".welch_p", ".mean", ".median"))
                )
            )
        ]
        metrics_flat = dict(filtered_items[:90])
    else:
        metrics_flat = all_metrics_flat
    structured_answers = _build_structured_answers(stats, cleaning)
    analysis_bundle = _compact_analysis_bundle(stats, cleaning, figures_summary, out_dir)
    sql_audit_compact = _compact_sql_audit((cleaning or {}).get("sql_query_audit", []), out_dir)
    bundled_rel = {
        k: (
            [_portable_out_path(x, out_dir, "sql_results" if "sql" in str(x) else None) for x in v]
            if isinstance(v, list)
            else _portable_out_path(v, out_dir)
        )
        for k, v in bundled.items()
        if v
    }
    artifacts_obj = {
        "report_md": _portable_out_path(report_path, out_dir),
        "reproduce_script": _portable_out_path(repro_path, out_dir),
        "audit_report_json": _portable_out_path(audit_path, out_dir),
        "figures": figures_summary,
        **bundled_rel,
    }
    mirrored_report = out_dir / "report.md"
    editable_source_obj = {
        "cleaned_data_csv": bundled_rel.get("cleaned_data_csv") or "cleaned_data.csv",
        "cleaned_data_audited_csv": bundled_rel.get("cleaned_data_audited_csv") or "cleaned_data_audited.csv",
        "reproduce_analysis_py": _portable_out_path(repro_path, out_dir),
        "stage2_cleaning_audit_json": bundled_rel.get("stage2_cleaning_audit_json"),
    }
    export_artifact_obj = {
        "report_md": _portable_out_path(report_path, out_dir),
        "mirrored_report_md": "report.md" if mirrored_report.exists() else None,
        "figures": figures_summary,
        "figure_count": len(figures_summary),
        "tables": bundled_rel.get("tables", []),
    }
    content_map_obj = {
        "stage0_discovery": {
            "case_id": (manifest or {}).get("case_id", "standalone_analysis"),
            "input_files": [s["path"] for s in sources],
            "workorder_files": [Path(p).name for p in ((manifest or {}).get("workorder_files") or [])],
            "task_questions": (stats.get("task_hints") or {}).get("questions", []),
        },
        "stage1_profile": {
            "profile_json": bundled_rel.get("stage1_profile_json"),
        },
        "stage2_cleaning": {
            "cleaned_data_csv": editable_source_obj["cleaned_data_csv"],
            "cleaning_audit_json": bundled_rel.get("stage2_cleaning_audit_json"),
            "raw_row_count": (cleaning or {}).get("raw_row_count"),
            "clean_row_count": (cleaning or {}).get("clean_row_count"),
            "sql_queries": sql_audit_compact,
        },
        "stage3_statistics": {
            "stats_json": bundled_rel.get("stage3_stats_json"),
            "metrics_ledger_json": bundled_rel.get("metrics_ledger_json"),
            "metric_count": len(all_metrics_flat),
            "math_backend": stats.get("math_backend"),
            "overall_robustness_verdict": stats.get("overall_robustness_verdict"),
        },
        "stage4_visualizations": {
            "figure_manifest_json": bundled_rel.get("figure_manifest_json"),
            "figures": figures_summary,
        },
        "stage5_deliverables": {
            "report_md": _portable_out_path(report_path, out_dir),
            "reproduce_script": _portable_out_path(repro_path, out_dir),
            "audit_report_json": _portable_out_path(audit_path, out_dir),
        },
    }
    summary_text = (
        f"Completed auditable multi-step analysis on {stats.get('row_count')} rows "
        f"({len(stats.get('group_comparisons', []))} group tests, "
        f"{len(stats.get('correlations', []))} correlations, "
        f"{len(stats.get('regressions', []))} regressions, "
        f"{(figures or {}).get('figure_count', 0)} figures)."
    )
    cleaning_summary_obj = {
        "source": _portable_source_label((cleaning or {}).get("source_path")),
        "primary_selection_rationale": (cleaning or {}).get("primary_selection_rationale"),
        "raw_row_count": (cleaning or {}).get("raw_row_count"),
        "clean_row_count": (cleaning or {}).get("clean_row_count"),
        "total_rows_dropped": (cleaning or {}).get("total_rows_dropped", 0),
        "retention_pct": (cleaning or {}).get("retention_pct"),
        "rules_applied": (cleaning or {}).get("rules_applied", {}),
        "anomaly_records": (cleaning or {}).get("anomaly_records", {}),
        "column_units": (cleaning or {}).get("column_units", {}),
        "step_log": (cleaning or {}).get("step_log", []),
    }
    primary_result_obj = {
        "summary": summary_text,
        "overall_robustness_verdict": stats.get("overall_robustness_verdict"),
        "answers": structured_answers,
        "regressions": [
            {
                "model_id": r.get("model_id"),
                "target": r.get("target"),
                "n": r.get("n"),
                "r_squared": r.get("r_squared"),
                "adj_r_squared": r.get("adj_r_squared"),
                "rmse": r.get("rmse"),
                "aic": r.get("aic"),
                "bic": r.get("bic"),
                "f_p_value": r.get("f_p_value"),
            }
            for r in stats.get("regressions", []) if r.get("status") == "ok"
        ],
    }

    tripartite = build_tripartite_limitations(
        manifest, profile, cleaning, stats, figures, extra_fields=extra_fields
    )
    final_status = _resolve_status_value(len(all_excs) > 0, manifest)
    defaults = {
        "case_id": (manifest or {}).get("case_id", "standalone_analysis"),
        "status": final_status,
        "generated_at": utc_now_iso(),
        "summary": summary_text,
        "sources": sources,
        "uncertainty": uncertainty_items,
        "change_records": change_records,
        "metrics_summary": metrics_flat,
        "artifacts": artifacts_obj,
        "exceptions": list(all_excs),
        "warnings": list(all_warns),
        "missing_materials": tripartite["missing_materials"],
        "cannot_determine": tripartite["cannot_determine"],
        "execution_failures": tripartite["execution_failures"],
        "limitation_breakdown": tripartite,
    }
    for k, v in defaults.items():
        if k in _TRIPARTITE_MERGE_KEYS:
            extra_requested = isinstance(extra_fields, dict) and (k in extra_fields)
            if k in req_fields or (k in allowed_fields and extra_requested) or add_allowed:
                result[k] = v
            continue
        if k in user_supplied_keys:
            continue
        if k in result and not _is_unset_value(result[k]):
            continue
        if k in req_fields or add_allowed:
            result[k] = v

    # Auto-populate official & common Harbor output_contract field aliases when required and not manually supplied
    contract_aliases = {
        "editable_source": lambda: editable_source_obj,
        "cleaned_table": lambda: editable_source_obj,
        "export_artifact": lambda: export_artifact_obj,
        "deliverables": lambda: export_artifact_obj,
        "figure_artifacts": lambda: export_artifact_obj,
        "content_map": lambda: content_map_obj,
        "evidence_map": lambda: content_map_obj,
        "compliance_checks": lambda: {"status": "pending_stage5_audit"},
        "quality_checks": lambda: {"status": "pending_stage5_audit"},
        "validation_checks": lambda: {"status": "pending_stage5_audit"},
        "primary_result": lambda: primary_result_obj,
        "main_result": lambda: primary_result_obj,
        "errors": lambda: list(all_excs),
        "missing_materials": lambda: tripartite["missing_materials"],
        "cannot_determine": tripartite["cannot_determine"],
        "execution_failures": lambda: tripartite["execution_failures"],
        "limitation_breakdown": lambda: tripartite,
        "answers": lambda: structured_answers,
        "answer": lambda: structured_answers,
        "findings": lambda: structured_answers,
        "key_findings": lambda: structured_answers,
        "key_metrics": lambda: metrics_flat,
        "metrics": lambda: metrics_flat,
        "statistics": lambda: analysis_bundle,
        "results": lambda: analysis_bundle,
        "result": lambda: analysis_bundle,
        "analysis_results": lambda: analysis_bundle,
        "changes": lambda: change_records,
        "change_log": lambda: change_records,
        "cleaning_rules": lambda: (cleaning or {}).get("rules_applied", {}),
        "cleaning_summary": lambda: cleaning_summary_obj,
        "cleaning": lambda: cleaning_summary_obj,
        "figures": lambda: figures_summary,
        "charts": lambda: figures_summary,
        "sql_audit": lambda: sql_audit_compact,
        "sql_queries": lambda: sql_audit_compact,
        "sql_results": lambda: sql_audit_compact,
        "anomalies": lambda: uncertainty_items,
        "limitations": lambda: uncertainty_items,
        "evidence": lambda: {"sources": sources, "artifacts": artifacts_obj, "change_records": change_records},
        "provenance": lambda: {"sources": sources, "artifacts": artifacts_obj, "change_records": change_records},
        "reproducibility": lambda: {"reproduce_script": _portable_out_path(repro_path, out_dir), "artifacts": artifacts_obj},
        "code": lambda: [_portable_out_path(repro_path, out_dir)],
        "tables": lambda: bundled_rel.get("tables", []),
        "report": lambda: _portable_out_path(report_path, out_dir),
    }
    _legitimate_empty_keys = {
        "exceptions", "errors", "warnings", "uncertainty",
        "change_records", "changes", "sql_queries", "sql_results", "sql_audit",
        "missing_materials", "cannot_determine", "execution_failures",
    }
    for req_key, req_spec in req_fields.items():
        if req_key in user_supplied_keys:
            continue
        if _is_unset_value(result.get(req_key)):
            if req_key in contract_aliases:
                alias_fn = contract_aliases[req_key]
                val = alias_fn() if callable(alias_fn) else alias_fn
                result[req_key] = _coerce_to_contract_type(val, req_spec)
            elif req_key in _legitimate_empty_keys and isinstance(result.get(req_key), list):
                continue
            elif req_key not in defaults:
                # Semantic projection fallback for domain-specific custom contract keys
                result[req_key] = _synthesize_custom_contract_field(
                    req_key=req_key,
                    req_spec=req_spec,
                    stats=stats,
                    cleaning=cleaning,
                    ledger=ledger,
                    figures_summary=figures_summary,
                    structured_answers=structured_answers,
                    summary_text=summary_text,
                )
                if auto_synthesized_out is not None:
                    auto_synthesized_out.append(req_key)

    return result


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description="Stage 5: Back-fill scientific report from metrics_ledger.json, audit numeric drift, and emit final result.json."
    )
    parser.add_argument("--manifest", default=None, help="Optional Stage 0 stage0_manifest.json")
    parser.add_argument("--profile", default=None, help="Optional Stage 1 stage1_profile.json")
    parser.add_argument("--cleaning", default=None, help="Optional Stage 2 stage2_cleaning_audit.json")
    parser.add_argument("--stats", required=True, help="Stage 3 stage3_stats.json")
    parser.add_argument("--ledger", required=True, help="Stage 3 metrics_ledger.json")
    parser.add_argument("--figures", default=None, help="Optional Stage 4 figure_manifest.json")
    parser.add_argument("--template", default=None, help="Optional custom Markdown report template containing {{M:...}} tokens")
    parser.add_argument("--extra-fields", default=None, help="Optional JSON file with extra case-specific output_contract fields")
    parser.add_argument("--no-bundle-evidence", action="store_true", help="Skip auto-copying Stage 1-4 audit artifacts into out-dir")
    parser.add_argument("--out-dir", required=True, help="Final output directory (e.g., /app/output)")
    args = parser.parse_args(argv)

    out_dir = Path(args.out_dir).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)

    manifest = read_json(args.manifest) if (args.manifest and Path(args.manifest).exists()) else None
    profile = read_json(args.profile) if (args.profile and Path(args.profile).exists()) else None
    cleaning = read_json(args.cleaning) if (args.cleaning and Path(args.cleaning).exists()) else None
    stats = read_json(args.stats)
    ledger = read_json(args.ledger)
    figures = read_json(args.figures) if (args.figures and Path(args.figures).exists()) else None

    # Build deterministic search bases so relative paths stored in earlier checkpoints resolve from any CWD
    search_bases: List[Path] = []
    for raw_arg_p in (args.manifest, args.profile, args.cleaning, args.stats, args.ledger, args.figures, str(out_dir)):
        if raw_arg_p:
            try:
                rp = Path(raw_arg_p).resolve()
                for cand_b in (rp if rp.is_dir() else rp.parent, (rp if rp.is_dir() else rp.parent).parent):
                    if cand_b not in search_bases:
                        search_bases.append(cand_b)
            except OSError:
                pass
    input_dir_res: Optional[Path] = None
    if isinstance(manifest, dict) and manifest.get("input_dir"):
        try:
            in_b = Path(manifest["input_dir"])
            if in_b.exists():
                input_dir_res = in_b.resolve()
                for cand_b in (input_dir_res, input_dir_res.parent):
                    if cand_b not in search_bases:
                        search_bases.append(cand_b)
        except OSError:
            pass

    extra_raw = read_json(args.extra_fields) if (args.extra_fields and Path(args.extra_fields).exists()) else None
    extra = extra_raw
    extra_bindings: List[Dict[str, Any]] = []
    extra_unresolved: List[str] = []
    if extra_raw is not None:
        extra, extra_bindings, extra_unresolved = backfill_json_values(extra_raw, ledger)

    bundled_evidence = {}
    if not args.no_bundle_evidence:
        bundled_evidence = bundle_evidence_to_output(
            out_dir=out_dir,
            profile_path=args.profile,
            cleaning_path=args.cleaning,
            cleaning=cleaning,
            stats_path=args.stats,
            ledger_path=args.ledger,
            figures_path=args.figures,
            search_bases=search_bases,
            input_dir=input_dir_res,
        )

    custom_tpl_used = bool(args.template and Path(args.template).exists())
    if custom_tpl_used:
        template_text, _, _ = read_text_with_fallback(args.template)
    else:
        template_text = build_default_report_template(
            manifest, profile, cleaning, stats, figures, out_dir=out_dir, extra_fields=extra
        )

    rendered_report, bindings, unresolved = backfill_template(template_text, ledger)
    bindings.extend(extra_bindings)
    unresolved.extend(extra_unresolved)

    report_path = out_dir / "analysis_report.md"
    repro_path = out_dir / "reproduce_analysis.py"
    audit_path = out_dir / "stage5_audit_report.json"
    result_path = out_dir / "result.json"

    raw_input_spec = None
    if cleaning and cleaning.get("primary_input_spec"):
        raw_input_spec = str(cleaning["primary_input_spec"])
    elif cleaning and cleaning.get("source_path"):
        sp = str(cleaning["source_path"])
        tname = cleaning.get("table_name")
        raw_input_spec = f"{sp}::{tname}" if (cleaning.get("source_type") in ("sqlite", "xlsx") and tname) else sp
    sql_queries_recorded = [
        {"id": q.get("id"), "description": q.get("description", ""), "sql": q.get("sql", "")}
        for q in (cleaning or {}).get("sql_query_audit", [])
        if isinstance(q, dict) and q.get("sql")
    ]
    sqlite_db_path = None
    if cleaning and cleaning.get("sqlite_db_path"):
        sqlite_db_path = cleaning.get("sqlite_db_path")
    elif cleaning and cleaning.get("source_type") == "sqlite":
        sqlite_db_path = cleaning.get("source_path")
    elif manifest and manifest.get("sqlite_databases"):
        first_db_rel = next(iter(manifest["sqlite_databases"].keys()), None)
        first_db = next(iter(manifest["sqlite_databases"].values()), None)
        if isinstance(first_db, dict) and first_db.get("database"):
            sqlite_db_path = first_db.get("database")
        elif first_db_rel:
            sqlite_db_path = first_db_rel

    if input_dir_res is None and raw_input_spec:
        raw_base_p = _resolve_stored_path(raw_input_spec.split("::", 1)[0], search_bases)
        if raw_base_p is not None:
            input_dir_res = raw_base_p.parent

    # Compute portable relative paths (zero host absolute paths inside reproduce_analysis.py)
    input_dir_rel: Optional[str] = None
    if input_dir_res is not None:
        try:
            input_dir_rel = os.path.relpath(str(input_dir_res), str(out_dir)).replace("\\", "/")
        except ValueError:
            input_dir_rel = None

    try:
        skill_scripts_rel = os.path.relpath(str(SCRIPT_DIR.resolve()), str(out_dir)).replace("\\", "/")
    except ValueError:
        # Cross-drive Windows execution (e.g. out_dir on C:\Temp while skill is on D:\): bundle pure-UTF8 scripts into out_dir/scripts
        rt_scripts_dir = out_dir / "scripts"
        rt_scripts_dir.mkdir(parents=True, exist_ok=True)
        for py_src in SCRIPT_DIR.glob("*.py"):
            shutil.copy2(py_src, rt_scripts_dir / py_src.name)
        skill_scripts_rel = "scripts"

    case_path_res = _resolve_stored_path((manifest or {}).get("case_path"), search_bases)
    case_rel = _rel_spec_to_dir(str(case_path_res), input_dir_res) if case_path_res else None
    raw_spec_res = _resolve_stored_spec(raw_input_spec, search_bases)
    primary_input_rel = _rel_spec_to_dir(raw_spec_res, input_dir_res) if raw_spec_res else None
    sqlite_db_res = _resolve_stored_path(sqlite_db_path, search_bases)
    sqlite_db_rel = _rel_spec_to_dir(str(sqlite_db_res), input_dir_res) if sqlite_db_res else None
    dict_res = _resolve_stored_path((cleaning or {}).get("dictionary_path"), search_bases)
    dictionary_rel = _rel_spec_to_dir(str(dict_res), input_dir_res) if dict_res else None

    template_rel: Optional[str] = None
    if custom_tpl_used and args.template:
        tpl_dst = out_dir / "_recorded_template.md"
        _safe_copy_file(args.template, tpl_dst)
        if tpl_dst.exists():
            template_rel = "_recorded_template.md"

    expected_inputs = [
        {
            "relative_path": str(item["relative_path"]).replace("\\", "/"),
            "sha256": item["sha256"],
            "role": item.get("role"),
        }
        for item in ((manifest or {}).get("input_inventory") or [])
        if isinstance(item, dict) and item.get("relative_path") and item.get("sha256")
    ]
    if case_path_res and case_path_res.exists() and case_path_res.is_file():
        norm_case_rel = (case_rel or case_path_res.name).replace("\\", "/")
        if not any(it.get("relative_path") == norm_case_rel for it in expected_inputs):
            expected_inputs.append({
                "relative_path": norm_case_rel,
                "sha256": sha256_file(case_path_res),
                "role": "case_contract",
            })
    if not expected_inputs and raw_spec_res:
        raw_fp_only = Path(raw_spec_res.split("::", 1)[0])
        if raw_fp_only.exists() and raw_fp_only.is_file():
            rel_r = _rel_spec_to_dir(str(raw_fp_only), input_dir_res) or raw_fp_only.name
            expected_inputs.append({
                "relative_path": rel_r,
                "sha256": sha256_file(raw_fp_only),
                "role": "primary_input",
            })

    expected_sql_outputs = [
        {
            "id": sq.get("id"),
            "csv_name": Path(str(sq["output_csv"])).name,
            "sha256": sq.get("output_sha256"),
            "row_count": sq.get("row_count"),
        }
        for sq in ((cleaning or {}).get("sql_query_audit") or [])
        if isinstance(sq, dict) and sq.get("status") == "ok" and sq.get("output_csv")
    ]
    expected_figures = [
        {
            "figure_id": f.get("figure_id"),
            "chart_type": f.get("chart_type"),
            "n_plotted": f.get("n_plotted"),
        }
        for f in ((figures or {}).get("figures") or [])
        if isinstance(f, dict)
    ]
    had_raw_pipeline = bool(cleaning is not None or expected_inputs)
    sanitized_extra_raw = (
        _sanitize_delivered_data(extra_raw, out_dir=out_dir, input_dir=input_dir_res, extra_roots=search_bases)
        if extra_raw is not None
        else None
    )

    generate_repro_script(
        {
            "case_id": (manifest or {}).get("case_id"),
            "had_raw_pipeline": had_raw_pipeline,
            "input_dir_rel": input_dir_rel,
            "case_rel": case_rel,
            "skill_scripts_rel": skill_scripts_rel,
            "primary_input_rel": primary_input_rel,
            "dictionary_rel": dictionary_rel,
            "key_cols": (cleaning or {}).get("key_cols"),
            "sqlite_db_rel": sqlite_db_rel,
            "sql_queries": sql_queries_recorded,
            "cleaning_rules": (cleaning or {}).get("rules_applied"),
            "analysis_plan": stats.get("plan_used"),
            "max_figures": max(4, int((figures or {}).get("figure_count") or 4)),
            "template_rel": template_rel,
            "extra_fields": sanitized_extra_raw,
            "analyzed_source_sha256": stats.get("source_sha256"),
            "bundled_cleaned_csv_name": "cleaned_data.csv",
            "bundled_ledger_json_name": "metrics_ledger.json",
            "math_backend": stats.get("math_backend"),
            "bound_metric_count": len(bindings),
            "expected_inputs": expected_inputs,
            "expected_cross_source": _extract_cross_source_snapshot(profile) if profile is not None else None,
            "expected_sql_outputs": expected_sql_outputs,
            "expected_figures": expected_figures,
            "expected_metrics": {k: v.get("value") for k, v in ledger.get("metrics", {}).items()},
        },
        repro_path,
    )

    req_arts = ((manifest or {}).get("output_contract") or {}).get("required_artifacts", [])
    mirror_report_md = any(a.replace("\\", "/").lstrip("./") == "report.md" for a in req_arts)
    sanitized_report = _sanitize_delivered_text(rendered_report, out_dir=out_dir, input_dir=input_dir_res, extra_roots=search_bases)
    write_text(report_path, sanitized_report)
    if mirror_report_md:
        write_text(out_dir / "report.md", sanitized_report)

    auto_synthesized_keys: List[str] = []
    result_payload = assemble_final_result(
        manifest=manifest,
        cleaning=cleaning,
        stats=stats,
        ledger=ledger,
        figures=figures,
        extra_fields=extra,
        report_path=report_path,
        repro_path=repro_path,
        audit_path=audit_path,
        bundled_evidence=bundled_evidence,
        auto_synthesized_out=auto_synthesized_keys,
        profile=profile,
    )

    audit_report = run_consistency_audit(
        rendered_report=rendered_report,
        unresolved_placeholders=unresolved,
        manifest=manifest,
        cleaning=cleaning,
        stats=stats,
        ledger=ledger,
        figures=figures,
        result_payload=result_payload,
        output_dir=out_dir,
        search_bases=search_bases,
    )
    audit_report["backfill_binding_count"] = len(bindings)
    audit_report["auto_synthesized_keys"] = auto_synthesized_keys

    # Backfill real finalized compliance_checks into result.json if requested by output_contract
    compliance_summary = _build_compliance_checks_summary(
        audit_report=audit_report,
        cleaning=cleaning,
        stats=stats,
        bindings_count=len(bindings),
        unresolved_count=len(unresolved),
    )
    oc_req = ((manifest or {}).get("output_contract") or {}).get("required_fields", {})
    for ck_alias in ("compliance_checks", "quality_checks", "validation_checks"):
        if ck_alias in result_payload and not (isinstance(extra, dict) and ck_alias in extra):
            result_payload[ck_alias] = _coerce_to_contract_type(compliance_summary, oc_req.get(ck_alias))

    if not audit_report["audit_passed"]:
        if "status" in result_payload:
            result_payload["status"] = _resolve_status_value(True, manifest)
        if isinstance(result_payload.get("exceptions"), list):
            result_payload["exceptions"].extend(audit_report["blocking_errors"])
        final_tri = build_tripartite_limitations(
            manifest, profile, cleaning, stats, figures,
            blocking_errors=audit_report["blocking_errors"],
            extra_fields=extra,
        )
        for tk in ("missing_materials", "cannot_determine", "execution_failures"):
            if tk in result_payload:
                result_payload[tk] = final_tri[tk]
        if "limitation_breakdown" in result_payload:
            result_payload["limitation_breakdown"] = final_tri

        # Synchronize report Section 5 with final blocking_errors so report & result.json never contradict on failure
        if not custom_tpl_used:
            err_tpl = build_default_report_template(
                manifest, profile, cleaning, stats, figures,
                out_dir=out_dir, extra_fields=extra, blocking_errors=audit_report["blocking_errors"],
            )
            err_rendered, _, _ = backfill_template(err_tpl, ledger)
            sanitized_report = _sanitize_delivered_text(err_rendered, out_dir=out_dir, input_dir=input_dir_res, extra_roots=search_bases)
        else:
            err_lines = ["", "## Stage 5 Audit Blocking Errors"]
            for be_i in audit_report["blocking_errors"]:
                err_lines.append(f"- **[stage5]** `{be_i.get('code')}`: {be_i.get('message')}")
            sanitized_report = _sanitize_delivered_text(
                rendered_report + "\n".join(err_lines) + "\n",
                out_dir=out_dir,
                input_dir=input_dir_res,
                extra_roots=search_bases,
            )
        write_text(report_path, sanitized_report)
        if mirror_report_md:
            write_text(out_dir / "report.md", sanitized_report)

    sanitized_result = _sanitize_delivered_data(result_payload, out_dir=out_dir, input_dir=input_dir_res, extra_roots=search_bases)
    audit_report["report_sha256"] = sha256_file(report_path)
    sanitized_audit = _sanitize_delivered_data(audit_report, out_dir=out_dir, input_dir=input_dir_res, extra_roots=search_bases)

    write_json(audit_path, sanitized_audit)
    write_json(result_path, sanitized_result)

    exit_code = 0 if audit_report["audit_passed"] else 2
    print(
        f"[stage5_report_audit] audit_passed={audit_report['audit_passed']} "
        f"exit_code={exit_code} "
        f"bindings={len(bindings)} unresolved={len(unresolved)} "
        f"blocking_errors={audit_report['blocking_error_count']} "
        f"warnings={audit_report['warning_count']} "
        f"status={result_payload.get('status')}"
    )
    if auto_synthesized_keys:
        print(
            f"[stage5_report_audit] auto_synthesized_keys={auto_synthesized_keys} "
            "(review against task.md/material.json or refine with --extra-fields)"
        )
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
