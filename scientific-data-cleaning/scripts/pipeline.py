"""Content-addressed 3-stage checkpoint cleaning pipeline (ingest -> clean -> report -> verify) with --reuse and rule_sources tracking."""

from __future__ import annotations

import argparse
import copy
import importlib.metadata
import json
import platform
import shutil
import sqlite3
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

from bind import publish_auto
from cleaner import run_clean, validate_plan
from io_probe import (
    SKILL_NAME,
    SKILL_VERSION,
    digest_file,
    load_source,
    read_json,
    require,
    safe_rel_path,
    validate_source_tag,
    write_json,
)
from reporter import run_report
from verify import CODE_FILES, PHASES, dir_hashes, expected_headers_from_plan, fingerprint, stage_configs, stage_signature, validate_run


def deep_merge_plan(base: Dict[str, Any], patch: Dict[str, Any]) -> Dict[str, Any]:
    """Recursively merge `patch` into `base` (dicts merge, lists replace, {'__delete__': true} deletes)."""
    out = copy.deepcopy(base)
    for k, v in (patch or {}).items():
        if isinstance(v, dict) and v.get("__delete__") is True:
            out.pop(k, None)
        elif isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = deep_merge_plan(out[k], v)
        else:
            out[k] = copy.deepcopy(v)
    return out


def _env_snapshot() -> Dict[str, Any]:
    pkgs: Dict[str, Optional[str]] = {}
    for lib in ("openpyxl", "xlrd", "PyYAML"):
        try:
            pkgs[lib] = importlib.metadata.version(lib)
        except importlib.metadata.PackageNotFoundError:
            pkgs[lib] = None
    return {
        "python": platform.python_version(),
        "platform": platform.system(),
        "sqlite": sqlite3.sqlite_version,
        "packages": pkgs,
    }


def _expected_headers_from_plan(plan: Dict[str, Any]) -> set:
    return set(expected_headers_from_plan(plan))


def _run_ingest(input_root: Path, sources_cfg: Dict[str, Any], out_dir: Path, expected_headers: Optional[set] = None) -> Dict[str, Any]:
    out_dir.mkdir(parents=True, exist_ok=True)
    catalog: Dict[str, Any] = {}
    for tag, spec in sources_cfg.items():
        validate_source_tag(tag)
        load_spec = {**spec, "_expected_headers": expected_headers} if expected_headers else spec
        meta, rows = load_source(input_root, load_spec, peek=False)
        catalog[tag] = meta
        write_json(out_dir / f"{tag}.rows.json", rows, indent=None)
    write_json(out_dir / "catalog.json", catalog)
    return catalog


def _compact_json_lines(payload: Dict[str, Any]) -> str:
    """Format valid JSON with one top-level key per line (<35 lines total, immune to tail truncation)."""
    items = list(payload.items())
    if not items:
        return "{}"
    lines = ["{"]
    for idx, (k, v) in enumerate(items):
        comma = "," if idx < len(items) - 1 else ""
        if k == "review" and isinstance(v, dict):
            sub_items = list(v.items())
            lines.append('  "review": {')
            for sidx, (sk, sv) in enumerate(sub_items):
                scomma = "," if sidx < len(sub_items) - 1 else ""
                lines.append(f'    {json.dumps(sk, ensure_ascii=False)}: {json.dumps(sv, ensure_ascii=False, separators=(",", ":"))}{scomma}')
            lines.append(f"  }}{comma}")
        else:
            lines.append(f'  {json.dumps(k, ensure_ascii=False)}: {json.dumps(v, ensure_ascii=False, separators=(",", ":"))}{comma}')
    lines.append("}")
    return "\n".join(lines)


