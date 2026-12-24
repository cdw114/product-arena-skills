#!/usr/bin/env python3
"""Orthogonal scientific visualization probe & plan-driven pipeline orchestrator (v3.2.0).

Workflow:
  1. `probe`: Inspect `/input` files, tabular/SQLite schemas, column distributions, missing/censored counts,
     companion lookup table previews, and output_contract requirements (zero default plots, zero auto-screening).
  2. `render`: Execute an explicit `viz_plan.json` (opt-in cleaning rules, SQL joins, per-panel filters,
     requested statistical tests & fit modes), verify <= 1e-4 numerical fidelity, emit `reproduce_figure.py`,
     and validate `result.json`.
"""

from __future__ import annotations

import argparse
import copy
import json
import math
import sys
import warnings
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

warnings.filterwarnings("ignore", category=RuntimeWarning)

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from build_result import build_result  # noqa: E402
from data_io import (  # noqa: E402
    apply_cleaning_rules,
    atomic_write_text,
    dumps_strict_json,
    extract_unit_from_name,
    inspect_directory,
    load_tabular,
    profile_table,
    sanitize_json,
)
from pub_style import load_journal_spec, load_viz_specs  # noqa: E402
from render_figure import apply_spec_patch, emit_multi_repro_script, render_from_spec  # noqa: E402
from stats_engine import run_targeted_analysis  # noqa: E402
from verify_figure import verify_manifest  # noqa: E402

RESERVED_OUTPUT_FILES = {
    "result.json",
    "verification_report.json",
    "summary_stats.json",
    "reproduce_figure.py",
    "cleaned_data.csv",
}

STANDARD_AUTO_CONTRACT_KEYS = {
    "case_id", "status", "generated_at_utc", "sources", "figures",
    "analysis_results", "reproducibility", "verification", "uncertainty",
    "change_log", "missing_materials", "cannot_determine", "execution_failures",
    "compliance_checks", "export_artifact", "editable_source",
    "figure_delivery", "extra_deliverables",
}

CHART_TYPE_ALIASES = {
    "group_comparison": "group_comparison",
    "boxplot": "group_comparison",
    "box_strip": "group_comparison",
    "scatter_regression": "scatter_regression",
    "scatter": "scatter_regression",
    "distribution": "distribution",
    "histogram": "distribution",
    "hist_kde_rug": "distribution",
    "ecdf": "distribution",
    "correlation_heatmap": "correlation_heatmap",
    "heatmap": "correlation_heatmap",
    "corr_heatmap": "correlation_heatmap",
    "pca_biplot": "pca_biplot",
    "pca": "pca_biplot",
    "profile_standardized": "profile_standardized",
    "zscore_profile": "profile_standardized",
    "standardized_profile": "profile_standardized",
    "time_series": "time_series",
    "line": "time_series",
    "trend": "time_series",
    "ranked_dot": "ranked_dot",
    "lollipop": "lollipop",
    "bar_zero": "bar_zero",
    "bar": "bar_zero",
    "residual_diagnostic": "residual_diagnostic",
    "residuals": "residual_diagnostic",
}


def _enumerate_datasets(profile: Dict[str, Any]) -> List[Dict[str, Any]]:
    items: List[Dict[str, Any]] = []
    for td in profile.get("tabular_datasets", []):
        items.append({
            "source_key": td["relative_path"],
            "path": td["path"],
            "relative_path": td["relative_path"],
            "format": td["format"],
            "table": td.get("table"),
            "encoding": td.get("encoding"),
            "sha256": td["sha256"],
            "stripped_preamble": td.get("stripped_preamble_count", 0),
            "stripped_footer": td.get("stripped_footer_count", 0),
            "sample_rows": td.get("sample_rows") or [],
            "profile": td["profile"],
        })
    for db in profile.get("sqlite_databases", []):
        for t in db.get("tables", []):
            items.append({
                "source_key": f"{db['relative_path']}::{t['table']}",
                "path": db["path"],
                "relative_path": db["relative_path"],
                "format": "sqlite",
                "table": t["table"],
                "encoding": "sqlite-utf8",
                "sha256": db["sha256"],
                "stripped_preamble": 0,
                "stripped_footer": 0,
                "foreign_keys": t.get("foreign_keys") or [],
                "sample_rows": t.get("sample_rows") or [],
                "profile": t["profile"],
            })
    return items


def _extract_custom_contract_requirements(contract: Dict[str, Any]) -> Dict[str, Any]:
    raw = contract.get("raw_contract")
    custom_fields: Dict[str, Any] = {}
    if isinstance(raw, dict) and isinstance(raw.get("properties"), dict):
        req_set = set(raw.get("required") or [])
        for k, sub in raw["properties"].items():
            if k not in STANDARD_AUTO_CONTRACT_KEYS and isinstance(sub, dict):
                custom_fields[k] = {
                    "required": k in req_set,
                    "type": sub.get("type"),
                    "enum": sub.get("enum"),
                    "minItems": sub.get("minItems"),
                    "properties": list(sub["properties"].keys()) if isinstance(sub.get("properties"), dict) else None,
                    "additionalProperties": sub.get("additionalProperties"),
                }
    else:
        for rk in (contract.get("required_result_json_fields") or []):
            if rk not in STANDARD_AUTO_CONTRACT_KEYS:
                custom_fields[rk] = {"required": True, "type": "any"}
    return custom_fields


# ---------------- Subcommand 1: PROBE (Pure Factual Metadata) ----------------

