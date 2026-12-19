"""Inspect, recompose, finalize and audit academic OOXML presentations. Python >= 3.9 stdlib only."""
import sys, json, re, math, hashlib, zipfile, zlib, posixpath as pp, shutil, subprocess, tempfile, fnmatch
from pathlib import Path
import xml.etree.ElementTree as X
from urllib.parse import unquote
from io import BytesIO
from unicodedata import east_asian_width

BASE = 'http://schemas.openxmlformats.org/'
NS = dict(
    p=BASE + 'presentationml/2006/main',
    a=BASE + 'drawingml/2006/main',
    r=BASE + 'officeDocument/2006/relationships',
    c=BASE + 'package/2006/content-types',
    b=BASE + 'package/2006/relationships',
)
for _k, _v in NS.items():
    X.register_namespace(_k, _v)

P = 'ppt/presentation.xml'
CT = '[Content_Types].xml'

CONTRACT_META_KEYS = {
    'required', 'required_keys', 'required_top_level_keys', 'required_fields', 'fields', 'properties',
    'expected_files', 'expected_artifacts', 'output_files', 'artifacts', 'files',
    'deliverable_filename', 'output_filename', 'filename', 'pptx_filename',
    'schema', 'result_json', 'result_schema', 'type', 'additionalProperties',
    'allowed_top_level_keys', 'allowed_keys',
    'status_enum', 'allowed_statuses', 'description', 'title', 'notes', 'version',
    'format', '$schema', 'definitions', '$defs', 'minItems', 'items', 'const', 'enum',
}
CONTRACT_CONTAINER_KEYS = {
    'required', 'required_keys', 'required_top_level_keys', 'required_fields',
    'fields', 'properties', 'schema', 'result_json', 'result_schema',
}
ENV_PARTIAL_HINTS = ('renderer_unavailable', 'missing office renderer', 'no pdftoppm', 'no pdftotext', 'libreoffice', 'soffice')
PH_DEFAULT_IDX = {'title': 0, 'ctrTitle': 0, 'body': 1, 'subTitle': 1, 'obj': 1, 'dt': 10, 'ftr': 11, 'sldNum': 12}


def tag(s):
    k, local = s.split(':')
    return '{' + NS[k] + '}' + local


def sub(e, s, **kw):
    return X.SubElement(e, tag(s), {k: str(v) for k, v in kw.items()})


def xml(e):
    b = X.tostring(e, encoding='utf-8', xml_declaration=True)
    for k in ('b', 'c'):
        if e.tag.startswith('{' + NS[k] + '}'):
            b = (
                b.replace(('xmlns:' + k + '=').encode(), b'xmlns=')
                .replace(('<' + k + ':').encode(), b'<')
                .replace(('</' + k + ':').encode(), b'</')
            )
    return b


def sha(b):
    return hashlib.sha256(b).hexdigest()


def dump(path, data):
    Path(path).write_text(json.dumps(data, ensure_ascii=False, indent=2) + '\n', encoding='utf-8', newline='\n')


def read(p):
    return json.loads(Path(p).read_text(encoding='utf-8-sig'))


def relpath(p):
    return pp.join(pp.dirname(p), '_rels', pp.basename(p) + '.rels')


def target(p, t):
    return pp.normpath(pp.join(pp.dirname(p), unquote(t))).lstrip('/')


def links(z, p):
    if relpath(p) not in z:
        return {}
    return {
        e.get('Id'): (e.get('Type').split('/')[-1], target(p, e.get('Target')))
        for e in X.fromstring(z[relpath(p)])
        if e.get('TargetMode') != 'External'
    }


def related(z, p, k):
    return [t for a, t in links(z, p).values() if a == k]


def link(rels, p, t, k):
    i = 1
    while any(e.get('Id') == 'rId' + str(i) for e in rels):
        i += 1
    rid = 'rId' + str(i)
    sub(rels, 'b:Relationship', Id=rid, Target=pp.relpath(t, pp.dirname(p)), Type=NS['r'] + '/' + k)
    return rid


def pkg(p):
    with zipfile.ZipFile(p) as f:
        return {n: f.read(n) for n in f.namelist() if not n.endswith('/')}


def slides(z):
    r = links(z, P)
    return [r[e.get(tag('r:id'))][1] for e in X.fromstring(z[P]).findall('p:sldIdLst/p:sldId', NS)]


def paragraphs(e):
    return [''.join(t.text or '' for t in p.iter(tag('a:t'))) for p in e.iter(tag('a:p'))]


# ---------------------------------------------------------------------------
# Color & contrast helpers (WCAG 2.1)
# ---------------------------------------------------------------------------

def norm_hex(c):
    if not c:
        return None
    s = str(c).strip().lstrip('#').upper()
    if len(s) == 3 and re.fullmatch(r'[0-9A-F]{3}', s):
        s = ''.join(ch * 2 for ch in s)
    return s if re.fullmatch(r'[0-9A-F]{6}', s) else None


def hex_lum(h):
    h = norm_hex(h) or 'FFFFFF'
    vals = []
    for i in (0, 2, 4):
        v = int(h[i:i + 2], 16) / 255.0
        vals.append(v / 12.92 if v <= 0.03928 else ((v + 0.055) / 1.055) ** 2.4)
    return 0.2126 * vals[0] + 0.7152 * vals[1] + 0.0722 * vals[2]


def contrast_ratio(h1, h2):
    l1, l2 = hex_lum(h1), hex_lum(h2)
    hi, lo = max(l1, l2), min(l1, l2)
    return (hi + 0.05) / (lo + 0.05)


def blend_hex(h1, h2, w1=0.5):
    a, b = norm_hex(h1) or 'FFFFFF', norm_hex(h2) or '000000'
    out = []
    for i in (0, 2, 4):
        c1, c2 = int(a[i:i + 2], 16), int(b[i:i + 2], 16)
        out.append(max(0, min(255, round(c1 * w1 + c2 * (1.0 - w1)))))
    return '%02X%02X%02X' % tuple(out)


def pick_text_color(bg_hex, preferred=None, min_ratio=4.5):
    bg = norm_hex(bg_hex) or 'FFFFFF'
    pref = norm_hex(preferred)
    if pref and contrast_ratio(bg, pref) >= min_ratio:
        return pref
    dark_tx, light_tx = '111827', 'F8FAFC'
    return dark_tx if contrast_ratio(bg, dark_tx) >= contrast_ratio(bg, light_tx) else light_tx


# ---------------------------------------------------------------------------
# Harbor output_contract parser (shared by deck.py and verify.py)
# ---------------------------------------------------------------------------

def parse_contract(case):
    """Unpack Harbor output_contract across common schema styles without leaking meta keys."""
    spec = case.get('output_contract', {})
    required_keys = []
    expected_files = []
    deliverable_filename = None
    properties = {}
    allowed_keys = None
    status_enum = None
    free_text = False

    def add_key(k):
        if isinstance(k, str):
            ks = k.strip()
            if ks and len(ks) <= 80 and ks not in CONTRACT_META_KEYS and ks not in required_keys:
                required_keys.append(ks)

    def add_file(f):
        if isinstance(f, str):
            fs = f.strip()
            if fs and fs not in expected_files:
                expected_files.append(fs)

    def extract_key_list(items):
        if isinstance(items, list):
            for it in items:
                if isinstance(it, str):
                    add_key(it)
                elif isinstance(it, dict):
                    add_key(it.get('name') or it.get('key'))
        elif isinstance(items, dict):
            for k in items:
                add_key(k)

    if isinstance(spec, str):
        free_text = True
    elif isinstance(spec, list):
        extract_key_list(spec)
    elif isinstance(spec, dict):
        # Unwrap nested schema / result_json / result_schema containers if present
        sources = [spec]
        for sub_key in ('schema', 'result_json', 'result_schema'):
            nested = spec.get(sub_key)
            if isinstance(nested, dict):
                sources.append(nested)
                if isinstance(nested.get('schema'), dict):
                    sources.append(nested['schema'])

        no_additional = False
        for src in sources:
            if isinstance(src.get('properties'), dict):
                for pk, pv in src['properties'].items():
                    if pk not in CONTRACT_META_KEYS:
                        properties[pk] = pv if isinstance(pv, dict) else {'type': str(pv)}
            for ck in ('required', 'required_keys', 'required_top_level_keys', 'required_fields', 'fields'):
                if ck in src and src[ck] is not None:
                    extract_key_list(src[ck])
            for fk in ('expected_files', 'expected_artifacts', 'output_files', 'artifacts', 'files'):
                val = src.get(fk)
                if isinstance(val, list):
                    for f in val:
                        if isinstance(f, str):
                            add_file(f)
                        elif isinstance(f, dict) and (f.get('path') or f.get('name')):
                            add_file(f.get('path') or f.get('name'))
                elif isinstance(val, dict):
                    for fv in val.values():
                        if isinstance(fv, str):
                            add_file(fv)
            for dk in ('deliverable_filename', 'output_filename', 'pptx_filename', 'filename'):
                dv = src.get(dk)
                if isinstance(dv, str) and dv.strip():
                    if not deliverable_filename:
                        deliverable_filename = dv.strip()
                    add_file(dv.strip())
            for sk in ('status_enum', 'allowed_statuses'):
                if isinstance(src.get(sk), list) and src[sk]:
                    status_enum = [str(x) for x in src[sk]]
            if isinstance(src.get('allowed_top_level_keys'), list):
                allowed_keys = set(str(x) for x in src['allowed_top_level_keys'])
            elif isinstance(src.get('allowed_keys'), list):
                allowed_keys = set(str(x) for x in src['allowed_keys'])
            if src.get('additionalProperties') is False:
                no_additional = True

        # If properties exist but no explicit required list was given, infer from properties
        if not required_keys and properties:
            flagged = [k for k, v in properties.items() if isinstance(v, dict) and v.get('required') is True]
            for k in (flagged or list(properties.keys())):
                add_key(k)

        # Fallback: flat dict with no container keys (skip all meta keys)
        if not required_keys and not any(k in spec for k in CONTRACT_CONTAINER_KEYS):
            for k in spec:
                if k not in CONTRACT_META_KEYS:
                    add_key(k)

        # When additionalProperties is false and no explicit allowed_top_level_keys was given,
        # derive the strict allowed set from properties U required_keys (works even without properties!)
        if allowed_keys is None and no_additional:
            inferred = set(properties.keys()) | set(required_keys)
            if inferred:
                allowed_keys = inferred

        if not status_enum and isinstance(properties.get('status'), dict) and isinstance(properties['status'].get('enum'), list):
            status_enum = [str(x) for x in properties['status']['enum']]

    # Top-level case hints for deliverable filename
    if not deliverable_filename:
        for dk in ('deliverable_filename', 'output_filename', 'pptx_filename'):
            dv = case.get(dk)
            if isinstance(dv, str) and dv.strip():
                deliverable_filename = dv.strip()
                add_file(dv.strip())
                break
    if not deliverable_filename:
        pptx_candidates = [f for f in expected_files if f.lower().endswith('.pptx') and '*' not in f]
        if len(pptx_candidates) == 1:
            deliverable_filename = pptx_candidates[0]
        elif len(pptx_candidates) > 1:
            pres_hit = next((f for f in pptx_candidates if f.lower().endswith('presentation.pptx')), None)
            if pres_hit:
                deliverable_filename = pres_hit

    if not deliverable_filename:
        all_contract_keys = set(required_keys) | set(properties.keys()) | (set(allowed_keys) if allowed_keys else set())
        mentions_pres = (
            any(ef.lower().endswith('presentation.pptx') for ef in expected_files)
            or (isinstance(spec, str) and 'presentation.pptx' in spec.lower())
            or any(
                isinstance(case.get(tk), str) and 'presentation.pptx' in case[tk].lower()
                for tk in ('formal_inputs', 'instructions', 'task', 'description', 'output_requirements')
            )
        )
        if mentions_pres or 'editable_source' in all_contract_keys or 'presentation_path' in all_contract_keys:
            deliverable_filename = 'presentation.pptx'

    return dict(
        required_keys=required_keys,
        expected_files=expected_files,
        deliverable_filename=deliverable_filename,
        properties=properties,
        allowed_keys=sorted(allowed_keys) if allowed_keys is not None else None,
        status_enum=status_enum,
        free_text=free_text,
    )


def safe_rel_filename(name, default='deck.pptx'):
    raw = str(name or '').strip() or default
    raw = raw.replace('\\', '/').lstrip('/')
    parts = [p for p in raw.split('/') if p and p not in ('.', '..')]
    clean = '/'.join(parts) if parts else default
    if not clean.lower().endswith('.pptx'):
        clean += '.pptx'
    return clean


# ---------------------------------------------------------------------------
# Runtime input discovery (case.json, material.json, slide-workorder.json, PPTX/POTX)
# ---------------------------------------------------------------------------

def _iter_nested_dicts(obj, max_depth=5):
    if max_depth < 0:
        return
    if isinstance(obj, dict):
        yield obj
        for v in obj.values():
            if isinstance(v, (dict, list)):
                yield from _iter_nested_dicts(v, max_depth - 1)
    elif isinstance(obj, list):
        for it in obj:
            if isinstance(it, (dict, list)):
                yield from _iter_nested_dicts(it, max_depth - 1)


def _find_first_val(objs, keys, pred=None):
    for root_obj in objs:
        for d in _iter_nested_dicts(root_obj):
            for k in keys:
                if k in d and d[k] is not None:
                    v = d[k]
                    if pred is None or pred(v):
                        return v
    return None


def _resolve_existing_path(val, search_dirs):
    if not isinstance(val, str) or not val.strip():
        return None
    raw = val.strip()
    p = Path(raw)
    if p.is_absolute() and p.is_file():
        return p.resolve()
    for d in search_dirs:
        if d is None:
            continue
        cand = Path(d) / raw
        if cand.is_file():
            return cand.resolve()
        cand_name = Path(d) / Path(raw).name
        if cand_name.is_file():
            return cand_name.resolve()
    return None


