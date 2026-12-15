#!/usr/bin/env python3
"""Validate Skill submission package hygiene against Harbor and Playground rules.

Checks:
  1. Required root files: SKILL.md (with valid YAML name/description frontmatter), SUBMISSION.md
  2. File count <= 50, each file <= 500 KB, total size <= 2 MB
  3. Zero symlinks, zero binary/forbidden extensions (.pdf, .png, .docx, .pptx, .pyc, .db, .sqlite, etc.)
  4. Strict UTF-8 text decoding and zero null bytes across every file
  5. Zero leaked credentials / API keys / tokens
  6. All .py scripts parse cleanly via ast.parse() and all .json files parse cleanly
"""

from __future__ import annotations

import argparse
import ast
import json
import re
import sys
from pathlib import Path
from typing import Any, Dict, List

FORBIDDEN_EXTS = {
    ".pdf", ".png", ".jpg", ".jpeg", ".gif", ".bmp", ".tiff", ".webp", ".ico",
    ".docx", ".doc", ".pptx", ".ppt", ".xlsx", ".xls",
    ".zip", ".tar", ".gz", ".7z", ".rar",
    ".pyc", ".pyo", ".so", ".dll", ".exe", ".whl",
    ".db", ".sqlite", ".sqlite3", ".parquet", ".feather", ".pkl", ".joblib",
}

SECRET_PATTERNS = [
    re.compile(r"\b(?:sk|pk|asp|hht|ghp|gho|github_pat|AKIA)[_-][A-Za-z0-9_-]{12,}\b"),
    re.compile(r"PLAYGROUND_TOKEN\s*=\s*['\"]?[A-Za-z0-9_-]{16,}"),
    re.compile(r"BEGIN\s+(?:RSA|OPENSSH|EC)\s+PRIVATE\s+KEY"),
]


def check_package(pkg_dir: Path) -> Dict[str, Any]:
    errors: List[str] = []
    warnings: List[str] = []

    if not pkg_dir.exists() or not pkg_dir.is_dir():
        return {"status": "fail", "errors": [f"Package directory not found: {pkg_dir}"]}

    all_entries = sorted(pkg_dir.rglob("*"))
    files: List[Path] = []
    for entry in all_entries:
        if entry.is_symlink():
            errors.append(f"Symlink forbidden: {entry}")
        elif entry.is_file():
            if "__pycache__" in entry.parts:
                errors.append(f"Cache file forbidden: {entry}")
            files.append(entry)

    total_bytes = 0
    if len(files) > 50:
        errors.append(f"Too many files: {len(files)} > 50 limit.")

    for f in files:
        rel = str(f.relative_to(pkg_dir)).replace("\\", "/")
        sz = f.stat().st_size
        total_bytes += sz
        if sz > 500 * 1024:
            errors.append(f"File exceeds 500 KB limit: {rel} ({sz} bytes)")
        if f.suffix.lower() in FORBIDDEN_EXTS:
            errors.append(f"Forbidden binary/archive extension: {rel}")

        raw = f.read_bytes()
        if b"\x00" in raw:
            errors.append(f"Null byte (binary content) detected: {rel}")
            continue
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError as exc:
            errors.append(f"Invalid UTF-8 encoding in {rel}: {exc}")
            continue

        # Secret scan (skip self-regex line in package_check.py)
        if f.name != "package_check.py":
            for pat in SECRET_PATTERNS:
                m = pat.search(text)
                if m:
                    errors.append(f"Potential secret/token detected in {rel}: '{m.group(0)[:16]}...'")

        if f.suffix.lower() == ".py":
            try:
                ast.parse(text)
            except SyntaxError as exc:
                errors.append(f"Python syntax error in {rel}: {exc}")
        elif f.suffix.lower() == ".json":
            try:
                json.loads(text)
            except json.JSONDecodeError as exc:
                errors.append(f"Invalid JSON in {rel}: {exc}")

    if total_bytes > 2 * 1024 * 1024:
        errors.append(f"Total package size exceeds 2 MB limit: {total_bytes} bytes")

    # Check SKILL.md frontmatter
    skill_md = pkg_dir / "SKILL.md"
    skill_name = None
    if not skill_md.exists():
        errors.append("Missing required root file: SKILL.md")
    else:
        txt = skill_md.read_text(encoding="utf-8")
        m = re.match(r"^---\r?\n(.*?)\r?\n---", txt, re.DOTALL)
        if not m:
            errors.append("SKILL.md missing YAML frontmatter delimited by ---.")
        else:
            fm = m.group(1)
            nm = re.search(r"^name:\s*(.+)$", fm, re.MULTILINE)
            dm = re.search(r"^description:\s*(.+)$", fm, re.MULTILINE)
            if not nm or not nm.group(1).strip():
                errors.append("SKILL.md frontmatter missing 'name'.")
            else:
                skill_name = nm.group(1).strip().strip("\"'")
                if skill_name != pkg_dir.name:
                    warnings.append(f"SKILL.md name '{skill_name}' differs from directory name '{pkg_dir.name}'.")
            if not dm or not dm.group(1).strip():
                errors.append("SKILL.md frontmatter missing 'description'.")

    # Check SUBMISSION.md
    sub_md = pkg_dir / "SUBMISSION.md"
    if not sub_md.exists():
        errors.append("Missing required root file: SUBMISSION.md")
    else:
        stxt = sub_md.read_text(encoding="utf-8")
        for kw in ("好任务", "好作品", "好效果"):
            if kw not in stxt:
                warnings.append(f"SUBMISSION.md does not explicitly contain section heading '{kw}'.")

    return {
        "status": "fail" if errors else "pass",
        "package_dir": str(pkg_dir),
        "skill_name": skill_name,
        "file_count": len(files),
        "total_bytes": total_bytes,
        "total_kb": round(total_bytes / 1024.0, 2),
        "errors": errors,
        "warnings": warnings,
        "files": [str(f.relative_to(pkg_dir)).replace("\\", "/") for f in files],
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Check Skill submission package compliance.")
    parser.add_argument("package_dir", help="Path to Skill package directory")
    args = parser.parse_args()
    res = check_package(Path(args.package_dir))
    print(json.dumps(res, ensure_ascii=False, indent=2))
    sys.exit(0 if res["status"] == "pass" else 1)


if __name__ == "__main__":
    main()
