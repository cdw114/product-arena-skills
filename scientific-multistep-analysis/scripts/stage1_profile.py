#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
stage1_profile.py — Stage 1: Multi-source tabular & SQLite ingestion, schema &
unit alignment, data dictionary reconciliation, duplicate/missingness/outlier
profiling, and cross-source (e.g., CSV snapshot vs SQLite table) parity check.

Python 3.9+ stdlib only. No network calls.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import sys
from collections import Counter
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from common_io import (
    DEFAULT_MISSING_TOKENS,
    extract_unit_from_header,
    is_missing_value,
    list_sqlite_objects,
    list_xlsx_sheets,
    load_tabular_file,
    normalize_col_name,
    read_json,
    try_parse_float,
    utc_now_iso,
    write_json,
    write_text,
)


def percentile_linear(sorted_vals: Sequence[float], p: float) -> Optional[float]:
    n = len(sorted_vals)
    if n == 0:
        return None
    if n == 1:
        return float(sorted_vals[0])
    pos = (n - 1) * p
    lo = int(math.floor(pos))
    hi = int(math.ceil(pos))
    if lo == hi:
        return float(sorted_vals[lo])
    frac = pos - lo
    return float(sorted_vals[lo] * (1.0 - frac) + sorted_vals[hi] * frac)


def numeric_summary(vals: Sequence[float]) -> Dict[str, Any]:
    n = len(vals)
    if n == 0:
        return {"n": 0}
    sv = sorted(vals)
    mean = sum(sv) / n
    if n > 1:
        var = sum((x - mean) ** 2 for x in sv) / (n - 1)
        sd = math.sqrt(var)
    else:
        var = 0.0
        sd = 0.0
    q25 = percentile_linear(sv, 0.25)
    med = percentile_linear(sv, 0.50)
    q75 = percentile_linear(sv, 0.75)
    iqr = (q75 - q25) if (q75 is not None and q25 is not None) else 0.0

    # IQR outliers (1.5 * IQR)
    iqr_low = q25 - 1.5 * iqr if q25 is not None else None
    iqr_high = q75 + 1.5 * iqr if q75 is not None else None
    iqr_outliers = (
        sum(1 for x in sv if x < iqr_low or x > iqr_high)
        if (iqr > 0 and iqr_low is not None and iqr_high is not None)
        else 0
    )

    # Robust MAD outliers (|0.6745*(x - median)/MAD| > 3.5)
    abs_devs = sorted(abs(x - med) for x in sv) if med is not None else []
    mad = percentile_linear(abs_devs, 0.50) if abs_devs else 0.0
    mad_outliers = (
        sum(1 for x in sv if abs(0.6745 * (x - med) / mad) > 3.5)
        if (mad and mad > 0 and med is not None)
        else 0
    )

    return {
        "n": n,
        "min": round(sv[0], 6),
        "q25": round(q25, 6) if q25 is not None else None,
        "median": round(med, 6) if med is not None else None,
        "q75": round(q75, 6) if q75 is not None else None,
        "max": round(sv[-1], 6),
        "mean": round(mean, 6),
        "sd": round(sd, 6),
        "iqr": round(iqr, 6),
        "mad": round(mad, 6) if mad is not None else None,
        "zero_variance": (sd == 0.0),
        "iqr_1_5_outlier_count": iqr_outliers,
        "mad_3_5_outlier_count": mad_outliers,
    }


