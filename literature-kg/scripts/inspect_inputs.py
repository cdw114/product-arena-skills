#!/usr/bin/env python3
"""Phase A: inspect the input bundle, build the paragraph store and the source registry.

Usage:
  python3 scripts/inspect_inputs.py --input /input --work /app/work [--profile competition]

Writes:
  <work>/input_inventory.json          what was found, roles, counts, missing
  <work>/paragraphs/<source_id>.jsonl   one record per paragraph (the quote store)
  <work>/sources.json                   registry built from corpus-manifest.json (fallback: inferred)
  <work>/contract.json                  output_contract + case_id + questions copied from case.json
  <work>/scope.json                     auto-scaffolded from case.json.questions when absent

Tolerant to: JSON / JSONL / Markdown / plain text / JATS XML inputs, missing files, nested wrappers.
"""
from __future__ import annotations

import argparse
import hashlib
import io
import json
import logging
import os
import re
import shutil
import subprocess
import sys
sys.dont_write_bytecode = True
import xml.etree.ElementTree as ET
from collections import defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from kg_common import (  # noqa: E402
    append_change_log, read_json, read_jsonl, slug, stable_token, write_json, write_jsonl,
)

# ---------------------------------------------------------------------------
# heuristic role detection by filename
# ---------------------------------------------------------------------------
ROLE_RULES = [
    (re.compile(r"corpus-manifest", re.I), "manifest"),
    (re.compile(r"^material\.json$|material[-_.]index|paragraphs[-_.]index", re.I), "material_index"),
    (re.compile(r"case\.json$", re.I), "case"),
    (re.compile(r"task\.md$|task\.txt$|README", re.I), "task"),
    (re.compile(r"\.xml$", re.I), "jats_xml"),
    (re.compile(r"resources\.ya?ml$", re.I), "resources"),
]
NON_CORPUS_TXT = {"github_url.txt", "requirements.txt", "license.txt"}


def role_of(path: Path) -> str:
    n = path.name
    for rx, role in ROLE_RULES:
        if rx.search(n):
            return role
    suffix = path.suffix.lower()
    if suffix == ".pdf":
        return "pdf"
    if suffix in (".json", ".jsonl"):
        if "primary" in n.lower():
            return "paper_primary"
        if "secondary" in n.lower():
            return "paper_secondary"
        return "paper_unknown"
    if suffix == ".md":
        return "markdown_unknown"
    if suffix == ".txt" and n.lower() not in NON_CORPUS_TXT:
        return "text_unknown"
    return "other"


# ---------------------------------------------------------------------------
# generic paragraph extraction from arbitrary JSON structures
# ---------------------------------------------------------------------------
ID_KEYS = ["paragraph_id", "paragraphId", "pid", "id", "para_id", "p_id", "resourceId"]
TEXT_KEYS = ["text", "content", "body", "paragraph", "plain_text", "value"]
SRC_KEYS = ["source_id", "sourceId", "doi", "paper_id", "paperId", "document_id", "doc_id", "work"]
SEC_KEYS = ["section", "section_path", "sectionPath", "heading", "section_title", "path"]
PAGE_KEYS = ["page", "page_number", "pageNumber", "pdf_page"]
NESTED_LIST_KEYS = ("sections", "paragraphs", "blocks", "passages", "subsections", "children")
STRING_LIST_KEYS = ("paragraphs", "blocks", "passages", "chunks")
METADATA_ONLY_KEYS = {"title", "name", "doi", "source_id", "sourceId", "authors", "role", "license", "year", "venue"}
SKIP_WALK_KEYS = {"headers_footers", "pages", "section_stats"}


def _first(d, keys):
    for k in keys:
        if k in d and d[k] not in (None, ""):
            return d[k]
    return None


def _join_sec(parent_sec: str, seg: str) -> str:
    seg = str(seg or "").strip()
    if not seg:
        return parent_sec
    if not parent_sec:
        return seg
    parts = [p.strip() for p in parent_sec.split(" / ") if p.strip()]
    if parts and parts[-1] == seg:
        return parent_sec
    return f"{parent_sec} / {seg}"


