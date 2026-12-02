#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
refmgr.py — canonical reference & citation model for the reference-management skill.

Design principle
----------------
Everything downstream works on *stable* keys, never on numbers:

    library entry  --(ref_id)-->  manuscript citation marker
                                        |
                                   numbering pass (derived, deterministic)
                                        |
                              body labels == list order == figure/appendix labels

So inserting / deleting / reordering never leaves the body and the reference list
out of sync: numbers are *computed* from first-appearance order every time.

No third-party dependencies. Python >= 3.8. All text I/O is UTF-8.

Public API (used by run_case.py and the agent-facing commands):
    Entry                 canonical record for one bibliographic item
    Library               list of Entry + parse/serialise helpers
    Manuscript            text + section model + citation markers
    Citation              one in-text citation occurrence (set of ref_ids)
    parse_library()       .bib / .ris / .json / .csv / CNKI .txt / free text -> Library
    parse_manuscript()    .md / .txt / .tex / plain text (from docx/pdf) -> Manuscript
    normalise_title()     for dedup
    author_keys()         for dedup
"""
from __future__ import annotations

import csv
import io
import json
import os
import re
import shutil
import subprocess
import unicodedata
from dataclasses import dataclass, field, asdict
from typing import Dict, Iterable, List, Optional, Set, Tuple

__version__ = "1.1.2"

# --------------------------------------------------------------------------------------
# Bibliographic types
# --------------------------------------------------------------------------------------
BIBTEX_TYPES = {
    "article", "inproceedings", "conference", "proceedings", "book", "inbook",
    "incollection", "phdthesis", "mastersthesis", "techreport", "misc", "unpublished",
    "online", "preprint", "dataset", "software", "chapter", "booklet", "manual",
}
TYPE_MAP = {
    # canonical: (bibtex, ris[TY], gbt_type_code, apa_kind)
    "journal-article":   ("article",         "JOUR", "J",     "journal"),
    "conference-paper":  ("inproceedings",   "CPAPER", "C",   "proceedings"),
    "book":              ("book",            "BOOK", "M",     "book"),
    "book-chapter":      ("incollection",    "CHAP", "M",     "chapter"),
    "thesis-phd":        ("phdthesis",       "THES", "D",     "thesis"),
    "thesis-masters":    ("mastersthesis",   "THES", "D",     "thesis"),
    "tech-report":       ("techreport",      "RPRT", "R",     "report"),
    "preprint":          ("misc",            "UNPB", "Z",     "preprint"),
    "webpage":           ("online",          "ELEC", "EB/OL", "webpage"),
    "dataset":           ("dataset",         "DATA", "DS",    "dataset"),
    "software":          ("software",        "COMP", "CP",    "software"),
    "other":             ("misc",            "GEN",  "Z",     "other"),
}
RIS_TO_CANONICAL = {v[1]: k for k, v in TYPE_MAP.items()}
BIBTEX_TO_CANONICAL = {
    "article": "journal-article", "inproceedings": "conference-paper", "conference": "conference-paper",
    "proceedings": "conference-paper", "book": "book", "inbook": "book-chapter",
    "incollection": "book-chapter", "chapter": "book-chapter", "phdthesis": "thesis-phd",
    "mastersthesis": "thesis-masters", "techreport": "tech-report", "misc": "other",
    "unpublished": "preprint", "online": "webpage", "electronic": "webpage",
    "dataset": "dataset", "software": "software", "manual": "other", "booklet": "other",
    "preprint": "preprint",
}


def infer_type(e: dict) -> str:
    """Infer canonical type from a loosely-typed record (BibTeX/RIS/JSON/CNKI fields)."""
    t = (e.get("type") or e.get("entry_type") or e.get("document_type") or "").lower().strip()
    if t in TYPE_MAP:
        return t
    if t in BIBTEX_TO_CANONICAL:
        return BIBTEX_TO_CANONICAL[t]
    if t in RIS_TO_CANONICAL:
        return RIS_TO_CANONICAL[t]
    tt = t.upper()
    if tt in RIS_TO_CANONICAL:
        return RIS_TO_CANONICAL[tt]
    if any(k in t for k in ("期刊", "journal", "article")):
        return "journal-article"
    if any(k in t for k in ("会议", "conference", "proceedings", "symposium")):
        return "conference-paper"
    if any(k in t for k in ("硕士", "master")):
        return "thesis-masters"
    if any(k in t for k in ("博士", "学位", "thesis", "dissertation")):
        return "thesis-phd"
    if any(k in t for k in ("专著", "图书", "book")):
        return "book"
    if any(k in t for k in ("报告", "report")):
        return "tech-report"
    if any(k in t for k in ("预印", "preprint")):
        return "preprint"
    if any(k in t for k in ("网页", "电子", "web", "online")):
        return "webpage"
    # heuristics
    if e.get("journal") or e.get("container_title") or (e.get("source") and not e.get("publisher")):
        return "journal-article"
    if any(k in e for k in ("booktitle", "proceedings_title", "conference")):
        return "conference-paper"
    if "publisher" in e and not e.get("journal"):
        return "book"
    dump = json.dumps(e, ensure_ascii=False).lower()
    if "thesis" in dump or "学位" in dump:
        return "thesis-phd"
    if any(srv in dump for srv in _PREPRINT_SERVERS) or "preprint" in t:
        return "preprint"
    return "other"


_PREPRINT_SERVERS = (
    "arxiv", "corr", "chemrxiv", "biorxiv", "medrxiv",
    "researchsquare", "ssrn", "psyarxiv", "eartharxiv", "socarxiv", "engrxiv", "preprints.org",
)


# --------------------------------------------------------------------------------------
# Identifier helpers (DOI / arXiv)
# --------------------------------------------------------------------------------------
def normalise_doi(doi: str) -> str:
    """Normalise DOI by stripping URL/prefix wrappers while keeping malformed content detectable."""
    s = (doi or "").strip()
    if not s:
        return ""
    stripped = re.sub(r"^https?://(?:dx\.)?doi\.org/", "", s, flags=re.I)
    stripped = re.sub(r"^doi\s*:\s*", "", stripped, flags=re.I)
    stripped = stripped.strip().rstrip(".,;)")
    return stripped or s


def arxiv_id_from_text(text: str) -> str:
    """Extract an arXiv ID (preserving optional version suffix) from text with arXiv context."""
    match = re.search(
        r"arxiv(?:\.org/(?:abs|pdf)/|[:.\s]+(?:preprint\s+)?)(\d{4}\.\d{4,5}|[a-z.\-]+/\d{7})(v\d+)?(?:\.pdf)?",
        text or "", re.I,
    )
    return (match.group(1) + (match.group(2) or "")).lower() if match else ""


def normalise_arxiv_id(raw: str) -> str:
    """Normalise an explicit eprint/arxiv_id field (keeps version suffix vN if present)."""
    s = (raw or "").strip()
    if not s:
        return ""
    m = re.search(
        r"(?:arxiv(?:\.org/(?:abs|pdf)/|[:.\s]+(?:preprint\s+)?))?(\d{4}\.\d{4,5}|[a-z.\-]+/\d{7})(v\d+)?(?:\.pdf)?",
        s, re.I,
    )
    if m:
        return (m.group(1) + (m.group(2) or "")).lower()
    return s.lower()


def base_arxiv_id(raw: str) -> str:
    """Return the versionless base arXiv identifier (e.g. '1706.03762v7' -> '1706.03762')."""
    return re.sub(r"v\d+$", "", normalise_arxiv_id(raw), flags=re.I)


def best_arxiv_id(*texts: str, explicit: Iterable[str] = ()) -> str:
    """Select the highest-specificity arXiv ID across explicit fields and free text (highest vN wins)."""
    cands: List[Tuple[int, int, str]] = []
    rx = re.compile(
        r"arxiv(?:\.org/(?:abs|pdf)/|[:.\s]+(?:preprint\s+)?)(\d{4}\.\d{4,5}|[a-z.\-]+/\d{7})(v\d+)?(?:\.pdf)?",
        re.I,
    )
    for pos, raw in enumerate(explicit):
        nid = normalise_arxiv_id(raw)
        if nid:
            mv = re.search(r"v(\d+)$", nid, re.I)
            cands.append((int(mv.group(1)) if mv else 0, -pos, nid))
    for pos, txt in enumerate(texts):
        for m in rx.finditer(txt or ""):
            ver = int(m.group(2)[1:]) if m.group(2) else 0
            nid = (m.group(1) + (m.group(2) or "")).lower()
            cands.append((ver, -(pos + 100), nid))
    if not cands:
        return ""
    cands.sort(key=lambda x: (x[0], x[1]), reverse=True)
    return cands[0][2]


def base_preprint_doi(doi: str) -> str:
    """Strip trailing version suffixes (.v2, /v3) from versioned preprint DOIs (ChemRxiv, bioRxiv, etc.)."""
    d = normalise_doi(doi).lower()
    if not d:
        return ""
    return re.sub(r"(?:[./])v\d+$", "", d)


def preprint_doi_version(doi: str) -> int:
    d = normalise_doi(doi).lower()
    m = re.search(r"(?:[./])v(\d+)$", d)
    return int(m.group(1)) if m else (1 if d else 0)


def is_preprint_doi(doi: str) -> bool:
    d = normalise_doi(doi).lower()
    return bool(d and any(k in d for k in ("chemrxiv", "10.26434/", "10.1101/", "10.21203/rs.", "10.31219/", "10.31223/", "10.31234/", "10.48550/arxiv", "ssrn")))


def _is_preprint_venue(journal: str, volume: str = "") -> bool:
    jl = (journal or "").strip().lower()
    vl = (volume or "").strip().lower()
    return any(jl == srv or jl.startswith(srv) or srv in jl for srv in _PREPRINT_SERVERS) or vl.startswith("abs/")


@dataclass
class Entry:
    """One bibliographic item in canonical form. Extra fields are kept in `extra`."""
    ref_id: str                                   # stable key, e.g. R001
    type: str = "other"                           # canonical type key
    title: str = ""
    authors: List[str] = field(default_factory=list)   # "Family, Given" or full name as given
    year: Optional[str] = None
    journal: str = ""                             # journal / container / proceedings title
    volume: str = ""
    issue: str = ""
    pages: str = ""
    publisher: str = ""
    address: str = ""
    doi: str = ""
    url: str = ""
    isbn: str = ""
    issn: str = ""
    language: str = ""                            # 'zh' | 'en' | '' (unknown)
    arxiv_id: str = ""
    note: str = ""
    abstract: str = ""
    keywords: List[str] = field(default_factory=list)
    source_file: str = ""                         # which input file / record it came from
    source_key: str = ""                          # original key in that file (BibTeX key, RIS ID ...)
    extra: Dict[str, str] = field(default_factory=dict)
    # provenance / merge bookkeeping
    merged_from: List[str] = field(default_factory=list)
    merge_basis: List[str] = field(default_factory=list)
    verification: Dict[str, object] = field(default_factory=dict)

    # ----------------------------------------------------------------- helpers
    def to_dict(self) -> dict:
        return asdict(self)

    @property
    def sort_title(self) -> str:
        return normalise_title(self.title)

    def author_keys(self) -> List[str]:
        return author_keys(self.authors)

    def fingerprint(self) -> str:
        """Cheap identity fingerprint used for exact-duplicate detection."""
        return "|".join([
            normalise_doi(self.doi).lower(), self.sort_title, ",".join(self.author_keys()[:3]),
            (self.year or "")[:4], self.volume, self.issue, self.pages,
        ])

    def is_incomplete(self) -> List[str]:
        """Fields that the target styles normally require (missing → warn, not error)."""
        missing = []
        if not self.title:
            missing.append("title")
        if not self.authors:
            missing.append("authors")
        if not self.year:
            missing.append("year")
        if self.type == "journal-article":
            if not self.journal:
                missing.append("journal")
            if not self.volume and not self.issue:
                missing.append("volume/issue")
            if not self.pages:
                missing.append("pages")
        if self.type == "conference-paper" and not self.journal:
            missing.append("proceedings")
        if self.type in ("book", "book-chapter") and not self.publisher:
            missing.append("publisher")
        if self.type == "other" and self.extra.get("reflist_n") and not self.journal and not self.publisher and not self.url:
            missing.append("venue")
        return missing

    # ----------------------------------------------------------------- BibTeX
    def to_bibtex(self, key: Optional[str] = None) -> str:
        key = key or self.source_key or self.ref_id
        bt = TYPE_MAP.get(self.type, TYPE_MAP["other"])[0]
        fields: List[Tuple[str, str]] = []
        if self.authors:
            fields.append(("author", " and ".join(_bib_author(a) for a in self.authors)))
        fields.append(("title", "{" + self.title + "}"))
        if self.type == "journal-article":
            if self.journal:
                fields.append(("journal", self.journal))
        elif self.type == "conference-paper":
            if self.journal:
                fields.append(("booktitle", self.journal))
        elif self.type in ("book", "book-chapter"):
            if self.publisher:
                fields.append(("publisher", self.publisher))
            if self.type == "book-chapter" and self.journal:
                fields.append(("booktitle", self.journal))
        elif self.type in ("thesis-phd", "thesis-masters") and self.journal:
            fields.append(("school", self.journal))
        elif self.journal:
            fields.append(("journal", self.journal))
        if self.year:
            fields.append(("year", str(self.year)))
        if self.volume:
            fields.append(("volume", self.volume))
        if self.issue:
            fields.append(("number", self.issue))
        if self.pages:
            fields.append(("pages", self.pages.replace("-", "--") if "--" not in self.pages else self.pages))
        if self.publisher and self.type not in ("book", "book-chapter"):
            fields.append(("publisher", self.publisher))
        if self.address:
            fields.append(("address", self.address))
        if self.doi:
            fields.append(("doi", normalise_doi(self.doi)))
        if self.url:
            fields.append(("url", self.url))
        if self.isbn:
            fields.append(("isbn", self.isbn))
        if self.issn:
            fields.append(("issn", self.issn))
        if self.arxiv_id:
            fields.append(("eprint", self.arxiv_id))
            fields.append(("archiveprefix", "arXiv"))
        elif self.type == "preprint" and not self.journal and not self.note:
            fields.append(("howpublished", "Preprint"))
        if self.keywords:
            fields.append(("keywords", "; ".join(self.keywords)))
        if self.note:
            fields.append(("note", self.note))
        if self.language == "zh":
            fields.append(("language", "zh"))
        body = ",\n".join(f"  {k} = {{{_bib_escape(v)}}}" for k, v in fields)
        return f"@{bt}{{{key},\n{body}\n}}\n"

    # ----------------------------------------------------------------- RIS
    def to_ris(self) -> str:
        ris_ty = TYPE_MAP.get(self.type, TYPE_MAP["other"])[1]
        lines = [f"TY  - {ris_ty}"]
        for a in self.authors:
            lines.append(f"AU  - {_ris_author(a)}")
        if self.title:
            lines.append(f"TI  - {self.title}")
        if self.journal:
            lines.append(f"T2  - {self.journal}")
        if self.year:
            lines.append(f"PY  - {self.year}")
        if self.volume:
            lines.append(f"VL  - {self.volume}")
        if self.issue:
            lines.append(f"IS  - {self.issue}")
        if self.pages:
            lines.append(f"SP  - {self.pages.split('-')[0].strip()}")
            if "-" in self.pages:
                lines.append(f"EP  - {self.pages.split('-')[-1].strip()}")
        if self.publisher:
            lines.append(f"PB  - {self.publisher}")
        if self.address:
            lines.append(f"CY  - {self.address}")
        if self.doi:
            lines.append(f"DO  - {normalise_doi(self.doi)}")
        if self.url:
            lines.append(f"UR  - {self.url}")
        if self.isbn:
            lines.append(f"SN  - {self.isbn}")
        if self.issn:
            lines.append(f"SN  - {self.issn}")
        if self.abstract:
            lines.append(f"AB  - {self.abstract}")
        if self.keywords:
            for k in self.keywords:
                lines.append(f"KW  - {k}")
        if self.note:
            lines.append(f"N1  - {self.note}")
        if self.language == "zh":
            lines.append("LA  - zh")
        elif self.language == "en":
            lines.append("LA  - en")
        lines.append("ER  - ")
        return "\n".join(lines) + "\n"

    # ----------------------------------------------------------------- GB/T 7714-2015 (顺序编码制)
    def to_gbt7714(self, preserve_raw: bool = False) -> str:
        """GB/T 7714—2015 顺序编码制 string without the leading [n]."""
        if self.verification.get("status") == "no_library_match":
            warning = "[⚠ 未在文献库中找到对应条目，需人工核验]"
            raw = self.extra.get("raw_ref_text") or self.title
            return raw if raw.endswith(warning) else f"{raw}  {warning}"
        if self.extra.get("reflist_n") and (preserve_raw or not self.authors or not self.title):
            # Preserve verbatim when renumbering without conversion, or when fallback parsing lacks structured fields.
            return self.extra.get("raw_ref_text") or self.title
        clean_doi = normalise_doi(self.doi)
        code = TYPE_MAP.get(self.type, TYPE_MAP["other"])[2]
        if self.type != "webpage" and not clean_doi and self.url and not code.endswith("/OL"):
            code = f"{code}/OL"
        au = _gbt_authors(self.authors)
        yr = (str(self.year or "")).strip()
        segs: List[str] = []
        if au:
            segs.append(au if au.endswith(".") else f"{au}.")
        pub = (f"{self.address}: {self.publisher}" if self.address and self.publisher
               else (self.address or self.publisher))

        def _pub_year_pages(place_pub: str) -> str:
            head_parts = [p for p in (place_pub, yr) if p]
            tail = ", ".join(head_parts)
            if self.pages:
                tail = f"{tail}: {self.pages}" if tail else self.pages
            return (tail + ".") if tail else ""

        if self.type in ("conference-paper", "book-chapter"):
            container = f"{self.journal}, {self.volume}" if self.journal and self.volume else self.journal
            tail = f"//{container}." if container else "."
            segs.append(f"{self.title}[{code}]{tail}")
            pyp = _pub_year_pages(pub)
            if pyp:
                segs.append(pyp)
        elif self.type == "journal-article":
            segs.append(f"{self.title}[{code}].")
            j_parts = [p for p in (self.journal, yr) if p]
            j_str = ", ".join(j_parts)
            vi = ""
            if self.volume and self.issue:
                vi = f"{self.volume}({self.issue})"
            elif self.volume:
                vi = self.volume
            elif self.issue:
                vi = f"({self.issue})"
            if vi:
                j_str = f"{j_str}, {vi}" if j_str else vi
            if self.pages:
                j_str = f"{j_str}: {self.pages}" if j_str else self.pages
            if j_str:
                segs.append(j_str + ".")
        elif self.type == "book":
            segs.append(f"{self.title}[{code}].")
            pyp = _pub_year_pages(pub)
            if pyp:
                segs.append(pyp)
        elif self.type in ("thesis-phd", "thesis-masters"):
            segs.append(f"{self.title}[{code}].")
            school = self.journal or self.publisher
            place_school = f"{self.address}: {school}" if self.address and school else (school or self.address)
            pyp = _pub_year_pages(place_school)
            if pyp:
                segs.append(pyp)
        elif self.type == "tech-report":
            segs.append(f"{self.title}[{code}].")
            org = self.publisher or self.journal
            place_org = f"{self.address}: {org}" if self.address and org else (org or self.address)
            pyp = _pub_year_pages(place_org)
            if pyp:
                segs.append(pyp)
        elif self.type == "webpage":
            segs.append(f"{self.title}[{code}].")
            parts_w = []
            if yr:
                parts_w.append(f"({yr}).")
            if self.url:
                parts_w.append(f"{self.url}." if not self.url.endswith(".") else self.url)
            if parts_w:
                segs.append(" ".join(parts_w))
        elif self.type == "preprint":
            segs.append(f"{self.title}[{code}].")
            archive = f"arXiv:{self.arxiv_id}" if self.arxiv_id else (self.journal or "preprint")
            p_str = ", ".join(p for p in (archive, yr) if p)
            if p_str:
                segs.append(p_str + ".")
        elif self.type == "dataset":
            segs.append(f"{self.title}[{code}].")
            d_str = ", ".join(p for p in (self.publisher or self.journal, yr) if p)
            if d_str:
                segs.append(d_str + ".")
        else:
            segs.append(f"{self.title}[{code}].")
            o_str = ", ".join(p for p in (self.publisher or self.journal, yr) if p)
            if o_str:
                segs.append(o_str + ".")

        if clean_doi:
            segs.append(f"DOI: {clean_doi}.")
        elif self.url and self.type != "webpage":
            segs.append(self.url if self.url.endswith(".") else f"{self.url}.")

        out = " ".join(s for s in segs if s and s != ".")
        out = re.sub(r"\.\s*\.", ".", out)
        out = re.sub(r"\[([A-Z/]+)\]\s*//", r"[\1]//", out)
        return out.strip()

    # ----------------------------------------------------------------- APA 7
    def _apa_preprint_server(self) -> str:
        j = (self.journal or "").strip()
        u = (self.url or "").lower()
        d = normalise_doi(self.doi).lower()
        blob = f"{j.lower()} {u} {d}"
        if self.arxiv_id or "arxiv.org" in u or j.lower() in ("corr", "arxiv") or j.lower().startswith("arxiv"):
            return "arXiv"
        if "chemrxiv" in blob or "10.26434/" in d:
            return "ChemRxiv"
        if "biorxiv" in blob:
            return "bioRxiv"
        if "medrxiv" in blob:
            return "medRxiv"
        if "researchsquare" in blob or "10.21203/rs." in d:
            return "Research Square"
        if "psyarxiv" in blob:
            return "PsyArXiv"
        if "eartharxiv" in blob:
            return "EarthArXiv"
        if "ssrn" in blob:
            return "SSRN"
        return j or self.publisher or "Preprint"

    def to_apa(self, year_override: Optional[str] = None, preserve_raw: bool = False) -> str:
        if self.extra.get("reflist_n") and self.extra.get("raw_ref_text") and (preserve_raw or not self.authors or not self.title):
            return self.extra["raw_ref_text"]
        au = _apa_authors(self.authors)
        if au and not au.endswith("."):
            au = f"{au}."
        yr_val = year_override if year_override is not None else self.year
        year = f"({yr_val})" if yr_val else "(n.d.)"
        title = _apa_sentence_case((self.title or "").strip())
        title_end = "" if title.endswith((".", "?", "!")) else "."
        apa_pages = re.sub(r"(\d)\s*-\s*(\d)", r"\1–\2", self.pages or "")
        clean_doi = normalise_doi(self.doi)
        doi_url = f"https://doi.org/{clean_doi}" if clean_doi else ""
        preprint_url = f"https://arxiv.org/abs/{self.arxiv_id}" if self.arxiv_id else ""
        tail_link = doi_url or self.url or preprint_url
        tail = f" {tail_link}" if tail_link else ""

        def _join(*parts: str) -> str:
            return " ".join(p for p in parts if p).strip()

        if self.type == "journal-article":
            j_part = f"*{self.journal}*" if self.journal else ""
            if self.volume and self.issue:
                vi = f"*{self.volume}*({self.issue})"
            elif self.volume:
                vi = f"*{self.volume}*"
            elif self.issue:
                vi = f"({self.issue})"
            else:
                vi = ""
            loc = ", ".join(p for p in (j_part, vi, apa_pages) if p)
            loc_str = f"{loc}." if loc else ""
            return (_join(au, f"{year}.", f"{title}{title_end}", loc_str) + tail).strip()
        if self.type == "conference-paper":
            in_part = f"In *{self.journal}*" if self.journal else ""
            pg = f" (pp. {apa_pages})" if apa_pages else ""
            in_str = f"{in_part}{pg}." if in_part or pg else ""
            return (_join(au, f"{year}.", f"{title}{title_end}", in_str) + tail).strip()
        if self.type == "book":
            pub = f"{self.publisher}." if self.publisher else ""
            return (_join(au, f"{year}.", f"*{title}*{title_end}", pub) + tail).strip()
        if self.type == "book-chapter":
            in_part = f"In *{self.journal}*" if self.journal else ""
            pg = f" (pp. {apa_pages})" if apa_pages else ""
            in_str = f"{in_part}{pg}." if in_part or pg else ""
            pub = f"{self.publisher}." if self.publisher else ""
            return (_join(au, f"{year}.", f"{title}{title_end}", in_str, pub) + tail).strip()
        if self.type in ("thesis-phd", "thesis-masters"):
            kind = "Doctoral dissertation" if self.type == "thesis-phd" else "Master's thesis"
            inst = self.journal or self.publisher
            bracket = f"[{kind}, {inst}]" if inst else f"[{kind}]"
            return (_join(au, f"{year}.", f"*{title}* {bracket}.") + tail).strip()
        if self.type == "tech-report":
            rep = f" (Report No. {self.issue})" if self.issue else ""
            pub = f"{self.publisher}." if self.publisher else ""
            return (_join(au, f"{year}.", f"{title}{rep}.", pub) + tail).strip()
        if self.type == "webpage":
            site = f"{self.journal}." if self.journal else ""
            return (_join(au, f"{year}.", f"{title}{title_end}", site) + tail).strip()
        if self.type == "preprint":
            srv = self._apa_preprint_server()
            srv_str = f"{srv}." if srv else ""
            return (_join(au, f"{year}.", f"{title} [Preprint].", srv_str) + tail).strip()
        if self.type == "dataset":
            pub = f"{self.publisher}." if self.publisher else ""
            return (_join(au, f"{year}.", f"*{title}* [Data set].", pub) + tail).strip()
        if self.type == "software":
            src = self.publisher or self.journal
            src_str = f"{src}." if src else ""
            return (_join(au, f"{year}.", f"*{title}* [Computer software].", src_str) + tail).strip()
        pub = f"{self.publisher}." if self.publisher else ""
        return (_join(au, f"{year}.", f"{title}{title_end}", pub) + tail).strip()


# --------------------------------------------------------------------------------------
# Normalisation helpers
# --------------------------------------------------------------------------------------
_CJK = re.compile(r"[\u4e00-\u9fff\u3400-\u4dbf]")
_PUNCT = re.compile(r"[\s\-–—_/.,;:!?()\[\]{}<>\"'“”‘’《》〈〉、，。；：！？【】«»]+")
_NON_AUTHOR_TOKENS = {"others", "other", "et al", "et al.", "等"}


def has_cjk(s: str) -> bool:
    return bool(_CJK.search(s or ""))


# pinyin ↔ CJK surname hints (loaded once; file lives in ../references relative to this script)
_SURNAME_PINYIN_TO_CJK: Dict[str, Set[str]] = {}
_SURNAME_CJK_TO_PINYIN: Dict[str, List[str]] = {}
try:
    _p = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "references", "surnames_zh_en.json")
    with open(_p, encoding="utf-8") as _f:
        for _k, _v in json.load(_f).items():
            if _k.startswith("_"):
                continue
            _pin = re.sub(r"[_\d]+$", "", _k).lower()
            if not _pin or not _v:
                continue
            _SURNAME_PINYIN_TO_CJK.setdefault(_pin, set()).add(_v)
            if _pin not in _SURNAME_CJK_TO_PINYIN.setdefault(_v, []):
                _SURNAME_CJK_TO_PINYIN[_v].append(_pin)
except Exception:
    pass


def surname_equiv(a: str, b: str) -> bool:
    """True if two surname keys denote the same surname (exact Latin match or pinyin ↔ CJK hint).
    A hint, not proof — callers must still require another signal."""
    a = re.sub(r"['\-]", "", (a or "").lower().strip())
    b = re.sub(r"['\-]", "", (b or "").lower().strip())
    if not a or not b or a == b:
        return bool(a) and a == b
    if has_cjk(a) == has_cjk(b):
        if has_cjk(a):
            return a[0] == b[0]
        return a == b
    cjk, pin = (a, b) if has_cjk(a) else (b, a)
    cjk_s = cjk[0]
    if pin in _SURNAME_PINYIN_TO_CJK and cjk_s in _SURNAME_PINYIN_TO_CJK[pin]:
        return True
    if cjk_s in _SURNAME_CJK_TO_PINYIN and pin in _SURNAME_CJK_TO_PINYIN[cjk_s]:
        return True
    return False


def authors_equivalent(ka: List[str], kb: List[str]) -> bool:
    return any(surname_equiv(x, y) for x in ka for y in kb)


def detect_language(text: str) -> str:
    if not text:
        return ""
    cjk = len(_CJK.findall(text))
    letters = len(re.findall(r"[A-Za-z]", text))
    if cjk == 0:
        return "en" if letters else ""
    if letters == 0:
        return "zh"
    return "zh" if cjk * 2 >= letters else "en"


def normalise_title(t: str) -> str:
    """Lowercase, strip diacritics, drop punctuation/whitespace.
    Keeps CJK characters verbatim (they are information-bearing)."""
    if not t:
        return ""
    t = unicodedata.normalize("NFKD", t)
    t = "".join(ch for ch in t if not unicodedata.combining(ch))
    t = t.lower().strip()
    t = _PUNCT.sub("", t)
    return t


def split_authors(s: str) -> List[str]:
    """Split an author string on BibTeX ' and ', ';', '；', newlines, or ' & '."""
    if not s:
        return []
    s = re.sub(r"\s+and\s+", " ; ", s, flags=re.I) if re.search(r"\w\.*\s+and\s+\w", s) else s
    s = s.replace("；", ";").replace("\n", ";")
    parts = re.split(r"\s*[;]\s*|\s*&\s*", s)
    out: List[str] = []
    for p in parts:
        p = p.strip(" ,")
        if p and not re.search(r"\b[A-Z]\.$", p):
            p = p.rstrip(".")
        if p:
            out.append(p)
    return out


def _family_given(a: str) -> Tuple[str, str]:
    a = a.strip()
    if "," in a:
        fam, _, giv = a.partition(",")
        return fam.strip(), giv.strip()
    if has_cjk(a) or re.search(r"\b(?:AI|Collaboration|Collaborators|Consortium|Group|Organization|Organisation)\b", a):
        return a, ""
    toks = a.split()
    if len(toks) == 1:
        return toks[0], ""
    return toks[-1], " ".join(toks[:-1])


def entry_author_surnames(authors: Iterable[str]) -> Tuple[List[str], bool]:
    """Return one clean display surname/name per real author, plus whether 'others/et al.' appeared."""
    surnames: List[str] = []
    has_others = False
    for a in authors:
        s = (a or "").strip()
        if not s:
            continue
        if s.lower().rstrip(".") in ("others", "other", "et al", "等"):
            has_others = True
            continue
        fam, _ = _family_given(s)
        if has_cjk(fam):
            surnames.append(s.replace(",", "").replace(" ", ""))
        else:
            surnames.append(fam)
    return surnames, has_others


_NAME_PARTICLES = frozenset({
    "van", "von", "de", "del", "della", "der", "den", "la", "le", "da", "dos", "das", "di", "ter", "ten", "du",
})


def author_keys(authors: Iterable[str]) -> List[str]:
    """Family-name keys, lowercased, diacritics folded, for matching.
    CJK names yield full name, surname (first char), and reversed order;
    2-token pinyin names emit the Chinese surname key; >=3-token un-comma'd Western names
    also emit composite-surname tokens/joined forms (e.g. 'Tjong Kim Sang', 'van der Maaten')."""
    keys: List[str] = []
    for a in authors:
        raw = (a or "").strip()
        if not raw or raw.lower().rstrip(".") in ("others", "other", "et al", "等"):
            continue
        fam, giv = _family_given(raw)
        fam_n = unicodedata.normalize("NFKD", fam)
        fam_n = "".join(ch for ch in fam_n if not unicodedata.combining(ch)).lower()
        fam_n = _PUNCT.sub("", fam_n)
        if not fam_n:
            continue
        keys.append(fam_n)
        if has_cjk(fam_n) and len(fam_n) > 1:
            keys.append(fam_n[0])
            keys.append("".join(reversed(fam_n)))
        elif not has_cjk(raw) and "," not in raw:
            toks = raw.split()
            norm_toks = [
                _PUNCT.sub("", "".join(ch for ch in unicodedata.normalize("NFKD", t) if not unicodedata.combining(ch)).lower())
                for t in toks
            ]
            if len(toks) == 2:
                first_n = norm_toks[0]
                if first_n and first_n in _SURNAME_PINYIN_TO_CJK and first_n not in keys:
                    keys.append(first_n)
            elif len(toks) >= 3:
                p_idx = next((i for i in range(1, len(toks) - 1) if norm_toks[i] in _NAME_PARTICLES), None)
                if p_idx is not None:
                    for cand in (norm_toks[p_idx], "".join(norm_toks[p_idx:])):
                        if cand and cand not in keys:
                            keys.append(cand)
                elif len(toks) >= 4:
                    # Skip leading given name and single-letter initials (e.g. 'Erik F Tjong Kim Sang')
                    tail = [nt for nt in norm_toks[1:-1] if len(nt) >= 2]
                    for nt in tail:
                        if nt not in keys:
                            keys.append(nt)
                    if tail:
                        joined = "".join(tail) + fam_n
                        if joined not in keys:
                            keys.append(joined)
    return keys


def _bib_author(a: str) -> str:
    fam, giv = _family_given(a)
    if (has_cjk(fam) and not giv) or not giv:
        return f"{{{fam}}}"
    initials = "".join(f"{p[0]}." for p in re.split(r"[\s\-]+", giv) if p)
    return f"{fam}, {initials}" if has_cjk(fam) else f"{fam}, {giv}"


def _ris_author(a: str) -> str:
    fam, giv = _family_given(a)
    return f"{fam}, {giv}" if giv else fam


def _gbt_authors(authors: List[str], limit: int = 3) -> str:
    """GB/T 7714: 'FAMILY G I, FAMILY G I, FAMILY G I, et al' (<=3 then '等'/'et al');
    Chinese names are written in full without initials."""
    has_others = False
    real: List[str] = []
    for a in authors:
        s = (a or "").strip()
        if not s:
            continue
        if s.lower().rstrip(".") in ("others", "other", "et al", "等"):
            has_others = True
            continue
        real.append(s)
    out = []
    for a in real[:limit]:
        if re.search(r"\b(?:AI|Collaboration|Collaborators|Consortium|Group|Organization|Organisation)\b", a):
            out.append(a.upper())
            continue
        fam, giv = _family_given(a)
        if has_cjk(fam):
            out.append(a.replace(",", "").replace(" ", "") if has_cjk(a) else fam)
        else:
            ini = " ".join(p[0].upper() for p in re.split(r"[\s\-]+", giv) if p)
            out.append(f"{fam.upper()} {ini}".strip())
    if not out:
        return ""
    if len(real) > limit or has_others:
        out.append("等" if any(has_cjk(x) for x in real) else "et al")
    return ", ".join(out)


def _apa_initials(giv: str) -> str:
    parts = []
    for tok in re.split(r"\s+", (giv or "").strip()):
        if not tok:
            continue
        if "-" in tok:
            sub = "-".join(f"{p[0].upper()}." for p in tok.split("-") if p)
            if sub:
                parts.append(sub)
        else:
            parts.append(f"{tok[0].upper()}.")
    return " ".join(parts)


_APA_PROPER_WORDS = frozenset({
    "english", "chinese", "french", "german", "japanese", "russian", "spanish", "european", "american", "asian",
    "gaussian", "bayesian", "markov", "boltzmann", "laplace", "fourier", "hilbert", "banach", "newton",
    "monte", "carlo", "shannon", "kolmogorov", "dirichlet", "poisson", "bernoulli", "euler", "lagrange",
    "hamilton", "riemann", "cauchy", "hebbian", "hopfield", "turing", "x", "twitter", "wikipedia", "google",
    "facebook", "microsoft", "amazon", "apple", "linux", "python", "java", "windows", "unix",
    "toronto", "stanford", "berkeley", "oxford", "cambridge", "harvard", "imagenet",
})


def _apa_sentence_case(title: str) -> str:
    """Convert English title-case strings to APA 7 sentence case while preserving acronyms & proper terms."""
    if not title or has_cjk(title):
        return title
    tokens = re.split(r"(\s+)", title)
    out: List[str] = []
    cap_next = True

    def _conv_part(part: str, cap: bool) -> str:
        if not part:
            return part
        if part == "I" or part.startswith(("I'", "I’")):
            return part
        # Preserve acronyms (BERT, GELU, NLP) and mixed-case proper/tech names (PyTorch, ReLU, GELUs, CIFAR-10)
        if (len(part) >= 2 and part.isupper()) or any(ch.isupper() for ch in part[1:]):
            return part
        low = part.lower()
        if low in _APA_PROPER_WORDS:
            return part[0].upper() + part[1:] if part[0].isalpha() else part
        if cap:
            return part[0].upper() + part[1:].lower() if part[0].isalpha() else part
        return low

    for tok in tokens:
        if not tok or tok.isspace():
            out.append(tok)
            continue
        m = re.match(r"^([^A-Za-z0-9]*)(.*?)([^A-Za-z0-9]*)$", tok)
        if not m or not m.group(2):
            out.append(tok)
            if re.search(r"[:?!—–]$", tok):
                cap_next = True
            continue
        lead, core, trail = m.group(1), m.group(2), m.group(3)
        if "-" in core:
            subs = core.split("-")
            new_core = "-".join(_conv_part(sp, cap_next and idx == 0) for idx, sp in enumerate(subs))
        else:
            new_core = _conv_part(core, cap_next)
        out.append(f"{lead}{new_core}{trail}")
        cap_next = bool(re.search(r"[:?!—–]$", trail))
    return "".join(out)


def _apa_authors(authors: List[str]) -> str:
    has_others = False
    real: List[str] = []
    for a in authors:
        s = (a or "").strip()
        if not s:
            continue
        if s.lower().rstrip(".") in ("others", "other", "et al", "等"):
            has_others = True
            continue
        real.append(s)
    n = len(real)
    if n == 0:
        return ""
    out = []
    for a in real:
        fam, giv = _family_given(a)
        if has_cjk(fam):
            out.append(a.replace(",", "").replace(" ", ""))
        else:
            ini = _apa_initials(giv)
            out.append(f"{fam}, {ini}".strip().rstrip(","))
    if has_others:
        return ", ".join(out) + ", et al."
    if n == 1:
        return out[0]
    if n == 2:
        return f"{out[0]}, & {out[1]}"
    if n <= 20:
        return ", ".join(out[:-1]) + f", & {out[-1]}"
    return ", ".join(out[:19]) + ", . . . " + out[-1]


def _bib_escape(s: str) -> str:
    return (s or "").replace("\\", "\\textbackslash{}").replace("%", "\\%").replace("&", "\\&") \
        .replace("#", "\\#").replace("_", "\\_").replace("$", "\\$") if re.search(r"[%&#_$]", s or "") and not s.startswith("\\") else (s or "")


# --------------------------------------------------------------------------------------
# Library container + parsers
# --------------------------------------------------------------------------------------
class Library:
    def __init__(self, entries: Optional[List[Entry]] = None):
        self.entries: List[Entry] = entries or []

    # ---------------------------------------------------------------- lookup
    def get(self, ref_id: str) -> Optional[Entry]:
        for e in self.entries:
            if e.ref_id == ref_id:
                return e
        return None

    def by_key(self, key: str) -> Optional[Entry]:
        for e in self.entries:
            if e.source_key == key or e.ref_id == key or key in e.merged_from:
                return e
        return None

    def ref_ids(self) -> List[str]:
        return [e.ref_id for e in self.entries]

    def to_list(self) -> List[dict]:
        return [e.to_dict() for e in self.entries]

    @classmethod
    def from_list(cls, items: List[dict]) -> "Library":
        return cls([Entry(**{**{"ref_id": f"R{i+1:03d}"}, **{k: v for k, v in it.items() if k in Entry.__dataclass_fields__}})
                    for i, it in enumerate(items)])

    # ---------------------------------------------------------------- serialise
    def to_bibtex(self) -> str:
        return "".join(e.to_bibtex() for e in self.entries)

    def to_ris(self) -> str:
        return "".join(e.to_ris() for e in self.entries)

    def to_json(self, indent: int = 2) -> str:
        return json.dumps(self.to_list(), ensure_ascii=False, indent=indent)


# ------------------------------ BibTeX ------------------------------------------------
_LATEX_ACCENTS = {
    "'a": "á", "'e": "é", "'i": "í", "'o": "ó", "'u": "ú", "'y": "ý",
    "'A": "Á", "'E": "É", "'I": "Í", "'O": "Ó", "'U": "Ú",
    "`a": "à", "`e": "è", "`i": "ì", "`o": "ò", "`u": "ù",
    '"a': "ä", '"e': "ë", '"i': "ï", '"o': "ö", '"u': "ü",
    '"A': "Ä", '"E': "Ë", '"I': "Ï", '"O': "Ö", '"U': "Ü",
    "^a": "â", "^e": "ê", "^i": "î", "^o": "ô", "^u": "û",
    "~a": "ã", "~n": "ñ", "~o": "õ", "~A": "Ã", "~N": "Ñ", "~O": "Õ",
    "cc": "ç", "cC": "Ç", "cs": "ş", "cS": "Ş", "ct": "ţ", "cT": "Ţ",
    "vc": "č", "vC": "Č", "vs": "š", "vS": "Š", "vz": "ž", "vZ": "Ž",
    "ug": "ğ", "uG": "Ğ",
}


def _strip_inner_braces(s: str) -> str:
    """Remove BibTeX capitalization-protection braces like {BERT} without mangling \\cmd{arg}."""
    out: List[str] = []
    i = 0
    n = len(s)
    while i < n:
        ch = s[i]
        if ch == "\\" and i + 1 < n:
            if s[i + 1] in ("&", "%", "_", "$", "#", "{", "}"):
                out.append(s[i + 1])
                i += 2
                continue
            out.append(ch)
            i += 1
            continue
        if ch in ("{", "}"):
            i += 1
            continue
        out.append(ch)
        i += 1
    return "".join(out)


def _clean_bibtex_value(v: str, macros: Optional[Dict[str, str]] = None) -> str:
    v = (v or "").strip().rstrip(",").strip()
    if macros and "#" not in v and v.lower() in macros:
        v = macros[v.lower()]
    elif macros and "#" in v:
        # concatenate BibTeX '#' string parts outside braces/quotes
        tokens = _split_bibtex_concat(v)
        v = "".join(_clean_bibtex_value(tok, macros) for tok in tokens)
        return re.sub(r"\s+", " ", v).strip()
    if len(v) >= 2 and v[0] == '"' and v[-1] == '"':
        v = v[1:-1].strip()
    v = _strip_braces(v)
    # decode common LaTeX diacritics like {\'e} or \"{o}
    v = re.sub(
        r"\{?\\(['`\"^~cv])\s*\{?([A-Za-z])\}?\}?",
        lambda m: _LATEX_ACCENTS.get(m.group(1) + m.group(2), m.group(2)),
        v,
    )
    v = v.replace(r"\aa", "å").replace(r"\AA", "Å").replace(r"\o", "ø").replace(r"\O", "Ø")
    v = v.replace(r"\"", '"')
    v = _strip_inner_braces(v)
    return re.sub(r"\s+", " ", v).strip()


def _split_bibtex_concat(s: str) -> List[str]:
    parts: List[str] = []
    buf: List[str] = []
    depth, in_q = 0, False
    i, n = 0, len(s)
    while i < n:
        ch = s[i]
        if ch == "\\" and i + 1 < n:
            buf.append(s[i:i + 2])
            i += 2
            continue
        if ch == '"' and depth == 0:
            in_q = not in_q
            buf.append(ch)
        elif not in_q and ch == "{":
            depth += 1
            buf.append(ch)
        elif not in_q and ch == "}":
            depth = max(0, depth - 1)
            buf.append(ch)
        elif ch == "#" and depth == 0 and not in_q:
            parts.append("".join(buf).strip())
            buf = []
        else:
            buf.append(ch)
        i += 1
    if buf:
        parts.append("".join(buf).strip())
    return parts


def _split_bibtex_fields(body: str) -> List[Tuple[str, str]]:
    """Split a BibTeX entry body into (field_name, raw_value), tracking braces AND quotes."""
    parts: List[Tuple[str, str]] = []
    buf: List[str] = []
    cur_name: Optional[str] = None
    depth = 0
    in_q = False
    i, n = 0, len(body)
    while i < n:
        ch = body[i]
        if ch == "\\" and i + 1 < n and in_q:
            buf.append(body[i:i + 2])
            i += 2
            continue
        if ch == '"' and depth == 0:
            in_q = not in_q
            buf.append(ch)
        elif not in_q and ch == "{":
            depth += 1
            buf.append(ch)
        elif not in_q and ch == "}":
            depth = max(0, depth - 1)
            buf.append(ch)
        elif ch == "=" and depth == 0 and not in_q and cur_name is None:
            cur_name = "".join(buf).strip().lower()
            buf = []
        elif ch == "," and depth == 0 and not in_q and cur_name is not None:
            parts.append((cur_name, "".join(buf).strip()))
            cur_name, buf = None, []
        else:
            buf.append(ch)
        i += 1
    if cur_name is not None:
        parts.append((cur_name, "".join(buf).strip()))
    return parts


def _iter_bibtex_blocks(text: str):
    """Yield (entry_type, raw_inner_body) with balanced brace/paren and quote scanning."""
    i, n = 0, len(text)
    while i < n:
        at = text.find("@", i)
        if at == -1:
            break
        m = re.match(r"@([A-Za-z]+)\s*([{(])", text[at:])
        if not m:
            i = at + 1
            continue
        bt = m.group(1).lower()
        open_ch = m.group(2)
        close_ch = "}" if open_ch == "{" else ")"
        j = at + m.end()
        depth = 1
        in_q = False
        while j < n and depth > 0:
            ch = text[j]
            if ch == "\\" and j + 1 < n and in_q:
                j += 2
                continue
            if ch == '"' and (open_ch == "{" and depth == 1 or open_ch == "(" and depth == 1):
                in_q = not in_q
            elif not in_q:
                if ch == open_ch:
                    depth += 1
                elif ch == close_ch:
                    depth -= 1
            j += 1
        if depth == 0:
            yield bt, text[at + m.end():j - 1]
            i = j
        else:
            i = at + m.end()


def parse_bibtex(text: str) -> List[Entry]:
    entries: List[Entry] = []
    macros: Dict[str, str] = {}
    text = text.replace("\r\n", "\n")
    for bt, raw_inner in _iter_bibtex_blocks(text):
        if bt in ("comment", "preamble"):
            continue
        if bt == "string":
            for k, v in _split_bibtex_fields(raw_inner):
                macros[k] = _clean_bibtex_value(v, macros)
            continue
        comma = raw_inner.find(",")
        if comma == -1:
            continue
        key = raw_inner[:comma].strip()
        body = raw_inner[comma + 1:]
        if not key:
            continue
        fields: Dict[str, str] = {}
        for k, v in _split_bibtex_fields(body):
            fields[k] = _clean_bibtex_value(v, macros)

        e = Entry(ref_id="", type=BIBTEX_TO_CANONICAL.get(bt, "other"), source_key=key)
        e.title = fields.get("title", "")
        e.authors = split_authors(fields.get("author", ""))
        e.year = re.sub(r"\D", "", fields.get("year", ""))[:4] or fields.get("year", "")
        e.journal = fields.get("journal", fields.get("booktitle", ""))
        e.volume = fields.get("volume", "")
        e.issue = fields.get("number", fields.get("issue", ""))
        e.pages = re.sub(r"\s*(?:--+|–|—)\s*", "-", fields.get("pages", ""))
        e.publisher = fields.get("publisher", "")
        e.address = fields.get("address", "")
        e.doi = normalise_doi(fields.get("doi", ""))
        how = fields.get("howpublished", "")
        e.url = fields.get("url", how if "http" in how else "")
        e.isbn = fields.get("isbn", "")
        e.issn = fields.get("issn", "")
        e.note = fields.get("note", "")
        e.abstract = fields.get("abstract", "")
        e.keywords = [k.strip() for k in re.split(r"[,;；]", fields.get("keywords", "")) if k.strip()]
        if fields.get("language"):
            e.language = "zh" if re.search(r"zh|chinese|中文", fields["language"], re.I) else (
                "en" if re.search(r"en|english", fields["language"], re.I) else "")
        archive_text = " ".join(fields.get(k, "") for k in ("howpublished", "url", "note", "doi", "journal", "volume"))
        explicit_aids = []
        if fields.get("eprint"):
            explicit_aids.append(fields["eprint"])
        if _is_preprint_venue(e.journal, e.volume):
            m_abs = re.search(r"(\d{4}\.\d{4,5}(?:v\d+)?)", e.volume or "")
            if m_abs:
                explicit_aids.append(m_abs.group(1))
        e.arxiv_id = best_arxiv_id(archive_text, explicit=explicit_aids)
        if (
            (e.arxiv_id and (e.type == "other" or _is_preprint_venue(e.journal, e.volume)))
            or (
                e.type == "other"
                and (
                    _is_preprint_venue(e.journal, e.volume)
                    or is_preprint_doi(e.doi)
                    or "preprint" in f"{how} {e.note}".lower()
                )
            )
        ):
            e.type = "preprint"
        if "school" in fields and e.type in ("thesis-phd", "thesis-masters", "other"):
            e.journal = fields["school"]
            e.type = e.type if e.type != "other" else "thesis-phd"
        if "institution" in fields:
            e.publisher = e.publisher or fields["institution"]
        if not e.language:
            e.language = detect_language(e.title + " " + " ".join(e.authors))
        entries.append(e)
    return entries


def _strip_braces(s: str) -> str:
    s = s.strip().rstrip(",").strip()
    while s.startswith("{") and s.endswith("}") and _balanced(s[1:-1]):
        s = s[1:-1].strip()
    if s.startswith("{") and "{" not in s[1:] and "}" not in s[1:]:
        s = s[1:].strip()
    return s.strip()


def _balanced(s: str) -> bool:
    d = 0
    for ch in s:
        if ch == "{":
            d += 1
        elif ch == "}":
            d -= 1
            if d < 0:
                return False
    return d == 0


# ------------------------------ RIS ---------------------------------------------------
def parse_ris(text: str) -> List[Entry]:
    entries: List[Entry] = []
    cur: Optional[dict] = None
    last_tag = None
    for raw in text.replace("\r\n", "\n").split("\n"):
        line = raw.rstrip()
        m = re.match(r"^([A-Z][A-Z0-9])\s{2}-\s?(.*)$", line)
        if not m:
            if cur and last_tag and line.strip():
                value = cur.get(last_tag)
                if isinstance(value, list) and value:
                    value[-1] += " " + line.strip()
                elif isinstance(value, str):
                    cur[last_tag] = value + " " + line.strip()
            continue
        tag, val = m.group(1), m.group(2).strip()
        if tag == "TY":
            cur = {"_type": val.upper(), "AU": [], "KW": []}
            last_tag = tag
            continue
        if cur is None:
            continue
        if tag == "ER":
            entries.append(_ris_record_to_entry(cur))
            cur = None
            continue
        if tag in ("AU", "A1", "A2", "A3", "A4"):
            cur["AU"].append(val)
            tag = "AU"
        elif tag == "KW":
            cur["KW"].append(val)
        else:
            cur[tag] = val
        last_tag = tag
    if cur:
        entries.append(_ris_record_to_entry(cur))
    return entries


def _ris_record_to_entry(r: dict) -> Entry:
    ty = r.get("_type", "GEN")
    e = Entry(ref_id="", type=RIS_TO_CANONICAL.get(ty, "other"), source_key=r.get("ID", ""))
    e.authors = [a for a in r.get("AU", []) if a]
    e.title = r.get("TI", "") or r.get("T1", "") or r.get("CT", "")
    e.journal = r.get("T2", "") or r.get("JO", "") or r.get("JF", "") or r.get("BT", "")
    e.year = (r.get("PY", "") or r.get("Y1", ""))[:4]
    e.volume = r.get("VL", "")
    e.issue = r.get("IS", "")
    sp, ep = r.get("SP", ""), r.get("EP", "")
    e.pages = f"{sp}-{ep}" if sp and ep else (sp or "")
    e.publisher = r.get("PB", "")
    e.address = r.get("CY", "")
    e.doi = normalise_doi(r.get("DO", ""))
    e.url = r.get("UR", "")
    sn = r.get("SN", "")
    if re.match(r"^\d{3}-?\d{4}", sn) and len(sn.replace("-", "")) >= 8:
        e.issn = sn
    elif sn:
        e.isbn = sn
    e.note = r.get("N1", "")
    e.abstract = r.get("AB", "")
    e.keywords = r.get("KW", [])
    la = r.get("LA", "").lower()
    if la.startswith("zh") or "chi" in la or "中" in la:
        e.language = "zh"
    elif la.startswith("en") or "eng" in la:
        e.language = "en"
    e.arxiv_id = best_arxiv_id(e.url, e.journal, e.note, e.doi, explicit=[e.arxiv_id] if e.arxiv_id else ())
    if e.arxiv_id and (e.type == "other" or _is_preprint_venue(e.journal, e.volume)):
        e.type = "preprint"
    if not e.language:
        e.language = detect_language(e.title + " " + " ".join(e.authors))
    return e


# ------------------------------ CNKI / generic tagged text ---------------------------
def parse_cnki_text(text: str) -> List[Entry]:
    """CNKI RefWorks-ish / 'Title: ...' style exports and generic 'Label: value' blocks.
    Records are separated by blank lines or by a line starting with 'Title'/'题名'."""
    entries: List[Entry] = []
    blocks: List[List[str]] = []
    cur: List[str] = []
    for line in text.replace("\r\n", "\n").split("\n"):
        if not line.strip():
            if cur:
                blocks.append(cur)
                cur = []
            continue
        cur.append(line.rstrip())
    if cur:
        blocks.append(cur)
    flat = [l for b in blocks for l in b]
    if len(flat) > 2 and sum(1 for l in flat if re.match(r"^(Title|题名|篇名)\s*[:：]", l, re.I)) > 1:
        blocks, cur = [], []
        for l in flat:
            if re.match(r"^(Title|题名|篇名)\s*[:：]", l, re.I) and cur:
                blocks.append(cur)
                cur = []
            cur.append(l)
        if cur:
            blocks.append(cur)
    for b in blocks:
        rec = _tagged_block(b)
        if not rec or not any(rec.get(k) for k in ("title", "Title", "题名", "篇名")):
            continue
        entries.append(_flat_record_to_entry(rec))
    return entries


def _tagged_block(lines: List[str]) -> dict:
    rec: Dict[str, List[str]] = {}
    tag = None
    for l in lines:
        m = re.match(r"^([A-Za-z\u4e00-\u9fa5/（）() ]{1,30}?)\s*[:：]\s*(.*)$", l)
        if m and (re.match(r"^[A-Z][A-Za-z ]*$", m.group(1).strip()) or has_cjk(m.group(1)) or m.group(1).strip() in _CNKI_LABELS):
            tag = m.group(1).strip()
            rec.setdefault(tag, []).append(m.group(2).strip())
        elif tag:
            rec[tag][-1] += " " + l.strip()
    return rec


_CNKI_LABELS = {
    "Title": "title", "题名": "title", "篇名": "title",
    "Author": "author", "作者": "author", "Inventor": "author",
    "Source": "journal", "来源": "journal", "刊名": "journal", "Journal": "journal",
    "Conference": "journal", "会议": "journal",
    "Published": "year", "出版年": "year", "年": "year", "Date": "year", "出版日期": "year",
    "Vol": "volume", "卷": "volume", "卷号": "volume",
    "Issue": "issue", "期": "issue", "期号": "issue", "No": "issue",
    "Pages": "pages", "页码": "pages", "起页": "pages", "起止页码": "pages",
    "Publisher": "publisher", "出版者": "publisher", "出版社": "publisher",
    "DOI": "doi", "Keyword": "keywords", "关键词": "keywords", "Keywords": "keywords",
    "Abstract": "abstract", "摘要": "abstract", "URL": "url", "Link": "url", "ISBN": "isbn", "ISSN": "issn",
    "Language": "language", "语种": "language", "语言": "language",
    "Type": "type", "文献类型": "type", "Document Type": "type",
    "Address": "address", "地点": "address", "出版地": "address",
    "School": "school", "学校": "school", "Degree": "degree", "学位": "degree",
    "Institution": "institution", "单位": "institution",
    "Notes": "note", "备注": "note", "Cited": "note",
}


def _flat_record_to_entry(rec: dict) -> Entry:
    norm: Dict[str, List[str]] = {}
    for k, vals in rec.items():
        nk = _CNKI_LABELS.get(k, k.lower())
        norm.setdefault(nk, []).extend(vals)
    g = lambda k, d="": (norm.get(k) or [d])[0] if norm.get(k) else d  # noqa: E731
    e = Entry(ref_id="", type=infer_type({"type": g("type"), "journal": g("journal"), "publisher": g("publisher")}),
              source_key=g("id") or g("accession number"))
    e.title = g("title")
    raw_authors = split_authors("; ".join(norm.get("author", [])))
    # CNKI Latin-transliterated Chinese names follow 'Surname Given' order (e.g. 'Wang Xiao')
    cnki_authors: List[str] = []
    for a in raw_authors:
        if not has_cjk(a) and "," not in a:
            toks = a.split()
            if len(toks) == 2 and toks[0].lower() in _SURNAME_PINYIN_TO_CJK:
                cnki_authors.append(f"{toks[0]}, {toks[1]}")
                continue
        cnki_authors.append(a)
    e.authors = cnki_authors
    e.journal = g("journal") or g("source") or g("conference")
    e.year = re.sub(r"\D", "", g("year"))[:4] if g("year") else ""
    e.volume = g("volume")
    e.issue = g("issue")
    e.pages = re.sub(r"\s*[-–—]+\s*", "-", g("pages"))
    e.publisher = g("publisher") or g("institution")
    e.address = g("address")
    e.doi = normalise_doi(g("doi"))
    e.url = g("url")
    e.isbn = g("isbn")
    e.issn = g("issn")
    e.abstract = g("abstract")
    e.keywords = [k.strip() for kv in norm.get("keywords", []) for k in re.split(r"[;；,，]", kv) if k.strip()]
    e.note = g("note")
    if g("school") and e.type in ("thesis-phd", "thesis-masters", "other"):
        e.journal = g("school")
        e.type = "thesis-masters" if "master" in g("degree").lower() or "硕士" in g("degree") else "thesis-phd"
    la = g("language").lower()
    e.language = "zh" if re.search(r"zh|chi|中", la) else ("en" if re.search(r"en|eng|英", la) else "")
    if not e.language:
        e.language = detect_language(e.title + " " + " ".join(e.authors))
    e.arxiv_id = best_arxiv_id(e.url, e.journal, e.note, e.doi)
    if e.arxiv_id and (e.type == "other" or _is_preprint_venue(e.journal, e.volume)):
        e.type = "preprint"
    return e


# ------------------------------ JSON / CSV -------------------------------------------
def parse_json_library(text: str) -> List[Entry]:
    data = json.loads(text)
    items = data if isinstance(data, list) else (
        data.get("items") or data.get("references") or data.get("entries") or data.get("records") or [])
    if isinstance(data, dict) and not items:
        items = [{"source_key": k, **v} for k, v in data.items() if isinstance(v, dict)]
    out = []
    for it in items:
        if not isinstance(it, dict):
            continue
        out.append(_json_record_to_entry(it))
    return out


_JSON_FIELDS = {
    "title": ("title", "Title", "tit", "TI"),
    "authors": ("authors", "author", "Author", "creators", "AU", "au"),
    "year": ("year", "Year", "date", "published", "issued", "PY", "pub_year", "publication_year"),
    "journal": ("journal", "container_title", "container-title", "source", "publication", "booktitle", "proceedings", "journalName", "T2", "venue"),
    "volume": ("volume", "vol", "VL"),
    "issue": ("issue", "number", "num", "IS"),
    "pages": ("pages", "page", "page_range", "sp", "SP"),
    "publisher": ("publisher", "Publisher", "PB"),
    "address": ("address", "city", "CY", "place"),
    "doi": ("doi", "DOI", "DO"),
    "url": ("url", "URL", "link", "UR", "href"),
    "isbn": ("isbn", "ISBN"),
    "issn": ("issn", "ISSN"),
    "language": ("language", "lang", "LA"),
    "abstract": ("abstract", "AB"),
    "note": ("note", "notes", "comment"),
    "keywords": ("keywords", "keyword", "KW", "subjects"),
    "type": ("type", "entry_type", "document_type", "documentType", "item_type", "TY", "kind", "genre"),
    "arxiv_id": ("arxiv_id", "arxivId", "eprint", "arxiv"),
    "source_key": ("source_key", "key", "id", "citekey", "citation_key", "ref_id", "ID"),
}


def _json_record_to_entry(it: dict) -> Entry:
    g = {}
    for canon, names in _JSON_FIELDS.items():
        for n in names:
            if n in it and it[n] not in (None, "", []):
                g[canon] = it[n]
                break
    e = Entry(ref_id="", type=infer_type({"type": g.get("type", ""), "journal": g.get("journal", ""),
                                          "publisher": g.get("publisher", "")}),
              source_key=str(g.get("source_key", "") or ""))
    e.title = str(g.get("title", "") or "")
    au = g.get("authors", "")
    if isinstance(au, list):
        e.authors = [str(a) if not isinstance(a, dict) else _author_from_dict(a) for a in au]
    else:
        e.authors = split_authors(str(au))
    y = g.get("year", "")
    if isinstance(y, dict):
        y = y.get("raw") or y.get("date-parts", [[""]])[0][0] or ""
    if isinstance(y, list):
        y = y[0] if y else ""
    e.year = re.sub(r"\D", "", str(y))[:4] if y else ""
    for k in ("journal", "volume", "issue", "publisher", "address", "isbn", "issn", "abstract", "note", "language", "arxiv_id"):
        v = g.get(k, "")
        if isinstance(v, list):
            v = v[0] if v else ""
        setattr(e, k, str(v) if v is not None else "")
    pg = g.get("pages", "")
    if isinstance(pg, list):
        pg = "-".join(str(x) for x in pg)
    e.pages = re.sub(r"\s*[-–—]+\s*", "-", str(pg or ""))
    e.doi = normalise_doi(str(g.get("doi", "") or ""))
    u = g.get("url", "")
    if isinstance(u, list):
        u = u[0] if u else ""
    if isinstance(u, dict):
        u = u.get("url") or u.get("href") or ""
    e.url = str(u or "")
    e.arxiv_id = best_arxiv_id(e.url, e.journal, e.note, e.doi, explicit=[e.arxiv_id] if e.arxiv_id else ())
    kw = g.get("keywords", "")
    e.keywords = [str(k).strip() for k in (kw if isinstance(kw, list) else re.split(r"[;；,，]", str(kw))) if str(k).strip()]
    if not e.language:
        e.language = detect_language(e.title + " " + " ".join(e.authors))
    if e.arxiv_id and (e.type == "other" or _is_preprint_venue(e.journal, e.volume)):
        e.type = "preprint"
    return e


def _author_from_dict(a: dict) -> str:
    fam = a.get("family") or a.get("lastName") or a.get("last") or a.get("surname") or ""
    giv = a.get("given") or a.get("firstName") or a.get("first") or a.get("givenName") or ""
    lit = a.get("literal") or a.get("name")
    if lit:
        return str(lit)
    return f"{fam}, {giv}".strip(", ") if giv else str(fam)


def parse_csv_library(text: str) -> List[Entry]:
    rows = list(csv.DictReader(io.StringIO(text)))
    return [_json_record_to_entry({k: v for k, v in r.items() if v}) for r in rows]


def parse_library_file(path: str) -> Tuple[List[Entry], str]:
    """Parse by extension (and content sniffing). Returns (entries, format)."""
    fmt = path.lower().rsplit(".", 1)[-1] if "." in path else ""
    with open(path, encoding="utf-8-sig", errors="replace") as f:
        text = f.read()
    return parse_library(text, fmt or "txt")


def parse_library(text: str, fmt: str = "") -> Tuple[List[Entry], str]:
    fmt = (fmt or "").lower().lstrip(".")
    if fmt in ("bib", "bibtex") or (not fmt and re.search(r"@\w+\s*[{(]", text)):
        return parse_bibtex(text), "bibtex"
    if fmt in ("ris",) or (not fmt and re.search(r"^TY  - ", text, re.M)):
        return parse_ris(text), "ris"
    if fmt == "json":
        try:
            return parse_json_library(text), "json"
        except json.JSONDecodeError:
            pass
    if fmt == "csv":
        return parse_csv_library(text), "csv"
    if fmt in ("txt", "cnki", "enw", ""):
        ents = parse_cnki_text(text)
        if ents:
            return ents, "cnki/tagged-text"
        ents = parse_ris(text)
        if ents:
            return ents, "ris"
        ents = parse_bibtex(text)
        if ents:
            return ents, "bibtex"
    return [], "unknown"


# --------------------------------------------------------------------------------------
# Manuscript model
# --------------------------------------------------------------------------------------
_YEAR_RE = r"(?:1[5-9]|20)\d{2}[a-z]?"
_AY_ITEM = rf"[^()（）\n]{{1,120}}(?:\n(?!\n)[^()（）\n]{{1,120}}){{0,2}}?\b{_YEAR_RE}"

MARKERS = {
    # Numbered references in prose: (ref. 2), refs. 2, 4–6, and line-wrapped ref. 2.
    "numeric-ref": re.compile(
        r"(?:(?P<paren>\([^\S\r\n]*)|(?<![\w./-]))\brefs?\.[^\S\r\n]*(?:\r?\n[^\S\r\n]*)?"
        r"(?P<body>\d{1,4}(?:[^\S\r\n]*[,，\-–—][^\S\r\n]*\d{1,4})*)"
        r"(?![\w/\-–—]|[.,]\d)(?(paren)[^\S\r\n]*\))",
        re.I,
    ),
    # [1]  [1,2]  [1-3]  [1, 3–5]  [5, Sec. 3]  — numeric / GB-T / IEEE / Vancouver
    "numeric-bracket": re.compile(
        r"(?<!\!)\[(?P<body>\d{1,4}(?:\s*[,，;；\-–—]\s*\d{1,4})*)"
        r"(?P<post>\s*[,，]\s*(?:(?:Sec|Sect|Section|Ch|Chap|Chapter|Fig|Table|Eq|Alg|App|Appendix|Thm|Theorem|Def|Prop|Lemma|pp?)\.?\s*[^\]]{1,30}|第\s*\d+\s*[章节页条表图][^\]]{0,15}))?"
        r"\](?!\()",
        re.I,
    ),
    # superscripts handled as ^[1] or <sup>[1]</sup>
    "superscript": re.compile(r"(?:\^|\{\{sup\}\}|<sup>)\s*\[(?P<body>\d{1,4}(?:\s*[,，;；\-–—]\s*\d{1,4})*)\](?:\s*(?:\{\{/sup\}\}|</sup>))?"),
    # (Smith, 2020)  (Smith & Jones, 2020, p. 4)  (Smith et al., 2020; Lee, 2019)  （数据改编自 Zhang et al., 2017）
    "author-year": re.compile(
        rf"[\(（](?P<pre>(?:see|e\.g\.|cf\.|adapted\s+from|modified\s+from|reproduced\s+from|source\s*:\s*|参见|例如|引自|改编自|改绘自|数据来源(?:于)?|数据改编自|数据引自|资料来源(?:于)?)\s*)?(?P<body>{_AY_ITEM}(?:\s*[;；]\s*{_AY_ITEM}|\s*[,，]\s*{_YEAR_RE})*)\s*(?P<post>,\s*(?:pp?\.\s*)?[^)）\n]*)?[\)）]",
        re.I,
    ),
    # Narrative: Vaswani et al. (2017), Brown and Mann (2020), LeCun (2015a), 张英等（2020）, 张英与李明 (2020)
    "author-year-narrative": re.compile(
        rf"(?P<body>"
        rf"(?:[A-Z][A-Za-z\-']+(?:\s+(?:and|&)\s+[A-Z][A-Za-z\-']+|\s+et\s+al\.?)?)\s*[\(（]\s*{_YEAR_RE}\s*[\)）]"
        rf"|(?:[\u4e00-\u9fff]{{2,4}}(?:(?:等|与|和)[\u4e00-\u9fff]{{0,4}})?)\s*[\(（]\s*{_YEAR_RE}\s*[\)）]"
        rf")"
    ),
    # [Smith2020]  [smith2020a]  — alphanumeric citekeys in brackets
    "citekey-bracket": re.compile(r"(?<!\!)\[(?P<body>[A-Za-z][A-Za-z0-9_\-]*?[A-Za-z]{0,3}\d{2,4}[a-z]?(?:\s*[;；,，]\s*[A-Za-z][A-Za-z0-9_\-]*?[A-Za-z]{0,3}\d{2,4}[a-z]?)*)\](?!\()"),
    # [@smith2020] / [@smith2020; @lee2019] pandoc
    "pandoc": re.compile(r"(?<!\!)\[(?P<pre>[^\]@]{0,20})?(?P<body>@[A-Za-z][\w\-\.]*?\d{4}[a-z]?(?:\s*[;,]\s*@[A-Za-z][\w\-\.]*?\d{4}[a-z]?)*)\](?!\()"),
    # 〔1〕 or 【1】 (Chinese typography)
    "numeric-cjk": re.compile(r"[〔【]\s*(?P<body>\d{1,4}(?:\s*[,，;；\-–—]\s*\d{1,4})*)\s*[〕】]"),
    # \cite{key} / \cite[Sec.~3]{key} / \citep[see][p.~4]{key} / \upcite{key}
    "latex-cite": re.compile(
        r"\\(?:cite|citep|citet|citealp|citeauthor|citeyear|upcite|parencite|textcite|autocite|footcite)\*?"
        r"(?:\[(?P<opt1>[^\]]*)\])?(?:\[(?P<opt2>[^\]]*)\])?\{(?P<body>[^}]+)\}"
    ),
}

_NARRATIVE_STOPWORDS = {
    "fig", "figure", "table", "tab", "eq", "equation", "section", "sec", "chapter",
    "appendix", "in", "on", "at", "by", "for", "from", "since", "until", "during",
    "after", "before", "around", "about", "circa", "year", "years", "version",
    "january", "february", "march", "april", "may", "june", "july", "august",
    "september", "october", "november", "december", "spring", "summer", "autumn", "winter",
    "model", "dataset", "benchmark", "method", "system", "release", "phase", "stage",
    "step", "epoch", "round", "trial", "study", "experiment", "baseline",
    "imagenet", "cifar", "mnist", "coco", "squad", "glue", "superglue", "mmlu",
    "bert", "roberta", "gpt", "llama", "resnet", "vit", "transformer", "chatgpt",
    "pytorch", "tensorflow", "linux", "windows", "python", "covid", "sars",
    "图", "表", "第", "年", "在", "于", "截至", "自", "约",
}
_ZH_NARRATIVE_BAD_PREFIXES = ("该", "本", "此", "其", "某", "新", "原", "主", "各", "多", "全", "上", "以", "早", "相", "近", "实", "数", "文", "研", "模", "方", "算", "系")

_HEADING = re.compile(r"^(#{1,6})\s+(.*?)\s*#*\s*$")
_REF_HEADINGS = re.compile(
    r"^\s*(?:#+\s*)?(?:\*{1,2})?(?:\d+\.?\s*)?(r\s*e\s*f\s*e\s*r\s*e\s*n\s*c\s*e\s*s?|b\s*i\s*b\s*l\s*i\s*o\s*g\s*r\s*a\s*p\s*h\s*y|"
    r"works cited|cited literature|"
    r"参考文献|文後參考文獻|文后参考文献|引用文献|引用書目|资料来源|參考文獻|参\s*考\s*文\s*献)"
    r"(?:\*{1,2})?(?:\s*(?:\{#[^}]+\}|[（(][^）)\n]{1,30}[）)]|`[^`\n]+`(?:\s+p\d+)?))?\s*$",
    re.I,
)
_REF_CONTINUATION = re.compile(r"[（(]\s*continued\s*[）)]\s*$", re.I)
_NON_REF_SECTION = re.compile(
    r"(?:附录|appendix|致谢|acknowledg|supplementary|supporting\s+material|author\s+contributions|funding)",
    re.I,
)
_JOURNAL_REF_BOUNDARY = re.compile(
    r"^[ \t]*(?:#{1,6}[ \t]+)?(?:(?:methods|materials and methods|data availability|"
    r"code availability|online content|additional information|extended data)[ \t]*$|"
    r"(?:publisher['’]s note|open access\s+this article|acknowledgements?|author contributions|"
    r"competing interests|supplementary information|peer review information|"
    r"reprints and permissions|Google Quantum AI and Collaborators)\b|©|<!-- refmgr-protected -->)",
    re.I | re.M,
)
_REF_PAGE_TAIL = re.compile(
    r"^---[ \t]+Page[ \t]+\d+[ \t]+---[ \t]*(?:\n[ \t]*(?:(?:article|letter)[ \t]*)?)*\Z",
    re.I | re.M,
)
_FIG_CAPTION = re.compile(r"^\s*(?:\*\*)?(?:fig(?:ure)?\.?|table|图|圖|表)\s*[A-Z]?\d+", re.I)
_CAPTION_LABEL_PUNCT = re.compile(r"^\s*(?:\*\*)?(?:fig(?:ure)?\.?|table|图|圖|表)\s*[A-Z]?\d+(?:\s*[:：.—–\-|]|\*\*)", re.I)
_PROSE_PREDICATE = re.compile(
    r"(?:\b(?:summarizes?|shows?|compares?|presents?|lists?|reports?|demonstrates?|illustrates?|depicts?|gives?|provides?|indicates?|displays?|contains?|is|are|was|were)\b"
    r"|展示了|显示了|给出了|对比了|说明了|汇总了|总结了|列出了|表明了)",
    re.I,
)


def _is_caption_line(line: str) -> bool:
    if not _FIG_CAPTION.match(line):
        return False
    if _CAPTION_LABEL_PUNCT.match(line):
        return True
    return not _PROSE_PREDICATE.search(line)


_ABBREV_END = re.compile(
    r"(?:\b(?:et\s+al|fig|figs|tab|tabs|eq|eqs|sec|secs|refs?|no|nos|vol|pp?|e\.g|i\.e|vs|cf|dr|prof|mr|mrs|ms|inc|ltd|st|jan|feb|mar|apr|aug|sep|sept|oct|nov|dec)|"
    r"\b[A-Z])\.$",
    re.I,
)


@dataclass
class Citation:
    """One in-text citation occurrence."""
    cid: str                       # C001 ...
    start: int                     # char offsets in manuscript text
    end: int
    style: str                     # marker family
    raw: str                       # raw text, e.g. "[3, 4]"
    keys: List[str]                # resolved refs (numbers as 'n:3', keys as-is, author-year as 'ay:smith|2020')
    section: str = ""
    paragraph: int = 0
    sentence_index: int = 0
    before_text: str = ""          # ~80 chars before the marker (for anchor checks)
    after_text: str = ""           # ~80 chars after
    pre: str = ""
    post: str = ""
    resolved: List[str] = field(default_factory=list)   # ref_ids
    unresolved: List[str] = field(default_factory=list)
    anchor_status: str = ""        # sentence-end | mid-sentence | paragraph-end | after-punctuation | caption | unknown
    claim: str = ""                # sentence text the citation supports (LLM may refine)
    match_basis: str = ""          # why this ref supports this claim (LLM)
    needs_review: List[str] = field(default_factory=list)


@dataclass
class Manuscript:
    text: str
    path: str = ""
    sections: List[dict] = field(default_factory=list)    # [{"title","level","start","end"}]
    citations: List[Citation] = field(default_factory=list)
    extra_ref_ranges: List[Tuple[int, int]] = field(default_factory=list)
    ref_section_range: Tuple[int, int] = (0, 0)           # where the reference list lives (0,0)=none
    ref_list_items: List[dict] = field(default_factory=list)  # [{"n":1,"start","end","text","label"}]
    marker_style: str = ""                                 # dominant style detected
    format: str = "text"                                   # md|txt|tex|docx-converted
    warnings: List[str] = field(default_factory=list)

    @property
    def ref_ranges(self) -> List[Tuple[int, int]]:
        s, e = self.ref_section_range
        return [(s, e), *self.extra_ref_ranges] if e > s else []

    @property
    def body_text(self) -> str:
        body = self.text
        for start, end in reversed(self.ref_ranges):
            body = body[:start] + body[end:]
        return body


def _code_spans(text: str) -> List[Tuple[int, int]]:
    spans: List[Tuple[int, int]] = []
    for m in re.finditer(r"```.*?```|`[^`\n]+`", text, re.S):
        spans.append((m.start(), m.end()))
    return spans


def _math_spans(text: str) -> List[Tuple[int, int]]:
    """Identify LaTeX/Markdown math blocks and inline formulas so bracket intervals like [1, 2] aren't misread."""
    spans: List[Tuple[int, int]] = []
    for pat in (
        r"\$\$.*?\$\$",
        r"\\\[.*?\\\]",
        r"\\\(.*?\\\)",
        r"\\begin\{(?:equation|align|gather|multline|eqnarray)\*?\}.*?\\end\{(?:equation|align|gather|multline|eqnarray)\*?\}",
    ):
        for m in re.finditer(pat, text, re.S):
            spans.append((m.start(), m.end()))
    # Inline $...$: require non-space after opening $, non-space before closing $, and avoid currency "$50 ... $100"
    for m in re.finditer(r"(?<!\\)\$(?!\$|\s)([^$\n]+?)(?<!\s|\\)\$", text):
        if _in_spans(m.start(), spans):
            continue
        inner = m.group(1)
        if re.match(r"^\d+(?:[.,]\d+)?\s", inner):
            continue
        if re.search(r"[\\=<>^_+\-*/\[\]{}]", inner) or MARKERS["numeric-ref"].search(inner):
            spans.append((m.start(), m.end()))
    return spans


