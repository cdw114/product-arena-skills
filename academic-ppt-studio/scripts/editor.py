#!/usr/bin/env python3
"""True byte-exact surgical OOXML PPTX editor with SHA-256 blast-radius isolation, diff, and lossless rollback."""

from __future__ import annotations

import copy
import difflib
import io
import json
import re
import shutil
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from lxml import etree
from pptx import Presentation

from sources import A_NS, P_NS, R_NS, REL_NS, _image_dimensions, _open_pymupdf, _trim_white_border, sha256_bytes, sha256_file

CT_NS = "http://schemas.openxmlformats.org/package/2006/content-types"
NOTES_REL_TYPE = "http://schemas.openxmlformats.org/officeDocument/2006/relationships/notesSlide"
IMAGE_REL_TYPE = "http://schemas.openxmlformats.org/officeDocument/2006/relationships/image"
SLIDE_REL_TYPE = "http://schemas.openxmlformats.org/officeDocument/2006/relationships/slide"
NOTES_CT = "application/vnd.openxmlformats-officedocument.presentationml.notesSlide+xml"
SLIDE_CT = "application/vnd.openxmlformats-officedocument.presentationml.slide+xml"


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _rels_for(part: str) -> str:
    p = part.lstrip("/")
    if "/" not in p:
        return f"_rels/{p}.rels"
    parent, base = p.rsplit("/", 1)
    return f"{parent}/_rels/{base}.rels"


def _resolve_target(base_part: str, target: str) -> str:
    if target.startswith("/"):
        return target.lstrip("/")
    parent = base_part.rsplit("/", 1)[0] if "/" in base_part else ""
    parts = [x for x in (parent.split("/") if parent else []) + target.split("/") if x and x != "."]
    stack: list[str] = []
    for seg in parts:
        if seg == ".." and stack:
            stack.pop()
        elif seg != "..":
            stack.append(seg)
    return "/".join(stack)


def _slide_parts_in_order(zf: zipfile.ZipFile) -> list[str]:
    pres_root = etree.fromstring(zf.read("ppt/presentation.xml"))
    rels_root = etree.fromstring(zf.read("ppt/_rels/presentation.xml.rels"))
    rid_to_target = {
        el.get("Id"): _resolve_target("ppt/presentation.xml", el.get("Target", ""))
        for el in rels_root.findall(f"{{{REL_NS}}}Relationship")
    }
    ordered: list[str] = []
    for sld_id in pres_root.findall(f".//{{{P_NS}}}sldIdLst/{{{P_NS}}}sldId"):
        rid = sld_id.get(f"{{{R_NS}}}id")
        if rid and rid in rid_to_target:
            ordered.append(rid_to_target[rid])
    return ordered


def _notes_part_for_slide(zf: zipfile.ZipFile, slide_part: str) -> str | None:
    rp = _rels_for(slide_part)
    if rp not in zf.namelist():
        return None
    rels_root = etree.fromstring(zf.read(rp))
    for rel in rels_root.findall(f"{{{REL_NS}}}Relationship"):
        if rel.get("Type") == NOTES_REL_TYPE:
            return _resolve_target(slide_part, rel.get("Target", ""))
    return None


def _extract_slide_text(xml_bytes: bytes) -> list[str]:
    root = etree.fromstring(xml_bytes)
    lines: list[str] = []
    for p in root.findall(f".//{{{A_NS}}}p"):
        t = "".join(n.text or "" for n in p.findall(f".//{{{A_NS}}}t")).strip()
        if t:
            lines.append(t)
    return lines


def _extract_notes_text(xml_bytes: bytes | None) -> str:
    if not xml_bytes:
        return ""
    root = etree.fromstring(xml_bytes)
    lines: list[str] = []
    for sp in root.findall(f".//{{{P_NS}}}sp"):
        ph = sp.find(f".//{{{P_NS}}}ph")
        if ph is not None and ph.get("type") == "sldNum":
            continue
        for p in sp.findall(f".//{{{A_NS}}}p"):
            t = "".join(n.text or "" for n in p.findall(f".//{{{A_NS}}}t")).strip()
            if t:
                lines.append(t)
    return "\n".join(lines).strip()


def _replace_in_paragraph(p_el: etree._Element, old: str, new: str) -> int:
    """Replace `old` -> `new` across split <a:r> runs in a paragraph while preserving original <a:rPr> formatting."""
    runs = p_el.findall(f"{{{A_NS}}}r")
    if not runs:
        return 0
    texts = [((r.find(f"{{{A_NS}}}t").text) if r.find(f"{{{A_NS}}}t") is not None else "") or "" for r in runs]
    full = "".join(texts)
    if old not in full:
        return 0

    count = full.count(old)
    replaced = full.replace(old, new)
    # Try run-local replacement first (preserves mixed styling inside the same paragraph!)
    local_hits = 0
    for r in runs:
        t_el = r.find(f"{{{A_NS}}}t")
        if t_el is not None and t_el.text and old in t_el.text:
            local_hits += t_el.text.count(old)
            t_el.text = t_el.text.replace(old, new)
    if local_hits == count:
        return count

    # Cross-run match: put replaced text into first non-empty run (keeping its <a:rPr>) and clear trailing runs
    first_idx = next((i for i, tx in enumerate(texts) if tx), 0)
    t0 = runs[first_idx].find(f"{{{A_NS}}}t")
    if t0 is None:
        t0 = etree.SubElement(runs[first_idx], f"{{{A_NS}}}t")
    t0.text = replaced
    for i, r in enumerate(runs):
        if i != first_idx:
            p_el.remove(r)
    return count


def _find_shape(root: etree._Element, shape_name: str | None = None, shape_id: int | None = None) -> etree._Element | None:
    for sp in root.findall(f".//{{{P_NS}}}sp"):
        cNvPr = sp.find(f".//{{{P_NS}}}cNvPr")
        if cNvPr is None:
            continue
        if shape_id is not None and str(cNvPr.get("id")) == str(shape_id):
            return sp
        if shape_name and (cNvPr.get("name") or "").strip().lower() == shape_name.strip().lower():
            return sp
    return None