def walk_records(obj, src_hint, out, stem="doc"):
    """Iterative paragraph finder preserving nested section paths and abstract/plain lists."""
    stack = [(obj, src_hint, "", 0)]

    def syn_pid(text: str, src_val, suffix=None):
        src_tok = stable_token(str(src_val or stem))[:20]
        if suffix:
            return f"json:{src_tok}-{suffix}"
        h = hashlib.sha256(text.encode("utf-8")).hexdigest()[:10]
        return f"json:{src_tok}-{h}"

    while stack:
        cur, src, sec_path, depth = stack.pop()
        if depth > 14:
            continue
        if isinstance(cur, dict):
            local_src = _first(cur, SRC_KEYS) or src
            sec_val = _first(cur, SEC_KEYS)
            if isinstance(sec_val, list):
                sec_val = " / ".join(str(x) for x in sec_val if str(x).strip())
            has_nested = any(isinstance(cur.get(k), list) for k in NESTED_LIST_KEYS)
            # Never treat paper-level title as a section heading
            is_paper_meta = (
                any(k in cur for k in ("doi", "DOI", "authors", "source_id", "sourceId", "abstract", "sections", "references", "year", "venue", "keywords"))
            )
            if not sec_val and isinstance(cur.get("title"), str) and cur["title"].strip() and not is_paper_meta:
                sec_val = cur["title"].strip()
            local_sec = _join_sec(sec_path, str(sec_val)) if sec_val else sec_path

            # Extract top-level/section abstract string if present
            abstract_val = cur.get("abstract")
            if isinstance(abstract_val, str) and abstract_val.strip():
                abs_text = abstract_val.strip()
                out.append({
                    "paragraph_id": syn_pid(abs_text, local_src, "abstract"),
                    "source_id": str(local_src) if local_src else None,
                    "section_path": "Abstract",
                    "text": abs_text,
                    "page": _first(cur, PAGE_KEYS),
                    "_synthetic": True,
                })

            txt = _first(cur, TEXT_KEYS)
            pid = _first(cur, ID_KEYS)
            emitted = False
            if isinstance(txt, str) and txt.strip():
                looks_like_para = pid is not None or (
                    not has_nested
                    and any(k in cur and isinstance(cur[k], str) for k in ("text", "paragraph", "plain_text", "body", "content"))
                    and not (set(cur.keys()) <= METADATA_ONLY_KEYS)
                )
                if looks_like_para:
                    own_sec = _first(cur, SEC_KEYS)
                    if isinstance(own_sec, list):
                        own_sec = " / ".join(str(x) for x in own_sec if str(x).strip())
                    para_sec = _join_sec(sec_path, str(own_sec)) if own_sec else sec_path
                    kind_val = str(cur.get("kind") or "").strip().lower()
                    if not para_sec and kind_val in ("table", "caption", "equation"):
                        para_sec = kind_val.capitalize()
                    row_obj = {
                        "paragraph_id": str(pid) if pid is not None else syn_pid(txt, local_src),
                        "source_id": str(local_src) if local_src else None,
                        "section_path": para_sec,
                        "text": txt,
                        "page": _first(cur, PAGE_KEYS),
                        "_synthetic": pid is None,
                    }
                    if kind_val == "document_title":
                        row_obj["_doc_title"] = txt.strip()
                    out.append(row_obj)
                    emitted = True
            if emitted and not has_nested:
                continue

            # Walk children in forward order (push reversed onto LIFO stack)
            for k, v in reversed(list(cur.items())):
                if k in SKIP_WALK_KEYS or (k == "abstract" and isinstance(v, str)):
                    continue
                if k in STRING_LIST_KEYS and isinstance(v, list) and all(isinstance(x, str) for x in v):
                    for s_val in v:
                        s_clean = s_val.strip()
                        if s_clean:
                            out.append({
                                "paragraph_id": syn_pid(s_clean, local_src),
                                "source_id": str(local_src) if local_src else None,
                                "section_path": local_sec,
                                "text": s_clean,
                                "page": _first(cur, PAGE_KEYS),
                                "_synthetic": True,
                            })
                    continue
                if isinstance(v, (dict, list)):
                    stack.append((v, local_src, local_sec, depth + 1))
        elif isinstance(cur, list):
            for v in reversed(cur):
                if isinstance(v, (dict, list)):
                    stack.append((v, src, sec_path, depth + 1))


def _build_section_lookup(sections: list) -> tuple[dict[str, str], dict[str, str]]:
    """Map block IDs and section anchor IDs from a nested sections tree to section_path strings."""
    by_block, by_anchor = {}, {}

    def walk_sec(nodes, parent=""):
        for sec in nodes:
            if not isinstance(sec, dict):
                continue
            title = str(sec.get("title") or "").strip()
            num = str(sec.get("number") or "").strip()
            label = f"{num} {title}".strip() if (num and title and not title.startswith(num)) else (title or num)
            cur_path = _join_sec(parent, label) if label else parent
            anchor = sec.get("id") or sec.get("anchor")
            if anchor and cur_path:
                by_anchor[str(anchor)] = cur_path
                by_block.setdefault(str(anchor), cur_path)
            for bid in sec.get("block_ids") or []:
                if cur_path:
                    by_block[str(bid)] = cur_path
            if isinstance(sec.get("children"), list):
                walk_sec(sec["children"], cur_path)

    walk_sec(sections)
    return by_block, by_anchor


def extract_from_json(path: Path, src_hint):
    try:
        data = read_json(path)
    except json.JSONDecodeError:
        return extract_from_jsonl(path, src_hint)
    out = []
    walk_records(data, src_hint, out, stem=path.stem)
    if isinstance(data, dict) and isinstance(data.get("blocks"), list) and isinstance(data.get("sections"), list):
        by_block, by_anchor = _build_section_lookup(data["sections"])
        active_sec = ""
        for row in out:
            pid = row.get("paragraph_id", "")
            if pid in by_anchor:
                active_sec = by_anchor[pid]
            if not row.get("section_path"):
                row["section_path"] = by_block.get(pid) or active_sec
    return out


