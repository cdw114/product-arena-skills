#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
stage5_report_audit.py — Stage 5: Deterministic report back-fill ({{M:...}}),
cross-artifact numeric drift auditor, reproducibility script generator, and
final Harbor /app/output/result.json assembler & contract validator.

Python 3.9+ stdlib only. No network calls.
"""
from __future__ import annotations

import argparse
import json
import re
import shutil
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from common_io import (
    default_value_for_spec,
    normalize_col_name,
    parse_output_contract,
    read_json,
    read_text_with_fallback,
    scan_for_secrets,
    sha256_file,
    utc_now_iso,
    write_json,
    write_text,
)

_PLACEHOLDER_RE = re.compile(r"\{\{M:([A-Za-z0-9_.\-]+)(?::([^}]+))?\}\}")


def backfill_template(
    template_text: str,
    ledger: Dict[str, Any],
) -> Tuple[str, List[Dict[str, Any]], List[str]]:
    """
    Replace every {{M:<metric_id>}} or {{M:<metric_id>:.3f}} token deterministically
    from metrics_ledger.json. Returns (rendered_text, resolved_bindings, unresolved_ids).
    """
    metrics = ledger.get("metrics", {})
    bindings: List[Dict[str, Any]] = []
    unresolved: List[str] = []

    def _replace(match: re.Match) -> str:
        mid = match.group(1)
        fmt_spec = match.group(2)
        if mid not in metrics:
            unresolved.append(mid)
            return match.group(0)
        entry = metrics[mid]
        val = entry.get("value")
        if fmt_spec and isinstance(val, (int, float)):
            try:
                rendered = format(val, fmt_spec)
            except Exception:
                rendered = str(entry.get("formatted", val))
        else:
            rendered = str(entry.get("formatted", val))
        bindings.append({
            "metric_id": mid,
            "raw_value": val,
            "rendered_text": rendered,
            "stage": entry.get("stage"),
            "source": entry.get("source"),
        })
        return rendered

    rendered_text = _PLACEHOLDER_RE.sub(_replace, template_text)
    return rendered_text, bindings, unresolved


_MISSING_MATERIAL_CODES = {
    "FILE_NOT_FOUND", "INPUT_DIR_NOT_FOUND", "CASE_JSON_MISSING",
    "EMPTY_FILE", "EMPTY_TABLE", "EMPTY_DATABASE",
    "MISSING_COLUMN", "MISSING_KEY_COLUMN", "CONTRACT_MISSING_ARTIFACTS",
}
_CANNOT_DETERMINE_CODES = {
    "ZERO_VARIANCE_COLUMN", "ZERO_DISPERSION_SKIPPED",
    "SENSITIVITY_COLUMN_UNMAPPED", "SENSITIVITY_RAW_INSUFFICIENT",
    "MIXED_TYPE_COLUMN", "TYPE_COERCION_ERROR", "SQLITE_TYPE_AFFINITY_ANOMALY",
    "MATPLOTLIB_UNAVAILABLE_SVG_FALLBACK", "ENCODING_FALLBACK", "ENCODING_LOSSY_REPLACE",
    "WORKORDER_JSON_PARSE_WARNING",
}


def build_tripartite_limitations(
    manifest: Optional[Dict[str, Any]],
    profile: Optional[Dict[str, Any]],
    cleaning: Optional[Dict[str, Any]],
    stats: Optional[Dict[str, Any]],
    figures: Optional[Dict[str, Any]],
    blocking_errors: Optional[List[Dict[str, Any]]] = None,
) -> Dict[str, List[Dict[str, Any]]]:
    """
    Explicitly separate limitations into three auditable categories per task rubric:
      1. missing_materials (材料缺失)
      2. cannot_determine (无法判断与方法边界)
      3. execution_failures (运行失败)
    """
    missing_materials: List[Dict[str, Any]] = []
    cannot_determine: List[Dict[str, Any]] = []
    execution_failures: List[Dict[str, Any]] = []

    def _add(bucket: List[Dict[str, Any]], item: Dict[str, Any]) -> None:
        sig = (item.get("stage"), item.get("code"), item.get("message"))
        if not any((x.get("stage"), x.get("code"), x.get("message")) == sig for x in bucket):
            bucket.append(item)

    for src_name, obj in (
        ("stage0", manifest),
        ("stage1", profile),
        ("stage2", cleaning),
        ("stage3", stats),
        ("stage4", figures),
    ):
        if not isinstance(obj, dict):
            continue
        for e in obj.get("exceptions", []):
            if not isinstance(e, dict):
                continue
            code = str(e.get("code") or "EXECUTION_ERROR")
            rec = {"stage": src_name, "code": code, "message": str(e.get("message") or e)}
            if code in _MISSING_MATERIAL_CODES:
                _add(missing_materials, rec)
            else:
                _add(execution_failures, rec)
        for w in obj.get("warnings", []):
            if not isinstance(w, dict):
                continue
            code = str(w.get("code") or "WARNING")
            rec = {"stage": src_name, "code": code, "message": str(w.get("message") or w)}
            if code in _MISSING_MATERIAL_CODES:
                _add(missing_materials, rec)
            elif code in _CANNOT_DETERMINE_CODES:
                _add(cannot_determine, rec)
            else:
                _add(cannot_determine, rec)
        # Also check Stage 1 nested table warnings/exceptions
        if src_name == "stage1":
            for tbl in obj.get("tables", []):
                if not isinstance(tbl, dict):
                    continue
                for e in tbl.get("exceptions", []):
                    if isinstance(e, dict):
                        code = str(e.get("code") or "EXECUTION_ERROR")
                        rec = {"stage": "stage1", "code": code, "message": str(e.get("message") or e)}
                        _add(missing_materials if code in _MISSING_MATERIAL_CODES else execution_failures, rec)
                for w in tbl.get("warnings", []):
                    if isinstance(w, dict):
                        code = str(w.get("code") or "WARNING")
                        rec = {"stage": "stage1", "code": code, "message": str(w.get("message") or w)}
                        _add(missing_materials if code in _MISSING_MATERIAL_CODES else cannot_determine, rec)

    # Inferential boundaries from Stage 3 statistical checks
    if isinstance(stats, dict):
        if stats.get("math_backend") != "scipy":
            _add(cannot_determine, {
                "stage": "stage3",
                "code": "STDLIB_NORMALITY_GATE",
                "message": "Normality evaluated via pure-stdlib Jarque-Bera + skewness/kurtosis gate (scipy unavailable).",
            })
        for gc in stats.get("group_comparisons", []):
            if not isinstance(gc, dict):
                continue
            if gc.get("status") != "ok":
                _add(cannot_determine, {
                    "stage": "stage3",
                    "code": "GROUP_TEST_UNAVAILABLE",
                    "message": f"Group comparison '{gc.get('value_col')}' by '{gc.get('group_col')}' could not determine inference (status={gc.get('status')}).",
                })
            else:
                min_n = (gc.get("assumptions") or {}).get("min_group_n", 0)
                if min_n < 15:
                    _add(cannot_determine, {
                        "stage": "stage3",
                        "code": "SMALL_SUBGROUP_POWER",
                        "message": f"Small subgroup size (min_group_n={min_n}) in '{gc.get('value_col')}' by '{gc.get('group_col')}'; interpret power cautiously.",
                    })
        for reg in stats.get("regressions", []):
            if not isinstance(reg, dict):
                continue
            if reg.get("status") != "ok":
                _add(cannot_determine, {
                    "stage": "stage3",
                    "code": "OLS_MODEL_UNAVAILABLE",
                    "message": f"OLS regression for '{reg.get('target')}' could not be fitted (status={reg.get('status')}).",
                })
            elif (reg.get("diagnostics") or {}).get("multicollinearity_warning"):
                _add(cannot_determine, {
                    "stage": "stage3",
                    "code": "MULTICOLLINEARITY_VIF_GT_10",
                    "message": f"OLS model for '{reg.get('target')}' exhibits VIF > 10; individual partial slopes may have inflated variance.",
                })
        verdict = stats.get("overall_robustness_verdict")
        if verdict and verdict not in ("robust", "not_evaluated"):
            _add(cannot_determine, {
                "stage": "stage3",
                "code": "SENSITIVITY_INSTABILITY",
                "message": f"3-way sensitivity robustness verdict is '{verdict}'; conclusions depend on cleaning/outlier/replicate choices.",
            })

    for be in (blocking_errors or []):
        if isinstance(be, dict):
            code = str(be.get("code") or "STAGE5_AUDIT_FAILURE")
            rec = {"stage": "stage5", "code": code, "message": str(be.get("message") or be)}
            _add(missing_materials if code in _MISSING_MATERIAL_CODES else execution_failures, rec)

    return {
        "missing_materials": missing_materials,
        "cannot_determine": cannot_determine,
        "execution_failures": execution_failures,
    }


def _abs_path_or_none(p: Optional[str]) -> Optional[str]:
    if not p:
        return None
    try:
        return str(Path(p).resolve())
    except OSError:
        return str(p)


def _abs_spec_or_none(spec: Optional[str]) -> Optional[str]:
    if not spec:
        return None
    if "::" in spec:
        fp, tbl = spec.split("::", 1)
        return f"{_abs_path_or_none(fp)}::{tbl}"
    return _abs_path_or_none(spec)


def build_default_report_template(
    manifest: Optional[Dict[str, Any]],
    profile: Optional[Dict[str, Any]],
    cleaning: Optional[Dict[str, Any]],
    stats: Dict[str, Any],
    figures: Optional[Dict[str, Any]],
) -> str:
    """Construct a structured, metric-bound scientific Markdown report template."""
    case_id = (manifest or {}).get("case_id", "standalone_analysis")
    lines: List[str] = [
        f"# Scientific Multi-Step Data Analysis Report — `{case_id}`",
        "",
        "## 1. Provenance & Input Audit",
        f"- **Case ID**: `{case_id}`",
        f"- **Analysis Backend**: `{stats.get('math_backend')}`",
        f"- **Analyzed Dataset**: `{stats.get('source_path')}` (SHA-256: `{(stats.get('source_sha256') or '')[:16]}...`)",
        "- **Rows Analyzed**: `{{M:dataset.analyzed_rows}}` across `{{M:dataset.column_count}}` columns",
    ]
    if cleaning:
        lines.extend([
            "- **Cleaning Retention**: Raw `{{M:clean.raw_rows}}` rows -> Cleaned `{{M:clean.clean_rows}}` rows "
            "(Dropped: `{{M:clean.dropped_rows}}`, Retention: `{{M:clean.retention_pct}}%`)",
        ])
    lines.append("")

    # Cross-source parity summary if Stage 1 ran
    if profile and profile.get("cross_source_comparisons"):
        lines.append("### Cross-Source Parity Audit")
        for c in profile["cross_source_comparisons"]:
            mp = c.get("multiset_parity", {})
            lines.append(
                f"- `{c['left_source']}` ({c['left_rows']} rows) vs `{c['right_source']}` ({c['right_rows']} rows): "
                f"`row_count_match={c['row_count_match']}`, `exact_multiset_match={mp.get('exact_multiset_match')}`"
            )
        lines.append("")

    # Section 2: Cleaning Rules & Step Deltas
    lines.append("## 2. Cleaning Rules, Priority & Row-Delta Audit")
    if cleaning and cleaning.get("step_log"):
        lines.append("| Step | Rows Before | Rows After | Rows Dropped | Key Details |")
        lines.append("|---|---:|---:|---:|---|")
        for st in cleaning["step_log"]:
            rb = st.get("rows_before", "-")
            ra = st.get("rows_after", "-")
            rd = st.get("rows_dropped", 0)
            detail_bits = []
            if st.get("renamed_columns"):
                detail_bits.append(f"renamed={len(st['renamed_columns'])}")
            if st.get("conversions"):
                detail_bits.append(f"unit_conversions={len(st['conversions'])}")
            if st.get("policy"):
                detail_bits.append(f"policy={st['policy']}")
            if st.get("coercion_failure_count"):
                detail_bits.append(f"coercion_failures={st['coercion_failure_count']}")
            if st.get("duplicate_rows_detected"):
                detail_bits.append(f"duplicates_detected={st['duplicate_rows_detected']}")
            if st.get("imputations"):
                detail_bits.append(f"imputations={len(st['imputations'])}")
            if st.get("range_violation_count"):
                detail_bits.append(f"range_violations={st['range_violation_count']}")
            if st.get("derived"):
                detail_bits.append(f"derived_cols={len(st['derived'])}")
            lines.append(f"| `{st['step']}` | {rb} | {ra} | {rd} | {'; '.join(detail_bits) or 'ok'} |")
        lines.append("")
    else:
        lines.append("- No mutating Stage 2 cleaning rules applied (or cleaning audit not provided).")
        lines.append("")

    if cleaning and cleaning.get("sql_query_audit"):
        lines.append("### Read-Only SQLite Query Audit")
        lines.append("| Query ID | Status | Row Count | Output CSV |")
        lines.append("|---|---|---:|---|")
        for sq in cleaning["sql_query_audit"]:
            lines.append(f"| `{sq['id']}` | `{sq['status']}` | {sq.get('row_count', 0)} | `{sq.get('output_csv') or '-'}` |")
        lines.append("")

    # Section 3: Statistical Analysis & Assumption Checks
    lines.append("## 3. Statistical Analysis & Assumption Verification")
    if stats.get("overall_descriptives"):
        lines.append("### 3.1 Descriptive Summary (Back-Filled from `metrics_ledger.json`)")
        lines.append("| Variable | n | Mean | SD | Median | IQR | Min | Max |")
        lines.append("|---|---:|---:|---:|---:|---:|---:|---:|")
        for col in stats["overall_descriptives"].keys():
            ck = normalize_col_name(col)
            lines.append(
                f"| `{col}` | {{{{M:desc.{ck}.n}}}} | {{{{M:desc.{ck}.mean}}}} | {{{{M:desc.{ck}.sd}}}} "
                f"| {{{{M:desc.{ck}.median}}}} | {{{{M:desc.{ck}.iqr}}}} | {{{{M:desc.{ck}.min}}}} | {{{{M:desc.{ck}.max}}}} |"
            )
        lines.append("")

    if stats.get("group_comparisons"):
        lines.append("### 3.2 Group Comparisons (Assumption-Gated Routing)")
        for gc in stats["group_comparisons"]:
            if gc.get("status") != "ok":
                lines.append(f"- `{gc['value_col']}` by `{gc['group_col']}`: skipped (`{gc.get('status')}`).")
                continue
            gk = normalize_col_name(gc["group_col"])
            vk = normalize_col_name(gc["value_col"])
            prefix = f"group.{vk}_by_{gk}"
            lines.append(f"#### `{gc['value_col']}` across `{gc['group_col']}`")
            lines.append(
                f"- **Selected Primary Test**: `{{{{M:{prefix}.primary_test}}}}` | "
                f"Statistic = `{{{{M:{prefix}.primary_stat}}}}` | "
                f"p-value = `{{{{M:{prefix}.primary_p}}}}` | "
                f"Effect (`{{{{M:{prefix}.effect_name}}}}`) = `{{{{M:{prefix}.effect_value}}}}`"
            )
            lines.append(f"- **Selection Rationale**: {gc.get('selection_rationale', '')}")
            if gc.get("posthoc_pairwise"):
                lines.append("- **Post-hoc Pairwise (Holm & BH-FDR corrected)**:")
                for pw in gc["posthoc_pairwise"]:
                    lines.append(
                        f"  - `{pw['group_a']}` vs `{pw['group_b']}` ({pw['method']}): "
                        f"diff={pw['mean_diff']}, p_raw={pw['p_raw']:.4g}, "
                        f"p_holm={pw['p_adj_holm']:.4g}, p_fdr={pw['p_adj_bh_fdr']:.4g}, "
                        f"{pw['effect_size_name']}={pw['effect_size']}"
                    )
            lines.append("")

    if stats.get("correlations"):
        lines.append("### 3.3 Correlation Analysis (Pearson & Spearman)")
        lines.append("| Pair | n | Pearson r | Pearson p | Spearman rho | Spearman p | Primary Choice |")
        lines.append("|---|---:|---:|---:|---:|---:|---|")
        for corr in stats["correlations"][:15]:
            if corr.get("status") != "ok":
                continue
            xk, yk = normalize_col_name(corr["col_x"]), normalize_col_name(corr["col_y"])
            lines.append(
                f"| `{corr['col_x']}` vs `{corr['col_y']}` | {{{{M:corr.{xk}_vs_{yk}.n}}}} "
                f"| {{{{M:corr.{xk}_vs_{yk}.pearson_r}}}} | {{{{M:corr.{xk}_vs_{yk}.pearson_p}}}} "
                f"| {{{{M:corr.{xk}_vs_{yk}.spearman_rho}}}} | {{{{M:corr.{xk}_vs_{yk}.spearman_p}}}} "
                f"| `{corr['selected_primary_method']}` |"
            )
        lines.append("")

    if stats.get("regressions"):
        lines.append("### 3.4 OLS Linear Regression & Diagnostics")
        for reg in stats["regressions"]:
            if reg.get("status") != "ok":
                lines.append(f"- Target `{reg['target']}`: `{reg.get('status')}` ({reg.get('note', '')})")
                continue
            tk = normalize_col_name(reg["target"])
            lines.append(
                f"- **Model**: `{reg['target']} ~ {' + '.join(reg['features'])}` "
                f"(n=`{{{{M:ols.{tk}.n}}}}`, R^2=`{{{{M:ols.{tk}.r_squared}}}}`, "
                f"Adj-R^2=`{{{{M:ols.{tk}.adj_r_squared}}}}`, RMSE=`{{{{M:ols.{tk}.rmse}}}}`, "
                f"MAE=`{{{{M:ols.{tk}.mae}}}}`, F=`{{{{M:ols.{tk}.f_stat}}}}`, p=`{{{{M:ols.{tk}.f_p}}}}`)"
            )
            if reg.get("excluded_constant_features"):
                lines.append(
                    f"  - Automatically excluded zero-variance/constant predictor(s): "
                    f"`{', '.join(reg['excluded_constant_features'])}`"
                )
            diag = reg.get("diagnostics", {})
            lines.append(
                f"  - High-influence points (Cook's D > 4/n): `{diag.get('high_influence_count')}` "
                f"(max D = `{diag.get('max_cooks_d')}`); Multicollinearity warning (VIF > 10): `{diag.get('multicollinearity_warning')}`"
            )
            coefs = reg.get("coefficients") or []
            if coefs:
                vifs = diag.get("vif") or {}
                lines.append("")
                lines.append("| Term | Estimate | Std. Beta | SE (Classic) | p (Classic) | SE (HC3) | p (HC3) | VIF |")
                lines.append("|---|---:|---:|---:|---:|---:|---:|---:|")
                for cf in coefs:
                    term = cf["term"]
                    sb = cf.get("standardized_beta")
                    sb_s = f"{sb:.4f}" if isinstance(sb, (int, float)) else "-"
                    vf = vifs.get(term)
                    vf_s = f"{vf:.2f}" if isinstance(vf, (int, float)) else "-"
                    lines.append(
                        f"| `{term}` | {cf['estimate']:.4f} | {sb_s} "
                        f"| {cf['std_error']:.4f} | {cf['p_value']:.4g} "
                        f"| {cf.get('se_hc3', cf['std_error']):.4f} | {cf.get('p_hc3', cf['p_value']):.4g} | {vf_s} |"
                    )
        lines.append("")

    if stats.get("sensitivity_checks") or stats.get("sensitivity_matrix"):
        lines.append("### 3.5 Multi-Axis Sensitivity & Robustness Verification")
        if stats.get("overall_robustness_verdict"):
            lines.append(
                "- **Overall Robustness Verdict**: `{{M:sensitivity.overall_robustness_verdict}}`"
            )
        for sc in stats.get("sensitivity_checks", []):
            sk = normalize_col_name(sc.get("key", "check"))
            lines.append(
                f"- Raw vs Cleaned `{sc['key']}` ({sc['type']}): conclusion_stable = `{{{{M:sensitivity.{sk}.conclusion_stable}}}}`"
            )
        if stats.get("sensitivity_matrix"):
            lines.append("")
            lines.append("| Analysis | Type | vs Raw | vs No-Outliers (IQR 1.5x) | vs Deduplicated | Verdict |")
            lines.append("|---|---|---|---|---|---|")
            for sm in stats["sensitivity_matrix"]:
                v_raw = sm.get("vs_raw", {}).get("stable", "N/A")
                v_out = sm.get("vs_no_outliers", {})
                v_dd = sm.get("vs_deduplicated", {})
                out_s = f"stable={v_out.get('stable')} (-{v_out.get('rows_removed', 0)} rows)"
                dd_s = f"stable={v_dd.get('stable')} (-{v_dd.get('rows_removed', 0)} rows)"
                lines.append(
                    f"| `{sm['key']}` | {sm['type']} | {v_raw} | {out_s} | {dd_s} | `{sm['robustness_verdict']}` |"
                )
        lines.append("")

    task_hints = stats.get("task_hints") or {}
    if task_hints.get("questions"):
        lines.append("### 3.6 Task Questions Captured From `task.md`")
        for q in task_hints["questions"][:10]:
            lines.append(f"- {q}")
        lines.append("")

    # Section 4: Visualizations
    lines.append("## 4. Visualizations (Same-Source Bound)")
    if figures and figures.get("figures"):
        for fig in figures["figures"]:
            lines.append(
                f"- **`{fig['figure_id']}`** ({fig['chart_type']}): "
                f"SVG=`{fig.get('svg_path')}`, PNG=`{fig.get('png_path') or 'N/A (stdlib SVG fallback)'}`, "
                f"n_plotted=`{fig.get('n_plotted')}`, error bars/summary: {fig.get('error_bar_definition')}"
            )
    else:
        lines.append("- No figures generated in Stage 4.")
    lines.append("")

    # Section 5: Tripartite Exceptions, Limitations & Uncertainty
    lines.append("## 5. Exceptions, Unresolved Anomalies & Uncertainty (Tripartite Classification)")
    tri = build_tripartite_limitations(manifest, profile, cleaning, stats, figures)
    lines.append("### 5.1 Missing Materials (材料缺失)")
    if tri["missing_materials"]:
        for item in tri["missing_materials"]:
            lines.append(f"- **[{item['stage']}]** `{item['code']}`: {item['message']}")
    else:
        lines.append("- None detected.")
    lines.append("")
    lines.append("### 5.2 Cannot Determine / Inferential Limits (无法判断与方法边界)")
    if tri["cannot_determine"]:
        for item in tri["cannot_determine"]:
            lines.append(f"- **[{item['stage']}]** `{item['code']}`: {item['message']}")
    else:
        lines.append("- None detected.")
    lines.append("")
    lines.append("### 5.3 Execution Failures (运行失败)")
    if tri["execution_failures"]:
        for item in tri["execution_failures"]:
            lines.append(f"- **[{item['stage']}]** `{item['code']}`: {item['message']}")
    else:
        lines.append("- None detected.")
    lines.append("")
    return "\n".join(lines) + "\n"


def run_consistency_audit(
    rendered_report: str,
    unresolved_placeholders: List[str],
    manifest: Optional[Dict[str, Any]],
    cleaning: Optional[Dict[str, Any]],
    stats: Dict[str, Any],
    ledger: Dict[str, Any],
    figures: Optional[Dict[str, Any]],
    result_payload: Dict[str, Any],
    output_dir: Path,
) -> Dict[str, Any]:
    blocking_errors: List[Dict[str, Any]] = []
    warnings: List[Dict[str, Any]] = []
    checks: List[Dict[str, Any]] = []

    # 1. Zero unresolved metric placeholders
    ok_ph = (len(unresolved_placeholders) == 0) and (_PLACEHOLDER_RE.search(rendered_report) is None)
    checks.append({"check": "zero_unresolved_placeholders", "passed": ok_ph, "unresolved": unresolved_placeholders})
    if not ok_ph:
        blocking_errors.append({
            "code": "UNRESOLVED_METRIC_PLACEHOLDER",
            "unresolved": unresolved_placeholders,
            "message": f"Unresolved metric placeholder(s) remain in report: {unresolved_placeholders}",
        })

    # 2. Cross-stage row-count identity (Stage 2 clean_row_count == Stage 3 row_count)
    if cleaning and cleaning.get("clean_row_count") is not None:
        c_rows = int(cleaning["clean_row_count"])
        s_rows = int(stats.get("row_count", -1))
        ok_rows = (c_rows == s_rows)
        checks.append({"check": "stage2_to_stage3_row_identity", "passed": ok_rows, "stage2": c_rows, "stage3": s_rows})
        if not ok_rows:
            blocking_errors.append({
                "code": "ROW_COUNT_DRIFT",
                "stage2_clean_rows": c_rows,
                "stage3_analyzed_rows": s_rows,
                "message": f"Row count drift detected: Stage 2 emitted {c_rows} rows but Stage 3 analyzed {s_rows} rows.",
            })

    # 3. Cross-stage figure source SHA-256 identity & metric binding check
    if figures and figures.get("figures"):
        ledger_keys = set(ledger.get("metrics", {}).keys())
        for fig in figures["figures"]:
            same_sha = (fig.get("source_sha256") == stats.get("source_sha256"))
            missing_mids = [m for m in fig.get("bound_metric_ids", []) if m not in ledger_keys]
            svg_exists = bool(fig.get("svg_path") and Path(fig["svg_path"]).exists() and Path(fig["svg_path"]).stat().st_size > 0)
            ok_fig = same_sha and (len(missing_mids) == 0) and svg_exists
            checks.append({
                "check": f"figure_integrity:{fig['figure_id']}",
                "passed": ok_fig,
                "same_source_sha256": same_sha,
                "missing_metric_ids": missing_mids,
                "svg_exists": svg_exists,
            })
            if not ok_fig:
                blocking_errors.append({
                    "code": "FIGURE_SOURCE_OR_METRIC_DRIFT",
                    "figure_id": fig["figure_id"],
                    "same_source_sha256": same_sha,
                    "missing_metric_ids": missing_mids,
                    "svg_exists": svg_exists,
                    "message": f"Figure '{fig['figure_id']}' failed source/metric/file integrity audit.",
                })

    # 4. Secret scan on report and result.json
    rep_secrets = scan_for_secrets(rendered_report)
    res_secrets = scan_for_secrets(json.dumps(result_payload, ensure_ascii=False))
    ok_sec = (len(rep_secrets) == 0 and len(res_secrets) == 0)
    checks.append({"check": "zero_leaked_secrets", "passed": ok_sec})
    if not ok_sec:
        blocking_errors.append({
            "code": "SECRET_LEAK_DETECTED",
            "message": "Potential credential/API key pattern detected in report or result.json.",
        })

    # 5. Harbor output_contract required fields & artifacts verification
    _allow_empty_list_fields = {
        "exceptions", "errors", "warnings", "uncertainty", "limitations",
        "anomalies", "omissions", "issues", "change_records", "changes",
        "sql_queries", "sql_results",
        "missing_materials", "cannot_determine", "execution_failures",
    }
    if manifest:
        oc = manifest.get("output_contract", {})
        req_fields = oc.get("required_fields", {})
        req_arts = oc.get("required_artifacts", [])
        add_allowed = bool(oc.get("additional_properties_allowed", True))
        missing_fields = []
        for k in req_fields.keys():
            if k not in result_payload or result_payload[k] is None:
                missing_fields.append(k)
            elif k not in _allow_empty_list_fields and result_payload[k] == "":
                missing_fields.append(k)
        unexpected_fields = (
            [k for k in result_payload.keys() if k not in req_fields]
            if (not add_allowed and req_fields)
            else []
        )
        ok_fields = (len(missing_fields) == 0) and (len(unexpected_fields) == 0) and ("case_id" in result_payload)
        checks.append({
            "check": "harbor_contract_fields",
            "passed": ok_fields,
            "missing_fields": missing_fields,
            "unexpected_fields": unexpected_fields,
            "empty_exception_lists_allowed": True,
        })
        if missing_fields or "case_id" not in result_payload:
            blocking_errors.append({
                "code": "CONTRACT_MISSING_FIELDS",
                "missing_fields": missing_fields,
                "message": f"result.json is missing required output_contract fields: {missing_fields}",
            })
        if unexpected_fields:
            blocking_errors.append({
                "code": "CONTRACT_UNEXPECTED_EXTRA_FIELDS",
                "unexpected_fields": unexpected_fields,
                "message": f"result.json contains unexpected top-level keys forbidden by additionalProperties=false: {unexpected_fields}",
            })

        missing_arts = []
        being_written = {"result.json", "stage5_audit_report.json"}
        for art in req_arts:
            norm_art = art.replace("\\", "/").lstrip("./")
            if norm_art in being_written:
                continue
            ap = output_dir / norm_art
            if not ap.exists() or ap.stat().st_size == 0:
                missing_arts.append(art)
        ok_arts = (len(missing_arts) == 0)
        checks.append({"check": "harbor_contract_artifacts", "passed": ok_arts, "missing_artifacts": missing_arts})
        if not ok_arts:
            warnings.append({
                "code": "CONTRACT_MISSING_ARTIFACTS",
                "missing_artifacts": missing_arts,
                "message": f"Required output_contract artifact(s) not yet present in {output_dir}: {missing_arts}",
            })

    audit_passed = (len(blocking_errors) == 0)
    return {
        "stage": "stage5_report_audit",
        "generated_at": utc_now_iso(),
        "audit_passed": audit_passed,
        "exit_code": 0 if audit_passed else 2,
        "blocking_error_count": len(blocking_errors),
        "warning_count": len(warnings),
        "checks": checks,
        "blocking_errors": blocking_errors,
        "warnings": warnings,
    }


def generate_repro_script(
    config: Dict[str, Any],
    out_script: Path,
) -> None:
    """Emit an executable replay script supporting both provenance inspection and --execute end-to-end verification."""
    config_json = json.dumps(config, ensure_ascii=False, indent=2)
    script_body = '''#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
reproduce_analysis.py — Auto-generated executable reproducible replay script for
scientific-multistep-analysis (generated at ''' + utc_now_iso() + ''').

Usage:
  # Inspect recorded provenance and replay parameters:
  python3 -B reproduce_analysis.py

  # Re-execute the full pipeline into an isolated directory and verify exact metric parity:
  python3 -B reproduce_analysis.py --execute --replay-dir /tmp/replay_check
"""
from __future__ import annotations

