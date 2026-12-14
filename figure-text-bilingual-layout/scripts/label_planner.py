#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
label_planner.py — Stage 1 & 2 scientific label audit, language-lock check,
qualifier preservation check, CJK-aware balanced line wrapping, and layout
planning for G04 scientific figure typography tasks.

Python 3.9+ stdlib only.
"""
from __future__ import annotations

import argparse
import json
import math
import re
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from contract_io import read_json, write_json

# Unicode scientific character categories
GREEK_CHARS = set("αβγδεζηθικλμνξοπρστυφχψωΑΒΓΔΕΖΗΘΙΚΛΜΝΞΟΠΡΣΤΥΦΧΨΩ")
SUPER_SUB_CHARS = set("⁰¹²³⁴⁵⁶⁷⁸⁹⁺⁻⁼⁽⁾ⁿⁱ₀₁₂₃₄₅₆₇₈₉₊₋₌₍₎")
SCI_OPERATORS = set("°±×÷≤≥≈≠∞→←↔⇌−·‰Åµμ")
ALL_SCI_SYMBOLS = GREEK_CHARS | SUPER_SUB_CHARS | SCI_OPERATORS

CJK_RE = re.compile(r"[\u4e00-\u9fff\u3400-\u4dbf]")
CJK_PUNCT_RE = re.compile(r"[，。、；：（）【】《》“”‘’！？—…]")
LATIN_WORD_RE = re.compile(r"[A-Za-z]")

# Chinese punctuation line-break prohibition (避头尾)
FORBIDDEN_LINE_START = set("，。、；：！？）》】」』’”·.,;:!?)]}%")
FORBIDDEN_LINE_END = set("（《【「『‘“([{")

# Universal scientific tokens allowed without CJK in zh or bilingual modes
UNIVERSAL_SCI_RE = re.compile(
    r"^[\s0-9.,+\-−±×÷≤≥≈≠=<>()\[\]%°·/·@:α-ωΑ-Ω⁰¹²³⁴⁵⁶⁷⁸⁹⁺⁻₀₁₂₃₄₅₆₇₈₉µμÅ‰A-Za-z_]*$"
)

# Indivisible atomic tokens that MUST NOT be split across line breaks
# Note: Unicode superscripts 1/2/3 live in Latin-1 (U+00B9/B2/B3), NOT inside U+2070-2079!
_SUP = r"⁰¹²³⁴⁵⁶⁷⁸⁹⁺⁻"
_SUB = r"₀₁₂₃₄₅₆₇₈₉₊₋"
# Units sorted strictly longest-first so regex alternation never truncates mg/mL/min to m!
_UNIT_LIST = sorted(
    [
        "°C", "°F", "wt%", "vol%", "at%", "μmol", "µmol", "mmol", "mol",
        "keV", "MeV", "kHz", "MHz", "GHz", "kPa", "MPa", "GPa", "rpm",
        "min", "bar", "atm", "kΩ", "MΩ", "mW", "kW", "kJ", "mV", "kV",
        "μA", "µA", "mA", "nm", "μm", "µm", "mm", "cm", "km", "ng", "μg",
        "µg", "mg", "kg", "nL", "μL", "µL", "mL", "nM", "μM", "µM", "mM",
        "eV", "Hz", "Pa", "ms", "μs", "µs", "ns",
        "K", "%", "‰", "Å", "m", "g", "L", "M", "V", "A", "Ω", "W", "J", "s", "h", "d",
    ],
    key=len,
    reverse=True,
)
_UNIT_CORE = r"(?:" + "|".join(re.escape(u) for u in _UNIT_LIST) + rf")[{_SUP}]*"

ATOMIC_PATTERNS = [
    # Statistical / mathematical clauses: p < 0.001, n = 6, R² = 0.985, ± 0.05
    rf"(?:[pPnNRr][²2]?\s*[=<>≤≥≈±]\s*[0-9]+(?:\.[0-9]+)?(?:[×x]10[⁻\-]?[{_SUP}0-9]+)?)",
    r"(?:±\s*[0-9]+(?:\.[0-9]+)?(?:\s*%)?)",
    # Number + compound SI unit: 25 °C, 10 μm, 50 mg·mL⁻¹, 125 m²·g⁻¹, 10⁻⁶ mol·L⁻¹
    rf"(?:[+\-−]?\d+(?:\.\d+)?(?:[⁻\-]?[{_SUP}]+|\s*[×x]\s*10[⁻\-]?[{_SUP}0-9]+)?\s*{_UNIT_CORE}(?:[·/]{_UNIT_CORE})*)(?![A-Za-z])",
    # Standalone compound SI units: mg·mL⁻¹, m²·g⁻¹, μmol·min⁻¹
    rf"(?<![A-Za-z])(?:{_UNIT_CORE}(?:[·/]{_UNIT_CORE})+)(?![A-Za-z])",
    # pH 7.4
    r"(?:pH\s*\d+(?:\.\d+)?)",
    # Chemical formulas / composite materials / ions: Fe₃O₄@C, Ca²⁺, H₂O₂, SO₄²⁻
    rf"(?:[A-Z][a-z]?(?:[{_SUB}0-9]+[A-Z][a-z]?)+[{_SUB}0-9{_SUP}]*(?:@[A-Za-z0-9{_SUB}{_SUP}]+)?)",
    rf"(?:[A-Z][a-z]?[{_SUB}]*[{_SUP}]+[⁺⁻])",
    # Hyphenated / slashed scientific abbreviations: UV-Vis, NF-κB, m/z
    rf"(?:[A-Za-z0-9α-ωΑ-Ωμµ]+(?:[-–/@][A-Za-z0-9α-ωΑ-Ωμµ{_SUP}{_SUB}]+)+)",
]
ATOMIC_RE = re.compile("|".join(ATOMIC_PATTERNS))

# Suspicious ASCII degradations (advisory warnings — never silently override exact user input!)
ASCII_DEGRADATION_RULES = [
    (re.compile(r"\bu(m|M|g|L|mol|s|A|W)\b"), "ASCII 'u' prefix in unit (verify if 'μ' U+03BC is intended)"),
    (re.compile(r"\b\d+\s*oC\b|\bdegC\b"), "ASCII 'oC'/'degC' (verify if '°C' is intended)"),
    (re.compile(r"\+/-"), "ASCII '+/-' (verify if '±' is intended)"),
    (re.compile(r"(?<![<=\-])->(?![>])"), "ASCII '->' (verify if '→' is intended)"),
    (re.compile(r"\b[A-Za-z]+\^[+\-]?\d+\b"), "Caret superscript '^' (verify if rendered superscript is intended)"),
]

# Scientific qualifiers to guard against accidental truncation
QUALIFIER_RE = re.compile(
    r"\([^()]{1,60}\)|\[[^\[\]]{1,40}\]|（[^（）]{1,40}）"
    r"|\b(?:in\s+vitro|in\s+vivo|in\s+situ|ex\s+vivo|vs\.?|at\s+\d+\s*[°A-Za-z]+)\b"
    r"|[pPnN]\s*[=<>≤≥]\s*\d+(?:\.\d+)?|R[²2]\s*=\s*\d+(?:\.\d+)?|mean\s*±\s*(?:SD|SEM)",
    re.IGNORECASE,
)


def visual_width(text: str) -> float:
    """Estimate visual width of a single line in normalized em-units (CJK-aware)."""
    w = 0.0
    for ch in text:
        if CJK_RE.match(ch) or CJK_PUNCT_RE.match(ch):
            w += 1.88
        elif ch in SUPER_SUB_CHARS:
            w += 0.65
        elif ch in "ilI1.,:;'|! ":
            w += 0.48
        elif ch in "MWmwΩΔΣ@#%":
            w += 1.18
        elif "A" <= ch <= "Z":
            w += 1.08
        else:
            w += 0.90
    return round(w, 2)


def max_line_width(text: str) -> float:
    lines = (text or "").replace("\r\n", "\n").split("\n")
    return max((visual_width(ln) for ln in lines), default=0.0)


def extract_scientific_symbols(text: str) -> List[str]:
    found: List[str] = []
    # Capture compound unit / formula tokens first, then individual special symbols
    for m in ATOMIC_RE.finditer(text):
        tok = m.group(0).strip()
        if any(c in ALL_SCI_SYMBOLS for c in tok) and tok not in found:
            found.append(tok)
    for ch in text:
        if ch in ALL_SCI_SYMBOLS and ch not in found:
            found.append(ch)
    return found


def extract_qualifiers(text: str) -> List[str]:
    return [m.group(0).strip() for m in QUALIFIER_RE.finditer(text or "") if m.group(0).strip()]


def tokenize_atomic(text: str) -> List[str]:
    """Split text into wrappable tokens while keeping atomic scientific units intact."""
    s = re.sub(r"[ \t]+", " ", (text or "").strip())
    if not s:
        return []
    tokens: List[str] = []
    pos = 0
    for m in ATOMIC_RE.finditer(s):
        if m.start() > pos:
            tokens.extend(_split_plain_segment(s[pos : m.start()]))
        tokens.append(m.group(0).strip())
        pos = m.end()
    if pos < len(s):
        tokens.extend(_split_plain_segment(s[pos:]))
    return [t for t in tokens if t]


def _split_plain_segment(seg: str) -> List[str]:
    """Split non-atomic text: spaces for Latin, natural chunks for CJK respecting punctuation."""
    out: List[str] = []
    for chunk in re.split(r"\s+", seg.strip()):
        if not chunk:
            continue
        if CJK_RE.search(chunk) and len(chunk) > 4:
            # Break long CJK run into small atomic clusters (attaching forbidden-start punct to previous char)
            buf = ""
            for ch in chunk:
                if ch in FORBIDDEN_LINE_START:
                    if buf:
                        buf += ch
                        out.append(buf)
                        buf = ""
                    elif out:
                        out[-1] += ch
                    else:
                        out.append(ch)
                elif ch in FORBIDDEN_LINE_END:
                    if buf:
                        out.append(buf)
                    buf = ch
                else:
                    buf += ch
                    # Split at 2-char CJK boundaries when buf has >= 2 CJK chars and no open bracket
                    if len(buf) >= 2 and not any(c in FORBIDDEN_LINE_END for c in buf):
                        if CJK_RE.match(ch):
                            out.append(buf)
                            buf = ""
            if buf:
                if len(buf) == 1 and buf in FORBIDDEN_LINE_START and out:
                    out[-1] += buf
                else:
                    out.append(buf)
        else:
            out.append(chunk)
    return out


def _join_tokens(tokens: List[str]) -> str:
    """Re-join tokens with spaces between Latin/number neighbors, no extra space between CJK neighbors."""
    if not tokens:
        return ""
    res = tokens[0]
    for tok in tokens[1:]:
        prev_c = res[-1]
        next_c = tok[0]
        if (
            CJK_RE.match(prev_c) or CJK_PUNCT_RE.match(prev_c)
        ) and (
            CJK_RE.match(next_c) or CJK_PUNCT_RE.match(next_c)
        ):
            res += tok
        elif prev_c in FORBIDDEN_LINE_END or next_c in FORBIDDEN_LINE_START:
            res += tok
        else:
            res += " " + tok
    return res


def balanced_wrap(text: str, max_width: float, max_lines: int = 2) -> str:
    """
    Wrap single-language text into 1..max_lines balanced lines while respecting
    indivisible scientific tokens and Chinese 避头尾 punctuation rules.
    """
    clean = re.sub(r"[ \t]+", " ", (text or "").strip())
    if not clean or "\n" in clean:
        return clean
    total_w = visual_width(clean)
    if total_w <= max_width or max_lines <= 1:
        return clean

    tokens = tokenize_atomic(clean)
    if len(tokens) <= 1:
        return clean

    # Try 2-line balanced split first if 2 lines suffice
    if max_lines >= 2 and total_w <= max_width * 2.08:
        best_split = None
        best_cost = float("inf")
        for i in range(1, len(tokens)):
            l1 = _join_tokens(tokens[:i])
            l2 = _join_tokens(tokens[i:])
            if not l1 or not l2:
                continue
            if l2[0] in FORBIDDEN_LINE_START or l1[-1] in FORBIDDEN_LINE_END:
                continue
            w1, w2 = visual_width(l1), visual_width(l2)
            # Penalize overflow heavily, orphan trailing lines moderately, and width imbalance gently
            overflow = max(0.0, w1 - max_width) * 8.0 + max(0.0, w2 - max_width) * 8.0
            orphan = 6.0 if (len(l2) <= 2 or w2 < 3.5) else 0.0
            # Slight bonus for breaking cleanly before an opening parenthesis
            paren_bonus = -1.2 if l2.startswith(("(", "（", "[")) else 0.0
            cost = abs(w1 - w2) + overflow + orphan + paren_bonus
            if cost < best_cost:
                best_cost = cost
                best_split = (l1, l2)
        if best_split:
            return f"{best_split[0]}\n{best_split[1]}"

    # General greedy-balanced wrap up to max_lines
    target_per_line = max(max_width * 0.92, total_w / max_lines)
    lines: List[List[str]] = [[]]
    for tok in tokens:
        cand = _join_tokens(lines[-1] + [tok])
        if (
            lines[-1]
            and visual_width(cand) > target_per_line
            and len(lines) < max_lines
            and tok[0] not in FORBIDDEN_LINE_START
            and _join_tokens(lines[-1])[-1] not in FORBIDDEN_LINE_END
        ):
            lines.append([tok])
        else:
            lines[-1].append(tok)
    return "\n".join(_join_tokens(ln) for ln in lines if ln)


def assemble_bilingual(
    target_zh: str,
    target_en: str,
    target_language: str,
    bilingual_style: str = "stacked",
    max_width: float = 26.0,
) -> Tuple[str, str]:
    """
    Assemble canonical bilingual text and wrapped layout obeying locked order.
    Returns (flat_canonical_text, wrapped_display_text).
    """
    zh = (target_zh or "").strip()
    en = (target_en or "").strip()
    en_first = target_language == "en-zh"
    primary, secondary = (en, zh) if en_first else (zh, en)

    if not primary:
        return secondary, balanced_wrap(secondary, max_width, max_lines=2)
    if not secondary:
        return primary, balanced_wrap(primary, max_width, max_lines=2)

    if bilingual_style == "inline":
        flat = f"{primary} ({secondary})"
        if visual_width(flat) <= max_width:
            return flat, flat
        # Wrap gracefully between primary and parenthetical secondary
        return flat, f"{primary}\n({secondary})"

    # Default stacked bilingual: primary line(s) on top, secondary line(s) underneath
    flat = f"{primary}\n{secondary}"
    p_wrap = balanced_wrap(primary, max_width, max_lines=2)
    s_wrap = balanced_wrap(secondary, max_width * 1.12, max_lines=2)
    return flat, f"{p_wrap}\n{s_wrap}"


def check_bbox_proximity(labels: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Detect nearby or overlapping target label bounding boxes (in [0..1000] space)."""
    risks: List[Dict[str, Any]] = []
    boxed = [l for l in labels if isinstance(l.get("bbox_1000"), list) and len(l["bbox_1000"]) == 4]
    for i in range(len(boxed)):
        a = boxed[i]
        ax1, ay1, ax2, ay2 = [float(v) for v in a["bbox_1000"]]
        for j in range(i + 1, len(boxed)):
            b = boxed[j]
            bx1, by1, bx2, by2 = [float(v) for v in b["bbox_1000"]]
            dx = max(0.0, max(bx1 - ax2, ax1 - bx2))
            dy = max(0.0, max(by1 - ay2, ay1 - by2))
            dist = round(math.hypot(dx, dy), 1)
            if dist < 28.0:
                risks.append({
                    "pair": [a["id"], b["id"]],
                    "min_gap_1000": dist,
                    "severity": "high" if dist < 12.0 else "medium",
                    "advice": (
                        f"Labels {a['id']} and {b['id']} are only {dist}/1000 apart; "
                        "coordinate expansion directions (e.g. opposite vertical/horizontal offsets) to avoid collision."
                    ),
                })
    return risks


