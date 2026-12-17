#!/usr/bin/env python3
"""evidence_audit.py — Deterministic verification of claims, figures, numbers/units, narrative, and speaker notes."""
from __future__ import annotations

import re
import unicodedata
from pathlib import Path
from typing import Any

from contract_utils import FIGURE_LAYOUT_ROLES, resolve_figure_image_path

_REF_FIG_RE = re.compile(
    r"(?<![A-Za-z])((?:Extended\s+Data\s+|Supplementary\s+|S))?(?:Fig(?:ure)?s?\.?|图)\s*([A-Za-z]?\d+)(?:[a-z](?![A-Za-z0-9]))?",
    re.I,
)
_REF_TAB_RE = re.compile(
    r"(?<![A-Za-z])((?:Extended\s+Data\s+|Supplementary\s+|S))?(?:Tables?|Tabs?\.?|表)\s*([A-Za-z]?\d+)(?:[a-z](?![A-Za-z0-9]))?",
    re.I,
)
_QUANT_RE = re.compile(
    r"(?<![A-Za-z0-9_])([+-]?\d+(?:\.\d+)?)\s*"
    r"(%|pp|percentage\s+points?|×|x|ms|s|min|h|hz|khz|mhz|ghz|ev|kev|mev|gev|mv|v|ma|a|nm|um|μm|mm|cm|m|"
    r"mg|g|kg|ml|l|mol|mmol|k|°c|db|bleu|rouge|f1|auc|rmse|mae|mflops|gflops|tflops|params|m|b|k)?(?![A-Za-z0-9_])",
    re.I,
)
_GENERIC_TITLES = {
    "introduction", "background", "related work", "method", "methodology", "methods",
    "approach", "model", "experiments", "experiment", "results", "evaluation",
    "discussion", "conclusion", "conclusions", "summary", "abstract", "overview",
    "引言", "背景", "相关工作", "方法", "模型", "实验", "结果", "讨论", "结论", "总结", "摘要", "概述",
}
_QUANT_CLAIM_CUES = re.compile(
    r"\b(outperform|surpass|improv|gain|achiev|reduc|faster|higher|lower|better|sota|state-of-the-art|significant|p\s*<|"
    r"accuracy|bleu|f1|error|yield|efficiency)\b|(优于|提升|降低|超过|达到|显著|准确率|效率|误差)",
    re.I,
)
_COMPARATIVE_CUES = re.compile(
    r"\b(outperform|compared\s+to|compared\s+with|versus|vs\.?|baseline|prior\s+work|previous\s+method|sota)\b|"
    r"(对比|相比|优于|基线|前人|现有方法)",
    re.I,
)
_UNIT_CONFLICTS = [
    ("%", "percentage points"),
    ("%", "pp"),
    ("mv", "v"),
    ("ma", "a"),
    ("nm", "μm"),
    ("nm", "um"),
    ("μm", "mm"),
    ("um", "mm"),
    ("mm", "cm"),
    ("cm", "m"),
    ("ms", "s"),
    ("mg", "g"),
    ("g", "kg"),
    ("ml", "l"),
    ("mmol", "mol"),
    ("kev", "ev"),
    ("mev", "ev"),
    ("gev", "mev"),
    ("khz", "hz"),
    ("mhz", "ghz"),
]


def _has_num_with_unit(corpus_lower: str, num_s: str, unit_lower: str) -> bool:
    """Boundary-aware match of '<num> [± err] <unit>' inside lowercased normalized corpus."""
    if not unit_lower:
        return False
    u_pat = re.escape(unit_lower).replace(r"\ ", r"\s+")
    if unit_lower == "percentage points":
        u_pat = r"percentage\s+points?"
    trail = r"(?![a-z0-9_])"
    cands = [num_s]
    if num_s.startswith("+"):
        cands.append(num_s[1:])
    for cand in cands:
        pat = rf"(?<![\d.]){re.escape(cand)}(?:\s*(?:±|\+/-)\s*\d+(?:\.\d+)?)?\s*{u_pat}{trail}"
        if re.search(pat, corpus_lower):
            return True
    return False


