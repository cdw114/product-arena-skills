"""Check an agent-written result and its deck against actual inputs. Never synthesize scientific answers."""
from pathlib import Path
import sys, json, hashlib, fnmatch

sys.path.insert(0, str(Path(__file__).resolve().parent))
from deck import parse_contract, ENV_PARTIAL_HINTS


def load(p):
    return json.loads(Path(p).read_text(encoding='utf-8-sig'))


def digest(p):
    return hashlib.sha256(Path(p).read_bytes()).hexdigest()


def _matches_type(val, tname):
    t = str(tname or '').lower()
    if t in ('string', 'str', 'file', 'path', 'filepath', 'artifact'):
        return isinstance(val, str)
    if t in ('array', 'list'):
        return isinstance(val, list)
    if t in ('object', 'dict'):
        return isinstance(val, dict)
    if t in ('integer', 'int'):
        return isinstance(val, int) and not isinstance(val, bool)
    if t in ('number', 'float'):
        return isinstance(val, (int, float)) and not isinstance(val, bool)
    if t in ('boolean', 'bool'):
        return isinstance(val, bool)
    return True


def _is_env_partial_render(r):
    if r.get('status') != 'partial' or r.get('pdf_sha256'):
        return False
    if r.get('renderer_missing'):
        return True
    iss = r.get('issues') or []
    if not iss:
        return False
    return all(isinstance(x, str) and any(h in x.lower() for h in ENV_PARTIAL_HINTS) for x in iss)


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    strict_render = '--strict-render' in argv
    pos = [a for a in argv if a != '--strict-render']
    if len(pos) < 2:
        sys.exit('Usage: python3 -B verify.py CASE_JSON OUT_DIR [--strict-render]')

    case_path, out = Path(pos[0]), Path(pos[1])
    errors = []
    warnings = []

    def err(ok, msg):
        if not ok:
            errors.append(msg)

    if not case_path.exists():
        print(json.dumps({'status': 'fail', 'errors': [f'case file not found: {case_path}'], 'warnings': [], 'review': [f'case file not found: {case_path}']}, ensure_ascii=False, indent=2))
        return 1

    case = load(case_path)
    contract = parse_contract(case)
    result_path = out / 'result.json'
    ev_path = out / 'evidence.json'

    result = None
    if result_path.exists():
        try:
            result = load(result_path)
            if not isinstance(result, dict):
                errors.append('result.json must be a JSON object')
                result = None
        except Exception as e:
            errors.append(f'invalid result.json: {e}')
    else:
        errors.append('missing result.json')

    ev = None
    if ev_path.exists():
        try:
            ev = load(ev_path)
            if not isinstance(ev, dict):
                errors.append('evidence.json must be a JSON object')
                ev = None
        except Exception as e:
            errors.append(f'invalid evidence.json: {e}')
    else:
        errors.append('missing evidence.json')

    # 1. Contract compliance checks
    if isinstance(result, dict):
        err('case_id' in case and result.get('case_id') == case['case_id'], 'case_id missing or changed')

        if contract['free_text']:
            warnings.append('read free-text output_contract and compare by hand')
        else:
            for key in contract['required_keys']:
                err(key in result, 'missing contract key: ' + key)
                if key in result:
                    err(result[key] not in (None, ''), 'empty contract field: ' + key)

            props = contract.get('properties', {})
            for key, pspec in props.items():
                if key not in result or not isinstance(pspec, dict):
                    continue
                val = result[key]
                if 'const' in pspec:
                    err(val == pspec['const'], f'contract const mismatch for {key}: expected {pspec["const"]}')
                if 'enum' in pspec and isinstance(pspec['enum'], list):
                    err(val in pspec['enum'], f'contract enum mismatch for {key}: {val} not in {pspec["enum"]}')
                if 'type' in pspec:
                    err(_matches_type(val, pspec['type']), f'contract type mismatch for {key}: expected {pspec["type"]}')
                if str(pspec.get('type', '')).lower() in ('file', 'path', 'filepath', 'artifact') and isinstance(val, str):
                    p_obj = Path(val)
                    exists = (out / val).is_file() or p_obj.is_file()
                    err(exists, f'declared contract file missing for {key}: {val}')

            if contract.get('status_enum') and 'status' in result:
                err(result['status'] in contract['status_enum'], f"invalid status '{result['status']}' (allowed: {contract['status_enum']})")

            if contract.get('allowed_keys') is not None:
                extra_keys = sorted(set(result.keys()) - set(contract['allowed_keys']))
                err(not extra_keys, f'disallowed extra top-level keys: {extra_keys}')

        # Verify file-path-like values in result.json exist on disk
        for fk, fv in result.items():
            if not isinstance(fv, str) or not fv.strip():
                continue
            if fk.endswith('_path') or fk in ('deliverable_pptx', 'pptx_path', 'deck_path', 'presentation_path', 'output_pptx', 'pdf_path', 'rendered_pdf'):
                p_obj = Path(fv)
                exists = (out / fv).is_file() or p_obj.is_file()
                err(exists, f'referenced artifact missing for {fk}: {fv}')

        # Verify contract expected_files exist and are non-empty
        for ef in contract.get('expected_files', []):
            if any(ch in ef for ch in ('*', '?', '[')):
                matched = [p for p in out.rglob('*') if p.is_file() and fnmatch.fnmatch(str(p.relative_to(out)).replace('\\', '/'), ef)]
                err(bool(matched) and all(p.stat().st_size > 0 for p in matched), f'expected file pattern missing or empty: {ef}')
            else:
                fp = out / ef
                err(fp.is_file() and fp.stat().st_size > 0, f'expected deliverable missing or empty: {ef}')

    # 2. Evidence & PPTX deliverable integrity checks
    deck_name = 'deck.pptx'
    if isinstance(ev, dict):
        deck_name = ev.get('deck_filename', 'deck.pptx')
        deck_path = out / deck_name
        err(ev.get('case_id') == case.get('case_id'), 'plan case_id mismatch')
        if contract.get('deliverable_filename'):
            want_name = contract['deliverable_filename'].replace('\\', '/').lstrip('/')
            err(deck_name == want_name or (out / want_name).is_file(), f'deliverable filename mismatch: built {deck_name}, contract expects {want_name}')
        if deck_path.is_file():
            err(digest(deck_path) == ev.get('deck_sha256'), f'{deck_name} differs from evidence')
        else:
            errors.append(f'missing built presentation: {deck_name}')
        err(bool(ev.get('inputs')), 'no input hashes')
        errors.extend(ev.get('flags', []))

        for p in ev.get('pages', []):
            k = str(p['page']) + ' '
            errors.extend(k + f for f in p.get('flags', []))
            for field in ('sources', 'notes', 'claim'):
                err(bool(p.get(field)), k + 'missing ' + field)
            # Non-blocking advisories aligned with deck.py build
            for adv_field in ('changes', 'uncertainty'):
                if not str(p.get(adv_field) or '').strip():
                    warnings.append(k + 'missing ' + adv_field)
            for v in p.get('visuals', []):
                err(bool(v.get('source') and v.get('caption')), k + 'visual missing source or caption')

    # 3. Render & preview parity checks (honest partial degradation vs stale/tampered export)
    render_status = 'missing'
    render_path = out / 'render.json'
    honest_partial_status = isinstance(result, dict) and str(result.get('status', '')).lower() in ('partial', 'needs_review', 'degraded')

    if render_path.exists() and isinstance(ev, dict):
        r = load(render_path)
        render_status = r.get('status', 'unknown')
        err(r.get('deck_sha256') == ev.get('deck_sha256'), 'stale export: deck_sha256 mismatch')
        pdf_name = r.get('pdf_filename') or ev.get('pdf_filename') or str(Path(deck_name).with_suffix('.pdf')).replace('\\', '/')

        if _is_env_partial_render(r) and not strict_render:
            warnings.append('render partial (' + '; '.join(str(x) for x in r.get('issues', [])) + '): editable PPTX verified, PDF/PNG previews unavailable')
            if isinstance(result, dict) and 'status' in result and not honest_partial_status:
                errors.append(f"dishonest result status '{result.get('status')}': render is partial due to missing renderer")
        else:
            errors.extend(str(x) for x in r.get('issues', []))
            pdf_path = out / pdf_name
            err(pdf_path.is_file() and digest(pdf_path) == r.get('pdf_sha256'), f'missing/stale PDF: {pdf_name}')
            err(len(r.get('pages', [])) == len(ev.get('pages', [])), 'review preview count')
            for p in r.get('pages', []):
                f = out / p['preview']
                err(f.is_file() and digest(f) == p.get('sha256'), 'preview ' + f.name + ' missing/changed')
    elif isinstance(ev, dict):
        if honest_partial_status and not strict_render:
            warnings.append('no render log (render not executed); result honestly marked partial')
        else:
            errors.append('no render log')

    if errors:
        overall = 'fail'
    elif render_status == 'partial' or render_status == 'missing':
        overall = 'partial'
    else:
        overall = 'pass'

    payload = {
        'status': overall,
        'errors': errors,
        'warnings': warnings,
        'review': errors,
        'render_status': render_status,
        'contract': {
            'required_keys': contract['required_keys'],
            'expected_files': contract['expected_files'],
            'deliverable_filename': contract['deliverable_filename'],
        },
        'note': 'Structural and contract verification only. Confirm scientific sources and inspect rendered pages.',
    }
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    return 1 if errors else 0


if __name__ == '__main__':
    raise SystemExit(main())