def _norm_compare(text: str) -> str:
    return re.sub(r"\s+", " ", (text or "").replace("\r\n", "\n")).strip()


def plan_single_label(
    raw: Dict[str, Any],
    idx: int,
    target_language: str,
    default_bilingual_style: str,
    global_font_spec: Dict[str, Any],
) -> Dict[str, Any]:
    lid = str(raw.get("id") or f"L{idx:02d}")
    orig = str(raw.get("original_text") or "").strip()
    target_zh = str(raw.get("target_zh") or "").strip()
    target_en = str(raw.get("target_en") or "").strip()
    explicit_target = str(raw.get("target_text") or "").strip()
    universal_token = bool(raw.get("universal_token", False))
    bilingual_style = str(raw.get("bilingual_style") or default_bilingual_style or "stacked")
    keep_explicit_breaks = bool(raw.get("preserve_explicit_breaks", "\n" in explicit_target))

    bbox = raw.get("bbox_1000")
    box_w_1000 = None
    if isinstance(bbox, list) and len(bbox) == 4:
        box_w_1000 = max(1.0, float(bbox[2]) - float(bbox[0]))

    # Determine target width budget in em-units
    orig_w = max(visual_width(orig), 6.0) if orig else 14.0
    if raw.get("max_line_em"):
        max_line_em = float(raw["max_line_em"])
    elif box_w_1000 is not None:
        # Heuristic: ~15-30 em depending on box width fraction of canvas
        max_line_em = max(14.0, min(36.0, box_w_1000 * 0.14))
    else:
        max_line_em = max(18.0, min(30.0, orig_w * 1.45))

    blocking_errors: List[str] = []
    warnings: List[str] = []

    # Build canonical target text and wrapped version
    if target_language in ("bilingual", "zh-en", "en-zh"):
        if target_zh or target_en:
            flat_target, wrapped = assemble_bilingual(
                target_zh, target_en, target_language, bilingual_style, max_line_em
            )
            source_auth = flat_target
        elif explicit_target:
            flat_target = explicit_target
            source_auth = explicit_target
            wrapped = explicit_target if keep_explicit_breaks else balanced_wrap(explicit_target, max_line_em, max_lines=3)
        else:
            flat_target, wrapped, source_auth = "", "", ""
            blocking_errors.append("MISSING_TARGET_TEXT: neither target_text nor target_zh/target_en provided.")
    else:
        if explicit_target:
            flat_target = explicit_target
        elif target_language == "zh" and target_zh:
            flat_target = target_zh
        elif target_language == "en" and target_en:
            flat_target = target_en
        else:
            flat_target = ""
            blocking_errors.append(f"MISSING_TARGET_TEXT for locked language '{target_language}'.")
        source_auth = str(raw.get("source_authoritative_text") or flat_target)
        wrapped = flat_target if keep_explicit_breaks else balanced_wrap(flat_target, max_line_em, max_lines=2)

    # 1. Strict Language Lock Audit
    has_cjk = bool(CJK_RE.search(flat_target) or CJK_PUNCT_RE.search(flat_target))
    has_latin = bool(LATIN_WORD_RE.search(flat_target))
    if target_language == "en" and has_cjk:
        blocking_errors.append(
            "LANGUAGE_LOCK_VIOLATION: target_language is 'en' (English-only) but target text contains CJK characters."
        )
    elif target_language == "zh":
        if not has_cjk and not universal_token and flat_target:
            if UNIVERSAL_SCI_RE.match(flat_target) and len(flat_target) <= 18:
                universal_token = True
            else:
                warnings.append(
                    "LANGUAGE_CHECK: target_language is 'zh' but label has no CJK characters; confirm if intentional scientific term/code."
                )
    elif target_language in ("bilingual", "zh-en", "en-zh") and flat_target:
        if not universal_token:
            if not has_cjk or not has_latin:
                warnings.append(
                    "BILINGUAL_INCOMPLETE: bilingual mode expected both Chinese and English parts; mark universal_token=true if pure formula/value."
                )
            elif "\n" in wrapped:
                first_line = wrapped.split("\n", 1)[0]
                first_has_cjk = bool(CJK_RE.search(first_line))
                if target_language == "zh-en" and not first_has_cjk:
                    blocking_errors.append("INCONSISTENT_BILINGUAL_ORDER: expected Chinese on first line (zh-en).")
                if target_language == "en-zh" and first_has_cjk:
                    blocking_errors.append("INCONSISTENT_BILINGUAL_ORDER: expected English on first line (en-zh).")

    # 2. Qualifier & Verbatim Preservation Audit
    src_qualifiers = extract_qualifiers(source_auth)
    missing_qualifiers = [q for q in src_qualifiers if _norm_compare(q) not in _norm_compare(wrapped)]
    if missing_qualifiers:
        blocking_errors.append(f"QUALIFIER_DROPPED: scientific qualifiers missing after formatting: {missing_qualifiers}")
    if source_auth and _norm_compare(source_auth) != _norm_compare(wrapped):
        # Allow CJK-space normalization differences, flag actual character loss
        s_compact = re.sub(r"\s+", "", source_auth)
        w_compact = re.sub(r"\s+", "", wrapped)
        if s_compact != w_compact:
            blocking_errors.append(
                f"VERBATIM_MISMATCH: wrapped text altered characters relative to authoritative source ({source_auth!r} -> {wrapped!r})."
            )

    # 3. Scientific Symbols & ASCII Degradation Advisories
    sci_symbols = extract_scientific_symbols(flat_target)
    for pat, msg in ASCII_DEGRADATION_RULES:
        if pat.search(flat_target):
            warnings.append(f"SYMBOL_ADVISORY: {msg} (keep verbatim if explicitly mandated by input).")

    # 4. Expansion Ratio & Layout Strategy
    new_total_w = visual_width(re.sub(r"\s+", " ", flat_target))
    new_max_line_w = max_line_width(wrapped)
    line_count = len([ln for ln in wrapped.split("\n") if ln.strip()])
    expansion_ratio = round(new_total_w / max(orig_w, 4.0), 2)

    if target_language in ("bilingual", "zh-en", "en-zh") and not universal_token:
        if expansion_ratio > 2.35 or line_count >= 3:
            strategy = "bilingual_multi_line_stack_with_clearance"
        elif bilingual_style == "inline":
            strategy = "bilingual_inline_compact"
        else:
            strategy = "bilingual_two_line_stack"
    else:
        if expansion_ratio <= 1.25 and line_count == 1:
            strategy = "in_place_single_line"
        elif expansion_ratio <= 2.15 or line_count == 2:
            strategy = "balanced_two_line_wrap"
        else:
            strategy = "whitespace_shift_or_leader"

    if expansion_ratio > 2.2:
        warnings.append(
            f"HIGH_EXPANSION ({expansion_ratio}x): check surrounding graphics carefully; prefer semantic wrap + slight whitespace offset with intact leader line over excessive font shrinking."
        )

    # Font specification (merge global + per-label)
    font_spec = dict(global_font_spec)
    if isinstance(raw.get("font_spec"), dict):
        font_spec.update(raw["font_spec"])
    if target_language in ("bilingual", "zh-en", "en-zh") and not universal_token:
        font_spec.setdefault("primary_scale", "100%")
        font_spec.setdefault("secondary_scale", "85%")
        font_spec.setdefault("line_height", "1.18")
    else:
        font_spec.setdefault("line_height", "1.15")

    # Build character spotlight for image-edit prompt accuracy
    spotlight: List[str] = []
    for sym in sci_symbols:
        if len(sym) == 1:
            spotlight.append(f"'{sym}' (U+{ord(sym):04X})")
        else:
            spotlight.append(f"'{sym}'")
    if CJK_RE.search(flat_target):
        cjk_phrases = re.findall(r"[\u4e00-\u9fff]{2,}", flat_target)
        for ph in cjk_phrases[:6]:
            spotlight.append(f"CJK:'{ph}'")

    return {
        "id": lid,
        "region_hint": str(raw.get("region_hint") or ""),
        "anchor_object": str(raw.get("anchor_object") or ""),
        "bbox_1000": bbox if isinstance(bbox, list) and len(bbox) == 4 else None,
        "safe_expansion_direction": str(raw.get("safe_expansion_direction") or "auto_whitespace"),
        "error_types": list(raw.get("error_types") or []),
        "original_text": orig,
        "target_zh": target_zh,
        "target_en": target_en,
        "target_text": flat_target,
        "wrapped_text": wrapped,
        "lines": [ln for ln in wrapped.split("\n") if ln.strip()],
        "line_count": line_count,
        "universal_token": universal_token,
        "scientific_symbols": sci_symbols,
        "qualifiers_verified": src_qualifiers,
        "character_spotlight": spotlight,
        "original_visual_width_em": round(orig_w, 2),
        "target_visual_width_em": round(new_total_w, 2),
        "max_line_width_em": round(new_max_line_w, 2),
        "expansion_ratio": expansion_ratio,
        "layout_strategy": strategy,
        "alignment": str(raw.get("alignment") or "match_original"),
        "font_spec": font_spec,
        "blocking_errors": blocking_errors,
        "warnings": warnings,
    }


