"""Inspect, recompose, finalize and audit academic OOXML presentations. Python >= 3.9 stdlib only."""
import sys, json, re, math, hashlib, zipfile, posixpath as pp, shutil, subprocess, tempfile, fnmatch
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
    'required', 'required_keys', 'required_fields', 'fields', 'properties',
    'expected_files', 'expected_artifacts', 'output_files', 'artifacts', 'files',
    'deliverable_filename', 'output_filename', 'filename', 'pptx_filename',
    'schema', 'type', 'additionalProperties', 'allowed_top_level_keys', 'allowed_keys',
    'status_enum', 'allowed_statuses', 'description', 'title', 'notes', 'version',
    'format', '$schema', 'definitions', '$defs', 'minItems', 'items', 'const', 'enum',
}
CONTRACT_CONTAINER_KEYS = {'required', 'required_keys', 'required_fields', 'fields', 'properties', 'schema'}
ENV_PARTIAL_HINTS = ('missing office renderer', 'no pdftoppm', 'no pdftotext', 'libreoffice', 'soffice')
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
        # Unwrap nested schema if present
        sources = [spec]
        if isinstance(spec.get('schema'), dict):
            sources.append(spec['schema'])

        for src in sources:
            if isinstance(src.get('properties'), dict):
                for pk, pv in src['properties'].items():
                    if pk not in CONTRACT_META_KEYS:
                        properties[pk] = pv if isinstance(pv, dict) else {'type': str(pv)}
            for ck in ('required', 'required_keys', 'required_fields', 'fields'):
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
            elif src.get('additionalProperties') is False and properties:
                allowed_keys = set(properties.keys()) | set(required_keys) | {'case_id'}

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


def compose(z, meta, path, s, i, cfg, base, old):
    W, H = meta['size_pt']
    flags = []
    advisories = []
    visuals = s.get('visuals', [])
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
    for j, v in enumerate(visuals):
        x, y, w, h = region
        cols = s.get('cols', min(2, len(visuals)))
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
        footer_mode=footer_mode, elements=records, images=images,
        flags=list(dict.fromkeys(flags)), advisories=list(dict.fromkeys(advisories)),
        **{
            k: s[k] for k in
            ('title', 'body', 'claim', 'notes', 'sources', 'uncertainty', 'changes', 'from', 'seconds', 'visuals', 'role')
            if k in s
        },
    )
    if tables_meta:
        rec['tables'] = tables_meta
    return root, rels, nr, rec


# ---------------------------------------------------------------------------
# Build, Render, Finalize
# ---------------------------------------------------------------------------

def build(planfile, out, name=None, casefile=None):
    plan = read(planfile)
    base = Path(planfile).resolve().parent
    out = Path(out)
    out.mkdir(parents=True, exist_ok=True)

    contract_name = None
    if casefile:
        contract_name = parse_contract(read(casefile)).get('deliverable_filename')
    deck_name = safe_rel_filename(
        name or plan.get('deliverable_filename') or plan.get('output_name') or plan.get('output_filename') or contract_name,
        default='deck.pptx',
    )
    pdf_name = str(Path(deck_name).with_suffix('.pdf')).replace('\\', '/')

    if any((out / f).exists() for f in [pdf_name, 'deck.pdf', 'render.json']) or any(out.glob('preview-*.png')):
        raise ValueError('Use a fresh output directory per revision to prevent stale previews')

    template = base / plan['template']
    z = pkg(template)
    meta = inspect(z)
    old = pkg(base / plan['starting']) if plan.get('starting') else {}
    old_pages = inspect(old)['slides'] if old else []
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
    for e in ct:
        if e.get('PartName') == '/' + P:
            e.set('ContentType', 'application/vnd.openxmlformats-officedocument.presentationml.presentation.main+xml')

    def register(path, kind):
        if not any(e.get('PartName') == '/' + path for e in ct):
            sub(ct, 'c:Override', PartName='/' + path, ContentType='application/vnd.openxmlformats-officedocument.presentationml.' + kind + '+xml')

    for ext, mime in [('png', 'image/png'), ('jpg', 'image/jpeg')]:
        if not any(e.get('Extension') == ext for e in ct):
            sub(ct, 'c:Default', Extension=ext, ContentType=mime)

    nm = related(z, P, 'notesMaster')
    if not nm:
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

    results = []
    for i, s in enumerate(pages, 1):
        path = 'ppt/slides/slide%d.xml' % i
        note = 'ppt/notesSlides/notesSlide%d.xml' % i
        root, rr, nr, rec = compose(z, meta, path, s, i, cfg, base, old)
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

    # Independent package verification
    a = pkg(dest)
    assert len(slides(a)) == len(results)
    for p, r in zip(slides(a), results):
        assert related(a, p, 'slideLayout') == [r['layout']] and related(a, r['layout'], 'slideMaster') == [r['master']]
        for part in [r['layout'], r['master'], *related(a, r['master'], 'theme')]:
            assert a[part] == z[part]
        assert r['title'] in paragraphs(X.fromstring(a[p]))
        assert related(a, related(a, p, 'notesSlide')[0], 'slide') == [p]

    hashes = {
        str(q): sha((base / q).read_bytes())
        for q in [plan['template'], plan.get('starting'), *plan.get('materials', [])]
        if q and (base / q).is_file()
    }
    for m in plan.get('materials', []):
        if m not in hashes:
            flags.append('missing source ' + m)

    all_advisories = [f"{r['page']} {adv}" for r in results for adv in r.get('advisories', [])]
    report = dict(
        case_id=plan.get('case_id'),
        deck_filename=deck_name,
        pdf_filename=pdf_name,
        inputs=hashes,
        deck_sha256=sha(dest.read_bytes()),
        audience=plan.get('audience'),
        seconds=seconds,
        unmapped_original_pages=omitted,
        omissions=plan.get('omissions'),
        package_check='reopened; slide-layout-master and notes relationships checked',
        themes=meta['themes'],
        masters=meta['masters'],
        size_pt=meta['size_pt'],
        flags=flags,
        advisories=all_advisories,
        pages=results,
        version='2.0',
        render='pending',
    )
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


