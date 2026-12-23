#!/usr/bin/env python3
"""Render QA, font preflight, numeric/citation fact auditor, contract checker, and revision manager."""

from __future__ import annotations

import datetime
import difflib
import json
import os
import re
import shutil
import subprocess
import tempfile
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Set, Tuple

from ooxml_core import (
    contrast_ratio,
    estimate_paragraphs_height_pt,
    import_pymupdf,
    inspect_pptx,
    sha256_file,
)

ATOMIC_NUM_RE = re.compile(r"(?<![A-Za-z0-9_])(?:\d+\.\d+|\d+)(?![A-Za-z0-9_])")
NUM_TOKEN_RE = re.compile(
    r"(?<![A-Za-z0-9_])(?:\d+\.\d+|\d{2,})(?![A-Za-z0-9_])"
)
PCT_SINGLE_RE = re.compile(
    r"(?<![A-Za-z0-9_])(\d+(?:\.\d+)?)\s*(?:%|percent\b|per\s+cent\b|pp\b|percentage\s+points?\b)",
    re.IGNORECASE,
)
PCT_PM_RE = re.compile(
    r"(?<![A-Za-z0-9_])(\d+(?:\.\d+)?)\s*(?:\+/-|±)\s*(\d+(?:\.\d+)?)\s*%",
    re.IGNORECASE,
)
PCT_RANGE_RE = re.compile(
    r"(?<![A-Za-z0-9_])(\d+(?:\.\d+)?)\s*-\s*(\d+(?:\.\d+)?)\s*%",
    re.IGNORECASE,
)
PVALUE_RE = re.compile(
    r"\bp\s*[<>=≤≥]\s*(\d+(?:\.\d+)?(?:[eE][+-]?\d+)?)",
    re.IGNORECASE,
)
SCI_NOT_RE = re.compile(
    r"(?<![A-Za-z0-9_])(\d+(?:\.\d+)?)\s*(?:[eE]([+-]?\d{1,3})|[×x]\s*10\s*\^?\s*([+-]?\d{1,3}))(?![A-Za-z0-9_])"
)
FIG_REF_RE = re.compile(
    r"\b(?:Fig(?:ure)?\.?|Table|Tab\.?)\s*S?\d+[A-Za-z]?\b|(?:图|表)\s*S?\d+[A-Za-z]?",
    re.IGNORECASE,
)


def _normalize_scientific_text(text: str) -> str:
    """Normalize Lancet middle-dot decimals (1·59 -> 1.59), Unicode minus (− -> -), and NBSP/thin spaces."""
    s = re.sub(r"[\u00a0\u2009\u202f]", " ", text)
    s = re.sub(r"(?<=\d)[\u00b7\u22c5\u2027](?=\d)", ".", s)
    s = re.sub(r"[\u2212\u2012\u2013\u2014]", "-", s)
    return s


def _canonical_decimal(tok: str) -> Optional[str]:
    try:
        d = Decimal(tok)
        if not d.is_finite() or abs(d.adjusted()) > 100:
            return None
        d = d.normalize()
        # Avoid scientific notation like 1E+2 for plain integers
        s = format(d, "f")
        if "." in s:
            s = s.rstrip("0").rstrip(".")
        return s or "0"
    except (ArithmeticError, InvalidOperation, ValueError):
        return None


def _extract_atomic_numbers(text: str, include_single_digits: bool = False) -> Set[str]:
    rx = ATOMIC_NUM_RE if include_single_digits else NUM_TOKEN_RE
    norm = _normalize_scientific_text(text)
    # Normalize compound numeric separators (±, +/-, /, -, ~, %) into spaces so mean ± std splits cleanly
    norm = re.sub(r"(?:\+/-|±|[-~/%])", " ", norm)
    return {m.group(0) for m in rx.finditer(norm)}


def _extract_percentage_tokens(text: str) -> Set[str]:
    norm = _normalize_scientific_text(text)
    out: Set[str] = set()
    for m in PCT_SINGLE_RE.finditer(norm):
        out.add(m.group(1))
    for m in PCT_PM_RE.finditer(norm):
        out.add(m.group(1))
        out.add(m.group(2))
    for m in PCT_RANGE_RE.finditer(norm):
        out.add(m.group(1))
        out.add(m.group(2))
    return out


def _extract_pvalues(text: str) -> Set[str]:
    norm = _normalize_scientific_text(text)
    return {m.group(1) for m in PVALUE_RE.finditer(norm)}


def _extract_sci_notation_values(text: str) -> Set[str]:
    norm = _normalize_scientific_text(text)
    out: Set[str] = set()
    for m in SCI_NOT_RE.finditer(norm):
        mant = m.group(1)
        exp = m.group(2) or m.group(3)
        if mant and exp:
            try:
                if abs(int(exp)) > 100:
                    continue
            except ValueError:
                continue
            c = _canonical_decimal(f"{mant}e{exp}")
            if c is not None:
                out.add(c)
    return out


def _slide_diff_lines(slide: Dict[str, Any]) -> List[str]:
    lines: List[str] = []
    if slide.get("title"):
        lines.append(f"[Title] {slide['title']}")
    lines.extend(slide.get("body_paragraphs") or [])
    for t_i, tbl in enumerate(slide.get("tables") or [], start=1):
        for r_i, row in enumerate(tbl.get("data") or []):
            lines.append(f"[Table {t_i} Row {r_i}] " + " | ".join(str(c) for c in row))
    return lines


def _utc_now() -> str:
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _run(cmd: List[str], timeout: int = 180) -> Tuple[int, str, str]:
    try:
        proc = subprocess.run(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
        )
        return (proc.returncode, proc.stdout, proc.stderr)
    except Exception as exc:
        return (1, "", str(exc))


def check_font_availability(font_names: Sequence[str]) -> Dict[str, Any]:
    """Run fc-match on requested/template fonts to detect missing fonts and real substitutions."""
    fc = shutil.which("fc-match")
    if not fc:
        return {"tool": "fc-match", "available": False, "checks": []}
    checks: List[Dict[str, Any]] = []
    seen: Set[str] = set()
    for fname in font_names:
        fn = (fname or "").strip()
        if not fn or fn in seen:
            continue
        seen.add(fn)
        rc, out, err = _run([fc, "--format=%{family}|%{file}\n", fn], timeout=15)
        if rc == 0 and out.strip():
            parts = out.strip().splitlines()[0].split("|", 1)
            matched_family = parts[0].strip()
            matched_file = parts[1].strip() if len(parts) > 1 else ""
            exact = fn.lower() in [x.strip().lower() for x in matched_family.split(",")]
            checks.append(
                {
                    "requested": fn,
                    "matched_family": matched_family,
                    "matched_file": matched_file,
                    "exact_match": exact,
                    "substituted": not exact,
                }
            )
        else:
            checks.append({"requested": fn, "error": err.strip() or "fc-match failed", "substituted": True})
    return {"tool": fc, "available": True, "checks": checks}


