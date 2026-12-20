"""Data intake, dictionary/unit resolution, and reversible cleaning audit engine.

Covers missing values, suspected numeric sentinels, inline mixed units, dirty
strings, exact & key-based duplicate records, category whitespace/casing drift,
and dual Tukey-IQR / MAD outlier flagging without silent data alteration.
"""

from __future__ import annotations

import csv
import hashlib
import json
import math
import re
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

from .math_core import is_finite, mad_raw, median, quantile
from .sqlite_audit import (
    execute_audited_query,
    extract_units_from_metadata_tables,
    inspect_sqlite,
    sha256_file,
)

MISSING_TOKENS = {
    "",
    "na",
    "n/a",
    "nan",
    "null",
    "none",
    "nil",
    ".",
    "-",
    "--",
    "?",
    "missing",
    "unknown",
    "unk",
    "#n/a",
    "#na",
    "#value!",
    "inf",
    "-inf",
    "infinity",
    "-infinity",
}

COMMON_NUMERIC_SENTINELS = {-9999.0, -999.0, -99.0, 9999.0, 99999.0, 999999.0}

# Unambiguous SI conversion tables: (canonical_group, canonical_unit, factor_to_canonical)
UNIT_CONVERSION_MAP: Dict[str, Tuple[str, str, float]] = {
    # Mass -> mg
    "kg": ("mass", "mg", 1e6),
    "g": ("mass", "mg", 1e3),
    "mg": ("mass", "mg", 1.0),
    "ug": ("mass", "mg", 1e-3),
    "μg": ("mass", "mg", 1e-3),
    "µg": ("mass", "mg", 1e-3),
    "mcg": ("mass", "mg", 1e-3),
    "ng": ("mass", "mg", 1e-6),
    # Concentration -> mg/L
    "g/l": ("conc_mass_vol", "mg/L", 1e3),
    "mg/l": ("conc_mass_vol", "mg/L", 1.0),
    "ug/l": ("conc_mass_vol", "mg/L", 1e-3),
    "μg/l": ("conc_mass_vol", "mg/L", 1e-3),
    "µg/l": ("conc_mass_vol", "mg/L", 1e-3),
    "ng/l": ("conc_mass_vol", "mg/L", 1e-6),
    "mg/ml": ("conc_mass_vol", "mg/L", 1e3),
    "ug/ml": ("conc_mass_vol", "mg/L", 1.0),
    "μg/ml": ("conc_mass_vol", "mg/L", 1.0),
    "µg/ml": ("conc_mass_vol", "mg/L", 1.0),
    "ng/ml": ("conc_mass_vol", "mg/L", 1e-3),
    "pg/ml": ("conc_mass_vol", "mg/L", 1e-6),
    "mg/dl": ("conc_mass_vol", "mg/L", 10.0),
    # Length -> cm
    "m": ("length", "cm", 100.0),
    "cm": ("length", "cm", 1.0),
    "mm": ("length", "cm", 0.1),
    "um": ("length", "cm", 1e-4),
    "μm": ("length", "cm", 1e-4),
    "µm": ("length", "cm", 1e-4),
    # Pressure / stress -> MPa
    "gpa": ("pressure", "MPa", 1e3),
    "mpa": ("pressure", "MPa", 1.0),
    "kpa": ("pressure", "MPa", 1e-3),
    "pa": ("pressure", "MPa", 1e-6),
    # Volume -> mL
    "l": ("volume", "mL", 1e3),
    "ml": ("volume", "mL", 1.0),
    "ul": ("volume", "mL", 1e-3),
    "μl": ("volume", "mL", 1e-3),
    "µl": ("volume", "mL", 1e-3),
    # Time -> s
    "h": ("time", "s", 3600.0),
    "hr": ("time", "s", 3600.0),
    "min": ("time", "s", 60.0),
    "s": ("time", "s", 1.0),
    "sec": ("time", "s", 1.0),
    "ms": ("time", "s", 1e-3),
}

_INLINE_NUM_UNIT_RE = re.compile(
    r"^\s*([+-]?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?(?:[eE][+-]?\d+)?)\s*([a-zA-Zμµ%/][a-zA-Z0-9μµ%/^._-]*)\s*$"
)
_HEADER_UNIT_BRACKET_RE = re.compile(r"[\(\[\{（【]\s*([^()\[\]{}（）【】]+?)\s*[\)\]\}）】]\s*$")
_HEADER_UNIT_SUFFIX_RE = re.compile(
    r"_(kg_m3|kg_per_m3|mg_ml|ug_ml|μg_ml|µg_ml|ng_ml|pg_ml|mg_dl|"
    r"mg_l|ug_l|μg_l|µg_l|ng_l|g_l|mmol_l|umol_l|μmol_l|µmol_l|mol_l|kj_mol|wt_pct|"
    r"mpa|kpa|pa|mmhg|cm|mm|um|μm|m|kg|g|mg|ug|μg|ng|ml|ul|μl|l|rpm|"
    r"days?|hrs?|min|sec|s|pct|percent|ratio|degc|°c|℃|c|k)$",
    re.IGNORECASE,
)
_AMBIGUOUS_COMPOUND_DENOM_RE = re.compile(
    r"_(?:per|iu|u|cfu|copies|cells|eq|meq|nmol|pmol|fmol)_(?:ml|ul|μl|l|g|kg|dl|m3)$",
    re.IGNORECASE,
)
_ISO_DATE_RE = re.compile(r"^\d{4}[-/]\d{1,2}[-/]\d{1,2}(?:[T\s]\d{1,2}:\d{2}(?::\d{2})?)?$")


def _norm_unit_key(u: str) -> str:
    return u.strip().lower().replace(" ", "")


def parse_header_unit(col_name: str) -> Optional[str]:
    """Extract explicit unit from a column name if unambiguously written."""
    m = _HEADER_UNIT_BRACKET_RE.search(col_name)
    if m:
        cand = m.group(1).strip()
        if cand and len(cand) <= 24:
            return cand
    if _AMBIGUOUS_COMPOUND_DENOM_RE.search(col_name):
        return None
    m2 = _HEADER_UNIT_SUFFIX_RE.search(col_name)
    if m2:
        raw = m2.group(1)
        mapping = {
            "kg_m3": "kg/m^3",
            "kg_per_m3": "kg/m^3",
            "mpa": "MPa",
            "kpa": "kPa",
            "pa": "Pa",
            "mg_ml": "mg/mL",
            "ug_ml": "ug/mL",
            "μg_ml": "μg/mL",
            "µg_ml": "μg/mL",
            "ng_ml": "ng/mL",
            "pg_ml": "pg/mL",
            "mg_dl": "mg/dL",
            "mg_l": "mg/L",
            "ug_l": "ug/L",
            "μg_l": "μg/L",
            "µg_l": "μg/L",
            "ng_l": "ng/L",
            "g_l": "g/L",
            "mmol_l": "mmol/L",
            "umol_l": "umol/L",
            "μmol_l": "μmol/L",
            "µmol_l": "μmol/L",
            "mol_l": "mol/L",
            "mmhg": "mmHg",
            "kj_mol": "kJ/mol",
            "wt_pct": "wt%",
            "pct": "%",
            "percent": "%",
            "degc": "°C",
            "°c": "°C",
            "℃": "°C",
        }
        return mapping.get(raw.lower(), raw)
    return None


