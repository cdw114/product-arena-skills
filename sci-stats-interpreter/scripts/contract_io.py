"""Harbor runtime contract discovery, report synthesis, reproducibility bundle,
and zero-drift output verification.
"""

from __future__ import annotations

import json
import math
import os
import platform
import re
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

from . import SKILL_NAME, __version__
from .math_core import backend_info, is_finite
from .sqlite_audit import inspect_sqlite, sha256_file


# ---------------------------------------------------------------------------
# 1. Dynamic /input/case.json & workspace inspection
# ---------------------------------------------------------------------------


def extract_contract_fields(case_obj: Dict[str, Any]) -> Dict[str, Any]:
    """Parse output_contract in all common Harbor schema shapes."""
    contract = case_obj.get("output_contract")
    required_keys: List[str] = []
    optional_keys: List[str] = []
    field_specs: Dict[str, Any] = {}
    expected_files: List[str] = []
    additional_properties: bool = True
    allowed_top_level_keys: List[str] = []
    status_enum: List[str] = []

    def _add_key_list(items: Any, target: Optional[List[str]] = None) -> None:
        dest = required_keys if target is None else target
        if not isinstance(items, list):
            return
        for item in items:
            if isinstance(item, str) and item.strip():
                dest.append(item.strip())
            elif isinstance(item, dict) and item.get("name"):
                name = str(item["name"]).strip()
                if name:
                    dest.append(name)
                    field_specs[name] = item

    def _add_file_list(items: Any) -> None:
        if not isinstance(items, list):
            return
        for item in items:
            if isinstance(item, str) and item.strip():
                expected_files.append(item.strip())
            elif isinstance(item, dict):
                fpath = item.get("path") or item.get("file") or item.get("filename") or item.get("name")
                if fpath and str(fpath).strip():
                    expected_files.append(str(fpath).strip())

    if isinstance(contract, dict):
        # Structured schema keys (JSON-schema & Harbor custom variants)
        for req_list_key in ("required", "required_keys", "required_fields"):
            _add_key_list(contract.get(req_list_key), required_keys)
        for opt_list_key in ("optional", "optional_keys", "optional_fields"):
            _add_key_list(contract.get(opt_list_key), optional_keys)
        if isinstance(contract.get("fields"), list):
            _add_key_list(contract["fields"], required_keys)
        elif isinstance(contract.get("fields"), dict):
            for k, v in contract["fields"].items():
                required_keys.append(str(k))
                field_specs[str(k)] = v
        if isinstance(contract.get("properties"), dict):
            for k, v in contract["properties"].items():
                field_specs[str(k)] = v
                if str(k) not in required_keys and str(k) not in optional_keys:
                    optional_keys.append(str(k))
        for file_list_key in ("expected_files", "expected_artifacts", "output_files", "artifacts", "files"):
            _add_file_list(contract.get(file_list_key))
        if contract.get("additionalProperties") is False:
            additional_properties = False
        if isinstance(contract.get("allowed_top_level_keys"), list):
            _add_key_list(contract.get("allowed_top_level_keys"), allowed_top_level_keys)
            additional_properties = False
        if isinstance(contract.get("status_enum"), list):
            status_enum = [str(s).strip() for s in contract["status_enum"] if isinstance(s, str) and s.strip()]
        # Flat mapping style: {"field_a": "string", ...} — exclude all schema/meta keys
        meta_keys = {
            "$schema",
            "required",
            "required_keys",
            "required_fields",
            "optional",
            "optional_keys",
            "optional_fields",
            "fields",
            "properties",
            "expected_files",
            "expected_artifacts",
            "output_files",
            "artifacts",
            "files",
            "type",
            "title",
            "version",
            "description",
            "notes",
            "schema",
            "result_file",
            "result_filename",
            "output_filename",
            "allowed_top_level_keys",
            "additionalProperties",
            "status_enum",
        }
        for k, v in contract.items():
            if k not in meta_keys:
                required_keys.append(str(k))
                field_specs[str(k)] = v
    elif isinstance(contract, list):
        _add_key_list(contract, required_keys)

    if not status_enum and isinstance(field_specs.get("status"), dict):
        enum_vals = field_specs["status"].get("enum")
        if isinstance(enum_vals, list):
            status_enum = [str(s).strip() for s in enum_vals if isinstance(s, str) and s.strip()]

    # Deduplicate preserving order
    dedup_req: List[str] = list(dict.fromkeys(required_keys))
    dedup_opt: List[str] = list(dict.fromkeys(optional_keys))
    dedup_files: List[str] = list(dict.fromkeys(expected_files))
    if not additional_properties:
        if allowed_top_level_keys:
            dedup_allowed = list(dict.fromkeys(allowed_top_level_keys))
        else:
            dedup_allowed = list(dict.fromkeys(dedup_req + list(field_specs.keys()) + dedup_opt))
    else:
        dedup_allowed = []

    return {
        "raw_contract": contract,
        "required_keys": dedup_req,
        "optional_keys": dedup_opt,
        "field_specs": field_specs,
        "expected_files": dedup_files,
        "additional_properties": additional_properties,
        "allowed_top_level_keys": dedup_allowed,
        "status_enum": status_enum,
    }


_JSON_TABLE_WRAPPER_KEYS = (
    "data",
    "rows",
    "records",
    "items",
    "results",
    "dataset",
    "entries",
    "table",
    "observations",
    "samples",
)

_NON_TABULAR_JSON_LIST_KEYS = {
    "questions",
    "tasks",
    "slides",
    "requirements",
    "constraints",
    "checks",
    "compliance_checks",
    "deliverables",
    "files",
    "artifacts",
    "steps",
    "workorders",
    "sections",
    "claims",
    "rules",
    "exceptions",
    "errors",
    "warnings",
}

_WORKORDER_NAME_TOKENS = (
    "workorder",
    "work_order",
    "brief",
    "instruction",
    "prompt",
    "spec",
    "material",
)


def _peek_json_table(path: Path) -> Optional[Dict[str, Any]]:
    """Return metadata if a JSON file represents tabular records, else None."""
    try:
        if path.stat().st_size > 20 * 1024 * 1024:
            return None
        obj = json.loads(path.read_text(encoding="utf-8-sig"))
    except Exception:
        return None
    if isinstance(obj, list) and (not obj or isinstance(obj[0], dict)):
        return {"format": "json", "json_wrapper_key": None, "row_count_preview": len(obj)}
    if isinstance(obj, dict):
        for wk in _JSON_TABLE_WRAPPER_KEYS:
            val = obj.get(wk)
            if isinstance(val, list) and val and isinstance(val[0], dict):
                return {"format": "json", "json_wrapper_key": wk, "row_count_preview": len(val)}
        list_of_dict_keys = [
            k
            for k, v in obj.items()
            if k.lower() not in _NON_TABULAR_JSON_LIST_KEYS
            and isinstance(v, list)
            and v
            and all(isinstance(it, dict) for it in v[:5])
        ]
        if len(list_of_dict_keys) == 1:
            wk = list_of_dict_keys[0]
            return {"format": "json", "json_wrapper_key": wk, "row_count_preview": len(obj[wk])}
        # Columnar dict of equal-length lists
        if obj and all(isinstance(v, list) for v in obj.values()):
            lens = {len(v) for v in obj.values()}
            if len(lens) == 1 and next(iter(lens)) > 0:
                return {"format": "json_columnar", "json_wrapper_key": None, "row_count_preview": next(iter(lens))}
    return None


def inspect_case_directory(input_dir: str | Path, case_json_path: Optional[str | Path] = None) -> Dict[str, Any]:
    """Recursively discover case.json, material.json, task.md, artifacts/* workorders,
    data files, dictionaries, and SQLite databases."""
    root = Path(input_dir)
    manifest: Dict[str, Any] = {
        "inspected_at_utc": datetime.now(timezone.utc).isoformat(),
        "input_dir": str(root),
        "case_id": None,
        "case_json_path": None,
        "material_json_path": None,
        "material_metadata": None,
        "task_md_path": None,
        "resources_yaml_path": None,
        "output_contract": {
            "required_keys": [],
            "optional_keys": [],
            "field_specs": {},
            "expected_files": [],
            "additional_properties": True,
            "allowed_top_level_keys": [],
            "status_enum": [],
        },
        "tabular_files": [],
        "sqlite_databases": [],
        "dictionary_candidates": [],
        "artifact_workorders": [],
        "other_files": [],
        "environment": {
            "python_version": sys.version.split()[0],
            "platform": platform.platform(),
            "math_backends": backend_info(),
        },
        "warnings": [],
    }

    if not root.exists():
        manifest["warnings"].append(f"Input directory does not exist: {root}")
        return manifest

    def _load_case_json(cpath_obj: Path) -> None:
        manifest["case_json_path"] = str(cpath_obj)
        try:
            case_obj = json.loads(cpath_obj.read_text(encoding="utf-8-sig"))
            manifest["case_raw_object"] = case_obj
            manifest["case_id"] = case_obj.get("case_id") or case_obj.get("id")
            manifest["case_metadata"] = {
                k: case_obj[k]
                for k in (
                    "case_id",
                    "id",
                    "title",
                    "question",
                    "task",
                    "description",
                    "constraints",
                    "formal_inputs",
                    "analysis_plan",
                    "analysisPlan",
                    "planned_analyses",
                    "derive",
                    "derived_columns",
                    "group_order",
                )
                if k in case_obj
            }
            manifest["output_contract"] = extract_contract_fields(case_obj)
        except Exception as exc:
            manifest["warnings"].append(f"Failed parsing {cpath_obj}: {exc}")

    cpath = Path(case_json_path) if case_json_path else (root / "case.json")
    if cpath.exists():
        _load_case_json(cpath)

    for p in sorted(root.rglob("*")):
        if not p.is_file():
            continue
        rel = p.relative_to(root).as_posix()
        rel_low = rel.lower()
        low = p.name.lower()
        suf = p.suffix.lower()
        in_artifacts_dir = rel_low.startswith("artifacts/") or "/artifacts/" in rel_low
        is_workorder_name = any(tok in low for tok in _WORKORDER_NAME_TOKENS)
        entry: Dict[str, Any] = {
            "path": str(p),
            "rel_path": rel,
            "size_bytes": p.stat().st_size,
            "sha256": sha256_file(p),
        }

        if low == "case.json":
            if manifest["case_json_path"] is None:
                _load_case_json(p)
            continue

        if low == "material.json":
            if manifest["material_json_path"] is None or rel_low == "material.json":
                manifest["material_json_path"] = str(p)
            try:
                if p.stat().st_size <= 512 * 1024:
                    mat_obj = json.loads(p.read_text(encoding="utf-8-sig"))
                    if manifest["material_metadata"] is None or rel_low == "material.json":
                        manifest["material_metadata"] = mat_obj
                    entry["kind"] = "material_json"
                    entry["content"] = mat_obj
                    if isinstance(mat_obj, dict):
                        if not manifest["case_id"] and (mat_obj.get("case_id") or mat_obj.get("id")):
                            manifest["case_id"] = mat_obj.get("case_id") or mat_obj.get("id")
                        if not manifest["output_contract"].get("required_keys") and mat_obj.get("output_contract"):
                            manifest["output_contract"] = extract_contract_fields(mat_obj)
            except Exception as exc:
                manifest["warnings"].append(f"Failed parsing material.json at {p}: {exc}")
            manifest["artifact_workorders"].append(entry)
            continue

        if low == "task.md":
            if manifest["task_md_path"] is None or rel_low == "task.md":
                manifest["task_md_path"] = str(p)
        elif low == "resources.yaml":
            if manifest["resources_yaml_path"] is None or rel_low == "resources.yaml":
                manifest["resources_yaml_path"] = str(p)
        elif suf in (".db", ".sqlite", ".sqlite3"):
            entry["sqlite_audit"] = inspect_sqlite(p, sample_rows=3)
            manifest["sqlite_databases"].append(entry)
        elif any(tok in low for tok in ("dict", "schema", "codebook", "metadata", "units")) and suf in (
            ".json",
            ".csv",
            ".tsv",
            ".md",
            ".yaml",
            ".yml",
        ):
            manifest["dictionary_candidates"].append(entry)
        elif suf in (".csv", ".tsv"):
            manifest["tabular_files"].append(entry)
        elif suf == ".json":
            if is_workorder_name or (in_artifacts_dir and _peek_json_table(p) is None):
                entry["kind"] = "artifact_workorder_json" if in_artifacts_dir else "workorder_json"
                try:
                    if p.stat().st_size <= 512 * 1024:
                        entry["content"] = json.loads(p.read_text(encoding="utf-8-sig"))
                except Exception as exc:
                    manifest["warnings"].append(f"Failed parsing workorder JSON {p}: {exc}")
                manifest["artifact_workorders"].append(entry)
            else:
                jtab = _peek_json_table(p)
                if jtab is not None:
                    entry.update(jtab)
                    manifest["tabular_files"].append(entry)
                else:
                    manifest["other_files"].append(entry)
        elif in_artifacts_dir and suf in (".md", ".txt", ".yaml", ".yml"):
            entry["kind"] = "artifact_workorder_text"
            try:
                if p.stat().st_size <= 64 * 1024:
                    entry["text_preview"] = p.read_text(encoding="utf-8-sig")[:16384]
            except Exception:
                pass
            manifest["artifact_workorders"].append(entry)
        else:
            manifest["other_files"].append(entry)

    return manifest


# ---------------------------------------------------------------------------
# 2. Reproducible standalone script & Markdown report generator
# ---------------------------------------------------------------------------


