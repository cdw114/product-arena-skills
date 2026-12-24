"""Deterministic scientific table cleaner with typed semantic comparison, frozen unit view, strict types, and audit trail."""

from __future__ import annotations

import datetime
import math
import re
import statistics
import unicodedata
from collections import Counter, defaultdict
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple

from io_probe import (
    encode_canonical,
    has_bad_control_or_replacement,
    normalize_middledot_decimal,
    read_json,
    repair_mojibake_text,
    require,
    validate_source_tag,
    write_csv,
    write_json,
)
from units import canonicalize_unit, convert_decimal, format_decimal, is_recognized_unit, quantize_checked

_EXCEL_ERRORS = {"#div/0!", "#n/a", "#value!", "#ref!", "#name?", "#num!", "#null!"}
_DEFAULT_ND = {"nd", "n.d.", "not detected", "non-detect", "nondetect", "undetected"}
_DEFAULT_BLOD = {"<lod", "<loq", "bdl", "blq", "below lod", "below loq", "below detection limit"}
_DEFAULT_MISSING = {"", "na", "n/a", "nr", "n/r", "null", "none", "nan", "-", "--", "—", "missing", "unreported", "not reported"}
_RESERVED_COLS = {"_row_id", "_source", "_line", "_line_end", "_overflow", "_null_cols", "_blob_cols"}
_RESERVED_OUT_FILES = {
    "result.json", "quality_report.json", "quality_report.md", "checks.json", "state.json",
    "plan.json", "effective_plan.json", "replay.md", "change_log.jsonl", "row_decisions.csv", "unit_mapping.json",
    "duplicate_groups.json", "conflicts.csv", "quarantine.csv", "mirrors.json", "published_manifest.json",
    "publish_recipe.json", "reproduce_cleaning.py", "field_catalog.csv", "schema.sql",
}
_VALID_DTYPES = {"id", "number", "integer", "date", "datetime", "string"}

_CENSOR_INEQ_RE = re.compile(r"^\s*(<=|<|>=|>|≤|≥)\s*(.+)$")
_CENSOR_TOK_RE = re.compile(r"^\s*(<=|<|>=|>|≤|≥)?\s*(?:lod|loq|llod|lloq|ulq|uloq|dl|ql)\s*[\(:=]?\s*([+-]?(?:\d{1,3}(?:,\d{3})+|\d+)(?:[.,]\d+)?|\.\d+)\s*([^\)\s]*)\)?\s*$", re.IGNORECASE)
_SCI_X10_RE = re.compile(r"^([+-]?(?:\d+(?:\.\d+)?|\.\d+))\s*[×xX\*]\s*10\s*\^?\s*([+-]?\d+|[⁻⁺⁰¹²³⁴⁵⁶⁷⁸⁹]+)\s*(.*)$")
_PLAIN_NUM_RE = re.compile(r"^([+-]?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?|[+-]?\.\d+)(?:([eE][+-]?\d+))?\s*(.*)$")
_EURO_COMMA_FULL_RE = re.compile(r"^([+-]?(?:\d{1,3}(?:\.\d{3})+|\d+),\d+)(?:([eE][+-]?\d+))?(?:\s+(.*))?$")
_AMBIG_COMMA_RE = re.compile(r"^([+-]?\d+,\d+)(?:\s+(.*))?$")
_MEAN_SD_RE = re.compile(r"^\s*([+-]?(?:\d+(?:\.\d+)?|\.\d+))\s*(?:±|\+/-|\+-)\s*(\d+(?:\.\d+)?|\.\d+)(?:\s+(.+?)|([°%][A-Za-z]?))?\s*$")
_MED_IQR_RE = re.compile(
    r"^\s*([+-]?(?:\d+(?:\.\d+)?|\.\d+))\s*[\(\[]\s*([+-]?(?:\d+(?:\.\d+)?|\.\d+))\s*(?:,|to|–|—|\s+-\s+|(?<=[\d.])-(?=[+-]?[\d.]))\s*([+-]?(?:\d+(?:\.\d+)?|\.\d+))\s*[\)\]]\s*(?:(.+?))?\s*$",
    re.IGNORECASE,
)
_RANGE_INTERVAL_RE = re.compile(
    r"^\s*[\[\(]?\s*([+-]?(?:\d+(?:\.\d+)?|\.\d+))\s*(?:,|~|～|to|–|—|\s+-\s+|(?<=[\d.])-(?=[+-]?[\d.]))\s*([+-]?(?:\d+(?:\.\d+)?|\.\d+))\s*[\]\)]?\s*(?:(.+?))?\s*$",
    re.IGNORECASE,
)
_AMBIG_DATE_RE = re.compile(r"^(\d{1,2})[/\-.](\d{1,2})[/\-.](\d{4})$")
_SUPERSCRIPT_MAP = str.maketrans("⁻⁺⁰¹²³⁴⁵⁶⁷⁸⁹", "-+0123456789")
_FLIP_OP = {"<": ">", "<=": ">=", ">": "<", ">=": "<="}


def normalize_dtype(raw: Any) -> str:
    dt = str(raw or "string").strip().lower()
    if dt in ("number", "decimal", "num", "numeric", "float", "double", "real"):
        return "number"
    if dt in ("integer", "int", "int64"):
        return "integer"
    if dt in ("id", "identifier"):
        return "id"
    if dt == "date":
        return "date"
    if dt == "datetime":
        return "datetime"
    if dt in ("string", "str", "text", "cat", "category", "categorical"):
        return "string"
    raise ValueError(f"Unrecognized column dtype {raw!r}; allowed: {sorted(_VALID_DTYPES)} (plus decimal/float/int/category aliases).")


def _check_sentinels_no_zero(sentinels: List[Any], allow_zero: bool, label: str) -> None:
    if allow_zero:
        return
    for tok in sentinels:
        try:
            if Decimal(str(tok).strip()) == 0:
                raise ValueError(f"Zero-unit sentinel guard: '0' forbidden in sentinels for {label} without allow_zero_as_sentinel=true.")
        except InvalidOperation:
            pass


def _parse_strict_number(
    raw: str,
    *,
    decimal_mark: str = ".",
    custom_factors: Optional[List[Dict[str, Any]]] = None,
    extra_units: Optional[List[str]] = None,
) -> Tuple[Optional[Decimal], Optional[str], Optional[str]]:
    """Strict full-token numeric parser: rejects unverified trailing junk, handles .5, sci notation, and Euro decimal commas."""
    s = unicodedata.normalize("NFKC", raw).strip()
    s = s.replace("\u2212", "-").replace("\u2013", "-").replace("\u2014", "-")
    s, _ = normalize_middledot_decimal(s)
    if not s:
        return None, None, "empty"

    # Reject dangling exponent like '4e-' or '4e'
    if re.search(r"[eE][+-]?$", s):
        return None, None, "malformed_exponent"

    # Reject malformed comma groups like '1,2,3'
    if "," in s:
        num_part_probe = s.split()[0]
        if num_part_probe.count(",") >= 2 and (decimal_mark == "," or not re.match(r"^[+-]?\d{1,3}(?:,\d{3})+(?:\.\d+)?$", num_part_probe)):
            return None, None, "malformed_comma_number"

    # Explicit European decimal comma mode (X11: read ALL decimal digits without truncating 1,231 or 12,345 mg/L!)
    if decimal_mark == ",":
        m_ef = _EURO_COMMA_FULL_RE.match(s)
        if m_ef:
            num_c = m_ef.group(1).replace(".", "").replace(",", ".") + (m_ef.group(2) or "")
            rest_c = (m_ef.group(3) or "").strip()
            if rest_c and not is_recognized_unit(rest_c, custom_factors, extra_units):
                return None, None, "invalid_trailing_text"
            try:
                d = Decimal(num_c)
                return (d, rest_c or None, None) if d.is_finite() else (None, None, "nonfinite_numeric")
            except InvalidOperation:
                return None, None, "invalid_numeric"
        if "," in s:
            return None, None, "malformed_comma_number"
    else:
        # Undeclared comma in standard decimal='.' mode: flag ambiguous comma (12,34 mg/L or 1,234) rather than guessing or truncating (N14)!
        m_ac = _AMBIG_COMMA_RE.match(s)
        if m_ac:
            rest_c = (m_ac.group(2) or "").strip()
            if rest_c and not is_recognized_unit(rest_c, custom_factors, extra_units):
                return None, None, "invalid_trailing_text"
            return None, None, "ambiguous_decimal_comma"

    m_sci = _SCI_X10_RE.match(s)
    if m_sci:
        mant, exp_raw, rest = m_sci.group(1), m_sci.group(2).translate(_SUPERSCRIPT_MAP), m_sci.group(3).strip()
        if rest and not is_recognized_unit(rest, custom_factors, extra_units):
            return None, None, "invalid_trailing_text"
        try:
            d = Decimal(f"{mant}e{exp_raw}")
            return (d, rest or None, None) if d.is_finite() else (None, None, "nonfinite_numeric")
        except InvalidOperation:
            return None, None, "invalid_numeric"

    m_num = _PLAIN_NUM_RE.match(s)
    if m_num:
        num_str = m_num.group(1).replace(",", "") + (m_num.group(2) or "")
        rest = m_num.group(3).strip()
        # Reject trailing text unless it is an explicitly recognized/declared physical unit (blocks '12 ± 3', '7-9', '0.2*', '30%', '8 frogs')!
        if rest:
            # Never treat bare '%' as numeric prefix when column has no percentage unit context
            if rest == "%" and not any(u == "%" for u in (extra_units or [])):
                return None, None, "unexpected_percent_suffix"
            if not is_recognized_unit(rest, custom_factors, extra_units):
                return None, None, "invalid_trailing_text"
        try:
            d = Decimal(num_str)
            return (d, rest or None, None) if d.is_finite() else (None, None, "nonfinite_numeric")
        except InvalidOperation:
            return None, None, "invalid_numeric"
    return None, None, "invalid_numeric"


def _normalize_column_spec(name: str, spec: Dict[str, Any]) -> Dict[str, Any]:
    require(name not in _RESERVED_COLS, f"Column name {name!r} is reserved for internal provenance.")
    dt = normalize_dtype(spec.get("type") if spec.get("type") is not None else spec.get("dtype"))
    out = {
        "name": name,
        "type": dt,
        "meaning": str(spec.get("meaning") or spec.get("description") or ""),
        "basis": str(spec.get("basis") or spec.get("rule_id") or ""),
        "aliases": [str(a) for a in (spec.get("aliases") or [])],
        "source_unit": spec.get("source_unit"),
        "target_unit": spec.get("target_unit") or spec.get("unit"),
        "unit_column": spec.get("unit_column"),
        "molecular_weight_g_mol": spec.get("molecular_weight_g_mol"),
        "min": spec.get("min") if spec.get("min") is not None else spec.get("min_value"),
        "max": spec.get("max") if spec.get("max") is not None else spec.get("max_value"),
        "on_qc_fail": str(spec.get("on_qc_fail") or "flag_only"),
        "on_unit_error": str(spec.get("on_unit_error") or "flag_and_preserve"),
        "allowed_values": [str(x) for x in spec["allowed_values"]] if spec.get("allowed_values") is not None else None,
        "sentinels": [str(x) for x in (spec.get("sentinels") or [])],
        "allow_zero_as_sentinel": bool(spec.get("allow_zero_as_sentinel", False)),
        "strip_footnote_markers": bool(spec.get("strip_footnote_markers", False)),
        "decimal_mark": str(spec.get("decimal_mark") or "."),
        "date_format": spec.get("date_format"),
        "max_decimals": spec.get("max_decimals"),
        "scale_mode": str(spec.get("scale_mode") or "point").strip().lower(),
        "repair_mojibake_on_id": bool(spec.get("repair_mojibake_on_id", False)),
        "case_transform": (str(spec.get("case_transform")).strip().lower() if spec.get("case_transform") else None),
        "collapse_whitespace": bool(spec.get("collapse_whitespace", False)),
    }
    require(out["on_qc_fail"] in ("flag_only", "null_and_flag", "quarantine"), f"Invalid on_qc_fail for {name}: {out['on_qc_fail']}")
    require(out["on_unit_error"] in ("flag_and_preserve", "null_and_flag", "quarantine"), f"Invalid on_unit_error for {name}: {out['on_unit_error']}")
    require(out["scale_mode"] in ("point", "width", "difference"), f"Invalid scale_mode for {name}: {out['scale_mode']}; allowed: point, width, difference.")
    require(out["case_transform"] in (None, "upper", "lower"), f"Invalid case_transform for {name}: {out['case_transform']}")
    _check_sentinels_no_zero(out["sentinels"], out["allow_zero_as_sentinel"], f"column '{name}'")
    return out


def _validate_keep_policy(kp: Any) -> None:
    if kp is None:
        return
    if isinstance(kp, str):
        require(
            kp in ("conflict_isolate", "keep_all_flagged", "most_complete"),
            f"Invalid string deduplication.keep_policy {kp!r}; allowed: 'conflict_isolate', 'keep_all_flagged', 'most_complete', or dict.",
        )
        return
    require(isinstance(kp, dict), f"deduplication.keep_policy must be str or dict, got {type(kp).__name__}")
    strat = str(kp.get("strategy") or kp.get("mode") or "").strip().lower()
    require(strat in ("priority", "most_complete", "latest", "earliest"), f"Invalid keep_policy.strategy: {strat!r}")
    if strat == "priority":
        col = str(kp.get("column") or kp.get("by") or "").strip()
        order = kp.get("order") or kp.get("priority")
        require(bool(col) and isinstance(order, list) and len(order) > 0, "keep_policy strategy='priority' requires non-empty `column` (or `by`) and `order` list.")
    elif strat in ("latest", "earliest"):
        col = str(kp.get("column") or kp.get("by") or "").strip()
        require(bool(col), f"keep_policy strategy={strat!r} requires non-empty `column` (or `by`).")
    if kp.get("then") is not None:
        _validate_keep_policy(kp["then"])