def render(out):
    out = Path(out).resolve()
    evidence = read(out / 'evidence.json')
    deck_name = evidence.get('deck_filename', 'deck.pptx')
    pdf_name = evidence.get('pdf_filename', str(Path(deck_name).with_suffix('.pdf')).replace('\\', '/'))
    deck = out / deck_name
    if not deck.exists():
        raise FileNotFoundError(f'Deck not found: {deck}')
    if sha(deck.read_bytes()) != evidence['deck_sha256']:
        raise ValueError('Deck changed. Rebuild from updated plan.')

    report = {
        'status': 'partial',
        'deck_filename': deck_name,
        'pdf_filename': pdf_name,
        'deck_sha256': evidence['deck_sha256'],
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
                raise RuntimeError('missing office renderer')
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

            # Text and image parity check: prefer pdftotext, fall back to PyMuPDF (fitz)
            text = None
            if shutil.which('pdftotext'):
                text = run(['pdftotext', '-layout', pdf, '-']).split('\f')
                if text and not text[-1].strip():
                    text.pop()
            else:
                try:
                    import fitz  # type: ignore
                    doc = fitz.open(str(pdf))
                    text = [pg.get_text('text') for pg in doc]
                    doc.close()
                except Exception:
                    report['issues'].append('no pdftotext: compare visible text manually')

            if text is not None:
                if len(text) != len(evidence['pages']):
                    report['issues'].append('extracted page count mismatch')
                z = pkg(deck)
                for i, (p, txt) in enumerate(zip(slides(z), text), 1):
                    missing = [s for s in paragraphs(X.fromstring(z[p])) if norm(s) not in norm(txt)]
                    if missing:
                        report['issues'].append(dict(page=i, check_text_or_order=missing))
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
    if not report.get('pdf_sha256'):
        sys.exit(2)


def finalize(casefile, out, patchfile=None):
    """Assemble contract-compliant result.json from evidence.json + optional render.json + optional patch."""
    case = read(casefile)
    out = Path(out)
    ev = read(out / 'evidence.json')
    r = read(out / 'render.json') if (out / 'render.json').exists() else None
    patch = read(patchfile) if patchfile else {}

    contract = parse_contract(case)
    deck_name = ev.get('deck_filename', 'deck.pptx')
    pdf_name = ev.get('pdf_filename', str(Path(deck_name).with_suffix('.pdf')).replace('\\', '/'))
    has_pdf = bool(r and r.get('pdf_sha256') and (out / pdf_name).exists())

    blocking_flags = list(ev.get('flags', [])) + [f"{p['page']} {fl}" for p in ev.get('pages', []) for fl in p.get('flags', [])]
    render_issues = list(r.get('issues', [])) if r else ['render not executed']
    full_ok = not blocking_flags and has_pdf and not render_issues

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
    for p in ev.get('pages', []):
        for s_item in p.get('sources', []):
            if s_item not in all_sources:
                all_sources.append(s_item)
        for v in p.get('visuals', []):
            if v.get('source') and v['source'] not in all_sources:
                all_sources.append(v['source'])
        if p.get('uncertainty'):
            all_uncertainties.append(f"Slide {p['page']}: {p['uncertainty']}")
        if p.get('changes'):
            all_changes.append(f"Slide {p['page']}: {p['changes']}")
        pages_summary.append(dict(
            page=p['page'],
            title=p.get('title', ''),
            claim=p.get('claim', ''),
            layout=p.get('layout_name') or p.get('layout'),
            footer_mode=p.get('footer_mode'),
            sources=p.get('sources', []),
            changes=p.get('changes', ''),
            uncertainty=p.get('uncertainty', ''),
            flags=p.get('flags', []),
        ))

    if not has_pdf:
        all_uncertainties.append('PDF/PNG rendering unavailable or not executed; editable PPTX delivered with structural checks.')
    for fl in blocking_flags:
        all_uncertainties.append('build_flag: ' + str(fl))

    previews = [p['preview'] for p in (r.get('pages', []) if r else []) if (out / p['preview']).exists()]
    deliverables = {
        'pptx': deck_name,
        'evidence': 'evidence.json',
        'replay': 'replay.json',
        'speaker_notes': 'speaker.md',
    }
    if has_pdf:
        deliverables['pdf'] = pdf_name
    if previews:
        deliverables['previews'] = previews
    if r is not None:
        deliverables['render_log'] = 'render.json'

    summary_text = (
        f"Built {len(ev.get('pages', []))} editable slide(s) in {deck_name} "
        f"(status={status}, flags={len(blocking_flags)}, render={'pdf+png' if has_pdf else 'partial/pending'})."
    )

    alias_map = {
        'case_id': case.get('case_id', ev.get('case_id')),
        'status': status,
        'deck_path': deck_name,
        'deliverable_pptx': deck_name,
        'pptx_path': deck_name,
        'presentation_path': deck_name,
        'output_pptx': deck_name,
        'slide_deck': deck_name,
        'pdf_path': pdf_name if has_pdf else None,
        'rendered_pdf': pdf_name if has_pdf else None,
        'evidence_map_path': 'evidence.json',
        'evidence_path': 'evidence.json',
        'speaker_notes_path': 'speaker.md',
        'replay_path': 'replay.json',
        'render_log_path': 'render.json' if r is not None else None,
        'pages': pages_summary,
        'slides': pages_summary,
        'sources': all_sources,
        'uncertainty': all_uncertainties,
        'limitations': all_uncertainties,
        'changes': all_changes,
        'change_log': all_changes,
        'omissions': ev.get('omissions') or [],
        'summary': summary_text,
        'deliverables': deliverables,
        'artifacts': deliverables,
        'preview_images': previews,
        'previews': previews,
        'deck_sha256': ev.get('deck_sha256'),
        'render_status': r.get('status') if r else 'pending',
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
            'deck_path': deck_name,
            'evidence_map_path': 'evidence.json',
            'speaker_notes_path': 'speaker.md',
            'summary': summary_text,
            'sources': all_sources,
            'pages': pages_summary,
            'uncertainty': all_uncertainties,
            'changes': all_changes,
            'deliverables': deliverables,
            'deck_sha256': ev.get('deck_sha256'),
            'render_status': alias_map['render_status'],
        }
        if has_pdf:
            result['pdf_path'] = pdf_name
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
        'deck_filename': deck_name,
        'keys': sorted(result.keys()),
    }, ensure_ascii=False))


