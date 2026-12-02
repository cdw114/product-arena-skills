"""Check explicit length limits and numbered bilingual Markdown deliverables."""
from __future__ import annotations

import re
import hashlib
import json
from pathlib import Path

from conditional_relations import bilingual_signature, relations
from polish_audit import _protected_occurrences, detect_lang, strip_markup


_COUNT_UNITS = {
    "characters": "characters",
    "characters including whitespace": "characters",
    "characters excluding whitespace": "nonspace_chars",
    "non-whitespace characters": "nonspace_chars",
    "words": "words",
    "字符": "characters",
    "非空白字符": "nonspace_chars",
}
_EXPLICIT_LIMIT = re.compile(
    r"(?:at most\s+|up to\s+|maximum(?: of)?\s+|max\s+|不超过\s*|最多\s*)?"
    r"(\d+)\s*(?:个\s*)?(.+?)\.?", re.I,
)
_PAIR_MARKER = re.compile(r"(?m)^#{2,6}[ \t]+(?P<id>[SP]\d+)[ \t]*$")
_NEGATIVE_SIGNIFICANCE = re.compile(
    r"未(?:能)?(?:达到|达)(?:统计学)?显著(?:性|差异)?|无(?:统计学)?显著差异|"
    r"\bnot\s+(?:statistically\s+)?significant\b|\bnon[- ]significant\b|"
    r"\bno\s+(?:statistically\s+)?significant\s+(?:difference|effect)s?\b|"
    r"\b(?:did not|failed to)\s+(?:reach|achieve)\s+(?:statistical\s+)?significance\b",
    re.I,
)
_POSITIVE_SIGNIFICANCE = re.compile(
    r"(?:达到|差异有)(?:统计学)?显著(?:性|差异)?|\bstatistically\s+significant\b", re.I,
)


def _compact(text: str) -> str:
    return "".join(text.split())


def check_length(text: str, fmt: str, limit, *, default_unit: str | None = None) -> dict:
    if limit is None:
        return {"status": "not_requested"}
    maximum, unit = None, None
    if isinstance(limit, dict):
        maximum, unit = limit.get("max"), limit.get("unit")
    elif type(limit) is int:
        maximum, unit = limit, default_unit
    elif isinstance(limit, str):
        m = _EXPLICIT_LIMIT.fullmatch(limit.strip())
        if m:
            maximum = int(m[1])
            unit = _COUNT_UNITS.get(m[2].strip().lower())
    if type(maximum) is not int or maximum < 0 or unit not in ("characters", "nonspace_chars", "words"):
        return {"status": "manual", "declared_limit": limit}

    plain, _ = strip_markup(text, fmt)
    plain = plain.strip()
    counts = {"characters": len(plain), "nonspace_chars": len(_compact(plain)), "words": len(plain.split())}
    actual = counts[unit]
    return {"status": "pass" if actual <= maximum else "review", "maximum": maximum, "unit": unit, "actual": actual}


def _significance(text: str) -> list[str]:
    negatives = _NEGATIVE_SIGNIFICANCE.findall(text)
    remaining = _NEGATIVE_SIGNIFICANCE.sub(" ", text)
    return ["not_significant"] * len(negatives) + ["significant"] * len(_POSITIVE_SIGNIFICANCE.findall(remaining))


_QUANTITY_ROLES = {
    "symbolic_ratio": re.compile(r"(?<![\d.])(?P<value>\d+)\s*/\s*(?P<symbol>[A-Za-zΑ-Ωα-ω])(?![A-Za-zΑ-Ωα-ω])"),
    "qubit_count": re.compile(r"(?P<value>\d+)(?:[-‑– ]qubits?\b|\s*(?:个\s*)?(?:量子比特|比特))", re.I),
    "sample_count": re.compile(r"(?P<value>\d+)(?:[-‑– ]samples?\b|\s*(?:个\s*)?样本)", re.I),
    "group": re.compile(
        r"(?:(?:\bGroup[ \t]+(?P<en>[A-Z])\b[ \t]+(?:had|reached|yielded|was|measured|received)[ \t]+)"
        r"|(?:(?P<zh>[A-Z])[ \t]*组[ \t]*(?:为|达到|测得|接受)))\s*(?P<value>[+\-−]?\d+)", re.I),
}


