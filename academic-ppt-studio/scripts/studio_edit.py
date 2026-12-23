#!/usr/bin/env python3
"""studio_edit.py — Track B Surgical In-Place PPTX Editing, Slide Diff, Lossless Rollback & High-DPI Crop CLI.

Wraps `deck_editor.edit_deck` with:
  - Automatic `rev000_baseline` preservation & `versions.json` tracking
  - Byte-exact SHA-256 blast-radius audit (untouched slides, slideMasters, slideLayouts, themes == 0-byte diff)
  - Locked-term / locked-symbol preservation guard
  - Slide-by-slide unified diff (`slide_diff.json` + `slide_diff.md`)
  - LibreOffice PDF/PNG rendering + pixel blank-slide QA (honest `renderer_unavailable` fallback, never degrades `status`)
  - Synchronized `evidence.json`, `render.json`, `evidence_map.md/json`, `speaker_notes.md`, and universal `result.json`
"""
from __future__ import annotations

import argparse
import datetime
import difflib
import json
import re
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path
from typing import Any, Dict, List, Optional, Set

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

from deck_editor import edit_deck
from ooxml_core import (
    ensure_writable_mplconfigdir,
    import_pymupdf,
    inspect_pptx,
    sha256_bytes,
    sha256_file,
)
from studio_deck import (
    _conform_result_with_contract,
    check_template_fidelity,
    discover_inputs,
    dump,
    inspect_png_blank,
    pkg,
    probe_font_substitutions,
    read,
    resolve_effective_contract,
    safe_rel_filename,
    scrub_public_obj,
    slides,
    write_utf8_lf,
)


def _utc_now() -> str:
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _next_rev_id(work_dir: Path, explicit: Optional[str] = None) -> str:
    if explicit:
        return explicit
    max_n = 0
    for d in work_dir.iterdir() if work_dir.exists() else []:
        m = re.fullmatch(r"rev(\d+)", d.name)
        if m:
            max_n = max(max_n, int(m.group(1)))
    return f"rev{max_n + 1:03d}"


def _load_versions(work_dir: Path) -> List[Dict[str, Any]]:
    vp = work_dir / "versions.json"
    if not vp.is_file():
        return []
    try:
        obj = read(vp)
        if isinstance(obj, dict):
            return list(obj.get("revisions") or [])
        if isinstance(obj, list):
            return list(obj)
    except Exception:
        pass
    return []


def _save_versions(work_dir: Path, rev_id: str, entry: Dict[str, Any], rev_dir: Optional[Path] = None) -> Dict[str, Any]:
    revs = [r for r in _load_versions(work_dir) if r.get("rev") != rev_id]
    revs.append(entry)
    doc = {"schema_version": "studio-versions/v4.0", "latest": rev_id, "revisions": revs}
    dump(work_dir / "versions.json", doc)
    if rev_dir is not None:
        dump(rev_dir / "versions.json", doc)
    return doc


def _part_hashes(pptx_path: Path) -> Dict[str, str]:
    with zipfile.ZipFile(pptx_path, "r") as zf:
        return {n: sha256_bytes(zf.read(n)) for n in zf.namelist() if not n.endswith("/")}