_DECREASE_CUES = re.compile(
    r"\b(decreas\w*|reduc\w*|drop\w*|lower\w*|down|suppress\w*|attenuat\w*|declin\w*|fall\w*|cut\w*|less)\b|"
    r"(下降|降低|减少|抑制|衰减|缩减|降幅)",
    re.I,
)
_SUPP_PREFIX_WINDOW_RE = re.compile(
    r"(?:supplementary|extended\s+data|supporting\s+information|\bsi\b|appendix|补充|附图|附表)",
    re.I,
)
_RANGE_EXPAND_RE = re.compile(
    r"(?<![A-Za-z])(?:Extended\s+Data\s+|Supplementary\s+|S)?(?:Fig(?:ure)?s?\.?|Tables?|Tabs?\.?|图|表)\s*(\d+)\s*(?:[-–~]|and|&|,)\s*(\d+)\b",
    re.I,
)
_SCALE_WORD_MAP = {
    "thousand": 1e3,
    "万": 1e4,
    "million": 1e6,
    "亿": 1e8,
    "billion": 1e9,
    "万亿": 1e12,
    "trillion": 1e12,
}
_SCALE_WORD_RE = re.compile(
    r"(?<![A-Za-z0-9_.])(\d+(?:,\d{3})*(?:\.\d+)?)\s*(万亿|亿|万|thousand|million|billion|trillion)(?![A-Za-z0-9_])",
    re.I,
)
_SCALE_SHORT_RE = re.compile(
    r"(?<![A-Za-z0-9_.])(\d+(?:,\d{3})*(?:\.\d+)?)([MB])(?![A-Za-z0-9_])"
)
_SCI_TEN_RE = re.compile(
    r"(?<![A-Za-z0-9_.])(?:(\d+(?:\.\d+)?)\s*[×x*]\s*)?10\s*(?:\^\{?|\*\*)\s*([1-9]\d?)\}?|(?<![A-Za-z0-9_.])(\d+(?:\.\d+)?)[eE]\+?([1-9]\d?)(?![A-Za-z0-9_])"
)
_BIG_INT_RE = re.compile(r"(?<![A-Za-z0-9_.])(\d{1,3}(?:,\d{3})+|\d{5,15})(?![A-Za-z0-9_.])")


def _extract_scale_magnitudes(text: str) -> set[float]:
    """Extract numeric magnitudes from English/Chinese scale words (10 million <-> 1000 万, 100 million <-> 1 亿)."""
    mags: set[float] = set()
    for m in _SCALE_WORD_RE.finditer(text):
        try:
            base = float(m.group(1).replace(",", ""))
            mult = _SCALE_WORD_MAP.get(m.group(2).lower(), 0.0)
            if mult > 0:
                mags.add(base * mult)
        except ValueError:
            pass
    for m in _SCALE_SHORT_RE.finditer(text):
        try:
            base = float(m.group(1).replace(",", ""))
            mult = 1e6 if m.group(2) == "M" else 1e9
            mags.add(base * mult)
        except ValueError:
            pass
    for m in _SCI_TEN_RE.finditer(text):
        try:
            if m.group(2):
                exp = int(m.group(2))
                if 3 <= exp <= 15:
                    coef = float(m.group(1)) if m.group(1) else 1.0
                    mags.add(coef * (10.0 ** exp))
            elif m.group(4):
                exp = int(m.group(4))
                if 3 <= exp <= 15:
                    mags.add(float(m.group(3)) * (10.0 ** exp))
        except ValueError:
            pass
    for m in _BIG_INT_RE.finditer(text):
        try:
            v = float(m.group(1).replace(",", ""))
            if 1e3 <= v <= 1e15:
                mags.add(v)
        except ValueError:
            pass
    return mags


def _slide_num_scale_magnitudes(vis_text: str, unsigned_num: str) -> list[float]:
    """Return all scale-multiplied magnitudes attached to unsigned_num inside vis_text."""
    out: list[float] = []
    esc = re.escape(unsigned_num)
    for m in re.finditer(rf"(?<![A-Za-z0-9_.]){esc}\s*(万亿|亿|万|thousand|million|billion|trillion)(?![A-Za-z0-9_])", vis_text, re.I):
        try:
            mult = _SCALE_WORD_MAP.get(m.group(1).lower(), 0.0)
            if mult > 0:
                out.append(float(unsigned_num) * mult)
        except ValueError:
            pass
    for m in re.finditer(rf"(?<![A-Za-z0-9_.]){esc}([MB])(?![A-Za-z0-9_])", vis_text):
        try:
            mult = 1e6 if m.group(1) == "M" else 1e9
            out.append(float(unsigned_num) * mult)
        except ValueError:
            pass
    return out


def _mag_matches_set(val: float, ref_set: set[float]) -> bool:
    for r in ref_set:
        if abs(val - r) <= max(1.0, abs(r)) * 1e-4:
            return True
    return False


def _norm_text(s: str) -> str:
    s = unicodedata.normalize("NFKC", s).lower()
    s = s.replace("\u00ad", "").replace("−", "-").replace("–", "-").replace("—", "-")
    # Normalize Lancet/journal interpunct decimal points like "1·59" -> "1.59" (preserve spaced "2.3 · 1019")
    s = re.sub(r"(?<=\d)[·・](?=\d)", ".", s)
    s = re.sub(r"\s+", " ", s)
    return s.strip()


