"""Task requirements and evidence-backed review for editable writing deliverables."""

import hashlib
import json
import os
import re

import evidence as E
import introlib as L

# Explicit local version/measurement clauses where a trailing work marker is
# read as evidence. Scientific implications still require review of the passage.
LOCAL_EVIDENCE = re.compile(
    r"\b(?:used|run|evaluated)\s+(?:here|in this (?:study|work|paper))\s+"
    r"(?:in|with|using|on)\b[^.;!?]{0,100}\b(?:release|version|checkpoint)\b"
    r"|\b(?:measured|observed)\s+(?:here|in this (?:study|work|paper))\b"
    r"|本文[^，。；]{0,14}(?:采用|使用)[^，。；]{0,26}(?:版本|检查点)", re.I)


def local_evidence_at_marker(text, marker_start=None):
    """Return whether the marker attaches to an explicit local-work claim."""
    before = text[:marker_start] if marker_start is not None else text
    scope = LOCAL_EVIDENCE.search(before)
    if not scope:
        return False
    return not re.search(
        r"[;,；，]|\b(?:and|while|whereas|but|using|following|according to|based on|as described by)\b"
        r"|依据|参照", before[scope.end():], re.I)


def requirements(case, task_md):
    sources = [("case.json", case.get("task") or ""), ("task.md", task_md)]
    text = "\n\n".join("%s\n%s" % item for item in sources if item[1].strip())
    ranges = []
    for origin, content in sources + [("length_limit", str(case.get("length_limit") or ""))]:
        for match in re.finditer(
                r"(\d[\d,]*)\s*[-–—~～至到]\s*(\d[\d,]*)\s*"
                r"(?:个\s*)?(words?|(?:英文|英语)?(?:单词|词)|字|characters?)", content, re.I):
            low, high = (int(match[i].replace(",", "")) for i in (1, 2))
            unit = "characters" if match[3].lower() in ("字", "character", "characters") else "words"
            ranges.append({"min": low, "max": high, "unit": unit, "source": origin})
        if not re.search(r"[-–—~～至到]", content):
            match = re.search(r"(?:at least|不少于|至少)\s*(\d+)\s*(words?|词|字)", content, re.I)
            if match:
                ranges.append({"min": int(match[1]), "max": None,
                               "unit": "characters" if match[2] == "字" else "words", "source": origin})
    conflicts = []
    for unit in {row["unit"] for row in ranges}:
        minimum = max(row["min"] for row in ranges if row["unit"] == unit)
        maximum = min((row["max"] for row in ranges if row["unit"] == unit and row["max"] is not None), default=None)
        if maximum is not None and minimum > maximum:
            conflicts.append("任务材料中的%s篇幅要求冲突。" % unit)
    for field, infer in (("target_lang", L.infer_lang_from_task),):
        explicit = case.get(field)
        inferred = infer(task_md)
        if explicit and inferred and not str(explicit).lower().startswith(inferred):
            conflicts.append("case.json 与 task.md 的语言要求冲突。")
    explicit_style = L.normalize_citation_style(case.get("citation_style") or "")
    task_style = L.infer_style_from_text(task_md)
    if explicit_style[0] and task_style[0] and explicit_style[0] != task_style[0]:
        conflicts.append("case.json 与 task.md 的引用格式要求冲突。")
    parts = None
    only = re.search(r"(?:only\s+(?:revise|rewrite|edit|draft|write)\s+(?:the\s+)?|仅(?:修改|改写|撰写)|只(?:修改|改写|写))"
                     r"(related\s+work|research\s+gap|background|contributions?|相关工作|研究空白|研究背景|贡献)", text, re.I)
    if only:
        label = only[1].lower()
        parts = next([part] for part, labels in {
            "related_work": ("related work", "相关工作"), "gap": ("research gap", "研究空白"),
            "background": ("background", "研究背景"), "contributions": ("contribution", "贡献")
        }.items() if any(label.startswith(value) for value in labels))
    preserve = bool(re.search(r"preserve[^.\n]{0,60}(?:citation|number)|保留[^。\n]{0,25}(?:引用|编号)", text, re.I))
    paragraph_request = re.compile(
        r"(?:related\s+work|相关工作)\s*[,，:：]?\s*(?:各(?:写|用)?|仅(?:写|用)?|只(?:写|用)?|写成|写|用)?\s*(?:一|1)\s*段"
        r"(?=\s*(?:[,，。.;；]|$))|\brelated\s+work\s+in\s+(?:exactly\s+one|a\s+single|one)\s+paragraph"
        r"(?=\s*(?:[,.;]|$))", re.I)
    single_related = any(paragraph_request.search(sentence) and
                         not re.search(r"不要|不(?:要|应|得|必|要求)|无需|禁止|\b(?:not|never|avoid)\b", sentence, re.I)
                         for sentence in re.split(r"[。！？.!?；;\n]", text))
    return {"text": text, "sources": [name for name, value in sources if value.strip()],
            "length": ranges, "conflicts": conflicts, "parts": parts, "preserve_numbering": preserve,
            "single_related_work_paragraph": single_related}


