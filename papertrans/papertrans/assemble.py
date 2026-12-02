#!/usr/bin/env python3
"""
papertrans.assemble — Restore placeholders (TERM → locked target), emit bilingual deliverables.

Outputs (under --out-dir):
  bilingual.md        — 段落级中英对照，每段带 [Sxxx | role | p.N | bbox | verdict] 定位头
  bilingual.json      — [{id, page, bbox, role, source, target, verdict, issues, marks:[{ph,kind,src,tgt}]}]
  result.json         — 平台要求的结构化结果（status/sources/uncertainty/change_records…）
  glossary_used.json  — 术语表 + 每术语出现次数与一致性结果
  references.md       — 未翻译的参考文献块（原样保留）
Term back-fill: a TERM placeholder restored by `restore()` yields the SOURCE string; here we instead
replace it with the locked TARGET (or keep source if status=keep). After back-fill we assert that
no locked source surface remains in the target text → term consistency is checked, not assumed.
"""
from __future__ import annotations

import json
import re
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .protect import marks_from_json, PLACEHOLDER_RE, localize_ref, term_pattern, localize_quantity, duplicated_quantity_suffix
from . import contract
from .scope import _parse_pages

ROLE_ZH = {"title": "标题", "heading": "小标题", "abstract": "摘要", "body": "正文",
           "caption": "图表题注", "equation": "公式", "list": "列表",
           "footnote": "脚注", "table": "表格", "reference": "参考文献"}


def backfill(target_raw: str, marks_json: list[dict], glossary: dict[str, Any],
             lang: str = "zh") -> tuple[str, list[dict], list[dict]]:
    """Replace placeholders in the raw translation: TERM → locked target; REF → localized ref; others → original."""
    marks = marks_from_json(marks_json)
    by_ph = {m.surface: m for m in marks}
    log: list[dict] = []
    issues: list[dict] = []

    def _render(ph_text: str) -> tuple[Any, str]:
        mk = by_ph.get(ph_text)
        if mk is None:
            return None, ph_text
        if mk.kind == "TERM":
            t = glossary.get(mk.term_id, {})
            tgt = (t.get("target") or "").strip()
            if t.get("status") == "keep" or not tgt:
                log.append({"ph": mk.surface, "kind": "TERM", "src": mk.original, "tgt": mk.original, "action": "keep"})
                return mk, mk.original
            log.append({"ph": mk.surface, "kind": "TERM", "src": mk.original, "tgt": tgt, "action": "backfill"})
            return mk, tgt
        if mk.kind == "REF":
            loc = localize_ref(mk.original, lang)
            action = "localize" if loc != mk.original else "restore"
            log.append({"ph": mk.surface, "kind": "REF", "src": mk.original, "tgt": loc, "action": action})
            return mk, loc
        localized = localize_quantity(mk.original, lang) if mk.kind == "NUM" else mk.original
        log.append({"ph": mk.surface, "kind": mk.kind, "src": mk.original, "tgt": localized, "action": "restore"})
        return mk, localized

    parts: list[str] = []
    pos = 0
    prev_end: int | None = None
    prev_mark: Any = None
    prev_rendered = ""
    for m in PLACEHOLDER_RE.finditer(target_raw):
        parts.append(target_raw[pos:m.start()])
        mk, rendered = _render(m.group(0))
        if (prev_end is not None and m.start() == prev_end and prev_mark is not None and mk is not None
                and prev_mark.end < mk.start
                and prev_rendered and rendered
                and prev_rendered[-1].isascii() and prev_rendered[-1].isalnum()
                and rendered[0].isascii() and rendered[0].isalnum()):
            parts.append(" ")
        parts.append(rendered)
        pos = m.end()
        if (lang == "zh" and mk is not None and mk.kind == "TERM" and rendered.endswith("项")
                and re.match(r"项(?=$|[\s，。；、和或及与等）)])", target_raw[pos:])):
            pos += 1
            log[-1]["trimmed_suffix"] = "项"
        if mk is not None and mk.kind == "NUM":
            duplicate = duplicated_quantity_suffix(mk.original, rendered, target_raw[pos:], lang)
            if duplicate:
                pos += len(duplicate)
                log[-1]["trimmed_suffix"] = duplicate
        prev_end, prev_mark, prev_rendered = m.end(), mk, rendered
    parts.append(target_raw[pos:])
    out = "".join(parts)
    # Collapse duplicate parenthetical abbreviation when locked target already includes it, e.g. "单元（GELU）（GELU）"
    for tgt_val in {m["tgt"] for m in log if m.get("kind") == "TERM" and m.get("action") == "backfill"}:
        m_abbr = re.search(r"[（(]([A-Za-z0-9\-]{2,16})[）)]\s*$", tgt_val)
        if m_abbr:
            out = re.sub(re.escape(tgt_val) + r"\s*[（(]" + re.escape(m_abbr.group(1)) + r"[）)]", tgt_val, out)
    leftover = PLACEHOLDER_RE.findall(out)
    if leftover:
        issues.append({"type": "placeholder_leftover", "severity": "fail", "tokens": sorted(set(leftover))[:5]})
    return out, log, issues


