#!/usr/bin/env python3
"""prepare.py — read the case, find the paper, extract the skeleton, and scaffold a draft.

Stage 0/1 helper so the agent does not have to guess where the paper is, what
questions or output_contract fields are required, or how to start notes_draft.json.

Usage:
    python scripts/prepare.py [--case /input/case.json] [--work /app/work] [--pdf PAPER] [--checkpoint /app/output]
"""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
from typing import Any

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

from contract_utils import contract_field_specs, read_json  # noqa: E402

PDF_MAGIC = b"%PDF"
SUPPORTED_EXTS = (".pdf", ".xml", ".json", ".jsonl", ".md", ".txt")
IGNORE_FILENAMES = {
    "case.json", "task.md", "task.txt", "corpus-manifest.json", "material.json",
    "resources.yaml", "resources.yml", "readme.md", "github_url.txt", "requirements.txt",
    "skeleton.json", "extract_report.json", "case_summary.json", "result.json",
    "validation.json", "notes.md", "notes_draft.json", "notes_draft.template.json",
    "checkpoint_draft.json", "refusal_draft.json",
}
PRIMARY_ROLES = {
    "paper", "main", "mainpaper", "primary", "primarypaper", "article",
    "mainarticle", "maindocument", "sourcedocument", "正文", "论文", "原文",
}
SECONDARY_ROLES = {
    "appendix", "attachment", "supplement", "supplementary",
    "supplementarymaterial", "supplementarymaterials", "supportinginformation",
    "secondary", "附件", "补充材料", "附录",
}
AUTO_PROJECTED_KEYS = {
    "case_id", "run_status", "status", "status_reason", "result", "evidence",
    "uncertainty", "change_log", "changes", "sources", "input", "notes_md",
    "report_md", "artifacts",
}


def _walk_strings(obj: Any, path: str = ""):
    """Yield (json_path, value) for every string in a nested structure."""
    if isinstance(obj, dict):
        for k, v in obj.items():
            yield from _walk_strings(v, f"{path}.{k}" if path else str(k))
    elif isinstance(obj, list):
        for i, v in enumerate(obj):
            yield from _walk_strings(v, f"{path}[{i}]")
    elif isinstance(obj, str):
        yield path, obj


def _norm_role(role: Any) -> str:
    return "".join(ch.lower() for ch in str(role or "") if ch.isalnum() or "\u4e00" <= ch <= "\u9fff")


def find_case_file(explicit: str | None) -> str | None:
    if explicit and os.path.exists(explicit):
        return explicit
    for cand in ("/input/case.json", "input/case.json", "case.json"):
        if os.path.exists(cand):
            return cand
    return None


def find_task_file(case_path: str | None) -> str | None:
    if case_path:
        beside = os.path.join(os.path.dirname(case_path), "task.md")
        if os.path.exists(beside):
            return beside
    for cand in ("/input/task.md", "input/task.md", "task.md"):
        if os.path.exists(cand):
            return cand
    return None


def case_id_from(case: dict | None, task_md: str | None) -> str | None:
    """Read the structured ID or an explicit identifier in the task header."""
    if case:
        declared = case.get("case_id") or case.get("id")
        if declared:
            return declared

    token = r"[A-Za-z0-9](?:[A-Za-z0-9_.-]*[A-Za-z0-9])?"
    metadata = re.compile(r"(?:案例(?:编号|号)?|case[_ ]id)\s*[:：]\s*(`?)(" + token + r")\1", re.I)
    title_id = re.compile(r"(?:^|\s)(?:案例(?:编号|号)?|case(?:[_ ]id)?)"
                          r"(?:\s+|\s*[:：]\s*)((?=[A-Za-z0-9_.-]*[0-9])" + token + r")$", re.I)
    lead_id = re.compile(r"^(?:案例(?:编号|号)?|case(?:[_ ]id)?)"
                         r"(?:\s+|\s*[:：]\s*)((?=[A-Za-z0-9_.-]*[0-9])" + token + r")"
                         r"(?=\s*[。；;]|\.(?:\s|$)|$)", re.I)
    seen_title = False
    for raw_line in (task_md or "").splitlines():
        line = raw_line.strip()
        if not line:
            continue
        heading = re.fullmatch(r"#\s+(.+?)(?:\s+#+)?", line)
        if heading and seen_title:
            break
        title = heading.group(1) if heading else line
        match = metadata.fullmatch(title)
        if match:
            return match.group(2)
        if not heading:
            match = lead_id.match(line)
            if match and not seen_title:
                return match.group(1)
            break
        seen_title = True
        match = title_id.search(title)
        if re.search(r"示例|举例|样例|\b(?:examples?|samples?)\b", title, re.I):
            continue
        if match:
            return match.group(1)
    return None


