"""Evidence checks for ordered strict-transcription tasks."""
import json
import re
from difflib import SequenceMatcher
from pathlib import Path


def load(path):
    return json.loads(Path(path).read_text(encoding="utf-8-sig"))


def covers(text, excerpt, lo, hi):
    return bool(excerpt) and any(m.start() <= lo and hi <= m.end() for m in re.finditer(re.escape(excerpt), text))


def findings(old, new, edit, normalize):
    before, after = (normalize(edit[k]) for k in ("source_excerpt", "revised_excerpt"))
    issues = []
    changes = [op for op in SequenceMatcher(None, old, new, autojunk=False).get_opcodes() if op[0] != "equal"]
    direct = before and any(old[:m.start()] + after + old[m.end():] == new for m in re.finditer(re.escape(before), old))
    if not changes or not (direct or all(covers(old,before,j,k) and covers(new,after,l,r) for _,j,k,l,r in changes)):
        issues.append("edit_direction_or_unlogged_change")
    # Only flag explicit, inverted numeric attribution. The editor reviews the rest of the reason.
    for match in re.finditer(r"(编辑稿|底本)(?:中的|中为|中|为|是|写作|写为|所载的)\s*[「“‘\"]?([+-]?\d+(?:\.\d+)?%?)", edit["reason"]):
        role, value = match.groups()
        expected, opposite = (old,new) if role == "编辑稿" else (new,old)
        token = r"(?<![\d.+−-])"+re.escape(value)+r"(?!\d|\.\d)"
        if not re.search(token, expected) and re.search(token, opposite):
            issues.append("reversed_numeric_attribution")
    return issues


def audit(args, normalize):
    rows, errors = [], []
    try:
        pages, draft, answer = load(args.pages), load(args.draft), load(args.answer)
        revised, edits = answer["revised"], answer["edits"]
        if not all(isinstance(xs,list) and xs for xs in (pages,draft,revised,edits)):
            raise ValueError("需非空的页面、编辑稿、成稿与修改记录数组")
        if not len(draft) == len(revised) == len(edits):
            raise ValueError("编辑稿、成稿与修改记录数不一致")
        pages = [normalize(page) for page in pages]
        for i, (old,new,edit) in enumerate(zip(draft,revised,edits),1):
            old, new = normalize(old), normalize(new)
            loc = edit["page"]
            hits = [n for n,page in enumerate(pages,1) if new and new in page]
            issues = findings(old,new,edit,normalize)
            if type(loc) is not int or loc not in hits:
                issues.append("claimed_location")
            rows.append(dict(row=i,claimed_page=loc,matching_units=hits,findings=sorted(set(issues))))
    except (OSError, ValueError, TypeError, KeyError, AttributeError) as exc:
        errors.append(str(exc))
    return dict(verdict="review" if errors or any(x["findings"] for x in rows) else "clean", rows=rows,errors=errors)
