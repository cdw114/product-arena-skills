"""Page-addressable PDF ingestion and numbered bibliography recovery."""
import hashlib
import re
from collections import defaultdict
from contextlib import nullcontext
from statistics import median

import introlib as L


# Match names with lowercase particles and Unicode letters, and corporate authors.
REF_ROW = re.compile(r"(?m)^[ \t]*(\d{1,3})\.[ \t]+(?=[^\W\d_])")
INITIAL = r"[A-Z]\s*\.\s*(?:[-–]\s*[A-Z]\s*\.\s*)?"
NAME_WORD = r"[^\W\d_][\w’'ʼ-]*"
SURNAME = rf"{NAME_WORD}(?:[ \t]+{NAME_WORD})*?"
PERSON = rf"{SURNAME},[ \t]*(?:{INITIAL})+"
UNPUNCTUATED_PERSON = rf"({SURNAME})[ \t]+((?:{INITIAL})+)"
YEAR_END = re.compile(r"(?:\(|,\s*)((?:19|20)\d{2})[a-z]?\)\.?")
DATED_CONFERENCE = re.compile(
    r"\b(?:\d{1,2} to )?\d{1,2}\s+(?:January|February|March|April|May|June|July|August|"
    r"September|October|November|December)\s+((?:19|20)\d{2})\."
)
CAPTION = re.compile(
    r"(?im)^[ \t]*((?:(?:Extended Data|Supplementary)\s+)?(?:Fig(?:ure)?\.?|Table)\s+"
    r"[A-Z]?\d+[a-z]?)\s*([|:：]|\.(?=\s))"
)
REF_HEADING = re.compile(r"(?im)^[ \t]*(References(?: and Notes)?|Bibliography|参考文献)[ \t]*[:：]?[ \t]*$")
END_REFS = re.compile(
    r"(?im)^[ \t]*(?:Acknowledg(?:e)?ments|Additional information|Author contributions|"
    r"Competing interests|Supplementary materials|Open Access)(?:[ \t]*[:：]|[ \t]*$)"
)
PRINTED_REF_ROW = re.compile(r"(?m)^[ \t]*(\d{1,3})(?:[ \t]*\.[ \t]*|[ \t]+)(?:\n[ \t]*)?(?=[^\W\d_])|"
                             r"^[ \t]*(\d{1,3})[ \t]*\n[ \t]*(?=[^\W\d_])")
INITIALS_FIRST = (
    rf"(?:{INITIAL})+{SURNAME}"
    r"(?=\s*(?:,|&|and\b|et\s+al\b))"
)
ABBREVIATED_AUTHORS = re.compile(r"\s*et\s+al\s*\.", re.I)
JOURNAL_SUFFIX = re.compile(
    r"^(?P<lead>.+?)\s*(?<!\d)(?P<volume>\d{1,4})\s*,\s*"
    r"(?P<pages>[a-z]*\d[\w.\s–—-]*)\s*\(\s*(?:19|20)\d{2}[a-z]?\s*\)\.?$",
    re.I,
)
PUBLISHER_AND_YEAR = re.compile(r"\s*\(([^()]+?),\s*(?:19|20)\d{2}[a-z]?\)\.?$")
ARXIV_ENTRY = re.compile(r"\barxiv\s*:\s*(\d{4}\.\d{4,5}(?:v\d+)?)", re.I)
ARXIV_ID = re.compile(r"\barxiv(?:\s*:\s*|\.org/abs/|\.)(\d{4}\.\d{4,5}(?:v\d+)?)", re.I)
LINKED_CONTAINER = re.compile(r"^(.+?)\.\s+(.+?)\s+https?://\S+$")
WRAPPED_WORD = re.compile(r"([A-Za-z]{2,})-[ \t]*\n[ \t]*([a-z][A-Za-z-]*)")
COMPOUND_PREFIX = {"low", "high", "self", "multi", "non", "cationic"}
COMPOUND_SUFFIX = re.compile(r"^(?:modified|functionalized|incorporated)\b")
LIGATURES = str.maketrans({"ﬁ": "fi", "ﬂ": "fl", "ﬀ": "ff", "ﬃ": "ffi", "ﬄ": "ffl"})


