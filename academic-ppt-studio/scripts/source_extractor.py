#!/usr/bin/env python3
"""Extract inspectable text, tables, figure/table mentions, and cropped figures from academic sources.

Pure-stdlib support for DOCX, CSV, TSV, JSON, TXT, MD, TEX, PPTX/POTX.
Opportunistically uses pdftotext/pdfinfo/pdftoppm/pdfimages/tesseract and PyMuPDF (fitz)
for PDF text extraction, OCR flagging, and high-DPI original figure cropping.
"""

from __future__ import annotations

import csv
import json
import os
import re
import shutil
import subprocess
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

from ooxml_core import import_pymupdf, inspect_pptx, read_image_dimensions, read_image_file_dimensions, sha256_file

W_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"

CAPTION_RE = re.compile(
    r"(?:^|\n)\s*((?:Fig(?:ure)?\.?|Table|Supplementary\s+(?:Fig(?:ure)?|Table)|图|表)\s*[S]?\d+[A-Za-z]?(?:\s*[:.：\-—]\s*[^\n]{0,200})?)",
    re.IGNORECASE,
)


def _run(cmd: List[str], timeout: int = 120) -> Tuple[int, str, str]:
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


def _read_text_with_fallback(path: Path) -> str:
    for enc in ("utf-8", "utf-8-sig", "gb18030", "latin-1"):
        try:
            return path.read_text(encoding=enc)
        except UnicodeDecodeError:
            continue
    return path.read_bytes().decode("utf-8", errors="replace")


def extract_docx(docx_path: Path, out_txt: Path) -> Dict[str, Any]:
    """Pure-stdlib DOCX paragraph and table extractor."""
    paragraphs: List[str] = []
    tables: List[List[List[str]]] = []
    with zipfile.ZipFile(docx_path, "r") as zf:
        if "word/document.xml" not in zf.namelist():
            return {"status": "failed", "error": "word/document.xml missing"}
        root = ET.fromstring(zf.read("word/document.xml"))
        body = root.find(f"{{{W_NS}}}body")
        if body is not None:
            for child in body:
                if child.tag == f"{{{W_NS}}}p":
                    texts = [t.text for t in child.findall(f".//{{{W_NS}}}t") if t.text]
                    line = "".join(texts).strip()
                    if line:
                        paragraphs.append(line)
                elif child.tag == f"{{{W_NS}}}tbl":
                    trows: List[List[str]] = []
                    for tr in child.findall(f"{{{W_NS}}}tr"):
                        row: List[str] = []
                        for tc in tr.findall(f"{{{W_NS}}}tc"):
                            cell_t = "".join(t.text for t in tc.findall(f".//{{{W_NS}}}t") if t.text).strip()
                            row.append(cell_t)
                        if any(row):
                            trows.append(row)
                    if trows:
                        tables.append(trows)
                        paragraphs.append("[TABLE]\n" + "\n".join(" | ".join(r) for r in trows))

    joined = "\n\n".join(paragraphs)
    out_txt.parent.mkdir(parents=True, exist_ok=True)
    out_txt.write_text(joined, encoding="utf-8")
    captions = [m.group(1).strip() for m in CAPTION_RE.finditer(joined)]
    return {
        "status": "ok",
        "method": "stdlib-ooxml",
        "text_path": str(out_txt),
        "paragraph_count": len(paragraphs),
        "table_count": len(tables),
        "tables_preview": tables[:5],
        "captions_detected": captions[:40],
    }