def probe_case(input_dir: Path, work_dir: Path) -> Dict[str, Any]:
    work_dir.mkdir(parents=True, exist_ok=True)
    profile = inspect_directory(input_dir)
    (work_dir / "case_profile.json").write_text(dumps_strict_json(profile), encoding="utf-8")

    datasets = _enumerate_datasets(profile)
    ds_summaries: List[Dict[str, Any]] = []
    for ds in datasets:
        pr = ds["profile"]
        n_rows, n_cols = int(pr["n_rows"]), int(pr["n_cols"])
        is_lookup = (n_rows <= 30 and n_cols <= 12)
        cols_compact = []
        for cm in pr.get("columns", []):
            c_entry: Dict[str, Any] = {
                "name": cm["name"],
                "unit": cm.get("detected_unit"),
                "type": cm.get("inferred_type"),
                "n_valid": cm.get("n_valid", 0),
                "n_distinct": cm.get("n_distinct", 0),
            }
            if cm.get("n_missing", 0) > 0:
                c_entry["n_missing"] = cm["n_missing"]
            if cm.get("n_censored", 0) > 0:
                c_entry["n_censored"] = cm["n_censored"]
                cs = cm.get("censored_samples") or []
                if cs:
                    c_entry["censored_example"] = cs[0].get("raw")
            if cm.get("high_missing_blocked"):
                c_entry["high_missing_blocked"] = True
            if cm.get("is_constant"):
                c_entry["is_constant"] = True
            if cm.get("inferred_type") == "continuous":
                for k in ("min", "median", "max", "mean", "sd"):
                    if cm.get(k) is not None:
                        c_entry[k] = round(float(cm[k]), 3)
            elif cm.get("top_categories") and int(cm.get("n_distinct", 99)) <= 12:
                c_entry["categories"] = {x["value"]: x["count"] for x in cm["top_categories"]}
            elif cm.get("inferred_type") == "datetime":
                c_entry["min_date"] = cm.get("min_date")
                c_entry["max_date"] = cm.get("max_date")
            cols_compact.append(c_entry)

        ds_summaries.append({
            "source_key": ds["source_key"],
            "relative_path": ds["relative_path"],
            "format": ds["format"],
            "table": ds.get("table"),
            "encoding": ds.get("encoding"),
            "n_rows": n_rows,
            "n_cols": n_cols,
            "exact_duplicate_rows": pr.get("exact_duplicate_rows", 0),
            "stripped_preamble": ds.get("stripped_preamble", 0),
            "stripped_footer": ds.get("stripped_footer", 0),
            "foreign_keys": ds.get("foreign_keys") or [],
            "high_missing_columns": pr.get("high_missing_columns") or [],
            "id_columns": pr.get("id_columns") or [],
            "columns": cols_compact,
            "is_small_lookup_or_metadata_table": is_lookup,
            "preview_rows": (ds.get("sample_rows") or [])[: (8 if is_lookup else 2)],
        })

    sqlite_notes = []
    for db in profile.get("sqlite_databases", []):
        if db.get("broken_views") or db.get("typeof_anomalies"):
            sqlite_notes.append({
                "database": db["relative_path"],
                "broken_views": db.get("broken_views") or [],
                "typeof_anomalies": [
                    {"table": x.get("table"), "column": x.get("column"), "text_count": x.get("text_count"), "samples": (x.get("samples") or [])[:3]}
                    for x in (db.get("typeof_anomalies") or [])
                ],
            })

    structured_reqs: List[Any] = []
    for blob in [profile.get("case_json"), profile.get("material_json")] + [a.get("content") for a in (profile.get("workorder_artifacts") or []) if isinstance(a.get("content"), dict)]:
        if isinstance(blob, dict):
            for rk in ("figure_requests", "figures", "questions", "research_questions"):
                if blob.get(rk):
                    structured_reqs.append({rk: blob[rk]})

    contract = profile.get("output_contract") or {}
    custom_req = _extract_custom_contract_requirements(contract)
    vspecs = load_viz_specs()

    digest = {
        "mode": "probe",
        "case_id": profile["case_id"],
        "detected_language": profile["detected_language"],
        "structured_requests": structured_reqs,
        "workorder_excerpts": [
            {"file": a.get("relative_path"), "kind": a.get("kind"), "excerpt": a.get("excerpt") or a.get("content")}
            for a in (profile.get("workorder_artifacts") or [])
        ][:4],
        "output_contract": {
            "required_fields": contract.get("required_result_json_fields") or ["case_id"],
            "strict_additional_properties_false": bool(contract.get("additional_properties") is False or (isinstance(contract.get("raw_contract"), dict) and contract["raw_contract"].get("additionalProperties") is False)),
            "expected_files": contract.get("expected_files") or [],
            "custom_fields_requiring_extra_fields": custom_req,
        },
        "datasets": ds_summaries,
        "sqlite_schema_notes": sqlite_notes,
        "supported_chart_types": sorted(set(CHART_TYPE_ALIASES.values())),
        "supported_journal_presets": list(vspecs["presets"].keys()),
        "inspection_warnings": profile.get("inspection_warnings") or [],
    }
    (work_dir / "probe_digest.json").write_text(dumps_strict_json(digest), encoding="utf-8")
    return digest


# ---------------- Subcommand 2: Strict Plan Validation & Execution ----------------

def _write_extra_deliverables(out_dir: Path, extra_files: Optional[Dict[str, str]], *, work_dir: Optional[Path] = None) -> List[str]:
    written: List[str] = []
    if not extra_files or not isinstance(extra_files, dict):
        return written
    out_resolved = out_dir.resolve()
    work_resolved = work_dir.resolve() if work_dir else None
    for rel_name, content in extra_files.items():
        clean_name = str(rel_name).strip().replace("\\", "/")
        if not clean_name or clean_name.startswith("/") or ".." in Path(clean_name).parts:
            raise ValueError(f"Refused unsafe extra deliverable path: {rel_name!r}")
        if Path(clean_name).name in RESERVED_OUTPUT_FILES:
            raise ValueError(f"Refused overwriting reserved pipeline file via extra_files: {clean_name!r}")
        target = (out_resolved / clean_name).resolve()
        if not str(target).startswith(str(out_resolved)):
            raise ValueError(f"Refused path escaping output directory: {rel_name!r}")
        text_val = str(content)
        if "\n" not in text_val and len(text_val.strip()) <= 260 and work_resolved is not None:
            s_cand = text_val.strip()
            for cand_p in (Path(s_cand), work_resolved / s_cand, work_resolved / Path(s_cand).name):
                try:
                    rp = cand_p.resolve()
                    if rp.is_file() and str(rp).startswith(str(work_resolved)):
                        text_val = rp.read_text(encoding="utf-8")
                        break
                except OSError:
                    pass
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text_val, encoding="utf-8")
        written.append(clean_name)
    return written


def _normalize_antipatterns(raw_list: Any) -> List[Dict[str, str]]:
    out: List[Dict[str, str]] = []
    if not isinstance(raw_list, list):
        return out
    for item in raw_list:
        if isinstance(item, dict) and item.get("chart_type"):
            out.append({
                "chart_type": str(item["chart_type"]).strip(),
                "reason": str(item.get("reason") or "").strip(),
                "use_instead": str(item.get("use_instead") or item.get("alternative") or "").strip(),
            })
        elif isinstance(item, str) and item.strip():
            parts = item.split(":", 1)
            out.append({
                "chart_type": parts[0].strip(),
                "reason": parts[1].strip() if len(parts) > 1 else "Rejected for this scientific task",
                "use_instead": "",
            })
    return out


