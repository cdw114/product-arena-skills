#!/usr/bin/env python3
"""Deterministic, auditable data I/O, SQLite read-only loader, and cleaning engine.

Works with pure Python stdlib (csv, json, sqlite3) and seamlessly interoperates
with pandas/numpy/openpyxl when installed. Never silently drops or mutates data.
"""

from __future__ import annotations

import csv
import datetime as _dt
import hashlib
import json
import math
import re
import sqlite3
import xml.etree.ElementTree as ET
import zipfile
from collections import Counter
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

SENTINEL_MISSING = {
    "",
    "na",
    "n/a",
    "nan",
    "null",
    "none",
    "nil",
    "?",
    "-",
    "--",
    ".",
    "missing",
    "nd",
    "n.d.",
    "未知",
    "缺失",
    "无",
}

NUMERIC_SENTINELS = {-999.0, -9999.0, 9999.0, 99999.0}

UNIT_PATTERNS = [
    re.compile(r"\(([^()]{1,32})\)\s*$"),
    re.compile(r"\[([^\[\]]{1,32})\]\s*$"),
    re.compile(r"（([^（）]{1,32})）\s*$"),
    re.compile(r"【([^【】]{1,32})】\s*$"),
    re.compile(r",\s*([A-Za-z%/°℃μµ0-9\^\-\.\s]{1,24})\s*$"),
]

DATE_FORMATS = (
    "%Y-%m-%d",
    "%Y/%m/%d",
    "%Y-%m-%d %H:%M:%S",
    "%Y/%m/%d %H:%M:%S",
    "%Y-%m-%dT%H:%M:%S",
    "%Y-%m-%dT%H:%M:%SZ",
    "%Y-%m",
    "%Y/%m",
    "%d-%m-%Y",
    "%m/%d/%Y",
)


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def extract_unit_from_name(col_name: str) -> Tuple[str, Optional[str]]:
    """Return (clean_base_name, extracted_unit_or_None) from a column header."""
    s = str(col_name).strip()
    for pat in UNIT_PATTERNS:
        m = pat.search(s)
        if m:
            candidate = m.group(1).strip()
            # Avoid treating explanatory phrases as units when overly long/wordy
            if candidate and len(candidate.split()) <= 4:
                base = s[: m.start()].strip(" _-,")
                return (base or s), candidate
    return s, None


def detect_encoding(path: Path) -> str:
    raw = path.read_bytes()
    if raw.startswith(b"\xef\xbb\xbf"):
        return "utf-8-sig"
    for enc in ("utf-8", "gb18030", "cp1252", "latin-1"):
        try:
            raw.decode(enc)
            return enc
        except UnicodeDecodeError:
            continue
    return "latin-1"


def is_missing_token(val: Any) -> bool:
    if val is None:
        return True
    if isinstance(val, float) and math.isnan(val):
        return True
    if isinstance(val, str):
        return val.strip().lower() in SENTINEL_MISSING
    return False


def try_parse_float(val: Any) -> Tuple[Optional[float], bool]:
    """Return (float_value, parsed_ok). Strips thousand commas and whitespace."""
    if is_missing_token(val):
        return None, False
    if isinstance(val, bool):
        return None, False
    if isinstance(val, (int, float)):
        f = float(val)
        return (None, False) if math.isnan(f) or math.isinf(f) else (f, True)
    s = str(val).strip()
    if not s:
        return None, False
    # Strip trailing %? Do NOT silently rescale percentages; treat as non-numeric unless pure number.
    s_clean = s.replace(",", "")
    try:
        f = float(s_clean)
        if math.isnan(f) or math.isinf(f):
            return None, False
        return f, True
    except ValueError:
        return None, False


def try_parse_datetime(val: Any) -> Optional[_dt.datetime]:
    if is_missing_token(val):
        return None
    if isinstance(val, _dt.datetime):
        return val
    if isinstance(val, _dt.date):
        return _dt.datetime(val.year, val.month, val.day)
    s = str(val).strip()
    if not s or len(s) < 6:
        return None
    # Reject plain integers like 2020 or floats
    if re.fullmatch(r"[+-]?\d+(\.\d+)?", s):
        return None
    try:
        return _dt.datetime.fromisoformat(s.replace("Z", "+00:00")).replace(tzinfo=None)
    except ValueError:
        pass
    for fmt in DATE_FORMATS:
        try:
            return _dt.datetime.strptime(s, fmt)
        except ValueError:
            continue
    return None


def _detect_delimiter(sample_text: str, suffix: str) -> str:
    if suffix.lower() == ".tsv":
        return "\t"
    lines = [ln for ln in sample_text.splitlines() if ln.strip()][:10]
    if not lines:
        return ","
    candidates = [",", "\t", ";", "|"]
    scores = {}
    for d in candidates:
        counts = [ln.count(d) for ln in lines]
        if counts[0] > 0 and min(counts) == max(counts):
            scores[d] = counts[0] * 10
        elif counts[0] > 0:
            scores[d] = sum(counts)
    if not scores:
        return ","
    return max(scores, key=scores.get)


def _col_letters_to_idx(ref: str) -> int:
    letters = "".join(ch for ch in ref if ch.isalpha()).upper()
    idx = 0
    for ch in letters:
        idx = idx * 26 + (ord(ch) - ord("A") + 1)
    return max(0, idx - 1)


def _normalize_xlsx_target(target: str) -> str:
    """Safely normalize both relative ('worksheets/sheet1.xml') and absolute ('/xl/worksheets/sheet1.xml') targets."""
    t = str(target).strip().replace("\\", "/")
    if t.startswith("/"):
        t = t.lstrip("/")
    while t.startswith("./"):
        t = t[2:]
    if not t.startswith("xl/"):
        t = "xl/" + t
    return t


