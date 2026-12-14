#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
export_artwork.py — Main runtime entry point for Scientific Artwork Export & Preflight.

Usage:
    python export_artwork.py <requirements.json> <plot_script.py> <output_dir>
                             [--case-json CASE_JSON] [--no-reflow] [--strict]

Produces inside <output_dir>:
    1. <file_name>     Exported artwork file (TIFF / PDF / EPS) matching requirements
    2. preflight.json  Real-file inspection report with required/measured/pass & all_pass
    3. result.json     Platform-compliant delivery report aligned with output_contract
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import List, Optional

# Ensure sibling scripts are importable regardless of current working directory
_SCRIPTS_DIR = Path(__file__).resolve().parent
if str(_SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS_DIR))

import matplotlib.pyplot as plt

from artwork_prep import load_figure_from_script, prepare_figure
from exporter import export_figure
from preflight_checks import run_preflight
from result_builder import build_result_json, discover_case_json
from spec_parser import parse_spec_file


def build_arg_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="export_artwork.py",
        description="Export scientific matplotlib artwork to TIFF/PDF/EPS per JSON spec and run real-file preflight checks.",
    )
    p.add_argument("requirements_json", help="Path to technical requirements JSON config")
    p.add_argument("plot_script", help="Path to Python plotting script providing make_figure()")
    p.add_argument("output_dir", help="Directory where exported artwork, preflight.json, and result.json are written")
    p.add_argument("--case-json", default=None, help="Optional path to case.json containing output_contract")
    p.add_argument("--no-reflow", action="store_true", help="Disable fixed-canvas anti-clipping layout reflow")
    p.add_argument("--strict", action="store_true", help="Exit with code 2 if preflight all_pass is false")
    return p


def main(argv: Optional[List[str]] = None) -> int:
    parser = build_arg_parser()
    args = parser.parse_args(argv)

    req_path = Path(args.requirements_json).resolve()
    plot_path = Path(args.plot_script).resolve()
    out_dir = Path(args.output_dir).resolve()
    case_path = Path(args.case_json).resolve() if args.case_json else None

    if not req_path.is_file():
        print(json.dumps({"error": f"Requirements JSON not found: {req_path}"}, ensure_ascii=False), file=sys.stderr)
        return 1
    if not plot_path.is_file():
        print(json.dumps({"error": f"Plotting script not found: {plot_path}"}, ensure_ascii=False), file=sys.stderr)
        return 1

    out_dir.mkdir(parents=True, exist_ok=True)

    # 1. Parse technical requirements
    spec = parse_spec_file(req_path)

    # 2. Load figure from make_figure()
    fig, plot_warnings = load_figure_from_script(plot_path, spec)

    try:
        # 3. Non-destructive technical preparation (size, fonts/glyphs, linewidths, transparency, anti-clipping reflow)
        prep_report = prepare_figure(fig, spec, allow_reflow=not args.no_reflow)
        prep_report.plot_warnings = plot_warnings

        # 4. Export target format
        export_meta = export_figure(fig, spec, out_dir)
    finally:
        plt.close("all")

    # 5. Strictly real-file preflight inspection on the actual exported file
    artwork_path = out_dir / spec.file_name
    preflight = run_preflight(artwork_path, spec, prep_report, export_meta)

    preflight_path = out_dir / "preflight.json"
    preflight_path.write_text(json.dumps(preflight, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    # 6. Build platform-compliant result.json (with dynamic output_contract alignment)
    case_data = discover_case_json(req_path, explicit_case_path=case_path)
    result = build_result_json(
        spec_file_name=spec.file_name,
        spec_format=spec.format,
        out_dir=out_dir,
        preflight=preflight,
        case_data=case_data,
        req_path=req_path,
        plot_script_path=plot_path,
    )
    result_path = out_dir / "result.json"
    result_path.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    # Print concise machine-readable run summary to stdout
    summary_out = {
        "file_name": spec.file_name,
        "format": spec.format,
        "artwork_path": str(artwork_path),
        "preflight_path": str(preflight_path),
        "result_path": str(result_path),
        "all_pass": preflight["all_pass"],
        "summary": preflight["summary"],
        "warnings_count": len(preflight["warnings"]),
    }
    print(json.dumps(summary_out, ensure_ascii=False, indent=2))

    if args.strict and not preflight["all_pass"]:
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