def validate_length(draft, limits):
    body = "\n\n".join(paragraph["text"] for paragraph in draft["paragraphs"])
    # Multiple references inside one citation marker share a text span.
    citation_spans = {(cite["start"], cite["end"]) for cite in L.parse_citations(body)}
    for start, end in sorted(citation_spans, reverse=True):
        body = body[:start] + body[end:]
    # Formula contents are one word unit, independently of LaTeX syntax.
    body = re.sub(r"\$\$[\s\S]*?\$\$|(?<!\\)\$(?:\\.|[^$])*?\$|\\\([\s\S]*?\\\)|\\\[[\s\S]*?\\\]", " formula ", body)
    body = L.strip_md(body)
    # A decimal quantity is one token; keep its printed point for character counts.
    word_body = re.sub(r"(?<=\d)\.(?=\d)", "", body)
    counts = {"words": len(re.findall(r"\b[\w]+(?:[-’'][\w]+)*\b", word_body)),
              "characters": len(re.sub(r"\s", "", L.strip_md(body)))}
    failures = [row for row in limits if counts[row["unit"]] < row["min"] or
                (row["max"] is not None and counts[row["unit"]] > row["max"])]
    return counts, failures


def review_template(ctx):
    paragraphs = []
    for p in ctx["draft"]["paragraphs"]:
        row = {"part": p["part"], "index": p["index"],
               "text_sha256": L.sha256_text(p["text"]), "verdict": "pending",
               "rationale": "", "sources": [],
               # one entry per factual assertion; a locator that resolves is not
               # the same as a claim the source actually supports
               "facts": [{"claim": "", "dimension": "", "source": {
                   "locator_type": "section", "locator": "", "excerpt": "",
                   "source_file": ctx["manuscript"].get("path") or ""}}]}
        if fact_dimensions(p["text"]):
            row["facts_detected"] = fact_dimensions(p["text"])
        if p["part"] == "related_work":
            row["comparison"] = {"question": "", "dimension": "", "works": [],
                                 "difference": "", "condition": "", "context_reason": ""}
        paragraphs.append(row)
    return {"draft_sha256": L.sha256_text(ctx["draft"]["text"]), "reviewer": "",
            "review_focus": [
                "逐路线核对条件所约束的结论，区分测量或推断的假设与额外一致性检验的条件。",
                "对附件转述核对谁提出了什么，保留推测或质疑的强度，并定位到正文讨论处。",
                "逐句核对作品身份与数值条件。本文版本和读数定位主稿；前作预测、架构与优先权另核原作或转述。",
            ],
            "paragraphs": paragraphs,
            "coverage_checks": [], "direct_comparisons": [],
            "gap_assessments": [{"gap_id": g.get("gap_id"), "scope": "", "missing_evidence": "",
                                 "actual_test": "", "coverage": "unresolved", "rationale": "",
                                 "sources": [], "needed_conditions": [], "tested_conditions": [],
                                 "remaining_limits": "", "revised_claim": ""}
                                for g in ctx["ledgers"]["gaps"].get("gaps", [])],
            "coverage_decisions": [{"ref_id": row["ref_id"], "decision": "pending", "reason": ""}
                                   for row in coverage_candidates(ctx)]}


def source_is_primary(ctx, source):
    return os.path.normcase(os.path.abspath(source)) == os.path.normcase(os.path.abspath(ctx["manuscript"].get("path") or ""))


def source_document(ctx, source):
    if not source or source_is_primary(ctx, source):
        return ctx["manuscript"]
    key = os.path.normcase(os.path.abspath(source))
    return next((doc for doc in ctx["manuscript"].get("other_documents", [])
                 if doc.get("material_role") in ("supplement", "correction") and
                 os.path.normcase(os.path.abspath(doc.get("path") or "")) == key), None)


