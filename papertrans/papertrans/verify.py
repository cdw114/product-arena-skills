#!/usr/bin/env python3
"""
papertrans.verify — Deterministic post-translation checks (the "可核验" layer).

Checks per segment:
  coverage      : every segment id in the plan has a translation (missing / extra ids)
  placeholder   : every ⟦..⟧ present exactly once; none unexpected (protect.restore)
  digits        : multiset of numbers in source == numbers in restored translation
  unit          : unit tokens in source ⊆ units in translation (after restore)
  xref          : Fig./Table/Eq./Section references identical
  negation      : count of negation cues (not, no, never, neither, without, unlikely, fail to…)
                  vs target-language negation cues (不, 无, 未, 非, 没有, 否, 难以 …) — mismatch → flag
  hedging       : hedging cues (may, might, suggest, potentially, likely, possibly …) vs (可能, 或许, 似乎, 表明 …)
  glossary      : every TERM placeholder restored → the locked target string appears exactly once
                  (and no other approved target appears where a different term was expected)
  length_ratio  : len(target)/len(source) sanity band (zh: 0.25–1.2) → flag outliers as possible omission/padding
  unsure        : [待确认: …]/[UNSURE: …] markers are listed for human review

Output: verify.json with per-segment verdict (pass | warn | fail), issue list, and summary metrics.
A segment is `fail` if coverage/placeholder/digits/xref/glossary fail; `warn` for negation/hedge/length.
"""
from __future__ import annotations

import json
import re
from collections import Counter
from pathlib import Path
from typing import Any

from .protect import (
    restore, marks_from_json, PLACEHOLDER_RE, extract_citations, extract_canonical_xrefs, term_pattern,
    normalize_quantities, without_figure_references, _DATE_RE, _ZH_TIME_BOUNDARY,
)
from .assemble import backfill
from . import review

NEG_SRC = r"\b(?:not|no|never|neither|nor|without|unlikely|unable|cannot|can't|fail(?:s|ed)? to|lack(?:s|ed)? of|hardly|scarcely|rarely|absence of|free of|independent of)\b"
NEG_SRC_RE = re.compile(NEG_SRC, re.I)
NEG_TGT = {
    "zh": r"(?:不|无|未|非|没有|否|难以|无法|不能|缺少|缺乏|很少|几乎不|罕见|排除|独立于)",
    "en": NEG_SRC,
    "ja": r"(?:ない|ず|ません|未|非)",
}
_ZH_LEXICAL_NON_NEG = re.compile(
    r"(?:非线性|非负|非常|非对称|非参数|非确定|非正式|非平凡|非零|"
    r"不同|不断|不仅|不只|不论|不管|不定|不止|不变|不难|不可避免|不失一般性|不如|不亚于|不仅如此|"
    r"无监督|无限|无数|无论|无关|无偏|无向|无损|无须|无需|无意)"
)
HEDGE_SRC_RE = re.compile(r"\b(?:may|might|could|possibly|potentially|likely|unlikely|suggest(?:s|ed)?|appear(?:s|ed)? to|seem(?:s|ed)? to|putative|proposed|presumably|arguably|perhaps|probably)\b", re.I)
HEDGE_TGT = {"zh": r"(?:可能|或许|似乎|看似|表明|提示|暗示|推测|也许|大概|潜在|倾向于|往往|通常|大致|预计|有望|大约)", "en": r"\b(?:may|might|could|possibly|potentially|likely|suggest|appear|perhaps|probably)\b"}
UNSURE_RE = re.compile(r"\[(?:待确认|UNSURE)[:：][^\]]*\]")
NUM_RE = re.compile(r"(?<![A-Za-z0-9.])\d+(?:\.\d+)?(?:[eE][-−+]?\d+)?(?![A-Za-z0-9])")   # sign-less, not embedded in identifiers
_SUP_MAP = str.maketrans("⁰¹²³⁴⁵⁶⁷⁸⁹₀₁₂₃₄₅₆₇₈₉⁻", "01234567890123456789-")
UNIT_AFTER_NUM = re.compile(r"(?<![A-Za-z0-9.])\d+(?:\.\d+)?(?:\s*[–\-~±]\s*\d+(?:\.\d+)?)?\s?(mg|kg|μg|µg|ng|mol|mmol|km|cm|mm|μm|µm|nm|pm|mL|μL|µL|ms|hr|hrs|day|days|week|weeks|year|years|kDa|Da|eV|keV|MeV|J|kJ|W|mW|kW|V|mV|kV|mA|Hz|kHz|MHz|GHz|Pa|kPa|MPa|GPa|bar|atm|T|K|°C|N|ppm|ppb|M|mM|%)(?![A-Za-z])")
_REPEATED_UNIT = re.compile(rf"\d[ ]*(?:[%％]{{2,}}|‰{{2,}}|(?P<time>天|周|小时|分钟|年)[ ]*(?P=time){_ZH_TIME_BOUNDARY})")

