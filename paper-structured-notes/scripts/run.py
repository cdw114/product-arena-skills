#!/usr/bin/env python3
"""run.py — cross-platform entry point (use this when bash is unavailable).

    python scripts/run.py prepare  [--case /input/case.json] [--work /app/work] [--checkpoint /app/output]
    python scripts/run.py extract  paper.pdf WORK_DIR [--force-ocr] [--ocr-lang eng]
    python scripts/run.py render   paper.pdf OUT_DIR --pages 3,4
    python scripts/run.py inspect  WORK_DIR [--overview] [--section SID] [--page N] [--block BID] [--tables] [--figures] [--search Q]
    python scripts/run.py locate   WORK_DIR "QUOTE" [--page N] [--top K]
    python scripts/run.py validate WORK_DIR OUT_DIR [case.json] [task.md]
                                   (or --work WORK --out OUT [--case-json ...] [--task-md ...])
    python scripts/run.py check    OUT_DIR [--case case.json]
    python scripts/run.py selftest [DIR]

Equivalent to run.sh; both call the same underlying scripts.
"""
from __future__ import annotations

import os
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))


def usage() -> int:
    print(__doc__.strip())
    return 2


def _call(cmd: list[str]) -> int:
    env = dict(os.environ, PYTHONIOENCODING="utf-8")
    return subprocess.call(cmd, env=env)


def _build_validate_args(rest: list[str]) -> list[str] | None:
    """Accept both positional `WORK OUT [case.json] [task.md]` and flag-based invocations."""
    if any(x.startswith("-") for x in rest):
        # Pass through directly if caller already used build_notes.py flags (--skeleton/--draft)
        if "--skeleton" in rest or "--draft" in rest:
            return [sys.executable, "-B", os.path.join(HERE, "build_notes.py"), *rest]
        pos: list[str] = []
        flags: dict[str, str] = {}
        i = 0
        while i < len(rest):
            tok = rest[i]
            if tok in ("--work", "--out", "--case", "--case-json", "--task", "--task-md") and i + 1 < len(rest):
                flags[tok] = rest[i + 1]
                i += 2
            elif tok.startswith("-"):
                i += 1
            else:
                pos.append(tok)
                i += 1
        work = flags.get("--work") or (pos[0] if len(pos) > 0 else None)
        out = flags.get("--out") or (pos[1] if len(pos) > 1 else None)
        if not work or not out:
            return None
        case = flags.get("--case-json") or flags.get("--case") or (pos[2] if len(pos) > 2 else None)
        task = flags.get("--task-md") or flags.get("--task") or (pos[3] if len(pos) > 3 else None)
    else:
        if len(rest) < 2:
            return None
        work, out = rest[0], rest[1]
        case = rest[2] if len(rest) > 2 and rest[2] else None
        task = rest[3] if len(rest) > 3 and rest[3] else None

    args = [
        sys.executable, "-B", os.path.join(HERE, "build_notes.py"),
        "--skeleton", os.path.join(work, "skeleton.json"),
        "--draft", os.path.join(work, "notes_draft.json"),
        "--out", out,
    ]
    if case:
        args += ["--case-json", case]
    if task:
        args += ["--task-md", task]
    if "--repair-heading-anchors" in rest:
        args.append("--repair-heading-anchors")
    return args


def main(argv: list[str]) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        try:
            sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass
    if not argv:
        return usage()
    cmd, rest = argv[0], argv[1:]
    if cmd == "prepare":
        return _call([sys.executable, "-B", os.path.join(HERE, "prepare.py"), *rest])
    if cmd == "render":
        return _call([sys.executable, "-B", os.path.join(HERE, "render_evidence.py"), *rest])
    if cmd == "extract":
        if len(rest) < 2:
            return usage()
        return _call([sys.executable, "-B", os.path.join(HERE, "pdf_extract.py"), rest[0], rest[1], *rest[2:]])
    if cmd in ("inspect", "locate"):
        if not rest:
            return usage()
        return _call([sys.executable, "-B", os.path.join(HERE, "inspect_skeleton.py"), cmd, *rest])
    if cmd == "validate":
        args = _build_validate_args(rest)
        if not args:
            return usage()
        return _call(args)
    if cmd == "check":
        if not rest:
            return _call([sys.executable, "-B", os.path.join(HERE, "audit.py"), "."])
        return _call([sys.executable, "-B", os.path.join(HERE, "audit.py"), *rest])
    if cmd == "selftest":
        out = rest[0] if rest else "_selftest"
        return _call([sys.executable, "-B", os.path.join(HERE, "selftest.py"), out])
    return usage()


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
