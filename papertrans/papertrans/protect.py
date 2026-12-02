#!/usr/bin/env python3
"""
papertrans.protect — Mask verbatim-critical spans with opaque placeholders.

Masked categories (each placeholder is opaque so the translator cannot "translate" it):
  NUM   numbers with units / percent / ranges / signed values          e.g. 3.5 mg, −20 °C, 15–20%, p < 0.05
  CITE  bracket citations and author-year                                 e.g. [12], [3–5], (Smith et al., 2020)
  REF   cross-references to figures/tables/equations/sections             e.g. Fig. 3, Table 2, Eq. (4), §2.1
  MATH  inline math / symbols / subscripts                                e.g. x_i, T_c, 10^-3, a ∝ b
  TERM  glossary-locked terms (exact match, case-sensitive, longest-first) e.g. "graph neural network"

Placeholder format: ⟦K#0001⟧  — the translator is told to copy these tokens verbatim.
`restore()` puts the original span back after translation and records every placeholder used.

Public API:
  protect_text(text, glossary) -> (masked_text, marks)
  restore(masked_translation, marks) -> (restored_text, report)
"""
from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass, field, asdict
from typing import Any

PLACEHOLDER_RE = re.compile(r"⟦([A-Z]+)#(\d{4})⟧")
PLACEHOLDER_TMPL = "⟦{kind}#{idx:04d}⟧"

# ---------------------------------------------------------------------------------------------
# Patterns (ordered; first match wins for a given span)
# ---------------------------------------------------------------------------------------------
UNIT = (r"(?:mg|g|kg|μg|µg|ug|ng|pg|mol|mmol|μmol|km|m|cm|mm|μm|µm|um|nm|pm|L|mL|μL|µL|uL|"
        r"s|ms|μs|µs|us|ns|min|h|hr|hrs|d|day|days|wk|week|weeks|yr|year|years|dec|kDa|Da|eV|keV|MeV|GeV|J|kJ|MJ|kcal|cal|"
        r"W|mW|kW|kWh|Wh|V|mV|kV|mA|μA|µA|uA|A|Ω|Hz|kHz|MHz|GHz|THz|Pa|kPa|MPa|GPa|bar|atm|T|mT|K|°C|°F|N|dB|"
        r"rad|ppm|ppb|M|mM|μM|uM|nM|pM|%|‰|bit|kB|kb|MB|GB|TB|px|dpi|fps|FLOPs|TFLOPS|GFLOPS|BLEU)")
_ONE_UNIT = UNIT + r"(?:(?:\^\{?[−\-+]?\d+\}?|\s*[−\-]\s*\d+|[²³])(?![A-Za-z])|\b(?![A-Za-z]))"
_SLASH_UNIT = UNIT + r"\s*/\s*" + UNIT + r"(?:\s*/\s*" + UNIT + r")?(?:\^\{?[−\-]?\d+\}?|[²³])?\b(?![A-Za-z])"
# compound slash-units first (mg/mL, mol/L, m/s), then simple/exponent units (mg L−1, mA∙cm^{−2}), then glued units (5mg)
_UNIT_TAIL = (
    r"(?:\s?(?:" + _SLASH_UNIT +
    r"|" + _ONE_UNIT + r"(?:(?:\s*[·∙⋅]\s*|\s+)" + _ONE_UNIT + r"){0,2}"
    r"|\d+\s*/\s*(?:mL|L|kg|g|h|s)\b)"
    r"|(?<=[0-9])(?:mg|kg|ng|μg|µg|mL|kDa|°C|min|hrs|ppm|FLOPs|TFLOPS)\b)?"
)
_NUM_CORE = (
    r"(?:"
    r"\d+(?:[.·]\d+)?\s*[×x·]\s*10\s*(?:[−\-]?\s*\{?\d+\}?|\^\{?[−\-]?\d+\}?)"  # 1.0 × 10−3 / 1.0 · 10^{20}
    r"|10\s*(?:\^\{?[−\-+]?\d+\}?|[−\-]\d+)"                                  # 10^{-3} / 10^{20} / 10−3
    r"|[−\-+]?\d{1,3}(?:,\d{3})+(?:[.·]\d+)?"
    r"|[−\-+]?\d+(?:[.·]\d+)?(?:[eE][−\-+]?\d+)?"
    r")"
)
NUM_UNIT_RE = re.compile(
    r"(?<![A-Za-z0-9.\-−])" + _NUM_CORE +
    r"(?:\s*(?:[–\-~±]\s*[−\-+]?\d+(?:[.·]\d+)?))?" +     # ranges / ±
    _UNIT_TAIL +
    r"|(?:pH|pKa)\s*[=:]?\s*\d+(?:[.·]\d+)?",             # pH 7.4
    re.I)

