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
import hashlib
import json
import platform
import re
import sys
import time
from datetime import datetime, timezone
from importlib.metadata import PackageNotFoundError, version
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
from .protect import marks_from_json, restore


def _parser_provenance(backend: str, errors: dict) -> dict:
    distribution = {"pymupdf": "PyMuPDF", "pypdf": "pypdf"}.get(backend)
    try:
        installed = version(distribution) if distribution else None
    except PackageNotFoundError:
        installed = None
    module = sys.modules.get(backend)
    if backend == "pymupdf" and module is None:
        module = sys.modules.get("fitz")
    binding = getattr(module, "__version__", None) or getattr(module, "VersionBind", None)
    engine = getattr(module, "mupdf_version", None) or getattr(module, "VersionFitz", None)
    requirements = Path(__file__).parents[1] / "requirements.txt"
    pin = (re.search(r"(?mi)^pymupdf==([^\s;#]+)", requirements.read_text(encoding="utf-8"))
           if requirements.is_file() else None)
    pinned_version = pin[1] if pin else None
    return {
        "binding_version": binding or installed,
        "distribution_version": installed,
        "engine_version": engine,
        "module_path": getattr(module, "__file__", None),
        "pymupdf_pin": pinned_version,
        "matches_pymupdf_pin": (binding or installed) == pinned_version if backend == "pymupdf" and pinned_version else None,
        "fallback_errors": errors,
    }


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
    plan_path = out / "plan.json"
    digest = hashlib.sha256()
    with pdf_path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            digest.update(chunk)
    run_input = {"pdf_sha256": digest.hexdigest(),
                 "case_id": case_data.get("case_id"), "lang": effective_lang, "selectors": effective_selectors,
                 "scope_expectations": case_data.get("scope_expectations", [])}
    previous = _read_json(plan_path).get("run", {}) if plan_path.is_file() else {}
    same_input = all(previous.get("input", {}).get(k) == run_input[k] for k in ("pdf_sha256", "case_id", "lang"))
    if not same_input and (out / "translations.json").is_file() and _read_translations(out / "translations.json"):
        raise ValueError("This directory contains translations for a different or unidentified paper, case or language; choose a new --out directory.")
    doc = P.parse_pdf(pdf_path, max_pages=max_pages, ocr_dir=ocr_dir)
    (out / "doc.json").write_text(json.dumps(doc, ensure_ascii=False, indent=1), encoding="utf-8")
    seg = S.segment_document(doc, include_references=include_references)
    if corrections:
        S.correct_source(seg, _read_json(corrections))
    Q.select(seg, effective_selectors)
    Q.check_expectations(seg, case_data.get("scope_expectations", []))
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
    started_at = previous.get("started_at") if same_input else None
    if not started_at:
        started_at = datetime.fromtimestamp(t0, timezone.utc).isoformat()
    parser = _parser_provenance(doc["backend"], doc.get("backend_errors", {}))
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
        "source_issues": [{"id": s["id"], "locators": s["locators"],
                           "fragment": s["flags"].get("source_formula_incomplete"),
                           "annotation": s["flags"].get("source_formula_annotation"),
                           "literal_source_verified": bool(s["flags"].get("literal_source_verified")),
                           "needs_page_review": bool(s["flags"].get("source_review_required"))}
                          for s in seg["segments"] if s["flags"].get("source_formula_incomplete")
                          or s["flags"].get("source_review_required") or s["flags"].get("source_formula_annotation")],
        "run": {"started_at": started_at, "input": run_input, "python": platform.python_version(),
                "parser_version": parser["binding_version"], "parser_provenance": parser},
        "request_budget_estimate": 1 + 2 * len(seg["batches"]) + 1,
        "elapsed_s": round(time.time() - t0, 2),
    }
    plan_path.write_text(json.dumps(plan, ensure_ascii=False, indent=1), encoding="utf-8")
    _record_run_event(out, "prepare", elapsed_s=plan["elapsed_s"], n_segments=plan["n_segments"],
                      source_corrections=len(seg.get("change_records", [])))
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


def _record_run_event(out: Path, step: str, **details) -> None:
    """Append a timed event for the run currently described by plan.json."""
    plan_path = out / "plan.json"
    if not plan_path.is_file():
        return
    started_at = _read_json(plan_path).get("run", {}).get("started_at")
    if not started_at:
        return
    event = {"step": step, "started_at": started_at, "at": datetime.now(timezone.utc).isoformat(), **details}
    with (out / "run_events.jsonl").open("a", encoding="utf-8") as f:
        f.write(json.dumps(event, ensure_ascii=False) + "\n")


