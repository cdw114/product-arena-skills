#!/usr/bin/env python3
"""build_notes.py — validate agent-written notes against the skeleton and emit the final result.

Stage 2 of the pipeline. Validates anchors, verbatim quotes, numeric grounding,
section coverage, task questions, and Harbor/case output contracts, then writes
result.json, notes.md, and validation.json.

Exit code 0 on success / partial / cannot_determine, 2 on refused.
"""
from __future__ import annotations

import argparse
from collections import Counter
from copy import deepcopy
import datetime as dt
import hashlib
import json
import os
import re
import sys
import unicodedata
from typing import Any

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

from contract_utils import (  # noqa: E402
    apply_case_outputs,
    contract_field_specs,
    filled_value,
    sync_status_fields,
)
from quality import (
    answer_quantity_issues, asset_index, decimal_text, expected_sections, quantitative_tokens, review_checks,
    section_alignment_issue, table_quantity_issues,
)
from prepare import case_id_from, find_case_file, find_task_file, question_id, questions_from  # noqa: E402

CARD_FIELDS = {
    "research_question": "The question/hypothesis the paper addresses (as stated by the authors)",
    "data": "Datasets/samples/cohort: name, size, source, time range, inclusion criteria",
    "method": "Pipeline/model/algorithm/procedure incl. key hyper-parameters and conditions",
    "main_findings": "Principal quantitative/qualitative results with units and comparators",
    "conclusion": "Authors' stated conclusion (claims as made, not your assessment)",
    "limitations": "Limitations/threats to validity the authors state or that bound the claim",
    "scope_conditions": "Conditions under which the conclusions hold (population, setting, scale)",
    "open_questions": "Future work / unresolved items stated by the authors",
}

FIELD_SOURCES = ("reported", "not_reported", "uncertain", "conflicting")
STATUS_VALUES = ("success", "partial", "cannot_determine", "refused")

QUOTE_GLYPHS = str.maketrans({
    "−": "-", "‐": "-", "‑": "-", "–": "-", "—": "-",
    "＋": "+", "％": "%", "µ": "μ",
    "’": "'", "‘": "'", "“": '"', "”": '"',
    "ﬁ": "fi", "ﬂ": "fl", "ﬀ": "ff", "ﬃ": "ffi", "ﬄ": "ffl", "ﬅ": "ft", "ﬆ": "st",
})
_CJK_BOUNDARY_RE = re.compile(
    r"(?<=[\u4e00-\u9fff\u3400-\u4dbf，。！？；：（）【】《》])\s+(?=[\u4e00-\u9fff\u3400-\u4dbf，。！？；：（）【】《》])"
)


def _norm(s: str) -> str:
    return " ".join(re.sub(r"[^\w]+", " ", s.casefold()).split())


def quote_text(s: str) -> str:
    s = unicodedata.normalize("NFC", s)
    s = re.sub(r"[\u00ad\u200b\ufeff]", "", s)
    # U+F0A0 is a space glyph in these PDF fonts. Other private glyphs remain visible.
    s = s.replace("\uf0a0", " ")
    s = re.sub(r"[\ue000-\ue0ff](?=[±×≈≲≤≥])|(?<=[±×≈≲≤≥])[\ue000-\ue0ff]", " ", s)
    s = decimal_text(_CJK_BOUNDARY_RE.sub("", s.translate(QUOTE_GLYPHS)))
    return " ".join(s.split())


def _table_quote_norm(s: str) -> str:
    """Normalize Markdown tables or raw pipe-delimited table blocks for quote matching."""
    rows: list[str] = []
    for raw_ln in s.replace(" ; ", "\n").splitlines():
        ln = raw_ln.strip()
        if not ln:
            continue
        if re.fullmatch(r"\|?(?:\s*:?-{3,}:?\s*\|?)+\s*", ln):
            continue
        cells = [quote_text(c) for c in ln.strip("|").split("|")]
        cells = [c for c in cells if c]
        if cells:
            rows.append(" | ".join(cells))
    return " ; ".join(rows)


def has_quote(text: str, quote: str) -> bool:
    q = quote_text(quote)
    if not q:
        return False
    t = quote_text(text)
    before = r"(?<![\d+\-−.,<>≤≥=])" if q[0].isdigit() else ""
    after = r"(?![\d%‰]|[.,]\d)" if q[-1].isdigit() else ""
    if re.search(before + re.escape(q) + after, t, re.IGNORECASE):
        return True
    if "|" in quote or "|" in text:
        qt = _table_quote_norm(quote)
        tt = _table_quote_norm(text)
        if qt and tt:
            tb = r"(?<![\d+\-−.,<>≤≥=])" if qt[0].isdigit() else ""
            ta = r"(?![\d%‰]|[.,]\d)" if qt[-1].isdigit() else ""
            if re.search(tb + re.escape(qt) + ta, tt, re.IGNORECASE):
                return True
    return False


def binding_fragment(text: str, fragment: str, *, measurement: bool = False) -> bool:
    """Match the supplied source label or measurement as a complete literal fragment."""
    needle = quote_text(fragment)
    if not needle:
        return False
    # Keep Latin label boundaries without requiring whitespace inside CJK prose.
    word = r"[A-Za-z0-9_µμ]"
    before = rf"(?<!{word})" if re.match(word, needle[0]) else ""
    after = rf"(?!{word})" if re.match(word, needle[-1]) else ""
    if measurement:
        if needle[0].isdigit():
            before += r"(?<![+\-−.,<>≤≥=])"
        if needle[-1].isdigit():
            after += r"(?![%‰]|[.,]\d)"
        elif needle[-1].isalpha():
            after += r"(?![/^²³])"
    return bool(re.search(before + re.escape(needle) + after, quote_text(text),
                          0 if measurement else re.IGNORECASE))


def measurement_pair_matches(quote: str, condition: str, measurement: str) -> bool:
    """Reject a value assigned to a different group in parallel result statements."""
    if not binding_fragment(quote, condition) or not binding_fragment(quote, measurement, measurement=True):
        return False
    clauses = re.split(r"(?<=[.!?])\s+(?=\D)|[。！？；;]", quote_text(quote))
    labeled = [c.strip() for c in clauses if binding_fragment(c, condition)]
    valued = [c.strip() for c in clauses if binding_fragment(c, measurement, measurement=True)]
    if any(c in valued for c in labeled):
        return True
    for clause in labeled:
        label = re.search(re.escape(quote_text(condition)), clause, re.IGNORECASE)
        prefix = clause[:label.start()].strip()
        # A shared metric prefix and copula identify two independent assignments.
        # Other multi-sentence explanations still use the original quote-level check.
        assignment = re.match(r"\s*(was|were|is|are|为|是|[:=：])\s*(?=[+−\-]?\d)",
                              clause[label.end():], re.IGNORECASE)
        if not prefix or not assignment:
            continue
        parallel = re.escape(prefix) + r"\s*.+?\s*" + re.escape(assignment[1]) + r"\s*$"
        for other in valued:
            start = other.find(quote_text(measurement))
            if start >= 0 and re.fullmatch(parallel, other[:start], re.IGNORECASE):
                return False
    return True


def distinct_discrepancy_evidence(evidence, blocks):
    matched = [item for item in evidence if item.get("quote_matched")]
    if len({item["anchor"] for item in matched}) >= 2:
        return True
    # Structured extraction can put two separately attributed sentences in one block.
    sentences = set()
    for item in matched:
        text = quote_text(blocks.get(item["anchor"], {}).get("text", ""))
        quote = quote_text(item.get("quote", ""))
        if not quote:
            continue
        for sentence in re.split(r"(?<=[.!?。！？])\s+|(?<=[。！？])", text):
            if quote == sentence.strip():
                sentences.add(quote)
    return len(sentences) >= 2


