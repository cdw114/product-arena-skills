#!/usr/bin/env python3
"""render_audit.py — Office-to-PDF/PNG preview rendering + structural/geometry/pixel audit."""
from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Any

from contract_utils import sha256_file
from template_inspect import EMU_PER_INCH


def _find_soffice() -> str | None:
    for name in ("soffice", "libreoffice"):
        p = shutil.which(name)
        if p:
            return p
    for cand in (
        "/usr/bin/soffice",
        "/usr/bin/libreoffice",
        "/usr/local/bin/soffice",
        "C:/Program Files/LibreOffice/program/soffice.exe",
        "C:/Program Files (x86)/LibreOffice/program/soffice.exe",
    ):
        if Path(cand).is_file():
            return cand
    return None


def _pdf_to_pngs(pdf_path: Path, png_dir: Path, dpi: int = 150) -> tuple[list[str], str | None]:
    """Rasterize PDF pages into slide_01.png, slide_02.png, ... using pdftoppm or PyMuPDF."""
    png_dir.mkdir(parents=True, exist_ok=True)
    # Remove stale slide_*.png
    for old in png_dir.glob("slide_*.png"):
        try:
            old.unlink()
        except Exception:
            pass

    pdftoppm = shutil.which("pdftoppm")
    if pdftoppm:
        prefix = png_dir / "slide"
        proc = subprocess.run(
            [pdftoppm, "-png", "-r", str(dpi), str(pdf_path), str(prefix)],
            capture_output=True, text=True, timeout=120,
        )
        if proc.returncode == 0:
            raw_files = sorted(png_dir.glob("slide-*.png"))
            renamed: list[str] = []
            for idx, rf in enumerate(raw_files, start=1):
                dst = png_dir / f"slide_{idx:02d}.png"
                rf.replace(dst)
                renamed.append(str(dst.resolve()))
            if renamed:
                return renamed, "pdftoppm"

    try:
        try:
            import pymupdf as fitz  # type: ignore
        except ImportError:
            import fitz  # type: ignore
        doc = fitz.open(str(pdf_path))
        out: list[str] = []
        scale = dpi / 72.0
        try:
            for idx, page in enumerate(doc, start=1):
                pix = page.get_pixmap(matrix=fitz.Matrix(scale, scale), alpha=False)
                dst = png_dir / f"slide_{idx:02d}.png"
                pix.save(str(dst))
                out.append(str(dst.resolve()))
        finally:
            doc.close()
        if out:
            return out, "pymupdf"
    except Exception:
        pass

    return [], None


def render_pptx_previews(
    pptx_path: Path,
    out_dir: Path,
    pdf_name: str = "preview.pdf",
    dpi: int = 150,
) -> dict[str, Any]:
    """Render .pptx -> PDF -> PNG previews honestly; never fabricates output when renderer is absent."""
    out_dir.mkdir(parents=True, exist_ok=True)
    png_dir = out_dir / "previews"
    target_pdf = out_dir / pdf_name

    soffice = _find_soffice()
    if not soffice:
        return {
            "render_status": "renderer_unavailable",
            "office_tool": None,
            "pdf_tool": None,
            "pdf_preview_path": None,
            "preview_pngs": [],
            "notes": "LibreOffice (soffice) is not installed in this environment; no PDF/PNG preview was fabricated.",
        }

    with tempfile.TemporaryDirectory(prefix="lo_prof_") as prof_dir, tempfile.TemporaryDirectory(prefix="lo_out_") as tmp_out:
        prof_uri = Path(prof_dir).resolve().as_uri()
        cmd = [
            soffice,
            f"-env:UserInstallation={prof_uri}",
            "--headless",
            "--nologo",
            "--nodefault",
            "--norestore",
            "--convert-to",
            "pdf",
            "--outdir",
            tmp_out,
            str(pptx_path.resolve()),
        ]
        try:
            proc = subprocess.run(cmd, capture_output=True, text=True, timeout=180)
        except Exception as exc:
            return {
                "render_status": "failed",
                "office_tool": soffice,
                "pdf_tool": None,
                "pdf_preview_path": None,
                "preview_pngs": [],
                "error": f"soffice execution error: {exc}",
            }

        produced = Path(tmp_out) / f"{pptx_path.stem}.pdf"
        if proc.returncode != 0 or not produced.is_file():
            return {
                "render_status": "failed",
                "office_tool": soffice,
                "pdf_tool": None,
                "pdf_preview_path": None,
                "preview_pngs": [],
                "error": f"soffice exit={proc.returncode}; stderr={(proc.stderr or '')[:500]}",
            }
        shutil.copy2(produced, target_pdf)

    pngs, pdf_tool = _pdf_to_pngs(target_pdf, png_dir, dpi=dpi)
    return {
        "render_status": "ok" if pngs else "pdf_only",
        "office_tool": soffice,
        "pdf_tool": pdf_tool,
        "pdf_preview_path": str(target_pdf.resolve()),
        "pdf_sha256": sha256_file(target_pdf),
        "preview_pngs": pngs,
        "preview_count": len(pngs),
        "dpi": dpi,
    }


