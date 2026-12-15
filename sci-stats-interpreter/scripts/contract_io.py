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
    field_specs: Dict[str, Any] = {}
    expected_files: List[str] = []

    def _add_key_list(items: Any) -> None:
        if not isinstance(items, list):
            return
        for item in items:
            if isinstance(item, str) and item.strip():
                required_keys.append(item.strip())
            elif isinstance(item, dict) and item.get("name"):
                name = str(item["name"]).strip()
                if name:
                    required_keys.append(name)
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
            _add_key_list(contract.get(req_list_key))
        if isinstance(contract.get("fields"), list):
            _add_key_list(contract["fields"])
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
        _add_key_list(contract)

    # Deduplicate preserving order
    dedup_req: List[str] = []
    for k in required_keys:
        if k not in dedup_req:
            dedup_req.append(k)
    dedup_files: List[str] = []
    for f in expected_files:
        if f not in dedup_files:
            dedup_files.append(f)
    return {
        "raw_contract": contract,
        "required_keys": dedup_req,
        "field_specs": field_specs,
        "expected_files": dedup_files,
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
            k for k, v in obj.items() if isinstance(v, list) and v and all(isinstance(it, dict) for it in v[:5])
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
    """Discover case.json, task.md, data files, dictionaries, and SQLite databases."""
    root = Path(input_dir)
    manifest: Dict[str, Any] = {
        "inspected_at_utc": datetime.now(timezone.utc).isoformat(),
        "input_dir": str(root),
        "case_id": None,
        "case_json_path": None,
        "task_md_path": None,
        "resources_yaml_path": None,
        "output_contract": {"required_keys": [], "field_specs": {}, "expected_files": []},
        "tabular_files": [],
        "sqlite_databases": [],
        "dictionary_candidates": [],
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

    cpath = Path(case_json_path) if case_json_path else (root / "case.json")
    if cpath.exists():
        manifest["case_json_path"] = str(cpath)
        try:
            case_obj = json.loads(cpath.read_text(encoding="utf-8-sig"))
            manifest["case_id"] = case_obj.get("case_id") or case_obj.get("id")
            manifest["case_metadata"] = {
                k: case_obj[k]
                for k in ("case_id", "id", "title", "question", "task", "description", "constraints")
                if k in case_obj
            }
            manifest["output_contract"] = extract_contract_fields(case_obj)
        except Exception as exc:
            manifest["warnings"].append(f"Failed parsing {cpath}: {exc}")

    for p in sorted(root.rglob("*")):
        if not p.is_file():
            continue
        rel = p.relative_to(root).as_posix()
        low = p.name.lower()
        suf = p.suffix.lower()
        entry = {"path": str(p), "rel_path": rel, "size_bytes": p.stat().st_size, "sha256": sha256_file(p)}
        if low == "task.md":
            manifest["task_md_path"] = str(p)
        elif low == "resources.yaml":
            manifest["resources_yaml_path"] = str(p)
        elif suf in (".db", ".sqlite", ".sqlite3"):
            entry["sqlite_audit"] = inspect_sqlite(p, sample_rows=3)
            manifest["sqlite_databases"].append(entry)
        elif any(tok in low for tok in ("dict", "schema", "codebook", "metadata", "units")) and suf in (".json", ".csv", ".tsv", ".md", ".yaml", ".yml"):
            manifest["dictionary_candidates"].append(entry)
        elif suf in (".csv", ".tsv"):
            manifest["tabular_files"].append(entry)
        elif suf == ".json" and low != "case.json":
            jtab = _peek_json_table(p)
            if jtab is not None:
                entry.update(jtab)
                manifest["tabular_files"].append(entry)
            else:
                manifest["other_files"].append(entry)
        elif low != "case.json":
            manifest["other_files"].append(entry)

    return manifest


# ---------------------------------------------------------------------------
# 2. Reproducible standalone script & Markdown report generator
# ---------------------------------------------------------------------------


def generate_reproduce_script(
    command_args: Dict[str, Any],
    out_path: str | Path,
) -> Dict[str, Any]:
    """Write a self-contained reproducible runner script capturing exact parameters."""
    path = Path(out_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = dict(command_args)
    payload.setdefault("cwd", str(Path.cwd().resolve()))
    args_json = json.dumps(payload, ensure_ascii=False, indent=2)
    code = f'''#!/usr/bin/env python3
"""Auto-generated reproducible analysis runner for {SKILL_NAME} v{__version__}.

Re-runs the exact statistical audit with recorded parameters and random seed.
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
        print(f"ERROR: skill script not found at {{skill_script}}", file=sys.stderr)
        return 2
    orig_cwd = PARAMS.get("cwd")
    run_cwd = orig_cwd if (orig_cwd and Path(orig_cwd).is_dir()) else None
    cmd = [sys.executable, "-B", str(skill_script)] + list(PARAMS["cli_argv"])
    print("Executing:", " ".join(cmd))
    return subprocess.call(cmd, cwd=run_cwd)


if __name__ == "__main__":
    raise SystemExit(main())
'''
    path.write_text(code, encoding="utf-8")
    return {"path": str(path), "sha256": sha256_file(path), "size_bytes": path.stat().st_size}


def render_markdown_report(
    case_id: Optional[str],
    cleaning: Dict[str, Any],
    analyses: Sequence[Dict[str, Any]],
    charts: Sequence[Dict[str, Any]],
    sqlite_audits: Sequence[Dict[str, Any]],
    env_snapshot: Dict[str, Any],
    status: str,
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

    # 5. Anomalies, uncertainty & human confirmation
    lines.append("## 5. 异常说明、不确定性与需人工确认事项")
    lines.append("")
    hc = cleaning.get("human_confirmations", [])
    warns = list(cleaning.get("warnings", []))
    for a in analyses:
        res_a = a.get("result", {})
        aname = a.get("name", res_a.get("design", "analysis"))
        st_a = str(res_a.get("status", ""))
        if st_a.startswith("blocked") or st_a.startswith("partial"):
            warns.append(f"Analysis '{aname}' status='{st_a}': {res_a.get('error') or ' '.join(res_a.get('decision_trace', []))}")
        diag = res_a.get("diagnostics") or {}
        if diag.get("high_vif_warnings_gt5"):
            warns.append(f"Analysis '{aname}' detected multicollinearity (VIF > 5): {diag['high_vif_warnings_gt5']}.")
        sens_a = a.get("sensitivity") or {}
        if sens_a.get("disagreeing_scenarios"):
            warns.append(f"Analysis '{aname}' sensitivity divergence ({sens_a.get('robustness_verdict')}): {sens_a.get('disagreeing_scenarios')}.")
    if not hc and not warns:
        lines.append("- 未检出高风险清洗/统计假设异常或未决人工确认项；所有观测值均满足当前规则约束。")
    else:
        for w in warns:
            lines.append(f"- **[警告]** {w}")
        for h in hc:
            lines.append(f"- **[需人工确认 · {h.get('category')}]** {h.get('issue')} → 处理方式: {h.get('action')}")
    lines.append("")
    lines.append("### 适用边界与不适用声明")
    lines.append("- 本结果仅覆盖数据清洗审计、描述统计、假设驱动推断统计、效应量、置信区间与结果解读。")
    lines.append("- 不负责实验方案设计、前瞻性样本量估算或因果机制推断；观察性数据相关性不等同于因果关系。")
    lines.append("- 若需复算，请直接运行随附的 `reproduce_analysis.py` 并在同版本 Python 环境下核验 `stats_summary.json` 与 `cleaning_audit.json`。")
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
) -> Dict[str, Any]:
    """Assemble contract-compliant /app/output/result.json with 7-category coverage."""
    has_blocked = any(a["result"].get("status", "").startswith("blocked") for a in analyses)
    has_sq_fail = any(sq.get("status") == "failed" for sq in sqlite_audits)
    has_src_fail = cleaning.get("source_meta", {}).get("status") == "failed"
    if has_src_fail or (analyses and all(a["result"].get("status", "").startswith("blocked") for a in analyses)):
        status = "failed"
    elif has_blocked or has_sq_fail or cleaning.get("human_confirmations"):
        status = "partial" if (has_blocked or has_sq_fail) else "completed_with_caveats"
    else:
        status = "completed"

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
            "sensitivity_verdict": (a.get("sensitivity") or {}).get("robustness_verdict"),
            "interpretation": a.get("interpretation"),
        }
        for a in analyses
    ]

    analysis_warnings: List[str] = list(cleaning.get("warnings", []))
    for a in analyses:
        res_a = a.get("result", {})
        aname = a.get("name", res_a.get("design", "analysis"))
        st_a = str(res_a.get("status", ""))
        if st_a.startswith("blocked") or st_a.startswith("partial"):
            analysis_warnings.append(
                f"Analysis '{aname}' status='{st_a}': {res_a.get('error') or ' '.join(res_a.get('decision_trace', []))}"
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

    result: Dict[str, Any] = {
        "case_id": case_id or "unspecified_case_id",
        "skill": {"name": SKILL_NAME, "version": __version__},
        "status": status,
        "summary": " | ".join(
            a.get("interpretation", {}).get("headline", "") for a in analyses if a.get("interpretation")
        )
        or "Completed data audit without inferential analysis.",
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
        },
        "seven_scenario_coverage": seven_coverage,
        "uncertainty": {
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

    # Apply explicit case-specific extra fields if provided
    if extra_fields:
        for k, v in extra_fields.items():
            result[k] = v

    # Map common output_contract alias keys automatically if requested by /input/case.json
    req_keys = output_contract.get("required_keys", [])
    alias_map = {
        "findings": result["analysis_results"],
        "results": result["analysis_results"],
        "statistical_results": result["analysis_results"],
        "statistics": result["analysis_results"],
        "interpretation": [a.get("interpretation") for a in analyses],
        "conclusions": [a.get("interpretation", {}).get("headline") for a in analyses],
        "cleaning_log": result["change_records"],
        "cleaning_rules": cleaning.get("cleaning_rules"),
        "data_quality": seven_coverage,
        "anomalies": {
            "warnings": cleaning.get("warnings", []),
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
        "figures": seven_coverage["chart_selection"]["rendered_files"],
    }
    satisfied: List[str] = []
    missing_contract: List[str] = []
    for rk in req_keys:
        if rk in result:
            satisfied.append(rk)
        elif rk in alias_map:
            result[rk] = alias_map[rk]
            satisfied.append(rk)
        else:
            missing_contract.append(rk)

    if missing_contract and result.get("status") == "completed":
        result["status"] = "partial"

    result["output_contract_audit"] = {
        "required_keys": req_keys,
        "satisfied_keys": satisfied,
        "missing_custom_keys": missing_contract,
        "expected_files": output_contract.get("expected_files", []),
        "all_contract_keys_satisfied": len(missing_contract) == 0,
    }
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

    # 1. Core metadata & 7-scenario coverage
    required_core = ("case_id", "status", "sources", "uncertainty", "change_records", "seven_scenario_coverage")
    missing_core = [k for k in required_core if k not in res]
    checks["checks"]["core_fields_present"] = len(missing_core) == 0
    if missing_core:
        checks["all_pass"] = False
        checks["errors"].append(f"Missing core fields in result.json: {missing_core}")

    seven = res.get("seven_scenario_coverage", {})
    req_seven = (
        "missing_values",
        "outliers",
        "duplicate_records",
        "statistical_assumptions",
        "chart_selection",
        "code_execution",
        "database_fields",
    )
    missing_seven = [k for k in req_seven if not isinstance(seven.get(k), dict) or not seven[k].get("checked")]
    checks["checks"]["seven_scenarios_covered"] = len(missing_seven) == 0
    if missing_seven:
        checks["all_pass"] = False
        checks["errors"].append(f"Incomplete 7-scenario coverage: {missing_seven}")

    # 2. Check contract keys & expected files against actual case.json if supplied
    if case_json_path and Path(case_json_path).exists():
        case_obj = json.loads(Path(case_json_path).read_text(encoding="utf-8-sig"))
        ec = extract_contract_fields(case_obj)
        miss_c = [k for k in ec["required_keys"] if k not in res]
        checks["checks"]["case_output_contract_satisfied"] = len(miss_c) == 0
        if miss_c:
            checks["all_pass"] = False
            checks["errors"].append(f"Missing case.json output_contract fields: {miss_c}")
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
    for art in res.get("artifacts", []):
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

    # 4. Zero-drift check between result.json and report.md (hard gate)
    report_p = root / "report.md"
    if report_p.exists():
        rep_txt = report_p.read_text(encoding="utf-8")
        drift_issues: List[str] = []
        raw_n = res.get("descriptive_and_cleaning_summary", {}).get("raw_row_count")
        if raw_n is not None and str(raw_n) not in rep_txt:
            drift_issues.append(f"raw_row_count={raw_n} not reflected in report.md")
        for item in res.get("analysis_results", []):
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
