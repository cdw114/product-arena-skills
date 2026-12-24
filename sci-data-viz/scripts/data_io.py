#!/usr/bin/env python3
"""Deterministic, auditable data I/O, SQLite read-only auditor, unit converter, and cleaning engine.

Works with pure Python stdlib (csv, json, sqlite3, decimal, zipfile) and seamlessly interoperates
with pandas/numpy/openpyxl when installed. Never silently drops, imputes, or mutates data.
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
from decimal import Decimal, InvalidOperation, getcontext
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

getcontext().prec = 50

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
    "bdl",
    "lod",
    "<lod",
    "<loq",
    "未知",
    "缺失",
    "无",
}

NUMERIC_SENTINELS = {-999.0, -9999.0, 9999.0, 99999.0}

CENSORED_RE = re.compile(
    r"^\s*(<=|>=|<|>|≤|≥)\s*([+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?)(?:\s*([A-Za-z%/°℃μµ\^\-\.\u00B2\u00B3\u2070-\u2079]+))?\s*$"
)
CENSORED_TAG_RE = re.compile(r"^\s*(?:<\s*(?:lod|loq|dl|mdl)|>\s*(?:uloq|ulod)|bdl|nd|n\.d\.)\s*(?:\(([^)]+)\))?\s*$", re.IGNORECASE)

UNIT_PATTERNS = [
    re.compile(r"\(([^()]{1,42})\)\s*$"),
    re.compile(r"\[([^\[\]]{1,42})\]\s*$"),
    re.compile(r"（([^（）]{1,42})）\s*$"),
    re.compile(r"【([^【】]{1,42})】\s*$"),
    re.compile(r",\s*([A-Za-z%/°℃μµ0-9\^\-\.\s]{1,28})\s*$"),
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

# Canonical case-sensitive SI unit scale factors (dimension -> {unit_key: Decimal factor to base})
_UNIT_ALIASES: Dict[str, str] = {
    "µg/l": "ug/L",
    "μg/l": "ug/L",
    "ug/l": "ug/L",
    "mcg/l": "ug/L",
    "ng/l": "ng/L",
    "mg/l": "mg/L",
    "g/l": "g/L",
    "mg/dl": "mg/dL",
    "mg/ml": "mg/mL",
    "ug/ml": "ug/mL",
    "µg/ml": "ug/mL",
    "μg/ml": "ug/mL",
    "kg in a m^3 mixture": "kg/m³",
    "kg/m^3": "kg/m³",
    "kg/m3": "kg/m³",
    "kg·m⁻³": "kg/m³",
    "mpa, megapascals": "MPa",
    "megapascals": "MPa",
    "kpa": "kPa",
    "pa": "Pa",
    "gpa": "GPa",
    "bar": "bar",
    "ug/g": "ug/g",
    "µg/g": "ug/g",
    "μg/g": "ug/g",
    "mg/kg": "mg/kg",
    "g/kg": "g/kg",
    "ug/kg": "ug/kg",
    "µg/kg": "ug/kg",
    "μg/kg": "ug/kg",
    "mmol/l": "mmol/L",
    "umol/l": "umol/L",
    "µmol/l": "umol/L",
    "μmol/l": "umol/L",
    "mol/l": "mol/L",
    "nmol/l": "nmol/L",
    "℃": "°C",
    "degc": "°C",
    "°c": "°C",
    "degf": "°F",
    "°f": "°F",
}

_UNIT_DIMENSIONS: Dict[str, Tuple[str, Decimal]] = {
    # Mass concentration (base = mg/L)
    "ng/L": ("mass_conc", Decimal("1e-6")),
    "ug/L": ("mass_conc", Decimal("1e-3")),
    "mg/L": ("mass_conc", Decimal("1")),
    "mg/dL": ("mass_conc", Decimal("10")),
    "g/L": ("mass_conc", Decimal("1000")),
    "mg/mL": ("mass_conc", Decimal("1000")),
    "ug/mL": ("mass_conc", Decimal("1")),
    # Molar concentration (base = mmol/L)
    "nmol/L": ("molar_conc", Decimal("1e-6")),
    "umol/L": ("molar_conc", Decimal("1e-3")),
    "mmol/L": ("molar_conc", Decimal("1")),
    "mol/L": ("molar_conc", Decimal("1000")),
    # Mass fraction (base = mg/kg == ppm mass)
    "ug/kg": ("mass_frac", Decimal("1e-3")),
    "mg/kg": ("mass_frac", Decimal("1")),
    "ug/g": ("mass_frac", Decimal("1")),
    "g/kg": ("mass_frac", Decimal("1000")),
    # Mass (base = mg)
    "ng": ("mass", Decimal("1e-6")),
    "ug": ("mass", Decimal("1e-3")),
    "µg": ("mass", Decimal("1e-3")),
    "μg": ("mass", Decimal("1e-3")),
    "mg": ("mass", Decimal("1")),
    "g": ("mass", Decimal("1000")),
    "kg": ("mass", Decimal("1000000")),
    # Length (base = mm)
    "nm": ("length", Decimal("1e-6")),
    "um": ("length", Decimal("1e-3")),
    "µm": ("length", Decimal("1e-3")),
    "μm": ("length", Decimal("1e-3")),
    "mm": ("length", Decimal("1")),
    "cm": ("length", Decimal("10")),
    "m": ("length", Decimal("1000")),
    # Pressure (case-sensitive! mPa != MPa, base = Pa)
    "mPa": ("pressure", Decimal("1e-3")),
    "Pa": ("pressure", Decimal("1")),
    "kPa": ("pressure", Decimal("1000")),
    "MPa": ("pressure", Decimal("1000000")),
    "GPa": ("pressure", Decimal("1000000000")),
    "bar": ("pressure", Decimal("100000")),
    # Time (base = s)
    "ms": ("time", Decimal("1e-3")),
    "s": ("time", Decimal("1")),
    "sec": ("time", Decimal("1")),
    "min": ("time", Decimal("60")),
    "h": ("time", Decimal("3600")),
    "hr": ("time", Decimal("3600")),
    "day": ("time", Decimal("86400")),
    "d": ("time", Decimal("86400")),
}


def sanitize_json(obj: Any) -> Any:
    """Recursively replace NaN/Infinity floats with None so JSON serialization is strictly RFC 8259 valid."""
    if isinstance(obj, float):
        if math.isnan(obj) or math.isinf(obj):
            return None
        return obj
    if isinstance(obj, Decimal):
        f = float(obj)
        return None if (math.isnan(f) or math.isinf(f)) else f
    if isinstance(obj, dict):
        return {str(k): sanitize_json(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [sanitize_json(v) for v in obj]
    return obj


def dumps_strict_json(obj: Any, *, indent: int = 2) -> str:
    return json.dumps(sanitize_json(obj), ensure_ascii=False, indent=indent, allow_nan=False)


def normalize_unit_token(unit: Optional[str]) -> Optional[str]:
    if unit is None:
        return None
    u = str(unit).strip()
    if not u:
        return None
    # Preserve case-sensitive pressure tokens first (mPa vs MPa)
    if u in ("mPa", "MPa", "kPa", "GPa", "Pa"):
        return u
    u_mu = u.replace("μ", "u").replace("µ", "u")
    if u in _UNIT_DIMENSIONS:
        return u
    if u_mu in _UNIT_DIMENSIONS:
        return u_mu
    low = u.lower()
    if low in _UNIT_ALIASES:
        return _UNIT_ALIASES[low]
    return u


def convert_unit_value(val: float | str | Decimal, from_unit: str, to_unit: str) -> Tuple[Optional[float], Optional[str]]:
    """50-digit Decimal exact unit conversion; returns (converted_float, error_or_None)."""
    fu = normalize_unit_token(from_unit)
    tu = normalize_unit_token(to_unit)
    if not fu or not tu:
        return None, f"Missing unit for conversion ({from_unit} -> {to_unit})."
    try:
        d = Decimal(str(val).strip())
    except (InvalidOperation, ValueError):
        return None, f"Non-decimal numeric value: {val!r}"
    if fu == tu:
        return float(d), None
    # Affine temperatures
    if fu in ("°C", "K", "°F") and tu in ("°C", "K", "°F"):
        if fu == "°C":
            c = d
        elif fu == "K":
            c = d - Decimal("273.15")
        else:
            c = (d - Decimal("32")) * Decimal("5") / Decimal("9")
        if tu == "°C":
            res = c
        elif tu == "K":
            res = c + Decimal("273.15")
        else:
            res = c * Decimal("9") / Decimal("5") + Decimal("32")
        return float(res), None

    f_info = _UNIT_DIMENSIONS.get(fu)
    t_info = _UNIT_DIMENSIONS.get(tu)
    if not f_info or not t_info:
        return None, f"Unsupported unit conversion: '{from_unit}' -> '{to_unit}'."
    if f_info[0] != t_info[0]:
        return None, f"Incompatible unit dimensions: '{from_unit}' ({f_info[0]}) vs '{to_unit}' ({t_info[0]})."
    res = d * f_info[1] / t_info[1]
    return float(res), None


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def extract_unit_from_name(col_name: str) -> Tuple[str, Optional[str]]:
    """Return (clean_base_name, normalized_unit_or_None) from a column header.

    Handles double-parenthesis scientific headers such as:
      - 'Cement (component 1)(kg in a m^3 mixture)' -> ('Cement', 'kg/m³')
      - 'Concrete compressive strength(MPa, megapascals)' -> ('Concrete compressive strength', 'MPa')
      - 'CO₂通量 (mmol·m⁻²·h⁻¹)' -> ('CO₂通量', 'mmol·m⁻²·h⁻¹')
    """
    s = str(col_name).strip()
    unit_found: Optional[str] = None
    base = s
    for pat in UNIT_PATTERNS:
        m = pat.search(s)
        if m:
            candidate = m.group(1).strip()
            low_cand = candidate.lower()
            is_known_long_unit = (
                low_cand in _UNIT_ALIASES
                or any(tok in low_cand for tok in ("kg", "mpa", "kpa", "g/l", "mg/l", "mol", "m^3", "m³", "day", "hour", "ppm", "%"))
            )
            if candidate and (len(candidate.split()) <= 4 or is_known_long_unit):
                base = s[: m.start()].strip(" _-,")
                unit_found = normalize_unit_token(candidate) or candidate
                break
    # Strip trailing parenthetical component index annotations like '(component 1)' from display base name
    base_clean = re.sub(r"\s*\(component\s*\d+\)\s*$", "", base, flags=re.IGNORECASE).strip(" _-,")
    return (base_clean or base or s), unit_found


def detect_encoding(path: Path) -> str:
    """Detect text encoding including BOM-less UTF-16 LE/BE, UTF-8/BOM, GB18030, Shift-JIS, Big5, CP1252."""
    raw = path.read_bytes()
    if not raw:
        return "utf-8"
    if raw.startswith(b"\xef\xbb\xbf"):
        return "utf-8-sig"
    if raw.startswith(b"\xff\xfe"):
        return "utf-16-le"
    if raw.startswith(b"\xfe\xff"):
        return "utf-16-be"

    # BOM-less UTF-16 heuristic via even/odd NUL byte cadence
    sample = raw[:4096]
    if len(sample) >= 8 and (len(sample) % 2 == 0 or len(raw) % 2 == 0):
        even_nul = sum(1 for i in range(0, len(sample), 2) if sample[i] == 0)
        odd_nul = sum(1 for i in range(1, len(sample), 2) if sample[i] == 0)
        half = max(1, len(sample) // 2)
        if odd_nul / half > 0.25 and even_nul / half < 0.05:
            try:
                dec = raw.decode("utf-16-le")
                if "\x00" not in dec:
                    return "utf-16-le"
            except UnicodeDecodeError:
                pass
        if even_nul / half > 0.25 and odd_nul / half < 0.05:
            try:
                dec = raw.decode("utf-16-be")
                if "\x00" not in dec:
                    return "utf-16-be"
            except UnicodeDecodeError:
                pass

    try:
        dec = raw.decode("utf-8")
        if "\x00" not in dec:
            return "utf-8"
    except UnicodeDecodeError:
        pass

    # Score CJK and Western legacy encodings by valid decode & script naturalness
    best_enc = "latin-1"
    best_score = -1e9
    for enc in ("gb18030", "shift_jis", "big5", "cp1252"):
        try:
            txt = raw.decode(enc)
        except UnicodeDecodeError:
            continue
        if "\x00" in txt or "\ufffd" in txt:
            continue
        cjk = sum(1 for ch in txt if 0x4E00 <= ord(ch) <= 0x9FFF)
        kana = sum(1 for ch in txt if (0x3040 <= ord(ch) <= 0x30FF))
        latin_ext = sum(1 for ch in txt if 0x00A0 <= ord(ch) <= 0x00FF)
        ctrl = sum(1 for ch in txt if ord(ch) < 32 and ch not in ("\n", "\r", "\t"))
        if enc == "shift_jis":
            sc = kana * 4.0 + cjk * 1.2 - ctrl * 50.0
        elif enc == "gb18030":
            sc = cjk * 2.5 - ctrl * 50.0
        elif enc == "big5":
            sc = cjk * 2.2 - ctrl * 50.0
        else:
            sc = latin_ext * 1.5 - ctrl * 50.0
        if sc > best_score:
            best_score = sc
            best_enc = enc
    return best_enc


def is_missing_token(val: Any) -> bool:
    if val is None:
        return True
    if isinstance(val, float) and math.isnan(val):
        return True
    if isinstance(val, str):
        return val.strip().lower() in SENTINEL_MISSING
    return False


def parse_censored_token(val: Any) -> Optional[Dict[str, Any]]:
    """Detect left/right censored scientific readings such as '<0.05', '<LOD', '>1200' without imputing 0."""
    if not isinstance(val, str):
        return None
    s = val.strip()
    if not s:
        return None
    m = CENSORED_RE.match(s)
    if m:
        op, num_s, unit_s = m.group(1), m.group(2), m.group(3)
        direction = "left" if op in ("<", "<=", "≤") else "right"
        try:
            bound = float(num_s)
        except ValueError:
            bound = None
        return {
            "raw": s,
            "operator": op,
            "direction": direction,
            "bound": bound,
            "unit": normalize_unit_token(unit_s) if unit_s else None,
        }
    m2 = CENSORED_TAG_RE.match(s)
    if m2:
        direction = "right" if s.lstrip().startswith(">") else "left"
        bound = None
        if m2.group(1):
            try:
                bound = float(re.sub(r"[^0-9eE.+\-]", "", m2.group(1)))
            except ValueError:
                bound = None
        return {"raw": s, "operator": "<" if direction == "left" else ">", "direction": direction, "bound": bound, "unit": None}
    return None


def try_parse_float(val: Any) -> Tuple[Optional[float], bool]:
    """Return (float_value, parsed_ok). Strips thousand commas and whitespace; rejects censored tokens."""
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
    if parse_censored_token(s) is not None:
        return None, False
    # Support Lancet/scientific middle-dot decimal (e.g. '1·59') and Unicode minus
    s_clean = s.replace("\u2212", "-").replace("·", ".").replace(",", "")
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


def _is_preamble_line(line: str) -> bool:
    s = line.strip()
    if not s:
        return True
    if s.startswith(("#", "//", "/*", "※")):
        return True
    return False


def _is_footer_row(row: Sequence[str], expected_cols: int) -> bool:
    """Detect single-cell explanatory footer/note lines at bottom of scientific CSVs without dropping valid data."""
    non_empty = [c.strip() for c in row if str(c).strip() != ""]
    if not non_empty:
        return True
    first = non_empty[0]
    first_low = first.lower()
    if expected_cols >= 2 and len(non_empty) == 1:
        if first.startswith(("#", "注", "备注", "说明", "来源", "合计", "总计", "*")):
            return True
        if any(first_low.startswith(p) for p in ("note:", "notes:", "source:", "footnote", "remark", "total:", "summary:")):
            return True
    if first.startswith(("备注：", "备注:", "注：", "注:", "说明：", "说明:")):
        return True
    return False


def _detect_delimiter(sample_lines: Sequence[str], suffix: str) -> str:
    if suffix.lower() == ".tsv":
        return "\t"
    lines = [ln for ln in sample_lines if ln.strip() and not _is_preamble_line(ln)][:12]
    if not lines:
        return ","
    candidates = [",", "\t", ";", "|"]
    scores: Dict[str, float] = {}
    for d in candidates:
        counts = [ln.count(d) for ln in lines]
        if counts[0] > 0 and min(counts) == max(counts):
            scores[d] = counts[0] * 10.0
        elif counts[0] > 0:
            consistent = sum(1 for c in counts if c == counts[0])
            scores[d] = consistent * 2.0 + sum(counts) * 0.2
    if not scores:
        return ","
    return max(scores, key=lambda k: scores[k])


def _col_letters_to_idx(ref: str) -> int:
    letters = "".join(ch for ch in ref if ch.isalpha()).upper()
    idx = 0
    for ch in letters:
        idx = idx * 26 + (ord(ch) - ord("A") + 1)
    return max(0, idx - 1)


def _normalize_xlsx_target(target: str) -> str:
    t = str(target).strip().replace("\\", "/")
    if t.startswith("/"):
        t = t.lstrip("/")
    while t.startswith("./"):
        t = t[2:]
    if not t.startswith("xl/"):
        t = "xl/" + t
    return t


def _read_xlsx_stdlib_all_sheets(path: Path) -> Dict[str, List[List[Any]]]:
    ns_main = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
    ns_rel = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
    ns_pkg_rel = "http://schemas.openxmlformats.org/package/2006/relationships"

    with zipfile.ZipFile(path, "r") as zf:
        names_in_zip = set(zf.namelist())
        shared_strings: List[str] = []
        if "xl/sharedStrings.xml" in names_in_zip:
            ss_root = ET.fromstring(zf.read("xl/sharedStrings.xml"))
            for si in ss_root.findall(f"{{{ns_main}}}si"):
                shared_strings.append("".join(t.text or "" for t in si.iter(f"{{{ns_main}}}t")))

        rel_map: Dict[str, str] = {}
        if "xl/_rels/workbook.xml.rels" in names_in_zip:
            rel_root = ET.fromstring(zf.read("xl/_rels/workbook.xml.rels"))
            for rel in rel_root.findall(f"{{{ns_pkg_rel}}}Relationship"):
                rid = rel.attrib.get("Id", "")
                tgt = rel.attrib.get("Target", "")
                if rid and tgt:
                    rel_map[rid] = _normalize_xlsx_target(tgt)

        wb_root = ET.fromstring(zf.read("xl/workbook.xml"))
        sheet_entries: List[Tuple[str, str]] = []
        low_map = {z.lower(): z for z in names_in_zip}
        for sh in wb_root.findall(f".//{{{ns_main}}}sheet"):
            sname = sh.attrib.get("name", "Sheet")
            rid = sh.attrib.get(f"{{{ns_rel}}}id", "")
            member = rel_map.get(rid)
            if member and member in names_in_zip:
                sheet_entries.append((sname, member))
            elif member and member.lower() in low_map:
                sheet_entries.append((sname, low_map[member.lower()]))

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
            grids = _read_xlsx_stdlib_all_sheets(path)
            return {sname: _grid_to_columns_rows(grid) for sname, grid in grids.items()}, "stdlib_xlsx_xml"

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
    """Load CSV/TSV/JSON/JSONL/SQLite/XLSX into a uniform auditable table dict."""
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
                "SELECT type, name FROM sqlite_master WHERE type IN ('table','view') AND name NOT LIKE 'sqlite_%' ORDER BY CASE type WHEN 'table' THEN 0 ELSE 1 END, name"
            )
            objects = cur.fetchall()
            valid_tables: List[Tuple[str, int]] = []
            for obj_t, obj_n in objects:
                try:
                    cur.execute(f'SELECT COUNT(*) FROM "{obj_n}"')
                    cnt = int(cur.fetchone()[0])
                    valid_tables.append((obj_n, cnt))
                except sqlite3.Error as exc:
                    warnings.append(f"Isolated broken SQLite {obj_t} '{obj_n}': {exc}")
            if not valid_tables:
                raise ValueError(f"SQLite database has no readable user tables: {p}")
            valid_names = [t[0] for t in valid_tables]
            if table:
                if table not in valid_names:
                    raise ValueError(f"Table '{table}' not readable in {p}. Readable: {valid_names}")
                chosen = table
            else:
                # Pick largest non-metadata table by default
                non_meta = [t for t in valid_tables if not any(k in t[0].lower() for k in ("metadata", "dict", "schema"))]
                pool = non_meta or valid_tables
                chosen = max(pool, key=lambda x: x[1])[0]
                if len(valid_tables) > 1:
                    warnings.append(f"Multiple SQLite tables present {valid_names}; loaded '{chosen}'.")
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
        # Strip leading BOM char if present after utf-16 decode
        if text.startswith("\ufeff"):
            text = text[1:]
        raw_text_lines = text.splitlines()
        preamble_lines: List[str] = []
        body_start = 0
        while body_start < len(raw_text_lines) and _is_preamble_line(raw_text_lines[body_start]):
            if raw_text_lines[body_start].strip():
                preamble_lines.append(raw_text_lines[body_start].strip())
            body_start += 1
        active_lines = raw_text_lines[body_start:]
        if preamble_lines:
            warnings.append(f"Stripped {len(preamble_lines)} preamble comment/note line(s) before CSV header.")

        delim = _detect_delimiter(active_lines, p.suffix)
        reader = csv.reader(active_lines, delimiter=delim)
        raw_lines = [r for r in reader if any(cell.strip() != "" for cell in r)]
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
                "stripped_preamble_lines": preamble_lines,
                "stripped_footer_lines": [],
                "warnings": warnings + ["File is empty."],
            }
        raw_header = [c.strip() for c in raw_lines[0]]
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

        data_lines = list(raw_lines[1:])
        footer_lines: List[str] = []
        while data_lines and _is_footer_row(data_lines[-1], len(cols)):
            footer_lines.insert(0, delim.join(data_lines.pop()).strip())
        if footer_lines:
            warnings.append(f"Stripped {len(footer_lines)} trailing footer/note line(s) after data rows.")

        rows = []
        ragged = 0
        for row in data_lines:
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
            "stripped_preamble_lines": preamble_lines,
            "stripped_footer_lines": footer_lines,
            "warnings": warnings,
        }

    if ext == "json":
        enc = detect_encoding(p)
        obj = json.loads(p.read_text(encoding=enc))
        if isinstance(obj, list):
            records = obj
        elif isinstance(obj, dict):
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
            if sheet == 0 and len(sheet_names) > 1:
                first_n = len(sheets_map[chosen_sheet][1])
                largest_sheet = max(sheet_names, key=lambda s: (len(sheets_map[s][1]), len(sheets_map[s][0])))
                largest_n = len(sheets_map[largest_sheet][1])
                if first_n < 5 and largest_n >= 5 and largest_sheet != chosen_sheet:
                    warnings.append(
                        f"Multiple Excel sheets present {sheet_names}; Sheet 0 '{chosen_sheet}' has only {first_n} row(s), "
                        f"so selected largest data sheet '{largest_sheet}' ({largest_n} rows)."
                    )
                    chosen_sheet = largest_sheet
                else:
                    warnings.append(f"Multiple Excel sheets present {sheet_names}; loaded '{chosen_sheet}'.")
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
    """Read-only full schema + broken-view isolation + typeof() storage-class audit of a SQLite database."""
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
        broken_views: List[Dict[str, Any]] = []
        for obj_type, name, create_sql in objects:
            try:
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

                # Dynamic SQLite typeof() storage-class audit on declared numeric columns
                typeof_anomalies: List[Dict[str, Any]] = []
                for col_def in cols:
                    decl = str(col_def.get("declared_type") or "").upper()
                    if any(tok in decl for tok in ("REAL", "INT", "NUM", "FLOA", "DOUB", "DEC")):
                        cname = col_def["name"]
                        cur.execute(f'SELECT typeof("{cname}"), COUNT(*) FROM "{name}" GROUP BY typeof("{cname}")')
                        type_dist = {str(r[0]): int(r[1]) for r in cur.fetchall()}
                        if type_dist.get("text", 0) > 0:
                            cur.execute(
                                f'SELECT rowid, "{cname}" FROM "{name}" WHERE typeof("{cname}") = \'text\' LIMIT 10'
                            )
                            samples = [{"rowid": int(r[0]), "value": r[1]} for r in cur.fetchall()]
                            typeof_anomalies.append(
                                {
                                    "table": name,
                                    "column": cname,
                                    "declared_type": decl,
                                    "typeof_counts": type_dist,
                                    "text_count": type_dist["text"],
                                    "samples": samples,
                                    "detail": f"SQLite numeric column '{name}.{cname}' ({decl}) contains {type_dist['text']} TEXT cell(s): {[s['value'] for s in samples[:5]]}.",
                                }
                            )

                tables_info.append(
                    {
                        "type": obj_type,
                        "name": name,
                        "row_count": row_count,
                        "columns": cols,
                        "foreign_keys": fks,
                        "create_sql": create_sql,
                        "sample_rows": sample_rows,
                        "typeof_anomalies": typeof_anomalies,
                    }
                )
            except sqlite3.Error as exc:
                broken_views.append(
                    {
                        "type": obj_type,
                        "name": name,
                        "error": str(exc),
                        "detail": f"Isolated broken SQLite {obj_type} '{name}' without aborting database inspection: {exc}",
                    }
                )
        return {
            "path": str(p),
            "sha256": sha256_file(p),
            "tables": tables_info,
            "broken_views": broken_views,
        }
    finally:
        conn.close()


def _cell_equal(a: Any, b: Any, tol: float = 1e-6) -> bool:
    if is_missing_token(a) and is_missing_token(b):
        return True
    fa, oka = try_parse_float(a)
    fb, okb = try_parse_float(b)
    if oka and okb and fa is not None and fb is not None:
        return abs(fa - fb) <= max(tol, tol * max(abs(fa), abs(fb)))
    return str(a).strip() == str(b).strip()


def reconcile_tabular_vs_sqlite(
    primary_cols: Sequence[str],
    primary_rows: Sequence[Dict[str, Any]],
    sqlite_path: Path,
    sqlite_table: str,
) -> Dict[str, Any]:
    """Perform cell-by-cell content reconciliation between a tabular snapshot and a SQLite table."""
    loaded_db = load_tabular(sqlite_path, fmt="sqlite", table=sqlite_table)
    db_cols = loaded_db["columns"]
    db_rows = loaded_db["rows"]
    shared_cols = [c for c in primary_cols if c in db_cols]
    row_count_match = len(primary_rows) == len(db_rows)
    if not shared_cols:
        return {
            "table": sqlite_table,
            "comparable": False,
            "primary_rows": len(primary_rows),
            "sqlite_rows": len(db_rows),
            "row_count_match": row_count_match,
            "shared_columns": [],
            "equal": False,
            "differing_row_count": 0,
            "differing_row_indices_1based": [],
            "sample_diffs": [],
        }

    min_n = min(len(primary_rows), len(db_rows))
    diff_rows: List[int] = []
    sample_diffs: List[Dict[str, Any]] = []
    for idx in range(min_n):
        pr = primary_rows[idx]
        dr = db_rows[idx]
        row_diffs: Dict[str, Dict[str, Any]] = {}
        for col in shared_cols:
            if not _cell_equal(pr.get(col), dr.get(col)):
                row_diffs[col] = {"primary": pr.get(col), "sqlite": dr.get(col)}
        if row_diffs:
            r1 = idx + 1
            diff_rows.append(r1)
            if len(sample_diffs) < 12:
                sample_diffs.append({"row_1based": r1, "diffs": row_diffs})

    if len(primary_rows) != len(db_rows):
        for idx in range(min_n, max(len(primary_rows), len(db_rows))):
            diff_rows.append(idx + 1)

    equal = row_count_match and len(diff_rows) == 0 and len(shared_cols) == len(primary_cols)
    return {
        "table": sqlite_table,
        "comparable": True,
        "primary_rows": len(primary_rows),
        "sqlite_rows": len(db_rows),
        "row_count_match": row_count_match,
        "shared_columns": shared_cols,
        "equal": equal,
        "differing_row_count": len(diff_rows),
        "differing_row_indices_1based": diff_rows[:100],
        "sample_diffs": sample_diffs,
    }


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


def _is_id_column_name(col_name: str) -> bool:
    low = col_name.lower().strip()
    if low in ("id", "row_id", "index", "sample_id", "record_id", "run_id", "specimen_id", "subject_id", "patient_id", "编号", "样本编号", "序号"):
        return True
    if low.endswith("_id") and not any(tok in low for tok in ("acid", "lipid", "solid", "fluid", "valid")):
        return True
    return False


def _is_unit_column(col_name: str, non_missing: Sequence[Any]) -> bool:
    low = col_name.lower().strip()
    if not non_missing:
        return False
    name_hint = any(tok in low for tok in ("unit", "单位", "uom"))
    normed = [normalize_unit_token(str(v)) for v in non_missing]
    recognized = sum(1 for u in normed if u in _UNIT_DIMENSIONS or u in ("°C", "K", "°F", "%", "ppm", "ppb", "kg/m³"))
    ratio = recognized / max(1, len(non_missing))
    return (name_hint and ratio >= 0.5) or (ratio >= 0.9 and len(set(normed)) <= 8)


def detect_adjacent_unit_pairs(columns: Sequence[str], rows: Sequence[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Detect (measurement_col, unit_col) pairs where values use mixed convertible SI units."""
    pairs: List[Dict[str, Any]] = []
    for idx, ucol in enumerate(columns):
        raw_u = [r.get(ucol) for r in rows if not is_missing_token(r.get(ucol))]
        if not _is_unit_column(ucol, raw_u):
            continue
        norm_counts = Counter(normalize_unit_token(str(v)) for v in raw_u)
        valid_u = [u for u in norm_counts if u in _UNIT_DIMENSIONS or u in ("°C", "K", "°F")]
        if len(valid_u) < 2:
            continue
        # Verify convertible same dimension
        dims = {_UNIT_DIMENSIONS[u][0] if u in _UNIT_DIMENSIONS else "temp" for u in valid_u}
        if len(dims) != 1:
            continue
        # Match preceding numeric column
        if idx > 0:
            mcol = columns[idx - 1]
            m_vals = [try_parse_float(r.get(mcol))[1] for r in rows if not is_missing_token(r.get(mcol))]
            if m_vals and (sum(m_vals) / len(m_vals)) >= 0.6:
                target_unit = norm_counts.most_common(1)[0][0]
                pairs.append(
                    {
                        "value_column": mcol,
                        "unit_column": ucol,
                        "detected_units": dict(norm_counts),
                        "suggested_target_unit": target_unit,
                        "dimension": next(iter(dims)),
                    }
                )
    return pairs


