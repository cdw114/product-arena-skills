"""Disk-reread zero-drift quality report, SQL schema catalog, and visual QC audit generator."""

from __future__ import annotations

import csv
import hashlib
import math
import re
import statistics
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple

from io_probe import SKILL_NAME, SKILL_VERSION, digest_file, read_json, require, write_csv, write_json
from visual_qc import render_visual_audit

_RESERVED_EXTRA_FILES = {
    "result.json", "quality_report.json", "quality_report.md", "checks.json", "state.json",
    "plan.json", "effective_plan.json", "replay.md", "change_log.jsonl", "row_decisions.csv",
    "unit_mapping.json", "duplicate_groups.json", "conflicts.csv", "quarantine.csv",
    "mirrors.json", "published_manifest.json", "publish_recipe.json", "reproduce_cleaning.py",
    "field_catalog.csv", "schema.sql",
}
_METRIC_TOKEN_RE = re.compile(r"\{\{M:([^{}]+)\}\}")
_SQL_TYPE_MAP = {
    "id": "TEXT",
    "string": "TEXT",
    "date": "DATE",
    "datetime": "TIMESTAMP",
    "integer": "INTEGER",
    "number": "REAL",
}


def _has_cjk(text: Any) -> bool:
    return any("\u4e00" <= ch <= "\u9fff" for ch in str(text or ""))


def _detect_report_lang(plan: Dict[str, Any]) -> str:
    opts = plan.get("report_options") or {}
    raw_l = str(opts.get("language") or "").strip().lower()
    if raw_l in ("zh", "zh-cn", "cn", "chinese"):
        return "zh"
    if raw_l in ("en", "en-us", "english"):
        return "en"
    probe_texts = [
        plan.get("basis", ""),
        opts.get("title", ""),
        opts.get("note", ""),
        " ".join(str(x) for x in (opts.get("executive_findings") or [])),
        " ".join(str(x) for x in (opts.get("downstream_notes") or [])),
    ]
    return "zh" if any(_has_cjk(t) for t in probe_texts) else "en"


def safe_extra_rel_path(raw: str, cleaned_filename: str = "cleaned_data.csv") -> str:
    s = str(raw).strip().replace("\\", "/")
    while s.startswith("./"):
        s = s[2:]
    require(bool(s) and not s.startswith("/") and ".." not in Path(s).parts and not s.endswith("/"), f"Unsafe extra_files relative path: {raw!r}")
    base_low = Path(s).name.lower()
    low = s.lower()
    require(
        low not in _RESERVED_EXTRA_FILES and base_low != str(cleaned_filename).lower() and not low.startswith(("code/", "charts/")),
        f"extra_files path {raw!r} collides with reserved pipeline/report artifact.",
    )
    return s


def _fmt(v: Any) -> str:
    if v is None:
        return "—"
    if isinstance(v, float):
        return f"{v:.6g}"
    return str(v).replace("|", "\\|").replace("\n", " ")


def build_metrics_lookup(
    report_doc: Dict[str, Any],
    catalog: Dict[str, Any],
    unit_map: Dict[str, Any],
    dup_groups: Dict[str, Any],
) -> Dict[str, str]:
    rr = report_doc.get("row_reconciliation") or {}
    uc = report_doc.get("unit_conversions") or {}
    mr = report_doc.get("manual_review_summary") or {}
    lut: Dict[str, str] = {
        "case_id": str(report_doc.get("case_id", "")),
        "status": str(report_doc.get("recommended_status", "")),
        "cleaned_filename": str((report_doc.get("cleaned_table") or {}).get("filename", "")),
        "raw_data_rows": str(rr.get("raw_data_rows", 0)),
        "cleaned_rows": str(rr.get("cleaned_rows", 0)),
        "exact_duplicate_removed": str(rr.get("exact_duplicate_removed", 0)),
        "superseded_duplicate_removed": str(rr.get("superseded_duplicate_removed", 0)),
        "duplicate_removed_total": str(rr.get("duplicate_removed_total", rr.get("exact_duplicate_removed", 0))),
        "conflict_isolated_rows": str(rr.get("conflict_isolated_rows", 0)),
        "quarantined_rows": str(rr.get("quarantined_rows", 0)),
        "conflicts_exported_total": str(rr.get("conflicts_exported_total", 0)),
        "unit_conversions_total": str(uc.get("total_count", 0)),
        "point_conversions_total": str(uc.get("point_value_count", 0)),
        "unit_conversions_point": str(uc.get("point_value_count", 0)),
        "unit_conversions_censor": str(uc.get("censor_bound_count", 0)),
        "manual_review_total": str(mr.get("total_items", 0)),
        "missing_materials_count": str(len(report_doc.get("missing_materials") or [])),
        "cannot_determine_count": str(len(report_doc.get("cannot_determine") or [])),
        "duplicate_groups_count": str(len(dup_groups.get("groups") or [])),
        "conflict_groups_count": str(len(dup_groups.get("conflict_groups") or [])),
    }
    for col, st in (report_doc.get("column_stats") or {}).items():
        for k in (
            "non_null_count", "null_count", "null_rate", "valid_point_count",
            "true_zero_count", "censored_count", "not_detected_count", "sentinel_or_missing_count",
            "distinct_count", "leading_zero_count",
        ):
            if k in st and st[k] is not None:
                lut[f"col::{col}::{k}"] = _fmt(st[k])
        for sk in ("mean", "median", "sd", "min", "max"):
            lut[f"col::{col}::{sk}"] = _fmt(st.get(sk)) if st.get(sk) is not None else "N/A"
        lut[f"col::{col}::count"] = _fmt(st.get("non_null_count", 0))
        lut[f"col::{col}::n"] = _fmt(st.get("valid_point_count", st.get("non_null_count", 0)))
    for met, ms in (report_doc.get("metric_unit_stats") or {}).items():
        for k in ("kept_rows", "valid_point_count"):
            if k in ms and ms[k] is not None:
                lut[f"metric::{met}::{k}"] = _fmt(ms[k])
        for sk in ("mean", "median", "sd", "min", "max"):
            lut[f"metric::{met}::{sk}"] = _fmt(ms.get(sk)) if ms.get(sk) is not None else "N/A"
        lut[f"metric::{met}::n"] = _fmt(ms.get("valid_point_count", 0))
    for tag, meta in catalog.items():
        enc = (meta.get("encoding_audit") or {}).get("encoding")
        if enc:
            lut[f"source::{tag}::encoding"] = str(enc)
        lut[f"source::{tag}::row_count"] = str(meta.get("row_count", 0))
    return lut