def _printed_authors(text):
    """Read either surname-first or initials-first names and their elision marker."""
    pattern = next((p for p in (PERSON, INITIALS_FIRST) if re.match(p, text)), None)
    if pattern is None:
        collective = re.match(r"([A-Z][\w &-]*(?:AI|Collaboration|Consortium|Team|Institute|Agency))\.\s+", text)
        return ([collective[1]], collective.end(), False, False) if collective else ([], 0, False, False)
    authors, offset = [], 0
    author = re.match(pattern, text)
    while author:
        name = f"{author[1]}, {author[2]}" if author.re.pattern == UNPUNCTUATED_PERSON else author[0]
        authors.append(re.sub(r"\s+\.", ".", name.strip()))
        offset += author.end()
        suffix = ABBREVIATED_AUTHORS.match(text, offset)
        if suffix:
            return authors, suffix.end(), True, pattern == INITIALS_FIRST
        separator = re.match(r"\s*(?:,\s*(?:&|and\b)?|&|and\b)\s*", text[offset:])
        if not separator:
            break
        remaining = text[offset + separator.end():]
        author = re.match(pattern, remaining)
        if not author and pattern == PERSON:
            author = re.match(UNPUNCTUATED_PERSON, remaining)
        if not author:
            break
        offset += separator.end()
    return authors, offset, False, pattern == INITIALS_FIRST


def _printed_reference(number, raw, location):
    authors, offset, truncated, initials_first = _printed_authors(raw)
    year = YEAR_END.search(raw) or DATED_CONFERENCE.search(raw)
    if not authors or not year:
        return None
    tail = raw[offset:year.end()].lstrip(" ,&")
    record = L.parse_ref_string(raw)
    record.update(location, index=number, reflist_number=number, raw=raw, authors=authors,
                  authors_truncated=truncated, unverified_metadata=True, year=int(year[1]),
                  corporate_author=bool(not re.match(PERSON, raw) and not initials_first))
    record.update(title="", venue="", volume="", pages="")
    quoted = re.match(r'[“"]([^”"]+)[”"]\s*,?\s*', tail)
    if quoted:
        record["title"] = quoted[1].rstrip(",.")
        tail = tail[quoted.end():]
    journal = JOURNAL_SUFFIX.fullmatch(tail)
    if journal:
        venue = journal["lead"].strip()
        if not initials_first and not quoted:
            title, separator, publication = venue.partition(". ")
            if separator and publication:
                record["title"], venue = title, publication
        record.update(type="journal", venue=venue, volume=journal["volume"],
                      pages=re.sub(r"\s+", "", journal["pages"]))
    elif preprint := re.search(r"\bPreprint\s+at\s+https?://", tail, re.I):
        record.update(type="preprint", venue="arXiv" if ARXIV_ID.search(tail) else "",
                      title=tail[:preprint.start()].rstrip(" .,"))
    elif arxiv := ARXIV_ENTRY.search(tail):
        record.update(type="preprint", venue="arXiv", title=tail[:arxiv.start()].rstrip(" .,"))
    else:
        publisher = PUBLISHER_AND_YEAR.search(tail)
        details = tail[:publisher.start()] if publisher else tail[:-len(year[0])]
        details = details.strip(" ,;")
        if details.startswith("in "):
            venue = details[3:].strip()
            pages = re.search(r"\s+(\d+[–—-]\d+)\s*$", venue)
            if pages:
                record["pages"] = pages[1]
                venue = venue[:pages.start()]
            record.update(type="conference" if re.match(r"(?:Proc\.|Papers presented)", venue) else "chapter",
                          venue=venue, publisher=publisher[1] if publisher else "")
        elif quoted:
            record.update(venue=details, publisher=publisher[1] if publisher else "")
        elif linked := LINKED_CONTAINER.fullmatch(details):
            record.update(title=linked[1], venue=linked[2])
        else:
            record["title"] = details.rstrip(".")
    if arxiv_id := ARXIV_ID.search(raw):
        record["arxiv"] = arxiv_id[1]
    if not record["title"]:
        record["metadata_absent_in_source"] = ["title"]
    return record


def _reference_text(segment):
    # Join words split only by print lines. Keep recognisable compound hyphens.
    def join_wrap(match):
        left, right = match.groups()
        if left.isupper() or left.lower() in COMPOUND_PREFIX or COMPOUND_SUFFIX.match(right):
            return f"{left}-{right}"
        joined = L.dehyphenate_pdf_text(f"{left.lower()}-\n{right}")
        return left[0] + joined[1:]

    segment = re.sub(r"(https?://\S*/)\s*\n[ \t]*(?=\S)", r"\1", segment)
    segment = WRAPPED_WORD.sub(join_wrap, segment.translate(LIGATURES))
    return L.norm_ws(segment)