def term_consistency(targets: list[str], glossary: dict[str, Any]) -> dict[str, Any]:
    """For each active term: occurrences of locked target vs. leaked source surfaces in the whole output."""
    approved_targets = sorted(
        {(v.get("target") or "").strip() for v in glossary.values()
         if v.get("status") == "approved" and (v.get("target") or "").strip()},
        key=len, reverse=True,
    )
    report = {}
    for tid, t in glossary.items():
        if t.get("status") not in ("approved", "keep") or not t.get("source"):
            continue
        src_re = re.compile(r"(?<![A-Za-z])(?:" + term_pattern(t["source"]) + r")(?![A-Za-z])", re.I)
        tgt = (t.get("target") or t["source"]).strip()
        if t.get("status") == "approved":
            n_tgt = sum(x.count(tgt) for x in targets)
            # Exclude source occurrences intentionally embedded inside locked bilingual targets (e.g. "随机失活（dropout）", "累积分布函数（CDF）")
            mask_targets = [at for at in approved_targets if src_re.search(at)]
            n_src_leak = 0
            for x in targets:
                cleaned = x
                for at in mask_targets:
                    cleaned = cleaned.replace(at, "")
                n_src_leak += len(src_re.findall(cleaned))
            consistent = (n_src_leak == 0)
        else:
            n_src_leak = sum(len(src_re.findall(x)) for x in targets)
            n_tgt = n_src_leak
            consistent = True
        report[tid] = {"source": t["source"], "target": tgt, "status": t["status"],
                       "n_target": n_tgt, "n_source_leak": n_src_leak, "consistent": consistent}
    n_terms = len(report)
    return {"n_terms": n_terms, "n_consistent": sum(1 for v in report.values() if v["consistent"]),
            "consistency_rate": round(sum(1 for v in report.values() if v["consistent"]) / n_terms, 4) if n_terms else 1.0,
            "terms": report}


def _render_table_markdown(text: str) -> str:
    """Render structured rows and keep any trailing table notes as prose."""
    lines = text.splitlines()
    if not lines:
        return text
    first = next((i for i, line in enumerate(lines) if line.strip()), 0)
    pipe_table = lines[first].strip().startswith("|")
    rows = []
    notes_at = first
    for ln in lines[first:]:
        if pipe_table and ln.strip().startswith("|") and ln.strip().endswith("|"):
            rows.append([cell.strip() for cell in re.split(r"(?<!\\)\|", ln.strip()[1:-1])])
        elif not pipe_table and "\t" in ln:
            rows.append([cell.strip().replace("|", "\\|") for cell in ln.split("\t")])
        else:
            break
        notes_at += 1
    if not rows:
        return text
    ncols = max(len(r) for r in rows)
    if ncols < 2:
        return text
    if pipe_table and len(rows) > 1 and all(re.fullmatch(r":?-{3,}:?", cell) for cell in rows[1]):
        return text
    padded = [r + [""] * (ncols - len(r)) for r in rows]
    md = ["| " + " | ".join(padded[0]) + " |", "| " + " | ".join(["---"] * ncols) + " |"]
    for r in padded[1:]:
        md.append("| " + " | ".join(r) + " |")
    notes = "\n".join(lines[notes_at:]).strip()
    return "\n".join(md) + ("\n\n" + notes if notes else "")


