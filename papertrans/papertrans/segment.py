#!/usr/bin/env python3
"""
papertrans.segment — Segment a parsed document into translation units and batch them.

A *segment* is a paragraph-level unit that must be translated 1:1. Rules:
  - body/list blocks are kept as segments (one block = one segment; consecutive list items merge into one segment)
  - headings, captions, equations, table blocks are their own segments (never merged with body)
  - pageheader/pagefooter/reference blocks are EXCLUDED by default (configurable) — references are
    bibliographic data that must not be translated; they're carried verbatim to output
  - very long segments (> max_chars) are split at sentence boundaries into sub-segments `S012a`, `S012b`
  - continuation across pages/columns: a body block ending without terminal punctuation followed by a
    body block starting with lowercase → merged into the previous segment (cross-page paragraph)

Each segment carries: id, page, bbox, role, text, and (later) glossary hits.

Batches are sized by a *token budget* (chars/4 ≈ tokens) so a single model request never exceeds
the per-response cap. Also emits `context` per batch: the last sentence(s) of the previous segment
(continuation context) and the current locked glossary subset relevant to that batch.
"""
from __future__ import annotations

import json
import math
import re
from dataclasses import dataclass, field, asdict
from pathlib import Path
from typing import Any

TERMINAL = (".", "!", "?", ":", "。", "！", "？")
BODY_ROLES = ("body", "list", "abstract")
MATH_OPERATOR = r"(?:[=<>≤≥≈≠±×÷∼∝√]|\b(?:tanh|erf|softmax)\s*[(\[])"
TICKS_RE = re.compile(r"[+\-−]?\d+(?:\.\d+)?(?:\s+[+\-−]?\d+(?:\.\d+)?)+")
DEFAULT_EXCLUDE_ROLES = ("pageheader", "pagefooter", "reference", "author", "boilerplate", "figure_text")
HEADING_ROLES = ("title", "heading")
KEEP_ROLES = ("title", "heading", "body", "abstract", "caption", "equation", "list", "footnote", "table", "reference")

SENT_SPLIT_RE = re.compile(r"(?<=[.!?])\s+(?=[A-Z(\"'(])")
_GHOST_WORDS = set("""the just this are will but my we be its in is of a and to it that for on with as was at by an or not from have has had you
they he she which their our all can may do does did if then than so such no nor only own same too very""".split())


def _is_ghost(text: str) -> bool:
    """Paragraph made purely of function words (invisible filler text embedded by some PDF generators)."""
    if len(text) > 200:
        return False
    words = re.findall(r"[A-Za-z]+", text)
    return len(words) >= 2 and all(w.lower() in _GHOST_WORDS for w in words)


@dataclass
class Segment:
    id: str
    page: int
    pages: list[int]
    bbox: Any
    role: str
    text: str
    source_blocks: list[str]
    locators: list[dict] = field(default_factory=list)
    part: str = ""          # "" | "a" | "b" ...
    parent: str = ""        # parent segment id when split
    flags: dict[str, Any] = field(default_factory=dict)
    glossary_hits: list[str] = field(default_factory=list)
    context: str = ""      # carried context (previous segment tail) for translation


@dataclass
class Batch:
    id: str
    segment_ids: list[str]
    est_tokens: int
    purpose: str = "translate"


def _split_sentences(text: str) -> list[str]:
    parts = SENT_SPLIT_RE.split(text)
    return [p.strip() for p in parts if p.strip()]


def source_fragment(text: str) -> str:
    """Find strong evidence of an incomplete formula in the extracted text."""
    cleaned = re.sub(r"<[A-Za-z0-9_/\-.]{1,24}>", "", text).strip()
    if not cleaned:
        return ""
    tail = cleaned[-180:].rstrip()
    if re.search(MATH_OPERATOR + r"$", tail):
        return tail
    for left, right in (("(", ")"), ("[", "]"), ("{", "}")):
        depth = 0
        start = 0
        for i, ch in enumerate(tail):
            if ch == left:
                if not depth:
                    start = i
                depth += 1
            elif ch == right and depth:
                depth -= 1
        if depth and re.search(MATH_OPERATOR, tail[max(0, start - 16):]):
            return tail
    return ""