def _box_overlap_ratio(a: tuple[float, float, float, float], b: tuple[float, float, float, float]) -> float:
    ix0 = max(a[0], b[0])
    iy0 = max(a[1], b[1])
    ix1 = min(a[2], b[2])
    iy1 = min(a[3], b[3])
    if ix1 <= ix0 or iy1 <= iy0:
        return 0.0
    inter = (ix1 - ix0) * (iy1 - iy0)
    area_a = max(1e-6, (a[2] - a[0]) * (a[3] - a[1]))
    area_b = max(1e-6, (b[2] - b[0]) * (b[3] - b[1]))
    return inter / min(area_a, area_b)


def audit_pptx_geometry(pptx_path: Path) -> dict[str, Any]:
    """Re-open generated .pptx to verify editability, geometry bounds, overlaps, aspect ratios, and notes."""
    try:
        from pptx import Presentation  # type: ignore
    except ImportError as exc:
        return {"passed": False, "error": f"python_pptx_missing: {exc}", "issues": [], "warnings": []}

    try:
        prs = Presentation(str(pptx_path))
    except Exception as exc:
        return {"passed": False, "error": f"pptx_reopen_failed: {exc}", "issues": [{"code": "corrupt_pptx", "detail": str(exc)}], "warnings": []}

    sw = float(prs.slide_width) / EMU_PER_INCH
    sh = float(prs.slide_height) / EMU_PER_INCH
    issues: list[dict[str, Any]] = []
    warnings: list[dict[str, Any]] = []
    slide_stats: list[dict[str, Any]] = []

    for s_idx, slide in enumerate(prs.slides, start=1):
        content_boxes: list[tuple[str, tuple[float, float, float, float], str]] = []
        pic_boxes: list[tuple[float, float, float, float]] = []
        editable_text_shapes = 0
        table_shapes = 0
        min_font_pt: float | None = None
        notes_len = 0

        try:
            if slide.has_notes_slide and slide.notes_slide.notes_text_frame:
                notes_len = len(slide.notes_slide.notes_text_frame.text.strip())
        except Exception:
            pass

        for shp in slide.shapes:
            l = float(shp.left or 0) / EMU_PER_INCH
            t = float(shp.top or 0) / EMU_PER_INCH
            w = float(shp.width or 0) / EMU_PER_INCH
            h = float(shp.height or 0) / EMU_PER_INCH
            box = (l, t, l + w, t + h)

            # Out-of-bounds check (tolerance 0.08 in)
            if w > 0.05 and h > 0.05:
                if l < -0.08 or t < -0.08 or (l + w) > sw + 0.08 or (t + h) > sh + 0.08:
                    issues.append({
                        "slide_number": s_idx,
                        "code": "out_of_bounds",
                        "detail": f"Shape '{shp.name}' box {[round(x, 2) for x in box]} exceeds slide ({round(sw, 2)} x {round(sh, 2)} in).",
                    })

            st = getattr(shp, "shape_type", None)
            if st == 13:  # PICTURE
                pic_boxes.append(box)
                content_boxes.append((shp.name, box, "picture"))
                # Aspect-ratio distortion check
                try:
                    img = shp.image
                    iw, ih = img.size
                    if iw > 0 and ih > 0 and w > 0 and h > 0:
                        nat_r = iw / ih
                        disp_r = w / h
                        drift = abs(disp_r - nat_r) / max(0.01, nat_r)
                        if drift > 0.08:
                            issues.append({
                                "slide_number": s_idx,
                                "code": "image_distorted",
                                "detail": f"Picture '{shp.name}' aspect ratio drifted by {drift:.1%} (natural {nat_r:.2f} vs placed {disp_r:.2f}).",
                            })
                except Exception:
                    pass
                # Detect full-slide uneditable raster dump
                if w >= sw * 0.92 and h >= sh * 0.88:
                    warnings.append({
                        "slide_number": s_idx,
                        "code": "possible_full_slide_image",
                        "detail": f"Picture '{shp.name}' covers >80% of slide area; ensure slide content remains natively editable.",
                    })
            elif getattr(shp, "has_table", False):
                table_shapes += 1
                content_boxes.append((shp.name, box, "table"))
            elif getattr(shp, "has_text_frame", False):
                txt = shp.text_frame.text.strip()
                if txt:
                    editable_text_shapes += 1
                    if w < 0.45 or h < 0.20:
                        issues.append({
                            "slide_number": s_idx,
                            "code": "collapsed_text_box",
                            "detail": f"Text shape '{shp.name}' has collapsed geometry ({w:.2f} x {h:.2f} in), which will stack characters vertically.",
                        })
                    content_boxes.append((shp.name, box, "text"))
                    for p in shp.text_frame.paragraphs:
                        for r in p.runs:
                            if r.font and r.font.size is not None:
                                pt = float(r.font.size.pt)
                                min_font_pt = pt if min_font_pt is None else min(min_font_pt, pt)
                                if pt < 8.5:
                                    issues.append({
                                        "slide_number": s_idx,
                                        "code": "unreadable_font_size",
                                        "detail": f"Shape '{shp.name}' uses tiny font {pt:.1f}pt (<8.5pt).",
                                    })

        # Pairwise overlap check among content shapes (text/picture/table)
        for i in range(len(content_boxes)):
            n1, b1, k1 = content_boxes[i]
            for j in range(i + 1, len(content_boxes)):
                n2, b2, k2 = content_boxes[j]
                ov = _box_overlap_ratio(b1, b2)
                if ov > 0.18:
                    issues.append({
                        "slide_number": s_idx,
                        "code": "shape_overlap",
                        "detail": f"'{n1}' ({k1}) overlaps '{n2}' ({k2}) by {ov:.0%}.",
                    })

        if editable_text_shapes == 0 and table_shapes == 0:
            issues.append({
                "slide_number": s_idx,
                "code": "no_editable_text",
                "detail": "Slide contains no editable native text or table elements.",
            })

        slide_stats.append({
            "slide_number": s_idx,
            "editable_text_shapes": editable_text_shapes,
            "pictures": len(pic_boxes),
            "tables": table_shapes,
            "min_explicit_font_pt": round(min_font_pt, 1) if min_font_pt is not None else None,
            "speaker_notes_chars": notes_len,
        })

    return {
        "passed": len(issues) == 0,
        "reopened_cleanly": True,
        "slides_count": len(prs.slides),
        "slide_dimensions_in": [round(sw, 3), round(sh, 3)],
        "issues": issues,
        "warnings": warnings,
        "slide_stats": slide_stats,
    }