def resolve_paired_unit_scale(unit1: Optional[str], unit2: Optional[str]) -> Tuple[str, Optional[float], str]:
    """Check unit compatibility for paired difference (col1 - col2).

    Returns ``(status, factor_for_col2_to_unit1, resolved_unit)`` where status is
    ``'same'``, ``'converted'``, or ``'incompatible'``.
    """
    u1 = (unit1 or "unspecified").strip() or "unspecified"
    u2 = (unit2 or "unspecified").strip() or "unspecified"
    k1, k2 = _norm_unit_key(u1), _norm_unit_key(u2)
    if k1 == k2:
        return "same", 1.0, u1
    info1 = UNIT_CONVERSION_MAP.get(k1)
    info2 = UNIT_CONVERSION_MAP.get(k2)
    if info1 is not None and info2 is not None and info1[0] == info2[0]:
        return "converted", float(info2[2]) / float(info1[2]), u1
    return "incompatible", None, f"{u1} vs {u2}"


def load_data_dictionary(dict_path: Optional[str | Path]) -> Dict[str, Dict[str, Any]]:
    """Load column metadata (unit, type, description, min, max, missing_codes)."""
    if not dict_path:
        return {}
    path = Path(dict_path)
    if not path.exists():
        return {}
    suffix = path.suffix.lower()
    out: Dict[str, Dict[str, Any]] = {}
    if suffix == ".json":
        obj = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(obj, dict):
            fields = obj.get("fields") or obj.get("columns") or obj.get("variables") or obj
            if isinstance(fields, list):
                for item in fields:
                    if isinstance(item, dict):
                        name = str(item.get("name") or item.get("column") or item.get("field") or "").strip()
                        if name:
                            out[name] = {**item, "source": str(path)}
            elif isinstance(fields, dict):
                for k, v in fields.items():
                    if isinstance(v, dict):
                        out[str(k)] = {**v, "source": str(path)}
                    else:
                        out[str(k)] = {"description": str(v), "source": str(path)}
    elif suffix in (".csv", ".tsv"):
        delim = "\t" if suffix == ".tsv" else ","
        with path.open("r", encoding="utf-8-sig", newline="") as f:
            reader = csv.DictReader(f, delimiter=delim)
            for row in reader:
                low = {k.strip().lower(): (v.strip() if isinstance(v, str) else v) for k, v in row.items() if k}
                name = low.get("name") or low.get("column") or low.get("field") or low.get("variable") or ""
                if not name:
                    continue
                entry: Dict[str, Any] = {"source": str(path)}
                for src_k, dst_k in (
                    ("unit", "unit"),
                    ("units", "unit"),
                    ("type", "type"),
                    ("dtype", "type"),
                    ("description", "description"),
                    ("meaning", "description"),
                    ("min", "min"),
                    ("valid_min", "min"),
                    ("max", "max"),
                    ("valid_max", "max"),
                    ("missing_codes", "missing_codes"),
                ):
                    if low.get(src_k) not in (None, ""):
                        entry[dst_k] = low[src_k]
                out[name] = entry
    return out


