#!/usr/bin/env python3
"""evidence_audit.py — Deterministic verification of claims, figures, numbers/units, narrative, and speaker notes."""
from __future__ import annotations

import re
import unicodedata
from typing import Any

_REF_FIG_RE = re.compile(r"\b(?:Extended\s+Data\s+|Supplementary\s+)?(?:Fig(?:ure)?\.?|图)\s*([A-Za-z]?\d+)\b", re.I)
_REF_TAB_RE = re.compile(r"\b(?:Extended\s+Data\s+|Supplementary\s+)?(?:Table|Tab\.?|表)\s*([A-Za-z]?\d+)\b", re.I)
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
    ("nm", "μm"),
    ("nm", "um"),
    ("ms", "s"),
    ("mg", "g"),
    ("kev", "ev"),
    ("mev", "ev"),
]


def _norm_text(s: str) -> str:
    s = unicodedata.normalize("NFKC", s).lower()
    s = s.replace("\u00ad", "").replace("−", "-").replace("–", "-").replace("—", "-")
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
) -> dict[str, Any]:
    """Run comprehensive scientific, evidence, visual-type, numeric, narrative, and speaker-note checks."""
    blocks = paper_index.get("blocks", [])
    block_by_anchor = {b["anchor"]: b for b in blocks}
    vis_reg = paper_index.get("visual_registry", [])

    # Build normalized lookup for paper's real figures & tables
    real_figs: dict[str, dict[str, Any]] = {}
    real_tabs: dict[str, dict[str, Any]] = {}
    for v in vis_reg:
        m = re.search(r"([A-Za-z]?\d+)$", v.get("ref_id", ""))
        key = m.group(1).lower() if m else v.get("ref_id", "").lower()
        if v.get("kind") == "figure":
            real_figs[key] = v
            real_figs[v.get("ref_id", "").lower()] = v
        else:
            real_tabs[key] = v
            real_tabs[v.get("ref_id", "").lower()] = v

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

            bullet_texts: list[str] = []
            for key in ("bullets", "right_bullets"):
                for b in sl.get(key) or []:
                    bt = b if isinstance(b, str) else str(b.get("text", ""))
                    if bt.strip():
                        bullet_texts.append(bt.strip())
            if len(bullet_texts) > 6:
                sl_warnings.append(f"Too many bullets ({len(bullet_texts)} > 6); split or compress for readability.")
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

        # 4. Phantom figure/table reference check + Schematic vs Experimental Data guard
        if vis_reg:
            for m in _REF_FIG_RE.finditer(full_slide_text):
                num = m.group(1).lower()
                if num not in real_figs:
                    sl_errors.append(f"Phantom figure reference '{m.group(0)}' not found in paper's visual registry ({[v['ref_id'] for v in vis_reg if v['kind']=='figure']}).")
            for m in _REF_TAB_RE.finditer(full_slide_text):
                num = m.group(1).lower()
                if num not in real_tabs:
                    sl_errors.append(f"Phantom table reference '{m.group(0)}' not found in paper's visual registry ({[v['ref_id'] for v in vis_reg if v['kind']=='table']}).")

        embedded_types: list[str] = []
        for f in sl.get("figures") or []:
            if not isinstance(f, dict):
                continue
            rid = str(f.get("ref_id") or "").strip()
            vtype = str(f.get("visual_type") or "").strip().lower()
            if rid and vis_reg:
                mnum = re.search(r"([A-Za-z]?\d+)$", rid)
                k = mnum.group(1).lower() if mnum else rid.lower()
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
            if vtype:
                embedded_types.append(vtype)

        if embedded_types and all(vt == "schematic_or_diagram" for vt in embedded_types):
            has_schematic_only = True
        if has_schematic_only and not has_quant_visual_ev and _QUANT_CLAIM_CUES.search(vis_text):
            sl_warnings.append("Slide embeds only a schematic/diagram while making quantitative performance claims; add quantitative text/table evidence or clarify schematic role.")

        # 5. Numeric & unit fidelity check
        if not is_cover and not is_section and slide_source_corpus:
            corpus_norm = _norm_text("\n".join(slide_source_corpus))
            all_paper_norm = _norm_text("\n".join(b["text"] for b in blocks))
            nums = _extract_meaningful_numbers(vis_text)
            ungrounded_nums: list[str] = []
            unit_warnings: list[str] = []
            for num_s, unit in nums:
                raw_token = f"{num_s}{unit}".strip()
                in_cited = (num_s in corpus_norm) or (num_s.lstrip("+") in corpus_norm)
                in_paper = in_cited or (num_s in all_paper_norm)
                if not in_cited:
                    if in_paper:
                        sl_warnings.append(f"Number '{raw_token}' appears in paper but not in this slide's cited anchors; add its exact source anchor.")
                    else:
                        ungrounded_nums.append(raw_token)
                elif unit:
                    # Check common dangerous unit swaps (e.g., % vs percentage points, mV vs V)
                    for u1, u2 in _UNIT_CONFLICTS:
                        if unit == u1 and (f"{num_s} {u2}" in corpus_norm or f"{num_s}{u2}" in corpus_norm) and (f"{num_s}{u1}" not in corpus_norm and f"{num_s} {u1}" not in corpus_norm):
                            unit_warnings.append(f"Possible unit mismatch for {raw_token}: cited source uses '{u2}'.")
                        elif unit == u2 and (f"{num_s}{u1}" in corpus_norm) and (u2 not in corpus_norm):
                            unit_warnings.append(f"Possible unit mismatch for {raw_token}: cited source uses '{u1}'.")
            if ungrounded_nums:
                sl_warnings.append(f"Ungrounded numeric value(s) on slide not matched verbatim in paper: {ungrounded_nums[:8]} — verify exact digits/rounding/derived arithmetic.")
            sl_warnings.extend(unit_warnings)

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
                if overlap_ratio > 0.65:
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
        if not (stages_seen & kws) and not any(k in all_titles_blob for k in kws):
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
