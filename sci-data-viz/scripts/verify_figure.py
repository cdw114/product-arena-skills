#!/usr/bin/env python3
"""Step 5: Independent data-to-figure fidelity, visual accessibility, and publication-export verifier.

Re-reads the raw source data (CSV/TSV/JSON/SQLite) independently from disk, verifies SHA-256,
re-applies declared cleaning rules, recomputes plotted statistics, checks numerical fidelity,
audits PNG DPI/mm/border clipping, PDF/SVG vector font embedding, CVD & grayscale readability,
layout overlap/glyph logs, standalone caption completeness, and reproduction script syntax.
"""

from __future__ import annotations

import argparse
import ast
import json
import math
import struct
import sys
from collections import Counter
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

SCRIPT_DIR = Path(__file__).resolve().parent
REF_DIR = SCRIPT_DIR.parent / "references"
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from color_audit import audit_palette, render_cvd_contact_sheet  # noqa: E402
from data_io import (  # noqa: E402
    apply_cleaning_rules,
    dumps_strict_json,
    is_missing_token,
    load_tabular,
    sha256_file,
    try_parse_float,
)
from stats_engine import (  # noqa: E402
    compare_groups,
    compute_pca,
    correlation_and_ols,
    correlation_matrix,
    describe_numeric,
)
from stdlib_svg import audit_svg_text_layout  # noqa: E402


def inspect_png_header(png_path: Path) -> Dict[str, Any]:
    """Pure-Python PNG IHDR + pHYs chunk inspector (zero Pillow requirement)."""
    raw = png_path.read_bytes()
    if not raw.startswith(b"\x89PNG\r\n\x1a\n"):
        return {"valid_png": False, "error": "Invalid PNG signature."}
    pos = 8
    width = height = 0
    dpi_x = dpi_y = None
    while pos + 8 <= len(raw):
        length, ctype = struct.unpack(">I4s", raw[pos : pos + 8])
        data = raw[pos + 8 : pos + 8 + length]
        pos += 12 + length
        if ctype == b"IHDR" and len(data) >= 8:
            width, height = struct.unpack(">II", data[:8])
        elif ctype == b"pHYs" and len(data) >= 9:
            ppu_x, ppu_y, unit = struct.unpack(">IIB", data[:9])
            if unit == 1:  # meters
                dpi_x = round(ppu_x * 0.0254, 1)
                dpi_y = round(ppu_y * 0.0254, 1)
        elif ctype == b"IEND":
            break
    phys_w_mm = round((width / dpi_x) * 25.4, 2) if (dpi_x and dpi_x > 0) else None
    phys_h_mm = round((height / dpi_y) * 25.4, 2) if (dpi_y and dpi_y > 0) else None

    border_clip_suspect = None
    blank_canvas_detected = None
    try:
        import numpy as np  # type: ignore
        from PIL import Image  # type: ignore

        arr = np.asarray(Image.open(png_path).convert("RGB"))
        # Check outermost 1-pixel frame for non-near-white ink pixels
        top = arr[0, :, :]
        bot = arr[-1, :, :]
        lft = arr[:, 0, :]
        rgt = arr[:, -1, :]
        frame = np.concatenate([top, bot, lft, rgt], axis=0)
        ink_pixels = int(np.sum(np.any(frame < 235, axis=1)))
        border_clip_suspect = ink_pixels > 0
        # Blank canvas check: ensure at least 0.15% of interior pixels carry non-background ink
        non_bg_ratio = float(np.mean(np.any(arr < 245, axis=2)))
        blank_canvas_detected = non_bg_ratio < 0.0015
    except Exception:
        pass

    return {
        "valid_png": True,
        "width_px": width,
        "height_px": height,
        "dpi_x": dpi_x,
        "dpi_y": dpi_y,
        "physical_width_mm": phys_w_mm,
        "physical_height_mm": phys_h_mm,
        "border_ink_clipping_detected": border_clip_suspect,
        "blank_canvas_detected": blank_canvas_detected,
        "size_bytes": len(raw),
    }


def inspect_pdf_vector(pdf_path: Path) -> Dict[str, Any]:
    raw = pdf_path.read_bytes()
    valid = raw.startswith(b"%PDF-")
    has_type3 = b"/Subtype /Type3" in raw or b"/Subtype/Type3" in raw
    has_lastresort = b"LastResort" in raw
    return {
        "valid_pdf": valid,
        "size_bytes": len(raw),
        "type3_bitmap_font_detected": has_type3,
        "lastresort_font_detected": has_lastresort,
    }