def validate_plan(plan: Dict[str, Any]) -> None:
    require(isinstance(plan, dict), "Plan must be a JSON object.")
    require(not plan.get("_draft_requires_review"), "Draft plan still has `_draft_requires_review: true`; read /input/ dictionary & workorder, complete plan.json rules, and remove `_draft_requires_review`.")
    require(bool(plan.get("case_id")), "Plan missing `case_id`.")
    require(isinstance(plan.get("sources"), dict) and bool(plan["sources"]), "Plan missing non-empty `sources`.")
    for tag, spec in plan["sources"].items():
        validate_source_tag(tag)
        if isinstance(spec, dict) and not spec.get("file") and isinstance(spec.get("path"), str):
            spec["file"] = spec.pop("path")
        require(
            isinstance(spec, dict) and isinstance(spec.get("file"), str) and bool(spec["file"].strip()),
            f"Source {tag!r} in `sources` must be an object with a non-empty `file` path (valid existing tags: {sorted(k for k, v in plan['sources'].items() if isinstance(v, dict) and v.get('file'))}).",
        )
    require(isinstance(plan.get("stack"), list) and bool(plan["stack"]), "Plan missing non-empty `stack`.")
    require(len(set(plan["stack"])) == len(plan["stack"]), f"Duplicate source tag in `stack`: {plan['stack']}")
    for tag in plan["stack"]:
        require(tag in plan["sources"], f"Stack source {tag!r} not declared in `sources`.")
    basis = str(plan.get("basis") or "").strip()
    require(len(basis) >= 8 and basis.lower() not in ("todo", "tbd", "placeholder") and "todo" not in basis.lower(), "Plan `basis` must cite actual dictionary/workorder authority (>= 8 chars).")

    out_fn = str(plan.get("output_filename") or "cleaned_data.csv").strip().replace("\\", "/")
    require(".." not in Path(out_fn).parts and out_fn.lower().endswith(".csv"), f"output_filename must be a safe .csv filename, got {out_fn!r}")
    if "/" in out_fn:
        out_fn = Path(out_fn).name
        plan["output_filename"] = out_fn
    require(bool(out_fn) and out_fn.lower() not in _RESERVED_OUT_FILES, f"output_filename {out_fn!r} collides with reserved pipeline output.")

    guard = plan.get("guardrails") or {}
    gran = str(guard.get("data_granularity") or "published_aggregate_table").strip() or "published_aggregate_table"
    allow_imp = bool(guard.get("allow_imputation", False))
    if allow_imp:
        require(
            bool(guard.get("workorder_authorized_imputation")) and bool(str(guard.get("imputation_justification") or "").strip()),
            "GUARDRAIL VIOLATION: allow_imputation=true requires workorder_authorized_imputation=true and imputation_justification.",
        )

    _check_sentinels_no_zero(list(plan.get("sentinels") or []), bool(guard.get("allow_zero_as_sentinel", False)), "global sentinels")

    for cname, cspec in (plan.get("columns") or {}).items():
        require(isinstance(cspec, dict), f"Column spec for {cname!r} must be an object.")
        _normalize_column_spec(cname, cspec)

    seen_metric_keys: Dict[str, str] = {}
    for mname, mspec in (plan.get("metrics") or {}).items():
        require(isinstance(mspec, dict), f"Metric spec for {mname!r} must be an object.")
        mkey = str(mname).strip().lower()
        require(mkey not in seen_metric_keys, f"Case-insensitive metric collision: {seen_metric_keys.get(mkey)!r} and {mname!r}.")
        seen_metric_keys[mkey] = mname
        for a in mspec.get("aliases") or []:
            akey = str(a).strip().lower()
            require(akey not in seen_metric_keys or seen_metric_keys[akey] == mname, f"Metric alias collision: {a!r} collides with {seen_metric_keys.get(akey)!r}.")
            seen_metric_keys[akey] = mname
        oqf = str(mspec.get("on_qc_fail") or "flag_only")
        require(oqf in ("flag_only", "null_and_flag", "quarantine"), f"Invalid on_qc_fail for metric '{mname}': {oqf}")
        oue = str(mspec.get("on_unit_error") or "flag_and_preserve")
        require(oue in ("flag_and_preserve", "null_and_flag", "quarantine"), f"Invalid on_unit_error for metric '{mname}': {oue}")
        sm_m = str(mspec.get("scale_mode") or "point").strip().lower()
        require(sm_m in ("point", "width", "difference"), f"Invalid scale_mode for metric '{mname}': {sm_m}")
        _check_sentinels_no_zero(list(mspec.get("sentinels") or []), bool(mspec.get("allow_zero_as_sentinel", False)), f"metric '{mname}'")

    stack_set = set(plan["stack"])
    for m in plan.get("mirrors") or []:
        require(m.get("left") in plan["sources"] and m.get("right") in plan["sources"], f"Mirror source unknown: {m}")
        require(not (m["left"] in stack_set and m["right"] in stack_set), f"Mirror pair ({m['left']}, {m['right']}) cannot both be in `stack`.")

    dedup = plan.get("deduplication") or {}
    mode = str(dedup.get("mode") or "retain")
    on_conf = str(dedup.get("on_conflict") or "flag_and_isolate")
    require(mode in ("collapse", "retain", "reject"), f"Invalid deduplication.mode: {mode}")
    require(on_conf in ("flag_and_isolate", "keep_all_flagged"), f"Invalid deduplication.on_conflict: {on_conf}")
    _validate_keep_policy(dedup.get("keep_policy"))
    pk = dedup.get("primary_key") or []
    if mode == "collapse":
        require(isinstance(pk, list) and len(pk) > 0, "deduplication.mode='collapse' requires non-empty `primary_key`.")

    for sp in plan.get("composite_splits") or []:
        pat = str(sp.get("pattern") or "mean_plus_minus_sd")
        require(pat in ("mean_plus_minus_sd", "median_iqr", "range_interval"), f"Unsupported composite_split pattern: {pat}")
        tcols = list(sp.get("target_columns") or [])
        expected_n = 3 if pat == "median_iqr" else 2
        require(len(tcols) == expected_n and len(set(tcols)) == expected_n, f"composite_split {pat} requires {expected_n} distinct target_columns.")

    for chk in plan.get("cross_checks") or []:
        ctype = str(chk.get("type") or "")
        require(ctype in ("order", "le", "sum_check"), f"Unsupported cross_check type: {ctype!r}")
        require(isinstance(chk.get("columns"), list) and len(chk["columns"]) >= 2, f"cross_check requires >= 2 columns: {chk}")

    drop_cols = plan.get("drop_columns")
    if drop_cols is not None:
        require(isinstance(drop_cols, list) and all(isinstance(c, str) and c.strip() for c in drop_cols), "drop_columns must be a list of non-empty column names.")
        v_alias_to_canon: Dict[str, str] = {}
        for cname, cspec in (plan.get("columns") or {}).items():
            v_alias_to_canon[str(cname).strip().lower()] = str(cname)
            if isinstance(cspec, dict):
                for a in cspec.get("aliases") or []:
                    v_alias_to_canon[str(a).strip().lower()] = str(cname)

        def _canon_key(col_name: Any) -> str:
            s = str(col_name).strip()
            return v_alias_to_canon.get(s.lower(), s).lower()

        drop_canon = {_canon_key(c) for c in drop_cols}
        protected_drop: Set[str] = {_canon_key(c) for c in pk}
        ls_cfg = plan.get("long_schema") or {}
        for k in ("metric_column", "value_column", "unit_column"):
            if ls_cfg.get(k):
                protected_drop.add(_canon_key(ls_cfg[k]))
        for cname, cspec in (plan.get("columns") or {}).items():
            if isinstance(cspec, dict) and cspec.get("unit_column"):
                protected_drop.add(_canon_key(cspec["unit_column"]))
        for sp in plan.get("composite_splits") or []:
            if sp.get("source_column"):
                protected_drop.add(_canon_key(sp["source_column"]))
            if sp.get("unit_column"):
                protected_drop.add(_canon_key(sp["unit_column"]))
            for tc in sp.get("target_columns") or []:
                protected_drop.add(_canon_key(tc))
        for chk in plan.get("cross_checks") or []:
            for cc in chk.get("columns") or []:
                protected_drop.add(_canon_key(cc))
        for m in plan.get("mirrors") or []:
            for mf in m.get("fields") or []:
                protected_drop.add(_canon_key(mf))
        bad_drop = sorted(drop_canon & protected_drop)
        require(not bad_drop, f"Cannot drop active primary_key/unit/split/check/mirror columns (including aliases): {bad_drop}")


def _validate_calendar_date(s: str, *, is_datetime: bool, fmt: Any) -> Tuple[Optional[str], Optional[str]]:
    fmts: List[str] = []
    if isinstance(fmt, str) and fmt.strip():
        fmts = [fmt.strip()]
    elif isinstance(fmt, list):
        fmts = [str(f).strip() for f in fmt if str(f).strip()]
    for f_one in fmts:
        try:
            dt = datetime.datetime.strptime(s, f_one)
            has_time = any(tok in f_one for tok in ("%H", "%I", "%M", "%S", "%f"))
            if is_datetime or has_time:
                if dt.microsecond or "%f" in f_one:
                    return dt.isoformat(), None
                return dt.isoformat(timespec="seconds"), None
            return dt.strftime("%Y-%m-%d"), None
        except ValueError:
            pass
    # Strict ISO date / datetime validation + unambiguous 4-digit-year-first YYYY/MM/DD or YYYY.MM.DD
    s_norm = s
    m_yfirst = re.match(r"^(\d{4})[/.](\d{1,2})[/.](\d{1,2})(?:([T ])(\d{1,2}):(\d{2})(?::(\d{2}))?)?$", s)
    if m_yfirst:
        y_i, m_i, d_i = int(m_yfirst.group(1)), int(m_yfirst.group(2)), int(m_yfirst.group(3))
        if m_yfirst.group(5) is not None:
            hh_i, mm_i, ss_i = int(m_yfirst.group(5)), int(m_yfirst.group(6)), int(m_yfirst.group(7) or 0)
            s_norm = f"{y_i:04d}-{m_i:02d}-{d_i:02d}T{hh_i:02d}:{mm_i:02d}:{ss_i:02d}"
        else:
            s_norm = f"{y_i:04d}-{m_i:02d}-{d_i:02d}"
    elif fmts:
        # When explicit non-ISO date_format(s) were supplied and none matched, still allow strict ISO YYYY-MM-DD
        pass
    try:
        if "T" in s_norm or (" " in s_norm and ":" in s_norm):
            dt = datetime.datetime.fromisoformat(s_norm.replace("Z", "+00:00"))
            return dt.isoformat(), None
        d = datetime.date.fromisoformat(s_norm)
        return d.isoformat(), None
    except ValueError:
        m_ad = _AMBIG_DATE_RE.match(s)
        if m_ad and int(m_ad.group(1)) <= 12 and int(m_ad.group(2)) <= 12 and int(m_ad.group(1)) != int(m_ad.group(2)):
            return None, "ambiguous_date_format"
        return None, "bad_date"


