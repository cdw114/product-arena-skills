"""Content-addressed PDF text with page-local evidence anchors."""
import hashlib
import os
import re

import mew_lib as L


def source_path(input_dir, rel):
    if not isinstance(rel, str) or not rel.strip() or os.path.isabs(rel):
        raise ValueError("source must be a nonempty input-relative path")
    root = os.path.realpath(input_dir)
    path = os.path.realpath(os.path.join(root, rel.replace("\\", "/")))
    if os.path.commonpath([root, path]) != root or path == root:
        raise ValueError("source escapes input directory")
    return path


def cache_path(work, rel, digest):
    key = hashlib.sha256((rel.replace("\\", "/") + "\0" + digest).encode()).hexdigest()[:24]
    return os.path.join(work, "extracted", key + ".json")


def pages_for(input_dir, work, rel):
    path = source_path(input_dir, rel)
    rel = os.path.relpath(path, os.path.realpath(input_dir)).replace(os.sep, "/")
    digest = L.sha256_file(path)
    cached = cache_path(work, rel, digest)
    record = L.load_json(cached)
    if not isinstance(record, dict) or record.get("sha256") != digest or record.get("source_file") != rel:
        from scan_case import _extract_pdf_pages
        pages, tool = _extract_pdf_pages(path)
        if not pages:
            raise ValueError("no readable PDF text: " + rel)
        record = {"source_file": rel, "sha256": digest, "tool": tool,
                  "pages": [{"page": number, "text": text} for number, text in pages]}
        L.write_json(cached, record)
    if not isinstance(record.get("pages"), list) or not record["pages"]:
        raise ValueError("invalid PDF page cache: " + cached)
    if any(not isinstance(p, dict) or not isinstance(p.get("page"), int) or isinstance(p["page"], bool)
           or p["page"] < 1 or not isinstance(p.get("text"), str) for p in record["pages"]):
        raise ValueError("invalid PDF page cache entries: " + cached)
    if len({p["page"] for p in record["pages"]}) != len(record["pages"]):
        raise ValueError("duplicate physical pages in PDF cache: " + cached)
    index_path = os.path.join(work, "extracted", "pdf_index.json")
    index = L.load_json(index_path) or {}
    entry = {"sha256": digest, "cache": os.path.relpath(cached, work).replace(os.sep, "/"),
             "tool": record.get("tool"), "pages": len(record["pages"])}
    if index.get(rel) != entry:
        index[rel] = entry
        L.write_json(index_path, index)
    return record


def normalize(text):
    return re.sub(r"\s+", " ", text.replace("\u00ad", "")).strip()


def value_in_quote(value, text):
    """Match a whole numeric token, so 10 is not supported by 100 or -10."""
    target = L.norm_number(value.replace("−", "-") if isinstance(value, str) else value)
    if target is not None:
        # In a stated multiplicative range the separator does not negate its upper endpoint.
        comparable = re.sub(
            r"(?<![\w.−-])(\d+(?:\.\d+)?)\s*[-–−]\s*(\d+(?:\.\d+)?)(?=\s*(?:×|times)\s*(?:faster|slower|higher|lower)\b)",
            r"\1 to \2", text, flags=re.I)
        if any(L.same_number(target, L.norm_number(m.group(0))) for m in L.NUM_RE.finditer(comparable.replace("−", "-"))):
            return True
        words = "zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen seventeen eighteen nineteen twenty".split()
        if target.is_integer() and 0 <= target < len(words):
            # Only standalone words: never read 'one hundred' or 'twenty one' as 1.
            number_words = set(words + "thirty forty fifty sixty seventy eighty ninety hundred thousand million billion".split())
            tokens = re.findall(r"[A-Za-z]+|\d+", text.lower())
            for i, token in enumerate(tokens):
                if token == words[int(target)] and not (i and tokens[i-1] in number_words) and not (
                    i+1 < len(tokens) and tokens[i+1] in number_words
                ):
                    return True
        return False
    return bool(str(value).strip()) and normalize(str(value)) in normalize(text)


def locate_span(text, quote):
    chars, offsets = [], []
    for index, char in enumerate(text):
        if char == "\u00ad":
            continue
        if char.isspace():
            if chars and chars[-1] != " ":
                chars.append(" ")
                offsets.append(index)
        else:
            chars.append(char)
            offsets.append(index)
    joined = "".join(chars)
    needle = normalize(quote)
    start = joined.find(needle)
    if not needle or start < 0:
        raise ValueError("quote does not occur on the specified PDF page")
    if joined.find(needle, start + 1) >= 0:
        raise ValueError("quote is ambiguous on this PDF page; provide more context")
    return offsets[start], offsets[start + len(needle) - 1] + 1


