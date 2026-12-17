"""Stage 2: Deterministic, non-destructive scientific data cleaning engine.

Executes compiled cleaning_rules.json and writes:
- cleaned_data.csv (or workorder-specified filename)
- cleaned_audit_rows.csv (1-to-1 partition accounting for every raw_row_id)
- quarantine.csv (quarantined rows with reason codes)
- conflicts.csv (primary-key conflict groups for adjudication)
- change_log.jsonl & change_log.csv (cell/row/header/storage audit log)
- unit_mapping.json (all unit normalizations, exact Decimal conversions, round-trip checks)
- duplicate_groups.json (exact duplicates, consistent near-duplicates, PK conflicts)
- cell_audit_summary.json (semantic missingness & QC breakdown per column and per metric)
- cleaning_rules.json (exact rule snapshot executed)
- run_manifest.json (SHA-256 provenance, counts, deterministic re-run metadata)
"""

from __future__ import annotations

import argparse
import json
import math
import re
import statistics
import sys
import unicodedata
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation, localcontext
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

from __init__ import SKILL_NAME, SKILL_VERSION
from encoding_io import (
    load_table,
    read_yaml_or_json,
    sha256_file,
    write_csv_utf8,
    write_json_utf8,
    write_jsonl_utf8,
)
from rule_compiler import (
    DEFAULT_GLOBAL_SENTINELS,
    normalize_composite_split,
    normalize_cross_check,
    validate_rules,
)
from units import canonicalize_unit, convert_value, format_decimal_clean

_UNICODE_MINUS_CHARS = ("\u2212", "\u2013", "\u2014", "\uff0d")
_ZW_CHARS_RE = re.compile(r"[\u200b\u200c\u200d\ufeff\u00ad]")
# Lancet / UK-journal raised decimal middle dot between digits (e.g. 1·59 -> 1.59),
# guarded against scientific multiplication like 1.2·10^-3 and never matching unit dots like mA·cm⁻².
_MIDDLE_DOT_DECIMAL_RE = re.compile(
    r"(?<=\d)[\u00b7\u22c5\u2027\u30fb](?=\d)(?!10(?:\^|[⁰¹²³⁴⁵⁶⁷⁸⁹⁻]|[-+]\d))"
)


def _normalize_middle_dot_decimal(text: str) -> Tuple[str, bool]:
    if not text or not any(ch in text for ch in ("\u00b7", "\u22c5", "\u2027", "\u30fb")):
        return text, False
    out, n = _MIDDLE_DOT_DECIMAL_RE.subn(".", text)
    return out, n > 0

_CENSOR_LEFT_RE = re.compile(
    r"^(<=|≤|<)\s*([-+]?(?:\d+(?:,\d{3})*(?:\.\d+)?|\.\d+)(?:[eE][-+]?\d+)?)\s*(.*)$"
)
_CENSOR_RIGHT_RE = re.compile(
    r"^(>=|≥|>)\s*([-+]?(?:\d+(?:,\d{3})*(?:\.\d+)?|\.\d+)(?:[eE][-+]?\d+)?)\s*(.*)$"
)
_CENSOR_TOKEN_LEFT_RE = re.compile(
    r"^(?:<\s*(?:LOD|LOQ|LLQ|DL)|BDL|BLQ|below\s+(?:LOD|LOQ|DL))\s*[\(\[:=]\s*([-+]?(?:\d+(?:,\d{3})*(?:\.\d+)?|\.\d+)(?:[eE][-+]?\d+)?)\s*([^\)\]]*?)\s*[\)\]]?\s*$",
    re.IGNORECASE,
)
_CENSOR_TOKEN_RIGHT_RE = re.compile(
    r"^(?:>\s*(?:ULQ|ULOQ)|above\s+(?:ULQ|ULOQ))\s*[\(\[:=]\s*([-+]?(?:\d+(?:,\d{3})*(?:\.\d+)?|\.\d+)(?:[eE][-+]?\d+)?)\s*([^\)\]]*?)\s*[\)\]]?\s*$",
    re.IGNORECASE,
)
_SCI_NOTATION_RE = re.compile(
    r"^([-+]?\d+(?:\.\d+)?)\s*(?:×|x|X|\*)\s*10\s*(?:\^)?\s*([-+]?\d+|[⁰¹²³⁴⁵⁶⁷⁸⁹⁻]+)\s*(.*)$"
)
_COMPOSITE_PM_RE = re.compile(
    r"^\s*([-+−]?(?:\d+(?:,\d{3})*(?:\.\d+)?|\.\d+)(?:[eE][-+]?\d+)?)\s*(?:±|\+/-)\s*([-+−]?(?:\d+(?:,\d{3})*(?:\.\d+)?|\.\d+)(?:[eE][-+]?\d+)?)\s*$"
)
_COMPOSITE_PAREN_RE = re.compile(
    r"^\s*([-+−]?(?:\d+(?:,\d{3})*(?:\.\d+)?|\.\d+)(?:[eE][-+]?\d+)?)\s*\(\s*([-+−]?(?:\d+(?:,\d{3})*(?:\.\d+)?|\.\d+)(?:[eE][-+]?\d+)?)\s*\)\s*$"
)
_FOOTNOTE_SUFFIX_RE = re.compile(
    r"^([-+]?(?:\d+(?:,\d{3})*(?:\.\d+)?|\.\d+)(?:[eE][-+]?\d+)?)([*†‡§#]+|[ᵃᵇᶜᵈᵉ]+|[a-e])$"
)
_HEADER_UNIT_RE = re.compile(r"^(.+?)\s*[\(\[]\s*([^\)\]]+?)\s*[\)\]]\s*$")

_SUP_DIGITS = str.maketrans("⁰¹²³⁴⁵⁶⁷⁸⁹⁻", "0123456789-")

_SUSPECTED_UNDECLARED_SENTINELS = {
    Decimal("-999"),
    Decimal("-9999"),
    Decimal("-99999"),
    Decimal("9999"),
    Decimal("99999"),
    Decimal("-888"),
    Decimal("8888"),
}


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _normalize_fullwidth_ascii(s: str) -> Tuple[str, bool]:
    changed = False
    chars: List[str] = []
    for ch in s:
        o = ord(ch)
        if 0xFF01 <= o <= 0xFF5E:
            chars.append(chr(o - 0xFEE0))
            changed = True
        elif o == 0x3000:
            chars.append(" ")
            changed = True
        else:
            chars.append(ch)
    return "".join(chars), changed


def _clean_text_hygiene(raw: str, collapse_spaces: bool = False) -> Tuple[str, List[str]]:
    reasons: List[str] = []
    s = raw
    if _ZW_CHARS_RE.search(s):
        s = _ZW_CHARS_RE.sub("", s)
        reasons.append("stripped_zero_width_chars")
    if "\u00a0" in s:
        s = s.replace("\u00a0", " ")
        reasons.append("nbsp_to_space")
    s2, fw_changed = _normalize_fullwidth_ascii(s)
    if fw_changed:
        s = s2
        reasons.append("fullwidth_to_ascii")
    s_trim = s.strip()
    if s_trim != s:
        s = s_trim
        reasons.append("trimmed_whitespace")
    if collapse_spaces and "  " in s:
        s_col = re.sub(r"\s+", " ", s)
        if s_col != s:
            s = s_col
            reasons.append("collapsed_spaces")
    return s, reasons


def _parse_numeric_decimal(
    text: str,
    decimal_mark: str = ".",
) -> Tuple[Optional[Decimal], Optional[str], Optional[str], List[str]]:
    """Parse cleaned scalar string into (Decimal, embedded_unit, parse_issue, notes).

    Handles ASCII/Unicode minus, scientific notation (1.2×10^-3), thousands commas,
    optional decimal comma (only when decimal_mark == ','), and embedded trailing units.
    """
    notes: List[str] = []
    s = text.strip()
    if not s:
        return None, None, "blank", notes

    # Normalize Unicode minus sign preceding a digit or dot.
    for um in _UNICODE_MINUS_CHARS:
        if s.startswith(um) and len(s) > 1 and (s[1].isdigit() or s[1] == "."):
            s = "-" + s[1:]
            notes.append("unicode_minus_normalized")
            break

    # Normalize Lancet/journal middle-dot decimals between digits (e.g. 1·59 -> 1.59).
    s_md, md_changed = _normalize_middle_dot_decimal(s)
    if md_changed:
        s = s_md
        notes.append("middle_dot_decimal_normalized")

    # Check scientific notation variants like "1.23 × 10^-4" or "1.23×10⁻⁴".
    m_sci = _SCI_NOTATION_RE.match(s)
    if m_sci:
        mantissa = m_sci.group(1)
        exp_raw = m_sci.group(2).translate(_SUP_DIGITS)
        tail = m_sci.group(3).strip()
        try:
            d = Decimal(f"{mantissa}E{exp_raw}")
            notes.append("scientific_notation_parsed")
            return d, (tail or None), None, notes
        except InvalidOperation:
            pass

    # Separate numeric prefix from potential embedded trailing unit (e.g. "45.2%", "12.5 mg/L").
    # Guard against composite strings like "12.3 ± 1.4".
    if _COMPOSITE_PM_RE.match(s):
        return None, None, "composite_mean_pm_sd_unsplit", notes
    if _COMPOSITE_PAREN_RE.match(s):
        return None, None, "composite_paren_value_unsplit", notes

    # Split numeric body and optional trailing unit.
    m_num_unit = re.match(
        r"^([-+]?(?:\d[\d,\s.]*|\.\d+)(?:[eE][-+]?\d+)?)\s*(.*)$",
        s,
    )
    if not m_num_unit:
        return None, None, "unparseable_numeric", notes

    num_part = m_num_unit.group(1).strip()
    unit_part = m_num_unit.group(2).strip() or None

    # Reject stray internal spaces inside number unless thousands-grouped? Be conservative.
    if " " in num_part:
        return None, None, "unparseable_numeric_internal_space", notes

    # Handle thousands separators vs decimal comma conservatively.
    if decimal_mark == ",":
        if "." in num_part and "," in num_part:
            # EU thousands "." + decimal "," e.g. 1.234,56
            if re.match(r"^[-+]?\d{1,3}(?:\.\d{3})+,\d+$", num_part):
                num_part = num_part.replace(".", "").replace(",", ".")
                notes.append("eu_thousands_and_decimal_comma_parsed")
            else:
                return None, None, "ambiguous_number_separators", notes
        elif "," in num_part:
            if num_part.count(",") == 1:
                num_part = num_part.replace(",", ".")
                notes.append("decimal_comma_normalized")
            else:
                return None, None, "ambiguous_multiple_commas", notes
    else:
        # Standard decimal_mark == "."
        if "," in num_part:
            if re.match(r"^[-+]?\d{1,3}(?:,\d{3})+(?:\.\d+)?$", num_part):
                num_part = num_part.replace(",", "")
                notes.append("thousands_comma_stripped")
            elif re.match(r"^[-+]?\d+,\d{1,2}$", num_part):
                return None, None, "ambiguous_decimal_comma", notes
            else:
                return None, None, "malformed_comma_number", notes

    try:
        d = Decimal(num_part)
        if not d.is_finite():
            return None, None, "non_finite_decimal", notes
        return d, unit_part, None, notes
    except InvalidOperation:
        return None, None, "unparseable_numeric", notes