def profile_table(columns: Sequence[str], rows: Sequence[Dict[str, Any]]) -> Dict[str, Any]:
    """Compute exact column types, missingness, censoring, duplicates, outliers, skewness, units, and anomalies."""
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
                "detail": f"Detected {exact_dup_excess} exact duplicate row(s) across {len(dup_groups)} group(s). Retain raw rows and report deduplicated sensitivity.",
            }
        )

    unit_pairs = detect_adjacent_unit_pairs(columns, rows)
    unit_col_names = {p["unit_column"] for p in unit_pairs}
    for up in unit_pairs:
        anomalies.append(
            {
                "type": "mixed_units_column",
                "severity": "high",
                "column": up["value_column"],
                "unit_column": up["unit_column"],
                "detected_units": up["detected_units"],
                "suggested_target_unit": up["suggested_target_unit"],
                "detail": (
                    f"Column '{up['value_column']}' uses mixed units in '{up['unit_column']}': {up['detected_units']}. "
                    f"Unify to '{up['suggested_target_unit']}' via cleaning_rules.unify_units before statistics/plotting."
                ),
            }
        )

    numeric_cols: List[str] = []
    categorical_cols: List[str] = []
    datetime_cols: List[str] = []
    id_cols: List[str] = []
    high_missing_cols: List[str] = []

    for c in columns:
        raw_vals = [r.get(c) for r in rows]
        missing_count = sum(1 for v in raw_vals if is_missing_token(v))
        non_missing = [v for v in raw_vals if not is_missing_token(v)]
        n_valid = len(non_missing)
        base_name, unit = extract_unit_from_name(c)

        # Parse attempts + censored tracking
        num_vals: List[float] = []
        censored_entries: List[Dict[str, Any]] = []
        non_num_tokens: List[str] = []
        for idx_r, v in enumerate(raw_vals):
            if is_missing_token(v):
                continue
            cens = parse_censored_token(v)
            if cens is not None:
                censored_entries.append({"row_1based": idx_r + 1, **cens})
                continue
            f, ok = try_parse_float(v)
            if ok and f is not None:
                num_vals.append(f)
            else:
                non_num_tokens.append(str(v).strip())

        dt_vals = [d for v in non_missing if (d := try_parse_datetime(v)) is not None]
        denom_non_cens = max(1, n_valid - len(censored_entries))
        num_ratio = len(num_vals) / denom_non_cens if (n_valid - len(censored_entries)) > 0 else 0.0
        is_numeric_col = (
            (len(num_vals) > 0 and num_ratio >= 0.85)
            or (len(num_vals) >= 3 and (num_ratio >= 0.70 or (unit is not None and num_ratio >= 0.60)))
        )

        # Classify column semantic type
        missing_rate = missing_count / n_rows if n_rows else 0.0
        n_distinct = len(set(str(v).strip() for v in non_missing))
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
        elif _is_id_column_name(c) or (c not in unit_col_names and n_distinct == n_rows and n_rows >= 8 and not is_numeric_col and len(dt_vals) == 0):
            col_type = "identifier"
            id_cols.append(c)
        elif c in unit_col_names or _is_unit_column(c, non_missing):
            col_type = "unit_metadata"
        elif len(dt_vals) / n_valid >= 0.85:
            col_type = "datetime"
            datetime_cols.append(c)
        elif is_numeric_col:
            distinct_nums = sorted(set(num_vals))
            is_all_int = all(abs(x - round(x)) < 1e-9 for x in num_vals)
            name_low = c.lower()
            is_group_code_name = any(
                tok in name_low
                for tok in ("class", "label", "group", "type", "species", "category", "grade", "cultivar", "batch", "批号", "组别", "分组", "处理", "regime", "arm", "cohort")
            )
            if is_all_int and unit is None and is_group_code_name and 2 <= len(distinct_nums) <= 7:
                col_type = "categorical_coded"
                categorical_cols.append(c)
            else:
                col_type = "continuous"
                numeric_cols.append(c)
            if censored_entries:
                anomalies.append(
                    {
                        "type": "censored_values",
                        "column": c,
                        "severity": "warn",
                        "count": len(censored_entries),
                        "samples": censored_entries[:10],
                        "detail": f"Numeric column '{c}' contains {len(censored_entries)} censored reading(s) (e.g., {[x['raw'] for x in censored_entries[:5]]}); retained separately without zero-imputation.",
                    }
                )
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

        if missing_rate > 0.50 and col_type == "continuous":
            high_missing_cols.append(c)
            anomalies.append(
                {
                    "type": "high_missing_excluded_from_inference",
                    "column": c,
                    "severity": "high",
                    "count": missing_count,
                    "rate": round(missing_rate, 6),
                    "detail": f"Column '{c}' has {100.0 * missing_rate:.1f}% missing ({missing_count}/{n_rows} > 50%); excluded from inferential tests and not imputed.",
                }
            )
        elif missing_count > 0:
            anomalies.append(
                {
                    "type": "missing_values",
                    "column": c,
                    "severity": "warn" if missing_rate < 0.3 else "high",
                    "count": missing_count,
                    "rate": round(missing_rate, 6),
                    "detail": f"Column '{c}' has {missing_count}/{n_rows} ({100.0 * missing_rate:.1f}%) missing values.",
                }
            )

        profile: Dict[str, Any] = {
            "name": c,
            "base_name": base_name,
            "detected_unit": unit,
            "inferred_type": col_type,
            "n_total": n_rows,
            "n_valid": n_valid,
            "n_numeric_valid": len(num_vals),
            "n_censored": len(censored_entries),
            "n_missing": missing_count,
            "missing_rate": round(missing_rate, 6),
            "n_distinct": n_distinct,
            "high_missing_blocked": c in high_missing_cols,
        }
        if censored_entries:
            profile["censored_samples"] = censored_entries[:10]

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
                        "detail": f"Numeric column '{c}' has zero variance (all {n_num} values equal {s_vals[0]:g}); excluded from automatic plotting.",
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
                        "detail": f"Column '{c}' has {len(iqr_outliers)} IQR (1.5x) outlier(s); retain raw rows and report sensitivity.",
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
                        "detail": f"Column '{c}' contains potential sentinel code(s) {sorted(set(sentinels_found))}; replace via replace_sentinels_with_null if confirmed.",
                    }
                )
        elif col_type in ("categorical", "categorical_coded"):
            counts = Counter(str(v).strip() for v in non_missing)
            profile["top_categories"] = [{"value": k, "count": cnt} for k, cnt in counts.most_common(12)]
            min_grp = min(counts.values()) if counts else 0
            if min_grp < 5 and len(counts) <= 20:
                anomalies.append(
                    {
                        "type": "small_sample",
                        "column": c,
                        "severity": "warn",
                        "min_group_n": min_grp,
                        "detail": f"Categorical column '{c}' has small group n={min_grp} (< 5); show individual observations and emphasize descriptive caution.",
                    }
                )
            if len(counts) > 7 and len(counts) < n_valid:
                anomalies.append(
                    {
                        "type": "high_cardinality",
                        "column": c,
                        "severity": "info",
                        "n_categories": len(counts),
                        "detail": f"Column '{c}' has {len(counts)} categories (> 7 hue limit); use horizontal sorted lollipop/dot-plot or single-color position encoding.",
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
            max_gap_days = 0.0
            gap_intervals: List[Dict[str, Any]] = []
            if len(gaps_sec) >= 2:
                med_gap = _quantile_sorted(sorted(gaps_sec), 0.5)
                if med_gap > 0:
                    for i in range(len(dt_sorted) - 1):
                        gsec = (dt_sorted[i + 1] - dt_sorted[i]).total_seconds()
                        if gsec > 1.8 * med_gap:
                            irregular = True
                            max_gap_days = max(max_gap_days, gsec / 86400.0)
                            gap_intervals.append(
                                {
                                    "start": dt_sorted[i].isoformat()[:10],
                                    "end": dt_sorted[i + 1].isoformat()[:10],
                                    "gap_days": round(gsec / 86400.0, 2),
                                }
                            )
            profile["min_date"] = dt_sorted[0].isoformat()
            profile["max_date"] = dt_sorted[-1].isoformat()
            profile["irregular_intervals_detected"] = irregular
            profile["gap_intervals"] = gap_intervals[:10]
            if irregular:
                anomalies.append(
                    {
                        "type": "irregular_time_gaps",
                        "column": c,
                        "severity": "warn",
                        "max_gap_days": round(max_gap_days, 2),
                        "gap_intervals": gap_intervals[:5],
                        "detail": f"Datetime column '{c}' has irregular sampling gap(s) (up to {max_gap_days:.1f} days); break lines across gaps without interpolating.",
                    }
                )

        col_profiles.append(profile)

    table_shape_hint = "wide_multivariate" if len(numeric_cols) >= 4 else "tidy_or_long"

    return {
        "n_rows": n_rows,
        "n_cols": len(columns),
        "columns": col_profiles,
        "numeric_columns": numeric_cols,
        "categorical_columns": categorical_cols,
        "datetime_columns": datetime_cols,
        "id_columns": id_cols,
        "high_missing_columns": high_missing_cols,
        "adjacent_unit_pairs": unit_pairs,
        "exact_duplicate_rows": exact_dup_excess,
        "table_shape_hint": table_shape_hint,
        "anomalies": anomalies,
    }


def apply_cleaning_rules(
    columns: Sequence[str],
    rows: Sequence[Dict[str, Any]],
    rules: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Apply explicit, deterministic cleaning rules (including 50-digit Decimal SI unit unification) and emit full change_log."""
    rules = rules or {}
    change_log: List[Dict[str, Any]] = []
    cur_cols = list(columns)
    cur_rows = [dict(r) for r in rows]
    n_raw = len(cur_rows)
    unit_conversions: List[Dict[str, Any]] = []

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
                    replaced_entries.append({"row_1based": idx + 1, "raw_value": str(raw_v)})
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

    # 1c. Exact 50-digit Decimal SI unit unification (value_col + adjacent unit_col -> target_unit)
    unify_spec = rules.get("unify_units") or []
    if isinstance(unify_spec, dict):
        unify_spec = [
            {"value_column": k, **(v if isinstance(v, dict) else {"target_unit": str(v)})}
            for k, v in unify_spec.items()
        ]
    for item in unify_spec:
        if not isinstance(item, dict):
            continue
        vcol = item.get("value_column")
        ucol = item.get("unit_column")
        target_u = normalize_unit_token(item.get("target_unit"))
        if not vcol or vcol not in cur_cols or not target_u:
            continue
        converted_cnt = 0
        failed_cnt = 0
        samples: List[Dict[str, Any]] = []
        for idx, r in enumerate(cur_rows):
            raw_v = r.get(vcol)
            if is_missing_token(raw_v) or parse_censored_token(raw_v) is not None:
                continue
            src_u = r.get(ucol) if (ucol and ucol in cur_cols) else item.get("from_unit")
            if not src_u:
                continue
            fv, ok_v = try_parse_float(raw_v)
            if not ok_v or fv is None:
                continue
            conv, err = convert_unit_value(str(raw_v).strip(), str(src_u), target_u)
            if err or conv is None:
                failed_cnt += 1
                continue
            if normalize_unit_token(str(src_u)) != target_u:
                converted_cnt += 1
                if len(samples) < 10:
                    samples.append({"row_1based": idx + 1, "from": f"{raw_v} {src_u}", "to": f"{conv:g} {target_u}"})
            r[vcol] = round(conv, 10)
            if ucol and ucol in cur_cols:
                r[ucol] = target_u
        entry = {
            "step": "unify_units",
            "value_column": vcol,
            "unit_column": ucol,
            "target_unit": target_u,
            "cells_converted": converted_cnt,
            "cells_failed": failed_cnt,
            "sample_conversions": samples,
            "rows_before": len(cur_rows),
            "rows_after": len(cur_rows),
        }
        change_log.append(entry)
        unit_conversions.append(entry)

    # 2. Numeric coercion (explicitly logs every coerced/invalid cell, never imputes censored tokens to 0)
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
            if parse_censored_token(raw_v) is not None:
                continue
            f, ok = try_parse_float(raw_v)
            if ok:
                r[col] = f
            else:
                invalid_entries.append({"row_1based": idx + 1, "raw_value": str(raw_v)})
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
                dropped_indices.append(idx + 1)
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
                "sample_removed_rows_1based": dropped_indices[:20],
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
                dropped_missing.append(idx + 1)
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
                "sample_removed_rows_1based": dropped_missing[:20],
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
        "unit_conversions": unit_conversions,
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
