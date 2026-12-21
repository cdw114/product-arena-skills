"""Content-addressed 3-stage checkpoint cleaning pipeline (ingest -> clean -> report -> verify) with --reuse and rule_sources tracking."""

from __future__ import annotations

import argparse
import importlib.metadata
import json
import platform
import shutil
import sqlite3
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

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
from verify import CODE_FILES, PHASES, dir_hashes, fingerprint, stage_configs, stage_signature, validate_run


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
    exp = set()
    for cn, cs in (plan.get("columns") or {}).items():
        exp.add(str(cn))
        if isinstance(cs, dict):
            for a in cs.get("aliases") or []:
                exp.add(str(a))
    for k in (plan.get("deduplication") or {}).get("primary_key") or []:
        exp.add(str(k))
    ls = plan.get("long_schema") or {}
    for k in ("metric_column", "value_column", "unit_column"):
        if ls.get(k):
            exp.add(str(ls[k]))
    return exp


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


def run_pipeline(plan_path: Path, input_root: Path, dest: Path, *, reuse_from: Optional[Path] = None) -> int:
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
    p_run = sub.add_parser("run", help="Run ingest -> clean -> report -> verify into a fresh directory.")
    p_run.add_argument("plan", type=Path)
    p_run.add_argument("input_root", type=Path)
    p_run.add_argument("dest", type=Path)
    p_run.add_argument("--reuse", type=Path, default=None, help="Optional previous run directory to reuse unchanged stages.")
    args = ap.parse_args(argv)
    return run_pipeline(args.plan, args.input_root, args.dest, reuse_from=args.reuse)


if __name__ == "__main__":
    raise SystemExit(main())