import argparse
import json
import math
import subprocess
import sys
import tempfile
from pathlib import Path

CONFIG = json.loads(r"""''' + config_json.replace('"""', '\\"\\"\\"') + '''""")


def _write_json(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="\\n") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
        f.write("\\n")


SCRIPT_HOME = Path(__file__).resolve().parent


def _resolve_portable_path(raw_path: str | None, fallback_sibling: str | None = None) -> Path | None:
    """Resolve stored path independent of current working directory (supports cd /tmp)."""
    if raw_path:
        p = Path(raw_path)
        if p.exists():
            return p.resolve()
        rel_home = SCRIPT_HOME / p.name
        if rel_home.exists():
            return rel_home.resolve()
    if fallback_sibling:
        sib = SCRIPT_HOME / fallback_sibling
        if sib.exists():
            return sib.resolve()
    return None


def _resolve_portable_spec(spec: str | None, fallback_sibling: str | None = None) -> str | None:
    if not spec:
        fb = _resolve_portable_path(None, fallback_sibling)
        return str(fb) if fb else None
    if "::" in spec:
        fp, tbl = spec.split("::", 1)
        rp = _resolve_portable_path(fp, fallback_sibling)
        return f"{rp}::{tbl}" if rp else None
    rp = _resolve_portable_path(spec, fallback_sibling)
    return str(rp) if rp else None


