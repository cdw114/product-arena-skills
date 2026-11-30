"""Page-addressable PDF ingestion and numbered bibliography recovery."""
import hashlib
import re

import introlib as L


def index_pdf(path):
    from pypdf import PdfReader
    pages = []
    sections = []
    for page_number, page in enumerate(PdfReader(path).pages, 1):
        columns = [[], []]
        midpoint = float(page.mediabox.width) / 2

        def collect(text, cm, tm, font, size):
            if text.strip():
                columns[int(float(tm[4]) >= midpoint)].append(text)

        page.extract_text(visitor_text=collect)
        for column, fragments in enumerate(columns, 1):
            text = "\n".join(fragments).strip()
            if not text:
                continue
            pages.append(text)
            for index, block in enumerate(re.split(r"\n\s*\n", text), 1):
                locator = f"pdf-p{page_number:03d}-c{column}-b{index:03d}"
                sections.append({"level": 3, "number": locator, "title": locator,
                                 "text": block, "page": page_number, "column": column,
                                 "source_file": path})
    text = "\n\n".join(pages)
    doc = L.parse_manuscript(text, path)
    # Always retain addressable blocks independently of inferred headings.
    doc["sections"].extend(sections)
    start = re.compile(r"(?m)^\s*(\d{1,3})\.\s+([A-ZÀ-ÿ][^\n]+)")
    hits = list(start.finditer(text))
    recovered = {}
    for i, hit in enumerate(hits):
        body = text[hit.start():hits[i + 1].start() if i + 1 < len(hits) else len(text)]
        # The reference ends at its publication year or a following DOI/URL.
        end = re.search(r"(?:19|20)\d{2}[a-z]?\)\.?", body)
        if not end or end.end() > 2500:
            continue
        body = body[:end.end()]
        entries = L.parse_reflist(body.splitlines())
        if entries:
            entry = entries[0]
            content = L.norm_ws(re.sub(r"^\s*\d+\.\s*", "", body))
            authors = list(re.finditer(r"[A-ZÀ-ÿ][A-Za-zÀ-ÿ’'\-]+,\s*(?:[A-Z]\.\s*)+", content))
            etal = re.search(r"et\s*al\.\s*", content)
            if etal:
                tail = content[etal.end():]
            elif authors:
                tail = content[authors[-1].end():].lstrip(" ,&")
            else:
                tail = ""
            if authors:
                entry["authors"] = [a.group(0).strip().rstrip(",") for a in authors]
            if tail:
                title, _, publication = tail.partition(". ")
                entry["title"] = title
                entry["note"] = publication
                journal = re.match(r"(.+?)\s+(\d+),\s*(.+?)\s*\((?:19|20)\d{2}\)", publication)
                if journal:
                    entry.update(venue=journal[1], volume=journal[2], pages=journal[3])
            entry["raw"] = content
            entry["authors_truncated"] = bool(etal)
            entry["unverified_metadata"] = True
            entry["index"] = int(hit[1])
            entry["source_file"] = path
            recovered[int(hit[1])] = entry
    if len(recovered) > len(doc["reflist"]):
        doc["reflist"] = [recovered[n] for n in sorted(recovered)]
        doc["reflist_n"] = len(recovered)
    doc["text_sha256"] = hashlib.sha256(text.encode("utf-8")).hexdigest()
    missing = sorted(set(range(1, max(recovered, default=0) + 1)) - set(recovered))
    doc["extraction"] = {"engine": "pypdf column visitor", "page_count": len(PdfReader(path).pages),
                         "blocks": len(sections), "references": doc["reflist_n"],
                         "missing_reference_numbers": missing,
                         "warnings": (["No numbered bibliography recovered; verify PDF references"] if not doc["reflist_n"]
                                      else ["Reference numbering has gaps; verify missing entries"] if missing else [])}
    return doc
