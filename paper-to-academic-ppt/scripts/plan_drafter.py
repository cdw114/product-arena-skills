#!/usr/bin/env python3
"""plan_drafter.py — Deterministic evidence-grounded academic deck_plan.draft.json generator."""
from __future__ import annotations

import re
import unicodedata
from pathlib import Path
from typing import Any

from contract_utils import _is_valid_image_file
from evidence_audit import audit_deck_plan

_BOILERPLATE_RE = re.compile(
    r"(?:electronic\s+reprint|original\s+content\s+from\s+this\s+work|creative\s+commons\s+attribution|"
    r"powered\s+by\s+tcpdf|downloaded\s+from|please\s+cite\s+the\s+original|published\s+under\s+the\s+following\s+license|"
    r"copyright\s+and\s+other\s+intellectual|reprints\s+and\s+permissions|peer\s+review\s+information|"
    r"publisher'?s\s+note|check\s+for\s+updates|received\s+\d{4}|accepted\s+\d{4}|open\s+access\s+this\s+article|"
    r"author\s+contributions|competing\s+interests|funding\s+information|data\s+availability\s+statement)",
    re.I,
)
_REF_SEC_RE = re.compile(
    r"\b(references|bibliography|acknowledg(?:e)?ments?|author\s+contributions?|competing\s+interests?|"
    r"funding|data\s+availability|code\s+availability|online\s+content|extended\s+data|supplementary\s+information|"
    r"ethics|declarations?|additional\s+information)\b|(参考文献|致谢|作者贡献|利益冲突)",
    re.I,
)
_INTRO_SEC_RE = re.compile(
    r"\b(introduction|background|motivation|problem|overview|preliminaries|related\s+work)\b|(引言|背景|动机|概述|相关工作)",
    re.I,
)
_METHOD_SEC_RE = re.compile(
    r"\b(method|methodology|approach|architecture|model|framework|design|algorithm|pipeline|protocol|"
    r"observation|imaging|training|setup|fabrication|synthesis|data\s+generation|symbolic)\b|"
    r"(方法|模型|架构|框架|设计|算法|实验流程|观测|成像|制备)",
    re.I,
)
_RESULT_SEC_RE = re.compile(
    r"\b(result|experiment|evaluation|performance|fiducial|accuracy|benchmark|finding|scaling|analysis|"
    r"parameter|measurement|characterization|stability|surface\s+code|repetition\s+code)\b|"
    r"(结果|实验|评估|性能|基准|表征|稳定性|分析)",
    re.I,
)
_COMPARE_SEC_RE = re.compile(
    r"\b(ablation|comparison|survey|sensitivity|variation|baseline|generalization|validation|synthetic)\b|"
    r"(消融|对比|灵敏度|基线|验证|泛化)",
    re.I,
)
_LIMIT_SEC_RE = re.compile(
    r"\b(discussion|limitation|conclusion|outlook|future|summary|caveat|impact|perspective)\b|"
    r"(讨论|局限|结论|展望|总结|不足)",
    re.I,
)
_CAPTION_START_RE = re.compile(
    r"^(?:Extended\s+Data\s+|Supplementary\s+)?(?:Fig(?:ure)?\.?|Table|Tab\.?|图|表)\s*[A-Za-z]?\d+\s*[:.：|—–\-]\s*",
    re.I,
)
_LEAD_CAP_NOISE_RE = re.compile(
    r"^(?:(?:Extended\s+Data\s+|Supplementary\s+)?(?:Fig(?:ure)?\.?|Table|Tab\.?|图|表)\s*)?[A-Za-z]?\d+\s*[|.:：—–\-]\s*",
    re.I,
)
_ABBREV_PROTECT_RE = re.compile(
    r"\b(Fig|Figs|Ref|Refs|Tab|Tabs|Eq|Eqs|Sec|Secs|al|vs|No|Vol|Dr|Prof|approx|ca|pp|p|e\.g|i\.e)\.",
    re.I,
)
_DANGLING_TAIL_WORDS = {
    "a", "an", "the", "of", "in", "on", "to", "for", "with", "by", "at", "from",
    "and", "or", "as", "that", "which", "who", "whose", "where", "when", "if",
    "is", "are", "was", "were", "be", "been", "being", "has", "have", "had",
    "can", "could", "will", "would", "may", "might", "should", "must",
    "such", "because", "since", "while", "although", "though", "whereas",
    "through", "into", "onto", "over", "under", "below", "above", "between",
    "among", "without", "within", "about", "against", "across", "towards", "toward",
    "unable", "able", "both", "not", "also", "very", "its", "their", "our", "his", "her",
    "this", "these", "those", "it", "they", "we", "there", "here", "than",
    "translated", "shown", "using", "used", "based", "including", "following", "given",
}
_INLINE_CIT_RE = re.compile(
    r"\s*(?:\([^()]{0,90}(?:et\s+al\.|\b19\d{2}\b|\b20\d{2}\b|ref\.|see\s+section)[^()]{0,60}\)|\[[\d,\s–\-]{1,24}\])",
    re.I,
)
_GENERIC_TITLE_SET = {
    "introduction", "background", "related work", "method", "methodology", "methods",
    "approach", "model", "experiments", "experiment", "results", "evaluation",
    "discussion", "conclusion", "conclusions", "summary", "abstract", "overview",
    "引言", "背景", "相关工作", "方法", "模型", "实验", "结果", "讨论", "结论", "总结", "摘要", "概述",
}


def _clean_one_line(s: str) -> str:
    s = unicodedata.normalize("NFKC", str(s or ""))
    s = s.replace("\u00ad", "").replace("\ufeff", "").replace("\u200b", "")
    s = re.sub(r"[\r\n\t]+", " ", s)
    s = re.sub(r"\s+", " ", s)
    return s.strip()


def _split_sentences(text: str) -> list[str]:
    one = _clean_one_line(text)
    if not one:
        return []
    # Protect academic abbreviations (Fig., Ref., et al., e.g., i.e., Eq., Sec.) from false splits
    protected = _ABBREV_PROTECT_RE.sub(lambda m: m.group(1) + "\x00", one)
    parts = re.split(r"(?<=[.!?。！？])\s+(?=[A-Z0-9\u4e00-\u9fff“(])", protected)
    out: list[str] = []
    for p in parts:
        ps = p.replace("\x00", ".").strip()
        if len(ps) < 20:
            continue
        # Skip column-wrap fragments starting mid-sentence or with stray citation parens like "6,7), ..."
        if re.match(r"^(?:\d[\d,\s–\-]*\)|[a-z]\b)", ps):
            continue
        out.append(ps)
    if not out and len(one) >= 15 and not re.match(r"^(?:\d[\d,\s–\-]*\)|[a-z]\b)", one):
        out.append(one)
    return out


