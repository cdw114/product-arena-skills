"""Recognize a few equivalent English reporting constructions within a paragraph."""
from __future__ import annotations

from collections import defaultdict
import re

from conditional_relations import relations


_REPORT = r"(?:shows?|presents?|reports?)"
_REPORT_IN = r"(?:(?:is|are|was|were)\s+(?:shown|presented|reported)|appears?)\s+in"
_OBJECT = r"(?:the\s+)?(?P<object>[\w-]+(?:\s+[\w-]+)*)"
_PARAGRAPH_BREAK = re.compile(r"\n[^\S\n]*\n+")
_SENTENCE_BREAK = re.compile(r"(?<=[!?。！？])\s*|(?<=\.)\s+(?=[A-Z\u4e00-\u9fff])")
_CLAUSE_BREAK = re.compile(r"[,;!?。！？]|\.(?!\d)")

_METRIC = r"(?:(?:mean|median|average)\s+)?(?:(?:test|validation|training)\s+)?(?:error\s+rates?|success\s+rates?|scores?|accurac(?:y|ies)|yields?)"
_NAME = r"(?:Group\s+[A-Z0-9]+|[A-Z][A-Za-z0-9-]*)"
_VALUE = r"\d+(?:\.\d+)?\s*%"
_VERB = r"(?:obtains?|achieves?|yields?|records?|reaches?|had|has|have)"
_SEPARATORS = re.compile(r"\s*,\s*(?:and\s+)?|\s+and\s+", re.I)
_LABEL_FIRST = re.compile(
    rf"(?:(?i:the)\s+)?(?P<label>{_NAME})\s+(?i:{_VERB})\s+"
    rf"(?:(?i:a\s+(?P<metric>{_METRIC})\s+of)\s+)?(?P<value>{_VALUE})"
)
_VALUE_FIRST = re.compile(rf"(?P<value>{_VALUE})\s+(?i:for\s+(?:the\s+)?)(?P<label>{_NAME})")
_REPORT_LIST = re.compile(rf"^(?i:(?:the\s+)?(?P<metric>{_METRIC})\s+(?:are|were)\s+)")
_CONTEXT_PREFIX = r"(?:using|with|under|after|before|on|in|during|according to)\s+"
_MOVED_CONTEXT = (
    re.compile(rf"^(?P<detail>{_CONTEXT_PREFIX}[^,;:]+),[ \t]*(?P<body>[^,;:]+?)$", re.I),
    re.compile(rf"^(?P<body>[^,;:]+?),?[ \t]+(?P<detail>{_CONTEXT_PREFIX}[^,;:]+)$", re.I),
)
_TRAILING_REFERENCE = re.compile(
    r"(?:\s+\((?:see\s+)?(?:(?:Extended Data|Supplementary)\s+)?"
    r"(?:Figs?\.|Figures?|Tables?|Eqs?\.|Equations?)\s+[^()\n]+\))+$", re.I,
)


def _ranges(text: str, separator: re.Pattern) -> list[tuple[int, int]]:
    bounds = [m.span() for m in separator.finditer(text)]
    return list(zip([0, *(end for _, end in bounds)], [*(start for start, _ in bounds), len(text)]))


def _object_key(text: str) -> str:
    return re.sub(r"^the\s+", "", " ".join(text.lower().split()))


def _figure_claim(paragraph: str, start: int, end: int) -> str | None:
    before = _CLAUSE_BREAK.split(paragraph[:start])[-1].strip()
    after = _CLAUSE_BREAK.split(paragraph[end:], maxsplit=1)[0].strip()
    if not after:
        match = re.fullmatch(rf"{_OBJECT}\s+{_REPORT_IN}\s*(?:the\s+)?", before, re.I)
    elif not before:
        match = re.fullmatch(rf"{_REPORT}\s+{_OBJECT}", after, re.I)
    else:
        return None
    return _object_key(match["object"]) if match else None


