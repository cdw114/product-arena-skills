"""Data intake, dictionary/unit resolution, and reversible cleaning audit engine."""

from __future__ import annotations

import csv
from collections import Counter, defaultdict
from decimal import Decimal, InvalidOperation, getcontext
import json
import math
from pathlib import Path
import re
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

getcontext().prec = 50

from .math_core import is_finite, mad_raw, quantile
from .sqlite_audit import execute_audited_query, extract_units_from_metadata_tables, inspect_sqlite, sha256_file

MISSING_TOKENS = {"", "na", "n/a", "nan", "null", "none", "nil", ".", "-", "--", "?", "missing", "unknown", "unk", "#n/a", "#na", "#value!", "inf", "-inf", "infinity", "-infinity"}
COMMON_NUMERIC_SENTINELS = {-9999.0, -999.0, -99.0, 9999.0, 99999.0, 999999.0}

CASE_SENSITIVE_UNIT_MAP: Dict[str, Tuple[str, str, Decimal]] = {
    "mPa": ("pressure", "MPa", Decimal("1e-9")), "MPa": ("pressure", "MPa", Decimal("1")),
    "kPa": ("pressure", "MPa", Decimal("1e-3")), "GPa": ("pressure", "MPa", Decimal("1e3")), "Pa": ("pressure", "MPa", Decimal("1e-6")),
}
_UNIT_SPECS = (
    ("mass", "mg", [("kg", "1e6"), ("g", "1e3"), ("mg", "1"), ("ug", "1e-3"), ("μg", "1e-3"), ("µg", "1e-3"), ("mcg", "1e-3"), ("ng", "1e-6")]),
    ("conc_mass_vol", "mg/L", [("g/l", "1e3"), ("mg/l", "1"), ("ug/l", "1e-3"), ("μg/l", "1e-3"), ("µg/l", "1e-3"), ("ng/l", "1e-6"), ("mg/ml", "1e3"), ("ug/ml", "1"), ("μg/ml", "1"), ("µg/ml", "1"), ("ng/ml", "1e-3"), ("pg/ml", "1e-6"), ("mg/dl", "10")]),
    ("length", "cm", [("m", "100"), ("cm", "1"), ("mm", "0.1"), ("um", "1e-4"), ("μm", "1e-4"), ("µm", "1e-4")]),
    ("pressure", "MPa", [("gpa", "1e3"), ("mpa", "1"), ("kpa", "1e-3"), ("pa", "1e-6")]),
    ("volume", "mL", [("l", "1e3"), ("ml", "1"), ("ul", "1e-3"), ("μl", "1e-3"), ("µl", "1e-3")]),
    ("time", "s", [("h", "3600"), ("hr", "3600"), ("min", "60"), ("s", "1"), ("sec", "1"), ("ms", "1e-3")]),
)
UNIT_CONVERSION_MAP: Dict[str, Tuple[str, str, Decimal]] = {u: (dim, canon, Decimal(fac)) for dim, canon, pairs in _UNIT_SPECS for u, fac in pairs}

_HEADER_SUFFIX_MAP = {
    "kg_m3": "kg/m^3", "kg_per_m3": "kg/m^3", "kg_m2": "kg/m^2", "kg_per_m2": "kg/m^2", "g_cm3": "g/cm^3",
    "g_m2": "g/m^2", "g_min": "g/min", "ml_min": "mL/min", "l_min": "L/min", "gpa": "GPa", "mpa": "MPa",
    "kpa": "kPa", "pa": "Pa", "mm3": "mm^3", "cm3": "cm^3", "um3": "um^3", "μm3": "μm^3", "m3": "m^3",
    "mm2": "mm^2", "cm2": "cm^2", "m2": "m^2", "pg_ml": "pg/mL", "ng_ml": "ng/mL", "ug_ml": "ug/mL",
    "μg_ml": "μg/mL", "mg_ml": "mg/mL", "mg_l": "mg/L", "ug_l": "ug/L", "μg_l": "μg/L", "ng_l": "ng/L",
    "pg_l": "pg/L", "g_l": "g/L", "meq_l": "mEq/L", "mg_dl": "mg/dL", "iu_ml": "IU/mL", "u_ml": "U/mL",
    "iu_l": "IU/L", "u_l": "U/L", "umol_l": "umol/L", "μmol_l": "μmol/L", "nmol_l": "nmol/L", "mmol_l": "mmol/L",
    "mol_l": "mol/L", "mg_kg": "mg/kg", "ug_kg": "ug/kg", "μg_kg": "μg/kg", "mg_g": "mg/g", "ug_g": "ug/g",
    "μg_g": "μg/g", "mmhg": "mmHg", "kj_mol": "kJ/mol", "kcal_mol": "kcal/mol", "wt_pct": "wt%", "pct": "%",
    "percent": "%", "fold_change": "fold", "fold": "fold", "au": "AU", "bpm": "bpm", "ghz": "GHz", "mhz": "MHz",
    "khz": "kHz", "hz": "Hz", "mv": "mV", "ma": "mA", "ev": "eV", "ppm": "ppm", "ppb": "ppb", "pp": "pp",
    "yr": "yr", "yrs": "yr", "year": "yr", "years": "yr", "degc": "°C", "°c": "°C", "℃": "°C",
}
_BASE_UNITS = {"cm", "mm", "um", "μm", "nm", "kg", "mg", "ug", "μg", "ng", "pg", "ml", "ul", "μl", "months", "month", "weeks", "week", "days", "day", "hrs", "hr", "min", "sec", "ratio", "m", "g", "l", "s", "c", "k"}
_HEADER_UNIT_SUFFIX_RE = re.compile(r"_(" + "|".join(re.escape(u) for u in sorted(set(_HEADER_SUFFIX_MAP) | _BASE_UNITS, key=len, reverse=True)) + r")$", re.I)
_CENSORED_BOUND_RE = re.compile(r"^\s*(<=|>=|<|>|≤|≥)\s*([+-]?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?(?:[eE][+-]?\d+)?)(?:\s*([a-zA-Zμµ%/][a-zA-Z0-9μµ%/^._-]*))?\s*$")
_CENSORED_LABEL_RE = re.compile(r"^\s*(?:<\s*lod|<\s*loq|blq|bdl|nd|n\.d\.|below\s+lod|below\s+loq)\s*$", re.I)
_FOOTER_PREFIX_RE = re.compile(r"^\s*(?:合计|总计|小计|备注|注[:：]|说明[:：]|total\b|summary\b|note[:\s]|footer[:\s]|source[:\s])", re.I)
_INLINE_NUM_UNIT_RE = re.compile(r"^\s*([+-]?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?(?:[eE][+-]?\d+)?)\s*([a-zA-Zμµ%/][a-zA-Z0-9μµ%/^._-]*)\s*$")
_HEADER_UNIT_BRACKET_RE = re.compile(r"[\(\[\{（【]\s*([^()\[\]{}（）【】]+?)\s*[\)\]\}）】]\s*$")
_ISO_DATE_RE = re.compile(r"^\d{4}[-/]\d{1,2}[-/]\d{1,2}(?:[T\s]\d{1,2}:\d{2}(?::\d{2})?)?$")