def _clean_single_source_rows(
    tag: str,
    raw_rows: List[Dict[str, Any]],
    src_headers: List[str],
    col_specs: Dict[str, Dict[str, Any]],
    canon_order: List[str],
    plan: Dict[str, Any],
    change_log: List[Dict[str, Any]],
    unit_mappings: List[Dict[str, Any]],
    manual_review: List[Dict[str, Any]],
    *,
    record_logs: bool = True,
) -> List[Dict[str, Any]]:
    """Clean one source deterministically, building exact semantic cell tuples and frozen unit views."""
    alias_to_canon: Dict[str, str] = {}
    for cn, cs in col_specs.items():
        alias_to_canon[cn.strip().lower()] = cn
        for a in cs["aliases"]:
            alias_to_canon[a.strip().lower()] = cn

    # Guard 1-to-1 header mapping per source (reject 'x'+'y' alias collision or 'pH'+'PH' case collision D06/D11!)
    mapped_headers: Dict[str, str] = {}
    for h in src_headers:
        cn = alias_to_canon.get(h.strip().lower(), h)
        require(cn not in _RESERVED_COLS, f"Source '{tag}' header {h!r} collides with reserved name.")
        require(cn not in mapped_headers, f"Source '{tag}' maps multiple headers ({mapped_headers.get(cn)!r} and {h!r}) to canonical column {cn!r}.")
        mapped_headers[cn] = h

    global_sentinels = {str(x).strip() for x in (plan.get("sentinels") or [])}
    pk_cols_set = set((plan.get("deduplication") or {}).get("primary_key") or [])
    custom_factors = plan.get("custom_unit_factors") or []
    long_schema = plan.get("long_schema") or {}
    metric_col = long_schema.get("metric_column")
    val_col = long_schema.get("value_column")
    long_unit_col = long_schema.get("unit_column")
    metrics_cfg: Dict[str, Dict[str, Any]] = {}
    metric_alias: Dict[str, str] = {}
    for mname, mspec in (plan.get("metrics") or {}).items():
        metrics_cfg[mname] = dict(mspec)
        metric_alias[mname.strip().lower()] = mname
        for a in mspec.get("aliases") or []:
            metric_alias[str(a).strip().lower()] = mname

    def emit(rid: str, ln: int, col: str, stage: str, action: str, raw_v: str, before_v: str, after_v: str, rationale: str) -> None:
        if record_logs and before_v != after_v:
            change_log.append(
                {
                    "row_id": rid,
                    "source": tag,
                    "line": ln,
                    "column": col,
                    "stage": stage,
                    "action": action,
                    "raw_value": raw_v,
                    "before_value": before_v,
                    "after_value": after_v,
                    "rationale": rationale,
                }
            )

    def note_review(item: Dict[str, Any]) -> None:
        manual_review.append(item)

    cleaned_rows: List[Dict[str, Any]] = []
    for idx, rec in enumerate(raw_rows, 1):
        rid = f"{tag}:{idx}"
        ln = int(rec.get("_line", idx))
        raw_cells_orig: Dict[str, str] = {}
        cells: Dict[str, str] = {c: "" for c in canon_order}
        null_cols_canon: Set[str] = set()
        blob_cols_canon: Set[str] = set()
        rec_nulls = set(rec.get("_null_cols") or [])
        rec_blobs = set(rec.get("_blob_cols") or [])
        for k, v in rec["cells"].items():
            cn = alias_to_canon.get(k.strip().lower(), k)
            if cn in cells:
                cells[cn] = str(v)
                raw_cells_orig[cn] = str(v)
                if k in rec_nulls:
                    null_cols_canon.add(cn)
                if k in rec_blobs:
                    blob_cols_canon.add(cn)
        for c in canon_order:
            raw_cells_orig.setdefault(c, "")

        row_obj: Dict[str, Any] = {
            "_row_id": rid,
            "_source": tag,
            "_line": ln,
            "raw_cells": raw_cells_orig,
            "cells": cells,
            "cell_status": {},
            "sem": {},  # Exact typed semantic comparison tuple per column!
            "effective_unit": {},
            "censor_notes": [],
            "flags": [],
            "quarantine_reasons": [],
            "metric_name": None,
        }

        if rec.get("_overflow"):
            row_obj["flags"].append("ragged_overflow_captured")
            note_review({"row_id": rid, "source": tag, "column": "_row", "issue": "ragged_overflow", "detail": f"Extra cells captured: {rec['_overflow']}"})
        if rec.get("_is_short"):
            row_obj["flags"].append("ragged_short_row")
            note_review({"row_id": rid, "source": tag, "column": "_row", "issue": "ragged_short", "detail": "Row had fewer cells than headers; padded with empty strings."})

        # Step 1: Conservative mojibake repair (protect IDs unless opted in!) + bad control/NUL/replacement check (I02, I14)
        for col in canon_order:
            v = cells[col]
            cs_tmp = col_specs.get(col)
            if col in blob_cols_canon:
                row_obj["flags"].append(f"{col}:sqlite_blob")
                note_review({"row_id": rid, "source": tag, "column": col, "issue": "sqlite_blob", "detail": f"Undecoded BLOB cell: {v}"})
            bad_c = has_bad_control_or_replacement(v)
            if bad_c["nul"] or bad_c["replacement"] or bad_c["control"]:
                row_obj["flags"].append(f"{col}:control_or_replacement_char")
                note_review({"row_id": rid, "source": tag, "column": col, "issue": "control_or_replacement_char", "detail": f"Post-decode control/NUL/replacement chars: {bad_c}"})
                row_obj["quarantine_reasons"].append(f"{col}:control_or_replacement_char")
            if cs_tmp and cs_tmp["type"] == "id" and not cs_tmp.get("repair_mojibake_on_id"):
                continue
            fixed, nfix = repair_mojibake_text(v)
            if nfix > 0:
                emit(rid, ln, col, "encoding", "mojibake_repaired", raw_cells_orig[col], v, fixed, f"Repaired {nfix} double-encoded scientific symbol(s).")
                cells[col] = fixed
                row_obj["flags"].append(f"{col}:mojibake_repaired")

        # Freeze unit view before processing numeric/censored columns so shared unit_column is order-independent
        raw_unit_view: Dict[str, str] = {c: cells[c].strip() for c in canon_order}
        pending_ucol_updates: Dict[str, List[Tuple[str, bool, Optional[str]]]] = defaultdict(list)
        declared_local_units = {canonicalize_unit(str(u))["canonical"] for u in (plan.get("declared_local_units") or []) if str(u).strip()}
        claimed_explicit_ucols: Set[str] = {str(cs_v["unit_column"]) for cs_v in col_specs.values() if cs_v.get("unit_column")}
        for sp_u in plan.get("composite_splits") or []:
            if sp_u.get("unit_column"):
                claimed_explicit_ucols.add(str(sp_u["unit_column"]))
        if long_unit_col:
            claimed_explicit_ucols.add(str(long_unit_col))
        canon_low_to_name: Dict[str, str] = {c.strip().lower(): c for c in canon_order}

        # Resolve per-row metric spec for long tables
        row_metric_spec: Optional[Dict[str, Any]] = None
        row_metric_name: Optional[str] = None
        if metric_col and metric_col in cells:
            mraw = cells[metric_col].strip()
            row_metric_name = metric_alias.get(mraw.lower(), mraw)
            if row_metric_name != mraw and mraw:
                emit(rid, ln, metric_col, "canonicalize", "metric_alias_mapped", raw_cells_orig[metric_col], cells[metric_col], row_metric_name, "Mapped metric alias.")
                cells[metric_col] = row_metric_name
            row_obj["metric_name"] = row_metric_name
            row_metric_spec = metrics_cfg.get(row_metric_name)
            if metrics_cfg and mraw and row_metric_spec is None:
                row_obj["flags"].append(f"{metric_col}:unknown_metric({mraw})")
                note_review({"row_id": rid, "source": tag, "column": metric_col, "issue": "unknown_metric", "raw_value": mraw, "detail": f"Metric {mraw!r} not declared in plan.metrics."})

        # Step 2: Clean each column
        for col in canon_order:
            cs = col_specs.get(col)
            if not cs:
                row_obj["cell_status"][col] = "valid_string"
                row_obj["sem"][col] = ("str", cells[col])
                continue
            orig_raw = raw_cells_orig[col]
            prev_cell = cells[col]
            cur = prev_cell.strip()
            if cur != prev_cell:
                emit(rid, ln, col, "format", "whitespace_trimmed", orig_raw, prev_cell, cur, "Trimmed whitespace.")
                cells[col] = cur

            dtype = cs["type"]
            is_long_val = bool(val_col and col == val_col)
            if is_long_val and row_metric_spec is not None:
                dtype = "number"

            if dtype == "id":
                if cur != "" and col not in null_cols_canon:
                    norm_id = cur
                    if cs.get("collapse_whitespace"):
                        norm_id = re.sub(r"\s+", " ", norm_id)
                    if cs.get("case_transform") == "upper":
                        norm_id = norm_id.upper()
                    elif cs.get("case_transform") == "lower":
                        norm_id = norm_id.lower()
                    if norm_id != cur:
                        emit(rid, ln, col, "format", "id_normalized", orig_raw, cur, norm_id, "Normalized identifier case/whitespace per rule.")
                        cur = norm_id
                        cells[col] = cur
                st = "sqlite_null" if col in null_cols_canon else ("missing_explicit" if cur == "" else "valid_id")
                row_obj["cell_status"][col] = st
                row_obj["sem"][col] = (st, cur)
                continue

            if dtype in ("date", "datetime"):
                low = cur.lower()
                if col in null_cols_canon:
                    row_obj["cell_status"][col] = "sqlite_null"
                    row_obj["sem"][col] = ("sqlite_null", "")
                elif low in _EXCEL_ERRORS:
                    emit(rid, ln, col, "missing", "excel_error_to_null", orig_raw, cur, "", "Date Excel error -> null.")
                    cells[col] = ""
                    row_obj["cell_status"][col] = "excel_error"
                    row_obj["sem"][col] = ("excel_error", low)
                elif cur == "" or low in _DEFAULT_MISSING:
                    if cur != "":
                        emit(rid, ln, col, "missing", "missing_token_to_null", orig_raw, cur, "", "Date missing token -> null.")
                        cells[col] = ""
                    row_obj["cell_status"][col] = "missing_explicit"
                    row_obj["sem"][col] = ("missing_explicit", low)
                else:
                    parsed_d, derr = _validate_calendar_date(cur, is_datetime=(dtype == "datetime"), fmt=cs["date_format"])
                    if parsed_d is not None:
                        if parsed_d != cur:
                            emit(rid, ln, col, "format", "date_parsed", orig_raw, cur, parsed_d, f"Parsed calendar {dtype}.")
                            cells[col] = parsed_d
                        row_obj["cell_status"][col] = f"valid_{dtype}"
                        row_obj["sem"][col] = (f"valid_{dtype}", parsed_d)
                    else:
                        row_obj["cell_status"][col] = "invalid_parse"
                        row_obj["sem"][col] = ("invalid_parse", cur)
                        row_obj["flags"].append(f"{col}:{derr}")
                        note_review({"row_id": rid, "source": tag, "column": col, "issue": derr or "bad_date", "raw_value": orig_raw, "detail": f"Invalid or ambiguous date: {orig_raw!r}"})
                continue

            if dtype not in ("number", "integer"):
                if col not in null_cols_canon and cur != "":
                    norm_s = cur
                    if cs.get("collapse_whitespace"):
                        norm_s = re.sub(r"\s+", " ", norm_s)
                    if cs.get("case_transform") == "upper":
                        norm_s = norm_s.upper()
                    elif cs.get("case_transform") == "lower":
                        norm_s = norm_s.lower()
                    if norm_s != cur:
                        emit(rid, ln, col, "format", "string_normalized", orig_raw, cur, norm_s, "Normalized string case/whitespace per rule.")
                        cur = norm_s
                        cells[col] = cur
                low = cur.lower()
                # Check explicit allowed_values BEFORE global missing words (N07: allowed category 'NA' or 'ND' is preserved!)
                if cs["allowed_values"] is not None and cur in cs["allowed_values"]:
                    row_obj["cell_status"][col] = "valid_string"
                    row_obj["sem"][col] = ("str", cur)
                    continue
                if col in null_cols_canon:
                    row_obj["cell_status"][col] = "sqlite_null"
                    row_obj["sem"][col] = ("sqlite_null", "")
                elif low in _EXCEL_ERRORS:
                    emit(rid, ln, col, "missing", "excel_error_to_null", orig_raw, cur, "", "Excel error -> null.")
                    cells[col] = ""
                    row_obj["cell_status"][col] = "excel_error"
                    row_obj["sem"][col] = ("excel_error", low)
                    row_obj["flags"].append(f"{col}:excel_error")
                elif cur == "" or low in _DEFAULT_MISSING:
                    if cur != "":
                        emit(rid, ln, col, "missing", "missing_token_to_null", orig_raw, cur, "", "Missing token -> null.")
                        cells[col] = ""
                    row_obj["cell_status"][col] = "missing_explicit"
                    row_obj["sem"][col] = ("missing_explicit", low)
                else:
                    if cs["allowed_values"] is not None and cur not in cs["allowed_values"]:
                        row_obj["flags"].append(f"{col}:disallowed_category")
                        note_review({"row_id": rid, "source": tag, "column": col, "issue": "disallowed_category", "raw_value": orig_raw, "detail": f"Not in {cs['allowed_values']}"})
                    row_obj["cell_status"][col] = "valid_string"
                    row_obj["sem"][col] = ("str", cur)
                continue

            # Numeric / integer column cleaning: merge metric spec ON TOP of column spec (N06 inheritance!)
            eff_spec = dict(cs)
            if is_long_val and row_metric_spec is not None:
                for mk, mv in row_metric_spec.items():
                    if mv is not None or mk in ("molecular_weight_g_mol", "min", "max"):
                        eff_spec[mk] = mv
            eff_sentinels = global_sentinels | set(cs["sentinels"]) | {str(x).strip() for x in ((row_metric_spec or {}).get("sentinels") or [])}
            allow_zero_sent = bool(cs["allow_zero_as_sentinel"] or (row_metric_spec or {}).get("allow_zero_as_sentinel", False))
            strip_fn = bool(cs["strip_footnote_markers"] or (row_metric_spec or {}).get("strip_footnote_markers", False))

            if col in null_cols_canon:
                row_obj["cell_status"][col] = "sqlite_null"
                row_obj["sem"][col] = ("sqlite_null", "")
                continue

            # Strip footnote markers BEFORE missing/ND/censor classification when authorized (N15: ND*, NA†, <50*)!
            work_val = cur
            if strip_fn:
                stripped = work_val.rstrip("*†‡§#").strip()
                if stripped != work_val and stripped:
                    emit(rid, ln, col, "format", "footnote_marker_stripped", orig_raw, work_val, stripped, "Stripped authorized footnote marker.")
                    cells[col] = stripped
                    row_obj["flags"].append(f"{col}:footnote_stripped")
                    work_val = stripped

            ucol = cs["unit_column"] or (long_unit_col if is_long_val else None)
            tgt_u = eff_spec.get("target_unit") or eff_spec.get("unit")
            col_u_raw = raw_unit_view.get(ucol) if (ucol and ucol in raw_unit_view) else None
            extra_allowed_u = [u for u in (col_u_raw, eff_spec.get("source_unit"), tgt_u) if u]

            def _sync_companion_fixed_ucol(to_u: str, converted: bool = True) -> None:
                """Keep an unattached companion `<col>_unit` label consistent with converted `target_unit` when fixed `source_unit` governs."""
                if ucol or not eff_spec.get("source_unit"):
                    return
                comp_col = canon_low_to_name.get(f"{col.strip().lower()}_unit")
                if not comp_col or comp_col not in raw_unit_view:
                    return
                if comp_col in claimed_explicit_ucols:
                    # Claimed by another column or composite_split: register our resulting unit so contradictory labels fail closed
                    pending_ucol_updates[comp_col].append((col, converted, to_u))
                    return
                if not converted:
                    return
                comp_raw = raw_unit_view[comp_col]
                if not comp_raw:
                    return
                comp_c = canonicalize_unit(comp_raw)["canonical"]
                src_c = canonicalize_unit(str(eff_spec["source_unit"]))["canonical"]
                if comp_c != to_u:
                    pending_ucol_updates[comp_col].append((col, True, to_u))
                    if comp_c != src_c:
                        row_obj["flags"].append(f"{col}:fixed_source_unit_overrides_unit_col")
                        note_review({
                            "row_id": rid,
                            "source": tag,
                            "column": comp_col,
                            "issue": "fixed_source_unit_overrides_unit_col",
                            "raw_value": comp_raw,
                            "detail": f"Column '{col}' converted via declared fixed source_unit '{eff_spec['source_unit']}' -> '{to_u}', overriding contradictory raw '{comp_col}'='{comp_raw}'.",
                        })

            def _sync_equiv_ucol() -> None:
                if ucol and tgt_u and col_u_raw:
                    tc = canonicalize_unit(tgt_u)["canonical"]
                    if tc and canonicalize_unit(col_u_raw)["canonical"] == tc:
                        pending_ucol_updates[ucol].append((col, True, tc))

            low = work_val.lower()
            if work_val == "" or low in _DEFAULT_MISSING:
                if cells[col] != "":
                    emit(rid, ln, col, "missing", "missing_token_to_null", orig_raw, cells[col], "", "Missing token -> null; no imputation.")
                    cells[col] = ""
                row_obj["cell_status"][col] = "missing_explicit"
                row_obj["sem"][col] = ("missing_explicit", low)
                _sync_equiv_ucol()
                continue

            if low in _EXCEL_ERRORS:
                emit(rid, ln, col, "missing", "excel_error_to_null", orig_raw, cells[col], "", "Excel error -> null; no imputation.")
                cells[col] = ""
                row_obj["cell_status"][col] = "excel_error"
                row_obj["sem"][col] = ("excel_error", low)
                row_obj["flags"].append(f"{col}:excel_error")
                _sync_equiv_ucol()
                continue

            if low in _DEFAULT_ND:
                emit(rid, ln, col, "missing", "not_detected_to_null", orig_raw, cells[col], "", "Classified as not_detected (distinct from 0 and missing).")
                cells[col] = ""
                row_obj["cell_status"][col] = "not_detected"
                row_obj["sem"][col] = ("not_detected", low)
                row_obj["censor_notes"].append(f"{col}:not_detected({orig_raw})")
                row_obj["flags"].append(f"{col}:not_detected")
                _sync_equiv_ucol()
                continue

            if low in _DEFAULT_BLOD:
                emit(rid, ln, col, "missing", "below_lod_to_null", orig_raw, cells[col], "", "Classified as below_lod without fabricating point value.")
                cells[col] = ""
                row_obj["cell_status"][col] = "below_lod"
                row_obj["sem"][col] = ("below_lod", "<", low, None)
                row_obj["censor_notes"].append(f"{col}:below_lod({orig_raw})")
                row_obj["flags"].append(f"{col}:below_lod")
                _sync_equiv_ucol()
                continue

            # Left/right censored inequality (<LOQ (0.05), <50, <1,234, <0.05 mg/L, >1000) — check explicit LOD/LOQ token syntax FIRST (X12)!
            cprobe, _ = normalize_middledot_decimal(work_val)
            m_ct = _CENSOR_TOK_RE.match(cprobe)
            m_ci = _CENSOR_INEQ_RE.match(cprobe) if not m_ct else None
            if m_ct or m_ci:
                if m_ct:
                    raw_op = (m_ct.group(1) or "<").replace("≤", "<=").replace("≥", ">=")
                    op = raw_op
                    lim_dec, lim_u, lim_err = _parse_strict_number(
                        f"{m_ct.group(2)} {m_ct.group(3)}".strip(),
                        decimal_mark=cs["decimal_mark"],
                        custom_factors=custom_factors,
                        extra_units=extra_allowed_u,
                    )
                else:
                    op = m_ci.group(1).replace("≤", "<=").replace("≥", ">=")
                    lim_dec, lim_u, lim_err = _parse_strict_number(
                        m_ci.group(2), decimal_mark=cs["decimal_mark"], custom_factors=custom_factors, extra_units=extra_allowed_u
                    )
                if lim_dec is None:
                    row_obj["cell_status"][col] = "invalid_parse"
                    row_obj["sem"][col] = ("invalid_parse", orig_raw)
                    row_obj["flags"].append(f"{col}:invalid_censor_{lim_err}")
                    note_review({"row_id": rid, "source": tag, "column": col, "issue": f"invalid_censor_{lim_err}", "raw_value": orig_raw, "detail": f"Unparseable censor bound: {orig_raw!r}"})
                    continue

                oue_c = str(eff_spec.get("on_unit_error") or "flag_and_preserve")
                # Check conflict between embedded censor unit and unit_column (U04/U05/X09)
                if lim_u and col_u_raw and canonicalize_unit(lim_u)["canonical"] != canonicalize_unit(col_u_raw)["canonical"]:
                    if ucol:
                        pending_ucol_updates[ucol].append((col, False, None if oue_c in ("null_and_flag", "quarantine") else "__unresolved__"))
                    row_obj["flags"].append(f"{col}:unit_source_conflict")
                    note_review({"row_id": rid, "source": tag, "column": col, "issue": "unit_source_conflict", "raw_value": orig_raw, "detail": f"Censor unit {lim_u!r} conflicts with unit column {col_u_raw!r}."})
                    if oue_c == "quarantine":
                        row_obj["quarantine_reasons"].append(f"{col}:unit_source_conflict")
                    elif oue_c == "null_and_flag":
                        emit(rid, ln, col, "unit", "unit_failed_nullified:unit_source_conflict", orig_raw, cells[col], "", f"Censor unit {lim_u!r} conflicts with '{col_u_raw}'.")
                        cells[col] = ""
                    row_obj["cell_status"][col] = "unit_conversion_failed"
                    row_obj["effective_unit"][col] = None
                    row_obj["sem"][col] = ("unit_source_conflict", op, format_decimal(lim_dec), lim_u, col_u_raw)
                    continue

                src_u = lim_u or col_u_raw or eff_spec.get("source_unit")
                if tgt_u and not src_u and ucol:
                    # Missing source unit on censor bound when unit_column declared (X09)
                    pending_ucol_updates[ucol].append((col, False, None if oue_c in ("null_and_flag", "quarantine") else "__unresolved__"))
                    row_obj["flags"].append(f"{col}:missing_source_unit")
                    note_review({"row_id": rid, "source": tag, "column": col, "issue": "missing_source_unit", "raw_value": orig_raw, "detail": f"Censor bound missing source unit for target {tgt_u!r}."})
                    if oue_c == "quarantine":
                        row_obj["quarantine_reasons"].append(f"{col}:missing_source_unit")
                    elif oue_c == "null_and_flag":
                        emit(rid, ln, col, "unit", "unit_failed_nullified:missing_source_unit", orig_raw, cells[col], "", f"Censor bound missing source unit for target {tgt_u!r}.")
                        cells[col] = ""
                    row_obj["cell_status"][col] = "unit_conversion_failed"
                    row_obj["effective_unit"][col] = None
                    row_obj["sem"][col] = ("unit_conversion_failed", op, format_decimal(lim_dec), None, "missing_source_unit")
                    continue

                conv_lim_exact = format_decimal(lim_dec)
                q_lim = quantize_checked(lim_dec, eff_spec.get("max_decimals"))
                conv_lim_disp = q_lim["exact_str"] if q_lim["rounding_to_zero_loss"] else q_lim["display_str"]
                censor_rtz = q_lim["rounding_to_zero_loss"]
                conv_u = canonicalize_unit(src_u)["canonical"] if src_u else (canonicalize_unit(tgt_u)["canonical"] if tgt_u else None)
                eff_op = op
                censor_conv_failed = False
                if src_u and tgt_u:
                    is_width_c = str(eff_spec.get("scale_mode") or "point").strip().lower() in ("width", "difference")
                    conv = convert_decimal(
                        lim_dec,
                        src_u,
                        tgt_u,
                        molecular_weight_g_mol=eff_spec.get("molecular_weight_g_mol"),
                        custom_factors=custom_factors,
                        max_decimals=eff_spec.get("max_decimals"),
                        is_interval_width=is_width_c,
                    )
                    if conv["ok"]:
                        conv_lim_exact = conv["exact_str"]
                        censor_rtz = bool(conv.get("rounding_to_zero_loss", False))
                        # Never turn a non-zero detection limit into <0 (X07)!
                        conv_lim_disp = conv["exact_str"] if censor_rtz else conv["converted_str"]
                        conv_u = conv["to_unit"]
                        if conv.get("slope_sign", 1) < 0:
                            eff_op = _FLIP_OP.get(op, op)
                        if ucol:
                            pending_ucol_updates[ucol].append((col, True, conv["to_unit"]))
                        else:
                            _sync_companion_fixed_ucol(conv["to_unit"])
                        if record_logs and conv["status"] not in ("identity", "identity_unverified_unit"):
                            um_c_rec: Dict[str, Any] = {
                                "kind": "censor_bound",
                                "row_id": rid,
                                "column": col,
                                "metric": row_metric_name if is_long_val else None,
                                "operator": eff_op,
                                "raw_value": format_decimal(lim_dec),
                                "from_unit": conv["from_unit"],
                                "to_unit": conv["to_unit"],
                                "exact_value": conv["exact_str"],
                                "converted_value": conv["converted_str"],
                                "formula": conv["formula"],
                                "round_trip_ok": conv["round_trip_ok"],
                                "round_trip_abs_err": conv["round_trip_abs_err"],
                                "rounding_to_zero_loss": censor_rtz,
                            }
                            if is_width_c:
                                um_c_rec["is_interval_width"] = True
                            unit_mappings.append(um_c_rec)
                    else:
                        censor_conv_failed = True
                        if ucol:
                            c_pres_u = None if oue_c in ("null_and_flag", "quarantine") else canonicalize_unit(src_u)["canonical"]
                            pending_ucol_updates[ucol].append((col, False, c_pres_u))
                        row_obj["flags"].append(f"{col}:censor_{conv['status']}")
                        note_review({"row_id": rid, "source": tag, "column": col, "issue": conv["status"], "raw_value": orig_raw, "detail": conv.get("detail", conv["status"])})
                        if oue_c == "quarantine":
                            row_obj["quarantine_reasons"].append(f"{col}:{conv['status']}")
                elif ucol and src_u:
                    pending_ucol_updates[ucol].append((col, False, canonicalize_unit(src_u)["canonical"]))
                elif not tgt_u and eff_spec.get("source_unit"):
                    _sync_companion_fixed_ucol(canonicalize_unit(str(eff_spec["source_unit"]))["canonical"], converted=False)
                if censor_rtz:
                    row_obj["flags"].append(f"{col}:censor_rounding_to_zero_loss")
                    note_review({"row_id": rid, "source": tag, "column": col, "issue": "rounding_to_zero_loss", "raw_value": orig_raw, "detail": f"Censor bound {eff_op}{conv_lim_exact} would round to 0 at max_decimals={eff_spec.get('max_decimals')}; preserved exact bound."})
                status_lbl = "below_lod" if eff_op.startswith("<") else "above_ulq"
                note = f"{col}:{status_lbl}({eff_op}{conv_lim_disp}{(' ' + conv_u) if conv_u else ''})"
                censor_cell_val = "" if (censor_conv_failed and oue_c == "null_and_flag") else f"{eff_op}{conv_lim_disp}"
                if cells[col] != censor_cell_val:
                    emit(rid, ln, col, "censor", f"{status_lbl}_bound_harmonized", orig_raw, cells[col], censor_cell_val, f"Harmonized censored inequality {note} while preserving inequality operator and excluding from point statistics.")
                    cells[col] = censor_cell_val
                row_obj["cell_status"][col] = status_lbl
                row_obj["effective_unit"][col] = conv_u
                row_obj["sem"][col] = (status_lbl, eff_op, conv_lim_exact, conv_u)
                row_obj["censor_notes"].append(note)
                row_obj["flags"].append(note)
                continue

            # Strict numeric parse BEFORE sentinel matching (prevents '-999 to 2' matching -999 sentinel!)
            dec_val, emb_u, parse_err = _parse_strict_number(
                work_val, decimal_mark=cs["decimal_mark"], custom_factors=custom_factors, extra_units=extra_allowed_u
            )
            if dec_val is None:
                row_obj["cell_status"][col] = "invalid_parse"
                row_obj["sem"][col] = ("invalid_parse", orig_raw)
                row_obj["flags"].append(f"{col}:{parse_err}")
                note_review({"row_id": rid, "source": tag, "column": col, "issue": parse_err or "invalid_numeric", "raw_value": orig_raw, "detail": f"Unparseable numeric cell: {orig_raw!r}"})
                continue

            # Declared numeric sentinel check (exact Decimal equality; zero protected by guard!)
            sent_match = False
            for st_tok in eff_sentinels:
                try:
                    if Decimal(st_tok) == dec_val and (dec_val != 0 or allow_zero_sent):
                        sent_match = True
                        break
                except InvalidOperation:
                    pass
            if sent_match:
                emit(rid, ln, col, "missing", "sentinel_to_null", orig_raw, cells[col], "", f"Declared sentinel {work_val} -> null; no imputation.")
                cells[col] = ""
                row_obj["cell_status"][col] = "sentinel_numeric"
                row_obj["sem"][col] = ("sentinel_numeric", format_decimal(dec_val))
                row_obj["flags"].append(f"{col}:sentinel_numeric({format_decimal(dec_val)})")
                _sync_equiv_ucol()
                continue

            # Strict integer check (N02: reject 12.5 in integer column!)
            if dtype == "integer" and dec_val != dec_val.to_integral_value():
                row_obj["cell_status"][col] = "invalid_parse"
                row_obj["sem"][col] = ("non_integer", format_decimal(dec_val))
                row_obj["flags"].append(f"{col}:non_integer_value")
                note_review({"row_id": rid, "source": tag, "column": col, "issue": "non_integer_value", "raw_value": orig_raw, "detail": f"Decimal {orig_raw!r} in integer column."})
                continue

            # Exact Decimal Unit Conversion with conflict & failure guards (U01-U04, U06-U08, X01-X10, V10, V11, X46)
            oue_p = str(eff_spec.get("on_unit_error") or "flag_and_preserve")
            if emb_u and col_u_raw and canonicalize_unit(emb_u)["canonical"] != canonicalize_unit(col_u_raw)["canonical"]:
                if ucol:
                    pending_ucol_updates[ucol].append((col, False, None if oue_p in ("null_and_flag", "quarantine") else "__unresolved__"))
                row_obj["flags"].append(f"{col}:unit_source_conflict")
                note_review({"row_id": rid, "source": tag, "column": col, "issue": "unit_source_conflict", "raw_value": orig_raw, "detail": f"Embedded unit {emb_u!r} conflicts with unit column {col_u_raw!r}."})
                if oue_p == "null_and_flag":
                    emit(rid, ln, col, "unit", "unit_failed_nullified:unit_source_conflict", orig_raw, cells[col], "", f"Embedded unit {emb_u!r} conflicts with '{col_u_raw}'.")
                    cells[col] = ""
                elif oue_p == "quarantine":
                    row_obj["quarantine_reasons"].append(f"{col}:unit_source_conflict")
                row_obj["cell_status"][col] = "unit_conversion_failed"
                row_obj["effective_unit"][col] = None
                row_obj["sem"][col] = ("unit_source_conflict", format_decimal(dec_val), emb_u, col_u_raw)
                continue

            # No target_unit AND no unit_column, yet value carries embedded unit (X10): never strip units into bare numbers!
            if emb_u and not tgt_u and not ucol:
                eu_canon = canonicalize_unit(emb_u)["canonical"]
                row_obj["flags"].append(f"{col}:embedded_unit_without_target")
                note_review({"row_id": rid, "source": tag, "column": col, "issue": "embedded_unit_without_target", "raw_value": orig_raw, "detail": f"Embedded unit {emb_u!r} present with no target_unit or unit_column; preserved raw token to prevent silent dimension loss."})
                row_obj["cell_status"][col] = "unharmonized_embedded_unit"
                row_obj["effective_unit"][col] = eu_canon
                row_obj["sem"][col] = ("unharmonized_embedded_unit", format_decimal(dec_val), eu_canon)
                continue

            src_u = emb_u or col_u_raw or eff_spec.get("source_unit")
            final_dec = dec_val
            eff_unit_canon = canonicalize_unit(src_u)["canonical"] if src_u else (canonicalize_unit(tgt_u)["canonical"] if tgt_u else None)
            rtz_loss = False
            unverified_unit_flag = False
            snap_cell_before = cells[col]
            cl_idx_before = len(change_log)
            um_idx_before = len(unit_mappings)

            if tgt_u and not src_u and not ucol:
                eff_unit_canon = canonicalize_unit(tgt_u)["canonical"]
            elif tgt_u and not src_u and ucol:
                pending_ucol_updates[ucol].append((col, False, None if oue_p in ("null_and_flag", "quarantine") else "__unresolved__"))
                row_obj["flags"].append(f"{col}:missing_source_unit")
                note_review({"row_id": rid, "source": tag, "column": col, "issue": "missing_source_unit", "raw_value": orig_raw, "detail": f"Target unit {tgt_u!r} required, but both embedded unit and '{ucol}' are blank."})
                if oue_p == "null_and_flag":
                    emit(rid, ln, col, "unit", "unit_failed_nullified:missing_source_unit", orig_raw, cells[col], "", f"Missing source unit for target {tgt_u!r}.")
                    cells[col] = ""
                elif oue_p == "quarantine":
                    row_obj["quarantine_reasons"].append(f"{col}:missing_source_unit")
                row_obj["cell_status"][col] = "unit_conversion_failed"
                row_obj["effective_unit"][col] = None
                row_obj["sem"][col] = ("unit_conversion_failed", format_decimal(dec_val), None, "missing_source_unit")
                continue
            elif src_u and tgt_u:
                is_width_p = str(eff_spec.get("scale_mode") or "point").strip().lower() in ("width", "difference")
                conv = convert_decimal(
                    dec_val,
                    src_u,
                    tgt_u,
                    molecular_weight_g_mol=eff_spec.get("molecular_weight_g_mol"),
                    custom_factors=custom_factors,
                    max_decimals=eff_spec.get("max_decimals"),
                    is_interval_width=is_width_p,
                )
                if conv["ok"]:
                    final_dec = conv["converted_decimal"]
                    eff_unit_canon = conv["to_unit"]
                    rtz_loss = bool(conv.get("rounding_to_zero_loss", False))
                    if ucol:
                        pending_ucol_updates[ucol].append((col, True, conv["to_unit"]))
                    else:
                        _sync_companion_fixed_ucol(conv["to_unit"])
                    if conv["status"] == "identity_unverified_unit":
                        if eff_unit_canon not in declared_local_units:
                            unverified_unit_flag = True
                        row_obj["flags"].append(f"{col}:unverified_unit({conv['to_unit']})")
                        note_review({"row_id": rid, "source": tag, "column": col, "issue": "unverified_unit", "raw_value": orig_raw, "detail": conv.get("detail", "")})
                    elif conv["status"] != "identity":
                        if record_logs:
                            um_p_rec: Dict[str, Any] = {
                                "kind": "point_value",
                                "row_id": rid,
                                "column": col,
                                "metric": row_metric_name if is_long_val else None,
                                "raw_value": format_decimal(dec_val),
                                "from_unit": conv["from_unit"],
                                "to_unit": conv["to_unit"],
                                "exact_value": conv["exact_str"],
                                "converted_value": conv["converted_str"],
                                "formula": conv["formula"],
                                "round_trip_ok": conv["round_trip_ok"],
                                "round_trip_abs_err": conv["round_trip_abs_err"],
                                "rounding_to_zero_loss": rtz_loss,
                            }
                            if is_width_p:
                                um_p_rec["is_interval_width"] = True
                            unit_mappings.append(um_p_rec)
                        emit(rid, ln, col, "unit", conv["status"], orig_raw, cells[col], conv["converted_str"], f"{conv['from_unit']} -> {conv['to_unit']} ({conv['formula']})")
                        cells[col] = conv["converted_str"]
                    if rtz_loss:
                        row_obj["flags"].append(f"{col}:rounding_to_zero_loss")
                        note_review({"row_id": rid, "source": tag, "column": col, "issue": "rounding_to_zero_loss", "raw_value": orig_raw, "detail": f"Non-zero {conv['exact_str']} {conv['to_unit']} rounded to 0 at max_decimals={eff_spec.get('max_decimals')}."})
                else:
                    if ucol:
                        p_pres_u = None if oue_p in ("null_and_flag", "quarantine") else canonicalize_unit(src_u)["canonical"]
                        pending_ucol_updates[ucol].append((col, False, p_pres_u))
                    row_obj["flags"].append(f"{col}:{conv['status']}")
                    note_review({"row_id": rid, "source": tag, "column": col, "issue": conv["status"], "raw_value": orig_raw, "detail": conv.get("detail", conv["status"])})
                    if oue_p == "null_and_flag":
                        emit(rid, ln, col, "unit", f"unit_failed_nullified:{conv['status']}", orig_raw, cells[col], "", conv.get("detail", conv["status"]))
                        cells[col] = ""
                    elif oue_p == "quarantine":
                        row_obj["quarantine_reasons"].append(f"{col}:{conv['status']}")
                    row_obj["cell_status"][col] = "unit_conversion_failed"
                    row_obj["effective_unit"][col] = canonicalize_unit(src_u)["canonical"]
                    row_obj["sem"][col] = ("unit_conversion_failed", format_decimal(dec_val), canonicalize_unit(src_u)["canonical"], conv["status"])
                    continue  # STOP before target-domain QC (U03)!
            elif ucol and src_u:
                pending_ucol_updates[ucol].append((col, False, canonicalize_unit(src_u)["canonical"]))
            elif not tgt_u and eff_spec.get("source_unit"):
                _sync_companion_fixed_ucol(canonicalize_unit(str(eff_spec["source_unit"]))["canonical"], converted=False)

            # Universal rounding-to-zero protection on ALL numeric branches (no-unit X06, identity X07, converted U06)
            q_fin = quantize_checked(final_dec, eff_spec.get("max_decimals"))
            if q_fin["rounding_to_zero_loss"] and not rtz_loss:
                rtz_loss = True
                row_obj["flags"].append(f"{col}:rounding_to_zero_loss")
                note_review({"row_id": rid, "source": tag, "column": col, "issue": "rounding_to_zero_loss", "raw_value": orig_raw, "detail": f"Non-zero {q_fin['exact_str']} would round to 0 at max_decimals={eff_spec.get('max_decimals')}; preserved exact value."})

            # Layer 1 physical / domain bounds check (ONLY on successfully standardized units!)
            min_v = eff_spec.get("min") if eff_spec.get("min") is not None else eff_spec.get("min_value")
            max_v = eff_spec.get("max") if eff_spec.get("max") is not None else eff_spec.get("max_value")
            qc_action = str(eff_spec.get("on_qc_fail") or cs["on_qc_fail"])
            qc_fail = (min_v is not None and final_dec < Decimal(str(min_v))) or (max_v is not None and final_dec > Decimal(str(max_v)))
            if qc_fail:
                row_obj["flags"].append(f"{col}:qc_bound_violation")
                note_review({"row_id": rid, "source": tag, "column": col, "issue": "qc_bound_violation", "raw_value": orig_raw, "detail": f"Value {format_decimal(final_dec)} outside [{min_v}, {max_v}]"})
                if qc_action == "null_and_flag":
                    emit(rid, ln, col, "qc", "qc_bound_nullified", orig_raw, cells[col], "", f"Outside [{min_v}, {max_v}] -> null per on_qc_fail=null_and_flag.")
                    cells[col] = ""
                    row_obj["cell_status"][col] = "qc_hard_bound"
                    row_obj["effective_unit"][col] = eff_unit_canon
                    row_obj["sem"][col] = ("qc_hard_bound", format_decimal(final_dec), eff_unit_canon)
                    continue
                if qc_action == "quarantine":
                    row_obj["quarantine_reasons"].append(f"{col}:qc_bound_violation({format_decimal(final_dec)})")

            fmt_v = q_fin["exact_str"] if (rtz_loss and cells[col] == snap_cell_before) else q_fin["display_str"]
            if fmt_v != cells[col]:
                emit(rid, ln, col, "format", "numeric_normalized", orig_raw, cells[col], fmt_v, "Normalized numeric representation.")
                cells[col] = fmt_v
            row_obj["effective_unit"][col] = eff_unit_canon
            if qc_fail:
                row_obj["cell_status"][col] = "qc_flagged"
                row_obj["sem"][col] = ("qc_flagged", format_decimal(final_dec), eff_unit_canon)
            elif rtz_loss:
                # Non-zero precision was preserved unrounded (e.g. 0.0004 kept exact); keep valid_numeric for honest column stats while flagging review!
                row_obj["cell_status"][col] = "valid_numeric" if fmt_v == q_fin["exact_str"] else "rounding_to_zero_loss"
                row_obj["sem"][col] = ("num" if fmt_v == q_fin["exact_str"] else "rounding_to_zero_loss", format_decimal(final_dec), eff_unit_canon)
            elif unverified_unit_flag:
                row_obj["cell_status"][col] = "unverified_unit"
                row_obj["sem"][col] = ("unverified_unit", format_decimal(final_dec), eff_unit_canon)
            elif is_long_val and metrics_cfg and row_metric_spec is None:
                row_obj["cell_status"][col] = "unknown_metric_value"
                row_obj["sem"][col] = ("unknown_metric_value", format_decimal(final_dec), eff_unit_canon)
            else:
                st_ok = "true_zero" if final_dec == 0 else "valid_numeric"
                row_obj["cell_status"][col] = st_ok
                row_obj["sem"][col] = ("num", format_decimal(final_dec), eff_unit_canon)

        # Step 3: Composite splits (validate target QC, affine-safe interval width on ± SD, update cell_status & sem, preserve source on failure!)
        for sp in plan.get("composite_splits") or []:
            scol = sp["source_column"]
            tcols = list(sp["target_columns"])
            pat = str(sp.get("pattern") or "mean_plus_minus_sd")
            raw_comp = cells.get(scol, "").strip()
            for tc in tcols:
                cells.setdefault(tc, "")
                row_obj["cell_status"].setdefault(tc, "missing_explicit")
                row_obj["sem"].setdefault(tc, ("missing_explicit", ""))
            if not raw_comp:
                continue
            sp_ucol = sp.get("unit_column")
            col_u_sp = raw_unit_view.get(sp_ucol) if (sp_ucol and sp_ucol in raw_unit_view) else None
            extra_sp_u = [u for u in (col_u_sp, sp.get("source_unit"), sp.get("target_unit")) if u]
            split_vals: Optional[List[Decimal]] = None
            emb_u_sp: Optional[str] = None
            if pat == "mean_plus_minus_sd":
                m = _MEAN_SD_RE.match(raw_comp)
                if m:
                    tail_u = (m.group(3) or m.group(4) or "").strip()
                    if not tail_u or is_recognized_unit(tail_u, custom_factors, extra_sp_u):
                        split_vals = [Decimal(m.group(1)), Decimal(m.group(2))]
                        emb_u_sp = tail_u or None
            elif pat == "median_iqr":
                m = _MED_IQR_RE.match(raw_comp)
                if m:
                    tail_u = (m.group(4) or "").strip()
                    if not tail_u or is_recognized_unit(tail_u, custom_factors, extra_sp_u):
                        v_med, v_lo, v_hi = Decimal(m.group(1)), Decimal(m.group(2)), Decimal(m.group(3))
                        if v_lo <= v_med <= v_hi:
                            split_vals = [v_med, v_lo, v_hi]
                            emb_u_sp = tail_u or None
                        else:
                            row_obj["flags"].append(f"{scol}:median_iqr_order_invalid")
                            note_review({"row_id": rid, "source": tag, "column": scol, "issue": "median_iqr_order_invalid", "raw_value": raw_comp, "detail": f"Expected lower<=median<=upper, got {v_lo}, {v_med}, {v_hi}"})
            elif pat == "range_interval":
                m = _RANGE_INTERVAL_RE.match(raw_comp)
                if m:
                    tail_u = (m.group(3) or "").strip()
                    if not tail_u or is_recognized_unit(tail_u, custom_factors, extra_sp_u):
                        v_a, v_b = Decimal(m.group(1)), Decimal(m.group(2))
                        if v_a <= v_b:
                            split_vals = [v_a, v_b]
                            emb_u_sp = tail_u or None
                        else:
                            row_obj["flags"].append(f"{scol}:range_interval_order_invalid")
                            note_review({"row_id": rid, "source": tag, "column": scol, "issue": "range_interval_order_invalid", "raw_value": raw_comp, "detail": f"Expected lower<=upper in range interval, got {v_a}, {v_b}"})
            if split_vals is None:
                row_obj["flags"].append(f"{scol}:composite_split_failed")
                note_review({"row_id": rid, "source": tag, "column": scol, "issue": "composite_split_failed", "raw_value": raw_comp, "detail": f"Could not parse {pat} from {raw_comp!r}"})
                continue
            for idx_t, (tc, orig_dv) in enumerate(zip(tcols, split_vals)):
                t_spec = col_specs.get(tc) or {}
                dv = orig_dv
                t_ucol = sp_ucol or t_spec.get("unit_column")
                t_col_u_raw = raw_unit_view.get(t_ucol) if (t_ucol and t_ucol in raw_unit_view) else None
                tgt_u_t = sp.get("target_unit") or t_spec.get("target_unit")
                src_u_t = emb_u_sp or t_col_u_raw or sp.get("source_unit") or t_spec.get("source_unit")
                eff_u_t = canonicalize_unit(tgt_u_t)["canonical"] if tgt_u_t else (canonicalize_unit(src_u_t)["canonical"] if src_u_t else None)
                is_width_t = (pat == "mean_plus_minus_sd" and idx_t == 1) or (str(t_spec.get("scale_mode") or "point").strip().lower() in ("width", "difference"))
                oue_t = str(t_spec.get("on_unit_error") or "flag_and_preserve")
                conv_rtz = False

                if emb_u_sp and t_col_u_raw and canonicalize_unit(emb_u_sp)["canonical"] != canonicalize_unit(t_col_u_raw)["canonical"]:
                    if t_ucol:
                        pending_ucol_updates[t_ucol].append((tc, False, None if oue_t in ("null_and_flag", "quarantine") else "__unresolved__"))
                    row_obj["flags"].append(f"{tc}:unit_source_conflict")
                    note_review({"row_id": rid, "source": tag, "column": tc, "issue": "unit_source_conflict", "raw_value": raw_comp, "detail": f"Split unit {emb_u_sp!r} conflicts with unit column {t_col_u_raw!r}."})
                    if oue_t == "quarantine":
                        row_obj["quarantine_reasons"].append(f"{tc}:unit_source_conflict")
                    row_obj["cell_status"][tc] = "unit_conversion_failed"
                    row_obj["effective_unit"][tc] = None
                    row_obj["sem"][tc] = ("unit_source_conflict", format_decimal(orig_dv), emb_u_sp, t_col_u_raw)
                    continue

                if src_u_t and tgt_u_t:
                    mw_t = t_spec.get("molecular_weight_g_mol") if t_spec.get("molecular_weight_g_mol") is not None else sp.get("molecular_weight_g_mol")
                    conv_t = convert_decimal(
                        orig_dv,
                        src_u_t,
                        tgt_u_t,
                        molecular_weight_g_mol=mw_t,
                        custom_factors=custom_factors,
                        max_decimals=t_spec.get("max_decimals"),
                        is_interval_width=is_width_t,
                    )
                    if conv_t["ok"]:
                        dv = conv_t["converted_decimal"]
                        eff_u_t = conv_t["to_unit"]
                        conv_rtz = bool(conv_t.get("rounding_to_zero_loss", False))
                        if t_ucol:
                            pending_ucol_updates[t_ucol].append((tc, True, conv_t["to_unit"]))
                        if record_logs and conv_t["status"] not in ("identity", "identity_unverified_unit"):
                            um_s_rec: Dict[str, Any] = {
                                "kind": "composite_split",
                                "row_id": rid,
                                "column": tc,
                                "metric": None,
                                "raw_value": format_decimal(orig_dv),
                                "from_unit": conv_t["from_unit"],
                                "to_unit": conv_t["to_unit"],
                                "exact_value": conv_t["exact_str"],
                                "converted_value": conv_t["converted_str"],
                                "formula": conv_t["formula"],
                                "round_trip_ok": conv_t["round_trip_ok"],
                                "round_trip_abs_err": conv_t["round_trip_abs_err"],
                                "rounding_to_zero_loss": conv_rtz,
                            }
                            if is_width_t:
                                um_s_rec["is_interval_width"] = True
                            unit_mappings.append(um_s_rec)
                    else:
                        if t_ucol:
                            s_pres_u = None if oue_t in ("null_and_flag", "quarantine") else canonicalize_unit(src_u_t)["canonical"]
                            pending_ucol_updates[t_ucol].append((tc, False, s_pres_u))
                        row_obj["flags"].append(f"{tc}:{conv_t['status']}")
                        note_review({"row_id": rid, "source": tag, "column": tc, "issue": conv_t["status"], "raw_value": raw_comp, "detail": conv_t.get("detail", conv_t["status"])})
                        if oue_t == "quarantine":
                            row_obj["quarantine_reasons"].append(f"{tc}:{conv_t['status']}")
                        elif oue_t == "flag_and_preserve":
                            raw_dv_s = format_decimal(orig_dv)
                            emit(rid, ln, tc, "split", "composite_split_unconverted", raw_comp, cells.get(tc, ""), raw_dv_s, f"Split {pat} from {scol}; unit conversion failed ({conv_t['status']}).")
                            cells[tc] = raw_dv_s
                        row_obj["cell_status"][tc] = "unit_conversion_failed"
                        row_obj["effective_unit"][tc] = canonicalize_unit(src_u_t)["canonical"]
                        row_obj["sem"][tc] = ("unit_conversion_failed", format_decimal(orig_dv), canonicalize_unit(src_u_t)["canonical"], conv_t["status"])
                        continue
                elif t_ucol and src_u_t:
                    pending_ucol_updates[t_ucol].append((tc, False, canonicalize_unit(src_u_t)["canonical"]))

                mn, mx = t_spec.get("min"), t_spec.get("max")
                qc_bad = (mn is not None and dv < Decimal(str(mn))) or (mx is not None and dv > Decimal(str(mx)))
                q_dv = quantize_checked(dv, t_spec.get("max_decimals"))
                dv_exact = q_dv["exact_str"]
                dv_rtz = q_dv["rounding_to_zero_loss"] or conv_rtz
                fv = dv_exact if dv_rtz else q_dv["display_str"]
                if dv_rtz:
                    row_obj["flags"].append(f"{tc}:rounding_to_zero_loss")
                    note_review({"row_id": rid, "source": tag, "column": tc, "issue": "rounding_to_zero_loss", "raw_value": raw_comp, "detail": f"Split value {dv_exact} would round to 0 at max_decimals={t_spec.get('max_decimals')}; preserved exact value."})
                if qc_bad:
                    row_obj["flags"].append(f"{tc}:qc_bound_violation")
                    note_review({"row_id": rid, "source": tag, "column": tc, "issue": "qc_bound_violation", "raw_value": raw_comp, "detail": f"Split value {dv_exact} outside [{mn}, {mx}]"})
                    oqf_t = t_spec.get("on_qc_fail")
                    if oqf_t == "null_and_flag":
                        cells[tc] = ""
                        row_obj["cell_status"][tc] = "qc_hard_bound"
                        row_obj["effective_unit"][tc] = eff_u_t
                        row_obj["sem"][tc] = ("qc_hard_bound", dv_exact, eff_u_t)
                        continue
                    if oqf_t == "quarantine":
                        row_obj["quarantine_reasons"].append(f"{tc}:qc_bound_violation({dv_exact})")
                prev_tc = cells.get(tc, "")
                emit(rid, ln, tc, "split", "composite_split", raw_comp, prev_tc, fv, f"Split {pat} from {scol}.")
                cells[tc] = fv
                if qc_bad:
                    st_t = "qc_flagged"
                elif dv_rtz:
                    st_t = "valid_numeric" if fv == dv_exact else "rounding_to_zero_loss"
                else:
                    st_t = "true_zero" if dv == 0 else "valid_numeric"
                row_obj["cell_status"][tc] = st_t
                row_obj["effective_unit"][tc] = eff_u_t
                # Use EXACT unrounded Decimal in semantic tuple so 1.21 vs 1.24 (at max_decimals=1) are never collapsed (X14)!
                row_obj["sem"][tc] = ("num", dv_exact, eff_u_t)

        # Synchronize shared unit_column once all dependent Step 2 and Step 3 conversions finish
        for ucol, updates in pending_ucol_updates.items():
            if ucol not in cells:
                continue
            resulting_units = {ru for _, _, ru in updates if ru}
            require(
                len(resulting_units) <= 1,
                f"Shared unit column {ucol!r} cannot truthfully represent conflicting post-clean units {sorted(resulting_units)} on row {rid!r}; "
                "declare separate unit columns or align target units.",
            )
            any_ok = any(ok_u for _, ok_u, _ in updates)
            targets = {tu for _, ok_u, tu in updates if ok_u and tu}
            if any_ok and len(resulting_units) == 1 and targets == resulting_units:
                new_u = next(iter(targets))
                if cells[ucol] != new_u:
                    emit(rid, ln, ucol, "unit", "unit_column_synced", raw_cells_orig[ucol], cells[ucol], new_u, "Synchronized unit column after all dependent conversions succeeded.")
                    cells[ucol] = new_u
                    row_obj["sem"][ucol] = ("str", new_u)

        # Step 4: Cross-column checks (only on valid numeric values, converting differing units or flagging unit mismatch X37!)
        for chk in plan.get("cross_checks") or []:
            cid = str(chk.get("id") or "cross_check")
            ctype = str(chk.get("type") or "order")
            cols_c = list(chk.get("columns") or [])
            nums: List[Decimal] = []
            units_c: List[Optional[str]] = []
            valid_all = True
            for c in cols_c:
                if row_obj["cell_status"].get(c) not in ("valid_numeric", "true_zero"):
                    valid_all = False
                    break
                try:
                    nums.append(Decimal(cells[c]))
                    units_c.append(row_obj["effective_unit"].get(c))
                except (InvalidOperation, KeyError):
                    valid_all = False
                    break
            if not valid_all or len(nums) != len(cols_c):
                continue
            distinct_u = set(units_c)
            if len(distinct_u) > 1:
                if None in distinct_u:
                    row_obj["flags"].append(f"cross_check_unit_mismatch:{cid}")
                    note_review({"row_id": rid, "source": tag, "column": ",".join(cols_c), "issue": f"cross_check_unit_mismatch:{cid}", "detail": f"Cannot run {ctype} across mixed unit/unitless columns {dict(zip(cols_c, units_c))}."})
                    continue
                ref_u = units_c[0]
                conv_nums: List[Decimal] = [nums[0]]
                conv_ok = True
                for val_i, u_i in zip(nums[1:], units_c[1:]):
                    if u_i == ref_u:
                        conv_nums.append(val_i)
                    else:
                        cv = convert_decimal(val_i, u_i, ref_u, custom_factors=custom_factors)
                        if cv["ok"]:
                            conv_nums.append(cv["converted_decimal"])
                        else:
                            conv_ok = False
                            break
                if not conv_ok:
                    row_obj["flags"].append(f"cross_check_unit_mismatch:{cid}")
                    note_review({"row_id": rid, "source": tag, "column": ",".join(cols_c), "issue": f"cross_check_unit_mismatch:{cid}", "detail": f"Incompatible units in {ctype} across {dict(zip(cols_c, units_c))}."})
                    continue
                nums = conv_nums
            ok_c = all(nums[i] <= nums[i + 1] for i in range(len(nums) - 1)) if ctype in ("order", "le") else abs(sum(nums[:-1]) - nums[-1]) <= Decimal(str(chk.get("tol", "1e-6")))
            if not ok_c:
                row_obj["flags"].append(f"cross_check_failed:{cid}")
                note_review({"row_id": rid, "source": tag, "column": ",".join(cols_c), "issue": f"cross_check_failed:{cid}", "detail": f"Failed {ctype} on {cols_c} (unit={units_c[0]}): {[format_decimal(x) for x in nums]}"})

        cleaned_rows.append(row_obj)
    return cleaned_rows


