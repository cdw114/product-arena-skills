"""Validate editor-declared claim spans and the local provenance of corrections."""
from pathlib import Path


def check_claims(source, revised, entries):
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
        for term in entry.get('required_terms', []):
            if not isinstance(term, str) or not term or term.casefold() not in original.casefold() or term.casefold() not in final.casefold():
                errors.append({'entry': index, 'detail': 'Required claim condition missing.', 'term': term})
    return {'status': 'review' if errors else 'pass' if entries else 'not_requested', 'errors': errors,
            'checked': len(entries), 'scope': 'Literal claim spans and required conditions. Read both spans to review semantic attribution.'}


def check_evidence(entries, base, revised, allow_additions=False):
    errors = []
    for index, entry in enumerate(entries):
        if not isinstance(entry, dict):
            errors.append({'entry': index, 'detail': 'Expected an evidence object.'})
            continue
        status = entry.get('status')
        if status not in ('already_applied', 'applied', 'unrelated', 'source_supported_addition'):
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
        if status in ('already_applied', 'applied', 'source_supported_addition'):
            if not entry.get('revised_excerpt') or entry['revised_excerpt'] not in revised:
                errors.append({'entry': index, 'detail': 'Evidence does not locate a revised claim.'})
        if status == 'source_supported_addition' and not allow_additions:
            errors.append({'entry': index, 'detail': 'The task has not authorized adding facts.'})
    return {'status': 'review' if errors else 'pass' if entries else 'not_requested', 'checked': len(entries),
            'errors': errors, 'scope': 'Local quotations and declared applicability require editorial review.'}