_DANGLING_END_RE = re.compile(
    r"(?:,|\b(?:and|or|of|the|a|an|in|on|at|to|for|with|by|from|as|that|which|where|"
    r"into|onto|between|within|through|over|under|than|versus|vs\.|discrete|specific|such))\s*$",
    re.I,
)


def _can_continue(prev: Segment, block: dict, page: dict, previous_page: dict,
                  first_body_on_page: bool = False) -> bool:
    box, last = block.get("bbox"), prev.locators[-1]["bbox"]
    if prev.text.endswith(TERMINAL) or not box or not last:
        return False
    # Only join neighboring columns or a page break with plausible reading order.
    new_page = block["page"] == prev.pages[-1] + 1
    same_page = block["page"] == prev.pages[-1]
    mid = page["width"] / 2
    starts = page.get("column_starts")
    if starts:
        current_column = min(range(len(starts)), key=lambda i: abs(starts[i] - box[0]))
        previous_column = min(range(len(starts)), key=lambda i: abs(starts[i] - last[0]))
        new_column = same_page and current_column == previous_column + 1 and box[1] < last[3]
    else:
        new_column = same_page and page.get("two_column") and last[2] <= mid + 15 and box[0] >= mid - 15
    dangling = bool(_DANGLING_END_RE.search(prev.text.rstrip()))
    min_y_frac = 0.55 if dangling else 0.70
    if not ((new_page and last[3] >= previous_page["height"] * min_y_frac) or new_column):
        return False
    max_y0 = page["height"] * (0.65 if (new_page and first_body_on_page) or (starts and new_column) else 0.25)
    if box[1] > max_y0:
        return False
    if not new_column and not (page.get("two_column") or previous_page.get("two_column")):
        if abs(box[0] - last[0]) > 18:
            return False
    text = block["text"].strip()
    if source_fragment(prev.text):
        # A closing delimiter or the right operand of an operator is stronger
        # evidence than the first letter of the next paragraph.
        return bool(re.match(r"(?:[\w.−+]+\s*[)\]}]|[)\]}]|[\d−+√])", text))
    acronym_at_column_start = bool(starts and new_column and re.match(r"^[A-Z]{2,}\b", text))
    return bool(re.match(r"^[a-z(]", text)) or dangling or acronym_at_column_start


def _locator(block: dict) -> dict:
    return {"page": block["page"], "bbox": block["bbox"], "block": block["id"]}


def _block_locators(block: dict) -> list[dict]:
    locator = _locator(block)
    return [{**locator, "bbox": box} for box in block.get("flags", {}).get("source_boxes", [locator["bbox"]])]


def mark_source_boundary(segment: dict, next_page: int) -> None:
    boundary: dict[str, Any] = {"continues_on_page": next_page}
    # A lone start word is recorded as source evidence after the last complete
    # sentence. Keep longer in-range fragments available for translation.
    orphan = re.search(r"(?<=[.!?])\s+([A-Z][a-z]{0,8})$", segment["text"])
    if orphan:
        boundary["source_fragment"] = orphan[1]
        segment["text"] = segment["text"][:orphan.start()].rstrip()
    segment["flags"]["source_boundary"] = boundary