def _find_title_shape(root: etree._Element) -> etree._Element | None:
    # 1. Explicit title/ctrTitle placeholder
    for sp in root.findall(f".//{{{P_NS}}}sp"):
        ph = sp.find(f".//{{{P_NS}}}ph")
        if ph is not None and (ph.get("type") or "").lower() in ("title", "ctrtitle"):
            return sp
    # 2. Shape named Title*
    for sp in root.findall(f".//{{{P_NS}}}sp"):
        cNvPr = sp.find(f".//{{{P_NS}}}cNvPr")
        if cNvPr is not None and "title" in (cNvPr.get("name") or "").lower():
            return sp
    # 3. Top-most wide non-badge text shape (skip tiny pill badges like "02 / 04")
    cands: list[tuple[int, int, etree._Element]] = []
    for sp in root.findall(f".//{{{P_NS}}}sp"):
        txb = sp.find(f"{{{P_NS}}}txBody")
        if txb is None:
            continue
        txt = "".join(n.text or "" for n in txb.findall(f".//{{{A_NS}}}t")).strip()
        if len(txt) < 6:
            continue
        off = sp.find(f".//{{{A_NS}}}xfrm/{{{A_NS}}}off")
        ext = sp.find(f".//{{{A_NS}}}xfrm/{{{A_NS}}}ext")
        y = int(off.get("y", "99999999")) if off is not None else 99999999
        cx = int(ext.get("cx", "0")) if ext is not None else 0
        if cx >= 3000000:  # >= ~3.3 inches wide -> rules out corner pill badges
            cands.append((y, -cx, sp))
    if cands:
        cands.sort(key=lambda x: (x[0], x[1]))
        return cands[0][2]
    return None


def _set_shape_paragraphs(sp: etree._Element, lines: list[str]) -> bool:
    txb = sp.find(f"{{{P_NS}}}txBody")
    if txb is None:
        return False
    old_ps = txb.findall(f"{{{A_NS}}}p")
    proto_pPr = None
    proto_rPr = None
    if old_ps:
        ppr = old_ps[0].find(f"{{{A_NS}}}pPr")
        if ppr is not None:
            proto_pPr = copy.deepcopy(ppr)
        for p in old_ps:
            r = p.find(f"{{{A_NS}}}r")
            if r is not None:
                rpr = r.find(f"{{{A_NS}}}rPr")
                if rpr is not None:
                    proto_rPr = copy.deepcopy(rpr)
                    break
        if proto_rPr is None:
            epr = old_ps[0].find(f"{{{A_NS}}}endParaRPr")
            if epr is not None:
                proto_rPr = copy.deepcopy(epr)
                proto_rPr.tag = f"{{{A_NS}}}rPr"

    for p in old_ps:
        txb.remove(p)

    for ln in lines or [""]:
        new_p = etree.SubElement(txb, f"{{{A_NS}}}p")
        if proto_pPr is not None:
            new_p.append(copy.deepcopy(proto_pPr))
        new_r = etree.SubElement(new_p, f"{{{A_NS}}}r")
        if proto_rPr is not None:
            new_r.append(copy.deepcopy(proto_rPr))
        t_el = etree.SubElement(new_r, f"{{{A_NS}}}t")
        t_el.text = ln
    return True


def _update_notes_xml(notes_bytes: bytes | None, new_text: str) -> bytes:
    """Update notes body text in an existing notesSlide XML or construct a minimal valid notesSlide XML."""
    lines = new_text.splitlines() or [new_text]
    if notes_bytes:
        root = etree.fromstring(notes_bytes)
        target_sp = None
        for sp in root.findall(f".//{{{P_NS}}}sp"):
            ph = sp.find(f".//{{{P_NS}}}ph")
            if ph is not None and (ph.get("type") or "").lower() == "body":
                target_sp = sp
                break
        if target_sp is None:
            for sp in root.findall(f".//{{{P_NS}}}sp"):
                ph = sp.find(f".//{{{P_NS}}}ph")
                if ph is not None and ph.get("type") == "sldNum":
                    continue
                if sp.find(f"{{{P_NS}}}txBody") is not None:
                    target_sp = sp
                    break
        if target_sp is not None:
            _set_shape_paragraphs(target_sp, lines)
            return etree.tostring(root, xml_declaration=True, encoding="UTF-8", standalone=True)

    # Minimal valid notesSlide XML
    root = etree.fromstring(
        f'<p:notes xmlns:a="{A_NS}" xmlns:r="{R_NS}" xmlns:p="{P_NS}">'
        '<p:cSld><p:spTree>'
        '<p:nvGrpSpPr><p:cNvPr id="1" name=""/><p:cNvGrpSpPr/><p:nvPr/></p:nvGrpSpPr>'
        '<p:grpSpPr/>'
        '<p:sp><p:nvSpPr><p:cNvPr id="2" name="Notes Placeholder 1"/><p:cNvSpPr><a:spLocks noGrp="1"/></p:cNvSpPr>'
        '<p:nvPr><p:ph type="body" idx="1"/></p:nvPr></p:nvSpPr><p:spPr/>'
        '<p:txBody><a:bodyPr/><a:lstStyle/></p:txBody></p:sp>'
        '</p:spTree></p:cSld></p:notes>'
    )
    sp = root.find(f".//{{{P_NS}}}sp")
    _set_shape_paragraphs(sp, lines)
    return etree.tostring(root, xml_declaration=True, encoding="UTF-8", standalone=True)


def _part_hashes(pptx_path: Path) -> dict[str, str]:
    hashes: dict[str, str] = {}
    with zipfile.ZipFile(pptx_path, "r") as zf:
        for name in sorted(zf.namelist()):
            hashes[name] = sha256_bytes(zf.read(name))
    return hashes


def _load_versions(work_root: Path) -> dict[str, Any]:
    vp = work_root / "versions.json"
    if vp.is_file():
        try:
            return json.loads(vp.read_text(encoding="utf-8"))
        except Exception:
            pass
    return {"revisions": [], "active_rev": None}


def _save_versions(work_root: Path, ledger: dict[str, Any]) -> None:
    (work_root / "versions.json").write_text(json.dumps(ledger, ensure_ascii=False, indent=2), encoding="utf-8")


def _record_revision(work_root: Path, rev_id: str, deck_path: Path, summary: str, parent_rev: str | None = None, kind: str = "edit") -> dict[str, Any]:
    ledger = _load_versions(work_root)
    entry = {
        "rev_id": rev_id,
        "parent_rev": parent_rev,
        "kind": kind,
        "timestamp": _utc_now(),
        "deck_path": str(deck_path),
        "deck_sha256": sha256_file(deck_path),
        "summary": summary,
    }
    ledger["revisions"] = [r for r in ledger["revisions"] if r.get("rev_id") != rev_id]
    ledger["revisions"].append(entry)
    ledger["active_rev"] = rev_id
    _save_versions(work_root, ledger)
    return ledger