PCT_RE = re.compile(r"(?<![A-Za-z0-9.])[−\-+]?\d+(?:[.·]\d+)?"
                    r"(?:(?:[ \t]*[–−\-~±][ \t]*|[ \t]+to[ \t]+)[−\-+]?\d+(?:[.·]\d+)?)?[ \t]*[%％‰]")
STAT_RE = re.compile(r"(?<![A-Za-z0-9])(?:[prR]|df|t|F|χ²|χ2|z|OR|HR|RR|CI|SE|SD)\s*(?:=|<|>|≤|≥)\s*[−\-+]?\d*\.?\d+(?:[eE][−\-+]?\d+)?")
CITE_BRACKET_RE = re.compile(r"\[\d+(?:\s*[,;–\-]\s*\d+)*[a-z]?\](?:\s*[;,]\s*\[\d+(?:\s*[–\-]\s*\d+)*[a-z]?\])*")
CITE_AUTHOR_YEAR_RE = re.compile(
    r"\(\s*[A-Z][^()]{1,80}?\d{4}[a-z]?(?:\s*[;,]\s*[A-Z]?[^()]{0,80}?\d{4}[a-z]?)*\s*\)")
CITE_NUM_SUP_RE = re.compile(
    r"(?<![·×=+−\-*/^\]])"
    r"(?:\^\s*\{\s*[1-9]\d*(?:\s*[,–-]\s*[1-9]\d*)+\s*\}"
    r"|(?<![\s(\d][A-Za-z])\^\s*\{\s*[1-9]\d*\s*\}"
    r"|(?<=[0-9][a-z])\^\s*\{\s*[1-9]\d*\s*\})"
)
XREF_RE = re.compile(
    r"\b(?:(?:Extended\s+Data\s+(?:Fig(?:ure)?s?|Tables?)|(?:Supplementary|SI)\s+(?:Fig(?:ure)?s?|Tables?|Notes?|Sections?|Datasets?|Movies?|Videos?)|Fig(?:ure)?s?|Tables?|Eqs?\.?|Equations?|Sections?|Sec\.|Scheme|Algorithms?|Alg\.|Appendix|App\.|Chapters?|Chap\.|Refs?\.|Eqns?\.|Dataset|Data\s+Availability)(?![A-Za-z])\s*\.?\s*"
    r"(?:S?\d+(?:\.\d+)*(?:\s*[–\-]\s*\d+)?[a-zA-Z]?(?:\s*[–\-–]\s*[A-Z])?(?:\s*,\s*[a-z](?![A-Za-z]))*"
    r"|\(\s*\d+(?:\.\d+)*\s*\)(?:\s*[–\-]\s*\(\s*\d+\s*\))?"
    r"|(?-i:[IVX]+|[A-Z])(?![A-Za-z]))"
    r"(?:\s*(?:[–\-–]|and|to|,)\s*(?:S?\d+(?:\.\d+)*[a-zA-Z]?|\(\s*\d+\s*\)))*"
    r"|(?:§|§§)\s*\d+(?:\.\d+)+(?:\s*(?:[–\-–]|and|to)\s*\d+(?:\.\d+)*)*)",
    re.I)
