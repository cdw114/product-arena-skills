"""Run independently generated writing tasks through a configured external harness.

The harness command is a JSON argv array. It receives the complete task on stdin.
No prepared draft or ledger is installed in a run. This runner uses the same input
copies, timeout and harness command for all conditions and records infrastructure
errors separately from writing outcomes. Quality ratings are collected blind.
"""

import argparse
import hashlib
import json
import os
from pathlib import Path
import random
import shutil
import subprocess
import time


def has_infrastructure_error(events):
    return any(code in events for code in (
        "MISSING_CREDENTIAL", "RATE_LIMIT", "QUOTA_EXCEEDED", "ECONNREFUSED",
        "AUTHENTICATION_FAILED", "grantWrite", "sandbox setup"))


def stop_on_quota():
    """Stop the remaining batch once the upstream reports exhausted quota."""
    value = os.environ.get("COMPARE_STOP_ON_QUOTA", "").strip().lower()
    return value not in ("", "0", "false", "no")


def digest(root):
    items = [(p.relative_to(root).as_posix(), hashlib.sha256(p.read_bytes()).hexdigest())
             for p in sorted(root.rglob("*")) if p.is_file() and "__pycache__" not in p.parts]
    return hashlib.sha256(json.dumps(items).encode()).hexdigest()


def run_case(config, condition, case, repeat, out):
    run_id = "%s-%s-%d" % (condition["name"], case["name"], repeat)
    root = out / "runs" / run_id
    root.mkdir(parents=True, exist_ok=False)
    shutil.copytree(case["input"], root / "input")
    (root / "work").mkdir()
    (root / "output").mkdir()
    skill_note = "Complete the writing task using the input files and your normal capabilities."
    skill_hash = None
    if condition.get("skill"):
        shutil.copytree(condition["skill"], root / "skill")
        skill_hash = digest(root / "skill")
        skill_note = "Use the skill in %s. Read SKILL.md, and use its scripts and references as needed." % (root / "skill" / "SKILL.md")
    task = (
        "%s\nInput directory: %s\nWork directory: %s\nFinal editable artifacts: %s\n"
        "Read input/case.json and input/task.md, then the actual materials. "
        "The /input and /app paths in a skill refer to these supplied directories. "
        "Use UTF-8 and python -B. Work only inside this run directory. "
        "Save a complete first draft early. Finish the task within %d seconds. "
        "Write output/result.json with case_id, introduction_related_work, status and sources, "
        "and save the editable prose. Do not access sibling runs, other versions or benchmark ratings. "
        "Return a short completion message." %
        (skill_note, root / "input", root / "work", root / "output", config["timeout_s"])
    )
    text_mode = config.get("mode") == "text_drafting"
    if text_mode:
        # Common preprocessing is fixed for every condition. This comparison
        # measures generation from source text, not each skill's PDF runtime.
        import sys
        sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
        import introlib
        materials = []
        for path in sorted((root / "input").rglob("*")):
            if path.is_file():
                if path.suffix.lower() == ".pdf":
                    value, _ = introlib.extract_pdf_text(str(path))
                else:
                    value = introlib.read_text(str(path))
                materials.append({"file": path.name, "text": value})
        guidance = ""
        if condition.get("skill"):
            guidance = load_guidance(root / "skill", condition)
        task = (
            "Complete the writing task using only the supplied source text. All conditions receive "
            "the same source extraction. Work within this response. Do not use tools, commands, "
            "subagents or outside knowledge. Return ONE JSON object with case_id, introduction_related_work "
            "(the complete editable prose), status, references_used, sources (claim and verbatim source excerpts), "
            "uncertainty and changes. Follow the original case.json and task.md. "
            "Review architecture, comparisons, citations and the gap's evidence coverage before returning.\n"
            + ("Apply this writing skill and its guidance:\n" + guidance if guidance else "")
            + "\nSOURCE MATERIALS\n" + json.dumps(materials, ensure_ascii=False)
        )
    (root / "prompt.txt").write_text(task, encoding="utf-8")
    started = time.time()
    record = {"run_id": run_id, "condition": condition["name"], "case": case["name"], "repeat": repeat,
              "input_sha256": digest(root / "input"), "skill_sha256": skill_hash,
              "harness_argv": config["command"], "timeout_s": config["timeout_s"]}
    record["mode"] = config.get("mode", "end_to_end")
    if text_mode:
        supplied = guidance.encode("utf-8")
        record["guidance_bytes"] = len(supplied)
        record["guidance_sha256"] = hashlib.sha256(supplied).hexdigest()
    env = dict(os.environ, PYTHONUTF8="1", PYTHONIOENCODING="utf-8", PYTHONDONTWRITEBYTECODE="1")
    with (root / "events.jsonl").open("w", encoding="utf-8") as stdout, (root / "stderr.txt").open("w", encoding="utf-8") as stderr:
        process = subprocess.Popen(config["command"], cwd=root, stdin=subprocess.PIPE,
                                   stdout=stdout, stderr=stderr, env=env, text=True, encoding="utf-8")
        try:
            process.communicate(task, timeout=config["timeout_s"])
            record["exit_code"] = process.returncode
        except subprocess.TimeoutExpired:
            # Windows child processes need their entire tree stopped.
            if os.name == "nt":
                subprocess.run(["taskkill", "/PID", str(process.pid), "/T", "/F"], capture_output=True)
            else:
                process.kill()
            process.wait()
            record["timeout"] = True
    record["wall_time_s"] = round(time.time() - started, 2)
    events = (root / "events.jsonl").read_text(encoding="utf-8")
    record["infrastructure_error"] = has_infrastructure_error(events)
    if text_mode:
        final = ""
        for line in events.splitlines():
            try:
                event = json.loads(line)
            except ValueError:
                continue
            if event.get("type") == "final":
                final = event.get("text", "")
        (root / "model_answer.txt").write_text(final, encoding="utf-8")
        try:
            first, last = final.index("{"), final.rindex("}")
            parsed = json.loads(final[first:last + 1])
            (root / "output" / "result.json").write_text(json.dumps(parsed, ensure_ascii=False, indent=2), encoding="utf-8")
            (root / "output" / "introduction_related_work.md").write_text(parsed.get("introduction_related_work", ""), encoding="utf-8")
        except (ValueError, TypeError):
            record["invalid_final_json"] = True
    try:
        result = json.loads((root / "output" / "result.json").read_text(encoding="utf-8-sig"))
        prose = result.get("introduction_related_work") or ""
        if not isinstance(prose, str):
            prose = json.dumps(prose, ensure_ascii=False)
        record["result_present"] = True
        record["prose_present"] = bool(prose.strip())
        record["reported_status"] = result.get("status")
    except (ValueError, OSError):
        prose = ""
        record["result_present"] = record["prose_present"] = False
    record["prose_sha256"] = hashlib.sha256(prose.encode()).hexdigest()
    (root / "record.json").write_text(json.dumps(record, ensure_ascii=False, indent=2), encoding="utf-8")
    return record, prose


