#!/usr/bin/env python3
"""5-stage content-addressed checkpoint pipeline for scientific multi-step data analysis."""

from __future__ import annotations

import argparse
import csv
import datetime
import io
import json
import math
import os
import platform
import re
import shutil
import sqlite3
import statistics
import sys
import tempfile
import time
from collections import Counter, defaultdict
from decimal import Decimal
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Set, Tuple

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from io_contract import (
    build_contract_result,
    canonical_hash,
    canonicalize_unit,
    classify_cell,
    compare_rows,
    convert_decimal,
    digest_file,
    format_decimal,
    format_significant,
    inspect_sqlite_readonly,
    is_identifier_column,
    load_table,
    query_sqlite_readonly,
    read_json,
    repair_mojibake,
    require,
    resolve_pointer,
    safe_rel_path,
    write_csv,
    write_json,
)
from verify_replay import verify_run

try:
    import numpy as np  # type: ignore
except ImportError:
    np = None

try:
    from scipy import stats as sp_stats  # type: ignore
except ImportError:
    sp_stats = None

SKILL_VERSION = "6.6.1"
PHASES = ["ingest", "clean", "analyze", "visualize", "report"]
CODE_FILES = ["io_contract.py", "run_analysis.py", "verify_replay.py"]
_TABLE_EXTS = {".csv", ".tsv", ".xlsx", ".xlsm", ".xls", ".json", ".jsonl", ".sqlite", ".sqlite3", ".db"}
_META_FILE_RE = re.compile(r"(?:^|/)(?:case\.json|material\.json|.*dict.*|.*schema.*|.*meta.*|.*workorder.*|.*rule.*|.*qc.*)$", re.IGNORECASE)
_OUTCOME_HINT_RE = re.compile(r"(?:strength|target|outcome|response|yield|conc|score|rate|efficiency|activity|metric|value|index)", re.IGNORECASE)


def _deep_merge(base: Any, patch: Any) -> Any:
    if isinstance(base, dict) and isinstance(patch, dict):
        out = dict(base)
        for k, v in patch.items():
            out[k] = _deep_merge(out[k], v) if k in out else v
        return out
    return patch


def _dir_hashes(d: Path) -> Dict[str, str]:
    out: Dict[str, str] = {}
    if not d.is_dir():
        return out
    for p in sorted(d.rglob("*")):
        if "__pycache__" in p.parts:
            continue
        if p.is_file():
            out[p.relative_to(d).as_posix()] = digest_file(p)
    return out


def _pkg_version(name: str) -> Optional[str]:
    try:
        from importlib.metadata import version

        return version(name)
    except Exception:
        return None


def _env_fingerprint() -> Dict[str, Any]:
    return {
        "python": platform.python_version(),
        "sqlite": sqlite3.sqlite_version,
        "numpy": getattr(np, "__version__", None),
        "scipy": _pkg_version("scipy") if sp_stats is not None else None,
        "matplotlib": _pkg_version("matplotlib"),
    }


def _discover_inputs(input_dir: Path, case_path: Optional[Path]) -> Dict[str, Any]:
    """Recursively inventory /input files, dictionaries, tables, SQLite databases, and task prompt."""
    case_obj: Dict[str, Any] = {}
    if case_path and case_path.is_file():
        case_obj = read_json(case_path)
    elif (input_dir / "case.json").is_file():
        case_obj = read_json(input_dir / "case.json")

    task_txt = ""
    for tp in (input_dir / "task.md", Path("task.md")):
        if tp.is_file():
            task_txt = tp.read_text(encoding="utf-8", errors="replace")
            break

    data_files: List[Path] = []
    dict_docs: Dict[str, Any] = {}
    all_files: Dict[str, str] = {}
    for p in sorted(input_dir.rglob("*")):
        if not p.is_file() or "__pycache__" in p.parts:
            continue
        rel = p.relative_to(input_dir).as_posix()
        all_files[rel] = digest_file(p)
        ext = p.suffix.lower()
        if p.name in ("case.json", "task.md"):
            continue
        if ext in (".json", ".yaml", ".yml") and _META_FILE_RE.search(rel):
            try:
                if ext == ".json":
                    dict_docs[rel] = read_json(p)
                else:
                    import yaml  # type: ignore

                    dict_docs[rel] = yaml.safe_load(p.read_text(encoding="utf-8", errors="replace"))
            except Exception:
                pass
            continue
        if ext in _TABLE_EXTS:
            # Skip non-tabular JSON objects that are dictionaries/configs
            if ext == ".json":
                try:
                    probe = read_json(p)
                    if isinstance(probe, dict) and not any(isinstance(v, list) and v and isinstance(v[0], dict) for v in probe.values()):
                        dict_docs[rel] = probe
                        continue
                except Exception:
                    continue
            data_files.append(p)

    return {
        "case": case_obj,
        "case_id": str(case_obj.get("case_id") or "multistep_analysis_case"),
        "task_text": task_txt,
        "dictionaries": dict_docs,
        "data_files": [p.relative_to(input_dir).as_posix() for p in data_files],
        "file_hashes": all_files,
    }


def _extract_dict_column_specs(dictionaries: Dict[str, Any]) -> Tuple[Dict[str, Dict[str, Any]], List[Any]]:
    """Extract declared column dtypes, units, sentinels, and aliases from dictionary JSONs."""
    col_specs: Dict[str, Dict[str, Any]] = {}
    global_sentinels: List[Any] = []
    for doc in dictionaries.values():
        if not isinstance(doc, dict):
            continue
        for sk in ("sentinels", "global_sentinels", "missing_codes", "missing_tokens"):
            if isinstance(doc.get(sk), list):
                global_sentinels.extend(doc[sk])
        cols_node = doc.get("columns") or doc.get("fields") or doc.get("schema")
        entries: List[Tuple[str, Dict[str, Any]]] = []
        if isinstance(cols_node, dict):
            for cn, cs in cols_node.items():
                if isinstance(cs, dict):
                    entries.append((str(cn), dict(cs)))
        elif isinstance(cols_node, list):
            for cs in cols_node:
                if isinstance(cs, dict) and cs.get("name"):
                    entries.append((str(cs["name"]), dict(cs)))
        for cn, cs in entries:
            col_specs[cn] = cs
            col_specs[cn.strip().lower()] = cs
            for al in cs.get("aliases") or []:
                if isinstance(al, str) and al.strip():
                    col_specs[al] = cs
                    col_specs[al.strip().lower()] = cs
    return col_specs, global_sentinels


def _auto_sqlite_left_join(db_path: Path, base_table: str, sq_info: Dict[str, Any], *, drop_unmatched: bool = False) -> Optional[Dict[str, Any]]:
    """Discover a safe, zero-fanout read-only SQLite LEFT JOIN onto lookup/batch metadata tables (supports composite FKs)."""
    tables = sq_info.get("tables") or {}
    base_info = tables.get(base_table)
    if not base_info:
        return None
    base_cols = [c["name"] for c in base_info["columns"]]
    base_col_set = set(base_cols)

    join_clauses: List[str] = []
    select_cols: List[str] = [f't0."{c.replace(chr(34), chr(34)*2)}"' for c in base_cols]
    added_cols = set(base_cols)
    joined_tables: List[Dict[str, Any]] = []
    join_kw = "INNER JOIN" if drop_unmatched else "LEFT JOIN"

    # Group declared foreign keys by FK id ordered by seq (composite-FK safe)
    cand_links: List[Tuple[str, List[Tuple[str, str]]]] = []
    fk_groups: Dict[Tuple[Any, str], List[Tuple[int, str, str]]] = defaultdict(list)
    for idx_fk, fk in enumerate(base_info.get("foreign_keys") or []):
        if fk["table"] in tables and fk["table"] != base_table:
            fk_groups[(fk.get("id", idx_fk), fk["table"])].append((int(fk.get("seq", 0)), fk["from"], fk["to"]))
    for (_, tgt_tbl), pairs in sorted(fk_groups.items(), key=lambda kv: str(kv[0])):
        pairs.sort(key=lambda x: x[0])
        cand_links.append((tgt_tbl, [(l, r) for _, l, r in pairs]))

    for other_t, oinfo in sorted(tables.items()):
        if other_t == base_table or oinfo.get("type") != "table" or oinfo.get("row_count", 0) == 0:
            continue
        if any(t == other_t for t, _ in cand_links):
            continue
        o_cols = [c["name"] for c in oinfo["columns"]]
        shared = [c for c in o_cols if c in base_col_set]
        if len(shared) == 1 and len(set(o_cols) - base_col_set) >= 1:
            k = shared[0]
            cand_links.append((other_t, [(k, k)]))

    if not cand_links:
        return None

    unmatched_total = 0
    for j_idx, (other_t, key_pairs) in enumerate(cand_links, 1):
        oinfo = tables[other_t]
        rcols = [r for _, r in key_pairs]
        key_expr = ", ".join(f'"{r.replace(chr(34), chr(34)*2)}"' for r in rcols)
        ot_q = other_t.replace(chr(34), chr(34) * 2)
        bt_q = base_table.replace(chr(34), chr(34) * 2)
        _, ucheck = query_sqlite_readonly(
            db_path,
            f'SELECT (SELECT COUNT(*) FROM "{ot_q}") AS n_all, (SELECT COUNT(*) FROM (SELECT DISTINCT {key_expr} FROM "{ot_q}")) AS n_dist',
        )
        key_label = ", ".join(f"{l}={r}" for l, r in key_pairs)
        if not ucheck or int(ucheck[0]["cells"]["n_all"]) != int(ucheck[0]["cells"]["n_dist"]):
            joined_tables.append({"table": other_t, "key": key_label, "status": "soft_skipped_non_unique_right_key"})
            continue
        alias = f"t{j_idx}"
        on_cond = " AND ".join(f't0."{l.replace(chr(34), chr(34)*2)}" = {alias}."{r.replace(chr(34), chr(34)*2)}"' for l, r in key_pairs)
        # Count left rows without a matching right row explicitly
        _, mcheck = query_sqlite_readonly(
            db_path,
            f'SELECT COUNT(*) AS n_unmatched FROM "{bt_q}" AS t0 LEFT JOIN "{ot_q}" AS {alias} ON {on_cond} WHERE {alias}."{rcols[0].replace(chr(34), chr(34)*2)}" IS NULL',
        )
        n_unm = int(mcheck[0]["cells"]["n_unmatched"]) if mcheck else 0
        unmatched_total += n_unm
        join_clauses.append(f'{join_kw} "{ot_q}" AS {alias} ON {on_cond}')
        new_c = []
        for c in oinfo["columns"]:
            cn = c["name"]
            if cn not in added_cols:
                select_cols.append(f'{alias}."{cn.replace(chr(34), chr(34)*2)}"')
                added_cols.add(cn)
                new_c.append(cn)
        joined_tables.append({"table": other_t, "key": key_label, "status": "joined", "unmatched_left_rows": n_unm, "added_columns": new_c})

    if not join_clauses:
        return None
    pks = sorted((c["pk"], c["name"]) for c in base_info["columns"] if c["pk"])
    order_sql = " ORDER BY " + ", ".join(f't0."{c.replace(chr(34), chr(34)*2)}"' for _, c in pks) if pks else ""
    sql = f'SELECT {", ".join(select_cols)} FROM "{base_table.replace(chr(34), chr(34)*2)}" AS t0 ' + " ".join(join_clauses) + order_sql
    headers, rows = query_sqlite_readonly(db_path, sql)
    if not drop_unmatched and len(rows) != base_info["row_count"]:
        return {"status": "soft_skipped_row_fanout", "sql": sql, "joined_tables": joined_tables}
    return {
        "status": "ok",
        "sql": sql,
        "base_table": base_table,
        "base_rows": base_info["row_count"],
        "joined_rows": len(rows),
        "unmatched_left_rows": unmatched_total,
        "unmatched_dropped": max(0, base_info["row_count"] - len(rows)) if drop_unmatched else 0,
        "joined_tables": joined_tables,
        "headers": headers,
        "rows": rows,
    }


def _stage_ingest(input_dir: Path, disc: Dict[str, Any], spec: Dict[str, Any], stage_dir: Path) -> Dict[str, Any]:
    """Stage 1: Load primary table, inspect SQLite typeof(), execute safe JOINs & row-level compare_rows parity."""
    stage_dir.mkdir(parents=True, exist_ok=True)
    data_files = disc["data_files"]
    if not data_files:
        empty_cat = {"primary": None, "sources": {}, "parity_checks": [], "sql_queries": [], "empty_input": True}
        write_json(stage_dir / "ingest_catalog.json", empty_cat)
        write_json(stage_dir / "primary_rows.json", [])
        return empty_cat

    loaded: Dict[str, Tuple[Dict[str, Any], List[Dict[str, Any]]]] = {}
    load_errors: Dict[str, str] = {}
    for rel in data_files:
        fp = safe_rel_path(input_dir, rel)
        src_cfg = (spec.get("sources") or {}).get(rel) or {}
        try:
            meta, rows = load_table(fp, src_cfg)
            meta["rel_path"] = rel
            loaded[rel] = (meta, rows)
        except Exception as exc:
            load_errors[rel] = f"{type(exc).__name__}: {exc}"

    require(bool(loaded), f"All input data files failed to load: {load_errors}")

    # Choose primary source (explicit spec -> non-SQLite CSV/TSV/XLSX if present else largest SQLite)
    primary_rel = spec.get("primary_input")
    if primary_rel:
        if "::" in primary_rel:
            db_rel, tbl = primary_rel.split("::", 1)
            fp = safe_rel_path(input_dir, db_rel)
            meta, rows = load_table(fp, {"table": tbl})
            meta["rel_path"] = db_rel
            loaded[primary_rel] = (meta, rows)
        else:
            # Allow basename match
            if primary_rel not in loaded:
                for k in loaded:
                    if Path(k).name == Path(primary_rel).name:
                        primary_rel = k
                        break
            require(primary_rel in loaded, f"Primary input {primary_rel!r} not found in {list(loaded)}")
    else:
        non_sq = [k for k in loaded if loaded[k][0]["format"] not in ("sqlite", "sqlite3", "db")]
        cands = non_sq if non_sq else list(loaded.keys())
        primary_rel = max(cands, key=lambda k: (loaded[k][0]["row_count"], len(loaded[k][0]["headers"])))

    p_meta, p_rows = loaded[primary_rel]
    p_headers = list(p_meta["headers"])
    sql_results: List[Dict[str, Any]] = []
    join_audit: Optional[Dict[str, Any]] = None

    # Safe automatic SQLite LEFT JOIN when primary is SQLite with lookup tables
    if p_meta["format"] in ("sqlite", "sqlite3", "db") and p_meta.get("selected_table") and len(p_meta.get("tables") or {}) > 1:
        drop_unm = bool((spec.get("ingest") or {}).get("drop_unmatched", False))
        jres = _auto_sqlite_left_join(safe_rel_path(input_dir, p_meta["rel_path"]), p_meta["selected_table"], p_meta, drop_unmatched=drop_unm)
        if jres and jres["status"] == "ok":
            p_headers = jres["headers"]
            p_rows = jres["rows"]
            join_audit = {k: v for k, v in jres.items() if k not in ("headers", "rows")}
            sql_csv = stage_dir / "sql_results" / "auto_joined_primary.csv"
            write_csv(sql_csv, p_headers, [[r["cells"].get(h, "") for h in p_headers] for r in p_rows])
            sql_results.append({"id": "auto_joined_primary", "status": "ok", "row_count": len(p_rows), "sql": jres["sql"], "csv": "sql_results/auto_joined_primary.csv"})
        elif jres:
            join_audit = jres

    # Execute any custom read-only SQL queries from spec
    for q in spec.get("sql_queries") or []:
        qid = re.sub(r"[^A-Za-z0-9_-]+", "_", str(q.get("id") or "custom_sql"))
        db_rel = q.get("database") or next((k for k in loaded if loaded[k][0]["format"] in ("sqlite", "sqlite3", "db")), None)
        if not db_rel:
            sql_results.append({"id": qid, "status": "error", "error": "No SQLite database found for query."})
            continue
        try:
            qh, qr = query_sqlite_readonly(safe_rel_path(input_dir, db_rel), q["sql"], q.get("params") or ())
            qcsv = stage_dir / "sql_results" / f"{qid}.csv"
            write_csv(qcsv, qh, [[r["cells"].get(h, "") for h in qh] for r in qr])
            sql_results.append({"id": qid, "status": "ok", "row_count": len(qr), "headers": qh, "sql": q["sql"], "csv": f"sql_results/{qid}.csv"})
        except Exception as exc:
            sql_results.append({"id": qid, "status": "error", "error": str(exc), "sql": q.get("sql")})

    # Row-level compare_rows parity against all other loaded sources (e.g., CSV vs SQLite mirror!)
    parity_checks: List[Dict[str, Any]] = []
    for other_rel, (o_meta, o_rows) in loaded.items():
        if other_rel == primary_rel:
            continue
        if o_meta.get("sha256") == p_meta.get("sha256") and o_meta.get("selected_table") == p_meta.get("selected_table"):
            continue
        cmp = compare_rows(primary_rel, p_rows, p_headers, other_rel, o_rows, o_meta["headers"])
        if cmp.get("comparable") and len(cmp.get("shared_columns") or []) >= max(2, int(min(len(p_headers), len(o_meta["headers"])) * 0.5)):
            parity_checks.append(cmp)

    catalog = {
        "primary": primary_rel,
        "primary_headers": p_headers,
        "primary_row_count": len(p_rows),
        "join_audit": join_audit,
        "sources": {k: v[0] for k, v in loaded.items()},
        "load_errors": load_errors,
        "parity_checks": parity_checks,
        "sql_queries": sql_results,
        "empty_input": len(p_rows) == 0,
    }
    write_json(stage_dir / "ingest_catalog.json", catalog)
    write_json(stage_dir / "primary_rows.json", p_rows)
    return catalog


