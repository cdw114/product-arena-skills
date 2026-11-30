#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
run_case.py — entry point of the reference-management skill.

Reads the Harbor contract inputs (/input/case.json, /input/task.md, materials), detects what
the case asks for, runs the deterministic engines, and writes /app/output/result.json plus
editable artifacts. Also usable as a plain CLI on any manuscript + library pair.

    python run_case.py --input /input --out /app/output [--claim-matches claims.json]
    python run_case.py --manuscript m.md --library lib.bib --task "renumber+convert:gbt7714" --out out/

Exits 0 on success/partial (a result.json is always written), 2 on unrecoverable input error.
"""
from __future__ import annotations

import argparse
import datetime as _dt
import glob
import json
import os
import re
import shutil
import sys
import traceback

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import contract as C  # noqa: E402
import engines as E  # noqa: E402
import refmgr as R  # noqa: E402

ACTION_KEYS = {
    "insert": ["插入引用", "补引用", "补齐引用", "补入", "补全", "补充引用", "缺失引用", "添加引用", "加引用", "标注文献", "添加出处", "insert", "add citation", "需要来源"],
    "renumber": ["重排", "重编号", "重新编号", "更新编号", "顺序编号", "按出现顺序", "调整顺序", "调序", "同步文末", "删引", "renumber", "reorder"],
    "dedup": ["去重", "归并", "合并", "重复", "dedup", "duplicate", "merge"],
    "convert": ["转换", "转为", "导出", "规范化", "统一为", "改为", "格式化", "convert", "export", "format"],
    "verify": ["核验", "核对 doi", "检查 doi", "核对doi", "检查doi", "真实性", "编造", "假文献", "虚假", "幻觉", "元数据", "排查", "查证", "verify", "crossref", "fabricat", "metadata"],
    "check": ["编号一致性", "核对编号", "检查编号", "检查引用", "核对文末", "漏引", "多余文献", "check numbering"],
    "consistency": ["逐句", "论断", "引用内容", "引文匹配", "是否支持", "归属", "claim", "attribution", "mismatch"],
}
CONVERSION_FORMATS = {
    "gbt": "gbt7714", "gbt7714": "gbt7714", "gbt77142015": "gbt7714",
    "apa": "apa7", "apa7": "apa7", "apa7th": "apa7",
    "bibtex": "bibtex", "bib": "bibtex",
    "ris": "ris",
    "json": "json",
}
_NEGATION_HEAD = re.compile(r"^\s*(?:不要|无需|不用|不必|不做|不需要|不进行|请勿|切勿|不得|禁止|严禁|避免|不可|do not\b|don't\b|without\b|never\b|must not\b|avoid\b)", re.I)
_NEGATION_SPLIT = re.compile(r"(?:不要|无需|不用|不必|不做|不需要|不进行|请勿|切勿|不得|禁止|严禁|避免|不可|而非|而不是|do not\b|don't\b|without\b|not to\b|never\b|must not\b|avoid\b)", re.I)
_CONVERT_NEGATED = re.compile(
    r"(?:不要|无需|不用|不必|不做|不需要|不进行|请勿|切勿|不得|禁止|避免|do not|don't|without)[^,，。;；\n]{0,12}(?:格式转换|转换格式|改动格式|改写格式|format\s+conver)",
    re.I,
)


def now() -> str:
    return _dt.datetime.now().astimezone().isoformat(timespec="seconds")


def _norm_path(p: Optional[str]) -> Optional[str]:
    return p.replace("\\", "/") if isinstance(p, str) else p


def _peek(p: str, n: int = 4000) -> str:
    try:
        low = p.lower()
        if low.endswith(".docx"):
            return R.docx_to_text(p)[:n]
        if low.endswith(".pdf"):
            txt, _ = R.pdf_to_text(p)
            return txt[:n]
        with open(p, encoding="utf-8-sig", errors="replace") as fh:
            return fh.read(n)
    except Exception:
        return ""


def _manuscript_score(path: str, txt: str) -> int:
    b = os.path.basename(path).lower()
    score = 0
    if re.search(r"^(?:manuscript|draft|paper|稿件|正文)\.", b):
        score += 100
    if re.search(r"(?:readme|notes|task|evidence|example|source_paper|instruction|说明)", b):
        score -= 50
    if re.search(r"参考文献|references|bibliography|\\begin\{document\}", txt, re.I):
        score += 30
    cites = len(re.findall(r"\[\d{1,3}\]|\\cite\{|\b(?:1[5-9]|20)\d{2}[a-z]?\)", txt))
    score += min(cites, 20)
    return score


def find_inputs(inp: str) -> dict:
    """Discover case.json / task.md / manuscript / library / supporting files under `inp`."""
    files = sorted(p for p in glob.glob(os.path.join(inp, "**", "*"), recursive=True) if os.path.isfile(p))
    f = {"case": None, "task": None, "manuscripts": [], "libraries": [], "others": []}
    manuscript_cands = []
    for p in files:
        b = os.path.basename(p).lower()
        ext = b.rsplit(".", 1)[-1] if "." in b else ""
        if b in ("case.json", "case.yml", "case.yaml"):
            f["case"] = p
        elif b in ("task.md", "task.txt", "task.json", "instructions.md", "说明.md"):
            f["task"] = p
        elif ext in ("bib", "ris", "enw", "csv"):
            f["libraries"].append(p)
        elif ext == "json":
            try:
                d = json.load(open(p, encoding="utf-8-sig"))
            except Exception:
                f["others"].append(p)
                continue
            if isinstance(d, dict) and any(k in d for k in ("output_contract", "materials", "case_id")):
                f["case"] = f["case"] or p
            elif isinstance(d, (list, dict)) and any(k in json.dumps(d)[:4000] for k in ('"title"', '"doi"', '"author"', '"authors"')):
                f["libraries"].append(p)
            else:
                f["others"].append(p)
        elif ext in ("md", "txt", "docx", "tex", "latex", "pdf"):
            txt = _peek(p)
            if ext in ("md", "txt") and (
                re.search(r"@\w+\s*[{(]|^TY  - ", txt, re.M)
                or (
                    re.search(r"^(?:Title|题名|篇名)\s*[:：]", txt, re.M | re.I)
                    and re.search(r"^(?:Author|作者|Source|来源|刊名|Journal|Published|出版年)\s*[:：]", txt, re.M | re.I)
                )
            ):
                f["libraries"].append(p)
            elif ext == "pdf":
                # Binary PDF cannot be reliably sniffed via _peek(); register as a manuscript candidate unless clearly supplemental
                is_supp = bool(re.search(r"supplement|appendix|table|figure|chart|附录|补充材料|图表", b))
                score = (-10 if is_supp else 15) + (30 if re.search(r"^(?:manuscript|draft|paper|稿件)\.", b) else 0)
                manuscript_cands.append((score, p))
            elif (ext in ("tex", "latex", "docx")
                  or re.search(r"^(?:manuscript|draft|paper|稿件)\.", b)
                  or re.search(r"参考文献|references|bibliography|\\begin\{document\}", txt, re.I)
                  or len(re.findall(r"\[\d{1,3}\]|\\cite\{", txt)) >= 2):
                manuscript_cands.append((_manuscript_score(p, txt), p))
            elif f["task"] is None and ext in ("md", "txt") and re.search(r"任务|要求|task|请|需要", txt):
                f["task"] = p
            else:
                f["others"].append(p)
        else:
            f["others"].append(p)
    manuscript_cands.sort(key=lambda x: (-x[0], x[1]))
    f["manuscripts"] = [p for _, p in manuscript_cands]
    return f


def _resolve_case_path(val, base_dirs: list) -> str | None:
    if isinstance(val, dict):
        val = val.get("path") or val.get("file") or val.get("name")
    if not isinstance(val, str) or not val.strip() or "\n" in val:
        return None
    if os.path.isabs(val) and os.path.isfile(val):
        return val
    for bd in base_dirs:
        if not bd:
            continue
        for sub in (val, os.path.join("materials", val), os.path.join("input", val)):
            cand = os.path.join(bd, sub)
            if os.path.isfile(cand):
                return cand
    return None


def detect_actions(task_text: str) -> list:
    t = task_text.lower().strip()
    tokens = [tok for tok in re.split(r"[+,;\s]+", t) if tok]
    if t and all(token.split(":", 1)[0] in ACTION_KEYS for token in tokens):
        return list(dict.fromkeys(tokens))
    if not t:
        return ["renumber", "dedup", "consistency"]
    clauses = re.split(r"[,，。;；\n]", t)
    positive_parts = []
    for c in clauses:
        if not c.strip() or _NEGATION_HEAD.match(c):
            continue
        head = _NEGATION_SPLIT.split(c, 1)[0].strip()
        if head:
            positive_parts.append(head)
    positive = " ".join(positive_parts)
    actions = [a for a, keys in ACTION_KEYS.items() if any(k in positive for k in keys)]
    if "一致性" in positive and "consistency" not in actions and "check" not in actions:
        actions.append("check")
    if not actions and re.search(r"apa|gb/t|gbt|7714|bibtex|ris", positive):
        actions.append("convert")
    return actions


def detect_style(task_text: str, ms: R.Manuscript) -> tuple:
    t = task_text.lower()
    # Directional target specification takes precedence over source style mentions ("把 APA 转为 GB/T 7714")
    target_spans = re.findall(
        r"(?:转换为|转为|统一为|改为|格式化为|输出为|目标格式[为是:：]?|convert\s+to|format\s+(?:as|in)|style\s*[:=])\s*([^\n，。,;；]+)",
        t,
    )
    search_pool = " ".join(target_spans) if target_spans else re.sub(
        r"(?:从|原格式为|由|from)\s*(?:apa7?|gb/t\s*7714|gbt\s*7714|ieee|vancouver|著者[-—]?出版年|顺序编码)",
        " ",
        t,
    )
    if re.search(r"apa|著者[-—]?出版年|author[- ]year", search_pool):
        return "author-year", "apa7"
    if re.search(r"gb/t|gbt|7714|国标|顺序编码", search_pool):
        return "numeric", "gbt"
    if re.search(r"ieee|vancouver", search_pool):
        return "numeric", "ieee"
    if ms.marker_style in ("author-year", "author-year-narrative"):
        return "author-year", "apa7"
    return "numeric", "bracket"


def conversion_formats(actions: list, task_text: str, label_fmt: str) -> list:
    fmts = []
    for a in actions:
        if a.startswith("convert:"):
            raw = a.split(":", 1)[1]
            name = re.sub(r"[^a-z0-9]", "", raw.lower())
            if name not in CONVERSION_FORMATS:
                raise ValueError(f"unsupported conversion format: {raw}")
            fmt = CONVERSION_FORMATS[name]
            if fmt not in fmts:
                fmts.append(fmt)
    if fmts:
        return fmts
    # Scan task_text for mentioned target formats
    t = task_text.lower()
    target_region = " ".join(re.findall(
        r"(?:转换为|转为|导出(?:为)?|统一为|改为|格式化为|convert\s+to|export\s+(?:as|to)|format\s+(?:as|in))\s*([^\n。；;]+)",
        t,
    )) or t
    for pat, fmt in (
        (r"gb/t|gbt|7714|国标", "gbt7714"),
        (r"\bapa7?\b", "apa7"),
        (r"\bbibtex\b|\.bib\b", "bibtex"),
        (r"\bris\b|\.ris\b", "ris"),
        (r"\bjson\b", "json"),
    ):
        if re.search(pat, target_region) and fmt not in fmts:
            fmts.append(fmt)
    if fmts:
        return fmts
    return ["apa7" if label_fmt == "apa7" else "gbt7714"]


def apply_insertions(ms: R.Manuscript, ins: list) -> tuple:
    """Place \\cite{key} placeholders. Returns (new_text, applied_records, skipped_records)."""
    text = ms.text
    ref_start, ref_end = ms.ref_section_range
    applied = []
    skipped = []
    pending = []
    fn_counter = 0
    for k, j in enumerate(ins):
        sent = (j.get("sentence") or "").strip()
        if not sent:
            skipped.append({"index": k, "sentence": sent, "reason": "empty_sentence"})
            continue
        matches = [m for m in re.finditer(re.escape(sent), text)
                   if not (ref_end > ref_start and m.start() < ref_end and m.end() > ref_start)]
        if not matches and " " in sent:
            ws_pat = re.sub(r"\\\s+", r"\\s+", re.escape(re.sub(r"\s+", " ", sent)))
            matches = [m for m in re.finditer(ws_pat, text)
                       if not (ref_end > ref_start and m.start() < ref_end and m.end() > ref_start)]
        paragraph = j.get("paragraph")
        if isinstance(paragraph, int):
            matches = [m for m in matches if text.count("\n\n", 0, m.start()) + 1 == paragraph]
        if len(matches) == 0:
            skipped.append({"index": k, "sentence": sent, "reason": "no_match"})
            continue
        if len(matches) > 1:
            skipped.append({"index": k, "sentence": sent, "reason": "ambiguous_match", "count": len(matches)})
            continue
        keys = [str(rk).strip() for rk in (j.get("ref_keys") or []) if str(rk).strip()]
        if not keys:
            skipped.append({"index": k, "sentence": sent, "reason": "no_ref_keys"})
            continue
        sent_end = matches[0].end()
        matched_str = matches[0].group(0)
        anchor = (j.get("anchor") or "sentence-end").lower()
        form = (j.get("form") or "numeric").lower()
        if form == "footnote":
            fn_counter += 1
            fid = fn_counter
            marker, pos = f"[^fn{fid}]", sent_end
            body = f"[^fn{fid}]: {j.get('footnote_text') or ('; '.join(keys))}"
            para_end = text.find("\n\n", pos)
            para_end = len(text) if para_end == -1 else para_end
            pending.append((pos, k, marker, body, para_end, j, sent))
        else:
            pos = sent_end - 1 if (anchor == "sentence-end" and matched_str[-1] in (".", "。", "!", "！", "?", "？", ";", "；")) else sent_end
            marker = "\\cite{" + ",".join(keys) + "}"
            pending.append((pos, k, marker, "", -1, j, sent))

    # Group footnotes by original paragraph end, apply all edits cleanly from back to front
    footnote_bodies: dict[int, list[tuple[int, str]]] = {}
    for pos, k, marker, body, para_end, j, sent in pending:
        if body:
            footnote_bodies.setdefault(para_end, []).append((k, body))

    # Build combined list of text insertions (pos, order_tie, text_to_insert)
    edit_ops = []
    for pos, k, marker, body, para_end, j, sent in pending:
        edit_ops.append((pos, 0, marker))
    for pe, bodies in footnote_bodies.items():
        bodies.sort(key=lambda x: x[0])
        edit_ops.append((pe, 1, "\n\n" + "\n".join(b for _, b in bodies)))

    edit_ops.sort(key=lambda x: (-x[0], -x[1]))
    for pos, _, ins_txt in edit_ops:
        text = text[:pos] + ins_txt + text[pos:]

    for pos, k, marker, body, para_end, j, sent in sorted(pending, key=lambda x: x[0]):
        applied.append({"sentence": sent, "anchor": j.get("anchor"), "ref_keys": j.get("ref_keys"),
                        "form": j.get("form"), "why": j.get("why"), "confidence": j.get("confidence"),
                        "placeholder": marker, "position": pos})
    return text, applied, skipped


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--input", help="case input dir (Harbor: /input)")
    ap.add_argument("--manuscript")
    ap.add_argument("--library", action="append", default=[])
    ap.add_argument("--task", default=None, help="task text OR action list like renumber+convert:gbt7714")
    ap.add_argument("--claim-matches", help="JSON judgments with cid, ref_id, verdict, claim_focus, evidence and basis")
    ap.add_argument("--insertions", help="JSON [{paragraph,sentence,anchor,ref_keys,form,why,confidence}] from the LLM insertion step")
    ap.add_argument("--translations", help="JSON list of [zh_title, en_title] pairs for cross-language dedup")
    ap.add_argument("--output-plan", help="JSON overrides for custom case.json output_contract fields")
    ap.add_argument("--online", action="store_true", help="allow DOI lookup via api.crossref.org")
    ap.add_argument("--out", default=None)
    ap.add_argument("--work", default=None)
    a = ap.parse_args(argv)
    out = a.out or os.environ.get("OUTPUT_DIR") or "/app/output"
    try:
        return run_case(a, out)
    except Exception as ex:
        _write(os.path.join(out, "result.json"), {"status": "failed", "status_reason": str(ex), "case_id": "unknown"})
        traceback.print_exc()
        return 2


def run_case(a, out):
    work = a.work or os.environ.get("WORK_DIR") or ("/app/work" if os.path.isdir("/app") else os.path.join(out, "..", "work"))
    os.makedirs(out, exist_ok=True)
    os.makedirs(work, exist_ok=True)
    log = []

    def L(msg):
        log.append(f"[{now()}] {msg}")
        print(msg, file=sys.stderr)

    # ---------------- locate inputs
    case = {}
    task_text = ""
    man_path, lib_paths = None, []
    supporting_paths = []
    inline_manuscript_text = None
    try:
        discovered = {"case": None, "task": None, "manuscripts": [], "libraries": [], "others": []}
        if a.input:
            discovered = find_inputs(a.input)
            if discovered["case"]:
                case = read_json(discovered["case"])
                L(f"case.json: {discovered['case']}")
            if discovered["task"]:
                task_text = _peek(discovered["task"], 100000)
                L(f"task: {discovered['task']}")
            man_path = discovered["manuscripts"][0] if discovered["manuscripts"] else None
            lib_paths = list(discovered["libraries"])
            supporting_paths = [p for p in discovered["manuscripts"][1:] + discovered["others"]
                                if p not in (discovered["case"], discovered["task"])]

        # Honour explicit declarations in case.json when present
        if isinstance(case, dict) and case:
            base_dirs = [os.path.dirname(discovered["case"]) if discovered["case"] else None, a.input]
            for mk in ("manuscript", "draft", "source", "input_file"):
                if mk in case and case[mk]:
                    resolved_m = _resolve_case_path(case[mk], base_dirs)
                    if resolved_m:
                        man_path = resolved_m
                        break
            if not man_path:
                for tk in ("text", "manuscript_text", "source_text"):
                    if isinstance(case.get(tk), str) and case[tk].strip():
                        inline_manuscript_text = case[tk]
                        break
            explicit_libs = []
            for lk in ("library", "libraries", "bibliography", "references"):
                val = case.get(lk)
                if not val:
                    continue
                vals = val if isinstance(val, list) else [val]
                for item in vals:
                    resolved_l = _resolve_case_path(item, base_dirs)
                    if resolved_l and resolved_l not in explicit_libs:
                        explicit_libs.append(resolved_l)
            if explicit_libs:
                lib_paths = explicit_libs
            mats = case.get("materials") or case.get("files")
            if isinstance(mats, list):
                for m_item in mats:
                    rp = _resolve_case_path(m_item, base_dirs)
                    if rp and rp != man_path and rp not in lib_paths and rp not in supporting_paths:
                        ext = rp.lower().rsplit(".", 1)[-1] if "." in rp else ""
                        if ext in ("bib", "ris", "enw", "csv"):
                            lib_paths.append(rp)
                        else:
                            supporting_paths.append(rp)

        if a.manuscript:
            man_path = a.manuscript
        if a.library:
            lib_paths = list(a.library)
        if not task_text and isinstance(case, dict):
            task_text = "\n".join(str(case.get(k, "")) for k in ("task", "instruction", "prompt", "description") if case.get(k))
        if isinstance(case, dict) and case.get("style") and not re.search(r"apa|gb/t|gbt|7714|ieee|vancouver", task_text, re.I):
            task_text = (task_text + f"\nstyle: {case['style']}").strip()
        task_text = (a.task or task_text).strip()
        actions = detect_actions(task_text)
        selected = {action.split(":", 1)[0] for action in actions}
        if a.task is None:
            if a.insertions and "insert" not in selected:
                selected.add("insert")
                actions.append("insert")
            if a.translations and "dedup" not in selected:
                selected.add("dedup")
                actions.append("dedup")
        if not selected:
            raise ValueError("no action recognized; use --task insert|renumber|dedup|convert|verify|check|consistency")
        if not man_path and inline_manuscript_text is None and (not lib_paths or selected & {"insert", "renumber", "check", "consistency"}):
            extra_hint = f"; unclassified files: {[os.path.basename(x) for x in others]}" if others else ""
            raise FileNotFoundError(f"no manuscript (.md/.txt/.tex/.docx/.pdf) found for the requested action{extra_hint}")
        if not lib_paths:
            L("WARN: no library file found; building library from the manuscript's own reference list")
    except Exception as ex:
        L(f"input error: {ex}")
        _write(os.path.join(out, "result.json"), {
            "case_id": case.get("case_id", case.get("id", "unknown")) if isinstance(case, dict) else "unknown",
            "status": "failed",
            "status_reason": f"input error: {ex}",
            "log": log,
        })
        return 2

    # ---------------- parse manuscript
    text = ""
    if inline_manuscript_text is not None and not man_path:
        text = inline_manuscript_text
    elif man_path:
        low_m = man_path.lower()
        if low_m.endswith(".docx"):
            text = R.docx_to_text(man_path)
        elif low_m.endswith(".pdf"):
            text, pdf_engine = R.pdf_to_text(man_path)
            if not text.strip():
                _write(os.path.join(out, "result.json"), {
                    "case_id": case.get("case_id", case.get("id", "unknown")),
                    "status": "failed",
                    "status_reason": f"PDF manuscript extraction failed: {pdf_engine}",
                    "log": log,
                })
                return 2
            ext_dir = os.path.join(work, "extracted")
            os.makedirs(ext_dir, exist_ok=True)
            _write(os.path.join(ext_dir, os.path.basename(man_path) + ".txt"), text)
            L(f"extracted PDF manuscript via {pdf_engine}")
        else:
            text = R.read_text(man_path)
    original_text = text
    ms = R.parse_manuscript(text, man_path or "")

    # Extract readable supporting materials into work/supporting_materials.json for model review
    supporting_info = []
    for sp in supporting_paths:
        if sp == man_path or sp in lib_paths:
            continue
        low_s = sp.lower()
        if low_s.endswith((".md", ".txt", ".tex", ".docx", ".pdf")):
            stxt = _peek(sp, 20000)
            supporting_info.append({"path": _norm_path(sp), "chars": len(stxt), "excerpt": stxt})
    if supporting_info:
        _write(os.path.join(work, "supporting_materials.json"), supporting_info)

    insertions_applied = []
    insertions_skipped = []
    insertion_count = None
    if "insert" in selected and a.insertions:
        try:
            ins = read_json(a.insertions)
            text, insertions_applied, insertions_skipped = apply_insertions(ms, ins)
            ms = R.parse_manuscript(text, man_path or "")
            insertion_count = len(ins)
            L(f"insertions: {len(insertions_applied)} placed, {len(insertions_skipped)} skipped")
        except Exception as ex:
            L(f"insertions unreadable: {ex}")
    L(f"manuscript: {len(text)} chars, sections={len(ms.sections)}, citations={len(ms.citations)}, style={ms.marker_style}")

    lib_paths = sorted(dict.fromkeys(lib_paths), key=lambda p: (os.path.basename(p).lower(), _norm_path(p).lower()))
    lib_entries, lib_sources = [], []
    for p in lib_paths:
        ents, fmt = R.parse_library_file(p)
        L(f"library {p}: {len(ents)} entries ({fmt})")
        for e in ents:
            e.source_file = os.path.basename(p)
        lib_entries += ents
        lib_sources.append({"path": _norm_path(p), "format": fmt, "n": len(ents)})
    if not lib_entries and (man_path or inline_manuscript_text is not None):
        src_name = (os.path.basename(man_path) if man_path else "inline") + "#reflist"
        for it in ms.ref_list_items:
            e = R.parse_free_ref_line(
                it["text"],
                source_file=src_name,
                reflist_n=it["n"],
                source_key=it.get("latex_key") or f"n{it['n']}",
            )
            lib_entries.append(e)
        lib_sources.append({"path": _norm_path((man_path or "inline") + "#reflist"), "format": "fallback-reflist", "n": len(lib_entries)})

    lib = R.Library(lib_entries)
    for i, e in enumerate(lib.entries, 1):
        if not e.ref_id:
            e.ref_id = f"R{i:03d}"

    style, label_fmt = detect_style(task_text, ms)
    export_formats = conversion_formats(actions, task_text, label_fmt) if "convert" in selected else []
    if export_formats:
        if export_formats[0] == "apa7":
            style, label_fmt = "author-year", "apa7"
        elif export_formats[0] == "gbt7714":
            style, label_fmt = "numeric", "gbt"
    L(f"actions={actions} style={style}/{label_fmt} exports={export_formats}")

    case_id = (case.get("case_id") or case.get("id") or os.path.basename(os.path.dirname(man_path or "")) or "unknown") if isinstance(case, dict) else "unknown"
    sources_record = {
        "manuscript": _norm_path(man_path),
        "libraries": lib_sources,
        "supporting_materials": [s["path"] for s in supporting_info],
    }
    result = {
        "case_id": case_id,
        "generated_at": now(),
        "status": "partial",
        "inputs": {"manuscript": _norm_path(man_path), "libraries": lib_sources, "task_excerpt": task_text[:800]},
        "sources": sources_record,
        "actions": actions,
        "target_style": {"citation": style, "label": label_fmt},
        "stats": {"citations": len(ms.citations), "library_in": len(lib.entries)},
        "log": log,
    }
    artifacts, review, changes, reasons = {}, [], [], []
    work_artifacts = {}
    rewrite = bool(selected & {"insert", "renumber"})
    if rewrite or "dedup" in selected:
        snapshots = os.path.join(work, "snapshots")
        os.makedirs(snapshots, exist_ok=True)
        if man_path:
            shutil.copy(man_path, os.path.join(snapshots, "manuscript." + man_path.rsplit(".", 1)[-1]))
        elif inline_manuscript_text is not None:
            _write(os.path.join(snapshots, "manuscript.txt"), inline_manuscript_text)
        for p in lib_paths:
            shutil.copy(p, os.path.join(snapshots, os.path.basename(p)))
        snap_rel = _norm_path(os.path.relpath(snapshots, out))
        work_artifacts["snapshots"] = _norm_path(snapshots)
        if not snap_rel.startswith(".."):
            artifacts["snapshots"] = snap_rel

    def save(key, name, value):
        _write(os.path.join(out, name), value)
        artifacts[key] = name

    _write(os.path.join(out, "result.json"), {**result, "status_reason": "pipeline started; saved early"})

    source_lib = lib
    remap = {}
    merge_log = []
    if "dedup" in selected:
        translations = read_json(a.translations) if a.translations else None
        dd = E.dedupe(lib, translations)
        lib = dd["library"]
        remap = {old: e.ref_id for e in lib.entries for old in e.merged_from}
        merge_log = dd["merge_log"]
        result["dedup"] = {"stats": dd["stats"], "merge_log": merge_log, "needs_review": dd["reviews"],
                           "version_links": dd["version_links"]}
        result["stats"].update(merged=dd["stats"]["merged"], review_pairs=len(dd["reviews"]))
        review.extend({"kind": "dedup_review", **pair} for pair in dd["reviews"])
        if dd["reviews"]:
            reasons.append("deduplication candidates need review")
        changes.append({"step": "dedup", "what": dd["stats"]})
        L(f"dedup: {dd['stats']}; version links: {len(dd['version_links'])}")

    if selected & {"insert", "renumber", "check", "consistency", "verify"}:
        n_next = len(source_lib.entries) + 1
        src_name = (os.path.basename(man_path) if man_path else "inline") + "#reflist"
        for item in ms.ref_list_items:
            number = str(item["n"])
            if any(e.extra.get("reflist_n") == number for e in source_lib.entries):
                continue
            if item.get("latex_key") and (source_lib.by_key(item["latex_key"]) or lib.by_key(item["latex_key"])):
                continue
            if (R._match_ref_text_to_library(item["text"], source_lib)
                    or R._match_ref_text_to_library(item["text"], lib)):
                continue
            raw = item["text"]
            entry = R.parse_free_ref_line(
                raw,
                source_file=src_name,
                reflist_n=item["n"],
                source_key=item.get("latex_key") or f"n{number}",
            )
            entry.ref_id = f"U{n_next:03d}"
            entry.verification = {"status": "no_library_match", "fabrication_risk": "high"}
            source_lib.entries.append(entry)
            if lib is not source_lib:
                lib.entries.append(entry)
            n_next += 1
            L(f"reflist item [{number}] has no library match → {entry.ref_id} (flagged)")

    R.resolve_citations(ms, source_lib, canonical=lib if lib is not source_lib else None)
    original_refs = {c.cid: list(c.resolved) for c in ms.citations}
    for c in ms.citations:
        c.resolved = list(dict.fromkeys(remap.get(rid, rid) for rid in c.resolved))
    n_res = sum(len(c.resolved) for c in ms.citations)
    n_unres = sum(len(c.unresolved) for c in ms.citations)
    L(f"resolved {n_res} refs, unresolved {n_unres}")
    if "dedup" in selected:
        save("library_canonical", "library_canonical.json", lib.to_json())
    result["stats"]["library_out"] = len(lib.entries)

    if "insert" in selected:
        result["insertions"] = insertions_applied
        if insertions_skipped:
            result["skipped_insertions"] = insertions_skipped
        if insertion_count is None or len(insertions_applied) < insertion_count:
            reasons.append("citation insertion decisions are missing or anchors could not be located")

    if not lib.entries:
        reasons.append("no reference entries could be parsed from libraries or manuscript reference list")

    preserve_format = "convert" not in selected
    inserted_ph = {rec.get("placeholder", "") for rec in insertions_applied if rec.get("placeholder")}
    rn = None
    can_publish = True
    if rewrite or selected & {"check", "consistency"}:
        rn = E.renumber(ms, lib, style, label_fmt, preserve_format=preserve_format) if rewrite else E.citation_order(ms, lib)
        cons = E.consistency_check(ms, lib, rn, inserted_placeholders=inserted_ph)
        result["consistency"] = cons
        if rewrite:
            result["renumber"] = {key: rn[key] for key in ("order", "numbering", "edits", "uncited", "unresolved")}
            result["fidelity"] = E.fidelity_check(ms, rn["new_text"])
            if not result["fidelity"]["passed"]:
                reasons.append("noncitation text changed during revision")
            can_publish = result["fidelity"]["passed"] and not rn["unresolved"] and (style != "numeric" or E.check_numbered_output(ms, rn))
            if not can_publish and not rn["unresolved"]:
                cons["issues"].append({"kind": "rendered_numbering_mismatch", "severity": "error"})
                reasons.append("rendered citation markers and bibliography failed the read-back check")
        if rn["unresolved"]:
            reasons.append("unresolved citations need review")
        if any(issue["kind"] == "no_citations_detected" for issue in cons["issues"]):
            reasons.append("no in-text citations detected despite populated reference list")
        if any(issue["kind"] in ("duplicate_reference_number", "numbering_not_first_appearance")
               for issue in cons["issues"]):
            reasons.append("the original reference numbering needs review")
        if rewrite or "check" in selected:
            unmatched = [e.ref_id for e in lib.entries if e.verification.get("status") == "no_library_match"]
            if unmatched:
                reasons.append("manuscript entries without a confirmed library match need review")
                review.extend({"kind": "not_in_library", "ref_id": rid} for rid in unmatched)
        review.extend(cons["issues"])
        result["stats"].update(uncited=len(rn["uncited"]), unresolved=len(rn["unresolved"]),
                               consistency_issues=len(cons["issues"]))
        save("citation_map", "citation_map.json",
             [{**c.__dict__, "original_ref_ids": original_refs[c.cid]} for c in ms.citations])

    if rewrite and can_publish:
        ext = man_path.rsplit(".", 1)[-1].lower() if man_path and "." in man_path else "md"
        out_ext = "md" if ext in ("docx", "pdf") else ext
        save("manuscript_revised", f"manuscript_revised.{out_ext}", rn["new_text"])
        result["stats"]["edits"] = len(rn["edits"])
        changes.append({"step": "renumber", "what": {"edits": len(rn["edits"]), "entries": len(rn["order"])}})

    if rewrite or "dedup" in selected:
        change_details = {"merges": merge_log}
        if rewrite and can_publish:
            change_details.update(diff=R.diff_summary(original_text, rn["new_text"]), marker_edits=rn["edits"])
        save("changes", "changes.json", change_details)

    if rewrite and can_publish and lib.entries and not (ms.format == "tex" and preserve_format and _CONVERT_NEGATED.search(task_text)):
        bib = rn["bibliography"]
        save("reference_list", f"references_{bib['style']}.txt", bib["full_text"])

    if export_formats:
        conv_list = []
        pub_style = rn["bibliography"]["style"] if (rewrite and can_publish and "reference_list" in artifacts) else None
        for idx_fmt, exp_fmt in enumerate(export_formats):
            if not lib.entries:
                conv_list.append({"style": exp_fmt, "items": [], "field_report": [], "status": "empty_library"})
                continue
            if rewrite and exp_fmt == (rn["bibliography"]["style"] if rn else None):
                conv = rn["bibliography"] if can_publish else None
            else:
                conv = E.convert(lib, exp_fmt, numbering=rn["numbering"] if (rewrite and exp_fmt == "gbt7714") else None)
            if conv:
                conv_obj = {key: conv[key] for key in ("style", "items", "field_report")}
                conv_list.append(conv_obj)
                suffix = {"bibtex": "bib", "ris": "ris", "json": "json"}.get(exp_fmt, "txt")
                if "reference_list" not in artifacts:
                    key = "reference_list"
                elif suffix != "txt" and "library_export" not in artifacts:
                    key = "library_export"
                else:
                    key = None if exp_fmt == pub_style else f"export_{exp_fmt}"
                if key and key not in artifacts:
                    save(key, f"references_{exp_fmt}.{suffix}", conv["full_text"])
                changes.append({"step": "convert", "what": exp_fmt})
            else:
                conv_list.append({"style": exp_fmt, "items": [], "field_report": [], "status": "blocked"})
        result["conversion"] = conv_list[0]
        if len(conv_list) > 1:
            result["conversions"] = conv_list

    if "verify" in selected:
        dois = sorted({R.normalise_doi(e.doi) for e in lib.entries if E.DOI_RE.fullmatch(R.normalise_doi(e.doi))})
        crossref = E.fetch_crossref(dois) if a.online else {}
        remote = {e.ref_id: crossref[R.normalise_doi(e.doi)] for e in lib.entries if R.normalise_doi(e.doi) in crossref}
        doi_only = "verify:doi" in actions or bool(re.search(r"(?:仅|只)(?:需)?(?:核验|核对|检查)\s*doi\b", task_text, re.I))
        report = E.verify_entries(lib, remote, offline=not a.online, doi_only=doi_only)
        result["verification"] = report
        result["stats"]["verify_errors"] = report["summary"]["errors"]
        if report["summary"]["errors"] or report["summary"]["mismatch"]:
            reasons.append("metadata verification found issues")
        if a.online and set(dois) - crossref.keys():
            reasons.append("some DOI lookups returned no usable Crossref metadata")
        changes.append({"step": "verify", "what": report["summary"]})
        L(f"verify: {report['summary']}")

    if "consistency" in selected:
        raw_judgments = []
        judgments = {}
        matched_judgment_indices = set()
        if a.claim_matches:
            try:
                raw_judgments = read_json(a.claim_matches)
                for idx_j, j in enumerate(raw_judgments):
                    judgments[(j["cid"], j.get("ref_id"))] = (idx_j, j)
            except (OSError, ValueError, TypeError, KeyError) as ex:
                L(f"claim-matches unreadable: {ex}")
                reasons.append("claim judgments could not be read")

        pairs = []
        for p in E.claim_citation_pairs(ms, lib):
            hit = judgments.get((p["cid"], p["ref_id"]))
            if hit is not None:
                idx_j, j = hit
                matched_judgment_indices.add(idx_j)
            else:
                # Fallback when insertions shifted subsequent cid numbers: match by (claim_focus, ref_id)
                j = {}
                clean_claim = E._strip_cite_markers(p["claim"])
                for idx_j, cand in enumerate(raw_judgments):
                    if idx_j in matched_judgment_indices:
                        continue
                    if cand.get("ref_id") != p["ref_id"]:
                        continue
                    cf = (cand.get("claim_focus") or "").strip()
                    if cf and (cf in p["claim"] or E._strip_cite_markers(cf) in clean_claim):
                        j = cand
                        matched_judgment_indices.add(idx_j)
                        break
            pairs.append(E.assess_claim(p, j, lib.get(p["ref_id"]) if p.get("ref_id") else None))

        unmatched_judgments = [
            {"cid": j.get("cid"), "ref_id": j.get("ref_id"), "claim_focus": j.get("claim_focus", "")}
            for idx_j, j in enumerate(raw_judgments) if idx_j not in matched_judgment_indices
        ]
        counts = {key: sum(p["verdict"] == verdict for p in pairs) for key, verdict in
                  (("pending", "pending"), ("supported", "supports"), ("mismatch", "mismatch"),
                   ("insufficient_evidence", "insufficient"), ("not_in_library", "not_in_library"))}
        result["claim_citation"] = {"pairs": pairs, **counts}
        if unmatched_judgments:
            result["claim_citation"]["unmatched_judgments"] = unmatched_judgments
            reasons.append("some claim judgments did not match current citation IDs")
        result["stats"].update(claim_pairs=len(pairs), claim_pending=counts["pending"])
        if counts["pending"]:
            reasons.append("claim judgments pending")
        if counts["mismatch"] or counts["insufficient_evidence"] or counts["not_in_library"]:
            reasons.append("some claims need source review")
        review.extend({"kind": "claim_review", "cid": p["cid"], "ref_id": p["ref_id"], "claim": p["claim"],
                       "verdict": p["verdict"], "why": p["basis"]} for p in pairs
                      if p["verdict"] in ("mismatch", "insufficient", "not_in_library"))

    result.update(
        status="partial" if reasons else "success",
        status_reason="; ".join(reasons) or "all requested actions completed",
        human_review=review,
        uncertainty=review,
        uncertainties=review,
        change_log=changes,
        artifacts=artifacts,
        work_artifacts=work_artifacts,
        environment={"python": sys.version.split()[0], "refmgr": R.__version__, "dependencies": "stdlib only",
                     "online": bool(a.online and "verify" in selected)},
    )

    plan_overrides = read_json(a.output_plan) if getattr(a, "output_plan", None) else None
    contract_check = C.resolve_contract_fields(case, result, out, artifacts, plan_overrides)
    if contract_check["declared"] or contract_check["artifact_errors"]:
        result["output_contract_check"] = contract_check
        if contract_check["missing"]:
            reasons.append("output_contract has missing fields: " + ", ".join(contract_check["missing"]))
        if contract_check["artifact_errors"]:
            reasons.append("output_contract missing artifacts: " + ", ".join(contract_check["artifact_errors"]))
        result["status"] = "partial" if reasons else "success"
        result["status_reason"] = "; ".join(reasons) or "all requested actions completed"

    L(f"DONE status={result['status']} → {out}")
    _write(os.path.join(out, "result.json"), result)
    return 0


def read_json(path):
    with open(path, encoding="utf-8-sig") as source:
        return json.load(source)


def _write(p: str, data) -> None:
    os.makedirs(os.path.dirname(p) or ".", exist_ok=True)
    with open(p, "w", encoding="utf-8", newline="\n") as f:
        if isinstance(data, str):
            f.write(data)
        else:
            json.dump(data, f, ensure_ascii=False, indent=2)


if __name__ == "__main__":
    sys.exit(main())