def _parse_date_value(
    text: str,
    dtype: str,
    date_format: Optional[str] = None,
) -> Tuple[Optional[str], Optional[str], Optional[str]]:
    """Parse date/datetime strictly without guessing ambiguous MM/DD vs DD/MM."""
    s = text.strip()
    if not s:
        return "", None, None

    if date_format:
        try:
            dt = datetime.strptime(s, date_format)
            out = dt.strftime("%Y-%m-%dT%H:%M:%S") if dtype == "datetime" else dt.strftime("%Y-%m-%d")
            return out, None, "parsed_configured_date_format"
        except ValueError:
            return None, "date_format_mismatch", None

    # ISO-8601 date or datetime.
    m_iso_dt = re.match(
        r"^(\d{4})[-/.](\d{1,2})[-/.](\d{1,2})(?:[T\s](\d{1,2}):(\d{2})(?::(\d{2}))?(Z|[+-]\d{2}:?\d{2})?)?$",
        s,
    )
    if m_iso_dt:
        y, mo, da = int(m_iso_dt.group(1)), int(m_iso_dt.group(2)), int(m_iso_dt.group(3))
        try:
            if m_iso_dt.group(4) is not None:
                hh, mm = int(m_iso_dt.group(4)), int(m_iso_dt.group(5))
                ss = int(m_iso_dt.group(6) or "0")
                tz_str = m_iso_dt.group(7)
                dt = datetime(y, mo, da, hh, mm, ss)
                if tz_str and tz_str != "Z":
                    tz_clean = tz_str.replace(":", "")
                    sign = 1 if tz_clean[0] == "+" else -1
                    off = timedelta(hours=int(tz_clean[1:3]), minutes=int(tz_clean[3:5]))
                    dt_utc = dt - sign * off
                    out = dt_utc.strftime("%Y-%m-%dT%H:%M:%SZ")
                elif tz_str == "Z":
                    out = dt.strftime("%Y-%m-%dT%H:%M:%SZ")
                else:
                    out = dt.strftime("%Y-%m-%dT%H:%M:%S") if dtype == "datetime" else dt.strftime("%Y-%m-%d")
                return out, None, "normalized_iso_datetime"
            else:
                dt = datetime(y, mo, da)
                return dt.strftime("%Y-%m-%d"), None, "normalized_iso_date"
        except ValueError:
            return None, "invalid_calendar_date", None

    # Detect ambiguous slash/dash DD/MM/YYYY vs MM/DD/YYYY.
    m_amb = re.match(r"^(\d{1,2})[-/.](\d{1,2})[-/.](\d{4})$", s)
    if m_amb:
        p1, p2, yr = int(m_amb.group(1)), int(m_amb.group(2)), int(m_amb.group(3))
        if p1 <= 12 and p2 <= 12 and p1 != p2:
            return None, "ambiguous_date_format", None
        try:
            if p1 > 12:
                dt = datetime(yr, p2, p1)
                return dt.strftime("%Y-%m-%d"), None, "unambiguous_dmy_parsed"
            elif p2 > 12:
                dt = datetime(yr, p1, p2)
                return dt.strftime("%Y-%m-%d"), None, "unambiguous_mdy_parsed"
            else:
                dt = datetime(yr, p1, p2)
                return dt.strftime("%Y-%m-%d"), None, "unambiguous_equal_md_parsed"
        except ValueError:
            return None, "invalid_calendar_date", None

    # Named month e.g. "12 Jan 2024" or "Jan 12, 2024".
    for fmt in ("%d %b %Y", "%b %d, %Y", "%B %d, %Y", "%d %B %Y"):
        try:
            dt = datetime.strptime(s, fmt)
            return dt.strftime("%Y-%m-%d"), None, f"parsed_named_month({fmt})"
        except ValueError:
            continue

    return None, "unparseable_date", None


def _normalize_pk_component(val: str, pk_norm: Dict[str, Any]) -> str:
    s = val
    if pk_norm.get("nfkc", True):
        s = unicodedata.normalize("NFKC", s)
    if pk_norm.get("trim", True):
        s = s.strip()
    if pk_norm.get("collapse_spaces", True):
        s = re.sub(r"\s+", " ", s)
    if pk_norm.get("case_fold", False):
        s = s.casefold()
    return s


def _compute_quantile(sorted_vals: List[float], q: float) -> float:
    n = len(sorted_vals)
    if n == 1:
        return sorted_vals[0]
    pos = (n - 1) * q
    lo = int(math.floor(pos))
    hi = int(math.ceil(pos))
    if lo == hi:
        return sorted_vals[lo]
    return sorted_vals[lo] + (sorted_vals[hi] - sorted_vals[lo]) * (pos - lo)


def _compute_advisory_outliers(values_by_row: List[Tuple[int, Decimal]]) -> Dict[int, Dict[str, Any]]:
    """Compute strictly advisory Tukey IQR and MAD Modified Z-score flags."""
    if len(values_by_row) < 2:
        return {}
    floats = [float(v) for _, v in values_by_row]
    sorted_f = sorted(floats)
    q1 = _compute_quantile(sorted_f, 0.25)
    q3 = _compute_quantile(sorted_f, 0.75)
    iqr = q3 - q1
    iqr_lo = q1 - 1.5 * iqr
    iqr_hi = q3 + 1.5 * iqr
    med = statistics.median(sorted_f)
    abs_devs = sorted(abs(x - med) for x in sorted_f)
    mad = statistics.median(abs_devs)

    flagged: Dict[int, Dict[str, Any]] = {}
    for row_id, dec_v in values_by_row:
        fv = float(dec_v)
        reasons = []
        mod_z = None
        if iqr > 0 and (fv < iqr_lo or fv > iqr_hi):
            reasons.append(f"tukey_iqr_1.5(range=[{iqr_lo:.4g},{iqr_hi:.4g}])")
        if mad > 0:
            mod_z = 0.6745 * (fv - med) / mad
            if abs(mod_z) > 3.5:
                reasons.append(f"mad_mod_z={mod_z:.2f}(|z|>3.5)")
        if reasons:
            flagged[row_id] = {
                "value": format_decimal_clean(dec_v),
                "reasons": reasons,
                "median": round(med, 6),
                "iqr": round(iqr, 6),
                "mad": round(mad, 6),
                "mod_z": round(mod_z, 3) if mod_z is not None else None,
            }
    return flagged


def _values_consistent(a: str, b: str, is_numeric: bool, rel_tol: float) -> bool:
    if a == "" or b == "":
        return True
    if a == b:
        return True
    if is_numeric:
        try:
            da, db = Decimal(a), Decimal(b)
            diff = abs(da - db)
            scale = max(abs(da), abs(db), Decimal("1"))
            return float(diff) <= max(1e-12, rel_tol * float(scale))
        except InvalidOperation:
            return False
    return False


