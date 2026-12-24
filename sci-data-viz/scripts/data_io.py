#!/usr/bin/env python3
"""General data I/O, encoding/censoring/SI-unit primitives, read-only SQLite loader, and directory profiler."""

from __future__ import annotations

import argparse
import csv
import datetime as _dt
import hashlib
import importlib.util
import json
import math
import platform
import re
import sqlite3
import xml.etree.ElementTree as ET
import zipfile
from collections import Counter
from decimal import Decimal, InvalidOperation, getcontext
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

getcontext().prec = 50

SENTINEL_MISSING = {
    "", "na", "n/a", "nan", "null", "none", "nil", "?", "-", "--", ".", "missing",
    "nd", "n.d.", "bdl", "lod", "<lod", "<loq", "未知", "缺失", "无",
}
CENSORED_RE = re.compile(
    r"^\s*(<=|>=|<|>|≤|≥)\s*([+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?)(?:\s*([A-Za-z%/°℃μµ\^\-\.\u00B2\u00B3\u2070-\u2079]+))?\s*$"
)
CENSORED_TAG_RE = re.compile(r"^\s*(?:<\s*(?:lod|loq|dl|mdl)|>\s*(?:uloq|ulod)|bdl|nd|n\.d\.)\s*(?:\(([^)]+)\))?\s*$", re.I)
UNIT_PATTERNS = [
    re.compile(r"\(([^()]{1,36})\)\s*$"),
    re.compile(r"\[([^\[\]]{1,36})\]\s*$"),
    re.compile(r"（([^（）]{1,36})）\s*$"),
    re.compile(r"【([^【】]{1,36})】\s*$"),
]
DATE_FORMATS = (
    "%Y-%m-%d", "%Y/%m/%d", "%Y-%m-%d %H:%M:%S", "%Y/%m/%d %H:%M:%S",
    "%Y-%m-%dT%H:%M:%S", "%Y-%m-%dT%H:%M:%SZ", "%Y-%m", "%Y/%m", "%d-%m-%Y", "%m/%d/%Y",
)
_UNIT_ALIASES: Dict[str, str] = {
    "µg/l": "ug/L", "μg/l": "ug/L", "ug/l": "ug/L", "mcg/l": "ug/L", "ng/l": "ng/L",
    "mg/l": "mg/L", "g/l": "g/L", "mg/dl": "mg/dL", "mg/ml": "mg/mL",
    "ug/ml": "ug/mL", "µg/ml": "ug/mL", "μg/ml": "ug/mL",
    "kg/m^3": "kg/m³", "kg/m3": "kg/m³", "kg·m⁻³": "kg/m³",
    "kpa": "kPa", "pa": "Pa", "mpa": "MPa", "gpa": "GPa", "bar": "bar",
    "ug/g": "ug/g", "µg/g": "ug/g", "μg/g": "ug/g", "mg/kg": "mg/kg", "g/kg": "g/kg",
    "ug/kg": "ug/kg", "µg/kg": "ug/kg", "μg/kg": "ug/kg",
    "mmol/l": "mmol/L", "umol/l": "umol/L", "µmol/l": "umol/L", "μmol/l": "umol/L",
    "mol/l": "mol/L", "nmol/l": "nmol/L",
    "℃": "°C", "degc": "°C", "°c": "°C", "degf": "°F", "°f": "°F",
}
_UNIT_DIMENSIONS: Dict[str, Tuple[str, Decimal]] = {
    "ng/L": ("mass_conc", Decimal("1e-6")), "ug/L": ("mass_conc", Decimal("1e-3")),
    "mg/L": ("mass_conc", Decimal("1")), "mg/dL": ("mass_conc", Decimal("10")),
    "g/L": ("mass_conc", Decimal("1000")), "mg/mL": ("mass_conc", Decimal("1000")), "ug/mL": ("mass_conc", Decimal("1")),
    "nmol/L": ("molar_conc", Decimal("1e-6")), "umol/L": ("molar_conc", Decimal("1e-3")),
    "mmol/L": ("molar_conc", Decimal("1")), "mol/L": ("molar_conc", Decimal("1000")),
    "ug/kg": ("mass_frac", Decimal("1e-3")), "mg/kg": ("mass_frac", Decimal("1")),
    "ug/g": ("mass_frac", Decimal("1")), "g/kg": ("mass_frac", Decimal("1000")),
    "ng": ("mass", Decimal("1e-6")), "ug": ("mass", Decimal("1e-3")), "µg": ("mass", Decimal("1e-3")),
    "μg": ("mass", Decimal("1e-3")), "mg": ("mass", Decimal("1")), "g": ("mass", Decimal("1000")), "kg": ("mass", Decimal("1000000")),
    "nm": ("length", Decimal("1e-6")), "um": ("length", Decimal("1e-3")), "µm": ("length", Decimal("1e-3")),
    "μm": ("length", Decimal("1e-3")), "mm": ("length", Decimal("1")), "cm": ("length", Decimal("10")), "m": ("length", Decimal("1000")),
    "mPa": ("pressure", Decimal("1e-3")), "Pa": ("pressure", Decimal("1")), "kPa": ("pressure", Decimal("1000")),
    "MPa": ("pressure", Decimal("1000000")), "GPa": ("pressure", Decimal("1000000000")), "bar": ("pressure", Decimal("100000")),
    "ms": ("time", Decimal("1e-3")), "s": ("time", Decimal("1")), "sec": ("time", Decimal("1")),
    "min": ("time", Decimal("60")), "h": ("time", Decimal("3600")), "hr": ("time", Decimal("3600")),
    "day": ("time", Decimal("86400")), "d": ("time", Decimal("86400")),
}
DATA_EXTENSIONS = {".csv", ".tsv", ".json", ".jsonl", ".db", ".sqlite", ".sqlite3", ".xlsx", ".xls"}
CJK_FONT_CANDIDATES = (
    "Noto Sans CJK SC", "Noto Sans SC", "Source Han Sans SC", "Source Han Sans CN",
    "WenQuanYi Micro Hei", "WenQuanYi Zen Hei", "Microsoft YaHei", "SimHei",
    "PingFang SC", "Hiragino Sans GB", "Droid Sans Fallback", "AR PL UMing CN",
)


def sanitize_json(obj: Any) -> Any:
    if isinstance(obj, float):
        return None if (math.isnan(obj) or math.isinf(obj)) else obj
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