def extract_from_jsonl(path: Path, src_hint):
    out = []
    active_heading = ""
    seen_pid_texts: dict[tuple[str | None, str], list[str]] = {}
    for rec in read_jsonl(path):
        before = len(out)
        walk_records(rec, src_hint, out, stem=path.stem)
        kind_val = str(rec.get("kind") or "").strip().lower() if isinstance(rec, dict) else ""
        if kind_val in ("heading", "section_heading", "section_title") and len(out) > before:
            active_heading = out[before]["text"].strip()
        for row in out[before:]:
            if not row.get("section_path") and active_heading and kind_val not in ("heading", "section_heading", "section_title", "document_title"):
                row["section_path"] = active_heading
            pid = row["paragraph_id"]
            key = (row.get("source_id"), pid)
            texts = seen_pid_texts.setdefault(key, [])
            if row["text"] not in texts:
                texts.append(row["text"])
                idx = len(texts)
            else:
                idx = texts.index(row["text"]) + 1
            if idx > 1:
                row["paragraph_id"] = f"{pid}#{idx}"
    return out


HEAD_RE = re.compile(r"^(#{1,6})\s+(.*\S)\s*$")
_STRUCTURED_LINE_RE = re.compile(r"^(?:\|.*|\+-+[-+]*|[-*+]\s+.+|\d+[.)]\s+.+)$")


def _flush_md_buf(buf, out, sec, path, src_hint, n):
    if not buf or not "".join(buf).strip():
        return n
    n += 1
    structured = sum(1 for ln in buf if _STRUCTURED_LINE_RE.match(ln)) >= 2 or any(ln.startswith("|") for ln in buf)
    text = ("\n".join(buf) if structured else " ".join(buf)).strip()
    page = None
    for heading in reversed(sec):
        match = re.fullmatch(r"physical PDF page ([1-9]\d*)(?:\s+[-–—:]\s+.+)?", heading.strip(), re.I)
        if match:
            page = int(match.group(1))
            break
    out.append({
        "paragraph_id": f"md:{slug(path.stem)}-{n}",
        "source_id": src_hint,
        "section_path": " / ".join(sec),
        "text": text,
        "page": page,
    })
    return n


def extract_from_markdown(path: Path, src_hint):
    """Markdown: headings define section_path, non-empty blocks become paragraphs."""
    lines = path.read_text(encoding="utf-8-sig").splitlines()
    if lines and lines[0].strip() == "---":
        end = next((i for i, line in enumerate(lines[1:], 1) if line.strip() == "---"), None)
        if end is not None:
            for line in lines[1:end]:
                match = re.fullmatch(r"(?:doi|source_id):\s*(.+)", line.strip(), flags=re.I)
                if match:
                    src_hint = match.group(1).strip().strip("\"'")
            lines = lines[end + 1:]
    out, sec, buf, n = [], [], [], 0
    for ln in lines:
        m = HEAD_RE.match(ln)
        if m:
            n = _flush_md_buf(buf, out, sec, path, src_hint, n)
            buf = []
            level = len(m.group(1))
            sec = sec[: level - 1] + [m.group(2).strip()]
            continue
        if ln.strip() == "":
            n = _flush_md_buf(buf, out, sec, path, src_hint, n)
            buf = []
            continue
        buf.append(ln.strip())
    _flush_md_buf(buf, out, sec, path, src_hint, n)
    return out


def check_pdf_coverage(raw, paragraphs):
    """Detect numeric lines lost between extracted page text and the store."""
    stored = re.sub(r"\s+", " ", " ".join(row["text"] for row in paragraphs))
    return [line for line in raw.splitlines() if re.search(r"\d|\([HD]\)", line)
            and re.sub(r"\s+", " ", line).strip() not in stored]


