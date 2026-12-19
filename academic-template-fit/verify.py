"""Check an agent-written result, template fidelity, and deck against actual inputs. Never synthesize scientific answers."""
from pathlib import Path
import sys, json, hashlib, fnmatch

sys.path.insert(0, str(Path(__file__).resolve().parent))
from deck import parse_contract, discover_inputs, ENV_PARTIAL_HINTS, check_template_fidelity, pkg, slides, related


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
    if r.get('pdf_sha256'):
        return False
    if r.get('renderer_unavailable') or r.get('renderer_missing') or r.get('status') == 'renderer_unavailable':
        return True
    if r.get('status') != 'partial':
        return False
    iss = r.get('issues') or []
    if not iss:
        return False
    return all(isinstance(x, str) and any(h in x.lower() for h in ENV_PARTIAL_HINTS) for x in iss)


def _resolve_template_path(explicit_tmpl, case, case_path, ev, out):
    candidates = []
    if explicit_tmpl:
        candidates.append(Path(explicit_tmpl))
    if isinstance(ev, dict):
        tf = ev.get('template_fidelity') or {}
        if tf.get('template_path'):
            candidates.append(Path(tf['template_path']))
    if isinstance(case, dict) and case.get('template'):
        tp = Path(case['template'])
        candidates.append(tp if tp.is_absolute() else case_path.parent / tp)
    replay_path = out / 'replay.json'
    if replay_path.is_file():
        try:
            rp = load(replay_path)
            if isinstance(rp, dict) and rp.get('template'):
                tp = Path(rp['template'])
                candidates.extend([tp, case_path.parent / tp, out.parent / tp])
        except Exception:
            pass
    try:
        discovered = discover_inputs(case_path, inspect_decks=False)
        if discovered.get('target_template'):
            candidates.append(Path(discovered['target_template']))
    except Exception:
        pass
    for c in candidates:
        if c and c.is_file():
            return c.resolve()
    return None


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    strict_render = False
    explicit_tmpl = None
    pos = []
    i = 0
    while i < len(argv):
        if argv[i] == '--strict-render':
            strict_render = True
            i += 1
        elif argv[i] == '--template' and i + 1 < len(argv):
            explicit_tmpl = argv[i + 1]
            i += 2
        else:
            pos.append(argv[i])
            i += 1

    if len(pos) < 2:
        sys.exit('Usage: python3 -B verify.py CASE_JSON OUT_DIR [--template TEMPLATE.pptx] [--strict-render]')

    case_path, out = Path(pos[0]), Path(pos[1])
    errors = []
    warnings = []

    def err(ok, msg):
        if not ok:
            errors.append(msg)

    if not case_path.exists():
        msg = f'case file not found: {case_path}'
        print(json.dumps({'status': 'fail', 'errors': [msg], 'warnings': [], 'review': [msg]}, ensure_ascii=False, indent=2))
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
        if contract.get('allowed_keys') is None or 'case_id' in contract['allowed_keys']:
            err('case_id' in case and result.get('case_id') == case['case_id'], 'case_id missing or changed')

        if contract['free_text']:
            warnings.append('read free-text output_contract and compare by hand')
        else:
            for key in contract['required_keys']:
                err(key in result, 'missing contract key: ' + key)
                if key in result:
                    val = result[key]
                    # Legal empty lists (e.g. exceptions:[], warnings:[], omissions:[], uncertainty:[]) are valid populated values
                    is_empty = (val is None) or (isinstance(val, str) and not val.strip())
                    err(not is_empty, 'empty contract field: ' + key)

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
        path_keys = (
            'deliverable_pptx', 'pptx_path', 'deck_path', 'presentation_path',
            'output_pptx', 'pdf_path', 'rendered_pdf', 'editable_source', 'presentation',
        )
        for fk, fv in result.items():
            if fk == 'export_artifact':
                if isinstance(fv, str) and fv.strip() and not fv.strip().lower().startswith('renderer_unavailable'):
                    p_obj = Path(fv)
                    exists = (out / fv).is_file() or p_obj.is_file()
                    err(exists, f'referenced artifact missing for {fk}: {fv}')
                elif isinstance(fv, dict):
                    pp_val = fv.get('pdf_path')
                    if isinstance(pp_val, str) and pp_val.strip():
                        p_obj = Path(pp_val)
                        exists = (out / pp_val).is_file() or p_obj.is_file()
                        err(exists, f'referenced artifact missing for export_artifact.pdf_path: {pp_val}')
                    elif strict_render:
                        errors.append('strict-render: export_artifact has no pdf_path')
                continue
            if not isinstance(fv, str) or not fv.strip():
                continue
            if fk.endswith('_path') or fk in path_keys:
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

    # 2. Evidence, PPTX integrity, and live template master/layout/theme SHA-256 fidelity check
    deck_name = 'deck.pptx'
    blocking_build_flags = []
    template_fidelity_out = {'checked': False, 'ok': None}

    if isinstance(ev, dict):
        deck_name = ev.get('deck_filename', 'deck.pptx')
        deck_path = out / deck_name
        err(ev.get('case_id') == case.get('case_id'), 'plan case_id mismatch')
        want_deliv = contract.get('deliverable_filename')
        if not want_deliv:
            try:
                want_deliv = discover_inputs(case_path, inspect_decks=False).get('deliverable_filename')
            except Exception:
                want_deliv = None
        if want_deliv:
            want_name = want_deliv.replace('\\', '/').lstrip('/')
            err(deck_name == want_name or (out / want_name).is_file(), f'deliverable filename mismatch: built {deck_name}, contract expects {want_name}')
            if deck_name != want_name and (out / want_name).is_file():
                err(digest(out / want_name) == ev.get('deck_sha256'), f'{want_name} differs from evidence')
        if deck_path.is_file():
            err(digest(deck_path) == ev.get('deck_sha256'), f'{deck_name} differs from evidence')
            # Zero duplicate ZIP entry check + zero placeholder text scan + XML table/picture readback counts
            slide_xml_tbl_counts = {}
            slide_xml_pic_counts = {}
            try:
                import zipfile, re as _re, xml.etree.ElementTree as _ET
                with zipfile.ZipFile(deck_path, 'r') as _zf:
                    _names = _zf.namelist()
                    if len(_names) != len(set(_names)):
                        dups = sorted({n for n in _names if _names.count(n) > 1})
                        errors.append(f'corrupt OOXML duplicate ZIP entries: {dups}')
                    _ph_re = _re.compile(r'(?:refine\s+via|plan_patch\.json|replace\s+via|grounded\s+summary\s+point|skeleton\s+slide|\bTODO\b|\bTBD\b|\[placeholder|待补充|待补全)', _re.IGNORECASE)
                    for _n in _names:
                        if (_n.startswith('ppt/slides/slide') or _n.startswith('ppt/notesSlides/notesSlide')) and _n.endswith('.xml'):
                            _root = _ET.fromstring(_zf.read(_n))
                            _txt = ' '.join(t.text or '' for t in _root.iter('{http://schemas.openxmlformats.org/drawingml/2006/main}t'))
                            _m = _ph_re.search(_txt)
                            if _m:
                                errors.append(f'placeholder text leaked into {_n}: {_m.group(0)}')
                            if _n.startswith('ppt/slides/slide'):
                                _ms = _re.search(r'slide(\d+)\.xml$', _n)
                                if _ms:
                                    _sn = int(_ms.group(1))
                                    slide_xml_tbl_counts[_sn] = sum(1 for _ in _root.iter('{http://schemas.openxmlformats.org/drawingml/2006/main}tbl'))
                                    slide_xml_pic_counts[_sn] = sum(1 for _ in _root.iter('{http://schemas.openxmlformats.org/presentationml/2006/main}pic'))
            except Exception as _ze:
                errors.append(f'PPTX zip/xml inspection error: {_ze}')
            tmpl_file = _resolve_template_path(explicit_tmpl, case, case_path, ev, out)
            if tmpl_file is not None:
                try:
                    tf = check_template_fidelity(pkg(tmpl_file), pkg(deck_path), template_path=tmpl_file)
                    template_fidelity_out = {
                        'checked': True,
                        'template_resolved': str(tmpl_file),
                        'parts_checked': tf['parts_checked'],
                        'parts_matched': tf['parts_matched'],
                        'mismatched_parts': tf['mismatched_parts'],
                        'missing_parts': tf['missing_parts'],
                        'chain_errors': tf['chain_errors'],
                        'ok': tf['ok'],
                    }
                    if not tf['ok']:
                        errors.append(
                            f"template fidelity failed: mismatched={tf['mismatched_parts']} missing={tf['missing_parts']} chain={tf['chain_errors']}"
                        )
                except Exception as e:
                    errors.append(f'template fidelity check error: {e}')
            else:
                # Template file not reachable on disk: still verify internal slide->layout->master->theme links
                try:
                    bp = pkg(deck_path)
                    chain_errs = []
                    for sp in slides(bp):
                        lays = related(bp, sp, 'slideLayout')
                        if not lays or not related(bp, lays[0], 'slideMaster'):
                            chain_errs.append(sp)
                    ev_tf = ev.get('template_fidelity') or {}
                    template_fidelity_out = {
                        'checked': False,
                        'reason': 'source template file unavailable for direct re-compare',
                        'evidence_recorded_ok': ev_tf.get('ok'),
                        'evidence_parts_matched': ev_tf.get('parts_matched'),
                        'internal_chain_ok': not chain_errs,
                        'ok': (not chain_errs) and (ev_tf.get('ok') is not False),
                    }
                    err(not chain_errs, f'broken slide-layout-master chain on slides: {chain_errs}')
                except Exception as e:
                    errors.append(f'deck internal structure error: {e}')
        else:
            errors.append(f'missing built presentation: {deck_name}')

        err(bool(ev.get('inputs')), 'no input hashes')
        blocking_build_flags.extend(ev.get('flags', []))
        errors.extend(ev.get('flags', []))

        for p in ev.get('pages', []):
            k = str(p['page']) + ' '
            pflags = [k + f for f in p.get('flags', [])]
            blocking_build_flags.extend(pflags)
            errors.extend(pflags)
            for field in ('sources', 'notes', 'claim'):
                err(bool(p.get(field)), k + 'missing ' + field)
            for adv_field in ('changes', 'uncertainty'):
                if not str(p.get(adv_field) or '').strip():
                    warnings.append(k + 'missing ' + adv_field)
            for v in p.get('visuals', []):
                err(bool(v.get('source') and v.get('caption')), k + 'visual missing source or caption')
            # Native table provenance, contrast, and PPTX XML readback verification
            p_tables = p.get('tables') or []
            for ti, tb in enumerate(p_tables, 1):
                err(bool(tb.get('source') or p.get('sources')), f'{k}table {ti} missing source')
                err(bool(tb.get('rows', 0) >= 2 and tb.get('cols', 0) >= 2), f'{k}table {ti} empty or malformed')
                if tb.get('wcag_aa_ok') is False:
                    errors.append(f'{k}table {ti} failed WCAG AA contrast check')
            if deck_path.is_file() and p_tables:
                xml_tbl_n = slide_xml_tbl_counts.get(p['page'], 0)
                err(xml_tbl_n >= len(p_tables), f'{k}PPTX XML missing rendered native table (xml={xml_tbl_n} < evidence={len(p_tables)})')
            if deck_path.is_file() and p.get('images'):
                xml_pic_n = slide_xml_pic_counts.get(p['page'], 0)
                err(xml_pic_n >= len(p['images']), f'{k}PPTX XML missing rendered image (xml={xml_pic_n} < evidence={len(p["images"])})')
            cc_page = p.get('content_completeness')
            if isinstance(cc_page, dict) and not cc_page.get('ok', True):
                errors.append(f"{k}content dropped during rendering: {cc_page}")

    # Guard against claiming full completion when real blocking build flags exist
    claims_full = isinstance(result, dict) and str(result.get('status', '')).lower() in ('completed', 'success', 'ok', 'passed')
    if blocking_build_flags and claims_full:
        errors.append(f"dishonest result status '{result.get('status')}': blocking build flags remain")

    # 3. Render & preview parity checks (honest renderer_unavailable vs stale/tampered/blank export)
    render_status = 'missing'
    render_path = out / 'render.json'

    if render_path.exists() and isinstance(ev, dict):
        r = load(render_path)
        render_status = r.get('status', 'unknown')
        err(r.get('deck_sha256') == ev.get('deck_sha256'), 'stale export: deck_sha256 mismatch')
        pdf_name = r.get('pdf_filename') or ev.get('pdf_filename') or str(Path(deck_name).with_suffix('.pdf')).replace('\\', '/')

        if _is_env_partial_render(r) and not strict_render:
            warnings.append('renderer_unavailable (' + '; '.join(str(x) for x in r.get('issues', [])) + '): editable PPTX and template fidelity verified, PDF/PNG previews unavailable')
        else:
            errors.extend(str(x) for x in r.get('issues', []))
            pdf_path = out / pdf_name
            err(pdf_path.is_file() and digest(pdf_path) == r.get('pdf_sha256'), f'missing/stale PDF: {pdf_name}')
            err(len(r.get('pages', [])) == len(ev.get('pages', [])), 'review preview count')
            for p in r.get('pages', []):
                f = out / p['preview']
                err(f.is_file() and digest(f) == p.get('sha256'), 'preview ' + f.name + ' missing/changed')
            va = r.get('visual_audit') or {}
            if va.get('blank_pages'):
                errors.append(f"blank/collapsed rendered preview pages: {va['blank_pages']}")
    elif isinstance(ev, dict):
        if strict_render:
            errors.append('no render log')
        else:
            warnings.append('no render log (render not executed); editable PPTX and template fidelity verified')

    if errors:
        overall = 'fail'
    elif render_status in ('renderer_unavailable', 'partial', 'missing') and not claims_full:
        overall = 'partial'
    else:
        overall = 'pass'

    payload = {
        'status': overall,
        'errors': errors,
        'warnings': warnings,
        'review': errors,
        'render_status': render_status,
        'template_fidelity': template_fidelity_out,
        'issue_classification': ev.get('issue_classification') if isinstance(ev, dict) else None,
        'contract': {
            'required_keys': contract['required_keys'],
            'allowed_keys': contract['allowed_keys'],
            'expected_files': contract['expected_files'],
            'deliverable_filename': contract['deliverable_filename'],
        },
        'note': 'Structural, template-fidelity, and contract verification. Confirm scientific sources and inspect rendered pages.',
    }
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    return 1 if errors else 0


if __name__ == '__main__':
    raise SystemExit(main())