def assemble(seg: dict[str, Any], translations: dict[str, str], verify_res: dict[str, Any], marks: dict[str, list],
              glossary: dict[str, Any], doc_meta: dict[str, Any], out_dir: Path, case: dict[str, Any],
              lang: str = "zh", refs_md: str = "", publish_dir: Path | None = None,
              run: dict | None = None) -> dict[str, Any]:
    out_dir.mkdir(parents=True, exist_ok=True)
    verdict_by_id = {r["id"]: r for r in verify_res["segments"]}
    verbatim = [v for v in seg.get("verbatim_blocks", []) if v.get("role") == "author"]
    author_lines = [v["text"] for v in verbatim]
    rows = []
    for s in seg["segments"]:
        raw = translations.get(s["id"], "")
        v = verdict_by_id.get(s["id"], {})
        if s.get("flags", {}).get("verbatim"):
            final, log, extra_issues = s["text"], [], []
        else:
            final, log, extra_issues = backfill(raw if isinstance(raw, str) else "", marks.get(s["id"], []), glossary, lang=lang)
        issues = list(v.get("issues", []))
        existing_types = {i.get("type") for i in issues}
        for ei in extra_issues:
            if ei.get("type") not in existing_types:
                issues.append(ei)
        verdict = v.get("verdict", "fail")
        if any(i.get("severity") == "fail" for i in issues):
            verdict = "fail"
        elif any(i.get("severity") == "warn" for i in issues) and verdict == "pass":
            verdict = "warn"
        rows.append({"id": s["id"], "page": s["page"], "pages": s.get("pages"), "bbox": s["bbox"], "role": s["role"],
                     "source_blocks": s.get("source_blocks", []), "locators": s.get("locators", []),
                     "verbatim": bool(s.get("flags", {}).get("verbatim")),
                     "source": s["text"], "target": final, "verdict": verdict, "issues": issues,
                     "marks": log,
                     "backfill": [m["tgt"] for m in log if m["kind"] == "TERM"]})
        if s.get("flags", {}).get("table_rows"):
            rows[-1]["table_rows"] = s["flags"]["table_rows"]
        if s.get("flags", {}).get("source_boundary"):
            rows[-1]["source_boundary"] = s["flags"]["source_boundary"]
        if s.get("flags", {}).get("source_formula_annotation") == "unbalanced_formula_delimiters":
            checked = bool(s["flags"].get("literal_source_verified"))
            note = ("原文公式的括号不闭合。已对照原页照录，运算范围仍有歧义。" if checked
                    else "抽取的公式括号不闭合，需对照原页确认。")
            rows[-1]["source_note"] = note
    # term consistency over final targets
    tcons = term_consistency([r["target"] for r in rows], glossary)
    s = verify_res["summary"]
    verdicts = {
        "pass": sum(r["verdict"] == "pass" for r in rows),
        "warn": sum(r["verdict"] == "warn" for r in rows),
        "fail": sum(r["verdict"] == "fail" for r in rows),
    }
    scope = seg.get("scope", {})
    selected_pages = {p for row in rows for p in (row.get("pages") or [row["page"]])}
    requested_pages = {page for item in scope.get("selections", []) if item["kind"] == "pages"
                       for page in _parse_pages(item["selector"])}
    empty_pages = [p for p in doc_meta.get("empty_pages", []) if not scope
                   or p in selected_pages or p in requested_pages]
    non_verbatim = [r for r in rows if not r["verbatim"]]
    missing = set(s["missing"])
    non_verbatim_translated = sum(1 for r in non_verbatim if r["target"].strip() and r["id"] not in missing)
    verbatim_count = len(rows) - len(non_verbatim)
    source_review_pending = [r["id"] for r in rows
                             if any(i["type"] == "source_formula_unreviewed" for i in r["issues"])]
    window_review_pending = {r["id"] for r in rows
                             if any(i["type"] == "time_window_scope_ambiguous" for i in r["issues"])}
    window_review_pending.update(q["id"] for q in verify_res.get("review_queue", [])
                                 if any("shared_time_window" in item["checks"] for item in q["sentences"]))
    status = "failed"
    if rows and (non_verbatim_translated > 0 if non_verbatim else s["n_translated"] > 0):
        incomplete = bool(verdicts["fail"] or scope.get("unresolved") or empty_pages
                          or source_review_pending or window_review_pending)
        status = "partial" if incomplete else "success"
    # ---- bilingual.md
    lines = [f"# {doc_meta.get('title') or case.get('title') or 'Bilingual translation'}"]
    if author_lines:
        lines.append("")
        lines.append("> 作者（按原文保留，不翻译）：" + " · ".join(a.strip() for a in author_lines if a.strip()))
    lines += [
             f"- 源文件: `{doc_meta.get('source')}` · 页数 {doc_meta.get('n_pages')} · 解析后端 {doc_meta.get('backend')}",
             f"- 目标语言: {lang} · 应交付 {s['n_segments']} 段 · 已译 {non_verbatim_translated} 段 · 原样保留 {verbatim_count} 段 · 核验通过 {verdicts['pass']} / 警告 {verdicts['warn']} / 失败 {verdicts['fail']}",
             f"- 占位符完整性: {s['placeholder_integrity']['found']}/{s['placeholder_integrity']['expected']} · 术语一致率: {tcons['consistency_rate']:.0%} ({tcons['n_consistent']}/{tcons['n_terms']}) · 译者标注不确定: {s['unsure_markers']}",
             "", "每段格式：`[段号 | 角色 | 页 | 位置 | 核验]`，原文在前，译文在后。`⟦..⟧` 为保护标记（数字/引用/交叉引用/公式/锁定术语），译文中原样还原。", ""]
    for r in rows:
        pages = ",".join(str(p) for p in (r.get("pages") or [r["page"]]))
        bbox_parts = []
        for loc in r["locators"]:
            bb = [round(float(x), 1) for x in loc["bbox"]] if loc.get("bbox") else "-"
            bbox_parts.append(f"p.{loc['page']} {bb}")
        bbox = " / ".join(bbox_parts)
        if not bbox:
            bbox = ",".join(str(round(float(x), 1)) for x in r["bbox"]) if r["bbox"] else "-"
        flag = {"pass": "✓", "warn": "⚠", "fail": "✗"}[r["verdict"]]
        lines.append(f"### [{r['id']} | {ROLE_ZH.get(r['role'], r['role'])} | p.{pages} | {bbox} | {flag}]")
        lines.append("")
        src_render = _render_table_markdown(r["source"]) if r["role"] == "table" else r["source"]
        boundary = r.get("source_boundary", {})
        if boundary.get("source_fragment"):
            src_render += " " + boundary["source_fragment"]
        tgt_render = (_render_table_markdown(r["target"]) if r["role"] == "table" else r["target"]) if r["target"] else "（未翻译）"
        if r["verbatim"] and r["role"] == "equation":
            lines.extend(["```text", src_render, "```"])
        else:
            lines.append(src_render)
        lines.append("")
        lines.append("（原样保留）" if r["verbatim"] else tgt_render)
        if boundary:
            lines.extend(["", f"> 原文续至 PDF 第 {boundary['continues_on_page']} 页。"])
        if r.get("source_note"):
            lines.extend(["", f"> {r['source_note']}"])
        if r["issues"]:
            iss = "; ".join(f"{i['type']}" + (f"({','.join(map(str, i.get('values', [])))})" if i.get("values") else "") for i in r["issues"])
            lines.append("")
            lines.append(f"> 核验: {iss}")
        lines.append("")
    (out_dir / "bilingual.md").write_text("\n".join(lines), encoding="utf-8")
    (out_dir / "bilingual.json").write_text(json.dumps(rows, ensure_ascii=False, indent=1), encoding="utf-8")
    gl_out = {"terms": glossary, "consistency": tcons["terms"], "consistency_rate": tcons["consistency_rate"]}
    (out_dir / "glossary_used.json").write_text(json.dumps(gl_out, ensure_ascii=False, indent=1), encoding="utf-8")
    if refs_md:
        (out_dir / "references.md").write_text(refs_md, encoding="utf-8")
    # ---- change records (deduplicate auto source_corrections and exact repeats)
    extra_changes_path = out_dir / "change_records.json"
    extra_changes: list[dict] = []
    if extra_changes_path.is_file():
        loaded = json.loads(extra_changes_path.read_text(encoding="utf-8-sig"))
        if isinstance(loaded, list):
            extra_changes = loaded
    merged_changes = [*case.get("change_records", []), *seg.get("change_records", [])]
    auto_src_corr_segs = {
        sid
        for rec in seg.get("change_records", [])
        if str(rec.get("step", "")).replace("-", "_") == "source_correction"
        for sid in rec.get("segments", [])
    }
    seen_exact = {
        (str(r.get("step", "")).replace("-", "_"), tuple(r.get("segments", [])), r.get("before", ""), r.get("after", ""))
        for r in merged_changes
    }
    for rec in extra_changes:
        step_norm = str(rec.get("step", "")).replace("-", "_")
        segs_tuple = tuple(rec.get("segments", []))
        if step_norm == "source_correction" and segs_tuple and set(segs_tuple) <= auto_src_corr_segs:
            continue
        key = (step_norm, segs_tuple, rec.get("before", ""), rec.get("after", ""))
        if key in seen_exact:
            continue
        seen_exact.add(key)
        merged_changes.append(rec)
    # ---- result.json (contract)
    result = {
        "case_id": case.get("case_id"),
        "task": case.get("task"),
        "status": status,
        "target_lang": lang,
        "summary": {
            "segments_total": s["n_segments"], "segments_translated": s["n_translated"],
            "translated_text_segments": non_verbatim_translated,
            "coverage": round(s["n_translated"] / s["n_segments"], 4) if s["n_segments"] else 0,
            "verdicts": verdicts, "placeholder_integrity": s["placeholder_integrity"],
            "term_consistency_rate": tcons["consistency_rate"], "term_count": tcons["n_terms"],
            "unsure_markers": s["unsure_markers"], "issue_counts": s["issue_counts"],
            "duplicate_groups": s["duplicate_groups"],
            "semantic_review": s.get("semantic_review", {}),
            "verbatim_segments": verbatim_count,
            "scope_coverage": s.get("scope_coverage", {}),
        },
        "result": {"bilingual": "bilingual.md", "bilingual_json": "bilingual.json", "glossary": "glossary_used.json",
                   "review_report": "review.md" if (out_dir / "review.md").is_file() else None,
                   "references": "references.md" if refs_md else None},
        "evidence": {
            "source_file": doc_meta.get("source"), "n_pages": doc_meta.get("n_pages"), "parser": doc_meta.get("backend"),
            "title_source": doc_meta.get("title"),
            "authors_verbatim": [{"page": v["page"], "block": v["block"], "text": v["text"]} for v in verbatim],
            "segment_locator": "bilingual.json[].locators",
            "scope": scope,
            "per_segment_verdicts": "verify.json", "per_segment_marks": "bilingual.json[].marks",
        },
        "uncertainty": {
            "untranslated_pages": empty_pages,
            "unresolved_scope": scope.get("unresolved", []),
            "pending_semantic_review": [r["id"] for r in verify_res.get("review_queue", [])],
            "pending_source_review": source_review_pending,
            "source_notes": [{"id": r["id"], "note": r["source_note"], "locators": r["locators"]}
                             for r in rows if r.get("source_note")],
            "missing_segments": s["missing"], "translator_unsure_markers": s["unsure_markers"],
            "warn_segments": [r["id"] for r in rows if r["verdict"] == "warn"],
            "fail_segments": [r["id"] for r in rows if r["verdict"] == "fail"],
            "term_inconsistencies": [k for k, v in tcons["terms"].items() if not v["consistent"]],
            "excluded_blocks_not_translated": [{"page": e["page"], "block": e["block"], "role": e["role"]} for e in seg.get("excluded_blocks", [])][:200],
            "parser_warnings": doc_meta.get("warnings", []),
        },
        "change_records": merged_changes,
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
    }
    if run:
        finish = datetime.now(timezone.utc)
        result["run"] = {**run, "finished_at": finish.isoformat(),
                         "wall_elapsed_s": round((finish - datetime.fromisoformat(run["started_at"])).total_seconds(), 2)}
    contract_errs = contract.project_and_validate(case, result, out_dir)
    if contract_errs:
        result["uncertainty"]["contract_errors"] = contract_errs
        result["summary"]["contract_errors"] = contract_errs
    (out_dir / "result.json").write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    if publish_dir is not None:
        import shutil
        publish_dir = Path(publish_dir)
        publish_dir.mkdir(parents=True, exist_ok=True)
        for fname in ("bilingual.md", "bilingual.json", "glossary_used.json", "verify.json",
                      "review.md", "plan.json", "result.json", "translations.json",
                      "references.md", "glossary_reviewed.json", "run_events.jsonl"):
            src_f = out_dir / fname
            if src_f.is_file():
                shutil.copy2(src_f, publish_dir / fname)
    return result