def source_excerpt(ctx, item):
    """Verify source identity and locator before trusting a review's quoted excerpt."""
    excerpt = item.get("excerpt") or ""
    if not excerpt.strip():
        return False
    ref = item.get("ref_id")
    kind = item.get("locator_type") or "section"
    if ref and not item.get("locator"):
        entry = next((e for e in ctx["library"]["entries"] if e["ref_id"] == ref), {})
        return any(E.quote_key(excerpt) in E.quote_key(entry.get(field) or "")
                   for field in ("abstract", "note", "notes") if entry.get(field))
    source = item.get("source_file") or ""
    ms = source_document(ctx, source)
    if ms is None:
        return False
    if ms.get("material_role") == "correction" and not item.get("applies_to"):
        return False
    locator = item.get("locator") or ""
    if not locator:
        return False
    location = E.excerpt_location(ms, kind, locator, excerpt, item.get("page"))
    if ref:
        # A bibliographic row verifies the work's identity. For a scientific
        # assertion relayed by the manuscript, use attributed_ref_id instead.
        return kind == "bibliography" and location is not None and location.get("ref_id") == ref
    attributed = item.get("attributed_ref_id")
    if attributed:
        numbers = {r.get("reflist_number") for r in ms.get("reflist", []) if r.get("ref_id") == attributed}
        if kind == "bibliography" or not numbers:
            return False
        # Accept the citation in the located passage even if it falls just
        # outside the excerpt. The reviewer still checks the specific wording.
        passage = (location or {}).get("text") or source_text(ctx, item)
        loc_numbers = {n for marker in L.parse_citations(passage) for n in marker.get("nums", [])}
        # Some PDFs print bibliography markers as (4, 6–8). Interpret the
        # notation here against this document's own recovered bibliography.
        if doc_numbers := {r.get("reflist_number") for r in ms.get("reflist", [])}:
            for marker in re.finditer(r"(?<!\w)[(（](\d{1,3}(?:\s*[,，–—-]\s*\d{1,3})*)[)）]", passage):
                loc_numbers.update(doc_numbers.intersection(L.expand_num_spec(marker[1])))
        if not numbers & loc_numbers:
            return False
    return location is not None


def source_text(ctx, item):
    """The source passages a review item points at (empty when the locator is wrong)."""
    ref = item.get("ref_id")
    if ref and not item.get("locator"):
        entry = next((e for e in ctx["library"]["entries"] if e["ref_id"] == ref), {})
        return "\n".join(entry.get(field) or "" for field in ("abstract", "note", "notes", "title")
                         if entry.get(field))
    source = item.get("source_file") or ""
    ms = source_document(ctx, source)
    if ms is None:
        return ""
    locator = item.get("locator") or ""
    if not locator:
        return ""
    kind = item.get("locator_type") or "section"
    return "\n".join(E.locator_sources(ms, E.manuscript_blocks(ms), kind, locator))


# --------------------------------------------------------------------------- #
# fact-level review (leak point 2)
# --------------------------------------------------------------------------- #
# A locator existing only proves the pointer is valid. It does not prove the
# sentence is true. The known failure this guards against: a draft says the model
# "uses encoder-decoder attention" while the source only has a decoder, and the
# review passes because section 3 exists.

FACT_DIMENSIONS = [
    ("architecture", re.compile(
        r"(?:encoder[\s-]*(?:decoder)?|decoder[\s-]*(?:only)?|attention|transformer|"
        r"layer\s*normal\w*|residual|embedding|head|block|module|component|"
        r"编码器|解码器|注意力|前馈|残差|归一化|模块|组件|层|架构)", re.I)),
    ("method_step", re.compile(
        r"(?:first|then|next|finally|step|stage|pipeline|procedure|we\s+\w+\s+by|"
        r"首先|接着|然后|最后|步骤|流程|阶段|先|再)", re.I)),
    ("metric", re.compile(
        r"(?:accuracy|f1|bleu|rouge|perplexity|error\s+rate|latency|throughput|"
        r"mae|rmse|准确率|错误率|困惑度|延迟|吞吐|精度)", re.I)),
    ("baseline", re.compile(
        r"(?:baseline|compared\s+(?:with|to)|versus|\bvs\.?\b|control\s+group|"
        r"基线|对照|相比|与之相比)", re.I)),
    ("condition", re.compile(
        r"(?:under|when|only\s+(?:if|when)|condition|setting|budget|domain|"
        r"在.{0,12}(?:条件|设置|预算|规模)下|仅当|条件下|场景|预算)", re.I)),
]

