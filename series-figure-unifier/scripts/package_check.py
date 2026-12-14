#!/usr/bin/env python3
"""
package_check.py — Strict preflight validator for the Harbor Skill submission directory.

Checks:
1. SKILL.md exists at root with valid YAML frontmatter (name, description).
2. SUBMISSION.md exists at root with all 3 mandatory section titles (好任务, 好作品, 好效果).
3. File types strictly match Harbor's UTF-8 text allowlist (zero .png/.pdf/.docx/.pptx/.pyc/binary files!).
4. <= 50 files, <= 500 KB per file, <= 2 MB total, zero symlinks.
5. Zero embedded secrets/API keys/tokens/credentials.
6. Every .py script parses cleanly with ast.parse (without writing __pycache__).
"""
from __future__ import annotations

import argparse
import ast
import json
import re
import sys
from pathlib import Path
from typing import Dict, List, Tuple

ALLOWED_EXTS = {
    ".md", ".txt", ".json", ".yaml", ".yml", ".toml", ".csv", ".tex",
    ".py", ".sh", ".js", ".html", ".css", ".svg",
}
ALLOWED_NOEXT_NAMES = {"LICENSE"}
MAX_FILES = 50
MAX_FILE_BYTES = 500 * 1024
MAX_TOTAL_BYTES = 2 * 1024 * 1024

SECRET_PATTERNS: List[Tuple[str, re.Pattern]] = [
    ("OpenAI/Anthropic key", re.compile(r"\bsk-[A-Za-z0-9_-]{20,}\b")),
    ("Playground/Bohrium token", re.compile(r"\b(?:asp|hht)_[A-Za-z0-9_-]{16,}\b")),
    ("GitHub token", re.compile(r"\b(?:ghp|gho|github_pat)_[A-Za-z0-9_]{20,}\b")),
    ("Google API key", re.compile(r"\bAIza[0-9A-Za-z_-]{30,}\b")),
    ("Private key header", re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----")),
]


def check_frontmatter(skill_md: Path) -> List[str]:
    errs: List[str] = []
    text = skill_md.read_text(encoding="utf-8")
    m = re.match(r"^---\r?\n(.*?)\r?\n---\r?\n", text, re.S)
    if not m:
        return ["SKILL.md: missing YAML frontmatter (--- ... ---)"]
    fm = m.group(1)
    if not re.search(r"(?m)^name:\s*\S+", fm):
        errs.append("SKILL.md: frontmatter missing non-empty 'name'")
    if not re.search(r"(?m)^description:\s*\S+", fm):
        errs.append("SKILL.md: frontmatter missing non-empty 'description'")
    return errs


def check_submission_md(sub_md: Path) -> List[str]:
    errs: List[str] = []
    text = sub_md.read_text(encoding="utf-8")
    for heading in ("好任务", "好作品", "好效果"):
        if not re.search(rf"(?m)^#+\s*.*{re.escape(heading)}", text):
            errs.append(f"SUBMISSION.md: missing required section heading containing '{heading}'")
    return errs


def validate_package(pkg_dir: Path) -> Dict[str, object]:
    errors: List[str] = []
    warnings: List[str] = []
    files: List[Path] = []
    total_bytes = 0

    if not pkg_dir.exists() or not pkg_dir.is_dir():
        return {"valid": False, "errors": [f"Directory not found: {pkg_dir}"]}

    for p in sorted(pkg_dir.rglob("*")):
        rel = p.relative_to(pkg_dir).as_posix()
        if p.is_symlink():
            errors.append(f"symlink forbidden: {rel}")
            continue
        if p.is_dir():
            if p.name == "__pycache__":
                errors.append(f"__pycache__ directory forbidden in submission: {rel}")
            continue
        files.append(p)
        sz = p.stat().st_size
        total_bytes += sz
        if sz > MAX_FILE_BYTES:
            errors.append(f"file exceeds 500 KB ({sz} bytes): {rel}")

        ext = p.suffix.lower()
        if ext == "":
            if p.name not in ALLOWED_NOEXT_NAMES:
                errors.append(f"disallowed extensionless file: {rel}")
        elif ext not in ALLOWED_EXTS:
            errors.append(f"disallowed file extension '{ext}' (causes 0 score!): {rel}")

        # Verify strict UTF-8 text & no NUL bytes
        raw = p.read_bytes()
        if b"\x00" in raw:
            errors.append(f"binary NUL bytes detected: {rel}")
            continue
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError as exc:
            errors.append(f"non-UTF-8 file {rel}: {exc}")
            continue

        # Secret scan
        for label, pat in SECRET_PATTERNS:
            if pat.search(text):
                errors.append(f"potential credential/secret ({label}) detected in {rel}")

        # Python syntax check in memory
        if ext == ".py":
            try:
                ast.parse(text, filename=rel)
            except SyntaxError as exc:
                errors.append(f"Python syntax error in {rel}:{exc.lineno}: {exc.msg}")
        elif ext == ".json":
            try:
                json.loads(text)
            except Exception as exc:
                errors.append(f"Invalid JSON in {rel}: {exc}")

    if len(files) > MAX_FILES:
        errors.append(f"file count {len(files)} exceeds limit {MAX_FILES}")
    if total_bytes > MAX_TOTAL_BYTES:
        errors.append(f"total size {total_bytes} bytes exceeds limit {MAX_TOTAL_BYTES}")

    skill_md = pkg_dir / "SKILL.md"
    if not skill_md.exists():
        errors.append("missing mandatory root SKILL.md")
    else:
        errors.extend(check_frontmatter(skill_md))

    sub_md = pkg_dir / "SUBMISSION.md"
    if not sub_md.exists():
        errors.append("missing mandatory root SUBMISSION.md")
    else:
        errors.extend(check_submission_md(sub_md))

    return {
        "valid": len(errors) == 0,
        "package_dir": str(pkg_dir.resolve()),
        "file_count": len(files),
        "total_bytes": total_bytes,
        "files": [f.relative_to(pkg_dir).as_posix() for f in files],
        "errors": errors,
        "warnings": warnings,
    }


def main(argv: List[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Validate Skill submission package against Harbor rules.")
    ap.add_argument("package_dir", nargs="?", default=".", help="Skill submission root directory")
    args = ap.parse_args(argv)

    rep = validate_package(Path(args.package_dir))
    print(json.dumps(rep, ensure_ascii=False, indent=2))
    return 0 if rep["valid"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