# Figure panels are subordinate to their figure number. Keep a panel group
# ("Figure 2, A to C", "Fig. 2A–C", "Fig. 2 (A–C)") inside one REF mark.
_FIGURE_LABEL = r"(?:\b(?:Extended\s+Data\s+|(?:Supplementary|SI)\s+)?Fig(?:ure)?s?\.?|扩展数据图|补充图|附图|图)"
_PANEL_LETTER = r"[A-Z](?![A-Za-z0-9])"
_PANEL_CONNECTOR = r"\s*(?:(?:[,，]\s*)?\b(?:and|to)\b|[–—−\-、，,和至与])\s*"
_PANEL_NEXT = rf"{_PANEL_CONNECTOR}(?!(?-i:a|I)\b[ \t]+[A-Za-z]){_PANEL_LETTER}"
_PANEL_TAIL = rf"(?:{_PANEL_NEXT})*"
_FIGURE_NUMBER = r"S?\d+(?:\.\d+)*(?:\s*[–—−\-]\s*\d+)?"
_FIGURE_PANELS = (
    rf"{_PANEL_LETTER}{_PANEL_TAIL}"
    rf"|\s*[（(]\s*{_PANEL_LETTER}{_PANEL_TAIL}\s*[）)]"
    rf"|\s*[,，]\s*{_PANEL_LETTER}(?:(?:{_PANEL_NEXT})+|(?=\s*[,，.;:。；:]|\s*$))"
)
_FIGURE_ITEM_RE = re.compile(rf"(?P<figure_number>{_FIGURE_NUMBER})(?P<panels>{_FIGURE_PANELS})?", re.I)
_FIGURE_ITEM_PATTERN = rf"{_FIGURE_NUMBER}(?:{_FIGURE_PANELS})?"
_FIGURE_XREF_RE = re.compile(
    rf"(?P<label>{_FIGURE_LABEL})(?![A-Za-z])\s*"
    rf"(?P<items>{_FIGURE_ITEM_PATTERN}(?:{_PANEL_CONNECTOR}{_FIGURE_ITEM_PATTERN})*)", re.I,
)
_PANEL_TOKEN_RE = re.compile(r"(?<![A-Za-z])[A-Z](?![A-Za-z0-9])", re.I)
_PANEL_RANGE_RE = re.compile(r"\s*(?:[–—−\-至]|to)\s*", re.I)
MATH_SYM = "∫≈≤≥≠±×÷∂∇∞√∝∈ℝℕℤ⇌∑∏→←↔⋅∘≅≡≪≫∼~αβγδεζηθικλμνξοπρστυφχψωΓΔΘΛΞΠΣΦΨΩ"
MATH_TOKEN_RE = re.compile(
    r"(?:"
    r"(?:𝒩|\\mathcal\{N\})(?:\s*=\s*\d+)?"
    r"|"
    r"(?<![A-Za-z0-9])(?!(?:a|an)\s+[∼~]\s*\d+[.·\d]*\s*(?:μas|µas|mm|cm|nm|kg|mg)\b)[A-Za-z](?:_[A-Za-z0-9]+|_\{[A-Za-z0-9,]+\})?\s*[=±<>≤≥≈∝∼]\s*"
    r"(?:[−\-+]?\d+(?:[.·]\d+)?(?:\^\{?[-−]?\d+\}?)?(?:[eE][−\-+]?\d+)?|[A-Za-z](?:_[A-Za-z0-9]+|_\{[A-Za-z0-9,]+\})?[A-Za-z0-9_]*|\()"  # H = 768, d_k = 64, x = 3 (not 0x = x)
    r"|(?<![A-Za-z])[A-Za-z](?:_[A-Za-z0-9]+|_\{[A-Za-z0-9,]+\}|\^\{?[-−]?\d+\}?)+"        # x_i, T_c, 0.044715x^{3}
    r"|[∑∏∫√∂∇∞±]\s*[\w{(]*"
    r"|[≤≥≠∝≅≡≪≫∼→←↔⇌]"
    r")")
MATH_SYM_RE = re.compile("[" + re.escape(MATH_SYM) + "]")


@dataclass
class Mark:
    idx: int
    kind: str
    original: str
    start: int
    end: int
    surface: str = ""
    term_id: str = ""
    canonical: str = ""


@dataclass
class ProtectResult:
    masked: str
    marks: list[Mark] = field(default_factory=list)
    counts: dict[str, int] = field(default_factory=dict)


