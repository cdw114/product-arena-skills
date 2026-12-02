"""Verify table coordinates against raw, located rows and headings."""
from dataclasses import dataclass
import re

from np_text import normalized, search_view

_COUNTED_HEADING = re.compile(r"(?P<label>.+?)\s+\((?P<count>[1-9]\d*)\)")
_LIST_NUMBER = r"[+−–-]?\d+(?:\.\d+)?"
_NUMBER_LIST = re.compile(rf"(?P<numbers>{_LIST_NUMBER}(?:,\s*(?:and\s+)?{_LIST_NUMBER})+)\s*(?:[A-Za-zµμ°]+)?")
_NUMERIC_LABEL = re.compile(rf"{_LIST_NUMBER}(?:\s*[-−–]\s*{_LIST_NUMBER}\s*(?:ms|s|min|h|d|days?|hours?|seconds?)?)?")
_PAGE_MARKER = re.compile(r"(?m)^=== page \d+ ===$")
_DECIMAL = r"(?:\d+(?:[.·]\d+)?|[.·]\d+)(?:[eE][+−-]?\d+)?"
_ESTIMATE_UPPER = re.compile(rf"[+−-]?{_DECIMAL}\s*\+\s*{_DECIMAL}")
_LOWER_ERROR = re.compile(rf"[−-][^\S\n]*{_DECIMAL}")
_NEXT_LOWER_ERROR = re.compile(rf"\s*{_LOWER_ERROR.pattern}[^\S\n]*(?=\n|$)")
_VALUE_START = re.compile(r"^(?:[+−–-]?\d|[.·–—]+$|(?:ND|NA|N/A)$)", re.I)
_LEADER = re.compile(r"\.(?:\s*\.)+")


@dataclass(frozen=True)
class TableCell:
    row: str
    header: str
    value: str
    index: int
    row_span: tuple
    headers: tuple
    values: tuple = ()


def located_span(text, evidence):
    locator = evidence.get("locator") or {}
    span = locator.get("char_offset")
    if (isinstance(span, list) and len(span) == 2 and all(type(n) is int for n in span)
            and 0 <= span[0] < span[1] <= len(text)
            and text[span[0]:span[1]] == evidence.get("quote")):
        return tuple(span)
    return None


def _matches_label(raw, label):
    target = normalized(label)
    return normalized(raw) == target or search_view(raw, True)[0].strip() == target


def _stacked_entries(lines):
    """Keep a split upper/lower uncertainty in its original cell."""
    entries = []
    for line in lines:
        if entries and _LOWER_ERROR.fullmatch(line) and _ESTIMATE_UPPER.fullmatch(entries[-1]):
            entries[-1] += "\n" + line
        else:
            entries.append(line)
    return entries


def _rows_between(text, start, end, width, row_label):
    lines = _stacked_entries(line.strip() for line in text[start:end].splitlines() if line.strip())
    rows = []
    # In vertically extracted numeric tables, unnumbered section titles precede
    # row labels. Require complete runs of cells before advancing to a new row.
    if _NUMERIC_LABEL.fullmatch(row_label):
        # A numeric test number or time window is itself a row label. Its
        # position can be verified by complete physical rows from the header
        # through the target, after joining any split uncertainties.
        if (len(lines) % width or any(not _VALUE_START.match(line) for line in lines)
                or any(not _NUMERIC_LABEL.fullmatch(label) for label in lines[::width])):
            return None
        return [lines[i:i + width] for i in range(0, len(lines), width)]
    # A parameter label may start with digits ("100x") and end in dot
    # leaders, including leaders wrapped to their own physical line.
    def value_at(index):
        line = lines[index]
        if not _VALUE_START.match(line):
            return False
        if line[0].isdigit() and any(char.isalpha() for char in line):
            if re.search(r"\s(?:\.\s*)+$", line):
                return False
            if index + 1 < len(lines) and _LEADER.fullmatch(lines[index + 1]):
                return False
        return True

    labels, cursor = [], 0
    while cursor < len(lines):
        if not value_at(cursor):
            labels.append(lines[cursor])
            cursor += 1
            continue
        first = cursor
        while cursor < len(lines) and value_at(cursor):
            cursor += 1
        cells = lines[first:cursor]
        # A solitary period is also a valid missing-value cell. Treat it
        # as a label leader only when a complete row follows it.
        if len(cells) == width and cells[0] == ".":
            labels.append(cells.pop(0))
        if not labels or len(cells) != width - 1:
            return None
        # Section headings may precede a physical row. Count a wrapped label
        # only when its whole text is a suffix of the observed label lines.
        label = next((row_label for i in range(len(labels)) if _matches_label("\n".join(labels[i:]), row_label)),
                     labels[-1])
        rows.append([label, *cells])
        labels = []
    return rows