def load_tabular_source(
    source_path: str | Path,
    sql_table: Optional[str] = None,
    sql_query: Optional[str] = None,
    delimiter: Optional[str] = None,
) -> Tuple[List[str], List[Dict[str, Any]], Dict[str, Any]]:
    """Load CSV/TSV/JSON/SQLite into (columns, rows, source_meta)."""
    path = Path(source_path)
    meta: Dict[str, Any] = {
        "source_path": str(path),
        "format": None,
        "sha256": None,
        "size_bytes": None,
        "raw_row_count": 0,
        "sqlite_audit": None,
        "query_audit": None,
        "sqlite_units": {},
        "status": "ok",
        "error": None,
    }
    if not path.exists():
        meta["status"] = "failed"
        meta["error"] = f"Input data file does not exist: {path}"
        return [], [], meta

    meta["size_bytes"] = path.stat().st_size
    meta["sha256"] = sha256_file(path)
    suffix = path.suffix.lower()

    if suffix in (".db", ".sqlite", ".sqlite3"):
        meta["format"] = "sqlite"
        sq_report = inspect_sqlite(path)
        meta["sqlite_audit"] = sq_report
        meta["sqlite_units"] = extract_units_from_metadata_tables(sq_report)
        if sq_report["status"] != "ok":
            meta["status"] = "failed"
            meta["error"] = sq_report["error"]
            return [], [], meta
        if sql_query:
            sql = sql_query
        elif sql_table:
            qname = '"' + sql_table.replace('"', '""') + '"'
            sql = f"SELECT * FROM {qname}"
        else:
            # Pick the largest non-metadata table automatically
            data_tables = [
                t for t in sq_report["tables"]
                if t["name"] not in sq_report["metadata_tables_preview"]
            ] or sq_report["tables"]
            if not data_tables:
                meta["status"] = "failed"
                meta["error"] = "No tables found in SQLite database."
                return [], [], meta
            chosen = max(data_tables, key=lambda t: t["row_count"])
            qname = '"' + chosen["name"].replace('"', '""') + '"'
            sql = f"SELECT * FROM {qname}"
        rows, qaudit = execute_audited_query(path, sql)
        meta["query_audit"] = qaudit
        if qaudit["status"] == "failed":
            meta["status"] = "failed"
            meta["error"] = qaudit["error"]
            return [], [], meta
        cols = qaudit["columns"]
        meta["raw_row_count"] = len(rows)
        return cols, rows, meta

    if suffix == ".json":
        meta["format"] = "json"
        raw_obj = json.loads(path.read_text(encoding="utf-8-sig"))
        wrapper_key: Optional[str] = None
        rows = None
        if isinstance(raw_obj, list):
            rows = [dict(r) for r in raw_obj if isinstance(r, dict)]
        elif isinstance(raw_obj, dict):
            for wk in ("data", "rows", "records", "items", "results", "dataset", "entries", "table", "observations", "samples"):
                val = raw_obj.get(wk)
                if isinstance(val, list) and (not val or isinstance(val[0], dict)):
                    rows = [dict(r) for r in val if isinstance(r, dict)]
                    wrapper_key = wk
                    break
            if rows is None:
                list_dict_keys = [
                    k for k, v in raw_obj.items()
                    if isinstance(v, list) and v and all(isinstance(it, dict) for it in v[:5])
                ]
                if len(list_dict_keys) == 1:
                    wrapper_key = list_dict_keys[0]
                    rows = [dict(r) for r in raw_obj[wrapper_key] if isinstance(r, dict)]
            if rows is None and raw_obj and all(isinstance(v, list) for v in raw_obj.values()):
                lens = {len(v) for v in raw_obj.values()}
                if len(lens) == 1:
                    n_col_rows = next(iter(lens))
                    col_keys = list(raw_obj.keys())
                    rows = [{ck: raw_obj[ck][i] for ck in col_keys} for i in range(n_col_rows)]
                    wrapper_key = "<columnar_dict>"
        if rows is None:
            meta["status"] = "failed"
            meta["error"] = "Unsupported JSON table layout (expected list of objects, wrapped records list, or columnar dict)."
            return [], [], meta
        meta["json_wrapper_key"] = wrapper_key
        cols_seen: List[str] = []
        for r in rows:
            for k in r.keys():
                if k not in cols_seen:
                    cols_seen.append(k)
        meta["raw_row_count"] = len(rows)
        return cols_seen, rows, meta

    # CSV / TSV / TXT delimited
    meta["format"] = "tsv" if suffix == ".tsv" else "csv"
    text = path.read_text(encoding="utf-8-sig")
    if not text.strip():
        meta["status"] = "failed"
        meta["error"] = f"Input delimited file is empty: {path}"
        return [], [], meta
    if delimiter is None:
        if suffix == ".tsv":
            delimiter = "\t"
        else:
            first_line = text.splitlines()[0]
            if "\t" in first_line and "," not in first_line:
                delimiter = "\t"
            elif ";" in first_line and "," not in first_line:
                delimiter = ";"
            else:
                delimiter = ","
    reader = csv.DictReader(text.splitlines(), delimiter=delimiter)
    cols = [c.strip() for c in (reader.fieldnames or []) if c is not None]
    rows = []
    for raw_row in reader:
        cleaned_row = {}
        for k, v in raw_row.items():
            if k is None:
                continue
            cleaned_row[k.strip()] = v
        rows.append(cleaned_row)
    meta["raw_row_count"] = len(rows)
    return cols, rows, meta


def _parse_numeric_cell(
    val: Any,
    missing_sentinels: Sequence[float],
) -> Tuple[Optional[float], str, Optional[str]]:
    """Parse one cell. Returns (number_or_None, status, inline_unit).

    status in {'ok', 'missing', 'sentinel_missing', 'inline_unit', 'unparseable'}.
    """
    if val is None:
        return None, "missing", None
    if isinstance(val, bool):
        return None, "unparseable", None
    if isinstance(val, (int, float)):
        fv = float(val)
        if not math.isfinite(fv):
            return None, "missing", None
        if fv in missing_sentinels:
            return None, "sentinel_missing", None
        return fv, "ok", None

    s = str(val).strip()
    if s.lower() in MISSING_TOKENS:
        return None, "missing", None

    # Direct float (with optional thousands commas)
    s_nocomma = s.replace(",", "")
    try:
        fv = float(s_nocomma)
        if not math.isfinite(fv):
            return None, "missing", None
        if fv in missing_sentinels:
            return None, "sentinel_missing", None
        return fv, "ok", None
    except ValueError:
        pass

    # Inline number + unit (e.g. "12.5 mg", "5000 ug")
    m = _INLINE_NUM_UNIT_RE.match(s)
    if m:
        try:
            fv = float(m.group(1).replace(",", ""))
            unit_str = m.group(2)
            if math.isfinite(fv):
                return fv, "inline_unit", unit_str
        except ValueError:
            pass

    return None, "unparseable", None


