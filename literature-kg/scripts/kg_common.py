#!/usr/bin/env python3
"""Shared helpers for the literature-kg skill scripts (stdlib only).

Paragraph store format: one JSON object per line in /app/work/paragraphs/<source_id>.jsonl
    {"paragraph_id","source_id","section_path","text","page"(optional),"file"}
Graph format: a single JSON {"nodes":[...],"edges":[...]}
"""
from __future__ import annotations

import datetime as dt
import difflib
import hashlib
import json
import os
import re
import sys
import tempfile
import unicodedata
from decimal import Decimal, InvalidOperation
from pathlib import Path

for _stream in (sys.stdout, sys.stderr):
    if hasattr(_stream, "reconfigure"):
        try:
            _stream.reconfigure(encoding="utf-8", errors="replace")
        except (OSError, ValueError):
            pass

WORK = Path(os.environ.get("KG_WORK", "/app/work"))
PARA_DIR = WORK / "paragraphs"

NODE_TYPES = (
    "researcher", "institution", "material", "method", "task", "model",
    "metric", "dataset", "conclusion", "condition", "other",
)
EDGE_TYPES = (
    "uses", "evaluated_on", "proposed_by", "compared_with", "outperforms",
    "supports", "contradicts", "extends", "cites", "reports_value",
    "measures", "instance_of", "related_to", "hypothesizes", "derives", "requires", "interpreted_as",
)
ATTRIBUTIONS = ("author", "cited", "background")
EVIDENCE_STRENGTHS = ("direct", "indirect")
CONFIDENCES = ("high", "medium", "low")
MERGE_BASES = (
    "same_explicit_name", "same_definition", "same_citation",
    "compatible_conditions", "class_instance_pattern",
)

ATTR_RANK = {"author": 3, "cited": 2, "background": 1}
CONF_RANK = {"high": 3, "medium": 2, "low": 1}
STRENGTH_RANK = {"direct": 2, "indirect": 1}


# ---------------------------------------------------------------- io
def read_json(path):
    with open(path, "r", encoding="utf-8-sig") as f:
        return json.load(f)


def write_json(path, obj):
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(
        mode="w", encoding="utf-8", newline="\n", dir=p.parent, delete=False
    ) as f:
        temporary = Path(f.name)
        try:
            json.dump(obj, f, ensure_ascii=False, indent=2)
            f.write("\n")
            f.close()
            temporary.replace(p)
        finally:
            f.close()
            temporary.unlink(missing_ok=True)


def read_jsonl(path):
    out = []
    with open(path, "r", encoding="utf-8-sig") as f:
        for line in f:
            line = line.strip()
            if line:
                out.append(json.loads(line))
    return out


def write_jsonl(path, rows):
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    with open(p, "w", encoding="utf-8", newline="\n") as f:
        for r in rows:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")


def append_change_log(work_dir, step: str, what_changed: str):
    """Append a timestamped entry to <work_dir>/change_log.json."""
    log_path = Path(work_dir) / "change_log.json"
    entries = []
    if log_path.exists():
        try:
            loaded = read_json(log_path)
            if isinstance(loaded, list):
                entries = loaded
        except (OSError, ValueError):
            entries = []
    entries.append({
        "step": step,
        "what_changed": what_changed,
        "timestamp": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
    })
    write_json(log_path, entries)


# ---------------------------------------------------------------- paragraphs
def load_paragraphs(para_dir=None):
    """Return {(source_id, paragraph_id): paragraph}."""
    para_dir = Path(para_dir) if para_dir else PARA_DIR
    idx = {}
    if not para_dir.exists():
        return idx
    index = para_dir / "index.json"
    files = ([para_dir / name for name in read_json(index)]
             if index.exists() else sorted(para_dir.glob("*.jsonl")))
    for fp in files:
        if fp.name.startswith("_xml_") or not fp.exists():
            continue
        for p in read_jsonl(fp):
            key = (p["source_id"], p["paragraph_id"])
            if key in idx and idx[key]["text"] != p["text"]:
                raise ValueError(f"conflicting texts for paragraph {key}")
            idx[key] = p
    return idx