def audit_preview_pngs(png_paths: list[str]) -> dict[str, Any]:
    """Inspect rendered slide PNG previews for blank slides, low contrast, or edge clipping (non-blocking warnings)."""
    if not png_paths:
        return {"checked": False, "reason": "no_preview_pngs", "slides": [], "warnings": []}
    try:
        from PIL import Image  # type: ignore
    except ImportError:
        return {"checked": False, "reason": "pillow_unavailable", "slides": [], "warnings": []}
    try:
        import numpy as np  # type: ignore
    except ImportError:
        np = None  # type: ignore

    slides_metrics: list[dict[str, Any]] = []
    warnings: list[dict[str, Any]] = []

    for idx, p_str in enumerate(png_paths, start=1):
        p = Path(p_str)
        if not p.is_file():
            continue
        with Image.open(p).convert("RGB") as im:
            w, h = im.size
            if np is not None:
                arr = np.asarray(im, dtype=np.float32)
                std = float(arr.std())
                y_lo, y_hi = int(h * 0.20), int(h * 0.86)
                samples = np.concatenate([
                    arr[y_lo:y_hi, :6].reshape(-1, 3),
                    arr[y_lo:y_hi, -6:].reshape(-1, 3),
                    arr[-6:, int(w * 0.15):int(w * 0.85)].reshape(-1, 3),
                ], axis=0)
                bg = np.median(samples, axis=0)
                diff = np.abs(arr - bg).mean(axis=2)
                ink_ratio = float((diff > 18.0).mean())
                fg_diffs = diff[diff > 18.0]
                fg_p90_diff = float(np.percentile(fg_diffs, 90)) if fg_diffs.size > 20 else 0.0
                right_edge_ink = float((diff[int(h * 0.10):int(h * 0.92), -4:] > 25.0).mean())
                bottom_edge_ink = float((diff[-4:, int(w * 0.05):int(w * 0.95)] > 25.0).mean())
            else:
                # Lightweight pure-Pillow downsample fallback when numpy is absent
                small = im.resize((max(32, w // 4), max(24, h // 4)))
                sw_s, sh_s = small.size
                px = list(small.getdata())
                border = [px[y * sw_s] for y in range(sh_s // 5, (sh_s * 4) // 5)] + [px[(sh_s - 1) * sw_s + x] for x in range(sw_s // 5, (sw_s * 4) // 5)]
                bg_r = sorted(c[0] for c in border)[len(border) // 2]
                bg_g = sorted(c[1] for c in border)[len(border) // 2]
                bg_b = sorted(c[2] for c in border)[len(border) // 2]
                diffs = [(abs(c[0] - bg_r) + abs(c[1] - bg_g) + abs(c[2] - bg_b)) / 3.0 for c in px]
                mean_d = sum(diffs) / max(1, len(diffs))
                std = (sum((d - mean_d) ** 2 for d in diffs) / max(1, len(diffs))) ** 0.5
                fg = sorted(d for d in diffs if d > 18.0)
                ink_ratio = len(fg) / max(1, len(diffs))
                fg_p90_diff = fg[int(len(fg) * 0.9)] if len(fg) > 10 else 0.0
                r_col = [diffs[y * sw_s + (sw_s - 1)] for y in range(int(sh_s * 0.10), int(sh_s * 0.92))]
                b_row = [diffs[(sh_s - 1) * sw_s + x] for x in range(int(sw_s * 0.05), int(sw_s * 0.95))]
                right_edge_ink = sum(1 for d in r_col if d > 25.0) / max(1, len(r_col))
                bottom_edge_ink = sum(1 for d in b_row if d > 25.0) / max(1, len(b_row))

            # Avoid false positives on minimalist cover slides (e.g. 99% solid bg + 1 short crisp title line)
            if ink_ratio < 0.0006 or (std < 1.8 and ink_ratio < 0.0018):
                warnings.append({"slide_number": idx, "code": "blank_rendered_slide", "detail": f"Rendered slide {idx} looks nearly blank (ink={ink_ratio:.4f}, std={std:.1f})."})
            elif ink_ratio >= 0.005 and fg_p90_diff < 24.0:
                warnings.append({"slide_number": idx, "code": "low_contrast_rendered_slide", "detail": f"Rendered slide {idx} foreground contrast is low (p90_rgb_diff={fg_p90_diff:.1f}); inspect dark/light text visibility."})
            if right_edge_ink > 0.35 or bottom_edge_ink > 0.45:
                warnings.append({"slide_number": idx, "code": "edge_clip_suspect", "detail": f"Rendered slide {idx} has heavy pixels touching right/bottom edge (R={right_edge_ink:.2f}, B={bottom_edge_ink:.2f}); inspect preview."})

            slides_metrics.append({
                "slide_number": idx,
                "path": str(p.resolve()),
                "size_px": [int(w), int(h)],
                "ink_ratio": round(ink_ratio, 4),
                "fg_p90_rgb_diff": round(fg_p90_diff, 1),
                "right_edge_ink": round(right_edge_ink, 4),
                "bottom_edge_ink": round(bottom_edge_ink, 4),
            })

    return {
        "checked": True,
        "slides_checked": len(slides_metrics),
        "slides": slides_metrics,
        "warnings": warnings,
    }
