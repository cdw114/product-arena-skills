#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
common_io.py — Shared I/O, encoding-safe tabular/SQLite loaders, Harbor
output_contract parser, SHA-256 provenance helpers, secret scanner, and
checkpoint / result.json utilities for scientific-multistep-analysis.

Python 3.9+ stdlib only. No network calls.
"""
from __future__ import annotations

import atexit
import csv
import datetime as _dt
import hashlib
import json
import math
import os
import posixpath
import re
import shutil
import sqlite3
import tempfile
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

_METADATA_KEYS = {
    "$schema", "$id", "$defs", "definitions", "type", "properties",
    "required", "required_keys", "required_fields",
    "optional", "optional_keys", "optional_fields",
    "fields", "description", "title", "additionalProperties",
    "artifacts", "output_files", "files", "expected_files",
    "expected_artifacts", "required_artifacts", "deliverables",
    "version", "notes", "schema", "output_schema",
    "result_file", "result_filename", "output_filename",
    "allowed_top_level_keys", "status_enum",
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
    "", "na", "n/a", "nan", "null", "nil", "missing",
    "?", "-", "--", "n.a.", "#n/a", "#na", "#null!", "inf", "-inf",
}
_NUMERIC_EXTRA_MISSING_TOKENS = {"none"}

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


def _semantic_disambig_token(raw_name: str) -> str:
    """Extract a deterministic ASCII/alnum suffix from units or sign tokens for colliding names."""
    s = (raw_name or "").strip()
    m_unit = re.search(r"[\(\[（]([^()\[\]（）]{1,32})[\)\]）]", s)
    if m_unit:
        u = m_unit.group(1).strip().lower()
        u = u.replace("%", "pct").replace("+", "pos").replace("-", "neg").replace("/", "_per_")
        u = re.sub(r"[^a-z0-9\u4e00-\u9fff]+", "_", u).strip("_")
        if u:
            return u
    if s.endswith("+"):
        return "pos"
    if s.endswith("-"):
        return "neg"
    if "+" in s and "-" not in s:
        return "pos"
    if "-" in s and "+" not in s:
        return "neg"
    if "%" in s:
        return "pct"
    return ""


def disambiguate_key_map(names: Sequence[str]) -> Dict[str, str]:
    """
    Build a deterministic, collision-free {original_name: ledger_key} mapping.
    Non-colliding names keep their exact normalize_col_name() key for full backward compatibility.
    Colliding names (e.g. 'yield (g)' vs 'yield (%)', 'Dose+' vs 'Dose-') receive semantic
    unit/sign suffixes or numeric suffixes (_2, _3, ...).
    """
    ordered: List[str] = []
    seen_orig = set()
    for nm in names:
        s = str(nm)
        if s not in seen_orig:
            seen_orig.add(s)
            ordered.append(s)

    buckets: Dict[str, List[str]] = {}
    for s in ordered:
        base = normalize_col_name(s) or "item"
        buckets.setdefault(base, []).append(s)

    key_map: Dict[str, str] = {}
    used_keys = set()
    # First assign all non-colliding keys directly
    for base, items in buckets.items():
        if len(items) == 1:
            key_map[items[0]] = base
            used_keys.add(base)

    # Disambiguate colliding groups deterministically
    for base, items in buckets.items():
        if len(items) <= 1:
            continue
        for idx, orig in enumerate(items, start=1):
            suf = _semantic_disambig_token(orig)
            cand = f"{base}_{suf}" if suf else (base if idx == 1 and base not in used_keys else f"{base}_{idx}")
            if cand in used_keys:
                n_suf = 2
                base_cand = cand
                while f"{base_cand}_{n_suf}" in used_keys:
                    n_suf += 1
                cand = f"{base_cand}_{n_suf}"
            key_map[orig] = cand
            used_keys.add(cand)
    return key_map


def extract_unit_from_header(name: str) -> Optional[str]:
    """Extract parenthetical or bracketed unit annotation from a column header if present."""
    m = re.search(r"[\(\[（]([^()\[\]（）]{1,32})[\)\]）]\s*$", (name or "").strip())
    if m:
        candidate = m.group(1).strip()
        if candidate and not candidate.isdigit():
            return candidate
    return None


def portable_source_label(spec: Optional[str]) -> str:
    """Format a source path or db::table spec cleanly without leaking absolute host directories."""
    if not spec:
        return "unknown_source"
    s = str(spec)
    if "::" in s:
        fp, tbl = s.split("::", 1)
        return f"{Path(fp).name}::{tbl}"
    return Path(s).name


def format_p_value(
    p: Any,
    digits: int = 4,
    tail_status: Optional[str] = None,
    upper_bound: Optional[float] = None,
    include_prefix: bool = False,
) -> str:
    """
    Unified 3-state scientific p-value formatter across Stage 3, Stage 4, and Stage 5:
      1. Exact value (0 < p <= 1, tail_status in (None, 'exact'))
      2. Verified upper / float64-underflow bound (tail_status in ('upper_bound', 'underflow_bound') or genuine float64 underflow p == 0.0)
      3. Numerically indeterminate / unavailable (tail_status == 'indeterminate' or p is None / NaN)
    """
    pref_eq = "p = " if include_prefix else ""
    if tail_status == "indeterminate":
        return f"{pref_eq}indeterminate"
    if p is None:
        return f"{pref_eq}N/A"
    try:
        pf = float(p)
    except (TypeError, ValueError):
        return f"{pref_eq}{p}"
    if math.isnan(pf) or pf < 0.0:
        return f"{pref_eq}indeterminate"
    if tail_status == "upper_bound":
        ub = float(upper_bound) if (upper_bound is not None and upper_bound > 0.0) else pf
        if ub <= 0.0:
            return "p < 1e-300" if include_prefix else "< 1e-300"
        fmt_e = f"{ub:.2e}" if include_prefix else f"{ub:.3e}"
        return f"p <= {fmt_e}" if include_prefix else f"<= {fmt_e}"
    if tail_status == "underflow_bound" or pf == 0.0:
        ub = float(upper_bound) if (upper_bound is not None and upper_bound > 0.0) else 1e-300
        return f"p < {ub:.0e}" if include_prefix else f"< {ub:.0e}"
    if pf < 1e-4:
        fmt_e = f"{pf:.2e}" if include_prefix else f"{pf:.3e}"
        return f"{pref_eq}{fmt_e}"
    return f"{pref_eq}{pf:.{digits}f}"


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
    if isinstance(val, str) and val.strip().lower() in _NUMERIC_EXTRA_MISSING_TOKENS:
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

    if suffix == ".xlsx":
        out["source_type"] = "xlsx"
        return _load_xlsx_sheet(p, sheet_or_table, out)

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
        for wrapper in (
            "rows", "data", "records", "items", "results",
            "dataset", "entries", "table", "observations", "samples",
        ):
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


def _col_letters_to_idx(ref: str) -> int:
    """Convert Excel cell ref like 'AB12' into 0-based column index."""
    letters = "".join(ch for ch in (ref or "") if ch.isalpha()).upper()
    idx = 0
    for ch in letters:
        idx = idx * 26 + (ord(ch) - ord("A") + 1)
    return max(0, idx - 1)


def _resolve_xlsx_target(target: str) -> str:
    """Safely normalize workbook.xml.rels Target (handles absolute '/xl/...' and relative paths)."""
    t = (target or "").replace("\\", "/").strip()
    if t.startswith("/"):
        return t.lstrip("/")
    if t.startswith("xl/"):
        return posixpath.normpath(t)
    return posixpath.normpath(posixpath.join("xl", t))


def list_xlsx_sheets(path: str | Path) -> Dict[str, Any]:
    """List worksheets inside an .xlsx workbook using pure Python stdlib (zipfile + XML)."""
    info: Dict[str, Any] = {"workbook": str(path), "sheets": [], "sheet_targets": {}, "exceptions": []}
    p = Path(path)
    if not p.exists():
        info["exceptions"].append({"code": "FILE_NOT_FOUND", "file": str(p), "message": f"XLSX not found: {p}"})
        return info

    try:
        with zipfile.ZipFile(p, "r") as zf:
            names = set(zf.namelist())
            if "xl/workbook.xml" not in names:
                info["exceptions"].append({
                    "code": "INVALID_XLSX",
                    "file": str(p),
                    "message": "Missing xl/workbook.xml in .xlsx archive.",
                })
                return info

            rel_map: Dict[str, str] = {}
            if "xl/_rels/workbook.xml.rels" in names:
                rel_root = ET.fromstring(zf.read("xl/_rels/workbook.xml.rels"))
                for rel in rel_root:
                    rid = rel.attrib.get("Id")
                    tgt = rel.attrib.get("Target")
                    if rid and tgt:
                        rel_map[rid] = _resolve_xlsx_target(tgt)
            wb_root = ET.fromstring(zf.read("xl/workbook.xml"))
            for elem in wb_root.iter():
                if elem.tag.endswith("}sheet") or elem.tag == "sheet":
                    sname = elem.attrib.get("name")
                    rid = None
                    for k, v in elem.attrib.items():
                        if k.endswith("}id") or k == "r:id":
                            rid = v
                            break
                    if sname:
                        info["sheets"].append(sname)
                        if rid and rid in rel_map:
                            info["sheet_targets"][sname] = rel_map[rid]
    except Exception as exc:
        info["exceptions"].append({"code": "XLSX_READ_ERROR", "file": str(p), "message": str(exc)})
    return info



def _load_xlsx_sheet(
    p: Path, sheet_name: Optional[str], out: Dict[str, Any]
) -> Dict[str, Any]:
    """Pure-stdlib read-only .xlsx worksheet loader (safe on '/xl/...' targets & sparse cells)."""
    meta = list_xlsx_sheets(p)
    if meta["exceptions"]:
        out["exceptions"].extend(meta["exceptions"])
        return out
    sheets: List[str] = meta["sheets"]
    if not sheets:
        out["exceptions"].append({
            "code": "EMPTY_WORKBOOK",
            "file": str(p),
            "message": f"XLSX workbook contains no worksheets: {p.name}",
        })
        return out
    target_sheet = sheet_name or sheets[0]
    if target_sheet not in sheets:
        out["exceptions"].append({
            "code": "XLSX_SHEET_NOT_FOUND",
            "file": str(p),
            "requested_sheet": target_sheet,
            "available_sheets": sheets,
            "message": f"Sheet '{target_sheet}' not found in {p.name}; available: {sheets}",
        })
        return out

    out["table_name"] = target_sheet
    out["encoding"] = "utf-8"
    xml_path = meta["sheet_targets"].get(target_sheet)
    try:
        with zipfile.ZipFile(p, "r") as zf:
            znames = set(zf.namelist())
            if not xml_path or xml_path not in znames:
                idx = sheets.index(target_sheet) + 1
                fallback = f"xl/worksheets/sheet{idx}.xml"
                if fallback in znames:
                    xml_path = fallback
                else:
                    out["exceptions"].append({
                        "code": "XLSX_SHEET_XML_MISSING",
                        "file": str(p),
                        "sheet": target_sheet,
                        "target": xml_path,
                        "message": f"Worksheet XML '{xml_path}' not found inside {p.name}.",
                    })
                    return out

            # Load shared strings if present
            shared_strings: List[str] = []
            if "xl/sharedStrings.xml" in znames:
                ss_root = ET.fromstring(zf.read("xl/sharedStrings.xml"))
                for si in ss_root:
                    if si.tag.endswith("}si") or si.tag == "si":
                        txt_parts = [
                            t.text or ""
                            for t in si.iter()
                            if t.tag.endswith("}t") or t.tag == "t"
                        ]
                        shared_strings.append("".join(txt_parts))

            ws_root = ET.fromstring(zf.read(xml_path))
            raw_grid: List[List[Optional[str]]] = []
            for row_el in ws_root.iter():
                if not (row_el.tag.endswith("}row") or row_el.tag == "row"):
                    continue
                row_cells: Dict[int, Optional[str]] = {}
                next_col = 0
                for c_el in row_el:
                    if not (c_el.tag.endswith("}c") or c_el.tag == "c"):
                        continue
                    ref = c_el.attrib.get("r", "")
                    col_idx = _col_letters_to_idx(ref) if ref else next_col
                    next_col = col_idx + 1
                    ctype = c_el.attrib.get("t", "")
                    val_str: Optional[str] = None
                    if ctype == "inlineStr":
                        parts = [
                            t.text or ""
                            for t in c_el.iter()
                            if t.tag.endswith("}t") or t.tag == "t"
                        ]
                        val_str = "".join(parts)
                    else:
                        v_el = next(
                            (ch for ch in c_el if ch.tag.endswith("}v") or ch.tag == "v"),
                            None,
                        )
                        if v_el is not None and v_el.text is not None:
                            raw_v = v_el.text
                            if ctype == "s":
                                try:
                                    si_idx = int(raw_v)
                                    val_str = shared_strings[si_idx] if 0 <= si_idx < len(shared_strings) else raw_v
                                except ValueError:
                                    val_str = raw_v
                            elif ctype == "b":
                                val_str = "true" if raw_v == "1" else "false"
                            else:
                                val_str = raw_v
                    row_cells[col_idx] = val_str
                if row_cells:
                    max_c = max(row_cells.keys())
                    vals = [row_cells.get(i) for i in range(max_c + 1)]
                    if any(v is not None and str(v).strip() != "" for v in vals):
                        raw_grid.append(vals)

        if not raw_grid:
            out["warnings"].append({
                "code": "EMPTY_TABLE",
                "file": str(p),
                "table": target_sheet,
                "message": f"XLSX sheet '{target_sheet}' contains 0 non-empty rows.",
            })
            return out

        raw_header = [str(v).strip() if v is not None else "" for v in raw_grid[0]]
        seen: Dict[str, int] = {}
        columns: List[str] = []
        for idx, col in enumerate(raw_header):
            cname = col if col else f"unnamed_col_{idx}"
            if cname in seen:
                seen[cname] += 1
                dedup = f"{cname}__dup{seen[cname]}"
                out["warnings"].append({
                    "code": "DUPLICATE_HEADER",
                    "file": str(p),
                    "original_column": cname,
                    "renamed_column": dedup,
                    "message": f"Duplicate column header '{cname}' disambiguated to '{dedup}'.",
                })
                columns.append(dedup)
            else:
                seen[cname] = 1
                columns.append(cname)

        records: List[Dict[str, Any]] = []
        for vals in raw_grid[1:]:
            rec: Dict[str, Any] = {}
            for i, cname in enumerate(columns):
                v = vals[i] if i < len(vals) else None
                rec[cname] = v.strip() if isinstance(v, str) else v
            records.append(rec)

        out["columns"] = columns
        out["rows"] = records
        out["raw_row_count"] = len(records)
        if len(records) == 0:
            out["warnings"].append({
                "code": "EMPTY_TABLE",
                "file": str(p),
                "table": target_sheet,
                "message": f"XLSX sheet '{target_sheet}' has header ({len(columns)} columns) but 0 data rows.",
            })
    except Exception as exc:
        out["exceptions"].append({
            "code": "XLSX_READ_ERROR",
            "file": str(p),
            "table": target_sheet,
            "message": str(exc),
        })
    return out


_SQLITE_SNAPSHOT_DIRS: List[str] = []


def _cleanup_sqlite_snapshots() -> None:
    while _SQLITE_SNAPSHOT_DIRS:
        d = _SQLITE_SNAPSHOT_DIRS.pop()
        shutil.rmtree(d, ignore_errors=True)


atexit.register(_cleanup_sqlite_snapshots)


class _SnapshotSQLiteConnection(sqlite3.Connection):
    _snapshot_dir: Optional[str] = None

    def close(self) -> None:
        snap_d = getattr(self, "_snapshot_dir", None)
        try:
            super().close()
        finally:
            if snap_d:
                self._snapshot_dir = None
                shutil.rmtree(snap_d, ignore_errors=True)


def open_sqlite_readonly(path: str | Path) -> sqlite3.Connection:
    p = Path(path).resolve()
    wal_p = Path(str(p) + "-wal")
    shm_p = Path(str(p) + "-shm")
    has_nonempty_wal = False
    wal_stat_failed = False
    try:
        if wal_p.exists():
            has_nonempty_wal = wal_p.is_file() and wal_p.stat().st_size > 0
    except OSError:
        wal_stat_failed = True

    uri_ro = p.as_uri() + "?mode=ro"
    conn: Optional[sqlite3.Connection] = None
    try:
        conn = sqlite3.connect(uri_ro, uri=True)
        try:
            conn.execute("PRAGMA query_only = ON")
        except sqlite3.Error:
            pass
        conn.execute("SELECT 1 FROM sqlite_master LIMIT 1").fetchone()
        return conn
    except sqlite3.OperationalError as ro_exc:
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass
            conn = None
        if wal_stat_failed:
            raise sqlite3.OperationalError(
                f"Cannot safely open read-only SQLite DB '{p.name}': '?mode=ro' failed ({ro_exc}) "
                "and WAL sidecar status could not be verified."
            ) from ro_exc
        if has_nonempty_wal:
            snap_dir = tempfile.mkdtemp(prefix="sqlite_ro_wal_")
            _SQLITE_SNAPSHOT_DIRS.append(snap_dir)
            try:
                snap_db = Path(snap_dir) / p.name
                shutil.copyfile(str(p), str(snap_db))
                os.chmod(snap_db, 0o600)
                snap_wal = Path(str(snap_db) + "-wal")
                shutil.copyfile(str(wal_p), str(snap_wal))
                os.chmod(snap_wal, 0o600)
                if shm_p.exists() and shm_p.is_file():
                    snap_shm = Path(str(snap_db) + "-shm")
                    shutil.copyfile(str(shm_p), str(snap_shm))
                    os.chmod(snap_shm, 0o600)
                sconn = sqlite3.connect(str(snap_db), factory=_SnapshotSQLiteConnection)
                sconn._snapshot_dir = snap_dir
                sconn.execute("SELECT 1 FROM sqlite_master LIMIT 1").fetchone()
                try:
                    sconn.execute("PRAGMA wal_checkpoint(PASSIVE)").fetchall()
                except sqlite3.Error:
                    pass
                try:
                    sconn.execute("PRAGMA query_only = ON")
                except sqlite3.Error:
                    pass
                return sconn
            except Exception as snap_exc:
                shutil.rmtree(snap_dir, ignore_errors=True)
                raise sqlite3.OperationalError(
                    f"Read-only SQLite DB '{p.name}' has an uncheckpointed WAL file and isolated "
                    f"snapshot recovery failed (refusing unsafe immutable=1 fallback): {snap_exc}"
                ) from snap_exc
        uri_imm = p.as_uri() + "?mode=ro&immutable=1"
        conn = sqlite3.connect(uri_imm, uri=True)
        try:
            conn.execute("PRAGMA query_only = ON")
        except sqlite3.Error:
            pass
        return conn
    except sqlite3.Error:
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass
        raise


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
                    # SQLite typeof() storage-class audit (catches TEXT inside REAL/INT columns!)
                    storage_types: Dict[str, Dict[str, int]] = {}
                    type_anomalies: List[Dict[str, Any]] = []
                    if row_count > 0 and row_count <= 200000:
                        for cm in cols_meta:
                            qc = '"' + cm["name"].replace('"', '""') + '"'
                            try:
                                cur.execute(
                                    f"SELECT typeof({qc}), COUNT(*) FROM {qname} GROUP BY typeof({qc})"
                                )
                                tcounts = {str(r[0]): int(r[1]) for r in cur.fetchall()}
                                storage_types[cm["name"]] = tcounts
                                decl_upper = str(cm.get("type") or "").upper()
                                is_num_decl = any(
                                    tok in decl_upper
                                    for tok in ("INT", "REAL", "FLOA", "DOUB", "NUM", "DEC")
                                )
                                non_null_types = {k: v for k, v in tcounts.items() if k != "null"}
                                pk_col_name = next((c["name"] for c in cols_meta if c["pk"] > 0), None)
                                key_expr = ('"' + pk_col_name.replace('"', '""') + '"') if pk_col_name else "rowid"
                                key_label = pk_col_name or "rowid"

                                def _fetch_anom_samples(target_types: Sequence[str]) -> List[Dict[str, Any]]:
                                    samples_out: List[Dict[str, Any]] = []
                                    if not target_types:
                                        return samples_out
                                    tlist = ",".join("'" + t.replace("'", "''") + "'" for t in target_types)
                                    try:
                                        cur.execute(
                                            f"SELECT {key_expr}, typeof({qc}), {qc} FROM {qname} "
                                            f"WHERE typeof({qc}) IN ({tlist}) LIMIT 15"
                                        )
                                        for rk, stype, rval in cur.fetchall():
                                            samples_out.append({
                                                "row_key_col": key_label,
                                                "row_key": rk,
                                                "column": cm["name"],
                                                "storage_type": str(stype),
                                                "raw_value": str(rval) if rval is not None else None,
                                            })
                                    except sqlite3.Error:
                                        pass
                                    return samples_out

                                if is_num_decl and "text" in non_null_types:
                                    s_rows = _fetch_anom_samples(["text"])
                                    type_anomalies.append({
                                        "table": name,
                                        "column": cm["name"],
                                        "declared_type": cm.get("type"),
                                        "storage_classes": tcounts,
                                        "issue": "text_in_numeric_declared_column",
                                        "sample_rows": s_rows,
                                        "message": (
                                            f"SQLite column '{name}.{cm['name']}' declared as '{cm.get('type')}' "
                                            f"contains {non_null_types['text']} TEXT cell(s): {tcounts}."
                                        ),
                                    })
                                elif len(non_null_types) > 1 and not (set(non_null_types.keys()) <= {"integer", "real"}):
                                    minority = sorted(non_null_types.items(), key=lambda kv: kv[1])
                                    min_types = [k for k, _ in minority[:-1]]
                                    s_rows = _fetch_anom_samples(min_types)
                                    type_anomalies.append({
                                        "table": name,
                                        "column": cm["name"],
                                        "declared_type": cm.get("type"),
                                        "storage_classes": tcounts,
                                        "issue": "mixed_storage_classes",
                                        "sample_rows": s_rows,
                                        "message": (
                                            f"SQLite column '{name}.{cm['name']}' has mixed storage classes: {tcounts}."
                                        ),
                                    })
                            except sqlite3.Error:
                                continue
                    entry = {
                        "name": name,
                        "row_count": row_count,
                        "columns": cols_meta,
                        "primary_keys": [c["name"] for c in cols_meta if c["pk"] > 0],
                        "foreign_keys": fks,
                        "storage_types": storage_types,
                        "type_affinity_anomalies": type_anomalies,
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



def discover_sqlite_auto_joins(path: str | Path) -> List[Dict[str, Any]]:
    """
    Discover safe, verifiable read-only JOIN candidates across multi-table SQLite DBs.
    Prioritizes declared foreign keys, then shared key columns that are unique in the
    right (dimension/lookup) table, avoiding fan-out explosions and duplicate aliases.
    """
    schema = list_sqlite_objects(path)
    if schema.get("exceptions"):
        return []
    tables = {
        k: v for k, v in schema.get("tables", {}).items()
        if int(v.get("row_count") or 0) > 0
    }
    if len(tables) < 2:
        return []

    joins: List[Dict[str, Any]] = []
    seen_pairs = set()

    try:
        conn = open_sqlite_readonly(path)
    except sqlite3.Error:
        return []

    def _quote(ident: str) -> str:
        return '"' + ident.replace('"', '""') + '"'

    def _is_unique_key(tbl: str, col: str, row_cnt: int) -> bool:
        try:
            cur = conn.execute(
                f"SELECT COUNT(DISTINCT {_quote(col)}), COUNT({_quote(col)}) FROM {_quote(tbl)}"
            )
            n_dist, n_nn = cur.fetchone()
            return int(n_nn) > 0 and int(n_dist) == int(n_nn) and int(n_dist) == row_cnt
        except sqlite3.Error:
            return False

    def _build_join_entry(
        left_tbl: str, right_tbl: str, left_col: str, right_col: str, basis: str
    ) -> Optional[Dict[str, Any]]:
        pair_key = (left_tbl, right_tbl, left_col, right_col)
        if pair_key in seen_pairs or left_tbl == right_tbl:
            return None
        l_meta = tables[left_tbl]
        r_meta = tables[right_tbl]
        l_cols = [c["name"] for c in l_meta["columns"]]
        r_cols = [c["name"] for c in r_meta["columns"]]
        # Only join if right table contributes at least 1 genuinely new column
        r_extra = [c for c in r_cols if c != right_col]
        if not r_extra:
            return None
        # Verify right key uniqueness to prevent silent Cartesian fan-out
        r_unique = _is_unique_key(right_tbl, right_col, int(r_meta["row_count"]))
        select_parts = [f"l.{_quote(c)} AS {_quote(c)}" for c in l_cols]
        l_col_set = set(l_cols)
        added_cols = []
        for rc in r_extra:
            alias = f"{right_tbl}__{rc}" if rc in l_col_set else rc
            select_parts.append(f"r.{_quote(rc)} AS {_quote(alias)}")
            added_cols.append(alias)
        sel_clause = ", ".join(select_parts)
        left_sql = (
            f"SELECT {sel_clause} FROM {_quote(left_tbl)} AS l "
            f"LEFT JOIN {_quote(right_tbl)} AS r "
            f"ON l.{_quote(left_col)} = r.{_quote(right_col)}"
        )
        inner_count_sql = (
            f"SELECT COUNT(*) FROM {_quote(left_tbl)} AS l "
            f"INNER JOIN {_quote(right_tbl)} AS r "
            f"ON l.{_quote(left_col)} = r.{_quote(right_col)}"
        )
        left_count_sql = (
            f"SELECT COUNT(*) FROM {_quote(left_tbl)} AS l "
            f"LEFT JOIN {_quote(right_tbl)} AS r "
            f"ON l.{_quote(left_col)} = r.{_quote(right_col)}"
        )
        try:
            inner_rows = int(conn.execute(inner_count_sql).fetchone()[0])
            left_join_rows = int(conn.execute(left_count_sql).fetchone()[0])
        except sqlite3.Error:
            return None
        if inner_rows == 0:
            return None
        l_rows = int(l_meta["row_count"])
        seen_pairs.add(pair_key)
        return {
            "id": f"auto_join_{normalize_col_name(left_tbl)}_{normalize_col_name(right_tbl)}",
            "basis": basis,
            "left_table": left_tbl,
            "right_table": right_tbl,
            "left_key": left_col,
            "right_key": right_col,
            "right_key_unique": r_unique,
            "left_rows": l_rows,
            "right_rows": int(r_meta["row_count"]),
            "left_join_rows": left_join_rows,
            "inner_join_rows": inner_rows,
            "unmatched_left_rows": max(0, l_rows - inner_rows),
            "fanout_detected": (left_join_rows > l_rows),
            "added_columns": added_cols,
            "sql": left_sql,
            "description": (
                f"Audited read-only LEFT JOIN {left_tbl}.{left_col} = {right_tbl}.{right_col} "
                f"({basis}; left={l_rows}, left_join={left_join_rows}, inner={inner_rows})"
            ),
        }

    try:
        # 1. Declared foreign keys first
        for tname, meta in tables.items():
            for fk in meta.get("foreign_keys", []):
                ref = fk.get("ref_table")
                if ref in tables and fk.get("from_col") and fk.get("to_col"):
                    je = _build_join_entry(tname, ref, fk["from_col"], fk["to_col"], "declared_foreign_key")
                    if je:
                        joins.append(je)

        # 2. Shared primary / lookup key columns (prefer larger fact table on left)
        key_like_tokens = ("id", "key", "code", "sample", "batch", "specimen", "subject", "patient", "run")
        ordered_tbls = sorted(tables.keys(), key=lambda t: int(tables[t]["row_count"]), reverse=True)
        for i, lt in enumerate(ordered_tbls):
            l_cols = [c["name"] for c in tables[lt]["columns"]]
            l_norm = {normalize_col_name(c): c for c in l_cols}
            for rt in ordered_tbls[i + 1:]:
                r_cols = [c["name"] for c in tables[rt]["columns"]]
                r_pks = set(tables[rt].get("primary_keys", []))
                r_norm = {normalize_col_name(c): c for c in r_cols}
                shared = [k for k in l_norm if k in r_norm]
                # Prefer PK of right table, then key-like column name
                shared.sort(key=lambda k: (
                    0 if r_norm[k] in r_pks else 1,
                    0 if any(tok in k for tok in key_like_tokens) else 1,
                    k,
                ))
                for sk in shared:
                    lcol, rcol = l_norm[sk], r_norm[sk]
                    if rcol not in r_pks and not any(tok in sk for tok in key_like_tokens):
                        continue
                    if not _is_unique_key(rt, rcol, int(tables[rt]["row_count"])):
                        continue
                    je = _build_join_entry(lt, rt, lcol, rcol, "shared_unique_key")
                    if je:
                        joins.append(je)
                        break

        # 3. Chain non-fanout lookups off each fact table into a single multi-table star/chain JOIN
        clean_2tbl = [
            j for j in joins
            if not j.get("fanout_detected") and j.get("inner_join_rows", 0) > 0 and j.get("added_columns")
        ]
        by_left: Dict[str, List[Dict[str, Any]]] = {}
        for j in clean_2tbl:
            by_left.setdefault(j["left_table"], []).append(j)

        for fact_tbl, direct_list in sorted(by_left.items()):
            # Deduplicate direct right tables (prefer declared_foreign_key)
            ordered_direct = sorted(
                direct_list,
                key=lambda x: (0 if x.get("basis") == "declared_foreign_key" else 1, x["right_table"], x["left_key"]),
            )
            chosen_edges: List[Tuple[str, str, str, str, str]] = []  # (src_tbl, dst_tbl, src_col, dst_col, basis)
            joined_tbls = [fact_tbl]
            seen_tbls = {fact_tbl}
            for dj in ordered_direct:
                rt = dj["right_table"]
                if rt not in seen_tbls:
                    seen_tbls.add(rt)
                    joined_tbls.append(rt)
                    chosen_edges.append((fact_tbl, rt, dj["left_key"], dj["right_key"], dj["basis"]))
            # Also follow 1-hop chains (fact -> dim1 -> dim2) without fanout or cycles
            idx_scan = 1
            while idx_scan < len(joined_tbls) and len(joined_tbls) < 6:
                cur_t = joined_tbls[idx_scan]
                for cj in sorted(
                    by_left.get(cur_t, []),
                    key=lambda x: (0 if x.get("basis") == "declared_foreign_key" else 1, x["right_table"]),
                ):
                    rt2 = cj["right_table"]
                    if rt2 not in seen_tbls:
                        seen_tbls.add(rt2)
                        joined_tbls.append(rt2)
                        chosen_edges.append((cur_t, rt2, cj["left_key"], cj["right_key"], cj["basis"]))
                idx_scan += 1

            if len(chosen_edges) < 2:
                continue

            alias_by_tbl: Dict[str, str] = {fact_tbl: "t0"}
            for e_idx, (_, dst_t, _, _, _) in enumerate(chosen_edges, start=1):
                alias_by_tbl[dst_t] = f"t{e_idx}"

            l_cols = [c["name"] for c in tables[fact_tbl]["columns"]]
            select_parts = [f"t0.{_quote(c)} AS {_quote(c)}" for c in l_cols]
            existing_cols = set(l_cols)
            all_added: List[str] = []
            left_join_clauses: List[str] = []
            inner_join_clauses: List[str] = []
            for src_t, dst_t, src_c, dst_c, _ in chosen_edges:
                sa = alias_by_tbl[src_t]
                da = alias_by_tbl[dst_t]
                left_join_clauses.append(
                    f"LEFT JOIN {_quote(dst_t)} AS {da} ON {sa}.{_quote(src_c)} = {da}.{_quote(dst_c)}"
                )
                inner_join_clauses.append(
                    f"INNER JOIN {_quote(dst_t)} AS {da} ON {sa}.{_quote(src_c)} = {da}.{_quote(dst_c)}"
                )
                for rc_meta in tables[dst_t]["columns"]:
                    rc = rc_meta["name"]
                    if rc == dst_c:
                        continue
                    col_alias = f"{dst_t}__{rc}" if rc in existing_cols else rc
                    if col_alias in existing_cols:
                        continue
                    select_parts.append(f"{da}.{_quote(rc)} AS {_quote(col_alias)}")
                    existing_cols.add(col_alias)
                    all_added.append(col_alias)

            if not all_added:
                continue
            star_sql = f"SELECT {', '.join(select_parts)} FROM {_quote(fact_tbl)} AS t0 " + " ".join(left_join_clauses)
            lcnt_sql = f"SELECT COUNT(*) FROM {_quote(fact_tbl)} AS t0 " + " ".join(left_join_clauses)
            icnt_sql = f"SELECT COUNT(*) FROM {_quote(fact_tbl)} AS t0 " + " ".join(inner_join_clauses)
            try:
                star_l_rows = int(conn.execute(lcnt_sql).fetchone()[0])
                star_i_rows = int(conn.execute(icnt_sql).fetchone()[0])
            except sqlite3.Error:
                continue
            fact_rows = int(tables[fact_tbl]["row_count"])
            if star_i_rows <= 0 or star_l_rows > fact_rows:
                continue
            right_tbls = [dst_t for _, dst_t, _, _, _ in chosen_edges]
            joins.append({
                "id": f"auto_join_star_{normalize_col_name(fact_tbl)}_{len(joined_tbls)}tbl",
                "basis": "multi_table_star_join",
                "left_table": fact_tbl,
                "right_table": "+".join(right_tbls),
                "right_tables": right_tbls,
                "left_key": ",".join(src_c for _, _, src_c, _, _ in chosen_edges),
                "right_key": ",".join(dst_c for _, _, _, dst_c, _ in chosen_edges),
                "right_key_unique": True,
                "left_rows": fact_rows,
                "right_rows": sum(int(tables[rt]["row_count"]) for rt in right_tbls),
                "left_join_rows": star_l_rows,
                "inner_join_rows": star_i_rows,
                "unmatched_left_rows": max(0, fact_rows - star_i_rows),
                "fanout_detected": False,
                "added_columns": all_added,
                "sql": star_sql,
                "description": (
                    f"Audited read-only {len(joined_tbls)}-table star/chain LEFT JOIN "
                    f"{fact_tbl} + {right_tbls} (left={fact_rows}, left_join={star_l_rows}, inner={star_i_rows})"
                ),
            })
    finally:
        conn.close()

    return joins


def parse_task_md_hints(task_md_paths: Sequence[str | Path]) -> Dict[str, Any]:
    """Extract numbered questions, workorder specs, and analytical intent hints from task.md / material.json / artifacts/*.json."""
    hints: Dict[str, Any] = {
        "files_read": [],
        "questions": [],
        "mentioned_tokens": [],
        "intent_flags": {
            "wants_cleaning": False,
            "wants_sql": False,
            "wants_group_comparison": False,
            "wants_correlation": False,
            "wants_regression": False,
            "wants_categorical": False,
            "wants_visualization": False,
            "wants_sensitivity": False,
        },
    }
    combined_parts: List[str] = []
    explicit_tokens: List[str] = []

    def _add_question(q: str) -> None:
        qs = q.strip()[:420]
        if len(qs) >= 6 and qs not in hints["questions"] and len(hints["questions"]) < 25:
            hints["questions"].append(qs)

    def _walk_json_hints(obj: Any, parent_key: str = "") -> None:
        pk = parent_key.lower()
        if isinstance(obj, dict):
            for k, v in obj.items():
                kl = str(k).lower()
                if any(s in kl for s in ("secret", "token", "password", "api_key")):
                    continue
                if kl in ("questions", "tasks", "requirements", "objectives", "prompts", "instructions"):
                    if isinstance(v, list):
                        for item in v:
                            if isinstance(item, str):
                                _add_question(item)
                                combined_parts.append(item)
                            elif isinstance(item, dict):
                                txt = item.get("question") or item.get("text") or item.get("prompt") or item.get("description") or item.get("task")
                                if isinstance(txt, str):
                                    _add_question(txt)
                                    combined_parts.append(txt)
                                _walk_json_hints(item, kl)
                    elif isinstance(v, str):
                        _add_question(v)
                        combined_parts.append(v)
                elif kl in ("target", "target_col", "target_column", "response", "outcome", "group_col", "group_column", "group_by", "predictors", "features", "columns", "variables", "key_columns", "join_key"):
                    if isinstance(v, str) and 2 <= len(v.strip()) <= 48:
                        explicit_tokens.append(v.strip())
                        combined_parts.append(v.strip())
                    elif isinstance(v, list):
                        for item in v:
                            if isinstance(item, str) and 2 <= len(item.strip()) <= 48:
                                explicit_tokens.append(item.strip())
                                combined_parts.append(item.strip())
                else:
                    _walk_json_hints(v, kl)
        elif isinstance(obj, list):
            for item in obj[:40]:
                _walk_json_hints(item, pk)
        elif isinstance(obj, str) and obj.strip():
            combined_parts.append(obj[:500])

    for p_raw in task_md_paths:
        p = Path(p_raw)
        if not p.exists() or not p.is_file():
            continue
        if p.suffix.lower() == ".json":
            try:
                jobj = read_json(p)
                hints["files_read"].append(str(p))
                _walk_json_hints(jobj)
            except Exception:
                continue
            continue
        text, _, _ = read_text_with_fallback(p)
        hints["files_read"].append(str(p))
        combined_parts.append(text)
        for ln in text.splitlines():
            s = ln.strip()
            if re.match(r"^(?:Q\d+[\.\:\：]|问题\s*\d+[\.\:\：]|任务\s*\d+[\.\:\：]|\d+[\.\、\)]\s+\S)", s):
                if len(s) >= 8:
                    _add_question(s)

    full_text = "\n".join(combined_parts)
    low = full_text.lower()
    flags = hints["intent_flags"]
    flags["wants_cleaning"] = any(k in low for k in ("clean", "missing", "duplicate", "outlier", "清洗", "缺失", "重复", "异常"))
    flags["wants_sql"] = any(k in low for k in ("sqlite", "sql", "join", "query", "数据库", "查询"))
    flags["wants_group_comparison"] = any(k in low for k in ("anova", "kruskal", "mann-whitney", "t-test", "group", "species", "cultivar", "分组", "差异", "方差分析"))
    flags["wants_correlation"] = any(k in low for k in ("correlat", "pearson", "spearman", "相关"))
    flags["wants_regression"] = any(k in low for k in ("regress", "ols", "predict", "strength", "linear model", "回归", "预测"))
    flags["wants_categorical"] = any(k in low for k in ("chi-square", "chi2", "fisher", "contingency", "卡方", "列联"))
    flags["wants_visualization"] = any(k in low for k in ("plot", "chart", "figure", "visual", "图", "可视化"))
    flags["wants_sensitivity"] = any(k in low for k in ("sensitiv", "robust", "before and after", "敏感性", "稳健", "清洗前后"))

    # Capture explicit JSON tokens, backtick-quoted identifiers, and snake_case tokens that may name columns
    tokens: List[str] = []
    for tok in explicit_tokens:
        if tok not in tokens:
            tokens.append(tok)
    for tok in re.findall(r"`([A-Za-z0-9_\-\u4e00-\u9fff ()/%]+)`", full_text):
        t = tok.strip()
        if 2 <= len(t) <= 48 and t not in tokens:
            tokens.append(t)
    for tok in re.findall(r"\b[a-zA-Z][a-zA-Z0-9_]{2,32}\b", full_text):
        if "_" in tok and tok not in tokens:
            tokens.append(tok)
    hints["mentioned_tokens"] = tokens[:80]
    return hints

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

    # Virtual auto-JOIN table selector: db.sqlite::__auto_join__ or db.sqlite::__auto_join__:<join_id>
    if table_name and (table_name == "__auto_join__" or table_name.startswith("__auto_join__:")):
        req_jid = table_name.split(":", 1)[1].strip() if ":" in table_name else ""
        joins = discover_sqlite_auto_joins(p)
        clean_joins = [
            aj for aj in joins
            if not aj.get("fanout_detected") and aj.get("inner_join_rows", 0) > 0 and aj.get("added_columns")
        ]
        chosen = None
        if req_jid:
            for aj in clean_joins:
                if aj["id"] == req_jid:
                    chosen = aj
                    break
        if chosen is None and clean_joins:
            chosen = max(
                clean_joins,
                key=lambda j: (j["inner_join_rows"], len(j["added_columns"]), len(j.get("right_tables") or [1])),
            )
        if chosen is None:
            out["exceptions"].append({
                "code": "SQLITE_AUTO_JOIN_NOT_FOUND",
                "file": str(p),
                "requested_table": table_name,
                "available_tables": all_names,
                "message": f"No clean non-fanout auto-JOIN available for '{table_name}' in {p.name}.",
            })
            return out
        out["table_name"] = f"__auto_join__:{chosen['id']}"
        out["auto_join_meta"] = chosen
        conn = open_sqlite_readonly(p)
        try:
            cur = conn.execute(chosen["sql"])
            cols = [d[0] for d in cur.description or []]
            rows = [dict(zip(cols, rec)) for rec in cur.fetchall()]
            out["columns"] = cols
            out["rows"] = rows
            out["raw_row_count"] = len(rows)
        except sqlite3.Error as exc:
            out["exceptions"].append({
                "code": "SQL_QUERY_ERROR",
                "file": str(p),
                "table": out["table_name"],
                "message": str(exc),
            })
        finally:
            conn.close()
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


def extract_status_enum(
    contract_obj: Any,
    req_fields: Optional[Dict[str, Dict[str, Any]]] = None,
) -> Optional[List[str]]:
    """Extract allowed status enum values from output_contract.status_enum or properties.status.enum."""
    if isinstance(contract_obj, dict):
        se = contract_obj.get("status_enum")
        if isinstance(se, list) and se:
            return [str(v) for v in se]
        props = contract_obj.get("properties")
        if isinstance(props, dict) and isinstance(props.get("status"), dict):
            ev = props["status"].get("enum")
            if isinstance(ev, list) and ev:
                return [str(v) for v in ev]
        sub = contract_obj.get("schema")
        if isinstance(sub, dict):
            sub_se = extract_status_enum(sub, None)
            if sub_se:
                return sub_se
    if isinstance(req_fields, dict) and isinstance(req_fields.get("status"), dict):
        ev = req_fields["status"].get("enum")
        if isinstance(ev, list) and ev:
            return [str(v) for v in ev]
    return None


def parse_output_contract(
    case: Dict[str, Any]
) -> Tuple[Dict[str, Dict[str, Any]], List[str], bool]:
    """
    Parse Harbor case.json output_contract (supports JSON Schema, nested schema,
    flat mapping, required_keys/required_fields, expected_files/required_artifacts/
    deliverables, and allowed_top_level_keys) into:
      (required_field_specs, required_artifact_paths, additional_properties_allowed)
    """
    contract = case.get("output_contract") if isinstance(case, dict) else None
    specs: Dict[str, Dict[str, Any]] = {}
    req_artifacts: List[str] = []
    additional_allowed = True

    def _collect_field_entries(items: Any, bucket: List[Any]) -> None:
        if isinstance(items, list):
            bucket.extend(items)
        elif isinstance(items, dict):
            for k, v in items.items():
                specs[str(k)] = _norm_spec(v)

    if isinstance(contract, list):
        entries: List[Any] = list(contract)
    elif isinstance(contract, dict):
        # Support nested output_contract.schema wrapper alongside top-level artifact lists
        schema_obj = contract.get("schema") if isinstance(contract.get("schema"), dict) else None
        containers = [contract] + ([schema_obj] if schema_obj is not None else [])
        entries = []

        for cont in containers:
            if cont.get("additionalProperties") is False:
                additional_allowed = False
            allowed_top = cont.get("allowed_top_level_keys")
            if isinstance(allowed_top, list) and allowed_top:
                additional_allowed = False

            # Collect explicit required field lists (all Harbor schema variants)
            explicit_req_names: List[str] = []
            has_explicit_req = False
            for rk in ("required", "required_keys", "required_fields"):
                val = cont.get(rk)
                if isinstance(val, list):
                    has_explicit_req = True
                    _collect_field_entries(val, entries)
                    for item in val:
                        if isinstance(item, str):
                            explicit_req_names.append(item)
                        elif isinstance(item, dict) and (item.get("name") or item.get("field")):
                            explicit_req_names.append(str(item.get("name") or item.get("field")))
            if isinstance(allowed_top, list) and allowed_top and not has_explicit_req:
                _collect_field_entries(allowed_top, entries)

            props = cont.get("properties")
            if isinstance(props, dict):
                for name, schema in props.items():
                    sname = str(name)
                    merged_p = dict(specs.get(sname, {}))
                    merged_p.update(_norm_spec(schema))
                    if has_explicit_req and name not in explicit_req_names:
                        merged_p.setdefault("required", False)
                    else:
                        if merged_p.get("required") is False:
                            merged_p.pop("required", None)
                    specs[sname] = merged_p

            if isinstance(allowed_top, list) and allowed_top and has_explicit_req:
                for ak in allowed_top:
                    if isinstance(ak, str) and ak.strip() and ak.strip() not in specs:
                        specs[ak.strip()] = {"required": False}

            fields = cont.get("fields")
            if isinstance(fields, dict):
                for name, schema in fields.items():
                    specs[str(name)] = _norm_spec(schema)
            elif isinstance(fields, list):
                _collect_field_entries(fields, entries)

            # Flat mapping style keys (excluding all known schema/meta keys)
            for name, schema in cont.items():
                if name not in _METADATA_KEYS and name != "schema":
                    specs[str(name)] = _norm_spec(schema)

            # Collect required artifact/file paths (all Harbor schema variants)
            for art_key in (
                "artifacts", "output_files", "files",
                "expected_files", "expected_artifacts", "required_artifacts", "deliverables",
            ):
                arts = cont.get(art_key)
                if isinstance(arts, list):
                    for item in arts:
                        if isinstance(item, str) and item.strip():
                            req_artifacts.append(item.strip())
                        elif isinstance(item, dict) and item.get("required", True):
                            p = item.get("path") or item.get("file") or item.get("filename") or item.get("name")
                            if isinstance(p, str) and p.strip():
                                req_artifacts.append(p.strip())
    else:
        entries = []

    for entry in entries:
        if isinstance(entry, str) and entry.strip():
            ename = entry.strip()
            if ename in specs and specs[ename].get("required") is False:
                specs[ename].pop("required", None)
            else:
                specs.setdefault(ename, {})
        elif isinstance(entry, dict):
            name = entry.get("name") or entry.get("field")
            if isinstance(name, str) and name.strip():
                sname = name.strip()
                merged = dict(specs.get(sname, {}))
                merged.update(entry)
                if entry.get("required", True) is False:
                    merged["required"] = False
                elif merged.get("required") is False:
                    merged.pop("required", None)
                specs[sname] = merged

    dedup_artifacts: List[str] = []
    for a in req_artifacts:
        if a not in dedup_artifacts:
            dedup_artifacts.append(a)
    return specs, dedup_artifacts, additional_allowed


def split_contract_fields(
    field_specs: Optional[Dict[str, Dict[str, Any]]],
    explicit_allowed: Optional[Dict[str, Dict[str, Any]]] = None,
) -> Tuple[Dict[str, Dict[str, Any]], Dict[str, Dict[str, Any]]]:
    """
    Split contract field specs into (required_fields, allowed_fields).
    Entries with spec.get('required') is False are allowed optional properties, not required.
    """
    req_only: Dict[str, Dict[str, Any]] = {}
    allowed_all: Dict[str, Dict[str, Any]] = {}
    for k, sp in (field_specs or {}).items():
        sp_d = dict(sp) if isinstance(sp, dict) else {}
        allowed_all[k] = sp_d
        if sp_d.get("required") is not False:
            req_only[k] = sp_d
    for k, sp in (explicit_allowed or {}).items():
        if k not in allowed_all:
            allowed_all[k] = dict(sp) if isinstance(sp, dict) else {}
    return req_only, allowed_all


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