def _resolve_figure_datasource(
    profile: Dict[str, Any],
    datasets: List[Dict[str, Any]],
    fig_ds_cfg: Dict[str, Any],
    plan_ds_cfg: Dict[str, Any],
    fig_id: str,
) -> Dict[str, Any]:
    merged_cfg = dict(plan_ds_cfg or {})
    merged_cfg.update({k: v for k, v in (fig_ds_cfg or {}).items() if v is not None})

    req_path = merged_cfg.get("path") or merged_cfg.get("file") or merged_cfg.get("source")
    req_table = merged_cfg.get("table") or merged_cfg.get("sheet")
    req_sql = merged_cfg.get("sql")

    if not datasets and not profile.get("sqlite_databases"):
        raise ValueError("No tabular datasets or SQLite databases exist under input_dir.")

    if req_sql and not req_path:
        dbs = profile.get("sqlite_databases", [])
        if len(dbs) == 1:
            db = dbs[0]
            t0 = db["tables"][0] if db.get("tables") else {"table": None, "profile": {"columns": []}}
            return {"path": db["path"], "format": "sqlite", "table": req_table, "sql": str(req_sql), "profile": t0["profile"], "cleaning_override": merged_cfg.get("cleaning_rules")}
        if len(dbs) > 1 and req_table:
            for db in dbs:
                for t in db.get("tables", []):
                    if t["table"] == req_table:
                        return {"path": db["path"], "format": "sqlite", "table": req_table, "sql": str(req_sql), "profile": t["profile"], "cleaning_override": merged_cfg.get("cleaning_rules")}
        if dbs:
            db = dbs[0]
            t0 = db["tables"][0] if db.get("tables") else {"table": None, "profile": {"columns": []}}
            return {"path": db["path"], "format": "sqlite", "table": req_table, "sql": str(req_sql), "profile": t0["profile"], "cleaning_override": merged_cfg.get("cleaning_rules")}

    if req_path:
        rp_str = str(req_path).strip().replace("\\", "/")
        rp_name = Path(rp_str).name.lower()
        matches = [
            d for d in datasets
            if d["path"] == str(req_path)
            or d["relative_path"].lower() == rp_str.lower()
            or d["source_key"].lower() == rp_str.lower()
            or Path(d["path"]).name.lower() == rp_name
        ]
        if req_table and len(matches) > 1:
            t_matches = [d for d in matches if str(d.get("table") or "").lower() == str(req_table).lower()]
            if t_matches:
                matches = t_matches
        if matches:
            chosen = max(matches, key=lambda d: d["profile"]["n_rows"]) if (len(matches) > 1 and not req_table) else matches[0]
            eff_tbl = req_table if req_sql else (req_table or chosen.get("table"))
            return {"path": chosen["path"], "format": chosen["format"], "table": eff_tbl, "sql": str(req_sql) if req_sql else None, "profile": chosen["profile"], "cleaning_override": merged_cfg.get("cleaning_rules")}
        cand_p = Path(str(req_path))
        if not cand_p.is_absolute():
            cand_p = Path(profile["input_dir"]) / str(req_path)
        if cand_p.exists():
            fmt = "sqlite" if cand_p.suffix.lower() in (".db", ".sqlite", ".sqlite3") else cand_p.suffix.lstrip(".").lower()
            return {"path": str(cand_p), "format": fmt, "table": req_table, "sql": str(req_sql) if req_sql else None, "profile": {"columns": []}, "cleaning_override": merged_cfg.get("cleaning_rules")}
        raise ValueError(f"Figure '{fig_id}': data_source path {req_path!r} not found. Available sources: {[d['source_key'] for d in datasets]}")

    if req_table:
        t_matches = [d for d in datasets if str(d.get("table") or "").lower() == str(req_table).lower()]
        if t_matches:
            chosen = max(t_matches, key=lambda d: d["profile"]["n_rows"])
            return {"path": chosen["path"], "format": chosen["format"], "table": chosen.get("table"), "sql": str(req_sql) if req_sql else None, "profile": chosen["profile"], "cleaning_override": merged_cfg.get("cleaning_rules")}
        raise ValueError(f"Figure '{fig_id}': table/sheet {req_table!r} not found. Available sources: {[d['source_key'] for d in datasets]}")

    non_sqlite = [d for d in datasets if d["format"] != "sqlite"]
    if len(non_sqlite) == 1:
        chosen = non_sqlite[0]
        return {"path": chosen["path"], "format": chosen["format"], "table": chosen.get("table"), "sql": None, "profile": chosen["profile"], "cleaning_override": merged_cfg.get("cleaning_rules")}
    if len(datasets) == 1:
        chosen = datasets[0]
        return {"path": chosen["path"], "format": chosen["format"], "table": chosen.get("table"), "sql": None, "profile": chosen["profile"], "cleaning_override": merged_cfg.get("cleaning_rules")}
    substantial = [d for d in (non_sqlite or datasets) if d["profile"]["n_rows"] > 30]
    if len(substantial) == 1:
        chosen = substantial[0]
        return {"path": chosen["path"], "format": chosen["format"], "table": chosen.get("table"), "sql": None, "profile": chosen["profile"], "cleaning_override": merged_cfg.get("cleaning_rules")}
    raise ValueError(f"Figure '{fig_id}': multiple datasets/tables exist ({[d['source_key'] for d in datasets]}); specify data_source.path, data_source.table, or data_source.sql explicitly.")


def _resolve_column_strict(raw_col: Any, actual_cols: Sequence[str], *, fig_id: str, panel_id: str, role: str) -> str:
    if raw_col is None or str(raw_col).strip() == "":
        raise ValueError(f"Figure '{fig_id}' panel '{panel_id}': missing required '{role}' column binding. Available columns: {list(actual_cols)}.")
    target = str(raw_col).strip()
    if target in actual_cols:
        return target
    ci_matches = [c for c in actual_cols if c.lower() == target.lower()]
    if len(ci_matches) == 1:
        return ci_matches[0]
    target_base = extract_unit_from_name(target)[0].strip().lower()
    base_matches = [c for c in actual_cols if extract_unit_from_name(c)[0].strip().lower() == target_base]
    if len(base_matches) == 1:
        return base_matches[0]
    raise ValueError(f"Figure '{fig_id}' panel '{panel_id}': '{role}' column {target!r} did not match any unique column in {list(actual_cols)}.")