def is_pdf(path: str) -> bool:
    try:
        with open(path, "rb") as f:
            return f.read(4) == PDF_MAGIC
    except OSError:
        return False


def is_valid_source(path: str) -> bool:
    if not os.path.isfile(path):
        return False
    ext = os.path.splitext(path)[1].lower()
    if ext == ".pdf":
        return is_pdf(path)
    return ext in SUPPORTED_EXTS


def _resolve_path(val: str, bases: list[str]) -> str | None:
    if not isinstance(val, str) or not val.strip() or "://" in val:
        return None
    if os.path.isabs(val) and os.path.exists(val):
        return os.path.abspath(val)
    for base in bases:
        p = os.path.normpath(os.path.join(base, val))
        if os.path.exists(p):
            return os.path.abspath(p)
    return None


def _extract_path_str(item: Any) -> str | None:
    if isinstance(item, str):
        return item
    if isinstance(item, dict):
        for key in ("local_path", "path", "file", "file_path", "name", "url"):
            v = item.get(key)
            if isinstance(v, str) and v.strip():
                return v
    return None


def candidate_sources(case: dict | None, case_path: str | None) -> dict[str, list[str]]:
    """Discover primary and supplementary source files across PDF and text/structured formats."""
    bases: list[str] = []
    if case_path:
        bases.append(os.path.dirname(os.path.abspath(case_path)))
    for b in (os.getcwd(), "/input", os.path.abspath(".")):
        if b not in bases:
            bases.append(b)

    primary: list[str] = []
    neutral: list[str] = []
    secondary: list[str] = []

    if isinstance(case, dict):
        for key in ("pdf", "pdf_path", "paper", "document", "file", "file_path", "input", "input_path", "source", "material"):
            val = _extract_path_str(case.get(key))
            if val and os.path.splitext(val)[1].lower() in SUPPORTED_EXTS:
                resolved = _resolve_path(val, bases)
                if resolved and is_valid_source(resolved):
                    primary.append(resolved)

        for key in ("materials", "files", "inputs", "attachments", "artifacts", "corpus"):
            arr = case.get(key)
            if isinstance(arr, list):
                for item in arr:
                    val = _extract_path_str(item)
                    if not val or os.path.splitext(val)[1].lower() not in SUPPORTED_EXTS:
                        continue
                    resolved = _resolve_path(val, bases)
                    if not resolved or not is_valid_source(resolved):
                        continue
                    role = _norm_role(item.get("role") if isinstance(item, dict) else "")
                    if not role and key == "attachments":
                        role = "attachment"
                    if role in PRIMARY_ROLES:
                        primary.append(resolved)
                    elif role in SECONDARY_ROLES:
                        secondary.append(resolved)
                    else:
                        neutral.append(resolved)

        # Fallback: walk arbitrary nested strings for supported files
        for _jp, val in _walk_strings(case):
            if os.path.splitext(val)[1].lower() in SUPPORTED_EXTS:
                resolved = _resolve_path(val, bases)
                if resolved and is_valid_source(resolved):
                    neutral.append(resolved)

    # Scan input/case directories (up to depth 3), preferring primary directories first
    scan_bases = [bases[0]] if case_path else [b for b in bases if os.path.isdir(b)]
    scanned: list[str] = []
    for base in scan_bases:
        if not os.path.isdir(base):
            continue
        base_depth = base.rstrip(os.sep).count(os.sep)
        for root, dirs, files in os.walk(base):
            if root.rstrip(os.sep).count(os.sep) - base_depth >= 3:
                dirs[:] = []
            dirs[:] = sorted(d for d in dirs if not d.startswith(".") and d != "__pycache__")
            for fn in sorted(files):
                low = fn.lower()
                if low in IGNORE_FILENAMES:
                    continue
                ext = os.path.splitext(low)[1]
                if ext not in SUPPORTED_EXTS:
                    continue
                p = os.path.abspath(os.path.join(root, fn))
                if is_valid_source(p):
                    scanned.append(p)

    # Sort scanned candidates by extension preference: pdf > xml > json/jsonl > md > txt
    ext_rank = {ext: i for i, ext in enumerate(SUPPORTED_EXTS)}
    scanned.sort(key=lambda p: (ext_rank.get(os.path.splitext(p)[1].lower(), 99), p))

    def dedup(items: list[str]) -> list[str]:
        seen: set[str] = set()
        out: list[str] = []
        for x in items:
            ax = os.path.abspath(x)
            if ax not in seen:
                seen.add(ax)
                out.append(ax)
        return out

    primary_d = dedup(primary)
    secondary_d = [x for x in dedup(secondary) if x not in primary_d]
    neutral_d = [x for x in dedup(neutral + scanned) if x not in primary_d and x not in secondary_d]
    ordered = dedup(primary_d + neutral_d + secondary_d)
    return {
        "primary": primary_d,
        "neutral": neutral_d,
        "supplementary": secondary_d,
        "all": ordered,
    }