def edit_deck(
    source_pptx: Path,
    patch_path: Path,
    work_root: Path,
    rev_id: str = "rev001",
    summary: str = "Surgical in-place edit",
) -> dict[str, Any]:
    """Apply surgical operations from edit_patch.json while keeping untouched slides & masters byte-for-byte identical."""
    work_root.mkdir(parents=True, exist_ok=True)
    # Record immutable rev000_baseline on first edit
    baseline_dir = work_root / "rev000_baseline"
    baseline_pptx = baseline_dir / "deck.pptx"
    if not baseline_pptx.is_file():
        baseline_dir.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source_pptx, baseline_pptx)
        _record_revision(work_root, "rev000_baseline", baseline_pptx, f"Immutable baseline copy of {source_pptx.name}", None, "baseline")

    rev_dir = work_root / rev_id
    rev_dir.mkdir(parents=True, exist_ok=True)
    patch = json.loads(patch_path.read_text(encoding="utf-8"))
    ops = patch.get("operations") or []
    locked_terms = [str(t) for t in (patch.get("locked_terms") or []) if str(t).strip()]
    forbidden_values = [str(v) for v in (patch.get("forbidden_values") or []) if str(v).strip()]
    slide_sources = patch.get("slide_sources") or patch.get("slide_evidence_updates") or {}

    modified_parts: dict[str, bytes] = {}
    new_parts: dict[str, bytes] = {}
    touched_slides: set[int] = set()
    op_log: list[dict[str, Any]] = []
    errors: list[dict[str, Any]] = []

    with zipfile.ZipFile(source_pptx, "r") as zin:
        slide_parts = _slide_parts_in_order(zin)
        n_slides = len(slide_parts)
        parsed_slides: dict[int, etree._Element] = {}
        orig_slide_texts: dict[int, list[str]] = {
            i: _extract_slide_text(zin.read(sp)) for i, sp in enumerate(slide_parts, 1)
        }
        orig_notes_texts: dict[int, str] = {}
        for i, sp in enumerate(slide_parts, 1):
            np = _notes_part_for_slide(zin, sp)
            orig_notes_texts[i] = _extract_notes_text(zin.read(np) if np and np in zin.namelist() else None)

        def _get_slide_root(snum: int) -> etree._Element:
            if snum not in parsed_slides:
                parsed_slides[snum] = etree.fromstring(zin.read(slide_parts[snum - 1]))
            return parsed_slides[snum]

        # Track notes modifications separately so notes-only edits NEVER modify slideN.xml!
        notes_updates: dict[int, str] = {}
        image_updates: list[dict[str, Any]] = []
        structural_ops: list[dict[str, Any]] = []

        for op_i, op in enumerate(ops, 1):
            kind = str(op.get("op") or "").lower().strip()
            snum = op.get("slide") or op.get("slide_number")
            if kind in ("delete_slides", "reorder_slides", "add_slide"):
                structural_ops.append(op)
                continue
            if not isinstance(snum, int) or snum < 1 or snum > n_slides:
                errors.append({"op_index": op_i, "op": kind, "detail": f"Invalid slide number {snum} (valid 1..{n_slides})"})
                continue

            if kind in ("set_notes", "update_notes"):
                notes_updates[snum] = str(op.get("text") or op.get("notes") or "")
                touched_slides.add(snum)
                op_log.append({"op_index": op_i, "op": kind, "slide": snum, "ok": True})
                continue

            if kind == "replace_image":
                img_p = Path(str(op.get("image_path") or op.get("path") or op.get("file") or ""))
                if not img_p.is_file():
                    errors.append({"op_index": op_i, "op": kind, "slide": snum, "detail": f"Image not found: {img_p}"})
                    continue
                if img_p.suffix.lower() == ".pdf":
                    try:
                        fitz = _open_pymupdf()
                        rast_p = rev_dir / f"patched_pdf_s{snum}_{op_i}.png"
                        doc = fitz.open(str(img_p))
                        try:
                            doc[0].get_pixmap(dpi=300, alpha=False).save(str(rast_p))
                        finally:
                            doc.close()
                        _trim_white_border(rast_p, pad_px=8)
                        img_p = rast_p
                    except Exception as exc:
                        errors.append({"op_index": op_i, "op": kind, "slide": snum, "detail": f"PDF image rasterize failed: {exc}"})
                        continue
                image_updates.append(
                    {
                        "slide": snum,
                        "path": img_p,
                        "caption": op.get("caption"),
                        "caption_shape_name": op.get("caption_shape_name"),
                        "caption_shape_id": op.get("caption_shape_id"),
                        "pic_index": int(op.get("pic_index") or 0),
                    }
                )
                touched_slides.add(snum)
                op_log.append({"op_index": op_i, "op": kind, "slide": snum, "caption_synced": bool(op.get("caption")), "ok": True})
                continue

            root = _get_slide_root(snum)
            touched_slides.add(snum)

            if kind == "replace_text":
                old = str(op.get("old") or "")
                new = str(op.get("new") or "")
                if not old:
                    errors.append({"op_index": op_i, "op": kind, "slide": snum, "detail": "Missing 'old' string"})
                    continue
                scope_el = _find_shape(root, op.get("shape_name"), op.get("shape_id")) if (op.get("shape_name") or op.get("shape_id") is not None) else root
                if scope_el is None:
                    errors.append({"op_index": op_i, "op": kind, "slide": snum, "detail": f"Shape not found: {op.get('shape_name') or op.get('shape_id')}"})
                    continue
                hits = sum(_replace_in_paragraph(p, old, new) for p in scope_el.findall(f".//{{{A_NS}}}p"))
                if hits == 0:
                    errors.append({"op_index": op_i, "op": kind, "slide": snum, "detail": f"Text not found on slide {snum}: {old!r}"})
                else:
                    op_log.append({"op_index": op_i, "op": kind, "slide": snum, "hits": hits, "ok": True})

            elif kind in ("set_title", "update_title"):
                sp = _find_title_shape(root)
                if sp is None:
                    errors.append({"op_index": op_i, "op": kind, "slide": snum, "detail": f"No title shape found on slide {snum}"})
                else:
                    _set_shape_paragraphs(sp, [str(op.get("text") or op.get("title") or "")])
                    op_log.append({"op_index": op_i, "op": kind, "slide": snum, "ok": True})

            elif kind in ("set_shape_text", "update_shape", "replace_body", "update_bullets"):
                sp = _find_shape(root, op.get("shape_name"), op.get("shape_id"))
                if sp is None and kind in ("replace_body", "update_bullets"):
                    # Pick largest non-title text shape
                    title_sp = _find_title_shape(root)
                    body_cands = [
                        s for s in root.findall(f".//{{{P_NS}}}sp")
                        if s is not title_sp and s.find(f"{{{P_NS}}}txBody") is not None
                    ]
                    if body_cands:
                        sp = max(
                            body_cands,
                            key=lambda s: len("".join(n.text or "" for n in s.findall(f".//{{{A_NS}}}t"))),
                        )
                if sp is None:
                    errors.append({"op_index": op_i, "op": kind, "slide": snum, "detail": f"Target shape not found on slide {snum}"})
                else:
                    lines = op.get("lines") or op.get("bullets") or op.get("body")
                    if lines is None:
                        lines = str(op.get("text") or "").splitlines()
                    _set_shape_paragraphs(sp, [str(x) for x in lines])
                    op_log.append({"op_index": op_i, "op": kind, "slide": snum, "ok": True})

            elif kind in ("patch_table", "patch_table_cells"):
                tbls = root.findall(f".//{{{A_NS}}}tbl")
                if not tbls:
                    errors.append({"op_index": op_i, "op": kind, "slide": snum, "detail": f"No table found on slide {snum}"})
                else:
                    tbl = tbls[int(op.get("table_index") or 0)]
                    trs = tbl.findall(f"{{{A_NS}}}tr")
                    patched = 0
                    for upd in op.get("updates") or []:
                        ri, ci = int(upd["row"]), int(upd["col"])
                        if 0 <= ri < len(trs):
                            tcs = trs[ri].findall(f"{{{A_NS}}}tc")
                            if 0 <= ci < len(tcs):
                                tx = tcs[ci].find(f"{{{A_NS}}}txBody")
                                if tx is not None:
                                    # Reuse _set_shape_paragraphs style logic on cell txBody
                                    ps = tx.findall(f"{{{A_NS}}}p")
                                    rpr = None
                                    if ps and ps[0].find(f"{{{A_NS}}}r/{{{A_NS}}}rPr") is not None:
                                        rpr = copy.deepcopy(ps[0].find(f"{{{A_NS}}}r/{{{A_NS}}}rPr"))
                                    for p in ps:
                                        tx.remove(p)
                                    np_el = etree.SubElement(tx, f"{{{A_NS}}}p")
                                    nr_el = etree.SubElement(np_el, f"{{{A_NS}}}r")
                                    if rpr is not None:
                                        nr_el.append(rpr)
                                    nt = etree.SubElement(nr_el, f"{{{A_NS}}}t")
                                    nt.text = str(upd.get("text") or "")
                                    patched += 1
                    op_log.append({"op_index": op_i, "op": kind, "slide": snum, "patched_cells": patched, "ok": patched > 0})
            else:
                errors.append({"op_index": op_i, "op": kind, "slide": snum, "detail": f"Unsupported operation: {kind}"})

        # Serialize ONLY slides actually modified by body ops
        for snum, root in parsed_slides.items():
            modified_parts[slide_parts[snum - 1]] = etree.tostring(root, xml_declaration=True, encoding="UTF-8", standalone=True)

        # Apply notes updates (creating new notesSlide only if absent, keeping slideN.xml untouched!)
        ct_root: etree._Element | None = None
        for snum, ntxt in notes_updates.items():
            sp = slide_parts[snum - 1]
            existing_np = _notes_part_for_slide(zin, sp)
            if existing_np and existing_np in zin.namelist():
                modified_parts[existing_np] = _update_notes_xml(zin.read(existing_np), ntxt)
            else:
                new_np = f"ppt/notesSlides/notesSlide{snum}.xml"
                while new_np in zin.namelist() or new_np in new_parts:
                    new_np = new_np.replace(".xml", "_edit.xml")
                new_parts[new_np] = _update_notes_xml(None, ntxt)
                # Link slide rels -> new notesSlide
                rp = _rels_for(sp)
                rels_root = etree.fromstring(modified_parts.get(rp) or zin.read(rp)) if rp in zin.namelist() else etree.Element(f"{{{REL_NS}}}Relationships")
                used_ids = {r.get("Id") for r in rels_root.findall(f"{{{REL_NS}}}Relationship")}
                k = 1
                while f"rId{k}" in used_ids:
                    k += 1
                rel_el = etree.SubElement(rels_root, f"{{{REL_NS}}}Relationship")
                rel_el.set("Id", f"rId{k}")
                rel_el.set("Type", NOTES_REL_TYPE)
                rel_el.set("Target", f"../notesSlides/{Path(new_np).name}")
                modified_parts[rp] = etree.tostring(rels_root, xml_declaration=True, encoding="UTF-8", standalone=True)
                # Link notesSlide rels -> slide
                nrels = etree.Element(f"{{{REL_NS}}}Relationships")
                nrel_el = etree.SubElement(nrels, f"{{{REL_NS}}}Relationship")
                nrel_el.set("Id", "rId1")
                nrel_el.set("Type", SLIDE_REL_TYPE)
                nrel_el.set("Target", f"../slides/{Path(sp).name}")
                new_parts[_rels_for(new_np)] = etree.tostring(nrels, xml_declaration=True, encoding="UTF-8", standalone=True)
                # Register in [Content_Types].xml
                if ct_root is None:
                    ct_root = etree.fromstring(zin.read("[Content_Types].xml"))
                ov = etree.SubElement(ct_root, f"{{{CT_NS}}}Override")
                ov.set("PartName", f"/{new_np}")
                ov.set("ContentType", NOTES_CT)

        # Apply image replacements safely: dedicated media file + aspect-ratio preservation + optional caption sync
        for upd in image_updates:
            snum = upd["slide"]
            img_p: Path = upd["path"]
            cap_text = upd.get("caption")
            pic_idx = upd.get("pic_index", 0)
            sp = slide_parts[snum - 1]
            rp = _rels_for(sp)
            if rp not in zin.namelist():
                errors.append({"op": "replace_image", "slide": snum, "detail": "Slide has no relationships part"})
                continue
            rels_root = etree.fromstring(modified_parts.get(rp) or zin.read(rp))
            img_rels = [r for r in rels_root.findall(f"{{{REL_NS}}}Relationship") if r.get("Type") == IMAGE_REL_TYPE]
            if not img_rels:
                errors.append({"op": "replace_image", "slide": snum, "detail": f"No image relationship on slide {snum}"})
                continue
            img_rel = img_rels[min(pic_idx, len(img_rels) - 1)]
            target_rid = img_rel.get("Id")
            ext = img_p.suffix.lstrip(".").lower() or "png"
            new_media = f"ppt/media/patched_s{snum}_{sha256_file(img_p)[:8]}.{ext}"
            new_parts[new_media] = img_p.read_bytes()
            img_rel.set("Target", f"../media/{Path(new_media).name}")
            modified_parts[rp] = etree.tostring(rels_root, xml_declaration=True, encoding="UTF-8", standalone=True)
            # Ensure extension default in [Content_Types].xml
            if ct_root is None:
                ct_root = etree.fromstring(zin.read("[Content_Types].xml"))
            exts = {el.get("Extension", "").lower() for el in ct_root.findall(f"{{{CT_NS}}}Default")}
            if ext not in exts:
                d_el = etree.SubElement(ct_root, f"{{{CT_NS}}}Default")
                d_el.set("Extension", ext)
                d_el.set("ContentType", "image/jpeg" if ext in ("jpg", "jpeg") else f"image/{ext}")

            # Fit <p:pic> frame to natural aspect ratio (centered in original box) & sync nearby caption textbox if provided
            w_px, h_px = _image_dimensions(img_p)
            if (w_px > 0 and h_px > 0) or cap_text:
                s_root = _get_slide_root(snum)
                pics = s_root.findall(f".//{{{P_NS}}}pic")
                pic_el = None
                for pe in pics:
                    blip = pe.find(f".//{{{A_NS}}}blip")
                    if blip is not None and blip.get(f"{{{R_NS}}}embed") == target_rid:
                        pic_el = pe
                        break
                if pic_el is None and pics:
                    pic_el = pics[min(pic_idx, len(pics) - 1)]
                pic_box_emu = None
                if pic_el is not None:
                    off = pic_el.find(f".//{{{A_NS}}}xfrm/{{{A_NS}}}off")
                    ext_el = pic_el.find(f".//{{{A_NS}}}xfrm/{{{A_NS}}}ext")
                    if off is not None and ext_el is not None:
                        ox, oy = int(off.get("x", "0")), int(off.get("y", "0"))
                        ocx, ocy = int(ext_el.get("cx", "0")), int(ext_el.get("cy", "0"))
                        pic_box_emu = (ox, oy, ocx, ocy)
                        if w_px > 0 and h_px > 0 and ocx > 0 and ocy > 0:
                            nat_asp = w_px / h_px
                            if (ocx / ocy) > nat_asp:
                                ncy = ocy
                                ncx = int(round(ocy * nat_asp))
                            else:
                                ncx = ocx
                                ncy = int(round(ocx / nat_asp))
                            off.set("x", str(ox + (ocx - ncx) // 2))
                            off.set("y", str(oy + (ocy - ncy) // 2))
                            ext_el.set("cx", str(ncx))
                            ext_el.set("cy", str(ncy))
                if cap_text:
                    cap_sp = _find_shape(s_root, upd.get("caption_shape_name"), upd.get("caption_shape_id"))
                    if cap_sp is None and pic_box_emu is not None:
                        ox, oy, ocx, ocy = pic_box_emu
                        p_bot = oy + ocy
                        best_d = 914400 * 1.1  # within 1.1 in below picture
                        for sp_c in s_root.findall(f".//{{{P_NS}}}sp"):
                            if sp_c.find(f"{{{P_NS}}}txBody") is None:
                                continue
                            coff = sp_c.find(f".//{{{A_NS}}}xfrm/{{{A_NS}}}off")
                            cext = sp_c.find(f".//{{{A_NS}}}xfrm/{{{A_NS}}}ext")
                            if coff is None or cext is None:
                                continue
                            cx, cy = int(coff.get("x", "0")), int(coff.get("y", "0"))
                            ccx = int(cext.get("cx", "0"))
                            if cy >= p_bot - 200000 and (cy - p_bot) < best_d and (cx + ccx) > ox and cx < (ox + ocx):
                                best_d = cy - p_bot
                                cap_sp = sp_c
                    if cap_sp is not None:
                        _set_shape_paragraphs(cap_sp, [str(cap_text)])
                modified_parts[sp] = etree.tostring(s_root, xml_declaration=True, encoding="UTF-8", standalone=True)

        # Apply structural ops (delete/reorder/add_slide) on presentation.xml while keeping untouched slide XMLs byte-identical
        if structural_ops:
            pres_root = etree.fromstring(zin.read("ppt/presentation.xml"))
            pres_rels_root = etree.fromstring(modified_parts.get("ppt/_rels/presentation.xml.rels") or zin.read("ppt/_rels/presentation.xml.rels"))
            pres_rels_dirty = False
            sld_lst = pres_root.find(f"{{{P_NS}}}sldIdLst")
            if sld_lst is not None:
                items = list(sld_lst.findall(f"{{{P_NS}}}sldId"))
                for sop in structural_ops:
                    sk = str(sop.get("op") or "").lower()
                    if sk == "delete_slides":
                        to_del = {int(x) for x in (sop.get("slides") or [])}
                        for i_1b, el in enumerate(list(items), 1):
                            if i_1b in to_del:
                                sld_lst.remove(el)
                        items = list(sld_lst.findall(f"{{{P_NS}}}sldId"))
                        op_log.append({"op": sk, "slides": sorted(to_del), "ok": True})
                    elif sk == "reorder_slides":
                        order = [int(x) for x in (sop.get("order") or [])]
                        if sorted(order) == list(range(1, len(items) + 1)):
                            for el in items:
                                sld_lst.remove(el)
                            for idx1 in order:
                                sld_lst.append(items[idx1 - 1])
                            items = list(sld_lst.findall(f"{{{P_NS}}}sldId"))
                            op_log.append({"op": sk, "order": order, "ok": True})
                        else:
                            errors.append({"op": sk, "detail": f"Invalid reorder permutation {order} for {len(items)} slides"})
                    elif sk == "add_slide":
                        # Clone a template slide into a fresh slide part so ALL existing slides stay 100% SHA-256 byte-identical
                        if sop.get("clone_from") is not None:
                            clone_idx = max(1, min(len(slide_parts), int(sop["clone_from"])))
                        else:
                            # Prefer cloning a text-only content slide (no picture, table, or chart) if present
                            clone_idx = min(2, len(slide_parts))
                            for ci in range(2, len(slide_parts) + 1):
                                c_root = etree.fromstring(zin.read(slide_parts[ci - 1]))
                                if not c_root.findall(f".//{{{P_NS}}}pic") and not c_root.findall(f".//{{{A_NS}}}tbl") and not c_root.findall(f".//{{{P_NS}}}graphicFrame"):
                                    clone_idx = ci
                                    break
                        src_sp = slide_parts[clone_idx - 1]
                        existing_names = set(zin.namelist()) | set(new_parts.keys())
                        next_num = len(slide_parts) + 1
                        while f"ppt/slides/slide{next_num}.xml" in existing_names:
                            next_num += 1
                        new_sp = f"ppt/slides/slide{next_num}.xml"
                        new_root = etree.fromstring(zin.read(src_sp))
                        # Strip embedded chart frames so cloned slide never shares a ppt/charts/chartN.xml part with source slide
                        for gf in list(new_root.findall(f".//{{{P_NS}}}graphicFrame")):
                            if gf.find(".//{http://schemas.openxmlformats.org/drawingml/2006/chart}chart") is not None:
                                gf.getparent().remove(gf)
                        if sop.get("clear_pictures", True):
                            removed_pic_boxes: list[tuple[int, int, int, int]] = []
                            for pic in list(new_root.findall(f".//{{{P_NS}}}pic")):
                                poff = pic.find(f".//{{{A_NS}}}xfrm/{{{A_NS}}}off")
                                pext = pic.find(f".//{{{A_NS}}}xfrm/{{{A_NS}}}ext")
                                if poff is not None and pext is not None:
                                    removed_pic_boxes.append((int(poff.get("x", "0")), int(poff.get("y", "0")), int(pext.get("cx", "0")), int(pext.get("cy", "0"))))
                                pic.getparent().remove(pic)
                            # Also remove orphaned white-card backdrops behind removed pictures and orphaned picture captions below them
                            for px, py, pcx, pcy in removed_pic_boxes:
                                for sp_c in list(new_root.findall(f".//{{{P_NS}}}sp")):
                                    soff = sp_c.find(f".//{{{A_NS}}}xfrm/{{{A_NS}}}off")
                                    sext = sp_c.find(f".//{{{A_NS}}}xfrm/{{{A_NS}}}ext")
                                    if soff is None or sext is None:
                                        continue
                                    sx, sy = int(soff.get("x", "0")), int(soff.get("y", "0"))
                                    scx, scy = int(sext.get("cx", "0")), int(sext.get("cy", "0"))
                                    stxt = "".join(n.text or "" for n in sp_c.findall(f".//{{{A_NS}}}t")).strip()
                                    # Empty backdrop card enclosing the removed pic
                                    if not stxt and sx <= px + 100000 and sy <= py + 100000 and (sx + scx) >= (px + pcx - 100000) and (sy + scy) >= (py + pcy - 100000):
                                        sp_c.getparent().remove(sp_c)
                                    # Caption directly beneath removed pic
                                    elif stxt and sy >= (py + pcy - 200000) and sy <= (py + pcy + 914400) and (sx + scx) > px and sx < (px + pcx) and scy < 914400:
                                        sp_c.getparent().remove(sp_c)
                        tsp = _find_title_shape(new_root)
                        if sop.get("title") and tsp is not None:
                            _set_shape_paragraphs(tsp, [str(sop["title"])])
                        new_lines = sop.get("bullets") or sop.get("lines") or sop.get("body")
                        if new_lines is not None:
                            bcands = [s for s in new_root.findall(f".//{{{P_NS}}}sp") if s is not tsp and s.find(f"{{{P_NS}}}txBody") is not None]
                            if bcands:
                                bsp = max(bcands, key=lambda s: len("".join(n.text or "" for n in s.findall(f".//{{{A_NS}}}t"))))
                                _set_shape_paragraphs(bsp, [str(x) for x in new_lines])
                                # Update or clear a cloned subtitle/claim banner if another non-title text shape remains
                                for other_sp in bcands:
                                    if other_sp is bsp:
                                        continue
                                    if sop.get("claim"):
                                        _set_shape_paragraphs(other_sp, [str(sop["claim"])])
                                    elif not sop.get("keep_other_text", False):
                                        _set_shape_paragraphs(other_sp, [""])
                        new_parts[new_sp] = etree.tostring(new_root, xml_declaration=True, encoding="UTF-8", standalone=True)
                        # Copy layout relationship cleanly (drop old notesSlide rel so cloned slide doesn't share notes)
                        src_rp = _rels_for(src_sp)
                        new_rels = etree.Element(f"{{{REL_NS}}}Relationships")
                        if src_rp in zin.namelist():
                            for rel in etree.fromstring(zin.read(src_rp)).findall(f"{{{REL_NS}}}Relationship"):
                                rtype = rel.get("Type") or ""
                                if rtype == NOTES_REL_TYPE or rtype.endswith("/chart"):
                                    continue
                                if sop.get("clear_pictures", True) and rtype == IMAGE_REL_TYPE:
                                    continue
                                new_rels.append(copy.deepcopy(rel))
                        # Optional notes for added slide
                        if sop.get("notes"):
                            new_np = f"ppt/notesSlides/notesSlide{next_num}.xml"
                            while new_np in existing_names:
                                new_np = new_np.replace(".xml", "_add.xml")
                            new_parts[new_np] = _update_notes_xml(None, str(sop["notes"]))
                            used_sr = {r.get("Id") for r in new_rels.findall(f"{{{REL_NS}}}Relationship")}
                            nk = 1
                            while f"rId{nk}" in used_sr:
                                nk += 1
                            nr = etree.SubElement(new_rels, f"{{{REL_NS}}}Relationship")
                            nr.set("Id", f"rId{nk}")
                            nr.set("Type", NOTES_REL_TYPE)
                            nr.set("Target", f"../notesSlides/{Path(new_np).name}")
                            nrels = etree.Element(f"{{{REL_NS}}}Relationships")
                            nrel = etree.SubElement(nrels, f"{{{REL_NS}}}Relationship")
                            nrel.set("Id", "rId1")
                            nrel.set("Type", SLIDE_REL_TYPE)
                            nrel.set("Target", f"../slides/{Path(new_sp).name}")
                            new_parts[_rels_for(new_np)] = etree.tostring(nrels, xml_declaration=True, encoding="UTF-8", standalone=True)
                            if ct_root is None:
                                ct_root = etree.fromstring(zin.read("[Content_Types].xml"))
                            ov_n = etree.SubElement(ct_root, f"{{{CT_NS}}}Override")
                            ov_n.set("PartName", f"/{new_np}")
                            ov_n.set("ContentType", NOTES_CT)
                        new_parts[_rels_for(new_sp)] = etree.tostring(new_rels, xml_declaration=True, encoding="UTF-8", standalone=True)
                        # Register new slide in presentation.xml.rels, presentation.xml sldIdLst, and [Content_Types].xml
                        used_pr = {r.get("Id") for r in pres_rels_root.findall(f"{{{REL_NS}}}Relationship")}
                        pk = 1
                        while f"rId{pk}" in used_pr:
                            pk += 1
                        pr_el = etree.SubElement(pres_rels_root, f"{{{REL_NS}}}Relationship")
                        pr_el.set("Id", f"rId{pk}")
                        pr_el.set("Type", SLIDE_REL_TYPE)
                        pr_el.set("Target", f"slides/{Path(new_sp).name}")
                        pres_rels_dirty = True
                        max_sid = max([int(el.get("id", "256")) for el in items] or [256])
                        new_sid = etree.Element(f"{{{P_NS}}}sldId")
                        new_sid.set("id", str(max_sid + 1))
                        new_sid.set(f"{{{R_NS}}}id", f"rId{pk}")
                        ins_after = sop.get("insert_after")
                        if isinstance(ins_after, int) and 0 <= ins_after < len(items):
                            sld_lst.insert(ins_after, new_sid)
                            touched_slides.add(ins_after + 1)
                        else:
                            sld_lst.append(new_sid)
                            touched_slides.add(len(items) + 1)
                        items = list(sld_lst.findall(f"{{{P_NS}}}sldId"))
                        if ct_root is None:
                            ct_root = etree.fromstring(zin.read("[Content_Types].xml"))
                        ov_s = etree.SubElement(ct_root, f"{{{CT_NS}}}Override")
                        ov_s.set("PartName", f"/{new_sp}")
                        ov_s.set("ContentType", SLIDE_CT)
                        op_log.append({"op": sk, "new_part": new_sp, "clone_from": clone_idx, "ok": True})
                modified_parts["ppt/presentation.xml"] = etree.tostring(pres_root, xml_declaration=True, encoding="UTF-8", standalone=True)
                if pres_rels_dirty:
                    modified_parts["ppt/_rels/presentation.xml.rels"] = etree.tostring(pres_rels_root, xml_declaration=True, encoding="UTF-8", standalone=True)

        if ct_root is not None:
            modified_parts["[Content_Types].xml"] = etree.tostring(ct_root, xml_declaration=True, encoding="UTF-8", standalone=True)

        # Write output ZIP copying EVERY untouched part byte-for-byte
        out_pptx = rev_dir / "deck.pptx"
        with zipfile.ZipFile(out_pptx, "w") as zout:
            for info in zin.infolist():
                if info.filename in modified_parts:
                    zout.writestr(info.filename, modified_parts[info.filename], compress_type=zipfile.ZIP_DEFLATED)
                else:
                    # Raw byte-exact preservation
                    zout.writestr(info, zin.read(info.filename))
            for fname, fbytes in new_parts.items():
                zout.writestr(fname, fbytes, compress_type=zipfile.ZIP_DEFLATED)

    # Sanity-check output with python-pptx immediately
    try:
        chk_prs = Presentation(str(out_pptx))
        final_slide_count = len(chk_prs.slides)
    except Exception as exc:
        errors.append({"op": "pptx_load_check", "detail": f"Edited PPTX failed python-pptx load: {exc}"})
        final_slide_count = 0

    # Compute exact SHA-256 blast-radius & slide-by-slide text diff
    before_h = _part_hashes(source_pptx)
    after_h = _part_hashes(out_pptx)
    masters_layouts_themes = [
        p for p in before_h
        if p.startswith(("ppt/slideMasters/", "ppt/slideLayouts/", "ppt/theme/"))
    ]
    changed_mlt = [p for p in masters_layouts_themes if before_h.get(p) != after_h.get(p)]

    slide_diffs: list[dict[str, Any]] = []
    term_violations: list[str] = []
    evidence_slides: list[dict[str, Any]] = []
    notes_md_lines = [f"# Speaker Notes — {rev_id}\n"]

    with zipfile.ZipFile(out_pptx, "r") as zout:
        new_slide_parts = _slide_parts_in_order(zout)
        for idx, sp in enumerate(new_slide_parts, 1):
            xml_b = zout.read(sp)
            after_lines = _extract_slide_text(xml_b)
            before_lines = orig_slide_texts.get(idx, [])
            np = _notes_part_for_slide(zout, sp)
            after_notes = _extract_notes_text(zout.read(np) if np and np in zout.namelist() else None)
            before_notes = orig_notes_texts.get(idx, "")
            byte_same = before_h.get(sp) == after_h.get(sp)
            udiff = list(difflib.unified_diff(before_lines, after_lines, fromfile=f"before/slide{idx}", tofile=f"after/slide{idx}", lineterm=""))
            slide_text_joined = "\n".join(after_lines)

            if idx in touched_slides:
                orig_joined = "\n".join(before_lines)
                for term in locked_terms:
                    if term in orig_joined and term not in slide_text_joined:
                        term_violations.append(f"Slide {idx} lost locked term '{term}'")
                for bad in forbidden_values:
                    if bad in slide_text_joined or bad in after_notes:
                        term_violations.append(f"Slide {idx} (body or speaker notes) still contains forbidden value '{bad}'")

            slide_diffs.append(
                {
                    "slide_number": idx,
                    "part": sp,
                    "byte_identical": byte_same,
                    "sha256_before": before_h.get(sp),
                    "sha256_after": after_h.get(sp),
                    "notes_changed": before_notes != after_notes,
                    "text_diff": udiff,
                }
            )
            s_meta = slide_sources.get(str(idx)) or {}
            srcs = s_meta.get("sources") if isinstance(s_meta, dict) else (s_meta if isinstance(s_meta, list) else [])
            chg = s_meta.get("changes", "") if isinstance(s_meta, dict) else ""
            if not chg:
                chg = "Unchanged (byte-identical)" if (byte_same and before_notes == after_notes) else "Surgically updated in place"
            title_now = after_lines[0] if after_lines else f"Slide {idx}"
            evidence_slides.append(
                {
                    "slide_number": idx,
                    "title": title_now[:140],
                    "claim": (s_meta.get("claim") if isinstance(s_meta, dict) else None) or title_now[:140],
                    "sources": srcs or ([source_pptx.name] if byte_same else []),
                    "changes": chg,
                    "byte_identical": byte_same,
                }
            )
            notes_md_lines.append(f"## Slide {idx}: {title_now}\n")
            notes_md_lines.append((after_notes or "(Unchanged / no notes)") + "\n")

    untouched_changed = [
        sd["slide_number"]
        for sd in slide_diffs
        if sd["slide_number"] not in touched_slides and not sd["byte_identical"]
    ]
    if changed_mlt:
        errors.append({"op": "blast_radius", "detail": f"Masters/layouts/themes modified: {changed_mlt}"})
    if untouched_changed:
        errors.append({"op": "blast_radius", "detail": f"Untouched slides modified: {untouched_changed}"})
    if term_violations:
        errors.append({"op": "locked_terms", "detail": "; ".join(term_violations)})

    diff_report = {
        "rev_id": rev_id,
        "source_pptx": str(source_pptx),
        "output_pptx": str(out_pptx),
        "slide_count": final_slide_count,
        "touched_slides": sorted(touched_slides),
        "untouched_slides_preserved": len(untouched_changed) == 0,
        "masters_layouts_themes_preserved": len(changed_mlt) == 0,
        "changed_master_layout_theme_parts": changed_mlt,
        "terminology_violations": term_violations,
        "operations_applied": op_log,
        "slides": slide_diffs,
    }
    (rev_dir / "slide_diff.json").write_text(json.dumps(diff_report, ensure_ascii=False, indent=2), encoding="utf-8")

    # Compact readable slide_diff.md
    dmd = [
        f"# Surgical Slide Diff ({rev_id})\n",
        f"- **Untouched slides byte-identical**: `{diff_report['untouched_slides_preserved']}`",
        f"- **Masters / layouts / themes byte-identical**: `{diff_report['masters_layouts_themes_preserved']}`",
        f"- **Terminology violations**: `{len(term_violations)}`\n",
        "| Slide | Part | Byte-Identical | Notes Changed | SHA-256 (after) |",
        "|---:|---|---:|---:|---|",
    ]
    for sd in slide_diffs:
        dmd.append(f"| {sd['slide_number']} | `{sd['part']}` | `{sd['byte_identical']}` | `{sd['notes_changed']}` | `{(sd['sha256_after'] or '')[:16]}` |")
    for sd in slide_diffs:
        if sd["text_diff"]:
            dmd.append(f"\n### Slide {sd['slide_number']} Text Diff\n```diff\n" + "\n".join(sd["text_diff"]) + "\n```")
    (rev_dir / "slide_diff.md").write_text("\n".join(dmd) + "\n", encoding="utf-8")

    ev_map = {
        "rev_id": rev_id,
        "slide_count": final_slide_count,
        "deck_sha256": sha256_file(out_pptx),
        "slides": evidence_slides,
    }
    (rev_dir / "evidence_map.json").write_text(json.dumps(ev_map, ensure_ascii=False, indent=2), encoding="utf-8")
    ev_md = ["# Slide-by-Slide Evidence Map\n", "| Slide | Title | Byte-Identical | Sources | Changes |", "|---:|---|---:|---|---|"]
    for es in evidence_slides:
        ev_md.append(f"| {es['slide_number']} | {es['title']} | `{es['byte_identical']}` | {'; '.join(es['sources']) or '—'} | {es['changes']} |")
    (rev_dir / "evidence_map.md").write_text("\n".join(ev_md) + "\n", encoding="utf-8")
    (rev_dir / "speaker_notes.md").write_text("\n".join(notes_md_lines), encoding="utf-8")
    (rev_dir / "edit_patch.json").write_text(json.dumps(patch, ensure_ascii=False, indent=2), encoding="utf-8")

    _record_revision(work_root, rev_id, out_pptx, summary, "rev000_baseline", "edit")

    edit_report = {
        "status": "error" if errors else "ok",
        "rev_id": rev_id,
        "deck_path": str(out_pptx),
        "deck_sha256": ev_map["deck_sha256"],
        "slide_count": final_slide_count,
        "blast_radius": {
            "touched_slides": sorted(touched_slides),
            "untouched_slides_preserved": diff_report["untouched_slides_preserved"],
            "masters_layouts_themes_preserved": diff_report["masters_layouts_themes_preserved"],
        },
        "errors": errors,
        "advisories": [],
    }
    (rev_dir / "edit_report.json").write_text(json.dumps(edit_report, ensure_ascii=False, indent=2), encoding="utf-8")
    return edit_report


def rollback_revision(work_root: Path, to_rev: str, as_rev: str, reason: str = "Rollback regression") -> dict[str, Any]:
    """Losslessly copy an earlier revision into a new immutable revision directory and record it in versions.json."""
    ledger = _load_versions(work_root)
    target = next((r for r in ledger["revisions"] if r.get("rev_id") == to_rev), None)
    if target is None:
        raise ValueError(f"Revision '{to_rev}' not found in {work_root / 'versions.json'}")
    src_deck = Path(target["deck_path"])
    if not src_deck.is_file():
        raise FileNotFoundError(f"Recorded deck missing: {src_deck}")

    dst_dir = work_root / as_rev
    dst_dir.mkdir(parents=True, exist_ok=True)
    dst_deck = dst_dir / "deck.pptx"
    shutil.copy2(src_deck, dst_deck)
    for aux in ("evidence_map.json", "evidence_map.md", "speaker_notes.md"):
        ap = src_deck.parent / aux
        if ap.is_file():
            shutil.copy2(ap, dst_dir / aux)

    _record_revision(work_root, as_rev, dst_deck, f"Rollback to {to_rev}: {reason}", to_rev, "rollback")
    return {
        "status": "ok",
        "rev_id": as_rev,
        "restored_from": to_rev,
        "deck_path": str(dst_deck),
        "sha256_exact_match": sha256_file(dst_deck) == target["deck_sha256"],
        "deck_sha256": sha256_file(dst_deck),
    }