# ---------------------------------------------------------------------------------------------
def term_pattern(term: str) -> str:
    """Regex source (no flags) matching `term` case-insensitively, singular or plural, with -/space variants."""
    toks = re.split(r"[\s\-]+", term.strip())
    if not toks or not toks[0]:
        return re.escape(term)
    last = toks[-1]
    low = last.lower()
    if len(last) >= 4 and low.endswith("ies"):
        last_pat = re.escape(last[:-3]) + "(?:y|ies)"
    elif len(last) >= 4 and low.endswith("is"):
        last_pat = re.escape(last[:-2]) + "(?:is|es)"
    elif low.endswith(("matrix", "index", "vertex")):
        last_pat = re.escape(last[:-2]) + "(?:ix|ex|ices)"
    elif low.endswith(("ss", "us", "as", "os", "ch", "sh", "x", "z")):
        last_pat = re.escape(last) + "(?:es)?"
    elif len(last) >= 4 and low.endswith("y") and last[-2].lower() not in "aeiou":
        last_pat = re.escape(last[:-1]) + "(?:y|ies)"
    elif last.isupper():
        last_pat = re.escape(last) if last.endswith("S") else re.escape(last) + "s?"
    elif len(last) >= 4 and low.endswith("s"):
        last_pat = re.escape(last[:-1]) + "s?"
    elif last[-1].isalpha():
        last_pat = re.escape(last) + "s?"
    else:
        last_pat = re.escape(last)
    parts = [re.escape(t) for t in toks[:-1]] + [last_pat]
    if len(parts) == 1:
        return parts[0]
    return parts[0] + "".join(r"[\s\-]+" + p for p in parts[1:])


def _is_valid_sup_cite(text: str, start: int) -> bool:
    if start and text[start-1].isdigit():
        # A numeric base normally starts a power; an explicit version followed by
        # a comma-separated superscript list identifies a distinct reference group.
        return bool(re.search(r"\b(?:v\.?|version\s+)\s*\d+(?:\.\d+)+$",text[:start],re.I)
                    and re.match(r"\^\s*\{\s*[1-9]\d*\s*,",text[start:]))
    left_long = text[max(0, start - 24):start].rstrip()
    if re.search(r"\b(?:Fig(?:ure)?s?|Tables?)\.?\s*S?\d+[a-z]$", left_long, re.I):
        return True
    left = text[max(0, start - 16):start].rstrip()
    if not left:
        return False
    if left.endswith(("·", "×", "=", "+", "-", "−", "*", "/", "^")):
        return False
    is_multi = bool(re.match(r"\^\s*\{\s*\d+\s*[,–-]", text[start:start + 24]))
    if not is_multi and re.search(r"(?:^|[\s(,+\-−*/=\d·∙⋅])(?:10|cm|mm|nm|μm|µm|km|dm|mL|mol|dec|hr|min|[A-Za-zα-ωΑ-Ω])$", left):
        return False
    return True


def extract_citations(text: str) -> list[str]:
    out = CITE_BRACKET_RE.findall(text) + CITE_AUTHOR_YEAR_RE.findall(text)
    for m in CITE_NUM_SUP_RE.finditer(text):
        if _is_valid_sup_cite(text, m.start()):
            out.append(m.group(0))
    return out


_ZH_REF_PREFIXES = (
    (re.compile(r"^(?:Extended\s+Data\s+Fig(?:ure)?s?\.?)\s*", re.I), "扩展数据图 "),
    (re.compile(r"^(?:Extended\s+Data\s+Tables?)\s*", re.I), "扩展数据表 "),
    (re.compile(r"^(?:(?:Supplementary|SI)\s+Fig(?:ure)?s?\.?)\s*", re.I), "补充图 "),
    (re.compile(r"^(?:(?:Supplementary|SI)\s+Tables?)\s*", re.I), "补充表 "),
    (re.compile(r"^(?:(?:Supplementary|SI)\s+(?:Notes?|Sections?))\s*", re.I), "补充章节 "),
    (re.compile(r"^(?:Fig(?:ure)?s?\.?)\s*", re.I), "图 "),
    (re.compile(r"^(?:Tables?)\s*", re.I), "表 "),
    (re.compile(r"^(?:Eq(?:uation|n)?s?\.?)\s*", re.I), "式 "),
    (re.compile(r"^(?:Appendix|App\.?)\s*", re.I), "附录 "),
    (re.compile(r"^(?:Algorithms?|Alg\.?)\s*", re.I), "算法 "),
    (re.compile(r"^(?:Schemes?)\s*", re.I), "方案 "),
)
_ZH_SEC_RE = re.compile(r"^(?:Sections?|Sec\.?|§§?)\s*(.+)$", re.I)
_ZH_CHAP_RE = re.compile(r"^(?:Chapters?|Chap\.?)\s*(.+)$", re.I)