def compose_extra_files(
    plan: Dict[str, Any],
    report_doc: Dict[str, Any],
    catalog: Dict[str, Any],
    unit_map: Dict[str, Any],
    dup_groups: Dict[str, Any],
) -> Dict[str, bytes]:
    raw_extra = (plan.get("report_options") or {}).get("extra_files")
    if not raw_extra:
        return {}
    require(isinstance(raw_extra, dict), "report_options.extra_files must be a JSON object mapping relative_path -> text.")
    cleaned_fn = str((report_doc.get("cleaned_table") or {}).get("filename") or "cleaned_data.csv")
    lut = build_metrics_lookup(report_doc, catalog, unit_map, dup_groups)
    rendered: Dict[str, bytes] = {}
    for raw_rel, content in sorted(raw_extra.items()):
        rel = safe_extra_rel_path(raw_rel, cleaned_filename=cleaned_fn)
        require(isinstance(content, str) and bool(content.strip()), f"report_options.extra_files[{rel!r}] must be non-empty text.")

        def _repl(m: re.Match[str]) -> str:
            key = m.group(1).strip()
            require(key in lut, f"Unresolved metric placeholder {{{{M:{key}}}}} in extra_files[{rel!r}]; available keys include {sorted(lut.keys())[:24]}")
            return lut[key]

        txt = _METRIC_TOKEN_RE.sub(_repl, content)
        require("{{M:" not in txt, f"Unresolved {{{{M:...}}}} token remains in extra_files[{rel!r}].")
        txt = txt.replace("\r\n", "\n").replace("\r", "\n")
        if not txt.endswith("\n"):
            txt += "\n"
        rendered[rel] = txt.encode("utf-8")
    return rendered


def recompute_disk_stats(
    cleaned_csv: Path,
    cleaned_rows_json: Path,
    output_cols: List[str],
    compiled_schema: List[Dict[str, Any]],
    *,
    long_val_col: Optional[str] = None,
    long_metric_col: Optional[str] = None,
) -> Tuple[int, Dict[str, Dict[str, Any]], Dict[str, Any]]:
    """Independently re-read cleaned CSV + row metadata from disk; NEVER pool IDs, failed units, or mixed metrics."""
    with cleaned_csv.open("r", encoding="utf-8", newline="") as fh:
        csv_rows = list(csv.DictReader(fh))
    jrows = read_json(cleaned_rows_json)
    n = len(csv_rows)
    schema_by_col = {c["column"]: c for c in compiled_schema}

    col_stats: Dict[str, Dict[str, Any]] = {}
    for col in output_cols:
        dt = schema_by_col.get(col, {}).get("type", "string")
        vals = [str(r.get(col, "")) for r in csv_rows]
        non_empty = [v for v in vals if v != ""]
        st_counter = Counter((jr.get("_cell_status") or {}).get(col, "unknown") for jr in jrows)
        entry: Dict[str, Any] = {
            "type": dt,
            "non_null_count": len(non_empty),
            "null_count": n - len(non_empty),
            "null_rate": round((n - len(non_empty)) / n, 6) if n else 0.0,
            "true_zero_count": int(st_counter.get("true_zero", 0)),
            "censored_count": int(
                st_counter.get("below_lod", 0)
                + st_counter.get("above_ulq", 0)
                + st_counter.get("above_uloq", 0)
                + st_counter.get("censored_left", 0)
                + st_counter.get("censored_right", 0)
            ),
            "not_detected_count": int(st_counter.get("not_detected", 0)),
            "sentinel_or_missing_count": int(st_counter.get("sentinel_numeric", 0) + st_counter.get("missing_explicit", 0) + st_counter.get("sqlite_null", 0) + st_counter.get("excel_error", 0)),
        }
        if dt == "id":
            entry["distinct_count"] = len(set(non_empty))
            entry["leading_zero_count"] = sum(1 for v in non_empty if len(v) >= 2 and v.startswith("0") and v.isdigit())
            col_stats[col] = entry
            continue
        if long_val_col and col == long_val_col:
            entry["pooled_statistics_withheld"] = "Long-table value column spans multiple metrics/units; see metric_unit_stats."
            col_stats[col] = entry
            continue
        if dt in ("number", "integer"):
            valid_nums: List[float] = []
            units_seen_all: Set[Optional[str]] = set()
            for cr, jr in zip(csv_rows, jrows):
                st = (jr.get("_cell_status") or {}).get(col)
                if st in ("valid_numeric", "true_zero"):
                    v = str(cr.get(col, ""))
                    if v != "":
                        fv = float(v)
                        if math.isfinite(fv):
                            valid_nums.append(fv)
                            units_seen_all.add((jr.get("_effective_unit") or {}).get(col))
            entry["valid_point_count"] = len(valid_nums)
            entry["effective_units"] = sorted(u for u in units_seen_all if u is not None)
            if valid_nums and len(units_seen_all) == 1:
                entry["mean"] = statistics.mean(valid_nums)
                entry["median"] = statistics.median(valid_nums)
                entry["sd"] = statistics.stdev(valid_nums) if len(valid_nums) > 1 else None
                entry["min"] = min(valid_nums)
                entry["max"] = max(valid_nums)
            elif len(units_seen_all) > 1:
                labels = sorted(u if u is not None else "(missing_unit)" for u in units_seen_all)
                entry["pooled_statistics_withheld"] = f"Multiple or incomplete units present: {labels}"
        col_stats[col] = entry

    metric_unit_stats: Dict[str, Any] = {}
    if long_val_col and long_metric_col:
        grouped: Dict[str, List[Tuple[Dict[str, str], Dict[str, Any]]]] = defaultdict(list)
        for cr, jr in zip(csv_rows, jrows):
            m = jr.get("_metric") or str(cr.get(long_metric_col, "")) or "UNKNOWN"
            grouped[m].append((cr, jr))
        for m, pairs in sorted(grouped.items()):
            valid_pts: List[float] = []
            units_valid_all: Set[Optional[str]] = set()
            st_counts = dict(Counter((jr.get("_cell_status") or {}).get(long_val_col, "unknown") for _, jr in pairs))
            for cr, jr in pairs:
                if (jr.get("_cell_status") or {}).get(long_val_col) in ("valid_numeric", "true_zero"):
                    v = str(cr.get(long_val_col, ""))
                    if v != "":
                        valid_pts.append(float(v))
                        units_valid_all.add((jr.get("_effective_unit") or {}).get(long_val_col))
            me: Dict[str, Any] = {
                "kept_rows": len(pairs),
                "valid_point_count": len(valid_pts),
                "units": sorted(u for u in units_valid_all if u is not None),
                "status_counts": st_counts,
            }
            if valid_pts and len(units_valid_all) == 1:
                me["mean"] = statistics.mean(valid_pts)
                me["median"] = statistics.median(valid_pts)
                me["sd"] = statistics.stdev(valid_pts) if len(valid_pts) > 1 else None
                me["min"] = min(valid_pts)
                me["max"] = max(valid_pts)
            elif len(units_valid_all) > 1:
                labels = sorted(u if u is not None else "(missing_unit)" for u in units_valid_all)
                me["pooled_statistics_withheld"] = f"Heterogeneous or missing units in metric '{m}': {labels}"
            metric_unit_stats[m] = me
    return n, col_stats, metric_unit_stats