def compute_diff_and_blast_radius(
    old_pptx: Path,
    new_pptx: Path,
    *,
    touched_slides: Optional[Set[int]] = None,
    has_structural_slide_ops: bool = False,
) -> Dict[str, Any]:
    """Compare old vs new PPTX slide-by-slide and audit SHA-256 preservation of masters/layouts/themes/untouched slides."""
    old_h = _part_hashes(old_pptx)
    new_h = _part_hashes(new_pptx)
    old_z = pkg(old_pptx)
    new_z = pkg(new_pptx)
    old_sl_paths = slides(old_z)
    new_sl_paths = slides(new_z)

    master_mod = sorted(
        k for k in old_h if k.startswith("ppt/slideMasters/") and k.endswith(".xml") and new_h.get(k) != old_h[k]
    )
    layout_mod = sorted(
        k for k in old_h if k.startswith("ppt/slideLayouts/") and k.endswith(".xml") and new_h.get(k) != old_h[k]
    )
    theme_mod = sorted(
        k for k in old_h if k.startswith("ppt/theme/") and k.endswith(".xml") and new_h.get(k) != old_h[k]
    )

    untouched_mod: List[int] = []
    if touched_slides is not None and not has_structural_slide_ops and len(old_sl_paths) == len(new_sl_paths):
        for idx_s, (op, np) in enumerate(zip(old_sl_paths, new_sl_paths), 1):
            if idx_s not in touched_slides and old_h.get(op) != new_h.get(np):
                untouched_mod.append(idx_s)

    old_insp = inspect_pptx(old_pptx)
    new_insp = inspect_pptx(new_pptx)
    old_slides = old_insp.get("slides") or []
    new_slides = new_insp.get("slides") or []

    def _sl_lines(sl: Dict[str, Any]) -> List[str]:
        out = []
        if sl.get("title"):
            out.append(f"[Title] {sl['title']}")
        out.extend(sl.get("body_paragraphs") or [])
        for ti, tbl in enumerate(sl.get("tables") or [], 1):
            for ri, row in enumerate(tbl.get("data") or [], 1):
                out.append(f"[Table {ti} Row {ri}] " + " | ".join(str(c) for c in row))
        return out

    slide_diffs: List[Dict[str, Any]] = []
    for i in range(max(len(old_slides), len(new_slides))):
        o_sl = old_slides[i] if i < len(old_slides) else {}
        n_sl = new_slides[i] if i < len(new_slides) else {}
        o_l = _sl_lines(o_sl)
        n_l = _sl_lines(n_sl)
        ud = list(difflib.unified_diff(o_l, n_l, fromfile=f"old_slide_{i+1}", tofile=f"new_slide_{i+1}", lineterm=""))
        o_notes = (o_sl.get("notes") or o_sl.get("notes_text") or "").strip()
        n_notes = (n_sl.get("notes") or n_sl.get("notes_text") or "").strip()
        o_sha = old_h.get(old_sl_paths[i]) if i < len(old_sl_paths) else None
        n_sha = new_h.get(new_sl_paths[i]) if i < len(new_sl_paths) else None
        slide_diffs.append({
            "slide": i + 1,
            "byte_identical": (o_sha is not None and o_sha == n_sha),
            "text_changed": bool(ud),
            "notes_changed": (o_notes != n_notes),
            "diff_lines": ud[:60],
        })

    return {
        "source": old_pptx.name,
        "target": new_pptx.name,
        "source_sha256": sha256_file(old_pptx),
        "target_sha256": sha256_file(new_pptx),
        "old_slide_count": len(old_slides),
        "new_slide_count": len(new_slides),
        "blast_radius": {
            "master_modified": master_mod,
            "layout_modified": layout_mod,
            "theme_modified": theme_mod,
            "untouched_slides_modified": untouched_mod,
            "clean_isolation": (not master_mod and not layout_mod and not theme_mod and not untouched_mod),
        },
        "slides": slide_diffs,
    }


def _render_pdf_previews(rev_dir: Path, deck_path: Path, pdf_name: str, dpi: int = 180) -> Dict[str, Any]:
    soffice = shutil.which("soffice") or shutil.which("libreoffice")
    if not soffice:
        return {
            "render_status": "renderer_unavailable",
            "renderer": None,
            "pdf_filename": None,
            "pdf_sha256": None,
            "previews": [],
            "pages": [],
            "blank_pages": [],
            "issues": ["renderer_unavailable: LibreOffice (soffice) not installed"],
        }
    pdf_path = rev_dir / pdf_name
    prof_dir = rev_dir / "_lo_profile"
    prof_dir.mkdir(parents=True, exist_ok=True)
    cmd = [
        soffice,
        "--headless",
        "--nologo",
        "--nodefault",
        "--norestore",
        f"-env:UserInstallation=file://{prof_dir.resolve().as_posix()}",
        "--convert-to",
        "pdf",
        "--outdir",
        str(rev_dir),
        str(deck_path),
    ]
    proc = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=180)
    gen_pdf = rev_dir / deck_path.with_suffix(".pdf").name
    if proc.returncode != 0 or not gen_pdf.is_file():
        return {
            "render_status": "render_failed",
            "renderer": soffice,
            "pdf_filename": None,
            "pdf_sha256": None,
            "previews": [],
            "pages": [],
            "blank_pages": [],
            "issues": [f"soffice failed rc={proc.returncode}: {proc.stderr[:240]}"],
        }
    if gen_pdf.resolve() != pdf_path.resolve():
        shutil.move(str(gen_pdf), str(pdf_path))
    previews: List[str] = []
    pages_meta: List[Dict[str, Any]] = []
    blank_pages: List[int] = []
    fitz = import_pymupdf()
    if fitz is not None:
        doc = fitz.open(str(pdf_path))
        try:
            scale = dpi / 72.0
            for idx_p in range(len(doc)):
                pix = doc[idx_p].get_pixmap(matrix=fitz.Matrix(scale, scale), alpha=False)
                p_name = f"preview-{idx_p + 1:03d}.png"
                p_out = rev_dir / p_name
                pix.save(str(p_out))
                previews.append(p_name)
                pages_meta.append({"page": idx_p + 1, "preview": p_name, "sha256": sha256_file(p_out)})
                try:
                    blk = inspect_png_blank(p_out)
                    if blk.get("is_blank"):
                        blank_pages.append(idx_p + 1)
                except Exception:
                    pass
        finally:
            doc.close()
    elif shutil.which("pdftoppm"):
        subprocess.run(
            [shutil.which("pdftoppm"), "-png", "-r", str(dpi), str(pdf_path), str(rev_dir / "preview")],
            capture_output=True,
            timeout=120,
        )
        for idx_p, p_img in enumerate(sorted(rev_dir.glob("preview-*.png")), 1):
            previews.append(p_img.name)
            pages_meta.append({"page": idx_p, "preview": p_img.name, "sha256": sha256_file(p_img)})
    shutil.rmtree(prof_dir, ignore_errors=True)
    return {
        "render_status": "ok",
        "renderer": soffice,
        "pdf_filename": pdf_path.name,
        "pdf_sha256": sha256_file(pdf_path),
        "previews": previews,
        "pages": pages_meta,
        "blank_pages": blank_pages,
        "font_substitutions": probe_font_substitutions(pdf_path) if pdf_path.is_file() else None,
        "issues": [],
    }