def _column_list_cell(text, span, headers, header_span, table):
    """Verify ragged column-major lists using all printed heading counts."""
    headings = [_COUNTED_HEADING.fullmatch(heading) for heading in headers]
    columns = [i for i, heading in enumerate(headers) if normalized(heading) == normalized(table["column"])]
    if not headings or not all(headings) or len(columns) != 1:
        return None
    boundary = _PAGE_MARKER.search(text, header_span[1])
    page_end = boundary.start() if boundary else len(text)
    # The first body entry starts on the next line after the anchored headings.
    body_start = text.find("\n", header_span[1], page_end)
    if body_start < 0 or text[header_span[1]:body_start].strip():
        return None
    lines = []
    for match in re.finditer(r"[^\n]+", text[body_start + 1:page_end]):
        line = match[0].strip()
        if line:
            offset = body_start + 1 + match.start() + len(match[0]) - len(match[0].lstrip())
            lines.append((line, offset, offset + len(line)))
    cursor = 0
    candidates = []
    for index, heading in enumerate(headings):
        if cursor >= len(lines):
            return None
        count = int(heading["count"])
        start = cursor
        if re.match(_LIST_NUMBER + r",", lines[cursor][0]):
            while cursor < len(lines) and lines[cursor][0].endswith(","):
                cursor += 1
            if cursor == len(lines):
                return None
            cursor += 1
            value = normalized(" ".join(line for line, _, _ in lines[start:cursor]))
            numbers = _NUMBER_LIST.fullmatch(value)
            if not numbers or len(re.findall(_LIST_NUMBER, numbers["numbers"])) != count:
                return None
            entries = []
        else:
            cursor += count
            entries = lines[start:cursor]
            if len(entries) != count or any(re.match(r"^(?:Table\s+\d|Figure\s+\d|\.{4,})", line)
                                            for line, _, _ in entries):
                return None

        if index != columns[0]:
            continue
        group_span = (lines[start][1], lines[cursor - 1][2])
        row = normalized(table["row"])
        label = heading["label"]
        if row == normalized(label) and span == group_span and table.get("row_occurrence", 1) == 1:
            candidates.append(TableCell(label, headers[index], text[slice(*span)], index, span, tuple(headers)))
        occurrence = 0
        for line, left, right in entries:
            if normalized(line) == row:
                occurrence += 1
                if span == (left, right) and table.get("row_occurrence", occurrence) == occurrence:
                    candidates.append(TableCell(line, headers[index], line, index, span, tuple(headers)))
    return candidates[0] if len(candidates) == 1 else None


