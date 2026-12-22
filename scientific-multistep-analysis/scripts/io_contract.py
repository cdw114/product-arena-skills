"""Pure-stdlib I/O, encoding/SQLite guardrails, exact Decimal units, row parity, and contract validation."""

from __future__ import annotations

import csv
import datetime
import hashlib
import io
import json
import math
import re
import sqlite3
import unicodedata
import xml.etree.ElementTree as ET
import zipfile
from collections import Counter, defaultdict
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP, getcontext
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Set, Tuple

getcontext().prec = 50

_SAFE_TAG_RE = re.compile(r"^[A-Za-z0-9_.-]{1,80}$")
_EXCEL_ERRORS = {"#div/0!", "#n/a", "#value!", "#ref!", "#name?", "#num!", "#null!"}
_ND_TOKENS = {"nd", "n.d.", "not detected", "non-detect", "nondetect", "undetected"}
_BLOD_TOKENS = {"<lod", "<loq", "bdl", "blq", "below lod", "below loq", "below detection limit"}
_MISSING_TOKENS = {"", "na", "n/a", "nr", "n/r", "null", "none", "nan", "-", "--", "—", "missing", "unreported", "not reported"}

_CENSOR_INEQ_RE = re.compile(r"^\s*(<=|<|>=|>|≤|≥)\s*(.+)$")
_CENSOR_TOK_RE = re.compile(
    r"^\s*(<=|<|>=|>|≤|≥)?\s*(?:lod|loq|llod|lloq|ulq|uloq|dl|ql)\s*[\(:=]?\s*"
    r"([+-]?(?:\d{1,3}(?:,\d{3})+|\d+)(?:[.,]\d+)?|\.\d+)\s*([^\)\s]*)\)?\s*$",
    re.IGNORECASE,
)
_PLAIN_NUM_RE = re.compile(r"^([+-]?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?|[+-]?\.\d+)(?:([eE][+-]?\d+))?\s*(.*)$")
_ID_NAME_RE = re.compile(r"(?:^|_)(?:id|idx|index|row_id|record_id|sample_id|mix_id|subject_id|patient_id|study_id|specimen_id|unnamed_\d+)$", re.IGNORECASE)
_DOC_SHEET_RE = re.compile(r"(?:readme|note|notes|dict|dictionary|meta|metadata|legend|info|about|codebook|guide)", re.IGNORECASE)

_MOJIBAKE_PAIRS: List[Tuple[str, str]] = [
    ("Âµ", "µ"), ("Âμ", "μ"), ("Â°", "°"), ("Â±", "±"), ("Â·", "·"),
    ("Ã—", "×"), ("â‰¤", "≤"), ("â‰¥", "≥"), ("âˆ’", "-"), ("â€“", "-"), ("â€”", "-"),
    ("Î¼", "μ"),
]

_UNIT_ALIASES: Dict[str, str] = {
    "ug/l": "ug/L", "µg/l": "ug/L", "μg/l": "ug/L", "mcg/l": "ug/L", "ng/ml": "ug/L",
    "mg/l": "mg/L", "ug/ml": "mg/L", "µg/ml": "mg/L", "μg/ml": "mg/L",
    "g/l": "g/L", "mg/ml": "g/L", "mg/dl": "mg/dL", "g/dl": "g/dL", "ng/l": "ng/L",
    "mol/l": "mol/L", "m": "mol/L", "mmol/l": "mmol/L", "umol/l": "umol/L", "µmol/l": "umol/L", "μmol/l": "umol/L", "nmol/l": "nmol/L",
    "kg": "kg", "g": "g", "mg": "mg", "ug": "ug", "µg": "ug", "μg": "ug", "ng": "ng",
    "m3": "m^3", "m^3": "m^3", "l": "L", "ml": "mL", "ul": "uL", "µl": "uL", "μl": "uL",
    "km": "km", "cm": "cm", "mm": "mm", "um": "um", "µm": "um", "μm": "um", "nm": "nm",
    "s": "s", "sec": "s", "min": "min", "h": "h", "hr": "h", "d": "d", "day": "d", "days": "d",
    "pa": "Pa", "kpa": "kPa", "bar": "bar", "atm": "atm",
    "v": "V", "mv": "mV", "a": "A", "ma": "mA", "ma/cm2": "mA/cm^2", "ma/cm^2": "mA/cm^2", "a/m2": "A/m^2", "a/m^2": "A/m^2",
    "kg/m3": "kg/m^3", "kg/m^3": "kg/m^3", "g/cm3": "g/cm^3", "g/cm^3": "g/cm^3",
    "k": "K", "kelvin": "K", "°c": "degC", "degc": "degC", "c": "degC", "℃": "degC",
    "°f": "degF", "degf": "degF", "f": "degF", "℉": "degF",
    "%": "%", "pct": "%", "percent": "%", "ppm": "ppm", "ppb": "ppb",
}
_CASE_SENSITIVE_UNITS: Dict[str, str] = {
    "mPa": "mPa", "MPa": "MPa", "GPa": "GPa", "kPa": "kPa", "Pa": "Pa",
    "mM": "mmol/L", "uM": "umol/L", "µM": "umol/L", "μM": "umol/L", "nM": "nmol/L", "M": "mol/L",
    "m": "m",
}
_LINEAR_UNITS: Dict[str, Tuple[str, Decimal]] = {
    "ng/L": ("mass_conc", Decimal("1e-9")), "ug/L": ("mass_conc", Decimal("1e-6")),
    "mg/L": ("mass_conc", Decimal("1e-3")), "mg/dL": ("mass_conc", Decimal("1e-2")),
    "g/L": ("mass_conc", Decimal("1")), "g/dL": ("mass_conc", Decimal("10")),
    "nmol/L": ("molar_conc", Decimal("1e-9")), "umol/L": ("molar_conc", Decimal("1e-6")),
    "mmol/L": ("molar_conc", Decimal("1e-3")), "mol/L": ("molar_conc", Decimal("1")),
    "ng": ("mass", Decimal("1e-12")), "ug": ("mass", Decimal("1e-9")), "mg": ("mass", Decimal("1e-6")),
    "g": ("mass", Decimal("1e-3")), "kg": ("mass", Decimal("1")),
    "uL": ("volume", Decimal("1e-6")), "mL": ("volume", Decimal("1e-3")), "L": ("volume", Decimal("1")), "m^3": ("volume", Decimal("1000")),
    "nm": ("length", Decimal("1e-9")), "um": ("length", Decimal("1e-6")), "mm": ("length", Decimal("1e-3")),
    "cm": ("length", Decimal("1e-2")), "m": ("length", Decimal("1")), "km": ("length", Decimal("1000")),
    "s": ("time", Decimal("1")), "min": ("time", Decimal("60")), "h": ("time", Decimal("3600")), "d": ("time", Decimal("86400")),
    "mPa": ("pressure", Decimal("1e-3")), "Pa": ("pressure", Decimal("1")), "kPa": ("pressure", Decimal("1e3")),
    "MPa": ("pressure", Decimal("1e6")), "GPa": ("pressure", Decimal("1e9")), "bar": ("pressure", Decimal("1e5")), "atm": ("pressure", Decimal("101325")),
    "mV": ("voltage", Decimal("1e-3")), "V": ("voltage", Decimal("1")),
    "mA": ("current", Decimal("1e-3")), "A": ("current", Decimal("1")),
    "A/m^2": ("current_density", Decimal("1")), "mA/cm^2": ("current_density", Decimal("10")),
    "kg/m^3": ("density", Decimal("1")), "g/cm^3": ("density", Decimal("1000")),
    "%": ("fraction", Decimal("1e-2")), "ppm": ("fraction", Decimal("1e-6")), "ppb": ("fraction", Decimal("1e-9")),
}
_TEMP_UNITS = {"K", "degC", "degF"}


