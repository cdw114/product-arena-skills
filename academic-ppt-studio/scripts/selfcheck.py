#!/usr/bin/env python3
"""Executable local self-audit for academic-ppt-studio v4.0 (Track A generation + Track B surgical edit/diff/rollback).

Runs cleanly in both full scientific Python (pymupdf/matplotlib/PIL) and pure stdlib (-B -S) Python 3.9+.
"""
from __future__ import annotations

import argparse
import json
import shutil
import struct
import subprocess
import sys
import xml.etree.ElementTree as ET
import zipfile
import zlib
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

from ooxml_core import sha256_file  # noqa: E402
from studio_deck import _build_builtin_academic_template_pkg, pkg, slides  # noqa: E402


def _write_tiny_png(path: Path, w: int = 900, h: int = 600, rgb: tuple[int, int, int] = (29, 78, 216)) -> None:
    def _chunk(ctype: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + ctype + data + struct.pack(">I", zlib.crc32(ctype + data) & 0xFFFFFFFF)

    bg_row = b"\x00" + bytes((245, 247, 250)) * w
    fg_row = b"\x00" + bytes((245, 247, 250)) * 60 + bytes(rgb) * (w - 120) + bytes((245, 247, 250)) * 60
    raw = bg_row * 60 + fg_row * (h - 120) + bg_row * 60
    ihdr = struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0)
    idat = zlib.compress(raw, level=6)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"\x89PNG\r\n\x1a\n" + _chunk(b"IHDR", ihdr) + _chunk(b"IDAT", idat) + _chunk(b"IEND", b""))


def _write_builtin_template(out_pptx: Path) -> None:
    z = _build_builtin_academic_template_pkg()
    out_pptx.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(out_pptx, "w", zipfile.ZIP_DEFLATED) as zf:
        for k, v in sorted(z.items()):
            zf.writestr(k, v)