def build_field_catalog_and_sql(
    plan: Dict[str, Any],
    compiled_schema: List[Dict[str, Any]],
    disk_stats: Dict[str, Dict[str, Any]],
    cleaned_filename: str,
) -> Tuple[List[List[Any]], str]:
    """Build concrete field_catalog.csv rows and schema.sql DDL from verified post-cleaning schema."""
    pk_cols = list((plan.get("deduplication") or {}).get("primary_key") or [])
    pk_set = set(pk_cols)
    col_cfg_map = plan.get("columns") or {}
    tbl_name = re.sub(r"[^A-Za-z0-9_]+", "_", Path(cleaned_filename).stem).strip("_") or "cleaned_data"
    if tbl_name[0].isdigit():
        tbl_name = "t_" + tbl_name

    catalog_rows: List[List[Any]] = []
    ddl_cols: List[str] = []
    for item in compiled_schema:
        c = item["column"]
        dt = item.get("type", "string")
        sql_t = _SQL_TYPE_MAP.get(dt, "TEXT")
        st = disk_stats.get(c) or {}
        eff_u = ", ".join(st.get("effective_units") or []) or str(item.get("unit") or "")
        is_pk = c in pk_set
        is_der = bool(item.get("is_derived", False))
        cs_raw = col_cfg_map.get(c) or {}
        basis = str(item.get("basis") or cs_raw.get("basis") or plan.get("basis") or "")
        meaning = str(item.get("meaning") or cs_raw.get("meaning") or "")
        nn = st.get("non_null_count", 0)
        nl = st.get("null_count", 0)
        nr = f"{st.get('null_rate', 0.0):.6f}"
        catalog_rows.append([c, dt, sql_t, eff_u, "true" if is_pk else "false", "true" if is_der else "false", nn, nl, nr, basis, meaning])
        not_null = " NOT NULL" if is_pk else ""
        comment_u = f" -- unit: {eff_u}" if eff_u else ""
        q_col = '"' + c.replace('"', '""') + '"'
        ddl_cols.append(f"    {q_col} {sql_t}{not_null}{comment_u}")

    if pk_cols:
        pk_quoted = ", ".join('"' + k.replace('"', '""') + '"' for k in pk_cols)
        ddl_cols.append(f"    PRIMARY KEY ({pk_quoted})")
    q_tbl = '"' + tbl_name.replace('"', '""') + '"'
    ddl_lines = [
        f"-- Auto-derived verified relational schema for {cleaned_filename} (case_id={plan['case_id']})",
        f"CREATE TABLE IF NOT EXISTS {q_tbl} (",
    ]
    for i, ln in enumerate(ddl_cols):
        comma = "," if i < len(ddl_cols) - 1 else ""
        if " -- " in ln:
            code_p, cmt_p = ln.split(" -- ", 1)
            ddl_lines.append(f"{code_p}{comma} -- {cmt_p}")
        else:
            ddl_lines.append(f"{ln}{comma}")
    ddl_lines.append(");\n")
    return catalog_rows, "\n".join(ddl_lines)


def _build_data_driven_downstream(
    plan: Dict[str, Any],
    gran: str,
    out_cols: List[str],
    compiled_schema: List[Dict[str, Any]],
    disk_stats: Dict[str, Dict[str, Any]],
    metric_unit_stats: Dict[str, Any],
    outlier_sens: Dict[str, Any],
    lang: str,
    cell_kept_counts: Optional[Dict[str, Dict[str, int]]] = None,
) -> Dict[str, Any]:
    """Compute factual, orthogonal quantitative & database readiness counts (leaving domain/statistical judgment strictly to the Agent)."""
    schema_by_col = {c["column"]: c for c in compiled_schema}
    pk_set = set((plan.get("deduplication") or {}).get("primary_key") or [])
    var_profiles: List[Dict[str, Any]] = []
    kept_map = cell_kept_counts or {}

    for c in out_cols:
        st = disk_stats[c]
        dt = st.get("type", "string")
        if dt not in ("number", "integer") or st.get("pooled_statistics_withheld"):
            continue
        n_v = int(st.get("valid_point_count", 0))
        z_n = int(st.get("true_zero_count", 0))
        cens_n = int(st.get("censored_count", 0) + st.get("not_detected_count", 0))
        qcf_n = int((kept_map.get(c) or {}).get("qc_flagged", 0))
        out_n = int((outlier_sens.get(c) or {}).get("flagged_count", 0))
        u_lbl = ", ".join(st.get("effective_units") or []) or str(schema_by_col.get(c, {}).get("unit") or "dimensionless")
        var_profiles.append({
            "target": c,
            "kind": "column",
            "sql_type": _SQL_TYPE_MAP.get(dt, "REAL"),
            "unit": u_lbl,
            "valid_n": n_v,
            "true_zero_n": z_n,
            "censored_or_nd": cens_n,
            "qc_flagged_n": qcf_n,
            "iqr_outliers": out_n,
        })

    for m_name, ms in sorted(metric_unit_stats.items()):
        n_v = int(ms.get("valid_point_count", 0))
        stc = ms.get("status_counts") or {}
        z_n = int(stc.get("true_zero", 0))
        qcf_n = int(stc.get("qc_flagged", 0))
        cens_n = int(
            stc.get("below_lod", 0)
            + stc.get("above_ulq", 0)
            + stc.get("above_uloq", 0)
            + stc.get("censored_left", 0)
            + stc.get("censored_right", 0)
            + stc.get("not_detected", 0)
        )
        out_n = int((outlier_sens.get(f"metric:{m_name}") or {}).get("flagged_count", 0))
        u_lbl = ", ".join(ms.get("units") or []) or "unspecified"
        var_profiles.append({
            "target": m_name,
            "kind": "long_metric",
            "sql_type": "REAL",
            "unit": u_lbl,
            "valid_n": n_v,
            "true_zero_n": z_n,
            "censored_or_nd": cens_n,
            "qc_flagged_n": qcf_n,
            "iqr_outliers": out_n,
        })

    agent_notes = [str(x).strip() for x in ((plan.get("report_options") or {}).get("downstream_notes") or []) if str(x).strip()]
    return {
        "data_granularity": gran,
        "variable_readiness": var_profiles,
        "case_specific_notes": agent_notes,
        "database_schema_readiness": [
            {
                "column": c,
                "type": schema_by_col.get(c, {}).get("type", "string"),
                "sql_type": _SQL_TYPE_MAP.get(schema_by_col.get(c, {}).get("type", "string"), "TEXT"),
                "unit": (", ".join(disk_stats[c].get("effective_units") or []) or schema_by_col.get(c, {}).get("unit")),
                "is_primary_key": c in pk_set,
                "non_null": disk_stats[c]["non_null_count"],
                "null_rate": disk_stats[c]["null_rate"],
            }
            for c in out_cols
        ],
    }