def _read_xlsx_stdlib_all_sheets(path: Path) -> Dict[str, List[List[Any]]]:
    """Pure-Python stdlib .xlsx reader using zipfile + xml.etree.ElementTree."""
    ns_main = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
    ns_rel = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
    ns_pkg_rel = "http://schemas.openxmlformats.org/package/2006/relationships"

    with zipfile.ZipFile(path, "r") as zf:
        names_in_zip = set(zf.namelist())
        # 1. Shared strings table (optional)
        shared_strings: List[str] = []
        if "xl/sharedStrings.xml" in names_in_zip:
            ss_root = ET.fromstring(zf.read("xl/sharedStrings.xml"))
            for si in ss_root.findall(f"{{{ns_main}}}si"):
                txt_parts = [t.text or "" for t in si.iter(f"{{{ns_main}}}t")]
                shared_strings.append("".join(txt_parts))

        # 2. Relationships rId -> normalized zip member path
        rel_map: Dict[str, str] = {}
        if "xl/_rels/workbook.xml.rels" in names_in_zip:
            rel_root = ET.fromstring(zf.read("xl/_rels/workbook.xml.rels"))
            for rel in rel_root.findall(f"{{{ns_pkg_rel}}}Relationship"):
                rid = rel.attrib.get("Id", "")
                tgt = rel.attrib.get("Target", "")
                if rid and tgt:
                    rel_map[rid] = _normalize_xlsx_target(tgt)

        # 3. Workbook sheet list in order
        wb_root = ET.fromstring(zf.read("xl/workbook.xml"))
        sheet_entries: List[Tuple[str, str]] = []
        for sh in wb_root.findall(f".//{{{ns_main}}}sheet"):
            sname = sh.attrib.get("name", "Sheet")
            rid = sh.attrib.get(f"{{{ns_rel}}}id", "")
            member = rel_map.get(rid)
            if member and member in names_in_zip:
                sheet_entries.append((sname, member))
            elif member:
                # Case-insensitive fallback match inside zip
                low_map = {z.lower(): z for z in names_in_zip}
                if member.lower() in low_map:
                    sheet_entries.append((sname, low_map[member.lower()]))

        # 4. Parse each worksheet grid
        sheets_data: Dict[str, List[List[Any]]] = {}
        for sname, member in sheet_entries:
            s_root = ET.fromstring(zf.read(member))
            grid: List[List[Any]] = []
            for row_el in s_root.findall(f".//{{{ns_main}}}sheetData/{{{ns_main}}}row"):
                row_cells: Dict[int, Any] = {}
                max_c = -1
                for c_el in row_el.findall(f"{{{ns_main}}}c"):
                    ref = c_el.attrib.get("r", "")
                    c_idx = _col_letters_to_idx(ref) if ref else (max_c + 1)
                    max_c = max(max_c, c_idx)
                    ctype = c_el.attrib.get("t", "")
                    val: Any = None
                    if ctype == "s":
                        v_el = c_el.find(f"{{{ns_main}}}v")
                        if v_el is not None and v_el.text is not None:
                            si_idx = int(v_el.text)
                            val = shared_strings[si_idx] if 0 <= si_idx < len(shared_strings) else ""
                    elif ctype == "inlineStr":
                        val = "".join(t.text or "" for t in c_el.iter(f"{{{ns_main}}}t"))
                    elif ctype == "b":
                        v_el = c_el.find(f"{{{ns_main}}}v")
                        val = (v_el.text == "1") if (v_el is not None) else None
                    elif ctype == "str":
                        v_el = c_el.find(f"{{{ns_main}}}v")
                        val = v_el.text if v_el is not None else ""
                    else:
                        v_el = c_el.find(f"{{{ns_main}}}v")
                        if v_el is not None and v_el.text is not None:
                            raw_txt = v_el.text.strip()
                            f_val, ok_f = try_parse_float(raw_txt)
                            val = f_val if ok_f else raw_txt
                    row_cells[c_idx] = val
                if max_c >= 0:
                    row_list = [row_cells.get(i) for i in range(max_c + 1)]
                    if any(v is not None and str(v).strip() != "" for v in row_list):
                        grid.append(row_list)
            sheets_data[sname] = grid
        return sheets_data


def _grid_to_columns_rows(grid: Sequence[Sequence[Any]]) -> Tuple[List[str], List[Dict[str, Any]], List[str]]:
    warnings: List[str] = []
    if not grid:
        return [], [], ["Worksheet is empty."]
    raw_header = [str(c).strip() if c is not None else "" for c in grid[0]]
    seen_cols: Counter[str] = Counter()
    cols: List[str] = []
    for idx, c in enumerate(raw_header):
        name = c if c else f"unnamed_col_{idx}"
        seen_cols[name] += 1
        if seen_cols[name] > 1:
            new_name = f"{name}__dup{seen_cols[name]}"
            warnings.append(f"Duplicate Excel header '{name}' renamed to '{new_name}'.")
            cols.append(new_name)
        else:
            cols.append(name)
    rows: List[Dict[str, Any]] = []
    for r in grid[1:]:
        padded = list(r) + [None] * max(0, len(cols) - len(r))
        rec = {cols[i]: (None if is_missing_token(padded[i]) else padded[i]) for i in range(len(cols))}
        if any(v is not None for v in rec.values()):
            rows.append(rec)
    return cols, rows, warnings