STRENGTH_CUES = {
    "necessity": re.compile(r"\b(?:must|necessarily|always|required to|requires? all)\b|必须|必然|总是", re.I),
    "exclusivity": re.compile(r"\b(?:only|sole|unique|never|none of)\b|唯一|仅有|从未", re.I),
    "negative_capability": re.compile(r"\b(?:cannot|can not|(?:do|does|did) not)\s+"
                                     r"(?:select|identify|support|detect|use|infer|recover|perform|handle|learn|measure|predict)\b"
                                     r"|无法|不能", re.I),
    "prior_work_absence": re.compile(
        r"\b(?:neither|no (?:prior |previous )?(?:work|stud(?:y|ies)|papers?))\b[^.;!?]{0,65}"
        r"\b(?:tested|retested|examined|investigated|reported|evaluated|demonstrated)\b"
        r"|\b(?:has|have|had)\s+(?:not|never)\s+(?:previously\s+)?been\s+"
        r"(?:tested|retested|examined|investigated|reported|evaluated)\b"
        r"|尚无(?:研究|工作)[^。；]{0,18}(?:验证|报道|检验|评估)|未有(?:研究|工作)", re.I),
    "priority": re.compile(
        r"\b(?:first to (?:show|demonstrate|report|predict|test|study)|first ever|"
        r"first (?:prediction|demonstration|study|report) of)\b|首次(?:预测|发现|验证|报告|证明)", re.I),
}


def fact_dimensions(text):
    """Which factual dimensions a paragraph actually asserts."""
    dimensions = [name for name, pattern in FACT_DIMENSIONS if pattern.search(text or "")]
    return dimensions


def _fact_terms(claim):
    """Content words of a claim, used to check the excerpt really says it."""
    words = re.findall(r"[A-Za-z]{3,}|[\u4e00-\u9fff]{2,}", L.strip_md(claim or ""))
    stop = {"the", "and", "for", "with", "that", "this", "from", "uses", "use", "using",
            "proposes", "propose", "based", "into", "their", "they", "has", "have", "was",
            "were", "are", "its", "which", "than", "such", "more", "most", "also", "both",
            "over", "each", "onto", "between", "only", "same", "then", "first", "second",
            "one", "two", "all", "any", "not", "can", "may", "will", "our", "these", "those",
            "本文", "我们", "已经", "可以", "通过", "进行", "以及", "并且", "因此", "从而"}
    out = []
    for word in words:
        low = word.casefold()
        if low in stop or len(low) < 3:
            continue
        if low not in out:
            out.append(low)
    return out