def extract_csv_tsv(path: Path, out_json: Path) -> Dict[str, Any]:
    raw = _read_text_with_fallback(path)
    delim = "\t" if path.suffix.lower() == ".tsv" else ","
    reader = csv.reader(raw.splitlines(), delimiter=delim)
    rows = [r for r in reader if any(c.strip() for c in r)]
    headers = rows[0] if rows else []
    data_rows = rows[1:] if len(rows) > 1 else []
    payload = {
        "file": str(path),
        "headers": headers,
        "row_count": len(data_rows),
        "rows": data_rows[:200],
        "truncated": len(data_rows) > 200,
    }
    out_json.parent.mkdir(parents=True, exist_ok=True)
    out_json.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return {
        "status": "ok",
        "method": "stdlib-csv",
        "data_path": str(out_json),
        "headers": headers,
        "row_count": len(data_rows),
    }


def extract_pdf(pdf_path: Path, out_dir: Path, extract_images: bool = False) -> Dict[str, Any]:
    """Extract per-page text, captions, and OCR flags from a PDF using pdftotext or PyMuPDF."""
    out_dir.mkdir(parents=True, exist_ok=True)
    stem = re.sub(r"[^A-Za-z0-9._-]+", "_", pdf_path.stem)
    pages_text: List[str] = []
    method = "none"
    warnings: List[str] = []

    pdftotext = shutil.which("pdftotext")
    if pdftotext:
        txt_tmp = out_dir / f"{stem}_pdftotext.txt"
        rc, _, err = _run([pdftotext, "-layout", str(pdf_path), str(txt_tmp)])
        if rc == 0 and txt_tmp.exists():
            raw = txt_tmp.read_text(encoding="utf-8", errors="replace")
            pages_text = raw.split("\f")
            if pages_text and not pages_text[-1].strip():
                pages_text = pages_text[:-1]
            method = "pdftotext-layout"
        else:
            warnings.append(f"pdftotext failed: {err.strip()}")

    if not pages_text:
        try:
            fitz = import_pymupdf()
            doc = fitz.open(str(pdf_path))
            pages_text = [page.get_text("text") for page in doc]
            doc.close()
            method = "pymupdf"
        except Exception as exc:
            warnings.append(f"pymupdf unavailable: {exc}")

    if not pages_text:
        try:
            import pypdf  # type: ignore
            reader = pypdf.PdfReader(str(pdf_path))
            pages_text = [(p.extract_text() or "") for p in reader.pages]
            method = "pypdf"
        except Exception as exc:
            warnings.append(f"pypdf unavailable: {exc}")

    if not pages_text:
        return {
            "status": "failed",
            "method": "none",
            "error": "No PDF text extractor available (pdftotext / fitz / pypdf all missing).",
            "warnings": warnings,
        }

    # Write page-indexed text file so Agent can cite exact physical page numbers
    out_txt = out_dir / f"{stem}_pages.txt"
    formatted: List[str] = []
    low_text_pages: List[int] = []
    captions: List[Dict[str, Any]] = []
    for pno, ptxt in enumerate(pages_text, start=1):
        stripped = ptxt.strip()
        if len(stripped) < 40:
            low_text_pages.append(pno)
        formatted.append(f"=== PAGE {pno} ===\n{ptxt}")
        for m in CAPTION_RE.finditer(ptxt):
            captions.append({"page": pno, "caption": " ".join(m.group(1).split())})
    out_txt.write_text("\n\n".join(formatted), encoding="utf-8")

    # Optional OCR on near-empty scanned pages when tesseract + pdftoppm exist
    ocr_pages: List[int] = []
    if low_text_pages and shutil.which("tesseract") and shutil.which("pdftoppm"):
        ocr_dir = out_dir / f"{stem}_ocr"
        ocr_dir.mkdir(parents=True, exist_ok=True)
        for pno in low_text_pages[:6]:
            prefix = ocr_dir / f"p{pno}"
            rc1, _, _ = _run(["pdftoppm", "-png", "-r", "220", "-f", str(pno), "-l", str(pno), str(pdf_path), str(prefix)])
            imgs = sorted(ocr_dir.glob(f"p{pno}*.png"))
            if rc1 == 0 and imgs:
                rc2, ocr_out, _ = _run(["tesseract", str(imgs[0]), "stdout", "-l", "eng+chi_sim"])
                if rc2 != 0:
                    rc2, ocr_out, _ = _run(["tesseract", str(imgs[0]), "stdout"])
                if rc2 == 0 and ocr_out.strip():
                    (ocr_dir / f"page_{pno:03d}_ocr.txt").write_text(ocr_out, encoding="utf-8")
                    ocr_pages.append(pno)

    extracted_figs: List[Dict[str, Any]] = []
    if extract_images:
        fig_dir = out_dir / f"{stem}_images"
        fig_dir.mkdir(parents=True, exist_ok=True)
        pdfimages = shutil.which("pdfimages")
        if pdfimages:
            rc, _, _ = _run([pdfimages, "-png", "-p", str(pdf_path), str(fig_dir / "img")])
            if rc == 0:
                for p in sorted(fig_dir.glob("img*.png")):
                    dims = read_image_file_dimensions(p)
                    if dims and dims[0] >= 120 and dims[1] >= 80:
                        extracted_figs.append(
                            {"path": str(p), "pixels": list(dims), "sha256": sha256_file(p)}
                        )
        # Fallback to PyMuPDF embedded image extraction when pdfimages CLI is absent or yielded none
        if not extracted_figs:
            try:
                fitz = import_pymupdf()
                doc = fitz.open(str(pdf_path))
                seen_xrefs = set()
                for pno, page in enumerate(doc, start=1):
                    for im_idx, info in enumerate(page.get_images(full=True), start=1):
                        xref = info[0]
                        if xref in seen_xrefs:
                            continue
                        seen_xrefs.add(xref)
                        try:
                            base = doc.extract_image(xref)
                        except Exception:
                            continue
                        if not base or not base.get("image"):
                            continue
                        img_bytes = base["image"]
                        w = int(base.get("width") or 0)
                        h = int(base.get("height") or 0)
                        if not (w and h):
                            d = read_image_dimensions(img_bytes)
                            if d:
                                w, h = d
                        if w < 120 or h < 80:
                            continue
                        ext_im = str(base.get("ext") or "png").lower()
                        out_im = fig_dir / f"p{pno:03d}_img{im_idx:02d}_x{xref}.{ext_im}"
                        out_im.write_bytes(img_bytes)
                        extracted_figs.append(
                            {
                                "path": str(out_im),
                                "page": pno,
                                "pixels": [w, h],
                                "sha256": sha256_file(out_im),
                                "method": "pymupdf",
                            }
                        )
                        if len(extracted_figs) >= 40:
                            break
                    if len(extracted_figs) >= 40:
                        break
                doc.close()
            except Exception as exc:
                warnings.append(f"pymupdf image extraction fallback unavailable: {exc}")

    return {
        "status": "ok",
        "method": method,
        "page_count": len(pages_text),
        "text_path": str(out_txt),
        "low_text_pages_needing_ocr": low_text_pages,
        "ocr_completed_pages": ocr_pages,
        "captions_detected": captions[:60],
        "extracted_images": extracted_figs[:40],
        "warnings": warnings,
    }


