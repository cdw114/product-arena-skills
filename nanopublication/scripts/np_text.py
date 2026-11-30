"""Search normalization with reversible offsets into the unchanged source text."""
from functools import lru_cache
import re

LIGATURES = str.maketrans(dict(zip('ﬀﬁﬂﬃﬄﬅﬆ', ('ff', 'fi', 'fl', 'ffi', 'ffl', 'st', 'st'))))


@lru_cache(maxsize=8)
def search_view(text, join_wrapped=False):
    omitted = set()
    for match in re.finditer(r'(?<=[A-Za-z])-\s*\n\s*(?=[A-Za-z])', text):
        omitted.update(range(match.start() if join_wrapped else match.start() + 1, match.end()))
    chars, spans = [], []
    for index, char in enumerate(text):
        if index in omitted or char == '\u00ad':
            continue
        for value in char.translate(LIGATURES):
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