# ---------------------------------------------------------------- normalisation
_WS = re.compile(r"\s+")
_SUPERSCRIPTS = str.maketrans("⁰¹²³⁴⁵⁶⁷⁸⁹⁺⁻", "0123456789+-")
_SCI_COEFF_RE = re.compile(r"(\d+(?:\.\d+)?)\s*[·×*]\s*10([⁰¹²³⁴⁵⁶⁷⁸⁹⁺⁻]+)")
_SCI_TEN_RE = re.compile(r"(?<![A-Za-z0-9_.])10([⁰¹²³⁴⁵⁶⁷⁸⁹⁺⁻]+)")
_NUM_RE = re.compile(
    r"(?<![A-Za-z0-9_])[+-]?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?(?:[eE][+-]?\d+)?"
    r"|(?<=[A-Za-z0-9_]-)(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?(?:[eE][+-]?\d+)?"
)


def _normalize_math_text(s: str) -> str:
    """Convert Unicode scientific notation and LaTeX relational macros to ASCII for numeric extraction."""
    if not s:
        return ""
    s = s.replace("\uf0a0", " ").replace("\uf020", " ").replace("⩽", "≤").replace("⩾", "≥")
    s = re.sub(r"(?<=\d)·(?=\d)", ".", s)
    s = _SCI_COEFF_RE.sub(lambda m: f"{m.group(1)}e{m.group(2).translate(_SUPERSCRIPTS)}", s)
    s = _SCI_TEN_RE.sub(lambda m: f"1e{m.group(1).translate(_SUPERSCRIPTS)}", s)
    symbols = {"sim": "≈", "approx": "≈", "simeq": "≈", "cong": "≈", "equiv": "=",
               "leq": "≤", "le": "≤", "lesssim": "≲", "geq": "≥", "ge": "≥", "gtrsim": "≳", "pm": "±",
               "mp": "∓", "times": "×", "cdot": "·", "to": "–", "lt": "<", "gt": ">"}
    s = re.sub(r"\\(" + "|".join(symbols) + r")(?![A-Za-z])", lambda m: symbols[m[1]], s)
    s = s.replace("\\%", "%")
    return s.replace("\u2212", "-").replace("\u2013", "-")


def norm(s: str) -> str:
    """Case/whitespace/punctuation-insensitive key for alias matching."""
    s = unicodedata.normalize("NFKC", s or "").lower()
    s = re.sub(r"[\u2010-\u2015\-_/\\,;:.()'\"\[\]{}<>]+", " ", s)
    s = _WS.sub(" ", s).strip()
    return s


def slug(s: str) -> str:
    s = unicodedata.normalize("NFKD", s or "").encode("ascii", "ignore").decode()
    s = re.sub(r"[^A-Za-z0-9]+", "-", s).strip("-").lower()
    return s or "x"


def stable_token(s: str) -> str:
    return f"{slug(s)[:48]}-{hashlib.sha256(s.encode('utf-8')).hexdigest()[:16]}"


def evidence_anchor(item):
    return item.get("source_id"), item.get("paragraph_id"), item.get("quote")


def quote_in_text(quote: str, text: str) -> bool:
    return isinstance(quote, str) and bool(quote.strip()) and quote in text


_LIGATURES = {
    "\ufb00": "ff",
    "\ufb01": "fi",
    "\ufb02": "fl",
    "\ufb03": "ffi",
    "\ufb04": "ffl",
}
_TYPO_CHAR_MAP = {
    "\u2018": "'",
    "\u2019": "'",
    "\u201c": '"',
    "\u201d": '"',
    "\u2010": "-",
    "\u2013": "-",
    "\u2014": "-",
    "\u2212": "-",
    "\u00a0": " ",
}
_PDF_LINE_WRAP = re.compile(r"(?<=[^\W\d_])[-\u2010\u00ad][ \t]*(?:\r\n|\r|\n)[ \t]*(?=[^\W\d_])")