def crop_pdf_region(
    pdf_path: str | Path,
    page: int,
    out_png: str | Path,
    bbox_norm: Optional[Sequence[float]] = None,
    dpi: int = 300,
) -> Dict[str, Any]:
    """Render a full PDF page or normalized [x0, y0, x1, y1] figure crop at high DPI."""
    pdf_path = Path(pdf_path).resolve()
    out_png = Path(out_png).resolve()
    out_png.parent.mkdir(parents=True, exist_ok=True)

    # Prefer PyMuPDF for exact vector-coordinate cropping
    try:
        fitz = import_pymupdf()
        doc = fitz.open(str(pdf_path))
        if page < 1 or page > len(doc):
            doc.close()
            return {"status": "failed", "error": f"page {page} out of range (1..{len(doc)})"}
        pg = doc[page - 1]
        rect = pg.rect
        if bbox_norm and len(bbox_norm) == 4:
            x0, y0, x1, y1 = [float(v) for v in bbox_norm]
            clip = fitz.Rect(
                rect.x0 + x0 * rect.width,
                rect.y0 + y0 * rect.height,
                rect.x0 + x1 * rect.width,
                rect.y0 + y1 * rect.height,
            )
        else:
            clip = rect
        mat = fitz.Matrix(dpi / 72.0, dpi / 72.0)
        pix = pg.get_pixmap(matrix=mat, clip=clip, alpha=False)
        pix.save(str(out_png))
        w, h = pix.width, pix.height
        doc.close()
        return {
            "status": "ok",
            "method": "pymupdf",
            "pdf": str(pdf_path),
            "page": page,
            "bbox_norm": list(bbox_norm) if bbox_norm else [0, 0, 1, 1],
            "dpi": dpi,
            "out_png": str(out_png),
            "pixels": [w, h],
            "sha256": sha256_file(out_png),
        }
    except Exception:
        pass

    # Fallback: pdftoppm (+ optional PIL crop)
    pdftoppm = shutil.which("pdftoppm")
    if not pdftoppm:
        return {"status": "failed", "error": "Neither PyMuPDF (fitz) nor pdftoppm is installed."}
    tmp_prefix = out_png.parent / f"_crop_tmp_p{page}"
    rc, _, err = _run([pdftoppm, "-png", "-r", str(dpi), "-f", str(page), "-l", str(page), str(pdf_path), str(tmp_prefix)])
    rendered = sorted(out_png.parent.glob(f"_crop_tmp_p{page}*.png"))
    if rc != 0 or not rendered:
        return {"status": "failed", "error": f"pdftoppm failed: {err}"}
    full_img = rendered[0]
    try:
        if bbox_norm and len(bbox_norm) == 4:
            try:
                from PIL import Image  # type: ignore
                im = Image.open(full_img)
                iw, ih = im.size
                x0, y0, x1, y1 = [float(v) for v in bbox_norm]
                cropped = im.crop((int(x0 * iw), int(y0 * ih), int(x1 * iw), int(y1 * ih)))
                cropped.save(out_png)
                dims = list(cropped.size)
                full_img.unlink(missing_ok=True)
            except Exception as exc:
                shutil.move(str(full_img), str(out_png))
                dims = list(read_image_file_dimensions(out_png) or [0, 0])
                return {
                    "status": "partial",
                    "method": "pdftoppm-uncropped",
                    "warning": f"PIL unavailable for crop ({exc}); saved full rendered page instead.",
                    "pdf": str(pdf_path),
                    "page": page,
                    "dpi": dpi,
                    "out_png": str(out_png),
                    "pixels": dims,
                    "sha256": sha256_file(out_png),
                }
        else:
            shutil.move(str(full_img), str(out_png))
            dims = list(read_image_file_dimensions(out_png) or [0, 0])
        return {
            "status": "ok",
            "method": "pdftoppm",
            "pdf": str(pdf_path),
            "page": page,
            "bbox_norm": list(bbox_norm) if bbox_norm else [0, 0, 1, 1],
            "dpi": dpi,
            "out_png": str(out_png),
            "pixels": dims,
            "sha256": sha256_file(out_png),
        }
    finally:
        for leftover in out_png.parent.glob(f"_crop_tmp_p{page}*.png"):
            leftover.unlink(missing_ok=True)


