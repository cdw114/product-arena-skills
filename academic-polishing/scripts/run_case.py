#!/usr/bin/env python3
"""run_case.py — I/O skeleton for one academic-polishing case.

It does the deterministic parts so the editor (the model) spends its budget on
the actual rewriting:

  init     Read the case, write the work tree, extract a baseline of protected
           spans from the source text, and print a compact "edit brief" that
           lists every hedge / number / citation the revision must keep.
  verify   Audit the edit, check the ledger and declared deliverables, and write
           result.json with the current artifacts and any unresolved checks.

The polishing itself is NOT done here. `init` prepares; the model edits; `verify`
checks. Nothing is invented: if a field is unknown it is reported as unknown.

Usage:
  python run_case.py init   --case /input/case.json [--task-md /input/task.md] [--work /app/work]
  python run_case.py verify --case /input/case.json --work /app/work --out /app/output \
                            [--revised FILE] [--ledger FILE] [--status complete|partial]

Exit code (verify): 0 = consistent; 2 = review needed; 1 = error.
"""
from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import os
import re
import subprocess
import sys
from difflib import SequenceMatcher
from pathlib import Path

from delivery_checks import check_bilingual, check_length
from evidence_checks import check_claims, check_evidence, supported_numeric_changes
from task_contract import artifact_role, check_correction_table, task_artifacts

HERE = Path(__file__).resolve().parent
AUDIT = HERE / "polish_audit.py"

EDIT_TYPES = ["grammar", "syntax", "punctuation", "long_sentence_split", "word_choice", "terminology",
              "register", "hedge_adjust", "connective", "translationese", "redundancy", "citation_format",
              "structure", "format", "other"]
LEDGER_VERSION = "edit-ledger/v1"
LEGACY_DRAFT_MARKER = "<!-- EDIT BELOW THIS LINE; delete this comment when done -->"
DIFF_TOKEN_RE = re.compile(r"[\u3400-\u9fff]|[^\W\u3400-\u9fff]+|[^\w\s]")
_REASON_COUNTS = (
    ("source_excerpt", re.compile(r"(?:原句|原文(?:摘录)?|原段)\s*(?:有|共|为|含)?\s*(\d+)\s*(?:个\s*)?(?:英文词|单词|词)")),
    ("revised_excerpt", re.compile(r"(?:改句|改文(?:摘录)?|改写后)\s*(?:有|共|为|含)?\s*(\d+)\s*(?:个\s*)?(?:英文词|单词|词)")),
    ("source_excerpt", re.compile(r"\b(?:original|source)\s+(?:sentence|excerpt)\s+(?:has|contains|is)\s+(\d+)\s+words\b", re.I)),
    ("revised_excerpt", re.compile(r"\b(?:revised|edited)\s+(?:sentence|excerpt)\s+(?:has|contains|is)\s+(\d+)\s+words\b", re.I)),
)


# --------------------------------------------------------------------------
# helpers
# --------------------------------------------------------------------------

def _now() -> str:
    return dt.datetime.now(dt.timezone.utc).replace(microsecond=0).isoformat()


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _read_text_any(path: Path) -> str:
    """Read txt/md/tex/docx. docx is parsed with zipfile+xml (stdlib) if python-docx is absent."""
    suf = path.suffix.lower()
    if suf == ".docx":
        try:
            import docx  # type: ignore
            return "\n".join(p.text for p in docx.Document(str(path)).paragraphs)
        except ImportError:
            import zipfile
            from xml.etree import ElementTree as ET
            with zipfile.ZipFile(path) as z:
                xml = z.read("word/document.xml")
            ns = {"w": "http://schemas.openxmlformats.org/wordprocessingml/2006/main"}
            root = ET.fromstring(xml)
            paras = []
            for p in root.iter("{%s}p" % ns["w"]):
                paras.append("".join(t.text or "" for t in p.iter("{%s}t" % ns["w"])))
            return "\n".join(paras)
    return path.read_text(encoding="utf-8-sig")


def _source_format(path: Path) -> str:
    return {".tex": "tex", ".latex": "tex", ".md": "md", ".markdown": "md"}.get(path.suffix.lower(), "txt")


def _audit(args: list[str]) -> dict:
    cmd = [sys.executable, "-B", str(AUDIT), *args, "--json", "-"]
    r = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8")
    if not r.stdout:
        raise RuntimeError(f"polish_audit failed (rc={r.returncode}): {r.stderr[-1200:]}")
    return json.loads(r.stdout)


def _find_case_field(case: dict, *names: str, default=None):
    """Look up the first present key among `names`, case-insensitively, at top level or under 'input'."""
    containers = [case]
    for sub in ("input", "data", "payload", "case"):
        if isinstance(case.get(sub), dict):
            containers.append(case[sub])
    for c in containers:
        keys = {k.lower(): k for k in c.keys()}
        for n in names:
            if n.lower() in keys:
                return c[keys[n.lower()]]
    return default


def _resolve_material(value, base_dir: Path) -> Path | None:
    if value is None:
        return None
    if isinstance(value, dict):
        value = value.get("path") or value.get("file") or value.get("name")
    if not isinstance(value, str) or not value.strip() or "\x00" in value:
        return None
    p = Path(value)
    if p.is_absolute() and p.is_file():
        return p
    for cand in (base_dir / p, base_dir / "materials" / p, base_dir / "input" / p, base_dir.parent / p):
        if cand.is_file():
            return cand
    return None


def _source_reference(value):
    if not isinstance(value, list):
        return value
    drafts = [item for item in value if isinstance(item, dict)
              and str(item.get("role", "")).lower() in {"source", "draft", "manuscript"}]
    if not drafts:
        drafts = [item for item in value if isinstance(item, str)
                  and Path(item).suffix.lower() in {".txt", ".md", ".tex", ".latex", ".docx", ".pdf"}]
    return drafts[0] if len(drafts) == 1 else None