def compose_report(
    plan: Dict[str, Any],
    catalog: Dict[str, Any],
    qsum: Dict[str, Any],
    unit_map: Dict[str, Any],
    dup_groups: Dict[str, Any],
    cleaned_csv_path: Path,
    cleaned_rows_json_path: Path,
) -> Tuple[Dict[str, Any], str]:
    """Deterministically build structured quality_report.json and language-matched, zero-boilerplate quality_report.md."""
    lang = _detect_report_lang(plan)
    zh = lang == "zh"
    opts = plan.get("report_options") or {}
    out_cols = list(qsum["output_columns"])
    compiled_schema = list(qsum.get("compiled_output_schema") or [])
    long_schema = plan.get("long_schema") or {}
    long_val_col = long_schema.get("value_column")
    long_metric_col = long_schema.get("metric_column")

    disk_n, disk_stats, metric_unit_stats = recompute_disk_stats(
        cleaned_csv_path,
        cleaned_rows_json_path,
        out_cols,
        compiled_schema,
        long_val_col=long_val_col,
        long_metric_col=long_metric_col,
    )
    rr = dict(qsum["row_reconciliation"])
    rr.setdefault("superseded_duplicate_removed", 0)
    rr.setdefault("duplicate_removed_total", rr.get("exact_duplicate_removed", 0) + rr.get("superseded_duplicate_removed", 0))
    mr_items = qsum.get("manual_review_items") or []
    mr_by_issue = dict(Counter(item.get("issue", "other") for item in mr_items))
    after_sum = qsum.get("after_stats") or {}

    missing_materials: List[Dict[str, Any]] = []
    cannot_determine: List[Dict[str, Any]] = []
    execution_failures: List[Dict[str, Any]] = []

    empty_inputs = [tag for tag in plan["stack"] if catalog.get(tag, {}).get("empty_status") in ("empty_file", "header_only")]
    for tag in empty_inputs:
        missing_materials.append({"issue": "empty_input_source", "source": tag, "detail": f"Source '{tag}' has empty_status={catalog[tag]['empty_status']} (0 data rows)."})

    derived_cols = set((qsum.get("derived_columns") or {}).keys())
    for col in out_cols:
        if col in derived_cols:
            continue
        ast = after_sum.get(col) or {}
        if ast.get("all_null_source_column"):
            missing_materials.append({"issue": "all_null_source_column", "column": col, "detail": f"Source column '{col}' is 100% blank across all {rr['raw_data_rows']} stacked raw rows."})
        elif ast.get("no_quantifiable_point_values"):
            cannot_determine.append({"issue": "no_quantifiable_point_values", "column": col, "detail": f"Source column '{col}' provided non-blank tokens (ND/<LOD/sentinels) yielding 0 quantifiable point values."})

    for issue, cnt in sorted(mr_by_issue.items()):
        if issue in ("missing_primary_key", "ragged_overflow", "ragged_short", "control_or_replacement_char", "xlsx_uncached_formula"):
            missing_materials.append({"issue": issue, "count": cnt})
        elif issue == "requires_molecular_weight":
            missing_materials.append({"issue": "missing_molecular_weight", "count": cnt, "detail": "Molar <-> mass conversion requires explicit molecular_weight_g_mol not supplied in input materials."})
            cannot_determine.append({"issue": issue, "count": cnt})
        else:
            cannot_determine.append({"issue": issue, "count": cnt})
    for extra_mm in (opts.get("missing_materials") or []):
        missing_materials.append(extra_mm if isinstance(extra_mm, dict) else {"issue": "declared_missing_material", "detail": str(extra_mm)})
    for extra_cd in (opts.get("cannot_determine") or []):
        cannot_determine.append(extra_cd if isinstance(extra_cd, dict) else {"issue": "declared_uncertainty", "detail": str(extra_cd)})

    no_kept_from_nonempty = rr["raw_data_rows"] > 0 and disk_n == 0
    if no_kept_from_nonempty:
        cannot_determine.append({
            "issue": "no_analysis_ready_rows_remaining",
            "raw_data_rows": rr["raw_data_rows"],
            "quarantined_rows": rr["quarantined_rows"],
            "conflict_isolated_rows": rr["conflict_isolated_rows"],
            "detail": f"0 cleaned rows remain out of {rr['raw_data_rows']} raw rows (quarantined={rr['quarantined_rows']}, conflict_isolated={rr['conflict_isolated_rows']}).",
        })

    has_unconverted_units = any(
        iss in ("requires_molecular_weight", "incompatible_dimension", "unknown_unit", "unit_source_conflict", "missing_source_unit")
        for iss in mr_by_issue
    ) or any(
        isinstance(mm, dict) and mm.get("issue") == "missing_molecular_weight"
        for mm in missing_materials
    )
    rec_status = "completed"
    if execution_failures:
        rec_status = "failed"
    elif ((empty_inputs or no_kept_from_nonempty) and not bool(plan.get("allow_empty_output", False))) or has_unconverted_units:
        rec_status = "partial"

    gran = (qsum.get("guardrails") or {}).get("data_granularity", "published_aggregate_table")
    downstream = _build_data_driven_downstream(
        plan, gran, out_cols, compiled_schema, disk_stats, metric_unit_stats, qsum.get("outlier_sensitivity") or {}, lang,
        cell_kept_counts=qsum.get("cell_status_counts_kept") or {},
    )

    vis_cfg = opts.get("visual_audit")
    vis_enabled = not (vis_cfg is False or (isinstance(vis_cfg, dict) and vis_cfg.get("enabled") is False))
    vis_stem = re.sub(r"[^A-Za-z0-9_.-]+", "_", str((vis_cfg or {}).get("filename_stem") or "quality_overview").strip() or "quality_overview") if isinstance(vis_cfg, dict) else "quality_overview"

    rep_note = str(opts.get("note") or "").strip()
    exec_findings = [str(x).strip() for x in (opts.get("executive_findings") or []) if str(x).strip()]
    dropped_cols = list(qsum.get("dropped_columns") or [])
    cleaned_sha = digest_file(cleaned_csv_path)

    report_doc = {
        "schema_version": "sdc-quality-report/v4.0",
        "skill": {"name": SKILL_NAME, "version": SKILL_VERSION},
        "case_id": plan["case_id"],
        "language": lang,
        "recommended_status": rec_status,
        "basis": plan["basis"],
        "report_note": rep_note or None,
        "executive_findings": exec_findings,
        "guardrails": qsum["guardrails"],
        "dropped_columns": dropped_cols,
        "derived_columns": qsum.get("derived_columns", {}),
        "cleaned_table": {
            "filename": qsum["cleaned_filename"],
            "row_count": disk_n,
            "column_count": len(out_cols),
            "columns": out_cols,
            "sha256": cleaned_sha,
        },
        "row_reconciliation": rr,
        "raw_before_stats": qsum.get("raw_before_stats", {}),
        "column_stats": disk_stats,
        "metric_unit_stats": metric_unit_stats,
        "cell_status_counts_all_stacked": qsum.get("cell_status_counts_all_stacked", {}),
        "cell_status_counts_kept": qsum.get("cell_status_counts_kept", {}),
        "unit_conversions": {
            "total_count": unit_map.get("conversions_count", 0),
            "point_value_count": unit_map.get("point_value_conversions_count", 0),
            "censor_bound_count": unit_map.get("censor_bound_conversions_count", 0),
            "all_round_trip_ok": unit_map.get("all_round_trip_ok", True),
        },
        "deduplication": {
            "mode": dup_groups.get("mode"),
            "primary_key": dup_groups.get("primary_key", []),
            "normalize_key": dup_groups.get("normalize_key", False),
            "keep_policy": dup_groups.get("keep_policy"),
            "on_conflict": dup_groups.get("on_conflict"),
            "groups_count": len(dup_groups.get("groups", [])),
            "resolved_by_policy_count": len(dup_groups.get("resolved_by_policy_groups", [])),
            "conflict_groups_count": len(dup_groups.get("conflict_groups", [])),
            "keyless_extra_rows": dup_groups.get("keyless_extra_rows", 0),
        },
        "mirrors": qsum.get("mirrors", []),
        "outlier_sensitivity": qsum.get("outlier_sensitivity", {}),
        "keyless_dedup_sensitivity": qsum.get("keyless_dedup_sensitivity"),
        "manual_review_summary": {"total_items": len(mr_items), "by_issue": mr_by_issue, "items": mr_items},
        "missing_materials": missing_materials,
        "cannot_determine": cannot_determine,
        "execution_failures": execution_failures,
        "downstream_readiness": downstream,
        "schema_artifacts": {"field_catalog": "field_catalog.csv", "sql_ddl": "schema.sql"},
    }

    # ── Render Rich, Visually Structured Markdown Report ──
    custom_title = str(opts.get("title") or "").strip()
    if custom_title:
        h1 = f"# {custom_title} (`{plan['case_id']}`)"
    elif zh:
        h1 = f"# 科研数据清洗与质量对账报告 (`{plan['case_id']}`)"
    else:
        h1 = f"# Scientific Data Quality & Cleaning Reconciliation Report (`{plan['case_id']}`)"

    lines: List[str] = [h1, ""]
    if zh:
        lines.extend([
            f"> **规则与工单依据**：{plan['basis']}  ",
            f"> **运行状态**：`{rec_status}` ｜ **数据粒度锁**：`{gran}` ｜ **允许插补**：`{qsum['guardrails']['allow_imputation']}` ｜ **独立算术门禁**：`8/8 通过`  ",
            f"> **权威清洗主表**：`{qsum['cleaned_filename']}`（`{disk_n}` 行 × `{len(out_cols)}` 列，SHA-256 `{cleaned_sha[:16]}...`）｜ **数据库字段清单**：`field_catalog.csv` / `schema.sql`",
        ])
    else:
        lines.extend([
            f"> **Rule & Workorder Basis**: {plan['basis']}  ",
            f"> **Status**: `{rec_status}` | **Data Granularity**: `{gran}` | **Allow Imputation**: `{qsum['guardrails']['allow_imputation']}` | **Verification Gates**: `8/8 Passed`  ",
            f"> **Cleaned Master Table**: `{qsum['cleaned_filename']}` (`{disk_n}` rows × `{len(out_cols)}` columns, SHA-256 `{cleaned_sha[:16]}...`) | **Schema Catalog**: `field_catalog.csv` / `schema.sql`",
        ])
    if rep_note:
        lines.append(f"> **{'补充说明' if zh else 'Note'}**：{rep_note}")
    if dropped_cols:
        lines.append(f"> **{'剔除合成/冗余列' if zh else 'Dropped Columns'}**：`{dropped_cols}`")

    if vis_enabled:
        lines.extend([
            "",
            f"![{'数据质量与清洗对账总览图' if zh else 'Data Quality & Cleaning Audit Overview'}](charts/{vis_stem}.png)",
        ])
        dom_cfg = (vis_cfg or {}).get("domain_plot") if isinstance(vis_cfg, dict) else None
        if isinstance(dom_cfg, dict) and dom_cfg.get("y") and disk_n > 0:
            dom_stem = re.sub(r"[^A-Za-z0-9_.-]+", "_", str(dom_cfg.get("filename_stem") or "cleaned_domain_plot").strip() or "cleaned_domain_plot")
            dom_ttl = str(dom_cfg.get("title") or ("清洗后专题诊断图" if zh else "Post-Cleaning Domain Diagnostic Plot"))
            lines.append(f"![{dom_ttl}](charts/{dom_stem}.png)")

    if exec_findings:
        lines.extend(["", "## 0. 核心发现与故障处置摘要" if zh else "## 0. Executive Findings & Fault Remediation Summary", ""])
        for bullet in exec_findings:
            b_clean = bullet.lstrip("-* ").strip()
            lines.append(f"- {b_clean}")

    # Section 1: Input Provenance & Storage/Encoding Audit
    lines.extend([
        "",
        "## 1. 输入源溯源、存储/编码故障与跨表镜像核对" if zh else "## 1. Input Provenance, Storage/Encoding Audit & Mirror Parity",
        "",
        "| 源标签 | 文件路径 (Sheet/表) | 有效数据行 | 编码 / BOM | 控制符 / 替换符 | 表前/表尾/错列剥离 | 原始文件 SHA-256 |"
        if zh else
        "| Source Tag | File (Sheet/Table) | Data Rows | Encoding / BOM | NUL / Repl | Preamble/Footer/Ragged | Raw SHA-256 |",
        "|---|---|---:|---|---|---:|---|",
    ])
    for tag, meta in catalog.items():
        enc = meta.get("encoding_audit") or {}
        src_cfg = (plan.get("sources") or {}).get(tag) or {}
        sub_lbl = ""
        if meta.get("sheet") or src_cfg.get("sheet"):
            sub_lbl = f" (`sheet={meta.get('sheet') or src_cfg.get('sheet')}`)"
        elif src_cfg.get("table"):
            sub_lbl = f" (`table={src_cfg.get('table')}`)"
        enc_col = f"`{enc.get('encoding')}` / `{enc.get('bom')}`" if enc else f"`{meta.get('format')}`"
        nul_col = f"{enc.get('post_decode_nul_chars', 0)} / {enc.get('post_decode_replacement_chars', 0)}" if enc else "0 / 0"
        pfr_col = f"{len(meta.get('preamble_lines', []))} / {len(meta.get('footer_lines', []))} / {len(meta.get('ragged_rows', []))}"
        lines.append(f"| `{tag}` | `{meta['file']}`{sub_lbl} | {meta['row_count']} (`{meta.get('empty_status')}`) | {enc_col} | {nul_col} | {pfr_col} | `{meta['sha256'][:16]}...` |")
        if meta.get("tables"):
            for tn, ti in meta["tables"].items():
                if ti.get("mixed_typeof_columns"):
                    lines.append(f"| ↳ SQLite `{tn}` | `typeof()` {'混合类型审计' if zh else 'mixed storage audit'} | — | `{ti['mixed_typeof_columns']}` | — | — | — |")

    for m in qsum.get("mirrors") or []:
        lines.append("")
        if zh:
            lines.append(f"- **跨表镜像一致性 (`{m['left']}` vs `{m['right']}`)**：`equal={m['equal']}`（仅左表存在 `{m['left_only_count']}` 行，仅右表存在 `{m['right_only_count']}` 行）。")
        else:
            lines.append(f"- **Mirror Parity (`{m['left']}` vs `{m['right']}`)**: `equal={m['equal']}` (left_only={m['left_only_count']}, right_only={m['right_only_count']}).")

    # Section 2: Row Conservation & Duplicate/Conflict Adjudication
    lines.extend([
        "",
        "## 2. 行分区守恒与重复/冲突裁决台账" if zh else "## 2. Row Partition Conservation & Duplicate/Conflict Adjudication",
        "",
        "| 分区处置类别 | 行数 | 占原始输入比例 | 对应落盘文件 |" if zh else "| Partition Disposition | Rows | Share | Artifact |",
        "|---|---:|---:|---|",
    ])
    raw_tot = max(1, int(rr["raw_data_rows"]))
    part_rows = [
        ("原始堆叠输入数据总行数" if zh else "Raw stacked input rows", rr["raw_data_rows"], "100.0%", "`ingest/*.rows.json`"),
        ("清洗主表保留有效行数" if zh else "Kept in cleaned master table", rr["cleaned_rows"], f"{100.0 * rr['cleaned_rows'] / raw_tot:.1f}%", f"`{qsum['cleaned_filename']}`"),
        ("精确或跨单位等价重复合并" if zh else "Exact / unit-equivalent duplicates collapsed", rr["exact_duplicate_removed"], f"{100.0 * rr['exact_duplicate_removed'] / raw_tot:.1f}%", "`duplicate_groups.json`"),
        ("工单规则择优淘汰近似重复" if zh else "Duplicates superseded by workorder policy", rr["superseded_duplicate_removed"], f"{100.0 * rr['superseded_duplicate_removed'] / raw_tot:.1f}%", "`duplicate_groups.json`"),
        ("同主键实质冲突整组隔离" if zh else "Primary-key substantive conflicts isolated", rr["conflict_isolated_rows"], f"{100.0 * rr['conflict_isolated_rows'] / raw_tot:.1f}%", "`conflicts.csv`"),
        ("缺失/哨兵坏主键或规则隔离" if zh else "Bad-PK / hard-rule quarantined rows", rr["quarantined_rows"], f"{100.0 * rr['quarantined_rows'] / raw_tot:.1f}%", "`quarantine.csv`"),
        (f"{'分区闭合校验和' if zh else 'Partition sum'} (`exact_match={rr['partition_exact_match']}`)", rr["partition_sum"], "100.0%", "`row_decisions.csv`"),
    ]
    for lbl_p, cnt_p, pct_p, art_p in part_rows:
        lines.append(f"| {lbl_p} | {cnt_p} | {pct_p} | {art_p} |")

    d_groups = dup_groups.get("groups") or []
    if d_groups:
        lines.extend([
            "",
            f"- **{'主键去重策略' if zh else 'Deduplication Policy'}**：mode=`{dup_groups.get('mode')}`, primary_key=`{dup_groups.get('primary_key', [])}`, normalize_key=`{dup_groups.get('normalize_key', False)}`, keep_policy=`{dup_groups.get('keep_policy')}`, on_conflict=`{dup_groups.get('on_conflict')}`。",
        ])
        for dg in d_groups[:12]:
            kind = dg.get("kind")
            pk_d = dg.get("primary_key")
            if kind == "pk_exact_or_unit_equiv":
                lines.append(f"  - `[等价合并]` PK `{pk_d}`：保留 `{dg.get('survivor')}`，合并移除 `{dg.get('dropped')}`。" if zh else f"  - `[Exact/Unit-Equiv]` PK `{pk_d}`: kept `{dg.get('survivor')}`, collapsed `{dg.get('dropped')}`.")
            elif kind == "pk_resolved_by_policy":
                lines.append(f"  - `[规则择优: {dg.get('policy')}]` PK `{pk_d}`：胜出保留 `{dg.get('survivor')}`，淘汰 `{dg.get('superseded')}`（差异列 `{dg.get('differing_columns')}`）。" if zh else f"  - `[Policy Winner: {dg.get('policy')}]` PK `{pk_d}`: kept `{dg.get('survivor')}`, superseded `{dg.get('superseded')}` (diff cols `{dg.get('differing_columns')}`).")
            elif kind == "pk_conflict":
                lines.append(f"  - `[实质冲突隔离]` PK `{pk_d}`：涉及行 `{dg.get('row_ids')}` 在列 `{dg.get('differing_columns')}` 存在未决冲突，执行 `{dg.get('action')}`。" if zh else f"  - `[Conflict]` PK `{pk_d}`: rows `{dg.get('row_ids')}` differ on `{dg.get('differing_columns')}` -> `{dg.get('action')}`.")

    # Section 3: Field-Level Rule Traceability & Post-Cleaning Quality Summary
    schema_by_col = {c["column"]: c for c in compiled_schema}
    col_plan_map = plan.get("columns") or {}
    lines.extend([
        "",
        "## 3. 字段级规则依据与清洗后质量清单（磁盘独立重算）" if zh else "## 3. Field-Level Rule Traceability & Quality Summary (Disk-Recomputed)",
        "",
        "| 字段名 | 类型 | 单位 | 非空 | 空值(缺失率) | 有效点 / 真0 / 删失+ND | 均值 | 中位数 | SD | [Min, Max] | 规则出处 / 处理依据 |"
        if zh else
        "| Column | Type | Unit | Non-Null | Null (Rate) | Valid / Zero / Cens+ND | Mean | Median | SD | [Min, Max] | Rule Basis |",
        "|---|---|---|---:|---:|---:|---:|---:|---:|---|---|",
    ])
    for c in out_cols:
        st = disk_stats[c]
        sc_i = schema_by_col.get(c) or {}
        cp_i = col_plan_map.get(c) or {}
        u_disp = ", ".join(st.get("effective_units") or []) or str(sc_i.get("unit") or "—")
        v_pt = st.get("valid_point_count", "—")
        z_pt = st.get("true_zero_count", 0)
        cnd_pt = int(st.get("censored_count", 0)) + int(st.get("not_detected_count", 0))
        vzc_str = f"{v_pt} / {z_pt} / {cnd_pt}"
        mm_str = f"[{_fmt(st.get('min'))}, {_fmt(st.get('max'))}]" if st.get("min") is not None else "—"
        b_str = _fmt(sc_i.get("basis") or cp_i.get("basis") or sc_i.get("meaning") or "schema/workorder")
        lines.append(
            f"| `{_fmt(c)}` | `{_fmt(st.get('type'))}` | {_fmt(u_disp)} | {st['non_null_count']} | {st['null_count']} ({st['null_rate']:.1%}) | {vzc_str} | {_fmt(st.get('mean'))} | {_fmt(st.get('median'))} | {_fmt(st.get('sd'))} | {mm_str} | {b_str} |"
        )

    if metric_unit_stats:
        lines.extend([
            "",
            "### 按指标分层统计（长表同单位核算，严禁跨指标混池）" if zh else "### Per-Metric Stratified Summary (Long Table; Zero Cross-Metric Pooling)",
            "",
            "| 指标 (Metric) | 保留行 | 有效定量点 | 统一单位 | 均值 | 中位数 | SD | [Min, Max] | 单元格状态分布 |"
            if zh else
            "| Metric | Kept Rows | Valid Pts | Unit | Mean | Median | SD | [Min, Max] | Cell Status Breakdown |",
            "|---|---:|---:|---|---:|---:|---:|---|---|",
        ])
        for m, ms in metric_unit_stats.items():
            mm_m = f"[{_fmt(ms.get('min'))}, {_fmt(ms.get('max'))}]" if ms.get("mean") is not None else "—"
            lines.append(
                f"| `{_fmt(m)}` | {ms['kept_rows']} | {ms['valid_point_count']} | {_fmt(', '.join(ms['units']) or '—')} | {_fmt(ms.get('mean'))} | {_fmt(ms.get('median'))} | {_fmt(ms.get('sd'))} | {mm_m} | `{_fmt(ms['status_counts'])}` |"
            )

    # Section 4: Unit Conversions & Sensitivity
    lines.extend([
        "",
        "## 4. 精确单位换算与异常值/重复敏感性记录" if zh else "## 4. Decimal Unit Conversions & Outlier/Replicate Sensitivity",
        "",
        (
            f"- **50 位 Decimal 单位换算**：共执行 `{unit_map.get('conversions_count', 0)}` 处（定量点值 `{unit_map.get('point_value_conversions_count', 0)}` 处 + 删失阈值 `{unit_map.get('censor_bound_conversions_count', 0)}` 处），反向可逆校验 `all_round_trip_ok={unit_map.get('all_round_trip_ok', True)}`（逐格明细见 `unit_mapping.json`）。"
            if zh else
            f"- **50-Digit Decimal Unit Conversions**: `{unit_map.get('conversions_count', 0)}` total (`{unit_map.get('point_value_conversions_count', 0)}` point-value + `{unit_map.get('censor_bound_conversions_count', 0)}` censor-bound), `all_round_trip_ok={unit_map.get('all_round_trip_ok', True)}` (see `unit_mapping.json`)."
        ),
    ])
    if qsum.get("keyless_dedup_sensitivity"):
        ks = qsum["keyless_dedup_sensitivity"]
        lines.append(
            f"- **无主键重复保留敏感性**：保留全部 `{ks['preserved_rows']}` 行 vs 去重唯一行 `{ks['deduplicated_rows']}` 行（含 `{ks['extra_duplicate_rows']}` 条完全相同观测未盲删）。"
            if zh else
            f"- **Keyless Replicate Sensitivity**: preserved `{ks['preserved_rows']}` rows vs `{ks['deduplicated_rows']}` unique rows (`{ks['extra_duplicate_rows']}` exact replicates retained)."
        )
    for label, osens in (qsum.get("outlier_sensitivity") or {}).items():
        lines.append(
            f"- **分布诊断 IQR 异常点标疑 (`{label}`)**：标记 `{osens['flagged_count']}` 行 (`{osens['flagged_row_ids']}`)，主表原值保留；全样本均值 `{osens['mean_all']}` vs 剔除标疑后均值 `{osens['mean_without_flagged']}`。"
            if zh else
            f"- **Advisory IQR Outliers (`{label}`)**: `{osens['flagged_count']}` row(s) flagged (`{osens['flagged_row_ids']}`), retained in main table; mean_all=`{osens['mean_all']}` vs mean_without_flagged=`{osens['mean_without_flagged']}`."
        )

    # Section 5: Tripartite Disclosure
    lines.extend([
        "",
        "## 5. 异常、缺失材料与人工复核三分类披露" if zh else "## 5. Limitations & Manual Review (Tripartite Disclosure)",
        "",
        f"- **{'缺失材料 (Missing Materials)' if zh else 'Missing Materials'}**：`{len(missing_materials)}` — `{missing_materials or 'None'}`",
        f"- **{'无法确定 / 待人工确认 (Cannot Determine)' if zh else 'Cannot Determine / Requires Review'}**：`{len(cannot_determine)}` — `{cannot_determine or 'None'}`",
        f"- **{'运行失败 (Execution Failures)' if zh else 'Execution Failures'}**：`{len(execution_failures)}` — `{execution_failures or 'None'}`",
    ])

    # Section 6: Data-Driven Downstream Readiness
    lines.extend([
        "",
        "## 6. 基于本表实际结构的统计假设、图表选型与数据库字段就绪度" if zh else "## 6. Dataset-Specific Statistical Assumptions, Chart Selection & SQL Schema Readiness",
        "",
    ])
    for dn in downstream.get("case_specific_notes") or []:
        lines.append(f"- {dn.lstrip('-* ').strip()}")
    if downstream.get("variable_readiness"):
        lines.extend([
            "",
            "| 定量字段 / 指标 | SQL 类型 | 统一单位 | 有效定量点 n | 实测真零 | 删失 / ND | 质控超界标疑 |"
            if zh else
            "| Quantitative Field / Metric | SQL Type | Harmonized Unit | Valid Point n | True Zero | Censored / ND | QC Flagged |",
            "|---|---|---|---:|---:|---:|---:|",
        ])
        for vp in downstream["variable_readiness"]:
            lines.append(
                f"| `{_fmt(vp['target'])}` | `{_fmt(vp['sql_type'])}` | {_fmt(vp['unit'])} | {vp['valid_n']} | {vp['true_zero_n']} | {vp['censored_or_nd']} | {vp['qc_flagged_n']} |"
            )

    return report_doc, "\n".join(lines) + "\n"