def extract_from_pdf(path: Path, src_hint, work: Path, extractor="auto"):
    folder = work / "pdf-extraction" / stable_token(path.name)
    folder.mkdir(parents=True, exist_ok=True)
    executable = None if extractor == "pypdf" else shutil.which("pdftotext")
    if not executable and extractor.startswith("pdftotext-"):
        raise ValueError(f"{extractor} requested but pdftotext is not on PATH")
    if executable:
        mode = "-layout" if extractor == "pdftotext-layout" else "-raw"
        extracted = subprocess.run([executable, mode, "-enc", "UTF-8", str(path), "-"],
                                   capture_output=True, encoding="utf-8", errors="strict", timeout=120)
        if extracted.returncode:
            raise ValueError(f"pdftotext failed: {extracted.stderr.strip()}")
        pages = extracted.stdout.split("\f")
        engine = f"pdftotext {mode}"
    else:
        try:
            from pypdf import PdfReader
        except ImportError as exc:
            message = ("pypdf requested but not importable in this interpreter" if extractor == "pypdf"
                       else "PDF extraction requires pdftotext or pypdf; supply page-labelled text/JSONL if unavailable")
            raise ValueError(message) from exc
        diagnostics = io.StringIO()
        handler = logging.StreamHandler(diagnostics)
        logger = logging.getLogger("pypdf")
        propagate = logger.propagate
        logger.addHandler(handler)
        logger.propagate = False
        try:
            pages = [page.extract_text() or "" for page in PdfReader(path).pages]
        except Exception as exc:
            raise ValueError(f"pypdf extraction failed: {exc}") from exc
        finally:
            logger.removeHandler(handler)
            logger.propagate = propagate
            (folder / "extractor-warnings.log").write_text(diagnostics.getvalue(), encoding="utf-8")
        engine = "pypdf"
    if executable and pages and not pages[-1].strip():
        pages.pop()
    rows, reports = [], []
    for page, raw in enumerate(pages, 1):
        (folder / f"p{page:02d}.txt").write_text(raw, encoding="utf-8")
        page_rows = []
        # Keep every line, including footnotes, lone capitals and numeric rows.
        for block in re.split(r"\n\s*\n", raw):
            lines = block.strip().splitlines()
            for start in range(0, len(lines), 40):
                text = "\n".join(lines[start:start + 40]).strip()
                if text:
                    page_rows.append({"paragraph_id": f"pdf:{stable_token(path.name)}-p{page:02d}-b{len(page_rows) + 1:03d}",
                                      "source_id": src_hint, "section_path": "", "text": text, "page": page})
        missing = check_pdf_coverage(raw, page_rows)
        table_labels = sorted(set(re.findall(r"\bTable\s+S?\d+", raw, re.I)))
        figure_labels = sorted(set(re.findall(r"\b(?:Figure|Fig\.?)\s+S?\d+", raw, re.I)))
        damaged = sorted({f"U+{ord(ch):04X}" for ch in raw if "\ue000" <= ch <= "\uf8ff" or ch == "\ufffd"})
        reports.append({"page": page, "blocks": len(page_rows), "missing_numeric_lines": missing,
                        "table_labels": table_labels, "figure_labels": figure_labels,
                        "suspect_characters": damaged,
                        "review_reasons": [label for label, applies in (
                            ("table mentions: verify row, column, and footnote on the page", table_labels),
                            ("figure mentions: locate the actual caption", figure_labels),
                            ("private-use or replacement characters", damaged),
                        ) if applies],
                        "isotope_rows": re.findall(r"\([HD]\)[^\n]*", raw)})
        rows.extend(page_rows)
    write_json(folder / "coverage.json", {"engine": engine, "requested_extractor": extractor, "pages": reports,
               "extractor_warnings_file": "extractor-warnings.log" if engine == "pypdf" else None,
               "limits": "Coverage compares extracted text to stored blocks. Verify task-critical tables against PDF pages."})
    if not rows or any(not p["blocks"] or p["missing_numeric_lines"] for p in reports):
        raise ValueError(f"PDF has empty pages or missing numeric lines; inspect {folder / 'coverage.json'}")
    return rows, str(folder / "coverage.json")


def extract_from_text(path: Path, src_hint):
    """Plain text: split on blank lines into synthetic 'txt:<slug>-<n>' paragraphs."""
    raw = path.read_text(encoding="utf-8-sig")
    blocks = re.split(r"\r?\n\s*\r?\n", raw)
    out = []
    for block in blocks:
        text = re.sub(r"\s+", " ", block).strip()
        if not text:
            continue
        n = len(out) + 1
        out.append({
            "paragraph_id": f"txt:{slug(path.stem)}-{n}",
            "source_id": src_hint,
            "section_path": "",
            "text": text,
            "page": None,
        })
    return out