LENGTH_BAND = {"zh": (0.22, 1.3), "ja": (0.3, 1.4), "en": (0.6, 1.6)}
NUMBERED_EQUATION = re.compile(
    r"^\s*[\w∂]+(?:[_^][^\s=]+)?\s*[=≤≥≪≫]\s*.+?\s*\(\d+(?:\.\d+)+\)\.?\s*$",
)


def _norm_sup_scripts(text: str) -> str:
    # Convert Unicode superscripts/subscripts to ASCII ^... while preserving separation from base letters
    def _rep(m: re.Match) -> str:
        return "^" + m.group(0).translate(_SUP_MAP)
    return re.sub(r"[⁰¹²³⁴⁵⁶⁷⁸⁹₀₁₂₃₄₅₆₇₈₉⁻]+", _rep, text)


def _nums(text: str) -> Counter:
    return Counter(NUM_RE.findall(_norm_sup_scripts(normalize_quantities(text))))


def _remask(src: str, marks: list) -> str:
    """Re-create the masked source from the original text + marks (start/end offsets)."""
    ms = marks_from_json(marks) if (marks and isinstance(marks[0], dict)) else marks
    out, last = [], 0
    for mk in sorted(ms, key=lambda m: m.start):
        out.append(src[last:mk.start])
        out.append(mk.surface)
        last = mk.end
    out.append(src[last:])
    return "".join(out)


def _ph_order(text: str, kinds: tuple[str, ...]) -> list[str]:
    out = []
    for m in PLACEHOLDER_RE.finditer(text):
        if m.group(1) in kinds:
            out.append(m.group(0))
    return out


def _order_inversions(src_seq: list[str], tgt_seq: list[str]) -> list[tuple[str, str]]:
    """Pairs (a, b) adjacent in source order but reversed in target order (only for ids present in both)."""
    tgt_pos = {ph: i for i, ph in enumerate(tgt_seq)}
    inv = []
    for i in range(len(src_seq)):
        for j in range(i + 1, len(src_seq)):
            a, b = src_seq[i], src_seq[j]
            if a in tgt_pos and b in tgt_pos and tgt_pos[a] > tgt_pos[b]:
                inv.append((a, b))
    return inv


_WORD_NUMS = {
    "zero": "0", "one": "1", "two": "2", "three": "3", "four": "4",
    "five": "5", "six": "6", "seven": "7", "eight": "8", "nine": "9", "ten": "10",
}
_WORD_NUM_RE = re.compile(r"\b(?:zero|one|two|three|four|five|six|seven|eight|nine|ten)\b", re.I)