def references_markdown(excluded: list[dict]) -> str:
    refs = [e for e in excluded if e["role"] == "reference"]
    if not refs:
        return ""
    lines = ["# References（按原文保留，不翻译）", ""]
    for e in refs:
        lines.append(f"- [p.{e['page']} | {e['block']}] {e['text']}")
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    import argparse

    ap = argparse.ArgumentParser(prog="papertrans.assemble")
    ap.add_argument("segments_json")
    ap.add_argument("translations_json")
    ap.add_argument("verify_json")
    ap.add_argument("--marks", required=True)
    ap.add_argument("--glossary", required=True)
    ap.add_argument("--doc", required=True, help="parsed doc.json for metadata")
    ap.add_argument("--case", help="case.json for case_id/task")
    ap.add_argument("--out-dir", required=True)
    ap.add_argument("--lang", default="zh")
    a = ap.parse_args(argv)
    seg = json.loads(Path(a.segments_json).read_text(encoding="utf-8"))
    tr = json.loads(Path(a.translations_json).read_text(encoding="utf-8"))
    if isinstance(tr, dict) and "translations" in tr and isinstance(tr["translations"], dict):
        tr = tr["translations"]
    ver = json.loads(Path(a.verify_json).read_text(encoding="utf-8"))
    marks = json.loads(Path(a.marks).read_text(encoding="utf-8"))
    gl = json.loads(Path(a.glossary).read_text(encoding="utf-8"))
    doc = json.loads(Path(a.doc).read_text(encoding="utf-8"))
    case = json.loads(Path(a.case).read_text(encoding="utf-8")) if a.case and Path(a.case).exists() else {}
    if isinstance(case, dict) and "content" in case and isinstance(case["content"], dict):
        case = case["content"]
    res = assemble(seg, tr, ver, marks, gl, doc, Path(a.out_dir), case, a.lang, references_markdown(seg.get("excluded_blocks", [])))
    print(f"[assemble] status={res['status']} coverage={res['summary']['coverage']} term_consistency={res['summary']['term_consistency_rate']} → {a.out_dir}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
