#!/usr/bin/env python3
"""Unified CLI for academic-ppt-studio: auto-build, quick-edit, plus 11 atomic commands (probe, inspect, extract, crop, build, edit, render, diff, audit, rollback, promote)."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

# Ensure sibling modules resolve cleanly regardless of cwd
SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from deck_builder import build_deck
from deck_editor import edit_deck
from ooxml_core import ensure_writable_mplconfigdir, inspect_pptx
from render_audit import (
    audit_revision,
    compare_decks,
    probe_environment,
    promote_revision,
    record_revision,
    render_revision,
    rollback_revision,
)
from source_extractor import crop_pdf_region, extract_sources
from workflow_runner import apply_plan_patch, run_auto_build, run_quick_edit


def _emit(data: object, out_path: str | None = None) -> None:
    text = json.dumps(data, ensure_ascii=False, indent=2)
    if out_path:
        p = Path(out_path)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")
    print(text)


def main(argv: list[str] | None = None) -> int:
    ensure_writable_mplconfigdir()
    parser = argparse.ArgumentParser(
        prog="ppt_studio.py",
        description="Academic Presentation Generation & Surgical Editing Studio (pure stdlib OOXML core).",
    )
    sub = parser.add_subparsers(dest="cmd", required=True)

    # auto-build (2-step compound pipeline: draft or execute+render+audit+promote+result.json)
    p_ab = sub.add_parser(
        "auto-build",
        help="One-command greenfield pipeline: draft (probe+extract+plan.draft.json) or execute (--plan -> build+render+audit+promote+result.json)",
    )
    p_ab.add_argument("--input", nargs="+", default=["/input"], help="Input directory or file(s)")
    p_ab.add_argument("--work", required=True, help="Work root directory (e.g. /app/work)")
    p_ab.add_argument("--out", default=None, help="Final output directory for auto-promote & result.json (e.g. /app/output)")
    p_ab.add_argument("--plan", default=None, help="Reviewed deck_spec.json / plan.draft.json to build, audit, and promote")
    p_ab.add_argument("--plan-patch", default=None, help="Compact (<1.5 KB) plan_patch.json merged losslessly onto plan.draft.json (prevents 16K truncation)")
    p_ab.add_argument("--execute", action="store_true", help="Immediately build/audit/promote using auto-drafted plan.draft.json")
    p_ab.add_argument("--sources", default=None, help="Optional pre-extracted sources directory")
    p_ab.add_argument("--case", default=None, help="Optional path to /input/case.json")
    p_ab.add_argument("--ledger", default=None, help="Optional path to evidence_ledger.json")
    p_ab.add_argument("--rev", default=None, help="Optional explicit revision ID (defaults to next revNNN)")
    p_ab.add_argument("--summary", default="", help="Human-readable revision summary")
    p_ab.add_argument("--deck-name", default=None, help="Deliverable PPTX filename (defaults to contract or presentation.pptx)")
    p_ab.add_argument("--pdf-name", default=None, help="Deliverable PDF filename (defaults to contract or presentation.pdf)")
    p_ab.add_argument("--dpi", type=int, default=180, help="Preview PNG DPI (default 180)")
    p_ab.add_argument("--no-promote", action="store_true", help="Skip auto-promote even if audit passes")
    p_ab.add_argument("--no-result", action="store_true", help="Skip auto-generating result.json")
    p_ab.add_argument("--skip-render", action="store_true", help="Skip LibreOffice render step")

    # patch-plan (standalone compact patch merger for anti-16K-truncation refinement)
    p_pp = sub.add_parser(
        "patch-plan",
        help="Losslessly merge a compact (<1.5 KB) plan_patch.json onto plan.draft.json and clear _auto_draft_unrefined",
    )
    p_pp.add_argument("--plan", required=True, help="Base plan.draft.json path")
    p_pp.add_argument("--patch", required=True, help="Compact plan_patch.json path")
    p_pp.add_argument("--out", default=None, help="Output refined plan JSON path (defaults to plan.refined.json)")
    p_pp.add_argument("--ledger", default=None, help="Optional base evidence_ledger JSON to merge into")
    p_pp.add_argument("--out-ledger", default=None, help="Optional output merged evidence_ledger.json path")

    # quick-edit (1-command surgical edit + diff + render + audit + promote/rollback)
    p_qe = sub.add_parser(
        "quick-edit",
        help="One-command surgical edit pipeline: baseline -> edit -> diff -> render -> audit -> auto-promote or fix_hints/rollback",
    )
    p_qe.add_argument("--source", required=True, help="Source PPTX (starting-deck.pptx / starting.pptx or prior revision)")
    p_qe.add_argument("--patch", required=True, help="Path to edit_patch.json")
    p_qe.add_argument("--work", required=True, help="Work root directory (e.g. /app/work)")
    p_qe.add_argument("--out", default=None, help="Final output directory for auto-promote & result.json (e.g. /app/output)")
    p_qe.add_argument("--sources", default=None, help="Extracted sources directory for numeric/citation audit")
    p_qe.add_argument("--input", default=None, help="Optional input directory for auto-detecting case.json/sources")
    p_qe.add_argument("--case", default=None, help="Optional path to /input/case.json")
    p_qe.add_argument("--ledger", default=None, help="Optional path to evidence_ledger.json")
    p_qe.add_argument("--prev-evidence", default=None, help="Optional previous evidence_map.json")
    p_qe.add_argument("--rev", default=None, help="Optional explicit revision ID (defaults to next revNNN)")
    p_qe.add_argument("--parent", default=None, help="Optional parent revision ID")
    p_qe.add_argument("--summary", default="", help="Human-readable change reason")
    p_qe.add_argument("--deck-name", default=None, help="Deliverable PPTX filename (defaults to contract or presentation.pptx)")
    p_qe.add_argument("--pdf-name", default=None, help="Deliverable PDF filename (defaults to contract or presentation.pdf)")
    p_qe.add_argument("--dpi", type=int, default=180, help="Preview PNG DPI (default 180)")
    p_qe.add_argument("--no-promote", action="store_true", help="Skip auto-promote even if audit passes")
    p_qe.add_argument("--no-result", action="store_true", help="Skip auto-generating result.json")
    p_qe.add_argument("--skip-render", action="store_true", help="Skip LibreOffice render step")
    p_qe.add_argument("--auto-rollback", action="store_true", help="Automatically restore parent/baseline revision if audit fails")
    p_qe.add_argument("--allow-unbacked-refs", action="store_true", help="Do not block on newly introduced unbacked figure/table refs")

    # probe
    p_probe = sub.add_parser("probe", help="Inspect runtime tools, fonts, input files, and templates/decks")
    p_probe.add_argument("--input", default="/input", help="Input directory to inspect")
    p_probe.add_argument("--fonts", nargs="*", default=[], help="Extra font names to check via fc-match")
    p_probe.add_argument("--out", default=None, help="Optional JSON output path")

    # inspect
    p_insp = sub.add_parser("inspect", help="Deep-inspect a PPTX or POTX file")
    p_insp.add_argument("pptx", help="Path to PPTX or POTX file")
    p_insp.add_argument("--out", default=None, help="Optional JSON output path")

    # extract
    p_ext = sub.add_parser("extract", help="Extract text, tables, captions, and deck structure from source files")
    p_ext.add_argument("--input", nargs="+", required=True, help="Input file(s) or directory")
    p_ext.add_argument("--out", required=True, help="Output directory for extracted source index")
    p_ext.add_argument("--extract-pdf-images", action="store_true", help="Also run pdfimages on PDFs")

    # crop
    p_crop = sub.add_parser("crop", help="Crop a high-DPI figure from a PDF page for cite_original insertion")
    p_crop.add_argument("--pdf", required=True, help="Source PDF path")
    p_crop.add_argument("--page", type=int, required=True, help="1-based page number")
    p_crop.add_argument("--bbox", default=None, help="Normalized crop box x0,y0,x1,y1 in [0..1]")
    p_crop.add_argument("--dpi", type=int, default=300, help="Output DPI (default 300)")
    p_crop.add_argument("--out", required=True, help="Output PNG path")

    # build
    p_build = sub.add_parser("build", help="Build a template-inheriting PPTX revision from deck_spec.json")
    p_build.add_argument("--spec", required=True, help="Path to deck_spec.json")
    p_build.add_argument("--out", required=True, help="Revision output directory (e.g. /app/work/rev001)")
    p_build.add_argument("--work-root", default=None, help="Work root containing versions.json")
    p_build.add_argument("--rev", default=None, help="Revision ID to record (e.g. rev001)")
    p_build.add_argument("--summary", default="", help="Human-readable revision summary")

    # edit
    p_edit = sub.add_parser("edit", help="Surgically edit an existing PPTX without mutating untouched slides/masters")
    p_edit.add_argument("--source", required=True, help="Source PPTX (starting deck or prior revision)")
    p_edit.add_argument("--patch", required=True, help="Path to edit_patch.json")
    p_edit.add_argument("--out", required=True, help="New revision output directory (e.g. /app/work/rev002)")
    p_edit.add_argument("--prev-evidence", default=None, help="Optional previous evidence_map.json to carry forward")
    p_edit.add_argument("--work-root", default=None, help="Work root containing versions.json")
    p_edit.add_argument("--rev", default=None, help="Revision ID to record (e.g. rev002)")
    p_edit.add_argument("--parent", default=None, help="Parent revision ID (e.g. rev001)")
    p_edit.add_argument("--summary", default="", help="Human-readable change reason")

    # render
    p_ren = sub.add_parser("render", help="Export deck.pptx -> deck.pdf & preview-NNN.png and run render QA")
    p_ren.add_argument("--rev-dir", required=True, help="Revision directory containing deck.pptx")
    p_ren.add_argument("--deck-name", default="deck.pptx", help="PPTX filename inside rev-dir")
    p_ren.add_argument("--dpi", type=int, default=180, help="Preview PNG DPI (default 180)")
    p_ren.add_argument("--work-root", default=None, help="Work root to update versions.json")
    p_ren.add_argument("--rev", default=None, help="Revision ID to refresh in versions.json")

    # diff
    p_diff = sub.add_parser("diff", help="Compare two PPTX files slide-by-slide and check master/layout identity")
    p_diff.add_argument("pptx_a", help="Earlier PPTX")
    p_diff.add_argument("pptx_b", help="Later PPTX")
    p_diff.add_argument("--out", default=None, help="Optional JSON output path")

    # audit
    p_aud = sub.add_parser("audit", help="Run geometry, numeric/citation fact, blast-radius, render, and contract audit")
    p_aud.add_argument("--rev-dir", required=True, help="Revision directory")
    p_aud.add_argument("--deck-name", default="deck.pptx", help="PPTX filename inside rev-dir")
    p_aud.add_argument("--case", default=None, help="Path to /input/case.json")
    p_aud.add_argument("--result", default=None, help="Path to /app/output/result.json")
    p_aud.add_argument("--sources", default=None, help="Extracted sources directory for numeric verification")
    p_aud.add_argument("--ledger", default=None, help="Path to evidence_ledger.json")
    p_aud.add_argument("--work-root", default=None, help="Work root to update versions.json")
    p_aud.add_argument("--rev", default=None, help="Revision ID to refresh in versions.json")

    # rollback
    p_rb = sub.add_parser("rollback", help="Non-destructively roll back to an earlier revision")
    p_rb.add_argument("--work-root", required=True, help="Work root containing versions.json")
    p_rb.add_argument("--to", required=True, help="Target revision ID to restore (e.g. rev001)")
    p_rb.add_argument("--as-rev", required=True, help="New revision ID for restored snapshot (e.g. rev003)")
    p_rb.add_argument("--reason", default="", help="Why rollback was triggered")

    # promote
    p_pro = sub.add_parser("promote", help="Atomically promote a verified revision into /app/output")
    p_pro.add_argument("--work-root", required=True, help="Work root containing versions.json")
    p_pro.add_argument("--rev", required=True, help="Revision ID to promote")
    p_pro.add_argument("--out", required=True, help="Final output directory (e.g. /app/output)")
    p_pro.add_argument("--deck-name", default="deck.pptx", help="Deliverable PPTX filename")
    p_pro.add_argument("--pdf-name", default="deck.pdf", help="Deliverable PDF filename")

    args = parser.parse_args(argv)

    if args.cmd == "auto-build":
        rc, res = run_auto_build(
            input_paths=args.input,
            work_root=args.work,
            out_dir=args.out,
            plan_path=args.plan,
            plan_patch_path=args.plan_patch,
            execute_draft=args.execute,
            sources_dir_arg=args.sources,
            case_json=args.case,
            ledger_json=args.ledger,
            rev_id=args.rev,
            summary=args.summary,
            deck_name=args.deck_name,
            pdf_name=args.pdf_name,
            dpi=args.dpi,
            no_promote=args.no_promote,
            no_result=args.no_result,
            skip_render=args.skip_render,
        )
        _emit(res)
        return rc
    if args.cmd == "patch-plan":
        res = apply_plan_patch(
            base_plan_path=args.plan,
            patch_path=args.patch,
            out_plan_path=args.out,
            ledger_path=args.ledger,
            out_ledger_path=args.out_ledger,
        )
        _emit(res)
        return 0
    if args.cmd == "quick-edit":
        rc, res = run_quick_edit(
            source_pptx=args.source,
            patch_json=args.patch,
            work_root=args.work,
            out_dir=args.out,
            sources_dir=args.sources,
            input_dir=args.input,
            case_json=args.case,
            ledger_json=args.ledger,
            prev_evidence=args.prev_evidence,
            rev_id=args.rev,
            parent_rev=args.parent,
            summary=args.summary,
            deck_name=args.deck_name,
            pdf_name=args.pdf_name,
            dpi=args.dpi,
            no_promote=args.no_promote,
            no_result=args.no_result,
            skip_render=args.skip_render,
            auto_rollback=args.auto_rollback,
            allow_unbacked_refs=args.allow_unbacked_refs,
        )
        _emit(res)
        return rc
    if args.cmd == "probe":
        _emit(probe_environment(args.input, args.fonts), args.out)
        return 0
    if args.cmd == "inspect":
        _emit(inspect_pptx(args.pptx), args.out)
        return 0
    if args.cmd == "extract":
        _emit(extract_sources(args.input, args.out, extract_pdf_images=args.extract_pdf_images))
        return 0
    if args.cmd == "crop":
        bbox = [float(x) for x in args.bbox.split(",")] if args.bbox else None
        res = crop_pdf_region(args.pdf, args.page, args.out, bbox_norm=bbox, dpi=args.dpi)
        _emit(res)
        return 0 if res.get("status") in ("ok", "partial") else 1
    if args.cmd == "build":
        ev = build_deck(args.spec, args.out)
        if args.work_root and args.rev:
            record_revision(args.work_root, args.rev, args.out, mode="build", summary=args.summary or "initial build")
        _emit(
            {
                "status": "ok",
                "deck_path": ev["deck_path"],
                "deck_sha256": ev["deck_sha256"],
                "slide_count": ev["slide_count"],
                "template_mode": ev["template_mode"],
                "global_flags": ev["global_flags"],
                "slide_flag_counts": {s["index"]: len(s["flags"]) for s in ev["slides"] if s["flags"]},
            }
        )
        return 0
    if args.cmd == "edit":
        diff_rep = edit_deck(args.source, args.patch, args.out, prev_evidence_path=args.prev_evidence)
        if args.work_root and args.rev:
            record_revision(
                args.work_root,
                args.rev,
                args.out,
                mode="edit",
                summary=args.summary or diff_rep.get("summary", "surgical edit"),
                parent_rev=args.parent,
            )
        _emit(diff_rep)
        return 0
    if args.cmd == "render":
        rep = render_revision(args.rev_dir, deck_name=args.deck_name, dpi=args.dpi)
        if args.work_root and args.rev:
            vpath = Path(args.work_root) / "versions.json"
            parent = None
            mode = "build"
            summary = ""
            if vpath.exists():
                cur = json.loads(vpath.read_text(encoding="utf-8"))
                old = next((r for r in cur.get("revisions", []) if r.get("rev_id") == args.rev), None)
                if old:
                    parent, mode, summary = old.get("parent_rev"), old.get("mode", "build"), old.get("summary", "")
            record_revision(args.work_root, args.rev, args.rev_dir, mode=mode, summary=summary, parent_rev=parent)
        _emit(rep)
        return 0
    if args.cmd == "diff":
        _emit(compare_decks(args.pptx_a, args.pptx_b), args.out)
        return 0
    if args.cmd == "audit":
        aud = audit_revision(
            args.rev_dir,
            case_json=args.case,
            result_json=args.result,
            sources_dir=args.sources,
            ledger_json=args.ledger,
            deck_name=args.deck_name,
        )
        if args.work_root and args.rev:
            vpath = Path(args.work_root) / "versions.json"
            parent = None
            mode = "build"
            summary = ""
            if vpath.exists():
                cur = json.loads(vpath.read_text(encoding="utf-8"))
                old = next((r for r in cur.get("revisions", []) if r.get("rev_id") == args.rev), None)
                if old:
                    parent, mode, summary = old.get("parent_rev"), old.get("mode", "build"), old.get("summary", "")
            record_revision(args.work_root, args.rev, args.rev_dir, mode=mode, summary=summary, parent_rev=parent)
        _emit(aud)
        return 0 if aud["status"] != "fail" else 1
    if args.cmd == "rollback":
        ledger = rollback_revision(args.work_root, args.to, args.as_rev, reason=args.reason)
        _emit(ledger)
        return 0
    if args.cmd == "promote":
        res = promote_revision(
            args.work_root, args.rev, args.out, deck_filename=args.deck_name, pdf_filename=args.pdf_name
        )
        _emit(res)
        return 0
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