def check_segment(sid: str, src: str, tgt_raw: str, marks_json: list[dict], glossary: dict[str, Any],
                  lang: str = "zh", role: str = "body") -> dict[str, Any]:
    marks = marks_from_json(marks_json)
    masked_src = _remask(src, marks)
    restored, rep = restore(tgt_raw, marks)
    target, _, leftover_issues = backfill(tgt_raw, marks_json, glossary, lang=lang)
    unsure = UNSURE_RE.findall(target)
    clean_target = UNSURE_RE.sub("", target).strip()
    clean_raw = UNSURE_RE.sub("", tgt_raw)
    issues: list[dict[str, Any]] = []
    # 1 coverage / placeholders
    for m in rep["missing"]:
        issues.append({"type": "placeholder_missing", "severity": "fail", **m})
    for u in rep["unexpected"]:
        issues.append({"type": "placeholder_unexpected", "severity": "fail", "ph": u})
    for d in rep["duplicated"]:
        issues.append({"type": "placeholder_duplicated", "severity": "fail", **d})
    issues.extend(leftover_issues)
    # 1b placeholder order: numeric/citation/xref/math spans that swap relative order → likely value attached
    #     to the wrong quantity (e.g. "trained for 41.8, scoring 3.5 days"). warn (word order can legitimately change).
    ORDER_KINDS = ("NUM", "CITE", "REF", "MATH")
    src_seq = _ph_order(masked_src, ORDER_KINDS)
    tgt_seq = _ph_order(tgt_raw, ORDER_KINDS)
    inv = _order_inversions(src_seq, tgt_seq)
    if inv:
        by_ph = {m.surface: m for m in marks}
        pairs = [{"a": by_ph[a].original if a in by_ph else a, "b": by_ph[b].original if b in by_ph else b} for a, b in inv[:6]]
        sev = "warn"
        issues.append({"type": "placeholder_order_changed", "severity": sev, "n_inversions": len(inv), "pairs": pairs})
    # 2 numbers (compare on backfilled target without [待确认: ...] notes; tolerate digits attached to source alphanumeric identifiers and spelled-out words)
    num_source, num_target = src, clean_target
    if role == "footnote":
        source_label = re.match(r"^\s*(?:\^\{?(\d{1,3})\}?|(\d{1,3}))[.)]?\s*(?=[A-Z]|https?://)",
                                _norm_sup_scripts(src))
        if source_label:
            number = source_label[1] or source_label[2]
            target_text = _norm_sup_scripts(clean_target)
            target_label = re.match(r"^\s*\^?\{?(\d{1,3})\}?(?!\d)[.)、．]?\s*", target_text)
            if not target_label or target_label[1] != number:
                issues.append({"type": "footnote_number_mismatch", "severity": "fail", "values": [number]})
            num_source = _norm_sup_scripts(src)[source_label.end():]
            num_target = target_text[target_label.end():] if target_label else target_text
    # A figure's number can become alphanumeric when localized (2, A to C → 2A 至 C).
    # Its identity, including the panels, is checked via xref_mismatch below.
    src_nums = _nums(without_figure_references(num_source))
    tgt_nums = _nums(without_figure_references(num_target))
    id_nums = Counter(re.findall(r"(?<=[A-Za-z])(\d+)", _norm_sup_scripts(src)))
    word_nums = Counter(_WORD_NUMS[w.lower()] for w in _WORD_NUM_RE.findall(src))
    glossary_nums: Counter = Counter()
    for mk in marks:
        if mk.kind == "TERM":
            gt = (glossary.get(mk.term_id, {}).get("target") or "").strip()
            if gt:
                glossary_nums.update(_nums(gt))
    missing_nums = list((src_nums - tgt_nums).elements())
    extra_nums = list((tgt_nums - src_nums - id_nums - word_nums - glossary_nums).elements())
    if missing_nums:
        issues.append({"type": "numbers_missing", "severity": "fail", "values": missing_nums[:10]})
    if extra_nums:
        issues.append({"type": "numbers_added", "severity": "warn", "values": extra_nums[:10]})
    # 3 units
    duplicate_units = Counter(_REPEATED_UNIT.findall(clean_target)) - Counter(_REPEATED_UNIT.findall(src))
    if duplicate_units:
        issues.append({"type": "quantity_unit_duplicated", "severity": "fail",
                       "values": [m[0] for m in _REPEATED_UNIT.finditer(clean_target)][:10]})
    su, tu = Counter(UNIT_AFTER_NUM.findall(normalize_quantities(src))), Counter(UNIT_AFTER_NUM.findall(normalize_quantities(clean_target)))
    miss_u = list((su - tu).elements())
    if miss_u:
        issues.append({"type": "units_missing", "severity": "warn", "values": miss_u[:10]})
    time_pattern = r"(\d+(?:\.\d+)?)\s*(天|周|小时|分钟|年)(?!月)"
    source_times = Counter(re.findall(time_pattern, normalize_quantities(src)))
    target_times = Counter(re.findall(time_pattern, normalize_quantities(clean_target)))
    if source_times - target_times:
        issues.append({"type": "quantity_unit_mismatch", "severity": "fail",
                       "values": list((source_times - target_times).elements())})
    # 4 cross-refs & citations (bilingual canonical cross-reference verification)
    xref_src = re.sub(r"^(?:Appendix\s+[A-Z]|Section\s+\d+(?:\.\d+)*)\b\s*", "", src, flags=re.I) if role in ("title", "heading") else src
    xref_tgt = re.sub(r"^(?:附录\s*[A-Z]|第\s*\d+(?:\.\d+)*\s*[节章])\s*", "", clean_target) if role in ("title", "heading") else clean_target
    sx, tx = extract_canonical_xrefs(xref_src), extract_canonical_xrefs(xref_tgt)
    if sx != tx:
        issues.append({"type": "xref_mismatch", "severity": "fail",
                       "src": [f"{k}:{v}" for k, v in sorted(sx.elements())][:10],
                       "tgt": [f"{k}:{v}" for k, v in sorted(tx.elements())][:10]})
    sc, tc = Counter(extract_citations(src)), Counter(extract_citations(clean_target))
    if sc != tc:
        issues.append({"type": "citation_mismatch", "severity": "fail", "src": sorted(sc.elements())[:10], "tgt": sorted(tc.elements())[:10]})
    # 5 glossary enforcement: check no raw source leaked outside TERM placeholders
    stripped_raw = clean_raw
    for mk in marks:
        if mk.kind == "TERM":
            stripped_raw = stripped_raw.replace(mk.surface, "")
    seen_leak_tids: set[str] = set()
    for mk in marks:
        if mk.kind == "TERM" and mk.term_id not in seen_leak_tids:
            seen_leak_tids.add(mk.term_id)
            t = glossary.get(mk.term_id, {})
            tgt_str = t.get("target") or ""
            if t.get("status") == "keep" or not tgt_str:
                continue
            src_pat = re.compile(r"(?<![A-Za-z])(?:" + term_pattern(t.get("source") or mk.original) + r")(?![A-Za-z])", re.I)
            if src_pat.search(stripped_raw):
                issues.append({"type": "term_source_leaked", "severity": "warn", "term": mk.original, "term_id": mk.term_id})
    # 6 negation / hedging (checked on backfilled target; filter lexicalized Chinese non-negations)
    neg_target_text = _ZH_LEXICAL_NON_NEG.sub("", clean_target) if lang == "zh" else clean_target
    ns, nt = len(NEG_SRC_RE.findall(src)), len(re.findall(NEG_TGT.get(lang, NEG_TGT["zh"]), neg_target_text))
    if ns > nt:
        issues.append({"type": "negation_possibly_dropped", "severity": "warn", "src_count": ns, "tgt_count": nt})
    hs, ht = len(HEDGE_SRC_RE.findall(_DATE_RE.sub("", src))), len(re.findall(HEDGE_TGT.get(lang, HEDGE_TGT["zh"]), clean_target))
    if hs >= 1 and ht == 0:
        issues.append({"type": "hedging_possibly_dropped", "severity": "warn", "src_count": hs, "tgt_count": ht})
    # 7 length ratio (checked on backfilled target)
    lo, hi = LENGTH_BAND.get(lang, (0.3, 2.0))
    if role in ("body", "abstract") and len(src) >= 40:
        ratio = len(clean_target) / len(src)
        if ratio < lo:
            issues.append({"type": "too_short_possible_omission", "severity": "warn", "ratio": round(ratio, 2)})
        elif ratio > hi:
            issues.append({"type": "too_long_possible_padding", "severity": "warn", "ratio": round(ratio, 2)})
    # 8 unsure markers
    for u in unsure:
        issues.append({"type": "translator_unsure", "severity": "info", "marker": u})
    sev = {"fail": 0, "warn": 0, "info": 0}
    for i in issues:
        sev[i["severity"]] += 1
    verdict = "fail" if sev["fail"] else ("warn" if sev["warn"] else "pass")
    return {"id": sid, "verdict": verdict, "issues": issues, "placeholders": {"expected": rep["expected"], "found": rep["found"]},
            "restored": restored, "target": target, "n_unsure": len(unsure)}



