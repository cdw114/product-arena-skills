#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
engines.py — deterministic engines for the reference-management skill.

    dedupe(library)          → merge groups + explainable merge basis  (收得净)
    renumber(manuscript, lib)→ body/list/figure/appendix synced        (编得顺)
    convert(library, style)  → GB/T 7714-2015 | APA 7 | BibTeX | RIS    (格式转换)
    verify(...)              → field/DOI/claim-citation consistency     (对得上)

All engines are pure functions over refmgr objects; no model calls, no network.
"""
from __future__ import annotations

import datetime as _dt
import re
import unicodedata
from decimal import Decimal
from collections import Counter, OrderedDict
from difflib import SequenceMatcher
from typing import Dict, List, Optional, Tuple

from refmgr import (
    Citation, Entry, Library, Manuscript, author_keys, authors_equivalent,
    base_arxiv_id, base_preprint_doi, detect_language, entry_author_surnames,
    format_numeric_marker, has_cjk, is_preprint_doi, normalise_arxiv_id,
    normalise_doi, normalise_title, parse_manuscript, preprint_doi_version,
    split_authors, surname_equiv, MARKERS, TYPE_MAP, _REF_HEADINGS, _SURNAME_CJK_TO_PINYIN,
)

# ============================================================================
# 1. DEDUPE — explainable merge criteria
# ============================================================================
SIGNAL_WEIGHTS = {
    "doi_exact": 5.0,          # same DOI (normalised) — decisive unless title conflicts
    "arxiv_exact": 4.5,        # same base arXiv id
    "title_exact": 3.0,        # normalised title identical
    "title_similar": 1.5,      # title similarity >= 0.9 (typo / minor subtitle diff)
    "title_translated": 2.0,   # one title is a translation of the other (LLM-confirmed or dictionary)
    "authors_overlap": 1.0,    # >=1 shared family-name key
    "authors_same_first": 1.0, # first author same
    "year_same": 0.5,
    "year_close": 0.3,         # |Δ| <= 1 (preprint->published)
    "venue_same": 0.5,
    "volume_pages_same": 1.0,
}
MERGE_THRESHOLD = 5.0        # >= -> merge
REVIEW_THRESHOLD = 3.0       # [review, merge) -> needs human confirmation


def _sim(a: str, b: str) -> float:
    if not a or not b:
        return 0.0
    return SequenceMatcher(None, a, b).ratio()


def pair_signals(a: Entry, b: Entry, title_translation_pairs: Optional[List[Tuple[str, str]]] = None) -> Dict[str, float]:
    s: Dict[str, float] = {}
    da, db = normalise_doi(a.doi).lower(), normalise_doi(b.doi).lower()
    if da and db and da == db:
        s["doi_exact"] = 1
    elif da and db and a.type == "preprint" and b.type == "preprint":
        bda, bdb = base_preprint_doi(da), base_preprint_doi(db)
        if bda and bda == bdb and (is_preprint_doi(da) or is_preprint_doi(db) or da != bda or db != bdb):
            s["doi_exact"] = 1
    aa, ab = base_arxiv_id(a.arxiv_id), base_arxiv_id(b.arxiv_id)
    if aa and ab and aa == ab:
        s["arxiv_exact"] = 1
    ta, tb = normalise_title(a.title), normalise_title(b.title)
    if ta and tb:
        if ta == tb:
            s["title_exact"] = 1
        else:
            r = _sim(ta, tb)
            if r >= 0.9:
                s["title_similar"] = r
            if (has_cjk(a.title) != has_cjk(b.title)) and title_translation_pairs:
                for x, y in title_translation_pairs:
                    nx, ny = normalise_title(x), normalise_title(y)
                    if {nx, ny} == {ta, tb} or (nx == ta and ny == tb) or (ny == ta and nx == tb):
                        s["title_translated"] = 1
                        break
    ka, kb = author_keys(a.authors), author_keys(b.authors)
    if ka and kb:
        if set(ka) & set(kb):
            s["authors_overlap"] = len(set(ka) & set(kb)) / max(1, min(len(set(ka)), len(set(kb))))
        elif authors_equivalent(ka, kb):
            s["authors_overlap"] = 0.5
        fka = author_keys(a.authors[:1])
        fkb = author_keys(b.authors[:1])
        if fka and fkb and ((set(fka) & set(fkb)) or authors_equivalent(fka, fkb)):
            s["authors_same_first"] = 1
    ya, yb = a.year or "", b.year or ""
    if ya and yb:
        if ya == yb:
            s["year_same"] = 1
        elif ya.isdigit() and yb.isdigit() and abs(int(ya) - int(yb)) <= 1:
            s["year_close"] = 1
    if a.journal and b.journal and normalise_title(a.journal) == normalise_title(b.journal):
        s["venue_same"] = 1
    if a.volume and a.volume == b.volume and (not a.pages or not b.pages or a.pages.split("-")[0] == b.pages.split("-")[0]):
        s["volume_pages_same"] = 1
    return s


def decide_pair(a: Entry, b: Entry, title_translation_pairs=None) -> dict:
    sig = pair_signals(a, b, title_translation_pairs)
    score = sum(SIGNAL_WEIGHTS.get(k, 0) * v for k, v in sig.items())
    blockers: List[str] = []
    da, db = normalise_doi(a.doi).lower(), normalise_doi(b.doi).lower()
    same_preprint_doi = (
        bool(da and db and a.type == "preprint" and b.type == "preprint")
        and base_preprint_doi(da) == base_preprint_doi(db)
        and (is_preprint_doi(da) or is_preprint_doi(db) or da != base_preprint_doi(da) or db != base_preprint_doi(db))
    )
    if da and db and da != db and not same_preprint_doi:
        blockers.append("different_doi")
    aa, ab = base_arxiv_id(a.arxiv_id), base_arxiv_id(b.arxiv_id)
    if aa and ab and aa != ab:
        blockers.append("different_arxiv_id")
    preprint, published = (a, b) if a.type == "preprint" else (b, a)
    version_link = None
    if preprint.type == "preprint" and published.type in ("journal-article", "conference-paper", "book-chapter"):
        blockers.append("different_publication_versions")
        if (
            "arxiv_exact" in sig
            or ("title_exact" in sig and "authors_same_first" in sig)
            or (
                ("title_similar" in sig or "title_translated" in sig)
                and "authors_same_first" in sig
                and ("year_same" in sig or "year_close" in sig or sig.get("authors_overlap", 0) >= 0.5)
            )
        ):
            version_link = {"preprint_ref_id": preprint.ref_id, "published_ref_id": published.ref_id,
                            "signals": sig, "score": round(score, 2)}
    ta, tb = normalise_title(a.title), normalise_title(b.title)
    doi_title_review = False
    if ta and tb and "title_exact" not in sig and "title_similar" not in sig and "title_translated" not in sig:
        if not (has_cjk(a.title) != has_cjk(b.title)):
            sim_r = _sim(ta, tb)
            if "doi_exact" in sig and sim_r >= 0.75 and ("authors_overlap" in sig or "authors_same_first" in sig or "year_same" in sig):
                if not ("authors_same_first" in sig and "year_same" in sig):
                    doi_title_review = True
            else:
                blockers.append("title_differs")
    if "authors_same_first" in sig and "year_same" in sig and "title_differs" in blockers:
        blockers.append("same_author_same_year_different_title")
    if blockers:
        decision = "keep_separate"
    elif doi_title_review:
        decision = "review"
    elif "title_translated" in sig and any(k in sig for k in ("authors_overlap", "authors_same_first", "year_same", "year_close", "venue_same", "volume_pages_same")):
        decision = "merge"
    elif "title_translated" in sig:
        decision = "review"
    elif score >= MERGE_THRESHOLD or "arxiv_exact" in sig:
        decision = "merge"
    elif score >= REVIEW_THRESHOLD:
        decision = "review"
    else:
        decision = "keep_separate"

    def quality(e: Entry) -> Tuple[int, int]:
        rank = 0 if e.type == "preprint" else 1
        return (rank, -len(e.is_incomplete()))

    preferred = a.ref_id if quality(a) >= quality(b) else b.ref_id
    return {"a": a.ref_id, "b": b.ref_id, "signals": sig, "score": round(score, 2),
            "decision": decision, "blockers": blockers, "preferred": preferred, "version_link": version_link}


def _arxiv_version_num(aid: str) -> int:
    m = re.search(r"v(\d+)$", (aid or "").strip(), re.I)
    return int(m.group(1)) if m else 0


def dedupe(lib: Library, title_translation_pairs=None) -> dict:
    """Union-find over merge decisions. Returns groups + full pair ledger + new Library."""
    ents = lib.entries
    parent = {e.ref_id: e.ref_id for e in ents}

    def find(x):
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    ledger = []
    for i in range(len(ents)):
        for j in range(i + 1, len(ents)):
            d = decide_pair(ents[i], ents[j], title_translation_pairs)
            ledger.append(d)
    mergeable = {frozenset((d["a"], d["b"])) for d in ledger if d["decision"] == "merge"}
    members_by_root = {e.ref_id: [e.ref_id] for e in ents}
    for d in sorted(ledger, key=lambda d: -d["score"]):
        if d["decision"] != "merge":
            continue
        ra, rb = find(d["a"]), find(d["b"])
        if ra == rb:
            continue
        if all(frozenset((a, b)) in mergeable for a in members_by_root[ra] for b in members_by_root[rb]):
            parent[rb] = ra
            members_by_root[ra].extend(members_by_root.pop(rb))
        else:
            d["decision"] = "review"
            d["blockers"].append("incompatible_merge_group")
    groups: "OrderedDict[str, List[str]]" = OrderedDict()
    for e in ents:
        groups.setdefault(find(e.ref_id), []).append(e.ref_id)
    out = Library()
    merge_log = []
    for root, members in groups.items():
        base = next(e for e in ents if e.ref_id == root)
        if len(members) == 1:
            out.entries.append(base)
            continue
        cands = [next(e for e in ents if e.ref_id == m) for m in members]
        def _canon_rank(e: Entry) -> tuple:
            return (
                0 if e.type == "preprint" else 1,
                -len(e.is_incomplete()),
                preprint_doi_version(e.doi) if e.type == "preprint" else 0,
                _arxiv_version_num(e.arxiv_id) if e.type == "preprint" else 0,
                int(str(e.year)[:4]) if (e.type == "preprint" and e.year and str(e.year)[:4].isdigit()) else 0,
                1 if normalise_doi(e.doi) else 0,
                1 if (e.abstract or "").strip() else 0,
                len(e.authors),
                sum(1 for f in (e.journal, e.volume, e.issue, e.pages, e.publisher, e.issn, e.isbn, e.url, e.note) if f),
                1 if e.language == "zh" else 0,
            )

        best = max(cands, key=_canon_rank)
        canon = Entry(**best.to_dict())
        canon.ref_id = min(members)
        merged_ids = [m for m in members if m != canon.ref_id]
        canon.merged_from = list(dict.fromkeys(merged_ids + [m for e in cands for m in e.merged_from]))
        basis = []
        for m in merged_ids:
            other = next(e for e in ents if e.ref_id == m)
            d = next(x for x in ledger if {x["a"], x["b"]} == {canon.ref_id, m})
            basis.append({"merged": m, "signals": d["signals"], "score": d["score"],
                          "title": other.title, "year": other.year, "doi": other.doi,
                          "type": other.type, "source_key": other.source_key, "source_file": other.source_file})
        canon.merge_basis = [b for e in cands for b in e.merge_basis] + basis
        # fill missing fields from the merged siblings (never overwrite non-empty)
        best_surnames, best_has_others = entry_author_surnames(canon.authors)
        for other in cands:
            if other is best:
                continue
            other_surnames, other_has_others = entry_author_surnames(other.authors)
            if (best_has_others and not other_has_others and len(other_surnames) >= len(best_surnames)) or (
                    len(other_surnames) > len(best_surnames)):
                canon.authors = list(other.authors)
                best_surnames, best_has_others = other_surnames, other_has_others
            for f in ("doi", "volume", "issue", "pages", "journal", "publisher", "address", "url", "isbn", "issn", "abstract", "note"):
                if not getattr(canon, f) and getattr(other, f):
                    setattr(canon, f, getattr(other, f))
            if other.arxiv_id and (not canon.arxiv_id or _arxiv_version_num(other.arxiv_id) > _arxiv_version_num(canon.arxiv_id)):
                canon.arxiv_id = other.arxiv_id
            if not canon.year and other.year:
                canon.year = other.year
            for k in other.keywords:
                if k not in canon.keywords:
                    canon.keywords.append(k)
            canon.extra.update({k: v for k, v in other.extra.items() if k not in canon.extra})
        out.entries.append(canon)
        merge_log.append({"canonical": canon.ref_id, "merged": merged_ids, "basis": basis})
    order = {e.ref_id: i for i, e in enumerate(ents)}
    out.entries.sort(key=lambda e: order[e.ref_id])
    canonical = {rid: e.ref_id for e in out.entries for rid in [e.ref_id] + e.merged_from}
    links = {}
    for d in ledger:
        if d["version_link"]:
            link = d["version_link"]
            key = (canonical[link["preprint_ref_id"]], canonical[link["published_ref_id"]])
            links.setdefault(key, dict(link, preprint_ref_id=key[0], published_ref_id=key[1]))
    return {"library": out, "groups": groups, "ledger": ledger, "merge_log": merge_log,
            "version_links": list(links.values()),
            "reviews": [d for d in ledger if d["decision"] == "review"],
            "stats": {"input": len(ents), "output": len(out.entries), "merged": len(ents) - len(out.entries)}}


# ============================================================================
# 2. RENUMBER & APA DISAMBIGUATION — body/list/figure/appendix sync
# ============================================================================
CROSSREF_PATTERNS = [
    r"(?:see|cf\.|from|in|data from|参见|见|据|数据来源)\s*\[(\d{1,3}(?:\s*[,，\-–]\s*\d{1,3})*)\]",
    r"\[(\d{1,3}(?:\s*[,，\-–]\s*\d{1,3})*)\]\s*(?:;|；)",
]


def _ay_author_part(e: Optional[Entry]) -> str:
    if not e:
        return "UNKNOWN"
    surnames, has_others = entry_author_surnames(e.authors)
    if not surnames:
        return "Anon."
    is_zh = e.language == "zh" or any(has_cjk(s) for s in surnames)
    if len(surnames) >= 3 or has_others:
        return f"{surnames[0]}等" if is_zh else f"{surnames[0]} et al."
    if len(surnames) == 2:
        return f"{surnames[0]} & {surnames[1]}"
    return surnames[0]


def _ay_label(e: Optional[Entry], year_override: Optional[str] = None) -> str:
    if not e:
        return "UNKNOWN"
    yr = year_override if year_override is not None else (e.year or "n.d.")
    return f"{_ay_author_part(e)}, {yr}"


def apa_sort_and_disambiguate(entries: List[Entry]) -> Tuple[List[Entry], Dict[str, str]]:
    """Sort entries alphabetically for APA 7 (CJK surnames by pinyin table) and assign 2020a/2020b suffixes."""
    def _surname_sort_token(s: str) -> str:
        if has_cjk(s):
            pins = _SURNAME_CJK_TO_PINYIN.get(s[0])
            if pins:
                return pins[0] + "_" + normalise_title(s)
        folded = "".join(ch for ch in unicodedata.normalize("NFKD", s) if not unicodedata.combining(ch))
        return normalise_title(folded)

    def sort_key(e: Entry) -> Tuple[int, str, Tuple[str, ...], str, str, str]:
        surnames, _ = entry_author_surnames(e.authors)
        first_is_cjk = 1 if (surnames and has_cjk(surnames[0])) else 0
        norm_surnames = tuple(_surname_sort_token(s) for s in surnames) or ("zzzz",)
        yr = str(e.year or "9999")[:4]
        return (first_is_cjk, norm_surnames[0], norm_surnames, yr, e.sort_title, e.ref_id)

    ordered = sorted(entries, key=sort_key)
    groups: Dict[Tuple[str, str], List[Entry]] = {}
    for e in ordered:
        yr = str(e.year or "")[:4]
        if not yr:
            continue
        key = (_ay_author_part(e).lower(), yr)
        groups.setdefault(key, []).append(e)
    year_map: Dict[str, str] = {}
    for (auth_k, yr), grp in groups.items():
        if len(grp) > 1:
            for idx, e in enumerate(grp):
                year_map[e.ref_id] = f"{yr}{chr(ord('a') + idx)}"
        else:
            year_map[grp[0].ref_id] = yr
    return ordered, year_map


def citation_order(ms: Manuscript, lib: Library, *, cited_only: bool = False) -> dict:
    cited = dict.fromkeys(rid for c in sorted(ms.citations, key=lambda c: c.start) for rid in c.resolved)
    uncited = [e.ref_id for e in lib.entries if e.ref_id not in cited]
    order = list(cited) if cited_only else [*cited, *uncited]
    unresolved = [{"cid": c.cid, "keys": c.unresolved, "raw": c.raw} for c in ms.citations if c.unresolved]
    return {"numbering": {rid: i for i, rid in enumerate(order, 1)}, "order": order,
            "uncited": uncited, "unresolved": unresolved}


def _group_adjacent_numeric(citations: List[Citation], text: str) -> List[List[Citation]]:
    """Group adjacent numeric citations of compatible marker families separated by at most one space."""
    numeric_fams = {"numeric-bracket", "superscript", "numeric-cjk", "latex-cite"}

    def _compat(a: str, b: str) -> bool:
        return a == b or {a, b} <= {"numeric-bracket", "latex-cite"}

    ordered = sorted(citations, key=lambda c: c.start)
    groups: List[List[Citation]] = []
    for c in ordered:
        if (groups and c.style in numeric_fams and _compat(groups[-1][-1].style, c.style)
                and not c.unresolved and not groups[-1][-1].unresolved
                and not c.pre and not c.post and not groups[-1][-1].pre and not groups[-1][-1].post
                and text[groups[-1][-1].end:c.start] in ("", " ")):
            groups[-1].append(c)
        else:
            groups.append([c])
    return groups


def _render_latex_bib(bibliography: dict, width_arg: str = "99") -> str:
    lines = [f"\\begin{{thebibliography}}{{{width_arg or '99'}}}"]
    for it in bibliography["items"]:
        entry = it["entry"]
        key = entry.get("source_key") or it["ref_id"]
        body = re.sub(r"^\[\d+\]\s*", "", it["text"] or "")
        lines.append(f"\\bibitem{{{key}}} {body}")
    lines.append("\\end{thebibliography}")
    return "\n".join(lines)


def _extract_latex_bib_width(ms: Manuscript) -> str:
    rs, re_ = ms.ref_section_range
    if re_ > rs:
        m = re.search(r"\\begin\{thebibliography\}\s*\{([^}]*)\}", ms.text[rs:re_])
        if m and m.group(1).strip():
            return m.group(1).strip()
    return "99"


def renumber(
    ms: Manuscript,
    lib: Library,
    style: str = "numeric",
    label_fmt: str = "bracket",
    preserve_format: bool = False,
    *,
    cited_only: bool = False,
) -> dict:
    """Render the bibliography once for both the manuscript and standalone export."""
    result = citation_order(ms, lib, cited_only=cited_only)
    num = result["numbering"]
    bibliography_library = lib
    if cited_only or (style == "author-year" and not preserve_format):
        uncited = set(result["uncited"])
        bibliography_library = Library([entry for entry in lib.entries if entry.ref_id not in uncited])
    bibliography = convert(
        bibliography_library,
        "apa7" if style == "author-year" else "gbt7714",
        numbering=num,
        preserve_raw=preserve_format,
    )
    rs, re_ = ms.ref_section_range
    is_latex_bib = ms.format == "tex" and (
        (re_ > rs and "\\begin{thebibliography}" in ms.text[rs:re_])
        or (re_ == 0 and "\\end{document}" in ms.text)
    )
    # When pure renumber (no format conversion) runs on a LaTeX manuscript with existing \bibitem entries,
    # preserve each \bibitem body verbatim in the new citation order.
    if preserve_format and is_latex_bib and ms.ref_list_items:
        orig_by_key = {it.get("latex_key"): it["text"] for it in ms.ref_list_items if it.get("latex_key")}
        orig_by_n = {str(it["n"]): it["text"] for it in ms.ref_list_items}
        preserved_items = []
        for it in bibliography["items"]:
            entry = it["entry"]
            key = entry.get("source_key") or ""
            rn_key = (entry.get("extra") or {}).get("reflist_n", "")
            orig = orig_by_key.get(key) or orig_by_n.get(rn_key)
            if orig:
                preserved_items.append({**it, "text": f"[{it['n']}] {orig}"})
            else:
                preserved_items.append(it)
        bibliography = {
            **bibliography,
            "items": preserved_items,
            "full_text": "\n".join(it["text"] for it in preserved_items),
        }
    ref_text = bibliography["full_text"]
    entry_separator = "\n\n" if ms.format == "md" and style == "author-year" else "\n"
    inline_ref_text = entry_separator.join(it["text"] for it in bibliography["items"])
    bib_width = _extract_latex_bib_width(ms) if is_latex_bib else "99"
    heading = "## References" if ms.format == "md" else "References"
    replacements = []
    if re_ and cited_only and not bibliography["items"]:
        replacements.extend((start, end, "") for start, end in ms.ref_ranges)
    elif re_ and is_latex_bib:
        after_starts_nl = re_ < len(ms.text) and ms.text[re_:].startswith("\n")
        tex_trailing = "" if after_starts_nl or re_ >= len(ms.text) else "\n"
        replacements.append((rs, re_, _render_latex_bib(bibliography, bib_width) + tex_trailing))
    elif re_:
        # Keep the original locations of separated reference blocks, but number the
        # references once across the full paper for both the revised manuscript and export.
        ranges = ms.ref_ranges
        remaining = bibliography["items"]
        for idx, (start, end) in enumerate(ranges):
            count = len(remaining)
            if idx + 1 < len(ranges):
                count = sum(start <= item["start"] < end for item in ms.ref_list_items)
            entries, remaining = remaining[:count], remaining[count:]
            original_heading = ms.text[start:end].split("\n", 1)[0]
            block_heading = heading + (" (continued)" if idx else "")
            if _REF_HEADINGS.match(original_heading):
                block_heading = original_heading
            trailing = "\n\n" if end < len(ms.text) else "\n"
            lines = entry_separator.join(item["text"] for item in entries)
            replacement = block_heading + "\n\n" + lines + trailing if entries or not idx else ""
            replacements.append((start, end, replacement))

    year_map: Dict[str, str] = {}
    if style == "author-year":
        _, year_map = apa_sort_and_disambiguate(bibliography_library.entries)

    edits = []
    if style == "numeric":
        groups = _group_adjacent_numeric(ms.citations, ms.text)
        fmt_kind = "gbt" if label_fmt == "gbt" else ("ieee" if label_fmt == "ieee" else "bracket")
        for grp in reversed(groups):
            if any(c.unresolved for c in grp):
                continue
            rids = list(dict.fromkeys(r for c in grp for r in c.resolved if r in num))
            nums = [num[r] for r in rids]
            if not nums:
                continue
            c0, c_last = grp[0], grp[-1]
            if len(grp) == 1 and c0.style == "author-year-narrative":
                prefix = re.split(r"[\(（]", c0.raw, maxsplit=1)[0].rstrip()
                new = prefix + format_numeric_marker(nums, fmt_kind)
            elif c0.style == "numeric-ref":
                original = MARKERS["numeric-ref"].fullmatch(c0.raw)
                if original is None or [f"n:{n}" for n in nums] == c0.keys:
                    new = c0.raw
                else:
                    start, end = original.span("body")
                    new = c0.raw[:start] + format_numeric_marker(nums, fmt_kind)[1:-1] + c0.raw[end:]
            else:
                marker = format_numeric_marker(nums, fmt_kind)
                if len(grp) == 1 and (c0.pre or c0.post):
                    pre_clean = re.sub(r"~", " ", c0.pre).strip()
                    post_clean = re.sub(r"~", " ", c0.post).strip().lstrip(",， ")
                    if post_clean and marker.endswith("]"):
                        marker = f"{marker[:-1]}, {post_clean}]"
                    if pre_clean:
                        marker = f"{pre_clean} {marker}"
                if c0.style == "superscript":
                    new = f"<sup>{marker}</sup>" if c0.raw.startswith("<sup>") else f"^{marker}"
                else:
                    new = marker
            old_raw = ms.text[c0.start:c_last.end]
            if new != old_raw:
                replacements.append((c0.start, c_last.end, new))
                edits.append({"cid": "+".join(c.cid for c in grp), "before": old_raw, "after": new,
                              "ref_ids": rids, "numbers": sorted(set(nums))})
    else:
        for c in sorted(ms.citations, key=lambda c: -c.start):
            nums = [num[r] for r in c.resolved if r in num]
            if not nums or c.unresolved:
                continue
            if style == "author-year":
                if c.style == "author-year-narrative" and len(c.resolved) == 1:
                    r0 = c.resolved[0]
                    e0 = lib.get(r0)
                    yr_str = year_map.get(r0, (e0.year if e0 and e0.year else "n.d."))
                    prefix = re.split(r"[\(（]", c.raw, maxsplit=1)[0].rstrip()
                    use_fw = "（" in c.raw and "）" in c.raw
                    new = f"{prefix}（{yr_str}）" if use_fw else f"{prefix} ({yr_str})"
                elif c.style == "numeric-ref" and not c.raw.startswith("(") and len(c.resolved) == 1:
                    rid = c.resolved[0]
                    entry = lib.get(rid)
                    new = f"{_ay_author_part(entry)} ({year_map.get(rid, entry.year or 'n.d.')})" if entry else c.raw
                else:
                    labels = sorted(_ay_label(lib.get(r), year_map.get(r)) for r in c.resolved)
                    pre_str = (c.pre or "").strip()
                    inner = (f"{pre_str} " if pre_str else "") + "; ".join(labels)
                    use_fw = c.raw.startswith("（") and c.raw.endswith("）")
                    new = f"（{inner}）" if use_fw else f"({inner})"
                    if not use_fw and c.start > 0 and ms.text[c.start - 1].isascii() and ms.text[c.start - 1].isalnum():
                        new = " " + new
            else:
                new = c.raw
            if new != c.raw:
                replacements.append((c.start, c.end, new))
                edits.append({"cid": c.cid, "before": c.raw, "after": new, "ref_ids": c.resolved, "numbers": nums})

    new_text = ms.text
    for start, end, value in sorted(replacements, reverse=True):
        new_text = new_text[:start] + value + new_text[end:]
    if not re_ and (not cited_only or bibliography["items"]):
        if is_latex_bib:
            end_doc = new_text.rfind("\\end{document}")
            bib_block = _render_latex_bib(bibliography, bib_width)
            if end_doc != -1:
                new_text = new_text[:end_doc].rstrip("\n") + "\n\n" + bib_block + "\n\n" + new_text[end_doc:]
            else:
                new_text = new_text.rstrip("\n") + "\n\n" + bib_block + "\n"
        else:
            new_text = new_text.rstrip("\n") + "\n\n" + heading + "\n\n" + inline_ref_text + "\n"
    return {**result, "edits": edits, "new_text": new_text, "ref_list": ref_text,
            "ref_entries": bibliography["items"], "bibliography": bibliography}


def fidelity_check(ms: Manuscript, revised_text: str) -> dict:
    revised = parse_manuscript(revised_text, ms.path)
    def content(doc):
        spans = doc.ref_ranges + [(c.start, c.end) for c in doc.citations]
        value = doc.text
        for a, b in sorted(spans, reverse=True):
            value = value[:a] + value[b:]
        return re.sub(r"\s+", "", value)
    protected = r"<!-- refmgr-protected -->.*?<!-- /refmgr-protected -->"
    protected_ok = re.findall(protected, ms.text, re.S) == re.findall(protected, revised_text, re.S)
    unchanged = content(ms) == content(revised)
    return {"passed": protected_ok and unchanged, "protected_regions_unchanged": protected_ok,
            "noncitation_text_unchanged": unchanged}


def check_numbered_output(ms: Manuscript, renum: dict) -> bool:
    """Read the rendered markers and bibliography back before publishing either."""
    revised = parse_manuscript(renum["new_text"], ms.path)
    expected = [f"[{item['n']}] {item['text']}" for item in revised.ref_list_items]
    if "\n".join(expected) != renum["bibliography"]["full_text"]:
        return False
    numbering = renum["numbering"]
    groups = _group_adjacent_numeric(ms.citations, ms.text)
    before = [
        {f"n:{numbering[rid]}" for c in grp for rid in c.resolved if rid in numbering}
        for grp in groups
    ]
    after = [set(c.keys) for c in revised.citations]
    return before == after


def consistency_check(
    ms: Manuscript,
    lib: Library,
    renum: dict,
    inserted_placeholders: Optional[set] = None,
) -> dict:
    """Body ↔ list consistency: continuity, orphans, duplicates, style uniformity, caption/appendix refs."""
    issues: List[dict] = []
    if "new_text" not in renum:
        numbering = [int(k[2:]) for c in ms.citations for k in c.keys if k.startswith("n:")]
        first_appearance = list(dict.fromkeys(numbering))
        if first_appearance != list(range(1, len(first_appearance) + 1)):
            issues.append({"kind": "numbering_not_first_appearance", "detail": first_appearance, "severity": "error"})
        duplicates = sorted(n for n, count in Counter(item["n"] for item in ms.ref_list_items).items() if count > 1)
        if duplicates:
            issues.append({"kind": "duplicate_reference_number", "detail": duplicates, "severity": "error"})
    nums_used = sorted({n for c in ms.citations for n in [renum["numbering"].get(r) for r in c.resolved if r in renum["numbering"]]})
    expected = list(range(1, len(renum["order"]) + 1))
    if nums_used and nums_used != expected[:len(nums_used)] and nums_used != list(range(1, max(nums_used) + 1)):
        missing = sorted(set(range(1, max(nums_used) + 1)) - set(nums_used))
        issues.append({"kind": "numbering_gap", "detail": f"numbers {missing} never cited in body", "severity": "warn"})
    if not ms.citations and lib.entries and (ms.ref_list_items or renum["order"]):
        issues.append({
            "kind": "no_citations_detected",
            "detail": f"0 in-text citations detected while reference list/library has {len(lib.entries)} entries",
            "severity": "error",
        })
    if renum["uncited"]:
        issues.append({"kind": "uncited_entries", "detail": renum["uncited"], "severity": "warn"})
    if renum["unresolved"]:
        issues.append({"kind": "unresolved_citations", "detail": renum["unresolved"], "severity": "error"})
    ins_ph = inserted_placeholders or set()
    styles = {
        ("author-year" if c.style == "author-year-narrative" else c.style)
        for c in ms.citations
        if not (c.style == "latex-cite" and c.raw in ins_ph)
    }
    if styles & {"numeric-bracket", "numeric-cjk", "superscript", "latex-cite"}:
        styles.discard("numeric-ref")
    if len(styles) > 1:
        issues.append({"kind": "mixed_marker_styles", "detail": sorted(styles), "severity": "warn"})

    # citation position heuristics (挂得对)
    pos = {"sentence-end": 0, "mid-sentence": 0, "paragraph-end": 0, "after-punctuation": 0, "caption": 0, "unknown": 0}
    para_cits: Dict[int, List[Citation]] = {}
    body_ref_ids = {rid for c in ms.citations if c.anchor_status != "caption" for rid in c.resolved}
    for c in ms.citations:
        st = c.anchor_status or "unknown"
        pos[st] = pos.get(st, 0) + 1
        para_cits.setdefault(c.paragraph, []).append(c)
        if st == "after-punctuation":
            issues.append({"kind": "citation_after_punctuation", "cid": c.cid, "detail": c.claim[-80:], "severity": "review"})
        if st == "caption" and (not c.resolved or any(rid not in body_ref_ids for rid in c.resolved)):
            issues.append({"kind": "citation_in_caption_only", "cid": c.cid, "detail": c.claim[-80:], "severity": "review"})

    # Multi-sentence paragraph with a single citation at the very end -> warn as paragraph-end hanging
    paragraphs = ms.text.split("\n\n")
    for p_idx, c_list in para_cits.items():
        if len(c_list) != 1:
            continue
        c = c_list[0]
        if c.anchor_status == "paragraph-end" and not re.search(r"[.。;；!！?？]\s*$", c.claim):
            issues.append({"kind": "citation_at_paragraph_end", "cid": c.cid, "detail": c.claim[-80:], "severity": "review"})
            continue
        if c.anchor_status in ("paragraph-end", "sentence-end", "after-punctuation") and 1 <= p_idx <= len(paragraphs):
            para = paragraphs[p_idx - 1]
            # count sentence endings outside common abbreviations
            cleaned = re.sub(r"\b(?:et\s+al|fig|figs|tab|eq|sec|refs?|no|vol|pp?|e\.g|i\.e|vs|cf)\.", "ABBR", para, flags=re.I)
            n_sents = len(re.findall(r"[.。!！?？](?=\s|$|\[|\^|\(|（)", cleaned))
            para_pos = ms.text.find(para)
            if para_pos != -1:
                para_end = para_pos + len(para)
                trailing = ms.text[c.end:para_end].strip()
                if n_sents >= 2 and trailing in ("", ".", "。", "!", "！", "?", "？"):
                    issues.append({"kind": "citation_at_paragraph_end", "cid": c.cid, "detail": c.claim[-80:], "severity": "review"})

    rendered = parse_manuscript(renum["new_text"], ms.path) if "new_text" in renum and not renum["unresolved"] else ms
    body = rendered.body_text
    cross = []
    for pat in CROSSREF_PATTERNS:
        for m in re.finditer(pat, body):
            cross.append({"text": m.group(0)[:80], "numbers": re.findall(r"\d+", m.group(1))})
    multi = [c.cid for c in ms.citations if len(c.resolved) > 1]
    return {"issues": issues, "anchor_positions": pos, "crossrefs_in_captions": cross,
            "multi_citation_count": len(multi), "n_citations": len(ms.citations)}


# ============================================================================
# 3. CONVERT — field mapping across BibTeX / RIS / GB/T 7714-2015 / APA 7 / CNKI
# ============================================================================
STYLES = ("gbt7714", "apa7", "bibtex", "ris", "json")


def convert(
    lib: Library,
    style: str,
    lang_order: str = "zh-first",
    numbering: Optional[Dict[str, int]] = None,
    preserve_raw: bool = False,
) -> dict:
    style = style.lower().replace("/", "").replace("-", "").replace(" ", "")
    if style in ("gbt", "gbt7714", "gbt77142015", "gb/t7714", "gbt7714-2015"):
        style = "gbt7714"
    if style in ("apa", "apa7", "apa7th"):
        style = "apa7"
    if style not in STYLES:
        raise ValueError(f"unsupported conversion format: {style}")
    items = []
    entries = list(lib.entries)
    year_map: Dict[str, str] = {}
    if style == "apa7":
        entries, year_map = apa_sort_and_disambiguate(entries)
    elif numbering is not None:
        entries.sort(key=lambda e: numbering[e.ref_id])
    elif lang_order == "zh-first" and style == "gbt7714":
        entries.sort(key=lambda e: 0 if e.language == "zh" else 1)
    for i, e in enumerate(entries, 1):
        if style == "gbt7714":
            txt = f"[{i}] {e.to_gbt7714(preserve_raw=preserve_raw)}"
        elif style == "apa7":
            txt = e.to_apa(year_override=year_map.get(e.ref_id), preserve_raw=preserve_raw)
        elif style == "bibtex":
            txt = e.to_bibtex().rstrip("\n")
        elif style == "ris":
            txt = e.to_ris().rstrip("\n")
        else:
            txt = None
        items.append({"n": i, "ref_id": e.ref_id, "text": txt, "entry": e.to_dict()})
    field_report = [{"ref_id": e.ref_id, "missing": e.is_incomplete(), "type": e.type,
                     "language": e.language} for e in entries]
    return {"style": style, "items": items, "field_report": field_report,
            "full_text": ("\n".join(it["text"] for it in items) if style != "json" else Library(entries).to_json()),
            "supported_styles": list(STYLES)}


# ============================================================================
# 4. VERIFY — metadata + DOI + claim↔citation consistency
# ============================================================================
DOI_RE = re.compile(r"^10\.\d{4,9}/\S+$")
_PLACEHOLDER_RE = re.compile(
    r"\b(?:unknown author|journal of nothing|nonexistent|placeholder|lorem ipsum|tbd|xxxx+|dummy)\b",
    re.I,
)


def _valid_isbn(isbn: str) -> bool:
    s = re.sub(r"[\s\-]", "", (isbn or "").strip()).upper()
    if len(s) == 10 and re.fullmatch(r"\d{9}[\dX]", s):
        total = sum((10 - i) * (10 if ch == "X" else int(ch)) for i, ch in enumerate(s))
        return total % 11 == 0
    if len(s) == 13 and re.fullmatch(r"(?:978|979)\d{10}", s):
        total = sum((1 if i % 2 == 0 else 3) * int(ch) for i, ch in enumerate(s))
        return total % 10 == 0
    return False


def _valid_issn(issn: str) -> bool:
    s = re.sub(r"[\s\-]", "", (issn or "").strip()).upper()
    if len(s) == 8 and re.fullmatch(r"\d{7}[\dX]", s):
        total = sum((8 - i) * (10 if ch == "X" else int(ch)) for i, ch in enumerate(s))
        return total % 11 == 0
    return False


def verify_entries(lib: Library, crossref: Optional[Dict[str, dict]] = None, offline: bool = True,
                   doi_only: bool = False) -> dict:
    """Structural checks always run offline; `crossref` (ref_id -> fetched metadata) enables online comparison."""
    report = []
    current_year = _dt.date.today().year
    doi_counts = Counter(normalise_doi(e.doi).lower() for e in lib.entries if normalise_doi(e.doi))

    for e in lib.entries:
        problems: List[dict] = []
        clean_doi = normalise_doi(e.doi)
        if e.doi and (not DOI_RE.fullmatch(clean_doi) or re.search(r"\s", e.doi.strip())):
            problems.append({"field": "doi", "issue": "malformed_doi", "value": e.doi, "severity": "error"})
        elif clean_doi and doi_counts.get(clean_doi.lower(), 0) > 1:
            problems.append({"field": "doi", "issue": "duplicate_doi", "value": clean_doi, "severity": "warn"})
        if e.isbn and not _valid_isbn(e.isbn):
            problems.append({"field": "isbn", "issue": "invalid_isbn", "value": e.isbn, "severity": "error"})
        if e.issn and not _valid_issn(e.issn):
            problems.append({"field": "issn", "issue": "invalid_issn", "value": e.issn, "severity": "error"})
        if doi_only and not clean_doi:
            problems.append({"field": "doi", "issue": "missing_field", "severity": "info"})
        for f in e.is_incomplete():
            problems.append({"field": f, "issue": "missing_field", "severity": "warn"})
        if e.type == "journal-article" and e.pages:
            if not re.search(r"\d", e.pages):
                problems.append({"field": "pages", "issue": "pages_without_number", "severity": "warn"})
            else:
                pm = re.fullmatch(r"(\d+)\s*-\s*(\d+)", e.pages.strip())
                if pm and int(pm.group(1)) > int(pm.group(2)):
                    problems.append({"field": "pages", "issue": "invalid_page_range", "value": e.pages, "severity": "warn"})
        if e.year:
            ys = str(e.year).strip()[:4]
            if not re.match(r"^\d{4}$", ys) or int(ys) < 1500:
                problems.append({"field": "year", "issue": "year_out_of_range", "value": e.year, "severity": "warn"})
            elif int(ys) > current_year + 2:
                problems.append({"field": "year", "issue": "future_year", "value": e.year, "severity": "warn"})
        if e.title and (len(e.title) < 3 if has_cjk(e.title) else len(e.title) < 6):
            problems.append({"field": "title", "issue": "title_too_short", "severity": "warn"})
        if e.url and not e.url.startswith(("http://", "https://")):
            problems.append({"field": "url", "issue": "url_without_scheme", "value": e.url, "severity": "warn"})
        if has_cjk(e.title) and e.language != "zh":
            problems.append({"field": "language", "issue": "language_mismatch", "severity": "info"})
        meta_blob = " ".join([e.title, " ".join(e.authors), e.journal, e.publisher])
        if _PLACEHOLDER_RE.search(meta_blob):
            problems.append({"field": "entry", "issue": "suspicious_placeholder", "severity": "warn"})

        status = "unverified_offline" if offline and not crossref else "unverified"
        online = None
        if not doi_only and e.verification.get("status") == "no_library_match":
            problems.append({"field": "entry", "issue": "not_in_library",
                             "detail": "cited in manuscript but absent from the supplied library — possible fabricated or mis-transcribed reference",
                             "severity": "error"})
            status = "not_in_library"
        if crossref and e.ref_id in crossref:
            online = _compare_crossref(e, crossref[e.ref_id])
            status = "verified" if online["mismatches"] == [] else "mismatch"
            for m in online["mismatches"]:
                problems.append({"field": m["field"], "issue": "crossref_mismatch", "local": m["local"],
                                 "remote": m["remote"], "severity": m["severity"]})
        elif not offline and DOI_RE.fullmatch(clean_doi):
            status = "unverified_remote"
            problems.append({"field": "doi", "issue": "lookup_unavailable", "severity": "warn"})

        high_issues = {"not_in_library", "malformed_doi", "crossref_mismatch", "future_year", "suspicious_placeholder", "invalid_isbn", "invalid_issn"}
        has_id = bool(clean_doi or e.arxiv_id or e.url or e.isbn or e.issn)
        well_formed_pub = (
            e.type in ("journal-article", "conference-paper", "book", "book-chapter", "thesis-phd", "thesis-masters")
            and not e.is_incomplete()
            and not problems
        )
        if any(p["issue"] in high_issues for p in problems) or status == "not_in_library":
            fab_risk = "high"
        elif not has_id and not well_formed_pub:
            fab_risk = "medium"
        else:
            fab_risk = "low"

        if doi_only:
            problems = [p for p in problems if p["field"] == "doi" or p["issue"] == "crossref_mismatch"]

        report.append({"ref_id": e.ref_id, "status": status, "problems": problems, "online": online,
                       "fabrication_risk": fab_risk})
    n_err = sum(1 for r in report for p in r["problems"] if p["severity"] == "error")
    n_warn = sum(1 for r in report for p in r["problems"] if p["severity"] == "warn")
    return {"entries": report, "summary": {"n": len(report), "errors": n_err, "warnings": n_warn,
                                           "verified": sum(1 for r in report if r["status"] == "verified"),
                                           "mismatch": sum(1 for r in report if r["status"] == "mismatch"),
                                           "unverified": sum(1 for r in report if r["status"].startswith("unverified"))}}


def _compare_crossref(e: Entry, m: dict) -> dict:
    mism = []

    def cmp(field, local, remote, sev="warn", thr=0.85):
        if local and remote and normalise_title(str(local)) != normalise_title(str(remote)):
            if _sim(normalise_title(str(local)), normalise_title(str(remote))) < thr:
                mism.append({"field": field, "local": str(local), "remote": str(remote), "severity": sev})

    cmp("title", e.title, m.get("title"))
    cmp("journal", e.journal, m.get("container_title") or m.get("journal"))
    ry = str(m.get("year") or m.get("issued") or "")[:4]
    if e.year and ry and e.year != ry:
        mism.append({"field": "year", "local": e.year, "remote": ry, "severity": "warn"})
    if e.volume and m.get("volume") and e.volume != str(m.get("volume")):
        mism.append({"field": "volume", "local": e.volume, "remote": m["volume"], "severity": "warn"})
    ra = author_keys(split_authors("; ".join(m.get("authors", []))) if isinstance(m.get("authors"), list) else split_authors(str(m.get("authors", ""))))
    if ra and e.author_keys() and not (set(ra) & set(e.author_keys())):
        mism.append({"field": "authors", "local": e.authors, "remote": m.get("authors"), "severity": "error"})
    return {"mismatches": mism}


def fetch_crossref(dois: List[str], timeout: int = 8) -> Dict[str, dict]:
    """Optional online check via api.crossref.org. Any failure → {} (offline-safe)."""
    out = {}
    try:
        import json, urllib.request, urllib.parse
    except Exception:
        return out
    for d in dois:
        cd = normalise_doi(d)
        if not cd:
            continue
        try:
            url = "https://api.crossref.org/works/" + urllib.parse.quote(cd, safe="")
            req = urllib.request.Request(url, headers={"User-Agent": "refmgr-skill/1.1 (mailto:none@example.org)"})
            with urllib.request.urlopen(req, timeout=timeout) as r:
                msg = json.loads(r.read().decode("utf-8"))["message"]
            out[d] = {"title": (msg.get("title") or [""])[0], "container_title": (msg.get("container-title") or [""])[0],
                      "year": str((msg.get("issued") or msg.get("published-print") or msg.get("published-online") or {}).get("date-parts", [[""]])[0][0]),
                      "volume": msg.get("volume", ""), "authors": [f"{a.get('family','')}, {a.get('given','')}" for a in msg.get("author", [])]}
        except Exception:
            continue
    return out


# ----------------------------------------------------------------------------
# Claim ↔ citation consistency
# ----------------------------------------------------------------------------
def _is_figure_source(c: Citation) -> bool:
    figure_source = bool(re.search(
        r"(?:引自|改编自|转载自|数据来源|adapted from|reproduced from|data source)\s*[:：]?\s*$",
        c.before_text, re.I))
    figure_source |= c.anchor_status == "caption" and bool(
        re.search(r"(?:\bfrom\b|\bsource\b|来源)\s*[:：]?\s*$", c.before_text, re.I))
    return figure_source


def claim_citation_pairs(ms: Manuscript, lib: Library) -> List[dict]:
    out = []
    for c in ms.citations:
        fig_src = _is_figure_source(c)
        ev_needed = "figure_or_table_source" if fig_src else "claim_support"
        for rid in c.resolved:
            e = lib.get(rid)
            out.append({"cid": c.cid, "ref_id": rid, "claim": c.claim, "anchor": c.anchor_status,
                        "evidence_needed": ev_needed,
                        "ref_title": e.title if e else None, "ref_year": e.year if e else None,
                        "ref_abstract": (e.abstract if e and e.abstract else None),
                        "ref_doi": normalise_doi(e.doi) if e else "", "ref_url": e.url if e else "",
                        "ref_keywords": (e.keywords if e else [])})
        for uk in c.unresolved:
            out.append({"cid": c.cid, "ref_id": None, "unresolved_key": uk, "claim": c.claim,
                        "anchor": c.anchor_status, "evidence_needed": ev_needed,
                        "ref_title": None, "ref_year": None, "ref_abstract": None,
                        "ref_doi": "", "ref_url": "", "ref_keywords": []})
    return out


def _strip_cite_markers(s: str) -> str:
    s = re.sub(r"\^?\[\s*\d+(?:\s*[,，;；\-–—]\s*\d+)*\s*\]", "", s or "")
    s = re.sub(r"\\(?:cite|citep|citet|upcite)\*?\{[^}]*\}", "", s)
    return re.sub(r"\s+", " ", s).strip()


def _norm_excerpt(s: str) -> str:
    s = (s or "").replace("“", '"').replace("”", '"').replace("‘", "'").replace("’", "'")
    s = s.replace("–", "-").replace("—", "-")
    return re.sub(r"\s+", " ", s).strip().lower()


def _scope_text(value: str) -> str:
    return _strip_cite_markers(value).rstrip("。.!！?？;；").strip()


def page_text(text):
    ligatures = {"ﬀ":"ff","ﬁ":"fi","ﬂ":"fl","ﬃ":"ffi","ﬄ":"ffl","ﬅ":"st","ﬆ":"st"}
    return " ".join(unicodedata.normalize("NFC",text).translate(str.maketrans(ligatures)).split())


def check_excerpt_page(normalized_pages, evidence, claimed):
    result = {"submitted_page": claimed, "matching_pages": []}
    if not normalized_pages:
        return {**result, "status":"source_unavailable"}
    excerpt=evidence.get("excerpt") if isinstance(evidence,dict) else None
    if not isinstance(excerpt,str) or not excerpt.strip():
        return {**result, "status":"excerpt_unavailable"}
    literal=page_text(excerpt)
    hits=[i for i,p in enumerate(normalized_pages,1) if literal in p]
    if type(claimed) is not int or not 1<=claimed<=len(normalized_pages):
        status="invalid_submitted_page"
    elif claimed in hits:
        status="matches_page"
    else:
        status="wrong_page" if hits else "excerpt_not_found"
    return {"submitted_page":claimed,"matching_pages":hits,"status":status}


def assess_source_conflict(raw, evidence):
    """Validate editor-supplied, same-version readings. Relevance is adjudicated by the reader."""
    if not isinstance(raw, dict):
        return {"status": "incomplete", "reason": "冲突记录须为对象"}
    source = (evidence or {}).get("source") if isinstance(evidence,dict) else None
    readings = raw.get("readings")
    purpose = raw.get("purpose")
    report = {"status": "incomplete", "purpose": purpose, "source": raw.get("source"), "readings": readings}
    if not source or raw.get("source") != source or purpose not in ("quotation","result") or not isinstance(readings,list) or len(readings)<2:
        return {**report,"reason":"需与主证据同一来源、明确核验目的并提供至少两处读数"}
    values, contexts, locations = set(), set(), set()
    for entry in readings:
        if not isinstance(entry,dict) or not all(isinstance(entry.get(k),str) and entry[k].strip() for k in ("context","value","locator","excerpt")):
            return {**report,"reason":"读数需列明共同测量口径、数值、位置和原文片段"}
        value = entry["value"].strip()
        if (entry.get("source",source) != source or not re.fullmatch(r"[+-]?\d+(?:\.\d+)?",value)
                or not re.search(r"(?<![\d.+−-])"+re.escape(value)+r"(?!\d|\.\d)",entry["excerpt"])):
            return {**report,"reason":"来源或所报数值与录入片段不符"}
        values.add(Decimal(value))
        contexts.add(entry["context"].strip())
        locations.add(entry["locator"].strip())
    if len(contexts)!=1 or len(locations)!=len(readings) or len(values)<2:
        return {**report,"reason":"未形成同一测量口径、不同位置的数值分歧"}
    return {**report,"status":"unresolved","reason":"已登记同一口径的不同读数，实际结果待核。"}


def assess_claim(pair: dict, judgment: dict, entry: Optional[Entry], *, insertion_target: Optional[str] = None) -> dict:
    """Check evidence structure and supplied abstract excerpts. The model evaluates relevance."""
    verdict = judgment.get("verdict", "pending")
    basis = judgment.get("basis", "")
    focus = judgment.get("claim_focus", "")
    evidence = judgment.get("evidence")
    scope_gap = judgment.get("scope_gap")
    if pair.get("ref_id") is None or entry is None:
        return {**pair, "verdict": "not_in_library",
                "basis": f"引用标记 {pair.get('unresolved_key', '')} 在文献库中无可确认的匹配。",
                "claim_focus": focus, "evidence": None, "sentence": pair["claim"]}
    if entry.verification.get("status") == "no_library_match":
        verdict, basis = "not_in_library", "所引条目在文献库中无可确认的匹配。"
    elif verdict not in ("pending", "supports", "mismatch", "insufficient"):
        verdict, basis = "insufficient", "判定值无效，需重新核对来源。"
    elif verdict in ("supports", "mismatch"):
        fields = ("kind", "excerpt", "source", "locator")
        complete = isinstance(evidence, dict) and all(
            isinstance(evidence.get(key), str) and evidence[key].strip() for key in fields)
        identified = isinstance(focus, str) and bool(focus.strip()) and (
            focus in pair["claim"] or _strip_cite_markers(focus) in _strip_cite_markers(pair["claim"])
        )
        if not (complete and identified and isinstance(basis, str) and basis.strip()):
            verdict, basis = "insufficient", "缺少明确论断、证据摘录、来源位置或判定理由。"
        elif pair["evidence_needed"] == "figure_or_table_source" and evidence["kind"] not in ("figure", "table"):
            verdict, basis = "insufficient", "需核对原图、原表或可定位的图表出处。"
        elif evidence["kind"] == "abstract" and _norm_excerpt(evidence["excerpt"]) not in _norm_excerpt(entry.abstract):
            verdict, basis = "insufficient", "文献库摘要中找不到所给摘录。"
        elif evidence["kind"] not in ("abstract", "full_text", "figure", "table"):
            verdict, basis = "insufficient", "需要可定位的摘要、正文或图表证据。"
    if verdict in ("supports", "mismatch") and isinstance(evidence, dict) and evidence.get("kind") != "abstract":
        role = judgment.get("evidence_source_role")
        if role not in ("cited_work", "manuscript_result", "supplement_result", "correction", "citation_attribution"):
            verdict, basis = "insufficient", "需明确证据来源角色并核对其是否覆盖该论断。"
        elif role == "citation_attribution":
            verdict, basis = "insufficient", "已确认主稿的引用归属，实质支持关系仍需被引文献证据。"
    if scope_gap is not None and not isinstance(scope_gap, str) and verdict == "supports":
        verdict, basis = "insufficient", "scope_gap 需写明来源缺少的适用范围；无缺口时可省略该字段。"
    if isinstance(scope_gap, str) and scope_gap.strip() and verdict in ("supports", "insufficient"):
        verdict = "insufficient"
        if not isinstance(basis, str) or scope_gap.strip() not in basis:
            basis = f"{basis or ''} {scope_gap.strip()}".strip()
    if verdict == "supports" and insertion_target is not None and _scope_text(focus) != _scope_text(insertion_target):
        verdict, basis = "insufficient", "补引位置覆盖的原文与 claim_focus 范围不同，需核对完整论断。"
    if verdict == "insufficient" and pair["evidence_needed"] == "figure_or_table_source":
        basis = "需核对原图或原表出处。" + (basis if isinstance(basis, str) else "")
    conflict = {}
    if "source_conflict" in judgment:
        ledger = assess_source_conflict(judgment["source_conflict"], evidence)
        conflict["source_conflict"] = ledger
        if ledger["status"] == "unresolved" and ledger.get("purpose") == "result" and verdict == "supports":
            verdict = "insufficient"
    return {**pair, **conflict, "verdict": verdict, "basis": basis, "claim_focus": focus,
            **({"scope_gap": scope_gap.strip()} if isinstance(scope_gap, str) and scope_gap.strip() else {}),
            "evidence": evidence, "evidence_source_role": judgment.get("evidence_source_role", "unspecified"),
            "evidence_source_verified": bool(isinstance(evidence, dict) and evidence.get("kind") == "abstract"
                                             and entry and _norm_excerpt(evidence.get("excerpt", "")) in _norm_excerpt(entry.abstract)),
            "sentence": pair["claim"]}