def _strip_dangling_tail(words: list[str], min_len: int = 5) -> list[str]:
    w = list(words)
    while len(w) > min_len:
        last = w[-1].lower().rstrip(",;:.—–-()")
        if not last or last in _DANGLING_TAIL_WORDS or last.endswith("-"):
            w.pop()
            continue
        # Never end on a bare number whose unit was cut off
        if re.fullmatch(r"[+-]?\d+(?:\.\d+)?", last):
            w.pop()
            continue
        break
    return w


def _clean_caption_snippet(caption: str, max_chars: int = 128) -> str:
    """Extract a clean, word-boundary-complete figure caption without leading 'Fig. N |' or mid-word cuts."""
    one = _clean_one_line(caption)
    one = _CAPTION_START_RE.sub("", one).strip()
    one = _LEAD_CAP_NOISE_RE.sub("", one).strip()
    if not one:
        return ""
    sents = _split_sentences(one)
    cand = sents[0] if sents else one
    if len(cand) <= max_chars:
        return cand.rstrip(" ,;:-")
    # Trim strictly on a whitespace word boundary (never inside a word like "gold-me")
    cut = cand[:max_chars]
    if " " in cut:
        cut = cut.rsplit(" ", 1)[0]
    words = _strip_dangling_tail(cut.split(), min_len=4)
    res = " ".join(words).rstrip(" ,;:—–-(")
    if res.count("(") > res.count(")"):
        res = res.rsplit("(", 1)[0].rstrip(" ,;:-")
    return res.strip()


def _is_good_prose_block(blk: dict[str, Any], sec_title: str) -> bool:
    if blk.get("doc_id") or blk.get("is_heading"):
        return False
    if _REF_SEC_RE.search(sec_title):
        return False
    txt = _clean_one_line(blk.get("text", ""))
    if len(txt) < 75:
        return False
    if _BOILERPLATE_RE.search(txt[:260]):
        return False
    if _CAPTION_START_RE.match(txt):
        return False
    # Skip reference bibliography lines like "Akiyama, K., Alberdi, A., ..."
    if re.match(r"^[A-Z][a-zA-Z\-]+,\s+[A-Z]\.(?:\s*[A-Z]\.)?,\s+", txt):
        return False
    # Skip mostly-symbolic / table-dump lines
    letters = len(re.findall(r"[A-Za-z\u4e00-\u9fff]", txt))
    if letters < max(35, int(len(txt) * 0.42)):
        return False
    return True


def _extract_verbatim_quote(block_text: str, max_words: int = 26) -> str:
    """Pick a clean verbatim excerpt directly from block_text so _quote_matches_block always succeeds."""
    one = _clean_one_line(block_text)
    sents = _split_sentences(one)
    chosen = ""
    for s in sents:
        w = s.split()
        if 8 <= len(w) <= 36 or (len(s) >= 24 and len(re.findall(r"[\u4e00-\u9fff]", s)) >= 14):
            chosen = s
            break
    if not chosen:
        chosen = sents[0] if sents else one
    words = chosen.split()
    if len(words) > max_words:
        chosen = " ".join(words[:max_words]).rstrip(",;:—–-(")
    if len(chosen) > 210:
        chosen = chosen[:200].rsplit(" ", 1)[0].rstrip(",;:—–-(")
    return chosen.strip() or one[:120]


def _compress_bullet_phrase(sentence: str, max_words: int = 16, max_chars: int = 118) -> str:
    """Create a crisp non-verbatim slide bullet (<18 consecutive source words, zero mid-word or dangling tails)."""
    s = _clean_one_line(sentence)
    s = _CAPTION_START_RE.sub("", s).strip()
    s = _LEAD_CAP_NOISE_RE.sub("", s).strip()
    s = _INLINE_CIT_RE.sub("", s)
    s = re.sub(r"\s+", " ", s).strip()
    # Remove leading filler adverbs to avoid verbatim paragraph copying
    s = re.sub(
        r"^(?:In\s+this\s+(?:work|paper|study|section),?\s*|Here,?\s*|Furthermore,?\s*|Moreover,?\s*|"
        r"Additionally,?\s*|Specifically,?\s*|In\s+particular,?\s*|However,?\s*|Finally,?\s*|Note\s+that\s+)",
        "",
        s,
        flags=re.I,
    ).strip()
    # Skip stray footnote/citation prefix fragments
    s = re.sub(r"^\d[\d,\s–\-]*\),?\s*", "", s).strip()

    words = s.split()
    if len(words) > max_words:
        # Prefer breaking at a clean clause boundary within 7..max_words
        cut_idx = max_words
        for i in range(min(max_words, len(words) - 1), 6, -1):
            if words[i - 1].endswith((".", ",", ";", ":", "—", "–")):
                cut_idx = i
                break
        if cut_idx < len(words) and re.fullmatch(r"[+-]?\d+(?:\.\d+)?", words[cut_idx - 1]):
            if len(words[cut_idx]) <= 12:
                cut_idx += 1
            else:
                cut_idx -= 1
        words = _strip_dangling_tail(words[:cut_idx], min_len=5)
        s = " ".join(words)
    if len(s) > max_chars:
        if len(re.findall(r"[\u4e00-\u9fff]", s)) > len(s) * 0.3:
            s = s[:48]
        else:
            cut_s = s[:max_chars]
            if " " in cut_s:
                cut_s = cut_s.rsplit(" ", 1)[0]
            s = " ".join(_strip_dangling_tail(cut_s.split(), min_len=4))
    s = s.rstrip(" ,;:—–-(")
    if s.count("(") > s.count(")"):
        s = s.rsplit("(", 1)[0].rstrip(" ,;:-")
    # Re-check dangling tail after parenthesis removal
    if len(re.findall(r"[\u4e00-\u9fff]", s)) <= len(s) * 0.3:
        s = " ".join(_strip_dangling_tail(s.split(), min_len=4)).rstrip(" ,;:—–-(")
    if s and s[0].islower():
        s = s[0].upper() + s[1:]
    return s.strip()