def _json_write(path: Path, value) -> None:
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def _init_failure(a, case_id, reason) -> int:
    if a.out:
        out = Path(a.out)
        out.mkdir(parents=True, exist_ok=True)
        result = out / "result.json"
        if not result.exists():
            _json_write(result, {"schema": "polish-result/v1", "case_id": case_id, "status": "partial",
                                 "generated_at": _now(), "input": {"case_path": str(Path(a.case).resolve())},
                                 "outputs": {}, "main_result": {}, "fact_and_source_mapping": {},
                                 "version_and_boundaries": {"limits": [reason], "human_confirmation_needed": [reason]}})
    print(json.dumps({"status": "error", "reason": reason, "case_id": case_id}, ensure_ascii=False))
    return 1


# --------------------------------------------------------------------------
# init
# --------------------------------------------------------------------------

def cmd_init(a: argparse.Namespace) -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    case = json.loads(Path(a.case).read_text(encoding="utf-8-sig"))
    work = Path(a.work)
    work.mkdir(parents=True, exist_ok=True)
    base_dir = Path(a.case).resolve().parent

    case_id = _find_case_field(case, "case_id", "id", default=Path(a.case).parent.name)
    task_md = a.task_md or _find_case_field(case, "task_md", "task", "instructions", "instruction")
    if not task_md and (base_dir / "task.md").is_file():
        task_md = "task.md"
    task_text = ""
    task_path = _resolve_material(task_md, base_dir) if isinstance(task_md, str) and len(task_md) < 500 and "\n" not in task_md else None
    if task_path:
        task_text = task_path.read_text(encoding="utf-8-sig", errors="replace")
    elif isinstance(task_md, str):
        task_text = task_md
    if not task_text and isinstance(case.get("task"), str):
        task_text = case["task"]

    # source material: file path(s) or inline text
    src_ref = a.source or _find_case_field(case, "source", "source_file", "manuscript", "draft", "input_file", "material", "materials")
    inline = _find_case_field(case, "text", "source_text", "content")
    source_path = _resolve_material(_source_reference(src_ref), base_dir)
    inline_available = isinstance(inline, str) and bool(inline.strip())
    if source_path is None and src_ref is None and not inline_available:
        candidates = [p for p in base_dir.iterdir() if p.is_file() and p.name != "task.md"
                      and p.suffix.lower() in (".md", ".txt", ".tex", ".docx")]
        if len(candidates) == 1:
            source_path = candidates[0]
    if source_path is None and (not inline_available or a.source):
        return _init_failure(a, case_id, "No unambiguous source material. Check the source path or supply inline text.")

    try:
        src_text = _read_text_any(source_path) if source_path else inline.replace("\r\n", "\n").replace("\r", "\n")
    except (OSError, ValueError):
        return _init_failure(a, case_id, "Source could not be read as editable text. Extract it or specify the correct source.")
    if not src_text.strip():
        return _init_failure(a, case_id, "Source material is empty.")

    format_hint = _find_case_field(case, "source_format")
    fmt = _source_format(source_path) if source_path else "md"
    if format_hint in ("txt", "md", "tex"):
        fmt = format_hint
    task_sha = hashlib.sha256(task_text.encode("utf-8")).hexdigest()
    pdf_extracted = a.pdf_extracted or _find_case_field(case, "pdf_extracted") is True
    case_sha = _sha(Path(a.case))
    state_path = work / "state.json"
    brief_path = work / "edit_brief.json"
    if state_path.is_file():
        previous = json.loads(state_path.read_text(encoding="utf-8"))
        saved_source = Path(previous["source_path"])
        if (previous.get("case_id") == case_id and previous.get("case_sha256", case_sha) == case_sha
                and previous.get("task_sha256", task_sha) == task_sha and previous.get("source_format") == fmt
                and previous.get("pdf_extracted", False) == pdf_extracted
                and saved_source.is_file() and previous.get("source_sha256") == _sha(saved_source)
                and _read_text_any(saved_source) == src_text and brief_path.is_file()):
            print(brief_path.read_text(encoding="utf-8"))
            return 0
        return _init_failure(a, case_id, "The existing work directory has a different or incomplete baseline. Use a fresh work directory.")
    src_copy = work / f"source.{fmt}"
    if not source_path or src_copy.resolve() != source_path.resolve():
        src_copy.write_text(src_text, encoding="utf-8")

    # baseline audit
    audit_args = ["extract", "--text", str(src_copy), "--source-format", fmt]
    if pdf_extracted:
        audit_args.append("--pdf-extracted")
    ex = _audit(audit_args)
    protected = ex["protected_occurrences"]
    _json_write(work / 'normalization_map.json', {
        'source_sha256': _sha(src_copy), 'original_source_path': str(source_path.resolve()) if source_path else None,
        'source_locations': case.get('source_locations'),
        'notation_spans': [item for check in ("numbers", "citations") for item in protected[check]
                           if item.get("normalization_rule")],
        'note': 'The baseline retains the original text. Canonical values are used only for comparison.'})
    contract = case.get('output_contract', {})
    field_specs = contract.get('fields', []) if isinstance(contract, dict) else contract or []
    if isinstance(field_specs, dict):
        field_names = list(field_specs)
    else:
        field_names = [item.get('name') if isinstance(item, dict) else item for item in field_specs]
    if isinstance(contract, dict):
        field_names += list(contract.get('properties', {})) + contract.get('required', [])
    generated = {'schema', 'case_id', 'status', 'generated_at', 'input', 'outputs', 'main_result',
                 'fact_and_source_mapping', 'version_and_boundaries', 'delivery_checks', 'output_contract_check'}
    _json_write(work / 'fields.json', {name: None for name in field_names if isinstance(name, str) and name not in generated})
    _json_write(work / 'delivery_checklist.json', {'fields': field_names,
        'artifacts': contract.get('artifacts', []) if isinstance(contract, dict) else [],
        'task_artifacts': task_artifacts(task_text),
        'fields_file': str((work / 'fields.json').resolve()),
        'note': 'Fill required fields with evidence and place auxiliary deliverables in the output directory before verify.'})

    # glossary skeleton (editor fills 'preferred' / 'variants')
    glossary = {
        "version": "glossary/v1", "lang": ex["lang"],
        "terms": [
            {"preferred": {lang: t["term"] if lang == ex["lang"] else "" for lang in ("zh", "en")},
             "variants": [], "count": t["count"], "status": "candidate"}
            for t in ex["candidate_terms"][:25]
        ],
    }
    glossary_ref = _find_case_field(case, "glossary", "glossary_path", "glossary_file")
    glossary_path = _resolve_material(glossary_ref, base_dir)
    glossary_warning = None
    if glossary_path and glossary_path.suffix.lower() == ".json":
        try:
            glossary_ref = json.loads(glossary_path.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError):
            glossary_warning = "Read the supplied glossary and enter its terms manually."
    terms = glossary_ref.get("terms") if isinstance(glossary_ref, dict) else None
    if isinstance(terms, list) and all(isinstance(entry, dict) for entry in terms):
        glossary["terms"] = [{"status": "provided", **entry} for entry in terms]
    (work / "glossary.json").write_text(json.dumps(glossary, ensure_ascii=False, indent=2), encoding="utf-8")

    # constraints from the task text (best effort; editor confirms)
    constraints = {
        "target_genre": _find_case_field(case, "genre", "target_genre", "document_type", default=None),
        "target_lang": _find_case_field(case, "target_lang", "lang", "output_lang", default=ex["lang"]),
        "length_limit": _find_case_field(case, "length_limit", "word_limit", "max_words", default=None),
        "explicit_do_not": _find_case_field(case, "do_not", "constraints", "forbidden", default=None),
        "style_guide": _find_case_field(case, "style_guide", "journal", "format", default=None),
        "notes": "Values read from case.json only; null means the case did not state it. Confirm from task.md.",
    }

    state = {
        "schema": "polish-case-state/v1", "case_id": case_id, "created_at": _now(),
        "case_path": str(Path(a.case).resolve()), "source_path": str(src_copy.resolve()),
        "case_sha256": case_sha, "task_sha256": task_sha,
        "task_path": str(task_path.resolve()) if task_path else None,
        "task_artifacts": task_artifacts(task_text), "pdf_extracted": pdf_extracted,
        "original_source_path": str(source_path.resolve()) if source_path else None,
        "source_format": fmt, "lang": ex["lang"], "source_sha256": _sha(src_copy),
        "constraints": constraints,
        "baseline": {"hedges": len(ex["hedges"]), "numbers": len(ex["numbers"]), "citations": sum(len(v) for v in ex["citations"].values()),
                     "author_year": len(ex["author_year"]), "bracket_numbers": len(ex["bracket_numbers"]),
                     "sentences": ex["counts"]["sentences"], "chars": ex["counts"]["chars"]},
    }
    (work / "baseline_extract.json").write_text(json.dumps(ex, ensure_ascii=False, indent=2), encoding="utf-8")
    (work / "revised.md").write_text(src_text, encoding="utf-8")
    (work / "ledger.json").write_text(json.dumps({"version": LEDGER_VERSION, "case_id": case_id, "edits": []}, ensure_ascii=False, indent=2), encoding="utf-8")

    # Edit brief: the one screen the editor needs before touching the text
    brief = {
        "status": "ready", "case_id": case_id, "lang": ex["lang"], "work_dir": str(work),
        "edit_target": str(work / "revised.md"), "ledger": str(work / "ledger.json"), "glossary": str(work / "glossary.json"),
        "glossary_source": str(glossary_path.resolve()) if glossary_path else None,
        "glossary_warning": glossary_warning,
        "task_excerpt": task_text[:1500] if task_text else "(task.md not found — read /input/task.md yourself)",
        "constraints": constraints,
        "output_contract": case.get("output_contract"),
        "task_artifacts": state["task_artifacts"],
        "protected_spans_baseline": state["baseline"],
        "hedges_to_preserve": ex["hedges"],
        "numbers_to_preserve": ex["numbers"],
        "citations_to_preserve": ex["citations"],
        "author_year_to_preserve": ex["author_year"],
        "bracket_refs_to_preserve": ex["bracket_numbers"],
        "protected_occurrences": ex["protected_occurrences"],
        "candidate_terms": [t["term"] for t in ex["candidate_terms"][:25]],
        "style_hints_in_source": ex["style_hints"][:40],
        "edit_types_allowed": EDIT_TYPES,
        "next": "1) read task_excerpt + full /input/task.md; 2) fill glossary.json preferred/variants; "
                "3) edit revised.md; 4) record each changed passage in ledger.json; "
                "5) run: python run_case.py verify --case CASE --work WORK --out OUT",
    }
    _json_write(brief_path, brief)
    _json_write(state_path, state)
    print(json.dumps(brief, ensure_ascii=False, indent=2))
    return 0