def _tokenize_content(s: str) -> list[str]:
    low = _norm_text(s)
    latin = [w for w in re.findall(r"[a-z0-9][a-z0-9._%-]*", low) if len(w) >= 3]
    cjk_chars = re.findall(r"[\u4e00-\u9fff]", low)
    cjk_bigrams = [cjk_chars[i] + cjk_chars[i + 1] for i in range(len(cjk_chars) - 1)]
    return latin + cjk_bigrams


def _visible_slide_text(slide: dict[str, Any]) -> str:
    parts = [str(slide.get("title") or ""), str(slide.get("subtitle") or ""), str(slide.get("key_takeaway") or "")]
    for key in ("bullets", "right_bullets"):
        for b in slide.get(key) or []:
            if isinstance(b, str):
                parts.append(b)
            elif isinstance(b, dict):
                if b.get("bold_prefix"):
                    parts.append(str(b["bold_prefix"]))
                if b.get("text"):
                    parts.append(str(b["text"]))
    tbl = slide.get("table")
    if isinstance(tbl, dict):
        parts.extend(str(h) for h in tbl.get("headers") or [])
        for row in tbl.get("rows") or []:
            parts.extend(str(c) for c in row)
        if tbl.get("caption"):
            parts.append(str(tbl["caption"]))
    for f in slide.get("figures") or []:
        if isinstance(f, dict) and f.get("caption"):
            parts.append(str(f["caption"]))
    return "\n".join(p for p in parts if p)


def _notes_text(slide: dict[str, Any]) -> str:
    ns = slide.get("notes_structured")
    if isinstance(ns, dict):
        vals: list[str] = []
        for k in ("opening_transition", "key_emphasis", "conditions_and_caveats", "qa_backup"):
            v = ns.get(k)
            if isinstance(v, list):
                vals.extend(str(x) for x in v)
            elif v:
                vals.append(str(v))
        if vals:
            return "\n".join(vals)
    return str(slide.get("speaker_notes") or "")


def _quote_matches_block(quote: str, block_text: str) -> bool:
    nq = _norm_text(quote)
    nb = _norm_text(block_text)
    if not nq or len(nq) < 4:
        return False
    if nq in nb:
        return True
    # Strip punctuation and check again (handles PDF ligatures/punctuation variance)
    nq2 = re.sub(r"[^\w\u4e00-\u9fff]+", "", nq)
    nb2 = re.sub(r"[^\w\u4e00-\u9fff]+", "", nb)
    if len(nq2) >= 8 and nq2 in nb2:
        return True
    # High token recall fallback (>= 82% of distinctive tokens in block)
    q_toks = _tokenize_content(nq)
    if len(q_toks) >= 5:
        b_set = set(_tokenize_content(nb))
        hit = sum(1 for t in q_toks if t in b_set)
        return (hit / len(q_toks)) >= 0.82
    return False


def _find_suggested_anchor(quote: str, blocks: list[dict[str, Any]]) -> str | None:
    for blk in blocks:
        if _quote_matches_block(quote, blk["text"]):
            return blk["anchor"]
    return None


def _extract_meaningful_numbers(text: str) -> list[tuple[str, str]]:
    """Extract scientific measurements/metrics while filtering figure/table/page/section IDs and years."""
    cleaned = re.sub(
        r"\b(?:Extended\s+Data\s+|Supplementary\s+)?(?:S?Fig(?:ure)?s?\.?|S?Tables?|Tabs?\.?|Eq(?:uation)?\.?|Sec(?:tion)?\.?|Slide|pp?\.|图|表|式|第)\s*\(?\s*\d+(?:[.\-–~]\d+)*[a-zA-Z]?\s*\)?",
        " ",
        text,
        flags=re.I,
    )
    # Strip chemical/unit superscripts like "cm-2", "h-1", "s-1", "mol-1"
    cleaned = re.sub(r"(?<=[A-Za-z])[-−]\d+\b", " ", cleaned)
    out: list[tuple[str, str]] = []
    for m in _QUANT_RE.finditer(cleaned):
        num_str = m.group(1)
        unit = (m.group(2) or "").strip()
        try:
            val = float(num_str)
        except ValueError:
            continue
        # Ignore bare years (1950..2035) without units and tiny bare counting integers (0..10 without decimals/unit)
        if not unit and "." not in num_str and num_str.isdigit():
            iv = int(num_str)
            if 1950 <= iv <= 2035 or iv <= 10:
                continue
        if unit or "." in num_str or abs(val) > 10 or num_str.startswith(("+", "-")):
            out.append((num_str, unit.lower()))
    return out