def _read_xlsx_all_sheets(path: Path) -> Tuple[Dict[str, Tuple[List[str], List[Dict[str, Any]], List[str]]], str]:
    """Read all worksheets of an .xlsx/.xls workbook using openpyxl (preferred) or pure-stdlib fallback."""
    if path.suffix.lower() == ".xlsx":
        try:
            import openpyxl  # type: ignore

            wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
            try:
                out: Dict[str, Tuple[List[str], List[Dict[str, Any]], List[str]]] = {}
                for sname in wb.sheetnames:
                    ws = wb[sname]
                    grid = [
                        list(r)
                        for r in ws.iter_rows(values_only=True)
                        if any(v is not None and str(v).strip() != "" for v in r)
                    ]
                    out[sname] = _grid_to_columns_rows(grid)
                return out, "openpyxl"
            finally:
                wb.close()
        except Exception:
            # Fallback to pure-stdlib zipfile/XML reader (handles Target="/xl/..." cleanly even if openpyxl absent or fails)
            grids = _read_xlsx_stdlib_all_sheets(path)
            return {sname: _grid_to_columns_rows(grid) for sname, grid in grids.items()}, "stdlib_xlsx_xml"

    # Legacy .xls requires pandas
    try:
        import pandas as pd  # type: ignore
    except ImportError as exc:
        raise RuntimeError("Reading legacy .xls files requires pandas/xlrd, which is not installed.") from exc
    xl = pd.ExcelFile(path)
    out_xls: Dict[str, Tuple[List[str], List[Dict[str, Any]], List[str]]] = {}
    for sname in xl.sheet_names:
        df = xl.parse(sname)
        cols = [str(c).strip() for c in df.columns]
        rows = [
            {str(k).strip(): (None if is_missing_token(v) else v) for k, v in rec.items()}
            for rec in df.to_dict(orient="records")
        ]
        out_xls[sname] = (cols, rows, [])
    return out_xls, "pandas"


def inspect_xlsx_sheets(path: str | Path) -> Dict[str, Any]:
    """Inspect all worksheets of an Excel workbook (sheet names, row counts, columns, backend)."""
    p = Path(path)
    sheets_map, backend = _read_xlsx_all_sheets(p)
    sheets_info = []
    for sname, (cols, rows, warns) in sheets_map.items():
        sheets_info.append(
            {
                "sheet": sname,
                "row_count": len(rows),
                "col_count": len(cols),
                "columns": cols,
                "warnings": warns,
                "sample_rows": rows[:3],
            }
        )
    return {
        "path": str(p),
        "sha256": sha256_file(p),
        "backend": backend,
        "sheet_names": list(sheets_map.keys()),
        "sheets": sheets_info,
    }


