#!/usr/bin/env python3
"""polish_audit.py — deterministic, language-aware audit for academic polishing.

It NEVER rewrites text. It extracts *protected spans* (hedges, quantifiers,
numbers + units, citations, terminology) from a source text and compares them
with a revised text, reporting every span that was dropped, added or altered.

Usage:
  python polish_audit.py extract  --text FILE [--lang zh|en|auto] [--json OUT]
  python polish_audit.py compare  --source FILE --revised FILE [--lang auto]
                                    [--glossary glossary.json] [--json OUT]
                                    [--source-format md|tex|txt] [--verbatim-proof]

Exit code (compare): 0 = no blocking findings, 2 = at least one finding.
The JSON is the contract consumed by the edit ledger and by result.json.

Design notes
------------
* Everything is regex + rule based; no model calls, no network, stdlib only.
* "Protected" means the polishing Skill must not change these spans unless the
  task explicitly asks for it, and any change must be listed in the ledger.
* A finding is a *prompt for the editor*, not a verdict: a dropped hedge may be
  exactly what a "strengthen the claim" task requested. The ledger records it.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import unicodedata
from bisect import bisect_right
from collections import Counter, defaultdict
from difflib import SequenceMatcher
from pathlib import Path

from claim_alignment import aligned_occurrences
from numeric_notation import numeric_citations, scientific_occurrences

# --------------------------------------------------------------------------
# Language detection (coarse, good enough to choose rule tables)
# --------------------------------------------------------------------------

CJK_RE = re.compile(r"[\u4e00-\u9fff\u3400-\u4dbf]")


def detect_lang(text: str) -> str:
    cjk = len(CJK_RE.findall(text))
    latin = len(re.findall(r"[A-Za-z]", text))
    if cjk == 0 and latin == 0:
        return "unknown"
    if cjk > latin * 0.2:
        return "zh"
    return "en"


# --------------------------------------------------------------------------
# Strip markup so LaTeX / Markdown syntax is not mistaken for content
# --------------------------------------------------------------------------

TEX_CMD_ARG_RE = re.compile(
    r"(?P<command>\\(?:[Cc]ite\w*|(?:text|paren|auto|foot|smart|super|full|no)cite\w*|ref|eqref|label|pageref)\*?)"
    r"(?P<notes>(?:\s*\[[^\]]*\])*)\s*\{(?P<keys>[^}]*)\}"
)
TEX_CMD_RE = re.compile(r"\\[a-zA-Z@]+\*?(?:\[[^\]]*\])?")
TEX_DISPLAY_MATH = (
    r"\\begin\{(?P<math_env>(?:equation|align|alignat|gather|multline|flalign)\*?)\}"
    r".*?\\end\{(?P=math_env)\}|\$\$.*?\$\$|\\\(.*?\\\)|\\\[.*?\\\]"
)
TEX_MATH_RE = re.compile(TEX_DISPLAY_MATH + r"|(?<!\\)\$(?:\\.|[^\\$\n])*\$", re.S)
MD_MATH_RE = re.compile(
    TEX_DISPLAY_MATH + r"|(?<![\\$])\$(?![\s$])(?:\\.|[^\\$\n])*?(?<!\s)\$(?![\d$])",
    re.S,
)
MD_LINK_RE = re.compile(r"\[([^\]]*)\]\([^)]*\)")
MD_EMPH_RE = re.compile(r"(\*\*|__|\*|_)(.*?)\1")
MD_HEADING_RE = re.compile(r"^#{1,6}\s+", re.M)
HTML_TAG_RE = re.compile(r"</?[A-Za-z][A-Za-z0-9-]*(?:\s+[^<>]*?)?\s*/?>")
HTML_COMMENT_RE = re.compile(r"<!--.*?-->", re.S)
MD_CITE_RE = re.compile(r"\[\s*@([^\]]+)\]")


def strip_markup(text: str, fmt: str) -> tuple[str, list[dict]]:
    """Return (plain_text, citations) where citations keep their raw keys."""
    citations: list[dict] = []
    plain = text.replace("\r\n", "\n").replace("\r", "\n")
    if fmt == "tex":
        for m in TEX_CMD_ARG_RE.finditer(plain):
            kind = "citation" if "cite" in m["command"].lower() else "ref"
            for key in m["keys"].split(","):
                key = key.strip()
                if key:
                    citations.append({"kind": kind, "key": key, "raw": m.group(0)})
            plain = plain.replace(m.group(0), " ")
        plain = TEX_MATH_RE.sub(" ", plain)
        plain = TEX_CMD_RE.sub(" ", plain)
        plain = plain.replace("{", " ").replace("}", " ")
    elif fmt == "md":
        def _link(m):
            return m.group(1)
        plain = MD_LINK_RE.sub(_link, plain)
        plain = MD_HEADING_RE.sub("", plain)
        plain = MD_EMPH_RE.sub(r"\2", plain)
        # Markdown academic citations: [@key], [@key1; @key2], (Author 2020)
        for m in MD_CITE_RE.finditer(plain):
            for key in re.split(r"[;,]", m.group(1)):
                key = key.strip().lstrip("@")
                if key:
                    citations.append({"kind": "citation", "key": key, "raw": m.group(0)})
        plain = MD_CITE_RE.sub(" ", plain)
    plain = HTML_TAG_RE.sub(" ", plain)
    plain = unicodedata.normalize("NFC", plain)
    return plain, citations


# --------------------------------------------------------------------------
# Rule tables
# --------------------------------------------------------------------------

ZH_HEDGES = [
    "可能", "或许", "也许", "大概", "大约", "似乎", "似乎", "倾向于", "有望", "在一定程度上",
    "一定程度上", "部分地", "初步", "初步表明", "提示", "暗示", "提示着", "值得进一步", "有待",
    "尚需", "尚不明确", "尚不清楚", "需要进一步", "进一步研究", "推测", "猜测", "我们认为",
    "我们推测", "推测可能", "或可", "大致", "左右", "上下", " approximately", "近似", "近似于",
    "通常", "一般", "往往", "有时", "偶尔", "在某些情况下", "多数情况下", "多数", "少数",
    "主要", "部分", "显著", "明显", "略微", "稍微", "稍", "较", "更为", "更加", "相对",
    "基本", "几乎", "接近", "约", "约为", "近", "超过", "以上", "以下", "不到", "不足",
    "提示", "表明", "说明", "显示", "证实", "证明", "验证", "确认", "揭示", "支持",
]
ZH_ABSOLUTES = [
    "必然", "一定", "完全", "始终", "所有", "任何", "从不", "永不", "绝对", "毫无",
    "证明", "证实", "确证", "毋庸置疑", "必然", "总是", "一律", "统统", "全部", "毫无例外",
    "彻底", "根本", "永远",
]
ZH_CONNECTIVES = [
    "因此", "所以", "由于", "因为", "然而", "但是", "不过", "而", "并且", "而且", "同时",
    "此外", "另外", "另一方面", "相比之下", "与之相比", "进一步", "进而", "从而", "即", "也就是说",
    "例如", "比如", "包括", "总之", "综上所述", "总而言之", "首先", "其次", "最后", "然后",
]
ZH_FILLERS = [
    "值得注意的是", "需要指出的是", "众所周知", "毫无疑问", "具有重要意义", "具有重要的理论意义",
    "引起了广泛关注", "备受关注", "日益受到关注", "成为研究热点", "热点问题", "得到了广泛的应用",
    "广泛应用于", "极大地", "大大地", "有效地", "显著地", "深刻", "深入", "全面", "系统",
    "综上所述", "不言而喻", "显而易见", "在一定程度上",
]

EN_HEDGES = [
    "may", "might", "could", "can", "would", "should", "possibly", "probably", "likely", "unlikely",
    "perhaps", "arguably", "appears", "appear", "seems", "seem", "suggests", "suggest", "proposes",
    "proposed", "indicates", "indicate", "implies", "imply", "tends", "tend", "generally", "typically",
    "usually", "often", "sometimes", "occasionally", "rarely", "seldom", "partly", "partially",
    "mostly", "mainly", "largely", "to some extent", "to a certain extent", "in some cases",
    "in most cases", "approximately", "roughly", "about", "around", "nearly", "almost", "up to",
    "at least", "at most", "more than", "less than", "few", "some", "many", "several", "most",
    "preliminary", "preliminarily", "tentatively", "tentative", "we hypothesize", "we speculate",
    "it is possible", "it is likely", "remains unclear", "remains to be", "further studies",
    "further investigation", "warrants further", "merits further", "not fully understood",
    "not well understood", "poorly understood", "remains controversial", "remains debated", "significant", "significantly",
]
EN_ABSOLUTES = [
    "always", "never", "all", "every", "each", "none", "no", "impossible", "certainly", "definitely",
    "undoubtedly", "without doubt", "unquestionably", "inevitably", "proves", "prove", "proven",
    "confirms", "definitively", "completely", "entirely", "totally", "wholly",
]
EN_CONNECTIVES = [
    "however", "therefore", "thus", "hence", "consequently", "moreover", "furthermore", "in addition",
    "in contrast", "by contrast", "in comparison", "compared with", "compared to", "although",
    "though", "whereas", "while", "since", "because", "so", "such that", "thereby", "wherein",
    "nevertheless", "nonetheless", "instead", "for example", "for instance", "specifically",
    "in particular", "notably", "importantly", "in summary", "in conclusion", "overall", "first",
    "second", "third", "finally", "firstly", "secondly", "lastly",
]
EN_FILLERS = [
    "it is worth noting that", "it should be noted that", "it is important to note that",
    "notably", "importantly", "interestingly", "intriguingly", "it is well known that",
    "as is well known", "plays a crucial role", "plays an important role", "has attracted",
    "has garnered", "has received considerable attention", "has become a hot topic",
    "in recent years", "in the past decade", "over the past decade", "increasingly",
    "significantly", "dramatically", "greatly", "effectively", "efficiently", "robustly",
    "comprehensive", "systematic", "in-depth", "state-of-the-art", "novel", "paradigm",
    "delve into", "elucidate", "leverage", "utilize", "in order to", "due to the fact that",
    "a total of", "in terms of", "with respect to", "regarding",
]

# Numbers with optional unit / percent / range. Units are deliberately loose;
# the point is to catch 3.2 mg -> 3.2 g and 15% -> 15.
_SUPERSCRIPT_POWER = r"[⁺⁻]?[⁰¹²³⁴⁵⁶⁷⁸⁹]+"
_NUM = rf"[+−-]?(?:\d+(?:[.,]\d+)*|\.\d+)(?:\s*[×xX]\s*10(?:\^?[−+-]?\d+|{_SUPERSCRIPT_POWER})|\s*[eE][−+-]?\d+)?"
_UNIT_ALTS = [
    # mass / volume / concentration
    r"mg", r"kg", r"μg|µg|ug", r"ng", r"pg", r"mL|ml", r"μL|µl|ul", r"mM", r"[μµu]mol|mmol|nmol|pmol|fmol",
    # length / time / frequency / energy / power / electric / temperature / pressure
    r"nm", r"mm", r"cm", r"km", r"μm|µm|um", r"pm", r"ns", r"ms", r"μs|µs|us", r"min", r"hrs?",
    r"kHz", r"MHz", r"GHz", r"Hz", r"kJ", r"kcal", r"keV", r"MeV", r"eV", r"cal", r"J",
    r"mW", r"kW", r"kWh", r"W", r"mV", r"kV", r"V", r"mA", r"kPa", r"MPa", r"GPa", r"Pa", r"atm", r"bar",
    # statistics / experiment
    r"molecules", r"participants", r"replicates", r"patients", r"subjects", r"samples", r"trials", r"runs?", r"epochs?", r"atoms", r"ions", r"cells",
    r"[xX]-?fold", r"fold", r"r\.?p\.?m|rpm", r"fps", r"dpi", r"ppm", r"ppb",
    r"wt\.?%|vol\.?%|at\.?%|mol\.?%",
    r"million", r"billion", r"thousand",
    # CJK counters
    r"毫克|千克|微克|纳克|毫升|微升|克|升|倍|年|月|日|天|小时|分钟|秒|次|个|例|只|株|粒|份|项|组|种|类|张|台|万元|元|百万|亿|万|千",
    # single letters last so they don't shadow longer ones
    r"g", r"L|l", r"m", r"s", r"h", r"A", r"K", r"J", r"V", r"W", r"mol", r"bp", r"kb", r"Mb", r"Gb", r"aa", r"kDa", r"Da", r"°C|℃",
]
UNIT_RE = r"(?:%|‰|" + "|".join(_UNIT_ALTS) + r"|°)"
_RESISTANCE_UNIT = r"[kMGμµm]?Ω(?:[^\S\n]*/[^\S\n]*(?:□|sq(?:uare)?\.?))?"
_NUM_RANGE = rf"{_NUM}(?:[^\S\n]*(?:±|[–—~～至到-])[^\S\n]*{_NUM})?"
_COMPOUND_UNIT = rf"(?:{_RESISTANCE_UNIT}|{UNIT_RE}(?:[^\S\n]*/[^\S\n]*{UNIT_RE})?)"
NUM_UNIT_RE = re.compile(
    rf"(?<![A-Za-z0-9_.]){_NUM_RANGE}(?:[^\S\n]*{_COMPOUND_UNIT}(?![A-Za-z]))?",
    re.I,
)
_COMPARISON = r"(?:[<>]=?|[=≤≥≠])"
P_VALUE_RE = re.compile(rf"(?<![A-Za-z])[pP]\s*{_COMPARISON}\s*{_NUM}")
STAT_RE = re.compile(
    rf"(?<![A-Za-z0-9_])(?:r|r²|r2|OR|HR|RR|CI|SD|SE|SEM|AUC|n)"
    rf"\s*(?:{_COMPARISON}\s*)?{_NUM_RANGE}(?:[^\S\n]*{_COMPOUND_UNIT}(?![A-Za-z]))?",
    re.I,
)
_SMALL_COUNTS = (
    "zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen "
    "sixteen seventeen eighteen nineteen"
).split()
_TENS = "twenty thirty forty fifty sixty seventy eighty ninety".split()
_COUNT_VALUES = {word: value for value, word in enumerate(_SMALL_COUNTS)}
_COUNT_VALUES.update({word: value * 10 for value, word in enumerate(_TENS, 2)})
_ONES_PATTERN = "|".join(_SMALL_COUNTS[1:10])
_SHORT_COUNT = rf"(?:(?:{'|'.join(_TENS)})(?:[-\s]+(?:{_ONES_PATTERN}))?|(?:{'|'.join(_SMALL_COUNTS)}))"
_COUNT_PATTERN = rf"(?:(?:{_ONES_PATTERN})\s+hundred(?:\s+(?:and\s+)?{_SHORT_COUNT})?|{_SHORT_COUNT})"
_COUNT_NOUNS = r"(?:runs?|replicates?|samples?|participants?|patients?|trials?|epochs?)"
WORD_COUNT_RE = re.compile(rf"(?<![\w-])({_COUNT_PATTERN})\s+({_COUNT_NOUNS})\b", re.I)

# Citation-ish patterns for plain text (author-year), so they survive markup stripping
AUTHOR_YEAR_RE = re.compile(
    r"([A-Z][A-Za-z\-]+(?:\s+(?:et\s+al\.?|and|&)\s*[A-Z]?[A-Za-z\-]*)?,?\s*\(?(?:19|20)\d{2}[a-z]?(?:[,;]\s*(?:19|20)\d{2}[a-z]?)*\)?)"
)
ZH_AUTHOR_YEAR_RE = re.compile(r"([\u4e00-\u9fff]{2,4}(?:等|等人|和[\u4e00-\u9fff]{2,4})?,?\s*\(?(?:19|20)\d{2}[a-z]?\)?)")
# Foreign names inside Chinese prose: "Smith 等 (2019)" / "Smith 和 Lee 2020"
ZH_LATIN_AUTHOR_YEAR_RE = re.compile(
    r"([A-Z][A-Za-z\-]+(?:\s*(?:等|等人|和|与)\s*[A-Z]?[A-Za-z\-\u4e00-\u9fff]*)?,?\s*\(?(?:19|20)\d{2}[a-z]?\)?)"
)
BRACKET_NUM_RE = re.compile(r"\[\s*\d+(?:\s*[,，\-–−]\s*\d+)*\s*\]")

# Function words that carry scope / polarity; dropping them changes meaning
ZH_NEGATION = ["不", "未", "无", "非", "没有", "无法", "不能", "并非", "不是", "尚未", "并不", "从未"]
EN_NEGATION = ["not", "no", "never", "neither", "nor", "without", "cannot", "n't", "unable", "fails to"]

# Translationese markers (zh text that reads like English) — reported as style hints only
ZH_TRANSLATIONESE = [
    (r"对于[^，。；]{1,12}来说", "对于…来说：英文 'for X' 直译，可删或改'就X而言'"),
    (r"基于[^，。；]{1,12}的基础上", "'基于…的基础上'：两个介词叠用"),
    (r"进行了[^，。；]{0,8}(研究|分析|探讨|观察|调查)", "'进行了…研究'：名词化冗余，改'研究了/分析了'"),
    (r"使得[^，。；]{1,20}得以", "'使得…得以'：英文 enable 直译"),
    (r"起着[^，。；]{0,6}作用", "'起着…作用'：play a role 直译，可具体化"),
    (r"扮演着?[^，。；]{0,8}角色", "'扮演…角色'：play a role 直译"),
    (r"由于[^，。；]{1,20}的原因", "'由于…的原因'：冗余"),
    (r"[^，。；]{1,10}的一个重要的[^，。；]{1,6}", "'一个重要的…'：填充形容词"),
    (r"被动的?[^，。；]{0,6}", "被动式：中文学术写作少用'被'，改主动"),
    (r"作为[^，。；]{1,10}的[^，。；]{1,6}，", "句首'作为…的…'：英文分词直译"),
    (r"在[^，。；]{1,10}方面", "'在…方面'：可省，直接说"),
    (r"通过[^，。；]{1,16}的方式", "'通过…的方式'：冗余"),
    (r"具有[^，。；]{0,6}(重要)?意义", "'具有…意义'：空泛，具体化"),
    (r"对[^，。；]{1,12}进行了[^，。；]{1,6}", "'对…进行了…'：名词化，改动词直述"),
    (r"得到了?[^，。；]{0,6}(广泛|普遍|极大|大幅|深入)(的)?(应用|关注|提升|改善|发展|研究)", "'得到广泛的…'：空泛评价，改具体结果"),
    (r"综上所述|总而言之|由此可见", "套路化总结连接词：仅在确有总结时保留一次"),
    (r"随着[^，。；]{1,16}的发展", "'随着…的发展'：套话开头，可直接陈述背景"),
]
EN_TRANSLATIONESE_ZHSRC = [
    (r"\bthe\b\s+\w+\s+\bof\b\s+\w+\s+\bis\b", "中式'the X of Y is'：可改 'Y's X is' 或动词句"),
    (r"\bhas\s+a\s+(?:very\s+)?(?:important|significant|great)\s+", "'has a very important…'：中文'具有重要'直译"),
    (r"\bmore\s+and\s+more\b", "'more and more'：中文'越来越多'直译，改 increasingly"),
    (r"\bthe\b\s+\w+\s+\bproblem\b", "句尾'problem'：中文'问题'直译，常可删"),
    (r"\bplay\s+an?\s+(?:important|key|crucial|significant)\s+role\b", "'play a role'：中文'起作用'直译"),
    (r"\bin\s+order\s+to\b", "'in order to'：冗余，改 to"),
    (r"\bput\s+forward\b", "'put forward'：中文'提出'直译，改 proposed"),
    (r"\bresearch\s+on\b", "'research on'：改 'study of' 或动词"),
]

# Typographic rules (zh academic): ASCII punctuation inside CJK runs is a defect
ZH_ASCII_PUNCT = re.compile(r"[\u4e00-\u9fff][,;:!?](?=[\u4e00-\u9fff\s])")
ZH_MIXED_PUNCT = re.compile(r"[\u4e00-\u9fff]\.(?=\s|$|[\u4e00-\u9fff])")
EN_DOUBLE_SPACE = re.compile(r"[ \t]{2,}")
EN_SPACE_BEFORE_PUNCT = re.compile(r"\s+[,.;:!?](?=\s|$)")
SENT_SPLIT_RE = re.compile(r"(?<=[。！？!?])\s*|(?<=\.)\s+(?=[A-Z\u4e00-\u9fff])")


# --------------------------------------------------------------------------
# Extraction
# --------------------------------------------------------------------------

def _word_hits(text: str, words: list[str], lang: str) -> list[dict]:
    hits = []
    for w in words:
        if w == "n't":
            pat = re.compile(r"n['’]t(?![A-Za-z])", re.I)
        elif lang == "en":
            pat = re.compile(r"(?<![A-Za-z])" + re.escape(w) + r"(?![A-Za-z])", re.I)
        elif w == "不":
            pat = re.compile(r"不(?!仅|但|断)")
        else:
            pat = re.compile(re.escape(w))
        for m in pat.finditer(text):
            hits.append({"kind": "hedge", "text": m.group(0), "start": m.start(), "end": m.end()})
    # drop overlapping hits of the same category (e.g. 一定程度上 inside 在一定程度上)
    hits.sort(key=lambda h: (h["start"], -(h["end"] - h["start"])))
    kept = []
    for h in hits:
        if kept and h["start"] < kept[-1]["end"]:
            continue
        kept.append(h)
    return kept


def _hedge_hits(text: str) -> list[dict]:
    hedges = []
    for language, present, tables in (
        ("en", re.search("[A-Za-z]", text), (EN_HEDGES, EN_ABSOLUTES, EN_NEGATION)),
        ("zh", CJK_RE.search(text), (ZH_HEDGES, ZH_ABSOLUTES, ZH_NEGATION)),
    ):
        if present:
            for strength, words in zip(("hedge", "absolute", "negation"), tables):
                for h in _word_hits(text, words, language):
                    h["strength"] = strength
                    hedges.append(h)
    hedges.sort(key=lambda h: h["start"])
    return hedges


def _number_hits(text: str) -> list[dict]:
    numbers = []
    seen = set()
    for m in [*P_VALUE_RE.finditer(text), *STAT_RE.finditer(text), *NUM_UNIT_RE.finditer(text), *WORD_COUNT_RE.finditer(text)]:
        s = m.group(0).strip()
        key = (m.start(), s)
        if key in seen:
            continue
        seen.add(key)
        numbers.append({"kind": "number", "text": s, "start": m.start(), "end": m.end()})
    # keep non-overlapping, longest-first
    numbers.sort(key=lambda h: (h["start"], -(h["end"] - h["start"])))
    kept = []
    for n in numbers:
        if kept and n["start"] < kept[-1]["end"]:
            continue
        kept.append(n)
    return kept


def extract_spans(text: str, lang: str) -> dict:
    """Extract protected terms and counts from plain (markup-stripped) text."""
    sentences = [s.strip() for s in SENT_SPLIT_RE.split(text) if s and s.strip()]
    return {
        "lang": lang,
        "hedges": [{"text": h["text"], "strength": h["strength"]} for h in _hedge_hits(text)],
        "numbers": [n["text"] for n in _number_hits(text)],
        "sentences": sentences,
    }


def extract_terms(text: str, lang: str, top: int = 60) -> list[dict]:
    """Candidate terms: capitalised phrases (en), 2–6 char CJK n-grams that repeat (zh)."""
    if lang == "zh":
        cjk = re.findall(r"[\u4e00-\u9fff]{2,8}", text)
        grams = Counter()
        for run in cjk:
            for n in (2, 3, 4, 5, 6):
                for i in range(len(run) - n + 1):
                    grams[run[i:i + n]] += 1
        # keep grams that are not strict substrings of a more frequent longer gram with same count
        cands = {g: c for g, c in grams.items() if c >= 2}
        keep = {}
        for g, c in sorted(cands.items(), key=lambda kv: -len(kv[0])):
            if any(g != k and g in k and cands[k] >= c for k in keep):
                continue
            keep[g] = c
        terms = [{"term": g, "count": c} for g, c in sorted(keep.items(), key=lambda kv: -kv[1])[:top]]
        return terms
    words = re.findall(r"\b[A-Za-z][A-Za-z0-9]*(?:-[A-Za-z0-9]+)*\b", text)
    stop = {"The", "This", "These", "We", "Our", "In", "On", "However", "Therefore", "Fig", "Figure",
            "Figs", "Figures", "Table", "Tables", "Section", "Extended", "Data", "Supplementary",
            "Here", "To", "For", "And", "But", "Moreover", "Furthermore", "While", "Although", "Since", "After",
            "Before", "Then", "Thus", "Hence", "Results", "Methods", "Discussion", "Introduction", "Conclusion",
            "Abstract", "References", "Acknowledgements"}
    technical = Counter(word for word in words if sum(letter.isupper() for letter in word) >= 2)
    names = Counter(word for word in words if word not in stop and word.istitle() and len(word) > 2)
    terms = [{"term": t, "count": c, "type": "acronym"} for t, c in technical.most_common(top)]
    terms += [{"term": t, "count": c, "type": "name"} for t, c in names.most_common(top) if c > 1 and t not in technical]
    return terms[:top]


def citation_set(citations: list[dict]) -> dict[str, list[str]]:
    by_kind = defaultdict(list)
    for c in citations:
        by_kind[c["kind"]].append(c["key"])
    return {k: sorted(set(v)) for k, v in by_kind.items()}


def author_year_set(text: str, lang: str) -> set[str]:
    pat = AUTHOR_YEAR_RE if lang == "en" else ZH_AUTHOR_YEAR_RE
    found = {re.sub(r"\s+", " ", m.group(1)) for m in pat.finditer(text)}
    if lang == "zh":
        # Chinese papers cite foreign authors in Latin script too: Smith et al. (2019), Smith 等 (2019)
        found |= {re.sub(r"\s+", " ", m.group(1)) for m in AUTHOR_YEAR_RE.finditer(text)}
        found |= {re.sub(r"\s+", " ", m.group(1)) for m in ZH_LATIN_AUTHOR_YEAR_RE.finditer(text)}
    return found


def bracket_num_set(text: str) -> set[str]:
    return {_reference_value(m.group()) for m in BRACKET_NUM_RE.finditer(text)}


# --------------------------------------------------------------------------
# Compare
# --------------------------------------------------------------------------

def _norm(s: str) -> str:
    return unicodedata.normalize("NFKC", s).strip().lower()


def occurrence_diff(src: list[dict], rev: list[dict], label: str) -> dict:
    s = Counter(hit["value"] for hit in src)
    r = Counter(hit["value"] for hit in rev)
    return {"label": label, "source_count": len(src), "revised_count": len(rev),
            "dropped": sorted((s - r).elements()), "added": sorted((r - s).elements())}


def _reference_value(text: str) -> str:
    return re.sub(r"\s+", "", unicodedata.normalize("NFKC", text)).replace("–", "-").replace("−", "-")


def _number_value(text: str) -> str:
    # Normalize common typographic variants while retaining case-sensitive units.
    written = WORD_COUNT_RE.fullmatch(text)
    if written:
        total = 0
        for word in re.split(r"[-\s]+", written[1].lower()):
            total = total * 100 if word == "hundred" else total + _COUNT_VALUES.get(word, 0)
        return f"{total}{written[2].lower()}"
    text = re.sub(rf"10({_SUPERSCRIPT_POWER})(?!\d)",
                  lambda m: "10^" + unicodedata.normalize("NFKC", m[1]), text)
    text = re.sub(r"(?<![\w.])\.(?=\d)", "0.", text)
    return re.sub(r"\s+", "", text).replace("−", "-").replace("µ", "μ").replace("Ω", "Ω")


PROSE_TOKEN_RE = re.compile(r"[\u3400-\u9fff]|[^\W\d\u3400-\u9fff_]+")
PROTECTED_CHECKS = ("numbers", "citations", "author_year", "bracket_numbers", "formulas", "hedge_words",
                    "claim_cues", "cross_refs")
CUE_PATTERNS = {
    "positive_association": r"正(?:向)?(?:相关|关联)|\b(?:positive (?:association|correlation)|positively (?:associated|correlated)(?: with)?)\b",
    "negative_association": r"负(?:向)?(?:相关|关联)|\b(?:negative (?:association|correlation)|negatively (?:associated|correlated)(?: with)?)\b",
    "increase": r"上升|升高|增加|增长|提高|\b(?:increas(?:e[ds]?|ing)|rose|ris(?:e[sn]?|ing))\b",
    "decrease": r"下降|降低|减少|减小|\b(?:decreas(?:e[ds]?|ing)|fell|fall(?:s|en|ing)?)\b",
    "association": r"相关|关联|\b(?:associated with|association|correlat(?:ed|ion|es?))\b",
    "cause": r"导致|引起|造成|源自|\b(?:due to|caus(?:e[ds]?|ing)|leads? to|led to|results? in|resulted in)\b",
}
CUE_RE = re.compile("|".join(f"(?P<{kind}>{pattern})" for kind, pattern in CUE_PATTERNS.items()), re.I)
_PANEL_RANGE = r"[a-z](?:\s*[-–−]\s*[a-z])?"
_PANEL_GROUP = rf"{_PANEL_RANGE}(?:\s*[,，]\s*{_PANEL_RANGE})*"
CROSS_REF_RE = re.compile(
    r"(?P<kind>图|表|(?<![A-Za-z])(?:fig(?:ure)?|tab(?:le)?)\.?)\s*"
    rf"(?P<id>S?\d+(?:[.-]\d+)*(?:\s*\(\s*{_PANEL_GROUP}\s*\)|{_PANEL_GROUP})?)(?![a-z0-9])", re.I)


def _mask(text: str, spans: list[tuple[int, int]]) -> str:
    """Blank syntax/spans without shifting the offsets reported to the editor."""
    chars = list(text)
    for start, end in spans:
        chars[start:end] = ["\n" if c == "\n" else " " for c in text[start:end]]
    return "".join(chars)


def _protected_occurrences(raw: str, fmt: str, lang: str, *, pdf_extracted=False) -> tuple[dict, list]:
    hits = {check: [] for check in PROTECTED_CHECKS}

    def add(check: str, start: int, end: int, value: str, **extra) -> None:
        hits[check].append({"text": raw[start:end], "start": start, "end": end, "value": value, **extra})

    base = _mask(raw, [m.span() for m in HTML_COMMENT_RE.finditer(raw)])
    for item in scientific_occurrences(base, pdf_extracted=pdf_extracted):
        unit = re.match(rf"[^\S\n]*{_COMPOUND_UNIT}(?![A-Za-z])", base[item['end']:])
        end = item['end'] + unit.end() if unit else item['end']
        value = item['value'] + (_number_value(unit.group()) if unit else '')
        add("numbers", item["start"], end, value, normalization_rule=item["rule"])
    base = _mask(base, [(h["start"], h["end"]) for h in hits["numbers"]])
    if fmt != "tex":
        math_spans = [m.span() for m in MD_MATH_RE.finditer(base)] if fmt == "md" else []
        for (start, end), value, rule in numeric_citations(base, pdf_extracted=pdf_extracted):
            if any(start < right and left < end and (start, end) != (left, right)
                   for left, right in math_spans):
                continue
            if base[start] == "^" and start and not base[start - 1].isspace():
                continue
            add("citations", start, end, "numeric:" + value, normalization_rule=rule)
        base = _mask(base, [(h["start"], h["end"]) for h in hits["citations"]])
    if fmt in ("tex", "md"):
        math_pattern = TEX_MATH_RE if fmt == "tex" else MD_MATH_RE
        for m in math_pattern.finditer(base):
            add("formulas", *m.span(), m.group())
        base = _mask(base, [(h["start"], h["end"]) for h in hits["formulas"]])
    if fmt == "tex":
        for m in TEX_CMD_ARG_RE.finditer(base):
            notes = "".join("[" + " ".join(note.replace("~", " ").split()) + "]"
                            for note in re.findall(r"\[([^\]]*)\]", m["notes"]))
            for key in m["keys"].split(","):
                add("citations", *m.span(), f'{m["command"]}:{key.strip()}{notes}')
    elif fmt == "md":
        for m in MD_CITE_RE.finditer(base):
            for key in re.split(r"[,;]", m.group(1)):
                add("citations", *m.span(), key.strip().lstrip("@"))

    prose = _mask(base, [(h["start"], h["end"]) for h in hits["citations"]])
    syntax = [m.span() for m in HTML_TAG_RE.finditer(prose)]
    if fmt == "tex":
        syntax.extend(m.span() for m in TEX_CMD_RE.finditer(prose))
        syntax.extend(m.span() for m in re.finditer(r"\\(?=[%‰])", prose))
    elif fmt == "md":
        syntax.extend((m.end(1), m.end()) for m in MD_LINK_RE.finditer(prose))
    prose = _mask(prose, syntax)

    author_patterns = (AUTHOR_YEAR_RE,) if lang == "en" else (
        ZH_LATIN_AUTHOR_YEAR_RE, AUTHOR_YEAR_RE, ZH_AUTHOR_YEAR_RE,
    )
    for pattern in author_patterns:
        matches = list(pattern.finditer(prose))
        for m in matches:
            add("author_year", *m.span(), re.sub(r"\s+", "", m.group()))
        prose = _mask(prose, [m.span() for m in matches])
    bracket_matches = list(BRACKET_NUM_RE.finditer(prose))
    for m in bracket_matches:
        add("bracket_numbers", *m.span(), _reference_value(m.group()))
    prose = _mask(prose, [m.span() for m in bracket_matches])

    presentation_verbs = []
    for m in CROSS_REF_RE.finditer(prose):
        kind = "figure" if m["kind"] == "图" or m["kind"].lower().startswith("fig") else "table"
        identifier = _reference_value(m["id"]).replace("(", "").replace(")", "").lower()
        add("cross_refs", *m.span(), f"{kind}:{identifier}")
        start = max(0, m.start() - 32)
        verb = re.search(r"\b(appears?)\s+in\s+(?:the\s+)?$", prose[start:m.start()], re.I)
        if verb:
            presentation_verbs.append((start + verb.start(1), start + verb.end(1)))
    prose = _mask(prose, [(h["start"], h["end"]) for h in hits["cross_refs"]])
    for m in CUE_RE.finditer(prose):
        following = raw[m.end():m.end() + 85]
        if m.lastgroup == "decrease" and re.fullmatch(r"fall(?:s|en|ing)?", m.group(), re.I):
            if re.match(r"\s+(?:into\s+(?:\w+\s+){0,3}categor(?:y|ies)|in\s+(?:the\s+)?(?:year\s+)?\d{4}\b)", following, re.I):
                continue
        if m.lastgroup == "cause" and m.group().lower() == "results in":
            if re.match(r"\s+(?:the\s+)?(?:Extended Data\s+|Supplementary\s+)?(?:Fig(?:ure)?\.?|Table)\s*\d", following, re.I):
                continue
        add("claim_cues", *m.span(), m.lastgroup)
    for match in re.finditer(r"\b(?:noise|error) sources?\s+(from)\s+(?=\w)", prose, re.I):
        add("claim_cues", *match.span(1), "cause")
    for h in _number_hits(prose):
        add("numbers", h["start"], h["end"], _number_value(h["text"]))
    for h in _hedge_hits(_mask(prose, presentation_verbs)):
        if h["text"] == "All" and re.match(r"[-‑][A-Z][\w-]*\b", raw[h["end"]:]) and re.search(r"\b[A-Z][A-Za-z0-9]+\s+$", raw[:h["start"]]):
            continue
        add("hedge_words", h["start"], h["end"], _norm(h["text"]).replace("’", "'"), strength=h["strength"])

    for match in re.finditer(r"\b(?:true|single|double|triple)(?:\s+|[-‑])blind(?:ed)?\b", prose, re.I):
        add("claim_cues", *match.span(), "input_condition:" + re.sub(r"[\s‑-]+", "_", match.group().casefold()))
    for check in hits:
        hits[check].sort(key=lambda item: item["start"])

    anchors = list(PROSE_TOKEN_RE.finditer(_mask(prose, [
        (h["start"], h["end"]) for check in ("numbers", "hedge_words", "claim_cues") for h in hits[check]
    ])))
    return hits, anchors


def _anchor_gaps(anchors: list, shared_indices: list[int], text_length: int) -> tuple[list[int], list]:
    shared = [anchors[i] for i in shared_indices]
    starts = [m.end() for m in shared]
    ends = [m.start() for m in shared]
    return starts, list(zip([0, *starts], [*ends, text_length]))


def _local_changes(source: str, revised: str, source_fmt: str, revised_fmt: str, lang: str, *, pdf_extracted=False) -> tuple[list, dict, dict]:
    """Pair occurrences between shared prose anchors. Sentence punctuation can change."""
    src, source_anchors = _protected_occurrences(source, source_fmt, lang, pdf_extracted=pdf_extracted)
    if source == revised and source_fmt == revised_fmt:
        return [], src, src
    rev, revised_anchors = _protected_occurrences(revised, revised_fmt, lang, pdf_extracted=pdf_extracted)
    aligned = aligned_occurrences(source, revised, src, rev)
    matching = SequenceMatcher(None, [_norm(m.group()) for m in source_anchors],
                               [_norm(m.group()) for m in revised_anchors], autojunk=False)
    blocks = matching.get_matching_blocks()
    source_ends, source_gaps = _anchor_gaps(
        source_anchors, [i for a, _, size in blocks for i in range(a, a + size)], len(source),
    )
    revised_ends, revised_gaps = _anchor_gaps(
        revised_anchors, [i for _, b, size in blocks for i in range(b, b + size)], len(revised),
    )

    findings = []
    for check in PROTECTED_CHECKS:
        before, after = defaultdict(list), defaultdict(list)
        same_source, same_revised = aligned.get(check, (set(), set()))
        for span in src[check]:
            if span["start"] not in same_source:
                before[bisect_right(source_ends, span["start"])].append(span)
        for span in rev[check]:
            if span["start"] not in same_revised:
                after[bisect_right(revised_ends, span["start"])].append(span)
        for gap in sorted(before.keys() | after.keys()):
            left, right = before[gap], after[gap]
            local = SequenceMatcher(None, [h["value"] for h in left], [h["value"] for h in right], autojunk=False)
            for op, a, b, c, d in local.get_opcodes():
                if op == "equal":
                    continue
                dropped, added = left[a:b], right[c:d]
                source_range, revised_range = source_gaps[gap], revised_gaps[gap]
                findings.append({
                    "check": check, "dropped": [h["value"] for h in dropped], "added": [h["value"] for h in added],
                    "source_spans": dropped, "revised_spans": added,
                    "source_range": source_range, "revised_range": revised_range,
                    "source_context": source[max(0, source_range[0] - 36):source_range[1] + 36],
                    "revised_context": revised[max(0, revised_range[0] - 36):revised_range[1] + 36],
                })
    return findings, src, rev


def compare_strength(src: list[dict], rev: list[dict]) -> dict:
    cs = Counter(h["strength"] for h in src)
    cr = Counter(h["strength"] for h in rev)
    per_word_s = Counter(_norm(h["text"]) for h in src)
    per_word_r = Counter(_norm(h["text"]) for h in rev)
    return {
        "by_class": {k: {"source": cs.get(k, 0), "revised": cr.get(k, 0)} for k in ("hedge", "absolute", "negation")},
        "hedge_words_dropped": sorted(w for w in per_word_s if per_word_r[w] < per_word_s[w]),
        "hedge_words_added": sorted(w for w in per_word_r if per_word_r[w] > per_word_s[w]),
    }


def compare_counts(src: dict, rev: dict) -> dict:
    sl, rl = len(src["sentences"]), len(rev["sentences"])
    src_chars = sum(len(s) for s in src["sentences"])
    rev_chars = sum(len(s) for s in rev["sentences"])
    return {
        "sentences": {"source": sl, "revised": rl, "ratio": round(rl / sl, 3) if sl else None},
        "chars": {"source": src_chars, "revised": rev_chars, "ratio": round(rev_chars / src_chars, 3) if src_chars else None},
        "hedges_per_sentence": {"source": round(len(src["hedges"]) / sl, 3) if sl else None,
                                "revised": round(len(rev["hedges"]) / rl, 3) if rl else None},
    }


def _typography_prose(raw: str, fmt: str, plain: str) -> str:
    if fmt != "tex":
        return plain
    # Placeholders preserve the distinction between a raw space and a stripped command.
    text = HTML_COMMENT_RE.sub("\ufffc", raw)
    for pattern in (TEX_MATH_RE, TEX_CMD_ARG_RE, TEX_CMD_RE):
        text = pattern.sub("\ufffc", text)
    return re.sub(r"(?m)^[ \t]+", "", text)


def style_hints(text: str, lang: str, *, typography: str | None = None) -> list[dict]:
    hints = []
    typography = text if typography is None else typography
    if lang == "zh":
        for pat, msg in ZH_TRANSLATIONESE:
            for m in re.finditer(pat, text):
                hints.append({"type": "translationese", "match": m.group(0), "hint": msg})
        for m in ZH_ASCII_PUNCT.finditer(typography):
            hints.append({"type": "punct", "match": m.group(0), "hint": "中文句内使用了半角标点"})
        for m in ZH_MIXED_PUNCT.finditer(typography):
            hints.append({"type": "punct", "match": m.group(0), "hint": "中文句末使用了半角句点"})
    else:
        for pat, msg in EN_TRANSLATIONESE_ZHSRC:
            for m in re.finditer(pat, text, re.I):
                hints.append({"type": "translationese", "match": m.group(0), "hint": msg})
        for m in EN_SPACE_BEFORE_PUNCT.finditer(typography):
            hints.append({"type": "punct", "match": m.group(0), "hint": "标点前多余空格"})
        for m in EN_DOUBLE_SPACE.finditer(typography):
            hints.append({"type": "punct", "match": m.group(0), "hint": "连续空格"})
    # long sentence
    for s in SENT_SPLIT_RE.split(text):
        s = s.strip()
        if not s:
            continue
        size = len(CJK_RE.findall(s)) if lang == "zh" else len(s.split())
        if lang == "zh" and size > 60:
            hints.append({"type": "long_sentence", "match": s[:40] + "…", "hint": f"长句 {size} 汉字，考虑拆分"})
        if lang == "en" and size > 45:
            hints.append({"type": "long_sentence", "match": s[:60] + "…", "hint": f"长句 {size} 词，考虑拆分"})
    return hints


def glossary_check(text: str, glossary: dict, lang: str) -> list[dict]:
    """glossary: {"preferred": {"zh": "...", "en": "..."}, "variants": ["...", ...]} list."""
    def matches(term: str):
        pattern = re.escape(term)
        if not CJK_RE.search(term):
            pattern = rf"(?<![A-Za-z0-9_]){pattern}(?![A-Za-z0-9_])"
        return list(re.finditer(pattern, text, re.I))

    out = []
    for entry in glossary.get("terms", []):
        if entry.get("status") in {"candidate", "conflict"}:
            continue
        pref = entry.get("preferred", {})
        pstr = pref.get(lang) or pref.get("zh") or pref.get("en")
        if not pstr:
            continue
        accepted = [m.span() for term in pref.values() if term for m in matches(term)]
        variants = entry.get("variants", []) or []
        for v in variants:
            if not v or any(_norm(v) == _norm(term) for term in pref.values() if term):
                continue
            remaining = [m for m in matches(v) if not any(start <= m.start() and m.end() <= end
                                                        for start, end in accepted)]
            if remaining:
                out.append({"preferred": pstr, "variant_found": v, "count": len(remaining),
                            "positions": [m.start() for m in remaining]})
    return out


def _load_glossary(path: str | None) -> tuple[dict, list[str]]:
    if path is None:
        return {}, []
    try:
        glossary = json.loads(Path(path).read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return {}, ["Glossary file could not be read as JSON."]
    terms = glossary.get("terms", []) if isinstance(glossary, dict) else None
    if not isinstance(terms, list):
        return {}, ["Glossary must be an object with a terms array."]
    valid = []
    errors = []
    for index, term in enumerate(terms):
        preferred = term.get("preferred") if isinstance(term, dict) else None
        variants = term.get("variants", []) if isinstance(term, dict) else None
        if (isinstance(preferred, dict) and all(isinstance(value, str) for value in preferred.values())
                and isinstance(variants, list) and all(isinstance(value, str) for value in variants)
                and isinstance(term.get("status", ""), str)):
            valid.append(term)
        else:
            errors.append(f"Glossary terms[{index}] needs a preferred mapping and a variants array of strings.")
    return {**glossary, "terms": valid}, errors


def load_text(path: str, fmt: str) -> tuple[str, str, list[dict], str]:
    raw = Path(path).read_text(encoding="utf-8-sig")
    if fmt == "auto":
        fmt = "tex" if Path(path).suffix.lower() in (".tex", ".latex") else ("md" if Path(path).suffix.lower() in (".md", ".markdown") else "txt")
    plain, cites = strip_markup(HTML_COMMENT_RE.sub(" ", raw), fmt)
    return raw, plain, cites, fmt


def cmd_extract(a: argparse.Namespace) -> int:
    raw, plain, cites, fmt = load_text(a.text, a.source_format)
    lang = a.lang if a.lang != "auto" else detect_lang(plain)
    spans = extract_spans(plain, lang)
    hits, _ = _protected_occurrences(raw, fmt, lang, pdf_extracted=a.pdf_extracted)
    result = {
        "tool": "polish_audit/extract", "lang": lang,
        "hedges": [{"text": h["text"], "strength": h["strength"]} for h in hits["hedge_words"]],
        "numbers": [h["text"] for h in hits["numbers"]],
        "protected_occurrences": hits,
        "citations": citation_set(cites),
        "author_year": sorted(author_year_set(plain, lang)),
        "bracket_numbers": sorted(bracket_num_set(plain)),
        "candidate_terms": extract_terms(plain, lang),
        "style_hints": style_hints(plain, lang, typography=_typography_prose(raw, fmt, plain)),
        "counts": {"sentences": len(spans["sentences"]), "chars": len(plain)},
    }
    _emit(result, a.json)
    return 0


def _proof_text(raw: str) -> str:
    # Expand printed Latin ligatures only. Keep scientific superscripts and unit symbols intact.
    ligatures = str.maketrans({chr(i): unicodedata.normalize("NFKD", chr(i)) for i in range(0xFB00, 0xFB07)})
    text = " ".join(raw.translate(ligatures).split())
    return re.sub(r"(?<=-) (?=,)", "", text)


def cmd_compare(a: argparse.Namespace) -> int:
    source, sp, _, sf = load_text(a.source, a.source_format)
    revised, rp, _, rf = load_text(a.revised, a.revised_format or a.source_format)
    lang = a.lang if a.lang != "auto" else detect_lang(sp)
    src, rev = extract_spans(sp, lang), extract_spans(rp, lang)
    blocking, source_hits, revised_hits = _local_changes(source, revised, sf, rf, lang, pdf_extracted=a.pdf_extracted)
    if a.verbatim_proof:
        original, proof = _proof_text(source), _proof_text(revised)
        if original != proof:
            offset = next((i for i, (left, right) in enumerate(zip(original, proof)) if left != right),
                          min(len(original), len(proof)))
            context = slice(max(0, offset - 24), offset + 48)
            blocking.append({"check": "verbatim_proof", "normalized_offset": offset,
                             "source_context": original[context], "revised_context": proof[context]})
    glossary, glossary_errors = _load_glossary(a.glossary)

    report = {
        "tool": "polish_audit/compare", "lang": lang,
        "hedge_strength": compare_strength(source_hits["hedge_words"], revised_hits["hedge_words"]),
        **{key: occurrence_diff(source_hits[key], revised_hits[key], key)
           for key in PROTECTED_CHECKS if key != "hedge_words"},
        "counts": compare_counts(src, rev),
        "glossary_violations_revised": glossary_check(rp, glossary, lang),
        "glossary_violations_source": glossary_check(sp, glossary, lang),
        "glossary_errors": glossary_errors,
        "style_hints_source": style_hints(sp, lang, typography=_typography_prose(source, sf, sp)),
        "style_hints_revised": style_hints(rp, lang, typography=_typography_prose(revised, rf, rp)),
    }
    report["blocking"] = blocking
    report["verdict"] = "review" if blocking or glossary_errors else "clean"
    _emit(report, a.json)
    print(f"[polish_audit] lang={lang} verdict={report['verdict']} blocking={len(blocking)} "
          f"hedges {len(src['hedges'])}->{len(rev['hedges'])} numbers {len(src['numbers'])}->{len(rev['numbers'])}",
          file=sys.stderr)
    return 2 if blocking or glossary_errors else 0


def _emit(obj: dict, path: str | None) -> None:
    text = json.dumps(obj, ensure_ascii=False, indent=2)
    if path and path != "-":
        Path(path).write_text(text + "\n", encoding="utf-8")
    else:
        sys.stdout.reconfigure(encoding="utf-8")
        print(text)


def _stderr_reconfigure() -> None:
    # Windows consoles default to a legacy code page; force UTF-8 so CJK spans are readable.
    try:
        sys.stdout.reconfigure(encoding="utf-8")
        sys.stderr.reconfigure(encoding="utf-8")
    except (AttributeError, ValueError):
        pass


def main(argv: list[str] | None = None) -> int:
    _stderr_reconfigure()
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)
    e = sub.add_parser("extract", help="extract protected spans from one text")
    e.add_argument("--text", required=True)
    e.add_argument("--lang", default="auto", choices=["auto", "zh", "en"])
    e.add_argument("--source-format", default="auto", choices=["auto", "txt", "md", "tex"])
    e.add_argument("--json")
    e.add_argument("--pdf-extracted", action="store_true", help="recognize known flattened PDF notation")
    e.set_defaults(fn=cmd_extract)
    c = sub.add_parser("compare", help="compare source vs revised")
    c.add_argument("--source", required=True)
    c.add_argument("--revised", required=True)
    c.add_argument("--lang", default="auto", choices=["auto", "zh", "en"])
    c.add_argument("--source-format", default="auto", choices=["auto", "txt", "md", "tex"])
    c.add_argument("--revised-format", choices=["auto", "txt", "md", "tex"])
    c.add_argument("--glossary")
    c.add_argument("--json")
    c.add_argument("--pdf-extracted", action="store_true", help="recognize known flattened PDF notation")
    c.add_argument("--verbatim-proof", action="store_true",
                   help="compare the restored proof against an equal-scope authoritative text excerpt, including labels and punctuation")
    c.set_defaults(fn=cmd_compare)
    v = sub.add_parser("proof-ledger", help="check strict proof excerpts against physical pages/XML units and the editor's draft")
    v.add_argument("--pages", required=True, help="JSON array of ordered complete source units")
    v.add_argument("--draft", required=True, help="JSON array of editor's original excerpts")
    v.add_argument("--answer", required=True, help="JSON with revised strings and corresponding edits")
    v.add_argument("--json")
    a = p.parse_args(argv)
    if a.cmd == "proof-ledger":
        from proof_ledger import audit
        report = audit(a, _proof_text)
        _emit(report, a.json)
        return 0 if report["verdict"] == "clean" else 2
    return a.fn(a)


if __name__ == "__main__":
    sys.exit(main())