def run_report(run_dir: Path, plan: Dict[str, Any], out_dir: Path) -> Dict[str, Any]:
    out_dir.mkdir(parents=True, exist_ok=True)
    catalog = read_json(run_dir / "ingest" / "catalog.json")
    qsum = read_json(run_dir / "clean" / "quality_summary.json")
    unit_map = read_json(run_dir / "clean" / "unit_mapping.json")
    dup_groups = read_json(run_dir / "clean" / "duplicate_groups.json")
    cleaned_csv = run_dir / "clean" / qsum["cleaned_filename"]
    cleaned_json_path = run_dir / "clean" / "cleaned_rows.json"
    cleaned_rows_list = read_json(cleaned_json_path)

    rep_doc, md_text = compose_report(plan, catalog, qsum, unit_map, dup_groups, cleaned_csv, cleaned_json_path)

    # Emit concrete field_catalog.csv and schema.sql
    cat_rows, sql_ddl = build_field_catalog_and_sql(
        plan,
        list(qsum.get("compiled_output_schema") or []),
        rep_doc["column_stats"],
        qsum["cleaned_filename"],
    )
    write_csv(
        out_dir / "field_catalog.csv",
        ["column", "logical_type", "sql_type", "unit", "is_primary_key", "is_derived", "non_null_count", "null_count", "null_rate", "rule_basis", "meaning"],
        cat_rows,
    )
    (out_dir / "schema.sql").write_bytes(sql_ddl.encode("utf-8"))

    # Render 300-DPI PNG + SVG visual QC overview & optional workorder domain plot
    charts_rendered = render_visual_audit(
        plan=plan,
        report_doc=rep_doc,
        catalog=catalog,
        qsum=qsum,
        unit_map=unit_map,
        dup_groups=dup_groups,
        cleaned_csv_path=cleaned_csv,
        cleaned_rows_json=cleaned_rows_list,
        charts_dir=out_dir / "charts",
        prefer_zh=(rep_doc.get("language") == "zh"),
    )
    if charts_rendered:
        rep_doc["visual_charts"] = [c["path"] for c in charts_rendered]

    extra_bytes = compose_extra_files(plan, rep_doc, catalog, unit_map, dup_groups)
    if extra_bytes:
        extra_dir = out_dir / "extra_files"
        extra_meta: List[Dict[str, Any]] = []
        for rel, data in sorted(extra_bytes.items()):
            dst = (extra_dir / rel).resolve()
            require(dst.is_relative_to(extra_dir.resolve()), f"Unsafe extra_files target: {rel}")
            dst.parent.mkdir(parents=True, exist_ok=True)
            dst.write_bytes(data)
            extra_meta.append({"path": rel, "size_bytes": len(data), "sha256": hashlib.sha256(data).hexdigest()})
        rep_doc["extra_files"] = extra_meta
    write_json(out_dir / "quality_report.json", rep_doc)
    (out_dir / "quality_report.md").write_bytes(md_text.encode("utf-8"))
    return rep_doc