def _in_spans(pos: int, spans: List[Tuple[int, int]]) -> bool:
    return any(s <= pos < e for s, e in spans)


def _ref_end_before_page_tail(text: str, start: int, end: int) -> int:
    # A page separator just before resumed prose remains associated with that prose.
    tail = _REF_PAGE_TAIL.search(text, start, end)
    return tail.start() if tail else end


def parse_manuscript(text: str, path: str = "") -> Manuscript:
    text = text.replace("\r\n", "\n").replace("\u00a0", " ")
    ms = Manuscript(text=text, path=path)
    low = (path or "").lower()
    if low.endswith(".tex") or low.endswith(".latex") or "\\begin{document}" in text:
        ms.format = "tex"
    elif low.endswith(".md") or re.search(r"^#{1,6}\s+\S", text, re.M):
        ms.format = "md"
    pos = 0
    lines = text.split("\n")
    offs = []
    for l in lines:
        offs.append(pos)
        pos += len(l) + 1
    heads = []
    for i, l in enumerate(lines):
        m = _HEADING.match(l)
        if m:
            heads.append({"title": m.group(2).strip(), "level": len(m.group(1)), "line": i, "start": offs[i]})
        elif _REF_HEADINGS.match(l):
            heads.append({"title": l.strip(), "level": 0, "line": i, "start": offs[i]})
        elif ms.format == "tex":
            tm = re.match(r"^\s*\\(section|subsection|subsubsection)\*?\{([^}]+)\}", l)
            if tm:
                lvl = {"section": 1, "subsection": 2, "subsubsection": 3}[tm.group(1)]
                heads.append({"title": tm.group(2).strip(), "level": lvl, "line": i, "start": offs[i]})
    _JOURNAL_HEADINGS = re.compile(
        r"^\s*(?:abstract|introduction|background|results(?:\s+and\s+discussion)?|discussion|methods|"
        r"materials\s+and\s+methods|experimental(?:\s+section)?|conclusions?|data\s+availability|"
        r"code\s+availability|acknowledgements?|author\s+contributions|additional\s+information|"
        r"摘要|引言|背景|实验与方法|方法|结果|结果与讨论|讨论|结论)\s*$",
        re.I,
    )
    if not [h for h in heads if h["level"] > 0]:
        ref_line_idx = next((h["line"] for h in heads if _REF_HEADINGS.match(h["title"])), len(lines))
        for i, l in enumerate(lines):
            if _REF_HEADINGS.match(l):
                continue
            ls = l.strip()
            if _JOURNAL_HEADINGS.match(ls):
                heads.append({"title": ls, "level": 1, "line": i, "start": offs[i]})
            elif (
                i < ref_line_idx
                and len(ls) < 60
                and re.match(r"^(?:\d+(?:\.\d+)*\.?|[一二三四五六七八九十]+[、.]|第[一二三四五六七八九十]+[章节部分])[ \t]+\S", ls)
                and not re.match(r"^\d+[,，]", ls)
            ):
                heads.append({"title": ls, "level": 1, "line": i, "start": offs[i]})
        heads.sort(key=lambda h: h["start"])
    # For un-hashed reference headings (e.g. **参考文献**), infer level from body headings so subheadings work
    body_levels = [h["level"] for h in heads if h["level"] > 0]
    default_ref_level = max(body_levels) if body_levels else 1
    for h in heads:
        if h["level"] == 0:
            h["level"] = default_ref_level
    for i, h in enumerate(heads):
        h["end"] = heads[i + 1]["start"] if i + 1 < len(heads) else len(text)
    ms.sections = heads

    is_latex_bib = False
    if ms.format == "tex":
        m_bib = re.search(r"\\begin\{thebibliography\}\s*\{[^}]*\}.*?\\end\{thebibliography\}", text, re.S)
        if m_bib:
            ms.ref_section_range = (m_bib.start(), m_bib.end())
            is_latex_bib = True

    if not is_latex_bib:
        ranges = []
        for idx, h in enumerate(heads):
            if _REF_HEADINGS.match(h["title"]) and (not ranges or _REF_CONTINUATION.search(h["title"])):
                ref_level = h["level"]
                end_pos = len(text)
                for nxt in heads[idx + 1:]:
                    if nxt["level"] <= ref_level or _NON_REF_SECTION.search(nxt["title"]):
                        end_pos = nxt["start"]
                        break
                # Also stop at un-hashed PDF appendix/table headings (e.g. "A\nNEURAL NETWORK..." or "A APPENDIX...")
                ref_start_line = h["line"] + 1
                for li in range(ref_start_line, len(lines)):
                    if offs[li] >= end_pos:
                        break
                    ls = lines[li].strip()
                    if not ls:
                        continue
                    if _JOURNAL_REF_BOUNDARY.match(ls):
                        end_pos = offs[li]
                        break
                    if _NON_REF_SECTION.match(ls) and len(ls) < 80:
                        end_pos = offs[li]
                        break
                    if re.match(r"^[A-Z](?:\.\d+)?\s+[A-Z][A-Z0-9\s\-:]{5,}$", ls):
                        end_pos = offs[li]
                        break
                    if re.fullmatch(r"[A-Z]", ls):
                        nxt_nonempty = next((lines[k].strip() for k in range(li + 1, min(li + 4, len(lines))) if lines[k].strip()), "")
                        if re.match(r"^[A-Z][A-Z0-9\s\-:]{5,}$", nxt_nonempty):
                            end_pos = offs[li]
                            break
                ranges.append((h["start"], _ref_end_before_page_tail(text, h["start"], end_pos)))
        if ranges:
            ms.ref_section_range, *ms.extra_ref_ranges = ranges
    if ms.ref_section_range == (0, 0):
        m = re.search(r"(?ms)^\s*\[1\]\s*.*?(?=^\s*\[2\]\s*)", text)
        if m:
            last = None
            for mm in re.finditer(r"(?m)^[ \t]*\[(\d{1,4})\][ \t]+.+$", text[m.start():]):
                last = m.start() + mm.end()
            ms.ref_section_range = (m.start(), min(last + 1, len(text)) if last else len(text))
            ms.warnings.append("reference section found by [n] pattern, not by heading")
    if ms.ref_section_range == (0, 0):
        # Numbered journal bibliographies can lack a heading and resume after Methods.
        starts = list(re.finditer(r"(?m)^[ \t]*(\d{1,3})\.[ \t]*(?=\D|$)", text))
        runs = []
        current = []
        for match in starts:
            n = int(match.group(1))
            if current and n != int(current[-1].group(1)) + 1:
                if len(current) >= 3:
                    runs.append(current)
                current = []
            current.append(match)
        if len(current) >= 3:
            runs.append(current)
        first = next((run for run in runs if run[0].group(1) == "1"), None)
        inferred_items = []
        if first:
            for i, match in enumerate(first):
                end = first[i + 1].start() if i + 1 < len(first) else len(text)
                stop = _JOURNAL_REF_BOUNDARY.search(text, match.end(), end)
                if stop:
                    end = _ref_end_before_page_tail(text, match.end(), stop.start())
                inferred_items.append((match.start(), end))
            groups = []
            for a, b in inferred_items:
                if groups and groups[-1][1] == a:
                    groups[-1] = (groups[-1][0], b)
                else:
                    groups.append((a, b))
            ms.ref_section_range = groups[0]
            ms.extra_ref_ranges = groups[1:]
            ms.warnings.append("reference sections inferred from sequential numbered entries")
    ms.ref_list_items = []
    for ref_range in ms.ref_ranges:
        ms.ref_list_items.extend(_parse_ref_list(text, ref_range, is_latex_bib=is_latex_bib))
    numbered_ns = [it["n"] for it in ms.ref_list_items if not it.get("unnumbered")]
    if numbered_ns:
        expected_ns = set(range(1, max(numbered_ns) + 1))
        missing_ns = sorted(expected_ns - set(numbered_ns))
        if missing_ns:
            ms.warnings.append(f"missing reference list numbers: {missing_ns[:20]}")
    ms.citations, ms.marker_style = _find_citations(text, ms)
    return ms