def _lookup_unit(u_str: str) -> Optional[Tuple[str, str, Decimal]]:
    raw = u_str.strip().replace(" ", "")
    return CASE_SENSITIVE_UNIT_MAP[raw] if raw in CASE_SENSITIVE_UNIT_MAP else UNIT_CONVERSION_MAP.get(raw.lower())


def decode_bytes_audited(raw_bytes: bytes, preferred_encoding: Optional[str] = None) -> Tuple[str, Dict[str, Any]]:
    audit: Dict[str, Any] = {"encoding": "utf-8", "had_bom": False, "post_decode_nul_chars": 0, "post_decode_replacement_chars": 0, "audit_passed": True}
    if not raw_bytes:
        return "", audit

    def _fin(txt: str, enc: str, bom: bool) -> Tuple[str, Dict[str, Any]]:
        if txt.startswith("\ufeff"):
            txt, bom = txt.lstrip("\ufeff"), True
        nuls, repls = txt.count("\x00"), txt.count("\ufffd")
        audit.update({"encoding": enc, "had_bom": bom, "post_decode_nul_chars": nuls, "post_decode_replacement_chars": repls, "audit_passed": (nuls == 0 and repls == 0)})
        return txt, audit

    if preferred_encoding:
        try:
            return _fin(raw_bytes.decode(preferred_encoding), preferred_encoding, False)
        except Exception:
            pass
    for sig, dec, lbl, trim in ((b"\xef\xbb\xbf", "utf-8", "utf-8-sig", 3), (b"\xff\xfe\x00\x00", "utf-32", "utf-32-le", 0), (b"\x00\x00\xfe\xff", "utf-32", "utf-32-be", 0), (b"\xff\xfe", "utf-16-le", "utf-16-le", 2), (b"\xfe\xff", "utf-16-be", "utf-16-be", 2)):
        if raw_bytes.startswith(sig):
            return _fin(raw_bytes[trim:].decode(dec), lbl, True)

    if len(raw_bytes) >= 4 and len(raw_bytes) % 2 == 0:
        smp = raw_bytes[:4096]
        half = max(1, len(smp) // 2)
        ev_n, od_n = sum(1 for i in range(0, len(smp), 2) if smp[i] == 0) / half, sum(1 for i in range(1, len(smp), 2) if smp[i] == 0) / half
        for cond, enc16 in ((od_n > 0.15 and ev_n < 0.05, "utf-16-le"), (ev_n > 0.15 and od_n < 0.05, "utf-16-be")):
            if cond:
                try:
                    return _fin(raw_bytes.decode(enc16), enc16, False)
                except Exception:
                    pass
    try:
        txt = raw_bytes.decode("utf-8")
        if "\x00" not in txt:
            return _fin(txt, "utf-8", False)
    except UnicodeDecodeError:
        pass

    best_enc, best_txt, best_sc = None, None, -1e12
    for enc in ["gb18030", "shift_jis", "big5", "cp1252"] + (["utf-16-le", "utf-16-be"] if len(raw_bytes) % 2 == 0 else []):
        try:
            cand = raw_bytes.decode(enc)
        except Exception:
            continue
        if "\x00" in cand or "\ufffd" in cand or not cand:
            continue
        sub = cand[:8000]
        n = len(sub)
        if sum(1 for ch in sub if ord(ch) < 32 and ch not in ("\n", "\r", "\t")) / n > 0.02:
            continue
        cjk = sum(1 for ch in sub if 0x4E00 <= ord(ch) <= 0x9FFF)
        kana = sum(1 for ch in sub if 0x3040 <= ord(ch) <= 0x30FF)
        asc = sum(1 for ch in sub if 32 <= ord(ch) <= 126 or ch in ("\n", "\r", "\t"))
        sc = (asc + 1.5 * cjk + 2.2 * kana + 0.5 * sum(1 for ch in sub if ch in (",", "\t", ";", "|", "\n"))) / n
        if enc in ("utf-16-le", "utf-16-be") and (("\n" not in sub and "\r" not in sub) or (cjk + asc) / n < 0.85):
            sc -= 2.0
        sc += (0.15 if enc == "gb18030" and cjk > 0 else 0.0) + (0.35 if enc == "shift_jis" and kana > 0 else 0.0)
        if sc > best_sc:
            best_sc, best_enc, best_txt = sc, enc, cand
    return _fin(best_txt, best_enc, False) if (best_txt is not None and best_enc is not None) else _fin(raw_bytes.decode("utf-8", errors="replace"), "utf-8-replace-fallback", False)


def _row_w(line: str, delim: str) -> int:
    try:
        return len(next(csv.reader([line], delimiter=delim)))
    except Exception:
        return 1


def _strip_preamble_and_footer(raw_lines: List[str], preferred_delim: Optional[str] = None) -> Tuple[List[str], str, int, int]:
    ne = [ln for ln in raw_lines if ln.strip()]
    pre = 0
    while pre < len(ne) and ne[pre].lstrip().startswith(("#", "//")):
        pre += 1
    lines = ne[pre:]
    if not lines:
        return [], preferred_delim or ",", pre, 0

    delim = preferred_delim or ","
    if not preferred_delim:
        best_sc = -1.0
        for d in (",", "\t", ";", "|"):
            cnts = [_row_w(ln, d) for ln in lines[:25]]
            mul = [c for c in cnts if c >= 2]
            if mul:
                mc = Counter(mul).most_common(1)[0][0]
                sc = sum(1 for c in cnts if c == mc) * 2.0 + min(mc, 30) * 0.15 + (0.2 if d in (",", "\t") else 0.0)
                if sc > best_sc:
                    best_sc, delim = sc, d

    mw = [w for w in (_row_w(ln, delim) for ln in lines[:15]) if w >= 2]
    if len(lines) >= 2 and mw:
        tw = Counter(mw).most_common(1)[0][0]
        while len(lines) >= 2 and _row_w(lines[0], delim) < tw and _row_w(lines[0], delim) <= 1:
            lines.pop(0)
            pre += 1

    foot, hw = 0, (_row_w(lines[0], delim) if lines else 1)
    while len(lines) >= 3:
        try:
            cells = next(csv.reader([lines[-1]], delimiter=delim))
        except Exception:
            cells = [lines[-1]]
        nb = [c.strip() for c in cells if c.strip()]
        c0 = nb[0] if nb else ""
        if (len(nb) <= 1 and hw >= 2 and (_FOOTER_PREFIX_RE.match(c0) or c0.startswith("#"))) or (len(nb) == 1 and hw >= 3 and len(cells) == 1):
            lines.pop()
            foot += 1
        else:
            break
    return lines, delim, pre, foot


def parse_header_unit(col_name: str) -> Optional[str]:
    m = _HEADER_UNIT_BRACKET_RE.search(col_name)
    if m:
        cand = m.group(1).strip()
        lc = cand.lower()
        if cand and len(cand) <= 36 and not re.match(r"^(?:component|feature|var|col)\s*\d+$", lc):
            uci = {"kg in a m^3 mixture": "kg/m^3", "kg in a m3 mixture": "kg/m^3", "kg/m3": "kg/m^3", "kg/m2": "kg/m^2", "kg/m^2": "kg/m^2", "mm3": "mm^3", "cm3": "cm^3", "fold change": "fold", "mpa, megapascals": "MPa", "megapascals": "MPa", "day": "days", "day (1~365)": "days", "1~365": "days"}
            return uci[lc] if lc in uci else ("kg/m^3" if ("kg" in lc and ("m^3" in lc or "m3" in lc)) else ("MPa" if lc.startswith("mpa") else cand))
    m2 = _HEADER_UNIT_SUFFIX_RE.search(col_name)
    return _HEADER_SUFFIX_MAP.get(m2.group(1).lower(), m2.group(1)) if m2 else None


def load_data_dictionary(dict_path: Optional[str | Path]) -> Dict[str, Dict[str, Any]]:
    if not dict_path or not Path(dict_path).exists():
        return {}
    path, suf, out = Path(dict_path), Path(dict_path).suffix.lower(), {}
    if suf == ".json":
        obj = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(obj, dict):
            fields = obj.get("fields") or obj.get("columns") or obj.get("variables") or obj
            if isinstance(fields, list):
                for it in fields:
                    nm = str(it.get("name") or it.get("column") or it.get("field") or "").strip() if isinstance(it, dict) else ""
                    if nm:
                        out[nm] = {**it, "source": path.name}
            elif isinstance(fields, dict):
                out = {str(k): ({**v, "source": path.name} if isinstance(v, dict) else {"description": str(v), "source": path.name}) for k, v in fields.items()}
    elif suf in (".csv", ".tsv"):
        with path.open("r", encoding="utf-8-sig", newline="") as f:
            for row in csv.DictReader(f, delimiter="\t" if suf == ".tsv" else ","):
                low = {k.strip().lower(): (v.strip() if isinstance(v, str) else v) for k, v in row.items() if k}
                nm = low.get("name") or low.get("column") or low.get("field") or low.get("variable") or ""
                if nm:
                    out[nm] = {"source": path.name, **{dk: low[sk] for sk, dk in (("unit", "unit"), ("units", "unit"), ("type", "type"), ("dtype", "type"), ("role", "role"), ("scale", "scale"), ("description", "description"), ("meaning", "description"), ("min", "min"), ("valid_min", "min"), ("max", "max"), ("valid_max", "max"), ("missing_codes", "missing_codes")) if low.get(sk) not in (None, "")}}
    return out


def _pick_xlsx_sheet(names: Sequence[str], score_fn: Any, sheet_name: Optional[str]) -> str:
    if sheet_name:
        return sheet_name
    cands = [nm for nm in names if len(names) == 1 or not any(tok in nm.lower() for tok in ("readme", "note", "overview", "meta", "dict", "info"))] or list(names)
    return max(cands, key=score_fn)


def _read_xlsx_stdlib(path: Path, sheet_name: Optional[str]) -> Tuple[List[str], str, List[List[Any]]]:
    import zipfile
    import xml.etree.ElementTree as ET
    ns = {"m": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}
    rid_k = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id"
    with zipfile.ZipFile(path) as zf:
        rels = {e.attrib["Id"]: e.attrib["Target"].lstrip("/") for e in ET.fromstring(zf.read("xl/_rels/workbook.xml.rels"))}
        sheets = [(e.attrib["name"], rels.get(e.attrib.get(rid_k, ""), "")) for e in ET.fromstring(zf.read("xl/workbook.xml")).findall(".//m:sheets/m:sheet", ns)]
        names = [s[0] for s in sheets]
        if sheet_name and sheet_name not in names:
            raise KeyError(f"Sheet '{sheet_name}' not in {names}.")
        sst = ["".join(t.text or "" for t in si.iter() if t.tag.endswith("}t")) for si in ET.fromstring(zf.read("xl/sharedStrings.xml")).findall(".//m:si", ns)] if "xl/sharedStrings.xml" in zf.namelist() else []
        parsed: Dict[str, List[List[Any]]] = {}
        for nm, tg in sheets:
            if not tg:
                continue
            rows_g: List[List[Any]] = []
            for row_e in ET.fromstring(zf.read(tg if tg.startswith("xl/") else f"xl/{tg}")).findall(".//m:sheetData/m:row", ns):
                cur_r: List[Any] = []
                for c_e in row_e.findall("m:c", ns):
                    col_s = "".join(ch for ch in c_e.attrib.get("r", "") if ch.isalpha())
                    cidx = sum((ord(ch.upper()) - 64) * (26 ** p) for p, ch in enumerate(reversed(col_s))) - 1 if col_s else len(cur_r)
                    cur_r.extend([None] * max(0, cidx - len(cur_r)))
                    ct, ve = c_e.attrib.get("t"), c_e.find("m:v", ns)
                    cur_r.append(sst[int(ve.text)] if (ct == "s" and ve is not None and ve.text) else ("".join(t.text or "" for t in c_e.iter() if t.tag.endswith("}t")) if ct == "inlineStr" else (ve.text if ve is not None else None)))
                if any(v is not None and str(v).strip() != "" for v in cur_r):
                    rows_g.append(cur_r)
            parsed[nm] = rows_g
        chosen = _pick_xlsx_sheet(names, lambda nm: len(parsed.get(nm, [])) * max((len(r) for r in parsed.get(nm, [])[:20]), default=0), sheet_name)
        return names, chosen, parsed.get(chosen, [])


def load_tabular_source(source_path: str | Path, sql_table: Optional[str] = None, sql_query: Optional[str] = None, delimiter: Optional[str] = None, encoding: Optional[str] = None, sheet_name: Optional[str] = None) -> Tuple[List[str], List[Dict[str, Any]], Dict[str, Any]]:
    path = Path(source_path)
    meta: Dict[str, Any] = {"source_path": str(path), "source_name": path.name, "format": None, "encoding": None, "encoding_audit": None, "delimiter": None, "preamble_lines_stripped": 0, "footer_lines_stripped": 0, "sha256": None, "size_bytes": None, "raw_row_count": 0, "sqlite_audit": None, "query_audit": None, "sqlite_units": {}, "status": "ok", "error": None}
    fail = lambda msg: ([], [], (meta.update({"status": "failed", "error": msg}) or meta))
    if not path.exists():
        return fail(f"File not found: {path}")
    meta["size_bytes"], meta["sha256"], suf = path.stat().st_size, sha256_file(path), path.suffix.lower()

    if suf in (".db", ".sqlite", ".sqlite3"):
        meta["format"] = "sqlite"
        sq = inspect_sqlite(path)
        meta["sqlite_audit"], meta["sqlite_units"] = sq, extract_units_from_metadata_tables(sq)
        if sq["status"] != "ok":
            return fail(str(sq["error"]))
        if sql_query:
            sql = sql_query
        elif sql_table:
            sql = 'SELECT * FROM "' + sql_table.replace('"', '""') + '"'
        else:
            dtbls = [t for t in sq["tables"] if t["name"] not in sq["metadata_tables_preview"]] or sq["tables"]
            if not dtbls:
                return fail("No tables in SQLite DB.")
            sql = 'SELECT * FROM "' + max(dtbls, key=lambda t: t["row_count"])["name"].replace('"', '""') + '"'
        rows, qa = execute_audited_query(path, sql)
        meta["query_audit"] = qa
        if qa["status"] == "failed":
            return fail(str(qa["error"]))
        meta["raw_row_count"] = len(rows)
        return qa["columns"], rows, meta

    if suf == ".json":
        meta["format"] = "json"
        ro = json.loads(path.read_text(encoding="utf-8-sig"))
        wk, rows = None, ([dict(r) for r in ro if isinstance(r, dict)] if isinstance(ro, list) else None)
        if rows is None and isinstance(ro, dict):
            for k in ("data", "rows", "records", "items", "results", "dataset", "entries", "table", "observations", "samples"):
                if isinstance(ro.get(k), list) and (not ro[k] or isinstance(ro[k][0], dict)):
                    rows, wk = [dict(r) for r in ro[k] if isinstance(r, dict)], k
                    break
            if rows is None:
                ld = [k for k, v in ro.items() if isinstance(v, list) and v and all(isinstance(it, dict) for it in v[:5])]
                if len(ld) == 1:
                    wk, rows = ld[0], [dict(r) for r in ro[ld[0]] if isinstance(r, dict)]
            if rows is None and ro and all(isinstance(v, list) for v in ro.values()) and len({len(v) for v in ro.values()}) == 1:
                cks = list(ro.keys())
                rows, wk = [{ck: ro[ck][i] for ck in cks} for i in range(len(ro[cks[0]]))], "<columnar_dict>"
        if rows is None:
            return fail("Unsupported JSON table layout.")
        meta["json_wrapper_key"], meta["raw_row_count"] = wk, len(rows)
        return list(dict.fromkeys(k for r in rows for k in r)), rows, meta

    if suf == ".xlsx":
        meta["format"] = "xlsx"
        try:
            try:
                import openpyxl  # type: ignore
                wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
                names = list(wb.sheetnames)
                if sheet_name and sheet_name not in names:
                    wb.close()
                    return fail(f"Sheet '{sheet_name}' not in {names}.")
                def _sc_ox(nm: str) -> int:
                    rc = cc = 0
                    for ri, rv in enumerate(wb[nm].iter_rows(values_only=True)):
                        ne = sum(1 for v in rv if v is not None and str(v).strip() != "")
                        if ne:
                            rc, cc = rc + 1, max(cc, ne)
                        if ri >= 200:
                            break
                    return rc * max(1, cc)
                chosen = _pick_xlsx_sheet(names, _sc_ox, sheet_name)
                grid = [list(r) for r in wb[chosen].iter_rows(values_only=True) if any(v is not None and str(v).strip() != "" for v in r)]
                wb.close()
            except ImportError:
                names, chosen, grid = _read_xlsx_stdlib(path, sheet_name)
            meta.update({"available_sheets": names, "selected_sheet": chosen})
            if len(grid) < 2:
                return fail(f"Sheet '{chosen}' has <2 non-empty rows.")
            while len(grid) >= 2 and sum(1 for v in grid[0] if v is not None and str(v).strip() != "") <= 1:
                grid.pop(0)
                meta["preamble_lines_stripped"] += 1
            hdr = [str(v).strip() if v is not None else f"col_{i}" for i, v in enumerate(grid[0])]
            rows = [{cn: (rv[j] if j < len(rv) else None) for j, cn in enumerate(hdr)} for rv in grid[1:]]
            meta["raw_row_count"] = len(rows)
            return hdr, rows, meta
        except Exception as exc:
            return fail(f"Failed reading Excel '{path.name}': {exc}")

    meta["format"] = "tsv" if suf == ".tsv" else "csv"
    try:
        text, enc_aud = decode_bytes_audited(path.read_bytes(), preferred_encoding=encoding)
    except Exception as exc:
        return fail(f"Failed decoding '{path.name}': {exc}")
    meta.update({"encoding": enc_aud["encoding"], "encoding_audit": enc_aud})
    if not text.strip():
        return fail(f"Empty file: {path.name}")
    clines, d_delim, pre_n, foot_n = _strip_preamble_and_footer(text.splitlines(), preferred_delim=delimiter or ("\t" if suf == ".tsv" else None))
    meta.update({"delimiter": d_delim, "preamble_lines_stripped": pre_n, "footer_lines_stripped": foot_n})
    if not clines:
        return fail(f"No tabular rows in: {path.name}")
    reader = csv.DictReader(clines, delimiter=d_delim)
    cols = [c.strip() for c in (reader.fieldnames or []) if c is not None and c.strip() != ""]
    rows = [cr for raw_r in reader for cr in [{k.strip(): v for k, v in raw_r.items() if k is not None and k.strip() != ""}] if any(val not in (None, "") for val in cr.values())]
    meta["raw_row_count"] = len(rows)
    return cols, rows, meta


def _parse_numeric_cell(val: Any, missing_sentinels: Sequence[float]) -> Tuple[Optional[float], str, Optional[str]]:
    if val is None:
        return None, "missing", None
    if isinstance(val, bool):
        return None, "unparseable", None
    if isinstance(val, (int, float)):
        fv = float(val)
        return (None, "missing", None) if not math.isfinite(fv) else ((None, "sentinel_missing", None) if fv in missing_sentinels else (fv, "ok", None))
    s = str(val).strip()
    if s.lower() in MISSING_TOKENS:
        return None, "missing", None
    try:
        fv = float(s.replace(",", ""))
        return (None, "missing", None) if not math.isfinite(fv) else ((None, "sentinel_missing", None) if fv in missing_sentinels else (fv, "ok", None))
    except ValueError:
        pass
    if _CENSORED_LABEL_RE.match(s):
        return None, "censored", None
    mc = _CENSORED_BOUND_RE.match(s)
    if mc:
        return None, "censored", mc.group(3)
    m = _INLINE_NUM_UNIT_RE.match(s)
    if m:
        try:
            fv = float(m.group(1).replace(",", ""))
            if math.isfinite(fv):
                return fv, "inline_unit", m.group(2)
        except ValueError:
            pass
    return None, "unparseable", None


def infer_column_roles(columns: Sequence[str], rows: Sequence[Dict[str, Any]], data_dict: Dict[str, Dict[str, Any]], missing_sentinels: Sequence[float]) -> Dict[str, Dict[str, Any]]:
    profiles: Dict[str, Dict[str, Any]] = {}
    n_rows = len(rows)
    for col in columns:
        dm = data_dict.get(col, {})
        dtype, drole = str(dm.get("type", "")).lower().strip(), str(dm.get("role", "")).lower().strip()
        n_miss = n_cens = n_num = n_iu = n_date = n_txt = 0
        iu_cnt: Counter[str] = Counter()
        nm_strs: List[str] = []
        for r in rows:
            v = r.get(col)
            _, st, u = _parse_numeric_cell(v, missing_sentinels)
            if st in ("missing", "sentinel_missing"):
                n_miss += 1
            elif st == "censored":
                n_cens += 1
            elif st in ("ok", "inline_unit"):
                if st == "ok":
                    n_num += 1
                else:
                    n_iu += 1
                    if u:
                        iu_cnt[u] += 1
                nm_strs.append(str(v).strip())
            else:
                sv = str(v).strip()
                n_date, n_txt = (n_date + 1, n_txt) if _ISO_DATE_RE.match(sv) else (n_date, n_txt + 1)
                nm_strs.append(sv)

        n_nm, uniq, lc = n_rows - n_miss - n_cens, len(set(nm_strs)), col.lower()
        id_nm = lc in ("id", "row_id", "record_id", "sample_id", "subject_id", "patient_id", "index", "batch_seq", "seq_id") or lc.endswith(("_id", "_seq"))
        if drole in ("id", "identifier", "key", "pk", "primary_key") or dtype in ("id", "identifier", "key"):
            itype = "id"
        elif drole in ("group", "grouping", "arm", "treatment", "strata", "factor", "categorical") or dtype in ("categorical", "category", "factor", "group", "nominal", "ordinal", "string", "text"):
            itype = "categorical"
        elif dtype in ("date", "datetime", "timestamp"):
            itype = "date"
        elif dtype in ("numeric", "float", "int", "integer", "continuous", "real"):
            itype = "numeric"
        elif n_nm == 0:
            itype = "numeric" if n_cens > 0 else "empty"
        elif n_date >= 0.8 * n_nm:
            itype = "date"
        elif (n_num + n_iu) >= 0.7 * n_nm:
            itype = "id" if (id_nm and uniq >= 0.9 * n_nm and n_iu == 0) else "numeric"
        else:
            itype = "id" if (id_nm and uniq >= 0.85 * max(1, n_nm)) else "categorical"

        u_val, u_src = None, "unspecified_requires_human_confirmation"
        if dm.get("unit") not in (None, ""):
            u_val, u_src = str(dm["unit"]).strip(), f"data_dictionary ({dm.get('source', 'dict')})"
        else:
            hu = parse_header_unit(col)
            if hu:
                u_val, u_src = hu, "column_header"
            elif iu_cnt:
                u_val, u_src = (next(iter(iu_cnt)), "inline_cell_values") if len(iu_cnt) == 1 else (f"MIXED({', '.join(sorted(iu_cnt))})", "inline_mixed_units")
            elif itype in ("categorical", "id", "date"):
                u_val, u_src = "N/A (non-quantitative)", "not_applicable"

        profiles[col] = {
            "inferred_type": itype, "declared_type": dtype or None, "declared_role": drole or None, "unit": u_val, "unit_source": u_src,
            "description": dm.get("description"), "valid_min": float(dm["min"]) if dm.get("min") not in (None, "") else None,
            "valid_max": float(dm["max"]) if dm.get("max") not in (None, "") else None, "n_rows": n_rows, "n_non_missing": n_nm,
            "n_missing_tokens": n_miss, "n_censored_tokens": n_cens, "n_numeric_parsed": n_num, "n_inline_unit_cells": n_iu,
            "inline_units_found": dict(iu_cnt), "n_date_cells": n_date, "n_text_cells": n_txt, "n_unique_non_missing": uniq,
        }
    return profiles


def detect_outliers_dual(values_with_idx: Sequence[Tuple[int, float]]) -> Dict[str, Any]:
    if len(values_with_idx) < 4:
        return {"n_checked": len(values_with_idx), "iqr_mild_indices": [], "iqr_extreme_indices": [], "mad_outlier_indices": [], "union_outlier_indices": [], "fences": {}}
    vals = [v for _, v in values_with_idx]
    svals = sorted(vals)
    q1, med, q3 = quantile(svals, 0.25), quantile(svals, 0.5), quantile(svals, 0.75)
    iqr, mad = q3 - q1, mad_raw(vals)
    mlo, mhi, elo, ehi = q1 - 1.5 * iqr, q3 + 1.5 * iqr, q1 - 3.0 * iqr, q3 + 3.0 * iqr
    iqr_m, iqr_e, mad_o, u_idx = [], [], [], set()
    for idx, v in values_with_idx:
        if iqr > 0.0 and (v < mlo or v > mhi):
            iqr_m.append({"row_index": idx, "value": v})
            u_idx.add(idx)
            if v < elo or v > ehi:
                iqr_e.append({"row_index": idx, "value": v})
        if mad > 0.0 and abs(0.67448975 * (v - med) / mad) > 3.5:
            mad_o.append({"row_index": idx, "value": v, "modified_z": round(abs(0.67448975 * (v - med) / mad), 4)})
            u_idx.add(idx)
    return {
        "n_checked": len(values_with_idx), "q1": q1, "median": med, "q3": q3, "iqr": iqr, "mad": mad,
        "fences": {"iqr_1_5_low": mlo, "iqr_1_5_high": mhi, "iqr_3_0_low": elo, "iqr_3_0_high": ehi, "modified_z_threshold": 3.5},
        "iqr_mild_count": len(iqr_m), "iqr_extreme_count": len(iqr_e), "mad_outlier_count": len(mad_o),
        "iqr_mild_records": iqr_m[:50], "iqr_extreme_records": iqr_e[:50], "mad_outlier_records": mad_o[:50],
        "iqr_mild_indices": [r["row_index"] for r in iqr_m], "iqr_extreme_indices": [r["row_index"] for r in iqr_e],
        "mad_outlier_indices": [r["row_index"] for r in mad_o], "union_outlier_indices": sorted(u_idx),
    }


def _group_duplicates(rows: Sequence[Dict[str, Any]], cols: Sequence[str]) -> Tuple[set[int], List[List[int]], List[Dict[str, int]]]:
    seen: Dict[Tuple[Any, ...], int] = {}
    grps: Dict[Tuple[Any, ...], List[int]] = defaultdict(list)
    dup_idxs, pairs = set(), []
    for r in rows:
        sig, idx = tuple(r.get(c) for c in cols), int(r["_raw_row_index"])
        grps[sig].append(idx + 1)
        if sig in seen:
            dup_idxs.add(idx)
            pairs.append({"duplicate_row_index": idx, "first_seen_row_index": seen[sig]})
        else:
            seen[sig] = idx
    return dup_idxs, [g for g in grps.values() if len(g) > 1], pairs


def clean_and_audit_dataset(
    columns: Sequence[str], raw_rows: Sequence[Dict[str, Any]], source_meta: Dict[str, Any],
    data_dict: Optional[Dict[str, Dict[str, Any]]] = None, id_column: Optional[str] = None,
    group_column: Optional[str] = None, numeric_columns: Optional[Sequence[str]] = None,
    missing_sentinels: Optional[Sequence[float]] = None, dedup_policy: str = "auto",
    normalize_mixed_units: bool = True, normalize_category_case: bool = False, drop_domain_impossible: bool = False,
) -> Dict[str, Any]:
    merged_dict: Dict[str, Dict[str, Any]] = {k: dict(v) for k, v in source_meta.get("sqlite_units", {}).items()}
    for k, v in (data_dict or {}).items():
        merged_dict[k] = {**merged_dict.get(k, {}), **v}

    sentinels = [float(x) for x in (missing_sentinels or [])]
    col_sents: Dict[str, List[float]] = defaultdict(lambda: list(sentinels))
    for col, dm in merged_dict.items():
        mc = dm.get("missing_codes")
        for tok in (mc if isinstance(mc, (list, tuple)) else (re.split(r"[;,\s]+", mc.strip()) if isinstance(mc, str) and mc.strip() else [])):
            if is_finite(tok):
                col_sents[col].append(float(tok))

    profiles = infer_column_roles(columns, raw_rows, merged_dict, sentinels)
    for c in (numeric_columns or []):
        if c in profiles:
            profiles[c]["inferred_type"] = "numeric"
    if group_column and group_column in profiles:
        profiles[group_column]["inferred_type"] = "categorical"
    if id_column and id_column in profiles:
        profiles[id_column]["inferred_type"] = "id"
    else:
        id_cands = [c for c, p in profiles.items() if p["inferred_type"] == "id"]
        if len(id_cands) == 1:
            id_column = id_cands[0]

    changes, hcs, warnings, parsed_rows = [], [], [], []
    missing_summary, unit_convs, cat_hygiene = {}, {}, {}
    cens_recs, sent_recs, mtok_recs, unp_recs, dom_recs = [], [], [], [], []
    ctx_col = id_column or next((c for c in columns if profiles[c]["inferred_type"] == "categorical"), None)

    def _chg(ri: int, col: str, rule: str, before: Any, after: Any, detail: Optional[str] = None) -> None:
        changes.append({"row_index": ri, "column": col, "rule": rule, "before": before, "after": after, **({"detail": detail} if detail else {})})

    def _rec(ri: int, raw: Dict[str, Any], col: str, rval: Any, reason: str, **extra: Any) -> Dict[str, Any]:
        return {"row_index": ri, "raw_row_number": ri + 1, "context_label": (str(raw.get(ctx_col)).strip() if (ctx_col and raw.get(ctx_col) is not None) else None), "column": col, "raw_value": rval, **extra, "reason": reason}

    col_uplan: Dict[str, Optional[Dict[str, Any]]] = {}
    for col in columns:
        prof = profiles[col]
        if prof["inferred_type"] != "numeric":
            continue
        iu = prof["inline_units_found"]
        if iu and normalize_mixed_units:
            grps = {u: _lookup_unit(u) for u in iu}
            if any(v is None for v in grps.values()) or len({v[0] for v in grps.values() if v}) > 1:
                col_uplan[col] = None
                hcs.append({"category": "database_fields_units", "column": col, "issue": f"Incompatible units: {dict(iu)}.", "action": "Unmapped -> NA."})
            else:
                dim_n, tgt_u, _ = next(v for v in grps.values() if v)
                du = merged_dict.get(col, {}).get("unit")
                di = _lookup_unit(str(du)) if du else None
                tgt_u, tfac = (str(du), di[2]) if (di and di[0] == dim_n) else (tgt_u, Decimal("1"))
                uf_dec = {u: (v[2] / tfac) for u, v in grps.items() if v}
                col_uplan[col] = {"target_unit": tgt_u, "_uf_dec": uf_dec}
                prof["unit"], prof["unit_source"] = tgt_u, f"normalized_from_inline_units ({', '.join(sorted(iu))} -> {tgt_u})"
                unit_convs[col] = {"dimension": dim_n, "target_unit": tgt_u, "unit_factors": {u: str(f) for u, f in uf_dec.items()}}
        if prof["unit_source"] == "unspecified_requires_human_confirmation":
            hcs.append({"category": "database_fields_units", "column": col, "issue": f"No unit for '{col}'.", "action": "Confirm unit."})

    cat_variants: Dict[str, Dict[str, Counter[str]]] = defaultdict(lambda: defaultdict(Counter))
    for ri, raw in enumerate(raw_rows):
        nr: Dict[str, Any] = {"_raw_row_index": ri}
        for col in columns:
            prof, rval = profiles[col], raw.get(col)
            if prof["inferred_type"] == "numeric":
                num, st, iu = _parse_numeric_cell(rval, col_sents[col])
                if st == "ok":
                    nr[col] = num
                elif st == "sentinel_missing":
                    nr[col] = None
                    sent_recs.append(_rec(ri, raw, col, rval, "Sentinel -> NA."))
                    _chg(ri, col, "declared_missing_sentinel", rval, None)
                elif st == "missing":
                    nr[col] = None
                    if rval is not None and str(rval).strip() != "":
                        mtok_recs.append(_rec(ri, raw, col, str(rval).strip(), "Missing -> NA."))
                elif st == "censored":
                    nr[col], sr = None, str(rval).strip()
                    mc = _CENSORED_BOUND_RE.match(sr)
                    cens_recs.append(_rec(ri, raw, col, sr, "Censored -> NA.", operator=mc.group(1) if mc else "<LOD", bound_raw=float(mc.group(2).replace(",", "")) if mc else None, unit_raw=mc.group(3) if mc else None))
                    _chg(ri, col, "censored_measurement_preserved_as_na", rval, None)
                elif st == "inline_unit" and num is not None and iu is not None:
                    pl = col_uplan.get(col)
                    if pl and iu in pl["_uf_dec"]:
                        fdec = pl["_uf_dec"][iu]
                        mi = _INLINE_NUM_UNIT_RE.match(str(rval).strip())
                        ns = mi.group(1).replace(",", "") if mi else str(num)
                        try:
                            conv = float(Decimal(ns) * fdec)
                        except (InvalidOperation, ValueError):
                            conv = num * float(fdec)
                        nr[col] = conv
                        _chg(ri, col, "si_unit_normalization_decimal", rval, conv, f"{ns} {iu} -> {conv} {pl['target_unit']}")
                    elif len(prof["inline_units_found"]) == 1:
                        nr[col] = num
                        _chg(ri, col, "strip_uniform_inline_unit", rval, num)
                    else:
                        nr[col] = None
                        unp_recs.append(_rec(ri, raw, col, rval, f"Ambiguous unit '{iu}'."))
                else:
                    nr[col] = None
                    unp_recs.append(_rec(ri, raw, col, rval, "Non-numeric -> NA."))
                    _chg(ri, col, "non_numeric_to_na", rval, None)

                va = nr[col]
                if va is not None and ((prof["valid_min"] is not None and va < prof["valid_min"]) or (prof["valid_max"] is not None and va > prof["valid_max"])):
                    dom_recs.append({"row_index": ri, "column": col, "value": va, "valid_range": [prof["valid_min"], prof["valid_max"]]})
                    if drop_domain_impossible:
                        nr[col] = None
                        _chg(ri, col, "domain_impossible_to_na", va, None)
            else:
                if rval is None or str(rval).strip().lower() in MISSING_TOKENS:
                    nr[col] = None
                else:
                    sr, ss = str(rval), str(rval).strip()
                    if sr != ss:
                        _chg(ri, col, "trim_whitespace", sr, ss)
                    cat_variants[col][ss.lower()][ss] += 1
                    nr[col] = ss
        parsed_rows.append(nr)

    for col, fmap in cat_variants.items():
        if profiles[col]["inferred_type"] == "categorical":
            colls = {k: dict(v) for k, v in fmap.items() if len(v) > 1}
            if colls:
                cat_hygiene[col] = {"case_variants": colls, "normalized": normalize_category_case}
                if normalize_category_case:
                    cmap = {k: max(v.items(), key=lambda kv: kv[1])[0] for k, v in fmap.items()}
                    for r in parsed_rows:
                        v = r.get(col)
                        if isinstance(v, str) and v != cmap.get(v.lower(), v):
                            _chg(r["_raw_row_index"], col, "category_case_normalization", v, cmap[v.lower()])
                            r[col] = cmap[v.lower()]
                else:
                    hcs.append({"category": "categorical_coding", "column": col, "issue": f"Case variants: {colls}.", "action": "--normalize-category-case."})

    sus_sents, out_audit, zv_cols, n_tot = {}, {}, {}, len(parsed_rows)
    for col in columns:
        midxs = [r["_raw_row_index"] for r in parsed_rows if r.get(col) is None]
        nm = len(midxs)
        pct = (100.0 * nm / n_tot) if n_tot > 0 else 0.0
        sev = "all_missing_unusable" if (nm == n_tot and n_tot > 0) else ("severe_gt_50pct" if pct > 50.0 else ("high_gt_20pct" if pct > 20.0 else ("moderate_gt_5pct" if pct > 5.0 else ("low_le_5pct" if nm > 0 else "none"))))
        missing_summary[col] = {"n_total": n_tot, "n_valid": n_tot - nm, "n_missing": nm, "missing_pct": round(pct, 4), "severity": sev, "inferential_blocked_high_missing": bool(pct > 50.0), "missing_row_indices_sample": midxs[:50]}
        if sev in ("high_gt_20pct", "severe_gt_50pct", "all_missing_unusable"):
            warnings.append(f"'{col}' missing {nm}/{n_tot} ({pct:.1f}%) [{sev}].")

        if profiles[col]["inferred_type"] == "numeric":
            npairs = [(r["_raw_row_index"], float(r[col])) for r in parsed_rows if r.get(col) is not None and is_finite(r[col])]
            is_zv = len(npairs) >= 2 and len({v for _, v in npairs}) == 1
            if is_zv:
                zv_cols[col] = {"n_valid": len(npairs), "constant_value": npairs[0][1], "missing_pct": round(pct, 4)}
            vals_only = [v for _, v in npairs]
            non_s = sorted(v for v in vals_only if v not in COMMON_NUMERIC_SENTINELS)
            if len(npairs) >= 8 and len(non_s) >= 5:
                span, med, cnts = max(quantile(non_s, 0.75) - quantile(non_s, 0.25), 1e-9), quantile(non_s, 0.5), Counter(vals_only)
                sf = [{"value": cnd, "count": cnts[cnd], "row_indices_sample": [i for i, v in npairs if v == cnd][:20]} for cnd in sorted(COMMON_NUMERIC_SENTINELS) if cnd in cnts and abs(cnd - med) > 10.0 * span]
                if sf:
                    sus_sents[col] = sf
                    hcs.append({"category": "missing_values_sentinels", "column": col, "issue": f"Sentinels in '{col}': {sf}", "action": "--missing-sentinels."})
            out_audit[col] = detect_outliers_dual(npairs)
            if pct > 50.0:
                hcs.append({"category": "high_missingness_guard", "column": col, "issue": f"'{col}' missing {pct:.1f}% (>50%).", "action": "Blocked."})
            elif is_zv:
                hcs.append({"category": "zero_variance_guard", "column": col, "issue": f"'{col}' zero variance ({npairs[0][1]}).", "action": "Descriptive only."})

    if dom_recs and not drop_domain_impossible:
        hcs.append({"category": "outliers_domain_range", "issue": f"{len(dom_recs)} out-of-range.", "action": "--drop-domain-impossible."})

    ex_idxs, ex_grps_1b, ex_pairs = _group_duplicates(parsed_rows, columns)
    id_ident, id_conf, id_ident_idxs = [], [], set()
    if id_column and id_column in columns:
        by_id: Dict[Any, List[Dict[str, Any]]] = defaultdict(list)
        for r in parsed_rows:
            if r.get(id_column) is not None:
                by_id[r[id_column]].append(r)
        for k in sorted(by_id, key=str):
            grp = sorted(by_id[k], key=lambda rr: tuple(str(rr.get(c)) for c in columns))
            if len(grp) > 1:
                fsig = tuple(grp[0].get(c) for c in columns)
                for other in grp[1:]:
                    if tuple(other.get(c) for c in columns) == fsig:
                        id_ident.append({"id_value": k, "first_row_index": grp[0]["_raw_row_index"], "duplicate_row_index": other["_raw_row_index"]})
                        id_ident_idxs.add(other["_raw_row_index"])
                    else:
                        id_conf.append({"id_value": k, "first_row_index": grp[0]["_raw_row_index"], "conflicting_row_index": other["_raw_row_index"], "conflicting_fields": {c: [grp[0].get(c), other.get(c)] for c in columns if grp[0].get(c) != other.get(c)}})
    if id_conf:
        hcs.append({"category": "duplicate_records", "column": id_column, "issue": f"{len(id_conf)} conflicting duplicate IDs.", "action": "Retained conflicting rows for review."})

    feat_idxs, feat_grps_1b = set(), []
    if id_column and id_column in columns and not id_ident and not ex_idxs:
        fcols = [c for c in columns if c != id_column]
        if sum(1 for c in fcols if profiles.get(c, {}).get("inferred_type") == "numeric") >= 2:
            feat_idxs, feat_grps_1b, _ = _group_duplicates(parsed_rows, fcols)

    dropped_idxs: List[int] = []
    if dedup_policy == "drop_exact":
        dropped_idxs, d_reason = sorted(ex_idxs), "drop_exact."
    elif dedup_policy == "keep_all":
        d_reason = "keep_all."
    elif id_column and id_ident_idxs:
        dropped_idxs, d_reason = sorted(id_ident_idxs), f"Auto ({id_column}): dropped {len(id_ident_idxs)} identical."
    elif ex_idxs and not id_column:
        d_reason = f"Auto (no ID): kept {len(ex_idxs)} exact duplicates."
        hcs.append({"category": "duplicate_records", "issue": f"{len(ex_idxs)} exact duplicates (no ID).", "action": "Check dedup sensitivity."})
    elif feat_idxs and id_column:
        d_reason = f"Auto ({id_column}): kept {len(feat_idxs)} feature-identical."
        hcs.append({"category": "duplicate_records", "column": id_column, "issue": f"{len(feat_idxs)} feature-identical.", "action": "Check dedup sensitivity."})
    else:
        d_reason = "No identical duplicates."

    d_set = set(dropped_idxs)
    for idx in dropped_idxs:
        _chg(idx, "*", "drop_exact_duplicate", "duplicate_row", "dropped")

    cleaned_rows = [r for r in parsed_rows if r["_raw_row_index"] not in d_set]
    dedup_rows = [r for r in parsed_rows if r["_raw_row_index"] not in (ex_idxs or feat_idxs)]
    return {
        "columns": list(columns), "profiles": profiles, "cleaned_rows": cleaned_rows, "deduplicated_rows": dedup_rows,
        "raw_parsed_rows": parsed_rows, "dropped_rows": [r for r in parsed_rows if r["_raw_row_index"] in d_set],
        "cleaning_rules": {"missing_tokens": sorted(MISSING_TOKENS), "declared_missing_sentinels": sentinels, "dedup_policy": dedup_policy, "normalize_mixed_units": normalize_mixed_units, "normalize_category_case": normalize_category_case, "drop_domain_impossible": drop_domain_impossible, "outlier_policy": "flag_dual_iqr_mad_retain_primary_and_run_sensitivity", "zero_imputation_forbidden": True},
        "missing_summary": missing_summary,
        "blocked_high_missing_columns": [c for c, ms in missing_summary.items() if ms.get("inferential_blocked_high_missing") and profiles.get(c, {}).get("inferred_type") == "numeric"],
        "zero_variance_columns": zv_cols,
        "censored_records": cens_recs[:200], "censored_total": len(cens_recs),
        "sentinel_records": sent_recs[:200], "sentinel_total": len(sent_recs),
        "missing_token_records": mtok_recs[:200], "missing_token_total": len(mtok_recs),
        "suspected_sentinels": sus_sents, "unparseable_records": unp_recs[:100], "unparseable_total": len(unp_recs),
        "domain_impossible_records": dom_recs[:100], "domain_impossible_total": len(dom_recs),
        "unit_conversions": unit_convs, "category_hygiene": cat_hygiene,
        "duplicate_audit": {
            "id_column": id_column, "policy": dedup_policy, "policy_explanation": d_reason, "raw_row_count": len(parsed_rows),
            "exact_duplicate_group_count": len(ex_grps_1b), "exact_duplicate_groups_1based": ex_grps_1b[:30], "exact_duplicate_row_count": len(ex_idxs),
            "exact_duplicate_pairs_sample": ex_pairs[:50], "feature_duplicate_group_count": len(feat_grps_1b), "feature_duplicate_groups_1based": feat_grps_1b[:30],
            "feature_duplicate_row_count": len(feat_idxs), "id_identical_duplicate_count": len(id_ident), "id_conflicting_duplicate_count": len(id_conf),
            "id_conflicting_sample": id_conf[:20], "rows_dropped_in_primary": len(dropped_idxs), "cleaned_row_count": len(cleaned_rows), "deduplicated_row_count": len(dedup_rows),
        },
        "outlier_audit": out_audit, "change_records": changes[:500], "total_change_records": len(changes),
        "human_confirmations": hcs, "warnings": warnings, "source_meta": source_meta,
    }


def _write_csv_rows(out_path: str | Path, fieldnames: Sequence[str], rows_iter: Iterable[Dict[str, Any]], count: int) -> Dict[str, Any]:
    path = Path(out_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(fieldnames), lineterminator="\n")
        w.writeheader()
        for r in rows_iter:
            w.writerow(r)
    return {"path": str(path), "row_count": count, "columns": list(fieldnames), "sha256": sha256_file(path), "size_bytes": path.stat().st_size}


def write_raw_snapshot_csv(columns: Sequence[str], raw_rows: Sequence[Dict[str, Any]], out_path: str | Path) -> Dict[str, Any]:
    return _write_csv_rows(out_path, ["_raw_row_index"] + list(columns), ({"_raw_row_index": i, **{c: ("" if r.get(c) is None else r.get(c)) for c in columns}} for i, r in enumerate(raw_rows)), len(raw_rows))


def write_row_quality_audit_csv(cleaning: Dict[str, Any], out_path: str | Path) -> Dict[str, Any]:
    n_rows = len(cleaning.get("raw_parsed_rows") or [])
    rflags: Dict[int, List[str]] = defaultdict(list)
    for k_rec, pfx in (("censored_records", "censored"), ("unparseable_records", "unparseable")):
        for rec in cleaning.get(k_rec, []):
            rflags[int(rec["row_index"])].append(f"{pfx}:{rec['column']}")
    for rec in cleaning.get("change_records", []):
        rflags[int(rec["row_index"])].append(f"{rec['rule']}:{rec['column']}")
    for col, oa in cleaning.get("outlier_audit", {}).items():
        for idx in oa.get("union_outlier_indices", []):
            rflags[int(idx)].append(f"outlier:{col}")
    dset = {r["_raw_row_index"] for r in cleaning.get("dropped_rows", [])}
    return _write_csv_rows(out_path, ["_raw_row_index", "raw_row_number", "retained_in_primary", "flags"], ({"_raw_row_index": i, "raw_row_number": i + 1, "retained_in_primary": i not in dset, "flags": "; ".join(sorted(set(rflags.get(i, []))))} for i in range(n_rows)), n_rows)


def write_cleaned_csv(columns: Sequence[str], rows: Sequence[Dict[str, Any]], out_path: str | Path) -> Dict[str, Any]:
    return _write_csv_rows(out_path, columns, ({c: ("" if r.get(c) is None else r.get(c)) for c in columns} for r in rows), len(rows))
