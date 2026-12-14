#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
image_tools.py — Spatial grounding, zoomed before/after label crop generation,
ROI vs non-target structural diff analysis, and optional feathered non-target
mask restoration for G04 scientific figure editing.

- Subcommand `inspect` works with pure Python 3.9+ stdlib (enriched by Pillow).
- Pixel subcommands (`grid`, `crops`, `diff`, `guard-composite`) use Pillow
  (with optional numpy acceleration and optional tesseract OCR pre-read).
  If Pillow is absent, they return structured non-crashing JSON explaining the
  unavailable capability.
"""
from __future__ import annotations

import argparse
import json
import math
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from contract_io import read_json, write_json
from env_discover import probe_image_metadata


def _require_pillow():
    try:
        from PIL import Image, ImageChops, ImageDraw, ImageFilter, ImageFont, ImageStat  # type: ignore
        return Image, ImageChops, ImageDraw, ImageFilter, ImageFont, ImageStat
    except Exception:
        return None


def _bbox_1000_to_px(
    bbox: List[float], width: int, height: int, pad: int = 0
) -> Tuple[int, int, int, int]:
    x1 = max(0, int(round(float(bbox[0]) / 1000.0 * width)) - pad)
    y1 = max(0, int(round(float(bbox[1]) / 1000.0 * height)) - pad)
    x2 = min(width, int(round(float(bbox[2]) / 1000.0 * width)) + pad)
    y2 = min(height, int(round(float(bbox[3]) / 1000.0 * height)) + pad)
    if x2 <= x1:
        x2 = min(width, x1 + 4)
    if y2 <= y1:
        y2 = min(height, y1 + 4)
    return x1, y1, x2, y2


def cmd_inspect(args: argparse.Namespace) -> int:
    p = Path(args.image)
    if not p.is_file():
        sys.stderr.write(f"ERROR: image not found: {p}\n")
        return 1
    info = probe_image_metadata(p)
    if args.out:
        write_json(args.out, info)
    print(json.dumps(info, ensure_ascii=False, indent=2))
    return 0


def _load_ui_font(ImageFont, size: int = 16):
    try:
        return ImageFont.load_default(size=size)
    except TypeError:
        return ImageFont.load_default()


def cmd_grid(args: argparse.Namespace) -> int:
    pil = _require_pillow()
    if pil is None:
        out = {"status": "skipped_no_pillow", "message": "Pillow not installed; cannot render grid overlay."}
        print(json.dumps(out, ensure_ascii=False, indent=2))
        return 2
    Image, _, ImageDraw, _, ImageFont, _ = pil

    src = Path(args.image)
    if not src.is_file():
        sys.stderr.write(f"ERROR: image not found: {src}\n")
        return 1

    with Image.open(src) as raw:
        im = raw.convert("RGBA")
    w, h = im.size
    overlay = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    draw = ImageDraw.Draw(overlay)
    font = _load_ui_font(ImageFont, size=14)

    step = max(25, min(250, int(args.step)))
    for v in range(0, 1001, step):
        major = (v % (step * 2) == 0) or (step >= 100)
        color = (220, 40, 40, 155) if major else (40, 120, 220, 95)
        lw = 2 if major else 1
        x = int(round(v / 1000.0 * (w - 1)))
        y = int(round(v / 1000.0 * (h - 1)))
        draw.line([(x, 0), (x, h)], fill=color, width=lw)
        draw.line([(0, y), (w, y)], fill=color, width=lw)
        if major and 0 < v < 1000:
            # Top & bottom x labels
            draw.rectangle([x + 2, 2, x + 32, 16], fill=(255, 255, 255, 210))
            draw.text((x + 4, 3), str(v), fill=(180, 0, 0, 255), font=font)
            # Left y labels
            draw.rectangle([2, y + 2, 32, y + 16], fill=(255, 255, 255, 210))
            draw.text((4, y + 3), str(v), fill=(180, 0, 0, 255), font=font)

    combined = Image.alpha_composite(im, overlay).convert("RGB")
    out_path = Path(args.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    combined.save(out_path, format="PNG")
    print(json.dumps({
        "status": "ok",
        "grid_image": str(out_path),
        "width": w,
        "height": h,
        "step_1000": step,
    }, ensure_ascii=False, indent=2))
    return 0


def _optional_ocr_crop(img_path: Path, lang: str) -> Optional[str]:
    tess = shutil.which("tesseract")
    if not tess:
        return None
    tess_lang = "eng"
    if lang in ("zh", "bilingual", "zh-en", "en-zh"):
        tess_lang = "chi_sim+eng"
    for candidate in (tess_lang, "eng"):
        try:
            res = subprocess.run(
                [tess, str(img_path), "stdout", "-l", candidate, "--psm", "6"],
                capture_output=True, text=True, timeout=10,
            )
            if res.returncode == 0:
                return res.stdout.strip()
        except Exception:
            continue
    return None


def cmd_crops(args: argparse.Namespace) -> int:
    pil = _require_pillow()
    if pil is None:
        print(json.dumps({"status": "skipped_no_pillow", "message": "Pillow not installed; cannot generate crops."}))
        return 2
    Image, _, ImageDraw, _, ImageFont, _ = pil

    orig_p, edit_p = Path(args.orig), Path(args.edited)
    plan = read_json(args.plan)
    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    with Image.open(orig_p) as o_im, Image.open(edit_p) as e_im:
        orig_rgb = o_im.convert("RGB")
        edit_rgb = e_im.convert("RGB")
        w, h = orig_rgb.size
        if edit_rgb.size != (w, h):
            edit_aligned = edit_rgb.resize((w, h), Image.Resampling.LANCZOS)
        else:
            edit_aligned = edit_rgb

    scale = max(1, min(5, int(args.scale)))
    pad = max(0, int(args.pad))
    font = _load_ui_font(ImageFont, size=16)
    target_lang = str(plan.get("target_language", "en"))

    manifest_items: List[Dict[str, Any]] = []
    strip_images = []

    for lbl in plan.get("labels", []):
        lid = str(lbl["id"])
        bbox = lbl.get("bbox_1000")
        if not isinstance(bbox, list) or len(bbox) != 4:
            manifest_items.append({"id": lid, "status": "no_bbox_1000", "compare_image": None})
            continue

        x1, y1, x2, y2 = _bbox_1000_to_px(bbox, w, h, pad=pad)
        crop_o = orig_rgb.crop((x1, y1, x2, y2))
        crop_e = edit_aligned.crop((x1, y1, x2, y2))

        cw, ch = crop_o.size
        up_w, up_h = cw * scale, ch * scale
        crop_o_up = crop_o.resize((up_w, up_h), Image.Resampling.BICUBIC)
        crop_e_up = crop_e.resize((up_w, up_h), Image.Resampling.BICUBIC)

        # Save zoomed edited crop alone for optional OCR
        edited_only_p = out_dir / f"{lid}_edited_zoom.png"
        crop_e_up.save(edited_only_p, format="PNG")
        ocr_text = _optional_ocr_crop(edited_only_p, target_lang) if args.run_ocr else None

        header_h = 30
        gap = 8
        strip = Image.new("RGB", (up_w * 2 + gap, up_h + header_h), (245, 245, 245))
        draw = ImageDraw.Draw(strip)
        draw.rectangle([0, 0, up_w, header_h], fill=(175, 45, 45))
        draw.rectangle([up_w + gap, 0, up_w * 2 + gap, header_h], fill=(35, 130, 65))
        draw.text((8, 6), f"{lid} BEFORE ({cw}x{ch} -> {scale}x)", fill=(255, 255, 255), font=font)
        draw.text((up_w + gap + 8, 6), f"{lid} AFTER (verify exact text & margins)", fill=(255, 255, 255), font=font)
        strip.paste(crop_o_up, (0, header_h))
        strip.paste(crop_e_up, (up_w + gap, header_h))

        comp_p = out_dir / f"{lid}_compare.png"
        strip.save(comp_p, format="PNG")
        strip_images.append(strip)

        manifest_items.append({
            "id": lid,
            "status": "ok",
            "bbox_px": [x1, y1, x2, y2],
            "expected_wrapped_text": lbl.get("wrapped_text") or lbl.get("target_text"),
            "compare_image": str(comp_p),
            "edited_zoom_image": str(edited_only_p),
            "ocr_auxiliary_hint": ocr_text,
        })

    # Build combined vertical contact sheet for quick single-view inspection
    sheet_path = None
    if strip_images:
        max_w = max(im.width for im in strip_images)
        total_h = sum(im.height for im in strip_images) + 10 * (len(strip_images) - 1)
        sheet = Image.new("RGB", (max_w, total_h), (230, 230, 230))
        y_cur = 0
        for im in strip_images:
            sheet.paste(im, (0, y_cur))
            y_cur += im.height + 10
        sheet_path = out_dir / "crops_sheet.png"
        sheet.save(sheet_path, format="PNG")

    result = {
        "status": "ok",
        "crop_count": sum(1 for m in manifest_items if m["status"] == "ok"),
        "contact_sheet": str(sheet_path) if sheet_path else None,
        "crops": manifest_items,
    }
    write_json(out_dir / "crops_manifest.json", result)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


def _compute_masked_metrics(orig_rgb, edit_rgb, roi_mask_l, thresh: int = 15) -> Dict[str, Any]:
    """Compute MAE, changed %, and Pearson luminance correlation inside & outside ROI."""
    w, h = orig_rgb.size
    o_bytes = orig_rgb.tobytes()
    e_bytes = edit_rgb.tobytes()
    m_bytes = roi_mask_l.tobytes()

    in_n = 0
    in_abs_sum = 0
    in_changed = 0

    out_n = 0
    out_abs_sum = 0
    out_changed = 0
    # Sums for Pearson correlation on luminance (subsampled stride for large images if needed)
    sum_x = 0.0
    sum_y = 0.0
    sum_xx = 0.0
    sum_yy = 0.0
    sum_xy = 0.0

    n_pix = w * h
    for i in range(n_pix):
        j = i * 3
        dr = abs(o_bytes[j] - e_bytes[j])
        dg = abs(o_bytes[j + 1] - e_bytes[j + 1])
        db = abs(o_bytes[j + 2] - e_bytes[j + 2])
        d_mean = (dr + dg + db) / 3.0
        changed = 1 if max(dr, dg, db) > thresh else 0
        if m_bytes[i] > 0:
            in_n += 1
            in_abs_sum += d_mean
            in_changed += changed
        else:
            out_n += 1
            out_abs_sum += d_mean
            out_changed += changed
            lx = 0.299 * o_bytes[j] + 0.587 * o_bytes[j + 1] + 0.114 * o_bytes[j + 2]
            ly = 0.299 * e_bytes[j] + 0.587 * e_bytes[j + 1] + 0.114 * e_bytes[j + 2]
            sum_x += lx
            sum_y += ly
            sum_xx += lx * lx
            sum_yy += ly * ly
            sum_xy += lx * ly

    corr = None
    if out_n > 1:
        num = out_n * sum_xy - sum_x * sum_y
        den_x = max(0.0, out_n * sum_xx - sum_x * sum_x)
        den_y = max(0.0, out_n * sum_yy - sum_y * sum_y)
        den = math.sqrt(den_x * den_y)
        corr = round(num / den, 5) if den > 1e-9 else (1.0 if out_abs_sum < 1e-6 else 0.0)

    return {
        "inside_roi_pixels": in_n,
        "inside_roi_mae": round(in_abs_sum / in_n, 3) if in_n else None,
        "inside_roi_changed_pct": round(100.0 * in_changed / in_n, 3) if in_n else None,
        "outside_roi_pixels": out_n,
        "outside_roi_mae": round(out_abs_sum / out_n, 3) if out_n else None,
        "outside_roi_changed_pct": round(100.0 * out_changed / out_n, 3) if out_n else None,
        "outside_roi_luma_corr": corr,
    }


def cmd_diff(args: argparse.Namespace) -> int:
    orig_meta = probe_image_metadata(Path(args.orig))
    edit_meta = probe_image_metadata(Path(args.edited))
    plan = read_json(args.plan)

    ar_orig = orig_meta.get("aspect_ratio") or 0.0
    ar_edit = edit_meta.get("aspect_ratio") or 0.0
    ar_delta = round(abs(ar_orig - ar_edit), 5) if (ar_orig and ar_edit) else None
    res_changed = (orig_meta.get("width") != edit_meta.get("width")) or (orig_meta.get("height") != edit_meta.get("height"))

    pil = _require_pillow()
    if pil is None:
        out = {
            "status": "metadata_only_no_pillow",
            "orig": orig_meta,
            "edited": edit_meta,
            "aspect_ratio_delta": ar_delta,
            "resolution_changed": res_changed,
            "flags": ["ASPECT_RATIO_DRIFT"] if (ar_delta is not None and ar_delta > 0.02) else [],
        }
        if args.out_json:
            write_json(args.out_json, out)
        print(json.dumps(out, ensure_ascii=False, indent=2))
        return 0

    Image, ImageChops, ImageDraw, _, _, ImageStat = pil
    with Image.open(args.orig) as o_im, Image.open(args.edited) as e_im:
        orig_rgb = o_im.convert("RGB")
        edit_rgb = e_im.convert("RGB")
        w, h = orig_rgb.size
        if edit_rgb.size != (w, h):
            edit_aligned = edit_rgb.resize((w, h), Image.Resampling.LANCZOS)
        else:
            edit_aligned = edit_rgb

    # Downscale very large images slightly for fast pure-Python masked loop while keeping exact ROI ratio
    max_side = 1200
    scale_factor = min(1.0, max_side / max(w, h))
    sw, sh = max(1, int(round(w * scale_factor))), max(1, int(round(h * scale_factor)))
    o_eval = orig_rgb.resize((sw, sh), Image.Resampling.BILINEAR) if scale_factor < 1.0 else orig_rgb
    e_eval = edit_aligned.resize((sw, sh), Image.Resampling.BILINEAR) if scale_factor < 1.0 else edit_aligned

    pad = max(0, int(args.pad))
    pad_eval = int(round(pad * scale_factor))
    roi_mask = Image.new("L", (sw, sh), 0)
    mask_draw = ImageDraw.Draw(roi_mask)

    roi_metrics: List[Dict[str, Any]] = []
    flags: List[str] = []

    diff_rgb = ImageChops.difference(o_eval, e_eval)
    for lbl in plan.get("labels", []):
        lid = str(lbl["id"])
        bbox = lbl.get("bbox_1000")
        if not isinstance(bbox, list) or len(bbox) != 4:
            continue
        x1, y1, x2, y2 = _bbox_1000_to_px(bbox, sw, sh, pad=pad_eval)
        mask_draw.rectangle([x1, y1, x2, y2], fill=255)
        roi_diff = diff_rgb.crop((x1, y1, x2, y2))
        st = ImageStat.Stat(roi_diff)
        mae = round(sum(st.mean) / 3.0, 3)
        # Count changed pixels inside this ROI
        gray_roi = roi_diff.convert("L")
        hist = gray_roi.histogram()
        tot = max(1, sum(hist))
        chg = sum(hist[16:])
        chg_pct = round(100.0 * chg / tot, 3)
        roi_metrics.append({"id": lid, "roi_mae": mae, "roi_changed_pct": chg_pct})
        if chg_pct < 0.3:
            flags.append(f"TARGET_BARELY_CHANGED:{lid}")

    global_metrics = _compute_masked_metrics(o_eval, e_eval, roi_mask, thresh=15)

    if ar_delta is not None and ar_delta > 0.02:
        flags.append("ASPECT_RATIO_DRIFT")
    if res_changed:
        flags.append("RESOLUTION_CHANGED")
    out_chg = global_metrics.get("outside_roi_changed_pct")
    out_mae = global_metrics.get("outside_roi_mae")
    out_corr = global_metrics.get("outside_roi_luma_corr")
    if (
        (out_chg is not None and out_chg > 3.5)
        or (out_mae is not None and out_mae > 6.0)
        or (out_corr is not None and out_corr < 0.96)
    ):
        flags.append("NON_TARGET_DRIFT_HIGH")

    # Build diff heatmap highlighting target ROIs (blue outline) vs non-target changes (vivid magenta)
    heatmap_path = None
    if args.out_heatmap:
        heat = orig_rgb.copy().convert("RGBA")
        full_diff = ImageChops.difference(orig_rgb, edit_aligned).convert("L")
        full_mask = roi_mask.resize((w, h), Image.Resampling.NEAREST)
        overlay = Image.new("RGBA", (w, h), (0, 0, 0, 0))
        d_px = full_diff.tobytes()
        m_px = full_mask.tobytes()
        ov_buf = bytearray(w * h * 4)
        for i in range(w * h):
            dv = d_px[i]
            if dv > 15:
                k = i * 4
                if m_px[i] > 0:
                    # Expected target edit change: translucent cyan
                    ov_buf[k : k + 4] = bytes((0, 180, 255, min(180, dv * 2)))
                else:
                    # Unintended non-target drift: vivid magenta/red
                    ov_buf[k : k + 4] = bytes((255, 0, 110, min(220, dv * 3)))
        overlay = Image.frombytes("RGBA", (w, h), bytes(ov_buf))
        heat = Image.alpha_composite(heat, overlay).convert("RGB")
        hdraw = ImageDraw.Draw(heat)
        for lbl in plan.get("labels", []):
            bbox = lbl.get("bbox_1000")
            if isinstance(bbox, list) and len(bbox) == 4:
                bx1, by1, bx2, by2 = _bbox_1000_to_px(bbox, w, h, pad=pad)
                hdraw.rectangle([bx1, by1, bx2, by2], outline=(0, 90, 220), width=2)
        hp = Path(args.out_heatmap)
        hp.parent.mkdir(parents=True, exist_ok=True)
        heat.save(hp, format="PNG")
        heatmap_path = str(hp)

    report = {
        "status": "ok",
        "orig": {"path": orig_meta["path"], "width": orig_meta["width"], "height": orig_meta["height"], "aspect_ratio": ar_orig},
        "edited": {"path": edit_meta["path"], "width": edit_meta["width"], "height": edit_meta["height"], "aspect_ratio": ar_edit},
        "aspect_ratio_delta": ar_delta,
        "resolution_changed": res_changed,
        **global_metrics,
        "roi_metrics": roi_metrics,
        "diff_heatmap": heatmap_path,
        "flags": flags,
    }
    if args.out_json:
        write_json(args.out_json, report)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


def cmd_guard_composite(args: argparse.Namespace) -> int:
    """
    Restore exact unaltered non-target pixels from original image strictly
    outside padded, feathered target ROIs. Use ONLY after verifying the edited
    model output has accurate text inside target ROIs and aligned geometry.
    """
    pil = _require_pillow()
    if pil is None:
        print(json.dumps({"status": "skipped_no_pillow"}))
        return 2
    Image, _, ImageDraw, ImageFilter, _, _ = pil

    plan = read_json(args.plan)
    with Image.open(args.orig) as o_im, Image.open(args.edited) as e_im:
        orig_rgb = o_im.convert("RGB")
        edit_rgb = e_im.convert("RGB")
        w, h = orig_rgb.size
        if edit_rgb.size != (w, h):
            edit_aligned = edit_rgb.resize((w, h), Image.Resampling.LANCZOS)
        else:
            edit_aligned = edit_rgb

    pad = max(4, int(args.pad))
    feather = max(0, int(args.feather))
    mask = Image.new("L", (w, h), 0)
    draw = ImageDraw.Draw(mask)
    boxes_used = []
    for lbl in plan.get("labels", []):
        bbox = lbl.get("bbox_1000")
        if isinstance(bbox, list) and len(bbox) == 4:
            box = _bbox_1000_to_px(bbox, w, h, pad=pad)
            draw.rectangle(box, fill=255)
            boxes_used.append({"id": lbl["id"], "bbox_px": list(box)})

    if not boxes_used:
        sys.stderr.write("ERROR: guard-composite requires bbox_1000 on target labels in label_plan.json.\n")
        return 1

    if feather > 0:
        mask = mask.filter(ImageFilter.GaussianBlur(radius=feather))

    composited = Image.composite(edit_aligned, orig_rgb, mask)
    out_p = Path(args.out)
    out_p.parent.mkdir(parents=True, exist_ok=True)
    composited.save(out_p, format="PNG")
    print(json.dumps({
        "status": "ok",
        "composited_image": str(out_p),
        "pad_px": pad,
        "feather_px": feather,
        "roi_count": len(boxes_used),
        "note": "Visually inspect all ROI edges for seamless blending and re-run diff + crops verification.",
    }, ensure_ascii=False, indent=2))
    return 0


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="Image inspection, spatial grid, crops, diff, and mask guard tools.")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p_ins = sub.add_parser("inspect", help="Inspect image dimensions, format, DPI, SHA-256")
    p_ins.add_argument("image")
    p_ins.add_argument("--out", default="")
    p_ins.set_defaults(func=cmd_inspect)

    p_grid = sub.add_parser("grid", help="Draw 0-1000 coordinate grid overlay for spatial grounding")
    p_grid.add_argument("image")
    p_grid.add_argument("out")
    p_grid.add_argument("--step", type=int, default=100)
    p_grid.set_defaults(func=cmd_grid)

    p_crops = sub.add_parser("crops", help="Generate magnified before/after comparison crops per label")
    p_crops.add_argument("orig")
    p_crops.add_argument("edited")
    p_crops.add_argument("plan")
    p_crops.add_argument("out_dir")
    p_crops.add_argument("--scale", type=int, default=3)
    p_crops.add_argument("--pad", type=int, default=18)
    p_crops.add_argument("--run-ocr", action="store_true")
    p_crops.set_defaults(func=cmd_crops)

    p_diff = sub.add_parser("diff", help="Compute inside-ROI vs non-target structural diff metrics & heatmap")
    p_diff.add_argument("orig")
    p_diff.add_argument("edited")
    p_diff.add_argument("plan")
    p_diff.add_argument("--pad", type=int, default=14)
    p_diff.add_argument("--out-json", default="")
    p_diff.add_argument("--out-heatmap", default="")
    p_diff.set_defaults(func=cmd_diff)

    p_gc = sub.add_parser("guard-composite", help="Optional feathered non-target restoration from original image")
    p_gc.add_argument("orig")
    p_gc.add_argument("edited")
    p_gc.add_argument("plan")
    p_gc.add_argument("out")
    p_gc.add_argument("--pad", type=int, default=20)
    p_gc.add_argument("--feather", type=int, default=6)
    p_gc.set_defaults(func=cmd_guard_composite)

    args = ap.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
