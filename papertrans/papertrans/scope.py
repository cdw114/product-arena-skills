"""Resolve explicit case selectors against PDF objects and current segment IDs."""
from __future__ import annotations

import re
from collections import Counter
from copy import deepcopy

from .protect import extract_citations
from .segment import mark_source_boundary


def _footnote_references(segments):
    return {(part["page"], ref[2:-1].strip())
            for s in segments if s["role"] in ("body", "abstract", "list", "caption")
            for part in (s.get("flags", {}).get("source_parts") or [s]) for ref in extract_citations(part["text"])
            if re.fullmatch(r"\^\{\s*\d{1,3}\s*\}", ref)}


def _note_key(segment):
    return segment["page"], segment.get("flags", {}).get("footnote_number")


def _heading(text: str) -> tuple[str, str]:
    raw = " ".join(text.split())
    m = re.match(
        r"^(?:(?:Section|Sec\.?|Appendix|App\.?|Chapter|Chap\.?)\s+)?(\d+(?:\.\d+)*|[A-Z](?:\.\d+)?|[IVX]{1,5})\.?\s+(.+)$",
        raw,
    )
    return (m[1].casefold(), m[2].casefold()) if m else ("", raw.casefold())


def _normalize_section_selector(selector: str | int) -> str:
    s = " ".join(str(selector).split())
    s = re.sub(r"^(?:section|sec\.?|appendix|app\.?|chapter|chap\.?)\s+", "", s, flags=re.I)
    s = s.casefold().rstrip(".")
    return re.sub(r"^(\d+(?:\.\d+)*|[a-z](?:\.\d+)?|[ivx]+)\.\s+", r"\1 ", s)


def _parse_pages(selector: str | int) -> set[int]:
    pages: set[int] = set()
    for part in str(selector).split(","):
        part = part.strip()
        if not part:
            continue
        m = re.fullmatch(r"(\d+)\s*(?:\.\.|[-–])\s*(\d+)", part)
        if m:
            lo, hi = int(m.group(1)), int(m.group(2))
            if lo <= hi:
                pages.update(range(lo, hi + 1))
        elif re.fullmatch(r"\d+", part):
            pages.add(int(part))
    return pages


def _resolve_segment_selector(selector: str | int, segments: list[dict]) -> list[dict]:
    """Resolve an exact ID, parent paragraph ID, or inclusive range of either."""
    criterion = str(selector).strip().upper()
    ids = [s["id"].upper() for s in segments]

    def indexes(value: str) -> list[int]:
        return [i for i, s in enumerate(segments) if ids[i] == value or s.get("parent", "").upper() == value]

    pieces = re.split(r"\s*(?:\.\.|–|(?<=\d)-(?=S))\s*", criterion, maxsplit=1)
    first, last = indexes(pieces[0]), indexes(pieces[-1])
    return segments[first[0]:last[-1] + 1] if first and last else []