# --------------------------------------------------------------------------
# verify
# --------------------------------------------------------------------------

def _load_ledger(path: Path, case_id) -> tuple[dict, list[str]]:
    empty = {"version": LEDGER_VERSION, "case_id": case_id, "edits": []}
    try:
        led = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return empty, ["ledger.json is missing or has invalid JSON"]
    if not isinstance(led, dict) or not isinstance(led.get("edits"), list):
        return empty, ["ledger.json must be an object with an edits array"]
    if led.get("case_id", case_id) != case_id:
        return empty, ["ledger.json belongs to a different case"]
    invalid = [f"edits[{idx}] must be an object" for idx, row in enumerate(led["edits"]) if not isinstance(row, dict)]
    return {**led, "edits": [row for row in led["edits"] if isinstance(row, dict)]}, invalid


def _locate_excerpt(text: str, excerpt: str, start: int | None) -> tuple[int, int] | None:
    if start is None:
        start = text.find(excerpt)
        if start < 0 or text.find(excerpt, start + 1) >= 0:
            return None
    if type(start) is int and start >= 0 and text.startswith(excerpt, start):
        return start, start + len(excerpt)
    return None


def _overlaps(excerpt: tuple[int, int], span: tuple[int, int]) -> bool:
    if span[0] == span[1]:
        return excerpt[0] <= span[0] <= excerpt[1]
    return max(excerpt[0], span[0]) < min(excerpt[1], span[1])