def _table_rows(text):
    rows = []
    for line in text.splitlines():
        if "\t" in line:
            rows.append([cell.strip() for cell in line.split("\t")])
        elif line.lstrip().startswith("|") and not re.fullmatch(r"[| :\-]+", line.strip()):
            inner = line.strip()[1:]
            if inner.endswith("|") and not inner.endswith(r"\|"):
                inner = inner[:-1]
            rows.append([cell.strip() for cell in re.split(r"(?<!\\)\|", inner)])
    return rows


def verify(segments: list[dict], translations: dict[str, str], marks: dict[str, list], glossary: dict[str, Any],
           lang: str = "zh", reviews: dict | None = None) -> dict[str, Any]:
    seg_ids = [s["id"] for s in segments]
    src_by_id = {s["id"]: s["text"] for s in segments}
    missing = []
    extra = [i for i in translations if i not in src_by_id]
    results = []
    queue = []
    review_states = {}
    review_warnings = []
    for s in segments:
        sid, source = s["id"], s["text"]
        flags = s.get("flags", {})
        raw = translations.get(sid, "")
        marks_for_segment = marks.get(sid, [])
        table_checks = []
        if flags.get("verbatim"):
            data = {"id": sid, "issues": [], "placeholders": {"expected": 0, "found": 0}, "restored": source, "target": source, "n_unsure": 0}
            if isinstance(raw, str) and raw.strip() and raw.strip() != source.strip():
                data["issues"].append({"type": "verbatim_modified", "severity": "fail"})
            target = source
        elif not isinstance(raw, str) or not raw.strip():
            missing.append(sid)
            data = {"id": sid, "issues": [{"type": "missing_translation", "severity": "fail"}],
                    "placeholders": {"expected": len(marks_for_segment), "found": 0}, "restored": "", "target": "", "n_unsure": 0}
            target = ""
        else:
            data = check_segment(sid, source, raw, marks_for_segment, glossary, lang, s.get("role", "body"))
            target = data["target"]
            target_lines = {"".join(line.split()) for line in target.splitlines()}
            for line in source.splitlines():
                if NUMBERED_EQUATION.fullmatch(line) and "".join(line.split()) not in target_lines:
                    data["issues"].append({"type": "numbered_equation_modified", "severity": "fail",
                                           "source_sentence": line,
                                           "suggestion": "此公式与正文同段。公式及式号须原样保留。"})
            if s.get("role") == "table":
                source_rows = _table_rows(source)
                target_rows = _table_rows(target)
                if [len(row) for row in source_rows] != [len(row) for row in target_rows]:
                    data["issues"].append({"type": "table_structure_mismatch", "severity": "fail",
                                           "detail": "译文的表格行列与原文不同。",
                                           "suggestion": "保留每一行和每一列，包括空的表头单元格。"})
                elif any(bool(a) != bool(b) or _nums(a) != _nums(b)
                         for source_row, target_row in zip(source_rows, target_rows)
                         for a, b in zip(source_row, target_row)):
                    data["issues"].append({"type": "table_cell_mismatch", "severity": "fail",
                                           "detail": "表格的对应单元格数值或空白位置发生变化。"})
                else:
                    table_checks, issues = review.check_table_windows(source_rows, target_rows, lang)
                    data["issues"].extend(issues)
            data["issues"].extend(review.swapped_pairs(source, target))
            data["issues"].extend(review.significance_percentages(source, target, lang))
            candidate = review.candidates(s, raw, target, table_checks)
            if candidate:
                resp = (reviews or {}).get(sid, {})
                state, issue = review.evaluate(candidate, resp)
                diag = review.diagnose(candidate, resp)
                if diag:
                    review_warnings.append({"id": sid, "reason": diag})
                review_states[sid] = state
                if state == "ok":
                    # A revision-bound review can clear a word-order advisory
                    # when its checklist actually covers both reordered items.
                    sentences = [item["source_sentence"] for item in candidate["sentences"]]
                    for advisory in data["issues"]:
                        if advisory["type"] != "placeholder_order_changed":
                            continue
                        pairs = advisory["pairs"]
                        if advisory["n_inversions"] == len(pairs) and all(
                            any(pair["a"] in sentence and pair["b"] in sentence for sentence in sentences)
                            for pair in pairs
                        ):
                            advisory["severity"] = "info"
                if state == "pending":
                    queue.append(candidate)
                if issue:
                    data["issues"].append(issue)
        fragment = flags.get("source_formula_incomplete")
        if fragment:
            data["issues"].append({"type": "source_formula_incomplete", "severity": "fail", "source_sentence": fragment})
        elif flags.get("source_review_required"):
            data["issues"].append({"type": "source_formula_unreviewed", "severity": "warn"})
        data.update(source=source, target=target, page=s.get("page"), pages=s.get("pages"), locators=s.get("locators", []))
        results.append(data)
    # duplicates: same translation used for two different segments (copy-paste failure)
    by_text: dict[str, list[str]] = {}
    for r in results:
        if r["target"] and len(r["target"]) > 30:
            by_text.setdefault(r["target"], []).append(r["id"])
    dup_groups = [v for v in by_text.values() if len({src_by_id[i] for i in v}) > 1]
    ids_in_duplicates = {sid for group in dup_groups for sid in group}
    for row in results:
        if row["id"] in ids_in_duplicates:
            row["issues"].append({"type": "duplicate_translation", "severity": "fail"})
        severity = {issue["severity"] for issue in row["issues"]}
        row["verdict"] = "fail" if "fail" in severity else ("warn" if "warn" in severity else "pass")
        if review_states.get(row["id"]) == "pending" and row["verdict"] == "pass":
            row["verdict"] = "warn"
    queue.sort(key=lambda item: (not any("pairing" in s["checks"] for s in item["sentences"]), item["page"], item["id"]))
    summary = {
        "n_segments": len(seg_ids),
        "n_translated": len(seg_ids) - len(missing),
        "missing": missing, "extra": extra,
        "verdicts": {"pass": sum(r["verdict"] == "pass" for r in results), "warn": sum(r["verdict"] == "warn" for r in results),
                     "fail": sum(r["verdict"] == "fail" for r in results)},
        "placeholder_integrity": _integrity(results),
        "duplicate_groups": dup_groups,
        "unsure_markers": sum(r["n_unsure"] for r in results),
        "semantic_review": dict(Counter(review_states.values())),
        "issue_counts": dict(Counter(i["type"] for r in results for i in r["issues"])),
    }
    return {"summary": summary, "segments": results, "review_queue": queue, "review_states": review_states,
            "review_warnings": review_warnings}


