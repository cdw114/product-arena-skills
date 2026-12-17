"""Unified CLI entrypoint for the scientific-data-cleaning Skill.

Subcommands:
  auto-clean     One-command zero-handwritten-rule end-to-end orchestrator:
                 discover -> smart compile-rules -> clean -> before/after summary ->
                 report -> diagnostics plots -> reproduce_cleaning.py -> verify -> package.
  discover       Stage 0: Inspect /input, detect encoding/storage/SQLite typeof() faults, lock contract.
  compile-rules  Stage 1: Compile or validate declarative cleaning_rules.json.
  clean          Stage 2: Execute deterministic cleaning pipeline from rules.
  report         Stage 2.5: Generate zero-drift quality_report.json & quality_report.md.
  verify         Stage 3: Independently verify reconciliation & scientific invariants.
  package        Stage 4: Build & verify /app/output/result.json against output_contract.
  run            One-command reproducible execution from explicit rules: clean -> report -> verify -> package.
  check-package  Audit Skill submission directory against Harbor constraints.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

# Ensure sibling scripts are importable regardless of working directory.
_SCRIPTS_DIR = Path(__file__).resolve().parent
if str(_SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS_DIR))

import auto_clean  # noqa: E402
import case_discovery  # noqa: E402
import clean_engine  # noqa: E402
import quality_report  # noqa: E402
import result_packager  # noqa: E402
import rule_compiler  # noqa: E402
import verify_reconciliation  # noqa: E402
from encoding_io import read_yaml_or_json  # noqa: E402

_DISALLOWED_BINARY_EXTS = {
    ".pdf",
    ".docx",
    ".pptx",
    ".xlsx",
    ".xls",
    ".png",
    ".jpg",
    ".jpeg",
    ".gif",
    ".tiff",
    ".tif",
    ".bmp",
    ".webp",
    ".zip",
    ".tar",
    ".gz",
    ".7z",
    ".pyc",
    ".pyo",
    ".so",
    ".dll",
    ".exe",
    ".bin",
    ".sqlite",
    ".db",
}

_SECRET_PATTERNS = [
    (re.compile(r"\basp_[A-Za-z0-9_-]{20,}\b"), "playground_api_token"),
    (re.compile(r"\bsk-[A-Za-z0-9]{20,}\b"), "openai_or_deepseek_key"),
    (re.compile(r"\bghp_[A-Za-z0-9]{20,}\b"), "github_pat"),
    (re.compile(r"\bgithub_pat_[A-Za-z0-9_]{20,}\b"), "github_fine_grained_pat"),
    (re.compile(r"AKIA[0-9A-Z]{16}"), "aws_access_key"),
    (re.compile(r"-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----"), "private_key"),
]


def _cmd_run(argv: List[str]) -> int:
    parser = argparse.ArgumentParser(description="Run full reproducible pipeline: clean -> report -> verify -> package.")
    parser.add_argument("--rules", required=True, help="Path to validated cleaning_rules.json.")
    parser.add_argument("--out-dir", "--out", dest="out_dir", required=True, help="Output directory (e.g. /app/output).")
    parser.add_argument("--work-dir", "--work", dest="work_dir", default=None, help="Optional work directory (e.g. /app/work).")
    parser.add_argument("--case-json", default=None, help="Optional /input/case.json for output_contract.")
    parser.add_argument("--extra-fields", default=None, help="Optional JSON file with extra contract fields.")
    parser.add_argument("--partial-reason", action="append", default=None, help="Optional honest limitation string.")
    args = parser.parse_args(argv)

    out_dir = Path(args.out_dir)
    rules = read_yaml_or_json(Path(args.rules))
    clean_manifest = clean_engine.execute_cleaning(
        rules,
        out_dir=out_dir,
        work_dir=Path(args.work_dir) if args.work_dir else None,
    )
    qrep = quality_report.build_quality_report(out_dir)
    extra = read_yaml_or_json(Path(args.extra_fields)) if args.extra_fields else None
    pkg = result_packager.package_result(
        out_dir,
        case_json_path=Path(args.case_json) if args.case_json else None,
        extra_fields=extra if isinstance(extra, dict) else None,
        partial_reasons=args.partial_reason,
        work_dir=Path(args.work_dir) if args.work_dir else None,
    )
    summary = {
        "status": pkg["status"],
        "case_id": pkg["case_id"],
        "row_reconciliation": qrep["row_reconciliation"],
        "manual_review_items": qrep["manual_review_summary"]["total_items"],
        "reconciliation_all_pass": pkg["final_verification"]["all_pass"],
        "output_contract_satisfied": pkg["output_contract_check"]["contract_satisfied"],
        "result_path": pkg["result_path"],
        "cleaned_table": clean_manifest["cleaned_filename"],
    }
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0 if (pkg["final_verification"]["all_pass"] and pkg["output_contract_check"]["contract_satisfied"]) else 2


def _cmd_check_package(argv: List[str]) -> int:
    parser = argparse.ArgumentParser(description="Validate Skill package directory against Harbor submission constraints.")
    parser.add_argument("--pkg-dir", required=True, help="Path to Skill submission root directory.")
    args = parser.parse_args(argv)

    root = Path(args.pkg_dir)
    errors: List[str] = []
    warnings: List[str] = []
    files: List[Dict[str, Any]] = []
    total_bytes = 0

    if not root.exists() or not root.is_dir():
        print(json.dumps({"ok": False, "errors": [f"Directory not found: {root}"]}, indent=2))
        return 2

    for dirpath, dirnames, filenames in os.walk(root):
        # Ignore __pycache__ if any, but warn if present!
        if "__pycache__" in dirnames:
            errors.append(f"Found forbidden __pycache__ directory in submission package: {Path(dirpath) / '__pycache__'}")
        for fn in sorted(filenames):
            p = Path(dirpath) / fn
            rel = p.relative_to(root).as_posix()
            if p.is_symlink():
                errors.append(f"Symlink forbidden: {rel}")
                continue
            ext = p.suffix.lower()
            if ext in _DISALLOWED_BINARY_EXTS:
                errors.append(f"Disallowed binary/non-text file extension: {rel}")
                continue
            raw = p.read_bytes()
            sz = len(raw)
            total_bytes += sz
            if sz > 500 * 1024:
                errors.append(f"File exceeds 500 KB limit ({sz} bytes): {rel}")
            if b"\x00" in raw:
                errors.append(f"NUL byte detected (binary file?): {rel}")
                continue
            try:
                txt = raw.decode("utf-8")
            except UnicodeDecodeError as exc:
                errors.append(f"Not valid UTF-8 ({exc}): {rel}")
                continue
            for pat, label in _SECRET_PATTERNS:
                if pat.search(txt):
                    errors.append(f"Potential secret ({label}) found in {rel}")
            files.append({"path": rel, "size_bytes": sz})

    if len(files) > 50:
        errors.append(f"File count {len(files)} exceeds Harbor limit of 50 files.")
    if total_bytes > 2 * 1024 * 1024:
        errors.append(f"Total size {total_bytes} bytes exceeds Harbor limit of 2 MB.")

    # Validate SKILL.md frontmatter.
    skill_md = root / "SKILL.md"
    if not skill_md.exists():
        errors.append("Missing required SKILL.md at package root.")
    else:
        stxt = skill_md.read_text(encoding="utf-8")
        m_fm = re.match(r"^---\r?\n(.*?)\r?\n---", stxt, flags=re.DOTALL)
        if not m_fm:
            errors.append("SKILL.md missing YAML frontmatter (--- ... ---).")
        else:
            fm = m_fm.group(1)
            if not re.search(r"^name:\s*\S+", fm, flags=re.MULTILINE):
                errors.append("SKILL.md frontmatter missing `name:`.")
            if not re.search(r"^description:\s*\S+", fm, flags=re.MULTILINE):
                errors.append("SKILL.md frontmatter missing `description:`.")

    # Validate SUBMISSION.md required sections.
    sub_md = root / "SUBMISSION.md"
    if not sub_md.exists():
        errors.append("Missing required SUBMISSION.md at package root.")
    else:
        sub_txt = sub_md.read_text(encoding="utf-8")
        for req_sec in ("好任务", "好作品", "好效果"):
            if req_sec not in sub_txt:
                errors.append(f"SUBMISSION.md missing required section heading: '{req_sec}'")

    report = {
        "ok": len(errors) == 0,
        "pkg_dir": str(root),
        "file_count": len(files),
        "total_bytes": total_bytes,
        "total_kb": round(total_bytes / 1024.0, 2),
        "errors": errors,
        "warnings": warnings,
        "files": files,
    }
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report["ok"] else 2


def main(argv: Optional[List[str]] = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if not argv or argv[0] in ("-h", "--help"):
        print(__doc__)
        return 0

    sub = argv[0]
    rest = argv[1:]
    dispatch = {
        "auto-clean": auto_clean.main,
        "discover": case_discovery.main,
        "compile-rules": rule_compiler.main,
        "clean": clean_engine.main,
        "report": quality_report.main,
        "verify": verify_reconciliation.main,
        "package": result_packager.main,
        "run": _cmd_run,
        "check-package": _cmd_check_package,
    }
    if sub not in dispatch:
        print(f"Unknown subcommand: {sub}\nAvailable: {', '.join(dispatch.keys())}", file=sys.stderr)
        return 2
    return dispatch[sub](rest)


if __name__ == "__main__":
    raise SystemExit(main())