def _compile_figure_spec(
    raw_fig: Dict[str, Any],
    *,
    fig_index: int,
    profile: Dict[str, Any],
    datasets: List[Dict[str, Any]],
    plan_ds_cfg: Dict[str, Any],
    plan_cleaning: Dict[str, Any],
    plan_questions: List[str],
    default_lang: str,
) -> Tuple[Dict[str, Any], Dict[str, Any]]:
    vspecs = load_viz_specs()
    journal_specs = vspecs["presets"]
    max_hues = int(vspecs.get("encoding_guardrails", {}).get("max_categorical_hues", 7))

    fig_id = str(raw_fig.get("figure_id") or f"fig{fig_index + 1}").strip()
    title = str(raw_fig.get("title") or "").strip()
    if not title:
        raise ValueError(f"Figure '{fig_id}' is missing an explicit scientific 'title' in viz_plan.json.")

    raw_panels = raw_fig.get("panels")
    if not isinstance(raw_panels, list) or len(raw_panels) == 0:
        raise ValueError(f"Figure '{fig_id}' must declare a non-empty 'panels' list in viz_plan.json.")

    resolved_ds = _resolve_figure_datasource(profile, datasets, raw_fig.get("data_source") or {}, plan_ds_cfg, fig_id)

    # Pure opt-in cleaning rules ONLY (never silently mutate sentinels or units unless declared in viz_plan.json)
    eff_rules: Dict[str, Any] = {"drop_exact_duplicates": False}
    for custom_r in (plan_cleaning, raw_fig.get("cleaning_rules"), resolved_ds.get("cleaning_override")):
        if isinstance(custom_r, dict):
            for rk, rv in custom_r.items():
                eff_rules[rk] = copy.deepcopy(rv)

    loaded = load_tabular(resolved_ds["path"], fmt=resolved_ds["format"], table=resolved_ds.get("table"), sql=resolved_ds.get("sql"))
    cleaned = apply_cleaning_rules(loaded["columns"], loaded["rows"], eff_rules)
    live_prof = profile_table(cleaned["columns"], cleaned["rows"])
    actual_cols = cleaned["columns"]
    col_meta_map = {c["name"]: c for c in live_prof.get("columns", [])}
    unified_unit_map = {u["value_column"]: u["target_unit"] for u in (eff_rules.get("unify_units") or []) if isinstance(u, dict) and u.get("value_column") and u.get("target_unit")}
    id_set = set(live_prof.get("id_columns") or [])
    high_miss_set = set(live_prof.get("high_missing_columns") or [])

    def _eff_unit(cname: str) -> Optional[str]:
        return unified_unit_map[cname] if cname in unified_unit_map else (col_meta_map.get(cname) or {}).get("detected_unit")

    compiled_panels: List[Dict[str, Any]] = []
    for pidx, rp in enumerate(raw_panels):
        if not isinstance(rp, dict):
            raise ValueError(f"Figure '{fig_id}' panel index {pidx} must be an object.")
        pid = str(rp.get("panel_id") or chr(ord("A") + pidx)).strip()
        raw_ct = str(rp.get("chart_type") or "").strip().lower()
        if raw_ct not in CHART_TYPE_ALIASES:
            raise ValueError(f"Figure '{fig_id}' panel '{pid}': unsupported chart_type {raw_ct!r}. Supported: {sorted(set(CHART_TYPE_ALIASES.values()))}")
        ctype = CHART_TYPE_ALIASES[raw_ct]
        p_out: Dict[str, Any] = {"panel_id": pid, "chart_type": ctype}
        if raw_ct == "ecdf" and "variant" not in rp:
            p_out["variant"] = "ecdf"

        if isinstance(rp.get("filter"), dict) and rp["filter"]:
            p_out["filter"] = {_resolve_column_strict(fk, actual_cols, fig_id=fig_id, panel_id=pid, role="filter"): fv for fk, fv in rp["filter"].items()}

        hue_resolved: Optional[str] = None
        if rp.get("hue") is not None and str(rp.get("hue")).strip() != "":
            hue_resolved = _resolve_column_strict(rp["hue"], actual_cols, fig_id=fig_id, panel_id=pid, role="hue")
            p_out["hue"] = hue_resolved
            h_nd = int((col_meta_map.get(hue_resolved) or {}).get("n_distinct", 1))
            if h_nd > max_hues and not p_out.get("filter"):
                raise ValueError(
                    f"Figure '{fig_id}' panel '{pid}': hue column '{hue_resolved}' has {h_nd} categories (> {max_hues} CVD-safe colors). "
                    f"Add a panel filter, split panels, or use ranked_dot / bar_zero / group_comparison."
                )

        eff_groups = int((col_meta_map.get(hue_resolved) or {}).get("n_distinct", 1)) if hue_resolved else 1
        if ctype != "correlation_heatmap":
            p_out["palette"] = rp.get("palette") or ("high_contrast_3" if (hue_resolved and eff_groups <= 3) else "okabe_ito")

        if ctype in ("group_comparison", "scatter_regression", "time_series", "residual_diagnostic"):
            rx = _resolve_column_strict(rp.get("x"), actual_cols, fig_id=fig_id, panel_id=pid, role="x")
            ry = _resolve_column_strict(rp.get("y"), actual_cols, fig_id=fig_id, panel_id=pid, role="y")
            p_out["x"], p_out["y"] = rx, ry
            p_out["x_label"] = rp.get("x_label") or (col_meta_map.get(rx) or {}).get("base_name") or rx
            p_out["y_label"] = rp.get("y_label") or (col_meta_map.get(ry) or {}).get("base_name") or ry
            if ctype != "group_comparison":
                p_out["x_unit"] = rp["x_unit"] if "x_unit" in rp else _eff_unit(rx)
            p_out["y_unit"] = rp["y_unit"] if "y_unit" in rp else _eff_unit(ry)
            if ctype == "scatter_regression":
                p_out["x_scale"] = "log" if str(rp.get("x_scale", "linear")).lower() == "log" else "linear"
                for opt_k in ("fit_mode", "show_regression", "variant"):
                    if opt_k in rp:
                        p_out[opt_k] = rp[opt_k]
            if ctype in ("group_comparison", "scatter_regression", "time_series"):
                p_out["y_scale"] = "log" if str(rp.get("y_scale", "linear")).lower() == "log" else "linear"
            if ctype == "group_comparison":
                p_out["error_bar_type"] = rp.get("error_bar_type", "auto")
                p_out["stat_test"] = rp.get("stat_test", "auto")
                p_out["show_significance"] = bool(rp.get("show_significance", True))
                if rp.get("order"):
                    p_out["order"] = rp["order"]
            if ctype == "time_series":
                p_out["gap_break"] = bool(rp.get("gap_break", True))

        elif ctype == "distribution":
            rx = _resolve_column_strict(rp.get("x"), actual_cols, fig_id=fig_id, panel_id=pid, role="x")
            p_out["x"] = rx
            p_out["x_label"] = rp.get("x_label") or (col_meta_map.get(rx) or {}).get("base_name") or rx
            p_out["x_unit"] = rp["x_unit"] if "x_unit" in rp else _eff_unit(rx)
            p_out["variant"] = rp.get("variant", p_out.get("variant", "hist_kde_rug"))

        elif ctype in ("ranked_dot", "lollipop", "bar_zero"):
            rx = _resolve_column_strict(rp.get("x"), actual_cols, fig_id=fig_id, panel_id=pid, role="x")
            p_out["x"] = rx
            p_out["x_label"] = rp.get("x_label") or (col_meta_map.get(rx) or {}).get("base_name") or rx
            if rp.get("y") is not None and str(rp.get("y")).strip() != "":
                ry = _resolve_column_strict(rp["y"], actual_cols, fig_id=fig_id, panel_id=pid, role="y")
                p_out["y"] = ry
                p_out["y_label"] = rp.get("y_label") or (col_meta_map.get(ry) or {}).get("base_name") or ry
                p_out["y_unit"] = rp["y_unit"] if "y_unit" in rp else _eff_unit(ry)
            p_out["include_zero_baseline"] = True
            p_out["top_k"] = int(rp.get("top_k", 15))

        elif ctype in ("correlation_heatmap", "pca_biplot", "profile_standardized"):
            raw_feats = rp.get("features")
            if raw_feats == "*" or raw_feats == ["*"]:
                cand_feats = [
                    c for c in live_prof.get("numeric_columns", [])
                    if c not in id_set and c != hue_resolved
                ]
            elif isinstance(raw_feats, list) and len(raw_feats) >= 2:
                cand_feats = [_resolve_column_strict(fc, actual_cols, fig_id=fig_id, panel_id=pid, role="features") for fc in raw_feats]
            else:
                raise ValueError(f"Figure '{fig_id}' panel '{pid}' ({ctype}): specify 'features' list (>= 2 columns) or '*'. Available: {live_prof.get('numeric_columns', [])}")
            valid_feats = []
            for fc in cand_feats:
                cm = col_meta_map.get(fc) or {}
                if not cm.get("is_constant") and cm.get("sd") != 0 and int(cm.get("n_distinct", 2)) > 1 and fc not in high_miss_set and fc not in valid_feats:
                    valid_feats.append(fc)
            if len(valid_feats) < 2:
                raise ValueError(f"Figure '{fig_id}' panel '{pid}' ({ctype}): fewer than 2 valid non-constant features remain ({valid_feats}).")
            p_out["features"] = valid_feats
            if ctype == "correlation_heatmap":
                p_out["method"] = rp.get("method", "spearman")
                p_out["cmap"] = rp.get("cmap", "RdBu_r")
            elif ctype == "pca_biplot":
                p_out["top_loadings"] = int(rp.get("top_loadings", min(6, len(valid_feats))))

        for extra_k in ("title", "hline", "vline"):
            if rp.get(extra_k) is not None:
                p_out[extra_k] = rp[extra_k]
        compiled_panels.append(p_out)

    n_panels = len(compiled_panels)
    req_journal = str(raw_fig.get("journal_preset") or raw_fig.get("journal") or "auto").strip()
    journal_preset = (("nature_single" if n_panels == 1 else "nature_double") if req_journal == "auto" else (req_journal if req_journal in journal_specs else "nature_double"))
    j_spec = journal_specs[journal_preset]

    raw_layout = raw_fig.get("layout") if isinstance(raw_fig.get("layout"), dict) else {}
    if raw_layout.get("nrows") and raw_layout.get("ncols"):
        nrows, ncols = int(raw_layout["nrows"]), int(raw_layout["ncols"])
    elif n_panels <= 3:
        nrows, ncols = 1, n_panels
    elif n_panels == 4:
        nrows, ncols = 2, 2
    else:
        nrows, ncols = math.ceil(n_panels / 3), 3

    default_h = (
        j_spec["default_height_mm"]
        if (nrows == 1 and ncols == 1)
        else round(j_spec["width_mm"] * (0.48 if (nrows == 1 and ncols == 2) else (0.40 if (nrows == 1 and ncols >= 3) else 0.43 * nrows)), 1)
    )
    width_mm = float(raw_fig.get("width_mm") or j_spec["width_mm"])
    height_mm = min(float(raw_fig.get("height_mm") or default_h), float(j_spec["max_height_mm"]))
    eff_lang = str(raw_fig.get("language") or default_lang)
    raw_ctx = raw_fig.get("caption_context") if isinstance(raw_fig.get("caption_context"), dict) else {}
    rq_text = str(raw_fig.get("caption") or raw_ctx.get("research_question") or (plan_questions[min(fig_index, len(plan_questions) - 1)] if plan_questions else "")).strip()

    spec = {
        "figure_id": fig_id,
        "title": title,
        "caption": raw_fig.get("caption"),
        "language": eff_lang,
        "journal_preset": journal_preset,
        "width_mm": width_mm,
        "height_mm": height_mm,
        "dpi": max(300, int(raw_fig.get("dpi") or j_spec["dpi"])),
        "data_source": {
            "path": resolved_ds["path"],
            "format": resolved_ds["format"],
            "table": resolved_ds.get("table"),
            "sql": resolved_ds.get("sql"),
            "cleaning_rules": eff_rules,
        },
        "layout": {"nrows": nrows, "ncols": ncols, "panel_labels": [p["panel_id"] for p in compiled_panels]},
        "panels": compiled_panels,
        "caption_context": {"research_question": rq_text},
    }
    return spec, {"path": resolved_ds["path"], "format": resolved_ds["format"], "table": resolved_ds.get("table"), "sql": resolved_ds.get("sql"), "cleaning_rules": eff_rules, "profile": live_prof}