def candidate_pdfs(case: dict | None, case_path: str | None) -> list[str]:
    """Backward-compatible PDF-only candidate list."""
    found = candidate_sources(case, case_path)["all"]
    return [p for p in found if p.lower().endswith(".pdf") and is_pdf(p)]


def question_id(value: Any) -> str:
    if value is None:
        return ""
    value = str(value).strip().strip("[]()")
    if value.isascii() and value.isdigit():
        return f"Q{value}"
    m_cn = re.fullmatch(r"问题\s*(\d+)", value)
    if m_cn:
        return f"Q{m_cn.group(1)}"
    return value.upper() if re.fullmatch(r"q\d+", value, re.I) else value


QUESTION_HEADING = re.compile(
    r"(?:required |task |key |answer (?:the )?following )?questions?(?: to answer)?|"
    r"问题|必答题|任务问题|待回答的问题|需要回答的问题|具体问题|核心问题|问题清单"
)
QUESTION_LIST_INTRO = re.compile(
    r"回答\s*(?:(?:以下|下列|如下|下面的?)(?:[一二两三四五六七八九十\d]+[个道]?)?"
    r"(?:问题|问|题)?|[一二两三四五六七八九十\d]+[个道]?(?:问题|问|题))\s*[。.!！:：]?$|"
    r"\banswer\s+(?:the\s+)?(?:following(?:\s+questions?)?|"
    r"(?:\d+|one|two|three|four|five|six|seven|eight|nine|ten)\s+questions?)\s*[.:]?$",
    re.I,
)
LIST_ITEM = re.compile(r"^(?:[-*+]\s+|(\d+)(?:\.(?!\d)|[、)．）])\s*)")
DELIVERY_LABEL = re.compile(r"^(?:交付(?:要求|步骤|物|到)?|输出(?:要求|格式|文件)|"
                            r"deliverables?|delivery(?: steps| requirements)?|output(?: files| format| requirements)?)"
                            r"\s*[:：]?$", re.I)


