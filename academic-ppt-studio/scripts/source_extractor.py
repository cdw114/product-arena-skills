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

from ooxml_core import inspect_pptx, read_image_file_dimensions, sha256_file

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
            import fitz  # PyMuPDF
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
        import fitz  # type: ignore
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
        elif ext in (".png", ".jpg", ".jpeg", ".gif", ".bmp"):
            dims = read_image_file_dimensions(f)
            rec["extracted"] = {"status": "ok", "kind": "raster_image", "pixels": list(dims) if dims else None}
        elif ext in (".txt", ".md", ".json", ".yaml", ".yml", ".tex"):
            txt = _read_text_with_fallback(f)
            rec["extracted"] = {
                "status": "ok",
                "kind": "text",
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
