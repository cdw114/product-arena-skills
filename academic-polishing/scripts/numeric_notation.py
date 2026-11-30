"""Recognize equivalent scientific notation while retaining original offsets."""
import re
from decimal import Decimal


_OPEN = r"(?:\\\(|\$)?\s*"
_CLOSE = r"\s*(?:\\\)|\$)?"
_SCI = re.compile(
    _OPEN + r"(?P<p>[Pp]\s*=\s*)?(?P<coefficient>\d+(?:\.\d+)?)\s*"
    + _OPEN + r"(?:\\times|×)" + _CLOSE + r"\s*10\s*"
    + _OPEN + r"(?:\^\s*\{?\s*(?P<exponent>[−–+-]?\d+)\s*\}?|(?P<superscript>[⁺⁻]?[⁰¹²³⁴⁵⁶⁷⁸⁹]+))" + _CLOSE
)


def scientific_occurrences(text):
    math_spans = list(re.finditer(r"\\\(.*?\\\)|\$(?!\$).*?\$", text, re.S))
    for match in _SCI.finditer(text):
        if any(span.start() < match.start() < span.end() for span in math_spans):
            continue
        coefficient = str(Decimal(match['coefficient']).normalize())
        power = match['exponent'] or match['superscript'].translate(str.maketrans('⁺⁻⁰¹²³⁴⁵⁶⁷⁸⁹', '+-0123456789'))
        exponent = int(power.replace('−', '-').replace('–', '-'))
        yield {"start": match.start(), "end": match.end(), "text": match.group(),
               "value": ("P=" if match['p'] else "") + coefficient + "e" + str(exponent),
               "rule": "scientific-notation/v1"}
