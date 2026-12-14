#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
prompt_builder.py — Stage 3 precision prompt compiler for image-editing models.

Generates unambiguous, edit-locked, character-verified prompts from
label_plan.json for initial generation (mode=edit) and targeted defect repair
(mode=repair) using observations.json.

Python 3.9+ stdlib only.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from contract_io import read_json, write_text


def _quadrant_desc(bbox: Optional[List[float]]) -> str:
    if not isinstance(bbox, list) or len(bbox) != 4:
        return "see region hint"
    cx = (float(bbox[0]) + float(bbox[2])) / 2.0
    cy = (float(bbox[1]) + float(bbox[3])) / 2.0
    v = "top" if cy < 333 else ("middle" if cy < 667 else "bottom")
    h = "left" if cx < 333 else ("center" if cx < 667 else "right")
    return f"{v}-{h} (normalized box [{int(bbox[0])},{int(bbox[1])},{int(bbox[2])},{int(bbox[3])}] on 0-1000 grid)"


def _language_lock_block(target_language: str, bilingual_style: str) -> List[str]:
    if target_language == "en":
        return [
            "LANGUAGE LOCK: ENGLISH ONLY.",
            "- Render ALL target labels strictly in English exactly as specified below.",
            "- Do NOT translate any label into Chinese, and do NOT insert any Chinese characters anywhere in the figure.",
            "- Produce ONLY this single English figure version.",
        ]
    if target_language == "zh":
        return [
            "LANGUAGE LOCK: SIMPLIFIED CHINESE WITH EXACT SCIENTIFIC SYMBOLS/UNITS.",
            "- Render ALL target Chinese text cleanly with accurate, crisp, well-formed strokes (no missing/garbled strokes, no traditional/simplified mix).",
            "- Keep all chemical formulas, SI units, numbers, gene/protein codes, and standard scientific abbreviations verbatim as listed.",
            "- Produce ONLY this single Chinese figure version.",
        ]
    if target_language == "zh-en":
        order = "Chinese line FIRST (primary, 100% size), English line SECOND (secondary, ~85% size)"
    elif target_language == "en-zh":
        order = "English line FIRST (primary, 100% size), Chinese line SECOND (secondary, ~85% size)"
    else:
        order = "Consistent primary/secondary bilingual hierarchy matching the exact line order specified per label"
    return [
        f"LANGUAGE LOCK: CHINESE-ENGLISH BILINGUAL ({target_language}, style={bilingual_style}).",
        f"- Hierarchy & Order: {order}, applied uniformly across ALL bilingual labels.",
        "- Every Chinese character and every English letter/symbol/unit MUST match the exact spelling below.",
        "- Do NOT drop either language and do NOT abbreviate or omit parenthetical scientific qualifiers.",
    ]


def _format_label_block(lbl: Dict[str, Any], defect_note: Optional[str] = None) -> List[str]:
    lid = lbl["id"]
    loc = lbl.get("region_hint", "")
    anchor = lbl.get("anchor_object", "")
    quad = _quadrant_desc(lbl.get("bbox_1000"))
    orig = lbl.get("original_text", "")
    lines = lbl.get("lines") or [lbl.get("wrapped_text") or lbl.get("target_text", "")]
    spotlight = lbl.get("character_spotlight") or []
    strategy = lbl.get("layout_strategy", "in_place_single_line")
    direction = lbl.get("safe_expansion_direction", "auto_whitespace")
    align = lbl.get("alignment", "match_original")
    fspec = lbl.get("font_spec") or {}

    out = [f"[{lid}] Location: {loc or quad} | Anchor: {anchor or 'original label position'}"]
    if loc and lbl.get("bbox_1000"):
        out.append(f"  - Coordinates: {quad}")
    if orig:
        out.append(f"  - OLD TEXT TO REMOVE: \"{orig}\"")
    if len(lines) == 1:
        out.append(f"  - EXACT NEW TEXT (1 line, verbatim): \"{lines[0]}\"")
    else:
        out.append(f"  - EXACT NEW TEXT ({len(lines)} lines, verbatim):")
        for i, ln in enumerate(lines, 1):
            out.append(f"      Line {i}: \"{ln}\"")
    if spotlight:
        out.append(f"  - EXACT GLYPH/SYMBOL SPOTLIGHT: {', '.join(spotlight)}")
    out.append(
        f"  - LAYOUT: strategy={strategy}; alignment={align}; clearance_direction={direction}; "
        f"expansion={lbl.get('expansion_ratio', 1.0)}x"
    )
    if fspec.get("primary_scale") and len(lines) >= 2:
        out.append(
            f"  - TYPOGRAPHY: primary={fspec.get('primary_scale')}, secondary={fspec.get('secondary_scale')}, "
            f"line_height={fspec.get('line_height', '1.18')}"
        )
    if defect_note:
        out.append(f"  - PREVIOUS DEFECT TO FIX: {defect_note}")
    return out