def _integrity(results):
    e = sum(r["placeholders"]["expected"] for r in results)
    f = sum(r["placeholders"]["found"] for r in results)
    return {"expected": e, "found": f, "ratio": round(f / e, 4) if e else 1.0}


def main(argv: list[str] | None = None) -> int:
    import argparse

    ap = argparse.ArgumentParser(prog="papertrans.verify")
    ap.add_argument("segments_json")
    ap.add_argument("translations_json")
    ap.add_argument("--marks", required=True)
    ap.add_argument("--glossary", required=True)
    ap.add_argument("--lang", default="zh")
    ap.add_argument("--out", required=True)
    a = ap.parse_args(argv)
    seg = json.loads(Path(a.segments_json).read_text(encoding="utf-8"))
    tr = json.loads(Path(a.translations_json).read_text(encoding="utf-8"))
    if isinstance(tr, dict) and "translations" in tr and isinstance(tr["translations"], dict):
        tr = tr["translations"]
    marks = json.loads(Path(a.marks).read_text(encoding="utf-8"))
    gl = json.loads(Path(a.glossary).read_text(encoding="utf-8"))
    res = verify(seg["segments"], tr, marks, gl, a.lang)
    Path(a.out).parent.mkdir(parents=True, exist_ok=True)
    Path(a.out).write_text(json.dumps(res, ensure_ascii=False, indent=1), encoding="utf-8")
    s = res["summary"]
    print(f"[verify] segments={s['n_segments']} translated={s['n_translated']} verdicts={s['verdicts']} "
          f"placeholders={s['placeholder_integrity']['found']}/{s['placeholder_integrity']['expected']} "
          f"unsure={s['unsure_markers']} issues={s['issue_counts']}")
    return 0 if s["verdicts"]["fail"] == 0 else 2


if __name__ == "__main__":
    raise SystemExit(main())