def profile_table(
    loaded: Dict[str, Any],
    missing_tokens: Optional[Sequence[str]] = None,
    key_cols: Optional[Sequence[str]] = None,
) -> Dict[str, Any]:
    cols: List[str] = loaded["columns"]
    rows: List[Dict[str, Any]] = loaded["rows"]
    n_rows = len(rows)
    mtoks = set(t.lower() for t in missing_tokens) if missing_tokens else DEFAULT_MISSING_TOKENS

    col_profiles: List[Dict[str, Any]] = []
    warnings = list(loaded.get("warnings", []))
    exceptions = list(loaded.get("exceptions", []))

    for col in cols:
        missing_count = 0
        non_missing_strs: List[str] = []
        numeric_vals: List[float] = []
        non_numeric_samples: List[str] = []
        int_like_count = 0
        bool_like_count = 0

        for r in rows:
            raw_v = r.get(col)
            if is_missing_value(raw_v, mtoks):
                missing_count += 1
                continue
            s = str(raw_v).strip()
            non_missing_strs.append(s)
            low = s.lower()
            if low in ("true", "false"):
                bool_like_count += 1
            fval, ok = try_parse_float(raw_v, mtoks)
            if ok and fval is not None:
                numeric_vals.append(fval)
                if float(int(fval)) == fval and "." not in s and "e" not in low:
                    int_like_count += 1
            else:
                if len(non_numeric_samples) < 5 and s not in non_numeric_samples:
                    non_numeric_samples.append(s)

        n_non_missing = len(non_missing_strs)
        distinct_count = len(set(non_missing_strs))

        if n_non_missing == 0:
            inferred_type = "empty"
        elif bool_like_count == n_non_missing:
            inferred_type = "boolean"
        elif len(numeric_vals) == n_non_missing:
            inferred_type = "integer" if int_like_count == n_non_missing else "float"
        elif len(numeric_vals) > 0 and (len(numeric_vals) / n_non_missing) >= 0.7:
            inferred_type = "mixed_numeric_text"
            warnings.append({
                "code": "MIXED_TYPE_COLUMN",
                "column": col,
                "numeric_count": len(numeric_vals),
                "non_numeric_count": n_non_missing - len(numeric_vals),
                "non_numeric_examples": non_numeric_samples,
                "message": (
                    f"Column '{col}' is predominantly numeric ({len(numeric_vals)}/{n_non_missing}) "
                    f"but contains non-numeric tokens: {non_numeric_samples}."
                ),
            })
        else:
            inferred_type = "categorical"

        c_prof: Dict[str, Any] = {
            "column": col,
            "normalized_name": normalize_col_name(col),
            "detected_unit": extract_unit_from_header(col),
            "inferred_type": inferred_type,
            "non_missing_count": n_non_missing,
            "missing_count": missing_count,
            "missing_pct": round((missing_count / n_rows) * 100.0, 4) if n_rows > 0 else 0.0,
            "distinct_count": distinct_count,
            "is_constant": (distinct_count <= 1 and n_non_missing > 0),
        }
        if non_numeric_samples and inferred_type == "mixed_numeric_text":
            c_prof["non_numeric_examples"] = non_numeric_samples

        if inferred_type in ("integer", "float", "mixed_numeric_text") and numeric_vals:
            c_prof["numeric_summary"] = numeric_summary(numeric_vals)
            if c_prof["numeric_summary"].get("zero_variance"):
                warnings.append({
                    "code": "ZERO_VARIANCE_COLUMN",
                    "column": col,
                    "message": f"Numeric column '{col}' has zero variance (constant value).",
                })
        elif n_non_missing > 0:
            top = Counter(non_missing_strs).most_common(10)
            c_prof["top_values"] = [{"value": k, "count": v} for k, v in top]

        col_profiles.append(c_prof)

    # Exact duplicate row detection across all columns
    row_sigs: Dict[str, List[int]] = {}
    for idx, r in enumerate(rows):
        sig_tuple = tuple("" if is_missing_value(r.get(c), mtoks) else str(r.get(c)).strip() for c in cols)
        sig_hash = hashlib.sha256(json.dumps(sig_tuple, ensure_ascii=False).encode("utf-8")).hexdigest()
        row_sigs.setdefault(sig_hash, []).append(idx)

    dup_groups = [idxs for idxs in row_sigs.values() if len(idxs) > 1]
    exact_dup_extra_rows = sum(len(idxs) - 1 for idxs in dup_groups)
    dup_examples = [
        {"row_indices": idxs[:10], "occurrences": len(idxs)}
        for idxs in sorted(dup_groups, key=lambda x: x[0])[:10]
    ]
    if exact_dup_extra_rows > 0:
        warnings.append({
            "code": "EXACT_DUPLICATE_ROWS_DETECTED",
            "duplicate_group_count": len(dup_groups),
            "extra_duplicate_rows": exact_dup_extra_rows,
            "message": (
                f"Detected {exact_dup_extra_rows} exact duplicate row(s) across {len(dup_groups)} group(s). "
                "Verify whether these represent genuine replicate observations or ingestion duplicates "
                "before deciding to drop, and report raw-vs-deduplicated sensitivity."
            ),
        })

    # Optional primary-key duplicate check
    pk_audit = None
    if key_cols:
        missing_keys = [k for k in key_cols if k not in cols]
        if missing_keys:
            exceptions.append({
                "code": "MISSING_KEY_COLUMN",
                "missing_columns": missing_keys,
                "message": f"Requested key column(s) not found: {missing_keys}",
            })
        else:
            key_map: Dict[Tuple[str, ...], List[int]] = {}
            null_key_rows = 0
            for idx, r in enumerate(rows):
                vals = [r.get(k) for k in key_cols]
                if any(is_missing_value(v, mtoks) for v in vals):
                    null_key_rows += 1
                kt = tuple("" if v is None else str(v).strip() for v in vals)
                key_map.setdefault(kt, []).append(idx)
            pk_dups = [
                {"key": list(k), "row_indices": idxs[:10], "count": len(idxs)}
                for k, idxs in key_map.items()
                if len(idxs) > 1
            ]
            pk_audit = {
                "key_columns": list(key_cols),
                "null_key_rows": null_key_rows,
                "duplicate_key_groups": len(pk_dups),
                "extra_duplicate_key_rows": sum(d["count"] - 1 for d in pk_dups),
                "examples": pk_dups[:10],
            }

    return {
        "source_path": loaded["source_path"],
        "source_type": loaded["source_type"],
        "table_name": loaded["table_name"],
        "sha256": loaded["sha256"],
        "encoding": loaded["encoding"],
        "delimiter": loaded["delimiter"],
        "row_count": n_rows,
        "column_count": len(cols),
        "columns": cols,
        "column_profiles": col_profiles,
        "exact_duplicates": {
            "duplicate_group_count": len(dup_groups),
            "extra_duplicate_rows": exact_dup_extra_rows,
            "unique_row_count": len(row_sigs),
            "examples": dup_examples,
        },
        "primary_key_audit": pk_audit,
        "warnings": warnings,
        "exceptions": exceptions,
    }