def locate(text, quote):
    start, end = locate_span(text, quote)
    return text.count("\n", 0, start) + 1, text.count("\n", 0, end-1) + 1


def page_fact(input_dir, work, rel, page, quote, value):
    if not isinstance(page, int) or isinstance(page, bool) or page < 1:
        raise ValueError("PDF evidence requires a positive --page and a verbatim --quote")
    record = pages_for(input_dir, work, rel)
    matches = [p for p in record["pages"] if p["page"] == page]
    if not matches:
        raise ValueError("PDF page does not exist: %s page %s" % (rel, page))
    first, last = locate(matches[0]["text"], quote)
    start, end = locate_span(matches[0]["text"], quote)
    if not value_in_quote(value, quote):
        raise ValueError("value must occur as a complete token in the quoted PDF text (standalone English zero..twenty may be normalized)")
    return {"source_sha256": record["sha256"], "quote": quote, "page": page,
            "line_start": first, "line_end": last, "quote_start": start, "quote_end": end}


def audit_pdf(rows, cited, input_dir, work):
    issues = []
    records = {}
    if not input_dir:
        return [{"eid": r["eid"], "message": "PDF input directory unavailable"}
                for r in rows if r["eid"] in cited and r.get("source_file", "").lower().endswith(".pdf")]
    for row in rows:
        rel = row.get("source_file", "")
        if row["eid"] not in cited or not rel.lower().endswith(".pdf") or row["name"] == "pdf_text_layer":
            continue
        try:
            match = re.fullmatch(re.escape(rel) + r"#page=(\d+):L(\d+)", row["source_locator"])
            if not match:
                raise ValueError("PDF evidence requires a page-local locator")
            page, line = map(int, match.groups())
            if rel not in records:
                records[rel] = pages_for(input_dir, work, rel)
            record = records[rel]
            if row.get("source_sha256") and row["source_sha256"] != record["sha256"]:
                raise ValueError("source PDF changed since evidence was verified")
            page_text = next((p["text"] for p in record["pages"] if p["page"] == page), None)
            if page_text is None or not 1 <= line <= len(page_text.splitlines()):
                raise ValueError("PDF page or line does not exist")
            quote = row.get("quote")
            if quote:
                first, last = locate(page_text, quote)
                start, end = locate_span(page_text, quote)
                if first != line:
                    raise ValueError("locator does not point to the quoted span")
                if not value_in_quote(row["value"], quote):
                    raise ValueError("quoted span does not contain this evidence value")
                if row.get("page", page) != page or row.get("line_start", first) != first or row.get("line_end", last) != last:
                    raise ValueError("stored span metadata differs from the quoted PDF span")
                if row.get("quote_start", start) != start or row.get("quote_end", end) != end:
                    raise ValueError("stored character offsets differ from the quoted PDF span")
            else:
                # Legacy rows can be replayed, but must resolve near their own line.
                text = "\n".join(page_text.splitlines()[max(0, line-2):line+2])
                if not value_in_quote(row["value"], text):
                    raise ValueError("legacy value is absent near the cited PDF line")
        except (OSError, ValueError) as error:
            issues.append({"eid": row["eid"], "file": rel, "locator": row["source_locator"],
                           "message": str(error)})
    return issues


def source_hashes(rows, cited, input_dir):
    hashes = {}
    for row in rows:
        rel = row.get("source_file", "")
        if row["eid"] in cited and rel.lower().endswith(".pdf") and rel not in hashes:
            try:
                hashes[rel] = L.sha256_file(source_path(input_dir, rel)) if input_dir else None
            except (OSError, ValueError):
                hashes[rel] = None
    return hashes


if __name__ == "__main__":
    import argparse
    import json
    parser = argparse.ArgumentParser(description="Inspect the same PDF page cache used by scan, evidence and audit.")
    parser.add_argument("--input", required=True)
    parser.add_argument("--work", required=True)
    parser.add_argument("--file", required=True)
    parser.add_argument("--page", type=int)
    parser.add_argument("--dump", action="store_true", help="print all page text (otherwise print metadata)")
    args = parser.parse_args()
    try:
        record = pages_for(args.input, args.work, args.file)
        if args.page is not None:
            page = next((p for p in record["pages"] if p["page"] == args.page), None)
            if page is None:
                raise ValueError("PDF page does not exist")
            print("\n".join("L%d: %s" % (i, line) for i, line in enumerate(page["text"].splitlines(), 1)))
        else:
            print(json.dumps(record if args.dump else {k: v for k, v in record.items() if k != "pages"}, ensure_ascii=False, indent=2))
    except (OSError, ValueError) as error:
        parser.exit(1, str(error) + "\n")