def _compute_raw_before_stats(
    raw_rows_all: List[Dict[str, Any]],
    cols: List[str],
    col_specs: Dict[str, Dict[str, Any]],
    *,
    long_val_col: Optional[str] = None,
    long_unit_col: Optional[str] = None,
    derived_cols: Optional[Set[str]] = None,
) -> Dict[str, Dict[str, Any]]:
    """True pre-cleaning raw snapshot BEFORE conversion/nullification (V08; never pools cross-metric long values R02)."""
    out: Dict[str, Dict[str, Any]] = {}
    n = len(raw_rows_all)
    dset = derived_cols or set()
    for c in cols:
        if c in dset:
            out[c] = {"derived_column": True, "raw_non_blank_count": 0, "raw_blank_count": n}
            continue
        vals = [str(r["raw_cells"].get(c, "")) for r in raw_rows_all]
        non_blank = [v.strip() for v in vals if v.strip() != ""]
        entry: Dict[str, Any] = {"raw_non_blank_count": len(non_blank), "raw_blank_count": n - len(non_blank)}
        if long_val_col and c == long_val_col:
            entry["raw_mean_withheld"] = "Long-table value column spans multiple metrics/units; raw cross-metric mean is scientifically non-comparable."
            if long_unit_col:
                entry["raw_unit_distribution"] = dict(Counter(str(r["raw_cells"].get(long_unit_col, "")).strip() or "(blank)" for r in raw_rows_all))
            out[c] = entry
            continue
        if col_specs.get(c, {}).get("type") in ("number", "integer"):
            nums = []
            for v in non_blank:
                try:
                    fv = float(v)
                    if math.isfinite(fv):
                        nums.append(fv)
                except ValueError:
                    pass
            entry["raw_plain_numeric_count"] = len(nums)
            if nums:
                entry["raw_plain_mean"] = statistics.mean(nums)
                entry["raw_plain_min"] = min(nums)
                entry["raw_plain_max"] = max(nums)
        out[c] = entry
    return out