def _aggregate_verifications(verifications: List[Dict[str, Any]]) -> Dict[str, Any]:
    if len(verifications) == 1:
        single = dict(verifications[0])
        single["figures"] = verifications
        return single
    tot_c = sum(int((v.get("summary") or {}).get("total_checks", 0)) for v in verifications)
    tot_p = sum(int((v.get("summary") or {}).get("passed", 0)) for v in verifications)
    tot_w = sum(int((v.get("summary") or {}).get("warnings", 0)) for v in verifications)
    tot_f = sum(int((v.get("summary") or {}).get("failed", 0)) for v in verifications)
    tot_hf = sum(int((v.get("summary") or {}).get("hard_failed", 0)) for v in verifications)
    tot_sf = sum(int((v.get("summary") or {}).get("soft_failed", 0)) for v in verifications)
    max_err = max((float((v.get("summary") or {}).get("max_numerical_relative_error") or 0.0) for v in verifications), default=0.0)
    overall = "fail" if tot_f > 0 else ("warn" if tot_w > 0 else "pass")
    return {
        "schema_version": "3.2.0",
        "figure_id": [v.get("figure_id") for v in verifications],
        "overall_status": overall,
        "summary": {"total_checks": tot_c, "passed": tot_p, "warnings": tot_w, "failed": tot_f, "hard_failed": tot_hf, "soft_failed": tot_sf, "max_numerical_relative_error": max_err},
        "defects": [{"figure_id": v.get("figure_id"), **d} for v in verifications for d in (v.get("defects") or [])],
        "checks": [{"figure_id": v.get("figure_id"), **c} for v in verifications for c in (v.get("checks") or [])],
        "figures": verifications,
    }