def _task_questions(task_md: str, has_case_questions: bool) -> list[dict]:
    """Read declared question lists, retaining the legacy unscoped question fallback."""
    entries: list[tuple[str, dict]] = []
    in_questions = False
    in_code = False
    blank = False
    current: dict | None = None
    item_indent = 0
    content_indent = 0

    for raw_line in task_md.splitlines():
        expanded = raw_line.expandtabs(4)
        line = expanded.strip()
        indent = len(expanded) - len(expanded.lstrip())
        if line.startswith(("```", "~~~")):
            in_code = not in_code
            blank = True
            continue
        if in_code or not line:
            blank = True
            continue
        if line.startswith("#"):
            title = line.lstrip("# ").strip("#*:： ").casefold()
            title = re.sub(r"^(?:\d+(?:\.\d+)*[.、)\s]+|[一二三四五六七八九十]+[、.．)\s]+)", "", title).strip()
            in_questions = bool(QUESTION_HEADING.fullmatch(title))
            current = None
            blank = False
            continue
        if DELIVERY_LABEL.fullmatch(line):
            in_questions = False
            current = None
            blank = False
            continue

        bullet = LIST_ITEM.match(line)
        qtext = line[bullet.end():].strip() if bullet else line
        explicit = (
            re.match(r"^\*{0,2}(?:\[(Q[\w.-]*\d[\w.-]*)\]|\((Q[\w.-]*\d[\w.-]*)\)|(Q[\w.-]*\d[\w.-]*))\*{0,2}\s*[:：.、)]\s*\*{0,2}\s*(.+)$", qtext, re.I)
            or re.match(r"^\*{0,2}(?:\[(Q[\w.-]*\d[\w.-]*)\]|\((Q[\w.-]*\d[\w.-]*)\)|(Q[\w.-]*\d[\w.-]*))\*{0,2}\s+(.+)$", qtext, re.I)
            or re.match(r"^\*{0,2}(问题\s*\d+)\*{0,2}\s*[:：.、)]\s*\*{0,2}\s*(.+)$", qtext)
        )
        intro = not bullet and not explicit and QUESTION_LIST_INTRO.search(line)
        if current is not None and not intro and (
            (indent > item_indent and indent >= content_indent)
            or (not blank and not bullet and not explicit)
        ):
            current["question"] += " " + line
            blank = False
            continue
        if not bullet and current is not None:
            in_questions = False
        current = None
        blank = False

        if intro:
            in_questions = True
        elif explicit:
            qid, wording = (g for g in explicit.groups() if g is not None)
            entry = {"qid": qid, "question": wording.strip()}
            entries.append(("list" if in_questions and bullet else "explicit", entry))
            if bullet:
                current = entry
        elif bullet and in_questions:
            current = {"qid": None, "number": bullet.group(1), "question": qtext}
            entries.append(("list", current))
        elif qtext.endswith(("?", "？")) and (bullet or not has_case_questions):
            entries.append(("fallback", {"qid": None, "question": qtext}))

        if current is not None:
            item_indent = indent
            content_indent = indent + bullet.end()

    has_question_list = any(kind == "list" for kind, _ in entries)
    return [q for kind, q in entries if kind != "fallback" or not has_question_list]


def questions_from(case: dict | None, task_md: str | None) -> list[dict]:
    """Extract questions from case.json and task.md across common schema and Markdown variants."""
    qs: list[dict] = []
    if case:
        for key in ("questions", "question", "queries", "tasks", "items", "task", "asks", "required_questions"):
            v = case.get(key)
            if isinstance(v, dict):
                if any(k in v for k in ("question", "query", "text", "prompt", "title")):
                    v = [v]
                else:
                    qs.extend(
                        {"qid": qid, "question": question}
                        for qid, question in v.items()
                        if re.fullmatch(r"Q[\w.-]+", qid, re.I) and isinstance(question, str)
                    )
                    qs.extend(questions_from(v, None))
                    continue
            if isinstance(v, list):
                for item in v:
                    if isinstance(item, str):
                        qs.append({"qid": None, "question": item})
                    elif isinstance(item, dict):
                        qs.append({
                            "qid": item.get("qid") or item.get("id"),
                            "question": (
                                item.get("question")
                                or item.get("query")
                                or item.get("text")
                                or item.get("prompt")
                                or item.get("title")
                                or ""
                            ),
                        })
            elif isinstance(v, str) and (key != "task" or v.rstrip().endswith(("?", "？"))):
                qs.append({"qid": None, "question": v})

    case_count = len(qs)
    qs.extend(_task_questions(task_md or "", bool(qs)))

    unique: dict[str, dict] = {}
    ids = {question_id(q["qid"]) for q in qs if q["qid"] is not None}
    list_ids = {question_id(q["number"]) for q in qs if q.get("number")}
    next_id = 1

    def question_key(wording: str) -> str:
        return " ".join(wording.strip().rstrip("?？。").split()).casefold()

    explicit_text = {question_key(q["question"]) for q in qs if q["qid"] is not None}
    seen_text: set[str] = set()
    for i, q in enumerate(qs):
        wording = q["question"].strip()
        key = question_key(wording)
        number = q.get("number")
        if not wording or (number and question_id(number) in ids):
            continue
        if q["qid"] is None and not number and (key in explicit_text or key in seen_text):
            continue
        qid = question_id(q["qid"] or number)
        if not qid:
            reserved = ids if i < case_count else ids | list_ids
            while f"Q{next_id}" in reserved:
                next_id += 1
            qid = f"Q{next_id}"
            ids.add(qid)
            next_id += 1
        unique.setdefault(qid, {"qid": qid, "question": wording})
        seen_text.add(key)
    return list(unique.values())


