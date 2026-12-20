"""Read-only SQLite database schema/type-affinity auditor and query runner.

Guards against SQLite's dynamic typing pitfalls (e.g., strings silently stored
in REAL/INTEGER columns), inspects foreign keys and metadata/unit tables, and
logs every executed SQL query with honest failure diagnostics.
"""

from __future__ import annotations

import csv
import hashlib
import json
import os
import re
import sqlite3
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _quote_ident(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def _open_readonly(db_path: Path) -> sqlite3.Connection:
    if not db_path.exists():
        raise FileNotFoundError(f"SQLite database not found: {db_path}")
    if db_path.stat().st_size == 0:
        raise sqlite3.DatabaseError(f"SQLite file is empty (0 bytes): {db_path}")
    uri = f"file:{db_path.resolve().as_posix()}?mode=ro"
    conn = sqlite3.connect(uri, uri=True)
    conn.execute("PRAGMA query_only = ON")
    conn.row_factory = sqlite3.Row
    return conn


def _is_declared_numeric(decl_type: str) -> bool:
    up = (decl_type or "").upper()
    return any(tok in up for tok in ("INT", "REAL", "FLOA", "DOUB", "NUM", "DEC"))


def _looks_like_metadata_table(name: str) -> bool:
    low = name.lower()
    return any(
        tok in low
        for tok in ("dict", "meta", "unit", "schema", "variable", "column", "codebook", "info")
    )


def inspect_sqlite(db_path: str | Path, sample_rows: int = 5) -> Dict[str, Any]:
    """Perform comprehensive read-only schema, storage-class, and FK audit."""
    path = Path(db_path)
    report: Dict[str, Any] = {
        "path": str(path),
        "status": "ok",
        "sha256": None,
        "size_bytes": None,
        "sqlite_version": sqlite3.sqlite_version,
        "tables": [],
        "views": [],
        "metadata_tables_preview": {},
        "type_affinity_anomalies": [],
        "warnings": [],
        "error": None,
    }
    try:
        if not path.exists():
            raise FileNotFoundError(f"SQLite database not found: {path}")
        report["size_bytes"] = path.stat().st_size
        report["sha256"] = sha256_file(path)
        conn = _open_readonly(path)
    except Exception as exc:
        report["status"] = "failed"
        report["error"] = f"{type(exc).__name__}: {exc}"
        report["warnings"].append(
            f"Unable to open SQLite database '{path}': {report['error']}. "
            "Do not fabricate table contents; report database unavailability honestly."
        )
        return report

    try:
        cur = conn.cursor()
        cur.execute(
            "SELECT type, name, sql FROM sqlite_master "
            "WHERE type IN ('table', 'view') AND name NOT LIKE 'sqlite_%' "
            "ORDER BY type, name"
        )
        objects = cur.fetchall()
        if not objects:
            report["warnings"].append("SQLite database contains no user tables or views.")

        for obj in objects:
            obj_type = obj["type"]
            name = obj["name"]
            ddl = obj["sql"]
            qname = _quote_ident(name)
            try:
                row_count = int(cur.execute(f"SELECT COUNT(*) FROM {qname}").fetchone()[0])
            except Exception as exc:
                report["warnings"].append(f"Failed counting rows in {obj_type} '{name}': {exc}")
                row_count = -1

            cols_info = cur.execute(f"PRAGMA table_info({qname})").fetchall()
            fks_info = (
                cur.execute(f"PRAGMA foreign_key_list({qname})").fetchall()
                if obj_type == "table"
                else []
            )
            columns: List[Dict[str, Any]] = []
            for c in cols_info:
                col_name = c["name"]
                decl_type = c["type"] or ""
                qcol = _quote_ident(col_name)
                storage_classes: Dict[str, int] = {}
                try:
                    for sc, cnt in cur.execute(
                        f"SELECT typeof({qcol}), COUNT(*) FROM {qname} GROUP BY typeof({qcol})"
                    ).fetchall():
                        storage_classes[str(sc)] = int(cnt)
                except Exception as exc:
                    storage_classes["error"] = -1
                    report["warnings"].append(
                        f"Failed typeof audit on {name}.{col_name}: {exc}"
                    )

                non_null_classes = {k: v for k, v in storage_classes.items() if k != "null"}
                anomaly = None
                if _is_declared_numeric(decl_type) and ("text" in non_null_classes or "blob" in non_null_classes):
                    anomaly = {
                        "table": name,
                        "column": col_name,
                        "declared_type": decl_type,
                        "storage_classes": storage_classes,
                        "issue": "Numeric-declared column contains text/blob storage values (SQLite dynamic typing).",
                    }
                    report["type_affinity_anomalies"].append(anomaly)
                elif len(non_null_classes) > 1 and not (
                    set(non_null_classes.keys()) <= {"integer", "real"}
                ):
                    anomaly = {
                        "table": name,
                        "column": col_name,
                        "declared_type": decl_type,
                        "storage_classes": storage_classes,
                        "issue": "Column contains mixed non-null SQLite storage classes.",
                    }
                    report["type_affinity_anomalies"].append(anomaly)

                columns.append(
                    {
                        "cid": int(c["cid"]),
                        "name": col_name,
                        "declared_type": decl_type,
                        "notnull": bool(c["notnull"]),
                        "default_value": c["dflt_value"],
                        "primary_key": int(c["pk"]),
                        "storage_classes": storage_classes,
                        "null_count": storage_classes.get("null", 0),
                    }
                )

            sample: List[Dict[str, Any]] = []
            if sample_rows > 0 and row_count != 0:
                try:
                    for r in cur.execute(f"SELECT * FROM {qname} LIMIT {int(sample_rows)}").fetchall():
                        sample.append({k: r[k] for k in r.keys()})
                except Exception as exc:
                    report["warnings"].append(f"Failed sampling {name}: {exc}")

            entry = {
                "name": name,
                "row_count": row_count,
                "ddl": ddl,
                "columns": columns,
                "foreign_keys": [
                    {
                        "id": int(fk["id"]),
                        "from": fk["from"],
                        "to_table": fk["table"],
                        "to_column": fk["to"],
                    }
                    for fk in fks_info
                ],
                "sample_rows": sample,
            }
            if obj_type == "table":
                report["tables"].append(entry)
            else:
                report["views"].append(entry)

            if _looks_like_metadata_table(name) and row_count > 0 and row_count <= 200:
                try:
                    rows_all = [
                        {k: r[k] for k in r.keys()}
                        for r in cur.execute(f"SELECT * FROM {qname}").fetchall()
                    ]
                    report["metadata_tables_preview"][name] = rows_all
                except Exception:
                    pass
    except Exception as exc:
        report["status"] = "failed"
        report["error"] = f"{type(exc).__name__}: {exc}"
    finally:
        conn.close()

    return report


_READONLY_SQL_START = re.compile(r"^\s*(SELECT|WITH|PRAGMA|EXPLAIN)\b", re.IGNORECASE)
_MUTATING_SQL = re.compile(
    r"\b(INSERT|UPDATE|DELETE|DROP|ALTER|CREATE|REPLACE|ATTACH|DETACH|VACUUM|REINDEX)\b",
    re.IGNORECASE,
)


def execute_audited_query(
    db_path: str | Path,
    sql: str,
    out_csv: Optional[str | Path] = None,
    params: Optional[Sequence[Any]] = None,
) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
    """Execute a read-only SQL query and return (rows, audit_record).

    Never raises on SQL/DB errors; returns an empty list with honest failure
    details in ``audit_record`` so the pipeline can document failed queries
    transparently without fabricating data.
    """
    path = Path(db_path)
    t0 = time.perf_counter()
    audit: Dict[str, Any] = {
        "db_path": str(path),
        "db_sha256": None,
        "sql": sql.strip(),
        "params": list(params) if params is not None else [],
        "status": "ok",
        "row_count": 0,
        "columns": [],
        "elapsed_ms": 0.0,
        "exported_csv": None,
        "exported_csv_sha256": None,
        "error": None,
        "warnings": [],
    }
    if not _READONLY_SQL_START.match(sql) or _MUTATING_SQL.search(sql):
        audit["status"] = "rejected"
        audit["error"] = "Only read-only SELECT/WITH/PRAGMA queries are permitted."
        audit["elapsed_ms"] = round((time.perf_counter() - t0) * 1000.0, 3)
        return [], audit

    conn: Optional[sqlite3.Connection] = None
    try:
        if path.exists():
            audit["db_sha256"] = sha256_file(path)
        conn = _open_readonly(path)
        cur = conn.cursor()
        if params is not None:
            cur.execute(sql, tuple(params))
        else:
            cur.execute(sql)
        fetched = cur.fetchall()
        cols = [d[0] for d in cur.description] if cur.description else []
        rows = [{col: r[idx] for idx, col in enumerate(cols)} for r in fetched]
        audit["columns"] = cols
        audit["row_count"] = len(rows)
        if len(rows) == 0:
            audit["status"] = "empty"
            audit["warnings"].append("Query succeeded but returned 0 rows.")
        if out_csv is not None and cols:
            out_path = Path(out_csv)
            out_path.parent.mkdir(parents=True, exist_ok=True)
            with out_path.open("w", encoding="utf-8", newline="") as f:
                writer = csv.DictWriter(f, fieldnames=cols)
                writer.writeheader()
                for row in rows:
                    writer.writerow({c: ("" if row[c] is None else row[c]) for c in cols})
            audit["exported_csv"] = str(out_path)
            audit["exported_csv_sha256"] = sha256_file(out_path)
    except Exception as exc:
        audit["status"] = "failed"
        audit["error"] = f"{type(exc).__name__}: {exc}"
        rows = []
    finally:
        if conn is not None:
            conn.close()
        audit["elapsed_ms"] = round((time.perf_counter() - t0) * 1000.0, 3)

    return rows, audit


def extract_units_from_metadata_tables(inspect_report: Dict[str, Any]) -> Dict[str, Dict[str, Any]]:
    """Heuristically extract field unit/description entries from SQLite metadata tables."""
    extracted: Dict[str, Dict[str, Any]] = {}
    for tbl_name, rows in inspect_report.get("metadata_tables_preview", {}).items():
        if not rows:
            continue
        keys = list(rows[0].keys())
        low_map = {k.lower(): k for k in keys}
        field_key = next(
            (low_map[k] for k in ("column_name", "field_name", "variable", "field", "column", "name") if k in low_map),
            None,
        )
        unit_key = next(
            (low_map[k] for k in ("unit", "units", "measurement_unit", "uom") if k in low_map),
            None,
        )
        desc_key = next(
            (low_map[k] for k in ("description", "meaning", "definition", "label", "notes") if k in low_map),
            None,
        )
        if not field_key:
            continue
        for r in rows:
            fname = str(r.get(field_key, "")).strip()
            if not fname:
                continue
            entry: Dict[str, Any] = {"source": f"sqlite:{tbl_name}"}
            if unit_key and r.get(unit_key) not in (None, ""):
                entry["unit"] = str(r[unit_key]).strip()
            if desc_key and r.get(desc_key) not in (None, ""):
                entry["description"] = str(r[desc_key]).strip()
            extracted[fname] = entry
    return extracted