def correct_source(seg: dict, corrections: dict) -> None:
    """Apply PDF-verified transcriptions to the exact extracted revision."""
    by_id = {s["id"]: s for s in seg["segments"]}
    changes = []
    for sid, correction in corrections.items():
        s = by_id.get(sid)
        if not s or not isinstance(correction, dict) or correction.get("before") != s["text"]:
            raise ValueError(f"source correction {sid} does not match the extracted segment")
        after, reason = correction.get("after"), correction.get("reason")
        if not all(isinstance(v, str) and v.strip() for v in (after, reason)) or not s["locators"]:
            raise ValueError(f"source correction {sid} requires a transcription, reason and source locator")
        literal_source_verified = correction.get("literal_source_verified", False)
        if literal_source_verified and (
                literal_source_verified is not True or after != s["text"] or s["role"] != "equation"
                or s["flags"].get("source_formula_annotation") != "unbalanced_formula_delimiters"):
            raise ValueError(f"literal source confirmation for {sid} must preserve the recovered equation")
        changes.append({"step": "source_correction", "segments": [sid], "before": s["text"], "after": after,
                        "reason": reason, "locators": s["locators"]})
        old_locators = list(s["locators"])
        if "locators" in correction:
            locators = correction["locators"]
            if not isinstance(locators, list) or not locators or any(
                not isinstance(loc, dict) or not isinstance(loc.get("page"), int) or loc["page"] < 1
                or not isinstance(loc.get("bbox"), list) or len(loc["bbox"]) != 4
                or any(not isinstance(v, (int, float)) for v in loc["bbox"])
                or loc["bbox"][0] >= loc["bbox"][2] or loc["bbox"][1] >= loc["bbox"][3]
                for loc in locators):
                raise ValueError(f"invalid corrected locators for {sid}")
            s["locators"] = locators
            s["pages"] = list(dict.fromkeys(loc["page"] for loc in locators))
            s["page"], s["bbox"] = locators[0]["page"], locators[0]["bbox"]
            changes[-1]["before_locators"] = old_locators
            changes[-1]["locators"] = locators
        if "role" in correction:
            if correction["role"] not in KEEP_ROLES:
                raise ValueError(f"invalid corrected role for {sid}")
            s["role"] = correction["role"]
            s["flags"]["verbatim"] = s["role"] == "equation"
        if correction.get("merged_segments"):
            merged_sources = [by_id.get(other) for other in correction["merged_segments"]]
            if any(other is None or other is s for other in merged_sources):
                raise ValueError(f"invalid merged segment ID for {sid}")
            if "locators" not in correction:
                for other in merged_sources:
                    for loc in other["locators"]:
                        if loc not in s["locators"]:
                            s["locators"].append(loc)
                s["pages"] = list(dict.fromkeys(loc["page"] for loc in s["locators"]))
                if len(s["pages"]) == 1:
                    boxes = [loc["bbox"] for loc in s["locators"] if loc.get("bbox")]
                    if boxes:
                        s["bbox"] = [min(b[0] for b in boxes), min(b[1] for b in boxes),
                                     max(b[2] for b in boxes), max(b[3] for b in boxes)]
                changes[-1]["locators"] = list(s["locators"])
            changes[-1]["merged_segments"] = correction["merged_segments"]
            s["flags"]["merged_segments"] = correction["merged_segments"]
        if "table_rows" in correction:
            s["flags"]["table_rows"] = correction["table_rows"]
            s["role"] = "table"
        if after != s["text"] and len(s.get("pages", [])) > 1:
            s["flags"]["source_parts_stale"] = True
        s["text"] = after
        following = [loc["page"] for loc in old_locators if loc["page"] > max(s["pages"])]
        if following:
            mark_source_boundary(s, min(following))
        if s["flags"].pop("source_review_required", False):
            s["flags"]["source_reviewed"] = True
        if literal_source_verified:
            changes[-1]["literal_source_verified"] = True
            s["flags"]["literal_source_verified"] = True
        if s["role"] == "table" and "table_rows" not in correction:
            lines = [line for line in after.splitlines() if line.strip().startswith("|") or "\t" in line]
            s["flags"]["table_rows"] = [
                {"cells": [{"text": cell.strip()} for cell in
                           (line.strip().strip("|").split("|") if "|" in line else line.split("\t"))]}
                for line in lines if not re.fullmatch(r"[| :\-]+", line)]
        fragment = source_fragment(s["text"])
        if fragment and not literal_source_verified:
            s["flags"]["source_formula_incomplete"] = fragment
        else:
            s["flags"].pop("source_formula_incomplete", None)
    seg["change_records"] = changes
    seg["total_chars"] = sum(len(s["text"]) for s in seg["segments"])
    for previous, current in zip(seg["segments"], seg["segments"][1:]):
        if current.get("context"):
            current["context"] = previous["text"][-240:]


def _split_long(text: str, max_chars: int) -> list[str]:
    """Split at sentence boundaries into chunks ≤ max_chars (hard split only if a single sentence exceeds 2×max)."""
    if len(text) <= max_chars:
        return [text]
    sents = _split_sentences(text)
    out: list[str] = []
    cur = ""
    for s in sents:
        if len(s) > 2 * max_chars:
            # hard-split a pathological sentence at clause boundaries
            clauses = re.split(r"(?<=[;,])\s+", s)
            c2 = ""
            for c in clauses:
                if c2 and len(c2) + len(c) + 1 > max_chars:
                    out.append(c2)
                    c2 = c
                else:
                    c2 = (c2 + " " + c).strip()
            s = ""
            if c2:
                s = c2
            if not s:
                continue
        if cur and len(cur) + len(s) + 1 > max_chars:
            out.append(cur)
            cur = s
        else:
            cur = (cur + " " + s).strip() if cur else s
    if cur:
        out.append(cur)
    return out