def select(seg: dict, selectors: dict) -> None:
    """Keep the union of requested sections, numbered tables/figures, pages, and segment IDs, minus exclude_segments."""
    keys = {"sections", "tables", "figures", "segments", "pages", "exclude_segments"}
    if not isinstance(selectors, dict) or set(selectors) - keys:
        raise ValueError("translation_scope accepts sections, tables, figures, pages, segments, and exclude_segments")
    if any(not isinstance(v, list) or any(not isinstance(x, (str, int)) or not str(x).strip() for x in v)
           for v in selectors.values()):
        raise ValueError("scope selectors must be arrays of nonempty names or identifiers")
    if not any(selectors.values()):
        return

    segments = seg["segments"]
    has_positive = any(selectors.get(k) for k in ("sections", "tables", "figures", "segments", "pages"))
    wanted = set() if has_positive else {s["id"] for s in segments}
    selections, unresolved = [], []

    def record(kind, selector, matches, reason=None):
        wanted.update(s["id"] for s in matches)
        selections.append({"kind": kind, "selector": selector, "ids": [s["id"] for s in matches],
                           "role_counts": dict(Counter(s["role"] for s in matches)),
                           "anchors": [{"id": s["id"], "role": s["role"], "page": s["page"],
                                        "locators": s.get("locators", [])} for s in matches
                                       if s["role"] in ("heading", "caption", "table", "footnote")]})
        if reason:
            unresolved.append({"kind": kind, "selector": selector, "reason": reason})

    headings = [(i, *_heading(s["text"])) for i, s in enumerate(segments) if s["role"] == "heading"]
    note_refs = _footnote_references(segments) if selectors.get("sections") else set()
    for selector in selectors.get("sections", []):
        name = _normalize_section_selector(selector)
        anchors = [(i, number) for i, number, title in headings
                   if name in (number, title, f"{number} {title}".strip())]
        if not anchors and name == "abstract":
            abs_segs = [s for s in segments if s["role"] == "abstract"]
            if abs_segs:
                record("section", selector, abs_segs)
                continue
        if len(anchors) != 1:
            record("section", selector, [], "heading_not_found" if not anchors else "ambiguous_heading")
            continue
        start, number = anchors[0]
        end = next((i for i, other, _ in headings if i > start
                    and not (number and other.startswith(number + "."))), len(segments))
        inside = segments[start:end]
        refs_inside = _footnote_references(inside)
        matches = [s for s in inside if s["role"] != "footnote" or _note_key(s) not in note_refs - refs_inside]
        matches.extend(s for s in segments if s["role"] == "footnote" and s not in inside and _note_key(s) in refs_inside)
        record("section", selector, matches)

    for selector in selectors.get("tables", []):
        identifier = re.sub(r"^table\s*\.?\s*", "", str(selector).strip(), flags=re.I).upper()
        matches = [s for s in segments if s["flags"].get("table_id") == identifier]
        reason = None if any(s["role"] == "table" for s in matches) else "table_body_not_located"
        if sum(s["role"] == "caption" for s in matches) > 1:
            record("table", selector, [], "ambiguous_table_caption")
        else:
            record("table", selector, matches, reason)

    for selector in selectors.get("figures", []):
        fid = re.sub(r"^(?:fig(?:ure)?\.?)\s*", "", str(selector).strip(), flags=re.I)
        pat = re.compile(rf"^\s*(?:Extended\s+Data\s+|Supplementary\s+|SI\s+)?Fig(?:ure)?\.?\s*{re.escape(fid)}(?:\b|[:.\-–—|])", re.I)
        anchors = {s.get("parent") or s["id"] for s in segments if s["role"] == "caption" and pat.match(s["text"])}
        if len(anchors) > 1:
            record("figure", selector, [], "ambiguous_figure_caption")
        else:
            matches = [s for s in segments if s["role"] == "caption" and (s.get("parent") or s["id"]) in anchors]
            record("figure", selector, matches, None if matches else "figure_caption_not_found")

    for selector in selectors.get("pages", []):
        page_set = _parse_pages(selector)
        matches = [s for s in segments if set(s.get("pages") or [s["page"]]) & page_set] if page_set else []
        record("pages", selector, matches, None if matches else "page_range_not_found")
        covered = {page for s in matches for page in (s.get("pages") or [s["page"]])}
        if matches and page_set - covered:
            unresolved.append({"kind": "pages", "selector": sorted(page_set - covered), "reason": "page_has_no_selected_text"})

    for selector in selectors.get("segments", []):
        matches = _resolve_segment_selector(selector, segments)
        record("segments", selector, matches, None if matches else "segment_range_not_found")

    excluded_ids: set[str] = set()
    for selector in selectors.get("exclude_segments", []):
        matches = _resolve_segment_selector(selector, segments)
        if not matches:
            unresolved.append({"kind": "exclude_segments", "selector": selector, "reason": "segment_range_not_found"})
        else:
            for s in matches:
                excluded_ids.add(s["id"])
    if excluded_ids:
        merged = {sid for s in segments if s["id"] in wanted - excluded_ids
                  for sid in s.get("flags", {}).get("merged_segments", [])}
        for sid in sorted(excluded_ids - merged):
            unresolved.append({"kind": "exclude_segments", "selector": sid, "reason": "excluded_content_not_accounted"})
        wanted -= excluded_ids
        ex_blocks = seg.setdefault("excluded_blocks", [])
        for s in segments:
            if s["id"] in excluded_ids:
                ex_blocks.append({
                    "page": s["page"],
                    "block": (s.get("source_blocks") or [s["id"]])[0],
                    "role": "excluded_by_user",
                    "text": s["text"],
                })

    # Page-only selection clips merged paragraphs to the requested physical pages.
    strict_pages = set().union(*(_parse_pages(x) for x in selectors.get("pages", [])))
    if strict_pages:
        nonpage_ids = {sid for item in selections if item["kind"] != "pages" for sid in item["ids"]}
        segments = deepcopy(segments)
        for s in segments:
            if s["id"] not in wanted or s["id"] in nonpage_ids or set(s.get("pages", [s["page"]])) <= strict_pages:
                continue
            parts = s.get("flags", {}).get("source_parts", [])
            if not parts or s["flags"].get("source_parts_stale"):
                unresolved.append({"kind": "pages", "selector": s["id"], "reason": "cross_page_correction_requires_page_parts"})
                continue
            inside = [p for p in parts if p["page"] in strict_pages]
            outside_before = [p for p in parts if p["page"] < inside[0]["page"]]
            outside_after = [p for p in parts if p["page"] > inside[-1]["page"]]
            s["context"] = " ".join(p["text"] for p in outside_before)[-240:]
            s["text"] = " ".join(p["text"] for p in inside)
            s["locators"] = [loc for p in inside for loc in p["locators"]]
            s["pages"] = list(dict.fromkeys(loc["page"] for loc in s["locators"]))
            s["page"], s["bbox"] = s["pages"][0], s["locators"][0]["bbox"]
            s["source_blocks"] = [loc["block"] for loc in s["locators"]]
            s["flags"]["scope_clipped"] = True
            if outside_after:
                mark_source_boundary(s, outside_after[0]["page"])
    selected = [s for s in segments if s["id"] in wanted]
    selected_pages = {p for s in selected for p in (s.get("pages") or [s["page"]])}
    scope_info: dict = {"selections": selections, "unresolved": unresolved, "document_segments": len(segments)}
    if excluded_ids:
        scope_info["excluded_segments"] = sorted(excluded_ids)
    seg.update(segments=selected, n_segments=len(selected), total_chars=sum(len(s["text"]) for s in selected),
               role_counts=dict(Counter(s["role"] for s in selected)),
               scope=scope_info, coverage_manifest=[{"id": s["id"], "locators": s.get("locators", [])} for s in selected])
    # Bibliographies were gathered from the full paper by the parser; keep non-reference excluded blocks on selected pages plus user-excluded segments.
    seg["excluded_blocks"] = [
        e for e in seg.get("excluded_blocks", [])
        if e.get("role") == "excluded_by_user" or (e.get("role") != "reference" and e.get("page") in selected_pages)
    ]