def _make_assertion_title(stage_label: str, sec_title: str, lead_sentence: str, ref_hint: str, is_zh: bool) -> str:
    """Build a concise non-generic assertion title (<= 88 chars) avoiding _GENERIC_TITLES."""
    phrase = _compress_bullet_phrase(lead_sentence, max_words=10, max_chars=66)
    phrase = phrase.rstrip(".")
    # Strip any figure/table mention in title if not matching ref_hint to avoid accidental stray refs
    clean_sec = _clean_one_line(sec_title)
    clean_sec = re.sub(r"^\d+(?:\.\d+)*\.?\s*", "", clean_sec).strip()
    if clean_sec.lower() in _GENERIC_TITLE_SET or len(clean_sec) > 42 or clean_sec.startswith("Front Matter"):
        clean_sec = ""
    if is_zh:
        prefix = stage_label
        if phrase:
            title = f"{prefix}：{phrase}"
        elif clean_sec:
            title = f"{prefix}：{clean_sec}"
        else:
            title = f"{prefix}与关键证据"
    else:
        if phrase and len(phrase.split()) >= 5:
            title = phrase
        elif clean_sec:
            title = f"{stage_label}: {clean_sec}"
        else:
            title = f"{stage_label} from Source Evidence"
    if ref_hint and ref_hint.lower() not in title.lower() and len(title) + len(ref_hint) + 4 <= 88:
        title = f"{title} ({ref_hint})"
    if len(title) > 90:
        title = title[:86].rsplit(" ", 1)[0].rstrip(" ,;:-(")
    if title.lower().rstrip(":.：") in _GENERIC_TITLE_SET:
        title = f"{stage_label}: Key Evidence Summary" if not is_zh else f"{stage_label}：核心证据要点"
    return title


def _select_valid_visuals(paper_index: dict[str, Any]) -> list[dict[str, Any]]:
    """Return primary-document visuals that have real existing cropped PNG assets."""
    out: list[dict[str, Any]] = []
    for v in paper_index.get("visual_registry", []):
        if v.get("doc_id"):
            continue
        crop = v.get("crop") if isinstance(v.get("crop"), dict) else {}
        cp_str = crop.get("crop_path")
        conf = str(crop.get("crop_confidence") or "")
        if not cp_str or conf in ("skipped_limit", "failed", "unavailable_without_pymupdf", "xml_no_raster", "xml_table", "text_source"):
            continue
        cp = Path(str(cp_str))
        if not _is_valid_image_file(cp):
            continue
        w_px = int(crop.get("width_px") or 0)
        h_px = int(crop.get("height_px") or 0)
        if w_px < 160 or h_px < 100:
            continue
        out.append(v)
    return out


def _select_usable_table(
    paper_index: dict[str, Any],
    blocks_by_page: dict[int, list[dict[str, Any]]],
    blocks_by_anchor: dict[str, dict[str, Any]],
) -> tuple[dict[str, Any], list[dict[str, Any]], str] | None:
    """Distill one clean, fully evidence-grounded native table from extracted_tables if available."""
    tables = paper_index.get("extracted_tables") or []
    vis_tabs = [v for v in paper_index.get("visual_registry", []) if v.get("kind") == "table" and not v.get("doc_id")]
    for tab in tables:
        if tab.get("doc_id") or tab.get("low_confidence_single_col"):
            continue
        rows_raw = tab.get("preview_rows") or []
        if len(rows_raw) < 3:
            continue
        # Normalize row lengths and pick header + up to 5 data rows, max 5 columns
        max_c = min(5, max(len(r) for r in rows_raw))
        if max_c < 2:
            continue
        norm_rows: list[list[str]] = []
        for r in rows_raw:
            cells = [_clean_one_line(str(c))[:30] for c in r[:max_c]]
            while len(cells) < max_c:
                cells.append("")
            if sum(1 for c in cells if c) >= 2:
                norm_rows.append(cells)
        if len(norm_rows) < 3:
            continue
        headers = [h if h else f"Col {i + 1}" for i, h in enumerate(norm_rows[0])]
        body_rows = norm_rows[1:6]

        # Gather source blocks on this table's page to ground every table number
        t_page = int(tab.get("page") or 1)
        ref_id = str(tab.get("ref_id") or "").strip()
        ev_blocks: list[dict[str, Any]] = []
        # Match visual registry caption anchor for this table
        matched_vis = next(
            (v for v in vis_tabs if (ref_id and v.get("ref_id") == ref_id) or v.get("page") == t_page),
            None,
        )
        if matched_vis:
            ref_id = matched_vis.get("ref_id") or ref_id or "Table 1"
            cb = blocks_by_anchor.get(matched_vis.get("caption_anchor", ""))
            if cb:
                ev_blocks.append(cb)
        # Also include up to 3 blocks on the same page that contain cell text / numbers (e.g. XML data block or PDF table blocks)
        page_blks = blocks_by_page.get(t_page, [])
        sample_tokens = [c for r in body_rows[:3] for c in r if len(c) >= 2]
        scored_blks: list[tuple[int, dict[str, Any]]] = []
        for pb in page_blks:
            if any(pb["anchor"] == e["anchor"] for e in ev_blocks):
                continue
            ptxt = pb.get("text", "")
            hits = sum(1 for tok in sample_tokens if tok in ptxt)
            if hits >= 2:
                scored_blks.append((hits, pb))
        scored_blks.sort(key=lambda pair: -pair[0])
        for _, sb in scored_blks[:3]:
            ev_blocks.append(sb)
        if not ev_blocks:
            continue

        # Verify all meaningful numbers in headers/rows exist in ev_blocks text so we never emit ungrounded numbers
        ev_blob = _clean_one_line(" ".join(b.get("text", "") for b in ev_blocks)).lower()
        table_blob = " ".join(headers + [c for r in body_rows for c in r])
        nums = re.findall(r"(?<![A-Za-z0-9_])(\d+(?:\.\d+)?)(?![A-Za-z0-9_])", table_blob)
        ungrounded = [n for n in nums if (len(n) > 1 or "." in n) and n not in ev_blob and (int(float(n)) > 10 if "." not in n else True)]
        if ungrounded:
            continue

        cap_str = (matched_vis.get("caption", "")[:110] if matched_vis else str(tab.get("caption") or f"{ref_id or 'Table'} summary")[:110])
        tbl_spec = {
            "headers": headers,
            "rows": body_rows,
            "highlight_row": 0,
            "caption": cap_str,
        }
        return tbl_spec, ev_blocks, (ref_id or f"Table (p.{t_page})")
    return None


