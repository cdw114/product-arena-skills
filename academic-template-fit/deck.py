"""Inspect, recompose, finalize and audit academic OOXML presentations. Python >= 3.9 stdlib only."""
import sys, os, copy, uuid, json, re, math, hashlib, zipfile, zlib, posixpath as pp, shutil, subprocess, tempfile, fnmatch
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
REFUSAL_STATUS_PRIORITY = (
    'refused', 'cannot_deliver', 'blocked', 'unreadable',
    'rejected', 'aborted', 'failed', 'error', 'cannot_determine', 'partial',
)
SUCCESS_STATUS_TOKENS = frozenset({
    'ok', 'pass', 'passed', 'completed', 'complete',
    'success', 'succeeded', 'ready', 'delivered',
})
FINALIZE_BUILTIN_KEYS = frozenset({
    'case_id', 'status', 'status_reason', 'deck_title', 'slide_count',
    'editable_source', 'export_artifact', 'content_map', 'compliance_checks',
    'exceptions', 'plan', 'claim_source_map', 'time_allocation', 'change_records',
    'template_inheritance', 'deck_path', 'deliverable_pptx', 'pptx_path',
    'presentation_path', 'presentation', 'output_pptx', 'slide_deck', 'pdf_path',
    'rendered_pdf', 'pdf_export', 'evidence_map_path', 'evidence_path',
    'evidence_map', 'page_evidence_map', 'template_mapping_path',
    'comparison_path', 'comparison', 'speaker_notes', 'speaker_notes_path',
    'replay_path', 'render_log_path', 'render_record', 'render_and_version_record',
    'pages', 'slides', 'sources', 'uncertainty', 'limitations',
    'missing_materials', 'cannot_determine', 'execution_failures',
    'issue_classification', 'warnings', 'errors', 'changes', 'change_log',
    'omissions', 'summary', 'deliverables', 'artifacts', 'preview_images',
    'previews', 'deck_sha256', 'template_fidelity', 'render_status',
})


def resolve_refusal_status(status_enum, default='refused'):
    """Pick a contract-compliant refusal status from an arbitrary status_enum."""
    if not status_enum:
        return default
    if default in status_enum:
        return default
    low_map = {str(s).lower(): str(s) for s in status_enum}
    for cand in REFUSAL_STATUS_PRIORITY:
        if cand in low_map:
            return low_map[cand]
    # General fallback: first non-success status declared by the contract
    for s in status_enum:
        if str(s).lower() not in SUCCESS_STATUS_TOKENS:
            return str(s)
    return str(status_enum[0])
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


def write_utf8_lf(path, text):
    """Write UTF-8 text with LF newlines cleanly on Python >= 3.9 (no Path.write_text(newline=...) 3.10+ dependency)."""
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    with p.open('w', encoding='utf-8', newline='\n') as fh:
        fh.write(text)


def dump(path, data):
    write_utf8_lf(path, json.dumps(data, ensure_ascii=False, indent=2) + '\n')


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


def resolve_effective_contract(casefile, case_data=None, intake_info=None):
    """Single authoritative contract resolver shared by probe.py, deck.py, and verify.py.
    Priority: case.json output_contract > slide-workorder.json output_contract > inferred defaults.
    """
    c_obj = dict(case_data) if isinstance(case_data, dict) else {}
    if not c_obj and casefile and Path(casefile).is_file():
        try:
            loaded = read(casefile)
            if isinstance(loaded, dict):
                c_obj = dict(loaded)
        except Exception:
            c_obj = {}

    disc = intake_info if isinstance(intake_info, dict) else None
    if disc is None and casefile and Path(casefile).is_file():
        try:
            disc = discover_inputs(casefile, inspect_decks=False)
        except Exception:
            disc = {}

    if not c_obj.get('output_contract') and isinstance(disc, dict):
        disc_oc = disc.get('output_contract')
        if isinstance(disc_oc, dict) and (
            disc_oc.get('required_keys') or disc_oc.get('properties') or disc_oc.get('allowed_keys') is not None
            or disc_oc.get('status_enum') or disc_oc.get('expected_files') or disc_oc.get('free_text')
        ):
            eff = dict(disc_oc)
            if not eff.get('deliverable_filename'):
                eff['deliverable_filename'] = parse_contract(c_obj).get('deliverable_filename') or disc.get('deliverable_filename')
            return eff

    eff = parse_contract(c_obj)
    if not eff.get('deliverable_filename') and isinstance(disc, dict) and disc.get('deliverable_filename'):
        eff['deliverable_filename'] = disc['deliverable_filename']
    return eff


def safe_rel_filename(name, default='deck.pptx'):
    raw = str(name or '').strip() or default
    raw = raw.replace('\\', '/').lstrip('/')
    parts = [p for p in raw.split('/') if p and p not in ('.', '..')]
    clean = '/'.join(parts) if parts else default
    if not clean.lower().endswith('.pptx'):
        clean += '.pptx'
    return clean


_WIN_ABS_PATH_RE = re.compile(r'[A-Za-z]:[\\/](?:[^\\/\s"\'`<>|]+[\\/])*([^\\/\s"\'`<>|]+)')
_POSIX_HOST_PATH_RE = re.compile(
    r'/(?:tmp|var|private|Users|home|root|mnt|opt|app|input|skills|srv|run)(?:/[^/\s"\'`<>|]+)+/([^/\s"\'`<>|]+)'
)


def sanitize_public_path(val, anchor_dirs=()):
    """Convert any absolute host path into a clean workspace-relative path (no '..') or basename."""
    if not isinstance(val, str):
        return val
    s = val.strip()
    if not s or s == '__builtin__' or s.startswith(('http://', 'https://', 'ppt/', '_rels/', '[Content_Types]')):
        return val
    s_norm = s.replace('\\', '/')
    is_win_abs = bool(re.match(r'^[A-Za-z]:/', s_norm)) or s_norm.startswith('//')
    is_posix_abs = s_norm.startswith('/') and not s_norm.startswith('/ppt/')
    if is_win_abs or is_posix_abs or Path(s).is_absolute():
        p_obj = Path(s)
        try:
            p_res = p_obj.resolve()
        except Exception:
            p_res = p_obj
        for ad in (anchor_dirs or ()):
            if not ad:
                continue
            try:
                ad_res = Path(ad).resolve()
                rel = str(p_res.relative_to(ad_res)).replace('\\', '/')
                if rel and rel != '.' and not rel.startswith('..'):
                    return rel
            except Exception:
                continue
        parts = [pt for pt in s_norm.split('/') if pt]
        if len(parts) >= 2 and parts[-2].lower() in ('assets', 'artifacts', 'reports', 'sources'):
            return f'{parts[-2]}/{parts[-1]}'
        if len(parts) >= 3 and parts[-3].lower() == 'assets':
            return f'assets/{parts[-2]}/{parts[-1]}'
        return parts[-1] if parts else s
    return scrub_public_text(val, anchor_dirs=anchor_dirs)


def scrub_public_text(s, anchor_dirs=()):
    """Scrub any embedded host directory roots from arbitrary display/error/log text."""
    if not isinstance(s, str) or not s:
        return s
    out_s = s
    for ad in (anchor_dirs or ()):
        if not ad:
            continue
        try:
            ad_res = str(Path(ad).resolve())
        except Exception:
            ad_res = str(ad)
        for variant in (ad_res, ad_res.replace('\\', '/'), ad_res.replace('/', '\\')):
            if variant and len(variant) > 3 and variant in out_s:
                out_s = out_s.replace(variant + '/', '').replace(variant + '\\', '').replace(variant, '.')
    out_s = _WIN_ABS_PATH_RE.sub(r'\1', out_s)
    out_s = _POSIX_HOST_PATH_RE.sub(r'\1', out_s)
    return out_s


def scrub_public_obj(obj, anchor_dirs=()):
    """Recursively sanitize dicts/lists/strings before writing delivered JSON artifacts so zero host paths leak."""
    if isinstance(obj, dict):
        cleaned = {}
        for k, v in obj.items():
            ck = scrub_public_text(k, anchor_dirs=anchor_dirs) if isinstance(k, str) else k
            if isinstance(v, str) and k in (
                'template', 'template_path', 'starting', 'source_starting_deck', 'target_template',
                'patch_applied', 'file', 'pdf_path', 'pages_txt', 'paper_digest', 'source_digest', 'tables_json',
            ):
                cleaned[ck] = sanitize_public_path(v, anchor_dirs=anchor_dirs)
            else:
                cleaned[ck] = scrub_public_obj(v, anchor_dirs=anchor_dirs)
        return cleaned
    if isinstance(obj, list):
        return [scrub_public_obj(it, anchor_dirs=anchor_dirs) for it in obj]
    if isinstance(obj, str):
        s_str = obj.strip()
        if (
            (re.match(r'^[A-Za-z]:[\\/][^\s]+$', s_str) or (s_str.startswith('/') and not s_str.startswith(('/ppt/', 'http')) and ' ' not in s_str))
        ):
            return sanitize_public_path(s_str, anchor_dirs=anchor_dirs)
        return scrub_public_text(obj, anchor_dirs=anchor_dirs)
    return obj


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
    min_slides = _find_first_val(priority_objs, ('slide_count_min', 'min_slides', 'slides_min', 'min_pages'), pred=lambda v: isinstance(v, int) and not isinstance(v, bool) and v > 0)
    max_slides = _find_first_val(priority_objs, ('slide_count_max', 'max_slides', 'slides_max', 'max_pages'), pred=lambda v: isinstance(v, int) and not isinstance(v, bool) and v > 0)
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
    source_paper = _find_first_val(
        priority_objs,
        ('source_paper', 'primary_paper', 'main_paper', 'paper_pdf', 'article_pdf'),
        pred=lambda v: isinstance(v, str) and v.strip(),
    )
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

    preserve_terms = _find_first_val(priority_objs, ('preserve_terms', 'locked_terms', 'key_terms'), pred=lambda v: isinstance(v, list))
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
            source_paper=source_paper,
            preserve_terms=preserve_terms,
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


def intake(input_root, out_json):
    """CLI handler: discover runtime inputs & constraints and write intake.json."""
    info = discover_inputs(input_root, inspect_decks=True)
    out_p = Path(out_json)
    out_p.parent.mkdir(parents=True, exist_ok=True)
    dump(out_p, info)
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
        def _safe_s(v):
            try:
                return int(round(float(v))) if v is not None and not isinstance(v, bool) else 0
            except (TypeError, ValueError):
                return 0
        merged['seconds'] = sum(_safe_s(s.get('seconds', 0)) for s in slides_list if isinstance(s, dict))
    return merged