def _extract_dictionary_fields(dict_payload: Any) -> List[Dict[str, Any]]:
    """Normalize supported JSON field-dictionary shapes into a list of field dicts."""
    expected_fields: List[Dict[str, Any]] = []
    if isinstance(dict_payload, dict):
        if isinstance(dict_payload.get("fields"), list):
            expected_fields = [f for f in dict_payload["fields"] if isinstance(f, dict)]
        elif isinstance(dict_payload.get("columns"), list):
            expected_fields = [f for f in dict_payload["columns"] if isinstance(f, dict)]
        elif isinstance(dict_payload.get("columns"), dict):
            for k, v in dict_payload["columns"].items():
                item = dict(v) if isinstance(v, dict) else {"description": str(v)}
                item.setdefault("name", k)
                expected_fields.append(item)
        else:
            for k, v in dict_payload.items():
                if isinstance(v, dict):
                    item = dict(v)
                    item.setdefault("name", k)
                    expected_fields.append(item)
    elif isinstance(dict_payload, list):
        expected_fields = [f for f in dict_payload if isinstance(f, dict)]
    return expected_fields


def build_dictionary_alias_map(dict_payload: Any) -> Tuple[Dict[str, str], Dict[str, str]]:
    """
    Build (exact_to_canonical, norm_to_canonical) maps from a field dictionary so
    cross-source comparison aligns aliased columns (e.g., 'FE_CO (%)' <-> 'fe_co_pct').
    """
    exact_map: Dict[str, str] = {}
    norm_buckets: Dict[str, set] = {}
    for ef in _extract_dictionary_fields(dict_payload):
        canon = str(ef.get("name") or ef.get("field") or ef.get("column") or "").strip()
        if not canon:
            continue
        aliases = [canon] + [str(a).strip() for a in ef.get("aliases", []) if a]
        for cand in aliases:
            exact_map[cand] = canon
            exact_map[cand.lower()] = canon
            nc = normalize_col_name(cand)
            if nc:
                norm_buckets.setdefault(nc, set()).add(canon)
    # Only include unambiguous normalized mappings
    norm_map = {nc: next(iter(canons)) for nc, canons in norm_buckets.items() if len(canons) == 1}
    return exact_map, norm_map


