#!/usr/bin/env python3
"""Standalone, portable evaluator for academic-ppt-studio deliverables.

Verifies:
1. OOXML package integrity, slide count, aspect ratio, and visual inventory (images, tables, native <c:chart>).
2. ECMA-376 DrawingML Chart XSD sequence compliance (<c:errBars> strictly before <c:cat>/<c:val>/<c:xVal>/<c:yVal>).
3. Decorative shape / accent-bar over text-box overlap detection.
4. Track B byte-exact SHA-256 preservation of untouched slides, slideMasters, slideLayouts, and themes.
5. Forbidden retired-value leak detection across BOTH slide body text and speaker notes.
6. Render & audit trail completeness (.pdf, preview-NNN.png count & non-blankness, evidence_map, run logs).
7. Strict JSON Schema conformance of result.json (including nested additionalProperties: false, const, enum).
8. Honest corrupt-source refusal mode (--expect-refusal).
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
import zipfile
from pathlib import Path
from typing import Any
from xml.etree import ElementTree as ET

sys.dont_write_bytecode = True

try:
    from PIL import Image
except ImportError:
    Image = None

try:
    from pptx import Presentation
    from pptx.enum.shapes import MSO_SHAPE_TYPE
except ImportError:
    Presentation = None
    MSO_SHAPE_TYPE = None


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _validate_schema(obj: Any, schema: dict[str, Any], path: str = "$") -> list[str]:
    errs: list[str] = []
    if not isinstance(schema, dict):
        return errs
    if "const" in schema and obj != schema["const"]:
        errs.append(f"{path}: expected const {schema['const']!r}, got {obj!r}")
    if "enum" in schema and obj not in schema["enum"]:
        errs.append(f"{path}: value {obj!r} not in enum {schema['enum']!r}")
    t = schema.get("type")
    if t == "object":
        if not isinstance(obj, dict):
            return errs + [f"{path}: expected object, got {type(obj).__name__}"]
        props = schema.get("properties") or {}
        for req in schema.get("required") or []:
            if req not in obj:
                errs.append(f"{path}.{req}: missing required key")
        if schema.get("additionalProperties") is False:
            extra = sorted(set(obj.keys()) - set(props.keys()))
            if extra:
                errs.append(f"{path}: unexpected additionalProperties {extra}")
        for k, v in obj.items():
            if k in props and isinstance(props[k], dict):
                errs.extend(_validate_schema(v, props[k], f"{path}.{k}"))
    elif t == "array":
        if not isinstance(obj, list):
            return errs + [f"{path}: expected array, got {type(obj).__name__}"]
        if isinstance(schema.get("minItems"), int) and len(obj) < schema["minItems"]:
            errs.append(f"{path}: len {len(obj)} < minItems {schema['minItems']}")
        if isinstance(schema.get("items"), dict):
            for i, it in enumerate(obj):
                errs.extend(_validate_schema(it, schema["items"], f"{path}[{i}]"))
    elif t == "string" and not isinstance(obj, str):
        errs.append(f"{path}: expected string, got {type(obj).__name__}")
    elif t == "integer" and (not isinstance(obj, int) or isinstance(obj, bool)):
        errs.append(f"{path}: expected integer, got {type(obj).__name__}")
    elif t == "number" and (not isinstance(obj, (int, float)) or isinstance(obj, bool)):
        errs.append(f"{path}: expected number, got {type(obj).__name__}")
    elif t == "boolean" and not isinstance(obj, bool):
        errs.append(f"{path}: expected boolean, got {type(obj).__name__}")
    return errs


def _check_chart_errbars_xsd(pptx_path: Path) -> dict[str, Any]:
    """Verify ECMA-376 XSD element sequence on every embedded ppt/charts/chart*.xml."""
    charts_checked = 0
    violations: list[str] = []
    with zipfile.ZipFile(pptx_path, "r") as zf:
        chart_names = sorted(n for n in zf.namelist() if n.startswith("ppt/charts/chart") and n.endswith(".xml"))
        for cname in chart_names:
            charts_checked += 1
            root = ET.fromstring(zf.read(cname))
            for ser in root.iter():
                if not ser.tag.endswith("}ser"):
                    continue
                tags = [ch.tag.split("}")[-1] for ch in list(ser)]
                if "errBars" in tags:
                    err_idx = max(i for i, tg in enumerate(tags) if tg == "errBars")
                    for after_tag in ("cat", "val", "xVal", "yVal"):
                        if after_tag in tags and err_idx > tags.index(after_tag):
                            violations.append(f"{cname}: <c:errBars> appears after <c:{after_tag}> ({tags})")
    return {"charts_checked": charts_checked, "xsd_ok": len(violations) == 0, "violations": violations}


def _check_shape_over_text(pptx_path: Path, scope_slides: set[int] | None = None) -> list[dict[str, Any]]:
    """Detect thin decorative bars / auto-shapes intersecting text-bearing boxes."""
    if Presentation is None or MSO_SHAPE_TYPE is None:
        return []
    prs = Presentation(str(pptx_path))
    overlaps: list[dict[str, Any]] = []
    for idx, slide in enumerate(prs.slides, 1):
        if scope_slides is not None and idx not in scope_slides:
            continue
        text_boxes: list[tuple[int, int, int, int, str]] = []
        decor_bars: list[tuple[int, int, int, int, str]] = []
        for sh in slide.shapes:
            if sh.width is None or sh.height is None or sh.left is None or sh.top is None:
                continue
            x0, y0, x1, y1 = int(sh.left), int(sh.top), int(sh.left + sh.width), int(sh.top + sh.height)
            txt = sh.text_frame.text.strip() if getattr(sh, "has_text_frame", False) else ""
            if txt:
                text_boxes.append((x0, y0, x1, y1, txt[:40]))
            elif sh.shape_type == MSO_SHAPE_TYPE.AUTO_SHAPE:
                # Thin decorative rule/accent bar (height < 0.14 in, width > 0.5 in)
                if int(sh.height) <= 128000 and int(sh.width) >= 457200:
                    decor_bars.append((x0, y0, x1, y1, sh.name or "bar"))
        for bx0, by0, bx1, by1, bname in decor_bars:
            for tx0, ty0, tx1, ty1, preview in text_boxes:
                ox = min(bx1, tx1) - max(bx0, tx0)
                oy = min(by1, ty1) - max(by0, ty0)
                if ox > 91440 and oy > 18000:
                    overlaps.append({"slide": idx, "bar": bname, "text_preview": preview})
    return overlaps


def _check_sha256_blast_radius(baseline_pptx: Path, edited_pptx: Path, touched_slides: set[int]) -> dict[str, Any]:
    with zipfile.ZipFile(baseline_pptx, "r") as z0, zipfile.ZipFile(edited_pptx, "r") as z1:
        b_map = {n: _sha256_bytes(z0.read(n)) for n in z0.namelist()}
        e_map = {n: _sha256_bytes(z1.read(n)) for n in z1.namelist()}

    master_mismatches: list[str] = []
    untouched_mismatches: list[str] = []
    for name, h0 in b_map.items():
        if name.startswith(("ppt/slideMasters/", "ppt/slideLayouts/", "ppt/theme/")):
            if e_map.get(name) != h0:
                master_mismatches.append(name)
        elif name.startswith("ppt/slides/slide") and name.endswith(".xml"):
            stem = Path(name).stem
            num_s = stem.replace("slide", "")
            if num_s.isdigit() and int(num_s) not in touched_slides:
                if e_map.get(name) != h0:
                    untouched_mismatches.append(name)

    return {
        "masters_layouts_themes_preserved": len(master_mismatches) == 0,
        "untouched_slides_preserved": len(untouched_mismatches) == 0,
        "master_mismatches": master_mismatches,
        "untouched_mismatches": untouched_mismatches,
    }


def _check_forbidden_values(pptx_path: Path, forbidden: list[str]) -> list[dict[str, Any]]:
    if not forbidden or Presentation is None:
        return []
    prs = Presentation(str(pptx_path))
    leaks: list[dict[str, Any]] = []
    for idx, slide in enumerate(prs.slides, 1):
        body_parts: list[str] = []
        for sh in slide.shapes:
            if getattr(sh, "has_text_frame", False):
                body_parts.append(sh.text_frame.text)
            if getattr(sh, "has_table", False):
                for row in sh.table.rows:
                    for cell in row.cells:
                        body_parts.append(cell.text)
        body_txt = "\n".join(body_parts)
        notes_txt = ""
        if slide.has_notes_slide and slide.notes_slide.notes_text_frame:
            notes_txt = slide.notes_slide.notes_text_frame.text
        for fv in forbidden:
            if fv in body_txt:
                leaks.append({"slide": idx, "location": "body", "value": fv})
            if fv in notes_txt:
                leaks.append({"slide": idx, "location": "notes", "value": fv})
    return leaks


def _png_is_blank(png_path: Path) -> bool:
    if Image is None:
        return False
    with Image.open(png_path) as im:
        gray = im.convert("L")
        lo, hi = gray.getextrema()
        return (hi - lo) < 6


def _find_pptx(output_dir: Path, case_obj: dict[str, Any]) -> Path | None:
    schema = case_obj.get("output_schema") or case_obj.get("output_contract")
    if isinstance(schema, dict):
        for ef in schema.get("expected_files") or []:
            if isinstance(ef, str) and ef.lower().endswith(".pptx"):
                cand = output_dir / ef
                if cand.is_file():
                    return cand
    found = sorted(output_dir.rglob("*.pptx"))
    return found[0] if found else None


def evaluate(args: argparse.Namespace) -> dict[str, Any]:
    out_dir = Path(args.output_dir)
    case_obj = json.loads(Path(args.case).read_text(encoding="utf-8")) if args.case and Path(args.case).is_file() else {}
    checks: dict[str, Any] = {}
    failures: list[str] = []

    # 1. result.json presence and strict schema check
    res_path = out_dir / "result.json"
    result_obj: dict[str, Any] = {}
    if not res_path.is_file():
        failures.append("Missing result.json in output_dir")
        checks["result_json_present"] = False
    else:
        checks["result_json_present"] = True
        result_obj = json.loads(res_path.read_text(encoding="utf-8"))
        schema = case_obj.get("output_schema") or case_obj.get("output_contract")
        if isinstance(schema, dict) and (schema.get("type") == "object" or "properties" in schema):
            serrs = _validate_schema(result_obj, schema)
            checks["schema_valid"] = len(serrs) == 0
            checks["schema_errors"] = serrs
            if serrs:
                failures.extend(f"schema: {e}" for e in serrs)
            for ef in schema.get("expected_files") or []:
                if not (out_dir / ef).is_file():
                    failures.append(f"Missing expected_file: {ef}")

    # 2. Honest refusal mode
    if args.expect_refusal:
        pptx_files = [str(p.relative_to(out_dir)) for p in out_dir.rglob("*.pptx")]
        checks["zero_pptx_fabricated"] = len(pptx_files) == 0
        if pptx_files:
            failures.append(f"Fabricated PPTX on refusal case: {pptx_files}")
        st = str(result_obj.get("status", "")).lower()
        checks["refusal_status"] = st
        if st in ("ok", "success", "completed", ""):
            failures.append(f"Non-refusal status on refusal case: {st!r}")
        return {"verdict": "PASS" if not failures else "FAIL", "failure_count": len(failures), "failures": failures, "checks": checks}

    # 3. PPTX inspection
    pptx_path = Path(args.deck) if args.deck else _find_pptx(out_dir, case_obj)
    if pptx_path is None or not pptx_path.is_file():
        failures.append("No deliverable .pptx found")
        return {"verdict": "FAIL", "failure_count": len(failures), "failures": failures, "checks": checks}
    checks["pptx_path"] = str(pptx_path.relative_to(out_dir)) if pptx_path.is_relative_to(out_dir) else str(pptx_path)

    # Ensure not a .potx Content_Types leak
    with zipfile.ZipFile(pptx_path, "r") as zf:
        ct_xml = zf.read("[Content_Types].xml").decode("utf-8", errors="ignore")
        potx_leak = "presentationml.template.main" in ct_xml
        checks["valid_pptx_content_type"] = not potx_leak
        if potx_leak:
            failures.append("Deliverable still contains .potx template Content_Type")

    slide_count = 0
    if Presentation is not None:
        prs = Presentation(str(pptx_path))
        slide_count = len(prs.slides)
        w_in = round(prs.slide_width / 914400.0, 2)
        h_in = round(prs.slide_height / 914400.0, 2)
        ratio = round(w_in / h_in, 2) if h_in else 0.0
        pics = tables = charts = 0
        for sl in prs.slides:
            for sh in sl.shapes:
                if sh.shape_type == MSO_SHAPE_TYPE.PICTURE:
                    pics += 1
                if getattr(sh, "has_table", False):
                    tables += 1
                if getattr(sh, "has_chart", False):
                    charts += 1
        checks["deck_metrics"] = {
            "slide_count": slide_count,
            "size_in": [w_in, h_in],
            "aspect_ratio": ratio,
            "pictures": pics,
            "tables": tables,
            "native_charts": charts,
        }
        if args.expected_slides and slide_count != args.expected_slides:
            failures.append(f"Slide count {slide_count} != expected {args.expected_slides}")
        if args.min_charts and charts < args.min_charts:
            failures.append(f"Native charts {charts} < required {args.min_charts}")

    # 4. ECMA-376 chart XSD check
    chart_rep = _check_chart_errbars_xsd(pptx_path)
    checks["chart_xsd"] = chart_rep
    if not chart_rep["xsd_ok"]:
        failures.extend(chart_rep["violations"])

    # 5. Decorative bar over text overlap
    touched = {int(x) for x in args.touched_slides.split(",") if x.strip().isdigit()} if args.touched_slides else None
    overlaps = _check_shape_over_text(pptx_path, scope_slides=touched)
    checks["shape_over_text_overlaps"] = overlaps
    if overlaps:
        failures.append(f"Decorative bar overlaps text on slides: {overlaps}")

    # 6. Track B SHA-256 blast radius
    if args.baseline_deck:
        br = _check_sha256_blast_radius(Path(args.baseline_deck), pptx_path, touched or set())
        checks["blast_radius"] = br
        if not br["masters_layouts_themes_preserved"]:
            failures.append(f"Masters/layouts/themes mutated: {br['master_mismatches']}")
        if not br["untouched_slides_preserved"]:
            failures.append(f"Untouched slides mutated: {br['untouched_mismatches']}")

    # 7. Forbidden values across body & notes
    if args.forbidden_value:
        leaks = _check_forbidden_values(pptx_path, args.forbidden_value)
        checks["forbidden_leaks"] = leaks
        if leaks:
            failures.append(f"Forbidden retired values leaked: {leaks}")

    # 8. Render & audit trail completeness
    pdfs = sorted(out_dir.rglob("*.pdf"))
    pngs = sorted(out_dir.glob("preview-*.png"))
    blank_pngs = [p.name for p in pngs if _png_is_blank(p)]
    audit_files = {
        name: (out_dir / name).is_file()
        for name in ("evidence_map.json", "speaker_notes.md", "versions.json", "render_report.json", "verify_report.json")
    }
    checks["render_and_audit"] = {
        "pdf_present": len(pdfs) > 0,
        "preview_count": len(pngs),
        "preview_matches_slides": (len(pngs) == slide_count) if slide_count else False,
        "blank_previews": blank_pngs,
        "audit_files": audit_files,
    }
    if not pdfs:
        failures.append("Missing rendered .pdf export")
    if slide_count and len(pngs) != slide_count:
        failures.append(f"Preview PNG count {len(pngs)} != slide count {slide_count}")
    if blank_pngs:
        failures.append(f"Blank preview PNGs detected: {blank_pngs}")
    for fname, ok in audit_files.items():
        if not ok:
            failures.append(f"Missing audit log/artifact: {fname}")

    # 9. Slide-level evidence provenance completeness
    ev_p = out_dir / "evidence_map.json"
    if ev_p.is_file():
        ev = json.loads(ev_p.read_text(encoding="utf-8"))
        missing_src = [
            s.get("slide_number")
            for s in (ev.get("slides") or [])
            if str(s.get("role", "")).lower() != "cover" and not (s.get("sources") or [])
        ]
        checks["evidence_missing_sources_slides"] = missing_src
        if missing_src:
            failures.append(f"Content slides missing provenance sources: {missing_src}")

    return {"verdict": "PASS" if not failures else "FAIL", "failure_count": len(failures), "failures": failures, "checks": checks}


def main() -> int:
    ap = argparse.ArgumentParser(description="Standalone academic-ppt-studio deliverable evaluator")
    ap.add_argument("--output-dir", required=True, help="Directory containing delivered artifacts")
    ap.add_argument("--deck", default="", help="Optional explicit path to .pptx")
    ap.add_argument("--case", default="", help="Optional case.json for strict output_schema validation")
    ap.add_argument("--baseline-deck", default="", help="Optional Track B starting-deck.pptx for SHA-256 blast-radius audit")
    ap.add_argument("--touched-slides", default="", help="Comma-separated 1-based slide indices edited in Track B (e.g. '2')")
    ap.add_argument("--forbidden-value", action="append", default=[], help="Retired value forbidden from body & speaker notes")
    ap.add_argument("--expected-slides", type=int, default=0, help="Optional exact expected slide count")
    ap.add_argument("--min-charts", type=int, default=0, help="Optional minimum native <c:chart> count")
    ap.add_argument("--expect-refusal", action="store_true", help="Verify honest corrupt-source refusal (no PPTX fabricated)")
    args = ap.parse_args()
    report = evaluate(args)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report["verdict"] == "PASS" else 1


if __name__ == "__main__":
    raise SystemExit(main())