def _local_tag(tag: Any) -> str:
    s = str(tag)
    return s.split("}", 1)[-1] if "}" in s else s


def _itertext_clean(el: Optional[ET.Element]) -> str:
    if el is None:
        return ""
    return " ".join("".join(el.itertext()).split())


def _parse_jats_html_table(tbl_el: ET.Element) -> List[List[str]]:
    rows: List[List[str]] = []
    for tr in tbl_el.iter():
        if _local_tag(tr.tag) != "tr":
            continue
        row: List[str] = []
        for cell in tr:
            lt = _local_tag(cell.tag)
            if lt in ("th", "td"):
                txt = _itertext_clean(cell)
                span = int(cell.attrib.get("colspan", "1") or "1") if str(cell.attrib.get("colspan", "")).isdigit() else 1
                row.append(txt)
                for _ in range(max(0, span - 1)):
                    row.append("")
        if any(c.strip() for c in row):
            rows.append(row)
    return rows


def extract_jats_xml(xml_path: Path, out_dir: Path) -> Dict[str, Any]:
    """Pure-stdlib JATS/PubMed XML extractor: title, abstract, nested sections/list-items, figs, and tables."""
    out_dir.mkdir(parents=True, exist_ok=True)
    stem = re.sub(r"[^A-Za-z0-9._-]+", "_", xml_path.stem)
    try:
        raw = _read_text_with_fallback(xml_path)
        root = ET.fromstring(raw)
    except Exception as exc:
        return {"status": "failed", "method": "stdlib-jats-xml", "error": f"XML parse error: {exc}"}

    blocks: List[str] = []
    captions: List[Dict[str, Any]] = []
    tables_out: List[Dict[str, Any]] = []
    figures_out: List[Dict[str, Any]] = []
    section_count = 0
    paragraph_count = 0

    # Title
    for el in root.iter():
        if _local_tag(el.tag) == "article-title":
            t = _itertext_clean(el)
            if t:
                blocks.append(f"# {t}")
                break

    # Abstract
    for el in root.iter():
        if _local_tag(el.tag) == "abstract":
            abs_paras = [_itertext_clean(p) for p in el.iter() if _local_tag(p.tag) == "p"]
            abs_paras = [p for p in abs_paras if p]
            if abs_paras:
                blocks.append("## Abstract")
                blocks.extend(abs_paras)
                paragraph_count += len(abs_paras)
            break

    fig_seq = 0
    tbl_seq = 0

    def _walk_container(node: ET.Element, depth: int = 2) -> None:
        nonlocal section_count, paragraph_count, fig_seq, tbl_seq
        for child in node:
            lt = _local_tag(child.tag)
            if lt == "sec":
                section_count += 1
                sec_title = ""
                for sub in child:
                    if _local_tag(sub.tag) == "title":
                        sec_title = _itertext_clean(sub)
                        break
                if sec_title:
                    blocks.append(f"{'#' * min(6, depth)} {sec_title}")
                _walk_container(child, depth + 1)
            elif lt == "p":
                txt = _itertext_clean(child)
                if txt:
                    blocks.append(txt)
                    paragraph_count += 1
                # Also inspect inline fig/table-wrap embedded inside <p>
                for sub in child:
                    slt = _local_tag(sub.tag)
                    if slt in ("fig", "table-wrap", "list"):
                        _walk_container(child, depth)
                        break
            elif lt in ("list", "list-item", "boxed-text", "disp-quote", "statement", "def-list", "def-item", "def"):
                _walk_container(child, depth)
            elif lt == "fig":
                fig_seq += 1
                lbl = ""
                cap = ""
                href = ""
                for sub in child:
                    slt = _local_tag(sub.tag)
                    if slt == "label":
                        lbl = _itertext_clean(sub)
                    elif slt == "caption":
                        cap = _itertext_clean(sub)
                    elif slt == "graphic":
                        for ak, av in sub.attrib.items():
                            if ak.endswith("href"):
                                href = av
                lbl = lbl or f"Fig. {fig_seq}"
                full_cap = f"{lbl}: {cap}".strip(": ")
                figures_out.append({"label": lbl, "caption": cap, "href": href})
                captions.append({"kind": "figure", "label": lbl, "caption": full_cap})
                blocks.append(f"[FIGURE] {full_cap}")
            elif lt == "table-wrap":
                tbl_seq += 1
                lbl = ""
                cap = ""
                trows: List[List[str]] = []
                for sub in child:
                    slt = _local_tag(sub.tag)
                    if slt == "label":
                        lbl = _itertext_clean(sub)
                    elif slt == "caption":
                        cap = _itertext_clean(sub)
                for sub in child.iter():
                    if _local_tag(sub.tag) == "table":
                        trows = _parse_jats_html_table(sub)
                        break
                lbl = lbl or f"Table {tbl_seq}"
                full_cap = f"{lbl}: {cap}".strip(": ")
                captions.append({"kind": "table", "label": lbl, "caption": full_cap})
                tables_out.append({"label": lbl, "caption": cap, "rows": len(trows), "cols": len(trows[0]) if trows else 0, "data": trows})
                blocks.append(f"[TABLE] {full_cap}")
                if trows:
                    blocks.append("\n".join(" | ".join(r) for r in trows))

    body_el = next((el for el in root.iter() if _local_tag(el.tag) == "body"), None)
    if body_el is not None:
        _walk_container(body_el, depth=2)
    else:
        _walk_container(root, depth=2)

    # Also capture floating figs/tables in <floats-group> or <back>
    for container_name in ("floats-group", "back"):
        c_el = next((el for el in root.iter() if _local_tag(el.tag) == container_name), None)
        if c_el is not None:
            for sub in c_el.iter():
                slt = _local_tag(sub.tag)
                if slt in ("fig", "table-wrap"):
                    # Avoid duplicating already captured labels
                    lbl = next((_itertext_clean(x) for x in sub if _local_tag(x.tag) == "label"), "")
                    existing_lbls = {f["label"] for f in figures_out} | {t["label"] for t in tables_out}
                    if lbl and lbl in existing_lbls:
                        continue
                    wrap = ET.Element("tmp")
                    wrap.append(sub)
                    _walk_container(wrap, depth=2)

    out_txt = out_dir / f"{stem}.txt"
    out_txt.write_text("\n\n".join(blocks), encoding="utf-8")
    out_tbl = out_dir / f"{stem}_tables.json"
    out_tbl.write_text(json.dumps({"file": str(xml_path), "tables": tables_out, "figures": figures_out}, ensure_ascii=False, indent=2), encoding="utf-8")
    return {
        "status": "ok",
        "method": "stdlib-jats-xml",
        "text_path": str(out_txt),
        "tables_path": str(out_tbl),
        "section_count": section_count,
        "paragraph_count": paragraph_count,
        "figure_count": len(figures_out),
        "table_count": len(tables_out),
        "captions_detected": captions[:60],
    }