def _run_summary(out: Path, plan: dict) -> dict:
    run = plan.get("run")
    if not run:
        return {}
    path = out / "run_events.jsonl"
    events = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()] if path.is_file() else []
    events = [event for event in events if event["started_at"] == run["started_at"]]
    merges: dict = {}
    for event in events:
        if event["step"] == "merge_translations":
            counts = merges.setdefault(event["origin"], {"responses": 0, "segments_added": 0, "segments_revised": 0})
            counts["responses"] += event["responses"]
            counts["segments_added"] += len(event["added"])
            counts["segments_revised"] += len(event["revised"])
    verifications = [event for event in events if event["step"] == "verify"]
    return {**run, "events": path.name, "translation_merges": merges,
            "first_verification": verifications[0] if verifications else None,
            "first_complete_verification": next((v for v in verifications if not v["coverage"]["missing"]), None),
            "recorded_review_elapsed_s": sum(event.get("elapsed_s") or 0 for event in events
                                             if event["step"] == "record_change")}


def _verification(out, seg, tr, marks, gl, lang):
    res = V.verify(seg["segments"], tr, marks, gl, lang, R.read_reviews(out / "semantic_review.json"))
    actual = {s["id"] for s in seg["segments"]}
    expected = {item["id"] for item in seg["coverage_manifest"]} if "coverage_manifest" in seg else actual
    lost = sorted(expected - actual)
    unexpected = sorted(actual - expected)
    delivered = actual - set(res["summary"]["missing"])
    res["summary"]["scope_coverage"] = {"expected": len(expected), "present": len(expected & delivered),
                                      "missing": sorted(expected - delivered), "unexpected": unexpected}
    if lost or unexpected:
        seg.setdefault("scope", {}).setdefault("unresolved", []).append(
            {"kind": "coverage", "selector": lost + unexpected, "reason": "manifest_mismatch"})
    (out / "verify.json").write_text(json.dumps(res, ensure_ascii=False, indent=1), encoding="utf-8")
    R.write_report(out / "review.md", res, seg.get("scope", {}))
    _record_run_event(out, "verify", verdicts=res["summary"]["verdicts"], pending_semantic_review=len(res["review_queue"]),
                      issues=res["summary"]["issue_counts"], coverage=res["summary"]["scope_coverage"])
    return res


def phase_merge_translations(out: Path, inputs: list[str], origin: str = "unspecified") -> dict:
    out.mkdir(parents=True, exist_ok=True)
    tr_path = out / "translations.json"
    merged = _read_translations(tr_path) if tr_path.is_file() else {}
    original = dict(merged)
    marks_path = out / "batches" / "marks.json"
    marks = _read_json(marks_path) if marks_path.is_file() else None
    received = set()
    format_recoveries = []
    for src in inputs:
        raw_text = sys.stdin.read() if src == "-" else Path(src).read_text(encoding="utf-8-sig")
        try:
            data = json.loads(raw_text)
        except json.JSONDecodeError as error:
            stripped = raw_text.lstrip()
            data, end = json.JSONDecoder().raw_decode(stripped)
            if not isinstance(data, dict) or stripped[end:].strip() != "}":
                raise error
            format_recoveries.append({"input": src, "reason": "one trailing closing brace",
                                      "source_unchanged": True,
                                      "text_sha256": hashlib.sha256(raw_text.encode("utf-8")).hexdigest()})
        if not isinstance(data, dict):
            raise ValueError(f"expected JSON object in {src}")
        if "translations" in data and isinstance(data["translations"], dict):
            data = data["translations"]
        for k, v in data.items():
            if not isinstance(v, str):
                raise ValueError(f"expected a translation string for {k} in {src}")
            if marks is not None and k not in marks:
                raise ValueError(f"unknown translation segment {k} in {src}; use the current batches")
            merged[k] = v
            received.add(k)
    placeholder_issues = {}
    if marks is not None:
        for sid in sorted(received):
            _, integrity = restore(merged[sid], marks_from_json(marks[sid]))
            issues = {key: integrity[key] for key in ("missing", "unexpected", "duplicated") if integrity.get(key)}
            if issues:
                placeholder_issues[sid] = issues
    tr_path.write_text(json.dumps({"translations": merged}, ensure_ascii=False, indent=1), encoding="utf-8")
    batches_done = _sync_batch_status(out, merged)
    added = sorted(merged.keys() - original.keys())
    revised = sorted(sid for sid in merged.keys() & original.keys() if merged[sid] != original[sid])
    _record_run_event(out, "merge_translations", origin=origin, responses=len(inputs),
                      added=added, revised=revised, placeholder_issue_segments=list(placeholder_issues),
                      format_recoveries=format_recoveries)
    return {"translations_file": str(tr_path), "n_translated": len(merged), "batches_done": batches_done,
            "placeholder_issues": placeholder_issues, "format_recoveries": format_recoveries}


