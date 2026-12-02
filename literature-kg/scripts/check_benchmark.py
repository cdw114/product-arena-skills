#!/usr/bin/env python3
"""Run the bundled synthetic benchmark and retain its acceptance evidence."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import subprocess
import sys


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--evidence-dir", type=Path, required=True)
    args = parser.parse_args()

    skill_dir = Path(__file__).resolve().parents[1]
    evidence = args.evidence_dir.resolve()
    if evidence == skill_dir or skill_dir in evidence.parents:
        parser.error("--evidence-dir must be outside the skill tree")
    try:
        evidence.mkdir(parents=True, exist_ok=False)
    except OSError as exc:
        parser.error(str(exc))

    report = evidence / "benchmark.json"
    command = [
        sys.executable, "-B", str(skill_dir / "scripts" / "run_benchmark.py"),
        "--json-out", str(report),
    ]
    benchmark_exit = None
    acceptance_exit = 1
    with (evidence / "benchmark.log").open("w", encoding="utf-8") as log:
        try:
            benchmark_exit = subprocess.run(command, stdout=log, stderr=subprocess.STDOUT).returncode
            if benchmark_exit == 0:
                cases = json.loads(report.read_text(encoding="utf-8"))["per_case"]
                failures = [
                    case["id"] for case in cases if any(
                        case["skill"][field] != expected for field, expected in (
                            ("validator_errors", 0),
                            ("self_loops", 0),
                            ("quote_hit_rate", 1),
                            ("value_grounding_rate", 1),
                            ("alignment_accuracy", 1),
                        )
                    )
                ]
                if len(cases) == 3 and not failures:
                    acceptance_exit = 0
                log.write(f"Checked {len(cases)} synthetic cases. Failed cases: {failures}\n")
        except (OSError, ValueError, KeyError, TypeError) as exc:
            log.write(f"Acceptance error: {exc}\n")

    record = {
        "cwd": str(Path.cwd()),
        "acceptance_command": [sys.executable, "-B", *sys.argv],
        "benchmark_command": command,
        "benchmark_exit_code": benchmark_exit,
        "exit_code": acceptance_exit,
    }
    (evidence / "command.json").write_text(json.dumps(record, indent=2) + "\n", encoding="utf-8")
    print(f"Synthetic benchmark acceptance exit {acceptance_exit}. Evidence: {evidence}")
    return acceptance_exit


if __name__ == "__main__":
    sys.exit(main())
