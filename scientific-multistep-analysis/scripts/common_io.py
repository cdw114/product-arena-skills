#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
common_io.py — Shared I/O, encoding-safe tabular/SQLite loaders, Harbor
output_contract parser, SHA-256 provenance helpers, secret scanner, and
checkpoint / result.json utilities for scientific-multistep-analysis.

Python 3.9+ stdlib only. No network calls.
"""
from __future__ import annotations

import csv
import datetime as _dt
import hashlib
import json
import math
import os
import re
import sqlite3
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

_METADATA_KEYS = {
    "$schema", "$id", "$defs", "definitions", "type", "properties",
    "required", "fields", "description", "title", "additionalProperties",
    "artifacts", "output_files", "files",
}
_FILE_TYPES = {
    "file", "path", "file-path", "filepath", "artifact",
    "image", "image_path", "figure", "report", "table", "csv", "json", "code",
}

_SECRET_PATTERNS = [
    re.compile(r"\bsk-[A-Za-z0-9_\-]{16,}\b"),
    re.compile(r"\basp_[A-Za-z0-9_\-]{16,}\b"),
    re.compile(r"\bhht_[A-Za-z0-9_\-]{16,}\b"),
    re.compile(r"\bAIza[0-9A-Za-z_\-]{25,}\b"),
    re.compile(r"\bghp_[0-9A-Za-z]{20,}\b"),
    re.compile(r"\bgithub_pat_[0-9A-Za-z_]{20,}\b"),
    re.compile(r"Bearer\s+[A-Za-z0-9._\-]{20,}", re.IGNORECASE),
]

DEFAULT_MISSING_TOKENS = {
    "", "na", "n/a", "nan", "null", "none", "nil", "missing",
    "?", "-", "--", "n.a.", "#n/a", "#na", "#null!", "inf", "-inf",
}

ENCODING_CASCADE = ("utf-8-sig", "utf-8", "gb18030", "latin-1")


def utc_now_iso() -> str:
    return _dt.datetime.now(_dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def sha256_file(path: str | Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def scan_for_secrets(text: str) -> List[str]:
    hits: List[str] = []
    for pat in _SECRET_PATTERNS:
        if pat.search(text or ""):
            hits.append(pat.pattern)
    return hits


def read_text_with_fallback(path: str | Path) -> Tuple[str, str, List[Dict[str, Any]]]:
    """Read a text file through an explicit encoding cascade without silent corruption."""
    p = Path(path)
    raw = p.read_bytes()
    warnings: List[Dict[str, Any]] = []
    for idx, enc in enumerate(ENCODING_CASCADE):
        try:
            text = raw.decode(enc)
            if idx > 0 and enc != "utf-8":
                warnings.append({
                    "code": "ENCODING_FALLBACK",
                    "file": str(p),
                    "encoding_used": enc,
                    "message": f"Decoded {p.name} using fallback encoding '{enc}' instead of UTF-8.",
                })
            return text, enc, warnings
        except UnicodeDecodeError:
            continue
    text = raw.decode("utf-8", errors="replace")
    warnings.append({
        "code": "ENCODING_LOSSY_REPLACE",
        "file": str(p),
        "encoding_used": "utf-8(replace)",
        "message": f"Decoded {p.name} with replacement characters due to invalid byte sequences.",
    })
    return text, "utf-8-replace", warnings


def read_json(path: str | Path) -> Any:
    text, _, _ = read_text_with_fallback(path)
    return json.loads(text)


def sanitize_json_value(obj: Any) -> Any:
    """Ensure NaN/Inf floats never produce non-standard JSON."""
    if isinstance(obj, float):
        if math.isnan(obj) or math.isinf(obj):
            return None
        return obj
    if isinstance(obj, dict):
        return {str(k): sanitize_json_value(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [sanitize_json_value(v) for v in obj]
    return obj


def write_json(path: str | Path, data: Any) -> None:
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    clean = sanitize_json_value(data)
    with open(p, "w", encoding="utf-8", newline="\n") as f:
        json.dump(clean, f, ensure_ascii=False, indent=2)
        f.write("\n")


def write_text(path: str | Path, text: str) -> None:
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    with open(p, "w", encoding="utf-8", newline="\n") as f:
        f.write(text)


def normalize_col_name(name: str) -> str:
    """Canonical snake_case normalization for fuzzy column alignment."""
    s = (name or "").strip().lower()
    s = re.sub(r"\([^)]*\)", "", s)  # strip parenthetical units for matching key
    s = re.sub(r"[^a-z0-9\u4e00-\u9fff]+", "_", s)
    s = re.sub(r"_+", "_", s).strip("_")
    return s


def extract_unit_from_header(name: str) -> Optional[str]:
    """Extract parenthetical or bracketed unit annotation from a column header if present."""
    m = re.search(r"[\(\[（]([^()\[\]（）]{1,32})[\)\]）]\s*$", (name or "").strip())
    if m:
        candidate = m.group(1).strip()
        if candidate and not candidate.isdigit():
            return candidate
    return None


def is_missing_value(val: Any, missing_tokens: Optional[Iterable[str]] = None) -> bool:
    if val is None:
        return True
    if isinstance(val, float) and (math.isnan(val) or math.isinf(val)):
        return True
    if isinstance(val, str):
        toks = DEFAULT_MISSING_TOKENS if missing_tokens is None else set(missing_tokens)
        return val.strip().lower() in toks
    return False


def try_parse_float(val: Any, missing_tokens: Optional[Iterable[str]] = None) -> Tuple[Optional[float], bool]:
    """
    Attempt strict numeric parsing.
    Returns (float_value_or_None, was_numeric_or_missing_ok).
    Handles thousands separators like '1,234.5' and leading/trailing spaces,
    but flags censored strings like '<0.01' or text as non-numeric.
    """
    if is_missing_value(val, missing_tokens):
        return None, True
    if isinstance(val, bool):
        return None, False
    if isinstance(val, (int, float)):
        f = float(val)
        if math.isnan(f) or math.isinf(f):
            return None, True
        return f, True
    s = str(val).strip()
    if not s:
        return None, True
    # Remove standard thousands commas only when pattern matches grouped digits
    s_clean = re.sub(r"(?<=\d),(?=\d{3}(?:\D|$))", "", s)
    try:
        f = float(s_clean)
        if math.isnan(f) or math.isinf(f):
            return None, True
        return f, True
    except ValueError:
        return None, False


def sniff_delimiter(sample_lines: Sequence[str], suffix: str = ".csv") -> str:
    if suffix.lower() in (".tsv", ".tab"):
        return "\t"
    sample = "\n".join(sample_lines[:20])
    if not sample.strip():
        return ","
    try:
        dialect = csv.Sniffer().sniff(sample, delimiters=",\t;|")
        return dialect.delimiter
    except csv.Error:
        counts = {d: sample.count(d) for d in (",", "\t", ";", "|")}
        best = max(counts, key=lambda k: counts[k])
        return best if counts[best] > 0 else ","


def load_tabular_file(
    path: str | Path,
    delimiter: Optional[str] = None,
    sheet_or_table: Optional[str] = None,
) -> Dict[str, Any]:
    """
    Universal safe loader for CSV, TSV, JSON (list-of-dicts / dict-of-lists /
    table wrapper), JSONL, and SQLite tables.

    Returns dict:
      {
        "source_path": str,
        "source_type": "csv"|"tsv"|"json"|"jsonl"|"sqlite",
        "table_name": str|None,
        "sha256": str,
        "encoding": str,
        "delimiter": str|None,
        "columns": List[str],
        "rows": List[Dict[str, Any]],
        "raw_row_count": int,
        "warnings": List[Dict[str, Any]],
        "exceptions": List[Dict[str, Any]],
      }
    """
    p = Path(path)
    out: Dict[str, Any] = {
        "source_path": str(p),
        "source_type": "unknown",
        "table_name": sheet_or_table,
        "sha256": None,
        "encoding": None,
        "delimiter": delimiter,
        "columns": [],
        "rows": [],
        "raw_row_count": 0,
        "warnings": [],
        "exceptions": [],
    }
    if not p.exists():
        out["exceptions"].append({
            "code": "FILE_NOT_FOUND",
            "file": str(p),
            "message": f"Input file does not exist: {p}",
        })
        return out
    try:
        out["sha256"] = sha256_file(p)
    except PermissionError as exc:
        out["exceptions"].append({
            "code": "PERMISSION_DENIED",
            "file": str(p),
            "message": str(exc),
        })
        return out

    suffix = p.suffix.lower()

    # SQLite detection by extension or magic header
    is_sqlite = suffix in (".db", ".sqlite", ".sqlite3")
    if not is_sqlite:
        try:
            with open(p, "rb") as f:
                header = f.read(16)
            if header == b"SQLite format 3\x00":
                is_sqlite = True
        except OSError:
            pass

    if is_sqlite:
        out["source_type"] = "sqlite"
        return _load_sqlite_table(p, sheet_or_table, out)

    if suffix in (".json", ".jsonl", ".ndjson"):
        text, enc, warns = read_text_with_fallback(p)
        out["encoding"] = enc
        out["warnings"].extend(warns)
        if not text.strip():
            out["source_type"] = "json"
            out["exceptions"].append({
                "code": "EMPTY_FILE",
                "file": str(p),
                "message": f"File is empty: {p.name}",
            })
            return out
        if suffix in (".jsonl", ".ndjson"):
            out["source_type"] = "jsonl"
            rows: List[Dict[str, Any]] = []
            cols: List[str] = []
            for lineno, line in enumerate(text.splitlines(), 1):
                s = line.strip()
                if not s:
                    continue
                try:
                    rec = json.loads(s)
                except json.JSONDecodeError as exc:
                    out["exceptions"].append({
                        "code": "MALFORMED_JSONL_ROW",
                        "file": str(p),
                        "line": lineno,
                        "message": str(exc),
                    })
                    continue
                if isinstance(rec, dict):
                    rows.append(rec)
                    for k in rec.keys():
                        if str(k) not in cols:
                            cols.append(str(k))
            out["columns"] = cols
            out["rows"] = rows
            out["raw_row_count"] = len(rows)
            if len(rows) == 0:
                out["warnings"].append({
                    "code": "EMPTY_TABLE",
                    "file": str(p),
                    "message": "JSONL loaded with 0 valid record rows.",
                })
            return out
        else:
            out["source_type"] = "json"
            try:
                payload = json.loads(text)
            except json.JSONDecodeError as exc:
                out["exceptions"].append({
                    "code": "MALFORMED_JSON",
                    "file": str(p),
                    "message": str(exc),
                })
                return out
            rows_parsed, cols_parsed = _extract_rows_from_json(payload, sheet_or_table)
            out["columns"] = cols_parsed
            out["rows"] = rows_parsed
            out["raw_row_count"] = len(rows_parsed)
            if len(rows_parsed) == 0:
                out["warnings"].append({
                    "code": "EMPTY_TABLE",
                    "file": str(p),
                    "message": "JSON payload contained 0 tabular rows.",
                })
            return out

    # Delimited text (CSV / TSV / TXT / DATA)
    out["source_type"] = "tsv" if suffix in (".tsv", ".tab") else "csv"
    text, enc, warns = read_text_with_fallback(p)
    out["encoding"] = enc
    out["warnings"].extend(warns)
    lines = [ln for ln in text.splitlines() if ln.strip() != ""]
    if not lines:
        out["exceptions"].append({
            "code": "EMPTY_TABLE",
            "file": str(p),
            "message": f"Delimited file has 0 non-empty lines: {p.name}",
        })
        return out

    delim = delimiter or sniff_delimiter(lines, suffix)
    out["delimiter"] = delim

    reader = csv.reader(lines, delimiter=delim)
    raw_rows = list(reader)
    if not raw_rows:
        out["exceptions"].append({
            "code": "EMPTY_TABLE",
            "file": str(p),
            "message": f"CSV reader yielded 0 rows for {p.name}",
        })
        return out

    raw_header = [c.strip() for c in raw_rows[0]]
    # Deduplicate duplicate column names explicitly and warn
    seen: Dict[str, int] = {}
    columns: List[str] = []
    for idx, col in enumerate(raw_header):
        cname = col if col else f"unnamed_col_{idx}"
        if cname in seen:
            seen[cname] += 1
            dedup_name = f"{cname}__dup{seen[cname]}"
            out["warnings"].append({
                "code": "DUPLICATE_HEADER",
                "file": str(p),
                "original_column": cname,
                "renamed_column": dedup_name,
                "message": f"Duplicate column header '{cname}' disambiguated to '{dedup_name}'.",
            })
            columns.append(dedup_name)
        else:
            seen[cname] = 1
            columns.append(cname)

    records: List[Dict[str, Any]] = []
    ragged_rows = 0
    for row_idx, vals in enumerate(raw_rows[1:], start=2):
        if len(vals) != len(columns):
            ragged_rows += 1
        rec: Dict[str, Any] = {}
        for i, cname in enumerate(columns):
            rec[cname] = vals[i].strip() if i < len(vals) else None
        if len(vals) > len(columns):
            rec["_extra_fields"] = vals[len(columns):]
        records.append(rec)

    if ragged_rows > 0:
        out["warnings"].append({
            "code": "RAGGED_ROW_WIDTH",
            "file": str(p),
            "affected_rows": ragged_rows,
            "message": f"{ragged_rows} row(s) had column count different from header ({len(columns)}).",
        })

    out["columns"] = columns
    out["rows"] = records
    out["raw_row_count"] = len(records)
    if len(records) == 0:
        out["warnings"].append({
            "code": "EMPTY_TABLE",
            "file": str(p),
            "message": f"Header found ({len(columns)} columns) but 0 data rows in {p.name}.",
        })
    return out


def _extract_rows_from_json(
    payload: Any, table_key: Optional[str] = None
) -> Tuple[List[Dict[str, Any]], List[str]]:
    if isinstance(payload, list):
        rows = [r for r in payload if isinstance(r, dict)]
        cols: List[str] = []
        for r in rows:
            for k in r.keys():
                ks = str(k)
                if ks not in cols:
                    cols.append(ks)
        return rows, cols
    if isinstance(payload, dict):
        if table_key and table_key in payload:
            return _extract_rows_from_json(payload[table_key], None)
        for wrapper in ("rows", "data", "records", "items"):
            if wrapper in payload and isinstance(payload[wrapper], list):
                return _extract_rows_from_json(payload[wrapper], None)
        # Columnar dict-of-lists
        if payload and all(isinstance(v, list) for v in payload.values()):
            cols = [str(k) for k in payload.keys()]
            n = max((len(v) for v in payload.values()), default=0)
            rows = []
            for i in range(n):
                rows.append({
                    str(k): (v[i] if i < len(v) else None)
                    for k, v in payload.items()
                })
            return rows, cols
    return [], []


def open_sqlite_readonly(path: str | Path) -> sqlite3.Connection:
    p = Path(path).resolve()
    uri = p.as_uri() + "?mode=ro"
    return sqlite3.connect(uri, uri=True)


def list_sqlite_objects(path: str | Path) -> Dict[str, Any]:
    """Inspect SQLite schema (tables, views, indexes, PRAGMA metadata) in read-only mode."""
    info: Dict[str, Any] = {
        "database": str(path),
        "tables": {},
        "views": {},
        "indexes": [],
        "exceptions": [],
    }
    try:
        conn = open_sqlite_readonly(path)
    except sqlite3.Error as exc:
        info["exceptions"].append({
            "code": "SQLITE_CONNECT_ERROR",
            "file": str(path),
            "message": str(exc),
        })
        return info

    try:
        cur = conn.cursor()
        cur.execute(
            "SELECT type, name, tbl_name, sql FROM sqlite_master "
            "WHERE name NOT LIKE 'sqlite_%' ORDER BY type, name"
        )
        objs = cur.fetchall()
        for obj_type, name, tbl_name, ddl in objs:
            if obj_type == "index":
                info["indexes"].append({"name": name, "table": tbl_name, "sql": ddl})
            elif obj_type in ("table", "view"):
                qname = '"' + name.replace('"', '""') + '"'
                try:
                    cur.execute(f"PRAGMA table_info({qname})")
                    cols_meta = [
                        {
                            "cid": r[0],
                            "name": r[1],
                            "type": r[2],
                            "notnull": bool(r[3]),
                            "default": r[4],
                            "pk": int(r[5]),
                        }
                        for r in cur.fetchall()
                    ]
                    cur.execute(f"PRAGMA foreign_key_list({qname})")
                    fks = [
                        {
                            "id": r[0],
                            "seq": r[1],
                            "ref_table": r[2],
                            "from_col": r[3],
                            "to_col": r[4],
                        }
                        for r in cur.fetchall()
                    ]
                    cur.execute(f"SELECT COUNT(*) FROM {qname}")
                    row_count = int(cur.fetchone()[0])
                    entry = {
                        "name": name,
                        "row_count": row_count,
                        "columns": cols_meta,
                        "primary_keys": [c["name"] for c in cols_meta if c["pk"] > 0],
                        "foreign_keys": fks,
                        "ddl": ddl,
                    }
                    if obj_type == "table":
                        info["tables"][name] = entry
                    else:
                        info["views"][name] = entry
                except sqlite3.Error as exc:
                    info["exceptions"].append({
                        "code": "SQLITE_OBJECT_INSPECT_ERROR",
                        "object": name,
                        "message": str(exc),
                    })
    except sqlite3.Error as exc:
        info["exceptions"].append({
            "code": "SQLITE_SCHEMA_ERROR",
            "file": str(path),
            "message": str(exc),
        })
    finally:
        conn.close()
    return info


def _load_sqlite_table(
    p: Path, table_name: Optional[str], out: Dict[str, Any]
) -> Dict[str, Any]:
    schema = list_sqlite_objects(p)
    if schema["exceptions"]:
        out["exceptions"].extend(schema["exceptions"])
        return out
    all_names = list(schema["tables"].keys()) + list(schema["views"].keys())
    if not all_names:
        out["exceptions"].append({
            "code": "EMPTY_DATABASE",
            "file": str(p),
            "message": f"SQLite database contains no user tables or views: {p.name}",
        })
        return out
    target = table_name or all_names[0]
    if target not in all_names:
        out["exceptions"].append({
            "code": "SQLITE_TABLE_NOT_FOUND",
            "file": str(p),
            "requested_table": target,
            "available_tables": all_names,
            "message": f"Table '{target}' not found in {p.name}; available: {all_names}",
        })
        return out
    out["table_name"] = target
    conn = open_sqlite_readonly(p)
    try:
        qname = '"' + target.replace('"', '""') + '"'
        cur = conn.execute(f"SELECT * FROM {qname}")
        cols = [d[0] for d in cur.description or []]
        rows = [dict(zip(cols, rec)) for rec in cur.fetchall()]
        out["columns"] = cols
        out["rows"] = rows
        out["raw_row_count"] = len(rows)
        if len(rows) == 0:
            out["warnings"].append({
                "code": "EMPTY_TABLE",
                "file": str(p),
                "table": target,
                "message": f"SQLite table '{target}' contains 0 rows.",
            })
    except sqlite3.Error as exc:
        out["exceptions"].append({
            "code": "SQL_QUERY_ERROR",
            "file": str(p),
            "table": target,
            "message": str(exc),
        })
    finally:
        conn.close()
    return out


def write_csv_rows(
    path: str | Path,
    columns: Sequence[str],
    rows: Sequence[Dict[str, Any]],
) -> None:
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    with open(p, "w", encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=list(columns), extrasaction="ignore")
        writer.writeheader()
        for r in rows:
            writer.writerow({
                c: ("" if r.get(c) is None else r.get(c))
                for c in columns
            })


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


def parse_output_contract(
    case: Dict[str, Any]
) -> Tuple[Dict[str, Dict[str, Any]], List[str], bool]:
    """
    Parse Harbor case.json output_contract into:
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

    dedup_artifacts: List[str] = []
    for a in req_artifacts:
        if a not in dedup_artifacts:
            dedup_artifacts.append(a)
    return specs, dedup_artifacts, additional_allowed


def default_value_for_spec(spec: Dict[str, Any]) -> Any:
    t = str(spec.get("type", "")).lower().strip()
    if t == "array":
        return []
    if t == "object":
        return {}
    if t == "boolean":
        return False
    if t in ("integer", "number"):
        return None
    return ""


def detect_python_capabilities() -> Dict[str, Optional[str]]:
    """Detect installed scientific Python libraries without crashing."""
    caps: Dict[str, Optional[str]] = {}
    for mod in (
        "numpy", "pandas", "scipy", "matplotlib",
        "statsmodels", "sklearn", "seaborn", "sqlite3", "openpyxl", "yaml",
    ):
        try:
            m = __import__(mod)
            caps[mod] = str(getattr(m, "__version__", getattr(m, "sqlite_version", "stdlib")))
        except Exception:
            caps[mod] = None
    return caps
