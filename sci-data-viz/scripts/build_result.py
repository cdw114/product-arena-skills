#!/usr/bin/env python3
"""Step 6: Assemble, project, and validate /app/output/result.json strictly honoring /input/case.json output_contract.

Design principles (v2.1.0):
  - Compact, high-signal result.json (~5-18 KB): avoids duplicating huge correlation matrices,
    raw verbose descriptive tables, or repeated captions across multiple top-level keys
    (pointers to summary_stats.json / caption.md preserve 100% traceability).
  - Strict RFC 8259 JSON serialization (allow_nan=False via dumps_strict_json).
  - True recursive JSON Schema validation & projection supporting nested properties,
    required, additionalProperties: false, enum, scalar types, array items/minItems/maxItems.
  - Honest delivery_ready gate: never fabricates dummy wrapper dicts for unresolved strict
    schema keys; explicitly reports unresolved_fields, schema_errors, and pending_expected_files.
"""

from __future__ import annotations

import argparse
import copy
import datetime as _dt
import json
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from data_io import dumps_strict_json  # noqa: E402


def _read_json_optional(path: Optional[str]) -> Optional[Dict[str, Any]]:
    if not path:
        return None
    p = Path(path)
    if not p.exists():
        return None
    return json.loads(p.read_text(encoding="utf-8"))


def _resolve_success_status(contract: Dict[str, Any]) -> str:
    """Honor explicit status enum in output_contract if provided; default to 'ok'."""
    raw = contract.get("raw_contract")
    enum_vals: List[str] = []
    if isinstance(raw, dict):
        if isinstance(raw.get("status_enum"), list):
            enum_vals = [str(x) for x in raw["status_enum"]]
        elif isinstance(raw.get("properties"), dict) and isinstance(raw["properties"].get("status"), dict):
            ev = raw["properties"]["status"].get("enum")
            if isinstance(ev, list):
                enum_vals = [str(x) for x in ev]
    if enum_vals:
        for cand in ("ok", "completed", "success"):
            if cand in enum_vals:
                return cand
        return enum_vals[0]
    return "ok"


def _is_type_match(val: Any, expected_type: Any) -> bool:
    if isinstance(expected_type, list):
        return any(_is_type_match(val, t) for t in expected_type)
    if expected_type == "null":
        return val is None
    if expected_type == "boolean":
        return isinstance(val, bool)
    if expected_type == "integer":
        return isinstance(val, int) and not isinstance(val, bool)
    if expected_type == "number":
        return isinstance(val, (int, float)) and not isinstance(val, bool)
    if expected_type == "string":
        return isinstance(val, str)
    if expected_type == "array":
        return isinstance(val, list)
    if expected_type == "object":
        return isinstance(val, dict)
    return True


def validate_json_schema(instance: Any, schema: Any, path: str = "$") -> List[str]:
    """Pure-Python recursive JSON Schema validator for object/array/scalar contracts."""
    errors: List[str] = []
    if not isinstance(schema, dict):
        return errors

    # Only treat dict as a JSON Schema node if it carries standard schema keywords
    has_schema_kw = any(
        k in schema for k in ("type", "properties", "required", "additionalProperties", "enum", "items", "minItems", "maxItems")
    )
    if not has_schema_kw:
        return errors

    if "type" in schema and not _is_type_match(instance, schema["type"]):
        errors.append(f"{path}: expected type {schema['type']!r}, got {type(instance).__name__}")
        return errors

    if "enum" in schema and isinstance(schema["enum"], list):
        if instance not in schema["enum"]:
            errors.append(f"{path}: value {instance!r} not in enum {schema['enum']!r}")

    if isinstance(instance, dict):
        props = schema.get("properties") if isinstance(schema.get("properties"), dict) else {}
        req = schema.get("required") if isinstance(schema.get("required"), list) else []
        for rk in req:
            if rk not in instance or instance[rk] is None:
                prop_schema = props.get(rk) if isinstance(props.get(rk), dict) else {}
                allows_null = (
                    prop_schema.get("type") == "null"
                    or (isinstance(prop_schema.get("type"), list) and "null" in prop_schema["type"])
                )
                if rk not in instance or not allows_null:
                    errors.append(f"{path}.{rk}: missing required field")
        if schema.get("additionalProperties") is False and props:
            allowed = set(props.keys())
            extra = sorted(k for k in instance.keys() if k not in allowed)
            if extra:
                errors.append(f"{path}: additionalProperties=false violated by keys {extra}")
        for k, sub_schema in props.items():
            if k in instance:
                errors.extend(validate_json_schema(instance[k], sub_schema, f"{path}.{k}"))

    elif isinstance(instance, list):
        if "minItems" in schema and isinstance(schema["minItems"], int):
            if len(instance) < schema["minItems"]:
                errors.append(f"{path}: array length {len(instance)} < minItems {schema['minItems']}")
        if "maxItems" in schema and isinstance(schema["maxItems"], int):
            if len(instance) > schema["maxItems"]:
                errors.append(f"{path}: array length {len(instance)} > maxItems {schema['maxItems']}")
        item_schema = schema.get("items")
        if isinstance(item_schema, dict):
            for idx, item in enumerate(instance):
                errors.extend(validate_json_schema(item, item_schema, f"{path}[{idx}]"))

    return errors


