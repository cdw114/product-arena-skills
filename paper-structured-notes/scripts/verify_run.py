#!/usr/bin/env python3
"""Replay draft validation and output audit into a fresh evidence directory."""

import argparse
import json
from pathlib import Path
import subprocess
import sys


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("work", type=Path)
    parser.add_argument("evidence", type=Path)
    parser.add_argument("--case", type=Path)
    parser.add_argument("--task", type=Path)
    args = parser.parse_args()
    for flag, path in [("--case", args.case), ("--task", args.task)]:
        if path is not None and not path.is_file():
            parser.error(f"{flag} must name an existing file: {path}")

    skill = Path(__file__).resolve().parents[1]
    evidence = args.evidence.resolve()
    if evidence == skill or skill in evidence.parents:
        parser.error("the evidence directory must be outside the shared skill")
    try:
        evidence.mkdir(parents=True, exist_ok=False)
    except OSError as error:
        parser.error(str(error))

    out = evidence / "output"
    entry = [sys.executable, "-B", str(skill / "scripts" / "run.py")]
    validate = [*entry, "validate", "--work", str(args.work), "--out", str(out)]
    check = [*entry, "check", str(out)]
    if args.case:
        validate.extend(["--case-json", str(args.case)])
        check.extend(["--case", str(args.case)])
    if args.task:
        validate.extend(["--task-md", str(args.task)])

    records = []
    for name, command in [("validate", validate), ("check", check)]:
        log = evidence / f"{name}.log"
        with log.open("wb") as log_file:
            result = subprocess.run(command, stdout=log_file, stderr=subprocess.STDOUT)
        records.append({"argv": command, "cwd": str(Path.cwd()),
                        "exit_code": result.returncode, "log": log.name})

    (evidence / "commands.json").write_text(json.dumps(records, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    validation = out / "validation.json"
    status = None
    if validation.is_file():
        status = json.loads(validation.read_text(encoding="utf-8")).get("status")
    print(f"validation status: {status or 'unavailable'}; evidence: {evidence}")
    return 0 if status == "success" and all(record["exit_code"] == 0 for record in records) else 1


if __name__ == "__main__":
    sys.exit(main())
