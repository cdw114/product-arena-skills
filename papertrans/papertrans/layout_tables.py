"""Recover the reading order of PDF tables with individually ruled cells."""
from __future__ import annotations

import re
import statistics
from bisect import bisect_right


CONTENTS_LEADER_RE = re.compile(r"(?:[.·…]\s*){5,}\s*\d+\s*$")


def bold_span(span: dict) -> bool:
    font = span.get("font", "").lower()
    return bool(span.get("flags", 0) & 16 or "bold" in font or "medi" in font or font.endswith(".b"))


def _rule_bands(drawings):
    """Group same-height rule fragments, including fine gaps between cells."""
    rules = sorted(
        (r.y0 + r.height / 2, r.x0, r.x1)
        for drawing in drawings
        if (r := drawing["rect"]).height <= 2.5 and r.width >= 25
    )
    levels = []
    for y, left, right in rules:
        if not levels or y - levels[-1][0] > 1.3:
            levels.append((y, []))
        levels[-1][1].append((left, right))
    for y, level in levels:
        group = []
        for left, right in sorted(set(level)):
            if group and left - group[-1][1] > 2.5:
                yield y, group
                group = []
            if group and left < group[-1][1] - 4:
                previous = group[-1]
                group[-1] = (previous[0], max(previous[1], right))
            else:
                group.append((left, right))
        if group:
            yield y, group


def _table_lines(text_blocks, cuts, first_y, last_y):
    """Associate each span with its actual column and each line with its baseline."""
    lines = []
    for block in text_blocks:
        for line in block.get("lines", []):
            if abs(line.get("dir", (1, 0))[1]) > 0.05:
                continue
            spans = [s for s in line["spans"] if s["text"].strip()]
            if not spans:
                continue
            baseline = max(spans, key=lambda s: s["size"])["origin"][1]
            if not first_y < baseline < last_y:
                continue
            by_column = {}
            for span in spans:
                left, _, right, _ = span["bbox"]
                if left >= cuts[0] - 2 and right <= cuts[-1] + 2:
                    col = min(len(cuts) - 2, bisect_right(cuts, left + 2) - 1)
                    by_column.setdefault(col, []).append(span)
            lines.extend((baseline, col, group) for col, group in by_column.items())
    return sorted(lines, key=lambda entry: (entry[0], entry[1], entry[2][0]["bbox"][0]))


def _compile_rows(lines, ncols, top, bottom, interior_rules, join_spans, normalize, preserve_bold):
    def render(band):
        cells = [[] for _ in range(ncols)]
        for _, col, spans in band:
            if preserve_bold:
                decorated = []
                for span in spans:
                    text = span["text"]
                    if bold_span(span):
                        text = re.sub(r"\S(?:.*\S)?", lambda m: "**" + m[0] + "**", text)
                    decorated.append({**span, "text": text})
                spans = decorated
            cells[col].append(join_spans(spans).strip())
        return [normalize(cell) for cell in cells]

    header_bottom = interior_rules[0] if interior_rules and interior_rules[0] - top <= 65 else None
    if header_bottom is None:
        first_baseline = lines[0][0]
        header_bottom = first_baseline + 3
    header = render([row for row in lines if row[0] < header_bottom])
    if sum(bool(c) for c in header) < ncols - 1:
        return []
    data = [row for row in lines if row[0] >= header_bottom]
    separators = [y for y in interior_rules if y > header_bottom]
    rows_by_band = {}
    for row in data:
        y = row[0]
        if len(separators) >= 2:
            band = bisect_right(separators, y)
        else:
            band = next((known for known in rows_by_band if abs(known - y) <= 2.5), y)
        rows_by_band.setdefault(band, []).append(row)
    rows = [render(band) for band in rows_by_band.values()]
    if len(rows) < 3 or sum(sum(bool(c) for c in row) >= 2 for row in rows) < 3:
        return []
    return [header, *rows]