def bootstrap_spec_from_case(case: Dict[str, Any]) -> Dict[str, Any]:
    """Draft edits_spec.json skeleton from common case.json label keys."""
    labels_out: List[Dict[str, Any]] = []
    raw_list = None
    for k in ("labels", "target_labels", "replacements", "edits", "label_map", "glossary", "bilingual_table"):
        val = case.get(k)
        if isinstance(val, list) and val:
            raw_list = val
            break
        if isinstance(val, dict) and val:
            raw_list = [{"original_text": ok, "target_text": ov} for ok, ov in val.items()]
            break

    if raw_list:
        for i, item in enumerate(raw_list, 1):
            if not isinstance(item, dict):
                continue
            labels_out.append({
                "id": str(item.get("id") or f"L{i:02d}"),
                "region_hint": str(item.get("region") or item.get("location") or item.get("position") or ""),
                "anchor_object": str(item.get("target") or item.get("object") or item.get("anchor_object") or ""),
                "bbox_1000": item.get("bbox_1000"),
                "original_text": str(item.get("original") or item.get("original_text") or item.get("old") or item.get("wrong") or ""),
                "target_text": str(item.get("target_text") or item.get("replacement") or item.get("correct") or item.get("new") or ""),
                "target_zh": str(item.get("zh") or item.get("target_zh") or item.get("chinese") or ""),
                "target_en": str(item.get("en") or item.get("target_en") or item.get("english") or ""),
                "error_types": list(item.get("error_types") or []),
            })

    return {
        "case_id": case.get("case_id", ""),
        "target_language": case.get("target_language") or case.get("language") or "en",
        "bilingual_style": "stacked",
        "font_spec": {
            "latin_family": "match_original_sans_serif",
            "cjk_family": "Noto Sans CJK SC / Source Han Sans",
            "color": "match_original",
        },
        "protected_non_target": [
            "All plot curves, data points, error bars, molecular/schematic structures, icons, and fills",
            "All arrows, leader-line anchor points, and directional relationships",
            "All non-target labels, panel letters, axes, ticks, and legends not listed in edits",
        ],
        "labels": labels_out,
    }


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="Audit scientific labels and compute G04 typography plan.")
    ap.add_argument("--spec", help="Path to /app/work/edits_spec.json")
    ap.add_argument("--out", required=True, help="Output path for label_plan.json (or bootstrapped edits_spec.json)")
    ap.add_argument("--case", default="", help="Optional path to /input/case.json")
    ap.add_argument("--bootstrap-from-case", action="store_true", help="Bootstrap edits_spec.json from --case")
    args = ap.parse_args(argv)

    if args.bootstrap_from_case:
        if not args.case:
            sys.stderr.write("ERROR: --bootstrap-from-case requires --case\n")
            return 1
        case = read_json(args.case)
        spec = bootstrap_spec_from_case(case)
        write_json(args.out, spec)
        print(json.dumps({"bootstrapped": args.out, "label_count": len(spec["labels"])}, ensure_ascii=False, indent=2))
        return 0

    if not args.spec:
        sys.stderr.write("ERROR: --spec is required unless --bootstrap-from-case is used\n")
        return 1

    spec = read_json(args.spec)
    target_language = str(spec.get("target_language") or "en").strip().lower()
    if target_language not in ("en", "zh", "bilingual", "zh-en", "en-zh"):
        sys.stderr.write(f"ERROR: unsupported target_language={target_language!r}; expected en|zh|bilingual|zh-en|en-zh\n")
        return 1

    bilingual_style = str(spec.get("bilingual_style") or "stacked")
    global_font = spec.get("font_spec") if isinstance(spec.get("font_spec"), dict) else {}

    planned_labels = [
        plan_single_label(item, i, target_language, bilingual_style, global_font)
        for i, item in enumerate(spec.get("labels", []), 1)
        if isinstance(item, dict)
    ]

    proximity_risks = check_bbox_proximity(planned_labels)
    total_blocking = sum(len(l["blocking_errors"]) for l in planned_labels)
    total_warnings = sum(len(l["warnings"]) for l in planned_labels) + len(proximity_risks)

    plan = {
        "schema_version": "g04-label-plan/v1",
        "case_id": spec.get("case_id", ""),
        "source_image": spec.get("source_image", ""),
        "output_image_name": spec.get("output_image_name", ""),
        "target_language": target_language,
        "bilingual_style": bilingual_style,
        "font_spec": global_font,
        "protected_non_target": spec.get("protected_non_target", []),
        "summary": {
            "label_count": len(planned_labels),
            "blocking_error_count": total_blocking,
            "warning_count": total_warnings,
            "proximity_risk_count": len(proximity_risks),
            "multi_pass_recommended": len(planned_labels) > 8 or len(proximity_risks) >= 2,
        },
        "proximity_risks": proximity_risks,
        "labels": planned_labels,
    }

    write_json(args.out, plan)
    print(json.dumps(plan["summary"], ensure_ascii=False, indent=2))
    if total_blocking > 0:
        sys.stderr.write(f"ERROR: {total_blocking} blocking label audit errors found; fix edits_spec.json before generating.\n")
        for l in planned_labels:
            for err in l["blocking_errors"]:
                sys.stderr.write(f"  [{l['id']}] {err}\n")
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
