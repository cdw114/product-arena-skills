#!/usr/bin/env python3
"""Render a PDF region and attach a reviewed transcription without altering raw PDF quotes."""
from __future__ import annotations

import argparse
import hashlib
import re
import shutil
import subprocess
import sys
from pathlib import Path

sys.dont_write_bytecode = True
from kg_common import read_json, write_json


def sha256(path):
    result = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            result.update(block)
    return result.hexdigest()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    subs = parser.add_subparsers(dest="command", required=True)
    render = subs.add_parser("render")
    render.add_argument("--pdf", type=Path, required=True)
    render.add_argument("--source", required=True)
    render.add_argument("--page", type=int, required=True)
    render.add_argument("--id", required=True)
    render.add_argument("--out-dir", type=Path, required=True)
    render.add_argument("--dpi", type=int, default=160)
    render.add_argument("--region", type=int, nargs=4, metavar=("X", "Y", "WIDTH", "HEIGHT"))
    render.add_argument("--printed-page")
    render.add_argument("--label", required=True, help="e.g. Figure 25 caption or Table 2, Use of ventilation row")
    render.add_argument("--renderer", help="path to pdftoppm, if it is not on PATH")
    record = subs.add_parser("record")
    record.add_argument("--review", type=Path, required=True)
    record.add_argument("--transcription", type=Path, required=True, help="UTF-8 text transcribed after inspecting the PNG")
    args = parser.parse_args()
    if args.command == "record":
        reviewed = read_json(args.review)
        image = args.review.parent / Path(reviewed["image"]).name
        if sha256(image) != reviewed["image_sha256"]:
            parser.error("rendered image differs from the review record")
        transcription = args.transcription.read_text(encoding="utf-8-sig").strip()
        if not transcription:
            parser.error("visual transcription is empty")
        reviewed.update(status="reviewed", transcription=transcription)
        write_json(args.review, reviewed)
        print(args.review)
        return
    if not re.fullmatch(r"[A-Za-z0-9_-]+", args.id) or args.page < 1 or not 60 <= args.dpi <= 600:
        parser.error("invalid review ID, PDF page, or DPI")
    region = args.region
    if region and (min(region[:2]) < 0 or min(region[2:]) < 1):
        parser.error("invalid pixel region")
    executable = args.renderer or shutil.which("pdftoppm")
    if not executable:
        parser.error("pdftoppm is required to render a PDF region")
    args.out_dir.mkdir(parents=True, exist_ok=True)
    prefix = args.out_dir / args.id
    png = prefix.with_suffix(".png")
    metadata = prefix.with_suffix(".json")
    if png.exists() or metadata.exists():
        parser.error("review ID already exists; use a new ID for a new render")
    cmd = [executable, "-f", str(args.page), "-l", str(args.page), "-r", str(args.dpi), "-png", "-singlefile"]
    if region:
        cmd.extend(arg for option, number in zip(("-x", "-y", "-W", "-H"), region) for arg in (option, str(number)))
    subprocess.run([*cmd, str(args.pdf.resolve()), str(prefix.resolve())], check=True, timeout=90)
    with png.open("rb") as handle:
        header = handle.read(24)
    width, height = (int.from_bytes(header[offset:offset + 4], "big") for offset in (16, 20))
    if not header.startswith(b"\x89PNG\r\n\x1a\n") or not width or not height:
        parser.error("renderer did not produce a readable PNG")
    x, y = region[:2] if region else (0, 0)
    write_json(metadata, {"id": args.id, "source_id": args.source, "page": args.page,
                          "printed_page": args.printed_page, "label": args.label, "dpi": args.dpi,
                          "region_px": [x, y, width, height], "image": png.name, "image_sha256": sha256(png),
                          "pdf_sha256": sha256(args.pdf), "status": "pending"})
    print(png)
    print(metadata)


if __name__ == "__main__":
    main()