def _source_checks(rows, source: str) -> tuple[dict, list[str]]:
    groups = {"resolved": [], "author": []}
    errors = []
    if not isinstance(rows, list):
        return groups, ["source_checks must be an array"]
    checked = {}
    for index, row in enumerate(rows):
        label = f"source_checks[{index}]"
        if not isinstance(row, dict) or row.get("status") not in ("resolved", "author"):
            errors.append(f"{label} needs status resolved or author")
            continue
        if any(not isinstance(row.get(key), str) or not row[key].strip()
               for key in ("source_excerpt", "location", "finding")):
            errors.append(f"{label} needs source_excerpt, location, and finding")
            continue
        position = _locate_excerpt(source, row["source_excerpt"], row.get("source_start"))
        if position is None:
            errors.append(f"{label} source_excerpt does not identify a unique source position")
            continue
        issue_id = row.get("issue_id")
        if "issue_id" in row and (not isinstance(issue_id, str) or not issue_id.strip()):
            errors.append(f"{label} issue_id must be a nonempty string")
            continue
        key = issue_id.strip() if issue_id else (position, row["finding"].strip())
        checked.setdefault(key, []).append((label, row))
    for records in checked.values():
        if len({row["status"] for _, row in records}) > 1:
            labels = ", ".join(label for label, _ in records)
            errors.append(f"{labels} mark the same issue as both resolved and author")
            continue
        for _, row in records:
            groups[row["status"]].append(row)
    return groups, errors


def _changed_ranges(source: str, revised: str, *, include_layout: bool = False) -> list:
    pattern = re.compile(DIFF_TOKEN_RE.pattern + r"|\s+") if include_layout else DIFF_TOKEN_RE
    old = list(pattern.finditer(source))
    new = list(pattern.finditer(revised))

    def offsets(tokens, first, last, n):
        start = tokens[first].start() if first < len(tokens) else n
        return start, tokens[last - 1].end() if first < last else start

    diff = SequenceMatcher(None, [m.group() for m in old], [m.group() for m in new], autojunk=False)
    return [(offsets(old, a, b, len(source)), offsets(new, c, d, len(revised)))
            for op, a, b, c, d in diff.get_opcodes() if op != "equal"]


def _reason_errors(edit: dict, label: str) -> list[str]:
    errors = []
    claims = edit.get("reason_word_counts", {})
    if not isinstance(claims, dict):
        return [f"{label}.reason_word_counts must be an object"]
    counts = {side: len(edit[side].split()) for side in ("source_excerpt", "revised_excerpt")
              if isinstance(edit.get(side), str)}
    for side, claimed in claims.items():
        if side not in counts or type(claimed) is not int or claimed < 0:
            errors.append(f"{label}.reason_word_counts.{side}: expected an excerpt word count")
        elif claimed != counts[side]:
            errors.append(f"{label}.reason: {side} has {counts[side]} words, not {claimed}")
    for side, pattern in _REASON_COUNTS:
        for match in pattern.finditer(edit["reason"]):
            if side in counts and int(match[1]) != counts[side] and claims.get(side) != int(match[1]):
                errors.append(f"{label}.reason: {side} has {counts[side]} words, not {match[1]}")
    return errors


def _validate_ledger(led: dict, source: str, revised: str, suggestions_only: bool) -> tuple[list, list]:
    errs = []
    located = []
    seen = set()
    ranges = _changed_ranges(source.rstrip(), revised.rstrip()) if not suggestions_only and source != revised else []
    layout_ranges = None
    for i, e in enumerate(led.get("edits", [])):
        label = f"edits[{i}]"
        fields = ("edit_id", "edit_type", "source_excerpt", "reason")
        if not suggestions_only:
            fields += ("revised_excerpt",)
        invalid = [field for field in fields if not isinstance(e.get(field), str) or not e[field].strip()]
        if invalid:
            errs.append(f"{label}: missing or invalid fields: {', '.join(invalid)}")
            continue
        if e["edit_id"] in seen or e["edit_type"] not in EDIT_TYPES:
            errs.append(f"{label}: duplicate edit_id or invalid edit_type")
            continue
        seen.add(e["edit_id"])
        before = _locate_excerpt(source, e["source_excerpt"], e.get("source_start"))
        if before is None:
            errs.append(f"{label}.source_excerpt: missing, ambiguous, or incorrect source_start")
            continue
        errs.extend(_reason_errors(e, label))
        if suggestions_only:
            continue
        after = _locate_excerpt(revised, e["revised_excerpt"], e.get("revised_start"))
        if after is None:
            errs.append(f"{label}.revised_excerpt: missing, ambiguous, or incorrect revised_start")
            continue
        matches_edit = any(_overlaps(before, old) and _overlaps(after, new) for old, new in ranges)
        if not matches_edit and e["edit_type"] == "format":
            if layout_ranges is None:
                layout_ranges = _changed_ranges(source, revised, include_layout=True)
            matches_edit = any(_overlaps(before, old) and _overlaps(after, new) for old, new in layout_ranges)
        if e["source_excerpt"] == e["revised_excerpt"] or not matches_edit:
            errs.append(f"{label}: excerpts do not cover the same edit")
            continue
        located.append((e, before, after))
    for old, new in ranges:
        if not any(before[0] <= old[0] <= old[1] <= before[1] and
                   after[0] <= new[0] <= new[1] <= after[1] for _, before, after in located):
            errs.append(f"unrecorded change: source[{old[0]}:{old[1]}] -> revised[{new[0]}:{new[1]}]")
    return errs, located


def _covers_finding(excerpt: tuple[int, int], finding: dict, side: str) -> bool:
    spans = finding[f"{side}_spans"]
    if not spans:
        return _overlaps(excerpt, finding[f"{side}_range"])
    return all(excerpt[0] <= h["start"] and h["end"] <= excerpt[1] for h in spans)


def _classify_blocking(report: dict, located: list, allow_hedge_adjust: bool,
                       numeric_evidence: dict) -> tuple[list[dict], list[dict]]:
    explained, unexplained = [], []
    for finding in report["blocking"]:
        if allow_hedge_adjust and finding["check"] == "hedge_words":
            entry = next((e for e, before, after in located if e["edit_type"] == "hedge_adjust"
                          and _covers_finding(before, finding, "source")
                          and _covers_finding(after, finding, "revised")), None)
            if entry:
                explained.append({**finding, "edit_id": entry["edit_id"]})
                continue
        if finding["check"] == "numbers" and not (finding["source_spans"] and finding["revised_spans"]):
            side = "source_spans" if finding["source_spans"] else "revised_spans"
            records = [numeric_evidence.get(side, {}).get(span["start"]) for span in finding[side]]
            if records and None not in records:
                indices = sorted({index for index, _ in records})
                resolutions = sorted({resolution for _, resolution in records})
                explained.append({**finding, "evidence_record_indices": indices,
                                  "resolution": ", ".join(resolutions)})
                continue
        unexplained.append(finding)
    return explained, unexplained