def output_contract_fields(case: dict) -> list[str]:
    """Return required field paths from the supported case declarations."""
    fields, _ = contract_field_specs(case)
    return fields


def build_draft_template(skeleton: dict | None, summary: dict, case: dict | None, task_md: str | None) -> dict:
    """Create a structured notes_draft.template.json scaffold aligned to the skeleton and task."""
    blob = (task_md or "") + json.dumps(case or {}, ensure_ascii=False)
    lang = "zh" if len(re.findall(r"[\u4e00-\u9fff]", blob)) >= 6 else "en"

    from quality import expected_sections
    sections_tpl = []
    figs = (skeleton or {}).get("figures", [])
    for s in expected_sections(skeleton or {}):
        sid = s.get("sid", "")
        sec_figs = [
            f["fid"] for f in figs
            if f.get("section_sid") == sid or sid in (f.get("mentioned_in_sids") or [])
        ]
        sec_entry: dict[str, Any] = {
            "sid": sid,
            "_title_hint": s.get("title"),
            "_pages_hint": [s.get("page_start"), s.get("page_end")],
            "purpose": "",
            "link_to_previous": "",
            "method": "",
            "results": "",
            "conclusion": "",
            "limitations": "",
            "evidence": [],
        }
        if sec_figs:
            sec_entry["figures"] = sec_figs
        sections_tpl.append(sec_entry)

    answers_tpl = [
        {
            "qid": q["qid"],
            "question": q["question"],
            "answer": "",
            "evidence": [],
        }
        for q in summary.get("questions", [])
    ]

    custom_outputs: dict[str, Any] = {}
    for path in summary.get("output_contract_fields", []):
        top = path.split(".")[0]
        if top in AUTO_PROJECTED_KEYS:
            continue
        parts = path.split(".")
        cur = custom_outputs
        for p in parts[:-1]:
            if p not in cur or not isinstance(cur[p], dict):
                cur[p] = {}
            cur = cur[p]
        cur.setdefault(parts[-1], None)

    card_fields = (
        "research_question", "data", "method", "main_findings",
        "conclusion", "limitations", "scope_conditions", "open_questions",
    )
    return {
        "language": lang,
        "run_status": {
            "status": "partial",
            "reason": "Initial draft scaffold; fill all card fields, section notes, findings, knowledge points, and task answers.",
        },
        "paper_type": "mixed",
        "paper_card": {
            k: {"value": "", "source": "reported", "evidence": []} for k in card_fields
        },
        "_draft_field_guide": {
            "run_status": "Use success, partial, cannot_determine, or refused. Judge delivery against the requested task. A paper explicitly stating that it did not measure something is evidence for a complete limitation answer. Use partial for missing required material or unresolved deliverables.",
            "paper_card_source": "Use reported, not_reported, uncertain, or conflicting. If the source does not state its research question, use not_reported and leave value null.",
            "evidence": [{"anchor": "block ID", "quote": "exact excerpt from this block"}],
            "findings": "Each item needs statement, review (supported when checked), and evidence.",
            "quantities": "For each numeric finding AND each numeric answer, attach quantities directly to that item. Each quantity needs metric, value, unit and its own evidence. Use exact source row/column labels for tables. For a derived difference, enter the two source operands here and show the calculation only in prose, since a derived number is absent from the cited passage.",
            "knowledge_points": "Use a unique id and a searchable term for every item.",
        },
        **({"_table_quantity_guide": {
            "fields": {"source_row": "exact row label", "source_column": "exact column header"},
            "instruction": "Copy both fields onto each individual table quantity, alongside metric, value, unit and evidence. For a repeated row label, quote the complete intended row.",
            "headers": [table["rows"][0] for table in skeleton["tables"] if table.get("rows")],
        }} if (skeleton or {}).get("tables") else {}),
        "findings": [],
        "sections": sections_tpl,
        "knowledge_points": [],
        "answers": answers_tpl,
        "required_questions": summary.get("questions", []),
        "formula_checks": [],
        "claim_reviews": [],
        "source_discrepancies": [],
        "case_outputs": custom_outputs,
        "case_output_reasons": {},
        "uncertainty": [],
        "extraction_notes": list(summary.get("extraction_warnings") or []),
        "change_log": ["v0: scaffold generated by prepare.py"],
    }


