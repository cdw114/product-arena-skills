"""Render selected PDF pages for formula/table review using PyMuPDF or Poppler."""
import argparse
import json
from pathlib import Path
import shutil
import subprocess


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("pdf")
    parser.add_argument("out")
    parser.add_argument("--pages", required=True, help="1-based pages, e.g. 3,4,7")
    args = parser.parse_args()
    pages = sorted({int(p) for p in args.pages.split(",")})
    if not pages or min(pages) < 1:
        parser.error("pages must be positive integers")
    out = Path(args.out).resolve()
    out.mkdir(parents=True, exist_ok=True)
    try:
        import pymupdf as fitz
    except ImportError:
        try:
            import fitz
        except ImportError:
            fitz = None
    images = []
    if fitz:
        with fitz.open(args.pdf) as document:
            if max(pages) > len(document):
                parser.error("requested page is outside the document")
            for page in pages:
                target = out / f"page-{page}.png"
                document[page - 1].get_pixmap(matrix=fitz.Matrix(2, 2), alpha=False).save(str(target))
                images.append(str(target))
    else:
        binary = shutil.which("pdftoppm")
        if not binary:
            parser.error("visual review unavailable; install PyMuPDF or Poppler and retain partial status")
        for page in pages:
            prefix = out / f"page-{page}"
            subprocess.run([binary, "-f", str(page), "-l", str(page), "-singlefile", "-r", "144", "-png", args.pdf, str(prefix)], check=True)
            images.append(str(prefix) + ".png")
    print(json.dumps({"images": images}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