def _canonicalize_source_columns(
    columns: Sequence[str],
    dict_payload: Any = None,
) -> Dict[str, Dict[str, str]]:
    """Map source columns to canonical comparison keys using dictionary aliases when provided."""
    exact_map, norm_map = build_dictionary_alias_map(dict_payload) if dict_payload is not None else ({}, {})
    mapped: Dict[str, Dict[str, str]] = {}
    for col in columns:
        key = None
        mode = "normalized_header"
        if col in exact_map:
            key = exact_map[col]
            mode = "dictionary_exact"
        elif col.lower() in exact_map:
            key = exact_map[col.lower()]
            mode = "dictionary_casefold"
        else:
            nc = normalize_col_name(col)
            if nc in norm_map:
                key = norm_map[nc]
                mode = "dictionary_normalized"
            else:
                key = nc
                mode = "normalized_header"
        if key and key not in mapped:
            mapped[key] = {"raw": col, "match_mode": mode}
    return mapped


def reconcile_dictionary(
    table_prof: Dict[str, Any],
    dict_payload: Any,
    rows: Sequence[Dict[str, Any]],
) -> Dict[str, Any]:
    """Reconcile actual columns, types, units, and value bounds against a field dictionary."""
    expected_fields = _extract_dictionary_fields(dict_payload)

    actual_by_exact = {cp["column"]: cp for cp in table_prof["column_profiles"]}
    actual_by_norm = {cp["normalized_name"]: cp for cp in table_prof["column_profiles"]}

    field_mappings: List[Dict[str, Any]] = []
    matched_actual = set()
    missing_expected: List[str] = []

    for ef in expected_fields:
        canon = str(ef.get("name") or ef.get("field") or ef.get("column") or "").strip()
        if not canon:
            continue
        aliases = [canon] + [str(a) for a in ef.get("aliases", []) if a]
        matched_cp = None
        match_mode = "unmatched"
        for cand in aliases:
            if cand in actual_by_exact:
                matched_cp = actual_by_exact[cand]
                match_mode = "exact" if cand == canon else "alias_exact"
                break
        if matched_cp is None:
            for cand in aliases:
                nc = normalize_col_name(cand)
                if nc in actual_by_norm:
                    matched_cp = actual_by_norm[nc]
                    match_mode = "normalized_fuzzy"
                    break

        if matched_cp is None:
            missing_expected.append(canon)
            field_mappings.append({
                "canonical_name": canon,
                "source_column": None,
                "match_mode": "missing",
                "expected_type": ef.get("type"),
                "expected_unit": ef.get("unit"),
            })
            continue

        src_col = matched_cp["column"]
        matched_actual.add(src_col)
        exp_unit = ef.get("unit")
        det_unit = matched_cp.get("detected_unit")
        unit_status = "unspecified"
        if exp_unit and det_unit:
            unit_status = "match" if exp_unit.lower() == det_unit.lower() else "unit_mismatch"
        elif exp_unit and not det_unit:
            unit_status = "header_unit_absent"

        # Range & allowed-values checks
        out_of_range = 0
        invalid_cat = 0
        valid_min = ef.get("min")
        valid_max = ef.get("max")
        vr = ef.get("valid_range") or ef.get("range")
        if isinstance(vr, (list, tuple)) and len(vr) >= 2:
            if valid_min is None:
                valid_min = vr[0]
            if valid_max is None:
                valid_max = vr[1]
        allowed_vals = ef.get("allowed_values") or ef.get("enum")
        allowed_set = set(str(x) for x in allowed_vals) if isinstance(allowed_vals, list) else None

        if valid_min is not None or valid_max is not None or allowed_set is not None:
            for r in rows:
                v = r.get(src_col)
                if is_missing_value(v):
                    continue
                if valid_min is not None or valid_max is not None:
                    fv, ok = try_parse_float(v)
                    if ok and fv is not None:
                        if (valid_min is not None and fv < float(valid_min)) or (
                            valid_max is not None and fv > float(valid_max)
                        ):
                            out_of_range += 1
                if allowed_set is not None and str(v).strip() not in allowed_set:
                    invalid_cat += 1

        field_mappings.append({
            "canonical_name": canon,
            "source_column": src_col,
            "match_mode": match_mode,
            "expected_type": ef.get("type"),
            "inferred_type": matched_cp["inferred_type"],
            "expected_unit": exp_unit,
            "detected_unit": det_unit,
            "unit_status": unit_status,
            "out_of_range_count": out_of_range,
            "invalid_category_count": invalid_cat,
        })

    unexpected_extra = [c for c in table_prof["columns"] if c not in matched_actual]
    return {
        "expected_field_count": len(expected_fields),
        "matched_count": len(matched_actual),
        "missing_expected_columns": missing_expected,
        "unexpected_extra_columns": unexpected_extra,
        "field_mappings": field_mappings,
    }