_LIGATURES = str.maketrans({"ﬁ": "fi", "ﬂ": "fl", "ﬀ": "ff", "ﬃ": "ffi", "ﬄ": "ffl"})
_PDF_FOOTER_LINE = re.compile(
    r"^(?:---\s*Page\s+\d+\s*---|ARTICLE|LETTER|REVIEW ARTICLE|COMMUNICATION|\d{1,4}|"
    r".*\|\s*(?:https?://doi\.org/\S+|www\.[A-Za-z0-9.\-]+\.\w+).*|"
    r"NATURE\s+COMMUNICATIONS\s*\|.*)$",
    re.I,
)


def _join_wrapped_ref_line(previous: str, continuation: str, source_folded: str = "") -> str:
    if previous.endswith("\u00ad"):
        return previous[:-1] + continuation
    if previous.endswith("-") and continuation:
        if re.search(r"(?:https?://|10\.\d{4,9}/)\S+-$", previous, re.I):
            return previous + continuation
        if continuation[0].islower():
            left = re.search(r"[^\W\d_]+-$", previous)
            right = re.match(r"[^\W\d_]+", continuation)
            if left and right and (left.group() + right.group()).casefold() in source_folded:
                return previous + continuation
            return previous[:-1] + continuation
    return f"{previous} {continuation}"