def load_tabular(
    path: str | Path,
    *,
    fmt: Optional[str] = None,
    table: Optional[str] = None,
    sql: Optional[str] = None,
    sheet: Optional[str | int] = 0,
) -> Dict[str, Any]:
    """Load CSV/TSV/JSON/JSONL/SQLite/XLSX into a uniform auditable table dict.

    Returns:
        {
          "path": str,
          "sha256": str,
          "format": str,
          "encoding": str | None,
          "delimiter": str | None,
          "table": str | None,
          "sql": str | None,
          "columns": [str, ...],
          "rows": [dict[str, Any], ...],
          "n_rows": int,
          "warnings": [str, ...]
        }
    """
    p = Path(path)
    if not p.exists():
        raise FileNotFoundError(f"Data source not found: {p}")

    ext = (fmt or p.suffix.lstrip(".")).lower()
    digest = sha256_file(p)
    warnings: List[str] = []

    if ext in ("db", "sqlite", "sqlite3"):
        uri = f"file:{p.resolve().as_posix()}?mode=ro"
        conn = sqlite3.connect(uri, uri=True)
        conn.row_factory = sqlite3.Row
        try:
            cur = conn.cursor()
            if sql:
                query = sql.strip()
                # Enforce read-only safety check
                first_tok = query.lstrip("( ").split()[0].upper() if query else ""
                if first_tok not in ("SELECT", "WITH", "PRAGMA", "EXPLAIN"):
                    raise ValueError(f"Refused non-read-only SQL statement starting with '{first_tok}'.")
                cur.execute(query)
                fetched = cur.fetchall()
                cols = [d[0] for d in cur.description] if cur.description else []
                rows = [dict(zip(cols, tuple(r))) for r in fetched]
                return {
                    "path": str(p),
                    "sha256": digest,
                    "format": "sqlite",
                    "encoding": "sqlite-utf8",
                    "delimiter": None,
                    "table": table,
                    "sql": query,
                    "columns": cols,
                    "rows": rows,
                    "n_rows": len(rows),
                    "warnings": warnings,
                }
            cur.execute(
                "SELECT name FROM sqlite_master WHERE type IN ('table','view') AND name NOT LIKE 'sqlite_%' ORDER BY name"
            )
            tables = [r[0] for r in cur.fetchall()]
            if not tables:
                raise ValueError(f"SQLite database has no user tables: {p}")
            chosen = table or tables[0]
            if chosen not in tables:
                raise ValueError(f"Table '{chosen}' not found in {p}. Available: {tables}")
            if table is None and len(tables) > 1:
                warnings.append(f"Multiple SQLite tables present {tables}; loaded first table '{chosen}'.")
            query = f'SELECT * FROM "{chosen}"'
            cur.execute(query)
            fetched = cur.fetchall()
            cols = [d[0] for d in cur.description] if cur.description else []
            rows = [dict(zip(cols, tuple(r))) for r in fetched]
            return {
                "path": str(p),
                "sha256": digest,
                "format": "sqlite",
                "encoding": "sqlite-utf8",
                "delimiter": None,
                "table": chosen,
                "sql": query,
                "columns": cols,
                "rows": rows,
                "n_rows": len(rows),
                "warnings": warnings,
            }
        finally:
            conn.close()

    if ext in ("csv", "tsv", "txt"):
        enc = detect_encoding(p)
        text = p.read_text(encoding=enc, errors="replace")
        delim = _detect_delimiter(text[:8192], p.suffix)
        reader = csv.reader(text.splitlines(), delimiter=delim)
        raw_lines = list(reader)
        # Drop completely empty trailing lines
        raw_lines = [r for r in raw_lines if any(cell.strip() != "" for cell in r)]
        if not raw_lines:
            return {
                "path": str(p),
                "sha256": digest,
                "format": ext,
                "encoding": enc,
                "delimiter": delim,
                "table": None,
                "sql": None,
                "columns": [],
                "rows": [],
                "n_rows": 0,
                "warnings": ["File is empty."],
            }
        raw_header = [c.strip() for c in raw_lines[0]]
        # Deduplicate duplicate column names transparently
        seen_cols: Counter[str] = Counter()
        cols: List[str] = []
        for idx, c in enumerate(raw_header):
            name = c if c else f"unnamed_col_{idx}"
            seen_cols[name] += 1
            if seen_cols[name] > 1:
                new_name = f"{name}__dup{seen_cols[name]}"
                warnings.append(f"Duplicate header '{name}' renamed to '{new_name}'.")
                cols.append(new_name)
            else:
                cols.append(name)
        rows = []
        ragged = 0
        for r_idx, row in enumerate(raw_lines[1:], start=2):
            if len(row) != len(cols):
                ragged += 1
            padded = list(row) + [""] * max(0, len(cols) - len(row))
            rows.append({cols[i]: padded[i].strip() for i in range(len(cols))})
        if ragged:
            warnings.append(f"{ragged} row(s) had column count mismatch relative to header ({len(cols)} cols).")
        return {
            "path": str(p),
            "sha256": digest,
            "format": ext,
            "encoding": enc,
            "delimiter": delim,
            "table": None,
            "sql": None,
            "columns": cols,
            "rows": rows,
            "n_rows": len(rows),
            "warnings": warnings,
        }

    if ext == "json":
        enc = detect_encoding(p)
        obj = json.loads(p.read_text(encoding=enc))
        if isinstance(obj, list):
            records = obj
        elif isinstance(obj, dict):
            # Look for common record container keys
            for k in ("data", "records", "rows", "items", "observations"):
                if isinstance(obj.get(k), list):
                    records = obj[k]
                    break
            else:
                records = [obj]
        else:
            raise ValueError(f"Unsupported JSON top-level type: {type(obj).__name__}")
        cols = []
        for rec in records:
            if isinstance(rec, dict):
                for k in rec.keys():
                    if k not in cols:
                        cols.append(str(k))
        rows = [{c: (rec.get(c) if isinstance(rec, dict) else None) for c in cols} for rec in records]
        return {
            "path": str(p),
            "sha256": digest,
            "format": "json",
            "encoding": enc,
            "delimiter": None,
            "table": None,
            "sql": None,
            "columns": cols,
            "rows": rows,
            "n_rows": len(rows),
            "warnings": warnings,
        }

    if ext == "jsonl":
        enc = detect_encoding(p)
        records = [json.loads(line) for line in p.read_text(encoding=enc).splitlines() if line.strip()]
        cols = []
        for rec in records:
            if isinstance(rec, dict):
                for k in rec.keys():
                    if k not in cols:
                        cols.append(str(k))
        rows = [{c: (rec.get(c) if isinstance(rec, dict) else None) for c in cols} for rec in records]
        return {
            "path": str(p),
            "sha256": digest,
            "format": "jsonl",
            "encoding": enc,
            "delimiter": None,
            "table": None,
            "sql": None,
            "columns": cols,
            "rows": rows,
            "n_rows": len(rows),
            "warnings": warnings,
        }

    if ext in ("xlsx", "xls"):
        sheets_map, backend = _read_xlsx_all_sheets(p)
        sheet_names = list(sheets_map.keys())
        if not sheet_names:
            raise ValueError(f"Excel workbook has no worksheets: {p}")

        chosen_sheet: str
        if table is not None and str(table).strip() != "":
            t_req = str(table).strip()
            if t_req in sheets_map:
                chosen_sheet = t_req
            elif t_req.isdigit() and 0 <= int(t_req) < len(sheet_names):
                chosen_sheet = sheet_names[int(t_req)]
            else:
                raise ValueError(f"Worksheet '{t_req}' not found in {p}. Available sheets: {sheet_names}")
        elif isinstance(sheet, str) and sheet in sheets_map:
            chosen_sheet = sheet
        elif isinstance(sheet, int) and 0 <= sheet < len(sheet_names):
            chosen_sheet = sheet_names[sheet]
            # Auto-detect when Sheet 0 is a tiny metadata sheet (< 5 rows) and a larger data sheet exists
            if sheet == 0 and len(sheet_names) > 1:
                first_n = len(sheets_map[chosen_sheet][1])
                largest_sheet = max(sheet_names, key=lambda s: (len(sheets_map[s][1]), len(sheets_map[s][0])))
                largest_n = len(sheets_map[largest_sheet][1])
                if first_n < 5 and largest_n >= 5 and largest_sheet != chosen_sheet:
                    warnings.append(
                        f"Multiple Excel sheets present {sheet_names}; Sheet 0 '{chosen_sheet}' has only {first_n} row(s) (metadata-like), "
                        f"so automatically selected largest data sheet '{largest_sheet}' ({largest_n} rows). Pass --table <sheet_name> to override."
                    )
                    chosen_sheet = largest_sheet
                else:
                    warnings.append(f"Multiple Excel sheets present {sheet_names}; loaded '{chosen_sheet}'. Pass --table <sheet_name> to select another.")
        else:
            chosen_sheet = sheet_names[0]

        cols, rows, sh_warns = sheets_map[chosen_sheet]
        warnings.extend(sh_warns)
        return {
            "path": str(p),
            "sha256": digest,
            "format": ext,
            "encoding": f"excel-{backend}",
            "delimiter": None,
            "table": chosen_sheet,
            "available_sheets": sheet_names,
            "sql": None,
            "columns": cols,
            "rows": rows,
            "n_rows": len(rows),
            "warnings": warnings,
        }

    raise ValueError(f"Unsupported data format '{ext}' for {p}")