_FIELD_TYPES = {"object": dict, "array": list, "string": str, "integer": int,
                "number": (int, float), "boolean": bool, "null": type(None)}
_FILE_TYPES = {"file", "file-path", "path", "artifact"}


def _present_artifact(value, root: Path) -> bool:
    if not isinstance(value, str) or not value.strip():
        return False
    try:
        target = (root / value).resolve()
        return target.is_relative_to(root) and (target.is_file() or target == root / "result.json")
    except (OSError, RuntimeError, ValueError):
        return False


def _field_errors(value, spec: dict, path: str, root: Path) -> list[str]:
    types = spec.get("type")
    type_names = [types] if isinstance(types, str) else types if isinstance(types, list) else []
    known = [t for t in type_names if isinstance(t, str) and (t in _FIELD_TYPES or t in _FILE_TYPES)]
    if known and not any(
        isinstance(value, str) if name in _FILE_TYPES else
        isinstance(value, _FIELD_TYPES[name]) and (name not in {"integer", "number"} or type(value) is not bool)
        for name in known
    ):
        return [f"{path}: expected {' or '.join(known)}"]
    file_format = isinstance(spec.get("format"), str) and spec["format"] in _FILE_TYPES
    if value is not None and (file_format or any(name in _FILE_TYPES for name in known)) and not _present_artifact(value, root):
        return [f"{path}: expected an existing file under output"]

    errors = []
    if isinstance(value, dict):
        required = spec.get("required")
        if isinstance(required, list):
            prefix = f"{path}." if path else ""
            errors.extend(f"required result field missing: {prefix}{key}" for key in required
                          if isinstance(key, str) and key not in value)
        properties = spec.get("properties")
        if isinstance(properties, dict):
            for key, rule in properties.items():
                if key in value and isinstance(rule, dict):
                    errors.extend(_field_errors(value[key], rule, f"{path}.{key}" if path else key, root))
    elif isinstance(value, list) and isinstance(spec.get("items"), dict):
        for i, item in enumerate(value):
            errors.extend(_field_errors(item, spec["items"], f"{path}[{i}]", root))
    return errors


def _include_result_fields(result: dict, additions: str | None) -> list[str]:
    errors = []
    if additions:
        try:
            fields = json.loads(Path(additions).read_text(encoding="utf-8-sig"))
            if not isinstance(fields, dict):
                raise ValueError("Expected an object")
        except (OSError, ValueError):
            errors.append("result fields file must be a readable JSON object")
        else:
            for key, value in fields.items():
                if key in result or key in {"output_contract_check", "delivery_checks"}:
                    errors.append(f"result fields cannot replace {key}")
                else:
                    result[key] = value
    return errors


def _check_contract(contract, result: dict, out: Path) -> list[str]:
    errors = []
    entries = list(contract) if isinstance(contract, list) else []
    properties = {}
    if isinstance(contract, dict):
        if isinstance(contract.get("properties"), dict):
            properties.update(contract["properties"])
        fields = contract.get("fields")
        if isinstance(fields, list):
            entries.extend(fields)
        elif isinstance(fields, dict):
            properties.update(fields)
            entries.extend(name for name, rule in fields.items()
                           if not isinstance(rule, dict) or rule.get("required", True))
        if isinstance(contract.get("required"), list):
            entries.extend(contract["required"])
        metadata = {"fields", "required", "artifacts", "type", "description", "title",
                    "properties", "additionalProperties", "$schema", "$id", "$defs", "definitions"}
        entries.extend(key for key in contract if key not in metadata)
        properties.update((key, rule) for key, rule in contract.items() if key not in metadata and isinstance(rule, dict))
    properties.update((entry["name"], entry) for entry in entries
                      if isinstance(entry, dict) and isinstance(entry.get("name"), str))
    required = [entry if isinstance(entry, str) else entry.get("name")
                for entry in entries if isinstance(entry, str) or
                (isinstance(entry, dict) and entry.get("required", True))]
    for key in dict.fromkeys(key for key in required if isinstance(key, str)):
        rule = properties.get(key, {})
        kind = rule.get("type") if isinstance(rule, dict) else None
        nullable = kind == "null" or isinstance(kind, list) and "null" in kind
        if key not in result or result[key] is None and not nullable:
            errors.append(f"required result field missing: {key}")

    root = out.resolve()
    errors.extend(_field_errors(result, {"properties": properties}, "", root))
    artifacts = contract.get("artifacts") if isinstance(contract, dict) else None
    if isinstance(artifacts, list):
        for declaration in artifacts:
            name = declaration.get("path") if isinstance(declaration, dict) and declaration.get("required", True) else declaration
            if isinstance(name, str) and not _present_artifact(name, root):
                errors.append(f"required artifact missing from output: {name}")
    return errors


def _instructions_artifacts(state, case, base):
    if state.get("task_path"):
        text = Path(state["task_path"]).read_text(encoding="utf-8-sig", errors="replace")
        if hashlib.sha256(text.encode("utf-8")).hexdigest() != state["task_sha256"]:
            raise ValueError("Task instructions changed after init. Use a fresh work directory.")
        return task_artifacts(text)
    if "task_artifacts" in state:
        return state["task_artifacts"]
    task = _find_case_field(case, "task_md", "task", "instructions", "instruction")
    if isinstance(task, str) and len(task) < 500 and "\n" not in task:
        path = _resolve_material(task, base)
        if path:
            task = _read_text_any(path)
    if not task and (base / "task.md").is_file():
        task = _read_text_any(base / "task.md")
    return task_artifacts(task) if isinstance(task, str) else []