def _prune_additional_properties(instance: Any, schema: Any) -> Tuple[Any, List[str]]:
    """Recursively prune undeclared keys whenever an object schema specifies additionalProperties: false."""
    pruned: List[str] = []
    if not isinstance(schema, dict) or not isinstance(instance, dict):
        return instance, pruned
    props = schema.get("properties") if isinstance(schema.get("properties"), dict) else {}
    out = dict(instance)
    if (schema.get("additionalProperties") is False or schema.get("additional_properties") is False) and props:
        allowed = set(props.keys())
        for k in list(out.keys()):
            if k not in allowed:
                out.pop(k, None)
                pruned.append(k)
    for k, sub_schema in props.items():
        if k in out and isinstance(out[k], dict) and isinstance(sub_schema, dict):
            sub_val, sub_pruned = _prune_additional_properties(out[k], sub_schema)
            out[k] = sub_val
            pruned.extend(f"{k}.{sp}" for sp in sub_pruned)
    return out, pruned


def _collect_blocking_exceptions(
    analysis_bundle: Optional[Dict[str, Any]],
    verifications: List[Dict[str, Any]],
) -> List[Dict[str, Any]]:
    """Return ONLY real blocking exceptions/errors; returns [] cleanly when all checks pass."""
    excs: List[Dict[str, Any]] = []
    if analysis_bundle and analysis_bundle.get("status") == "query_failed":
        excs.append(
            {
                "category": "sql_query_failed",
                "detail": analysis_bundle.get("error") or "Read-only SQLite query failed.",
            }
        )
    if analysis_bundle:
        for s in analysis_bundle.get("sql_log", []):
            if s.get("status") not in (None, "ok"):
                excs.append({"category": "sql_error", "sql": s.get("sql"), "detail": s.get("error") or s.get("status")})
    for v in verifications:
        fid = v.get("figure_id")
        for c in v.get("checks", []):
            if c.get("status") == "fail" and c.get("blocking", True):
                excs.append(
                    {
                        "category": "verification_blocking_failure",
                        "figure_id": fid,
                        "check": c.get("check"),
                        "detail": c.get("detail"),
                        "fix_hint": c.get("fix_hint"),
                    }
                )
    return excs


def _classify_exception_taxonomy(
    uncertainty: List[Dict[str, Any]],
    blocking_exceptions: List[Dict[str, Any]],
    case_profile: Optional[Dict[str, Any]],
    manifests: List[Dict[str, Any]],
) -> Dict[str, List[Dict[str, Any]]]:
    """Explicitly separate missing_materials, cannot_determine, and execution_failures."""
    missing_materials: List[Dict[str, Any]] = []
    cannot_determine: List[Dict[str, Any]] = []
    execution_failures: List[Dict[str, Any]] = list(blocking_exceptions)

    unitless_source_cols: List[str] = []
    if case_profile:
        for td in case_profile.get("tabular_datasets", []):
            for cm in (td.get("profile") or {}).get("columns", []):
                if cm.get("inferred_type") == "continuous" and not cm.get("detected_unit"):
                    if cm["name"] not in unitless_source_cols:
                        unitless_source_cols.append(cm["name"])
    if unitless_source_cols:
        cannot_determine.append(
            {
                "category": "unit_absent_in_source",
                "columns": unitless_source_cols,
                "detail": f"Numeric column(s) {unitless_source_cols} have no explicit measurement unit in source headers; treated as dimensionless/unverified without fabricating units.",
            }
        )
    else:
        for m in manifests:
            fid = m.get("figure_id")
            for p in m.get("panels") or []:
                pid = p.get("panel_id")
                if p.get("x_unit") is None and p.get("chart_type") in ("scatter_regression", "distribution", "time_series"):
                    cannot_determine.append(
                        {
                            "category": "unit_absent_in_source",
                            "figure_id": fid,
                            "panel_id": pid,
                            "detail": f"Panel {pid} x-axis '{p.get('x_label_rendered')}' has no explicit unit in source headers; treated as dimensionless/unverified.",
                        }
                    )
                if p.get("y_unit") is None and p.get("chart_type") in ("group_comparison", "scatter_regression", "time_series"):
                    cannot_determine.append(
                        {
                            "category": "unit_absent_in_source",
                            "figure_id": fid,
                            "panel_id": pid,
                            "detail": f"Panel {pid} y-axis '{p.get('y_label_rendered')}' has no explicit unit in source headers; treated as dimensionless/unverified.",
                        }
                    )

    if case_profile:
        if not case_profile.get("tabular_datasets") and not case_profile.get("sqlite_databases"):
            missing_materials.append(
                {
                    "category": "no_data_sources_found",
                    "detail": "No tabular or SQLite data files were found under input_dir.",
                }
            )

    for item in uncertainty:
        cat = str(item.get("category") or item.get("type") or "").lower()
        detail = str(item.get("detail") or item.get("message") or item).lower()
        if any(tok in cat for tok in ("query_failure", "sql_error", "failed")) or "failed to inspect" in detail or "failed to profile" in detail:
            if item not in execution_failures:
                execution_failures.append(item)
        elif any(tok in cat for tok in ("missing", "contract_gap")) or any(
            tok in detail for tok in ("not installed", "no cjk font", "skipped due to stdlib", "missing column", "missing file", "absent")
        ):
            missing_materials.append(item)
        else:
            cannot_determine.append(item)

    return {
        "missing_materials": missing_materials,
        "cannot_determine": cannot_determine,
        "execution_failures": execution_failures,
    }