def infer_column_roles(
    columns: Sequence[str],
    rows: Sequence[Dict[str, Any]],
    data_dict: Dict[str, Dict[str, Any]],
    missing_sentinels: Sequence[float],
) -> Dict[str, Dict[str, Any]]:
    """Classify each column as numeric, categorical, date, or id with unit resolution."""
    profiles: Dict[str, Dict[str, Any]] = {}
    n_rows = len(rows)
    for col in columns:
        d_meta = data_dict.get(col, {})
        declared_type = str(d_meta.get("type", "")).lower().strip()
        vals = [r.get(col) for r in rows]
        n_missing_tok = 0
        n_num = 0
        n_inline_unit = 0
        n_date = 0
        n_text = 0
        inline_units: Counter[str] = Counter()
        non_missing_strs: List[str] = []

        for v in vals:
            num, st, u = _parse_numeric_cell(v, missing_sentinels)
            if st in ("missing", "sentinel_missing"):
                n_missing_tok += 1
            elif st == "ok":
                n_num += 1
                non_missing_strs.append(str(v).strip())
            elif st == "inline_unit":
                n_inline_unit += 1
                if u:
                    inline_units[u] += 1
                non_missing_strs.append(str(v).strip())
            else:
                sv = str(v).strip()
                if _ISO_DATE_RE.match(sv):
                    n_date += 1
                else:
                    n_text += 1
                non_missing_strs.append(sv)

        n_non_missing = n_rows - n_missing_tok
        uniq_non_missing = len(set(non_missing_strs))

        # Determine semantic type
        if declared_type in ("id", "identifier", "key"):
            inferred_type = "id"
        elif declared_type in ("categorical", "category", "factor", "group", "nominal", "ordinal", "string", "text"):
            inferred_type = "categorical"
        elif declared_type in ("date", "datetime", "timestamp"):
            inferred_type = "date"
        elif declared_type in ("numeric", "float", "int", "integer", "continuous", "real"):
            inferred_type = "numeric"
        else:
            if n_non_missing == 0:
                inferred_type = "empty"
            elif n_date >= 0.8 * n_non_missing:
                inferred_type = "date"
            elif (n_num + n_inline_unit) >= 0.7 * n_non_missing:
                # Check if looks like pure unique integer row/subject ID
                low_c = col.lower()
                if (
                    (low_c in ("id", "row_id", "record_id", "sample_id", "subject_id", "patient_id", "index") or low_c.endswith("_id"))
                    and uniq_non_missing >= 0.9 * n_non_missing
                    and n_inline_unit == 0
                ):
                    inferred_type = "id"
                else:
                    inferred_type = "numeric"
            else:
                low_c = col.lower()
                if (
                    (low_c in ("id", "record_id", "sample_id", "subject_id", "patient_id") or low_c.endswith("_id"))
                    and uniq_non_missing >= 0.85 * max(1, n_non_missing)
                ):
                    inferred_type = "id"
                else:
                    inferred_type = "categorical"

        # Unit resolution (strict provenance)
        unit_val: Optional[str] = None
        unit_source = "unspecified_requires_human_confirmation"
        if d_meta.get("unit") not in (None, ""):
            unit_val = str(d_meta["unit"]).strip()
            unit_source = f"data_dictionary ({d_meta.get('source', 'dict')})"
        else:
            hdr_u = parse_header_unit(col)
            if hdr_u:
                unit_val = hdr_u
                unit_source = "column_header"
            elif inline_units:
                if len(inline_units) == 1:
                    unit_val = next(iter(inline_units.keys()))
                    unit_source = "inline_cell_values"
                else:
                    unit_val = f"MIXED({', '.join(sorted(inline_units.keys()))})"
                    unit_source = "inline_mixed_units"
            elif inferred_type in ("categorical", "id", "date"):
                unit_val = "N/A (non-quantitative)"
                unit_source = "not_applicable"

        profiles[col] = {
            "inferred_type": inferred_type,
            "declared_type": declared_type or None,
            "unit": unit_val,
            "unit_source": unit_source,
            "description": d_meta.get("description"),
            "valid_min": float(d_meta["min"]) if d_meta.get("min") not in (None, "") else None,
            "valid_max": float(d_meta["max"]) if d_meta.get("max") not in (None, "") else None,
            "n_rows": n_rows,
            "n_non_missing": n_non_missing,
            "n_missing_tokens": n_missing_tok,
            "n_numeric_parsed": n_num,
            "n_inline_unit_cells": n_inline_unit,
            "inline_units_found": dict(inline_units),
            "n_date_cells": n_date,
            "n_text_cells": n_text,
            "n_unique_non_missing": uniq_non_missing,
        }
    return profiles


def detect_outliers_dual(values_with_idx: Sequence[Tuple[int, float]]) -> Dict[str, Any]:
    """Dual Tukey IQR (1.5x / 3.0x) and Modified Z-score (MAD > 3.5) outlier audit."""
    if len(values_with_idx) < 4:
        return {
            "n_checked": len(values_with_idx),
            "iqr_mild_indices": [],
            "iqr_extreme_indices": [],
            "mad_outlier_indices": [],
            "union_outlier_indices": [],
            "fences": {},
            "note": "Too few valid numeric values (n < 4) for outlier fence calculation.",
        }
    vals = [v for _, v in values_with_idx]
    svals = sorted(vals)
    q1 = quantile(svals, 0.25)
    med = quantile(svals, 0.5)
    q3 = quantile(svals, 0.75)
    iqr = q3 - q1
    mad = mad_raw(vals)

    mild_lo = q1 - 1.5 * iqr
    mild_hi = q3 + 1.5 * iqr
    ext_lo = q1 - 3.0 * iqr
    ext_hi = q3 + 3.0 * iqr

    iqr_mild: List[Dict[str, Any]] = []
    iqr_ext: List[Dict[str, Any]] = []
    mad_out: List[Dict[str, Any]] = []
    union_idx = set()

    for idx, v in values_with_idx:
        if iqr > 0.0:
            if v < ext_lo or v > ext_hi:
                iqr_ext.append({"row_index": idx, "value": v})
                iqr_mild.append({"row_index": idx, "value": v})
                union_idx.add(idx)
            elif v < mild_lo or v > mild_hi:
                iqr_mild.append({"row_index": idx, "value": v})
                union_idx.add(idx)
        if mad > 0.0:
            mz = abs(0.67448975 * (v - med) / mad)
            if mz > 3.5:
                mad_out.append({"row_index": idx, "value": v, "modified_z": round(mz, 4)})
                union_idx.add(idx)

    note = None
    if iqr == 0.0 and mad == 0.0:
        note = "IQR and MAD are both 0 (heavily tied/constant distribution); automatic fence detection skipped."
    elif mad == 0.0:
        note = "MAD is 0 (>=50% tied at median); Modified Z-score skipped to prevent division by zero; Tukey IQR used."

    return {
        "n_checked": len(values_with_idx),
        "q1": q1,
        "median": med,
        "q3": q3,
        "iqr": iqr,
        "mad": mad,
        "fences": {
            "iqr_1_5_low": mild_lo,
            "iqr_1_5_high": mild_hi,
            "iqr_3_0_low": ext_lo,
            "iqr_3_0_high": ext_hi,
            "modified_z_threshold": 3.5,
        },
        "iqr_mild_count": len(iqr_mild),
        "iqr_extreme_count": len(iqr_ext),
        "mad_outlier_count": len(mad_out),
        "iqr_mild_records": iqr_mild[:50],
        "iqr_extreme_records": iqr_ext[:50],
        "mad_outlier_records": mad_out[:50],
        "iqr_mild_indices": [r["row_index"] for r in iqr_mild],
        "iqr_extreme_indices": [r["row_index"] for r in iqr_ext],
        "mad_outlier_indices": [r["row_index"] for r in mad_out],
        "union_outlier_indices": sorted(union_idx),
        "note": note,
    }


def _detect_suspected_sentinels(values_with_idx: Sequence[Tuple[int, float]]) -> List[Dict[str, Any]]:
    """Flag potential undeclared numeric missing sentinels (e.g. -999, 9999)."""
    if len(values_with_idx) < 8:
        return []
    vals = [v for _, v in values_with_idx]
    non_sent = [v for v in vals if v not in COMMON_NUMERIC_SENTINELS]
    if len(non_sent) < 5:
        return []
    s = sorted(non_sent)
    q1 = quantile(s, 0.25)
    q3 = quantile(s, 0.75)
    span = max(q3 - q1, 1e-9)
    med = quantile(s, 0.5)
    flagged: List[Dict[str, Any]] = []
    counts = Counter(vals)
    for cand in sorted(COMMON_NUMERIC_SENTINELS):
        if cand in counts and abs(cand - med) > 10.0 * span:
            idxs = [i for i, v in values_with_idx if v == cand]
            flagged.append(
                {
                    "value": cand,
                    "count": counts[cand],
                    "row_indices_sample": idxs[:20],
                    "reason": f"Common sentinel code {cand} lies >10 IQR from bulk median ({med:.4g}).",
                }
            )
    return flagged


