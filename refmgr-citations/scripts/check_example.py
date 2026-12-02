#!/usr/bin/env python3
"""Run the bundled reference-management example and retain offline check evidence."""

import argparse
import json
from pathlib import Path
import subprocess
import sys


def check_outputs(output):
    result = json.loads((output / "result.json").read_text(encoding="utf-8"))
    manuscript = (output / "manuscript_revised.md").read_text(encoding="utf-8")
    references = (output / "references_gbt7714.txt").read_text(encoding="utf-8")
    body, _, reference_section = manuscript.partition("## 参考文献")
    dedup = result["dedup"]
    contract = result["output_contract_check"]
    pairs = result["claim_citation"]["pairs"]
    checks = {
        "First paragraph uses first-appearance numbering": all(
            text in body
            for text in ("突破[1]", "摒弃了循环结构[2]", "进行了扩展[3,4]")
        ),
        "Figure caption uses the synchronized number": "图 1 示意图（引自[2]）" in body,
        "Manuscript bibliography matches the nonempty export": bool(references.strip())
        and reference_section.strip().splitlines() == references.strip().splitlines(),
        "Seven library records become six": dedup["stats"] == {"input": 7, "output": 6, "merged": 1},
        "Preprint and published version remain distinct and linked": any(
            link["preprint_ref_id"] == "R007" and link["published_ref_id"] == "R001"
            for link in dedup["version_links"]
        ),
        "Unconfirmed source and missing figure remain visible": result["status"] == "partial"
        and "U008" in result["renumber"]["order"]
        and any(pair["cid"] == "C006" and pair["verdict"] == "insufficient" for pair in pairs),
        "Fixture contract has no missing keys or artifact errors": not contract["missing"]
        and not contract["artifact_errors"],
    }
    report = "\n".join(f"{'PASS' if passed else 'FAIL'}  {name}" for name, passed in checks.items())
    return int(not all(checks.values())), report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("evidence", type=Path, help="new evidence directory outside the skill")
    args = parser.parse_args()
    skill = Path(__file__).resolve().parents[1]
    evidence = args.evidence.resolve()
    if evidence == skill or skill in evidence.parents:
        parser.error("the evidence destination must be outside the skill directory")
    try:
        evidence.mkdir(parents=True, exist_ok=False)
    except OSError as error:
        parser.error(str(error))

    examples = skill / "examples"
    output = evidence / "output"
    command = [
        sys.executable, "-B", "-X", "utf8", str(skill / "scripts" / "run_case.py"),
        "--input", str(examples / "input"), "--out", str(output),
        "--work", str(evidence / "work"),
        "--task", "renumber+dedup+convert:gbt7714+verify+consistency",
        "--claim-matches", str(examples / "model" / "claim_matches.json"),
    ]
    with (evidence / "run.log").open("wb") as log:
        run = subprocess.run(command, stdout=log, stderr=subprocess.STDOUT, check=False)

    status, report = 1, f"FAIL  Main entry point exited {run.returncode}."
    if run.returncode == 0:
        try:
            status, report = check_outputs(output)
        except (OSError, ValueError, KeyError, TypeError) as error:
            report = f"FAIL  Cannot read expected example outputs: {error}"
    (evidence / "check.log").write_text(report + "\n", encoding="utf-8")
    metadata = {
        "check_command": [
            sys.executable,
            *getattr(sys, "orig_argv", [sys.executable, "-B", *sys.argv])[1:],
        ],
        "cwd": str(Path.cwd()),
        "run_command": command,
        "run_exit_code": run.returncode,
        "check_exit_code": status,
    }
    (evidence / "commands.json").write_text(
        json.dumps(metadata, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    print(report)
    return status


if __name__ == "__main__":
    sys.exit(main())