def compare_two_sources(
    left_label: str,
    left_loaded: Dict[str, Any],
    right_label: str,
    right_loaded: Dict[str, Any],
    dict_payload: Any = None,
) -> Dict[str, Any]:
    """Compare two tables (e.g., CSV snapshot vs SQLite table) for schema & value parity.

    When `dict_payload` is supplied, aligns left and right headers to dictionary canonical
    field names via `aliases` before checking multiset and positional row parity.
    """
    l_cols = left_loaded["columns"]
    r_cols = right_loaded["columns"]
    l_canon = _canonicalize_source_columns(l_cols, dict_payload)
    r_canon = _canonicalize_source_columns(r_cols, dict_payload)
    shared_keys = [k for k in l_canon.keys() if k in r_canon]

    aligned_columns = [
        {
            "canonical": k,
            "left": l_canon[k]["raw"],
            "right": r_canon[k]["raw"],
            "left_match_mode": l_canon[k]["match_mode"],
            "right_match_mode": r_canon[k]["match_mode"],
            "header_identical": (l_canon[k]["raw"] == r_canon[k]["raw"]),
        }
        for k in shared_keys
    ]

    comp: Dict[str, Any] = {
        "left_source": left_label,
        "right_source": right_label,
        "left_rows": len(left_loaded["rows"]),
        "right_rows": len(right_loaded["rows"]),
        "row_count_match": (len(left_loaded["rows"]) == len(right_loaded["rows"])),
        "exact_columns_match": (l_cols == r_cols),
        "dictionary_alias_alignment_used": bool(dict_payload is not None),
        "aligned_columns": aligned_columns,
        "shared_normalized_columns": [
            {"normalized": k, "left": l_canon[k]["raw"], "right": r_canon[k]["raw"]}
            for k in shared_keys
        ],
        "left_only_columns": [v["raw"] for k, v in l_canon.items() if k not in r_canon],
        "right_only_columns": [v["raw"] for k, v in r_canon.items() if k not in l_canon],
    }

    if shared_keys and left_loaded["rows"] and right_loaded["rows"]:
        def _canon_val(v: Any) -> str:
            if is_missing_value(v):
                return ""
            fv, ok = try_parse_float(v)
            if ok and fv is not None:
                return f"{fv:.8g}"
            return str(v).strip()

        l_rows_sig = [
            tuple(_canon_val(r.get(l_canon[k]["raw"])) for k in shared_keys)
            for r in left_loaded["rows"]
        ]
        r_rows_sig = [
            tuple(_canon_val(r.get(r_canon[k]["raw"])) for k in shared_keys)
            for r in right_loaded["rows"]
        ]
        l_counter = Counter(l_rows_sig)
        r_counter = Counter(r_rows_sig)
        only_left = sum((l_counter - r_counter).values())
        only_right = sum((r_counter - l_counter).values())
        comp["multiset_parity"] = {
            "exact_multiset_match": (only_left == 0 and only_right == 0),
            "rows_only_in_left": only_left,
            "rows_only_in_right": only_right,
        }
        # If same row count, also check positional cell diffs (catches source-variant edits like Bezdek vs Fisher!)
        if len(l_rows_sig) == len(r_rows_sig):
            pos_diffs = []
            for idx, (ls, rs) in enumerate(zip(l_rows_sig, r_rows_sig)):
                if ls != rs:
                    changed_cols = [
                        {
                            "column": shared_keys[j],
                            "left_column": l_canon[shared_keys[j]]["raw"],
                            "right_column": r_canon[shared_keys[j]]["raw"],
                            "left_value": ls[j],
                            "right_value": rs[j],
                        }
                        for j in range(len(shared_keys))
                        if ls[j] != rs[j]
                    ]
                    pos_diffs.append({"row_index": idx, "differences": changed_cols})
            comp["positional_comparison"] = {
                "differing_row_count": len(pos_diffs),
                "sample_differences": pos_diffs[:10],
            }
    return comp