def extract_from_jats(path: Path, src_hint):
    """JATS XML: extracts abstract, body, back appendices, table-wrap, and fig captions."""
    root = ET.parse(path).getroot()
    for element in root.iter():
        element.tag = element.tag.split("}")[-1]
    articles = [root] if root.tag == "article" else root.findall(".//article")
    if len(articles) != 1:
        raise ValueError("expected one JATS article per file")
    article = articles[0]
    meta = article.find("front/article-meta")
    ids = meta.findall("article-id") if meta is not None else []
    doi = next(((item.text or "").strip() for item in ids if item.get("pub-id-type") == "doi"), "")
    source = doi or src_hint
    out = []

    excluded = {"graphic", "media", "inline-graphic", "object-id"}

    def text_parts(element):
        if element.tag == "alternatives":
            preferred = ("tex-math", "textual-form", "math")
            chosen = None
            for tag_name in preferred:
                for child in element:
                    if child.tag == tag_name and "".join(child.itertext()).strip():
                        chosen = child
                        break
                if chosen is not None:
                    break
            if chosen is None:
                chosen = next((c for c in element if "".join(c.itertext()).strip()), None)
            if chosen is not None:
                yield from text_parts(chosen)
            yield element.tail or ""
            return
        yield element.text or ""
        for child in element:
            if child.tag not in excluded:
                yield from text_parts(child)
            yield child.tail or ""

    def text_of(el):
        return re.sub(r"\s+", " ", "".join(text_parts(el))).strip()

    def pid_of(el, fallback):
        return el.get("id") or el.get("{http://www.w3.org/XML/1998/namespace}id") or fallback

    def extract_table_wrap(el, titles, anchor):
        parts = []
        label_el = el.find("label")
        label = text_of(label_el) if label_el is not None else ""
        cap_el = el.find("caption")
        cap = text_of(cap_el) if cap_el is not None else ""
        header_line = " ".join(x for x in (label, cap) if x).strip()
        if header_line:
            parts.append(header_line)
        for tr in el.findall(".//tr"):
            cells = [text_of(cell) for cell in tr if cell.tag in ("th", "td")]
            row_txt = " | ".join(cells).strip()
            if row_txt:
                parts.append(row_txt)
        foot_el = el.find("table-wrap-foot")
        if foot_el is not None:
            ft = text_of(foot_el)
            if ft:
                parts.append(ft)
        full = "\n".join(parts).strip()
        if full:
            sec = " / ".join(titles + ["Table"]) if titles else "Table"
            out.append({
                "paragraph_id": pid_of(el, f"jats:{anchor}"),
                "source_id": source,
                "section_path": sec,
                "text": full,
                "page": None,
            })

    def extract_fig(el, titles, anchor):
        label_el = el.find("label")
        label = text_of(label_el) if label_el is not None else ""
        cap_el = el.find("caption")
        if cap_el is None:
            if label:
                out.append({
                    "paragraph_id": pid_of(el, f"jats:{anchor}"),
                    "source_id": source,
                    "section_path": " / ".join(titles + ["Figure"]) if titles else "Figure",
                    "text": label,
                    "page": None,
                })
            return
        cap_ps = cap_el.findall("p")
        sec = " / ".join(titles + ["Figure"]) if titles else "Figure"
        if cap_ps:
            for idx_p, cp in enumerate(cap_ps, 1):
                txt = text_of(cp)
                if not txt:
                    continue
                if idx_p == 1 and label and not txt.lower().startswith(label.lower()):
                    txt = f"{label}: {txt}"
                fallback_id = pid_of(el, f"jats:{anchor}") if len(cap_ps) == 1 else f"{pid_of(el, f'jats:{anchor}')}.p{idx_p}"
                out.append({
                    "paragraph_id": pid_of(cp, fallback_id),
                    "source_id": source,
                    "section_path": sec,
                    "text": txt,
                    "page": None,
                })
        else:
            txt = text_of(cap_el)
            if txt:
                if label and not txt.lower().startswith(label.lower()):
                    txt = f"{label}: {txt}"
                out.append({
                    "paragraph_id": pid_of(el, f"jats:{anchor}"),
                    "source_id": source,
                    "section_path": sec,
                    "text": txt,
                    "page": None,
                })

    def walk(section, titles, position):
        title = section.find("title")
        if title is not None:
            titles = titles + [text_of(title)]
        for index, element in enumerate(section, 1):
            anchor = f"{position}.{index}"
            if element.tag in ("sec", "list", "list-item", "disp-quote", "boxed-text", "app", "app-group"):
                walk(element, titles, anchor)
            elif element.tag == "table-wrap":
                extract_table_wrap(element, titles, anchor)
            elif element.tag == "fig":
                extract_fig(element, titles, anchor)
            elif element.tag == "p" and (text := text_of(element)):
                out.append({
                    "paragraph_id": pid_of(element, f"jats:{anchor}"),
                    "source_id": source,
                    "section_path": " / ".join(titles),
                    "text": text,
                    "page": None,
                })

    if meta is not None:
        for i, abstract in enumerate(meta.findall("abstract"), 1):
            walk(abstract, ["Abstract"], f"abstract.{i}")
    body = article.find("body")
    if body is not None:
        walk(body, [], "body")
    back_app = article.find("back/app-group")
    if back_app is not None:
        walk(back_app, ["Appendix"], "appendix")
    return out