def require(cond: bool, msg: str) -> None:
    if not cond:
        raise ValueError(msg)


def _json_default(obj: Any) -> Any:
    if isinstance(obj, Path):
        return obj.as_posix()
    if isinstance(obj, Decimal):
        return format_decimal(obj)
    if isinstance(obj, (datetime.date, datetime.datetime)):
        return obj.isoformat()
    raise TypeError(f"Not JSON serializable: {type(obj).__name__}")


def encode_canonical(obj: Any) -> str:
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False, default=_json_default)


def canonical_hash(obj: Any) -> str:
    return hashlib.sha256(encode_canonical(obj).encode("utf-8")).hexdigest()


def digest_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 16), b""):
            h.update(chunk)
    return h.hexdigest()


def read_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8-sig"))


def write_json(path: Path, obj: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(obj, ensure_ascii=False, indent=2, allow_nan=False, default=_json_default) + "\n"
    path.write_bytes(text.encode("utf-8"))


def write_csv(path: Path, headers: Sequence[str], rows: Iterable[Sequence[Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\n")
    w.writerow(list(headers))
    for r in rows:
        w.writerow(["" if v is None else str(v) for v in r])
    path.write_bytes(buf.getvalue().encode("utf-8"))


def safe_rel_path(root: Path, rel: str) -> Path:
    require(isinstance(rel, str) and bool(rel.strip()), f"Invalid path: {rel!r}")
    p = (root / rel).resolve() if not Path(rel).is_absolute() else Path(rel).resolve()
    require(p.is_relative_to(root.resolve()) and p.is_file(), f"Missing or out-of-root file: {rel}")
    return p


def repair_mojibake(text: str) -> Tuple[str, int]:
    cur = text
    fixes = 0
    for bad, good in _MOJIBAKE_PAIRS:
        if bad in cur:
            fixes += cur.count(bad)
            cur = cur.replace(bad, good)
    return cur, fixes


def decode_bytes_audited(raw: bytes, forced_encoding: Optional[str] = None) -> Tuple[str, Dict[str, Any]]:
    """Decode bytes across UTF-16 LE/BE, UTF-8, GB18030, Shift-JIS, Big5, CP1252 with post-decode NUL/control audit."""
    if not raw:
        return "", {"encoding": "utf-8", "bom": False, "post_decode_nul_chars": 0}
    bom = False
    if forced_encoding:
        cands = [forced_encoding]
    elif raw.startswith(b"\xef\xbb\xbf"):
        bom = True
        cands = ["utf-8-sig"]
    elif raw.startswith(b"\xff\xfe"):
        bom = True
        cands = ["utf-16-le"]
    elif raw.startswith(b"\xfe\xff"):
        bom = True
        cands = ["utf-16-be"]
    else:
        nul_even = sum(1 for i in range(0, min(len(raw), 4000), 2) if raw[i] == 0)
        nul_odd = sum(1 for i in range(1, min(len(raw), 4000), 2) if raw[i] == 0)
        if len(raw) >= 4 and len(raw) % 2 == 0 and (nul_odd > len(raw[:4000]) * 0.2 or nul_even > len(raw[:4000]) * 0.2):
            cands = ["utf-16-le", "utf-16-be"] if nul_odd >= nul_even else ["utf-16-be", "utf-16-le"]
        else:
            cands = ["utf-8", "gb18030", "cp1252", "shift_jis", "big5"]

    best_txt: Optional[str] = None
    best_enc = ""
    best_score = -1e18
    errors: Dict[str, str] = {}
    for enc in cands:
        try:
            txt = raw.decode(enc)
        except UnicodeDecodeError as exc:
            errors[enc] = str(exc)
            continue
        if enc in ("utf-16-le", "utf-16-be") and txt.startswith("\ufeff"):
            txt = txt[1:]
        sample = txt[:6000]
        bad = (
            sample.count("\x00") * 50
            + sample.count("\ufffd") * 50
            + sum(1 for ch in sample if (ord(ch) < 32 and ch not in "\r\n\t") or (0xE000 <= ord(ch) <= 0xF8FF)) * 10
        )
        ascii_ok = sum(1 for ch in sample if 0x20 <= ord(ch) <= 0x7E or ch in "\r\n\t")
        cjk = sum(1 for ch in sample if 0x4E00 <= ord(ch) <= 0x9FFF or 0x3000 <= ord(ch) <= 0x30FF or 0xFF00 <= ord(ch) <= 0xFFEF)
        kana = sum(1 for ch in sample if 0x3040 <= ord(ch) <= 0x30FF)
        lat_hi = sum(1 for ch in sample if 0x00A0 <= ord(ch) <= 0x00FF)
        lat_runs = sum(len(m.group(0)) for m in re.finditer(r"[\u0080-\u00ff]{2,}", sample))
        bonus = 200 if enc.startswith("utf-") else (40 if enc == "gb18030" else 0)
        score = ascii_ok * 3 + cjk * 2 + kana * 12 + (lat_hi - lat_runs * 3) - bad + bonus
        if score > best_score:
            best_score = score
            best_txt = txt
            best_enc = enc
        if enc in ("utf-8", "utf-8-sig") and bad == 0:
            break
    require(best_txt is not None, f"Failed to decode {len(raw)} bytes: {errors}")
    assert best_txt is not None
    nul_n = best_txt.count("\x00")
    ctrl_n = sum(1 for ch in best_txt if ord(ch) < 32 and ch not in "\r\n\t")
    return best_txt, {"encoding": best_enc, "bom": bom, "post_decode_nul_chars": nul_n, "control_chars": ctrl_n}


def _normalize_raw_headers(raw_headers: Sequence[str], data_rows: Sequence[Sequence[str]]) -> Tuple[List[str], List[Dict[str, Any]]]:
    """Strip all-blank trailing header cells and disambiguate empty/duplicate headers deterministically."""
    hdrs = [repair_mojibake(str(h).strip())[0] for h in raw_headers]
    fixes: List[Dict[str, Any]] = []
    while len(hdrs) > 1 and not hdrs[-1]:
        idx_last = len(hdrs) - 1
        if all(len(r) <= idx_last or not str(r[idx_last]).strip() for r in data_rows):
            hdrs.pop()
            fixes.append({"index": idx_last, "raw": "", "normalized": None, "reason": "trailing_empty_header_stripped"})
        else:
            break
    out: List[str] = []
    seen: Set[str] = set()
    for idx, h in enumerate(hdrs):
        if not h:
            cand = f"unnamed_{idx + 1}"
            k = 2
            while cand in seen:
                cand = f"unnamed_{idx + 1}_{k}"
                k += 1
            fixes.append({"index": idx, "raw": "", "normalized": cand, "reason": "empty_header"})
            out.append(cand)
            seen.add(cand)
        elif h in seen:
            k = 2
            cand = f"{h}__{k}"
            while cand in seen:
                k += 1
                cand = f"{h}__{k}"
            fixes.append({"index": idx, "raw": h, "normalized": cand, "reason": "duplicate_header"})
            out.append(cand)
            seen.add(cand)
        else:
            out.append(h)
            seen.add(h)
    return out, fixes


def _sniff_delimiter(lines: Sequence[str], ext: str) -> str:
    if ext == ".tsv":
        return "\t"
    non_empty = [ln for ln in lines[:30] if ln.strip()]
    best_d, best_s = ",", -1
    for d in (",", "\t", ";", "|"):
        counts = [ln.count(d) for ln in non_empty[:15]]
        pos = [c for c in counts if c > 0]
        if not pos:
            continue
        mode_c = Counter(pos).most_common(1)[0][0]
        consistent = sum(1 for c in counts if c == mode_c)
        score = consistent * 10 + mode_c
        if score > best_s:
            best_s = score
            best_d = d
    return best_d


def _detect_header_and_footers(rows: List[Tuple[int, List[str]]], auto_strip: bool = True) -> Tuple[int, int, List[Dict[str, Any]], List[Dict[str, Any]]]:
    if not rows or not auto_strip:
        return 0, len(rows), [], []
    widths = [sum(1 for c in r if c.strip()) for _, r in rows]
    max_w = max(widths) if widths else 0
    h_idx = 0
    preamble: List[Dict[str, Any]] = []
    if max_w >= 2:
        while h_idx < min(len(rows) - 1, 10) and widths[h_idx] <= 1:
            preamble.append({"line": rows[h_idx][0], "text": " | ".join(c for c in rows[h_idx][1] if c.strip())[:180]})
            h_idx += 1
    e_idx = len(rows)
    footers: List[Dict[str, Any]] = []
    if max_w >= 2:
        while e_idx - 1 > h_idx + 1 and widths[e_idx - 1] <= 1:
            txt = " ".join(c for c in rows[e_idx - 1][1] if c.strip())
            if re.match(r"^(?:note|source|table|footer|summary|total|\*|†|#|注|备注|说明|来源|合计|总计)", txt, re.IGNORECASE):
                footers.insert(0, {"line": rows[e_idx - 1][0], "text": txt[:180]})
                e_idx -= 1
            else:
                break
    return h_idx, e_idx, preamble, footers


def _read_xlsx_stdlib(path: Path, sheet_name: Optional[str] = None) -> Tuple[List[str], str, List[Tuple[int, List[str]]], List[Dict[str, Any]]]:
    """Pure-stdlib multi-sheet XLSX reader preserving string cells & flagging uncached formulas."""
    ns = {"m": "http://schemas.openxmlformats.org/spreadsheetml/2006/main", "r": "http://schemas.openxmlformats.org/officeDocument/2006/relationships"}
    with zipfile.ZipFile(path) as zf:
        wb_xml = ET.fromstring(zf.read("xl/workbook.xml"))
        rels_xml = ET.fromstring(zf.read("xl/_rels/workbook.xml.rels"))
        rid_to_target = {el.attrib["Id"]: el.attrib["Target"].lstrip("/") for el in rels_xml}
        sheets: List[Tuple[str, str]] = []
        for sh in wb_xml.findall(".//m:sheets/m:sheet", ns):
            nm = sh.attrib["name"]
            rid = sh.attrib.get("{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id", "")
            tgt = rid_to_target.get(rid, "")
            if not tgt.startswith("xl/"):
                tgt = "xl/" + tgt
            sheets.append((nm, tgt))
        sheet_names = [s[0] for s in sheets]
        chosen = sheet_name
        if not chosen:
            data_sheets = [nm for nm in sheet_names if not _DOC_SHEET_RE.search(nm)]
            chosen = data_sheets[0] if data_sheets else sheet_names[0]
        require(chosen in sheet_names, f"Sheet {chosen!r} not in {sheet_names}")
        tgt_path = dict(sheets)[chosen]

        shared: List[str] = []
        if "xl/sharedStrings.xml" in zf.namelist():
            ss_xml = ET.fromstring(zf.read("xl/sharedStrings.xml"))
            for si in ss_xml.findall(".//m:si", ns):
                shared.append("".join(t.text or "" for t in si.findall(".//m:t", ns)))

        ws_xml = ET.fromstring(zf.read(tgt_path))
        grid: List[Tuple[int, List[str]]] = []
        uncached: List[Dict[str, Any]] = []

        def _col_idx(ref: str) -> int:
            letters = "".join(ch for ch in ref if ch.isalpha()).upper()
            n = 0
            for ch in letters:
                n = n * 26 + (ord(ch) - 64)
            return max(0, n - 1)

        for row_el in ws_xml.findall(".//m:sheetData/m:row", ns):
            r_num = int(row_el.attrib.get("r", len(grid) + 1))
            cells_map: Dict[int, str] = {}
            for c_el in row_el.findall("m:c", ns):
                ci = _col_idx(c_el.attrib.get("r", "A1"))
                ct = c_el.attrib.get("t", "")
                f_el = c_el.find("m:f", ns)
                v_el = c_el.find("m:v", ns)
                is_el = c_el.find("m:is", ns)
                if ct == "s" and v_el is not None and v_el.text is not None:
                    val = shared[int(v_el.text)]
                elif ct == "inlineStr" and is_el is not None:
                    val = "".join(t.text or "" for t in is_el.findall(".//m:t", ns))
                elif v_el is not None and v_el.text is not None:
                    val = v_el.text
                else:
                    val = ""
                    if f_el is not None and (f_el.text or "").strip():
                        uncached.append({"line": r_num, "col_index": ci + 1, "formula": "=" + f_el.text.strip()})
                cells_map[ci] = val
            if cells_map:
                max_c = max(cells_map)
                row_vals = [cells_map.get(i, "") for i in range(max_c + 1)]
                if any(v.strip() for v in row_vals):
                    grid.append((r_num, row_vals))
        return sheet_names, chosen, grid, uncached


def _quote_ident(name: str) -> str:
    return '"' + str(name).replace('"', '""') + '"'


def inspect_sqlite_readonly(path: Path) -> Dict[str, Any]:
    """Open SQLite strictly read-only, isolate broken views, and audit column typeof() storage classes."""
    with path.open("rb") as fh:
        require(fh.read(16) == b"SQLite format 3\x00", f"Invalid SQLite header: {path.name}")
    con = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)
    try:
        con.execute("PRAGMA query_only=ON")
        con.execute("PRAGMA trusted_schema=OFF")
        tables: Dict[str, Any] = {}
        errors: Dict[str, str] = {}
        for tname, ttype in con.execute(
            "SELECT name, type FROM sqlite_master WHERE type IN ('table','view') AND name NOT LIKE 'sqlite_%' ORDER BY type, name"
        ).fetchall():
            try:
                cols_info = [
                    {"name": r[1], "type": r[2], "pk": int(r[5])}
                    for r in con.execute(f"PRAGMA table_info({_quote_ident(tname)})").fetchall()
                ]
                fks = [
                    {"id": int(r[0]), "seq": int(r[1]), "from": r[3], "table": r[2], "to": r[4]}
                    for r in con.execute(f"PRAGMA foreign_key_list({_quote_ident(tname)})").fetchall()
                ]
                rcnt = int(con.execute(f"SELECT COUNT(*) FROM {_quote_ident(tname)}").fetchone()[0])
                typeof_audit: Dict[str, Dict[str, int]] = {}
                mixed_cols: List[str] = []
                for c in cols_info:
                    cn = c["name"]
                    tmap = {
                        str(t): int(cnt)
                        for t, cnt in con.execute(
                            f"SELECT typeof({_quote_ident(cn)}), COUNT(*) FROM {_quote_ident(tname)} GROUP BY typeof({_quote_ident(cn)})"
                        ).fetchall()
                    }
                    typeof_audit[cn] = tmap
                    non_null = {k for k in tmap if k != "null"}
                    if "text" in non_null and ({"integer", "real"} & non_null):
                        mixed_cols.append(cn)
                tables[tname] = {
                    "type": ttype,
                    "row_count": rcnt,
                    "columns": cols_info,
                    "foreign_keys": fks,
                    "typeof_audit": typeof_audit,
                    "mixed_typeof_columns": mixed_cols,
                }
            except sqlite3.Error as exc:
                errors[tname] = str(exc)
        return {"sqlite_version": sqlite3.sqlite_version, "tables": tables, "table_errors": errors}
    finally:
        con.close()


def query_sqlite_readonly(path: Path, sql: str, params: Sequence[Any] = ()) -> Tuple[List[str], List[Dict[str, Any]]]:
    require(bool(re.match(r"^\s*(?:SELECT|WITH)\b", sql, re.IGNORECASE)), "Only read-only SELECT/WITH SQL queries are allowed.")
    con = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)
    try:
        con.execute("PRAGMA query_only=ON")
        con.execute("PRAGMA trusted_schema=OFF")
        cur = con.execute(sql, list(params))
        headers = [d[0] for d in cur.description]
        rows: List[Dict[str, Any]] = []
        for idx, tup in enumerate(cur.fetchall(), 1):
            cells: Dict[str, str] = {}
            null_cols: List[str] = []
            for h, v in zip(headers, tup):
                if v is None:
                    cells[h] = ""
                    null_cols.append(h)
                elif isinstance(v, (bytes, bytearray)):
                    cells[h] = f"<BLOB:{len(v)}B>"
                elif isinstance(v, (datetime.date, datetime.datetime)):
                    cells[h] = v.isoformat()
                else:
                    cells[h] = str(v)
            rows.append({"_raw_row_idx": idx, "cells": cells, "_null_cols": null_cols})
        return headers, rows
    finally:
        con.close()


def load_table(path: Path, spec: Optional[Dict[str, Any]] = None) -> Tuple[Dict[str, Any], List[Dict[str, Any]]]:
    """Load CSV/TSV/JSON/JSONL/XLSX/SQLite into canonical row dicts with provenance metadata."""
    spec = dict(spec or {})
    ext = path.suffix.lower()
    meta: Dict[str, Any] = {"file": path.name, "sha256": digest_file(path), "format": ext.lstrip(".") or "csv"}
    with path.open("rb") as fh:
        magic = fh.read(16)
    is_sqlite = magic == b"SQLite format 3\x00" or ext in (".sqlite", ".sqlite3", ".db")

    headers: List[str] = []
    records: List[Dict[str, Any]] = []
    header_fixes: List[Dict[str, Any]] = []

    if is_sqlite:
        sq = inspect_sqlite_readonly(path)
        meta.update(sq)
        sql = spec.get("query")
        if not sql:
            tname = spec.get("table")
            if not tname:
                # Prefer non-metadata data tables with the most rows
                data_tbls = [
                    (info["row_count"], tn)
                    for tn, info in sq["tables"].items()
                    if info["type"] == "table" and not _DOC_SHEET_RE.search(tn)
                ]
                if not data_tbls:
                    data_tbls = [(info["row_count"], tn) for tn, info in sq["tables"].items()]
                require(bool(data_tbls), f"No readable tables in SQLite database {path.name}")
                tname = max(data_tbls)[1]
            require(tname in sq["tables"], f"SQLite table {tname!r} not in {list(sq['tables'])}")
            pks = sorted((c["pk"], c["name"]) for c in sq["tables"][tname]["columns"] if c["pk"])
            sql = f"SELECT * FROM {_quote_ident(tname)}" + (
                " ORDER BY " + ", ".join(_quote_ident(c) for _, c in pks) if pks else ""
            )
            meta["selected_table"] = tname
        meta["sql"] = sql
        headers, records = query_sqlite_readonly(path, sql, spec.get("params") or ())

    elif ext in (".xlsx", ".xlsm"):
        uncached: List[Dict[str, Any]] = []
        try:
            import openpyxl  # type: ignore

            wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
            wb_f = openpyxl.load_workbook(path, read_only=True, data_only=False)
            try:
                sheet_names = list(wb.sheetnames)
                chosen = spec.get("sheet")
                if not chosen:
                    data_sheets = [nm for nm in sheet_names if not _DOC_SHEET_RE.search(nm)]
                    chosen = data_sheets[0] if data_sheets else sheet_names[0]
                require(chosen in sheet_names, f"Sheet {chosen!r} not in {sheet_names}")
                grid: List[Tuple[int, List[str]]] = []
                for r_i, (rv, rf) in enumerate(zip(wb[chosen].iter_rows(values_only=False), wb_f[chosen].iter_rows(values_only=False)), 1):
                    row_vals: List[str] = []
                    for c_i, (cv, cf) in enumerate(zip(rv, rf), 1):
                        v, fv = cv.value, cf.value
                        nf = getattr(cv, "number_format", None)
                        if v is None and isinstance(fv, str) and fv.startswith("="):
                            uncached.append({"line": r_i, "col_index": c_i, "formula": fv})
                            row_vals.append("")
                        elif v is None:
                            row_vals.append("")
                        elif isinstance(v, (datetime.date, datetime.datetime)):
                            row_vals.append(v.isoformat())
                        elif not isinstance(v, bool) and isinstance(v, (int, float)) and float(v).is_integer() and int(v) >= 0 and isinstance(nf, str) and re.fullmatch(r"0+", nf.strip()):
                            row_vals.append(f"{int(v):0{len(nf.strip())}d}")
                        else:
                            row_vals.append(str(v))
                    if any(x.strip() for x in row_vals):
                        grid.append((r_i, row_vals))
            finally:
                wb.close()
                wb_f.close()
        except ImportError:
            sheet_names, chosen, grid, uncached = _read_xlsx_stdlib(path, spec.get("sheet"))
        meta["sheets"] = sheet_names
        meta["selected_sheet"] = chosen
        if uncached:
            meta["xlsx_uncached_formulas"] = uncached
        if grid:
            h_idx, e_idx, pre, fts = _detect_header_and_footers(grid, bool(spec.get("auto_strip_preamble_footer", True)))
            meta["preamble_lines"] = pre
            meta["footer_lines"] = fts
            data_slice = grid[h_idx + 1 : e_idx]
            headers, header_fixes = _normalize_raw_headers(grid[h_idx][1], [r for _, r in data_slice])
            for idx, (ln, row) in enumerate(data_slice, 1):
                cells = {h: (row[j] if j < len(row) else "") for j, h in enumerate(headers)}
                records.append({"_raw_row_idx": idx, "_line": ln, "cells": cells, "_null_cols": []})

    elif ext == ".xls":
        try:
            import xlrd  # type: ignore
        except ImportError as exc:
            raise ImportError("Reading legacy binary .xls files requires the optional 'xlrd' package (pip install xlrd>=2.0).") from exc
        wb = xlrd.open_workbook(filename=str(path))
        sheet_names = list(wb.sheet_names())
        chosen = spec.get("sheet")
        if not chosen:
            data_sheets = [nm for nm in sheet_names if not _DOC_SHEET_RE.search(nm)]
            chosen = data_sheets[0] if data_sheets else sheet_names[0]
        require(chosen in sheet_names, f"Sheet {chosen!r} not in {sheet_names}")
        sh = wb.sheet_by_name(chosen)
        grid = []
        for r_i in range(sh.nrows):
            row_vals: List[str] = []
            for c_i in range(sh.ncols):
                cell = sh.cell(r_i, c_i)
                ct, cv = cell.ctype, cell.value
                if ct in (xlrd.XL_CELL_EMPTY, xlrd.XL_CELL_BLANK):
                    row_vals.append("")
                elif ct == xlrd.XL_CELL_DATE:
                    try:
                        dt = xlrd.xldate_as_datetime(cv, wb.datemode)
                        row_vals.append(dt.isoformat())
                    except Exception:
                        row_vals.append(str(cv))
                elif ct == xlrd.XL_CELL_NUMBER:
                    row_vals.append(str(int(cv)) if float(cv).is_integer() else str(cv))
                elif ct == xlrd.XL_CELL_BOOLEAN:
                    row_vals.append("true" if cv else "false")
                elif ct == xlrd.XL_CELL_ERROR:
                    row_vals.append("#ERROR")
                else:
                    row_vals.append(str(cv))
            if any(x.strip() for x in row_vals):
                grid.append((r_i + 1, row_vals))
        meta["sheets"] = sheet_names
        meta["selected_sheet"] = chosen
        if grid:
            h_idx, e_idx, pre, fts = _detect_header_and_footers(grid, bool(spec.get("auto_strip_preamble_footer", True)))
            meta["preamble_lines"] = pre
            meta["footer_lines"] = fts
            data_slice = grid[h_idx + 1 : e_idx]
            headers, header_fixes = _normalize_raw_headers(grid[h_idx][1], [r for _, r in data_slice])
            for idx, (ln, row) in enumerate(data_slice, 1):
                cells = {h: (row[j] if j < len(row) else "") for j, h in enumerate(headers)}
                records.append({"_raw_row_idx": idx, "_line": ln, "cells": cells, "_null_cols": []})

    elif ext in (".json", ".jsonl"):
        raw = path.read_bytes()
        text, enc = decode_bytes_audited(raw, spec.get("encoding"))
        meta["encoding_audit"] = enc
        if ext == ".json":
            obj = json.loads(text, parse_float=Decimal)
            if "array_key" in spec:
                obj = obj[spec["array_key"]]
            elif isinstance(obj, dict):
                list_keys = [k for k, v in obj.items() if isinstance(v, list) and v and isinstance(v[0], dict)]
                require(len(list_keys) == 1, f"Specify array_key for wrapped JSON in {path.name}")
                obj = obj[list_keys[0]]
            require(isinstance(obj, list) and all(isinstance(x, dict) for x in obj), f"JSON {path.name} must be a list of objects.")
            items = list(enumerate(obj, 1))
        else:
            items = []
            for ln, s in enumerate(text.splitlines(), 1):
                if s.strip():
                    item = json.loads(s, parse_float=Decimal)
                    require(isinstance(item, dict), f"JSONL line {ln} is not an object.")
                    items.append((ln, item))
        seen_h: List[str] = []
        for _, it in items:
            for k in it:
                ks = str(k)
                if ks not in seen_h:
                    seen_h.append(ks)
        headers = seen_h
        for idx, (ln, it) in enumerate(items, 1):
            null_cols = [h for h in headers if it.get(h) is None]
            cells = {h: ("" if it.get(h) is None else str(it.get(h))) for h in headers}
            records.append({"_raw_row_idx": idx, "_line": ln, "cells": cells, "_null_cols": null_cols})

    else:
        raw = path.read_bytes()
        if not raw:
            meta.update({"headers": [], "row_count": 0, "empty_status": "empty_file"})
            return meta, []
        text, enc = decode_bytes_audited(raw, spec.get("encoding"))
        meta["encoding_audit"] = enc
        delim = spec.get("delimiter") or _sniff_delimiter(text.splitlines(), ext)
        meta["delimiter"] = delim
        parsed: List[Tuple[int, List[str]]] = []
        reader = csv.reader(io.StringIO(text), delimiter=delim)
        for ln, row in enumerate(reader, 1):
            if any(c.strip() for c in row):
                parsed.append((ln, row))
        skip_n = int(spec.get("skip_rows", 0))
        if skip_n > 0:
            parsed = parsed[skip_n:]
        if parsed:
            h_idx, e_idx, pre, fts = _detect_header_and_footers(parsed, bool(spec.get("auto_strip_preamble_footer", True)))
            meta["preamble_lines"] = pre
            meta["footer_lines"] = fts
            data_slice = parsed[h_idx + 1 : e_idx]
            headers, header_fixes = _normalize_raw_headers(parsed[h_idx][1], [r for _, r in data_slice])
            ragged: List[Dict[str, Any]] = []
            for idx, (ln, row) in enumerate(data_slice, 1):
                if len(row) == len(headers) + 1 and not row[-1].strip():
                    row = row[:-1]
                if len(row) != len(headers):
                    ragged.append({"line": ln, "raw_width": len(row), "expected_width": len(headers)})
                cells = {h: (row[j] if j < len(row) else "") for j, h in enumerate(headers)}
                records.append({"_raw_row_idx": idx, "_line": ln, "cells": cells, "_null_cols": []})
            if ragged:
                meta["ragged_rows"] = ragged

    meta["headers"] = headers
    meta["row_count"] = len(records)
    meta["empty_status"] = "non_empty" if records else ("header_only" if headers else "empty_file")
    if header_fixes:
        meta["header_fixes"] = header_fixes
    return meta, records


def _norm_compare_val(v: str) -> str:
    s = repair_mojibake(str(v or "").strip())[0]
    if not s:
        return ""
    try:
        d = Decimal(s)
        if d.is_finite():
            return format_decimal(d)
    except InvalidOperation:
        pass
    return s.lower()


def compare_rows(
    left_label: str,
    left_rows: Sequence[Dict[str, Any]],
    left_headers: Sequence[str],
    right_label: str,
    right_rows: Sequence[Dict[str, Any]],
    right_headers: Sequence[str],
    *,
    alias_map: Optional[Dict[str, str]] = None,
    max_diff_samples: int = 12,
) -> Dict[str, Any]:
    """Row-level cross-source parity check returning multiset status AND exact positional/value diffs."""
    amap = {k.strip().lower(): v.strip().lower() for k, v in (alias_map or {}).items()}

    def _canon(h: str) -> str:
        raw_l = h.strip().lower()
        if raw_l in amap:
            raw_l = amap[raw_l]
        no_unit = re.sub(r"\s*[\(\[].*?[\)\]]\s*", " ", raw_l)
        return re.sub(r"[^a-z0-9]+", "_", no_unit).strip("_")

    l_map = {_canon(h): h for h in left_headers}
    r_map = {_canon(h): h for h in right_headers}
    shared_keys = [k for k in l_map if k in r_map]
    if not shared_keys:
        return {
            "left": left_label,
            "right": right_label,
            "comparable": False,
            "reason": "no_shared_columns",
            "left_rows": len(left_rows),
            "right_rows": len(right_rows),
        }

    def _sig(row: Dict[str, Any], cmap: Dict[str, str]) -> Tuple[str, ...]:
        return tuple(_norm_compare_val(row["cells"].get(cmap[k], "")) for k in shared_keys)

    l_sigs = [_sig(r, l_map) for r in left_rows]
    r_sigs = [_sig(r, r_map) for r in right_rows]
    c_l, c_r = Counter(l_sigs), Counter(r_sigs)
    left_only = c_l - c_r
    right_only = c_r - c_l
    multiset_match = (not left_only) and (not right_only)

    positional_diffs: List[Dict[str, Any]] = []
    all_diff_indices: List[int] = []
    differing_cols: Set[str] = set()
    if len(left_rows) == len(right_rows):
        for idx, (lr, rr) in enumerate(zip(left_rows, right_rows), 1):
            row_d: Dict[str, Dict[str, str]] = {}
            for k in shared_keys:
                lv = str(lr["cells"].get(l_map[k], "")).strip()
                rv = str(rr["cells"].get(r_map[k], "")).strip()
                if _norm_compare_val(lv) != _norm_compare_val(rv):
                    differing_cols.add(l_map[k])
                    row_d[l_map[k]] = {"left": lv, "right": rv}
            if row_d:
                all_diff_indices.append(idx)
                if len(positional_diffs) < max_diff_samples:
                    positional_diffs.append({"row_idx": idx, "diffs": row_d})

    return {
        "left": left_label,
        "right": right_label,
        "comparable": True,
        "shared_columns": [l_map[k] for k in shared_keys],
        "left_rows": len(left_rows),
        "right_rows": len(right_rows),
        "row_count_match": len(left_rows) == len(right_rows),
        "exact_multiset_match": multiset_match,
        "left_only_count": sum(left_only.values()),
        "right_only_count": sum(right_only.values()),
        "differing_columns": sorted(differing_cols),
        "differing_row_count": len(all_diff_indices),
        "differing_row_indices": all_diff_indices,
        "positional_row_diffs": positional_diffs,
        "left_only_samples": [dict(zip([l_map[k] for k in shared_keys], sig)) for sig in list(left_only.keys())[:5]],
        "right_only_samples": [dict(zip([r_map[k] for k in shared_keys], sig)) for sig in list(right_only.keys())[:5]],
    }


def format_decimal(d: Decimal) -> str:
    if d == 0:
        return "0"
    s = format(d.normalize(), "f")
    if "." in s:
        s = s.rstrip("0").rstrip(".")
    return "0" if s in ("-0", "") else s


def canonicalize_unit(raw: Optional[str]) -> Dict[str, Any]:
    if raw is None or not str(raw).strip():
        return {"canonical": None, "known": False, "dimension": None}
    s = repair_mojibake(str(raw).strip())[0]
    s = s.replace("²", "^2").replace("³", "^3").replace(" ", "")
    if s in _CASE_SENSITIVE_UNITS:
        c = _CASE_SENSITIVE_UNITS[s]
    else:
        c = _UNIT_ALIASES.get(s.lower(), s)
    if c in _TEMP_UNITS:
        return {"canonical": c, "known": True, "dimension": "temperature"}
    if c in _LINEAR_UNITS:
        return {"canonical": c, "known": True, "dimension": _LINEAR_UNITS[c][0]}
    return {"canonical": c, "known": False, "dimension": None}


def convert_decimal(
    value: Decimal,
    from_unit: str,
    to_unit: str,
    *,
    molecular_weight_g_mol: Optional[Any] = None,
    custom_factor: Optional[Any] = None,
    custom_offset: Any = 0,
    max_decimals: Optional[int] = None,
    is_interval_width: bool = False,
) -> Dict[str, Any]:
    """Exact 50-digit Decimal unit conversion with affine interval-width safety and round-trip check."""
    fi, ti = canonicalize_unit(from_unit), canonicalize_unit(to_unit)
    fu, tu = fi["canonical"], ti["canonical"]

    def _finish(out_exact: Decimal, back_fn, status: str, formula: str) -> Dict[str, Any]:
        exact_str = format_decimal(out_exact)
        rtz = False
        deliv = out_exact
        if max_decimals is not None:
            q = Decimal(10) ** (-int(max_decimals))
            rounded = out_exact.quantize(q, rounding=ROUND_HALF_UP)
            if out_exact != 0 and rounded == 0:
                rtz = True
            else:
                deliv = rounded
        deliv_str = exact_str if rtz else format_decimal(deliv)
        back = back_fn(out_exact)
        tol = max(Decimal("1e-12"), abs(value) * Decimal("1e-12"))
        return {
            "ok": True,
            "status": status,
            "from_unit": fu,
            "to_unit": tu,
            "converted_decimal": out_exact,
            "exact_str": exact_str,
            "converted_str": deliv_str,
            "formula": formula,
            "is_interval_width": is_interval_width,
            "rounding_to_zero_loss": rtz,
            "round_trip_ok": abs(back - value) <= tol,
        }

    if custom_factor is not None:
        fac = Decimal(str(custom_factor))
        off = Decimal(str(custom_offset or 0))
        if fac == 0:
            return {"ok": False, "status": "zero_factor", "from_unit": fu, "to_unit": tu}
        if is_interval_width:
            sl = abs(fac)
            return _finish(value * sl, lambda y: y / sl, "converted_custom_width", f"x * {format_decimal(sl)}")
        return _finish(value * fac + off, lambda y: (y - off) / fac, "converted_custom", f"x * {format_decimal(fac)} + {format_decimal(off)}")

    if fu == tu and fu is not None:
        return _finish(value, lambda y: y, "identity" if fi["known"] else "identity_unverified", "identity")
    if not fi["known"] or not ti["known"]:
        return {"ok": False, "status": "unknown_unit", "from_unit": fu, "to_unit": tu}

    fd, td = fi["dimension"], ti["dimension"]
    if fd == "temperature" and td == "temperature":
        if is_interval_width:
            if fu in ("K", "degC") and tu in ("K", "degC"):
                return _finish(value, lambda y: y, "converted_affine_width", f"width({fu}->{tu}: x*1)")
            if fu == "degF":
                return _finish(value * Decimal(5) / Decimal(9), lambda y: y * Decimal(9) / Decimal(5), "converted_affine_width", f"width({fu}->{tu}: x*5/9)")
            return _finish(value * Decimal(9) / Decimal(5), lambda y: y * Decimal(5) / Decimal(9), "converted_affine_width", f"width({fu}->{tu}: x*9/5)")
        def _to_k(x: Decimal, u: str) -> Decimal:
            return x if u == "K" else (x + Decimal("273.15") if u == "degC" else (x - Decimal("32")) * Decimal(5) / Decimal(9) + Decimal("273.15"))
        def _from_k(k: Decimal, u: str) -> Decimal:
            return k if u == "K" else (k - Decimal("273.15") if u == "degC" else (k - Decimal("273.15")) * Decimal(9) / Decimal(5) + Decimal("32"))
        return _finish(_from_k(_to_k(value, fu), tu), lambda y: _from_k(_to_k(y, tu), fu), "converted_affine", f"affine({fu}->{tu})")

    if {fd, td} == {"mass_conc", "molar_conc"}:
        if molecular_weight_g_mol is None:
            return {"ok": False, "status": "requires_molecular_weight", "from_unit": fu, "to_unit": tu}
        mw = Decimal(str(molecular_weight_g_mol))
        if mw <= 0:
            return {"ok": False, "status": "invalid_molecular_weight", "from_unit": fu, "to_unit": tu}
        ff, tf = _LINEAR_UNITS[fu][1], _LINEAR_UNITS[tu][1]
        if fd == "mass_conc":
            return _finish((value * ff / mw) / tf, lambda y: (y * tf * mw) / ff, "converted_mw", f"(x*{format_decimal(ff)}/MW)/{format_decimal(tf)}")
        return _finish((value * ff * mw) / tf, lambda y: (y * tf / mw) / ff, "converted_mw", f"(x*{format_decimal(ff)}*MW)/{format_decimal(tf)}")

    if fd == td and fd is not None:
        ratio = _LINEAR_UNITS[fu][1] / _LINEAR_UNITS[tu][1]
        return _finish(value * ratio, lambda y: y / ratio, "converted_linear", f"x * {format_decimal(ratio)}")

    return {"ok": False, "status": "dimension_mismatch", "from_unit": fu, "to_unit": tu}


def classify_cell(
    raw_val: str,
    *,
    is_null: bool = False,
    sentinels: Sequence[Any] = (),
    allow_zero_as_sentinel: bool = False,
    strip_footnotes: bool = True,
) -> Dict[str, Any]:
    """10-class scientific cell classifier separating true zero, <LOD, >ULQ, ND, NA, sentinels, and Excel errors."""
    if is_null:
        return {"status": "missing_explicit", "raw": "", "numeric": None, "censor_op": None, "censor_bound": None, "unit": None}
    s = repair_mojibake(unicodedata.normalize("NFKC", str(raw_val or "")).strip())[0]
    s = s.replace("\u2212", "-").replace("\u2013", "-").replace("\u2014", "-")
    if strip_footnotes and s:
        st = s.rstrip("*†‡§#").strip()
        if st:
            s = st
    low = s.lower()
    if low in _MISSING_TOKENS:
        return {"status": "missing_explicit", "raw": raw_val, "numeric": None, "censor_op": None, "censor_bound": None, "unit": None}
    if low in _EXCEL_ERRORS:
        return {"status": "excel_error", "raw": raw_val, "numeric": None, "censor_op": None, "censor_bound": None, "unit": None}
    if low in _ND_TOKENS:
        return {"status": "not_detected", "raw": raw_val, "numeric": None, "censor_op": "ND", "censor_bound": None, "unit": None}
    if low in _BLOD_TOKENS:
        return {"status": "below_lod", "raw": raw_val, "numeric": None, "censor_op": "<", "censor_bound": None, "unit": None}

    m_ct = _CENSOR_TOK_RE.match(s)
    m_ci = _CENSOR_INEQ_RE.match(s) if not m_ct else None
    if m_ct or m_ci:
        if m_ct:
            op = (m_ct.group(1) or "<").replace("≤", "<=").replace("≥", ">=")
            num_s = m_ct.group(2).replace(",", "")
            u_s = (m_ct.group(3) or "").strip() or None
        else:
            op = m_ci.group(1).replace("≤", "<=").replace("≥", ">=")
            m_p = _PLAIN_NUM_RE.match(m_ci.group(2).strip())
            if not m_p:
                return {"status": "invalid_parse", "raw": raw_val, "numeric": None, "censor_op": None, "censor_bound": None, "unit": None}
            num_s = m_p.group(1).replace(",", "") + (m_p.group(2) or "")
            u_s = m_p.group(3).strip() or None
        try:
            bdec = Decimal(num_s)
            if not bdec.is_finite():
                raise InvalidOperation()
        except InvalidOperation:
            return {"status": "invalid_parse", "raw": raw_val, "numeric": None, "censor_op": None, "censor_bound": None, "unit": None}
        st_lbl = "below_lod" if op.startswith("<") else "above_ulq"
        return {"status": st_lbl, "raw": raw_val, "numeric": None, "censor_op": op, "censor_bound": bdec, "unit": u_s}

    m_n = _PLAIN_NUM_RE.match(s)
    if m_n:
        num_s = m_n.group(1).replace(",", "") + (m_n.group(2) or "")
        rest = m_n.group(3).strip()
        u_s = None
        if rest:
            ci = canonicalize_unit(rest)
            if not ci["known"]:
                return {"status": "invalid_parse", "raw": raw_val, "numeric": None, "censor_op": None, "censor_bound": None, "unit": None}
            u_s = rest
        try:
            d = Decimal(num_s)
            if not d.is_finite():
                raise InvalidOperation()
        except InvalidOperation:
            return {"status": "invalid_parse", "raw": raw_val, "numeric": None, "censor_op": None, "censor_bound": None, "unit": None}
        for tok in sentinels:
            try:
                sd = Decimal(str(tok).strip())
                if sd == d and (d != 0 or allow_zero_as_sentinel):
                    return {"status": "sentinel_numeric", "raw": raw_val, "numeric": None, "censor_op": None, "censor_bound": None, "unit": u_s}
            except InvalidOperation:
                pass
        return {
            "status": "true_zero" if d == 0 else "valid_numeric",
            "raw": raw_val,
            "numeric": d,
            "censor_op": None,
            "censor_bound": None,
            "unit": u_s,
        }
    return {"status": "valid_string", "raw": raw_val, "numeric": None, "censor_op": None, "censor_bound": None, "unit": None}


def is_identifier_column(name: str, values: Sequence[str], *, declared_type: Optional[str] = None) -> bool:
    """Detect primary-key / monotonic ID columns so they are excluded from descriptive means and statistical tests."""
    if declared_type and declared_type.strip().lower() in ("id", "identifier", "key", "pk"):
        return True
    non_empty = [str(v).strip() for v in values if str(v).strip()]
    if not non_empty:
        return False
    if _ID_NAME_RE.search(name.strip()):
        # Confirm high uniqueness or integer sequence
        if len(set(non_empty)) >= max(3, int(len(non_empty) * 0.8)):
            return True
    # Also catch unnamed sequential 0..N-1 or 1..N integer columns
    if len(non_empty) >= 10 and len(set(non_empty)) == len(non_empty):
        try:
            ints = [int(v) for v in non_empty]
            if ints == list(range(ints[0], ints[0] + len(ints))) and name.strip().lower() in ("", "unnamed_1", "row", "row_num", "index", "id"):
                return True
        except ValueError:
            pass
    return False


def format_significant(val: Optional[float], digits: int = 4) -> str:
    if val is None:
        return "N/A"
    """Non-zero rounding guard: never round tiny non-zero numbers (p-values or effects) to '0.0000'."""
    if not math.isfinite(val):
        return "NaN"
    if val == 0.0:
        return "0"
    if abs(val) < 1e-4 or abs(val) >= 1e6:
        return f"{val:.3e}"
    s = f"{val:.{digits}f}"
    if float(s) == 0.0 and val != 0.0:
        return f"{val:.3e}"
    return s


def resolve_pointer(obj: Any, ptr: str) -> Any:
    require(isinstance(ptr, str), f"Pointer must be str: {ptr!r}")
    if ptr == "":
        return obj
    require(ptr.startswith("/"), f"Pointer must start with '/': {ptr!r}")
    cur = obj
    for raw_part in ptr[1:].split("/"):
        part = raw_part.replace("~1", "/").replace("~0", "~")
        if isinstance(cur, list):
            idx = int(part)
            require(0 <= idx < len(cur), f"Index {idx} out of range in {ptr}")
            cur = cur[idx]
        elif isinstance(cur, dict):
            require(part in cur, f"Missing key {part!r} in {ptr}; available: {sorted(cur.keys())[:20]}")
            cur = cur[part]
        else:
            raise ValueError(f"Cannot traverse {type(cur).__name__} at {part!r} in {ptr}")
    return cur


def _bind_node(node: Any, ctx: Dict[str, Any]) -> Any:
    if isinstance(node, list):
        return [_bind_node(x, ctx) for x in node]
    if isinstance(node, dict):
        if set(node.keys()) == {"$ref"}:
            return resolve_pointer(ctx, node["$ref"])
        return {k: _bind_node(v, ctx) for k, v in node.items()}
    return node


def _is_json_type(val: Any, t: str) -> bool:
    if t == "object":
        return isinstance(val, dict)
    if t == "array":
        return isinstance(val, list)
    if t == "string":
        return isinstance(val, str)
    if t == "boolean":
        return isinstance(val, bool)
    if t == "null":
        return val is None
    if t == "number":
        return isinstance(val, (int, float)) and not isinstance(val, bool)
    if t == "integer":
        return isinstance(val, int) and not isinstance(val, bool)
    return True


_SCHEMA_META_KEYS = frozenset({
    "type", "additionalProperties", "expected_files", "output_filename", "description", "title",
    "required", "required_fields", "required_keys", "properties", "items", "enum",
    "minimum", "maximum", "exclusiveMinimum", "exclusiveMaximum", "minLength", "minItems",
    "maxItems",
})
PROTECTED_COMPUTED_KEYS = frozenset({
    "primary_result",
    "statistics", "cleaning_summary", "change_records", "changes", "exclusion_ledger",
    "sensitivity", "figures", "tables", "artifacts", "provenance", "compliance_checks",
})


def _contains_unresolved_placeholder(obj: Any) -> bool:
    if isinstance(obj, str):
        return "{{M:" in obj
    if isinstance(obj, list):
        return any(_contains_unresolved_placeholder(v) for v in obj)
    if isinstance(obj, dict):
        return any(_contains_unresolved_placeholder(v) for v in obj.values())
    return False


def contract_declared_keys(spec: Any) -> Tuple[List[str], Dict[str, Any], Optional[set]]:
    """Unified contract key parser shared by builder and validator."""
    if isinstance(spec, list):
        req = [str(x) for x in spec]
        return req, {}, None
    if not isinstance(spec, dict):
        return [], {}, None
    req_keys: List[str] = []
    for rkey in ("required", "required_fields", "required_keys"):
        for k in spec.get(rkey) or []:
            if isinstance(k, str) and k not in req_keys:
                req_keys.append(k)
    props = spec.get("properties") if isinstance(spec.get("properties"), dict) else {}
    if not props and not req_keys:
        for k in spec:
            if isinstance(k, str) and k not in _SCHEMA_META_KEYS:
                req_keys.append(k)
    allowed: Optional[set] = None
    if spec.get("additionalProperties") is False:
        if props:
            allowed = set(props.keys())
        elif req_keys:
            allowed = set(req_keys)
    return req_keys, props, allowed


def validate_contract_schema(val: Any, spec: Any, path: str = "") -> List[str]:
    """Validate JSON Schema / closed-contract rules strictly without fabricating values."""
    errs: List[str] = []
    if isinstance(spec, list):
        spec = {"required": [str(x) for x in spec]}
    if not isinstance(spec, dict):
        return errs
    typ = spec.get("type")
    if isinstance(typ, str) and not _is_json_type(val, typ):
        errs.append(f"{path or '/'}: expected {typ}, got {type(val).__name__}")
        return errs
    if isinstance(spec.get("enum"), list) and val not in spec["enum"]:
        errs.append(f"{path or '/'}: {val!r} not in enum {spec['enum']}")
    if isinstance(val, (int, float)) and not isinstance(val, bool):
        if "minimum" in spec and val < float(spec["minimum"]):
            errs.append(f"{path or '/'}: {val} < minimum {spec['minimum']}")
        if "maximum" in spec and val > float(spec["maximum"]):
            errs.append(f"{path or '/'}: {val} > maximum {spec['maximum']}")
        if "exclusiveMinimum" in spec and val <= float(spec["exclusiveMinimum"]):
            errs.append(f"{path or '/'}: {val} <= exclusiveMinimum {spec['exclusiveMinimum']}")
        if "exclusiveMaximum" in spec and val >= float(spec["exclusiveMaximum"]):
            errs.append(f"{path or '/'}: {val} >= exclusiveMaximum {spec['exclusiveMaximum']}")
    if isinstance(val, str):
        if "minLength" in spec and len(val) < int(spec["minLength"]):
            errs.append(f"{path or '/'}: len {len(val)} < minLength {spec['minLength']}")
    if isinstance(val, dict):
        req_keys, props, allowed = contract_declared_keys(spec)
        for rk in req_keys:
            if rk not in val:
                errs.append(f"{path}/{rk}: missing required key")
        if allowed is not None:
            extra = sorted(set(val.keys()) - allowed)
            if extra:
                errs.append(f"{path or '/'}: unexpected keys {extra}")
        for k in val.keys() & props.keys():
            errs.extend(validate_contract_schema(val[k], props[k], f"{path}/{k}"))
    if isinstance(val, list):
        if "maxItems" in spec and len(val) > int(spec["maxItems"]):
            errs.append(f"{path or '/'}: len {len(val)} > maxItems {spec['maxItems']}")
        if "minItems" in spec and len(val) < int(spec["minItems"]):
            errs.append(f"{path or '/'}: len {len(val)} < minItems {spec['minItems']}")
        if isinstance(spec.get("items"), dict):
            for i, item in enumerate(val):
                errs.extend(validate_contract_schema(item, spec["items"], f"{path}/{i}"))
    return errs


def build_contract_result(
    case_obj: Dict[str, Any],
    ctx: Dict[str, Any],
    *,
    extra_fields: Optional[Dict[str, Any]] = None,
    binding_spec: Optional[Dict[str, Any]] = None,
    out_dir: Optional[Path] = None,
) -> Tuple[Dict[str, Any], List[str]]:
    """Build contract-compliant result.json from verified provenance only (never fabricating unbound scientific values)."""
    case_id = str(case_obj.get("case_id") or ctx.get("case_id") or "analysis_case")
    contract = case_obj.get("output_contract")
    if isinstance(contract, list):
        contract = {"required": [str(x) for x in contract]}
    req_keys, props, allowed = contract_declared_keys(contract)

    if binding_spec and isinstance(binding_spec.get("template"), dict):
        res = _bind_node(binding_spec["template"], ctx)
    else:
        default_map: Dict[str, Any] = {
            "case_id": case_id,
            "status": ctx["status"],
            "sources": ctx["sources"],
            "primary_result": ctx["primary_result"],
            "summary": ctx["summary"],
            "answers": ctx["answers"],
            "statistics": ctx["statistics"],
            "key_metrics": ctx["key_metrics"],
            "metrics_summary": ctx["key_metrics"],
            "change_records": ctx["change_records"],
            "changes": ctx["change_records"],
            "cleaning_summary": ctx["cleaning_summary"],
            "exclusion_ledger": ctx["exclusion_ledger"],
            "sensitivity": ctx["sensitivity"],
            "figures": ctx["figures"],
            "tables": ctx["tables"],
            "artifacts": ctx["artifacts"],
            "uncertainty": ctx["uncertainty"],
            "warnings": ctx["warnings"],
            "exceptions": ctx["exceptions"],
            "missing_materials": ctx["limitations"]["missing_materials"],
            "cannot_determine": ctx["limitations"]["cannot_determine"],
            "execution_failures": ctx["limitations"]["execution_failures"],
            "editable_source": "cleaned_data.csv",
            "export_artifact": "analysis_report.md",
            "content_map": ctx["content_map"],
            "compliance_checks": ctx["compliance_checks"],
            "provenance": ctx["provenance"],
        }
        res = {
            "case_id": case_id,
            "status": ctx["status"],
            "sources": ctx["sources"],
            "summary": ctx["summary"],
            "primary_result": ctx["primary_result"],
            "statistics": ctx["statistics"],
            "change_records": ctx["change_records"],
            "uncertainty": ctx["uncertainty"],
            "artifacts": ctx["artifacts"],
            "warnings": ctx["warnings"],
            "exceptions": ctx["exceptions"],
            "missing_materials": ctx["limitations"]["missing_materials"],
            "cannot_determine": ctx["limitations"]["cannot_determine"],
            "execution_failures": ctx["limitations"]["execution_failures"],
        }
        if isinstance(contract, dict):
            plain_keys = list(req_keys)
            if not props and not plain_keys:
                for k in contract:
                    if k not in ("type", "additionalProperties", "expected_files", "output_filename", "description", "title"):
                        plain_keys.append(k)
            for k in list(dict.fromkeys(plain_keys + list(props.keys()))):
                if k in default_map:
                    # A requested answer/uncertainty may have a custom closed shape.
                    # Leave it pending instead of publishing an invalid default.
                    if k in ("answers", "uncertainty") and validate_contract_schema(default_map[k], props.get(k)):
                        res.pop(k, None)
                    else:
                        res[k] = default_map[k]
                # Never fabricate placeholder numbers, booleans, strings, or nested objects for unbound keys!

    conflict_errs: List[str] = []
    if extra_fields:
        for k, v in extra_fields.items():
            if k in PROTECTED_COMPUTED_KEYS and (k in res or (not binding_spec and k in default_map)):
                expected_v = res.get(k) if k in res else default_map.get(k)
                if v != expected_v:
                    conflict_errs.append(
                        f"Protected machine-computed field {k!r} cannot be overridden via extra_fields; use --binding for schema projection or place narrative commentary under 'answers'."
                    )
                    continue
            res[k] = v

    if _contains_unresolved_placeholder(res):
        conflict_errs.append("Unresolved {{M:...}} placeholder found in result.json; render templates via report.extra_files rather than extra_fields.")

    if allowed is not None:
        if "case_id" not in allowed:
            conflict_errs.append("Contract conflict: additionalProperties=false excludes required top-level case_id")
        else:
            res["case_id"] = case_id
        res = {k: v for k, v in res.items() if k in allowed}
    else:
        res["case_id"] = case_id

    errs = conflict_errs + (validate_contract_schema(res, contract) if isinstance(contract, dict) else [])
    if isinstance(contract, dict) and out_dir is not None:
        for ef in contract.get("expected_files") or []:
            rel = str(ef).strip().replace("\\", "/")
            for pref in ("/app/output/", "app/output/", "./output/", "output/", "./"):
                if rel.startswith(pref):
                    rel = rel[len(pref) :]
            if rel == "result.json":
                continue
            fp = (out_dir / rel).resolve()
            if not (fp.is_relative_to(out_dir.resolve()) and fp.is_file() and fp.stat().st_size > 0):
                errs.append(f"Missing or empty expected output file: {rel}")
    return res, errs