def _collect_panel_metrics_for_stdout(manifests: Sequence[Dict[str, Any]]) -> List[Dict[str, Any]]:
    items: List[Dict[str, Any]] = []
    for m in manifests:
        fid = m.get("figure_id")
        for p in m.get("panels") or []:
            pid, ct, st = p.get("panel_id"), p.get("chart_type"), p.get("plotted_stats") or {}
            entry: Dict[str, Any] = {"figure_id": fid, "panel_id": pid, "chart_type": ct}
            if ct == "group_comparison":
                omni = st.get("omnibus") or {}
                assump = st.get("assumptions") or {}
                entry.update({
                    "x": p.get("x"), "y": p.get("y"), "primary_test": omni.get("primary_test"),
                    "statistic": omni.get("statistic"), "df1": omni.get("df1"), "df2": omni.get("df2"),
                    "p_value": omni.get("p_value"), "effect_size": omni.get("effect_size"),
                    "levene_p": (assump.get("variance_homogeneity") or {}).get("p_value"),
                    "one_way_anova": omni.get("one_way_anova"), "welch_anova": omni.get("welch_anova"),
                    "kruskal_wallis": omni.get("kruskal_wallis"),
                    "pairwise_holm": [
                        {"pair": f"{pw.get('group_a')} vs {pw.get('group_b')}", "p_holm": pw.get("p_adjusted_holm"), "effect_size": pw.get("effect_size")}
                        for pw in (st.get("pairwise") or [])
                    ][:10],
                    "groups": {g: {"n": d.get("n"), "mean": d.get("mean"), "sd": d.get("sd"), "ci95_low": d.get("ci95_low"), "ci95_high": d.get("ci95_high"), "median": d.get("median"), "iqr": d.get("iqr")} for g, d in (st.get("descriptives") or {}).items()},
                })
            elif ct == "scatter_regression":
                entry.update({
                    "x": p.get("x"), "y": p.get("y"), "hue": p.get("hue"), "n": st.get("n"),
                    "fit_mode": st.get("fit_mode"), "pooled_pearson_r": st.get("pearson_r"), "pooled_pearson_p": st.get("pearson_p"),
                    "pooled_spearman_rho": st.get("spearman_rho"), "pooled_ols": st.get("ols"),
                })
                if st.get("log10_x_ols") and p.get("x_scale") == "log":
                    entry["log10_x_ols"] = st["log10_x_ols"]
                if isinstance(st.get("per_group_stats"), dict):
                    entry["per_group"] = {
                        g: {"n": gs.get("n"), "pearson_r": gs.get("pearson_r"), "pearson_p": gs.get("pearson_p"), "slope": (gs.get("ols") or {}).get("slope"), "intercept": (gs.get("ols") or {}).get("intercept"), "r_squared": (gs.get("ols") or {}).get("r_squared")}
                        for g, gs in st["per_group_stats"].items()
                    }
            elif ct == "pca_biplot":
                entry.update({"n_samples": st.get("n_samples"), "explained_variance_ratio": st.get("explained_variance_ratio")})
            elif ct == "time_series":
                entry.update({"x": p.get("x"), "y": p.get("y"), "n": st.get("n"), "mann_kendall": st.get("mann_kendall"), "mann_kendall_by_group": st.get("mann_kendall_by_group"), "summary": st.get("summary")})
            else:
                entry["n"] = st.get("n") or st.get("n_complete_rows") or st.get("n_categories")
            items.append(entry)
    return items