def _build_review_digest(run_dir: Path, auto_meta: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    qrep = read_json(run_dir / "report" / "quality_report.json")
    catalog = read_json(run_dir / "ingest" / "catalog.json")
    unit_map = read_json(run_dir / "clean" / "unit_mapping.json")
    dup_groups = read_json(run_dir / "clean" / "duplicate_groups.json")
    plan = read_json(run_dir / "plan.json")

    sources_audit: Dict[str, Any] = {}
    for tag, meta in catalog.items():
        enc = meta.get("encoding_audit") or {}
        entry: Dict[str, Any] = {
            "file": meta.get("file"),
            "rows": meta.get("row_count", 0),
            "empty": meta.get("empty_status"),
        }
        if enc:
            entry["enc"] = enc.get("encoding")
            entry["nul"] = enc.get("post_decode_nul_chars", 0)
            if enc.get("encoding_ambiguous"):
                entry["ambiguous"] = True
        if meta.get("preamble_lines") or meta.get("footer_lines"):
            entry["pre_foot"] = [len(meta.get("preamble_lines") or []), len(meta.get("footer_lines") or [])]
        if meta.get("header_fixes"):
            entry["header_fixes"] = [f"{hf.get('reason')}:{hf.get('normalized')}" for hf in meta["header_fixes"]]
        if meta.get("tables"):
            mixed = {tn: ti["mixed_typeof_columns"] for tn, ti in meta["tables"].items() if ti.get("mixed_typeof_columns")}
            if mixed:
                entry["sqlite_mixed_typeof"] = mixed
        sources_audit[tag] = entry

    col_means: Dict[str, Any] = {}
    for col, st in (qrep.get("column_stats") or {}).items():
        if "mean" in st and st["mean"] is not None:
            col_means[col] = {
                "n": st.get("valid_point_count"),
                "mean": round(st["mean"], 6),
                "median": round(st["median"], 6),
                "units": st.get("effective_units", []),
            }
        elif st.get("type") == "id":
            col_means[col] = {"type": "id", "distinct": st.get("distinct_count"), "leading_zeros": st.get("leading_zero_count")}
        elif st.get("pooled_statistics_withheld"):
            col_means[col] = {"withheld": st["pooled_statistics_withheld"]}

    metric_means: Dict[str, Any] = {}
    for met, ms in (qrep.get("metric_unit_stats") or {}).items():
        metric_means[met] = {
            "n": ms.get("valid_point_count"),
            "units": ms.get("units", []),
            **({"mean": round(ms["mean"], 6), "median": round(ms["median"], 6)} if ms.get("mean") is not None else {}),
            **({"withheld": ms["pooled_statistics_withheld"]} if ms.get("pooled_statistics_withheld") else {}),
        }

    review: Dict[str, Any] = {
        "row_reconciliation": qrep["row_reconciliation"],
        "sources_audit": sources_audit,
        "output_columns": (qrep.get("cleaned_table") or {}).get("columns", []),
        "dropped_columns": qrep.get("dropped_columns", []),
        "unit_conversions": {
            "total": unit_map.get("conversions_count", 0),
            "point": unit_map.get("point_value_conversions_count", 0),
            "censor": unit_map.get("censor_bound_conversions_count", 0),
            "all_round_trip_ok": unit_map.get("all_round_trip_ok", True),
        },
        "deduplication": {
            "mode": dup_groups.get("mode"),
            "primary_key": dup_groups.get("primary_key", []),
            "normalize_key": dup_groups.get("normalize_key", False),
            "keep_policy": dup_groups.get("keep_policy"),
            "groups": len(dup_groups.get("groups", [])),
            "resolved_by_policy": len(dup_groups.get("resolved_by_policy_groups", [])),
            "conflicts": len(dup_groups.get("conflict_groups", [])),
            "keyless_extra": dup_groups.get("keyless_extra_rows", 0),
        },
        "mirrors": [
            {"pair": f"{m['left']} vs {m['right']}", "equal": m["equal"], "diff": [m["left_only_count"], m["right_only_count"]]}
            for m in (qrep.get("mirrors") or [])
        ],
        "column_summary": col_means,
        "metric_summary": metric_means,
        "manual_review_by_issue": (qrep.get("manual_review_summary") or {}).get("by_issue", {}),
        "missing_materials": [x.get("issue") or str(x) for x in (qrep.get("missing_materials") or [])],
        "cannot_determine": [x.get("issue") or str(x) for x in (qrep.get("cannot_determine") or [])],
        "visual_charts": qrep.get("visual_charts", []),
        "extra_files": [x.get("path") for x in (qrep.get("extra_files") or [])],
        "rule_sources": plan.get("rule_sources", []),
    }
    return review


def run_workflow(
    input_dir: Path,
    work_dir: Path,
    *,
    case_path: Optional[Path] = None,
    out_dir: Optional[Path] = None,
    plan_path: Optional[Path] = None,
    patch_path: Optional[Path] = None,
    reuse_from: Optional[Path] = None,
    extra_fields_path: Optional[Path] = None,
    binding_path: Optional[Path] = None,
) -> int:
    """Explicit Brain-First entrypoint: execute agent-authored plan.json -> ingest/clean/report/visual_qc/verify -> contract publish."""
    input_dir = input_dir.resolve()
    resolved_case = case_path.resolve() if case_path is not None else ((input_dir / "case.json") if (input_dir / "case.json").is_file() else None)

    auto_meta: Optional[Dict[str, Any]] = None
    try:
        require(
            plan_path is not None and plan_path.is_file(),
            "Explicit `--plan <WORK_DIR>/plan.json` is required (blind auto-plan guessing is disabled). "
            "Run `io_probe.py inspect <INPUT_DIR> --out <WORK_DIR>/intake.json --draft <WORK_DIR>/plan.json` first, "
            "complete every column/unit/PK/report rule from /input/ dictionary & workorder, then pass `--plan`.",
        )
        patch_obj: Optional[Dict[str, Any]] = None
        if patch_path is not None:
            patch_obj = read_json(patch_path)
            require(isinstance(patch_obj, dict), "--patch file must contain a JSON object.")
        plan = read_json(plan_path)
        case_obj = read_json(resolved_case) if (resolved_case is not None and resolved_case.is_file()) else {"case_id": str(plan.get("case_id") or input_dir.name)}
        if patch_obj is not None:
            plan = deep_merge_plan(plan, patch_obj)
        validate_plan(plan)

        work_dir.parent.mkdir(parents=True, exist_ok=True)
        compiled_tmp = work_dir.parent / f".{work_dir.name}_compiled_plan.json"
        write_json(compiled_tmp, plan)
    except Exception as exc:
        print(json.dumps({"ok": False, "passed": False, "delivery_ready": False, "phase": "plan_compile", "error": f"{type(exc).__name__}: {exc}"}, ensure_ascii=False), file=sys.stderr)
        return 1

    try:
        rc = run_pipeline(compiled_tmp, input_dir, work_dir, reuse_from=reuse_from, quiet=True)
    finally:
        if compiled_tmp.exists():
            compiled_tmp.unlink()

    if rc != 0:
        return rc

    # Mirror effective_plan.json alongside plan.json (outside signed stage dirs so Gate 1 remains intact)
    eff_plan_path = work_dir / "effective_plan.json"
    shutil.copyfile(work_dir / "plan.json", eff_plan_path)

    state = read_json(work_dir / "state.json")
    checks = read_json(work_dir / "checks.json")
    qsum = read_json(work_dir / "clean" / "quality_summary.json")
    phases = "".join("H" if s.get("action") == "reuse" else "R" for s in state.get("steps", []))

    extra_fields = read_json(extra_fields_path) if extra_fields_path is not None else None
    binding_spec = read_json(binding_path) if binding_path is not None else None

    pub_res: Dict[str, Any] = {
        "delivery_ready": False,
        "published": False,
        "unresolved_fields": [],
        "pending_expected_files": [],
        "contract_errors": [],
    }
    if out_dir is not None:
        try:
            pub_res = publish_auto(
                case_obj,
                work_dir,
                out_dir.resolve(),
                inputs_root=input_dir,
                case_path=resolved_case,
                extra_fields=extra_fields,
                binding_spec=binding_spec,
                commit_if_ready=True,
            )
        except Exception as exc:
            print(json.dumps({"ok": False, "passed": False, "delivery_ready": False, "phase": "publish", "error": f"{type(exc).__name__}: {exc}"}, ensure_ascii=False), file=sys.stderr)
            return 1

    unres = pub_res.get("unresolved_fields", [])
    pend_f = pub_res.get("pending_expected_files", [])
    cerrs = pub_res.get("contract_errors", [])
    unsup_kw = pub_res.get("unsupported_schema_keywords", [])
    prior_out_exists = bool(out_dir is not None and (out_dir.resolve() / "result.json").is_file())
    if out_dir is None:
        next_act = f"No --out specified; re-run with --out <OUTPUT_DIR> --reuse {work_dir} --spec {eff_plan_path} to validate contract and publish."
    elif pub_res.get("delivery_ready"):
        next_act = "Published to --out. Audit quality_report.md against every workorder clause, then run portable replay from /tmp (`reproduce_cleaning.py --execute`)."
    else:
        parts = []
        top_unres = [u for u in unres if "." not in u]
        nested_unres = [u for u in unres if "." in u]
        if top_unres:
            parts.append(f"--extra-fields for {top_unres} (NO --binding needed)")
        if nested_unres:
            parts.append(f"--binding with RFC 6901 leaf $refs for nested {nested_unres}")
        if pend_f:
            parts.append(f"--patch report_options.extra_files for {pend_f}")
        if unsup_kw:
            parts.append(f"verify unsupported schema keyword(s) {unsup_kw}")
        if not parts and cerrs:
            parts.append(f"fix contract_errors {cerrs[:2]}")
        stale_note = " Prior files in --out were NOT updated by this pending run." if prior_out_exists else ""
        next_act = (
            f"NOT published to --out yet (intentional until gaps resolved; do NOT inspect scripts).{stale_note} "
            f"Run Step 2 ONCE with --reuse and --spec {eff_plan_path} supplying " + " + ".join(parts) + "."
        )

    digest: Dict[str, Any] = {
        "ok": True,
        "case_id": state["case_id"],
        "status": pub_res.get("status", state["status"]),
        "passed": bool(checks.get("all_pass")),
        "checks": f"{checks['checks_passed']}/{checks['checks_total']}",
        "phases": phases,
        "cleaned_table": qsum["cleaned_filename"],
        "delivery_ready": bool(pub_res.get("delivery_ready")),
        "published": bool(pub_res.get("published")),
        "auto_resolved_fields": pub_res.get("auto_resolved_fields", []),
        "unresolved_fields": unres,
        "pending_expected_files": pend_f,
        "contract_errors": cerrs,
        "unsupported_schema_keywords": unsup_kw,
        "next_action": next_act,
        "review": _build_review_digest(work_dir, auto_meta=auto_meta),
    }
    print(_compact_json_lines(digest))
    return 0


def run_pipeline(
    plan_path: Path,
    input_root: Path,
    dest: Path,
    *,
    reuse_from: Optional[Path] = None,
    quiet: bool = False,
) -> int:
    """Execute deterministic cleaning into a fresh `dest` folder, reusing verified unchanged checkpoints if `reuse_from` is given."""
    state: Dict[str, Any] = {
        "skill": {"name": SKILL_NAME, "version": SKILL_VERSION},
        "status": "partial",
        "phase": "setup",
        "steps": [],
    }
    dest_created = False

    def save_state() -> None:
        if not dest_created:
            return
        tmp = dest / "state.tmp"
        write_json(tmp, state)
        tmp.replace(dest / "state.json")

    try:
        dest.mkdir(parents=True, exist_ok=False)
        dest_created = True
        save_state()

        plan = read_json(plan_path)
        state["case_id"] = plan.get("case_id")
        validate_plan(plan)
        write_json(dest / "plan.json", plan)

        code_dir = dest / "code"
        code_dir.mkdir()
        scripts_root = Path(__file__).resolve().parent
        for fn in CODE_FILES:
            shutil.copyfile(scripts_root / fn, code_dir / fn)

        env = _env_snapshot()
        state["environment"] = env
        state["code"] = dir_hashes(code_dir)
        state["plan_sha256"] = digest_file(dest / "plan.json")
        (dest / "versions.txt").write_bytes(
            (f"python=={env['python']}\n" + "".join(f"{k}=={v}\n" for k, v in env["packages"].items() if v)).encode("utf-8")
        )
        (dest / "replay.md").write_bytes(
            (
                "Reproduce core cleaned & report artifacts from this work run directory and original DATA_ROOT:\n\n"
                "    python3 -B code/pipeline.py run plan.json DATA_ROOT ../replay_run\n"
                "    python3 -B code/verify.py . --inputs DATA_ROOT --other ../replay_run\n"
                "    python3 -B code/pipeline.py run UPDATED_PLAN DATA_ROOT ../revised_run --reuse .\n"
            ).encode("utf-8")
        )

        prev_steps: Dict[str, Dict[str, Any]] = {}
        if reuse_from is not None:
            require(reuse_from.resolve() != dest.resolve(), "Cannot --reuse from the same destination directory.")
            try:
                old_st = read_json(reuse_from / "state.json")
                prev_steps = {s["phase"]: s for s in old_st.get("steps", []) if s.get("complete")}
            except Exception as exc:
                state["reuse_warning"] = f"Previous checkpoint unreadable; running cold: {exc}"

        inputs_sha: Dict[str, str] = {}
        for tag, spec in plan["sources"].items():
            validate_source_tag(tag)
            inputs_sha[tag] = digest_file(safe_rel_path(input_root, spec["file"]))
        state["inputs"] = inputs_sha

        # Track dictionary / QC rules / workorder file hashes in clean/report signatures (V01)!
        rule_sources_sha: Dict[str, str] = {}
        for rel_rs in plan.get("rule_sources") or []:
            rule_sources_sha[str(rel_rs)] = digest_file(safe_rel_path(input_root, str(rel_rs)))
        state["rule_sources"] = rule_sources_sha

        cfgs = stage_configs(plan)
        prev_sig = "start"
        for idx, phase in enumerate(PHASES):
            t0 = time.monotonic()
            state["phase"] = phase
            sig = stage_signature(idx, prev_sig, cfgs[idx], state)
            old_s = prev_steps.get(phase, {})
            step_rec: Dict[str, Any] = {"phase": phase, "signature": sig, "complete": False, "action": "run"}
            state["steps"].append(step_rec)
            save_state()

            phase_dir = dest / phase
            can_reuse = False
            if reuse_from is not None and old_s.get("signature") == sig:
                try:
                    can_reuse = bool(old_s.get("outputs")) and dir_hashes(reuse_from / phase) == old_s["outputs"]
                except Exception:
                    can_reuse = False
                if not can_reuse:
                    step_rec["reason"] = "checkpoint outputs missing or altered"
            elif reuse_from is not None:
                step_rec["reason"] = "upstream, plan, rule_sources, code, or environment changed"

            if can_reuse:
                shutil.copytree(reuse_from / phase, phase_dir)
                require(dir_hashes(phase_dir) == old_s["outputs"], "Checkpoint changed during copy.")
                step_rec["action"] = "reuse"
            else:
                if phase == "ingest":
                    cat = _run_ingest(input_root, plan["sources"], phase_dir, expected_headers=_expected_headers_from_plan(plan))
                    require({k: v["sha256"] for k, v in cat.items()} == inputs_sha, "Input file changed during ingest.")
                elif phase == "clean":
                    run_clean(dest / "ingest", plan, phase_dir)
                elif phase == "report":
                    run_report(dest, plan, phase_dir)

            step_rec["outputs"] = dir_hashes(phase_dir)
            step_rec["seconds"] = round(time.monotonic() - t0, 5)
            step_rec["complete"] = True
            prev_sig = fingerprint([sig, step_rec["outputs"]])
            save_state()

        state["phase"] = "verify"
        save_state()
        checks = validate_run(dest, inputs_root=input_root, internal=True)
        write_json(dest / "checks.json", checks)

        qrep = read_json(dest / "report" / "quality_report.json")
        qsum = read_json(dest / "clean" / "quality_summary.json")
        state["status"] = str(qrep.get("recommended_status") or "completed")
        state["phase"] = "finished"
        write_json(
            dest / "index.json",
            {
                "case_id": plan["case_id"],
                "status": state["status"],
                "cleaned_filename": qsum["cleaned_filename"],
                "row_reconciliation": qrep["row_reconciliation"],
                "manual_review_count": qrep["manual_review_summary"]["total_items"],
                "missing_materials": qrep["missing_materials"],
                "cannot_determine": qrep["cannot_determine"],
                "execution_failures": qrep["execution_failures"],
                "checks_passed": checks["checks_passed"],
                "checks_total": checks["checks_total"],
            },
        )
        state["final"] = {fn: digest_file(dest / fn) for fn in ("index.json", "checks.json", "replay.md", "versions.txt")}
        save_state()
    except Exception as exc:
        state["status"] = "failed"
        state["error"] = f"{type(exc).__name__}: {exc}"
        state["recovery"] = "Fix plan.json or inputs, then re-run into a new directory with --reuse pointing to this failed folder."
        save_state()
        print(json.dumps({"case_id": state.get("case_id"), "status": "failed", "phase": state.get("phase"), "error": state["error"]}, ensure_ascii=False), file=sys.stderr)
        return 1

    if not quiet:
        out_summary = {
            "case_id": state["case_id"],
            "status": state["status"],
            "phases": [s["action"] for s in state["steps"]],
            "cleaned_table": qsum["cleaned_filename"],
            "row_reconciliation": qrep["row_reconciliation"],
            "manual_review_count": qrep["manual_review_summary"]["total_items"],
            "checks": f"{checks['checks_passed']}/{checks['checks_total']}",
        }
        print(json.dumps(out_summary, ensure_ascii=False, indent=2))
    return 0


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="Checkpoint-reusable scientific data cleaning pipeline.")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p_run = sub.add_parser("run", help="Run ingest -> clean -> report -> verify (plus auto-plan & publish in --input-dir mode).")
    # Legacy v2.x positional arguments (preserved for 100% backward compatibility)
    p_run.add_argument("plan", nargs="?", type=Path, default=None)
    p_run.add_argument("input_root", nargs="?", type=Path, default=None)
    p_run.add_argument("dest", nargs="?", type=Path, default=None)
    # Unified v3.0 flag interface
    p_run.add_argument("--input-dir", type=Path, default=None, help="Input directory for unified v3.0 auto-plan + publish mode.")
    p_run.add_argument("--case", type=Path, default=None, help="Optional case.json path (defaults to <input-dir>/case.json).")
    p_run.add_argument("--work", type=Path, default=None, help="Fresh checkpoint work directory for unified v3.0 mode.")
    p_run.add_argument("--out", type=Path, default=None, help="Target output directory to publish verified deliverables.")
    p_run.add_argument("--plan", "--spec", dest="spec_path", type=Path, default=None, help="Optional explicit or previous effective_plan.json.")
    p_run.add_argument("--patch", type=Path, default=None, help="Optional JSON patch deep-merged onto auto/spec plan.")
    p_run.add_argument("--reuse", type=Path, default=None, help="Optional previous run directory to reuse unchanged stages.")
    p_run.add_argument("--extra-fields", type=Path, default=None, help="Optional JSON object of non-computed narrative/custom result.json fields.")
    p_run.add_argument("--binding", type=Path, default=None, help="Optional explicit RFC 6901 binding.json override.")
    args = ap.parse_args(argv)

    if args.input_dir is not None:
        if args.work is None:
            ap.error("--work is required when using --input-dir.")
        return run_workflow(
            args.input_dir,
            args.work,
            case_path=args.case,
            out_dir=args.out,
            plan_path=args.spec_path,
            patch_path=args.patch,
            reuse_from=args.reuse,
            extra_fields_path=args.extra_fields,
            binding_path=args.binding,
        )

    if args.plan is None or args.input_root is None or args.dest is None:
        ap.error("Provide either positional (plan input_root dest) or unified (--input-dir --work [--out ...]).")
    return run_pipeline(args.plan, args.input_root, args.dest, reuse_from=args.reuse)


if __name__ == "__main__":
    raise SystemExit(main())