def localize_ref(original: str, lang: str = "zh") -> str:
    """Translate cross-reference designators into natural target-language form while keeping numbers intact."""
    if lang != "zh":
        return original
    s = original.strip()

    def _connectors(body: str) -> str:
        body = re.sub(r"\s+and\s+", " 和 ", body, flags=re.I)
        body = re.sub(r"\s+to\s+", " 至 ", body, flags=re.I)
        return body.strip()

    m_sec = _ZH_SEC_RE.match(s)
    if m_sec:
        return f"第 {_connectors(m_sec.group(1))} 节"
    m_chap = _ZH_CHAP_RE.match(s)
    if m_chap:
        return f"第 {_connectors(m_chap.group(1))} 章"
    for pat, zh in _ZH_REF_PREFIXES:
        m = pat.match(s)
        if m:
            rest = s[m.end():]
            if _FIGURE_XREF_RE.fullmatch(s):
                # "Figure 2, A to C" is a group of panels, not a comma between figures.
                rest = re.sub(rf"(?<=\d)\s*[,，]\s*(?={_PANEL_LETTER}{_PANEL_NEXT})", "", rest, flags=re.I)
            rest = _connectors(rest)
            return f"{zh}{rest}" if rest else original
    return original


_CANON_XREF_RE = re.compile(
    r"(?:"
    r"(?P<kind_en>\b(?:Extended\s+Data\s+(?:Fig(?:ure)?s?|Tables?)|(?:Supplementary|SI)\s+(?:Fig(?:ure)?s?|Tables?)|Fig(?:ure)?s?|Tables?|Eq(?:uation|n)?s?|Sections?|Sec\.|Algorithms?|Alg\.|Appendix|App\.|Schemes?|Chapters?|Chap\.)(?![A-Za-z])\s*\.?)"
    r"\s*(?P<num_en>(?:(?:S?\d+(?:\.\d+)*[a-zA-Z]?|\(\s*\d+(?:\.\d+)*\s*\)|(?:[IVX]+|[A-Z])(?![A-Za-z]))(?:\s*(?:[–\-–]|and|to|,)\s*(?:S?\d+(?:\.\d+)*[a-zA-Z]?|\(\s*\d+(?:\.\d+)*\s*\)|[A-Z](?![A-Za-z])))*))"
    r"|(?P<sec_sym>§§?\s*(?P<num_sym>\d+(?:\.\d+)*(?:\s*(?:[–\-–]|and|to)\s*\d+(?:\.\d+)*)*))"
    r"|(?P<kind_zh>扩展数据图|扩展数据表|补充图|补充表|附图|附表|图|表|公式|方程|式|附录|算法|方案)\s*(?P<num_zh>(?:(?:S?\d+(?:\.\d+)*[a-zA-Z]?|\(\s*\d+(?:\.\d+)*\s*\)|(?:[IVX]+|[A-Z])(?![A-Za-z]))(?:\s*(?:[–\-–]|和|至|与|,|、)\s*(?:S?\d+(?:\.\d+)*[a-zA-Z]?|\(\s*\d+(?:\.\d+)*\s*\)|[A-Z](?![A-Za-z])))*))"
    r"|第\s*(?P<num_zh_sec>\d+(?:\.\d+)*(?:\s*(?:[–\-–]|和|至|与)\s*\d+(?:\.\d+)*)*)\s*(?P<unit_zh>节|章)"
    r")",
    re.I,
)


def _norm_xref_kind(label: str) -> str:
    low = re.sub(r"\s+", " ", label.strip().lower()).rstrip(".")
    if "extended data" in low or low.startswith("扩展数据"):
        return "ext_table" if ("table" in low or "表" in low) else "ext_fig"
    if low.startswith(("app", "附录")):
        return "app"
    if low.startswith(("supplementary", "si ")) or low.startswith(("补充", "附图", "附表")):
        return "sup_table" if ("table" in low or "表" in low) else "sup_fig"
    if low.startswith(("fig", "图")):
        return "fig"
    if low.startswith(("table", "表")):
        return "table"
    if low.startswith(("eq", "公式", "方程", "式")):
        return "eq"
    if low.startswith(("sec", "§", "节")):
        return "sec"
    if low.startswith(("alg", "算法")):
        return "alg"
    if low.startswith(("scheme", "方案")):
        return "scheme"
    if low.startswith(("chap", "章")):
        return "chap"
    return low