def _build_compliance_checks(
    verifications: List[Dict[str, Any]],
    any_blocking_fail: bool,
    contract_fields: List[str],
) -> Dict[str, Any]:
    """Structured concise compliance/quality check summary."""
    per_figure: List[Dict[str, Any]] = []
    total_checks = 0
    total_passed = 0
    total_warnings = 0
    total_hard_failed = 0
    max_rel_err = 0.0
    for v in verifications:
        summ = v.get("summary") or {}
        total_checks += int(summ.get("total_checks", 0))
        total_passed += int(summ.get("passed", 0))
        total_warnings += int(summ.get("warnings", 0))
        total_hard_failed += int(summ.get("hard_failed", 0))
        try:
            max_rel_err = max(max_rel_err, float(summ.get("max_numerical_relative_error") or 0.0))
        except (TypeError, ValueError):
            pass
        per_figure.append(
            {
                "figure_id": v.get("figure_id"),
                "overall_status": v.get("overall_status"),
                "summary": summ,
                "checks": [
                    {
                        "check": c.get("check"),
                        "status": c.get("status"),
                        "blocking": bool(c.get("blocking", False)),
                        "detail": c.get("detail"),
                    }
                    for c in (v.get("checks") or [])
                ],
            }
        )
    return {
        "all_blocking_checks_passed": (not any_blocking_fail) and len(verifications) > 0,
        "total_checks": total_checks,
        "passed": total_passed,
        "soft_warnings": total_warnings,
        "hard_failures": total_hard_failed,
        "max_numerical_relative_error": max_rel_err,
        "contract_fields_checked": contract_fields,
        "figure_reports": per_figure,
    }