def build_prompt(
    plan: Dict[str, Any],
    mode: str = "edit",
    observations: Optional[Dict[str, Any]] = None,
    subset_ids: Optional[List[str]] = None,
    extra_notes: str = "",
) -> str:
    target_language = plan.get("target_language", "en")
    bilingual_style = plan.get("bilingual_style", "stacked")
    fspec = plan.get("font_spec") or {}
    all_labels = plan.get("labels", [])

    # Filter active labels for repair or subset mode
    obs_map: Dict[str, Dict[str, Any]] = {}
    if isinstance(observations, dict):
        raw_obs = observations.get("labels") or observations.get("observations") or []
        if isinstance(raw_obs, list):
            for o in raw_obs:
                if isinstance(o, dict) and o.get("id") is not None:
                    obs_map[str(o["id"])] = o
        elif isinstance(raw_obs, dict):
            obs_map = {str(k): v for k, v in raw_obs.items() if isinstance(v, dict)}

    active_labels: List[Dict[str, Any]] = []
    locked_labels: List[Dict[str, Any]] = []
    defect_notes: Dict[str, str] = {}

    for lbl in all_labels:
        lid = str(lbl["id"])
        if subset_ids and lid not in subset_ids:
            locked_labels.append(lbl)
            continue
        if mode == "repair" and lid in obs_map:
            o = obs_map[lid]
            obs_txt = str(o.get("observed_text") or "").strip()
            exp_txt = str(lbl.get("wrapped_text") or lbl.get("target_text") or "").strip()
            exact = obs_txt == exp_txt or obs_txt.replace("\n", " ") == str(lbl.get("target_text") or "").replace("\n", " ")
            layout_ok = o.get("layout_readability_ok", True)
            sym_ok = o.get("symbol_unit_ok", True)
            lang_ok = o.get("language_ok", True)
            nt_ok = o.get("non_target_preserved", True)
            if exact and layout_ok and sym_ok and lang_ok and nt_ok:
                locked_labels.append(lbl)
                continue
            reasons = []
            if not exact:
                obs_one = obs_txt.replace("\n", " | ")
                exp_one = exp_txt.replace("\n", " | ")
                reasons.append(f"rendered \"{obs_one}\" instead of exact \"{exp_one}\"")
            if not sym_ok:
                reasons.append("scientific symbol/unit/sub-superscript error")
            if not lang_ok:
                reasons.append("language-lock violation")
            if not layout_ok:
                reasons.append("overlap/clipping/crowding/font imbalance")
            if not nt_ok:
                reasons.append("non-target graphic or arrow disturbed")
            if o.get("notes"):
                reasons.append(str(o["notes"]))
            defect_notes[lid] = "; ".join(reasons) if reasons else "re-render cleanly per exact target spec"
        active_labels.append(lbl)

    sections: List[str] = []
    if mode == "repair":
        sections.append(
            "TASK: SURGICAL DEFECT-REPAIR EDIT OF A SCIENTIFIC FIGURE.\n"
            "Use the provided image as the exact locked canvas. Fix ONLY the specific failing label(s) listed in "
            "SECTION 3 below. Keep EVERY already-verified label and EVERY non-target graphic pixel-faithful and unchanged."
        )
    else:
        sections.append(
            "TASK: PRECISION IN-PLACE TEXT CORRECTION & SCIENTIFIC TYPOGRAPHY EDIT.\n"
            "Use the provided scientific figure as an exact locked master canvas. Edit ONLY the specified text labels "
            "listed in SECTION 3 below, cleanly erasing old target text and replacing it with crisp, publication-grade typography."
        )

    sections.append(
        "SECTION 1 — STRICT NON-TARGET PRESERVATION LOCK:\n"
        "- Preserve exact image aspect ratio, canvas composition, background color/texture, and visual style.\n"
        "- Do NOT redraw, recolor, move, delete, or distort ANY data curves, bars, scatter points, error bars, "
        "molecular/biological structures, diagrams, icons, legends, axes, tick marks, scale bars, or arrows.\n"
        "- Keep every arrow tip, pointer target, and logical indicator relationship pointing to the exact same object.\n"
        "- Do NOT alter any text labels outside the explicit edit list."
    )
    if plan.get("protected_non_target"):
        prot_lines = "\n".join(f"- PROTECTED: {p}" for p in plan["protected_non_target"])
        sections.append(f"ADDITIONAL PROTECTED ELEMENTS:\n{prot_lines}")

    sections.append("SECTION 2 — LANGUAGE & TYPOGRAPHY RULES:\n" + "\n".join(_language_lock_block(target_language, bilingual_style)))

    font_lines = [
        f"- Latin font style: {fspec.get('latin_family', 'clean scientific sans-serif matching original (e.g. Arial / Helvetica)')}",
        f"- CJK font style: {fspec.get('cjk_family', 'clean modern sans-serif matching Latin stroke weight (e.g. Noto Sans CJK / Source Han Sans)')}",
        f"- Text color & contrast: {fspec.get('color', 'match original label color with WCAG contrast >= 4.5:1 against local background')}",
        "- Sibling consistency: keep labels of the same semantic tier at a uniform, legible font size; never shrink one label to unreadable micro-text.",
        "- Anti-overlap & clearance: maintain clear whitespace padding around every label; NEVER overlap curves, arrows, structures, borders, or neighboring labels. If a longer/bilingual label needs more room, shift slightly into adjacent empty whitespace while keeping its leader line/anchor intact.",
        "- Scientific formatting: render all superscripts/subscripts (e.g. CO₂, Ca²⁺, m²·g⁻¹, 10⁻⁶), Greek letters (α, β, γ, Δ, λ, μ, Ω), degree/temperature (°C), and operators (±, ×, ≤, ≥, →, ⇌) sharply and accurately without dropping spaces or characters.",
    ]
    sections.append("TYPOGRAPHY SPECIFICATION:\n" + "\n".join(font_lines))

    edit_lines = ["SECTION 3 — EXACT TARGET LABEL EDITS (VERBATIM — ZERO PARAPHRASING):"]
    for lbl in active_labels:
        edit_lines.extend(_format_label_block(lbl, defect_notes.get(str(lbl["id"]))))
    sections.append("\n".join(edit_lines))

    if locked_labels:
        lock_lines = ["DO NOT MODIFY THESE ALREADY-VERIFIED / OUT-OF-SCOPE LABELS:"]
        for lbl in locked_labels:
            keep_one = str(lbl.get("wrapped_text") or lbl.get("target_text") or "").replace("\n", " | ")
            lock_lines.append(f"- [{lbl['id']}] KEEP UNCHANGED: \"{keep_one}\"")
        sections.append("\n".join(lock_lines))

    if plan.get("proximity_risks"):
        prox = ["CROWDING & PROXIMITY GUARDRAILS:"]
        for r in plan["proximity_risks"]:
            prox.append(f"- {r['advice']}")
        sections.append("\n".join(prox))

    sections.append(
        "SECTION 4 — ABSOLUTE PROHIBITIONS:\n"
        "- NEVER drop or abbreviate parenthetical conditions, units, sample sizes (n=...), p-values, or scientific qualifiers.\n"
        "- NEVER invent translations or alter terminology away from the exact strings above.\n"
        "- NEVER produce garbled/malformed CJK strokes, misspelled English letters, or corrupted Unicode symbols.\n"
        "- NEVER place text on top of data lines, structures, or arrowheads."
    )

    if extra_notes.strip():
        sections.append(f"CASE-SPECIFIC NOTES:\n{extra_notes.strip()}")

    return "\n\n".join(sections) + "\n"


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="Compile precision image-edit prompt from label_plan.json.")
    ap.add_argument("--plan", required=True, help="Path to /app/work/label_plan.json")
    ap.add_argument("--out", required=True, help="Output path for compiled prompt text")
    ap.add_argument("--mode", choices=["edit", "repair"], default="edit", help="Prompt generation mode")
    ap.add_argument("--observations", default="", help="Path to observations.json (used in repair mode)")
    ap.add_argument("--subset", default="", help="Comma-separated label IDs for staged multi-pass editing")
    ap.add_argument("--extra-notes", default="", help="Optional additional instructions")
    args = ap.parse_args(argv)

    plan = read_json(args.plan)
    if plan.get("summary", {}).get("blocking_error_count", 0) > 0:
        sys.stderr.write("ERROR: label_plan.json contains blocking errors; resolve them in label_planner.py first.\n")
        return 2

    obs = read_json(args.observations) if args.observations and Path(args.observations).is_file() else None
    subset = [x.strip() for x in args.subset.split(",") if x.strip()] if args.subset else None

    prompt_text = build_prompt(plan, mode=args.mode, observations=obs, subset_ids=subset, extra_notes=args.extra_notes)
    write_text(args.out, prompt_text)
    print(json.dumps({
        "prompt_path": args.out,
        "mode": args.mode,
        "char_count": len(prompt_text),
        "target_language": plan.get("target_language"),
        "subset": subset or "all_active",
    }, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