def _emit_checkpoint(work_dir: str, out_dir: str, draft_data: dict, draft_name: str, case_path: str | None, task_path: str | None) -> int:
    draft_path = os.path.join(work_dir, draft_name)
    with open(draft_path, "w", encoding="utf-8") as f:
        json.dump(draft_data, f, ensure_ascii=False, indent=1)
    cmd = [
        sys.executable, "-B",
        os.path.join(HERE, "build_notes.py"),
        "--skeleton", os.path.join(work_dir, "skeleton.json"),
        "--draft", draft_path,
        "--out", out_dir,
    ]
    if case_path:
        cmd += ["--case-json", case_path]
    if task_path:
        cmd += ["--task-md", task_path]
    return subprocess.call(cmd, stdout=subprocess.DEVNULL)


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        try:
            sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--case", default=None)
    ap.add_argument("--work", default="/app/work")
    ap.add_argument("--pdf", default=None, help="override: use this source file (PDF, Markdown, JSON, XML, or TXT)")
    ap.add_argument("--max-pages", type=int, default=None)
    ap.add_argument("--force-ocr", action="store_true")
    ap.add_argument("--checkpoint", default=None, help="optional output dir to emit an early partial/refused result")
    a = ap.parse_args(argv)

    os.makedirs(a.work, exist_ok=True)
    case_path = find_case_file(a.case)
    case = read_json(case_path) if case_path else None
    task_path = find_task_file(case_path)
    task_md = open(task_path, encoding="utf-8-sig").read() if task_path else None

    if a.pdf:
        chosen = os.path.abspath(a.pdf)
        sources = {"primary": [chosen], "neutral": [], "supplementary": [], "all": [chosen]}
    else:
        sources = candidate_sources(case, case_path)
        chosen = sources["all"][0] if sources["all"] else None

    anomalies = []
    if not chosen:
        anomalies.append({
            "kind": "NO_SOURCE_FOUND",
            "detail": "No readable PDF or text/structured paper found in the case materials or input directory.",
        })

    req_fields, _ = contract_field_specs(case or {})
    pdf_only = [p for p in sources["all"] if p.lower().endswith(".pdf")]
    summary = {
        "case_id": case_id_from(case, task_md),
        "case_path": case_path,
        "case": case,
        "task_path": task_path,
        "task_excerpt": (task_md or "")[:2000] or None,
        "questions": questions_from(case, task_md),
        "output_contract_fields": req_fields,
        "source_candidates": sources["all"],
        "primary_candidates": sources["primary"],
        "supplementary_materials": sources["supplementary"],
        "chosen_source": chosen,
        "pdf_candidates": pdf_only,
        "chosen_pdf": chosen if (chosen and chosen.lower().endswith(".pdf")) else (pdf_only[0] if pdf_only else None),
        "anomalies": anomalies,
    }
    if len(sources["all"]) > 1:
        summary["note"] = (
            f"{len(sources['all'])} source files found; using {os.path.basename(chosen or '')}. "
            f"If another is the main paper, rerun with --pdf. Supplementary files can be extracted separately."
        )

    with open(os.path.join(a.work, "case_summary.json"), "w", encoding="utf-8") as f:
        json.dump(summary, f, ensure_ascii=False, indent=1)

    if not chosen:
        if a.checkpoint:
            _emit_checkpoint(
                a.work, a.checkpoint,
                {"run_status": {"status": "refused", "reason": "No readable source paper found in case materials."}},
                "refusal_draft.json", case_path, task_path,
            )
        print(json.dumps({"status": "refused", "reason": "no source found", "work": a.work, "anomalies": anomalies}, ensure_ascii=False, indent=1))
        return 2

    sub_env = dict(os.environ, PYTHONIOENCODING="utf-8")
    cmd = [sys.executable, "-B", os.path.join(HERE, "pdf_extract.py"), chosen, a.work]
    if a.max_pages:
        cmd += ["--max-pages", str(a.max_pages)]
    if a.force_ocr:
        cmd += ["--force-ocr"]
    rc = subprocess.call(cmd, stdout=subprocess.DEVNULL, env=sub_env)
    ext = os.path.join(a.work, "extract_report.json")
    rep = read_json(ext) if os.path.exists(ext) else {}

    skel_path = os.path.join(a.work, "skeleton.json")
    skel = read_json(skel_path) if os.path.exists(skel_path) else None
    if rep.get("warnings") or rep.get("anomalies"):
        summary["extraction_warnings"] = list(rep.get("warnings") or []) + [
            f"{an.get('kind')}: {an.get('detail')}" for an in (rep.get("anomalies") or [])
        ]
    tpl = None
    excluded_sids: list[str] = []
    if skel is not None:
        tpl = build_draft_template(skel, summary, case, task_md)
        with open(os.path.join(a.work, "questions.json"), "w", encoding="utf-8") as stream:
            json.dump(summary.get("questions", []), stream, ensure_ascii=False, indent=2)
        body_sids = {s["sid"] for s in (tpl.get("sections") or []) if isinstance(s, dict) and s.get("sid")}
        excluded_sids = [
            f"{s['sid']} ({'container' if s.get('is_container') else ('preamble' if s.get('sid') == 's0' else 'back-matter')})"
            for s in (skel.get("sections") or [])
            if s.get("sid") not in body_sids
        ]
        with open(os.path.join(a.work, "notes_draft.template.json"), "w", encoding="utf-8") as f:
            json.dump(tpl, f, ensure_ascii=False, indent=1)
        if a.checkpoint:
            _emit_checkpoint(a.work, a.checkpoint, tpl, "checkpoint_draft.json", case_path, task_path)
    elif a.checkpoint:
        reason = rep.get("reason") or "Source extraction failed or produced no usable text."
        _emit_checkpoint(
            a.work, a.checkpoint,
            {"run_status": {"status": "refused", "reason": reason}},
            "refusal_draft.json", case_path, task_path,
        )

    print(json.dumps({
        "status": rep.get("status", "unknown"),
        "chosen_source": chosen,
        "chosen_pdf": summary["chosen_pdf"],
        "work": a.work,
        "sections": rep.get("sections"),
        "sections_total": len(skel.get("sections") or []) if skel is not None else rep.get("sections"),
        "body_sections_expected": len(tpl.get("sections") or []) if tpl is not None else None,
        "excluded_sections": excluded_sids,
        "heading_method": rep.get("heading_method"),
        "backend": rep.get("backend"),
        "questions_found": len(summary["questions"]),
        "output_contract_fields": summary.get("output_contract_fields"),
        "template": os.path.join(a.work, "notes_draft.template.json") if skel is not None else None,
        "anomalies": rep.get("anomalies", []),
    }, ensure_ascii=False, indent=1))
    return rc


if __name__ == "__main__":
    sys.exit(main())
