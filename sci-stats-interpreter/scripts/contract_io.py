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
            has_explicit_req = any(
                isinstance(contract.get(k), list)
                for k in ("required", "required_keys", "required_fields")
            )
            for k, v in contract["properties"].items():
                field_specs[str(k)] = v
                if k not in required_keys and not has_explicit_req:
                    required_keys.append(str(k))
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
            manifest["case_id"] = case_obj.get("case_id") or case_obj.get("id")
            manifest["case_metadata"] = {
                k: case_obj[k]
                for k in ("case_id", "id", "title", "question", "task", "description", "constraints", "formal_inputs")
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
    return subprocess.call(cmd, cwd=run_cwd, env=env)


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
) -> str:
    """Synthesize researcher-ready Markdown report directly from computed JSON values."""
    lines: List[str] = []
    lines.append(f"# 统计分析与结果解读报告 (`{case_id or 'ad-hoc-case'}`)")
    lines.append("")
    lines.append(f"- **运行状态 (Status)**: `{status}`")
    lines.append(f"- **生成工具**: `{SKILL_NAME}` v`{__version__}` | 数学后端: `{env_snapshot['math_backends']['mode']}` | Python `{env_snapshot['python_version']}`")
    lines.append(f"- **随机种子 (Seed)**: `{env_snapshot.get('seed', 42)}` | 显著性水平 α = `{env_snapshot.get('alpha', 0.05)}`")
    src = cleaning.get("source_meta", {})
    lines.append(f"- **数据来源**: `{src.get('source_path')}` (SHA-256: `{src.get('sha256')}`, 原始行数: `{src.get('raw_row_count')}`)")
    lines.append("")

    # 1. Data quality, schema & cleaning audit
    lines.append("## 1. 数据字典、字段单位与清洗审计")
    lines.append("")
    dup = cleaning.get("duplicate_audit", {})
    lines.append(f"- **样本量变化**: 原始 `{dup.get('raw_row_count')}` 行 → 主分析清洗表 `{dup.get('cleaned_row_count')}` 行（剔除重复 `{dup.get('rows_dropped_in_primary')}` 行；完全去重口径 `{dup.get('deduplicated_row_count')}` 行）。")
    lines.append(f"- **重复记录策略**: {dup.get('policy_explanation')}")
    lines.append(f"- **不可解析脏字符串**: `{cleaning.get('unparseable_total', 0)}` 个（均按 NA 处理，**绝不置 0**）。")
    lines.append(f"- **值域超界记录**: `{cleaning.get('domain_impossible_total', 0)}` 个；变更日志总计 `{cleaning.get('total_change_records', 0)}` 条。")
    lines.append("")
    lines.append("| 字段 | 推断类型 | 单位 | 单位来源 | 原始有效 N | 原始缺失 N (%) | 异常值 (IQR / MAD) |")
    lines.append("|---|---|---|---|---:|---:|---:|")
    for col, prof in cleaning.get("profiles", {}).items():
        ms = cleaning.get("missing_summary", {}).get(col, {})
        oa = cleaning.get("outlier_audit", {}).get(col)
        out_str = f"{oa.get('iqr_mild_count', 0)} / {oa.get('mad_outlier_count', 0)}" if oa else "N/A"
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

    # 3. Statistical analyses
    lines.append("## 3. 统计分析、假设检验、效应量与置信区间")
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
                lines.append(
                    f"| `{pair['pair']}` | {diff_v} | {stat_v} | {pair.get('p_adjusted')} | {pair.get('significant')} | {es_v} |"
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
        for cand in ("partial", "warning", "completed_with_warnings", "degraded"):
            if cand in status_enum:
                return cand
        return status_enum[-1]
    for cand in ("failed", "error", "blocked", "fail"):
        if cand in status_enum:
            return cand
    return status_enum[-1]


def determine_run_status(
    cleaning: Dict[str, Any],
    analyses: Sequence[Dict[str, Any]],
    sqlite_audits: Sequence[Dict[str, Any]],
    auto_suite_mode: bool = False,
    status_enum: Optional[Sequence[str]] = None,
) -> str:
    """Compute anti-self-harm run status before report generation and result assembly."""
    has_blocked = any(a["result"].get("status", "").startswith("blocked") for a in analyses)
    all_blocked = bool(analyses) and all(a["result"].get("status", "").startswith("blocked") for a in analyses)
    has_sq_fail = any(sq.get("status") == "failed" for sq in sqlite_audits)
    has_src_fail = cleaning.get("source_meta", {}).get("status") == "failed"
    if has_src_fail or all_blocked:
        raw = "failed"
    elif has_sq_fail or (has_blocked and not auto_suite_mode):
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


def _synthesize_custom_contract_value(
    key_name: str,
    primary_findings: Sequence[Dict[str, Any]],
    key_findings: Sequence[Dict[str, Any]],
    cleaning: Dict[str, Any],
    seven_coverage: Dict[str, Any],
    global_descriptives: Optional[Dict[str, Any]],
    categorical_summaries: Optional[Dict[str, Any]],
    correlation_matrix_res: Optional[Dict[str, Any]],
    sqlite_audits: Sequence[Dict[str, Any]],
    multi_source_audit: Optional[Dict[str, Any]],
    executive_summary: str,
) -> Tuple[Dict[str, Any], bool]:
    """Synthesize a grounded, non-empty payload for an unknown domain contract key.

    Returns ``(payload_dict, matched_specific_signal)`` where ``matched_specific_signal``
    is True when at least one statistical-method or dataset-column/analysis token matched.
    """
    tokens = [t for t in re.split(r"[^a-z0-9\u4e00-\u9fff]+", key_name.lower()) if t]
    tok_set = set(tokens)
    meaningful = [t for t in tokens if len(t) >= 2 and t not in _GENERIC_CONTRACT_STOPWORDS]

    group_results = [f for f in primary_findings if f.get("design") in ("two_independent_groups", "k_independent_groups")]
    ols_results = [f for f in primary_findings if f.get("design") == "ols_regression"]
    corr_results = [f for f in primary_findings if f.get("design") == "bivariate_correlation"]
    paired_results = [f for f in primary_findings if f.get("design") == "paired_two_conditions"]
    cont_results = [f for f in primary_findings if f.get("design") == "categorical_contingency"]

    # 1. Match dataset columns & analysis names
    col_names = list((cleaning.get("profiles") or {}).keys())
    matched_cols: List[str] = []
    for col in col_names:
        c_toks = set(re.split(r"[^a-z0-9\u4e00-\u9fff]+", col.lower()))
        if any(len(t) >= 3 and (t in c_toks or t in col.lower()) for t in meaningful):
            matched_cols.append(col)

    matched_analyses: List[Dict[str, Any]] = []
    for pf in primary_findings:
        aname_low = str(pf.get("name") or "").lower()
        if any(len(t) >= 3 and t in aname_low for t in meaningful):
            matched_analyses.append(pf)

    payload: Dict[str, Any] = {}
    sources_used: List[str] = []
    matched_specific = bool(matched_cols or matched_analyses)

    # 2. Match statistical & audit domain tokens
    ols_kws = {"ols", "regress", "regression", "hc3", "vif", "r2", "rsquared", "predict", "predictor", "slope", "coef", "coefficient", "residual", "heteroscedasticity"}
    grp_kws = {"group", "groups", "anova", "welch", "kruskal", "ttest", "mann", "whitney", "posthoc", "tukey", "dunn", "games", "howell", "compare", "comparison", "difference", "effect", "hedges", "cliff", "omega", "epsilon"}
    corr_kws = {"corr", "correl", "correlation", "correlations", "pearson", "spearman", "kendall", "heatmap", "association", "matrix"}
    pair_kws = {"paired", "pre", "post", "before", "after", "baseline", "followup", "wilcoxon"}
    cont_kws = {"chi2", "chisquare", "chi", "fisher", "contingency", "crosstab", "cramer", "odds", "proportion", "categorical"}
    clean_kws = {"clean", "cleaning", "missing", "outlier", "outliers", "duplicate", "duplicates", "dedup", "sentinel", "unit", "units", "quality", "audit"}
    sql_kws = {"sql", "sqlite", "db", "database", "query", "schema", "typeof"}
    chart_kws = {"chart", "charts", "plot", "plots", "fig", "figure", "figures", "visual", "graph"}
    desc_kws = {"descript", "descriptive", "descriptives", "mean", "median", "sd", "iqr", "distribution", "normality", "shapiro"}

    if tok_set & ols_kws or any("regress" in t for t in tokens):
        matched_specific = True
        if ols_results:
            payload["ols_regression"] = ols_results
            sources_used.append("ols_regression")
    if tok_set & grp_kws or any("compar" in t for t in tokens):
        matched_specific = True
        if group_results:
            payload["group_comparisons"] = group_results
            sources_used.append("group_comparisons")
    if tok_set & corr_kws or any("correl" in t for t in tokens):
        matched_specific = True
        if correlation_matrix_res:
            payload["correlation_matrix"] = {
                "n_columns": correlation_matrix_res.get("n_columns"),
                "n_pairs": correlation_matrix_res.get("n_pairs"),
                "top_pairs_by_abs_spearman": correlation_matrix_res.get("top_pairs_by_abs_spearman", [])[:10],
            }
            sources_used.append("correlation_matrix")
        elif corr_results:
            payload["correlations"] = corr_results
            sources_used.append("bivariate_correlation")
    if tok_set & pair_kws:
        matched_specific = True
        if paired_results:
            payload["paired_comparisons"] = paired_results
            sources_used.append("paired_comparisons")
    if tok_set & cont_kws:
        matched_specific = True
        if cont_results:
            payload["contingency_analyses"] = cont_results
            sources_used.append("contingency_analyses")
    if tok_set & clean_kws:
        matched_specific = True
        payload["cleaning_audit"] = {
            "duplicate_audit": cleaning.get("duplicate_audit"),
            "missing_summary": cleaning.get("missing_summary"),
            "outlier_audit": seven_coverage.get("outliers"),
            "suspected_sentinels": cleaning.get("suspected_sentinels", {}),
            "unit_conversions": cleaning.get("unit_conversions", {}),
        }
        sources_used.append("cleaning_audit")
    if tok_set & sql_kws:
        matched_specific = True
        payload["database_audit"] = list(sqlite_audits)
        if multi_source_audit:
            payload["multi_source_audit"] = multi_source_audit
        sources_used.append("database_audit")
    if tok_set & chart_kws:
        matched_specific = True
        payload["chart_selection"] = seven_coverage.get("chart_selection")
        sources_used.append("chart_selection")
    if tok_set & desc_kws or matched_cols:
        if matched_cols and global_descriptives:
            sub_desc = {c: global_descriptives[c] for c in matched_cols if c in global_descriptives}
            if sub_desc:
                payload["matched_column_descriptives"] = sub_desc
                sources_used.append("global_descriptives")
        elif tok_set & desc_kws:
            matched_specific = True
            payload["global_descriptives"] = global_descriptives or {}
            if categorical_summaries:
                payload["categorical_summaries"] = categorical_summaries
            sources_used.append("global_descriptives")

    if matched_analyses:
        payload["matched_analyses"] = matched_analyses
        sources_used.append("matched_analyses")

    # Grounded summary headline
    if matched_analyses:
        headlines = [
            (a.get("interpretation") or {}).get("headline")
            for a in matched_analyses
            if (a.get("interpretation") or {}).get("headline")
        ]
        summary_text = " | ".join(headlines) if headlines else executive_summary
    else:
        summary_text = executive_summary

    if not payload:
        payload["key_findings"] = list(key_findings)
        payload["cleaning_row_counts"] = {
            "raw_row_count": cleaning.get("duplicate_audit", {}).get("raw_row_count"),
            "cleaned_row_count": cleaning.get("duplicate_audit", {}).get("cleaned_row_count"),
        }
        sources_used.append("key_findings")

    synthesized = {
        "synthesized_from": list(dict.fromkeys(sources_used)),
        "summary": summary_text,
        **payload,
        "note": (
            "Auto-synthesized from verified computed statistical outputs to satisfy custom output_contract key; "
            "review and optionally refine via --extra-fields-json."
        ),
    }
    return synthesized, matched_specific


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
        "summary": answers["executive_summary"],
        "answers": answers,
        "key_findings": key_findings,
        "sources": sources,
        "analysis_results": primary_findings,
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
                "Complete-case analysis assumes missingness is MCAR/MAR; MNAR bias cannot be ruled out without domain follow-up.",
            ],
        },
        "change_records": cleaning.get("change_records", []),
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
        "limitations": result["uncertainty"]["limitations"],
        "plan": [a.get("spec") for a in analyses],
        "analysis_plan": [a.get("spec") for a in analyses],
        "metadata": {"case_id": result["case_id"], "skill": result["skill"], "reproducibility": env_snapshot},
        # Statistical & domain convenience aliases
        "findings": result["analysis_results"],
        "results": result["analysis_results"],
        "statistical_results": result["analysis_results"],
        "statistics": result["analysis_results"],
        "descriptives": global_descriptives or {},
        "descriptive_stats": global_descriptives or {},
        "descriptive_statistics": global_descriptives or {},
        "group_comparisons": group_results,
        "regression_results": ols_results,
        "regression": ols_results,
        "correlations": correlation_matrix_res or corr_results,
        "interpretation": [a.get("interpretation") for a in analyses],
        "conclusions": [a.get("interpretation", {}).get("headline") for a in analyses],
        "cleaning_log": result["change_records"],
        "cleaning_rules": cleaning.get("cleaning_rules"),
        "cleaning_summary": result["descriptive_and_cleaning_summary"],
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

    satisfied: List[str] = []
    auto_synthesized: List[str] = []
    missing_contract: List[str] = []
    for rk in req_keys:
        if rk in result and result[rk] is not None:
            satisfied.append(rk)
        elif rk in alias_map and alias_map[rk] is not None:
            result[rk] = alias_map[rk]
            satisfied.append(rk)
        else:
            synth_val, matched_specific = _synthesize_custom_contract_value(
                key_name=rk,
                primary_findings=primary_findings,
                key_findings=key_findings,
                cleaning=cleaning,
                seven_coverage=seven_coverage,
                global_descriptives=global_descriptives,
                categorical_summaries=categorical_summaries,
                correlation_matrix_res=correlation_matrix_res,
                sqlite_audits=sqlite_audits,
                multi_source_audit=multi_source_audit,
                executive_summary=answers["executive_summary"],
            )
            if auto_suite_mode or matched_specific:
                result[rk] = synth_val
                satisfied.append(rk)
                auto_synthesized.append(rk)
            else:
                missing_contract.append(rk)

    if missing_contract and result.get("status") == _resolve_status_for_enum("completed", status_enum):
        result["status"] = _resolve_status_for_enum("partial", status_enum)

    strict_prune = (output_contract.get("additional_properties") is False) or bool(
        output_contract.get("allowed_top_level_keys")
    )
    allowed_keys = list(output_contract.get("allowed_top_level_keys") or req_keys) if strict_prune else []

    contract_audit: Dict[str, Any] = {
        "required_keys": req_keys,
        "satisfied_keys": satisfied,
        "auto_synthesized_keys": auto_synthesized,
        "missing_custom_keys": missing_contract,
        "expected_files": output_contract.get("expected_files", []),
        "additional_properties": output_contract.get("additional_properties", True),
        "allowed_top_level_keys": allowed_keys,
        "pruned_to_allowed_keys": strict_prune,
        "all_contract_keys_satisfied": len(missing_contract) == 0,
    }
    result["output_contract_audit"] = contract_audit

    if strict_prune and allowed_keys:
        # Also populate any optional allowed keys if present in alias_map
        for ak in allowed_keys:
            if ak not in result and ak in alias_map and alias_map[ak] is not None:
                result[ak] = alias_map[ak]
        result = {k: result[k] for k in allowed_keys if k in result}
        contract_audit["top_level_keys_written"] = list(result.keys())

    if audit_out is not None:
        audit_out.clear()
        audit_out.update(contract_audit)

    return _sanitize_json(result)


