"""Recover simple displayed fractions from PyMuPDF character and rule geometry."""

from __future__ import annotations

import hashlib
import re
import unicodedata
from collections import Counter
from dataclasses import dataclass


# Some Type 1 subset encodings give math glyphs incorrect Unicode values.
# These mappings were checked against the rendered glyphs. Match the exact
# embedded font programs so a similarly named font cannot inherit the repair.
_FONT_GLYPHS = {
    "ab14c145f6e088d2c34a3f3a090c0b618b60cffa56056039fa58f6552fdbd203": {"\x01": "(", "\x03": ")"},
    "f0acd58051344a02692b556261f061ddf23bd622fada6263e167ef95564c1c42": {"\x02": "−"},
    "fc1a38a4b15891020788d5575c1a174d9ba8f06a47d31a9891e644f877d6d870": {":": "."},
}


@dataclass(frozen=True)
class _Glyph:
    index: tuple[int, int, int, int]
    text: str
    font: str
    size: float
    x: float
    y: float
    bbox: tuple[float, float, float, float]


def _bounds(boxes):
    x0, y0, x1, y1 = zip(*boxes)
    return min(x0), min(y0), max(x1), max(y1)


def _bars(page):
    for drawing in page.get_drawings():
        bounds = drawing["rect"]
        if (len(drawing["items"]) == 1 and drawing["items"][0][0] in ("l", "re")
                and 8 <= bounds.width <= 160
                and max(bounds.height, drawing.get("width") or 0) <= min(1.25, bounds.width / 18)):
            yield tuple(bounds)


def _chars(raw):
    for bi, block in enumerate(raw["blocks"]):
        for li, line in enumerate(block.get("lines", [])):
            if line["dir"][0] < 0.99:
                continue
            for si, span in enumerate(line["spans"]):
                for ci, char in enumerate(span["chars"]):
                    if not char["c"].isspace():
                        yield _Glyph((bi, li, si, ci), char["c"], span["font"], span["size"],
                                     *char["origin"], char["bbox"])


def _repaired_codes(page):
    match = {}
    for xref, _, _, font, *_ in set(map(tuple, page.get_fonts())):
        name = font.split("+", 1)[-1]
        if name in match:
            # Text spans omit the subset prefix. Duplicate names are ambiguous.
            match[name] = {}
            continue
        match[name] = {}
        if not xref:
            continue
        try:
            content = page.parent.extract_font(xref)[-1]
        except (RuntimeError, ValueError):
            continue
        if content and (known := _FONT_GLYPHS.get(hashlib.sha256(content).hexdigest())):
            match[name] = known
    return match


def _render(glyphs, baseline, em, mappings):
    out = []
    scripts = {"_": [], "^": []}

    def flush_scripts():
        for marker, stack in scripts.items():
            if stack:
                out.append(marker + "{" + "".join(stack) + "}")
                stack.clear()

    for glyph in sorted(glyphs, key=lambda item: item.x):
        char = mappings.get(glyph.font, {}).get(glyph.text, glyph.text)
        if unicodedata.category(char) in ("Cc", "Co") or char == "�":
            char = "�"
        offset = glyph.y - baseline
        if glyph.size <= 0.88 * em and abs(offset) >= 0.09 * em:
            if not out:
                return None
            scripts["_" if offset > 0 else "^"].append(char)
        else:
            flush_scripts()
            out.append(char)
    flush_scripts()
    return re.sub(r"\s*([+×*])\s*", r" \1 ", "".join(out))


def _baseline(row, em):
    base = [round(glyph.y, 1) for glyph in row if glyph.size >= 0.9 * em]
    return Counter(base).most_common(1)[0][0] if base else None