def discover_inputs(input_root, inspect_decks=False):
    """Discover runtime /input files: case.json, material.json, artifacts/*workorder*.json, target-template, starting-deck."""
    p = Path(input_root).resolve()
    explicit_case = None
    if p.is_file():
        root = p.parent
        if p.suffix.lower() == '.json':
            explicit_case = p
    else:
        root = p

    skip_dir_names = {'__pycache__', '.git', '.venv', 'venv', 'node_modules', 'output', 'out'}
    all_files = []
    if root.is_dir():
        def _walk(cur, depth=0):
            if depth > 4:
                return
            try:
                entries = sorted(cur.iterdir(), key=lambda x: (not x.is_dir(), x.name.lower()))
            except OSError:
                return
            for entry in entries:
                if entry.is_dir():
                    low = entry.name.lower()
                    if low in skip_dir_names or low.startswith(('rev', '_blind', '_v2_', '.')):
                        continue
                    if (entry / 'evidence.json').exists() or (entry / 'result.json').exists():
                        continue
                    _walk(entry, depth + 1)
                elif entry.is_file():
                    all_files.append(entry.resolve())
        _walk(root, 0)

    def _rel(fp):
        try:
            return str(fp.relative_to(root)).replace('\\', '/')
        except ValueError:
            return str(fp)

    case_file = explicit_case
    if case_file is None:
        case_file = next((f for f in all_files if f.name.lower() == 'case.json' and f.parent == root), None)
        if case_file is None:
            case_file = next((f for f in all_files if f.name.lower() == 'case.json'), None)

    material_file = next((f for f in all_files if f.name.lower() == 'material.json' and f.parent == root), None)
    if material_file is None:
        material_file = next((f for f in all_files if f.name.lower() == 'material.json'), None)

    workorder_files = []
    for f in all_files:
        low = f.name.lower()
        if f.suffix.lower() == '.json' and ('workorder' in low or 'work_order' in low or 'work-order' in low):
            workorder_files.append(f)
    workorder_files.sort(key=lambda f: (0 if 'slide-workorder' in f.name.lower() else 1, len(_rel(f)), _rel(f)))

    task_files = [
        f for f in all_files
        if f.name.lower() in ('task.md', 'prompt.md', 'instructions.md', 'brief.md', 'output-contract.md')
    ]

    def _safe_json(fp):
        if fp is None or not fp.is_file():
            return {}
        try:
            obj = read(fp)
            return obj if isinstance(obj, dict) else {}
        except Exception:
            return {}

    case_data = _safe_json(case_file)
    material_data = _safe_json(material_file)
    workorder_datas = [_safe_json(wf) for wf in workorder_files]
    # Priority for deck constraints: workorders -> case.json -> material.json
    priority_objs = [*workorder_datas, case_data, material_data]

    pptx_files = [f for f in all_files if f.suffix.lower() in ('.pptx', '.potx')]
    search_dirs = [root, root / 'artifacts', *[wf.parent for wf in workorder_files]]

    # Locate target_template (.pptx/.potx)
    tmpl_hint = _find_first_val(
        priority_objs,
        ('target_template', 'target_template_path', 'template', 'template_path', 'template_file'),
        pred=lambda v: isinstance(v, str) and v.strip(),
    )
    target_template = _resolve_existing_path(tmpl_hint, search_dirs)
    if target_template is None and pptx_files:
        def _tmpl_rank(f):
            low = f.name.lower()
            if 'target-template' in low or 'target_template' in low:
                return (0, _rel(f))
            if f.suffix.lower() == '.potx':
                return (1, _rel(f))
            if 'template' in low or 'master' in low:
                return (2, _rel(f))
            return (9, _rel(f))
        ranked_t = sorted(pptx_files, key=_tmpl_rank)
        if _tmpl_rank(ranked_t[0])[0] < 9:
            target_template = ranked_t[0]

    # Locate starting_deck (.pptx)
    start_hint = _find_first_val(
        priority_objs,
        ('starting_deck', 'starting_deck_path', 'starting', 'starting_path', 'source_deck', 'base_deck', 'input_deck'),
        pred=lambda v: isinstance(v, str) and v.strip(),
    )
    starting_deck = _resolve_existing_path(start_hint, search_dirs)
    if starting_deck == target_template:
        starting_deck = None
    if starting_deck is None and pptx_files:
        rem = [f for f in pptx_files if f != target_template]
        def _start_rank(f):
            low = f.name.lower()
            if 'starting-deck' in low or 'starting_deck' in low:
                return (0, _rel(f))
            if 'starting' in low or low.startswith('start'):
                return (1, _rel(f))
            if 'source' in low or 'draft' in low or 'original' in low or 'existing' in low:
                return (2, _rel(f))
            return (9, _rel(f))
        if rem:
            ranked_s = sorted(rem, key=_start_rank)
            if _start_rank(ranked_s[0])[0] < 9:
                starting_deck = ranked_s[0]

    # Contract parsing (merge output_contract from case.json or workorder if absent in case.json)
    contract_case = dict(case_data)
    if not contract_case.get('output_contract'):
        wo_oc = _find_first_val(workorder_datas, ('output_contract',))
        if wo_oc is not None:
            contract_case['output_contract'] = wo_oc
    contract = parse_contract(contract_case) if contract_case else parse_contract({})

    # Extract explicit or inferred constraints
    case_id = _find_first_val(priority_objs, ('case_id', 'id'), pred=lambda v: isinstance(v, str) and v.strip())
    mode = _find_first_val(
        priority_objs,
        ('mode', 'requested_mode', 'task_mode', 'workflow_mode', 'adaptation_mode', 'operation_mode'),
        pred=lambda v: isinstance(v, str) and v.strip(),
    )
    raw_count = _find_first_val(
        priority_objs,
        ('total_slide_count', 'exact_slide_count', 'target_slide_count', 'slide_count', 'num_slides', 'page_count', 'count'),
        pred=lambda v: isinstance(v, int) and not isinstance(v, bool) and v > 0,
    )
    min_slides = _find_first_val(priority_objs, ('min_slides', 'slides_min', 'min_pages'), pred=lambda v: isinstance(v, int) and not isinstance(v, bool) and v > 0)
    max_slides = _find_first_val(priority_objs, ('max_slides', 'slides_max', 'max_pages'), pred=lambda v: isinstance(v, int) and not isinstance(v, bool) and v > 0)
    raw_secs = _find_first_val(
        priority_objs,
        ('duration_seconds', 'time_budget_seconds', 'target_seconds', 'total_seconds', 'seconds'),
        pred=lambda v: isinstance(v, (int, float)) and not isinstance(v, bool) and v > 0,
    )
    if raw_secs is None:
        raw_mins = _find_first_val(
            priority_objs,
            ('duration_minutes', 'time_budget_minutes', 'target_minutes', 'minutes'),
            pred=lambda v: isinstance(v, (int, float)) and not isinstance(v, bool) and v > 0,
        )
        if raw_mins is not None:
            raw_secs = int(round(float(raw_mins) * 60))
    else:
        raw_secs = int(round(float(raw_secs)))

    audience = _find_first_val(priority_objs, ('audience', 'target_audience'), pred=lambda v: isinstance(v, str) and v.strip())
    language = _find_first_val(priority_objs, ('language', 'lang'), pred=lambda v: isinstance(v, str) and v.strip())
    source_preservation = _find_first_val(
        priority_objs,
        ('source_preservation', 'preserve_sources', 'preserve_slides', 'keep_slides', 'source_retention'),
    )
    template_inheritance = _find_first_val(
        priority_objs,
        ('template_inheritance', 'preserve_template', 'strict_template', 'mandatory_master', 'master_lock'),
    )

    lock_keys = (
        'locked_fields', 'locked_slides', 'locked_terms', 'locked_fonts', 'locked_metrics',
        'must_keep', 'forbidden_changes', 'locks', 'preservation_rules', 'required_sections',
    )
    locked_requirements = {}
    for lk in lock_keys:
        val = _find_first_val(priority_objs, (lk,))
        if val is not None:
            locked_requirements[lk] = val

    # Deliverable filename resolution: workorder explicit -> contract -> presentation.pptx when workorder/task mentions it
    deliv_name = contract.get('deliverable_filename')
    if not deliv_name:
        wo_deliv = _find_first_val(
            [*workorder_datas, material_data],
            ('deliverable_filename', 'output_filename', 'pptx_filename', 'output_pptx', 'editable_source'),
            pred=lambda v: isinstance(v, str) and v.strip().lower().endswith('.pptx'),
        )
        if wo_deliv:
            deliv_name = safe_rel_filename(Path(wo_deliv).name)
    if not deliv_name:
        mentions_pres = bool(workorder_files)
        if not mentions_pres:
            for tfp in task_files:
                try:
                    if 'presentation.pptx' in tfp.read_text(encoding='utf-8', errors='replace').lower():
                        mentions_pres = True
                        break
                except OSError:
                    pass
        if mentions_pres:
            deliv_name = 'presentation.pptx'

    known = {x for x in [case_file, material_file, target_template, starting_deck, *workorder_files] if x is not None}
    other_materials = [str(f) for f in all_files if f not in known]

    info = dict(
        schema_version='intake/v1',
        input_root=str(root),
        case_id=case_id,
        case_file=str(case_file) if case_file else None,
        material_file=str(material_file) if material_file else None,
        workorder_files=[str(wf) for wf in workorder_files],
        task_files=[str(tf) for tf in task_files],
        target_template=str(target_template) if target_template else None,
        starting_deck=str(starting_deck) if starting_deck else None,
        other_materials=other_materials,
        deliverable_filename=deliv_name,
        constraints=dict(
            mode=mode,
            total_slide_count=raw_count,
            min_slides=min_slides,
            max_slides=max_slides,
            duration_seconds=raw_secs,
            audience=audience,
            language=language,
            source_preservation=source_preservation,
            template_inheritance=template_inheritance,
            locked_requirements=locked_requirements,
        ),
        output_contract=contract,
    )

    if inspect_decks:
        if target_template and target_template.is_file():
            try:
                tm = inspect(pkg(target_template))
                m_list = list(tm.get('masters', {}).values())
                info['target_template_summary'] = dict(
                    path=str(target_template),
                    size_pt=tm.get('size_pt'),
                    layout_count=len(tm.get('layouts', [])),
                    layouts=[dict(path=ly['path'], name=ly['name'], type=ly['type'], is_dark=ly['is_dark']) for ly in tm.get('layouts', [])],
                    is_dark=bool(m_list[0].get('is_dark')) if m_list else False,
                    themes=list(tm.get('themes', {}).keys()),
                )
            except Exception as e:
                info['target_template_summary'] = dict(path=str(target_template), error=str(e))
        if starting_deck and starting_deck.is_file():
            try:
                sm = inspect(pkg(starting_deck))
                info['starting_deck_summary'] = dict(
                    path=str(starting_deck),
                    size_pt=sm.get('size_pt'),
                    slide_count=len(sm.get('slides', [])),
                    tables_count=sum(len(sl.get('tables', [])) for sl in sm.get('slides', [])),
                    images_count=sum(len(sl.get('images', [])) for sl in sm.get('slides', [])),
                )
            except Exception as e:
                info['starting_deck_summary'] = dict(path=str(starting_deck), error=str(e))
    return info


def intake(input_root, out_json, draft_plan_path=None):
    """CLI handler: discover runtime inputs & constraints, write intake.json, and optionally emit plan.draft.json."""
    info = discover_inputs(input_root, inspect_decks=True)
    out_p = Path(out_json)
    out_p.parent.mkdir(parents=True, exist_ok=True)
    dump(out_p, info)
    draft_summary = None
    if draft_plan_path:
        draft_summary = draft_plan(input_root, draft_plan_path, info=info, quiet=True)
    payload = {
        'intake_path': str(out_p),
        'case_id': info.get('case_id'),
        'target_template': info.get('target_template'),
        'starting_deck': info.get('starting_deck'),
        'workorder_count': len(info.get('workorder_files', [])),
        'deliverable_filename': info.get('deliverable_filename'),
        'mode': info['constraints'].get('mode'),
        'total_slide_count': info['constraints'].get('total_slide_count'),
        'duration_seconds': info['constraints'].get('duration_seconds'),
        'required_keys': info['output_contract'].get('required_keys', []),
    }
    if draft_summary:
        payload['draft_plan'] = draft_summary['draft_plan']
        payload['draft_slides'] = draft_summary['slides']
    print(json.dumps(payload, ensure_ascii=False))
    return info


def _resolve_patch_file(val, plan_base, patch_base):
    if not isinstance(val, str) or not val.strip():
        return val
    p = Path(val)
    if p.is_absolute():
        return str(p)
    if plan_base and (Path(plan_base) / p).exists():
        return val
    if patch_base and (Path(patch_base) / p).exists():
        return str((Path(patch_base) / p).resolve())
    return val


def apply_plan_patch(plan, patch, plan_base=None, patch_base=None):
    """Merge a compact (<2 KB) partial plan_patch.json into a full plan skeleton without rewriting the whole plan."""
    if not isinstance(patch, dict):
        return plan
    merged = json.loads(json.dumps(plan))

    for tk in (
        'case_id', 'deliverable_filename', 'output_name', 'output_filename',
        'audience', 'count', 'seconds', 'omissions',
        'missing_materials', 'cannot_determine', 'execution_failures',
    ):
        if tk in patch and patch[tk] is not None:
            merged[tk] = patch[tk]

    for pk in ('template', 'starting'):
        if pk in patch and patch[pk]:
            merged[pk] = _resolve_patch_file(patch[pk], plan_base, patch_base)

    if 'materials' in patch and isinstance(patch['materials'], list):
        merged['materials'] = [_resolve_patch_file(m, plan_base, patch_base) for m in patch['materials']]
    if 'add_materials' in patch and isinstance(patch['add_materials'], list):
        cur_mats = list(merged.get('materials') or [])
        for m in patch['add_materials']:
            rm = _resolve_patch_file(m, plan_base, patch_base)
            if rm not in cur_mats:
                cur_mats.append(rm)
        merged['materials'] = cur_mats

    if isinstance(patch.get('style'), dict):
        merged['style'] = {**(merged.get('style') or {}), **patch['style']}

    slides_list = list(merged.get('slides') or [])
    orig_len = len(slides_list)

    # Optional slide removals (1-based page numbers)
    remove_pages = patch.get('remove_pages')
    if isinstance(remove_pages, list) and remove_pages:
        rem_set = {int(x) for x in remove_pages if isinstance(x, int) or (isinstance(x, str) and x.isdigit())}
        slides_list = [sl for idx_r, sl in enumerate(slides_list, 1) if idx_r not in rem_set]

    # Collect per-slide patches from list or {"1": {...}} dict under slides / slide_patches / pages
    raw_sp = None
    for sp_key in ('slides', 'slide_patches', 'pages'):
        if sp_key in patch and patch[sp_key] is not None:
            raw_sp = patch[sp_key]
            break

    patch_items = []
    if isinstance(raw_sp, dict):
        for k_pg, v_sp in raw_sp.items():
            if isinstance(v_sp, dict) and str(k_pg).isdigit():
                patch_items.append((int(k_pg), v_sp))
    elif isinstance(raw_sp, list):
        for seq_i, item in enumerate(raw_sp, 1):
            if not isinstance(item, dict):
                continue
            pg_num = item.get('page', item.get('slide_number', item.get('slide')))
            if pg_num is None and isinstance(item.get('index'), int):
                pg_num = item['index'] + 1
            if pg_num is None:
                if item.get('op') == 'append':
                    pg_num = len(slides_list) + 1
                else:
                    pg_num = seq_i
            patch_items.append((int(pg_num), item))

    def _norm_visual(v):
        if isinstance(v, str):
            return dict(file=_resolve_patch_file(v, plan_base, patch_base), caption='', source='')
        if isinstance(v, dict):
            nv = dict(v)
            if 'file' in nv and isinstance(nv['file'], str):
                nv['file'] = _resolve_patch_file(nv['file'], plan_base, patch_base)
            return nv
        return v

    for pg_num, sp in patch_items:
        if pg_num < 1:
            continue
        while pg_num > len(slides_list):
            slides_list.append(dict(
                role='cover' if len(slides_list) == 0 else 'content',
                title=f'Slide {len(slides_list) + 1}',
                claim=f'Slide {len(slides_list) + 1}',
                body=[],
                from_pages=[],
                seconds=45,
                sources=[],
                notes='',
            ))
            slides_list[-1]['from'] = slides_list[-1].pop('from_pages')
        target_s = slides_list[pg_num - 1]
        for fk, fv in sp.items():
            if fk in ('page', 'slide_number', 'slide', 'index', 'op', 'table_caption', 'table_source'):
                continue
            if fk == 'bullets':
                target_s['body'] = list(fv) if isinstance(fv, list) else str(fv).splitlines()
            elif fk == 'speaker_notes':
                target_s['notes'] = fv
            elif fk == 'from_pages':
                target_s['from'] = fv
            elif fk == 'style' and isinstance(fv, dict):
                target_s['style'] = {**(target_s.get('style') or {}), **fv}
            elif fk == 'visuals' and isinstance(fv, list):
                target_s['visuals'] = [_norm_visual(v) for v in fv]
                target_s.pop('figures', None)
            elif fk == 'figures' and isinstance(fv, list):
                target_s['figures'] = [_norm_visual(v) for v in fv]
                target_s.pop('visuals', None)
            elif fk == 'figure' and fv is not None:
                target_s['visuals'] = [_norm_visual(fv)]
                target_s.pop('figures', None)
            elif fk == 'table' and isinstance(fv, list):
                src_list = sp.get('sources') or target_s.get('sources') or ['source material']
                cap_txt = sp.get('table_caption') or f"Table · {sp.get('title', target_s.get('title', f'Slide {pg_num}'))}"
                src_txt = sp.get('table_source') or (src_list[0] if src_list else 'source material')
                new_tbl = dict(table=fv, caption=cap_txt, source=src_txt)
                cur_vis = list(target_s.get('visuals') or [])
                replaced = False
                for vi, evis in enumerate(cur_vis):
                    if isinstance(evis, dict) and 'table' in evis:
                        cur_vis[vi] = new_tbl
                        replaced = True
                        break
                if not replaced:
                    cur_vis.append(new_tbl)
                target_s['visuals'] = cur_vis
            else:
                target_s[fk] = fv

    merged['slides'] = slides_list
    if len(slides_list) != orig_len and 'count' not in patch:
        merged['count'] = len(slides_list)
    if len(slides_list) != orig_len and 'seconds' not in patch:
        merged['seconds'] = sum(s.get('seconds', 0) for s in slides_list)
    return merged


def _classify_issues(ev, r, replay, has_pdf, pdf_required_by_contract, real_render_error):
    """Explicitly separate missing_materials, cannot_determine, and execution_failures per official rubric."""
    missing_materials = []
    cannot_determine = []
    execution_failures = []

    def _add(bucket, item):
        txt = str(item or '').strip()
        if txt and txt not in bucket:
            bucket.append(txt)

    # 1. Explicit agent-provided disclosures from plan/replay
    if isinstance(replay, dict):
        for item in (replay.get('missing_materials') or []):
            _add(missing_materials, item)
        for item in (replay.get('cannot_determine') or []):
            _add(cannot_determine, item)
        for item in (replay.get('execution_failures') or []):
            _add(execution_failures, item)

    # 2. Classify build-level and page-level flags
    missing_tokens = (
        'missing source', 'missing/invalid image', 'missing page source',
        'missing figure/table caption or source',
    )
    all_flags = [(None, fl) for fl in ev.get('flags', [])]
    for p in ev.get('pages', []):
        for fl in p.get('flags', []):
            all_flags.append((p['page'], fl))
    for pg, fl in all_flags:
        fl_s = str(fl)
        label = f'Slide {pg}: {fl_s}' if pg is not None else fl_s
        if any(tok in fl_s.lower() for tok in missing_tokens):
            _add(missing_materials, label)
        else:
            _add(execution_failures, label)

    # 3. Classify per-slide uncertainty & advisories into cannot_determine
    trivial_none = {'none', 'n/a', 'na', '无', '暂无', 'nil', '-'}
    for p in ev.get('pages', []):
        u = str(p.get('uncertainty') or '').strip()
        if u and u.casefold() not in trivial_none:
            _add(cannot_determine, f"Slide {p['page']}: {u}")
    for adv in ev.get('advisories', []):
        _add(cannot_determine, f'advisory: {adv}')

    # 4. Classify template fidelity & render/export outcomes
    tf = ev.get('template_fidelity') or {}
    if tf.get('ok') is False:
        _add(execution_failures, 'template_fidelity_failed: master/layout/theme SHA-256 mismatch or broken chain')
    if pdf_required_by_contract:
        _add(execution_failures, 'missing_required_pdf_deliverable: contract expected PDF not produced')
    if real_render_error and r:
        for iss in r.get('issues', []):
            _add(execution_failures, f'render_error: {iss}')
    elif r is not None and not has_pdf:
        _add(
            execution_failures,
            'pdf_export_unavailable: office renderer (libreoffice/soffice) not installed; editable PPTX succeeded but PDF/PNG export could not run',
        )
        _add(
            cannot_determine,
            'visual_layout_unverified_locally: pixel-level PDF/PNG inspection could not be performed without LibreOffice/soffice',
        )
    elif r is None:
        _add(
            cannot_determine,
            'visual_layout_unverified_locally: render step not executed yet; visual layout confirmation pending',
        )

    return dict(
        missing_materials=missing_materials,
        cannot_determine=cannot_determine,
        execution_failures=execution_failures,
    )


# ---------------------------------------------------------------------------
# OOXML inspection (templates, themes, placeholders, starting tables & shapes)
# ---------------------------------------------------------------------------

def _xfrm_box(elem):
    x = elem.find('p:spPr/a:xfrm', NS)
    if x is None:
        x = elem.find('p:xfrm', NS)
    if x is not None and x.find('a:off', NS) is not None and x.find('a:ext', NS) is not None:
        try:
            return [
                round(int(x.find('a:' + part, NS).get(a)) / 12700, 3)
                for part, a in [('off', 'x'), ('off', 'y'), ('ext', 'cx'), ('ext', 'cy')]
            ]
        except (TypeError, ValueError):
            return None
    return None


def family(t):
    return 'title' if t in ['title', 'ctrTitle'] else 'body' if t in ['obj', 'body', 'subTitle', 'pic', 'chart', 'tbl', 'media'] else t


def phs(z, path, master_slots=None):
    """Extract placeholders with collision-free idx assignment when idx is omitted in layout XML."""
    raw_items = []
    for shape in X.fromstring(z[path]).findall('.//p:sp', NS):
        ph = shape.find('p:nvSpPr/p:nvPr/p:ph', NS)
        if ph is None:
            continue
        raw_idx_str = ph.get('idx')
        raw_idx = int(raw_idx_str) if raw_idx_str is not None and raw_idx_str.isdigit() else None
        raw_items.append(dict(
            type=ph.get('type', 'obj'),
            raw_idx=raw_idx,
            box=_xfrm_box(shape),
            name=shape.find('p:nvSpPr/p:cNvPr', NS).get('name'),
        ))

    used = {it['raw_idx'] for it in raw_items if it['raw_idx'] is not None}
    master_slots = master_slots or []
    out = []
    for it in raw_items:
        ph_type = it['type']
        if it['raw_idx'] is not None:
            idx = it['raw_idx']
            explicit_idx = True
        else:
            explicit_idx = False
            idx = None
            # 1. Try matching master placeholder of exact type or same family whose idx is unused
            for m in master_slots:
                if m['type'] == ph_type and m['idx'] not in used:
                    idx = m['idx']
                    break
            if idx is None:
                for m in master_slots:
                    if family(m['type']) == family(ph_type) and m['idx'] not in used:
                        idx = m['idx']
                        break
            # 2. Try standard OOXML placeholder idx preference
            if idx is None:
                pref = PH_DEFAULT_IDX.get(ph_type)
                if pref is not None and pref not in used:
                    idx = pref
            # 3. Assign lowest unused non-colliding idx (>=1 for non-title placeholders)
            if idx is None:
                cand = 0 if ph_type in ('title', 'ctrTitle') else 1
                while cand in used:
                    cand += 1
                idx = cand
            used.add(idx)
        out.append(dict(type=ph_type, idx=idx, box=it['box'], name=it['name'], explicit_idx=explicit_idx))
    return out