def inspect_sqlite_schema(path: str | Path) -> Dict[str, Any]:
    """Read-only full schema inspection of a SQLite database."""
    p = Path(path)
    uri = f"file:{p.resolve().as_posix()}?mode=ro"
    conn = sqlite3.connect(uri, uri=True)
    try:
        cur = conn.cursor()
        cur.execute(
            "SELECT type, name, sql FROM sqlite_master WHERE type IN ('table','view') AND name NOT LIKE 'sqlite_%' ORDER BY type, name"
        )
        objects = cur.fetchall()
        tables_info: List[Dict[str, Any]] = []
        for obj_type, name, create_sql in objects:
            cur.execute(f'PRAGMA table_info("{name}")')
            cols = [
                {
                    "cid": r[0],
                    "name": r[1],
                    "declared_type": r[2],
                    "notnull": bool(r[3]),
                    "default": r[4],
                    "pk": bool(r[5]),
                }
                for r in cur.fetchall()
            ]
            cur.execute(f'PRAGMA foreign_key_list("{name}")')
            fks = [{"table": r[2], "from": r[3], "to": r[4]} for r in cur.fetchall()]
            cur.execute(f'SELECT COUNT(*) FROM "{name}"')
            row_count = int(cur.fetchone()[0])
            cur.execute(f'SELECT * FROM "{name}" LIMIT 3')
            col_names = [d[0] for d in cur.description] if cur.description else []
            sample_rows = [dict(zip(col_names, r)) for r in cur.fetchall()]
            tables_info.append(
                {
                    "type": obj_type,
                    "name": name,
                    "row_count": row_count,
                    "columns": cols,
                    "foreign_keys": fks,
                    "create_sql": create_sql,
                    "sample_rows": sample_rows,
                }
            )
        return {
            "path": str(p),
            "sha256": sha256_file(p),
            "tables": tables_info,
        }
    finally:
        conn.close()


def _quantile_sorted(vals: Sequence[float], q: float) -> float:
    n = len(vals)
    if n == 0:
        return float("nan")
    if n == 1:
        return vals[0]
    pos = q * (n - 1)
    lo = int(math.floor(pos))
    hi = int(math.ceil(pos))
    if lo == hi:
        return vals[lo]
    return vals[lo] + (pos - lo) * (vals[hi] - vals[lo])