def _compute_clean_column_stats(
    rows: List[Dict[str, Any]],
    cols: List[str],
    col_specs: Dict[str, Dict[str, Any]],
    *,
    long_val_col: Optional[str] = None,
    long_metric_col: Optional[str] = None,
    derived_cols: Optional[Set[str]] = None,
    all_rows_raw: Optional[List[Dict[str, Any]]] = None,
) -> Tuple[Dict[str, Dict[str, Any]], Dict[str, Any]]:
    """Compute column stats WITHOUT pooling IDs, failed/unverified units, missing-unit rows (X20), or mixed long metrics (R02/D10)!"""
    stats_out: Dict[str, Dict[str, Any]] = {}
    n = len(rows)
    dset = derived_cols or set()
    raw_pool = all_rows_raw if all_rows_raw is not None else rows
    for col in cols:
        cs = col_specs.get(col) or {"type": "string"}
        dt = cs["type"]
        vals = [r["cells"].get(col, "") for r in rows]
        non_empty = [v for v in vals if v != ""]
        is_derived = col in dset
        raw_non_blank_all = sum(1 for r in raw_pool if str(r["raw_cells"].get(col, "")).strip() != "")
        entry: Dict[str, Any] = {
            "type": dt,
            "is_derived": is_derived,
            "non_null_count": len(non_empty),
            "null_count": n - len(non_empty),
            "null_rate": round((n - len(non_empty)) / n, 6) if n else 0.0,
            "raw_non_blank_count": raw_non_blank_all,
            "all_null_source_column": (not is_derived) and len(raw_pool) > 0 and raw_non_blank_all == 0,
            "no_quantifiable_point_values": (not is_derived) and n > 0 and len(non_empty) == 0 and raw_non_blank_all > 0,
        }
        if dt == "id":
            entry["distinct_count"] = len(set(non_empty))
            entry["leading_zero_count"] = sum(1 for v in non_empty if len(v) >= 2 and v.startswith("0") and v.isdigit())
            stats_out[col] = entry
            continue
        if long_val_col and col == long_val_col:
            entry["pooled_statistics_withheld"] = "Long-table value column spans multiple metrics/units; see metric_unit_stats."
            stats_out[col] = entry
            continue
        if dt in ("number", "integer"):
            valid_nums: List[float] = []
            units_seen_all: Set[Optional[str]] = set()
            for r in rows:
                st = r["cell_status"].get(col)
                if st in ("valid_numeric", "true_zero"):
                    try:
                        fv = float(r["cells"][col])
                        if math.isfinite(fv):
                            valid_nums.append(fv)
                            units_seen_all.add(r["effective_unit"].get(col))
                    except ValueError:
                        pass
            entry["valid_point_count"] = len(valid_nums)
            entry["effective_units"] = sorted(u for u in units_seen_all if u is not None)
            if None in units_seen_all and entry["effective_units"]:
                entry["has_unannotated_unit_points"] = True
            # Only compute descriptive stats when ALL valid points share a single homogeneous unit (or all unitless X20)!
            if valid_nums and len(units_seen_all) == 1:
                entry["mean"] = statistics.mean(valid_nums)
                entry["median"] = statistics.median(valid_nums)
                entry["sd"] = statistics.stdev(valid_nums) if len(valid_nums) > 1 else None
                entry["min"] = min(valid_nums)
                entry["max"] = max(valid_nums)
            elif len(units_seen_all) > 1:
                labels = sorted(u if u is not None else "(missing_unit)" for u in units_seen_all)
                entry["pooled_statistics_withheld"] = f"Multiple or incomplete units present: {labels}"
        stats_out[col] = entry

    # Per-(metric, unit) breakdown for long tables (R02/X20)
    metric_unit_stats: Dict[str, Any] = {}
    if long_val_col and long_metric_col:
        by_m: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
        for r in rows:
            m = r.get("metric_name") or r["cells"].get(long_metric_col, "") or "UNKNOWN"
            by_m[m].append(r)
        for m, mrows in sorted(by_m.items()):
            valid_pts: List[float] = []
            units_valid_all: Set[Optional[str]] = set()
            status_counts = dict(Counter(r["cell_status"].get(long_val_col, "unknown") for r in mrows))
            for r in mrows:
                if r["cell_status"].get(long_val_col) in ("valid_numeric", "true_zero"):
                    valid_pts.append(float(r["cells"][long_val_col]))
                    units_valid_all.add(r["effective_unit"].get(long_val_col))
            non_null_units = sorted(u for u in units_valid_all if u is not None)
            m_entry: Dict[str, Any] = {
                "kept_rows": len(mrows),
                "valid_point_count": len(valid_pts),
                "units": non_null_units,
                "status_counts": status_counts,
            }
            if valid_pts and len(units_valid_all) == 1:
                m_entry["mean"] = statistics.mean(valid_pts)
                m_entry["median"] = statistics.median(valid_pts)
                m_entry["sd"] = statistics.stdev(valid_pts) if len(valid_pts) > 1 else None
                m_entry["min"] = min(valid_pts)
                m_entry["max"] = max(valid_pts)
            elif len(units_valid_all) > 1:
                labels = sorted(u if u is not None else "(missing_unit)" for u in units_valid_all)
                m_entry["pooled_statistics_withheld"] = f"Heterogeneous or missing units in metric '{m}': {labels}"
            metric_unit_stats[m] = m_entry
    return stats_out, metric_unit_stats