def _bg_override(root, cmap, colors, fallback):
    bg_el = root.find('p:cSld/p:bg/p:bgPr/a:solidFill', NS)
    if bg_el is None:
        return fallback
    srgb = bg_el.find('a:srgbClr', NS)
    sch = bg_el.find('a:schemeClr', NS)
    if srgb is not None and norm_hex(srgb.get('val')):
        return norm_hex(srgb.get('val'))
    if sch is not None and sch.get('val'):
        key = cmap.get(sch.get('val'), sch.get('val'))
        return norm_hex(colors.get(key) or colors.get(sch.get('val'))) or fallback
    return fallback


def _resolve_master_theme(z, master_path, themes_dict):
    root = X.fromstring(z[master_path])
    cmap_el = root.find('p:clrMap', NS)
    cmap = dict(bg1='lt1', tx1='dk1', bg2='lt2', tx2='dk2', accent1='accent1', accent2='accent2')
    if cmap_el is not None:
        for k in list(cmap.keys()):
            if cmap_el.get(k):
                cmap[k] = cmap_el.get(k)

    colors = {}
    for th in related(z, master_path, 'theme'):
        if th in themes_dict:
            colors = themes_dict[th].get('colors', {})
            break

    def res(role, fallback):
        key = cmap.get(role, role)
        return norm_hex(colors.get(key) or colors.get(role)) or fallback

    bg1 = _bg_override(root, cmap, colors, res('bg1', 'FFFFFF'))
    tx1 = res('tx1', '000000')
    bg2 = res('bg2', 'F3F4F6')
    accent1 = res('accent1', '4F81BD')
    is_dark = hex_lum(bg1) < 0.35
    return dict(clrMap=cmap, bg1=bg1, tx1=tx1, bg2=bg2, accent1=accent1, is_dark=is_dark)


def _extract_slide_tables(root):
    tables = []
    for gf in root.findall('.//p:graphicFrame', NS):
        tbl = gf.find('.//a:tbl', NS)
        if tbl is None:
            continue
        nv = gf.find('p:nvGraphicFramePr/p:cNvPr', NS)
        rows = []
        for tr in tbl.findall('a:tr', NS):
            row = ['\n'.join(paragraphs(tc)).strip() for tc in tr.findall('a:tc', NS)]
            rows.append(row)
        tables.append(dict(
            name=nv.get('name', '') if nv is not None else '',
            box=_xfrm_box(gf),
            rows=rows,
        ))
    return tables


def _extract_slide_shapes(root):
    shapes = []
    sp_tree = root.find('p:cSld/p:spTree', NS)
    if sp_tree is None:
        return shapes
    for child in sp_tree:
        local = child.tag.split('}')[-1]
        if local == 'sp':
            nv = child.find('p:nvSpPr/p:cNvPr', NS)
            ph = child.find('p:nvSpPr/p:nvPr/p:ph', NS)
            szs = set()
            fonts = set()
            for rpr in list(child.iter(tag('a:rPr'))) + list(child.iter(tag('a:defRPr'))):
                if rpr.get('sz') and rpr.get('sz').isdigit():
                    szs.add(round(int(rpr.get('sz')) / 100.0, 2))
                for fk in ('latin', 'ea'):
                    fe = rpr.find('a:' + fk, NS)
                    if fe is not None and fe.get('typeface'):
                        fonts.add(fe.get('typeface'))
            texts = [t for t in paragraphs(child) if t.strip()]
            shapes.append(dict(
                kind='sp',
                name=nv.get('name', '') if nv is not None else '',
                ph_type=ph.get('type', 'obj') if ph is not None else None,
                ph_idx=int(ph.get('idx')) if (ph is not None and ph.get('idx') and ph.get('idx').isdigit()) else None,
                box=_xfrm_box(child),
                text=texts,
                font_sizes_pt=sorted(szs),
                fonts=sorted(fonts),
            ))
        elif local == 'pic':
            nv = child.find('p:nvPicPr/p:cNvPr', NS)
            shapes.append(dict(
                kind='pic',
                name=nv.get('name', '') if nv is not None else '',
                descr=nv.get('descr', '') if nv is not None else '',
                box=_xfrm_box(child),
            ))
    return shapes


def inspect(z):
    size = X.fromstring(z[P]).find('p:sldSz', NS)
    data = dict(size_pt=[float(size.get(k)) / 12700 for k in ['cx', 'cy']], layouts=[], themes={}, masters={}, slides=[])
    for master in related(z, P, 'slideMaster'):
        slots = phs(z, master)
        for theme in related(z, master, 'theme'):
            root = X.fromstring(z[theme])
            data['themes'][theme] = dict(
                fonts={
                    k: {
                        e.tag.split('}')[-1] if 'script' not in e.attrib else e.get('script'): e.get('typeface')
                        for e in root.findall('.//a:' + k + '/*', NS)
                        if e.get('typeface') and e.get('script') in (None, 'Hans', 'Hant', 'Jpan')
                    }
                    for k in ['majorFont', 'minorFont']
                },
                colors={
                    e.tag.split('}')[-1]: e[0].get('lastClr', e[0].get('val'))
                    for e in root.findall('.//a:clrScheme/*', NS)
                    if len(e)
                },
            )
        data['masters'][master] = _resolve_master_theme(z, master, data['themes'])
        for path in related(z, master, 'slideLayout'):
            l = X.fromstring(z[path])
            ph = phs(z, path, master_slots=slots)
            for s in ph:
                if not s['box']:
                    s['box'] = next(
                        (m['box'] for m in slots if m['idx'] == s['idx'] and m['box']),
                        next((m['box'] for m in slots if family(m['type']) == family(s['type']) and m['box']), None),
                    )
            ltheme = dict(data['masters'][master])
            th_colors = {}
            for th in related(z, master, 'theme'):
                if th in data['themes']:
                    th_colors = data['themes'][th].get('colors', {})
                    break
            lbg = _bg_override(l, ltheme['clrMap'], th_colors, ltheme['bg1'])
            if lbg != ltheme['bg1']:
                ltheme['bg1'] = lbg
                ltheme['is_dark'] = hex_lum(lbg) < 0.35
            data['layouts'].append(dict(
                path=path, master=master, name=l.find('p:cSld', NS).get('name', ''),
                type=l.get('type', 'custom'), is_dark=ltheme['is_dark'], bg1=ltheme['bg1'], slots=ph,
            ))
    for i, p in enumerate(slides(z), 1):
        sroot = X.fromstring(z[p])
        names = related(z, p, 'notesSlide')
        data['slides'].append(dict(
            page=i, path=p, layout=related(z, p, 'slideLayout'),
            text=paragraphs(sroot),
            tables=_extract_slide_tables(sroot),
            shapes=_extract_slide_shapes(sroot),
            notes=paragraphs(X.fromstring(z[names[0]])) if names else [],
            images=related(z, p, 'image'), charts=related(z, p, 'chart'),
        ))
    return data


# ---------------------------------------------------------------------------
# Image sniffing & OOXML shape/table builders
# ---------------------------------------------------------------------------

def image_size(b, hint=''):
    if b.startswith(b'\x89PNG\r\n\x1a\n'):
        return 'png', int.from_bytes(b[16:20], 'big'), int.from_bytes(b[20:24], 'big')
    if b.startswith(b'\xff\xd8'):
        f = BytesIO(b[2:])
        while f.read(1) == b'\xff':
            m = f.read(1)
            while m == b'\xff':
                m = f.read(1)
            n = int.from_bytes(f.read(2), 'big')
            if not m or n < 2:
                break
            if m[0] in (192, 193, 194, 195, 197, 198, 199, 201, 202, 203, 205, 206, 207):
                d = f.read(5)
                return 'jpg', int.from_bytes(d[3:5], 'big'), int.from_bytes(d[1:3], 'big')
            f.seek(n - 2, 1)
    head = b[:256].lstrip()
    low_hint = str(hint).lower()
    if head.startswith(b'<svg') or (head.startswith(b'<?xml') and b'<svg' in b[:1024].lower()) or low_hint.endswith('.svg'):
        raise ValueError('SVG is not natively supported for OOXML picture embed; convert to PNG via rsvg-convert/inkscape/cairosvg/headless chromium')
    if (b[:4] == b'RIFF' and b[8:12] == b'WEBP') or low_hint.endswith('.webp'):
        raise ValueError('WebP is not natively supported; convert to PNG via Pillow (PIL.Image.open(...).save("out.png")) or ImageMagick')
    if b[:4] in (b'II*\x00', b'MM\x00*') or low_hint.endswith(('.tif', '.tiff')):
        raise ValueError('TIFF is not natively supported; convert to PNG via Pillow or ImageMagick')
    if head.startswith(b'%PDF-') or low_hint.endswith('.pdf'):
        raise ValueError('PDF cannot be embedded directly as picture; rasterize via pdftoppm -png -r 300 or PyMuPDF')
    raise ValueError('Expected real PNG or JPEG, convert with pdftoppm, rsvg-convert, Pillow, or LibreOffice')


def tree(kind):
    root = X.Element(tag('p:' + kind))
    t = sub(sub(root, 'p:cSld'), 'p:spTree')
    nv = sub(t, 'p:nvGrpSpPr')
    sub(nv, 'p:cNvPr', id=1, name='')
    sub(nv, 'p:cNvGrpSpPr')
    sub(nv, 'p:nvPr')
    sub(t, 'p:grpSpPr')
    if kind != 'notesMaster':
        sub(sub(root, 'p:clrMapOvr'), 'a:masterClrMapping')
    return root, t


def nvshape(t, kind, name, slot=None):
    obj = sub(t, 'p:' + kind)
    cap = kind[0].upper() + kind[1:]
    nv = sub(obj, 'p:nv' + cap + 'Pr')
    sub(nv, 'p:cNvPr', id=len(t), name=name)
    sub(nv, 'p:cNv' + cap + 'Pr')
    extra = sub(nv, 'p:nvPr')
    if slot:
        sub(extra, 'p:ph', type=slot['type'], idx=slot['idx'])
    return obj


def xfrm(parent, box, frame=False):
    x = sub(parent, 'p:xfrm' if frame else 'a:xfrm')
    l, t, w, h = [round(v * 12700) for v in box]
    sub(x, 'a:off', x=l, y=t)
    sub(x, 'a:ext', cx=w, cy=h)


def units(s):
    return sum(1 if east_asian_width(c) in 'WF' else .32 if c in ' .,:;ilI' else .61 for c in s)


def estimate_wrapped_lines(lines, width, pt, pad_x=10.0):
    return sum(max(1, math.ceil(units(x) * pt * 1.08 / max(1.0, width - pad_x))) for x in lines)


def max_unbroken_token_units(text):
    """Max width (in units) of any contiguous non-whitespace Latin/numeric/symbol token."""
    best = 0.0
    for chunk in str(text).split():
        # Split on CJK characters since CJK wraps cleanly between characters
        for seg in re.findall(r'[^\u2e80-\u9fff\uf900-\ufaff\uff00-\uffef]+', chunk):
            best = max(best, units(seg))
    return best


def fit(lines, b, sz, low, flags, role):
    for pt in range(int(sz), int(low) - 1, -1):
        n = estimate_wrapped_lines(lines, b[2], pt)
        if n * pt * 1.26 + max(0, len(lines) - 1) * 4 <= b[3] - 4:
            return pt
    flags.append(role + ': overflow risk at floor, shorten or reallocate')
    return int(low)


def textbody(parent, lines, pt, role, cfg, cell=False):
    tb = sub(parent, 'a:txBody' if cell else 'p:txBody')
    ins_x = int(cfg.get('_cell_mar_x_emu', 50800)) if cell else 50800
    bp = sub(
        tb, 'a:bodyPr', wrap='square', lIns=ins_x, rIns=ins_x, tIns=12700, bIns=12700,
        anchor='ctr' if role in ('title', 'footer', 'sldNum', 'ftr', 'cell', 'head') else 't',
    )
    sub(bp, 'a:noAutofit')
    sub(tb, 'a:lstStyle')
    for line in lines:
        p = sub(tb, 'a:p')
        prop = sub(p, 'a:pPr', lvl=0)
        if role != 'notes':
            prop.set('marL', '0')
            prop.set('indent', '0')
            sub(sub(prop, 'a:spcBef'), 'a:spcPts', val=0)
            sub(sub(prop, 'a:spcAft'), 'a:spcPts', val=400 if role == 'body' else 0)
            sub(prop, 'a:buNone')
        r = sub(p, 'a:r')
        rp = sub(r, 'a:rPr', sz=round(pt * 100), lang=cfg.get('lang', 'zh-CN'))
        if role in ('title', 'head'):
            rp.set('b', '1')
        color = cfg.get(role + '_color', cfg.get('color'))
        if color:
            sub(sub(rp, 'a:solidFill'), 'a:srgbClr', val=str(color).lstrip('#'))
        for k in ('latin', 'ea'):
            if cfg.get(k):
                sub(rp, 'a:' + k, typeface=cfg[k])
        sub(r, 'a:t').text = str(line)


def textbox(t, b, lines, role, pt, cfg, slot=None, inherit=False):
    obj = nvshape(t, 'sp', role, slot)
    props = sub(obj, 'p:spPr')
    if not inherit:
        xfrm(props, b)
    if not slot:
        sub(sub(props, 'a:prstGeom', prst='rect'), 'a:avLst')
        sub(props, 'a:noFill')
        sub(sub(props, 'a:ln'), 'a:noFill')
    textbody(obj, lines, pt, role, cfg)


def table(t, box, rows, cfg, flags, theme_ctx=None, advisories=None):
    if not rows or not rows[0] or len(set(map(len, rows))) != 1:
        raise ValueError('table must be rectangular')
    ncols, nrows = len(rows[0]), len(rows)
    obj = nvshape(t, 'graphicFrame', 'evidence table')
    xfrm(obj, box, True)
    data = sub(sub(obj, 'a:graphic'), 'a:graphicData', uri=NS['a'].replace('/main', '/table'))
    tbl = sub(data, 'a:tbl')
    sub(tbl, 'a:tblPr', firstRow=1, bandRow=1)
    grid = sub(tbl, 'a:tblGrid')

    # Tighten horizontal padding on wide tables (>=7 columns) to preserve readable column budgets
    mar_x_pt = 2.5 if ncols >= 7 else 4.0
    mar_x_emu = round(mar_x_pt * 12700)
    pad_x = 2.0 * mar_x_pt + 2.0
    start_pt = int(cfg.get('table_pt', 16))
    low_pt = int(cfg.get('min_table', 12))
    start_pt = max(start_pt, low_pt)

    # Column widths: honor unbroken header/metric tokens first, then distribute surplus proportionally
    hdr_tok_u = [max_unbroken_token_units(rows[0][c]) for c in range(ncols)]
    body_tok_u = [
        max((max_unbroken_token_units(rows[r][c]) for r in range(1, nrows)), default=0.0)
        for c in range(ncols)
    ]
    col_weights = []
    for c in range(ncols):
        max_cell_u = max(units(str(rows[r][c])) * (1.12 if r == 0 else 1.0) for r in range(nrows))
        col_weights.append(max(2.6, max_cell_u, hdr_tok_u[c] * 1.25, body_tok_u[c]))

    min_req_ws = [max(24.0, hdr_tok_u[c] * low_pt * 1.18 + pad_x) for c in range(ncols)]
    eq_w = box[2] / ncols
    if sum(min_req_ws) <= box[2]:
        surplus = box[2] - sum(min_req_ws)
        total_wt = sum(col_weights)
        col_ws = [min_req_ws[c] + surplus * (col_weights[c] / total_wt) for c in range(ncols)]
    else:
        total_wt = sum(col_weights)
        raw_ws = [max(0.50 * eq_w, min(2.4 * eq_w, box[2] * (cw / total_wt))) for cw in col_weights]
        scale = box[2] / sum(raw_ws)
        col_ws = [w * scale for w in raw_ws]

    h = box[3] / nrows
    for w in col_ws:
        sub(grid, 'a:gridCol', w=round(w * 12700))

    # Theme-aware WCAG contrast-safe fills & text colors
    tctx = theme_ctx or {}
    bg1 = norm_hex(tctx.get('bg1')) or 'FFFFFF'
    bg2 = norm_hex(tctx.get('bg2')) or 'F3F4F6'
    tx1 = norm_hex(tctx.get('tx1')) or '111827'
    accent1 = norm_hex(tctx.get('accent1')) or '4F81BD'
    is_dark = bool(cfg.get('dark', tctx.get('is_dark', hex_lum(bg1) < 0.35)))

    if is_dark:
        hdr_fill = blend_hex(bg1, accent1, 0.60)
        if hex_lum(hdr_fill) > 0.22:
            hdr_fill = blend_hex(bg1, accent1, 0.78)
        even_fill = bg2 if hex_lum(bg2) < 0.25 else blend_hex(bg1, 'FFFFFF', 0.90)
        odd_fill = bg1
        border_clr = blend_hex(bg1, tx1, 0.72)
    else:
        hdr_fill = blend_hex('FFFFFF', accent1, 0.72)
        even_fill = blend_hex('FFFFFF', accent1, 0.91)
        odd_fill = bg1 if hex_lum(bg1) >= 0.7 else 'FFFFFF'
        border_clr = 'CBD5E1'

    hdr_tx = pick_text_color(hdr_fill, cfg.get('head_color', cfg.get('color', tx1)))
    even_tx = pick_text_color(even_fill, cfg.get('cell_color', cfg.get('color', tx1)))
    odd_tx = pick_text_color(odd_fill, cfg.get('cell_color', cfg.get('color', tx1)))

    def cell_fits_vert(cand_pt):
        for r_idx, row in enumerate(rows):
            for c in range(ncols):
                txt_lines = str(row[c]).splitlines() or [str(row[c])]
                eff_pt = cand_pt * (1.08 if r_idx == 0 else 1.0)
                n_ln = estimate_wrapped_lines(txt_lines, col_ws[c], eff_pt, pad_x=pad_x)
                if n_ln * cand_pt * 1.26 + max(0, len(txt_lines) - 1) * 4 > h - 4:
                    return False
        return True

    def cell_fits_horiz(cand_pt):
        for c in range(ncols):
            net_w = max(1.0, col_ws[c] - pad_x)
            if hdr_tok_u[c] * cand_pt * 1.18 > net_w:
                return False
            for r_idx in range(1, nrows):
                val = str(rows[r_idx][c]).strip()
                if val and ' ' not in val and len(val) <= 12:
                    if max_unbroken_token_units(val) * cand_pt * 1.08 > net_w:
                        return False
        return True

    # Prefer largest font size satisfying BOTH vertical height and unbroken header/metric width
    pt = None
    for cand in range(start_pt, low_pt - 1, -1):
        if cell_fits_vert(cand) and cell_fits_horiz(cand):
            pt = cand
            break
    if pt is None:
        # Unbroken header/metric tokens still exceed column width at floor -> stay at low_pt to minimize mid-word breaks
        if cell_fits_vert(low_pt):
            pt = low_pt
        else:
            flags.append('table: overflow risk at floor, shorten or reallocate')
            pt = low_pt

    header_wrap_cols = [
        str(rows[0][c])
        for c in range(ncols)
        if hdr_tok_u[c] * pt * 1.18 > max(1.0, col_ws[c] - pad_x)
    ]
    if header_wrap_cols and advisories is not None:
        advisories.append('table header word-wrap risk at floor: ' + ', '.join(header_wrap_cols))

    for i, row in enumerate(rows):
        tr = sub(tbl, 'a:tr', h=round(h * 12700))
        row_fill = hdr_fill if i == 0 else (even_fill if i % 2 == 0 else odd_fill)
        row_tx = hdr_tx if i == 0 else (even_tx if i % 2 == 0 else odd_tx)
        cell_cfg = {**cfg, 'head_color': row_tx, 'cell_color': row_tx, '_cell_mar_x_emu': mar_x_emu}
        for value in row:
            cell = sub(tr, 'a:tc')
            textbody(cell, [str(value)], pt, 'head' if i == 0 else 'cell', cell_cfg, True)
            props = sub(cell, 'a:tcPr', marL=mar_x_emu, marR=mar_x_emu, marT=12700, marB=12700, anchor='ctr')
            # OOXML CT_TableCellProperties schema order: borders (lnL/R/T/B) MUST precede solidFill
            for side in ('lnT', 'lnB'):
                ln = sub(props, 'a:' + side, w=6350)
                sub(sub(ln, 'a:solidFill'), 'a:srgbClr', val=border_clr)
            sub(sub(props, 'a:solidFill'), 'a:srgbClr', val=row_fill)
    return dict(
        theme_mode='dark' if is_dark else 'light',
        header_fill='#' + hdr_fill,
        even_fill='#' + even_fill,
        odd_fill='#' + odd_fill,
        header_text='#' + hdr_tx,
        cell_text='#' + even_tx,
        header_contrast=round(contrast_ratio(hdr_fill, hdr_tx), 2),
        body_contrast=round(min(contrast_ratio(even_fill, even_tx), contrast_ratio(odd_fill, odd_tx)), 2),
        pt=pt,
        col_widths_pt=[round(w, 1) for w in col_ws],
        cell_pad_x_pt=mar_x_pt,
        header_single_line_ok=not header_wrap_cols,
        header_wrap_risk_cols=header_wrap_cols,
    )