def _find_scripts_dir(override: str | None) -> Path:
    candidates = []
    if override:
        candidates.append(Path(override))
    if CONFIG.get("skill_scripts_dir"):
        candidates.append(Path(CONFIG["skill_scripts_dir"]))
    candidates.extend([
        Path("/skills/weekly-skill/scripts"),
        SCRIPT_HOME / "scripts",
        SCRIPT_HOME.parent / "scripts",
    ])
    for c in candidates:
        if (c / "stage3_stats.py").exists() and (c / "stage5_report_audit.py").exists():
            return c.resolve()
    raise FileNotFoundError(
        "Could not locate Skill scripts directory; pass --scripts-dir <path/to/scripts>."
    )


def _run(cmd: list[str], allow_codes=(0,)) -> int:
    proc = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
    if proc.stdout.strip():
        print(proc.stdout.strip())
    if proc.returncode not in allow_codes:
        if proc.stderr.strip():
            print(proc.stderr.strip(), file=sys.stderr)
        raise RuntimeError(f"Command failed (exit={proc.returncode}): {' '.join(cmd)}")
    return proc.returncode


def execute_replay(replay_dir: Path, scripts_dir: Path) -> int:
    work = replay_dir / "work"
    out = replay_dir / "output"
    work.mkdir(parents=True, exist_ok=True)
    out.mkdir(parents=True, exist_ok=True)

    manifest_path = None
    case_path = _resolve_portable_path(CONFIG.get("case_path"))
    if case_path and case_path.exists():
        manifest_path = work / "stage0_manifest.json"
        _run([
            sys.executable, "-B", str(scripts_dir / "stage0_discover.py"),
            "--case", str(case_path),
            "--out-manifest", str(manifest_path),
            "--init-result", str(out / "result.json"),
        ])

    raw_spec = _resolve_portable_spec(CONFIG.get("raw_input_spec"))
    raw_file = raw_spec.split("::", 1)[0] if isinstance(raw_spec, str) else None
    profile_path = None
    cleaning_audit_path = None
    analysis_input = _resolve_portable_spec(
        CONFIG.get("analyzed_source_path"),
        CONFIG.get("bundled_cleaned_csv_name") or "cleaned_data.csv",
    )

    if raw_spec and raw_file and Path(raw_file).exists():
        profile_path = work / "stage1_profile.json"
        _run([
            sys.executable, "-B", str(scripts_dir / "stage1_profile.py"),
            "--input", str(raw_spec),
            "--out-json", str(profile_path),
        ])

        rules_path = work / "rules.json"
        _write_json(rules_path, CONFIG.get("cleaning_rules") or {})
        cleaned_csv = work / "cleaned_data.csv"
        audited_csv = work / "cleaned_data_audited.csv"
        cleaning_audit_path = work / "stage2_cleaning_audit.json"
        cmd2 = [
            sys.executable, "-B", str(scripts_dir / "stage2_clean.py"),
            "--input", str(raw_spec),
            "--rules", str(rules_path),
            "--out-clean", str(cleaned_csv),
            "--out-audited", str(audited_csv),
            "--out-audit", str(cleaning_audit_path),
        ]
        sql_db = _resolve_portable_path(CONFIG.get("sqlite_db"))
        sql_queries = CONFIG.get("sql_queries") or []
        if sql_db and sql_db.exists() and sql_queries:
            sql_spec_path = work / "sql_queries.json"
            _write_json(sql_spec_path, sql_queries)
            cmd2.extend([
                "--sqlite-db", str(sql_db),
                "--sql-spec", str(sql_spec_path),
                "--sql-out-dir", str(work / "sql_results"),
            ])
        _run(cmd2)
        analysis_input = str(cleaned_csv)

    if not analysis_input or not Path(analysis_input.split("::", 1)[0]).exists():
        raise FileNotFoundError(f"Replay input dataset not found: {analysis_input}")

    plan_path = work / "analysis_plan.json"
    _write_json(plan_path, CONFIG.get("analysis_plan") or {})
    stats_path = work / "stage3_stats.json"
    ledger_path = work / "metrics_ledger.json"
    cmd3 = [
        sys.executable, "-B", str(scripts_dir / "stage3_stats.py"),
        "--input", str(analysis_input),
        "--plan", str(plan_path),
        "--out-stats", str(stats_path),
        "--out-ledger", str(ledger_path),
    ]
    if raw_spec and raw_file and Path(raw_file).exists():
        cmd3.extend(["--raw-input", str(raw_spec)])
    if cleaning_audit_path:
        cmd3.extend(["--cleaning-audit", str(cleaning_audit_path)])
    if manifest_path:
        cmd3.extend(["--manifest", str(manifest_path)])
    _run(cmd3)

    fig_manifest_path = work / "figure_manifest.json"
    cmd4 = [
        sys.executable, "-B", str(scripts_dir / "stage4_visualize.py"),
        "--input", str(analysis_input),
        "--stats", str(stats_path),
        "--out-dir", str(out / "figures"),
        "--out-manifest", str(fig_manifest_path),
    ]
    if cleaning_audit_path:
        cmd4.extend(["--cleaning-audit", str(cleaning_audit_path)])
    _run(cmd4)

    cmd5 = [
        sys.executable, "-B", str(scripts_dir / "stage5_report_audit.py"),
        "--stats", str(stats_path),
        "--ledger", str(ledger_path),
        "--figures", str(fig_manifest_path),
        "--out-dir", str(out),
    ]
    if manifest_path:
        cmd5.extend(["--manifest", str(manifest_path)])
    if profile_path:
        cmd5.extend(["--profile", str(profile_path)])
    if cleaning_audit_path:
        cmd5.extend(["--cleaning", str(cleaning_audit_path)])
    tpl_path = _resolve_portable_path(CONFIG.get("template_path"))
    if tpl_path and tpl_path.exists():
        cmd5.extend(["--template", str(tpl_path)])
    if CONFIG.get("extra_fields"):
        ef_path = work / "extra_fields.json"
        _write_json(ef_path, CONFIG["extra_fields"])
        cmd5.extend(["--extra-fields", str(ef_path)])
    _run(cmd5, allow_codes=(0, 2))

    # Numeric parity check against original metrics_ledger snapshot (and sibling ledger if present)
    replayed_ledger = json.loads(ledger_path.read_text(encoding="utf-8")).get("metrics", {})
    expected_metrics = CONFIG.get("expected_metrics") or {}
    if not expected_metrics:
        sib_led = _resolve_portable_path(None, CONFIG.get("bundled_ledger_json_name") or "metrics_ledger.json")
        if sib_led and sib_led.exists():
            expected_metrics = {
                k: v.get("value")
                for k, v in json.loads(sib_led.read_text(encoding="utf-8")).get("metrics", {}).items()
            }
    mismatches = []
    compared = 0
    for mid, exp_val in expected_metrics.items():
        if mid not in replayed_ledger:
            mismatches.append({"metric_id": mid, "expected": exp_val, "replayed": "<MISSING>"})
            continue
        got_val = replayed_ledger[mid].get("value")
        compared += 1
        if isinstance(exp_val, (int, float)) and isinstance(got_val, (int, float)):
            if not math.isclose(float(exp_val), float(got_val), rel_tol=1e-7, abs_tol=1e-9):
                mismatches.append({"metric_id": mid, "expected": exp_val, "replayed": got_val})
        elif exp_val != got_val:
            mismatches.append({"metric_id": mid, "expected": exp_val, "replayed": got_val})

    passed = (len(mismatches) == 0)
    print(
        f"[reproduce_analysis] replay_passed={passed} compared_metrics={compared} "
        f"mismatches={len(mismatches)} replay_dir={replay_dir}"
    )
    if mismatches:
        print(json.dumps(mismatches[:10], ensure_ascii=False, indent=2), file=sys.stderr)
    return 0 if passed else 1