def load_guidance(skill, condition):
    """Use the declared writing guidance for a text-only comparison."""
    skill = skill.resolve()
    selected = condition.get("guidance_files")
    if selected is None:
        files = [skill / "SKILL.md"] + sorted((skill / "references").glob("*.md"))
    else:
        if not isinstance(selected, list) or not all(isinstance(name, str) for name in selected):
            raise ValueError("guidance_files must be a list of paths relative to the skill.")
        files = [(skill / name).resolve() for name in selected]
        for path in files:
            path.relative_to(skill)
    return "\n\n".join(path.read_text(encoding="utf-8") for path in files)


def summarize(records, ratings):
    by_condition = {}
    for record in records:
        rows = by_condition.setdefault(record["condition"], [])
        rows.append(record)
    summary = {}
    for condition, rows in by_condition.items():
        valid = [row for row in rows if not row["infrastructure_error"]]
        judged = [ratings[row["run_id"]] for row in valid if row["run_id"] in ratings]
        summary[condition] = {
            "runs": len(rows), "infrastructure_errors": len(rows) - len(valid),
            "prose_delivered": sum(row["prose_present"] for row in valid),
            "wall_time_s": [row["wall_time_s"] for row in valid],
            "judged": len(judged),
            "serious_errors": sum(row["serious_errors"] for row in judged),
            "worst_quality": min((row["quality"] for row in judged), default=None),
            "mean_quality": sum(row["quality"] for row in judged) / len(judged) if judged else None,
        }
    return summary