def clean_and_audit_dataset(
    columns: Sequence[str],
    raw_rows: Sequence[Dict[str, Any]],
    source_meta: Dict[str, Any],
    data_dict: Optional[Dict[str, Dict[str, Any]]] = None,
    id_column: Optional[str] = None,
    group_column: Optional[str] = None,
    numeric_columns: Optional[Sequence[str]] = None,
    missing_sentinels: Optional[Sequence[float]] = None,
    dedup_policy: str = "auto",
    normalize_mixed_units: bool = True,
    normalize_category_case: bool = False,
    drop_domain_impossible: bool = False,
) -> Dict[str, Any]:
    """Execute reversible, fully audited cleaning without silent alteration.

    ``dedup_policy``:
      - ``"auto"``: deduplicate exact duplicates when an explicit ``id_column`` exists;
        if no ID column exists, keep replicates in primary cleaned table AND export
        ``deduplicated_rows`` for mandatory sensitivity analysis.
      - ``"drop_exact"``: drop exact full-row duplicates in primary cleaned table.
      - ``"keep_all"``: retain all rows and flag duplicates in audit.
    """
    merged_dict: Dict[str, Dict[str, Any]] = {}
    for k, v in source_meta.get("sqlite_units", {}).items():
        merged_dict[k] = dict(v)
    if data_dict:
        for k, v in data_dict.items():
            merged_dict[k] = {**merged_dict.get(k, {}), **v}

    sentinels: List[float] = [float(x) for x in (missing_sentinels or [])]
    # Also incorporate per-column declared missing_codes from data dictionary
    col_sentinels: Dict[str, List[float]] = defaultdict(lambda: list(sentinels))
    for col, d_meta in merged_dict.items():
        mc = d_meta.get("missing_codes")
        if isinstance(mc, (list, tuple)):
            for x in mc:
                if is_finite(x):
                    col_sentinels[col].append(float(x))
        elif isinstance(mc, str) and mc.strip():
            for tok in re.split(r"[;,\s]+", mc.strip()):
                if is_finite(tok):
                    col_sentinels[col].append(float(tok))

    profiles = infer_column_roles(columns, raw_rows, merged_dict, sentinels)
    if numeric_columns:
        for c in numeric_columns:
            if c in profiles:
                profiles[c]["inferred_type"] = "numeric"
    if group_column and group_column in profiles:
        profiles[group_column]["inferred_type"] = "categorical"
    if id_column and id_column in profiles:
        profiles[id_column]["inferred_type"] = "id"
    else:
        # Auto-detect explicit id column if one exists
        id_cands = [c for c, p in profiles.items() if p["inferred_type"] == "id"]
        if len(id_cands) == 1:
            id_column = id_cands[0]

    change_records: List[Dict[str, Any]] = []
    human_confirmations: List[Dict[str, Any]] = []
    warnings: List[str] = []

    # Step 1: Parse, standardize cells, handle inline mixed units, catch dirty strings
    parsed_rows: List[Dict[str, Any]] = []
    missing_summary: Dict[str, Dict[str, Any]] = {}
    unparseable_records: List[Dict[str, Any]] = []
    domain_impossible_records: List[Dict[str, Any]] = []
    unit_conversion_summary: Dict[str, Dict[str, Any]] = {}
    category_hygiene: Dict[str, Dict[str, Any]] = {}

    # Pre-plan unit conversions for columns with inline mixed units
    col_unit_plan: Dict[str, Optional[Dict[str, Any]]] = {}
    for col in columns:
        prof = profiles[col]
        if prof["inferred_type"] != "numeric":
            continue
        iu = prof["inline_units_found"]
        if iu and normalize_mixed_units:
            groups = {}
            unknown_u = []
            for u_str in iu.keys():
                info = UNIT_CONVERSION_MAP.get(_norm_unit_key(u_str))
                if info is None:
                    unknown_u.append(u_str)
                else:
                    groups[u_str] = info
            unique_dims = {v[0] for v in groups.values()}
            if unknown_u or len(unique_dims) > 1:
                col_unit_plan[col] = None
                human_confirmations.append(
                    {
                        "category": "database_fields_units",
                        "column": col,
                        "issue": f"Incompatible or unrecognized inline units detected: {dict(iu)}.",
                        "action": "Halted automatic unit conversion for unmapped/incompatible units; kept unmapped cells as missing/flagged.",
                    }
                )
            else:
                # Target canonical unit (or dictionary / explicit header unit if compatible, so bare numbers stay in declared column scale)
                dim_name, target_u, _ = next(iter(groups.values()))
                dict_u = merged_dict.get(col, {}).get("unit") or parse_header_unit(col)
                target_factor = 1.0
                if dict_u and _norm_unit_key(str(dict_u)) in UNIT_CONVERSION_MAP:
                    d_dim, _, d_fac = UNIT_CONVERSION_MAP[_norm_unit_key(str(dict_u))]
                    if d_dim == dim_name:
                        target_u = str(dict_u)
                        target_factor = d_fac
                col_unit_plan[col] = {
                    "dimension": dim_name,
                    "target_unit": target_u,
                    "target_factor_to_base": target_factor,
                    "unit_factors": {
                        u: (info[2] / target_factor) for u, info in groups.items()
                    },
                }
                prof["unit"] = target_u
                prof["unit_source"] = f"normalized_from_inline_units ({', '.join(sorted(iu.keys()))} -> {target_u})"
                unit_conversion_summary[col] = col_unit_plan[col]

        if prof["unit_source"] == "unspecified_requires_human_confirmation":
            human_confirmations.append(
                {
                    "category": "database_fields_units",
                    "column": col,
                    "issue": f"Numeric column '{col}' has no unit in data dictionary, SQLite metadata, or column header.",
                    "action": "Computed statistics in raw recorded units; confirm physical measurement unit before publication.",
                }
            )

    # Track categorical case/whitespace drift
    cat_raw_variants: Dict[str, Dict[str, Counter[str]]] = defaultdict(lambda: defaultdict(Counter))

    for row_idx, raw in enumerate(raw_rows):
        new_row: Dict[str, Any] = {"_raw_row_index": row_idx}
        for col in columns:
            prof = profiles[col]
            raw_val = raw.get(col)
            if prof["inferred_type"] == "numeric":
                num, status, inline_u = _parse_numeric_cell(raw_val, col_sentinels[col])
                if status == "ok":
                    new_row[col] = num
                elif status in ("missing", "sentinel_missing"):
                    new_row[col] = None
                    if status == "sentinel_missing":
                        change_records.append(
                            {
                                "row_index": row_idx,
                                "column": col,
                                "rule": "declared_missing_sentinel",
                                "before": raw_val,
                                "after": None,
                            }
                        )
                elif status == "inline_unit" and num is not None and inline_u is not None:
                    plan = col_unit_plan.get(col)
                    if plan and inline_u in plan["unit_factors"]:
                        fac = plan["unit_factors"][inline_u]
                        conv = num * fac
                        new_row[col] = conv
                        change_records.append(
                            {
                                "row_index": row_idx,
                                "column": col,
                                "rule": "si_unit_normalization",
                                "before": raw_val,
                                "after": conv,
                                "detail": f"{num} {inline_u} * {fac} -> {conv} {plan['target_unit']}",
                            }
                        )
                    elif len(prof["inline_units_found"]) == 1:
                        new_row[col] = num
                        change_records.append(
                            {
                                "row_index": row_idx,
                                "column": col,
                                "rule": "strip_uniform_inline_unit",
                                "before": raw_val,
                                "after": num,
                                "detail": f"Uniform inline unit '{inline_u}' moved to column metadata.",
                            }
                        )
                    else:
                        new_row[col] = None
                        unparseable_records.append(
                            {
                                "row_index": row_idx,
                                "column": col,
                                "raw_value": raw_val,
                                "reason": f"Ambiguous/unmapped inline unit '{inline_u}'",
                            }
                        )
                else:
                    new_row[col] = None
                    unparseable_records.append(
                        {
                            "row_index": row_idx,
                            "column": col,
                            "raw_value": raw_val,
                            "reason": "Non-numeric string in numeric column (set to NA, never coerced to 0).",
                        }
                    )
                    change_records.append(
                        {
                            "row_index": row_idx,
                            "column": col,
                            "rule": "non_numeric_to_na",
                            "before": raw_val,
                            "after": None,
                        }
                    )

                # Domain validity check
                val_after = new_row[col]
                if val_after is not None:
                    vmin = prof["valid_min"]
                    vmax = prof["valid_max"]
                    if (vmin is not None and val_after < vmin) or (vmax is not None and val_after > vmax):
                        domain_impossible_records.append(
                            {
                                "row_index": row_idx,
                                "column": col,
                                "value": val_after,
                                "valid_range": [vmin, vmax],
                            }
                        )
                        if drop_domain_impossible:
                            new_row[col] = None
                            change_records.append(
                                {
                                    "row_index": row_idx,
                                    "column": col,
                                    "rule": "domain_impossible_to_na",
                                    "before": val_after,
                                    "after": None,
                                    "detail": f"Outside dictionary valid range [{vmin}, {vmax}]",
                                }
                            )
            else:
                if raw_val is None:
                    new_row[col] = None
                else:
                    s_raw = str(raw_val)
                    s_strip = s_raw.strip()
                    if s_strip.lower() in MISSING_TOKENS:
                        new_row[col] = None
                    else:
                        if s_raw != s_strip:
                            change_records.append(
                                {
                                    "row_index": row_idx,
                                    "column": col,
                                    "rule": "trim_whitespace",
                                    "before": s_raw,
                                    "after": s_strip,
                                }
                            )
                        cat_raw_variants[col][s_strip.lower()][s_strip] += 1
                        new_row[col] = s_strip
        parsed_rows.append(new_row)

    # Check categorical case variants
    for col, folded_map in cat_raw_variants.items():
        if profiles[col]["inferred_type"] != "categorical":
            continue
        case_collisions = {k: dict(v) for k, v in folded_map.items() if len(v) > 1}
        if case_collisions:
            category_hygiene[col] = {"case_variants": case_collisions, "normalized": normalize_category_case}
            if normalize_category_case:
                # Map each lowercase group to its most frequent spelling
                canon_map = {k: max(v.items(), key=lambda kv: kv[1])[0] for k, v in folded_map.items()}
                for r in parsed_rows:
                    v = r.get(col)
                    if isinstance(v, str) and v.lower() in canon_map and v != canon_map[v.lower()]:
                        change_records.append(
                            {
                                "row_index": r["_raw_row_index"],
                                "column": col,
                                "rule": "category_case_normalization",
                                "before": v,
                                "after": canon_map[v.lower()],
                            }
                        )
                        r[col] = canon_map[v.lower()]
            else:
                human_confirmations.append(
                    {
                        "category": "categorical_coding",
                        "column": col,
                        "issue": f"Case-variant category labels detected: {case_collisions}.",
                        "action": "Confirm whether case variants represent identical groups; re-run with --normalize-category-case if so.",
                    }
                )

    # Step 2: Missingness summary per column & suspected undeclared sentinels
    suspected_sentinels: Dict[str, List[Dict[str, Any]]] = {}
    outlier_audit: Dict[str, Dict[str, Any]] = {}
    n_total = len(parsed_rows)
    for col in columns:
        miss_idxs = [r["_raw_row_index"] for r in parsed_rows if r.get(col) is None]
        n_miss = len(miss_idxs)
        pct = (100.0 * n_miss / n_total) if n_total > 0 else 0.0
        severity = "none"
        if n_miss == n_total and n_total > 0:
            severity = "all_missing_unusable"
        elif pct > 50.0:
            severity = "severe_gt_50pct"
        elif pct > 20.0:
            severity = "high_gt_20pct"
        elif pct > 5.0:
            severity = "moderate_gt_5pct"
        elif n_miss > 0:
            severity = "low_le_5pct"
        missing_summary[col] = {
            "n_total": n_total,
            "n_valid": n_total - n_miss,
            "n_missing": n_miss,
            "missing_pct": round(pct, 4),
            "severity": severity,
            "missing_row_indices_sample": miss_idxs[:50],
        }
        if severity in ("high_gt_20pct", "severe_gt_50pct", "all_missing_unusable"):
            warnings.append(
                f"Column '{col}' has {n_miss}/{n_total} ({pct:.1f}%) missing values [{severity}]."
            )

        if profiles[col]["inferred_type"] == "numeric":
            num_pairs = [
                (r["_raw_row_index"], float(r[col]))
                for r in parsed_rows
                if r.get(col) is not None and is_finite(r[col])
            ]
            s_flags = _detect_suspected_sentinels(num_pairs)
            if s_flags:
                suspected_sentinels[col] = s_flags
                human_confirmations.append(
                    {
                        "category": "missing_values_sentinels",
                        "column": col,
                        "issue": f"Suspected undeclared numeric missing sentinel(s) in '{col}': {s_flags}",
                        "action": "Retained as numeric in default pass; pass --missing-sentinels to treat as NA if confirmed.",
                    }
                )
            outlier_audit[col] = detect_outliers_dual(num_pairs)

    if domain_impossible_records and not drop_domain_impossible:
        human_confirmations.append(
            {
                "category": "outliers_domain_range",
                "issue": f"{len(domain_impossible_records)} values fall outside data-dictionary valid bounds.",
                "records_sample": domain_impossible_records[:20],
                "action": "Verify whether these are data-entry errors; pass --drop-domain-impossible to recode as NA.",
            }
        )

    # Step 3: Duplicate record audit (exact full-row vs primary-key ID)
    seen_exact: Dict[Tuple[Any, ...], int] = {}
    exact_dup_pairs: List[Dict[str, Any]] = []
    exact_dup_row_indices = set()
    for r in parsed_rows:
        sig = tuple(r.get(c) for c in columns)
        idx = r["_raw_row_index"]
        if sig in seen_exact:
            exact_dup_row_indices.add(idx)
            exact_dup_pairs.append({"duplicate_row_index": idx, "first_seen_row_index": seen_exact[sig]})
        else:
            seen_exact[sig] = idx

    id_dup_identical: List[Dict[str, Any]] = []
    id_dup_conflicting: List[Dict[str, Any]] = []
    id_dup_identical_indices = set()
    if id_column and id_column in columns:
        by_id: Dict[Any, List[Dict[str, Any]]] = defaultdict(list)
        for r in parsed_rows:
            k = r.get(id_column)
            if k is not None:
                by_id[k].append(r)
        for k, grp in by_id.items():
            if len(grp) <= 1:
                continue
            first_sig = tuple(grp[0].get(c) for c in columns)
            for other in grp[1:]:
                sig = tuple(other.get(c) for c in columns)
                if sig == first_sig:
                    id_dup_identical.append(
                        {
                            "id_value": k,
                            "first_row_index": grp[0]["_raw_row_index"],
                            "duplicate_row_index": other["_raw_row_index"],
                        }
                    )
                    id_dup_identical_indices.add(other["_raw_row_index"])
                else:
                    diffs = {
                        c: [grp[0].get(c), other.get(c)]
                        for c in columns
                        if grp[0].get(c) != other.get(c)
                    }
                    id_dup_conflicting.append(
                        {
                            "id_value": k,
                            "first_row_index": grp[0]["_raw_row_index"],
                            "conflicting_row_index": other["_raw_row_index"],
                            "conflicting_fields": diffs,
                        }
                    )

    if id_dup_conflicting:
        human_confirmations.append(
            {
                "category": "duplicate_records",
                "column": id_column,
                "issue": f"{len(id_dup_conflicting)} duplicate ID record(s) have conflicting field values.",
                "records_sample": id_dup_conflicting[:20],
                "action": "Do not silently discard conflicting records; verify source records and specify resolution rule.",
            }
        )

    # Apply deduplication policy transparently
    dropped_duplicate_indices: List[int] = []
    if dedup_policy == "drop_exact":
        dropped_duplicate_indices = sorted(exact_dup_row_indices)
        dedup_reason = "Explicit dedup_policy='drop_exact': dropped exact duplicate rows (keeping first occurrence)."
    elif dedup_policy == "keep_all":
        dropped_duplicate_indices = []
        dedup_reason = "Explicit dedup_policy='keep_all': retained all rows; duplicates flagged for sensitivity check."
    else:  # auto
        if id_column and id_dup_identical_indices:
            dropped_duplicate_indices = sorted(id_dup_identical_indices)
            dedup_reason = (
                f"Auto policy with explicit ID column '{id_column}': dropped {len(dropped_duplicate_indices)} "
                "identical duplicate-ID rows; conflicting duplicate IDs retained and flagged."
            )
        elif exact_dup_row_indices and not id_column:
            dropped_duplicate_indices = []
            dedup_reason = (
                f"Auto policy without unique record ID column: detected {len(exact_dup_row_indices)} exact "
                "duplicate feature rows. Retained in primary table to avoid blindly deleting valid measurement "
                "replicates (e.g., identical physical specimens/batches), AND exported deduplicated variant "
                "for mandatory sensitivity analysis."
            )
            human_confirmations.append(
                {
                    "category": "duplicate_records",
                    "issue": (
                        f"{len(exact_dup_row_indices)} exact duplicate rows found with no unique record-ID column."
                    ),
                    "row_indices_sample": sorted(exact_dup_row_indices)[:30],
                    "action": (
                        "Confirm whether identical rows are legitimate independent replicates or ingestion duplicates; "
                        "sensitivity analysis compares both versions."
                    ),
                }
            )
        else:
            dropped_duplicate_indices = []
            dedup_reason = "No identical duplicate records requiring automatic removal."

    dropped_set = set(dropped_duplicate_indices)
    for idx in dropped_duplicate_indices:
        change_records.append(
            {
                "row_index": idx,
                "column": "*",
                "rule": "drop_exact_duplicate",
                "before": "duplicate_row",
                "after": "dropped",
            }
        )

    cleaned_rows = [r for r in parsed_rows if r["_raw_row_index"] not in dropped_set]
    deduplicated_rows = [r for r in parsed_rows if r["_raw_row_index"] not in exact_dup_row_indices]
    dropped_rows = [r for r in parsed_rows if r["_raw_row_index"] in dropped_set]

    duplicate_audit = {
        "id_column": id_column,
        "policy": dedup_policy,
        "policy_explanation": dedup_reason,
        "raw_row_count": len(parsed_rows),
        "exact_duplicate_row_count": len(exact_dup_row_indices),
        "exact_duplicate_pairs_sample": exact_dup_pairs[:50],
        "id_identical_duplicate_count": len(id_dup_identical),
        "id_conflicting_duplicate_count": len(id_dup_conflicting),
        "id_conflicting_sample": id_dup_conflicting[:20],
        "rows_dropped_in_primary": len(dropped_duplicate_indices),
        "cleaned_row_count": len(cleaned_rows),
        "deduplicated_row_count": len(deduplicated_rows),
    }

    cleaning_rules = {
        "missing_tokens": sorted(MISSING_TOKENS),
        "declared_missing_sentinels": sentinels,
        "dedup_policy": dedup_policy,
        "normalize_mixed_units": normalize_mixed_units,
        "normalize_category_case": normalize_category_case,
        "drop_domain_impossible": drop_domain_impossible,
        "outlier_policy": "flag_dual_iqr_mad_retain_primary_and_run_sensitivity",
        "zero_imputation_forbidden": True,
    }

    return {
        "columns": list(columns),
        "profiles": profiles,
        "cleaned_rows": cleaned_rows,
        "deduplicated_rows": deduplicated_rows,
        "raw_parsed_rows": parsed_rows,
        "dropped_rows": dropped_rows,
        "exact_duplicate_row_indices": sorted(exact_dup_row_indices),
        "dropped_duplicate_row_indices": sorted(dropped_set),
        "unparseable_all_records": unparseable_records,
        "domain_impossible_all_records": domain_impossible_records,
        "cleaning_rules": cleaning_rules,
        "missing_summary": missing_summary,
        "suspected_sentinels": suspected_sentinels,
        "unparseable_records": unparseable_records[:100],
        "unparseable_total": len(unparseable_records),
        "domain_impossible_records": domain_impossible_records[:100],
        "domain_impossible_total": len(domain_impossible_records),
        "unit_conversions": unit_conversion_summary,
        "category_hygiene": category_hygiene,
        "duplicate_audit": duplicate_audit,
        "outlier_audit": outlier_audit,
        "change_records": change_records[:500],
        "total_change_records": len(change_records),
        "human_confirmations": human_confirmations,
        "warnings": warnings,
        "source_meta": source_meta,
    }