def segment_document(doc: dict[str, Any], max_chars: int = 1400,
                     exclude_roles: tuple[str, ...] = DEFAULT_EXCLUDE_ROLES,
                     include_references: bool = False) -> dict[str, Any]:
    exclude = set(exclude_roles) if not include_references else set(exclude_roles) - {"reference"}
    segs: list[Segment] = []
    excluded: list[dict[str, Any]] = []
    verbatim: list[dict[str, Any]] = []
    prev_body: Segment | None = None
    seen_body_pages: set[int] = set()
    pages_by_number = {p["page"]: p for p in doc["pages"]}
    counter = 0

    def new_id() -> str:
        nonlocal counter
        counter += 1
        return f"S{counter:03d}"

    for page in doc["pages"]:
        for b in page["blocks"]:
            if b["role"] in exclude:
                if b["text"].strip():
                    rec = {"page": b["page"], "block": b["id"], "role": b["role"], "text": b["text"]}
                    (verbatim if b["role"] == "author" else excluded).append(rec)
                continue
            if b["role"] not in KEEP_ROLES:
                continue
            text = b["text"].strip("\r\n ") if b["role"] == "table" else b["text"].strip()
            if not text or _is_ghost(text):
                continue
            locators = _block_locators(b)
            first_body_on_page = b["page"] not in seen_body_pages
            if (prev_body is not None and b["role"] in ("body", "abstract")
                    and _can_continue(prev_body, b, page, pages_by_number[prev_body.pages[-1]], first_body_on_page)):
                prev_body.flags.setdefault("source_parts", [{"page": prev_body.page, "text": prev_body.text,
                                                               "locators": list(prev_body.locators)}])
                prev_body.flags["source_parts"].append({"page": b["page"], "text": text, "locators": locators})
                if prev_body.text.endswith("-") and not prev_body.text.endswith(" -"):
                    prev_body.text = prev_body.text[:-1] + text
                else:
                    prev_body.text = prev_body.text + " " + text
                if b["page"] != prev_body.pages[-1]:
                    prev_body.pages.append(b["page"])
                prev_body.source_blocks.append(b["id"])
                prev_body.locators.extend(locators)
                prev_body.flags["continued"] = True
                seen_body_pages.add(b["page"])
                continue
            # list items: merge consecutive list blocks; table cells: merge consecutive cells on the page into one unit
            if b["role"] == "list" and segs and segs[-1].role == "list" and segs[-1].pages[-1] == b["page"]:
                segs[-1].text += "\n" + text
                segs[-1].source_blocks.append(b["id"])
                segs[-1].locators.extend(locators)
                prev_body = segs[-1]
                continue
            if b["role"] == "table" and segs and segs[-1].role == "table" and segs[-1].pages[-1] == b["page"] \
                    and segs[-1].flags.get("table_id") == b.get("flags", {}).get("table_id") \
                    and len(segs[-1].text) + len(text) < max_chars:
                segs[-1].text += "\n" + text
                segs[-1].source_blocks.append(b["id"])
                segs[-1].locators.extend(locators)
                segs[-1].flags.setdefault("table_cells", 1)
                segs[-1].flags["table_cells"] += 1
                continue
            # split long segments
            flags = dict(b.get("flags", {}))
            if b["role"] == "equation" or (b["role"] == "body" and TICKS_RE.fullmatch(text)):
                flags["verbatim"] = True
            pieces = [text] if flags.get("verbatim") or b["role"] == "table" else _split_long(text, max_chars)
            base = new_id()
            is_float = b["role"] in ("footnote", "caption", "table") or bool(flags.get("verbatim"))
            if b["role"] in BODY_ROLES and not flags.get("verbatim"):
                seen_body_pages.add(b["page"])
            if len(pieces) == 1:
                seg = Segment(id=base, page=b["page"], pages=[b["page"]], bbox=b["bbox"], role=b["role"],
                              text=text, source_blocks=[b["id"]], locators=locators, flags=flags)
                segs.append(seg)
                if not is_float:
                    prev_body = seg if b["role"] in BODY_ROLES else None
            else:
                for i, piece in enumerate(pieces):
                    part = chr(ord("a") + i) if i < 26 else f"-{i + 1}"
                    seg = Segment(id=f"{base}{part}", page=b["page"], pages=[b["page"]], bbox=b["bbox"],
                                  role=b["role"], text=piece, source_blocks=[b["id"]], locators=locators,
                                  part=part, parent=base, flags=dict(flags, split=True))
                    segs.append(seg)
                if not is_float:
                    prev_body = segs[-1] if b["role"] in BODY_ROLES else None

    # drop ghost segments produced by continuation-merging of scattered filler words
    segs = [s for s in segs if not _is_ghost(s.text)]

    # carry context: previous segment tail for non-heading segments
    for i, s in enumerate(segs):
        if s.role in BODY_ROLES or s.role == "equation":
            fragment = source_fragment(s.text)
            if fragment:
                s.flags["source_formula_incomplete"] = fragment
        if set(s.pages).intersection(doc.get("scanned_pages", [])) and (
                s.role == "equation" or re.search(r"(?:[=∼≡≫≪]|\^[>{]|\(\d+[-.]\d+\))", s.text)):
            s.flags["source_review_required"] = True
        if i > 0 and s.role not in HEADING_ROLES and not s.flags.get("continued"):
            prev = segs[i - 1]
            tail = prev.text[-240:]
            s.context = tail

    role_counts: dict[str, int] = {}
    for s in segs:
        role_counts[s.role] = role_counts.get(s.role, 0) + 1
    return {
        "n_segments": len(segs),
        "total_chars": sum(len(s.text) for s in segs),
        "role_counts": role_counts,
        "continued": sum(1 for s in segs if s.flags.get("continued")),
        "split": sum(1 for s in segs if s.part),
        "segments": [asdict(s) for s in segs],
        "excluded_blocks": excluded,
        "verbatim_blocks": verbatim,
    }