def add_reported_model_default(card: dict, section_notes: list[dict], blocks: dict, zh: bool) -> None:
    """Enrich an existing method only from an explicit, cited family/default pair."""
    method = card.get("method")
    if not isinstance(method, dict) or method.get("source", "reported") != "reported":
        return
    value = method.get("value")
    if not isinstance(value, str) or not value.strip() or not isinstance(method.get("evidence"), list):
        return

    name = r"[A-Za-z0-9][A-Za-z0-9_.-]*[A-Za-z0-9]"
    default_patterns = (
        r"\bUnless otherwise (?:stated|noted|specified)(?: in the text)?, "
        r"(?:all models used in this (?:paper|study) correspond to|this (?:paper|study) uses|we use) "
        r"(?P<name>" + name + r")\.",
        r"\bThroughout this (?:paper|study),? we use (?P<name>" + name
        + r") unless (?:otherwise (?:stated|noted|specified)|(?:stated|noted|specified) otherwise)\.",
    )
    family_patterns = (
        r'\bWe use (?:the (?:label|name|term) )?[“"](?P<name>' + name
        + r')[”"] to refer to (?:this|the) model (?:series|family)(?: generally)?\.',
        r"\b(?P<name>" + name + r") (?:denotes|names) (?:this|the) model (?:series|family)\.",
    )
    candidates = {}
    for section in section_notes:
        prose = " ".join(str(section.get(field) or "") for field in ("method", "results", "conclusion"))
        for ev in section["evidence"]:
            if not ev["quote_matched"]:
                continue
            anchor = ev["anchor"].strip()
            text = " ".join(blocks.get(anchor, {}).get("text", "").split())
            defaults = [m for pattern in default_patterns for m in re.finditer(pattern, text, re.I)]
            families = [m for pattern in family_patterns for m in re.finditer(pattern, text, re.I)]
            if not defaults or not families:
                continue
            if len(defaults) != 1 or len(families) != 1:
                return
            default, family = defaults[0], families[0]
            version, label = default["name"], family["name"]
            if version == label or not all(name in prose for name in (version, label)):
                continue
            if not any(has_quote(ev["quote"], claim.group()) for claim in (default, family)):
                continue
            candidates.setdefault((label, version), [
                {"anchor": anchor, "quote": claim.group()} for claim in (family, default)
            ])
    if len(candidates) != 1:
        return
    (label, version), evidence = next(iter(candidates.items()))
    card_text = " ".join(
        str(entry.get("value") or "") if isinstance(entry, dict) else str(entry)
        for field, entry in card.items() if field in ("research_question", "method")
    )
    name_start, name_end = r"(?<![A-Za-z0-9_.-])", r"(?![A-Za-z0-9_-]|\.[A-Za-z0-9])"
    family_token = name_start + re.escape(label)
    has_version = re.search(name_start + re.escape(version) + name_end, value)
    families_in_card = re.search(family_token + name_end, card_text)
    if not (has_version or families_in_card):
        return
    variants = re.findall(family_token + r"(?:[A-Za-z0-9_-]|\.[A-Za-z0-9])[A-Za-z0-9_.-]*", value)
    if any(variant.rstrip(".") != version for variant in variants):
        return
    if has_version and re.search(r"对照|消融|特定实验|\b(?:compar(?:e|ed|ison)|baseline|ablation|selected experiment)\b", value, re.I):
        return
    has_family_relation = re.search(family_token + name_end, value) and re.search(
        r"模型(?:系列|家族)|\bmodel (?:series|family)\b", value, re.I
    )
    if has_version and has_family_relation and re.search(r"默认|除非|另有说明|\b(?:default|unless)\b", value, re.I):
        return
    if has_version:
        note = (f"“{label}”指该模型系列。除非另有说明，上述版本是本文默认设置。" if zh
                else f"{label} names the model family. The stated version is the default unless otherwise specified.")
    else:
        note = (f"“{label}”指模型系列。除非另有说明，本文使用 {version}。" if zh
                else f"{label} names the model family. This paper uses {version} unless otherwise stated.")
    method["value"] = value.rstrip() + (" " if zh or value.rstrip().endswith((".", "!", "?")) else ". ") + note
    for ev in evidence:
        if ev not in method["evidence"]:
            method["evidence"].append(ev)


def _same_block_hint(block_text: str, quote: str) -> str | None:
    """Locate closest excerpt inside the same block when exact quote matching fails."""
    bt = quote_text(block_text)
    qt = quote_text(quote)
    if not bt or not qt:
        return None
    words = [w for w in re.findall(r"[A-Za-z0-9\u4e00-\u9fff]{3,}", qt)]
    for span in (3, 2, 1):
        for i in range(0, max(0, len(words) - span + 1)):
            needle = r"\W+".join(re.escape(w) for w in words[i:i + span])
            m = re.search(needle, bt, re.IGNORECASE)
            if m:
                start = max(0, m.start() - 20)
                end = min(len(bt), m.end() + 55)
                snippet = bt[start:end].strip()
                return ("..." if start > 0 else "") + snippet + ("..." if end < len(bt) else "")
    return None


def _min_quote_len(q: str) -> int:
    return 6 if len(re.findall(r"[\u4e00-\u9fff]", q)) >= 4 else 12


def unique_heading_repair(anchor, quote, blocks):
    """Only replace a heading ID when the unchanged passage identifies one body block."""
    if not isinstance(anchor, str) or not isinstance(quote, str):
        return None
    source = blocks.get(anchor, {})
    if source.get("kind") != "heading" or not isinstance(source.get("page"), int):
        return None
    needle = " ".join(quote.split())
    if not _min_quote_len(needle) <= len(needle) <= 300 or needle in " ".join(source["text"].split()):
        return None
    matches = []
    for bid, block in blocks.items():
        if block.get("page") != source["page"]:
            continue
        text = " ".join(block.get("text", "").split())
        position = text.find(needle)
        if position < 0:
            continue
        if text.find(needle, position + 1) >= 0 or block.get("kind") != "paragraph" or matches:
            return None
        if has_quote(text, needle):
            matches.append(bid)
    return matches[0] if len(matches) == 1 else None


def _load(path: str) -> Any:
    with open(path, encoding="utf-8-sig") as f:
        return json.load(f)


def _suggest_anchor(q: str, page_hint: int | None, blocks: dict[str, dict]) -> str | None:
    if not q or len(q) < _min_quote_len(q):
        return None
    if page_hint is not None:
        for bid, blk in blocks.items():
            if blk.get("page") == page_hint and has_quote(blk.get("text", ""), q):
                return bid
    for bid, blk in blocks.items():
        if has_quote(blk.get("text", ""), q):
            return bid
    return None


# --------------------------------------------------------------------------- #
# Anchor & numeric grounding verification
# --------------------------------------------------------------------------- #

def validate_anchor(
    anchor: str,
    quote: str | None,
    blocks: dict[str, dict],
    pages: int,
    sections: dict | None = None,
    figures: dict | None = None,
) -> dict[str, Any]:
    """Check source location and block quote independently."""
    res: dict[str, Any] = {
        "ok": False, "verified": "failed", "page": None, "issues": [],
        "location_exists": False, "quote_matched": False, "suggested_anchor": None,
    }
    a = anchor.strip() if isinstance(anchor, str) else ""
    m = re.fullmatch(r"p(\d+)(?::b(\d+))?", a)
    if m:
        page = int(m.group(1))
        res["page"] = page
        res["location_exists"] = 1 <= page <= pages and (m[2] is None or a in blocks)
    elif a in (sections or {}):
        res["location_exists"] = True
        res["page"] = sections[a].get("page_start")
    elif a in (figures or {}):
        res["location_exists"] = True
        res["page"] = figures[a].get("page")

    q = quote_text(quote) if isinstance(quote, str) else ""
    if not res["location_exists"]:
        sug = _suggest_anchor(q, res["page"], blocks)
        msg = f"source location {a!r} not found"
        if sug:
            res["suggested_anchor"] = sug
            msg += f" (quote matches {sug})"
        res["issues"].append(msg)
    elif a not in blocks or not q:
        res["verified"] = "location_only"
        res["issues"].append("location only — use a block anchor with a verbatim quote")
    else:
        min_len = _min_quote_len(q)
        res["quote_matched"] = min_len <= len(q) <= 300 and has_quote(blocks[a]["text"], q)
        if res["quote_matched"]:
            res["ok"] = True
            res["verified"] = "ok"
        else:
            sug = _suggest_anchor(q, res["page"], blocks)
            msg = f"quote must be a matching {min_len}–300 character excerpt from the block"
            if sug and sug != a:
                res["suggested_anchor"] = sug
                msg += f" (matches {sug})"
            else:
                hint = _same_block_hint(blocks[a].get("text", ""), q)
                if hint:
                    msg += f' (closest in {a}: "{hint}")'
            res["issues"].append(msg)
    return res