def export_reference_context(run_root, blind_folder):
    """Give a blinded reviewer the citation evidence delivered with the prose."""
    path = run_root / "output" / "result.json"
    try:
        result = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return
    fields = ("references_used", "citation_map")
    context = {name: result[name] for name in fields if name in result}
    details = result.get("result") or {}
    if isinstance(details, dict):
        context.update({name: details[name] for name in
                        ("reference_numbering", "original_to_output_numbers") if name in details})
    if context:
        (blind_folder / "reference_context.json").write_text(
            json.dumps(context, ensure_ascii=False, indent=2), encoding="utf-8")
    for name in ("refs_cited.txt", "refs_cited.bib"):
        source = run_root / "output" / name
        if source.is_file():
            shutil.copy2(source, blind_folder / name)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--config", required=True)
    parser.add_argument("--out", required=True)
    parser.add_argument("--summarize", action="store_true")
    args = parser.parse_args()
    out = Path(args.out).resolve()
    out.mkdir(parents=True, exist_ok=True)
    config = json.loads(Path(args.config).read_text(encoding="utf-8"))
    if not isinstance(config["command"], list) or config["timeout_s"] > 900:
        raise ValueError("Use an explicit argv list and a timeout no greater than 900 seconds.")
    records, blind = [], {}
    if not args.summarize:
        jobs = [(condition, case, repeat) for repeat in range(1, config.get("repeats", 1) + 1)
                for case in config["cases"] for condition in config["conditions"]]
        random.Random(config.get("order_seed", 481)).shuffle(jobs)
        for index, (condition, case, repeat) in enumerate(jobs, 1):
            record, prose = run_case(config, condition, case, repeat, out)
            records.append(record)
            code = "sample-%03d" % index
            blind[record["run_id"]] = code
            folder = out / "blind" / case["name"] / code
            folder.mkdir(parents=True)
            (folder / "draft.md").write_text(prose, encoding="utf-8")
            export_reference_context(out / "runs" / record["run_id"], folder)
            (folder / "rating.json").write_text(json.dumps({
                "complete": None, "serious_errors": None, "quality": None,
                "evidence": [], "criteria": ["task constraints", "facts and citations", "comparison", "gap and contribution"]
            }, indent=2), encoding="utf-8")
            (out / "blind_key.json").write_text(json.dumps(blind), encoding="utf-8")
            print(json.dumps(record, ensure_ascii=False), flush=True)
            events = (out / "runs" / record["run_id"] / "events.jsonl").read_text(encoding="utf-8")
            if stop_on_quota() and "QUOTA_EXCEEDED" in events:
                # Do not spend requests on a run the upstream has already refused.
                note = {
                    "stopped_run": record["run_id"],
                    "reason": "QUOTA_EXCEEDED",
                    "not_started": ["%s-%s-%d" % (c["name"], ca["name"], r) for c, ca, r in jobs[index:]],
                    "stopped_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
                }
                (out / "batch_abort.json").write_text(json.dumps(note, ensure_ascii=False, indent=2), encoding="utf-8")
                record["batch_stopped_on_quota"] = True
                (out / "runs" / record["run_id"] / "record.json").write_text(
                    json.dumps(record, ensure_ascii=False, indent=2), encoding="utf-8")
                print(json.dumps({"aborted": note}, ensure_ascii=False), flush=True)
                break
    records = []
    for path in sorted((out / "runs").glob("*/record.json")):
        record = json.loads(path.read_text(encoding="utf-8"))
        events_path = path.with_name("events.jsonl")
        if not record["result_present"] and not record["infrastructure_error"] and events_path.is_file():
            record["infrastructure_error"] = has_infrastructure_error(events_path.read_text(encoding="utf-8"))
        records.append(record)
    key_path = out / "blind_key.json"
    key = json.loads(key_path.read_text(encoding="utf-8")) if key_path.exists() else {}
    ratings = {}
    for record in records:
        code = key.get(record["run_id"])
        path = out / "blind" / record["case"] / str(code) / "rating.json"
        if path.exists():
            row = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(row.get("serious_errors"), int) and isinstance(row.get("quality"), (int, float)):
                ratings[record["run_id"]] = row
    (out / "summary.json").write_text(json.dumps(summarize(records, ratings), ensure_ascii=False, indent=2), encoding="utf-8")


if __name__ == "__main__":
    main()