def cmd_quick_edit(args: argparse.Namespace) -> int:
    src_pptx = Path(args.source).resolve()
    patch_path = Path(args.patch).resolve()
    work_dir = Path(args.work).resolve()
    out_dir = Path(args.out).resolve() if args.out else None
    input_dir = Path(args.input).resolve() if args.input else src_pptx.parent
    work_dir.mkdir(parents=True, exist_ok=True)

    # 1. Preserve rev000_baseline
    base_dir = work_dir / "rev000_baseline"
    base_pptx = base_dir / "deck.pptx"
    if not base_pptx.is_file():
        base_dir.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src_pptx, base_pptx)
        base_insp = inspect_pptx(base_pptx)
        dump(base_dir / "inspect.json", base_insp)
        _save_versions(
            work_dir,
            "rev000_baseline",
            {
                "rev": "rev000_baseline",
                "mode": "baseline",
                "timestamp_utc": _utc_now(),
                "deck_filename": "deck.pptx",
                "deck_sha256": sha256_file(base_pptx),
                "slide_count": len(base_insp.get("slides") or []),
                "summary": f"Baseline snapshot of {src_pptx.name}",
            },
            rev_dir=base_dir,
        )

    case_path = Path(args.case).resolve() if args.case else ((input_dir / "case.json") if (input_dir / "case.json").is_file() else None)
    case_obj = read(case_path) if (case_path and case_path.is_file()) else {}
    intake_info = discover_inputs(input_dir, inspect_decks=False) if input_dir.is_dir() else {}
    contract = resolve_effective_contract(case_path, case_data=case_obj, intake_info=intake_info) if case_path else {}

    deck_name = safe_rel_filename(
        args.deck_name or contract.get("deliverable_filename") or intake_info.get("deliverable_filename"),
        default="presentation.pptx",
    )
    pdf_name = str(Path(deck_name).with_suffix(".pdf")).replace("\\", "/")

    rev_id = _next_rev_id(work_dir, args.rev)
    rev_dir = work_dir / rev_id
    rev_dir.mkdir(parents=True, exist_ok=True)

    patch_obj = read(patch_path)
    ops = patch_obj.get("operations") or []
    touched: Set[int] = set()
    structural_ops = False
    for op in ops:
        if isinstance(op, dict):
            oname = str(op.get("op") or "").lower()
            if oname in ("add_slide", "insert_slide", "insert_slides", "delete_slide", "delete_slides", "reorder_slides"):
                structural_ops = True
            if isinstance(op.get("slide"), int):
                touched.add(op["slide"])
            for k_sl in ("slides", "target_slides"):
                if isinstance(op.get(k_sl), list):
                    touched.update(x for x in op[k_sl] if isinstance(x, int))

    # 2. Execute surgical in-place edit
    edit_res = edit_deck(
        source_pptx=src_pptx,
        patch_path=patch_path,
        out_dir=rev_dir,
        prev_evidence_path=args.prev_evidence,
    )
    edited_pptx = rev_dir / "deck.pptx"
    final_pptx = rev_dir / deck_name
    if edited_pptx.resolve() != final_pptx.resolve():
        shutil.copy2(edited_pptx, final_pptx)

    # 3. Blast-radius & slide-by-slide diff + locked term/symbol check
    diff_doc = compute_diff_and_blast_radius(
        src_pptx,
        final_pptx,
        touched_slides=touched if touched else None,
        has_structural_slide_ops=structural_ops,
    )
    new_insp = inspect_pptx(final_pptx)
    full_text_blob = "\n".join(
        " ".join(
            [sl.get("title") or ""]
            + list(sl.get("body_paragraphs") or [])
            + [sl.get("notes") or sl.get("notes_text") or ""]
            + [" ".join(str(c) for r in (t.get("data") or []) for c in r) for t in (sl.get("tables") or [])]
        )
        for sl in (new_insp.get("slides") or [])
    )
    locked_violations: List[str] = []
    for lt in list(patch_obj.get("locked_terms") or []) + list(patch_obj.get("locked_symbols") or []):
        tok = str(lt or "").strip()
        if tok and tok not in full_text_blob:
            locked_violations.append(f"missing locked token: {tok!r}")
    for tv in edit_res.get("terminology_violations") or []:
        msg_tv = str(tv.get("detail") if isinstance(tv, dict) else tv).strip()
        if msg_tv and msg_tv not in locked_violations:
            locked_violations.append(msg_tv)
    op_errors: List[str] = []
    for op_l in edit_res.get("operations") or []:
        if isinstance(op_l, dict) and str(op_l.get("status", "")).lower() == "error":
            op_errors.append(f"op {op_l.get('op_index')} ({op_l.get('op')}): {'; '.join(str(x) for x in (op_l.get('details') or []))}")

    edit_report = {
        "schema_version": "studio-edit-report/v4.0",
        "rev": rev_id,
        "source": src_pptx.name,
        "target": deck_name,
        "operations_applied": len(ops),
        "touched_slides": sorted(touched),
        "structural_ops": structural_ops,
        "blast_radius": diff_doc["blast_radius"],
        "locked_violations": locked_violations,
        "deck_editor_result": scrub_public_obj(edit_res, anchor_dirs=[work_dir, input_dir, rev_dir]),
    }
    dump(rev_dir / "edit_report.json", edit_report)
    dump(rev_dir / "slide_diff.json", diff_doc)
    md_diff = [f"# Slide Diff (`{src_pptx.name}` → `{deck_name}`, `{rev_id}`)", ""]
    br = diff_doc["blast_radius"]
    md_diff.append(
        f"- **Blast-radius isolation**: `clean_isolation={br['clean_isolation']}` "
        f"(masters_modified={len(br['master_modified'])}, layouts_modified={len(br['layout_modified'])}, "
        f"themes_modified={len(br['theme_modified'])}, untouched_slides_modified={br['untouched_slides_modified']})"
    )
    md_diff.append("")
    for srec in diff_doc["slides"]:
        tag_s = "BYTE_IDENTICAL" if srec["byte_identical"] else ("CHANGED" if (srec["text_changed"] or srec["notes_changed"]) else "REWRITTEN")
        md_diff.append(f"## Slide {srec['slide']}: {tag_s}")
        if srec["diff_lines"]:
            md_diff.extend(["```diff", *srec["diff_lines"][:40], "```", ""])
    write_utf8_lf(rev_dir / "slide_diff.md", "\n".join(md_diff) + "\n")

    # 4. Render PDF & previews
    ren_info = (
        {"render_status": "renderer_unavailable", "renderer": None, "pdf_filename": None, "pdf_sha256": None, "previews": [], "pages": [], "blank_pages": [], "issues": ["renderer_unavailable: render skipped by flag"]}
        if args.skip_render
        else _render_pdf_previews(rev_dir, final_pptx, pdf_name, dpi=args.dpi)
    )

    # 5. Synchronized evidence.json, render.json, evidence_map, speaker_notes, versions, render_and_version_log, result.json
    case_id = str(case_obj.get("case_id") or patch_obj.get("case_id") or intake_info.get("case_id") or src_pptx.stem)
    ev_updates = patch_obj.get("slide_evidence_updates") or {}
    slides_insp = new_insp.get("slides") or []
    content_map = []
    ev_pages = []
    em_lines = [
        f"# Page-Level Evidence Map — {case_id} ({rev_id})",
        "",
        "| Slide | Title | Claim | Sources | Changes | Byte-Identical |",
        "|---:|---|---|---|---|---|",
    ]
    sn_lines = [f"# Speaker Notes — {case_id} ({rev_id})", ""]
    all_sources: List[str] = []
    all_changes: List[str] = []
    speaker_notes_list = []
    for idx_s, sl in enumerate(slides_insp, 1):
        upd = ev_updates.get(str(idx_s)) or {}
        title = str(sl.get("title") or f"Slide {idx_s}")
        claim = str(upd.get("claim") or title)
        srcs = list(upd.get("sources") or [f"{src_pptx.name} slide {idx_s}"])
        chg = str(upd.get("changes") or ("Untouched (byte-identical)" if diff_doc["slides"][idx_s - 1]["byte_identical"] else "Surgically edited"))
        notes_t = str(sl.get("notes") or sl.get("notes_text") or "").strip()
        if not notes_t and diff_doc["slides"][idx_s - 1]["byte_identical"]:
            notes_t = f"Untouched baseline slide {idx_s} ({title}); no speaker notes in original starting deck."
        for sc in srcs:
            if sc not in all_sources:
                all_sources.append(sc)
        all_changes.append(f"Slide {idx_s}: {chg}")
        content_map.append({
            "slide_number": idx_s,
            "title": title,
            "claim": claim,
            "sources": srcs,
            "changes": chg,
            "byte_identical": diff_doc["slides"][idx_s - 1]["byte_identical"],
        })
        ev_pages.append({
            "page": idx_s,
            "title": title,
            "claim": claim,
            "sources": srcs,
            "notes": notes_t,
            "changes": chg,
            "seconds": int(upd.get("seconds") or 45),
            "flags": [],
            "advisories": [],
        })
        em_lines.append(
            f"| {idx_s} | {title.replace('|', '/')} | {claim.replace('|', '/')} | {'; '.join(srcs).replace('|', '/')} | {chg.replace('|', '/')} | {diff_doc['slides'][idx_s - 1]['byte_identical']} |"
        )
        sn_lines.extend([f"## Slide {idx_s}: {title}", "", notes_t or "(no speaker notes)", ""])
        speaker_notes_list.append({"slide_number": idx_s, "title": title, "notes": notes_t})

    cannot_det: List[str] = list(patch_obj.get("cannot_determine") or [])
    if ren_info["render_status"] == "renderer_unavailable":
        cannot_det.append("renderer_unavailable: LibreOffice (soffice) not installed; editable PPTX verified directly via OOXML SHA-256 audit.")
    missing_mat: List[str] = list(patch_obj.get("missing_materials") or [])
    exec_fail: List[str] = []
    if not br["clean_isolation"]:
        exec_fail.append(f"blast_radius_violation: {br}")
    if locked_violations:
        exec_fail.extend(locked_violations)
    if op_errors:
        exec_fail.extend(op_errors)
    if ren_info["blank_pages"]:
        exec_fail.append(f"blank_rendered_pages: {ren_info['blank_pages']}")

    status = "failed" if exec_fail else "completed"
    st_enum = contract.get("status_enum") if isinstance(contract, dict) else None
    if isinstance(st_enum, list) and st_enum and status not in st_enum:
        pref = (["failed", "error", "partial"] if exec_fail else ["completed", "success", "ok", "passed", "done"])
        status = next((x for x in pref if x in st_enum), st_enum[0])
    tax = {"missing_materials": missing_mat, "cannot_determine": cannot_det, "execution_failures": exec_fail}
    final_sha = sha256_file(final_pptx)
    tf_audit = check_template_fidelity(pkg(src_pptx), pkg(final_pptx), template_path=src_pptx)

    # Emit evidence.json & render.json compatible with studio_verify.py
    ev_doc = scrub_public_obj({
        "case_id": case_id,
        "deck_filename": deck_name,
        "pdf_filename": pdf_name,
        "deck_sha256": final_sha,
        "inputs": {src_pptx.name: sha256_file(src_pptx)},
        "template_fidelity": tf_audit,
        "flags": list(exec_fail),
        "advisories": [],
        "seconds": sum(int(p.get("seconds") or 0) for p in ev_pages),
        "pages": ev_pages,
        "source_extract_status": "ok",
        "has_readable_alt_source": True,
        "issue_classification": tax,
        "version": "4.0",
        "render": ren_info["render_status"],
    }, anchor_dirs=[work_dir, input_dir, rev_dir])
    dump(rev_dir / "evidence.json", ev_doc)
    dump(rev_dir / "render.json", {
        "status": ren_info["render_status"],
        "renderer_unavailable": (ren_info["render_status"] == "renderer_unavailable"),
        "deck_sha256": final_sha,
        "pdf_filename": ren_info.get("pdf_filename") or pdf_name,
        "pdf_sha256": ren_info.get("pdf_sha256"),
        "pages": ren_info.get("pages") or [],
        "visual_audit": {"ok": not ren_info["blank_pages"], "blank_pages": ren_info["blank_pages"]},
        "issues": ren_info.get("issues") or [],
    })

    write_utf8_lf(rev_dir / "evidence_map.md", "\n".join(em_lines) + "\n")
    dump(rev_dir / "evidence_map.json", {"case_id": case_id, "status": status, "slides": content_map, "issue_classification": tax})
    write_utf8_lf(rev_dir / "speaker_notes.md", "\n".join(sn_lines) + "\n")

    _save_versions(
        work_dir,
        rev_id,
        {
            "rev": rev_id,
            "parent": args.parent or "rev000_baseline",
            "mode": "surgical_edit",
            "timestamp_utc": _utc_now(),
            "deck_filename": deck_name,
            "deck_sha256": final_sha,
            "slide_count": len(slides_insp),
            "summary": args.summary or patch_obj.get("summary") or f"Surgical edit ({len(ops)} ops)",
            "clean_isolation": br["clean_isolation"],
        },
        rev_dir=rev_dir,
    )

    deliverables = [deck_name, "evidence_map.md", "evidence_map.json", "speaker_notes.md", "slide_diff.md", "slide_diff.json", "edit_report.json", "versions.json", "render_and_version_log.json"]
    if ren_info.get("pdf_filename"):
        deliverables.append(ren_info["pdf_filename"])
    deliverables.extend(ren_info.get("previews") or [])

    render_log = scrub_public_obj({
        "case_id": case_id,
        "rev": rev_id,
        "deck_filename": deck_name,
        "deck_sha256": final_sha,
        "pdf_filename": ren_info.get("pdf_filename"),
        "pdf_sha256": ren_info.get("pdf_sha256"),
        "preview_images": ren_info.get("previews") or [],
        "render_status": ren_info["render_status"],
        "renderer": ren_info.get("renderer"),
        "font_substitutions": ren_info.get("font_substitutions"),
        "template_fidelity": tf_audit,
        "blast_radius": br,
        "deliverables": deliverables,
        "issue_classification": tax,
    }, anchor_dirs=[work_dir, input_dir, rev_dir])
    dump(rev_dir / "render_and_version_log.json", render_log)

    compliance_checks = {
        "template_fidelity": tf_audit,
        "blast_radius": br,
        "locked_violations": locked_violations,
        "render_check": {
            "render_status": ren_info["render_status"],
            "has_pdf": bool(ren_info.get("pdf_filename")),
            "pdf_artifact": ren_info.get("pdf_filename"),
            "previews_count": len(ren_info.get("previews") or []),
            "blank_pages": ren_info.get("blank_pages") or [],
        },
        "issue_classification": tax,
        "overall_ok": not exec_fail,
    }
    summary_text = (
        f"Surgically edited {src_pptx.name} -> {deck_name} ({rev_id}, {len(ops)} ops, "
        f"clean_isolation={br['clean_isolation']}, render={ren_info['render_status']})."
    )
    exp_prop_type = str(((contract.get("properties") or {}).get("export_artifact") or {}).get("type", "")).lower() if isinstance(contract, dict) else ""
    if ren_info.get("pdf_filename"):
        export_val: Any = ren_info["pdf_filename"]
    elif exp_prop_type == "object":
        export_val = {"pdf_path": None, "render_status": ren_info["render_status"], "reason": f"renderer_unavailable ({deck_name} verified)"}
    else:
        export_val = f"renderer_unavailable ({deck_name} verified)"
    alias_map: Dict[str, Any] = {
        "case_id": case_id,
        "status": status,
        "status_reason": summary_text,
        "slide_count": len(slides_insp),
        "editable_source": deck_name,
        "export_artifact": export_val,
        "content_map": content_map,
        "compliance_checks": compliance_checks,
        "exceptions": exec_fail,
        "presentation_path": deck_name,
        "deck_path": deck_name,
        "pdf_path": ren_info.get("pdf_filename"),
        "evidence_map_path": "evidence_map.md",
        "evidence_map": content_map,
        "speaker_notes_path": "speaker_notes.md",
        "speaker_notes": speaker_notes_list,
        "render_log_path": "render_and_version_log.json",
        "render_and_version_record": render_log,
        "slide_diff_path": "slide_diff.md",
        "versions_path": "versions.json",
        "sources": all_sources,
        "changes": all_changes,
        "change_records": all_changes,
        "uncertainty": cannot_det,
        "limitations": cannot_det,
        "missing_materials": missing_mat,
        "cannot_determine": cannot_det,
        "execution_failures": exec_fail,
        "issue_classification": tax,
        "summary": summary_text,
        "deliverables": deliverables,
        "artifacts": deliverables,
        "preview_images": ren_info.get("previews") or [],
        "deck_sha256": final_sha,
        "render_status": ren_info["render_status"],
    }

    allowed = set(contract["allowed_keys"]) if contract.get("allowed_keys") is not None else None
    if allowed is not None:
        result = {}
        for k in list(dict.fromkeys(["case_id"] + list(contract.get("required_keys") or []) + sorted(allowed))):
            if k in allowed and k in alias_map and alias_map[k] is not None:
                result[k] = alias_map[k]
    else:
        result = {
            "case_id": case_id,
            "status": status,
            "status_reason": summary_text,
            "editable_source": deck_name,
            "export_artifact": export_val,
            "presentation_path": deck_name,
            "evidence_map_path": "evidence_map.md",
            "speaker_notes_path": "speaker_notes.md",
            "slide_diff_path": "slide_diff.md",
            "render_log_path": "render_and_version_log.json",
            "versions_path": "versions.json",
            "slide_count": len(slides_insp),
            "content_map": content_map,
            "compliance_checks": compliance_checks,
            "exceptions": exec_fail,
            "sources": all_sources,
            "changes": all_changes,
            "uncertainty": cannot_det,
            "missing_materials": missing_mat,
            "cannot_determine": cannot_det,
            "execution_failures": exec_fail,
            "deliverables": deliverables,
            "deck_sha256": final_sha,
            "render_status": ren_info["render_status"],
        }
        if ren_info.get("pdf_filename"):
            result["pdf_path"] = ren_info["pdf_filename"]
        for rk in contract.get("required_keys") or []:
            if rk not in result and rk in alias_map and alias_map[rk] is not None:
                result[rk] = alias_map[rk]

    result = _conform_result_with_contract(result, contract)
    result = scrub_public_obj(result, anchor_dirs=[work_dir, input_dir, rev_dir])
    dump(rev_dir / "result.json", result)

    # 6. Deliver to --out if clean
    delivered = False
    if out_dir is not None and (not exec_fail or args.force_deliver):
        out_dir.mkdir(parents=True, exist_ok=True)
        for item in sorted(rev_dir.iterdir()):
            if item.is_file() and item.name != "deck.pptx":
                shutil.copy2(item, out_dir / item.name)
        shutil.copy2(final_pptx, out_dir / deck_name)
        delivered = True

    print(json.dumps({
        "ok": not exec_fail,
        "rev": rev_id,
        "status": status,
        "delivered": delivered,
        "deck_filename": deck_name,
        "clean_isolation": br["clean_isolation"],
        "locked_violations": locked_violations,
        "render_status": ren_info["render_status"],
        "out_dir": str(out_dir) if delivered else None,
        "rev_dir": str(rev_dir),
    }, ensure_ascii=False, indent=2))
    return 0 if not exec_fail else 2