def make_batches(segments: list[dict[str, Any]], budget_tokens: int = 3000, chars_per_token: float = 3.6,
                  max_segments: int = 12, context_chars: int = 240) -> list[dict[str, Any]]:
    """Greedy packing by estimated tokens; headings never stranded alone at the end of a batch."""
    batches: list[dict[str, Any]] = []
    cur_ids: list[str] = []
    cur_tok = 0
    for s in segments:
        if s.get("flags", {}).get("verbatim"):
            continue
        tok = math.ceil((len(s["text"]) + context_chars) / chars_per_token)
        if cur_ids and (cur_tok + tok > budget_tokens or len(cur_ids) >= max_segments):
            batches.append({"id": f"B{len(batches)+1:02d}", "segment_ids": cur_ids, "est_tokens": cur_tok})
            cur_ids, cur_tok = [], 0
        cur_ids.append(s["id"])
        cur_tok += tok
    if cur_ids:
        batches.append({"id": f"B{len(batches)+1:02d}", "segment_ids": cur_ids, "est_tokens": cur_tok})
    return batches


def main(argv: list[str] | None = None) -> int:
    import argparse

    ap = argparse.ArgumentParser(prog="papertrans.segment")
    ap.add_argument("doc_json")
    ap.add_argument("--out", required=True)
    ap.add_argument("--max-chars", type=int, default=1400)
    ap.add_argument("--budget-tokens", type=int, default=3000)
    ap.add_argument("--include-references", action="store_true")
    a = ap.parse_args(argv)
    doc = json.loads(Path(a.doc_json).read_text(encoding="utf-8"))
    seg = segment_document(doc, a.max_chars, include_references=a.include_references)
    batches = make_batches(seg["segments"], a.budget_tokens)
    seg["batches"] = batches
    Path(a.out).parent.mkdir(parents=True, exist_ok=True)
    Path(a.out).write_text(json.dumps(seg, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"[segment] segments={seg['n_segments']} chars={seg['total_chars']} batches={len(batches)} "
          f"roles={seg['role_counts']} continued={seg['continued']} split={seg['split']} excluded={len(seg['excluded_blocks'])} → {a.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