def expand_inputs(raw_specs: Sequence[str]) -> List[Tuple[str, Path, Optional[str]]]:
    """Expand --input arguments; a bare SQLite path expands to all its user tables & views."""
    targets: List[Tuple[str, Path, Optional[str]]] = []
    for spec in raw_specs:
        if "::" in spec:
            path_part, tbl = spec.split("::", 1)
            p = Path(path_part)
            targets.append((f"{p.name}::{tbl}", p, tbl))
        else:
            p = Path(spec)
            is_db = p.suffix.lower() in (".db", ".sqlite", ".sqlite3")
            if not is_db and p.exists() and p.is_file():
                try:
                    with open(p, "rb") as f:
                        is_db = (f.read(16) == b"SQLite format 3\x00")
                except OSError:
                    is_db = False
            if is_db and p.exists():
                db_info = list_sqlite_objects(p)
                names = list(db_info.get("tables", {}).keys()) + list(db_info.get("views", {}).keys())
                if names:
                    for tname in names:
                        targets.append((f"{p.name}::{tname}", p, tname))
                else:
                    targets.append((p.name, p, None))
            elif p.suffix.lower() == ".xlsx" and p.exists():
                x_info = list_xlsx_sheets(p)
                sheets = x_info.get("sheets", [])
                if sheets:
                    for sname in sheets:
                        targets.append((f"{p.name}::{sname}", p, sname))
                else:
                    targets.append((p.name, p, None))
            else:
                targets.append((p.name, p, None))
    return targets