def profile_table(columns: Sequence[str], rows: Sequence[Dict[str, Any]]) -> Dict[str, Any]:
    """Compute exact column types, missingness, duplicates, outliers, skewness, units, and anomalies."""
    n_rows = len(rows)
    col_profiles: List[Dict[str, Any]] = []
    anomalies: List[Dict[str, Any]] = []

    # Exact duplicate row detection
    row_sigs: Dict[Tuple[Any, ...], List[int]] = {}
    for idx, r in enumerate(rows):
        sig = tuple("" if is_missing_token(r.get(c)) else str(r.get(c)).strip() for c in columns)
        row_sigs.setdefault(sig, []).append(idx)
    dup_groups = [idxs for idxs in row_sigs.values() if len(idxs) > 1]
    exact_dup_excess = sum(len(g) - 1 for g in dup_groups)
    if exact_dup_excess > 0:
        anomalies.append(
            {
                "type": "exact_duplicates",
                "severity": "warn",
                "count": exact_dup_excess,
                "duplicate_groups": len(dup_groups),
                "sample_row_indices": [g[:5] for g in dup_groups[:10]],
                "detail": f"Detected {exact_dup_excess} exact duplicate row(s) across {len(dup_groups)} identical value group(s). Do not drop silently; report raw vs deduplicated sensitivity.",
            }
        )

    numeric_cols: List[str] = []
    categorical_cols: List[str] = []
    datetime_cols: List[str] = []

    for c in columns:
        raw_vals = [r.get(c) for r in rows]
        missing_count = sum(1 for v in raw_vals if is_missing_token(v))
        non_missing = [v for v in raw_vals if not is_missing_token(v)]
        n_valid = len(non_missing)
        base_name, unit = extract_unit_from_name(c)

        # Parse attempts
        num_vals: List[float] = []
        non_num_tokens: List[str] = []
        for v in non_missing:
            f, ok = try_parse_float(v)
            if ok and f is not None:
                num_vals.append(f)
            else:
                non_num_tokens.append(str(v).strip())

        dt_vals = [d for v in non_missing if (d := try_parse_datetime(v)) is not None]

        num_ratio = len(num_vals) / n_valid if n_valid else 0.0
        is_numeric_col = (num_ratio >= 0.85) or (len(num_vals) >= 3 and (num_ratio >= 0.70 or (unit is not None and num_ratio >= 0.60)))

        # Classify column semantic type
        col_type = "empty"
        if n_valid == 0:
            col_type = "empty"
            anomalies.append(
                {
                    "type": "all_missing_column",
                    "column": c,
                    "severity": "warn",
                    "detail": f"Column '{c}' has 100% missing values ({n_rows}/{n_rows}).",
                }
            )
        elif len(dt_vals) / n_valid >= 0.85:
            col_type = "datetime"
            datetime_cols.append(c)
        elif is_numeric_col:
            # Check if low-cardinality integer code (categorical/ordinal)
            distinct_nums = sorted(set(num_vals))
            is_all_int = all(abs(x - round(x)) < 1e-9 for x in num_vals)
            # Treat small integer labels (<= 10 distinct values and column name hints class/target/group/id or <=6 distinct)
            name_low = c.lower()
            is_label_name = any(tok in name_low for tok in ("class", "target", "label", "group", "type", "species", "category", "grade", "cultivar"))
            if is_all_int and ((len(distinct_nums) <= 6 and n_valid >= 20 and is_label_name) or (len(distinct_nums) <= 5 and is_label_name)):
                col_type = "categorical_coded"
                categorical_cols.append(c)
            else:
                col_type = "continuous"
                numeric_cols.append(c)
            if non_num_tokens:
                anomalies.append(
                    {
                        "type": "mixed_types_or_coercion",
                        "column": c,
                        "severity": "warn",
                        "count": len(non_num_tokens),
                        "sample_tokens": list(dict.fromkeys(non_num_tokens))[:10],
                        "detail": f"Numeric column '{c}' contains {len(non_num_tokens)} non-numeric token(s): {list(dict.fromkeys(non_num_tokens))[:5]}.",
                    }
                )
        else:
            col_type = "categorical"
            categorical_cols.append(c)

        profile: Dict[str, Any] = {
            "name": c,
            "base_name": base_name,
            "detected_unit": unit,
            "inferred_type": col_type,
            "n_total": n_rows,
            "n_valid": n_valid,
            "n_missing": missing_count,
            "missing_rate": round(missing_count / n_rows, 6) if n_rows else 0.0,
            "n_distinct": len(set(str(v).strip() for v in non_missing)),
        }

        if missing_count > 0:
            anomalies.append(
                {
                    "type": "missing_values",
                    "column": c,
                    "severity": "warn" if (missing_count / max(1, n_rows)) < 0.3 else "high",
                    "count": missing_count,
                    "rate": round(missing_count / max(1, n_rows), 6),
                    "detail": f"Column '{c}' has {missing_count}/{n_rows} ({100.0 * missing_count / max(1, n_rows):.1f}%) missing values.",
                }
            )

        if col_type == "continuous" and num_vals:
            s_vals = sorted(num_vals)
            n_num = len(s_vals)
            mean_v = sum(s_vals) / n_num
            var_v = sum((x - mean_v) ** 2 for x in s_vals) / (n_num - 1) if n_num > 1 else 0.0
            sd_v = math.sqrt(max(0.0, var_v))
            q25 = _quantile_sorted(s_vals, 0.25)
            med = _quantile_sorted(s_vals, 0.50)
            q75 = _quantile_sorted(s_vals, 0.75)
            iqr = q75 - q25
            lo_fence = q25 - 1.5 * iqr
            hi_fence = q75 + 1.5 * iqr
            iqr_outliers = [x for x in s_vals if x < lo_fence or x > hi_fence] if iqr > 0 else []
            # Robust MAD z-score
            abs_devs = sorted(abs(x - med) for x in s_vals)
            mad = _quantile_sorted(abs_devs, 0.50)
            mad_outliers = [x for x in s_vals if abs(0.6745 * (x - med) / mad) > 3.5] if mad > 0 else []
            skew = (
                (sum(((x - mean_v) / sd_v) ** 3 for x in s_vals) * n_num / ((n_num - 1) * (n_num - 2)))
                if (n_num > 2 and sd_v > 0)
                else 0.0
            )
            pos_vals = [x for x in s_vals if x > 0]
            orders_mag = (
                math.log10(max(pos_vals) / min(pos_vals))
                if (pos_vals and min(pos_vals) > 0 and max(pos_vals) > min(pos_vals))
                else 0.0
            )
            sentinels_found = [x for x in s_vals if x in NUMERIC_SENTINELS]
            is_constant = (n_num >= 1 and (s_vals[0] == s_vals[-1] or sd_v == 0.0))
            profile.update(
                {
                    "min": round(s_vals[0], 6),
                    "q25": round(q25, 6),
                    "median": round(med, 6),
                    "q75": round(q75, 6),
                    "max": round(s_vals[-1], 6),
                    "mean": round(mean_v, 6),
                    "sd": round(sd_v, 6),
                    "iqr": round(iqr, 6),
                    "skewness": round(skew, 4),
                    "orders_of_magnitude_positive": round(orders_mag, 3),
                    "iqr_outlier_count": len(iqr_outliers),
                    "mad_outlier_count": len(mad_outliers),
                    "has_negative": any(x < 0 for x in s_vals),
                    "has_zero": any(x == 0 for x in s_vals),
                    "is_constant": is_constant,
                }
            )
            if is_constant:
                anomalies.append(
                    {
                        "type": "zero_variance_constant",
                        "column": c,
                        "severity": "warn",
                        "constant_value": round(s_vals[0], 6),
                        "detail": f"Numeric column '{c}' has zero variance (all {n_num} valid value(s) equal {s_vals[0]:g}); excluded from default automatic x/y selection.",
                    }
                )
            if iqr_outliers:
                anomalies.append(
                    {
                        "type": "outliers",
                        "column": c,
                        "severity": "info",
                        "iqr_1_5x_count": len(iqr_outliers),
                        "mad_3_5_count": len(mad_outliers),
                        "iqr_fences": [round(lo_fence, 6), round(hi_fence, 6)],
                        "detail": f"Column '{c}' has {len(iqr_outliers)} IQR (1.5x) outlier(s) and {len(mad_outliers)} robust MAD outlier(s); retain unless physically invalid and report sensitivity.",
                    }
                )
            if sentinels_found:
                anomalies.append(
                    {
                        "type": "potential_numeric_sentinel",
                        "column": c,
                        "severity": "warn",
                        "count": len(sentinels_found),
                        "values": sorted(set(sentinels_found)),
                        "detail": f"Column '{c}' contains potential sentinel code(s) {sorted(set(sentinels_found))}; verify against data dictionary.",
                    }
                )
        elif col_type in ("categorical", "categorical_coded"):
            counts = Counter(str(v).strip() for v in non_missing)
            top_items = counts.most_common(12)
            profile["top_categories"] = [{"value": k, "count": cnt} for k, cnt in top_items]
            min_grp = min(counts.values()) if counts else 0
            if min_grp < 5 and len(counts) <= 20:
                anomalies.append(
                    {
                        "type": "small_sample",
                        "column": c,
                        "severity": "warn",
                        "min_group_n": min_grp,
                        "detail": f"Categorical column '{c}' has at least one group with n={min_grp} (< 5); show individual data points and avoid over-claiming parametric significance.",
                    }
                )
            if len(counts) > 7 and len(counts) < n_valid:
                anomalies.append(
                    {
                        "type": "high_cardinality",
                        "column": c,
                        "severity": "info",
                        "n_categories": len(counts),
                        "detail": f"Column '{c}' has {len(counts)} categories (> 7 max hue threshold); use horizontal sorted dot-plot, Top-K + Other, or faceting instead of rainbow hues.",
                    }
                )
        elif col_type == "datetime" and dt_vals:
            dt_sorted = sorted(dt_vals)
            gaps_sec = [
                (dt_sorted[i + 1] - dt_sorted[i]).total_seconds()
                for i in range(len(dt_sorted) - 1)
                if dt_sorted[i + 1] > dt_sorted[i]
            ]
            irregular = False
            if len(gaps_sec) >= 2:
                med_gap = _quantile_sorted(sorted(gaps_sec), 0.5)
                if med_gap > 0 and max(gaps_sec) > 1.8 * med_gap:
                    irregular = True
            profile["min_date"] = dt_sorted[0].isoformat()
            profile["max_date"] = dt_sorted[-1].isoformat()
            profile["irregular_intervals_detected"] = irregular
            if irregular:
                anomalies.append(
                    {
                        "type": "irregular_time_gaps",
                        "column": c,
                        "severity": "warn",
                        "detail": f"Datetime column '{c}' contains irregular sampling gaps; break connecting lines across large gaps instead of silently interpolating.",
                    }
                )

        col_profiles.append(profile)

    # Wide vs long heuristic
    table_shape_hint = "wide_multivariate" if len(numeric_cols) >= 4 else "tidy_or_long"

    return {
        "n_rows": n_rows,
        "n_cols": len(columns),
        "columns": col_profiles,
        "numeric_columns": numeric_cols,
        "categorical_columns": categorical_cols,
        "datetime_columns": datetime_cols,
        "exact_duplicate_rows": exact_dup_excess,
        "table_shape_hint": table_shape_hint,
        "anomalies": anomalies,
    }