def _build_speaker_notes(
    stage_key: str,
    ref_hint: str,
    sec_title: str,
    page_num: int,
    time_sec: int,
    is_zh: bool,
    extra_cue: str = "",
    has_erratum: bool = False,
) -> dict[str, Any]:
    """Generate structured, non-repetitive presenter coaching notes with low token overlap vs slide text."""
    if is_zh:
        transitions = {
            "title": "欢迎各位参加本次学术汇报，接下来将围绕问题动机、核心方法、定量证据与适用边界展开介绍。",
            "problem_gap": "首先明确该研究切入的核心痛点与现有方案的局限，为后续方法设计奠定背景。",
            "method_design": "明确问题后，下面拆解作者提出的核心机制与整体流程构造。",
            "results_main": "下面聚焦最关键的实测数据与核心结果，核验方法是否兑现预期收益。",
            "comparison_ablation": "进一步结合对照实验与敏感性剖析，辨析本文增益来源与各环节贡献。",
            "limitations_discussion": "最后收束全文贡献，并客观说明实验前提、适用范围及尚未解决的开放问题。",
        }
        emphases = {
            "title": "开场用一句话交代论文主题、应用场景与本次汇报的听众重点，不必逐字念副标题。",
            "problem_gap": "口头点出旧范式为何在关键工况下失效，引导听众关注论文试图突破的核心瓶颈。",
            "method_design": f"若右侧展示{ref_hint or '结构图'}，请依次顺着流程箭头讲解模块职责，注意区分示意框图与实测面板。",
            "results_main": f"结合{ref_hint or '核心结果'}重点指出主要指标变化幅度与实验设定，帮助听众快速抓住量级差异。",
            "comparison_ablation": f"讲解{ref_hint or '对比维度'}时明确区分本文方案与前人基线，避免听众混淆不同来源的数据口径。",
            "limitations_discussion": "提醒听众注意结论成立的实验边界与工程外推前提，自然引出后续问答讨论。",
        }
        caveat = f"本页核心依据锚定于原文第 {page_num} 页（{sec_title[:45]}），口头表述请严格保持原始单位与测试条件。"
        if has_erratum and stage_key in ("results_main", "limitations_discussion"):
            caveat += " 特别注意：已索引配套作者勘误（doc2），汇报受影响图表前请同步核对更正说明。"
        qa = f"如遇提问，可快速回查第 {page_num} 页原文段落{('及 ' + ref_hint) if ref_hint else ''}，并结合补充材料核实细节。"
        if extra_cue:
            emphases[stage_key] = emphases[stage_key] + " " + extra_cue
    else:
        transitions = {
            "title": "Welcome everyone; today's briefing walks through the research gap, core methodology, primary evidence, and scope boundaries.",
            "problem_gap": "Let's begin by clarifying why existing approaches fall short and what concrete bottleneck this work targets.",
            "method_design": "With the motivation established, let's unpack the architecture and operational workflow proposed by the authors.",
            "results_main": "Next, let's examine the central empirical evidence to see how the proposed design performs under controlled evaluation.",
            "comparison_ablation": "Now let's compare against established baselines and examine sensitivity across key experimental regimes.",
            "limitations_discussion": "To close, let's weigh the headline takeaway against its operating caveats and open questions for follow-up work.",
        }
        emphases = {
            "title": "Frame the big-picture problem and audience takeaway verbally rather than reading the cover text verbatim.",
            "problem_gap": "Highlight the structural bottleneck that prevented prior pipelines from succeeding under realistic constraints.",
            "method_design": f"Walk listeners through {ref_hint or 'the workflow'} step by step, clearly distinguishing conceptual diagrams from measured plots.",
            "results_main": f"Direct attention to {ref_hint or 'the primary metric'} and call out both magnitude and measurement conditions explicitly.",
            "comparison_ablation": f"Keep attribution crystal clear between this paper's measurements and external baselines while reviewing {ref_hint or 'the comparison'}.",
            "limitations_discussion": "Be transparent about boundary conditions, hardware or sample prerequisites, and what remains unverified.",
        }
        caveat = f"All claims on this slide anchor to page {page_num} ({sec_title[:48]}); keep units, sample scope, and evaluation conditions intact."
        if has_erratum and stage_key in ("results_main", "limitations_discussion"):
            caveat += " Note: an indexed Author Correction (doc2) exists; verify any corrected labels or values before presenting."
        qa = f"For Q&A follow-ups, keep page {page_num}{(' (' + ref_hint + ')') if ref_hint else ''} and companion supplementary material on standby."
        if extra_cue:
            emphases[stage_key] = emphases[stage_key] + " " + extra_cue

    return {
        "opening_transition": transitions.get(stage_key, transitions["results_main"]),
        "key_emphasis": emphases.get(stage_key, emphases["results_main"]),
        "conditions_and_caveats": caveat,
        "qa_backup": qa,
        "time_allocation_sec": int(time_sec),
    }


def _allocate_times(n_slides: int, duration_minutes: float) -> list[int]:
    total_sec = max(60, int(round(duration_minutes * 60.0)))
    if n_slides <= 1:
        return [total_sec]
    cover_sec = min(45, max(25, int(round(total_sec / (n_slides + 1.5)))))
    rem = max(n_slides - 1, total_sec - cover_sec)
    base = rem // (n_slides - 1)
    extra = rem - base * (n_slides - 1)
    times = [cover_sec] + [base + (1 if i < extra else 0) for i in range(n_slides - 1)]
    return times