def sha256_of(path: Path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


# ---------------------------------------------------------------------------
# manifest and case handling
# ---------------------------------------------------------------------------
def parse_manifest(path: Path):
    """Return list of source records {source_id, doi, title, authors, role, license, source_hash}."""
    data = read_json(path)
    raw = []
    if isinstance(data, list):
        raw = data
    elif isinstance(data, dict):
        for k in ("papers", "items", "documents", "sources", "corpus", "works", "records"):
            if isinstance(data.get(k), list):
                raw = data[k]
                break
        if not raw:
            raw = [v for v in data.values() if isinstance(v, (dict, list))]
            raw = [x for x in raw if isinstance(x, dict)] or [data]
    recs = []
    for r in raw:
        if not isinstance(r, dict):
            continue
        doi = _first(r, ["doi", "DOI", "root_doi", "rootDoi"])
        recs.append({
            "source_id": str(_first(r, ["source_id", "sourceId", "id"]) or doi or ""),
            "doi": doi,
            "title": _first(r, ["title", "name"]),
            "authors": _first(r, ["authors", "author", "creators"]),
            "role": _first(r, ["role", "part", "kind"]) or ("primary" if len(recs) == 0 else "secondary"),
            "license": _first(r, ["license", "licence", "rights"]),
            "source_hash": _first(r, ["source_hash", "sourceHash", "hash", "sha256", "content_hash", "checksum"]),
            "files": _first(r, ["files", "file", "paths", "path"]) or [],
            "raw_keys": sorted(r.keys()),
        })
    return recs


def doi_key(value):
    value = str(value or "").strip().lower()
    return re.sub(r"^(?:https?://(?:dx\.)?doi\.org/|doi:\s*)", "", value)


def declared_sources(records):
    sources, aliases, papers = {}, {}, {}
    for record in records:
        source_id = record["source_id"]
        if not source_id:
            continue
        doi = doi_key(record.get("doi")) or doi_key(source_id)
        if not doi.startswith("10."):
            doi = ""
        title = " ".join(str(record.get("title") or "").casefold().split())
        authors = record.get("authors")
        author_key = tuple(sorted(str(author).casefold() for author in (authors if isinstance(authors, list) else [authors]))) if authors else ()
        paper_key = (title, author_key)
        canonical = aliases.get(source_id) or aliases.get(doi)
        candidate = papers.get(paper_key)
        if canonical is None and candidate and (not doi or not sources[candidate].get("doi")):
            canonical = candidate
        if canonical is None:
            canonical = source_id
            record["files"] = []
            sources[canonical] = record
            if title and author_key:
                papers[paper_key] = canonical
        elif doi and not sources[canonical].get("doi"):
            sources[canonical]["doi"] = record.get("doi") or doi
        aliases[source_id] = canonical
        if doi:
            aliases[doi] = canonical
    return sources, aliases


def _norm_manifest_path(p: str) -> str:
    s = str(p).replace("\\", "/").strip()
    if s.startswith("/input/"):
        s = s[len("/input/"):]
    while s.startswith("./"):
        s = s[2:]
    return s


def file_hint(path, relative, declared_files, sources):
    norm_rel = _norm_manifest_path(relative)
    direct = [sid for sid, names in declared_files if norm_rel in names or path.name in names]
    if direct:
        return direct[0] if len(set(direct)) == 1 else None
    if role_of(path) != "material_index":
        expected = path.stem.lower()
        for role in ("primary", "secondary"):
            candidates = [sid for sid, source in sources.items() if source["role"] == role]
            if expected.startswith(role) and len(candidates) == 1:
                return candidates[0]
    return None


def extract_case_questions(case: dict) -> list[dict]:
    """Normalize case.json['questions'] into [{'id': ..., 'question': ...}]."""
    raw = case.get("questions")
    if not isinstance(raw, list):
        return []
    out = []
    seen_ids = set()
    for i, item in enumerate(raw, 1):
        if isinstance(item, str) and item.strip():
            qid = f"Q{i}"
            while qid in seen_ids:
                qid = f"Q{i}_{len(seen_ids)}"
            seen_ids.add(qid)
            out.append({"id": qid, "question": item.strip()})
        elif isinstance(item, dict):
            qtext = _first(item, ["question", "text", "prompt", "query"])
            if not isinstance(qtext, str) or not qtext.strip():
                continue
            qid = str(_first(item, ["id", "qid", "question_id"]) or f"Q{i}")
            if qid in seen_ids:
                qid = f"{qid}_{i}"
            seen_ids.add(qid)
            out.append({"id": qid, "question": qtext.strip(), **{
                key: item[key] for key in ("requires_path", "required_observation_fields", "min_visual_reviews",
                                           "requires_compound_cells", "required_sources")
                if key in item
            }})
    return out


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--input", default="/input")
    ap.add_argument("--out")
    ap.add_argument("--work", default=os.environ.get("KG_WORK", "/app/work"))
    ap.add_argument("--profile", choices=("general", "competition"), default="general")
    ap.add_argument("--pdf-extractor", choices=("auto", "pdftotext-raw", "pdftotext-layout", "pypdf"), default="auto",
                    help="select the local PDF text extractor explicitly when layout or word spacing is damaged")
    args = ap.parse_args()

    inp = Path(args.input)
    work = Path(args.work)
    out_inv = Path(args.out) if args.out else work / "input_inventory.json"
    if inp.resolve() == work.resolve():
        ap.error("--input and --work must be different directories")
    skip = {".git", "__pycache__", ".venv", "node_modules", ".cache"}
    files = [p for p in sorted(inp.rglob("*")) if p.is_file()
             and not (set(p.relative_to(inp).parts) & skip)
             and work.resolve() not in p.resolve().parents and p.resolve() != out_inv.resolve()]
    names = {p.name for p in files}
    expected = ("case.json", "task.md", "corpus-manifest.json", "material.json",
                "primary-material.json", "secondary-material.json") if args.profile == "competition" else ()
    warnings = []
    inventory = {"input_dir": str(inp), "exists": inp.exists(), "profile": args.profile,
                 "pdf_extractor": args.pdf_extractor, "files": [],
                 "missing_expected": [name for name in expected if name not in names], "warnings": warnings}

    case = {}
    case_path = next((p for p in files if role_of(p) == "case"), None)
    if case_path:
        try:
            case = read_json(case_path)
            if not isinstance(case, dict):
                raise ValueError("expected a JSON object")
        except (ValueError, OSError) as exc:
            warnings.append(f"case.json unreadable: {exc}")
            case = {}
    task_path = next((p for p in files if p.name.lower() in ("task.md", "task.txt")), None)
    if task_path is None and args.profile == "competition" and (inp.parent / "task.md").is_file():
        task_path = inp.parent / "task.md"
        inventory["missing_expected"] = [name for name in inventory["missing_expected"] if name != "task.md"]
    case_questions = extract_case_questions(case)
    contract = {
        "case_id": case.get("case_id") or case.get("id") or case.get("caseId") or "unknown",
        "output_contract": case.get("output_contract") or case.get("contract") or [],
        "task": case.get("task") or case.get("instruction") or case.get("prompt"),
        "task_path": str(task_path) if task_path else None,
        "root_doi": case.get("doi") or case.get("root_doi"),
        "root_title": case.get("title"),
        "root_authors": case.get("authors"),
        "questions": case_questions,
        "raw_keys": sorted(case),
    }

    records = []
    manifest_path = next((p for p in files if role_of(p) == "manifest"), None)
    if manifest_path:
        try:
            records = parse_manifest(manifest_path)
        except (OSError, ValueError, TypeError) as exc:
            warnings.append(f"manifest unreadable: {exc}")
    declared_files = []
    for record in records:
        paths = record["files"]
        norm_paths = [_norm_manifest_path(p) for p in (paths if isinstance(paths, list) else [paths]) if p]
        declared_files.append((record["source_id"], norm_paths))
    sources, aliases = declared_sources(records)
    for role in ("primary", "secondary"):
        role_sids = [sid for sid, src in sources.items() if src.get("role") == role]
        if len(role_sids) == 1:
            aliases.setdefault(role, role_sids[0])

    def canonical_id(raw):
        key = doi_key(raw)
        return aliases.get(raw, aliases.get(key, key if key.startswith("10.") else raw))

    declared_files = [(canonical_id(sid), paths) for sid, paths in declared_files if sid]
    for _, paths in declared_files:
        for name in paths:
            if not (inp / name).is_file() and Path(name).name not in names:
                warnings.append(f"manifest file missing: {name}")

    seen, seen_by_text, dedup_count = {}, {}, 0
    source_files, json_sources, unreadable = defaultdict(set), set(), set()

    def input_order(path):
        return {"material_index": 1, "markdown_unknown": 2, "text_unknown": 2, "jats_xml": 3}.get(role_of(path), 0)

    for path in sorted(files, key=input_order):
        role = role_of(path)
        relative = path.relative_to(inp).as_posix()
        hint = file_hint(path, relative, declared_files, sources)
        rec = {"path": str(path), "name": path.name, "role": role, "status": "ok", "records": 0, "note": ""}
        inventory["files"].append(rec)
        try:
            rec.update(bytes=path.stat().st_size, sha256=sha256_of(path))
            if role in ("paper_primary", "paper_secondary", "material_index", "paper_unknown"):
                paragraphs = extract_from_json(path, hint)
            elif role == "markdown_unknown":
                paragraphs = extract_from_markdown(path, hint)
            elif role == "text_unknown":
                paragraphs = extract_from_text(path, hint)
            elif role == "jats_xml":
                paragraphs = extract_from_jats(path, hint)
                if not paragraphs:
                    raise ValueError("no readable article paragraphs")
            elif role == "pdf":
                paragraphs, rec["coverage_report"] = extract_from_pdf(path, hint, work, args.pdf_extractor)
                warnings.append(f"{relative}: verify task-critical table row/column assignments and extractor diagnostics against PDF; see {rec['coverage_report']}")
            else:
                continue
        except (OSError, ValueError, ET.ParseError, subprocess.TimeoutExpired) as exc:
            rec.update(status="unreadable", note=str(exc))
            if hint:
                unreadable.add(canonical_id(hint))
            warnings.append(f"{relative}: {exc}")
            continue

        embedded = {canonical_id(row["source_id"]) for row in paragraphs if row["source_id"]}
        if hint and embedded and canonical_id(hint) not in embedded and role != "material_index":
            warnings.append(f"{relative}: embedded source {sorted(embedded)} differs from manifest hint {hint}")
            hint = None
        fallback = hint
        if not fallback and len(embedded) == 1 and role != "material_index":
            fallback = next(iter(embedded))
        if not fallback and not embedded and role != "material_index":
            fallback = relative
        verification = []
        for row in paragraphs:
            is_syn = bool(row.pop("_synthetic", False)) or str(row.get("paragraph_id", "")).startswith(("md:", "jats:", "json:", "txt:", "syn"))
            sid = canonical_id(row["source_id"] or fallback)
            if not sid:
                warnings.append(f"{relative}: no reliable source for paragraph {row['paragraph_id']}; skipped")
                continue
            if is_syn and str(row["paragraph_id"]).startswith("json:"):
                src_tok = stable_token(sid)[:20]
                if row["paragraph_id"].endswith("-abstract"):
                    row["paragraph_id"] = f"json:{src_tok}-abstract"
                else:
                    row["paragraph_id"] = f"json:{src_tok}-{hashlib.sha256(row['text'].encode('utf-8')).hexdigest()[:10]}"
            row.update(source_id=sid, file=relative)
            source_files[sid].add(relative)
            rec["records"] += 1
            if role in ("jats_xml", "markdown_unknown", "text_unknown") and sid in json_sources:
                rec["note"] = "verification only; JSON/JSONL paragraph store is authoritative for this paper"
                verification.append(row)
                continue
            key = sid, row["paragraph_id"]
            text_key = sid, row["text"]
            prior_text_key = seen_by_text.get(text_key)
            if is_syn and prior_text_key is not None:
                prior_row = seen[prior_text_key]
                for field in ("section_path", "page"):
                    if prior_row.get(field) in (None, "") and row.get(field) not in (None, ""):
                        prior_row[field] = row[field]
                dedup_count += 1
                continue
            if not is_syn and prior_text_key is not None and prior_text_key != key:
                prior_row = seen.get(prior_text_key)
                if prior_row and str(prior_row["paragraph_id"]).startswith(("md:", "jats:", "json:", "txt:", "syn")):
                    for field in ("section_path", "page"):
                        if row.get(field) in (None, "") and prior_row.get(field) not in (None, ""):
                            row[field] = prior_row[field]
                    del seen[prior_text_key]
                    seen[key] = row
                    seen_by_text[text_key] = key
                    dedup_count += 1
                    continue
            prior = seen.get(key)
            if prior is None:
                seen[key] = row
                seen_by_text.setdefault(text_key, key)
            elif prior["text"] != row["text"]:
                warnings.append(f"{relative}: text differs for {sid}/{row['paragraph_id']}; retained {prior['file']}")
            else:
                for field in ("section_path", "page"):
                    if prior.get(field) in (None, "") and row.get(field) not in (None, ""):
                        prior[field] = row[field]
                if prior.get("file") != row.get("file"):
                    dedup_count += 1
        if role in ("paper_primary", "paper_secondary", "material_index", "paper_unknown"):
            json_sources.update(canonical_id(row["source_id"] or fallback) for row in paragraphs
                                if row["source_id"] or fallback)
        if verification:
            subdir = "jats-verification" if role == "jats_xml" else "alternate-verification"
            check_file = work / subdir / f"{stable_token(relative)}.jsonl"
            write_jsonl(check_file, verification)
            rec["verification_paragraphs"] = str(check_file)

    by_source = defaultdict(list)
    doc_titles = {}
    for row in seen.values():
        doc_t = row.pop("_doc_title", None)
        if doc_t and row["source_id"] not in doc_titles:
            doc_titles[row["source_id"]] = doc_t
        by_source[row["source_id"]].append(row)
    for sid in source_files:
        if sid not in sources:
            sources[sid] = {
                "source_id": sid, "doi": sid if sid.startswith("10.") else None,
                "title": doc_titles.get(sid), "authors": None, "role": "secondary" if sources else "primary",
                "license": None, "source_hash": None,
            }
            if manifest_path:
                warnings.append(f"source {sid} inferred from inputs; not present in manifest")
        elif not sources[sid].get("title") and doc_titles.get(sid):
            sources[sid]["title"] = doc_titles[sid]
    # Enrich the single primary source from case-level root metadata (never touch secondary sources)
    primary_sources = [s for s in sources.values() if s.get("role") == "primary"]
    if len(primary_sources) == 1:
        ps = primary_sources[0]
        if not ps.get("doi") and contract["root_doi"]:
            ps["doi"] = contract["root_doi"]
        if not ps.get("title") and contract["root_title"]:
            ps["title"] = contract["root_title"]
        if not ps.get("authors") and contract["root_authors"]:
            ps["authors"] = contract["root_authors"]

    for sid, source in sources.items():
        files_used = sorted(source_files[sid])
        source.update(
            files=files_used,
            duplicate_formats=files_used[1:],
            paragraph_count=len(by_source[sid]),
            status="ok" if by_source[sid] else "unreadable" if sid in unreadable else "missing",
        )

    pdir = work / "paragraphs"
    if not any(by_source.values()):
        warnings.append("No readable corpus paragraphs indexed; inspect source files before building the graph")
    store_files = []
    for sid, rows in sorted(by_source.items()):
        if rows:
            name = f"{stable_token(sid)}.jsonl"
            write_jsonl(pdir / name, rows)
            store_files.append(name)
    write_json(pdir / "index.json", store_files)
    inventory.update(
        paragraph_store=str(pdir),
        files_per_source={s["source_id"]: s["files"] for s in sources.values()},
        paragraph_counts={sid: len(rows) for sid, rows in by_source.items()},
        deduplicated_paragraphs=dedup_count,
        synthetic_ids=sorted({
            row["paragraph_id"].split(":")[0] + ":"
            for row in seen.values()
            if row["paragraph_id"].startswith(("md:", "jats:", "json:", "txt:", "syn"))
        }),
    )
    write_json(work / "contract.json", contract)
    write_json(work / "sources.json", list(sources.values()))
    write_json(out_inv, inventory)
    if case_questions and not (work / "scope.json").exists():
        scope_obj = {
            "focus": [],
            "out_of_scope": [],
            "assumptions": [],
            "questions": case_questions,
        }
        if args.profile == "competition":
            scope_obj["min_queries"] = 3
        write_json(work / "scope.json", scope_obj)
    append_change_log(work, "inspect_inputs", f"indexed {len(seen)} paragraphs across {len(by_source)} source(s)")
    print(json.dumps({
        "case_id": contract["case_id"],
        "task_path": contract["task_path"],
        "output_contract": contract["output_contract"],
        "questions_count": len(case_questions),
        "missing_expected": inventory["missing_expected"],
        "paragraph_counts": inventory["paragraph_counts"],
        "warnings": warnings,
    }, ensure_ascii=False))


if __name__ == "__main__":
    main()