def _missing_terms(claim, haystack):
    """Claim content words that the pointed-at source never mentions."""
    terms = _fact_terms(claim)
    if not terms:
        return []
    missing = [t for t in terms if t not in haystack]
    if len(missing) >= max(2, len(terms) // 2):
        return missing
    return []


def fact_check(ctx, row, paragraph):
    """Return (ok, issues) for one paragraph's claimed facts.

    Each fact needs a claim, located source and dimension. Lexical mismatches
    flag a need for review. Matching words alone do not establish entailment,
    polarity, causality or the completeness of an architecture description.
    """
    text = paragraph.get("text") or ""
    needed = fact_dimensions(text)
    strong_clauses = [
        (clause, cue, pattern) for clause in re.split(r"[;；]\s*", text)
        for cue, pattern in STRENGTH_CUES.items() if pattern.search(clause)
    ]
    facts = [f for f in (row.get("facts") or [])
             if isinstance(f, dict) and str(f.get("claim") or "").strip()]
    if not needed and not strong_clauses and not facts:
        return True, []
    if not facts:
        return False, ["第 %d 段含 %s 类事实，但没有逐条列出事实核对（facts）。"
                       % (paragraph["index"] + 1, "/".join(needed) or "强断言")]
    issues = []
    covered = set()
    for fact in facts:
        dimension = str(fact.get("dimension") or "").strip().lower()
        claim = str(fact.get("claim") or "").strip()
        source = fact.get("source") if isinstance(fact.get("source"), dict) else None
        if dimension:
            covered.add(dimension)
        # One claim can legitimately carry more than one dimension; credit the
        # dimensions its own wording asserts so a correct review is not punished
        # for a labelling choice.
        covered |= set(fact_dimensions(claim))
        if not claim:
            issues.append("第 %d 段有一条事实核对没写 claim。" % (paragraph["index"] + 1))
            continue
        # Claim content must be traceable to the draft paragraph itself.
        if E.quote_key_loose(claim) not in E.quote_key_loose(text):
            issues.append("第 %d 段的事实 %r 并非正文中的表述，无法对应到成稿。"
                          % (paragraph["index"] + 1, claim[:80]))
            continue
        if not source:
            issues.append("第 %d 段的事实 %r 没有给出处。" % (paragraph["index"] + 1, claim[:80]))
            continue
        if not source_excerpt(ctx, source):
            issues.append("第 %d 段的事实 %r 出处定位无法核对（locator/摘录对不上）。"
                          % (paragraph["index"] + 1, claim[:80]))
            continue
        markers = L.parse_citations(claim)
        if local_evidence_at_marker(claim, markers[-1]["start"] if markers else None) and (
                source.get("ref_id") or source.get("attributed_ref_id") or source.get("locator_type") == "bibliography"):
            issues.append("本文实际版本或读数需要主稿方法、结果或对应附件作为依据。")
        rid = source.get("attributed_ref_id") or source.get("ref_id")
        if rid and ctx.get("lib_index") is not None:
            cited = {identity for cite in markers for identity in
                     L.resolve_citation(cite, ctx["lib_index"], ctx.get("reflist", []))["ref_ids"]}
            if cited and rid not in cited:
                issues.append("事实来源的作品身份与该原句的引文不一致：%s。" % rid)
        # The substantive check: does the source really mention what the claim says?
        haystack = E.quote_key(source_text(ctx, source))
        excerpt = E.quote_key(source.get("excerpt") or "")
        if not E.uncertainty_pairs(claim) <= E.uncertainty_pairs(source["excerpt"]):
            issues.append("均值、误差和单位未在出处中作为同一表达式对应，请核对结果条件。")
        for cue, pattern in STRENGTH_CUES.items():
            if pattern.search(claim) and not pattern.search(source["excerpt"]):
                issues.append("断言强度缺少直接依据（%s）：%s" % (cue, claim[:120]))
        for field in ("subject", "metric", "condition"):
            if fact.get(field) and E.quote_key(fact[field]) not in excerpt:
                issues.append("事实的 %s 与原文摘录对应关系仍需复核。" % field)
        missing = _missing_terms(claim, haystack)
        component = re.search(r"\bencoder[\s\-–—]+decoder\s+attention\b", claim, re.I)
        if component and not re.search(r"\bencoder[\s\-–—]+decoder\s+attention\b", haystack, re.I):
            issues.append("第 %d 段的具体机制 %r 在所指原文里找不到。"
                          % (paragraph["index"] + 1, component[0]))
        elif missing and not str(fact.get("paraphrase_rationale") or "").strip():
            issues.append("第 %d 段有需复核的转述，原文未直接出现 %s。请说明转述与摘录的对应关系。"
                          % (paragraph["index"] + 1, "、".join(missing[:4])))
        elif not excerpt:
            issues.append("第 %d 段的事实 %r 缺少可直接核对的原文摘录。" % (paragraph["index"] + 1, claim[:80]))
    uncovered = [name for name in needed if name not in covered]
    if uncovered:
        issues.append("第 %d 段没有核对 %s 类事实，需要补上对应出处。"
                      % (paragraph["index"] + 1, "/".join(uncovered)))
    anchors = [E.quote_key(fact["claim"]) for fact in facts]
    for clause, cue, pattern in strong_clauses:
        clause_text = E.quote_key(clause)
        spans = [(match.start(), match.end()) for anchor in anchors if anchor
                 for match in re.finditer(re.escape(anchor), clause_text)]
        for match in pattern.finditer(clause_text):
            if not any(start <= match.start() and match.end() <= end for start, end in spans):
                issues.append("第 %d 段有未逐句复核的强断言（%s）：%s"
                              % (paragraph["index"] + 1, cue, clause_text[match.start():match.end() + 85].strip()))
    return (not issues), issues


def semantic_review(ctx):
    path = os.path.join(ctx["work"], "review.json")
    try:
        with open(path, encoding="utf-8") as handle:
            review = json.load(handle)
    except (OSError, ValueError):
        return {"complete": False, "issues": ["缺少成稿语义复核 work/review.json。"]}
    if review.get("draft_sha256") != L.sha256_text(ctx["draft"]["text"]):
        return {"complete": False, "issues": ["正文已修改，语义复核需要重新确认。"]}
    issues = []
    for check in review.get("coverage_checks", []):
        if not check.get("requirement") or not source_excerpt(ctx, check.get("source") or {}):
            issues.append("机制覆盖检查缺少要求或原文依据。")
        excerpts = check.get("draft_excerpts") or []
        if check.get("coverage") != "covered" or not excerpts or not all(
                excerpt and any(excerpt in p["text"] for p in ctx["draft"]["paragraphs"]) for excerpt in excerpts):
            issues.append("机制覆盖仍有缺口或对应的正文原句无效。")
    comparisons = review.get("direct_comparisons", [])
    nearest_accounted_for = False
    related_body = ctx["draft"]["parts"]["related_work"]["text"]
    for comparison in comparisons:
        reason = comparison.get("not_specified_reason")
        if isinstance(reason, str) and reason.strip() and source_excerpt(ctx, comparison.get("source") or {}):
            nearest_accounted_for = True
            continue
        claim = comparison.get("draft_excerpt") or ""
        if (not claim or claim not in related_body or not comparison.get("work") or
                comparison.get("role") not in ("prior_work", "ablation") or
                not source_excerpt(ctx, comparison.get("source") or {})):
            issues.append("直接对照需在相关工作正文交代对象和角色，并附原文依据。")
        elif comparison.get("role") == "prior_work":
            nearest_accounted_for = True
    if (re.search(r"nearest|closest|最接近|直接对照", ctx.get("effective_task", ""), re.I) and
            not nearest_accounted_for):
        issues.append("任务要求比较最接近的方法，请记录原文指定的直接对照及正文对应句，或说明原文未指定。")
    has_context_paragraph = False
    has_substantive_comparison = False
    rows = {(row.get("part"), row.get("index")): row for row in review.get("paragraphs", [])}
    for paragraph in ctx["draft"]["paragraphs"]:
        row = rows.get((paragraph["part"], paragraph["index"]), {})
        if (row.get("text_sha256") != L.sha256_text(paragraph["text"]) or
                row.get("verdict") != "supported" or not (row.get("rationale") or "").strip() or
                not any(source_excerpt(ctx, source) for source in row.get("sources", []))):
            issues.append("%s 第 %d 段的事实、比较或论证仍需复核。" % (paragraph["part"], paragraph["index"] + 1))
            continue
        # A valid locator only proves the pointer resolves. Read what the source
        # actually says about components, steps, metrics, baselines and conditions.
        ok, fact_issues = fact_check(ctx, row, paragraph)
        if not ok:
            issues.extend(fact_issues)
        if paragraph["part"] == "related_work":
            comparison = row.get("comparison") or {}
            structure = E.comparison_structure(E.sentence_rows(paragraph), [comparison.get("dimension") or ""])
            context_reason = str(comparison.get("context_reason") or "").strip()
            has_pairing = structure["paired_sentences"] or structure["two_work_sentences"]
            if context_reason and not has_pairing and not structure["connective_only"]:
                has_context_paragraph = True
                continue
            has_details = all(comparison.get(key) for key in ("question", "dimension", "works", "difference", "condition"))
            if not has_details:
                issues.append("相关工作第 %d 段缺少共同维度上的比较结论与条件。" % (paragraph["index"] + 1))
            if len(comparison.get("works") or []) < 2:
                issues.append("相关工作第 %d 段需说明所比较的两项工作或两条路线。" % (paragraph["index"] + 1))
            elif has_details and structure["substantive"]:
                has_substantive_comparison = True
            if not structure["substantive"]:
                issues.append("相关工作第 %d 段的比较没有落在共同维度上：%s"
                              % (paragraph["index"] + 1, structure["reason"]))
    if has_context_paragraph and not has_substantive_comparison:
        issues.append("相关工作有铺垫段落，但全节还缺少带证据的同维度比较。")
    cited = {rid for paragraph in ctx["draft"]["paragraphs"] for sentence in paragraph["sentences"]
             for rid in sentence.get("ref_ids", [])}
    decisions = {row.get("ref_id"): row for row in review.get("coverage_decisions", [])}
    for candidate in coverage_candidates(ctx):
        rid = candidate["ref_id"]
        row = decisions.get(rid, {})
        if rid not in cited and (row.get("decision") != "omit" or not row.get("reason")):
            issues.append("关键文献候选 %s 未引用，需要说明与当前问题的关联及省略理由。" % rid)
    return {"complete": not issues, "issues": issues, "reviewer": review.get("reviewer") or "unspecified"}


def coverage_candidates(ctx):
    """Seed candidates from input, independently of the model's must_cite flags."""
    candidates = {}
    entries = ctx["library"]["entries"]
    text = "\n".join(section["text"] for section in ctx["manuscript"]["sections"]
                     if re.search(r"related|experiment|evaluation|相关|实验", section["title"], re.I))
    for cite in L.parse_citations(text):
        for rid in L.resolve_citation(cite, ctx["lib_index"], ctx["reflist"])["ref_ids"]:
            candidates.setdefault(rid, []).append("主稿相关工作或实验中已引用")
    task = ctx["effective_task"]
    for cite in L.parse_citations(task):
        for rid in L.resolve_citation(cite, ctx["lib_index"], ctx["reflist"])["ref_ids"]:
            candidates.setdefault(rid, []).append("任务明确提及")
    for entry in entries:
        if entry.get("title") and entry["title"].casefold() in task.casefold():
            candidates.setdefault(entry["ref_id"], []).append("任务点名文献")
    return [{"ref_id": rid, "reasons": sorted(set(reasons))} for rid, reasons in candidates.items()]


def gap_assessments(ctx):
    path = os.path.join(ctx["work"], "review.json")
    try:
        with open(path, encoding="utf-8") as handle:
            review = json.load(handle)
    except (OSError, ValueError):
        review = {}
    rows = {row.get("gap_id"): row for row in review.get("gap_assessments", [])}
    results = []
    contributions = {c.get("contribution_id"): c for c in ctx["ledgers"]["contributions"].get("contributions", [])}
    for gap in ctx["ledgers"]["gaps"].get("gaps", []):
        row = rows.get(gap.get("gap_id"), {})
        ids = (gap.get("how_filled") or {}).get("contribution_ids") or []
        valid = (review.get("draft_sha256") == L.sha256_text(ctx["draft"]["text"]) and
                 row.get("coverage") in ("covered", "partial", "unresolved") and
                 all(row.get(key) for key in ("scope", "missing_evidence", "actual_test", "rationale")) and
                 any(source_excerpt(ctx, source) for source in row.get("sources", [])) and
                 ids and all(cid in contributions for cid in ids))
        if valid and row["coverage"] == "unresolved":
            valid = False
        if valid and row["coverage"] == "covered":
            needed = row.get("needed_conditions")
            tested = row.get("tested_conditions")
            valid = (isinstance(needed, list) and isinstance(tested, list) and bool(needed)
                     and all(isinstance(label, str) and label.strip() for label in needed + tested)
                     and set(needed).issubset(tested))
        if valid and row["coverage"] == "partial":
            valid = bool(row.get("remaining_limits") and row.get("revised_claim"))
        results.append({"gap_id": gap.get("gap_id"), "valid": bool(valid), "assessment": row})
    return results


def renumber(ctx):
    """Map original reference identities to first-mention numbers in a new numeric draft."""
    if ctx["target_citation_style"] != "numeric" or ctx["requirements"]["preserve_numbering"] or ctx["intent"]["mode"] == "revise":
        return
    mapping = {}
    replacements = {}
    text = ctx["draft"]["body_text"]
    rendered_markers = []
    for cite in ctx["draft"]["citations"]:
        if cite["kind"] not in (L.CITE_KIND_NUMERIC, L.CITE_KIND_KEY):
            continue
        resolved = L.resolve_citation(cite, ctx["lib_index"], ctx["reflist"])
        if resolved["unresolved"] or resolved["ambiguous"]:
            return  # Keep unresolved original markers for the audit.
        for rid in resolved["ref_ids"]:
            mapping.setdefault(rid, len(mapping) + 1)
        if cite["kind"] == L.CITE_KIND_NUMERIC:
            for old in cite["nums"]:
                single = L.resolve_citation(dict(cite, nums=[old]), ctx["lib_index"], ctx["reflist"])
                if not single["ref_ids"]:
                    return
                replacements[old] = mapping[single["ref_ids"][0]]
        nums = sorted({mapping[rid] for rid in resolved["ref_ids"]})
        if nums:
            marker = L.format_numeric_citation(nums, ctx.get("render_style"))
            rendered_markers.append((cite["start"], cite["end"], marker))
    original = ctx["draft"]
    for paragraph in original["paragraphs"]:
        for sentence in paragraph["sentences"]:
            sentence["ref_numbers"] = {rid: mapping[rid] for rid in sentence.get("ref_ids", []) if rid in mapping}
    for start, end, marker in reversed(rendered_markers):
        text = text[:start] + marker + text[end:]
    ctx["render_text"] = text
    ctx["renumbering"] = {str(old): new for old, new in replacements.items()}
    ctx["output_numbers_by_ref"] = mapping


def delivery_sources(ctx, body, reference_numbers=None):
    """Build source mappings from reviewed facts and bind to the delivered body."""
    path = os.path.join(ctx["work"], "review.json")
    try:
        with open(path, encoding="utf-8-sig") as handle:
            review = json.load(handle)
    except (OSError, ValueError):
        review = {}
    current_hash = L.sha256_text(ctx["draft"]["text"])
    reviewed_hash = review.get("draft_sha256")
    payload = {"body_sha256": L.sha256_text(body), "reviewed_draft_sha256": reviewed_hash,
               "claims": [], "unmapped_claims": []}
    if not reviewed_hash or reviewed_hash != current_hash:
        payload["review_state"] = "stale" if reviewed_hash else "missing"
        return payload
    payload["review_state"] = "current"
    paragraphs = {(p["part"], p["index"]): p for p in ctx["draft"]["paragraphs"]}
    claims = []
    unmapped = []
    normalized_body = E.quote_key_loose(body)
    for row in review.get("paragraphs", []):
        paragraph = paragraphs.get((row.get("part"), row.get("index")))
        current_row = (paragraph and row.get("verdict") == "supported" and
                       row.get("text_sha256") == L.sha256_text(paragraph["text"]))
        for fact in row.get("facts", []):
            original = fact.get("claim") or ""
            if not original.strip():
                continue
            claim = original
            cited_ids = set()
            markers = L.parse_citations(original)
            for cite in reversed(markers):
                ids = L.resolve_citation(cite, ctx["lib_index"], ctx["reflist"])["ref_ids"]
                cited_ids.update(ids)
                if ctx.get("output_numbers_by_ref") and cite["kind"] in (L.CITE_KIND_NUMERIC, L.CITE_KIND_KEY):
                    nums = [ctx["output_numbers_by_ref"][rid] for rid in ids if rid in ctx["output_numbers_by_ref"]]
                    if not nums:
                        continue
                    marker = L.format_numeric_citation(nums, ctx.get("render_style"))
                    claim = claim[:cite["start"]] + marker + claim[cite["end"]:]
            source = dict(fact.get("source") or {})
            rid = source.get("attributed_ref_id") or source.get("ref_id")
            local_claim = local_evidence_at_marker(original, markers[-1]["start"] if markers else None)
            if (not current_row or E.quote_key_loose(original) not in E.quote_key_loose(paragraph["text"])
                    or E.quote_key_loose(claim) not in normalized_body or not source_excerpt(ctx, source)
                    or (rid and cited_ids and rid not in cited_ids)
                    or (local_claim and (rid or source.get("locator_type") == "bibliography"))):
                unmapped.append(claim)
                continue
            doc = source_document(ctx, source.get("source_file") or "") if source.get("locator") else None
            block = E.excerpt_location(doc, source.get("locator_type", "section"), source.get("locator", ""),
                                       source.get("excerpt", ""), source.get("page")) if doc else {}
            if doc:
                source["source_file"] = doc.get("path")
                source["material_role"] = doc.get("material_role", "manuscript")
            final_number = (reference_numbers or ctx.get("output_numbers_by_ref", {})).get(rid)
            if final_number is not None:
                source["reference_number"] = final_number
            claims.append({"claim": claim, "dimension": fact.get("dimension"), "source": source,
                           "part": row["part"], "paragraph": row["index"],
                           "page": block.get("page"), "column": block.get("column")})
    payload.update(claims=claims, unmapped_claims=unmapped)
    return payload


def _reviewed_facts(ctx, paragraph, sentence):
    try:
        with open(os.path.join(ctx["work"], "review.json"), encoding="utf-8-sig") as handle:
            review = json.load(handle)
    except (OSError, ValueError):
        return
    if review.get("draft_sha256") != L.sha256_text(ctx["draft"]["text"]):
        return
    normalized = L.norm_cmp(sentence)
    for row in review.get("paragraphs", []):
        if row.get("verdict") != "supported":
            continue
        if paragraph and (row.get("part") != paragraph["part"] or row.get("index") != paragraph["index"] or
                          row.get("text_sha256") != L.sha256_text(paragraph["text"])):
            continue
        for fact in row.get("facts", []):
            source = fact.get("source") or {}
            claim = fact.get("claim") or ""
            anchor = L.norm_cmp(claim)
            if anchor and anchor in normalized and source_excerpt(ctx, source):
                yield claim, source


def reviewed_numeric_fact(ctx, sentence, value=None, paragraph=None):
    """A located own-result fact may provide evidence without a literature marker."""
    for claim, source in _reviewed_facts(ctx, paragraph, sentence):
        if source.get("ref_id") or not source_is_primary(ctx, source.get("source_file") or ctx["manuscript"].get("path") or ""):
            continue
        if value is None or (value in {v[0] for v in E.measurements(claim)} and
                             value in {v[0] for v in E.measurements(source["excerpt"])}):
            return True
    return False


def reviewed_measurements(ctx, paragraph, sentence):
    """Locate the numbers actually present in a reviewed claim and its excerpt."""
    by_value = {}
    for claim, source in _reviewed_facts(ctx, paragraph, sentence):
        values = {v[0] for v in E.measurements(claim)}
        for found in E.measurements(source["excerpt"], include_pair_components=True):
            if found[0] in values:
                label = source.get("locator") or source.get("ref_id")
                by_value.setdefault(found[0], []).append((found, label, source["excerpt"]))
    return by_value