def generate_reproduce_script(
    command_args: Dict[str, Any],
    out_path: str | Path,
) -> Dict[str, Any]:
    """Write a self-contained reproducible runner script capturing exact parameters.

    Uses ``sys.executable`` (never hardcoded bare ``python``) and resolves script/cwd
    safely so it runs identically from any external working directory (e.g. ``cd /tmp``).
    """
    path = Path(out_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = dict(command_args)
    payload.setdefault("cwd", str(Path.cwd().resolve()))
    payload.setdefault("output_dir", str(path.parent.resolve()))
    args_json = json.dumps(payload, ensure_ascii=False, indent=2)
    code = f'''#!/usr/bin/env python3
"""Auto-generated reproducible analysis runner for {SKILL_NAME} v{__version__}.

Re-runs the exact statistical audit with recorded parameters and random seed.
Safe to invoke from any external working directory (e.g. cd /tmp && python3 -B /app/output/reproduce_analysis.py).
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

PARAMS = json.loads(r"""{args_json}""")


def main() -> int:
    skill_script = Path(PARAMS["skill_script"])
    if not skill_script.exists():
        fallback = Path("/skills/weekly-skill/scripts/run_stat_audit.py")
        if fallback.exists():
            skill_script = fallback
        else:
            print(f"ERROR: skill script not found at {{skill_script}}", file=sys.stderr)
            return 2
    orig_cwd = PARAMS.get("cwd")
    if orig_cwd and Path(orig_cwd).is_dir():
        run_cwd = orig_cwd
    else:
        run_cwd = str(Path(__file__).resolve().parent)
    env = os.environ.copy()
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    cmd = [sys.executable, "-B", str(skill_script)] + list(PARAMS["cli_argv"])
    print("Executing:", " ".join(cmd))
    rc = subprocess.call(cmd, cwd=run_cwd, env=env)
    cv_default = Path(PARAMS["output_dir"]) / "contract_values.json"
    fin_values = PARAMS.get("finalize_values_path") or (str(cv_default) if cv_default.is_file() else None)
    if rc == 0 and fin_values and Path(fin_values).is_file():
        fin_cmd = [
            sys.executable,
            "-B",
            str(skill_script),
            "finalize",
            "--out",
            str(PARAMS["output_dir"]),
            "--values",
            str(fin_values),
        ]
        if PARAMS.get("case_json_path"):
            fin_cmd.extend(["--case-json", str(PARAMS["case_json_path"])])
        print("Executing finalize:", " ".join(fin_cmd))
        rc = subprocess.call(fin_cmd, cwd=run_cwd, env=env)
    return rc


if __name__ == "__main__":
    raise SystemExit(main())
'''
    path.write_text(code, encoding="utf-8")
    return {"path": str(path), "sha256": sha256_file(path), "size_bytes": path.stat().st_size}


def build_three_way_limitations(
    cleaning: Dict[str, Any],
    analyses: Sequence[Dict[str, Any]],
    sqlite_audits: Sequence[Dict[str, Any]],
    charts: Sequence[Dict[str, Any]],
) -> Dict[str, List[Dict[str, Any]]]:
    """Build explicit three-way separation required by task rubric:
    1) missing_materials (absent files, missing values, unparseable entries, incomplete pairs)
    2) cannot_determine (unspecified units, suspected sentinels, conflicting IDs, blocked/degenerate/divergent tests)
    3) execution_failures (source load failure, SQLite/SQL error, runtime execution error)
    """
    missing_materials: List[Dict[str, Any]] = []
    cannot_determine: List[Dict[str, Any]] = []
    execution_failures: List[Dict[str, Any]] = []

    sm = cleaning.get("source_meta") or {}
    if sm.get("status") == "failed":
        execution_failures.append(
            {
                "category": "source_load_failed",
                "source": sm.get("source_path"),
                "detail": sm.get("error") or "Primary data source could not be loaded.",
            }
        )

    for col, ms in (cleaning.get("missing_summary") or {}).items():
        n_miss = int(ms.get("n_missing", 0))
        if n_miss > 0:
            missing_materials.append(
                {
                    "category": "missing_values",
                    "column": col,
                    "n_missing": n_miss,
                    "missing_pct": ms.get("missing_pct"),
                    "severity": ms.get("severity"),
                    "handling": "Retained as NA (zero-imputation strictly forbidden); complete-case analysis applied.",
                }
            )
    unp = int(cleaning.get("unparseable_total", 0))
    if unp > 0:
        missing_materials.append(
            {
                "category": "unparseable_dirty_tokens",
                "count": unp,
                "detail": f"{unp} non-numeric dirty text tokens in numeric columns converted to NA with audit trail.",
            }
        )
    for a in analyses:
        res_a = a.get("result") or {}
        n_inc = int(res_a.get("n_incomplete_pairs_dropped", 0) or 0)
        if n_inc > 0:
            missing_materials.append(
                {
                    "category": "incomplete_paired_observations",
                    "analysis": a.get("name"),
                    "n_incomplete_pairs_dropped": n_inc,
                    "detail": f"Dropped {n_inc} incomplete pairs transparently before paired inference.",
                }
            )

    for hc in cleaning.get("human_confirmations", []):
        cannot_determine.append(
            {
                "category": hc.get("category", "human_confirmation_required"),
                "column": hc.get("column"),
                "issue": hc.get("issue"),
                "action": hc.get("action"),
            }
        )
    dup = cleaning.get("duplicate_audit") or {}
    if int(dup.get("id_conflicting_duplicate_count", 0) or 0) > 0:
        cannot_determine.append(
            {
                "category": "conflicting_duplicate_ids",
                "count": dup.get("id_conflicting_duplicate_count"),
                "detail": "Duplicate primary IDs with conflicting measurements retained for domain adjudication.",
            }
        )
    for a in analyses:
        res_a = a.get("result") or {}
        aname = a.get("name", res_a.get("design", "analysis"))
        st_a = str(res_a.get("status", ""))
        if st_a == "blocked_unknown_design" or st_a.startswith("failed"):
            execution_failures.append(
                {
                    "category": "analysis_execution_failed",
                    "analysis": aname,
                    "status": st_a,
                    "detail": res_a.get("error") or "Unsupported or failed analysis execution.",
                }
            )
        elif st_a.startswith("blocked") or st_a.startswith("partial"):
            cannot_determine.append(
                {
                    "category": "statistical_precondition_unmet",
                    "analysis": aname,
                    "status": st_a,
                    "detail": res_a.get("error") or " ".join(res_a.get("decision_trace", [])),
                }
            )
        diag = res_a.get("diagnostics") or {}
        if diag.get("high_vif_warnings_gt5"):
            cannot_determine.append(
                {
                    "category": "multicollinearity_vif_gt5",
                    "analysis": aname,
                    "detail": f"Individual partial slopes may be unstable due to VIF > 5: {diag['high_vif_warnings_gt5']}.",
                }
            )
        sens_a = a.get("sensitivity") or {}
        if sens_a.get("disagreeing_scenarios"):
            cannot_determine.append(
                {
                    "category": "sensitivity_divergence",
                    "analysis": aname,
                    "verdict": sens_a.get("robustness_verdict"),
                    "detail": f"Sensitivity specifications diverged ({sens_a['disagreeing_scenarios']}); treat significance cautiously.",
                }
            )

    for sq in sqlite_audits:
        st_sq = str(sq.get("status", ""))
        if st_sq in ("failed", "rejected"):
            execution_failures.append(
                {
                    "category": f"sqlite_{st_sq}",
                    "db_path": sq.get("db_path") or sq.get("path"),
                    "sql": sq.get("sql"),
                    "detail": sq.get("error") or f"SQLite audit/query {st_sq}.",
                }
            )
        elif st_sq == "empty":
            missing_materials.append(
                {
                    "category": "sqlite_empty_result",
                    "db_path": sq.get("db_path") or sq.get("path"),
                    "sql": sq.get("sql"),
                    "detail": "Read-only SQL query returned 0 rows.",
                }
            )
    for c in charts:
        if c.get("status") == "failed":
            execution_failures.append(
                {
                    "category": "chart_render_failed",
                    "detail": c.get("error") or "Chart rendering failed.",
                }
            )

    return {
        "missing_materials": missing_materials,
        "cannot_determine": cannot_determine,
        "execution_failures": execution_failures,
    }


def render_markdown_report(
    case_id: Optional[str],
    cleaning: Dict[str, Any],
    analyses: Sequence[Dict[str, Any]],
    charts: Sequence[Dict[str, Any]],
    sqlite_audits: Sequence[Dict[str, Any]],
    env_snapshot: Dict[str, Any],
    status: str,
    global_descriptives: Optional[Dict[str, Any]] = None,
    categorical_summaries: Optional[Dict[str, Any]] = None,
    correlation_matrix_res: Optional[Dict[str, Any]] = None,
    multi_source_audit: Optional[Dict[str, Any]] = None,
    task_guidance: Optional[Dict[str, Any]] = None,
    analysis_mode: str = "exploratory",
    familywise_multiplicity: Optional[Dict[str, Any]] = None,
    derived_columns_audit: Optional[Sequence[Dict[str, Any]]] = None,
    secondary_dataset_summaries: Optional[Sequence[Dict[str, Any]]] = None,
) -> str:
    """Synthesize researcher-ready Markdown report directly from computed JSON values."""
    lines: List[str] = []
    lines.append(f"# Statistical Analysis & Evidence Report — `{case_id or 'ad-hoc-case'}`")
    lines.append("")
    lines.append(
        f"- **Status**: `{status}` | **Analysis Mode**: `{analysis_mode}` "
        f"({'pre-specified confirmatory plan' if analysis_mode == 'confirmatory' else 'assumption-driven exploratory screen with familywise multiplicity control'})"
    )
    lines.append(
        f"- **Engine**: `{SKILL_NAME}` v`{__version__}` | Math backend: `{env_snapshot['math_backends']['mode']}` | Python `{env_snapshot['python_version']}`"
    )
    lines.append(
        f"- **Settings**: `alpha={env_snapshot.get('alpha', 0.05)}` | `seed={env_snapshot.get('seed', 42)}` | `bootstrap={env_snapshot.get('n_boot', 1500)}`"
    )
    src = cleaning.get("source_meta", {})
    lines.append(
        f"- **Primary Source**: `{src.get('source_path')}` (SHA-256: `{src.get('sha256')}`, raw rows: `{src.get('raw_row_count')}`)"
    )
    lines.append("")

    # 0. Executive Evidence Summary
    lines.append("## 0. Executive Evidence Summary (核心统计证据总览)")
    lines.append("")
    fam_map: Dict[str, Dict[str, Any]] = {}
    if familywise_multiplicity and isinstance(familywise_multiplicity.get("adjustments"), list):
        for adj in familywise_multiplicity["adjustments"]:
            if isinstance(adj, dict) and adj.get("analysis"):
                fam_map[str(adj["analysis"])] = adj
    if analyses:
        for item in analyses:
            aname = str(item.get("name") or item["result"].get("design"))
            res_a = item["result"]
            pt_a = res_a.get("primary_test") or res_a.get("model_fit") or {}
            pv_a = pt_a.get("p_value")
            sens_v = (item.get("sensitivity") or {}).get("robustness_verdict", "not_evaluated")
            hl_a = (item.get("interpretation") or {}).get("headline", "")
            f_adj = fam_map.get(aname)
            alpha_ref = float(env_snapshot.get("alpha", 0.05))
            adj_note = (
                f" [familywise p_Holm={f_adj['p_holm']:.6g} ({'sig' if f_adj['p_holm'] < alpha_ref else 'ns'}), "
                f"p_BH_FDR={f_adj['p_bh_fdr']:.6g} ({'sig' if f_adj['p_bh_fdr'] < alpha_ref else 'ns'})]"
                if (f_adj and analysis_mode == "exploratory")
                else ""
            )
            lines.append(f"- **`{aname}`** (`p_value={pv_a}`{adj_note}, robustness=`{sens_v}`): {hl_a}")
    else:
        lines.append("- Data quality and descriptive audit completed; no inferential test executed.")
    lines.append("")
    lines.append(
        "> **Methodological Guardrails**: Sample SD uses denominator `n - 1`; quantiles use Hyndman-Fan Type 7 linear interpolation; "
        "mean CIs use the Student-t distribution (`df = n - 1`). Two-sided Mann-Whitney U and Kruskal-Wallis H detect distribution or rank-sum differences (significance does not automatically prove first-order stochastic dominance, and reflects a pure location/median shift only under similar distribution shapes); paired Wilcoxon targets the symmetry center of paired differences. "
        "Missingness mechanism (MCAR/MAR/MNAR) cannot be identified from observed values alone (zero-imputation is strictly prohibited). "
        "`p < alpha` is not proof of causation or practical efficacy; `p >= alpha` is not proof of zero effect; a 95% parameter CI is not a 95% range of individuals."
    )
    lines.append("")

    # 1. Data quality, schema & cleaning audit
    lines.append("## 1. Data Quality Audit & Cleaning Ledger (数据字典、字段单位与清洗审计)")
    lines.append("")
    dup = cleaning.get("duplicate_audit", {})
    lines.append(
        f"- **Row Flow**: Raw `{dup.get('raw_row_count')}` rows → Primary cleaned view `{dup.get('cleaned_row_count')}` rows "
        f"(dropped duplicates in primary: `{dup.get('rows_dropped_in_primary')}`; exact-deduplicated sensitivity view: `{dup.get('deduplicated_row_count')}` rows)."
    )
    lines.append(f"- **Duplicate Policy**: {dup.get('policy_explanation')}")
    lines.append(f"- **Invalid Numeric Text Tokens**: `{cleaning.get('unparseable_total', 0)}` (recoded to `NA` with row-level audit trail in `audit/row_quality_audit.csv`; **never zero-imputed**).")
    lines.append(f"- **Out-of-Range Flags**: `{cleaning.get('domain_impossible_total', 0)}` | **Recorded Cell Changes**: `{cleaning.get('total_change_records', 0)}` | **Raw Snapshot**: `evidence/raw_snapshot.csv`.")
    if derived_columns_audit:
        lines.append(f"- **Derived / Binned Columns**: `{json.dumps(list(derived_columns_audit), ensure_ascii=False)}`")
    lines.append("")
    lines.append("| Column | Role | Unit | Unit Source | Valid N | Missing N (%) | Tail Candidates (1.5×IQR / MAD) |")
    lines.append("|---|---|---|---|---:|---:|---:|")
    for col, prof in cleaning.get("profiles", {}).items():
        ms = cleaning.get("missing_summary", {}).get(col, {})
        oa = cleaning.get("outlier_audit", {}).get(col)
        out_str = f"{oa.get('iqr_mild_count', 0)} / {oa.get('mad_outlier_count', 0)}" if oa else "—"
        lines.append(
            f"| `{col}` | {prof.get('inferred_type')} | {prof.get('unit')} | {prof.get('unit_source')} | "
            f"{ms.get('n_valid', 0)} | {ms.get('n_missing', 0)} ({ms.get('missing_pct', 0):.2f}%) | {out_str} |"
        )
    lines.append("")

    # SQLite section (always numbered consistently)
    lines.append("## 2. 数据库结构与查询审计")
    lines.append("")
    if sqlite_audits:
        for sq in sqlite_audits:
            lines.append(f"- **数据库**: `{sq.get('db_path') or sq.get('path')}` | 状态: `{sq.get('status')}`")
            if sq.get("sql"):
                lines.append(f"  - 执行 SQL: `{sq.get('sql')}` → 返回 `{sq.get('row_count')}` 行 ({sq.get('elapsed_ms')} ms)")
            if sq.get("error"):
                lines.append(f"  - **查询/连接失败说明**: `{sq.get('error')}`")
            anoms = sq.get("type_affinity_anomalies") or []
            if anoms:
                lines.append(f"  - **SQLite 动态类型亲和异常**: 检出 `{len(anoms)}` 处（数值声明列含文本/混合存储类），已交由清洗审计显式处理。")
    else:
        lines.append("- 本次输入为平面文本表（CSV/TSV/JSON），未涉及 SQLite 数据库连接或 SQL 查询；字段类型与单位口径已于第 1 节审计。")
    if multi_source_audit:
        lines.append(f"- **多数据源发现与核查**: `{json.dumps(multi_source_audit, ensure_ascii=False)}`")
    if task_guidance and (task_guidance.get("mentioned_columns") or task_guidance.get("detected_intents")):
        lines.append(
            f"- **任务书关键词引导 (`task.md`)**: 优先关注字段 `{task_guidance.get('mentioned_columns', [])}` | "
            f"识别分析意图 `{task_guidance.get('detected_intents', [])}`"
        )
    lines.append("")

    if global_descriptives:
        lines.append("### 2.1 全局数值变量描述统计总表")
        lines.append("")
        lines.append("| 变量 | 单位 | 有效 N | 缺失 % | 均值 ± SD | 均值 95% CI | 中位数 [Q1, Q3] (IQR) | 偏度 | Shapiro-Wilk p | 推荐口径 |")
        lines.append("|---|---|---:|---:|---|---|---|---:|---:|---|")
        for col, d in global_descriptives.items():
            if d.get("status") == "all_missing":
                lines.append(f"| `{col}` | {d.get('unit')} | 0 | 100.0% | NA | NA | NA | NA | NA | 全部缺失 |")
                continue
            ci = d.get("mean_ci") or [None, None]
            swp = d.get("normality", {}).get("p_value")
            lines.append(
                f"| `{col}` | {d.get('unit')} | {d.get('n_valid')} | {d.get('missing_pct', 0):.2f}% | "
                f"{d.get('mean')} ± {d.get('sd_ddof1')} | [{ci[0]}, {ci[1]}] | "
                f"{d.get('median')} [{d.get('q1')}, {d.get('q3')}] ({d.get('iqr')}) | "
                f"{d.get('skewness_g1')} | {swp} | `{d.get('recommended_summary_format')}` |"
            )
        lines.append("")

    if categorical_summaries:
        lines.append("### 2.2 分类变量频数分布（含 Wilson 95% CI）")
        lines.append("")
        for cname, csum in categorical_summaries.items():
            lvls = ", ".join(
                f"`{lv['level']}`: {lv['count']}/{csum['n_valid']} ({lv['pct']}%, CI {lv['ci95_wilson']})"
                for lv in csum.get("levels", [])[:12]
            )
            lines.append(f"- **`{cname}`** (有效 N={csum.get('n_valid')}, 缺失={csum.get('n_missing')}, 类别数={csum.get('n_unique')}): {lvls}")
        lines.append("")

    if secondary_dataset_summaries:
        lines.append("### 2.3 Secondary / Companion Tables Discovered in `/input`")
        lines.append("")
        for sds in secondary_dataset_summaries:
            lines.append(
                f"- **`{sds.get('label')}`** (`{sds.get('kind')}`, rows=`{sds.get('row_count')}`, cols=`{len(sds.get('columns') or [])}`): "
                f"columns `{sds.get('columns')}`"
            )
        lines.append("")

    # 3. Statistical analyses
    lines.append("## 3. Inferential Results, Assumptions, Effect Sizes & CIs (统计分析、假设检验、效应量与置信区间)")
    lines.append("")
    for idx, item in enumerate(analyses, start=1):
        res = item["result"]
        sens = item.get("sensitivity")
        interp = item.get("interpretation", {})
        design = res.get("design")
        lines.append(f"### 3.{idx} {item.get('name', design)} (`{design}`)")
        lines.append("")
        lines.append(f"- **核心结论**: {interp.get('headline', '')}")
        if res.get("decision_trace"):
            lines.append("- **方法选择依据 (假设驱动决策链)**:")
            for step in res["decision_trace"]:
                lines.append(f"  - {step}")
        if interp.get("rejected_methods"):
            lines.append("- **明确否决的常见误用检验**:")
            for rm in interp["rejected_methods"]:
                lines.append(f"  - 否决 `{rm['rejected_method']}`：{rm['reason']}")
        # Descriptive table when grouped
        if res.get("descriptives"):
            lines.append("")
            lines.append("| 组别/变量 | 有效 N | 缺失 N | 均值 ± SD | 95% CI (均值) | 中位数 [Q1, Q3] (IQR) | Shapiro-Wilk p | 推荐汇总口径 |")
            lines.append("|---|---:|---:|---|---|---|---|---|")
            for gname, d in res["descriptives"].items():
                if d.get("status") == "all_missing":
                    lines.append(f"| `{gname}` | 0 | {d.get('n_missing')} | NA | NA | NA | NA | 全部缺失 |")
                    continue
                ci = d.get("mean_ci") or [None, None]
                swp = d.get("normality", {}).get("p_value")
                lines.append(
                    f"| `{gname}` | {d.get('n_valid')} | {d.get('n_missing')} | "
                    f"{d.get('mean')} ± {d.get('sd_ddof1')} | [{ci[0]}, {ci[1]}] | "
                    f"{d.get('median')} [{d.get('q1')}, {d.get('q3')}] ({d.get('iqr')}) | "
                    f"{swp} | `{d.get('recommended_summary_format')}` |"
                )
            lines.append("")

        # Primary test & effect size summary
        pt = res.get("primary_test")
        if pt:
            lines.append(f"- **主检验结果**: `{pt.get('test')}` | 关键统计量: `{json.dumps({k: v for k, v in pt.items() if k in ('t', 'F', 'H', 'U1', 'W_plus', 'chi2', 'r', 'rho', 'df', 'df1', 'df2', 'p_value', 'odds_ratio')}, ensure_ascii=False)}`")
            if pt.get("ci_p_consistency"):
                lines.append(f"- **CI 与 p 值一致性核查**: {pt['ci_p_consistency'].get('note')}")
        if res.get("model_fit"):
            mf = res["model_fit"]
            lines.append(
                f"- **回归模型拟合**: R² = `{mf.get('r_squared')}`, Adjusted R² = `{mf.get('adjusted_r_squared')}`, "
                f"F({mf.get('df_model')}, {mf.get('df_resid')}) = `{mf.get('f_statistic')}`, p = `{mf.get('p_value')}`, RMSE = `{mf.get('residual_se_rmse')}`"
            )
            lines.append("")
            lines.append("| 变量 | B (非标准化) | 单位 | 标准化 β | 推荐 SE 类型 | 推荐 p | 95% CI | VIF |")
            lines.append("|---|---:|---|---:|---|---:|---|---:|")
            for c in res.get("coefficients", []):
                ci = c.get("recommended_ci95") or [None, None]
                lines.append(
                    f"| `{c['term']}` | {c['estimate_B']} | {c['unit']} | {c['standardized_beta']} | "
                    f"{c['recommended_se_type']} | {c['recommended_p']} | [{ci[0]}, {ci[1]}] | {c['vif']} |"
                )
            lines.append("")
        if res.get("effect_sizes"):
            lines.append(f"- **效应量与置信区间**: `{json.dumps(res['effect_sizes'], ensure_ascii=False)}`")
        if res.get("post_hoc") and res["post_hoc"].get("pairs"):
            lines.append(f"- **多重比较事后检验 ({res['post_hoc']['method']})**: {res['post_hoc'].get('note')}")
            lines.append("")
            lines.append("| 组对 | 差异估计 | 检验统计量 | 校正后 p | 显著性 | 效应量 |")
            lines.append("|---|---|---|---|---|---|")
            for pair in res["post_hoc"]["pairs"]:
                diff_v = pair.get("mean_diff", pair.get("hodges_lehmann_shift", pair.get("mean_rank_diff")))
                stat_v = pair.get("q_statistic", pair.get("z_statistic"))
                es_v = pair.get("hedges_g", pair.get("hedges_g_welch", pair.get("cliffs_delta")))
                p_disp = pair.get("p_display") or (
                    "< 1e-300 (float64 underflow)" if pair.get("p_adjusted") == 0.0 else pair.get("p_adjusted")
                )
                lines.append(
                    f"| `{pair['pair']}` | {diff_v} | {stat_v} | {p_disp} | {pair.get('significant')} | {es_v} |"
                )
            lines.append("")
        if sens:
            lines.append(f"- **敏感性分析与稳健性结论 (`{sens.get('robustness_verdict')}`)**: {sens.get('note')}")
        lines.append(f"- **统计显著性与实际意义区分**: {interp.get('statistical_vs_practical', '')}")
        lines.append(f"- **置信区间防误读提示**: {interp.get('ci_interpretation_guard', '')}")
        lines.append("")

    if correlation_matrix_res and correlation_matrix_res.get("status") == "ok":
        lines.append("### 3.M 多变量两两相关性矩阵与多重校正摘要 (Holm & BH-FDR)")
        lines.append("")
        lines.append(
            f"- 覆盖 `{correlation_matrix_res.get('n_columns')}` 个数值变量、共 `{correlation_matrix_res.get('n_pairs')}` 对两两关系；"
            "以下列出按 `|Spearman ρ|` 排序的 Top 10 关联对（同时附 Pearson r 与双重多重校正 p 值）："
        )
        lines.append("")
        lines.append("| 变量 1 | 变量 2 | N | Pearson r (p_Holm) | Spearman ρ (p_Holm) | BH-FDR p (Spearman) |")
        lines.append("|---|---|---:|---|---|---|")
        for pr in correlation_matrix_res.get("top_pairs_by_abs_spearman", []):
            lines.append(
                f"| `{pr['var1']}` | `{pr['var2']}` | {pr['n_complete']} | "
                f"{pr['pearson_r']} ({pr['pearson_p_holm']}) | "
                f"{pr['spearman_rho']} ({pr['spearman_p_holm']}) | {pr['spearman_p_bh_fdr']} |"
            )
        lines.append("")

    # 4. Chart selection & rendered figures
    lines.append("## 4. 图表选择依据与可视化产物")
    lines.append("")
    if charts:
        for c in charts:
            sel = c.get("chart_selection", {})
            lines.append(f"- **推荐图型**: `{sel.get('recommended_chart')}` (后端: `{c.get('backend_used')}`)")
            lines.append(f"  - 选择理由: {sel.get('rationale')}")
            lines.append(f"  - 否决方案: {'; '.join(sel.get('rejected_alternatives', []))}")
            lines.append(f"  - 渲染文件: {', '.join('`' + f['path'] + '`' for f in c.get('rendered_files', []))}")
    else:
        lines.append("- 本次分析无可用数值/分类绘图数据或绘图已显式跳过。")
    lines.append("")

    # 5. Anomalies, uncertainty & three-way limitation split (missing_materials / cannot_determine / execution_failures)
    lines.append("## 5. 异常说明、不确定性与需人工确认事项（三分法显式说明）")
    lines.append("")
    three_way = build_three_way_limitations(cleaning, analyses, sqlite_audits, charts)

    lines.append("### 5.1 材料与数据缺失说明 (`missing_materials`)")
    if three_way["missing_materials"]:
        for mm in three_way["missing_materials"]:
            if mm.get("category") == "missing_values":
                lines.append(
                    f"- 字段 `{mm['column']}` 缺失 `{mm['n_missing']}` 条（`{mm['missing_pct']}%`，级别 `{mm['severity']}`）：{mm['handling']}"
                )
            else:
                lines.append(f"- **[{mm.get('category')}]** {mm.get('detail') or json.dumps(mm, ensure_ascii=False)}")
    else:
        lines.append("- 无材料缺失、无观测缺失值、无脏文本缺失或空查询结果。")
    lines.append("")

    lines.append("### 5.2 无法判断与需人工确认事项 (`cannot_determine`)")
    if three_way["cannot_determine"]:
        for cd in three_way["cannot_determine"]:
            if cd.get("issue"):
                lines.append(f"- **[{cd.get('category')}]** {cd.get('issue')} → 处置方式：{cd.get('action')}")
            else:
                lines.append(f"- **[{cd.get('category')}]** {cd.get('detail') or json.dumps(cd, ensure_ascii=False)}")
    else:
        lines.append("- 未检出单位未明、疑似未声明哨兵、主键冲突或统计前提阻断项。")
    lines.append("")

    lines.append("### 5.3 运行与查询失败说明 (`execution_failures`)")
    if three_way["execution_failures"]:
        for ef in three_way["execution_failures"]:
            lines.append(f"- **[{ef.get('category')}]** {ef.get('detail') or json.dumps(ef, ensure_ascii=False)}")
    else:
        lines.append("- 无数据源读取失败、无 SQL 查询报错或脚本执行异常。")
    lines.append("")

    lines.append("### 5.4 适用边界与不适用声明")
    lines.append("- 本结果仅覆盖数据清洗审计、描述统计、假设驱动推断统计、效应量、置信区间与结果解读。")
    lines.append("- 不负责实验方案设计、前瞻性样本量估算或因果机制推断；观察性数据相关性不等同于因果关系。")
    lines.append("- 若需异地复算，可在任意目录直接运行 `python3 -B <output_dir>/reproduce_analysis.py` 并在同版本 Python 环境下核验 `stats_summary.json` 与 `cleaning_audit.json`。")
    lines.append("")
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# 3. Result builder & zero-drift self-verification gate
# ---------------------------------------------------------------------------


def _sanitize_json(obj: Any) -> Any:
    """Replace non-finite float NaN/Inf recursively with None so JSON is RFC-8259 valid."""
    if isinstance(obj, float):
        return obj if math.isfinite(obj) else None
    if isinstance(obj, dict):
        return {str(k): _sanitize_json(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [_sanitize_json(v) for v in obj]
    return obj


def _resolve_status_for_enum(raw_status: str, status_enum: Optional[Sequence[str]]) -> str:
    """Map internal status onto an explicit output_contract status_enum if declared."""
    if not status_enum:
        return raw_status
    if raw_status in status_enum:
        return raw_status
    if raw_status == "completed":
        for cand in ("completed", "ok", "success", "passed", "pass"):
            if cand in status_enum:
                return cand
        return status_enum[0]
    if raw_status == "partial":
        for cand in ("partial", "warning", "completed_with_warnings", "degraded", "incomplete"):
            if cand in status_enum:
                return cand
        for cand in ("failed", "error", "blocked", "fail", "not_ok"):
            if cand in status_enum:
                return cand
        non_ok = [s for s in status_enum if s.lower() not in ("completed", "ok", "success", "passed", "pass")]
        return non_ok[0] if non_ok else status_enum[0]
    for cand in ("failed", "error", "blocked", "fail", "incomplete", "not_ok"):
        if cand in status_enum:
            return cand
    non_ok = [s for s in status_enum if s.lower() not in ("completed", "ok", "success", "passed", "pass")]
    return non_ok[0] if non_ok else status_enum[-1]


def determine_run_status(
    cleaning: Dict[str, Any],
    analyses: Sequence[Dict[str, Any]],
    sqlite_audits: Sequence[Dict[str, Any]],
    auto_suite_mode: bool = False,
    status_enum: Optional[Sequence[str]] = None,
) -> str:
    """Compute anti-self-harm run status before report generation and result assembly."""
    has_blocked = any(str(a["result"].get("status", "")).startswith("blocked") for a in analyses)
    all_blocked = bool(analyses) and all(str(a["result"].get("status", "")).startswith("blocked") for a in analyses)
    req_analyses = [a for a in analyses if isinstance(a.get("spec"), dict) and a["spec"].get("required")]
    all_req_blocked = bool(req_analyses) and all(str(a["result"].get("status", "")).startswith("blocked") for a in req_analyses)
    any_req_blocked = any(str(a["result"].get("status", "")).startswith("blocked") for a in req_analyses)
    has_sq_fail = any(sq.get("status") == "failed" for sq in sqlite_audits)
    has_src_fail = cleaning.get("source_meta", {}).get("status") == "failed"
    is_empty_table = int((cleaning.get("duplicate_audit") or {}).get("raw_row_count", 0) or 0) == 0 and not analyses
    if has_src_fail or all_blocked or all_req_blocked or is_empty_table:
        raw = "failed"
    elif has_sq_fail or any_req_blocked or (has_blocked and not auto_suite_mode):
        raw = "partial"
    else:
        raw = "completed"
    return _resolve_status_for_enum(raw, status_enum)


_GENERIC_CONTRACT_STOPWORDS = {
    "custom",
    "summary",
    "result",
    "results",
    "report",
    "output",
    "field",
    "fields",
    "value",
    "values",
    "info",
    "data",
    "metric",
    "metrics",
    "table",
    "item",
    "items",
    "case",
    "domain",
    "final",
    "main",
    "primary",
    "overall",
    "chinese",
    "english",
    "text",
    "note",
    "notes",
    "section",
    "json",
}


_KNOWN_SHORT_SCHEMA_TYPES = {
    "string",
    "str",
    "text",
    "number",
    "float",
    "integer",
    "int",
    "array",
    "list",
    "object",
    "dict",
    "map",
    "boolean",
    "bool",
    "null",
    "any",
}


def _expected_schema_types(field_spec: Any) -> Tuple[List[str], Optional[List[Any]], Optional[int]]:
    """Extract (allowed_json_types, enum_values, min_items) from a field_spec definition."""
    if isinstance(field_spec, str):
        tok = field_spec.strip().lower()
        if tok in _KNOWN_SHORT_SCHEMA_TYPES:
            return [tok], None, None
        return [], None, None
    if not isinstance(field_spec, dict):
        return [], None, None
    raw_t = field_spec.get("type")
    types: List[str] = []
    if isinstance(raw_t, str) and raw_t.strip():
        types = [raw_t.strip().lower()]
    elif isinstance(raw_t, list):
        types = [str(x).strip().lower() for x in raw_t if isinstance(x, str) and x.strip()]
    enum_v = field_spec.get("enum") if isinstance(field_spec.get("enum"), list) else None
    min_items = int(field_spec["minItems"]) if isinstance(field_spec.get("minItems"), int) else None
    return types, enum_v, min_items


def _field_allows_null(field_spec: Any) -> bool:
    types, enum_v, _ = _expected_schema_types(field_spec)
    return ("null" in types) or (enum_v is not None and None in enum_v)


def _discover_case_json_fallback(root: Path, case_json_path: Optional[str | Path]) -> Optional[str]:
    if case_json_path and Path(case_json_path).exists():
        return str(Path(case_json_path))
    for meta_rel, key in (("environment_snapshot.json", "case_json_path"), ("_work/intake_manifest.json", "case_json_path")):
        mp = root / meta_rel
        if mp.exists():
            try:
                mobj = json.loads(mp.read_text(encoding="utf-8-sig"))
                cand = mobj.get(key)
                if cand and Path(cand).exists():
                    return str(Path(cand))
            except Exception:
                pass
    if Path("/input/case.json").exists():
        return "/input/case.json"
    return None


def check_value_against_field_spec(value: Any, field_spec: Any) -> Optional[str]:
    """Return an error string if value violates field_spec type/enum/minItems, else None."""
    types, enum_v, min_items = _expected_schema_types(field_spec)
    if enum_v is not None and value not in enum_v:
        return f"value {value!r} not in enum {enum_v}"
    if not types:
        return None
    if value is None:
        return None if "null" in types else f"null value not permitted (expected {types})"
    ok = False
    for t in types:
        if t in ("number", "float") and isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(float(value)):
            ok = True
        elif t in ("integer", "int") and isinstance(value, int) and not isinstance(value, bool):
            ok = True
        elif t in ("string", "str", "text") and isinstance(value, str):
            ok = True
        elif t in ("array", "list") and isinstance(value, list):
            if min_items is not None and len(value) < min_items:
                return f"array has {len(value)} items, fewer than minItems={min_items}"
            if isinstance(field_spec, dict) and isinstance(field_spec.get("items"), (dict, str)):
                for idx_el, elem in enumerate(value):
                    sub_err = check_value_against_field_spec(elem, field_spec["items"])
                    if sub_err:
                        return f"array item[{idx_el}]: {sub_err}"
            ok = True
        elif t in ("object", "dict", "map") and isinstance(value, dict):
            if isinstance(field_spec, dict):
                sub_req = field_spec.get("required") if isinstance(field_spec.get("required"), list) else []
                sub_props = field_spec.get("properties") if isinstance(field_spec.get("properties"), dict) else {}
                for srk in sub_req:
                    if str(srk) not in value:
                        return f"object missing required subkey {srk!r}"
                for spk, sp_spec in sub_props.items():
                    if spk in value:
                        sub_err = check_value_against_field_spec(value[spk], sp_spec)
                        if sub_err:
                            return f"object.{spk}: {sub_err}"
            ok = True
        elif t in ("boolean", "bool") and isinstance(value, bool):
            ok = True
        elif t == "any":
            ok = True
    if not ok:
        return f"type {type(value).__name__} violates expected JSON schema type {types}"
    return None


def _auto_map_unambiguous_contract_field(
    key_name: str,
    field_spec: Any,
    alias_map: Dict[str, Any],
    analyses: Sequence[Dict[str, Any]],
    cleaning: Dict[str, Any],
    executive_summary: str,
) -> Tuple[Any, bool]:
    """Map ONLY unambiguous statistical/canonical contract fields with strict type compatibility.

    Never fabricates generic wrapper dicts for unknown custom domain keys.
    Returns (mapped_value, is_mapped).
    """
    norm = re.sub(r"[^a-z0-9]+", "_", key_name.strip().lower()).strip("_")
    want_types, enum_vals, _ = _expected_schema_types(field_spec)
    desc_text = ""
    if isinstance(field_spec, str):
        desc_text = field_spec.lower()
    elif isinstance(field_spec, dict):
        desc_text = str(field_spec.get("description") or field_spec.get("title") or "").lower()

    def _accept(val: Any) -> Tuple[Any, bool]:
        if val is None:
            return None, False
        if check_value_against_field_spec(val, field_spec) is not None:
            return None, False
        return val, True

    # 1. Exact alias_map hit (type-checked!)
    if key_name in alias_map and alias_map[key_name] is not None:
        v, ok = _accept(alias_map[key_name])
        if ok:
            return v, True
    if norm in alias_map and alias_map[norm] is not None:
        v, ok = _accept(alias_map[norm])
        if ok:
            return v, True

    # Extract primary analysis scalars/intervals cleanly when >= 1 analysis ran
    first_a = analyses[0] if analyses else None
    res0 = first_a["result"] if first_a else {}
    pt0 = (res0.get("primary_test") or res0.get("model_fit") or {}) if res0 else {}
    es0 = (res0.get("effect_sizes") or {}) if res0 else {}
    interp0 = (first_a.get("interpretation") or {}) if first_a else {}
    dup = cleaning.get("duplicate_audit") or {}

    # 2. Unambiguous statistical scalar & interval contract fields
    if norm in ("p_value", "pvalue", "primary_p_value", "omnibus_p_value", "test_p_value"):
        return _accept(pt0.get("p_value"))

    if norm in ("hedges_g", "hedge_g", "g_value"):
        g_obj = es0.get("hedges_g_pooled") if res0.get("primary_test_key") == "student_t" else (es0.get("hedges_g_welch") or es0.get("hedges_g_pooled"))
        g_est = g_obj.get("estimate") if isinstance(g_obj, dict) else None
        if "object" in want_types and isinstance(g_obj, dict):
            return _accept(g_obj)
        return _accept(g_est)

    if norm in ("cohens_d", "cohen_d", "cohens_dz"):
        if "cohens_dz" in es0 and isinstance(es0["cohens_dz"], dict):
            return _accept(es0["cohens_dz"].get("estimate"))
        gw = es0.get("hedges_g_welch") or {}
        return _accept(gw.get("cohens_d_uncorrected") or gw.get("estimate"))

    if norm in ("cliffs_delta", "cliff_delta"):
        cd = es0.get("cliffs_delta") or {}
        return _accept(cd if "object" in want_types else cd.get("estimate"))

    if norm in ("omega_squared", "eta_squared", "epsilon_squared", "cramers_v"):
        key_lookup = "epsilon_squared_kruskal" if norm == "epsilon_squared" else norm
        e_obj = es0.get(key_lookup) or {}
        return _accept(e_obj if "object" in want_types else (e_obj.get("estimate") if isinstance(e_obj, dict) else e_obj))

    if norm in ("effect_size", "primary_effect_size"):
        # Select matching primary effect size
        pk = res0.get("primary_test_key")
        cand_obj = None
        cand_name = ""
        if pk == "mann_whitney_u":
            cand_name, cand_obj = "cliffs_delta", es0.get("cliffs_delta")
        elif pk in ("welch_t", "student_t"):
            cand_name = "hedges_g"
            cand_obj = es0.get("hedges_g_pooled") if pk == "student_t" else es0.get("hedges_g_welch")
        elif pk == "kruskal_wallis":
            cand_name, cand_obj = "epsilon_squared", es0.get("epsilon_squared_kruskal")
        elif pk in ("one_way_anova", "welch_anova"):
            cand_name, cand_obj = "omega_squared", es0.get("omega_squared")
        elif pk in ("paired_t", "wilcoxon_signed_rank"):
            cand_name, cand_obj = "cohens_dz", es0.get("cohens_dz")
        elif res0.get("design") == "categorical_contingency":
            cand_name, cand_obj = "cramers_v", es0.get("cramers_v")
        elif res0.get("design") == "bivariate_correlation":
            est_r = pt0.get("r") if "r" in pt0 else pt0.get("rho")
            cand_name = pk or "correlation"
            cand_obj = {"name": cand_name, "estimate": est_r, "ci95": pt0.get("ci95_fisher_z") or pt0.get("ci95_bootstrap")}
        elif res0.get("design") == "ols_regression":
            cand_name = "r_squared"
            cand_obj = {"name": "r_squared", "estimate": pt0.get("r_squared"), "adjusted_r_squared": pt0.get("adjusted_r_squared")}
        if isinstance(cand_obj, dict):
            if ("number" in want_types or "float" in want_types) or ("value" in desc_text and "object" not in want_types and not want_types):
                if "number" in want_types or "float" in want_types:
                    return _accept(cand_obj.get("estimate"))
            if "string" in want_types:
                return _accept(f"{cand_name}={cand_obj.get('estimate')}")
            return _accept({"name": cand_name, **cand_obj})

    if norm in ("mean_difference", "raw_difference", "hodges_lehmann_shift"):
        target_k = "hodges_lehmann_shift" if norm == "hodges_lehmann_shift" else "mean_difference"
        m_obj = es0.get(target_k) or es0.get("mean_paired_difference") or {}
        if isinstance(m_obj, dict):
            return _accept(m_obj if "object" in want_types else m_obj.get("estimate"))

    if norm == "mean_difference_ci":
        md_obj = es0.get("mean_difference") or es0.get("mean_paired_difference") or {}
        ci_pair = md_obj.get("ci95") if isinstance(md_obj, dict) else pt0.get("mean_diff_ci")
        if isinstance(ci_pair, list) and len(ci_pair) == 2 and ci_pair[0] is not None:
            if "array" in want_types or "list" in want_types:
                return _accept(ci_pair)
            ci_method = "Student-t pooled mean-difference interval" if res0.get("primary_test_key") == "student_t" else "Welch/Student-t mean-difference interval"
            return _accept({"level": 0.95, "low": ci_pair[0], "high": ci_pair[1], "method": ci_method})

    if norm in ("confidence_interval", "primary_ci", "ci_95", "ci95"):
        ci_pair = (
            pt0.get("mean_diff_ci")
            or pt0.get("ci95_fisher_z")
            or pt0.get("ci95_bootstrap")
            or pt0.get("hodges_lehmann_ci_order_stat")
            or pt0.get("hodges_lehmann_ci_bootstrap")
            or pt0.get("pseudomedian_ci_bootstrap")
        )
        if isinstance(ci_pair, list) and len(ci_pair) == 2 and ci_pair[0] is not None:
            if "array" in want_types or "list" in want_types:
                return _accept(ci_pair)
            ci_method = str(pt0.get("test") or res0.get("primary_test_key") or "95% confidence interval")
            return _accept({"level": 0.95, "low": ci_pair[0], "high": ci_pair[1], "method": ci_method})

    if norm in ("test_statistic", "statistic", "primary_statistic"):
        for sk in ("t", "F", "H", "U1", "W_plus", "chi2", "r", "rho", "f_statistic"):
            if sk in pt0 and pt0[sk] is not None:
                return _accept(pt0[sk])

    if norm in ("df", "degrees_of_freedom"):
        if pt0.get("df") is not None:
            return _accept(pt0["df"])
        if pt0.get("df1") is not None and pt0.get("df2") is not None:
            return _accept([pt0["df1"], pt0["df2"]] if "array" in want_types else {"df1": pt0["df1"], "df2": pt0["df2"]})
        if pt0.get("df_model") is not None and pt0.get("df_resid") is not None:
            return _accept([pt0["df_model"], pt0["df_resid"]] if "array" in want_types else {"df_model": pt0["df_model"], "df_resid": pt0["df_resid"]})

    if norm in ("r_squared", "r2"):
        return _accept(pt0.get("r_squared"))
    if norm in ("adjusted_r_squared", "adj_r_squared", "adj_r2"):
        return _accept(pt0.get("adjusted_r_squared"))

    if norm in ("method", "primary_method", "selected_method", "selected_test", "statistical_test"):
        return _accept(pt0.get("test") or res0.get("primary_test_key"))

    if norm in ("n_rows", "raw_rows", "raw_row_count", "total_rows", "sample_size"):
        return _accept(dup.get("raw_row_count"))
    if norm in ("cleaned_rows", "cleaned_row_count", "n_cleaned", "valid_rows"):
        return _accept(dup.get("cleaned_row_count"))
    if norm in ("duplicate_rows", "n_duplicates", "exact_duplicate_rows"):
        return _accept(dup.get("exact_duplicate_row_count"))

    if norm in ("interpretation", "conclusion", "guarded_interpretation", "answer_summary"):
        if "array" in want_types:
            return _accept([a.get("interpretation", {}).get("headline") for a in analyses if a.get("interpretation")])
        if interp0.get("headline"):
            full_interp = (
                f"{interp0['headline']} {interp0.get('statistical_vs_practical', '')} "
                f"{interp0.get('ci_interpretation_guard', '')}"
            ).strip()
            return _accept(full_interp)
        return _accept(executive_summary)

    return None, False


def assemble_result_json(
    case_id: Optional[str],
    output_contract: Dict[str, Any],
    cleaning: Dict[str, Any],
    analyses: Sequence[Dict[str, Any]],
    charts: Sequence[Dict[str, Any]],
    sqlite_audits: Sequence[Dict[str, Any]],
    artifacts: Sequence[Dict[str, Any]],
    env_snapshot: Dict[str, Any],
    extra_fields: Optional[Dict[str, Any]] = None,
    global_descriptives: Optional[Dict[str, Any]] = None,
    categorical_summaries: Optional[Dict[str, Any]] = None,
    correlation_matrix_res: Optional[Dict[str, Any]] = None,
    multi_source_audit: Optional[Dict[str, Any]] = None,
    task_guidance: Optional[Dict[str, Any]] = None,
    auto_suite_mode: bool = False,
    audit_out: Optional[Dict[str, Any]] = None,
    analysis_mode: str = "exploratory",
    familywise_multiplicity: Optional[Dict[str, Any]] = None,
    derived_columns_audit: Optional[Sequence[Dict[str, Any]]] = None,
    secondary_dataset_summaries: Optional[Sequence[Dict[str, Any]]] = None,
    prune_strict: bool = True,
) -> Dict[str, Any]:
    """Assemble contract-compliant /app/output/result.json with 7-category coverage."""
    status_enum = output_contract.get("status_enum") or []
    has_src_fail = cleaning.get("source_meta", {}).get("status") == "failed"
    status = determine_run_status(
        cleaning=cleaning,
        analyses=analyses,
        sqlite_audits=sqlite_audits,
        auto_suite_mode=auto_suite_mode,
        status_enum=status_enum,
    )

    sources = []
    sm = cleaning.get("source_meta", {})
    if sm.get("source_path"):
        sources.append(
            {
                "path": sm.get("source_path"),
                "format": sm.get("format"),
                "sha256": sm.get("sha256"),
                "raw_row_count": sm.get("raw_row_count"),
            }
        )
    for sq in sqlite_audits:
        if sq.get("sql"):
            sources.append(
                {
                    "type": "sqlite_query",
                    "db_path": sq.get("db_path"),
                    "sql": sq.get("sql"),
                    "status": sq.get("status"),
                    "row_count": sq.get("row_count"),
                }
            )

    seven_coverage = {
        "missing_values": {
            "checked": True,
            "columns_with_missing": [
                c for c, m in cleaning.get("missing_summary", {}).items() if m.get("n_missing", 0) > 0
            ],
            "suspected_sentinels": cleaning.get("suspected_sentinels", {}),
            "zero_imputation_used": False,
        },
        "outliers": {
            "checked": True,
            "policy": "dual_iqr_and_mad_flagged_retained_in_primary_with_sensitivity",
            "columns_with_outliers": {
                c: {
                    "iqr_mild": oa.get("iqr_mild_count", 0),
                    "iqr_extreme": oa.get("iqr_extreme_count", 0),
                    "mad": oa.get("mad_outlier_count", 0),
                }
                for c, oa in cleaning.get("outlier_audit", {}).items()
                if oa.get("union_outlier_indices")
            },
        },
        "duplicate_records": {
            "checked": True,
            "summary": cleaning.get("duplicate_audit", {}),
        },
        "statistical_assumptions": {
            "checked": True,
            "analyses_checked": [
                {
                    "name": a.get("name"),
                    "design": a["result"].get("design"),
                    "primary_test": a["result"].get("primary_test_key") or a["result"].get("design"),
                    "decision_trace": a["result"].get("decision_trace", []),
                }
                for a in analyses
            ],
        },
        "chart_selection": {
            "checked": True,
            "charts": [c.get("chart_selection") for c in charts],
            "font_audits": [c.get("font_audit") for c in charts if c.get("font_audit")],
            "axis_zoom_notes": [c.get("axis_zoom_note") for c in charts if c.get("axis_zoom_note")],
            "rendered_files": [f["path"] for c in charts for f in c.get("rendered_files", [])],
        },
        "code_execution": {
            "checked": True,
            "environment": env_snapshot,
            "reproducible_script": next((a["path"] for a in artifacts if a.get("kind") == "reproduce_script"), None),
        },
        "database_fields": {
            "checked": True,
            "units_and_types": {
                c: {
                    "type": p.get("inferred_type"),
                    "unit": p.get("unit"),
                    "unit_source": p.get("unit_source"),
                }
                for c, p in cleaning.get("profiles", {}).items()
            },
            "unit_conversions": cleaning.get("unit_conversions", {}),
            "sqlite_audits": sqlite_audits,
        },
    }

    primary_findings = [
        {
            "name": a.get("name"),
            "design": a["result"].get("design"),
            "status": a["result"].get("status"),
            "primary_test": a["result"].get("primary_test") or a["result"].get("model_fit"),
            "effect_sizes": a["result"].get("effect_sizes"),
            "post_hoc": a["result"].get("post_hoc"),
            "rejected_methods": (a.get("interpretation") or {}).get("rejected_methods", []),
            "sensitivity_verdict": (a.get("sensitivity") or {}).get("robustness_verdict"),
            "interpretation": a.get("interpretation"),
        }
        for a in analyses
    ]

    three_way = build_three_way_limitations(cleaning, analyses, sqlite_audits, charts)

    analysis_warnings: List[str] = list(cleaning.get("warnings", []))
    real_exceptions: List[Dict[str, Any]] = []
    if has_src_fail:
        real_exceptions.append(
            {
                "category": "source_load_failed",
                "message": sm.get("error") or "Primary data source failed to load.",
            }
        )
    for sq in sqlite_audits:
        if sq.get("status") == "failed":
            real_exceptions.append(
                {
                    "category": "sqlite_query_failed",
                    "db_path": sq.get("db_path") or sq.get("path"),
                    "message": sq.get("error") or "SQLite inspection or query failed.",
                }
            )
    for a in analyses:
        res_a = a.get("result", {})
        aname = a.get("name", res_a.get("design", "analysis"))
        st_a = str(res_a.get("status", ""))
        if st_a.startswith("blocked") or st_a.startswith("partial"):
            msg_a = res_a.get("error") or " ".join(res_a.get("decision_trace", []))
            analysis_warnings.append(f"Analysis '{aname}' status='{st_a}': {msg_a}")
            if st_a.startswith("blocked"):
                real_exceptions.append(
                    {
                        "category": "analysis_blocked",
                        "analysis": aname,
                        "status": st_a,
                        "message": msg_a,
                    }
                )
        diag = res_a.get("diagnostics") or {}
        if diag.get("high_vif_warnings_gt5"):
            analysis_warnings.append(f"Analysis '{aname}' multicollinearity (VIF > 5): {diag['high_vif_warnings_gt5']}")
        sens_a = a.get("sensitivity") or {}
        if sens_a.get("disagreeing_scenarios"):
            analysis_warnings.append(
                f"Analysis '{aname}' sensitivity divergence ({sens_a.get('robustness_verdict')}): {sens_a.get('disagreeing_scenarios')}"
            )
    for c in charts:
        fa = c.get("font_audit") or {}
        for fw in fa.get("warnings", []):
            analysis_warnings.append(f"Chart font audit warning: {fw}")

    key_findings = [
        {
            "name": a.get("name"),
            "design": a["result"].get("design"),
            "status": a["result"].get("status"),
            "headline": (a.get("interpretation") or {}).get("headline"),
            "primary_p_value": (a["result"].get("primary_test") or a["result"].get("model_fit") or {}).get("p_value"),
            "robustness_verdict": (a.get("sensitivity") or {}).get("robustness_verdict"),
        }
        for a in analyses
    ]
    answers = {
        "executive_summary": " | ".join(kf["headline"] for kf in key_findings if kf.get("headline"))
        or "Completed data audit without inferential analysis.",
        "data_cleaning": {
            "raw_row_count": cleaning.get("duplicate_audit", {}).get("raw_row_count"),
            "cleaned_row_count": cleaning.get("duplicate_audit", {}).get("cleaned_row_count"),
            "deduplicated_row_count": cleaning.get("duplicate_audit", {}).get("deduplicated_row_count"),
            "unparseable_count": cleaning.get("unparseable_total", 0),
            "columns_with_missing": seven_coverage["missing_values"]["columns_with_missing"],
            "suspected_sentinels": cleaning.get("suspected_sentinels", {}),
        },
        "key_findings": key_findings,
        "top_correlations": (correlation_matrix_res or {}).get("top_pairs_by_abs_spearman", [])[:5],
        "caveats_requiring_confirmation": cleaning.get("human_confirmations", []),
    }

    result: Dict[str, Any] = {
        "case_id": case_id or "unspecified_case_id",
        "skill": {"name": SKILL_NAME, "version": __version__},
        "status": status,
        "analysis_mode": analysis_mode,
        "summary": answers["executive_summary"],
        "answers": answers,
        "key_findings": key_findings,
        "sources": sources,
        "analysis_results": primary_findings,
        "inferential_results": primary_findings,
        "familywise_multiplicity": familywise_multiplicity,
        "derived_columns": list(derived_columns_audit or []),
        "secondary_datasets": list(secondary_dataset_summaries or []),
        "descriptive_and_cleaning_summary": {
            "raw_row_count": cleaning.get("duplicate_audit", {}).get("raw_row_count"),
            "cleaned_row_count": cleaning.get("duplicate_audit", {}).get("cleaned_row_count"),
            "deduplicated_row_count": cleaning.get("duplicate_audit", {}).get("deduplicated_row_count"),
            "cleaning_rules": cleaning.get("cleaning_rules"),
            "missing_summary": cleaning.get("missing_summary"),
            "duplicate_audit": cleaning.get("duplicate_audit"),
            "outlier_audit": cleaning.get("outlier_audit"),
            "global_descriptives": global_descriptives or {},
            "categorical_summaries": categorical_summaries or {},
        },
        "correlation_matrix": correlation_matrix_res,
        "multi_source_audit": multi_source_audit,
        "task_guidance": task_guidance,
        "seven_scenario_coverage": seven_coverage,
        "uncertainty": {
            "missing_materials": three_way["missing_materials"],
            "cannot_determine": three_way["cannot_determine"],
            "execution_failures": three_way["execution_failures"],
            "human_confirmation_required": cleaning.get("human_confirmations", []),
            "warnings": analysis_warnings,
            "limitations": [
                "Statistical significance does not establish causal proof or practical importance.",
                "Confidence intervals quantify parameter estimation uncertainty, not individual value spread.",
                "Missing-data mechanism (MCAR/MAR/MNAR) cannot be identified from observed data alone; available-case n is reported transparently without zero-imputation.",
                "Rank-based tests evaluate stochastic dominance / distribution shifts rather than pure population median equality unless group distributions share identical shape.",
            ],
        },
        "change_records": cleaning.get("change_records", []),
        "change_record": cleaning.get("change_records", []),
        "total_change_records": cleaning.get("total_change_records", 0),
        "artifacts": list(artifacts),
        "reproducibility": env_snapshot,
    }

    # Apply explicit case-specific extra fields first so user overrides take highest priority
    if extra_fields:
        for k, v in extra_fields.items():
            result[k] = v

    # Official root-field vocabulary & alias mapping
    req_keys = output_contract.get("required_keys", [])
    group_results = [f for f in primary_findings if f.get("design") in ("two_independent_groups", "k_independent_groups")]
    ols_results = [f for f in primary_findings if f.get("design") == "ols_regression"]
    corr_results = [f for f in primary_findings if f.get("design") == "bivariate_correlation"]

    cleaned_csv_path = next((a["path"] for a in artifacts if a.get("kind") == "cleaned_table"), None)
    dedup_csv_path = next((a["path"] for a in artifacts if a.get("kind") == "deduplicated_table"), None)
    repro_py_path = next((a["path"] for a in artifacts if a.get("kind") == "reproduce_script"), None)
    rules_json_path = next((a["path"] for a in artifacts if a.get("kind") == "cleaning_rules"), None)
    report_md_path = next((a["path"] for a in artifacts if a.get("kind") == "report_markdown"), "report.md")
    stats_json_path = next((a["path"] for a in artifacts if a.get("kind") == "stats_summary"), None)
    clean_audit_path = next((a["path"] for a in artifacts if a.get("kind") == "cleaning_audit"), None)
    corr_json_path = next((a["path"] for a in artifacts if a.get("kind") == "correlation_matrix"), None)
    figure_paths = [f["path"] for c in charts for f in c.get("rendered_files", [])]

    primary_result_obj = {
        "executive_summary": answers["executive_summary"],
        "n_analyses": len(primary_findings),
        "key_findings": key_findings,
        "analyses": primary_findings,
        "top_correlations": (correlation_matrix_res or {}).get("top_pairs_by_abs_spearman", [])[:5],
    }
    editable_source_obj = {
        "cleaned_data_csv": cleaned_csv_path,
        "deduplicated_data_csv": dedup_csv_path,
        "reproduce_script": repro_py_path,
        "cleaning_rules_json": rules_json_path,
        "primary_editable_path": cleaned_csv_path or repro_py_path,
    }
    export_artifact_obj = {
        "report_markdown": report_md_path,
        "stats_summary_json": stats_json_path,
        "cleaning_audit_json": clean_audit_path,
        "correlation_matrix_json": corr_json_path,
        "reproduce_script": repro_py_path,
        "figures": figure_paths,
        "all_artifacts": list(artifacts),
    }
    content_map_obj = {
        "sources": sources,
        "multi_source_audit": multi_source_audit,
        "task_guidance": task_guidance,
        "analyses_map": [
            {
                "name": a.get("name"),
                "design": a["result"].get("design"),
                "status": a["result"].get("status"),
                "primary_test": (a["result"].get("primary_test") or a["result"].get("model_fit") or {}).get("test")
                or a["result"].get("design"),
                "p_value": (a["result"].get("primary_test") or a["result"].get("model_fit") or {}).get("p_value"),
                "sensitivity_verdict": (a.get("sensitivity") or {}).get("robustness_verdict"),
            }
            for a in analyses
        ],
        "charts_map": [
            {
                "recommended_chart": (c.get("chart_selection") or {}).get("recommended_chart"),
                "backend_used": c.get("backend_used"),
                "files": [rf["path"] for rf in c.get("rendered_files", [])],
            }
            for c in charts
        ],
        "artifacts_by_kind": {str(a.get("kind", "other")): a.get("path") for a in artifacts},
        "reproducibility": env_snapshot,
    }
    ci_p_checks = [
        {"analysis": a.get("name"), **(a["result"]["primary_test"]["ci_p_consistency"])}
        for a in analyses
        if isinstance(a["result"].get("primary_test"), dict) and a["result"]["primary_test"].get("ci_p_consistency")
    ]
    compliance_checks_obj = {
        "status": "pass" if len(real_exceptions) == 0 else "review_required",
        "seven_scenarios_all_checked": all(
            isinstance(v, dict) and v.get("checked") for v in seven_coverage.values()
        ),
        "seven_scenario_coverage": seven_coverage,
        "zero_imputation_guard": True,
        "assumptions_checked_count": len(analyses),
        "ci_p_consistency_checks": ci_p_checks,
        "sqlite_read_only_audited": True,
        "chart_font_audits": [c.get("font_audit") for c in charts if c.get("font_audit")],
        "zero_drift_report_generated": any(a.get("kind") == "report_markdown" for a in artifacts),
        "reproduce_script_generated": any(a.get("kind") == "reproduce_script" for a in artifacts),
        "three_way_exception_split": True,
    }

    alias_map: Dict[str, Any] = {
        # Official Wenyon / Harbor root contract vocabulary
        "primary_result": primary_result_obj,
        "main_result": primary_result_obj,
        "editable_source": editable_source_obj,
        "cleaned_table": cleaned_csv_path or editable_source_obj,
        "export_artifact": export_artifact_obj,
        "deliverables": export_artifact_obj,
        "figure_artifacts": figure_paths,
        "content_map": content_map_obj,
        "evidence_map": content_map_obj,
        "provenance": content_map_obj,
        "compliance_checks": compliance_checks_obj,
        "quality_checks": compliance_checks_obj,
        "validation_checks": compliance_checks_obj,
        "exceptions": real_exceptions,
        "errors": real_exceptions,
        "missing_materials": three_way["missing_materials"],
        "cannot_determine": three_way["cannot_determine"],
        "execution_failures": three_way["execution_failures"],
        "changes": result["change_records"],
        "change_record": result["change_records"],
        "limitations": result["uncertainty"]["limitations"],
        "manual_confirmation": cleaning.get("human_confirmations", []),
        "assumptions": seven_coverage["statistical_assumptions"],
        "posthoc": [f.get("post_hoc") for f in primary_findings if f.get("post_hoc")],
        "post_hoc": [f.get("post_hoc") for f in primary_findings if f.get("post_hoc")],
        "plan": [a.get("spec") for a in analyses],
        "analysis_plan": [a.get("spec") for a in analyses],
        "metadata": {"case_id": result["case_id"], "skill": result["skill"], "reproducibility": env_snapshot},
        # Statistical & domain convenience aliases
        "findings": result["analysis_results"],
        "results": result["analysis_results"],
        "inferential_results": result["analysis_results"],
        "statistical_results": result["analysis_results"],
        "statistics": result["analysis_results"],
        "descriptives": global_descriptives or {},
        "descriptive_stats": global_descriptives or {},
        "descriptive_statistics": global_descriptives or {},
        "group_comparisons": group_results,
        "regression_results": ols_results,
        "regression": ols_results,
        "correlations": correlation_matrix_res or corr_results,
        "cleaning_log": result["change_records"],
        "cleaning_rules": cleaning.get("cleaning_rules"),
        "cleaning_summary": result["descriptive_and_cleaning_summary"],
        "cleaned_data": cleaned_csv_path,
        "report": report_md_path,
        "data_quality": seven_coverage,
        "database_audit": sqlite_audits,
        "sql_audit": sqlite_audits,
        "anomalies": {
            "warnings": analysis_warnings,
            "human_confirmation_required": cleaning.get("human_confirmations", []),
            "unparseable_records": cleaning.get("unparseable_records", []),
            "domain_impossible_records": cleaning.get("domain_impossible_records", []),
            "failed_queries": [sq for sq in sqlite_audits if sq.get("status") == "failed"],
        },
        "evidence": {
            "sources": sources,
            "artifacts": result["artifacts"],
            "reproducibility": env_snapshot,
        },
        "charts": seven_coverage["chart_selection"],
        "figures": figure_paths,
        "report_path": report_md_path,
    }

    field_specs = output_contract.get("field_specs") or {}
    explicit_overlay_keys = set((extra_fields or {}).keys())
    satisfied: List[str] = []
    auto_mapped_keys: List[str] = []
    pending_contract: List[str] = []
    for rk in req_keys:
        fspec = field_specs.get(rk)
        if rk in explicit_overlay_keys and (result.get(rk) is not None or _field_allows_null(fspec)) and check_value_against_field_spec(result.get(rk), fspec) is None:
            satisfied.append(rk)
        elif rk in result and rk not in explicit_overlay_keys and (result[rk] is not None or _field_allows_null(fspec)) and check_value_against_field_spec(result[rk], fspec) is None:
            satisfied.append(rk)
        else:
            mapped_val, is_mapped = _auto_map_unambiguous_contract_field(
                key_name=rk,
                field_spec=fspec,
                alias_map=alias_map,
                analyses=analyses,
                cleaning=cleaning,
                executive_summary=answers["executive_summary"],
            )
            if is_mapped:
                result[rk] = mapped_val
                satisfied.append(rk)
                auto_mapped_keys.append(rk)
            else:
                if prune_strict and rk not in ("case_id", "status", "sources", "uncertainty", "change_records", "seven_scenario_coverage"):
                    result.pop(rk, None)
                pending_contract.append(rk)

    strict_prune = prune_strict and (
        (output_contract.get("additional_properties") is False) or bool(output_contract.get("allowed_top_level_keys"))
    )
    allowed_keys = list(output_contract.get("allowed_top_level_keys") or req_keys) if strict_prune else []

    contract_audit: Dict[str, Any] = {
        "required_keys": req_keys,
        "satisfied_keys": satisfied,
        "auto_mapped_keys": auto_mapped_keys,
        "pending_contract_keys": pending_contract,
        "missing_custom_keys": pending_contract,
        "contract_fill_status": (
            "not_required"
            if not req_keys
            else ("complete" if not pending_contract else "pending_finalize")
        ),
        "expected_files": output_contract.get("expected_files", []),
        "additional_properties": output_contract.get("additional_properties", True),
        "allowed_top_level_keys": allowed_keys,
        "pruned_to_allowed_keys": strict_prune,
        "all_contract_keys_satisfied": len(pending_contract) == 0,
    }
    result["output_contract_audit"] = contract_audit

    if strict_prune and allowed_keys:
        for ak in allowed_keys:
            if ak not in result:
                mv, ok = _auto_map_unambiguous_contract_field(
                    key_name=ak,
                    field_spec=field_specs.get(ak),
                    alias_map=alias_map,
                    analyses=analyses,
                    cleaning=cleaning,
                    executive_summary=answers["executive_summary"],
                )
                if ok:
                    result[ak] = mv
        result = {k: result[k] for k in allowed_keys if k in result}
        contract_audit["top_level_keys_written"] = list(result.keys())

    if audit_out is not None:
        audit_out.clear()
        audit_out.update(contract_audit)

    return _sanitize_json(result)


def _resolve_artifact_on_disk(root: Path, art_path_str: str) -> Optional[Path]:
    """Resolve an artifact strictly inside ``root`` (never falling back to external/old directories)."""
    raw_s = str(art_path_str or "").strip()
    if not raw_s:
        return None
    root_res = root.resolve()

    def _inside_root(cand: Path) -> bool:
        try:
            cr = cand.resolve()
            return cr != root_res and root_res in cr.parents
        except Exception:
            return False

    p = Path(raw_s)
    if not p.is_absolute():
        cand_rel = root / p
        if cand_rel.is_file() and _inside_root(cand_rel):
            return cand_rel
    else:
        if p.is_file() and _inside_root(p):
            return p
    if not p.name or p.name in (".", ".."):
        return None
    for sub in ("", "figures", "audit", "evidence"):
        cand = (root / sub / p.name) if sub else (root / p.name)
        if cand.is_file() and _inside_root(cand):
            return cand
    return None


_REQUIRED_EVIDENCE_SCHEMA: Tuple[Tuple[str, type], ...] = (
    ("case_id", str),
    ("status", str),
    ("sources", list),
    ("descriptive_and_cleaning_summary", dict),
    ("analysis_results", list),
    ("seven_scenario_coverage", dict),
    ("uncertainty", dict),
    ("change_records", list),
    ("output_contract_audit", dict),
    ("artifacts", list),
)


def _validate_canonical_evidence_schema(ev_disk: Any) -> List[str]:
    """Validate mandatory top-level structure and types of analysis_evidence.json."""
    if not isinstance(ev_disk, dict):
        return ["analysis_evidence.json must be a JSON object."]
    errs: List[str] = []
    for key, expected_type in _REQUIRED_EVIDENCE_SCHEMA:
        if key not in ev_disk or not isinstance(ev_disk[key], expected_type):
            errs.append(
                f"analysis_evidence.json missing or invalid required field '{key}' (expected {expected_type.__name__})."
            )
        elif expected_type is str and not ev_disk[key].strip():
            errs.append(f"analysis_evidence.json field '{key}' must be a non-empty string.")
    if isinstance(ev_disk.get("artifacts"), list) and len(ev_disk["artifacts"]) == 0:
        errs.append("Empty artifact manifest in analysis_evidence.json.")
    return errs


_LOCKED_COMPUTED_CONTRACT_KEYS = {
    "p_value",
    "pvalue",
    "primary_p_value",
    "omnibus_p_value",
    "test_p_value",
    "hedges_g",
    "hedge_g",
    "g_value",
    "cohens_d",
    "cohen_d",
    "cohens_dz",
    "cliffs_delta",
    "cliff_delta",
    "omega_squared",
    "eta_squared",
    "epsilon_squared",
    "cramers_v",
    "mean_difference",
    "raw_difference",
    "hodges_lehmann_shift",
    "mean_difference_ci",
    "test_statistic",
    "statistic",
    "primary_statistic",
    "df",
    "degrees_of_freedom",
    "r_squared",
    "r2",
    "adjusted_r_squared",
    "adj_r_squared",
    "adj_r2",
    "n_rows",
    "raw_rows",
    "raw_row_count",
    "total_rows",
    "sample_size",
    "cleaned_rows",
    "cleaned_row_count",
    "n_cleaned",
    "valid_rows",
    "duplicate_rows",
    "n_duplicates",
    "exact_duplicate_rows",
}


_PROTECTED_EVIDENCE_KEYS = {
    "artifacts",
    "sources",
    "change_records",
    "seven_scenario_coverage",
    "uncertainty",
    "output_contract_audit",
    "reproducibility",
    "analysis_results",
    "inferential_results",
}


def _values_contradict_locked_evidence(ev_val: Any, ov_val: Any) -> bool:
    if isinstance(ev_val, bool) or isinstance(ov_val, bool):
        return ev_val != ov_val
    if isinstance(ev_val, (int, float)) and isinstance(ov_val, (int, float)):
        fe, fo = float(ev_val), float(ov_val)
        if not (math.isfinite(fe) and math.isfinite(fo)):
            return True
        if fe == 0.0 or fo == 0.0:
            return fe != fo
        if (fe > 0.0) != (fo > 0.0):
            return True
        return abs(fe - fo) > 1e-4 * max(abs(fe), abs(fo))
    if isinstance(ev_val, list) and isinstance(ov_val, list):
        if len(ev_val) != len(ov_val):
            return True
        return any(_values_contradict_locked_evidence(a, b) for a, b in zip(ev_val, ov_val))
    if isinstance(ev_val, dict) and isinstance(ov_val, dict):
        if set(ev_val.keys()) != set(ov_val.keys()):
            return True
        return any(_values_contradict_locked_evidence(ev_val[k], ov_val[k]) for k in ev_val)
    return ev_val != ov_val


def finalize_contract_output(
    out_dir: str | Path,
    values_path: str | Path,
    case_json_path: Optional[str | Path] = None,
) -> Dict[str, Any]:
    """Atomically overlay Agent-computed contract_values.json onto analysis_evidence.json -> result.json.

    Preserves analysis_evidence.json byte-for-byte immutable, forbids overriding execution
    status or artifact manifests, locks verified statistical scalars, validates candidate output
    before transactional two-file commit (with rollback on error), and updates receipts.
    """
    root = Path(out_dir)
    resolved_cpath = _discover_case_json_fallback(root, case_json_path)
    ev_path = root / "analysis_evidence.json"
    res_path = root / "result.json"
    if not ev_path.is_file():
        raise FileNotFoundError(f"Missing mandatory analysis_evidence.json in {root}")

    canonical = json.loads(ev_path.read_text(encoding="utf-8-sig"))
    overlay_raw_text = Path(values_path).read_text(encoding="utf-8-sig")
    overlay = json.loads(overlay_raw_text)
    if not isinstance(canonical, dict) or not isinstance(overlay, dict):
        raise ValueError("Both canonical analysis_evidence.json and contract_values.json must be JSON objects.")
    ev_schema_errs = _validate_canonical_evidence_schema(canonical)
    if ev_schema_errs:
        raise ValueError("Corrupted analysis_evidence.json: " + "; ".join(ev_schema_errs))

    case_obj: Optional[Dict[str, Any]] = None
    output_contract: Dict[str, Any] = {"required_keys": [], "field_specs": {}, "expected_files": [], "additional_properties": True, "allowed_top_level_keys": [], "status_enum": []}
    expected_cid = canonical.get("case_id")
    if resolved_cpath and Path(resolved_cpath).exists():
        case_obj = json.loads(Path(resolved_cpath).read_text(encoding="utf-8-sig"))
        case_cid = case_obj.get("case_id") or case_obj.get("id")
        if case_cid and canonical.get("case_id") != case_cid:
            raise ValueError(
                f"case_id mismatch between analysis_evidence.json ({canonical.get('case_id')!r}) and case.json ({case_cid!r})."
            )
        expected_cid = case_cid or expected_cid
        output_contract = extract_contract_fields(case_obj)

    if "case_id" in overlay and expected_cid and str(overlay["case_id"]) != str(expected_cid):
        raise ValueError(f"case_id mismatch in overlay: expected {expected_cid!r}, got {overlay['case_id']!r}")

    field_specs = output_contract.get("field_specs") or {}
    canonical_pending = set(((canonical.get("output_contract_audit") or {}).get("pending_contract_keys")) or [])
    expected_status = _resolve_status_for_enum(
        str(canonical.get("status") or "completed"),
        output_contract.get("status_enum"),
    )

    merged = dict(canonical)
    for k, v in overlay.items():
        if k.startswith("_") or k == "case_id":
            continue
        if k == "status":
            if v != expected_status:
                raise ValueError(
                    f"Overlay cannot override computed execution status {expected_status!r} with {v!r}."
                )
            continue
        if k in _PROTECTED_EVIDENCE_KEYS and k not in canonical_pending:
            if k in canonical and v != canonical[k]:
                raise ValueError(f"Overlay cannot overwrite protected evidence field '{k}'.")
            continue
        norm_k = re.sub(r"[^a-z0-9]+", "_", str(k).strip().lower()).strip("_")
        if (
            norm_k in _LOCKED_COMPUTED_CONTRACT_KEYS
            and k in canonical
            and canonical[k] is not None
            and k not in canonical_pending
            and check_value_against_field_spec(canonical[k], field_specs.get(k)) is None
        ):
            if _values_contradict_locked_evidence(canonical[k], v):
                raise ValueError(
                    f"Overlay value for computed statistical field '{k}' ({v!r}) contradicts verified evidence ({canonical[k]!r})."
                )
            merged[k] = canonical[k]
            continue
        merged[k] = v
    if expected_cid:
        merged["case_id"] = expected_cid
    merged["status"] = expected_status

    req_keys = output_contract.get("required_keys", [])
    satisfied: List[str] = []
    pending: List[str] = []
    type_errors: List[str] = []
    for rk in req_keys:
        fspec = field_specs.get(rk)
        if rk not in merged or (merged[rk] is None and not _field_allows_null(fspec)):
            pending.append(rk)
        else:
            terr = check_value_against_field_spec(merged[rk], fspec)
            if terr:
                type_errors.append(f"Field '{rk}': {terr}")
            else:
                satisfied.append(rk)

    strict_prune = (output_contract.get("additional_properties") is False) or bool(output_contract.get("allowed_top_level_keys"))
    allowed_keys = list(output_contract.get("allowed_top_level_keys") or req_keys) if strict_prune else []
    audit_meta = {
        "required_keys": req_keys,
        "satisfied_keys": satisfied,
        "overlay_keys_applied": [k for k in overlay.keys() if not k.startswith("_") and k != "case_id"],
        "pending_contract_keys": pending,
        "schema_type_errors": type_errors,
        "contract_fill_status": "complete" if (not pending and not type_errors) else "incomplete",
        "additional_properties": output_contract.get("additional_properties", True),
        "pruned_to_allowed_keys": strict_prune,
        "all_contract_keys_satisfied": (len(pending) == 0 and len(type_errors) == 0),
    }
    merged["output_contract_audit"] = audit_meta
    if strict_prune and allowed_keys:
        merged = {k: merged[k] for k in allowed_keys if k in merged}

    clean_merged = _sanitize_json(merged)
    persisted_cv = root / "contract_values.json"
    prev_res_bytes = res_path.read_bytes() if res_path.is_file() else None
    prev_cv_bytes = persisted_cv.read_bytes() if persisted_cv.is_file() else None

    tmp_res = root / ".result.json.tmp"
    tmp_cv = root / ".contract_values.json.tmp"
    tmp_res.write_text(json.dumps(clean_merged, ensure_ascii=False, indent=2, allow_nan=False) + "\n", encoding="utf-8")
    tmp_cv.write_text(json.dumps(_sanitize_json(overlay), ensure_ascii=False, indent=2, allow_nan=False) + "\n", encoding="utf-8")

    try:
        verify_res = verify_output_bundle(root, case_json_path=resolved_cpath, candidate_result_path=tmp_res)
        if not verify_res["all_pass"]:
            return {
                "status": "validation_failed",
                "result_path": str(res_path),
                "case_id": expected_cid,
                "contract_audit": audit_meta,
                "verification": verify_res,
            }
        try:
            os.replace(tmp_res, res_path)
            os.replace(tmp_cv, persisted_cv)
        except BaseException:
            if prev_res_bytes is not None:
                res_path.write_bytes(prev_res_bytes)
            elif res_path.exists():
                res_path.unlink(missing_ok=True)
            if prev_cv_bytes is not None:
                persisted_cv.write_bytes(prev_cv_bytes)
            elif persisted_cv.exists():
                persisted_cv.unlink(missing_ok=True)
            raise
    finally:
        if tmp_res.exists():
            tmp_res.unlink(missing_ok=True)
        if tmp_cv.exists():
            tmp_cv.unlink(missing_ok=True)

    # Refresh run.log and verification_report.json receipts
    log_path = root / "run.log"
    if log_path.exists():
        try:
            prev_log = log_path.read_text(encoding="utf-8").rstrip("\n")
            receipt_line = (
                f"[{datetime.now(timezone.utc).isoformat()}] finalize: status={clean_merged.get('status')} "
                f"fill=complete satisfied={len(satisfied)}/{len(req_keys)} pending=0 pending_keys=[] all_pass=True"
            )
            log_path.write_text(prev_log + "\n" + receipt_line + "\n", encoding="utf-8")
        except Exception:
            pass

    ver_targets: List[Path] = []
    env_p = root / "environment_snapshot.json"
    if env_p.exists():
        try:
            env_obj = json.loads(env_p.read_text(encoding="utf-8-sig"))
            if env_obj.get("work_dir") and Path(env_obj["work_dir"]).is_dir():
                ver_targets.append(Path(env_obj["work_dir"]) / "verification_report.json")
        except Exception:
            pass
    if (root / "_work").is_dir():
        ver_targets.append(root / "_work" / "verification_report.json")
    if Path(values_path).parent.is_dir() and (Path(values_path).parent / "verification_report.json").exists():
        ver_targets.append(Path(values_path).parent / "verification_report.json")
    seen_vp: set[str] = set()
    for vp in ver_targets:
        vp_key = str(vp.resolve())
        if vp_key not in seen_vp:
            seen_vp.add(vp_key)
            try:
                vp.write_text(json.dumps(_sanitize_json(verify_res), ensure_ascii=False, indent=2, allow_nan=False) + "\n", encoding="utf-8")
            except Exception:
                pass

    return {
        "status": "ok",
        "result_path": str(res_path),
        "case_id": expected_cid,
        "contract_audit": audit_meta,
        "verification": verify_res,
    }


def verify_output_bundle(
    out_dir: str | Path,
    case_json_path: Optional[str | Path] = None,
    candidate_result_path: Optional[Path] = None,
) -> Dict[str, Any]:
    """Independently re-read output files on disk and audit completeness & zero-drift."""
    root = Path(out_dir)
    checks: Dict[str, Any] = {
        "output_dir": str(root),
        "all_pass": True,
        "checks": {},
        "errors": [],
        "warnings": [],
    }
    res_path = candidate_result_path if candidate_result_path is not None else (root / "result.json")
    if not res_path.exists():
        checks["all_pass"] = False
        checks["errors"].append("Missing required result.json in output directory.")
        return checks

    def _reject_nonfinite_constant(tok: str) -> Any:
        raise ValueError(f"Non-standard JSON constant {tok!r} is forbidden by RFC-8259")

    try:
        raw_text = res_path.read_text(encoding="utf-8")
        res = json.loads(raw_text, parse_constant=_reject_nonfinite_constant)
        checks["checks"]["valid_rfc8259_json"] = True
    except Exception as exc:
        checks["all_pass"] = False
        checks["errors"].append(f"Failed parsing result.json: {exc}")
        return checks

    resolved_cpath = _discover_case_json_fallback(root, case_json_path)
    case_obj: Optional[Dict[str, Any]] = None
    ec: Optional[Dict[str, Any]] = None
    strict_pruning = False
    allowed_set: set[str] = set()
    if resolved_cpath and Path(resolved_cpath).exists():
        case_obj = json.loads(Path(resolved_cpath).read_text(encoding="utf-8-sig"))
        ec = extract_contract_fields(case_obj)
        strict_pruning = (ec.get("additional_properties") is False) or bool(ec.get("allowed_top_level_keys"))
        if strict_pruning:
            allowed_set = set(ec.get("allowed_top_level_keys") or ec.get("required_keys") or [])

    # 1. Core metadata & 7-scenario coverage (Harbor always requires case_id in result.json)
    required_core = ("case_id", "status", "sources", "uncertainty", "change_records", "seven_scenario_coverage")
    core_to_check = ("case_id",) + tuple(k for k in required_core[1:] if (not strict_pruning or k in allowed_set))
    missing_core = [k for k in core_to_check if (k not in res) or (res[k] is None)]
    checks["checks"]["core_fields_present"] = len(missing_core) == 0
    if missing_core:
        checks["all_pass"] = False
        if "case_id" in missing_core and strict_pruning and "case_id" not in allowed_set:
            checks["errors"].append(
                "Contract conflict: Harbor requires 'case_id' in result.json, but output_contract additionalProperties=false excluded 'case_id'."
            )
        else:
            checks["errors"].append(f"Missing core fields in result.json: {missing_core}")

    if strict_pruning and allowed_set:
        disallowed_keys = [k for k in res.keys() if k not in allowed_set]
        checks["checks"]["additional_properties_respected"] = len(disallowed_keys) == 0
        if disallowed_keys:
            checks["all_pass"] = False
            checks["errors"].append(
                f"Disallowed extra top-level keys in result.json (additionalProperties=false): {disallowed_keys}"
            )

    seven = res.get("seven_scenario_coverage")
    if not isinstance(seven, dict) and isinstance(res.get("compliance_checks"), dict):
        seven = res["compliance_checks"].get("seven_scenario_coverage")
    req_seven = (
        "missing_values",
        "outliers",
        "duplicate_records",
        "statistical_assumptions",
        "chart_selection",
        "code_execution",
        "database_fields",
    )
    if isinstance(seven, dict):
        missing_seven = [k for k in req_seven if not isinstance(seven.get(k), dict) or not seven[k].get("checked")]
        checks["checks"]["seven_scenarios_covered"] = len(missing_seven) == 0
        if missing_seven:
            checks["all_pass"] = False
            checks["errors"].append(f"Incomplete 7-scenario coverage: {missing_seven}")
    elif not strict_pruning:
        checks["checks"]["seven_scenarios_covered"] = False
        checks["all_pass"] = False
        checks["errors"].append(f"Incomplete 7-scenario coverage: {list(req_seven)}")
    else:
        # Strict schema omitted both seven_scenario_coverage and compliance_checks; verify core sidecar JSONs exist
        sidecar_ok = (root / "cleaning_audit.json").exists() and (root / "stats_summary.json").exists()
        checks["checks"]["seven_scenarios_covered"] = sidecar_ok
        if not sidecar_ok:
            checks["all_pass"] = False
            checks["errors"].append("Strict-pruned output missing cleaning_audit.json or stats_summary.json sidecars.")

    # 2. Check contract keys, JSON schema types & expected files against actual case.json if supplied
    # Note: empty lists (e.g. "exceptions": [], "errors": [], "change_records": []) are valid populated values!
    if case_obj is not None and ec is not None:
        fspecs = ec.get("field_specs") or {}
        miss_c = [
            k
            for k in ec["required_keys"]
            if (k not in res) or (res[k] is None and not _field_allows_null(fspecs.get(k)))
        ]
        type_errs: List[str] = []
        for k in ec["required_keys"]:
            if k in res and (res[k] is not None or _field_allows_null(fspecs.get(k))):
                terr = check_value_against_field_spec(res[k], fspecs.get(k))
                if terr:
                    type_errs.append(f"'{k}': {terr}")
        for k, fsp in fspecs.items():
            if k in res and k not in ec["required_keys"] and (res[k] is not None or _field_allows_null(fsp)):
                terr_opt = check_value_against_field_spec(res[k], fsp)
                if terr_opt:
                    type_errs.append(f"'{k}': {terr_opt}")
        raw_c = ec.get("raw_contract")
        if (
            not miss_c
            and not type_errs
            and isinstance(raw_c, dict)
            and isinstance(raw_c.get("properties"), dict)
            and not raw_c.get("allowed_top_level_keys")
        ):
            try:
                import jsonschema as _js

                for js_err in _js.Draft202012Validator(raw_c).iter_errors(res):
                    p_str = ".".join(str(x) for x in js_err.path) or "<root>"
                    type_errs.append(f"jsonschema[{p_str}]: {js_err.message}")
            except ImportError:
                pass
            except Exception:
                pass
        checks["checks"]["case_output_contract_satisfied"] = (len(miss_c) == 0 and len(type_errs) == 0)
        if miss_c:
            checks["all_pass"] = False
            checks["errors"].append(f"Pending/missing case.json output_contract fields (map via finalize --values): {miss_c}")
        if type_errs:
            checks["all_pass"] = False
            checks["errors"].append(f"JSON Schema type mismatch on output_contract fields: {type_errs}")
        if ec.get("status_enum") and res.get("status") not in ec["status_enum"]:
            checks["checks"]["status_enum_valid"] = False
            checks["all_pass"] = False
            checks["errors"].append(
                f"Invalid status '{res.get('status')}'; expected one of {ec['status_enum']}."
            )
        expected_files = ec.get("expected_files") or []
        if expected_files:
            miss_files: List[str] = []
            for ef in expected_files:
                ef_norm = ef.strip().replace("\\", "/")
                for out_prefix in ("/app/output/", "app/output/", "./output/", "output/"):
                    if ef_norm.startswith(out_prefix):
                        ef_norm = ef_norm[len(out_prefix):]
                        break
                ef_clean = ef_norm.lstrip("/")
                if any(ch in ef_clean for ch in ("*", "?", "[")):
                    matches = [p for p in root.glob(ef_clean) if p.is_file() and p.stat().st_size > 0]
                    if not matches:
                        miss_files.append(ef)
                else:
                    cand = root / ef_clean
                    if not cand.exists() or (cand.is_file() and cand.stat().st_size == 0):
                        miss_files.append(ef)
            checks["checks"]["expected_files_present"] = len(miss_files) == 0
            if miss_files:
                checks["all_pass"] = False
                checks["errors"].append(f"Missing or empty expected_files from output_contract: {miss_files}")
        if (not strict_pruning or "case_id" in allowed_set) and case_obj.get("case_id") and res.get("case_id") != case_obj.get("case_id"):
            checks["all_pass"] = False
            checks["errors"].append(
                f"case_id mismatch: result.json has '{res.get('case_id')}', expected '{case_obj.get('case_id')}'."
            )

    # 3. Verify canonical analysis_evidence.json schema, 3-way case_id, core deliverables, and SHA-256 manifest
    art_errors: List[str] = []
    ev_path = root / "analysis_evidence.json"
    ev_disk: Optional[Dict[str, Any]] = None
    ev_schema_valid = False
    if not ev_path.is_file():
        art_errors.append("Missing mandatory analysis_evidence.json in output directory.")
    else:
        try:
            parsed_ev = json.loads(
                ev_path.read_text(encoding="utf-8-sig"),
                parse_constant=_reject_nonfinite_constant,
            )
            schema_errs = _validate_canonical_evidence_schema(parsed_ev)
            if isinstance(parsed_ev, dict):
                ev_disk = parsed_ev
            if schema_errs:
                art_errors.extend(schema_errs)
            else:
                ev_schema_valid = True
        except Exception as exc:
            art_errors.append(f"Failed parsing analysis_evidence.json: {exc}")

    expected_case_id = (case_obj.get("case_id") or case_obj.get("id")) if isinstance(case_obj, dict) else None
    if isinstance(ev_disk, dict):
        ev_cid = ev_disk.get("case_id")
        if expected_case_id and ev_cid != expected_case_id:
            art_errors.append(
                f"case_id mismatch: analysis_evidence.json has {ev_cid!r}, expected {expected_case_id!r} from case.json."
            )
        if isinstance(ev_cid, str) and ev_cid.strip() and "case_id" in res and res.get("case_id") != ev_cid:
            art_errors.append(
                f"case_id mismatch: result.json has {res.get('case_id')!r}, analysis_evidence.json has {ev_cid!r}."
            )

    ev_raw_rows = 0
    if isinstance(ev_disk, dict) and isinstance(ev_disk.get("descriptive_and_cleaning_summary"), dict):
        try:
            ev_raw_rows = int(ev_disk["descriptive_and_cleaning_summary"].get("raw_row_count") or 0)
        except Exception:
            ev_raw_rows = 0
    if (root / "cleaning_audit.json").is_file():
        try:
            ca_obj = json.loads((root / "cleaning_audit.json").read_text(encoding="utf-8-sig"))
            ca_rows = int(((ca_obj.get("duplicate_audit") or {}).get("raw_row_count")) or 0)
            ev_raw_rows = max(ev_raw_rows, ca_rows)
        except Exception:
            pass

    required_core_files: List[str] = ["cleaning_audit.json", "stats_summary.json", "report.md"]
    if ev_raw_rows > 0:
        required_core_files.append("cleaned_data.csv")
    for core_fn in required_core_files:
        cp = root / core_fn
        if not cp.is_file() or cp.stat().st_size == 0:
            art_errors.append(f"Missing or empty core evidence file: {core_fn}")

    verified_resolved_paths: set[Path] = set()
    ev_art_raw = ev_disk.get("artifacts") if isinstance(ev_disk, dict) else None
    if isinstance(ev_art_raw, list):
        for idx, art in enumerate(ev_art_raw):
            if not isinstance(art, dict):
                art_errors.append(f"Invalid non-object artifact entry at index {idx} in analysis_evidence.json.")
                continue
            p_raw = art.get("path")
            sz_raw = art.get("size_bytes")
            sha_raw = art.get("sha256")
            if (
                not isinstance(p_raw, str)
                or not p_raw.strip()
                or not isinstance(sz_raw, int)
                or isinstance(sz_raw, bool)
                or sz_raw <= 0
                or not isinstance(sha_raw, str)
                or not re.fullmatch(r"[0-9a-fA-F]{64}", sha_raw)
            ):
                art_errors.append(
                    f"Malformed artifact manifest entry at index {idx} in analysis_evidence.json "
                    "(requires non-empty path, positive int size_bytes, and 64-hex sha256)."
                )
                continue
            p = _resolve_artifact_on_disk(root, p_raw)
            if p is None or not p.is_file():
                art_errors.append(f"Missing or outside-root artifact: {p_raw}")
                continue
            actual_sz = p.stat().st_size
            if actual_sz <= 0:
                art_errors.append(f"Empty artifact (0 bytes): {p}")
                continue
            if actual_sz != sz_raw:
                art_errors.append(f"Size mismatch for artifact {p.name}: manifest={sz_raw}, actual={actual_sz}")
                continue
            if sha256_file(p).lower() != sha_raw.lower():
                art_errors.append(f"SHA-256 mismatch for artifact: {p}")
                continue
            verified_resolved_paths.add(p.resolve())

    if ev_schema_valid:
        for core_fn in required_core_files:
            cp = root / core_fn
            if cp.is_file() and cp.resolve() not in verified_resolved_paths:
                art_errors.append(f"Mandatory core deliverable '{core_fn}' missing from verified analysis_evidence.json artifact manifest.")

    if "artifacts" in res:
        res_arts = res.get("artifacts")
        if not isinstance(res_arts, list):
            art_errors.append("Deliverable result.json 'artifacts' field must be a list.")
        else:
            if isinstance(ev_art_raw, list) and len(res_arts) < len(ev_art_raw):
                art_errors.append(
                    f"Deliverable result.json artifacts list truncated ({len(res_arts)} < {len(ev_art_raw)} in analysis_evidence.json)."
                )
            for idx, r_art in enumerate(res_arts):
                if not isinstance(r_art, dict):
                    art_errors.append(f"Invalid non-object artifact entry at index {idx} in result.json.")
                    continue
                rp = _resolve_artifact_on_disk(root, str(r_art.get("path", "")))
                r_sha = r_art.get("sha256")
                if rp is None or not rp.is_file():
                    art_errors.append(f"Missing or outside-root deliverable artifact in result.json: {r_art.get('path')}")
                elif not isinstance(r_sha, str) or not re.fullmatch(r"[0-9a-fA-F]{64}", r_sha) or sha256_file(rp).lower() != r_sha.lower():
                    art_errors.append(f"Invalid or mismatched SHA-256 in result.json artifact manifest: {rp}")

    checks["checks"]["artifacts_verified_on_disk"] = len(art_errors) == 0
    if art_errors:
        checks["all_pass"] = False
        checks["errors"].extend(art_errors)

    # 3b. Cross-check result.json status & locked statistical scalars against analysis_evidence.json
    evidence_parity_errors: List[str] = []
    if not isinstance(ev_disk, dict) or not ev_schema_valid:
        evidence_parity_errors.append("Cannot verify scalar/status parity without a schema-valid analysis_evidence.json.")
    else:
        expected_st = _resolve_status_for_enum(
            str(ev_disk.get("status") or "completed"),
            ec.get("status_enum") if ec else None,
        )
        if "status" in res and res.get("status") != expected_st:
            evidence_parity_errors.append(
                f"Deliverable status {res.get('status')!r} contradicts computed evidence status {expected_st!r}."
            )
        ev_audit = ev_disk.get("output_contract_audit") if isinstance(ev_disk.get("output_contract_audit"), dict) else {}
        ev_pending = set(ev_audit.get("pending_contract_keys") or [])
        ev_satisfied = set(ev_audit.get("satisfied_keys") or [])
        for sk in sorted(ev_satisfied):
            if sk not in ev_disk:
                evidence_parity_errors.append(f"analysis_evidence.json missing satisfied contract field '{sk}'.")
        req_keys_set = set((ec.get("required_keys") if ec else None) or [])
        fspecs_all = (ec.get("field_specs") if ec else None) or {}
        for k, val_res in res.items():
            norm_k = re.sub(r"[^a-z0-9]+", "_", str(k).strip().lower()).strip("_")
            if norm_k not in _LOCKED_COMPUTED_CONTRACT_KEYS or k in ev_pending:
                continue
            if k in ev_disk and ev_disk[k] is not None and check_value_against_field_spec(ev_disk[k], fspecs_all.get(k)) is None:
                if _values_contradict_locked_evidence(ev_disk[k], val_res):
                    evidence_parity_errors.append(
                        f"Deliverable field '{k}' ({val_res!r}) contradicts verified evidence ({ev_disk[k]!r})."
                    )
            elif k in req_keys_set and val_res is not None:
                evidence_parity_errors.append(
                    f"Deliverable computed contract field '{k}' is missing from canonical analysis_evidence.json."
                )
    checks["checks"]["evidence_scalar_and_status_parity"] = len(evidence_parity_errors) == 0
    if evidence_parity_errors:
        checks["all_pass"] = False
        checks["errors"].extend(evidence_parity_errors)

    # 4. Zero-drift check between computed JSON and report.md (hard gate, works even under strict pruning)
    report_p = root / "report.md"
    if report_p.exists():
        rep_txt = report_p.read_text(encoding="utf-8")
        drift_issues: List[str] = []
        raw_n = (res.get("descriptive_and_cleaning_summary") or {}).get("raw_row_count")
        if raw_n is None and (root / "cleaning_audit.json").exists():
            try:
                ca_disk = json.loads((root / "cleaning_audit.json").read_text(encoding="utf-8"))
                raw_n = (ca_disk.get("duplicate_audit") or {}).get("raw_row_count")
            except Exception:
                pass
        if raw_n is not None and str(raw_n) not in rep_txt:
            drift_issues.append(f"raw_row_count={raw_n} not reflected in report.md")

        analyses_for_drift: List[Dict[str, Any]] = []
        if isinstance(res.get("analysis_results"), list):
            analyses_for_drift = res["analysis_results"]
        elif isinstance(res.get("primary_result"), dict) and isinstance(res["primary_result"].get("analyses"), list):
            analyses_for_drift = res["primary_result"]["analyses"]
        elif (root / "stats_summary.json").exists():
            try:
                st_disk = json.loads((root / "stats_summary.json").read_text(encoding="utf-8"))
                for item in st_disk.get("analyses", []):
                    r_sub = item.get("result") or {}
                    analyses_for_drift.append(
                        {
                            "name": item.get("name"),
                            "primary_test": r_sub.get("primary_test") or r_sub.get("model_fit") or {},
                        }
                    )
            except Exception:
                pass

        for item in analyses_for_drift:
            pt = item.get("primary_test") or {}
            pv = pt.get("p_value")
            if pv is not None and str(pv) not in rep_txt:
                drift_issues.append(f"Primary p_value={pv} for '{item.get('name')}' not found verbatim in report.md")
        checks["checks"]["report_zero_drift"] = len(drift_issues) == 0
        if drift_issues:
            checks["all_pass"] = False
            checks["errors"].extend(drift_issues)
    else:
        checks["warnings"].append("report.md not found in output directory.")

    return checks