def render_profile_markdown(report: Dict[str, Any]) -> str:
    lines = [
        "# Stage 1 — Data Profile, Schema Alignment & Cross-Source Audit",
        "",
        f"- Generated at: `{report['generated_at']}`",
        f"- Sources profiled: `{len(report['tables'])}`",
        "",
    ]
    for tbl in report["tables"]:
        lines.append(f"## Source: `{tbl['label']}` (`{tbl['source_type']}`)")
        lines.append(
            f"- Rows: `{tbl['row_count']}` | Columns: `{tbl['column_count']}` | "
            f"Exact duplicate extra rows: `{tbl['exact_duplicates']['extra_duplicate_rows']}` | "
            f"SHA-256: `{(tbl.get('sha256') or '')[:16]}...`"
        )
        lines.append("")
        lines.append("| Column | Inferred Type | Unit | Missing (%) | Distinct | Summary / Top Values |")
        lines.append("|---|---|---|---:|---:|---|")
        for cp in tbl["column_profiles"]:
            if "numeric_summary" in cp:
                ns = cp["numeric_summary"]
                summ = (
                    f"mean={ns.get('mean')}, sd={ns.get('sd')}, "
                    f"med={ns.get('median')}, IQR_out={ns.get('iqr_1_5_outlier_count')}"
                )
            elif "top_values" in cp:
                summ = ", ".join(f"{tv['value']}({tv['count']})" for tv in cp["top_values"][:3])
            else:
                summ = "all missing"
            lines.append(
                f"| `{cp['column']}` | {cp['inferred_type']} | {cp.get('detected_unit') or '-'} "
                f"| {cp['missing_count']} ({cp['missing_pct']:.1f}%) | {cp['distinct_count']} | {summ} |"
            )
        lines.append("")

    if report.get("cross_source_comparisons"):
        lines.append("## Cross-Source Parity Checks")
        lines.append("")
        for c in report["cross_source_comparisons"]:
            mp = c.get("multiset_parity", {})
            pc = c.get("positional_comparison", {})
            lines.append(
                f"- `{c['left_source']}` ({c['left_rows']} rows) vs `{c['right_source']}` "
                f"({c['right_rows']} rows): aligned_cols=`{len(c.get('aligned_columns', []))}`, "
                f"row_count_match=`{c['row_count_match']}`, "
                f"exact_multiset_match=`{mp.get('exact_multiset_match')}`, "
                f"differing_row_count=`{pc.get('differing_row_count', 'N/A')}`"
            )
        lines.append("")

    return "\n".join(lines) + "\n"


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description="Stage 1: Profile CSV/TSV/JSON/SQLite datasets, reconcile field dictionaries, and check cross-source parity."
    )
    parser.add_argument(
        "--input",
        action="append",
        required=True,
        help="Input dataset path (CSV/TSV/JSON/JSONL/SQLite or db.sqlite::table). Repeatable.",
    )
    parser.add_argument("--dictionary", default=None, help="Optional JSON data dictionary path")
    parser.add_argument("--key-cols", default=None, help="Comma-separated primary key column names to audit")
    parser.add_argument("--out-json", required=True, help="Output path for stage1_profile.json")
    parser.add_argument("--out-md", default=None, help="Optional Markdown summary path")
    args = parser.parse_args(argv)

    key_cols = [c.strip() for c in args.key_cols.split(",") if c.strip()] if args.key_cols else None
    dict_payload = None
    dict_warnings: List[Dict[str, Any]] = []
    if args.dictionary:
        dp = Path(args.dictionary)
        if dp.exists():
            try:
                dict_payload = read_json(dp)
            except Exception as exc:
                dict_warnings.append({
                    "code": "DICTIONARY_PARSE_ERROR",
                    "file": str(dp),
                    "message": str(exc),
                })
        else:
            dict_warnings.append({
                "code": "DICTIONARY_NOT_FOUND",
                "file": str(dp),
                "message": f"Data dictionary file not found: {dp}",
            })

    targets = expand_inputs(args.input)
    loaded_items: List[Tuple[str, Dict[str, Any]]] = []
    tables_out: List[Dict[str, Any]] = []
    all_warnings: List[Dict[str, Any]] = list(dict_warnings)
    all_exceptions: List[Dict[str, Any]] = []

    for label, path, tname in targets:
        loaded = load_tabular_file(path, sheet_or_table=tname)
        loaded_items.append((label, loaded))
        prof = profile_table(loaded, key_cols=key_cols)
        prof["label"] = label
        if loaded.get("source_type") == "sqlite" and tname:
            db_meta = list_sqlite_objects(path)
            t_meta = db_meta.get("tables", {}).get(tname) or db_meta.get("views", {}).get(tname)
            if isinstance(t_meta, dict):
                prof["sqlite_storage_types"] = t_meta.get("storage_types", {})
                anoms = t_meta.get("type_affinity_anomalies", [])
                if anoms:
                    prof["sqlite_type_affinity_anomalies"] = anoms
                    for an in anoms:
                        prof["warnings"].append({
                            "code": "SQLITE_TYPE_AFFINITY_ANOMALY",
                            "table": tname,
                            "column": an.get("column"),
                            "declared_type": an.get("declared_type"),
                            "storage_classes": an.get("storage_classes"),
                            "message": an.get("message"),
                        })
        if dict_payload is not None:
            prof["dictionary_reconciliation"] = reconcile_dictionary(prof, dict_payload, loaded["rows"])
        tables_out.append(prof)
        all_warnings.extend(prof["warnings"])
        all_exceptions.extend(prof["exceptions"])

    # Cross-source comparisons for any pairs sharing >= 2 canonicalized columns
    comparisons: List[Dict[str, Any]] = []
    for i in range(len(loaded_items)):
        for j in range(i + 1, len(loaded_items)):
            l_lab, l_data = loaded_items[i]
            r_lab, r_data = loaded_items[j]
            l_set = set(_canonicalize_source_columns(l_data["columns"], dict_payload).keys())
            r_set = set(_canonicalize_source_columns(r_data["columns"], dict_payload).keys())
            if len(l_set & r_set) >= 2:
                comparisons.append(
                    compare_two_sources(l_lab, l_data, r_lab, r_data, dict_payload=dict_payload)
                )

    report = {
        "stage": "stage1_profile",
        "generated_at": utc_now_iso(),
        "tables": tables_out,
        "cross_source_comparisons": comparisons,
        "warnings": all_warnings,
        "exceptions": all_exceptions,
    }
    write_json(args.out_json, report)
    if args.out_md:
        write_text(args.out_md, render_profile_markdown(report))

    print(
        f"[stage1_profile] tables={len(tables_out)} "
        f"cross_comparisons={len(comparisons)} "
        f"warnings={len(all_warnings)} "
        f"exceptions={len(all_exceptions)}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