def add_picture(t, box, b, z, rels, path, caption, flags, slot, hint=''):
    ext, w, h = image_size(b, hint=hint)
    factor = min(box[2] / w, box[3] / h)
    r = [box[0] + (box[2] - w * factor) / 2, box[1] + (box[3] - h * factor) / 2, w * factor, h * factor]
    name = 'ppt/media/evidence_' + sha(b)[:16] + '.' + ext
    z[name] = b
    rid = link(rels, path, name, 'image')
    pic = nvshape(t, 'pic', caption, slot)
    pic.find('p:nvPicPr/p:cNvPr', NS).set('descr', caption)
    fill = sub(pic, 'p:blipFill')
    sub(fill, 'a:blip').set(tag('r:embed'), rid)
    sub(sub(fill, 'a:stretch'), 'a:fillRect')
    sp = sub(pic, 'p:spPr')
    xfrm(sp, r)
    sub(sub(sp, 'a:prstGeom', prst='rect'), 'a:avLst')
    if 72 / factor < 100:
        flags.append('image below 100 ppi: ' + caption)
    return dict(part=name, sha256=sha(b), pixels=[w, h], rect_pt=r, ppi=round(72 / factor))


# ---------------------------------------------------------------------------
# Slide composition
# ---------------------------------------------------------------------------

def choose(layouts, s, cover, visual):
    if s.get('layout'):
        matches = [l for l in layouts if s['layout'] in (l['path'], l['name'])]
        if len(matches) != 1:
            raise ValueError('select a unique layout by full part path: ' + s['layout'])
        return matches[0]

    def score(l):
        slots = l['slots']
        n = sum(family(a['type']) == 'body' and bool(a['box']) for a in slots)
        return (
            6 * any(family(a['type']) == 'title' for a in slots)
            + 10 * ((l['type'] == 'title') == cover)
            - 3 * abs(n - (2 if visual and s.get('body') else 1))
            + 2 * (l['type'] in ('obj', 'twoObj'))
            - 4 * ('vert' in l['type'].lower())
        )

    return max(layouts, key=score)


def inside(b, w, h):
    return b and min(b) >= 0 and b[2] > 0 and b[3] > 0 and b[0] + b[2] <= w + .25 and b[1] + b[3] <= h + .25


def overlap(b, c):
    return min(b[0] + b[2], c[0] + c[2]) - max(b[0], c[0]) > 1 and min(b[1] + b[3], c[1] + c[3]) - max(b[1], c[1]) > 1


def check_template_fidelity(template_pkg, built_pkg, template_path=None, potx_converted=False, notes_master_synthesized=False):
    """Compare SHA-256 of every slideMaster, slideLayout, and theme XML/rels part between template and built PPTX."""
    prefixes = ('ppt/slideMasters/', 'ppt/slideLayouts/', 'ppt/theme/')
    built_parts = sorted(
        k for k in built_pkg
        if k.startswith(prefixes) and k.endswith(('.xml', '.rels')) and k != 'ppt/theme/notesTheme.xml'
    )
    mismatched = []
    missing = []
    hashes = {}
    matched = 0
    for part in built_parts:
        bh = sha(built_pkg[part])
        hashes[part] = bh
        if part not in template_pkg:
            missing.append(part)
        elif sha(template_pkg[part]) != bh:
            mismatched.append(part)
        else:
            matched += 1
    # Also verify every built slide points to an intact layout -> master -> theme chain
    chain_errors = []
    for sp in slides(built_pkg):
        lays = related(built_pkg, sp, 'slideLayout')
        if not lays:
            chain_errors.append(f'{sp}: missing slideLayout rel')
            continue
        masts = related(built_pkg, lays[0], 'slideMaster')
        if not masts:
            chain_errors.append(f'{lays[0]}: missing slideMaster rel')
            continue
        if not related(built_pkg, masts[0], 'theme'):
            chain_errors.append(f'{masts[0]}: missing theme rel')
    return dict(
        checked=True,
        template_path=str(template_path) if template_path else None,
        parts_checked=len(built_parts),
        parts_matched=matched,
        mismatched_parts=mismatched,
        missing_parts=missing,
        chain_errors=chain_errors,
        potx_converted=bool(potx_converted),
        notes_master_synthesized=bool(notes_master_synthesized),
        master_layout_theme_sha256=hashes,
        ok=(len(built_parts) > 0 and not mismatched and not missing and not chain_errors),
    )


def probe_font_substitutions(themes_dict, style_cfg=None):
    """Inspect requested theme/style fonts against fc-match when Fontconfig is available."""
    requested = []
    for th in (themes_dict or {}).values():
        for bucket in (th.get('fonts') or {}).values():
            if isinstance(bucket, dict):
                for face in bucket.values():
                    if face and face not in requested:
                        requested.append(str(face))
    if isinstance(style_cfg, dict):
        for k in ('latin', 'ea'):
            if style_cfg.get(k) and style_cfg[k] not in requested:
                requested.append(str(style_cfg[k]))
    fc = shutil.which('fc-match')
    if not fc:
        return dict(tool_available=False, requested_fonts=requested, substitutions=[])
    subs = []
    for face in requested:
        try:
            p = subprocess.run([fc, '-f', '%{family}\n', face], capture_output=True, text=True, timeout=5)
            matched = (p.stdout or '').strip().splitlines()[0].strip() if p.returncode == 0 and (p.stdout or '').strip() else ''
            exact = bool(matched and matched.casefold() == face.casefold())
            subs.append(dict(requested=face, matched_family=matched or None, exact_match=exact))
        except Exception as e:
            subs.append(dict(requested=face, matched_family=None, exact_match=False, error=str(e)))
    return dict(tool_available=True, requested_fonts=requested, substitutions=subs)


