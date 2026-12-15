#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
package_audit.py — Preflight validator for Harbor / Playground Skill submission
packages.

Checks:
  1. Required root files: SKILL.md (valid YAML frontmatter name + description), SUBMISSION.md
  2. File count <= 50, each file <= 500 KB, total size <= 2 MB
  3. Zero symlinks, zero binary files (strict UTF-8 decoding + null-byte check)
  4. Zero leaked credentials / API keys / tokens
  5. All Python scripts compile cleanly via py_compile

Python 3.9+ stdlib only. No network calls.
"""
from __future__ import annotations

import argparse
import os
import re
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from common_io import scan_for_secrets, write_json

MAX_FILES = 50
MAX_FILE_BYTES = 500 * 1024
MAX_TOTAL_BYTES = 2 * 1024 * 1024
BINARY_EXTS = {
    ".pdf", ".docx", ".pptx", ".xlsx", ".xls", ".png", ".jpg", ".jpeg", ".gif",
    ".bmp", ".webp", ".ico", ".zip", ".tar", ".gz", ".7z", ".db", ".sqlite",
    ".sqlite3", ".parquet", ".pyc", ".pyo", ".so", ".dll", ".exe", ".bin",
}


def check_frontmatter(skill_md: Path) -> List[str]:
    errs: List[str] = []
    text = skill_md.read_text(encoding="utf-8")
    m = re.match(r"^---\r?\n(.*?)\r?\n---\r?\n", text, flags=re.DOTALL)
    if not m:
        return ["SKILL.md missing valid YAML frontmatter delimited by ---."]
    fm = m.group(1)
    if not re.search(r"^name:\s*[a-z0-9][a-z0-9\-_]{1,63}\s*$", fm, flags=re.MULTILINE):
        errs.append("SKILL.md YAML frontmatter missing valid kebab/snake-case 'name:' field.")
    if not re.search(r"^description:\s*\S+", fm, flags=re.MULTILINE):
        errs.append("SKILL.md YAML frontmatter missing non-empty 'description:' field.")
    return errs


def audit_package(root: Path) -> Dict[str, Any]:
    errors: List[str] = []
    warnings: List[str] = []
    file_entries: List[Dict[str, Any]] = []
    total_bytes = 0

    if not root.exists() or not root.is_dir():
        return {"passed": False, "errors": [f"Submission directory not found: {root}"]}

    for dirpath, dirnames, filenames in os.walk(root):
        dirnames.sort()
        filenames.sort()
        # Reject __pycache__ or .git inside submission package
        for bad_dir in ("__pycache__", ".git", ".venv"):
            if bad_dir in dirnames:
                errors.append(f"Forbidden directory inside submission package: {Path(dirpath) / bad_dir}")
        for fname in filenames:
            fp = Path(dirpath) / fname
            rel = str(fp.relative_to(root)).replace("\\", "/")
            if fp.is_symlink():
                errors.append(f"Symlink forbidden in submission package: {rel}")
                continue
            size = fp.stat().st_size
            total_bytes += size
            file_entries.append({"path": rel, "bytes": size})

            if size > MAX_FILE_BYTES:
                errors.append(f"File exceeds 500 KB limit ({size} bytes): {rel}")
            if fp.suffix.lower() in BINARY_EXTS:
                errors.append(f"Binary extension forbidden in submission package: {rel}")
                continue
            raw = fp.read_bytes()
            if b"\x00" in raw:
                errors.append(f"Null bytes (binary content) detected in file: {rel}")
                continue
            try:
                text = raw.decode("utf-8")
            except UnicodeDecodeError as exc:
                errors.append(f"Non-UTF-8 file detected: {rel} ({exc})")
                continue

            sec_hits = scan_for_secrets(text)
            if sec_hits:
                errors.append(f"Potential secret/token pattern detected in {rel}: {sec_hits}")

            if fp.suffix.lower() == ".py":
                try:
                    compile(text, str(fp), "exec")
                except SyntaxError as exc:
                    errors.append(f"Python syntax error in {rel}: {exc}")

    if len(file_entries) > MAX_FILES:
        errors.append(f"File count {len(file_entries)} exceeds limit of {MAX_FILES}.")
    if total_bytes > MAX_TOTAL_BYTES:
        errors.append(f"Total package size {total_bytes} bytes exceeds 2 MB limit.")

    skill_md = root / "SKILL.md"
    sub_md = root / "SUBMISSION.md"
    if not skill_md.exists():
        errors.append("Missing required root file: SKILL.md")
    else:
        errors.extend(check_frontmatter(skill_md))

    if not sub_md.exists():
        errors.append("Missing required root file: SUBMISSION.md")
    else:
        sub_text = sub_md.read_text(encoding="utf-8")
        for kw in ("好任务", "好作品", "好效果"):
            if kw not in sub_text:
                warnings.append(f"SUBMISSION.md should include section '{kw}'.")

    return {
        "package_root": str(root),
        "passed": (len(errors) == 0),
        "file_count": len(file_entries),
        "total_bytes": total_bytes,
        "total_kb": round(total_bytes / 1024.0, 2),
        "errors": errors,
        "warnings": warnings,
        "files": file_entries,
    }


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Validate Skill submission package against Harbor & Playground constraints.")
    parser.add_argument("submission_dir", help="Path to Skill submission root directory")
    parser.add_argument("--out-json", default=None, help="Optional JSON report output path")
    args = parser.parse_args(argv)

    report = audit_package(Path(args.submission_dir))
    if args.out_json:
        write_json(args.out_json, report)

    print(
        f"[package_audit] passed={report['passed']} files={report['file_count']}/{MAX_FILES} "
        f"size={report['total_kb']}KB/{MAX_TOTAL_BYTES // 1024}KB "
        f"errors={len(report['errors'])} warnings={len(report['warnings'])}"
    )
    for err in report["errors"]:
        print(f"  ERROR: {err}", file=sys.stderr)
    for warn in report["warnings"]:
        print(f"  WARN: {warn}")
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
