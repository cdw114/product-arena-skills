"""Validate editor-declared claim spans and the local provenance of evidence."""
from collections import Counter
from pathlib import Path
import re

from polish_audit import _protected_occurrences

_CONDITION_SCOPE_BREAK = re.compile(r'(?<=[.!?])\s+(?=[A-Z])|[;。！？]|\b(?i:whereas|while|but|however)\b')


def check_claims(source, revised, entries):
    if not isinstance(entries, list):
        return {"status": "review", "errors": [{"detail": "claim_checks must be an array."}], "checked": 0}
    errors = []
    for index, entry in enumerate(entries):
        if not isinstance(entry, dict):
            errors.append({'entry': index, 'detail': 'Expected a claim object.'})
            continue
        original, final = entry.get('source_excerpt'), entry.get('revised_excerpt')
        if not isinstance(original, str) or not original or source.count(original) != 1:
            errors.append({'entry': index, 'detail': 'Source excerpt must identify exactly one claim.'})
            continue
        if not isinstance(final, str) or not final or revised.count(final) != 1:
            errors.append({'entry': index, 'detail': 'Revised excerpt must identify exactly one claim.'})
            continue
        required = entry.get("required_terms", [])
        if not isinstance(required, list):
            errors.append({"entry": index, "detail": "required_terms must be an array."})
            continue
        for term in required:
            if not isinstance(term, str) or not term or term.casefold() not in original.casefold() or term.casefold() not in final.casefold():
                errors.append({'entry': index, 'detail': 'Required claim condition missing.', 'term': term})
    return {'status': 'review' if errors else 'pass' if entries else 'not_requested', 'errors': errors,
            'checked': len(entries), 'scope': 'Literal claim spans and required conditions. Read both spans to review semantic attribution.'}


def _unique_span(text, excerpt):
    if not isinstance(excerpt, str) or not excerpt.strip():
        return None
    start = text.find(excerpt)
    if start < 0 or text.find(excerpt, start + 1) >= 0:
        return None
    return start, start + len(excerpt)


def _condition_spans(entry, source, revised):
    condition = entry.get('relocated_condition')
    anchors = entry.get('condition_anchors')
    if (entry.get('status') != 'supports' or not isinstance(condition, str) or not condition.strip()
            or not isinstance(anchors, list) or not anchors
            or any(not isinstance(term, str) or not term.strip() or term in condition for term in anchors)):
        return None
    quote = entry.get('quote')
    if not _condition_scope(quote, condition, anchors):
        return None
    locations = []
    for text, key in ((source, 'source_excerpt'), (revised, 'revised_excerpt')):
        excerpt = entry.get(key)
        claim = _unique_span(text, excerpt)
        if not claim or not _condition_scope(excerpt, condition, anchors):
            return None
        span = _unique_span(excerpt, condition)
        if not span:
            return None
        locations.append((claim[0] + span[0], claim[0] + span[1]))
    return locations


def _condition_scope(text, condition, anchors):
    return isinstance(text, str) and any(condition in clause and all(term in clause for term in anchors)
                                         for clause in _CONDITION_SCOPE_BREAK.split(text))


def check_evidence(entries, base, revised, allow_additions=False, *, source=''):
    if not isinstance(entries, list):
        return {"status": "review", "errors": [{"detail": "evidence_records must be an array."}], "checked": 0}
    errors = []
    for index, entry in enumerate(entries):
        if not isinstance(entry, dict):
            errors.append({'entry': index, 'detail': 'Expected an evidence object.'})
            continue
        status = entry.get('status')
        if status not in ('supports', 'already_applied', 'applied', 'unrelated', 'source_supported_addition'):
            errors.append({'entry': index, 'detail': 'Evidence status is missing or unsupported.'})
        try:
            path = Path(entry['path'])
            text = (base / path).read_text(encoding='utf-8-sig')
            if not entry.get('location') or not entry.get('quote') or entry['quote'] not in text:
                raise ValueError('Provide a location and a quote found in the local evidence text.')
        except (KeyError, OSError, ValueError, TypeError) as exc:
            errors.append({'entry': index, 'detail': str(exc)})
        if not entry.get('reason') or not entry.get('target'):
            errors.append({'entry': index, 'detail': 'Specify the target claim and applicability reason.'})
        if status in ('supports', 'already_applied', 'applied', 'source_supported_addition'):
            excerpt = entry.get("revised_excerpt")
            if not isinstance(excerpt, str) or not excerpt.strip() or excerpt not in revised:
                errors.append({'entry': index, 'detail': 'Evidence does not locate a revised claim.'})
        if status == 'source_supported_addition' and not allow_additions:
            errors.append({'entry': index, 'detail': 'The task has not authorized adding facts.'})
        if 'relocated_condition' in entry and not _condition_spans(entry, source, revised):
            errors.append({'entry': index, 'detail': 'A relocated condition needs the same phrase and role anchors '
                           'in a verified quotation and in each uniquely located claim excerpt.'})
    return {'status': 'review' if errors else 'pass' if entries else 'not_requested', 'checked': len(entries),
            'errors': errors, 'scope': 'Local quotations and declared applicability require editorial review.'}


def supported_numeric_changes(findings, entries, source, revised, lang, *, case_dir, generated, pdf_extracted=False):
    """Match one-sided findings to evidence records that already passed validation."""
    changes = {
        side: [span for finding in findings if finding['check'] == 'numbers' and not finding[opposite]
               for span in finding[side]]
        for side, opposite in (('source_spans', 'revised_spans'), ('revised_spans', 'source_spans'))
    }
    supported = {side: {} for side in changes}
    for index, entry in enumerate(entries):
        if not _independent_evidence(entry['path'], case_dir, generated):
            continue
        if 'relocated_condition' in entry:
            locations = _condition_spans(entry, source, revised)
            if not locations:
                continue
            before, after = locations
            removed = _within(changes['source_spans'], before)
            added = _within(changes['revised_spans'], after)
            if removed and [span['value'] for span in removed] == [span['value'] for span in added]:
                for side, spans in (('source_spans', removed), ('revised_spans', added)):
                    for span in spans:
                        supported[side].setdefault(span['start'], (index, 'condition_relocation'))
        elif entry['status'] == 'source_supported_addition':
            added = _within(changes['revised_spans'], _unique_span(revised, entry['revised_excerpt']))
            if not added:
                continue
            hits, _ = _protected_occurrences(entry['quote'], 'txt', lang, pdf_extracted=pdf_extracted)
            available = Counter(hit['value'] for hit in hits['numbers'])
            if not Counter(span['value'] for span in added) - available:
                for span in added:
                    supported['revised_spans'].setdefault(span['start'], (index, 'source_supported_addition'))
    return supported


def _independent_evidence(path, case_dir, generated):
    relative = Path(path)
    if relative.is_absolute():
        return False
    resolved = (case_dir / relative).resolve()
    return resolved.is_relative_to(case_dir) and not any(resolved.is_relative_to(target) for target in generated)


def _within(spans, bounds):
    if not bounds:
        return []
    start, end = bounds
    return [span for span in spans if start <= span['start'] and span['end'] <= end]
