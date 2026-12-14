"""Check an agent-written result and its deck against actual inputs. Never synthesize scientific answers."""
from pathlib import Path
import sys,json,hashlib,re,zipfile
def load(p): return json.loads(p.read_text(encoding='utf-8-sig'))
def digest(p): return hashlib.sha256(p.read_bytes()).hexdigest()
case=load(Path(sys.argv[1]))
out=Path(sys.argv[2])
issues=[]
def check(ok,msg):
    if not ok: issues.append(msg)
result=load(out/'result.json')
check('case_id' in case and result.get('case_id')==case['case_id'],'case_id missing or changed')
spec=case.get('output_contract',{})
if isinstance(spec,dict):
    fields=spec.get('required',spec.get('required_fields',spec.get('fields',spec.get('properties',spec))))
else: fields=spec
if isinstance(fields,(dict,list)):
    for field in fields:
        name=field.get('name',field.get('key')) if isinstance(field,dict) else field
        if not isinstance(name,str) or len(name)>80: continue
        check(name in result,'review contract key: '+name)
        if name in result: check(result[name] not in (None,''),'unexplained empty field: '+name)
else: issues.append('read free-text contract and compare by hand')
ev=load(out/'evidence.json')
check(ev['case_id']==case['case_id'],'plan case_id')
check(digest(out/'deck.pptx')==ev['deck_sha256'],'deck differs from evidence')
check(bool(ev['inputs']),'no input hashes')
issues.extend(ev['flags'])
for p in ev['pages']:
    k=str(p['page'])+' '
    issues.extend(k+f for f in p['flags'])
    for field in ['sources','notes','claim','changes','uncertainty']:
        check(bool(p.get(field)),k+'review '+field)
    for v in p.get('visuals',[]):
        check(v.get('source') and v.get('caption'),k+'visual source')
if (out/'render.json').exists():
    r=load(out/'render.json')
    check(r['deck_sha256']==ev['deck_sha256'],'stale export')
    issues.extend(r['issues'])
    check((out/'deck.pdf').exists() and digest(out/'deck.pdf')==r.get('pdf_sha256'),'missing/stale PDF')
    check(len(r['pages'])==len(ev['pages']),'review preview count')
    for p in r['pages']:
        f=out/p['preview']
        check(f.exists() and digest(f)==p['sha256'],'preview '+f.name+' missing/changed')
else: issues.append('no render log')
print(json.dumps({'review':issues,'note':'Structural triage only. Confirm sources and inspect all rendered pages.'},ensure_ascii=False,indent=2))
sys.exit(1 if issues else 0)