def _extract_balanced_brace(text: str, start_idx: int) -> Tuple[str, int]:
    """Extract content inside balanced {...} starting at start_idx ('{')."""
    if start_idx >= len(text) or text[start_idx] != "{":
        return ("", start_idx)
    depth = 0
    buf: List[str] = []
    i = start_idx
    n = len(text)
    while i < n:
        ch = text[i]
        if ch == "\\" and i + 1 < n and text[i + 1] in ("{", "}"):
            buf.append(text[i : i + 2])
            i += 2
            continue
        if ch == "{":
            depth += 1
            if depth > 1:
                buf.append(ch)
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return ("".join(buf), i + 1)
            buf.append(ch)
        else:
            buf.append(ch)
        i += 1
    return ("".join(buf), n)


def _strip_latex_formatting(s: str) -> str:
    s = re.sub(r"\\(?:textbf|textit|emph|textrm|texttt|mathrm|mathbf|underline)\{([^{}]*)\}", r"\1", s)
    s = re.sub(r"\\(?:cite|ref|label|footnote)\{[^}]*\}", "", s)
    s = re.sub(r"\\(?:hline|toprule|midrule|bottomrule|cline\{[^}]*\}|multicolumn\{\d+\}\{[^}]*\}\{([^}]*)\})", r"\1", s)
    s = s.replace("\\%", "%").replace("\\_", "_").replace("\\&", "&")
    return " ".join(s.split())


