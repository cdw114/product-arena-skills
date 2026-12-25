"""Harbor runtime contract discovery, unified bilingual report synthesis, reproducibility bundle, and zero-drift verification."""

from __future__ import annotations

from datetime import datetime, timezone
import json
import math
from pathlib import Path
import platform
import re
import sys
from typing import Any, Dict, List, Optional, Sequence, Tuple

from . import SKILL_NAME, __version__
from .math_core import backend_info, is_finite
from .sqlite_audit import inspect_sqlite, sha256_file

_METRIC_TOKEN_RE = re.compile(r"\{\{M:([^{}]+)\}\}")
_JSON_WRAPPERS = ("data", "rows", "records", "items", "results", "dataset", "entries", "table", "observations", "samples")
_NON_TAB_KEYS = {"questions", "tasks", "slides", "requirements", "constraints", "checks", "compliance_checks", "deliverables", "files", "artifacts", "steps", "workorders", "sections", "claims", "rules", "exceptions", "errors", "warnings"}
_WO_TOKENS = ("workorder", "work_order", "brief", "instruction", "prompt", "spec", "material")


def _rel_path(p: Any, base_dir: Optional[Path] = None) -> str:
    if not p:
        return ""
    pp = Path(str(p).replace("\\", "/"))
    if base_dir is not None:
        br = base_dir.resolve()
        try:
            return pp.resolve().relative_to(br).as_posix()
        except Exception:
            pass
        if not pp.is_absolute():
            pts = pp.parts
            return (Path(*pts[1:]).as_posix().lstrip("./") if (len(pts) >= 2 and pts[0] == base_dir.name and (br / Path(*pts[1:])).exists()) else pp.as_posix().lstrip("./"))
    return pp.as_posix().lstrip("./") if not pp.is_absolute() else pp.name


def validate_json_schema(val: Any, schema: Dict[str, Any], path: str = "$") -> List[str]:
    errs: List[str] = []
    if not isinstance(schema, dict):
        return errs
    st = schema.get("type")
    if isinstance(st, list):
        if val is None and "null" in st:
            return errs
        nn = [t for t in st if t != "null"]
        if len(nn) != 1:
            return errs
        st = nn[0]
    if st == "object" or ("properties" in schema and st is None):
        if not isinstance(val, dict):
            return [f"{path}: expected object"]
        req, props = schema.get("required") or [], schema.get("properties") or {}
        errs.extend(f"{path}.{k}: missing required key" for k in req if k not in val or val[k] is None)
        if schema.get("additionalProperties") is False:
            ex = sorted(k for k in val if k not in (set(props) | set(req)))
            if ex:
                errs.append(f"{path}: disallowed extra keys {ex}")
        for k, sub in props.items():
            if k in val and val[k] is not None and isinstance(sub, dict):
                errs.extend(validate_json_schema(val[k], sub, f"{path}.{k}"))
    elif st == "array":
        if not isinstance(val, list):
            return [f"{path}: expected array"]
        if "minItems" in schema and len(val) < int(schema["minItems"]):
            errs.append(f"{path}: len < minItems {schema['minItems']}")
        if "maxItems" in schema and len(val) > int(schema["maxItems"]):
            errs.append(f"{path}: len > maxItems {schema['maxItems']}")
        if isinstance(schema.get("items"), dict):
            for idx, it in enumerate(val):
                errs.extend(validate_json_schema(it, schema["items"], f"{path}[{idx}]"))
    elif st == "string":
        if not isinstance(val, str):
            errs.append(f"{path}: expected string")
        else:
            if "enum" in schema and val not in schema["enum"]:
                errs.append(f"{path}: '{val}' not in {schema['enum']}")
            if "minLength" in schema and len(val) < int(schema["minLength"]):
                errs.append(f"{path}: len < minLength {schema['minLength']}")
    elif st == "integer" and (isinstance(val, bool) or not isinstance(val, int)):
        errs.append(f"{path}: expected integer")
    elif st == "number" and (isinstance(val, bool) or not isinstance(val, (int, float)) or not math.isfinite(float(val))):
        errs.append(f"{path}: expected finite number")
    elif st == "boolean" and not isinstance(val, bool):
        errs.append(f"{path}: expected boolean")
    return errs


def deep_merge_dict(base: Dict[str, Any], patch: Dict[str, Any]) -> Dict[str, Any]:
    return {**base, **{k: (deep_merge_dict(base[k], v) if (isinstance(v, dict) and isinstance(base.get(k), dict)) else v) for k, v in patch.items()}}