def cmd_diff(args: argparse.Namespace) -> int:
    doc = compute_diff_and_blast_radius(Path(args.old).resolve(), Path(args.new).resolve())
    if args.out:
        dump(Path(args.out).resolve(), doc)
    print(json.dumps(doc, ensure_ascii=False, indent=2))
    return 0


def cmd_rollback(args: argparse.Namespace) -> int:
    work_dir = Path(args.work).resolve()
    target_dir = work_dir / args.to
    if not target_dir.is_dir():
        raise FileNotFoundError(f"Revision directory not found: {target_dir}")
    pptxs = sorted(p for p in target_dir.glob("*.pptx") if p.is_file())
    if not pptxs:
        raise FileNotFoundError(f"No .pptx found in {target_dir}")
    src_p = target_dir / "deck.pptx" if (target_dir / "deck.pptx").is_file() else pptxs[0]

    out_dir = Path(args.out).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    deck_name = safe_rel_filename(args.deck_name, default="presentation.pptx")
    shutil.copy2(src_p, out_dir / deck_name)
    for aux in ("evidence.json", "render.json", "evidence_map.md", "evidence_map.json", "speaker_notes.md", "render_and_version_log.json", "result.json", "slide_diff.md", "slide_diff.json"):
        if (target_dir / aux).is_file():
            shutil.copy2(target_dir / aux, out_dir / aux)
    rb_id = f"rollback_to_{args.to}"
    _save_versions(
        work_dir,
        rb_id,
        {
            "rev": rb_id,
            "parent": args.to,
            "mode": "rollback",
            "timestamp_utc": _utc_now(),
            "deck_filename": deck_name,
            "deck_sha256": sha256_file(out_dir / deck_name),
            "summary": f"Lossless rollback to {args.to}",
        },
        rev_dir=out_dir,
    )
    print(json.dumps({"ok": True, "rolled_back_to": args.to, "deck_path": str(out_dir / deck_name), "deck_sha256": sha256_file(out_dir / deck_name)}, ensure_ascii=False, indent=2))
    return 0