def _split_xref_nums(num_expr: str) -> list[str]:
    parts = re.split(r"\s*(?:\band\b|\bto\b|[和至与,、])\s*", num_expr.strip(), flags=re.I)
    out = []
    for p in parts:
        p = re.sub(r"[()\s]+", "", p).replace("–", "-").replace("—", "-").lower()
        if p:
            out.append(p)
    return out


def extract_canonical_xrefs(text: str) -> Counter:
    """Extract normalized (kind, identifier) pairs across English and Chinese cross-references."""
    counts: Counter = Counter()
    figures = {m.start(): m for m in _FIGURE_XREF_RE.finditer(text)}
    for figure in figures.values():
        kind = _norm_xref_kind(figure["label"])
        for item in _FIGURE_ITEM_RE.finditer(figure["items"]):
            number = re.sub(r"\s+", "", item["figure_number"]).lower()
            number = re.sub(r"[–—−]", "-", number)
            panels = item["panels"] or ""
            letters = list(_PANEL_TOKEN_RE.finditer(panels))
            if not letters:
                counts[(kind, number)] += 1
                continue
            prev = None
            for letter in letters:
                code = letter.group().lower()
                if prev and _PANEL_RANGE_RE.fullmatch(panels[prev.end():letter.start()]):
                    start, stop = ord(prev.group().lower()), ord(code)
                    counts.update((kind, f"{number}{chr(value)}")
                                  for value in range(start + (1 if start <= stop else -1), stop,
                                                     1 if start <= stop else -1))
                counts[(kind, number + code)] += 1
                prev = letter
    for m in _CANON_XREF_RE.finditer(text):
        if m.start() in figures:
            continue
        if m.group("kind_en"):
            kind = _norm_xref_kind(m.group("kind_en"))
            nums = _split_xref_nums(m.group("num_en"))
        elif m.group("sec_sym"):
            kind = "sec"
            nums = _split_xref_nums(m.group("num_sym"))
        elif m.group("kind_zh"):
            kind = _norm_xref_kind(m.group("kind_zh"))
            nums = _split_xref_nums(m.group("num_zh"))
        else:
            kind = "chap" if m.group("unit_zh") == "章" else "sec"
            nums = _split_xref_nums(m.group("num_zh_sec"))
        for n in nums:
            counts[(kind, n)] += 1
    return counts


def without_figure_references(text: str) -> str:
    """Drop identifiers that are already checked as complete figure references."""
    return _FIGURE_XREF_RE.sub(" ", text)