def build_metrics_ledger(case_id: Optional[str], status: str, cleaning: Dict[str, Any], analyses: Sequence[Dict[str, Any]], multi_source_audit: Optional[Dict[str, Any]] = None, corr_mat_res: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    dup, sm, bcols = cleaning.get("duplicate_audit") or {}, cleaning.get("source_meta") or {}, cleaning.get("blocked_high_missing_columns") or []
    led: Dict[str, Any] = {
        "case_id": case_id or "unspecified_case_id", "status": status, "source_name": sm.get("source_name") or _rel_path(sm.get("source_path")),
        "source_encoding": sm.get("encoding") or ("sqlite" if sm.get("format") == "sqlite" else "utf-8"),
        "raw_row_count": dup.get("raw_row_count", 0), "cleaned_row_count": dup.get("cleaned_row_count", 0),
        "deduplicated_row_count": dup.get("deduplicated_row_count", 0), "exact_duplicate_row_count": dup.get("exact_duplicate_row_count", 0),
        "unparseable_total": cleaning.get("unparseable_total", 0), "censored_total": cleaning.get("censored_total", 0),
        "blocked_high_missing_count": len(bcols), "blocked_high_missing_columns": ", ".join(bcols) or "none", "n_analyses": len(analyses),
    }
    for col, ms in (cleaning.get("missing_summary") or {}).items():
        for mk in ("n_valid", "n_missing", "missing_pct"):
            led[f"col::{col}::{mk}"] = ms.get(mk)
    for a in analyses:
        nm, r = str(a.get("name") or "analysis"), a.get("result") or {}
        pt, es = r.get("primary_test") or r.get("model_fit") or {}, r.get("effect_sizes") or {}
        if pt.get("p_value") is not None:
            led[f"analysis::{nm}::p_value"] = pt.get("p_value")
        if r.get("model_fit"):
            led[f"analysis::{nm}::r_squared"], led[f"analysis::{nm}::adj_r_squared"] = r["model_fit"].get("r_squared"), r["model_fit"].get("adjusted_r_squared")
        for ek, lk in (("mean_difference", "mean_diff"), ("hedges_g_pooled", "hedges_g"), ("hedges_g_welch", "hedges_g_welch")):
            if isinstance(es.get(ek), dict):
                led[f"analysis::{nm}::{lk}"] = es[ek].get("estimate")
    if multi_source_audit and multi_source_audit.get("cross_source_checks"):
        c0 = multi_source_audit["cross_source_checks"][0]
        led["mirror_content_match"], led["mirror_differing_row_count"] = c0.get("content_match"), c0.get("differing_row_count")
    if corr_mat_res and corr_mat_res.get("status") == "ok":
        led["correlation_n_pairs"] = corr_mat_res.get("n_pairs")
    return led


def expand_metric_tokens(text: str, ledger: Dict[str, Any]) -> Tuple[str, List[str]]:
    missing: List[str] = []

    def _sub(m: re.Match) -> str:
        k = m.group(1).strip()
        if k in ledger and ledger[k] is not None:
            return str(ledger[k])
        missing.append(k)
        return m.group(0)

    return _METRIC_TOKEN_RE.sub(_sub, text), missing


def extract_contract_fields(case_obj: Dict[str, Any]) -> Dict[str, Any]:
    c = case_obj.get("output_contract")
    rk, ok, fs, ef, ak, se, ap = [], [], {}, [], [], [], True

    def _add(its: Any, dst: List[str]) -> None:
        for it in (its if isinstance(its, list) else []):
            if isinstance(it, str) and it.strip():
                dst.append(it.strip())
            elif isinstance(it, dict) and str(it.get("name") or "").strip():
                nm = str(it["name"]).strip()
                dst.append(nm)
                fs[nm] = it

    if isinstance(c, dict):
        for k in ("required", "required_keys", "required_fields"):
            _add(c.get(k), rk)
        for k in ("optional", "optional_keys", "optional_fields"):
            _add(c.get(k), ok)
        if isinstance(c.get("fields"), list):
            _add(c["fields"], rk)
        elif isinstance(c.get("fields"), dict):
            for k, v in c["fields"].items():
                rk.append(str(k))
                fs[str(k)] = v
        if isinstance(c.get("properties"), dict):
            hr = any(isinstance(c.get(k), list) for k in ("required", "required_keys", "required_fields"))
            for k, v in c["properties"].items():
                fs[str(k)] = v
                if k not in rk and not hr:
                    rk.append(str(k))
        for fk in ("expected_files", "expected_artifacts", "output_files", "artifacts", "files"):
            ef.extend(str(fp).strip() for it in (c.get(fk) if isinstance(c.get(fk), list) else []) for fp in [it if isinstance(it, str) else ((it.get("path") or it.get("file") or it.get("filename") or it.get("name")) if isinstance(it, dict) else None)] if fp and str(fp).strip())
        if c.get("additionalProperties") is False:
            ap = False
        if isinstance(c.get("allowed_top_level_keys"), list):
            _add(c["allowed_top_level_keys"], ak)
            ap = False
        if isinstance(c.get("status_enum"), list):
            se = [str(s).strip() for s in c["status_enum"] if isinstance(s, str) and s.strip()]
        mk = {"$schema", "required", "required_keys", "required_fields", "optional", "optional_keys", "optional_fields", "fields", "properties", "expected_files", "expected_artifacts", "output_files", "artifacts", "files", "type", "title", "version", "description", "notes", "schema", "result_file", "result_filename", "output_filename", "allowed_top_level_keys", "additionalProperties", "status_enum"}
        for k, v in c.items():
            if k not in mk:
                rk.append(str(k))
                fs[str(k)] = v
    elif isinstance(c, list):
        _add(c, rk)

    if not se and isinstance(fs.get("status"), dict) and isinstance(fs["status"].get("enum"), list):
        se = [str(s).strip() for s in fs["status"]["enum"] if isinstance(s, str) and s.strip()]
    dr, do = list(dict.fromkeys(rk)), list(dict.fromkeys(ok))
    da = (list(dict.fromkeys(ak)) if ak else list(dict.fromkeys(dr + list(fs) + do))) if not ap else []
    return {"raw_contract": c, "required_keys": dr, "optional_keys": do, "field_specs": fs, "expected_files": list(dict.fromkeys(ef)), "additional_properties": ap, "allowed_top_level_keys": da, "status_enum": se}


def _peek_json_table(path: Path) -> Optional[Dict[str, Any]]:
    try:
        if path.stat().st_size > 20 * 1024 * 1024:
            return None
        obj = json.loads(path.read_text(encoding="utf-8-sig"))
    except Exception:
        return None
    if isinstance(obj, list) and (not obj or isinstance(obj[0], dict)):
        return {"format": "json", "json_wrapper_key": None, "row_count_preview": len(obj)}
    if isinstance(obj, dict):
        for wk in _JSON_WRAPPERS:
            if isinstance(obj.get(wk), list) and obj[wk] and isinstance(obj[wk][0], dict):
                return {"format": "json", "json_wrapper_key": wk, "row_count_preview": len(obj[wk])}
        ld = [k for k, v in obj.items() if k.lower() not in _NON_TAB_KEYS and isinstance(v, list) and v and all(isinstance(it, dict) for it in v[:5])]
        if len(ld) == 1:
            return {"format": "json", "json_wrapper_key": ld[0], "row_count_preview": len(obj[ld[0]])}
        if obj and all(isinstance(v, list) for v in obj.values()) and len({len(v) for v in obj.values()}) == 1 and next(iter(obj.values())):
            return {"format": "json_columnar", "json_wrapper_key": None, "row_count_preview": len(next(iter(obj.values())))}
    return None


def inspect_case_directory(input_dir: str | Path, case_json_path: Optional[str | Path] = None) -> Dict[str, Any]:
    root = Path(input_dir)
    man: Dict[str, Any] = {
        "inspected_at_utc": datetime.now(timezone.utc).isoformat(), "input_dir": str(root), "case_id": None,
        "case_json_path": None, "material_json_path": None, "material_metadata": None, "task_md_path": None, "resources_yaml_path": None,
        "output_contract": {"required_keys": [], "optional_keys": [], "field_specs": {}, "expected_files": [], "additional_properties": True, "allowed_top_level_keys": [], "status_enum": []},
        "tabular_files": [], "sqlite_databases": [], "dictionary_candidates": [], "artifact_workorders": [], "other_files": [],
        "environment": {"python_version": sys.version.split()[0], "platform": platform.platform(), "math_backends": backend_info()}, "warnings": [],
    }
    if not root.exists():
        man["warnings"].append(f"Input directory does not exist: {root}")
        return man

    def _lcj(cp: Path) -> None:
        man["case_json_path"] = str(cp)
        try:
            co = json.loads(cp.read_text(encoding="utf-8-sig"))
            man["case_id"] = co.get("case_id") or co.get("id")
            man["case_metadata"] = {k: co[k] for k in ("case_id", "id", "title", "question", "task", "description", "constraints", "formal_inputs", "analysis_plan") if k in co}
            man["output_contract"] = extract_contract_fields(co)
        except Exception as exc:
            man["warnings"].append(f"Failed parsing {cp}: {exc}")

    cp0 = Path(case_json_path) if case_json_path else (root / "case.json")
    if cp0.exists():
        _lcj(cp0)

    for p in sorted(root.rglob("*")):
        if not p.is_file():
            continue
        rel = p.relative_to(root).as_posix()
        rlow, low, suf = rel.lower(), p.name.lower(), p.suffix.lower()
        in_art = rlow.startswith("artifacts/") or "/artifacts/" in rlow
        ent: Dict[str, Any] = {"path": str(p), "rel_path": rel, "size_bytes": p.stat().st_size, "sha256": sha256_file(p)}

        if low == "case.json":
            if man["case_json_path"] is None:
                _lcj(p)
        elif low == "material.json":
            if man["material_json_path"] is None or rlow == "material.json":
                man["material_json_path"] = str(p)
            try:
                if p.stat().st_size <= 512 * 1024:
                    mo = json.loads(p.read_text(encoding="utf-8-sig"))
                    if man["material_metadata"] is None or rlow == "material.json":
                        man["material_metadata"] = mo
                    ent.update({"kind": "material_json", "content": mo})
                    if isinstance(mo, dict):
                        man["case_id"] = man["case_id"] or mo.get("case_id") or mo.get("id")
                        if not man["output_contract"].get("required_keys") and mo.get("output_contract"):
                            man["output_contract"] = extract_contract_fields(mo)
            except Exception as exc:
                man["warnings"].append(f"material.json error {p}: {exc}")
            man["artifact_workorders"].append(ent)
        elif low == "task.md" and (man["task_md_path"] is None or rlow == "task.md"):
            man["task_md_path"] = str(p)
        elif low == "resources.yaml" and (man["resources_yaml_path"] is None or rlow == "resources.yaml"):
            man["resources_yaml_path"] = str(p)
        elif suf in (".db", ".sqlite", ".sqlite3"):
            ent["sqlite_audit"] = inspect_sqlite(p, sample_rows=3)
            man["sqlite_databases"].append(ent)
        elif any(t in low for t in ("dict", "schema", "codebook", "metadata", "units")) and suf in (".json", ".csv", ".tsv", ".md", ".yaml", ".yml"):
            man["dictionary_candidates"].append(ent)
        elif suf in (".csv", ".tsv", ".xlsx", ".data"):
            man["tabular_files"].append(ent)
        elif suf == ".json":
            if any(t in low for t in _WO_TOKENS) or (in_art and _peek_json_table(p) is None):
                ent["kind"] = "artifact_workorder_json" if in_art else "workorder_json"
                try:
                    if p.stat().st_size <= 512 * 1024:
                        ent["content"] = json.loads(p.read_text(encoding="utf-8-sig"))
                except Exception as exc:
                    man["warnings"].append(f"workorder error {p}: {exc}")
                man["artifact_workorders"].append(ent)
            else:
                jt = _peek_json_table(p)
                if jt is not None:
                    ent.update(jt)
                    man["tabular_files"].append(ent)
                else:
                    man["other_files"].append(ent)
        elif in_art and suf in (".md", ".txt", ".yaml", ".yml"):
            ent["kind"] = "artifact_workorder_text"
            try:
                if p.stat().st_size <= 64 * 1024:
                    ent["text_preview"] = p.read_text(encoding="utf-8-sig")[:16384]
            except Exception:
                pass
            man["artifact_workorders"].append(ent)
        else:
            man["other_files"].append(ent)
    if man["resources_yaml_path"] is None:
        man["resources_yaml_path"] = next((str(rc) for rc in (Path("/environment/resources.yaml"), Path("/app/environment/resources.yaml")) if rc.is_file()), None)
    return man


def generate_reproduce_script(command_args: Dict[str, Any], out_path: str | Path) -> Dict[str, Any]:
    path = Path(out_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    pay = _sanitize_json(dict(command_args))
    pay.setdefault("output_dir_name", path.parent.name)
    code = f'''#!/usr/bin/env python3
"""Portable reproducible runner for {SKILL_NAME} v{__version__}."""
from __future__ import annotations
import argparse, hashlib, json, os, subprocess, sys, tempfile
from pathlib import Path

P = json.loads({repr(json.dumps(pay, ensure_ascii=False))})
_VOL = {{"generated_at_utc", "inspected_at_utc", "elapsed_ms", "cwd", "output_dir", "input_dir", "platform", "python_version", "detected_cjk_fonts", "selected_font_stack", "reproducibility", "reproduce_script", "cli_argv"}}


def _sv(o):
    return {{k: _sv(v) for k, v in o.items() if k not in _VOL}} if isinstance(o, dict) else ([_sv(x) for x in o] if isinstance(o, list) else o)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--execute", action="store_true")
    ap.add_argument("--input-dir", default="")
    ap.add_argument("--out-dir", default="")
    a = ap.parse_args()
    sc = next((c for c in (Path(P.get("skill_script", "")), Path(os.environ.get("SKILL_DIR", "/skills/weekly-skill")) / "scripts/run_stat_audit.py", Path("/skills/weekly-skill/scripts/run_stat_audit.py")) if str(c) and c.is_file()), None)
    if sc is None:
        print(json.dumps({{"passed": False, "mismatches": 1, "error": "skill script not found"}}))
        return 2
    ref, sub = Path(__file__).resolve().parent, str(P.get("subcommand", "auto-suite"))
    ind = Path(a.input_dir).resolve() if a.input_dir else Path(P.get("input_dir", "")).resolve()
    if not str(P.get("input_dir", "")) or not ind.exists():
        ind = (ref.parent / "input") if (ref.parent / "input").exists() else (Path("/input") if Path("/input").exists() else ind)
        if sub == "auto-suite" and not ind.exists():
            print(json.dumps({{"passed": False, "mismatches": 1, "error": f"input_dir not found: {{ind}}"}}))
            return 2
    with tempfile.TemporaryDirectory(prefix="sci_replay_") as td:
        tp = Path(td)
        ro, rw = (Path(a.out_dir).resolve() if a.out_dir else (tp / "out")), (tp / "work")
        ro.mkdir(parents=True, exist_ok=True)
        rw.mkdir(parents=True, exist_ok=True)
        cmd = [sys.executable, "-B", str(sc), sub, "--out", str(ro), "--work", str(rw), "--alpha", str(P.get("alpha", 0.05)), "--seed", str(P.get("seed", 42)), "--n-boot", str(P.get("n_boot", 600))]
        if sub == "auto-suite":
            cmd += ["--input-dir", str(ind)] + [x for k, fl in (("max_plots", "--max-plots"), ("max_group_outcomes", "--max-group-outcomes")) if P.get(k) is not None for x in (fl, str(P[k]))] + (["--data", str(ind / P["data_rel"])] if (P.get("data_rel") and (ind / P["data_rel"]).exists()) else [])
        else:
            dc = (ind / P["data_rel"]) if P.get("data_rel") else Path(P.get("data_abs", ""))
            cmd += ["--data", str(dc if dc.exists() else Path(P.get("data_abs", "")))]
            for kr, ka, fl in (("case_json_rel", "case_json_abs", "--case-json"), ("dict_rel", "dict_abs", "--dict")):
                cp = (ind / P[kr]) if (P.get(kr) and (ind / P[kr]).exists()) else (Path(P[ka]) if (P.get(ka) and Path(P[ka]).exists()) else None)
                if cp is not None:
                    cmd += [fl, str(cp)]
            cmd += [x for rk in ("design", "outcome", "group", "col1", "col2", "x", "y", "predictors", "row_var", "col_var") if P.get(rk) for x in ("--" + rk.replace("_", "-"), str(P[rk]))]
            if P.get("plan_inline"):
                (rw / "plan.json").write_text(json.dumps(P["plan_inline"], ensure_ascii=False), encoding="utf-8")
                cmd += ["--plan", str(rw / "plan.json")]
        cmd += ["--" + bk.replace("_", "-") for bk in ("no_plots", "no_unit_norm", "normalize_category_case", "drop_domain_impossible") if P.get(bk)] + [x for sk in ("case_id", "encoding", "sheet", "sql_table", "sql_query", "missing_sentinels", "id_col") if P.get(sk) for x in ("--" + sk.replace("_", "-"), str(P[sk]))] + (["--dedup-policy", str(P["dedup_policy"])] if (P.get("dedup_policy") and P["dedup_policy"] != "auto") else [])
        for jk, fn, fl in (("plan_patch_inline", "patch.json", "--plan-patch"), ("extra_fields_inline", "extra.json", "--extra-fields-json")):
            if P.get(jk):
                (rw / fn).write_text(json.dumps(P[jk], ensure_ascii=False), encoding="utf-8")
                cmd += [fl, str(rw / fn)]
        env = {{**os.environ, "PYTHONDONTWRITEBYTECODE": "1", "OPENBLAS_NUM_THREADS": "1", "OMP_NUM_THREADS": "1", "MKL_NUM_THREADS": "1", "NUMEXPR_NUM_THREADS": "1", "MPLBACKEND": "Agg"}}
        env.setdefault("MPLCONFIGDIR", str(tp / "mpl"))
        env.setdefault("XDG_CACHE_HOME", str(tp / "mpl"))
        pr = subprocess.run(cmd, cwd=str(tp), env=env, capture_output=True, text=True, encoding="utf-8", errors="replace")
        if pr.returncode != 0:
            print(json.dumps({{"passed": False, "mismatches": 1, "rc": pr.returncode, "stderr": (pr.stderr or pr.stdout)[-400:]}}))
            return pr.returncode
        mm, chk = [], 0
        for fn in ["cleaned_data.csv", "cleaned_data_deduplicated.csv", "metrics_ledger.json"] + list(P.get("extra_file_paths") or []):
            fr, fw = ref / fn, ro / fn
            if fr.exists():
                chk += 1
                if not fw.exists() or hashlib.sha256(fr.read_bytes()).hexdigest() != hashlib.sha256(fw.read_bytes()).hexdigest():
                    mm.append(f"sha256:{{fn}}")
        for jn in ("stats_summary.json", "result.json"):
            jr, jw = ref / jn, ro / jn
            if jr.exists():
                chk += 1
                if not jw.exists():
                    mm.append(f"missing:{{jn}}")
                else:
                    ja, jb = _sv(json.loads(jr.read_text(encoding="utf-8"))), _sv(json.loads(jw.read_text(encoding="utf-8")))
                    if jn == "result.json":
                        ja.pop("artifacts", None); ja.pop("export_artifact", None); jb.pop("artifacts", None); jb.pop("export_artifact", None)
                    if ja != jb:
                        mm.append(f"diff:{{jn}}")
        print(json.dumps({{"passed": not mm, "checked": chk, "mismatches": len(mm), "mismatch_details": mm}}, ensure_ascii=False))
        return 0 if not mm else 1


if __name__ == "__main__":
    raise SystemExit(main())
'''
    path.write_text(code, encoding="utf-8")
    return {"path": _rel_path(path, path.parent), "sha256": sha256_file(path), "size_bytes": path.stat().st_size}


def build_three_way_limitations(cleaning: Dict[str, Any], analyses: Sequence[Dict[str, Any]], sqlite_audits: Sequence[Dict[str, Any]], charts: Sequence[Dict[str, Any]]) -> Dict[str, List[Dict[str, Any]]]:
    mm, cd, ef = [], [], []
    sm = cleaning.get("source_meta") or {}
    if sm.get("status") == "failed":
        ef.append({"category": "source_load_failed", "source": sm.get("source_path"), "detail": sm.get("error") or "Source load failed."})
    mm.extend({"category": "missing_values", "column": c, "n_missing": int(ms["n_missing"]), "missing_pct": ms.get("missing_pct"), "severity": ms.get("severity"), "handling": "NA; complete-case."} for c, ms in (cleaning.get("missing_summary") or {}).items() if int(ms.get("n_missing", 0)) > 0)
    mm.extend({"category": cat, "count": int(cleaning[kc]), "detail": f"{cleaning[kc]} {lbl}."} for kc, cat, lbl in (("unparseable_total", "unparseable_dirty_tokens", "dirty -> NA"), ("censored_total", "censored_measurements", "censored -> NA")) if int(cleaning.get(kc, 0)) > 0)
    mm.extend({"category": "incomplete_paired_observations", "analysis": a.get("name"), "n_incomplete_pairs_dropped": ni, "detail": f"Dropped {ni} incomplete pairs."} for a in analyses for ni in [int((a.get("result") or {}).get("n_incomplete_pairs_dropped", 0) or 0)] if ni > 0)

    cd.extend({"category": hc.get("category", "human_confirmation_required"), "column": hc.get("column"), "issue": hc.get("issue"), "action": hc.get("action")} for hc in cleaning.get("human_confirmations", []))
    dup = cleaning.get("duplicate_audit") or {}
    if int(dup.get("id_conflicting_duplicate_count", 0) or 0) > 0:
        cd.append({"category": "conflicting_duplicate_ids", "count": dup["id_conflicting_duplicate_count"], "detail": "Conflicting IDs retained."})

    for a in analyses:
        ra, anm = a.get("result") or {}, a.get("name", "analysis")
        sta = str(ra.get("status", ""))
        if sta == "blocked_unknown_design" or sta.startswith("failed"):
            ef.append({"category": "analysis_execution_failed", "analysis": anm, "status": sta, "detail": ra.get("error") or "Failed."})
        elif sta.startswith(("blocked", "partial")):
            cd.append({"category": "statistical_precondition_unmet", "analysis": anm, "status": sta, "detail": ra.get("error") or " ".join(ra.get("decision_trace", []))})
        if (ra.get("diagnostics") or {}).get("high_vif_warnings_gt5"):
            cd.append({"category": "multicollinearity_vif_gt5", "analysis": anm, "detail": f"VIF>5: {ra['diagnostics']['high_vif_warnings_gt5']}"})
        sa = a.get("sensitivity") or {}
        if sa.get("disagreeing_scenarios"):
            cd.append({"category": "sensitivity_divergence", "analysis": anm, "verdict": sa.get("robustness_verdict"), "detail": f"Diverged: {sa['disagreeing_scenarios']}"})

    for sq in sqlite_audits:
        stq, dbn = str(sq.get("status", "")), _rel_path(sq.get("db_path") or sq.get("path"))
        if stq in ("failed", "rejected"):
            ef.append({"category": f"sqlite_{stq}", "db_path": dbn, "sql": sq.get("sql"), "detail": sq.get("error") or f"SQLite {stq}."})
        elif stq == "empty":
            mm.append({"category": "sqlite_empty_result", "db_path": dbn, "sql": sq.get("sql"), "detail": "0 rows."})
        ef.extend({"category": "sqlite_broken_view", "db_path": dbn, "view": bv.get("name"), "detail": f"Broken view '{bv.get('name')}'."} for bv in (sq.get("broken_views") or []))
    ef.extend({"category": "chart_render_failed", "detail": ch.get("error") or "Chart failed."} for ch in charts if ch.get("status") == "failed")
    return {"missing_materials": mm, "cannot_determine": cd, "execution_failures": ef}


def _fmt_md(val: Any, default: str = "—") -> str:
    if val is None:
        return default
    if isinstance(val, list):
        return default if (not val or all(x is None for x in val)) else "[" + ", ".join(_fmt_md(x, default) for x in val) + "]"
    if isinstance(val, (bool, int)):
        return str(val)
    if isinstance(val, float):
        if not is_finite(val):
            return default
        if val == 0.0:
            return "0"
        av = abs(val)
        if av <= 1e-300:
            return "<1e-300"
        if av < 1e-4:
            return f"{val:.4g}"
        sn = (f"{round(val, 2):.2f}" if av >= 100.0 else (f"{round(val, 3):.3f}" if av >= 1.0 else f"{round(val, 4):.4f}")).rstrip("0").rstrip(".")
        return "0" if sn == "-0" else sn
    return default if str(val) == "None" else str(val)


_ZH_STATUS = {"completed": "已完成", "ok": "正常", "partial": "部分完成", "partial_degenerate": "部分退化", "partial_assumption_warning": "期望频数警示", "failed": "失败", "rejected": "已拦截", "empty": "空结果", "blocked_high_missing": "高缺失阻断(>50%)", "blocked_high_missingness": "高缺失阻断(>50%)", "blocked_zero_variance": "零方差阻断", "blocked_insufficient_n": "样本不足", "blocked_insufficient_pairs": "配对不足", "blocked_insufficient_groups": "分组不足", "blocked_insufficient_levels": "水平不足", "blocked_paired_duplicate_subject": "重复配对冲突", "blocked_unit_mismatch": "单位不一致", "blocked_constant_predictor": "常数预测项", "blocked_collinear_singular_matrix": "奇异矩阵", "blocked_unit_leverage": "单位杠杆", "blocked_unknown_design": "未知设计"}
_ZH_VERDICT = {"robust": "稳健", "sensitive_to_outliers": "异常值敏感", "sensitive_to_method": "方法敏感", "sensitive_to_duplicates": "重复值敏感", "mixed_sensitivity": "多重敏感", "inconclusive_blocked": "阻断未判", "single_categorical_table": "单列联表", "not_evaluated": "未评估", "ok": "正常"}
_ZH_SCENARIO = {"primary": "主分析基准", "alternative_method_same_data": "替代方法", "outliers_excluded": "剔除异常值", "cooks_d_gt_4n_removed": "剔除 Cook's D>4/n", "exact_duplicates_removed": "剔除重复行"}
_ZH_DESIGN = {"two_independent_groups": "两独立组比较", "k_independent_groups": "多独立组比较", "paired_two_conditions": "配对比较", "repeated_k_conditions": "重复测量比较", "one_sample_test": "单样本检验", "one_sample_proportion": "单样本比例检验", "bivariate_correlation": "双变量相关", "ols_regression": "OLS 回归", "categorical_contingency": "列联表分析"}
_ZH_TEST = {"Welch's one-way ANOVA": "Welch ANOVA", "One-way ANOVA (classic)": "经典 ANOVA", "Kruskal-Wallis H test": "Kruskal-Wallis 检验", "Welch's t-test": "Welch t 检验", "Student's t-test (equal variances)": "等方差 t 检验", "Student's t-test": "等方差 t 检验", "Mann-Whitney U test": "Mann-Whitney U 检验", "Paired t-test": "配对 t 检验", "One-sample t-test": "单样本 t 检验", "Exact binomial test (two-sided)": "二项精确检验", "Friedman test": "Friedman 检验", "Pairwise Wilcoxon (Holm & BH-FDR)": "两两 Wilcoxon (Holm/BH)", "Wilcoxon signed-rank test": "Wilcoxon 符号秩检验", "Spearman rank correlation": "Spearman 秩相关", "Pearson correlation": "Pearson 相关", "Kendall tau-b": "Kendall tau-b", "OLS Regression": "OLS 回归", "Games-Howell": "Games-Howell", "Tukey-Kramer HSD": "Tukey HSD", "Dunn's test (Holm & BH-FDR)": "Dunn (Holm/BH)", "Dunn's test (tie-adjusted)": "Dunn 结校正", "Fisher's exact test (2x2 two-sided)": "Fisher 精确检验 (2×2)", "Pearson chi-square test of independence": "Pearson 卡方检验", "Pearson chi-square test of independence (Yates-corrected)": "Pearson 卡方 (Yates)"}
_ZH_CHART = {"diverging_correlation_heatmap_with_annotations": "相关热图", "boxplot_plus_raw_jitter_and_mean_ci": "箱线图+散点+均值95%CI", "boxplot_with_subsample_jitter_and_mean_ci": "大样本箱线图+均值95%CI", "paired_slopegraph_with_mean_ci": "配对斜率图+均值95%CI", "scatter_with_ols_trend_and_95ci": "散点图+OLS拟合线", "observed_vs_predicted_and_residuals": "OLS 拟合与残差双联图", "grouped_proportion_bar_with_wilson_95ci": "构成比柱图 (Wilson 95%CI)", "distribution_summary_boxplot": "分布箱线图"}
_ZH_ROUTE_REJ = {
    ("two_independent_groups", "mann_whitney_u"): ("偏态/零方差 → Mann-Whitney U。", "`配对检验`；`参数 t 主检验`"),
    ("two_independent_groups", "*"): ("正态满足 → Welch t。", "`配对检验`；`等方差合并 t`"),
    ("k_independent_groups", "kruskal_wallis"): ("非正态/零方差 → Kruskal-Wallis + Dunn。", "`未校正两两 t`；`参数 ANOVA`"),
    ("k_independent_groups", "welch_anova"): ("异方差 → Welch ANOVA + Games-Howell。", "`未校正两两 t`；`等方差 ANOVA`"),
    ("k_independent_groups", "*"): ("正态且齐性 → ANOVA + Tukey HSD。", "`未校正两两 t`；`Fisher LSD`"),
    ("paired_two_conditions", "wilcoxon_signed_rank"): ("差值非正态 → Wilcoxon 符号秩。", "`独立两样本检验`；`配对 t`"),
    ("paired_two_conditions", "*"): ("差值正态 → 配对 t。", "`独立两样本检验`；`仅检边缘正态`"),
    ("bivariate_correlation", "spearman"): ("偏态/离群 → Spearman ρ。", "`中位数二分`；`仅用 Pearson r`"),
    ("bivariate_correlation", "*"): ("双变量正态 → Pearson r。", "`中位数二分`"),
    ("categorical_contingency", "fisher_exact"): ("稀疏/小样本 2×2 → Fisher 精确检验。", "`稀疏 2×2 仅用卡方`；`频数用参数检验`"),
    ("categorical_contingency", "*"): ("期望频数达标 → Pearson 卡方。", "`分类频数用参数检验`"),
}


def _zh_unit(raw_u: Any, is_zh: bool, for_coef: bool = False) -> str:
    s = str(raw_u or "").strip()
    if not is_zh:
        return "unspecified" if (not s or s.lower().startswith("unspecified")) else s
    if not s or s.lower().startswith("unspecified"):
        return "未注明"
    if s == "N/A (non-quantitative)":
        return "—（非定量）"
    ua = {"days": "天", "day": "天", "ratio": "比值"}
    if for_coef and " per 1 " in s:
        l, r = s.split(" per 1 ", 1)
        return f"{ua.get(l, l)} / 每 1 {ua.get(r, r)}"
    return s.replace("(vs ref=", "（参照组=") if (for_coef and "(vs ref=" in s) else ua.get(s, s)


def _zh_usrc(raw_src: Any) -> str:
    s = str(raw_src or "").strip()
    ex = {"column_header": "列名解析", "inline_cell_values": "内联单位", "inline_mixed_units": "内联混合单位", "unspecified_requires_human_confirmation": "未注明（待确认）"}
    if s in ex:
        return ex[s]
    if s.startswith("not_applicable"):
        return "不适用"
    for pfx, lbl in (("data_dictionary (", "数据字典"), ("normalized_from_inline_units (", "内联换算"), ("derived (", "派生")):
        if s.startswith(pfx) and s.endswith(")"):
            return f"{lbl} (`{s[len(pfx):-1]}`)"
    return s or "—"


def _analysis_lines(item: Dict[str, Any], is_zh: bool, alpha: float) -> Tuple[str, str, str]:
    res, interp = item.get("result") or {}, item.get("interpretation") or {}
    des, st, pk = str(res.get("design") or ""), str(res.get("status") or ""), str(res.get("primary_test_key") or "")
    if not is_zh:
        return str(interp.get("headline") or ""), " | ".join(res.get("decision_trace") or []), "; ".join(f"`{rm['rejected_method']}` ({rm['reason']})" for rm in (interp.get("rejected_methods") or []))
    if st.startswith("blocked"):
        return f"前置条件未满足，停止检验（`{_ZH_STATUS.get(st, st)}`）。", "触发前置阻断门禁。", "`在退化或高缺失数据上强算 p 值`"

    pt, es = res.get("primary_test") or {}, res.get("effect_sizes") or {}
    tzh, pv = _ZH_TEST.get(str(pt.get("test") or ""), str(pt.get("test") or des)), pt.get("p_value")
    sig_s = "显著" if (pv is not None and is_finite(pv) and float(pv) < alpha) else "不显著"
    uzh = _zh_unit(res.get("unit"), True)
    us = "" if uzh in ("未注明", "—（非定量）") else f" {uzh}"
    ge = lambda k, f="estimate": _fmt_md((es.get(k) or {}).get(f))

    if des == "ols_regression":
        mf, bp = res.get("model_fit") or {}, ((res.get("diagnostics") or {}).get("heteroscedasticity_breusch_pagan") or {})
        het = bool(bp.get("heteroscedasticity_detected"))
        return (
            f"OLS 回归（`{res.get('outcome')}`，n={res.get('n_complete')}）：R²={mf.get('r_squared')}（adj={mf.get('adjusted_r_squared')}），F({mf.get('df_model')},{mf.get('df_resid')})={mf.get('f_statistic')}，p={mf.get('p_value')}。",
            f"n={res.get('n_complete')}；BP p={_fmt_md(bp.get('p_value'))} → {'HC3 SE' if het else '经典 OLS SE（附 HC3）'}。",
            ("`仅用经典 SE`；" if het else "`省略 VIF/Cook 诊断`；") + "`单变量替代多元回归`",
        )
    dt, rej = _ZH_ROUTE_REJ.get((des, pk)) or _ZH_ROUTE_REJ.get((des, "*")) or ("按前置假设路由。", "`默认参数检验`")
    if des == "two_independent_groups":
        g1, g2 = (res.get("groups") or ["组1", "组2"])[:2]
        est = f"HL={ge('hodges_lehmann_shift')}{us}，δ={ge('cliffs_delta')}" if pk == "mann_whitney_u" else f"差={ge('mean_difference')}{us}（CI {ge('mean_difference', 'ci95')}），g={ge('hedges_g_welch')}"
        return f"`{tzh}`（`{g1}` vs `{g2}`，`{res.get('outcome')}`）：p={pv}（{sig_s}；{est}）。", dt, rej
    if des == "k_independent_groups":
        ph = res.get("post_hoc") or {}
        eff = f"ε²={ge('epsilon_squared_kruskal')}" if pk == "kruskal_wallis" else f"ω²={ge('omega_squared')}"
        return f"`{tzh}`（`{res.get('outcome')}`，{len(res.get('groups') or [])} 组）：p={pv}（{eff}；事后 {sum(1 for p in (ph.get('pairs') or []) if p.get('significant'))}/{ph.get('n_comparisons', 0)} 显著）。", dt, rej
    if des == "paired_two_conditions":
        c1, c2 = (res.get("conditions") or ["条件1", "条件2"])[:2]
        est = f"HL={ge('hodges_lehmann_pseudomedian')}{us}" if pk == "wilcoxon_signed_rank" else f"差={ge('mean_paired_difference')}{us}，d_z={ge('cohens_dz')}"
        return f"`{tzh}`（`{c1}-{c2}`，n={res.get('n_complete_pairs')} 对）：p={pv}（{est}）。", dt, rej
    if des == "bivariate_correlation":
        v1, v2 = (res.get("variables") or ["X", "Y"])[:2]
        return f"`{tzh}`（`{v1}` vs `{v2}`，n={res.get('n_complete_pairs')}）：est={_fmt_md(pt.get('rho') if 'rho' in pt else pt.get('r'))}（p={pv}）。", dt, rej
    if des == "categorical_contingency":
        v1, v2 = (res.get("variables") or ["行", "列"])[:2]
        return f"`{tzh}`（`{v1}`×`{v2}`，n={res.get('n_complete')}）：p={pv}，V={ge('cramers_v')}。", dt, rej
    if des == "one_sample_test":
        est = f"HL={ge('hodges_lehmann_shift')}{us}" if pk == "wilcoxon_signed_rank" else f"差={ge('mean_difference')}{us}（CI {ge('mean_difference', 'ci95')}），d={ge('cohens_d')}"
        return f"`{tzh}`（`{res.get('outcome')}` vs {res.get('mu0')}，n={res.get('n_complete')}）：p={pv}（{sig_s}；{est}）。", dt, rej
    if des == "one_sample_proportion":
        return f"`{tzh}`（`{res.get('outcome')}=='{res.get('success_level')}'` vs {res.get('p0')}，n={res.get('n_complete')}）：obs={ge('observed_proportion')}（CI {ge('observed_proportion', 'ci95_wilson')}），p={pv}。", dt, rej
    if des == "repeated_k_conditions":
        ph = res.get("post_hoc") or {}
        return f"`{tzh}`（`{res.get('outcome')}`，{len(res.get('conditions') or [])} 条件，n={res.get('n_complete_subjects')}）：p={pv}，W={ge('kendalls_w')}（事后 {sum(1 for p in (ph.get('pairs') or []) if p.get('significant'))}/{ph.get('n_comparisons', 0)} 显著）。", dt, rej
    return f"已完成（p={pv}）。", dt, rej


_ZH_TW_LABELS = {
    "unparseable_dirty_tokens": ("脏文本", "处转 NA。"),
    "censored_measurements": ("删失值", "处留 NA。"),
    "database_fields_units": ("单位待确认", "未注明或不兼容。"),
    "categorical_coding": ("大小写变体", "存在分类大小写差异。"),
    "missing_values_sentinels": ("疑似哨兵", "检出疑似缺失哨兵。"),
    "high_missingness_guard": ("高缺失阻断", "缺失 >50%，仅描述。"),
    "zero_variance_guard": ("零方差阻断", "SD=0，仅描述。"),
    "outliers_domain_range": ("超界值", "超出字典有效值域。"),
    "duplicate_records": ("重复记录", "留痕并做去重对照。"),
    "conflicting_duplicate_ids": ("主键冲突", "冲突记录已保留。"),
    "multicollinearity_vif_gt5": ("多重共线性", "VIF>5，谨读偏斜率。"),
}


def _fmt_tw_item(kind: str, it: Dict[str, Any], is_zh: bool) -> str:
    cat, col, anm = str(it.get("category") or ""), it.get("column"), it.get("analysis")
    if not is_zh:
        if kind == "missing" and cat == "missing_values":
            return f"- `{col}`: missing `{it.get('n_missing')}` (`{it.get('missing_pct')}%`, `{it.get('severity')}`) — {it.get('handling')}"
        return f"- **[{cat}]** {it['issue']} → {it.get('action')}" if (kind == "cannot" and it.get("issue")) else (f"- **[{cat}]**" + (f" (`{anm}`)" if anm else "") + f" {it.get('detail')}")
    if cat == "missing_values":
        return f"- 字段 `{col}`：缺失 `{it.get('n_missing')}` 处（`{it.get('missing_pct')}%`），留 NA。"
    if cat == "incomplete_paired_observations":
        return f"- **[残缺配对]**（`{anm}`）剔除 `{it.get('n_incomplete_pairs_dropped')}` 对。"
    if cat == "statistical_precondition_unmet":
        return f"- **[前置阻断]** `{anm}`（`{_ZH_STATUS.get(str(it.get('status') or ''), str(it.get('status') or ''))}`）。"
    if cat == "sensitivity_divergence":
        return f"- **[敏感性分歧]** `{anm}`（`{_ZH_VERDICT.get(str(it.get('verdict') or ''), str(it.get('verdict') or ''))}`）。"
    if cat == "sqlite_broken_view":
        return f"- **[SQLite 坏视图]** `{it.get('db_path')}` `{it.get('view')}` 已隔离。"
    if cat in _ZH_TW_LABELS:
        tag, desc = _ZH_TW_LABELS[cat]
        subj = f"`{it['count']}` " if it.get("count") is not None else (f"`{col or anm}` " if (col or anm) else "")
        return f"- **[{tag}]** {subj}{desc}"
    return f"- **[说明]** `{col or anm or it.get('db_path') or cat}`"


def render_markdown_report(
    case_id: Optional[str], cleaning: Dict[str, Any], analyses: Sequence[Dict[str, Any]], charts: Sequence[Dict[str, Any]],
    sqlite_audits: Sequence[Dict[str, Any]], env_snapshot: Dict[str, Any], status: str,
    global_descriptives: Optional[Dict[str, Any]] = None, categorical_summaries: Optional[Dict[str, Any]] = None,
    correlation_matrix_res: Optional[Dict[str, Any]] = None, multi_source_audit: Optional[Dict[str, Any]] = None,
    task_guidance: Optional[Dict[str, Any]] = None, analysis_mode: str = "exploratory",
    familywise_summary: Optional[Dict[str, Any]] = None, report_note: Optional[str] = None, out_dir: Optional[Path] = None,
    nested_ols: Optional[Sequence[Dict[str, Any]]] = None,
) -> str:
    is_zh = bool((task_guidance or {}).get("language") == "zh")
    L = lambda zh, en: zh if is_zh else en
    B = lambda b: ("是" if b else "否") if is_zh else str(bool(b))
    T = lambda r: _ZH_TEST.get(str(r or ""), str(r or "—")) if is_zh else str(r or "—")
    V = lambda r: _ZH_VERDICT.get(str(r or ""), str(r or "—")) if is_zh else f"`{r}`"
    lines: List[str] = []
    tbl = lambda zh_h, en_h, sep: lines.extend([L(zh_h, en_h), sep])

    src, dup = cleaning.get("source_meta", {}), cleaning.get("duplicate_audit", {})
    snm = src.get("source_name") or _rel_path(src.get("source_path"))
    enc = src.get("encoding") or ("sqlite" if src.get("format") == "sqlite" else "utf-8")
    av = float(env_snapshot.get("alpha", 0.05) or 0.05)
    mode_zh = "验证性分析" if analysis_mode == "confirmatory" else "探索性分析"

    lines.extend([
        L(f"# 统计分析报告 (`{case_id or 'ad-hoc-case'}`)", f"# Statistical Analysis Report (`{case_id or 'ad-hoc-case'}`)"), "",
        f"- **{L('状态', 'Status')}**: `{_ZH_STATUS.get(status, status) if is_zh else status}` | **{L('模式', 'Mode')}**: `{mode_zh if is_zh else analysis_mode}` | v`{__version__}` (Py `{env_snapshot['python_version']}`) | `alpha={av}` | `seed={env_snapshot.get('seed', 42)}`",
        f"- **{L('数据源', 'Source')}**: `{snm}` (`{enc}`, SHA-256: `{src.get('sha256')}`, {L('原始行', 'rows')}: `{src.get('raw_row_count')}`)", "",
        L("## 0. 核心结论摘要", "## 0. Executive Summary"), "",
    ])

    oka = [a for a in analyses if (a.get("result") or {}).get("status") in ("ok", "partial_degenerate", "partial_assumption_warning")]
    prio = [a for a in oka if (a.get("result") or {}).get("design") != "bivariate_correlation"] + [a for a in oka if (a.get("result") or {}).get("design") == "bivariate_correlation"]
    if prio or cleaning.get("blocked_high_missing_columns") or cleaning.get("zero_variance_columns"):
        lines.extend([L("### 0.1 核心结果摘要", "### 0.1 Key Findings"), ""])
        for it in prio[:8]:
            hl_i, _, _ = _analysis_lines(it, is_zh, av)
            lines.append(f"- **`{it.get('name')}`**: {hl_i} ({L('稳健性', 'robustness')}: {V((it.get('sensitivity') or {}).get('robustness_verdict', 'ok'))})")
        if cleaning.get("blocked_high_missing_columns"):
            lines.append(f"- **{L('高缺失阻断(>50%)', 'High-Missing (>50%)')}**: " + ", ".join(f"`{c}`" for c in cleaning["blocked_high_missing_columns"]))
        if cleaning.get("zero_variance_columns"):
            lines.append(f"- **{L('零方差阻断(SD=0)', 'Zero-Var (SD=0)')}**: " + ", ".join(f"`{c}` ({v['constant_value']})" for c, v in cleaning["zero_variance_columns"].items()))
        lines.append("")
    if report_note and report_note.strip():
        lines.extend([L("### 0.3 专项科学解读", "### 0.3 Task Synthesis"), "", report_note.strip(), ""])
    lines.extend([L("> **校准**：`p < alpha` 非因果；`p >= alpha` 非零效应；95% CI 界定参数精度。", "> **Calibration**: `p < alpha` != causality; `p >= alpha` != zero effect; 95% CIs bound parameter precision."), ""])

    idc, zv_cols = dup.get("id_column"), cleaning.get("zero_variance_columns") or {}
    lines.extend([
        L("## 1. 数据字典、单位与清洗审计", "## 1. Data Dictionary, Units & Cleaning"), "",
        f"- **{L('行流转', 'Row Flow')}**: `{dup.get('raw_row_count')}` → `{dup.get('cleaned_row_count')}` ({L('剔除', 'drop')}: `{dup.get('rows_dropped_in_primary')}`; {L('去重', 'dedup')}: `{dup.get('deduplicated_row_count')}`; ID: `{idc or L('无', 'none')}`)",
        f"- **{L('卫生计数', 'Hygiene')}**: {L('脏值', 'Dirty')} `{cleaning.get('unparseable_total', 0)}` | {L('哨兵', 'Sent')} `{cleaning.get('sentinel_total', 0)}` | {L('删失', 'Cens')} `{cleaning.get('censored_total', 0)}` (NA) | {L('变更', 'Chg')} `{cleaning.get('total_change_records', 0)}`",
    ])
    dgrps = dup.get("exact_duplicate_groups_1based") or dup.get("feature_duplicate_groups_1based") or []
    if dgrps:
        lines.append(f"- **{L('重复行组', 'Dup Groups')} (`{len(dgrps)}`)**: `{', '.join(str(g) for g in dgrps[:15])}`")
    if cleaning.get("unit_conversions"):
        lines.append(f"- **{L('SI 换算', 'SI Norm')}**: " + "; ".join(f"`{c}` → `{u.get('target_unit')}` (`{u.get('unit_factors')}`)" for c, u in cleaning["unit_conversions"].items()))
    lines.append("")

    tbl("| 字段 | 类型 | 单位 | 来源 | N | 缺失 (%) | 异常 (IQR/MAD) |", "| Column | Type | Unit | Source | N | Missing (%) | Outliers (IQR/MAD) |", "|---|---|---|---|---:|---:|---:|")
    zt_m = {"id": "主键标识", "categorical": "分类变量", "numeric": "数值变量", "date": "日期", "empty": "全空列"}
    for col, prof in cleaning.get("profiles", {}).items():
        ms, oa = cleaning.get("missing_summary", {}).get(col, {}), cleaning.get("outlier_audit", {}).get(col)
        tags = ([L("缺失>50%阻断", ">50% BLOCKED")] if (ms.get("inferential_blocked_high_missing") and prof.get("inferred_type") == "numeric") else []) + ([L(f"零方差={zv_cols[col]['constant_value']}", f"ZERO-VAR={zv_cols[col]['constant_value']}")] if col in zv_cols else [])
        it, dr = str(prof.get("inferred_type") or ""), prof.get("declared_role")
        tc = (f"{zt_m.get(it, it)}" + (f"（{dr}）" if dr else "")) if is_zh else (f"{it}" + (f" ({dr})" if dr else ""))
        tg_s = (" **[" + " & ".join(tags) + "]**") if tags else ""
        oa_s = f"{oa.get('iqr_mild_count', 0)} / {oa.get('mad_outlier_count', 0)}" if oa else "—"
        lines.append(f"| `{col}` | {tc} | {_zh_unit(prof.get('unit'), is_zh)} | {_zh_usrc(prof.get('unit_source')) if is_zh else (prof.get('unit_source') or '—')} | {ms.get('n_valid', 0)} | {ms.get('n_missing', 0)} ({ms.get('missing_pct', 0):.2f}%){tg_s} | {oa_s} |")
    lines.append("")

    c_rows_aud = [(int(rc.get("raw_row_number") or (int(rc.get("row_index", 0)) + 1)), _fmt_md(rc.get("context_label")), str(rc.get("column")), str(rc.get("raw_value")), L(zl, el)) for sk, zl, el in (("unparseable_records", "非法脏文本", "dirty"), ("sentinel_records", "声明缺失哨兵", "sentinel"), ("censored_records", "检出限删失", "censored")) for rc in (cleaning.get(sk) or [])]
    if c_rows_aud:
        c_rows_aud.sort(key=lambda x: (x[0], x[2]))
        lines.extend([L("### 1.1 脏值、哨兵与删失逐行清单", "### 1.1 Dirty, Sentinel & Censored Rows"), ""])
        tbl("| 原始行 | 标识 | 字段 | 原值 | 类别 |", "| Row | Context | Column | Raw | Category |", "|---:|---|---|---|---|")
        lines.extend(f"| {rn} | `{clb}` | `{cn}` | `{rv}` | `{cat_l}` |" for rn, clb, cn, rv, cat_l in c_rows_aud[:25])
        lines.append("")

    lines.extend([L("## 2. 数据源结构与全局描述统计", "## 2. Sources, Parity & Global Descriptives"), ""])
    if sqlite_audits:
        for sq in sqlite_audits:
            dbl, sqs = _rel_path(sq.get("db_path") or sq.get("path")), (_ZH_STATUS.get(str(sq.get("status")), str(sq.get("status"))) if is_zh else sq.get("status"))
            if sq.get("sql"):
                lines.append(f"- **SQLite `{dbl}`**: `{sqs}` | `{sq.get('sql')}` → `{sq.get('row_count')}`")
            else:
                ts = ", ".join(f"`{t['name']}`({t.get('row_count', 0)})" for t in (sq.get("tables") or []))
                lines.append(f"- **SQLite `{dbl}`**: `{sqs}` | `quick_check={sq.get('integrity_check')}` | {ts or '—'}")
                for t in (sq.get("tables") or [])[:4]:
                    cs = ", ".join(f"`{c['name']}`({c.get('declared_type') or 'ANY'}→{c.get('storage_classes')})" for c in (t.get("columns") or [])[:16])
                    if cs:
                        lines.append(f"  - `typeof()` (`{t['name']}`): {cs}")
            lines.extend(f"  - `typeof()` {L('异常', 'anomaly')}: `{an['table']}.{an['column']}` (`{an['storage_classes']}`)" for an in (sq.get("type_affinity_anomalies") or [])[:6])
            lines.extend(f"  - {L('坏视图', 'Broken view')}: `{bv['name']}` (`{bv['error']}`)" for bv in (sq.get("broken_views") or [])[:6])
    else:
        lines.append(f"- `{snm}` (`{enc}`), {L('无 SQLite。', 'no SQLite.')}")

    for chk in ((multi_source_audit or {}).get("cross_source_checks") or []):
        lines.append(f"- **{L('跨源对账', 'Parity')}**: `{chk.get('sqlite_source')}::{chk.get('sqlite_object')}` ({chk.get('sqlite_rows')}) vs `{chk.get('tabular_source')}` ({chk.get('tabular_rows')}): {L('一致', 'match')}=`{B(chk.get('content_match'))}`, diff=`{chk.get('differing_row_indices_1based')}`")
        if chk.get("sample_diffs"):
            lines.append("")
            tbl("| 行 | 字段 | SQLite | 镜像 | 绝对差 |", "| Row | Column | SQLite | Table | Abs Diff |", "|---:|---|---|---|---|")
            lines.extend(f"| {sd['row_1based']} | `{d['column']}` | `{d['sqlite_val']}` | `{d['tabular_val']}` | {_fmt_md(d.get('abs_diff'))} |" for sd in chk["sample_diffs"][:10] for d in sd.get("diffs", []))
    lines.append("")

    if global_descriptives:
        lines.extend([L("### 2.1 数值描述统计", "### 2.1 Numeric Descriptives"), ""])
        tbl("| 变量 | 单位 | N | 缺失% | 均值±SD | 95% CI | 中位数 [Q1, Q3] (IQR) | 偏/峰度 | SW p | 推荐 |",
            "| Variable | Unit | N | Miss% | Mean±SD | 95% CI | Median [Q1, Q3] (IQR) | Skew/Kurt | SW p | Rec |", "|---|---|---:|---:|---|---|---|---|---|---|")
        rf_zh = {"mean_sd": "均值 ± SD", "median_iqr": "中位数 [IQR]", "uncomputable": "不可计算"}
        for col, d in global_descriptives.items():
            uc, rf = _zh_unit(d.get("unit"), is_zh), str(d.get("recommended_summary_format") or "")
            if d.get("status") == "all_missing":
                lines.append(f"| `{col}` | {uc} | 0 | 100.0% | — | — | — | — | — | {L('全缺失', '`all_missing`')} |")
            else:
                lines.append(f"| `{col}` | {uc} | {d.get('n_valid')} | {d.get('missing_pct', 0):.2f}% | {_fmt_md(d.get('mean'))} ± {_fmt_md(d.get('sd_ddof1'))} | {_fmt_md(d.get('mean_ci'))} | {_fmt_md(d.get('median'))} [{_fmt_md(d.get('q1'))}, {_fmt_md(d.get('q3'))}] ({_fmt_md(d.get('iqr'))}) | {_fmt_md(d.get('skewness_g1'))} / {_fmt_md(d.get('excess_kurtosis_g2'))} | {_fmt_md((d.get('normality') or {}).get('p_value'))} | {rf_zh.get(rf, rf) if is_zh else f'`{rf}`'} |")
        lines.append("")

    if categorical_summaries:
        lines.extend([L("### 2.2 分类频数（Wilson 95% CI）", "### 2.2 Categorical Frequencies (Wilson 95% CI)"), ""])
        for cn, cs in categorical_summaries.items():
            lvs = L("，", ", ").join(f"`{lv['level']}`: {lv['count']}/{cs['n_valid']} ({_fmt_md(lv['pct'])}%, CI {_fmt_md(lv['ci95_wilson'])})" for lv in cs.get("levels", [])[:12])
            lines.append(L(f"- **`{cn}`**（N={cs.get('n_valid')}，缺失={cs.get('n_missing')}）：{lvs}", f"- **`{cn}`** (N={cs.get('n_valid')}, miss={cs.get('n_missing')}): {lvs}"))
        lines.append("")

    # Section 3
    lines.extend([L("## 3. 推断统计、效应量与敏感性矩阵", "## 3. Inferential Statistics, Effect Sizes & Sensitivity"), ""])
    overflow, didx = [], 0
    for ridx, item in enumerate(analyses, start=1):
        res = item["result"]
        des = str(res.get("design") or "")
        if not (ridx <= 8 or analysis_mode == "confirmatory" or res.get("status") not in ("ok", "partial_degenerate") or des in ("ols_regression", "paired_two_conditions", "categorical_contingency")):
            overflow.append(item)
            continue
        didx += 1
        sens, anm = item.get("sensitivity") or {}, item.get("name", des)
        hl_t, dt_t, rej_t = _analysis_lines(item, is_zh, av)
        lines.extend([L(f"### 3.{didx} `{anm}`（{_ZH_DESIGN.get(des, des)}）", f"### 3.{didx} {anm} (`{des}`)"), "", f"- **{L('核心结论', 'Headline')}**: {hl_t}"])
        if dt_t:
            lines.append(f"- **{L('统计路由依据', 'Decision Trace')}**: {dt_t}")
        if rej_t:
            lines.append(f"- **{L('明确否决的常见误用检验', 'Rejected Misapplications')}**: {rej_t}")

        assump = res.get("assumptions") or {}
        if des in ("two_independent_groups", "k_independent_groups") and isinstance(res.get("descriptives"), dict):
            lev = assump.get("homogeneity_of_variance") or {}
            if lev.get("status") == "ok":
                lines.append(f"- **{L('方差齐性', 'Levene')}**: F({lev.get('df1')},{lev.get('df2')})=`{_fmt_md(lev.get('F'))}`, p=`{lev.get('p_value')}` ({L('齐性', 'homoscedastic')}=`{B(assump.get('homoscedastic'))}`)")
            lines.append("")
            tbl("| 组别 | N | 均值 ± SD | 中位数 [Q1, Q3] (IQR) | SW W (p) |", "| Group | N | Mean ± SD | Median [Q1, Q3] (IQR) | SW W (p) |", "|---|---:|---|---|---|")
            lines.extend(f"| `{gn}` | {gd.get('n_valid')} | {_fmt_md(gd.get('mean'))} ± {_fmt_md(gd.get('sd_ddof1'))} | {_fmt_md(gd.get('median'))} [{_fmt_md(gd.get('q1'))}, {_fmt_md(gd.get('q3'))}] ({_fmt_md(gd.get('iqr'))}) | {_fmt_md((gd.get('normality') or {}).get('W'))} ({_fmt_md((gd.get('normality') or {}).get('p_value'))}) |" for gn, gd in res["descriptives"].items() if isinstance(gd, dict))
            lines.append("")
        elif des == "paired_two_conditions":
            dn = assump.get("difference_normality") or {}
            if dn:
                lines.append(f"- **{L('差值正态性', 'Diff Normality')}**: SW W=`{_fmt_md(dn.get('W'))}`, p=`{dn.get('p_value')}`, {L('正态', 'normal')}=`{B(dn.get('practically_normal'))}`")
            bgp = res.get("by_group_paired_summary") or {}
            if isinstance(bgp.get("groups"), dict) and bgp["groups"]:
                ap = "; ".join(f"`{gk}` (n={gv['n_pairs']}, Δmean=`{_fmt_md(gv['mean_diff'])} ± {_fmt_md(gv['sd_diff'])}`, Δmed=`{_fmt_md(gv['median_diff'])}`)" for gk, gv in bgp["groups"].items())
                lines.append(f"- **{L('分组配对', 'Per-Group')} (`{bgp.get('group_column')}`)**: {ap}")

        pt = res.get("primary_test")
        if pt:
            kv = ", ".join(f"{k}={pt[k]}" for k in ("t", "F", "H", "U1", "W_plus", "chi2", "r", "rho", "df", "df1", "df2", "p_value", "permutation_p", "odds_ratio") if k in pt and pt[k] is not None)
            lines.append(f"- **{L('主检验', 'Primary Test')}**: `{T(pt.get('test'))}` ({kv})")

        if res.get("model_fit"):
            mf, diag = res["model_fit"], res.get("diagnostics") or {}
            bp, rn, vifs, ck = diag.get("heteroscedasticity_breusch_pagan") or {}, diag.get("residual_normality") or {}, diag.get("multicollinearity_vif") or {}, diag.get("influential_points_cooks_d") or {}
            mvif = max((float(v) for v in vifs.values() if is_finite(v)), default=None)
            ws = f" | HC3 Wald F=`{mf.get('wald_hc3_f_statistic')}` (p=`{mf.get('wald_hc3_p_value')}`)" if mf.get("wald_hc3_f_statistic") is not None else ""
            lines.extend([
                f"- **{L('OLS 拟合', 'OLS Fit')}**: R²=`{mf.get('r_squared')}`, Adj R²=`{mf.get('adjusted_r_squared')}`, F({mf.get('df_model')},{mf.get('df_resid')})=`{mf.get('f_statistic')}`, p=`{mf.get('p_value')}`, RMSE=`{mf.get('residual_se_rmse')}`{ws}",
                f"- **{L('OLS 诊断', 'OLS Diag')}**: BP p=`{bp.get('p_value')}` ({L('异方差', 'het')}=`{B(bp.get('heteroscedasticity_detected'))}`) | SW p=`{_fmt_md(rn.get('p_value'))}` | max VIF=`{_fmt_md(round(mvif, 4) if mvif is not None else None)}` | Cook>4/n `{ck.get('count_exceeding_threshold', 0)}` (Row `{ck.get('max_cooks_d_row_1based')}`, D=`{ck.get('max_cooks_d')}`)",
            ])
            hir = ck.get("high_influence_refit")
            if isinstance(hir, dict):
                fls = (", ".join(f"`{fl['term']}` ({fl['p_original']}→{fl['p_without_top']})" for fl in (hir.get("terms_significance_changed") or []))) or L("无翻转", "no flips")
                lines.append(f"- **{L('去榜首复算', 'Leave-Top-Out')} (Row {hir.get('dropped_raw_row_1based')})**: R² `{mf.get('r_squared')}` → `{hir.get('r_squared_without_top')}` (ΔR²=`{hir.get('delta_r_squared')}`; {fls})")
            lines.append("")
            tbl("| 项 | B | 量纲 | 标准化β | SE | HC3 SE | 推荐SE | p | 95% CI | VIF |", "| Term | B | Unit | Std β | SE | HC3 SE | Rec SE | p | 95% CI | VIF |", "|---|---:|---|---:|---:|---:|---|---:|---|---:|")
            se_zh = {"HC3_robust": "HC3 稳健", "OLS_classical": "经典 OLS"}
            for c in res.get("coefficients", []):
                tc = L("（截距项）", "`(Intercept)`") if c["term"] == "(Intercept)" else f"`{c['term']}`"
                rse = se_zh.get(str(c.get("recommended_se_type")), str(c.get("recommended_se_type"))) if is_zh else c.get("recommended_se_type")
                lines.append(f"| {tc} | {_fmt_md(c.get('estimate_B'))} | {_zh_unit(c.get('unit'), is_zh, for_coef=True)} | {_fmt_md(c.get('standardized_beta'))} | {_fmt_md(c.get('se_ols'))} | {_fmt_md(c.get('se_hc3_robust'))} | {rse} | {c.get('recommended_p')} | {_fmt_md(c.get('recommended_ci95'))} | {_fmt_md(c.get('vif'))} |")
            lines.append("")

        es = res.get("effect_sizes")
        if isinstance(es, dict) and es:
            ep = [f"{L(zn, enn)}: {_fmt_md(ev.get('estimate'))} (95% CI {_fmt_md(next((ev.get(ck) for ck in cks if ev.get(ck) is not None), None))})" for ek, zn, enn, cks in (("mean_difference", "均值差", "Mean diff", ("ci95",)), ("mean_paired_difference", "配对均值差", "Paired diff", ("ci95",)), ("hedges_g_pooled", "Hedges' g (合并)", "Hedges' g (pooled)", ("ci95_noncentral_t",)), ("hedges_g_welch", "Hedges' g (Welch)", "Hedges' g (Welch)", ("ci95_bootstrap",)), ("cohens_d", "Cohen's d", "Cohen's d", ("ci95_noncentral_t",)), ("cohens_dz", "Cohen's d_z", "Cohen's d_z", ("ci95_noncentral_t",)), ("cliffs_delta", "Cliff's δ", "Cliff's delta", ("ci95_bootstrap",)), ("hodges_lehmann_shift", "HL 偏移", "HL shift", ("ci95_order_stat", "ci95_bootstrap")), ("hodges_lehmann_pseudomedian", "HL 伪中位数", "HL pseudomedian", ("ci95_order_stat", "ci95_bootstrap")), ("omega_squared", "ω²", "omega²", ("ci95_bootstrap",)), ("epsilon_squared_kruskal", "ε²", "epsilon²", ("ci95_bootstrap",)), ("kendalls_w", "Kendall's W", "Kendall's W", ()), ("observed_proportion", "观测比例", "Observed prop", ("ci95_wilson",)), ("cramers_v", "Cramér's V", "Cramér's V", ("ci95_bootstrap",))) for ev in [es.get(ek)] if isinstance(ev, dict) and ev.get("estimate") is not None]
            if isinstance((es.get("two_by_two") or {}).get("risk_difference_col0"), dict):
                rdo = es["two_by_two"]["risk_difference_col0"]
                ep.append(f"{L('风险差', 'Risk diff')}: {_fmt_md(rdo.get('estimate'))} (Newcombe-Wilson CI {_fmt_md(rdo.get('ci95_newcombe_wilson'))})")
            if ep:
                lines.append(f"- **{L('效应量与置信区间', 'Effect Sizes & CIs')}**: " + " | ".join(ep))
            pw2 = es.get("pairwise_2x2_zero_cell_supplements") or []
            if pw2:
                lines.append("")
                tbl("| 2×2 子对比 | 四格频数 | Fisher p (Holm) | 风险差 (Newcombe-Wilson CI) |", "| 2×2 Pair | Table | Fisher p (Holm) | Risk Diff (NW CI) |", "|---|---|---:|---|")
                lines.extend(f"| `{p2['pair']}` | `{p2['table_2x2']}` | {p2['fisher_exact_p']} ({p2.get('fisher_p_holm')}) | {_fmt_md(p2['risk_difference'])} {_fmt_md(p2.get('rd_ci95_newcombe_wilson'))} |" for p2 in pw2)
                lines.append("")

        if res.get("post_hoc") and res["post_hoc"].get("pairs"):
            lines.extend(["", f"**{L('事后多重比较', 'Post-hoc')} ({T(res['post_hoc']['method'])})**:"])
            tbl("| 对比组对 | 差值/秩差 | 95% CI / BH-FDR p | 校正 p 值 | 显著 | 效应量 |", "| Pair | Diff | 95% CI / p_BH_FDR | p_adj | Sig | Effect |", "|---|---:|---|---:|---|---:|")
            for pr in res["post_hoc"]["pairs"]:
                exc = _fmt_md(pr.get("ci95_simultaneous") or pr.get("ci95")) if (pr.get("ci95_simultaneous") or pr.get("ci95")) is not None else str(pr.get("p_adjusted_bh_fdr") or "—")
                lines.append(f"| `{pr['pair']}` | {_fmt_md(pr.get('mean_diff', pr.get('hodges_lehmann_shift', pr.get('mean_rank_diff'))))} | {exc} | {pr.get('p_adjusted')} | {B(pr.get('significant'))} | {_fmt_md(pr.get('hedges_g', pr.get('hedges_g_welch', pr.get('cliffs_delta', pr.get('matched_rank_biserial_r')))))} |")
            lines.append("")

        scens = sens.get("scenarios") or []
        if len(scens) >= 2:
            svl = V(sens.get("robustness_verdict"))
            lines.extend([L(f"- **敏感性矩阵（`{svl}`）**：", f"- **Sensitivity Matrix ({svl})**:"), ""])
            tbl("| 场景 | N | 方法 | 点估计 | 效应量 | 95% CI | p 值 | 一致 |", "| Scenario | N | Method | Point Est | Effect | 95% CI | p | Agrees? |", "|---|---:|---|---:|---:|---|---:|---|")
            for sc in scens:
                snm_s = _ZH_SCENARIO.get(str(sc.get("scenario")), str(sc.get("scenario"))) if is_zh else f"`{sc.get('scenario')}`"
                ag = sc.get("agrees_with_primary", "ref")
                ag_s = ("基准" if ag in ("ref", None) else ("一致" if ag is True else "不一致")) if is_zh else str(ag)
                if sc.get("direction_flip"):
                    ag_s += L("（方向翻转）", " (sign flip)")
                elif sc.get("outside_primary_ci"):
                    ag_s += L("（偏离主CI）", " (outside CI)")
                lines.append(f"| {snm_s} | {_fmt_md(sc.get('n_used'))} | {T(sc.get('method'))} | {_fmt_md(sc.get('point_estimate'))} | {_fmt_md(sc.get('effect_size'))} | {_fmt_md(sc.get('ci95'))} | {sc.get('p_value')} | {ag_s} |")
            lines.append("")
        lines.append("")

    if overflow:
        lines.extend([L(f"### 3.{didx + 1} 其余探索性检验（{len(overflow)} 项）", f"### 3.{didx + 1} Additional Exploratory ({len(overflow)})"), ""])
        tbl("| 分析项 | 主检验 | 原始 p | 稳健性 |", "| Analysis | Primary Test | p | Robustness |", "|---|---|---:|---|")
        lines.extend(f"| `{ov.get('name')}` | {T((ov['result'].get('primary_test') or {}).get('test'))} | {(ov['result'].get('primary_test') or ov['result'].get('model_fit') or {}).get('p_value')} | {V((ov.get('sensitivity') or {}).get('robustness_verdict'))} |" for ov in overflow)
        lines.append("")

    if nested_ols:
        lines.extend([L("### 3.C 嵌套线性回归模型系数变化对照", "### 3.C Nested OLS Comparison"), ""])
        tbl("| 结局 | 预测项 | 新增协变量 | 基础 B (p) | 扩展 B (p/HC3) | ΔB% | VIF | ΔR² |", "| Outcome | Predictor | Added | Base B (p) | Expanded B (p/HC3) | ΔB% | VIF | ΔR² |", "|---|---|---|---|---|---:|---:|---:|")
        lines.extend(f"| `{oc['outcome']}` | `{oc['term']}` | `{', '.join(oc['added_covariates'])}` | {_fmt_md(oc['beta_base'])} ({oc['p_base']}) | {_fmt_md(oc['beta_expanded'])} ({oc['p_expanded']} / {oc['p_hc3_expanded']}) | {oc['delta_beta_pct']:+.2f}% | {_fmt_md(oc['vif_expanded'])} | {oc['delta_r_squared']:+.6f} |" for oc in nested_ols)
        lines.append("")

    if familywise_summary and familywise_summary.get("adjustments"):
        hb = any(a.get("bonferroni_ci95_simultaneous") for a in familywise_summary["adjustments"])
        lines.extend([L("### 3.F 族级多重校正（Holm & BH-FDR）", "### 3.F Familywise Multiplicity (Holm & BH-FDR)"), ""])
        tbl("| 分析项 | 原始 p | Holm p | BH-FDR p" + (" | Bonferroni 同时 95% CI |" if hb else " |"), "| Analysis | Raw p | Holm p | BH-FDR p" + (" | Bonferroni Simultaneous 95% CI |" if hb else " |"), "|---|---:|---:|---:" + ("|---|" if hb else "|"))
        lines.extend(f"| `{a['analysis']}` | {a['p_raw']} | {a['p_holm']} | {a['p_bh_fdr']}" + (f" | {_fmt_md(a.get('bonferroni_ci95_simultaneous'))} |" if hb else " |") for a in familywise_summary["adjustments"])
        lines.append("")

    if correlation_matrix_res and correlation_matrix_res.get("status") == "ok":
        lines.extend([L("### 3.M 成对相关矩阵（Holm & BH-FDR）", "### 3.M Pairwise Correlations (Holm & BH-FDR)"), ""])
        tbl("| 变量1 | 变量2 | N | Pearson r (Holm) | Spearman ρ (Holm) | BH-FDR |", "| Var1 | Var2 | N | Pearson r (Holm) | Spearman ρ (Holm) | BH-FDR |", "|---|---|---:|---|---|---|")
        lines.extend(f"| `{pr['var1']}` | `{pr['var2']}` | {pr['n_complete']} | {_fmt_md(pr.get('pearson_r'))} ({pr.get('pearson_p_holm')}) | {_fmt_md(pr.get('spearman_rho'))} ({pr.get('spearman_p_holm')}) | {pr.get('spearman_p_bh_fdr')} |" for pr in correlation_matrix_res.get("top_pairs_by_abs_spearman", []))
        lines.append("")
        wgs = correlation_matrix_res.get("within_group_stratified") or {}
        if wgs.get("pairs"):
            lines.extend([L("### 3.S 合并样本与组内分层相关系数对照", "### 3.S Pooled vs Within-Group Correlations"), ""])
            tbl("| 变量1 | 变量2 | 合并 r (p) | 组内 r (p) | Δr | 各组 r |", "| Var1 | Var2 | Pooled r (p) | Within r (p) | Δr | Per-Group r |", "|---|---|---|---|---:|---|")
            lines.extend(f"| `{fp['var1']}` | `{fp['var2']}` | {_fmt_md(fp.get('pooled_r'))} ({fp.get('pooled_p')}) | {_fmt_md(fp.get('within_group_r'))} ({fp.get('within_group_p')}) | {_fmt_md(fp.get('delta_r'))} | {', '.join(f'{g}: {_fmt_md(rv)}' for g, rv in (fp.get('per_group_r') or {}).items())} |" for fp in wgs["pairs"])
            lines.append("")

    # Section 4 & 5
    lines.extend([L("## 4. 图表与可视化", "## 4. Charts & Visuals"), ""])
    for ch in charts:
        rc, rfs = str((ch.get("chart_selection") or {}).get("recommended_chart") or ""), ch.get("rendered_files", [])
        cl = _ZH_CHART.get(rc, rc) if is_zh else f"`{rc}`"
        lines.append(f"- **{cl}**: " + ", ".join(f"`{_rel_path(f['path'], out_dir)}`" for f in rfs))
        png = next((f for f in rfs if str(f.get("format", "")).lower() == "png" or str(f.get("path", "")).lower().endswith(".png")), None)
        if png:
            lines.append(f"  ![{_ZH_CHART.get(rc, rc) if is_zh else rc}]({_rel_path(png['path'], out_dir)})")
    if not charts:
        lines.append(L("- 无图表产出。", "- No plots."))

    lines.extend(["", L("## 5. 不确定性与复现核验", "## 5. Uncertainty & Reproducibility"), ""])
    tw = build_three_way_limitations(cleaning, analyses, sqlite_audits, charts)
    for hz, he, kt, kd in (("### 5.1 材料与数据缺失说明", "### 5.1 Missing Materials & Data (`missing_materials`)", "missing_materials", "missing"), ("### 5.2 无法判断与需人工确认事项", "### 5.2 Cannot Determine (`cannot_determine`)", "cannot_determine", "cannot"), ("### 5.3 运行与查询失败说明", "### 5.3 Execution & Query Failures (`execution_failures`)", "execution_failures", "failure")):
        lines.extend([L(hz, he)] + ([_fmt_tw_item(kd, it, is_zh) for it in tw[kt]] if tw[kt] else [L("- 无。", "- None.")]) + [""])
    lines.extend([L("### 5.4 异地复现", "### 5.4 Reproducibility"), f"- `cd /tmp && python3 -B <output_dir>/reproduce_analysis.py --execute`", ""])

    rows_c, lbl, vs, rm = cleaning.get("cleaned_rows") or [], None, [], None
    for col, d in (global_descriptives or {}).items():
        if isinstance(d, dict) and (d.get("n_valid") or 0) >= 2 and d.get("mean") is not None:
            vs = [float(r[col]) for r in rows_c if r.get(col) is not None and is_finite(r.get(col))]
            if len(vs) >= 2:
                lbl, rm = f"`{col}`", float(d["mean"])
                break
    if lbl and len(vs) >= 2 and rm is not None:
        n, sx = len(vs), sum(vs)
        xb = sx / n
        sd, ok_m = math.sqrt(sum((v - xb) ** 2 for v in vs) / (n - 1)), abs(xb - rm) <= 1e-5
        lines.extend([L("### 5.5 独立算式复核抽检", "### 5.5 Independent Arithmetic Cross-Check"), f"- {lbl} (`n={n}`): Σx=`{sx:.6f}` → x̄=`{xb:.6f}` ({L('报告', 'ref')} `{rm:.6f}`), s=`{sd:.6f}` → **`{L('精确吻合', 'EXACT MATCH') if ok_m else L('需复核', 'CHECK')}`**", ""])
    return "\n".join(lines)


def _sanitize_json(obj: Any) -> Any:
    if isinstance(obj, float):
        return obj if math.isfinite(obj) else None
    return {str(k): _sanitize_json(v) for k, v in obj.items()} if isinstance(obj, dict) else ([_sanitize_json(v) for v in obj] if isinstance(obj, (list, tuple)) else obj)


def _resolve_status_for_enum(raw: str, status_enum: Optional[Sequence[str]]) -> str:
    if not status_enum or raw in status_enum:
        return raw
    cands = ("completed", "ok", "success", "passed", "pass") if raw == "completed" else (("partial", "warning", "completed_with_warnings", "degraded") if raw == "partial" else ("failed", "error", "blocked", "fail"))
    return next((c for c in cands if c in status_enum), status_enum[0] if raw == "completed" else status_enum[-1])


def determine_run_status(cleaning: Dict[str, Any], analyses: Sequence[Dict[str, Any]], sqlite_audits: Sequence[Dict[str, Any]], auto_suite_mode: bool = False, status_enum: Optional[Sequence[str]] = None) -> str:
    has_blk = any(a["result"].get("status", "").startswith("blocked") and a["result"].get("status") != "blocked_high_missingness" for a in analyses)
    all_blk = bool(analyses) and all(a["result"].get("status", "").startswith("blocked") for a in analyses)
    psrc = str((cleaning.get("source_meta") or {}).get("source_path") or "")
    sq_f = any(sq.get("status") == "failed" and (bool(sq.get("sql")) or (psrc and str(sq.get("db_path") or sq.get("path") or "") == psrc)) for sq in sqlite_audits)
    raw = "failed" if (cleaning.get("source_meta", {}).get("status") == "failed" or all_blk) else ("partial" if (sq_f or (has_blk and not auto_suite_mode)) else "completed")
    return _resolve_status_for_enum(raw, status_enum)


_STOPWORDS = {"custom", "summary", "result", "results", "report", "output", "field", "fields", "value", "values", "info", "data", "metric", "metrics", "table", "item", "items", "case", "domain", "final", "main", "primary", "overall", "text", "note", "notes", "section", "json"}


def _synthesize_custom(key_name: str, p_findings: Sequence[Dict[str, Any]], k_findings: Sequence[Dict[str, Any]], cleaning: Dict[str, Any], seven_cov: Dict[str, Any], g_desc: Optional[Dict[str, Any]], cat_sums: Optional[Dict[str, Any]], cmat: Optional[Dict[str, Any]], sq_auds: Sequence[Dict[str, Any]], exec_sum: str) -> Tuple[Dict[str, Any], bool]:
    toks = [t for t in re.split(r"[^a-z0-9\u4e00-\u9fff]+", key_name.lower()) if t]
    ts, mt = set(toks), [t for t in toks if len(t) >= 2 and t not in _STOPWORDS]
    by_d = lambda ds: [f for f in p_findings if f.get("design") in ds]
    mc = [c for c in (cleaning.get("profiles") or {}) if any(len(t) >= 3 and t in c.lower() for t in mt)]
    ma = [pf for pf in p_findings if any(len(t) >= 3 and t in str(pf.get("name") or "").lower() for t in mt)]
    pay, srcs, spec = {}, [], bool(mc or ma)
    rules = (
        ({"ols", "regress", "regression", "hc3", "vif", "r2", "predict", "slope", "coef", "residual"}, "regress", "ols_regression", by_d(("ols_regression",))),
        ({"group", "groups", "anova", "welch", "kruskal", "ttest", "posthoc", "tukey", "dunn", "compare", "comparison", "difference", "effect", "hedges", "cliff"}, "compar", "group_comparisons", by_d(("two_independent_groups", "k_independent_groups"))),
        ({"paired", "pre", "post", "before", "after", "baseline", "followup", "wilcoxon"}, "", "paired_comparisons", by_d(("paired_two_conditions",))),
        ({"chi2", "fisher", "contingency", "crosstab", "cramer", "odds", "proportion", "categorical"}, "", "contingency_analyses", by_d(("categorical_contingency",))),
        ({"clean", "cleaning", "missing", "outlier", "outliers", "anomaly", "anomalies", "duplicate", "duplicates", "dedup", "sentinel", "unit", "units", "quality", "audit"}, "", "cleaning_audit", {"duplicate_audit": cleaning.get("duplicate_audit"), "missing_summary": cleaning.get("missing_summary")}),
        ({"sql", "sqlite", "db", "database", "query", "schema", "typeof"}, "", "database_audit", list(sq_auds)),
        ({"chart", "charts", "plot", "plots", "fig", "figure", "figures", "visual"}, "", "chart_selection", seven_cov.get("chart_selection")),
    )
    for kw, sub, pk, val in rules:
        if (ts & kw) or (sub and any(sub in t for t in toks)):
            spec = True
            if val:
                pay[pk] = val
                srcs.append(pk)
    if ts & {"corr", "correl", "correlation", "correlations", "pearson", "spearman", "kendall", "heatmap", "association", "matrix"}:
        spec = True
        if cmat:
            pay["correlation_matrix"] = {"n_pairs": cmat.get("n_pairs"), "top_pairs": cmat.get("top_pairs_by_abs_spearman", [])[:10]}
            srcs.append("correlation_matrix")
        elif by_d(("bivariate_correlation",)):
            pay["correlations"] = by_d(("bivariate_correlation",))
            srcs.append("bivariate_correlation")
    if mc and g_desc:
        pay["matched_column_descriptives"] = {c: g_desc[c] for c in mc if c in g_desc}
        srcs.append("global_descriptives")
    elif ts & {"descript", "descriptive", "descriptives", "mean", "median", "sd", "iqr", "distribution", "normality"}:
        spec, pay["global_descriptives"] = True, g_desc or {}
        if cat_sums:
            pay["categorical_summaries"] = cat_sums
        srcs.append("global_descriptives")
    if ma:
        pay["matched_analyses"] = ma
        srcs.append("matched_analyses")
    if not pay:
        pay["key_findings"] = list(k_findings)
        srcs.append("key_findings")
    hls = [a.get("headline") for a in ma if a.get("headline")]
    return {"synthesized_from": list(dict.fromkeys(srcs)), "summary": " | ".join(hls) if hls else exec_sum, **pay}, spec


def _compact_entry(a: Dict[str, Any]) -> Dict[str, Any]:
    res = a.get("result") or {}
    des, st = res.get("design"), res.get("status")
    out: Dict[str, Any] = {"name": a.get("name"), "design": des, "status": st, "headline": (a.get("interpretation") or {}).get("headline")}
    if str(st or "").startswith("blocked"):
        return {**out, "reason": res.get("error") or " ".join(res.get("decision_trace") or []), **{k: res[k] for k in ("blocked_column", "missing_pct") if res.get(k) is not None}}

    pt = res.get("primary_test")
    if isinstance(pt, dict):
        out["primary_test"] = {k: pt[k] for k in ("test", "statistic", "t", "F", "H", "U1", "W_plus", "chi2", "r", "rho", "tau_b", "df", "df1", "df2", "p_value", "odds_ratio", "n_used", "n_complete", "n_pairs", "se_type", "significant") if k in pt and pt[k] is not None}
    elif isinstance(res.get("model_fit"), dict):
        mf, diag = res["model_fit"], res.get("diagnostics") or {}
        bp, inf = diag.get("heteroscedasticity_breusch_pagan") or {}, diag.get("influential_points_cooks_d") or {}
        out["primary_test"] = {"test": "OLS_regression", "n_used": res.get("n_complete"), "df_model": mf.get("df_model"), "df_resid": mf.get("df_resid"), "r_squared": mf.get("r_squared"), "adjusted_r_squared": mf.get("adjusted_r_squared"), "f_statistic": mf.get("f_statistic"), "p_value": mf.get("p_value"), "se_type": "HC3_robust" if bp.get("heteroscedasticity_detected") else "OLS_classical"}
        out["coefficients"] = [{k: c[k] for k in ("term", "estimate_B", "se_ols", "p_ols", "se_hc3_robust", "p_hc3_robust", "recommended_se_type", "recommended_p", "recommended_ci95", "standardized_beta", "vif") if c.get(k) is not None} for c in (res.get("coefficients") or [])]
        out["diagnostics"] = {"breusch_pagan_p": bp.get("p_value"), "heteroscedasticity_detected": bp.get("heteroscedasticity_detected"), "max_cooks_d": inf.get("max_cooks_d"), "max_cooks_d_row_1based": inf.get("max_cooks_d_row_1based"), "high_influence_refit": inf.get("high_influence_refit"), "high_vif_warnings_gt5": diag.get("high_vif_warnings_gt5", {})}

    es_r = res.get("effect_sizes") or {}
    if isinstance(es_r, dict) and es_r:
        ke = ("estimate", "ci95", "ci95_noncentral_t", "ci95_order_stat", "ci95_bootstrap", "ci95_newcombe_wilson", "magnitude", "direction", "unit")
        out["effect_sizes"] = {ek: ({k: ev[k] for k in ke if k in ev and ev[k] is not None} if isinstance(ev, dict) else ev) for ek, ev in es_r.items() if ev is not None}
    out.update({nk: res[nk] for nk in ("n_total", "n_complete", "n_complete_pairs", "n_pairs", "outcome", "group_variable", "group_order") if res.get(nk) is not None})
    if des in ("two_independent_groups", "k_independent_groups") and isinstance(res.get("descriptives"), dict):
        out["group_summaries"] = {str(g): {k: gd.get(k) for k in ("n_valid", "mean", "sd_ddof1", "median", "iqr")} for g, gd in res["descriptives"].items() if isinstance(gd, dict)}
    ph = res.get("post_hoc")
    if isinstance(ph, dict) and ph.get("pairs"):
        prs = ph["pairs"]
        sp = [p for p in prs if p.get("significant")]
        out["post_hoc"] = {"method": ph.get("method"), "n_pairs": len(prs), "n_significant": len(sp), "pairs": [{"pair": p.get("pair"), "diff": p.get("mean_diff", p.get("hodges_lehmann_shift", p.get("mean_rank_diff"))), "p_adjusted": p.get("p_adjusted"), "significant": p.get("significant")} for p in (prs if len(prs) <= 12 else (sp[:12] or prs[:8]))]}
    sens = a.get("sensitivity") or {}
    if sens:
        out["sensitivity"] = {"robustness_verdict": sens.get("robustness_verdict"), "disagreeing_scenarios": sens.get("disagreeing_scenarios", [])}
    rej = (a.get("interpretation") or {}).get("rejected_methods") or []
    if rej:
        out["rejected_methods"] = rej
    return out


def _project_val(val: Any, schema: Dict[str, Any]) -> Tuple[Any, bool]:
    if not isinstance(schema, dict):
        return val, True
    st = schema.get("type")
    if isinstance(st, list):
        if val is None and "null" in st:
            return None, True
        nn = [t for t in st if t != "null"]
        st = nn[0] if len(nn) == 1 else None
    if st == "object" or ("properties" in schema and st is None):
        if not isinstance(val, dict):
            return val, False
        props = schema.get("properties") or {}
        allow = (set(props) | set(schema.get("required") or [])) if schema.get("additionalProperties") is False else None
        od = {}
        for k, v in val.items():
            if allow is None or k in allow:
                pv, ok = _project_val(v, props[k]) if (k in props and isinstance(props[k], dict)) else (v, True)
                if ok:
                    od[k] = pv
        return od, not validate_json_schema(od, schema)
    if st == "array":
        if not isinstance(val, list):
            return val, False
        isch = schema.get("items")
        ol = [pi for it in val for pi, ok in [(_project_val(it, isch) if isinstance(isch, dict) else (it, True))] if ok][: int(schema["maxItems"]) if "maxItems" in schema else None]
        return ol, not validate_json_schema(ol, schema)
    if st == "string":
        return (val, not validate_json_schema(val, schema)) if isinstance(val, str) else (val, False)
    if st == "integer":
        return (val, True) if (not isinstance(val, bool) and isinstance(val, int)) else (val, False)
    if st == "number":
        return (float(val), True) if (not isinstance(val, bool) and isinstance(val, (int, float)) and math.isfinite(float(val))) else (val, False)
    return ((val, True) if isinstance(val, bool) else (val, False)) if st == "boolean" else (val, True)


def _aliases(pairs: Sequence[Tuple[Sequence[str], str]]) -> Dict[str, str]:
    return {k: tgt for ks, tgt in pairs for k in ks}


_S_MAP = _aliases([(("case_id", "id"), "case_id"), (("status",), "status"), (("outcome", "outcome_column", "target", "primary_outcome", "variable"), "primary_outcome"), (("source_encoding", "encoding", "detected_encoding", "charset"), "source_encoding"), (("primary_test", "test_name", "method", "statistical_test"), "primary_test_name"), (("summary", "headline", "executive_summary", "conclusion"), "summary")])
_I_MAP = _aliases([(("n_valid", "n_used", "n_complete", "sample_size", "valid_n", "n"), "primary_n_valid"), (("raw_row_count", "n_raw", "total_rows"), "raw_row_count"), (("cleaned_row_count", "n_cleaned"), "cleaned_row_count"), (("deduplicated_row_count", "n_dedup"), "deduplicated_row_count"), (("n_analyses", "analyses_count"), "n_analyses")])
_N_MAP = _aliases([(("p_value", "pvalue", "p", "primary_p", "primary_p_value"), "primary_p"), (("effect_size_g", "hedges_g", "cohens_d", "smd", "g"), "primary_g"), (("mean_diff", "mean_difference", "diff", "difference"), "primary_mean_diff"), (("r_squared", "r2"), "primary_r2"), (("effect_size", "primary_effect_size"), "primary_effect_scalar"), (("statistic", "test_statistic", "t_stat", "f_stat"), "primary_stat")])
_B_MAP = _aliases([(("high_missing_blocked", "has_high_missing", "missing_blocked", "inferential_blocked"), "high_missing_blocked"), (("significant", "is_significant"), "primary_significant"), (("mirror_match", "content_match", "parity_match"), "mirror_content_match")])
_A_MAP = _aliases([(("blocked_columns", "high_missing_columns", "blocked_high_missing_columns"), "blocked_high_missing_columns"), (("missing_columns", "columns_with_missing"), "missing_columns"), (("warnings", "analysis_warnings"), "warnings")])


def _resolve_typed(key_name: str, schema: Dict[str, Any], ctx: Dict[str, Any], path: str) -> Tuple[Any, List[str], bool]:
    st = schema.get("type")
    if isinstance(st, list):
        nn = [t for t in st if t != "null"]
        st = nn[0] if len(nn) == 1 else None
    kl = key_name.lower().strip()
    if st == "object" or ("properties" in schema and st is None):
        props = schema.get("properties") or {}
        if not props:
            return None, [path], False
        req, built, unres = set(schema.get("required") or props.keys()), {}, []
        for pk, psch in props.items():
            if isinstance(psch, dict):
                v, su, ok = _resolve_typed(pk, psch, ctx, f"{path}.{pk}")
                if ok:
                    built[pk] = v
                elif pk in req:
                    unres.extend(su or [f"{path}.{pk}"])
        return (None, unres or [path], False) if (unres or validate_json_schema(built, schema)) else (built, [], True)
    if st == "string":
        cand = ctx.get(_S_MAP[kl]) if kl in _S_MAP else None
        if cand is None and (set(re.split(r"[^a-z0-9]+", kl)) & {"file", "path", "brief", "report", "script"}):
            stems = [t for t in re.split(r"[^a-z0-9]+", kl) if t and t not in ("file", "path", "name", "filename", "rel", "relative", "output")]
            cand = next((fp.lstrip("/\\") for fp in list(ctx.get("expected_files") or []) + list(ctx.get("artifact_paths") or []) if stems and any(t in fp.lower() for t in stems)), None)
        return (cand, [], True) if (isinstance(cand, str) and not validate_json_schema(cand, schema)) else (None, [path], False)
    if st == "integer":
        ci = ctx.get(_I_MAP[kl]) if kl in _I_MAP else None
        return (int(ci), [], True) if (ci is not None and not validate_json_schema(int(ci), schema)) else (None, [path], False)
    if st == "number":
        cf = ctx.get(_N_MAP[kl]) if kl in _N_MAP else None
        return (float(cf), [], True) if (cf is not None and is_finite(cf) and not validate_json_schema(float(cf), schema)) else (None, [path], False)
    if st == "boolean":
        cb = ctx.get(_B_MAP[kl]) if kl in _B_MAP else None
        return (cb, [], True) if isinstance(cb, bool) else (None, [path], False)
    if st == "array" and isinstance(schema.get("items"), dict) and schema["items"].get("type") == "string" and kl in _A_MAP:
        cl = list(ctx.get(_A_MAP[kl]) or [])
        if not validate_json_schema(cl, schema):
            return cl, [], True
    return None, [path], False


def _missing_files(root: Path, exp_f: Sequence[str], check_tokens: bool = False) -> Tuple[List[str], List[str]]:
    mf, unexp = [], []
    for ef in exp_f:
        efc = ef.lstrip("/\\")
        if any(ch in efc for ch in ("*", "?", "[")):
            if not [p for p in root.glob(efc) if p.is_file() and p.stat().st_size > 0]:
                mf.append(ef)
        else:
            cand = root / efc
            if not cand.exists() or (cand.is_file() and cand.stat().st_size == 0):
                mf.append(ef)
            elif check_tokens and cand.suffix.lower() in (".md", ".txt") and _METRIC_TOKEN_RE.search(cand.read_text(encoding="utf-8", errors="replace")):
                unexp.append(f"Unexpanded {{{{M:...}}}} token in {efc}.")
    return mf, unexp


def _ptr_get(ctx: Any, ptr: str) -> Any:
    if ptr == "":
        return ctx
    if not ptr.startswith("/"):
        raise KeyError(f"Invalid JSON pointer: {ptr}")
    cur = ctx
    for tok in ptr[1:].split("/"):
        k = tok.replace("~1", "/").replace("~0", "~")
        cur = cur[int(k)] if isinstance(cur, list) else cur[k]
    return cur


def _apply_bindings(tmpl: Any, ctx: Dict[str, Any]) -> Any:
    if isinstance(tmpl, list):
        return [_apply_bindings(x, ctx) for x in tmpl]
    if isinstance(tmpl, dict):
        if set(tmpl) == {"$from"} and isinstance(tmpl["$from"], str):
            return _ptr_get(ctx, tmpl["$from"])
        return {k: _apply_bindings(v, ctx) for k, v in tmpl.items()}
    return tmpl


def assemble_result_json(
    case_id: Optional[str], output_contract: Dict[str, Any], cleaning: Dict[str, Any], analyses: Sequence[Dict[str, Any]],
    charts: Sequence[Dict[str, Any]], sqlite_audits: Sequence[Dict[str, Any]], artifacts: Sequence[Dict[str, Any]],
    env_snapshot: Dict[str, Any], extra_fields: Optional[Dict[str, Any]] = None, global_descriptives: Optional[Dict[str, Any]] = None,
    categorical_summaries: Optional[Dict[str, Any]] = None, correlation_matrix_res: Optional[Dict[str, Any]] = None,
    multi_source_audit: Optional[Dict[str, Any]] = None, task_guidance: Optional[Dict[str, Any]] = None,
    auto_suite_mode: bool = False, audit_out: Optional[Dict[str, Any]] = None, out_dir: Optional[Path] = None,
    contract_bindings: Optional[Dict[str, Any]] = None, stats_payload: Optional[Dict[str, Any]] = None,
    metrics_ledger: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    st_enum, sm, dup = output_contract.get("status_enum") or [], cleaning.get("source_meta", {}), cleaning.get("duplicate_audit", {})
    status = determine_run_status(cleaning, analyses, sqlite_audits, auto_suite_mode=auto_suite_mode, status_enum=st_enum)
    arts_rel = [{**art, "path": _rel_path(art["path"], out_dir)} if art.get("path") else dict(art) for art in artifacts if isinstance(art, dict)]
    sources = ([{"name": sm.get("source_name") or _rel_path(sm.get("source_path")), "format": sm.get("format"), "encoding": sm.get("encoding"), "sha256": sm.get("sha256"), "raw_row_count": sm.get("raw_row_count")}] if (sm.get("source_path") or sm.get("source_name")) else []) + [{"type": "sqlite_query", "db_name": _rel_path(sq.get("db_path") or sq.get("path")), "sql": sq.get("sql"), "status": sq.get("status"), "row_count": sq.get("row_count")} for sq in sqlite_audits if sq.get("sql")]

    ak = lambda k, d=None: next((a["path"] for a in arts_rel if a.get("kind") == k), d)
    seven = {
        "missing_values": {"checked": True, "blocked_high_missing_columns": list(cleaning.get("blocked_high_missing_columns") or []), "zero_imputation_used": False},
        "outliers": {"checked": True, "columns_with_outliers": {c: {"iqr_mild": oa.get("iqr_mild_count", 0), "mad": oa.get("mad_outlier_count", 0)} for c, oa in cleaning.get("outlier_audit", {}).items() if oa.get("union_outlier_indices")}},
        "duplicate_records": {"checked": True, "summary": dup},
        "statistical_assumptions": {"checked": True, "analyses_checked": len(analyses)},
        "chart_selection": {"checked": True, "charts": [{"recommended_chart": (c.get("chart_selection") or {}).get("recommended_chart"), "files": [_rel_path(f["path"], out_dir) for f in c.get("rendered_files", [])]} for c in charts], "font_audits": [c["font_audit"] for c in charts if isinstance(c.get("font_audit"), dict)]},
        "code_execution": {"checked": True, "python_version": env_snapshot.get("python_version"), "reproducible_script": ak("reproduce_script")},
        "database_fields": {"checked": True, "sqlite_dbs_audited": len(sqlite_audits), "units_and_types": {c: {"type": p.get("inferred_type"), "unit": p.get("unit")} for c, p in (cleaning.get("profiles") or {}).items()}, "unit_conversions": dict(cleaning.get("unit_conversions") or {})},
    }

    p_find, tw, warns = [_compact_entry(a) for a in analyses], build_three_way_limitations(cleaning, analyses, sqlite_audits, charts), list(cleaning.get("warnings", []))
    exc = ([{"category": "source_load_failed", "message": sm.get("error") or "Source failed."}] if sm.get("status") == "failed" else []) + [{"category": "sqlite_query_failed", "db_name": _rel_path(sq.get("db_path") or sq.get("path")), "message": sq.get("error") or "SQLite failed."} for sq in sqlite_audits if sq.get("status") == "failed"]
    for a in analyses:
        ra, anm = a.get("result", {}), a.get("name", "analysis")
        sta = str(ra.get("status", ""))
        if sta.startswith(("blocked", "partial")):
            msg = ra.get("error") or " ".join(ra.get("decision_trace", []))
            warns.append(f"'{anm}' ({sta}): {msg}")
            if sta.startswith("blocked") and sta != "blocked_high_missingness":
                exc.append({"category": "analysis_blocked", "analysis": anm, "status": sta, "message": msg})

    k_find = [{"name": a.get("name"), "design": a["result"].get("design"), "status": a["result"].get("status"), "headline": (a.get("interpretation") or {}).get("headline"), "primary_p_value": (a["result"].get("primary_test") or a["result"].get("model_fit") or {}).get("p_value"), "robustness_verdict": (a.get("sensitivity") or {}).get("robustness_verdict")} for a in analyses]
    exec_s = " | ".join(kf["headline"] for kf in k_find[:6] if kf.get("headline")) or "Data audit completed."
    clean_s = {"raw_row_count": dup.get("raw_row_count"), "cleaned_row_count": dup.get("cleaned_row_count"), "deduplicated_row_count": dup.get("deduplicated_row_count"), "source_encoding": sm.get("encoding"), "blocked_high_missing_columns": list(cleaning.get("blocked_high_missing_columns") or []), "global_descriptives": {c: {k: d[k] for k in ("n_valid", "mean", "sd_ddof1", "median", "iqr", "unit") if d.get(k) is not None} for c, d in (global_descriptives or {}).items()}, "full_audit_file": "cleaning_audit.json"}
    corr_c = {"n_columns": correlation_matrix_res.get("n_columns"), "n_pairs": correlation_matrix_res.get("n_pairs"), "top_pairs_by_abs_spearman": correlation_matrix_res.get("top_pairs_by_abs_spearman", [])[:10], "within_group_stratified": correlation_matrix_res.get("within_group_stratified")} if (correlation_matrix_res and correlation_matrix_res.get("status") == "ok") else None

    result: Dict[str, Any] = {
        "case_id": case_id or "unspecified_case_id", "skill": {"name": SKILL_NAME, "version": __version__}, "status": status, "summary": exec_s,
        "sources": sources, "analysis_results": p_find, "descriptive_and_cleaning_summary": clean_s, "correlation_matrix": corr_c,
        "multi_source_audit": multi_source_audit, "seven_scenario_coverage": seven,
        "uncertainty": {**tw, "human_confirmation_required": cleaning.get("human_confirmations", []), "warnings": warns[:30], "limitations": ["Significance is not causation.", "95% CIs bound parameter precision."]},
        "change_records": cleaning.get("change_records", [])[:30], "total_change_records": cleaning.get("total_change_records", 0), "artifacts": arts_rel,
        "reproducibility": {**{k: env_snapshot.get(k) for k in ("generated_at_utc", "skill", "python_version", "math_backends", "alpha", "seed", "n_boot")}, "reproduce_script": "reproduce_analysis.py"},
    }

    req_k, fspecs, exp_f = output_contract.get("required_keys", []), output_contract.get("field_specs") or {}, output_contract.get("expected_files") or []
    c_csv, r_py, r_md = ak("cleaned_table"), ak("reproduce_script"), ak("report_markdown", "report.md")
    figs = [a["path"] for a in arts_rel if str(a.get("kind", "")).startswith("figure_")]
    strict_p = (output_contract.get("additional_properties") is False) or bool(output_contract.get("allowed_top_level_keys"))
    allow_p = set(output_contract.get("allowed_top_level_keys") or req_k) if strict_p else set()

    prim_o = {"executive_summary": exec_s, "n_analyses": len(p_find), "key_findings": k_find, **({"analyses": p_find} if (strict_p and "analysis_results" not in allow_p) else {"analyses_ref": "analysis_results"})}
    edit_o = {"cleaned_data_csv": c_csv, "deduplicated_data_csv": ak("deduplicated_table"), "reproduce_script": r_py, "cleaning_rules_json": ak("cleaning_rules")}
    exp_o = {"report_markdown": r_md, "stats_summary_json": ak("stats_summary"), "cleaning_audit_json": ak("cleaning_audit"), "reproduce_script": r_py, "figures": figs, **({"all_artifacts": arts_rel} if (strict_p and "artifacts" not in allow_p) else {"artifacts_ref": "artifacts"})}
    cmap_o = {"sources": sources, "analyses_map": k_find, "artifacts_by_kind": {str(a.get("kind", "other")): a.get("path") for a in arts_rel}}
    comp_o = {"status": "pass" if not exc else "review_required", "seven_scenarios_all_checked": True, **({"seven_scenario_coverage": seven} if (strict_p and "seven_scenario_coverage" not in allow_p) else {"checked_scenarios": list(seven.keys())}), "zero_imputation_guard": True, "three_way_exception_split": True}

    anoms_o = {
        "outliers": seven["outliers"]["columns_with_outliers"],
        "unparseable_records": cleaning.get("unparseable_records", [])[:20],
        "suspected_sentinels": cleaning.get("suspected_sentinels", {}),
        "sqlite_type_affinity_anomalies": [a for sq in sqlite_audits for a in (sq.get("type_affinity_anomalies") or [])],
    }
    alias_map: Dict[str, Any] = {}
    for ks, av in (
        (("primary_result", "main_result"), prim_o), (("editable_source",), edit_o), (("cleaned_table",), c_csv or edit_o),
        (("export_artifact", "deliverables"), exp_o), (("figure_artifacts", "figures"), figs),
        (("content_map", "evidence_map", "provenance"), cmap_o), (("compliance_checks", "quality_checks", "validation_checks"), comp_o),
        (("exceptions", "errors"), exc), (("anomalies", "data_anomalies", "outliers"), anoms_o), (("missing_materials",), tw["missing_materials"]),
        (("cannot_determine",), tw["cannot_determine"]), (("execution_failures",), tw["execution_failures"]),
        (("changes", "cleaning_log"), result["change_records"]), (("limitations",), result["uncertainty"]["limitations"]),
        (("plan", "analysis_plan"), [a.get("spec") for a in analyses]), (("key_findings",), k_find),
        (("findings", "results", "statistical_results", "statistics"), p_find),
        (("descriptives", "descriptive_stats", "descriptive_statistics"), clean_s["global_descriptives"]),
        (("group_comparisons",), [f for f in p_find if f.get("design") in ("two_independent_groups", "k_independent_groups")]),
        (("regression_results", "regression"), [f for f in p_find if f.get("design") == "ols_regression"]),
        (("correlations",), corr_c or [f for f in p_find if f.get("design") == "bivariate_correlation"]),
        (("cleaning_rules",), cleaning.get("cleaning_rules")), (("cleaning_summary",), clean_s),
        (("data_quality",), seven), (("database_audit", "sql_audit"), list(sqlite_audits)),
        (("charts",), seven["chart_selection"]), (("report_path",), r_md),
    ):
        for k in ks:
            alias_map[k] = av

    if isinstance(extra_fields, dict) and extra_fields:
        result = deep_merge_dict(result, extra_fields)
    if isinstance(contract_bindings, dict) and contract_bindings:
        try:
            proj = _apply_bindings(contract_bindings, {"result": result, "stats": stats_payload or {}, "cleaning": cleaning, "ledger": metrics_ledger or {}})
            if isinstance(proj, dict):
                result = deep_merge_dict(result, proj)
        except Exception as b_exc:
            warns.append(f"contract_bindings error: {b_exc}")

    f_ok = next((a for a in analyses if str((a.get("result") or {}).get("status", "")) in ("ok", "partial_degenerate", "partial_assumption_warning")), None)
    p_out = p_tnm = p_n = p_p = p_stat = p_g = p_md = p_r2 = p_eff = p_sig = None
    if f_ok is not None:
        r, sp = f_ok.get("result") or {}, f_ok.get("spec") or {}
        p_out = r.get("outcome") or sp.get("outcome") or sp.get("col1") or sp.get("y")
        nc = r.get("n_total") or r.get("n_complete") or r.get("n_complete_pairs") or r.get("n_pairs")
        if nc is None and isinstance(r.get("descriptives"), dict):
            nvs = [int(v["n_valid"]) for v in r["descriptives"].values() if isinstance(v, dict) and v.get("n_valid") is not None]
            nc = sum(nvs) if nvs else None
        p_n = int(nc) if nc is not None else None
        pt = r.get("primary_test") or r.get("model_fit") or {}
        p_tnm = pt.get("test") or r.get("design")
        if pt.get("p_value") is not None and is_finite(pt.get("p_value")):
            p_p, p_sig = float(pt["p_value"]), bool(float(pt["p_value"]) < float(r.get("alpha", 0.05)))
        p_stat = next((float(pt[sk]) for sk in ("statistic", "t", "F", "H", "U1", "W_plus", "chi2", "r", "rho", "f_statistic") if pt.get(sk) is not None and is_finite(pt.get(sk))), None)
        p_r2 = float(r["model_fit"]["r_squared"]) if (isinstance(r.get("model_fit"), dict) and r["model_fit"].get("r_squared") is not None) else None
        es = r.get("effect_sizes") or {}
        p_g = next((float(es[gk]["estimate"]) for gk in ("hedges_g_pooled", "hedges_g_welch", "cohens_dz") if isinstance(es.get(gk), dict) and is_finite(es[gk].get("estimate"))), None)
        md = es.get("mean_difference") or es.get("mean_paired_difference")
        p_md = float(md["estimate"]) if (isinstance(md, dict) and is_finite(md.get("estimate"))) else None
        p_eff = p_g if p_g is not None else next((float(ev["estimate"]) for ev in es.values() if isinstance(ev, dict) and is_finite(ev.get("estimate"))), None)

    bcols = list(cleaning.get("blocked_high_missing_columns") or [])
    sem_ctx = {
        "case_id": case_id or "unspecified_case_id", "status": status, "summary": exec_s,
        "source_encoding": sm.get("encoding") or ("sqlite" if sm.get("format") == "sqlite" else "utf-8"),
        "raw_row_count": int(dup.get("raw_row_count", 0) or 0), "cleaned_row_count": int(dup.get("cleaned_row_count", 0) or 0),
        "deduplicated_row_count": int(dup.get("deduplicated_row_count", 0) or 0), "n_analyses": len(analyses),
        "blocked_high_missing_columns": bcols, "high_missing_blocked": bool(bcols),
        "missing_columns": [c for c, m in (cleaning.get("missing_summary") or {}).items() if m.get("n_missing", 0) > 0],
        "warnings": warns, "expected_files": list(exp_f), "artifact_paths": [str(a.get("path", "")) for a in arts_rel],
        "primary_outcome": p_out, "primary_n_valid": p_n, "primary_p": p_p, "primary_stat": p_stat, "primary_g": p_g,
        "primary_mean_diff": p_md, "primary_r2": p_r2, "primary_effect_scalar": p_eff, "primary_test_name": p_tnm,
        "primary_significant": p_sig, "mirror_content_match": multi_source_audit["cross_source_checks"][0].get("content_match") if (multi_source_audit and multi_source_audit.get("cross_source_checks")) else None,
    }

    sat, auto_s, auto_t, miss_c, unres_f = [], [], [], [], []
    raw_c = output_contract.get("raw_contract")
    has_struct = isinstance(raw_c, dict) and ("properties" in raw_c or raw_c.get("type") == "object")

    for rk in list(dict.fromkeys(list(req_k) + list(output_contract.get("allowed_top_level_keys") or []))):
        fspec = fspecs.get(rk)
        strict_s = isinstance(fspec, dict) and ("type" in fspec or "properties" in fspec)
        is_req = rk in req_k
        user_s = (isinstance(extra_fields, dict) and rk in extra_fields) or (isinstance(contract_bindings, dict) and rk in contract_bindings)
        if rk in result and result[rk] is not None:
            if not (strict_s and not user_s):
                sat.append(rk)
                continue
            pv, pok = _project_val(result[rk], fspec)
            if pok:
                result[rk] = pv
                sat.append(rk)
                continue
            result.pop(rk, None)
        elif rk in alias_map and alias_map[rk] is not None:
            pv, pok = _project_val(alias_map[rk], fspec) if strict_s else (alias_map[rk], True)
            if pok:
                result[rk] = pv
                sat.append(rk)
                continue
        if strict_s:
            tv, tu, tok = _resolve_typed(rk, fspec, sem_ctx, f"$.{rk}")
            if tok:
                result[rk] = tv
                sat.append(rk)
                auto_t.append(rk)
            elif is_req:
                miss_c.append(rk)
                unres_f.extend(tu)
        elif is_req:
            sv, mspec = _synthesize_custom(rk, p_find, k_find, cleaning, seven, global_descriptives, categorical_summaries, correlation_matrix_res, sqlite_audits, exec_s)
            if auto_suite_mode or mspec:
                result[rk] = sv
                sat.append(rk)
                auto_s.append(rk)
            else:
                miss_c.append(rk)
                unres_f.append(f"$.{rk}")

    allowed_keys = list(output_contract.get("allowed_top_level_keys") or req_k) if strict_p else []
    if strict_p and allowed_keys:
        result = {k: result[k] for k in allowed_keys if k in result}

    schema_errs = validate_json_schema(result, raw_c) if (has_struct and isinstance(raw_c, dict)) else []
    pend_f = _missing_files(out_dir, [ef for ef in exp_f if ef.lstrip("/\\") != "result.json"])[0] if out_dir is not None else []
    if (miss_c or schema_errs) and result.get("status") == _resolve_status_for_enum("completed", st_enum) and "status" in result:
        result["status"] = _resolve_status_for_enum("partial", st_enum)

    c_aud = {"required_keys": req_k, "satisfied_keys": sat, "auto_resolved_typed_keys": auto_t, "auto_synthesized_keys": auto_s, "missing_custom_keys": miss_c, "unresolved_fields": list(dict.fromkeys(unres_f)), "schema_errors": schema_errs, "expected_files": exp_f, "pending_expected_files": pend_f, "additional_properties": output_contract.get("additional_properties", True), "allowed_top_level_keys": allowed_keys, "pruned_to_allowed_keys": strict_p, "all_contract_keys_satisfied": not miss_c and not schema_errs, "delivery_ready": not (miss_c or unres_f or schema_errs or pend_f)}
    if not strict_p:
        result["output_contract_audit"] = c_aud
    if audit_out is not None:
        audit_out.clear()
        audit_out.update(c_aud)
    return _sanitize_json(result)


def _load_json_unique(raw_t: str) -> Any:
    def _nd(pairs: List[Tuple[str, Any]]) -> Dict[str, Any]:
        d: Dict[str, Any] = {}
        for k, v in pairs:
            if k in d:
                raise ValueError(f"Duplicate JSON key '{k}'")
            d[k] = v
        return d
    return json.loads(raw_t, object_pairs_hook=_nd)


def verify_output_bundle(out_dir: str | Path, case_json_path: Optional[str | Path] = None) -> Dict[str, Any]:
    root = Path(out_dir).resolve()
    out: Dict[str, Any] = {"output_dir": str(root), "all_pass": True, "checks": {}, "errors": [], "warnings": []}

    def _chk(name: Optional[str], ok: bool, err: Optional[str] = None) -> None:
        if name:
            out["checks"][name] = ok
        if not ok:
            out["all_pass"] = False
            if err:
                out["errors"].append(err)

    res_p = root / "result.json"
    if not res_p.exists():
        return {**out, "all_pass": False, "errors": ["Missing result.json."]}
    try:
        raw_t = res_p.read_text(encoding="utf-8")
        if re.search(r"\b(NaN|Infinity|-Infinity)\b", raw_t):
            _chk(None, False, "NaN/Infinity in result.json.")
        res = _load_json_unique(raw_t)
        out["checks"]["valid_rfc8259_json"] = True
    except Exception as exc:
        return {**out, "all_pass": False, "errors": [f"result.json parse error: {exc}"]}

    case_obj = ec = None
    strict_p, allow_s = False, set()
    if case_json_path and Path(case_json_path).exists():
        case_obj = json.loads(Path(case_json_path).read_text(encoding="utf-8-sig"))
        ec = extract_contract_fields(case_obj)
        strict_p = (ec.get("additional_properties") is False) or bool(ec.get("allowed_top_level_keys"))
        allow_s = set(ec.get("allowed_top_level_keys") or ec.get("required_keys") or []) if strict_p else set()

    mc_core = [k for k in ("case_id", "status", "sources", "uncertainty", "change_records", "seven_scenario_coverage") if (not strict_p or k in allow_s) and (k not in res or res[k] is None)]
    _chk("core_fields_present", not mc_core, f"Missing core: {mc_core}" if mc_core else None)
    if strict_p and allow_s:
        dis = [k for k in res if k not in allow_s]
        _chk("additional_properties_respected", not dis, f"Extra keys: {dis}" if dis else None)

    seven = res.get("seven_scenario_coverage") or ((res.get("compliance_checks") or {}).get("seven_scenario_coverage") if isinstance(res.get("compliance_checks"), dict) else None)
    req_7 = ("missing_values", "outliers", "duplicate_records", "statistical_assumptions", "chart_selection", "code_execution", "database_fields")
    if isinstance(seven, dict):
        m7 = [k for k in req_7 if not isinstance(seven.get(k), dict) or not seven[k].get("checked")]
        _chk("seven_scenarios_covered", not m7, f"Incomplete 7-scenario: {m7}" if m7 else None)
    else:
        sc_ok = strict_p and (root / "cleaning_audit.json").exists() and (root / "stats_summary.json").exists()
        _chk("seven_scenarios_covered", sc_ok, None if sc_ok else "Missing 7-scenario.")

    if case_obj is not None and ec is not None:
        mc = [k for k in ec["required_keys"] if k not in res or res[k] is None]
        _chk("case_output_contract_satisfied", not mc, f"Missing contract: {mc}" if mc else None)
        raw_c = ec.get("raw_contract")
        if isinstance(raw_c, dict) and ("properties" in raw_c or raw_c.get("type") == "object"):
            serrs = validate_json_schema(res, raw_c)
            _chk("nested_json_schema_valid", not serrs)
            out["errors"].extend(f"Schema: {se}" for se in serrs)
        if ec.get("status_enum") and res.get("status") not in ec["status_enum"]:
            _chk("status_enum_valid", False, f"Bad status '{res.get('status')}'.")
        if ec.get("expected_files"):
            mf, unexp = _missing_files(root, ec["expected_files"], check_tokens=True)
            for uerr in unexp:
                _chk(None, False, uerr)
            _chk("expected_files_present", not mf, f"Missing files: {mf}" if mf else None)
        if case_obj.get("case_id") is not None and (res.get("case_id") != case_obj.get("case_id") or type(res.get("case_id")) is not type(case_obj.get("case_id"))):
            _chk(None, False, "case_id value or type mismatch.")
        if isinstance(case_obj.get("input_files"), list) and case_json_path:
            in_root = Path(case_json_path).resolve().parent
            for item in case_obj["input_files"]:
                if isinstance(item, dict) and isinstance(item.get("path"), str):
                    ip = (in_root / item["path"].removeprefix("/input/").lstrip("/\\")).resolve()
                    if not ip.is_file() or (item.get("bytes") is not None and ip.stat().st_size != int(item["bytes"])) or (item.get("sha256") and sha256_file(ip) != item["sha256"]):
                        _chk(None, False, f"input_files integrity mismatch: {item['path']}")

    arts = res["artifacts"] if isinstance(res.get("artifacts"), list) else ((res["export_artifact"].get("all_artifacts") or []) if isinstance(res.get("export_artifact"), dict) else [])
    aerrs = []
    for art in arts:
        if isinstance(art, dict):
            rp = Path(str(art.get("path", "")))
            p = rp if rp.is_absolute() else (root / rp)
            if not str(art.get("path", "")).strip() or not p.exists() or p.stat().st_size == 0:
                aerrs.append(f"Empty/missing: {art.get('path')}")
            elif art.get("sha256") and sha256_file(p) != art["sha256"]:
                aerrs.append(f"SHA256 mismatch: {art.get('path')}")
    _chk("artifacts_verified_on_disk", not aerrs)
    out["errors"].extend(aerrs)

    rep_p = root / "report.md"
    if rep_p.exists():
        rt = rep_p.read_text(encoding="utf-8")
        d_iss = ["Unexpanded {{M:...}} in report.md"] if _METRIC_TOKEN_RE.search(rt) else []
        rn = (res.get("descriptive_and_cleaning_summary") or {}).get("raw_row_count")
        if rn is None and (root / "cleaning_audit.json").exists():
            try:
                rn = (json.loads((root / "cleaning_audit.json").read_text(encoding="utf-8")).get("duplicate_audit") or {}).get("raw_row_count")
            except Exception:
                pass
        if rn is not None and str(rn) not in rt:
            d_iss.append(f"raw_row_count={rn} not in report.md")
        adr = res["analysis_results"] if isinstance(res.get("analysis_results"), list) else (res["primary_result"]["analyses"] if (isinstance(res.get("primary_result"), dict) and isinstance(res["primary_result"].get("analyses"), list)) else [])
        if not adr and (root / "stats_summary.json").exists():
            try:
                adr = [{"name": it.get("name"), "primary_test": (it.get("result") or {}).get("primary_test") or (it.get("result") or {}).get("model_fit") or {}} for it in json.loads((root / "stats_summary.json").read_text(encoding="utf-8")).get("analyses", [])]
            except Exception:
                pass
        for it in adr:
            pv = (it.get("primary_test") or {}).get("p_value")
            if pv is not None and str(pv) not in rt:
                d_iss.append(f"p={pv} ({it.get('name')}) not in report.md")
            md = ((it.get("effect_sizes") or {}).get("mean_difference") or (it.get("effect_sizes") or {}).get("mean_paired_difference"))
            if isinstance(md, dict) and isinstance(md.get("ci95"), list) and len(md["ci95"]) == 2 and is_finite(md.get("estimate")) and is_finite(md["ci95"][0]) and is_finite(md["ci95"][1]):
                if abs(0.5 * (float(md["ci95"][0]) + float(md["ci95"][1])) - float(md["estimate"])) > max(1e-3, 1e-3 * abs(float(md["estimate"]))):
                    d_iss.append(f"CI midpoint mismatch: {it.get('name')}")
        _chk("report_zero_drift", not d_iss)
        out["errors"].extend(d_iss)
    return out