def _numeric_variants(val: Any) -> list[str]:
    if isinstance(val, bool) or val is None:
        return []
    s = quote_text(str(val)).strip()
    if not re.search(r"\d", s):
        return []
    cands = {s, s.replace(",", "")}
    if re.fullmatch(r"[+-]?\d+(?:\.\d+)?", s):
        if "." in s:
            stripped = s.rstrip("0").rstrip(".")
            if stripped:
                cands.add(stripped)
        if s.startswith("0."):
            cands.add(s[1:])
        elif s.startswith("-0."):
            cands.add("-" + s[2:])
    return sorted(cands, key=len, reverse=True)


def check_numeric_grounding(finding: dict, checked_ev: list[dict], blocks: dict[str, dict]) -> tuple[list[str], list[str]]:
    """Verify claimed numeric finding value appears in its matched evidence quotes/blocks."""
    if finding.get("review") != "supported":
        return [], []
    val = finding.get("value")
    if val is None and quantitative_tokens(str(finding.get("statement", "")) + " " + str(finding.get("metric", ""))):
        return ["quantitative statement needs a structured value or quantities with their own evidence"], []
    variants = _numeric_variants(val)
    if not variants:
        return [], []

    matched_ev = [e for e in checked_ev if e.get("quote_matched")]
    if not matched_ev:
        return [], []

    corpus_parts = []
    for e in matched_ev:
        if isinstance(e.get("quote"), str):
            corpus_parts.append(quote_text(e["quote"]))
        a = (e.get("anchor") or "").strip()

    corpus = " \n ".join(corpus_parts)
    corpus = decimal_text(corpus)
    corpus_dec = re.sub(r"(?<=\d)\s*\.\s*(?=\d)", ".", corpus)
    corpus_dec = re.sub(r"(?<![\w.,])\d{1,3}(?:,\d{3})+(?!\d|,\d)",
                        lambda match: match.group().replace(",", ""), corpus_dec)
    count_units = {"构型":"configuration", "结构":"structure", "configuration":"configuration",
                   "configurations":"configuration", "structure":"structure", "structures":"structure"}
    count_noun = count_units.get(str(finding.get("unit") or "").strip().lower())
    if count_noun:
        from decimal import Decimal
        scales = {"k":1000, "K":1000, "M":1000000}
        compact_count = re.compile(
            r"(?<![\w.,+−-])(\d+(?:\.\d+)?)([kKM])\s+"
            r"(?:(?:unique|training|atomic|MP)\s+){0,2}(configurations?|structures?)\b")
        def expand_count(match):
            if match[3].rstrip("s") != count_noun:
                return " "
            return format(Decimal(match[1]) * scales[match[2]], "f") + " " + match[3]
        corpus_dec = compact_count.sub(expand_count, corpus_dec)

    # A spelled-out count must name the object counted. A generic classifier
    # such as 个 is informative only when the metric identifies DFT calculations.
    raw_unit = re.split(r"[（(]", str(finding.get("unit") or ""), maxsplit=1)[0].strip()
    metric = str(finding.get("metric") or "")
    words = "zero one two three four five six seven eight nine ten".split()
    if raw_unit in {"题", "题目", "problems", "problem"}:
        phrasing = r"(?<!not )(?<!never )\b(?:solves|solved)\s+(?P<count>WORDS)\s+problems?\b"
    elif (raw_unit in {"个", "次", "calculations", "calculation"} and "DFT" in metric
            and re.search(r"计算|calculation", metric, re.I)):
        phrasing = r"\bwith\s+(?:just\s+)?(?P<count>WORDS)\s+single[-‐]point\s+DFT\s+calculations?\b"
    else:
        phrasing = None
    if phrasing:
        pattern = phrasing.replace("WORDS", "|".join(words))
        corpus_dec = re.sub(pattern, lambda m: str(words.index(m["count"].lower())), corpus_dec, flags=re.I)

    found = False
    for v in variants:
        before = r"(?<![\d+\-.,])" if v[0].isdigit() else r"(?<![\d.])"
        after = r"(?!\d|[.,]\d)" if v[-1].isdigit() else ""
        if re.search(before + re.escape(v) + after, corpus_dec):
            found = True
            break

    if not found:
        s_val = quote_text(str(val)).strip()
        m_sci = re.fullmatch(
            r"([+-]?\d+(?:\.\d+)?)\s*(?:[eE]\+?|[×xX·\*]\s*10\s*\^?\s*\+?)([+-]?\d+)",
            s_val,
        )
        if m_sci:
            mant, exp = m_sci.group(1), m_sci.group(2)
            mant_clean = mant.rstrip("0").rstrip(".") if "." in mant else mant
            for m_cand in {mant, mant_clean}:
                if not m_cand:
                    continue
                pat = rf"(?<![\d.]){re.escape(m_cand)}\s*(?:[eE]\+?|[×xX·\*]?\s*10\s*\^?\s*\+?){re.escape(exp)}(?!\d)"
                if re.search(pat, corpus_dec):
                    found = True
                    break

    if not found:
        # Compare equivalent scientific and ordinary decimal representations exactly.
        from decimal import Decimal, InvalidOperation
        number_text = re.sub(r"([+-]?\d+(?:\.\d+)?)\s*[×xX·*]\s*10\s*\^?\s*([+-]?\d+)",
                             r"\1e\2", corpus_dec)
        try:
            expected_number = Decimal(str(val))
            tokens = re.findall(r"(?<![\w.,])[+-]?(?:\d+(?:\.\d+)?|\.\d+)(?:[eE][+-]?\d+)?(?!\w|[.,]\d)", number_text)
            found = expected_number.is_finite() and any(Decimal(token) == expected_number for token in tokens)
        except InvalidOperation:
            pass

    issues: list[str] = []
    warnings: list[str] = []
    if not found:
        issues.append(f"numeric value {val!r} not found in matched evidence")

    unit = str(finding.get("unit") or "").strip()
    if unit == "%" and re.search(r"percentage points?|百分点", corpus, re.I) and "%" not in corpus:
        warnings.append("unit '%' may confuse percentage change with percentage points in cited text")
    return issues, warnings


# --------------------------------------------------------------------------- #
# Main
# --------------------------------------------------------------------------- #