def _clean_pdf_ref_chunk(raw: str, source_folded: str = "") -> str:
    """Strip cross-page publisher footers/page numbers and repair PDF ligatures & soft hyphenation."""
    s = (raw or "").translate(_LIGATURES)
    if "\n" not in s:
        return s.strip()
    kept: List[str] = []
    for ln in s.splitlines():
        st = ln.strip()
        if not st or _PDF_FOOTER_LINE.match(st):
            continue
        if kept and kept[-1].endswith(("-", "\u00ad")):
            kept[-1] = _join_wrapped_ref_line(kept[-1], st, source_folded)
        else:
            kept.append(st)
    return " ".join(kept).strip()


def _parse_ref_list(text: str, rng: Tuple[int, int], is_latex_bib: bool = False) -> List[dict]:
    s, e = rng
    if s == 0 and e == 0:
        return []
    seg = text[s:e]
    source_folded = text.casefold()
    items = []
    if is_latex_bib:
        pat_tex = re.compile(r"\\bibitem(?:\[[^\]]*\])?\{([^}]+)\}\s*(.*?)(?=\\bibitem|\\end\{thebibliography\})", re.S)
        for idx, m in enumerate(pat_tex.finditer(seg), 1):
            items.append({
                "n": idx,
                "start": s + m.start(),
                "end": s + m.end(),
                "text": re.sub(r"\s+", " ", m.group(2)).strip(),
                "label": m.group(1).strip(),
                "latex_key": m.group(1).strip(),
                "latex_bibitem": True,
            })
        return items

    pat = re.compile(r"(?m)^[ \t]*(?:\[[ ]?(\d{1,4})[ ]?\]|(\d{1,4})[.、．]|（(\d{1,4})）)(?:[ \t]+|(?=[ \t]*\n[ \t]*\S))")
    raw_matches = list(pat.finditer(seg))
    ms_: List[re.Match] = []
    prev_n = 0
    for m in raw_matches:
        n_val = int(m.group(1) or m.group(2) or m.group(3))
        if 1800 <= n_val <= 2100 and n_val != prev_n + 1:
            continue
        ms_.append(m)
        prev_n = n_val
    if ms_:
        for i, m in enumerate(ms_):
            n = m.group(1) or m.group(2) or m.group(3)
            start = s + m.start()
            end = s + (ms_[i + 1].start() if i + 1 < len(ms_) else len(seg))
            item_raw = re.split(r"\n#{1,6}\s+", text[s + m.end():end], maxsplit=1)[0].strip()
            item_text = _clean_pdf_ref_chunk(item_raw, source_folded)
            items.append({"n": int(n), "start": start, "end": end,
                          "text": item_text, "label": m.group(0).strip()})
        return items

    # Unnumbered bibliography (e.g., APA 7 / PDF wrapped references):
    # stitch wrapped continuation lines, repair PDF soft hyphenation, skip page numbers, stop at appendices/tables.
    lines = seg.splitlines(keepends=True)
    offset = 0
    entries_raw: List[Tuple[int, int, str]] = []
    first_line = True
    buf_start = -1
    buf_end = -1
    buf_text = ""

    def _flush_buf() -> None:
        nonlocal buf_start, buf_end, buf_text
        if buf_text.strip():
            entries_raw.append((buf_start, buf_end, buf_text.strip()))
        buf_start, buf_end, buf_text = -1, -1, ""

    def _is_appendix_or_table(li: int, stripped: str) -> bool:
        if _NON_REF_SECTION.match(stripped) and len(stripped) < 80:
            return True
        if re.match(r"^(?:Table|Figure|Fig\.)\s+[A-Z]?\d+\s*[:.]", stripped, re.I):
            return True
        if re.match(r"^[A-Z](?:\.\d+)?\s+[A-Z][A-Z0-9\s\-:]{5,}$", stripped):
            return True
        if re.fullmatch(r"[A-Z]", stripped):
            nxt_ne = next((lines[k].strip() for k in range(li + 1, min(li + 4, len(lines))) if lines[k].strip()), "")
            if re.match(r"^[A-Z][A-Z0-9\s\-:]{5,}$", nxt_ne):
                return True
        return False

    for li, ln in enumerate(lines):
        ln_len = len(ln)
        stripped = ln.strip()
        if first_line and _REF_HEADINGS.match(stripped):
            first_line = False
            offset += ln_len
            continue
        first_line = False
        if not stripped:
            offset += ln_len
            continue
        if _HEADING.match(stripped):
            _flush_buf()
            offset += ln_len
            continue
        if _is_appendix_or_table(li, stripped):
            _flush_buf()
            break
        # Skip standalone PDF page numbers and page banners
        if re.fullmatch(r"\d{1,4}", stripped) or re.fullmatch(r"---\s*Page\s+\d+\s*---", stripped, re.I):
            offset += ln_len
            continue
        if not buf_text:
            buf_start = s + offset
            buf_end = s + offset + ln_len
            buf_text = stripped
            offset += ln_len
            continue
        # Decide whether `stripped` continues `buf_text` or begins a new bibliography entry
        has_year = bool(re.search(r"\b(?:1[5-9]|20)\d{2}[a-z]?\b|\(n\.d\.\)", buf_text))
        ends_with_year = bool(re.search(r"(?:1[5-9]|20)\d{2}[a-z]?\.?$", buf_text))
        ends_with_id = bool(re.search(r"(?:https?://\S+|10\.\d{4,9}/\S+|arXiv:\S+)\.?$", buf_text, re.I))
        has_paren_year = bool(re.search(r"[\(（](?:(?:1[5-9]|20)\d{2}[a-z]?|n\.d\.)[\)）]", buf_text))
        nxt_is_tail = (
            stripped[0].islower()
            or bool(re.match(r"^(?:https?://|doi\s*:|arxiv\s*:|pp?\.\s*\d|in\s+|vol\.|no\.)", stripped, re.I))
        )
        starts_new = False
        if buf_text.endswith("-") and stripped[0].islower():
            starts_new = False
        elif not has_year:
            starts_new = False
        elif (ends_with_year or ends_with_id) and not nxt_is_tail:
            starts_new = True
        elif has_paren_year and buf_text.endswith((".", ")", "。")) and not nxt_is_tail:
            if re.match(r"^(?:[A-Z\u4e00-\u9fff])", stripped):
                starts_new = True
        if starts_new:
            _flush_buf()
            buf_start = s + offset
            buf_end = s + offset + ln_len
            buf_text = stripped
        else:
            buf_text = _join_wrapped_ref_line(buf_text, stripped, source_folded)
            buf_end = s + offset + ln_len
        offset += ln_len
    _flush_buf()
    for idx, (st, en, txt) in enumerate(entries_raw, 1):
        items.append({"n": idx, "start": st, "end": en, "text": txt, "label": "", "unnumbered": True})
    return items