def _build_norm_map(text: str, wrap_mode: str = "") -> tuple[str, list[tuple[int, int]]]:
    """Normalize ligatures, smart quotes/dashes, and whitespace while tracking original character spans."""
    norm_chars: list[str] = []
    spans: list[tuple[int, int]] = []
    n = len(text)
    i = 0
    while i < n:
        ch = text[i]
        if wrap_mode and ch in "-\u2010\u00ad":
            wrap = _PDF_LINE_WRAP.match(text, i)
            if wrap:
                if wrap_mode == "retain_hyphen" and ch != "\u00ad":
                    norm_chars.append("-")
                    spans.append((i, i + 1))
                i = wrap.end()
                continue
            if ch == "\u00ad":
                i += 1
                continue
        if ch == "\u00a0" or ch.isspace():
            ws_start = i
            while i < n and (text[i] == "\u00a0" or text[i].isspace()):
                i += 1
            if norm_chars and norm_chars[-1] != " ":
                norm_chars.append(" ")
                spans.append((ws_start, i))
            continue
        if ch in _LIGATURES:
            rep = _LIGATURES[ch]
            for rc in rep:
                norm_chars.append(rc)
                spans.append((i, i + 1))
            i += 1
            continue
        mapped = _TYPO_CHAR_MAP.get(ch, ch)
        norm_chars.append(mapped)
        spans.append((i, i + 1))
        i += 1
    if norm_chars and norm_chars[-1] == " ":
        norm_chars.pop()
        spans.pop()
    return "".join(norm_chars), spans


def _normalized_quote_spans(needle: str, text: str, pdf_wrap: bool = False) -> list[tuple[int, int]]:
    modes = ("", "retain_hyphen", "join_word") if pdf_wrap else ("",)
    for mode in modes:
        normalized_needle, _ = _build_norm_map(needle, mode)
        if not normalized_needle:
            continue
        normalized_text, spans = _build_norm_map(text, mode)
        matches = set()
        pos = normalized_text.find(normalized_needle)
        while pos != -1:
            end = pos + len(normalized_needle)
            # A normalized match cannot start or end inside a single glyph.
            if (pos == 0 or spans[pos] != spans[pos - 1]) and (end == len(spans) or spans[end] != spans[end - 1]):
                matches.add((spans[pos][0], spans[end - 1][1]))
            pos = normalized_text.find(normalized_needle, pos + 1)
        if matches:
            return sorted(matches)
    return []


def snap_verbatim_quote(quote: str, text: str, *, pdf_wrap: bool = False) -> str | None:
    """Map typographic and optional PDF line-wrap differences to a unique original excerpt."""
    if not isinstance(quote, str) or not quote.strip() or not isinstance(text, str) or not text:
        return None
    if quote_in_text(quote, text):
        return quote
    matches = _normalized_quote_spans(quote, text, pdf_wrap)
    if len(matches) != 1:
        return None
    orig_start, orig_end = matches[0]
    snippet = text[orig_start:orig_end]
    if quote == quote.strip():
        snippet = snippet.strip()
    return snippet if quote_in_text(snippet, text) else None


def suggest_flattened_wrap(quote: str, text: str) -> str | None:
    """Locate a whole excerpt for human review when flattening erased line breaks.

    A hyphen followed by spaces can be meaningful. Never accept this
    transformation as evidence of a PDF wrap. Return only an exact slice.
    """
    if not isinstance(quote, str) or len(quote.strip()) < 12 or len(quote) > 2000:
        return None
    wrapped = re.compile(r"(?<=[^\W\d_])[-\u2010][ \t]+(?=[^\W\d_])")
    if not wrapped.search(text):
        return None
    view, spans = _build_norm_map(text)
    needle, _ = _build_norm_map(quote)
    if not needle:
        return None
    # Build a searchable view while retaining the original offsets. Punctuation,
    # digits, signs and whitespace outside alphabetic splits stay significant.
    chars, offsets = [], []
    begin = 0
    for gap in wrapped.finditer(view):
        chars.append(view[begin:gap.start()])
        offsets.extend(spans[begin:gap.start()])
        begin = gap.end()
    chars.append(view[begin:])
    offsets.extend(spans[begin:])
    joined = "".join(chars)
    loc = joined.find(needle)
    if loc < 0 or joined.find(needle, loc + 1) >= 0:
        return None
    last = loc + len(needle) - 1
    if (loc and offsets[loc] == offsets[loc - 1]) or (last+1 < len(offsets) and offsets[last] == offsets[last+1]):
        return None
    candidate = text[offsets[loc][0]:offsets[last][1]]
    return candidate if wrapped.search(candidate) else None