def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        try:
            sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--skeleton", required=True)
    ap.add_argument("--draft", required=True)
    ap.add_argument("--case-json", default=None)
    ap.add_argument("--task-md", default=None)
    ap.add_argument("--out", required=True)
    ap.add_argument("--repair-heading-anchors", action="store_true",
                    help="use a unique exact quotation on the same page to recover a heading-only block ID")
    ap.add_argument("--notes-md", default=None, help=argparse.SUPPRESS)
    a = ap.parse_args(argv)

    draft = deepcopy(_load(a.draft))
    if not isinstance(draft, dict):
        draft = {}
    run_status = draft.get("run_status") if isinstance(draft.get("run_status"), dict) else {}
    requested = run_status.get("status")
    if requested == "complete":
        requested = "success"
    skel = {} if requested == "refused" and not os.path.exists(a.skeleton) else _load(a.skeleton)
    case_path = a.case_json or find_case_file(None)
    task_path = a.task_md or find_task_file(case_path)
    case = _load(case_path) if (case_path and os.path.exists(case_path)) else {}
    task_md = open(task_path, encoding="utf-8-sig").read() if (task_path and os.path.exists(task_path)) else ""

    blocks = {b["bid"]: b for b in skel.get("blocks", [])}
    sections = {s["sid"]: s for s in skel.get("sections", [])}
    figures = asset_index(skel)
    pages = skel.get("pages", 0)
    problems: list[str] = []
    validation_warnings: list[str] = []
    fidelity_issues: list[dict] = []
    unverified: list[str] = []
    cited_figures: set[str] = set()
    vreport: dict[str, Any] = {
        "anchors_checked": 0, "anchors_ok": 0, "anchors_coarse": 0, "anchors_failed": 0, "failures": []
    }
    heading_repairs = []

    def check_evidence(evs: Any, where: str, required: bool = True) -> list[dict]:
        if isinstance(evs, (dict, str)):
            evs = [evs]
        elif not isinstance(evs, list):
            evs = []
        checked = []
        for raw_ev in evs:
            ev = {"anchor": raw_ev, "quote": None} if isinstance(raw_ev, str) else (raw_ev if isinstance(raw_ev, dict) else {})
            anchor, quote = ev.get("anchor"), ev.get("quote")
            r = validate_anchor(anchor, quote, blocks, pages, sections, figures)
            if not r["quote_matched"]:
                new_anchor = unique_heading_repair(anchor, quote, blocks)
                if new_anchor:
                    heading_repairs.append({"where": where, "submitted_anchor": anchor,
                                            "source_anchor": new_anchor, "quote": quote,
                                            "applied": a.repair_heading_anchors})
                    if a.repair_heading_anchors:
                        ev = {**ev, "submitted_anchor": anchor, "anchor": new_anchor}
                        anchor = new_anchor
                        r = validate_anchor(anchor, quote, blocks, pages, sections, figures)
            vreport["anchors_checked"] += 1
            verified = r["verified"]
            if verified == "ok":
                vreport["anchors_ok"] += 1
            elif verified == "location_only":
                vreport["anchors_coarse"] += 1
            else:
                vreport["anchors_failed"] += 1
                fail_entry: dict[str, Any] = {
                    "where": where, "anchor": anchor, "quote": str(quote or "")[:80], "issues": r["issues"],
                }
                if r.get("suggested_anchor"):
                    fail_entry["suggested_anchor"] = r["suggested_anchor"]
                vreport["failures"].append(fail_entry)
            anchor_id = anchor.strip() if isinstance(anchor, str) else ""
            if r["location_exists"] and anchor_id in figures:
                cited_figures.add(anchor_id)
            item_out = {
                **ev,
                "page": r["page"],
                "verified": verified,
                "location_exists": r["location_exists"],
                "quote_matched": r["quote_matched"],
            }
            if r["issues"]:
                item_out["note"] = "; ".join(r["issues"])
            if r.get("suggested_anchor"):
                item_out["suggested_anchor"] = r["suggested_anchor"]
            checked.append(item_out)
        if required and not any(e["quote_matched"] for e in checked):
            unverified.append(where)
        return checked

    def check_findings(findings_list: Any, where: str) -> list[dict]:
        if not isinstance(findings_list, list):
            return []
        for i, finding in enumerate(findings_list, 1):
            if not isinstance(finding, dict):
                continue
            label = f"{where}:{i}"
            finding["evidence"] = check_evidence(finding.get("evidence"), label)
            if not filled_value(finding.get("statement")) or finding.get("review") != "supported":
                problems.append(f"{label} lacks a supported conclusion from the evidence review")
            quantities = finding.get("quantities")
            if isinstance(quantities, list) and quantities:
                f_issues, f_warns = [], []
                for qi, quantity in enumerate(quantities, 1):
                    if not isinstance(quantity, dict) or quantity.get("value") is None:
                        f_issues.append(f"quantity {qi} needs a value")
                        continue
                    quantity["evidence"] = check_evidence(quantity.get("evidence"), f"{label}:quantity:{qi}")
                    errs, warns = check_numeric_grounding({**quantity, "review": "supported"}, quantity["evidence"], blocks)
                    errs.extend(table_quantity_issues(quantity, skel, quantity["evidence"], quote_text, check_numeric_grounding))
                    f_issues.extend(errs)
                    f_warns.extend(warns)
                    if not quantity.get("metric"):
                        f_issues.append(f"quantity {qi} needs a metric/endpoint")
                    for context_key in ("source_row", "source_column"):
                        context = quantity.get(context_key)
                        if context and not any(has_quote(blocks.get(e.get("anchor"), {}).get("text", ""), str(context)) for e in quantity["evidence"] if e.get("quote_matched")):
                            f_issues.append(f"quantity {qi} {context_key} absent from its evidence block")
            else:
                f_issues, f_warns = check_numeric_grounding(finding, finding["evidence"], blocks)
                if finding.get("value") is not None:
                    f_issues.extend(table_quantity_issues(finding, skel, finding["evidence"], quote_text, check_numeric_grounding))
            for msg in f_issues:
                problems.append(f"{label} {msg}")
                fidelity_issues.append({"where": label, "issue": msg, "value": finding.get("value")})
            for msg in f_warns:
                validation_warnings.append(f"{label} {msg}")
        return findings_list

    raw_sections = draft.get("sections")
    section_notes: list[dict] = [
        {k: v for k, v in s.items() if not (isinstance(k, str) and k.startswith("_"))}
        for s in (raw_sections if isinstance(raw_sections, list) else [])
        if isinstance(s, dict)
    ]
    findings = check_findings(draft.get("findings"), "finding")

    for section in section_notes:
        sid = section.get("sid", "?")
        where = f"section:{sid}"
        section_findings = check_findings(section.get("findings"), f"{where}:finding")
        if "findings" in section:
            section["findings"] = section_findings
        has_claim = any(
            filled_value(section.get(key))
            for key in ("method", "results", "conclusion", "limitations", "assumptions", "derivation", "positions", "source_basis")
        )
        if not any(filled_value(section.get(key)) for key in ("purpose", "not_reported")) and not has_claim and not section_findings:
            problems.append(f"{where} has no section notes")
        section["evidence"] = check_evidence(
            section.get("evidence"), where, not section_findings and (has_claim or not section.get("not_reported"))
        )
        # Check section evidence locality against skeleton page span
        if sid in sections:
            ps, pe = sections[sid].get("page_start", 1), sections[sid].get("page_end", pages)
            matched_pages = [e["page"] for e in section["evidence"] if e.get("quote_matched") and e.get("page") is not None]
            if matched_pages and all(not (ps - 1 <= pg <= pe + 1) for pg in matched_pages):
                validation_warnings.append(f"{where} evidence pages {matched_pages} fall outside section span [{ps}, {pe}]")
        for fid in section.get("figures") or []:
            if fid in figures:
                cited_figures.add(fid)
            else:
                problems.append(f"{where} cites unknown figure or table {fid}")

    body_sids = [s["sid"] for s in expected_sections(skel)]
    alignment_issue = section_alignment_issue(skel, body_sids)
    section_counts = Counter(s.get("sid") or "" for s in section_notes)
    covered = set(section_counts) & sections.keys()
    missing_sections = [sid for sid in body_sids if sid not in covered]
    bad_sids = sorted(section_counts.keys() - sections.keys())
    duplicates = [sid for sid, count in section_counts.items() if count > 1]
    order = {sid: i for i, sid in enumerate(sections)}
    section_notes.sort(key=lambda section: order.get(section.get("sid"), len(order)))

    card = draft.get("paper_card") if isinstance(draft.get("paper_card"), dict) else {}
    add_reported_model_default(card, section_notes, blocks, _detect_language(draft, task_md, [], section_notes, []) == "zh")
    card_out = []
    for fname, desc in CARD_FIELDS.items():
        v = card.get(fname)
        if not filled_value(v):
            card_out.append({"field": fname, "description": desc, "status": "missing", "value": None, "source": None, "evidence": []})
            continue
        if isinstance(v, str):
            v = {"value": v}
        elif not isinstance(v, dict):
            v = {"value": str(v)}
        src = v.get("source", "reported")
        value = v.get("value")
        if src not in FIELD_SOURCES:
            problems.append(f"card:{fname} has unknown source {src!r}")
        complete = filled_value(value) or src == "not_reported" or (
            src in ("uncertain", "conflicting") and filled_value(v.get("note"))
        )
        ev_out = check_evidence(v.get("evidence"), f"card:{fname}", filled_value(value) and src != "not_reported")
        card_out.append({
            "field": fname, "description": desc, "status": "filled" if complete else "missing",
            "value": value, "source": src, "evidence": ev_out, "note": v.get("note"),
        })
    filled = [c for c in card_out if c["status"] == "filled"]
    has_main_findings = any(c["field"] == "main_findings" and filled_value(c.get("value")) for c in filled)
    if draft.get("paper_type") and has_main_findings and not findings:
        problems.append("paper overview lacks individual findings with evidence")

    kps = draft.get("knowledge_points") if isinstance(draft.get("knowledge_points"), list) else []
    kps = [kp for kp in kps if isinstance(kp, dict)]
    for kp in kps:
        kp["evidence"] = check_evidence(kp.get("evidence"), f"kp:{kp.get('id', '?')}")
    kp_ids = Counter(k.get("id") or "" for k in kps)
    dup_ids = sorted(i for i, count in kp_ids.items() if count > 1)
    kp_terms = Counter(
        term for k in kps
        for term in {_norm(t) for t in [k.get("term") or "", *(k.get("aliases") or [])] if isinstance(t, str)}
        if term
    )
    dup_terms = sorted(t for t, count in kp_terms.items() if count > 1)

    required_questions = questions_from(case, task_md)
    extra_raw = draft.get("required_questions") if isinstance(draft.get("required_questions"), list) else []
    extra_questions = questions_from({"questions": extra_raw}, None)
    question_map = {q["qid"]: q["question"] for q in required_questions}
    for q in extra_questions:
        question_map.setdefault(q["qid"], q["question"])

    manifest_path = os.path.join(os.path.dirname(a.draft), "questions.json")
    if os.path.isfile(manifest_path):
        for q in questions_from({"questions": _load(manifest_path)}, None):
            question_map.setdefault(q["qid"], q["question"])
    question_text = {qid: " ".join(wording.split()) for qid, wording in question_map.items()}
    answers_raw = draft.get("answers") if isinstance(draft.get("answers"), list) else []
    answers = []
    answer_counts: Counter[str] = Counter()
    unanswered: list[str] = []
    for ans in answers_raw:
        if not isinstance(ans, dict):
            continue
        qid = question_id(ans.get("qid"))
        ans["qid"] = qid
        if qid in question_map:
            supplied = ans.get("question")
            if isinstance(supplied, str):
                supplied = " ".join(supplied.split())
                if supplied and supplied != question_text[qid]:
                    matches = [other for other, wording in question_text.items() if wording == supplied]
                    if matches:
                        problems.append(f"answer:{qid} has a mismatched question: draft wording matches {matches}")
                        continue
            ans["question"] = question_map[qid]
        answers.append(ans)
        answer_counts[qid] += 1
        unresolved = ans.get("status") in ("not_reported", "cannot_determine", "uncertain", "conflicting")
        ans["evidence"] = check_evidence(ans.get("evidence"), f"answer:{qid}", not unresolved)
        if not unresolved:
            problems.extend(f"answer:{qid} {message}" for message in answer_quantity_issues(ans))
        if not unresolved and (ans.get("quantities") or quantitative_tokens(ans.get("answer", ""))):
            checked_answer = check_findings([{
                "statement": ans.get("answer"), "review": "supported",
                "value": ans.get("value"), "quantities": ans.get("quantities"),
                "evidence": ans.get("evidence"), "unit": ans.get("unit"),
            }], f"answer:{qid}")
            ans["quantities"] = checked_answer[0].get("quantities")
        if (unresolved and not filled_value(ans.get("reason"))) or (not unresolved and not filled_value(ans.get("answer"))):
            unanswered.append(qid)
    if answers and not question_map:
        problems.append("answers supplied without an authoritative question manifest; save task questions in case.json or questions.json")
    unexpected = [qid for qid in answer_counts if question_map and qid not in question_map]
    if unexpected:
        problems.append(f"unexpected answer IDs: {unexpected}")
    for index, discrepancy in enumerate(draft.get("source_discrepancies") or [], 1):
        if isinstance(discrepancy, dict) and not discrepancy.get("description"):
            claim = discrepancy.get("claim")
            if isinstance(claim, str) and claim.strip():
                discrepancy["description"] = claim
        if not isinstance(discrepancy, dict) or not discrepancy.get("description"):
            problems.append(f"source_discrepancy:{index} needs a description")
            continue
        discrepancy["evidence"] = check_evidence(discrepancy.get("evidence"), f"source_discrepancy:{index}")
        if not distinct_discrepancy_evidence(discrepancy["evidence"], blocks):
            problems.append(f"source_discrepancy:{index} needs two distinct matched blocks or separate complete source sentences")
    problems.extend(review_checks(draft, blocks, has_quote, quote_text))
    claim_reviews = draft.get("claim_reviews", [])
    if not isinstance(claim_reviews, list):
        problems.append("claim_reviews must be a list")
        claim_reviews = []
    draft["claim_reviews"] = claim_reviews
    for index, review in enumerate(claim_reviews, 1):
        label = f"claim_review:{index}"
        if not isinstance(review, dict):
            problems.append(f"{label} must be an object")
            continue
        if not all(isinstance(review.get(key), str) and review[key].strip() for key in ("claim", "basis")):
            problems.append(f"{label} needs the reviewed claim and a source-based explanation")
        review["evidence"] = check_evidence(review.get("evidence"), label)
        if "measurement_binding" in review:
            binding = review["measurement_binding"]
            if not isinstance(binding, dict) or not all(
                isinstance(binding.get(key), str) and binding[key].strip()
                for key in ("source_condition", "source_measurement")
            ):
                problems.append(f"{label} measurement_binding needs source_condition and source_measurement")
            elif not any(
                ev["quote_matched"]
                and binding_fragment(blocks[ev["anchor"].strip()]["text"], ev["quote"], measurement=True)
                and measurement_pair_matches(ev["quote"], binding["source_condition"], binding["source_measurement"])
                for ev in review["evidence"]
            ):
                message = "source condition and measurement must occur together in one matched quote"
                problems.append(f"{label} {message}")
                fidelity_issues.append({"where": label, "issue": message, "value": binding["source_measurement"]})
        if review.get("review") != "confirmed":
            problems.append(f"{label} has an unresolved source interpretation")
    for ans in answers:
        if re.search(r"公式|equation|formula", str(ans.get("question", "")), re.I):
            records = [c for c in draft.get("formula_checks", []) if isinstance(c, dict) and c.get("qid") == ans["qid"]]
            numbers = set(re.findall(r"\((\d+\.\d+)\)", str(ans.get("question", ""))))
            ranges = re.findall(r"\((\d+)\.(\d+)\)\s*[–—-]\s*\(\1\.(\d+)\)", str(ans.get("question", "")))
            for chapter, first, last in ranges:
                numbers.update(f"{chapter}.{i}" for i in range(int(first), min(int(last) + 1, int(first) + 100)))
            recorded = {str(c.get("equation_id", "")).strip("()") for c in records}
            if numbers - recorded:
                problems.append(f"answer:{ans['qid']} lacks formula reviews for {sorted(numbers - recorded)}")
            if not records:
                problems.append(f"answer:{ans['qid']} needs formula_checks with visual transcriptions")
    missing_questions = [qid for qid in question_map if qid not in answer_counts]
    for qid in missing_questions:
        answers.append({
            "qid": qid, "question": question_map[qid], "answer": None,
            "status": "missing", "reason": "No answer supplied in the draft.", "evidence": [],
        })
    q_order = {qid: i for i, qid in enumerate(question_map)}
    answers.sort(key=lambda ans: q_order.get(ans["qid"], len(q_order)))

    if alignment_issue and requested != "refused":
        problems.append(alignment_issue)
    if not section_notes:
        problems.append("no section notes")
    if not kps:
        problems.append("no knowledge points")
    if vreport["anchors_failed"]:
        problems.append(f"{vreport['anchors_failed']} anchor/quote verification failures")
    if missing_sections:
        problems.append(f"{len(missing_sections)} of {len(body_sids)} body sections not covered")
    if len(filled) != len(CARD_FIELDS):
        problems.append("paper card has missing fields")
    if unverified:
        problems.append(f"items lacking a matched block quote: {unverified}")
    if bad_sids or duplicates:
        problems.append(f"unknown or duplicate section IDs: {bad_sids + duplicates}")
    if dup_ids or dup_terms or "" in kp_ids:
        problems.append("missing or duplicate knowledge-point IDs or repeated terms/aliases")
    if missing_questions or unanswered:
        problems.append(f"missing or incomplete answers: {missing_questions + unanswered}")
    if any(not qid or count > 1 for qid, count in answer_counts.items()):
        problems.append("missing or duplicate answer IDs")

    # Non-blocking depth warnings
    shallow_count = sum(
        1 for s in section_notes
        if s.get("sid") in set(body_sids)
        and not any(filled_value(s.get(k)) for k in ("method", "results", "conclusion", "limitations", "assumptions", "derivation", "positions", "source_basis"))
        and not s.get("findings")
    )
    if len(body_sids) >= 3 and shallow_count >= max(2, len(body_sids) // 2):
        problems.append(f"{shallow_count}/{len(body_sids)} body sections contain only purpose without method, results, or conclusion")
    if pages >= 3 and len(kps) < 2:
        validation_warnings.append(f"only {len(kps)} knowledge point(s) extracted for a {pages}-page paper")
    if figures and not cited_figures:
        validation_warnings.append("paper contains figures/tables but none are referenced in section notes or evidence")

    required_fields, field_specs = contract_field_specs(case)
    field_reasons = draft.get("case_output_reasons") if isinstance(draft.get("case_output_reasons"), dict) else {}
    case_id = case_id_from(case, task_md) or os.path.basename(os.path.dirname(os.path.abspath(a.out)))
    skel_meta = skel.get("metadata") if isinstance(skel.get("metadata"), dict) else {}
    inferred_title = skel_meta.get("title") or skel_meta.get("detected_title")

    coverage = {
        "formula_reviews": len(draft.get("formula_checks") or []),
        "source_discrepancies": len(draft.get("source_discrepancies") or []),
        "excluded_sections": [s["sid"] for s in sections.values() if s["sid"] not in body_sids],
        "body_sections_total": len(body_sids),
        "body_sections_covered": len(set(body_sids) & covered),
        "section_alignment_issue": alignment_issue,
        "sections_missing": missing_sections,
        "unknown_section_ids": bad_sids,
        "card_fields_filled": len(filled),
        "card_fields_total": len(CARD_FIELDS),
        "figures_total": len(figures),
        "figures_referenced": len(cited_figures),
        "knowledge_points": len(kps),
        "required_question_ids": list(question_map),
        "questions_missing": missing_questions,
        "answers_incomplete": unanswered,
        "questions_unresolved": [
            ans["qid"] for ans in answers if ans["qid"] in question_map
            and ans.get("status") in ("not_reported", "cannot_determine", "uncertain", "conflicting")
        ],
        "required_output_fields": required_fields,
    }
    result: dict[str, Any] = {
        "case_id": case_id,
        "input": {
            "case_json": case,
            "source_pdf": skel.get("source"),
            "skeleton_path": os.path.abspath(a.skeleton),
            "skeleton_sha256": hashlib.sha256(open(a.skeleton, "rb").read()).hexdigest() if os.path.isfile(a.skeleton) else None,
            "pages": pages,
            "heading_method": skel.get("heading_method"),
            **({"paper_title": inferred_title} if inferred_title else {}),
        },
        "run_status": {
            "status": requested,
            "reason": run_status.get("reason"),
            "problems": problems,
            "generated_at": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
            "skill": "paper-structured-notes",
            "stage": "build_notes",
        },
        "result": {
            "paper_card": card_out,
            "sections": section_notes,
            "knowledge_points": kps,
            "answers": answers,
            "findings": findings,
            "formula_checks": draft.get("formula_checks", []),
            **({"claim_reviews": claim_reviews} if claim_reviews else {}),
            "source_discrepancies": draft.get("source_discrepancies", []),
            "paper_type": draft.get("paper_type"),
            "figures_in_paper": list(figures.values()),
            "figures_referenced": sorted(cited_figures),
        },
        "evidence": {
            "anchor_format": "p{page}:b{block}, with a verbatim quote for content verification",
            "verification": vreport,
            "coverage": coverage,
            "section_map": [
                {
                    "sid": s["sid"],
                    "number": s.get("number"),
                    "title": s["title"],
                    "pages": [s.get("page_start"), s.get("page_end")],
                    "anchor": s.get("anchor"),
                }
                for s in sections.values()
            ],
        },
        "uncertainty": {
            "not_reported_fields": [c["field"] for c in card_out if c["source"] == "not_reported"],
            "uncertain_fields": [c["field"] for c in card_out if c["source"] == "uncertain"],
            "conflicting_fields": [c["field"] for c in card_out if c["source"] == "conflicting"],
            "unverified_items": unverified,
            "duplicate_kp_ids": dup_ids,
            "duplicate_kp_terms": dup_terms,
            "figures_without_caption_read": sorted(figures.keys() - cited_figures),
            "fidelity_issues": fidelity_issues,
            "case_output_reasons": field_reasons,
            "agent_declared": draft.get("uncertainty") or [],
            "notes_on_extraction": draft.get("extraction_notes") or [],
        },
        "change_log": draft.get("change_log") if isinstance(draft.get("change_log"), list) else [],
    }

    missing_fields, schema_errors = apply_case_outputs(
        result,
        draft.get("case_outputs") or {},
        required_fields,
        field_reasons,
        field_specs,
        out_dir=a.out,
    )
    coverage["output_fields_missing"] = missing_fields
    coverage["output_schema_errors"] = schema_errors
    if missing_fields:
        problems.append(f"required output fields without values or reasons: {missing_fields}")
    if schema_errors and requested != "refused":
        problems.append(f"output contract schema errors: {schema_errors}")

    status = requested if requested in STATUS_VALUES else "partial"
    if status == "success" and problems:
        status = "partial"
    if status == "refused":
        problems.clear()
        coverage["output_fields_missing"] = []
        coverage["output_schema_errors"] = []
    result["run_status"]["status"] = status
    if status != "success" and not result["run_status"]["reason"]:
        result["run_status"]["reason"] = "; ".join(problems) or f"Draft declared {status} without details."

    sync_status_fields(result, required_fields)

    summary = {
        "status": status,
        "problems": problems,
        "warnings": validation_warnings,
        **vreport,
        "coverage": coverage,
        "dup_kp_ids": dup_ids,
        "dup_kp_terms": dup_terms,
        "fidelity_issues": fidelity_issues,
    }
    if heading_repairs:
        summary["heading_anchor_repairs"] = heading_repairs
        vreport["heading_anchor_repairs"] = heading_repairs
    lang = _detect_language(draft, task_md, card_out, section_notes, answers)
    md = render_md(result, skel, lang=lang, draft=draft)
    if draft.get("formula_checks") or draft.get("source_discrepancies"):
        md += "\n## Source review records\n\n" + "&#96;&#96;&#96;json\n".replace("&#96;", chr(96)) + json.dumps({
            "formula_checks": draft.get("formula_checks", []),
            "source_discrepancies": draft.get("source_discrepancies", []),
        }, ensure_ascii=False, indent=2) + "\n" + chr(96) * 3 + "\n"
    os.makedirs(a.out, exist_ok=True)
    for name, data in (("result.json", result), ("validation.json", summary)):
        with open(os.path.join(a.out, name), "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=1)
    with open(os.path.join(a.out, "notes.md"), "w", encoding="utf-8") as f:
        f.write(md)
    print(json.dumps(summary, ensure_ascii=False, indent=1))
    return 2 if status == "refused" else 0


# --------------------------------------------------------------------------- #
# Rendering
# --------------------------------------------------------------------------- #

def _detect_language(draft: dict, task_md: str, card_out: list[dict], sections: list[dict], answers: list[dict]) -> str:
    explicit = str(draft.get("language") or "").strip().lower()
    if explicit.startswith("zh"):
        return "zh"
    if explicit.startswith("en"):
        return "en"
    sample = " ".join([
        task_md or "",
        *[str(c.get("value") or "") for c in card_out],
        *[str(s.get("purpose") or "") + " " + str(s.get("conclusion") or "") for s in sections],
        *[str(an.get("answer") or "") for an in answers],
    ])
    return "zh" if len(re.findall(r"[\u4e00-\u9fff]", sample)) >= 8 else "en"


def _fmt_pages(pg: list[int] | None, lang: str) -> str:
    if not pg or len(pg) < 2:
        return ""
    p0, p1 = pg[0], pg[1]
    if lang == "zh":
        return f"（第 {p0} 页）" if p0 == p1 else f"（第 {p0}–{p1} 页）"
    return f" (p. {p0})" if p0 == p1 else f" (pp. {p0}–{p1})"


def evidence_label(evs: list[dict], include_quotes: bool = False) -> str:
    labels = []
    seen = set()
    for ev in evs:
        anchor = ev.get("anchor")
        if not anchor:
            continue
        label = f"`{anchor}`"
        if ev.get("verified") != "ok":
            label += " (" + str(ev.get("verified") or "unverified").replace("_", " ") + ")"
        if include_quotes and ev.get("quote_matched") and isinstance(ev.get("quote"), str):
            q = quote_text(ev["quote"])
            if len(q) > 100:
                q = q[:97] + "..."
            label += f' ("{q}")'
        if label not in seen:
            seen.add(label)
            labels.append(label)
    return ", ".join(labels)


def render_finding(finding: dict, lang: str = "en") -> str:
    line = str(finding.get("statement", ""))
    details = []
    labels = (
        ("conditions", "条件" if lang == "zh" else "Conditions"),
        ("comparison", "对照" if lang == "zh" else "Comparator"),
        ("metric", "指标" if lang == "zh" else "Metric"),
    )
    for field, label in labels:
        if filled_value(finding.get(field)):
            details.append(f"{label} · {finding[field]}")
    if filled_value(finding.get("value")):
        val_lbl = "数值" if lang == "zh" else "Value"
        unit = str(finding.get("unit") or "").strip()
        val_str = f"{finding['value']}{unit}" if unit in ("%", "‰", "°", "°C", "°F") else f"{finding['value']} {unit}".rstrip()
        details.append(f"{val_lbl} · {val_str}")
    ev_txt = evidence_label(finding.get("evidence") or [], include_quotes=True)
    if ev_txt:
        details.append(ev_txt)
    if finding.get("review") != "supported":
        fallback = "证据支持度待复核" if lang == "zh" else "Evidence support requires review"
        details.append(finding.get("reason") or fallback)
    return "- " + line + (" — " + " · ".join(details) if details else "")


def _card_list_from_result(raw_card: Any) -> list[dict]:
    if isinstance(raw_card, list):
        return raw_card
    if isinstance(raw_card, dict):
        out = []
        for fname in CARD_FIELDS:
            v = raw_card.get(fname)
            if isinstance(v, dict):
                out.append({"field": fname, **v})
            else:
                out.append({"field": fname, "value": v, "source": "reported" if v else "not_reported", "evidence": []})
        return out
    return []


def render_md(result: dict, skel: dict, lang: str = "en", draft: dict | None = None) -> str:
    r = result["result"]
    ev = result["evidence"]
    cov = ev["coverage"]
    ver = ev["verification"]
    card_list = _card_list_from_result(r.get("paper_card"))
    card = {c["field"]: c for c in card_list if isinstance(c, dict) and c.get("field")}
    status = result["run_status"]
    filename = os.path.basename(skel.get("source") or "")
    skel_meta = skel.get("metadata") if isinstance(skel.get("metadata"), dict) else {}
    title = result.get("paper_title") or skel_meta.get("title") or skel_meta.get("detected_title") or filename or "Structured notes"
    lines = [f"# {title}", ""]

    zh = lang == "zh"
    H = {
        "glance": "## 概览" if zh else "## At a glance",
        "rq": "**研究问题**" if zh else "**Research question**",
        "mf": "**主要发现**" if zh else "**Main findings**",
        "pending_rev": "关键发现待证据复核。" if zh else "Findings are pending evidence review.",
        "applies": "**适用范围与条件**" if zh else "**Applies to**",
        "limits": "**局限性**" if zh else "**Limitations**",
        "card": "## 论文卡片" if zh else "## Paper card",
        "sec_notes": "## 分节笔记" if zh else "## Section notes",
        "kps": "## 知识点" if zh else "## Knowledge points",
        "qa": "## 任务问答" if zh else "## Task questions",
        "ev_open": "## 证据校验与未决事项" if zh else "## Evidence and open items",
        "not_rep": "未报告" if zh else "Not reported",
        "pending": "待补充" if zh else "Pending",
    }

    def card_excerpt(key: str) -> str:
        field = card.get(key) or {}
        value = field.get("value") if filled_value(field.get("value")) else field.get("note")
        if not value:
            return H["not_rep"] if field.get("source") == "not_reported" else H["pending"]
        source = evidence_label(field.get("evidence") or [])
        qualifier = f" ({field['source']})" if field.get("source") in ("uncertain", "conflicting") else ""
        return str(value) + qualifier + (f" — {source}" if source else "")

    if status["status"] != "success":
        lines.extend([f"**{status['status']}** · {status['reason']}", ""])
    if status["status"] == "refused":
        return "\n".join(lines)

    lines.extend([H["glance"], "", f"{H['rq']} · {card_excerpt('research_question')}", ""])
    top_findings = r.get("findings") or []
    reviewed = [
        f for f in top_findings
        if f.get("review") == "supported"
        and filled_value(f.get("statement"))
        and any(e.get("quote_matched") for e in (f.get("evidence") or []))
        and all(e.get("location_exists") and e.get("verified") != "failed" for e in (f.get("evidence") or []))
    ]
    lines.extend(render_finding(f, lang=lang) for f in reviewed)
    if not top_findings:
        lines.append(f"{H['mf']} · {card_excerpt('main_findings')}")
    elif not reviewed:
        lines.append(H["pending_rev"])
    lines.extend(["", f"{H['applies']} · {card_excerpt('scope_conditions')}", ""])
    if filled_value((card.get("limitations") or {}).get("value")):
        lines.extend([f"{H['limits']} · {card_excerpt('limitations')}", ""])

    lines.extend([H["card"], "", "| 字段 | 内容 | 来源 |" if zh else "| Field | Notes | Source |", "|---|---|---|"])
    zh_card_fields = {
        "research_question": "研究问题", "data": "数据与样本", "method": "方法与设置",
        "main_findings": "主要发现", "conclusion": "结论", "limitations": "局限性",
        "scope_conditions": "适用范围与条件", "open_questions": "未决问题",
    }
    zh_card_src = {
        "reported": "论文报告", "not_reported": "未报告", "uncertain": "不确定",
        "conflicting": "存在冲突", "missing": "缺失",
    }
    for c in card_list:
        value = " ".join(card_excerpt(c["field"]).splitlines()).replace("|", r"\|")
        f_lbl = zh_card_fields.get(c["field"], c["field"].replace("_", " ")) if zh else c["field"].replace("_", " ")
        s_raw = c.get("source") or "missing"
        s_lbl = zh_card_src.get(s_raw, s_raw) if zh else s_raw
        lines.append(f"| {f_lbl} | {value} | {s_lbl} |")

    lines.extend(["", H["sec_notes"], ""])
    section_map = {m["sid"]: m for m in ev["section_map"]}
    sec_field_order = (
        "purpose", "link_to_previous", "conditions", "controls", "assumptions",
        "derivation", "positions", "source_basis", "method", "results",
        "conclusion", "limitations", "not_reported",
    )
    sec_zh_labels = {
        "purpose": "本节目的", "link_to_previous": "与上节衔接", "conditions": "实验条件",
        "controls": "对照组/基线", "assumptions": "假设条件", "derivation": "推导思路",
        "positions": "主要观点", "source_basis": "文献依据", "method": "方法",
        "results": "结果", "conclusion": "结论", "limitations": "局限性", "not_reported": "未报告项",
    }
    for s in r.get("sections", []):
        m = section_map.get(s.get("sid"), {})
        pg = m.get("pages")
        sec_title = m.get("title") or s.get("sid") or "Unknown section"
        number = m.get("number")
        if number and not sec_title.startswith(str(number)):
            sec_title = f"§{number} {sec_title}"
        suffix = _fmt_pages(pg, lang)
        lines.extend([f"### {sec_title}{suffix}", ""])
        for key in sec_field_order:
            if filled_value(s.get(key)):
                lbl = sec_zh_labels[key] if zh else key.replace("_", " ").capitalize()
                lines.append(f"- **{lbl}** · {s[key]}")
        lines.extend(render_finding(f, lang=lang) for f in (s.get("findings") or []))
        if s.get("figures"):
            lbl = "相关图表" if zh else "Figures and tables"
            lines.append(f"- **{lbl}** · " + ", ".join(s["figures"]))
        if s.get("evidence"):
            lbl = "依据" if zh else "Source"
            lines.append(f"- **{lbl}** · " + evidence_label(s["evidence"], include_quotes=True))
        lines.append("")

    lines.extend([H["kps"], ""])
    for k in r.get("knowledge_points", []):
        ktype = f"[{k['type']}] " if k.get("type") else ""
        lines.append(f"- **{k.get('term', '')}** ({k.get('id', '')}) {ktype}· {k.get('statement', '')}")
        for key, zh_k in (("aliases", "别名"), ("conditions", "适用条件"), ("related", "关联")):
            if k.get(key):
                value = ", ".join(k[key]) if isinstance(k[key], list) else k[key]
                lines.append(f"  - **{zh_k if zh else key.capitalize()}** · {value}")
        if k.get("evidence"):
            lines.append(f"  - **{'依据' if zh else 'Source'}** · " + evidence_label(k["evidence"], include_quotes=True))

    if r.get("answers"):
        lines.extend(["", H["qa"], ""])
        zh_status = {
            "not_reported": "未报告",
            "cannot_determine": "无法判断",
            "uncertain": "不确定",
            "conflicting": "存在冲突",
            "missing": "缺失",
        }
        for an in r["answers"]:
            lines.append(f"- **{an['qid']} · {an.get('question') or ''}**")
            if an.get("answer") is not None and filled_value(an.get("answer")):
                lines.append(f"  - {an['answer']}")
            if an.get("reason"):
                st_key = an.get("status") or "Reason"
                st_lbl = zh_status.get(st_key, st_key.replace("_", " ")) if zh else st_key.replace("_", " ")
                lines.append(f"  - **{st_lbl}** · {an['reason']}")
            if an.get("evidence"):
                lines.append(f"  - **{'依据' if zh else 'Source'}** · " + evidence_label(an["evidence"], include_quotes=True))

    case_outputs = (draft or {}).get("case_outputs") if isinstance(draft, dict) else None
    if isinstance(case_outputs, dict) and case_outputs:
        custom_keys = [k for k in case_outputs if k not in ("paper_title",)]
        if custom_keys:
            lines.extend(["", "## 案例交付字段" if zh else "## Case contract outputs", ""])

            def _render_co(key: str, val: Any, indent: str = "") -> None:
                if isinstance(val, str):
                    lines.append(f"{indent}- **{key}** · {val}")
                elif isinstance(val, (int, float, bool)) or val is None:
                    lines.append(f"{indent}- **{key}** · `{json.dumps(val, ensure_ascii=False)}`")
                elif isinstance(val, list):
                    if all(isinstance(x, (str, int, float, bool)) for x in val):
                        lines.append(f"{indent}- **{key}** · " + "、".join(str(x) for x in val))
                    else:
                        lines.append(f"{indent}- **{key}** ({len(val)} items)")
                        for item in val:
                            if isinstance(item, dict):
                                title_k = next((k for k in ("component", "name", "term", "id", "title") if item.get(k)), None)
                                head = str(item[title_k]) if title_k else ""
                                parts = [f"{k}: {v}" for k, v in item.items() if k != title_k and filled_value(v)]
                                summary_line = (f"**{head}** — " if head else "") + " · ".join(parts)
                                lines.append(f"{indent}  - {summary_line}")
                            else:
                                lines.append(f"{indent}  - `{json.dumps(item, ensure_ascii=False)}`")
                elif isinstance(val, dict):
                    lines.append(f"{indent}- **{key}**")
                    for sk, sv in val.items():
                        _render_co(sk, sv, indent + "  ")

            for ck in custom_keys:
                _render_co(ck, case_outputs[ck])

    lines.extend([
        "", H["ev_open"], "",
        (
            f"- {ver['anchors_ok']} 条原文引文匹配，{ver['anchors_coarse']} 条仅位置引用，{ver['anchors_failed']} 条校验失败"
            if zh else
            f"- {ver['anchors_ok']} matched quotes, {ver['anchors_coarse']} location-only references, {ver['anchors_failed']} failed references"
        ),
        (
            f"- 正文章节覆盖：{cov['body_sections_covered']}/{cov['body_sections_total']}"
            if zh else
            f"- {cov['body_sections_covered']}/{cov['body_sections_total']} sections covered"
        ),
    ])
    if filename:
        lines.append(f"- {'来源文件' if zh else 'Source file'} · {filename}")
    for problem in status["problems"]:
        lines.append(f"- {problem}")
    for review in (draft or {}).get("claim_reviews", []):
        if not isinstance(review, dict) or review.get("review") == "confirmed":
            continue
        detail = evidence_label(review["evidence"])
        label = "待核对的主张" if zh else "Claim pending source review"
        lines.append(f"- **{label}** · {review.get('claim', '')} · {review.get('basis', '')} {detail}".rstrip())
    uncertainty = result["uncertainty"]
    for key, zh_u in (
        ("not_reported_fields", "未报告字段"),
        ("uncertain_fields", "不确定字段"),
        ("conflicting_fields", "冲突字段"),
    ):
        if uncertainty[key]:
            lines.append(f"- **{zh_u if zh else key.replace('_', ' ').capitalize()}** · " + ", ".join(uncertainty[key]))
    for path, reason in uncertainty["case_output_reasons"].items():
        lines.append(f"- **{path}** · {reason}")
    lines.extend(f"- {note}" for note in uncertainty["agent_declared"])
    lines.extend(f"- {note}" for note in uncertainty["notes_on_extraction"])
    lines.append("")
    return "\n".join(lines)


if __name__ == "__main__":
    sys.exit(main())