def _find_citations(text: str, ms: Manuscript) -> Tuple[List[Citation], str]:
    cits: List[Citation] = []
    rs, re_ = ms.ref_section_range
    in_refs = lambda p: any(a <= p < b for a, b in [ms.ref_section_range] + ms.extra_ref_ranges)  # noqa: E731
    ignored_spans = _code_spans(text) + _math_spans(text) + [(m.start(), m.end()) for m in re.finditer(r"<!-- refmgr-protected -->.*?<!-- /refmgr-protected -->", text, re.S)]
    votes: Dict[str, int] = {}
    listed_numbers = {item["n"] for item in ms.ref_list_items if not item.get("unnumbered")}
    for fam, rx in MARKERS.items():
        for m in rx.finditer(text):
            if in_refs(m.start()) or _in_spans(m.start(), ignored_spans):
                continue
            if fam in ("numeric-bracket", "numeric-cjk", "superscript") and _looks_like_noncitation(m, text, listed_numbers):
                continue
            if fam == "numeric-ref" and re.search(
                r"\b(?:catalogue|catalog|sample|specimen|batch|lot|item|invoice|order|serial|fig(?:ure)?|table|eq(?:uation)?)\.?\s*$",
                text[max(0, m.start() - 24):m.start()],
                re.I,
            ):
                continue
            if fam == "author-year-narrative":
                if _looks_like_non_narrative(m):
                    continue
                if re.match(
                    r"^[ \t]*(?:\^[ \t]*|\{\{sup\}\}|<sup>[ \t]*)?(?:\[[\d,\s\-–—]+\]|\\cite[a-z]*\*?(?:\[[^\]]*\])?\{[^}]+\})",
                    text[m.end():m.end() + 48],
                ):
                    continue
            citation = _make_citation(m, fam, text, ms)
            if citation.keys and not all(key.startswith("ay:?|") for key in citation.keys):
                cits.append(citation)
    cits.sort(key=lambda c: c.start)
    out: List[Citation] = []
    for c in cits:
        if out and c.start < out[-1].end:
            continue
        out.append(c)
    for i, c in enumerate(out):
        votes[c.style] = votes.get(c.style, 0) + 1
        c.cid = f"C{i+1:03d}"
        c.paragraph = text.count("\n\n", 0, c.start) + 1
        c.section = _section_for(ms, c.start)
        c.anchor_status = _anchor_status(c, text)
    return out, max(votes, key=votes.get) if votes else ""