def _ieee_page_rows(text, location):
    """Recover complete journal rows without borrowing text beyond the next number."""
    text = re.sub(r"\n[ \t]*\d+[ \t]*\Z", "", text.rstrip())
    starts = list(REF_ROW.finditer(text))
    for i, marker in enumerate(starts):
        stop = starts[i + 1].start() if i + 1 < len(starts) else len(text)
        raw = _reference_text(text[marker.end():stop])
        match = re.fullmatch(
            r'(?P<authors>[^“"]+),\s*[“"](?P<title>[^”"]+)[”"]\s*,?\s*'
            r'(?P<venue>[^,;]+),\s*vol\.\s*(?P<volume>\d+),\s*'
            r'(?:no\.\s*(?P<issue>[\w–-]+),\s*)?'
            r'(?:pp?\.\s*(?P<pages>[\w.–—-]+),\s*)?'
            r'(?P<year>(?:19|20)\d{2})\.', raw, re.I)
        if not match or not re.match(INITIALS_FIRST, match["authors"] + ","):
            continue
        ref = L.parse_ref_string(raw)
        ref.update(location, raw=raw, type="journal", reflist_number=int(marker[1]),
                   title=match["title"].rstrip(", "), venue=match["venue"],
                   volume=match["volume"], issue=match["issue"] or "", pages=match["pages"] or "",
                   year=int(match["year"]), unverified_metadata=True)
        yield ref


def _merge_ieee_reference(ref, verified):
    merged = dict(ref)
    for field in ("title", "venue", "volume", "issue", "pages", "year", "type", "raw", "page", "source_file"):
        if verified.get(field):
            merged[field] = verified[field]
    if ref.get("page") != merged.get("page") or (
            ref.get("source_file") and ref["source_file"] != merged.get("source_file")):
        merged.pop("column", None)
        merged.pop("locator", None)
    return merged


def _headed_bibliography(text, location):
    """Recover a headed list from reading-order text, keeping printed numbering."""
    heading = REF_HEADING.search(text)
    if not heading:
        return [], []
    bibliography = END_REFS.split(text[heading.end():], maxsplit=1)[0]
    starts = list(PRINTED_REF_ROW.finditer(bibliography))
    entries, notes = [], []
    for index, start in enumerate(starts):
        stop = starts[index + 1].start() if index + 1 < len(starts) else len(bibliography)
        number = int(start[1] or start[2])
        raw = _reference_text(bibliography[start.end():stop])
        year = YEAR_END.search(raw) or DATED_CONFERENCE.search(raw)
        if year:
            # Footers can follow the last entry. Keep the year and immediately following DOI or URL.
            url = re.match(r"\s*;?\s*(https?://\S+)", raw[year.end():])
            raw = raw[:year.end()] + ("; " + url[1] if url else "")
        if entry := _printed_reference(number, raw, location):
            entries.append(entry)
        elif heading[1].lower().endswith(" and notes") and re.match(r"(?:Because|See|For|We|The)\b", raw):
            notes.append(number)
    return entries, notes


def _reading_order_document(path):
    try:
        import pymupdf
        return pymupdf.open(path)
    except (ImportError, OSError, RuntimeError, ValueError):
        return nullcontext(None)


def _layout_title(lines, height):
    """Read a distinct title and its wrapped lines in visual order."""
    lines = sorted((y, size, L.norm_ws(text)) for y, size, text in lines
                   if 0 < y < height * 0.5 and size > 0)
    lines = [(y, size, text) for y, size, text in lines
             if sum(c.isalpha() for c in text) >= 3
             and not re.match(r"^(?:arXiv\s*:|https?://)", text, re.I)]
    front = []
    for y, size, text in lines:
        if y >= height * 0.35 or L.is_heading_line(text) or CAPTION.match(text):
            break
        front.append((y, size, text))
    if not front:
        return ""
    body_size = median(size for _, size, _ in lines)
    title_size = max(size for _, size, _ in front)
    if title_size < body_size * 1.1:
        return ""
    title = []
    last_y = 0
    for y, size, text in front:
        if size < title_size * 0.9:
            if title and y - last_y > title_size * 0.4:
                break
            continue
        if title and y - last_y > title_size * 1.8:
            break
        title.append(text)
        last_y = y
    return " ".join(title)


def _verified_metadata_title(title, first_page_text):
    title = L.norm_ws(title or "")
    if len(title) < 4 or not any(c.isalpha() for c in title):
        return ""
    key = L.norm_cmp(title)
    if key and key in L.norm_cmp(first_page_text):
        return title
    return ""


