"""Search normalization with reversible offsets into the unchanged source text."""
from functools import lru_cache
import re
from datetime import date

LIGATURES = str.maketrans(dict(zip('ﬀﬁﬂﬃﬄﬅﬆ', ('ff', 'fi', 'fl', 'ffi', 'ffl', 'st', 'st'))))
WRAPPED_HYPHEN = re.compile(r'(?<=[A-Za-z0-9ﬀ-ﬆ])[-‐‑][^\S\n]*\n[^\S\n]*(?=[A-Za-z0-9ﬀ-ﬆ])')
HYPHENS = str.maketrans({'‐': '-', '‑': '-'})


@lru_cache(maxsize=8)
def search_view(text, join_wrapped=False):
    omitted = set()
    for match in WRAPPED_HYPHEN.finditer(text):
        left, right = text[match.start()-1], text[match.end()]
        drop_hyphen = join_wrapped and left.isalpha() and right.isalpha()
        omitted.update(range(match.start() + (not drop_hyphen), match.end()))
    chars, spans = [], []
    for index, char in enumerate(text):
        if index in omitted or char == '\u00ad':
            continue
        for value in char.translate(LIGATURES).translate(HYPHENS):
            value = ' ' if value.isspace() else value
            if value == ' ' and chars and chars[-1] == ' ':
                spans[-1] = (spans[-1][0], index + 1)
            else:
                chars.append(value)
                spans.append((index, index + 1))
    return ''.join(chars), tuple(spans)


def normalized(text):
    return search_view(str(text))[0].strip()


def evidence_text(evidence):
    fragments = evidence.get('fragments')
    return ' '.join(str(item.get('quote') or '') for item in fragments) if fragments else evidence.get('quote') or ''


def normalized_quote(evidence):
    """Apply reviewed character edits to a copy. None denotes an invalid edit."""
    if evidence.get("fragments"):
        if evidence.get("normalization_edits"):
            return None
        parts = [normalized_quote(fragment) for fragment in evidence["fragments"]]
        return None if None in parts else " ".join(parts)
    raw = evidence.get("quote") or ""
    edits = evidence.get("normalization_edits", [])
    if not isinstance(edits, list):
        return None
    pieces, position = [], 0
    for edit in edits:
        if not isinstance(edit, dict):
            return None
        start, end = edit.get("start"), edit.get("end")
        replacement, original, reason = (edit.get(key) for key in ("replacement", "original", "reason"))
        if (type(start) is not int or type(end) is not int or not position <= start < end <= len(raw)
                or raw[start:end] != original or not isinstance(replacement, str)
                or not isinstance(reason, str) or not reason.strip() or "\n" in replacement
                or not all("\ue000" <= char <= "\uf8ff" or char == "\ufffd" for char in original)
                or replacement not in ("", " ")):
            return None
        pieces.extend([raw[position:start], replacement])
        position = end
    return "".join([*pieces, raw[position:]])


MONTHS = {name.lower(): index for index, name in enumerate(
    ("January", "February", "March", "April", "May", "June", "July", "August",
     "September", "October", "November", "December"), 1)}
MONTH = "|".join(MONTHS)
YEAR = r"(?:19|20)\d{2}"
DAY = r"\d{1,2}(?!\d)"
EN_DAYS = rf"{DAY}(?:(?:\s*[,，、]\s*(?:and\s+)?|\s+and\s+){DAY})*"
CN_DAYS = rf"{DAY}(?:\s*日?\s*[、，,及和]\s*{DAY})*"
DATE_PATTERNS = [
    re.compile(rf"(?<!\d)(?P<year>{YEAR})\s*年\s*(?P<month>{DAY})\s*月"
               rf"(?:\s*(?P<days>{CN_DAYS})\s*日)?"),
    re.compile(rf"\b(?P<year>{YEAR})\s+(?P<month>{MONTH})\b(?:\s+(?P<days>{EN_DAYS}))?", re.I),
    re.compile(rf"\b(?P<month>{MONTH})\s+(?P<days>{DAY}),?\s+(?P<year>{YEAR})\b", re.I),
    re.compile(rf"(?<!\w)(?P<days>{DAY})\s+(?P<month>{MONTH})\s+(?P<year>{YEAR})\b", re.I),
    re.compile(rf"\b(?P<month>{MONTH})\s+(?P<year>{YEAR})\b", re.I),
    re.compile(rf"(?<![\d-])(?P<year>{YEAR})-(?P<month>\d{{2}})-(?P<days>\d{{2}})(?![\d-])"),
]


def date_mentions(value):
    """Return recognised dates and text with those spans blanked for numeric checks."""
    value = str(value)
    matches = sorted((m for pattern in DATE_PATTERNS for m in pattern.finditer(value)),
                     key=lambda m: (m.start(), -m.end()))
    dates, parts, position = set(), [], 0
    for match in matches:
        if match.start() < position:
            continue
        year, month = int(match["year"]), match["month"].lower()
        month = int(month) if month.isdecimal() else MONTHS[month]
        days = [int(day) for day in re.findall(r"\d+", match.groupdict().get("days") or "")] or [0]
        try:
            for day in days:
                date(year, month, day or 1)
        except ValueError:
            continue
        dates.update((year, month, day) for day in days)
        parts.extend((value[position:match.start()], " "))
        position = match.end()
    return dates, "".join([*parts, value[position:]])