def _is_strong_narrative(raw: str) -> bool:
    head = re.split(r"[\(（]", raw, maxsplit=1)[0].strip()
    if re.search(r"\b(?:et\s+al\.?|and)\b|&", head, re.I):
        return True
    if has_cjk(head) and any(k in head for k in ("等", "与", "和")):
        return True
    return False


def _looks_like_non_narrative(m: re.Match) -> bool:
    raw = m.group(0)
    head = re.split(r"[\(（]", raw, maxsplit=1)[0].strip()
    first_tok = re.split(r"\s+", head)[0].lower().rstrip(".")
    if first_tok in _NARRATIVE_STOPWORDS:
        return True
    strong = _is_strong_narrative(raw)
    if has_cjk(head):
        if head.startswith(_ZH_NARRATIVE_BAD_PREFIXES):
            return True
        if not strong and (len(head) < 2 or len(head) > 3 or head[0] not in _SURNAME_CJK_TO_PINYIN):
            return True
    else:
        if not strong:
            if head.isupper() or head.lower() in _NARRATIVE_STOPWORDS:
                return True
    return False


def _looks_like_noncitation(m: re.Match, text: str, listed_numbers: set) -> bool:
    body = m.group("body")
    nums = [int(x) for x in re.findall(r"\d+", body)]
    if not nums:
        return True
    if 0 in nums and 0 not in listed_numbers:
        return True
    if any(n > 400 and n not in listed_numbers for n in nums):  # [2020] years etc.
        return True
    # Markdown link [1](url)
    after = text[m.end():m.end() + 2]
    if after.startswith("("):
        return True
    # Markdown reference-link definition: "[1]: http..." at line start
    line_start = text.rfind("\n", 0, m.start()) + 1
    if text[line_start:m.start()].strip() == "" and after.startswith(":"):
        return True
    # Programming array indexing: arr_x[1], arr[1] = 2, arr[1][2] = 3
    prev_word = text[max(0, m.start() - 24):m.start()]
    if re.search(r"[A-Za-z0-9_]+_[A-Za-z0-9_]*$", prev_word):
        return True
    if re.match(r"^\s*=", text[m.end():m.end() + 4]):
        return True
    if re.search(r"[A-Za-z0-9_]$", prev_word) and re.match(r"^\[[^\]]+\]\s*[=+\-*/;]", text[m.end():m.end() + 25]):
        return True
    return False


def _extract_sentence(text: str, start: int, end: int, style: str = "") -> str:
    """Extract the sentence containing [start, end) without splitting on abbreviations or decimals.
    When an inline marker sits right after terminal sentence punctuation ('after-punctuation'),
    attribute it to the preceding sentence rather than the following one."""
    para_s = text.rfind("\n\n", 0, start)
    para_s = 0 if para_s == -1 else para_s + 2
    para_e = text.find("\n\n", end)
    para_e = len(text) if para_e == -1 else para_e
    line_s = max(para_s, text.rfind("\n", 0, start) + 1)

    scan_from = start - 1
    sent_e_override: Optional[int] = None
    line_before = text[line_s:start].rstrip()
    if (
        style != "author-year-narrative"
        and len(line_before) >= 2
        and line_before[-1] in (".", "。", "!", "！", "?", "？")
        and not _ABBREV_END.search(line_before)
        and line_before[:-1].strip()
    ):
        punct_idx = line_s + len(line_before) - 1
        prev_ch = text[punct_idx - 1] if punct_idx > 0 else ""
        nxt_ch = text[punct_idx + 1] if punct_idx + 1 < len(text) else ""
        if not (text[punct_idx] == "." and prev_ch.isdigit() and nxt_ch.isdigit()):
            scan_from = punct_idx - 1
            sent_e_override = end

    def _is_hard_newline(nl_pos: int) -> bool:
        prev_ls = text.rfind("\n", para_s, nl_pos) + 1
        prev_line = text[prev_ls:nl_pos].strip()
        nxt_le = text.find("\n", nl_pos + 1, para_e)
        nxt_line = text[nl_pos + 1:(para_e if nxt_le == -1 else nxt_le)].strip()
        if not prev_line or not nxt_line:
            return True
        if re.match(r"^(?:#{1,6}\s|[-*+]\s|\d+[.)]\s|\||\\(?:section|subsection|begin|end|item)|---\s*Page\b)", nxt_line):
            return True
        if re.match(r"^(?:#{1,6}\s|\||\\(?:section|subsection)|(?:Fig(?:ure)?\.?|Table|图|表)\s*[A-Z]?\d+)", prev_line, re.I):
            return True
        if prev_line[-1] in ("。", "！", "？", "：", ":"):
            return True
        if prev_line[-1] in (".", "!", "?") and not _ABBREV_END.search(prev_line):
            return True
        return False

    def _clean_claim(s: str) -> str:
        s = re.sub(r"([A-Za-z])-\s*\n\s*([a-z])", r"\1\2", s)
        return re.sub(r"\s*\n\s*", " ", s).strip()

    # Scan backwards within paragraph to find real sentence boundary before `scan_from`
    sent_s = para_s
    i = scan_from
    while i >= para_s:
        ch = text[i]
        if ch == "\n":
            if _is_hard_newline(i):
                sent_s = i + 1
                break
            i -= 1
            continue
        if ch in ("。", "！", "？"):
            sent_s = i + 1
            break
        if ch in (".", "!", "?"):
            nxt = text[i + 1:i + 2]
            prev = text[i - 1:i] if i > 0 else ""
            if ch == "." and prev.isdigit() and nxt.isdigit():
                i -= 1
                continue
            if nxt in ("", " ", "\t", "\n") and not _ABBREV_END.search(text[max(para_s, i - 15):i + 1]):
                sent_s = i + 1
                break
        i -= 1

    if sent_e_override is not None:
        return _clean_claim(text[sent_s:sent_e_override])

    # Scan forwards within paragraph to find real sentence boundary after `end`
    sent_e = para_e
    j = end
    while j < para_e:
        ch = text[j]
        if ch == "\n":
            if _is_hard_newline(j):
                sent_e = j
                break
            j += 1
            continue
        if ch in ("。", "！", "？"):
            sent_e = j + 1
            break
        if ch in (".", "!", "?"):
            nxt = text[j + 1:j + 2]
            prev = text[j - 1:j] if j > 0 else ""
            if ch == "." and prev.isdigit() and nxt.isdigit():
                j += 1
                continue
            if nxt in ("", " ", "\t", "\n") and not _ABBREV_END.search(text[max(para_s, j - 15):j + 1]):
                sent_e = j + 1
                break
        j += 1
    return _clean_claim(text[sent_s:sent_e])


def _make_citation(m: re.Match, fam: str, text: str, ms: Manuscript) -> Citation:
    body = m.group("body")
    pre = m.groupdict().get("pre") or ""
    post = m.groupdict().get("post") or ""
    keys: List[str] = []
    if fam in ("numeric-bracket", "superscript", "numeric-cjk", "numeric-ref"):
        for tok in re.split(r"[,，;；]", body):
            tok = tok.strip()
            if re.match(r"^\d+\s*[-–—]\s*\d+$", tok):
                a, b = map(int, re.split(r"[-–—]", tok))
                keys.extend(f"n:{k}" for k in range(a, b + 1))
            elif tok.isdigit():
                keys.append(f"n:{int(tok)}")
        if fam == "superscript" and not (m.group(0).startswith("^") or "<sup>" in m.group(0) or "{{sup}}" in m.group(0)):
            fam = "numeric-bracket"
    elif fam == "citekey-bracket":
        keys = [k.strip() for k in re.split(r"[,;，；]", body) if k.strip()]
    elif fam == "latex-cite":
        keys = [k.strip() for k in body.split(",") if k.strip()]
        opt1 = (m.groupdict().get("opt1") or "").strip()
        opt2 = (m.groupdict().get("opt2") or "").strip()
        if opt1 and opt2:
            pre, post = opt1, opt2
        elif opt1:
            post = opt1
    elif fam == "pandoc":
        keys = re.findall(r"@([A-Za-z][\w\-\.]*\d{4}[a-z]?)", m.group(0))
    elif fam in ("author-year", "author-year-narrative"):
        body_clean = re.sub(r"([A-Za-z])-\s*\n\s*([a-z])", r"\1\2", body)
        body_clean = re.sub(r"\s+", " ", body_clean).strip()
        if fam == "author-year-narrative":
            mm = re.match(r"^(?P<au>.+?)\s*[\(（]\s*(?P<yr>(?:1[5-9]|20)\d{2}[a-z]?)\s*[\)）]$", body_clean)
            if mm:
                keys.append(f"ay:{_ay_key(mm.group('au'))}|{mm.group('yr')}")
        else:
            last_au = ""
            for part in re.split(r"[;；]", body_clean):
                part = part.strip()
                mm = re.match(
                    r"(?P<pre>(?:see|e\.g\.|cf\.|参见|例如)\s+)?(?P<au>[^,，]+?)(?:,|，|\s)\s*(?P<yrs>(?:1[5-9]|20)\d{2}[a-z]?(?:\s*[,，]\s*(?:1[5-9]|20)\d{2}[a-z]?)*)",
                    part,
                )
                if mm:
                    last_au = _ay_key(mm.group("au"))
                    for yr in re.findall(r"(?:1[5-9]|20)\d{2}[a-z]?", mm.group("yrs")):
                        keys.append(f"ay:{last_au}|{yr}")
                elif last_au and re.fullmatch(r"(?:1[5-9]|20)\d{2}[a-z]?", part):
                    keys.append(f"ay:{last_au}|{part}")
                else:
                    keys.append(f"ay:?|{part}")
        pre = pre or ""
    c = Citation(cid="", start=m.start(), end=m.end(), style=fam, raw=m.group(0), keys=keys, pre=pre, post=post)
    c.before_text = text[max(0, m.start() - 80):m.start()]
    c.after_text = text[m.end():m.end() + 80]
    c.claim = _extract_sentence(text, m.start(), m.end(), style=fam)
    return c


def _ay_key(au: str) -> str:
    au = re.sub(
        r"^(?:see|e\.g\.|cf\.|adapted\s+from|modified\s+from|reproduced\s+from|source\s*:\s*|参见|例如|引自|改编自|改绘自|数据来源(?:于)?|数据改编自|数据引自|资料来源(?:于)?)\s*",
        "", au or "", flags=re.I,
    )
    au = re.sub(r"(?:\s+(?:et\s+al\.?|and)\b|\s*&\s*|\s*(?:等|与|和)\s*).*", "", au, flags=re.I)
    au = re.sub(r"[,，.。]+", " ", au).strip()
    if not au:
        return ""
    if has_cjk(au):
        return _PUNCT.sub("", au.split()[0])
    first = re.split(r"\s+", au)[0]
    first = unicodedata.normalize("NFKD", first)
    first = "".join(ch for ch in first if not unicodedata.combining(ch))
    return _PUNCT.sub("", first.lower())