def _quantity_roles(text, hits):
    """Associate only recognized values with a nearby, explicit object."""
    by_start = {item["start"]: item for item in hits}
    owners = {}
    for role, pattern in _QUANTITY_ROLES.items():
        for match in pattern.finditer(text):
            start = match.start("value")
            if start in by_start:
                label = ""
                if role == "group":
                    label = (match["en"] or match["zh"]).upper()
                elif role == "symbolic_ratio":
                    label = match["symbol"]
                owners[start] = (role, label, by_start[start]["value"])
    return owners


def _pair_facts(text: str, *, pdf_extracted=False) -> dict:
    spans, _ = _protected_occurrences(text, "md", detect_lang(text), pdf_extracted=pdf_extracted)
    checks = ("numbers", "bracket_numbers", "citations", "formulas", "cross_refs", "claim_cues")
    facts = {check: [item["value"] for item in spans[check]] for check in checks}
    facts["significance"] = _significance(text)
    numbers = _quantity_roles(text, spans["numbers"])
    cues = {}
    cue_offsets = {hit["start"] for hit in spans["claim_cues"]}
    for relation in relations(text):
        signature = bilingual_signature(relation)
        if signature and set(relation["cues"]) <= cue_offsets:
            cues[relation["cues"]] = signature
    return facts, spans, numbers, cues


def _unbound(hits, positions):
    return [item["value"] for item in hits if item["start"] not in positions]


def _unambiguous_quantities(items):
    by_role = {}
    for role, label, value in items:
        by_role.setdefault((role, label), set()).add(value)
    return all(len(values) == 1 for values in by_role.values())


def _pair_disagreements(primary, translated, pdf_extracted):
    left, source_hits, source_numbers, source_relations = _pair_facts(primary, pdf_extracted=pdf_extracted)
    right, target_hits, target_numbers, target_relations = _pair_facts(translated, pdf_extracted=pdf_extracted)
    errors = []
    for check, source_items, target_items in (("quantity_binding", source_numbers, target_numbers),
                                              ("conditional_direction", source_relations, target_relations)):
        # Only align a recognized form when both languages expose the roles.
        # Missing or unresolved mappings keep the original ordered check.
        if not source_items or not target_items:
            continue
        source_values, target_values = sorted(source_items.values()), sorted(target_items.values())
        if source_values != target_values:
            errors.append({"check": check, "primary": source_values, "translation": target_values})
            continue
        if check == "quantity_binding":
            if not _unambiguous_quantities(source_values):
                continue
            left["numbers"] = _unbound(source_hits["numbers"], source_numbers)
            right["numbers"] = _unbound(target_hits["numbers"], target_numbers)
        else:
            left["claim_cues"] = _unbound(source_hits["claim_cues"], {p for pair in source_relations for p in pair})
            right["claim_cues"] = _unbound(target_hits["claim_cues"], {p for pair in target_relations for p in pair})
    errors.extend({"check": check, "primary": values, "translation": right[check]}
                  for check, values in left.items() if values != right[check])
    return errors


def sync_bilingual(manuscript: str, pair_path: Path, output: Path):
    """Materialize primary paragraphs once, retaining review state for translations."""
    data = json.loads(pair_path.read_text(encoding="utf-8-sig"))
    paragraphs = re.split(r"\n\s*\n", manuscript.strip())
    pairs = data['pairs']
    if len(pairs) != len(paragraphs) or len({p['id'] for p in pairs}) != len(pairs):
        raise ValueError("Pair count and unique IDs must match the manuscript paragraphs.")
    blocks, pending = [], []
    for pair, primary in zip(pairs, paragraphs):
        if not re.fullmatch(r"[SP]\d+", pair['id']) or not pair['translation'].strip():
            raise ValueError("Each pair needs a valid ID and a translation.")
        digest = hashlib.sha256(primary.encode('utf-8')).hexdigest()
        if pair.get('reviewed_primary_sha256') != digest:
            pending.append(pair['id'])
        pair['primary_sha256'] = digest
        blocks.append(f"## {pair['id']}\n\n{primary}\n\n{pair['translation'].strip()}")
    prefix = "<!-- translation-review-required " + " ".join(pending) + " -->\n\n" if pending else ""
    output.write_text(prefix + "\n\n".join(blocks) + "\n", encoding='utf-8')
    pair_path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding='utf-8')
    return pending