def probe_environment(input_dir: Optional[str | Path] = None, extra_fonts: Sequence[str] = ()) -> Dict[str, Any]:
    """Inspect runtime CLI tools, Python libraries, input files, PPTX templates/decks, and fonts."""
    cli_tools = [
        "libreoffice", "soffice", "pdftotext", "pdftoppm", "pdfinfo",
        "pdffonts", "pdfimages", "fc-match", "tesseract", "pdflatex", "xelatex",
    ]
    tools_found = {t: shutil.which(t) for t in cli_tools}

    py_mods: Dict[str, bool] = {}
    try:
        import_pymupdf()
        py_mods["fitz"] = True
    except Exception:
        py_mods["fitz"] = False
    for mod in ("matplotlib", "PIL", "pptx", "openpyxl", "pdfplumber", "pypdf", "numpy", "pandas"):
        try:
            __import__(mod)
            py_mods[mod] = True
        except Exception:
            py_mods[mod] = False

    report: Dict[str, Any] = {
        "timestamp_utc": _utc_now(),
        "cli_tools": tools_found,
        "python_modules": py_mods,
        "office_renderer": tools_found.get("libreoffice") or tools_found.get("soffice"),
        "pdf_renderer": tools_found.get("pdftoppm") or ("pymupdf" if py_mods.get("fitz") else None),
        "input_files": [],
        "case_summary": None,
        "decks_inspected": [],
        "font_checks": {},
    }

    fonts_to_check: List[str] = list(extra_fonts)
    if input_dir:
        in_path = Path(input_dir).resolve()
        if in_path.exists():
            for child in sorted(in_path.rglob("*")):
                if not child.is_file():
                    continue
                report["input_files"].append(
                    {"path": str(child), "name": child.name, "size_bytes": child.stat().st_size}
                )
                if child.name == "case.json":
                    try:
                        cdata = json.loads(child.read_text(encoding="utf-8"))
                        report["case_summary"] = {
                            "path": str(child),
                            "case_id": cdata.get("case_id") or cdata.get("id"),
                            "keys": sorted(cdata.keys()),
                            "output_contract_keys": (
                                sorted(cdata["output_contract"].keys())
                                if isinstance(cdata.get("output_contract"), dict)
                                else cdata.get("output_contract")
                            ),
                        }
                    except Exception as exc:
                        report["case_summary"] = {"path": str(child), "error": str(exc)}
                elif child.suffix.lower() in (".pptx", ".potx"):
                    try:
                        dinfo = inspect_pptx(child)
                        fonts_to_check.extend(dinfo.get("fonts_referenced", []))
                        report["decks_inspected"].append(
                            {
                                "path": str(child),
                                "sha256": dinfo["sha256"],
                                "canvas_pt": dinfo["canvas_pt"],
                                "aspect_ratio": dinfo["aspect_ratio"],
                                "slide_count": len(dinfo["slides"]),
                                "master_count": len(dinfo["masters"]),
                                "layout_count": len(dinfo["layouts"]),
                                "layouts": [
                                    {
                                        "path": l["path"],
                                        "name": l["name"],
                                        "type": l["layout_type"],
                                        "placeholders": [
                                            {"type": p["type"], "idx": p["idx"], "box_pt": p["box_pt"]}
                                            for p in l["placeholders"]
                                        ],
                                    }
                                    for l in dinfo["layouts"]
                                ],
                                "themes": [
                                    {"name": t["name"], "colors": t["colors"], "major_fonts": t["major_fonts"], "minor_fonts": t["minor_fonts"]}
                                    for t in dinfo["themes"]
                                ],
                                "slides_brief": [
                                    {
                                        "index": s["index"],
                                        "path": s["path"],
                                        "title": s["title"],
                                        "body_count": len(s["body_paragraphs"]),
                                        "tables": len(s["tables"]),
                                        "images": len(s["images"]),
                                        "charts": len(s["charts"]),
                                        "has_notes": bool(s["notes"].strip()),
                                    }
                                    for s in dinfo["slides"]
                                ],
                            }
                        )
                    except Exception as exc:
                        report["decks_inspected"].append({"path": str(child), "error": str(exc)})

    report["font_checks"] = check_font_availability(fonts_to_check)
    return report