def _section_for(ms: Manuscript, pos: int) -> str:
    cur = ""
    for h in ms.sections:
        if h["start"] <= pos:
            cur = h["title"]
        else:
            break
    return cur


def _anchor_status(c: Citation, text: str) -> str:
    line_start = text.rfind("\n", 0, c.start) + 1
    line_end = text.find("\n", c.end)
    line_end = len(text) if line_end == -1 else line_end
    line = text[line_start:line_end]
    if _is_caption_line(line):
        return "caption"
    before_full = text[line_start:c.start].rstrip()
    if (c.style != "author-year-narrative" and before_full
            and before_full[-1] in (".", "。", "!", "！", "?", "？")
            and not _ABBREV_END.search(before_full)):
        return "after-punctuation"
    # Look past immediately adjacent numeric/LaTeX citation markers (e.g. "[1][2]。")
    adj_m = re.match(
        r"^(?:[ \t]*(?:\^|\{\{sup\}\}|<sup>)?\[[\d,\s\-–—]+\](?:\{\{/sup\}\}|</sup>)?|[ \t]*\\cite[a-z]*\*?(?:\[[^\]]*\])*\{[^}]+\})*",
        text[c.end:line_end],
    )
    eff_end = c.end + (adj_m.end() if adj_m else 0)
    after = text[eff_end:eff_end + 3]
    before = text[max(0, c.start - 2):c.start]
    rest_line = text[eff_end:line_end].strip()
    if rest_line == "":
        return "paragraph-end"
    if re.match(r"^\s*[.。!！?？;；]\s*$", rest_line):
        return "sentence-end"
    if re.match(r"^[,，]", after) or re.search(r"[,，]$", before):
        return "mid-sentence"
    if re.match(r"^\s*[.。!！?？]", after):
        return "sentence-end"
    return "mid-sentence"


# --------------------------------------------------------------------------------------
# Resolution of citation keys → ref_ids
# --------------------------------------------------------------------------------------
def _split_free_authors(auth_part: str) -> List[str]:
    """Split an unformatted author segment without breaking initials like 'Andrew L. Maas'."""
    s = (auth_part or "").strip(" ;:,")
    s = re.sub(r"\b(?:et\s+al|&\s*al)\.?$", "; others", s, flags=re.I)
    if not re.search(r"\b[A-Z]\.$", s):
        s = s.rstrip(".")
    if not s:
        return []
    if re.search(r",\s*[A-Z]\.(?:\s*[A-Z]\.)*(?:\s*,|\s*&|\s+and\b|\s+et\s+al\b|$)", s, re.I):
        s = re.sub(r",?\s+(et\s+al\.?)$", r"; \1", s, flags=re.I)
        parts = re.split(r"\s*,\s*&\s*|\s*&\s*|\s*;\s*|(?<=\.),\s*(?:(?:and|&)\s+)?|\s*,\s+and\s+", s)
    else:
        s = re.sub(r"\s*,\s*(?:and|&)\s+", "; ", s, flags=re.I)
        s = re.sub(r"\s+(?:and|&)\s+", "; ", s, flags=re.I)
        s = re.sub(r"\s*[,，;；]\s*", "; ", s)
        parts = s.split(";")
    out: List[str] = []
    for p in parts:
        p = re.sub(r"^(?:and|&)\s+", "", p.strip(" ,"), flags=re.I)
        if not re.search(r"\b[A-Z]\.$", p):
            p = p.rstrip(".")
        if p:
            out.append(p)
    return out


_SURNAME_WORD = r"[A-Z\u00c0-\u024f][A-Za-z\u00c0-\u024f'’\-]+"
_NATURE_SURNAME = rf"(?:(?:{'|'.join(sorted(_NAME_PARTICLES))})\s+)*{_SURNAME_WORD}(?:\s+{_SURNAME_WORD})?"
_NATURE_INITIALS = r"[A-Z]\.(?:\s*[-–]?[A-Z]\.)*"
_NATURE_AUTHOR = re.compile(rf"(?P<family>{_NATURE_SURNAME}),\s*(?P<initials>{_NATURE_INITIALS})")
_NATURE_AUTHOR_NO_COMMA = re.compile(rf"(?P<family>{_NATURE_SURNAME})\s+(?P<initials>{_NATURE_INITIALS})")
_NATURE_AUTHOR_SEPARATOR = re.compile(r"^(?:\s*,\s*(?:&\s*|and\s+)?|\s*;\s*|\s+&\s+|\s+and\s+)")
_CONFERENCE_VENUE = re.compile(
    r"(?:^Proc\.\s|\b(?:proceedings|conference|symposium|workshop|neurips|nips|icml|iclr|cvpr|iccv|eccv|acl|emnlp|naacl|coling|aaai|ijcai|bmvc|"
    r"(?:adv\.\s*)?neural\s+(?:information|inf\.)\s+(?:processing|process\.)\s+(?:systems|syst)|machine vision conference|"
    r"learning representations|computational linguistics)\b)",
    re.I,
)


def _split_nature_authors(text: str) -> Tuple[List[str], str]:
    """Read the leading author list, stopping before title or standalone 'in' clauses."""
    author = _NATURE_AUTHOR.match(text)
    if not author:
        corporate = re.match(r"^([^.]+?\b(?:AI|Collaboration|Collaborators|Consortium|Group|Organization|Organisation))\.\s+(.+)$", text)
        if corporate:
            return [corporate.group(1)], corporate.group(2)
        boundary = re.match(r"^(.{2,400}?)(?<![A-Z])\.\s+(.+)$", text)
        return (_split_free_authors(boundary.group(1)), boundary.group(2)) if boundary else ([], text)

    authors = [f"{author['family']}, {author['initials']}"]
    rest = text[author.end():]
    while (separator := _NATURE_AUTHOR_SEPARATOR.match(rest)):
        candidate = rest[separator.end():]
        author = _NATURE_AUTHOR.match(candidate) or _NATURE_AUTHOR_NO_COMMA.match(candidate)
        if not author:
            break
        authors.append(f"{author['family']}, {author['initials']}")
        rest = candidate[author.end():]

    abbreviated = re.match(r"^[\s,;]*et\s+al\.\s*", rest, re.I)
    if abbreviated:
        authors.append("others")
        rest = rest[abbreviated.end():]
    return authors, rest.strip()


def parse_free_ref_line(raw: str, source_file: str = "", reflist_n: Optional[int] = None,
                        source_key: str = "") -> Entry:
    """Best-effort extraction of author/year/title/journal/vol/pages/DOI/arXiv from an unformatted bibliography line."""
    t = _clean_pdf_ref_chunk(raw)
    # Rejoin PDF wraps immediately after a URL scheme, known DOI host, or path delimiter.
    link_text = re.sub(r"(https?://)\s+(?=[\w.-]+\.[A-Za-z]{2,})", r"\1", t, flags=re.I)
    link_text = re.sub(r"(https?://(?:dx\.)?doi\.)\s+(?=org/)", r"\1", link_text, flags=re.I)
    link_text = re.sub(
        r"(https?://\S+[/-])\s+(?=[\w][^\s()]*(?:\s+\((?:1[5-9]|20)\d{2}[a-z]?\)|\s*$))",
        r"\1", link_text, flags=re.I,
    )
    url_m = re.search(r"https?://[^\s()]+", link_text, re.I)
    url = url_m.group(0).rstrip(".,;") if url_m else ""
    doi_m = re.search(r"10\.\d{4,9}/[^\s\]\)]+", link_text)
    doi = normalise_doi(doi_m.group(0)) if doi_m else ""
    aid = arxiv_id_from_text(link_text)
    t_no_id = re.sub(r"(?:https?://(?:dx\.)?doi\.org/)?10\.\d{4,9}/\S+", "", link_text)
    t_no_id = re.sub(r"https?://[^\s()]+", "", t_no_id, flags=re.I)
    t_no_id = re.sub(r"arxiv:\S+", "", t_no_id, flags=re.I).strip()
    t_year_scan = re.sub(r"https?://\S+", "", t_no_id)
    t_year_scan = re.sub(r"\b\d{1,5}\s*[-–—]+\s*\d{1,5}\b", "", t_year_scan)

    year = ""
    year_suffix = ""
    ym_paren = re.search(r"[\(（]((?:1[5-9]|20)\d{2})([a-z])?[\)）]", t_no_id)
    ym_end_pub = None
    if not ym_paren:
        # Book / chapter end paren like "(Springer, New York, 2008)."
        ym_end_pub = re.search(
            r"\(([^()]{2,80}?,\s*((?:1[5-9]|20)\d{2}))\)(?:\s+(\d{1,5}\s*[-–—]\s*\d{1,5}))?\s*\.?\s*$",
            t_no_id,
        )
    after_year = t_no_id[ym_paren.end():].strip(" .;") if ym_paren else ""
    ym_paren_is_end = bool(ym_paren and (not after_year or re.fullmatch(
        r"(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)\.?\s+[1-3]?\d", after_year, re.I,
    )))
    ym_auth_yr = None if (ym_paren or ym_end_pub) else re.match(
        r"^(.{2,600}?)[.,\s]+((?:1[5-9]|20)\d{2})([a-z])?\.\s+(?=[A-Z\u4e00-\u9fff\"“])",
        t_year_scan,
    )
    if ym_paren:
        year = ym_paren.group(1)
        year_suffix = (ym_paren.group(2) or "").lower()
    elif ym_end_pub:
        year = ym_end_pub.group(2)
    elif ym_auth_yr:
        year = ym_auth_yr.group(2)
        year_suffix = (ym_auth_yr.group(3) or "").lower()
    else:
        ym_suf = re.search(r"\b((?:1[5-9]|20)\d{2})([a-z])(?=[.\s,]|$)", t_year_scan)
        if ym_suf:
            year = ym_suf.group(1)
            year_suffix = ym_suf.group(2).lower()
        else:
            ym_all = re.findall(r"\b((?:1[5-9]|20)\d{2})\b", t_year_scan)
            if ym_all:
                year = ym_all[-1]

    authors: List[str] = []
    title = t
    journal = ""
    volume = ""
    issue = ""
    pages = ""
    publisher = ""
    address = ""
    explicit_type_code = ""
    inferred_chapter = False

    if ym_paren_is_end or ym_end_pub:
        # Nature / ACS / RSC end-parenthesized year format:
        # "Authors. Title. Journal Vol, Pages (2014)." or "Author. in Book ... (Publisher, City, 2008)."
        body = t_no_id[:(ym_paren.start() if ym_paren else ym_end_pub.start())].strip(" .")
        if ym_end_pub:
            pub_parts = [p.strip() for p in ym_end_pub.group(1).split(",") if p.strip()]
            if len(pub_parts) >= 2:
                publisher = pub_parts[0]
                if len(pub_parts) >= 3:
                    address = pub_parts[1]
            if ym_end_pub.group(3):
                pages = re.sub(r"\s*[-–—]+\s*", "-", ym_end_pub.group(3))
        authors, after_auth = _split_nature_authors(body)
        in_container = re.match(r"^(?:(?P<title>.+?[.?!])\s+)?in\s+(?P<container>.+)$", after_auth, re.I)
        if in_container and in_container["title"] and not (ym_end_pub or _CONFERENCE_VENUE.search(in_container["container"])):
            in_container = None
        if in_container:
            inferred_chapter = True
            title = (in_container["title"] or "").rstrip(" .")
            container = in_container["container"]
            pm_ch = re.search(r"\b(\d{1,5}\s*[-–—]\s*\d{1,5})\s*$", container)
            if pm_ch:
                pages = re.sub(r"\s*[-–—]+\s*", "-", pm_ch.group(1))
                container = container[:pm_ch.start()]
            journal = container.strip(" ,.")
        else:
            m_jv = re.match(
                r"^(?P<ti>.+?[.?!])\s+(?P<j>[A-Za-z][^?!]*?)\s+(?P<vol>\d{1,5})(?:\s*\((?P<iss>[^)]+)\))?"
                r"(?:,\s*(?P<pg>[A-Za-z]?\d+(?:\s*[-–—]\s*[A-Za-z]?\d+)?))?\s*$",
                after_auth,
            )
            if m_jv:
                title = m_jv.group("ti").strip(" .")
                journal = m_jv.group("j").strip(" ,.")
                # A part label introduces another title clause, not the name of the venue.
                if re.search(r":\s*(?:Part\s+)?[IVXLCDM]+$", title):
                    subtitle = re.match(r"^(.+?[.?!])\s+(\S.+)$", journal)
                    if subtitle:
                        title = f"{m_jv['ti']} {subtitle[1].rstrip('.')}"
                        journal = subtitle[2]
                volume = m_jv.group("vol").strip()
                issue = (m_jv.group("iss") or "").strip()
                pages = re.sub(r"\s*[-–—]+\s*", "-", m_jv.group("pg") or "")
            else:
                m_ti_j = re.match(r"^(?P<ti>.+?[.?!])\s+(?P<j>[A-Za-z\u4e00-\u9fff].+)$", after_auth)
                if m_ti_j:
                    title = m_ti_j.group("ti").strip(" .")
                    journal = m_ti_j.group("j").strip(" .")
                elif after_auth:
                    title = after_auth.strip(" .")
    elif ym_paren or ym_auth_yr:
        auth_part = (t_no_id[:ym_paren.start()] if ym_paren else ym_auth_yr.group(1)).strip().rstrip(".,; ")
        if auth_part:
            authors = _split_free_authors(auth_part)
        rest = (t_no_id[ym_paren.end():] if ym_paren else t_year_scan[ym_auth_yr.end():]).lstrip(" .:。")
        if rest:
            parts = [p.strip() for p in re.split(r"\.\s+(?=[A-Z\u4e00-\u9fff*])", rest, maxsplit=1)]
            title = parts[0].strip("*")
            if len(parts) > 1:
                journal = parts[1].strip("* .")
    else:
        # GB/T or unparenthesized "Authors. Title[J]. Journal, 2020." (protect middle initials like 'Andrew L. Maas')
        m_gbt = re.match(r"^(.{2,600}?)(?<![A-Z])[.。]\s+([^\[]+?)(?:\[([^\]]+)\])?(?://|\.\s+|$)", t_no_id)
        if not m_gbt:
            m_gbt = re.match(r"^([^.。]{2,600}?)\.\s+([^\[]+?)(?:\[([^\]]+)\])(?://|\.\s+|$)", t_no_id)
        if m_gbt:
            authors = _split_free_authors(m_gbt.group(1))
            if m_gbt.group(2).strip():
                title = m_gbt.group(2).strip(" *")
            explicit_type_code = (m_gbt.group(3) or "").strip().upper()
            tail = t_no_id[m_gbt.end():].strip(" .")
            if tail:
                journal = tail

    # Clean journal/venue & extract pages if present
    if journal and not pages:
        pm = re.search(r"(?:pp?\.?\s*|:\s*)(\d{1,5}\s*[-–—]+\s*\d{1,5})", journal, re.I)
        if pm:
            pages = re.sub(r"\s*[-–—]+\s*", "-", pm.group(1))
            journal = (journal[:pm.start()] + journal[pm.end():]).strip(" ,.;:")
    if journal:
        journal = re.sub(r"^(?:In\s+|//\s*)", "", journal, flags=re.I)
        if journal.lower() in ("preprint at", "preprint available at"):
            journal = ""
        if year:
            journal = re.sub(rf"[,.\s]*\b{re.escape(year)}[a-z]?\b\.?$", "", journal).strip(" ,.;:")

    # Infer entry type for structured rendering on explicit conversion
    code_to_type = {
        "J": "journal-article", "J/OL": "journal-article",
        "C": "conference-paper", "C/OL": "conference-paper",
        "M": "book", "M/OL": "book",
        "D": "thesis-phd", "R": "tech-report", "EB/OL": "webpage", "DS": "dataset", "CP": "software",
    }
    entry_type = code_to_type.get(explicit_type_code, "")
    if not entry_type:
        if inferred_chapter and not _CONFERENCE_VENUE.search(journal):
            entry_type = "book-chapter"
        elif aid or _is_preprint_venue(journal) or is_preprint_doi(doi) or re.search(r"\b(?:arxiv|chemrxiv|biorxiv|medrxiv|corr|preprint)\b", f"{journal} {t}", re.I):
            entry_type = "preprint"
        elif _CONFERENCE_VENUE.search(journal):
            entry_type = "conference-paper"
        elif re.match(r"^(?:Doctoral dissertation|Ph\.?D\.? thesis),\s+", journal, re.I):
            entry_type = "thesis-phd"
            journal = journal.split(",", 1)[1].strip()
        elif (
            (journal and (volume or pages))
            or re.search(
                r"\b(?:journal|transactions|nature|science|bulletin|review|letters|annals|pnas|jmlr|"
                r"proceedings of the national academy|chem|phys|soc|rev|lett|commun|sci|catal|angew|langmuir|"
                r"electroanal|electrochim|environ|energy|mater|nano|acs|rsc)\b",
                journal, re.I,
            )
        ):
            entry_type = "journal-article"
        elif publisher and not journal:
            entry_type = "book"
        else:
            entry_type = "other"

    extra = {"raw_ref_text": t}
    if reflist_n is not None:
        extra["reflist_n"] = str(reflist_n)
    if year_suffix:
        extra["year_suffix"] = year_suffix

    e = Entry(
        ref_id="",
        type=entry_type,
        title=title if inferred_chapter else (title or t),
        authors=authors,
        year=year or None,
        journal=journal,
        volume=volume,
        issue=issue,
        pages=pages,
        publisher=publisher,
        address=address,
        doi=doi,
        url=url,
        arxiv_id=aid,
        source_file=source_file,
        source_key=source_key or (f"n{reflist_n}" if reflist_n is not None else ""),
        extra=extra,
    )
    e.language = detect_language(t)
    return e