def draft_deck_plan(
    intake: dict[str, Any],
    paper_index: dict[str, Any],
    template_info: dict[str, Any],
    work_dir: Path | None = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Deterministically assemble an immediately buildable, evidence-grounded deck_plan.draft.json."""
    c = intake.get("constraints") or {}
    lang = str(c.get("language") or "en").lower()
    is_zh = lang in ("zh", "bilingual")
    audience = str(c.get("audience") or ("科研组会" if is_zh else "Academic research seminar"))
    dur_min = float(c.get("duration_minutes") or 10.0)
    s_min = c.get("slide_count_min")
    s_max = c.get("slide_count_max")
    s_target = c.get("slide_count_target")

    # Determine compliant slide count
    if isinstance(s_target, int) and s_target >= 3:
        n_slides = s_target
    else:
        n_slides = max(5, min(9, int(round(dur_min / 1.45))))
    if isinstance(s_min, int):
        n_slides = max(n_slides, s_min)
    if isinstance(s_max, int):
        n_slides = min(n_slides, s_max)
    n_slides = max(4, min(14, n_slides))

    blocks = paper_index.get("blocks", [])
    sections = paper_index.get("sections", [])
    sec_by_id = {s["id"]: s for s in sections}
    blocks_by_anchor = {b["anchor"]: b for b in blocks}
    blocks_by_page: dict[int, list[dict[str, Any]]] = {}
    for b in blocks:
        if not b.get("doc_id"):
            blocks_by_page.setdefault(int(b.get("page") or 1), []).append(b)

    companion_docs = paper_index.get("companion_documents") or []
    has_erratum = any(d.get("role") == "author_correction" for d in companion_docs)
    paper_title = _clean_one_line(paper_index.get("paper_title") or "Untitled Research Paper")

    # Classify candidate prose blocks into narrative buckets
    buckets: dict[str, list[dict[str, Any]]] = {
        "abstract": [],
        "problem": [],
        "method": [],
        "results": [],
        "comparison": [],
        "limitations": [],
        "all_good": [],
    }
    for b in blocks:
        sec_t = str((sec_by_id.get(b.get("section_id", "")) or {}).get("title") or "")
        if not _is_good_prose_block(b, sec_t):
            continue
        buckets["all_good"].append(b)
        txt = b.get("text", "")
        if b.get("section_id") == "S0" or re.search(r"\babstract\b|摘要", sec_t, re.I) or txt.lower().startswith("abstract"):
            buckets["abstract"].append(b)
        if _INTRO_SEC_RE.search(sec_t):
            buckets["problem"].append(b)
        elif _METHOD_SEC_RE.search(sec_t):
            buckets["method"].append(b)
        elif _COMPARE_SEC_RE.search(sec_t):
            buckets["comparison"].append(b)
        elif _RESULT_SEC_RE.search(sec_t):
            buckets["results"].append(b)
        elif _LIMIT_SEC_RE.search(sec_t):
            buckets["limitations"].append(b)

    # Fallback pool splits by document position when section headings are sparse or generic
    all_good = buckets["all_good"] or [b for b in blocks if not b.get("doc_id") and len(_clean_one_line(b.get("text", ""))) >= 25] or blocks
    n_good = len(all_good)
    if not buckets["abstract"] and all_good:
        buckets["abstract"] = all_good[:3]
    if not buckets["problem"] and all_good:
        buckets["problem"] = all_good[: max(2, n_good // 5)]
    if not buckets["method"] and all_good:
        buckets["method"] = all_good[max(0, n_good // 6) : max(2, n_good // 2)]
    if not buckets["results"] and all_good:
        buckets["results"] = all_good[max(0, n_good // 3) : max(2, (4 * n_good) // 5)]
    if not buckets["comparison"] and all_good:
        buckets["comparison"] = buckets["results"][1:] or all_good[max(0, n_good // 2) :]
    if not buckets["limitations"] and all_good:
        buckets["limitations"] = all_good[max(0, (3 * n_good) // 4) :] or all_good[-3:]

    used_anchors: set[str] = set()

    def pick_blocks(bucket_name: str, count: int = 2) -> list[dict[str, Any]]:
        cands = [b for b in buckets.get(bucket_name, []) if b["anchor"] not in used_anchors]
        if len(cands) < count:
            cands.extend(b for b in all_good if b["anchor"] not in used_anchors and b not in cands)
        if not cands:
            cands = list(buckets.get(bucket_name, []) or all_good)
        chosen = cands[:count]
        for ch in chosen:
            used_anchors.add(ch["anchor"])
        return chosen

    # Select real cropped figures and optional distilled native table
    valid_visuals = _select_valid_visuals(paper_index)
    method_figs = [v for v in valid_visuals if v.get("auto_visual_type") in ("schematic_or_diagram", "mixed_schematic_and_data")]
    data_figs = [v for v in valid_visuals if v not in method_figs]
    used_vis_ids: set[str] = set()

    def pop_visual(prefer_kind: str) -> dict[str, Any] | None:
        pool = (method_figs + data_figs) if prefer_kind == "method" else (data_figs + method_figs)
        for v in pool:
            if v["ref_id"] not in used_vis_ids:
                used_vis_ids.add(v["ref_id"])
                return v
        return None

    usable_table = _select_usable_table(paper_index, blocks_by_page, blocks_by_anchor)

    # Plan ordered narrative slots for n_slides
    # Always includes Cover (1), Problem (2), Method (3), Main Results (4), ..., Limitations (N)
    slot_specs: list[tuple[str, str, str]] = [
        ("title", "Cover" if not is_zh else "封面", "abstract"),
        ("problem_gap", "Motivation & Problem" if not is_zh else "研究动机与痛点", "problem"),
        ("method_design", "Core Method" if not is_zh else "核心方法与架构", "method"),
        ("results_main", "Primary Results" if not is_zh else "核心定量结果", "results"),
    ]
    middle_extra = n_slides - 5  # slots between results_main and limitations_discussion
    extra_cycle = [
        ("comparison_ablation", "Comparison & Ablation" if not is_zh else "基线对比与分析", "comparison"),
        ("results_secondary", "Extended Evidence" if not is_zh else "拓展实验证据", "results"),
        ("method_details", "Implementation & Analysis" if not is_zh else "关键机制与细节", "method"),
        ("results_tertiary", "Robustness & Scaling" if not is_zh else "稳健性与尺度验证", "comparison"),
    ]
    for ei in range(max(0, middle_extra)):
        slot_specs.append(extra_cycle[ei % len(extra_cycle)])
    if n_slides >= 5:
        slot_specs.append(("limitations_discussion", "Limitations & Conclusion" if not is_zh else "局限边界与结论", "limitations"))
    else:
        # 4-slide compact talk: merge limitations into slide 4
        slot_specs[-1] = ("results_and_limitations", "Key Results & Limitations" if not is_zh else "核心结果与局限", "results")

    times = _allocate_times(len(slot_specs), dur_min)
    slides: list[dict[str, Any]] = []
    narrative_arc: list[str] = []
    table_placed = False

    for s_idx, ((stage_key, stage_label, bucket_key), t_sec) in enumerate(zip(slot_specs, times), start=1):
        # ---- COVER SLIDE ----
        if stage_key == "title":
            cover_blks = pick_blocks("abstract", 1)
            cb = cover_blks[0] if cover_blks else (all_good[0] if all_good else None)
            sub_sent = _compress_bullet_phrase(_split_sentences(cb["text"])[0], max_words=16, max_chars=96) if cb else ""
            ev_list = []
            if cb:
                ev_list.append({
                    "anchor": cb["anchor"],
                    "ref_id": "Abstract / Front Matter",
                    "quote": _extract_verbatim_quote(cb["text"]),
                    "attribution": "this_work",
                    "evidence_type": "text",
                })
            title_str = paper_title[:96]
            narrative_arc.append(f"{s_idx}. {stage_label}")
            slides.append({
                "slide_number": s_idx,
                "action": "create_new",
                "layout_role": "title_slide",
                "narrative_stage": "title",
                "title": title_str,
                "subtitle": sub_sent or ("Evidence-Grounded Academic Paper Briefing" if not is_zh else "基于原文证据链的学术论文精读汇报"),
                "authors_or_meta": f"{audience} · {int(round(dur_min))} min · {paper_index.get('pages', 1)} pp.",
                "slide_claim": sub_sent or title_str,
                "bullets": [],
                "figures": [],
                "evidence": ev_list,
                "notes_structured": _build_speaker_notes("title", "", "Front Matter", 1, t_sec, is_zh, has_erratum=has_erratum),
            })
            continue

        # ---- CONTENT SLIDES ----
        # Decide visual / table assignment for this beat
        chosen_vis: dict[str, Any] | None = None
        chosen_table: tuple[dict[str, Any], list[dict[str, Any]], str] | None = None

        if stage_key in ("method_design", "method_details"):
            chosen_vis = pop_visual("method")
        elif stage_key in ("results_main", "results_secondary", "results_tertiary", "results_and_limitations"):
            chosen_vis = pop_visual("data")
        elif stage_key == "comparison_ablation":
            if usable_table is not None and not table_placed:
                chosen_table = usable_table
                table_placed = True
            else:
                chosen_vis = pop_visual("data")

        # Gather evidence blocks for this slide
        ev_blocks: list[dict[str, Any]] = []
        ref_hint = ""
        vis_entries: list[dict[str, Any]] = []
        table_spec: dict[str, Any] | None = None
        layout_role = "content_single"

        if chosen_table is not None:
            table_spec, tbl_blks, ref_hint = chosen_table
            ev_blocks.extend(tbl_blks[:3])
            layout_role = "table_focus"
        elif chosen_vis is not None:
            ref_hint = chosen_vis["ref_id"]
            cp_path = str(Path(str(chosen_vis["crop"]["crop_path"])).resolve())
            vis_entries.append({
                "ref_id": chosen_vis["ref_id"],
                "page": chosen_vis["page"],
                "visual_type": chosen_vis.get("auto_visual_type") or "ambiguous_verify_visually",
                "image_path": cp_path,
                "caption": _clean_caption_snippet(chosen_vis.get("caption", ""), max_chars=128),
            })
            layout_role = "text_plus_figure"
            # Anchor discussing body block(s) + caption block
            for da in (chosen_vis.get("discussed_in_anchors") or [])[:2]:
                db = blocks_by_anchor.get(da)
                if db and not db.get("doc_id") and len(_clean_one_line(db.get("text", ""))) >= 60:
                    ev_blocks.append(db)
                    used_anchors.add(db["anchor"])
                    break
            cap_b = blocks_by_anchor.get(chosen_vis.get("caption_anchor", ""))
            if cap_b and cap_b not in ev_blocks:
                ev_blocks.append(cap_b)
                used_anchors.add(cap_b["anchor"])

        if not ev_blocks:
            ev_blocks = pick_blocks(bucket_key, 2)
        elif len(ev_blocks) == 1 and chosen_table is None:
            extra_b = pick_blocks(bucket_key, 1)
            if extra_b and extra_b[0]["anchor"] != ev_blocks[0]["anchor"]:
                ev_blocks.append(extra_b[0])

        # Build verified evidence entries
        ev_list = []
        for eb in ev_blocks[:3]:
            eb_sec = str((sec_by_id.get(eb.get("section_id", "")) or {}).get("title") or f"p.{eb.get('page', 1)}")
            eb_type = "text"
            if chosen_table is not None:
                eb_type = "table_quantitative"
            elif chosen_vis is not None:
                eb_type = chosen_vis.get("auto_visual_type") or "text"
            elif re.search(r"\d+(?:\.\d+)?\s*%", eb.get("text", "")):
                eb_type = "quantitative_text"
            ev_list.append({
                "anchor": eb["anchor"],
                "ref_id": ref_hint or eb_sec[:50],
                "quote": _extract_verbatim_quote(eb["text"]),
                "attribution": "this_work",
                "evidence_type": eb_type,
            })

        # Synthesize concise bullets strictly from ev_blocks sentences
        prefixes_en = {
            "problem_gap": ["Research Gap", "Key Bottleneck", "Objective"],
            "method_design": ["Architecture", "Core Mechanism", "Implementation"],
            "method_details": ["Design Detail", "Operational Step", "Key Constraint"],
            "results_main": ["Primary Finding", "Measured Outcome", "Key Scope"],
            "results_secondary": ["Additional Result", "Empirical Pattern", "Takeaway"],
            "results_tertiary": ["Robustness", "Scaling Trend", "Verification"],
            "comparison_ablation": ["Comparison", "Key Factor", "Attribution"],
            "limitations_discussion": ["Key Takeaway", "Boundary / Caveat", "Future Outlook"],
            "results_and_limitations": ["Headline Result", "Key Evidence", "Scope & Caveat"],
        }
        prefixes_zh = {
            "problem_gap": ["核心痛点", "关键瓶颈", "研究目标"],
            "method_design": ["总体构造", "核心机制", "关键设计"],
            "method_details": ["技术细节", "实现路径", "约束条件"],
            "results_main": ["主要发现", "定量实测", "实验工况"],
            "results_secondary": ["补充证据", "关键规律", "支撑结论"],
            "results_tertiary": ["稳健性验证", "尺度表现", "交叉核验"],
            "comparison_ablation": ["对照表现", "关键因子", "归属说明"],
            "limitations_discussion": ["核心结论", "适用边界", "后续展望"],
            "results_and_limitations": ["主要结果", "定量支撑", "边界局限"],
        }
        pref_pool = (prefixes_zh if is_zh else prefixes_en).get(stage_key, ["要点", "依据", "边界"] if is_zh else ["Point", "Evidence", "Scope"])

        max_bullets = 2 if table_spec is not None else 3
        cand_sents: list[str] = []
        for eb in ev_blocks:
            for st in _split_sentences(eb["text"]):
                if _BOILERPLATE_RE.search(st):
                    continue
                st_clean = _CAPTION_START_RE.sub("", st).strip()
                st_clean = _LEAD_CAP_NOISE_RE.sub("", st_clean).strip()
                if len(st_clean) >= 24:
                    cand_sents.append(st_clean)
        # Prefer complete short sentences (<=17 words) first so bullets read naturally without truncation
        cand_sents.sort(key=lambda x: (0 if 6 <= len(x.split()) <= 17 else 1))

        bullets: list[dict[str, Any]] = []
        seen_phrases: set[str] = set()
        for cs in cand_sents:
            if len(bullets) >= max_bullets:
                break
            bp = _compress_bullet_phrase(cs, max_words=13 if layout_role == "text_plus_figure" else 15, max_chars=96)
            if len(bp) < 16 or bp.lower() in seen_phrases:
                continue
            # Avoid schematic-only quantitative superlative warnings on schematic slides
            if chosen_vis and chosen_vis.get("auto_visual_type") == "schematic_or_diagram":
                if re.search(r"\b(outperform|surpass|sota|state-of-the-art|accuracy|bleu|f1|yield|efficiency)\b", bp, re.I):
                    continue
            seen_phrases.add(bp.lower())
            bullets.append({
                "bold_prefix": pref_pool[min(len(bullets), len(pref_pool) - 1)],
                "text": bp,
                "level": 0,
            })

        if not bullets and ev_blocks:
            fallback_bp = _compress_bullet_phrase(ev_blocks[0]["text"], max_words=12, max_chars=85) or "Source-grounded synthesis from cited paper block."
            bullets.append({"bold_prefix": pref_pool[0], "text": fallback_bp, "level": 0})

        prim_blk = ev_blocks[0] if ev_blocks else (all_good[0] if all_good else {"page": 1, "section_id": "S0", "anchor": "p1:b1", "text": ""})
        prim_sec = str((sec_by_id.get(prim_blk.get("section_id", "")) or {}).get("title") or stage_label)
        lead_s = cand_sents[0] if cand_sents else prim_blk.get("text", "")
        title_str = _make_assertion_title(stage_label, prim_sec, lead_s, ref_hint, is_zh)
        page_num = int(chosen_vis["page"] if chosen_vis else prim_blk.get("page", 1))
        takeaway = (
            f"依据：p.{page_num} ({ref_hint or prim_blk['anchor']})"
            if is_zh else
            f"Source: p.{page_num} ({ref_hint or prim_blk['anchor']})"
        )

        # Normalize narrative_stage string so narrative spine check always recognizes it
        stage_norm = {
            "method_details": "method_design",
            "results_secondary": "results_main",
            "results_tertiary": "results_main",
            "results_and_limitations": "results_and_limitations",
        }.get(stage_key, stage_key)

        narrative_arc.append(f"{s_idx}. {title_str[:52]}")
        slide_obj: dict[str, Any] = {
            "slide_number": s_idx,
            "action": "create_new",
            "layout_role": layout_role,
            "narrative_stage": stage_norm,
            "title": title_str,
            "slide_claim": title_str,
            "bullets": bullets,
            "key_takeaway": takeaway,
            "figures": vis_entries,
            "evidence": ev_list,
            "notes_structured": _build_speaker_notes(
                stage_key if stage_key in ("title", "problem_gap", "method_design", "results_main", "comparison_ablation", "limitations_discussion") else "results_main",
                ref_hint, prim_sec, page_num, t_sec, is_zh, has_erratum=has_erratum,
            ),
        }
        if table_spec is not None:
            slide_obj["table"] = table_spec
        slides.append(slide_obj)

    uncertainty_declared: list[str] = []
    if has_erratum:
        err_names = [d["filename"] for d in companion_docs if d.get("role") == "author_correction"]
        uncertainty_declared.append(
            f"Indexed author correction/erratum ({', '.join(err_names)}); verify corrected labels/numbers before final presentation."
        )
    if not valid_visuals and paper_index.get("visual_registry"):
        uncertainty_declared.append(
            "No rasterized figure crops were available in this environment; slides use structured text and native tables."
        )

    plan: dict[str, Any] = {
        "schema_version": "deck-plan/v1",
        "_auto_draft_unrefined": True,
        "deck_title": paper_title[:110],
        "language": lang,
        "audience": audience,
        "duration_minutes": dur_min,
        "footer_text": paper_title[:75],
        "narrative_summary": (
            f"本初稿围绕《{paper_title[:55]}》自动构建“动机—方法—核心结果—对比与边界” {len(slides)} 页叙事主线，"
            f"已自动绑定原文锚点、{sum(len(s.get('figures') or []) for s in slides)} 张实裁原图与结构化演讲备注。"
            if is_zh else
            f"Auto-drafted {len(slides)}-slide assertion-evidence deck for '{paper_title[:65]}' covering motivation, method, primary results, and limitations, "
            f"pre-bound to verbatim paper anchors, {sum(len(s.get('figures') or []) for s in slides)} cropped figure(s), and paced speaker notes."
        ),
        "narrative_arc": narrative_arc,
        "slides": slides,
        "uncertainty_declared": uncertainty_declared,
        "case_outputs": {},
        "case_output_reasons": {},
    }

    # Self-audit & auto-sanitize any edge-case slide errors so draft is immediately buildable
    ev_audit = audit_deck_plan(plan, paper_index, c, work_dir=work_dir)
    if not ev_audit.get("passed"):
        bad_slides = {e.get("slide_number") for e in ev_audit.get("errors", []) if isinstance(e.get("slide_number"), int)}
        for sl in plan["slides"]:
            if sl["slide_number"] not in bad_slides or sl["slide_number"] == 1:
                continue
            # Inspect why this slide failed and sanitize cleanly while preserving anchors & real figures
            sl_errs = [e.get("detail", "") for e in ev_audit.get("errors", []) if e.get("slide_number") == sl["slide_number"]]
            err_blob = " ".join(sl_errs)
            if "Ungrounded numeric" in err_blob or "Unit mismatch" in err_blob or "Phantom" in err_blob:
                # Replace visible text digits/stray refs with clean qualitative summary from the cited block
                clean_title = re.sub(r"\b(?:Fig(?:ure)?s?\.?|Tables?|Tabs?\.?)\s*[A-Za-z]?\d+[a-z]?", "", sl["title"], flags=re.I)
                clean_title = re.sub(r"[+-]?\d+(?:\.\d+)?\s*(?:%|pp|mV|V|mA|A|nm|μm|um|mm|cm|ms|s|Hz|kHz|MHz|GHz)?", "", clean_title)
                clean_title = re.sub(r"\s+", " ", clean_title).strip(" :：-—()")
                if len(clean_title) < 12 or clean_title.lower() in _GENERIC_TITLE_SET:
                    clean_title = f"{sl.get('narrative_stage', 'section').replace('_', ' ').title()}: Core Source Synthesis"
                sl["title"] = clean_title
                new_bullets = []
                for b in sl.get("bullets") or []:
                    bt = re.sub(r"\b(?:Fig(?:ure)?s?\.?|Tables?|Tabs?\.?)\s*[A-Za-z]?\d+[a-z]?", "the source figure", b["text"], flags=re.I)
                    bt = re.sub(r"(?<![A-Za-z0-9_])[+-]?\d+(?:\.\d+)?(?:\s*(?:%|pp|mV|V|mA|A|nm|μm|um|mm|cm|ms|s|Hz|kHz|MHz|GHz))?", "", bt)
                    bt = re.sub(r"\s+", " ", bt).strip(" ,;:-")
                    if len(bt) >= 12:
                        new_bullets.append({**b, "text": bt})
                if not new_bullets:
                    new_bullets = [{"bold_prefix": "Source Summary" if not is_zh else "原文要点", "text": "Key mechanism and evidence anchored to the cited paper block." if not is_zh else "核心机理与证据详见本页锚定的原文段落。", "level": 0}]
                sl["bullets"] = new_bullets
                if "table" in sl:
                    sl.pop("table", None)
                    if not sl.get("figures"):
                        sl["layout_role"] = "content_single"
        ev_audit = audit_deck_plan(plan, paper_index, c, work_dir=work_dir)

    meta = {
        "slides_drafted": len(slides),
        "figures_embedded": sum(len(s.get("figures") or []) for s in slides),
        "tables_embedded": sum(1 for s in slides if s.get("table")),
        "self_audit_passed": bool(ev_audit.get("passed")),
        "self_audit_errors": ev_audit.get("errors", []),
        "self_audit_warnings_count": len(ev_audit.get("warnings", [])),
    }
    return plan, meta


def apply_plan_patch(base_plan: dict[str, Any], patch: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
    """Losslessly merge a compact (<2 KB) plan_patch.json onto deck_plan.draft.json.

    Preserves draft-bound figures[].image_path, extracted tables, verified evidence[] (pX:bY + quotes),
    and time_allocation_sec unless explicitly overridden, and removes `_auto_draft_unrefined`.
    """
    import copy

    merged = copy.deepcopy(base_plan)
    if not isinstance(patch, dict):
        raise ValueError("plan_patch.json root must be a JSON object.")

    # 1. Top-level scalar/list/dict overrides
    top_keys = (
        "deck_title", "language", "audience", "duration_minutes", "footer_text",
        "narrative_summary", "narrative_arc", "uncertainty_declared",
        "status_override", "status_reason", "case_outputs", "case_output_reasons",
    )
    top_updated: list[str] = []
    for k in top_keys:
        if k in patch and patch[k] is not None:
            if k in ("case_outputs", "case_output_reasons") and isinstance(patch[k], dict) and isinstance(merged.get(k), dict):
                merged[k] = {**merged[k], **patch[k]}
            else:
                merged[k] = copy.deepcopy(patch[k])
            top_updated.append(k)

    # 2. Normalize slide patch entries (accepts either list[{slide_number, ...}] or dict{"2": {...}})
    slides_list = merged.get("slides") if isinstance(merged.get("slides"), list) else []
    by_num: dict[int, dict[str, Any]] = {}
    for idx, sl in enumerate(slides_list, start=1):
        if isinstance(sl, dict):
            snum = int(sl.get("slide_number") or idx)
            by_num[snum] = sl

    raw_slide_patches = patch.get("slides")
    patch_entries: list[tuple[int, dict[str, Any]]] = []
    if isinstance(raw_slide_patches, list):
        for entry in raw_slide_patches:
            if not isinstance(entry, dict):
                continue
            sn = entry.get("slide_number") or entry.get("index") or entry.get("slide")
            if isinstance(sn, int):
                patch_entries.append((sn, entry))
            elif isinstance(sn, str) and sn.strip().isdigit():
                patch_entries.append((int(sn.strip()), entry))
    elif isinstance(raw_slide_patches, dict):
        for k_str, entry in raw_slide_patches.items():
            if isinstance(entry, dict) and str(k_str).strip().isdigit():
                patch_entries.append((int(str(k_str).strip()), entry))

    slides_patched: list[int] = []
    slides_added: list[int] = []
    slide_field_keys = (
        "action", "source_slide_number", "layout_role", "narrative_stage",
        "title", "subtitle", "authors_or_meta", "venue_or_context", "slide_claim",
        "bullets", "right_bullets", "key_takeaway", "derived_numbers_note",
        "table", "speaker_notes",
    )
    for snum, sp in patch_entries:
        if snum in by_num:
            target = by_num[snum]
            for fk in slide_field_keys:
                if fk in sp:
                    target[fk] = copy.deepcopy(sp[fk])
            if "title" in sp and "slide_claim" not in sp:
                target["slide_claim"] = sp["title"]
            # Smart-merge notes_structured so time_allocation_sec & caveats are preserved unless overridden
            if isinstance(sp.get("notes_structured"), dict):
                base_ns = target.get("notes_structured") if isinstance(target.get("notes_structured"), dict) else {}
                target["notes_structured"] = {**base_ns, **copy.deepcopy(sp["notes_structured"])}
            # Smart-merge figures: preserve draft image_path by ref_id if patch omits image_path
            if "figures" in sp and isinstance(sp["figures"], list):
                existing_by_ref = {
                    str(ef.get("ref_id") or "").strip().lower(): ef
                    for ef in (target.get("figures") or []) if isinstance(ef, dict)
                }
                new_figs = []
                for pf in sp["figures"]:
                    if not isinstance(pf, dict):
                        continue
                    pf_copy = copy.deepcopy(pf)
                    rid_k = str(pf_copy.get("ref_id") or "").strip().lower()
                    if rid_k in existing_by_ref:
                        base_f = existing_by_ref[rid_k]
                        for keep_k in ("image_path", "page", "visual_type", "caption"):
                            if keep_k not in pf_copy and base_f.get(keep_k) is not None:
                                pf_copy[keep_k] = base_f[keep_k]
                    new_figs.append(pf_copy)
                target["figures"] = new_figs
            # Evidence: replace if `evidence` given, or append if `add_evidence` given
            if "evidence" in sp and isinstance(sp["evidence"], list):
                target["evidence"] = copy.deepcopy(sp["evidence"])
            if isinstance(sp.get("add_evidence"), list):
                cur_ev = target.get("evidence") if isinstance(target.get("evidence"), list) else []
                cur_ev.extend(copy.deepcopy(sp["add_evidence"]))
                target["evidence"] = cur_ev
            slides_patched.append(snum)
        else:
            new_sl = copy.deepcopy(sp)
            new_sl["slide_number"] = snum
            slides_list.append(new_sl)
            by_num[snum] = new_sl
            slides_added.append(snum)

    # Optional remove_slides / append_slides
    remove_set = {int(x) for x in (patch.get("remove_slides") or []) if isinstance(x, int) or (isinstance(x, str) and x.isdigit())}
    if remove_set:
        slides_list = [s for s in slides_list if int(s.get("slide_number") or 0) not in remove_set]
    for extra_sl in (patch.get("append_slides") or []):
        if isinstance(extra_sl, dict):
            slides_list.append(copy.deepcopy(extra_sl))
            slides_added.append(len(slides_list))

    # Re-index slide_number cleanly 1..N
    for new_i, sl in enumerate(slides_list, start=1):
        sl["slide_number"] = new_i
    merged["slides"] = slides_list

    # Refresh narrative_arc from refined titles unless explicitly supplied in patch
    if "narrative_arc" not in patch:
        merged["narrative_arc"] = [
            f"{sl['slide_number']}. {str(sl.get('title') or '')[:60]}"
            for sl in slides_list
        ]

    # Mark plan as refined unless patch explicitly keeps _auto_draft_unrefined=True
    if not patch.get("_auto_draft_unrefined"):
        merged.pop("_auto_draft_unrefined", None)

    summary = {
        "top_fields_updated": top_updated,
        "slides_patched": sorted(set(slides_patched)),
        "slides_added": slides_added,
        "slides_removed": sorted(remove_set),
        "total_slides": len(slides_list),
        "figures_preserved": sum(len(s.get("figures") or []) for s in slides_list),
        "evidence_anchors_total": sum(len(s.get("evidence") or []) for s in slides_list),
        "unrefined_flag_cleared": "_auto_draft_unrefined" not in merged,
    }
    return merged, summary