def _task_delivery(names, case, out, *, generated=()):
    errors, correction = [], {}
    for name in names:
        if name in generated:
            continue
        if not _present_artifact(name, out.resolve()):
            errors.append(f"task requires an output file: {name}")
            continue
        if artifact_role(name) == "correction":
            expected = case.get("correction_items", [])
            expected_ids = [entry["id"] if isinstance(entry, dict) else entry for entry in expected
                            if isinstance(entry, (str, int)) or isinstance(entry, dict) and "id" in entry] if isinstance(expected, list) else []
            minimum = case.get("min_correction_items", 1)
            if type(minimum) is not int or minimum < 1:
                minimum = 1
            try:
                correction[name] = check_correction_table((out / name).read_text(encoding="utf-8-sig"),
                                                          expected_ids, minimum=minimum)
            except (OSError, UnicodeError):
                correction[name] = {"status": "review", "checked": 0, "errors": ["Cannot read the correction table as UTF-8."]}
    return errors, correction


def cmd_verify(a: argparse.Namespace) -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    case = json.loads(Path(a.case).read_text(encoding="utf-8-sig"))
    work = Path(a.work)
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    state = json.loads((work / "state.json").read_text(encoding="utf-8")) if (work / "state.json").exists() else {}
    case_id = _find_case_field(case, "case_id", "id", default=Path(a.case).parent.name)
    if state and state.get("case_id") != case_id:
        print(json.dumps({"status": "error", "case_id": case_id, "reason": "work directory belongs to a different case"}))
        return 1
    if state.get("case_sha256") and _sha(Path(a.case)) != state["case_sha256"]:
        print(json.dumps({"status": "error", "case_id": case_id, "reason": "case metadata changed after init"}))
        return 1
    try:
        task_names = _instructions_artifacts(state, case, Path(a.case).resolve().parent)
    except (OSError, ValueError) as exc:
        print(json.dumps({"status": "error", "case_id": case_id, "reason": str(exc)}, ensure_ascii=False))
        return 1

    src = Path(state.get("source_path", "")) if state else None
    if not state:
        reference = _find_case_field(case, "source", "source_file", "manuscript", "draft", "input_file", "material", "materials")
        src = _resolve_material(_source_reference(reference), Path(a.case).resolve().parent)
    revised = src if a.suggestions_only else (Path(a.revised) if a.revised else work / "revised.md")
    ledger_path = Path(a.ledger) if a.ledger else work / "ledger.json"
    missing = [n for n, p in (("source", src), ("revised", revised)) if not p or not p.is_file()]
    if missing:
        print(json.dumps({"status": "error", "reason": f"missing: {missing}"}, ensure_ascii=False))
        return 1
    if state.get("source_sha256") and _sha(src) != state["source_sha256"]:
        print(json.dumps({"status": "error", "case_id": case_id, "reason": "baseline source changed after init"}))
        return 1

    fmt = state.get("source_format") or _source_format(src)
    gl = work / "glossary.json"
    args = ["compare", "--source", str(src), "--revised", str(revised), "--lang", state.get("lang", "auto"), "--source-format", fmt]
    pdf_extracted = state.get("pdf_extracted", _find_case_field(case, "pdf_extracted") is True)
    if pdf_extracted:
        args.append("--pdf-extracted")
    if gl.is_file():
        args += ["--glossary", str(gl)]
    report = _audit(args)

    led, load_errors = _load_ledger(ledger_path, case_id)
    source_text = _read_text_any(src)
    revised_text = _read_text_any(revised)
    ledger_errors, located = _validate_ledger(led, source_text, revised_text, a.suggestions_only)
    source_checks, source_check_errors = _source_checks(led.get("source_checks", []), source_text)
    ledger_errors = load_errors + ledger_errors + source_check_errors
    revised_text_clean = revised_text if a.suggestions_only else revised_text.replace(LEGACY_DRAFT_MARKER, "").rstrip() + "\n"
    delivery, numeric_evidence = {}, {}
    if not a.suggestions_only:
        evidence_records = led.get('evidence_records', [])
        allow_additions = case.get('allow_fact_additions') is True
        delivery['evidence'] = check_evidence(evidence_records, Path(a.case).resolve().parent,
                                               revised_text_clean, allow_additions, source=source_text)
        if delivery['evidence']['status'] == 'pass':
            case_path = Path(a.case).resolve()
            generated = (case_path, revised.resolve(), ledger_path.resolve(), out.resolve())
            numeric_evidence = supported_numeric_changes(report['blocking'], evidence_records, source_text,
                                                         revised_text, report['lang'], case_dir=case_path.parent,
                                                         generated=generated, pdf_extracted=pdf_extracted)
    explained, unexplained = _classify_blocking(report, located, a.allow_hedge_adjust, numeric_evidence)
    terminology_review = bool(report["glossary_violations_revised"]) and not a.suggestions_only
    glossary_errors = report["glossary_errors"]

    draft_output = out / ("revised.tex" if fmt == "tex" else "revised.md")
    draft_output.write_text(revised_text_clean, encoding="utf-8")
    published_ledger = led
    if source_check_errors:
        published_ledger = {**led, "source_checks": source_checks["resolved"] + source_checks["author"]}
    _json_write(out / "edit_ledger.json", published_ledger)
    (out / "edit_ledger.md").write_text(_ledger_md(led, case_id, source_checks), encoding="utf-8")
    (out / "audit_report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    if gl.is_file() and not glossary_errors:
        (out / "glossary.json").write_text(gl.read_text(encoding="utf-8"), encoding="utf-8")

    status = a.status
    if unexplained or ledger_errors or terminology_review or glossary_errors:
        status = "partial"
    if report["lang"] == "unknown":
        status = "partial"

    result = {
        "schema": "polish-result/v1",
        "case_id": case_id,
        "status": status,
        "generated_at": _now(),
        "input": {
            "case_path": str(Path(a.case).resolve()),
            "source_path": str(src.resolve()), "source_sha256": _sha(src), "source_format": fmt,
            "original_source_path": state.get("original_source_path") if state else str(src.resolve()),
            "lang": state.get("lang", report["lang"]),
        },
        "outputs": {
            "revised_text": str(draft_output.resolve()), "revised_sha256": _sha(draft_output),
            "edit_ledger": str((out / "edit_ledger.json").resolve()), "edit_ledger_md": str((out / "edit_ledger.md").resolve()),
            "glossary": str((out / "glossary.json").resolve()) if gl.is_file() and not glossary_errors else None,
            "audit_report": str((out / "audit_report.json").resolve()),
        },
        "main_result": {
            "chars": {"source": report["counts"]["chars"]["source"], "revised": report["counts"]["chars"]["revised"]},
            "sentences": {"source": report["counts"]["sentences"]["source"], "revised": report["counts"]["sentences"]["revised"]},
            "hedges": {"source": report["hedge_strength"]["by_class"]["hedge"]["source"], "revised": report["hedge_strength"]["by_class"]["hedge"]["revised"]},
            "negation": report["hedge_strength"]["by_class"]["negation"],
            "absolute": report["hedge_strength"]["by_class"]["absolute"],
            "edits_recorded": len(led["edits"]),
            "edits_by_type": {t: sum(1 for e in led["edits"] if e.get("edit_type") == t) for t in EDIT_TYPES if any(e.get("edit_type") == t for e in led["edits"])},
        },
        "fact_and_source_mapping": {
            "numbers_changed": {"dropped": report["numbers"]["dropped"], "added": report["numbers"]["added"]},
            "citations_changed": {"dropped": report["citations"]["dropped"], "added": report["citations"]["added"]},
            "author_year_changed": {"dropped": report["author_year"]["dropped"], "added": report["author_year"]["added"]},
            "bracket_refs_changed": {"dropped": report["bracket_numbers"]["dropped"], "added": report["bracket_numbers"]["added"]},
            "hedge_words_dropped": report["hedge_strength"]["hedge_words_dropped"],
            "hedge_words_added": report["hedge_strength"]["hedge_words_added"],
            "local_changes": report["blocking"],
            "glossary_violations_in_revised": report["glossary_violations_revised"],
            "explanation": "Local findings can occur even when document-wide totals are unchanged. See version_and_boundaries for findings still requiring review and ledger entries covering authorized changes.",
        },
        "version_and_boundaries": {
            "delivery_mode": "suggestions" if a.suggestions_only else "revision",
            "ledger_errors": ledger_errors,
            "glossary_errors": glossary_errors,
            "unexplained_changes": unexplained,
            "explained_changes": explained,
            "style_hints_remaining_in_revised": report["style_hints_revised"][:60],
            "human_confirmation_needed": _human_flags(report, unexplained, terminology_review) + [
                f"{row['location']} — {row['finding']}" for row in source_checks["author"]
            ],
            "limits": [
                "Audit is lexical (regex + rule tables); it cannot judge whether a rewritten clause still carries the author's intended meaning.",
                "Protected-span lists are the spans the audit could detect; a hedge phrased unusually may be missed.",
                "No external style guide was consulted unless its text was supplied in the case materials.",
            ],
        },
    }
    fields_path = a.result_fields or (str(work / 'fields.json') if (work / 'fields.json').is_file() else None)
    additions_errors = _include_result_fields(result, fields_path)
    if not a.suggestions_only:
        delivery['claims'] = check_claims(source_text, revised_text_clean, led.get('claim_checks', []))
        limit = a.length_limit or _find_case_field(case, "length_limit")
        default_unit = None
        if limit is None:
            limit = _find_case_field(case, "word_limit", "max_words")
            default_unit = "words"
        delivery["length"] = check_length(revised_text_clean, fmt, limit, default_unit=default_unit)
        bilingual_paths = [name for name in task_names if artifact_role(name) == "bilingual"]
        bilingual = result.get("bilingual")
        if isinstance(bilingual, str) and bilingual not in bilingual_paths:
            bilingual_paths.append(bilingual)
        for index, name in enumerate(bilingual_paths):
            if _present_artifact(name, out.resolve()):
                delivery["bilingual" if index == 0 else f"bilingual:{name}"] = check_bilingual(
                    revised_text_clean, (out / name).resolve(), translation_choices=led.get("translation_choices"),
                    pdf_extracted=pdf_extracted)
        if "bilingual" not in delivery and led.get("translation_choices"):
            delivery["bilingual"] = {"status": "review", "checks": [], "errors": [
                {"check": "translation_choices", "detail": "No bilingual artifact is available to verify the choices."},
            ]}
    task_errors, corrections = _task_delivery(task_names, case, out)
    delivery.update({f"correction:{name}": check for name, check in corrections.items()})
    result["delivery_checks"] = delivery
    contract_errors = additions_errors + _check_contract(case.get("output_contract"), result, out)
    contract_errors += task_errors
    result["output_contract_check"] = {"errors": contract_errors, "task_artifacts": task_names}
    if contract_errors:
        result["status"] = "partial"
        result["version_and_boundaries"]["limits"].extend(contract_errors)
    delivery_review = any(check["status"] == "review" for check in delivery.values())
    if delivery_review:
        result["status"] = "partial"
    for name, check in delivery.items():
        if check["status"] in {"review", "manual"}:
            result["version_and_boundaries"]["human_confirmation_needed"].append(
                f"Review the {name} findings in delivery_checks.")
    _json_write(out / "result.json", result)
    print(json.dumps({"status": result["status"], "case_id": case_id, "edits": len(led["edits"]),
                      "unexplained": len(unexplained), "ledger_errors": len(ledger_errors), "contract_errors": len(contract_errors),
                      "delivery_review": delivery_review,
                      "hedges": result["main_result"]["hedges"], "result": str((out / "result.json").resolve())},
                     ensure_ascii=False, indent=2))
    return 2 if unexplained or ledger_errors or terminology_review or glossary_errors or contract_errors or delivery_review else 0


def _human_flags(report: dict, unexplained: list[dict], terminology_review: bool) -> list[str]:
    flags = []
    checks = {finding["check"] for finding in unexplained}
    if "numbers" in checks:
        flags.append("Review the numbers and units in their original context.")
    if checks & {"citations", "author_year", "bracket_numbers"}:
        flags.append("Confirm that each citation still supports the same claim.")
    if "formulas" in checks:
        flags.append("Review each reported formula change against the original.")
    if "claim_cues" in checks:
        flags.append("Review changes in trend direction or in the stated relationship between variables.")
    if "cross_refs" in checks:
        flags.append("Check the figure or table identity, numbering, and panel letters.")
    if terminology_review:
        flags.append("Review unresolved variants from the confirmed glossary.")
    if any(h.get("strength") == "negation" for finding in unexplained
           for h in finding["source_spans"] + finding["revised_spans"]):
        flags.append("A negation changed in context; confirm the polarity of each affected clause.")
    if report["hedge_strength"]["by_class"]["absolute"]["source"] != report["hedge_strength"]["by_class"]["absolute"]["revised"]:
        flags.append("Absolute quantifier count changed; confirm claim strength is intended.")
    if report["lang"] == "unknown":
        flags.append("Language could not be detected from the text; register rules may not apply.")
    return flags


def _ledger_md(led: dict, case_id: str, source_checks: dict) -> str:
    def cell(value):
        return value.replace("|", "\\|").replace("\n", " ") if isinstance(value, str) else ""

    lines = [f"# Edit ledger — {case_id}", "", f"Version: `{led.get('version', LEDGER_VERSION)}` · {len(led.get('edits', []))} edits", "",
             "| # | type | source | revised | reason |", "|---|---|---|---|---|"]
    for i, e in enumerate(led.get("edits", []), 1):
        s = cell(e.get("source_excerpt"))
        r = cell(e.get("revised_excerpt"))
        why = cell(e.get("reason"))
        lines.append(f"| {i} | {e.get('edit_type', '')} | {s} | {r} | {why} |")
    choices = led.get("translation_choices")
    if isinstance(choices, list) and choices:
        lines.extend(["", "## Translation choices", "", "| Pair | Primary excerpt | Translated excerpt | Reason |",
                      "|---|---|---|---|"])
        for row in choices:
            if isinstance(row, dict):
                values = [cell(row.get(key)) for key in ("pair_id", "source_excerpt", "translated_excerpt", "reason")]
                lines.append("| " + " | ".join(values) + " |")
    for status, title in (("resolved", "Resolved from sources"), ("author", "Author questions")):
        if source_checks[status]:
            lines.extend(["", f"## {title}", "", "| Draft excerpt | Location | Finding |", "|---|---|---|"])
            for row in source_checks[status]:
                values = [cell(row[key]) for key in ("source_excerpt", "location", "finding")]
                lines.append("| " + " | ".join(values) + " |")
    return "\n".join(lines) + "\n"


# --------------------------------------------------------------------------

def cmd_preflight(a: argparse.Namespace) -> int:
    """Check declared fields and auxiliary artifacts before the final audit."""
    case = json.loads(Path(a.case).read_text(encoding='utf-8-sig'))
    work, out = Path(a.work), Path(a.out)
    fields = a.result_fields or str(work / 'fields.json')
    generated = {'schema': 'polish-result/v1', 'case_id': case.get('case_id', 'case'),
                 'status': 'complete', 'generated_at': _now(), 'input': {}, 'outputs': {},
                 'main_result': {}, 'fact_and_source_mapping': {}, 'version_and_boundaries': {}}
    errors = _include_result_fields(generated, fields) if a.result_fields or Path(fields).is_file() else []
    contract = case.get('output_contract')
    produced = {'result.json', 'revised.md', 'revised.tex', 'edit_ledger.json',
                'edit_ledger.md', 'audit_report.json', 'glossary.json'}
    # verify generates these files. Preflight only checks editor-supplied artifacts.
    if isinstance(contract, dict):
        contract = dict(contract)
        contract['artifacts'] = [item for item in contract.get('artifacts', [])
                                 if (item.get('path') if isinstance(item, dict) else item) not in produced]
    for error in _check_contract(contract, generated, out):
        key = error.partition(':')[0]
        value = generated.get(key)
        if error.endswith(': expected an existing file under output') and isinstance(value, str) and value in produced:
            continue
        errors.append(error)
    try:
        state_file = work / "state.json"
        state = json.loads(state_file.read_text(encoding="utf-8-sig")) if state_file.is_file() else {}
        task_names = _instructions_artifacts(state, case, Path(a.case).resolve().parent)
        task_errors, corrections = _task_delivery(task_names, case, out, generated=produced)
        errors.extend(task_errors)
        errors.extend(f"{name}: {error}" for name, check in corrections.items() for error in check["errors"])
    except (OSError, ValueError) as exc:
        errors.append(str(exc))
    print(json.dumps({'status': 'review' if errors else 'ready', 'errors': errors,
                      'scope': 'Declared fields and auxiliary files only. Final manuscript audit runs in verify.'}, ensure_ascii=False))
    return 2 if errors else 0


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)
    i = sub.add_parser("init")
    i.add_argument("--case", required=True)
    i.add_argument("--task-md")
    i.add_argument("--source", help="confirmed source file or editable text extracted from the supplied manuscript")
    i.add_argument("--pdf-extracted", action="store_true", help="opt in to known flattened PDF notation")
    i.add_argument("--out", help="write a partial result here if the source cannot be initialized")
    i.add_argument("--work", default=os.environ.get("WORK_DIR", "/app/work"))
    i.set_defaults(fn=cmd_init)
    preflight = sub.add_parser('preflight')
    preflight.add_argument('--case', required=True)
    preflight.add_argument('--work', required=True)
    preflight.add_argument('--out', required=True)
    preflight.add_argument('--result-fields')
    preflight.set_defaults(fn=cmd_preflight)
    v = sub.add_parser("verify")
    v.add_argument("--case", required=True)
    v.add_argument("--work", default=os.environ.get("WORK_DIR", "/app/work"))
    v.add_argument("--out", default=os.environ.get("OUT_DIR", "/app/output"))
    v.add_argument("--revised")
    v.add_argument("--ledger")
    v.add_argument("--result-fields", help="JSON object containing additional, case-specific output fields")
    v.add_argument("--length-limit", help="explicit task limit, e.g. '115 characters excluding whitespace'")
    v.add_argument("--allow-hedge-adjust", action="store_true",
                   help="the task explicitly permits the documented changes to claim strength")
    v.add_argument("--suggestions-only", action="store_true",
                   help="validate suggestions against the source and preserve the original text")
    v.add_argument("--status", default="complete", choices=["complete", "partial"])
    v.set_defaults(fn=cmd_verify)
    a = p.parse_args(argv)
    return a.fn(a)


if __name__ == "__main__":
    sys.exit(main())