def _check_translation_choices(choices, pairs: dict, result: dict) -> None:
    if not isinstance(choices, list):
        result["errors"].append({"check": "translation_choices", "detail": "Expected a list of translation choices."})
        return
    checked = 0
    for i, entry in enumerate(choices, 1):
        fields = ("pair_id", "source_excerpt", "translated_excerpt", "reason")
        if not isinstance(entry, dict) or not all(
            isinstance(entry.get(key), str) and entry[key].strip() for key in fields
        ):
            detail = "The choice needs a pair ID, two excerpts, and a reason."
        else:
            pair = pairs.get(entry["pair_id"])
            if pair and entry["source_excerpt"] in pair[0] and entry["translated_excerpt"] in pair[1]:
                checked += 1
                continue
            detail = "The quoted excerpts were not found in both sides of the identified pair."
        result["errors"].append({"check": "translation_choices", "entry": i, "detail": detail})
    result["translation_choices_checked"] = checked


def check_bilingual(manuscript: str, path: Path, *, translation_choices=None, pdf_extracted=False) -> dict:
    result = {"status": "review", "checks": [], "errors": []}
    if path.suffix.lower() not in {".md", ".markdown"}:
        return {**result, "status": "manual", "note": "Automatic pairing covers numbered Markdown blocks."}
    try:
        text = path.read_text(encoding="utf-8-sig")
    except (OSError, ValueError):
        result["errors"].append({"check": "file", "detail": "The aligned Markdown could not be read."})
        return result
    if 'translation-review-required' in text:
        result['errors'].append({'check': 'translation_review', 'detail': 'Review translations against the changed primary paragraphs and acknowledge their hashes in the pairs file.'})
    markers = list(_PAIR_MARKER.finditer(text))
    if not markers:
        return {**result, "status": "manual", "note": "No numbered S1/P1 blocks were found for automatic pairing."}

    pairs, fragments = {}, []
    for index, marker in enumerate(markers):
        end = markers[index + 1].start() if index + 1 < len(markers) else len(text)
        label = marker["id"]
        parts = re.split(r"\n[^\S\n]*\n+", text[marker.end():end].strip())
        if label in pairs or len(parts) != 2 or not all(parts):
            result["errors"].append({"pair": label, "check": "alignment",
                                     "detail": "Each ID needs one primary paragraph and one translated paragraph."})
            continue
        primary, translated = parts
        pairs[label] = primary, translated
        fragments.append(primary)
        result["checks"].append(label)
        result["errors"].extend({"pair": label, **error}
                                for error in _pair_disagreements(primary, translated, pdf_extracted))
    if _compact("".join(fragments)) != _compact(manuscript):
        result["errors"].append({"check": "coverage", "detail": "The primary paragraphs differ from the final manuscript."})
    if translation_choices is not None:
        _check_translation_choices(translation_choices, pairs, result)
    if not result["errors"]:
        result["status"] = "pass"
    return result


if __name__ == '__main__':
    import argparse
    parser = argparse.ArgumentParser(description='Generate numbered bilingual paragraphs from a final manuscript and translation pairs.')
    parser.add_argument('--manuscript', type=Path, required=True)
    parser.add_argument('--pairs', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    pending = sync_bilingual(args.manuscript.read_text(encoding='utf-8-sig'), args.pairs, args.output)
    print(json.dumps({'translation_review_required': pending}, ensure_ascii=False))