def extract_tex(tex_path: Path, out_dir: Path) -> Dict[str, Any]:
    """Extract sections, \\caption{}, \\includegraphics{}, and \\begin{tabular} tables from a LaTeX .tex file."""
    out_dir.mkdir(parents=True, exist_ok=True)
    stem = re.sub(r"[^A-Za-z0-9._-]+", "_", tex_path.stem)
    raw = _read_text_with_fallback(tex_path)
    # Strip % comments while keeping \%
    cleaned_lines = [re.sub(r"(?<!\\)%.*$", "", ln) for ln in raw.splitlines()]
    cleaned = "\n".join(cleaned_lines)

    sections: List[str] = []
    for m in re.finditer(r"\\(?:sub)*section\*?\s*\{", cleaned):
        arg, _ = _extract_balanced_brace(cleaned, m.end() - 1)
        sec = _strip_latex_formatting(arg)
        if sec:
            sections.append(sec)

    captions: List[Dict[str, Any]] = []
    for m in re.finditer(r"\\caption(?:\[[^\]]*\])?\s*\{", cleaned):
        arg, _ = _extract_balanced_brace(cleaned, m.end() - 1)
        cap_txt = _strip_latex_formatting(arg)
        if not cap_txt:
            continue
        ctx_before = cleaned[max(0, m.start() - 600) : m.start()]
        env_kind = "table" if ctx_before.rfind("\\begin{table") > ctx_before.rfind("\\begin{figure") else "figure"
        lbl_m = re.search(r"\\label\{([^}]+)\}", cleaned[m.end() : m.end() + 200])
        captions.append({"kind": env_kind, "label": lbl_m.group(1) if lbl_m else "", "caption": cap_txt})

    graphics: List[str] = []
    for m in re.finditer(r"\\includegraphics(?:\[[^\]]*\])?\s*\{([^}]+)\}", cleaned):
        g = m.group(1).strip()
        if g and g not in graphics:
            graphics.append(g)

    tables_out: List[List[List[str]]] = []
    for m in re.finditer(r"\\begin\{tabular\*?\}(?:\{[^}]*\})?(?:\[[^\]]*\])?\{[^}]*\}(.*?)\\end\{tabular\*?\}", cleaned, re.DOTALL):
        body = m.group(1)
        trows: List[List[str]] = []
        for raw_row in re.split(r"\\\\", body):
            row_clean = re.sub(r"\\(?:hline|toprule|midrule|bottomrule|vspace\{[^}]*\}|cline\{[^}]*\})", "", raw_row).strip()
            if not row_clean:
                continue
            cells = [_strip_latex_formatting(c) for c in re.split(r"(?<!\\)&", row_clean)]
            if any(cells):
                trows.append(cells)
        if trows:
            tables_out.append(trows)

    summary_blocks = [f"# LaTeX Source: {tex_path.name}"]
    if sections:
        summary_blocks.append("## Sections\n" + "\n".join(f"- {s}" for s in sections))
    if captions:
        summary_blocks.append("## Captions\n" + "\n".join(f"- [{c['kind']}] {c['caption']}" for c in captions))
    if graphics:
        summary_blocks.append("## Graphics Referenced\n" + "\n".join(f"- {g}" for g in graphics))
    for ti, trows in enumerate(tables_out, start=1):
        summary_blocks.append(f"## Table {ti}\n" + "\n".join(" | ".join(r) for r in trows))
    summary_blocks.append("## Cleaned Source Text\n" + cleaned)

    out_txt = out_dir / f"{stem}.txt"
    out_txt.write_text("\n\n".join(summary_blocks), encoding="utf-8")
    return {
        "status": "ok",
        "kind": "latex",
        "method": "stdlib-latex",
        "text_path": str(out_txt),
        "char_count": len(raw),
        "line_count": len(raw.splitlines()),
        "sections": sections[:40],
        "captions_detected": captions[:60],
        "graphics_referenced": graphics[:60],
        "table_count": len(tables_out),
        "tables_preview": tables_out[:5],
    }


