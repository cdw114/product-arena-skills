#!/usr/bin/env python3
"""Unified CLI for academic-ppt-studio: probe, crop, build, edit, rollback, refuse, verify."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.dont_write_bytecode = True
SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from builder import build_deck
from editor import edit_deck, rollback_revision
from sources import crop_pdf_region, probe_case
from verify import refuse_corrupt_case, validate_against_schema, verify_and_deliver


def _emit(obj: dict) -> None:
    print(json.dumps(obj, ensure_ascii=False, indent=2))


def _compact_probe_stdout(probe: dict) -> dict:
    """Return a concise, complete briefing for stdout so the Agent needs zero follow-up inspection scripts."""
    tpl = probe.get("template_deck")
    start = probe.get("starting_deck")
    return {
        "recommended_track": probe["recommended_track"],
        "contract": probe["contract_summary"],
        "corrupt_sources": probe["corrupt_sources"],
        "workorders": probe["workorders"],
        "environment": {
            "soffice": bool(probe["environment"].get("soffice_bin")),
            "cjk_font": probe["environment"].get("preferred_cjk_font"),
            "latin_font": probe["environment"].get("preferred_latin_font"),
            "native_editable_charts": True,
            "matplotlib": probe["environment"]["python_packages"].get("matplotlib", False),
        },
        "template_deck": (
            {
                "path": tpl["path"],
                "aspect": tpl["aspect"],
                "size_in": [tpl["width_in"], tpl["height_in"]],
                "is_potx": tpl["is_potx"],
                "is_dark": tpl["theme"]["is_dark"],
                "bg_hex": tpl["theme"]["bg_hex"],
                "accent1": tpl["theme"]["theme_colors"].get("accent1"),
                "safe_layouts": [l["name"] for l in tpl["layouts"] if not l["vertical"]][:8],
            }
            if tpl
            else None
        ),
        "starting_deck": (
            {
                "path": start["path"],
                "aspect": start["aspect"],
                "slide_count": start["slide_count"],
                "is_dark": start["theme"]["is_dark"],
                "extracted_media": start["extracted_media"],
                "slides": [
                    {
                        "slide_number": s["slide_number"],
                        "title": s["title"],
                        "notes": s["notes"],
                        "shapes": [
                            {k: v for k, v in sh.items() if k in ("id", "name", "kind", "text", "rows", "cols", "preview", "extracted_path")}
                            for sh in s["shapes"]
                        ],
                    }
                    for s in start["slides"]
                ],
            }
            if start
            else None
        ),
        "pdfs": [
            {
                "filename": p["filename"],
                "corrupt": p["corrupt"],
                "error": p.get("error"),
                "pages": p["pages"],
                "pages_txt": p.get("pages_txt"),
                "cropped_figures": p.get("cropped_figures", []),
                "captions": p.get("captions", [])[:15],
            }
            for p in probe["pdfs"]
        ],
        "non_pdf_sources": [
            {k: v for k, v in np.items() if k in ("relpath", "path", "extracted_txt", "rows", "headers", "preview_rows", "chars", "error")}
            for np in probe["non_pdf_sources"]
        ],
        "raw_images": probe["raw_images"],
        "full_probe_json": str(Path(probe["work_dir"]) / "probe.json"),
    }


def main() -> int:
    ap = argparse.ArgumentParser(prog="pptkit", description="Lean Academic PPT Generation, Surgical Editing & Verification CLI")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p_probe = sub.add_parser("probe", help="One-call input, template, starting-deck, and source extraction")
    p_probe.add_argument("--input", required=True)
    p_probe.add_argument("--work", required=True)

    p_crop = sub.add_parser("crop", help="Crop a normalized bbox (x0,y0,x1,y1) from a PDF page at high DPI")
    p_crop.add_argument("--pdf", required=True)
    p_crop.add_argument("--page", type=int, required=True)
    p_crop.add_argument("--bbox", required=True, help="x0,y0,x1,y1 in [0,1]")
    p_crop.add_argument("--dpi", type=int, default=250)
    p_crop.add_argument("--out", required=True)

    p_build = sub.add_parser("build", help="Track A: Build PPTX from deck_spec.json, render, verify, and deliver")
    p_build.add_argument("--spec", required=True)
    p_build.add_argument("--work", required=True)
    p_build.add_argument("--rev", default="rev001")
    p_build.add_argument("--input", default="")
    p_build.add_argument("--case", default="")
    p_build.add_argument("--deliver", default="", help="Output directory (e.g. /app/output)")
    p_build.add_argument("--no-render", action="store_true")
    p_build.add_argument("--patch-result", default="")

    p_edit = sub.add_parser("edit", help="Track B: Surgical byte-exact in-place edit, diff, render, verify, and deliver")
    p_edit.add_argument("--source", required=True)
    p_edit.add_argument("--patch", required=True)
    p_edit.add_argument("--work", required=True)
    p_edit.add_argument("--rev", default="rev001")
    p_edit.add_argument("--summary", default="Surgical in-place revision")
    p_edit.add_argument("--input", default="")
    p_edit.add_argument("--case", default="")
    p_edit.add_argument("--deliver", default="", help="Output directory (e.g. /app/output)")
    p_edit.add_argument("--no-render", action="store_true")
    p_edit.add_argument("--patch-result", default="")

    p_rb = sub.add_parser("rollback", help="Lossless rollback to an earlier revision (and optionally re-verify/deliver)")
    p_rb.add_argument("--work", required=True)
    p_rb.add_argument("--to", required=True)
    p_rb.add_argument("--as-rev", required=True)
    p_rb.add_argument("--reason", default="Rollback regression")
    p_rb.add_argument("--input", default="")
    p_rb.add_argument("--case", default="")
    p_rb.add_argument("--deliver", default="", help="Optional output directory to re-render and deliver rolled-back deck")
    p_rb.add_argument("--no-render", action="store_true")

    p_ref = sub.add_parser("refuse", help="Emit honest schema-compliant refusal result.json without fabricating slides")
    p_ref.add_argument("--case", required=True)
    p_ref.add_argument("--deliver", required=True)
    p_ref.add_argument("--reason", required=True)
    p_ref.add_argument("--missing", action="append", default=[])
    p_ref.add_argument("--cannot-determine", action="append", default=[])
    p_ref.add_argument("--exec-failure", action="append", default=[])

    p_ver = sub.add_parser("verify", help="Verify an existing revision directory or validate a standalone result.json")
    p_ver.add_argument("--rev-dir", default="")
    p_ver.add_argument("--work", default="")
    p_ver.add_argument("--case", default="")
    p_ver.add_argument("--input", default="")
    p_ver.add_argument("--deliver", default="")
    p_ver.add_argument("--result-json", default="")
    p_ver.add_argument("--no-render", action="store_true")

    args = ap.parse_args()

    if args.cmd == "probe":
        probe = probe_case(Path(args.input), Path(args.work))
        _emit(_compact_probe_stdout(probe))
        return 0

    if args.cmd == "crop":
        coords = tuple(float(x.strip()) for x in args.bbox.split(","))
        if len(coords) != 4:
            raise SystemExit("--bbox must have 4 comma-separated floats x0,y0,x1,y1")
        res = crop_pdf_region(Path(args.pdf), args.page, coords, Path(args.out), dpi=args.dpi)
        _emit(res)
        return 0

    if args.cmd == "build":
        work_root = Path(args.work)
        rev_dir = work_root / args.rev
        inp_dir = Path(args.input) if args.input else None
        case_p = Path(args.case) if args.case else ((inp_dir / "case.json") if inp_dir and (inp_dir / "case.json").is_file() else None)
        brep = build_deck(Path(args.spec), rev_dir, input_dir=inp_dir, work_dir=work_root)
        # Record revision in versions.json
        from editor import _record_revision

        _record_revision(work_root, args.rev, rev_dir / "deck.pptx", f"Built from {Path(args.spec).name}", None, "build")
        ver = verify_and_deliver(
            rev_dir=rev_dir,
            case_path=case_p,
            work_root=work_root,
            output_dir=Path(args.deliver) if args.deliver else None,
            input_dir=inp_dir,
            do_render=not args.no_render,
            patch_result_path=Path(args.patch_result) if args.patch_result else None,
        )
        _emit({"build": brep, "verify": ver})
        return 0 if ver["verdict"] == "PASS" else 1

    if args.cmd == "edit":
        work_root = Path(args.work)
        inp_dir = Path(args.input) if args.input else None
        case_p = Path(args.case) if args.case else ((inp_dir / "case.json") if inp_dir and (inp_dir / "case.json").is_file() else None)
        erep = edit_deck(Path(args.source), Path(args.patch), work_root, rev_id=args.rev, summary=args.summary)
        ver = verify_and_deliver(
            rev_dir=work_root / args.rev,
            case_path=case_p,
            work_root=work_root,
            output_dir=Path(args.deliver) if args.deliver else None,
            input_dir=inp_dir,
            do_render=not args.no_render,
            patch_result_path=Path(args.patch_result) if args.patch_result else None,
        )
        _emit({"edit": erep, "verify": ver})
        return 0 if ver["verdict"] == "PASS" else 1

    if args.cmd == "rollback":
        work_root = Path(args.work)
        res = rollback_revision(work_root, args.to, args.as_rev, reason=args.reason)
        if args.deliver:
            inp_dir = Path(args.input) if args.input else None
            case_p = Path(args.case) if args.case else ((inp_dir / "case.json") if inp_dir and (inp_dir / "case.json").is_file() else None)
            ver = verify_and_deliver(
                rev_dir=work_root / args.as_rev,
                case_path=case_p,
                work_root=work_root,
                output_dir=Path(args.deliver),
                input_dir=inp_dir,
                do_render=not args.no_render,
            )
            _emit({"rollback": res, "verify": ver})
            return 0 if ver["verdict"] == "PASS" else 1
        _emit(res)
        return 0

    if args.cmd == "refuse":
        res = refuse_corrupt_case(
            Path(args.case),
            Path(args.deliver),
            reason=args.reason,
            missing_materials=args.missing,
            cannot_determine=args.cannot_determine,
            execution_failures=args.exec_failure,
        )
        _emit(res)
        return 0 if res["verdict"] == "PASS" else 1

    if args.cmd == "verify":
        if args.result_json and args.case:
            rj = json.loads(Path(args.result_json).read_text(encoding="utf-8"))
            co = json.loads(Path(args.case).read_text(encoding="utf-8"))
            sc = co.get("output_schema") or co.get("output_contract")
            errs = validate_against_schema(rj, sc) if isinstance(sc, dict) else []
            _emit({"verdict": "PASS" if not errs else "FAIL", "errors": errs})
            return 0 if not errs else 1
        rev_dir = Path(args.rev_dir)
        work_root = Path(args.work) if args.work else rev_dir.parent
        inp_dir = Path(args.input) if args.input else None
        case_p = Path(args.case) if args.case else ((inp_dir / "case.json") if inp_dir and (inp_dir / "case.json").is_file() else None)
        ver = verify_and_deliver(
            rev_dir=rev_dir,
            case_path=case_p,
            work_root=work_root,
            output_dir=Path(args.deliver) if args.deliver else None,
            input_dir=inp_dir,
            do_render=not args.no_render,
        )
        _emit(ver)
        return 0 if ver["verdict"] == "PASS" else 1

    return 2


if __name__ == "__main__":
    raise SystemExit(main())
