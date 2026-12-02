"""Recognize equivalent scientific notation while retaining original offsets."""
import re
_OPEN = r"(?:(?:\\\(|\$)[ \t]*)?"
_CLOSE = r"(?:[ \t]*(?:\\\)|\$))?"
_COMPARE = r"(?P<stat>[Pp])\s*(?P<operator>[<>]=?|[=≤≥≠])\s*"
_SCI = re.compile(
    r"(?<![A-Za-z0-9_.])" + _OPEN + rf"(?:{_COMPARE})?(?P<coefficient>[−+-]?(?:\d+(?:\.\d+)?|\.\d+))"
    + r"(?:[eE](?P<e_power>[−+-]?\d+)|[ \t]*"
    + _OPEN + r"(?:\\times|×)" + _CLOSE + r"[ \t]*10[ \t]*"
    + _OPEN + r"(?:\^\s*(?:\{\s*(?P<braced>[−–+-]?\d+)\s*\}|(?P<bare>[−–+-]?\d+))"
    + r"|(?P<superscript>[⁺⁻]?[⁰¹²³⁴⁵⁶⁷⁸⁹]+)|(?P<flattened>[−-]\d+)))" + _CLOSE
    + r"(?![\d⁰¹²³⁴⁵⁶⁷⁸⁹])"
)
_MATH = re.compile(r"\\\[.*?\\\]|\\\(.*?\\\)|\$\$.*?\$\$|(?<!\\)\$[^$\n]*\$|"
                   r"\\begin\{(?P<env>equation\*?|align\*?|gather\*?|multline\*?)\}.*?\\end\{(?P=env)\}", re.S)
_SUPERSCRIPT = str.maketrans("⁺⁻⁰¹²³⁴⁵⁶⁷⁸⁹", "+-0123456789")
_SIGNS = str.maketrans("−–", "--")


def scientific_occurrences(text, *, pdf_extracted=False):
    math_spans = [match.span() for match in _MATH.finditer(text)]
    for match in _SCI.finditer(text):
        if match["flattened"] and (not pdf_extracted or not match["stat"]):
            continue
        if any(match.start() < end and start < match.end() and
               not (match.start() <= start and end <= match.end()) for start, end in math_spans):
            continue
        coefficient = match["coefficient"].translate(_SIGNS).lstrip("+")
        coefficient = re.sub(r"^(-?)\.", r"\g<1>0.", coefficient)
        power = (match["e_power"] or match["braced"] or match["bare"] or match["flattened"]
                 or match["superscript"].translate(_SUPERSCRIPT))
        exponent = int(power.translate(_SIGNS))
        operator = {"<=": "≤", ">=": "≥"}.get(match["operator"], match["operator"])
        yield {"start": match.start(), "end": match.end(), "text": match.group(),
               "value": ("P" + operator if operator else "") + coefficient + "e" + str(exponent),
               "rule": "pdf-flattened-p-exponent" if match["flattened"] else "scientific-notation/v2"}


_REFS = r"[1-9]\d{0,3}(?:[ \t]*[,，][ \t]*[1-9]\d{0,3})*"
_SUP_CITE = re.compile(rf"(?:\^\{{(?P<caret>{_REFS})\}}|<sup>[ \t]*(?P<html>{_REFS})[ \t]*</sup>"
                       rf"|\\\(\^\{{(?P<tex>{_REFS})\}}\\\)|(?P<unicode>[¹²³⁴⁵⁶⁷⁸⁹][⁰¹²³⁴⁵⁶⁷⁸⁹]*(?:[,，] *[¹²³⁴⁵⁶⁷⁸⁹][⁰¹²³⁴⁵⁶⁷⁸⁹]*)*))")
_FLAT_CITE = re.compile(
    r"(?:\b(?:elsewhere|previous(?: studies| work)?|earlier studies|prior work)|"
    r"文献|既有方法|此前研究|既有研究|已有研究)[ \t]*(?P<ids>[1-9]\d{0,3}(?:[,，][ \t]*[1-9]\d{0,3})+)"
    r"(?!\d|\.\d)(?=[ \t]*[,，.;；。)]|[ \t]*$)", re.I | re.M)


def numeric_citations(text, *, pdf_extracted=False):
    for match in _SUP_CITE.finditer(text):
        refs = next(value for value in match.groups() if value is not None).translate(_SUPERSCRIPT)
        yield match.span(), re.sub(r"\s+", "", refs).replace("，", ","), "numeric-superscript"
    if pdf_extracted:
        for match in _FLAT_CITE.finditer(text):
            yield match.span("ids"), re.sub(r"\s+", "", match["ids"]).replace("，", ","), "pdf-flattened-citations"