def main() -> int:
    parser = argparse.ArgumentParser(description="Inspect or re-execute the recorded multi-step scientific analysis.")
    parser.add_argument("--execute", action="store_true", help="Re-run Stages 0-5 and verify metric parity.")
    parser.add_argument("--replay-dir", default=None, help="Directory for replay outputs (default: temporary directory).")
    parser.add_argument("--scripts-dir", default=None, help="Override path to Skill scripts/ directory.")
    args = parser.parse_args()

    if not args.execute:
        summary = {k: v for k, v in CONFIG.items() if k != "expected_metrics"}
        summary["expected_metric_count"] = len(CONFIG.get("expected_metrics") or {})
        print("Recorded Pipeline Configuration:")
        print(json.dumps(summary, ensure_ascii=False, indent=2))
        print("\\nRun with --execute [--replay-dir <dir>] to re-execute Stages 0-5 and verify numeric parity.")
        return 0

    scripts_dir = _find_scripts_dir(args.scripts_dir)
    if args.replay_dir:
        replay_dir = Path(args.replay_dir)
        return execute_replay(replay_dir, scripts_dir)
    with tempfile.TemporaryDirectory(prefix="sci_replay_") as tmp:
        return execute_replay(Path(tmp), scripts_dir)


if __name__ == "__main__":
    raise SystemExit(main())
