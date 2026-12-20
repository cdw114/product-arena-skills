#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
export_artwork.py — Main runtime entry point for Scientific Artwork Export & Preflight.

Usage:
    python -X utf8 export_artwork.py <requirements.json> <plot_script.py> <output_dir>
                                     [--case-json CASE_JSON] [--no-reflow] [--strict]

Produces inside <output_dir>:
    1. <file_name>     Exported artwork file (TIFF / PDF / EPS) matching requirements
    2. preflight.json  Real-file inspection report with file, checks, and all_pass
    3. result.json     Platform-compliant delivery report aligned with output_contract
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

# Ensure sibling scripts/ helper modules are importable regardless of current working directory
_ROOT_DIR = Path(__file__).resolve().parent
_SCRIPTS_DIR = _ROOT_DIR / "scripts"
for _cand in (_SCRIPTS_DIR, _ROOT_DIR):
    if _cand.is_dir() and str(_cand) not in sys.path:
        sys.path.insert(0, str(_cand))

from result_builder import build_result_json, discover_case_json
from spec_parser import ExportSpec, ensure_writable_mplconfigdir, parse_spec_file

_REQUIRED_DEPS = (
    ("matplotlib", "matplotlib"),
    ("numpy", "numpy"),
    ("PIL", "Pillow"),
)


def _detect_missing_dependencies() -> List[str]:
    missing: List[str] = []
    for mod_name, display_name in _REQUIRED_DEPS:
        try:
            if importlib.util.find_spec(mod_name) is None:
                missing.append(display_name)
        except Exception:
            missing.append(display_name)
    return missing


def _build_failure_preflight(
    spec: ExportSpec,
    artwork_path: Path,
    error_code: str,
    error_message: str,
    missing_deps: Optional[List[str]] = None,
) -> Dict[str, Any]:
    now_iso = datetime.now(timezone.utc).isoformat()
    w_req: Any = spec.width_mm if spec.width_mm is not None else (f"<= {spec.max_width_mm:g}" if spec.max_width_mm else "any")
    h_req: Any = spec.height_mm if spec.height_mm is not None else (f"<= {spec.max_height_mm:g}" if spec.max_height_mm else "any")
    fs_req: Any = f"<= {spec.max_file_size_mb:g}" if spec.max_file_size_mb is not None else "> 0"
    checks: Dict[str, Dict[str, Any]] = {
        "format": {
            "required": spec.format,
            "measured": None,
            "pass": False,
            "method": "pre_export_environment_check" if missing_deps else "export_runtime_guard",
            "details": error_message,
        },
        "width_mm": {
            "required": w_req,
            "measured": None,
            "pass": False,
            "method": "not_executed",
            "details": "Export did not complete; target file was not generated.",
        },
        "height_mm": {
            "required": h_req,
            "measured": None,
            "pass": False,
            "method": "not_executed",
            "details": "Export did not complete; target file was not generated.",
        },
        "file_size_mb": {
            "required": fs_req,
            "measured": 0.0,
            "pass": False,
            "method": "not_executed",
            "details": "Export did not complete; target file was not generated.",
        },
    }
    report: Dict[str, Any] = {
        "file": spec.file_name,
        "file_name": spec.file_name,
        "file_path": str(artwork_path),
        "format": spec.format,
        "checked_at": now_iso,
        "checks": checks,
        "all_pass": False,
        "error_code": error_code,
        "error": error_message,
        "summary": {
            "total_checks": len(checks),
            "passed_count": 0,
            "failed_count": len(checks),
            "failed_checks": list(checks.keys()),
        },
        "warnings": [error_message],
        "inspection_tools_used": [],
        "not_tested_externally": [
            "Adobe Illustrator (not installed / not executed; compatibility NOT claimed)",
            "Adobe Acrobat Pro / Preflight (not installed / not executed; compatibility NOT claimed)",
            "Adobe Photoshop / CorelDRAW / Microsoft Word (not installed / not executed; compatibility NOT claimed)",
        ],
    }
    if missing_deps:
        report["missing_dependencies"] = list(missing_deps)
    return report


