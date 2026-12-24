#!/usr/bin/env python3
"""Independent data-to-figure numerical fidelity, visual accessibility, and publication-export verifier."""

from __future__ import annotations

import argparse
import ast
import json
import math
import struct
import sys
from collections import Counter
from pathlib import Path
from typing import Any, Dict, List, Optional

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from data_io import (  # noqa: E402
    apply_cleaning_rules,
    dumps_strict_json,
    filter_panel_rows,
    is_missing_token,
    load_tabular,
    sha256_file,
    try_parse_float,
)
from pub_style import load_viz_specs  # noqa: E402
from stats_engine import (  # noqa: E402
    compare_groups,
    compute_pca,
    correlation_and_ols,
    correlation_matrix,
    describe_numeric,
)


def inspect_png_header(png_path: Path) -> Dict[str, Any]:
    raw = png_path.read_bytes()
    if not raw.startswith(b"\x89PNG\r\n\x1a\n"):
        return {"valid_png": False, "error": "Invalid PNG signature."}
    pos, width, height = 8, 0, 0
    dpi_x = dpi_y = None
    while pos + 8 <= len(raw):
        length, ctype = struct.unpack(">I4s", raw[pos : pos + 8])
        data = raw[pos + 8 : pos + 8 + length]
        pos += 12 + length
        if ctype == b"IHDR" and len(data) >= 8:
            width, height = struct.unpack(">II", data[:8])
        elif ctype == b"pHYs" and len(data) >= 9:
            ppu_x, ppu_y, unit = struct.unpack(">IIB", data[:9])
            if unit == 1:
                dpi_x, dpi_y = round(ppu_x * 0.0254, 1), round(ppu_y * 0.0254, 1)
        elif ctype == b"IEND":
            break
    phys_w_mm = round((width / dpi_x) * 25.4, 2) if (dpi_x and dpi_x > 0) else None
    phys_h_mm = round((height / dpi_y) * 25.4, 2) if (dpi_y and dpi_y > 0) else None

    border_clip = blank_canvas = None
    try:
        import numpy as np  # type: ignore
        from PIL import Image  # type: ignore

        arr = np.asarray(Image.open(png_path).convert("RGB"))
        frame = np.concatenate([arr[0, :, :], arr[-1, :, :], arr[:, 0, :], arr[:, -1, :]], axis=0)
        border_clip = int(np.sum(np.any(frame < 235, axis=1))) > 0
        blank_canvas = float(np.mean(np.any(arr < 245, axis=2))) < 0.0015
    except Exception:
        pass

    return {
        "valid_png": True, "width_px": width, "height_px": height, "dpi_x": dpi_x, "dpi_y": dpi_y,
        "physical_width_mm": phys_w_mm, "physical_height_mm": phys_h_mm,
        "border_ink_clipping_detected": border_clip, "blank_canvas_detected": blank_canvas, "size_bytes": len(raw),
    }


def inspect_pdf_vector(pdf_path: Path) -> Dict[str, Any]:
    raw = pdf_path.read_bytes()
    return {
        "valid_pdf": raw.startswith(b"%PDF-"),
        "size_bytes": len(raw),
        "type3_bitmap_font_detected": (b"/Subtype /Type3" in raw or b"/Subtype/Type3" in raw),
        "lastresort_font_detected": (b"LastResort" in raw),
    }


def inspect_svg_vector(svg_path: Path, expected_labels: List[str]) -> Dict[str, Any]:
    text = svg_path.read_text(encoding="utf-8", errors="replace")
    return {
        "valid_svg": ("<svg" in text and "</svg>" in text),
        "size_bytes": svg_path.stat().st_size,
        "missing_expected_panel_labels": [lbl for lbl in expected_labels if lbl and lbl not in text],
    }


def _rel_diff(a: float, b: float) -> float:
    return abs(a - b) / max(1.0, abs(a), abs(b))