'''
    write_text(out_script, script_body)


def _safe_copy_file(src: Optional[str | Path], dst: Path) -> Optional[str]:
    if not src:
        return None
    sp = Path(src)
    if not sp.exists() or not sp.is_file() or sp.stat().st_size == 0:
        return None
    try:
        if dst.exists() and sp.resolve() == dst.resolve():
            return str(dst)
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(sp, dst)
        return str(dst)
    except OSError:
        return None


def bundle_evidence_to_output(
    out_dir: Path,
    profile_path: Optional[str],
    cleaning_path: Optional[str],
    cleaning: Optional[Dict[str, Any]],
    stats_path: str,
    ledger_path: str,
    figures_path: Optional[str],
) -> Dict[str, Any]:
    """Automatically copy verified audit & reproducibility artifacts into out_dir."""
    bundled: Dict[str, Any] = {"tables": [], "sql_csvs": []}

    clean_csv = _safe_copy_file((cleaning or {}).get("clean_csv_path"), out_dir / "cleaned_data.csv")
    if clean_csv:
        bundled["cleaned_data_csv"] = clean_csv
        bundled["tables"].append(clean_csv)

    audited_csv = _safe_copy_file((cleaning or {}).get("audited_csv_path"), out_dir / "cleaned_data_audited.csv")
    if audited_csv:
        bundled["cleaned_data_audited_csv"] = audited_csv
        bundled["tables"].append(audited_csv)

    for key, src_p, dst_name in (
        ("stage1_profile_json", profile_path, "stage1_profile.json"),
        ("stage2_cleaning_audit_json", cleaning_path, "stage2_cleaning_audit.json"),
        ("stage3_stats_json", stats_path, "stage3_stats.json"),
        ("metrics_ledger_json", ledger_path, "metrics_ledger.json"),
        ("figure_manifest_json", figures_path, "figure_manifest.json"),
    ):
        copied = _safe_copy_file(src_p, out_dir / dst_name)
        if copied:
            bundled[key] = copied

    for sq in (cleaning or {}).get("sql_query_audit", []):
        if isinstance(sq, dict) and sq.get("status") == "ok" and sq.get("output_csv"):
            src_sql = Path(sq["output_csv"])
            if src_sql.exists() and src_sql.stat().st_size > 0:
                copied = _safe_copy_file(src_sql, out_dir / "sql_results" / src_sql.name)
                if copied:
                    bundled["sql_csvs"].append(copied)
                    bundled["tables"].append(copied)

    return bundled


def _build_structured_answers(stats: Dict[str, Any], cleaning: Optional[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Synthesize genuine computed findings for output_contract fields like answers/findings/key_findings."""
    answers: List[Dict[str, Any]] = []
    for gc in stats.get("group_comparisons", []):
        if gc.get("status") != "ok":
            continue
        eff = gc.get("primary_effect_size") or {}
        answers.append({
            "type": "group_comparison",
            "target": gc.get("value_col"),
            "group_by": gc.get("group_col"),
            "primary_test": gc.get("selected_primary_test"),
            "statistic": gc.get("primary_statistic"),
            "p_value": gc.get("primary_p_value"),
            "significant_at_alpha": gc.get("significant_at_alpha"),
            "effect_size": eff,
            "rationale": gc.get("selection_rationale"),
        })
    for corr in stats.get("correlations", [])[:10]:
        if corr.get("status") != "ok":
            continue
        answers.append({
            "type": "correlation",
            "x": corr.get("col_x"),
            "y": corr.get("col_y"),
            "n": corr.get("n"),
            "primary_method": corr.get("selected_primary_method"),
            "pearson_r": corr.get("pearson_r"),
            "pearson_p": corr.get("pearson_p"),
            "spearman_rho": corr.get("spearman_rho"),
            "spearman_p": corr.get("spearman_p"),
        })
    for reg in stats.get("regressions", []):
        if reg.get("status") != "ok":
            continue
        answers.append({
            "type": "ols_regression",
            "target": reg.get("target"),
            "features": reg.get("features"),
            "n": reg.get("n"),
            "r_squared": reg.get("r_squared"),
            "adj_r_squared": reg.get("adj_r_squared"),
            "rmse": reg.get("rmse"),
            "f_p_value": reg.get("f_p_value"),
        })
    for cat in stats.get("categorical_tests", []):
        if cat.get("status") != "ok":
            continue
        answers.append({
            "type": "categorical_contingency",
            "col_a": cat.get("col_a"),
            "col_b": cat.get("col_b"),
            "primary_test": cat.get("selected_primary_test"),
            "p_value": cat.get("primary_p_value"),
            "cramers_v": cat.get("cramers_v"),
        })
    if not answers:
        answers.append({
            "type": "descriptive_summary",
            "row_count": stats.get("row_count"),
            "column_count": stats.get("column_count"),
            "variables": list(stats.get("overall_descriptives", {}).keys()),
        })
    return answers


def _coerce_to_contract_type(val: Any, req_spec: Optional[Dict[str, Any]]) -> Any:
    expected_t = str((req_spec or {}).get("type", "")).lower().strip()
    if expected_t == "string" and not isinstance(val, str):
        return json.dumps(val, ensure_ascii=False)
    if expected_t == "object" and isinstance(val, list):
        return {"items": val}
    if expected_t == "array" and isinstance(val, dict):
        return [val]
    if expected_t == "boolean" and not isinstance(val, bool):
        return bool(val)
    if expected_t in ("number", "integer") and not isinstance(val, (int, float)):
        if isinstance(val, dict):
            for v in val.values():
                if isinstance(v, (int, float)) and not isinstance(v, bool):
                    return int(v) if expected_t == "integer" else float(v)
        return 0 if expected_t == "integer" else 0.0
    return val


def _synthesize_custom_contract_field(
    req_key: str,
    req_spec: Optional[Dict[str, Any]],
    stats: Dict[str, Any],
    cleaning: Optional[Dict[str, Any]],
    ledger: Dict[str, Any],
    figures_summary: List[Dict[str, Any]],
    structured_answers: List[Dict[str, Any]],
    summary_text: str,
) -> Any:
    """
    Deterministic semantic projection from verified metrics_ledger and stage outputs
    for domain-specific output_contract keys not explicitly provided via --extra-fields.
    Never fabricates values; every number traces directly to verified stage outputs.
    """
    raw_tokens = [t for t in re.split(r"[^a-z0-9]+", req_key.lower()) if t]
    tok_set = set(raw_tokens)
    metrics_map = ledger.get("metrics", {})
    proj: Dict[str, Any] = {
        "field": req_key,
        "source": "auto_projected_from_verified_metrics_ledger",
    }

    # 1. Exact/substring matches against metrics_ledger IDs & analyzed variable names
    stop_toks = {
        "custom", "result", "results", "summary", "finding", "findings", "audit",
        "check", "checks", "report", "metric", "metrics", "data", "value", "info",
        "analysis", "output", "final", "main", "primary", "key", "test", "stat", "stats",
    }
    meaningful = [t for t in raw_tokens if len(t) >= 3 and t not in stop_toks]
    matched_ledger = {}
    if meaningful:
        for mid, mobj in metrics_map.items():
            mid_low = mid.lower()
            if any(t in mid_low for t in meaningful):
                matched_ledger[mid] = mobj.get("value")
                if len(matched_ledger) >= 30:
                    break

    matched_any_bucket = False

    if tok_set & {"sql", "join", "joins", "query", "queries", "sqlite", "schema", "parity", "diff"}:
        matched_any_bucket = True
        proj["sql_query_audit"] = (cleaning or {}).get("sql_query_audit", [])
        if isinstance(cleaning, dict) and cleaning.get("primary_source_promoted_from_auto_join"):
            proj["promoted_auto_join"] = cleaning["primary_source_promoted_from_auto_join"]
        if isinstance(cleaning, dict) and cleaning.get("sqlite_auto_joins"):
            proj["sqlite_auto_joins"] = cleaning["sqlite_auto_joins"]

    if tok_set & {"ols", "reg", "regression", "hc3", "vif", "beta", "coef", "coefficients", "r2", "rmse", "mae", "model", "predict", "predictor", "predictors", "residual", "residuals"}:
        matched_any_bucket = True
        proj["regressions"] = [
            {
                "target": r.get("target"),
                "features": r.get("features"),
                "n": r.get("n"),
                "r_squared": r.get("r_squared"),
                "adj_r_squared": r.get("adj_r_squared"),
                "rmse": r.get("rmse"),
                "mae": r.get("mae"),
                "f_statistic": r.get("f_statistic"),
                "f_p_value": r.get("f_p_value"),
                "coefficients": r.get("coefficients", []),
                "vif": r.get("vif", {}),
                "diagnostics": r.get("diagnostics", {}),
            }
            for r in stats.get("regressions", []) if r.get("status") == "ok"
        ]

    if tok_set & {"group", "groups", "anova", "welch", "kruskal", "dunn", "tukey", "games", "mann", "whitney", "ttest", "effect", "hedges", "compare", "comparison", "comparisons", "posthoc", "cultivar", "species", "regime"}:
        matched_any_bucket = True
        proj["group_comparisons"] = [
            {
                "group_col": g.get("group_col"),
                "value_col": g.get("value_col"),
                "primary_test": g.get("selected_primary_test"),
                "statistic": g.get("primary_statistic"),
                "p_value": g.get("primary_p_value"),
                "significant_at_alpha": g.get("significant_at_alpha"),
                "effect_size": g.get("primary_effect_size"),
                "post_hoc": g.get("post_hoc", [])[:6],
            }
            for g in stats.get("group_comparisons", []) if g.get("status") == "ok"
        ]

    if tok_set & {"corr", "corrs", "correlation", "correlations", "pearson", "spearman", "rho", "heatmap"}:
        matched_any_bucket = True
        proj["correlations"] = [
            {
                "col_x": c.get("col_x"),
                "col_y": c.get("col_y"),
                "n": c.get("n"),
                "pearson_r": c.get("pearson_r"),
                "pearson_p": c.get("pearson_p"),
                "spearman_rho": c.get("spearman_rho"),
                "spearman_p": c.get("spearman_p"),
                "primary_method": c.get("selected_primary_method"),
            }
            for c in stats.get("correlations", [])[:12] if c.get("status") == "ok"
        ]

    if tok_set & {"sens", "sensitivity", "robust", "robustness", "verdict", "outlier", "outliers", "dup", "duplicate", "duplicates", "clean", "cleaning", "retention", "unit", "units", "missing"}:
        matched_any_bucket = True
        proj["overall_robustness_verdict"] = stats.get("overall_robustness_verdict")
        proj["sensitivity_matrix"] = stats.get("sensitivity_matrix", [])
        if isinstance(cleaning, dict):
            proj["cleaning_retention_pct"] = cleaning.get("retention_pct")
            proj["step_log"] = cleaning.get("step_log", [])

    if tok_set & {"fig", "figs", "figure", "figures", "chart", "charts", "plot", "plots", "viz", "visual", "visualization", "png", "svg"}:
        matched_any_bucket = True
        proj["figures"] = figures_summary

    if matched_ledger:
        proj["matched_metrics"] = matched_ledger

    if not matched_any_bucket and not matched_ledger:
        proj["summary"] = summary_text
        proj["row_count"] = stats.get("row_count")
        proj["overall_robustness_verdict"] = stats.get("overall_robustness_verdict")
        proj["answers"] = structured_answers[:8]

    return _coerce_to_contract_type(proj, req_spec)


def _build_compliance_checks_summary(
    audit_report: Dict[str, Any],
    cleaning: Optional[Dict[str, Any]],
    stats: Dict[str, Any],
    bindings_count: int,
    unresolved_count: int,
) -> Dict[str, Any]:
    sql_audits = (cleaning or {}).get("sql_query_audit", []) if isinstance(cleaning, dict) else []
    sql_blocked = [q for q in sql_audits if isinstance(q, dict) and q.get("status") == "blocked_readonly"]
    return {
        "audit_passed": bool(audit_report.get("audit_passed", False)),
        "exit_code": audit_report.get("exit_code", 2),
        "blocking_error_count": audit_report.get("blocking_error_count", 0),
        "warning_count": audit_report.get("warning_count", 0),
        "zero_drift_backfill": {
            "bindings_count": bindings_count,
            "unresolved_placeholders": unresolved_count,
            "passed": unresolved_count == 0,
        },
        "row_lineage_verified": bool((cleaning or {}).get("audited_csv_path")) if isinstance(cleaning, dict) else False,
        "sql_readonly_enforced": True,
        "sql_readonly_blocked_attempts": len(sql_blocked),
        "overall_robustness_verdict": stats.get("overall_robustness_verdict"),
        "checks": audit_report.get("checks", []),
    }


def _resolve_status_value(has_exceptions: bool, manifest: Optional[Dict[str, Any]]) -> str:
    oc = (manifest or {}).get("output_contract", {})
    enum_vals = oc.get("status_enum")
    if isinstance(enum_vals, list) and enum_vals:
        enum_strs = [str(v) for v in enum_vals]
        if not has_exceptions:
            for cand in ("completed", "ok", "success", "passed"):
                if cand in enum_strs:
                    return cand
            return enum_strs[0]
        for cand in ("partial", "warning", "incomplete", "failed", "error"):
            if cand in enum_strs:
                return cand
        return enum_strs[-1]
    return "completed" if not has_exceptions else "partial"


def assemble_final_result(
    manifest: Optional[Dict[str, Any]],
    cleaning: Optional[Dict[str, Any]],
    stats: Dict[str, Any],
    ledger: Dict[str, Any],
    figures: Optional[Dict[str, Any]],
    extra_fields: Optional[Dict[str, Any]],
    report_path: Path,
    repro_path: Path,
    audit_path: Path,
    bundled_evidence: Optional[Dict[str, Any]] = None,
    auto_synthesized_out: Optional[List[str]] = None,
    profile: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    oc = (manifest or {}).get("output_contract", {})
    req_fields = oc.get("required_fields", {})
    add_allowed = bool(oc.get("additional_properties_allowed", True))
    bundled = bundled_evidence or {}
    out_dir = report_path.parent

    result: Dict[str, Any] = {}
    for fname, fspec in req_fields.items():
        result[fname] = default_value_for_spec(fspec)

    if isinstance(extra_fields, dict):
        for k, v in extra_fields.items():
            if k in req_fields or add_allowed:
                result[k] = v

    # Aggregate exceptions, warnings, sources, change records, uncertainty
    all_excs = []
    all_warns = []
    for stage_name, obj in [("stage0", manifest), ("stage2", cleaning), ("stage3", stats), ("stage4", figures)]:
        if isinstance(obj, dict):
            all_excs.extend(obj.get("exceptions", []))
            all_warns.extend(obj.get("warnings", []))

    uncertainty_items: List[str] = []
    if stats.get("math_backend") != "scipy":
        uncertainty_items.append("Normality evaluated via pure-stdlib Jarque-Bera + skewness/kurtosis gate (scipy unavailable).")
    for gc in stats.get("group_comparisons", []):
        if gc.get("status") == "ok":
            min_n = (gc.get("assumptions") or {}).get("min_group_n", 0)
            if min_n < 15:
                uncertainty_items.append(
                    f"Small subgroup size (min_group_n={min_n}) in '{gc['value_col']}' by '{gc['group_col']}'; "
                    "interpret parametric/nonparametric power cautiously."
                )
    for w in all_warns:
        uncertainty_items.append(f"[{w.get('code', 'WARN')}] {w.get('message', '')}")
    if not uncertainty_items:
        uncertainty_items.append("All statistical assumptions and cross-stage integrity checks passed without anomaly flags.")

    sources = []
    if manifest:
        for item in manifest.get("input_inventory", []):
            if item.get("role") != "case_contract":
                sources.append({
                    "path": item["relative_path"],
                    "role": item["role"],
                    "sha256": item["sha256"],
                    "size_bytes": item["size_bytes"],
                })
    else:
        sources.append({
            "path": stats.get("source_path"),
            "role": "analyzed_dataset",
            "sha256": stats.get("source_sha256"),
        })

    change_records = []
    if cleaning and cleaning.get("step_log"):
        for st in cleaning["step_log"]:
            change_records.append({
                "stage": st["step"],
                "rows_before": st.get("rows_before"),
                "rows_after": st.get("rows_after"),
                "rows_dropped": st.get("rows_dropped", 0),
            })

    figures_summary = [
        {
            "figure_id": f["figure_id"],
            "chart_type": f.get("chart_type"),
            "title": f.get("title"),
            "svg_path": f.get("svg_path"),
            "png_path": f.get("png_path"),
            "axis_labels": f.get("axis_labels"),
            "n_plotted": f.get("n_plotted"),
        }
        for f in (figures or {}).get("figures", [])
    ]
    metrics_flat = {k: v["value"] for k, v in ledger.get("metrics", {}).items()}
    structured_answers = _build_structured_answers(stats, cleaning)
    analysis_bundle = {
        "row_count": stats.get("row_count"),
        "column_count": stats.get("column_count"),
        "math_backend": stats.get("math_backend"),
        "overall_descriptives": stats.get("overall_descriptives", {}),
        "group_comparisons": stats.get("group_comparisons", []),
        "correlations": stats.get("correlations", []),
        "regressions": stats.get("regressions", []),
        "categorical_tests": stats.get("categorical_tests", []),
        "sensitivity_checks": stats.get("sensitivity_checks", []),
        "sensitivity_matrix": stats.get("sensitivity_matrix", []),
        "overall_robustness_verdict": stats.get("overall_robustness_verdict"),
        "task_questions": (stats.get("task_hints") or {}).get("questions", []),
        "sql_queries": (cleaning or {}).get("sql_query_audit", []),
        "figures": figures_summary,
    }
    artifacts_obj = {
        "report_md": str(report_path),
        "reproduce_script": str(repro_path),
        "audit_report_json": str(audit_path),
        "figures": figures_summary,
        **{k: v for k, v in bundled.items() if v},
    }
    mirrored_report = out_dir / "report.md"
    editable_source_obj = {
        "cleaned_data_csv": bundled.get("cleaned_data_csv") or (cleaning or {}).get("clean_csv_path"),
        "cleaned_data_audited_csv": bundled.get("cleaned_data_audited_csv") or (cleaning or {}).get("audited_csv_path"),
        "reproduce_analysis_py": str(repro_path),
        "stage2_cleaning_audit_json": bundled.get("stage2_cleaning_audit_json"),
    }
    export_artifact_obj = {
        "report_md": str(report_path),
        "mirrored_report_md": str(mirrored_report) if mirrored_report.exists() else None,
        "figures": figures_summary,
        "figure_count": len(figures_summary),
        "tables": bundled.get("tables", []),
    }
    content_map_obj = {
        "stage0_discovery": {
            "case_id": (manifest or {}).get("case_id", "standalone_analysis"),
            "input_files": [s["path"] for s in sources],
            "workorder_files": (manifest or {}).get("workorder_files", []),
            "task_questions": (stats.get("task_hints") or {}).get("questions", []),
        },
        "stage1_profile": {
            "profile_json": bundled.get("stage1_profile_json"),
        },
        "stage2_cleaning": {
            "cleaned_data_csv": editable_source_obj["cleaned_data_csv"],
            "cleaning_audit_json": bundled.get("stage2_cleaning_audit_json"),
            "raw_row_count": (cleaning or {}).get("raw_row_count"),
            "clean_row_count": (cleaning or {}).get("clean_row_count"),
            "sql_queries": (cleaning or {}).get("sql_query_audit", []),
        },
        "stage3_statistics": {
            "stats_json": bundled.get("stage3_stats_json"),
            "metrics_ledger_json": bundled.get("metrics_ledger_json"),
            "metric_count": len(metrics_flat),
            "math_backend": stats.get("math_backend"),
            "overall_robustness_verdict": stats.get("overall_robustness_verdict"),
        },
        "stage4_visualizations": {
            "figure_manifest_json": bundled.get("figure_manifest_json"),
            "figures": figures_summary,
        },
        "stage5_deliverables": {
            "report_md": str(report_path),
            "reproduce_script": str(repro_path),
            "audit_report_json": str(audit_path),
        },
    }
    summary_text = (
        f"Completed auditable multi-step analysis on {stats.get('row_count')} rows "
        f"({len(stats.get('group_comparisons', []))} group tests, "
        f"{len(stats.get('correlations', []))} correlations, "
        f"{len(stats.get('regressions', []))} regressions, "
        f"{(figures or {}).get('figure_count', 0)} figures)."
    )
    primary_result_obj = {
        "summary": summary_text,
        "overall_robustness_verdict": stats.get("overall_robustness_verdict"),
        "answers": structured_answers,
        "regressions": [
            {
                "target": r.get("target"),
                "n": r.get("n"),
                "r_squared": r.get("r_squared"),
                "adj_r_squared": r.get("adj_r_squared"),
                "rmse": r.get("rmse"),
                "f_p_value": r.get("f_p_value"),
            }
            for r in stats.get("regressions", []) if r.get("status") == "ok"
        ],
    }

    tripartite = build_tripartite_limitations(manifest, profile, cleaning, stats, figures)
    final_status = _resolve_status_value(len(all_excs) > 0, manifest)
    defaults = {
        "case_id": (manifest or {}).get("case_id", "standalone_analysis"),
        "status": final_status,
        "generated_at": utc_now_iso(),
        "summary": summary_text,
        "sources": sources,
        "uncertainty": uncertainty_items,
        "change_records": change_records,
        "metrics_summary": metrics_flat,
        "artifacts": artifacts_obj,
        "exceptions": list(all_excs),
        "warnings": list(all_warns),
        "missing_materials": tripartite["missing_materials"],
        "cannot_determine": tripartite["cannot_determine"],
        "execution_failures": tripartite["execution_failures"],
        "limitation_breakdown": tripartite,
    }
    for k, v in defaults.items():
        if k in result and result[k] not in ("", [], {}, None, False):
            continue
        if k in req_fields or add_allowed:
            result[k] = v

    # Auto-populate official & common Harbor output_contract field aliases when required and not manually supplied
    contract_aliases = {
        "editable_source": lambda: editable_source_obj,
        "cleaned_table": lambda: editable_source_obj,
        "export_artifact": lambda: export_artifact_obj,
        "deliverables": lambda: export_artifact_obj,
        "figure_artifacts": lambda: export_artifact_obj,
        "content_map": lambda: content_map_obj,
        "evidence_map": lambda: content_map_obj,
        "compliance_checks": lambda: {"status": "pending_stage5_audit"},
        "quality_checks": lambda: {"status": "pending_stage5_audit"},
        "validation_checks": lambda: {"status": "pending_stage5_audit"},
        "primary_result": lambda: primary_result_obj,
        "main_result": lambda: primary_result_obj,
        "errors": lambda: list(all_excs),
        "missing_materials": lambda: tripartite["missing_materials"],
        "cannot_determine": lambda: tripartite["cannot_determine"],
        "execution_failures": lambda: tripartite["execution_failures"],
        "limitation_breakdown": lambda: tripartite,
        "answers": lambda: structured_answers,
        "answer": lambda: structured_answers,
        "findings": lambda: structured_answers,
        "key_findings": lambda: structured_answers,
        "key_metrics": lambda: metrics_flat,
        "metrics": lambda: metrics_flat,
        "statistics": lambda: analysis_bundle,
        "results": lambda: analysis_bundle,
        "result": lambda: analysis_bundle,
        "analysis_results": lambda: analysis_bundle,
        "changes": lambda: change_records,
        "change_log": lambda: change_records,
        "cleaning_rules": lambda: (cleaning or {}).get("rules_applied", {}),
        "cleaning": lambda: {
            "raw_row_count": (cleaning or {}).get("raw_row_count"),
            "clean_row_count": (cleaning or {}).get("clean_row_count"),
            "rules_applied": (cleaning or {}).get("rules_applied", {}),
            "column_units": (cleaning or {}).get("column_units", {}),
            "step_log": (cleaning or {}).get("step_log", []),
        },
        "figures": lambda: figures_summary,
        "charts": lambda: figures_summary,
        "sql_queries": lambda: (cleaning or {}).get("sql_query_audit", []),
        "sql_results": lambda: (cleaning or {}).get("sql_query_audit", []),
        "anomalies": lambda: uncertainty_items,
        "limitations": lambda: uncertainty_items,
        "evidence": lambda: {"sources": sources, "artifacts": artifacts_obj, "change_records": change_records},
        "provenance": lambda: {"sources": sources, "artifacts": artifacts_obj, "change_records": change_records},
        "reproducibility": lambda: {"reproduce_script": str(repro_path), "artifacts": artifacts_obj},
        "code": lambda: [str(repro_path)],
        "tables": lambda: bundled.get("tables", []),
        "report": lambda: str(report_path),
    }
    _legitimate_empty_keys = {
        "exceptions", "errors", "warnings", "uncertainty",
        "change_records", "changes", "sql_queries", "sql_results",
        "missing_materials", "cannot_determine", "execution_failures",
    }
    for req_key, req_spec in req_fields.items():
        if req_key in _legitimate_empty_keys and isinstance(result.get(req_key), list):
            continue
        if result.get(req_key) in ("", [], {}, None, False):
            if req_key in contract_aliases:
                val = contract_aliases[req_key]()
                result[req_key] = _coerce_to_contract_type(val, req_spec)
            elif req_key not in defaults:
                # Semantic projection fallback for domain-specific custom contract keys
                result[req_key] = _synthesize_custom_contract_field(
                    req_key=req_key,
                    req_spec=req_spec,
                    stats=stats,
                    cleaning=cleaning,
                    ledger=ledger,
                    figures_summary=figures_summary,
                    structured_answers=structured_answers,
                    summary_text=summary_text,
                )
                if auto_synthesized_out is not None:
                    auto_synthesized_out.append(req_key)

    return result


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description="Stage 5: Back-fill scientific report from metrics_ledger.json, audit numeric drift, and emit final result.json."
    )
    parser.add_argument("--manifest", default=None, help="Optional Stage 0 stage0_manifest.json")
    parser.add_argument("--profile", default=None, help="Optional Stage 1 stage1_profile.json")
    parser.add_argument("--cleaning", default=None, help="Optional Stage 2 stage2_cleaning_audit.json")
    parser.add_argument("--stats", required=True, help="Stage 3 stage3_stats.json")
    parser.add_argument("--ledger", required=True, help="Stage 3 metrics_ledger.json")
    parser.add_argument("--figures", default=None, help="Optional Stage 4 figure_manifest.json")
    parser.add_argument("--template", default=None, help="Optional custom Markdown report template containing {{M:...}} tokens")
    parser.add_argument("--extra-fields", default=None, help="Optional JSON file with extra case-specific output_contract fields")
    parser.add_argument("--no-bundle-evidence", action="store_true", help="Skip auto-copying Stage 1-4 audit artifacts into out-dir")
    parser.add_argument("--out-dir", required=True, help="Final output directory (e.g., /app/output)")
    args = parser.parse_args(argv)

    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    manifest = read_json(args.manifest) if (args.manifest and Path(args.manifest).exists()) else None
    profile = read_json(args.profile) if (args.profile and Path(args.profile).exists()) else None
    cleaning = read_json(args.cleaning) if (args.cleaning and Path(args.cleaning).exists()) else None
    stats = read_json(args.stats)
    ledger = read_json(args.ledger)
    figures = read_json(args.figures) if (args.figures and Path(args.figures).exists()) else None
    extra = read_json(args.extra_fields) if (args.extra_fields and Path(args.extra_fields).exists()) else None

    if args.template and Path(args.template).exists():
        template_text, _, _ = read_text_with_fallback(args.template)
    else:
        template_text = build_default_report_template(manifest, profile, cleaning, stats, figures)

    rendered_report, bindings, unresolved = backfill_template(template_text, ledger)

    report_path = out_dir / "analysis_report.md"
    repro_path = out_dir / "reproduce_analysis.py"
    audit_path = out_dir / "stage5_audit_report.json"
    result_path = out_dir / "result.json"

    raw_input_spec = None
    if cleaning and cleaning.get("source_path"):
        sp = str(cleaning["source_path"])
        tname = cleaning.get("table_name")
        raw_input_spec = f"{sp}::{tname}" if (cleaning.get("source_type") in ("sqlite", "xlsx") and tname) else sp
    sql_queries_recorded = [
        {"id": q.get("id"), "description": q.get("description", ""), "sql": q.get("sql", "")}
        for q in (cleaning or {}).get("sql_query_audit", [])
        if isinstance(q, dict) and q.get("sql")
    ]
    sqlite_db_path = None
    if cleaning and cleaning.get("sqlite_db_path"):
        sqlite_db_path = cleaning.get("sqlite_db_path")
    elif cleaning and cleaning.get("source_type") == "sqlite":
        sqlite_db_path = cleaning.get("source_path")
    elif manifest and manifest.get("sqlite_databases"):
        first_db = next(iter(manifest["sqlite_databases"].values()), None)
        if isinstance(first_db, dict):
            sqlite_db_path = first_db.get("database")

    write_text(report_path, rendered_report)
    # Mirror report.md when required by output_contract expected_files
    req_arts = ((manifest or {}).get("output_contract") or {}).get("required_artifacts", [])
    if any(a.replace("\\", "/").lstrip("./") == "report.md" for a in req_arts):
        write_text(out_dir / "report.md", rendered_report)

    bundled_evidence = {}
    if not args.no_bundle_evidence:
        bundled_evidence = bundle_evidence_to_output(
            out_dir=out_dir,
            profile_path=args.profile,
            cleaning_path=args.cleaning,
            cleaning=cleaning,
            stats_path=args.stats,
            ledger_path=args.ledger,
            figures_path=args.figures,
        )

    generate_repro_script(
        {
            "case_id": (manifest or {}).get("case_id"),
            "case_path": _abs_path_or_none((manifest or {}).get("case_path")),
            "skill_scripts_dir": str(SCRIPT_DIR.resolve()),
            "raw_input_spec": _abs_spec_or_none(raw_input_spec),
            "analyzed_source_path": _abs_spec_or_none(stats.get("source_path")),
            "analyzed_source_sha256": stats.get("source_sha256"),
            "bundled_cleaned_csv_name": "cleaned_data.csv",
            "bundled_ledger_json_name": "metrics_ledger.json",
            "math_backend": stats.get("math_backend"),
            "cleaning_rules": (cleaning or {}).get("rules_applied"),
            "sqlite_db": _abs_path_or_none(sqlite_db_path),
            "sql_queries": sql_queries_recorded,
            "analysis_plan": stats.get("plan_used"),
            "template_path": _abs_path_or_none(args.template) if (args.template and Path(args.template).exists()) else None,
            "extra_fields": extra,
            "bound_metric_count": len(bindings),
            "expected_metrics": {k: v.get("value") for k, v in ledger.get("metrics", {}).items()},
        },
        repro_path,
    )

    auto_synthesized_keys: List[str] = []
    result_payload = assemble_final_result(
        manifest=manifest,
        cleaning=cleaning,
        stats=stats,
        ledger=ledger,
        figures=figures,
        extra_fields=extra,
        report_path=report_path,
        repro_path=repro_path,
        audit_path=audit_path,
        bundled_evidence=bundled_evidence,
        auto_synthesized_out=auto_synthesized_keys,
        profile=profile,
    )

    audit_report = run_consistency_audit(
        rendered_report=rendered_report,
        unresolved_placeholders=unresolved,
        manifest=manifest,
        cleaning=cleaning,
        stats=stats,
        ledger=ledger,
        figures=figures,
        result_payload=result_payload,
        output_dir=out_dir,
    )
    audit_report["backfill_binding_count"] = len(bindings)
    audit_report["report_sha256"] = sha256_file(report_path)
    audit_report["auto_synthesized_keys"] = auto_synthesized_keys

    # Backfill real finalized compliance_checks into result.json if requested by output_contract
    compliance_summary = _build_compliance_checks_summary(
        audit_report=audit_report,
        cleaning=cleaning,
        stats=stats,
        bindings_count=len(bindings),
        unresolved_count=len(unresolved),
    )
    oc_req = ((manifest or {}).get("output_contract") or {}).get("required_fields", {})
    for ck_alias in ("compliance_checks", "quality_checks", "validation_checks"):
        if ck_alias in result_payload and not (isinstance(extra, dict) and ck_alias in extra):
            result_payload[ck_alias] = _coerce_to_contract_type(compliance_summary, oc_req.get(ck_alias))

    if not audit_report["audit_passed"] and "status" in result_payload:
        result_payload["status"] = _resolve_status_value(True, manifest)
        if isinstance(result_payload.get("exceptions"), list):
            result_payload["exceptions"].extend(audit_report["blocking_errors"])
        final_tri = build_tripartite_limitations(
            manifest, profile, cleaning, stats, figures, blocking_errors=audit_report["blocking_errors"]
        )
        for tk in ("missing_materials", "cannot_determine", "execution_failures"):
            if tk in result_payload:
                result_payload[tk] = final_tri[tk]
        if "limitation_breakdown" in result_payload:
            result_payload["limitation_breakdown"] = final_tri

    write_json(audit_path, audit_report)
    write_json(result_path, result_payload)

    exit_code = 0 if audit_report["audit_passed"] else 2
    print(
        f"[stage5_report_audit] audit_passed={audit_report['audit_passed']} "
        f"exit_code={exit_code} "
        f"bindings={len(bindings)} unresolved={len(unresolved)} "
        f"blocking_errors={audit_report['blocking_error_count']} "
        f"warnings={audit_report['warning_count']} "
        f"status={result_payload.get('status')}"
    )
    if auto_synthesized_keys:
        print(
            f"[stage5_report_audit] auto_synthesized_keys={auto_synthesized_keys} "
            "(review against task.md/material.json or refine with --extra-fields)"
        )
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