def _has_verbatim_dump(slide_bullets: list[str], blocks: list[dict[str, Any]]) -> list[str]:
    """Detect raw paragraph copying (>=18 consecutive English words or >=42 consecutive CJK chars)."""
    hits: list[str] = []
    corpus = [_norm_text(b["text"]) for b in blocks]
    for b in slide_bullets:
        nb = _norm_text(b)
        words = nb.split()
        if len(words) >= 18:
            probe = " ".join(words[:18])
            if any(probe in c for c in corpus):
                hits.append(b[:100])
                continue
        cjk = "".join(re.findall(r"[\u4e00-\u9fff]", nb))
        if len(cjk) >= 42:
            probe_zh = cjk[:42]
            if any(probe_zh in "".join(re.findall(r"[\u4e00-\u9fff]", c)) for c in corpus):
                hits.append(b[:80])
    return hits


def audit_deck_plan(
    deck_plan: dict[str, Any],
    paper_index: dict[str, Any],
    constraints: dict[str, Any],
    work_dir: Path | None = None,
) -> dict[str, Any]:
    """Run comprehensive scientific, evidence, visual-type, numeric, narrative, and speaker-note checks."""
    blocks = paper_index.get("blocks", [])
    block_by_anchor = {b["anchor"]: b for b in blocks}
    vis_reg = paper_index.get("visual_registry", [])

    # Build normalized lookup for primary paper's real figures & tables vs companion/supplementary visuals
    real_figs: dict[str, dict[str, Any]] = {}
    real_tabs: dict[str, dict[str, Any]] = {}
    supp_figs: set[str] = set()
    supp_tabs: set[str] = set()
    for v in vis_reg:
        raw_rid = v.get("raw_ref_id") or v.get("ref_id", "")
        is_comp = bool(v.get("doc_id")) or bool(re.match(r"^(?:Extended\s+Data|Supplementary)\b", raw_rid, re.I))
        m = re.search(r"([A-Za-z]?\d+)$", raw_rid)
        key = m.group(1).lower() if m else raw_rid.lower()
        if v.get("kind") == "figure":
            if is_comp:
                supp_figs.add(key)
                supp_figs.add(raw_rid.lower())
                supp_figs.add(v.get("ref_id", "").lower())
            else:
                real_figs[key] = v
                real_figs[raw_rid.lower()] = v
                real_figs[v.get("ref_id", "").lower()] = v
        else:
            if is_comp:
                supp_tabs.add(key)
                supp_tabs.add(raw_rid.lower())
                supp_tabs.add(v.get("ref_id", "").lower())
            else:
                real_tabs[key] = v
                real_tabs[raw_rid.lower()] = v
                real_tabs[v.get("ref_id", "").lower()] = v

    paper_mentioned_figs: set[str] = set()
    paper_mentioned_tabs: set[str] = set()
    for blk in blocks:
        btxt = blk.get("text", "")
        for m in _REF_FIG_RE.finditer(btxt):
            paper_mentioned_figs.add(m.group(2).lower())
        for m in _REF_TAB_RE.finditer(btxt):
            paper_mentioned_tabs.add(m.group(2).lower())
        # Expand plural/range mentions like "Supplementary Figs. 16 and 17" or "Figs. 16-18"
        for rm in _RANGE_EXPAND_RE.finditer(btxt):
            lo, hi = int(rm.group(1)), int(rm.group(2))
            is_tab_rng = bool(re.search(r"(?:table|tab|表)", rm.group(0), re.I))
            target_set = paper_mentioned_tabs if is_tab_rng else paper_mentioned_figs
            target_set.add(str(lo))
            target_set.add(str(hi))
            if 0 < hi - lo <= 12:
                for num_i in range(lo, hi + 1):
                    target_set.add(str(num_i))

    slides = deck_plan.get("slides", [])
    n_slides = len(slides)
    s_min = constraints.get("slide_count_min")
    s_max = constraints.get("slide_count_max")
    dur_min = float(constraints.get("duration_minutes") or 12.0)

    errors: list[dict[str, Any]] = []
    warnings: list[dict[str, Any]] = []
    slide_reports: list[dict[str, Any]] = []

    anchors_checked = 0
    anchors_ok = 0
    anchors_failed = 0
    total_time_sec = 0.0
    stages_seen: set[str] = set()

    # 1. Slide count constraint check
    if isinstance(s_min, int) and n_slides < s_min:
        errors.append({"code": "slide_count_below_min", "detail": f"Deck has {n_slides} slides < minimum {s_min}."})
    if isinstance(s_max, int) and n_slides > s_max:
        errors.append({"code": "slide_count_above_max", "detail": f"Deck has {n_slides} slides > maximum {s_max}."})

    for idx, sl in enumerate(slides, start=1):
        role = str(sl.get("layout_role") or "")
        stage = str(sl.get("narrative_stage") or "").lower()
        if stage:
            stages_seen.add(stage)
        title = str(sl.get("title") or "").strip()
        is_cover = (idx == 1 or role == "title_slide" or stage in ("title", "cover"))
        is_section = (role == "section_header" or stage == "section")

        vis_text = _visible_slide_text(sl)
        notes_txt = _notes_text(sl)
        full_slide_text = vis_text + "\n" + notes_txt

        # Time allocation accumulation
        ns = sl.get("notes_structured") if isinstance(sl.get("notes_structured"), dict) else {}
        tsec = ns.get("time_allocation_sec")
        if isinstance(tsec, (int, float)) and tsec > 0:
            total_time_sec += float(tsec)

        sl_errors: list[str] = []
        sl_warnings: list[str] = []

        # 2. Assertion-evidence title & density checks
        if not is_cover and not is_section:
            if title.lower().rstrip(":.：") in _GENERIC_TITLES:
                sl_warnings.append(f"Generic topic title '{title}'; rewrite as a concise slide-level claim/assertion.")

            left_bullets: list[str] = []
            right_bullets_txt: list[str] = []
            for b in sl.get("bullets") or []:
                bt = b if isinstance(b, str) else str(b.get("text", ""))
                if bt.strip():
                    left_bullets.append(bt.strip())
            for b in sl.get("right_bullets") or []:
                bt = b if isinstance(b, str) else str(b.get("text", ""))
                if bt.strip():
                    right_bullets_txt.append(bt.strip())
            bullet_texts = left_bullets + right_bullets_txt
            if len(left_bullets) > 5 or len(right_bullets_txt) > 5:
                sl_warnings.append(
                    f"Too many bullets in one column (left={len(left_bullets)}, right={len(right_bullets_txt)}, limit <= 5 per column); split or compress for readability."
                )
            elif len(bullet_texts) > 6:
                sl_warnings.append(f"Too many total bullets ({len(bullet_texts)} > 6 across columns); split or compress for readability.")
            for bt in bullet_texts:
                en_words = len(re.findall(r"[A-Za-z0-9_-]+", bt))
                cjk_chars = len(re.findall(r"[\u4e00-\u9fff]", bt))
                if en_words > 34 or cjk_chars > 68:
                    sl_warnings.append(f"Long bullet ({en_words} words / {cjk_chars} CJK chars): '{bt[:55]}...' — rewrite into crisp spoken phrase.")
            dumps = _has_verbatim_dump(bullet_texts, blocks)
            if dumps:
                sl_warnings.append(f"Possible verbatim paragraph copy from paper detected ({len(dumps)} bullet(s)); synthesize into concise slide phrases.")

        # 3. Evidence anchor & verbatim quote checks
        ev_list = sl.get("evidence") or []
        verified_ev: list[dict[str, Any]] = []
        slide_source_corpus: list[str] = []
        has_quant_visual_ev = False
        has_schematic_only = False
        attributions_present: set[str] = set()

        if not is_cover and not is_section and not ev_list:
            sl_errors.append("Missing slide evidence mapping (every content slide must anchor to paper blocks/figures/tables).")

        for ev in ev_list:
            if not isinstance(ev, dict):
                continue
            anchors_checked += 1
            anc = str(ev.get("anchor") or "").strip()
            quote = str(ev.get("quote") or "").strip()
            attr = str(ev.get("attribution") or "").strip().lower()
            ev_type = str(ev.get("evidence_type") or "").strip().lower()
            if attr:
                attributions_present.add(attr)
            else:
                sl_warnings.append(f"Evidence {anc or ev.get('ref_id')} missing attribution ('this_work'|'prior_work'|'baseline').")

            blk = block_by_anchor.get(anc)
            loc_ok = blk is not None
            q_ok = bool(blk and quote and _quote_matches_block(quote, blk["text"]))
            sugg = None
            if loc_ok:
                slide_source_corpus.append(blk["text"])
            if quote:
                slide_source_corpus.append(quote)
            if loc_ok and q_ok:
                anchors_ok += 1
                vstat = "ok"
            elif loc_ok and not quote:
                anchors_failed += 1
                vstat = "missing_quote"
                sl_warnings.append(f"Anchor {anc} exists but lacks verbatim quote for content verification.")
            else:
                anchors_failed += 1
                vstat = "failed"
                sugg = _find_suggested_anchor(quote, blocks) if quote else None
                hint = f" (matching block found at {sugg})" if sugg else ""
                sl_errors.append(f"Evidence anchor verification failed for {anc!r}{hint}.")

            if ev_type in ("experimental_or_quantitative_plot", "table_quantitative", "quantitative_text"):
                has_quant_visual_ev = True
            verified_ev.append({
                "anchor": anc,
                "ref_id": ev.get("ref_id"),
                "page": blk["page"] if blk else ev.get("page"),
                "attribution": attr or "unspecified",
                "evidence_type": ev_type or "text",
                "location_exists": loc_ok,
                "quote_matched": q_ok,
                "verified": vstat,
                "suggested_anchor": sugg,
            })

        # 4. Phantom figure/table reference check (works even when visual_registry is empty; also inspects evidence[].ref_id)
        ev_ref_blob = "\n".join(str(ev.get("ref_id") or "") for ev in ev_list if isinstance(ev, dict))
        ref_scan_text = full_slide_text + "\n" + ev_ref_blob
        seen_phantom: set[tuple[str, str]] = set()
        for m in _REF_FIG_RE.finditer(ref_scan_text):
            ctx_before = ref_scan_text[max(0, m.start() - 36):m.start()]
            is_supp = bool((m.group(1) or "").strip()) or bool(_SUPP_PREFIX_WINDOW_RE.search(ctx_before))
            num = m.group(2).lower()
            valid = (num in real_figs) if (real_figs and not is_supp) else (num in real_figs or num in supp_figs or num in paper_mentioned_figs)
            if not valid and ("fig", num) not in seen_phantom:
                seen_phantom.add(("fig", num))
                known = [v["ref_id"] for v in vis_reg if v["kind"] == "figure"] if vis_reg else sorted(paper_mentioned_figs)
                sl_errors.append(f"Phantom figure reference '{m.group(0)}' not found in paper's visual registry or text (known={known}).")
        for m in _REF_TAB_RE.finditer(ref_scan_text):
            ctx_before = ref_scan_text[max(0, m.start() - 36):m.start()]
            is_supp = bool((m.group(1) or "").strip()) or bool(_SUPP_PREFIX_WINDOW_RE.search(ctx_before))
            num = m.group(2).lower()
            valid = (num in real_tabs) if (real_tabs and not is_supp) else (num in real_tabs or num in supp_tabs or num in paper_mentioned_tabs)
            if not valid and ("tab", num) not in seen_phantom:
                seen_phantom.add(("tab", num))
                known = [v["ref_id"] for v in vis_reg if v["kind"] == "table"] if vis_reg else sorted(paper_mentioned_tabs)
                sl_errors.append(f"Phantom table reference '{m.group(0)}' not found in paper's visual registry or text (known={known}).")

        embedded_types: list[str] = []
        raw_figs = [f for f in (sl.get("figures") or []) if isinstance(f, dict)]
        if role in FIGURE_LAYOUT_ROLES and not raw_figs:
            sl_errors.append(
                f"Slide declares figure layout_role '{role}' but has no figures[] entries; add a valid figure with 'image_path' or change layout_role."
            )
        for f_idx, f in enumerate(raw_figs, start=1):
            rid = str(f.get("ref_id") or "").strip()
            vtype = str(f.get("visual_type") or "").strip().lower()
            rpath, _rsrc, rerr = resolve_figure_image_path(f, work_dir=work_dir, visual_registry=vis_reg)
            if rpath is None:
                sl_errors.append(
                    f"Declared figure #{f_idx} ({rid or 'unnamed'}) cannot resolve to a valid image file ({rerr}); provide an existing 'image_path' (or cropped asset)."
                )
            if rid:
                mnum = re.search(r"([A-Za-z]?\d+)$", rid)
                k = mnum.group(1).lower() if mnum else rid.lower()
                if vis_reg:
                    reg_entry = real_figs.get(k) or real_figs.get(rid.lower()) or real_tabs.get(k)
                    if reg_entry is None:
                        sl_errors.append(f"Embedded figure ref_id '{rid}' does not exist in paper visual_registry.")
                    else:
                        slide_source_corpus.append(reg_entry.get("caption", ""))
                        reg_vt = reg_entry.get("auto_visual_type", "")
                        if reg_vt == "schematic_or_diagram" and vtype == "experimental_or_quantitative_plot":
                            sl_errors.append(f"Visual type mismatch on {rid}: paper caption indicates schematic/diagram, but slide labeled it experimental_or_quantitative_plot.")
                        if not vtype:
                            vtype = reg_vt
                elif k not in paper_mentioned_figs and k not in paper_mentioned_tabs:
                    sl_errors.append(f"Embedded figure ref_id '{rid}' not found in paper text or visual_registry.")
            if vtype:
                embedded_types.append(vtype)

        if embedded_types and all(vt == "schematic_or_diagram" for vt in embedded_types):
            has_schematic_only = True
        if has_schematic_only and not has_quant_visual_ev and _QUANT_CLAIM_CUES.search(vis_text):
            sl_warnings.append("Slide embeds only a schematic/diagram while making quantitative performance claims; add quantitative text/table evidence or clarify schematic role.")

        # 5. Numeric & unit fidelity check
        if not is_cover and not is_section and slide_source_corpus:
            raw_cited_blob = "\n".join(slide_source_corpus)
            raw_all_blob = "\n".join(b["text"] for b in blocks)
            corpus_norm = _norm_text(raw_cited_blob)
            all_paper_norm = _norm_text(raw_all_blob)
            corpus_nocomma = re.sub(r"(?<=\d),(?=\d)", "", corpus_norm)
            paper_nocomma = re.sub(r"(?<=\d),(?=\d)", "", all_paper_norm)
            cited_scale_mags = _extract_scale_magnitudes(raw_cited_blob)
            paper_scale_mags: set[float] | None = None
            nums = _extract_meaningful_numbers(vis_text)
            ungrounded_nums: list[str] = []
            unit_errors: list[str] = []
            declared_notes_blob = _norm_text(
                str(sl.get("derived_numbers_note") or "") + " " + " ".join(str(x) for x in (deck_plan.get("uncertainty_declared") or []))
            )
            for num_s, unit in nums:
                raw_token = f"{num_s}{unit}".strip()
                unsigned = num_s.lstrip("+-")
                # Build exact + harmless trailing-zero decimal variants (e.g. "25.0" <-> "25", "0.50" <-> "0.5")
                num_variants = {num_s, num_s.lstrip("+")}
                if "." in unsigned:
                    trimmed = unsigned.rstrip("0").rstrip(".")
                    if trimmed:
                        num_variants.add(trimmed)
                elif unsigned.isdigit():
                    num_variants.add(f"{unsigned}.0")
                in_cited = any((v in corpus_norm or v in corpus_nocomma) for v in num_variants)
                in_paper = in_cited or any((v in all_paper_norm or v in paper_nocomma) for v in num_variants)
                # Accept signed decrease notation like "-87.7%" when source states "decrease of 87.7%"
                if not in_cited and num_s.startswith("-") and unsigned in corpus_norm:
                    if _DECREASE_CUES.search(corpus_norm) or _DECREASE_CUES.search(vis_text):
                        in_cited = True
                        in_paper = True
                elif not in_paper and num_s.startswith("-") and unsigned in all_paper_norm:
                    if _DECREASE_CUES.search(all_paper_norm) or _DECREASE_CUES.search(vis_text):
                        in_paper = True
                # Accept exact Chinese/English scale equivalents (e.g., "1000 万" <-> "10 million", "1 亿" <-> "100 million", "10M")
                if not in_cited and (not unit or unit in ("m", "b")):
                    slide_mags = _slide_num_scale_magnitudes(vis_text, unsigned)
                    if slide_mags:
                        if any(_mag_matches_set(sm, cited_scale_mags) for sm in slide_mags):
                            in_cited = True
                            in_paper = True
                        else:
                            if paper_scale_mags is None:
                                paper_scale_mags = _extract_scale_magnitudes(raw_all_blob)
                            if any(_mag_matches_set(sm, paper_scale_mags) for sm in slide_mags):
                                in_paper = True
                if not in_cited:
                    if in_paper:
                        sl_warnings.append(f"Number '{raw_token}' appears in paper but not in this slide's cited anchors; add its exact source anchor.")
                    else:
                        ungrounded_nums.append(raw_token)
                if unit and in_paper:
                    # Symmetric, boundary-aware unit conflict check (e.g. mV vs V, % vs pp, nm vs μm)
                    check_corpus = corpus_norm if in_cited else all_paper_norm
                    probe_num = unsigned if (num_s.startswith("-") and num_s not in check_corpus and unsigned in check_corpus) else num_s
                    for u1, u2 in _UNIT_CONFLICTS:
                        if unit == u1 and _has_num_with_unit(check_corpus, probe_num, u2) and not _has_num_with_unit(check_corpus, probe_num, u1):
                            unit_errors.append(f"Unit mismatch for '{num_s} {u1}': source reports '{probe_num} {u2}'.")
                        elif unit == u2 and _has_num_with_unit(check_corpus, probe_num, u1) and not _has_num_with_unit(check_corpus, probe_num, u2):
                            unit_errors.append(f"Unit mismatch for '{num_s} {u2}': source reports '{probe_num} {u1}'.")
            if ungrounded_nums:
                unexplained = [tok for tok in ungrounded_nums if tok.lower() not in declared_notes_blob]
                if unexplained:
                    sl_errors.append(
                        f"Ungrounded numeric value(s) on slide not found in paper: {unexplained[:8]} — verify exact digits/units or document derivation in derived_numbers_note / uncertainty_declared."
                    )
                else:
                    sl_warnings.append(f"Derived/declared numeric value(s) not verbatim in paper: {ungrounded_nums[:8]}.")
            sl_errors.extend(unit_errors)

        # 6. Attribution check for comparative claims
        if not is_cover and _COMPARATIVE_CUES.search(vis_text):
            if not (attributions_present & {"baseline", "prior_work", "external_dataset"}) and len(ev_list) > 0:
                sl_warnings.append("Comparative claim detected; ensure baseline/prior-work numbers are explicitly attributed ('baseline' or 'prior_work') so others' results are not confused with this paper's.")

        # 7. Speaker notes presence & anti-parrot check
        if not notes_txt.strip():
            sl_errors.append("Missing speaker notes; every slide must include non-repetitive presenter guidance.")
        else:
            v_toks = set(_tokenize_content(vis_text))
            n_toks = _tokenize_content(notes_txt)
            if len(n_toks) < (6 if is_cover else 15):
                sl_warnings.append("Speaker notes are very brief; add transition, emphasis, caveats, and Q&A backup.")
            if not is_cover and len(n_toks) >= 12 and v_toks:
                overlap_ratio = sum(1 for t in n_toks if t in v_toks) / len(n_toks)
                if overlap_ratio > 0.80:
                    sl_errors.append(f"Speaker notes severely parrot slide text (token overlap {overlap_ratio:.0%} > 80%); rewrite notes to explain transitions, context, and caveats instead of copying bullets.")
                elif overlap_ratio > 0.65:
                    sl_warnings.append(f"Speaker notes closely repeat slide text (token overlap {overlap_ratio:.0%} > 65%); rewrite notes to explain transitions, context, and caveats instead of parroting bullets.")

        for e in sl_errors:
            errors.append({"slide_number": idx, "code": "slide_error", "detail": e})
        for w in sl_warnings:
            warnings.append({"slide_number": idx, "code": "slide_warning", "detail": w})

        slide_reports.append({
            "slide_number": idx,
            "title": title,
            "narrative_stage": stage or "unspecified",
            "evidence_verified": verified_ev,
            "errors": sl_errors,
            "warnings": sl_warnings,
        })

    # 8. Narrative spine completeness check
    required_arc = [
        ("problem_or_motivation", {"problem", "motivation", "background", "gap", "context"}),
        ("method_or_approach", {"method", "approach", "architecture", "framework", "mechanism", "design"}),
        ("results_or_evidence", {"results", "experiments", "evaluation", "evidence", "ablation", "findings"}),
        ("limitations_or_conclusion", {"limitations", "discussion", "conclusion", "takeaway", "summary", "future"}),
    ]
    missing_arc: list[str] = []
    all_titles_blob = " ".join(str(s.get("title", "")).lower() for s in slides)
    for label, kws in required_arc:
        stage_hit = any(any(k in st for k in kws) for st in stages_seen)
        if not stage_hit and not any(k in all_titles_blob for k in kws):
            missing_arc.append(label)
    if missing_arc:
        warnings.append({"code": "incomplete_narrative_arc", "detail": f"Deck narrative spine may be missing stage(s): {missing_arc}."})

    # 9. Pacing check against duration_minutes
    target_sec = dur_min * 60.0
    if total_time_sec > 0:
        ratio = total_time_sec / max(1.0, target_sec)
        if ratio < 0.72 or ratio > 1.28:
            warnings.append({
                "code": "pacing_mismatch",
                "detail": f"Total speaker note time allocation is {int(total_time_sec)}s vs target {int(target_sec)}s ({dur_min} min).",
            })

    return {
        "passed": len(errors) == 0,
        "slides_checked": n_slides,
        "anchors_checked": anchors_checked,
        "anchors_ok": anchors_ok,
        "anchors_failed": anchors_failed,
        "missing_narrative_stages": missing_arc,
        "total_allocated_time_sec": int(round(total_time_sec)),
        "target_time_sec": int(round(target_sec)),
        "errors": errors,
        "warnings": warnings,
        "slide_reports": slide_reports,
    }