def _classify_issues(ev, r, replay, has_pdf, pdf_required_by_contract, real_render_error, extra_exec_failures=None):
    """Explicitly separate missing_materials, cannot_determine, and execution_failures per official rubric."""
    missing_materials = []
    cannot_determine = []
    execution_failures = []
    trivial_none = {'none', 'n/a', 'na', '无', '暂无', 'nil', '-'}

    def _add(bucket, item):
        txt = str(item or '').strip()
        if txt and txt.casefold() not in trivial_none and txt not in bucket:
            bucket.append(txt)

    def _is_optional_env_limitation(item):
        low = str(item or '').strip().lower()
        if not low:
            return False
        hard_fail_cues = (
            'primary data', 'data extraction', 'corrupt', 'encrypted', 'template_fidelity',
            'missing_required_pdf', 'render_error', '主数据', '主文提取失败', '无法解析',
        )
        if any(c in low for c in hard_fail_cues):
            return False
        opt_env_cues = (
            'renderer_unavailable', 'pdf_export_unavailable', 'libreoffice', 'soffice',
            'visual_layout_unverified', 'no image viewer', 'no vision tool', 'without vision',
            'text-only', '无图像查看工具', '没有图像查看', '无视觉读图', '无看图工具',
            '纯文本环境', '视觉读图工具不可用', '无法直接查看png', '无法肉眼核对',
        )
        return any(c in low for c in opt_env_cues)

    # 1. Explicit agent-provided disclosures from plan/replay (and optional finalize patch)
    if isinstance(replay, dict):
        for item in (replay.get('missing_materials') or []):
            _add(missing_materials, item)
        for item in (replay.get('cannot_determine') or []):
            _add(cannot_determine, item)
        for item in (replay.get('execution_failures') or []):
            _add(cannot_determine if _is_optional_env_limitation(item) else execution_failures, item)
    for item in (extra_exec_failures or []):
        _add(cannot_determine if _is_optional_env_limitation(item) else execution_failures, item)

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

    # 4. Classify template fidelity, source extract completeness, & render/export outcomes
    tf = ev.get('template_fidelity') or {}
    if tf.get('builtin_academic_template'):
        _add(missing_materials, 'No external template .pptx/.potx supplied; built-in clean 16:9 academic template applied.')
    if ev.get('source_extract_status') == 'partial' and not ev.get('has_readable_alt_source'):
        p_reason = ev.get('source_partial_reason') or 'low_text_possibly_scanned_pdf'
        _add(
            cannot_determine,
            f'source_text_insufficient ({p_reason}): primary PDF had insufficient extractable text and no readable alternative text source was supplied',
        )
    if tf.get('ok') is False:
        _add(execution_failures, 'template_fidelity_failed: master/layout/theme SHA-256 mismatch or broken chain')
    if pdf_required_by_contract:
        _add(execution_failures, 'missing_required_pdf_deliverable: contract expected PDF not produced')
    if real_render_error and r:
        for iss in r.get('issues', []):
            _add(execution_failures, f'render_error: {iss}')
    elif r is not None and not has_pdf:
        _add(
            cannot_determine,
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


def _non_ph_decor_boxes(root, W_pt, H_pt):
    """Collect bounding boxes (pt) of real non-placeholder visual elements (logos, badges, sidebars)
    excluding full-width background strips/banners (>85% canvas width) or tiny hairlines."""
    boxes = []
    sp_tree = root.find('p:cSld/p:spTree', NS)
    if sp_tree is None:
        return boxes
    for ch in sp_tree:
        local = ch.tag.split('}')[-1]
        if local not in ('sp', 'pic', 'grpSp', 'graphicFrame'):
            continue
        if ch.find('.//p:ph', NS) is not None:
            continue
        b = _xfrm_box(ch)
        if not b or b[2] < 8.0 or b[3] < 8.0:
            continue
        # Ignore full-width top bars / full-canvas background rects
        if b[2] >= W_pt * 0.85:
            continue
        if b[2] * b[3] >= W_pt * H_pt * 0.60:
            continue
        boxes.append(b)
    return boxes


def inspect(z):
    size = X.fromstring(z[P]).find('p:sldSz', NS)
    data = dict(size_pt=[float(size.get(k)) / 12700 for k in ['cx', 'cy']], layouts=[], themes={}, masters={}, slides=[])
    W_pt, H_pt = data['size_pt'][0], data['size_pt'][1]
    for master in related(z, P, 'slideMaster'):
        mroot = X.fromstring(z[master])
        master_decor = _non_ph_decor_boxes(mroot, W_pt, H_pt)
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
            lay_decor = master_decor + _non_ph_decor_boxes(l, W_pt, H_pt)
            ph = phs(z, path, master_slots=slots)
            for s in ph:
                if not s['box']:
                    s['box'] = next(
                        (m['box'] for m in slots if m['idx'] == s['idx'] and m['box']),
                        next((m['box'] for m in slots if family(m['type']) == family(s['type']) and m['box']), None),
                    )
                if s['box'] and family(s['type']) == 'title':
                    sx, sy, sw, sh = s['box']
                    right_obs = [
                        db[0] for db in lay_decor
                        if db[0] >= sx + sw - 12.0
                        and db[1] < sy + sh + 12.0
                        and (db[1] + db[3]) > sy - 8.0
                    ]
                    s['right_obstacle_x'] = round(min(right_obs), 2) if right_obs else None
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
                type=l.get('type', 'custom'), is_dark=ltheme['is_dark'], bg1=ltheme['bg1'],
                slots=ph, decor_boxes=lay_decor,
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


def next_shape_id(t):
    """Allocate a strictly unique per-slide p:cNvPr/@id across all shapes, pictures, tables, and groups."""
    used = {
        int(e.get('id', '0'))
        for e in t.iter()
        if e.tag.endswith('}cNvPr') and str(e.get('id', '')).isdigit()
    }
    n = max(used, default=1) + 1
    while n in used:
        n += 1
    return n


def nvshape(t, kind, name, slot=None):
    sid = next_shape_id(t)
    obj = sub(t, 'p:' + kind)
    cap = kind[0].upper() + kind[1:]
    nv = sub(obj, 'p:nv' + cap + 'Pr')
    sub(nv, 'p:cNvPr', id=sid, name=name)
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

_GENERIC_TITLES = {
    'introduction', 'background', 'related work', 'method', 'methodology', 'methods',
    'approach', 'model', 'experiments', 'experiment', 'results', 'evaluation',
    'discussion', 'conclusion', 'conclusions', 'summary', 'abstract', 'overview',
    '引言', '背景', '相关工作', '方法', '模型', '实验', '结果', '讨论', '结论', '总结', '摘要', '概述',
}
_REF_FIG_SCAN = re.compile(
    r'(?:(?<![A-Za-z])((?:Extended\s+Data\s+|Supplementary(?:\s+Information)?\s+|Supporting\s+Information\s+|Supp\.?\s+|SI\s+|Appendix\s+|S(?=(?:Fig))))?(?:Fig(?:ure)?s?\.?)'
    r'|(?<![代列图发表报仪课量评外地浅深试企意蓝草视构拼版绘制插])((?:扩展(?:数据)?|补充(?:材料)?|附)\s*)?(?:[主原]?图))'
    r'\s*([A-Za-z]?\d+)(?:[a-z](?![A-Za-z0-9]))?',
    re.IGNORECASE,
)
_REF_TAB_SCAN = re.compile(
    r'(?:(?<![A-Za-z])((?:Extended\s+Data\s+|Supplementary(?:\s+Information)?\s+|Supporting\s+Information\s+|Supp\.?\s+|SI\s+|Appendix\s+|S(?=(?:Tab))))?(?:Tables?|Tabs?\.?)'
    r'|(?<![代列图发表报仪课量评外地浅深试企意蓝草视构拼版绘制插])((?:扩展(?:数据)?|补充(?:材料)?|附)\s*)?(?:[主原]?表))'
    r'\s*([A-Za-z]?\d+)(?:[a-z](?![A-Za-z0-9]))?',
    re.IGNORECASE,
)
_REF_RANGE_SCAN = re.compile(
    r'(?<![A-Za-z])((?:Extended\s+Data\s+|Supplementary(?:\s+Information)?\s+|Supporting\s+Information\s+|Supp\.?\s+|SI\s+|Appendix\s+|S(?=(?:Fig|Tab))|(?:扩展(?:数据)?|补充(?:材料)?|附)\s*)?)?(?:Fig(?:ure)?s?\.?|Tables?|Tabs?\.?|[主原]?图|[主原]?表)\s*(\d+)\s*(?:[-–~]|and|&|,|、|及|与|至)\s*(\d+)\b',
    re.IGNORECASE,
)
_CJK_REF_ALLOWED_PREV = frozenset('见如由在从据按依与和及或至到为即的看照将把对参照比读引详第中于入内含属')


def _iter_ref_matches(rx, text):
    """Yield (match, prefix_str, num_str) skipping Chinese compound words ending in 表/图 (e.g. 代表 2, 列表 3, 图表 2)."""
    for m in rx.finditer(text):
        full_s = m.group(0)
        pref_s = (m.group(1) or m.group(2) or '').strip()
        is_cjk_kw = ('图' in full_s or '表' in full_s) and not re.search(r'(?:fig|tab)', full_s, re.IGNORECASE)
        if is_cjk_kw and not pref_s and m.start() > 0:
            prev_ch = text[m.start() - 1]
            if '\u4e00' <= prev_ch <= '\u9fff' and prev_ch not in _CJK_REF_ALLOWED_PREV:
                continue
        num_s = m.group(3)
        yield m, pref_s, num_s


def _build_builtin_academic_template_pkg():
    """Synthesize a clean, PowerPoint/LibreOffice-native 16:9 academic OOXML template (zero repair dialogs)."""
    try:
        from visual_components import detect_container_fonts as _det_fonts
        _bi_lat, _bi_ea, _ = _det_fonts()
    except Exception:
        _bi_lat, _bi_ea = ('DejaVu Sans', 'Noto Sans CJK SC')

    try:
        from pptx import Presentation as _PptxPres
        from pptx.util import Inches as _Inches
        prs = _PptxPres()
        prs.slide_width = _Inches(13.333333)
        prs.slide_height = _Inches(7.5)
        buf = BytesIO()
        prs.save(buf)
        buf.seek(0)
        with zipfile.ZipFile(buf, 'r') as zf:
            z_out = {n: zf.read(n) for n in zf.namelist() if not n.endswith('/')}
        # Apply crisp Academic Navy/Teal theme colors + container-installed Latin/CJK fonts onto theme1.xml
        if 'ppt/theme/theme1.xml' in z_out:
            t_root = X.fromstring(z_out['ppt/theme/theme1.xml'])
            clr_map = {
                'dk1': '1E293B', 'lt1': 'FFFFFF', 'dk2': '0F2B5B', 'lt2': 'F1F5F9',
                'accent1': '1D4ED8', 'accent2': '0D9488', 'accent3': 'D97706',
                'accent4': '7C3AED', 'accent5': 'DC2626', 'accent6': '0284C7',
            }
            cs = t_root.find('.//a:clrScheme', NS)
            if cs is not None:
                for ck, hexv in clr_map.items():
                    el = cs.find(f'a:{ck}', NS)
                    if el is not None:
                        el.clear()
                        sub(el, 'a:srgbClr', val=hexv)
            fs = t_root.find('.//a:fontScheme', NS)
            if fs is not None:
                for blk in ('majorFont', 'minorFont'):
                    fn_el = fs.find(f'a:{blk}', NS)
                    if fn_el is not None:
                        lat_el = fn_el.find('a:latin', NS)
                        ea_el = fn_el.find('a:ea', NS)
                        if lat_el is not None:
                            lat_el.set('typeface', _bi_lat)
                        if ea_el is not None:
                            ea_el.set('typeface', _bi_ea)
            z_out['ppt/theme/theme1.xml'] = xml(t_root)
        return z_out
    except Exception:
        pass
    p_ns = NS['p']
    a_ns = NS['a']
    r_ns = NS['r']
    b_ns = NS['b']
    c_ns = NS['c']

    theme_xml = (
        f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        f'<a:theme xmlns:a="{a_ns}" name="AcademicClean16x9">'
        f'<a:themeElements>'
        f'<a:clrScheme name="AcademicNavy">'
        f'<a:dk1><a:srgbClr val="1E293B"/></a:dk1><a:lt1><a:srgbClr val="FFFFFF"/></a:lt1>'
        f'<a:dk2><a:srgbClr val="0F2B5B"/></a:dk2><a:lt2><a:srgbClr val="F1F5F9"/></a:lt2>'
        f'<a:accent1><a:srgbClr val="1D4ED8"/></a:accent1><a:accent2><a:srgbClr val="0D9488"/></a:accent2>'
        f'<a:accent3><a:srgbClr val="D97706"/></a:accent3><a:accent4><a:srgbClr val="7C3AED"/></a:accent4>'
        f'<a:accent5><a:srgbClr val="DC2626"/></a:accent5><a:accent6><a:srgbClr val="0284C7"/></a:accent6>'
        f'<a:hlink><a:srgbClr val="1D4ED8"/></a:hlink><a:folHlink><a:srgbClr val="6D28D9"/></a:folHlink>'
        f'</a:clrScheme>'
        f'<a:fontScheme name="AcademicSans">'
        f'<a:majorFont><a:latin typeface="{_bi_lat}"/><a:ea typeface="{_bi_ea}"/><a:cs typeface=""/></a:majorFont>'
        f'<a:minorFont><a:latin typeface="{_bi_lat}"/><a:ea typeface="{_bi_ea}"/><a:cs typeface=""/></a:minorFont>'
        f'</a:fontScheme>'
        f'<a:fmtScheme name="AcademicFmt">'
        f'<a:fillStyleLst><a:solidFill><a:schemeClr val="phClr"/></a:solidFill><a:solidFill><a:schemeClr val="phClr"/></a:solidFill><a:solidFill><a:schemeClr val="phClr"/></a:solidFill></a:fillStyleLst>'
        f'<a:lnStyleLst><a:ln w="9525"><a:solidFill><a:schemeClr val="phClr"/></a:solidFill></a:ln><a:ln w="19050"><a:solidFill><a:schemeClr val="phClr"/></a:solidFill></a:ln><a:ln w="28575"><a:solidFill><a:schemeClr val="phClr"/></a:solidFill></a:ln></a:lnStyleLst>'
        f'<a:effectStyleLst><a:effectStyle><a:effectLst/></a:effectStyle><a:effectStyle><a:effectLst/></a:effectStyle><a:effectStyle><a:effectLst/></a:effectStyle></a:effectStyleLst>'
        f'<a:bgFillStyleLst><a:solidFill><a:schemeClr val="phClr"/></a:solidFill><a:solidFill><a:schemeClr val="phClr"/></a:solidFill><a:solidFill><a:schemeClr val="phClr"/></a:solidFill></a:bgFillStyleLst>'
        f'</a:fmtScheme>'
        f'</a:themeElements></a:theme>'
    ).encode('utf-8')

    def _ph_sp(sid, name, ptype, idx, x, y, cx, cy):
        return (
            f'<p:sp><p:nvSpPr><p:cNvPr id="{sid}" name="{name}"/><p:cNvSpPr><a:spLocks noGrp="1"/></p:cNvSpPr>'
            f'<p:nvPr><p:ph type="{ptype}" idx="{idx}"/></p:nvPr></p:nvSpPr>'
            f'<p:spPr><a:xfrm><a:off x="{x}" y="{y}"/><a:ext cx="{cx}" cy="{cy}"/></a:xfrm>'
            f'<a:prstGeom prst="rect"><a:avLst/></a:prstGeom></p:spPr>'
            f'<p:txBody><a:bodyPr/><a:lstStyle/><a:p><a:endParaRPr lang="en-US"/></a:p></p:txBody></p:sp>'
        )

    def _layout_xml(ltype, lname, shapes_xml):
        return (
            f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            f'<p:sldLayout xmlns:a="{a_ns}" xmlns:r="{r_ns}" xmlns:p="{p_ns}" type="{ltype}" preserve="1">'
            f'<p:cSld name="{lname}"><p:spTree>'
            f'<p:nvGrpSpPr><p:cNvPr id="1" name=""/><p:cNvGrpSpPr/><p:nvPr/></p:nvGrpSpPr>'
            f'<p:grpSpPr><a:xfrm><a:off x="0" y="0"/><a:ext cx="0" cy="0"/><a:chOff x="0" y="0"/><a:chExt cx="0" cy="0"/></a:xfrm></p:grpSpPr>'
            f'{shapes_xml}</p:spTree></p:cSld><p:clrMapOvr><a:masterClrMapping/></p:clrMapOvr></p:sldLayout>'
        ).encode('utf-8')

    l1 = _layout_xml('title', 'Title Slide',
        _ph_sp(2, 'Title 1', 'ctrTitle', 0, 508000, 1400000, 11176000, 1600000) +
        _ph_sp(3, 'Subtitle 2', 'subTitle', 1, 508000, 3200000, 11176000, 1100000))
    l2 = _layout_xml('obj', 'Title and Content',
        _ph_sp(2, 'Title 1', 'title', 0, 508000, 260000, 11176000, 720000) +
        _ph_sp(3, 'Content 2', 'body', 1, 508000, 1120000, 11176000, 4800000) +
        _ph_sp(4, 'Slide Number 3', 'sldNum', 12, 10800000, 6420000, 880000, 260000))
    l3 = _layout_xml('blank', 'Blank', '')

    l_rels = (
        f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        f'<Relationships xmlns="{b_ns}">'
        f'<Relationship Id="rId1" Type="{r_ns}/slideMaster" Target="../slideMasters/slideMaster1.xml"/>'
        f'</Relationships>'
    ).encode('utf-8')

    master_xml = (
        f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        f'<p:sldMaster xmlns:a="{a_ns}" xmlns:r="{r_ns}" xmlns:p="{p_ns}">'
        f'<p:cSld><p:bg><p:bgRef idx="1001"><a:schemeClr val="bg1"/></p:bgRef></p:bg><p:spTree>'
        f'<p:nvGrpSpPr><p:cNvPr id="1" name=""/><p:cNvGrpSpPr/><p:nvPr/></p:nvGrpSpPr>'
        f'<p:grpSpPr><a:xfrm><a:off x="0" y="0"/><a:ext cx="0" cy="0"/><a:chOff x="0" y="0"/><a:chExt cx="0" cy="0"/></a:xfrm></p:grpSpPr>'
        f'<p:sp><p:nvSpPr><p:cNvPr id="2" name="TopAccentBar"/><p:cNvSpPr/><p:nvPr/></p:nvSpPr>'
        f'<p:spPr><a:xfrm><a:off x="0" y="0"/><a:ext cx="12192000" cy="76200"/></a:xfrm>'
        f'<a:prstGeom prst="rect"><a:avLst/></a:prstGeom><a:solidFill><a:srgbClr val="0F2B5B"/></a:solidFill><a:ln><a:noFill/></a:ln></p:spPr></p:sp>'
        f'</p:spTree></p:cSld>'
        f'<p:clrMap bg1="lt1" tx1="dk1" bg2="lt2" tx2="dk2" accent1="accent1" accent2="accent2" accent3="accent3" accent4="accent4" accent5="accent5" accent6="accent6" hlink="hlink" folHlink="folHlink"/>'
        f'<p:sldLayoutIdLst>'
        f'<p:sldLayoutId id="2147483649" r:id="rId1"/>'
        f'<p:sldLayoutId id="2147483650" r:id="rId2"/>'
        f'<p:sldLayoutId id="2147483651" r:id="rId3"/>'
        f'</p:sldLayoutIdLst>'
        f'<p:txStyles><p:titleStyle/><p:bodyStyle/><p:otherStyle/></p:txStyles>'
        f'</p:sldMaster>'
    ).encode('utf-8')

    master_rels = (
        f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        f'<Relationships xmlns="{b_ns}">'
        f'<Relationship Id="rId1" Type="{r_ns}/slideLayout" Target="../slideLayouts/slideLayout1.xml"/>'
        f'<Relationship Id="rId2" Type="{r_ns}/slideLayout" Target="../slideLayouts/slideLayout2.xml"/>'
        f'<Relationship Id="rId3" Type="{r_ns}/slideLayout" Target="../slideLayouts/slideLayout3.xml"/>'
        f'<Relationship Id="rId4" Type="{r_ns}/theme" Target="../theme/theme1.xml"/>'
        f'</Relationships>'
    ).encode('utf-8')

    pres_xml = (
        f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        f'<p:presentation xmlns:a="{a_ns}" xmlns:r="{r_ns}" xmlns:p="{p_ns}">'
        f'<p:sldMasterIdLst><p:sldMasterId id="2147483648" r:id="rId1"/></p:sldMasterIdLst>'
        f'<p:sldIdLst/>'
        f'<p:sldSz cx="12192000" cy="6858000" type="screen16x9"/>'
        f'<p:notesSz cx="6858000" cy="9144000"/>'
        f'</p:presentation>'
    ).encode('utf-8')

    pres_rels = (
        f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        f'<Relationships xmlns="{b_ns}">'
        f'<Relationship Id="rId1" Type="{r_ns}/slideMaster" Target="slideMasters/slideMaster1.xml"/>'
        f'</Relationships>'
    ).encode('utf-8')

    root_rels = (
        f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        f'<Relationships xmlns="{b_ns}">'
        f'<Relationship Id="rId1" Type="{r_ns}/officeDocument" Target="ppt/presentation.xml"/>'
        f'</Relationships>'
    ).encode('utf-8')

    ct_xml = (
        f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        f'<Types xmlns="{c_ns}">'
        f'<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        f'<Default Extension="xml" ContentType="application/xml"/>'
        f'<Default Extension="png" ContentType="image/png"/>'
        f'<Default Extension="jpg" ContentType="image/jpeg"/>'
        f'<Override PartName="/ppt/presentation.xml" ContentType="application/vnd.openxmlformats-officedocument.presentationml.presentation.main+xml"/>'
        f'<Override PartName="/ppt/slideMasters/slideMaster1.xml" ContentType="application/vnd.openxmlformats-officedocument.presentationml.slideMaster+xml"/>'
        f'<Override PartName="/ppt/slideLayouts/slideLayout1.xml" ContentType="application/vnd.openxmlformats-officedocument.presentationml.slideLayout+xml"/>'
        f'<Override PartName="/ppt/slideLayouts/slideLayout2.xml" ContentType="application/vnd.openxmlformats-officedocument.presentationml.slideLayout+xml"/>'
        f'<Override PartName="/ppt/slideLayouts/slideLayout3.xml" ContentType="application/vnd.openxmlformats-officedocument.presentationml.slideLayout+xml"/>'
        f'<Override PartName="/ppt/theme/theme1.xml" ContentType="application/vnd.openxmlformats-officedocument.theme+xml"/>'
        f'</Types>'
    ).encode('utf-8')

    return {
        CT: ct_xml,
        '_rels/.rels': root_rels,
        P: pres_xml,
        relpath(P): pres_rels,
        'ppt/slideMasters/slideMaster1.xml': master_xml,
        'ppt/slideMasters/_rels/slideMaster1.xml.rels': master_rels,
        'ppt/slideLayouts/slideLayout1.xml': l1,
        'ppt/slideLayouts/_rels/slideLayout1.xml.rels': l_rels,
        'ppt/slideLayouts/slideLayout2.xml': l2,
        'ppt/slideLayouts/_rels/slideLayout2.xml.rels': l_rels,
        'ppt/slideLayouts/slideLayout3.xml': l3,
        'ppt/slideLayouts/_rels/slideLayout3.xml.rels': l_rels,
        'ppt/theme/theme1.xml': theme_xml,
    }


def _compile_notes_structured(s, is_zh=True):
    """Compile optional notes_structured dict into rich spoken presenter coaching text."""
    ns = s.get('notes_structured')
    if not isinstance(ns, dict):
        return ''
    parts = []
    tr = ns.get('transition') or ns.get('opening_transition')
    em = ns.get('emphasis') or ns.get('key_emphasis')
    cv = ns.get('caveats') or ns.get('conditions_and_caveats')
    qa = ns.get('qa_backup') or ns.get('qa')
    if tr:
        parts.append(f"{'[过渡] ' if is_zh else '[Transition] '}{str(tr).strip()}")
    if em:
        if isinstance(em, list):
            parts.append(('[强调要点] ' if is_zh else '[Key Emphasis] ') + '；'.join(str(x).strip() for x in em if str(x).strip()))
        else:
            parts.append(f"{'[强调要点] ' if is_zh else '[Key Emphasis] '}{str(em).strip()}")
    if cv:
        parts.append(f"{'[条件与局限] ' if is_zh else '[Conditions & Caveats] '}{str(cv).strip()}")
    if qa:
        parts.append(f"{'[问答备答] ' if is_zh else '[Q&A Backup] '}{str(qa).strip()}")
    return '\n'.join(parts)


def _tokenize_overlap(txt):
    low = re.sub(r'\s+', ' ', str(txt or '').lower())
    latin = [
        w for w in (
            tok.rstrip('._-')
            for tok in re.findall(r'[a-z0-9][a-z0-9._%-]*', low)
        )
        if len(w) >= 3
    ]
    cjk = re.findall(r'[\u4e00-\u9fff]', low)
    bigrams = [cjk[i] + cjk[i + 1] for i in range(len(cjk) - 1)]
    return latin + bigrams


def _slide_visible_text_for_audit(s):
    parts = [str(s.get('title') or ''), str(s.get('subtitle') or ''), str(s.get('claim') or ''), str(s.get('takeaway') or '')]
    for k in ('bullets', 'body'):
        for it in (s.get(k) or []):
            parts.append(it if isinstance(it, str) else str(it.get('text', '')))
    for c in (s.get('cards') or []):
        if isinstance(c, dict):
            parts.append(str(c.get('title') or ''))
            parts.append(str(c.get('formula') or ''))
            for b in (c.get('bullets') or c.get('points') or c.get('items') or []):
                parts.append(str(b))
    for st in (s.get('steps') or s.get('flow_steps') or []):
        if isinstance(st, dict):
            parts.append(str(st.get('title') or ''))
            for b in (st.get('bullets') or []):
                parts.append(str(b))
    for kp in (s.get('kpis') or []):
        if isinstance(kp, dict):
            parts.extend([str(kp.get('value') or ''), str(kp.get('label') or ''), str(kp.get('sub') or '')])
    tbl = s.get('table')
    if isinstance(tbl, dict):
        for h in (tbl.get('headers') or []):
            parts.append(str(h))
        for r in (tbl.get('rows') or []):
            if isinstance(r, list):
                parts.extend(str(c) for c in r)
        if tbl.get('caption'):
            parts.append(str(tbl['caption']))
    for v in (s.get('figures') or s.get('visuals') or []):
        if isinstance(v, dict) and v.get('caption'):
            parts.append(str(v['caption']))
    return '\n'.join(p for p in parts if p)


def _classify_ref_qualifier(pref_low, num_k):
    """Classify figure/table reference strictly from immediately-adjacent prefix or S-prefixed number (never distant prose)."""
    p = (pref_low or '').strip().lower()
    is_ed = ('extended' in p or '扩展' in p)
    is_supp = (not is_ed) and (bool(p) or num_k.startswith('s'))
    stripped = num_k.lstrip('s') if num_k.startswith('s') and len(num_k) > 1 else num_k
    return is_ed, is_supp, stripped


def _ref_canon_key(pref_low, num_k):
    """Return canonical (namespace, stripped_num) where namespace in {'main', 'supp', 'ed'}."""
    is_ed, is_supp, stripped = _classify_ref_qualifier(pref_low, num_k)
    if is_ed:
        return ('ed', stripped)
    if is_supp:
        return ('supp', stripped)
    return ('main', num_k)


_LINE_FIG_CAP_RE = re.compile(
    r'^\s*(?:(Extended\s+Data|Supplementary|Supp\.?|SI|扩展(?:数据)?|补充)\s*)?'
    r'(?:Figures?|Figs?\.?|图)\s*([A-Za-z]?\d+[A-Za-z]?)\b',
    re.IGNORECASE,
)
_LINE_TAB_CAP_RE = re.compile(
    r'^\s*(?:(Extended\s+Data|Supplementary|Supp\.?|SI|扩展(?:数据)?|补充)\s*)?'
    r'(?:Tables?|Tab\.?|附表|表)\s*([A-Za-z]?\d+[A-Za-z]?)\b',
    re.IGNORECASE,
)
_TOC_DOT_LEADER_RE = re.compile(r'(?:\.{3,}|…{2,})\s*\d+\s*$')
_PAGE_SPLIT_RE = re.compile(r'^===\s*PAGE\s+(\d+)\s*===\s*$', re.MULTILINE)


def _extract_single_pdf_refs(pb):
    """Extract known main/Extended Data/Supplementary figure & table identifiers AND page-level caption index."""
    figs, tabs = set(), set()
    ed_figs, ed_tabs = set(), set()
    supp_figs, supp_tabs = set(), set()
    fig_caption_pages = {}
    tab_caption_pages = {}
    page_fig_captions = {}
    page_tab_captions = {}
    page_texts = {}
    has_text = False

    def _add(kind, pref_low, num_k):
        is_ed, is_supp, stripped = _classify_ref_qualifier(pref_low, num_k)
        if kind == 'fig':
            if is_ed:
                ed_figs.update({num_k, stripped})
            elif is_supp:
                supp_figs.update({num_k, stripped, 's' + stripped})
            else:
                figs.add(num_k)
        else:
            if is_ed:
                ed_tabs.update({num_k, stripped})
            elif is_supp:
                supp_tabs.update({num_k, stripped, 's' + stripped})
            else:
                tabs.add(num_k)

    def _add_cap_page(kind, pref_low, num_k, pg_no):
        if not pg_no or pg_no < 1:
            return
        ck = _ref_canon_key(pref_low, num_k)
        if kind == 'fig':
            fig_caption_pages.setdefault(ck, set()).add(pg_no)
            page_fig_captions.setdefault(pg_no, set()).add(ck)
        else:
            tab_caption_pages.setdefault(ck, set()).add(pg_no)
            page_tab_captions.setdefault(pg_no, set()).add(ck)

    for f in pb.get('figures', []):
        lbl = str(f.get('label') or '').strip()
        m = re.search(r'([A-Za-z]?\d+)$', lbl)
        if m:
            lbl_low = lbl.lower()
            pref_l = 'extended' if 'extended' in lbl_low else ('supp' if 'supp' in lbl_low else '')
            _add('fig', pref_l, m.group(1).lower())
            if isinstance(f.get('page'), int):
                _add_cap_page('fig', pref_l, m.group(1).lower(), int(f['page']))
    for t in pb.get('tables', []):
        lbl = str(t.get('label') or '').strip()
        m = re.search(r'([A-Za-z]?\d+)$', lbl)
        if m:
            lbl_low = lbl.lower()
            pref_l = 'extended' if 'extended' in lbl_low else ('supp' if 'supp' in lbl_low else '')
            _add('tab', pref_l, m.group(1).lower())
            if isinstance(t.get('page'), int):
                _add_cap_page('tab', pref_l, m.group(1).lower(), int(t['page']))
    ptxt_p = pb.get('pages_txt')
    if ptxt_p and Path(ptxt_p).is_file() and pb.get('extract_status') != 'refused':
        has_text = True
        raw_txt = Path(ptxt_p).read_text(encoding='utf-8', errors='replace')
        # De-hyphenate PDF column line breaks (soft hyphen \u00ad or word-split ASCII hyphen)
        txt = re.sub(r'\u00ad\s*\n\s*', '', raw_txt)
        txt = re.sub(r'(?<=[A-Za-z])-\s*\n\s*(?=[A-Za-z])', '', txt)
        for _, pref_s, num_s in _iter_ref_matches(_REF_FIG_SCAN, txt):
            _add('fig', pref_s.lower(), num_s.lower())
        for _, pref_s, num_s in _iter_ref_matches(_REF_TAB_SCAN, txt):
            _add('tab', pref_s.lower(), num_s.lower())
        for rm in _REF_RANGE_SCAN.finditer(txt):
            lo, hi = int(rm.group(2)), int(rm.group(3))
            kind_r = 'tab' if re.search(r'(?:table|tab|表)', rm.group(0), re.I) else 'fig'
            pref_r = (rm.group(1) or '').strip().lower()
            _add(kind_r, pref_r, str(lo))
            _add(kind_r, pref_r, str(hi))
            if 0 < hi - lo <= 50:
                for n_i in range(lo, hi + 1):
                    _add(kind_r, pref_r, str(n_i))

        # Parse per-page physical text & build authoritative caption-to-page index (excluding TOC pages)
        parts = _PAGE_SPLIT_RE.split(txt)
        ordered_pnos = []
        if len(parts) >= 3:
            for pi in range(1, len(parts) - 1, 2):
                pno = int(parts[pi])
                pt = parts[pi + 1]
                page_texts[pno] = pt
                ordered_pnos.append(pno)
        elif txt.strip():
            page_texts[1] = txt
            ordered_pnos = [1]

        last_active_tab = None
        for pno in ordered_pnos:
            pt = page_texts[pno]
            lines_p = [ln.strip() for ln in pt.splitlines() if ln.strip()]
            # Detect TOC / List-of-Figures / List-of-Tables pages
            toc_head = bool(lines_p and re.search(r'^\s*(?:Table\s+of\s+Contents|Contents|List\s+of\s+(?:Figures|Tables)|目录)\b', ' '.join(lines_p[:4]), re.I))
            dot_hits = sum(1 for ln in lines_p if _TOC_DOT_LEADER_RE.search(ln))
            fig_line_hits = []
            tab_line_hits = []
            for ln in lines_p:
                if _TOC_DOT_LEADER_RE.search(ln):
                    continue
                mf = _LINE_FIG_CAP_RE.match(ln)
                if mf and len(ln) >= 10:
                    fig_line_hits.append((mf.group(1) or '', mf.group(2).lower(), ln))
                mt = _LINE_TAB_CAP_RE.match(ln)
                if mt and len(ln) >= 8:
                    tab_line_hits.append((mt.group(1) or '', mt.group(2).lower(), ln))
            is_toc_page = toc_head or dot_hits >= 3 or (len(fig_line_hits) + len(tab_line_hits) >= 6 and pno <= 8)
            if is_toc_page:
                last_active_tab = None
                continue
            for pf, nk, _ in fig_line_hits:
                _add_cap_page('fig', pf.lower(), nk, pno)
            if tab_line_hits:
                for pt_pref, nk, _ in tab_line_hits:
                    _add_cap_page('tab', pt_pref.lower(), nk, pno)
                last_active_tab = (tab_line_hits[-1][0].lower(), tab_line_hits[-1][1], pno)
            elif last_active_tab is not None and pno == last_active_tab[2] + 1 and not fig_line_hits:
                # Multi-page table continuation: next page starts with continued header or compact tabular data (not prose/references)
                head_blob = ' '.join(lines_p[:5])
                if re.search(r'\b(?:continued|cont\.?)\b|续表', head_blob, re.I):
                    _add_cap_page('tab', last_active_tab[0], last_active_tab[1], pno)
                    last_active_tab = (last_active_tab[0], last_active_tab[1], pno)
                else:
                    last_active_tab = None
            else:
                last_active_tab = None

    if pb.get('is_si'):
        for fk in list(figs):
            supp_figs.update({fk, 's' + fk})
        for tk in list(tabs):
            supp_tabs.update({tk, 's' + tk})
        for (ns_k, num_k), pgs_k in list(fig_caption_pages.items()):
            if ns_k == 'main':
                fig_caption_pages.setdefault(('supp', num_k), set()).update(pgs_k)
                for pno_k in pgs_k:
                    page_fig_captions.setdefault(pno_k, set()).add(('supp', num_k))
        for (ns_k, num_k), pgs_k in list(tab_caption_pages.items()):
            if ns_k == 'main':
                tab_caption_pages.setdefault(('supp', num_k), set()).update(pgs_k)
                for pno_k in pgs_k:
                    page_tab_captions.setdefault(pno_k, set()).add(('supp', num_k))

    return dict(
        has_text=has_text,
        figs=figs,
        tabs=tabs,
        ed_figs=ed_figs,
        ed_tabs=ed_tabs,
        supp_figs=supp_figs,
        supp_tabs=supp_tabs,
        fig_caption_pages=fig_caption_pages,
        tab_caption_pages=tab_caption_pages,
        page_fig_captions=page_fig_captions,
        page_tab_captions=page_tab_captions,
        page_texts=page_texts,
    )


def _extract_paper_known_refs(brief):
    """Build global and per-PDF sets of real main/Extended Data/Supplementary figure & table numbers."""
    known_figs, known_tabs = set(), set()
    known_ed_figs, known_ed_tabs = set(), set()
    known_supp_figs, known_supp_tabs = set(), set()
    has_pdf_corpus = False
    per_pdf_registry = {}

    for pb in brief.get('pdfs', []):
        if pb.get('extract_status') == 'refused':
            continue
        info_p = _extract_single_pdf_refs(pb)
        if info_p['has_text'] or int(pb.get('page_count') or 0) > 0:
            has_pdf_corpus = True
        known_figs.update(info_p['figs'])
        known_tabs.update(info_p['tabs'])
        known_ed_figs.update(info_p['ed_figs'])
        known_ed_tabs.update(info_p['ed_tabs'])
        known_supp_figs.update(info_p['supp_figs'])
        known_supp_tabs.update(info_p['supp_tabs'])
        if pb.get('pdf_path'):
            fn = Path(pb['pdf_path']).name
            per_pdf_registry[fn.lower()] = dict(
                name=fn,
                doc_id=pb.get('doc_id'),
                page_count=int(pb.get('page_count') or 0),
                is_si=bool(pb.get('is_si')),
                is_erratum=bool(pb.get('is_erratum')),
                **info_p,
            )
    return has_pdf_corpus, known_figs, known_tabs, known_ed_figs, known_ed_tabs, known_supp_figs, known_supp_tabs, per_pdf_registry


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
        # Skip audit-trail metadata fields (e.g. `changes` legitimately explaining that an old draft's placeholder was replaced)
        skip_keys = {'changes', 'omissions', 'uncertainty'}
        for k, v in obj.items():
            if k in skip_keys:
                continue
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
        if tmpl_p and tmpl_p != '__builtin__':
            plan['template'] = tmpl_p
        elif plan.get('starting') or (brief.get('starting_deck') or {}).get('path') or disc.get('starting_deck'):
            plan['template'] = plan.get('starting') or (brief.get('starting_deck') or {}).get('path') or disc.get('starting_deck')
        else:
            plan['template'] = '__builtin__'
    if not plan.get('starting'):
        start_p = (brief.get('starting_deck') or {}).get('path') or disc.get('starting_deck')
        if start_p:
            plan['starting'] = start_p
    if brief.get('errata_alerts'):
        cd_list = list(plan.get('cannot_determine') or [])
        for ea in brief['errata_alerts']:
            if ea not in cd_list:
                cd_list.append(ea)
        plan['cannot_determine'] = cd_list
    if not plan.get('materials'):
        mats = []
        for pb in brief.get('pdfs', []):
            if pb.get('pdf_path'):
                mats.append(pb['pdf_path'])
        for ns in brief.get('non_pdf_sources', []):
            if ns.get('file'):
                mats.append(ns['file'])
        if not brief and disc.get('other_materials'):
            for om in disc['other_materials']:
                if Path(om).suffix.lower() in ('.pdf', '.docx', '.xml', '.csv', '.tsv', '.txt', '.md'):
                    if Path(om).name.lower() not in ('task.md', 'readme.md'):
                        mats.append(om)
        if plan.get('starting'):
            mats.append(plan['starting'])
        if casefile:
            mats.append(str(Path(casefile).resolve()))
        if mats:
            plan['materials'] = list(dict.fromkeys(mats))

    constraints = brief.get('constraints') or disc.get('constraints') or {}
    req_count = constraints.get('total_slide_count')
    min_slides = constraints.get('slide_count_min') or constraints.get('min_slides')
    max_slides = constraints.get('slide_count_max') or constraints.get('max_slides')
    if 'count' not in plan and req_count:
        plan['count'] = int(req_count)
    req_secs = constraints.get('duration_seconds')
    if plan.get('seconds') is None and 'seconds' in plan:
        plan.pop('seconds', None)
    if 'seconds' not in plan and req_secs:
        plan['seconds'] = int(req_secs)
    if 'language' not in plan and constraints.get('language'):
        plan['language'] = constraints['language']

    # Build figure ID -> metadata lookup from case_brief.json + work/assets/ (+ parent work/assets/ for subdir specs)
    # Namespace-safe for multi-PDF inputs: canonical doc_001:fig_01 always works; bare fig_01 only works if globally unique!
    asset_map = {}
    asset_by_path = {}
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

    known_pdf_docs = {}
    doc_id_to_file = {}
    for pb in brief.get('pdfs', []):
        p_str = pb.get('pdf_path')
        d_id = pb.get('doc_id')
        if p_str:
            fname = Path(p_str).name
            if d_id:
                known_pdf_docs[fname.lower()] = d_id
                doc_id_to_file[d_id] = fname
        for f in pb.get('figures', []):
            # Canonical unique ID and relative path always resolve unambiguously
            if d_id and not f.get('doc_id'):
                f['doc_id'] = d_id
            if p_str and not f.get('source_file'):
                f['source_file'] = Path(p_str).name
            asset_map[str(f['id']).lower()] = f
            if f.get('file'):
                try:
                    asset_by_path[str(Path(f['file']).resolve()).lower()] = f
                except Exception:
                    pass
            if f.get('rel_file'):
                asset_map[str(f['rel_file']).replace('\\', '/').lower()] = f
            # Short aliases only resolve if globally unique across all PDFs
            _reg_alias(f.get('local_id'), f)
            _reg_alias(Path(f['file']).name, f)
            _reg_alias(f.get('label'), f)
    for im in brief.get('loose_images', []):
        asset_map[str(im['id']).lower()] = im
        if im.get('file'):
            try:
                asset_by_path[str(Path(im['file']).resolve()).lower()] = im
            except Exception:
                pass
        _reg_alias(Path(im['file']).name, im)
    for sl_st in (brief.get('starting_deck') or {}).get('slides', []):
        for im in (sl_st.get('images') or []):
            if im.get('id') and im.get('file'):
                asset_map[str(im['id']).lower()] = im
                try:
                    asset_by_path[str(Path(im['file']).resolve()).lower()] = im
                except Exception:
                    pass
                _reg_alias(Path(im['file']).name, im)
    for a_root in (base, base.parent):
        assets_dir = a_root / 'assets'
        if assets_dir.is_dir():
            for ap in sorted(assets_dir.rglob('*.*')):
                if ap.is_file() and ap.suffix.lower() in ('.png', '.jpg', '.jpeg'):
                    rel_a = str(ap.relative_to(a_root)).replace('\\', '/').lower()
                    res_p = str(ap.resolve())
                    rec_a = asset_by_path.get(res_p.lower()) or {'id': rel_a, 'file': res_p, 'is_light_bg': True}
                    asset_map.setdefault(rel_a, rec_a)
                    if ap.parent == assets_dir:
                        if ap.stem.lower() not in ambiguous_aliases:
                            asset_map.setdefault(ap.stem.lower(), rec_a)
                        if ap.name.lower() not in ambiguous_aliases:
                            asset_map.setdefault(ap.name.lower(), rec_a)

    gate_errors = []
    if brief.get('extract_status') == 'refused':
        gate_errors.append(
            f"primary source extraction was refused ({brief.get('refusal_reason') or 'unreadable_primary_source'}) — "
            f"cannot build presentation when mandatory primary source is unreadable or missing"
        )
    if 'seconds' in plan:
        raw_psec = plan.get('seconds')
        if isinstance(raw_psec, bool) or raw_psec is None:
            gate_errors.append(f"plan.seconds must be a positive integer, got {raw_psec!r}")
            plan['seconds'] = int(req_secs or 420)
        elif isinstance(raw_psec, (int, float)):
            if not math.isfinite(float(raw_psec)) or int(round(float(raw_psec))) <= 0:
                gate_errors.append(f"plan.seconds must be > 0, got {raw_psec!r}")
                plan['seconds'] = int(req_secs or 420)
            else:
                plan['seconds'] = int(round(float(raw_psec)))
        elif isinstance(raw_psec, str) and re.fullmatch(r'\+?\d+(?:\.\d+)?', raw_psec.strip()) and float(raw_psec.strip()) > 0:
            plan['seconds'] = int(round(float(raw_psec.strip())))
        else:
            gate_errors.append(f"plan.seconds must be a positive integer, got {raw_psec!r}")
            plan['seconds'] = int(req_secs or 420)

    slides_list = plan.get('slides')
    if not isinstance(slides_list, list) or not slides_list:
        gate_errors.append('plan.slides must be a non-empty list')
        slides_list = []

    if req_count and not plan.get('allow_partial') and len(slides_list) != int(req_count):
        gate_errors.append(f"slide count mismatch: got {len(slides_list)}, case requires exactly {req_count}")
    if min_slides and not plan.get('allow_partial') and len(slides_list) < int(min_slides):
        gate_errors.append(f"slide count below minimum: got {len(slides_list)}, minimum is {min_slides}")
    if max_slides and not plan.get('allow_partial') and len(slides_list) > int(max_slides):
        gate_errors.append(f"slide count above maximum: got {len(slides_list)}, maximum is {max_slides}")

    (
        has_pdf_corpus, known_figs, known_tabs, known_ed_figs, known_ed_tabs,
        known_supp_figs, known_supp_tabs, per_pdf_registry,
    ) = _extract_paper_known_refs(brief)
    is_zh_plan = str(plan.get('language') or 'zh').lower().startswith('zh')
    deck_native_table_count = sum(
        1 for sl_i in slides_list
        if isinstance(sl_i, dict) and (
            sl_i.get('table') or any(isinstance(v, dict) and 'table' in v for v in (sl_i.get('visuals') or []))
        )
    )

    _PAGE_LOC_RE = re.compile(
        r'(?:(?<![A-Za-z0-9])pp?\.?\s*|pages?\s+)(\d+)(?:\s*(?:[-–~]|to)\s*(\d+))?\b'
        r'|第\s*(\d+)(?:\s*[-–~至]\s*(\d+))?\s*页',
        re.IGNORECASE,
    )
    _PDF_TOKEN_RE = re.compile(r'([A-Za-z0-9_.\-\u4e00-\u9fff]+\.pdf)(?![A-Za-z0-9_.\-])', re.IGNORECASE)

    def _validate_citation_locator(cite_s, slide_idx, seen_errs, expected_pdf_low=None):
        """Cross-check (filename, physical_page, main_vs_SI, fig_or_table_num) against probed PDF registry."""
        if not per_pdf_registry or not isinstance(cite_s, str) or not cite_s.strip():
            return
        pdf_hits = list(_PDF_TOKEN_RE.finditer(cite_s))
        if pdf_hits:
            for pm in pdf_hits:
                p_bn = Path(pm.group(1)).name
                p_low = p_bn.lower()
                if p_low not in per_pdf_registry:
                    ek = ('bad_pdf', p_low)
                    if ek not in seen_errs:
                        seen_errs.add(ek)
                        avail = sorted(v['name'] for v in per_pdf_registry.values())
                        gate_errors.append(
                            f"slide {slide_idx}: phantom/nonexistent PDF source '{p_bn}' in citation '{cite_s}' (probed PDFs: {avail})"
                        )
            for h_i, pm in enumerate(pdf_hits):
                p_low = Path(pm.group(1)).name.lower()
                if p_low not in per_pdf_registry:
                    continue
                p_info = per_pdf_registry[p_low]
                seg_end = pdf_hits[h_i + 1].start() if h_i + 1 < len(pdf_hits) else len(cite_s)
                seg_txt = cite_s[pm.start():seg_end]
                p_max = p_info['page_count']
                for pg_m in _PAGE_LOC_RE.finditer(seg_txt):
                    for g_idx in (1, 2, 3, 4):
                        if pg_m.group(g_idx):
                            pn_i = int(pg_m.group(g_idx))
                            if p_max > 0 and (pn_i < 1 or pn_i > p_max):
                                ek = ('oob_pg', p_low, pn_i)
                                if ek not in seen_errs:
                                    seen_errs.add(ek)
                                    gate_errors.append(
                                        f"slide {slide_idx}: phantom/out-of-range page p.{pn_i} for '{p_info['name']}' in '{cite_s}' "
                                        f"('{p_info['name']}' has {p_max} page(s))"
                                    )
                for fm, f_pref, f_num in _iter_ref_matches(_REF_FIG_SCAN, seg_txt):
                    is_ed_f, is_supp_f, strip_f = _classify_ref_qualifier(f_pref, f_num.lower())
                    f_k = f_num.lower()
                    f_set = p_info['ed_figs'] if is_ed_f else (p_info['supp_figs'] if is_supp_f else p_info['figs'])
                    if f_k not in f_set and strip_f not in f_set:
                        ek = ('doc_fig', p_low, f_k, is_ed_f, is_supp_f)
                        if ek not in seen_errs:
                            seen_errs.add(ek)
                            gate_errors.append(
                                f"slide {slide_idx}: phantom figure reference '{fm.group(0)}' not found in cited PDF '{p_info['name']}'"
                            )
                for tm, t_pref, t_num in _iter_ref_matches(_REF_TAB_SCAN, seg_txt):
                    is_ed_t, is_supp_t, strip_t = _classify_ref_qualifier(t_pref, t_num.lower())
                    t_k = t_num.lower()
                    t_set = p_info['ed_tabs'] if is_ed_t else (p_info['supp_tabs'] if is_supp_t else p_info['tabs'])
                    if t_k not in t_set and strip_t not in t_set:
                        ek = ('doc_tab', p_low, t_k, is_ed_t, is_supp_t)
                        if ek not in seen_errs:
                            seen_errs.add(ek)
                            gate_errors.append(
                                f"slide {slide_idx}: phantom table reference '{tm.group(0)}' not found in cited PDF '{p_info['name']}'"
                            )

                # Clause-level page <-> figure/table authoritative location verification (catches wrong page / wrong table page inside SAME PDF!)
                # Split seg_txt on semicolons / Chinese enumeration comma / comma-before-page so paired clauses don't cross-bind
                sub_clauses = [
                    sc.strip() for sc in re.split(r'[;；、]|,\s*(?=(?:pp?\.?\s*\d+|第\s*\d+\s*页))', seg_txt)
                    if sc and sc.strip()
                ]
                pg_texts_map = p_info.get('page_texts') or {}
                fig_cap_map = p_info.get('fig_caption_pages') or {}
                tab_cap_map = p_info.get('tab_caption_pages') or {}
                pg_tab_caps = p_info.get('page_tab_captions') or {}

                def _extract_clause_pages(cl_txt):
                    c_pgs = set()
                    for pg_m in _PAGE_LOC_RE.finditer(cl_txt):
                        if pg_m.group(1) and pg_m.group(2):
                            lo_p, hi_p = int(pg_m.group(1)), int(pg_m.group(2))
                            if 0 <= hi_p - lo_p <= 20:
                                c_pgs.update(range(lo_p, hi_p + 1))
                            else:
                                c_pgs.update({lo_p, hi_p})
                        elif pg_m.group(1):
                            c_pgs.add(int(pg_m.group(1)))
                        elif pg_m.group(3) and pg_m.group(4):
                            lo_p, hi_p = int(pg_m.group(3)), int(pg_m.group(4))
                            if 0 <= hi_p - lo_p <= 20:
                                c_pgs.update(range(lo_p, hi_p + 1))
                            else:
                                c_pgs.update({lo_p, hi_p})
                        elif pg_m.group(3):
                            c_pgs.add(int(pg_m.group(3)))
                    return c_pgs

                def _page_mentions_ref(p_str, kind_r, ck_r):
                    if not p_str:
                        return False
                    scan_re = _REF_FIG_SCAN if kind_r == 'fig' else _REF_TAB_SCAN
                    for _, pr_m, nu_m in _iter_ref_matches(scan_re, p_str):
                        if _ref_canon_key(pr_m.lower(), nu_m.lower()) == ck_r:
                            return True
                    return False

                for sc in sub_clauses:
                    c_pgs = _extract_clause_pages(sc)
                    if not c_pgs:
                        continue
                    # Only validate in-bounds pages here (OOB already flagged above)
                    valid_c_pgs = {pn for pn in c_pgs if p_max <= 0 or (1 <= pn <= p_max)}
                    if not valid_c_pgs:
                        continue
                    for fm, f_pref, f_num in _iter_ref_matches(_REF_FIG_SCAN, sc):
                        ck_f = _ref_canon_key(f_pref.lower(), f_num.lower())
                        auth_pgs = fig_cap_map.get(ck_f) or set()
                        if auth_pgs and not (valid_c_pgs & auth_pgs):
                            # Allow legitimate prose cross-ref if the cited page actually mentions this figure in text
                            if not any(_page_mentions_ref(pg_texts_map.get(pn, ''), 'fig', ck_f) for pn in valid_c_pgs):
                                ek = ('wrong_fig_page', p_low, ck_f, tuple(sorted(valid_c_pgs)))
                                if ek not in seen_errs:
                                    seen_errs.add(ek)
                                    gate_errors.append(
                                        f"slide {slide_idx}: wrong page for figure '{fm.group(0)}' in '{p_info['name']}' "
                                        f"(cited p.{sorted(valid_c_pgs)}, authoritative caption page(s): p.{sorted(auth_pgs)})"
                                    )
                    for tm, t_pref, t_num in _iter_ref_matches(_REF_TAB_SCAN, sc):
                        ck_t = _ref_canon_key(t_pref.lower(), t_num.lower())
                        auth_pgs = tab_cap_map.get(ck_t) or set()
                        if auth_pgs and not (valid_c_pgs & auth_pgs):
                            mentioned_on_pg = any(_page_mentions_ref(pg_texts_map.get(pn, ''), 'tab', ck_t) for pn in valid_c_pgs)
                            conflicting_caps = sorted({
                                ct for pn in valid_c_pgs for ct in (pg_tab_caps.get(pn) or set()) if ct != ck_t
                            })
                            if not mentioned_on_pg or conflicting_caps:
                                ek = ('wrong_tab_page', p_low, ck_t, tuple(sorted(valid_c_pgs)))
                                if ek not in seen_errs:
                                    seen_errs.add(ek)
                                    conflict_note = f"; p.{sorted(valid_c_pgs)} hosts other table(s) {conflicting_caps}" if conflicting_caps else ''
                                    gate_errors.append(
                                        f"slide {slide_idx}: wrong page for table '{tm.group(0)}' in '{p_info['name']}' "
                                        f"(cited p.{sorted(valid_c_pgs)}, authoritative caption page(s): p.{sorted(auth_pgs)}{conflict_note})"
                                    )
        else:
            if expected_pdf_low and expected_pdf_low in per_pdf_registry:
                tgt_max = per_pdf_registry[expected_pdf_low]['page_count']
                tgt_lbl = per_pdf_registry[expected_pdf_low]['name']
            elif len(per_pdf_registry) == 1:
                only_p = next(iter(per_pdf_registry.values()))
                tgt_max = only_p['page_count']
                tgt_lbl = only_p['name']
            else:
                tgt_max = max((v['page_count'] for v in per_pdf_registry.values()), default=0)
                tgt_lbl = 'probed PDFs'
            if tgt_max > 0:
                for pg_m in _PAGE_LOC_RE.finditer(cite_s):
                    for g_idx in (1, 2, 3, 4):
                        if pg_m.group(g_idx):
                            pn_i = int(pg_m.group(g_idx))
                            if pn_i < 1 or pn_i > tgt_max:
                                ek = ('oob_pg_bare', tgt_lbl, pn_i)
                                if ek not in seen_errs:
                                    seen_errs.add(ek)
                                    gate_errors.append(
                                        f"slide {slide_idx}: phantom/out-of-range page p.{pn_i} in '{cite_s}' ({tgt_lbl} max page is {tgt_max})"
                                    )

    # Pre-compute starting deck info for strict keep_existing_slide validation
    tmpl_str = plan.get('template')
    start_str = plan.get('starting')
    can_keep_existing = False
    starting_slide_count = int((brief.get('starting_deck') or {}).get('slide_count') or 0)
    if start_str:
        start_p_obj = base / start_str
        if tmpl_str and str(tmpl_str).strip() != '__builtin__':
            try:
                can_keep_existing = (base / tmpl_str).resolve() == start_p_obj.resolve()
            except Exception:
                can_keep_existing = False
        if starting_slide_count <= 0 and start_p_obj.is_file():
            try:
                starting_slide_count = len(slides(pkg(start_p_obj)))
            except Exception:
                starting_slide_count = 0

    # Normalize aliases, compile notes_structured, resolve figure IDs, & run paper-to-PPT scientific red-line gates
    for idx, s in enumerate(slides_list, 1):
        if not isinstance(s, dict):
            gate_errors.append(f'slide {idx} must be an object')
            continue
        if 'speaker_notes' in s and not s.get('notes'):
            s['notes'] = s.pop('speaker_notes')
        if isinstance(s.get('notes_structured'), dict) and not str(s.get('notes') or '').strip():
            s['notes'] = _compile_notes_structured(s, is_zh=is_zh_plan)
        if 'from_pages' in s and 'from' not in s:
            s['from'] = s.pop('from_pages')
        if 'duration_seconds' in s and 'seconds' not in s:
            s['seconds'] = s.pop('duration_seconds')
        if 'duration_sec' in s and 'seconds' not in s:
            s['seconds'] = s.pop('duration_sec')
        if isinstance(s.get('sources'), str):
            s['sources'] = [s['sources']]
        if 'from' in s and isinstance(s['from'], int) and not isinstance(s['from'], bool):
            s['from'] = [s['from']]
        default_slide_secs = max(30, int((req_secs or 420) // max(1, len(slides_list))))
        if 'seconds' not in s:
            s['seconds'] = default_slide_secs
        else:
            raw_ssec = s.get('seconds')
            if raw_ssec is None or isinstance(raw_ssec, bool):
                gate_errors.append(f"slide {idx}: invalid seconds={raw_ssec!r} (must be a positive integer)")
                s['seconds'] = default_slide_secs
            elif isinstance(raw_ssec, (int, float)):
                if not math.isfinite(float(raw_ssec)) or int(round(float(raw_ssec))) <= 0:
                    gate_errors.append(f"slide {idx}: seconds must be > 0, got {raw_ssec!r}")
                    s['seconds'] = default_slide_secs
                else:
                    s['seconds'] = int(round(float(raw_ssec)))
            elif isinstance(raw_ssec, str):
                ssec_str = raw_ssec.strip()
                if re.fullmatch(r'\+?\d+(?:\.\d+)?', ssec_str) and float(ssec_str) > 0:
                    s['seconds'] = int(round(float(ssec_str)))
                else:
                    gate_errors.append(f"slide {idx}: invalid seconds={raw_ssec!r} (must be a positive integer)")
                    s['seconds'] = default_slide_secs
            else:
                gate_errors.append(f"slide {idx}: invalid seconds={raw_ssec!r} (must be a positive integer)")
                s['seconds'] = default_slide_secs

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
                        decl_id = str(v.get('id') or v.get('asset_id') or '').strip()
                        lookup = str(decl_id or v.get('file') or '').strip()
                        lk_low = lookup.lower()
                        lk_norm = lk_low.replace('\\', '/')
                        if lk_low in ambiguous_aliases:
                            gate_errors.append(
                                f"slide {idx}: ambiguous figure reference '{lookup}' across multiple PDFs — use an explicit doc-scoped id from {ambiguous_aliases[lk_low]}"
                            )
                            norm_v.append(v)
                            continue
                        # Reject unknown explicit doc-scoped IDs (prevents spoofing doc_999:fake + real file path!)
                        if decl_id and re.match(r'^doc_\d+:', decl_id, re.IGNORECASE) and decl_id.lower() not in asset_map:
                            gate_errors.append(
                                f"slide {idx}: unknown document-scoped figure id '{decl_id}' (not found in extracted asset registry)"
                            )
                            norm_v.append(v)
                            continue
                        hit = asset_map.get(lk_norm) or asset_map.get(lk_low) or asset_map.get(Path(lookup).name.lower())
                        # Resolve file path if provided and also cross-check asset_by_path so direct file paths cannot bypass gates!
                        if v.get('file'):
                            fp = Path(v['file'])
                            if not fp.is_absolute():
                                for root_try in (base, base / 'assets', base.parent, base.parent / 'assets', Path(casefile).resolve().parent if casefile else base):
                                    cand_f = root_try / fp
                                    if cand_f.is_file():
                                        v['file'] = str(cand_f.resolve())
                                        fp = Path(v['file'])
                                        break
                            if hit is None and fp.is_file():
                                try:
                                    hit = asset_by_path.get(str(fp.resolve()).lower())
                                except Exception:
                                    hit = None
                        if hit:
                            v['file'] = hit['file']
                            v['asset_id'] = hit.get('id')
                            true_doc_id = hit.get('doc_id')
                            true_file = hit.get('source_file') or (doc_id_to_file.get(true_doc_id) if true_doc_id else '') or ''
                            if true_doc_id:
                                v['doc_id'] = true_doc_id
                            if true_file:
                                v['source_file'] = true_file
                            if hit.get('source'):
                                v['registry_source'] = hit['source']
                            v.setdefault('is_light_bg', hit.get('is_light_bg', True))
                            auto_vt = hit.get('auto_visual_type') or 'unverified_visual'
                            decl_vt = str(v.get('visual_type') or '').strip().lower()
                            if auto_vt == 'schematic_or_diagram' and decl_vt == 'experimental_or_quantitative_plot':
                                gate_errors.append(
                                    f"slide {idx}: schematic-as-data violation on '{lookup}' (caption indicates schematic_or_diagram, cannot label experimental_or_quantitative_plot)"
                                )
                            if not decl_vt:
                                v['visual_type'] = auto_vt
                            # Cross-document provenance & citation locator check (catches wrong PDF, nonexistent.pdf, and p.999!)
                            decl_src = str(v.get('source') or '').strip()
                            if decl_src and true_doc_id and len(known_pdf_docs) > 1:
                                scrubbed_src = decl_src.lower()
                                if true_file:
                                    scrubbed_src = re.sub(
                                        r'(?<![A-Za-z0-9_.\-])' + re.escape(true_file.lower()) + r'(?![A-Za-z0-9_.\-])',
                                        ' ',
                                        scrubbed_src,
                                    )
                                wrong_pdfs = [
                                    fn for fn, d_other in known_pdf_docs.items()
                                    if d_other != true_doc_id
                                    and fn != true_file.lower()
                                    and re.search(r'(?<![A-Za-z0-9_.\-])' + re.escape(fn) + r'(?![A-Za-z0-9_.\-])', scrubbed_src)
                                ]
                                if wrong_pdfs:
                                    gate_errors.append(
                                        f"slide {idx}: cross-document provenance mismatch on '{lookup}' "
                                        f"(asset belongs to {true_doc_id} '{true_file}', cannot cite source '{decl_src}')"
                                    )
                            if decl_src and has_pdf_corpus:
                                _validate_citation_locator(decl_src, idx, set(), expected_pdf_low=true_file.lower() if true_file else None)
                            # Exact asset-level page & figure-label binding check (catches same-PDF wrong page & wrong figure!)
                            true_pg = hit.get('page')
                            true_lbl = str(hit.get('label') or '').strip()
                            if decl_src and true_file:
                                # Isolate the segment belonging to true_file (or whole decl_src if no other PDF named)
                                seg_asset = decl_src
                                pdf_ms = list(_PDF_TOKEN_RE.finditer(decl_src))
                                if pdf_ms:
                                    for mi, pm in enumerate(pdf_ms):
                                        if Path(pm.group(1)).name.lower() == true_file.lower():
                                            seg_end_a = pdf_ms[mi + 1].start() if mi + 1 < len(pdf_ms) else len(decl_src)
                                            seg_asset = decl_src[pm.start():seg_end_a]
                                            break
                                if isinstance(true_pg, int) and true_pg > 0:
                                    cited_a_pgs = set()
                                    for pg_m in _PAGE_LOC_RE.finditer(seg_asset):
                                        if pg_m.group(1) and pg_m.group(2):
                                            lo_a, hi_a = int(pg_m.group(1)), int(pg_m.group(2))
                                            cited_a_pgs.update(range(lo_a, hi_a + 1) if 0 <= hi_a - lo_a <= 20 else {lo_a, hi_a})
                                        elif pg_m.group(1):
                                            cited_a_pgs.add(int(pg_m.group(1)))
                                        elif pg_m.group(3) and pg_m.group(4):
                                            lo_a, hi_a = int(pg_m.group(3)), int(pg_m.group(4))
                                            cited_a_pgs.update(range(lo_a, hi_a + 1) if 0 <= hi_a - lo_a <= 20 else {lo_a, hi_a})
                                        elif pg_m.group(3):
                                            cited_a_pgs.add(int(pg_m.group(3)))
                                    if cited_a_pgs and true_pg not in cited_a_pgs:
                                        gate_errors.append(
                                            f"slide {idx}: figure asset '{lookup}' ('{true_lbl or lookup}') is on {true_file} p.{true_pg}, "
                                            f"cannot cite wrong page(s) p.{sorted(cited_a_pgs)} in '{decl_src}'"
                                        )
                                if true_lbl:
                                    m_tl = re.search(r'([A-Za-z]?\d+)$', true_lbl)
                                    if m_tl:
                                        tl_low = true_lbl.lower()
                                        tl_pref = 'extended' if 'extended' in tl_low else ('supp' if 'supp' in tl_low else '')
                                        true_ck = _ref_canon_key(tl_pref, m_tl.group(1).lower())
                                        cited_f_cks = [
                                            (_ref_canon_key(fp.lower(), fn.lower()), fm.group(0))
                                            for fm, fp, fn in _iter_ref_matches(_REF_FIG_SCAN, seg_asset)
                                        ]
                                        if cited_f_cks and not any(ck == true_ck for ck, _ in cited_f_cks):
                                            cited_lbls = [raw_m for _, raw_m in cited_f_cks]
                                            gate_errors.append(
                                                f"slide {idx}: figure asset '{lookup}' is '{true_lbl}' ({true_file} p.{true_pg}), "
                                                f"cannot cite mismatched figure {cited_lbls} in '{decl_src}'"
                                            )
                            if not decl_src and hit.get('source'):
                                v['source'] = hit['source']
                            elif true_file and hit.get('source'):
                                # Ensure slide-level sources also include authoritative figure document provenance
                                cur_srcs = list(s.get('sources') or [])
                                if true_file.lower() not in ' '.join(str(x) for x in cur_srcs).lower():
                                    cur_srcs.append(hit['source'])
                                    s['sources'] = cur_srcs
                            if not v.get('caption') and hit.get('caption'):
                                v['caption'] = hit['caption'][:180]
                        if not v.get('file') or not Path(v['file']).is_file():
                            gate_errors.append(f"slide {idx}: figure file not found ({lookup})")
                    norm_v.append(v)
                s[key_f] = norm_v

        _ltype_s = str(s.get('layout_type') or s.get('role') or ('cover' if idx == 1 else 'auto')).lower().strip()
        is_cov = (_ltype_s == 'cover') or (idx == 1 and _ltype_s in ('auto', 'title'))

        # Strict keep_existing_slide (in-place) & adapt_existing_slide (cross-template native object migration) validation
        has_ks_decl = ('keep_existing_slide' in s and s.get('keep_existing_slide') is not None) or (s.get('action') == 'keep_existing')
        has_ad_decl = ('adapt_existing_slide' in s and s.get('adapt_existing_slide') is not None) or (s.get('action') == 'adapt_existing')
        keep_existing = False
        adapt_existing = False
        if has_ks_decl and has_ad_decl:
            gate_errors.append(f"slide {idx}: cannot specify both keep_existing_slide and adapt_existing_slide on the same slide")
        elif has_ks_decl:
            raw_ks = s.get('keep_existing_slide') if ('keep_existing_slide' in s and s.get('keep_existing_slide') is not None) else s.get('source_slide_number')
            if isinstance(raw_ks, bool) or not isinstance(raw_ks, int):
                gate_errors.append(f"slide {idx}: keep_existing_slide must be a 1-based integer slide index, got {raw_ks!r}")
            elif not can_keep_existing:
                gate_errors.append(
                    f"slide {idx}: keep_existing_slide={raw_ks} is only allowed when adapting starting-deck in place "
                    f"(template must match starting deck); for cross-template migration keeping native charts/tables/media, use 'adapt_existing_slide': {raw_ks} or author structured content with 'from': [{raw_ks}]"
                )
            elif raw_ks < 1 or (starting_slide_count > 0 and raw_ks > starting_slide_count):
                gate_errors.append(f"slide {idx}: keep_existing_slide={raw_ks} out of range (starting deck has {starting_slide_count} slide(s))")
            else:
                keep_existing = True
                if 'from' in s and s['from'] is not None:
                    decl_from = [s['from']] if (isinstance(s['from'], int) and not isinstance(s['from'], bool)) else s['from']
                    if decl_from != [raw_ks]:
                        gate_errors.append(
                            f"slide {idx}: keep_existing_slide={raw_ks} cannot claim unrelated origin slides from={decl_from!r} "
                            f"(an untouched kept slide only migrates [{raw_ks}])"
                        )
                s['from'] = [raw_ks]
        elif has_ad_decl:
            raw_ad = s.get('adapt_existing_slide') if ('adapt_existing_slide' in s and s.get('adapt_existing_slide') is not None) else s.get('source_slide_number')
            if isinstance(raw_ad, bool) or not isinstance(raw_ad, int):
                gate_errors.append(f"slide {idx}: adapt_existing_slide must be a 1-based integer slide index, got {raw_ad!r}")
            elif not start_str:
                gate_errors.append(f"slide {idx}: adapt_existing_slide={raw_ad} requires a starting deck in the case inputs")
            elif raw_ad < 1 or (starting_slide_count > 0 and raw_ad > starting_slide_count):
                gate_errors.append(f"slide {idx}: adapt_existing_slide={raw_ad} out of range (starting deck has {starting_slide_count} slide(s))")
            else:
                adapt_existing = True
                if 'from' in s and s['from'] is not None:
                    decl_from = [s['from']] if (isinstance(s['from'], int) and not isinstance(s['from'], bool)) else s['from']
                    if decl_from != [raw_ad]:
                        gate_errors.append(
                            f"slide {idx}: adapt_existing_slide={raw_ad} cannot claim unrelated origin slides from={decl_from!r}"
                        )
                s['from'] = [raw_ad]

        preserve_src_slide = keep_existing or adapt_existing

        # Mandatory fields check
        allow_gen_t = bool(s.get('allow_generic_titles') or plan.get('allow_generic_titles'))
        allow_verb_n = bool(s.get('allow_verbatim_notes') or plan.get('allow_verbatim_notes'))
        title_s = str(s.get('title') or '').strip()
        if not title_s and not preserve_src_slide:
            gate_errors.append(f'slide {idx}: missing title')
        elif not is_cov and not preserve_src_slide and not allow_gen_t and title_s.lower().rstrip(':.：') in _GENERIC_TITLES:
            gate_errors.append(f"slide {idx}: generic topic-only title '{title_s}' — rewrite as a falsifiable slide-level scientific assertion (or set allow_generic_titles: true if task requires literal section titles)")
        if not str(s.get('claim') or s.get('takeaway') or '').strip() and not preserve_src_slide:
            gate_errors.append(f'slide {idx}: missing claim/takeaway')
        elif not s.get('claim') and s.get('takeaway'):
            s['claim'] = s['takeaway']
        srcs = [x for x in (s.get('sources') or []) if isinstance(x, str) and x.strip()]
        if not srcs and not preserve_src_slide:
            gate_errors.append(f'slide {idx}: missing non-empty sources (must cite paper.pdf p.X / Fig. Y / Table Z)')
        notes_s = str(s.get('notes') or '').strip()
        if not notes_s and not preserve_src_slide:
            gate_errors.append(f'slide {idx}: missing spoken speaker notes')

        # Anti-parrot check on non-cover slides (token floor >= 6 + verbatim sentence copy detection; opt-out via allow_verbatim_notes)
        if not is_cov and not preserve_src_slide and not allow_verb_n and notes_s:
            vis_txt = _slide_visible_text_for_audit(s)
            v_set = set(_tokenize_overlap(vis_txt))
            n_toks = _tokenize_overlap(notes_s)
            parrot_hit = False
            if len(n_toks) >= 6 and v_set:
                ov_r = sum(1 for tk in n_toks if tk in v_set) / float(len(n_toks))
                if ov_r > 0.82:
                    parrot_hit = True
                    gate_errors.append(
                        f"slide {idx}: speaker notes severely parrot slide bullets (overlap {ov_r:.0%} > 82%) — write coaching transitions, emphasis, caveats, and Q&A context instead of repeating visible text"
                    )
            if not parrot_hit:
                norm_n = re.sub(r'[\s\W_]+', '', notes_s.lower())
                norm_v = re.sub(r'[\s\W_]+', '', vis_txt.lower())
                if len(norm_n) >= 18 and norm_n in norm_v:
                    gate_errors.append(
                        f"slide {idx}: speaker notes severely parrot visible slide text verbatim — write coaching transitions, emphasis, caveats, and Q&A context instead"
                    )

        # Zero phantom Figure/Table/PDF/Page reference gate (visible text + sources + speaker notes; adjacent-only SI/Extended Data!)
        if has_pdf_corpus and not keep_existing:
            seen_loc_errs = set()
            for src_item in srcs:
                _validate_citation_locator(src_item, idx, seen_loc_errs)
            if isinstance(s.get('table'), dict) and s['table'].get('source'):
                _validate_citation_locator(str(s['table']['source']), idx, seen_loc_errs)
            scan_blob = _slide_visible_text_for_audit(s) + '\n' + ' '.join(srcs) + '\n' + notes_s
            seen_ph = set()
            for m, pref_s, num_s in _iter_ref_matches(_REF_FIG_SCAN, scan_blob):
                num_k = num_s.lower()
                is_ed, is_supp, stripped_k = _classify_ref_qualifier(pref_s, num_k)
                if is_ed:
                    if num_k not in known_ed_figs and stripped_k not in known_ed_figs and ('ed_fig', stripped_k) not in seen_ph:
                        seen_ph.add(('ed_fig', stripped_k))
                        gate_errors.append(f"slide {idx}: phantom Extended Data figure reference '{m.group(0)}' not found in source paper (known Extended Data figs: {sorted(known_ed_figs)})")
                elif is_supp:
                    if num_k not in known_supp_figs and stripped_k not in known_supp_figs and ('supp_fig', stripped_k) not in seen_ph:
                        seen_ph.add(('supp_fig', stripped_k))
                        gate_errors.append(f"slide {idx}: phantom supplementary figure reference '{m.group(0)}' not found in source paper (known supplementary figs: {sorted(known_supp_figs)})")
                else:
                    if num_k not in known_figs and ('fig', num_k) not in seen_ph:
                        seen_ph.add(('fig', num_k))
                        gate_errors.append(f"slide {idx}: phantom figure reference '{m.group(0)}' not found in source paper (known figures: {sorted(known_figs)})")
            for m, pref_s, num_s in _iter_ref_matches(_REF_TAB_SCAN, scan_blob):
                num_k = num_s.lower()
                is_ed, is_supp, stripped_k = _classify_ref_qualifier(pref_s, num_k)
                if is_ed:
                    if num_k not in known_ed_tabs and stripped_k not in known_ed_tabs and ('ed_tab', stripped_k) not in seen_ph:
                        seen_ph.add(('ed_tab', stripped_k))
                        gate_errors.append(f"slide {idx}: phantom Extended Data table reference '{m.group(0)}' not found in source paper (known Extended Data tables: {sorted(known_ed_tabs)})")
                elif is_supp:
                    if num_k not in known_supp_tabs and stripped_k not in known_supp_tabs and ('supp_tab', stripped_k) not in seen_ph:
                        seen_ph.add(('supp_tab', stripped_k))
                        gate_errors.append(f"slide {idx}: phantom supplementary table reference '{m.group(0)}' not found in source paper (known supplementary tables: {sorted(known_supp_tabs)})")
                else:
                    # Allow local slide summary table numbering (e.g. "Table 1") when the paper itself has no main tables,
                    # this slide actually builds a native table, and no source citation falsely claims a paper Table N.
                    tbl_src_blob = ' '.join(srcs) + ' ' + str((s.get('table') or {}).get('source') or '')
                    cited_in_src = any(
                        (not _classify_ref_qualifier(pr_x, nu_x.lower())[0] and not _classify_ref_qualifier(pr_x, nu_x.lower())[1] and nu_x.lower() == num_k)
                        for _, pr_x, nu_x in _iter_ref_matches(_REF_TAB_SCAN, tbl_src_blob)
                    )
                    is_local_summary_tbl = (
                        not known_tabs
                        and not cited_in_src
                        and bool(s.get('table') or any(isinstance(v, dict) and 'table' in v for v in (s.get('visuals') or [])))
                        and num_k.isdigit()
                        and 1 <= int(num_k) <= max(1, deck_native_table_count)
                    )
                    if not is_local_summary_tbl and num_k not in known_tabs and ('tab', num_k) not in seen_ph:
                        seen_ph.add(('tab', num_k))
                        gate_errors.append(f"slide {idx}: phantom table reference '{m.group(0)}' not found in source paper (known tables: {sorted(known_tabs)})")

        # Fast-fail layout parity gates (prevent silent truncation or broken PPTX builds)
        if isinstance(s.get('kpis'), list) and len(s['kpis']) > 4:
            gate_errors.append(f"slide {idx}: at most 4 KPI cards supported per strip (got {len(s['kpis'])}); condense or split across slides")
        st_list = s.get('steps') or s.get('flow_steps')
        has_figs_s = bool(s.get('figures') or [v for v in (s.get('visuals') or []) if isinstance(v, dict) and 'table' not in v])
        has_tbl_s = bool(s.get('table') or any(isinstance(v, dict) and 'table' in v for v in (s.get('visuals') or [])))
        if isinstance(st_list, list) and len(st_list) > 5:
            gate_errors.append(f"slide {idx}: process_flow supports at most 5 steps (got {len(st_list)}); condense or split across slides")
        if isinstance(st_list, list) and len(st_list) > 0 and (has_figs_s or has_tbl_s):
            gate_errors.append(f"slide {idx}: steps/process_flow cannot be combined with figures or tables on the same slide (split into separate slides)")
        if is_cov and not preserve_src_slide:
            bad_cov = [k_b for k_b, cond_b in (('cards', bool(s.get('cards'))), ('figures', has_figs_s), ('table', has_tbl_s), ('steps', bool(st_list))) if cond_b]
            if bad_cov:
                gate_errors.append(f"slide {idx}: cover layout does not render {', '.join(bad_cov)} (use title, subtitle, kicker, kpis, meta only)")

        # Anti-empty-slide structure check on non-cover slides
        if not is_cov and not preserve_src_slide:
            has_struct = bool(
                s.get('cards') or s.get('kpis') or s.get('steps') or s.get('flow_steps')
                or s.get('figures') or s.get('visuals') or s.get('table')
                or len(s.get('bullets') or s.get('body') or []) >= 3
            )
            if not has_struct:
                gate_errors.append(f'slide {idx}: underfilled slide — supply cards/kpis/steps/figures/table (or >=3 substantive bullets)')

    # Scan entire slides payload for banned placeholder phrases
    gate_errors.extend(_v5_scan_placeholders(slides_list, 'slides'))

    # Auto-align total slide seconds cleanly via exact integer proportional scaling when within +/-25% (or +/-90s); reject large mismatch!
    if req_secs and slides_list:
        target_s = int(req_secs)
        cur_vals = [max(15, int(s.get('seconds', 45))) for s in slides_list if isinstance(s, dict)]
        cur_sum = sum(cur_vals)
        if cur_sum != target_s and target_s >= 15 * len(cur_vals):
            tol_s = max(90, int(target_s * 0.25))
            if abs(target_s - cur_sum) <= tol_s:
                if not gate_errors:
                    scale = target_s / float(max(1, cur_sum))
                    scaled = [max(20, int(round(v * scale))) for v in cur_vals]
                    rem = target_s - sum(scaled)
                    order = sorted(range(len(scaled)), key=lambda j: (j == 0, -scaled[j]))
                    guard = 0
                    while rem != 0 and guard < 1000:
                        guard += 1
                        step = 1 if rem > 0 else -1
                        progressed = False
                        for j in order:
                            if rem == 0:
                                break
                            if step < 0 and scaled[j] <= 15:
                                continue
                            scaled[j] += step
                            rem -= step
                            progressed = True
                        if not progressed:
                            break
                    for j, val_s in enumerate(scaled):
                        slides_list[j]['seconds'] = val_s
            elif not plan.get('allow_partial'):
                gate_errors.append(
                    f"time budget mismatch: slide seconds sum to {cur_sum}s vs target {target_s}s "
                    f"(off by {abs(target_s - cur_sum)}s, exceeding +/-{tol_s}s auto-align tolerance)"
                )

    if gate_errors:
        print(json.dumps({
            'status': 'rejected_by_quality_gate',
            'error_count': len(gate_errors),
            'errors': gate_errors,
            'fix_hint': 'Fix every listed item in deck_spec.json with grounded content from paper_digest.md / pages.txt, then re-run build.',
        }, ensure_ascii=False, indent=2))
        sys.exit(2)
    return plan


class _CrossDeckImporter:
    """Recursively copy native OPC parts (charts, embeddings, media, diagrams) across decks with collision-safe names & SHA-256 audit."""

    _SKIP_REL_SUFFIXES = ('/slideLayout', '/slideMaster', '/theme', '/notesSlide', '/notesMaster', '/handoutMaster')

    def __init__(self, src_z, dst_z, src_ct, dst_ct, salt):
        self.src_z = src_z
        self.dst_z = dst_z
        self.src_ct = src_ct
        self.dst_ct = dst_ct
        self.salt = salt
        self.mapping = {}
        self.copied = []

    @staticmethod
    def _part_kind(part_path):
        low = str(part_path or '').lower()
        if '/charts/' in low:
            return 'chart'
        if '/embeddings/' in low:
            return 'embedding'
        if '/media/' in low:
            return 'media'
        if '/diagrams/' in low:
            return 'diagram'
        return 'other'

    def _allocate(self, src_part):
        d = pp.dirname(src_part)
        b = pp.basename(src_part)
        stem, ext = pp.splitext(b)
        n = 1
        while True:
            cand = pp.join(d, f'{stem}_{self.salt}_{n}{ext}')
            if cand not in self.dst_z:
                return cand
            n += 1

    def _copy_content_type(self, src_part, dst_part):
        src_name = '/' + src_part.lstrip('/')
        dst_name = '/' + dst_part.lstrip('/')
        for ov in self.src_ct.findall(tag('c:Override')):
            if ov.get('PartName') == src_name:
                ctype = ov.get('ContentType', '')
                if ctype and not any(e.get('PartName') == dst_name for e in self.dst_ct.findall(tag('c:Override'))):
                    sub(self.dst_ct, 'c:Override', PartName=dst_name, ContentType=ctype)
                return
        ext = pp.splitext(src_part)[1].lstrip('.').lower()
        if ext:
            for df in self.src_ct.findall(tag('c:Default')):
                if (df.get('Extension') or '').lower() == ext:
                    ctype = df.get('ContentType', '')
                    if ctype and not any((e.get('Extension') or '').lower() == ext for e in self.dst_ct.findall(tag('c:Default'))):
                        sub(self.dst_ct, 'c:Default', Extension=ext, ContentType=ctype)
                    return

    def copy_part(self, src_part):
        if src_part in self.mapping:
            return self.mapping[src_part]
        if src_part not in self.src_z:
            return None
        dst_part = self._allocate(src_part)
        self.mapping[src_part] = dst_part
        data = self.src_z[src_part]
        self.dst_z[dst_part] = data
        self._copy_content_type(src_part, dst_part)
        rp = relpath(src_part)
        if rp in self.src_z:
            rel_root = X.fromstring(self.src_z[rp])
            for rel_el in list(rel_root):
                if rel_el.get('TargetMode') == 'External':
                    continue
                rtype = rel_el.get('Type', '')
                if any(rtype.endswith(sfx) for sfx in self._SKIP_REL_SUFFIXES):
                    rel_root.remove(rel_el)
                    continue
                old_t = target(src_part, rel_el.get('Target', ''))
                if old_t not in self.src_z:
                    rel_root.remove(rel_el)
                    continue
                new_t = self.copy_part(old_t)
                if new_t:
                    rel_el.set('Target', pp.relpath(new_t, pp.dirname(dst_part)))
            self.dst_z[relpath(dst_part)] = xml(rel_root)
        self.copied.append(dict(
            source_part=src_part,
            target_part=dst_part,
            kind=self._part_kind(src_part),
            sha256=sha(data),
            bytes=len(data),
        ))
        return dst_part


def _replace_text_surgical(root, old_s, new_s):
    """Surgically replace exact substring inside paragraph concatenated a:t nodes while preserving run formatting."""
    if not old_s:
        return 0
    hits = 0
    a_t = tag('a:t')
    for p_el in root.iter(tag('a:p')):
        t_nodes = [n for n in p_el.iter(a_t)]
        if not t_nodes:
            continue
        texts = [n.text or '' for n in t_nodes]
        joined = ''.join(texts)
        pos = joined.find(old_s)
        while pos >= 0:
            end = pos + len(old_s)
            offs = []
            cur = 0
            for t in texts:
                offs.append(cur)
                cur += len(t)
            first = next((k for k, t in enumerate(texts) if offs[k] <= pos < offs[k] + len(t)), None)
            last = next((k for k, t in enumerate(texts) if offs[k] <= end - 1 < offs[k] + len(t)), None)
            if first is None or last is None:
                break
            if first == last:
                loc = pos - offs[first]
                texts[first] = texts[first][:loc] + new_s + texts[first][loc + len(old_s):]
                t_nodes[first].text = texts[first]
            else:
                pref = texts[first][:pos - offs[first]]
                suff = texts[last][end - offs[last]:]
                texts[first] = pref + new_s
                t_nodes[first].text = texts[first]
                for mid in range(first + 1, last):
                    texts[mid] = ''
                    t_nodes[mid].text = ''
                texts[last] = suff
                t_nodes[last].text = suff
            hits += 1
            joined = ''.join(texts)
            pos = joined.find(old_s, pos + len(new_s))
    return hits


def _adapt_starting_slide(
    old_z, old_meta, old_pages, old_slide_paths, src_n,
    z, meta, ct, target_slide_path, page_idx, total_slides, s, cfg,
    old_to_new_slides,
):
    """Cross-template OOXML slide adaptation: preserves editable charts, tables, media & vector groups while adopting target master/layout/theme."""
    from visual_components import derive_palette, add_slidenum_field, add_rect

    src_sp = old_slide_paths[src_n - 1]
    root = X.fromstring(old_z[src_sp])
    sp_tree = root.find('p:cSld/p:spTree', NS)
    if sp_tree is None:
        raise ValueError(f'starting slide {src_n} has no p:spTree')

    W, H = float(meta['size_pt'][0]), float(meta['size_pt'][1])
    src_W, src_H = (float(old_meta['size_pt'][0]), float(old_meta['size_pt'][1])) if old_meta else (W, H)
    EMU_PT = 12700.0

    # Select target layout (explicit target_layout override or automatic layout match)
    req_lay = s.get('target_layout') or s.get('layout')
    lay_info = None
    if req_lay is not None:
        if isinstance(req_lay, int) and 0 <= req_lay < len(meta['layouts']):
            lay_info = meta['layouts'][req_lay]
        else:
            rl_low = str(req_lay).strip().lower()
            lay_info = next((ly for ly in meta['layouts'] if ly['name'].lower() == rl_low or ly['path'].lower() == rl_low), None)
    if lay_info is None:
        is_cov_ad = (page_idx == 1 and str(s.get('role') or s.get('layout_type') or 'cover').lower() in ('cover', 'title', 'auto'))
        has_vis_ad = any(ch.tag in (tag('p:pic'), tag('p:graphicFrame'), tag('p:grpSp')) for ch in list(sp_tree))
        lay_info = choose(meta['layouts'], s, is_cov_ad, [{}] if has_vis_ad else [])

    theme_ctx = dict(meta.get('masters', {}).get(lay_info['master'], {}))
    if 'bg1' in lay_info:
        theme_ctx['bg1'] = lay_info['bg1']
    if 'is_dark' in lay_info:
        theme_ctx['is_dark'] = lay_info['is_dark']
    pal = derive_palette(theme_ctx, z)

    SHAPE_TAGS = {tag('p:' + nm) for nm in ('sp', 'pic', 'graphicFrame', 'grpSp', 'cxnSp')}
    FURNITURE_TYPES = {'ftr', 'sldNum', 'dt', 'hdr'}
    BODY_TYPES = {'body', 'obj', 'subTitle'}

    def _get_box_emu(el):
        for xp in ('p:spPr/a:xfrm', 'p:grpSpPr/a:xfrm', 'p:xfrm'):
            xf = el.find(xp, NS)
            if xf is not None:
                off, ext = xf.find('a:off', NS), xf.find('a:ext', NS)
                if off is not None and ext is not None:
                    try:
                        x, y, cx, cy = int(off.get('x', '0')), int(off.get('y', '0')), int(ext.get('cx', '0')), int(ext.get('cy', '0'))
                        if cx > 0 and cy > 0:
                            return (x, y, cx, cy)
                    except ValueError:
                        pass
        return None

    def _set_box_emu(el, box_emu):
        x, y, cx, cy = [int(v) for v in box_emu]
        cx, cy = max(12700, cx), max(12700, cy)
        if el.tag == tag('p:graphicFrame'):
            xf = el.find('p:xfrm', NS)
            if xf is None:
                xf = X.Element(tag('p:xfrm'))
                el.insert(1, xf)
        elif el.tag == tag('p:grpSp'):
            pr = el.find('p:grpSpPr', NS)
            if pr is None:
                pr = sub(el, 'p:grpSpPr')
            xf = pr.find('a:xfrm', NS)
            if xf is None:
                xf = X.Element(tag('a:xfrm'))
                pr.insert(0, xf)
        else:
            pr = el.find('p:spPr', NS)
            if pr is None:
                pr = sub(el, 'p:spPr')
            xf = pr.find('a:xfrm', NS)
            if xf is None:
                xf = X.Element(tag('a:xfrm'))
                pr.insert(0, xf)
        for ch in list(xf):
            if ch.tag in (tag('a:off'), tag('a:ext')):
                xf.remove(ch)
        off_el = X.Element(tag('a:off'), {'x': str(x), 'y': str(y)})
        ext_el = X.Element(tag('a:ext'), {'cx': str(cx), 'cy': str(cy)})
        xf.insert(0, ext_el)
        xf.insert(0, off_el)

    def _strip_old_theme_overrides(el):
        rpr_tags = {tag('a:rPr'), tag('a:defRPr'), tag('a:endParaRPr')}
        kill_tags = {tag('a:latin'), tag('a:ea'), tag('a:cs'), tag('a:solidFill')}
        for nd in el.iter():
            if nd.tag in rpr_tags:
                nd.attrib.pop('sz', None)
                for ch in list(nd):
                    if ch.tag in kill_tags:
                        nd.remove(ch)

    def _match_target_slot(src_type, src_idx, used_idxs):
        avail = [sl for sl in lay_info.get('slots', []) if sl.get('idx') not in used_idxs]
        exact = [sl for sl in avail if sl.get('idx') == src_idx and sl.get('type') == src_type]
        if exact:
            return exact[0]
        if src_type in ('title', 'ctrTitle'):
            want = {'title', 'ctrTitle'}
        elif src_type == 'subTitle':
            want = {'subTitle', 'body', 'obj'}
        elif src_type in BODY_TYPES:
            want = {'body', 'obj'}
        elif src_type == 'pic':
            want = {'pic', 'obj'}
        else:
            want = {src_type}
        cands = [sl for sl in avail if sl.get('type') in want]
        return cands[0] if cands else None

    used_slots = set()
    mapped = []
    unmapped = []
    ph_records = []
    preserve_style = bool(s.get('preserve_source_styling'))
    preserve_deco = bool(s.get('preserve_source_decorations'))
    src_area_emu = max(1.0, (src_W * EMU_PT) * (src_H * EMU_PT))

    for ch in list(sp_tree):
        if ch.tag not in SHAPE_TAGS:
            continue
        cnv = ch.find('.//p:cNvPr', NS)
        sname = (cnv.get('name', '') if cnv is not None else '')
        if sname.startswith(('Source Footer', 'Citation Footer', 'Slide Number', 'TakeawayBar', 'TakeawayClaim', 'TakeawaySource')):
            sp_tree.remove(ch)
            continue
        nvpr = ch.find('p:nvSpPr/p:nvPr', NS)
        if nvpr is None:
            nvpr = ch.find('p:nvPicPr/p:nvPr', NS)
        ph_el = nvpr.find('p:ph', NS) if nvpr is not None else None
        if ph_el is None:
            b_emu = _get_box_emu(ch)
            if (not preserve_deco and ch.tag == tag('p:sp') and b_emu
                    and not ''.join(paragraphs(ch)).strip()
                    and (b_emu[2] * b_emu[3]) >= 0.80 * src_area_emu):
                sp_tree.remove(ch)
                continue
            unmapped.append(ch)
            continue
        st = ph_el.get('type') or 'body'
        try:
            si = int(ph_el.get('idx', '0'))
        except ValueError:
            si = 0
        if st in FURNITURE_TYPES:
            sp_tree.remove(ch)
            continue
        tgt_slot = _match_target_slot(st, si, used_slots)
        if tgt_slot is None:
            nvpr.remove(ph_el)
            unmapped.append(ch)
            continue
        used_slots.add(tgt_slot.get('idx'))
        ph_el.set('type', tgt_slot['type'])
        if tgt_slot.get('explicit_idx', True) and tgt_slot.get('idx') is not None:
            ph_el.set('idx', str(tgt_slot['idx']))
        else:
            ph_el.attrib.pop('idx', None)
        t_box = tgt_slot.get('box')
        if t_box and len(t_box) == 4 and t_box[2] > 0 and t_box[3] > 0:
            tb_emu = tuple(round(v * EMU_PT) for v in t_box)
            if ch.tag == tag('p:pic'):
                cur_b = _get_box_emu(ch)
                if cur_b:
                    sc = min(tb_emu[2] / float(cur_b[2]), tb_emu[3] / float(cur_b[3]))
                    nw, nh = max(12700, round(cur_b[2] * sc)), max(12700, round(cur_b[3] * sc))
                    _set_box_emu(ch, (tb_emu[0] + (tb_emu[2] - nw) // 2, tb_emu[1] + (tb_emu[3] - nh) // 2, nw, nh))
            else:
                # Let non-picture placeholder inherit target layout/master geometry cleanly,
                # except when a 16:9 template carries leftover 4:3 placeholders (<75% width) with NO right-header obstacle.
                sp_pr = ch.find('p:spPr', NS)
                has_right_obs = tgt_slot.get('right_obstacle_x') is not None
                respect_tbox = bool(s.get('respect_template_title_box'))
                if (
                    W >= 850.0 and t_box[0] < 60.0 and t_box[2] < W * 0.75
                    and not has_right_obs and not respect_tbox
                    and tgt_slot.get('type') in ('title', 'ctrTitle', 'body', 'obj', 'subTitle')
                ):
                    mx_ad = max(36.0, float(t_box[0]))
                    exp_h = min(float(t_box[3]), 64.0) if tgt_slot.get('type') in ('title', 'ctrTitle') else float(t_box[3])
                    _set_box_emu(ch, (round(mx_ad * EMU_PT), round(float(t_box[1]) * EMU_PT), round((W - 2.0 * mx_ad) * EMU_PT), round(exp_h * EMU_PT)))
                elif sp_pr is not None:
                    old_xf = sp_pr.find('a:xfrm', NS)
                    if old_xf is not None:
                        sp_pr.remove(old_xf)
        if not preserve_style and ch.tag == tag('p:sp'):
            _strip_old_theme_overrides(ch)
        mapped.append((ch, tgt_slot))
        ph_records.append(dict(
            role=tgt_slot['type'],
            idx=tgt_slot.get('idx'),
            placeholder_type=tgt_slot['type'],
            box=list(t_box) if t_box else [0.0, 0.0, 0.0, 0.0],
        ))

    # Uniformly scale unmapped native objects (charts, tables, vector groups, pics) into safe target frame if needed
    scaled_records = []
    if unmapped:
        boxes = [(el, _get_box_emu(el)) for el in unmapped]
        valid_boxes = [(el, b) for el, b in boxes if b is not None]
        if valid_boxes:
            x0 = min(b[0] for _, b in valid_boxes)
            y0 = min(b[1] for _, b in valid_boxes)
            x1 = max(b[0] + b[2] for _, b in valid_boxes)
            y1 = max(b[1] + b[3] for _, b in valid_boxes)
            W_emu, H_emu = round(W * EMU_PT), round(H * EMU_PT)
            canvas_changed = (abs(src_W - W) > 2.0 or abs(src_H - H) > 2.0)
            oob = (x0 < 0 or y0 < 0 or x1 > W_emu or y1 > H_emu)
            if canvas_changed or oob:
                free_slot = next((sl for sl in lay_info.get('slots', []) if sl.get('type') in ('body', 'obj', 'pic') and sl.get('idx') not in used_slots and sl.get('box')), None)
                if free_slot:
                    fx, fy, fw, fh = [round(v * EMU_PT) for v in free_slot['box']]
                else:
                    has_mapped_body_text = any(
                        sl.get('type') in BODY_TYPES and ''.join(paragraphs(mch)).strip()
                        for mch, sl in mapped
                    )
                    fy_pt = H * 0.20
                    if has_mapped_body_text and src_H > 0:
                        rel_y = (y0 / EMU_PT) / src_H
                        if rel_y >= 0.22:
                            fy_pt = max(fy_pt, min(H * 0.38, rel_y * H))
                        else:
                            fy_pt = max(fy_pt, H * 0.30)
                    fh_pt = max(H * 0.36, (H - 46.0) - fy_pt)
                    fx = round(W * 0.05 * EMU_PT)
                    fy = round(fy_pt * EMU_PT)
                    fw = round(W * 0.90 * EMU_PT)
                    fh = round(fh_pt * EMU_PT)
                bw, bh = max(1, x1 - x0), max(1, y1 - y0)
                sc = min(fw / float(bw), fh / float(bh), 1.0)
                ox = fx + (fw - bw * sc) / 2.0
                oy = fy + (fh - bh * sc) / 2.0
                for el, old_b in valid_boxes:
                    new_b = (
                        round(ox + (old_b[0] - x0) * sc),
                        round(oy + (old_b[1] - y0) * sc),
                        max(12700, round(old_b[2] * sc)),
                        max(12700, round(old_b[3] * sc)),
                    )
                    _set_box_emu(el, new_b)
                    cnv = el.find('.//p:cNvPr', NS)
                    scaled_records.append(dict(
                        shape=cnv.get('name', el.tag.split('}')[-1]) if cnv is not None else el.tag.split('}')[-1],
                        uniform_scale=round(sc, 4),
                    ))

    # Optional surgical replacements or explicit content_mode='edit' text updates
    adapt_flags = []
    for rep in (s.get('replacements') or []):
        if isinstance(rep, dict) and rep.get('old'):
            cnt = _replace_text_surgical(root, str(rep['old']), str(rep.get('new', '')))
            if cnt == 0:
                adapt_flags.append(f"surgical replacement target not found on starting slide {src_n}: {str(rep['old'])[:40]!r}")

    if str(s.get('content_mode') or 'keep').lower() == 'edit':
        if s.get('title'):
            t_sh = next((ch for ch, sl in mapped if sl.get('type') in ('title', 'ctrTitle')), None)
            if t_sh is not None:
                txb = t_sh.find('p:txBody', NS)
                if txb is not None:
                    for old_p in list(txb.findall('a:p', NS)):
                        txb.remove(old_p)
                    np_el = sub(txb, 'a:p')
                    sub(sub(np_el, 'a:r'), 'a:t').text = str(s['title'])
        new_body = s.get('bullets') or s.get('body')
        if new_body:
            if isinstance(new_body, str):
                new_body = [ln for ln in new_body.splitlines() if ln.strip()]
            b_sh = next((ch for ch, sl in mapped if sl.get('type') in BODY_TYPES), None)
            if b_sh is not None:
                txb = b_sh.find('p:txBody', NS)
                if txb is not None:
                    for old_p in list(txb.findall('a:p', NS)):
                        txb.remove(old_p)
                    for ln in new_body:
                        np_el = sub(txb, 'a:p')
                        sub(sub(np_el, 'a:r'), 'a:t').text = str(ln)

    # Ensure readable theme-aware text contrast on adapted shapes (fixes light->dark & dark->light migrations
    # where layouts define color only in dummy paragraphs and LibreOffice falls back to clrMap tx1=dk1=#000000).
    def _hex_lum_ad(hx):
        hx = re.sub(r'[^0-9A-Fa-f]', '', str(hx or ''))
        if len(hx) != 6:
            return None
        r, g, b = int(hx[0:2], 16) / 255.0, int(hx[2:4], 16) / 255.0, int(hx[4:6], 16) / 255.0
        return 0.2126 * r + 0.7152 * g + 0.0722 * b

    def _set_rpr_contrast(rpr_el, fg_hex, default_sz=None):
        # Insert/replace a:solidFill in strict OOXML order (after a:ln if present, before a:effectLst/a:latin/a:ea)
        for fill_tag in (tag('a:solidFill'), tag('a:noFill')):
            for old_f in list(rpr_el.findall(fill_tag)):
                rpr_el.remove(old_f)
        sf = X.Element(tag('a:solidFill'))
        X.SubElement(sf, tag('a:srgbClr'), {'val': fg_hex.lstrip('#').upper()})
        ins_idx = 1 if (len(rpr_el) > 0 and rpr_el[0].tag == tag('a:ln')) else 0
        rpr_el.insert(ins_idx, sf)
        if default_sz and not rpr_el.get('sz'):
            rpr_el.set('sz', str(default_sz))
        if rpr_el.find('a:latin', NS) is None and pal.get('font_latin'):
            X.SubElement(rpr_el, tag('a:latin'), {'typeface': pal['font_latin']})
        if rpr_el.find('a:ea', NS) is None and pal.get('font_ea'):
            X.SubElement(rpr_el, tag('a:ea'), {'typeface': pal['font_ea']})

    def _needs_recolor(rpr_el, dark_bg):
        if rpr_el is None:
            return dark_bg
        sf = rpr_el.find('a:solidFill', NS)
        if sf is None:
            return dark_bg
        srgb = sf.find('a:srgbClr', NS)
        if srgb is not None:
            lm = _hex_lum_ad(srgb.get('val'))
            if lm is not None:
                return (lm < 0.42) if dark_bg else (lm > 0.72)
        sch = sf.find('a:schemeClr', NS)
        if sch is not None:
            sv = (sch.get('val') or '').lower()
            return (sv in ('dk1', 'dk2', 'tx1', 'tx2')) if dark_bg else (sv in ('lt1', 'bg1'))
        return False

    mapped_role_by_el = {mch: (sl.get('type') or 'body') for mch, sl in mapped}
    for sp_el in list(sp_tree):
        if sp_el.tag != tag('p:sp'):
            continue
        txb = sp_el.find('p:txBody', NS)
        if txb is None:
            continue
        # Determine effective surface luminance behind this shape's text
        surf_dark = bool(pal.get('is_dark'))
        sp_pr = sp_el.find('p:spPr', NS)
        if sp_pr is not None:
            sh_sf = sp_pr.find('a:solidFill', NS)
            if sh_sf is not None:
                sh_srgb = sh_sf.find('a:srgbClr', NS)
                if sh_srgb is not None:
                    slm = _hex_lum_ad(sh_srgb.get('val'))
                    if slm is not None:
                        surf_dark = (slm < 0.35)
        role_t = mapped_role_by_el.get(sp_el, 'body')
        is_title_sp = role_t in ('title', 'ctrTitle')
        tgt_fg = pal['title_fg'] if is_title_sp else pal['body_fg']
        def_sz = 2400 if is_title_sp else 1500
        for p_el in txb.findall('a:p', NS):
            ppr = p_el.find('a:pPr', NS)
            if surf_dark and not is_title_sp:
                if ppr is None:
                    ppr = X.Element(tag('a:pPr'))
                    p_el.insert(0, ppr)
                if ppr.find('a:buNone', NS) is None and ppr.find('a:buClr', NS) is None:
                    bu_clr = X.Element(tag('a:buClr'))
                    X.SubElement(bu_clr, tag('a:srgbClr'), {'val': pal['accent1'].lstrip('#').upper()})
                    # Place a:buClr after spacing elements (lnSpc/spcBef/spcAft)
                    b_idx = 0
                    for bi, bch in enumerate(list(ppr)):
                        if bch.tag in (tag('a:lnSpc'), tag('a:spcBef'), tag('a:spcAft')):
                            b_idx = bi + 1
                    ppr.insert(b_idx, bu_clr)
            for r_el in p_el.findall('a:r', NS):
                rpr = r_el.find('a:rPr', NS)
                if _needs_recolor(rpr, surf_dark):
                    if rpr is None:
                        rpr = X.Element(tag('a:rPr'), {'lang': 'en-US'})
                        if is_title_sp:
                            rpr.set('b', '1')
                        r_el.insert(0, rpr)
                    _set_rpr_contrast(rpr, tgt_fg, default_sz=def_sz)

    # Adaptive high-contrast backdrop behind transparent native charts across ALL 4 theme transitions
    # (light->dark, dark->dark, dark->light, light->light), with explicit Agent override `chart_backdrop`:
    # "auto" (default) | "light" | "dark" | "none". Never mutates chart XML bytes (100% SHA-256 preserved).
    chart_bd_mode = str(s.get('chart_backdrop') or 'auto').strip().lower()
    if chart_bd_mode != 'none':
        CHART_TAG = '{http://schemas.openxmlformats.org/drawingml/2006/chart}chart'
        R_ID_ATTR = '{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id'
        # Detect source slide background darkness (slide override -> source layout -> source master)
        src_slide_dark = False
        if old_meta:
            src_lay_paths = related(old_z, src_sp, 'slideLayout')
            src_lay_info = next((ly for ly in old_meta.get('layouts', []) if ly['path'] in src_lay_paths), None)
            if src_lay_info:
                src_slide_dark = bool(src_lay_info.get('is_dark'))
                src_m_info = old_meta.get('masters', {}).get(src_lay_info['master'], {})
                src_th_colors = {}
                for th in related(old_z, src_lay_info['master'], 'theme'):
                    if th in old_meta.get('themes', {}):
                        src_th_colors = old_meta['themes'][th].get('colors', {})
                        break
                src_s_bg = _bg_override(root, src_m_info.get('clrMap', {}), src_th_colors, src_lay_info.get('bg1', 'FFFFFF'))
                src_slide_dark = hex_lum(src_s_bg) < 0.35

        def _detect_chart_style(chart_xml_bytes):
            """Return (has_bg_fill: bool, ink_tone: 'light'|'dark'|'implicit')."""
            try:
                c_root = X.fromstring(chart_xml_bytes)
            except Exception:
                return False, 'implicit'
            c_sppr = c_root.find('{http://schemas.openxmlformats.org/drawingml/2006/chart}spPr')
            has_fill = bool(c_sppr is not None and c_sppr.find('a:solidFill', NS) is not None)
            light_hits, dark_hits = 0, 0
            for r_tag in (tag('a:rPr'), tag('a:defRPr')):
                for rpr_nd in c_root.iter(r_tag):
                    sf_nd = rpr_nd.find('a:solidFill', NS)
                    if sf_nd is None:
                        continue
                    srgb_nd = sf_nd.find('a:srgbClr', NS)
                    if srgb_nd is not None:
                        lm = _hex_lum_ad(srgb_nd.get('val'))
                        if lm is not None:
                            if lm >= 0.60:
                                light_hits += 1
                            elif lm < 0.45:
                                dark_hits += 1
                    sch_nd = sf_nd.find('a:schemeClr', NS)
                    if sch_nd is not None:
                        sv = (sch_nd.get('val') or '').lower()
                        if sv in ('lt1', 'bg1'):
                            light_hits += 1
                        elif sv in ('dk1', 'tx1', 'dk2', 'tx2'):
                            dark_hits += 1
            if light_hits > 0 and dark_hits == 0:
                return has_fill, 'light'
            if dark_hits > 0 and light_hits == 0:
                return has_fill, 'dark'
            return has_fill, 'implicit'

        src_rel_map = {}
        if relpath(src_sp) in old_z:
            for r_el in X.fromstring(old_z[relpath(src_sp)]):
                src_rel_map[r_el.get('Id', '')] = r_el.get('Target', '')
        for gf_el in list(sp_tree):
            if gf_el.tag != tag('p:graphicFrame'):
                continue
            ch_ref = gf_el.find(f'.//{CHART_TAG}')
            if ch_ref is None:
                continue
            cid = ch_ref.get(R_ID_ATTR, '')
            chart_has_fill, chart_ink = False, 'implicit'
            if cid and cid in src_rel_map:
                cp = target(src_sp, src_rel_map[cid])
                if cp in old_z:
                    chart_has_fill, chart_ink = _detect_chart_style(old_z[cp])
            backdrop_hex = None
            if chart_bd_mode == 'light':
                backdrop_hex = 'F8FAFC'
            elif chart_bd_mode == 'dark':
                backdrop_hex = '1E293B'
            elif not chart_has_fill:
                tgt_dark = bool(pal.get('is_dark'))
                if tgt_dark and (chart_ink == 'dark' or (chart_ink == 'implicit' and not src_slide_dark)):
                    backdrop_hex = 'F8FAFC'
                elif (not tgt_dark) and chart_ink == 'light':
                    backdrop_hex = '1E293B'
            if backdrop_hex:
                gb = _get_box_emu(gf_el)
                if gb is not None:
                    gx, gy, gcx, gcy = [v / EMU_PT for v in gb]
                    pad_x, pad_y = 10.0, 8.0
                    bx = max(18.0, gx - pad_x)
                    by = max(86.0, gy - pad_y)
                    bw = min(W - 18.0 - bx, gcx + 2.0 * pad_x)
                    bh = min(H - 38.0 - by, gcy + 2.0 * pad_y)
                    if bw > 40.0 and bh > 40.0:
                        gf_idx = list(sp_tree).index(gf_el)
                        add_rect(
                            sp_tree, [bx, by, bw, bh],
                            fill_hex=backdrop_hex, border_hex=pal['card_border'], border_pt=1.0,
                            prst='roundRect', radius=10000, name='ChartBackdropCard',
                        )
                        card_el = sp_tree[-1]
                        sp_tree.remove(card_el)
                        sp_tree.insert(gf_idx, card_el)

    # Disable normAutofit/spAutoFit across adapted slide to avoid unexpected shrinking
    for bp in root.iter(tag('a:bodyPr')):
        for ch in list(bp):
            if ch.tag in (tag('a:normAutofit'), tag('a:spAutoFit')):
                bp.remove(ch)
        if bp.find('a:noAutofit', NS) is None:
            bp.insert(0, X.Element(tag('a:noAutofit')))

    # Add true OOXML <a:fld type="slidenum"> in target template sldNum slot (theme-aware contrast)
    num_slot = next((sl for sl in lay_info.get('slots', []) if sl.get('type') == 'sldNum'), None)
    num_box = [W - 110.0, H - 30.0, 70.0, 20.0]
    use_nslot = None
    if num_slot and isinstance(num_slot.get('box'), (list, tuple)) and len(num_slot['box']) == 4:
        nx, ny, nw, nh = [float(v) for v in num_slot['box']]
        if nx >= W * 0.65 and ny >= H * 0.80 and nw >= 30.0 and nh >= 12.0 and (nx + nw) <= W + 0.5 and (ny + nh) <= H + 0.5:
            num_box = [nx, ny, max(54.0, min(nw, W - nx - 4.0)), max(16.0, min(nh, H - ny - 2.0))]
            use_nslot = num_slot
    add_slidenum_field(sp_tree, num_box, page_idx, total_slides, pal, pt=9.5, ph_slot=use_nslot, name='SlideNumber')

    # Ensure strictly unique cNvPr/@id across entire adapted slide
    seen_ids = set()
    next_id_val = 2
    for cnv in root.iter():
        if cnv.tag.endswith('}cNvPr'):
            raw_id = cnv.get('id', '')
            if raw_id.isdigit() and int(raw_id) not in seen_ids:
                seen_ids.add(int(raw_id))
            else:
                while next_id_val in seen_ids:
                    next_id_val += 1
                cnv.set('id', str(next_id_val))
                seen_ids.add(next_id_val)
                next_id_val += 1

    # Import all native OPC relationships (charts, embeddings, media, diagrams, external hyperlinks)
    old_ct = X.fromstring(old_z[CT])
    importer = _CrossDeckImporter(old_z, z, old_ct, ct, f'ad{page_idx}')
    rr = X.Element(tag('b:Relationships'))
    used_rids = set()
    media_copied = []
    if relpath(src_sp) in old_z:
        for rel_el in X.fromstring(old_z[relpath(src_sp)]):
            old_rid = rel_el.get('Id', '')
            full_type = rel_el.get('Type', '')
            rtype = full_type.split('/')[-1]
            raw_tgt = rel_el.get('Target', '')
            tmode = rel_el.get('TargetMode')
            if rtype in ('slideLayout', 'notesSlide'):
                continue
            if tmode == 'External':
                sub(rr, 'b:Relationship', Id=old_rid, Target=raw_tgt, Type=full_type, TargetMode='External')
                used_rids.add(old_rid)
                continue
            tgt_p = target(src_sp, raw_tgt)
            if rtype == 'slide':
                mapped_tgts = old_to_new_slides.get(tgt_p) or []
                if len(mapped_tgts) == 1:
                    sub(rr, 'b:Relationship', Id=old_rid, Target=pp.relpath(mapped_tgts[0], pp.dirname(target_slide_path)), Type=full_type)
                    used_rids.add(old_rid)
                continue
            if tgt_p in old_z:
                new_p = importer.copy_part(tgt_p)
                if new_p:
                    sub(rr, 'b:Relationship', Id=old_rid, Target=pp.relpath(new_p, pp.dirname(target_slide_path)), Type=full_type)
                    used_rids.add(old_rid)
                    if rtype == 'image':
                        media_copied.append(new_p)
    # Link target slideLayout using a non-colliding rId
    link(rr, target_slide_path, lay_info['path'], 'slideLayout')

    # Ensure clrMapOvr inherits target master color map
    if root.find('p:clrMapOvr', NS) is None:
        sub(sub(root, 'p:clrMapOvr'), 'a:masterClrMapping')

    old_pg_info = old_pages[src_n - 1] if src_n <= len(old_pages) else {}
    ad_paras = paragraphs(root)
    is_edit_mode = str(s.get('content_mode') or 'keep').lower() == 'edit'
    if is_edit_mode and s.get('title'):
        ad_title = str(s.get('title')).strip()
    else:
        ad_title = str((ad_paras[0] if ad_paras else None) or s.get('title') or f'Slide {page_idx}').strip()
    ad_notes = str(s.get('notes') or '\n'.join(old_pg_info.get('notes') or []) or ad_title).strip()
    nr, nt = tree('notes')
    nvshape(nt, 'sp', 'Slide Image', dict(type='sldImg', idx=2))
    sub(nt[-1], 'p:spPr')
    textbox(nt, None, ad_notes.splitlines(), 'notes', 12, {}, dict(type='body', idx=cfg.get('notes_idx', 1)), True)

    rec = dict(
        page=page_idx,
        layout=lay_info['path'],
        layout_name=lay_info['name'],
        master=lay_info['master'],
        theme_mode='dark' if lay_info.get('is_dark') else 'light',
        footer_mode='adapted_existing_slide',
        visual_layout_mode='adapt_existing',
        title=ad_title,
        claim=str(s.get('claim') or ad_title),
        notes=ad_notes,
        sources=s.get('sources') or [f"starting-deck slide {src_n}"],
        from_pages=[src_n],
        changes=str(s.get('changes') or f'Adapted starting slide {src_n} onto target template layout {lay_info["name"]} preserving {len(importer.copied)} native OPC part(s)'),
        uncertainty=str(s.get('uncertainty') or ''),
        seconds=int(s.get('seconds') or 45),
        role=str(s.get('role') or ('cover' if page_idx == 1 else 'content')),
        narrative_stage=s.get('narrative_stage') or ('cover' if page_idx == 1 else 'content'),
        attribution=s.get('attribution') or 'this_work',
        elements=ph_records,
        images=[dict(part=mp, visual_index=mi) for mi, mp in enumerate(media_copied)],
        imported_parts=importer.copied,
        scaled_shapes=scaled_records,
        flags=adapt_flags,
        advisories=[],
        adapted_existing_slide=src_n,
        content_completeness={'declared': {'figures': len(media_copied), 'tables': 0, 'cards': 0, 'steps': 0, 'kpis': 0, 'formulas': 0}, 'rendered': {'figures': len(media_copied), 'tables': 0, 'cards': 0, 'steps': 0, 'kpis': 0, 'formulas': 0}, 'ok': True},
    )
    rec['from'] = [src_n]
    return root, rr, nr, rec


_NUM_TOKEN_RE = re.compile(r'(?<![A-Za-z0-9_])([+-]?\d+(?:,\d{3})*(?:\.\d+)?)(?:\s*(%|°C|K|nm|μm|um|mm|cm|mA|mV|V|eV|meV|keV|MeV|GeV|ms|μs|us|ns|ps|fs|s|min|h|hr|hrs|Hz|kHz|MHz|GHz|mW|W|kW|mg|g|kg|mol|mmol|μmol|M|mM|μM|nM|pM|ppm|ppb|Pa|kPa|MPa|GPa|bar|atm|dB|×|x|fold))?(?![A-Za-z0-9_])')


def _audit_slide_numeric_grounding(pages, build_brief, base, old_pages):
    """Lightweight cross-check of non-trivial scientific numbers on generated slides against probed source texts.
    Returns (per_slide_dict_by_page, advisories, strict_errors)."""
    corpus_chunks = []
    per_pdf_pages = {}
    for pb in (build_brief.get('pdfs') or []):
        ptxt = pb.get('pages_txt')
        pname = Path(pb.get('pdf_path') or '').name.lower()
        if ptxt and Path(ptxt).is_file():
            try:
                raw = Path(ptxt).read_text(encoding='utf-8', errors='replace')
                corpus_chunks.append(raw)
                pmap = {}
                parts_p = re.split(r'===\s*PAGE\s+(\d+)\s*===', raw)
                for k in range(1, len(parts_p) - 1, 2):
                    pmap[int(parts_p[k])] = parts_p[k + 1]
                if pname and pmap:
                    per_pdf_pages[pname] = pmap
            except Exception:
                pass
    sdig = build_brief.get('source_digest')
    if sdig and Path(sdig).is_file():
        try:
            corpus_chunks.append(Path(sdig).read_text(encoding='utf-8', errors='replace'))
        except Exception:
            pass
    for op in (old_pages or []):
        for sh in (op.get('shapes') or []):
            corpus_chunks.extend(sh.get('text') or [])
        for tb in (op.get('tables') or []):
            for rw in (tb.get('rows') or []):
                corpus_chunks.extend(str(c) for c in rw)
        corpus_chunks.extend(op.get('notes') or [])

    full_corpus = '\n'.join(corpus_chunks)
    if not full_corpus.strip():
        return {}, [], []

    corpus_clean = full_corpus.replace(',', '')
    corpus_nums = set(re.findall(r'\d+(?:\.\d+)?', corpus_clean))

    def _num_in_text(num_raw, unit_s, hay_clean, hay_nums):
        n_clean = num_raw.lstrip('+-').replace(',', '')
        if not n_clean:
            return True
        if n_clean in hay_nums or n_clean in hay_clean:
            return True
        # Rounding / trailing-zero / percent <-> decimal equivalence (e.g. 91.5% <-> 0.915, 91.5 <-> 91.52)
        try:
            fv = float(n_clean)
        except ValueError:
            return True
        if '.' in n_clean:
            dec = len(n_clean.split('.')[1])
            step = 10 ** (-dec)
            # Check rounded variants matching source numbers with higher precision
            pref = n_clean.rstrip('0').rstrip('.')
            if pref and pref in hay_nums:
                return True
            for cand in hay_nums:
                if '.' in cand and abs(float(cand) - fv) <= step * 0.55 + 1e-9:
                    return True
        if unit_s == '%' and fv > 0:
            dec_v = fv / 100.0
            for cand in hay_nums:
                if '.' in cand and abs(float(cand) - dec_v) <= 0.0055:
                    return True
        return False

    per_slide = {}
    advisories = []
    strict_errors = []
    for idx, s in enumerate(pages, 1):
        if s.get('keep_existing_slide') or s.get('adapt_existing_slide'):
            continue
        ltype = str(s.get('layout_type') or s.get('role') or ('cover' if idx == 1 else 'auto')).lower()
        if ltype == 'cover' or (idx == 1 and ltype in ('auto', 'title')):
            continue
        vis = _slide_visible_text_for_audit(s)
        # Strip explicit citation locators & aspect ratios before extracting scientific metrics
        vis_scrub = re.sub(r'(?i)\b(?:fig(?:ure)?s?\.?|tables?|eq(?:uation)?s?\.?|p{1,2}\.|slides?|sec(?:tion)?\.?)\s*[S]?\d+(?:[.\-–—]\d+)?[A-Za-z]?', ' ', vis)
        vis_scrub = re.sub(r'\b(?:16:9|4:3|0?[1-9]\s*/\s*\d{1,2})\b', ' ', vis_scrub)
        tokens = []
        seen_tok = set()
        for m in _NUM_TOKEN_RE.finditer(vis_scrub):
            raw_n, unit_s = m.group(1), (m.group(2) or '')
            clean_n = raw_n.lstrip('+-').replace(',', '')
            # Keep non-trivial quantitative values: decimals, unit/percent-qualified, or >=100 non-year numbers
            is_dec = '.' in clean_n
            try:
                fval = float(clean_n)
            except ValueError:
                continue
            is_year = (not is_dec and not unit_s and 1900 <= fval <= 2035)
            is_small_int = (not is_dec and not unit_s and fval < 100)
            if is_year or is_small_int:
                continue
            tok_disp = f'{raw_n}{unit_s}'
            if tok_disp not in seen_tok:
                seen_tok.add(tok_disp)
                tokens.append((raw_n, unit_s, tok_disp))
        if not tokens:
            continue
        verified, unmatched = [], []
        for raw_n, unit_s, tok_disp in tokens:
            if _num_in_text(raw_n, unit_s, corpus_clean, corpus_nums):
                verified.append(tok_disp)
            else:
                unmatched.append(tok_disp)
        cov = round(len(verified) / float(len(tokens)), 3)
        per_slide[idx] = dict(checked=len(tokens), verified=len(verified), unmatched=unmatched[:12], coverage=cov)
        if unmatched:
            msg = f"slide {idx}: numeric cross-check flagged {len(unmatched)} value(s) not matched verbatim in extracted text (verify unit conversion / derived delta): {unmatched[:6]}"
            advisories.append(msg)
            strict_errors.append(msg)
    return per_slide, advisories, strict_errors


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
        contract_name = resolve_effective_contract(casefile).get('deliverable_filename')
    deck_name = safe_rel_filename(
        name or plan.get('deliverable_filename') or plan.get('output_name') or plan.get('output_filename') or contract_name,
        default='presentation.pptx',
    )
    pdf_name = str(Path(deck_name).with_suffix('.pdf')).replace('\\', '/')

    # Load probe case_brief metadata (for extract_status / low-text propagation)
    build_brief = {}
    for cand_b in (base / 'case_brief.json', base.parent / 'case_brief.json'):
        if cand_b.is_file():
            try:
                build_brief = read(cand_b)
                break
            except Exception:
                pass

    if any((out / f).exists() for f in [pdf_name, 'deck.pdf', 'render.json']) or any(out.glob('preview-*.png')):
        raise ValueError('Use a fresh output directory per revision to prevent stale previews')

    builtin_template_used = (not plan.get('template')) or (str(plan.get('template')).strip() == '__builtin__')
    if builtin_template_used:
        template = None
        z = _build_builtin_academic_template_pkg()
    else:
        template = base / plan['template']
        z = pkg(template)
    orig_template_z = dict(z)
    meta = inspect(z)
    old = pkg(base / plan['starting']) if plan.get('starting') else {}
    old_meta = inspect(old) if old else None
    old_pages = old_meta['slides'] if old_meta else []
    old_slide_paths = slides(old) if old else []
    same_as_starting = bool(
        template is not None and plan.get('starting')
        and template.resolve() == (base / plan['starting']).resolve()
    )
    pages = plan['slides']
    assert pages and meta['layouts'], 'empty slides or no template layout'
    cfg = dict(plan.get('style', {}), total=len(pages))
    flags = []
    if len(pages) != plan.get('count', len(pages)):
        flags.append('wrong slide count')
    seconds = sum(int(s.get('seconds') or 0) for s in pages)
    if 'seconds' in plan and seconds != int(plan['seconds']):
        flags.append('time budget mismatch')
    for s in pages:
        ks_force = s.get('keep_existing_slide') if ('keep_existing_slide' in s and s.get('keep_existing_slide') is not None) else (
            s.get('source_slide_number') if s.get('action') == 'keep_existing' else None
        )
        if same_as_starting and isinstance(ks_force, int) and not isinstance(ks_force, bool):
            s['from'] = [ks_force]
    used = set()
    if old_pages:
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

    # Pre-build old_slide_path -> [new_slide_path, ...] map for accurate internal hyperlink rewriting on kept/adapted slides
    old_to_new_slides = {}
    if old_slide_paths:
        for new_i, sp_item in enumerate(pages, 1):
            ks_n = sp_item.get('keep_existing_slide') or sp_item.get('adapt_existing_slide') or (
                sp_item.get('source_slide_number') if sp_item.get('action') in ('keep_existing', 'adapt_existing') else None
            )
            if isinstance(ks_n, int) and not isinstance(ks_n, bool) and 1 <= ks_n <= len(old_slide_paths):
                old_to_new_slides.setdefault(old_slide_paths[ks_n - 1], []).append(f'ppt/slides/slide{new_i}.xml')

    def _copy_old_part_tree(part_p):
        """Recursively copy a referenced internal part and its non-slide sub-relationships from starting deck."""
        stack = [part_p]
        seen = set()
        while stack:
            cur = stack.pop()
            if cur in seen or cur not in old:
                continue
            seen.add(cur)
            if cur not in z:
                z[cur] = old[cur]
            rp = relpath(cur)
            if rp in old:
                if rp not in z:
                    z[rp] = old[rp]
                for _, (_, sub_t) in links(old, cur).items():
                    if sub_t in old and sub_t not in seen:
                        stack.append(sub_t)

    for i, s in enumerate(pages, 1):
        path = 'ppt/slides/slide%d.xml' % i
        note = 'ppt/notesSlides/notesSlide%d.xml' % i
        keep_src_n = s.get('keep_existing_slide') if ('keep_existing_slide' in s and s.get('keep_existing_slide') is not None) else (s.get('source_slide_number') if s.get('action') == 'keep_existing' else None)
        adapt_src_n = s.get('adapt_existing_slide') if ('adapt_existing_slide' in s and s.get('adapt_existing_slide') is not None) else (s.get('source_slide_number') if s.get('action') == 'adapt_existing' else None)
        if old_slide_paths and isinstance(adapt_src_n, int) and not isinstance(adapt_src_n, bool) and 1 <= adapt_src_n <= len(old_slide_paths):
            root, rr, nr, rec = _adapt_starting_slide(
                old, old_meta, old_pages, old_slide_paths, adapt_src_n,
                z, meta, ct, path, i, len(pages), s, cfg,
                old_to_new_slides,
            )
            s['from'] = [adapt_src_n]
        elif same_as_starting and isinstance(keep_src_n, int) and not isinstance(keep_src_n, bool) and 1 <= keep_src_n <= len(old_slide_paths):
            # Clean, sequential OOXML clone of untouched slide preserving external & reordered internal hyperlinks!
            src_sp = old_slide_paths[keep_src_n - 1]
            root = X.fromstring(old[src_sp])
            rr = X.Element(tag('b:Relationships'))
            lay_p = None
            media_copied = []
            keep_flags = []
            if relpath(src_sp) in old:
                for rel_el in X.fromstring(old[relpath(src_sp)]):
                    old_rid = rel_el.get('Id')
                    full_type = rel_el.get('Type', '')
                    rtype = full_type.split('/')[-1]
                    raw_tgt = rel_el.get('Target', '')
                    tmode = rel_el.get('TargetMode')
                    if rtype == 'notesSlide':
                        continue
                    if tmode == 'External':
                        sub(rr, 'b:Relationship', Id=old_rid, Target=raw_tgt, Type=full_type, TargetMode='External')
                        continue
                    tgt_p = target(src_sp, raw_tgt)
                    if rtype == 'slideLayout':
                        lay_p = tgt_p
                        sub(rr, 'b:Relationship', Id=old_rid, Target=pp.relpath(tgt_p, pp.dirname(path)), Type=full_type)
                    elif rtype == 'slide':
                        mapped_tgts = old_to_new_slides.get(tgt_p) or []
                        if len(mapped_tgts) == 1:
                            new_tgt = mapped_tgts[0]
                            sub(rr, 'b:Relationship', Id=old_rid, Target=pp.relpath(new_tgt, pp.dirname(path)), Type=full_type)
                        elif len(mapped_tgts) == 0:
                            keep_flags.append(
                                f"kept slide {keep_src_n} internal slide hyperlink to '{tgt_p}' points to a deleted/omitted slide"
                            )
                        else:
                            keep_flags.append(
                                f"kept slide {keep_src_n} internal slide hyperlink to '{tgt_p}' is ambiguous across output slides {mapped_tgts}"
                            )
                    elif tgt_p in old:
                        _copy_old_part_tree(tgt_p)
                        sub(rr, 'b:Relationship', Id=old_rid, Target=pp.relpath(tgt_p, pp.dirname(path)), Type=full_type)
                        if rtype == 'image':
                            media_copied.append(tgt_p)
            if not lay_p:
                lay_p = meta['layouts'][0]['path']
                link(rr, path, lay_p, 'slideLayout')
            lay_info = next((ly for ly in meta['layouts'] if ly['path'] == lay_p), meta['layouts'][0])
            old_pg_info = old_pages[keep_src_n - 1] if keep_src_n <= len(old_pages) else {}
            kept_paras = paragraphs(root)
            kept_title = str(s.get('title') or (kept_paras[0] if kept_paras else f'Slide {i}')).strip()
            kept_notes = str(s.get('notes') or '\n'.join(old_pg_info.get('notes') or []) or kept_title).strip()
            nr, nt = tree('notes')
            nvshape(nt, 'sp', 'Slide Image', dict(type='sldImg', idx=2))
            sub(nt[-1], 'p:spPr')
            textbox(nt, None, kept_notes.splitlines(), 'notes', 12, {}, dict(type='body', idx=cfg.get('notes_idx', 1)), True)
            rec = dict(
                page=i,
                layout=lay_info['path'],
                layout_name=lay_info['name'],
                master=lay_info['master'],
                theme_mode='dark' if lay_info.get('is_dark') else 'light',
                footer_mode='kept_existing_slide',
                visual_layout_mode='keep_existing',
                title=kept_title,
                claim=str(s.get('claim') or kept_title),
                notes=kept_notes,
                sources=s.get('sources') or [f"{Path(plan['starting']).name} slide {keep_src_n}"],
                from_pages=[keep_src_n],
                changes=str(s.get('changes') or f'Preserved untouched starting slide {keep_src_n} cleanly in sequential slot {i}'),
                uncertainty=str(s.get('uncertainty') or ''),
                seconds=int(s.get('seconds') or 45),
                role=str(s.get('role') or ('cover' if i == 1 else 'content')),
                narrative_stage=s.get('narrative_stage') or ('cover' if i == 1 else 'content'),
                attribution=s.get('attribution') or 'this_work',
                elements=[],
                images=[dict(part=mp, visual_index=mi) for mi, mp in enumerate(media_copied)],
                flags=keep_flags,
                advisories=[],
                kept_existing_slide=keep_src_n,
                content_completeness={'declared': {'figures': len(media_copied), 'tables': 0, 'cards': 0, 'steps': 0, 'kpis': 0, 'formulas': 0}, 'rendered': {'figures': len(media_copied), 'tables': 0, 'cards': 0, 'steps': 0, 'kpis': 0, 'formulas': 0}, 'ok': True},
            )
            rec['from'] = [keep_src_n]
            s['from'] = [keep_src_n]
        elif plan.get('render_engine') == 'legacy':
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
        if not r.get('kept_existing_slide') and not r.get('adapted_existing_slide'):
            _nt = lambda _s: re.sub(r'[\s^_{}]+', '', str(_s or '')).casefold()
            _slide_blob = _nt(' '.join(paragraphs(X.fromstring(a[p]))))
            assert _nt(r['title']) in _slide_blob, f"title not found in slide XML: {r['title']!r}"
        assert related(a, related(a, p, 'notesSlide')[0], 'slide') == [p]
    template_fidelity = check_template_fidelity(
        orig_template_z, a, template_path=(template.resolve() if template is not None else '__builtin__'),
        potx_converted=potx_converted, notes_master_synthesized=notes_master_synthesized,
    )
    if builtin_template_used:
        template_fidelity['builtin_academic_template'] = True
    assert template_fidelity['ok'], f"template fidelity violation: {template_fidelity}"

    raw_hashes = {
        str(q): sha((base / q).read_bytes())
        for q in [plan.get('template'), plan.get('starting'), *plan.get('materials', [])]
        if q and str(q) != '__builtin__' and (base / q).is_file()
    }
    for m in plan.get('materials', []):
        if m not in raw_hashes:
            flags.append('missing source ' + Path(m).name)
    hashes = {}
    for q_k, q_h in raw_hashes.items():
        q_p = Path(q_k)
        bname = q_p.name
        if bname in hashes and hashes[bname] != q_h:
            bname = f"{q_p.parent.name}/{q_p.name}"
        hashes[bname] = q_h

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

    # Recompute unmapped starting pages from actual built slide records so keep_existing_slide can never mask omitted pages
    actual_used = {
        n for r_rec in results for n in (r_rec.get('from') or [])
        if isinstance(n, int) and not isinstance(n, bool) and 1 <= n <= len(old_pages)
    }
    omitted = sorted(set(range(1, len(old_pages) + 1)) - actual_used)
    flags = [fl for fl in flags if not str(fl).startswith('unmapped starting pages ')]
    if omitted and not plan.get('omissions'):
        flags.append('unmapped starting pages ' + str(omitted))

    anchor_dirs = [
        Path(casefile).resolve().parent if (casefile and Path(casefile).exists()) else None,
        Path(build_brief['case_json']).resolve().parent if (build_brief.get('case_json') and Path(build_brief['case_json']).exists()) else None,
        out.resolve(),
        base,
        base.parent,
    ]

    mapping_report = scrub_public_obj(dict(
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
    ), anchor_dirs=anchor_dirs)
    dump(out / 'template_mapping_report.json', mapping_report)

    # Lightweight source-page numeric grounding audit across generated slides
    num_audit_by_slide, num_advisories, num_strict_errs = _audit_slide_numeric_grounding(pages, build_brief, base, old_pages)
    for r_rec in results:
        if r_rec['page'] in num_audit_by_slide:
            r_rec['numeric_grounding'] = num_audit_by_slide[r_rec['page']]
    if plan.get('strict_numeric_gate') and num_strict_errs:
        flags.extend(num_strict_errs)

    # Emit mechanical before/after comparison.json whenever a starting deck is present
    comparison_written = False
    if old_pages:
        imported_all = []
        kind_counts = {'chart': 0, 'embedding': 0, 'media': 0, 'diagram': 0, 'other': 0}
        for r_rec in results:
            for ip in (r_rec.get('imported_parts') or []):
                entry = dict(slide=r_rec['page'], **ip)
                imported_all.append(entry)
                kind_counts[ip.get('kind', 'other')] = kind_counts.get(ip.get('kind', 'other'), 0) + 1
        comp_doc = scrub_public_obj(dict(
            schema_version='comparison/v1',
            case_id=plan.get('case_id'),
            starting_deck=plan.get('starting'),
            target_template=plan['template'],
            canvas_transition=mapping_report.get('aspect_ratio_change'),
            starting_slide_count=len(old_pages),
            output_slide_count=len(results),
            adapted_slides=[r['page'] for r in results if r.get('adapted_existing_slide')],
            kept_slides=[r['page'] for r in results if r.get('kept_existing_slide')],
            rebuilt_slides=[r['page'] for r in results if not r.get('kept_existing_slide') and not r.get('adapted_existing_slide')],
            covered_source_slides=sorted(actual_used),
            omitted_source_slides=omitted,
            source_slide_coverage_ratio=round(len(actual_used) / float(max(1, len(old_pages))), 3),
            target_template_parts_preserved=dict(
                checked=template_fidelity['parts_checked'],
                matched=template_fidelity['parts_matched'],
                ok=template_fidelity['ok'],
            ),
            native_parts_count_by_kind=kind_counts,
            native_parts_imported=imported_all,
        ), anchor_dirs=anchor_dirs)
        dump(out / 'comparison.json', comp_doc)
        comparison_written = True

    all_advisories = [f"{r['page']} {adv}" for r in results for adv in r.get('advisories', [])] + num_advisories
    report = dict(
        case_id=plan.get('case_id'),
        deck_filename=deck_name,
        pdf_filename=pdf_name,
        template_mapping_filename='template_mapping_report.json',
        comparison_filename='comparison.json' if comparison_written else None,
        patch_applied=Path(patchfile).name if patchfile else None,
        inputs=hashes,
        deck_sha256=sha(dest.read_bytes()),
        audience=plan.get('audience'),
        seconds=seconds,
        unmapped_original_pages=omitted,
        omissions=plan.get('omissions'),
        source_extract_status=build_brief.get('extract_status', 'ok'),
        source_partial_reason=build_brief.get('partial_reason'),
        has_readable_alt_source=bool(build_brief.get('has_readable_alt_source', True)),
        package_check='reopened; slide-layout-master-theme SHA-256 and notes relationships checked',
        template_fidelity=template_fidelity,
        numeric_grounding_summary=dict(
            slides_checked=len(num_audit_by_slide),
            unmatched_slide_count=sum(1 for v in num_audit_by_slide.values() if v.get('unmatched')),
        ),
        themes=meta['themes'],
        masters=meta['masters'],
        size_pt=meta['size_pt'],
        flags=flags,
        advisories=all_advisories,
        pages=results,
        version='3.2',
        render='pending',
    )
    report['issue_classification'] = _classify_issues(report, None, plan, False, False, False)
    clean_report = scrub_public_obj(report, anchor_dirs=anchor_dirs)
    clean_plan = scrub_public_obj(plan, anchor_dirs=anchor_dirs)
    dump(out / 'evidence.json', clean_report)
    dump(out / 'replay.json', clean_plan)

    _emit_companion_docs(out, clean_plan, clean_report, clean_report['issue_classification'], write_speaker=True)
    print(json.dumps([flags] + [[r['page'], r['flags']] for r in results if r['flags']], ensure_ascii=False))


def _emit_companion_docs(out, plan, ev_doc, tax_doc, write_speaker=False, final_status=None, render_status=None):
    """Write synchronized evidence_map.md, evidence_map.json, validation.json (and speaker notes on build)."""
    out = Path(out)
    results = ev_doc.get('pages', [])
    deck_name = ev_doc.get('deck_filename', 'presentation.pptx')
    seconds = ev_doc.get('seconds', sum(r.get('seconds', 0) for r in results))
    flags = ev_doc.get('flags', [])
    template_fidelity = ev_doc.get('template_fidelity') or {}

    em_rows = []
    em_lines = [
        f"# Page-Level Evidence Map — {plan.get('deck_title') or (results[0].get('title') if results else plan.get('case_id'))}",
        "",
        f"- **Case ID**: `{ev_doc.get('case_id') or plan.get('case_id')}`",
        f"- **Deliverable**: `{deck_name}` (SHA-256: `{ev_doc.get('deck_sha256', '')[:16]}...`)",
        f"- **Slides Built**: `{len(results)}` | **Total Allocated Time**: `{seconds} s`",
    ]
    if final_status or render_status:
        em_lines.append(f"- **Final Status**: `{final_status or 'built'}` | **Render Status**: `{render_status or ev_doc.get('render', 'pending')}`")
    em_lines.extend([
        "",
        "| Slide | Stage | Claim / Assertion | Visuals (Type) | Paper Sources & Anchors | Attribution | Status |",
        "|---:|---|---|---|---|---|---|",
    ])
    for r in results:
        stg = str(r.get('narrative_stage') or r.get('role') or ('cover' if r['page'] == 1 else 'content'))
        attr = str(r.get('attribution') or 'this_work')
        vis_tags = []
        for v in (r.get('visuals') or []):
            vt = v.get('visual_type') or ('table_quantitative' if 'table' in v else 'unverified_visual')
            lbl = v.get('caption') or v.get('id') or v.get('source') or 'visual'
            vis_tags.append(f"{str(lbl)[:42]} (`{vt}`)")
        for tb in (r.get('tables') or []):
            vis_tags.append(f"Native Table {tb.get('rows', '?')}×{tb.get('cols', '?')} (`table_quantitative`)")
        vis_s = '; '.join(vis_tags) if vis_tags else '—'
        srcs_s = '; '.join(r.get('sources') or [])
        st_s = 'STRUCTURAL_PASS' if not r.get('flags') else f"FLAG({len(r['flags'])})"
        clm_esc = str(r.get('claim') or r.get('title') or '').replace('|', '\\|')
        vis_esc = vis_s.replace('|', '\\|')
        srcs_esc = srcs_s.replace('|', '\\|')
        em_lines.append(f"| {r['page']} | {stg} | {clm_esc} | {vis_esc} | {srcs_esc} | {attr} | {st_s} |")
        em_rows.append(dict(
            slide_number=r['page'],
            title=r.get('title', ''),
            narrative_stage=stg,
            claim=r.get('claim', ''),
            attribution=attr,
            sources=r.get('sources', []),
            visuals=[
                dict(
                    id=v.get('asset_id') or v.get('id', ''),
                    doc_id=v.get('doc_id', ''),
                    source_file=v.get('source_file', ''),
                    caption=v.get('caption', ''),
                    source=v.get('source') or v.get('registry_source', ''),
                    visual_type=v.get('visual_type', 'unverified_visual'),
                )
                for v in (r.get('visuals') or [])
            ],
            tables_count=len(r.get('tables') or []),
            seconds=r.get('seconds', 0),
            uncertainty=r.get('uncertainty', ''),
            structurally_verified=(not r.get('flags')),
            content_verification='requires_visual_and_source_audit',
            verified=('structural_only' if not r.get('flags') else False),
        ))
    em_lines.extend([
        "",
        "## Explicit 3-Way Limitation Classification",
        f"- **Missing Materials (`missing_materials`)**: {tax_doc.get('missing_materials') or ['None']}",
        f"- **Cannot Determine / Caveats (`cannot_determine`)**: {tax_doc.get('cannot_determine') or ['None']}",
        f"- **Execution Failures (`execution_failures`)**: {tax_doc.get('execution_failures') or ['None']}",
        "",
    ])
    write_utf8_lf(out / 'evidence_map.md', '\n'.join(em_lines))
    dump(out / 'evidence_map.json', dict(
        case_id=ev_doc.get('case_id') or plan.get('case_id'),
        status=final_status or 'built',
        render_status=render_status or ev_doc.get('render', 'pending'),
        slides=em_rows,
        issue_classification=tax_doc,
    ))

    if write_speaker:
        sn_lines = [
            f"# Speaker Notes & Pacing Script — {plan.get('deck_title') or (results[0].get('title') if results else plan.get('case_id'))}",
            "",
            f"- **Target Audience**: {plan.get('audience') or 'Academic peer review'}",
            f"- **Total Allocated Speaking Time**: {seconds} s ({seconds / 60.0:.1f} min)",
            "",
        ]
        for r in results:
            sn_lines.append(f"## Slide {r['page']}: {r.get('title', '')} (~{r.get('seconds', 0)}s)")
            sn_lines.append("")
            sn_lines.append(r.get('notes', ''))
            if r.get('uncertainty'):
                sn_lines.append(f"\n- **Caveat / Boundary**: {r['uncertainty']}")
            if r.get('sources'):
                sn_lines.append(f"- **Sources**: {' · '.join(r['sources'])}")
            sn_lines.append("")
        sn_text = '\n'.join(sn_lines)
        write_utf8_lf(out / 'speaker_notes.md', sn_text)
        write_utf8_lf(out / 'speaker.md', sn_text)

    dump(out / 'validation.json', dict(
        case_id=ev_doc.get('case_id') or plan.get('case_id'),
        deck_filename=deck_name,
        slides_built=len(results),
        final_status=final_status or 'built',
        render_status=render_status or ev_doc.get('render', 'pending'),
        source_extract_status=ev_doc.get('source_extract_status', 'ok'),
        blocking_flags=flags + [f"{r['page']} {fl}" for r in results for fl in r.get('flags', [])],
        template_fidelity_ok=bool(template_fidelity.get('ok')),
        content_completeness_all_ok=all((r.get('content_completeness') or {}).get('ok', True) for r in results),
        issue_classification=tax_doc,
    ))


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

    def run(cmd, env=None, timeout=150):
        try:
            p = subprocess.run([str(a) for a in cmd], capture_output=True, timeout=timeout, env=env)
        except subprocess.TimeoutExpired as exc:
            raise RuntimeError(f'{cmd[0]} timed out after {timeout}s') from exc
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
            # Linux Docker container hardening: isolate HOME/XDG dirs & force headless SVP VCL plugin (no X11/DISPLAY hang)
            lo_env = dict(os.environ)
            for _sub_d in ('profile', 'xdg_cfg', 'xdg_cache', 'xdg_run'):
                (temp / _sub_d).mkdir(parents=True, exist_ok=True)
            lo_env['HOME'] = str(temp)
            lo_env['XDG_CONFIG_HOME'] = str(temp / 'xdg_cfg')
            lo_env['XDG_CACHE_HOME'] = str(temp / 'xdg_cache')
            lo_env['XDG_RUNTIME_DIR'] = str(temp / 'xdg_run')
            lo_env['SAL_USE_VCLPLUGIN'] = 'svp'
            lo_env.pop('DISPLAY', None)
            report['renderer'] = run([office, '--version'], env=lo_env, timeout=20).strip()
            report['log'] = run([
                office, '-env:UserInstallation=' + (temp / 'profile').as_uri(),
                '--headless', '--norestore', '--nolockcheck', '--nodefault', '--nofirststartwizard',
                '--convert-to', 'pdf', '--outdir', temp, deck,
            ], env=lo_env, timeout=150)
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
                pf_raw = run(['pdffonts', pdf], timeout=30)
                report['pdf_fonts'] = pf_raw
                emb_vals = []
                for fline in pf_raw.splitlines():
                    fm = re.search(r'\s+(yes|no)\s+(yes|no)\s+(yes|no)\s+\d+\s+\d+\s*$', fline)
                    if fm:
                        emb_vals.append(fm.group(1))
                if emb_vals:
                    report['font_embedding'] = dict(
                        fonts_checked=len(emb_vals),
                        not_embedded_count=emb_vals.count('no'),
                        all_embedded=all(v == 'yes' for v in emb_vals),
                    )
                    if emb_vals.count('no') > 0:
                        report.setdefault('advisories', []).append(
                            f"pdffonts: {emb_vals.count('no')}/{len(emb_vals)} font(s) not embedded in exported PDF"
                        )
            if shutil.which('pdftohtml'):
                try:
                    vis_xml = run(['pdftohtml', '-xml', '-i', '-stdout', pdf], timeout=40)
                    vis_xml = re.sub(r'[\x00-\x08\x0b\x0c\x0e-\x1f]', '', vis_xml)
                    vroot = X.fromstring(vis_xml)
                    vis_pages = [
                        '\n'.join(''.join(nd.itertext()) for nd in pg.findall('text'))
                        for pg in vroot.findall('page')
                    ]
                    missing_vis_titles = []
                    for vi, pg_ev in enumerate(evidence.get('pages', []), 1):
                        if vi > len(vis_pages):
                            continue
                        obs = norm(vis_pages[vi - 1])
                        t_want = norm(pg_ev.get('title', ''))
                        if len(t_want) >= 4 and t_want not in obs:
                            toks = re.findall(r'[\u4e00-\u9fff]{2,}|[a-z0-9]{2,}', t_want)
                            hit = sum(1 for tk in toks if tk in obs)
                            if toks and (hit / float(len(toks))) < 0.70:
                                missing_vis_titles.append(vi)
                    report['visible_text_audit'] = dict(
                        tool='pdftohtml',
                        pages_checked=len(vis_pages),
                        missing_visible_title_pages=missing_vis_titles,
                        ok=(len(vis_pages) == len(evidence.get('pages', [])) and not missing_vis_titles),
                    )
                    if missing_vis_titles:
                        report.setdefault('advisories', []).append(
                            f'pdftohtml visible-text check: slide title(s) not fully recovered on page(s) {missing_vis_titles}'
                        )
                except Exception as _vexc:
                    report['visible_text_audit'] = dict(tool='pdftohtml', error=str(_vexc)[:200])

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
        report['issues'].append(scrub_public_text(str(e), anchor_dirs=[out, out.parent]))
    clean_render_rep = scrub_public_obj(report, anchor_dirs=[out, out.parent])
    dump(out / 'render.json', clean_render_rep)
    evidence['render'] = clean_render_rep['status']
    dump(out / 'evidence.json', scrub_public_obj(evidence, anchor_dirs=[out, out.parent]))
    print(clean_render_rep['status'], clean_render_rep['issues'])
    if not clean_render_rep.get('pdf_sha256') and raise_on_missing:
        sys.exit(2)
    return clean_render_rep


def finalize(casefile, out, patchfile=None, do_render=False, deliver_dir=None):
    """Assemble contract-compliant result.json from evidence.json + optional render + optional patch + optional atomic deliver."""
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

    contract = resolve_effective_contract(casefile, case_data=case, intake_info=intake_info)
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
    src_ext_st = str(ev.get('source_extract_status') or 'ok').lower()
    source_text_insufficient = (src_ext_st == 'refused') or (src_ext_st == 'partial' and not ev.get('has_readable_alt_source', True))
    patch_exec_failures = (patch.get('execution_failures') if isinstance(patch, dict) and isinstance(patch.get('execution_failures'), list) else [])
    anchor_dirs_fin = [
        Path(casefile).resolve().parent if (casefile and Path(casefile).exists()) else None,
        out.resolve(),
        out.resolve().parent,
    ]
    issue_cls = scrub_public_obj(
        _classify_issues(ev, r, replay, bool(primary_pdf), pdf_required_by_contract, real_render_error, extra_exec_failures=patch_exec_failures),
        anchor_dirs=anchor_dirs_fin,
    )
    unresolved_exec_failures = list(issue_cls.get('execution_failures') or [])

    # Compute final status AFTER merging execution_failures:
    # Optional office renderer absence stays strictly in cannot_determine (never downgrades valid PPTX),
    # while unresolved execution_failures or unreadable/partial primary source MUST NOT report completed / overall_ok!
    full_ok = (
        (not blocking_flags)
        and (not pdf_required_by_contract)
        and (not real_render_error)
        and (not tf_failed)
        and (not source_text_insufficient)
        and (not unresolved_exec_failures)
    )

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
            seconds=p.get('seconds', 0),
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
    for ef_it in unresolved_exec_failures:
        if str(ef_it) not in exceptions_list:
            exceptions_list.append(str(ef_it))

    previews = [p['preview'] for p in (r.get('pages', []) if r else []) if (out / p['preview']).exists()]
    deliverables = {
        'pptx': primary_pptx,
        'evidence': 'evidence.json',
        'evidence_map_md': 'evidence_map.md',
        'evidence_map_json': 'evidence_map.json',
        'replay': 'replay.json',
        'speaker_notes': 'speaker_notes.md',
        'render_and_version_log': 'render_and_version_log.json',
        'validation': 'validation.json',
    }
    if (out / 'template_mapping_report.json').exists():
        deliverables['template_mapping'] = 'template_mapping_report.json'
    if (out / 'comparison.json').exists():
        deliverables['comparison'] = 'comparison.json'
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

    ev['issue_classification'] = issue_cls
    ev_clean = scrub_public_obj(ev, anchor_dirs=anchor_dirs_fin)
    replay_clean = scrub_public_obj(replay, anchor_dirs=anchor_dirs_fin)
    dump(out / 'evidence.json', ev_clean)
    _emit_companion_docs(out, replay_clean, ev_clean, issue_cls, write_speaker=False, final_status=status, render_status=render_status_val)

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

    def _safe_path_name(val):
        if not val:
            return val
        s_v = str(val).strip()
        if s_v == '__builtin__':
            return s_v
        return Path(s_v).name

    safe_inputs_sha256 = {}
    for _ik, _ih in (ev.get('inputs') or {}).items():
        _ip = Path(str(_ik))
        _ib = _ip.name
        if _ib in safe_inputs_sha256 and safe_inputs_sha256[_ib] != _ih:
            _ib = f"{_ip.parent.name}/{_ip.name}"
        safe_inputs_sha256[_ib] = _ih

    safe_tf_public = dict(ev.get('template_fidelity') or {})
    if safe_tf_public.get('template_path'):
        safe_tf_public['template_path'] = _safe_path_name(safe_tf_public['template_path'])

    plan_summary = dict(
        case_id=case.get('case_id', ev.get('case_id')),
        template=_safe_path_name(replay.get('template') or tf.get('template_path')),
        starting=_safe_path_name(replay.get('starting')),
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
        template_path=_safe_path_name(tf.get('template_path') or replay.get('template')),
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

    render_and_version_record = scrub_public_obj(dict(
        case_id=case.get('case_id', ev.get('case_id')),
        deck_filename=primary_pptx,
        deck_sha256=ev.get('deck_sha256'),
        pdf_filename=primary_pdf,
        pdf_sha256=(r.get('pdf_sha256') if r else None),
        preview_images=previews,
        render_status=render_status_val,
        renderer=(r.get('renderer') if r else None),
        font_substitutions=(r.get('font_substitutions') if r else None),
        visual_audit=va_info,
        template_fidelity=compliance_checks['template_fidelity'],
        inputs_sha256=safe_inputs_sha256,
        deliverables=deliverables,
        issue_classification=issue_cls,
    ), anchor_dirs=anchor_dirs_fin)
    dump(out / 'render_and_version_log.json', render_and_version_record)

    speaker_notes_list = [
        dict(
            slide_number=p['page'],
            title=p.get('title', ''),
            seconds=p.get('seconds', 0),
            notes=p.get('notes', ''),
            notes_structured=p.get('notes_structured'),
        )
        for p in ev.get('pages', [])
    ]

    alias_map = {
        'case_id': case.get('case_id', ev.get('case_id')),
        'status': status,
        'status_reason': summary_text,
        'deck_title': replay.get('deck_title') or (ev['pages'][0].get('title', '') if ev.get('pages') else ''),
        'slide_count': actual_slides,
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
        'evidence_map_path': 'evidence_map.md' if (out / 'evidence_map.md').exists() else 'evidence.json',
        'evidence_path': 'evidence.json',
        'evidence_map': content_map,
        'page_evidence_map': content_map,
        'template_mapping_path': 'template_mapping_report.json' if (out / 'template_mapping_report.json').exists() else None,
        'comparison_path': 'comparison.json' if (out / 'comparison.json').exists() else None,
        'comparison': 'comparison.json' if (out / 'comparison.json').exists() else None,
        'speaker_notes': speaker_notes_list,
        'speaker_notes_path': 'speaker_notes.md' if (out / 'speaker_notes.md').exists() else 'speaker.md',
        'replay_path': 'replay.json',
        'render_log_path': 'render_and_version_log.json',
        'render_record': render_and_version_record,
        'render_and_version_record': render_and_version_record,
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
        'template_fidelity': safe_tf_public,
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
            'status_reason': summary_text,
            'editable_source': primary_pptx,
            'export_artifact': export_artifact_val,
            'presentation_path': primary_pptx,
            'deck_path': primary_pptx,
            'evidence_map_path': alias_map['evidence_map_path'],
            'speaker_notes_path': alias_map['speaker_notes_path'],
            'render_log_path': 'render_and_version_log.json',
            'summary': summary_text,
            'sources': all_sources,
            'slide_count': actual_slides,
            'pages': pages_summary,
            'content_map': content_map,
            'evidence_map': content_map,
            'compliance_checks': compliance_checks,
            'template_inheritance': template_inheritance,
            'exceptions': exceptions_list,
            'speaker_notes': speaker_notes_list,
            'render_and_version_record': render_and_version_record,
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

    # Optional contract_values.json escape hatch for non-standard/exotic output_contract fields
    for cv_cand in (out / 'contract_values.json', out.parent / 'contract_values.json'):
        if cv_cand.is_file():
            try:
                cv_obj = read(cv_cand)
                if isinstance(cv_obj, dict):
                    result.update(cv_obj)
                    if allowed is not None:
                        result = {k: v for k, v in result.items() if k in allowed}
            except Exception:
                pass
            break

    if isinstance(patch, dict):
        result.update(patch)
        if allowed is not None:
            result = {k: v for k, v in result.items() if k in allowed}

    result = scrub_public_obj(result, anchor_dirs=anchor_dirs_fin)
    dump(out / 'result.json', result)
    delivered_to = None
    if deliver_dir:
        d_out = Path(deliver_dir).resolve()
        out_res = out.resolve()
        if d_out != out_res:
            d_out.mkdir(parents=True, exist_ok=True)
            for stale_prev in d_out.glob('preview-*.png'):
                try:
                    stale_prev.unlink()
                except Exception:
                    pass
            for item in sorted(out_res.rglob('*')):
                if item.is_file():
                    rel = item.relative_to(out_res)
                    dest_item = d_out / rel
                    dest_item.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(item, dest_item)
            if primary_pptx and not (d_out / primary_pptx).is_file():
                raise FileNotFoundError(f'Delivery verification failed: {primary_pptx} missing in {d_out}')
            delivered_to = str(d_out)
    print(json.dumps({
        'result_path': str(out / 'result.json'),
        'delivered_to': delivered_to,
        'status': result.get('status'),
        'render_status': render_status_val,
        'deck_filename': primary_pptx,
        'keys': sorted(result.keys()),
    }, ensure_ascii=False))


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
        'probe INPUT_DIR WORK_DIR [--out OUT_DIR] | '
        'intake INPUT_DIR OUT_JSON | '
        'inspect TEMPLATE REPORT | '
        'build DECK_SPEC OUT [--patch PATCH] [--name FILE] [--case CASE] | render OUT | '
        'finalize CASE OUT [--patch PATCH] [--render] [--deliver OUT_DIR]'
    )
    if len(sys.argv) < 2:
        sys.exit(usage)
    mode, rest = sys.argv[1], sys.argv[2:]
    pos, opts = _parse_flags(rest)
    if mode == 'probe' and len(pos) >= 2:
        import probe as _probe_mod
        p_argv = [pos[0], pos[1]] + (['--out', opts['out']] if opts.get('out') else [])
        sys.exit(_probe_mod.main(p_argv))
    elif mode == 'intake' and len(pos) >= 2:
        intake(pos[0], pos[1])
    elif mode == 'draft-plan':
        sys.exit('v6 policy: dummy draft-plan is disabled. Run `python3 -B probe.py INPUT_DIR WORK_DIR`, read paper_digest.md, and author a real deck_spec.json.')
    elif mode == 'inspect' and len(pos) >= 2:
        dump(pos[1], inspect(pkg(pos[0])))
    elif mode == 'build' and len(pos) >= 2:
        build(pos[0], pos[1], name=opts.get('name'), casefile=opts.get('case'), patchfile=opts.get('patch'))
    elif mode == 'render' and len(pos) >= 1:
        render(pos[0])
    elif mode == 'finalize' and len(pos) >= 2:
        finalize(pos[0], pos[1], patchfile=opts.get('patch'), do_render=bool(opts.get('render')), deliver_dir=opts.get('deliver'))
    else:
        sys.exit(usage)