def resolve_citations(ms: Manuscript, lib: Library, canonical: Optional[Library] = None) -> None:
    """Fill Citation.resolved / unresolved using the library and the manuscript's own ref list."""
    items = ms.ref_list_items
    is_numeric_dominant = ms.marker_style in ("numeric-bracket", "superscript", "numeric-cjk", "numeric-ref", "latex-cite")
    dropped: List[Citation] = []
    for c in ms.citations:
        c.resolved, c.unresolved = [], []
        c.needs_review = []
        for k in c.keys:
            rid = None
            if k.startswith("n:"):
                n = int(k[2:])
                matching_items = [it for it in items if not it.get("unnumbered") and it["n"] == n]
                if len(matching_items) == 1:
                    rid = next((e.ref_id for e in lib.entries if e.extra.get("reflist_n") == str(n)), None)
                    rid = rid or _match_ref_text_to_library(matching_items[0]["text"], lib)
                    if not rid and canonical is not None:
                        rid = _match_ref_text_to_library(matching_items[0]["text"], canonical)
                    if not rid:
                        c.needs_review.append(f"list item [{n}] has no library match")
                        c.unresolved.append(k)
                        continue
                else:
                    if not items and 1 <= n <= len(lib.entries):
                        rid = lib.entries[n - 1].ref_id
                        c.needs_review.append(f"[{n}] resolved by library position (manuscript has no ref list)")
                    else:
                        c.unresolved.append(k)
                        continue
            elif k.startswith("ay:"):
                au, yr = k[3:].split("|", 1) if "|" in k[3:] else (k[3:], "")
                rid = _match_author_year(au, yr, lib)
                if not rid and canonical is not None:
                    rid = _match_author_year(au, yr, canonical)
                if not rid:
                    c.unresolved.append(k)
                    continue
            else:
                e = lib.by_key(k)
                rid = e.ref_id if e else _match_ref_text_to_library(k, lib)
                if not rid:
                    c.unresolved.append(k)
                    continue
            if rid and rid not in c.resolved:
                c.resolved.append(rid)

        if (c.style == "author-year-narrative" and not c.resolved and c.unresolved
                and not _is_strong_narrative(c.raw) and is_numeric_dominant):
            dropped.append(c)
            ms.warnings.append(f"ignored weak narrative candidate in numeric manuscript: {c.raw}")

    if dropped:
        drop_set = set(id(c) for c in dropped)
        ms.citations = [c for c in ms.citations if id(c) not in drop_set]
        for idx, c in enumerate(ms.citations, 1):
            c.cid = f"C{idx:03d}"


def _match_ref_text_to_library(text: str, lib: Library) -> Optional[str]:
    t = text.strip()
    if not t:
        return None
    nt = normalise_title(t)
    m = re.search(r"10\.\d{4,9}/[^\s\]\)]+", t)
    if m:
        doi = normalise_doi(m.group(0))
        for e in lib.entries:
            if normalise_doi(e.doi).lower() == doi.lower():
                return e.ref_id
        if not arxiv_id_from_text(doi):
            return None
    arxiv_id = arxiv_id_from_text(t)
    if arxiv_id:
        base_aid = base_arxiv_id(arxiv_id)
        for e in lib.entries:
            if e.type == "preprint" and (base_arxiv_id(e.arxiv_id) == base_aid or base_arxiv_id(arxiv_id_from_text(e.doi)) == base_aid):
                return e.ref_id
        return None
    publication = re.search(r"\[[JC](?:/OL)?\]", t)
    entries = [e for e in lib.entries if e.type != "preprint"] if publication else lib.entries
    candidates = []
    for e in entries:
        et = e.sort_title
        if not et:
            continue
        if et in nt or nt in et:
            score = len(min(et, nt, key=len)) / max(len(et), 1)
            if score >= 0.6:
                venue = normalise_title(e.journal)
                venue_match = bool(venue and venue in nt)
                year_match = bool(e.year and re.search(r"\b" + re.escape(e.year) + r"\b", t))
                candidates.append(((score, venue_match, year_match), e))
    if candidates:
        best_score = max(score for score, _ in candidates)
        best = [e for score, e in candidates if score == best_score]
        return best[0].ref_id if len(best) == 1 else None
    yr = re.search(r"(1[5-9]|20)\d{2}", t)
    if yr:
        matching_year = [e.ref_id for e in entries
                         if e.year == yr.group(0) and any(k in t.lower() for k in e.author_keys())]
        if len(matching_year) == 1:
            return matching_year[0]
    return None


def _match_author_year(au: str, yr: str, lib: Library) -> Optional[str]:
    yr_num = yr[:4] if yr else ""
    yr_suffix = yr[4:].lower() if len(yr) > 4 and yr[4:].isalpha() else ""
    tier1: List[Entry] = []  # first author exact / surname_equiv match
    tier2: List[Entry] = []  # any author exact / surname_equiv match
    tier3: List[Entry] = []  # substring fallback (only when both tokens have len >= 3)
    for e in lib.entries:
        if yr_num and e.year and str(e.year)[:4] != yr_num:
            continue
        if yr_suffix:
            e_suf = ((str(e.year)[4:] if e.year and len(str(e.year)) > 4 else "") or e.extra.get("year_suffix", "")).lower()
            if e_suf and e_suf != yr_suffix:
                continue
        if not au or au == "?":
            continue
        first_keys = author_keys(e.authors[:1]) if e.authors else []
        keys = e.author_keys()
        if au in first_keys or any(surname_equiv(au, k) for k in first_keys):
            tier1.append(e)
        elif au in keys or any(surname_equiv(au, k) for k in keys):
            tier2.append(e)
        elif (
            (has_cjk(k_hit := next((k for k in keys if has_cjk(k) and len(k) >= 2 and k in au), "")) and k_hit)
            or (len(au) >= 3 and any(len(k) >= 3 and (au in k or k in au) for k in keys))
        ):
            tier3.append(e)
    cands = tier1 or tier2 or tier3
    if len(cands) == 1:
        return cands[0].ref_id
    if len(cands) > 1 and yr_suffix:
        explicit = [
            e for e in cands
            if ((str(e.year)[4:] if e.year and len(str(e.year)) > 4 else "") or e.extra.get("year_suffix", "")).lower() == yr_suffix
        ]
        if len(explicit) == 1:
            return explicit[0].ref_id
        idx = ord(yr_suffix) - ord("a")
        ordered = sorted(cands, key=lambda e: (e.sort_title, e.ref_id))
        if 0 <= idx < len(ordered):
            return ordered[idx].ref_id
    return None


# --------------------------------------------------------------------------------------
# Rendering numbers / markers
# --------------------------------------------------------------------------------------
def format_numeric_marker(numbers: List[int], style: str = "bracket") -> str:
    """[1, 2, 3] → '[1-3]'; [1, 3] → '[1,3]' (GB/T) or '[1, 3]' (ieee)."""
    nums = sorted(set(numbers))
    if not nums:
        return ""
    ranges: List[Tuple[int, int]] = []
    s = p = nums[0]
    for n in nums[1:]:
        if n == p + 1:
            p = n
            continue
        ranges.append((s, p))
        s = p = n
    ranges.append((s, p))
    parts = []
    for a, b in ranges:
        if b - a >= 2:
            parts.append(f"{a}-{b}")
        elif b == a + 1:
            parts.append(f"{a},{b}")
        else:
            parts.append(str(a))
    sep = ", " if style == "ieee" else ","
    inner = sep.join(parts)
    return f"[{inner}]"


# --------------------------------------------------------------------------------------
# Output & document extraction helpers
# --------------------------------------------------------------------------------------
def diff_summary(before: str, after: str) -> dict:
    import difflib
    b_lines = before.splitlines()
    a_lines = after.splitlines()
    sm = difflib.SequenceMatcher(None, b_lines, a_lines)
    ops = []
    for tag, i1, i2, j1, j2 in sm.get_opcodes():
        if tag != "equal":
            ops.append({
                "op": tag,
                "before_lines": [i1 + 1, i2],
                "after_lines": [j1 + 1, j2],
                "before": "\n".join(b_lines[i1:i2]),
                "after": "\n".join(a_lines[j1:j2]),
            })
    return {"changed": before != after, "n_edits": len(ops), "edits": ops[:200]}


def read_text(path: str) -> str:
    with open(path, encoding="utf-8-sig", errors="replace") as f:
        return f.read()


_UNIT_BEFORE_SUP = re.compile(
    r"(?:\b(?:cm|mm|nm|um|µm|μm|m|s|ms|min|h|mol|mmol|L|mL|g|mg|kg|Hz|kHz|MHz|V|mV|A|mA|K|C|eV|kJ|J|W|mW|Pa|bar|atm|Ω|Ohm)|\d|[×=∙·(])$"
)

_PDF_AFFILIATION = re.compile(
    r"\b(?:university|universit[ée]|department|institute|institution|affiliations?|e-?mail|correspondence)\b|\w@\w",
    re.I,
)


def _pdf_superscript(span: dict, body_size: float, baseline: float) -> bool:
    flagged = bool(int(span.get("flags") or 0) & 1)
    raised = baseline and float(span.get("origin", [0, baseline])[1]) < baseline - body_size * 0.12
    size = float(span.get("size") or body_size)
    return bool(flagged or raised) and (size <= body_size * 0.92 or len(span.get("text", "").strip()) <= 12)


def _pymupdf_extract_page(page, page_idx: int) -> str:
    """Extract readable text from one PyMuPDF page, restoring numeric superscript citations as ^[n]
    while skipping chemical charges/unit exponents/author affiliations and publisher headers/footers."""
    d = page.get_text("dict")
    page_h = float(d.get("height") or 800.0)
    lines_out: List[str] = []
    seen_body_prose = page_idx > 0

    for blk in d.get("blocks", []):
        if blk.get("type") != 0:
            continue
        block_spans = [sp for line in blk.get("lines", []) for sp in line.get("spans", [])]
        block_text = " ".join(sp.get("text", "") for sp in block_spans)
        numeric_sup = sum(bool(int(sp.get("flags", 0)) & 1) and bool(re.fullmatch(r"[0-9,–− -]+", sp.get("text", "").strip())) for sp in block_spans)
        prose_words = len(re.findall(r"\b(?:the|of|with|for|that|we|is|are|this|in)\b", block_text, re.I))
        block_author_candidate = numeric_sup >= 3 and prose_words <= max(2, numeric_sup // 15)
        for ln in blk.get("lines", []):
            spans = ln.get("spans") or []
            if not spans:
                continue
            line_text = " ".join(sp.get("text", "") for sp in spans)
            line_prose = bool(re.search(r"\b(?:the|of|with|for|that|we|is|are|this|in|to|and)\b", line_text, re.I))
            y0 = float((ln.get("bbox") or [0, 0, 0, 0])[1])
            visible = [sp for sp in spans if (sp.get("text") or "").strip()]
            if not visible:
                continue
            sizes = [float(sp.get("size") or 0) for sp in visible]
            body_sz = max(sizes) if sizes else 10.0
            baseline = max(
                (float(sp.get("origin", [0, 0])[1]) for sp in visible if float(sp.get("size") or 0) >= body_sz * 0.95),
                default=0.0,
            )
            first = visible[0]
            affiliation = (
                page_idx == 0 and bool(_PDF_AFFILIATION.search(line_text))
                and bool(re.fullmatch(r"[\d,\s*†‡✉]+", first["text"].strip()))
                and _pdf_superscript(first, body_sz, baseline)
            )
            front_matter = (
                page_idx == 0 and not seen_body_prose and y0 < page_h * 0.45
                and any(_pdf_superscript(sp, body_sz, baseline) and re.fullmatch(r"[\d,\s]+", sp["text"])
                        for sp in visible)
            )
            protected = affiliation or ((block_author_candidate or front_matter) and not line_prose)
            # Reconstruct line coalescing consecutive superscript spans
            buf = ""
            sup_buf = ""

            def _flush_sup() -> None:
                nonlocal buf, sup_buf
                if not sup_buf:
                    return
                st = sup_buf.strip()
                norm_st = re.sub(r"[–—]", "-", st)
                is_pure_num_cite = bool(re.fullmatch(r"\d{1,3}(?:\s*[,，\-]\s*\d{1,3})*", norm_st))
                prev = buf.rstrip()
                # Exclude line starts, page-1 title/author affiliation zone, numbers/units/math, and signed exponents
                looks_like_unit = bool(_UNIT_BEFORE_SUP.search(prev)) or bool(re.search(r"(?:\d[dxyz]|\bO\([a-z])$", prev))
                if re.search(r"(?:CAID\s*\d|CASP\d+|v\.\d+(?:\.\d+)*)$", prev):
                    looks_like_unit = False
                if is_pure_num_cite and prev and not looks_like_unit and not protected:
                    compact = re.sub(r"\s+", "", norm_st)
                    buf += f"^[{compact}]"
                elif protected:
                    buf += sup_buf
                else:
                    buf += "^{" + sup_buf + "}"
                sup_buf = ""

            for sp in spans:
                txt = (sp.get("text") or "").translate(_LIGATURES)
                if "聽" in txt or "鈥" in txt:
                    try:
                        repaired = txt.encode("gbk").decode("utf-8")
                        if not any(ch in repaired for ch in ("聽", "鈥", "�")):
                            txt = repaired
                    except (UnicodeEncodeError, UnicodeDecodeError):
                        pass
                if not txt:
                    continue
                if _pdf_superscript(sp, body_sz, baseline) and txt.strip():
                    sup_buf += txt
                else:
                    _flush_sup()
                    buf += txt
            _flush_sup()
            line_clean = buf.rstrip()
            if not line_clean.strip():
                continue
            if _PDF_FOOTER_LINE.match(line_clean.strip()) and (y0 < page_h * 0.12 or y0 > page_h * 0.88):
                continue
            if not protected and (len(line_clean.strip()) >= 80 or re.match(r"^(?:Abstract|Introduction)\b", line_clean.strip(), re.I)):
                seen_body_prose = True
            if protected:
                lines_out.append("<!-- refmgr-protected -->")
            lines_out.append(line_clean)
            if protected:
                lines_out.append("<!-- /refmgr-protected -->")
    return "\n".join(lines_out)


def pdf_to_text(path: str) -> Tuple[str, str]:
    """Extract readable text from a PDF, preferring PyMuPDF (with superscript citation restoration), then pdftotext/pypdf."""
    try:
        import fitz  # type: ignore
        with fitz.open(path) as doc:
            pages = [f"--- Page {i + 1} ---\n{_pymupdf_extract_page(p, i)}" for i, p in enumerate(doc)]
            txt = "\n\n".join(pages).strip()
            if txt:
                return txt, "pymupdf"
    except Exception:
        pass
    pdftotext = shutil.which("pdftotext")
    if pdftotext:
        try:
            proc = subprocess.run([pdftotext, path, "-"], capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=30)
            if proc.returncode == 0 and proc.stdout.strip():
                return proc.stdout.translate(_LIGATURES), "pdftotext"
        except Exception:
            pass
    try:
        import pypdf  # type: ignore
        reader = pypdf.PdfReader(path)
        pages = [f"--- Page {i + 1} ---\n{(p.extract_text() or '').translate(_LIGATURES)}" for i, p in enumerate(reader.pages)]
        txt = "\n\n".join(pages).strip()
        if txt:
            return txt, "pypdf"
    except Exception:
        pass
    return "", "no PDF text extractor available (install pymupdf, poppler pdftotext, or pypdf)"


def docx_to_text(path: str) -> str:
    """Minimal docx → text (paragraphs, headings, tables) without python-docx.
    Headings are rendered as Markdown '# ' so the section parser can see them."""
    import zipfile
    from xml.etree import ElementTree as ET
    W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
    out: List[str] = []
    with zipfile.ZipFile(path) as z:
        names = z.namelist()
        xml = z.read("word/document.xml")
        root = ET.fromstring(xml)
        body = root.find(W + "body")
        styles = {}
        if "word/styles.xml" in names:
            sroot = ET.fromstring(z.read("word/styles.xml"))
            for st in sroot.iter(W + "style"):
                sid = st.get(W + "styleId") or ""
                name_el = st.find(W + "name")
                name = (name_el.get(W + "val") if name_el is not None else "") or ""
                m = re.match(r"(?:heading|标题)\s*(\d)", name, re.I)
                if m:
                    styles[sid] = int(m.group(1))
        for el in body:
            tag = el.tag.replace(W, "")
            if tag == "p":
                txt, sup = _para_text(el, W)
                if not txt.strip():
                    continue
                ppr = el.find(W + "pPr")
                lvl = 0
                if ppr is not None:
                    ps = ppr.find(W + "pStyle")
                    if ps is not None:
                        lvl = styles.get(ps.get(W + "val"), 0)
                        sid = (ps.get(W + "val") or "").lower()
                        if re.match(r"heading(\d)", sid):
                            lvl = int(re.match(r"heading(\d)", sid).group(1))
                out.append(("#" * lvl + " " + txt) if lvl else txt)
            elif tag == "tbl":
                tbl_rows: List[str] = []
                n_cols = 0
                for tr in el.iter(W + "tr"):
                    cells = []
                    for tc in tr.findall(W + "tc"):
                        cells.append(" ".join(_para_text(p, W)[0] for p in tc.findall(W + "p")).strip())
                    if cells:
                        n_cols = max(n_cols, len(cells))
                        tbl_rows.append("| " + " | ".join(cells) + " |")
                if tbl_rows:
                    sep = "| " + " | ".join("---" for _ in range(n_cols)) + " |"
                    out.append("\n".join([tbl_rows[0], sep, *tbl_rows[1:]]))
    return "\n\n".join(out)


def _para_text(p, W) -> Tuple[str, bool]:
    parts: List[str] = []
    has_sup = False
    for r in p.iter(W + "r"):
        rpr = r.find(W + "rPr")
        is_sup = False
        if rpr is not None:
            va = rpr.find(W + "vertAlign")
            if va is not None and va.get(W + "val") == "superscript":
                is_sup = True
        t = "".join((x.text or "") for x in r.findall(W + "t"))
        if is_sup and re.fullmatch(r"\s*\d+(?:[,，\-–]\s*\d+)*\s*", t or ""):
            has_sup = True
            parts.append(f"^[{t.strip()}]")
        else:
            parts.append(t)
    return "".join(parts), has_sup