def extract_sources(paths: Sequence[str | Path], out_dir: str | Path, extract_pdf_images: bool = False) -> Dict[str, Any]:
    """Index and extract all input materials (files or directories) into out_dir/source_index.json."""
    out_dir = Path(out_dir).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)

    files: List[Path] = []
    for raw in paths:
        p = Path(raw).resolve()
        if p.is_dir():
            for child in sorted(p.rglob("*")):
                if child.is_file():
                    files.append(child)
        elif p.is_file():
            files.append(p)

    entries: List[Dict[str, Any]] = []
    for f in files:
        ext = f.suffix.lower()
        stem = re.sub(r"[^A-Za-z0-9._-]+", "_", f.stem)
        rec: Dict[str, Any] = {
            "path": str(f),
            "name": f.name,
            "ext": ext,
            "size_bytes": f.stat().st_size,
            "sha256": sha256_file(f),
        }
        if ext == ".pdf":
            rec["extracted"] = extract_pdf(f, out_dir / "pdf", extract_images=extract_pdf_images)
        elif ext == ".docx":
            rec["extracted"] = extract_docx(f, out_dir / "docx" / f"{stem}.txt")
        elif ext in (".csv", ".tsv"):
            rec["extracted"] = extract_csv_tsv(f, out_dir / "tables" / f"{stem}.json")
        elif ext in (".pptx", ".potx"):
            info = inspect_pptx(f)
            jpath = out_dir / "decks" / f"{stem}_inspect.json"
            jpath.parent.mkdir(parents=True, exist_ok=True)
            jpath.write_text(json.dumps(info, ensure_ascii=False, indent=2), encoding="utf-8")
            rec["extracted"] = {
                "status": "ok",
                "inspect_json": str(jpath),
                "slide_count": len(info["slides"]),
                "layout_count": len(info["layouts"]),
                "canvas_pt": info["canvas_pt"],
                "media_count": len(info["media"]),
                "chart_count": len(info["charts"]),
            }
        elif ext == ".xml":
            rec["extracted"] = extract_jats_xml(f, out_dir / "xml")
        elif ext == ".tex":
            rec["extracted"] = extract_tex(f, out_dir / "tex")
        elif ext in (".png", ".jpg", ".jpeg", ".gif", ".bmp"):
            dims = read_image_file_dimensions(f)
            rec["extracted"] = {"status": "ok", "kind": "raster_image", "pixels": list(dims) if dims else None}
        elif ext in (".txt", ".md", ".json", ".yaml", ".yml"):
            txt = _read_text_with_fallback(f)
            text_out_str: Optional[str] = None
            if len(txt.encode("utf-8", errors="ignore")) <= 5 * 1024 * 1024:
                tdir = out_dir / "text"
                tdir.mkdir(parents=True, exist_ok=True)
                tout = tdir / f"{stem}{ext}"
                if tout.exists():
                    tout = tdir / f"{stem}_{rec['sha256'][:8]}{ext}"
                tout.write_text(txt, encoding="utf-8")
                text_out_str = str(tout)
            rec["extracted"] = {
                "status": "ok",
                "kind": "text",
                "text_path": text_out_str,
                "char_count": len(txt),
                "line_count": len(txt.splitlines()),
                "captions_detected": [m.group(1).strip() for m in CAPTION_RE.finditer(txt)][:40],
            }
        else:
            rec["extracted"] = {"status": "skipped", "reason": f"unsupported extension {ext}"}
        entries.append(rec)

    index = {"file_count": len(entries), "files": entries}
    (out_dir / "source_index.json").write_text(json.dumps(index, ensure_ascii=False, indent=2), encoding="utf-8")
    return index