def resolve_quote_anchors(text: str, start_anchor: str, end_anchor: str | None = None,
                          *, pdf_wrap: bool = False) -> tuple[str | None, str | None]:
    """Extract an exact substring of `text` bounded by `start_anchor` and optional `end_anchor`."""
    if not isinstance(text, str) or not text:
        return None, "paragraph text is empty"
    if not isinstance(start_anchor, str) or not start_anchor.strip():
        return None, "quote_start must be a non-empty string"

    def _find_spans(needle: str, min_orig: int = 0) -> list[tuple[int, int]]:
        hits: list[tuple[int, int]] = []
        pos = text.find(needle, min_orig)
        while pos != -1:
            hits.append((pos, pos + len(needle)))
            pos = text.find(needle, pos + 1)
        if hits:
            return hits
        return [span for span in _normalized_quote_spans(needle, text, pdf_wrap) if span[0] >= min_orig]

    start_hits = _find_spans(start_anchor, 0)
    if not start_hits:
        return None, f"quote_start not found: {start_anchor[:80]!r}"
    if not end_anchor and len(start_hits) > 1:
        return None, "ambiguous quote_start (matches multiple locations; provide quote_end)"
    start_idx, start_end_idx = start_hits[0]
    if isinstance(end_anchor, str) and end_anchor.strip():
        end_hits = _find_spans(end_anchor, start_end_idx)
        if not end_hits:
            return None, f"quote_end not found after quote_start: {end_anchor[:80]!r}"
        end_idx = end_hits[0][1]
        return text[start_idx:end_idx], None
    return text[start_idx:start_end_idx], None


def suggest_quote_fix(quote: str, text: str, max_len: int = 220) -> str:
    """Return a verbatim snippet of `text` closest to `quote` for fast error recovery."""
    if not isinstance(text, str) or not text:
        return ""
    if not isinstance(quote, str) or not quote.strip():
        return text[:max_len]

    # Map whitespace-collapsed text back to original character offsets
    collapsed_chars = []
    orig_indices = []
    in_ws = False
    for idx, ch in enumerate(text):
        if ch.isspace():
            if collapsed_chars and not in_ws:
                collapsed_chars.append(" ")
                orig_indices.append(idx)
            in_ws = True
        else:
            collapsed_chars.append(ch.lower())
            orig_indices.append(idx)
            in_ws = False
    collapsed = "".join(collapsed_chars).strip()
    q_collapsed = _WS.sub(" ", quote.lower()).strip()

    pos = collapsed.find(q_collapsed) if q_collapsed else -1
    if pos != -1 and orig_indices:
        start = orig_indices[min(pos, len(orig_indices) - 1)]
        end_pos = min(pos + len(q_collapsed) - 1, len(orig_indices) - 1)
        end = orig_indices[end_pos] + 1
        snippet = text[start:end]
        return snippet if len(snippet) <= max_len else text[start:start + max_len]

    matcher = difflib.SequenceMatcher(None, quote.lower(), text.lower(), autojunk=False)
    match = matcher.find_longest_match(0, len(quote), 0, len(text))
    if match.size >= 4:
        start = max(0, match.b - 30)
        end = min(len(text), max(start + max_len, match.b + match.size + 40))
        return text[start:min(end, start + max_len)]
    return text[:max_len]


def _parse_decimal(val) -> Decimal | None:
    if isinstance(val, bool) or val is None:
        return None
    s = _normalize_math_text(str(val)).strip()
    if not s:
        return None
    s_clean = s.replace("\u2212", "-").replace(",", "").rstrip("%").strip()
    try:
        d = Decimal(s_clean)
    except InvalidOperation:
        return None
    if not d.is_finite():
        return None
    return d


def normalize_number_str(val) -> str | None:
    """Normalize a numeric string so '90', '90.0', '-0.0' compare equal."""
    d = _parse_decimal(val)
    if d is None:
        return None
    if d == 0:
        return "0"
    normalized = d.normalize()
    s = format(normalized, "f")
    if "." in s:
        s = s.rstrip("0").rstrip(".")
    return s