def apply_cleaning_rules(
    columns: Sequence[str],
    rows: Sequence[Dict[str, Any]],
    rules: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Apply explicit, deterministic cleaning rules and emit full change_log.

    Supported rule keys (all optional; defaults preserve raw rows without silent dropping):
      - drop_exact_duplicates: bool (default False)
      - drop_missing_cols: list[str] (drop rows missing any of these required columns)
      - coerce_numeric_cols: list[str] (parse float; unparseable becomes None and logged)
      - replace_sentinels_with_null: list[float|str] or dict[col, list[float|str]] (explicitly convert sentinel codes like -999 or 'BDL' to None and log)
      - filter_equals: dict[str, Any]
      - filter_in: dict[str, list[Any]]
      - rename_columns: dict[str, str]
      - exclude_iqr_outliers_cols: list[str] (only when explicitly requested; default [])
    """
    rules = rules or {}
    change_log: List[Dict[str, Any]] = []
    cur_cols = list(columns)
    cur_rows = [dict(r) for r in rows]
    n_raw = len(cur_rows)

    # 1. Rename columns if explicitly requested
    rename_map = rules.get("rename_columns") or {}
    if rename_map:
        cur_cols = [rename_map.get(c, c) for c in cur_cols]
        cur_rows = [{rename_map.get(k, k): v for k, v in r.items()} for r in cur_rows]
        change_log.append(
            {
                "step": "rename_columns",
                "rule": rename_map,
                "rows_before": len(cur_rows),
                "rows_after": len(cur_rows),
            }
        )

    # 1b. Explicit sentinel-to-null replacement (opt-in only; fully logged)
    sentinel_spec = rules.get("replace_sentinels_with_null")
    if sentinel_spec:
        if isinstance(sentinel_spec, list):
            col_sentinel_map = {c: sentinel_spec for c in cur_cols}
        elif isinstance(sentinel_spec, dict):
            col_sentinel_map = {k: (v if isinstance(v, list) else [v]) for k, v in sentinel_spec.items() if k in cur_cols}
        else:
            col_sentinel_map = {}

        for col, tokens in col_sentinel_map.items():
            str_tokens = {str(t).strip().lower() for t in tokens}
            num_tokens = set()
            for t in tokens:
                ft, ok_t = try_parse_float(t)
                if ok_t and ft is not None:
                    num_tokens.add(ft)
            replaced_entries = []
            for idx, r in enumerate(cur_rows):
                raw_v = r.get(col)
                if is_missing_token(raw_v):
                    continue
                matched = str(raw_v).strip().lower() in str_tokens
                if not matched and num_tokens:
                    fv, ok_v = try_parse_float(raw_v)
                    if ok_v and fv is not None and any(abs(fv - nt) <= 1e-9 for nt in num_tokens):
                        matched = True
                if matched:
                    replaced_entries.append({"row_index": idx, "raw_value": str(raw_v)})
                    r[col] = None
            if replaced_entries:
                change_log.append(
                    {
                        "step": "replace_sentinels_with_null",
                        "column": col,
                        "sentinels": tokens,
                        "cells_replaced_with_null": len(replaced_entries),
                        "sample_replaced": replaced_entries[:10],
                        "rows_before": len(cur_rows),
                        "rows_after": len(cur_rows),
                    }
                )

    # 2. Numeric coercion (explicitly logs every coerced/invalid cell)
    coerce_cols = rules.get("coerce_numeric_cols") or []
    for col in coerce_cols:
        if col not in cur_cols:
            continue
        invalid_entries = []
        for idx, r in enumerate(cur_rows):
            raw_v = r.get(col)
            if is_missing_token(raw_v):
                r[col] = None
                continue
            f, ok = try_parse_float(raw_v)
            if ok:
                r[col] = f
            else:
                invalid_entries.append({"row_index": idx, "raw_value": str(raw_v)})
                r[col] = None
        change_log.append(
            {
                "step": "coerce_numeric",
                "column": col,
                "invalid_coerced_to_null": len(invalid_entries),
                "sample_invalid": invalid_entries[:10],
                "rows_before": len(cur_rows),
                "rows_after": len(cur_rows),
            }
        )

    # 3. Exact deduplication (opt-in only!)
    if rules.get("drop_exact_duplicates", False):
        before = len(cur_rows)
        seen = set()
        deduped = []
        dropped_indices = []
        for idx, r in enumerate(cur_rows):
            sig = tuple("" if is_missing_token(r.get(c)) else str(r.get(c)).strip() for c in cur_cols)
            if sig in seen:
                dropped_indices.append(idx)
            else:
                seen.add(sig)
                deduped.append(r)
        cur_rows = deduped
        change_log.append(
            {
                "step": "drop_exact_duplicates",
                "rows_before": before,
                "rows_after": len(cur_rows),
                "rows_removed": before - len(cur_rows),
                "sample_removed_indices": dropped_indices[:20],
            }
        )

    # 4. Equality / membership filters
    for col, target in (rules.get("filter_equals") or {}).items():
        if col not in cur_cols:
            continue
        before = len(cur_rows)
        cur_rows = [r for r in cur_rows if str(r.get(col)).strip() == str(target).strip()]
        change_log.append(
            {
                "step": "filter_equals",
                "column": col,
                "value": target,
                "rows_before": before,
                "rows_after": len(cur_rows),
                "rows_removed": before - len(cur_rows),
            }
        )

    for col, allowed in (rules.get("filter_in") or {}).items():
        if col not in cur_cols:
            continue
        allowed_set = {str(x).strip() for x in allowed}
        before = len(cur_rows)
        cur_rows = [r for r in cur_rows if str(r.get(col)).strip() in allowed_set]
        change_log.append(
            {
                "step": "filter_in",
                "column": col,
                "allowed": list(allowed),
                "rows_before": before,
                "rows_after": len(cur_rows),
                "rows_removed": before - len(cur_rows),
            }
        )

    # 5. Drop rows missing required analysis columns
    drop_missing_cols = [c for c in (rules.get("drop_missing_cols") or []) if c in cur_cols]
    if drop_missing_cols:
        before = len(cur_rows)
        kept = []
        dropped_missing = []
        for idx, r in enumerate(cur_rows):
            if any(is_missing_token(r.get(c)) for c in drop_missing_cols):
                dropped_missing.append(idx)
            else:
                kept.append(r)
        cur_rows = kept
        change_log.append(
            {
                "step": "drop_missing_required_columns",
                "columns": drop_missing_cols,
                "rows_before": before,
                "rows_after": len(cur_rows),
                "rows_removed": before - len(cur_rows),
                "sample_removed_indices": dropped_missing[:20],
            }
        )

    # 6. Optional explicit IQR outlier exclusion (never default!)
    for col in (rules.get("exclude_iqr_outliers_cols") or []):
        if col not in cur_cols:
            continue
        vals = sorted(f for r in cur_rows if (res := try_parse_float(r.get(col)))[1] and (f := res[0]) is not None)
        if len(vals) < 4:
            continue
        q25 = _quantile_sorted(vals, 0.25)
        q75 = _quantile_sorted(vals, 0.75)
        iqr = q75 - q25
        if iqr <= 0:
            continue
        lo, hi = q25 - 1.5 * iqr, q75 + 1.5 * iqr
        before = len(cur_rows)
        kept = []
        for r in cur_rows:
            f, ok = try_parse_float(r.get(col))
            if not ok or f is None or (lo <= f <= hi):
                kept.append(r)
        cur_rows = kept
        change_log.append(
            {
                "step": "exclude_iqr_outliers",
                "column": col,
                "fences": [round(lo, 6), round(hi, 6)],
                "rows_before": before,
                "rows_after": len(cur_rows),
                "rows_removed": before - len(cur_rows),
            }
        )

    return {
        "columns": cur_cols,
        "rows": cur_rows,
        "n_raw": n_raw,
        "n_clean": len(cur_rows),
        "rules_applied": rules,
        "change_log": change_log,
    }


def write_csv(path: str | Path, columns: Sequence[str], rows: Sequence[Dict[str, Any]]) -> None:
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    with p.open("w", encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=list(columns))
        writer.writeheader()
        for r in rows:
            writer.writerow({c: ("" if r.get(c) is None else r.get(c)) for c in columns})
