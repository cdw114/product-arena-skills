#!/usr/bin/env python3
"""
papertrans.cli — single entry point for the whole workflow.

  python -m papertrans.cli run  INPUT.pdf --out OUT_DIR [--lang zh] [--max-pages N] [--case case.json]
      Phase 1 only: parse → segment → glossary candidates → (optional reviewed glossary) → batches
  python -m papertrans.cli verify OUT_DIR   (after translations.json exists)
  python -m papertrans.cli assemble OUT_DIR
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

from . import assemble as A
from . import contract as C
from . import glossary as G
from . import parse as P
from . import review as R
from . import scope as Q
from . import segment as S
from . import translate as T
from . import verify as V


def phase_prepare(pdf: Path | None, out: Path, lang: str | None = None, max_pages: int | None = None,
                  case: Path | None = None, budget_tokens: int = 3000, glossary_top: int = 40,
                  reviewed: Path | None = None, include_references: bool = False, ocr_dir: Path | None = None,
                  selectors: dict | None = None, corrections: Path | None = None) -> dict:
    t0 = time.time()
    out.mkdir(parents=True, exist_ok=True)
    if case is not None:
        resolved = C.resolve_case_inputs(case, pdf)
        pdf_path = resolved["pdf"]
        case_data = resolved["case"]
        effective_lang = lang or resolved["lang"] or "zh"
        base_scope = dict(resolved["scope"]) if resolved["scope"] else {}
        if selectors is None:
            effective_selectors = base_scope
        elif any(selectors.get(k) for k in ("sections", "tables", "figures", "pages", "segments")):
            effective_selectors = selectors
        elif selectors.get("exclude_segments"):
            merged_ex = [*base_scope.get("exclude_segments", []), *selectors["exclude_segments"]]
            effective_selectors = {**base_scope, "exclude_segments": merged_ex}
        else:
            effective_selectors = base_scope
    else:
        if pdf is None:
            raise ValueError("either PDF path or --case must be provided")
        pdf_path = Path(pdf)
        case_data = {}
        effective_lang = lang or "zh"
        effective_selectors = selectors or {}
    doc = P.parse_pdf(pdf_path, max_pages=max_pages, ocr_dir=ocr_dir)
    (out / "doc.json").write_text(json.dumps(doc, ensure_ascii=False, indent=1), encoding="utf-8")
    seg = S.segment_document(doc, include_references=include_references)
    if corrections:
        S.correct_source(seg, _read_json(corrections))
    Q.select(seg, effective_selectors)
    seg.setdefault("coverage_manifest", [{"id": s["id"], "locators": s.get("locators", [])} for s in seg["segments"]])
    seg["batches"] = S.make_batches(seg["segments"], budget_tokens)
    (out / "segments.json").write_text(json.dumps(seg, ensure_ascii=False, indent=1), encoding="utf-8")
    cands = G.extract_candidates(seg["segments"], glossary_top)
    gl = G.build_glossary(cands, effective_lang)
    gl_with_case = G.merge_case_glossary(gl, case_data) if case_data else gl
    (out / "glossary_candidates.json").write_text(json.dumps(gl_with_case, ensure_ascii=False, indent=1), encoding="utf-8")
    # glossary to enforce: reviewed file wins; else candidates (+ any case-supplied terms)
    gl_notes: list[str] = []
    if reviewed and not Path(reviewed).exists():
        gl_notes.append(f"reviewed glossary not found: {reviewed} — using candidates (no locked terms)")
    gl_used = G.load_glossary(reviewed) if reviewed and Path(reviewed).exists() else gl_with_case
    (out / "glossary_effective.json").write_text(json.dumps(gl_used, ensure_ascii=False, indent=1), encoding="utf-8")
    errs = G.validate_glossary(gl_used)
    if not G.active_terms(gl_used):
        gl_notes.append("no approved/keep terms in glossary — term locking is OFF for this run (translate still protects NUM/CITE/REF/MATH)")
    info = G.apply_glossary(seg["segments"], gl_used)
    seg["glossary_hits"] = info["hits_per_segment"]
    (out / "segments.json").write_text(json.dumps(seg, ensure_ascii=False, indent=1), encoding="utf-8")
    tb = T.build_batches(seg, gl_used, out / "batches", effective_lang)
    # per-batch request skeleton for the agent to fill
    for b in seg["batches"]:
        req = {"batch_id": b["id"], "input": f"batches/{b['id']}.json", "output": "translations.json",
               "segment_ids": b["segment_ids"], "status": "pending"}
        (out / "batches" / f"{b['id']}.status.json").write_text(json.dumps(req, ensure_ascii=False, indent=1), encoding="utf-8")
    plan = {
        "source": str(pdf_path), "out_dir": str(out), "lang": effective_lang, "n_pages": doc["n_pages"], "parser": doc["backend"],
        "warnings": doc["warnings"], "title": doc.get("title"), "ocr_pages": doc.get("ocr_pages", []),
        "n_segments": seg["n_segments"], "role_counts": seg["role_counts"], "n_batches": len(seg["batches"]),
        "batch_ids": [batch["id"] for batch in seg["batches"]],
        "n_placeholders": tb["total_placeholders"], "glossary_candidates": len(gl_with_case), "glossary_active": len(info["terms"]),
        "glossary_errors": errs, "excluded_blocks": len(seg["excluded_blocks"]),
        "glossary_notes": gl_notes,
        "case_path": str(case.resolve()) if case else None,
        "scope": seg.get("scope", {}),
        "source_issues": [{"id": s["id"], "locators": s["locators"], "fragment": s["flags"]["source_formula_incomplete"]}
                          for s in seg["segments"] if "source_formula_incomplete" in s["flags"]],
        "request_budget_estimate": 1 + 2 * len(seg["batches"]) + 1,
        "elapsed_s": round(time.time() - t0, 2),
    }
    (out / "plan.json").write_text(json.dumps(plan, ensure_ascii=False, indent=1), encoding="utf-8")
    return plan


def _read_json(path: Path) -> dict:
    data = json.loads(path.read_text(encoding="utf-8-sig"))
    if not isinstance(data, dict):
        raise ValueError(f"expected a JSON object in {path}")
    return data


def _read_translations(path: Path) -> dict:
    tr = _read_json(path) if path.is_file() else {}
    if isinstance(tr, dict) and "translations" in tr and isinstance(tr["translations"], dict):
        tr = tr["translations"]
    return tr


def _effective_glossary(out: Path) -> dict:
    effective = out / "glossary_effective.json"
    reviewed = out / "glossary_reviewed.json"
    if effective.is_file():
        if reviewed.is_file() and reviewed.stat().st_mtime > effective.stat().st_mtime + 1.0:
            print("[warning] glossary_reviewed.json is newer than glossary_effective.json; re-run prepare --reviewed to lock updated terms", file=sys.stderr)
        return G.load_glossary(effective)
    return G.load_glossary(reviewed if reviewed.exists() else out / "glossary_candidates.json")


def _verification(out, seg, tr, marks, gl, lang):
    res = V.verify(seg["segments"], tr, marks, gl, lang, R.read_reviews(out / "semantic_review.json"))
    expected = {item["id"] for item in seg.get("coverage_manifest", [])}
    actual = {s["id"] for s in seg["segments"]}
    lost = sorted(expected - actual)
    unexpected = sorted(actual - expected) if expected else []
    res["summary"]["scope_coverage"] = {"expected": len(expected), "present": len(expected & actual),
                                      "missing": lost, "unexpected": unexpected}
    if lost or unexpected:
        seg.setdefault("scope", {}).setdefault("unresolved", []).append(
            {"kind": "coverage", "selector": lost + unexpected, "reason": "manifest_mismatch"})
    (out / "verify.json").write_text(json.dumps(res, ensure_ascii=False, indent=1), encoding="utf-8")
    R.write_report(out / "review.md", res, seg.get("scope", {}))
    return res


def phase_merge_translations(out: Path, inputs: list[str]) -> dict:
    out.mkdir(parents=True, exist_ok=True)
    tr_path = out / "translations.json"
    merged = _read_translations(tr_path) if tr_path.is_file() else {}
    for src in inputs:
        raw_text = sys.stdin.read() if src == "-" else Path(src).read_text(encoding="utf-8-sig")
        data = json.loads(raw_text)
        if not isinstance(data, dict):
            raise ValueError(f"expected JSON object in {src}")
        if "translations" in data and isinstance(data["translations"], dict):
            data = data["translations"]
        for k, v in data.items():
            if isinstance(v, str):
                merged[k] = v
    tr_path.write_text(json.dumps({"translations": merged}, ensure_ascii=False, indent=1), encoding="utf-8")
    batches_done = []
    batch_dir = out / "batches"
    if batch_dir.is_dir():
        for st_file in sorted(batch_dir.glob("B*.status.json")):
            st = _read_json(st_file)
            sids = st.get("segment_ids", [])
            if sids and all(isinstance(merged.get(sid), str) and merged.get(sid, "").strip() for sid in sids):
                st["status"] = "done"
                st_file.write_text(json.dumps(st, ensure_ascii=False, indent=1), encoding="utf-8")
                batches_done.append(st.get("batch_id", st_file.stem))
    return {"translations_file": str(tr_path), "n_translated": len(merged), "batches_done": batches_done}


def phase_record_change(out: Path, step: str, segments: list[str], reason: str,
                        before: str = "", after: str = "") -> dict:
    out.mkdir(parents=True, exist_ok=True)
    path = out / "change_records.json"
    records = json.loads(path.read_text(encoding="utf-8-sig")) if path.is_file() else []
    if not isinstance(records, list):
        records = []
    rec: dict = {"step": step, "segments": segments, "reason": reason}
    if before:
        rec["before"] = before
    if after:
        rec["after"] = after
    records.append(rec)
    path.write_text(json.dumps(records, ensure_ascii=False, indent=2), encoding="utf-8")
    return {"total_records": len(records), "latest": rec}


def phase_verify(out: Path, lang: str, translations: Path | None = None) -> dict:
    seg = _read_json(out / "segments.json")
    tr = _read_translations(translations or (out / "translations.json"))
    marks = _read_json(out / "batches" / "marks.json")
    res = _verification(out, seg, tr, marks, _effective_glossary(out), lang)
    return res["summary"]


def phase_assemble(out: Path, lang: str, case: Path | None = None, publish: Path | None = None) -> dict:
    seg = _read_json(out / "segments.json")
    tr = _read_translations(out / "translations.json")
    marks = _read_json(out / "batches" / "marks.json")
    gl = _effective_glossary(out)
    ver = _verification(out, seg, tr, marks, gl, lang)
    doc = _read_json(out / "doc.json")
    plan_path = out / "plan.json"
    case_path = _read_json(plan_path).get("case_path") if plan_path.is_file() else None
    case = case or (Path(case_path) if case_path else None)
    case_d = C.read_case(case)
    res = A.assemble(seg, tr, ver, marks, gl, doc, out, case_d, lang,
                     A.references_markdown(seg.get("excluded_blocks", [])), publish_dir=publish)
    return res


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="papertrans.cli", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("prepare", help="parse → segment → glossary → batches")
    r.add_argument("pdf", nargs="?", default=None, help="input PDF (optional if discoverable from --case)")
    r.add_argument("--out", required=True)
    r.add_argument("--lang", default=None)
    r.add_argument("--max-pages", type=int, default=None)
    r.add_argument("--case", default=None)
    r.add_argument("--budget-tokens", type=int, default=3000)
    r.add_argument("--glossary-top", type=int, default=40)
    r.add_argument("--reviewed", default=None, help="reviewed glossary json to enforce")
    r.add_argument("--include-references", action="store_true")
    r.add_argument("--ocr-dir", default=None, help="dir with P{n}.txt OCR text for text-less pages")
    r.add_argument("--scope", type=Path, help="JSON file with sections/tables/pages/segments selectors")
    r.add_argument("--section", action="append", help="section number or exact extracted heading")
    r.add_argument("--table", action="append", help="table label, e.g. 2 or S1")
    r.add_argument("--figure", action="append", help="figure caption label, e.g. 4 or S1")
    r.add_argument("--pages", action="append", help="page or range, e.g. 2-4")
    r.add_argument("--segments", action="append", help="stable segment ID or inclusive range, e.g. S003..S005")
    r.add_argument("--exclude-segments", action="append", help="segment ID or range to exclude (e.g. S010 or S010,S015)")
    r.add_argument("--source-corrections", type=Path, help="PDF-verified transcriptions keyed by stable segment ID")
    mt = sub.add_parser("merge-translations", help="safely merge batch translation JSON files into translations.json")
    mt.add_argument("out")
    mt.add_argument("inputs", nargs="+", help="JSON files (or '-' for stdin) mapping segment_id -> translation")
    rc = sub.add_parser("record-change", help="append an entry to change_records.json")
    rc.add_argument("out")
    rc.add_argument("--step", required=True)
    rc.add_argument("--segments", required=True, help="comma-separated segment IDs")
    rc.add_argument("--reason", required=True)
    rc.add_argument("--before", default="")
    rc.add_argument("--after", default="")
    v = sub.add_parser("verify", help="run deterministic checks on translations.json")
    v.add_argument("out")
    v.add_argument("--lang", default="zh")
    v.add_argument("--translations", default=None)
    a = sub.add_parser("assemble", help="back-fill terms and write bilingual.md / result.json")
    a.add_argument("out")
    a.add_argument("--lang", default="zh")
    a.add_argument("--case", default=None)
    a.add_argument("--publish", default=None, help="copy final deliverables to directory (e.g. /app/output)")
    a.add_argument("--validate-contract", action="store_true", help="exit non-zero if output_contract errors exist")
    args = ap.parse_args(argv)
    if args.cmd == "prepare":
        exclude_list = [x.strip() for raw in (args.exclude_segments or []) for x in raw.split(",") if x.strip()]
        selectors = {key: values for key, values in (("sections", args.section), ("tables", args.table),
                                                     ("figures", args.figure), ("pages", args.pages),
                                                     ("segments", args.segments),
                                                     ("exclude_segments", exclude_list or None)) if values}
        if args.scope and selectors:
            ap.error("use --scope or the explicit --section/--table/--pages/--segments options")
        selectors = _read_json(args.scope) if args.scope else selectors or None
        plan = phase_prepare(Path(args.pdf) if args.pdf else None, Path(args.out), args.lang, args.max_pages,
                             Path(args.case) if args.case else None, args.budget_tokens, args.glossary_top,
                             Path(args.reviewed) if args.reviewed else None, args.include_references,
                             Path(args.ocr_dir) if args.ocr_dir else None, selectors, args.source_corrections)
        print(json.dumps(plan, ensure_ascii=False, indent=1))
        return 0
    if args.cmd == "merge-translations":
        info = phase_merge_translations(Path(args.out), args.inputs)
        print(json.dumps(info, ensure_ascii=False, indent=1))
        return 0
    if args.cmd == "record-change":
        sids = [x.strip() for x in args.segments.split(",") if x.strip()]
        info = phase_record_change(Path(args.out), args.step, sids, args.reason, args.before, args.after)
        print(json.dumps(info, ensure_ascii=False, indent=1))
        return 0
    if args.cmd == "verify":
        s = phase_verify(Path(args.out), args.lang, Path(args.translations) if args.translations else None)
        print(json.dumps(s, ensure_ascii=False, indent=1))
        return 0 if s["verdicts"]["fail"] == 0 else 2
    if args.cmd == "assemble":
        res = phase_assemble(Path(args.out), args.lang, Path(args.case) if args.case else None,
                             Path(args.publish) if args.publish else None)
        cerrs = res.get("uncertainty", {}).get("contract_errors", [])
        print(json.dumps({"status": res["status"], "summary": res["summary"],
                          **({"contract_errors": cerrs} if cerrs else {})}, ensure_ascii=False, indent=1))
        return 2 if (args.validate_contract and cerrs) else 0
    return 1


if __name__ == "__main__":
    sys.exit(main())