def render_plan(
    input_dir: Path,
    out_dir: Path,
    work_dir: Path,
    *,
    plan: Dict[str, Any] | Path,
    spec_patch: Optional[Dict[str, Any]] = None,
    extra_fields: Optional[Dict[str, Any]] = None,
    extra_files: Optional[Dict[str, str]] = None,
    auto_retry_layout: bool = True,
) -> Dict[str, Any]:
    work_dir.mkdir(parents=True, exist_ok=True)
    out_dir.mkdir(parents=True, exist_ok=True)

    plan_obj: Dict[str, Any] = json.loads(plan.read_text(encoding="utf-8")) if isinstance(plan, Path) else copy.deepcopy(plan)
    if not isinstance(plan_obj, dict):
        raise ValueError("viz_plan.json root must be a JSON object.")

    profile_cache = work_dir / "case_profile.json"
    if profile_cache.exists():
        profile = json.loads(profile_cache.read_text(encoding="utf-8"))
    else:
        profile = inspect_directory(input_dir)
        profile_cache.write_text(dumps_strict_json(profile), encoding="utf-8")

    merged_extra_files: Dict[str, str] = {}
    if isinstance(plan_obj.get("extra_files"), dict):
        merged_extra_files.update(plan_obj["extra_files"])
    if isinstance(spec_patch, dict) and isinstance(spec_patch.get("extra_files"), dict):
        merged_extra_files.update(spec_patch["extra_files"])
        spec_patch = {k: v for k, v in spec_patch.items() if k != "extra_files"}
    if isinstance(extra_files, dict):
        merged_extra_files.update(extra_files)
    written_extra_files = _write_extra_deliverables(out_dir, merged_extra_files, work_dir=work_dir)

    merged_extra_fields: Dict[str, Any] = {}
    for top_k in ("summary", "key_findings"):
        if plan_obj.get(top_k) is not None:
            merged_extra_fields[top_k] = copy.deepcopy(plan_obj[top_k])
    if isinstance(plan_obj.get("extra_fields"), dict):
        merged_extra_fields.update(copy.deepcopy(plan_obj["extra_fields"]))
    if isinstance(extra_fields, dict):
        merged_extra_fields.update(extra_fields)

    raw_figs = plan_obj.get("figures")
    if raw_figs is None and plan_obj.get("title") and isinstance(plan_obj.get("panels"), list):
        raw_figs = [plan_obj]
    if not isinstance(raw_figs, list) or len(raw_figs) == 0:
        raise ValueError("viz_plan.json must contain a non-empty 'figures' list (each declaring an explicit 'title' and 'panels').")

    raw_questions = plan_obj.get("research_questions") or ([plan_obj["research_question"]] if isinstance(plan_obj.get("research_question"), str) else [])
    research_questions = [str(q).strip() for q in raw_questions if str(q).strip()]
    rejected_antipatterns = _normalize_antipatterns(plan_obj.get("rejected_antipatterns") or [])
    default_lang = str(plan_obj.get("language") or profile.get("detected_language") or "en")
    datasets = _enumerate_datasets(profile)

    compiled_specs: List[Dict[str, Any]] = []
    resolved_sources: List[Dict[str, Any]] = []
    try:
        for fidx, rf in enumerate(raw_figs):
            if not isinstance(rf, dict):
                raise ValueError(f"viz_plan.json figures[{fidx}] must be a JSON object.")
            fspec, rsrc = _compile_figure_spec(
                rf, fig_index=fidx, profile=profile, datasets=datasets,
                plan_ds_cfg=plan_obj.get("data_source") or {}, plan_cleaning=plan_obj.get("cleaning_rules") or {},
                plan_questions=research_questions, default_lang=default_lang,
            )
            compiled_specs.append(fspec)
            resolved_sources.append(rsrc)
    except Exception as exc:
        has_sql = any(isinstance(rf, dict) and ((rf.get("data_source") or {}).get("sql") or (plan_obj.get("data_source") or {}).get("sql")) for rf in raw_figs)
        if has_sql and any(t in str(exc).lower() for t in ("sql", "no such table", "no such column", "syntax error")):
            failed_bundle = {"status": "query_failed", "error": str(exc), "sql_log": [{"status": "error", "error": str(exc)}], "cleaning": {"n_raw": 0, "n_clean": 0, "change_log": []}}
            final_failed = build_result(
                case_profile=profile, viz_plan={"research_questions": research_questions, "rejected_antipatterns": rejected_antipatterns, "figures_resolved": []},
                analysis_bundle=failed_bundle, mode="final", extra_fields=merged_extra_fields, out_dir=out_dir, extra_deliverables_written=written_extra_files,
            )
            atomic_write_text(out_dir / "result.json", dumps_strict_json(final_failed))
            return {"status": final_failed["status"], "case_id": final_failed["case_id"], "delivery_ready": False, "error": str(exc), "result_path": str(out_dir / "result.json")}
        raise

    if spec_patch:
        target_fid = spec_patch.get("figure_id") if isinstance(spec_patch, dict) else None
        patched_any = False
        for idx, sp in enumerate(compiled_specs):
            if target_fid and sp.get("figure_id") == target_fid:
                compiled_specs[idx] = apply_spec_patch(sp, spec_patch)
                patched_any = True
        if not patched_any:
            compiled_specs[0] = apply_spec_patch(compiled_specs[0], spec_patch)

    viz_plan_record = {
        "schema_version": "3.2.0",
        "planning_mode": "explicit_case_tailored_plan",
        "research_questions": research_questions,
        "rejected_antipatterns": rejected_antipatterns,
        "figures_resolved": compiled_specs,
    }
    (work_dir / "viz_plan_resolved.json").write_text(dumps_strict_json(viz_plan_record), encoding="utf-8")

    # Collect ONLY planned columns & comparisons for targeted summary_stats.json
    prim_src = resolved_sources[0]
    target_cols: List[str] = []
    group_pairs: List[Tuple[str, str, str]] = []
    scatter_pairs: List[Tuple[str, str]] = []
    for sp in compiled_specs:
        if sp["data_source"]["path"] != prim_src["path"] or sp["data_source"].get("table") != prim_src.get("table") or sp["data_source"].get("sql") != prim_src.get("sql"):
            continue
        for p in sp.get("panels") or []:
            ct = p.get("chart_type")
            for ck in ("x", "y"):
                if p.get(ck) and p[ck] not in target_cols:
                    target_cols.append(p[ck])
            for fc in (p.get("features") or []):
                if fc not in target_cols:
                    target_cols.append(fc)
            if ct == "group_comparison" and p.get("x") and p.get("y"):
                gp = (p["x"], p["y"], str(p.get("stat_test", "auto")))
                if gp not in group_pairs:
                    group_pairs.append(gp)
            elif ct == "scatter_regression" and p.get("x") and p.get("y"):
                spair = (p["x"], p["y"])
                if spair not in scatter_pairs:
                    scatter_pairs.append(spair)

    analysis_bundle = run_targeted_analysis(
        prim_src["path"], fmt=prim_src["format"], table=prim_src.get("table"), sql=prim_src.get("sql"),
        cleaning_rules=prim_src["cleaning_rules"], target_cols=target_cols or None,
        group_pairs=group_pairs, scatter_pairs=scatter_pairs, cleaned_csv_out=out_dir / "cleaned_data.csv",
    )
    (work_dir / "analysis_bundle.json").write_text(dumps_strict_json(analysis_bundle), encoding="utf-8")

    # Render figures -> emit unified reproduce_figure.py -> verify manifests
    manifests: List[Dict[str, Any]] = [render_from_spec(sp, out_dir, emit_repro=False) for sp in compiled_specs]
    emit_multi_repro_script(out_dir / "reproduce_figure.py", compiled_specs, SCRIPT_DIR)
    verifications: List[Dict[str, Any]] = []
    retried_any = False
    for idx, (sp, man) in enumerate(zip(compiled_specs, manifests)):
        ver = verify_manifest(Path(man["exported_files"]["manifest"]))
        if auto_retry_layout and any(d["check"] in ("layout_overlap_clipping", "png_export_spec") and d["severity"] == "warn" for d in ver.get("defects", [])):
            jspec = load_journal_spec(sp.get("journal_preset", "nature_double"))
            new_h = min(float(jspec["max_height_mm"]), round(float(sp.get("height_mm", jspec["default_height_mm"])) * 1.16, 1))
            if new_h > float(sp.get("height_mm", 0)):
                sp["height_mm"] = new_h
                manifests[idx] = render_from_spec(sp, out_dir, emit_repro=False)
                retried_any = True
                ver = verify_manifest(Path(manifests[idx]["exported_files"]["manifest"]))
        verifications.append(ver)
    if retried_any:
        emit_multi_repro_script(out_dir / "reproduce_figure.py", compiled_specs, SCRIPT_DIR)

    panel_metrics = _collect_panel_metrics_for_stdout(manifests)
    summary_stats = {
        "case_id": profile["case_id"],
        "source": analysis_bundle["source"],
        "n_raw": analysis_bundle["cleaning"]["n_raw"],
        "n_clean": analysis_bundle["cleaning"]["n_clean"],
        "unit_conversions": analysis_bundle["cleaning"].get("unit_conversions", []),
        "high_missing_columns": analysis_bundle.get("high_missing_columns", []),
        "censored_summary": analysis_bundle.get("censored_summary", {}),
        "descriptives": analysis_bundle["descriptives"],
        "panel_statistics": panel_metrics,
    }
    (out_dir / "summary_stats.json").write_text(dumps_strict_json(summary_stats), encoding="utf-8")

    agg_verification = _aggregate_verifications(verifications)
    (out_dir / "verification_report.json").write_text(dumps_strict_json(agg_verification), encoding="utf-8")

    all_extra_deliv = list(written_extra_files)
    for ef in (profile.get("output_contract") or {}).get("expected_files") or []:
        ef_name = str(ef).strip()
        if ef_name and ef_name not in RESERVED_OUTPUT_FILES and (out_dir / ef_name).exists() and ef_name not in all_extra_deliv:
            all_extra_deliv.append(ef_name)

    final_res = build_result(
        case_profile=profile, viz_plan=viz_plan_record, analysis_bundle=analysis_bundle,
        manifests=manifests, verifications=verifications, mode="final",
        extra_fields=merged_extra_fields, out_dir=out_dir, extra_deliverables_written=all_extra_deliv,
    )
    contract_audit = getattr(build_result, "last_audit", None) or final_res.get("_contract_audit") or {}
    res_path = out_dir / "result.json"
    atomic_write_text(res_path, dumps_strict_json(final_res))

    delivery_ready = bool(contract_audit.get("delivery_ready"))
    unresolved = contract_audit.get("unresolved_fields") or []
    schema_errs = contract_audit.get("schema_errors") or []
    pending_files = contract_audit.get("pending_expected_files") or []
    if delivery_ready:
        next_action = f"Run `(cd /tmp && python3 -B {out_dir / 'reproduce_figure.py'} --verify --input-dir {input_dir})` and STOP once passed=true."
    else:
        parts = []
        if unresolved or schema_errs:
            parts.append(f"supply contract fields {unresolved or schema_errs} via --extra-fields-json")
        if pending_files:
            parts.append(f"write required file(s) {pending_files} to {out_dir}")
        next_action = "Re-run `run_viz_pipeline.py render` ONCE to " + " and ".join(parts) + ", then run reproduce_figure.py --verify."

    src_meta = analysis_bundle.get("source") or {}
    summary_payload = {
        "mode": "render",
        "case_id": final_res.get("case_id"),
        "status": final_res.get("status"),
        "delivery_ready": delivery_ready,
        "figure_count": len(manifests),
        "figures_rendered": [
            {
                "figure_id": m.get("figure_id"),
                "title": m.get("title"),
                "journal_preset": (m.get("export_spec") or {}).get("journal_preset"),
                "n_panels": len(m.get("panels") or []),
                "exported_files": {k: Path(v).name for k, v in (m.get("exported_files") or {}).items() if v},
            }
            for m in manifests
        ],
        "data_audit": {
            "primary_file": Path(src_meta.get("path", "")).name,
            "encoding": src_meta.get("encoding"),
            "n_raw": analysis_bundle["cleaning"]["n_raw"],
            "n_clean": analysis_bundle["cleaning"]["n_clean"],
            "exact_duplicates": analysis_bundle.get("exact_duplicate_rows", 0),
            "preamble_stripped": len(src_meta.get("stripped_preamble_lines") or []),
            "footer_stripped": len(src_meta.get("stripped_footer_lines") or []),
            "unit_conversions": [{"col": u.get("value_column"), "target": u.get("target_unit"), "converted": u.get("cells_converted")} for u in (analysis_bundle["cleaning"].get("unit_conversions") or [])],
            "censored": {k: v.get("n_censored") for k, v in (analysis_bundle.get("censored_summary") or {}).items()},
            "high_missing_blocked": analysis_bundle.get("high_missing_columns", []),
            "change_steps": [c.get("step") for c in (analysis_bundle["cleaning"].get("change_log") or [])],
        },
        "panel_metrics": panel_metrics,
        "verification": {
            "status": agg_verification["overall_status"],
            "passed": agg_verification["summary"]["passed"],
            "warnings": agg_verification["summary"]["warnings"],
            "hard_failed": agg_verification["summary"]["hard_failed"],
            "max_rel_err": agg_verification["summary"]["max_numerical_relative_error"],
            "defects": [str(d.get("check", "")) + ": " + str(d.get("detail", "")) for d in agg_verification.get("defects", [])][:5],
        },
        "contract_gate": {
            "strict_additional_properties_false": contract_audit.get("strict_additional_properties_false"),
            "unresolved_fields": unresolved,
            "schema_errors": schema_errs,
            "pending_expected_files": pending_files,
        },
        "reproduce_figure": str(out_dir / "reproduce_figure.py"),
        "result_json_bytes": res_path.stat().st_size,
        "next_action": next_action,
    }
    (work_dir / "render_summary.json").write_text(dumps_strict_json(summary_payload), encoding="utf-8")
    return summary_payload