def _fraction(equals, bar, chars):
    x0, y0, x1, y1 = bar
    em = equals.size
    bar_y = (y0 + y1) / 2
    if not (-0.55 * em <= x0 - equals.bbox[2] <= 1.25 * em
            and abs(equals.y - bar_y) <= 0.53 * em and 1.2 * em <= x1 - x0 <= 17 * em):
        return None

    left = []
    previous_x = equals.x
    for glyph in sorted(chars, key=lambda item: -item.x):
        if abs(glyph.y - equals.y) > 0.6 * em or glyph.x >= equals.x - 0.02:
            continue
        if previous_x - glyph.bbox[2] > 0.6 * em:
            break
        if equals.x - glyph.x > 8 * em:
            return None
        left.append(glyph)
        previous_x = glyph.x
    if not left or not any(g.text.isalpha() for g in left) or any(g.text in "=,;!?" for g in left):
        return None
    if any(x1 <= glyph.x <= x1 + 1.25 * em and abs(glyph.y - equals.y) <= 0.42 * em for glyph in chars):
        return None

    right = [glyph for glyph in chars if x0 - 0.13 * em <= glyph.x < x1
             and glyph.bbox[2] <= x1 + 0.16 * em and glyph.x > equals.x + 0.45 * em]
    numerator = [glyph for glyph in right if bar_y - 1.45 * em <= glyph.y <= bar_y - 0.04 * em]
    denominator = [glyph for glyph in right if bar_y + 0.45 * em <= glyph.y <= bar_y + 1.35 * em]
    if not numerator or not denominator:
        return None

    num_y, den_y = _baseline(numerator, em), _baseline(denominator, em)
    if num_y is None or den_y is None or not (0.8 * em <= den_y - num_y <= 2.0 * em):
        return None
    if any(abs(g.y - den_y) > 0.48 * em for g in denominator):
        return None
    return left, numerator, denominator, num_y, den_y


def _rewrite_blocks(raw, removed):
    blocks = []
    for bi, block in enumerate(raw["blocks"]):
        if block["type"] != 0:
            blocks.append(block)
            continue
        lines = []
        for li, line in enumerate(block["lines"]):
            spans = []
            for si, span in enumerate(line["spans"]):
                remaining = [ch for ci, ch in enumerate(span["chars"]) if (bi, li, si, ci) not in removed]
                if any(not ch["c"].isspace() for ch in remaining):
                    spans.append({**span, "text": "".join(ch["c"] for ch in remaining),
                                  "bbox": _bounds(ch["bbox"] for ch in remaining), "origin": remaining[0]["origin"]})
            if spans:
                lines.append({**line, "spans": spans, "bbox": _bounds(s["bbox"] for s in spans)})
        if lines:
            blocks.append({**block, "lines": lines, "bbox": _bounds(line["bbox"] for line in lines)})
    return blocks


def recover_display_fractions(page, data):
    """Return dict-format blocks with witnessed horizontal fraction bars rendered as editable equations."""
    originals = data["blocks"]
    if any(b.get("papertrans_equation") for b in originals) or not any(
            "=" in span["text"] for b in originals for l in b.get("lines", []) for span in l["spans"]):
        return data
    bars = list(_bars(page))
    if not bars:
        return data

    try:
        import pymupdf as fitz
    except ImportError:
        import fitz

    raw = page.get_text("rawdict", flags=fitz.TEXTFLAGS_TEXT)
    glyphs = list(_chars(raw))
    equal_signs = [glyph for glyph in glyphs if glyph.text == "="]
    removed = set()
    equations = []
    mappings = None
    for bar in bars:
        matches = [(eq, match) for eq in equal_signs if (match := _fraction(eq, bar, glyphs))]
        if len(matches) != 1:
            continue
        eq, (left, nr, dr, num_y, den_y) = matches[0]
        members = [eq, *left, *nr, *dr]
        if any(g.index in removed for g in members):
            continue
        if mappings is None:
            mappings = _repaired_codes(page)
        lhs, num, den = (_render(row, y, eq.size, mappings) for row, y in ((left, eq.y), (nr, num_y), (dr, den_y)))
        if not all((lhs, num, den)):
            continue
        if any(text.count("=") for text in (lhs, num, den)):
            continue
        issue = ""
        if any("�" in text for text in (lhs, num, den)):
            issue = "unmapped_formula_glyph"
        elif any(text.count("(") != text.count(")") for text in (lhs, num, den)):
            issue = "unbalanced_formula_delimiters"
        text = f"{lhs} = \\frac{{{num}}}{{{den}}}"
        bbox = _bounds([bar, *(g.bbox for g in members)])
        span = {"text": text, "bbox": bbox, "origin": (bbox[0], eq.y), "font": eq.font, "size": eq.size, "flags": 0}
        equations.append({"type": 0, "bbox": bbox, "papertrans_equation": True,
                          "papertrans_formula_uncertain": bool(issue), "papertrans_formula_issue": issue,
                          "lines": [{"spans": [span], "bbox": bbox, "dir": (1, 0)}]})
        removed.update(g.index for g in members)
    return {**data, "blocks": _rewrite_blocks(raw, removed) + equations} if equations else data