def _comparison(sentence: str) -> tuple | None:
    body = sentence.strip().rstrip(".")
    body = re.sub(r"^Ultimately,\s+", "", body, flags=re.I)
    title = _REPORT_LIST.match(body)
    metric = title["metric"] if title else None
    items = _SEPARATORS.split(body[title.end():] if title else body)
    if len(items) < 2:
        return None

    pairs = []
    for item in items:
        match = (_VALUE_FIRST if title else _LABEL_FIRST).fullmatch(item.strip())
        if not match:
            return None
        if not title and match["metric"]:
            if metric and metric.lower().rstrip("s") != match["metric"].lower().rstrip("s"):
                return None
            metric = match["metric"]
        if not metric:
            return None
        pairs.append((_object_key(match["label"]), re.sub(r"\s+", "", match["value"])))
    if len({label for label, _ in pairs}) != len(pairs):
        return None
    return metric.lower().rstrip("s"), tuple(sorted(pairs))


def _moved_context(sentence):
    body = sentence.rstrip().rstrip(".!?").strip()
    skip = len(sentence) - len(sentence.lstrip())
    # A terminal figure or table pointer belongs to the unchanged claim.
    reference = _TRAILING_REFERENCE.search(body)
    reference_text = reference.group() if reference else ""
    if reference:
        body = body[:reference.start()]
    for pattern in _MOVED_CONTEXT:
        match = pattern.fullmatch(body)
        if match and len(match["body"].split()) >= 3:
            parts = (match["body"], match["detail"], reference_text)
            signature = tuple(" ".join(part.casefold().split()) for part in parts)
            return signature, (skip + match.start("detail"), skip + match.end("detail"))
    return None


def _claims(text: str, hits: dict) -> dict:
    proofs = {check: defaultdict(list) for check in ("cross_refs", "numbers", "citations", "bracket_numbers", "claim_cues")}
    cue_offsets = {h["start"] for h in hits["claim_cues"]}
    for index, (start, end) in enumerate(_ranges(text, _PARAGRAPH_BREAK)):
        paragraph = text[start:end]
        references = [h for h in hits["cross_refs"] if start <= h["start"] < end]
        for order, ref in enumerate(references):
            claim = _figure_claim(paragraph, ref["start"] - start, ref["end"] - start)
            if claim:
                proofs["cross_refs"][(index, order, ref["value"], claim)].append({ref["start"]})

        comparison_order = 0
        for left, right in _ranges(paragraph, _SENTENCE_BREAK):
            sentence = paragraph[left:right]
            signature = _comparison(sentence)
            if signature:
                values = [h for h in hits["numbers"] if start + left <= h["start"] < start + right]
                if len(values) == len(signature[1]):
                    proofs["numbers"][(index, comparison_order, signature)].append({h["start"] for h in values})
                comparison_order += 1
            context = _moved_context(sentence)
            if context:
                signature, (begin, end_part) = context
                for check in ("numbers", "citations", "bracket_numbers"):
                    occurrences = [h for h in hits[check]
                                   if start + left + begin <= h["start"] and h["end"] <= start + left + end_part]
                    if occurrences:
                        key = (index, "context", signature, tuple(h["value"] for h in occurrences))
                        proofs[check][key].append({h["start"] for h in occurrences})
        for relation in relations(paragraph):
            offsets = {start + offset for offset in relation["cues"]}
            if offsets <= cue_offsets:
                # Protect only the two cues attached to these arguments.
                proofs["claim_cues"][(index, relation["signature"])].append(offsets)
    return proofs


def aligned_occurrences(source: str, revised: str, source_hits: dict, revised_hits: dict) -> dict:
    """Return matched positions only for fully recognized, equivalent reporting constructions."""
    source_proofs = _claims(source, source_hits)
    revised_proofs = _claims(revised, revised_hits)
    aligned = {}
    for check, known in source_proofs.items():
        before, after = set(), set()
        for key in known.keys() & revised_proofs[check].keys():
            if len(known[key]) == len(revised_proofs[check][key]) == 1:
                before.update(known[key][0])
                after.update(revised_proofs[check][key][0])
        aligned[check] = before, after
    return aligned
