"""Extract explicit driver/outcome clauses without discarding their argument roles."""
import re


_DIRECTION = r"increas(?:e[ds]?|ing)|decreas(?:e[ds]?|ing)|rise[sn]?|rose|falls?|fell"
_SUBJECT = r"[A-Za-z][\w-]*(?:[ \t]+[\w-]+){0,7}?"
_EXPECTED = r"(?:we expect(?: that)?[,]?\s+)?"
_EN = (
    re.compile(
        rf"\b(?P<outcome>{_SUBJECT})\s+(?P<modal>to|will|may|might|is expected to|are expected to)?\s*"
        rf"(?P<effect>{_DIRECTION})\s+as\s+(?P<driver>{_SUBJECT})\s+(?P<trend>{_DIRECTION})\b", re.I),
    re.compile(
        rf"\bas\s+(?P<driver>{_SUBJECT})\s+(?P<trend>{_DIRECTION}),\s*{_EXPECTED}"
        rf"(?P<outcome>{_SUBJECT})\s+(?P<modal>will|may|might|is expected to|are expected to)?\s*"
        rf"(?P<effect>{_DIRECTION})\b", re.I),
)
_ZH_DIRECTION = r"降低|下降|减小|减少|增加|上升|升高|提高|增长"
_ZH = re.compile(
    rf"(?P<outcome>[\u3400-\u9fff]{{1,14}}?)(?:预计将|预计会|可能|将|会)?"
    rf"随(?:着)?(?P<driver>[\u3400-\u9fff]{{1,14}}?)(?:的)?(?P<trend>{_ZH_DIRECTION})"
    rf"而(?P<effect>{_ZH_DIRECTION})")
_ROLES = {
    "error rates": "误差率", "error rate": "误差率", "误差率": "误差率", "错误率": "误差率",
    "their importance": "重要性", "its importance": "重要性", "importance": "重要性",
    "其重要性": "重要性", "重要性": "重要性",
    "temperature": "温度", "温度": "温度", "pressure": "压力", "压力": "压力",
    "concentration": "浓度", "浓度": "浓度", "resistance": "电阻", "电阻": "电阻",
}


def _direction(word):
    word = word.lower()
    if word.startswith(("decreas", "fall")) or word in ("fell", "降低", "下降", "减小", "减少"):
        return "decrease"
    return "increase"


def _subject(word):
    return re.sub(r"^the\s+", "", " ".join(word.lower().split()))


def relations(text):
    """Return argument names, both directions, and the original cue offsets."""
    candidates = []
    for pattern in (*_EN, _ZH):
        for match in pattern.finditer(text):
            groups = match.groupdict()
            outcome = _subject(groups["outcome"])
            # Unwrap the expectation frame picked up by a postposed clause.
            frame = re.search(r"\bwe expect(?: that)?\s+", outcome)
            if frame:
                outcome = outcome[frame.end():]
            outcome = re.sub(r"^.*(?:预计|预期|认为)", "", outcome) or outcome
            driver = _subject(groups["driver"])
            if not outcome or re.search(r"\b(?:not|never|no)\b", outcome + " " + driver):
                continue
            candidates.append({
                "range": match.span(),
                "cues": (match.start("trend"), match.start("effect")),
                "signature": (driver, _direction(groups["trend"]), outcome, _direction(groups["effect"])),
            })
    return sorted(candidates, key=lambda relation: relation["range"])


def bilingual_signature(relation):
    driver, trend, outcome, effect = relation["signature"]
    if driver in _ROLES and outcome in _ROLES:
        return _ROLES[driver], trend, _ROLES[outcome], effect
    return None