def _compact_analysis_metrics(analysis_bundle: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """Build a crisp, non-bloated numeric summary (full matrices live in summary_stats.json)."""
    if not analysis_bundle:
        return {}
    desc_compact: Dict[str, Any] = {}
    for col, d in (analysis_bundle.get("descriptives") or {}).items():
        if not isinstance(d, dict):
            continue
        item = {k: d.get(k) for k in ("n", "mean", "sd", "median", "iqr", "min", "max") if k in d}
        if d.get("inferential_blocked"):
            item["inferential_blocked"] = True
        desc_compact[col] = item

    gc_compact: Dict[str, Any] = {}
    gc_items = list((analysis_bundle.get("group_comparisons") or {}).items())
    # Keep top 8 most informative columns in result.json (full table is in summary_stats.json)
    gc_items.sort(
        key=lambda kv: (
            float((kv[1].get("omnibus") or {}).get("p_value"))
            if isinstance(kv[1], dict) and (kv[1].get("omnibus") or {}).get("p_value") is not None
            else 1.0
        )
    )
    for col, gc in gc_items[:8]:
        if not isinstance(gc, dict):
            continue
        omni = gc.get("omnibus") or {}
        omni_slim = {
            k: omni.get(k)
            for k in ("primary_test", "statistic", "df1", "df2", "p_value", "stars", "effect_size_name", "effect_size")
            if k in omni and omni.get(k) is not None
        }
        per_g = {
            g: {k: gd.get(k) for k in ("n", "mean", "median", "iqr") if k in gd}
            for g, gd in (gc.get("descriptives") or {}).items()
        }
        gc_compact[col] = {
            "n_groups": gc.get("n_groups"),
            "omnibus": omni_slim,
            "small_sample_warning": (gc.get("assumptions") or {}).get("small_sample_warning"),
            "groups": per_g,
            "pairwise_significant": [
                {
                    "pair": f"{pw.get('group_a')} vs {pw.get('group_b')}",
                    "p_holm": pw.get("p_adjusted_holm"),
                    "stars": pw.get("stars"),
                }
                for pw in (gc.get("pairwise") or [])
                if pw.get("stars") not in ("ns", "n/a", None)
            ][:4],
        }

    pca = analysis_bundle.get("pca_summary")
    pca_compact = None
    if isinstance(pca, dict) and pca.get("explained_variance_ratio"):
        pca_compact = {
            "n_samples": pca.get("n_samples"),
            "n_features": len(pca.get("features") or []),
            "explained_variance_ratio": pca.get("explained_variance_ratio"),
        }

    return {
        "descriptives": desc_compact,
        "group_comparisons": gc_compact,
        "bivariate_regression": analysis_bundle.get("bivariate_regression"),
        "pca_summary": pca_compact,
        "trend_tests": analysis_bundle.get("trend_tests") or {},
        "sensitivity": analysis_bundle.get("sensitivity") or {},
        "high_missing_columns": analysis_bundle.get("high_missing_columns") or [],
        "censored_summary": analysis_bundle.get("censored_summary") or {},
    }


def _summarize_key_findings(
    analysis_bundle: Optional[Dict[str, Any]],
    manifests: List[Dict[str, Any]],
) -> List[str]:
    findings: List[str] = []
    if analysis_bundle:
        cl = analysis_bundle.get("cleaning") or {}
        findings.append(f"Analyzed N_clean={cl.get('n_clean')} of N_raw={cl.get('n_raw')} observations with full provenance.")
        for uc in cl.get("unit_conversions") or []:
            if uc.get("cells_converted", 0) > 0:
                findings.append(
                    f"Unified {uc['cells_converted']} mixed-unit cell(s) in '{uc.get('value_column')}' to {uc.get('target_unit')}."
                )
        biv = analysis_bundle.get("bivariate_regression")
        if biv and "pearson_r" in biv:
            findings.append(
                f"Primary relationship {biv.get('x')} vs {biv.get('y')}: Pearson r={biv['pearson_r']:.3f}, Spearman rho={biv['spearman_rho']:.3f}, R^2={biv['ols']['r_squared']:.3f} (n={biv['n']})."
            )
        for col, gc in list((analysis_bundle.get("group_comparisons") or {}).items())[:3]:
            omni = gc.get("omnibus") or {}
            if omni.get("p_value") is not None:
                eff_n = omni.get("effect_size_name")
                eff_v = omni.get("effect_size")
                eff_s = f", {eff_n}={eff_v:.3f}" if (eff_n and eff_v is not None) else ""
                findings.append(
                    f"Group comparison for {col} ({gc.get('n_groups')} groups): {omni.get('primary_test')} p={omni['p_value']:.4g}{eff_s}."
                )
        pca = analysis_bundle.get("pca_summary")
        if pca and pca.get("explained_variance_ratio"):
            evr = pca["explained_variance_ratio"]
            pc1 = 100.0 * evr[0]
            pc2 = 100.0 * evr[1] if len(evr) > 1 else 0.0
            findings.append(f"Standardized PCA ({len(pca.get('features', []))} features): PC1={pc1:.1f}%, PC2={pc2:.1f}% (cumulative {pc1 + pc2:.1f}%).")
    for m in manifests:
        for p in m.get("panels") or []:
            ps = p.get("plotted_stats") or {}
            if ps.get("simpson_paradox_detected"):
                findings.append(
                    f"Panel {p.get('panel_id')} ({p.get('x')} vs {p.get('y')} by {p.get('hue')}): "
                    f"grouping confounding / Simpson's paradox detected ({ps.get('simpson_paradox_type')}, "
                    f"pooled r={ps.get('pearson_r'):.3f} vs mean within-group r={ps.get('mean_within_group_r'):.3f}); "
                    f"plotted stratified per-group OLS fits."
                )
        findings.append(
            f"Delivered figure '{m.get('figure_id')}' ({len(m.get('panels', []))} panel(s), backend={m.get('render_backend')}, {m.get('export_spec', {}).get('dpi')} DPI)."
        )
    return findings


def _deep_merge_override(base: Any, override: Any) -> Any:
    if isinstance(base, dict) and isinstance(override, dict):
        merged = dict(base)
        for k, v in override.items():
            merged[k] = _deep_merge_override(merged.get(k), v)
        return merged
    return copy.deepcopy(override)


def _auto_populate_strict_schema_node(
    schema: Dict[str, Any],
    existing: Any,
    *,
    path: str,
    known_scalar_map: Dict[str, Any],
    known_object_map: Dict[str, Any],
    unresolved: List[Dict[str, Any]],
) -> Any:
    """Recursively populate ONLY unambiguous schema-valid fields; report genuinely unresolved required fields."""
    stype = schema.get("type")
    if stype == "object" or isinstance(schema.get("properties"), dict):
        props = schema.get("properties") if isinstance(schema.get("properties"), dict) else {}
        req = set(schema.get("required") or [])
        cur = dict(existing) if isinstance(existing, dict) else {}
        for k, sub_schema in props.items():
            if not isinstance(sub_schema, dict):
                continue
            sub_path = f"{path}.{k}"
            if k in cur and cur[k] is not None and not validate_json_schema(cur[k], sub_schema, sub_path):
                continue
            if sub_schema.get("type") == "object" or isinstance(sub_schema.get("properties"), dict):
                seed_obj = cur.get(k) if isinstance(cur.get(k), dict) else known_object_map.get(k)
                cur[k] = _auto_populate_strict_schema_node(
                    sub_schema,
                    seed_obj,
                    path=sub_path,
                    known_scalar_map=known_scalar_map,
                    known_object_map=known_object_map,
                    unresolved=unresolved,
                )
            elif k in known_scalar_map and known_scalar_map[k] is not None:
                cand = known_scalar_map[k]
                if not validate_json_schema(cand, sub_schema, sub_path):
                    cur[k] = cand
                elif k in req:
                    unresolved.append(
                        {
                            "path": sub_path,
                            "expected_type": sub_schema.get("type"),
                            "enum": sub_schema.get("enum"),
                            "reason": "Known candidate did not satisfy exact schema constraint; supply via --extra-fields-json.",
                        }
                    )
            elif k in req and (k not in cur or cur[k] is None):
                unresolved.append(
                    {
                        "path": sub_path,
                        "expected_type": sub_schema.get("type"),
                        "enum": sub_schema.get("enum"),
                        "minItems": sub_schema.get("minItems"),
                        "reason": "Required domain-specific contract field; supply exact computed value via --extra-fields-json.",
                    }
                )
        if schema.get("additionalProperties") is False and props:
            cur = {k: v for k, v in cur.items() if k in props}
        return cur
    return existing


def _extract_contract_strictness(contract: Dict[str, Any]) -> Tuple[bool, List[str]]:
    raw = contract.get("raw_contract")
    strict = contract.get("additional_properties") is False
    if isinstance(raw, dict):
        if raw.get("additionalProperties") is False or raw.get("additional_properties") is False or raw.get("strict") is True:
            strict = True
    allowed: List[str] = list(contract.get("allowed_result_json_fields") or [])
    for k in contract.get("required_result_json_fields") or []:
        if k not in allowed:
            allowed.append(k)
    if isinstance(raw, dict) and isinstance(raw.get("properties"), dict):
        for k in raw["properties"].keys():
            ks = str(k)
            if ks not in allowed:
                allowed.append(ks)
    return strict, allowed


def build_result(
    *,
    case_profile: Optional[Dict[str, Any]] = None,
    viz_plan: Optional[Dict[str, Any]] = None,
    analysis_bundle: Optional[Dict[str, Any]] = None,
    manifests: Optional[List[Dict[str, Any]]] = None,
    verifications: Optional[List[Dict[str, Any]]] = None,
    mode: str = "final",
    extra_fields: Optional[Dict[str, Any]] = None,
    notes: Optional[List[str]] = None,
    out_dir: Optional[Path] = None,
    extra_deliverables_written: Optional[List[str]] = None,
) -> Dict[str, Any]:
    manifests = manifests or []
    verifications = verifications or []
    extra_fields = extra_fields or {}
    notes = notes or []
    extra_deliverables_written = list(extra_deliverables_written or [])

    case_id = (case_profile or {}).get("case_id") or extra_fields.get("case_id") or "unknown_case"
    contract = (case_profile or {}).get("output_contract") or {}
    raw_contract = contract.get("raw_contract")
    required_fields: List[str] = list(contract.get("required_result_json_fields") or ["case_id"])
    expected_files: List[str] = list(contract.get("expected_files") or [])

    # Gather sources provenance (compact)
    sources: List[Dict[str, Any]] = []
    if case_profile:
        for td in case_profile.get("tabular_datasets", []):
            sources.append(
                {
                    "path": td["path"],
                    "relative_path": td["relative_path"],
                    "sha256": td["sha256"],
                    "format": td["format"],
                    "encoding": td.get("encoding"),
                    "n_rows_raw": td["profile"]["n_rows"],
                    "n_cols": td["profile"]["n_cols"],
                }
            )
        for db in case_profile.get("sqlite_databases", []):
            sources.append(
                {
                    "path": db["path"],
                    "relative_path": db["relative_path"],
                    "sha256": db["sha256"],
                    "format": "sqlite",
                    "tables": [{"name": t["table"], "row_count": t["row_count"]} for t in db["tables"]],
                    "broken_views": [bv.get("name") for bv in (db.get("broken_views") or [])],
                    "typeof_anomalies_count": len(db.get("typeof_anomalies") or []),
                }
            )
    elif analysis_bundle and analysis_bundle.get("source"):
        sources.append(analysis_bundle["source"])

    # Gather figures summary (avoid duplicating caption text across multiple top-level keys)
    figures_out: List[Dict[str, Any]] = []
    ver_by_fig = {v.get("figure_id"): v for v in verifications}
    for m in manifests:
        fid = m.get("figure_id")
        exp = m.get("exported_files") or {}
        cap_txt = ""
        if exp.get("caption") and Path(exp["caption"]).exists():
            cap_txt = Path(exp["caption"]).read_text(encoding="utf-8")
        vrep = ver_by_fig.get(fid)
        figures_out.append(
            {
                "figure_id": fid,
                "title": m.get("title"),
                "render_backend": m.get("render_backend"),
                "export_spec": {
                    k: (m.get("export_spec") or {}).get(k)
                    for k in ("journal_preset", "width_mm", "height_mm", "dpi")
                },
                "files": exp,
                "caption": cap_txt,
                "panels": [
                    {
                        "panel_id": p.get("panel_id"),
                        "chart_type": p.get("chart_type"),
                        "x_label": p.get("x_label_rendered"),
                        "y_label": p.get("y_label_rendered"),
                        "error_bar_definition": p.get("error_bar_definition"),
                        "zero_baseline_enforced": p.get("zero_baseline_enforced"),
                    }
                    for p in m.get("panels", [])
                ],
                "verification_status": vrep.get("overall_status") if vrep else "not_run",
                "verification_summary": vrep.get("summary") if vrep else None,
            }
        )

    # Collect honest uncertainty & anomaly list (deduplicated)
    uncertainty: List[Dict[str, Any]] = []
    seen_unc: set[str] = set()

    def _add_unc(item: Dict[str, Any]) -> None:
        sig = json.dumps(item, ensure_ascii=False, sort_keys=True, default=str)
        if sig not in seen_unc:
            seen_unc.add(sig)
            uncertainty.append(item)

    if case_profile:
        for w in case_profile.get("inspection_warnings", []):
            _add_unc({"category": "environment_or_inspection", "detail": w})
        for td in case_profile.get("tabular_datasets", []):
            for a in td["profile"].get("anomalies", []):
                _add_unc({"source": td["relative_path"], **{k: v for k, v in a.items() if k != "sample_row_indices"}})
        for db in case_profile.get("sqlite_databases", []):
            for t in db.get("tables", []):
                for a in t["profile"].get("anomalies", []):
                    _add_unc({"source": f"{db['relative_path']}::{t['table']}", **{k: v for k, v in a.items() if k != "sample_row_indices"}})
    if analysis_bundle:
        if analysis_bundle.get("status") == "query_failed":
            _add_unc(
                {
                    "category": "query_failure_or_empty",
                    "detail": analysis_bundle.get("error") or "SQLite query failed cleanly without fabricating rows.",
                }
            )
        for s in analysis_bundle.get("sql_log", []):
            if s.get("status") not in (None, "ok"):
                _add_unc({"category": "query_failure_or_empty", **s})
    if viz_plan:
        for ga in viz_plan.get("encoding_guardrails_applied", []):
            _add_unc({"category": "encoding_guardrail", **ga})
    for m in manifests:
        for w in m.get("warnings", []):
            _add_unc({"category": "render_warning", "figure_id": m.get("figure_id"), "detail": w})
    for v in verifications:
        for d in v.get("defects", []):
            _add_unc({"category": "verification_finding", "figure_id": v.get("figure_id"), **d})
    for n in notes:
        _add_unc({"category": "analyst_note", "detail": n})

    def _has_blocking_fail(v: Dict[str, Any]) -> bool:
        summ = v.get("summary") or {}
        if "hard_failed" in summ:
            return int(summ["hard_failed"]) > 0
        return any(c.get("status") == "fail" and c.get("blocking", True) for c in (v.get("checks") or []))

    any_blocking_fail = any(_has_blocking_fail(v) for v in verifications)
    query_failed = bool(analysis_bundle and analysis_bundle.get("status") == "query_failed")
    success_token = _resolve_success_status(contract)
    if mode == "partial":
        status = "partial"
    elif query_failed and not figures_out:
        status = "failed"
    elif any_blocking_fail or query_failed or not figures_out:
        status = "partial"
    else:
        status = success_token

    change_log: List[Dict[str, Any]] = []
    if analysis_bundle:
        change_log.extend(analysis_bundle.get("cleaning", {}).get("change_log", []))
    for m in manifests:
        for cl in m.get("data_source", {}).get("change_log", []):
            if cl not in change_log:
                change_log.append(cl)

    key_findings = _summarize_key_findings(analysis_bundle, manifests)
    blocking_exceptions = _collect_blocking_exceptions(analysis_bundle, verifications)
    taxonomy = _classify_exception_taxonomy(uncertainty, blocking_exceptions, case_profile, manifests)
    compliance_checks = _build_compliance_checks(verifications, any_blocking_fail, required_fields)
    compact_metrics = _compact_analysis_metrics(analysis_bundle)

    all_repro_scripts = [
        m["exported_files"].get("repro_script")
        for m in manifests
        if m.get("exported_files") and m["exported_files"].get("repro_script")
    ]
    all_svgs = [
        m["exported_files"].get("svg")
        for m in manifests
        if m.get("exported_files") and m["exported_files"].get("svg")
    ]
    all_pngs = [
        m["exported_files"].get("png")
        for m in manifests
        if m.get("exported_files") and m["exported_files"].get("png")
    ]
    all_pdfs = [
        m["exported_files"].get("pdf")
        for m in manifests
        if m.get("exported_files") and m["exported_files"].get("pdf")
    ]
    primary_files = (manifests[0].get("exported_files") or {}) if manifests else {}
    primary_dpi = (manifests[0].get("export_spec") or {}).get("dpi") if manifests else None
    cleaned_csv_path = (analysis_bundle or {}).get("cleaning", {}).get("cleaned_csv_path")
    summary_stats_file = str(out_dir / "summary_stats.json") if (out_dir and (out_dir / "summary_stats.json").exists()) else None

    chart_sel_compact = (
        {
            "inferred_goal": viz_plan.get("inferred_goal"),
            "journal_preset": (viz_plan.get("journal_spec") or {}).get("preset"),
            "palette_key": (viz_plan.get("palette_plan") or {}).get("palette_key"),
            "rejected_antipatterns": [
                {"chart_type": r.get("chart_type"), "reason": r.get("reason")}
                for r in (viz_plan.get("rejected_antipatterns") or [])
            ],
            "encoding_guardrails_applied": viz_plan.get("encoding_guardrails_applied") or [],
        }
        if viz_plan
        else None
    )

    editable_source_obj = {
        "primary_repro_script": all_repro_scripts[0] if all_repro_scripts else None,
        "primary_editable_svg": all_svgs[0] if all_svgs else None,
        "cleaned_data_csv": cleaned_csv_path,
        "repro_scripts": all_repro_scripts,
        "editable_svgs": all_svgs,
    }
    export_artifact_obj = {
        "primary_png": all_pngs[0] if all_pngs else None,
        "primary_pdf": all_pdfs[0] if all_pdfs else None,
        "primary_svg": all_svgs[0] if all_svgs else None,
        "primary_manifest": primary_files.get("manifest"),
        "primary_caption": primary_files.get("caption"),
        "dpi": primary_dpi,
        "render_backend": manifests[0].get("render_backend") if manifests else None,
        "all_files": [p for m in manifests for p in (m.get("exported_files") or {}).values() if p],
    }
    content_map_obj = {
        "case_id": case_id,
        "sources": [s.get("relative_path") or s.get("path") for s in sources],
        "key_findings": key_findings,
        "summary_stats_file": summary_stats_file,
        "figures": [
            {
                "figure_id": f["figure_id"],
                "title": f["title"],
                "panels": f["panels"],
                "caption_file": (f.get("files") or {}).get("caption"),
                "files": f["files"],
                "verification_status": f["verification_status"],
            }
            for f in figures_out
        ],
    }
    primary_result_obj = {
        "case_id": case_id,
        "status": status,
        "key_findings": key_findings,
        "cleaning": (analysis_bundle or {}).get("cleaning"),
        "summary_stats_file": summary_stats_file,
        **compact_metrics,
        "figures": [{"figure_id": f["figure_id"], "files": f["files"], "panels": f["panels"]} for f in figures_out],
    }

    result: Dict[str, Any] = {
        "case_id": case_id,
        "status": status,
        "generated_at_utc": _dt.datetime.now(_dt.timezone.utc).isoformat(),
        "sources": sources,
        "analysis_results": {
            "cleaning": (analysis_bundle or {}).get("cleaning"),
            "sql_queries": (analysis_bundle or {}).get("sql_log", []),
            "summary_stats_file": summary_stats_file,
            **compact_metrics,
            "chart_selection": chart_sel_compact,
            "figures": figures_out,
        },
        "reproducibility": {
            "skill": "sci-data-viz",
            "version": "2.0.0",
            "deterministic_seed": 42,
            "repro_scripts": all_repro_scripts,
            "manifests": [m["exported_files"].get("manifest") for m in manifests if m.get("exported_files")],
        },
        "verification": {
            "reports": [
                {
                    "figure_id": v.get("figure_id"),
                    "overall_status": v.get("overall_status"),
                    "summary": v.get("summary"),
                    "defects": v.get("defects"),
                }
                for v in verifications
            ],
            "all_passed_without_fail": (not any_blocking_fail) and len(verifications) > 0,
            "hard_failures": sum(int((v.get("summary") or {}).get("hard_failed", 0)) for v in verifications),
        },
        "uncertainty": uncertainty,
        "change_log": change_log,
        "missing_materials": taxonomy["missing_materials"],
        "cannot_determine": taxonomy["cannot_determine"],
        "execution_failures": taxonomy["execution_failures"],
    }

    # Standard vocabulary aliases (never bloated, strictly grounded)
    contract_aliases = {
        "compliance_checks": lambda: compliance_checks,
        "quality_checks": lambda: compliance_checks,
        "validation_checks": lambda: compliance_checks,
        "exceptions": lambda: list(blocking_exceptions),
        "errors": lambda: list(blocking_exceptions),
        "missing_materials": lambda: list(taxonomy["missing_materials"]),
        "cannot_determine": lambda: list(taxonomy["cannot_determine"]),
        "execution_failures": lambda: list(taxonomy["execution_failures"]),
        "exception_taxonomy": lambda: taxonomy,
        "export_artifact": lambda: export_artifact_obj,
        "figure_artifacts": lambda: export_artifact_obj,
        "editable_source": lambda: editable_source_obj,
        "content_map": lambda: content_map_obj,
        "primary_result": lambda: primary_result_obj,
        "main_result": lambda: primary_result_obj,
        "results": lambda: primary_result_obj,
        "change_records": lambda: list(change_log),
        "changes": lambda: list(change_log),
        "cleaning_log": lambda: list(change_log),
        "plan": lambda: chart_sel_compact or {"inferred_goal": None},
        "viz_plan": lambda: chart_sel_compact or {"inferred_goal": None},
        "claim_source_map": lambda: {"sources": sources, "figures": content_map_obj["figures"]},
        "omissions": lambda: [
            u for u in uncertainty if any(tok in str(u).lower() for tok in ("omit", "exclud", "missing", "skip", "drop"))
        ],
        "figures": lambda: figures_out,
        "charts": lambda: figures_out,
        "artifacts": lambda: export_artifact_obj["all_files"],
        "files": lambda: export_artifact_obj["all_files"],
        "summary": lambda: (
            f"Completed verifiable scientific visualization for {case_id}: "
            f"{len(figures_out)} figure(s) rendered and verified (status={status}). " + " ".join(key_findings[:3])
        ),
        "key_findings": lambda: key_findings,
        "findings": lambda: key_findings,
        "captions": lambda: {f["figure_id"]: f["caption"] for f in figures_out},
        "statistics": lambda: compact_metrics.get("descriptives"),
        "cleaning_rules": lambda: (analysis_bundle or {}).get("cleaning", {}).get("rules_applied", {}),
        "cleaning_summary": lambda: (analysis_bundle or {}).get("cleaning"),
        "data_quality": lambda: {
            "anomalies": uncertainty,
            "cleaning": (analysis_bundle or {}).get("cleaning"),
            "sensitivity": compact_metrics.get("sensitivity"),
        },
        "anomalies": lambda: uncertainty,
        "warnings": lambda: uncertainty,
        "limitations": lambda: uncertainty,
        "evidence": lambda: result["reproducibility"],
        "code": lambda: all_repro_scripts,
        "scripts": lambda: all_repro_scripts,
        "sql_queries": lambda: result["analysis_results"]["sql_queries"],
        "chart_selection": lambda: chart_sel_compact,
        "rejected_charts": lambda: (chart_sel_compact or {}).get("rejected_antipatterns", []),
        "provenance": lambda: {"sources": sources, "reproducibility": result["reproducibility"]},
        "tables": lambda: {"cleaned_csv": cleaned_csv_path, "summary_stats_file": summary_stats_file},
    }

    # Merge explicit extra_fields supplied by Agent (protect machine-computed case_id unless missing)
    for k, v in extra_fields.items():
        if k == "case_id" and case_id != "unknown_case":
            continue
        result[k] = _deep_merge_override(result.get(k), v)

    # Known scalar/object values for recursive strict-schema auto-projection (unambiguous machine facts ONLY)
    cl_clean = (analysis_bundle or {}).get("cleaning") or {}
    known_scalar_map: Dict[str, Any] = {
        "case_id": case_id,
        "status": status,
        "primary_png": all_pngs[0] if all_pngs else None,
        "primary_pdf": all_pdfs[0] if all_pdfs else None,
        "primary_svg": all_svgs[0] if all_svgs else None,
        "caption_path": primary_files.get("caption"),
        "primary_caption": primary_files.get("caption"),
        "repro_script": all_repro_scripts[0] if all_repro_scripts else None,
        "dpi": primary_dpi,
        "n_raw": cl_clean.get("n_raw"),
        "n_clean": cl_clean.get("n_clean"),
        "exceptions": list(blocking_exceptions),
        "uncertainty": list(uncertainty),
        "extra_deliverables": extra_deliverables_written if extra_deliverables_written else None,
    }
    known_object_map: Dict[str, Any] = {
        "export_artifact": export_artifact_obj,
        "editable_source": editable_source_obj,
        "content_map": content_map_obj,
        "compliance_checks": compliance_checks,
        "primary_result": primary_result_obj,
        "figure_delivery": {
            "primary_png": all_pngs[0] if all_pngs else None,
            "primary_pdf": all_pdfs[0] if all_pdfs else None,
            "primary_svg": all_svgs[0] if all_svgs else None,
            "caption_path": primary_files.get("caption"),
            "dpi": primary_dpi,
        },
    }

    auto_populated: List[str] = []
    unresolved_fields: List[Dict[str, Any]] = []
    is_json_schema_contract = isinstance(raw_contract, dict) and isinstance(raw_contract.get("properties"), dict)

    if is_json_schema_contract:
        # True schema-aware recursive auto-mapping + pruning (zero fabricated wrapper dicts!)
        props = raw_contract["properties"]
        for req_k in required_fields:
            if req_k in result and result[req_k] is not None:
                continue
            if req_k in contract_aliases and req_k not in props:
                result[req_k] = contract_aliases[req_k]()
                auto_populated.append(req_k)
            elif req_k in contract_aliases:
                cand = contract_aliases[req_k]()
                if not validate_json_schema(cand, props[req_k], f"$.{req_k}"):
                    result[req_k] = cand
                    auto_populated.append(req_k)
        result = _auto_populate_strict_schema_node(
            raw_contract,
            result,
            path="$",
            known_scalar_map=known_scalar_map,
            known_object_map=known_object_map,
            unresolved=unresolved_fields,
        )
    else:
        for req_key in required_fields:
            if req_key in result and result[req_key] is not None:
                continue
            if req_key in contract_aliases:
                val = contract_aliases[req_key]()
                result[req_key] = val if val is not None else {}
                auto_populated.append(req_key)
            else:
                unresolved_fields.append(
                    {
                        "path": f"$.{req_key}",
                        "expected_type": None,
                        "reason": "Custom required output_contract field not in standard vocabulary; supply via --extra-fields-json.",
                    }
                )

    strict_prune, allowed_keys = _extract_contract_strictness(contract)
    pruned_keys: List[str] = []
    if is_json_schema_contract:
        result, pruned_keys = _prune_additional_properties(result, raw_contract)
    elif strict_prune and allowed_keys:
        keep_set = set(allowed_keys)
        for k in list(result.keys()):
            if k not in keep_set:
                pruned_keys.append(k)
                result.pop(k, None)

    schema_errors: List[str] = validate_json_schema(result, raw_contract, "$") if is_json_schema_contract else []

    # Check expected deliverable files in out_dir (ignoring result.json itself since we are about to write it)
    pending_expected_files: List[str] = []
    if out_dir is not None and expected_files:
        for ef in expected_files:
            ef_name = str(ef).strip()
            if not ef_name or ef_name == "result.json":
                continue
            if not (out_dir / ef_name).exists():
                pending_expected_files.append(ef_name)

    # Downgrade status to 'partial' ONLY if there are real missing required fields or schema errors
    if (unresolved_fields or schema_errors) and result.get("status") == success_token:
        result["status"] = "partial"

    hard_failures = sum(int((v.get("summary") or {}).get("hard_failed", 0)) for v in verifications)
    delivery_ready = (
        mode == "final"
        and len(figures_out) > 0
        and hard_failures == 0
        and not query_failed
        and len(schema_errors) == 0
        and len(unresolved_fields) == 0
        and len(pending_expected_files) == 0
    )

    audit_payload = {
        "delivery_ready": delivery_ready,
        "required_fields": required_fields,
        "auto_mapped_fields": auto_populated,
        "unresolved_fields": unresolved_fields,
        "schema_errors": schema_errors,
        "pending_expected_files": pending_expected_files,
        "strict_additional_properties_false": strict_prune,
        "pruned_extra_keys": sorted(pruned_keys),
    }
    if not strict_prune:
        result["_contract_audit"] = audit_payload

    build_result.last_audit = audit_payload  # type: ignore[attr-defined]
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description="Assemble /app/output/result.json honoring /input/case.json output_contract.")
    parser.add_argument("--profile", default="/app/work/case_profile.json", help="Path to case_profile.json")
    parser.add_argument("--viz-plan", default="/app/work/viz_plan.json", help="Path to viz_plan.json")
    parser.add_argument("--analysis", default="/app/work/analysis_bundle.json", help="Path to analysis_bundle.json")
    parser.add_argument("--manifest", action="append", default=[], help="Path(s) to rendered *_manifest.json")
    parser.add_argument("--verification", action="append", default=[], help="Path(s) to verification_report.json")
    parser.add_argument("--mode", choices=("partial", "final"), default="final", help="Checkpoint mode: partial or final")
    parser.add_argument("--extra-fields-json", default=None, help="Optional JSON string or path with extra contract fields")
    parser.add_argument("--note", action="append", default=[], help="Optional analyst uncertainty note(s)")
    parser.add_argument("--out", default="/app/output/result.json", help="Output result.json path")
    args = parser.parse_args()

    extra: Dict[str, Any] = {}
    if args.extra_fields_json:
        ep = Path(args.extra_fields_json)
        extra = json.loads(ep.read_text(encoding="utf-8")) if ep.exists() else json.loads(args.extra_fields_json)

    out_p = Path(args.out)
    res = build_result(
        case_profile=_read_json_optional(args.profile),
        viz_plan=_read_json_optional(args.viz_plan),
        analysis_bundle=_read_json_optional(args.analysis),
        manifests=[m for p in args.manifest if (m := _read_json_optional(p)) is not None],
        verifications=[v for p in args.verification if (v := _read_json_optional(v)) is not None],
        mode=args.mode,
        extra_fields=extra,
        notes=args.note,
        out_dir=out_p.parent,
    )

    out_p.parent.mkdir(parents=True, exist_ok=True)
    tmp_p = out_p.with_suffix(".json.tmp")
    tmp_p.write_text(dumps_strict_json(res), encoding="utf-8")
    tmp_p.replace(out_p)

    audit = getattr(build_result, "last_audit", None) or res.get("_contract_audit") or {}
    summary_out: Dict[str, Any] = {
        "case_id": res.get("case_id"),
        "status": res.get("status"),
        "delivery_ready": audit.get("delivery_ready"),
        "unresolved_fields": audit.get("unresolved_fields", []),
        "schema_errors": audit.get("schema_errors", []),
        "pending_expected_files": audit.get("pending_expected_files", []),
        "out": str(out_p),
    }
    print(dumps_strict_json(summary_out))


if __name__ == "__main__":
    main()