def _load_json_arg(raw_arg: Optional[str]) -> Optional[Dict[str, Any]]:
    if not raw_arg:
        return None
    p = Path(raw_arg)
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else json.loads(raw_arg)


def main() -> None:
    argv = list(sys.argv[1:])
    subcmd: Optional[str] = None
    if argv and argv[0] in ("probe", "render"):
        subcmd = argv.pop(0)

    parser = argparse.ArgumentParser(description="Orthogonal scientific visualization probe & plan-driven renderer (`probe` -> author `viz_plan.json` -> `render`).")
    parser.add_argument("--input-dir", default="/input")
    parser.add_argument("--work", default="/app/work")
    parser.add_argument("--out", default="/app/output")
    parser.add_argument("--plan", default=None)
    parser.add_argument("--spec-patch", default=None)
    parser.add_argument("--extra-fields-json", default=None)
    parser.add_argument("--extra-files-json", default=None)
    parser.add_argument("--no-auto-retry-layout", action="store_true")
    args = parser.parse_args(argv)

    mode = subcmd or ("render" if args.plan else "probe")
    if mode == "probe":
        digest = probe_case(Path(args.input_dir), Path(args.work))
        print(json.dumps(sanitize_json(digest), ensure_ascii=False, separators=(",", ":"), allow_nan=False))
        return

    if not args.plan:
        raise SystemExit("ERROR: `render` requires `--plan <path/to/viz_plan.json>`. Run `probe` first and author a case-specific viz_plan.json.")
    plan_p = Path(args.plan)
    plan_arg: Dict[str, Any] | Path = plan_p if plan_p.exists() else json.loads(args.plan)
    summary = render_plan(
        Path(args.input_dir), Path(args.out), Path(args.work),
        plan=plan_arg, spec_patch=_load_json_arg(args.spec_patch),
        extra_fields=_load_json_arg(args.extra_fields_json), extra_files=_load_json_arg(args.extra_files_json),
        auto_retry_layout=not args.no_auto_retry_layout,
    )
    print(json.dumps(sanitize_json(summary), ensure_ascii=False, separators=(",", ":"), allow_nan=False))


if __name__ == "__main__":
    main()