def _run_py(script: Path, *args: str, expect_rc: int = 0) -> subprocess.CompletedProcess[str]:
    proc = subprocess.run(
        [sys.executable, "-B", str(script), *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    if proc.returncode != expect_rc:
        raise AssertionError(
            f"Command failed (rc={proc.returncode}, expected={expect_rc}): {script.name} {' '.join(args)}\n"
            f"STDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
        )
    return proc


def _check_ecma_order(pptx_path: Path) -> bool:
    with zipfile.ZipFile(pptx_path, "r") as zf:
        root = ET.fromstring(zf.read("ppt/presentation.xml"))
    tags = [c.tag.split("}", 1)[1] if "}" in c.tag else c.tag for c in list(root)]
    return "sldIdLst" in tags and "sldSz" in tags and tags.index("sldIdLst") < tags.index("sldSz")


def main() -> int:
    ap = argparse.ArgumentParser(description="Run academic-ppt-studio v4.0 end-to-end selfcheck.")
    ap.add_argument("work_root", help="Fresh temporary output directory for selfcheck runs.")
    args = ap.parse_args()
    root = Path(args.work_root).resolve()
    if root.exists():
        shutil.rmtree(root)
    root.mkdir(parents=True, exist_ok=True)

    checks: list[str] = []

    def expect(name: str, cond: bool, detail: str = "") -> None:
        if not cond:
            raise AssertionError(f"Selfcheck failed [{name}]: {detail}")
        checks.append(name)

    # ------------------------------------------------------------------
    # Test 1 — Track A: Brain-First generation with 9-layout OOXML, cite_original PNG,
    # redraw_from_data 300-DPI chart (or graceful table fallback in stdlib), native table,
    # non-repetitive notes_structured, and list output_contract
    # ------------------------------------------------------------------
    t1_in = root / "t1_track_a" / "input"
    t1_wk = root / "t1_track_a" / "work"
    t1_out = root / "t1_track_a" / "output"
    t1_in.mkdir(parents=True, exist_ok=True)

    tmpl_p = t1_in / "target-template.pptx"
    _write_builtin_template(tmpl_p)
    fig_p = t1_in / "fig1_observed.png"
    _write_tiny_png(fig_p)
    (t1_in / "paper.md").write_text(
        "# Porous Membrane Separation Study\n\n"
        "Abstract: Polar pore walls raise humid-gas selectivity from 20.4 ± 0.8 to 42.3 ± 1.2 at 298 K "
        "with 0.0% flux drift over 200 h continuous testing (Table 1, Fig. 1).\n",
        encoding="utf-8",
    )
    (t1_in / "case.json").write_text(
        json.dumps(
            {
                "case_id": "selfcheck_track_a_v4",
                "output_contract": [
                    "case_id",
                    "status",
                    "editable_source",
                    "export_artifact",
                    "content_map",
                    "compliance_checks",
                    "exceptions",
                ],
            },
            indent=2,
        ),
        encoding="utf-8",
    )

    p_pr = _run_py(SCRIPTS / "studio_probe.py", str(t1_in), str(t1_wk), "--out", str(t1_out))
    expect("track_a_probe_ok", (t1_wk / "case_brief.json").is_file() and not (t1_out / "result.json").exists(), p_pr.stdout[:200])

    spec_a = {
        "deck_title": "Polar Pore Walls Double Humid-Gas Selectivity",
        "language": "en",
        "audience": "Peer review panel",
        "slides": [
            {
                "layout_type": "cover",
                "narrative_stage": "cover",
                "attribution": "this_work",
                "kicker": "Academic Talk",
                "title": "Polar Pore Walls Double Humid-Gas Selectivity",
                "subtitle": "200 h continuous run at 298 K with 0.0% flux drift",
                "kpis": [
                    {"value": "42.3 ± 1.2", "label": "Selectivity (alpha)", "sub": "Table 1, 298 K"},
                    {"value": "0.0%", "label": "Flux Drift", "sub": "200 h continuous run"},
                ],
                "meta": ["Synthetic Demo (2025)", "Duration: 3 min"],
                "claim": "Polar wall tuning doubles selectivity without flux loss",
                "sources": ["paper.md Abstract"],
                "seconds": 45,
                "notes_structured": {
                    "transition": "Welcome; we examine how wall polarity stabilizes humid-gas membranes.",
                    "emphasis": "Contrast the 200 h durability benchmark against hydrophilic baselines.",
                    "caveats": "Results correspond to 298 K feed gas; higher temperatures remain untested.",
                    "qa_backup": "Full breakthrough setup is summarized in paper.md.",
                },
            },
            {
                "layout_type": "figure_split",
                "narrative_stage": "results",
                "attribution": "this_work",
                "title": "Observed Membrane Microstructure Preserves Uniform Pore Geometry",
                "figures": [
                    {
                        "file": str(fig_p),
                        "visual_type": "schematic_or_diagram",
                        "caption": "Fig. 1: Observed synthetic test image (cite_original).",
                        "source": "paper.md Fig. 1",
                    }
                ],
                "cards": [
                    {
                        "tag": "Evidence",
                        "title": "Uniform Pore Channels",
                        "bullets": [
                            "Selectivity improves from 20.4 ± 0.8 to 42.3 ± 1.2 at 298 K.",
                            "Zero flux decay (0.0%) recorded across 200 h testing.",
                        ],
                    }
                ],
                "claim": "Observed structure supports stable 200 h humid separation",
                "sources": ["paper.md Fig. 1", "paper.md Table 1"],
                "seconds": 45,
                "notes_structured": {
                    "transition": "Turning to the structural evidence behind this selectivity gain.",
                    "emphasis": "Note that Fig. 1 is cited verbatim as an original asset rather than redrawn.",
                    "caveats": "Image resolution reflects the supplied synthetic illustration.",
                    "qa_backup": "Additional microscopy metadata would be required for sub-nm tomography.",
                },
            },
            {
                "layout_type": "figure_split",
                "narrative_stage": "comparison",
                "attribution": "mixed",
                "title": "Data-Redrawn Benchmark Shows 2.07x Selectivity Over Baseline",
                "figures": [
                    {
                        "chart": {
                            "kind": "bar",
                            "title": "Humid-Gas Selectivity (298 K)",
                            "xlabel": "Membrane",
                            "ylabel": "Selectivity (alpha)",
                            "categories": ["Baseline", "Polar-Tuned"],
                            "series": [{"name": "298 K", "values": [20.4, 42.3], "errors": [0.8, 1.2]}],
                        },
                        "caption": "Redrawn from Table 1 reported means ± SD.",
                        "source": "paper.md Table 1",
                    }
                ],
                "cards": [
                    {
                        "tag": "Quantitative Gain",
                        "title": "Verified Table 1 Metrics",
                        "bullets": [
                            "Baseline reaches 20.4 ± 0.8 under identical humid feed.",
                            "Polar-tuned framework reaches 42.3 ± 1.2 without flux drop.",
                        ],
                    }
                ],
                "claim": "Redrawn comparison confirms 2.07x gain with error bars",
                "sources": ["paper.md Table 1"],
                "seconds": 45,
                "notes_structured": {
                    "transition": "Next we compare baseline and modified membranes on the exact Table 1 metrics.",
                    "emphasis": "Error bars reflect ± SD as explicitly stated in the synthetic source.",
                    "caveats": "Degrades gracefully to a native WCAG AA table when matplotlib is unavailable.",
                    "qa_backup": "Raw numbers are preserved in both the chart specification and evidence map.",
                },
            },
            {
                "layout_type": "table_split",
                "narrative_stage": "conclusion",
                "attribution": "this_work",
                "title": "Summary Table Confirms Bounded Performance and Scope Limits",
                "table": {
                    "headers": ["Variant", "Selectivity", "Flux Drift (200 h)"],
                    "rows": [
                        ["Baseline", "20.4 ± 0.8", "N/A"],
                        ["Polar-Tuned", "42.3 ± 1.2", "0.0%"],
                    ],
                    "baseline_rows": [0],
                    "highlight_rows": [1],
                    "caption": "Table 1: Verified performance metrics at 298 K.",
                    "source": "paper.md Table 1",
                },
                "cards": [
                    {
                        "tag": "Limitations",
                        "title": "Scope Boundaries",
                        "bullets": [
                            "Tested at 298 K only; elevated temperature stability not measured.",
                            "Long-term fouling beyond 200 h requires follow-up study.",
                        ],
                    }
                ],
                "claim": "Performance gains are verified within 298 K / 200 h scope",
                "sources": ["paper.md Table 1"],
                "seconds": 45,
                "notes_structured": {
                    "transition": "To conclude, this table summarizes verified gains and remaining limits.",
                    "emphasis": "True zero 0.0% drift is preserved explicitly rather than omitted.",
                    "caveats": "Do not extrapolate selectivity outside the tested 298 K humid envelope.",
                    "qa_backup": "All slide-to-source anchors are exported in evidence_map.md.",
                },
            },
        ],
        "missing_materials": [],
        "cannot_determine": [],
        "execution_failures": [],
    }
    spec_a_p = t1_wk / "deck_spec.json"
    spec_a_p.write_text(json.dumps(spec_a, ensure_ascii=False, indent=2), encoding="utf-8")

    rev1 = t1_wk / "rev001"
    _run_py(SCRIPTS / "studio_deck.py", "build", str(spec_a_p), str(rev1), "--case", str(t1_in / "case.json"))
    _run_py(SCRIPTS / "studio_deck.py", "finalize", str(t1_in / "case.json"), str(rev1), "--render", "--deliver", str(t1_out))
    v_a = _run_py(SCRIPTS / "studio_verify.py", str(t1_in / "case.json"), str(t1_out), "--template", str(tmpl_p))
    va_doc = json.loads(v_a.stdout)
    res_a = json.loads((t1_out / "result.json").read_text(encoding="utf-8"))
    expect("track_a_verify_pass", va_doc.get("status") == "pass" and not va_doc.get("errors"), str(va_doc))
    expect("track_a_ecma_and_4_slides", _check_ecma_order(t1_out / "presentation.pptx") and len(slides(pkg(t1_out / "presentation.pptx"))) == 4)
    expect("track_a_contract_keys", all(k in res_a for k in ("case_id", "status", "editable_source", "export_artifact", "content_map", "compliance_checks", "exceptions")))
    expect("track_a_versions_recorded", (t1_out / "versions.json").is_file() and (t1_out / "evidence_map.md").is_file() and (t1_out / "speaker_notes.md").is_file())

    # ------------------------------------------------------------------
    # Test 2 — Track B: Surgical In-Place Edit on starting-deck.pptx + Blast-Radius SHA-256
    # + Closed Nested Schema output_contract + Lossless Rollback
    # ------------------------------------------------------------------
    t2_in = root / "t2_track_b" / "input"
    t2_wk = root / "t2_track_b" / "work"
    t2_out = root / "t2_track_b" / "output"
    t2_rb = root / "t2_track_b" / "rollback_out"
    t2_in.mkdir(parents=True, exist_ok=True)

    start_p = t2_in / "starting-deck.pptx"
    shutil.copy2(t1_out / "presentation.pptx", start_p)
    orig_start_sha = sha256_file(start_p)
    (t2_in / "case.json").write_text(
        json.dumps(
            {
                "case_id": "selfcheck_track_b_surgical",
                "output_contract": {
                    "type": "object",
                    "additionalProperties": False,
                    "required": ["case_id", "status", "editable_source", "content_map", "compliance_checks", "exceptions"],
                    "properties": {
                        "case_id": {"type": "string"},
                        "status": {"type": "string"},
                        "editable_source": {"type": "string"},
                        "content_map": {"type": "array"},
                        "compliance_checks": {"type": "object"},
                        "exceptions": {"type": "array"},
                    },
                },
            },
            indent=2,
        ),
        encoding="utf-8",
    )

    _run_py(SCRIPTS / "studio_probe.py", str(t2_in), str(t2_wk), "--out", str(t2_out))
    expect("track_b_probe_baseline_snapshot", (t2_wk / "rev000_baseline" / "deck.pptx").is_file() and (t2_wk / "starting_deck_inspect.json").is_file())

    patch_b = {
        "case_id": "selfcheck_track_b_surgical",
        "summary": "Condense Slide 2 for executive reviewers while preserving Slides 1, 3, 4 and slideMaster byte-for-byte",
        "locked_terms": ["42.3", "200 h"],
        "locked_symbols": ["0.0%"],
        "operations": [
            {"op": "update_title", "slide": 2, "text": "Reviewer Focus: 42.3 Selectivity Maintained Over 200 h", "reason": "Sharpen headline"},
            {"op": "update_notes", "slide": 2, "mode": "replace", "notes": "Executive summary: Fig. 1 confirms uniform pore channels supporting 42.3 selectivity and 0.0% drift over 200 h.", "reason": "Align speaker notes"},
        ],
        "slide_evidence_updates": {
            "2": {"claim": "Uniform pore geometry supports 42.3 selectivity over 200 h", "sources": ["paper.md Fig. 1"], "changes": "Updated Slide 2 title & notes; Slides 1, 3, 4 untouched"}
        },
    }
    patch_b_p = t2_wk / "edit_patch.json"
    patch_b_p.write_text(json.dumps(patch_b, ensure_ascii=False, indent=2), encoding="utf-8")

    p_qe = _run_py(
        SCRIPTS / "studio_edit.py",
        "quick-edit",
        "--source",
        str(start_p),
        "--patch",
        str(patch_b_p),
        "--input",
        str(t2_in),
        "--work",
        str(t2_wk),
        "--out",
        str(t2_out),
    )
    qe_doc = json.loads(p_qe.stdout)
    expect("track_b_quick_edit_clean_isolation", qe_doc.get("ok") is True and qe_doc.get("clean_isolation") is True, str(qe_doc))

    sd_doc = json.loads((t2_out / "slide_diff.json").read_text(encoding="utf-8"))
    ident_slides = [s["slide"] for s in sd_doc["slides"] if s["byte_identical"]]
    expect("track_b_untouched_slides_byte_identical", ident_slides == [1, 3, 4], f"got {ident_slides}")

    v_b = _run_py(SCRIPTS / "studio_verify.py", str(t2_in / "case.json"), str(t2_out), "--template", str(start_p))
    vb_doc = json.loads(v_b.stdout)
    res_b = json.loads((t2_out / "result.json").read_text(encoding="utf-8"))
    expect("track_b_verify_pass", vb_doc.get("status") == "pass" and not vb_doc.get("errors"), str(vb_doc))
    expect("track_b_closed_contract_exact", set(res_b.keys()) == {"case_id", "status", "editable_source", "content_map", "compliance_checks", "exceptions"}, str(sorted(res_b.keys())))

    # Rollback test
    p_rb = _run_py(SCRIPTS / "studio_edit.py", "rollback", "--work", str(t2_wk), "--to", "rev000_baseline", "--out", str(t2_rb))
    rb_doc = json.loads(p_rb.stdout)
    expect("track_b_lossless_rollback_sha_exact", rb_doc.get("ok") is True and rb_doc.get("deck_sha256") == orig_start_sha)

    summary = {"ok": True, "checks_passed": len(checks), "checks": checks}
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