def recover_segmented_rule_tables(page, blocks, text_blocks, caption_match, join_spans, normalize):
    """Group full-width sets of rules before considering individual column grids."""
    captions = []
    for block in blocks:
        text = normalize(block["lines"])
        match = caption_match.match(text)
        if match and not CONTENTS_LEADER_RE.search(text):
            captions.append((block, match[1].upper()))
    if not captions:
        return
    bands = [(y, parts) for y, parts in _rule_bands(page.get_drawings()) if len(parts) >= 2]
    for caption, label in captions:
        cap_x, _, cap_right, cap_bottom = caption["bbox"]
        for top_index, (first_y, parts) in enumerate(bands):
            left, right = parts[0][0], parts[-1][1]
            if not -2 <= first_y - cap_bottom <= 45:
                continue
            if min(cap_right, right) - max(cap_x, left) < min(60, (right - left) / 2):
                continue
            cuts = [left] + [(a[1] + b[0]) / 2 for a, b in zip(parts, parts[1:])] + [right]
            limit = min((b["bbox"][1] for b, _ in captions if b is not caption and b["bbox"][1] > first_y
                         and min(right, b["bbox"][2]) - max(left, b["bbox"][0]) >= 35),
                        default=page.rect.height)
            aligned = [
                (y, p) for y, p in bands[top_index + 1:]
                if y < limit and abs(p[-1][1] - right) <= 3 and
                all(any(abs(edge - cut) <= 3 for cut in cuts) for section in p for edge in section)
            ]
            if not aligned:
                continue
            last_y, last_parts = aligned[-1]
            if abs(last_parts[0][0] - left) > 3 or last_y - first_y < 25:
                continue
            lines = _table_lines(text_blocks, cuts, first_y, last_y)
            if not lines:
                continue
            note_style = bool(re.search(r"\bbold(?:face[d]?|ed)?\b", normalize(caption["lines"]), re.I))
            if aligned[0][0] == last_y:
                # An unruled header immediately above the first body rule.
                # The caption can precede this header by a few millimetres.
                header = _table_lines(text_blocks, cuts, cap_bottom + 2, first_y)
                if header and len({col for _, col, _ in header}) == len(cuts) - 1:
                    rows = _compile_rows([*header, *lines], len(cuts) - 1, cap_bottom, last_y,
                                         [first_y], join_spans, normalize, note_style)
                    if rows:
                        first_y = min(s["bbox"][1] for _, _, spans in header for s in spans)
                else:
                    rows = _compile_rows(lines, len(cuts) - 1, first_y, last_y, [], join_spans, normalize, note_style)
            else:
                rows = _compile_rows(lines, len(cuts) - 1, first_y, last_y, [y for y, _ in aligned[:-1]],
                                     join_spans, normalize, note_style)
            if not rows:
                continue
            consumed = []
            notes = []
            for b in blocks:
                if b is caption or b.get("table_id"):
                    continue
                bx, by, bx1, _ = b["bbox"]
                if bx < left - 3 or bx1 > right + 3:
                    continue
                if first_y - 3 <= by < last_y:
                    consumed.append(b)
                    line_boxes = b.get("_line_bboxes", [])
                    note_lines = [(line, box) for line, box in zip(b["lines"], line_boxes)
                                  if last_y - 1 <= box[1] <= last_y + 18
                                  and abs(box[0] - left) <= 8 and re.search(r"[A-Za-z]{3}", line)]
                    if note_lines:
                        last_boxes = [box for _, box in note_lines]
                        notes.append(dict(b, bbox=[min(x[0] for x in last_boxes), min(x[1] for x in last_boxes),
                                                   max(x[2] for x in last_boxes), max(x[3] for x in last_boxes)],
                                          lines=[text for text, _ in note_lines],
                                          nchars=sum(len(text) for text, _ in note_lines), table_note_id=label))
                elif 0 <= by - last_y <= 18 and abs(bx - left) <= 8 and (
                        (b.get("italic") or 0) >= 0.65 or (b.get("size") or 0) <= (caption.get("size") or 0) - 1
                ) and re.search(r"[A-Za-z]{3}", normalize(b["lines"])):
                    b["table_note_id"] = label
            if not consumed:
                continue
            text_lines = ["\t".join(row) for row in rows]
            blocks[:] = [b for b in blocks if b not in consumed]
            blocks.extend(notes)
            blocks.append(dict(consumed[0], bbox=[left, first_y, right, last_y], lines=text_lines,
                               nchars=sum(map(len, text_lines)), table_id=label,
                               table_rows=[{"cells": [{"text": c} for c in row]} for row in rows]))
            break
