#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""run_case — entry point of the introduction / related-work writing skill.

    python3 scripts/run_case.py --input /input --out /app/output --work /app/work

Three stages, each safe to re-run and idempotent:

    plan      read every input file, build the reference library and the
              manuscript index, emit the ledgers' templates and the writing
              scaffold, and immediately write a `status: partial` result.json
              so that a run that is cut short still leaves something honest.
    audit     read work/draft.md + the four ledgers, run the 18 deterministic
              checks, write work/audit.json, /app/output/audit_report.{json,md}
    finalize  render the deliverables and the final result.json

`--stage auto` runs plan, then audit+finalize if a draft exists.

Exit codes: 0 result.json written (success or partial); 2 unrecoverable input
problem (a status=failed result.json is still written).
"""

from __future__ import annotations

import argparse
import datetime
import hashlib
import json
import os
import re
import shutil
import sys
import time
import traceback

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

import introlib as L          # noqa: E402
import audit_rules as A       # noqa: E402
import render as R            # noqa: E402
import quality as Q           # noqa: E402

SKILL_VERSION = "1.4.1"
NOW_YEAR = datetime.date.today().year

LOG = []


def log(msg):
    line = "[%s] %s" % (time.strftime("%H:%M:%S"), msg)
    LOG.append(line)
    print(line, file=sys.stderr)


def write_json(path, obj):
    """Write UTF-8 with LF newlines on every platform: the bundle is diffed and
    shipped as text, so a CRLF-vs-LF difference between artifacts is noise."""
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8", newline="\n") as f:
        json.dump(obj, f, ensure_ascii=False, indent=2)
        f.write("\n")
    os.replace(tmp, path)


def write_text(path, text):
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        f.write(text)


# --------------------------------------------------------------------------- #
# case.json
# --------------------------------------------------------------------------- #

CASE_KEYS_KNOWN = {
    "case_id", "id", "task", "instruction", "prompt", "question", "request",
    "output_contract", "materials", "manuscript", "library", "bibliography",
    "references", "figures", "source", "documents", "target_genre", "target_lang",
    "citation_style", "length_limit", "audience", "notes", "inputs", "files",
}


def _task_statement(input_dir):
    for name in ("task.md", "TASK.md", "task.txt"):
        path = os.path.join(input_dir, name)
        if os.path.isfile(path):
            return path, L.read_text(path)
    return None, ""


def _case_id_from_task(text):
    # Examples and quoted text may contain IDs that belong to a different case.
    text = re.sub(r"(?ms)^[ \t]{0,3}(`{3,}|~{3,})[^\n]*\n.*?(?:^[ \t]{0,3}\1[ \t]*$|\Z)",
                  "", text)
    text = re.sub(r"(?m)^[ \t]{0,3}>[^\n]*", "", text)
    token = r"[A-Za-z0-9][A-Za-z0-9_.-]*"
    fields = re.findall(
        rf"(?:\bcase[ _-]?(?:id\b|number\b)|案例\s*(?:编号|号))[`*]*"
        rf"[ \t]*[:：=][ \t]*[`\"]?({token})",
        text, re.I,
    )
    ids = {value.rstrip(".") for value in fields}
    if ids:
        return next(iter(ids)) if len(ids) == 1 else None
    # An unpunctuated label in prose and an unlabeled heading both need a code-like value.
    mentions = re.findall(rf"案例\s*(?:编号|号)[ \t]*`?({token})", text)
    ids = {value.rstrip(".") for value in mentions if re.search(r"\d", value)}
    heading = re.match(rf"\s*(?:#{{1,6}}[ \t]+)?`?({token})`?"
                       r"(?:[ \t]*[|｜:：]|[ \t]+[–—-][ \t]+)", text)
    if not heading:
        heading = re.match(rf"\s*(?:#{{1,6}}[ \t]+)?案例[ \t]+`?({token})`?(?=[ \t]*(?:[。！：:｜|]|$))", text)
    if heading and re.search(r"[A-Za-z]", heading[1]) and re.search(r"\d", heading[1]):
        ids.add(heading[1])
    return next(iter(ids)) if len(ids) == 1 else None


def load_case(input_dir):
    """Read case.json with field-name tolerance. Never raises."""
    path = None
    for cand in ("case.json", "case.CASE.json", "case.yaml", "case.yml", "task.json"):
        p = os.path.join(input_dir, cand)
        if os.path.isfile(p):
            path = p
            break
    case = {}
    problems = []
    if path and path.endswith(".json"):
        try:
            obj = json.loads(L.read_text(path))
            if isinstance(obj, dict):
                case = obj
            else:
                problems.append("case.json is not an object")
        except Exception as exc:
            problems.append("case.json unreadable: %s" % exc)
    elif path:
        problems.append("case file %s is not JSON; fields ignored" % os.path.basename(path))

    def first(*names, default=None):
        for n in names:
            if n in case and case[n] not in (None, "", [], {}):
                return case[n]
        return default

    task = first("task", "instruction", "prompt", "question", "request", "description", default="")
    if not isinstance(task, str):
        task = json.dumps(task, ensure_ascii=False)
    task_path, task_text = _task_statement(input_dir)
    case_id = (first("case_id", "id", "caseId", "slug", default=None)
               or _case_id_from_task(task_text or task))
    if not case_id:
        case_id = re.sub(r"[^A-Za-z0-9_.-]", "-", os.path.basename(input_dir.rstrip("/\\"))) or "unknown"
        problems.append("case_id absent; derived from directory name")
    contract = case.get("output_contract")
    return {
        "case_id": str(case_id),
        "task": task,
        "task_path": task_path,
        "task_text": task_text,
        "output_contract": contract,
        "target_genre": first("target_genre", "genre", "audience", default=""),
        "target_lang": first("target_lang", "language", "lang", default=""),
        "citation_style": first("citation_style", "style", "citation", "reference_style", default=""),
        "length_limit": first("length_limit", "word_limit", "limit", default=None),
        "raw_keys": sorted(case.keys()),
        "declared_materials": first("materials", "inputs", "files", "documents", default=[]),
        "path": path,
        "problems": problems,
        "raw": case,
    }


def contract_field_names(contract):
    """The list of field names result.json must carry."""
    if not contract:
        return []
    if isinstance(contract, str):
        return [x.strip() for x in re.split(r"[,;，；\s]+", contract) if x.strip()]
    if isinstance(contract, list):
        return [str(x).strip() for x in contract if str(x).strip()]
    if isinstance(contract, dict):
        for k in ("required", "fields", "must_have", "required_fields", "keys"):
            v = contract.get(k)
            if isinstance(v, list):
                return [str(x).strip() for x in v if str(x).strip()]
        for subk in ("schema", "json_schema"):
            sub = contract.get(subk)
            if isinstance(sub, dict):
                if isinstance(sub.get("required"), list):
                    return [str(x).strip() for x in sub["required"] if str(x).strip()]
                if isinstance(sub.get("properties"), dict):
                    return [str(k).strip() for k in sub["properties"].keys()]
        if isinstance(contract.get("properties"), dict):
            return [str(k).strip() for k in contract["properties"].keys()]
        for k in ("required", "fields"):
            if isinstance(contract.get(k), dict):
                return list(contract[k].keys())
        meta_keys = {"result_file", "format", "description", "deliverables"}
        filtered = [str(k) for k in contract.keys() if str(k) not in meta_keys]
        if filtered:
            return filtered
        return [str(k) for k in contract.keys()]
    return []


FIELD_SYNONYMS = {
    "introduction": "introduction_related_work",
    "intro": "introduction_related_work",
    "section": "introduction_related_work",
    "manuscript_section": "introduction_related_work",
    "draft": "introduction_related_work",
    "revised_text": "introduction_related_work",
    "manuscript_draft": "introduction_related_work",
    "background": "background",
    "research_background": "background",
    "related_work": "related_work",
    "literature_review": "related_work",
    "gap": "research_gap",
    "research_gap": "research_gap",
    "gaps": "research_gap",
    "groups": "related_work",
    "contributions": "contributions",
    "contribution": "contributions",
    "citations": "citation_map",
    "citation_map": "citation_map",
    "references": "references_used",
    "references_used": "references_used",
    "bibliography": "references_used",
    "figures": "contribution_map",
    "tables": "contribution_map",
    "evidence": "evidence",
    "sources": "sources",
    "changes": "changes",
    "change_log": "changes",
    "audit": "audit",
    "audit_report": "audit",
    "checks": "audit",
    "status": "status",
    "uncertainty": "uncertainty",
    "limits": "uncertainty",
    "uncertainties": "uncertainty",
    "limitations": "uncertainty",
    "open_issues": "uncertainty",
    "notes": "uncertainty",
    "artifacts": "artifacts",
    "case_id": "case_id",
    "result": "result",
    "text": "introduction_related_work",
    "markdown": "introduction_related_work",
    "outline": "result",
    "summary": "result",
}


# --------------------------------------------------------------------------- #
# task intent
# --------------------------------------------------------------------------- #

INTENT_PATTERNS = [
    ("revise", r"修改|改写|润色|校对|重写|修订|improve|revise|rewrite|polish|edit|proofread"),
    ("draft", r"撰写|写|起草|生成|补充|draft|write|compose|generate"),
    ("citations", r"引用|文献|citation|reference|引文"),
    ("bilingual", r"双语|中英|翻译|bilingual|translate"),
    ("format", r"格式|模板|latex|word|docx|markdown|GB/T|APA|IEEE|Vancouver"),
]


def detect_intent(task, manuscript, draft_exists):
    t = task or ""
    hits = [name for name, pat in INTENT_PATTERNS if re.search(pat, t, re.I)]
    if not hits:
        hits = ["draft"]
    mode = "revise" if ("revise" in hits and manuscript.get("intro_sections")) else "draft"
    if mode == "revise" and not manuscript.get("intro_sections"):
        mode = "draft"
    return {"intents": hits, "mode": mode, "has_existing_intro": bool(manuscript.get("intro_sections")),
            "draft_present": draft_exists}


# --------------------------------------------------------------------------- #
# plan
# --------------------------------------------------------------------------- #

def _load_declared_material(input_dir, item, kind_hint=""):
    if isinstance(item, str):
        rel = item
    elif isinstance(item, dict):
        rel = item.get("path") or item.get("file") or item.get("name") or ""
        kind_hint = kind_hint or str(item.get("kind") or item.get("role") or item.get("type") or "")
    else:
        return None
    if not rel:
        return None
    p = rel if os.path.isabs(rel) else os.path.join(input_dir, rel)
    if not os.path.isfile(p):
        return None
    ext = os.path.splitext(p)[1].lower()
    name = os.path.basename(p)
    note = ""
    if ext == ".docx":
        text = L.extract_docx_text(p)
        note = "extracted from docx (declared)" if text.strip() else "binary docx: empty or unreadable"
    elif ext == ".pdf":
        text, note = L.extract_pdf_text(p)
    else:
        text = L.read_text(p)
    if not text.strip():
        return {"path": p, "name": name, "ext": ext, "kind": "binary",
                "size": os.path.getsize(p), "text": "", "note": note or "empty declared material"}
    kh = kind_hint.lower()
    if kh in ("supplement", "supplementary", "correction", "reference_paper"):
        kind = kh
    elif any(x in kh for x in ("manuscript", "draft", "paper", "source", "article")):
        kind = "manuscript"
    elif any(x in kh for x in ("library", "bib", "reference", "refs")):
        kind = "library"
    elif "note" in kh:
        kind = "notes"
    else:
        kind = L.classify_text(text, p)
    return {"path": p, "name": name, "ext": ext, "kind": kind,
            "size": len(text.encode("utf-8")), "text": text, "note": note or "declared in case.json"}


def _parse_document(material):
    path = material["path"]
    if material["ext"] == ".xml":
        return L.parse_jats_manuscript(material["text"], path)
    if material["ext"] != ".pdf":
        return L.parse_manuscript(material["text"], path)
    from pdf_index import index_pdf, pdf_title

    try:
        return index_pdf(path)
    except (ImportError, OSError, ValueError) as exc:
        document = L.parse_manuscript(material["text"], path)
        document["extraction"] = {"warnings": [str(exc)]}
        try:
            title = pdf_title(path)
        except (OSError, RuntimeError, ValueError):
            title = ""
        if title:
            document["title"] = title
        return document


def stage_plan(case, input_dir, work, out, required_parts=None):
    os.makedirs(work, exist_ok=True)
    os.makedirs(out, exist_ok=True)
    snaps = os.path.join(work, "snapshots")
    os.makedirs(snaps, exist_ok=True)

    task_path, task_md = case["task_path"], case["task_text"]
    materials = L.discover_materials(input_dir, exclude=[case.get("path"), task_path])
    seen_paths = {os.path.abspath(m["path"]): m for m in materials if m.get("path")}

    def register_declared(item, hint=""):
        rec = _load_declared_material(input_dir, item, hint)
        if not rec:
            return
        ap = os.path.abspath(rec["path"])
        if ap in seen_paths:
            explicit_role = hint or (isinstance(item, dict) and any(item.get(k) for k in ("kind", "role", "type")))
            if explicit_role:
                seen_paths[ap].update(kind=rec["kind"])
        else:
            materials.append(rec)
            seen_paths[ap] = rec

    declared = case.get("declared_materials") or []
    if isinstance(declared, list):
        for item in declared:
            register_declared(item)
    elif isinstance(declared, dict):
        for k, v in declared.items():
            for item in (v if isinstance(v, list) else [v]):
                register_declared(item, k)

    raw_case = case.get("raw") or {}
    for k in ("manuscript", "source"):
        v = raw_case.get(k)
        if isinstance(v, (str, dict)):
            register_declared(v, "manuscript")
    for k in ("library", "bibliography", "references"):
        v = raw_case.get(k)
        for item in (v if isinstance(v, list) else [v]):
            if isinstance(item, (str, dict)):
                register_declared(item, "library")

    if task_md:
        materials.append({"path": task_path, "name": os.path.basename(task_path),
                          "ext": os.path.splitext(task_path)[1], "kind": "task",
                          "size": len(task_md), "text": task_md,
                          "note": "task statement"})

    manus = [m for m in materials if m["kind"] == "manuscript"]
    if not manus:
        # last resort: longest non-task, non-library, non-binary prose material
        cand = [m for m in materials
                if m["kind"] not in ("task", "library", "binary") and len((m.get("text") or "").strip()) > 20]
        cand.sort(key=lambda m: -len(m["text"]))
        manus = cand[:1]
        for m in manus:
            m["kind"] = "manuscript"
            m["note"] = "classified as manuscript by size fallback"

    primary = raw_case.get("manuscript") or raw_case.get("source")
    if isinstance(primary, dict):
        primary = primary.get("path") or primary.get("file")
    if isinstance(primary, str):
        selected = os.path.normcase(os.path.abspath(os.path.join(input_dir, primary)))
        manus.sort(key=lambda m: os.path.normcase(os.path.abspath(m["path"])) != selected)
    if manus:
        manuscript = _parse_document(manus[0])
        manuscript["all_materials"] = [manus[0]["path"]]
        manuscript["other_documents"] = [_parse_document(m) for m in manus[1:]]
        for material in materials:
            if material["kind"] not in ("notes", "supplement", "correction", "supplementary"):
                continue
            if material["kind"] == "notes" and material["ext"] != ".pdf":
                continue
            document = _parse_document(material)
            document["material_role"] = (
                "correction" if material["kind"] == "correction"
                or re.search(r"更正|correction|amendment", material["name"], re.I) else "supplement"
            )
            manuscript["other_documents"].append(document)
            manuscript["all_materials"].append(material["path"])
        manuscript["selection_note"] = ("case.json 指定主稿" if primary else
                                       "按材料发现顺序选择首份主稿，请在 intake.json 确认")
    else:
        manuscript = L.parse_manuscript("", "")

    library = L.build_library(materials)
    if not library["entries"] and manuscript.get("reflist"):
        lib, merge_log = L.dedupe_entries([dict(e, source="manuscript_reflist")
                                           for e in manuscript["reflist"]])
        for e in lib:
            e.setdefault("must_cite", False)
            e.setdefault("role", "")
            e.setdefault("cluster", "")
            e.setdefault("notes", "")
        library = {"entries": lib, "n_raw": len(manuscript["reflist"]), "sources": [
            {"path": manuscript["path"], "format": "manuscript_reflist", "n": len(lib)}],
            "formats": ["manuscript_reflist"], "merge_log": merge_log,
            "log": ["library fallback: built from the manuscript's own reference list"],
            "fallback": "manuscript_reflist"}

    for m in materials:
        try:
            if os.path.isfile(m["path"]) and m["kind"] in ("manuscript", "library"):
                dst = os.path.join(snaps, os.path.basename(m["path"]))
                if not os.path.exists(dst):
                    shutil.copy2(m["path"], dst)
        except OSError:
            pass

    library = L.link_reflist(manuscript, library)
    for document in manuscript.get("other_documents", []):
        if document.get("material_role") != "supplement":
            continue
        ambiguous = set((document.get("extraction") or {}).get("ambiguous_reference_numbers", []))
        for offset, reference in enumerate(document.get("reflist", []), 1):
            number = reference["reflist_number"]
            key = "D" + L.sha256_text(document["path"])[:8] + "R%d" % number
            if number in ambiguous:
                key += "E%d" % offset
            library["entries"].append(dict(reference, ref_id=key, key=key,
                                            index=number, source_file=document["path"],
                                            citation_namespace=document["path"]))
    if library.get("reflist_links"):
        log("reflist links: %s" % json.dumps(library["reflist_links"]))

    req = Q.requirements(case, task_md)
    case["requirements"] = req
    effective_task = req["text"]
    draft_path = os.path.join(work, "draft.md")
    intent = detect_intent(effective_task, manuscript, os.path.isfile(draft_path))
    lang_raw = (case.get("target_lang") or "").strip() or L.infer_lang_from_task(effective_task) or manuscript.get("lang") or "zh"
    lang = "zh" if str(lang_raw).lower().startswith("zh") or "chin" in str(lang_raw).lower() else "en"

    style, render_style = L.normalize_citation_style(case.get("citation_style") or "")
    if not style:
        style, render_style = L.infer_style_from_text(effective_task)
    if not style:
        ms_style = L.citation_style_of(manuscript.get("text") or "")
        style, render_style = L.normalize_citation_style(ms_style)
    if not style:
        style = "numeric"
    if style == "numeric" and not render_style:
        render_style = "gbt7714" if lang == "zh" else "ieee"
    elif style == "author-year" and not render_style:
        render_style = "apa7"
    elif style == "key" and not render_style:
        render_style = "bibtex"

    req_parts = list(required_parts or req["parts"] or L.PART_ORDER)

    intake = {
        "case_id": case["case_id"], "skill_version": SKILL_VERSION, "generated_at": _now_iso(),
        "task": effective_task[:4000],
        "task_source": "+".join(req["sources"]) or "none",
        "intent": intent, "lang": lang, "citation_style": style, "render_style": render_style,
        "required_parts": req_parts,
        "requirements": req,
        "target_genre": case.get("target_genre") or "", "length_limit": case.get("length_limit"),
        "output_contract": case.get("output_contract"),
        "output_contract_fields": contract_field_names(case.get("output_contract")),
        "case_json_problems": case["problems"],
        "materials": [{"path": m["path"], "kind": m["kind"], "ext": m["ext"],
                       "bytes": m["size"], "note": m.get("note", "")} for m in materials],
        "manuscript": {k: manuscript[k] for k in
                       ("path", "chars", "words", "lang", "title", "abstract", "keywords",
                        "section_titles", "intro_sections", "reflist_n")},
        "manuscript_index_summary": {
            "figures": [f["label"] for f in manuscript["figures"]],
            "tables": [t["label"] for t in manuscript["tables"]],
            "equations": len(manuscript["equations"]),
        },
        "library": {"n": len(library["entries"]), "fallback": library["fallback"],
                    "sources": library["sources"], "log": library["log"]},
        "log": LOG[:],
    }
    write_json(os.path.join(work, "intake.json"), intake)
    write_json(os.path.join(work, "library.json"),
               {"entries": library["entries"], "n_raw": library["n_raw"], "merge_log": library["merge_log"],
                "sources": library["sources"], "fallback": library["fallback"],
                "log": library.get("log") or [], "reflist_links": library.get("reflist_links") or {}})
    write_json(os.path.join(work, "manuscript_index.json"),
               dict({k: v for k, v in manuscript.items() if k != "text"},
                    manuscript_text=manuscript.get("text") or ""))

    for kind, spec in L.LEDGER_SPEC.items():
        tpl = os.path.join(work, "ledgers", (spec["file"] or "").replace(".json", ".template.json"))
        os.makedirs(os.path.dirname(tpl), exist_ok=True)
        write_json(tpl, _ledger_template(kind, library, manuscript, lang))
        real = os.path.join(work, "ledgers", spec["file"])
        if not os.path.isfile(real):
            if kind == "refs":
                write_json(real, _ledger_template(kind, library, manuscript, lang, guidance=True))
            else:
                init_obj = L.empty_ledger(kind)
                init_obj["case_id"] = case["case_id"]
                write_json(real, init_obj)

    write_text(os.path.join(work, "draft.template.md"), _draft_template(lang, req_parts))
    write_text(os.path.join(work, "scaffold.md"),
               _scaffold(library, manuscript, lang, style, intent, case, req_parts))

    log("materials=%d manuscript=%dch library=%d refs figures=%d tables=%d lang=%s style=%s render=%s"
        % (len(materials), manuscript["chars"], len(library["entries"]),
           len(manuscript["figures"]), len(manuscript["tables"]), lang, style, render_style))

    state = {
        "case_id": case["case_id"], "lang": lang, "style": style, "render_style": render_style,
        "intent": intent, "effective_task": effective_task, "required_parts": req_parts,
        "started_at": _now_iso(), "stage": "plan",
        "library_sha": L.sha256_text(json.dumps(library["entries"], ensure_ascii=False)),
        "manuscript_sha": L.sha256_text(manuscript.get("text") or ""),
        "warnings": list(case["problems"]),
    }
    if not library["entries"]:
        state["warnings"].append("library empty: citation checks cannot resolve anything")
    if not manuscript["chars"]:
        state["warnings"].append("no manuscript text found: contribution evidence cannot be resolved")
    if library["fallback"] == "manuscript_reflist":
        state["warnings"].append("library rebuilt from the manuscript reference list")
    write_json(os.path.join(work, "state.json"), state)

    ctx = _build_ctx(case, work, manuscript, library, lang, style, intent,
                     render_style=render_style, effective_task=effective_task, required_parts=req_parts)
    write_json(os.path.join(work, "coverage_candidates.json"), Q.coverage_candidates(ctx))
    res = _result_skeleton(case, ctx, work)
    _fill_contract(case, res, work=work)
    res["status"]["state"] = "partial"
    res["status"]["reason"] = ("规划完成，等待成稿与账本：%s 与 work/ledgers/*.json 写好后再跑 "
                               "--stage audit / --stage finalize" % os.path.join(work, "draft.md"))
    write_json(os.path.join(out, "result.json"), res)
    return ctx


def _now_iso():
    return datetime.datetime.now().astimezone().replace(microsecond=0).isoformat()


def _ledger_template(kind, library, manuscript, lang, guidance=False):
    zh = lang == "zh"
    if kind == "refs":
        rows = []
        for e in library["entries"]:
            rows.append({
                "ref_id": e["ref_id"],
                "title": e.get("title", "")[:160],
                "year": e.get("year"),
                "one_line": "",
                "role": "",
                "cluster": "",
                "must_cite": False,
            })
        obj = {"case_id": None,
               "note": ("每篇文献一行：role ∈ seminal/representative/recent/baseline/survey/application/other；"
                        "cluster 用你决定的分组名；must_cite=true 表示这篇必须进正文。one_line 用一句话写清这篇做了什么、"
                        "结论、适用条件。" if zh else
                        "One row per reference. role in seminal/representative/recent/baseline/survey/application/other; "
                        "cluster is your group name; must_cite=true forces a citation in the draft."),
               "entries": rows}
        return obj
    if kind == "groups":
        return {"case_id": None,
                "note": ("先写本组回答的问题（comparison.question），再用同一维度比较；"
                         "给关键比较记录每篇文献的出处和原文（comparison_evidence）。"
                         "五个对照字段中，材料未交代的项填“未报告”。" if zh else
                         "State the group's question in comparison.question. Compare along one shared dimension. "
                         "Record the locator and excerpt for key comparisons in comparison_evidence. "
                         "Use 'not reported' in the five comparison fields where the source is silent."),
                "groups": [{"group_id": "G1", "label": "", "dimension": "",
                            "works": [{"ref_id": "", "method_route": "", "data_setting": "",
                                       "evaluation": "", "conclusion": "", "limitation": "",
                                       "comparison_evidence": [{"locator": "", "excerpt": ""}]}],
                            "comparison": {"question": "", "dimension": "", "tradeoff": "", "best_for": ""}}]}
    if kind == "gaps":
        return {"case_id": None,
                "note": ("每条空白都要 derived_from：至少一篇已引文献 + 缺口类型 + 证据；"
                         "limitation_kind ∈ shared_limitation/uncovered_scenario/conflicting_conclusions/"
                         "evaluation_gap/method_gap/data_gap；evidence.kind ∈ quote/paraphrase/author_judgment，"
                         "quote 必须能在该文献摘要里找到原文；how_filled.contribution_ids 指向贡献账本。" if zh else
                         "Every gap needs derived_from (cited ref + limitation_kind + evidence) and "
                         "how_filled.contribution_ids pointing at the contribution ledger. evidence.kind is "
                         "quote/paraphrase/author_judgment; a quote must appear verbatim in that reference's text."),
                "gaps": [{"gap_id": "PG1", "statement": "",
                          "derived_from": [{"ref_id": "", "limitation_kind": "shared_limitation",
                                            "evidence": {"kind": "quote", "text": ""}}],
                          "how_filled": {"contribution_ids": ["C1"], "mechanism": ""},
                          "confidence": "medium"}]}
    return {"case_id": None,
            "note": ("每条贡献都要 evidence：locator_type ∈ figure/table/section/result/equation，"
                     "locator 写正文里真实存在的定位（如 'Fig. 3'、'Table 2'、'4.2'），"
                     "定量结论给所指位置的 claim_in_source 原句或表格行；scope 写明实验边界。" if zh else
                     "Each contribution needs evidence: locator_type in figure/table/section/result/equation and a "
                     "locator that really exists in the manuscript; the result type needs claim_in_source; scope "
                     "records what is not claimed."),
            "contributions": [{"contribution_id": "C1", "text": "", "kind": "method",
                               "evidence": [{"locator_type": "section", "locator": "",
                                             "claim_in_source": ""}],
                               "scope": {"stated_limits": "", "not_claimed": ""}}]}


def _draft_template(lang, required_parts=None):
    zh = lang == "zh"
    heads = {"background": ("## 1 研究背景", "## 1 Background"),
             "related_work": ("## 2 相关工作", "## 2 Related Work"),
             "gap": ("## 3 研究空白", "## 3 Research Gap"),
             "contributions": ("## 4 主要贡献", "## 4 Contributions")}
    parts = list(required_parts or L.PART_ORDER)
    out = []
    for p in parts:
        h = heads[p][0] if zh else heads[p][1]
        out.append("<!-- part:%s -->" % p)
        out.append(h)
        out.append("")
        out.append("<!-- /part:%s -->" % p)
        out.append("")
    return "\n".join(out)


def _scaffold(library, manuscript, lang, style, intent, case, required_parts=None):
    zh = lang == "zh"
    out = []
    out.append("# %s\n" % ("写作脚手架（示例结构，不是答案）" if zh else "Writing scaffold (structure only, not an answer)"))
    out.append("## %s\n" % ("已读取的材料" if zh else "Inputs read"))
    out.append("- case_id: `%s`" % case["case_id"])
    if zh:
        out.append("- 稿件：%d 字符，%d 图，%d 表，文末参考文献表 %d 条"
                   % (manuscript["chars"], len(manuscript["figures"]),
                      len(manuscript["tables"]), manuscript["reflist_n"]))
        out.append("- 文献库：%d 条（来源 %s）" % (len(library["entries"]), library["fallback"]))
        out.append("- 语言：%s ／ 引用格式：%s\n" % (lang, style))
    else:
        out.append("- manuscript: %d chars, %d figures, %d tables, %d reference-list entries"
                   % (manuscript["chars"], len(manuscript["figures"]),
                      len(manuscript["tables"]), manuscript["reflist_n"]))
        out.append("- library: %d entries (source: %s)" % (len(library["entries"]), library["fallback"]))
        out.append("- language: %s / citation style: %s\n" % (lang, style))

    out.append("## %s\n" % ("可引用的文献（只能用这些键）" if zh else "Available references (use only these)"))
    out.append("| ref_id | key | year | title |")
    out.append("|---|---|---|---|")
    for e in library["entries"][:200]:
        out.append("| %s | %s | %s | %s |" % (e["ref_id"], e.get("key") or "-", e.get("year") or "-",
                                              (e.get("title") or "")[:110].replace("|", "/")))
    out.append("")

    out.append("## %s\n" % ("可指向的证据定位" if zh else "Evidence locators that exist"))
    out.append("- figures: %s" % (", ".join(f["label"] for f in manuscript["figures"]) or "-"))
    out.append("- tables: %s" % (", ".join(t["label"] for t in manuscript["tables"]) or "-"))
    secs = ["%s %s" % (s.get("number") or "", s.get("title") or "") for s in manuscript["sections"][:30]]
    out.append("- sections: %s\n" % ("; ".join(x.strip() for x in secs) or "-"))

    out.append("## %s\n" % ("成稿骨架（把 <!-- part:... --> 之间填满，不要删标记）"
                            if zh else "Draft skeleton (fill between the markers, keep them)"))
    heads = {"background": ("## 1 研究背景", "## 1 Background"),
             "related_work": ("## 2 相关工作", "## 2 Related Work"),
             "gap": ("## 3 研究空白", "## 3 Research Gap"),
             "contributions": ("## 4 主要贡献", "## 4 Contributions")}
    hints = {
        "background": ("2–3 段。第 1 段：领域脉络 + 具体技术约束，禁止“近年来受到广泛关注”“随着……的快速发展”。"
                       "第 2 段：现有路线各自卡在哪一个具体环节。每段至少 1 个引用。",
                       "2-3 paragraphs. P1: the specific problem and technical constraint. No 'has attracted "
                       "widespread attention'. P2: where each existing route actually breaks. Every paragraph cites."),
        "related_work": ("段首提出本段要回答的问题。沿同一维度对照两项工作或两条路线，再说明差异如何影响本文问题。",
                         "Open with the question the paragraph answers. Compare works or routes along "
                         "one shared dimension, then connect the difference to the paper's question."),
        "gap": ("1 段：由 G 组共同的局限/未覆盖场景/相互冲突的结论推出空白，再用一句话说明本文如何填补"
                "（出现“本文/本研究/we/our work”）。至少 1 个引用。",
                "1 paragraph: derive the gap from the groups' shared limits, then say how this paper fills it. "
                "At least one citation."),
        "contributions": ("按题面决定条数；每条贡献对应稿件原文。定量结论核对指标、方向、单位、基线与实验条件。",
                          "Follow the task's requested count. Map each claim to the source. Check the "
                          "metric, direction, unit, baseline, and setting for quantitative results."),
    }
    for p in (required_parts or L.PART_ORDER):
        h = heads[p][0] if zh else heads[p][1]
        hint = hints[p][0] if zh else hints[p][1]
        out.append("<!-- part:%s -->" % p)
        out.append(h)
        out.append("")
        out.append("<!-- %s -->" % L.norm_ws(hint))
        out.append("")
        out.append("<!-- /part:%s -->" % p)
        out.append("")
    out.append("## %s\n" % ("写完后" if zh else "When done"))
    out.append("```bash\npython3 \"${SKILL_DIR:-/skills/weekly-skill}/scripts/run_case.py\" --input /input --out /app/output --work /app/work --stage audit\n```\n")
    out.append("%s" % ("按 audit_report.md 里的 ERROR 逐条修 draft.md 与账本，再跑一次；gate=pass 后 --stage finalize。"
                       if zh else
                       "Fix every ERROR in audit_report.md, re-run audit, then finalize when gate=pass."))
    return "\n".join(out) + "\n"


# --------------------------------------------------------------------------- #
# context
# --------------------------------------------------------------------------- #

def _build_ctx(case, work, manuscript, library, lang, style, intent,
               render_style="", effective_task="", required_parts=None):
    ledgers = {}
    problems = {}
    for kind, spec in L.LEDGER_SPEC.items():
        obj, probs = L.load_ledger(os.path.join(work, "ledgers", spec["file"]), kind)
        ledgers[kind] = obj
        problems[kind] = probs
    return {
        "case": case, "case_id": case["case_id"], "work": work,
        "manuscript": manuscript, "library": library, "lib_index": L.library_index(library),
        "reflist": manuscript.get("reflist") or [],
        "ledgers": ledgers, "ledger_problems": problems,
        "lang": lang, "target_citation_style": style, "render_style": render_style,
        "effective_task": effective_task or (case.get("task") or ""),
        "requirements": case.get("requirements") or Q.requirements(case, ""),
        "required_parts": list(required_parts or L.PART_ORDER),
        "intent": intent,
        "now_year": NOW_YEAR,
        "draft": L.parse_draft("", lang),
    }


def _load_draft(ctx):
    p = os.path.join(ctx["work"], "draft.md")
    if os.path.isfile(p):
        text = L.read_text(p)
    else:
        text = ""
    ctx.pop("render_text", None)
    ctx.pop("renumbering", None)
    ctx.pop("output_numbers_by_ref", None)
    ctx["draft"] = L.parse_draft(text, ctx["lang"])
    ctx["draft"]["path"] = p
    return ctx["draft"]


# --------------------------------------------------------------------------- #
# result.json
# --------------------------------------------------------------------------- #

def _result_skeleton(case, ctx, work):
    return {
        "case_id": case["case_id"],
        "skill": {"name": "intrograph", "version": SKILL_VERSION},
        "generated_at": _now_iso(),
        "status": {"state": "partial", "gate": None, "reason": "", "limits": [], "notes": []},
        "task": {"text": (ctx.get("effective_task") or case["task"] or "")[:4000], "intent": ctx["intent"],
                 "lang": ctx["lang"], "citation_style": ctx["target_citation_style"],
                 "render_style": ctx.get("render_style") or "",
                 "required_parts": ctx.get("required_parts") or L.PART_ORDER,
                 "genre": case.get("target_genre") or "", "length_limit": case.get("length_limit")},
        "inputs": {
            "case_json": case.get("path"),
            "case_json_problems": case["problems"],
            "output_contract": case.get("output_contract"),
            "output_contract_fields": contract_field_names(case.get("output_contract")),
            "manuscript": {k: ctx["manuscript"].get(k) for k in
                           ("path", "chars", "words", "lang", "title", "section_titles",
                            "intro_sections", "reflist_n")},
            "library": {"n": len(ctx["library"]["entries"]), "sources": ctx["library"]["sources"],
                        "fallback": ctx["library"]["fallback"]},
        },
        "result": {},
        "introduction_related_work": None,
        "background": None,
        "related_work": None,
        "research_gap": None,
        "contributions": None,
        "citation_map": [],
        "contribution_map": [],
        "references_used": [],
        "evidence": {},
        "audit": None,
        "uncertainty": {"unresolved_citations": [], "ambiguous_citations": [],
                        "unchecked_quotes": [], "author_judgments": [],
                        "notes": [], "not_done": []},
        "changes": [],
        "sources": [],
        "artifacts": {},
        "environment": {"python": sys.version.split()[0], "skill_version": SKILL_VERSION,
                        "now_year": NOW_YEAR},
        "log": LOG[:],
    }


POINTER_KEYS = ("file", "files", "path", "paths", "_file", "_path", "_dir")


def _is_pointer_key(key):
    low = str(key).lower()
    return any(low == p or low.endswith(p) for p in POINTER_KEYS)


def _value_is_blank(value):
    """A field counts as unfilled when it carries no usable content.

    `None` is the obvious case. The leak this closes: `""`, `"   "`, `[]`, `{}`
    and `[null]` all "exist", so a presence check made a broken delivery look
    complete. A dict of pointers ("table_file": "x.md") is not content either —
    the file name only says where the content would be, not that it is there.
    """
    if value is None:
        return True
    if isinstance(value, str):
        return not value.strip() or value.strip() in ("null", "None", "nan", "-", "—")
    if isinstance(value, (list, tuple, set)):
        return not value or all(_value_is_blank(item) for item in value)
    if isinstance(value, dict):
        if not value:
            return True
        content = [(k, v) for k, v in value.items() if not _is_pointer_key(k)]
        if not content:
            return True
        return all(_value_is_blank(v) for _k, v in content)
    return False


def contract_specs(contract):
    """Per-field sub-contracts, so a nested requirement is not lost one level down."""
    if not isinstance(contract, dict):
        return {}
    for key in ("properties",):
        sub = contract.get(key)
        if isinstance(sub, dict):
            return {str(k): v for k, v in sub.items() if isinstance(v, dict)}
    for key in ("schema", "json_schema"):
        sub = contract.get(key)
        if isinstance(sub, dict) and isinstance(sub.get("properties"), dict):
            return {str(k): v for k, v in sub["properties"].items() if isinstance(v, dict)}
    for key in ("required", "fields", "must_have", "required_fields"):
        sub = contract.get(key)
        if isinstance(sub, dict):
            return {str(k): v for k, v in sub.items() if isinstance(v, dict)}
    return {}


def _nested_contract_gaps(value, spec):
    """Missing required subfields inside a nested contract value."""
    if not isinstance(spec, dict):
        return []
    names = contract_field_names(spec)
    if not names:
        return []
    if not isinstance(value, dict):
        return names
    return [name for name in names if _value_is_blank(value.get(name))]


def _fill_contract(case, res, work=None):
    """Guarantee every contract field name exists *and* actually carries content."""
    contract = case.get("output_contract")
    names = contract_field_names(contract)
    contracts = contract_specs(contract)
    custom_values = {}
    if work:
        cv_path = os.path.join(work, "contract_values.json")
        if os.path.isfile(cv_path):
            try:
                loaded = json.loads(L.read_text(cv_path))
                if isinstance(loaded, dict):
                    custom_values = loaded
            except Exception:
                custom_values = {}

    added, filled_from_custom = [], []
    # Only declared contract names may be injected from contract_values.json. An
    # undeclared key used to be copied in whenever it was non-null, which let a
    # stray value stand in as if it were the required deliverable.
    for n in names:
        if n not in custom_values or _value_is_blank(custom_values[n]):
            continue
        if _value_is_blank(res.get(n)):
            res[n] = custom_values[n]
            filled_from_custom.append(n)
        added.append(n)

    for n in names:
        if not _value_is_blank(res.get(n)):
            continue
        src = FIELD_SYNONYMS.get(n.lower().strip())
        if src and src in res and not _value_is_blank(res[src]):
            res[n] = res[src]
            added.append(n)
        elif n not in res:
            res[n] = None

    if names:
        provenance = {name: ("result" if not _value_is_blank(res.get(name)) else "empty")
                      for name in names}
        for name in filled_from_custom:
            provenance[name] = "contract_values.json"
        for name in added:
            if provenance.get(name) == "empty":
                provenance[name] = "alias"
        unfilled = [name for name in names if _value_is_blank(res.get(name))]
        nested = {}
        for name in names:
            gap = _nested_contract_gaps(res.get(name), contracts.get(name))
            if gap:
                nested[name] = gap
                if name not in unfilled:
                    unfilled.append(name)
        res.setdefault("inputs", {})["contract_filling"] = {
            "aliased": sorted(set(added)),
            "unfilled": sorted(set(unfilled)),
            "provenance": provenance,
            "nested_unfilled": nested,
            "declared": names,
        }


def _assemble(case, ctx, work, out, audit=None):
    res = _result_skeleton(case, ctx, work)
    d = ctx["draft"]
    ms = ctx["manuscript"]
    entries = {e["ref_id"]: e for e in ctx["library"]["entries"]}
    lang = ctx["lang"]

    draft_path = os.path.join(work, "draft.md")
    rendered = ctx.get("render_text") or d["body_text"]
    clean, rnotes = R.strip_slots(rendered) if rendered else ("", [])
    rendered_parts = L.parse_draft(rendered, lang)
    delivered_parts = L.parse_draft(clean, lang)
    if len(delivered_parts["paragraphs"]) != len(rendered_parts["paragraphs"]):
        # Custom headings can require the part markers that are removed for delivery.
        delivered_parts = rendered_parts
    counts, delivery_length_failures = Q.validate_length(delivered_parts, ctx["requirements"]["length"])

    parts = {}
    for p in L.PART_ORDER:
        info = rendered_parts["parts"][p]
        parts[p] = {"present": info["present"], "chars": info["chars"],
                    "paragraphs": len(info["paragraphs"]),
                    "text": info["text"].strip()}

    cited_ids, numbering = [], {}
    for _p, s in A.all_sentences(ctx):
        cited_ids.extend(s.get("ref_ids") or [])
        for rid, n in (s.get("ref_numbers") or {}).items():
            numbering[rid] = min(n, numbering.get(rid, 10 ** 6))
    cited_ids = list(dict.fromkeys(cited_ids))
    # a numeric manuscript numbers its bibliography by citation number, and any
    # reference cited only through a key marker continues after the highest number
    if numbering:
        nxt = max(numbering.values()) + 1
        for rid in cited_ids:
            if rid not in numbering:
                numbering[rid] = nxt
                nxt += 1
        cited_ids = sorted(cited_ids, key=lambda r: (numbering.get(r, 10 ** 6), r))
    else:
        # author-year / key styles have no numbers in the prose; the list position is
        # still recorded so references_used[].number stays meaningful
        numbering = {rid: i + 1 for i, rid in enumerate(cited_ids)}

    citation_map = []
    for para, s in A.all_sentences(ctx):
        if not s.get("citations"):
            continue
        citation_map.append({
            "part": para["part"], "para": para["index"], "sentence": s["text"][:300],
            "markers": [c["raw"] for c in s["citations"]],
            "rendered_numbers": sorted((s.get("ref_numbers") or {}).values()),
            "ref_ids": s.get("ref_ids") or [],
            "unresolved": s.get("unresolved") or [],
            "resolution": s["citations"][0]["kind"],
        })

    groups = ctx["ledgers"]["groups"].get("groups") or []
    contribs = ctx["ledgers"]["contributions"].get("contributions") or []
    gaps = ctx["ledgers"]["gaps"].get("gaps") or []

    res["result"] = {
        "introduction_related_work_file": "introduction_related_work.md",
        "related_work_table_file": "related_work_table.md",
        "contribution_table_file": "contribution_table.md",
        "parts": parts,
        "part_order": L.PART_ORDER,
        "chars": d.get("char_count", 0),
        "prose_counts": counts,
        "n_citations": sum(1 for _p, _s in A.all_sentences(ctx) if _s.get("ref_ids")),
        "n_distinct_refs": len(cited_ids),
        "n_groups": len(groups),
        "n_gaps": len(gaps),
        "n_contributions": len(contribs),
    }
    res["introduction_related_work"] = clean
    res["background"] = parts["background"]["text"]
    res["related_work"] = {
        "text": parts["related_work"]["text"],
        "groups": [{"group_id": g.get("group_id"), "label": g.get("label"),
                    "dimension": g.get("dimension"),
                    "ref_ids": [w.get("ref_id") for w in (g.get("works") or []) if isinstance(w, dict)],
                    "comparison": g.get("comparison")} for g in groups if isinstance(g, dict)],
        "table_file": "related_work_table.md",
    }
    res["research_gap"] = {
        "text": parts["gap"]["text"],
        "gaps": [{"gap_id": g.get("gap_id"), "statement": g.get("statement"),
                  "derived_from": g.get("derived_from"), "how_filled": g.get("how_filled"),
                  "confidence": g.get("confidence")} for g in gaps if isinstance(g, dict)],
    }
    res["contributions"] = {
        "text": parts["contributions"]["text"],
        "items": [{"contribution_id": c.get("contribution_id"), "text": c.get("text"),
                   "kind": c.get("kind"), "evidence": c.get("evidence"), "scope": c.get("scope")}
                  for c in contribs if isinstance(c, dict)],
        "table_file": "contribution_table.md",
    }
    res["citation_map"] = citation_map
    res["contribution_map"] = [
        {"contribution_id": c.get("contribution_id"),
         "evidence": [{"locator_type": e.get("locator_type"), "locator": e.get("locator"),
                       "claim_in_source": e.get("claim_in_source")}
                      for e in (c.get("evidence") or []) if isinstance(e, dict)]}
        for c in contribs if isinstance(c, dict)]
    res["references_used"] = [
        {"ref_id": rid, "number": numbering.get(rid), "key": entries[rid].get("key"),
         "title": entries[rid].get("title"), "authors": entries[rid].get("authors"),
         "year": entries[rid].get("year"), "venue": entries[rid].get("venue"),
         "doi": entries[rid].get("doi"), "type": entries[rid].get("type"),
         "gbt7714": R.render_gbt7714(entries[rid], numbering.get(rid)),
         "ieee": R.render_ieee(entries[rid], numbering.get(rid)),
         "apa7": R.render_apa7(entries[rid])}
        for rid in cited_ids if rid in entries]
    res["result"]["reference_numbering"] = {rid: numbering[rid] for rid in cited_ids if rid in numbering}
    res["result"]["original_to_output_numbers"] = ctx.get("renumbering") or {}

    res["evidence"] = {
        "group_ledger": [{"group_id": g.get("group_id"), "dimension": g.get("dimension"),
                          "works": [w.get("ref_id") for w in (g.get("works") or []) if isinstance(w, dict)]}
                         for g in groups if isinstance(g, dict)],
        "gap_provenance": [{"gap_id": g.get("gap_id"),
                            "from": [x.get("ref_id") for x in (g.get("derived_from") or [])
                                     if isinstance(x, dict)],
                            "limitation_kinds": [x.get("limitation_kind") for x in (g.get("derived_from") or [])
                                                 if isinstance(x, dict)],
                            "evidence_kinds": [((x.get("evidence") or {}).get("kind")
                                               if isinstance(x.get("evidence"), dict) else None)
                                               for x in (g.get("derived_from") or []) if isinstance(x, dict)]}
                           for g in gaps if isinstance(g, dict)],
        "manuscript_locators": {"figures": [f["label"] for f in ms["figures"]],
                                "tables": [t["label"] for t in ms["tables"]],
                                "sections": [s.get("title") for s in ms["sections"]],
                                "n_numbers_indexed": len(ms["numbers"])},
    }

    unc = res["uncertainty"]
    unresolved, ambiguous = [], []
    for _, s in A.all_sentences(ctx):
        unresolved.extend(s.get("unresolved") or [])
        ambiguous.extend(s.get("ambiguous") or [])
    unc["unresolved_citations"] = list(dict.fromkeys(unresolved))
    unc["ambiguous_citations"] = list(dict.fromkeys(ambiguous))
    for g in gaps:
        if not isinstance(g, dict):
            continue
        for x in g.get("derived_from") or []:
            if isinstance(x, dict) and ((x.get("evidence") or {}).get("kind") == "author_judgment"):
                unc["author_judgments"].append({"gap": g.get("gap_id"), "ref_id": x.get("ref_id"),
                                                "text": (x.get("evidence") or {}).get("text", "")[:200]})
    for p, s in A.all_sentences(ctx):
        if A._has_judgment(s["text"]) and not s.get("ref_ids"):
            unc["author_judgments"].append({"part": p["part"], "sentence": s["text"][:200]})
    unc["notes"] = list(ctx["library"].get("log") or []) + list(LOG[:]) + rnotes
    if ctx["library"]["fallback"] == "manuscript_reflist":
        unc["notes"].append("文献库由稿件文末参考文献表反推，元数据完整度受原文排版限制。")
    if not ctx["library"]["entries"]:
        unc["not_done"].append("没有文献库：引用无法核验，覆盖度检查全部跳过。")
    if not ms.get("chars"):
        unc["not_done"].append("没有稿件正文：贡献证据无法定位。")
    for kind, probs in ctx["ledger_problems"].items():
        for pr in probs:
            unc["notes"].append("ledger %s: %s" % (kind, pr))

    # status
    gate = (audit or {}).get("gate")
    n_err = ((audit or {}).get("summary") or {}).get("errors", 0)
    n_warn = ((audit or {}).get("summary") or {}).get("warnings", 0)
    res["audit"] = {"gate": gate, "errors": n_err, "warnings": n_warn,
                    "report_file": "audit_report.md",
                    "summary_file": "audit_report.json",
                    "rules_failed": ((audit or {}).get("summary") or {}).get("rules_failed", [])}
    limits = []
    st = res["status"]
    if not clean:
        st["state"] = "failed"
        st["reason"] = "没有成稿：%s 不存在或为空。" % draft_path
        limits.append("no draft produced")
    elif gate == "pass":
        st["state"] = "success"
        st["reason"] = "18 项确定性核对已运行（0 error，%d warning）。" % n_warn
    else:
        st["state"] = "partial"
        st["reason"] = ("成稿已产出，但核对仍有 %d 个 error（详见 audit_report.md）；"
                        "下面列出的 limits 是未解决项。" % n_err)
        limits.append("%d deterministic check error(s) remain" % n_err)
        for m in (audit or {}).get("must_fix", [])[:12]:
            limits.append("%s/%s: %s" % (m["rule"], m["code"], m["message"][:160]))
    if not ctx["library"]["entries"]:
        limits.append("library empty: citations unverifiable")
    evidence_reviews = {"evidence_locator_needs_review", "metric_source_needs_review"}
    for check in (audit or {}).get("checks", []):
        for finding in check["findings"]:
            if finding["code"] in evidence_reviews:
                limits.append("%s/%s: %s" % (check["id"], finding["code"], finding["message"]))
    if ctx["ledger_problems"] and any(ctx["ledger_problems"].values()):
        limits.append("one or more ledgers missing or malformed")
    st["limits"] = limits
    st["gate"] = gate
    if delivery_length_failures:
        limits.extend("交付正文 %s 为 %d，超出题面范围。" % (limit["unit"], counts[limit["unit"]])
                      for limit in delivery_length_failures)
    if st["state"] == "success" and (delivery_length_failures or any(
            finding["code"] in evidence_reviews for check in (audit or {}).get("checks", [])
            for finding in check["findings"])):
        st["state"] = "partial"
        st["reason"] = "已生成可编辑稿件，仍有证据定位或交付篇幅待处理。"

    res["sources"] = []
    for m in (ctx["manuscript"].get("all_materials") or [ctx["manuscript"].get("path")]) + \
              [s["path"] for s in ctx["library"]["sources"]]:
        if not m:
            continue
        res["sources"].append({"path": m, "sha256": L.sha256_file(m), "kind": "input"})
    seen = set()
    res["sources"] = [s for s in res["sources"] if not (s["path"] in seen or seen.add(s["path"]))]

    res["changes"] = [
        {"step": "plan", "what": "解析输入、建文献库与稿件索引、写脚手架与账本模板"},
        {"step": "draft", "what": "按账本写 background / related_work / gap / contributions 四部分"},
        {"step": "audit", "what": "运行 18 项确定性核对，逐条给出错误与警告"},
        {"step": "finalize", "what": "渲染成稿、比较表、贡献表、引用表与 result.json"},
    ]
    res["artifacts"] = {
        "introduction_related_work": "introduction_related_work.md",
        "related_work_table": "related_work_table.md",
        "contribution_table": "contribution_table.md",
        "audit_report_md": "audit_report.md",
        "audit_report_json": "audit_report.json",
        "citation_map": "citation_map.json",
        "refs_cited_bib": "refs_cited.bib",
        "refs_cited_txt": "refs_cited.txt",
    }
    res["log"] = LOG[:]
    res["generated_at"] = _now_iso()
    return res, clean, cited_ids, entries


# --------------------------------------------------------------------------- #
# audit / finalize
# --------------------------------------------------------------------------- #

def stage_audit(case, ctx, work, out, for_delivery=False):
    d = _load_draft(ctx)
    if not d["text"].strip():
        log("WARN no draft at %s" % d["path"])
    if for_delivery:
        Q.renumber(ctx)
    report = A.run_audit(ctx)
    if for_delivery:
        report["citation_style_body_sha256"] = L.sha256_text(ctx.get("render_text") or d["body_text"])
    report["semantic_review"] = Q.semantic_review(ctx)
    report["gap_assessments"] = Q.gap_assessments(ctx)
    report["prose_counts"], _ = Q.validate_length(d, [])
    write_json(os.path.join(work, "review.template.json"), Q.review_template(ctx))
    report["draft_chars"] = len(d["text"])
    report["draft_sha256"] = L.sha256_text(d["text"])
    report["part_method"] = d.get("method")
    write_json(os.path.join(work, "audit.json"), report)
    write_json(os.path.join(out, "audit_report.json"), report)
    archive = os.path.join(work, "audits", L.sha256_text(d["text"])[:16])
    os.makedirs(archive, exist_ok=True)
    write_json(os.path.join(archive, "audit_report.json"), report)
    write_text(os.path.join(archive, "draft.md"), d["text"])
    write_text(os.path.join(out, "audit_report.md"), R.render_audit_md(report, ctx["lang"]))
    log("audit gate=%s errors=%d warnings=%d"
        % (report["gate"], report["summary"]["errors"], report["summary"]["warnings"]))
    for m in report["must_fix"][:8]:
        log("  FIX %s/%s %s" % (m["rule"], m["code"], m["message"][:150]))
    return report


PROSE_STUB = re.compile(r"(?:only a stub|(?:draft |text )?placeholder|lorem ipsum.*|TBD|TODO\b.*|待补充|待撰写|占位)[.!。…\s]*", re.I)


def _prose_gaps(ctx, res):
    """Reasons the delivery has no usable prose yet.

    Tables and ledgers are support material; the deliverable is the writing. A
    result that carries a perfect ledger and an empty section must not be able to
    reach `success`.
    """
    gaps = []
    parts = (res.get("result") or {}).get("parts") or {}
    required = ctx.get("required_parts") or L.PART_ORDER
    for name in required:
        info = parts.get(name) or {}
        text = (info.get("text") or "").strip()
        if not info.get("present") or not text:
            gaps.append("缺少 %s 部分（%s）。" % (name, L.PART_LABEL.get(ctx["lang"], {}).get(name, name)))
        else:
            paragraphs = L.split_paragraphs(text)
            if not any(paragraph.strip() and not L.is_heading_line(paragraph) and
                       not paragraph.lstrip().startswith("|") and
                       not PROSE_STUB.fullmatch(L.strip_md(paragraph).strip())
                       for paragraph in paragraphs):
                gaps.append("%s 部分不足一段成文文字。" % name)
    clean = (res.get("introduction_related_work") or "").strip()
    if not clean:
        gaps.append("introduction_related_work.md 没有正文。")
    return gaps


def stage_finalize(case, ctx, work, out, audit):
    _load_draft(ctx)
    # The style check belongs to the rendered body. Citation identity still
    # resolves against the source numbering and the unconverted working draft.
    A.resolve_draft(ctx)
    Q.renumber(ctx)
    if (audit.get("draft_sha256") != L.sha256_text(ctx["draft"]["text"])
            or audit.get("citation_style_body_sha256") != L.sha256_text(ctx.get("render_text") or ctx["draft"]["body_text"])):
        audit = stage_audit(case, ctx, work, out, for_delivery=True)
        Q.renumber(ctx)
    # Check the draft that is actually being delivered, even for direct callers.
    audit["semantic_review"] = Q.semantic_review(ctx)
    audit["gap_assessments"] = Q.gap_assessments(ctx)
    res, clean, cited_ids, entries = _assemble(case, ctx, work, out, audit)
    _fill_contract(case, res, work=work)
    pending = list((audit.get("semantic_review") or {}).get("issues") or [])
    unresolved = res["uncertainty"]
    if unresolved["unresolved_citations"] or unresolved["ambiguous_citations"]:
        pending.append("部分引用仍未唯一定位到文献身份。")
    pending.extend("必填结果尚未完成：%s" % field for field in res.get("inputs", {}).get("contract_filling", {}).get("unfilled", []))
    pending.extend("空白 %s 的证据覆盖复核尚未完成。" % row["gap_id"]
                   for row in audit.get("gap_assessments", []) if not row["valid"])
    pending.extend(ctx["requirements"]["conflicts"])
    if not ctx["manuscript"].get("chars"):
        pending.append("缺少主稿，本文贡献无法核实。")
    pending.extend("账本 %s 缺失或格式错误。" % kind for kind, errors in ctx["ledger_problems"].items() if errors)
    # Ledgers are scaffolding. A delivery whose tables are complete but whose
    # prose is absent has not delivered the thing that was asked for.
    prose_gaps = _prose_gaps(ctx, res)
    pending.extend("正文尚无可交付的文字：%s" % item for item in prose_gaps)
    res["review"] = audit.get("semantic_review")
    if not ctx["library"]["entries"] and ctx["manuscript"].get("path", "").lower().endswith(".pdf"):
        pending.append("PDF 文献库为空，请确认参考文献抽取结果。")
    if pending:
        res["status"]["limits"].extend(pending)
        if res["status"]["state"] == "success":
            res["status"]["state"] = "partial"
            res["status"]["reason"] = "已交付可编辑稿件，仍有任务要求或证据复核待完成。"

    write_text(os.path.join(out, "introduction_related_work.md"), clean)
    write_text(os.path.join(out, "related_work_table.md"),
               R.render_group_table(ctx["ledgers"]["groups"].get("groups") or [], entries, ctx["lang"]))
    write_text(os.path.join(out, "contribution_table.md"),
               R.render_contribution_table(ctx["ledgers"]["contributions"].get("contributions") or [],
                                           ctx["lang"]))
    write_json(os.path.join(out, "citation_map.json"),
               {"case_id": case["case_id"], "items": res["citation_map"],
                "n_distinct_refs": len(cited_ids)})
    style = ctx["target_citation_style"]
    render_style = (ctx.get("render_style") or "").strip().lower()
    numbered = res["result"].get("reference_numbering") or {}
    if not render_style:
        m_style, r_style = L.normalize_citation_style(style)
        if r_style:
            render_style = r_style
        elif (m_style or style) == "numeric" and ctx["lang"] == "en":
            render_style = "ieee"
        elif (m_style or style) == "numeric":
            render_style = "gbt7714"
        elif (m_style or style) == "author-year":
            render_style = "apa7"
        else:
            render_style = "gbt7714"
    if cited_ids:
        write_text(os.path.join(out, "refs_cited.bib"),
                   R.render_reference_block([entries[r] for r in cited_ids if r in entries], "bibtex"))
        write_text(os.path.join(out, "refs_cited.txt"),
                   R.render_reference_block([entries[r] for r in cited_ids if r in entries],
                                            render_style, numbered))
        res["artifacts"]["refs_cited_style"] = render_style
    else:
        write_text(os.path.join(out, "refs_cited.bib"), "")
        write_text(os.path.join(out, "refs_cited.txt"), "")
    res["artifacts"]["primary_delivery"] = "introduction_related_work.md"
    if cited_ids:
        reference_text = L.read_text(os.path.join(out, "refs_cited.txt")).strip()
        combined = clean.rstrip() + "\n\n## References\n\n" + reference_text + "\n"
        write_text(os.path.join(out, "introduction_with_references.md"), combined)
        res["artifacts"]["manuscript_with_references"] = "introduction_with_references.md"
        if ctx.get("output_numbers_by_ref"):
            # A new numbering namespace is usable with its bibliography attached.
            res["artifacts"]["primary_delivery"] = "introduction_with_references.md"
            res["result"]["citation_delivery"] = {
                "body": "introduction_related_work.md", "references": "refs_cited.txt",
                "combined": "introduction_with_references.md",
                "original_to_output_numbers": ctx.get("renumbering", {}),
            }
        markers = L.parse_citations(clean)
        if ctx["target_citation_style"] == "numeric" and all(m["kind"] == L.CITE_KIND_NUMERIC for m in markers):
            rendered_numbers = {int(number) for number in re.findall(r"(?m)^\[(\d+)\]", reference_text)}
            body_numbers = {num for marker in markers for num in marker["nums"]}
            if rendered_numbers != body_numbers or rendered_numbers != set(numbered.values()):
                res["status"]["state"] = "partial"
                res["status"]["limits"].append("交付正文与文献表编号尚未完全对应。")
    else:
        previous = os.path.join(out, "introduction_with_references.md")
        if os.path.isfile(previous):
            os.unlink(previous)
    for kind, spec in L.LEDGER_SPEC.items():
        p = os.path.join(work, "ledgers", spec["file"])
        if os.path.isfile(p):
            shutil.copy2(p, os.path.join(out, spec["file"]))
    source_map = Q.delivery_sources(ctx, clean, numbered)
    if source_map["unmapped_claims"]:
        res["status"]["state"] = "partial"
        res["status"]["limits"].append("部分复核论断无法对应最终正文，请更新复核后重新交付。")
    write_json(os.path.join(out, "source-map.json"), source_map)
    res["artifacts"]["source_map"] = "source-map.json"
    res["artifacts"]["body_sha256"] = source_map["body_sha256"]
    write_json(os.path.join(out, "result.json"), res)
    st = res["status"]
    log("finalize state=%s gate=%s chars=%d refs=%d groups=%d gaps=%d contribs=%d"
        % (st["state"], st["gate"], res["result"]["chars"], res["result"]["n_distinct_refs"],
           res["result"]["n_groups"], res["result"]["n_gaps"], res["result"]["n_contributions"]))
    return res


# --------------------------------------------------------------------------- #
# main
# --------------------------------------------------------------------------- #

def _parse_parts_arg(raw):
    s = (raw or "all").strip().lower()
    if not s or s == "all":
        return list(L.PART_ORDER)
    parts = [p.strip() for p in re.split(r"[,;\s]+", s) if p.strip() in L.PART_ORDER]
    return parts or list(L.PART_ORDER)


def main(argv=None):
    ap = argparse.ArgumentParser(description="introduction / related-work writing skill")
    ap.add_argument("--input", default="/input", help="input directory (case.json, task.md, materials)")
    ap.add_argument("--out", default="/app/output", help="output directory")
    ap.add_argument("--work", default="/app/work", help="work directory")
    ap.add_argument("--stage", default="auto", choices=["auto", "plan", "audit", "finalize"])
    ap.add_argument("--parts", default="all", help="all or comma-separated subset of background,related_work,gap,contributions")
    ap.add_argument("--version", action="store_true")
    a = ap.parse_args(argv)
    if a.version:
        print(SKILL_VERSION)
        return 0

    t0 = time.time()
    input_dir, out, work = a.input, a.out, a.work
    if not os.path.isdir(input_dir):
        for cand in ("/app/input", "./input", "."):
            if os.path.isdir(cand):
                input_dir = cand
                break
    os.makedirs(out, exist_ok=True)
    os.makedirs(work, exist_ok=True)
    req_parts = _parse_parts_arg(a.parts) if a.parts != "all" else None
    log("intrograph %s stage=%s input=%s out=%s work=%s"
        % (SKILL_VERSION, a.stage, input_dir, out, work))

    case = load_case(input_dir)
    log("case_id=%s task=%r" % (case["case_id"], (case["task"] or "")[:90]))
    for p in case["problems"]:
        log("WARN %s" % p)

    try:
        if a.stage in ("auto", "plan"):
            ctx = stage_plan(case, input_dir, work, out, required_parts=req_parts)
        else:
            # rebuild the context from what plan left on disk
            ctx = _rebuild_ctx(case, input_dir, work, required_parts=req_parts)
    except Exception:
        log("FATAL during plan:\n" + traceback.format_exc()[-1600:])
        res = {"case_id": case["case_id"], "status": {"state": "failed",
               "reason": "plan crashed: %s" % traceback.format_exc()[-400:], "limits": [], "gate": None},
               "skill": {"name": "intrograph", "version": SKILL_VERSION}, "log": LOG[:]}
        _fill_contract(case, res, work=work)
        write_json(os.path.join(out, "result.json"), res)
        return 2

    try:
        if a.stage == "plan":
            return 0
        audit = stage_audit(case, ctx, work, out, for_delivery=a.stage in ("auto", "finalize"))
        if a.stage in ("auto", "finalize"):
            if not (ctx["draft"]["text"] or "").strip():
                log("no draft yet; audit written, result.json left at the partial state written by plan")
                return 0
            stage_finalize(case, ctx, work, out, audit)
        return 0
    except Exception:
        log("FATAL:\n" + traceback.format_exc()[-1600:])
        p = os.path.join(out, "result.json")
        try:
            res = json.loads(L.read_text(p))
        except Exception:
            res = {"case_id": case["case_id"]}
        res.setdefault("status", {})
        res["status"]["state"] = "failed"
        res["status"]["reason"] = "crash during audit/finalize: %s" % traceback.format_exc()[-400:]
        write_json(p, res)
        return 2
    finally:
        log("done in %.1fs" % (time.time() - t0))


def _rebuild_ctx(case, input_dir, work, required_parts=None):
    """Recreate the context for a later stage without redoing discovery."""
    lib_p = os.path.join(work, "library.json")
    ms_p = os.path.join(work, "manuscript_index.json")
    if not (os.path.isfile(lib_p) and os.path.isfile(ms_p)):
        raise RuntimeError("no plan state under %s; run --stage plan first" % work)
    library = json.loads(L.read_text(lib_p))
    library.setdefault("sources", [])
    library.setdefault("fallback", "unknown")
    library.setdefault("log", [])
    msj = json.loads(L.read_text(ms_p))
    text = msj.pop("manuscript_text", None) or msj.pop("text_head", "")
    manuscript = msj
    manuscript["text"] = text
    manuscript.setdefault("numbers", [])
    manuscript.setdefault("reflist", [])
    manuscript.setdefault("sections", [])
    manuscript.setdefault("figures", [])
    manuscript.setdefault("tables", [])
    manuscript.setdefault("equations", [])
    manuscript.setdefault("keywords", [])
    manuscript.setdefault("abstract", "")
    manuscript.setdefault("all_materials", [])
    # the full numbers index is rebuilt from the material's snapshot when available
    if not manuscript["numbers"]:
        for p in (manuscript.get("all_materials") or []):
            try:
                manuscript["numbers"] = sorted(set(manuscript["numbers"]) | set(
                    L.number_keys_of(L.read_text(p))))
            except OSError:
                pass
    state = {}
    sp = os.path.join(work, "state.json")
    if os.path.isfile(sp):
        try:
            state = json.loads(L.read_text(sp))
        except Exception:
            state = {}
    lang = state.get("lang") or manuscript.get("lang") or "zh"
    style = state.get("style") or "numeric"
    render_style = state.get("render_style") or ""
    effective_task = state.get("effective_task") or case.get("task") or ""
    case["requirements"] = Q.requirements(case, case["task_text"])
    req_parts = required_parts or state.get("required_parts") or L.PART_ORDER
    intent = state.get("intent") or {"intents": ["draft"], "mode": "draft"}
    return _build_ctx(case, work, manuscript, library, lang, style, intent,
                      render_style=render_style, effective_task=effective_task, required_parts=req_parts)


if __name__ == "__main__":
    sys.exit(main())