def _sync_batch_status(out: Path, translations: dict) -> list[str]:
    batches_done = []
    batch_dir = out / "batches"
    if batch_dir.is_dir():
        for st_file in sorted(batch_dir.glob("B*.status.json")):
            st = _read_json(st_file)
            sids = st.get("segment_ids", [])
            done = sids and all(isinstance(translations.get(sid), str) and translations[sid].strip() for sid in sids)
            status = "done" if done else "pending"
            if st.get("status") != status:
                st_file.write_text(json.dumps({**st, "status": status}, ensure_ascii=False, indent=1), encoding="utf-8")
            if done:
                batches_done.append(st.get("batch_id", st_file.stem))
    return batches_done


def phase_record_change(out: Path, step: str, segments: list[str], reason: str,
                        before: str = "", after: str = "", elapsed_s: float | None = None) -> dict:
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
    if elapsed_s is not None:
        rec["elapsed_s"] = elapsed_s
    records.append(rec)
    path.write_text(json.dumps(records, ensure_ascii=False, indent=2), encoding="utf-8")
    _record_run_event(out, "record_change", operation=step, segments=segments, elapsed_s=elapsed_s)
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
    _sync_batch_status(out, tr)
    doc = _read_json(out / "doc.json")
    plan_path = out / "plan.json"
    plan = _read_json(plan_path) if plan_path.is_file() else {}
    case_path = plan.get("case_path")
    case = case or (Path(case_path) if case_path else None)
    case_d = C.read_case(case)
    res = A.assemble(seg, tr, ver, marks, gl, doc, out, case_d, lang,
                     A.references_markdown(seg.get("excluded_blocks", [])), publish_dir=publish,
                     run=_run_summary(out, plan))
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
    r.add_argument("--scope", type=Path, help="JSON file with sections/tables/figures/pages/segments selectors")
    r.add_argument("--section", action="append", help="section number or exact extracted heading")
    r.add_argument("--table", action="append", help="table label, e.g. 2 or S1")
    r.add_argument("--figure", action="append", help="figure caption label, e.g. 4 or Figure 4")
    r.add_argument("--pages", action="append", help="page or range, e.g. 2-4")
    r.add_argument("--segments", action="append", help="current segment ID or inclusive range, e.g. S003..S005")
    r.add_argument("--exclude-segments", action="append", help="segment ID or range to exclude (e.g. S010 or S010,S015)")
    r.add_argument("--source-corrections", type=Path, help="PDF-verified transcriptions keyed by current segment ID")
    mt = sub.add_parser("merge-translations", help="safely merge batch translation JSON files into translations.json")
    mt.add_argument("out")
    mt.add_argument("inputs", nargs="+", help="JSON files (or '-' for stdin) mapping segment_id -> translation")
    mt.add_argument("--origin", choices=("model", "manual", "replay", "simulation"), default="unspecified")
    rc = sub.add_parser("record-change", help="append an entry to change_records.json")
    rc.add_argument("out")
    rc.add_argument("--step", required=True)
    rc.add_argument("--segments", required=True, help="comma-separated segment IDs")
    rc.add_argument("--reason", required=True)
    rc.add_argument("--before", default="")
    rc.add_argument("--after", default="")
    rc.add_argument("--elapsed-s", type=float, help="measured duration of the review or correction")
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
        info = phase_merge_translations(Path(args.out), args.inputs, args.origin)
        print(json.dumps(info, ensure_ascii=False, indent=1))
        return 0
    if args.cmd == "record-change":
        sids = [x.strip() for x in args.segments.split(",") if x.strip()]
        if args.elapsed_s is not None and not 0 <= args.elapsed_s < float("inf"):
            ap.error("--elapsed-s must be a finite nonnegative duration")
        info = phase_record_change(Path(args.out), args.step, sids, args.reason, args.before, args.after, args.elapsed_s)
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