def inspect_png_blank(png_path, force_stdlib=False):
    """Detect blank/monochrome collapsed preview PNGs without false-flagging minimalist 1-line cover slides.
    Uses full-resolution channel difference (PIL fast path + pure-stdlib 8-bit PNG row-skip fallback)."""
    p = Path(png_path)
    raw = p.read_bytes()
    if not raw.startswith(b'\x89PNG\r\n\x1a\n') or len(raw) < 33:
        return dict(width=0, height=0, non_bg_ratio=None, non_bg_pixels=0, is_blank=True, method='invalid_png')
    w = int.from_bytes(raw[16:20], 'big')
    h = int.from_bytes(raw[20:24], 'big')
    if w <= 0 or h <= 0:
        return dict(width=w, height=h, non_bg_ratio=0.0, non_bg_pixels=0, is_blank=True, method='invalid_dim')

    # 1. PIL full-resolution C-speed path (avoids thumbnail downscaling washing out thin 1-line cover titles)
    if not force_stdlib:
        try:
            from PIL import Image, ImageChops  # type: ignore
            with Image.open(p) as im:
                rgb = im.convert('RGB')
                iw, ih = rgb.size
                corners = [
                    rgb.getpixel((0, 0)),
                    rgb.getpixel((iw - 1, 0)),
                    rgb.getpixel((0, ih - 1)),
                    rgb.getpixel((iw - 1, ih - 1)),
                ]
                bg = max(corners, key=corners.count)
                bg_im = Image.new('RGB', (iw, ih), bg)
                diff_rgb = ImageChops.difference(rgb, bg_im)
                r_ch, g_ch, b_ch = diff_rgb.split()
                max_diff = ImageChops.lighter(ImageChops.lighter(r_ch, g_ch), b_ch)
                hist = max_diff.histogram()
                non_bg = int(sum(hist[13:]))  # max RGB channel difference > 12 (out of 255)
                total = max(1, iw * ih)
                ratio = round(non_bg / total, 6)
                # Blank only when foreground is essentially absent (<0.02% AND <40 pixels)
                is_blank = (ratio < 0.0002) and (non_bg < 40)
                return dict(width=w, height=h, non_bg_ratio=ratio, non_bg_pixels=non_bg, is_blank=is_blank, method='PIL')
        except Exception:
            pass

    # 2. Pure-stdlib 8-bit non-interlaced PNG IDAT decoder fallback with C-speed identical-row skipping
    try:
        bit_depth, color_type, interlace = raw[24], raw[25], raw[28]
        bpp_map = {0: 1, 2: 3, 4: 2, 6: 4}
        if bit_depth == 8 and interlace == 0 and color_type in bpp_map:
            bpp = bpp_map[color_type]
            ch_n = 1 if color_type in (0, 4) else 3
            idat = bytearray()
            pos = 8
            while pos + 8 <= len(raw):
                ln = int.from_bytes(raw[pos:pos + 4], 'big')
                ctype = raw[pos + 4:pos + 8]
                if ctype == b'IDAT':
                    idat.extend(raw[pos + 8:pos + 8 + ln])
                elif ctype == b'IEND':
                    break
                pos += 12 + ln
            data = zlib.decompress(bytes(idat))
            stride = w * bpp
            if len(data) >= h * (stride + 1):
                prev = bytearray(stride)
                step_x = max(1, w // 320)
                off = 0
                bg_px = None
                bg_row = None
                est_non_bg = 0
                for y in range(h):
                    ftype = data[off]
                    row = bytearray(data[off + 1:off + 1 + stride])
                    off += 1 + stride
                    if ftype == 1:
                        for i in range(bpp, stride):
                            row[i] = (row[i] + row[i - bpp]) & 0xFF
                    elif ftype == 2:
                        for i in range(stride):
                            row[i] = (row[i] + prev[i]) & 0xFF
                    elif ftype == 3:
                        for i in range(stride):
                            left = row[i - bpp] if i >= bpp else 0
                            row[i] = (row[i] + ((left + prev[i]) >> 1)) & 0xFF
                    elif ftype == 4:
                        for i in range(stride):
                            a = row[i - bpp] if i >= bpp else 0
                            b = prev[i]
                            c = prev[i - bpp] if i >= bpp else 0
                            pa, pb, pc = abs(b - c), abs(a - c), abs(a + b - 2 * c)
                            pr = a if (pa <= pb and pa <= pc) else (b if pb <= pc else c)
                            row[i] = (row[i] + pr) & 0xFF
                    prev = row
                    if bg_px is None:
                        c0 = bytes(row[0:bpp])
                        cm = bytes(row[(w // 2) * bpp:(w // 2) * bpp + bpp])
                        c1 = bytes(row[(w - 1) * bpp:(w - 1) * bpp + bpp])
                        bg_full = c0 if (c0 == c1 or c0 == cm) else (c1 if c1 == cm else c0)
                        bg_px = tuple(bg_full[:ch_n])
                        bg_row = bg_full * w
                    if row == bg_row:
                        continue
                    row_hits = 0
                    for x in range(0, w, step_x):
                        idx = x * bpp
                        for k in range(ch_n):
                            if abs(row[idx + k] - bg_px[k]) > 12:
                                row_hits += 1
                                break
                    if row_hits > 0:
                        est_non_bg += row_hits * step_x
                    elif step_x > 1:
                        # Row differed from bg_row but stride missed ultra-thin stroke -> scan full row
                        exact_hits = 0
                        for x in range(w):
                            idx = x * bpp
                            for k in range(ch_n):
                                if abs(row[idx + k] - bg_px[k]) > 12:
                                    exact_hits += 1
                                    break
                        est_non_bg += exact_hits
                total = max(1, w * h)
                est_non_bg = min(total, est_non_bg)
                ratio = round(est_non_bg / total, 6)
                is_blank = (ratio < 0.0002) and (est_non_bg < 40)
                return dict(width=w, height=h, non_bg_ratio=ratio, non_bg_pixels=est_non_bg, is_blank=is_blank, method='stdlib_png')
    except Exception:
        pass
    return dict(width=w, height=h, non_bg_ratio=None, non_bg_pixels=None, is_blank=False, method='header_only')


def compose(z, meta, path, s, i, cfg, base, old):
    W, H = meta['size_pt']
    flags = []
    advisories = []
    visuals = list(s.get('visuals', []))
    if s.get('figures'):
        for fig_it in s['figures']:
            if isinstance(fig_it, str):
                visuals.append(dict(file=fig_it, caption='', source=''))
            elif isinstance(fig_it, dict):
                visuals.append(dict(fig_it))
    lines = s.get('body', [])
    if isinstance(lines, str):
        lines = lines.splitlines()
    cover = s.get('role', 'cover' if i == 1 else 'content') == 'cover'
    l = choose(meta['layouts'], s, cover, visuals)
    slots = l['slots']
    theme_ctx = dict(meta.get('masters', {}).get(l['master'], {}))
    if 'bg1' in l:
        theme_ctx['bg1'] = l['bg1']
    if 'is_dark' in l:
        theme_ctx['is_dark'] = l['is_dark']
    ts = next((a for a in slots if family(a['type']) == 'title'), None)
    bs = [a for a in slots if family(a['type']) == 'body']
    ftr_slot = next((a for a in slots if a['type'] == 'ftr' and inside(a['box'], W, H)), None)
    num_slot = next((a for a in slots if a['type'] == 'sldNum' and inside(a['box'], W, H)), None)
    dt_slot = next((a for a in slots if a['type'] == 'dt' and inside(a['box'], W, H)), None)
    if not ts:
        flags.append('missing title placeholder: textbox fallback')
    if not bs and (lines or visuals):
        flags.append('missing content placeholder: textbox fallback')

    root, t = tree('sld')
    rels = X.Element(tag('b:Relationships'))
    link(rels, path, l['path'], 'slideLayout')
    profile = {**cfg, **s.get('style', {})}
    boxes = s.get('boxes', {})

    def rect(key, slot, fallback):
        if key in boxes:
            return list(boxes[key])
        return list(slot['box']) if slot and inside(slot['box'], W, H) else list(fallback)

    title = rect('title', ts, [.05 * W, .04 * H, .90 * W, .14 * H])
    ph_footer_tops = [a['box'][1] for a in (ftr_slot, num_slot, dt_slot) if a and a['box'][1] > H * 0.7]
    default_bottom = H * profile.get('bottom', .90)
    if ph_footer_tops and 'bottom' not in profile:
        bottom = min(default_bottom, min(ph_footer_tops) - 6.0)
    else:
        bottom = default_bottom

    top = max(H * .19, title[1] + title[3] + 7)
    if top > bottom - 50 and (lines or visuals):
        flags.append('title leaves insufficient room')
        top = H * .22
    safe = [.05 * W, top, .9 * W, max(20.0, bottom - top)]
    content = rect('body', bs[0] if bs else None, safe)
    if 'body' not in boxes and overlap(title, content):
        content = list(safe)
    if 'body' not in boxes:
        content[3] = max(20.0, min(content[3], bottom - content[1]))
    vslot = bs[1] if len(bs) > 1 and lines else bs[0] if bs and not lines else None
    region = rect('visual', vslot, list(content))
    if visuals and lines and 'visual' not in boxes and (not vslot or overlap(region, content)):
        x, y, w, h = content
        frac = profile.get('text_fraction', .41)
        content = [x, y, w * frac - 6, h]
        region = [x + w * frac + 6, y, w * (1 - frac) - 6, h]
    if 'visual' not in boxes:
        region[3] = max(20.0, min(region[3], bottom - region[1]))

    records = []

    def record(role, b, slot=None, pt=None, extra=None):
        if not inside(b, W, H):
            flags.append(role + ': out of bounds')
        if b[2] <= 0 or b[3] <= 0:
            flags.append(role + ': non-positive box clamped')
            b = [b[0], b[1], max(1.0, b[2]), max(1.0, b[3])]
        for a in records:
            if overlap(b, a['box']):
                flags.append(role + ' overlaps ' + a['role'])
        rec = dict(role=role, box=b, idx=slot['idx'] if slot else None, pt=pt)
        if extra:
            rec.update(extra)
        records.append(rec)

    def tx(role, b, txt, start, low, slot=None, extra=None):
        if not txt:
            return
        floor = profile.get('min_' + role, low)
        pt = fit(txt, b, max(floor, profile.get(role + '_pt', start)), floor, flags, role)
        record(role, b, slot, pt, extra=extra)
        inherit = bool(slot and slot.get('explicit_idx', True) and slot['box'] == b)
        textbox(t, b, txt, role, pt, profile, slot, inherit)

    tx('title', title, [s['title']], 34 if cover else 30, 22, ts)
    if lines:
        tx('body', content, lines, 21 if not cover else 19, 16, bs[0] if bs else None)

    images = []
    tables_meta = []
    visual_layout_mode = 'none'
    cols_cfg = s.get('cols', 2 if (s.get('role') == 'two_figures' or s.get('layout_mode') == 'two_figures') else min(2, max(1, len(visuals))))

    # Check if we can apply equal-height centered aspect-ratio-locked side-by-side figure layout
    use_equal_height = False
    eq_preloaded = []
    if len(visuals) >= 2 and math.ceil(len(visuals) / max(1, cols_cfg)) == 1 and all('table' not in v and 'box' not in v for v in visuals):
        try:
            for v in visuals:
                if 'part' in v:
                    vb = old[v['part']]
                    vhint = v['part']
                else:
                    vb = (base / v['file']).read_bytes()
                    vhint = v['file']
                _, vw, vh = image_size(vb, hint=vhint)
                if vw > 0 and vh > 0:
                    eq_preloaded.append((v, vb, vhint, vw / vh))
            if len(eq_preloaded) == len(visuals):
                ar_sum = sum(item[3] for item in eq_preloaded)
                if ar_sum > 0 and all((item[3] / ar_sum) >= 0.18 for item in eq_preloaded):
                    use_equal_height = True
        except Exception:
            use_equal_height = False

    if use_equal_height:
        visual_layout_mode = 'two_figures_equal_height' if len(visuals) == 2 else 'multi_figures_equal_height'
        rx, ry, rw, rh = region
        gap = 12.0
        k = len(eq_preloaded)
        w_avail = max(40.0, rw - gap * (k - 1))
        ar_sum = sum(item[3] for item in eq_preloaded)
        cap_pt = profile.get('caption_pt', 13)
        min_cap_pt = profile.get('min_caption', 11)
        cap_heights = []
        cap_line_lists = []
        for v, _, _, ar in eq_preloaded:
            cap = v.get('caption', '')
            if not cap or not v.get('source'):
                flags.append('missing figure/table caption or source')
            clines = cap.splitlines() or [cap] if cap else []
            cap_line_lists.append(clines)
            if cap:
                est_w = max(60.0, w_avail * (ar / ar_sum))
                est_n = estimate_wrapped_lines(clines, est_w, cap_pt)
                ch_need = float(v.get('caption_h', math.ceil(est_n * cap_pt * 1.32 + max(0, len(clines) - 1) * 4 + 8)))
                cap_heights.append(max(22.0, ch_need))
            else:
                cap_heights.append(0.0)
        shared_caph = min(max(cap_heights) if cap_heights else 0.0, rh * 0.42)
        h_img_avail = max(36.0, rh - shared_caph - (4.0 if shared_caph > 0 else 0.0))
        h_common = min(h_img_avail, w_avail / ar_sum)
        img_ws = [h_common * item[3] for item in eq_preloaded]
        total_used_w = sum(img_ws) + gap * (k - 1)
        cur_x = rx + (rw - total_used_w) / 2.0
        img_y = ry + (h_img_avail - h_common) / 2.0
        cap_y = img_y + h_common + 4.0

        for j, ((v, vb, vhint, _), im_w, clines) in enumerate(zip(eq_preloaded, img_ws, cap_line_lists)):
            area = [cur_x, img_y, im_w, h_common]
            slot = vslot if j == 0 and vslot and vslot['type'] in ('obj', 'pic') else None
            record('visual' + str(j + 1), area, slot)
            pic_info = add_picture(t, area, vb, z, rels, path, v.get('caption', ''), flags, slot, hint=vhint)
            images.append(dict(pic_info, visual_index=j))
            records[-1]['box'] = pic_info['rect_pt']
            if v.get('caption') and shared_caph > 0:
                tx('caption', [cur_x, cap_y, im_w, shared_caph], clines, cap_pt, min_cap_pt)
            cur_x += im_w + gap
    else:
        if visuals:
            visual_layout_mode = 'single' if len(visuals) == 1 else 'grid'
        for j, v in enumerate(visuals):
            x, y, w, h = region
            cols = cols_cfg
            rows = math.ceil(len(visuals) / cols)
            cw, ch = (w + 10) / cols, (h + 10) / rows
            box = list(v.get('box', [x + j % cols * cw, y + j // cols * ch, cw - 10, ch - 10]))
            if box[2] <= 0 or box[3] <= 0:
                flags.append(f'visual{j+1}: non-positive box dimension clamped')
                box = [box[0], box[1], max(12.0, box[2]), max(12.0, box[3])]

            caption = v.get('caption', '')
            if not caption or not v.get('source'):
                flags.append('missing figure/table caption or source')

            cap_lines = caption.splitlines() or [caption] if caption else []
            cap_pt = profile.get('caption_pt', 13)
            min_cap_pt = profile.get('min_caption', 11)
            caption_outside = None

            if caption:
                est_n = estimate_wrapped_lines(cap_lines, box[2], cap_pt)
                needed_caph = float(math.ceil(est_n * cap_pt * 1.32 + max(0, len(cap_lines) - 1) * 4 + 8))
                est_n_min = estimate_wrapped_lines(cap_lines, box[2], min_cap_pt)
                min_caph = float(max(16, math.ceil(est_n_min * min_cap_pt * 1.28 + max(0, len(cap_lines) - 1) * 4 + 6)))

                if 'caption_h' in v:
                    caph = float(v['caption_h'])
                elif box[3] - needed_caph >= 24.0:
                    caph = max(22.0, min(needed_caph, box[3] * 0.45))
                elif box[3] - min_caph >= 12.0:
                    caph = min_caph
                else:
                    caph = 0.0  # Tiny box: do not shrink visual area below 12pt or negative!
                    flags.append(f'visual{j+1}: box too small for caption (height={box[3]}pt), placed caption outside box')
                    avail_below_safe = bottom - (box[1] + box[3] + 2.0)
                    avail_below_page = H - (box[1] + box[3] + 2.0) - 4.0
                    if avail_below_safe >= 14.0:
                        caption_outside = [box[0], box[1] + box[3] + 2.0, box[2], min(needed_caph, avail_below_safe)]
                    elif box[1] - 16.0 >= 2.0:
                        ch_above = min(needed_caph, box[1] - 4.0)
                        caption_outside = [box[0], max(2.0, box[1] - ch_above - 2.0), box[2], ch_above]
                    elif avail_below_page >= 14.0:
                        caption_outside = [box[0], box[1] + box[3] + 2.0, box[2], min(needed_caph, avail_below_page)]
                    else:
                        caption_outside = None

                # Safety guard even when user explicitly set caption_h >= box[3] - 12
                if caph > 0 and box[3] - caph < 12.0:
                    flags.append(f'visual{j+1}: caption_h ({caph}pt) exceeds box height ({box[3]}pt), clamped')
                    if box[3] >= 24.0:
                        caph = max(12.0, box[3] - 12.0)
                    else:
                        caph = 0.0
                        avail_below = H - (box[1] + box[3] + 2.0) - 4.0
                        if avail_below >= 14.0:
                            caption_outside = [box[0], box[1] + box[3] + 2.0, box[2], min(needed_caph, avail_below)]
            else:
                caph = 0.0

            area = [box[0], box[1], box[2], max(1.0, box[3] - caph)]
            slot = vslot if j == 0 and 'table' not in v and vslot and vslot['type'] in ('obj', 'pic') else None
            record('visual' + str(j + 1), area, slot)
            if 'table' in v:
                tmeta = table(t, area, v['table'], profile, flags, theme_ctx=theme_ctx, advisories=advisories)
                tables_meta.append(dict(visual_index=j, **tmeta))
            else:
                try:
                    if 'part' in v:
                        b = old[v['part']]
                        hint = v['part']
                    else:
                        b = (base / v['file']).read_bytes()
                        hint = v['file']
                    images.append(dict(add_picture(t, area, b, z, rels, path, caption, flags, slot, hint=hint), visual_index=j))
                except (OSError, KeyError, ValueError, ZeroDivisionError) as e:
                    flags.append('missing/invalid image ' + str(e))
                    textbox(t, area, ['[Missing figure] ' + caption], 'body', min(16, max(10, int(area[3] * 0.6))), profile)
            if caption:
                if caption_outside is not None:
                    tx('caption', caption_outside, cap_lines, cap_pt, min_cap_pt)
                elif caph > 0:
                    cap_y = box[1] + area[3]
                    if 'table' not in v and len(images) and images[-1].get('visual_index') == j:
                        actual = images[-1]['rect_pt']
                        cap_y = min(cap_y, actual[1] + actual[3] + 3)
                        records[-1]['box'] = actual
                    tx('caption', [box[0], cap_y, box[2], caph], cap_lines, cap_pt, min_cap_pt)

    sources = s.get('sources', [])
    if not sources or not all(isinstance(a, str) and a.strip() for a in sources):
        flags.append('missing page source')
    if not s.get('notes'):
        flags.append('missing speaker notes')
    if not s.get('claim'):
        flags.append('missing claim')
    if not str(s.get('changes') or '').strip():
        advisories.append('missing changes')
    if not str(s.get('uncertainty') or '').strip():
        advisories.append('missing uncertainty')

    # Footer / slide-number placeholder binding or collision-free fallback
    raw_foot = s.get('footer', profile.get('footer', '{page}'))
    footer_mode = 'disabled'
    if raw_foot:
        foot_str = str(raw_foot).replace('{page}', str(i)).replace('{total}', str(cfg['total']))
        if 'footer' in boxes:
            footer_mode = 'explicit_box'
            tx('footer', list(boxes['footer']), [foot_str], 12, 10)
        else:
            is_pure_page = bool(re.fullmatch(r'\s*\{page\}(\s*/\s*\{total\})?\s*', str(raw_foot)))
            if is_pure_page and num_slot:
                footer_mode = 'bound_sldNum'
                tx('footer', list(num_slot['box']), [foot_str], 12, 10, num_slot, extra={'placeholder_type': 'sldNum'})
            elif is_pure_page and ftr_slot:
                footer_mode = 'bound_ftr'
                tx('footer', list(ftr_slot['box']), [foot_str], 12, 10, ftr_slot, extra={'placeholder_type': 'ftr'})
            elif not is_pure_page and ftr_slot and num_slot and '{page}' in str(raw_foot) and not overlap(ftr_slot['box'], num_slot['box']):
                footer_mode = 'bound_ftr_and_sldNum'
                page_tok = f"{i} / {cfg['total']}" if '{total}' in str(raw_foot) else str(i)
                text_part = re.sub(r'\s*[\|·\-/]*\s*\{page\}(\s*/\s*\{total\})?\s*[\|·\-/]*\s*', ' ', str(raw_foot)).strip()
                if text_part:
                    tx('footer', list(ftr_slot['box']), [text_part], 12, 10, ftr_slot, extra={'placeholder_type': 'ftr'})
                tx('footer', list(num_slot['box']), [page_tok], 12, 10, num_slot, extra={'placeholder_type': 'sldNum'})
            elif ftr_slot:
                footer_mode = 'bound_ftr'
                tx('footer', list(ftr_slot['box']), [foot_str], 12, 10, ftr_slot, extra={'placeholder_type': 'ftr'})
            elif num_slot:
                # Place custom footer text left of sldNum without overlapping it
                nb = num_slot['box']
                if nb[0] - .05 * W - 10 >= 120:
                    avoid_box = [.05 * W, nb[1], nb[0] - .05 * W - 10, nb[3]]
                else:
                    avoid_box = [.05 * W, max(bottom + 2, nb[1] - 24), .9 * W, 20.0]
                footer_mode = 'avoided_sldNum'
                tx('footer', avoid_box, [foot_str], 12, 10)
            else:
                fb = [.05 * W, .925 * H, .9 * W, .055 * H]
                if dt_slot and overlap(fb, dt_slot['box']):
                    dx_end = dt_slot['box'][0] + dt_slot['box'][2] + 10
                    if .95 * W - dx_end >= 120:
                        fb = [dx_end, dt_slot['box'][1], .95 * W - dx_end, dt_slot['box'][3]]
                footer_mode = 'free_textbox'
                tx('footer', fb, [foot_str], 12, 10)

    notes = '\n'.join(
        str(x) for x in [
            s.get('notes', ''), s.get('claim', ''), *sources,
            *(v.get('source', '') for v in visuals), s.get('uncertainty', ''),
        ] if x
    )
    nr, nt = tree('notes')
    nvshape(nt, 'sp', 'Slide Image', dict(type='sldImg', idx=2))
    sub(nt[-1], 'p:spPr')
    textbox(nt, None, notes.splitlines(), 'notes', 12, {}, dict(type='body', idx=cfg.get('notes_idx', 1)), True)

    rec = dict(
        page=i, layout=l['path'], layout_name=l['name'], master=l['master'],
        theme_mode='dark' if theme_ctx.get('is_dark') else 'light',
        footer_mode=footer_mode, visual_layout_mode=visual_layout_mode,
        elements=records, images=images,
        flags=list(dict.fromkeys(flags)), advisories=list(dict.fromkeys(advisories)),
        **{
            k: s[k] for k in
            ('title', 'body', 'claim', 'notes', 'sources', 'uncertainty', 'changes', 'from', 'seconds', 'role')
            if k in s
        },
    )
    if visuals:
        rec['visuals'] = visuals
    if tables_meta:
        rec['tables'] = tables_meta
    return root, rels, nr, rec


# ---------------------------------------------------------------------------
# Build, Render, Finalize
# ---------------------------------------------------------------------------

def _v5_scan_placeholders(obj, path_prefix=''):
    """Recursively detect banned placeholder or auto-draft stub phrases anywhere in deck_spec.json."""
    bad_re = re.compile(
        r'(?:refine\s+via|plan_patch\.json|replace\s+via|grounded\s+summary\s+point|skeleton\s+slide|'
        r'\bTODO\b|\bTBD\b|\[placeholder|speaker\s+notes\s+placeholder|待补充|待补全|待核实)',
        re.IGNORECASE,
    )
    hits = []
    if isinstance(obj, str):
        m = bad_re.search(obj)
        if m:
            hits.append(f"{path_prefix}: contains forbidden placeholder '{m.group(0)}'")
    elif isinstance(obj, list):
        for idx, item in enumerate(obj):
            hits.extend(_v5_scan_placeholders(item, f"{path_prefix}[{idx}]"))
    elif isinstance(obj, dict):
        for k, v in obj.items():
            hits.extend(_v5_scan_placeholders(v, f"{path_prefix}.{k}" if path_prefix else str(k)))
    return hits


def _v5_prepare_and_gate_plan(plan, base, casefile=None):
    """Auto-hydrate paths/asset IDs from case_brief.json & case.json, and enforce hard anti-placeholder & visual density gates."""
    brief = {}
    for cand in (base / 'case_brief.json', base.parent / 'case_brief.json'):
        if cand.is_file():
            try:
                brief = read(cand)
                break
            except Exception:
                pass

    disc = {}
    if casefile and Path(casefile).is_file():
        try:
            disc = discover_inputs(casefile, inspect_decks=False)
        except Exception:
            disc = {}

    if not plan.get('case_id'):
        plan['case_id'] = brief.get('case_id') or disc.get('case_id') or 'CASE'
    if not plan.get('template'):
        tmpl_p = (brief.get('target_template') or {}).get('path') or disc.get('target_template')
        if tmpl_p:
            plan['template'] = tmpl_p
    if not plan.get('starting'):
        start_p = (brief.get('starting_deck') or {}).get('path') or disc.get('starting_deck')
        if start_p:
            plan['starting'] = start_p
    if not plan.get('materials'):
        mats = []
        for pb in brief.get('pdfs', []):
            if pb.get('pdf_path'):
                mats.append(pb['pdf_path'])
        for ns in brief.get('non_pdf_sources', []):
            if ns.get('file'):
                mats.append(ns['file'])
        if plan.get('starting'):
            mats.append(plan['starting'])
        if casefile:
            mats.append(str(Path(casefile).resolve()))
        if mats:
            plan['materials'] = list(dict.fromkeys(mats))

    constraints = brief.get('constraints') or disc.get('constraints') or {}
    req_count = constraints.get('total_slide_count')
    if 'count' not in plan and req_count:
        plan['count'] = int(req_count)
    req_secs = constraints.get('duration_seconds')
    if 'seconds' not in plan and req_secs:
        plan['seconds'] = int(req_secs)
    if 'language' not in plan and constraints.get('language'):
        plan['language'] = constraints['language']

    # Build figure ID -> metadata lookup from case_brief.json + work/assets/
    # Namespace-safe for multi-PDF inputs: canonical doc_001:fig_01 always works; bare fig_01 only works if globally unique!
    asset_map = {}
    alias_owners = {}
    ambiguous_aliases = {}

    def _reg_alias(alias_k, fig_rec):
        ak = str(alias_k or '').strip().lower()
        if not ak:
            return
        canon_id = str(fig_rec.get('id') or fig_rec.get('file') or ak)
        prev = alias_owners.get(ak)
        if prev is None:
            alias_owners[ak] = canon_id
            asset_map[ak] = fig_rec
        elif prev != canon_id:
            ambiguous_aliases.setdefault(ak, [prev])
            if canon_id not in ambiguous_aliases[ak]:
                ambiguous_aliases[ak].append(canon_id)
            asset_map.pop(ak, None)

    for pb in brief.get('pdfs', []):
        for f in pb.get('figures', []):
            # Canonical unique ID and relative path always resolve unambiguously
            asset_map[str(f['id']).lower()] = f
            if f.get('rel_file'):
                asset_map[str(f['rel_file']).replace('\\', '/').lower()] = f
            # Short aliases only resolve if globally unique across all PDFs
            _reg_alias(f.get('local_id'), f)
            _reg_alias(Path(f['file']).name, f)
            _reg_alias(f.get('label'), f)
    for im in brief.get('loose_images', []):
        asset_map[str(im['id']).lower()] = im
        _reg_alias(Path(im['file']).name, im)
    assets_dir = base / 'assets'
    if assets_dir.is_dir():
        for ap in sorted(assets_dir.rglob('*.*')):
            if ap.is_file() and ap.suffix.lower() in ('.png', '.jpg', '.jpeg'):
                rel_a = str(ap.relative_to(base)).replace('\\', '/').lower()
                rec_a = {'id': rel_a, 'file': str(ap.resolve()), 'is_light_bg': True}
                asset_map.setdefault(rel_a, rec_a)
                if ap.parent == assets_dir:
                    if ap.stem.lower() not in ambiguous_aliases:
                        asset_map.setdefault(ap.stem.lower(), rec_a)
                    if ap.name.lower() not in ambiguous_aliases:
                        asset_map.setdefault(ap.name.lower(), rec_a)

    gate_errors = []
    slides_list = plan.get('slides')
    if not isinstance(slides_list, list) or not slides_list:
        gate_errors.append('plan.slides must be a non-empty list')
        slides_list = []

    if req_count and not plan.get('allow_partial') and len(slides_list) != int(req_count):
        gate_errors.append(f"slide count mismatch: got {len(slides_list)}, case requires exactly {req_count}")

    # Normalize aliases & resolve figure IDs
    for idx, s in enumerate(slides_list, 1):
        if not isinstance(s, dict):
            gate_errors.append(f'slide {idx} must be an object')
            continue
        if 'speaker_notes' in s and not s.get('notes'):
            s['notes'] = s.pop('speaker_notes')
        if 'from_pages' in s and 'from' not in s:
            s['from'] = s.pop('from_pages')
        if 'duration_seconds' in s and 'seconds' not in s:
            s['seconds'] = s.pop('duration_seconds')
        if 'duration_sec' in s and 'seconds' not in s:
            s['seconds'] = s.pop('duration_sec')
        if isinstance(s.get('sources'), str):
            s['sources'] = [s['sources']]
        if 'from' in s and isinstance(s['from'], int):
            s['from'] = [s['from']]
        if 'seconds' not in s:
            s['seconds'] = max(30, int((req_secs or 420) // max(1, len(slides_list))))

        # Normalize figure references (accept id="fig_01" or file="assets/fig_01.png" or full path)
        for key_f in ('figures', 'visuals'):
            if isinstance(s.get(key_f), list):
                norm_v = []
                for v in s[key_f]:
                    if isinstance(v, str):
                        v = {'id': v} if v.lower() in asset_map else {'file': v}
                    if not isinstance(v, dict):
                        continue
                    v = dict(v)
                    if 'table' not in v and 'part' not in v:
                        lookup = str(v.get('id') or v.get('asset_id') or v.get('file') or '').strip()
                        lk_low = lookup.lower()
                        lk_norm = lk_low.replace('\\', '/')
                        if lk_low in ambiguous_aliases:
                            gate_errors.append(
                                f"slide {idx}: ambiguous figure reference '{lookup}' across multiple PDFs — use an explicit doc-scoped id from {ambiguous_aliases[lk_low]}"
                            )
                            norm_v.append(v)
                            continue
                        hit = asset_map.get(lk_norm) or asset_map.get(lk_low) or asset_map.get(Path(lookup).name.lower())
                        if hit:
                            v['file'] = hit['file']
                            v.setdefault('is_light_bg', hit.get('is_light_bg', True))
                            if not v.get('source') and hit.get('source'):
                                v['source'] = hit['source']
                            if not v.get('caption') and hit.get('caption'):
                                v['caption'] = hit['caption'][:180]
                        elif v.get('file'):
                            fp = Path(v['file'])
                            if not fp.is_absolute():
                                for root_try in (base, base / 'assets', Path(casefile).resolve().parent if casefile else base):
                                    cand_f = root_try / fp
                                    if cand_f.is_file():
                                        v['file'] = str(cand_f.resolve())
                                        break
                        if not v.get('file') or not Path(v['file']).is_file():
                            gate_errors.append(f"slide {idx}: figure file not found ({lookup})")
                    norm_v.append(v)
                s[key_f] = norm_v

        # Mandatory fields check
        if not str(s.get('title') or '').strip():
            gate_errors.append(f'slide {idx}: missing title')
        if not str(s.get('claim') or s.get('takeaway') or '').strip():
            gate_errors.append(f'slide {idx}: missing claim/takeaway')
        elif not s.get('claim') and s.get('takeaway'):
            s['claim'] = s['takeaway']
        srcs = [x for x in (s.get('sources') or []) if isinstance(x, str) and x.strip()]
        if not srcs:
            gate_errors.append(f'slide {idx}: missing non-empty sources (must cite paper.pdf p.X / Fig. Y / Table Z)')
        if not str(s.get('notes') or '').strip():
            gate_errors.append(f'slide {idx}: missing spoken speaker notes')

        # Anti-empty-slide structure check on non-cover slides
        is_cov = (idx == 1) or (str(s.get('layout_type') or s.get('role') or '').lower() == 'cover')
        if not is_cov:
            has_struct = bool(
                s.get('cards') or s.get('kpis') or s.get('steps') or s.get('flow_steps')
                or s.get('figures') or s.get('visuals') or s.get('table')
                or len(s.get('bullets') or s.get('body') or []) >= 3
            )
            if not has_struct:
                gate_errors.append(f'slide {idx}: underfilled slide — supply cards/kpis/steps/figures/table (or >=3 substantive bullets)')

    # Scan entire slides payload for banned placeholder phrases
    gate_errors.extend(_v5_scan_placeholders(slides_list, 'slides'))

    # Auto-align total slide seconds if within small rounding delta of target duration
    if req_secs and slides_list and not gate_errors:
        cur_sum = sum(int(s.get('seconds', 0)) for s in slides_list)
        if cur_sum != int(req_secs):
            diff = int(req_secs) - cur_sum
            if abs(diff) <= 60:
                slides_list[-1]['seconds'] = max(20, int(slides_list[-1].get('seconds', 45)) + diff)

    if gate_errors:
        print(json.dumps({
            'status': 'rejected_by_quality_gate',
            'error_count': len(gate_errors),
            'errors': gate_errors,
            'fix_hint': 'Fix every listed item in deck_spec.json with grounded content from paper_digest.md / pages.txt, then re-run build.',
        }, ensure_ascii=False, indent=2))
        sys.exit(2)
    return plan


def build(planfile, out, name=None, casefile=None, patchfile=None):
    plan = read(planfile)
    base = Path(planfile).resolve().parent
    if patchfile:
        patch_p = Path(patchfile).resolve()
        plan = apply_plan_patch(plan, read(patch_p), plan_base=base, patch_base=patch_p.parent)
    plan = _v5_prepare_and_gate_plan(plan, base, casefile=casefile)
    out = Path(out)
    out.mkdir(parents=True, exist_ok=True)

    contract_name = None
    if casefile:
        contract_name = parse_contract(read(casefile)).get('deliverable_filename')
        if not contract_name:
            try:
                contract_name = discover_inputs(casefile, inspect_decks=False).get('deliverable_filename')
            except Exception:
                pass
    deck_name = safe_rel_filename(
        name or plan.get('deliverable_filename') or plan.get('output_name') or plan.get('output_filename') or contract_name,
        default='deck.pptx',
    )
    pdf_name = str(Path(deck_name).with_suffix('.pdf')).replace('\\', '/')

    if any((out / f).exists() for f in [pdf_name, 'deck.pdf', 'render.json']) or any(out.glob('preview-*.png')):
        raise ValueError('Use a fresh output directory per revision to prevent stale previews')

    template = base / plan['template']
    z = pkg(template)
    orig_template_z = dict(z)
    meta = inspect(z)
    old = pkg(base / plan['starting']) if plan.get('starting') else {}
    old_meta = inspect(old) if old else None
    old_pages = old_meta['slides'] if old_meta else []
    pages = plan['slides']
    assert pages and meta['layouts'], 'empty slides or no template layout'
    cfg = dict(plan.get('style', {}), total=len(pages))
    flags = []
    if len(pages) != plan.get('count', len(pages)):
        flags.append('wrong slide count')
    seconds = sum(s.get('seconds', 0) for s in pages)
    if 'seconds' in plan and seconds != plan['seconds']:
        flags.append('time budget mismatch')
    used = set()
    for s in pages:
        for n in s.get('from', []):
            if not 1 <= n <= len(old_pages):
                flags.append('invalid origin ' + str(n))
            else:
                used.add(n)
    omitted = sorted(set(range(1, len(old_pages) + 1)) - used)
    if omitted and not plan.get('omissions'):
        flags.append('unmapped starting pages ' + str(omitted))

    pres = X.fromstring(z[P])
    pres.attrib.pop('{http://schemas.openxmlformats.org/markup-compatibility/2006}Ignorable', None)
    for e in list(pres):
        if e.tag in [tag('p:custShowLst'), tag('p:extLst')]:
            pres.remove(e)
    ids = pres.find('p:sldIdLst', NS)
    if ids is None:
        ids = X.Element(tag('p:sldIdLst'))
        sz_el = pres.find('p:sldSz', NS)
        pres.insert(list(pres).index(sz_el) if sz_el is not None else len(pres), ids)
    ids.clear()
    rels = X.fromstring(z[relpath(P)])
    for e in list(rels):
        if e.get('Type').endswith('/slide'):
            rels.remove(e)
    ct = X.fromstring(z[CT])
    potx_converted = False
    for e in ct:
        if e.get('PartName') == '/' + P:
            if 'template.main+xml' in (e.get('ContentType') or ''):
                potx_converted = True
            e.set('ContentType', 'application/vnd.openxmlformats-officedocument.presentationml.presentation.main+xml')

    def register(path, kind):
        if not any(e.get('PartName') == '/' + path for e in ct):
            sub(ct, 'c:Override', PartName='/' + path, ContentType='application/vnd.openxmlformats-officedocument.presentationml.' + kind + '+xml')

    for ext, mime in [('png', 'image/png'), ('jpg', 'image/jpeg')]:
        if not any(e.get('Extension') == ext for e in ct):
            sub(ct, 'c:Default', Extension=ext, ContentType=mime)

    nm = related(z, P, 'notesMaster')
    notes_master_synthesized = False
    if not nm:
        notes_master_synthesized = True
        nm_path = 'ppt/notesMasters/notesMaster1.xml'
        nr, nt = tree('notesMaster')
        for typ, idx, b in [('sldImg', 2, [54, 40, 432, 290]), ('body', 1, [54, 365, 432, 310])]:
            textbox(nt, b, [], typ, 12, {}, dict(type=typ, idx=idx))
            sub(nt[-1].find('p:txBody', NS), 'a:p')
        sub(nr, 'p:clrMap', bg1='lt1', tx1='dk1', bg2='lt2', tx2='dk2',
            **{a: a for a in ['accent1', 'accent2', 'accent3', 'accent4', 'accent5', 'accent6', 'hlink', 'folHlink']})
        z[nm_path] = xml(nr)
        register(nm_path, 'notesMaster')
        rr = X.Element(tag('b:Relationships'))
        if meta['themes']:
            ntpath = 'ppt/theme/notesTheme.xml'
            z[ntpath] = z[next(iter(meta['themes']))]
            sub(ct, 'c:Override', PartName='/' + ntpath, ContentType='application/vnd.openxmlformats-officedocument.theme+xml')
            link(rr, nm_path, ntpath, 'theme')
        z[relpath(nm_path)] = xml(rr)
        lst = X.Element(tag('p:notesMasterIdLst'))
        sm_el = pres.find('p:sldMasterIdLst', NS)
        ins_pos = (list(pres).index(sm_el) + 1) if sm_el is not None else 0
        pres.insert(ins_pos, lst)
        sub(lst, 'p:notesMasterId').set(tag('r:id'), link(rels, P, nm_path, 'notesMaster'))
        nm = [nm_path]
    cfg['notes_idx'] = next((v['idx'] for v in phs(z, nm[0]) if v['type'] == 'body'), 1)

    from visual_components import compose_component_slide
    results = []
    if plan.get('language') and 'language' not in cfg:
        cfg['language'] = plan['language']
    for i, s in enumerate(pages, 1):
        path = 'ppt/slides/slide%d.xml' % i
        note = 'ppt/notesSlides/notesSlide%d.xml' % i
        if plan.get('render_engine') == 'legacy':
            root, rr, nr, rec = compose(z, meta, path, s, i, cfg, base, old)
        else:
            root, rr, nr, rec = compose_component_slide(
                z, meta, path, s, i, len(pages), cfg, base, old,
                add_picture_fn=add_picture,
                image_size_fn=image_size,
                choose_layout_fn=choose,
                link_fn=link,
                tree_fn=tree,
                nvshape_fn=nvshape,
                textbox_fn=textbox,
            )
        results.append(rec)
        sub(ids, 'p:sldId', id=255 + i).set(tag('r:id'), link(rels, P, path, 'slide'))
        register(path, 'slide')
        register(note, 'notesSlide')
        link(rr, path, note, 'notesSlide')
        nrels = X.Element(tag('b:Relationships'))
        link(nrels, note, path, 'slide')
        link(nrels, note, nm[0], 'notesMaster')
        z[path], z[relpath(path)], z[note], z[relpath(note)] = map(xml, [root, rr, nr, nrels])

    ct[:] = sorted(ct, key=lambda c: c.tag != tag('c:Default'))
    z[P], z[relpath(P)] = xml(pres), xml(rels)

    # Reachability pruning avoids leaking stale sample slides, thumbnails, notes and media.
    rr = X.fromstring(z['_rels/.rels'])
    for e in list(rr):
        if e.get('Type').endswith('/thumbnail'):
            rr.remove(e)
    z['_rels/.rels'] = xml(rr)
    keep = set()
    todo = ['']
    while todo:
        p = todo.pop()
        if p in keep:
            continue
        if p and p not in z:
            raise ValueError('broken internal relationship ' + p)
        keep.add(p)
        if relpath(p) in z:
            keep.add(relpath(p))
        todo.extend(t for k, t in links(z, p).values())
    for e in list(ct):
        if e.get('PartName') and unquote(e.get('PartName')).lstrip('/') not in keep:
            ct.remove(e)
    z[CT] = xml(ct)

    dest = out / deck_name
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp_dest = dest.with_suffix('.tmp')
    with zipfile.ZipFile(tmp_dest, 'w', zipfile.ZIP_DEFLATED) as f:
        for k in sorted((keep - {''}) | {CT}):
            f.writestr(k, z[k])
    tmp_dest.replace(dest)

    # Independent package verification + SHA-256 template master/layout/theme fidelity audit
    a = pkg(dest)
    assert len(slides(a)) == len(results)
    for p, r in zip(slides(a), results):
        assert related(a, p, 'slideLayout') == [r['layout']] and related(a, r['layout'], 'slideMaster') == [r['master']]
        for part in [r['layout'], r['master'], *related(a, r['master'], 'theme')]:
            assert a[part] == z[part]
        assert r['title'] in paragraphs(X.fromstring(a[p]))
        assert related(a, related(a, p, 'notesSlide')[0], 'slide') == [p]
    template_fidelity = check_template_fidelity(
        orig_template_z, a, template_path=template.resolve(),
        potx_converted=potx_converted, notes_master_synthesized=notes_master_synthesized,
    )
    assert template_fidelity['ok'], f"template fidelity violation: {template_fidelity}"

    hashes = {
        str(q): sha((base / q).read_bytes())
        for q in [plan['template'], plan.get('starting'), *plan.get('materials', [])]
        if q and (base / q).is_file()
    }
    for m in plan.get('materials', []):
        if m not in hashes:
            flags.append('missing source ' + m)

    # Emit structured cross-template migration mapping report
    def _ar_label(sz):
        if not sz or len(sz) != 2 or not sz[1]:
            return 'unknown'
        ratio = sz[0] / sz[1]
        if abs(ratio - 16 / 9) < 0.08:
            return f'16:9 ({sz[0]:.0f}x{sz[1]:.0f} pt)'
        if abs(ratio - 4 / 3) < 0.08:
            return f'4:3 ({sz[0]:.0f}x{sz[1]:.0f} pt)'
        return f'{ratio:.2f}:1 ({sz[0]:.0f}x{sz[1]:.0f} pt)'

    src_size = old_meta['size_pt'] if old_meta else None
    tgt_size = meta['size_pt']
    old_by_page = {op['page']: op for op in old_pages}
    page_mappings = []
    for r in results:
        src_pgs = [n for n in r.get('from', []) if n in old_by_page]
        src_layouts = []
        src_counts = dict(shapes=0, tables=0, images=0)
        for n in src_pgs:
            op = old_by_page[n]
            for ly in op.get('layout', []):
                if ly not in src_layouts:
                    src_layouts.append(ly)
            src_counts['shapes'] += len(op.get('shapes', []))
            src_counts['tables'] += len(op.get('tables', []))
            src_counts['images'] += len(op.get('images', []))
        ph_bindings = [
            dict(
                role=el['role'],
                ph_idx=el.get('idx'),
                placeholder_type=el.get('placeholder_type'),
                box_pt=[round(v, 1) for v in el['box']],
                font_pt=el.get('pt'),
            )
            for el in r.get('elements', [])
        ]
        vis_migrated = [
            dict(
                index=im.get('visual_index'),
                part=im.get('part'),
                pixels=im.get('pixels'),
                rect_pt=[round(v, 1) for v in im.get('rect_pt', [])],
                ppi=im.get('ppi'),
            )
            for im in r.get('images', [])
        ]
        page_mappings.append(dict(
            target_page=r['page'],
            role=r.get('role', 'cover' if r['page'] == 1 else 'content'),
            source_pages=src_pgs,
            source_layouts=src_layouts,
            source_element_counts=src_counts if src_pgs else None,
            target_layout=r['layout'],
            target_layout_name=r['layout_name'],
            target_master=r['master'],
            theme_mode=r.get('theme_mode'),
            footer_mode=r.get('footer_mode'),
            visual_layout_mode=r.get('visual_layout_mode'),
            placeholder_bindings=ph_bindings,
            visuals_migrated=vis_migrated,
            tables_count=len(r.get('tables', [])),
            changes=r.get('changes', ''),
            flags=r.get('flags', []),
        ))

    mapping_report = dict(
        schema_version='template-mapping-report/v1',
        case_id=plan.get('case_id'),
        source_starting_deck=plan.get('starting'),
        source_size_pt=src_size,
        target_template=plan['template'],
        target_size_pt=tgt_size,
        aspect_ratio_change=(
            f'{_ar_label(src_size)} -> {_ar_label(tgt_size)}' if src_size and src_size != tgt_size
            else ('unchanged (' + _ar_label(tgt_size) + ')')
        ),
        template_fidelity=dict(
            parts_checked=template_fidelity['parts_checked'],
            parts_matched=template_fidelity['parts_matched'],
            potx_converted=template_fidelity['potx_converted'],
            notes_master_synthesized=template_fidelity['notes_master_synthesized'],
            ok=template_fidelity['ok'],
        ),
        omitted_source_pages=omitted,
        omissions=plan.get('omissions'),
        page_mappings=page_mappings,
    )
    dump(out / 'template_mapping_report.json', mapping_report)

    all_advisories = [f"{r['page']} {adv}" for r in results for adv in r.get('advisories', [])]
    report = dict(
        case_id=plan.get('case_id'),
        deck_filename=deck_name,
        pdf_filename=pdf_name,
        template_mapping_filename='template_mapping_report.json',
        patch_applied=str(Path(patchfile).resolve()) if patchfile else None,
        inputs=hashes,
        deck_sha256=sha(dest.read_bytes()),
        audience=plan.get('audience'),
        seconds=seconds,
        unmapped_original_pages=omitted,
        omissions=plan.get('omissions'),
        package_check='reopened; slide-layout-master-theme SHA-256 and notes relationships checked',
        template_fidelity=template_fidelity,
        themes=meta['themes'],
        masters=meta['masters'],
        size_pt=meta['size_pt'],
        flags=flags,
        advisories=all_advisories,
        pages=results,
        version='3.1',
        render='pending',
    )
    report['issue_classification'] = _classify_issues(report, None, plan, False, False, False)
    dump(out / 'evidence.json', report)
    dump(out / 'replay.json', plan)
    (out / 'speaker.md').write_text(
        '\n\n'.join(
            '## ' + str(r['page']) + ' ' + r['title'] + '\n\n' + r.get('notes', '') + '\n\n' + ' · '.join(r.get('sources', []))
            for r in results
        ) + '\n',
        encoding='utf-8',
        newline='\n',
    )
    print(json.dumps([flags] + [[r['page'], r['flags']] for r in results if r['flags']], ensure_ascii=False))


def render(out, raise_on_missing=True):
    out = Path(out).resolve()
    evidence = read(out / 'evidence.json')
    replay = read(out / 'replay.json') if (out / 'replay.json').exists() else {}
    deck_name = evidence.get('deck_filename', 'deck.pptx')
    pdf_name = evidence.get('pdf_filename', str(Path(deck_name).with_suffix('.pdf')).replace('\\', '/'))
    deck = out / deck_name
    if not deck.exists():
        raise FileNotFoundError(f'Deck not found: {deck}')
    if sha(deck.read_bytes()) != evidence['deck_sha256']:
        raise ValueError('Deck changed. Rebuild from updated plan.')

    font_subs = probe_font_substitutions(evidence.get('themes', {}), style_cfg=replay.get('style'))
    report = {
        'status': 'partial',
        'deck_filename': deck_name,
        'pdf_filename': pdf_name,
        'deck_sha256': evidence['deck_sha256'],
        'font_substitutions': font_subs,
        'issues': [],
        'pages': [],
    }

    def run(cmd):
        p = subprocess.run([str(a) for a in cmd], capture_output=True, timeout=90)
        if p.returncode:
            raise RuntimeError(str(cmd[0]) + ' ' + p.stderr.decode(errors='replace')[:400])
        return p.stdout.decode('utf-8', 'replace')

    def norm(text):
        return re.sub(r'\s+', '', text).casefold()

    try:
        with tempfile.TemporaryDirectory() as d:
            temp = Path(d)
            office = shutil.which('libreoffice') or shutil.which('soffice')
            if not office:
                report['renderer_missing'] = True
                report['renderer_unavailable'] = True
                report['status'] = 'renderer_unavailable'
                raise RuntimeError('renderer_unavailable: missing office renderer')
            report['renderer'] = run([office, '--version']).strip()
            report['log'] = run([
                office, '-env:UserInstallation=' + (temp / 'profile').as_uri(),
                '--headless', '--convert-to', 'pdf', '--outdir', temp, deck,
            ])
            pdf = temp / (Path(deck_name).stem + '.pdf')
            if not pdf.exists():
                pdfs = list(temp.glob('*.pdf'))
                if pdfs:
                    pdf = pdfs[0]
                else:
                    raise RuntimeError('office converter produced no PDF')
            report['pdf_sha256'] = sha(pdf.read_bytes())
            out_pdf = out / pdf_name
            out_pdf.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(pdf, out_pdf)
            if shutil.which('pdffonts'):
                report['pdf_fonts'] = run(['pdffonts', pdf])

            # Preview PNG generation: prefer pdftoppm, fall back to PyMuPDF (fitz) if available
            if shutil.which('pdftoppm'):
                run(['pdftoppm', '-scale-to', '1350', '-png', pdf, temp / 'page'])
                files = sorted(temp.glob('page-*.png'), key=lambda p: int(p.stem.split('-')[-1]))
                if len(files) != len(evidence['pages']):
                    report['issues'].append('export page count mismatch')
                for i, p in enumerate(files, 1):
                    name = 'preview-%03d.png' % i
                    shutil.copyfile(p, out / name)
                    report['pages'].append(dict(page=i, preview=name, sha256=sha(p.read_bytes())))
            else:
                try:
                    try:
                        import pymupdf as fitz  # type: ignore
                    except ImportError:
                        import fitz  # type: ignore
                    doc = fitz.open(str(pdf))
                    if len(doc) != len(evidence['pages']):
                        report['issues'].append('export page count mismatch')
                    for i, page in enumerate(doc, 1):
                        pix = page.get_pixmap(dpi=150)
                        name = 'preview-%03d.png' % i
                        pix.save(str(out / name))
                        report['pages'].append(dict(page=i, preview=name, sha256=sha((out / name).read_bytes())))
                    doc.close()
                except Exception:
                    report['issues'].append('no pdftoppm: inspect PDF manually')

            # Automated blank/collapsed page pixel check on generated previews
            if report['pages']:
                per_page_vis = []
                blank_pages = []
                for pinfo in report['pages']:
                    va = inspect_png_blank(out / pinfo['preview'])
                    va['page'] = pinfo['page']
                    per_page_vis.append(va)
                    if va.get('is_blank'):
                        blank_pages.append(pinfo['page'])
                        report['issues'].append(f"blank/collapsed preview page {pinfo['page']}")
                report['visual_audit'] = dict(
                    pages_checked=len(per_page_vis),
                    blank_pages=blank_pages,
                    ok=(len(blank_pages) == 0),
                    per_page=per_page_vis,
                )

            # Text and image parity check: prefer PyMuPDF (reading-order blocks, immune to multi-column -layout interleaving)
            text = None
            try:
                try:
                    import pymupdf as fitz  # type: ignore
                except ImportError:
                    import fitz  # type: ignore
                doc = fitz.open(str(pdf))
                text = [pg.get_text('text') for pg in doc]
                doc.close()
            except Exception:
                if shutil.which('pdftotext'):
                    # Do NOT use -layout here: multi-column cards interleave across lines under -layout!
                    text = run(['pdftotext', pdf, '-']).split('\f')
                    if text and not text[-1].strip():
                        text.pop()
                else:
                    report['issues'].append('no pdftotext: compare visible text manually')

            if text is not None:
                if len(text) != len(evidence['pages']):
                    report['issues'].append('extracted page count mismatch')
                z = pkg(deck)
                report.setdefault('advisories', [])
                for i, (p, txt) in enumerate(zip(slides(z), text), 1):
                    pdf_norm = norm(txt)
                    slide_paras = [s for s in paragraphs(X.fromstring(z[p])) if len(norm(s)) >= 3]
                    # Check token-level recall so native sub/superscript runs (baseline=-25000) or multi-column boxes never false-fail!
                    missing_paras = []
                    total_chars = 0
                    matched_chars = 0
                    for s in slide_paras:
                        ns = norm(s)
                        total_chars += len(ns)
                        if ns in pdf_norm:
                            matched_chars += len(ns)
                            continue
                        # Split into short chunks/tokens (4+ chars or CJK tokens) and check presence
                        toks = re.findall(r'[\u4e00-\u9fff]{2,}|[a-z0-9]{2,}', ns)
                        if not toks:
                            matched_chars += len(ns)
                        else:
                            hit_t = sum(len(tk) for tk in toks if tk in pdf_norm)
                            tot_t = sum(len(tk) for tk in toks)
                            if tot_t == 0 or (hit_t / tot_t) >= 0.72:
                                matched_chars += len(ns)
                            else:
                                missing_paras.append(s)
                    recall = (matched_chars / max(1, total_chars)) if total_chars else 1.0
                    if missing_paras:
                        if recall < 0.70:
                            report['issues'].append(dict(page=i, missing_text_ratio=round(1.0 - recall, 3), check_text_or_order=missing_paras[:4]))
                        else:
                            report['advisories'].append(dict(page=i, minor_pdf_order_diff=missing_paras[:3]))
                    if shutil.which('pdfimages'):
                        imgs = run(['pdfimages', '-f', i, '-l', i, '-list', pdf])
                        if len(re.findall(r'\simage\s', imgs)) < len(evidence['pages'][i - 1]['images']):
                            report['issues'].append(dict(page=i, check_images=True))

            if not report['issues']:
                report['status'] = 'rendered; visual review required'
    except Exception as e:
        report['issues'].append(str(e))
    dump(out / 'render.json', report)
    evidence['render'] = report['status']
    dump(out / 'evidence.json', evidence)
    print(report['status'], report['issues'])
    if not report.get('pdf_sha256') and raise_on_missing:
        sys.exit(2)
    return report


def finalize(casefile, out, patchfile=None, do_render=False):
    """Assemble contract-compliant result.json from evidence.json + optional render + optional patch."""
    case = read(casefile)
    out = Path(out)
    if do_render:
        render(out, raise_on_missing=False)
    ev = read(out / 'evidence.json')
    r = read(out / 'render.json') if (out / 'render.json').exists() else None
    replay = read(out / 'replay.json') if (out / 'replay.json').exists() else {}
    patch = read(patchfile) if patchfile else {}

    intake_info = {}
    try:
        intake_info = discover_inputs(casefile, inspect_decks=False)
    except Exception:
        intake_info = {}

    contract = parse_contract(case)
    deck_name = ev.get('deck_filename', 'deck.pptx')
    pdf_name = ev.get('pdf_filename', str(Path(deck_name).with_suffix('.pdf')).replace('\\', '/'))
    has_pdf = bool(r and r.get('pdf_sha256') and (out / pdf_name).exists())

    # On-demand compatibility mirror (e.g. if build ran without --case producing deck.pptx while contract expects presentation.pptx)
    want_deliv = contract.get('deliverable_filename') or intake_info.get('deliverable_filename')
    if want_deliv:
        want_deliv = safe_rel_filename(want_deliv)
        if want_deliv != deck_name and (out / deck_name).is_file() and not (out / want_deliv).exists():
            (out / want_deliv).parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(out / deck_name, out / want_deliv)
            if has_pdf:
                want_pdf = str(Path(want_deliv).with_suffix('.pdf')).replace('\\', '/')
                if (out / pdf_name).is_file() and not (out / want_pdf).exists():
                    shutil.copyfile(out / pdf_name, out / want_pdf)
    primary_pptx = want_deliv if (want_deliv and (out / want_deliv).is_file()) else deck_name
    primary_pdf_cand = str(Path(primary_pptx).with_suffix('.pdf')).replace('\\', '/')
    primary_pdf = primary_pdf_cand if (has_pdf and (out / primary_pdf_cand).is_file()) else (pdf_name if has_pdf else None)
    # If contract explicitly requests deck.pptx in expected_files while presentation.pptx was built, mirror deck.pptx too
    if 'deck.pptx' in contract.get('expected_files', []) and (out / primary_pptx).is_file() and not (out / 'deck.pptx').exists():
        shutil.copyfile(out / primary_pptx, out / 'deck.pptx')

    blocking_flags = list(ev.get('flags', [])) + [f"{p['page']} {fl}" for p in ev.get('pages', []) for fl in p.get('flags', [])]
    render_unavailable = bool(
        r is None or r.get('renderer_unavailable') or r.get('renderer_missing') or r.get('status') == 'renderer_unavailable'
    )
    pdf_required_by_contract = any(
        ef.lower().endswith('.pdf') and not (out / ef).is_file()
        for ef in contract.get('expected_files', [])
    )
    real_render_error = bool(r and not render_unavailable and (not has_pdf or r.get('issues')))
    tf = ev.get('template_fidelity') or {}
    tf_failed = (tf.get('ok') is False)
    # Do NOT self-sabotage status when the PPTX is clean and only the optional office renderer is unavailable
    full_ok = (not blocking_flags) and (not pdf_required_by_contract) and (not real_render_error) and (not tf_failed)

    # Choose honest status respecting declared status_enum when present
    status_enum = contract.get('status_enum')
    if full_ok:
        status = 'completed'
        if status_enum and status not in status_enum:
            for cand in ('success', 'ok', 'passed', 'done'):
                if cand in status_enum:
                    status = cand
                    break
    else:
        status = 'partial'
        if status_enum and status not in status_enum:
            for cand in ('needs_review', 'degraded', 'incomplete', 'failed'):
                if cand in status_enum:
                    status = cand
                    break

    all_sources = []
    all_uncertainties = []
    all_changes = []
    pages_summary = []
    content_map = []
    claim_source_map = []
    change_records = []
    per_slide_time = []
    all_tables_meta = []
    slide_layout_records = []

    for p in ev.get('pages', []):
        for s_item in p.get('sources', []):
            if s_item not in all_sources:
                all_sources.append(s_item)
        vis_sources = []
        vis_brief = []
        for v in p.get('visuals', []):
            if v.get('source'):
                vis_sources.append(v['source'])
                if v['source'] not in all_sources:
                    all_sources.append(v['source'])
            vis_brief.append(dict(
                kind='table' if 'table' in v else 'image',
                caption=v.get('caption', ''),
                source=v.get('source', ''),
            ))
        all_tables_meta.extend(p.get('tables', []))
        if p.get('uncertainty'):
            all_uncertainties.append(f"Slide {p['page']}: {p['uncertainty']}")
        if p.get('changes'):
            all_changes.append(f"Slide {p['page']}: {p['changes']}")

        pg_entry = dict(
            page=p['page'],
            role=p.get('role', 'cover' if p['page'] == 1 else 'content'),
            title=p.get('title', ''),
            claim=p.get('claim', ''),
            layout=p.get('layout_name') or p.get('layout'),
            footer_mode=p.get('footer_mode'),
            visual_layout_mode=p.get('visual_layout_mode'),
            sources=p.get('sources', []),
            changes=p.get('changes', ''),
            uncertainty=p.get('uncertainty', ''),
            flags=p.get('flags', []),
        )
        pages_summary.append(pg_entry)
        content_map.append(dict(
            page=p['page'],
            role=pg_entry['role'],
            title=p.get('title', ''),
            claim=p.get('claim', ''),
            sources=p.get('sources', []),
            visuals=vis_brief,
            images_count=len(p.get('images', [])),
            tables_count=len(p.get('tables', [])),
            seconds=p.get('seconds', 0),
            notes=p.get('notes', ''),
            from_pages=p.get('from', []),
            template_layout=p.get('layout'),
            template_layout_name=p.get('layout_name'),
            template_master=p.get('master'),
            theme_mode=p.get('theme_mode'),
            footer_mode=p.get('footer_mode'),
            visual_layout_mode=p.get('visual_layout_mode'),
            changes=p.get('changes', ''),
            uncertainty=p.get('uncertainty', ''),
        ))
        claim_source_map.append(dict(
            page=p['page'],
            title=p.get('title', ''),
            claim=p.get('claim', ''),
            sources=p.get('sources', []),
            visual_sources=vis_sources,
        ))
        change_records.append(dict(
            page=p['page'],
            title=p.get('title', ''),
            from_pages=p.get('from', []),
            changes=p.get('changes', ''),
            target_layout=p.get('layout_name') or p.get('layout'),
        ))
        per_slide_time.append(dict(
            page=p['page'],
            title=p.get('title', ''),
            seconds=p.get('seconds', 0),
        ))
        slide_layout_records.append(dict(
            page=p['page'],
            layout=p.get('layout'),
            layout_name=p.get('layout_name'),
            master=p.get('master'),
            theme_mode=p.get('theme_mode'),
        ))

    if not has_pdf:
        all_uncertainties.append('renderer_unavailable: PDF/PNG rendering unavailable or not executed; editable PPTX delivered with structural and template-fidelity checks.')
    for fl in blocking_flags:
        all_uncertainties.append('build_flag: ' + str(fl))

    # Grounded blocking exceptions list ([] when clean!)
    exceptions_list = []
    for fl in blocking_flags:
        exceptions_list.append(str(fl))
    if tf_failed:
        exceptions_list.append('template_fidelity_failed: master/layout/theme SHA-256 mismatch or broken chain')
    if pdf_required_by_contract:
        exceptions_list.append('missing_required_pdf_deliverable')
    if real_render_error and r:
        for iss in r.get('issues', []):
            exceptions_list.append(f'render_error: {iss}')

    previews = [p['preview'] for p in (r.get('pages', []) if r else []) if (out / p['preview']).exists()]
    deliverables = {
        'pptx': primary_pptx,
        'evidence': 'evidence.json',
        'replay': 'replay.json',
        'speaker_notes': 'speaker.md',
    }
    if (out / 'template_mapping_report.json').exists():
        deliverables['template_mapping'] = 'template_mapping_report.json'
    if primary_pdf:
        deliverables['pdf'] = primary_pdf
    if previews:
        deliverables['previews'] = previews
    if r is not None:
        deliverables['render_log'] = 'render.json'

    render_status_val = r.get('status') if r else 'renderer_unavailable'
    render_reason = (
        '; '.join(str(x) for x in (r.get('issues') or []))
        if (r and r.get('issues'))
        else 'Office renderer (libreoffice/soffice) unavailable in current environment; editable PPTX and template fidelity verified.'
    )

    exp_prop_type = str((contract.get('properties', {}).get('export_artifact') or {}).get('type', '')).lower()
    if primary_pdf:
        export_artifact_val = primary_pdf
    elif exp_prop_type == 'string':
        export_artifact_val = f'renderer_unavailable: {render_reason}'
    else:
        export_artifact_val = dict(
            pdf_path=None,
            render_status=render_status_val,
            reason=render_reason,
        )

    actual_slides = len(ev.get('pages', []))
    expected_slides = replay.get('count', actual_slides)
    actual_secs = ev.get('seconds', sum(p.get('seconds', 0) for p in ev.get('pages', [])))
    expected_secs = replay.get('seconds')
    unmapped_orig = ev.get('unmapped_original_pages', [])
    min_hdr_c = min((t.get('header_contrast', 0) for t in all_tables_meta), default=None)
    min_body_c = min((t.get('body_contrast', 0) for t in all_tables_meta), default=None)
    va_info = (r.get('visual_audit') or {}) if r else {}

    issue_cls = _classify_issues(ev, r, replay, bool(primary_pdf), pdf_required_by_contract, real_render_error)
    ev['issue_classification'] = issue_cls
    dump(out / 'evidence.json', ev)

    compliance_checks = dict(
        template_fidelity=dict(
            ok=bool(tf.get('ok', True)),
            parts_checked=tf.get('parts_checked', 0),
            parts_matched=tf.get('parts_matched', 0),
            mismatched_parts=tf.get('mismatched_parts', []),
            missing_parts=tf.get('missing_parts', []),
            chain_errors=tf.get('chain_errors', []),
            potx_converted=bool(tf.get('potx_converted', False)),
            notes_master_synthesized=bool(tf.get('notes_master_synthesized', False)),
        ),
        layout_and_overflow=dict(
            blocking_flags_count=len(blocking_flags),
            blocking_flags=blocking_flags,
            overflow_or_overlap_ok=not any(
                any(tok in str(f).lower() for tok in ('overflow', 'overlap', 'out of bounds'))
                for f in blocking_flags
            ),
            advisories_count=len(ev.get('advisories', [])),
        ),
        contrast_checks=dict(
            tables_checked=len(all_tables_meta),
            min_header_contrast=min_hdr_c,
            min_body_contrast=min_body_c,
            wcag_aa_ok=all(t.get('header_contrast', 0) >= 4.5 and t.get('body_contrast', 0) >= 4.5 for t in all_tables_meta),
            header_single_line_all_ok=all(t.get('header_single_line_ok', True) for t in all_tables_meta),
        ),
        slide_count_check=dict(
            expected=expected_slides,
            actual=actual_slides,
            ok=(actual_slides == expected_slides),
        ),
        time_budget_check=dict(
            expected_seconds=expected_secs,
            actual_seconds=actual_secs,
            ok=(expected_secs is None or actual_secs == expected_secs),
        ),
        source_preservation_check=dict(
            unmapped_original_pages=unmapped_orig,
            omissions_documented=(bool(ev.get('omissions')) if unmapped_orig else True),
            ok=(not unmapped_orig) or bool(ev.get('omissions')),
        ),
        render_check=dict(
            render_status=render_status_val,
            has_pdf=bool(primary_pdf),
            pdf_artifact=primary_pdf,
            previews_count=len(previews),
            visual_audit_ok=va_info.get('ok'),
            blank_pages=va_info.get('blank_pages', []),
        ),
        issue_classification=issue_cls,
        overall_ok=bool(full_ok),
    )

    plan_summary = dict(
        case_id=case.get('case_id', ev.get('case_id')),
        template=replay.get('template') or tf.get('template_path'),
        starting=replay.get('starting'),
        deliverable_filename=primary_pptx,
        slide_count=actual_slides,
        total_seconds=actual_secs,
        replay_path='replay.json',
        slides=[
            dict(
                page=p['page'],
                role=p.get('role', 'cover' if p['page'] == 1 else 'content'),
                title=p.get('title', ''),
                layout=p.get('layout_name') or p.get('layout'),
                seconds=p.get('seconds', 0),
                from_pages=p.get('from', []),
            )
            for p in ev.get('pages', [])
        ],
    )
    time_allocation = dict(
        total_seconds=actual_secs,
        expected_seconds=expected_secs,
        per_slide=per_slide_time,
    )
    template_inheritance = dict(
        template_path=tf.get('template_path') or replay.get('template'),
        template_fidelity=compliance_checks['template_fidelity'],
        size_pt=ev.get('size_pt'),
        masters=ev.get('masters'),
        template_mapping_path='template_mapping_report.json' if (out / 'template_mapping_report.json').exists() else None,
        slide_layouts=slide_layout_records,
    )
    warnings_list = [f'advisory: {a}' for a in ev.get('advisories', [])]
    if not has_pdf:
        warnings_list.append('renderer_unavailable: PDF/PNG previews not generated locally')

    summary_text = (
        f"Built {actual_slides} editable slide(s) in {primary_pptx} "
        f"(status={status}, flags={len(blocking_flags)}, render={'pdf+png' if primary_pdf else render_status_val})."
    )

    alias_map = {
        'case_id': case.get('case_id', ev.get('case_id')),
        'status': status,
        'editable_source': primary_pptx,
        'export_artifact': export_artifact_val,
        'content_map': content_map,
        'compliance_checks': compliance_checks,
        'exceptions': exceptions_list,
        'plan': plan_summary,
        'claim_source_map': claim_source_map,
        'time_allocation': time_allocation,
        'change_records': change_records,
        'template_inheritance': template_inheritance,
        'deck_path': primary_pptx,
        'deliverable_pptx': primary_pptx,
        'pptx_path': primary_pptx,
        'presentation_path': primary_pptx,
        'presentation': primary_pptx,
        'output_pptx': primary_pptx,
        'slide_deck': primary_pptx,
        'pdf_path': primary_pdf,
        'rendered_pdf': primary_pdf,
        'pdf_export': export_artifact_val,
        'evidence_map_path': 'evidence.json',
        'evidence_path': 'evidence.json',
        'evidence_map': content_map,
        'template_mapping_path': 'template_mapping_report.json' if (out / 'template_mapping_report.json').exists() else None,
        'speaker_notes_path': 'speaker.md',
        'replay_path': 'replay.json',
        'render_log_path': 'render.json' if r is not None else None,
        'pages': pages_summary,
        'slides': pages_summary,
        'sources': all_sources,
        'uncertainty': all_uncertainties,
        'limitations': all_uncertainties,
        'missing_materials': issue_cls['missing_materials'],
        'cannot_determine': issue_cls['cannot_determine'],
        'execution_failures': issue_cls['execution_failures'],
        'issue_classification': issue_cls,
        'warnings': warnings_list,
        'errors': exceptions_list,
        'changes': all_changes,
        'change_log': all_changes,
        'omissions': ev.get('omissions') or [],
        'summary': summary_text,
        'deliverables': deliverables,
        'artifacts': deliverables,
        'preview_images': previews,
        'previews': previews,
        'deck_sha256': ev.get('deck_sha256'),
        'template_fidelity': ev.get('template_fidelity'),
        'render_status': render_status_val,
    }

    allowed = set(contract['allowed_keys']) if contract.get('allowed_keys') is not None else None
    if allowed is not None:
        result = {}
        for k in list(dict.fromkeys(['case_id'] + contract['required_keys'] + sorted(allowed))):
            if k in allowed and k in alias_map and alias_map[k] is not None:
                result[k] = alias_map[k]
    else:
        result = {
            'case_id': alias_map['case_id'],
            'status': status,
            'deck_path': primary_pptx,
            'evidence_map_path': 'evidence.json',
            'speaker_notes_path': 'speaker.md',
            'summary': summary_text,
            'sources': all_sources,
            'pages': pages_summary,
            'uncertainty': all_uncertainties,
            'missing_materials': issue_cls['missing_materials'],
            'cannot_determine': issue_cls['cannot_determine'],
            'execution_failures': issue_cls['execution_failures'],
            'changes': all_changes,
            'deliverables': deliverables,
            'deck_sha256': ev.get('deck_sha256'),
            'render_status': render_status_val,
        }
        if (out / 'template_mapping_report.json').exists():
            result['template_mapping_path'] = 'template_mapping_report.json'
        if primary_pdf:
            result['pdf_path'] = primary_pdf
        if previews:
            result['preview_images'] = previews
        for rk in contract['required_keys']:
            if rk not in result and rk in alias_map and alias_map[rk] is not None:
                result[rk] = alias_map[rk]

    if isinstance(patch, dict):
        result.update(patch)
        if allowed is not None:
            result = {k: v for k, v in result.items() if k in allowed}

    dump(out / 'result.json', result)
    print(json.dumps({
        'result_path': str(out / 'result.json'),
        'status': result.get('status'),
        'render_status': render_status_val,
        'deck_filename': primary_pptx,
        'keys': sorted(result.keys()),
    }, ensure_ascii=False))


def draft_plan(input_root, out_plan, template_path=None, starting_path=None, casefile=None, info=None, quiet=False):
    """Generate a valid plan.draft.json skeleton with or without starting-deck.pptx, ready for <2 KB --patch refinement."""
    intake_info = info if isinstance(info, dict) else discover_inputs(input_root, inspect_decks=True)
    if not casefile and intake_info.get('case_file'):
        casefile = intake_info['case_file']
    if not template_path and intake_info.get('target_template'):
        template_path = intake_info['target_template']
    if not starting_path and intake_info.get('starting_deck'):
        starting_path = intake_info['starting_deck']
    if not template_path:
        raise ValueError('draft-plan requires a target template (.pptx or .potx) in INPUT_DIR or via --template')

    tmpl_p = Path(template_path).resolve()
    tmpl_meta = inspect(pkg(tmpl_p))
    layouts = tmpl_meta.get('layouts') or []
    assert layouts, 'target template has no slide layouts'

    case = read(casefile) if (casefile and Path(casefile).is_file()) else {}
    contract = parse_contract(case) if case else intake_info.get('output_contract', {})
    constraints = intake_info.get('constraints', {})
    mat_data = {}
    if intake_info.get('material_file') and Path(intake_info['material_file']).is_file():
        try:
            raw_m = read(intake_info['material_file'])
            if isinstance(raw_m, dict):
                mat_data = raw_m
        except Exception:
            mat_data = {}

    # Scan discovered images (verify PNG/JPEG vs non-embeddable) and source files
    embeddable_imgs = []
    needs_conv_imgs = []
    source_docs = []
    img_exts = {'.png', '.jpg', '.jpeg'}
    conv_exts = {'.svg', '.webp', '.tif', '.tiff', '.bmp'}
    doc_exts = {'.pdf', '.docx', '.txt', '.md', '.csv', '.tsv', '.xml', '.json'}
    for mp in intake_info.get('other_materials', []):
        mp_p = Path(mp)
        ext = mp_p.suffix.lower()
        if ext in img_exts:
            try:
                _, iw, ih = image_size(mp_p.read_bytes(), hint=mp_p.name)
                if iw > 0 and ih > 0:
                    embeddable_imgs.append(dict(path=str(mp_p), name=mp_p.name, width=iw, height=ih))
            except Exception:
                needs_conv_imgs.append(str(mp_p))
        elif ext in conv_exts:
            needs_conv_imgs.append(str(mp_p))
        elif ext in doc_exts:
            source_docs.append(str(mp_p))

    materials = []
    for cand_m in [
        str(Path(starting_path).resolve()) if starting_path else None,
        intake_info.get('material_file'),
        *(intake_info.get('workorder_files') or []),
        *source_docs,
    ]:
        if cand_m and cand_m not in materials and Path(cand_m).is_file():
            materials.append(cand_m)

    primary_src_label = (
        Path(source_docs[0]).name if source_docs
        else (Path(intake_info['material_file']).name if intake_info.get('material_file') else Path(tmpl_p).name)
    )
    cover_layout = choose(layouts, {'title': 'Cover', 'body': ['Subtitle']}, True, [])['path']
    body_layout = choose(layouts, {'title': 'Content', 'body': ['Bullet']}, False, [])['path']
    visual_layout = choose(layouts, {'title': 'Evidence', 'body': ['Bullet']}, False, [{'file': 'x.png'}])['path']

    slides_out = []
    omissions_out = []
    if starting_path and Path(starting_path).is_file():
        start_p = Path(starting_path).resolve()
        old_meta = inspect(pkg(start_p))
        for sl in old_meta['slides']:
            pg = sl['page']
            title_txt = ''
            body_lines = []
            for sh in sl.get('shapes', []):
                if sh.get('kind') != 'sp' or not sh.get('text'):
                    continue
                if not title_txt and sh.get('ph_type') in ('title', 'ctrTitle'):
                    title_txt = ' '.join(sh['text']).strip()
                else:
                    body_lines.extend(sh['text'])
            if not title_txt:
                raw_t = [t for t in sl.get('text', []) if t.strip()]
                title_txt = raw_t[0] if raw_t else f'Slide {pg}'
                if not body_lines and len(raw_t) > 1:
                    body_lines = raw_t[1:]
            visuals = []
            for ti, tbl in enumerate(sl.get('tables', []), 1):
                if tbl.get('rows'):
                    visuals.append(dict(
                        table=tbl['rows'],
                        caption=f"Table {ti} · Migrated from {start_p.name} slide {pg}",
                        source=f"{start_p.name} slide {pg}",
                    ))
            for ii, img_part in enumerate(sl.get('images', []), 1):
                visuals.append(dict(
                    part=img_part,
                    caption=f"Fig {ii} · Migrated from {start_p.name} slide {pg}",
                    source=f"{start_p.name} slide {pg}",
                ))
            notes_txt = '\n'.join(t for t in sl.get('notes', []) if t.strip()) or f'Present key point from {start_p.name} slide {pg}.'
            entry = dict(
                role='cover' if pg == 1 else 'content',
                layout=cover_layout if pg == 1 else (visual_layout if visuals else body_layout),
                title=title_txt,
                claim=title_txt,
                body=body_lines[:6] if body_lines else [],
                seconds=45,
                sources=[f"{start_p.name} slide {pg}"],
                notes=notes_txt,
                changes=f"Migrated slide {pg} from {start_p.name} to {tmpl_p.name}",
                uncertainty='Verify numerical values and figure captions against source materials.',
            )
            entry['from'] = [pg]
            if visuals:
                entry['visuals'] = visuals
            slides_out.append(entry)

        req_count = constraints.get('total_slide_count')
        if req_count and req_count < len(slides_out):
            dropped = [s['from'][0] for s in slides_out[req_count:] if s.get('from')]
            slides_out = slides_out[:req_count]
            if dropped:
                omissions_out.append(f"Omitted starting pages {dropped} to match requested slide count ({req_count}); refine via --patch if needed.")
        elif req_count and req_count > len(slides_out):
            for extra_i in range(len(slides_out) + 1, req_count + 1):
                is_last = (extra_i == req_count)
                slides_out.append(dict(
                    role='conclusion' if is_last else 'content',
                    layout=body_layout,
                    title='Limitations & Conclusion' if is_last else f'Additional Evidence Slide {extra_i}',
                    claim='Refine via plan_patch.json with verified findings from source materials',
                    body=['[Replace via plan_patch.json using grounded source metrics]'],
                    seconds=45,
                    sources=[f'{primary_src_label} (refine exact page/section via plan_patch.json)'],
                    notes='Speaker notes placeholder: refine via plan_patch.json.',
                    changes=f'Added skeleton slide {extra_i} to satisfy requested total_slide_count={req_count}',
                    uncertainty='Skeleton slide pending content refinement via plan_patch.json.',
                ))
                slides_out[-1]['from'] = []
    else:
        req_count = constraints.get('total_slide_count') or constraints.get('min_slides') or 6
        req_count = max(1, int(req_count))
        study_title = (
            mat_data.get('title') or mat_data.get('paper_title') or mat_data.get('topic')
            or case.get('case_id') or intake_info.get('case_id') or 'Academic Presentation'
        )
        default_arc = [
            ('cover', str(study_title), 'State core research question and main verified takeaway'),
            ('motivation', 'Motivation & Research Gap', 'Quantify baseline limitation from source material'),
            ('method', 'Method & Experimental Design', 'Summarize protocol, parameters, and evaluation scope'),
            ('results', 'Main Results & Quantitative Evidence', 'Present primary quantitative findings with units and error bars'),
            ('comparison', 'Comparison & Sensitivity Analysis', 'Compare against baselines using native table or side-by-side figures'),
            ('conclusion', 'Limitations & Conclusion', 'State bounded takeaway, scope caveats, and next steps'),
        ]
        arc = []
        if req_count == 1:
            arc = [default_arc[0]]
        elif req_count <= len(default_arc):
            arc = default_arc[:req_count - 1] + [default_arc[-1]]
        else:
            arc = list(default_arc[:-1])
            for k_ex in range(len(default_arc), req_count):
                arc.append(('content', f'Supporting Evidence {k_ex - len(default_arc) + 2}', 'Present verified supporting evidence from source material'))
            arc.append(default_arc[-1])

        img_cursor = 0
        for idx_a, (s_role, s_title, s_claim) in enumerate(arc, 1):
            vis_list = []
            if s_role in ('results', 'method', 'comparison', 'content') and img_cursor < len(embeddable_imgs):
                im = embeddable_imgs[img_cursor]
                img_cursor += 1
                vis_list.append(dict(
                    file=im['path'],
                    caption=f"Fig. {img_cursor} · {im['name']} ({im['width']}x{im['height']} px; refine caption via plan_patch.json)",
                    source=f"{im['name']} / {primary_src_label}",
                ))
            use_lay = cover_layout if idx_a == 1 else (visual_layout if vis_list else body_layout)
            entry = dict(
                role='cover' if idx_a == 1 else s_role,
                layout=use_lay,
                title=s_title,
                claim=s_claim,
                body=[f'Grounded summary point for {s_title} (refine via plan_patch.json)'],
                seconds=45,
                sources=[f'{primary_src_label} (add exact page/section/figure via plan_patch.json)'],
                notes=f'Speaker notes for Slide {idx_a} ({s_title}): refine with verified metrics and transitions.',
                changes=f'Auto-generated skeleton slide {idx_a} targeting {tmpl_p.name} ({Path(use_lay).name})',
                uncertainty='Skeleton draft awaiting factual refinement via plan_patch.json.',
            )
            entry['from'] = []
            if vis_list:
                entry['visuals'] = vis_list
            slides_out.append(entry)

    # Allocate slide durations matching target budget when specified
    target_secs = constraints.get('duration_seconds')
    if target_secs and slides_out:
        base_s = max(10, int(target_secs) // len(slides_out))
        rem_s = int(target_secs) - base_s * len(slides_out)
        for idx_s, sl_e in enumerate(slides_out):
            sl_e['seconds'] = base_s + (1 if idx_s < rem_s else 0)

    plan = dict(
        case_id=case.get('case_id') or intake_info.get('case_id') or 'draft-deck',
        template=str(tmpl_p),
        materials=materials,
        count=len(slides_out),
        seconds=sum(s['seconds'] for s in slides_out),
        slides=slides_out,
        missing_materials=[],
        cannot_determine=[],
        execution_failures=[],
    )
    if starting_path and Path(starting_path).is_file():
        plan['starting'] = str(Path(starting_path).resolve())
    if omissions_out:
        plan['omissions'] = omissions_out
    if constraints.get('audience'):
        plan['audience'] = constraints['audience']
    deliv = contract.get('deliverable_filename') or intake_info.get('deliverable_filename')
    if deliv:
        plan['deliverable_filename'] = safe_rel_filename(deliv)
    if any(v is not None and v != {} for v in constraints.values()):
        plan['workorder_constraints'] = {k: v for k, v in constraints.items() if v is not None and v != {}}
    plan['discovered_assets'] = dict(
        embeddable_images=[im['path'] for im in embeddable_imgs],
        needs_conversion_images=needs_conv_imgs,
        source_documents=source_docs,
    )

    out_p = Path(out_plan)
    out_p.parent.mkdir(parents=True, exist_ok=True)
    dump(out_p, plan)
    summary_out = {
        'draft_plan': str(out_p),
        'slides': len(slides_out),
        'has_starting_deck': bool(plan.get('starting')),
        'deliverable_filename': plan.get('deliverable_filename', 'deck.pptx'),
        'requested_slide_count': constraints.get('total_slide_count'),
        'seconds': plan['seconds'],
        'embeddable_images': len(embeddable_imgs),
    }
    if not quiet:
        print(json.dumps(summary_out, ensure_ascii=False))
    return summary_out


def migrate_draft(starting_path, template_path, out_plan, casefile=None, input_dir=None):
    """Generate a starter plan.draft.json migrating all pages, tables, images & notes from starting.pptx into template."""
    intake_info = {}
    if input_dir:
        intake_info = discover_inputs(input_dir, inspect_decks=False)
        if not casefile and intake_info.get('case_file'):
            casefile = intake_info['case_file']
        if not starting_path and intake_info.get('starting_deck'):
            starting_path = intake_info['starting_deck']
        if not template_path and intake_info.get('target_template'):
            template_path = intake_info['target_template']
    elif casefile:
        try:
            intake_info = discover_inputs(casefile, inspect_decks=False)
        except Exception:
            intake_info = {}

    if not starting_path or not template_path:
        raise ValueError('migrate-draft requires starting deck and target template (pass positional args or --input-dir containing both)')
    return draft_plan(
        input_dir or (Path(casefile).parent if casefile else Path(starting_path).parent),
        out_plan,
        template_path=template_path,
        starting_path=starting_path,
        casefile=casefile,
        info=intake_info,
        quiet=False,
    )


BOOL_FLAGS = {'render'}


def _parse_flags(args):
    pos, opts = [], {}
    i = 0
    while i < len(args):
        if args[i].startswith('--'):
            key = args[i][2:]
            if key in BOOL_FLAGS:
                opts[key] = True
                i += 1
            elif i + 1 < len(args):
                opts[key] = args[i + 1]
                i += 2
            else:
                opts[key] = True
                i += 1
        else:
            pos.append(args[i])
            i += 1
    return pos, opts


if __name__ == '__main__':
    usage = (
        'probe INPUT_DIR WORK_DIR | '
        'intake INPUT_DIR OUT_JSON | '
        'inspect TEMPLATE REPORT | '
        'build DECK_SPEC OUT [--patch PATCH] [--name FILE] [--case CASE] | render OUT | '
        'finalize CASE OUT [--patch PATCH] [--render]'
    )
    if len(sys.argv) < 2:
        sys.exit(usage)
    mode, rest = sys.argv[1], sys.argv[2:]
    pos, opts = _parse_flags(rest)
    if mode == 'probe' and len(pos) >= 2:
        import probe as _probe_mod
        sys.exit(_probe_mod.main([pos[0], pos[1]]))
    elif mode == 'intake' and len(pos) >= 2:
        intake(pos[0], pos[1], draft_plan_path=None)
    elif mode == 'draft-plan':
        sys.exit('v5 policy: dummy draft-plan is disabled. Run `python3 -B probe.py INPUT_DIR WORK_DIR`, read paper_digest.md, and author a real deck_spec.json.')
    elif mode == 'inspect' and len(pos) >= 2:
        dump(pos[1], inspect(pkg(pos[0])))
    elif mode == 'build' and len(pos) >= 2:
        build(pos[0], pos[1], name=opts.get('name'), casefile=opts.get('case'), patchfile=opts.get('patch'))
    elif mode == 'render' and len(pos) >= 1:
        render(pos[0])
    elif mode == 'finalize' and len(pos) >= 2:
        finalize(pos[0], pos[1], patchfile=opts.get('patch'), do_render=bool(opts.get('render')))
    else:
        sys.exit(usage)
