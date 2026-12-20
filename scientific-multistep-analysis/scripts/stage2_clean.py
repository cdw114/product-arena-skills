#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
stage2_clean.py — Stage 2: Declarative, auditable data cleaning with strict
rule precedence, immutable raw snapshot records, row-level lineage tracking,
divide-by-zero & zero-dispersion guards, and read-only SQLite query execution.

Rule precedence:
  1. Column alignment (renaming) & explicit unit conversions
  2. Missing-token standardization & strict type coercion
  3. Missing-value policy (keep_flag / drop_row / impute_median / impute_mean / impute_mode / impute_constant)
  4. Duplicate policy (keep_flag / drop_exact_keep_first / drop_by_keys_keep_first)
  5. Domain range & statistical outlier diagnostics/policy (flag / drop_row / clip / winsorize)
  6. Safe derived columns (ratio/difference/sum with divide-by-zero capture)

Python 3.9+ stdlib only. No network calls.
"""
from __future__ import annotations

import argparse
import copy
import json
import math
import re
import sqlite3
import sys
import time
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
    load_tabular_file,
    open_sqlite_readonly,
    read_json,
    sha256_file,
    try_parse_float,
    utc_now_iso,
    write_csv_rows,
    write_json,
)
from stage1_profile import numeric_summary, percentile_linear

_FORBIDDEN_SQL_RE = re.compile(
    r"\b(INSERT|UPDATE|DELETE|DROP|ALTER|CREATE|ATTACH|DETACH|VACUUM|REINDEX|BEGIN|COMMIT|ROLLBACK|SAVEPOINT|RELEASE)\b",
    re.IGNORECASE,
)
# Only block mutating REPLACE INTO / INSERT OR REPLACE, NOT SQLite's built-in string function REPLACE(x, y, z)
_FORBIDDEN_SQL_COMPOUND_RE = re.compile(
    r"\b(?:REPLACE\s+INTO|INSERT\s+OR\s+REPLACE)\b",
    re.IGNORECASE,
)
_SQL_TOKEN_RE = re.compile(
    r"'(?:''|[^'])*'|\"(?:\"\"|[^\"])*\"|--[^\n]*|/\*.*?\*/",
    re.DOTALL,
)
_READONLY_PRAGMAS_NO_ARG = {
    "database_list", "compile_options", "encoding",
    "user_version", "schema_version", "page_count", "page_size",
}
_READONLY_PRAGMAS_TBL_ARG = {
    "table_info", "table_xinfo", "index_list", "index_info", "foreign_key_list",
}
_READONLY_PRAGMAS_ALL = _READONLY_PRAGMAS_NO_ARG | _READONLY_PRAGMAS_TBL_ARG
_PRAGMA_STMT_RE = re.compile(
    r"^PRAGMA\s+(?:[A-Za-z_][A-Za-z0-9_]*\.)?([A-Za-z_][A-Za-z0-9_]*)\s*(?:\(([^()]*)\))?\s*$",
    re.IGNORECASE,
)
_CENSORED_LT_RE = re.compile(r"^\s*<=?\s*((?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?)\s*$")
_CENSORED_GT_RE = re.compile(r"^\s*>=?\s*((?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?)\s*$")
_CENSORED_QUAL_RE = re.compile(r"^\s*(?:ND|N\.D\.|BDL|BLOQ|<\s*LOD|<\s*DL|<\s*LOQ)\s*$", re.IGNORECASE)


def _strip_sql_comments_and_strings(sql: str) -> str:
    """Single-pass lexical scanner replacing strings/quoted identifiers with safe placeholders and comments with spaces."""
    def _repl(m: re.Match) -> str:
        tok = m.group(0)
        if tok.startswith("'"):
            return "''"
        if tok.startswith('"'):
            return '"_ident_"'
        return " "

    return _SQL_TOKEN_RE.sub(_repl, sql)


def is_readonly_sql(sql: str) -> Tuple[bool, str]:
    cleaned = _strip_sql_comments_and_strings(sql).strip()
    if not cleaned:
        return False, "Empty SQL statement."
    if "/*" in cleaned:
        return False, "Unclosed SQL block comment detected."
    # Disallow stacked multi-statements
    body = cleaned.rstrip(";").strip()
    if ";" in body:
        return False, "Multiple stacked SQL statements in a single query entry are disallowed."
    # Allow only SELECT, WITH ... SELECT, EXPLAIN [QUERY PLAN] <read-only stmt>, or allowlisted read-only PRAGMA
    check_body = body
    while True:
        m_exp = re.match(r"^EXPLAIN(?:\s+QUERY\s+PLAN)?\s+(.*)$", check_body, flags=re.IGNORECASE | re.DOTALL)
        if not m_exp:
            break
        check_body = m_exp.group(1).strip()
        if not check_body:
            return False, "Incomplete EXPLAIN statement in read-only mode."
    first_tok = check_body.split(None, 1)[0].upper().rstrip("(")
    if first_tok not in ("SELECT", "WITH", "PRAGMA"):
        return False, f"SQL must be read-only (SELECT/WITH/PRAGMA); got leading token '{first_tok}'."
    if first_tok == "PRAGMA":
        if "=" in check_body:
            return False, "Mutating PRAGMA assignment is forbidden in read-only query mode."
        mp = _PRAGMA_STMT_RE.match(check_body)
        if not mp:
            return False, "Unsupported or potentially mutating PRAGMA syntax in read-only mode."
        pname = mp.group(1).lower()
        parg = mp.group(2)
        if pname not in _READONLY_PRAGMAS_ALL:
            return False, f"PRAGMA '{pname}' is not in the read-only PRAGMA allowlist."
        if parg is not None:
            if pname not in _READONLY_PRAGMAS_TBL_ARG:
                return False, f"PRAGMA '{pname}(...)' argument form is forbidden in read-only mode."
            parg_s = parg.strip()
            if not parg_s or "," in parg_s or "=" in parg_s:
                return False, f"Invalid table argument for read-only PRAGMA '{pname}'."
        return True, "ok"
    mc = _FORBIDDEN_SQL_COMPOUND_RE.search(check_body)
    if mc:
        return False, f"Forbidden mutating SQL clause detected in read-only mode: '{mc.group(0)}'."
    m = _FORBIDDEN_SQL_RE.search(check_body)
    if m:
        return False, f"Forbidden SQL keyword detected in read-only mode: '{m.group(1)}'."
    return True, "ok"


def execute_readonly_sql_queries(
    db_path: Path,
    queries: Sequence[Dict[str, Any]],
    out_dir: Path,
) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    """Execute declarative read-only SQLite queries and save outputs + provenance."""
    logs: List[Dict[str, Any]] = []
    exceptions: List[Dict[str, Any]] = []
    out_dir.mkdir(parents=True, exist_ok=True)

    if not db_path.exists():
        exc = {
            "code": "SQLITE_DB_NOT_FOUND",
            "file": str(db_path),
            "message": f"SQLite database not found: {db_path}",
        }
        exceptions.append(exc)
        return logs, exceptions

    try:
        conn = open_sqlite_readonly(db_path)
    except sqlite3.Error as exc:
        exceptions.append({
            "code": "SQLITE_CONNECT_ERROR",
            "file": str(db_path),
            "message": str(exc),
        })
        return logs, exceptions

    try:
        for idx, q in enumerate(queries):
            qid = str(q.get("id") or f"query_{idx + 1}")
            sql = str(q.get("sql") or "").strip()
            desc = str(q.get("description") or "")
            ok_ro, reason = is_readonly_sql(sql)
            t0 = time.perf_counter()
            if not ok_ro:
                entry = {
                    "id": qid,
                    "description": desc,
                    "sql": sql,
                    "status": "rejected_unsafe_sql",
                    "error": reason,
                    "row_count": 0,
                    "output_csv": None,
                }
                logs.append(entry)
                exceptions.append({
                    "code": "SQL_READONLY_VIOLATION",
                    "query_id": qid,
                    "message": reason,
                })
                continue

            try:
                cur = conn.execute(sql)
                cols = [d[0] for d in cur.description or []]
                fetched = cur.fetchall()
                elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 2)
                rows = [dict(zip(cols, rec)) for rec in fetched]
                out_csv = (out_dir / f"sql_{qid}.csv").resolve()
                write_csv_rows(out_csv, cols, rows)
                logs.append({
                    "id": qid,
                    "description": desc,
                    "sql": sql,
                    "status": "ok",
                    "columns": cols,
                    "row_count": len(rows),
                    "elapsed_ms": elapsed_ms,
                    "output_csv": str(out_csv),
                    "output_sha256": sha256_file(out_csv),
                    "preview_rows": rows[:5],
                })
            except sqlite3.Error as exc:
                elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 2)
                logs.append({
                    "id": qid,
                    "description": desc,
                    "sql": sql,
                    "status": "error",
                    "error": str(exc),
                    "elapsed_ms": elapsed_ms,
                    "row_count": 0,
                    "output_csv": None,
                })
                exceptions.append({
                    "code": "SQL_QUERY_ERROR",
                    "query_id": qid,
                    "sql": sql,
                    "message": str(exc),
                })
    finally:
        conn.close()

    return logs, exceptions


def _numeric_column_values(rows: Sequence[Dict[str, Any]], col: str, mtoks: set) -> List[float]:
    vals: List[float] = []
    for r in rows:
        fv, ok = try_parse_float(r.get(col), mtoks)
        if ok and fv is not None:
            vals.append(fv)
    return vals


def _compile_sentinel_spec(tokens: Sequence[Any]) -> Tuple[set, List[float]]:
    """Compile sentinel tokens into (exact_text_lower, numeric_float_values) without altering non-matching values."""
    text_toks: set = set()
    num_toks: List[float] = []
    for tok in tokens:
        if tok is None or isinstance(tok, bool):
            continue
        if isinstance(tok, (int, float)):
            fv = float(tok)
            if math.isfinite(fv):
                if not any(math.isclose(fv, x, rel_tol=0.0, abs_tol=1e-12) for x in num_toks):
                    num_toks.append(fv)
                text_toks.add(str(tok).strip().lower())
            continue
        ts = str(tok).strip()
        if not ts:
            continue
        text_toks.add(ts.lower())
        try:
            fv = float(ts.replace(",", ""))
            if math.isfinite(fv):
                if not any(math.isclose(fv, x, rel_tol=0.0, abs_tol=1e-12) for x in num_toks):
                    num_toks.append(fv)
        except ValueError:
            pass
    return text_toks, num_toks


def _matches_sentinel_spec(val: Any, text_toks: set, num_toks: Sequence[float]) -> bool:
    """Match native numeric values, numerically equivalent strings (e.g., -999 vs -999.0), or exact sentinel strings."""
    if val is None or isinstance(val, bool):
        return False
    if isinstance(val, (int, float)):
        fv = float(val)
        if not math.isfinite(fv):
            return False
        return any(math.isclose(fv, sv, rel_tol=0.0, abs_tol=1e-12) for sv in num_toks)
    if isinstance(val, str):
        sv = val.strip()
        if not sv:
            return False
        if sv.lower() in text_toks:
            return True
        if num_toks:
            try:
                fv = float(sv.replace(",", ""))
                if math.isfinite(fv):
                    return any(math.isclose(fv, nv, rel_tol=0.0, abs_tol=1e-12) for nv in num_toks)
            except ValueError:
                pass
    return False


def run_cleaning_pipeline(
    loaded: Dict[str, Any],
    rules: Dict[str, Any],
) -> Dict[str, Any]:
    warnings: List[Dict[str, Any]] = list(loaded.get("warnings", []))
    exceptions: List[Dict[str, Any]] = list(loaded.get("exceptions", []))
    step_log: List[Dict[str, Any]] = []

    raw_cols = list(loaded["columns"])
    raw_rows = loaded["rows"]

    mtoks = set(DEFAULT_MISSING_TOKENS)
    for tok in rules.get("missing_tokens", []):
        mtoks.add(str(tok).strip().lower())

    # Attach immutable raw row index and audit columns
    work_rows: List[Dict[str, Any]] = []
    for idx, r in enumerate(raw_rows):
        rec = dict(r)
        rec["_raw_row_idx"] = idx
        rec["_is_exact_duplicate"] = False
        rec["_outlier_flags"] = []
        rec["_cleaning_notes"] = []
        work_rows.append(rec)

    cols = list(raw_cols)
    pre_numeric_stats: Dict[str, Any] = {}
    for c in cols:
        vs = _numeric_column_values(work_rows, c, mtoks)
        if vs:
            pre_numeric_stats[c] = numeric_summary(vs)

    # Track effective physical units per column (header units + dictionary/rule units -> renamed -> converted)
    column_units: Dict[str, Dict[str, Any]] = {}
    rule_units = rules.get("column_units") or {}
    if isinstance(rule_units, dict):
        for rk, rv in rule_units.items():
            if rk in raw_cols:
                u_str = rv.get("unit") if isinstance(rv, dict) else (str(rv).strip() if rv else "")
                if u_str:
                    column_units[rk] = {"unit": u_str, "from_unit": u_str, "converted": False}
    for c in raw_cols:
        u = extract_unit_from_header(c)
        if u:
            column_units[c] = {"unit": u, "from_unit": u, "converted": False}

    # ------------------------------------------------------------------
    # Step 2.1 — Column alignment (renaming), pre-unit sentinel masking, & explicit unit conversions
    # ------------------------------------------------------------------
    col_map: Dict[str, str] = rules.get("column_mapping") or {}
    active_col_map: Dict[str, str] = {}
    if col_map:
        renamed: List[Dict[str, str]] = []
        missing_src: List[str] = []
        for src, dst in col_map.items():
            if src not in cols:
                missing_src.append(src)
                exceptions.append({
                    "code": "MISSING_COLUMN",
                    "step": "2.1_column_mapping",
                    "column": src,
                    "message": f"Column mapping source '{src}' -> '{dst}' does not exist in input.",
                })
                continue
            if src == dst:
                continue
            cols = [dst if c == src else c for c in cols]
            for r in work_rows:
                r[dst] = r.pop(src, None)
            if src in column_units:
                column_units[dst] = column_units.pop(src)
            renamed.append({"from": src, "to": dst})
            active_col_map[src] = dst
        step_log.append({
            "step": "2.1_column_mapping",
            "rows_before": len(work_rows),
            "rows_after": len(work_rows),
            "renamed_columns": renamed,
            "missing_source_columns": missing_src,
        })

    def _eff_col(c: Any) -> Any:
        if isinstance(c, str):
            return c if c in cols else active_col_map.get(c, c)
        return c

    def _remap_col_list(items: Sequence[Any]) -> List[Any]:
        out_l: List[Any] = []
        for item in items:
            ec = _eff_col(item)
            if ec not in out_l:
                out_l.append(ec)
        return out_l

    def _remap_col_dict(d_in: Dict[str, Any]) -> Dict[str, Any]:
        out_d: Dict[str, Any] = {}
        for k_c, v_c in d_in.items():
            ec = _eff_col(k_c)
            if ec not in out_d or k_c == ec:
                out_d[ec] = v_c
        return out_d

    # Detect unique ID column (e.g., mix_id, sample_id) early for auditable sentinel/anomaly reporting
    row_id_col: Optional[str] = None
    for c_cand in cols:
        clow = c_cand.strip().lower()
        if clow in ("id", "row_id", "record_id", "sample_id", "mix_id") or clow.endswith("_id"):
            c_vals = [str(r.get(c_cand)).strip() for r in work_rows if not is_missing_value(r.get(c_cand), mtoks)]
            if len(c_vals) == len(work_rows) and len(set(c_vals)) == len(work_rows) and len(c_vals) > 0:
                row_id_col = c_cand
                break

    def _row_key_info(rec: Dict[str, Any]) -> Tuple[str, Any]:
        if row_id_col:
            return row_id_col, rec.get(row_id_col)
        return "row_num", rec["_raw_row_idx"] + 1

    # Mask global and column-scoped numeric/text sentinels on ORIGINAL scale BEFORE unit conversion
    global_sentinel_raw: List[Any] = []
    for tok in list(rules.get("missing_tokens") or []) + list(rules.get("sentinel_values") or []):
        if tok is None or isinstance(tok, bool):
            continue
        if isinstance(tok, str) and tok.strip().lower() in DEFAULT_MISSING_TOKENS:
            continue
        global_sentinel_raw.append(tok)
    global_sent_text, global_sent_num = _compile_sentinel_spec(global_sentinel_raw)

    col_sent_map: Dict[str, Tuple[set, List[float]]] = {}
    for raw_map_key in ("column_sentinel_values", "column_missing_tokens"):
        raw_cdict = rules.get(raw_map_key)
        if not isinstance(raw_cdict, dict):
            continue
        for c_k, c_toks in raw_cdict.items():
            eff_c = _eff_col(c_k)
            if eff_c not in cols:
                continue
            tok_seq = c_toks if isinstance(c_toks, list) else [c_toks]
            t_set, n_lst = _compile_sentinel_spec(tok_seq)
            prev_t, prev_n = col_sent_map.get(eff_c, (set(), []))
            merged_t = prev_t | t_set
            merged_n = list(prev_n)
            for nv in n_lst:
                if not any(math.isclose(nv, x, rel_tol=0.0, abs_tol=1e-12) for x in merged_n):
                    merged_n.append(nv)
            col_sent_map[eff_c] = (merged_t, merged_n)

    sentinel_values: List[Dict[str, Any]] = []
    if global_sent_text or global_sent_num or col_sent_map:
        sent_by_col: Dict[str, int] = {}
        for r in work_rows:
            rk_col, rk_val = _row_key_info(r)
            for c in cols:
                raw_v = r.get(c)
                if raw_v is None:
                    continue
                matched_scope: Optional[str] = None
                if c in col_sent_map and _matches_sentinel_spec(raw_v, col_sent_map[c][0], col_sent_map[c][1]):
                    matched_scope = "column"
                elif (global_sent_text or global_sent_num) and _matches_sentinel_spec(raw_v, global_sent_text, global_sent_num):
                    matched_scope = "global"
                if matched_scope is not None:
                    r[c] = None
                    sent_by_col[c] = sent_by_col.get(c, 0) + 1
                    r["_cleaning_notes"].append(f"sentinel_null:{c}={raw_v}")
                    sentinel_values.append({
                        "raw_row_idx": r["_raw_row_idx"],
                        "row_key_col": rk_col,
                        "row_key": rk_val,
                        "column": c,
                        "raw_value": raw_v,
                        "scope": matched_scope,
                    })
        if sentinel_values:
            step_log.append({
                "step": "2.1b_sentinel_standardization",
                "rows_before": len(work_rows),
                "rows_after": len(work_rows),
                "sentinel_cells_masked": len(sentinel_values),
                "by_column": sent_by_col,
            })

    unit_convs_raw = rules.get("unit_conversions") or []
    unit_convs: List[Dict[str, Any]] = []
    if isinstance(unit_convs_raw, dict):
        for col_k, spec_v in unit_convs_raw.items():
            if isinstance(spec_v, dict):
                item = dict(spec_v)
                item.setdefault("column", str(col_k))
                unit_convs.append(item)
    elif isinstance(unit_convs_raw, list):
        unit_convs = [u for u in unit_convs_raw if isinstance(u, dict)]
    unit_conv_by_col: Dict[str, Tuple[float, float]] = {}
    if unit_convs:
        conv_details = []
        for uc in unit_convs:
            col = _eff_col(uc.get("column"))
            factor = float(uc.get("factor", 1.0))
            offset = float(uc.get("offset", 0.0))
            if col not in cols:
                exceptions.append({
                    "code": "MISSING_COLUMN",
                    "step": "2.1_unit_conversion",
                    "column": col,
                    "message": f"Unit conversion column '{col}' not found.",
                })
                continue
            # Compose affine unit transform if multiple conversions target the same column
            prev_f, prev_o = unit_conv_by_col.get(col, (1.0, 0.0))
            unit_conv_by_col[col] = (prev_f * factor, prev_o * factor + offset)
            converted = 0
            failed = 0
            for r in work_rows:
                raw_cell = r.get(col)
                fv, ok = try_parse_float(raw_cell, mtoks)
                if ok and fv is not None:
                    r[col] = fv * factor + offset
                    converted += 1
                elif not is_missing_value(raw_cell, mtoks):
                    sv_u = str(raw_cell).strip()
                    if _CENSORED_LT_RE.match(sv_u) or _CENSORED_GT_RE.match(sv_u) or _CENSORED_QUAL_RE.match(sv_u):
                        # Deferred to Step 2.2 where unit_conv_by_col converts numeric <LOD bounds accurately
                        continue
                    failed += 1
            to_unit = uc.get("to_unit")
            from_unit = uc.get("from_unit")
            if to_unit:
                column_units[col] = {
                    "unit": str(to_unit),
                    "from_unit": str(from_unit) if from_unit else column_units.get(col, {}).get("unit"),
                    "factor": factor,
                    "offset": offset,
                    "converted": True,
                }
            conv_details.append({
                "column": col,
                "from_unit": from_unit,
                "to_unit": to_unit,
                "factor": factor,
                "offset": offset,
                "cells_converted": converted,
                "cells_failed": failed,
            })
        step_log.append({
            "step": "2.1_unit_conversions",
            "rows_before": len(work_rows),
            "rows_after": len(work_rows),
            "conversions": conv_details,
        })

    # ------------------------------------------------------------------
    # Step 2.2 — Missing-token standardization & strict type coercion
    # ------------------------------------------------------------------
    num_cols = _remap_col_list(rules.get("numeric_columns") or [])
    int_cols = _remap_col_list(rules.get("integer_columns") or [])
    cat_cols = _remap_col_list(rules.get("categorical_columns") or [])
    on_coercion_error = str(rules.get("on_coercion_error", "null")).lower()
    censored_policy = str(rules.get("censored_policy", "null")).lower()

    # Standardize missing tokens across all columns
    std_missing_cells = 0
    for r in work_rows:
        for c in cols:
            if is_missing_value(r.get(c), mtoks):
                if r.get(c) is not None:
                    std_missing_cells += 1
                r[c] = None

    coercion_failures: List[Dict[str, Any]] = []
    censored_values: List[Dict[str, Any]] = []
    coerced_cells = 0
    rows_to_drop_coercion = set()

    int_col_set = set(int_cols)
    coerce_cols: List[str] = []
    for c_item in num_cols + int_cols:
        if c_item not in coerce_cols:
            coerce_cols.append(c_item)

    for col in coerce_cols:
        if col not in cols:
            exceptions.append({
                "code": "MISSING_COLUMN",
                "step": "2.2_type_coercion",
                "column": col,
                "message": f"Type coercion target column '{col}' not found.",
            })
            continue
        is_int = col in int_col_set
        uc_aff = unit_conv_by_col.get(col)
        warned_affine_lod = False
        for idx, r in enumerate(work_rows):
            v = r.get(col)
            if v is None:
                continue
            fv, ok = try_parse_float(v, mtoks)
            if ok and fv is not None:
                r[col] = int(round(fv)) if is_int else fv
                coerced_cells += 1
            elif ok and fv is None:
                # Numeric-only missing token (e.g., "None") cleanly converted to NULL in numeric columns
                r[col] = None
                std_missing_cells += 1
            else:
                rk_col, rk_val = _row_key_info(r)
                sv = str(v).strip()
                m_lt = _CENSORED_LT_RE.match(sv)
                m_gt = None if m_lt else _CENSORED_GT_RE.match(sv)
                m_qual = None if (m_lt or m_gt) else _CENSORED_QUAL_RE.match(sv)
                if m_lt:
                    raw_lod = float(m_lt.group(1))
                    if uc_aff is not None:
                        lod_val = raw_lod * uc_aff[0] + uc_aff[1]
                        lod_half_val = (raw_lod / 2.0) * uc_aff[0] + uc_aff[1]
                        if uc_aff[1] != 0.0 and not warned_affine_lod:
                            warned_affine_lod = True
                            warnings.append({
                                "code": "AFFINE_OFFSET_LOD_MIDPOINT",
                                "column": col,
                                "factor": uc_aff[0],
                                "offset": uc_aff[1],
                                "message": (
                                    f"Column '{col}' uses an affine unit transform with non-zero offset ({uc_aff[1]}); "
                                    "left-censored <LOD midpoint is evaluated on the pre-offset raw scale ((raw_lod/2)*factor + offset)."
                                ),
                            })
                    else:
                        lod_val = raw_lod
                        lod_half_val = raw_lod / 2.0
                    c_entry: Dict[str, Any] = {
                        "raw_row_idx": r["_raw_row_idx"],
                        "row_key_col": rk_col,
                        "row_key": rk_val,
                        "column": col,
                        "raw_value": sv,
                        "censor_type": "left_censored",
                        "lod": lod_val,
                        "lod_half_value": lod_half_val,
                        "midpoint_scale": "raw_unit_affine_mapped" if uc_aff is not None else "native_unit",
                        "policy": censored_policy,
                    }
                    if uc_aff is not None:
                        c_entry["raw_lod"] = raw_lod
                        c_entry["unit_converted"] = True
                    if censored_policy == "lod_half":
                        sub_v = lod_half_val
                        r[col] = int(round(sub_v)) if is_int else sub_v
                        c_entry["substituted_value"] = r[col]
                        r["_cleaning_notes"].append(f"censored_lod_half:{col}={sv}->{r[col]}")
                        censored_values.append(c_entry)
                        coerced_cells += 1
                        continue
                    elif censored_policy == "lod_value":
                        sub_v = lod_val
                        r[col] = int(round(sub_v)) if is_int else sub_v
                        c_entry["substituted_value"] = r[col]
                        r["_cleaning_notes"].append(f"censored_lod_value:{col}={sv}->{r[col]}")
                        censored_values.append(c_entry)
                        coerced_cells += 1
                        continue
                    else:
                        c_entry["substituted_value"] = None
                        censored_values.append(c_entry)
                        coercion_failures.append({
                            "raw_row_idx": r["_raw_row_idx"],
                            "row_key_col": rk_col,
                            "row_key": rk_val,
                            "column": col,
                            "raw_value": sv,
                            "category": "left_censored_lod",
                            "lod": lod_val,
                            "action": on_coercion_error,
                        })
                elif m_gt:
                    raw_bound = float(m_gt.group(1))
                    bound_val = round(raw_bound * uc_aff[0] + uc_aff[1], 12) if uc_aff is not None else raw_bound
                    censored_values.append({
                        "raw_row_idx": r["_raw_row_idx"],
                        "row_key_col": rk_col,
                        "row_key": rk_val,
                        "column": col,
                        "raw_value": sv,
                        "censor_type": "right_censored",
                        "lod": None,
                        "upper_bound": bound_val,
                        "policy": censored_policy,
                        "substituted_value": None,
                    })
                    coercion_failures.append({
                        "raw_row_idx": r["_raw_row_idx"],
                        "row_key_col": rk_col,
                        "row_key": rk_val,
                        "column": col,
                        "raw_value": sv,
                        "category": "right_censored",
                        "upper_bound": bound_val,
                        "action": on_coercion_error,
                    })
                elif m_qual:
                    censored_values.append({
                        "raw_row_idx": r["_raw_row_idx"],
                        "row_key_col": rk_col,
                        "row_key": rk_val,
                        "column": col,
                        "raw_value": sv,
                        "censor_type": "left_censored_qualitative",
                        "lod": None,
                        "policy": censored_policy,
                        "substituted_value": None,
                    })
                    coercion_failures.append({
                        "raw_row_idx": r["_raw_row_idx"],
                        "row_key_col": rk_col,
                        "row_key": rk_val,
                        "column": col,
                        "raw_value": sv,
                        "category": "left_censored_qualitative",
                        "action": on_coercion_error,
                    })
                else:
                    coercion_failures.append({
                        "raw_row_idx": r["_raw_row_idx"],
                        "row_key_col": rk_col,
                        "row_key": rk_val,
                        "column": col,
                        "raw_value": sv,
                        "category": "non_numeric_text",
                        "action": on_coercion_error,
                    })
                if on_coercion_error == "null":
                    r[col] = None
                    r["_cleaning_notes"].append(f"coercion_null:{col}={sv}")
                elif on_coercion_error == "drop_row":
                    rows_to_drop_coercion.add(idx)
                else:
                    r["_cleaning_notes"].append(f"coercion_flagged:{col}={sv}")

    for col in cat_cols:
        if col in cols:
            for r in work_rows:
                if r.get(col) is not None:
                    r[col] = str(r[col]).strip()

    rows_before = len(work_rows)
    if rows_to_drop_coercion:
        work_rows = [r for i, r in enumerate(work_rows) if i not in rows_to_drop_coercion]

    if coercion_failures:
        warnings.append({
            "code": "TYPE_COERCION_ERROR",
            "count": len(coercion_failures),
            "action": on_coercion_error,
            "samples": coercion_failures[:15],
            "message": f"{len(coercion_failures)} cell(s) failed numeric coercion (policy='{on_coercion_error}').",
        })
    if censored_values:
        warnings.append({
            "code": "LEFT_CENSORED_LOD_DETECTED",
            "count": len(censored_values),
            "policy": censored_policy,
            "samples": censored_values[:15],
            "message": (
                f"Detected {len(censored_values)} left-censored (<LOD) cell(s) handled via "
                f"censored_policy='{censored_policy}' (Stage 3 will run NULL vs LOD/2 sensitivity)."
            ),
        })

    step_log.append({
        "step": "2.2_type_coercion",
        "rows_before": rows_before,
        "rows_after": len(work_rows),
        "rows_dropped": rows_before - len(work_rows),
        "missing_tokens_standardized": std_missing_cells,
        "cells_coerced": coerced_cells,
        "coercion_failure_count": len(coercion_failures),
        "censored_lod_count": len(censored_values),
    })

    # ------------------------------------------------------------------
    # Step 2.3 — Missing-value handling
    # ------------------------------------------------------------------
    missing_cfg = rules.get("missing_policy") or {}
    default_missing_action = str(
        missing_cfg.get("default", "keep_flag") if isinstance(missing_cfg, dict) else missing_cfg
    ).lower()
    per_col_missing: Dict[str, Any] = _remap_col_dict(
        missing_cfg.get("per_column", {}) if isinstance(missing_cfg, dict) and isinstance(missing_cfg.get("per_column"), dict) else {}
    )
    raw_drop_subset = missing_cfg.get("drop_subset") if isinstance(missing_cfg, dict) else None
    drop_subset = _remap_col_list(raw_drop_subset) if isinstance(raw_drop_subset, list) else raw_drop_subset

    rows_before = len(work_rows)
    imputation_log: List[Dict[str, Any]] = []

    # Per-column imputations first
    for col in cols:
        spec = per_col_missing.get(col, default_missing_action)
        action = spec.get("action", "keep_flag") if isinstance(spec, dict) else str(spec).lower()
        missing_idxs = [i for i, r in enumerate(work_rows) if r.get(col) is None]
        if not missing_idxs:
            continue
        if action in ("impute_median", "impute_mean"):
            vals = _numeric_column_values(work_rows, col, mtoks)
            if not vals:
                warnings.append({
                    "code": "IMPUTATION_SKIPPED_ALL_MISSING",
                    "column": col,
                    "action": action,
                    "message": f"Cannot apply '{action}' to '{col}' because 0 valid numeric values exist.",
                })
                continue
            fill_val = (
                percentile_linear(sorted(vals), 0.50)
                if action == "impute_median"
                else sum(vals) / len(vals)
            )
            fill_val = round(float(fill_val), 8)
            for i in missing_idxs:
                work_rows[i][col] = fill_val
                work_rows[i]["_cleaning_notes"].append(f"{action}:{col}={fill_val}")
            imputation_log.append({
                "column": col,
                "action": action,
                "fill_value": fill_val,
                "cells_imputed": len(missing_idxs),
            })
        elif action == "impute_mode":
            non_null = [str(r[col]) for r in work_rows if r.get(col) is not None]
            if non_null:
                mode_val = Counter(non_null).most_common(1)[0][0]
                for i in missing_idxs:
                    work_rows[i][col] = mode_val
                    work_rows[i]["_cleaning_notes"].append(f"impute_mode:{col}={mode_val}")
                imputation_log.append({
                    "column": col,
                    "action": "impute_mode",
                    "fill_value": mode_val,
                    "cells_imputed": len(missing_idxs),
                })
        elif action == "impute_constant" and isinstance(spec, dict) and "value" in spec:
            fill_val = spec["value"]
            for i in missing_idxs:
                work_rows[i][col] = fill_val
                work_rows[i]["_cleaning_notes"].append(f"impute_constant:{col}={fill_val}")
            imputation_log.append({
                "column": col,
                "action": "impute_constant",
                "fill_value": fill_val,
                "cells_imputed": len(missing_idxs),
            })

    # Drop-row missing policy if requested
    cols_requiring_nonnull: List[str] = []
    if isinstance(drop_subset, list) and drop_subset:
        for c in drop_subset:
            if c not in cols:
                exceptions.append({
                    "code": "MISSING_COLUMN",
                    "step": "2.3_missing_drop_subset",
                    "column": c,
                    "message": f"missing_policy.drop_subset column '{c}' not found.",
                })
            else:
                cols_requiring_nonnull.append(c)
    else:
        for col in cols:
            spec = per_col_missing.get(col, default_missing_action)
            action = spec.get("action", "keep_flag") if isinstance(spec, dict) else str(spec).lower()
            if action == "drop_row":
                cols_requiring_nonnull.append(col)

    dropped_missing_raw_idxs: List[int] = []
    if cols_requiring_nonnull:
        kept = []
        for r in work_rows:
            if any(r.get(c) is None for c in cols_requiring_nonnull):
                dropped_missing_raw_idxs.append(r["_raw_row_idx"])
            else:
                kept.append(r)
        work_rows = kept

    step_log.append({
        "step": "2.3_missing_values",
        "policy": default_missing_action,
        "rows_before": rows_before,
        "rows_after": len(work_rows),
        "rows_dropped": len(dropped_missing_raw_idxs),
        "dropped_raw_row_indices_sample": dropped_missing_raw_idxs[:20],
        "imputations": imputation_log,
    })

    # ------------------------------------------------------------------
    # Step 2.4 — Duplicate handling
    # ------------------------------------------------------------------
    dup_cfg = rules.get("duplicate_policy") or {}
    dup_action = str(
        dup_cfg.get("action", "keep_flag") if isinstance(dup_cfg, dict) else dup_cfg
    ).lower()
    raw_dup_keys = dup_cfg.get("keys") if isinstance(dup_cfg, dict) else None
    dup_keys = _remap_col_list(raw_dup_keys) if isinstance(raw_dup_keys, list) else raw_dup_keys

    rows_before = len(work_rows)
    seen_sigs = set()
    dup_flagged_raw_idxs: List[int] = []
    dup_dropped_raw_idxs: List[int] = []
    check_cols = cols
    if dup_action == "drop_by_keys_keep_first" and isinstance(dup_keys, list) and dup_keys:
        missing_dk = [k for k in dup_keys if k not in cols]
        if missing_dk:
            exceptions.append({
                "code": "MISSING_COLUMN",
                "step": "2.4_duplicates",
                "missing_columns": missing_dk,
                "message": f"duplicate_policy.keys column(s) not found: {missing_dk}",
            })
        else:
            check_cols = dup_keys

    kept_after_dup: List[Dict[str, Any]] = []
    for r in work_rows:
        sig = tuple("" if r.get(c) is None else str(r.get(c)).strip() for c in check_cols)
        if sig in seen_sigs:
            r["_is_exact_duplicate"] = True
            r["_cleaning_notes"].append(f"duplicate:{dup_action}")
            dup_flagged_raw_idxs.append(r["_raw_row_idx"])
            if dup_action in ("drop_exact_keep_first", "drop_by_keys_keep_first"):
                dup_dropped_raw_idxs.append(r["_raw_row_idx"])
                continue
        else:
            seen_sigs.add(sig)
        kept_after_dup.append(r)

    work_rows = kept_after_dup
    step_log.append({
        "step": "2.4_duplicates",
        "policy": dup_action,
        "key_columns": check_cols if check_cols != cols else "ALL_COLUMNS",
        "rows_before": rows_before,
        "rows_after": len(work_rows),
        "duplicate_rows_detected": len(dup_flagged_raw_idxs),
        "rows_dropped": len(dup_dropped_raw_idxs),
        "dropped_raw_row_indices_sample": dup_dropped_raw_idxs[:20],
    })

    # ------------------------------------------------------------------
    # Step 2.5 — Domain range & statistical outlier diagnostics/handling
    # ------------------------------------------------------------------
    rows_before = len(work_rows)
    raw_valid_ranges = rules.get("valid_ranges") or rules.get("range_rules") or {}
    valid_ranges: Dict[str, Any] = _remap_col_dict(raw_valid_ranges) if isinstance(raw_valid_ranges, dict) else {}
    range_action = str(rules.get("range_action", "flag")).lower()
    range_violations: List[Dict[str, Any]] = []
    drop_range_set = set()

    for col, bounds in valid_ranges.items():
        if col not in cols:
            exceptions.append({
                "code": "MISSING_COLUMN",
                "step": "2.5_valid_ranges",
                "column": col,
                "message": f"valid_ranges column '{col}' not found.",
            })
            continue
        bmin = bounds[0] if isinstance(bounds, list) and len(bounds) >= 1 else bounds.get("min") if isinstance(bounds, dict) else None
        bmax = bounds[1] if isinstance(bounds, list) and len(bounds) >= 2 else bounds.get("max") if isinstance(bounds, dict) else None
        for idx, r in enumerate(work_rows):
            fv, ok = try_parse_float(r.get(col), mtoks)
            if not ok or fv is None:
                continue
            viol = (bmin is not None and fv < float(bmin)) or (bmax is not None and fv > float(bmax))
            if viol:
                rk_col, rk_val = _row_key_info(r)
                range_violations.append({
                    "raw_row_idx": r["_raw_row_idx"],
                    "row_key_col": rk_col,
                    "row_key": rk_val,
                    "column": col,
                    "value": fv,
                    "bounds": [bmin, bmax],
                    "action": range_action,
                })
                r["_outlier_flags"].append(f"range:{col}={fv}")
                if range_action == "drop_row":
                    drop_range_set.add(idx)
                elif range_action == "null":
                    r[col] = None
                    r["_cleaning_notes"].append(f"range_null:{col}={fv}")
                elif range_action == "clip":
                    if bmin is not None and fv < float(bmin):
                        r[col] = float(bmin)
                    if bmax is not None and fv > float(bmax):
                        r[col] = float(bmax)
                    r["_cleaning_notes"].append(f"clipped:{col}:{fv}->{r[col]}")

    if drop_range_set:
        work_rows = [r for i, r in enumerate(work_rows) if i not in drop_range_set]

    out_cfg = rules.get("outlier_policy") or {}
    out_method = str(out_cfg.get("method", "iqr")).lower()
    out_threshold = float(out_cfg.get("threshold", 1.5 if out_method == "iqr" else 3.5 if out_method == "mad" else 3.0))
    out_action = str(out_cfg.get("action", "flag")).lower()
    out_cols = _remap_col_list(out_cfg.get("columns") or [])
    if not out_cols:
        # Auto-detect purely numeric columns for non-destructive flagging
        for c in cols:
            vs = _numeric_column_values(work_rows, c, mtoks)
            non_null = sum(1 for r in work_rows if r.get(c) is not None)
            if non_null >= 5 and len(vs) == non_null:
                out_cols.append(c)

    outlier_summary: List[Dict[str, Any]] = []
    drop_outlier_set = set()

    for col in out_cols:
        if col not in cols:
            exceptions.append({
                "code": "MISSING_COLUMN",
                "step": "2.5_outliers",
                "column": col,
                "message": f"outlier_policy column '{col}' not found.",
            })
            continue
        vs = _numeric_column_values(work_rows, col, mtoks)
        if len(vs) < 4:
            outlier_summary.append({
                "column": col,
                "method": out_method,
                "status": "skipped_small_n",
                "n": len(vs),
                "flagged_count": 0,
            })
            continue
        sv = sorted(vs)
        lo_bound: Optional[float] = None
        hi_bound: Optional[float] = None
        if out_method == "iqr":
            q25 = percentile_linear(sv, 0.25)
            q75 = percentile_linear(sv, 0.75)
            iqr = (q75 - q25) if (q25 is not None and q75 is not None) else 0.0
            if iqr == 0.0:
                warnings.append({
                    "code": "ZERO_DISPERSION_SKIPPED",
                    "column": col,
                    "method": "iqr",
                    "message": f"IQR is 0 for column '{col}'; skipped IQR outlier rule to avoid degenerate bounds.",
                })
                outlier_summary.append({"column": col, "method": "iqr", "status": "zero_dispersion", "flagged_count": 0})
                continue
            lo_bound = q25 - out_threshold * iqr
            hi_bound = q75 + out_threshold * iqr
        elif out_method == "mad":
            med = percentile_linear(sv, 0.50)
            mad = percentile_linear(sorted(abs(x - med) for x in sv), 0.50) if med is not None else 0.0
            if not mad or mad == 0.0:
                warnings.append({
                    "code": "ZERO_DISPERSION_SKIPPED",
                    "column": col,
                    "method": "mad",
                    "message": f"MAD is 0 for column '{col}'; skipped MAD outlier rule to avoid division by zero.",
                })
                outlier_summary.append({"column": col, "method": "mad", "status": "zero_dispersion", "flagged_count": 0})
                continue
            half = out_threshold * mad / 0.6745
            lo_bound = med - half
            hi_bound = med + half
        elif out_method == "zscore":
            mean = sum(sv) / len(sv)
            sd = math.sqrt(sum((x - mean) ** 2 for x in sv) / (len(sv) - 1))
            if sd == 0.0:
                warnings.append({
                    "code": "ZERO_DISPERSION_SKIPPED",
                    "column": col,
                    "method": "zscore",
                    "message": f"SD is 0 for column '{col}'; skipped Z-score outlier rule to avoid division by zero.",
                })
                outlier_summary.append({"column": col, "method": "zscore", "status": "zero_dispersion", "flagged_count": 0})
                continue
            lo_bound = mean - out_threshold * sd
            hi_bound = mean + out_threshold * sd

        flagged_rows = []
        for idx, r in enumerate(work_rows):
            fv, ok = try_parse_float(r.get(col), mtoks)
            if not ok or fv is None or lo_bound is None or hi_bound is None:
                continue
            if fv < lo_bound or fv > hi_bound:
                flagged_rows.append({"raw_row_idx": r["_raw_row_idx"], "value": fv})
                r["_outlier_flags"].append(f"{out_method}:{col}={fv}")
                if out_action == "drop_row":
                    drop_outlier_set.add(idx)
                elif out_action == "winsorize":
                    new_v = lo_bound if fv < lo_bound else hi_bound
                    r[col] = round(new_v, 8)
                    r["_cleaning_notes"].append(f"winsorize:{col}:{fv}->{r[col]}")

        outlier_summary.append({
            "column": col,
            "method": out_method,
            "threshold": out_threshold,
            "action": out_action,
            "lower_bound": round(lo_bound, 6) if lo_bound is not None else None,
            "upper_bound": round(hi_bound, 6) if hi_bound is not None else None,
            "flagged_count": len(flagged_rows),
            "sample_flagged": flagged_rows[:10],
        })

    if drop_outlier_set:
        work_rows = [r for i, r in enumerate(work_rows) if i not in drop_outlier_set]

    step_log.append({
        "step": "2.5_range_and_outliers",
        "rows_before": rows_before,
        "rows_after": len(work_rows),
        "rows_dropped": rows_before - len(work_rows),
        "range_violation_count": len(range_violations),
        "outlier_policy": {"method": out_method, "threshold": out_threshold, "action": out_action},
        "column_outlier_summary": outlier_summary,
    })

    # ------------------------------------------------------------------
    # Step 2.6 — Safe derived columns (binary + unary scientific transforms)
    # ------------------------------------------------------------------
    derived_raw = rules.get("derived_columns") or []
    derived_specs: List[Dict[str, Any]] = []
    if isinstance(derived_raw, dict):
        for col_k, spec_v in derived_raw.items():
            if isinstance(spec_v, dict):
                item = dict(spec_v)
                item.setdefault("name", str(col_k))
                derived_specs.append(item)
    elif isinstance(derived_raw, list):
        derived_specs = [d for d in derived_raw if isinstance(d, dict)]

    _BINARY_OPS = {"ratio", "div", "diff", "difference", "sum", "add", "product", "mul"}
    _UNARY_OPS = {"log", "ln", "log10", "log1p", "sqrt", "abs", "power", "pow"}

    if derived_specs:
        derived_log = []
        for ds in derived_specs:
            name = str(ds.get("name") or "").strip()
            op = str(ds.get("op") or "").strip().lower()
            if not name or op not in (_BINARY_OPS | _UNARY_OPS):
                exceptions.append({
                    "code": "UNSUPPORTED_DERIVED_OP" if name else "DERIVED_COLUMN_CONFIG_ERROR",
                    "spec": ds,
                    "op": op,
                    "message": (
                        f"Invalid derived column spec or unsupported op '{op}' "
                        "(supported binary: ratio/diff/sum/product; unary: log/ln/log10/log1p/sqrt/abs/power)."
                    ),
                })
                continue

            if op in _UNARY_OPS:
                src_c = ds.get("col") or ds.get("column") or ds.get("source") or ds.get("left")
                if not src_c or src_c not in cols:
                    exceptions.append({
                        "code": "DERIVED_COLUMN_CONFIG_ERROR",
                        "spec": ds,
                        "message": f"Derived column '{name}' missing source column '{src_c}'.",
                    })
                    continue
                if name not in cols:
                    cols.append(name)
                if ds.get("unit"):
                    column_units[name] = {"unit": str(ds["unit"]), "from_unit": str(ds["unit"]), "converted": False}
                exp_val: Optional[float] = None
                if op in ("power", "pow"):
                    raw_exp = ds.get("exponent")
                    if raw_exp is None:
                        raw_exp = ds.get("exp")
                    if raw_exp is None:
                        raw_exp = 2.0
                    try:
                        exp_val = float(raw_exp)
                        if not math.isfinite(exp_val):
                            raise ValueError("exponent must be finite")
                    except (TypeError, ValueError) as exc:
                        exceptions.append({
                            "code": "DERIVED_COLUMN_CONFIG_ERROR",
                            "spec": ds,
                            "message": f"Derived column '{name}' has invalid exponent {raw_exp!r}: {exc}",
                        })
                        continue
                computed = 0
                domain_errs = 0
                null_inputs = 0
                for r in work_rows:
                    lv, lok = try_parse_float(r.get(src_c), mtoks)
                    if not lok or lv is None:
                        r[name] = None
                        null_inputs += 1
                        continue
                    try:
                        if op in ("log", "ln"):
                            if lv <= 0.0:
                                r[name] = None
                                r["_cleaning_notes"].append(f"domain_err:{name}=ln({src_c}={lv})")
                                domain_errs += 1
                            else:
                                r[name] = math.log(lv)
                                computed += 1
                        elif op == "log10":
                            if lv <= 0.0:
                                r[name] = None
                                r["_cleaning_notes"].append(f"domain_err:{name}=log10({src_c}={lv})")
                                domain_errs += 1
                            else:
                                r[name] = math.log10(lv)
                                computed += 1
                        elif op == "log1p":
                            if lv <= -1.0:
                                r[name] = None
                                r["_cleaning_notes"].append(f"domain_err:{name}=log1p({src_c}={lv})")
                                domain_errs += 1
                            else:
                                r[name] = math.log1p(lv)
                                computed += 1
                        elif op == "sqrt":
                            if lv < 0.0:
                                r[name] = None
                                r["_cleaning_notes"].append(f"domain_err:{name}=sqrt({src_c}={lv})")
                                domain_errs += 1
                            else:
                                r[name] = math.sqrt(lv)
                                computed += 1
                        elif op == "abs":
                            r[name] = abs(lv)
                            computed += 1
                        elif op in ("power", "pow"):
                            assert exp_val is not None
                            if (lv == 0.0 and exp_val < 0.0) or (lv < 0.0 and exp_val != int(exp_val)):
                                r[name] = None
                                r["_cleaning_notes"].append(f"domain_err:{name}=pow({src_c}={lv},{exp_val})")
                                domain_errs += 1
                            else:
                                val_p = math.pow(lv, exp_val)
                                if not math.isfinite(val_p):
                                    r[name] = None
                                    domain_errs += 1
                                else:
                                    r[name] = val_p
                                    computed += 1
                    except (ValueError, OverflowError):
                        r[name] = None
                        domain_errs += 1
                if domain_errs > 0:
                    warnings.append({
                        "code": "DERIVED_DOMAIN_ERROR",
                        "derived_column": name,
                        "op": op,
                        "affected_rows": domain_errs,
                        "message": f"Domain error occurred in {domain_errs} row(s) while computing '{name}' ({op}({src_c})); set to NULL and logged.",
                    })
                entry_dl: Dict[str, Any] = {
                    "name": name,
                    "op": op,
                    "col": src_c,
                    "computed": computed,
                    "domain_error_count": domain_errs,
                    "null_input_count": null_inputs,
                }
                if exp_val is not None:
                    entry_dl["exponent"] = exp_val
                derived_log.append(entry_dl)
                continue

            # Binary derived column
            left_c = ds.get("left") or ds.get("numerator")
            right_c = ds.get("right") or ds.get("denominator")
            if left_c not in cols or right_c not in cols:
                exceptions.append({
                    "code": "DERIVED_COLUMN_CONFIG_ERROR",
                    "spec": ds,
                    "message": f"Invalid derived column spec or missing source column: {ds}",
                })
                continue
            if name not in cols:
                cols.append(name)
            if ds.get("unit"):
                column_units[name] = {"unit": str(ds["unit"]), "from_unit": str(ds["unit"]), "converted": False}
            computed = 0
            div_zeros = 0
            null_inputs = 0
            for r in work_rows:
                lv, lok = try_parse_float(r.get(left_c), mtoks)
                rv, rok = try_parse_float(r.get(right_c), mtoks)
                if not lok or not rok or lv is None or rv is None:
                    r[name] = None
                    null_inputs += 1
                    continue
                if op in ("ratio", "div"):
                    if rv == 0.0:
                        r[name] = None
                        r["_cleaning_notes"].append(f"div_zero:{name}={left_c}/{right_c}")
                        div_zeros += 1
                    else:
                        r[name] = lv / rv
                        computed += 1
                elif op in ("diff", "difference"):
                    r[name] = lv - rv
                    computed += 1
                elif op in ("sum", "add"):
                    r[name] = lv + rv
                    computed += 1
                elif op in ("product", "mul"):
                    r[name] = lv * rv
                    computed += 1
            if div_zeros > 0:
                warnings.append({
                    "code": "DIVIDE_BY_ZERO",
                    "derived_column": name,
                    "affected_rows": div_zeros,
                    "message": f"Division by zero occurred in {div_zeros} row(s) while computing '{name}'; set to NULL and logged.",
                })
            derived_log.append({
                "name": name,
                "op": op,
                "left": left_c,
                "right": right_c,
                "computed": computed,
                "divide_by_zero_count": div_zeros,
                "null_input_count": null_inputs,
            })
        step_log.append({
            "step": "2.6_derived_columns",
            "rows_before": len(work_rows),
            "rows_after": len(work_rows),
            "derived": derived_log,
        })

    # Post-cleaning numeric summary for distribution-shift verification
    post_numeric_stats: Dict[str, Any] = {}
    for c in cols:
        vs = _numeric_column_values(work_rows, c, mtoks)
        if vs:
            post_numeric_stats[c] = numeric_summary(vs)

    # Flatten audit helper lists for CSV export
    audited_rows = []
    clean_rows = []
    for r in work_rows:
        ar = dict(r)
        ar["_outlier_flags"] = ";".join(r["_outlier_flags"])
        ar["_cleaning_notes"] = ";".join(r["_cleaning_notes"])
        audited_rows.append(ar)
        clean_rows.append({c: r.get(c) for c in cols})

    src_p_str = str(loaded["source_path"])
    try:
        sp_obj = Path(src_p_str)
        if sp_obj.exists():
            src_p_str = str(sp_obj.resolve())
    except OSError:
        pass

    return {
        "columns": cols,
        "clean_rows": clean_rows,
        "audited_rows": audited_rows,
        "audit": {
            "stage": "stage2_clean",
            "generated_at": utc_now_iso(),
            "source_path": src_p_str,
            "source_type": loaded["source_type"],
            "table_name": loaded["table_name"],
            "raw_sha256": loaded["sha256"],
            "raw_row_count": len(raw_rows),
            "clean_row_count": len(clean_rows),
            "total_rows_dropped": len(raw_rows) - len(clean_rows),
            "retention_pct": round((len(clean_rows) / len(raw_rows)) * 100.0, 4) if raw_rows else 0.0,
            "rules_applied": rules,
            "column_units": column_units,
            "row_id_column": row_id_col,
            "surviving_raw_row_indices": [r["_raw_row_idx"] for r in work_rows],
            "anomaly_records": {
                "sentinel_values": sentinel_values[:100],
                "coercion_failures": coercion_failures[:50],
                "censored_values": censored_values,
                "range_violations": range_violations[:50],
            },
            "step_log": step_log,
            "pre_cleaning_numeric_summary": pre_numeric_stats,
            "post_cleaning_numeric_summary": post_numeric_stats,
            "warnings": warnings,
            "exceptions": exceptions,
        },
    }


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description="Stage 2: Rule-driven auditable cleaning + read-only SQLite query executor."
    )
    parser.add_argument("--input", default=None, help="Input dataset path (CSV/TSV/JSON/SQLite or db.sqlite::table)")
    parser.add_argument("--rules", default=None, help="Optional JSON rules file")
    parser.add_argument("--out-clean", default=None, help="Output CSV path for cleaned dataset")
    parser.add_argument("--out-audited", default=None, help="Optional output CSV path with row-level lineage columns")
    parser.add_argument("--out-audit", required=True, help="Output JSON path for stage2_cleaning_audit.json")
    parser.add_argument("--sqlite-db", default=None, help="Optional SQLite DB path for read-only SQL queries")
    parser.add_argument("--sql-spec", default=None, help="Optional JSON file listing [{id, description, sql}] read-only queries")
    parser.add_argument("--sql-out-dir", default=None, help="Directory to export SQL query result CSVs")
    args = parser.parse_args(argv)

    rules: Dict[str, Any] = {}
    if args.rules:
        rp = Path(args.rules)
        if rp.exists():
            rules = read_json(rp)
        else:
            print(f"[stage2_clean] WARNING: rules file not found: {rp}", file=sys.stderr)

    audit_payload: Dict[str, Any] = {
        "stage": "stage2_clean",
        "generated_at": utc_now_iso(),
        "warnings": [],
        "exceptions": [],
    }

    if args.input:
        spec = args.input
        if "::" in spec:
            path_part, tbl = spec.split("::", 1)
            loaded = load_tabular_file(path_part, sheet_or_table=tbl)
        else:
            loaded = load_tabular_file(spec)
        res = run_cleaning_pipeline(loaded, rules)
        audit_payload = res["audit"]
        if args.out_clean:
            out_clean_p = Path(args.out_clean).resolve()
            write_csv_rows(out_clean_p, res["columns"], res["clean_rows"])
            audit_payload["clean_csv_path"] = str(out_clean_p)
            audit_payload["clean_csv_sha256"] = sha256_file(out_clean_p)
        if args.out_audited:
            out_aud_p = Path(args.out_audited).resolve()
            audit_cols = ["_raw_row_idx"] + res["columns"] + ["_is_exact_duplicate", "_outlier_flags", "_cleaning_notes"]
            write_csv_rows(out_aud_p, audit_cols, res["audited_rows"])
            audit_payload["audited_csv_path"] = str(out_aud_p)

    # Execute read-only SQLite queries if specified
    sql_queries = []
    if args.sql_spec and Path(args.sql_spec).exists():
        loaded_sql = read_json(args.sql_spec)
        sql_queries = loaded_sql if isinstance(loaded_sql, list) else loaded_sql.get("queries", [])
    elif isinstance(rules.get("sql_queries"), list):
        sql_queries = rules["sql_queries"]

    if args.sqlite_db and sql_queries:
        sql_out = Path(args.sql_out_dir) if args.sql_out_dir else Path(args.out_audit).parent / "sql_results"
        sq_p = Path(args.sqlite_db)
        logs, sql_excs = execute_readonly_sql_queries(sq_p, sql_queries, sql_out)
        audit_payload["sqlite_db_path"] = str(sq_p.resolve()) if sq_p.exists() else str(args.sqlite_db)
        audit_payload["sql_query_audit"] = logs
        audit_payload.setdefault("exceptions", []).extend(sql_excs)

    write_json(args.out_audit, audit_payload)
    print(
        f"[stage2_clean] raw_rows={audit_payload.get('raw_row_count', 0)} "
        f"clean_rows={audit_payload.get('clean_row_count', 0)} "
        f"dropped={audit_payload.get('total_rows_dropped', 0)} "
        f"sql_queries={len(audit_payload.get('sql_query_audit', []))} "
        f"warnings={len(audit_payload.get('warnings', []))} "
        f"exceptions={len(audit_payload.get('exceptions', []))}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