def _find_spans(text: str, glossary_terms: list[tuple[str, str]]) -> list[Mark]:
    spans: list[tuple[int, int, str, str, str, str]] = []  # (s, e, kind, original, term_id, canonical)
    # TERM first (longest first), since terms must not be partially masked by NUM etc.
    for term, tid in sorted(glossary_terms, key=lambda x: -len(x[0])):
        if not term or len(term) < 2 or not re.search(r"[A-Za-z]", term):
            continue
        # case-insensitive; optional plural 's' on the last word; hyphen/space variants between words
        words = term_pattern(term)
        for m in re.finditer(r"(?<![A-Za-z])" + r"(?:" + words + r")" + r"(?![A-Za-z])", text, re.I):
            spans.append((m.start(), m.end(), "TERM", m.group(0), tid, term))
    for m in CITE_BRACKET_RE.finditer(text):
        spans.append((m.start(), m.end(), "CITE", m.group(0), "", ""))
    for m in CITE_AUTHOR_YEAR_RE.finditer(text):
        spans.append((m.start(), m.end(), "CITE", m.group(0), "", ""))
    for m in CITE_NUM_SUP_RE.finditer(text):
        if _is_valid_sup_cite(text, m.start()):
            spans.append((m.start(), m.end(), "CITE", m.group(0), "", ""))
    figures = {m.start(): m for m in _FIGURE_XREF_RE.finditer(text)}
    for m in figures.values():
        spans.append((m.start(), m.end(), "REF", m.group(0), "", ""))
    for m in XREF_RE.finditer(text):
        if m.start() in figures:
            continue
        spans.append((m.start(), m.end(), "REF", m.group(0), "", ""))
    for m in STAT_RE.finditer(text):
        spans.append((m.start(), m.end(), "MATH", m.group(0), "", ""))
    probability = r"\bP\(\s*[\w.]+\s*(?:<=|>=|[≤≥<>])\s*[\w.−+-]+\s*\)"
    distribution = (r"\b[A-Za-z]\s*[∼~]\s*(?:N|Bernoulli|Binomial|Normal|Uniform|Poisson|Gamma|Beta)"
                    r"\((?:[^()]|\((?:[^()]|\([^()]*\))*\))*\)")
    for m in re.finditer(probability + "|" + distribution, text):
        spans.append((m.start(), m.end(), "MATH", m.group(0), "", ""))
    for m in NUM_UNIT_RE.finditer(text):
        s = m.group(0)
        if not re.search(r"\d", s):
            continue
        # bare small integers (no unit / decimal / range / percent) are left in the text so that
        # translations like "two encoders" / "三组" stay natural; the verifier still checks digit multisets.
        if re.fullmatch(r"[−\-+]?\d{1,4}", s.strip()) and not re.match(r"^(?:19|20)\d{2}$", s.strip()):
            continue
        # Skip accidental single-letter unit after a fraction slash or before a math operand (e.g. "1/2 h 1 + erf")
        m_single_u = re.match(r"^([−\-+]?\d+(?:[.·]\d+)?)\s+([A-Za-z])$", s.strip())
        if m_single_u and ((m.start() > 0 and text[m.start() - 1] == "/") or re.match(r"^\s*\d+\s*[+\-−*/=]", text[m.end():])):
            continue
        spans.append((m.start(), m.end(), "NUM", s, "", ""))
    for m in PCT_RE.finditer(text):
        spans.append((m.start(), m.end(), "NUM", m.group(0), "", ""))
    for m in _TIME_QUANTITY_RE.finditer(text):
        spans.append((m.start(), m.end(), "NUM", m.group(0), "", ""))
    for m in MATH_TOKEN_RE.finditer(text):
        spans.append((m.start(), m.end(), "MATH", m.group(0), "", ""))
    # resolve overlaps: keep longest; tie → earlier kind priority TERM>CITE>REF>NUM>MATH
    prio = {"TERM": 0, "CITE": 1, "REF": 2, "NUM": 3, "MATH": 4}
    spans.sort(key=lambda s: (-(s[1] - s[0]), prio[s[2]], s[0]))
    chosen: list[tuple] = []
    occupied: list[tuple[int, int]] = []
    for s in spans:
        if any(s[0] < e and s[1] > b for b, e in occupied):
            continue
        occupied.append((s[0], s[1]))
        chosen.append(s)
    chosen.sort(key=lambda s: s[0])
    return [Mark(idx=i + 1, kind=k, original=o, start=s, end=e, term_id=t, canonical=c)
            for i, (s, e, k, o, t, c) in enumerate(chosen)]


def protect_text(text: str, glossary_terms: list[tuple[str, str]] | None = None, idx_offset: int = 0,
                 kinds: tuple[str, ...] = ("TERM", "CITE", "REF", "NUM", "MATH")) -> ProtectResult:
    """Mask spans. `glossary_terms` = [(surface_form, term_id), ...]. `idx_offset` lets caller keep
    placeholder IDs unique across a whole batch."""
    glossary_terms = glossary_terms or []
    marks = _find_spans(text, glossary_terms)
    kinds_set = set(kinds)
    out, last, counter = [], 0, idx_offset
    kept: list[Mark] = []
    for mk in marks:
        if mk.kind not in kinds_set:
            continue
        counter += 1
        mk.idx = counter
        mk.surface = PLACEHOLDER_TMPL.format(kind=mk.kind, idx=mk.idx)
        out.append(text[last:mk.start])
        out.append(mk.surface)
        last = mk.end
        kept.append(mk)
    out.append(text[last:])
    counts: dict[str, int] = {}
    for mk in kept:
        counts[mk.kind] = counts.get(mk.kind, 0) + 1
    return ProtectResult(masked="".join(out), marks=kept, counts=counts)


