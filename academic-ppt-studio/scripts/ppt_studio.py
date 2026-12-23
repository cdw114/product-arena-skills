#!/usr/bin/env python3
"""Unified CLI for academic-ppt-studio: probe, inspect, extract, crop, build, edit, render, diff, audit, rollback, promote."""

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
from ooxml_core import inspect_pptx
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


def _emit(data: object, out_path: str | None = None) -> None:
    text = json.dumps(data, ensure_ascii=False, indent=2)
    if out_path:
        p = Path(out_path)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")
    print(text)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="ppt_studio.py",
        description="Academic Presentation Generation & Surgical Editing Studio (pure stdlib OOXML core).",
    )
    sub = parser.add_subparsers(dest="cmd", required=True)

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
