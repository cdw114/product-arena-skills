"""Read-only SQLite schema/type-affinity auditor and query runner."""

from __future__ import annotations

import csv
import hashlib
import re
import sqlite3
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

_READONLY_SQL_START = re.compile(r"^\s*(SELECT|WITH|PRAGMA|EXPLAIN)\b", re.IGNORECASE)
_MUTATING_SQL = re.compile(r"\b(INSERT|UPDATE|DELETE|DROP|ALTER|CREATE|REPLACE|ATTACH|DETACH|VACUUM|REINDEX)\b", re.IGNORECASE)


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _q(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def _open_ro(db_path: Path) -> sqlite3.Connection:
    if not db_path.exists():
        raise FileNotFoundError(f"DB not found: {db_path}")
    if db_path.stat().st_size == 0:
        raise sqlite3.DatabaseError(f"Empty SQLite: {db_path}")
    uri = db_path.resolve().as_uri()
    conn: Optional[sqlite3.Connection] = None
    try:
        conn = sqlite3.connect(f"{uri}?mode=ro", uri=True)
        conn.execute("PRAGMA query_only = ON")
        conn.execute("PRAGMA trusted_schema = OFF")
        conn.execute("SELECT 1 FROM sqlite_master LIMIT 1").fetchall()
    except sqlite3.OperationalError:
        if conn is not None:
            conn.close()
        conn = sqlite3.connect(f"{uri}?mode=ro&immutable=1", uri=True)
        conn.execute("PRAGMA query_only = ON")
        conn.execute("PRAGMA trusted_schema = OFF")
    conn.row_factory = sqlite3.Row
    return conn


def inspect_sqlite(db_path: str | Path, sample_rows: int = 5) -> Dict[str, Any]:
    path = Path(db_path)
    report: Dict[str, Any] = {"path": str(path), "status": "ok", "sha256": None, "size_bytes": None, "sqlite_version": sqlite3.sqlite_version, "integrity_check": None, "tables": [], "views": [], "broken_views": [], "metadata_tables_preview": {}, "type_affinity_anomalies": [], "warnings": [], "error": None}
    try:
        conn = _open_ro(path)
        report["size_bytes"], report["sha256"] = path.stat().st_size, sha256_file(path)
        if Path(f"{path}-wal").exists():
            report["warnings"].append("Sibling -wal detected; opened read-only.")
    except Exception as exc:
        report.update({"status": "failed", "error": f"{type(exc).__name__}: {exc}"})
        report["warnings"].append(f"Cannot open SQLite '{path}': {report['error']}.")
        return report

    try:
        cur = conn.cursor()
        try:
            ic = [str(r[0]) for r in cur.execute("PRAGMA quick_check(5)").fetchall() if r]
            report["integrity_check"] = "ok" if ic == ["ok"] else "; ".join(ic)
        except Exception as exc:
            report["integrity_check"] = f"error: {exc}"

        objs = cur.execute("SELECT type, name, sql FROM sqlite_master WHERE type IN ('table', 'view') AND name NOT LIKE 'sqlite_%' ORDER BY type, name").fetchall()
        for obj in objs:
            otype, name, ddl = obj["type"], obj["name"], obj["sql"]
            qn = _q(name)
            try:
                rcnt = int(cur.execute(f"SELECT COUNT(*) FROM {qn}").fetchone()[0])
                cinfo = cur.execute(f"PRAGMA table_info({qn})").fetchall()
            except Exception as exc:
                report["warnings"].append(f"Failed inspecting {otype} '{name}': {exc}")
                if otype == "view":
                    report["broken_views"].append({"name": name, "ddl": ddl, "error": str(exc)})
                    report["views"].append({"name": name, "row_count": -1, "status": "broken", "ddl": ddl, "error": str(exc), "columns": [], "foreign_keys": [], "sample_rows": []})
                    continue
                rcnt, cinfo = -1, []

            fks = cur.execute(f"PRAGMA foreign_key_list({qn})").fetchall() if otype == "table" else []
            columns: List[Dict[str, Any]] = []
            for c in cinfo:
                cname, dtype = c["name"], c["type"] or ""
                qc = _q(cname)
                sc_map = {str(sc): int(cnt) for sc, cnt in cur.execute(f"SELECT typeof({qc}), COUNT(*) FROM {qn} GROUP BY typeof({qc})").fetchall()}
                non_null = {k for k in sc_map if k != "null"}
                is_num = any(tok in dtype.upper() for tok in ("INT", "REAL", "FLOA", "DOUB", "NUM", "DEC"))
                if (is_num and ("text" in non_null or "blob" in non_null)) or (len(non_null) > 1 and not (non_null <= {"integer", "real"})):
                    report["type_affinity_anomalies"].append({"table": name, "column": cname, "declared_type": dtype, "storage_classes": sc_map})
                columns.append({"cid": int(c["cid"]), "name": cname, "declared_type": dtype, "notnull": bool(c["notnull"]), "default_value": c["dflt_value"], "primary_key": int(c["pk"]), "storage_classes": sc_map, "null_count": sc_map.get("null", 0)})

            sample = [{k: r[k] for k in r.keys()} for r in cur.execute(f"SELECT * FROM {qn} LIMIT {int(sample_rows)}").fetchall()] if (sample_rows > 0 and rcnt > 0) else []
            fk_list = [{"id": int(fk["id"]), "from": fk["from"], "to_table": fk["table"], "to_column": fk["to"]} for fk in fks]
            (report["tables"] if otype == "table" else report["views"]).append({"name": name, "row_count": rcnt, "ddl": ddl, "columns": columns, "foreign_keys": fk_list, "sample_rows": sample})
            if any(tok in name.lower() for tok in ("dict", "meta", "unit", "schema", "variable", "column", "codebook", "info")) and 0 < rcnt <= 200:
                report["metadata_tables_preview"][name] = [{k: r[k] for k in r.keys()} for r in cur.execute(f"SELECT * FROM {qn}").fetchall()]
    except Exception as exc:
        report["status"], report["error"] = "failed", f"{type(exc).__name__}: {exc}"
    finally:
        conn.close()
    return report


def execute_audited_query(db_path: str | Path, sql: str, out_csv: Optional[str | Path] = None, params: Optional[Sequence[Any]] = None) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
    path, t0 = Path(db_path), time.perf_counter()
    audit: Dict[str, Any] = {"db_path": str(path), "db_sha256": None, "sql": sql.strip(), "params": list(params or []), "status": "ok", "row_count": 0, "columns": [], "elapsed_ms": 0.0, "exported_csv": None, "exported_csv_sha256": None, "error": None, "warnings": []}
    if not _READONLY_SQL_START.match(sql) or _MUTATING_SQL.search(sql):
        audit.update({"status": "rejected", "error": "Only read-only SELECT/WITH/PRAGMA allowed.", "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 3)})
        return [], audit

    conn: Optional[sqlite3.Connection] = None
    rows: List[Dict[str, Any]] = []
    try:
        conn = _open_ro(path)
        audit["db_sha256"] = sha256_file(path)
        cur = conn.cursor()
        cur.execute(sql, tuple(params)) if params is not None else cur.execute(sql)
        fetched = cur.fetchall()
        cols = [d[0] for d in cur.description] if cur.description else []
        rows = [{col: r[i] for i, col in enumerate(cols)} for r in fetched]
        audit["columns"], audit["row_count"] = cols, len(rows)
        if not rows:
            audit["status"] = "empty"
            audit["warnings"].append("Query returned 0 rows.")
        if out_csv is not None and cols:
            op = Path(out_csv)
            op.parent.mkdir(parents=True, exist_ok=True)
            with op.open("w", encoding="utf-8", newline="") as f:
                w = csv.DictWriter(f, fieldnames=cols, lineterminator="\n")
                w.writeheader()
                for row in rows:
                    w.writerow({c: ("" if row[c] is None else row[c]) for c in cols})
            audit["exported_csv"], audit["exported_csv_sha256"] = str(op), sha256_file(op)
    except Exception as exc:
        audit["status"], audit["error"], rows = "failed", f"{type(exc).__name__}: {exc}", []
    finally:
        if conn is not None:
            conn.close()
        audit["elapsed_ms"] = round((time.perf_counter() - t0) * 1000.0, 3)
    return rows, audit


def extract_units_from_metadata_tables(inspect_report: Dict[str, Any]) -> Dict[str, Dict[str, Any]]:
    extracted: Dict[str, Dict[str, Any]] = {}
    for tbl_name, rows in inspect_report.get("metadata_tables_preview", {}).items():
        if not rows:
            continue
        low_map = {k.lower(): k for k in rows[0].keys()}
        fk = next((low_map[k] for k in ("column_name", "field_name", "variable", "field", "column", "name") if k in low_map), None)
        uk = next((low_map[k] for k in ("unit", "units", "measurement_unit", "uom") if k in low_map), None)
        dk = next((low_map[k] for k in ("description", "meaning", "definition", "label", "notes") if k in low_map), None)
        if not fk:
            continue
        for r in rows:
            fn = str(r.get(fk, "")).strip()
            if fn:
                entry: Dict[str, Any] = {"source": f"sqlite:{tbl_name}"}
                if uk and r.get(uk) not in (None, ""):
                    entry["unit"] = str(r[uk]).strip()
                if dk and r.get(dk) not in (None, ""):
                    entry["description"] = str(r[dk]).strip()
                extracted[fn] = entry
    return extracted