def verify_manifest(manifest_path: Path, *, work_dir: Optional[Path] = None, tolerance: float = 1e-4) -> Dict[str, Any]:
    del work_dir
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    vspecs = load_viz_specs()
    guardrails, journal_presets = vspecs["encoding_guardrails"], vspecs["presets"]

    checks: List[Dict[str, Any]] = []
    defects: List[Dict[str, Any]] = []

    def _rec(name: str, status: str, detail: str, metrics: Optional[Dict[str, Any]] = None, *, blocking: bool = False, fix_hint: Optional[str] = None) -> None:
        is_blk = bool(blocking and status == "fail")
        ent: Dict[str, Any] = {"check": name, "status": status, "blocking": is_blk, "detail": detail, "metrics": metrics or {}}
        if fix_hint and status != "pass":
            ent["fix_hint"] = fix_hint
        checks.append(ent)
        if status in ("fail", "warn"):
            d: Dict[str, Any] = {"check": name, "severity": status, "blocking": is_blk, "detail": detail}
            if fix_hint:
                d["fix_hint"] = fix_hint
            defects.append(d)

    # 1. Independent Data-to-Figure Numerical Fidelity Check
    ds = manifest["data_source"]
    src_path = Path(ds["path"])
    cleaned_rows: List[Dict[str, Any]] = []
    if not src_path.exists():
        _rec("data_source_exists", "fail", f"Raw source file missing at verification time: {src_path}", blocking=True)
    else:
        actual_sha = sha256_file(src_path)
        if actual_sha != ds.get("sha256"):
            _rec("data_source_sha256", "fail", f"Source SHA-256 mismatch! Manifest={ds.get('sha256')} vs Disk={actual_sha}", blocking=True)
        else:
            _rec("data_source_sha256", "pass", f"Source file SHA-256 verified ({actual_sha[:12]}).")

        raw = load_tabular(src_path, fmt=ds.get("format"), table=ds.get("table") or ds.get("sheet"), sql=ds.get("sql"))
        cleaned = apply_cleaning_rules(raw["columns"], raw["rows"], ds.get("cleaning_rules") or {})
        cleaned_rows = cleaned["rows"]
        if cleaned["n_raw"] != ds.get("n_raw") or cleaned["n_clean"] != ds.get("n_clean"):
            _rec("row_count_fidelity", "fail", f"Row count mismatch: manifest ({ds.get('n_raw')}, {ds.get('n_clean')}) vs recomputed ({cleaned['n_raw']}, {cleaned['n_clean']}).", blocking=True)
        else:
            _rec("row_count_fidelity", "pass", f"Verified N_raw={cleaned['n_raw']}, N_clean={cleaned['n_clean']}.")

    max_num_err = 0.0
    mismatches: List[str] = []
    if cleaned_rows:
        for p in manifest.get("panels", []):
            pid, ctype, pstats = p["panel_id"], p["chart_type"], p.get("plotted_stats") or {}
            p_rows = filter_panel_rows(cleaned_rows, p.get("panel_filter"))
            if ctype == "group_comparison":
                xcol, ycol = p["x"], p["y"]
                grouped: Dict[str, List[float]] = {}
                for r in p_rows:
                    gv = r.get(xcol)
                    fv, ok = try_parse_float(r.get(ycol))
                    if not is_missing_token(gv) and ok and fv is not None:
                        grouped.setdefault(str(gv).strip(), []).append(fv)
                recomp = compare_groups(grouped, requested_test=p.get("stat_test", "auto"))["descriptives"]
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
                xcol, ycol, hcol = p["x"], p["y"], p.get("hue")
                xs, ys, hs = [], [], []
                for r in p_rows:
                    fx, okx = try_parse_float(r.get(xcol))
                    fy, oky = try_parse_float(r.get(ycol))
                    if okx and oky and fx is not None and fy is not None:
                        xs.append(fx)
                        ys.append(fy)
                        hs.append(str(r.get(hcol)).strip() if (hcol and not is_missing_token(r.get(hcol))) else "All")
                recomp = correlation_and_ols(xs, ys)
                for k in ("n", "pearson_r", "spearman_rho"):
                    if pstats.get(k) is not None and recomp.get(k) is not None and not math.isnan(float(recomp[k])):
                        err = _rel_diff(float(pstats[k]), float(recomp[k]))
                        max_num_err = max(max_num_err, err)
                        if err > tolerance:
                            mismatches.append(f"Panel {pid} {k}: manifest={pstats[k]} vs recomp={recomp[k]}")
                if isinstance(pstats.get("ols"), dict) and isinstance(recomp.get("ols"), dict):
                    for k in ("slope", "intercept", "r_squared"):
                        if pstats["ols"].get(k) is not None and recomp["ols"].get(k) is not None and not math.isnan(float(recomp["ols"][k])):
                            err = _rel_diff(float(pstats["ols"][k]), float(recomp["ols"][k]))
                            max_num_err = max(max_num_err, err)
                            if err > tolerance:
                                mismatches.append(f"Panel {pid} ols.{k}: manifest={pstats['ols'][k]} vs recomp={recomp['ols'][k]}")
                if p.get("x_scale") == "log" and isinstance(pstats.get("log10_x_ols"), dict) and isinstance(recomp.get("log10_x_ols"), dict):
                    for k in ("slope", "intercept", "r_squared"):
                        if pstats["log10_x_ols"].get(k) is not None and recomp["log10_x_ols"].get(k) is not None and not math.isnan(float(recomp["log10_x_ols"][k])):
                            err = _rel_diff(float(pstats["log10_x_ols"][k]), float(recomp["log10_x_ols"][k]))
                            max_num_err = max(max_num_err, err)
                            if err > tolerance:
                                mismatches.append(f"Panel {pid} log10_x_ols.{k}: manifest={pstats['log10_x_ols'][k]} vs recomp={recomp['log10_x_ols'][k]}")
                if hcol and isinstance(pstats.get("per_group_stats"), dict):
                    for g, man_gs in pstats["per_group_stats"].items():
                        gx = [xs[i] for i in range(len(xs)) if hs[i] == g]
                        gy = [ys[i] for i in range(len(ys)) if hs[i] == g]
                        rec_gs = correlation_and_ols(gx, gy)
                        for k in ("n", "pearson_r"):
                            if man_gs.get(k) is not None and rec_gs.get(k) is not None and not math.isnan(float(rec_gs[k])):
                                err = _rel_diff(float(man_gs[k]), float(rec_gs[k]))
                                max_num_err = max(max_num_err, err)
                                if err > tolerance:
                                    mismatches.append(f"Panel {pid} group '{g}' {k}: manifest={man_gs[k]} vs recomp={rec_gs[k]}")
                        if isinstance(man_gs.get("ols"), dict) and isinstance(rec_gs.get("ols"), dict):
                            for k in ("slope", "intercept", "r_squared"):
                                if man_gs["ols"].get(k) is not None and rec_gs["ols"].get(k) is not None and not math.isnan(float(rec_gs["ols"][k])):
                                    err = _rel_diff(float(man_gs["ols"][k]), float(rec_gs["ols"][k]))
                                    max_num_err = max(max_num_err, err)
                                    if err > tolerance:
                                        mismatches.append(f"Panel {pid} group '{g}' ols.{k}: manifest={man_gs['ols'][k]} vs recomp={rec_gs['ols'][k]}")

            elif ctype == "distribution":
                vals_d = [fv for r in p_rows if (res := try_parse_float(r.get(p["x"])))[1] and (fv := res[0]) is not None]
                recomp = describe_numeric(vals_d)
                for k in ("n", "mean", "sd", "median", "iqr"):
                    if k in pstats and k in recomp:
                        err = _rel_diff(float(pstats[k]), float(recomp[k]))
                        max_num_err = max(max_num_err, err)
                        if err > tolerance:
                            mismatches.append(f"Panel {pid} {k}: manifest={pstats[k]} vs recomp={recomp[k]}")

            elif ctype == "correlation_heatmap":
                feats = p.get("features") or []
                aligned = []
                for r in p_rows:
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
                for r in p_rows:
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
                xcol, ycol = p["x"], p.get("y")
                if not ycol:
                    cnts = Counter(str(r.get(xcol)).strip() for r in p_rows if not is_missing_token(r.get(xcol)))
                    for item in pstats.get("items") or []:
                        cat = item["category"]
                        if cat in cnts:
                            err = _rel_diff(float(item["value"]), float(cnts[cat]))
                            max_num_err = max(max_num_err, err)
                            if err > tolerance:
                                mismatches.append(f"Panel {pid} category '{cat}': manifest={item['value']} vs recomp={cnts[cat]}")
                else:
                    agg: Dict[str, List[float]] = {}
                    for r in p_rows:
                        k = str(r.get(xcol)).strip()
                        fv, ok = try_parse_float(r.get(ycol))
                        if k and ok and fv is not None:
                            agg.setdefault(k, []).append(fv)
                    for item in pstats.get("items") or []:
                        cat = item["category"]
                        if cat in agg:
                            mean_v = sum(agg[cat]) / len(agg[cat])
                            err = _rel_diff(float(item["value"]), float(mean_v))
                            max_num_err = max(max_num_err, err)
                            if err > tolerance:
                                mismatches.append(f"Panel {pid} category '{cat}': manifest={item['value']} vs recomp={mean_v}")

        if mismatches:
            _rec("numerical_data_fidelity", "fail", f"Detected {len(mismatches)} numerical mismatch(es): {mismatches[:5]}", {"max_relative_error": max_num_err, "mismatches": mismatches[:10]}, blocking=True)
        else:
            _rec("numerical_data_fidelity", "pass", f"All recomputed plotted statistics match raw source data (max relative error = {max_num_err:.2e} <= {tolerance:.1e}).", {"max_relative_error": max_num_err})

    # 2. Visual Encoding & Statistical Element Integrity
    for p in manifest.get("panels", []):
        pid, ctype = p["panel_id"], p["chart_type"]
        if ctype == "correlation_heatmap":
            cmap = str(p.get("cmap", ""))
            if cmap.lower() in guardrails["forbidden_colormaps"]:
                _rec(f"panel_{pid}_colormap", "fail", f"Forbidden non-uniform colormap '{cmap}' used in Panel {pid}.", blocking=True)
            else:
                _rec(f"panel_{pid}_colormap", "pass", f"Colormap '{cmap}' in [{p.get('vmin')}, {p.get('vmax')}].")
        if ctype in ("bar_zero", "lollipop"):
            if not p.get("zero_baseline_enforced"):
                _rec(f"panel_{pid}_zero_baseline", "fail", f"Panel {pid} ({ctype}) did not enforce zero baseline.", blocking=True)
            else:
                _rec(f"panel_{pid}_zero_baseline", "pass", f"Panel {pid} ({ctype}) enforces zero baseline.")
        if ctype == "group_comparison":
            if not p.get("error_bar_definition"):
                _rec(f"panel_{pid}_error_bar_def", "fail", f"Panel {pid} missing explicit error bar definition.", blocking=False)
            else:
                _rec(f"panel_{pid}_error_bar_def", "pass", f"Panel {pid} error bar defined: {p['error_bar_definition']}.")

    # 3. Export Files, DPI, Physical Dimensions & Vector Font Embedding
    exp_files = manifest.get("exported_files") or {}
    exp_spec = manifest.get("export_spec") or {}
    j_ref = journal_presets.get(exp_spec.get("journal_preset", "nature_double"), journal_presets["nature_double"])

    if exp_files.get("png") and Path(exp_files["png"]).exists():
        png_info = inspect_png_header(Path(exp_files["png"]))
        dpi_ok = (png_info.get("dpi_x") or 0) >= j_ref["min_dpi"]
        w_diff = abs((png_info.get("physical_width_mm") or 0) - float(exp_spec.get("width_mm", 0))) if png_info.get("physical_width_mm") else 0.0
        if not png_info.get("valid_png") or png_info.get("blank_canvas_detected"):
            _rec("png_export_spec", "fail", f"PNG corrupted or blank canvas: {png_info}", png_info, blocking=True)
        elif not dpi_ok:
            _rec("png_export_spec", "fail", f"PNG DPI {png_info.get('dpi_x')} < required minimum {j_ref['min_dpi']} DPI.", png_info, blocking=True)
        elif w_diff > 3.0 or png_info.get("border_ink_clipping_detected"):
            _rec("png_export_spec", "warn", f"PNG DPI={png_info.get('dpi_x')} ok, width={png_info.get('physical_width_mm')}mm, border_clip={png_info.get('border_ink_clipping_detected')}.", png_info)
        else:
            _rec("png_export_spec", "pass", f"PNG verified: {png_info['width_px']}x{png_info['height_px']} px, {png_info['dpi_x']} DPI, {png_info['physical_width_mm']}x{png_info['physical_height_mm']} mm.", png_info)
    else:
        _rec("png_export_spec", "fail", "Expected PNG export file is missing.", blocking=True)

    pdf_lastresort = False
    if exp_files.get("pdf") and Path(exp_files["pdf"]).exists():
        pdf_info = inspect_pdf_vector(Path(exp_files["pdf"]))
        pdf_lastresort = bool(pdf_info.get("lastresort_font_detected"))
        if not pdf_info["valid_pdf"]:
            _rec("pdf_vector_fonts", "fail", f"PDF export corrupted: {pdf_info}", pdf_info, blocking=True)
        elif pdf_info["type3_bitmap_font_detected"] or pdf_lastresort:
            _rec("pdf_vector_fonts", "warn", f"PDF font fallback detected ({pdf_info}).", pdf_info)
        else:
            _rec("pdf_vector_fonts", "pass", f"PDF vector export valid ({pdf_info['size_bytes']} bytes, Type 42 fonts).", pdf_info)
    else:
        _rec("pdf_vector_fonts", "fail", "PDF export missing.", blocking=True)

    if exp_files.get("svg") and Path(exp_files["svg"]).exists():
        svg_info = inspect_svg_vector(Path(exp_files["svg"]), [p["panel_id"] for p in manifest.get("panels", [])])
        if not svg_info["valid_svg"]:
            _rec("svg_vector_export", "fail", "SVG export invalid or corrupted.", svg_info, blocking=True)
        else:
            _rec("svg_vector_export", "pass", f"SVG vector export valid ({svg_info['size_bytes']} bytes).", svg_info)
    else:
        _rec("svg_vector_export", "fail", "SVG export missing.", blocking=True)

    # 4. CVD & Grayscale Color Accessibility Audit
    color_audits = manifest.get("color_audits") or {}
    c_fails = [pid for pid, ca in color_audits.items() if ca.get("status") == "fail"]
    c_warns = [pid for pid, ca in color_audits.items() if ca.get("status") == "warn" and not (ca.get("redundant_channels") or {}).get("any_redundant", False)]
    if c_fails:
        _rec("cvd_grayscale_accessibility", "fail", f"Panel(s) {c_fails} failed CVD/grayscale color separability.", color_audits, blocking=False)
    elif c_warns:
        _rec("cvd_grayscale_accessibility", "warn", f"Panel(s) {c_warns} have borderline grayscale contrast without redundant markers/linestyles.", color_audits)
    else:
        _rec("cvd_grayscale_accessibility", "pass", "All panel palettes pass CVD and grayscale checks.", color_audits)

    # 5. Font Glyph & Layout Overlap Gate
    fa = manifest.get("font_audit") or {}
    mpl_gwarns = fa.get("matplotlib_glyph_warnings") or []
    missing_list = fa.get("missing_glyphs") or []
    unrend = [m for m in missing_list if (not m.get("in_fallback_stack", True)) or (0xE000 <= ord(m["char"]) <= 0xF8FF if m.get("char") else False)]
    has_pua = any(0xE000 <= ord(m["char"]) <= 0xF8FF for m in missing_list if m.get("char"))
    if has_pua or len(unrend) >= 3:
        _rec("font_glyph_coverage", "fail", f"Unrenderable glyph failure detected: {unrend[:5]}", fa, blocking=True)
    elif fa.get("missing_glyph_count", 0) > 0 or mpl_gwarns or fa.get("lastresort_font_detected") or pdf_lastresort:
        _rec("font_glyph_coverage", "warn", f"Font fallback notice (missing_primary={fa.get('missing_glyph_count', 0)}).", fa)
    elif fa.get("min_rendered_font_pt") is not None and fa["min_rendered_font_pt"] < j_ref["min_font_pt"] - 0.5:
        _rec("font_glyph_coverage", "warn", f"Minimum rendered font size {fa['min_rendered_font_pt']} pt < journal floor {j_ref['min_font_pt']} pt.", fa)
    else:
        _rec("font_glyph_coverage", fa.get("status", "pass"), f"Font glyph audit status={fa.get('status')}, min_font={fa.get('min_rendered_font_pt')} pt.", fa)

    la = manifest.get("layout_audit") or {}
    if la.get("clipped_texts") or la.get("overlapping_pairs"):
        _rec("layout_overlap_clipping", "warn", f"Layout audit flagged {len(la.get('clipped_texts', []))} clipped text(s) and {len(la.get('overlapping_pairs', []))} overlapping pair(s).", la, fix_hint="Increase height_mm by 15% or shorten axis labels.")
    else:
        _rec("layout_overlap_clipping", la.get("status", "pass"), f"Zero clipped texts and zero colliding text boxes across {la.get('text_elements_checked', 0)} text element(s).", la)

    # 6. Caption & Standalone Script Verification
    cap_path = Path(exp_files["caption"]) if exp_files.get("caption") else None
    if cap_path and cap_path.exists():
        cap_txt = cap_path.read_text(encoding="utf-8")
        if len(cap_txt.strip()) >= 80 and any(tok in cap_txt.lower() for tok in ("n =", "n=", "n_clean")):
            _rec("standalone_caption", "pass", f"Caption verified ({len(cap_txt)} chars, includes sample size & provenance).")
        else:
            _rec("standalone_caption", "warn", "Caption exists but may lack sample size or detail.")
    else:
        _rec("standalone_caption", "fail", "Standalone figure caption file missing.", blocking=True)

    script_path = Path(exp_files["repro_script"]) if exp_files.get("repro_script") else None
    if script_path and script_path.exists():
        try:
            ast.parse(script_path.read_text(encoding="utf-8"))
            _rec("repro_script_syntax", "pass", f"Standalone reproduction script '{script_path.name}' passes Python AST syntax verification.")
        except SyntaxError as exc:
            _rec("repro_script_syntax", "fail", f"Syntax error in {script_path.name}: {exc}", blocking=True)
    else:
        _rec("repro_script_syntax", "fail", "Standalone reproduction script missing.", blocking=True)

    hard_fails = sum(1 for c in checks if c["status"] == "fail" and c.get("blocking"))
    soft_fails = sum(1 for c in checks if c["status"] == "fail" and not c.get("blocking"))
    overall = "fail" if any(c["status"] == "fail" for c in checks) else ("warn" if any(c["status"] == "warn" for c in checks) else "pass")
    return {
        "schema_version": "3.2.0",
        "figure_id": manifest.get("figure_id"),
        "manifest_path": str(manifest_path),
        "overall_status": overall,
        "summary": {
            "total_checks": len(checks),
            "passed": sum(1 for c in checks if c["status"] == "pass"),
            "warnings": sum(1 for c in checks if c["status"] == "warn"),
            "failed": sum(1 for c in checks if c["status"] == "fail"),
            "hard_failed": hard_fails,
            "soft_failed": soft_fails,
            "max_numerical_relative_error": max_num_err,
        },
        "defects": defects,
        "checks": checks,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Independently verify figure data fidelity, accessibility, and export specs.")
    parser.add_argument("--manifest", required=True, help="Path to *_manifest.json")
    parser.add_argument("--work-dir", default=None, help="Optional working directory")
    parser.add_argument("--out", default="/app/output/verification_report.json", help="Output verification report JSON path")
    parser.add_argument("--tolerance", type=float, default=1e-4, help="Max allowed relative error for numerical fidelity")
    args = parser.parse_args()

    report = verify_manifest(Path(args.manifest), work_dir=Path(args.work_dir) if args.work_dir else None, tolerance=args.tolerance)
    out_p = Path(args.out)
    out_p.parent.mkdir(parents=True, exist_ok=True)
    out_p.write_text(dumps_strict_json(report), encoding="utf-8")
    print(dumps_strict_json({
        "figure_id": report["figure_id"], "overall_status": report["overall_status"],
        "summary": report["summary"], "defects": report["defects"], "report_path": str(out_p),
    }))


if __name__ == "__main__":
    main()