def check_expectations(seg: dict, expectations: list[dict]) -> None:
    """Check independent PDF anchors supplied by the case author."""
    if not isinstance(expectations, list):
        raise ValueError("scope_expectations must be a list of PDF anchors")
    if not expectations:
        return
    scope_info = seg.setdefault("scope", {})
    checked = scope_info.setdefault("expectations", [])
    unresolved = scope_info.setdefault("unresolved", [])
    for anchor in expectations:
        if (not isinstance(anchor, dict) or set(anchor) - {"page", "role", "prefix", "count"}
                or type(anchor.get("page")) is not int or anchor["page"] < 1
                or not isinstance(anchor.get("role"), str) or not anchor["role"]
                or not isinstance(anchor.get("prefix", ""), str)
                or type(anchor.get("count", 1)) is not int or anchor.get("count", 1) < 0):
            raise ValueError("scope expectation requires page and role, with optional prefix and count")
        prefix = " ".join(anchor.get("prefix", "").casefold().split())
        matches = [s for s in seg["segments"] if s["role"] == anchor["role"]
                   and anchor["page"] in (s.get("pages") or [s["page"]])
                   and " ".join(s["text"].casefold().split()).startswith(prefix)]
        entry = {**anchor, "count": anchor.get("count", 1), "matched": len(matches),
                 "locators": [loc for s in matches for loc in s.get("locators", [])]}
        checked.append(entry)
        if entry["matched"] != entry["count"]:
            unresolved.append({"kind": "expectation", "selector": anchor, "reason": "pdf_anchor_count_mismatch"})
