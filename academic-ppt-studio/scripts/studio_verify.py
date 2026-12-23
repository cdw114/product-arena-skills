"""Check an agent-written result, template fidelity, and deck against actual inputs. Never synthesize scientific answers."""
from pathlib import Path
import sys, json, hashlib, fnmatch, re

sys.path.insert(0, str(Path(__file__).resolve().parent))
from studio_deck import parse_contract, resolve_effective_contract, discover_inputs, ENV_PARTIAL_HINTS, check_template_fidelity, pkg, slides, related
from ooxml_core import inspect_pptx as _inspect_pptx_full
from decimal import Decimal, InvalidOperation

_PCT_RE = re.compile(r'(?<![A-Za-z0-9_])(\d+(?:\.\d+)?)\s*%')
_PVAL_RE = re.compile(r'\bp\s*[<>=≤≥]\s*(\d+(?:\.\d+)?(?:[eE][+-]?\d+)?)', re.IGNORECASE)
_ATOMIC_NUM_RE = re.compile(r'(?<![A-Za-z0-9_])(?:\d+\.\d+|\d+)(?![A-Za-z0-9_])')
_FIG_REF_RE = re.compile(r'\b(?:Fig(?:ure)?\.?|Table|Tab\.?)\s*S?\d+[A-Za-z]?\b|(?:图|表)\s*S?\d+[A-Za-z]?', re.IGNORECASE)


def _norm_sci(text):
    s = re.sub(r'[\u00a0\u2009\u202f]', ' ', str(text or ''))
    s = re.sub(r'(?<=\d)[\u00b7\u22c5\u2027](?=\d)', '.', s)
    return re.sub(r'[\u2212\u2012\u2013\u2014]', '-', s)


def _canon_num(tok):
    try:
        d = Decimal(tok)
        if not d.is_finite() or abs(d.adjusted()) > 100:
            return None
        s = format(d.normalize(), 'f')
        if '.' in s:
            s = s.rstrip('0').rstrip('.')
        return s or '0'
    except (ArithmeticError, InvalidOperation, ValueError):
        return None


def _norm_fig_tag(raw):
    s = re.sub(r'\s+', '', str(raw or '')).lower()
    s = re.sub(r'^(?:figure|fig\.?|图)', 'fig', s)
    s = re.sub(r'^(?:table|tab\.?|表)', 'table', s)
    return s


def _run_fact_check(deck_path, ev, case_path, out_dir, work_dir=None):
    """Cross-check slide % / p-values and Fig/Table refs against real source corpus (Lancet middle-dot safe)."""
    corpus_parts = []
    cand_works = []
    if work_dir:
        cand_works.append(Path(work_dir))
    for cw in (out_dir.parent / 'work', Path('/app/work')):
        if cw.is_dir() and cw not in cand_works:
            cand_works.append(cw)
    for wd in cand_works:
        for pf in sorted(wd.glob('sources/**/pages.txt')) + sorted(wd.glob('sources/pages.txt')):
            if pf.is_file():
                try:
                    corpus_parts.append(pf.read_text(encoding='utf-8', errors='replace'))
                except OSError:
                    pass
        tj = wd / 'tables.json'
        if tj.is_file():
            try:
                corpus_parts.append(tj.read_text(encoding='utf-8', errors='replace'))
            except OSError:
                pass
    inp_dir = case_path.resolve().parent
    skip_meta = {'case.json', 'task.md', 'readme.md', 'output-contract.md'}
    for fp in sorted(inp_dir.rglob('*')):
        if not fp.is_file() or fp.name.lower() in skip_meta:
            continue
        suf = fp.suffix.lower()
        if suf in ('.md', '.txt', '.csv', '.tsv', '.json', '.xml', '.tex'):
            try:
                corpus_parts.append(fp.read_text(encoding='utf-8', errors='replace')[:250000])
            except OSError:
                pass
        elif suf == '.pptx' and 'starting' in fp.name.lower():
            try:
                si = _inspect_pptx_full(fp)
                for sl in si.get('slides') or []:
                    corpus_parts.append(sl.get('title') or '')
                    corpus_parts.extend(sl.get('body_paragraphs') or [])
                    for tb in sl.get('tables') or []:
                        for r in tb.get('data') or []:
                            corpus_parts.append(' '.join(str(c) for c in r))
            except Exception:
                pass

    corpus_text = _norm_sci('\n'.join(corpus_parts))
    if not corpus_text.strip() or not deck_path.is_file():
        return {'checked': False, 'corpus_chars': 0, 'unverified_pct_or_pval': [], 'unbacked_fig_table_refs': []}

    corpus_nums = set()
    for m in _ATOMIC_NUM_RE.finditer(re.sub(r'(?:\+/-|±|[-~/%])', ' ', corpus_text)):
        c = _canon_num(m.group(0))
        if c is not None:
            corpus_nums.add(c)
    for m in _PVAL_RE.finditer(corpus_text):
        c = _canon_num(m.group(1))
        if c is not None:
            corpus_nums.add(c)
    corpus_nums.update({'0', '100'})

    deck_backed_refs = set()
    for p in (ev.get('pages') or []) if isinstance(ev, dict) else []:
        blob = ' '.join(
            [str(s) for s in (p.get('sources') or [])]
            + [f"{v.get('caption', '')} {v.get('source', '')}" for v in (p.get('visuals') or []) if isinstance(v, dict)]
            + [f"{t.get('caption', '')} {t.get('source', '')}" for t in (p.get('tables') or []) if isinstance(t, dict)]
        )
        for m in _FIG_REF_RE.finditer(blob):
            deck_backed_refs.add(_norm_fig_tag(m.group(0)))

    unverified_metrics = []
    unbacked_refs = []
    try:
        dinfo = _inspect_pptx_full(deck_path)
    except Exception:
        return {'checked': False, 'corpus_chars': len(corpus_text), 'unverified_pct_or_pval': [], 'unbacked_fig_table_refs': []}

    # On Track B edited decks (where untouched slides carry existing images/tables without Track A evidence visuals),
    # treat Fig/Table tags inside actual image/table caption shapes or image descr on slides that own images/tables as backed.
    if (out_dir / 'edit_report.json').is_file():
        for sl in dinfo.get('slides') or []:
            if sl.get('images') or sl.get('tables'):
                cap_blob = ' '.join(
                    [str(im.get('descr') or '') for im in (sl.get('images') or [])]
                    + [' '.join(sh.get('paragraphs') or []) for sh in (sl.get('shapes') or []) if 'caption' in str(sh.get('name') or '').lower() or any(t in ' '.join(sh.get('paragraphs') or []).lower() for t in ('table ', 'fig ', 'fig.', 'figure '))]
                )
                for m in _FIG_REF_RE.finditer(cap_blob):
                    deck_backed_refs.add(_norm_fig_tag(m.group(0)))

    for sl in dinfo.get('slides') or []:
        sidx = sl.get('index', 0)
        stext = _norm_sci('\n'.join(
            [sl.get('title') or '']
            + list(sl.get('body_paragraphs') or [])
            + [' '.join(' '.join(str(c) for c in r) for r in (t.get('data') or [])) for t in (sl.get('tables') or [])]
        ))
        miss_m = []
        for m in _PCT_RE.finditer(stext):
            c = _canon_num(m.group(1))
            if c is not None and c not in corpus_nums:
                tok = f"{m.group(1)}%"
                if tok not in miss_m:
                    miss_m.append(tok)
        for m in _PVAL_RE.finditer(stext):
            c = _canon_num(m.group(1))
            if c is not None and c not in corpus_nums:
                tok = f"p={m.group(1)}"
                if tok not in miss_m:
                    miss_m.append(tok)
        if miss_m:
            unverified_metrics.append({'slide': sidx, 'tokens': miss_m})

        s_refs = sorted({_norm_fig_tag(m.group(0)) for m in _FIG_REF_RE.finditer(stext)})
        miss_r = [r for r in s_refs if r not in deck_backed_refs]
        if miss_r:
            unbacked_refs.append({'slide': sidx, 'refs': miss_r})

    return {
        'checked': True,
        'corpus_chars': len(corpus_text),
        'unverified_pct_or_pval': unverified_metrics,
        'unbacked_fig_table_refs': unbacked_refs,
    }