def execute_cleaning(rules: Dict[str, Any], out_dir: Path, work_dir: Optional[Path] = None) -> Dict[str, Any]:
    """Execute declarative cleaning rules deterministically and write all output artifacts."""
    val = validate_rules(rules)
    if not val["valid"]:
        raise ValueError("Invalid cleaning_rules.json: " + "; ".join(val["errors"]))

    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    if work_dir:
        Path(work_dir).mkdir(parents=True, exist_ok=True)

    io_opt = rules.get("io_options", {})
    guard = rules.get("guardrails", {})
    sentinels_cfg = rules.get("sentinels", DEFAULT_GLOBAL_SENTINELS)
    columns_cfg: Dict[str, Dict[str, Any]] = rules.get("columns", {})
    metrics_cfg: Dict[str, Dict[str, Any]] = rules.get("metrics", {})
    long_schema = rules.get("long_schema", {})
    dedup_cfg = rules.get("deduplication", {})
    custom_unit_factors = rules.get("custom_unit_factors", [])
    composite_splits = [normalize_composite_split(x) for x in (rules.get("composite_splits") or [])]
    cross_checks = [normalize_cross_check(x) for x in (rules.get("cross_checks") or [])]

    # Build canonical column alias lookup.
    alias_to_canon: Dict[str, str] = {}
    for cname, cspec in columns_cfg.items():
        alias_to_canon[cname.strip().lower()] = cname
        for a in cspec.get("aliases", []):
            alias_to_canon[str(a).strip().lower()] = cname

    # Build canonical metric alias lookup.
    metric_alias_to_canon: Dict[str, str] = {}
    for mname, mspec in metrics_cfg.items():
        metric_alias_to_canon[mname.strip().lower()] = mname
        for a in mspec.get("aliases", []):
            metric_alias_to_canon[str(a).strip().lower()] = mname

    # Build sentinel lookup sets (case-insensitive for text tokens).
    nd_set = {s.strip().lower() for s in sentinels_cfg.get("not_detected", DEFAULT_GLOBAL_SENTINELS["not_detected"])}
    blod_set = {s.strip().lower() for s in sentinels_cfg.get("below_lod_tokens", DEFAULT_GLOBAL_SENTINELS["below_lod_tokens"])}
    miss_exp_set = {s.strip().lower() for s in sentinels_cfg.get("missing_explicit", DEFAULT_GLOBAL_SENTINELS["missing_explicit"])}
    excel_err_set = {s.strip().lower() for s in sentinels_cfg.get("excel_errors", DEFAULT_GLOBAL_SENTINELS["excel_errors"])}
    global_num_sentinels: List[Decimal] = []
    for tok in sentinels_cfg.get("numeric_sentinels", []):
        try:
            global_num_sentinels.append(Decimal(str(tok).strip()))
        except InvalidOperation:
            miss_exp_set.add(str(tok).strip().lower())

    change_log: List[Dict[str, Any]] = []
    unit_mappings: List[Dict[str, Any]] = []
    manual_review_queue: List[Dict[str, Any]] = []
    input_manifests: List[Dict[str, Any]] = []
    storage_diagnostics: List[Dict[str, Any]] = []
    header_mappings_all: List[Dict[str, Any]] = []

    def log_event(
        *,
        raw_row_id: Optional[int],
        source_line_number: Optional[int],
        source_table: str,
        column: Optional[str],
        stage: str,
        rule_id: str,
        action: str,
        raw_value: Optional[str],
        before_value: Optional[str],
        after_value: Optional[str],
        rationale: str,
        extra: Optional[Dict[str, Any]] = None,
    ) -> None:
        rec: Dict[str, Any] = {
            "event_id": len(change_log) + 1,
            "source_table": source_table,
            "raw_row_id": raw_row_id,
            "source_line_number": source_line_number,
            "column": column,
            "stage": stage,
            "rule_id": rule_id,
            "action": action,
            "raw_value": raw_value,
            "before_value": before_value,
            "after_value": after_value,
            "rationale": rationale,
        }
        if extra:
            rec.update(extra)
        change_log.append(rec)

    # Phase 1 & 2: Load all configured input tables & map headers canonically.
    all_rows: List[Dict[str, Any]] = []
    canonical_headers_ordered: List[str] = []
    header_embedded_units: Dict[str, str] = {}
    global_row_counter = 0

    for inp in rules["inputs"]:
        table_id = str(inp.get("table_id", "primary"))
        tpath = Path(str(inp["path"]))
        loaded = load_table(
            tpath,
            sheet=inp.get("sheet"),
            delimiter=inp.get("delimiter"),
            encoding=inp.get("encoding"),
            repair_mojibake=bool(io_opt.get("repair_mojibake", True)),
            skip_preamble=bool(io_opt.get("skip_preamble", True)),
            detect_footers=bool(io_opt.get("detect_footers", True)),
            sqlite_table=inp.get("sqlite_table"),
        )

        input_manifests.append(
            {
                "table_id": table_id,
                "path": str(tpath),
                "sheet": loaded["encoding_info"].get("sheet_used") if loaded["format"] in ("xlsx", "xlsm") else inp.get("sheet"),
                "sha256": loaded["file_sha256"],
                "size_bytes": loaded["file_size_bytes"],
                "format": loaded["format"],
                "empty_status": loaded["empty_status"],
                "raw_data_row_count": loaded["raw_data_row_count"],
            }
        )
        storage_diagnostics.append(
            {
                "table_id": table_id,
                "source_path": str(tpath),
                "encoding_info": loaded["encoding_info"],
                "delimiter_info": loaded["delimiter_info"],
                "line_endings": loaded["line_endings"],
                "preamble_lines": loaded["preamble_lines"],
                "footer_lines": loaded["footer_lines"],
                "ragged_rows": loaded["ragged_rows"],
                "header_issues": loaded["header_issues"],
                "mojibake_repair_count": len(loaded["mojibake_repairs"]),
                "mojibake_repairs_sample": loaded["mojibake_repairs"][:50],
                "storage_faults": loaded["storage_faults"],
            }
        )

        for pre in loaded["preamble_lines"]:
            log_event(
                raw_row_id=None,
                source_line_number=pre["line_number"],
                source_table=table_id,
                column=None,
                stage="storage_framing",
                rule_id="io_options.skip_preamble",
                action="preamble_separated",
                raw_value=pre["text"],
                before_value=pre["text"],
                after_value="",
                rationale="Non-data preamble/title/comment line separated before header.",
            )
        for ft in loaded["footer_lines"]:
            log_event(
                raw_row_id=None,
                source_line_number=ft["line_number"],
                source_table=table_id,
                column=None,
                stage="storage_framing",
                rule_id="io_options.detect_footers",
                action="footer_separated",
                raw_value=ft["text"],
                before_value=ft["text"],
                after_value="",
                rationale="Trailing footnote/legend line separated below table data.",
            )

        # Map headers -> canonical column names.
        raw_to_canon: Dict[str, str] = {}
        seen_canon_in_table = set()
        for raw_h in loaded["headers"]:
            h_hyg, _ = _clean_text_hygiene(raw_h, collapse_spaces=True)
            hl = h_hyg.lower()
            embedded_u = None
            if hl in alias_to_canon:
                canon_h = alias_to_canon[hl]
            else:
                # Try stripping header-embedded unit e.g. "conc (mg/L)".
                m_hu = _HEADER_UNIT_RE.match(h_hyg)
                if m_hu:
                    base_name = m_hu.group(1).strip()
                    embedded_u = m_hu.group(2).strip()
                    if base_name.lower() in alias_to_canon:
                        canon_h = alias_to_canon[base_name.lower()]
                    elif h_hyg.lower() in alias_to_canon:
                        canon_h = alias_to_canon[h_hyg.lower()]
                    else:
                        canon_h = h_hyg
                else:
                    canon_h = h_hyg

            if canon_h in seen_canon_in_table:
                canon_h = f"{canon_h}__collision"
            seen_canon_in_table.add(canon_h)
            raw_to_canon[raw_h] = canon_h
            if embedded_u and canon_h not in header_embedded_units:
                header_embedded_units[canon_h] = embedded_u

            if canon_h not in canonical_headers_ordered:
                canonical_headers_ordered.append(canon_h)
            if canon_h not in columns_cfg:
                columns_cfg[canon_h] = {
                    "canonical_name": canon_h,
                    "aliases": [],
                    "dtype": "string",
                    "nullable": True,
                    "allow_zero": True,
                    "on_qc_fail": "flag_only",
                    "on_invalid": "null_and_flag",
                    "imputation_policy": "forbid",
                }

            header_mappings_all.append(
                {
                    "table_id": table_id,
                    "raw_header": raw_h,
                    "canonical_header": canon_h,
                    "header_embedded_unit": embedded_u,
                }
            )
            if raw_h != canon_h:
                log_event(
                    raw_row_id=None,
                    source_line_number=None,
                    source_table=table_id,
                    column=canon_h,
                    stage="header_canonicalization",
                    rule_id=f"dictionary:header:{canon_h}",
                    action="header_renamed",
                    raw_value=raw_h,
                    before_value=raw_h,
                    after_value=canon_h,
                    rationale="Mapped raw header to canonical dictionary column name.",
                )

        # Normalize rows into unified row objects with immutable raw_row_id.
        for r in loaded["rows"]:
            global_row_counter += 1
            raw_by_canon: Dict[str, str] = {}
            cells_by_canon: Dict[str, str] = {}
            for raw_h, canon_h in raw_to_canon.items():
                raw_v = r["raw_cells"].get(raw_h, "")
                rep_v = r["cells"].get(raw_h, "")
                raw_by_canon[canon_h] = raw_v
                cells_by_canon[canon_h] = rep_v
                if raw_v != rep_v:
                    log_event(
                        raw_row_id=global_row_counter,
                        source_line_number=r["source_line_number"],
                        source_table=table_id,
                        column=canon_h,
                        stage="encoding_repair",
                        rule_id="io_options.repair_mojibake",
                        action="mojibake_repaired",
                        raw_value=raw_v,
                        before_value=raw_v,
                        after_value=rep_v,
                        rationale="Repaired double-encoded UTF-8 mojibake sequence.",
                    )

            row_flags: List[str] = list(r["storage_faults"])
            if "ragged_overflow" in r["storage_faults"]:
                manual_review_queue.append(
                    {
                        "raw_row_id": global_row_counter,
                        "source_table": table_id,
                        "source_line_number": r["source_line_number"],
                        "column": None,
                        "issue": "ragged_overflow",
                        "detail": f"Extra unmapped overflow cells: {r['overflow_cells']}",
                    }
                )
            all_rows.append(
                {
                    "raw_row_id": global_row_counter,
                    "source_table": table_id,
                    "source_line_number": r["source_line_number"],
                    "raw_cells": raw_by_canon,
                    "cells": cells_by_canon,
                    "parsed_decimals": {},
                    "cell_status": {},
                    "censor_meta": {},
                    "flags": row_flags,
                    "disposition": "kept",
                    "survivor_raw_row_id": global_row_counter,
                    "quarantine_reasons": [],
                    "overflow_cells": r["overflow_cells"],
                    "has_storage_fault": bool(r["storage_faults"]),
                    "canonical_unit_matched": True,
                }
            )

    # Register any target columns created by composite_splits.
    for split_rule in composite_splits:
        for tcol in (split_rule.get("primary_target"), split_rule.get("secondary_target")):
            if tcol and tcol not in canonical_headers_ordered:
                canonical_headers_ordered.append(str(tcol))
                columns_cfg.setdefault(
                    str(tcol),
                    {
                        "canonical_name": str(tcol),
                        "aliases": [],
                        "dtype": "decimal",
                        "nullable": True,
                        "allow_zero": True,
                        "on_qc_fail": "flag_only",
                        "on_invalid": "null_and_flag",
                        "imputation_policy": "forbid",
                    },
                )

    # Ensure every row has keys for all canonical columns.
    for row in all_rows:
        for col in canonical_headers_ordered:
            row["raw_cells"].setdefault(col, "")
            row["cells"].setdefault(col, "")

    # Optional quarantine of ragged_overflow if explicitly requested.
    if io_opt.get("quarantine_ragged_overflow", False):
        for row in all_rows:
            if "ragged_overflow" in row["flags"]:
                row["disposition"] = "quarantined"
                row["quarantine_reasons"].append("ragged_overflow")
                log_event(
                    raw_row_id=row["raw_row_id"],
                    source_line_number=row["source_line_number"],
                    source_table=row["source_table"],
                    column=None,
                    stage="storage_framing",
                    rule_id="io_options.quarantine_ragged_overflow",
                    action="row_quarantined",
                    raw_value=str(row["overflow_cells"]),
                    before_value=None,
                    after_value=None,
                    rationale="Row had extra columns beyond header width; quarantined per workorder.",
                )

    # Phase 2.5: Execute explicit composite_splits (e.g., "12.3 ± 1.4" -> mean & sd) if ordered.
    for split_rule in composite_splits:
        src_col = split_rule.get("source_column")
        p_col = split_rule.get("primary_target")
        s_col = split_rule.get("secondary_target")
        pat = split_rule.get("pattern", "pm")
        if not src_col or not p_col or not s_col or src_col not in canonical_headers_ordered:
            continue
        for row in all_rows:
            if row["disposition"] != "kept":
                continue
            val_s, _ = _clean_text_hygiene(row["cells"].get(src_col, ""))
            val_s, _ = _normalize_middle_dot_decimal(val_s)
            if pat == "pm":
                m = _COMPOSITE_PM_RE.match(val_s)
            elif pat == "paren":
                m = _COMPOSITE_PAREN_RE.match(val_s)
            else:
                m = _COMPOSITE_PM_RE.match(val_s) or _COMPOSITE_PAREN_RE.match(val_s)
            if m:
                v1 = m.group(1).replace("\u2212", "-")
                v2 = m.group(2).replace("\u2212", "-")
                row["cells"][p_col] = v1
                row["cells"][s_col] = v2
                for tgt_c, tgt_v in ((p_col, v1), (s_col, v2)):
                    log_event(
                        raw_row_id=row["raw_row_id"],
                        source_line_number=row["source_line_number"],
                        source_table=row["source_table"],
                        column=tgt_c,
                        stage="format_normalization",
                        rule_id=f"composite_split:{src_col}->{p_col},{s_col}",
                        action="composite_split",
                        raw_value=row["raw_cells"].get(src_col, ""),
                        before_value=row["raw_cells"].get(tgt_c, ""),
                        after_value=tgt_v,
                        rationale=f"Derived from composite column '{src_col}' ({val_s}) per explicit workorder rule.",
                    )

    # Phase 3, 4 & 5: Cell-level hygiene, missingness classification, typing, and unit conversion.
    metric_col = long_schema.get("metric_column")
    value_col = long_schema.get("value_column")
    unit_col = long_schema.get("unit_column")

    # Normalize metric column aliases first so per-metric rules match cleanly!
    if metric_col and metric_col in canonical_headers_ordered:
        for row in all_rows:
            if row["disposition"] != "kept":
                continue
            raw_m = row["cells"].get(metric_col, "")
            clean_m, m_reasons = _clean_text_hygiene(raw_m, collapse_spaces=True)
            canon_m = metric_alias_to_canon.get(clean_m.lower(), clean_m)
            if canon_m != raw_m:
                row["cells"][metric_col] = canon_m
                log_event(
                    raw_row_id=row["raw_row_id"],
                    source_line_number=row["source_line_number"],
                    source_table=row["source_table"],
                    column=metric_col,
                    stage="format_normalization",
                    rule_id=f"metric_alias:{canon_m}",
                    action="metric_name_canonicalized",
                    raw_value=row["raw_cells"].get(metric_col, ""),
                    before_value=raw_m,
                    after_value=canon_m,
                    rationale="Normalized metric name spelling/alias per per-metric rules (" + (",".join(m_reasons) or "alias") + ").",
                )

    # Normalize unit column spellings first (recording original unit string before conversion).
    row_raw_units: Dict[int, str] = {}
    if unit_col and unit_col in canonical_headers_ordered:
        for row in all_rows:
            if row["disposition"] != "kept":
                continue
            u_before = row["cells"].get(unit_col, "")
            row_raw_units[row["raw_row_id"]] = u_before
            u_info = canonicalize_unit(u_before)
            if u_info["canonical"] != u_before:
                row["cells"][unit_col] = u_info["canonical"]
                log_event(
                    raw_row_id=row["raw_row_id"],
                    source_line_number=row["source_line_number"],
                    source_table=row["source_table"],
                    column=unit_col,
                    stage="unit_normalization",
                    rule_id=f"unit_canonicalize:{unit_col}",
                    action="unit_spelling_normalized",
                    raw_value=row["raw_cells"].get(unit_col, ""),
                    before_value=u_before,
                    after_value=u_info["canonical"],
                    rationale=f"Canonicalized unit spelling ({u_info['reason']}).",
                )

    # Main per-cell processing loop.
    for row in all_rows:
        if row["disposition"] != "kept":
            continue
        rid = row["raw_row_id"]
        ln = row["source_line_number"]
        tid = row["source_table"]

        # Resolve per-metric rule if in long layout.
        row_metric_name: Optional[str] = row["cells"].get(metric_col) if (metric_col and metric_col in row["cells"]) else None
        row_metric_spec: Optional[Dict[str, Any]] = metrics_cfg.get(row_metric_name) if row_metric_name else None

        for col in canonical_headers_ordered:
            cspec = columns_cfg.get(col, {"dtype": "string"})
            dtype = cspec.get("dtype", "string")
            is_long_value_col = bool(value_col and col == value_col and row_metric_spec is not None)
            if is_long_value_col and dtype == "string":
                dtype = "decimal"

            # Already handled unit_col spelling above; skip re-processing unit_col as string unless needed.
            if unit_col and col == unit_col:
                row["cell_status"][col] = "missing_blank" if row["cells"][col] == "" else "valid"
                continue
            if metric_col and col == metric_col:
                row["cell_status"][col] = "missing_blank" if row["cells"][col] == "" else "valid"
                continue

            cur_val = row["cells"].get(col, "")
            orig_raw = row["raw_cells"].get(col, "")

            # ID columns: preserve leading zeros & string form strictly!
            if dtype == "id":
                cleaned_id, id_reasons = _clean_text_hygiene(cur_val, collapse_spaces=True)
                if cleaned_id != cur_val:
                    row["cells"][col] = cleaned_id
                    log_event(
                        raw_row_id=rid,
                        source_line_number=ln,
                        source_table=tid,
                        column=col,
                        stage="format_normalization",
                        rule_id=f"column:{col}:id_hygiene",
                        action="text_hygiene",
                        raw_value=orig_raw,
                        before_value=cur_val,
                        after_value=cleaned_id,
                        rationale="Cleaned whitespace/invisible chars on ID while preserving leading zeros (" + ",".join(id_reasons) + ").",
                    )
                row["cell_status"][col] = "missing_blank" if cleaned_id == "" else "valid"
                continue

            # Date / Datetime columns.
            if dtype in ("date", "datetime"):
                cleaned_txt, _ = _clean_text_hygiene(cur_val, collapse_spaces=True)
                low_t = cleaned_txt.lower()
                if cleaned_txt == "":
                    if cur_val != "":
                        row["cells"][col] = ""
                        log_event(
                            raw_row_id=rid,
                            source_line_number=ln,
                            source_table=tid,
                            column=col,
                            stage="missing_classification",
                            rule_id=f"column:{col}:blank",
                            action="whitespace_to_null",
                            raw_value=orig_raw,
                            before_value=cur_val,
                            after_value="",
                            rationale="Whitespace-only date cell normalized to null.",
                        )
                    row["cell_status"][col] = "missing_blank"
                elif low_t in excel_err_set:
                    row["cells"][col] = ""
                    row["cell_status"][col] = "invalid_excel_error"
                    row["flags"].append(f"{col}:invalid_excel_error")
                    log_event(
                        raw_row_id=rid,
                        source_line_number=ln,
                        source_table=tid,
                        column=col,
                        stage="missing_classification",
                        rule_id=f"column:{col}:excel_error",
                        action="invalid_excel_error_to_null",
                        raw_value=orig_raw,
                        before_value=cur_val,
                        after_value="",
                        rationale="Excel error token converted to null without imputation.",
                    )
                elif low_t in miss_exp_set:
                    row["cells"][col] = ""
                    row["cell_status"][col] = "missing_explicit"
                    log_event(
                        raw_row_id=rid,
                        source_line_number=ln,
                        source_table=tid,
                        column=col,
                        stage="missing_classification",
                        rule_id=f"column:{col}:missing_explicit",
                        action="missing_token_to_null",
                        raw_value=orig_raw,
                        before_value=cur_val,
                        after_value="",
                        rationale="Explicit missing-value token normalized to null.",
                    )
                else:
                    iso_val, err_code, parse_note = _parse_date_value(
                        cleaned_txt, dtype=dtype, date_format=cspec.get("date_format")
                    )
                    if err_code:
                        row["cell_status"][col] = "invalid_parse"
                        row["flags"].append(f"{col}:{err_code}")
                        manual_review_queue.append(
                            {
                                "raw_row_id": rid,
                                "source_table": tid,
                                "source_line_number": ln,
                                "column": col,
                                "issue": err_code,
                                "raw_value": orig_raw,
                                "detail": "Date could not be parsed unambiguously without explicit date_format.",
                            }
                        )
                        if cspec.get("on_invalid", "null_and_flag") == "null_and_flag":
                            row["cells"][col] = ""
                            log_event(
                                raw_row_id=rid,
                                source_line_number=ln,
                                source_table=tid,
                                column=col,
                                stage="format_normalization",
                                rule_id=f"column:{col}:{err_code}",
                                action="invalid_date_to_null",
                                raw_value=orig_raw,
                                before_value=cur_val,
                                after_value="",
                                rationale=f"Unparseable/ambiguous date ({err_code}) nulled and queued for review.",
                            )
                        elif cspec.get("on_invalid") == "quarantine":
                            row["disposition"] = "quarantined"
                            row["quarantine_reasons"].append(f"{col}:{err_code}")
                    else:
                        row["cell_status"][col] = "valid"
                        if iso_val != cur_val:
                            row["cells"][col] = iso_val or ""
                            log_event(
                                raw_row_id=rid,
                                source_line_number=ln,
                                source_table=tid,
                                column=col,
                                stage="format_normalization",
                                rule_id=f"column:{col}:iso_date",
                                action="date_normalized",
                                raw_value=orig_raw,
                                before_value=cur_val,
                                after_value=iso_val,
                                rationale=f"Normalized date to ISO-8601 ({parse_note}).",
                            )
                continue

            # Numeric columns (integer / float / decimal / number / long value_col).
            if dtype in ("integer", "float", "decimal", "number"):
                cleaned_txt, hyg_reasons = _clean_text_hygiene(cur_val, collapse_spaces=True)
                low_t = cleaned_txt.lower()

                # Gather column + metric sentinel sets.
                col_sentinels_raw = list(cspec.get("sentinels", []))
                if is_long_value_col and row_metric_spec:
                    col_sentinels_raw.extend(row_metric_spec.get("sentinels", []))
                col_num_sentinels = list(global_num_sentinels)
                col_txt_sentinels = set(miss_exp_set)
                for st in col_sentinels_raw:
                    try:
                        col_num_sentinels.append(Decimal(str(st).strip()))
                    except InvalidOperation:
                        col_txt_sentinels.add(str(st).strip().lower())

                # Step 4.1: Blank
                if cleaned_txt == "":
                    if cur_val != "":
                        row["cells"][col] = ""
                        log_event(
                            raw_row_id=rid,
                            source_line_number=ln,
                            source_table=tid,
                            column=col,
                            stage="missing_classification",
                            rule_id=f"column:{col}:blank",
                            action="whitespace_to_null",
                            raw_value=orig_raw,
                            before_value=cur_val,
                            after_value="",
                            rationale="Whitespace-only cell normalized to null.",
                        )
                    row["cell_status"][col] = "missing_blank"
                    continue

                # Step 4.2: Excel error
                if low_t in excel_err_set:
                    row["cells"][col] = ""
                    row["cell_status"][col] = "invalid_excel_error"
                    row["flags"].append(f"{col}:invalid_excel_error")
                    manual_review_queue.append(
                        {
                            "raw_row_id": rid,
                            "source_table": tid,
                            "source_line_number": ln,
                            "column": col,
                            "issue": "invalid_excel_error",
                            "raw_value": orig_raw,
                            "detail": "Spreadsheet formula error token; nulled without imputation.",
                        }
                    )
                    log_event(
                        raw_row_id=rid,
                        source_line_number=ln,
                        source_table=tid,
                        column=col,
                        stage="missing_classification",
                        rule_id=f"column:{col}:excel_error",
                        action="invalid_excel_error_to_null",
                        raw_value=orig_raw,
                        before_value=cur_val,
                        after_value="",
                        rationale="Spreadsheet error token converted to null; raw preserved.",
                    )
                    continue

                # Step 4.3: Not detected (distinct from 0 and distinct from missing!)
                if low_t in nd_set:
                    row["cells"][col] = ""
                    row["cell_status"][col] = "not_detected"
                    row["censor_meta"][col] = {"kind": "not_detected", "raw": orig_raw}
                    row["flags"].append(f"{col}:not_detected")
                    log_event(
                        raw_row_id=rid,
                        source_line_number=ln,
                        source_table=tid,
                        column=col,
                        stage="missing_classification",
                        rule_id=f"column:{col}:not_detected",
                        action="not_detected_classified",
                        raw_value=orig_raw,
                        before_value=cur_val,
                        after_value="",
                        rationale="Classified as not_detected (distinct from true zero and unreported missing); no imputation.",
                    )
                    continue

                # Step 4.4: Explicit <LOD / <LOQ / BDL token OR numeric inequality (<0.05, >1000)
                if low_t in blod_set:
                    row["cells"][col] = ""
                    row["cell_status"][col] = "below_lod"
                    row["censor_meta"][col] = {"kind": "below_lod", "operator": "<", "limit": None, "raw": orig_raw}
                    row["flags"].append(f"{col}:below_lod")
                    log_event(
                        raw_row_id=rid,
                        source_line_number=ln,
                        source_table=tid,
                        column=col,
                        stage="missing_classification",
                        rule_id=f"column:{col}:below_lod",
                        action="below_lod_classified",
                        raw_value=orig_raw,
                        before_value=cur_val,
                        after_value="",
                        rationale="Classified as below_lod without fabricating numeric substitution.",
                    )
                    continue

                censor_probe, _ = _normalize_middle_dot_decimal(cleaned_txt)
                m_cleft = _CENSOR_LEFT_RE.match(censor_probe)
                m_cright = _CENSOR_RIGHT_RE.match(censor_probe)
                m_tok_left = _CENSOR_TOKEN_LEFT_RE.match(censor_probe)
                m_tok_right = _CENSOR_TOKEN_RIGHT_RE.match(censor_probe)
                if m_cleft or m_cright or m_tok_left or m_tok_right:
                    if m_cleft or m_cright:
                        m_c = m_cleft or m_cright
                        status_name = "below_lod" if m_cleft else "above_ulq"
                        op = m_c.group(1)
                        lim_dec = Decimal(m_c.group(2).replace(",", ""))
                        lim_unit = m_c.group(3).strip() or None
                    else:
                        m_c = m_tok_left or m_tok_right
                        status_name = "below_lod" if m_tok_left else "above_ulq"
                        op = "<" if m_tok_left else ">"
                        lim_dec = Decimal(m_c.group(1).replace(",", ""))
                        lim_unit = m_c.group(2).strip() or None
                    # Convert censoring limit to target unit if target unit is specified!
                    src_u = lim_unit or (row["cells"].get(unit_col) if (is_long_value_col and unit_col) else cspec.get("source_unit"))
                    tgt_u = (row_metric_spec.get("target_unit") if (is_long_value_col and row_metric_spec) else cspec.get("target_unit"))
                    conv_lim_str = format_decimal_clean(lim_dec)
                    conv_u = canonicalize_unit(src_u)["canonical"] if src_u else None
                    if src_u and tgt_u:
                        mw = (row_metric_spec.get("molecular_weight_g_mol") if (is_long_value_col and row_metric_spec) else cspec.get("molecular_weight_g_mol"))
                        conv = convert_value(
                            lim_dec,
                            src_u,
                            tgt_u,
                            custom_factors=custom_unit_factors,
                            molecular_weight_g_mol=mw,
                        )
                        if conv["ok"]:
                            conv_lim_str = conv["converted_str"]
                            conv_u = conv["to_unit"]
                            if is_long_value_col and unit_col and row["cells"].get(unit_col) != conv["to_unit"]:
                                u_prev = row["cells"][unit_col]
                                row["cells"][unit_col] = conv["to_unit"]
                                log_event(
                                    raw_row_id=rid,
                                    source_line_number=ln,
                                    source_table=tid,
                                    column=unit_col,
                                    stage="unit_conversion",
                                    rule_id=f"unit_col_sync:{unit_col}",
                                    action="unit_column_updated",
                                    raw_value=row["raw_cells"].get(unit_col, ""),
                                    before_value=u_prev,
                                    after_value=conv["to_unit"],
                                    rationale="Synchronized unit column with target unit of converted censoring bound.",
                                )
                    row["censor_meta"][col] = {
                        "kind": status_name,
                        "operator": op,
                        "raw_limit": format_decimal_clean(lim_dec),
                        "converted_limit": conv_lim_str,
                        "unit": conv_u,
                        "raw": orig_raw,
                    }
                    row["cell_status"][col] = status_name
                    row["flags"].append(f"{col}:{status_name}({op}{conv_lim_str}{(' ' + conv_u) if conv_u else ''})")
                    if io_opt.get("keep_censored_literal", False):
                        row["cells"][col] = f"{op}{conv_lim_str}"
                    else:
                        row["cells"][col] = ""
                    log_event(
                        raw_row_id=rid,
                        source_line_number=ln,
                        source_table=tid,
                        column=col,
                        stage="missing_classification",
                        rule_id=f"column:{col}:{status_name}",
                        action=f"{status_name}_classified",
                        raw_value=orig_raw,
                        before_value=cur_val,
                        after_value=row["cells"][col],
                        rationale=f"Preserved {status_name} bound ({op}{conv_lim_str} {conv_u or ''}) in audit metadata without fabricating point estimate.",
                    )
                    continue

                # Step 4.5: Explicit missing text token
                if low_t in col_txt_sentinels:
                    row["cells"][col] = ""
                    row["cell_status"][col] = "missing_explicit"
                    log_event(
                        raw_row_id=rid,
                        source_line_number=ln,
                        source_table=tid,
                        column=col,
                        stage="missing_classification",
                        rule_id=f"column:{col}:missing_explicit",
                        action="missing_token_to_null",
                        raw_value=orig_raw,
                        before_value=cur_val,
                        after_value="",
                        rationale="Explicit missing-value token normalized to null without imputation.",
                    )
                    continue

                # Step 4.6: Footnote markers on numeric values (e.g., "12.3*", "45.6†", "1·59*").
                footnote_marker = None
                parse_candidate = cleaned_txt
                fn_probe, _ = _normalize_middle_dot_decimal(cleaned_txt)
                m_fn = _FOOTNOTE_SUFFIX_RE.match(fn_probe)
                if m_fn:
                    footnote_marker = m_fn.group(2)
                    if cspec.get("strip_footnote_markers", False):
                        parse_candidate = m_fn.group(1)
                        row["flags"].append(f"{col}:footnote_stripped({footnote_marker})")
                    else:
                        row["flags"].append(f"{col}:has_footnote_marker({footnote_marker})")
                        manual_review_queue.append(
                            {
                                "raw_row_id": rid,
                                "source_table": tid,
                                "source_line_number": ln,
                                "column": col,
                                "issue": "has_footnote_marker",
                                "raw_value": orig_raw,
                                "detail": f"Footnote marker '{footnote_marker}' attached to number; enable strip_footnote_markers if authorized.",
                            }
                        )

                # Step 4.7: Parse numeric Decimal (with optional embedded unit).
                dec_val, embedded_unit, parse_err, parse_notes = _parse_numeric_decimal(
                    parse_candidate, decimal_mark=cspec.get("decimal_mark", ".")
                )

                if parse_err or dec_val is None:
                    row["cell_status"][col] = "invalid_parse"
                    row["flags"].append(f"{col}:{parse_err or 'invalid_parse'}")
                    manual_review_queue.append(
                        {
                            "raw_row_id": rid,
                            "source_table": tid,
                            "source_line_number": ln,
                            "column": col,
                            "issue": parse_err or "invalid_parse",
                            "raw_value": orig_raw,
                            "detail": "Non-numeric/corrupted value in numeric field; not imputed.",
                        }
                    )
                    on_inv = cspec.get("on_invalid", "null_and_flag")
                    if on_inv == "null_and_flag":
                        row["cells"][col] = ""
                        log_event(
                            raw_row_id=rid,
                            source_line_number=ln,
                            source_table=tid,
                            column=col,
                            stage="format_normalization",
                            rule_id=f"column:{col}:{parse_err or 'invalid_parse'}",
                            action="invalid_value_to_null",
                            raw_value=orig_raw,
                            before_value=cur_val,
                            after_value="",
                            rationale=f"Invalid numeric token ({parse_err}) nulled and queued for review; no imputation.",
                        )
                    elif on_inv == "quarantine":
                        row["disposition"] = "quarantined"
                        row["quarantine_reasons"].append(f"{col}:{parse_err or 'invalid_parse'}")
                        log_event(
                            raw_row_id=rid,
                            source_line_number=ln,
                            source_table=tid,
                            column=col,
                            stage="format_normalization",
                            rule_id=f"column:{col}:{parse_err or 'invalid_parse'}",
                            action="row_quarantined",
                            raw_value=orig_raw,
                            before_value=cur_val,
                            after_value="",
                            rationale=f"Row quarantined due to invalid numeric token ({parse_err}).",
                        )
                    continue

                # Step 4.8: Declared numeric sentinel check (e.g., -999, -9999).
                if any(dec_val == s_dec for s_dec in col_num_sentinels):
                    row["cells"][col] = ""
                    row["cell_status"][col] = "missing_sentinel"
                    row["flags"].append(f"{col}:missing_sentinel({format_decimal_clean(dec_val)})")
                    log_event(
                        raw_row_id=rid,
                        source_line_number=ln,
                        source_table=tid,
                        column=col,
                        stage="missing_classification",
                        rule_id=f"column:{col}:numeric_sentinel",
                        action="sentinel_to_null",
                        raw_value=orig_raw,
                        before_value=cur_val,
                        after_value="",
                        rationale=f"Declared missing-value sentinel ({format_decimal_clean(dec_val)}) converted to null without imputation.",
                    )
                    continue

                # Step 4.9: Undeclared classic sentinel warning (never silently erase without rule!).
                if dec_val in _SUSPECTED_UNDECLARED_SENTINELS:
                    row["flags"].append(f"{col}:suspected_undeclared_sentinel({format_decimal_clean(dec_val)})")
                    manual_review_queue.append(
                        {
                            "raw_row_id": rid,
                            "source_table": tid,
                            "source_line_number": ln,
                            "column": col,
                            "issue": "suspected_undeclared_sentinel",
                            "raw_value": orig_raw,
                            "detail": "Value matches common sentinel code but was not declared in dictionary sentinels; verify before removing.",
                        }
                    )

                # Step 4.10: Integer validation check.
                if dtype == "integer" and dec_val != dec_val.to_integral_value():
                    row["flags"].append(f"{col}:non_integer_value")
                    manual_review_queue.append(
                        {
                            "raw_row_id": rid,
                            "source_table": tid,
                            "source_line_number": ln,
                            "column": col,
                            "issue": "non_integer_value",
                            "raw_value": orig_raw,
                            "detail": "Non-integer decimal value in integer column.",
                        }
                    )

                # Step 5: Exact Decimal Unit Conversion (wide OR long per-metric).
                rule_spec_for_unit = row_metric_spec if (is_long_value_col and row_metric_spec) else cspec
                target_unit = rule_spec_for_unit.get("target_unit")
                col_unit_col = cspec.get("unit_column") or (unit_col if is_long_value_col else None)
                source_unit = (
                    embedded_unit
                    or (row["cells"].get(col_unit_col) if (col_unit_col and col_unit_col in row["cells"]) else None)
                    or cspec.get("source_unit")
                    or header_embedded_units.get(col)
                )
                max_dec = rule_spec_for_unit.get("max_decimals")
                mw = rule_spec_for_unit.get("molecular_weight_g_mol")

                final_dec = dec_val
                unit_converted = False

                if target_unit and source_unit:
                    conv = convert_value(
                        dec_val,
                        source_unit,
                        target_unit,
                        custom_factors=custom_unit_factors,
                        molecular_weight_g_mol=mw,
                        max_decimals=max_dec,
                    )
                    if conv["ok"]:
                        final_dec = conv["converted_decimal"]
                        if conv["status"] != "identity":
                            unit_converted = True
                            row["canonical_unit_matched"] = False
                            unit_mappings.append(
                                {
                                    "raw_row_id": rid,
                                    "source_table": tid,
                                    "column": col,
                                    "metric": row_metric_name if is_long_value_col else None,
                                    "raw_value": format_decimal_clean(dec_val),
                                    "raw_unit": source_unit,
                                    "canonical_from_unit": conv["from_unit"],
                                    "target_unit": conv["to_unit"],
                                    "converted_value": conv["converted_str"],
                                    "status": conv["status"],
                                    "factor": conv.get("factor"),
                                    "formula": conv["formula"],
                                    "round_trip_ok": conv["round_trip_ok"],
                                    "round_trip_abs_err": conv.get("round_trip_abs_err"),
                                }
                            )
                            log_event(
                                raw_row_id=rid,
                                source_line_number=ln,
                                source_table=tid,
                                column=col,
                                stage="unit_conversion",
                                rule_id=(
                                    f"metric:{row_metric_name}:target_unit={conv['to_unit']}"
                                    if is_long_value_col
                                    else f"column:{col}:target_unit={conv['to_unit']}"
                                ),
                                action=conv["status"],
                                raw_value=orig_raw,
                                before_value=format_decimal_clean(dec_val),
                                after_value=conv["converted_str"],
                                rationale=f"Converted {conv['from_unit']} -> {conv['to_unit']} via {conv['formula']}.",
                                extra={
                                    "raw_unit": source_unit,
                                    "target_unit": conv["to_unit"],
                                    "formula": conv["formula"],
                                    "round_trip_ok": conv["round_trip_ok"],
                                },
                            )
                        # Update row unit column to canonical target unit if present.
                        if col_unit_col and col_unit_col in row["cells"] and row["cells"][col_unit_col] != conv["to_unit"]:
                            u_prev = row["cells"][col_unit_col]
                            row["cells"][col_unit_col] = conv["to_unit"]
                            log_event(
                                raw_row_id=rid,
                                source_line_number=ln,
                                source_table=tid,
                                column=col_unit_col,
                                stage="unit_conversion",
                                rule_id=f"unit_col_sync:{col_unit_col}",
                                action="unit_column_updated",
                                raw_value=row["raw_cells"].get(col_unit_col, ""),
                                before_value=u_prev,
                                after_value=conv["to_unit"],
                                rationale="Synchronized unit column with converted value's target unit.",
                            )
                    else:
                        row["canonical_unit_matched"] = False
                        row["flags"].append(f"{col}:{conv['status']}")
                        unit_mappings.append(
                            {
                                "raw_row_id": rid,
                                "source_table": tid,
                                "column": col,
                                "metric": row_metric_name if is_long_value_col else None,
                                "raw_value": format_decimal_clean(dec_val),
                                "raw_unit": source_unit,
                                "canonical_from_unit": conv["from_unit"],
                                "target_unit": conv["to_unit"],
                                "converted_value": None,
                                "status": conv["status"],
                                "formula": None,
                                "round_trip_ok": False,
                                "reason": conv.get("reason"),
                            }
                        )
                        manual_review_queue.append(
                            {
                                "raw_row_id": rid,
                                "source_table": tid,
                                "source_line_number": ln,
                                "column": col,
                                "issue": conv["status"],
                                "raw_value": f"{orig_raw} ({source_unit})",
                                "detail": conv.get("reason", "Unit conversion failed."),
                            }
                        )
                        on_u_err = rule_spec_for_unit.get("on_unit_error", "flag_only")
                        if on_u_err == "quarantine":
                            row["disposition"] = "quarantined"
                            row["quarantine_reasons"].append(f"{col}:{conv['status']}")
                            continue
                        elif on_u_err == "null_and_flag":
                            row["cells"][col] = ""
                            row["cell_status"][col] = "qc_nullified"
                            log_event(
                                raw_row_id=rid,
                                source_line_number=ln,
                                source_table=tid,
                                column=col,
                                stage="unit_conversion",
                                rule_id=f"unit_error:{conv['status']}",
                                action="unit_error_to_null",
                                raw_value=orig_raw,
                                before_value=cur_val,
                                after_value="",
                                rationale=conv.get("reason", "Unit conversion error nulled per rule."),
                            )
                            continue
                elif target_unit and not source_unit:
                    # If a unit_column is explicitly configured (e.g. long layout) or bare-unit assumption is disabled,
                    # a blank unit cell is a genuine missing_source_unit ambiguity; otherwise for a wide covariate column
                    # whose dictionary already assigns target_unit as its canonical unit, bare numbers without embedded
                    # unit suffixes are safely treated as already in target_unit.
                    expect_row_unit = bool(col_unit_col and col_unit_col in row["cells"]) or (
                        cspec.get("assume_target_unit_when_bare", True) is False
                    )
                    if expect_row_unit:
                        row["flags"].append(f"{col}:missing_source_unit")
                        manual_review_queue.append(
                            {
                                "raw_row_id": rid,
                                "source_table": tid,
                                "source_line_number": ln,
                                "column": col,
                                "issue": "missing_source_unit",
                                "raw_value": orig_raw,
                                "detail": f"Target unit '{target_unit}' configured, but source unit is blank/missing; numeric value left unconverted.",
                            }
                        )

                formatted_num = format_decimal_clean(final_dec, max_decimals=max_dec)
                row["parsed_decimals"][col] = final_dec
                row["cell_status"][col] = "valid"

                if not unit_converted and formatted_num != cur_val:
                    notes_all = hyg_reasons + parse_notes + ([f"footnote_stripped:{footnote_marker}"] if (footnote_marker and cspec.get("strip_footnote_markers")) else []) + (["embedded_unit_extracted"] if embedded_unit else [])
                    log_event(
                        raw_row_id=rid,
                        source_line_number=ln,
                        source_table=tid,
                        column=col,
                        stage="format_normalization",
                        rule_id=f"column:{col}:numeric_format",
                        action="numeric_normalized",
                        raw_value=orig_raw,
                        before_value=cur_val,
                        after_value=formatted_num,
                        rationale="Normalized numeric representation (" + (",".join(notes_all) or "canonical_decimal") + ").",
                    )
                row["cells"][col] = formatted_num

                # Phase 6a: Layer-1 Deterministic Physical / Domain QC Bounds.
                qc_spec = row_metric_spec if (is_long_value_col and row_metric_spec) else cspec
                qc_violations: List[str] = []
                mn = qc_spec.get("min_value")
                mx = qc_spec.get("max_value")
                inc_min = qc_spec.get("inclusive_min", True)
                inc_max = qc_spec.get("inclusive_max", True)
                if mn is not None:
                    d_mn = Decimal(str(mn))
                    if (final_dec < d_mn) if inc_min else (final_dec <= d_mn):
                        op_s = ">=" if inc_min else ">"
                        qc_violations.append(f"below_min({formatted_num} fails {op_s} {mn})")
                if mx is not None:
                    d_mx = Decimal(str(mx))
                    if (final_dec > d_mx) if inc_max else (final_dec >= d_mx):
                        op_s = "<=" if inc_max else "<"
                        qc_violations.append(f"above_max({formatted_num} fails {op_s} {mx})")
                if qc_spec.get("allow_zero", True) is False and final_dec == 0:
                    qc_violations.append("zero_not_allowed_by_rule")

                if qc_violations:
                    v_str = "; ".join(qc_violations)
                    row["flags"].append(f"{col}:qc_bound_violation({v_str})")
                    on_qc = qc_spec.get("on_qc_fail", "flag_only")
                    manual_review_queue.append(
                        {
                            "raw_row_id": rid,
                            "source_table": tid,
                            "source_line_number": ln,
                            "column": col,
                            "metric": row_metric_name if is_long_value_col else None,
                            "issue": "qc_bound_violation",
                            "raw_value": orig_raw,
                            "cleaned_value": formatted_num,
                            "action_taken": on_qc,
                            "detail": v_str,
                        }
                    )
                    if on_qc == "null_and_flag":
                        row["cells"][col] = ""
                        row["parsed_decimals"].pop(col, None)
                        row["cell_status"][col] = "qc_nullified"
                        log_event(
                            raw_row_id=rid,
                            source_line_number=ln,
                            source_table=tid,
                            column=col,
                            stage="qc_validation",
                            rule_id=f"qc_bounds:{row_metric_name or col}",
                            action="qc_violation_to_null",
                            raw_value=orig_raw,
                            before_value=formatted_num,
                            after_value="",
                            rationale=f"Failed physical/domain QC rule ({v_str}); nulled per on_qc_fail=null_and_flag without imputation.",
                        )
                    elif on_qc == "quarantine":
                        row["disposition"] = "quarantined"
                        row["quarantine_reasons"].append(f"{col}:qc_bound_violation({v_str})")
                        log_event(
                            raw_row_id=rid,
                            source_line_number=ln,
                            source_table=tid,
                            column=col,
                            stage="qc_validation",
                            rule_id=f"qc_bounds:{row_metric_name or col}",
                            action="row_quarantined",
                            raw_value=orig_raw,
                            before_value=formatted_num,
                            after_value=formatted_num,
                            rationale=f"Quarantined row due to QC violation ({v_str}).",
                        )
                    elif on_qc == "cap_winsorize":
                        capped = final_dec
                        if mn is not None and capped < Decimal(str(mn)):
                            capped = Decimal(str(mn))
                        if mx is not None and capped > Decimal(str(mx)):
                            capped = Decimal(str(mx))
                        capped_str = format_decimal_clean(capped, max_decimals=max_dec)
                        row["cells"][col] = capped_str
                        row["parsed_decimals"][col] = capped
                        log_event(
                            raw_row_id=rid,
                            source_line_number=ln,
                            source_table=tid,
                            column=col,
                            stage="qc_validation",
                            rule_id=f"qc_bounds:{row_metric_name or col}",
                            action="qc_winsorized",
                            raw_value=orig_raw,
                            before_value=formatted_num,
                            after_value=capped_str,
                            rationale=f"Winsorized/capped to workorder bound per explicit on_qc_fail=cap_winsorize ({v_str}).",
                        )
                    else:
                        # flag_only
                        log_event(
                            raw_row_id=rid,
                            source_line_number=ln,
                            source_table=tid,
                            column=col,
                            stage="qc_validation",
                            rule_id=f"qc_bounds:{row_metric_name or col}",
                            action="qc_violation_flagged",
                            raw_value=orig_raw,
                            before_value=formatted_num,
                            after_value=formatted_num,
                            rationale=f"Flagged QC violation ({v_str}); value preserved per on_qc_fail=flag_only.",
                        )
                continue

            # Boolean / Category / String columns.
            cleaned_txt, hyg_reasons = _clean_text_hygiene(cur_val, collapse_spaces=True)
            low_t = cleaned_txt.lower()
            if cleaned_txt == "":
                if cur_val != "":
                    row["cells"][col] = ""
                    log_event(
                        raw_row_id=rid,
                        source_line_number=ln,
                        source_table=tid,
                        column=col,
                        stage="format_normalization",
                        rule_id=f"column:{col}:blank",
                        action="whitespace_to_null",
                        raw_value=orig_raw,
                        before_value=cur_val,
                        after_value="",
                        rationale="Whitespace-only text normalized to empty.",
                    )
                row["cell_status"][col] = "missing_blank"
                continue

            if low_t in excel_err_set:
                row["cells"][col] = ""
                row["cell_status"][col] = "invalid_excel_error"
                row["flags"].append(f"{col}:invalid_excel_error")
                log_event(
                    raw_row_id=rid,
                    source_line_number=ln,
                    source_table=tid,
                    column=col,
                    stage="missing_classification",
                    rule_id=f"column:{col}:excel_error",
                    action="invalid_excel_error_to_null",
                    raw_value=orig_raw,
                    before_value=cur_val,
                    after_value="",
                    rationale="Excel error token converted to null.",
                )
                continue

            if low_t in miss_exp_set and dtype in ("category", "boolean"):
                row["cells"][col] = ""
                row["cell_status"][col] = "missing_explicit"
                log_event(
                    raw_row_id=rid,
                    source_line_number=ln,
                    source_table=tid,
                    column=col,
                    stage="missing_classification",
                    rule_id=f"column:{col}:missing_explicit",
                    action="missing_token_to_null",
                    raw_value=orig_raw,
                    before_value=cur_val,
                    after_value="",
                    rationale="Explicit missing-value token normalized to null.",
                )
                continue

            final_str = cleaned_txt
            if dtype == "boolean":
                if low_t in ("true", "t", "yes", "y", "1"):
                    final_str = "true"
                elif low_t in ("false", "f", "no", "n", "0"):
                    final_str = "false"
                else:
                    row["flags"].append(f"{col}:invalid_boolean")
                    row["cell_status"][col] = "invalid_parse"
                    manual_review_queue.append(
                        {
                            "raw_row_id": rid,
                            "source_table": tid,
                            "source_line_number": ln,
                            "column": col,
                            "issue": "invalid_boolean",
                            "raw_value": orig_raw,
                            "detail": "Unrecognized boolean token.",
                        }
                    )
                    continue

            if cspec.get("allowed_values"):
                allowed = [str(x) for x in cspec["allowed_values"]]
                allowed_low = {a.lower(): a for a in allowed}
                if final_str in allowed:
                    pass
                elif final_str.lower() in allowed_low:
                    final_str = allowed_low[final_str.lower()]
                    hyg_reasons.append("category_case_matched")
                else:
                    row["flags"].append(f"{col}:invalid_category({final_str})")
                    manual_review_queue.append(
                        {
                            "raw_row_id": rid,
                            "source_table": tid,
                            "source_line_number": ln,
                            "column": col,
                            "issue": "invalid_category",
                            "raw_value": orig_raw,
                            "detail": f"Value '{final_str}' not in allowed_values={allowed}.",
                        }
                    )

            row["cell_status"][col] = "valid"
            if final_str != cur_val:
                row["cells"][col] = final_str
                log_event(
                    raw_row_id=rid,
                    source_line_number=ln,
                    source_table=tid,
                    column=col,
                    stage="format_normalization",
                    rule_id=f"column:{col}:text_hygiene",
                    action="text_normalized",
                    raw_value=orig_raw,
                    before_value=cur_val,
                    after_value=final_str,
                    rationale="Normalized text/category (" + (",".join(hyg_reasons) or "canonicalized") + ").",
                )

    # Phase 6b: Cross-column structural QC checks (e.g., min <= mean <= max, ci_low <= est <= ci_high).
    for chk_idx, chk in enumerate(cross_checks, start=1):
        ctype = chk.get("type")
        chk_id = chk.get("id") or f"cross_check_{chk_idx}"
        for row in all_rows:
            if row["disposition"] != "kept":
                continue
            if ctype == "order":
                op = chk.get("op", "<=")
                pairs: List[Tuple[str, str]] = []
                if chk.get("left") and chk.get("right"):
                    pairs.append((str(chk["left"]), str(chk["right"])))
                elif isinstance(chk.get("columns"), list) and len(chk["columns"]) >= 2:
                    chain = [str(c) for c in chk["columns"]]
                    pairs.extend(zip(chain[:-1], chain[1:]))
                for lcol, rcol in pairs:
                    if lcol in row["parsed_decimals"] and rcol in row["parsed_decimals"]:
                        lv, rv = row["parsed_decimals"][lcol], row["parsed_decimals"][rcol]
                        ok = (lv <= rv) if op == "<=" else (lv < rv)
                        if not ok:
                            msg = f"{lcol}({lv}) fails {op} {rcol}({rv})"
                            row["flags"].append(f"cross_check:{chk_id}:{msg}")
                            manual_review_queue.append(
                                {
                                    "raw_row_id": row["raw_row_id"],
                                    "source_table": row["source_table"],
                                    "source_line_number": row["source_line_number"],
                                    "column": f"{lcol},{rcol}",
                                    "issue": "cross_column_order_violation",
                                    "detail": msg,
                                }
                            )
            elif ctype == "subset_count":
                pcol, wcol = chk.get("part"), chk.get("whole")
                if pcol in row["parsed_decimals"] and wcol in row["parsed_decimals"]:
                    pv, wv = row["parsed_decimals"][pcol], row["parsed_decimals"][wcol]
                    if pv > wv:
                        msg = f"{pcol}({pv}) > {wcol}({wv})"
                        row["flags"].append(f"cross_check:{chk_id}:{msg}")
                        manual_review_queue.append(
                            {
                                "raw_row_id": row["raw_row_id"],
                                "source_table": row["source_table"],
                                "source_line_number": row["source_line_number"],
                                "column": f"{pcol},{wcol}",
                                "issue": "subset_count_violation",
                                "detail": msg,
                            }
                        )
            elif ctype == "sum_check":
                scols = chk.get("columns", [])
                target = Decimal(str(chk.get("target", 100)))
                tol = Decimal(str(chk.get("tolerance", 0.5)))
                if scols and all(c in row["parsed_decimals"] for c in scols):
                    total = sum(row["parsed_decimals"][c] for c in scols)
                    if abs(total - target) > tol:
                        msg = f"sum({','.join(scols)})={total} differs from {target}±{tol}"
                        row["flags"].append(f"cross_check:{chk_id}:{msg}")
                        manual_review_queue.append(
                            {
                                "raw_row_id": row["raw_row_id"],
                                "source_table": row["source_table"],
                                "source_line_number": row["source_line_number"],
                                "column": ",".join(scols),
                                "issue": "cross_column_sum_violation",
                                "detail": msg,
                            }
                        )

    # Phase 7: Exact Duplicate & PK Near-Duplicate / Conflict Resolution
    # (Runs BEFORE Layer-2 advisory statistical outlier screening so duplicate rows
    #  and isolated PK conflicts do not artificially shrink IQR/MAD.)
    duplicate_groups: Dict[str, List[Dict[str, Any]]] = {
        "exact_duplicates": [],
        "keyless_exact_duplicates_preserved": [],
        "consistent_near_duplicates": [],
        "pk_conflicts": [],
    }
    conflict_rows_export: List[Dict[str, Any]] = []

    def _survivor_rank(r: Dict[str, Any]) -> Tuple[Any, ...]:
        non_empty_cnt = sum(1 for c in canonical_headers_ordered if r["cells"].get(c, "") != "")
        return (
            -non_empty_cnt,
            1 if r["has_storage_fault"] else 0,
            0 if r["canonical_unit_matched"] else 1,
            r["raw_row_id"],
        )

    # Step 7a: Exact duplicates across all canonical columns.
    exact_buckets: Dict[Tuple[str, ...], List[Dict[str, Any]]] = {}
    for row in all_rows:
        if row["disposition"] != "kept":
            continue
        sig = tuple(row["cells"].get(c, "") for c in canonical_headers_ordered)
        exact_buckets.setdefault(sig, []).append(row)

    keyless_policy = str(dedup_cfg.get("keyless_duplicate_policy", "drop"))
    if dedup_cfg.get("drop_exact_duplicates", True):
        for grp_idx, (_, grp_rows) in enumerate(exact_buckets.items(), start=1):
            if len(grp_rows) <= 1:
                continue
            ranked = sorted(grp_rows, key=_survivor_rank)
            survivor = ranked[0]
            dropped_ids = []
            for dup in ranked[1:]:
                dup["disposition"] = "exact_duplicate_removed"
                dup["survivor_raw_row_id"] = survivor["raw_row_id"]
                dropped_ids.append(dup["raw_row_id"])
                log_event(
                    raw_row_id=dup["raw_row_id"],
                    source_line_number=dup["source_line_number"],
                    source_table=dup["source_table"],
                    column=None,
                    stage="deduplication",
                    rule_id="deduplication.drop_exact_duplicates",
                    action="exact_duplicate_removed",
                    raw_value=None,
                    before_value=f"raw_row_id={dup['raw_row_id']}",
                    after_value=f"survivor_raw_row_id={survivor['raw_row_id']}",
                    rationale="Exact duplicate after canonical format/unit normalization; retained higher-quality/earliest survivor.",
                )
            duplicate_groups["exact_duplicates"].append(
                {
                    "group_id": f"EXACT_{grp_idx:03d}",
                    "survivor_raw_row_id": survivor["raw_row_id"],
                    "dropped_raw_row_ids": dropped_ids,
                    "member_count": len(grp_rows),
                    "rationale": "All canonical column values identical after hygiene and unit normalization.",
                }
            )
    elif keyless_policy == "flag_and_preserve_with_sensitivity":
        k_idx = 0
        for _, grp_rows in exact_buckets.items():
            if len(grp_rows) <= 1:
                continue
            k_idx += 1
            gid = f"KEXACT_{k_idx:03d}"
            member_ids = [r["raw_row_id"] for r in grp_rows]
            for r in grp_rows:
                r["flags"].append(f"keyless_exact_duplicate:{gid}")
            duplicate_groups["keyless_exact_duplicates_preserved"].append(
                {
                    "group_id": gid,
                    "member_raw_row_ids": member_ids,
                    "member_count": len(grp_rows),
                    "extra_rows": len(grp_rows) - 1,
                    "rationale": (
                        "Keyless dataset without identifier column: exact duplicate feature rows preserved to avoid "
                        "silently dropping distinct replicate/biological observations; see before_after_summary.json "
                        "for full deduplicated sensitivity comparison."
                    ),
                }
            )
            manual_review_queue.append(
                {
                    "raw_row_id": member_ids[0],
                    "member_raw_row_ids": member_ids,
                    "source_table": grp_rows[0]["source_table"],
                    "source_line_number": grp_rows[0]["source_line_number"],
                    "column": "*",
                    "issue": "keyless_exact_duplicate_preserved",
                    "detail": (
                        f"Group {gid} ({len(grp_rows)} identical rows, raw_row_ids={member_ids}) preserved because "
                        "no primary_key/identifier column exists; review deduplicated sensitivity comparison."
                    ),
                }
            )

    # Step 7b: Primary-Key near-duplicates & PK conflicts.
    pk_cols = [c for c in dedup_cfg.get("primary_key", []) if c in canonical_headers_ordered]
    pk_norm = dedup_cfg.get("pk_normalization", {"trim": True, "nfkc": True, "collapse_spaces": True, "case_fold": False})
    rel_tol = float(dedup_cfg.get("near_duplicate_numeric_rel_tol", 1e-9))
    on_conflict = dedup_cfg.get("on_conflict", "keep_all_flagged")

    if pk_cols:
        pk_buckets: Dict[Tuple[str, ...], List[Dict[str, Any]]] = {}
        for row in all_rows:
            if row["disposition"] != "kept":
                continue
            raw_key_vals = [row["cells"].get(c, "") for c in pk_cols]
            if any(v == "" for v in raw_key_vals):
                row["flags"].append("missing_primary_key")
                manual_review_queue.append(
                    {
                        "raw_row_id": row["raw_row_id"],
                        "source_table": row["source_table"],
                        "source_line_number": row["source_line_number"],
                        "column": ",".join(pk_cols),
                        "issue": "missing_primary_key",
                        "detail": f"Incomplete primary key values: {dict(zip(pk_cols, raw_key_vals))}",
                    }
                )
                continue
            norm_key = tuple(_normalize_pk_component(v, pk_norm) for v in raw_key_vals)
            pk_buckets.setdefault(norm_key, []).append(row)

        non_pk_cols = [c for c in canonical_headers_ordered if c not in pk_cols]
        near_idx = 0
        conf_idx = 0

        for norm_key, grp_rows in pk_buckets.items():
            if len(grp_rows) <= 1:
                continue

            # Check pairwise consistency across all non-PK columns.
            conflicting_cols: Dict[str, List[str]] = {}
            for c in non_pk_cols:
                is_num = columns_cfg.get(c, {}).get("dtype") in ("integer", "float", "decimal", "number") or (
                    value_col and c == value_col
                )
                non_empty_vals = [r["cells"].get(c, "") for r in grp_rows if r["cells"].get(c, "") != ""]
                if len(non_empty_vals) <= 1:
                    continue
                first_v = non_empty_vals[0]
                if any(not _values_consistent(first_v, other, is_num, rel_tol) for other in non_empty_vals[1:]):
                    conflicting_cols[c] = sorted(set(non_empty_vals))

            pk_dict = dict(zip(pk_cols, norm_key))
            if not conflicting_cols and dedup_cfg.get("merge_consistent_near_duplicates", True):
                near_idx += 1
                ranked = sorted(grp_rows, key=_survivor_rank)
                survivor = ranked[0]
                dropped_ids = []
                merged_fields = []
                for donor in ranked[1:]:
                    # Fill any blank field on survivor from strictly consistent donor of identical PK.
                    for c in non_pk_cols:
                        if survivor["cells"].get(c, "") == "" and donor["cells"].get(c, "") != "":
                            survivor["cells"][c] = donor["cells"][c]
                            survivor["cell_status"][c] = donor["cell_status"].get(c, "valid")
                            if c in donor["parsed_decimals"]:
                                survivor["parsed_decimals"][c] = donor["parsed_decimals"][c]
                            merged_fields.append({"column": c, "donor_raw_row_id": donor["raw_row_id"], "value": donor["cells"][c]})
                            log_event(
                                raw_row_id=survivor["raw_row_id"],
                                source_line_number=survivor["source_line_number"],
                                source_table=survivor["source_table"],
                                column=c,
                                stage="deduplication",
                                rule_id="deduplication.merge_consistent_near_duplicates",
                                action="near_duplicate_field_merged",
                                raw_value=survivor["raw_cells"].get(c, ""),
                                before_value="",
                                after_value=donor["cells"][c],
                                rationale=f"Filled blank field from consistent near-duplicate raw_row_id={donor['raw_row_id']} sharing identical PK.",
                                extra={"donor_raw_row_id": donor["raw_row_id"]},
                            )
                    donor["disposition"] = "near_duplicate_removed"
                    donor["survivor_raw_row_id"] = survivor["raw_row_id"]
                    dropped_ids.append(donor["raw_row_id"])
                    log_event(
                        raw_row_id=donor["raw_row_id"],
                        source_line_number=donor["source_line_number"],
                        source_table=donor["source_table"],
                        column=None,
                        stage="deduplication",
                        rule_id="deduplication.merge_consistent_near_duplicates",
                        action="near_duplicate_removed",
                        raw_value=None,
                        before_value=f"raw_row_id={donor['raw_row_id']}",
                        after_value=f"survivor_raw_row_id={survivor['raw_row_id']}",
                        rationale="Consistent PK near-duplicate (values match after formatting/unit normalization); retained higher-completeness survivor.",
                    )
                duplicate_groups["consistent_near_duplicates"].append(
                    {
                        "group_id": f"NEAR_{near_idx:03d}",
                        "primary_key": pk_dict,
                        "survivor_raw_row_id": survivor["raw_row_id"],
                        "dropped_raw_row_ids": dropped_ids,
                        "merged_fields": merged_fields,
                        "rationale": "Same canonical primary key with non-conflicting values after normalization/unit conversion.",
                    }
                )
            else:
                # Substantive PK conflict: NEVER silently pick one!
                conf_idx += 1
                gid = f"CONFLICT_{conf_idx:03d}"
                member_ids = [r["raw_row_id"] for r in grp_rows]
                duplicate_groups["pk_conflicts"].append(
                    {
                        "group_id": gid,
                        "primary_key": pk_dict,
                        "member_raw_row_ids": member_ids,
                        "conflicting_columns": conflicting_cols,
                        "policy_applied": on_conflict,
                        "rationale": "Same canonical primary key with substantively conflicting values after unit normalization; requires adjudication.",
                    }
                )
                manual_review_queue.append(
                    {
                        "raw_row_id": member_ids[0],
                        "member_raw_row_ids": member_ids,
                        "source_table": grp_rows[0]["source_table"],
                        "column": ",".join(sorted(conflicting_cols.keys())),
                        "issue": "pk_conflict",
                        "detail": f"Group {gid} PK={pk_dict} conflicts on {conflicting_cols}; policy={on_conflict}.",
                    }
                )
                for r in grp_rows:
                    r["flags"].append(f"pk_conflict:{gid}")
                    if on_conflict == "flag_and_isolate":
                        r["disposition"] = "conflict_isolated"
                        r["survivor_raw_row_id"] = None
                        log_event(
                            raw_row_id=r["raw_row_id"],
                            source_line_number=r["source_line_number"],
                            source_table=r["source_table"],
                            column=",".join(sorted(conflicting_cols.keys())),
                            stage="deduplication",
                            rule_id=f"deduplication.on_conflict={on_conflict}",
                            action="conflict_isolated",
                            raw_value=None,
                            before_value=None,
                            after_value=gid,
                            rationale=f"Isolated conflicting PK group {gid} into conflicts.csv without guessing winner.",
                        )
                    else:
                        log_event(
                            raw_row_id=r["raw_row_id"],
                            source_line_number=r["source_line_number"],
                            source_table=r["source_table"],
                            column=",".join(sorted(conflicting_cols.keys())),
                            stage="deduplication",
                            rule_id=f"deduplication.on_conflict={on_conflict}",
                            action="pk_conflict_flagged",
                            raw_value=None,
                            before_value=None,
                            after_value=gid,
                            rationale=f"Retained and flagged conflicting PK group {gid} (exported to conflicts.csv).",
                        )
                    export_rec = {
                        "conflict_group_id": gid,
                        "raw_row_id": r["raw_row_id"],
                        "source_table": r["source_table"],
                        "source_line_number": r["source_line_number"],
                        "conflicting_columns": ";".join(sorted(conflicting_cols.keys())),
                        "disposition": r["disposition"],
                    }
                    for c in canonical_headers_ordered:
                        export_rec[c] = r["cells"].get(c, "")
                    conflict_rows_export.append(export_rec)

    # Phase 7.4: Flag distribution-confirmed undeclared suspected sentinels for review (NEVER mutates/deletes values!).
    suspected_sentinel_events: List[Dict[str, Any]] = []
    for col in canonical_headers_ordered:
        susp_vals = columns_cfg.get(col, {}).get("suspected_sentinels") or []
        if not susp_vals:
            continue
        susp_decimals: List[Decimal] = []
        for sv in susp_vals:
            try:
                susp_decimals.append(Decimal(str(sv)))
            except InvalidOperation:
                pass
        if not susp_decimals:
            continue
        for row in all_rows:
            if row["disposition"] != "kept" or col not in row["parsed_decimals"]:
                continue
            dv = row["parsed_decimals"][col]
            if any(dv == sd for sd in susp_decimals):
                row["flags"].append(f"{col}:suspected_sentinel_review")
                ev = {
                    "raw_row_id": row["raw_row_id"],
                    "source_table": row["source_table"],
                    "source_line_number": row["source_line_number"],
                    "column": col,
                    "value": format_decimal_clean(dv),
                    "raw_value": row["raw_cells"].get(col, ""),
                    "detail": (
                        f"Distribution-confirmed suspected sentinel '{format_decimal_clean(dv)}' not declared in dictionary; "
                        "value preserved pending explicit confirmation (never blindly deleted)."
                    ),
                }
                suspected_sentinel_events.append(ev)
                manual_review_queue.append(
                    {
                        "raw_row_id": row["raw_row_id"],
                        "source_table": row["source_table"],
                        "source_line_number": row["source_line_number"],
                        "column": col,
                        "issue": "suspected_sentinel_unconfirmed",
                        "raw_value": row["raw_cells"].get(col, ""),
                        "cleaned_value": format_decimal_clean(dv),
                        "detail": ev["detail"],
                    }
                )

    # Phase 7.5: Layer-2 Strictly Advisory Descriptive Outlier Screening on surviving kept rows (NEVER mutates values!).
    advisory_outliers: List[Dict[str, Any]] = []
    min_grp_n = int(guard.get("advisory_min_group_n", 6))
    if guard.get("advisory_statistical_outliers", True):
        if value_col and metric_col and value_col in canonical_headers_ordered and metric_col in canonical_headers_ordered:
            grouped_vals: Dict[Tuple[str, str], List[Tuple[int, Decimal]]] = {}
            for row in all_rows:
                if row["disposition"] != "kept" or value_col not in row["parsed_decimals"]:
                    continue
                m_key = row["cells"].get(metric_col, "")
                u_key = row["cells"].get(unit_col, "") if unit_col else ""
                grouped_vals.setdefault((m_key, u_key), []).append((row["raw_row_id"], row["parsed_decimals"][value_col]))
            for (m_key, u_key), pairs in sorted(grouped_vals.items()):
                if len(pairs) < min_grp_n:
                    continue
                flagged = _compute_advisory_outliers(pairs)
                for rid_f, info in flagged.items():
                    row_obj = all_rows[rid_f - 1]
                    row_obj["flags"].append(f"{value_col}:advisory_statistical_extreme")
                    entry = {
                        "raw_row_id": rid_f,
                        "column": value_col,
                        "metric": m_key,
                        "unit": u_key,
                        "group_n": len(pairs),
                        "caveat": (
                            "Advisory descriptive screening only (aggregate table transcription; "
                            "not a population inference). Verify against source publication before exclusion."
                        ),
                        **info,
                    }
                    advisory_outliers.append(entry)
                    manual_review_queue.append(
                        {
                            "raw_row_id": rid_f,
                            "source_table": row_obj["source_table"],
                            "source_line_number": row_obj["source_line_number"],
                            "column": value_col,
                            "metric": m_key,
                            "issue": "advisory_statistical_extreme",
                            "raw_value": row_obj["raw_cells"].get(value_col, ""),
                            "cleaned_value": info["value"],
                            "detail": "; ".join(info["reasons"]) + " [advisory only; value preserved]",
                        }
                    )
        else:
            for col in canonical_headers_ordered:
                if columns_cfg.get(col, {}).get("dtype") not in ("integer", "float", "decimal", "number"):
                    continue
                pairs = [
                    (r["raw_row_id"], r["parsed_decimals"][col])
                    for r in all_rows
                    if r["disposition"] == "kept" and col in r["parsed_decimals"]
                ]
                if len(pairs) < min_grp_n:
                    continue
                flagged = _compute_advisory_outliers(pairs)
                for rid_f, info in flagged.items():
                    row_obj = all_rows[rid_f - 1]
                    row_obj["flags"].append(f"{col}:advisory_statistical_extreme")
                    entry = {
                        "raw_row_id": rid_f,
                        "column": col,
                        "metric": None,
                        "unit": columns_cfg[col].get("target_unit"),
                        "group_n": len(pairs),
                        "caveat": (
                            "Advisory descriptive screening only (aggregate table transcription; "
                            "not a population inference). Verify against source publication before exclusion."
                        ),
                        **info,
                    }
                    advisory_outliers.append(entry)
                    manual_review_queue.append(
                        {
                            "raw_row_id": rid_f,
                            "source_table": row_obj["source_table"],
                            "source_line_number": row_obj["source_line_number"],
                            "column": col,
                            "issue": "advisory_statistical_extreme",
                            "raw_value": row_obj["raw_cells"].get(col, ""),
                            "cleaned_value": info["value"],
                            "detail": "; ".join(info["reasons"]) + " [advisory only; value preserved]",
                        }
                    )

    # Phase 8: Build deterministic output artifacts & write to disk.
    schema_mode = io_opt.get("output_schema_mode", "strict_canonical_with_sidecar_audit")
    cleaned_filename = io_opt.get("output_filename", "cleaned_data.csv")
    cleaned_headers = list(canonical_headers_ordered)
    if schema_mode == "clean_plus_flags":
        for extra_c in ("_raw_row_id", "_qc_flags", "_censor_notes"):
            if extra_c not in cleaned_headers:
                cleaned_headers.append(extra_c)

    cleaned_rows_out: List[Dict[str, Any]] = []
    quarantine_rows_out: List[Dict[str, Any]] = []
    audit_rows_out: List[Dict[str, Any]] = []

    partition_counts = {
        "kept": 0,
        "exact_duplicate_removed": 0,
        "near_duplicate_removed": 0,
        "quarantined": 0,
        "conflict_isolated": 0,
    }

    for r in all_rows:
        disp = r["disposition"]
        partition_counts[disp] = partition_counts.get(disp, 0) + 1
        flags_joined = "; ".join(dict.fromkeys(r["flags"]))
        censor_joined = "; ".join(
            f"{k}:{v.get('kind')}({v.get('operator','')}{v.get('converted_limit') or ''}{' ' + v['unit'] if v.get('unit') else ''})"
            for k, v in sorted(r["censor_meta"].items())
        )
        audit_rows_out.append(
            {
                "raw_row_id": r["raw_row_id"],
                "source_table": r["source_table"],
                "source_line_number": r["source_line_number"],
                "disposition": disp,
                "survivor_raw_row_id": "" if r["survivor_raw_row_id"] is None else r["survivor_raw_row_id"],
                "qc_flags": flags_joined,
                "censor_notes": censor_joined,
                "quarantine_reasons": "; ".join(r["quarantine_reasons"]),
            }
        )
        if disp == "kept":
            rec = {c: r["cells"].get(c, "") for c in canonical_headers_ordered}
            if schema_mode == "clean_plus_flags":
                rec["_raw_row_id"] = r["raw_row_id"]
                rec["_qc_flags"] = flags_joined
                rec["_censor_notes"] = censor_joined
            cleaned_rows_out.append(rec)
        elif disp == "quarantined":
            qrec = {
                "raw_row_id": r["raw_row_id"],
                "source_table": r["source_table"],
                "source_line_number": r["source_line_number"],
                "quarantine_reasons": "; ".join(r["quarantine_reasons"]),
            }
            for c in canonical_headers_ordered:
                qrec[c] = r["raw_cells"].get(c, "")
            quarantine_rows_out.append(qrec)

    # Compute detailed cell-level semantic audit summary on KEPT rows + ALL raw rows.
    col_semantic_summary: Dict[str, Dict[str, Any]] = {}
    for col in canonical_headers_ordered:
        kept_statuses: Dict[str, int] = {}
        all_statuses: Dict[str, int] = {}
        true_zero_kept = 0
        qc_viol_kept = 0
        adv_ext_kept = 0
        numeric_kept_vals: List[Decimal] = []

        for r in all_rows:
            st = r["cell_status"].get(col, "unprocessed")
            all_statuses[st] = all_statuses.get(st, 0) + 1
            if r["disposition"] == "kept":
                kept_statuses[st] = kept_statuses.get(st, 0) + 1
                if col in r["parsed_decimals"]:
                    dv = r["parsed_decimals"][col]
                    numeric_kept_vals.append(dv)
                    if dv == 0:
                        true_zero_kept += 1
                if any(f.startswith(f"{col}:qc_bound_violation") for f in r["flags"]):
                    qc_viol_kept += 1
                if f"{col}:advisory_statistical_extreme" in r["flags"]:
                    adv_ext_kept += 1

        col_semantic_summary[col] = {
            "dtype": columns_cfg.get(col, {}).get("dtype", "string"),
            "target_unit": columns_cfg.get(col, {}).get("target_unit"),
            "kept_status_counts": kept_statuses,
            "all_raw_status_counts": all_statuses,
            "kept_true_zero_count": true_zero_kept,
            "kept_qc_violation_count": qc_viol_kept,
            "kept_advisory_extreme_count": adv_ext_kept,
            "kept_descriptive_min": format_decimal_clean(min(numeric_kept_vals)) if numeric_kept_vals else None,
            "kept_descriptive_max": format_decimal_clean(max(numeric_kept_vals)) if numeric_kept_vals else None,
        }

    # Per-metric summary when long layout has metric_column.
    per_metric_summary: Dict[str, Dict[str, Any]] = {}
    if metric_col and value_col and metric_col in canonical_headers_ordered and value_col in canonical_headers_ordered:
        for r in all_rows:
            if r["disposition"] != "kept":
                continue
            m = r["cells"].get(metric_col, "") or "(blank_metric)"
            entry = per_metric_summary.setdefault(
                m,
                {
                    "kept_rows": 0,
                    "valid_numeric": 0,
                    "true_zero": 0,
                    "not_detected": 0,
                    "below_lod": 0,
                    "above_ulq": 0,
                    "missing_or_invalid": 0,
                    "qc_violations": 0,
                    "advisory_extremes": 0,
                    "units_observed": [],
                    "_vals": [],
                },
            )
            entry["kept_rows"] += 1
            st = r["cell_status"].get(value_col, "unknown")
            if st == "valid":
                entry["valid_numeric"] += 1
                if value_col in r["parsed_decimals"]:
                    dv = r["parsed_decimals"][value_col]
                    entry["_vals"].append(dv)
                    if dv == 0:
                        entry["true_zero"] += 1
            elif st == "not_detected":
                entry["not_detected"] += 1
            elif st == "below_lod":
                entry["below_lod"] += 1
            elif st == "above_ulq":
                entry["above_ulq"] += 1
            else:
                entry["missing_or_invalid"] += 1
            if any(f.startswith(f"{value_col}:qc_bound_violation") for f in r["flags"]):
                entry["qc_violations"] += 1
            if f"{value_col}:advisory_statistical_extreme" in r["flags"]:
                entry["advisory_extremes"] += 1
            if unit_col:
                u = r["cells"].get(unit_col, "")
                if u and u not in entry["units_observed"]:
                    entry["units_observed"].append(u)

        for m, entry in per_metric_summary.items():
            vals = entry.pop("_vals")
            entry["descriptive_min"] = format_decimal_clean(min(vals)) if vals else None
            entry["descriptive_max"] = format_decimal_clean(max(vals)) if vals else None
            entry["target_unit"] = metrics_cfg.get(m, {}).get("target_unit")

    # Write all output files deterministically.
    artifacts_sha: Dict[str, str] = {}

    cleaned_path = out_dir / cleaned_filename
    artifacts_sha[cleaned_filename] = write_csv_utf8(cleaned_path, cleaned_headers, cleaned_rows_out)

    audit_rows_path = out_dir / "cleaned_audit_rows.csv"
    audit_headers = [
        "raw_row_id",
        "source_table",
        "source_line_number",
        "disposition",
        "survivor_raw_row_id",
        "qc_flags",
        "censor_notes",
        "quarantine_reasons",
    ]
    artifacts_sha["cleaned_audit_rows.csv"] = write_csv_utf8(audit_rows_path, audit_headers, audit_rows_out)

    quarantine_path = out_dir / "quarantine.csv"
    q_headers = ["raw_row_id", "source_table", "source_line_number", "quarantine_reasons"] + canonical_headers_ordered
    artifacts_sha["quarantine.csv"] = write_csv_utf8(quarantine_path, q_headers, quarantine_rows_out)

    conflicts_path = out_dir / "conflicts.csv"
    c_headers = [
        "conflict_group_id",
        "raw_row_id",
        "source_table",
        "source_line_number",
        "conflicting_columns",
        "disposition",
    ] + canonical_headers_ordered
    artifacts_sha["conflicts.csv"] = write_csv_utf8(conflicts_path, c_headers, conflict_rows_export)

    changelog_jsonl_path = out_dir / "change_log.jsonl"
    artifacts_sha["change_log.jsonl"] = write_jsonl_utf8(changelog_jsonl_path, change_log)

    changelog_csv_path = out_dir / "change_log.csv"
    cl_headers = [
        "event_id",
        "source_table",
        "raw_row_id",
        "source_line_number",
        "column",
        "stage",
        "rule_id",
        "action",
        "raw_value",
        "before_value",
        "after_value",
        "rationale",
    ]
    artifacts_sha["change_log.csv"] = write_csv_utf8(changelog_csv_path, cl_headers, change_log)

    unit_map_doc = {
        "schema_version": "sdc-unit-mapping/v1",
        "total_events": len(unit_mappings),
        "successful_conversions": sum(1 for u in unit_mappings if u["round_trip_ok"] and u["converted_value"] is not None),
        "failed_or_unconverted": sum(1 for u in unit_mappings if not u["round_trip_ok"] or u["converted_value"] is None),
        "all_conversions_round_trip_ok": all(u["round_trip_ok"] for u in unit_mappings if u["converted_value"] is not None),
        "entries": unit_mappings,
    }
    artifacts_sha["unit_mapping.json"] = write_json_utf8(out_dir / "unit_mapping.json", unit_map_doc)

    dup_doc = {
        "schema_version": "sdc-duplicate-groups/v1",
        "primary_key": pk_cols,
        "on_conflict_policy": on_conflict,
        "keyless_duplicate_policy": keyless_policy,
        "counts": {
            "exact_duplicate_groups": len(duplicate_groups["exact_duplicates"]),
            "exact_duplicate_rows_removed": partition_counts["exact_duplicate_removed"],
            "keyless_exact_duplicate_groups": len(duplicate_groups["keyless_exact_duplicates_preserved"]),
            "keyless_exact_duplicate_extra_rows": sum(
                int(g.get("extra_rows", 0)) for g in duplicate_groups["keyless_exact_duplicates_preserved"]
            ),
            "consistent_near_duplicate_groups": len(duplicate_groups["consistent_near_duplicates"]),
            "near_duplicate_rows_removed": partition_counts["near_duplicate_removed"],
            "pk_conflict_groups": len(duplicate_groups["pk_conflicts"]),
            "conflict_isolated_rows": partition_counts["conflict_isolated"],
        },
        **duplicate_groups,
    }
    artifacts_sha["duplicate_groups.json"] = write_json_utf8(out_dir / "duplicate_groups.json", dup_doc)

    cell_audit_doc = {
        "schema_version": "sdc-cell-audit/v1",
        "canonical_columns": canonical_headers_ordered,
        "column_semantic_summary": col_semantic_summary,
        "per_metric_summary": per_metric_summary,
        "suspected_sentinels": suspected_sentinel_events,
        "advisory_outliers": advisory_outliers,
        "manual_review_queue": manual_review_queue,
    }
    artifacts_sha["cell_audit_summary.json"] = write_json_utf8(out_dir / "cell_audit_summary.json", cell_audit_doc)

    artifacts_sha["cleaning_rules.json"] = write_json_utf8(out_dir / "cleaning_rules.json", rules)

    run_manifest = {
        "schema_version": "sdc-run-manifest/v1",
        "skill": {"name": SKILL_NAME, "version": SKILL_VERSION},
        "case_id": rules.get("case_id", "standalone_case"),
        "executed_at_utc": _utc_now(),
        "python_version": sys.version.split()[0],
        "deterministic": True,
        "random_seed": None,
        "guardrails": guard,
        "inputs": input_manifests,
        "skipped_sheets": rules.get("skipped_sheets", []),
        "skipped_tables": rules.get("skipped_tables", []),
        "inferred_rules_audit": rules.get("inferred_rules_audit", []),
        "compiler_warnings": rules.get("compiler_warnings", []),
        "storage_diagnostics": storage_diagnostics,
        "header_mappings": header_mappings_all,
        "canonical_columns": canonical_headers_ordered,
        "cleaned_filename": cleaned_filename,
        "output_schema_mode": schema_mode,
        "row_accounting": {
            "raw_data_rows": len(all_rows),
            "cleaned_rows": partition_counts["kept"],
            "exact_duplicate_removed": partition_counts["exact_duplicate_removed"],
            "near_duplicate_removed": partition_counts["near_duplicate_removed"],
            "quarantined": partition_counts["quarantined"],
            "conflict_isolated": partition_counts["conflict_isolated"],
            "preamble_lines_separated": sum(len(d["preamble_lines"]) for d in storage_diagnostics),
            "footer_lines_separated": sum(len(d["footer_lines"]) for d in storage_diagnostics),
        },
        "change_log_count": len(change_log),
        "manual_review_count": len(manual_review_queue),
        "outputs_sha256": artifacts_sha,
    }
    write_json_utf8(out_dir / "run_manifest.json", run_manifest)
    return run_manifest


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Stage 2: Execute deterministic cleaning pipeline from cleaning_rules.json.")
    parser.add_argument("--rules", required=True, help="Path to validated cleaning_rules.json.")
    parser.add_argument("--out-dir", required=True, help="Directory to write cleaned artifacts.")
    parser.add_argument("--work-dir", default=None, help="Optional work directory.")
    args = parser.parse_args(argv)

    rules = read_yaml_or_json(Path(args.rules))
    manifest = execute_cleaning(rules, out_dir=Path(args.out_dir), work_dir=Path(args.work_dir) if args.work_dir else None)
    print(
        json.dumps(
            {
                "status": "ok",
                "out_dir": args.out_dir,
                "row_accounting": manifest["row_accounting"],
                "change_log_count": manifest["change_log_count"],
                "manual_review_count": manifest["manual_review_count"],
            },
            ensure_ascii=False,
            indent=2,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
