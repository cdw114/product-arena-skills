"""Run a case stage sequentially and persist a summary after every case."""
import argparse
import datetime
import json
import os
import subprocess
import sys
import time
import math
from pathlib import Path
import mew_lib as L


def save_summary(output, summary):
    L.write_json(str(output / "batch_summary.json"), summary)
    lines = ["# Batch delivery", "", "| Case | Status | Process | Seconds | Result |",
             "|---|---|---|---|---|"]
    for record in summary["cases"]:
        label = str(record.get("case_id") or record["input"]).replace("|", "\\|")
        lines.append("| %s | %s | %s | %s | %s |" % (
            label, record.get("status", "pending"), record["state"],
            record.get("elapsed_seconds", ""), os.path.join(record["out"], "result.json")))
    lines.extend(["", "Model requests and response tokens are unknown unless measured by the execution host.",
                  "Elapsed seconds cover this script stage only; drafting/model time is not included."])
    L.write_text(str(output / "batch_summary.md"), "\n".join(lines) + "\n")


def overlaps(first, second):
    first, second = os.path.normcase(first), os.path.normcase(second)
    try:
        return os.path.commonpath([first, second]) in (first, second)
    except ValueError:
        return False  # Different Windows drives.


def fail_case(case, stage, message):
    from run_case import record_stage
    try:
        previous = L.load_json(os.path.join(case["out"], "result.json"))
        if not isinstance(previous, dict):
            from emit_outputs import initialize_checkpoint
            previous = initialize_checkpoint(case["input"], case["work"], case["out"])
        completed = (previous.get("execution") or {}).get("completed_stages", [])
        record_stage(case["out"], stage, completed, [{"stage": stage, "kind": "batch_execution_failed", "message": message}])
        return None
    except (OSError, ValueError, KeyError, TypeError) as error:
        return str(error)


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--spec", required=True, help="JSON object with cases and per-case input/work/out paths")
    ap.add_argument("--stage", choices=("prepare", "finalize", "validate"), required=True)
    ap.add_argument("--out", required=True, help="batch summary directory")
    ap.add_argument("--timeout", type=float, default=900)
    ap.add_argument("--total-timeout", type=float, default=900, help="wall-clock limit for this batch stage, not LLM drafting")
    args = ap.parse_args()
    if any(not math.isfinite(v) or v <= 0 for v in (args.timeout, args.total_timeout)):
        ap.error("timeouts must be finite and positive")
    spec = Path(args.spec).resolve()
    try:
        cases = json.loads(spec.read_text(encoding="utf-8-sig"))["cases"]
        if not isinstance(cases, list) or not cases or any(not isinstance(c, dict) for c in cases):
            raise ValueError("cases must be a nonempty list of case objects")
        if any(not isinstance(c.get(k), str) or not c[k].strip() for c in cases for k in ("input", "work", "out")):
            raise ValueError("each case requires nonempty input, work and out paths")
    except (OSError, ValueError, KeyError, TypeError) as error:
        ap.error(str(error))
    paths = []
    for case in cases:
        for key in ("input", "work", "out"):
            case[key] = str((spec.parent / case[key]).resolve())
        paths.extend([case["work"], case["out"]])
    if any(overlaps(a, b) for i, a in enumerate(paths) for b in paths[i+1:]):
        ap.error("work and out directories must be separate and may not contain each other")
    if any(overlaps(path, case["input"]) for path in paths for case in cases):
        ap.error("work/out directories must not overlap any input directory")
    output = Path(args.out).resolve()
    if any(overlaps(str(output), case[k]) for case in cases for k in ("input", "work", "out")):
        ap.error("batch summaries must be separate from every case input/work/out directory")
    started = time.monotonic()
    run_id = datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    summary = {"stage": args.stage, "started_at": datetime.datetime.now(datetime.timezone.utc).isoformat(),
               "run_id": run_id, "spec": str(spec), "total_timeout": args.total_timeout,
               "timing_scope": "script stage only; excludes LLM drafting", "cases": [
                   {"input": c["input"], "work": c["work"], "out": c["out"], "case_id": c.get("case_id"),
                    "state": "pending", "status": "pending", "model_requests": None, "response_tokens": None}
                   for c in cases]}
    output.mkdir(parents=True, exist_ok=True)
    logs = output / "logs" / run_id
    logs.mkdir(parents=True)
    save_summary(output, summary)
    for index, case in enumerate(cases):
        start = time.monotonic()
        record = summary["cases"][index]
        record["state"] = "running"
        save_summary(output, summary)
        remaining = args.total_timeout - (time.monotonic() - started)
        error_message = None
        try:
            if remaining <= 0:
                raise subprocess.TimeoutExpired("batch total wall-clock budget", args.total_timeout)
            cmd = [sys.executable, "-B", str(Path(__file__).with_name("run_case.py")),
                   "--stage", args.stage, "--input", case["input"], "--work", case["work"],
                   "--out", case["out"], "--docx", "none"]
            record["argv"] = cmd
            record["cwd"] = os.getcwd()
            record["log"] = str(logs / ("case-%d.log" % (index+1)))
            env = dict(os.environ, PYTHONIOENCODING="utf-8")
            with open(record["log"], "w", encoding="utf-8") as log:
                proc = subprocess.run(cmd, stdout=log, stderr=log, timeout=min(args.timeout, remaining), env=env)
            record["return_code"] = proc.returncode
            record["state"] = "completed"
        except subprocess.TimeoutExpired as error:
            record.update(state="timeout", return_code=None)
            error_message = str(error)
        except OSError as error:
            record.update(state="failed", error=str(error), return_code=None)
            error_message = str(error)
        if error_message:
            record["error"] = error_message
            write_error = fail_case(case, args.stage, error_message)
            if write_error:
                record["checkpoint_error"] = write_error
        result = L.load_json(os.path.join(case["out"], "result.json"))
        if not isinstance(result, dict):
            result = {}
            record.update(state="failed", return_code=record.get("return_code") or 2)
            record["error"] = error_message = "stage left no valid result.json"
            write_error = fail_case(case, args.stage, error_message)
            if write_error:
                record["checkpoint_error"] = write_error
            repaired = L.load_json(os.path.join(case["out"], "result.json"))
            if isinstance(repaired, dict):
                result = repaired
        if record.get("return_code") not in (0, None) and result.get("status") == "success":
            error_message = "stage exited with a failure but left an earlier success result"
            write_error = fail_case(case, args.stage, error_message)
            record["error"] = error_message
            if write_error:
                record["checkpoint_error"] = write_error
            repaired = L.load_json(os.path.join(case["out"], "result.json"))
            result = repaired if isinstance(repaired, dict) else {}
        record.update(case_id=result.get("case_id") or case.get("case_id"),
                      status="partial" if error_message else result.get("status", "missing"),
                      execution=result.get("execution"), elapsed_seconds=round(time.monotonic()-start,3),
                      model_requests=None, response_tokens=None)
        save_summary(output, summary)
    summary.update(completed_at=datetime.datetime.now(datetime.timezone.utc).isoformat(),
                   elapsed_seconds=round(time.monotonic()-started, 3))
    failed = any(r.get("return_code") != 0 for r in summary["cases"])
    summary["status"] = "partial" if failed else "completed"
    save_summary(output, summary)
    L.write_json(str(logs / "batch_summary.json"), summary)
    return int(failed)


if __name__ == "__main__":
    sys.exit(main())