def _parse_flags(args):
    pos, opts = [], {}
    i = 0
    while i < len(args):
        if args[i].startswith('--') and i + 1 < len(args):
            opts[args[i][2:]] = args[i + 1]
            i += 2
        else:
            pos.append(args[i])
            i += 1
    return pos, opts


if __name__ == '__main__':
    if len(sys.argv) < 2:
        sys.exit('inspect TEMPLATE REPORT | build PLAN OUT [--name FILE] [--case CASE] | render OUT | finalize CASE OUT [--patch PATCH]')
    mode, rest = sys.argv[1], sys.argv[2:]
    pos, opts = _parse_flags(rest)
    if mode == 'inspect' and len(pos) >= 2:
        dump(pos[1], inspect(pkg(pos[0])))
    elif mode == 'build' and len(pos) >= 2:
        build(pos[0], pos[1], name=opts.get('name'), casefile=opts.get('case'))
    elif mode == 'render' and len(pos) >= 1:
        render(pos[0])
    elif mode == 'finalize' and len(pos) >= 2:
        finalize(pos[0], pos[1], patchfile=opts.get('patch'))
    else:
        sys.exit('inspect TEMPLATE REPORT | build PLAN OUT [--name FILE] [--case CASE] | render OUT | finalize CASE OUT [--patch PATCH]')