def atomic_write_text(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_p = path.with_suffix(path.suffix + ".tmp")
    try:
        tmp_p.write_text(content, encoding="utf-8")
        tmp_p.replace(path)
    except OSError:
        path.write_text(content, encoding="utf-8")
        try:
            tmp_p.unlink(missing_ok=True)
        except OSError:
            pass


def normalize_unit_token(unit: Optional[str]) -> Optional[str]:
    if unit is None:
        return None
    u = str(unit).strip()
    if not u:
        return None
    if u in ("mPa", "MPa", "kPa", "GPa", "Pa"):
        return u
    u_mu = u.replace("μ", "u").replace("µ", "u")
    if u in _UNIT_DIMENSIONS:
        return u
    if u_mu in _UNIT_DIMENSIONS:
        return u_mu
    return _UNIT_ALIASES.get(u.lower(), u)


def convert_unit_value(val: float | str | Decimal, from_unit: str, to_unit: str) -> Tuple[Optional[float], Optional[str]]:
    fu, tu = normalize_unit_token(from_unit), normalize_unit_token(to_unit)
    if not fu or not tu:
        return None, f"Missing unit for conversion ({from_unit} -> {to_unit})."
    try:
        d = Decimal(str(val).strip())
    except (InvalidOperation, ValueError):
        return None, f"Non-decimal numeric value: {val!r}"
    if fu == tu:
        return float(d), None
    if fu in ("°C", "K", "°F") and tu in ("°C", "K", "°F"):
        c = d if fu == "°C" else (d - Decimal("273.15") if fu == "K" else (d - Decimal("32")) * Decimal("5") / Decimal("9"))
        res = c if tu == "°C" else (c + Decimal("273.15") if tu == "K" else c * Decimal("9") / Decimal("5") + Decimal("32"))
        return float(res), None
    fi, ti = _UNIT_DIMENSIONS.get(fu), _UNIT_DIMENSIONS.get(tu)
    if not fi or not ti:
        return None, f"Unsupported unit conversion: '{from_unit}' -> '{to_unit}'."
    if fi[0] != ti[0]:
        return None, f"Incompatible unit dimensions: '{from_unit}' ({fi[0]}) vs '{to_unit}' ({ti[0]})."
    return float(d * fi[1] / ti[1]), None


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def extract_unit_from_name(col_name: str) -> Tuple[str, Optional[str]]:
    s = str(col_name).strip()
    for pat in UNIT_PATTERNS:
        m = pat.search(s)
        if m:
            cand = m.group(1).strip()
            if cand and len(cand.split()) <= 4:
                base = s[: m.start()].strip(" _-,")
                return (base or s), (normalize_unit_token(cand) or cand)
    return s, None


def detect_encoding(path: Path) -> str:
    raw = path.read_bytes()
    if not raw:
        return "utf-8"
    if raw.startswith(b"\xef\xbb\xbf"):
        return "utf-8-sig"
    if raw.startswith(b"\xff\xfe"):
        return "utf-16-le"
    if raw.startswith(b"\xfe\xff"):
        return "utf-16-be"
    sample = raw[:4096]
    if len(sample) >= 8 and (len(sample) % 2 == 0 or len(raw) % 2 == 0):
        even_nul = sum(1 for i in range(0, len(sample), 2) if sample[i] == 0)
        odd_nul = sum(1 for i in range(1, len(sample), 2) if sample[i] == 0)
        half = max(1, len(sample) // 2)
        if odd_nul / half > 0.25 and even_nul / half < 0.05:
            try:
                if "\x00" not in raw.decode("utf-16-le"):
                    return "utf-16-le"
            except UnicodeDecodeError:
                pass
        if even_nul / half > 0.25 and odd_nul / half < 0.05:
            try:
                if "\x00" not in raw.decode("utf-16-be"):
                    return "utf-16-be"
            except UnicodeDecodeError:
                pass
    try:
        if "\x00" not in raw.decode("utf-8"):
            return "utf-8"
    except UnicodeDecodeError:
        pass
    best_enc, best_sc = "latin-1", -1e9
    for enc in ("gb18030", "shift_jis", "big5", "cp1252"):
        try:
            txt = raw.decode(enc)
        except UnicodeDecodeError:
            continue
        if "\x00" in txt or "\ufffd" in txt:
            continue
        cjk = sum(1 for ch in txt if 0x4E00 <= ord(ch) <= 0x9FFF)
        cjk_p = sum(1 for ch in txt if (0x3000 <= ord(ch) <= 0x303F) or (0xFF01 <= ord(ch) <= 0xFF60))
        kana = sum(1 for ch in txt if 0x3040 <= ord(ch) <= 0x30FF)
        lat = sum(1 for ch in txt if 0x00A0 <= ord(ch) <= 0x00FF)
        wsym = sum(1 for ch in txt if ch in "°µ±²³×÷€£¥§©®")
        ctrl = sum(1 for ch in txt if ord(ch) < 32 and ch not in ("\n", "\r", "\t"))
        if enc == "shift_jis":
            sc = kana * 4.0 + (cjk + cjk_p) * 1.4 - ctrl * 50.0
        elif enc in ("gb18030", "big5"):
            mult = 3.8 if (cjk + cjk_p) >= 3 else 1.0
            sc = (cjk + cjk_p) * (mult if enc == "gb18030" else mult * 0.92) - ctrl * 50.0
        else:
            sc = lat * 0.8 + wsym * 2.2 - ctrl * 50.0
        if sc > best_sc:
            best_sc, best_enc = sc, enc
    return best_enc


def is_missing_token(val: Any) -> bool:
    if val is None or (isinstance(val, float) and math.isnan(val)):
        return True
    return val.strip().lower() in SENTINEL_MISSING if isinstance(val, str) else False


def parse_censored_token(val: Any) -> Optional[Dict[str, Any]]:
    if not isinstance(val, str) or not val.strip():
        return None
    s = val.strip()
    m = CENSORED_RE.match(s)
    if m:
        op, num_s, unit_s = m.group(1), m.group(2), m.group(3)
        try:
            bnd = float(num_s)
        except ValueError:
            bnd = None
        return {"raw": s, "operator": op, "direction": "left" if op in ("<", "<=", "≤") else "right", "bound": bnd, "unit": normalize_unit_token(unit_s) if unit_s else None}
    m2 = CENSORED_TAG_RE.match(s)
    if m2:
        d = "right" if s.lstrip().startswith(">") else "left"
        bnd = None
        if m2.group(1):
            try:
                bnd = float(re.sub(r"[^0-9eE.+\-]", "", m2.group(1)))
            except ValueError:
                bnd = None
        return {"raw": s, "operator": "<" if d == "left" else ">", "direction": d, "bound": bnd, "unit": None}
    return None


def try_parse_float(val: Any) -> Tuple[Optional[float], bool]:
    if is_missing_token(val) or isinstance(val, bool):
        return None, False
    if isinstance(val, (int, float)):
        f = float(val)
        return (None, False) if (math.isnan(f) or math.isinf(f)) else (f, True)
    s = str(val).strip()
    if not s or parse_censored_token(s) is not None:
        return None, False
    try:
        f = float(s.replace("\u2212", "-").replace("·", ".").replace(",", ""))
        return (None, False) if (math.isnan(f) or math.isinf(f)) else (f, True)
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
    if len(s) < 6 or re.fullmatch(r"[+-]?\d+(\.\d+)?", s):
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
    return (not s) or s.startswith(("#", "//", "/*", "※"))


def _is_footer_row(row: Sequence[str], expected_cols: int) -> bool:
    non_empty = [c.strip() for c in row if str(c).strip() != ""]
    if not non_empty:
        return True
    first = non_empty[0]
    low = first.lower()
    if expected_cols >= 2 and len(non_empty) == 1:
        if first.startswith(("#", "注", "备注", "说明", "来源", "合计", "总计", "*")):
            return True
        if any(low.startswith(p) for p in ("note:", "notes:", "source:", "footnote", "remark", "total:", "summary:")):
            return True
    return first.startswith(("备注：", "备注:", "注：", "注:", "说明：", "说明:"))


def _detect_delimiter(sample_lines: Sequence[str], suffix: str) -> str:
    if suffix.lower() == ".tsv":
        return "\t"
    lines = [ln for ln in sample_lines if ln.strip() and not _is_preamble_line(ln)][:12]
    if not lines:
        return ","
    scores: Dict[str, float] = {}
    for d in (",", "\t", ";", "|"):
        cnts = [ln.count(d) for ln in lines]
        if cnts[0] > 0:
            scores[d] = cnts[0] * 10.0 if min(cnts) == max(cnts) else sum(1 for c in cnts if c == cnts[0]) * 2.0 + sum(cnts) * 0.2
    return max(scores, key=lambda k: scores[k]) if scores else ","


def _read_xlsx_stdlib_all_sheets(path: Path) -> Dict[str, List[List[Any]]]:
    ns_m = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
    ns_r = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
    ns_pr = "http://schemas.openxmlformats.org/package/2006/relationships"

    def _col_idx(ref: str) -> int:
        idx = 0
        for ch in "".join(c for c in ref if c.isalpha()).upper():
            idx = idx * 26 + (ord(ch) - ord("A") + 1)
        return max(0, idx - 1)

    with zipfile.ZipFile(path, "r") as zf:
        znames = set(zf.namelist())
        sst: List[str] = []
        if "xl/sharedStrings.xml" in znames:
            for si in ET.fromstring(zf.read("xl/sharedStrings.xml")).findall(f"{{{ns_m}}}si"):
                sst.append("".join(t.text or "" for t in si.iter(f"{{{ns_m}}}t")))
        rel_map: Dict[str, str] = {}
        if "xl/_rels/workbook.xml.rels" in znames:
            for rel in ET.fromstring(zf.read("xl/_rels/workbook.xml.rels")).findall(f"{{{ns_pr}}}Relationship"):
                rid, tgt = rel.attrib.get("Id", ""), rel.attrib.get("Target", "").strip().replace("\\", "/").lstrip("/")
                while tgt.startswith("./"):
                    tgt = tgt[2:]
                if rid and tgt:
                    rel_map[rid] = tgt if tgt.startswith("xl/") else f"xl/{tgt}"
        low_map = {z.lower(): z for z in znames}
        out: Dict[str, List[List[Any]]] = {}
        for sh in ET.fromstring(zf.read("xl/workbook.xml")).findall(f".//{{{ns_m}}}sheet"):
            sname, rid = sh.attrib.get("name", "Sheet"), sh.attrib.get(f"{{{ns_r}}}id", "")
            mem = rel_map.get(rid)
            mem = mem if (mem in znames) else (low_map.get(mem.lower()) if mem else None)
            if not mem:
                continue
            grid: List[List[Any]] = []
            for row_el in ET.fromstring(zf.read(mem)).findall(f".//{{{ns_m}}}sheetData/{{{ns_m}}}row"):
                rcells: Dict[int, Any] = {}
                max_c = -1
                for c_el in row_el.findall(f"{{{ns_m}}}c"):
                    ref = c_el.attrib.get("r", "")
                    ci = _col_idx(ref) if ref else (max_c + 1)
                    max_c = max(max_c, ci)
                    ct = c_el.attrib.get("t", "")
                    v_el = c_el.find(f"{{{ns_m}}}v")
                    if ct == "s" and v_el is not None and v_el.text is not None:
                        si_i = int(v_el.text)
                        val: Any = sst[si_i] if 0 <= si_i < len(sst) else ""
                    elif ct == "inlineStr":
                        val = "".join(t.text or "" for t in c_el.iter(f"{{{ns_m}}}t"))
                    elif ct == "b":
                        val = (v_el.text == "1") if v_el is not None else None
                    elif ct == "str":
                        val = v_el.text if v_el is not None else ""
                    elif v_el is not None and v_el.text is not None:
                        rt = v_el.text.strip()
                        fv, ok = try_parse_float(rt)
                        val = fv if ok else rt
                    else:
                        val = None
                    rcells[ci] = val
                if max_c >= 0:
                    rl = [rcells.get(i) for i in range(max_c + 1)]
                    if any(v is not None and str(v).strip() != "" for v in rl):
                        grid.append(rl)
            out[sname] = grid
        return out


def _grid_to_columns_rows(grid: Sequence[Sequence[Any]]) -> Tuple[List[str], List[Dict[str, Any]], List[str]]:
    if not grid:
        return [], [], ["Worksheet is empty."]
    warns: List[str] = []
    seen: Counter[str] = Counter()
    cols: List[str] = []
    for idx, c in enumerate(grid[0]):
        name = (str(c).strip() if c is not None else "") or f"unnamed_col_{idx}"
        seen[name] += 1
        if seen[name] > 1:
            nn = f"{name}__dup{seen[name]}"
            warns.append(f"Duplicate Excel header '{name}' renamed to '{nn}'.")
            cols.append(nn)
        else:
            cols.append(name)
    rows = []
    for r in grid[1:]:
        pad = list(r) + [None] * max(0, len(cols) - len(r))
        rec = {cols[i]: (None if is_missing_token(pad[i]) else pad[i]) for i in range(len(cols))}
        if any(v is not None for v in rec.values()):
            rows.append(rec)
    return cols, rows, warns


def _read_xlsx_all_sheets(path: Path) -> Tuple[Dict[str, Tuple[List[str], List[Dict[str, Any]], List[str]]], str]:
    if path.suffix.lower() == ".xlsx":
        try:
            import openpyxl  # type: ignore

            wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
            try:
                out = {
                    s: _grid_to_columns_rows([list(r) for r in wb[s].iter_rows(values_only=True) if any(v is not None and str(v).strip() != "" for v in r)])
                    for s in wb.sheetnames
                }
                return out, "openpyxl"
            finally:
                wb.close()
        except Exception:
            return {s: _grid_to_columns_rows(g) for s, g in _read_xlsx_stdlib_all_sheets(path).items()}, "stdlib_xlsx_xml"
    import pandas as pd  # type: ignore

    xl = pd.ExcelFile(path)
    out_p: Dict[str, Tuple[List[str], List[Dict[str, Any]], List[str]]] = {}
    for s in xl.sheet_names:
        df = xl.parse(s)
        out_p[s] = (
            [str(c).strip() for c in df.columns],
            [{str(k).strip(): (None if is_missing_token(v) else v) for k, v in rec.items()} for rec in df.to_dict(orient="records")],
            [],
        )
    return out_p, "pandas"


def inspect_xlsx_sheets(path: str | Path) -> Dict[str, Any]:
    p = Path(path)
    smap, backend = _read_xlsx_all_sheets(p)
    return {
        "path": str(p),
        "sha256": sha256_file(p),
        "backend": backend,
        "sheet_names": list(smap.keys()),
        "sheets": [{"sheet": s, "row_count": len(r), "col_count": len(c), "columns": c, "warnings": w, "sample_rows": r[:3]} for s, (c, r, w) in smap.items()],
    }


def load_tabular(
    path: str | Path,
    *,
    fmt: Optional[str] = None,
    table: Optional[str] = None,
    sql: Optional[str] = None,
    sheet: Optional[str | int] = 0,
) -> Dict[str, Any]:
    p = Path(path)
    if not p.exists():
        raise FileNotFoundError(f"Data source not found: {p}")
    ext = (fmt or p.suffix.lstrip(".")).lower()
    digest = sha256_file(p)
    warnings: List[str] = []

    if ext in ("db", "sqlite", "sqlite3"):
        conn = sqlite3.connect(f"file:{p.resolve().as_posix()}?mode=ro", uri=True)
        conn.row_factory = sqlite3.Row
        try:
            cur = conn.cursor()
            if sql:
                q = sql.strip()
                ftok = q.lstrip("( ").split()[0].upper() if q else ""
                if ftok not in ("SELECT", "WITH", "PRAGMA", "EXPLAIN"):
                    raise ValueError(f"Refused non-read-only SQL statement starting with '{ftok}'.")
                cur.execute(q)
                fetched = cur.fetchall()
                cols = [d[0] for d in cur.description] if cur.description else []
                rows = [dict(zip(cols, tuple(r))) for r in fetched]
                return {"path": str(p), "sha256": digest, "format": "sqlite", "encoding": "sqlite-utf8", "delimiter": None, "table": table, "sql": q, "columns": cols, "rows": rows, "n_rows": len(rows), "warnings": warnings}
            cur.execute("SELECT type, name FROM sqlite_master WHERE type IN ('table','view') AND name NOT LIKE 'sqlite_%' ORDER BY CASE type WHEN 'table' THEN 0 ELSE 1 END, name")
            valid_tables: List[Tuple[str, int]] = []
            for ot, on in cur.fetchall():
                try:
                    cur.execute(f'SELECT COUNT(*) FROM "{on}"')
                    valid_tables.append((on, int(cur.fetchone()[0])))
                except sqlite3.Error as exc:
                    warnings.append(f"Isolated broken SQLite {ot} '{on}': {exc}")
            if not valid_tables:
                raise ValueError(f"SQLite database has no readable user tables: {p}")
            vnames = [t[0] for t in valid_tables]
            if table:
                if table not in vnames:
                    raise ValueError(f"Table '{table}' not readable in {p}. Readable: {vnames}")
                chosen = table
            else:
                chosen = max(valid_tables, key=lambda x: x[1])[0]
                if len(valid_tables) > 1:
                    warnings.append(f"Multiple SQLite tables present {vnames}; loaded '{chosen}'.")
            q = f'SELECT * FROM "{chosen}"'
            cur.execute(q)
            fetched = cur.fetchall()
            cols = [d[0] for d in cur.description] if cur.description else []
            rows = [dict(zip(cols, tuple(r))) for r in fetched]
            return {"path": str(p), "sha256": digest, "format": "sqlite", "encoding": "sqlite-utf8", "delimiter": None, "table": chosen, "sql": q, "columns": cols, "rows": rows, "n_rows": len(rows), "warnings": warnings}
        finally:
            conn.close()

    if ext in ("csv", "tsv", "txt"):
        enc = detect_encoding(p)
        text = p.read_text(encoding=enc, errors="replace").lstrip("\ufeff")
        raw_text_lines = text.splitlines()
        preamble: List[str] = []
        b0 = 0
        while b0 < len(raw_text_lines) and _is_preamble_line(raw_text_lines[b0]):
            if raw_text_lines[b0].strip():
                preamble.append(raw_text_lines[b0].strip())
            b0 += 1
        active = raw_text_lines[b0:]
        if preamble:
            warnings.append(f"Stripped {len(preamble)} preamble comment/note line(s) before CSV header.")
        delim = _detect_delimiter(active, p.suffix)
        raw_lines = [r for r in csv.reader(active, delimiter=delim) if any(c.strip() != "" for c in r)]
        if not raw_lines:
            return {"path": str(p), "sha256": digest, "format": ext, "encoding": enc, "delimiter": delim, "table": None, "sql": None, "columns": [], "rows": [], "n_rows": 0, "stripped_preamble_lines": preamble, "stripped_footer_lines": [], "warnings": warnings + ["File is empty."]}
        seen: Counter[str] = Counter()
        cols = []
        for idx, c in enumerate(raw_lines[0]):
            name = c.strip() or f"unnamed_col_{idx}"
            seen[name] += 1
            cols.append(f"{name}__dup{seen[name]}" if seen[name] > 1 else name)
        dlines = list(raw_lines[1:])
        footers: List[str] = []
        while dlines and _is_footer_row(dlines[-1], len(cols)):
            footers.insert(0, delim.join(dlines.pop()).strip())
        if footers:
            warnings.append(f"Stripped {len(footers)} trailing footer/note line(s) after data rows.")
        rows, ragged = [], 0
        for row in dlines:
            if len(row) != len(cols):
                ragged += 1
            pad = list(row) + [""] * max(0, len(cols) - len(row))
            rows.append({cols[i]: pad[i].strip() for i in range(len(cols))})
        if ragged:
            warnings.append(f"{ragged} row(s) had column count mismatch relative to header ({len(cols)} cols).")
        return {"path": str(p), "sha256": digest, "format": ext, "encoding": enc, "delimiter": delim, "table": None, "sql": None, "columns": cols, "rows": rows, "n_rows": len(rows), "stripped_preamble_lines": preamble, "stripped_footer_lines": footers, "warnings": warnings}

    if ext in ("json", "jsonl"):
        enc = detect_encoding(p)
        if ext == "jsonl":
            records = [json.loads(ln) for ln in p.read_text(encoding=enc).splitlines() if ln.strip()]
        else:
            obj = json.loads(p.read_text(encoding=enc))
            if isinstance(obj, list):
                records = obj
            elif isinstance(obj, dict):
                records = next((obj[k] for k in ("data", "records", "rows", "items", "observations") if isinstance(obj.get(k), list)), [obj])
            else:
                raise ValueError(f"Unsupported JSON top-level type: {type(obj).__name__}")
        cols = []
        for rec in records:
            if isinstance(rec, dict):
                for k in rec.keys():
                    if str(k) not in cols:
                        cols.append(str(k))
        rows = [{c: (rec.get(c) if isinstance(rec, dict) else None) for c in cols} for rec in records]
        return {"path": str(p), "sha256": digest, "format": ext, "encoding": enc, "delimiter": None, "table": None, "sql": None, "columns": cols, "rows": rows, "n_rows": len(rows), "warnings": warnings}

    if ext in ("xlsx", "xls"):
        smap, backend = _read_xlsx_all_sheets(p)
        snames = list(smap.keys())
        if not snames:
            raise ValueError(f"Excel workbook has no worksheets: {p}")
        if table is not None and str(table).strip():
            tr = str(table).strip()
            chosen = tr if tr in smap else (snames[int(tr)] if tr.isdigit() and 0 <= int(tr) < len(snames) else "")
            if not chosen:
                raise ValueError(f"Worksheet '{tr}' not found in {p}. Available: {snames}")
        elif isinstance(sheet, str) and sheet in smap:
            chosen = sheet
        elif isinstance(sheet, int) and 0 <= sheet < len(snames):
            chosen = snames[sheet]
            if sheet == 0 and len(snames) > 1:
                ls = max(snames, key=lambda s: (len(smap[s][1]), len(smap[s][0])))
                if len(smap[chosen][1]) < 5 and len(smap[ls][1]) >= 5:
                    chosen = ls
        else:
            chosen = snames[0]
        cols, rows, sw = smap[chosen]
        return {"path": str(p), "sha256": digest, "format": ext, "encoding": f"excel-{backend}", "delimiter": None, "table": chosen, "available_sheets": snames, "sql": None, "columns": cols, "rows": rows, "n_rows": len(rows), "warnings": warnings + sw}

    raise ValueError(f"Unsupported data format '{ext}' for {p}")


def inspect_sqlite_schema(path: str | Path) -> Dict[str, Any]:
    p = Path(path)
    conn = sqlite3.connect(f"file:{p.resolve().as_posix()}?mode=ro", uri=True)
    try:
        cur = conn.cursor()
        cur.execute("SELECT type, name, sql FROM sqlite_master WHERE type IN ('table','view') AND name NOT LIKE 'sqlite_%' ORDER BY type, name")
        tables_info, broken_views = [], []
        for otype, name, csql in cur.fetchall():
            try:
                cur.execute(f'PRAGMA table_info("{name}")')
                cols = [{"cid": r[0], "name": r[1], "declared_type": r[2], "notnull": bool(r[3]), "default": r[4], "pk": bool(r[5])} for r in cur.fetchall()]
                cur.execute(f'PRAGMA foreign_key_list("{name}")')
                fks = [{"table": r[2], "from": r[3], "to": r[4]} for r in cur.fetchall()]
                cur.execute(f'SELECT COUNT(*) FROM "{name}"')
                rcnt = int(cur.fetchone()[0])
                cur.execute(f'SELECT * FROM "{name}" LIMIT 3')
                cnames = [d[0] for d in cur.description] if cur.description else []
                srows = [dict(zip(cnames, r)) for r in cur.fetchall()]
                tanoms = []
                for cd in cols:
                    decl = str(cd.get("declared_type") or "").upper()
                    if any(t in decl for t in ("REAL", "INT", "NUM", "FLOA", "DOUB", "DEC")):
                        cn = cd["name"]
                        cur.execute(f'SELECT typeof("{cn}"), COUNT(*) FROM "{name}" GROUP BY typeof("{cn}")')
                        tdist = {str(r[0]): int(r[1]) for r in cur.fetchall()}
                        if tdist.get("text", 0) > 0:
                            cur.execute(f'SELECT rowid, "{cn}" FROM "{name}" WHERE typeof("{cn}") = \'text\' LIMIT 10')
                            samps = [{"rowid": int(r[0]), "value": r[1]} for r in cur.fetchall()]
                            tanoms.append({"table": name, "column": cn, "declared_type": decl, "typeof_counts": tdist, "text_count": tdist["text"], "samples": samps})
                tables_info.append({"type": otype, "name": name, "row_count": rcnt, "columns": cols, "foreign_keys": fks, "create_sql": csql, "sample_rows": srows, "typeof_anomalies": tanoms})
            except sqlite3.Error as exc:
                broken_views.append({"type": otype, "name": name, "error": str(exc)})
        return {"path": str(p), "sha256": sha256_file(p), "tables": tables_info, "broken_views": broken_views}
    finally:
        conn.close()


def _quantile_sorted(vals: Sequence[float], q: float) -> float:
    n = len(vals)
    if n == 0:
        return float("nan")
    if n == 1:
        return vals[0]
    pos = q * (n - 1)
    lo, hi = int(math.floor(pos)), int(math.ceil(pos))
    return vals[lo] if lo == hi else vals[lo] + (pos - lo) * (vals[hi] - vals[lo])


def _is_id_column_name(col_name: str) -> bool:
    return col_name.lower().strip() in (
        "id", "row_id", "index", "sample_id", "record_id", "run_id",
        "specimen_id", "subject_id", "patient_id", "编号", "样本编号", "序号",
    )


def profile_table(columns: Sequence[str], rows: Sequence[Dict[str, Any]]) -> Dict[str, Any]:
    n_rows = len(rows)
    col_profiles = []
    row_sigs: Dict[Tuple[Any, ...], int] = {}
    for r in rows:
        sig = tuple("" if is_missing_token(r.get(c)) else str(r.get(c)).strip() for c in columns)
        row_sigs[sig] = row_sigs.get(sig, 0) + 1
    exact_dups = sum(cnt - 1 for cnt in row_sigs.values() if cnt > 1)

    numeric_cols, categorical_cols, datetime_cols, id_cols, high_missing_cols = [], [], [], [], []
    for c in columns:
        raw_vals = [r.get(c) for r in rows]
        missing_count = sum(1 for v in raw_vals if is_missing_token(v))
        non_missing = [v for v in raw_vals if not is_missing_token(v)]
        n_valid = len(non_missing)
        base_name, unit = extract_unit_from_name(c)
        num_vals, censored_entries = [], []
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
        dt_vals = [d for v in non_missing if (d := try_parse_datetime(v)) is not None]
        denom = max(1, n_valid - len(censored_entries))
        num_ratio = len(num_vals) / denom if (n_valid - len(censored_entries)) > 0 else 0.0
        is_num = (len(num_vals) > 0 and num_ratio >= 0.85) or (len(num_vals) >= 3 and (num_ratio >= 0.70 or (unit is not None and num_ratio >= 0.60)))
        missing_rate = missing_count / n_rows if n_rows else 0.0
        n_distinct = len(set(str(v).strip() for v in non_missing))

        if n_valid == 0:
            col_type = "empty"
        elif _is_id_column_name(c) or (n_distinct == n_rows and n_rows >= 8 and not is_num and not dt_vals):
            col_type = "identifier"
            id_cols.append(c)
        elif len(dt_vals) / n_valid >= 0.85:
            col_type = "datetime"
            datetime_cols.append(c)
        elif is_num:
            col_type = "continuous"
            numeric_cols.append(c)
        else:
            col_type = "categorical"
            categorical_cols.append(c)

        if missing_rate > 0.50 and col_type == "continuous":
            high_missing_cols.append(c)

        prof: Dict[str, Any] = {
            "name": c, "base_name": base_name, "detected_unit": unit, "inferred_type": col_type,
            "n_total": n_rows, "n_valid": n_valid, "n_numeric_valid": len(num_vals), "n_censored": len(censored_entries),
            "n_missing": missing_count, "missing_rate": round(missing_rate, 6), "n_distinct": n_distinct,
            "high_missing_blocked": c in high_missing_cols,
        }
        if censored_entries:
            prof["censored_samples"] = censored_entries[:10]
        if col_type == "continuous" and num_vals:
            sv = sorted(num_vals)
            nn = len(sv)
            mv = sum(sv) / nn
            sdv = math.sqrt(max(0.0, sum((x - mv) ** 2 for x in sv) / (nn - 1))) if nn > 1 else 0.0
            q25, med, q75 = _quantile_sorted(sv, 0.25), _quantile_sorted(sv, 0.50), _quantile_sorted(sv, 0.75)
            is_const = nn >= 1 and (sv[0] == sv[-1] or sdv == 0.0)
            prof.update({
                "min": round(sv[0], 6), "q25": round(q25, 6), "median": round(med, 6), "q75": round(q75, 6), "max": round(sv[-1], 6),
                "mean": round(mv, 6), "sd": round(sdv, 6), "iqr": round(q75 - q25, 6), "is_constant": is_const,
            })
        elif col_type == "categorical":
            cnts = Counter(str(v).strip() for v in non_missing)
            prof["top_categories"] = [{"value": k, "count": cnt} for k, cnt in cnts.most_common(12)]
        elif col_type == "datetime" and dt_vals:
            dts = sorted(dt_vals)
            prof.update({"min_date": dts[0].isoformat(), "max_date": dts[-1].isoformat()})
        col_profiles.append(prof)

    return {
        "n_rows": n_rows, "n_cols": len(columns), "columns": col_profiles,
        "numeric_columns": numeric_cols, "categorical_columns": categorical_cols, "datetime_columns": datetime_cols,
        "id_columns": id_cols, "high_missing_columns": high_missing_cols, "exact_duplicate_rows": exact_dups,
    }


def apply_cleaning_rules(columns: Sequence[str], rows: Sequence[Dict[str, Any]], rules: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    rules = rules or {}
    change_log, unit_conversions = [], []
    cur_cols, cur_rows = list(columns), [dict(r) for r in rows]
    n_raw = len(cur_rows)

    rmap = rules.get("rename_columns") or {}
    if rmap:
        cur_cols = [rmap.get(c, c) for c in cur_cols]
        cur_rows = [{rmap.get(k, k): v for k, v in r.items()} for r in cur_rows]
        change_log.append({"step": "rename_columns", "rule": rmap, "rows_before": len(cur_rows), "rows_after": len(cur_rows)})

    sspec = rules.get("replace_sentinels_with_null")
    if sspec:
        csmap = {c: sspec for c in cur_cols} if isinstance(sspec, list) else ({k: (v if isinstance(v, list) else [v]) for k, v in sspec.items() if k in cur_cols} if isinstance(sspec, dict) else {})
        for col, toks in csmap.items():
            stoks = {str(t).strip().lower() for t in toks}
            ntoks = {ft for t in toks if (res := try_parse_float(t))[1] and (ft := res[0]) is not None}
            rep = []
            for idx, r in enumerate(cur_rows):
                rv = r.get(col)
                if is_missing_token(rv):
                    continue
                hit = str(rv).strip().lower() in stoks or (bool(ntoks) and (res := try_parse_float(rv))[1] and res[0] is not None and any(abs(res[0] - nt) <= 1e-9 for nt in ntoks))
                if hit:
                    rep.append({"row_1based": idx + 1, "raw_value": str(rv)})
                    r[col] = None
            if rep:
                change_log.append({"step": "replace_sentinels_with_null", "column": col, "sentinels": toks, "cells_replaced_with_null": len(rep), "sample_replaced": rep[:10], "rows_before": len(cur_rows), "rows_after": len(cur_rows)})

    uspec = rules.get("unify_units") or []
    if isinstance(uspec, dict):
        uspec = [{"value_column": k, **(v if isinstance(v, dict) else {"target_unit": str(v)})} for k, v in uspec.items()]
    for item in uspec:
        if not isinstance(item, dict):
            continue
        vcol, ucol, tu = item.get("value_column"), item.get("unit_column"), normalize_unit_token(item.get("target_unit"))
        if not vcol or vcol not in cur_cols or not tu:
            continue
        conv_c, fail_c, samps = 0, 0, []
        for idx, r in enumerate(cur_rows):
            rv = r.get(vcol)
            if is_missing_token(rv) or parse_censored_token(rv) is not None:
                continue
            su = r.get(ucol) if (ucol and ucol in cur_cols) else item.get("from_unit")
            fv, ok = try_parse_float(rv)
            if not su or not ok or fv is None:
                continue
            cv, err = convert_unit_value(str(rv).strip(), str(su), tu)
            if err or cv is None:
                fail_c += 1
                continue
            if normalize_unit_token(str(su)) != tu:
                conv_c += 1
                if len(samps) < 10:
                    samps.append({"row_1based": idx + 1, "from": f"{rv} {su}", "to": f"{cv:g} {tu}"})
            r[vcol] = round(cv, 10)
            if ucol and ucol in cur_cols:
                r[ucol] = tu
        ent = {"step": "unify_units", "value_column": vcol, "unit_column": ucol, "target_unit": tu, "cells_converted": conv_c, "cells_failed": fail_c, "sample_conversions": samps, "rows_before": len(cur_rows), "rows_after": len(cur_rows)}
        change_log.append(ent)
        unit_conversions.append(ent)

    for col in (rules.get("coerce_numeric_cols") or []):
        if col not in cur_cols:
            continue
        inv = []
        for idx, r in enumerate(cur_rows):
            rv = r.get(col)
            if is_missing_token(rv):
                r[col] = None
            elif parse_censored_token(rv) is None:
                f, ok = try_parse_float(rv)
                if ok:
                    r[col] = f
                else:
                    inv.append({"row_1based": idx + 1, "raw_value": str(rv)})
                    r[col] = None
        change_log.append({"step": "coerce_numeric", "column": col, "invalid_coerced_to_null": len(inv), "sample_invalid": inv[:10], "rows_before": len(cur_rows), "rows_after": len(cur_rows)})

    if rules.get("drop_exact_duplicates", False):
        before, seen, dedup, dropped = len(cur_rows), set(), [], []
        for idx, r in enumerate(cur_rows):
            sig = tuple("" if is_missing_token(r.get(c)) else str(r.get(c)).strip() for c in cur_cols)
            if sig in seen:
                dropped.append(idx + 1)
            else:
                seen.add(sig)
                dedup.append(r)
        cur_rows = dedup
        change_log.append({"step": "drop_exact_duplicates", "rows_before": before, "rows_after": len(cur_rows), "rows_removed": before - len(cur_rows), "sample_removed_rows_1based": dropped[:20]})

    for col, tgt in (rules.get("filter_equals") or {}).items():
        if col in cur_cols:
            before = len(cur_rows)
            cur_rows = [r for r in cur_rows if str(r.get(col)).strip() == str(tgt).strip()]
            change_log.append({"step": "filter_equals", "column": col, "value": tgt, "rows_before": before, "rows_after": len(cur_rows), "rows_removed": before - len(cur_rows)})

    for col, allowed in (rules.get("filter_in") or {}).items():
        if col in cur_cols:
            aset, before = {str(x).strip() for x in allowed}, len(cur_rows)
            cur_rows = [r for r in cur_rows if str(r.get(col)).strip() in aset]
            change_log.append({"step": "filter_in", "column": col, "allowed": list(allowed), "rows_before": before, "rows_after": len(cur_rows), "rows_removed": before - len(cur_rows)})

    dmc = [c for c in (rules.get("drop_missing_cols") or []) if c in cur_cols]
    if dmc:
        before, kept, dm = len(cur_rows), [], []
        for idx, r in enumerate(cur_rows):
            if any(is_missing_token(r.get(c)) for c in dmc):
                dm.append(idx + 1)
            else:
                kept.append(r)
        cur_rows = kept
        change_log.append({"step": "drop_missing_required_columns", "columns": dmc, "rows_before": before, "rows_after": len(cur_rows), "rows_removed": before - len(cur_rows), "sample_removed_rows_1based": dm[:20]})

    return {"columns": cur_cols, "rows": cur_rows, "n_raw": n_raw, "n_clean": len(cur_rows), "rules_applied": rules, "unit_conversions": unit_conversions, "change_log": change_log}


def write_csv(path: str | Path, columns: Sequence[str], rows: Sequence[Dict[str, Any]]) -> None:
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    with p.open("w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(columns))
        w.writeheader()
        for r in rows:
            w.writerow({c: ("" if r.get(c) is None else r.get(c)) for c in columns})


def probe_environment() -> Dict[str, Any]:
    pkgs: Dict[str, Optional[str]] = {}
    for mod in ("numpy", "pandas", "scipy", "matplotlib", "PIL", "openpyxl", "sqlite3"):
        if importlib.util.find_spec(mod) is None:
            pkgs[mod] = None
        else:
            try:
                m = __import__(mod)
                pkgs[mod] = getattr(m, "__version__", getattr(m, "sqlite_version", "installed"))
            except Exception as exc:
                pkgs[mod] = f"import_error: {exc}"
    cjk_fonts, latin_fonts = [], []
    if pkgs.get("matplotlib"):
        try:
            from matplotlib import font_manager  # type: ignore

            avail = {f.name for f in font_manager.fontManager.ttflist}
            cjk_fonts = [n for n in CJK_FONT_CANDIDATES if n in avail] or sorted(n for n in avail if any(t in n.lower() for t in ("cjk", "han", "hei", "song", "yahei", "wqy", "noto sans sc")))[:10]
            latin_fonts = [n for n in ("Arial", "Helvetica", "Liberation Sans", "DejaVu Sans", "Calibri") if n in avail]
        except Exception:
            pass
    return {"python_version": platform.python_version(), "platform": platform.platform(), "packages": pkgs, "available_cjk_fonts": cjk_fonts, "available_latin_fonts": latin_fonts}


def extract_output_contract(case_obj: Dict[str, Any]) -> Dict[str, Any]:
    raw = case_obj.get("output_contract")
    req, allowed, exp_files, add_props = [], [], [], True
    if isinstance(raw, dict):
        if raw.get("additionalProperties") is False or raw.get("additional_properties") is False or raw.get("strict") is True:
            add_props = False
        for key in ("required_fields", "required_keys", "required", "fields", "json_fields"):
            val = raw.get(key)
            if isinstance(val, list):
                req.extend(it if isinstance(it, str) else str(it["name"]) for it in val if isinstance(it, str) or (isinstance(it, dict) and "name" in it))
            elif isinstance(val, dict):
                req.extend(str(k) for k in val.keys())
        if isinstance(raw.get("properties"), dict):
            for k in raw["properties"].keys():
                if str(k) not in allowed:
                    allowed.append(str(k))
            if not req:
                req.extend(str(k) for k in raw["properties"].keys())
        for key in ("expected_files", "files", "artifacts", "deliverables"):
            if isinstance(raw.get(key), list):
                exp_files.extend(it if isinstance(it, str) else json.dumps(it, ensure_ascii=False) for it in raw[key])
        meta_k = {"required_fields", "required_keys", "required", "fields", "json_fields", "properties", "schema", "additionalProperties", "additional_properties", "strict", "status_enum", "expected_files", "files", "artifacts", "deliverables", "type", "title", "description"}
        if not req and not any(k in raw for k in ("required_fields", "required_keys", "fields", "properties", "schema")):
            req = [str(k) for k in raw.keys() if k not in meta_k]
    elif isinstance(raw, list):
        req.extend(it if isinstance(it, str) else str(it["name"]) for it in raw if isinstance(it, str) or (isinstance(it, dict) and "name" in it))
    if "case_id" not in req:
        req.insert(0, "case_id")
    req_dedup = list(dict.fromkeys(req))
    for k in req_dedup:
        if k not in allowed:
            allowed.append(k)
    return {"raw_contract": raw, "required_result_json_fields": req_dedup, "allowed_result_json_fields": allowed, "additional_properties": add_props, "expected_files": exp_files}


def _is_metadata_context_json(fpath: Path, input_dir: Path) -> bool:
    nl = fpath.name.lower()
    rp = [p.lower() for p in fpath.relative_to(input_dir).parts] if str(fpath).startswith(str(input_dir)) else [nl]
    if nl in ("case.json", "material.json", "metadata.json", "contract.json", "output_contract.json", "output-contract.json"):
        return True
    if any(t in nl for t in ("workorder", "work_order", "work-order", "contract", "manifest", "schema", "dictionary", "data_dict", "rules")):
        return True
    return "artifacts" in rp and fpath.suffix.lower() == ".json"


def inspect_directory(input_dir: Path, extra_paths: Optional[List[Path]] = None) -> Dict[str, Any]:
    if not input_dir.exists():
        raise FileNotFoundError(f"Input directory does not exist: {input_dir}")
    case_p, task_p, mat_p = input_dir / "case.json", input_dir / "task.md", input_dir / "material.json"
    case_obj = json.loads(case_p.read_text(encoding=detect_encoding(case_p))) if case_p.exists() else {}
    task_text = task_p.read_text(encoding=detect_encoding(task_p)) if task_p.exists() else ""
    mat_obj = None
    if mat_p.exists():
        try:
            pm = json.loads(mat_p.read_text(encoding=detect_encoding(mat_p)))
            mat_obj = pm if isinstance(pm, dict) else None
        except Exception:
            pass
    all_files = sorted(p for p in input_dir.rglob("*") if p.is_file())
    for ep in (extra_paths or []):
        if ep.is_file() and ep not in all_files:
            all_files.append(ep)

    inv, tab_profs, sqlite_dbs, wo_arts, warns = [], [], [], [], []
    for fpath in all_files:
        rel = str(fpath.relative_to(input_dir)) if str(fpath).startswith(str(input_dir)) else str(fpath)
        inv.append({"path": str(fpath), "relative_path": rel, "size_bytes": fpath.stat().st_size, "sha256": sha256_file(fpath), "suffix": fpath.suffix.lower()})
        if case_p.exists() and fpath.resolve() == case_p.resolve():
            continue
        ext = fpath.suffix.lower()
        if ext == ".json" and _is_metadata_context_json(fpath, input_dir):
            try:
                pmeta = json.loads(fpath.read_text(encoding=detect_encoding(fpath)))
                exp_meta = any(t in fpath.name.lower() for t in ("case.json", "material.json", "workorder", "work_order", "work-order", "contract", "manifest", "schema", "dictionary", "data_dict", "rules", "metadata"))
                if not (isinstance(pmeta, list) and len(pmeta) >= 2 and isinstance(pmeta[0], dict) and not exp_meta):
                    if fpath.name.lower() == "material.json" and isinstance(pmeta, dict) and mat_obj is None:
                        mat_obj = pmeta
                    wo_arts.append({"relative_path": rel, "path": str(fpath), "kind": "material_json" if fpath.name.lower() == "material.json" else "json_artifact", "content": pmeta})
                    continue
            except Exception as exc:
                warns.append(f"Failed to parse metadata JSON {rel}: {exc}")
                continue
        if ext in (".md", ".txt") and (not task_p.exists() or fpath.resolve() != task_p.resolve()):
            if "artifacts" in rel.lower() or any(t in fpath.name.lower() for t in ("contract", "workorder", "readme", "dict", "spec", "note", "task")):
                try:
                    wo_arts.append({"relative_path": rel, "path": str(fpath), "kind": "markdown_artifact", "excerpt": fpath.read_text(encoding=detect_encoding(fpath))[:4000]})
                except Exception:
                    pass
            continue
        if ext in (".db", ".sqlite", ".sqlite3"):
            try:
                sch = inspect_sqlite_schema(fpath)
                tprofs, tanoms = [], []
                for tbl in sch["tables"]:
                    ld = load_tabular(fpath, fmt="sqlite", table=tbl["name"])
                    pr = profile_table(ld["columns"], ld["rows"])
                    ta = tbl.get("typeof_anomalies") or []
                    tanoms.extend(ta)
                    tprofs.append({"table": tbl["name"], "row_count": tbl["row_count"], "declared_columns": tbl["columns"], "foreign_keys": tbl["foreign_keys"], "typeof_anomalies": ta, "sample_rows": ld["rows"][:12 if len(ld["rows"]) <= 30 else 3], "profile": pr})
                bvs = sch.get("broken_views") or []
                sqlite_dbs.append({"path": str(fpath), "relative_path": rel, "sha256": sch["sha256"], "tables": tprofs, "broken_views": bvs, "typeof_anomalies": tanoms})
            except Exception as exc:
                warns.append(f"Failed to inspect SQLite database {fpath}: {exc}")
        elif ext in (".xlsx", ".xls"):
            try:
                wbi = inspect_xlsx_sheets(fpath)
                for sh in wbi["sheets"]:
                    sn = sh["sheet"]
                    ld = load_tabular(fpath, fmt=ext.lstrip("."), table=sn)
                    pr = profile_table(ld["columns"], ld["rows"])
                    tab_profs.append({"path": str(fpath), "relative_path": f"{rel}::{sn}", "sha256": ld["sha256"], "format": ld["format"], "encoding": ld["encoding"], "delimiter": None, "table": sn, "warnings": ld["warnings"], "sample_rows": ld["rows"][:12 if len(ld["rows"]) <= 30 else 3], "profile": pr})
            except Exception as exc:
                warns.append(f"Failed to inspect Excel workbook {fpath}: {exc}")
        elif ext in DATA_EXTENSIONS:
            try:
                ld = load_tabular(fpath)
                if ext == ".json" and ld["n_rows"] <= 1:
                    try:
                        rj = json.loads(fpath.read_text(encoding=ld["encoding"] or "utf-8"))
                        if isinstance(rj, dict):
                            wo_arts.append({"relative_path": rel, "path": str(fpath), "kind": "json_metadata", "content": rj})
                            continue
                    except Exception:
                        pass
                tab_profs.append({"path": str(fpath), "relative_path": rel, "sha256": ld["sha256"], "format": ld["format"], "encoding": ld["encoding"], "delimiter": ld["delimiter"], "stripped_preamble_count": len(ld.get("stripped_preamble_lines") or []), "stripped_footer_count": len(ld.get("stripped_footer_lines") or []), "warnings": ld["warnings"], "sample_rows": ld["rows"][:12 if len(ld["rows"]) <= 30 else 3], "profile": profile_table(ld["columns"], ld["rows"])})
            except Exception as exc:
                warns.append(f"Failed to profile data file {fpath}: {exc}")

    merged_case = dict(case_obj)
    if not merged_case.get("output_contract"):
        if isinstance(mat_obj, dict) and mat_obj.get("output_contract"):
            merged_case["output_contract"] = mat_obj["output_contract"]
        else:
            for art in wo_arts:
                if isinstance(art.get("content"), dict) and art["content"].get("output_contract"):
                    merged_case["output_contract"] = art["content"]["output_contract"]
                    break
    case_id = str(merged_case.get("case_id") or merged_case.get("id") or (mat_obj.get("case_id") if isinstance(mat_obj, dict) else None) or input_dir.name)
    cblob = f"{task_text}\n{json.dumps(case_obj, ensure_ascii=False)}\n{json.dumps(mat_obj or {}, ensure_ascii=False)}"
    lang = "zh" if sum(1 for ch in cblob if "\u4e00" <= ch <= "\u9fff") >= 12 else "en"
    env_info = probe_environment()
    if lang == "zh" and not env_info["available_cjk_fonts"]:
        warns.append("Case text contains Chinese, but no CJK font was detected in Matplotlib fontManager.")
    return {
        "schema_version": "3.2.0", "case_id": case_id, "detected_language": lang, "input_dir": str(input_dir),
        "case_json": case_obj, "material_json": mat_obj, "workorder_artifacts": wo_arts, "task_md_excerpt": task_text[:6000],
        "output_contract": extract_output_contract(merged_case), "file_inventory": inv,
        "tabular_datasets": tab_profs, "sqlite_databases": sqlite_dbs, "environment": env_info, "inspection_warnings": warns,
    }


def filter_panel_rows(rows: List[Dict[str, Any]], panel_filter: Optional[Dict[str, Any]]) -> List[Dict[str, Any]]:
    if not panel_filter or not isinstance(panel_filter, dict):
        return rows
    out: List[Dict[str, Any]] = []
    for r in rows:
        keep = True
        for col, cond in panel_filter.items():
            rv = r.get(col)
            rs = "" if is_missing_token(rv) else str(rv).strip()
            if isinstance(cond, list):
                if rs not in {str(x).strip() for x in cond}:
                    keep = False
                    break
            elif isinstance(cond, dict):
                if "in" in cond and isinstance(cond["in"], list) and rs not in {str(x).strip() for x in cond["in"]}:
                    keep = False
                    break
                if "neq" in cond and rs == str(cond["neq"]).strip():
                    keep = False
                    break
                if any(k in cond for k in ("min", "max", "gt", "lt")):
                    fv, ok = try_parse_float(rv)
                    if not ok or fv is None:
                        keep = False
                        break
                    if cond.get("min") is not None and fv < float(cond["min"]):
                        keep = False
                        break
                    if cond.get("max") is not None and fv > float(cond["max"]):
                        keep = False
                        break
                    if cond.get("gt") is not None and fv <= float(cond["gt"]):
                        keep = False
                        break
                    if cond.get("lt") is not None and fv >= float(cond["lt"]):
                        keep = False
                        break
            else:
                if rs != str(cond).strip():
                    keep = False
                    break
        if keep:
            out.append(r)
    return out


def main() -> None:
    ap = argparse.ArgumentParser(description="Inspect case input directory, data files, SQLite schemas, and environment.")
    ap.add_argument("--input-dir", default="/input")
    ap.add_argument("--out", default="/app/work/case_profile.json")
    ap.add_argument("--extra-file", action="append", default=[])
    args = ap.parse_args()
    prof = inspect_directory(Path(args.input_dir), [Path(p) for p in args.extra_file])
    out_p = Path(args.out)
    out_p.parent.mkdir(parents=True, exist_ok=True)
    out_p.write_text(dumps_strict_json(prof), encoding="utf-8")
    print(dumps_strict_json({"case_id": prof["case_id"], "language": prof["detected_language"], "n_tabular": len(prof["tabular_datasets"]), "n_sqlite": len(prof["sqlite_databases"]), "saved_profile": str(out_p)}))


if __name__ == "__main__":
    main()