def value_grounded_in_quotes(value, quotes, unit: str = "") -> bool:
    """Verify that a reports_value value (number, mean±sd, range, or approx) is grounded in its cited quote(s)."""
    if value is None:
        return False
    raw = str(value).strip()
    if not raw:
        return False
    quote_list = [q for q in (quotes or []) if isinstance(q, str) and q.strip()]
    if not quote_list:
        return False

    def _check_decimal(target: Decimal) -> bool:
        candidates = {target}
        unit_low = (unit or "").strip().lower()
        if unit_low in ("%", "percent", "percentage") or raw.endswith("%"):
            candidates.add(target / Decimal("100"))
        if "%" in " ".join(quote_list):
            candidates.add(target * Decimal("100"))
        norm_candidates = set()
        for c in candidates:
            ns = normalize_number_str(c)
            if ns is not None:
                norm_candidates.add(ns)
        for q in quote_list:
            q_math = _normalize_math_text(q)
            tokens = _NUM_RE.findall(q_math) + re.findall(r"(?<![A-Za-z0-9_])[vV](\d+(?:\.\d+)?)", q_math)
            for m in tokens:
                qm = normalize_number_str(m)
                if qm is not None and qm in norm_candidates:
                    return True
        return False

    target = _parse_decimal(raw)
    if target is not None:
        return _check_decimal(target)

    # A pair must occur as one expression, preserving its relation and order.
    number = r"[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?"
    endpoint = r"[~≈<>≤≥≲≳]*\s*(" + number + r")\s*%?"
    normalized_raw = _normalize_math_text(raw.replace(r"\pm", "±"))
    for separator in (r"(?:±|\+/-)", r"(?:to|–|—|-)"):
        pair = endpoint + r"\s*" + separator + r"\s*" + endpoint
        wanted = re.fullmatch(pair, normalized_raw, re.I)
        if wanted:
            target_pair = tuple(_parse_decimal(v) for v in wanted.groups())
            for quote in quote_list:
                normalized_quote = _normalize_math_text(quote.replace(r"\pm", "±"))
                normalized_quote = re.sub(r"[$ {}]", " ", normalized_quote)
                for match in re.finditer(r"(?<![\d.])" + pair + r"(?![\d.])", normalized_quote, re.I):
                    if tuple(_parse_decimal(v) for v in match.groups()) == target_pair:
                        return True
            return False

    def normalize_operators(text):
        return (_normalize_math_text(text).replace("<=", "≤").replace(">=", "≥").replace("~", "≈"))

    qualifier = r"([≈<>≤≥≲≳])\s*(" + number + r")"
    qualified = re.fullmatch(qualifier + r"\s*%?", normalize_operators(raw))
    if qualified:
        op, val = qualified.groups()
        return any(
            match[1] == op and _parse_decimal(match[2]) == _parse_decimal(val)
            for quote in quote_list
            for match in re.finditer(qualifier + r"(?![\d.])", normalize_operators(quote))
        )

    v_norm = norm(raw)
    if v_norm:
        pat_norm = re.compile(rf"(?<!\w){re.escape(v_norm)}(?!\w)")
        if any(pat_norm.search(norm(q)) for q in quote_list):
            return True
    pat_raw = re.compile(rf"(?<!\w){re.escape(raw.lower())}(?!\w)")
    return any(pat_raw.search(q.lower()) for q in quote_list)


# ---------------------------------------------------------------- graph
def load_graph(path):
    g = read_json(path)
    g.setdefault("nodes", [])
    g.setdefault("edges", [])
    return g


def node_index(g):
    return {n["id"]: n for n in g["nodes"]}


def edge_index(g):
    return {e["id"]: e for e in g["edges"]}


def evidence_sources(obj):
    """Distinct source_ids over an evidence list, or over a node/edge dict."""
    ev = obj.get("evidence", []) if isinstance(obj, dict) else (obj or [])
    return sorted({e.get("source_id") for e in ev if isinstance(e, dict) and e.get("source_id")})


def is_cross_paper(node_or_edge):
    return len(evidence_sources(node_or_edge.get("evidence"))) >= 2


def iter_evidence(g):
    for n in g["nodes"]:
        for e in n.get("evidence", []):
            yield ("node", n["id"], e)
    for ed in g["edges"]:
        for e in ed.get("evidence", []):
            yield ("edge", ed["id"], e)


# ---------------------------------------------------------------- output
def eprint(*a):
    print(*a, file=sys.stderr)