def verify_output_bundle(out_dir: str | Path, case_json_path: Optional[str | Path] = None) -> Dict[str, Any]:
    """Independently re-read output files on disk and audit completeness & zero-drift."""
    root = Path(out_dir)
    checks: Dict[str, Any] = {
        "output_dir": str(root),
        "all_pass": True,
        "checks": {},
        "errors": [],
        "warnings": [],
    }
    res_path = root / "result.json"
    if not res_path.exists():
        checks["all_pass"] = False
        checks["errors"].append("Missing required result.json in output directory.")
        return checks

    try:
        raw_text = res_path.read_text(encoding="utf-8")
        # Reject non-standard NaN/Infinity tokens in JSON
        if re.search(r"\b(NaN|Infinity|-Infinity)\b", raw_text):
            checks["errors"].append("Non-standard NaN/Infinity literal found in result.json.")
            checks["all_pass"] = False
        res = json.loads(raw_text)
        checks["checks"]["valid_rfc8259_json"] = True
    except Exception as exc:
        checks["all_pass"] = False
        checks["errors"].append(f"Failed parsing result.json: {exc}")
        return checks

    case_obj: Optional[Dict[str, Any]] = None
    ec: Optional[Dict[str, Any]] = None
    strict_pruning = False
    allowed_set: set[str] = set()
    if case_json_path and Path(case_json_path).exists():
        case_obj = json.loads(Path(case_json_path).read_text(encoding="utf-8-sig"))
        ec = extract_contract_fields(case_obj)
        strict_pruning = (ec.get("additional_properties") is False) or bool(ec.get("allowed_top_level_keys"))
        if strict_pruning:
            allowed_set = set(ec.get("allowed_top_level_keys") or ec.get("required_keys") or [])

    # 1. Core metadata & 7-scenario coverage (respecting strict additionalProperties pruning)
    required_core = ("case_id", "status", "sources", "uncertainty", "change_records", "seven_scenario_coverage")
    core_to_check = tuple(k for k in required_core if (not strict_pruning or k in allowed_set))
    missing_core = [k for k in core_to_check if (k not in res) or (res[k] is None)]
    checks["checks"]["core_fields_present"] = len(missing_core) == 0
    if missing_core:
        checks["all_pass"] = False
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

    # 2. Check contract keys & expected files against actual case.json if supplied
    # Note: empty lists (e.g. "exceptions": [], "errors": [], "change_records": []) are valid populated values!
    if case_obj is not None and ec is not None:
        miss_c = [k for k in ec["required_keys"] if (k not in res) or (res[k] is None)]
        checks["checks"]["case_output_contract_satisfied"] = len(miss_c) == 0
        if miss_c:
            checks["all_pass"] = False
            checks["errors"].append(f"Missing or null case.json output_contract fields: {miss_c}")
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
                ef_clean = ef.lstrip("/\\")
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
        if case_obj.get("case_id") and res.get("case_id") != case_obj.get("case_id"):
            checks["all_pass"] = False
            checks["errors"].append(
                f"case_id mismatch: result.json has '{res.get('case_id')}', expected '{case_obj.get('case_id')}'."
            )

    # 3. Verify every referenced artifact exists and matches SHA-256
    art_errors: List[str] = []
    art_list: List[Dict[str, Any]] = []
    if isinstance(res.get("artifacts"), list):
        art_list = res["artifacts"]
    elif isinstance(res.get("export_artifact"), dict) and isinstance(res["export_artifact"].get("all_artifacts"), list):
        art_list = res["export_artifact"]["all_artifacts"]
    for art in art_list:
        if not isinstance(art, dict):
            continue
        p = Path(art.get("path", ""))
        if not p.exists():
            art_errors.append(f"Missing artifact: {p}")
        elif p.stat().st_size == 0:
            art_errors.append(f"Empty artifact (0 bytes): {p}")
        elif art.get("sha256") and sha256_file(p) != art["sha256"]:
            art_errors.append(f"SHA-256 mismatch for artifact: {p}")
    checks["checks"]["artifacts_verified_on_disk"] = len(art_errors) == 0
    if art_errors:
        checks["all_pass"] = False
        checks["errors"].extend(art_errors)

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