def _reading_order_title(document):
    import pymupdf

    try:
        page = document[0]
        if len(document) > 1 and re.match(r"\s*This is an electronic reprint\b", page.get_text(), re.I):
            page = document[1]
        lines = []
        for block in page.get_text("dict", flags=pymupdf.TEXTFLAGS_TEXT)["blocks"]:
            for line in block.get("lines", []):
                if line["dir"][0] < 0.99:
                    continue
                spans = line["spans"]
                if spans:
                    lines.append((line["bbox"][1], max(span["size"] for span in spans),
                                  "".join(span["text"] for span in spans)))
        front_text = " ".join(text for y, _, text in sorted(lines) if y < page.rect.height * 0.35)
        layout_title = _layout_title(lines, page.rect.height)
        metadata = (document.metadata or {}).get("title")
        if layout_title and metadata and L.norm_cmp(metadata).startswith(L.norm_cmp(layout_title)):
            for block in page.get_text("blocks"):
                if block[1] < page.rect.height * 0.35 and _verified_metadata_title(metadata, block[4]):
                    return L.norm_ws(metadata)
        return layout_title or _verified_metadata_title(metadata, front_text)
    except (RuntimeError, ValueError):
        return ""


def pdf_title(path):
    """Recover a visually supported title when the page index is unavailable."""
    with _reading_order_document(path) as document:
        return _reading_order_title(document) if document and len(document) else ""


def _reference_rows(column, location):
    mask = []
    refs = []
    starts = list(REF_ROW.finditer(column))
    for index, start in enumerate(starts):
        stop = starts[index + 1].start() if index + 1 < len(starts) else len(column)
        segment = column[start.end():stop]
        prefix = L.norm_ws(segment[:250])
        named = re.match(PERSON, prefix)
        collective = re.match(r"([A-Z][\w &-]*(?:AI|Collaboration|Consortium|Team|Institute|Agency))\.\s+", prefix)
        if not named and not collective:
            continue
        year = YEAR_END.search(segment, 0, min(len(segment), 2200))
        if not year:
            continue
        raw = _reference_text(segment[:year.end()])
        if entry := _printed_reference(int(start[1]), raw, location):
            refs.append(entry)
        mask.append((start.start(), start.end() + year.end()))
    for start, stop in reversed(mask):
        column = column[:start] + "\n\n" + column[stop:]
    return refs, column


def _blocks(text):
    """Join print lines, keeping caption labels as separate evidence anchors."""
    starts = [m for m in CAPTION.finditer(text) if m[2] != "." or m[1][-1].isdigit()]
    ends = [m.start() for m in starts] + [len(text)]
    for block in re.split(r"\n\s*\n", text[:ends[0]]):
        if block.strip():
            yield None, block.strip()
    for index, caption in enumerate(starts):
        span = text[caption.start():ends[index + 1]]
        blocks = re.split(r"\n\s*\n", span.strip())
        label = L.norm_ws(caption[1])
        yield label, blocks[0]
        for block in blocks[1:]:
            if block.strip():
                yield None, block.strip()