def run_clean(ingest_dir: Path, plan: Dict[str, Any], out_dir: Path) -> Dict[str, Any]:
    """Execute Stage 2 deterministic cleaning into `out_dir` (clean/)."""
    validate_plan(plan)
    out_dir.mkdir(parents=True, exist_ok=True)
    catalog = read_json(ingest_dir / "catalog.json")

    col_specs: Dict[str, Dict[str, Any]] = {}
    for cname, raw_spec in (plan.get("columns") or {}).items():
        col_specs[cname] = _normalize_column_spec(cname, raw_spec)

    alias_to_canon: Dict[str, str] = {}
    for cn, cs in col_specs.items():
        alias_to_canon[cn.strip().lower()] = cn
        for a in cs["aliases"]:
            alias_to_canon[a.strip().lower()] = cn

    phys_headers_set: Set[str] = set()
    canon_order: List[str] = list(col_specs.keys())
    for tag in plan["stack"]:
        for h in catalog[tag]["headers"]:
            cn = alias_to_canon.get(h.strip().lower(), h)
            phys_headers_set.add(cn)
            if cn not in canon_order:
                canon_order.append(cn)
                col_specs[cn] = _normalize_column_spec(cn, {"type": "string"})

    pre_drop_canon_order = list(canon_order)
    pre_drop_col_specs = dict(col_specs)
    drop_cols_requested = [alias_to_canon.get(str(c).strip().lower(), str(c).strip()) for c in (plan.get("drop_columns") or [])]
    drop_cols_set: Set[str] = set(drop_cols_requested)
    dropped_columns: List[str] = [c for c in canon_order if c in drop_cols_set]
    if dropped_columns:
        canon_order = [c for c in canon_order if c not in drop_cols_set]
        for dc in dropped_columns:
            col_specs.pop(dc, None)

    derived_cols: Set[str] = set()
    derived_meta: Dict[str, Dict[str, Any]] = {}
    for sp in plan.get("composite_splits") or []:
        src_c = sp["source_column"]
        require(src_c in phys_headers_set or src_c in canon_order, f"composite_split source_column {src_c!r} not found.")
        for tc in sp.get("target_columns") or []:
            # Block overwriting an existing physical source column unless explicitly authorized (N09)!
            require(
                tc not in phys_headers_set or bool(sp.get("allow_overwrite", False)),
                f"composite_split target {tc!r} collides with existing physical source column; rename target or set allow_overwrite=true.",
            )
            derived_cols.add(tc)
            derived_meta[tc] = {"source_column": src_c, "pattern": str(sp.get("pattern") or "mean_plus_minus_sd")}

    # Validate PK columns exist in ACTUAL mapped source headers or derived targets (D08/X16)!
    dedup_cfg = plan.get("deduplication") or {}
    pk_cols = list(dedup_cfg.get("primary_key") or [])
    if any(catalog[t]["row_count"] > 0 or catalog[t]["headers"] for t in plan["stack"]):
        avail_for_pk = phys_headers_set | derived_cols
        for pkc in pk_cols:
            require(pkc in avail_for_pk, f"Primary key column {pkc!r} not found in actual source headers ({sorted(phys_headers_set)}) or derived split targets.")
    else:
        for pkc in pk_cols:
            require(pkc in canon_order or pkc in derived_cols, f"Primary key column {pkc!r} not found in table headers or columns.")

    # Add composite split target columns to output column list (preserving explicit col_specs type/unit if provided!)
    output_cols = list(canon_order)
    for sp in plan.get("composite_splits") or []:
        src_c = sp["source_column"]
        for tc in sp.get("target_columns") or []:
            if tc not in output_cols:
                output_cols.append(tc)
            if tc not in col_specs:
                col_specs[tc] = _normalize_column_spec(tc, {"type": "number", "meaning": f"Derived from {src_c}"})
        if sp.get("keep_source") is False and src_c in output_cols:
            output_cols.remove(src_c)

    change_log: List[Dict[str, Any]] = []
    unit_mappings: List[Dict[str, Any]] = []
    manual_review: List[Dict[str, Any]] = []

    # Step A: Verify CSV/SQLite mirrors using semantic tuples (freeze default mirror fields BEFORE drop_columns!)
    mirrors_report: List[Dict[str, Any]] = []
    for m in plan.get("mirrors") or []:
        l_tag, r_tag = m["left"], m["right"]
        l_hdrs = {alias_to_canon.get(h.strip().lower(), h) for h in catalog[l_tag]["headers"]}
        r_hdrs = {alias_to_canon.get(h.strip().lower(), h) for h in catalog[r_tag]["headers"]}
        if m.get("fields"):
            m_fields = [alias_to_canon.get(str(f).strip().lower(), str(f).strip()) for f in m["fields"]]
        else:
            m_fields = [c for c in pre_drop_canon_order if c in l_hdrs and c in r_hdrs]
            dropped_in_mirror = sorted(set(m_fields) & drop_cols_set)
            require(
                not dropped_in_mirror,
                f"Cannot drop column(s) {dropped_in_mirror} in implicit mirror comparison ({l_tag} vs {r_tag}); declare explicit mirrors.fields if excluding columns.",
            )
            pk_or_id_low = {str(c).strip().lower() for c in pk_cols} | {
                cn.strip().lower() for cn, cs in pre_drop_col_specs.items() if cs.get("type") == "id"
            }
            unit_col_low = {
                str(cs["unit_column"]).strip().lower() for cs in pre_drop_col_specs.values() if cs.get("unit_column")
            }
            l_schema = plan.get("long_schema") or {}
            if l_schema.get("unit_column"):
                unit_col_low.add(str(l_schema["unit_column"]).strip().lower())
            meas_low = {
                cn.strip().lower()
                for cn, cs in pre_drop_col_specs.items()
                if (cs.get("type") in ("number", "integer", "date", "datetime") or cs.get("target_unit"))
                and cn.strip().lower() not in pk_or_id_low
                and cn.strip().lower() not in unit_col_low
            }
            if l_schema.get("value_column"):
                meas_low.add(str(l_schema["value_column"]).strip().lower())
            l_low = {c.strip().lower() for c in l_hdrs}
            r_low = {c.strip().lower() for c in r_hdrs}
            m_low = {c.strip().lower() for c in m_fields}
            if (l_low & meas_low) or (r_low & meas_low):
                require(
                    bool(m_low & meas_low),
                    f"Implicit mirror ({l_tag} vs {r_tag}) shares no declared measurement column "
                    f"(shared={m_fields}, left={sorted(l_hdrs)}, right={sorted(r_hdrs)}); "
                    "declare explicit mirrors[].fields or fix column aliases.",
                )
            non_id_m = [
                c for c in m_fields
                if c.strip().lower() not in pk_or_id_low and c.strip().lower() not in unit_col_low
            ]
            l_has_non_id = any(c.strip().lower() not in pk_or_id_low and c.strip().lower() not in unit_col_low for c in l_hdrs)
            r_has_non_id = any(c.strip().lower() not in pk_or_id_low and c.strip().lower() not in unit_col_low for c in r_hdrs)
            require(
                bool(non_id_m) or not (l_has_non_id or r_has_non_id),
                f"Implicit mirror ({l_tag} vs {r_tag}) shares only key/ID field(s) {m_fields} with no overlapping measurement/value columns "
                f"(left={sorted(l_hdrs)}, right={sorted(r_hdrs)}); declare explicit mirrors[].fields if intentional.",
            )
        require(bool(m_fields), f"Mirror ({l_tag} vs {r_tag}) has empty comparison field set.")
        for f in m_fields:
            require(f in l_hdrs and f in r_hdrs, f"Mirror field {f!r} missing from '{l_tag}' or '{r_tag}' headers.")
        m_canon = list(dict.fromkeys([*canon_order, *m_fields]))
        m_specs = {c: (col_specs.get(c) or pre_drop_col_specs.get(c) or _normalize_column_spec(c, {"type": "string"})) for c in m_canon}
        m_review: List[Dict[str, Any]] = []
        l_clean = _clean_single_source_rows(l_tag, read_json(ingest_dir / f"{l_tag}.rows.json"), catalog[l_tag]["headers"], m_specs, m_canon, plan, [], [], m_review, record_logs=False)
        r_clean = _clean_single_source_rows(r_tag, read_json(ingest_dir / f"{r_tag}.rows.json"), catalog[r_tag]["headers"], m_specs, m_canon, plan, [], [], m_review, record_logs=False)
        lc = Counter(tuple(r["sem"].get(f) for f in m_fields) for r in l_clean)
        rc = Counter(tuple(r["sem"].get(f) for f in m_fields) for r in r_clean)
        left_only = [dict(zip(m_fields, [list(x) if isinstance(x, tuple) else x for x in k])) for k, cnt in (lc - rc).items() for _ in range(cnt)]
        right_only = [dict(zip(m_fields, [list(x) if isinstance(x, tuple) else x for x in k])) for k, cnt in (rc - lc).items() for _ in range(cnt)]
        eq = (not left_only) and (not right_only)
        if not eq:
            rat = str(m.get("resolve_mismatch") or "").strip()
            require(bool(rat), f"Mirror semantic mismatch between {l_tag} and {r_tag} ({len(left_only)} left-only, {len(right_only)} right-only); supply resolve_mismatch rationale.")
            manual_review.append({"row_id": "mirror", "column": ",".join(m_fields), "issue": "mirror_mismatch", "detail": rat})
        mirrors_report.append(
            {
                "left": l_tag,
                "right": r_tag,
                "fields": m_fields,
                "equal": eq,
                "left_only_count": len(left_only),
                "right_only_count": len(right_only),
                "left_only_sample": left_only[:10],
                "right_only_sample": right_only[:10],
                "mirror_review_count": len(m_review),
                "resolve_mismatch": m.get("resolve_mismatch"),
            }
        )
    write_json(out_dir / "mirrors.json", mirrors_report)

    # Step B: Clean stacked main sources (and surface source-level advisories: M03, I06, I15)
    all_rows: List[Dict[str, Any]] = []
    for tag in plan["stack"]:
        cmeta = catalog[tag]
        if cmeta.get("ordered") is False:
            manual_review.append({"row_id": f"{tag}:source", "source": tag, "column": "*", "issue": "unordered_sqlite_source", "detail": "SQLite source lacks outer ORDER BY; row ordering is not guaranteed stable."})
        if (cmeta.get("encoding_audit") or {}).get("encoding_ambiguous"):
            manual_review.append({"row_id": f"{tag}:source", "source": tag, "column": "*", "issue": "ambiguous_source_encoding", "detail": f"Ambiguous non-UTF8 encoding ({cmeta['encoding_audit'].get('encoding')}); set explicit `encoding` in plan.sources.{tag}."})
        if cmeta.get("blank_delimiter_lines"):
            manual_review.append({"row_id": f"{tag}:source", "source": tag, "column": "*", "issue": "blank_delimiter_rows", "detail": f"Encountered {len(cmeta['blank_delimiter_lines'])} delimiter-only blank row(s) at lines {cmeta['blank_delimiter_lines'][:10]}."})
        for uf in cmeta.get("xlsx_uncached_formulas") or []:
            manual_review.append({"row_id": f"{tag}:line{uf['line']}", "source": tag, "column": f"col_{uf['col_index']}", "issue": "xlsx_uncached_formula", "raw_value": uf["formula"], "detail": f"Uncached Excel formula {uf['formula']!r} evaluated to empty in data_only mode; do not guess value."})
        src_rows = read_json(ingest_dir / f"{tag}.rows.json")
        all_rows.extend(_clean_single_source_rows(tag, src_rows, cmeta["headers"], col_specs, canon_order, plan, change_log, unit_mappings, manual_review, record_logs=True))

    # Preserve source column if composite split failed on any row and keep_source=False (N09)
    for sp in plan.get("composite_splits") or []:
        scol = sp["source_column"]
        if sp.get("keep_source") is False and scol not in output_cols:
            if any(f"{scol}:composite_split_failed" in r["flags"] or f"{scol}:median_iqr_order_invalid" in r["flags"] for r in all_rows):
                output_cols.insert(0, scol)

    long_schema = plan.get("long_schema") or {}
    long_val_col = long_schema.get("value_column")
    long_metric_col = long_schema.get("metric_column")
    long_unit_col = long_schema.get("unit_column")
    raw_before_stats = _compute_raw_before_stats(
        all_rows, output_cols, col_specs, long_val_col=long_val_col, long_unit_col=long_unit_col, derived_cols=derived_cols
    )

    # Step C: Quarantine rows with quarantine_reasons
    quarantined: List[Dict[str, Any]] = []
    active_rows: List[Dict[str, Any]] = []
    for r in all_rows:
        if r["quarantine_reasons"]:
            r["disposition"] = "quarantined"
            r["survivor_row_id"] = ""
            quarantined.append(r)
        else:
            active_rows.append(r)

    # Step D: Batch-safe PK deduplication & conflict isolation using EXACT semantic tuples + order-invariant keep_policy!
    dedup_mode = str(dedup_cfg.get("mode") or "retain")
    on_conflict = str(dedup_cfg.get("on_conflict") or "flag_and_isolate")
    normalize_pk_key = bool(dedup_cfg.get("normalize_key", False))
    keep_policy = dedup_cfg.get("keep_policy")

    kept: List[Dict[str, Any]] = []
    exact_dups_removed: List[Dict[str, Any]] = []
    superseded_dups_removed: List[Dict[str, Any]] = []
    conflicts_isolated: List[Dict[str, Any]] = []
    conflicts_exported: List[Dict[str, Any]] = []
    dup_groups_list: List[Dict[str, Any]] = []
    keyless_dup_extra_rows = 0

    def _semantic_sig(r: Dict[str, Any], exclude_cols: Optional[Set[str]] = None) -> Tuple[Any, ...]:
        ex = exclude_cols or set()
        return tuple(r["sem"].get(c, ("raw", r["cells"].get(c, ""))) for c in output_cols if c not in ex)

    def _norm_pk_token(val: str) -> str:
        s_n = re.sub(r"\s+", " ", unicodedata.normalize("NFKC", val).strip())
        return s_n.casefold() if normalize_pk_key else val

    def _collect_policy_cols(kp: Any) -> Set[str]:
        cols_p: Set[str] = set(str(x) for x in (dedup_cfg.get("policy_ignore_columns") or []))
        if isinstance(kp, dict):
            c_by = str(kp.get("column") or kp.get("by") or "").strip()
            if c_by:
                cols_p.add(c_by)
            if kp.get("then") is not None:
                cols_p |= _collect_policy_cols(kp["then"])
        return cols_p

    def _policy_score(r: Dict[str, Any], kp: Any) -> Tuple[Any, ...]:
        if kp == "most_complete":
            kp = {"strategy": "most_complete"}
        if not isinstance(kp, dict):
            return (0,)
        strat = str(kp.get("strategy") or kp.get("mode") or "").strip().lower()
        head_score: Tuple[Any, ...]
        if strat == "priority":
            c_by = str(kp.get("column") or kp.get("by") or "").strip()
            order = [str(x).strip().casefold() for x in (kp.get("order") or kp.get("priority") or [])]
            rv_p = str(r["cells"].get(c_by, "")).strip().casefold()
            rank = (len(order) - order.index(rv_p)) if rv_p in order else 0
            head_score = (rank,)
        elif strat == "most_complete":
            ignore_c = set(pk_cols) | _collect_policy_cols(keep_policy)
            valid_cnt = 0
            quant_cnt = 0
            for c_chk in output_cols:
                if c_chk in ignore_c:
                    continue
                stc = r["cell_status"].get(c_chk, "")
                if stc in ("valid_numeric", "true_zero", "valid_date", "valid_datetime", "valid_string", "valid_id"):
                    valid_cnt += 1
                    quant_cnt += 1
                elif stc in ("below_lod", "above_ulq", "above_uloq", "censored_left", "censored_right", "not_detected"):
                    valid_cnt += 1
            head_score = (valid_cnt, quant_cnt)
        elif strat in ("latest", "earliest"):
            c_by = str(kp.get("column") or kp.get("by") or "").strip()
            rv_t = str(r["cells"].get(c_by, "")).strip()
            sign = 1 if strat == "latest" else -1
            if not rv_t:
                head_score = (0, 0.0)
            else:
                ts_num: Optional[float] = None
                parsed_iso, _ = _validate_calendar_date(rv_t, is_datetime=("T" in rv_t or ":" in rv_t), fmt=None)
                probe_t = parsed_iso or rv_t
                try:
                    if "T" in probe_t or (" " in probe_t and ":" in probe_t):
                        ts_num = datetime.datetime.fromisoformat(probe_t.replace("Z", "+00:00")).timestamp()
                    else:
                        ts_num = float(datetime.date.fromisoformat(probe_t).toordinal())
                except ValueError:
                    try:
                        ts_num = float(Decimal(rv_t))
                    except InvalidOperation:
                        ts_num = None
                if ts_num is not None:
                    head_score = (1, sign * ts_num)
                else:
                    head_score = (0, 0.0)
        else:
            head_score = (0,)
        if kp.get("then") is not None:
            return head_score + _policy_score(r, kp["then"])
        return head_score

    def _policy_label(kp: Any) -> str:
        if isinstance(kp, str):
            return kp
        if isinstance(kp, dict):
            s = str(kp.get("strategy") or kp.get("mode") or "policy")
            c_by = kp.get("column") or kp.get("by")
            base = f"{s}({c_by})" if c_by else s
            if kp.get("then"):
                return f"{base} -> {_policy_label(kp['then'])}"
            return base
        return "none"

    if pk_cols:
        global_pk_sents = {str(x).strip() for x in (plan.get("sentinels") or [])}
        global_allow_zero_pk = bool((plan.get("guardrails") or {}).get("allow_zero_as_sentinel", False))

        def _pk_bad_reason(row_item: Dict[str, Any]) -> Optional[str]:
            for c in pk_cols:
                v = row_item["cells"].get(c, "").strip()
                st_c = row_item["cell_status"].get(c, "")
                if v == "" or st_c in ("missing_explicit", "sentinel_numeric", "excel_error", "sqlite_null"):
                    return "sentinel_primary_key" if st_c == "sentinel_numeric" else "missing_primary_key"
                cs_pk = col_specs.get(c)
                if cs_pk and cs_pk.get("allowed_values") is not None and v in cs_pk["allowed_values"]:
                    continue
                vlow = v.lower()
                if vlow in _DEFAULT_MISSING or vlow in _EXCEL_ERRORS:
                    return "missing_primary_key"
                pk_sents = global_pk_sents | (set(cs_pk["sentinels"]) if cs_pk else set())
                allow_z_pk = global_allow_zero_pk or bool(cs_pk and cs_pk.get("allow_zero_as_sentinel", False))
                if pk_sents:
                    try:
                        dv_pk = Decimal(v)
                        for st_tok in pk_sents:
                            try:
                                if Decimal(st_tok) == dv_pk and (dv_pk != 0 or allow_z_pk):
                                    return "sentinel_primary_key"
                            except InvalidOperation:
                                pass
                    except InvalidOperation:
                        pass
            return None

        by_pk: Dict[Tuple[Any, ...], List[Dict[str, Any]]] = defaultdict(list)
        pk_disp_map: Dict[Tuple[Any, ...], Dict[str, str]] = {}
        for r in active_rows:
            disp_k = tuple(r["cells"].get(c, "") for c in pk_cols)
            match_k = tuple(_norm_pk_token(r["cells"].get(c, "")) for c in pk_cols)
            bad_pk = _pk_bad_reason(r)
            if bad_pk is not None:
                r["flags"].append(bad_pk)
                r["quarantine_reasons"].append(bad_pk)
                r["disposition"] = "quarantined"
                r["survivor_row_id"] = ""
                quarantined.append(r)
                detail_pk = (
                    f"Quarantined row with declared sentinel in primary key {dict(zip(pk_cols, disp_k))}."
                    if bad_pk == "sentinel_primary_key"
                    else f"Quarantined row with empty/missing/error primary key {dict(zip(pk_cols, disp_k))}."
                )
                manual_review.append({"row_id": r["_row_id"], "column": ",".join(pk_cols), "issue": bad_pk, "detail": detail_pk})
            else:
                by_pk[match_k].append(r)
                pk_disp_map.setdefault(match_k, dict(zip(pk_cols, disp_k)))

        active_policy = keep_policy if (keep_policy not in (None, "conflict_isolate", "keep_all_flagged") and dedup_mode == "collapse") else None
        policy_meta_cols = _collect_policy_cols(active_policy) | (set(pk_cols) if normalize_pk_key else set())

        for pk_val, grp in by_pk.items():
            pk_label = pk_disp_map[pk_val]
            if len(grp) == 1:
                grp[0]["disposition"] = "kept"
                grp[0]["survivor_row_id"] = grp[0]["_row_id"]
                kept.append(grp[0])
                continue
            sigs = {_semantic_sig(r, exclude_cols=(set(pk_cols) if normalize_pk_key else None)) for r in grp}
            if len(sigs) == 1:
                if dedup_mode == "reject":
                    raise ValueError(f"Duplicate PK rejected under mode=reject: {pk_label}")
                if dedup_mode == "collapse":
                    # Order-invariant survivor selection: prefer uppercase/canonical PK representation
                    surv = sorted(grp, key=lambda x: tuple(x["cells"].get(c, "") for c in output_cols))[0]
                    surv["disposition"] = "kept"
                    surv["survivor_row_id"] = surv["_row_id"]
                    kept.append(surv)
                    dropped_ids = []
                    for drow in grp:
                        if drow is surv:
                            continue
                        drow["disposition"] = "exact_duplicate_removed"
                        drow["survivor_row_id"] = surv["_row_id"]
                        exact_dups_removed.append(drow)
                        dropped_ids.append(drow["_row_id"])
                    dup_groups_list.append({"kind": "pk_exact_or_unit_equiv", "primary_key": pk_label, "survivor": surv["_row_id"], "dropped": dropped_ids})
                else:
                    for r in grp:
                        r["disposition"] = "kept"
                        r["survivor_row_id"] = r["_row_id"]
                        r["flags"].append("pk_duplicate_retained")
                        kept.append(r)
                    dup_groups_list.append({"kind": "pk_duplicate_retained", "primary_key": pk_label, "row_ids": [r["_row_id"] for r in grp]})
            else:
                if dedup_mode == "reject":
                    raise ValueError(f"Conflicting duplicate PK rejected under mode=reject: {pk_label}")
                diff_cols = [c for c in output_cols if len({r["sem"].get(c) for r in grp}) > 1]
                resolved_winner: Optional[Dict[str, Any]] = None
                if active_policy is not None:
                    scored = [(_policy_score(r, active_policy), r) for r in grp]
                    best_sc = max(sc for sc, _ in scored)
                    # Require strictly positive/differentiating winner OR unanimous non-policy semantic agreement among top scorers
                    top_rows = [r for sc, r in scored if sc == best_sc]
                    top_non_meta_sigs = {_semantic_sig(r, exclude_cols=policy_meta_cols) for r in top_rows}
                    min_sc = min(sc for sc, _ in scored)
                    if len(top_non_meta_sigs) == 1 and (len(top_rows) == 1 or best_sc > min_sc):
                        resolved_winner = sorted(top_rows, key=lambda x: tuple(x["cells"].get(c, "") for c in output_cols))[0]

                if resolved_winner is not None:
                    pol_desc = _policy_label(active_policy)
                    resolved_winner["disposition"] = "kept"
                    resolved_winner["survivor_row_id"] = resolved_winner["_row_id"]
                    resolved_winner["flags"].append(f"pk_winner:{pol_desc}")
                    kept.append(resolved_winner)
                    sup_ids = []
                    for srow in grp:
                        if srow is resolved_winner:
                            continue
                        srow["disposition"] = "duplicate_superseded"
                        srow["survivor_row_id"] = resolved_winner["_row_id"]
                        srow["flags"].append(f"superseded_by:{pol_desc}")
                        superseded_dups_removed.append(srow)
                        sup_ids.append(srow["_row_id"])
                    dup_groups_list.append({
                        "kind": "pk_resolved_by_policy",
                        "policy": pol_desc,
                        "primary_key": pk_label,
                        "survivor": resolved_winner["_row_id"],
                        "superseded": sup_ids,
                        "differing_columns": diff_cols,
                    })
                else:
                    tie_note = f" (unresolved tie under keep_policy={_policy_label(active_policy)})" if active_policy is not None else ""
                    manual_review.append({"row_id": ",".join(r["_row_id"] for r in grp), "column": ",".join(diff_cols), "issue": "pk_conflict", "detail": f"Substantive semantic conflict on PK {pk_label} in columns {diff_cols}{tie_note}"})
                    for r in grp:
                        r["flags"].append("pk_conflict")
                        conflicts_exported.append(r)
                        if on_conflict == "flag_and_isolate":
                            r["disposition"] = "conflict_isolated"
                            r["survivor_row_id"] = ""
                            conflicts_isolated.append(r)
                        else:
                            r["disposition"] = "kept"
                            r["survivor_row_id"] = r["_row_id"]
                            kept.append(r)
                    dup_groups_list.append({"kind": "pk_conflict", "primary_key": pk_label, "differing_columns": diff_cols, "action": on_conflict, "row_ids": [r["_row_id"] for r in grp]})
    else:
        # Keyless retain mode: preserve EXACT original row order (D07)!
        sig_groups: Dict[Tuple[Any, ...], List[Dict[str, Any]]] = defaultdict(list)
        for r in active_rows:
            sig_groups[_semantic_sig(r)].append(r)
        dup_rids: Set[str] = set()
        for sig, grp in sig_groups.items():
            if len(grp) > 1:
                if dedup_mode == "reject":
                    raise ValueError(f"Keyless exact duplicate rejected under mode=reject: rows {[r['_row_id'] for r in grp]}")
                keyless_dup_extra_rows += len(grp) - 1
                dup_groups_list.append({"kind": "keyless_exact_duplicate_preserved", "count": len(grp), "row_ids": [r["_row_id"] for r in grp]})
                dup_rids.update(r["_row_id"] for r in grp)
        for r in active_rows:
            r["disposition"] = "kept"
            r["survivor_row_id"] = r["_row_id"]
            if r["_row_id"] in dup_rids:
                r["flags"].append("keyless_exact_duplicate_preserved")
            kept.append(r)

    # Step E: Optional post-dedup IQR outlier sensitivity (ONLY when explicitly requested via plan/guardrails iqr_screening=true!)
    outlier_sensitivity: Dict[str, Any] = {}
    enable_iqr = bool((plan.get("guardrails") or {}).get("iqr_screening", False) or plan.get("iqr_screening", False))

    def _run_iqr(label: str, pts: List[Tuple[Dict[str, Any], float]], flag_col: str) -> None:
        if not enable_iqr or len(pts) < 6:
            return
        vals_sorted = sorted(x for _, x in pts)
        q1 = vals_sorted[len(vals_sorted) // 4]
        q3 = vals_sorted[(3 * len(vals_sorted)) // 4]
        iqr = q3 - q1
        if iqr <= 0:
            return
        lo, hi = q1 - 1.5 * iqr, q3 + 1.5 * iqr
        flagged = [r for r, x in pts if x < lo or x > hi]
        if flagged:
            flagged_ids = {r["_row_id"] for r in flagged}
            for r in flagged:
                r["flags"].append(f"{flag_col}:advisory_iqr_outlier")
            kept_vals = [x for r, x in pts if r["_row_id"] not in flagged_ids]
            outlier_sensitivity[label] = {
                "flagged_count": len(flagged),
                "flagged_row_ids": [r["_row_id"] for r in flagged],
                "fences": [round(lo, 6), round(hi, 6)],
                "mean_all": round(statistics.mean(x for _, x in pts), 6),
                "mean_without_flagged": round(statistics.mean(kept_vals), 6) if kept_vals else None,
            }

    for col in output_cols:
        if long_val_col and col == long_val_col:
            by_mu_pts: Dict[Tuple[str, Optional[str]], List[Tuple[Dict[str, Any], float]]] = defaultdict(list)
            for r in kept:
                if r["cell_status"].get(col) in ("valid_numeric", "true_zero"):
                    m_lbl = r.get("metric_name") or r["cells"].get(long_metric_col or "", "UNKNOWN")
                    u_lbl = r["effective_unit"].get(col)
                    by_mu_pts[(m_lbl, u_lbl)].append((r, float(r["cells"][col])))
            for (m_lbl, u_lbl), pts in by_mu_pts.items():
                lbl = f"{col}[{m_lbl}:{u_lbl}]" if u_lbl else f"{col}[{m_lbl}]"
                _run_iqr(lbl, pts, col)
            continue
        if col_specs.get(col, {}).get("type") not in ("number", "integer"):
            continue
        pts_w_rows = [(r, float(r["cells"][col]), r["effective_unit"].get(col)) for r in kept if r["cell_status"].get(col) in ("valid_numeric", "true_zero")]
        if len({u for _, _, u in pts_w_rows}) == 1:
            _run_iqr(col, [(r, v) for r, v, _ in pts_w_rows], col)

    # Keyless deduplication sensitivity
    dedup_sensitivity: Optional[Dict[str, Any]] = None
    if keyless_dup_extra_rows > 0:
        seen_s = set()
        dedup_kept = []
        for r in kept:
            sg = _semantic_sig(r)
            if sg not in seen_s:
                seen_s.add(sg)
                dedup_kept.append(r)
        dedup_stats, _ = _compute_clean_column_stats(
            dedup_kept, output_cols, col_specs, long_val_col=long_val_col, long_metric_col=long_metric_col, derived_cols=derived_cols, all_rows_raw=all_rows
        )
        dedup_sensitivity = {
            "preserved_rows": len(kept),
            "deduplicated_rows": len(dedup_kept),
            "extra_duplicate_rows": keyless_dup_extra_rows,
            "stats_deduplicated": dedup_stats,
        }

    # Emit cleaned artifacts
    out_filename = str(plan.get("output_filename") or "cleaned_data.csv").strip()
    write_csv(out_dir / out_filename, output_cols, [[r["cells"].get(c, "") for c in output_cols] for r in kept])
    write_json(
        out_dir / "cleaned_rows.json",
        [
            {
                "_row_id": r["_row_id"],
                "_cell_status": {c: r["cell_status"].get(c, "unknown") for c in output_cols},
                "_effective_unit": {c: r["effective_unit"].get(c) for c in output_cols if r["effective_unit"].get(c)},
                "_metric": r.get("metric_name"),
                **{c: r["cells"].get(c, "") for c in output_cols},
            }
            for r in kept
        ],
        indent=None,
    )
    write_csv(
        out_dir / "row_decisions.csv",
        ["row_id", "source", "line", "disposition", "survivor_row_id", "flags", "censor_notes", "quarantine_reasons"],
        [
            [
                r["_row_id"], r["_source"], r["_line"], r.get("disposition", ""), r.get("survivor_row_id", ""),
                "; ".join(r["flags"]), "; ".join(r["censor_notes"]), "; ".join(r["quarantine_reasons"]),
            ]
            for r in all_rows
        ],
    )
    (out_dir / "change_log.jsonl").write_bytes(("\n".join(encode_canonical(ev) for ev in change_log) + ("\n" if change_log else "")).encode("utf-8"))
    pt_convs = [u for u in unit_mappings if u.get("kind") == "point_value"]
    bd_convs = [u for u in unit_mappings if u.get("kind") == "censor_bound"]
    write_json(
        out_dir / "unit_mapping.json",
        {
            "conversions_count": len(unit_mappings),
            "point_value_conversions_count": len(pt_convs),
            "censor_bound_conversions_count": len(bd_convs),
            "all_round_trip_ok": all(u["round_trip_ok"] for u in unit_mappings),
            "conversions": unit_mappings,
        },
    )
    write_json(
        out_dir / "duplicate_groups.json",
        {
            "mode": dedup_mode,
            "primary_key": pk_cols,
            "normalize_key": normalize_pk_key,
            "keep_policy": keep_policy,
            "on_conflict": on_conflict,
            "keyless_extra_rows": keyless_dup_extra_rows,
            "groups": dup_groups_list,
            "resolved_by_policy_groups": [g for g in dup_groups_list if g.get("kind") == "pk_resolved_by_policy"],
            "conflict_groups": [g for g in dup_groups_list if g.get("kind") == "pk_conflict"],
        },
    )
    write_csv(out_dir / "conflicts.csv", ["row_id", "source", "line", *output_cols], [[r["_row_id"], r["_source"], r["_line"], *[r["cells"].get(c, "") for c in output_cols]] for r in conflicts_exported])
    write_csv(out_dir / "quarantine.csv", ["row_id", "source", "line", "reasons", *output_cols], [[r["_row_id"], r["_source"], r["_line"], "; ".join(r["quarantine_reasons"]), *[r["cells"].get(c, "") for c in output_cols]] for r in quarantined])

    after_stats, metric_unit_stats = _compute_clean_column_stats(
        kept, output_cols, col_specs, long_val_col=long_val_col, long_metric_col=long_metric_col, derived_cols=derived_cols, all_rows_raw=all_rows
    )
    part_sum = len(kept) + len(exact_dups_removed) + len(superseded_dups_removed) + len(conflicts_isolated) + len(quarantined)
    row_reconcil = {
        "raw_data_rows": len(all_rows),
        "cleaned_rows": len(kept),
        "exact_duplicate_removed": len(exact_dups_removed),
        "superseded_duplicate_removed": len(superseded_dups_removed),
        "duplicate_removed_total": len(exact_dups_removed) + len(superseded_dups_removed),
        "conflict_isolated_rows": len(conflicts_isolated),
        "quarantined_rows": len(quarantined),
        "conflicts_exported_total": len(conflicts_exported),
        "partition_sum": part_sum,
        "partition_exact_match": part_sum == len(all_rows),
    }
    compiled_output_schema = [
        {
            "column": c,
            "type": col_specs[c]["type"],
            "unit": col_specs[c].get("target_unit") or col_specs[c].get("source_unit"),
            "meaning": col_specs[c].get("meaning", ""),
            "basis": col_specs[c].get("basis", ""),
            "is_derived": c in derived_cols,
        }
        for c in output_cols
    ]
    summary = {
        "cleaned_filename": out_filename,
        "output_columns": output_cols,
        "dropped_columns": dropped_columns,
        "derived_columns": derived_meta,
        "compiled_output_schema": compiled_output_schema,
        "guardrails": {
            "data_granularity": str((plan.get("guardrails") or {}).get("data_granularity") or "published_aggregate_table"),
            "allow_imputation": bool((plan.get("guardrails") or {}).get("allow_imputation", False)),
            "allow_population_inference": bool((plan.get("guardrails") or {}).get("allow_population_inference", False)),
        },
        "row_reconciliation": row_reconcil,
        "change_log_events": len(change_log),
        "unit_conversions_count": len(unit_mappings),
        "point_value_conversions_count": len(pt_convs),
        "censor_bound_conversions_count": len(bd_convs),
        "all_unit_round_trips_ok": all(u["round_trip_ok"] for u in unit_mappings),
        "raw_before_stats": raw_before_stats,
        "after_stats": after_stats,
        "metric_unit_stats": metric_unit_stats,
        "outlier_sensitivity": outlier_sensitivity,
        "keyless_dedup_sensitivity": dedup_sensitivity,
        "mirrors": mirrors_report,
        "manual_review_items": manual_review,
        "cell_status_counts_all_stacked": {c: dict(Counter(r["cell_status"].get(c, "unknown") for r in all_rows)) for c in output_cols},
        "cell_status_counts_kept": {c: dict(Counter(r["cell_status"].get(c, "unknown") for r in kept)) for c in output_cols},
    }
    write_json(out_dir / "quality_summary.json", summary)
    return summary