_PH_RE = re.compile(
    r'(?:refine\s+via|plan_patch\.json|replace\s+via|grounded\s+summary\s+point|skeleton\s+slide|\bTODO\b|\bTBD\b|\[placeholder|待补充|待补全)',
    re.IGNORECASE,
)


def _scan_json_placeholders(obj, path_prefix='result'):
    hits = []
    if isinstance(obj, str):
        m = _PH_RE.search(obj)
        if m:
            hits.append(f"{path_prefix}: {m.group(0)}")
    elif isinstance(obj, list):
        for idx, item in enumerate(obj):
            hits.extend(_scan_json_placeholders(item, f"{path_prefix}[{idx}]"))
    elif isinstance(obj, dict):
        skip_keys = {'changes', 'change_log', 'change_records', 'omissions', 'uncertainty', 'limitations'}
        for k, v in obj.items():
            if k in skip_keys:
                continue
            hits.extend(_scan_json_placeholders(v, f"{path_prefix}.{k}"))
    return hits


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

    def _add_cand(raw_p):
        if not raw_p or str(raw_p).strip() == '__builtin__':
            return
        tp = Path(str(raw_p).strip())
        if tp.is_absolute():
            candidates.append(tp)
        else:
            candidates.extend([case_path.parent / tp, out / tp, out.parent / tp, tp])

    if explicit_tmpl:
        _add_cand(explicit_tmpl)
    if isinstance(ev, dict):
        tf = ev.get('template_fidelity') or {}
        if tf.get('template_path'):
            _add_cand(tf['template_path'])
    if isinstance(case, dict) and case.get('template'):
        _add_cand(case['template'])
    replay_path = out / 'replay.json'
    if replay_path.is_file():
        try:
            rp = load(replay_path)
            if isinstance(rp, dict) and rp.get('template'):
                _add_cand(rp['template'])
        except Exception:
            pass
    try:
        discovered = discover_inputs(case_path, inspect_decks=False)
        if discovered.get('target_template'):
            candidates.append(Path(discovered['target_template']))
        elif discovered.get('starting_deck'):
            candidates.append(Path(discovered['starting_deck']))
    except Exception:
        pass
    for c in candidates:
        if c and c.is_file():
            return c.resolve()
    return None