def index_pdf(path):
    from pypdf import PdfReader, errors
    reader = PdfReader(path)
    pages, sections = [], []
    refs_by_number = defaultdict(list)
    ieee_by_number = defaultdict(list)
    numbered_notes = set()
    title_lines = []
    title = ""
    fallback_pages = []
    with _reading_order_document(path) as reading_order:
        for page_number, page in enumerate(reader.pages, 1):
            columns = [[], []]
            midpoint = float(page.mediabox.width) / 2

            def collect(text, cm, tm, font, size):
                if text.strip():
                    columns[int(float(tm[4]) >= midpoint)].append(text.rstrip("\r\n"))
                    if page_number == 1 and tm[0] * cm[0] + tm[1] * cm[2] > 0 and abs(
                            tm[0] * cm[1] + tm[1] * cm[3]) < 0.01:
                        y = tm[4] * cm[1] + tm[5] * cm[3] + cm[5]
                        title_lines.append((float(page.mediabox.top) - y, size * abs(cm[3]), text))

            try:
                plain = page.extract_text(visitor_text=collect)
            except getattr(errors, "LimitReachedError", ()) as exc:
                if not reading_order:
                    raise ValueError(f"PDF text stream limit at physical page {page_number}") from exc
                layout_page = reading_order[page_number - 1]
                columns = [[], []]
                for block in layout_page.get_text("blocks"):
                    if block[6] == 0:
                        columns[int(block[0] >= midpoint)].append(block[4])
                plain = layout_page.get_text()
                fallback_pages.append(page_number)
            if page_number == 1:
                height = float(page.mediabox.height)
                front_text = " ".join(text for y, _, text in sorted(title_lines) if 0 < y < height * 0.35)
                title = ((_reading_order_title(reading_order) if reading_order else "")
                         or _layout_title(title_lines, height)
                         or _verified_metadata_title(getattr(reader.metadata, "title", None), front_text))
            found_on_page = []
            location = {"page": page_number, "source_file": path}
            if reading_order:
                reading_text = reading_order[page_number - 1].get_text()
                if reading_text.strip():
                    page_locator = f"pdf-p{page_number:03d}-reading"
                    sections.append(dict(location, level=3, number=page_locator, title=page_locator, text=reading_text))
                for ref in _ieee_page_rows(reading_text, location):
                    ieee_by_number[ref["reflist_number"]].append(ref)
            for column, fragments in enumerate(columns, 1):
                column_location = dict(location, column=column)
                found, text = _reference_rows("\n".join(fragments).strip(), column_location)
                found_on_page.extend(found)
                text = text.strip()
                if not text:
                    continue
                pages.append(text)
                prefix = f"pdf-p{page_number:03d}-c{column}"
                sections.append(dict(column_location, level=3, number=f"{prefix}-col", title=f"{prefix}-col", text=text))
                for index, (caption, block) in enumerate(_blocks(text), 1):
                    locator = f"{prefix}-b{index:03d}"
                    sections.append(dict(column_location, level=3, number=locator, title=locator, text=block, caption=caption))

            # Evidence blocks keep their column layout, while a reference list may
            # extend across the midpoint or print numbers apart from their entries.
            if REF_HEADING.search(plain):
                whole_page = reading_order[page_number - 1].get_text() if reading_order else plain
                restored, notes = _headed_bibliography(whole_page, location)
                if not restored and reading_order:
                    restored, notes = _headed_bibliography(plain, location)
                restored_numbers = {ref["reflist_number"] for ref in restored}
                found_on_page = [ref for ref in found_on_page if ref["reflist_number"] not in restored_numbers]
                found_on_page.extend(restored)
                numbered_notes.update(notes)
            for ref in found_on_page:
                refs_by_number[ref["reflist_number"]].append(ref)

    text = "\n\n".join(pages)
    doc = L.parse_manuscript(text, path)
    if not text.strip():
        raise ValueError("PDF has no readable text layer")
    if title:
        doc["title"] = title
    doc["sections"].extend(sections)
    duplicates = []
    recovered = []
    for number, entries in sorted(refs_by_number.items()):
        identities = {L.norm_cmp(entry["raw"]): entry for entry in entries}
        if len(identities) > 1:
            duplicates.append(number)
        recovered.extend(identities.values())
    if recovered:
        doc["reflist"] = recovered
        doc["reflist_n"] = len(refs_by_number)
    # Enrich only an already identified work. Keep ambiguous or unmatched page
    # evidence out of the fallback bibliography.
    for index, ref in enumerate(doc["reflist"]):
        number = ref.get("reflist_number")
        matches = ieee_by_number.get(number, [])
        title = L.norm_cmp(ref.get("title") or "")
        if len(matches) != 1 or not title or number in duplicates:
            continue
        match = matches[0]
        first = lambda row: L.surname_of((row.get("authors") or [""])[0]).casefold()
        if title == L.norm_cmp(match["title"]) and first(ref) and first(ref) == first(match):
            doc["reflist"][index] = _merge_ieee_reference(ref, match)
    missing = sorted(set(range(1, max(refs_by_number, default=0) + 1)) - refs_by_number.keys() - numbered_notes)
    warnings = []
    if fallback_pages:
        warnings.append(f"PyMuPDF text blocks used after pypdf stream limit on pages {fallback_pages}")
    if not doc["reflist_n"]:
        warnings.append("No bibliography recovered; verify PDF references")
    if missing:
        warnings.append("Reference numbering has gaps; verify missing entries")
    if duplicates:
        warnings.append("Reference numbers with conflicting entries cannot resolve until reviewed")
    doc["text_sha256"] = hashlib.sha256(text.encode("utf-8")).hexdigest()
    doc["extraction"] = {"engine": "pypdf column visitor", "page_count": len(reader.pages),
                         "blocks": len(sections), "references": doc["reflist_n"],
                         "numbered_notes": sorted(numbered_notes),
                         "missing_reference_numbers": missing, "ambiguous_reference_numbers": duplicates,
                         "warnings": warnings}
    return doc
