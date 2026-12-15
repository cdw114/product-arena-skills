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
            diag = reg.get("diagnostics", {})
            lines.append(
                f"  - High-influence points (Cook's D > 4/n): `{diag.get('high_influence_count')}` "
                f"(max D = `{diag.get('max_cooks_d')}`); Multicollinearity warning (VIF > 10): `{diag.get('multicollinearity_warning')}`"
            )
        lines.append("")

    if stats.get("sensitivity_checks"):
        lines.append("### 3.5 Raw-vs-Cleaned Sensitivity Verification")
        for sc in stats["sensitivity_checks"]:
            sk = normalize_col_name(sc.get("key", "check"))
            lines.append(
                f"- `{sc['key']}` ({sc['type']}): conclusion_stable = `{{{{M:sensitivity.{sk}.conclusion_stable}}}}`"
            )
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

    # Section 5: Exceptions, Limitations & Uncertainty
    lines.append("## 5. Exceptions, Unresolved Anomalies & Uncertainty")
    all_warns = []
    all_excs = []
    for src_name, obj in [("stage0", manifest), ("stage1", profile), ("stage2", cleaning), ("stage3", stats), ("stage4", figures)]:
        if isinstance(obj, dict):
            for w in obj.get("warnings", []):
                all_warns.append((src_name, w))
            for e in obj.get("exceptions", []):
                all_excs.append((src_name, e))
    if not all_warns and not all_excs:
        lines.append("- No warnings or exceptions recorded across Stages 0-4.")
    else:
        for src_name, e in all_excs:
            lines.append(f"- **[EXCEPTION/{src_name}]** `{e.get('code', 'ERROR')}`: {e.get('message', str(e))}")
        for src_name, w in all_warns:
            lines.append(f"- **[WARNING/{src_name}]** `{w.get('code', 'WARN')}`: {w.get('message', str(w))}")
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
    if manifest:
        oc = manifest.get("output_contract", {})
        req_fields = oc.get("required_fields", {})
        req_arts = oc.get("required_artifacts", [])
        missing_fields = [k for k in req_fields.keys() if k not in result_payload]
        ok_fields = (len(missing_fields) == 0) and ("case_id" in result_payload)
        checks.append({"check": "harbor_contract_fields", "passed": ok_fields, "missing_fields": missing_fields})
        if not ok_fields:
            blocking_errors.append({
                "code": "CONTRACT_MISSING_FIELDS",
                "missing_fields": missing_fields,
                "message": f"result.json is missing required output_contract fields: {missing_fields}",
            })

        missing_arts = []
        for art in req_arts:
            ap = output_dir / art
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

    return {
        "stage": "stage5_report_audit",
        "generated_at": utc_now_iso(),
        "audit_passed": (len(blocking_errors) == 0),
        "blocking_error_count": len(blocking_errors),
        "warning_count": len(warnings),
        "checks": checks,
        "blocking_errors": blocking_errors,
        "warnings": warnings,
    }


def generate_repro_script(
    args_dict: Dict[str, Any],
    out_script: Path,
) -> None:
    """Emit a self-contained replay script documenting exact pipeline parameters."""
    script_body = f'''#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
reproduce_analysis.py — Auto-generated reproducible replay manifest for
scientific-multistep-analysis (generated at {utc_now_iso()}).
"""
import json
import subprocess
import sys
from pathlib import Path

SKILL_SCRIPTS = Path(__file__).resolve().parent / "scripts_ref"
CONFIG = {json.dumps(args_dict, ensure_ascii=False, indent=2)}

def main():
    print("Recorded Pipeline Configuration:")
    print(json.dumps(CONFIG, ensure_ascii=False, indent=2))
    print("\\nTo replay each stage with /skills/weekly-skill/scripts:")
    print("  1. stage0_discover.py --case <case.json> --out-manifest stage0_manifest.json")
    print("  2. stage1_profile.py  --input <raw_sources> --out-json stage1_profile.json")
    print("  3. stage2_clean.py    --input <raw_source> --rules <rules.json> --out-clean cleaned.csv --out-audit stage2_cleaning_audit.json")
    print("  4. stage3_stats.py    --input cleaned.csv --raw-input <raw_source> --out-stats stage3_stats.json --out-ledger metrics_ledger.json")
    print("  5. stage4_visualize.py --input cleaned.csv --stats stage3_stats.json --out-dir figures --out-manifest figure_manifest.json")
    print("  6. stage5_report_audit.py --stats stage3_stats.json --ledger metrics_ledger.json --out-dir /app/output")

if __name__ == "__main__":
    main()
'''
    write_text(out_script, script_body)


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
) -> Dict[str, Any]:
    oc = (manifest or {}).get("output_contract", {})
    req_fields = oc.get("required_fields", {})
    add_allowed = bool(oc.get("additional_properties_allowed", True))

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

    final_status = "completed" if len(all_excs) == 0 else "partial"
    defaults = {
        "case_id": (manifest or {}).get("case_id", "standalone_analysis"),
        "status": final_status,
        "generated_at": utc_now_iso(),
        "summary": (
            f"Completed auditable multi-step analysis on {stats.get('row_count')} rows "
            f"({len(stats.get('group_comparisons', []))} group tests, "
            f"{len(stats.get('correlations', []))} correlations, "
            f"{len(stats.get('regressions', []))} regressions, "
            f"{(figures or {}).get('figure_count', 0)} figures)."
        ),
        "sources": sources,
        "uncertainty": uncertainty_items,
        "change_records": change_records,
        "metrics_summary": {
            k: v["value"] for k, v in ledger.get("metrics", {}).items()
        },
        "artifacts": {
            "report_md": str(report_path),
            "reproduce_script": str(repro_path),
            "audit_report_json": str(audit_path),
            "figures": [
                {
                    "figure_id": f["figure_id"],
                    "svg_path": f.get("svg_path"),
                    "png_path": f.get("png_path"),
                }
                for f in (figures or {}).get("figures", [])
            ],
        },
        "exceptions": all_excs,
        "warnings": all_warns,
    }
    for k, v in defaults.items():
        if k in result and result[k] not in ("", [], {}, None, False):
            continue
        if k in req_fields or add_allowed:
            result[k] = v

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

    write_text(report_path, rendered_report)
    generate_repro_script(
        {
            "case_id": (manifest or {}).get("case_id"),
            "source_path": stats.get("source_path"),
            "source_sha256": stats.get("source_sha256"),
            "math_backend": stats.get("math_backend"),
            "bound_metric_count": len(bindings),
        },
        repro_path,
    )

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

    if not audit_report["audit_passed"] and "status" in result_payload:
        result_payload["status"] = "partial"
        if isinstance(result_payload.get("exceptions"), list):
            result_payload["exceptions"].extend(audit_report["blocking_errors"])

    write_json(audit_path, audit_report)
    write_json(result_path, result_payload)

    print(
        f"[stage5_report_audit] audit_passed={audit_report['audit_passed']} "
        f"bindings={len(bindings)} unresolved={len(unresolved)} "
        f"blocking_errors={audit_report['blocking_error_count']} "
        f"warnings={audit_report['warning_count']} "
        f"status={result_payload.get('status')}"
    )
    return 0 if audit_report["audit_passed"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