def _spec_overview(spec: ExportSpec) -> Dict[str, Any]:
    return {
        "journal": spec.journal,
        "file_name": spec.file_name,
        "format": spec.format,
        "width_mm": spec.width_mm,
        "height_mm": spec.height_mm,
        "max_height_mm": spec.max_height_mm,
        "target_dpi": spec.target_dpi,
        "min_dpi": spec.min_dpi,
        "color_mode": spec.effective_color_mode,
        "compression": spec.compression,
        "transparency_allowed": spec.allow_transparency,
        "fonts_mode": "outline" if spec.outline_fonts else ("embed" if spec.format in ("PDF", "EPS") else None),
        "min_line_width_pt": spec.min_line_width_pt,
        "max_file_size_mb": spec.max_file_size_mb,
    }


def _write_failure_artifacts(
    spec: ExportSpec,
    out_dir: Path,
    case_data: Optional[Dict[str, Any]],
    req_path: Path,
    plot_path: Path,
    error_code: str,
    error_message: str,
    missing_deps: Optional[List[str]] = None,
) -> Dict[str, Any]:
    out_dir.mkdir(parents=True, exist_ok=True)
    artwork_path = out_dir / spec.file_name
    preflight = _build_failure_preflight(spec, artwork_path, error_code, error_message, missing_deps=missing_deps)
    preflight_path = out_dir / "preflight.json"
    preflight_path.write_text(json.dumps(preflight, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    result = build_result_json(
        spec_file_name=spec.file_name,
        spec_format=spec.format,
        out_dir=out_dir,
        preflight=preflight,
        case_data=case_data,
        req_path=req_path,
        plot_script_path=plot_path,
        spec_overview=_spec_overview(spec),
        failure_reason=error_message,
        missing_dependencies=missing_deps,
    )
    result_path = out_dir / "result.json"
    result_path.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return {
        "status": result["status"],
        "error_code": error_code,
        "error": error_message,
        "missing_dependencies": missing_deps or [],
        "file_name": spec.file_name,
        "format": spec.format,
        "preflight_path": str(preflight_path),
        "result_path": str(result_path),
        "all_pass": False,
    }


def _load_extra_fields(raw: Optional[str]) -> Optional[Dict[str, Any]]:
    if not raw:
        return None
    cand = Path(raw)
    text = cand.read_text(encoding="utf-8-sig") if cand.is_file() else raw
    parsed = json.loads(text)
    if not isinstance(parsed, dict):
        raise ValueError("--extra-fields must be a JSON object or path to a JSON object file.")
    return parsed


def build_arg_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="export_artwork.py",
        description="Export scientific matplotlib artwork to TIFF/PDF/EPS per JSON spec and run real-file preflight checks.",
    )
    p.add_argument("requirements_json", help="Path to technical requirements JSON config")
    p.add_argument("plot_script", help="Path to Python plotting script providing make_figure()")
    p.add_argument("output_dir", help="Directory where exported artwork, preflight.json, and result.json are written")
    p.add_argument("--case-json", default=None, help="Optional path to case.json containing output_contract")
    p.add_argument("--extra-fields", default=None, help="Optional JSON string or JSON file of additional domain fields for result.json")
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
        print(json.dumps({"status": "failed", "error_code": "MISSING_REQUIREMENTS", "error": f"Requirements JSON not found: {req_path}"}, ensure_ascii=False), file=sys.stderr)
        return 1
    if not plot_path.is_file():
        print(json.dumps({"status": "failed", "error_code": "MISSING_PLOT_SCRIPT", "error": f"Plotting script not found: {plot_path}"}, ensure_ascii=False), file=sys.stderr)
        return 1

    # 1. Parse technical requirements & discover case.json (pure stdlib)
    try:
        spec = parse_spec_file(req_path)
    except Exception as exc:
        print(json.dumps({"status": "failed", "error_code": "INVALID_REQUIREMENTS", "error": f"Failed to parse requirements JSON: {exc}"}, ensure_ascii=False), file=sys.stderr)
        return 1

    case_data = discover_case_json(req_path, explicit_case_path=case_path)
    try:
        extra_fields = _load_extra_fields(args.extra_fields)
    except Exception as exc:
        print(json.dumps({"status": "failed", "error_code": "INVALID_EXTRA_FIELDS", "error": str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 1

    # 2. Check third-party runtime dependencies BEFORE importing matplotlib/PIL/numpy
    missing_deps = _detect_missing_dependencies()
    if missing_deps:
        msg = (
            "Missing required runtime Python package(s): "
            + ", ".join(missing_deps)
            + ". Install matplotlib, Pillow, and numpy to execute make_figure() export and raster/vector preflight."
        )
        payload = _write_failure_artifacts(
            spec=spec,
            out_dir=out_dir,
            case_data=case_data,
            req_path=req_path,
            plot_path=plot_path,
            error_code="MISSING_RUNTIME_DEPENDENCIES",
            error_message=msg,
            missing_deps=missing_deps,
        )
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        print(json.dumps({"error_code": "MISSING_RUNTIME_DEPENDENCIES", "error": msg}, ensure_ascii=False), file=sys.stderr)
        return 2

    # 3. Ensure writable MPLCONFIGDIR & lazy-import scientific plotting/export modules
    ensure_writable_mplconfigdir()
    try:
        import matplotlib.pyplot as plt
        from artwork_prep import load_figure_from_script, prepare_figure
        from exporter import export_figure
        from preflight_checks import run_preflight
    except ImportError as exc:
        msg = f"Failed to import required plotting/export dependency: {exc}"
        payload = _write_failure_artifacts(
            spec=spec,
            out_dir=out_dir,
            case_data=case_data,
            req_path=req_path,
            plot_path=plot_path,
            error_code="MISSING_RUNTIME_DEPENDENCIES",
            error_message=msg,
            missing_deps=[getattr(exc, "name", None) or str(exc)],
        )
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        print(json.dumps({"error_code": "MISSING_RUNTIME_DEPENDENCIES", "error": msg}, ensure_ascii=False), file=sys.stderr)
        return 2

    out_dir.mkdir(parents=True, exist_ok=True)

    # 4. Load figure, prepare, and export target format
    try:
        fig, plot_warnings = load_figure_from_script(plot_path, spec)
        try:
            prep_report = prepare_figure(fig, spec, allow_reflow=not args.no_reflow)
            prep_report.plot_warnings = plot_warnings
            export_meta = export_figure(fig, spec, out_dir)
        finally:
            plt.close("all")
    except Exception as exc:
        msg = f"Artwork generation/export failed: {type(exc).__name__}: {exc}"
        payload = _write_failure_artifacts(
            spec=spec,
            out_dir=out_dir,
            case_data=case_data,
            req_path=req_path,
            plot_path=plot_path,
            error_code="EXPORT_EXECUTION_ERROR",
            error_message=msg,
        )
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        print(json.dumps({"error_code": "EXPORT_EXECUTION_ERROR", "error": msg}, ensure_ascii=False), file=sys.stderr)
        return 1

    # 5. Strictly real-file preflight inspection on the actual exported file
    artwork_path = out_dir / spec.file_name
    preflight = run_preflight(artwork_path, spec, prep_report, export_meta)

    preflight_path = out_dir / "preflight.json"
    preflight_path.write_text(json.dumps(preflight, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    # 6. Build platform-compliant result.json (with dynamic output_contract alignment)
    result = build_result_json(
        spec_file_name=spec.file_name,
        spec_format=spec.format,
        out_dir=out_dir,
        preflight=preflight,
        case_data=case_data,
        req_path=req_path,
        plot_script_path=plot_path,
        spec_overview=_spec_overview(spec),
        prep_report=prep_report,
        export_meta=export_meta,
        extra_fields=extra_fields,
    )
    result_path = out_dir / "result.json"
    result_path.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    # Print concise machine-readable run summary to stdout
    summary_out: Dict[str, Any] = {
        "status": result["status"],
        "file_name": spec.file_name,
        "format": spec.format,
        "artwork_path": str(artwork_path),
        "preflight_path": str(preflight_path),
        "result_path": str(result_path),
        "all_pass": preflight["all_pass"],
        "summary": preflight["summary"],
        "warnings_count": len(preflight["warnings"]),
    }
    if "output_contract_check" in result:
        summary_out["output_contract_check"] = result["output_contract_check"]
    print(json.dumps(summary_out, ensure_ascii=False, indent=2))

    if args.strict and not preflight["all_pass"]:
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