def _check_live_primary_source_refusable(case_path, case_obj):
    """In-memory, zero-disk-write check verifying whether live /input actually justifies a source refusal."""
    from studio_probe import _is_companion_pdf_name, _extract_docx_text, _extract_xml_jats, _extract_csv_summary, fitz as _fitz

    inp_dir = case_path.resolve().parent
    disc = {}
    try:
        disc = discover_inputs(case_path, inspect_decks=False)
    except Exception:
        disc = {}

    task_text = ''
    for tcand in (inp_dir / 'task.md', inp_dir / 'TASK.md'):
        if tcand.is_file():
            task_text = tcand.read_text(encoding='utf-8', errors='replace')
            break

    mat_data = {}
    if disc.get('material_file') and Path(disc['material_file']).is_file():
        try:
            mat_data = load(disc['material_file'])
        except Exception:
            mat_data = {}
    wo_objs = []
    for wf in (disc.get('workorder_files') or []):
        try:
            wo_objs.append(load(wf))
        except Exception:
            pass

    declared_primary_pdfs = []
    declared_required_pdfs = []
    deliv_stem = Path(disc.get('deliverable_filename') or 'presentation.pptx').stem.lower()

    def _reg_pdf(val, primary_hint=False):
        if not isinstance(val, str) or not val.strip():
            return
        bn = Path(val.strip()).name.lower()
        if not bn.endswith('.pdf'):
            return
        if bn in (f'{deliv_stem}.pdf', 'presentation.pdf', 'deck.pdf', 'slides.pdf', 'talk.pdf', 'output.pdf', 'export.pdf'):
            return
        if bn not in declared_required_pdfs:
            declared_required_pdfs.append(bn)
        if primary_hint and bn not in declared_primary_pdfs:
            declared_primary_pdfs.append(bn)

    c_raw = case_obj.get('constraints') if isinstance(case_obj, dict) and isinstance(case_obj.get('constraints'), dict) else {}
    for md in [disc.get('constraints') or {}, c_raw, case_obj if isinstance(case_obj, dict) else {}, *wo_objs, mat_data]:
        if not isinstance(md, dict):
            continue
        for pk in ('source_paper', 'primary_paper', 'main_paper', 'paper_pdf', 'article_pdf'):
            _reg_pdf(md.get(pk), primary_hint=True)
        for lk in ('source_files', 'required_files'):
            if isinstance(md.get(lk), list):
                for it in md[lk]:
                    if isinstance(it, str) and it.strip().lower().endswith('.pdf'):
                        is_si_i, is_err_i = _is_companion_pdf_name(it)
                        _reg_pdf(it, primary_hint=(not is_si_i and not is_err_i and not declared_primary_pdfs))
    if task_text:
        for m_tk in re.finditer(r'`(?:[^`\n]*?/)?([A-Za-z0-9_.\-]+\.pdf)`|(?:\$INPUT_DIR|/input)/([A-Za-z0-9_.\-]+\.pdf)', task_text):
            cp = m_tk.group(1) or m_tk.group(2)
            if cp:
                is_si_t, is_err_t = _is_companion_pdf_name(cp)
                _reg_pdf(cp, primary_hint=(not is_si_t and not is_err_t and not declared_primary_pdfs))

    def _pdf_key(p):
        nl = p.name.lower()
        if nl in declared_primary_pdfs:
            return (0, declared_primary_pdfs.index(nl), nl)
        is_si_n, is_err_n = _is_companion_pdf_name(p.name)
        if is_err_n:
            return (4, 0, nl)
        if is_si_n:
            return (3, 0, nl)
        if any(tok in nl for tok in ('paper', 'main', 'manuscript', 'article')):
            return (1, 0, nl)
        return (2, 0, nl)

    pdf_files = sorted(inp_dir.rglob('*.pdf'), key=_pdf_key)
    substantive_non_pdf = False
    skip_txt = {'task.md', 'readme.md', 'prompt.md', 'instructions.md', 'brief.md', 'output-contract.md'}
    for p in sorted(inp_dir.rglob('*')):
        if not p.is_file():
            continue
        suf = p.suffix.lower()
        nl = p.name.lower()
        if suf == '.docx':
            body = '\n'.join(_extract_docx_text(p).splitlines()[1:]).strip()
            if len(body) >= 80 and not body.startswith('[DOCX read error:'):
                substantive_non_pdf = True
        elif suf == '.xml' and not nl.endswith('.rels'):
            body = '\n'.join(_extract_xml_jats(p).splitlines()[1:]).strip()
            if len(body) >= 80 and not body.startswith('[XML read error:'):
                substantive_non_pdf = True
        elif suf in ('.csv', '.tsv'):
            bl = [ln for ln in _extract_csv_summary(p).splitlines()[1:] if ln.strip()]
            if len(bl) >= 2 and not bl[0].startswith('[CSV read error:'):
                substantive_non_pdf = True
        elif suf in ('.md', '.txt') and nl not in skip_txt:
            if len(p.read_text(encoding='utf-8', errors='replace')[:5000].strip()) >= 80:
                substantive_non_pdf = True

    present_names = {p.name.lower() for p in pdf_files}
    missing_primary = [fn for fn in declared_primary_pdfs if fn not in present_names]
    if missing_primary and not substantive_non_pdf:
        return True, f'missing_required_primary_pdf ({missing_primary[0]})'

    def _pdf_readable(pf):
        if _fitz is not None:
            try:
                doc = _fitz.open(str(pf))
            except Exception:
                return False, False
            try:
                if getattr(doc, 'is_encrypted', False) or getattr(doc, 'needs_pass', False):
                    if not doc.authenticate(''):
                        return False, False
                pc = int(doc.page_count)
                if pc <= 0:
                    return False, False
                p1 = ''
                for idx_p in range(pc):
                    txt_p = doc[idx_p].get_text('text') or ''
                    if idx_p == 0:
                        p1 = txt_p[:1800]
                from studio_probe import _ERRATUM_CUES
                is_err = bool(_ERRATUM_CUES.search(pf.name) or _ERRATUM_CUES.search(p1))
                return True, is_err
            except Exception:
                return False, False
            finally:
                try:
                    doc.close()
                except Exception:
                    pass
        else:
            try:
                import subprocess as _sp
                out_t = _sp.check_output(['pdftotext', '-layout', str(pf), '-'], text=True, encoding='utf-8', errors='replace', stderr=_sp.STDOUT)
                pgs = [x for x in out_t.split('\x0c') if x.strip()]
                return (len(pgs) > 0), False
            except Exception:
                return False, False

    if pdf_files:
        primary_pf = pdf_files[0]
        ok_read, _ = _pdf_readable(primary_pf)
        primary_mandatory = (primary_pf.name.lower() in declared_primary_pdfs) or (not substantive_non_pdf)
        if not ok_read and primary_mandatory:
            return True, f'primary_pdf_unreadable ({primary_pf.name})'
        if not declared_primary_pdfs and not substantive_non_pdf and not disc.get('starting_deck'):
            flags_comp = []
            for pf in pdf_files:
                okr, is_err_doc = _pdf_readable(pf)
                is_si_n, is_err_n = _is_companion_pdf_name(pf.name)
                flags_comp.append(bool(not okr or is_err_doc or is_err_n or is_si_n))
            if all(flags_comp):
                return True, 'only_companion_or_unreadable_pdfs'
        return False, 'live_primary_pdf_is_readable'

    has_standalone = bool(
        substantive_non_pdf
        or disc.get('starting_deck')
        or (isinstance(mat_data, dict) and not declared_required_pdfs and len(json.dumps(mat_data, ensure_ascii=False)) >= 200)
    )
    return (not has_standalone), ('no_readable_source' if not has_standalone else 'live_non_pdf_source_is_readable')


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    strict_render = False
    explicit_tmpl = None
    explicit_work = None
    pos = []
    i = 0
    while i < len(argv):
        if argv[i] == '--strict-render':
            strict_render = True
            i += 1
        elif argv[i] == '--template' and i + 1 < len(argv):
            explicit_tmpl = argv[i + 1]
            i += 2
        elif argv[i] == '--work' and i + 1 < len(argv):
            explicit_work = argv[i + 1]
            i += 2
        else:
            pos.append(argv[i])
            i += 1

    if len(pos) < 2:
        sys.exit('Usage: python3 -B studio_verify.py CASE_JSON OUT_DIR [--template TEMPLATE.pptx] [--strict-render]')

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
    contract = resolve_effective_contract(case_path, case_data=case)
    result_path = out / 'result.json'
    ev_path = out / 'evidence.json'

    def _validate_contract_fields(res_obj, is_refusal=False):
        if contract.get('allowed_keys') is None or 'case_id' in contract['allowed_keys']:
            err('case_id' in case and res_obj.get('case_id') == case['case_id'], 'case_id missing or changed')

        if contract['free_text']:
            warnings.append('read free-text output_contract and compare by hand')
            return

        for key in contract['required_keys']:
            err(key in res_obj, 'missing contract key: ' + key)
            if key in res_obj:
                val = res_obj[key]
                is_empty = (val is None) or (isinstance(val, str) and not val.strip())
                if not (is_refusal and key in ('editable_source', 'presentation_path', 'pptx_path', 'export_artifact')):
                    err(not is_empty, 'empty contract field: ' + key)

        props = contract.get('properties', {})
        for key, pspec in props.items():
            if key not in res_obj or not isinstance(pspec, dict):
                continue
            val = res_obj[key]
            if 'const' in pspec:
                err(val == pspec['const'], f'contract const mismatch for {key}: expected {pspec["const"]}')
            if 'enum' in pspec and isinstance(pspec['enum'], list):
                err(val in pspec['enum'], f'contract enum mismatch for {key}: {val} not in {pspec["enum"]}')
            if 'type' in pspec:
                if not (is_refusal and val is None and key in ('editable_source', 'presentation_path', 'pptx_path')):
                    err(_matches_type(val, pspec['type']), f'contract type mismatch for {key}: expected {pspec["type"]}')
            if isinstance(val, list):
                if 'minItems' in pspec and not is_refusal:
                    err(len(val) >= int(pspec['minItems']), f'contract minItems mismatch for {key}: expected >= {pspec["minItems"]}, got {len(val)}')
                if 'maxItems' in pspec:
                    err(len(val) <= int(pspec['maxItems']), f'contract maxItems mismatch for {key}: expected <= {pspec["maxItems"]}, got {len(val)}')
                item_spec = pspec.get('items')
                if not is_refusal and isinstance(item_spec, dict) and isinstance(item_spec.get('required'), list):
                    for idx_it, it_obj in enumerate(val):
                        if isinstance(it_obj, dict):
                            miss_it = [rk for rk in item_spec['required'] if rk not in it_obj]
                            err(not miss_it, f'contract items.required missing on {key}[{idx_it}]: {miss_it}')
            if isinstance(val, str):
                if 'minLength' in pspec and not is_refusal:
                    err(len(val) >= int(pspec['minLength']), f'contract minLength mismatch for {key}: expected >= {pspec["minLength"]}, got {len(val)}')
                if 'maxLength' in pspec:
                    err(len(val) <= int(pspec['maxLength']), f'contract maxLength mismatch for {key}: expected <= {pspec["maxLength"]}, got {len(val)}')
            if not is_refusal and str(pspec.get('type', '')).lower() in ('file', 'path', 'filepath', 'artifact') and isinstance(val, str):
                p_obj = Path(val)
                exists = (out / val).is_file() or p_obj.is_file()
                err(exists, f'declared contract file missing for {key}: {val}')

        if contract.get('status_enum') and 'status' in res_obj:
            err(res_obj['status'] in contract['status_enum'], f"invalid status '{res_obj['status']}' (allowed: {contract['status_enum']})")

        if contract.get('allowed_keys') is not None:
            extra_keys = sorted(set(res_obj.keys()) - set(contract['allowed_keys']))
            err(not extra_keys, f'disallowed extra top-level keys: {extra_keys}')

        def _check_nested_closed(v_obj, sch, path_s):
            if not isinstance(sch, dict):
                return
            if isinstance(v_obj, dict):
                sub_p = sch.get('properties') if isinstance(sch.get('properties'), dict) else {}
                if sch.get('additionalProperties') is False and sub_p:
                    ex_sub = sorted(set(v_obj.keys()) - set(sub_p.keys()))
                    err(not ex_sub, f'disallowed extra nested keys at {path_s}: {ex_sub}')
                for sk, sv in v_obj.items():
                    if sk in sub_p:
                        _check_nested_closed(sv, sub_p[sk], f'{path_s}.{sk}')
            elif isinstance(v_obj, list) and isinstance(sch.get('items'), dict):
                for idx_x, x_it in enumerate(v_obj):
                    _check_nested_closed(x_it, sch['items'], f'{path_s}[{idx_x}]')

        for key, pspec in props.items():
            if key in res_obj and isinstance(pspec, dict):
                _check_nested_closed(res_obj[key], pspec, key)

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

    # Fast-path honest refusal check (encrypted/corrupt/unreadable primary source: zero fabricated slides!)
    # Recognizes both literal status="refused" AND contract-mapped refusal statuses (e.g. "failed") when verified by probe's validation.json!
    val_doc = None
    if (out / 'validation.json').is_file():
        try:
            val_doc = load(out / 'validation.json')
        except Exception:
            val_doc = None
    res_status_low = str(result.get('status', '')).lower() if isinstance(result, dict) else ''
    is_honest_refusal = isinstance(result, dict) and (
        res_status_low == 'refused'
        or (
            isinstance(val_doc, dict)
            and val_doc.get('fabricated_slides') is False
            and (val_doc.get('honest_refusal') is True or bool(val_doc.get('final_reason')))
            and not ev_path.exists()
            and res_status_low in ('refused', 'failed', 'cannot_determine', 'partial')
        )
    )
    if is_honest_refusal:
        _validate_contract_fields(result, is_refusal=True)
        fabricated_pptx = list(out.rglob('*.pptx'))
        err(not fabricated_pptx, f'refused run must NOT fabricate slides, found: {[str(p.relative_to(out)) for p in fabricated_pptx]}')
        err((out / 'evidence_map.md').is_file(), 'refused run missing evidence_map.md')
        has_reason = bool(
            result.get('execution_failures') or result.get('missing_materials')
            or result.get('exceptions') or result.get('status_reason')
            or (isinstance(val_doc, dict) and val_doc.get('final_reason'))
        )
        err(has_reason, 'refused run must explain refusal reason in execution_failures/exceptions/status_reason')

        # Re-verify refusal against live input files so stale refusals CANNOT be replayed when readable sources exist!
        inp_root_ref = case_path.resolve().parent
        if isinstance(val_doc, dict) and isinstance(val_doc.get('refused_inputs_sha256'), dict):
            for rk, rsha in val_doc['refused_inputs_sha256'].items():
                cand_rf = inp_root_ref / rk
                if not cand_rf.is_file():
                    hits_rf = [p for p in inp_root_ref.rglob(Path(rk).name) if p.is_file()]
                    cand_rf = hits_rf[0] if len(hits_rf) == 1 else cand_rf
                if cand_rf.is_file() and digest(cand_rf) != rsha:
                    errors.append(f"stale refusal replay detected: input file '{rk}' sha256 changed since refusal was recorded")
        live_refusable, live_why = _check_live_primary_source_refusable(case_path, case)
        if not live_refusable:
            errors.append(f'stale or unjustified refusal: live input source is readable ({live_why})')

        payload = {
            'status': 'fail' if errors else 'pass',
            'mode': 'honest_refusal_verified',
            'contract_satisfaction': 'honest_refusal',
            'errors': errors,
            'warnings': warnings,
            'review': errors,
            'note': 'Verified honest refusal against live input sources without fabricated slides or scientific data.',
        }
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return 1 if errors else 0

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
        _validate_contract_fields(result, is_refusal=False)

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
            # Parse REAL reachable slide order from ppt/presentation.xml <p:sldIdLst> + presentation.xml.rels (never raw glob!)
            slide_xml_tbl_counts = {}
            slide_xml_pic_counts = {}
            reachable_slide_paths = []
            try:
                import zipfile, xml.etree.ElementTree as _ET
                with zipfile.ZipFile(deck_path, 'r') as _zf:
                    _names = _zf.namelist()
                    if len(_names) != len(set(_names)):
                        dups = sorted({n for n in _names if _names.count(n) > 1})
                        errors.append(f'corrupt OOXML duplicate ZIP entries: {dups}')
                _bp = pkg(deck_path)
                reachable_slide_paths = slides(_bp)
                orphan_slides = sorted(
                    n for n in _bp
                    if n.startswith('ppt/slides/slide') and n.endswith('.xml') and n not in set(reachable_slide_paths)
                )
                if orphan_slides:
                    errors.append(f'unreferenced orphan slide XML part(s) outside presentation sldIdLst: {orphan_slides}')

                _p_ns = '{http://schemas.openxmlformats.org/presentationml/2006/main}'
                _a_ns = '{http://schemas.openxmlformats.org/drawingml/2006/main}'
                for _sn, _sp_part in enumerate(reachable_slide_paths, 1):
                    if _sp_part not in _bp:
                        errors.append(f'slide {_sn}: reachable slide part missing from package: {_sp_part}')
                        continue
                    _root = _ET.fromstring(_bp[_sp_part])
                    _txt = ' '.join(t.text or '' for t in _root.iter(f'{_a_ns}t'))
                    _m = _PH_RE.search(_txt)
                    if _m:
                        errors.append(f'placeholder text leaked into {_sp_part}: {_m.group(0)}')
                    slide_xml_tbl_counts[_sn] = sum(1 for _ in _root.iter(f'{_a_ns}tbl'))
                    slide_xml_pic_counts[_sn] = sum(1 for _ in _root.iter(f'{_p_ns}pic'))
                    # Check unique per-slide cNvPr/@id across all shapes, pictures, and tables
                    _id_map = {}
                    for _cnv in _root.iter():
                        if _cnv.tag.endswith('}cNvPr'):
                            _cid = _cnv.get('id')
                            if _cid is not None:
                                _id_map.setdefault(_cid, []).append(_cnv.get('name', ''))
                    _dups = {k: v for k, v in _id_map.items() if len(v) > 1}
                    if _dups:
                        errors.append(f'slide {_sn}: duplicate cNvPr object id(s) {_dups}')
                    # Check canvas bounds on generated (non-keep_existing) slides across shapes, pictures, and tables
                    _sz = ev.get('size_pt') or []
                    _pg_rec = next((pg for pg in ev.get('pages', []) if pg.get('page') == _sn), None)
                    if len(_sz) == 2 and _pg_rec and not _pg_rec.get('kept_existing_slide'):
                        _W_pt, _H_pt = float(_sz[0]), float(_sz[1])
                        _oob = []
                        _obj_specs = [
                            (f'.//{_p_ns}sp', f'{_p_ns}spPr/{_a_ns}xfrm', 'shape'),
                            (f'.//{_p_ns}pic', f'{_p_ns}spPr/{_a_ns}xfrm', 'pic'),
                            (f'.//{_p_ns}graphicFrame', f'{_p_ns}xfrm', 'graphicFrame'),
                        ]
                        for _xpath, _xf_path, _kind in _obj_specs:
                            for _el in _root.findall(_xpath):
                                _xf = _el.find(_xf_path)
                                if _xf is None:
                                    continue
                                _off = _xf.find(f'{_a_ns}off')
                                _ext = _xf.find(f'{_a_ns}ext')
                                if _off is None or _ext is None:
                                    continue
                                _y2 = (int(_off.get('y', '0')) + int(_ext.get('cy', '0'))) / 12700.0
                                _x2 = (int(_off.get('x', '0')) + int(_ext.get('cx', '0'))) / 12700.0
                                if _y2 > _H_pt + 0.5 or _x2 > _W_pt + 0.5:
                                    _cn = _el.find(f'.//{_p_ns}cNvPr')
                                    _oob.append((_cn.get('name', _kind) if _cn is not None else _kind, round(_x2, 1), round(_y2, 1)))
                        if _oob:
                            errors.append(f'slide {_sn}: generated object(s) exceed {_W_pt:.0f}x{_H_pt:.0f}pt canvas: {_oob[:4]}')
                    # Require every reachable slide to link to a notesSlide with non-empty spoken text
                    _note_rels = related(_bp, _sp_part, 'notesSlide')
                    _untouched_set = set()
                    if (out / 'slide_diff.json').is_file() and (out / 'edit_report.json').is_file():
                        try:
                            _sd = load(out / 'slide_diff.json')
                            _untouched_set = {s_i['slide'] for s_i in (_sd.get('slides') or []) if s_i.get('byte_identical')}
                        except Exception:
                            pass
                    if _sn in _untouched_set:
                        pass
                    elif not _note_rels or _note_rels[0] not in _bp:
                        errors.append(f'slide {_sn} ({_sp_part}): missing linked notesSlide')
                    else:
                        _np_part = _note_rels[0]
                        _nroot = _ET.fromstring(_bp[_np_part])
                        _nchunks = []
                        for _nsp in _nroot.findall(f'.//{_p_ns}sp'):
                            _nph = _nsp.find(f'{_p_ns}nvSpPr/{_p_ns}nvPr/{_p_ns}ph')
                            _npht = (_nph.get('type') or 'body') if _nph is not None else 'body'
                            if _npht in ('sldImg', 'sldNum', 'dt', 'hdr', 'ftr'):
                                continue
                            _nt_s = ' '.join((t.text or '').strip() for t in _nsp.iter(f'{_a_ns}t') if (t.text or '').strip())
                            if _nt_s:
                                _nchunks.append(_nt_s)
                        _nfull = ' '.join(_nchunks).strip()
                        if not _nfull and _sn not in _untouched_set:
                            errors.append(f'slide {_sn} ({_np_part}): embedded speaker notes are empty')
                        else:
                            _nm = _PH_RE.search(_nfull)
                            if _nm:
                                errors.append(f'placeholder text leaked into {_np_part}: {_nm.group(0)}')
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

        unverifiable_inputs = []
        err(bool(ev.get('inputs')) or bool((ev.get('template_fidelity') or {}).get('builtin_academic_template')), 'no input hashes')

        # Recompute SHA-256 of live input files against recorded inputs / inputs_sha256; track missing inputs explicitly
        recorded_inputs = dict(ev.get('inputs') or {})
        rv_log_path = out / 'render_and_version_log.json'
        if rv_log_path.is_file():
            try:
                rv_doc = load(rv_log_path)
                if isinstance(rv_doc, dict) and isinstance(rv_doc.get('inputs_sha256'), dict):
                    for _rk, _rh in rv_doc['inputs_sha256'].items():
                        if _rk in recorded_inputs and recorded_inputs[_rk] != _rh:
                            errors.append(f"inputs_sha256 mismatch between evidence.json and render_and_version_log.json for '{_rk}'")
                        recorded_inputs.setdefault(_rk, _rh)
            except Exception as _rve:
                errors.append(f'invalid render_and_version_log.json: {_rve}')
        else:
            warnings.append('missing render_and_version_log.json (run studio_deck.py finalize or studio_edit.py quick-edit)')

        inp_dir_live = case_path.resolve().parent
        out_res_dir = out.resolve()
        for _ik, _rec_sha in recorded_inputs.items():
            _ip = Path(str(_ik))
            _cands = []
            if _ip.is_absolute():
                _cands.append(_ip)
            else:
                _cands.append(inp_dir_live / _ip)
            if not any(c.is_file() for c in _cands):
                _matches = [
                    p for p in inp_dir_live.rglob(_ip.name)
                    if p.is_file() and out_res_dir not in p.resolve().parents and p.resolve() != out_res_dir
                ]
                if len(_matches) == 1:
                    _cands.append(_matches[0])
                elif len(_matches) > 1 and len(_ip.parts) >= 2:
                    _p_hit = [p for p in _matches if p.parent.name == _ip.parts[-2]]
                    if len(_p_hit) == 1:
                        _cands.append(_p_hit[0])
            if explicit_tmpl and Path(explicit_tmpl).is_file() and Path(explicit_tmpl).name == _ip.name:
                _cands.append(Path(explicit_tmpl))
            _found_in = next((c for c in _cands if c.is_file()), None)
            if _found_in is not None:
                _live_sha = digest(_found_in)
                err(
                    _live_sha == _rec_sha,
                    f"input file modified or exchanged after build: '{_ik}' sha256 mismatch (recorded {str(_rec_sha)[:12]}..., current {_live_sha[:12]}...)",
                )
            else:
                _is_ext_tmpl = _ip.suffix.lower() in ('.pptx', '.potx') and not any(
                    pg.get('kept_existing_slide') for pg in (ev.get('pages') or []) if isinstance(pg, dict)
                )
                if _is_ext_tmpl:
                    warnings.append(f"external template '{_ik}' unavailable on disk for sha256 re-check")
                else:
                    unverifiable_inputs.append(str(_ik))
                    warnings.append(f"unverifiable missing input source: '{_ik}' absent from input directory")

        for comp_f in ('evidence_map.md', 'evidence_map.json', 'speaker_notes.md'):
            fp_c = out / comp_f
            err(fp_c.is_file() and fp_c.stat().st_size > 0, f'missing companion deliverable: {comp_f}')
            if fp_c.is_file() and comp_f.endswith('.md'):
                try:
                    _md_txt = fp_c.read_text(encoding='utf-8', errors='replace')
                    _md_m = _PH_RE.search(_md_txt)
                    if _md_m:
                        errors.append(f'placeholder text leaked into {comp_f}: {_md_m.group(0)}')
                except Exception:
                    pass
        if isinstance(result, dict):
            for _ph_hit in _scan_json_placeholders(result, 'result.json')[:5]:
                errors.append(f'placeholder text leaked into {_ph_hit}')

        # Verify actual reachable PPTX slide count & per-slide timing sum against evidence.json, case.json, and result.json
        ev_pages = ev.get('pages') or []
        actual_slide_count = len(reachable_slide_paths) if deck_path.is_file() else len(ev_pages)
        if deck_path.is_file() and actual_slide_count != len(ev_pages):
            errors.append(f"PPTX reachable slide count ({actual_slide_count}) does not match evidence.json ({len(ev_pages)})")
        if isinstance(result, dict) and isinstance(result.get('slide_count'), int) and not isinstance(result.get('slide_count'), bool):
            err(result['slide_count'] == actual_slide_count, f"result.json slide_count ({result['slide_count']}) mismatches actual PPTX slide count ({actual_slide_count})")

        expected_page_seq = list(range(1, actual_slide_count + 1))
        ev_page_nums = [pg.get('page') for pg in ev_pages if isinstance(pg, dict)]
        err(ev_page_nums == expected_page_seq, f'evidence.json page numbers must be sequential 1..{actual_slide_count}, got {ev_page_nums}')

        valid_page_secs = all(
            isinstance(pg, dict) and isinstance(pg.get('seconds'), (int, float)) and not isinstance(pg.get('seconds'), bool) and pg.get('seconds') > 0
            for pg in ev_pages
        )
        err(valid_page_secs, 'evidence.json contains missing or non-positive per-slide seconds')
        pages_sec_sum = sum(
            int(round(float(pg.get('seconds') or 0)))
            for pg in ev_pages
            if isinstance(pg, dict) and isinstance(pg.get('seconds'), (int, float)) and not isinstance(pg.get('seconds'), bool)
        )
        err(
            isinstance(ev.get('seconds'), (int, float)) and not isinstance(ev.get('seconds'), bool) and int(round(float(ev['seconds']))) == pages_sec_sum,
            f"evidence.json total seconds ({ev.get('seconds')}) does not equal sum of per-slide seconds ({pages_sec_sum})",
        )

        # Deep content parity checks on evidence_map.json, speaker_notes.md, and result.json per-slide maps
        em_json_path = out / 'evidence_map.json'
        if em_json_path.is_file():
            try:
                em_obj = load(em_json_path)
                em_slides = em_obj.get('slides') if isinstance(em_obj, dict) else None
                err(
                    isinstance(em_slides, list) and len(em_slides) == len(ev_pages) and len(em_slides) > 0,
                    f'evidence_map.json must contain {len(ev_pages)} slide evidence records',
                )
                if isinstance(em_slides, list) and len(em_slides) == len(ev_pages):
                    em_nums = [s.get('slide_number') for s in em_slides if isinstance(s, dict)]
                    err(em_nums == expected_page_seq, f'evidence_map.json slide_number sequence mismatch: {em_nums}')
                    for _idx_em, (_ems, _evp) in enumerate(zip(em_slides, ev_pages), 1):
                        if not isinstance(_ems, dict):
                            errors.append(f'evidence_map.json slides[{_idx_em - 1}] must be an object')
                            continue
                        err(bool(str(_ems.get('claim') or '').strip()) and _ems.get('claim') == _evp.get('claim'), f'evidence_map.json slide {_idx_em}: claim missing or mismatched')
                        err(isinstance(_ems.get('sources'), list) and bool(_ems.get('sources')) and _ems.get('sources') == _evp.get('sources'), f'evidence_map.json slide {_idx_em}: sources missing or mismatched')
            except Exception as _eme:
                errors.append(f'invalid evidence_map.json: {_eme}')

        sn_md_path = out / 'speaker_notes.md'
        if sn_md_path.is_file():
            try:
                _sn_txt = sn_md_path.read_text(encoding='utf-8', errors='replace')
                _sn_matches = list(re.finditer(r'^##\s+Slide\s+(\d+)\b[^\n]*\n(.*?)(?=^##\s+Slide\s+\d+\b|\Z)', _sn_txt, flags=re.M | re.S))
                _sn_nums = [int(m.group(1)) for m in _sn_matches]
                err(_sn_nums == expected_page_seq, f'speaker_notes.md must contain sequential Slide 1..{actual_slide_count} sections, found {_sn_nums}')
                if len(_sn_matches) == len(ev_pages):
                    for _m_sn, _evp in zip(_sn_matches, ev_pages):
                        _sn_no = int(_m_sn.group(1))
                        _sn_body = re.sub(r'\s+', ' ', _m_sn.group(2).strip())
                        _ev_n_head = re.sub(r'\s+', ' ', str(_evp.get('notes') or '').strip())[:24]
                        err(
                            len(_sn_body) >= 12 and (not _ev_n_head or _ev_n_head in _sn_body),
                            f'speaker_notes.md Slide {_sn_no}: missing substantive notes or mismatched with evidence.json',
                        )
            except Exception as _sne:
                errors.append(f'speaker_notes.md read error: {_sne}')

        if isinstance(result, dict) and len(ev_pages) == actual_slide_count:
            for _arr_k in ('content_map', 'evidence_map', 'page_evidence_map', 'slides', 'pages', 'claim_source_map'):
                if isinstance(result.get(_arr_k), list):
                    _rows_a = result[_arr_k]
                    err(len(_rows_a) == actual_slide_count, f'result.json {_arr_k} length ({len(_rows_a)}) != slide count ({actual_slide_count})')
                    if len(_rows_a) == actual_slide_count:
                        _r_pgs = [r_it.get('page', r_it.get('slide_number')) for r_it in _rows_a if isinstance(r_it, dict)]
                        err(_r_pgs == expected_page_seq, f'result.json {_arr_k} page sequence must be 1..{actual_slide_count}, got {_r_pgs}')
                        for _ri, (_rit, _evp) in enumerate(zip(_rows_a, ev_pages), 1):
                            if not isinstance(_rit, dict):
                                continue
                            if 'claim' in _rit:
                                err(bool(str(_rit.get('claim') or '').strip()) and _rit.get('claim') == _evp.get('claim'), f'result.json {_arr_k}[{_ri - 1}] claim mismatch')
                            if 'sources' in _rit:
                                err(bool(_rit.get('sources')) and _rit.get('sources') == _evp.get('sources'), f'result.json {_arr_k}[{_ri - 1}] sources mismatch')
                            if 'notes' in _rit:
                                err(bool(str(_rit.get('notes') or '').strip()) and _rit.get('notes') == _evp.get('notes'), f'result.json {_arr_k}[{_ri - 1}] notes mismatch')
                            if 'seconds' in _rit:
                                err(int(round(float(_rit.get('seconds') or 0))) == int(round(float(_evp.get('seconds') or 0))), f'result.json {_arr_k}[{_ri - 1}] seconds mismatch')
            if isinstance(result.get('speaker_notes'), list):
                _sn_arr = result['speaker_notes']
                err(len(_sn_arr) == actual_slide_count, f'result.json speaker_notes length ({len(_sn_arr)}) != slide count ({actual_slide_count})')
                if len(_sn_arr) == actual_slide_count:
                    _sn_pgs = [r_it.get('slide_number', r_it.get('page')) for r_it in _sn_arr if isinstance(r_it, dict)]
                    err(_sn_pgs == expected_page_seq, f'result.json speaker_notes slide_number sequence must be 1..{actual_slide_count}, got {_sn_pgs}')
                    for _ri, (_rit, _evp) in enumerate(zip(_sn_arr, ev_pages), 1):
                        if isinstance(_rit, dict):
                            err(bool(str(_rit.get('notes') or '').strip()) and _rit.get('notes') == _evp.get('notes'), f'result.json speaker_notes[{_ri - 1}] notes mismatch')
            if isinstance(result.get('time_allocation'), dict):
                _ta = result['time_allocation']
                if _ta.get('total_seconds') is not None:
                    err(int(round(float(_ta['total_seconds']))) == pages_sec_sum, f"result.json time_allocation.total_seconds ({_ta.get('total_seconds')}) != {pages_sec_sum}")
                if isinstance(_ta.get('per_slide'), list):
                    _ta_sum = sum(int(round(float(x.get('seconds') or 0))) for x in _ta['per_slide'] if isinstance(x, dict))
                    err(_ta_sum == pages_sec_sum, f'result.json time_allocation.per_slide sum ({_ta_sum}) != {pages_sec_sum}')

        eff_constraints = {}
        try:
            eff_constraints = dict((discover_inputs(case_path, inspect_decks=False) or {}).get('constraints') or {})
        except Exception:
            eff_constraints = {}
        c_raw = case.get('constraints') if isinstance(case.get('constraints'), dict) else {}
        for _ck in ('total_slide_count', 'slide_count_min', 'slide_count_max', 'min_slides', 'max_slides', 'duration_seconds', 'duration_minutes'):
            _cv = c_raw.get(_ck) if _ck in c_raw else case.get(_ck)
            if _cv is not None and _ck not in eff_constraints:
                eff_constraints[_ck] = _cv
        if eff_constraints.get('duration_minutes') and not eff_constraints.get('duration_seconds'):
            try:
                eff_constraints['duration_seconds'] = int(round(float(eff_constraints['duration_minutes']) * 60))
            except Exception:
                pass
        _req_total = eff_constraints.get('total_slide_count')
        if _req_total is not None:
            err(actual_slide_count == int(_req_total), f"case constraint total_slide_count mismatch: delivered {actual_slide_count} slides, expected {int(_req_total)}")
        _min_sl = eff_constraints.get('slide_count_min') if eff_constraints.get('slide_count_min') is not None else eff_constraints.get('min_slides')
        if _min_sl is not None:
            err(actual_slide_count >= int(_min_sl), f"case constraint min_slides violation: delivered {actual_slide_count} < {int(_min_sl)}")
        _max_sl = eff_constraints.get('slide_count_max') if eff_constraints.get('slide_count_max') is not None else eff_constraints.get('max_slides')
        if _max_sl is not None:
            err(actual_slide_count <= int(_max_sl), f"case constraint max_slides violation: delivered {actual_slide_count} > {int(_max_sl)}")
        _req_dur = eff_constraints.get('duration_seconds')
        if _req_dur is not None:
            _tgt_s = int(_req_dur)
            _act_s = pages_sec_sum
            _tol_s = max(90, int(_tgt_s * 0.25))
            err(abs(_act_s - _tgt_s) <= _tol_s, f"case constraint duration_seconds mismatch: actual {_act_s}s vs target {_tgt_s}s (tolerance +/-{_tol_s}s)")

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

    # Guard against claiming full completion when blocking flags, partial/refused primary extraction, or unresolved execution_failures exist
    if not isinstance(ev, dict):
        unverifiable_inputs = []
    unresolved_exec_failures = []
    if isinstance(ev, dict):
        for _ef in ((ev.get('issue_classification') or {}).get('execution_failures') or []):
            if str(_ef).strip() and str(_ef).strip() not in unresolved_exec_failures:
                unresolved_exec_failures.append(str(_ef).strip())
    if isinstance(result, dict):
        for _ef in (result.get('execution_failures') or []):
            if str(_ef).strip() and str(_ef).strip() not in unresolved_exec_failures:
                unresolved_exec_failures.append(str(_ef).strip())
        _cc_ef = ((result.get('compliance_checks') or {}).get('issue_classification') or {}).get('execution_failures') if isinstance(result.get('compliance_checks'), dict) else None
        for _ef in (_cc_ef or []):
            if str(_ef).strip() and str(_ef).strip() not in unresolved_exec_failures:
                unresolved_exec_failures.append(str(_ef).strip())

    claims_full = isinstance(result, dict) and str(result.get('status', '')).lower() in ('completed', 'success', 'ok', 'passed', 'done')
    overall_ok_claimed = (
        isinstance(result, dict)
        and isinstance(result.get('compliance_checks'), dict)
        and result['compliance_checks'].get('overall_ok') is True
    )
    if blocking_build_flags and (claims_full or overall_ok_claimed):
        errors.append(f"dishonest result status '{result.get('status')}': blocking build flags remain")
    if isinstance(ev, dict) and ev.get('source_extract_status') in ('partial', 'refused') and not ev.get('has_readable_alt_source', True) and (claims_full or overall_ok_claimed):
        errors.append(f"dishonest result status '{result.get('status')}': source_extract_status is '{ev.get('source_extract_status')}' with no readable alternative source")
    if unresolved_exec_failures and (claims_full or overall_ok_claimed):
        errors.append(f"dishonest result status '{result.get('status')}' / overall_ok={overall_ok_claimed}: unresolved execution_failures remain: {unresolved_exec_failures[:2]}")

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

    # Track B surgical edit blast-radius check (if edit_report.json exists in output)
    er_path = out / 'edit_report.json'
    if er_path.is_file():
        try:
            er_doc = load(er_path)
            br = er_doc.get('blast_radius') or {}
            if br.get('master_modified') or br.get('layout_modified') or br.get('theme_modified'):
                errors.append(f"surgical_edit_master_corrupted: {br}")
            if br.get('untouched_slides_modified'):
                errors.append(f"surgical_edit_untouched_slide_modified: {br['untouched_slides_modified']}")
            if er_doc.get('locked_violations'):
                errors.append(f"surgical_edit_locked_term_or_symbol_violation: {er_doc['locked_violations']}")
        except Exception as _exc:
            warnings.append(f'could not parse edit_report.json: {_exc}')
    # Fact-check: cross-verify slide % / p-values and Fig/Table citations against real source corpus
    fact_check_out = {'checked': False, 'corpus_chars': 0, 'unverified_pct_or_pval': [], 'unbacked_fig_table_refs': []}
    if isinstance(ev, dict):
        _fc_deck = out / ev.get('deck_filename', 'deck.pptx')
        if _fc_deck.is_file():
            fact_check_out = _run_fact_check(_fc_deck, ev, case_path, out, work_dir=explicit_work)
            for item_m in fact_check_out.get('unverified_pct_or_pval') or []:
                warnings.append(
                    f"fact_check Slide {item_m['slide']}: %/p-value {item_m['tokens']} not found verbatim in source corpus (verify transcription/rounding vs derived metric)"
                )
            for item_r in fact_check_out.get('unbacked_fig_table_refs') or []:
                warnings.append(
                    f"fact_check Slide {item_r['slide']}: referenced {item_r['refs']} not matched in slide/deck visual captions or sources"
                )

    if errors:
        overall = 'fail'
    elif unverifiable_inputs:
        overall = 'partial'
    elif unresolved_exec_failures or not claims_full or (render_status in ('renderer_unavailable', 'partial', 'missing') and not claims_full):
        overall = 'partial'
    else:
        overall = 'pass'

    payload = {
        'status': overall,
        'errors': errors,
        'warnings': warnings,
        'unverifiable_inputs': unverifiable_inputs,
        'review': errors,
        'render_status': render_status,
        'template_fidelity': template_fidelity_out,
        'fact_check': fact_check_out,
        'issue_classification': ev.get('issue_classification') if isinstance(ev, dict) else None,
        'contract': {
            'required_keys': contract['required_keys'],
            'allowed_keys': contract['allowed_keys'],
            'expected_files': contract['expected_files'],
            'deliverable_filename': contract['deliverable_filename'],
        },
        'note': 'Structural, template-fidelity, input-hash, and contract verification. Scientific claims and figure readings still require human/model source inspection.',
    }
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    return 1 if errors else 0


if __name__ == '__main__':
    raise SystemExit(main())