def _stage_clean(ingest_dir: Path, disc: Dict[str, Any], spec: Dict[str, Any], stage_dir: Path) -> Dict[str, Any]:
    """Stage 2: Deterministic cleaning with 10-class separation, Decimal units, exclusion ledger, and denominator provenance."""
    stage_dir.mkdir(parents=True, exist_ok=True)
    cat = read_json(ingest_dir / "ingest_catalog.json")
    raw_rows: List[Dict[str, Any]] = read_json(ingest_dir / "primary_rows.json")
    headers: List[str] = list(cat.get("primary_headers") or [])

    clean_cfg = dict(spec.get("clean") or {})
    dict_cols, dict_sents = _extract_dict_column_specs(disc.get("dictionaries") or {})
    global_sentinels = list(dict.fromkeys(list(dict_sents) + list(clean_cfg.get("sentinels") or [])))
    allow_zero_sent = bool(clean_cfg.get("allow_zero_as_sentinel", False))

    # Zero-unit sentinel guard
    if not allow_zero_sent:
        for tok in global_sentinels:
            try:
                require(Decimal(str(tok).strip()) != 0, "Zero-unit sentinel guard: 0 cannot be a sentinel without allow_zero_as_sentinel=true.")
            except Exception as exc:
                if "Zero-unit" in str(exc):
                    raise

    # Step 2.1: Column renames
    rename_map = dict(clean_cfg.get("rename_columns") or {})
    out_headers = [rename_map.get(h, h) for h in headers]
    if len(set(out_headers)) != len(out_headers):
        raise ValueError(f"Duplicate column names after rename_columns: {out_headers}")

    # Infer which columns are numeric vs categorical vs identifier
    col_values_raw: Dict[str, List[str]] = {oh: [] for oh in out_headers}
    for r in raw_rows:
        for h, oh in zip(headers, out_headers):
            col_values_raw[oh].append(str(r["cells"].get(h, "")))

    raw_col_cfg: Dict[str, Dict[str, Any]] = dict(clean_cfg.get("columns") or {})
    col_cfg_map: Dict[str, Dict[str, Any]] = {}
    for h_orig, oh in zip(headers, out_headers):
        merged: Dict[str, Any] = {}
        for cand_k in (oh, oh.strip().lower(), h_orig, h_orig.strip().lower()):
            if cand_k in dict_cols:
                merged.update(dict_cols[cand_k])
                break
        if oh in raw_col_cfg:
            ov = raw_col_cfg[oh]
            if merged.get("sentinels") and ov.get("sentinels"):
                merged_s = list(dict.fromkeys(list(merged["sentinels"]) + list(ov["sentinels"])))
                merged.update(ov)
                merged["sentinels"] = merged_s
            else:
                merged.update(ov)
        col_cfg_map[oh] = merged

    id_columns: List[str] = []
    numeric_columns: List[str] = []
    categorical_columns: List[str] = []
    for oh in out_headers:
        cmeta = col_cfg_map.get(oh) or {}
        decl_t = str(cmeta.get("type") or cmeta.get("dtype") or "").strip().lower()
        if is_identifier_column(oh, col_values_raw[oh], declared_type=decl_t or None):
            id_columns.append(oh)
            continue
        if decl_t in ("number", "numeric", "float", "decimal", "integer", "int"):
            numeric_columns.append(oh)
            continue
        if decl_t in ("string", "str", "category", "categorical", "date", "datetime"):
            categorical_columns.append(oh)
            continue
        # Auto-infer numeric when >= 70% of non-empty values parse as numeric or censored numeric
        non_empty = [v for v in col_values_raw[oh] if v.strip()]
        if non_empty:
            n_num = sum(
                1
                for v in non_empty
                if classify_cell(v, sentinels=global_sentinels, allow_zero_as_sentinel=allow_zero_sent)["status"]
                in ("valid_numeric", "true_zero", "below_lod", "above_ulq", "sentinel_numeric", "not_detected")
            )
            if n_num / len(non_empty) >= 0.7:
                numeric_columns.append(oh)
            else:
                categorical_columns.append(oh)
        else:
            categorical_columns.append(oh)

    # Step 2.2: Clean cell-by-cell with 10-class taxonomy, exact Decimal units, and full change_log
    unit_convs = dict(clean_cfg.get("unit_conversions") or {})
    change_records: List[Dict[str, Any]] = []
    unit_log: List[Dict[str, Any]] = []
    censor_records: List[Dict[str, Any]] = []
    exclusion_steps: List[Dict[str, Any]] = []
    join_dropped = int((cat.get("join_audit") or {}).get("unmatched_dropped", 0))
    raw_rows_base = len(raw_rows) + join_dropped
    if join_dropped > 0:
        exclusion_steps.append({
            "step": "1.5_sqlite_join_drop_unmatched",
            "rows_removed": join_dropped,
            "reason": "Unmatched left rows removed under drop_unmatched=true",
        })

    denom_counts: Dict[str, Counter] = {c: Counter() for c in out_headers}
    cleaned_recs: List[Dict[str, Any]] = []

    for r in raw_rows:
        ridx = int(r.get("_raw_row_idx", len(cleaned_recs) + 1))
        null_set = {rename_map.get(nc, nc) for nc in (r.get("_null_cols") or [])}
        row_cells: Dict[str, str] = {}
        row_nums: Dict[str, Optional[float]] = {}
        row_status: Dict[str, str] = {}
        row_censor: Dict[str, Dict[str, Any]] = {}
        row_flags: List[str] = []

        for h, oh in zip(headers, out_headers):
            raw_v = str(r["cells"].get(h, ""))
            fixed_v, n_moj = repair_mojibake(raw_v)
            if n_moj > 0:
                change_records.append({"raw_row_idx": ridx, "column": oh, "action": "mojibake_repaired", "before": raw_v, "after": fixed_v})
                row_flags.append(f"{oh}:mojibake_repaired")

            if oh in id_columns:
                v_clean = fixed_v.strip()
                row_cells[oh] = v_clean
                row_status[oh] = "missing_explicit" if (oh in null_set or not v_clean) else "valid_id"
                denom_counts[oh][row_status[oh]] += 1
                continue

            if oh not in numeric_columns:
                v_clean = fixed_v.strip()
                low = v_clean.lower()
                if oh in null_set or low in ("", "na", "n/a", "null", "none", "nan"):
                    if v_clean:
                        change_records.append({"raw_row_idx": ridx, "column": oh, "action": "missing_to_null", "before": raw_v, "after": ""})
                    row_cells[oh] = ""
                    row_status[oh] = "missing_explicit"
                else:
                    row_cells[oh] = v_clean
                    row_status[oh] = "valid_string"
                denom_counts[oh][row_status[oh]] += 1
                continue

            # Numeric column cleaning
            c_spec = col_cfg_map.get(oh) or {}
            col_sents = list(dict.fromkeys(global_sentinels + list(c_spec.get("sentinels") or [])))
            cls = classify_cell(
                fixed_v,
                is_null=(oh in null_set),
                sentinels=col_sents,
                allow_zero_as_sentinel=bool(c_spec.get("allow_zero_as_sentinel", allow_zero_sent)),
            )
            st = cls["status"]
            row_status[oh] = st
            denom_counts[oh][st] += 1

            if st in ("valid_numeric", "true_zero"):
                dec_v: Decimal = cls["numeric"]
                # Apply optional unit conversion
                uc = unit_convs.get(oh) or {}
                tgt_u = uc.get("to_unit") or uc.get("target_unit") or c_spec.get("target_unit")
                src_u = cls["unit"] or uc.get("from_unit") or uc.get("source_unit") or c_spec.get("source_unit")
                conv_failed = False
                if tgt_u and (src_u or uc.get("factor") is not None):
                    cv = convert_decimal(
                        dec_v,
                        src_u or tgt_u,
                        tgt_u,
                        molecular_weight_g_mol=uc.get("molecular_weight_g_mol") or c_spec.get("molecular_weight_g_mol"),
                        custom_factor=uc.get("factor"),
                        custom_offset=uc.get("offset", 0),
                        max_decimals=c_spec.get("max_decimals"),
                        is_interval_width=(str(c_spec.get("scale_mode") or "point").lower() in ("width", "difference")),
                    )
                    if cv["ok"]:
                        if cv["status"] != "identity":
                            unit_log.append({
                                "raw_row_idx": ridx, "column": oh, "raw_value": format_decimal(dec_v),
                                "from_unit": cv["from_unit"], "to_unit": cv["to_unit"],
                                "converted_value": cv["converted_str"], "formula": cv["formula"],
                                "is_interval_width": cv["is_interval_width"], "round_trip_ok": cv["round_trip_ok"],
                            })
                        dec_v = cv["converted_decimal"]
                    else:
                        conv_failed = True
                        denom_counts[oh][st] -= 1
                        row_status[oh] = "invalid_parse"
                        denom_counts[oh]["invalid_parse"] += 1
                        row_flags.append(f"{oh}:unit_error({cv['status']})")
                        change_records.append({"raw_row_idx": ridx, "column": oh, "action": f"unit_conversion_failed({cv['status']})", "before": raw_v, "after": ""})
                        row_cells[oh] = ""
                        row_nums[oh] = None
                if not conv_failed:
                    out_s = format_decimal(dec_v)
                    if out_s != raw_v.strip():
                        change_records.append({"raw_row_idx": ridx, "column": oh, "action": "numeric_standardized", "before": raw_v, "after": out_s})
                    row_cells[oh] = out_s
                    row_nums[oh] = float(dec_v)
            elif st in ("below_lod", "above_ulq", "not_detected"):
                row_cells[oh] = ""
                row_nums[oh] = None
                raw_bound_dec = cls["censor_bound"]
                bound_f = float(raw_bound_dec) if raw_bound_dec is not None else None
                raw_bound_f = bound_f
                bound_unit = cls["unit"]
                uc = unit_convs.get(oh) or {}
                tgt_u = uc.get("to_unit") or uc.get("target_unit") or c_spec.get("target_unit")
                src_u = cls["unit"] or uc.get("from_unit") or uc.get("source_unit") or c_spec.get("source_unit")
                if raw_bound_dec is not None and tgt_u and (src_u or uc.get("factor") is not None):
                    cv_b = convert_decimal(
                        raw_bound_dec,
                        src_u or tgt_u,
                        tgt_u,
                        molecular_weight_g_mol=uc.get("molecular_weight_g_mol") or c_spec.get("molecular_weight_g_mol"),
                        custom_factor=uc.get("factor"),
                        custom_offset=uc.get("offset", 0),
                        max_decimals=c_spec.get("max_decimals"),
                        is_interval_width=(str(c_spec.get("scale_mode") or "point").lower() in ("width", "difference")),
                    )
                    if cv_b["ok"]:
                        bound_f = float(cv_b["converted_decimal"])
                        bound_unit = cv_b["to_unit"]
                        if cv_b["status"] != "identity":
                            unit_log.append({
                                "raw_row_idx": ridx, "column": oh, "raw_value": f"{cls['censor_op']}{format_decimal(raw_bound_dec)}",
                                "from_unit": cv_b["from_unit"], "to_unit": cv_b["to_unit"],
                                "converted_value": f"{cls['censor_op']}{cv_b['converted_str']}", "formula": cv_b["formula"],
                                "is_interval_width": cv_b["is_interval_width"], "round_trip_ok": cv_b["round_trip_ok"],
                            })
                    else:
                        bound_f = None
                        row_flags.append(f"{oh}:censor_unit_error({cv_b['status']})")
                cinfo = {"raw_row_idx": ridx, "column": oh, "status": st, "raw": raw_v, "operator": cls["censor_op"], "raw_bound": raw_bound_f, "bound": bound_f, "unit": bound_unit}
                censor_records.append(cinfo)
                row_censor[oh] = cinfo
                row_flags.append(f"{oh}:{st}({raw_v.strip()})")
                change_records.append({"raw_row_idx": ridx, "column": oh, "action": f"{st}_recorded_no_imputation", "before": raw_v, "after": ""})
            else:
                row_cells[oh] = ""
                row_nums[oh] = None
                if raw_v.strip():
                    row_flags.append(f"{oh}:{st}")
                    change_records.append({"raw_row_idx": ridx, "column": oh, "action": f"{st}_to_null", "before": raw_v, "after": ""})

        # Derived columns (e.g. ratio/diff/sum/product)
        for dc in clean_cfg.get("derived_columns") or []:
            dname = str(dc["name"])
            if dname not in out_headers:
                out_headers.append(dname)
                numeric_columns.append(dname)
                denom_counts[dname] = Counter()
            lv = row_nums.get(dc.get("left", ""))
            rv = row_nums.get(dc.get("right", ""))
            op = str(dc.get("op") or "ratio")
            val_d: Optional[float] = None
            if lv is not None and rv is not None:
                if op == "ratio" and rv != 0:
                    val_d = lv / rv
                elif op == "diff":
                    val_d = lv - rv
                elif op == "sum":
                    val_d = lv + rv
                elif op == "product":
                    val_d = lv * rv
            if val_d is not None and math.isfinite(val_d):
                row_cells[dname] = repr(float(val_d))
                row_nums[dname] = float(val_d)
                row_status[dname] = "true_zero" if val_d == 0 else "valid_numeric"
            else:
                row_cells[dname] = ""
                row_nums[dname] = None
                row_status[dname] = "missing_explicit"
            denom_counts[dname][row_status[dname]] += 1

        cleaned_recs.append({
            "_raw_row_idx": ridx,
            "cells": row_cells,
            "nums": row_nums,
            "status": row_status,
            "censor": row_censor,
            "flags": row_flags,
        })

    # Record cell-level non-valid exclusions in exclusion_ledger
    cell_excl_by_kind = Counter()
    for c in numeric_columns:
        for k in ("below_lod", "above_ulq", "not_detected", "sentinel_numeric", "missing_explicit", "excel_error", "invalid_parse"):
            if denom_counts[c][k] > 0:
                cell_excl_by_kind[k] += denom_counts[c][k]
    if cell_excl_by_kind:
        exclusion_steps.append({
            "step": "2.2_cell_classification",
            "rows_removed": 0,
            "cells_excluded_from_numeric_stats": dict(cell_excl_by_kind),
            "note": "Censored (<LOD/ND), sentinel, missing, and invalid cells are preserved in audit metadata and excluded from point means without unauthorized imputation.",
        })

    # Step 2.3: Duplicate & Primary-Key handling (order-independent signature, strict PK validation!)
    dup_cfg = dict(clean_cfg.get("duplicate_policy") or {})
    dup_action = str(dup_cfg.get("action") or "keep_flag")
    raw_pk = [str(c) for c in (dup_cfg.get("primary_key") or [])]
    missing_pk = [c for c in raw_pk if c not in out_headers]
    require(not missing_pk, f"Configured duplicate_policy.primary_key column(s) not found in headers {out_headers}: {missing_pk}")
    pk_cols = raw_pk
    non_id_cols = [c for c in out_headers if c not in id_columns]
    dup_groups: List[Dict[str, Any]] = []
    conflicts: List[Dict[str, Any]] = []
    dropped_rows = join_dropped

    def _row_dup_sig(rec: Dict[str, Any]) -> Tuple[Tuple[str, str, str, str], ...]:
        return tuple(
            (
                rec["cells"].get(c, ""),
                rec["status"].get(c, ""),
                str((rec["censor"].get(c) or {}).get("raw", "")),
                str((rec["censor"].get(c) or {}).get("unit", "")),
            )
            for c in non_id_cols
        )

    if pk_cols:
        by_pk: Dict[Tuple[str, ...], List[Dict[str, Any]]] = defaultdict(list)
        for rec in cleaned_recs:
            pk_val = tuple(rec["cells"].get(c, "") for c in pk_cols)
            by_pk[pk_val].append(rec)
        kept_recs: List[Dict[str, Any]] = []
        removed_idxs: List[int] = []
        for pk_val, grp in by_pk.items():
            if len(grp) == 1:
                kept_recs.append(grp[0])
                continue
            sigs = {_row_dup_sig(r) for r in grp}
            if len(sigs) == 1:
                dup_groups.append({"kind": "pk_exact_duplicate", "primary_key": dict(zip(pk_cols, pk_val)), "raw_row_indices": [r["_raw_row_idx"] for r in grp]})
                if dup_action in ("drop_exact", "collapse"):
                    kept_recs.append(grp[0])
                    for dr in grp[1:]:
                        removed_idxs.append(dr["_raw_row_idx"])
                        dropped_rows += 1
                else:
                    for r in grp:
                        r["flags"].append("duplicate_retained")
                        kept_recs.append(r)
            else:
                diff_c = [
                    c for c in non_id_cols
                    if len({(r["cells"].get(c, ""), r["status"].get(c, ""), str((r["censor"].get(c) or {}).get("raw", ""))) for r in grp}) > 1
                ]
                dup_groups.append({"kind": "pk_conflict", "primary_key": dict(zip(pk_cols, pk_val)), "differing_columns": diff_c, "raw_row_indices": [r["_raw_row_idx"] for r in grp]})
                for r in grp:
                    r["flags"].append("pk_conflict")
                    conflicts.append({"raw_row_idx": r["_raw_row_idx"], "primary_key": dict(zip(pk_cols, pk_val)), "differing_columns": diff_c})
                    if dup_cfg.get("isolate_conflicts", True):
                        removed_idxs.append(r["_raw_row_idx"])
                        dropped_rows += 1
                    else:
                        kept_recs.append(r)
        kept_recs.sort(key=lambda r: r["_raw_row_idx"])
        cleaned_recs = kept_recs
        if removed_idxs:
            exclusion_steps.append({"step": "2.3_pk_dedup_and_conflicts", "rows_removed": len(removed_idxs), "raw_row_indices": sorted(removed_idxs)[:30]})
    else:
        sig_groups: Dict[Tuple[Tuple[str, str, str, str], ...], List[Dict[str, Any]]] = defaultdict(list)
        for rec in cleaned_recs:
            sig_groups[_row_dup_sig(rec)].append(rec)
        removed_idxs: List[int] = []
        keep_set: Set[int] = set()
        for sig, grp in sig_groups.items():
            if len(grp) > 1:
                dup_groups.append({"kind": "keyless_exact_duplicate", "count": len(grp), "raw_row_indices": [r["_raw_row_idx"] for r in grp]})
                if dup_action in ("drop_exact", "collapse"):
                    keep_set.add(grp[0]["_raw_row_idx"])
                    for dr in grp[1:]:
                        removed_idxs.append(dr["_raw_row_idx"])
                        dropped_rows += 1
                else:
                    for r in grp:
                        r["flags"].append("keyless_duplicate_preserved")
                        keep_set.add(r["_raw_row_idx"])
            else:
                keep_set.add(grp[0]["_raw_row_idx"])
        if dup_action in ("drop_exact", "collapse") and removed_idxs:
            cleaned_recs = [r for r in cleaned_recs if r["_raw_row_idx"] in keep_set]
            exclusion_steps.append({"step": "2.3_keyless_drop_exact", "rows_removed": len(removed_idxs), "raw_row_indices": sorted(removed_idxs)[:30]})

    # Step 2.4: Non-destructive IQR outlier flagging (empty-IQR safe!)
    outlier_summary: Dict[str, Any] = {}
    for col in numeric_columns:
        pts = [(r, r["nums"][col]) for r in cleaned_recs if r["nums"].get(col) is not None]
        if len(pts) < 6:
            continue
        svals = sorted(v for _, v in pts)
        q1 = svals[len(svals) // 4]
        q3 = svals[(3 * len(svals)) // 4]
        iqr = q3 - q1
        if iqr <= 0:
            outlier_summary[col] = {"iqr_degenerate": True, "flagged_count": 0, "raw_row_indices": []}
            continue
        lo, hi = q1 - 1.5 * iqr, q3 + 1.5 * iqr
        flagged = [r["_raw_row_idx"] for r, v in pts if v < lo or v > hi]
        for r, v in pts:
            if v < lo or v > hi:
                r["flags"].append(f"{col}:iqr_outlier")
        if flagged:
            outlier_summary[col] = {"iqr_degenerate": False, "fences": [round(lo, 6), round(hi, 6)], "flagged_count": len(flagged), "raw_row_indices": flagged}

    # Build per-field denominator provenance directly from final cleaned rows
    denom_provenance: Dict[str, Any] = {}
    for col in out_headers:
        st_c = Counter(r["status"].get(col, "unknown") for r in cleaned_recs)
        n_valid = st_c["valid_numeric"] + st_c["true_zero"] if col in numeric_columns else st_c["valid_string"] + st_c["valid_id"]
        denom_provenance[col] = {
            "role": "identifier" if col in id_columns else ("numeric" if col in numeric_columns else "categorical"),
            "n_raw": len(raw_rows),
            "n_after_row_cleaning": len(cleaned_recs),
            "n_valid": n_valid,
            "n_true_zero": st_c["true_zero"],
            "n_censored": st_c["below_lod"] + st_c["above_ulq"] + st_c["not_detected"],
            "n_sentinel": st_c["sentinel_numeric"],
            "n_missing": st_c["missing_explicit"],
            "n_error_or_invalid": st_c["excel_error"] + st_c["invalid_parse"],
        }

    # Write cleaned CSV + audited CSV + ledgers
    write_csv(stage_dir / "cleaned_data.csv", out_headers, [[r["cells"].get(h, "") for h in out_headers] for r in cleaned_recs])
    aud_headers = ["_raw_row_idx"] + out_headers + ["_audit_flags"]
    write_csv(
        stage_dir / "cleaned_data_audited.csv",
        aud_headers,
        [[r["_raw_row_idx"]] + [r["cells"].get(h, "") for h in out_headers] + ["; ".join(r["flags"])] for r in cleaned_recs],
    )
    audit = {
        "raw_rows": raw_rows_base,
        "cleaned_rows": len(cleaned_recs),
        "dropped_rows": dropped_rows,
        "retention_pct": round(100.0 * len(cleaned_recs) / raw_rows_base, 2) if raw_rows_base else 0.0,
        "headers": out_headers,
        "id_columns": id_columns,
        "numeric_columns": numeric_columns,
        "categorical_columns": categorical_columns,
        "duplicate_policy": dup_action,
        "duplicate_groups": dup_groups,
        "duplicate_excess_rows": sum(max(0, len(dg.get("raw_row_indices") or []) - 1) for dg in dup_groups if dg.get("kind") != "pk_conflict"),
        "conflicts": conflicts,
        "censor_records": censor_records,
        "unit_conversions": unit_log,
        "outlier_summary": outlier_summary,
        "change_records_count": len(change_records),
    }
    write_json(stage_dir / "cleaning_audit.json", audit)
    write_json(stage_dir / "cleaned_records.json", cleaned_recs)
    write_json(stage_dir / "change_records.json", change_records)
    write_json(stage_dir / "exclusion_ledger.json", {"raw_rows": raw_rows_base, "cleaned_rows": len(cleaned_recs), "total_rows_removed": dropped_rows, "steps": exclusion_steps})
    write_json(stage_dir / "denominator_provenance.json", denom_provenance)
    return audit


def _holm_adjust(pvals: List[float]) -> List[float]:
    m = len(pvals)
    if m == 0:
        return []
    order = sorted(range(m), key=lambda i: pvals[i])
    adj = [1.0] * m
    running = 0.0
    for rank, idx in enumerate(order):
        val = min(1.0, pvals[idx] * (m - rank))
        running = max(running, val)
        adj[idx] = running
    return adj


def _bh_fdr_adjust(pvals: List[float]) -> List[float]:
    m = len(pvals)
    if m == 0:
        return []
    order = sorted(range(m), key=lambda i: pvals[i], reverse=True)
    adj = [1.0] * m
    running = 1.0
    for rev_i, idx in enumerate(order):
        rank = m - rev_i
        val = min(1.0, pvals[idx] * m / rank)
        running = min(running, val)
        adj[idx] = running
    return adj


def _quantile_linear(sorted_vals: List[float], q: float) -> float:
    n = len(sorted_vals)
    if n == 1:
        return sorted_vals[0]
    pos = q * (n - 1)
    lo, hi = int(math.floor(pos)), int(math.ceil(pos))
    return sorted_vals[lo] if lo == hi else sorted_vals[lo] + (pos - lo) * (sorted_vals[hi] - sorted_vals[lo])


def _welch_t_2(a: List[float], b: List[float]) -> Tuple[float, float, float, float]:
    """Return (t_stat, p_val, hedges_g, diff) using scipy when installed or clean normal fallback."""
    na, nb = len(a), len(b)
    ma, mb = statistics.mean(a), statistics.mean(b)
    va = statistics.variance(a) if na >= 2 else 0.0
    vb = statistics.variance(b) if nb >= 2 else 0.0
    diff = ma - mb
    if va == 0.0 and vb == 0.0:
        return 0.0, 1.0, 0.0, diff
    if sp_stats is not None:
        res = sp_stats.ttest_ind(a, b, equal_var=False)
        t_s = float(res.statistic) if math.isfinite(float(res.statistic)) else 0.0
        p_v = float(res.pvalue) if math.isfinite(float(res.pvalue)) else 1.0
    else:
        se = math.sqrt(va / na + vb / nb)
        t_s = diff / se if se > 0 else 0.0
        p_v = math.erfc(abs(t_s) / math.sqrt(2.0))
    sp = math.sqrt(((na - 1) * va + (nb - 1) * vb) / max(1, na + nb - 2))
    d = diff / sp if sp > 0 else 0.0
    j = 1.0 - 3.0 / max(1.0, 4.0 * (na + nb - 2) - 1.0)
    return t_s, p_v, d * j, diff


def _mwu_2(a: List[float], b: List[float]) -> Tuple[float, float, float]:
    """Mann-Whitney U with exact U=0 edge handling and signed rank-biserial r."""
    na, nb = len(a), len(b)
    if len(set(a + b)) <= 1:
        return na * nb / 2.0, 1.0, 0.0
    if sp_stats is not None:
        res = sp_stats.mannwhitneyu(a, b, alternative="two-sided")
        u_stat = float(res.statistic) if math.isfinite(float(res.statistic)) else (na * nb / 2.0)
        p_val = float(res.pvalue) if math.isfinite(float(res.pvalue)) else 1.0
    else:
        # Exact rank sum fallback
        combined = sorted([(v, 0) for v in a] + [(v, 1) for v in b], key=lambda x: x[0])
        rsum = 0.0
        i = 0
        while i < len(combined):
            j = i
            while j < len(combined) and combined[j][0] == combined[i][0]:
                j += 1
            avg_r = (i + 1 + j) / 2.0
            for k in range(i, j):
                if combined[k][1] == 0:
                    rsum += avg_r
            i = j
        u_stat = rsum - na * (na + 1) / 2.0
        mu = na * nb / 2.0
        sd = math.sqrt(na * nb * (na + nb + 1) / 12.0)
        z = (u_stat - mu) / sd if sd > 0 else 0.0
        p_val = math.erfc(abs(z) / math.sqrt(2.0))
    # Signed rank-biserial r in [-1, 1]: +1 when A > B completely (U == na*nb), -1 when A < B completely (U == 0)
    r_rb = (2.0 * u_stat / (na * nb)) - 1.0 if (na * nb) > 0 else 0.0
    return u_stat, p_val, r_rb


def _avg_ranks(vals: Sequence[float]) -> List[float]:
    n = len(vals)
    order = sorted(range(n), key=lambda i: vals[i])
    ranks = [0.0] * n
    i = 0
    while i < n:
        j = i
        while j + 1 < n and vals[order[j + 1]] == vals[order[i]]:
            j += 1
        avg_r = 0.5 * (i + j) + 1.0
        for k in range(i, j + 1):
            ranks[order[k]] = avg_r
        i = j + 1
    return ranks


def _pearson_stdlib(xs: Sequence[float], ys: Sequence[float]) -> float:
    mx, my = statistics.mean(xs), statistics.mean(ys)
    num = sum((x - mx) * (y - my) for x, y in zip(xs, ys))
    den = math.sqrt(sum((x - mx) ** 2 for x in xs) * sum((y - my) ** 2 for y in ys))
    return num / den if den > 0 else 0.0


def _run_group_comparison(rows: Sequence[Dict[str, Any]], gcol: str, vcol: str) -> Optional[Dict[str, Any]]:
    by_g: Dict[str, List[float]] = defaultdict(list)
    for r in rows:
        gv = str(r["cells"].get(gcol, "")).strip()
        vv = r["nums"].get(vcol)
        if gv and vv is not None and math.isfinite(vv):
            by_g[gv].append(vv)
    excluded_singletons = [g for g, pts in by_g.items() if len(pts) < 2]
    valid_groups = sorted(g for g, pts in by_g.items() if len(pts) >= 2)
    if len(valid_groups) < 2:
        return None

    summaries: Dict[str, Dict[str, Any]] = {}
    norm_ok: Optional[bool] = True if sp_stats is not None else None
    zero_var = False
    for g in valid_groups:
        pts = sorted(by_g[g])
        n = len(pts)
        sd = statistics.stdev(pts) if n >= 2 else 0.0
        if sd == 0.0:
            zero_var = True
        sh_p: Optional[float] = None
        if n < 6 and norm_ok is not None:
            norm_ok = False
        if n >= 3 and sd > 0 and sp_stats is not None:
            sample = pts if n <= 5000 else [pts[int(i * (n - 1) / 4999)] for i in range(5000)]
            sh_raw = float(sp_stats.shapiro(sample).pvalue)
            if math.isfinite(sh_raw):
                sh_p = sh_raw
                if sh_p < 0.05:
                    norm_ok = False
        summaries[g] = {
            "n": n,
            "mean": statistics.mean(pts),
            "sd": sd,
            "median": _quantile_linear(pts, 0.5),
            "iqr": _quantile_linear(pts, 0.75) - _quantile_linear(pts, 0.25),
            "min": pts[0],
            "max": pts[-1],
            "shapiro_p": sh_p,
        }

    arrays = [by_g[g] for g in valid_groups]
    k = len(valid_groups)
    total_n = sum(len(a) for a in arrays)
    g_low = min(valid_groups, key=lambda g: summaries[g]["mean"])
    g_high = max(valid_groups, key=lambda g: summaries[g]["mean"])
    direction_pair = [valid_groups[0], valid_groups[1]] if k == 2 else [g_low, g_high]
    direction_delta = summaries[direction_pair[1]]["mean"] - summaries[direction_pair[0]]["mean"]

    # Constant / zero-variance across all groups -> honestly not testable
    if len({x for a in arrays for x in a}) <= 1:
        return {
            "group_col": gcol,
            "value_col": vcol,
            "groups": valid_groups,
            "excluded_singleton_groups": excluded_singletons,
            "n_total": total_n,
            "normality_passed": None,
            "brown_forsythe_p": None,
            "homoscedastic": None,
            "primary_test": "constant_no_variance",
            "statistic": None,
            "p_value": None,
            "effect_name": "none",
            "effect_size": None,
            "secondary_test": None,
            "secondary_p": None,
            "dual_track_concordant": None,
            "rationale": "All valid observations are identical (zero variance); inferential hypothesis test is not applicable.",
            "group_summaries": summaries,
            "pairwise_posthoc": [],
            "direction_pair": direction_pair,
            "direction_delta": 0.0,
        }

    # Missing scipy -> honest descriptive-only fallback (never fabricate p=1.0 or normality_passed=True!)
    if sp_stats is None:
        return {
            "group_col": gcol,
            "value_col": vcol,
            "groups": valid_groups,
            "excluded_singleton_groups": excluded_singletons,
            "n_total": total_n,
            "normality_passed": None,
            "brown_forsythe_p": None,
            "homoscedastic": None,
            "primary_test": "descriptive_only_no_scipy",
            "statistic": None,
            "p_value": None,
            "effect_name": "mean_diff",
            "effect_size": direction_delta,
            "secondary_test": None,
            "secondary_p": None,
            "dual_track_concordant": None,
            "rationale": "scipy is unavailable; group summaries computed without inferential p-values.",
            "group_summaries": summaries,
            "pairwise_posthoc": [],
            "direction_pair": direction_pair,
            "direction_delta": direction_delta,
        }

    # Brown-Forsythe homoscedasticity (guard NaN when n=2 or identical deviations from median)
    bf_p: Optional[float] = None
    homoscedastic = True
    if not zero_var and all(len(a) >= 3 for a in arrays):
        bf_raw = float(sp_stats.levene(*arrays, center="median").pvalue)
        if math.isfinite(bf_raw):
            bf_p = bf_raw
            homoscedastic = bf_p >= 0.05

    pairwise: List[Dict[str, Any]] = []
    if k == 2:
        g1, g2 = valid_groups[0], valid_groups[1]
        a, b = by_g[g1], by_g[g2]
        t_stat, t_p, hg, _ = _welch_t_2(a, b)
        u_stat, u_p, r_rb = _mwu_2(a, b)
        if norm_ok and not zero_var:
            primary_test, stat_v, p_v, eff_name, eff_v = ("student_t" if homoscedastic else "welch_t"), t_stat, t_p, "hedges_g", hg
            if homoscedastic:
                res_s = sp_stats.ttest_ind(a, b, equal_var=True)
                stat_v, p_v = float(res_s.statistic), float(res_s.pvalue)
            sec_test, sec_p = "mann_whitney_u", u_p
            rationale = "Groups passed normality (Shapiro-Wilk p >= 0.05); selected parametric t-test with Mann-Whitney companion."
        else:
            primary_test, stat_v, p_v, eff_name, eff_v = "mann_whitney_u", u_stat, u_p, "rank_biserial_r", r_rb
            sec_test, sec_p = "welch_t", t_p
            rationale = "At least one group violated normality, n < 6, or had zero variance; selected Mann-Whitney U with Welch t companion."
    else:
        kw_stat, kw_p = tuple(float(x) for x in sp_stats.kruskal(*arrays))
        f_stat, f_p = (0.0, 1.0) if zero_var else tuple(float(x) for x in sp_stats.f_oneway(*arrays))
        eps2 = max(0.0, (kw_stat - k + 1.0) / max(1.0, total_n - k))
        welch_f, welch_p = f_stat, f_p
        if not zero_var:
            ws = [len(a) / statistics.variance(a) for a in arrays]
            wsum = sum(ws)
            wmean = sum(w * statistics.mean(a) for w, a in zip(ws, arrays)) / wsum
            num = sum(w * (statistics.mean(a) - wmean) ** 2 for w, a in zip(ws, arrays)) / (k - 1)
            lam = sum(((1.0 - w / wsum) ** 2) / (len(a) - 1) for w, a in zip(ws, arrays))
            denom = 1.0 + 2.0 * (k - 2) * lam / (k * k - 1)
            df2 = (k * k - 1) / max(1e-12, 3.0 * lam)
            welch_f = num / denom
            welch_p = float(sp_stats.f.sf(welch_f, k - 1, df2))
        grand = statistics.mean([x for a in arrays for x in a])
        grp_means = [statistics.mean(a) for a in arrays]
        ss_b = sum(len(a) * (mu - grand) ** 2 for a, mu in zip(arrays, grp_means))
        ss_w = sum(sum((x - mu) ** 2 for x in a) for a, mu in zip(arrays, grp_means))
        ms_w = ss_w / max(1, total_n - k)
        omega2 = max(0.0, (ss_b - (k - 1) * ms_w) / max(1e-12, ss_b + ss_w + ms_w))

        if norm_ok and not zero_var:
            if homoscedastic:
                primary_test, stat_v, p_v, eff_name, eff_v = "one_way_anova", f_stat, f_p, "omega_squared", omega2
                rationale = "Groups passed normality and Brown-Forsythe homoscedasticity; selected One-Way ANOVA with Kruskal-Wallis companion."
            else:
                primary_test, stat_v, p_v, eff_name, eff_v = "welch_anova", welch_f, welch_p, "omega_squared", omega2
                rationale = "Groups passed normality but Brown-Forsythe rejected equal variance; selected Welch ANOVA with Kruskal-Wallis companion."
            sec_test, sec_p = "kruskal_wallis", kw_p
        else:
            primary_test, stat_v, p_v, eff_name, eff_v = "kruskal_wallis", kw_stat, kw_p, "epsilon_squared", eps2
            sec_test, sec_p = "welch_anova", welch_p
            rationale = "At least one group violated normality, n < 6, or had zero variance; selected Kruskal-Wallis with Welch ANOVA companion."

        raw_ps: List[float] = []
        for i in range(k):
            for j in range(i + 1, k):
                ga, gb = valid_groups[i], valid_groups[j]
                if primary_test == "kruskal_wallis":
                    _, pr, eff_p = _mwu_2(by_g[ga], by_g[gb])
                    method = "pairwise_mann_whitney_u"
                    eff_k = "rank_biserial_r"
                else:
                    _, pr, eff_p, _ = _welch_t_2(by_g[ga], by_g[gb])
                    method = "pairwise_welch_t"
                    eff_k = "hedges_g"
                raw_ps.append(pr)
                pairwise.append({
                    "pair": [ga, gb],
                    "method": method,
                    "mean_diff": summaries[ga]["mean"] - summaries[gb]["mean"],
                    "p_raw": pr,
                    eff_k: eff_p,
                })
        ph_holm = _holm_adjust(raw_ps)
        ph_fdr = _bh_fdr_adjust(raw_ps)
        for item, h_p, f_p_a in zip(pairwise, ph_holm, ph_fdr):
            item["p_holm"] = h_p
            item["p_fdr"] = f_p_a

    return {
        "group_col": gcol,
        "value_col": vcol,
        "groups": valid_groups,
        "excluded_singleton_groups": excluded_singletons,
        "n_total": total_n,
        "normality_passed": norm_ok,
        "brown_forsythe_p": bf_p,
        "homoscedastic": homoscedastic,
        "primary_test": primary_test,
        "statistic": stat_v,
        "p_value": p_v,
        "effect_name": eff_name,
        "effect_size": eff_v,
        "secondary_test": sec_test,
        "secondary_p": sec_p,
        "dual_track_concordant": (p_v < 0.05) == (sec_p < 0.05),
        "rationale": rationale,
        "group_summaries": summaries,
        "pairwise_posthoc": pairwise,
        "direction_pair": direction_pair,
        "direction_delta": direction_delta,
    }


def _run_ols(
    rows: Sequence[Dict[str, Any]],
    target: str,
    features: Sequence[str],
    categorical_features: Sequence[str] = (),
    fixed_cat_ref_levels: Optional[Dict[str, str]] = None,
) -> Optional[Dict[str, Any]]:
    """Multiple OLS with classic SE, leverage-guarded HC3 robust SE, standardized betas, VIF, and Cook's D."""
    if np is None or sp_stats is None or (not features and not categorical_features):
        return None
    cat_feats = [c for c in categorical_features if c != target]
    # Complete-case matrix across numeric and explicitly requested categorical predictors
    comp_rows = [
        r for r in rows
        if r["nums"].get(target) is not None
        and all(r["nums"].get(f) is not None for f in features)
        and all(str(r["cells"].get(cf, "")).strip() != "" for cf in cat_feats)
    ]
    if len(comp_rows) < len(features) + 3:
        return None
    valid_feats: List[str] = []
    dropped_const: List[str] = []
    feat_vectors: List[List[float]] = []
    for f in features:
        vals = [float(r["nums"][f]) for r in comp_rows]
        if len(set(vals)) <= 1:
            dropped_const.append(f)
        else:
            valid_feats.append(f)
            feat_vectors.append(vals)
    # Reference-coded dummies for explicitly requested categorical covariates (sorted levels; first = ref unless fixed)
    cat_ref_levels: Dict[str, str] = {}
    for cf in cat_feats:
        levels = sorted({str(r["cells"].get(cf, "")).strip() for r in comp_rows})
        if len(levels) < 2 or len(levels) > 12:
            dropped_const.append(cf)
            continue
        fixed_ref = (fixed_cat_ref_levels or {}).get(cf)
        ref_lvl = fixed_ref if fixed_ref in levels else levels[0]
        cat_ref_levels[cf] = ref_lvl
        for lvl in [lv for lv in levels if lv != ref_lvl]:
            vec = [1.0 if str(r["cells"].get(cf, "")).strip() == lvl else 0.0 for r in comp_rows]
            if len(set(vec)) > 1:
                valid_feats.append(f"{cf}[{lvl}]")
                feat_vectors.append(vec)
    if not valid_feats or len(comp_rows) < len(valid_feats) + 3:
        return None

    y = np.array([r["nums"][target] for r in comp_rows], dtype=float)
    X_raw = np.column_stack(feat_vectors)
    n, p = X_raw.shape
    # Solve in centered, standardized coordinates. Map the influence matrix back
    # to the physical units before computing coefficient standard errors.
    center, scale = X_raw.mean(axis=0), X_raw.std(axis=0)
    design = np.column_stack([np.ones(n), (X_raw - center) / scale])
    if np.linalg.matrix_rank(design) < p + 1:
        return None
    q, rmat = np.linalg.qr(design, mode="reduced")
    influence = np.linalg.solve(rmat, q.T)
    influence[1:] /= scale[:, None]
    influence[0] -= center @ influence[1:]
    beta = influence @ y
    yc = y - y.mean()
    fit_centered = q @ (q.T @ yc)
    resid = yc - fit_centered
    yhat = y.mean() + fit_centered
    df_e = n - p - 1
    rss, tss = float(resid @ resid), float(yc @ yc)
    if tss <= 0 or rss <= tss * (np.finfo(float).eps * max(n, p+1))**2:
        # There is no estimable residual uncertainty for an exact fit.
        return None
    r2 = 1.0 - rss / tss
    adj_r2 = 1.0 - (1.0 - r2) * (n - 1) / df_e
    rmse = math.sqrt(rss / n)
    mae = float(np.mean(np.abs(resid)))
    mse = rss / df_e
    f_stat = max(0.0, (tss - rss) / p) / mse
    f_p = float(sp_stats.f.sf(f_stat, p, df_e))
    se_classic = math.sqrt(mse) * np.linalg.norm(influence, axis=1)
    h_diag = np.sum(q**2, axis=1)
    if np.any(1 - h_diag <= 32 * np.finfo(float).eps):
        # A singleton dummy can make the leave-one-out design singular.
        return None
    deleted = resid / (1 - h_diag)
    se_hc3 = np.linalg.norm(influence * deleted, axis=1)
    cooks_d = (deleted ** 2 / ((p + 1) * mse)) * h_diag
    high_inf_rows = [comp_rows[i]["_raw_row_idx"] for i in range(n) if cooks_d[i] > 4.0 / n]

    # VIF & standardized betas
    y_sd = float(np.std(y, ddof=1))
    vifs: Dict[str, Optional[float]] = {}
    for j, f in enumerate(valid_feats):
        if len(valid_feats) == 1:
            vifs[f] = 1.0
        else:
            others = np.delete(X_raw, j, axis=1)
            Xo = np.column_stack([np.ones(n), others])
            bo, _, _, _ = np.linalg.lstsq(Xo, X_raw[:, j], rcond=None)
            yj = X_raw[:, j]
            rss_j = float(np.sum((yj - Xo @ bo) ** 2))
            tss_j = float(np.sum((yj - np.mean(yj)) ** 2))
            r2_j = 1.0 - rss_j / tss_j if tss_j > 0 else 0.0
            vifs[f] = 1.0 / max(1e-6, 1.0 - r2_j)

    terms: List[Dict[str, Any]] = []
    names = ["(intercept)"] + valid_feats
    max_hc3_inf_pct: Optional[float] = None
    max_hc3_inf_term: Optional[str] = None
    for j, nm in enumerate(names):
        tc = float(beta[j] / se_classic[j]) if se_classic[j] > 0 else 0.0
        pc = float(2.0 * sp_stats.t.sf(abs(tc), df_e))
        th = float(beta[j] / se_hc3[j]) if se_hc3[j] > 0 else 0.0
        ph = float(2.0 * sp_stats.t.sf(abs(th), df_e))
        std_b = None if j == 0 else (float(beta[j] * np.std(X_raw[:, j - 1], ddof=1) / y_sd) if y_sd > 0 else 0.0)
        hc3_inf = float(100.0 * (se_hc3[j] / se_classic[j] - 1.0)) if se_classic[j] > 0 else None
        if hc3_inf is not None and (max_hc3_inf_pct is None or hc3_inf > max_hc3_inf_pct):
            max_hc3_inf_pct = hc3_inf
            max_hc3_inf_term = nm
        terms.append({
            "term": nm,
            "estimate": float(beta[j]),
            "std_beta": std_b,
            "se_classic": float(se_classic[j]),
            "p_classic": pc,
            "se_hc3": float(se_hc3[j]),
            "p_hc3": ph,
            "hc3_inflation_pct": hc3_inf,
            "vif": None if j == 0 else vifs[nm],
        })

    max_cd_idx = int(np.argmax(cooks_d)) if n > 0 else 0
    max_cd_val = float(cooks_d[max_cd_idx]) if n > 0 else 0.0
    max_cd_row = int(comp_rows[max_cd_idx]["_raw_row_idx"]) if n > 0 else None

    return {
        "target": target,
        "features": valid_feats,
        "categorical_reference_levels": cat_ref_levels,
        "max_leverage": float(h_diag.max()),
        "dropped_constant_features": dropped_const,
        "n": n,
        "r2": r2,
        "adj_r2": adj_r2,
        "rmse": rmse,
        "mae": mae,
        "f_stat": f_stat,
        "p_value": f_p,
        "max_cooks_d": max_cd_val,
        "max_cooks_d_raw_row": max_cd_row,
        "high_influence_count": len(high_inf_rows),
        "high_influence_raw_rows": high_inf_rows[:15],
        "max_vif": max((v for v in vifs.values() if v is not None), default=1.0),
        "max_hc3_se_inflation_pct": max_hc3_inf_pct,
        "max_hc3_se_inflation_term": max_hc3_inf_term,
        "multicollinearity_warning": any((v or 0) > 10.0 for v in vifs.values()),
        "terms": terms,
        "fitted_preview": {
            "raw_row_idx": [int(r["_raw_row_idx"]) for r in comp_rows],
            "y": [float(v) for v in y],
            "yhat": [float(v) for v in yhat],
            "resid": [float(v) for v in resid],
        },
    }


def _select_focused_targets(disc: Dict[str, Any], clean_audit: Dict[str, Any], recs: Sequence[Dict[str, Any]], spec: Dict[str, Any]) -> Tuple[List[str], List[str]]:
    """Pick focused primary numeric target(s) & valid grouping columns (excluding IDs and singletons)."""
    num_cols: List[str] = list(clean_audit["numeric_columns"])
    cat_cols: List[str] = list(clean_audit["categorical_columns"])
    an_cfg = dict(spec.get("analysis") or {})
    task_low = (disc.get("task_text") or "").lower()

    # Valid categorical grouping columns: 2..12 groups with >= 2 groups having n >= 2
    valid_groups: List[str] = []
    for c in cat_cols:
        cnt = Counter(r["cells"].get(c, "").strip() for r in recs if r["cells"].get(c, "").strip())
        multi = [g for g, n in cnt.items() if n >= 2]
        if 2 <= len(multi) <= 12:
            valid_groups.append(c)
    # Also check low-cardinality integer columns if no categorical column exists (e.g., cultivar=1,2,3)
    if not valid_groups:
        outcomes = set(an_cfg.get("target_columns") or [])
        outcomes.update(reg.get("target") for reg in an_cfg.get("regressions") or [] if isinstance(reg, dict))
        for c in num_cols:
            if c in outcomes:
                continue
            cnt = Counter(r["cells"].get(c, "").strip() for r in recs if r["cells"].get(c, "").strip())
            multi = [g for g, n in cnt.items() if n >= 2]
            if 2 <= len(multi) <= 6 and all(re.fullmatch(r"-?\d+", g) for g in multi):
                valid_groups.append(c)

    # Rank valid grouping columns: task.md mention first, penalize *_code/*_key foreign keys
    grp_pos = {c: i for i, c in enumerate(valid_groups)}

    def _score_group(c: str) -> Tuple[int, int, int]:
        cl = c.lower()
        in_task = 1 if cl in task_low else 0
        non_key = 0 if re.search(r"(?:^|_)(?:code|key|id)$", cl) else 1
        return (in_task, non_key, -grp_pos[c])

    valid_groups.sort(key=_score_group, reverse=True)

    # Rank numeric columns by task mention + scientific outcome hint
    def _score_num(c: str) -> Tuple[int, int, int]:
        cl = c.lower()
        in_task = 1 if cl in task_low else 0
        hint = 1 if _OUTCOME_HINT_RE.search(cl) else 0
        # Prefer last column as classic regression/outcome target tie-breaker
        return (in_task, hint, num_cols.index(c))

    ordered_nums = sorted([c for c in num_cols if c not in valid_groups], key=_score_num, reverse=True)
    if an_cfg.get("target_columns"):
        ordered_nums = [c for c in an_cfg["target_columns"] if c in num_cols] + [c for c in ordered_nums if c not in an_cfg["target_columns"]]
    return ordered_nums, valid_groups


def _named_columns(text, columns):
    """Column references in reading order, respecting word boundaries."""
    matches = [(m.start(), c) for c in columns
               if (m := re.search(r"(?<!\w)" + re.escape(c) + r"(?!\w)", text, re.I))]
    return [c for _, c in sorted(matches)]


def _requested_models(task, numbers, groups):
    """Use simple formulas or an unambiguous named outcome. Complex designs stay explicit."""
    models = []
    text = task.replace("`", "")
    for clause in re.split(r"[.;\n]", text):
        if "~" in clause:
            for expr in re.split(r",|\band\b", clause, flags=re.I):
                left, sep, right = expr.partition("~")
                ys = _named_columns(left, numbers)
                xs = _named_columns(right, numbers + groups)
                if sep and ys and xs:
                    models.append({"target": ys[-1], "features": xs})
            continue
        m = re.search(r"\b(?:ols|predict(?:ing)?|regress(?:ion)?)\b|回归|预测", clause, re.I)
        if not m:
            continue
        tail = clause[m.end():]
        names = _named_columns(tail, numbers)
        if not names:
            continue
        y = names[0]
        inputs = re.split(r"\b(?:from|using|with|on)\b", tail, maxsplit=1, flags=re.I)
        xs = [c for c in _named_columns(inputs[1], numbers+groups) if c != y] if len(inputs)>1 else []
        if not xs:
            # The predictor list can follow the outcome in a separate adjustment sentence.
            controls = [part for part in re.split(r"[.;\n]", text)
                        if re.search(r"controlling for|adjusting for|控制变量", part, re.I)]
            if len(controls) == 1:
                xs = [c for c in _named_columns(controls[0], numbers) if c != y]
        models.append({"target": y, "features": xs or [c for c in numbers if c != y][:8]})
    return models


def _within_correlations(rows, target, features, group):
    """Use the identical complete cases for pooled and group-centered Pearson r."""
    by_group = defaultdict(list)
    for i, row in enumerate(rows):
        by_group[row["cells"][group].strip()].append(i)
    def values(col):
        v = np.array([row["nums"][col] for row in rows], dtype=float)
        centered = v.copy()
        for idx in by_group.values():
            centered[idx] -= v[idx].mean()
        return v, centered
    y, yc = values(target)
    results = []
    for f in features:
        x, xc = values(f)
        if np.ptp(x) == 0:
            continue
        within = float(np.corrcoef(xc, yc)[0, 1]) if np.ptp(xc) and np.ptp(yc) else None
        results.append({"x": f, "y": target, "group": group, "n": len(rows),
                        "pooled_r": float(np.corrcoef(x, y)[0, 1]), "within_r": within})
    return results


def _stage_analyze(clean_dir: Path, disc: Dict[str, Any], spec: Dict[str, Any], stage_dir: Path) -> Dict[str, Any]:
    """Stage 3: Dual-track assumption-gated stats, OLS + HC3, 3-way & row-level direction-flip sensitivity."""
    stage_dir.mkdir(parents=True, exist_ok=True)
    clean_audit = read_json(clean_dir / "cleaning_audit.json")
    recs: List[Dict[str, Any]] = read_json(clean_dir / "cleaned_records.json")
    denom_prov = read_json(clean_dir / "denominator_provenance.json")
    an_cfg = dict(spec.get("analysis") or {})

    # 3.1 Descriptives (strictly excluding ID columns!)
    descriptives: Dict[str, Any] = {}
    for col in clean_audit["numeric_columns"]:
        vals = sorted(r["nums"][col] for r in recs if r["nums"].get(col) is not None and math.isfinite(r["nums"][col]))
        dp = denom_prov.get(col) or {}
        if vals:
            descriptives[col] = {
                "n_raw": int(dp.get("n_raw", len(recs))),
                "n_valid": len(vals),
                "n_missing": int(dp.get("n_missing", 0)),
                "n_censored": int(dp.get("n_censored", 0)),
                "mean": statistics.mean(vals),
                "sd": statistics.stdev(vals) if len(vals) >= 2 else 0.0,
                "median": _quantile_linear(vals, 0.5),
                "iqr": _quantile_linear(vals, 0.75) - _quantile_linear(vals, 0.25),
                "min": vals[0],
                "max": vals[-1],
            }
        else:
            descriptives[col] = {
                "n_raw": int(dp.get("n_raw", len(recs))),
                "n_valid": 0, "n_missing": int(dp.get("n_missing", 0)), "n_censored": int(dp.get("n_censored", 0)),
                "mean": None, "sd": None, "median": None, "iqr": None, "min": None, "max": None,
            }

    ordered_nums, valid_groups = _select_focused_targets(disc, clean_audit, recs, spec)
    analysis_failures: List[str] = []
    if sp_stats is None:
        analysis_failures.append("scipy unavailable; inferential p-values and multiple OLS regression omitted.")

    # Detect exact 1:1 confounded categorical grouping pairs (requiring identical non-missing row sets!)
    def _is_exact_confounded(g1: str, g2: str, outcome_col: Optional[str] = None) -> Optional[Dict[str, str]]:
        m12: Dict[str, Set[str]] = defaultdict(set)
        m21: Dict[str, Set[str]] = defaultdict(set)
        rows1: Set[int] = set()
        rows2: Set[int] = set()
        for r in recs:
            if outcome_col is not None and r["nums"].get(outcome_col) is None:
                continue
            v1, v2 = str(r["cells"].get(g1, "")).strip(), str(r["cells"].get(g2, "")).strip()
            if v1:
                rows1.add(r["_raw_row_idx"])
            if v2:
                rows2.add(r["_raw_row_idx"])
            if v1 and v2:
                m12[v1].add(v2)
                m21[v2].add(v1)
        if rows1 and rows1 == rows2 and len(m12) >= 2 and all(len(s) == 1 for s in m12.values()) and all(len(s) == 1 for s in m21.values()):
            return {k: next(iter(v)) for k, v in sorted(m12.items())}
        return None

    confounded_group_pairs: List[Dict[str, Any]] = []
    for i in range(len(valid_groups)):
        for j in range(i + 1, len(valid_groups)):
            g1, g2 = valid_groups[i], valid_groups[j]
            mp = _is_exact_confounded(g1, g2)
            if mp is not None:
                confounded_group_pairs.append({"col_a": g1, "col_b": g2, "mapping": mp})

    # 3.2 Focused Group Comparisons (custom from spec first — accepting group_col/group and value_col/value!)
    req_gc: List[Tuple[str, str]] = []
    explicit_gc = list(an_cfg.get("group_comparisons") or [])
    for item in explicit_gc:
        if not isinstance(item, dict):
            analysis_failures.append(f"Invalid group_comparison entry: {item!r}")
            continue
        gc_c = item.get("group_col") or item.get("group") or item.get("by")
        vc_c = item.get("value_col") or item.get("value") or item.get("target") or item.get("y")
        if not gc_c or not vc_c:
            analysis_failures.append(f"Configured group_comparison missing group/value keys: {item!r}")
            continue
        if gc_c not in clean_audit["headers"] or vc_c not in clean_audit["numeric_columns"]:
            analysis_failures.append(f"Configured group_comparison ({vc_c} by {gc_c}) references missing or non-numeric column.")
        elif (gc_c, vc_c) not in req_gc:
            req_gc.append((gc_c, vc_c))
    if "group_comparisons" not in an_cfg and valid_groups and ordered_nums:
        # Primary outcome across up to 2 grouping vars (suppress g2 only if exact 1:1 confounded on identical valid rows!)
        prim_y = ordered_nums[0]
        for g in valid_groups[:2]:
            if g != valid_groups[0] and _is_exact_confounded(valid_groups[0], g, outcome_col=prim_y) is not None:
                continue
            if (g, prim_y) not in req_gc:
                req_gc.append((g, prim_y))
        for v in ordered_nums[1:4]:
            if (valid_groups[0], v) not in req_gc:
                req_gc.append((valid_groups[0], v))

    group_comparisons: List[Dict[str, Any]] = []
    for gc_c, vc_c in req_gc:
        res_gc = _run_group_comparison(recs, gc_c, vc_c)
        if res_gc:
            group_comparisons.append(res_gc)
        elif explicit_gc:
            analysis_failures.append(f"Configured group_comparison ({vc_c} by {gc_c}) could not be estimated (fewer than 2 groups with n >= 2).")

    # 3.3 Focused Correlations (explicit pairs ALWAYS preserved first; top-12 cap applies only to auto pairs!)
    def _calc_corr_pair(c1: str, c2: str) -> Optional[Dict[str, Any]]:
        pairs = [(r["nums"][c1], r["nums"][c2]) for r in recs if r["nums"].get(c1) is not None and r["nums"].get(c2) is not None]
        if len(pairs) < 4:
            return None
        xs, ys = [p[0] for p in pairs], [p[1] for p in pairs]
        if len(set(xs)) <= 1 or len(set(ys)) <= 1:
            return None
        if sp_stats is not None:
            pr, pp = tuple(float(v) for v in sp_stats.pearsonr(xs, ys))
            sr, sp_p = tuple(float(v) for v in sp_stats.spearmanr(xs, ys))
        else:
            pr = _pearson_stdlib(xs, ys)
            sr = _pearson_stdlib(_avg_ranks(xs), _avg_ranks(ys))
            pp, sp_p = None, None
        return {"x": c1, "y": c2, "n": len(pairs), "pearson_r": pr, "pearson_p": pp, "spearman_rho": sr, "spearman_p": sp_p}

    explicit_corrs_cfg = list(an_cfg.get("correlations") or [])
    explicit_corr_items: List[Dict[str, Any]] = []
    seen_corr_pairs: Set[Tuple[str, str]] = set()
    num_set_all = set(clean_audit["numeric_columns"])
    for item in explicit_corrs_cfg:
        if isinstance(item, (list, tuple)) and len(item) == 2:
            c1, c2 = str(item[0]), str(item[1])
        elif isinstance(item, dict) and item.get("x") and item.get("y"):
            c1, c2 = str(item["x"]), str(item["y"])
        else:
            analysis_failures.append(f"Invalid correlation entry: {item!r}")
            continue
        if c1 not in num_set_all or c2 not in num_set_all or c1 == c2:
            analysis_failures.append(f"Configured correlation ({c1}, {c2}) references missing, identical, or non-numeric column.")
            continue
        pair_key = (min(c1, c2), max(c1, c2))
        if pair_key in seen_corr_pairs:
            continue
        seen_corr_pairs.add(pair_key)
        res_c = _calc_corr_pair(c1, c2)
        if res_c is None:
            analysis_failures.append(f"Configured correlation ({c1}, {c2}) could not be estimated (fewer than 4 valid pairs or zero variance).")
        else:
            explicit_corr_items.append(res_c)

    corr_cols = ordered_nums[:6]
    auto_corr_items: List[Dict[str, Any]] = []
    for i in range(len(corr_cols)):
        for j in range(i + 1, len(corr_cols)):
            c1, c2 = corr_cols[i], corr_cols[j]
            pair_key = (min(c1, c2), max(c1, c2))
            if pair_key in seen_corr_pairs:
                continue
            seen_corr_pairs.add(pair_key)
            res_c = _calc_corr_pair(c1, c2)
            if res_c is not None:
                auto_corr_items.append(res_c)
    auto_corr_items.sort(key=lambda c: abs(c["spearman_rho"]), reverse=True)
    # Correct across all tested pairs before selecting the strongest effects for display.
    correlations: List[Dict[str, Any]] = explicit_corr_items + auto_corr_items
    if correlations:
        raw_sp_ps = [c["spearman_p"] for c in correlations]
        if all(p is not None for p in raw_sp_ps):
            clean_ps = [float(p) for p in raw_sp_ps]
            for item, hp, fp in zip(correlations, _holm_adjust(clean_ps), _bh_fdr_adjust(clean_ps)):
                item["spearman_p_holm"] = hp
                item["spearman_p_fdr"] = fp
        else:
            for item in correlations:
                item["spearman_p_holm"] = None
                item["spearman_p_fdr"] = None
        correlations = correlations[: max(12, len(explicit_corr_items))]

    # 3.4 Focused OLS Regression (strictly respect explicit spec; never silently substitute invalid targets!)
    regressions: List[Dict[str, Any]] = []
    num_set = set(clean_audit["numeric_columns"])
    cat_set = set(clean_audit["categorical_columns"])
    explicit_regs = list(an_cfg.get("regressions") or [])
    task = disc.get("task_text") or ""
    named_groups = _named_columns(task, valid_groups)
    requested = _requested_models(task, ordered_nums, valid_groups)
    needs_pair = bool(re.search(r"before and after (?:adjust|control)|unadjusted and adjusted|调整前后|校正前后", task, re.I))
    within = []
    models = explicit_regs or requested
    if not models and len(ordered_nums) >= 2:
        models = [{"target": ordered_nums[0], "features": ordered_nums[1:9]}]
    for rspec in models:
        tgt = rspec.get("target")
        feats = [f for f in (rspec.get("features") or []) if f != tgt]
        unknown = [f for f in feats if f not in num_set | cat_set]
        if tgt not in num_set or unknown or not feats:
            analysis_failures.append(f"Invalid OLS target or features: {tgt!r} ~ {feats!r}. Unknown: {unknown}.")
            continue
        adjust = rspec.get("adjust_for")
        if needs_pair and not explicit_regs and len(named_groups) == 1:
            feats = [f for f in feats if f != named_groups[0]]
        exploratory = False
        if not explicit_regs and requested and len(named_groups) == 1 and named_groups[0] not in feats:
            # A grouping variable mentioned alongside a pooled analysis warrants
            # a sensitivity check. It never replaces the user's primary model.
            adjust = named_groups[0]
            exploratory = not needs_pair
        if adjust and (adjust in feats or adjust == tgt or adjust not in num_set | cat_set):
            analysis_failures.append(f"Invalid adjustment factor {adjust!r} for {tgt!r}.")
            continue
        num_feats = [f for f in feats if f in num_set]
        cat_feats = [f for f in feats if f in cat_set]
        cohort = [r for r in recs if not adjust or str(r["cells"].get(adjust, "")).strip()]
        if exploratory and len(cohort) != len(recs):
            # Preserve the original cohort if optional adjustment would drop observations.
            adjust, cohort = None, recs
        primary = _run_ols(cohort, tgt, num_feats, categorical_features=cat_feats)
        if primary is None:
            if explicit_regs or requested:
                analysis_failures.append(f"Cannot estimate OLS {tgt} ~ {feats}: check sample size, rank, exact fit, unit leverage and dependencies.")
            continue
        regressions.append(primary)
        if adjust:
            adjusted = _run_ols(cohort, tgt, num_feats, categorical_features=cat_feats + [adjust])
            if adjusted and adjust in adjusted["categorical_reference_levels"]:
                adjusted["adjusted_for"] = adjust
                adjusted["exploratory"] = exploratory
                regressions.append(adjusted)
            elif not exploratory:
                analysis_failures.append(f"Cannot estimate adjustment for {adjust} on {tgt}. Check factor levels and design rank.")
    # Recognize a manually specified pair as well. Compare only identical cohorts.
    for adjusted in regressions:
        for group in adjusted["categorical_reference_levels"]:
            terms = {f for f in adjusted["features"] if not f.startswith(group+"[")}
            base = next((m for m in regressions if m["target"] == adjusted["target"]
                         and set(m["features"]) == terms
                         and m["fitted_preview"]["raw_row_idx"] == adjusted["fitted_preview"]["raw_row_idx"]), None)
            if base:
                ids = set(base["fitted_preview"]["raw_row_idx"])
                within.extend(_within_correlations([r for r in recs if r["_raw_row_idx"] in ids],
                              base["target"], [f for f in base["features"] if f in num_set], group))
    if needs_pair and models and not within:
        analysis_failures.append("Requested before/after adjustment is missing. Supply a regression with adjust_for on a common cohort.")

    # Assign collision-free ledger keys and run exploratory high-influence refit on the EXACT primary cohort minus drop_r
    seen_reg_targets: Counter = Counter()
    for reg in regressions:
        seen_reg_targets[reg["target"]] += 1
        cnt = seen_reg_targets[reg["target"]]
        reg["model_key"] = f"ols::{reg['target']}" if cnt == 1 else f"ols::{reg['target']}__m{cnt}"
        if reg["max_cooks_d"] > 0.5 and reg.get("max_cooks_d_raw_row") is not None:
            drop_r = reg["max_cooks_d_raw_row"]
            cohort_ids = set(reg["fitted_preview"]["raw_row_idx"])
            cohort_ids.discard(drop_r)
            num_f = [f for f in reg["features"] if f in num_set]
            cat_f = list((reg.get("categorical_reference_levels") or {}).keys())
            refit = _run_ols(
                [r for r in recs if r["_raw_row_idx"] in cohort_ids],
                reg["target"],
                num_f,
                categorical_features=cat_f,
                fixed_cat_ref_levels=reg.get("categorical_reference_levels"),
            )
            if refit:
                reg["high_influence_refit"] = {
                    "dropped_raw_row": drop_r,
                    "dropped_cooks_d": reg["max_cooks_d"],
                    "n": refit["n"],
                    "r2": refit["r2"],
                    "terms": [{"term": t["term"], "estimate": t["estimate"], "p_hc3": t["p_hc3"]} for t in refit["terms"]],
                    "note": "Exploratory refit on exact primary complete-case cohort minus single highest Cook's D point; primary full-sample model retained.",
                }

    # 3.5 Multi-Axis Sensitivity + Full O(1) Single-Row Direction-Flip Attribution
    sensitivity: List[Dict[str, Any]] = []
    dup_extra_idxs: Set[int] = set()
    for dg in clean_audit.get("duplicate_groups") or []:
        if dg.get("kind") == "pk_conflict":
            continue
        idxs = dg.get("raw_row_indices") or []
        if len(idxs) > 1:
            dup_extra_idxs.update(idxs[1:])

    def _scenario_summary(gc_sub: Optional[Dict[str, Any]], pair: List[str], base_delta: float, base_sig: Optional[bool], sub_recs: Sequence[Dict[str, Any]], vcol: str) -> Dict[str, Any]:
        ov_vals = [float(r["nums"][vcol]) for r in sub_recs if r["nums"].get(vcol) is not None and math.isfinite(r["nums"][vcol])]
        ov_n = len(ov_vals)
        ov_mean = statistics.mean(ov_vals) if ov_vals else None
        if gc_sub is None:
            return {"comparable": False, "n": 0, "overall_n": ov_n, "overall_mean": ov_mean, "method": None, "statistic": None, "p_value": None, "effect_delta": None, "pair": pair, "group_summaries": {}, "direction_flipped": False, "sig_stable": False}
        gs_compact = {g: {"n": int(v["n"]), "mean": float(v["mean"])} for g, v in (gc_sub.get("group_summaries") or {}).items()}
        sa, sb = gc_sub["group_summaries"].get(pair[0]), gc_sub["group_summaries"].get(pair[1])
        if not sa or not sb:
            return {"comparable": False, "n": gc_sub["n_total"], "overall_n": ov_n, "overall_mean": ov_mean, "method": gc_sub["primary_test"], "statistic": gc_sub["statistic"], "p_value": gc_sub["p_value"], "effect_delta": None, "pair": pair, "group_summaries": gs_compact, "direction_flipped": False, "sig_stable": False}
        delta = sb["mean"] - sa["mean"]
        flipped = (base_delta != 0 and delta != 0 and (base_delta > 0) != (delta > 0))
        sub_sig = None if gc_sub["p_value"] is None else (gc_sub["p_value"] < 0.05)
        sig_ok = (sub_sig == base_sig) if (sub_sig is not None and base_sig is not None) else True
        return {
            "comparable": True,
            "n": gc_sub["n_total"],
            "overall_n": ov_n,
            "overall_mean": ov_mean,
            "method": gc_sub["primary_test"],
            "statistic": gc_sub["statistic"],
            "p_value": gc_sub["p_value"],
            "effect_delta": delta,
            "pair": pair,
            "group_summaries": gs_compact,
            "direction_flipped": flipped,
            "sig_stable": sig_ok and (not flipped),
        }

    for gc in group_comparisons[:4]:
        gcol, vcol = gc["group_col"], gc["value_col"]
        base_sig = None if gc["p_value"] is None else (gc["p_value"] < 0.05)
        base_delta = gc["direction_delta"]
        pair = list(gc["direction_pair"])
        out_rows = sorted((clean_audit.get("outlier_summary") or {}).get(vcol, {}).get("raw_row_indices") or [])
        out_set = set(out_rows)

        # Axis 1: Without all IQR-flagged outliers + exact O(1) leave-one-out direction-flip check over ALL flagged outliers
        no_out_recs = [r for r in recs if r["_raw_row_idx"] not in out_set] if out_set else recs
        gc_no_out = _run_group_comparison(no_out_recs, gcol, vcol) if out_set else gc
        no_out_det = _scenario_summary(gc_no_out, pair, base_delta, base_sig, no_out_recs, vcol)
        dir_flip = bool(no_out_det["direction_flipped"])
        single_row_drivers: List[int] = []
        if base_delta != 0 and out_rows and len(pair) == 2:
            pts_by_row: Dict[int, Tuple[str, float]] = {}
            sum_a = sum_b = 0.0
            cnt_a = cnt_b = 0
            for r in recs:
                gv = str(r["cells"].get(gcol, "")).strip()
                yv = r["nums"].get(vcol)
                if yv is not None and gv in (pair[0], pair[1]):
                    fv = float(yv)
                    pts_by_row[r["_raw_row_idx"]] = (gv, fv)
                    if gv == pair[0]:
                        sum_a += fv
                        cnt_a += 1
                    else:
                        sum_b += fv
                        cnt_b += 1
            for cand_idx in out_rows:
                item_r = pts_by_row.get(cand_idx)
                if item_r is None:
                    continue
                gv, fv = item_r
                na, sa = (cnt_a - 1, sum_a - fv) if gv == pair[0] else (cnt_a, sum_a)
                nb, sb = (cnt_b - 1, sum_b - fv) if gv == pair[1] else (cnt_b, sum_b)
                if na >= 1 and nb >= 1:
                    d1 = (sb / nb) - (sa / na)
                    if d1 != 0 and (d1 > 0) != (base_delta > 0):
                        single_row_drivers.append(cand_idx)

        # Axis 2: Deduplicated sensitivity (count only duplicate rows valid for this analysis!)
        active_dup_idxs = {r["_raw_row_idx"] for r in recs if r["_raw_row_idx"] in dup_extra_idxs and r["nums"].get(vcol) is not None and str(r["cells"].get(gcol, "")).strip()}
        dedup_recs = [r for r in recs if r["_raw_row_idx"] not in dup_extra_idxs] if dup_extra_idxs else recs
        gc_dedup = _run_group_comparison(dedup_recs, gcol, vcol) if active_dup_idxs else gc
        dedup_det = _scenario_summary(gc_dedup, pair, base_delta, base_sig, dedup_recs, vcol)

        # Axis 3: <LOD/2 sensitivity (using unit-converted bound, never mutating cleaned data!)
        col_censors = [c for c in (clean_audit.get("censor_records") or []) if c["column"] == vcol and c["status"] == "below_lod" and c.get("bound") is not None]
        lod_det: Optional[Dict[str, Any]] = None
        if col_censors:
            lod_map = {c["raw_row_idx"]: c["bound"] * 0.5 for c in col_censors}
            lod_recs = []
            for r in recs:
                if r["_raw_row_idx"] in lod_map:
                    rc = dict(r)
                    rc["nums"] = dict(r["nums"])
                    rc["nums"][vcol] = lod_map[r["_raw_row_idx"]]
                    lod_recs.append(rc)
                else:
                    lod_recs.append(r)
            gc_lod = _run_group_comparison(lod_recs, gcol, vcol)
            lod_det = _scenario_summary(gc_lod, pair, base_delta, base_sig, lod_recs, vcol)

        no_out_stable = bool(no_out_det["sig_stable"]) and (not single_row_drivers)
        dedup_stable = bool(dedup_det["sig_stable"])
        lod_stable = None if lod_det is None else bool(lod_det["sig_stable"])
        any_flip = dir_flip or bool(single_row_drivers)
        verdict = (
            "not_tested" if gc["primary_test"] in ("constant_no_variance", "descriptive_only_no_scipy")
            else ("direction_reversed" if any_flip else ("robust" if (no_out_stable and dedup_stable and (lod_stable is not False)) else "sensitive"))
        )
        sensitivity.append({
            "analysis": f"{vcol} by {gcol}",
            "comparison_pair": pair,
            "primary_method": gc["primary_test"],
            "primary_n": gc["n_total"],
            "primary_p": gc["p_value"],
            "outlier_rows_flagged": len(out_rows),
            "flagged_outlier_raw_rows": out_rows[:25],
            "no_outlier_p": no_out_det["p_value"],
            "no_outlier_method": no_out_det["method"],
            "no_outlier_stable": no_out_stable,
            "direction_flipped_without_outliers": dir_flip,
            "single_row_direction_flip": bool(single_row_drivers),
            "effect_delta_cleaned": base_delta,
            "effect_delta_no_outliers": no_out_det["effect_delta"],
            "driving_outlier_raw_rows": single_row_drivers,
            "collective_flip_only": bool(dir_flip and not single_row_drivers),
            "no_outlier_detail": no_out_det,
            "dedup_rows_removed": len(active_dup_idxs),
            "dedup_stable": dedup_stable,
            "dedup_detail": dedup_det,
            "lod_half_sensitivity_count": len(col_censors),
            "lod_half_stable": lod_stable,
            "lod_half_detail": lod_det,
            "verdict": verdict,
        })

    # Build canonical order-independent (group, metric) metrics_ledger.json
    ledger: Dict[str, Any] = {
        "clean::raw_rows": clean_audit["raw_rows"],
        "clean::cleaned_rows": clean_audit["cleaned_rows"],
        "clean::dropped_rows": clean_audit["dropped_rows"],
        "clean::retention_pct": clean_audit["retention_pct"],
    }
    for col, d in sorted(descriptives.items()):
        ledger[f"desc::{col}::n_valid"] = d["n_valid"]
        ledger[f"desc::{col}::mean"] = d["mean"]
        ledger[f"desc::{col}::sd"] = d["sd"]
        ledger[f"desc::{col}::median"] = d["median"]
        ledger[f"desc::{col}::iqr"] = d["iqr"]
        ledger[f"desc::{col}::min"] = d["min"]
        ledger[f"desc::{col}::max"] = d["max"]
    for gc in group_comparisons:
        k = f"group::{gc['group_col']}::{gc['value_col']}"
        ledger[f"{k}::test"] = gc["primary_test"]
        ledger[f"{k}::statistic"] = gc["statistic"]
        ledger[f"{k}::p_value"] = gc["p_value"]
        ledger[f"{k}::effect_size"] = gc["effect_size"]
        ledger[f"{k}::secondary_p"] = gc["secondary_p"]
        for gn, gs in sorted((gc.get("group_summaries") or {}).items()):
            ledger[f"{k}::group::{gn}::n"] = gs["n"]
            ledger[f"{k}::group::{gn}::mean"] = gs["mean"]
    for s_item in sensitivity:
        parts = s_item["analysis"].split(" by ", 1)
        if len(parts) == 2:
            v_nm, g_nm = parts
            sk = f"sens::{g_nm}::{v_nm}"
            ledger[f"{sk}::delta_cleaned"] = s_item["effect_delta_cleaned"]
            ledger[f"{sk}::delta_no_outlier"] = s_item["effect_delta_no_outliers"]
            for gn, gs in sorted(((s_item.get("no_outlier_detail") or {}).get("group_summaries") or {}).items()):
                ledger[f"{sk}::no_outlier::{gn}::n"] = gs["n"]
                ledger[f"{sk}::no_outlier::{gn}::mean"] = gs["mean"]
    for c in correlations:
        k = f"corr::{c['x']}::{c['y']}"
        ledger[f"{k}::n"] = c["n"]
        ledger[f"{k}::pearson_r"] = c["pearson_r"]
        ledger[f"{k}::spearman_rho"] = c["spearman_rho"]
        ledger[f"{k}::spearman_p"] = c["spearman_p"]
    for reg in regressions:
        k = reg.get("model_key") or f"ols::{reg['target']}"
        ledger[f"{k}::n"] = reg["n"]
        ledger[f"{k}::r2"] = reg["r2"]
        ledger[f"{k}::adj_r2"] = reg["adj_r2"]
        ledger[f"{k}::rmse"] = reg["rmse"]
        for term in reg["terms"]:
            for metric in ("estimate", "se_classic", "p_classic", "se_hc3", "p_hc3"):
                ledger[f"{k}::term::{term['term']}::{metric}"] = term[metric]
        ledger[f"{k}::f_stat"] = reg["f_stat"]
        ledger[f"{k}::p_value"] = reg["p_value"]
        if reg.get("max_hc3_se_inflation_pct") is not None:
            ledger[f"{k}::max_hc3_se_inflation_pct"] = reg["max_hc3_se_inflation_pct"]

    stats_out = {
        "backend": "scipy" if sp_stats is not None else "stdlib",
        "primary_targets": ordered_nums[:4],
        "grouping_columns": valid_groups,
        "confounded_group_pairs": confounded_group_pairs,
        "analysis_failures": analysis_failures,
        "within_groups": within,
        "descriptives": descriptives,
        "group_comparisons": group_comparisons,
        "correlations": correlations,
        "regressions": regressions,
        "sensitivity": sensitivity,
    }
    # Optional mapping from question IDs to required, nonempty analysis results.
    questions = an_cfg.get("questions") or {}
    for qid, pointers in questions.items():
        try:
            require(isinstance(pointers, list) and pointers, "expected a list of evidence pointers")
            for ptr in pointers:
                require(isinstance(ptr, str) and ptr.startswith("/"), "expected an absolute JSON pointer")
                value = resolve_pointer(stats_out, ptr)
                require(value is not None and value != [] and value != {}, f"no evidence at {ptr}")
        except (ValueError, KeyError, IndexError, TypeError) as exc:
            analysis_failures.append(f"Question {qid}: {exc}")
    stats_out["questions"] = questions
    write_json(stage_dir / "stats_results.json", stats_out)
    write_json(stage_dir / "metrics_ledger.json", ledger)
    return stats_out


def _slug(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", s.lower()).strip("_")[:48] or "var"


def _write_fallback_svg(path: Path, title: str, subtitle: str, bars: List[Tuple[str, float]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    w, h = 640, 360
    max_v = max((abs(v) for _, v in bars), default=1.0) or 1.0
    lines = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{w}" height="{h}" viewBox="0 0 {w} {h}">',
        '<rect width="100%" height="100%" fill="#ffffff"/>',
        f'<text x="24" y="34" font-family="sans-serif" font-size="16" font-weight="bold" fill="#1f2937">{title}</text>',
        f'<text x="24" y="56" font-family="sans-serif" font-size="12" fill="#4b5563">{subtitle}</text>',
    ]
    bw = max(30, int(520 / max(1, len(bars))) - 16)
    for i, (lbl, val) in enumerate(bars[:10]):
        bh = int(200 * abs(val) / max_v)
        x = 56 + i * (bw + 16)
        y = 280 - bh
        lines.append(f'<rect x="{x}" y="{y}" width="{bw}" height="{bh}" fill="#2563eb" rx="3"/>')
        lines.append(f'<text x="{x + bw/2:.1f}" y="302" text-anchor="middle" font-family="sans-serif" font-size="11" fill="#111827">{lbl[:12]}</text>')
        lines.append(f'<text x="{x + bw/2:.1f}" y="{max(74, y - 6)}" text-anchor="middle" font-family="sans-serif" font-size="10" fill="#1f2937">{format_significant(val, 3)}</text>')
    lines.append("</svg>\n")
    path.write_text("\n".join(lines), encoding="utf-8")


def _stage_visualize(clean_dir: Path, analyze_dir: Path, spec: Dict[str, Any], stage_dir: Path) -> Dict[str, Any]:
    """Stage 4: Same-source PNG + SVG figures bound directly to Stage 2 cleaned_records & Stage 3 stats."""
    fig_dir = stage_dir / "figures"
    fig_dir.mkdir(parents=True, exist_ok=True)
    recs: List[Dict[str, Any]] = read_json(clean_dir / "cleaned_records.json")
    stats_out = read_json(analyze_dir / "stats_results.json")
    clean_audit = read_json(clean_dir / "cleaning_audit.json")
    vis_cfg = dict(spec.get("visual") or {})

    plt = None
    if not vis_cfg.get("disable_matplotlib", False):
        try:
            os.environ.setdefault("MPLCONFIGDIR", tempfile.gettempdir())
            import matplotlib  # type: ignore

            matplotlib.use("Agg")
            import matplotlib.pyplot as _plt  # type: ignore
            from matplotlib import font_manager  # type: ignore

            plt = _plt
            avail_fonts = {f.name for f in font_manager.fontManager.ttflist}
            for cjk in ("Noto Sans CJK SC", "Microsoft YaHei", "SimHei", "WenQuanYi Zen Hei", "PingFang SC"):
                if cjk in avail_fonts:
                    plt.rcParams["font.sans-serif"] = [cjk, "DejaVu Sans"]
                    break
            plt.rcParams.update({
                "font.size": 10,
                "axes.spines.top": False,
                "axes.spines.right": False,
                "axes.unicode_minus": False,
                "savefig.dpi": 300,
                "svg.hashsalt": "scientific-multistep-analysis",
                "svg.fonttype": "none",
            })
        except Exception:
            plt = None

    figures: List[Dict[str, Any]] = []
    palette = ["#0072B2", "#E69F00", "#009E73", "#D55E00", "#CC79A7", "#56B4E9"]
    custom_titles: Dict[str, str] = dict(vis_cfg.get("titles") or {})
    title_prefix = str(vis_cfg.get("title_prefix") or "").strip()

    def _fig_title(fid: str, default: str) -> str:
        base = custom_titles.get(fid) or default
        return f"{title_prefix}: {base}" if title_prefix and fid not in custom_titles else base

    # Figure 1: Primary group box + jitter
    if stats_out.get("group_comparisons"):
        gc = stats_out["group_comparisons"][0]
        gcol, vcol = gc["group_col"], gc["value_col"]
        groups = gc["groups"]
        pts_by_g = [
            [{"raw_row_idx": r["_raw_row_idx"], "group": g, "value": r["nums"][vcol]} for r in recs if r["cells"].get(gcol, "").strip() == g and r["nums"].get(vcol) is not None]
            for g in groups
        ]
        data_by_g = [[p["value"] for p in gp] for gp in pts_by_g]
        fid = f"fig_group_{_slug(vcol)}_by_{_slug(gcol)}"
        svg_rel, png_rel, data_rel = f"figures/{fid}.svg", f"figures/{fid}.png", f"figures/{fid}.data.json"
        p_label = "N/A" if gc["p_value"] is None else format_significant(gc["p_value"], 3)
        ftitle = _fig_title(fid, f"{vcol} by {gcol} ({gc['primary_test']}, p={p_label})")
        fig_type = "group_box_jitter" if plt is not None else "fallback_summary_bar"
        write_json(stage_dir / data_rel, {
            "id": fid,
            "type": fig_type,
            "title": ftitle,
            "group_col": gcol,
            "value_col": vcol,
            "n_plotted": sum(len(d) for d in data_by_g),
            "groups": groups,
            "group_summaries": gc["group_summaries"],
            "points": [p for gp in pts_by_g for p in gp],
        })
        if plt is not None:
            fig, ax = plt.subplots(figsize=(6.8, 4.4))
            bp = ax.boxplot(data_by_g, patch_artist=True, showfliers=False)
            ax.set_xticks(range(1, len(groups) + 1))
            ax.set_xticklabels([f"{g}\n(n={len(d)})" for g, d in zip(groups, data_by_g)])
            for idx, box in enumerate(bp["boxes"]):
                box.set_facecolor(palette[idx % len(palette)])
                box.set_alpha(0.35)
            for idx, d in enumerate(data_by_g, 1):
                if d:
                    jitter = [idx + (((k * 37) % 19) - 9) * 0.015 for k in range(len(d))]
                    ax.scatter(jitter, d, s=14, alpha=0.65, color=palette[(idx - 1) % len(palette)], edgecolors="none")
                    ax.scatter([idx], [statistics.mean(d)], marker="D", s=38, color="#111827", zorder=5)
            ax.set_ylabel(vcol)
            ax.set_title(ftitle)
            fig.tight_layout()
            fig.savefig(stage_dir / svg_rel, metadata={"Creator": "scientific-multistep-analysis", "Date": None})
            fig.savefig(stage_dir / png_rel, metadata={"Software": "scientific-multistep-analysis"})
            plt.close(fig)
        else:
            _write_fallback_svg(stage_dir / svg_rel, ftitle, f"p={p_label}", [(g, statistics.mean(d)) for g, d in zip(groups, data_by_g) if d])
            png_rel = None
        figures.append({
            "id": fid, "type": fig_type, "svg_path": svg_rel, "png_path": png_rel, "data_path": data_rel,
            "n_plotted": sum(len(d) for d in data_by_g),
            "source_columns": [gcol, vcol],
            "summary": "IQR box (Q25-Q75), 1.5xIQR whiskers, median bar, mean diamond, individual points." if plt is not None else "Stdlib fallback group-mean bar chart.",
        })

    # Figure 2: Top correlation scatter + OLS trendline
    if stats_out.get("correlations"):
        focus = max(stats_out["within_groups"], key=lambda w: abs(w["pooled_r"]), default=None)
        top_c = stats_out["correlations"][0]
        if focus and not (spec.get("analysis") or {}).get("correlations"):
            top_c = next((c for c in stats_out["correlations"]
                          if {c["x"], c["y"]} == {focus["x"], focus["y"]}), top_c)
        c1, c2 = top_c["x"], top_c["y"]
        group = None
        if focus and {c1, c2} == {focus["x"], focus["y"]}:
            c1, c2, group = focus["x"], focus["y"], focus["group"]
        pts_rec = [
            {"raw_row_idx": r["_raw_row_idx"], "x": r["nums"][c1], "y": r["nums"][c2],
             **({"group": r["cells"][group].strip()} if group else {})}
            for r in recs if r["nums"].get(c1) is not None and r["nums"].get(c2) is not None
        ]
        fid = f"fig_scatter_{_slug(c1)}_vs_{_slug(c2)}"
        svg_rel, png_rel, data_rel = f"figures/{fid}.svg", f"figures/{fid}.png", f"figures/{fid}.data.json"
        ftitle = _fig_title(fid, f"{c2} vs {c1} (n={len(pts_rec)}, Spearman rho={format_significant(top_c['spearman_rho'], 3)})")
        fig_type2 = "scatter_ols_trend" if (plt is not None and np is not None and len(pts_rec) >= 3) else "fallback_summary_bar"
        write_json(stage_dir / data_rel, {
            "id": fid,
            "type": fig_type2,
            "title": ftitle,
            "group_col": group,
            "x_col": c1,
            "y_col": c2,
            "n_plotted": len(pts_rec),
            "pearson_r": top_c["pearson_r"],
            "spearman_rho": top_c["spearman_rho"],
            "points": pts_rec,
        })
        if fig_type2 == "scatter_ols_trend":
            xs = np.array([p["x"] for p in pts_rec])
            ys = np.array([p["y"] for p in pts_rec])
            fig, ax = plt.subplots(figsize=(6.4, 4.4))
            if group:
                labels = np.array([pt["group"] for pt in pts_rec])
                for i, label in enumerate(sorted(set(labels))):
                    idx = labels == label
                    ax.scatter(xs[idx], ys[idx], s=16, alpha=0.7, color=palette[i % len(palette)],
                               label=label or "(missing)", edgecolors="none")
                ax.legend(title=group, fontsize=8, ncol=2)
            else:
                ax.scatter(xs, ys, s=16, alpha=0.65, color="#0072B2", edgecolors="none")
            slope, intercept = np.polyfit(xs, ys, 1)
            xl = np.linspace(float(np.min(xs)), float(np.max(xs)), 80)
            ax.plot(xl, slope * xl + intercept, color="#D55E00", linewidth=2.0)
            ax.set_xlabel(c1)
            ax.set_ylabel(c2)
            ax.set_title(ftitle)
            fig.tight_layout()
            fig.savefig(stage_dir / svg_rel, metadata={"Creator": "scientific-multistep-analysis", "Date": None})
            fig.savefig(stage_dir / png_rel, metadata={"Software": "scientific-multistep-analysis"})
            plt.close(fig)
        else:
            _write_fallback_svg(stage_dir / svg_rel, ftitle, f"n={len(pts_rec)}, rho={format_significant(top_c['spearman_rho'], 3)}", [(c1, top_c["spearman_rho"])])
            png_rel = None
        figures.append({
            "id": fid, "type": fig_type2, "svg_path": svg_rel, "png_path": png_rel, "data_path": data_rel,
            "n_plotted": len(pts_rec), "source_columns": [c1, c2] + ([group] if group else []), "summary": "Individual observations and pooled OLS trend." if fig_type2 == "scatter_ols_trend" else "Stdlib fallback correlation summary bar.",
        })

    # Figure 3: OLS observed vs fitted & residuals diagnostic
    if stats_out.get("regressions") and plt is not None and np is not None:
        reg = stats_out["regressions"][0]
        fp = reg["fitted_preview"]
        fid = f"fig_ols_diagnostic_{_slug(reg['target'])}"
        svg_rel, png_rel, data_rel = f"figures/{fid}.svg", f"figures/{fid}.png", f"figures/{fid}.data.json"
        ftitle = _fig_title(fid, f"Calibration (R2={reg['r2']:.3f}, n={reg['n']})")
        row_ids = fp.get("raw_row_idx") or list(range(1, len(fp["y"]) + 1))
        write_json(stage_dir / data_rel, {
            "id": fid,
            "type": "ols_diagnostic",
            "title": ftitle,
            "target": reg["target"],
            "features": list(reg["features"]),
            "n_plotted": int(reg["n"]),
            "r2": reg["r2"],
            "rmse": reg["rmse"],
            "points": [{"raw_row_idx": ri, "y": yv, "yhat": yh, "resid": rv} for ri, yv, yh, rv in zip(row_ids, fp["y"], fp["yhat"], fp["resid"])],
        })
        fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(9.2, 4.0))
        y, yhat, resid = np.array(fp["y"]), np.array(fp["yhat"]), np.array(fp["resid"])
        ax1.scatter(yhat, y, s=14, alpha=0.65, color="#0072B2")
        lo, hi = float(min(np.min(y), np.min(yhat))), float(max(np.max(y), np.max(yhat)))
        ax1.plot([lo, hi], [lo, hi], "--", color="#D55E00", linewidth=1.4)
        ax1.set_xlabel("Fitted")
        ax1.set_ylabel(f"Observed ({reg['target']})")
        ax1.set_title(ftitle)
        ax2.scatter(yhat, resid, s=14, alpha=0.65, color="#009E73")
        ax2.axhline(0.0, linestyle="--", color="#374151", linewidth=1.2)
        ax2.set_xlabel("Fitted")
        ax2.set_ylabel("Residual")
        ax2.set_title(f"Residuals (RMSE={format_significant(reg['rmse'], 3)})")
        fig.tight_layout()
        fig.savefig(stage_dir / svg_rel, metadata={"Creator": "scientific-multistep-analysis", "Date": None})
        fig.savefig(stage_dir / png_rel, metadata={"Software": "scientific-multistep-analysis"})
        plt.close(fig)
        figures.append({
            "id": fid, "type": "ols_diagnostic", "svg_path": svg_rel, "png_path": png_rel, "data_path": data_rel,
            "n_plotted": int(reg["n"]), "source_columns": [reg["target"]] + list(reg["features"]),
            "summary": "Observed vs OLS fitted calibration and residuals vs fitted diagnostic.",
        })

    manifest = {"backend": "matplotlib" if plt is not None else "svg_stdlib", "total_figures": len(figures), "figures": figures}
    write_json(stage_dir / "figure_manifest.json", manifest)
    return manifest


def _render_backfill(template_text: str, ledger: Dict[str, Any]) -> Tuple[str, Dict[str, str]]:
    """Backfill {{M:key}} placeholders deterministically from metrics_ledger.json with zero drift."""
    rendered: Dict[str, str] = {}

    def _repl(m: re.Match) -> str:
        key = m.group(1).strip()
        if key not in ledger and key.startswith("corr::"):
            parts = key.split("::")
            if len(parts) == 4:
                swapped = f"corr::{parts[2]}::{parts[1]}::{parts[3]}"
                if swapped in ledger:
                    key = swapped
        if key not in ledger:
            pref = key.split("::", 1)[0] + "::"
            avail = [k for k in ledger if k.startswith(pref)][:12] or list(ledger.keys())[:12]
            require(False, f"Unknown metric placeholder {{M:{key}}}. Sample valid keys: {avail}")
        val = ledger[key]
        if isinstance(val, float):
            s = format_significant(val, 4)
        elif val is None:
            s = "N/A"
        else:
            s = str(val)
        rendered[key] = s
        return s

    out = re.sub(r"\{\{M:([^}]+)\}\}", _repl, template_text)
    return out, rendered


def _build_default_report_template(
    case_id: str,
    ingest_cat: Dict[str, Any],
    clean_audit: Dict[str, Any],
    stats_out: Dict[str, Any],
    fig_man: Dict[str, Any],
    warnings: List[str],
    limitations: Dict[str, List[str]],
    report_cfg: Dict[str, Any],
) -> str:
    title = str(report_cfg.get("title") or f"Scientific Multi-Step Data Analysis Report — `{case_id}`")
    note = str(report_cfg.get("note") or "").strip()
    lines = [
        f"# {title}",
        "",
        "## 1. Provenance, Input Audit & Cross-Source Parity",
        f"- **Case ID**: `{case_id}`",
        f"- **Primary Source**: `{ingest_cat.get('primary') or 'none'}`",
        f"- **Analysis Backend**: `{stats_out['backend']}` | **Plot Backend**: `{fig_man['backend']}`",
        "- **Row Conservation**: Raw `{{M:clean::raw_rows}}` -> Cleaned `{{M:clean::cleaned_rows}}` (Removed: `{{M:clean::dropped_rows}}`, Retention: `{{M:clean::retention_pct}}%`)",
        f"- **Identifier Columns Excluded from Descriptive/Inferential Stats**: `{', '.join(clean_audit['id_columns']) or 'none'}`",
    ]
    if note:
        lines.append(f"- **Report Note**: {note}")
    for question, evidence in stats_out["questions"].items():
        lines.append(f"- **{question}** · stats_results.json · {evidence}")
    if ingest_cat.get("join_audit"):
        ja = ingest_cat["join_audit"]
        lines.append(
            f"- **Read-Only SQLite JOIN**: status=`{ja.get('status')}`, base_rows=`{ja.get('base_rows')}`, "
            f"joined_rows=`{ja.get('joined_rows')}`, unmatched_left_rows=`{ja.get('unmatched_left_rows', 0)}`, unmatched_dropped=`{ja.get('unmatched_dropped', 0)}`"
        )
    if ingest_cat.get("parity_checks"):
        lines.extend(["", "### Row-Level Cross-Source Parity (`compare_rows`)"])
        for pc in ingest_cat["parity_checks"]:
            lines.append(
                f"- `{pc['left']}` ({pc['left_rows']} rows) vs `{pc['right']}` ({pc['right_rows']} rows): "
                f"`row_count_match={pc['row_count_match']}`, `exact_multiset_match={pc['exact_multiset_match']}`, "
                f"`left_only={pc['left_only_count']}`, `right_only={pc['right_only_count']}`, `differing_columns={pc['differing_columns']}`"
            )
            for pd in (pc.get("positional_row_diffs") or [])[:5]:
                lines.append(f"  - Row `{pd['row_idx']}` diff: `{json.dumps(pd['diffs'], ensure_ascii=False)}`")

    lines.extend([
        "",
        "## 2. Cleaning Audit, Exclusion Ledger & Denominator Provenance",
        f"- **Duplicate Policy**: `{clean_audit['duplicate_policy']}` | Duplicate groups detected: `{len(clean_audit['duplicate_groups'])}` | Conflicts: `{len(clean_audit['conflicts'])}`",
        f"- **Censored Bounds Recorded (Zero Imputation)**: `{len(clean_audit['censor_records'])}` | **Unit Conversions (Exact Decimal)**: `{len(clean_audit['unit_conversions'])}`",
        "",
        "## 3. Statistical Analysis & Assumption Verification",
        "### 3.1 Descriptive Summary (Back-Filled from `metrics_ledger.json`, IDs Excluded)",
        "| Variable | n_valid | Mean | SD | Median | IQR | Min | Max |",
        "|---|---:|---:|---:|---:|---:|---:|---:|",
    ])
    for col in sorted(stats_out["descriptives"].keys()):
        lines.append(
            f"| `{col}` | {{{{M:desc::{col}::n_valid}}}} | {{{{M:desc::{col}::mean}}}} | {{{{M:desc::{col}::sd}}}} | "
            f"{{{{M:desc::{col}::median}}}} | {{{{M:desc::{col}::iqr}}}} | {{{{M:desc::{col}::min}}}} | {{{{M:desc::{col}::max}}}} |"
        )

    if stats_out["group_comparisons"]:
        lines.extend(["", "### 3.2 Dual-Track Group Comparisons (Assumption-Gated + Holm/BH-FDR)"])
        for gc in stats_out["group_comparisons"]:
            k = f"group::{gc['group_col']}::{gc['value_col']}"
            lines.append(f"#### `{gc['value_col']}` across `{gc['group_col']}`")
            lines.append(
                f"- **Primary**: `{{{{M:{k}::test}}}}` | stat=`{{{{M:{k}::statistic}}}}` | p=`{{{{M:{k}::p_value}}}}` | "
                f"{gc['effect_name']}=`{{{{M:{k}::effect_size}}}}` | Companion (`{gc['secondary_test']}`) p=`{{{{M:{k}::secondary_p}}}}` (concordant=`{gc['dual_track_concordant']}`)"
            )
            lines.append(f"- **Rationale**: {gc['rationale']}")
            if gc["excluded_singleton_groups"]:
                lines.append(f"- **Excluded Singleton Groups (n < 2)**: `{gc['excluded_singleton_groups']}`")
            for pw in gc.get("pairwise_posthoc") or []:
                eff_k = "rank_biserial_r" if "rank_biserial_r" in pw else "hedges_g"
                lines.append(
                    f"  - `{pw['pair'][0]}` vs `{pw['pair'][1]}` ({pw['method']}): mean_diff=`{format_significant(pw['mean_diff'], 4)}`, "
                    f"p_raw=`{format_significant(pw['p_raw'], 4)}`, p_holm=`{format_significant(pw['p_holm'], 4)}`, "
                    f"p_fdr=`{format_significant(pw['p_fdr'], 4)}`, {eff_k}=`{format_significant(pw[eff_k], 4)}`"
                )

    if stats_out["correlations"]:
        lines.extend([
            "",
            "### 3.3 Focused Correlations (Pearson & Spearman, Holm/BH-FDR)",
            "| Pair | n | Pearson r | Spearman rho | Spearman p | p_holm | p_fdr |",
            "|---|---:|---:|---:|---:|---:|---:|",
        ])
        for c in stats_out["correlations"]:
            k = f"corr::{c['x']}::{c['y']}"
            hp = "N/A" if c["spearman_p_holm"] is None else format_significant(c["spearman_p_holm"], 4)
            fp = "N/A" if c["spearman_p_fdr"] is None else format_significant(c["spearman_p_fdr"], 4)
            lines.append(
                f"| `{c['x']}` vs `{c['y']}` | {{{{M:{k}::n}}}} | {{{{M:{k}::pearson_r}}}} | {{{{M:{k}::spearman_rho}}}} | "
                f"{{{{M:{k}::spearman_p}}}} | {hp} | {fp} |"
            )

    if stats_out["regressions"]:
        lines.extend([
            "",
            "### 3.4 Multiple OLS Regression (Classic + HC3 Robust SE, VIF, Cook's D)",
            "- *HC3 robust SE divides each residual by `1 - h_ii` before squaring; two-sided t-tests use the fitted model's residual df = n - p - 1.*",
        ])
        for reg in stats_out["regressions"]:
            k = reg.get("model_key") or f"ols::{reg['target']}"
            lines.append(
                f"- **Model**: `{reg['target']} ~ {' + '.join(reg['features'])}` "
                f"(n=`{{{{M:{k}::n}}}}`, R²=`{{{{M:{k}::r2}}}}`, Adj-R²=`{{{{M:{k}::adj_r2}}}}`, RMSE=`{{{{M:{k}::rmse}}}}`, F=`{{{{M:{k}::f_stat}}}}`, p=`{{{{M:{k}::p_value}}}}`)"
            )
            if reg.get("exploratory"):
                lines.append("  - Exploratory group adjustment. The pooled model above remains primary.")
            if reg.get("categorical_reference_levels"):
                lines.append(f"  - Categorical reference levels (dropped baseline): `{json.dumps(reg['categorical_reference_levels'], ensure_ascii=False)}`")
            lines.append(f"  - High-influence points (Cook's D > 4/n): `{reg['high_influence_count']}` (max D=`{format_significant(reg['max_cooks_d'], 4)}` at raw row `{reg.get('max_cooks_d_raw_row')}`); Max VIF=`{format_significant(reg['max_vif'], 3)}`")
            if reg.get("high_influence_refit"):
                hr = reg["high_influence_refit"]
                lines.append(f"  - Exploratory refit excluding row `{hr['dropped_raw_row']}` (D=`{format_significant(hr['dropped_cooks_d'], 4)}`): n=`{hr['n']}`, R²=`{format_significant(hr['r2'], 4)}` (full-sample model retained as primary).")
            lines.extend(["| Term | Estimate | Std. Beta | SE (Classic) | p (Classic) | SE (HC3) | p (HC3) | VIF |", "|---|---:|---:|---:|---:|---:|---:|---:|"])
            for t in reg["terms"]:
                sb = "-" if t["std_beta"] is None else format_significant(t["std_beta"], 4)
                vf = "-" if t["vif"] is None else format_significant(t["vif"], 3)
                lines.append(
                    f"| `{t['term']}` | {format_significant(t['estimate'], 4)} | {sb} | {format_significant(t['se_classic'], 4)} | "
                    f"{format_significant(t['p_classic'], 4)} | {format_significant(t['se_hc3'], 4)} | {format_significant(t['p_hc3'], 4)} | {vf} |"
                )

    if stats_out["within_groups"]:
        lines.extend(["", "#### Group adjustment on matched observations",
                      "Pearson r before and after subtracting group means. Compare coefficient estimates and HC3 uncertainty in the models above. A pooled association alone cannot establish an independent effect.",
                      "", "| Predictor | Outcome | Group | n | Pooled r | Within r |",
                      "|---|---|---|---:|---:|---:|"])
        for w in stats_out["within_groups"]:
            lines.append(f"| {w['x']} | {w['y']} | {w['group']} | {w['n']} | {format_significant(w['pooled_r'])} | {format_significant(w['within_r'])} |")
    if stats_out["sensitivity"]:
        lines.extend([
            "",
            "### 3.5 Multi-Axis Sensitivity & Row-Level Direction-Flip Check",
            "| Analysis | Pair (B - A) | Outliers | No-Outlier (n, method, Δ, p) | Direction Flipped | Single-Row Drivers | Dedup (n, Δ, p) | <LOD/2 (n, Δ, p) | Verdict |",
            "|---|---|---:|---|---|---|---:|---:|---|",
        ])
        for s in stats_out["sensitivity"]:
            drv = ",".join(str(x) for x in s["driving_outlier_raw_rows"]) or ("collective" if s.get("collective_flip_only") else "-")
            pair_s = f"{s['comparison_pair'][1]} - {s['comparison_pair'][0]}" if s.get("comparison_pair") else "-"
            no_d = s.get("no_outlier_detail") or {}
            no_txt = f"n={no_d.get('n')}, {no_d.get('method')}, Δ={format_significant(no_d['effect_delta'], 4) if no_d.get('effect_delta') is not None else 'N/A'}, p={format_significant(no_d['p_value'], 3) if no_d.get('p_value') is not None else 'N/A'}"
            dd = s.get("dedup_detail") or {}
            dd_txt = f"n={dd.get('n')}, Δ={format_significant(dd['effect_delta'], 4) if dd.get('effect_delta') is not None else 'N/A'}, p={format_significant(dd['p_value'], 3) if dd.get('p_value') is not None else 'N/A'}" if s["dedup_rows_removed"] else "no dups"
            ld = s.get("lod_half_detail")
            ld_txt = f"n={ld.get('n')}, Δ={format_significant(ld['effect_delta'], 4) if ld.get('effect_delta') is not None else 'N/A'}, p={format_significant(ld['p_value'], 3) if ld.get('p_value') is not None else 'N/A'}" if ld else "N/A"
            lines.append(
                f"| `{s['analysis']}` | `{pair_s}` | {s['outlier_rows_flagged']} | {no_txt} | {s['direction_flipped_without_outliers']} | "
                f"`{drv}` | {dd_txt} | {ld_txt} | `{s['verdict']}` |"
            )

    lines.extend(["", "## 4. Same-Source Visualizations"])
    if fig_man["figures"]:
        for f in fig_man["figures"]:
            lines.append(f"- **`{f['id']}`** ({f['type']}): SVG=`{f['svg_path']}`, PNG=`{f['png_path'] or 'N/A'}`, n_plotted=`{f['n_plotted']}` — {f['summary']}")
    else:
        lines.append("- No figures generated (insufficient numeric variables or rows).")

    lines.extend(["", "## 5. Limitations, Warnings & Tripartite Disclosure"])
    lines.append(f"- **Missing Materials**: `{limitations['missing_materials']}`")
    lines.append(f"- **Cannot Determine**: `{limitations['cannot_determine']}`")
    lines.append(f"- **Execution Failures**: `{limitations['execution_failures']}`")
    if warnings:
        lines.append("- **Non-Fatal Warnings (Deduplicated)**:")
        for w in warnings:
            lines.append(f"  - {w}")
    return "\n".join(lines) + "\n"


def _write_replay_script(out_dir: Path, input_dir: Path, case_rel: Optional[str]) -> None:
    """Emit standalone, portable reproduce_analysis.py that replays from any working directory."""
    code = f'''#!/usr/bin/env python3
"""Portable deterministic replay runner for scientific-multistep-analysis."""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import tempfile
from pathlib import Path

OUT_DIR = Path(__file__).resolve().parent
CODE_DIR = OUT_DIR / "code"
DEFAULT_INPUT = Path({str(input_dir.resolve())!r})
CASE_REL = {case_rel!r}


def main() -> int:
    ap = argparse.ArgumentParser(description="Replay analysis into a fresh temp directory and verify byte-exact parity.")
    ap.add_argument("--input-dir", type=Path, default=DEFAULT_INPUT)
    ap.add_argument("--execute", action="store_true", help="Execute full end-to-end replay and verify parity.")
    args = ap.parse_args()

    if not args.execute:
        print(json.dumps({{"ready": True, "hint": "Pass --execute to replay and verify byte-exact outputs."}}))
        return 0

    in_dir = args.input_dir
    if not in_dir.is_dir() and (OUT_DIR.parent / "input").is_dir():
        in_dir = OUT_DIR.parent / "input"

    with tempfile.TemporaryDirectory(prefix="msda_replay_") as td:
        tmp = Path(td)
        r_work, r_out = tmp / "work", tmp / "out"
        py_flags = ["-B", "-S"] if sys.flags.no_site else ["-B"]
        cmd = [
            sys.executable, *py_flags, str(CODE_DIR / "run_analysis.py"), "run",
            "--input-dir", str(in_dir),
            "--work", str(r_work),
            "--out", str(r_out),
            "--spec", str(OUT_DIR / "effective_spec.json"),
        ]
        if CASE_REL and (in_dir / CASE_REL).is_file():
            cmd.extend(["--case", str(in_dir / CASE_REL)])
        for flag, fname in (("--extra-fields", "extra_fields.json"), ("--binding", "binding.json"), ("--template", "report_template.md")):
            fp = CODE_DIR / fname
            if fp.is_file():
                cmd.extend([flag, str(fp)])
        p1 = subprocess.run(cmd, capture_output=True, text=True)
        if p1.returncode != 0:
            print(json.dumps({{"passed": False, "stage": "replay_run", "stdout": p1.stdout, "stderr": p1.stderr}}), file=sys.stderr)
            return 1
        vcmd = [
            sys.executable, "-B", str(CODE_DIR / "verify_replay.py"),
            "--work", str(r_work), "--out", str(r_out), "--inputs", str(in_dir),
            "--other-out", str(OUT_DIR),
        ]
        if CASE_REL and (in_dir / CASE_REL).is_file():
            vcmd.extend(["--case", str(in_dir / CASE_REL)])
        p2 = subprocess.run(vcmd, capture_output=True, text=True)
        if p2.returncode != 0:
            print(p2.stdout + p2.stderr, file=sys.stderr)
            return 1
        res = json.loads(p2.stdout)
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0 if res.get("passed") else 1


if __name__ == "__main__":
    raise SystemExit(main())
'''
    (out_dir / "reproduce_analysis.py").write_bytes(code.encode("utf-8"))


def run_pipeline(
    input_dir: Path,
    work_dir: Path,
    out_dir: Path,
    *,
    case_path: Optional[Path] = None,
    spec_path: Optional[Path] = None,
    patch_path: Optional[Path] = None,
    extra_fields_path: Optional[Path] = None,
    binding_path: Optional[Path] = None,
    reuse_from: Optional[Path] = None,
    template_path: Optional[Path] = None,
) -> Dict[str, Any]:
    """Execute 5-stage content-addressed checkpointed pipeline, independent verification, and contract packaging."""
    work_dir.mkdir(parents=True, exist_ok=True)
    out_dir.mkdir(parents=True, exist_ok=True)

    disc = _discover_inputs(input_dir, case_path)
    spec: Dict[str, Any] = read_json(spec_path) if (spec_path and spec_path.is_file()) else {}
    if patch_path and patch_path.is_file():
        spec = _deep_merge(spec, read_json(patch_path))
    spec.setdefault("case_id", disc["case_id"])
    spec["skill_version"] = SKILL_VERSION
    write_json(work_dir / "effective_spec.json", spec)

    # Snapshot immutable code into work_dir/code and out_dir/code
    for dst_code in (work_dir / "code", out_dir / "code"):
        dst_code.mkdir(parents=True, exist_ok=True)
        for cf in CODE_FILES:
            shutil.copyfile(SCRIPT_DIR / cf, dst_code / cf)
    code_hashes = _dir_hashes(work_dir / "code")

    prev_steps: Dict[str, Dict[str, Any]] = {}
    if reuse_from is not None and reuse_from.resolve() != work_dir.resolve() and (reuse_from / "state.json").is_file():
        try:
            old_st = read_json(reuse_from / "state.json")
            prev_steps = {s["phase"]: s for s in old_st.get("steps", []) if s.get("complete")}
        except Exception:
            prev_steps = {}

    stage_cfgs = [
        {"primary_input": spec.get("primary_input"), "sources": spec.get("sources"), "ingest": spec.get("ingest"), "sql_queries": spec.get("sql_queries")},
        {"clean": spec.get("clean"), "dictionaries": disc["dictionaries"]},
        {"analysis": spec.get("analysis"), "task_hash": canonical_hash(disc["task_text"])},
        {"visual": spec.get("visual")},
        {"report": spec.get("report"), "template_sha": digest_file(template_path) if (template_path and template_path.is_file()) else None},
    ]

    state: Dict[str, Any] = {
        "case_id": spec["case_id"],
        "status": "running",
        "environment": _env_fingerprint(),
        "code": code_hashes,
        "inputs": disc["file_hashes"],
        "steps": [],
    }
    write_json(work_dir / "state.json", state)
    prev_sig = "start"
    for idx, phase in enumerate(PHASES):
        sig = canonical_hash({
            "phase": phase,
            "previous": prev_sig,
            "cfg": stage_cfgs[idx],
            "code": code_hashes,
            "env": state["environment"],
            "inputs": disc["file_hashes"] if idx == 0 else None,
        })
        pdir = work_dir / phase
        old_s = prev_steps.get(phase, {})
        can_reuse = (
            reuse_from is not None
            and old_s.get("signature") == sig
            and bool(old_s.get("outputs"))
            and _dir_hashes(reuse_from / phase) == old_s["outputs"]
        )
        if pdir.exists():
            shutil.rmtree(pdir)
        try:
            if can_reuse:
                shutil.copytree(reuse_from / phase, pdir)
                action = "reuse"
            else:
                if phase == "ingest":
                    _stage_ingest(input_dir, disc, spec, pdir)
                elif phase == "clean":
                    _stage_clean(work_dir / "ingest", disc, spec, pdir)
                elif phase == "analyze":
                    _stage_analyze(work_dir / "clean", disc, spec, pdir)
                elif phase == "visualize":
                    _stage_visualize(work_dir / "clean", work_dir / "analyze", spec, pdir)
                elif phase == "report":
                    pdir.mkdir(parents=True, exist_ok=True)
                    ing = read_json(work_dir / "ingest" / "ingest_catalog.json")
                    cln = read_json(work_dir / "clean" / "cleaning_audit.json")
                    sta = read_json(work_dir / "analyze" / "stats_results.json")
                    fig = read_json(work_dir / "visualize" / "figure_manifest.json")
                    led = read_json(work_dir / "analyze" / "metrics_ledger.json")

                    # Collect deduplicated warnings & tripartite limitations
                    warn_list: List[str] = []
                    if ing.get("load_errors"):
                        warn_list.append(f"Some auxiliary files failed to load: {ing['load_errors']}")
                    for pc in ing.get("parity_checks") or []:
                        if not pc["exact_multiset_match"]:
                            warn_list.append(f"Cross-source parity mismatch between {pc['left']} and {pc['right']} in columns {pc['differing_columns']} (left_only={pc['left_only_count']}, right_only={pc['right_only_count']}).")
                    if cln["censor_records"]:
                        warn_list.append(f"{len(cln['censor_records'])} censored (<LOD/ND) cell(s) preserved in audit metadata without point imputation.")
                    if cln["duplicate_groups"]:
                        warn_list.append(f"{len(cln['duplicate_groups'])} duplicate/conflict group(s) detected under policy={cln['duplicate_policy']}.")
                    reserved_ef = {"analysis_report.md", "result.json", "state.json", "verification_report.json", "reproduce_analysis.py"}
                    extra_items: List[Tuple[str, Any]] = []
                    for ef_name, ef_tpl in ((spec.get("report") or {}).get("extra_files") or {}).items():
                        raw_rel = str(ef_name).strip().replace("\\", "/")
                        parts = [seg for seg in raw_rel.split("/") if seg not in ("", ".")]
                        if not parts or any(seg == ".." or ":" in seg for seg in parts) or parts[0] == "code":
                            continue
                        safe_rel = "/".join(parts)
                        if safe_rel in reserved_ef:
                            warn_list.append(f"Ignored reserved report.extra_files target '{safe_rel}'; generated directly by the pipeline.")
                        else:
                            extra_items.append((safe_rel, ef_tpl))
                    warn_list = list(dict.fromkeys(warn_list))

                    limitations = {
                        "missing_materials": list((spec.get("report") or {}).get("missing_materials") or []),
                        "cannot_determine": list((spec.get("report") or {}).get("cannot_determine") or []),
                        "execution_failures": list(ing.get("load_errors", {}).values())
                        + [q["error"] for q in (ing.get("sql_queries") or []) if q.get("status") == "error"]
                        + list(sta.get("analysis_failures") or []),
                    }
                    if ing.get("empty_input"):
                        limitations["missing_materials"].append("Primary input table contains 0 data rows.")
                    if cln["conflicts"]:
                        limitations["cannot_determine"].append(f"{len(cln['conflicts'])} conflicting PK record(s) require manual adjudication.")
                    for cp in sta.get("confounded_group_pairs") or []:
                        limitations["cannot_determine"].append(
                            f"Exact 1:1 design confounding between '{cp['col_a']}' and '{cp['col_b']}' ({cp['mapping']}); effects cannot be separated."
                        )

                    if template_path and template_path.is_file():
                        raw_tpl = template_path.read_text(encoding="utf-8")
                    else:
                        raw_tpl = _build_default_report_template(spec["case_id"], ing, cln, sta, fig, warn_list, limitations, spec.get("report") or {})
                    md_rendered, tok_map = _render_backfill(raw_tpl, led)
                    (pdir / "analysis_report.md").write_bytes(md_rendered.encode("utf-8"))
                    extra_rendered: List[str] = []
                    for safe_rel, ef_tpl in extra_items:
                        ef_txt, ef_tok = _render_backfill(str(ef_tpl), led)
                        dst_ef = pdir / safe_rel
                        dst_ef.parent.mkdir(parents=True, exist_ok=True)
                        dst_ef.write_bytes(ef_txt.encode("utf-8"))
                        tok_map.update(ef_tok)
                        extra_rendered.append(safe_rel)
                    write_json(pdir / "backfill_trace.json", {"rendered_tokens": tok_map, "warnings": warn_list, "limitations": limitations, "extra_files": extra_rendered})
                action = "run"
        except Exception as exc:
            state["status"] = "failed"
            state["failed_phase"] = phase
            state["error"] = f"{type(exc).__name__}: {exc}"
            state["steps"].append({"phase": phase, "action": "failed", "signature": sig, "complete": False, "error": state["error"]})
            write_json(work_dir / "state.json", state)
            stale_res = out_dir / "result.json"
            if stale_res.exists():
                stale_res.unlink()
            raise

        out_h = _dir_hashes(pdir)
        state["steps"].append({"phase": phase, "action": action, "signature": sig, "complete": True, "outputs": out_h})
        write_json(work_dir / "state.json", state)
        prev_sig = sig

    # Publish verified deliverables, assemble contract result, and run independent verification inside failure guard
    try:
        shutil.copyfile(work_dir / "effective_spec.json", out_dir / "effective_spec.json")
        for src, rel in [
            (work_dir / "clean" / "cleaned_data.csv", "cleaned_data.csv"),
            (work_dir / "clean" / "cleaned_data_audited.csv", "cleaned_data_audited.csv"),
            (work_dir / "clean" / "exclusion_ledger.json", "exclusion_ledger.json"),
            (work_dir / "clean" / "denominator_provenance.json", "denominator_provenance.json"),
            (work_dir / "clean" / "cleaning_audit.json", "cleaning_audit.json"),
            (work_dir / "clean" / "change_records.json", "change_records.json"),
            (work_dir / "ingest" / "ingest_catalog.json", "ingest_catalog.json"),
            (work_dir / "analyze" / "stats_results.json", "stats_results.json"),
            (work_dir / "analyze" / "metrics_ledger.json", "metrics_ledger.json"),
            (work_dir / "visualize" / "figure_manifest.json", "figure_manifest.json"),
            (work_dir / "report" / "analysis_report.md", "analysis_report.md"),
        ]:
            shutil.copyfile(src, out_dir / rel)
        bft_pre = read_json(work_dir / "report" / "backfill_trace.json")
        cur_extra = list(bft_pre.get("extra_files") or [])
        # Remove stale extra_files from prior runs in the same out_dir / reuse_from if no longer configured!
        prev_extra: Set[str] = set()
        if (out_dir / "state.json").is_file():
            try:
                prev_extra.update(read_json(out_dir / "state.json").get("published_extra_files") or [])
            except Exception:
                pass
        if reuse_from and (reuse_from / "report" / "backfill_trace.json").is_file():
            try:
                prev_extra.update(read_json(reuse_from / "report" / "backfill_trace.json").get("extra_files") or [])
            except Exception:
                pass
        for stale_ef in prev_extra - set(cur_extra):
            sp = (out_dir / stale_ef).resolve()
            if sp.is_relative_to(out_dir.resolve()) and sp.is_file():
                sp.unlink()
        if (work_dir / "visualize" / "figures").is_dir():
            if (out_dir / "figures").exists():
                shutil.rmtree(out_dir / "figures")
            shutil.copytree(work_dir / "visualize" / "figures", out_dir / "figures")
        if (work_dir / "ingest" / "sql_results").is_dir():
            if (out_dir / "sql_results").exists():
                shutil.rmtree(out_dir / "sql_results")
            shutil.copytree(work_dir / "ingest" / "sql_results", out_dir / "sql_results")

        # Publish attachments after refreshing the generated figure and SQL trees.
        for ef_name in cur_extra:
            ef_src = work_dir / "report" / ef_name
            if ef_src.is_file():
                ef_dst = out_dir / ef_name
                ef_dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(ef_src, ef_dst)

        # Mirror report.md or custom output_filename if contract requests it
        contract = disc["case"].get("output_contract")
        if isinstance(contract, dict):
            if contract.get("output_filename"):
                ofn = str(contract["output_filename"]).replace("\\", "/").split("/")[-1]
                if ofn.endswith(".csv") and ofn != "cleaned_data.csv":
                    shutil.copyfile(out_dir / "cleaned_data.csv", out_dir / ofn)
            exp_files = [str(x).replace("\\", "/").split("/")[-1] for x in (contract.get("expected_files") or [])]
            if "report.md" in exp_files and "report.md" not in (bft_pre.get("extra_files") or []):
                shutil.copyfile(out_dir / "analysis_report.md", out_dir / "report.md")

        ing = read_json(out_dir / "ingest_catalog.json")
        cln = read_json(out_dir / "cleaning_audit.json")
        sta = read_json(out_dir / "stats_results.json")
        fig = read_json(out_dir / "figure_manifest.json")
        led = read_json(out_dir / "metrics_ledger.json")
        bft = bft_pre
        chg = read_json(out_dir / "change_records.json")
        excl = read_json(out_dir / "exclusion_ledger.json")

        base_partial = ing.get("empty_input") or cln["cleaned_rows"] == 0 or bool(bft["limitations"]["execution_failures"])
        run_status = "partial" if base_partial else "completed"

        case_rel = case_path.relative_to(input_dir).as_posix() if (case_path and case_path.resolve().is_relative_to(input_dir.resolve())) else ("case.json" if (input_dir / "case.json").is_file() else None)
        _write_replay_script(out_dir, input_dir, case_rel)

        # Exclude volatile self-referential status/verification files from stable artifacts SHA-256 manifest
        volatile_names = {"result.json", "verification_report.json", "state.json"}
        art_list = [
            {"path": p.relative_to(out_dir).as_posix(), "size_bytes": p.stat().st_size, "sha256": digest_file(p)}
            for p in sorted(out_dir.rglob("*"))
            if p.is_file() and "code/" not in p.relative_to(out_dir).as_posix() and p.name not in volatile_names
        ]
        top_gc = sta["group_comparisons"][0] if sta["group_comparisons"] else None
        top_ols = sta["regressions"][0] if sta["regressions"] else None
        top_p_str = "N/A" if (not top_gc or top_gc["p_value"] is None) else format_significant(top_gc["p_value"], 3)
        summary_text = (
            f"Analyzed {cln['cleaned_rows']}/{cln['raw_rows']} rows from {ing.get('primary')}; "
            + (f"primary test {top_gc['primary_test']} on {top_gc['value_col']} by {top_gc['group_col']} (p={top_p_str}); " if top_gc else "")
            + (f"OLS R2={top_ols['r2']:.3f} (n={top_ols['n']}); " if top_ols else "")
            + f"{len(fig['figures'])} same-source figure(s) generated."
        )
        ctx = {
            "case_id": spec["case_id"],
            "status": run_status,
            "sources": [{"file": k, "sha256": v["sha256"], "rows": v["row_count"]} for k, v in sorted(ing["sources"].items())],
            "summary": summary_text,
            "primary_result": {
                "primary_group_comparison": top_gc,
                "primary_ols": {k: v for k, v in top_ols.items() if k != "fitted_preview"} if top_ols else None,
                "top_correlations": sta["correlations"][:5],
            },
            "answers": {
                "row_retention": f"{cln['cleaned_rows']}/{cln['raw_rows']} ({cln['retention_pct']}%)",
                "primary_finding": summary_text,
                "evidence": sta["questions"],
                "within_groups": sta["within_groups"],
                "sensitivity_verdicts": [{"analysis": s["analysis"], "verdict": s["verdict"], "direction_flipped": s["direction_flipped_without_outliers"]} for s in sta["sensitivity"]],
            },
            "statistics": {
                "backend": sta["backend"],
                "within_groups": sta["within_groups"],
                "descriptives": sta["descriptives"],
                "group_comparisons": sta["group_comparisons"],
                "correlations": sta["correlations"],
                "regressions": [{k: v for k, v in r.items() if k != "fitted_preview"} for r in sta["regressions"]],
            },
            "key_metrics": led,
            "change_records": chg[:200],
            "cleaning_summary": {
                "raw_rows": cln["raw_rows"],
                "cleaned_rows": cln["cleaned_rows"],
                "dropped_rows": cln["dropped_rows"],
                "duplicate_groups": len(cln["duplicate_groups"]),
                "conflicts": len(cln["conflicts"]),
                "censor_records": len(cln["censor_records"]),
                "unit_conversions": len(cln["unit_conversions"]),
            },
            "exclusion_ledger": excl,
            "sensitivity": sta["sensitivity"],
            "figures": fig["figures"],
            "tables": ["cleaned_data.csv", "cleaned_data_audited.csv"],
            "artifacts": art_list,
            "uncertainty": {"warnings": bft["warnings"], "limitations": bft["limitations"], "sensitivity": sta["sensitivity"]},
            "warnings": bft["warnings"],
            "exceptions": bft["limitations"]["execution_failures"],
            "limitations": bft["limitations"],
            "content_map": {"cleaned_table": "cleaned_data.csv", "report": "analysis_report.md", "ledger": "metrics_ledger.json", "replay": "reproduce_analysis.py"},
            "compliance_checks": {"phases": [s["action"] for s in state["steps"]], "zero_unauthorized_imputation": True},
            "provenance": {"primary_source": ing.get("primary"), "parity_checks": ing.get("parity_checks"), "join_audit": ing.get("join_audit")},
        }
        extra_f = read_json(extra_fields_path) if (extra_fields_path and extra_fields_path.is_file()) else None
        bind_s = read_json(binding_path) if (binding_path and binding_path.is_file()) else None
        for opt_p, dst_name in ((extra_fields_path, "extra_fields.json"), (binding_path, "binding.json"), (template_path, "report_template.md")):
            dst_f = out_dir / "code" / dst_name
            if opt_p and opt_p.is_file():
                if opt_p.resolve() != dst_f.resolve():
                    shutil.copyfile(opt_p, dst_f)
            elif dst_f.exists():
                dst_f.unlink()

        res_obj, contract_errs = build_contract_result(disc["case"], ctx, extra_fields=extra_f, binding_spec=bind_s, out_dir=out_dir)
        pending_files = [e.split(": ", 1)[1] for e in contract_errs if e.startswith("Missing or empty expected output file:")]
        unresolved_fields = [e.split(": ", 1)[0] for e in contract_errs if e.endswith(": missing required key")]
        hard_schema_errs = [
            e for e in contract_errs
            if not e.startswith("Missing or empty expected output file:") and not e.endswith(": missing required key")
        ]

        # Honest partial status whenever required result.json fields remain unresolved
        if (unresolved_fields or pending_files or hard_schema_errs) and run_status == "completed":
            run_status = "partial"
            if "status" in res_obj and not (extra_f and "status" in extra_f) and not bind_s:
                res_obj["status"] = "partial"

        state["status"] = run_status
        state["published_extra_files"] = cur_extra
        state["default_summary"] = summary_text
        write_json(work_dir / "state.json", state)
        shutil.copyfile(work_dir / "state.json", out_dir / "state.json")
        write_json(out_dir / "result.json", res_obj)

        # Built-in independent pure-stdlib verification gate (allow pending delivery during Stage-1 baseline)
        eff_case = case_path if (case_path and case_path.is_file()) else ((input_dir / "case.json") if (input_dir / "case.json").is_file() else None)
        ver = verify_run(work_dir, out_dir, input_dir=input_dir, case_path=eff_case, allow_pending_delivery=True)
        delivery_ready = bool(ver.get("passed")) and run_status == "completed" and not hard_schema_errs and not unresolved_fields and not pending_files
        ver["core_passed"] = bool(ver.get("passed"))
        ver["delivery_ready"] = delivery_ready
        ver["unresolved_fields"] = unresolved_fields
        ver["pending_expected_files"] = pending_files
        ver["contract_errors"] = hard_schema_errs
        write_json(out_dir / "verification_report.json", ver)
    except Exception as exc:
        state["status"] = "failed"
        state["failed_phase"] = "publish_verify"
        state["error"] = f"{type(exc).__name__}: {exc}"
        write_json(work_dir / "state.json", state)
        stale_res = out_dir / "result.json"
        if stale_res.exists():
            stale_res.unlink()
        raise

    # Compact ~1.5 KB first-run review digest so callers avoid redundant source inspection
    def _num(x: Any) -> Any:
        return float(f"{x:.6g}") if isinstance(x, float) and math.isfinite(x) else x

    p_meta = (ing.get("sources") or {}).get(ing.get("primary") or "", {})
    mixed_types = {t: info["mixed_typeof_columns"] for t, info in (p_meta.get("tables") or {}).items() if info.get("mixed_typeof_columns")}
    ja = ing.get("join_audit")
    review_digest = {
        "source": ing.get("primary"),
        "raw_clean": [cln["raw_rows"], cln["cleaned_rows"]],
        "join_audit": {"status": ja.get("status"), "base_rows": ja.get("base_rows"), "joined_rows": ja.get("joined_rows"), "unmatched_left_rows": ja.get("unmatched_left_rows", 0), "tables": ja.get("joined_tables")} if ja else None,
        "mixed_types": mixed_types,
        "confounded_groups": sta.get("confounded_group_pairs") or [],
        "parity": [{"other": pc["right"], "multiset_match": pc["exact_multiset_match"], "diff_cols": pc["differing_columns"], "diff_rows": (pc.get("differing_row_indices") or [])[:20], "examples": pc["positional_row_diffs"][:4]} for pc in (ing.get("parity_checks") or [])[:2]],
        "duplicate_policy": cln["duplicate_policy"],
        "duplicate_groups": len(cln["duplicate_groups"]),
        "duplicate_excess_rows": cln.get("duplicate_excess_rows", 0),
        "dup_sample": [dg["raw_row_indices"][:4] for dg in cln["duplicate_groups"][:2]],
        "censor_sample": [[c["raw_row_idx"], c["column"], c["raw"], _num(c["bound"]), c["unit"]] for c in cln["censor_records"][:3]],
        "group_tests": [
            {"y": g["value_col"], "by": g["group_col"], "n": g["n_total"], "method": g["primary_test"], "p": _num(g["p_value"]), "means": {k: _num(v["mean"]) for k, v in g["group_summaries"].items()}}
            for g in sta["group_comparisons"][:3]
        ],
        "analysis_failures": sta["analysis_failures"],
        "within_groups": sta["within_groups"][:4],
        "ols": [
            {
                "key": m["model_key"], "y": m["target"], "features": m["features"], "n": m["n"], "r2": _num(m["r2"]),
                "terms_est_seHC3_pHC3": {t["term"]: [_num(t[a]) for a in ("estimate", "se_hc3", "p_hc3")] for t in m["terms"][1:9]},
                "max_vif": _num(m["max_vif"]), "max_hc3_inf_pct": _num(m.get("max_hc3_se_inflation_pct")),
                "max_D": _num(m["max_cooks_d"]), "max_D_row": m.get("max_cooks_d_raw_row"),
                "ref_levels": m.get("categorical_reference_levels") or {}, "has_refit": bool(m.get("high_influence_refit")),
            }
            for m in sta["regressions"][:3]
        ],
        "sensitivity": [
            {
                "analysis": s["analysis"], "pair": s["comparison_pair"], "verdict": s["verdict"],
                "delta_clean": _num(s["effect_delta_cleaned"]), "delta_no_out": _num(s["effect_delta_no_outliers"]),
                "flipped": s["direction_flipped_without_outliers"], "drivers": s["driving_outlier_raw_rows"],
                "no_out": {
                    "n": s["no_outlier_detail"]["n"], "overall_mean": _num(s["no_outlier_detail"].get("overall_mean")), "method": s["no_outlier_detail"]["method"], "p": _num(s["no_outlier_detail"]["p_value"]),
                    "groups": {g: [gs["n"], _num(gs["mean"])] for g, gs in (s["no_outlier_detail"].get("group_summaries") or {}).items()},
                },
                "dedup": {"removed": s["dedup_rows_removed"], "n": s["dedup_detail"]["n"], "overall_n": s["dedup_detail"].get("overall_n"), "overall_mean": _num(s["dedup_detail"].get("overall_mean")), "p": _num(s["dedup_detail"]["p_value"]), "delta": _num(s["dedup_detail"]["effect_delta"])} if s["dedup_rows_removed"] else None,
                "lod_half": {"count": s["lod_half_sensitivity_count"], "n": s["lod_half_detail"]["n"], "overall_n": s["lod_half_detail"].get("overall_n"), "overall_mean": _num(s["lod_half_detail"].get("overall_mean")), "p": _num(s["lod_half_detail"]["p_value"]), "delta": _num(s["lod_half_detail"]["effect_delta"])} if s.get("lod_half_detail") else None,
            }
            for s in sta["sensitivity"][:2]
        ],
        "limitations": bft["limitations"],
    }

    return {
        "passed": bool(ver.get("passed")) and not hard_schema_errs,
        "core_passed": bool(ver.get("passed")),
        "delivery_ready": delivery_ready,
        "case_id": spec["case_id"],
        "status": run_status,
        "phases": "".join("H" if s["action"] == "reuse" else "R" for s in state["steps"]),
        "cleaned_rows": cln["cleaned_rows"],
        "raw_rows": cln["raw_rows"],
        "figures": len(fig["figures"]),
        "checks": f"{ver['checks_passed']}/{ver['checks_total']}",
        "contract_errors": hard_schema_errs,
        "unresolved_fields": unresolved_fields,
        "pending_expected_files": pending_files,
        "review": review_digest,
    }


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="5-stage checkpointed scientific multi-step data analysis engine.")
    sub = ap.add_subparsers(dest="cmd", required=True)
    rp = sub.add_parser("run", help="Run full 5-stage analysis with optional checkpoint reuse.")
    rp.add_argument("--case", type=Path, default=None, help="Path to case.json (defaults to <input-dir>/case.json).")
    rp.add_argument("--input-dir", type=Path, default=None, help="Input directory (defaults to parent of --case).")
    rp.add_argument("--work", type=Path, required=True)
    rp.add_argument("--out", type=Path, required=True)
    rp.add_argument("--spec", type=Path, default=None, help="Optional base JSON spec.")
    rp.add_argument("--patch", type=Path, default=None, help="Optional compact <1KB incremental patch JSON.")
    rp.add_argument("--extra-fields", type=Path, default=None, help="Optional extra root fields for result.json.")
    rp.add_argument("--binding", type=Path, default=None, help="Optional RFC 6901 JSON Pointer binding template.")
    rp.add_argument("--reuse", type=Path, default=None, help="Previous work directory for 5-stage checkpoint reuse.")
    rp.add_argument("--template", type=Path, default=None, help="Optional custom {{M:...}} report Markdown template.")
    args = ap.parse_args(argv)

    in_dir = args.input_dir or (args.case.parent if args.case else Path("/input"))
    try:
        summary = run_pipeline(
            in_dir,
            args.work,
            args.out,
            case_path=args.case,
            spec_path=args.spec,
            patch_path=args.patch,
            extra_fields_path=args.extra_fields,
            binding_path=args.binding,
            reuse_from=args.reuse,
            template_path=args.template,
        )
        def _compact_dump(obj: Dict[str, Any]) -> str:
            lines = ["{"]
            items = list(obj.items())
            for i, (k, v) in enumerate(items):
                comma = "," if i + 1 < len(items) else ""
                if k == "review" and isinstance(v, dict):
                    lines.append('  "review": {')
                    ritems = list(v.items())
                    for j, (rk, rv) in enumerate(ritems):
                        rcomma = "," if j + 1 < len(ritems) else ""
                        lines.append(f"    {json.dumps(rk, ensure_ascii=False)}: {json.dumps(rv, ensure_ascii=False, separators=(',', ':'))}{rcomma}")
                    lines.append(f"  }}{comma}")
                else:
                    lines.append(f"  {json.dumps(k, ensure_ascii=False)}: {json.dumps(v, ensure_ascii=False, separators=(',', ':'))}{comma}")
            lines.append("}")
            return "\n".join(lines)

        print(_compact_dump(summary))
        return 0 if summary["passed"] else 1
    except Exception as exc:
        print(json.dumps({"passed": False, "error": f"{type(exc).__name__}: {exc}"}, ensure_ascii=False), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