def cmd_crop(args: argparse.Namespace) -> int:
    pdf_p = Path(args.pdf).resolve()
    out_p = Path(args.out).resolve()
    out_p.parent.mkdir(parents=True, exist_ok=True)
    fitz = import_pymupdf()
    if fitz is None:
        raise RuntimeError("pymupdf (fitz) is required for manual crop")
    doc = fitz.open(str(pdf_p))
    try:
        page = doc[int(args.page) - 1]
        rect = page.rect
        if args.bbox:
            x0, y0, x1, y1 = [float(v.strip()) for v in args.bbox.split(",")]
            clip = fitz.Rect(rect.x0 + x0 * rect.width, rect.y0 + y0 * rect.height, rect.x0 + x1 * rect.width, rect.y0 + y1 * rect.height)
        else:
            clip = rect
        scale = float(args.dpi) / 72.0
        pix = page.get_pixmap(matrix=fitz.Matrix(scale, scale), clip=clip, alpha=False)
        pix.save(str(out_p))
        print(json.dumps({"ok": True, "out": str(out_p), "width_px": pix.width, "height_px": pix.height}, ensure_ascii=False))
    finally:
        doc.close()
    return 0


def main(argv: Optional[List[str]] = None) -> int:
    ensure_writable_mplconfigdir()
    ap = argparse.ArgumentParser(prog="studio_edit.py", description="Track B Surgical In-Place PPTX Editor, Diff, Rollback & Crop CLI")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p_qe = sub.add_parser("quick-edit", help="Surgical edit + blast-radius SHA-256 check + diff + render + deliver")
    p_qe.add_argument("--source", required=True)
    p_qe.add_argument("--patch", required=True)
    p_qe.add_argument("--work", required=True)
    p_qe.add_argument("--out", default=None)
    p_qe.add_argument("--input", default=None)
    p_qe.add_argument("--case", default=None)
    p_qe.add_argument("--prev-evidence", default=None)
    p_qe.add_argument("--rev", default=None)
    p_qe.add_argument("--parent", default=None)
    p_qe.add_argument("--summary", default="")
    p_qe.add_argument("--deck-name", default=None)
    p_qe.add_argument("--dpi", type=int, default=180)
    p_qe.add_argument("--skip-render", action="store_true")
    p_qe.add_argument("--force-deliver", action="store_true")

    p_df = sub.add_parser("diff", help="Compute slide-by-slide diff and master/slide SHA-256 blast radius")
    p_df.add_argument("--old", required=True)
    p_df.add_argument("--new", required=True)
    p_df.add_argument("--out", default=None)

    p_rb = sub.add_parser("rollback", help="Losslessly restore a recorded revision to output directory")
    p_rb.add_argument("--work", required=True)
    p_rb.add_argument("--to", required=True)
    p_rb.add_argument("--out", required=True)
    p_rb.add_argument("--deck-name", default=None)

    p_cr = sub.add_parser("crop", help="Crop a high-DPI figure from a PDF page")
    p_cr.add_argument("--pdf", required=True)
    p_cr.add_argument("--page", type=int, required=True)
    p_cr.add_argument("--bbox", default=None)
    p_cr.add_argument("--dpi", type=int, default=300)
    p_cr.add_argument("--out", required=True)

    args = ap.parse_args(argv)
    if args.cmd == "quick-edit":
        return cmd_quick_edit(args)
    if args.cmd == "diff":
        return cmd_diff(args)
    if args.cmd == "rollback":
        return cmd_rollback(args)
    if args.cmd == "crop":
        return cmd_crop(args)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
