"""Replay papertrans verification on a snapshot and retain the command and output."""

import argparse
import json
from pathlib import Path
import shutil
import subprocess
import sys


SKILL = Path(__file__).resolve().parents[1]
REQUIRED = ("segments.json", "translations.json", "batches/marks.json")
OPTIONAL = (
    "plan.json",
    "glossary_effective.json",
    "glossary_reviewed.json",
    "glossary_candidates.json",
    "semantic_review.json",
)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--work", required=True, type=Path, help="existing papertrans work directory")
    parser.add_argument("--evidence", required=True, type=Path, help="new directory for verification evidence")
    parser.add_argument("--lang", required=True, help="same target language as prepare")
    args = parser.parse_args()
    work = args.work.resolve()
    evidence = args.evidence.resolve()
    if work.is_relative_to(SKILL) or evidence.is_relative_to(SKILL):
        parser.error("work and evidence must be outside the shared skill directory")
    if evidence.is_relative_to(work):
        parser.error("evidence must be separate from the work directory")
    if evidence.exists():
        parser.error("evidence directory must be new")

    snapshot = evidence / "snapshot"
    snapshot.mkdir(parents=True)
    command = [sys.executable, "-B", "-X", "utf8", "-m", "papertrans.cli",
               "verify", str(snapshot), "--lang", args.lang]
    log_path = evidence / "verify.log"
    try:
        for name in REQUIRED + OPTIONAL:
            source = work / name
            if name in OPTIONAL and not source.is_file():
                continue
            destination = snapshot / name
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source, destination)
        with log_path.open("wb") as log:
            exit_code = subprocess.run(command, cwd=SKILL, stdout=log, stderr=subprocess.STDOUT).returncode
        executed = True
    except OSError as error:
        log_path.write_text(f"{error}\n", encoding="utf-8")
        exit_code = 1
        executed = False
    record = {
        "argv": command,
        "cwd": str(SKILL),
        "input_work_dir": str(work),
        "executed": executed,
        "exit_code": exit_code,
        "log": log_path.name,
    }
    (evidence / "command.json").write_text(
        json.dumps(record, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    print(f"Verification exit status: {exit_code}. Evidence: {evidence}")
    return exit_code


if __name__ == "__main__":
    sys.exit(main())