def write_cleaned_csv(
    columns: Sequence[str],
    rows: Sequence[Dict[str, Any]],
    out_path: str | Path,
) -> Dict[str, Any]:
    """Write cleaned tabular rows to UTF-8 CSV and return file metadata."""
    path = Path(out_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=list(columns))
        writer.writeheader()
        for r in rows:
            writer.writerow({c: ("" if r.get(c) is None else r.get(c)) for c in columns})
    return {
        "path": str(path),
        "row_count": len(rows),
        "columns": list(columns),
        "sha256": sha256_file(path),
        "size_bytes": path.stat().st_size,
    }


def write_raw_snapshot_csv(
    columns: Sequence[str],
    raw_rows: Sequence[Dict[str, Any]],
    out_path: str | Path,
) -> Dict[str, Any]:
    """Write an untouched raw-input CSV snapshot for provenance verification."""
    path = Path(out_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    cols = list(columns)
    with path.open("w", encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=["_raw_row_index"] + cols)
        writer.writeheader()
        for idx, r in enumerate(raw_rows):
            row_out = {"_raw_row_index": idx}
            for c in cols:
                v = r.get(c)
                row_out[c] = "" if v is None else v
            writer.writerow(row_out)
    return {
        "path": str(path),
        "row_count": len(raw_rows),
        "columns": ["_raw_row_index"] + cols,
        "sha256": sha256_file(path),
        "size_bytes": path.stat().st_size,
    }


def write_row_quality_csv(
    cleaning: Dict[str, Any],
    out_path: str | Path,
) -> Dict[str, Any]:
    """Write a row-level quality ledger CSV flagging missing, invalid, duplicate, and outlier cells."""
    path = Path(out_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    profiles = cleaning.get("profiles") or {}
    cols = [c for c in (cleaning.get("columns") or []) if not (profiles.get(c) or {}).get("derived")]
    parsed_rows = cleaning.get("raw_parsed_rows") or []
    exact_dups = set(cleaning.get("exact_duplicate_row_indices") or [])
    dropped_dups = set(cleaning.get("dropped_duplicate_row_indices") or [])

    unp_by_row: Dict[int, List[str]] = defaultdict(list)
    for rec in cleaning.get("unparseable_all_records") or cleaning.get("unparseable_records") or []:
        ridx = rec.get("row_index")
        col = rec.get("column")
        if ridx is not None and col:
            unp_by_row[int(ridx)].append(str(col))

    dom_by_row: Dict[int, List[str]] = defaultdict(list)
    for rec in cleaning.get("domain_impossible_all_records") or cleaning.get("domain_impossible_records") or []:
        ridx = rec.get("row_index")
        col = rec.get("column")
        if ridx is not None and col:
            dom_by_row[int(ridx)].append(str(col))

    iqr_by_row: Dict[int, List[str]] = defaultdict(list)
    mad_by_row: Dict[int, List[str]] = defaultdict(list)
    for col, oa in (cleaning.get("outlier_audit") or {}).items():
        for ridx in oa.get("iqr_mild_indices") or []:
            iqr_by_row[int(ridx)].append(str(col))
        for ridx in oa.get("mad_outlier_indices") or []:
            mad_by_row[int(ridx)].append(str(col))

    fieldnames = [
        "_raw_row_index",
        "retained_in_primary",
        "is_exact_duplicate",
        "n_missing_cells",
        "missing_columns",
        "invalid_numeric_columns",
        "domain_range_flag_columns",
        "iqr_outlier_columns",
        "mad_outlier_columns",
    ]
    flagged_count = 0
    with path.open("w", encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        for r in parsed_rows:
            ridx = int(r.get("_raw_row_index", 0))
            miss_cols = [c for c in cols if r.get(c) is None]
            inv_cols = sorted(set(unp_by_row.get(ridx, [])))
            dom_cols = sorted(set(dom_by_row.get(ridx, [])))
            iqr_cols = sorted(set(iqr_by_row.get(ridx, [])))
            mad_cols = sorted(set(mad_by_row.get(ridx, [])))
            is_dup = ridx in exact_dups
            if miss_cols or inv_cols or dom_cols or iqr_cols or mad_cols or is_dup:
                flagged_count += 1
            writer.writerow(
                {
                    "_raw_row_index": ridx,
                    "retained_in_primary": ridx not in dropped_dups,
                    "is_exact_duplicate": is_dup,
                    "n_missing_cells": len(miss_cols),
                    "missing_columns": ";".join(miss_cols),
                    "invalid_numeric_columns": ";".join(inv_cols),
                    "domain_range_flag_columns": ";".join(dom_cols),
                    "iqr_outlier_columns": ";".join(iqr_cols),
                    "mad_outlier_columns": ";".join(mad_cols),
                }
            )
    return {
        "path": str(path),
        "row_count": len(parsed_rows),
        "flagged_row_count": flagged_count,
        "columns": fieldnames,
        "sha256": sha256_file(path),
        "size_bytes": path.stat().st_size,
    }
