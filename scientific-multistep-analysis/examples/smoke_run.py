#!/usr/bin/env python3
"""One-command runnable demo: cold 5-stage run, HHHHR checkpoint reuse, and external /tmp replay verification."""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DEMO_DIR = ROOT / "examples" / "minimal_demo"
ENGINE = ROOT / "scripts" / "run_analysis.py"


def main() -> int:
    with tempfile.TemporaryDirectory(prefix="msda_demo_") as td:
        tmp = Path(td)
        w1, o1 = tmp / "run1_work", tmp / "run1_out"
        p1 = subprocess.run(
            [sys.executable, "-B", str(ENGINE), "run", "--case", str(DEMO_DIR / "sample_case.json"), "--work", str(w1), "--out", str(o1)],
            capture_output=True, text=True,
        )
        if p1.returncode != 0:
            print(p1.stdout + p1.stderr, file=sys.stderr)
            return 1
        r1 = json.loads(p1.stdout)

        patch = tmp / "note_patch.json"
        patch.write_text(json.dumps({"report": {"note": "Demo HHHHR checkpoint reuse check."}}), encoding="utf-8")
        w2, o2 = tmp / "run2_work", tmp / "run2_out"
        p2 = subprocess.run(
            [sys.executable, "-B", str(ENGINE), "run", "--case", str(DEMO_DIR / "sample_case.json"), "--work", str(w2), "--out", str(o2), "--patch", str(patch), "--reuse", str(w1)],
            capture_output=True, text=True,
        )
        if p2.returncode != 0:
            print(p2.stdout + p2.stderr, file=sys.stderr)
            return 1
        r2 = json.loads(p2.stdout)

        p3 = subprocess.run(
            [sys.executable, "-B", str(o1 / "reproduce_analysis.py"), "--execute"],
            cwd=td, capture_output=True, text=True,
        )
        if p3.returncode != 0:
            print(p3.stdout + p3.stderr, file=sys.stderr)
            return 1
        r3 = json.loads(p3.stdout)

        print(json.dumps({
            "ok": True,
            "scope": "Synthetic minimal demo (non-benchmark)",
            "cold_run": r1,
            "warm_hhhhr_reuse": r2,
            "external_replay": {"passed": r3["passed"], "mismatches": r3["mismatches"], "checks": f"{r3['checks_passed']}/{r3['checks_total']}"},
        }, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
