"""Retrieve passages and table windows for a named metric. No numerical verdict is inferred."""
import argparse
import json
from pathlib import Path
import re


def candidates(pages, claim, metrics=()):
    if not metrics:
        metrics = re.findall(r"\b([A-Z][A-Z0-9-]{1,15})\s+(?:scores?|rates?|errors?|accuracy|coefficients?)\b",claim)
    result = {}
    for metric in dict.fromkeys(metrics):
        words = metric.split()
        if not words:
            continue
        token = re.compile(r"(?<!\w)" + r"\s+".join(map(re.escape,words)) + r"(?!\w)",re.I)
        tables, passages = [], []
        for n,page in enumerate(pages,1):
            headings=list(re.finditer(r"(?im)^\s*(?:Table|表)\s*\d+[.:：\s]",page))
            table_ranges=[]
            for i,heading in enumerate(headings):
                stop=min(heading.end()+1500,headings[i+1].start() if i+1<len(headings) else len(page))
                excerpt=page[heading.start():stop].strip()
                if token.search(excerpt[:420]) and re.search(r"\d",page[heading.end():stop]):
                    tables.append(dict(page=n,kind="table_window",excerpt=excerpt))
                    table_ranges.append((heading.start(),stop))
            for match in token.finditer(page):
                if any(a<=match.start()<b for a,b in table_ranges):
                    continue
                left=page[max(0,match.start()-250):match.start()]
                right=page[match.end():match.end()+300]
                lead=re.split(r"(?<=[.!?])\s+(?=[A-Z])",left)[-1]
                tail=re.split(r"(?<=[.!?])\s+(?=[A-Z])",right)[0]
                excerpt=" ".join((lead+match.group()+tail).split())
                if re.search(r"\b\d+(?:\.\d+)?\b",excerpt) and not any(r["excerpt"]==excerpt for r in passages):
                    passages.append(dict(page=n,kind="text_window",excerpt=excerpt))
        result[metric]=dict(table_windows=tables[:4],text_windows=passages[:8],
                            omitted_tables=max(0,len(tables)-4),omitted_passages=max(0,len(passages)-8))
    return result


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--pages",required=True,help="JSON array of physical page text; preserve PDF line breaks")
    p.add_argument("--draft",required=True,help="text file containing the manuscript's quotation or claim")
    p.add_argument("--metric",action="append",default=[],help="repeat for named metrics not recognized automatically")
    p.add_argument("--json",required=True)
    a=p.parse_args()
    pages=json.loads(Path(a.pages).read_text(encoding="utf-8-sig"))
    if not isinstance(pages,list) or not all(isinstance(s,str) for s in pages):
        p.error("--pages must contain an array of page strings")
    hits=candidates(pages,Path(a.draft).read_text(encoding="utf-8-sig"),a.metric)
    Path(a.json).write_text(json.dumps({"candidates":hits,"review":"核回同版正文、摘要及表格行列；候选不代表同口径或存在冲突。"},ensure_ascii=False,indent=2),encoding="utf8")


if __name__=="__main__":
    main()