def table_cell(evidence, text, supporting=()):
    locator = evidence.get("locator") or {}
    table = locator.get("table") or {}
    span = located_span(text, evidence)
    if not isinstance(table, dict) or not table.get("column") or not table.get("row") or not span:
        return None
    if evidence.get("fragments"):
        return None
    start = text.rfind("\n", 0, span[0]) + 1
    end = text.find("\n", span[1] - 1)
    end = end if end >= 0 else len(text)
    lines = text[start:end].splitlines()
    markdown = bool(lines and lines[0].lstrip().startswith("|"))

    def cells(line):
        line = line.strip()
        if markdown:
            return [v.strip() for v in line[1:-1].split("|")] if line.startswith("|") and line.endswith("|") else []
        return re.split(r"(?: {2,}|\t+)", line)

    def select(headers, row, preceding):
        if len(row) != len(headers) or not row or not _matches_label(row[0], table["row"]):
            return None
        columns = [i for i, name in enumerate(headers) if _matches_label(name, table["column"])]
        occurrence = 1 + sum(bool(other) and _matches_label(other[0], table["row"]) for other in preceding)
        if (len(columns) == 1 and table.get("row_occurrence", occurrence) == occurrence
                and normalized(row[columns[0]]) in normalized(evidence["quote"])):
            index = columns[0]
            if row[index].strip():
                return TableCell(table["row"], headers[index], row[index], index, (start, end), tuple(headers), tuple(row))
        return None

    vertical = len(lines) > 1 and not markdown and all(len(cells(line)) == 1 for line in lines if line.strip())
    layout = table.get("layout")
    if layout not in (None, "column_lists"):
        return None
    if "headers" in table or vertical or layout == "column_lists":
        matches = set()
        for item in supporting or ():
            header_span = located_span(text, item)
            if (not header_span or header_span[1] > start
                    or (item.get("locator") or {}).get("page") != locator.get("page")
                    or _PAGE_MARKER.search(text, header_span[0], start)):
                continue
            headings = item["quote"].splitlines()
            if headings and re.match(r"^Table\s+\d+", headings[0], re.I):
                headings = headings[1:]
            headers = table.get("headers")
            if headers is None:
                headers = [heading.strip() for heading in headings if heading.strip()]
                flat = normalized(" ".join(headings))
                grouped = re.findall(r"[^()]+\((?:n\s*=\s*\d[\d,]*|\d+%\s+CI)\)", flat, re.I)
                if grouped and normalized(" ".join(grouped)) == flat:
                    headers = [g.strip() for g in grouped]
            if (not isinstance(headers, list) or len(headers) < 2
                    or any(not isinstance(heading, str) or not heading.strip() for heading in headers[1:])
                    or not isinstance(headers[0], str)):
                continue
            # A wrapped horizontal header may be physically serialized one
            # line at a time instead of one complete column at a time.
            if not _matches_label("\n".join(headings), " ".join(headers)):
                split_headings = [cells(line) for line in headings if line.strip()]
                if (not split_headings or any(len(line) != len(headers) for line in split_headings)
                        or [normalized(" ".join(parts)) for parts in zip(*split_headings)]
                        != [normalized(heading) for heading in headers]):
                    continue
            if layout == "column_lists":
                if cell := _column_list_cell(text, span, headers, header_span, table):
                    matches.add(cell)
                continue
            if vertical:
                body = _stacked_entries(line.strip() for line in lines if line.strip())
                if not body or text[start:span[0]].strip() or text[span[1]:end].strip():
                    continue
                # A quote ending at the upper error omits part of the last cell.
                if _ESTIMATE_UPPER.fullmatch(body[-1]) and _NEXT_LOWER_ERROR.match(text, end):
                    continue
                # Test both the heading's explicit label column and a leading
                # unlabeled column. Match the complete, possibly wrapped row
                # label before binding the remaining lines as cells.
                for columns in (headers, ["", *headers]) if headers[0] else (headers,):
                    label_length = len(body) - len(columns) + 1
                    if label_length < 1 or (_NUMERIC_LABEL.fullmatch(normalized(table["row"])) and label_length != 1):
                        continue
                    row = ["\n".join(body[:label_length]), *body[label_length:]]
                    if not _matches_label(row[0], table["row"]):
                        continue
                    preceding = _rows_between(text, header_span[1], start, len(columns), normalized(table["row"]))
                    if preceding is not None and (cell := select(columns, row, preceding)):
                        matches.add(cell)
            else:
                if len(lines) != 1:
                    continue
                row = cells(lines[0])
                preceding = [cells(line) for line in text[header_span[1]:start].splitlines() if line.strip()]
                if any(len(row) != len(headers) for row in preceding):
                    continue
                if cell := select(headers, row, preceding):
                    matches.add(cell)
        return matches.pop() if len(matches) == 1 else None

    if len(lines) != 1 or len(cells(lines[0])) < 2:
        return None
    preceding = []
    cursor = start
    while cursor > 0:
        previous = text.rfind("\n", 0, cursor - 1) + 1
        row = cells(text[previous:cursor-1])
        if len(row) < 2:
            break
        preceding.insert(0, row)
        cursor = previous
    if not preceding:
        return None
    headers, *preceding = preceding
    return select(headers, cells(lines[0]), preceding)