def restore(masked_translation: str, marks: list[Mark], keep_term_placeholders: bool = False) -> tuple[str, dict[str, Any]]:
    """Put original spans back into a translation. Report placeholders that were altered/dropped/duplicated."""
    by_surface = {mk.surface: mk for mk in marks}
    report: dict[str, Any] = {
        "expected": len(marks),
        "found": 0, "missing": [], "unexpected": [], "duplicated": [],
        "kind_check": {},  # kind -> [found, expected]
    }
    found_counts: dict[str, int] = {}
    for mk in marks:
        c = masked_translation.count(mk.surface)
        if c == 1:
            report["found"] += 1
            found_counts[mk.kind] = found_counts.get(mk.kind, 0) + 1
        elif c == 0:
            report["missing"].append({"ph": mk.surface, "kind": mk.kind, "original": mk.original})
        else:
            report["duplicated"].append({"ph": mk.surface, "count": c, "kind": mk.kind, "original": mk.original})
            report["found"] += 1
            found_counts[mk.kind] = found_counts.get(mk.kind, 0) + 1
    for m in PLACEHOLDER_RE.finditer(masked_translation):
        if m.group(0) not in by_surface:
            report["unexpected"].append(m.group(0))
    expected_by_kind: dict[str, int] = {}
    for mk in marks:
        expected_by_kind[mk.kind] = expected_by_kind.get(mk.kind, 0) + 1
    report["kind_check"] = {k: {"found": found_counts.get(k, 0), "expected": v} for k, v in expected_by_kind.items()}

    def sub(m: re.Match) -> str:
        mk = by_surface.get(m.group(0))
        if mk is None:
            return m.group(0)
        if mk.kind == "TERM" and keep_term_placeholders:
            return mk.surface
        return mk.original

    restored = PLACEHOLDER_RE.sub(sub, masked_translation)
    report["ok"] = not report["missing"] and not report["unexpected"] and not report["duplicated"]
    return restored, report


def marks_to_json(marks: list[Mark]) -> list[dict[str, Any]]:
    return [asdict(m) for m in marks]


def marks_from_json(items: list[dict[str, Any]]) -> list[Mark]:
    return [Mark(**{k: v for k, v in it.items() if k in Mark.__dataclass_fields__}) for it in items]


_MONTH_NAMES = "January February March April May June July August September October November December".split()
_DATE_RE = re.compile(r"\b(" + "|".join(_MONTH_NAMES) + r")\s+(\d{1,2}),?\s+(\d{4})\b")
_TIME_UNITS = {"day": "天", "days": "天", "week": "周", "weeks": "周", "year": "年", "years": "年",
               "hour": "小时", "hours": "小时", "minute": "分钟", "minutes": "分钟"}
_TIME_UNIT_PATTERN = "|".join(_TIME_UNITS)
_TIME_QUANTITY_RE = re.compile(r"(?<![A-Za-z0-9.\-−])(?P<value>\d+(?:\.\d+)?)"
                               rf"[ \t]*(?:[-–‐][ \t]*)?(?P<unit>{_TIME_UNIT_PATTERN})\b")
_ZH_TIME_BOUNDARY = r"(?=$|[^\w]|[之以内外前后间的时中至到约左右])"

def normalize_quantities(text: str) -> str:
    """Canonicalize dates and time units without changing numeric values."""
    return localize_quantity(text, "zh").replace("·", ".").replace("％", "%")

def localize_quantity(text: str, lang: str) -> str:
    if lang != "zh":
        return text
    text = _DATE_RE.sub(lambda m: f"{m[3]}年{_MONTH_NAMES.index(m[1])+1}月{int(m[2])}日", text)
    text = _TIME_QUANTITY_RE.sub(lambda m: m["value"] + _TIME_UNITS[m["unit"]], text)
    return PCT_RE.sub(lambda m: re.sub(r"\s+to\s+", " 至 ", m[0]), text)


def duplicated_quantity_suffix(original: str, rendered: str, suffix: str, lang: str) -> str:
    """Get a redundant suffix immediately after a complete protected percentage or time quantity."""
    if rendered.endswith(("%", "％")):
        pattern = r"[ ]*[%％]+"
    elif rendered.endswith("‰"):
        pattern = r"[ ]*‰+"
    else:
        match = _TIME_QUANTITY_RE.search(original)
        if not match or match.end() != len(original):
            return ""
        unit = _TIME_UNITS[match["unit"]] if lang == "zh" else match["unit"]
        # Limit Chinese matches to unit boundaries: e.g. keep 天 in 天气.
        boundary = _ZH_TIME_BOUNDARY if lang == "zh" else r"\b"
        pattern = r"[ ]*" + re.escape(unit) + boundary
    duplicated = re.match(pattern, suffix)
    return duplicated[0] if duplicated else ""