def render_revision(rev_dir: str | Path, deck_name: str = "deck.pptx", dpi: int = 180) -> Dict[str, Any]:
    """Export deck.pptx -> deck.pdf via headless LibreOffice and render preview-NNN.png pages."""
    rev_dir = Path(rev_dir).resolve()
    deck_path = rev_dir / deck_name
    if not deck_path.exists():
        raise FileNotFoundError(f"Deck not found: {deck_path}")

    deck_info = inspect_pptx(deck_path)
    expected_pages = len(deck_info["slides"])
    expected_images = sum(len(s["images"]) for s in deck_info["slides"])

    report: Dict[str, Any] = {
        "status": "unavailable",
        "deck_path": str(deck_path),
        "deck_sha256": deck_info["sha256"],
        "expected_pages": expected_pages,
        "pdf_path": None,
        "pdf_sha256": None,
        "pdf_pages": 0,
        "preview_pngs": [],
        "pdf_fonts": [],
        "font_preflight": check_font_availability(deck_info.get("fonts_referenced", [])),
        "page_checks": [],
        "issues": [],
    }

    soffice = shutil.which("libreoffice") or shutil.which("soffice")
    if not soffice:
        report["issues"].append("office renderer unavailable (libreoffice/soffice not found on PATH)")
        (rev_dir / "render_report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        return report

    # Isolated LibreOffice user profile avoids profile lock failures in headless containers
    tmp_profile = Path(tempfile.mkdtemp(prefix="lo_profile_"))
    try:
        profile_uri = tmp_profile.as_uri()
        cmd = [
            soffice,
            f"-env:UserInstallation={profile_uri}",
            "--headless",
            "--nologo",
            "--nofirststartwizard",
            "--norestore",
            "--convert-to",
            "pdf",
            "--outdir",
            str(rev_dir),
            str(deck_path),
        ]
        rc, out, err = _run(cmd, timeout=240)
        pdf_candidate = rev_dir / (deck_path.stem + ".pdf")
        if rc != 0 or not pdf_candidate.exists():
            report["status"] = "failed"
            report["issues"].append(f"LibreOffice conversion failed (rc={rc}): {err.strip() or out.strip()}")
            (rev_dir / "render_report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
            return report
    finally:
        shutil.rmtree(tmp_profile, ignore_errors=True)

    pdf_path = rev_dir / "deck.pdf"
    if pdf_candidate.resolve() != pdf_path.resolve():
        shutil.move(str(pdf_candidate), str(pdf_path))
    report["pdf_path"] = str(pdf_path)
    report["pdf_sha256"] = sha256_file(pdf_path)

    # Render per-slide PNG previews
    for old_png in rev_dir.glob("preview-*.png"):
        old_png.unlink(missing_ok=True)

    pdftoppm = shutil.which("pdftoppm")
    rendered_pngs: List[Path] = []
    if pdftoppm:
        prefix = rev_dir / "preview"
        rc_p, _, err_p = _run([pdftoppm, "-png", "-r", str(dpi), str(pdf_path), str(prefix)], timeout=180)
        if rc_p == 0:
            raw_pngs = sorted(rev_dir.glob("preview-*.png"), key=lambda p: int(re.findall(r"\d+", p.stem)[-1]))
            for idx, p in enumerate(raw_pngs, start=1):
                target = rev_dir / f"preview-{idx:03d}.png"
                if p.resolve() != target.resolve():
                    shutil.move(str(p), str(target))
                rendered_pngs.append(target)
        else:
            report["issues"].append(f"pdftoppm failed: {err_p.strip()}")

    if not rendered_pngs:
        try:
            fitz = import_pymupdf()
            doc = fitz.open(str(pdf_path))
            mat = fitz.Matrix(dpi / 72.0, dpi / 72.0)
            for idx, pg in enumerate(doc, start=1):
                out_p = rev_dir / f"preview-{idx:03d}.png"
                pg.get_pixmap(matrix=mat, alpha=False).save(str(out_p))
                rendered_pngs.append(out_p)
            doc.close()
        except Exception as exc:
            report["issues"].append(f"PNG preview rendering unavailable (pdftoppm & fitz failed: {exc})")

    report["preview_pngs"] = [
        {"page": idx, "path": str(p), "sha256": sha256_file(p), "size_bytes": p.stat().st_size}
        for idx, p in enumerate(rendered_pngs, start=1)
    ]

    # Inspect exported PDF pages, text, and fonts
    pdf_pages_text: List[str] = []
    pdftotext = shutil.which("pdftotext")
    if pdftotext:
        rc_t, out_t, _ = _run([pdftotext, str(pdf_path), "-"], timeout=60)
        if rc_t == 0:
            pdf_pages_text = out_t.split("\f")
            if pdf_pages_text and not pdf_pages_text[-1].strip():
                pdf_pages_text = pdf_pages_text[:-1]
    if not pdf_pages_text:
        try:
            fitz = import_pymupdf()
            doc = fitz.open(str(pdf_path))
            pdf_pages_text = [pg.get_text("text") for pg in doc]
            doc.close()
        except Exception:
            pass

    pdfinfo = shutil.which("pdfinfo")
    pdf_page_count = len(pdf_pages_text) or len(rendered_pngs)
    if pdfinfo:
        rc_i, out_i, _ = _run([pdfinfo, str(pdf_path)], timeout=30)
        if rc_i == 0:
            m = re.search(r"^Pages:\s*(\d+)", out_i, re.MULTILINE)
            if m:
                pdf_page_count = int(m.group(1))
    report["pdf_pages"] = pdf_page_count

    if pdf_page_count != expected_pages:
        report["issues"].append(f"page count mismatch: pptx={expected_pages}, pdf={pdf_page_count}")

    pdffonts = shutil.which("pdffonts")
    if pdffonts:
        rc_f, out_f, _ = _run([pdffonts, str(pdf_path)], timeout=30)
        if rc_f == 0:
            lines = out_f.splitlines()[2:]
            for ln in lines:
                cols = ln.split()
                if cols:
                    report["pdf_fonts"].append(cols[0])

    # Per-page text survival check
    for idx, slide in enumerate(deck_info["slides"], start=1):
        ptxt = pdf_pages_text[idx - 1] if idx - 1 < len(pdf_pages_text) else ""
        ptxt_norm = re.sub(r"\s+", "", ptxt).lower()
        title_norm = re.sub(r"\s+", "", slide["title"]).lower()
        title_ok = (not title_norm) or (title_norm[: min(12, len(title_norm))] in ptxt_norm)
        page_issue = []
        if slide["title"] and not title_ok:
            page_issue.append(f"Slide {idx} title fragment missing from exported PDF text")
        report["page_checks"].append(
            {
                "page": idx,
                "pdf_char_count": len(ptxt.strip()),
                "title_survived": title_ok,
                "issues": page_issue,
            }
        )
        report["issues"].extend(page_issue)

    # Check if expected images disappeared during export
    pdfimages = shutil.which("pdfimages")
    if expected_images > 0 and pdfimages:
        rc_im, out_im, _ = _run([pdfimages, "-list", str(pdf_path)], timeout=30)
        if rc_im == 0:
            im_rows = [ln for ln in out_im.splitlines()[2:] if ln.strip()]
            report["pdf_image_count"] = len(im_rows)
            if len(im_rows) == 0:
                report["issues"].append(
                    f"pptx contains {expected_images} embedded image(s), but pdfimages -list found 0 in PDF"
                )

    report["status"] = "ok" if (not report["issues"] and len(rendered_pngs) == expected_pages) else "partial"
    (rev_dir / "render_report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    return report


def _normalize_fig_tag(raw: str) -> str:
    s = raw.strip().lower()
    s = re.sub(r"^figures?\.", "fig", s)
    s = re.sub(r"^figures?", "fig", s)
    s = re.sub(r"^fig\.", "fig", s)
    s = re.sub(r"^图", "fig", s)
    s = re.sub(r"^tab\.", "table", s)
    s = re.sub(r"^表", "table", s)
    return re.sub(r"\s+", "", s)


def _load_source_corpus(sources_dir: Optional[Path], ledger_path: Optional[Path]) -> Tuple[str, Set[str], Dict[int, str]]:
    chunks: List[str] = []
    allowed_derived: Set[str] = set()
    pages_map: Dict[int, str] = {}
    if ledger_path and ledger_path.exists():
        raw = ledger_path.read_text(encoding="utf-8", errors="replace")
        chunks.append(raw)
        try:
            ldata = json.loads(raw)
            for item in ldata.get("derived_calculations", []) or []:
                for v in (item.get("result"), item.get("rounded")):
                    if v is not None:
                        allowed_derived.add(str(v).strip())
        except Exception:
            pass
    if sources_dir and sources_dir.exists():
        for ext in ("*.txt", "*.md", "*.json", "*.csv", "*.tsv", "*.tex"):
            for f in sorted(sources_dir.rglob(ext)):
                if f.stat().st_size <= 5 * 1024 * 1024:
                    txt = f.read_text(encoding="utf-8", errors="replace")
                    chunks.append(txt)
                    if "=== PAGE " in txt:
                        parts = re.split(r"=== PAGE (\d+) ===", txt)
                        for pi in range(1, len(parts), 2):
                            pno = int(parts[pi])
                            pages_map[pno] = pages_map.get(pno, "") + "\n" + parts[pi + 1]
    return ("\n".join(chunks), allowed_derived, pages_map)


CITED_PAGE_RE = re.compile(r"(?:\bp\.?\s*|page\s*|第\s*)(\d+)(?:\s*[-–]\s*(\d+))?", re.IGNORECASE)


def _extract_cited_pages(sources: Sequence[Any]) -> Set[int]:
    pages: Set[int] = set()
    for src in sources or []:
        s = str(src)
        for m in CITED_PAGE_RE.finditer(s):
            p1 = int(m.group(1))
            p2 = int(m.group(2)) if m.group(2) else p1
            for pno in range(min(p1, p2), min(max(p1, p2), min(p1, p2) + 8) + 1):
                pages.add(pno)
    return pages


def audit_revision(
    rev_dir: str | Path,
    case_json: Optional[str | Path] = None,
    result_json: Optional[str | Path] = None,
    sources_dir: Optional[str | Path] = None,
    ledger_json: Optional[str | Path] = None,
    deck_name: str = "deck.pptx",
) -> Dict[str, Any]:
    """Run structural, visual-geometry, numeric/citation fact, blast-radius, and contract audits."""
    rev_dir = Path(rev_dir).resolve()
    deck_path = rev_dir / deck_name
    if not deck_path.exists():
        raise FileNotFoundError(f"Deck not found: {deck_path}")

    deck_info = inspect_pptx(deck_path)
    ev_path = rev_dir / "evidence_map.json"
    ev_data = json.loads(ev_path.read_text(encoding="utf-8")) if ev_path.exists() else {}
    diff_path = rev_dir / "diff_from_prev.json"
    diff_data = json.loads(diff_path.read_text(encoding="utf-8")) if diff_path.exists() else None
    render_path = rev_dir / "render_report.json"
    render_data = json.loads(render_path.read_text(encoding="utf-8")) if render_path.exists() else None

    errors: List[Dict[str, Any]] = []
    warnings: List[Dict[str, Any]] = []

    # 1) Inherit flags from evidence_map
    for fl in ev_data.get("global_flags", []):
        bucket = errors if fl.get("severity") == "error" else warnings
        bucket.append({"scope": "global", **fl})

    ev_slides_by_idx = {s.get("index"): s for s in ev_data.get("slides", [])}

    # 2) Load source corpus for numeric verification (normalizing Lancet middle-dot decimals & Unicode math signs)
    corpus_text, derived_nums, corpus_pages = _load_source_corpus(
        Path(sources_dir).resolve() if sources_dir else None,
        Path(ledger_json).resolve() if ledger_json else None,
    )
    corpus_nums: Set[str] = set()
    corpus_canon: Set[str] = set()
    corpus_pct_canon: Set[str] = set()
    corpus_pval_canon: Set[str] = set()
    if corpus_text:
        for tok in _extract_atomic_numbers(corpus_text, include_single_digits=True):
            corpus_nums.add(tok)
            c = _canonical_decimal(tok)
            if c is not None:
                corpus_canon.add(c)
        for ptok in _extract_percentage_tokens(corpus_text):
            c = _canonical_decimal(ptok)
            if c is not None:
                corpus_pct_canon.add(c)
        for pv in _extract_pvalues(corpus_text):
            c = _canonical_decimal(pv)
            if c is not None:
                corpus_pval_canon.add(c)
                corpus_canon.add(c)
        corpus_canon.update(_extract_sci_notation_values(corpus_text))
    derived_canon: Set[str] = set()
    for dtok in derived_nums:
        for sub_tok in _extract_atomic_numbers(dtok, include_single_digits=True):
            c = _canonical_decimal(sub_tok)
            if c is not None:
                derived_canon.add(c)

    # Pre-collect deck-wide backed figure/table references so valid cross-slide references do not false-alarm
    deck_backed_refs: Set[str] = set()
    for ev_item in ev_data.get("slides", []):
        blob = " ".join(
            [str(v.get("caption", "")) + " " + str(v.get("source", "")) for v in ev_item.get("visuals", [])]
            + [str(src) for src in ev_item.get("sources", [])]
        )
        for m in FIG_REF_RE.finditer(blob):
            deck_backed_refs.add(_normalize_fig_tag(m.group(0)))

    slide_audits: List[Dict[str, Any]] = []
    for slide in deck_info["slides"]:
        idx = slide["index"]
        ev_s = ev_slides_by_idx.get(idx, {})
        for fl in ev_s.get("flags", []):
            bucket = errors if fl.get("severity") == "error" else warnings
            bucket.append({"scope": f"slide_{idx}", **fl})

        # 2a) Table & text WCAG contrast audit (blocks unreadable dark/light table contrast <4.5:1)
        slide_bg_hex = slide.get("bg_hex") or "FFFFFF"
        for t_idx, tbl in enumerate(slide.get("tables", []), start=1):
            low_cells = tbl.get("low_contrast_cells") or []
            if low_cells:
                worst = min(low_cells, key=lambda c: c.get("contrast", 99.0))
                errors.append(
                    {
                        "scope": f"slide_{idx}",
                        "code": "low_table_contrast",
                        "detail": (
                            f"Slide {idx} Table {t_idx} has {len(low_cells)} cell(s) below WCAG 4.5:1 "
                            f"(worst: row {worst['row']} col {worst['col']} #{worst['text_hex']} on #{worst['bg_hex']} = {worst['contrast']}:1)."
                        ),
                    }
                )
        for sh in slide.get("shapes", []):
            if not sh.get("paragraphs"):
                continue
            eff_bg = sh.get("fill_hex") or slide_bg_hex
            max_fs = max(sh.get("font_sizes_pt") or [18.0])
            threshold = 3.0 if (sh.get("ph_type") in ("title", "ctrTitle") or max_fs >= 22.0) else 4.5
            for fg in sh.get("text_colors_hex") or []:
                cr = contrast_ratio(fg, eff_bg)
                if cr < threshold:
                    bucket = errors if cr < 3.0 else warnings
                    bucket.append(
                        {
                            "scope": f"slide_{idx}",
                            "code": "low_text_contrast",
                            "detail": f"Slide {idx} shape '{sh.get('name')}' text #{fg} on #{eff_bg} contrast={cr}:1 (<{threshold}:1).",
                        }
                    )
                    break

            # 2b) Caption box multiline overflow audit
            sname_l = (sh.get("name") or "").strip().lower()
            if (sname_l.startswith("caption") or sname_l.startswith("inserted caption")) and sh.get("box_pt"):
                cbox = sh["box_pt"]
                cfs = min(sh.get("font_sizes_pt") or [12.0])
                est_ch = estimate_paragraphs_height_pt(
                    sh["paragraphs"], cbox[2], cfs, line_spacing=1.20, space_after_pt=0.0, bullet_indent_pt=0.0
                )
                if est_ch > cbox[3] * 1.12:
                    warnings.append(
                        {
                            "scope": f"slide_{idx}",
                            "code": "caption_overflow",
                            "detail": f"Slide {idx} '{sh.get('name')}' estimated height {est_ch}pt exceeds box height {cbox[3]}pt at {cfs}pt.",
                        }
                    )

        all_slide_text = "\n".join(
            [slide["title"]]
            + slide["body_paragraphs"]
            + [" ".join(" ".join(r) for r in t["data"]) for t in slide["tables"]]
        )
        # Exclude footer page numbers like "3 / 10" from numeric fact audit
        cleaned_text = re.sub(r"\b\d+\s*/\s*\d+\b", " ", all_slide_text)

        # Figure/Table citation consistency check (allows cross-slide reference to figures formally backed elsewhere in deck)
        text_refs = sorted({_normalize_fig_tag(m.group(0)) for m in FIG_REF_RE.finditer(all_slide_text)})
        cap_and_src_blob = " ".join(
            [str(v.get("caption", "")) + " " + str(v.get("source", "")) for v in ev_s.get("visuals", [])]
            + [str(src) for src in ev_s.get("sources", [])]
        )
        backed_refs = sorted({_normalize_fig_tag(m.group(0)) for m in FIG_REF_RE.finditer(cap_and_src_blob)})
        cross_slide_refs = [r for r in text_refs if (r not in backed_refs and r in deck_backed_refs)]
        unbacked_refs = [r for r in text_refs if (r not in backed_refs and r not in deck_backed_refs)]
        if unbacked_refs and ev_s:
            warnings.append(
                {
                    "scope": f"slide_{idx}",
                    "code": "unbacked_figure_or_table_ref",
                    "detail": f"Slide {idx} references {unbacked_refs} not matched in slide visual captions/sources ({backed_refs}).",
                }
            )

        # Numeric traceability check against source corpus (including 2-digit %, p-values, scientific notation, and Lancet middle-dot decimals)
        unverified_nums: List[str] = []
        unverified_critical: List[str] = []
        page_mismatched_critical: List[str] = []
        if corpus_nums:
            # Build optional page-scoped corpus (+/- 1 page tolerance for printed vs physical page offset)
            cited_pages = _extract_cited_pages(ev_s.get("sources") or []) if corpus_pages else set()
            cited_window_text = ""
            if cited_pages and corpus_pages:
                window_ids = {p + off for p in cited_pages for off in (-1, 0, 1) if (p + off) in corpus_pages}
                cited_window_text = "\n".join(corpus_pages[p] for p in sorted(window_ids))
            cited_pct_canon: Set[str] = set()
            cited_pval_canon: Set[str] = set()
            if cited_window_text:
                for ptok in _extract_percentage_tokens(cited_window_text):
                    c = _canonical_decimal(ptok)
                    if c is not None:
                        cited_pct_canon.add(c)
                for pv in _extract_pvalues(cited_window_text):
                    c = _canonical_decimal(pv)
                    if c is not None:
                        cited_pval_canon.add(c)
                for tok in _extract_atomic_numbers(cited_window_text, include_single_digits=True):
                    c = _canonical_decimal(tok)
                    if c is not None:
                        cited_pval_canon.add(c)

            # 1) Critical percentage tokens (never skip 1-digit / 2-digit percentages like 19% -> 18%)
            for ptok in sorted(_extract_percentage_tokens(cleaned_text)):
                c = _canonical_decimal(ptok)
                if c is None:
                    continue
                if c not in corpus_pct_canon and c not in derived_canon:
                    unverified_critical.append(f"{ptok}%")
                    if ptok not in unverified_nums:
                        unverified_nums.append(ptok)
                elif cited_window_text and c not in cited_pct_canon and c not in derived_canon:
                    page_mismatched_critical.append(f"{ptok}%")

            # 2) Critical p-value tokens (e.g. p=0.0012 -> p=0.0045)
            for pv in sorted(_extract_pvalues(cleaned_text)):
                c = _canonical_decimal(pv)
                if c is None:
                    continue
                if c not in corpus_pval_canon and c not in corpus_canon and c not in derived_canon:
                    unverified_critical.append(f"p={pv}")
                    if pv not in unverified_nums:
                        unverified_nums.append(pv)
                elif cited_window_text and c not in cited_pval_canon and c not in derived_canon:
                    page_mismatched_critical.append(f"p={pv}")

            # 3) Scientific notation values
            for sv in sorted(_extract_sci_notation_values(cleaned_text)):
                if sv not in corpus_canon and sv not in derived_canon:
                    unverified_critical.append(sv)
                    if sv not in unverified_nums:
                        unverified_nums.append(sv)

            # 4) General decimal / >=3-digit numeric tokens
            slide_nums = sorted(_extract_atomic_numbers(cleaned_text, include_single_digits=False))
            for tok in slide_nums:
                c = _canonical_decimal(tok)
                if tok in corpus_nums or tok in derived_nums or (c is not None and (c in corpus_canon or c in derived_canon)):
                    continue
                if "." in tok or len(tok) >= 3:
                    if tok not in unverified_nums:
                        unverified_nums.append(tok)

            if unverified_critical:
                errors.append(
                    {
                        "scope": f"slide_{idx}",
                        "code": "unverified_critical_metrics",
                        "detail": f"Slide {idx} contains unverified percentage/p-value/scientific metric(s) not backed by source corpus or derived_calculations: {sorted(set(unverified_critical))}",
                    }
                )
            if page_mismatched_critical:
                errors.append(
                    {
                        "scope": f"slide_{idx}",
                        "code": "metric_not_on_cited_page",
                        "detail": f"Slide {idx} cites page(s) {sorted(cited_pages)}, but critical metric(s) {sorted(set(page_mismatched_critical))} do not appear on those page(s) (±1 window) or in derived_calculations.",
                    }
                )
            if unverified_nums:
                warnings.append(
                    {
                        "scope": f"slide_{idx}",
                        "code": "unverified_numeric_tokens",
                        "detail": f"Slide {idx} contains numbers not found verbatim in source corpus or derived_calculations: {unverified_nums}",
                    }
                )

        if not slide["notes"].strip():
            warnings.append(
                {
                    "scope": f"slide_{idx}",
                    "code": "missing_speaker_notes",
                    "detail": f"Slide {idx} has empty speaker notes.",
                }
            )

        slide_audits.append(
            {
                "index": idx,
                "title": slide["title"],
                "figure_table_refs": text_refs,
                "backed_refs": backed_refs,
                "cross_slide_refs": cross_slide_refs,
                "unbacked_refs": unbacked_refs,
                "unverified_numbers": unverified_nums,
                "unverified_critical_metrics": sorted(set(unverified_critical) | set(page_mismatched_critical)),
                "has_notes": bool(slide["notes"].strip()),
                "has_sources": bool(ev_s.get("sources")),
            }
        )

    # 3) Blast-radius check on edited revisions
    if diff_data:
        if not diff_data.get("masters_layouts_themes_preserved", True):
            errors.append(
                {"scope": "blast_radius", "code": "master_modified", "detail": "Master/layout/theme XML changed during localized edit."}
            )
        if not diff_data.get("untouched_slides_preserved", True):
            errors.append(
                {
                    "scope": "blast_radius",
                    "code": "untouched_slide_modified",
                    "detail": f"Unexpected slides modified: {diff_data.get('unexpected_modified_slide_paths')}",
                }
            )
        if diff_data.get("terminology_violations"):
            errors.append(
                {
                    "scope": "blast_radius",
                    "code": "terminology_violation",
                    "detail": str(diff_data["terminology_violations"]),
                }
            )

    # 4) Render report audit
    if render_data:
        if render_data.get("status") == "failed":
            errors.append({"scope": "render", "code": "render_failed", "detail": str(render_data.get("issues"))})
        elif render_data.get("status") in ("unavailable", "partial"):
            warnings.append({"scope": "render", "code": f"render_{render_data.get('status')}", "detail": str(render_data.get("issues"))})
        for fc in render_data.get("font_preflight", {}).get("checks", []):
            if fc.get("substituted"):
                warnings.append(
                    {
                        "scope": "fonts",
                        "code": "font_substituted",
                        "detail": f"Requested '{fc['requested']}' resolved to '{fc.get('matched_family', 'unknown')}'",
                    }
                )
    else:
        warnings.append({"scope": "render", "code": "render_not_run", "detail": "render_report.json not found in revision directory."})

    # 5) Output contract audit against /input/case.json and result.json
    contract_audit: Optional[Dict[str, Any]] = None
    if result_json and Path(result_json).exists():
        result_path_obj = Path(result_json).resolve()
        rdata = json.loads(result_path_obj.read_text(encoding="utf-8"))
        c_errors: List[str] = []
        missing_fields: List[str] = []
        extra_keys: List[str] = []
        missing_deliverables: List[str] = []

        meta_contract_keys = {
            "required_fields",
            "required",
            "required_keys",
            "allowed_top_level_keys",
            "additionalProperties",
            "properties",
            "status_enum",
            "allowed_statuses",
            "description",
            "format",
            "notes",
            "expected_files",
            "deliverable_paths",
            "output_filename",
            "schema_version",
            "type",
            "title",
        }

        if case_json and Path(case_json).exists():
            cdata = json.loads(Path(case_json).read_text(encoding="utf-8"))
            expected_cid = cdata.get("case_id") or cdata.get("id")
            if expected_cid and rdata.get("case_id") != expected_cid:
                c_errors.append(f"case_id mismatch: expected '{expected_cid}', got '{rdata.get('case_id')}'")

            oc = cdata.get("output_contract")
            if isinstance(oc, dict):
                # 5a) Required fields extraction (supports required_fields / required / required_keys / flat map)
                if isinstance(oc.get("required_fields"), list):
                    req_fields = [str(k) for k in oc["required_fields"]]
                elif isinstance(oc.get("required"), list):
                    req_fields = [str(k) for k in oc["required"]]
                elif isinstance(oc.get("required_keys"), list):
                    req_fields = [str(k) for k in oc["required_keys"]]
                else:
                    req_fields = [k for k in oc.keys() if k not in meta_contract_keys]

                for k in req_fields:
                    if k in meta_contract_keys:
                        continue
                    val = rdata.get(k)
                    is_empty = (k not in rdata) or (val is None) or (val == "") or (isinstance(val, list) and len(val) == 0 and k not in ("warnings", "omissions"))
                    if is_empty:
                        missing_fields.append(k)
                        c_errors.append(f"Missing or empty output_contract field: '{k}'")

                # 5b) Strict allowed_top_level_keys / additionalProperties: false check
                allowed_top: Optional[Set[str]] = None
                if isinstance(oc.get("allowed_top_level_keys"), list):
                    allowed_top = {str(k) for k in oc["allowed_top_level_keys"]}
                elif oc.get("additionalProperties") is False:
                    if isinstance(oc.get("properties"), dict):
                        allowed_top = set(oc["properties"].keys())
                    else:
                        allowed_top = set(req_fields) | {"case_id"}
                if allowed_top is not None:
                    extra_keys = sorted(k for k in rdata.keys() if k not in allowed_top)
                    if extra_keys:
                        c_errors.append(f"Extra top-level key(s) forbidden by output_contract: {extra_keys}")

                # 5c) status_enum / allowed_statuses / JSON Schema enum check
                status_enum = None
                if isinstance(oc.get("status_enum"), list):
                    status_enum = [str(x) for x in oc["status_enum"]]
                elif isinstance(oc.get("allowed_statuses"), list):
                    status_enum = [str(x) for x in oc["allowed_statuses"]]
                elif isinstance(oc.get("properties"), dict) and isinstance(oc["properties"].get("status"), dict) and isinstance(oc["properties"]["status"].get("enum"), list):
                    status_enum = [str(x) for x in oc["properties"]["status"]["enum"]]
                elif isinstance(oc.get("status"), dict) and isinstance(oc["status"].get("enum"), list):
                    status_enum = [str(x) for x in oc["status"]["enum"]]
                if status_enum is not None and "status" in rdata and rdata["status"] is not None:
                    if str(rdata["status"]) not in status_enum:
                        c_errors.append(f"Invalid status '{rdata['status']}' (allowed: {status_enum})")

                # 5d) Basic type check for declared field types
                type_specs: Dict[str, str] = {}
                if isinstance(oc.get("properties"), dict):
                    for pk, pv in oc["properties"].items():
                        if isinstance(pv, dict) and isinstance(pv.get("type"), str):
                            type_specs[pk] = pv["type"].lower()
                for fk, fv in oc.items():
                    if fk not in meta_contract_keys and isinstance(fv, str):
                        type_specs[fk] = fv.lower()
                for fk, expected_t in type_specs.items():
                    if fk not in rdata or rdata[fk] is None:
                        continue
                    v = rdata[fk]
                    ok_t = True
                    if expected_t in ("string", "str"):
                        ok_t = isinstance(v, str)
                    elif expected_t in ("list", "array"):
                        ok_t = isinstance(v, list)
                    elif expected_t in ("dict", "object"):
                        ok_t = isinstance(v, dict)
                    elif expected_t in ("bool", "boolean"):
                        ok_t = isinstance(v, bool)
                    elif expected_t in ("int", "integer"):
                        ok_t = isinstance(v, int) and not isinstance(v, bool)
                    elif expected_t in ("number", "float"):
                        ok_t = isinstance(v, (int, float)) and not isinstance(v, bool)
                    if not ok_t:
                        c_errors.append(f"Type mismatch for field '{fk}': expected {expected_t}, got {type(v).__name__}")

        # 5e) Verify declared deliverable files actually exist on disk and are non-empty
        path_ext_rx = re.compile(r"\.(?:pptx|potx|pdf|png|jpe?g|svg|json|md|txt|csv|tsv|docx|ya?ml)$", re.IGNORECASE)

        def _looks_like_path(s: str, force: bool = False) -> bool:
            if force:
                return True
            return ("/" in s) or ("\\" in s) or bool(path_ext_rx.search(s))

        def _collect_paths(val: Any, force: bool = False) -> List[str]:
            out_p: List[str] = []
            if isinstance(val, str) and val.strip():
                sv = val.strip()
                if _looks_like_path(sv, force=force):
                    out_p.append(sv)
            elif isinstance(val, list):
                for item in val:
                    out_p.extend(_collect_paths(item, force=force))
            elif isinstance(val, dict):
                for dk, item in val.items():
                    if str(dk).lower() in ("status", "render_status", "note", "notes", "summary", "reason"):
                        continue
                    out_p.extend(_collect_paths(item, force=force))
            return out_p

        candidate_paths: List[str] = []
        if "deliverables" in rdata and rdata["deliverables"]:
            candidate_paths.extend(_collect_paths(rdata["deliverables"], force=False))
        for k, v in rdata.items():
            if k.endswith("_path") or k.endswith("_file"):
                candidate_paths.extend(_collect_paths(v, force=True))
        for raw_p in candidate_paths:
            p_obj = Path(raw_p)
            if not p_obj.is_absolute():
                p_obj = (result_path_obj.parent / p_obj).resolve()
            if not p_obj.exists() or (p_obj.is_file() and p_obj.stat().st_size == 0):
                missing_deliverables.append(raw_p)
                c_errors.append(f"Declared deliverable file missing or empty: '{raw_p}'")

        for err_msg in c_errors:
            errors.append({"scope": "output_contract", "code": "contract_violation", "detail": err_msg})
        contract_audit = {
            "checked": True,
            "errors": c_errors,
            "missing_fields": missing_fields,
            "extra_top_level_keys": extra_keys,
            "missing_deliverable_files": missing_deliverables,
        }

    status = "fail" if errors else ("pass_with_warnings" if warnings else "pass")
    audit = {
        "status": status,
        "timestamp_utc": _utc_now(),
        "deck_path": str(deck_path),
        "deck_sha256": deck_info["sha256"],
        "slide_count": len(deck_info["slides"]),
        "error_count": len(errors),
        "warning_count": len(warnings),
        "errors": errors,
        "warnings": warnings,
        "slides": slide_audits,
        "contract_audit": contract_audit,
    }
    (rev_dir / "audit_report.json").write_text(json.dumps(audit, ensure_ascii=False, indent=2), encoding="utf-8")
    return audit


def compare_decks(pptx_a: str | Path, pptx_b: str | Path) -> Dict[str, Any]:
    """Compare two PPTX files slide-by-slide and part-by-part."""
    ia = inspect_pptx(pptx_a)
    ib = inspect_pptx(pptx_b)
    mlt_same = (
        ia["part_hashes"]["masters"] == ib["part_hashes"]["masters"]
        and ia["part_hashes"]["layouts"] == ib["part_hashes"]["layouts"]
        and ia["part_hashes"]["themes"] == ib["part_hashes"]["themes"]
    )
    sa_by_idx = {s["index"]: s for s in ia["slides"]}
    sb_by_idx = {s["index"]: s for s in ib["slides"]}
    max_n = max(len(ia["slides"]), len(ib["slides"]))
    diffs: List[Dict[str, Any]] = []
    for i in range(1, max_n + 1):
        a = sa_by_idx.get(i)
        b = sb_by_idx.get(i)
        if a is None:
            diffs.append({"slide": i, "status": "added", "title_after": b["title"]})
        elif b is None:
            diffs.append({"slide": i, "status": "removed", "title_before": a["title"]})
        elif a["sha256"] == b["sha256"] and a["notes_sha256"] == b["notes_sha256"]:
            diffs.append({"slide": i, "status": "unchanged"})
        else:
            la = _slide_diff_lines(a)
            lb = _slide_diff_lines(b)
            diffs.append(
                {
                    "slide": i,
                    "status": "modified",
                    "xml_changed": a["sha256"] != b["sha256"],
                    "notes_changed": a["notes_sha256"] != b["notes_sha256"],
                    "text_diff": list(difflib.unified_diff(la, lb, fromfile="a", tofile="b", lineterm="")),
                    "notes_diff": list(
                        difflib.unified_diff(a["notes"].splitlines(), b["notes"].splitlines(), fromfile="a_notes", tofile="b_notes", lineterm="")
                    ),
                }
            )
    return {
        "deck_a": str(Path(pptx_a).resolve()),
        "deck_a_sha256": ia["sha256"],
        "deck_b": str(Path(pptx_b).resolve()),
        "deck_b_sha256": ib["sha256"],
        "slide_count_a": len(ia["slides"]),
        "slide_count_b": len(ib["slides"]),
        "masters_layouts_themes_identical": mlt_same,
        "slides": diffs,
    }


def record_revision(
    work_root: str | Path,
    rev_id: str,
    rev_dir: str | Path,
    mode: str,
    summary: str = "",
    parent_rev: Optional[str] = None,
) -> Dict[str, Any]:
    """Append or update an immutable revision record in work_root/versions.json."""
    work_root = Path(work_root).resolve()
    rev_dir = Path(rev_dir).resolve()
    vpath = work_root / "versions.json"
    ledger = json.loads(vpath.read_text(encoding="utf-8")) if vpath.exists() else {"revisions": [], "deliverable_rev": None}

    deck_p = rev_dir / "deck.pptx"
    dinfo = inspect_pptx(deck_p) if deck_p.exists() else None
    r_rep = json.loads((rev_dir / "render_report.json").read_text(encoding="utf-8")) if (rev_dir / "render_report.json").exists() else {}
    a_rep = json.loads((rev_dir / "audit_report.json").read_text(encoding="utf-8")) if (rev_dir / "audit_report.json").exists() else {}

    entry = {
        "rev_id": rev_id,
        "rev_dir": str(rev_dir),
        "parent_rev": parent_rev,
        "mode": mode,
        "summary": summary,
        "timestamp_utc": _utc_now(),
        "deck_sha256": dinfo["sha256"] if dinfo else None,
        "slide_count": len(dinfo["slides"]) if dinfo else 0,
        "render_status": r_rep.get("status", "not_run"),
        "audit_status": a_rep.get("status", "not_run"),
    }
    ledger["revisions"] = [r for r in ledger["revisions"] if r.get("rev_id") != rev_id]
    ledger["revisions"].append(entry)
    vpath.write_text(json.dumps(ledger, ensure_ascii=False, indent=2), encoding="utf-8")
    return ledger


def rollback_revision(
    work_root: str | Path,
    target_rev_id: str,
    new_rev_id: str,
    reason: str = "",
) -> Dict[str, Any]:
    """Non-destructive rollback: materialize target_rev_id cleanly as new_rev_id with full audit trail."""
    work_root = Path(work_root).resolve()
    vpath = work_root / "versions.json"
    if not vpath.exists():
        raise FileNotFoundError(f"versions.json not found under {work_root}")
    ledger = json.loads(vpath.read_text(encoding="utf-8"))
    target = next((r for r in ledger["revisions"] if r["rev_id"] == target_rev_id), None)
    if target is None:
        raise ValueError(f"Revision '{target_rev_id}' not found in versions.json")
    src_dir = Path(target["rev_dir"])
    dst_dir = work_root / new_rev_id
    if dst_dir.exists():
        shutil.rmtree(dst_dir)
    shutil.copytree(src_dir, dst_dir)

    rb_meta = {
        "mode": "rollback",
        "rolled_back_to": target_rev_id,
        "restored_deck_sha256": target.get("deck_sha256"),
        "reason": reason,
        "timestamp_utc": _utc_now(),
    }
    (dst_dir / "rollback_record.json").write_text(json.dumps(rb_meta, ensure_ascii=False, indent=2), encoding="utf-8")
    return record_revision(
        work_root,
        new_rev_id,
        dst_dir,
        mode="rollback",
        summary=f"Rollback to {target_rev_id}: {reason}".strip(": "),
        parent_rev=target_rev_id,
    )


def promote_revision(
    work_root: str | Path,
    rev_id: str,
    output_dir: str | Path,
    deck_filename: str = "deck.pptx",
    pdf_filename: str = "deck.pdf",
) -> Dict[str, Any]:
    """Promote a single verified revision atomically into output_dir, keeping all artifacts round-consistent."""
    work_root = Path(work_root).resolve()
    output_dir = Path(output_dir).resolve()
    output_dir.mkdir(parents=True, exist_ok=True)
    vpath = work_root / "versions.json"
    ledger = json.loads(vpath.read_text(encoding="utf-8")) if vpath.exists() else {"revisions": [], "deliverable_rev": None}

    rev_entry = next((r for r in ledger["revisions"] if r["rev_id"] == rev_id), None)
    rev_dir = Path(rev_entry["rev_dir"]) if rev_entry else (work_root / rev_id)
    if not (rev_dir / "deck.pptx").exists():
        raise FileNotFoundError(f"Revision deck not found: {rev_dir / 'deck.pptx'}")

    # Clean stale previews from previous rounds so output_dir strictly reflects ONE consistent revision
    for old_prev in output_dir.glob("preview-*.png"):
        old_prev.unlink(missing_ok=True)

    copied: Dict[str, str] = {}
    shutil.copy2(rev_dir / "deck.pptx", output_dir / deck_filename)
    copied["deck"] = str(output_dir / deck_filename)

    if (rev_dir / "deck.pdf").exists():
        shutil.copy2(rev_dir / "deck.pdf", output_dir / pdf_filename)
        copied["pdf"] = str(output_dir / pdf_filename)

    previews: List[str] = []
    for p in sorted(rev_dir.glob("preview-*.png")):
        dst = output_dir / p.name
        shutil.copy2(p, dst)
        previews.append(str(dst))
    if previews:
        copied["previews"] = previews  # type: ignore[assignment]

    for sidecar in (
        "speaker_notes.md",
        "evidence_map.json",
        "render_report.json",
        "diff_from_prev.json",
        "audit_report.json",
        "replay_manifest.json",
        "rollback_record.json",
    ):
        sp = rev_dir / sidecar
        if sp.exists():
            shutil.copy2(sp, output_dir / sidecar)
            copied[sidecar] = str(output_dir / sidecar)

    ledger["deliverable_rev"] = rev_id
    ledger["promoted_at_utc"] = _utc_now()
    ledger["output_dir"] = str(output_dir)
    if vpath.exists():
        vpath.write_text(json.dumps(ledger, ensure_ascii=False, indent=2), encoding="utf-8")
    (output_dir / "versions.json").write_text(json.dumps(ledger, ensure_ascii=False, indent=2), encoding="utf-8")
    copied["versions.json"] = str(output_dir / "versions.json")

    return {
        "status": "promoted",
        "deliverable_rev": rev_id,
        "deck_sha256": sha256_file(output_dir / deck_filename),
        "files": copied,
    }