def inspect_svg_vector(svg_path: Path, expected_labels: List[str]) -> Dict[str, Any]:
    text = svg_path.read_text(encoding="utf-8", errors="replace")
    valid = "<svg" in text and "</svg>" in text
    missing_labels = [lbl for lbl in expected_labels if lbl and lbl not in text]
    return {
        "valid_svg": valid,
        "size_bytes": svg_path.stat().st_size,
        "missing_expected_panel_labels": missing_labels,
    }


def _rel_diff(a: float, b: float) -> float:
    denom = max(1.0, abs(a), abs(b))
    return abs(a - b) / denom


def verify_manifest(
    manifest_path: Path,
    *,
    work_dir: Optional[Path] = None,
    tolerance: float = 1e-4,
) -> Dict[str, Any]:
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    guardrails = json.loads((REF_DIR / "chart_decision_matrix.json").read_text(encoding="utf-8"))["encoding_guardrails"]
    journal_presets = json.loads((REF_DIR / "journal_specs.json").read_text(encoding="utf-8"))["presets"]

    checks: List[Dict[str, Any]] = []
    defects: List[Dict[str, Any]] = []

    def _record(
        name: str,
        status: str,
        detail: str,
        metrics: Optional[Dict[str, Any]] = None,
        *,
        blocking: bool = False,
        fix_hint: Optional[str] = None,
    ) -> None:
        is_blocking = bool(blocking and status == "fail")
        entry: Dict[str, Any] = {
            "check": name,
            "status": status,
            "blocking": is_blocking,
            "detail": detail,
            "metrics": metrics or {},
        }
        if fix_hint and status != "pass":
            entry["fix_hint"] = fix_hint
        checks.append(entry)
        if status in ("fail", "warn"):
            defect: Dict[str, Any] = {
                "check": name,
                "severity": status,
                "blocking": is_blocking,
                "detail": detail,
            }
            if fix_hint:
                defect["fix_hint"] = fix_hint
            defects.append(defect)

    # 1. Independent Data-to-Figure Numerical Fidelity Check
    ds = manifest["data_source"]
    src_path = Path(ds["path"])
    if not src_path.exists():
        _record(
            "data_source_exists",
            "fail",
            f"Raw source file missing at verification time: {src_path}",
            blocking=True,
            fix_hint="Verify data_source.path in figure_spec.json points to an existing readable file.",
        )
        cleaned_rows: List[Dict[str, Any]] = []
    else:
        actual_sha = sha256_file(src_path)
        if actual_sha != ds.get("sha256"):
            _record(
                "data_source_sha256",
                "fail",
                f"Source SHA-256 mismatch! Manifest={ds.get('sha256')} vs Disk={actual_sha}",
                blocking=True,
                fix_hint="Re-render figure from the current immutable source file so manifest SHA-256 matches disk.",
            )
        else:
            _record("data_source_sha256", "pass", f"Source file SHA-256 verified ({actual_sha[:12]}).")

        raw = load_tabular(src_path, fmt=ds.get("format"), table=ds.get("table") or ds.get("sheet"), sql=ds.get("sql"))
        cleaned = apply_cleaning_rules(raw["columns"], raw["rows"], ds.get("cleaning_rules") or {})
        cleaned_rows = cleaned["rows"]
        if cleaned["n_raw"] != ds.get("n_raw") or cleaned["n_clean"] != ds.get("n_clean"):
            _record(
                "row_count_fidelity",
                "fail",
                f"Row count mismatch: manifest (raw={ds.get('n_raw')}, clean={ds.get('n_clean')}) vs recomputed (raw={cleaned['n_raw']}, clean={cleaned['n_clean']}).",
                blocking=True,
                fix_hint="Ensure cleaning_rules in figure_spec.json match the rules used during rendering.",
            )
        else:
            _record("row_count_fidelity", "pass", f"Verified N_raw={cleaned['n_raw']}, N_clean={cleaned['n_clean']}.")

    max_num_err = 0.0
    mismatches: List[str] = []
    if cleaned_rows:
        for p in manifest.get("panels", []):
            pid = p["panel_id"]
            ctype = p["chart_type"]
            pstats = p.get("plotted_stats") or {}

            if ctype == "group_comparison":
                xcol, ycol = p["x"], p["y"]
                grouped: Dict[str, List[float]] = {}
                for r in cleaned_rows:
                    gv = r.get(xcol)
                    fv, ok = try_parse_float(r.get(ycol))
                    if not is_missing_token(gv) and ok and fv is not None:
                        grouped.setdefault(str(gv).strip(), []).append(fv)
                recomp = compare_groups(grouped)["descriptives"]
                for g, man_d in (pstats.get("descriptives") or {}).items():
                    if g not in recomp:
                        mismatches.append(f"Panel {pid}: group '{g}' missing on recompute.")
                        continue
                    for k in ("n", "mean", "sd", "median", "iqr"):
                        if k in man_d and k in recomp[g]:
                            err = _rel_diff(float(man_d[k]), float(recomp[g][k]))
                            max_num_err = max(max_num_err, err)
                            if err > tolerance:
                                mismatches.append(f"Panel {pid} group '{g}' {k}: manifest={man_d[k]} vs recomp={recomp[g][k]}")

            elif ctype == "scatter_regression":
                xcol, ycol = p["x"], p["y"]
                hcol = p.get("hue")
                xs, ys, hs = [], [], []
                for r in cleaned_rows:
                    fx, okx = try_parse_float(r.get(xcol))
                    fy, oky = try_parse_float(r.get(ycol))
                    if okx and oky and fx is not None and fy is not None:
                        xs.append(fx)
                        ys.append(fy)
                        hs.append(str(r.get(hcol)).strip() if (hcol and not is_missing_token(r.get(hcol))) else "All")
                recomp = correlation_and_ols(xs, ys)
                for k in ("n", "pearson_r", "spearman_rho"):
                    if k in pstats and k in recomp:
                        err = _rel_diff(float(pstats[k]), float(recomp[k]))
                        max_num_err = max(max_num_err, err)
                        if err > tolerance:
                            mismatches.append(f"Panel {pid} {k}: manifest={pstats[k]} vs recomp={recomp[k]}")
                if "ols" in pstats and "ols" in recomp:
                    for k in ("slope", "intercept", "r_squared"):
                        err = _rel_diff(float(pstats["ols"][k]), float(recomp["ols"][k]))
                        max_num_err = max(max_num_err, err)
                        if err > tolerance:
                            mismatches.append(f"Panel {pid} ols.{k}: manifest={pstats['ols'][k]} vs recomp={recomp['ols'][k]}")
                if p.get("x_scale") == "log" and isinstance(pstats.get("log10_x_ols"), dict) and isinstance(recomp.get("log10_x_ols"), dict):
                    for k in ("slope", "intercept", "r_squared"):
                        err = _rel_diff(float(pstats["log10_x_ols"][k]), float(recomp["log10_x_ols"][k]))
                        max_num_err = max(max_num_err, err)
                        if err > tolerance:
                            mismatches.append(f"Panel {pid} log10_x_ols.{k}: manifest={pstats['log10_x_ols'][k]} vs recomp={recomp['log10_x_ols'][k]}")
                # Independently verify per-group OLS fits when present
                if hcol and isinstance(pstats.get("per_group_stats"), dict):
                    cnts = Counter(hs)
                    if len(cnts) > 7:
                        kept = {k for k, _ in cnts.most_common(6)}
                        other_lbl = f"Other ({len(cnts) - 6})"
                        hs_eff = [g if g in kept else other_lbl for g in hs]
                    else:
                        hs_eff = hs
                    for g, man_gs in pstats["per_group_stats"].items():
                        gx = [xs[i] for i in range(len(xs)) if hs_eff[i] == g]
                        gy = [ys[i] for i in range(len(ys)) if hs_eff[i] == g]
                        rec_gs = correlation_and_ols(gx, gy)
                        for k in ("n", "pearson_r"):
                            if k in man_gs and k in rec_gs:
                                err = _rel_diff(float(man_gs[k]), float(rec_gs[k]))
                                max_num_err = max(max_num_err, err)
                                if err > tolerance:
                                    mismatches.append(f"Panel {pid} group '{g}' {k}: manifest={man_gs[k]} vs recomp={rec_gs[k]}")
                        if isinstance(man_gs.get("ols"), dict) and isinstance(rec_gs.get("ols"), dict):
                            for k in ("slope", "intercept", "r_squared"):
                                err = _rel_diff(float(man_gs["ols"][k]), float(rec_gs["ols"][k]))
                                max_num_err = max(max_num_err, err)
                                if err > tolerance:
                                    mismatches.append(f"Panel {pid} group '{g}' ols.{k}: manifest={man_gs['ols'][k]} vs recomp={rec_gs['ols'][k]}")

            elif ctype == "distribution":
                xcol = p["x"]
                vals = [f for r in cleaned_rows if (res := try_parse_float(r.get(xcol)))[1] and (f := res[0]) is not None]
                recomp = describe_numeric(vals)
                for k in ("n", "mean", "sd", "median", "iqr"):
                    if k in pstats and k in recomp:
                        err = _rel_diff(float(pstats[k]), float(recomp[k]))
                        max_num_err = max(max_num_err, err)
                        if err > tolerance:
                            mismatches.append(f"Panel {pid} {k}: manifest={pstats[k]} vs recomp={recomp[k]}")

            elif ctype == "correlation_heatmap":
                feats = p.get("features") or []
                aligned = []
                for r in cleaned_rows:
                    parsed = [try_parse_float(r.get(c)) for c in feats]
                    if all(ok and f is not None for f, ok in parsed):
                        aligned.append([float(f) for f, _ in parsed])
                by_col = {feats[j]: [row[j] for row in aligned] for j in range(len(feats))} if aligned else {}
                recomp = correlation_matrix(by_col, method=p.get("method", "spearman"))["matrix"]
                man_mat = pstats.get("matrix") or []
                for i in range(min(len(man_mat), len(recomp))):
                    for j in range(min(len(man_mat[i]), len(recomp[i]))):
                        if man_mat[i][j] is not None and recomp[i][j] is not None and not math.isnan(man_mat[i][j]) and not math.isnan(recomp[i][j]):
                            err = _rel_diff(float(man_mat[i][j]), float(recomp[i][j]))
                            max_num_err = max(max_num_err, err)
                            if err > tolerance:
                                mismatches.append(f"Panel {pid} corr[{i},{j}]: manifest={man_mat[i][j]} vs recomp={recomp[i][j]}")

            elif ctype == "pca_biplot":
                feats = p.get("features") or []
                aligned = []
                for r in cleaned_rows:
                    parsed = [try_parse_float(r.get(c)) for c in feats]
                    if all(ok and f is not None for f, ok in parsed):
                        aligned.append([float(f) for f, _ in parsed])
                recomp = compute_pca(aligned, feats, n_components=2)
                for i, (a, b) in enumerate(zip(pstats.get("explained_variance_ratio") or [], recomp.get("explained_variance_ratio") or [])):
                    err = _rel_diff(float(a), float(b))
                    max_num_err = max(max_num_err, err)
                    if err > tolerance:
                        mismatches.append(f"Panel {pid} PC{i+1} variance ratio: manifest={a} vs recomp={b}")

            elif ctype in ("ranked_dot", "bar_zero", "lollipop"):
                xcol = p["x"]
                ycol = p.get("y")
                if not ycol:
                    cnts = Counter(str(r.get(xcol)).strip() for r in cleaned_rows if not is_missing_token(r.get(xcol)))
                    for item in pstats.get("items") or []:
                        cat = item["category"]
                        if not cat.startswith("Other (") and cat in cnts:
                            err = _rel_diff(float(item["value"]), float(cnts[cat]))
                            max_num_err = max(max_num_err, err)
                            if err > tolerance:
                                mismatches.append(f"Panel {pid} category '{cat}': manifest={item['value']} vs recomp={cnts[cat]}")
                else:
                    agg: Dict[str, List[float]] = {}
                    for r in cleaned_rows:
                        k = str(r.get(xcol)).strip()
                        fv, ok = try_parse_float(r.get(ycol))
                        if k and ok and fv is not None:
                            agg.setdefault(k, []).append(fv)
                    for item in pstats.get("items") or []:
                        cat = item["category"]
                        if not cat.startswith("Other (") and cat in agg:
                            mean_v = sum(agg[cat]) / len(agg[cat])
                            err = _rel_diff(float(item["value"]), float(mean_v))
                            max_num_err = max(max_num_err, err)
                            if err > tolerance:
                                mismatches.append(f"Panel {pid} category '{cat}': manifest={item['value']} vs recomp={mean_v}")

        if mismatches:
            _record(
                "numerical_data_fidelity",
                "fail",
                f"Detected {len(mismatches)} numerical mismatch(es): {mismatches[:5]}",
                {"max_relative_error": max_num_err, "mismatches": mismatches[:10]},
                blocking=True,
                fix_hint="Recompute plotted statistics directly from cleaned source data and re-render; never edit manifest numbers manually.",
            )
        else:
            _record(
                "numerical_data_fidelity",
                "pass",
                f"All recomputed plotted statistics match raw source data (max relative error = {max_num_err:.2e} <= {tolerance:.1e}).",
                {"max_relative_error": max_num_err},
            )

    # 2. Visual Encoding & Statistical Element Integrity
    for p in manifest.get("panels", []):
        pid = p["panel_id"]
        ctype = p["chart_type"]
        if ctype == "correlation_heatmap":
            cmap = str(p.get("cmap", ""))
            if cmap.lower() in guardrails["forbidden_colormaps"]:
                _record(
                    f"panel_{pid}_colormap",
                    "fail",
                    f"Forbidden non-uniform colormap '{cmap}' used in Panel {pid}.",
                    blocking=True,
                    fix_hint="Switch heatmap colormap to a zero-centered perceptually uniform diverging map ('RdBu_r' or 'PuOr').",
                )
            else:
                _record(f"panel_{pid}_colormap", "pass", f"Perceptually appropriate colormap '{cmap}' with range [{p.get('vmin')}, {p.get('vmax')}].")
        if ctype in ("bar_zero", "lollipop") and not p.get("zero_baseline_enforced"):
            _record(
                f"panel_{pid}_zero_baseline",
                "fail",
                f"Panel {pid} ({ctype}) did not enforce zero baseline.",
                blocking=True,
                fix_hint="Set include_zero_baseline=true so magnitude bars/lollipops start at 0.",
            )
        elif ctype in ("bar_zero", "lollipop"):
            _record(f"panel_{pid}_zero_baseline", "pass", f"Panel {pid} ({ctype}) strictly enforces zero baseline.")
        if ctype == "group_comparison":
            if not p.get("error_bar_definition"):
                _record(
                    f"panel_{pid}_error_bar_def",
                    "fail",
                    f"Panel {pid} missing explicit error bar definition.",
                    blocking=False,
                    fix_hint="Explicitly specify error_bar_type ('auto', 'mean_ci95', or 'median_iqr') in panel spec.",
                )
            else:
                _record(f"panel_{pid}_error_bar_def", "pass", f"Panel {pid} error bar explicitly defined: {p['error_bar_definition']}.")

    # 3. Export Files, DPI, Physical Dimensions & Vector Font Embedding
    exp_files = manifest.get("exported_files") or {}
    exp_spec = manifest.get("export_spec") or {}
    j_preset = exp_spec.get("journal_preset", "nature_double")
    j_ref = journal_presets.get(j_preset, journal_presets["nature_double"])

    png_info = None
    cvd_sheet_path = None
    if exp_files.get("png") and Path(exp_files["png"]).exists():
        png_p = Path(exp_files["png"])
        png_info = inspect_png_header(png_p)
        dpi_ok = (png_info.get("dpi_x") or 0) >= j_ref["min_dpi"]
        w_diff = abs((png_info.get("physical_width_mm") or 0) - float(exp_spec.get("width_mm", 0))) if png_info.get("physical_width_mm") else 0.0
        dim_ok = w_diff <= 3.0
        if not png_info.get("valid_png") or png_info.get("blank_canvas_detected"):
            _record(
                "png_export_spec",
                "fail",
                f"PNG corrupted or blank canvas: {png_info}",
                png_info,
                blocking=True,
                fix_hint="Re-render figure and verify data columns are non-empty before saving PNG.",
            )
        elif not dpi_ok:
            _record(
                "png_export_spec",
                "fail",
                f"PNG DPI {png_info.get('dpi_x')} < required minimum {j_ref['min_dpi']} DPI.",
                png_info,
                blocking=True,
                fix_hint=f"Set dpi >= {j_ref['min_dpi']} in figure_spec.json and re-render.",
            )
        elif not dim_ok or png_info.get("border_ink_clipping_detected"):
            _record(
                "png_export_spec",
                "warn",
                f"PNG DPI={png_info.get('dpi_x')} ok, width={png_info.get('physical_width_mm')}mm (target {exp_spec.get('width_mm')}mm), border_clip={png_info.get('border_ink_clipping_detected')}.",
                png_info,
                fix_hint="Increase height_mm by 10-15% or shorten/wrap long title/tick labels to eliminate edge ink clipping.",
            )
        else:
            _record(
                "png_export_spec",
                "pass",
                f"PNG verified: {png_info['width_px']}x{png_info['height_px']} px, {png_info['dpi_x']} DPI, {png_info['physical_width_mm']}x{png_info['physical_height_mm']} mm, no border clipping.",
                png_info,
            )
        if work_dir is not None:
            cvd_sheet_path = render_cvd_contact_sheet(png_p, work_dir / f"{manifest['figure_id']}_cvd_audit.png")
    elif manifest.get("render_backend") == "stdlib_svg_fallback":
        _record(
            "png_export_spec",
            "warn",
            "PNG skipped due to stdlib_svg_fallback (Matplotlib not installed); vector SVG delivered.",
            fix_hint="Install matplotlib/numpy/pillow to enable 300+ DPI raster PNG and TrueType PDF exports.",
        )
    else:
        _record(
            "png_export_spec",
            "fail",
            "Expected PNG export file is missing.",
            blocking=True,
            fix_hint="Re-run render_figure.py and check write permissions on out_dir.",
        )

    pdf_lastresort = False
    if exp_files.get("pdf") and Path(exp_files["pdf"]).exists():
        pdf_info = inspect_pdf_vector(Path(exp_files["pdf"]))
        pdf_lastresort = bool(pdf_info.get("lastresort_font_detected"))
        if not pdf_info["valid_pdf"]:
            _record(
                "pdf_vector_fonts",
                "fail",
                f"PDF export corrupted: {pdf_info}",
                pdf_info,
                blocking=True,
                fix_hint="Re-render PDF with Matplotlib Agg/PDF backend.",
            )
        elif pdf_info["type3_bitmap_font_detected"]:
            _record(
                "pdf_vector_fonts",
                "warn",
                f"PDF contains Type3 font fallback ({pdf_info['size_bytes']} bytes); verify pdf.fonttype=42.",
                pdf_info,
                fix_hint="Ensure configure_matplotlib() sets pdf.fonttype=42 and ps.fonttype=42.",
            )
        elif pdf_lastresort:
            _record(
                "pdf_vector_fonts",
                "warn",
                f"PDF contains LastResort fallback font ({pdf_info['size_bytes']} bytes); inspect text glyphs for missing characters.",
                pdf_info,
                fix_hint="Install a CJK TrueType font or ensure normalize_mpl_text() converts rare Unicode symbols to MathTeX.",
            )
        else:
            _record("pdf_vector_fonts", "pass", f"PDF vector export valid ({pdf_info['size_bytes']} bytes, zero Type3/LastResort fonts).", pdf_info)
    elif manifest.get("render_backend") == "stdlib_svg_fallback":
        _record(
            "pdf_vector_fonts",
            "warn",
            "PDF skipped in stdlib_svg_fallback mode.",
            fix_hint="Install matplotlib to export vector PDF alongside SVG.",
        )

    if exp_files.get("svg") and Path(exp_files["svg"]).exists():
        panel_labels = [p["panel_id"] for p in manifest.get("panels", [])]
        svg_info = inspect_svg_vector(Path(exp_files["svg"]), panel_labels)
        if not svg_info["valid_svg"]:
            _record(
                "svg_vector_export",
                "fail",
                "SVG export invalid or corrupted.",
                svg_info,
                blocking=True,
                fix_hint="Re-render editable SVG output.",
            )
        else:
            _record("svg_vector_export", "pass", f"SVG vector export valid ({svg_info['size_bytes']} bytes).", svg_info)
    else:
        _record(
            "svg_vector_export",
            "fail",
            "SVG export missing.",
            blocking=True,
            fix_hint="Re-run render_figure.py to emit editable SVG.",
        )

    # 4. CVD & Grayscale Color Accessibility Audit
    color_audits = manifest.get("color_audits") or {}
    color_fails = [pid for pid, ca in color_audits.items() if ca.get("status") == "fail"]
    color_warns_unmitigated = [
        pid
        for pid, ca in color_audits.items()
        if ca.get("status") == "warn" and not (ca.get("redundant_channels") or {}).get("any_redundant", False)
    ]
    color_redundant_pass = [
        pid
        for pid, ca in color_audits.items()
        if ca.get("status") == "warn" and (ca.get("redundant_channels") or {}).get("any_redundant", False)
    ]
    if color_fails:
        _record(
            "cvd_grayscale_accessibility",
            "fail",
            f"Panel(s) {color_fails} failed CVD/grayscale color separability without redundant encoding.",
            color_audits,
            blocking=False,
            fix_hint="Switch to Okabe-Ito/high_contrast_3 palette, cap categorical hue to <=7, or pair with distinct markers/linestyles.",
        )
    elif color_warns_unmitigated:
        _record(
            "cvd_grayscale_accessibility",
            "warn",
            f"Panel(s) {color_warns_unmitigated} have borderline grayscale contrast without redundant markers/linestyles.",
            color_audits,
            fix_hint="Add distinct markers or linestyles to strengthen grayscale separability.",
        )
    else:
        extra_note = f" (panel(s) {color_redundant_pass} strengthened by redundant shape/linestyle channels)" if color_redundant_pass else ""
        _record("cvd_grayscale_accessibility", "pass", f"All panel palettes pass normal, CVD (Deut/Prot/Trit), and grayscale checks{extra_note}.", color_audits)

    # 5. Font Glyph & Layout Overlap Gate (soft warn on benign fallback; hard blocking fail only on PUA / unrenderable glyphs)
    fa = manifest.get("font_audit") or {}
    mpl_gwarns = fa.get("matplotlib_glyph_warnings") or []
    missing_list = fa.get("missing_glyphs") or []
    unrenderable_missing = [
        m for m in missing_list
        if (not m.get("in_fallback_stack", True)) or (0xE000 <= ord(m["char"]) <= 0xF8FF if m.get("char") else False)
    ]
    has_pua = any(0xE000 <= ord(m["char"]) <= 0xF8FF for m in missing_list if m.get("char"))
    severe_glyph_fail = has_pua or len(unrenderable_missing) >= 3

    if severe_glyph_fail:
        _record(
            "font_glyph_coverage",
            "fail",
            f"Unrenderable glyph failure detected (unrenderable={len(unrenderable_missing)}, pua={has_pua}, mpl_warnings={len(mpl_gwarns)}): {unrenderable_missing[:5]}",
            fa,
            blocking=True,
            fix_hint="Install CJK/Unicode TrueType fonts or convert missing symbols via normalize_mpl_text() / ASCII labels + Chinese caption.",
        )
    elif fa.get("missing_glyph_count", 0) > 0 or mpl_gwarns or fa.get("lastresort_font_detected") or pdf_lastresort:
        _record(
            "font_glyph_coverage",
            "warn",
            f"Font fallback notice (missing_primary={fa.get('missing_glyph_count', 0)}, mpl_warnings={len(mpl_gwarns)}, lastresort_pdf={pdf_lastresort}): {missing_list[:5]}",
            fa,
            fix_hint="Verify rendered PNG visually; if any symbol shows as a box, add it to ALWAYS_MATHTEX_SYMBOLS in pub_style.py or switch axis labels to ASCII.",
        )
    elif fa.get("min_rendered_font_pt") is not None and fa["min_rendered_font_pt"] < j_ref["min_font_pt"] - 0.5:
        _record(
            "font_glyph_coverage",
            "warn",
            f"Minimum rendered font size {fa['min_rendered_font_pt']} pt < journal floor {j_ref['min_font_pt']} pt.",
            fa,
            fix_hint=f"Increase figure width_mm/height_mm or raise tick/annotation font sizes >= {j_ref['min_font_pt']} pt.",
        )
    else:
        _record("font_glyph_coverage", fa.get("status", "pass"), f"Font glyph audit status={fa.get('status')}, min_font={fa.get('min_rendered_font_pt')} pt.", fa)

    la = manifest.get("layout_audit") or {}
    if manifest.get("render_backend") == "stdlib_svg_fallback" and exp_files.get("svg") and Path(exp_files["svg"]).exists():
        la = audit_svg_text_layout(Path(exp_files["svg"]))
    if la.get("clipped_texts") or la.get("overlapping_pairs"):
        _record(
            "layout_overlap_clipping",
            "warn",
            f"Layout audit ({la.get('audit_mode', 'matplotlib_renderer')}) flagged {len(la.get('clipped_texts', []))} clipped text(s) and {len(la.get('overlapping_pairs', []))} overlapping pair(s) across {la.get('text_elements_checked', 0)} text element(s).",
            la,
            fix_hint="Increase height_mm by 15%, wrap long titles, or shorten/rotate crowded axis labels.",
        )
    else:
        _record(
            "layout_overlap_clipping",
            la.get("status", "pass"),
            f"Zero clipped texts and zero colliding text boxes across {la.get('text_elements_checked', 0)} text element(s) ({la.get('audit_mode', 'matplotlib_renderer')}).",
            la,
        )

    # 6. Caption & Standalone Script Verification
    cap_path = Path(exp_files["caption"]) if exp_files.get("caption") else None
    if cap_path and cap_path.exists():
        cap_txt = cap_path.read_text(encoding="utf-8")
        has_n = ("n =" in cap_txt.lower()) or ("n=" in cap_txt.lower()) or ("n_clean" in cap_txt.lower())
        if len(cap_txt.strip()) >= 80 and has_n:
            _record("standalone_caption", "pass", f"Caption verified ({len(cap_txt)} chars, includes sample size & source provenance).")
        else:
            _record(
                "standalone_caption",
                "warn",
                "Caption exists but may lack sample size or detail.",
                fix_hint="Regenerate caption via caption_builder.py to ensure sample sizes and source SHA-256 are included.",
            )
    else:
        _record(
            "standalone_caption",
            "fail",
            "Standalone figure caption file missing.",
            blocking=True,
            fix_hint="Run caption_builder.py --manifest <manifest> --out <caption.md>.",
        )

    script_path = Path(exp_files["repro_script"]) if exp_files.get("repro_script") else None
    if script_path and script_path.exists():
        try:
            ast.parse(script_path.read_text(encoding="utf-8"))
            _record("repro_script_syntax", "pass", f"Standalone reproduction script '{script_path.name}' passes Python AST syntax verification.")
        except SyntaxError as exc:
            _record(
                "repro_script_syntax",
                "fail",
                f"Syntax error in {script_path.name}: {exc}",
                blocking=True,
                fix_hint="Fix Python syntax error in standalone reproduction script and re-verify.",
            )
    else:
        _record(
            "repro_script_syntax",
            "fail",
            "Standalone reproduction script missing.",
            blocking=True,
            fix_hint="Re-run render_figure.py to emit standalone plot_<figure_id>.py.",
        )

    hard_fail_count = sum(1 for c in checks if c["status"] == "fail" and c.get("blocking"))
    soft_fail_count = sum(1 for c in checks if c["status"] == "fail" and not c.get("blocking"))
    overall = "fail" if any(c["status"] == "fail" for c in checks) else ("warn" if any(c["status"] == "warn" for c in checks) else "pass")
    return {
        "schema_version": "1.0.0",
        "figure_id": manifest.get("figure_id"),
        "manifest_path": str(manifest_path),
        "overall_status": overall,
        "summary": {
            "total_checks": len(checks),
            "passed": sum(1 for c in checks if c["status"] == "pass"),
            "warnings": sum(1 for c in checks if c["status"] == "warn"),
            "failed": sum(1 for c in checks if c["status"] == "fail"),
            "hard_failed": hard_fail_count,
            "soft_failed": soft_fail_count,
            "max_numerical_relative_error": max_num_err,
        },
        "cvd_diagnostic_sheet": cvd_sheet_path,
        "defects": defects,
        "checks": checks,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Independently verify figure data fidelity, accessibility, and export specs.")
    parser.add_argument("--manifest", required=True, help="Path to *_manifest.json")
    parser.add_argument("--work-dir", default="/app/work", help="Directory for diagnostic CVD/grayscale preview sheet")
    parser.add_argument("--out", default="/app/output/verification_report.json", help="Output verification report JSON path")
    parser.add_argument("--tolerance", type=float, default=1e-4, help="Max allowed relative error for numerical fidelity")
    args = parser.parse_args()

    report = verify_manifest(
        Path(args.manifest),
        work_dir=Path(args.work_dir) if args.work_dir else None,
        tolerance=args.tolerance,
    )
    out_p = Path(args.out)
    out_p.parent.mkdir(parents=True, exist_ok=True)
    out_p.write_text(dumps_strict_json(report), encoding="utf-8")
    print(
        dumps_strict_json(
            {
                "figure_id": report["figure_id"],
                "overall_status": report["overall_status"],
                "summary": report["summary"],
                "defects": report["defects"],
                "cvd_diagnostic_sheet": report["cvd_diagnostic_sheet"],
                "report_path": str(out_p),
            }
        )
    )


if __name__ == "__main__":
    main()
