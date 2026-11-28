"""Locate manuscript excerpts and compare explicit measurements conservatively."""

import re
import unicodedata

import introlib as L


def quote_key(text):
    # Retain punctuation, including decimal points and percent signs; collapse PDF wrap-hyphen spaces.
    s = unicodedata.normalize("NFKC", L.strip_md(text)).casefold()
    s = re.sub(r"(?<=[a-z])-\s+(?=[a-z])", "-", s)
    return L.norm_ws(s)


def quote_key_loose(text):
    """Variant of quote_key tolerant to soft hyphen removal across line wraps."""
    return re.sub(r"(?<=[0-9a-z])-(?=[0-9a-z])", "", quote_key(text))


def manuscript_blocks(manuscript):
    blocks = L.split_paragraphs(manuscript.get("text", ""))
    body = []
    in_references = False
    for block in blocks:
        first_line = L._BLOCK_ANCHOR_RE.sub("", block.splitlines()[0].strip()).strip()
        heading = L.is_heading_line(first_line)
        if L.REF_HEAD_RE.fullmatch(first_line):
            in_references = True
            continue
        if in_references and L._APP_EXIT_REF_RE.match(first_line) and not first_line.endswith("."):
            in_references = False
        elif heading:
            in_references = False
        if not in_references:
            if not block.strip():
                continue
            body.append(block)
    return body


def locator_sources(manuscript, blocks, kind, locator):
    """Return excerpts under a chapter, or explicitly associated with a figure/table."""
    key = quote_key(locator)
    if key in ("abstract", "摘要"):
        return [manuscript["abstract"]] if manuscript.get("abstract") else []
    if kind == "result":
        kind = "table" if L.TAB_RE.search(locator) else "figure" if L.FIG_RE.search(locator) else "section"
    if kind == "section":
        key = re.sub(r"^(?:sections?|secs?\.?|sect\.?|§|第)\s*|\s*节$", "", key)
        key = re.sub(r"\s*[（(][^()（）]{1,80}[)）]\s*$", "", key).strip()
        excerpts = []
        matched_level = None
        for section in manuscript.get("sections", []):
            level = section["level"]
            if matched_level is not None and level <= matched_level:
                matched_level = None
            stitle = quote_key(section.get("title", ""))
            if key and (key == section.get("number") or (stitle and (key in stitle or (len(stitle) >= 2 and stitle in key)))):
                matched_level = level
            if matched_level is not None:
                excerpts.append(section["text"])
        return excerpts
    if kind == "equation":
        return [e["text"] for e in manuscript.get("equations", []) if e["label"] == key.strip("()")]

    pattern = L.TAB_RE if kind == "table" else L.FIG_RE
    numbers = {m.group(1).upper() for m in pattern.finditer(locator)}
    if not numbers:
        return []
    excerpts = []
    for index, block in enumerate(blocks):
        # A caption can be followed by a Markdown table, with or without a blank line.
        first_line = re.sub(r"^(?:#+\s*|[*_]+)", "", block.splitlines()[0]).strip()
        caption = pattern.match(first_line)
        if caption and caption.group(1).upper() in numbers and re.match(r"\s*[*_]*[:.：]", first_line[caption.end(1):]):
            excerpts.append(block)
            if kind == "table" and index + 1 < len(blocks) and blocks[index + 1].lstrip().startswith("|"):
                excerpts.append(blocks[index + 1])
            continue
        active = False
        for sentence in L.split_sentences(L.norm_ws(block)):
            refs = [(typ, m.group(1).upper()) for typ, rx in (("table", L.TAB_RE), ("figure", L.FIG_RE))
                    for m in rx.finditer(sentence)]
            if refs:
                active = all(typ == kind and number in numbers for typ, number in refs)
            if active:
                excerpts.append(sentence)
    return excerpts


METRICS = {
    "accuracy": r"\baccuracy\b|准确率",
    "bleu": r"\bbleu\b",
    "f1": r"\bf1\b",
    "rouge": r"\brouge(?:-[l12])?\b",
    "error": r"\b(?:prediction|downstream|classification|test) error\b|预测误差|分类错误率",
    "mae": r"\b(?:mean absolute error|mae)\b|平均绝对误差",
    "rmse": r"\b(?:root mean square(?:d)? error|rmse)\b|均方根误差",
    "cost": r"\b(?:pre[- ]?training|training|inference|compute|computational) cost\b|(?:预训练|训练|推理|计算)成本",
    "time": r"\b(?:latency|(?:pre[- ]?training|training|inference) time)\b|延迟|(?:预训练|训练|推理)时间",
    "throughput": r"\bthroughput\b|吞吐量",
}
UP = re.compile(r"\b(?:improv\w*|increas\w*|rais\w*|ris(?:e|es|ing)|rose|gain\w*)\b|(?:提升|提高|上升|增加)", re.I)
DOWN = re.compile(r"\b(?:reduc\w*|decreas\w*|lower\w*|drop\w*|fall\w*|fell|declin\w*)\b|(?:降低|下降|减少)", re.I)
LABEL_BUDGET = re.compile(r"(\d+)\s*(?:labels\b|labelled (?:molecules|examples)\b|条标注)", re.I)
CLAUSE_BOUNDARY = re.compile(r"\b(?:and|while|whereas|but)\b|[;；，]", re.I)


def measurements(text):
    """Yield numeric tokens plus any unambiguous, nearby metric and direction."""
    for sentence in L.split_sentences(L.norm_ws(text)):
        budgets = set(LABEL_BUDGET.findall(sentence))
        budget = next(iter(budgets)) if len(budgets) == 1 else None
        for clause in CLAUSE_BOUNDARY.split(sentence):
            metrics = [metric for metric, pattern in METRICS.items() if re.search(pattern, clause, re.I)]
            metric = metrics[0] if len(metrics) == 1 else None
            up, down = UP.search(clause), DOWN.search(clause)
            # “Improve error” is ambiguous; only directional verbs define its sign.
            if up and re.match(r"improv", up.group(), re.I) and metric != "accuracy":
                up = None
            direction = "up" if up and not down else "down" if down and not up else None
            for number in L.extract_numbers(clause):
                yield (L.number_key(number["value"], number["unit"]), metric, direction, budget)


def conflict(claim, source):
    _, metric, direction, budget = claim
    _, source_metric, source_direction, source_budget = source
    if metric and source_metric and metric != source_metric:
        return "指标"
    if metric and metric == source_metric:
        if direction and source_direction and direction != source_direction:
            return "变化方向"
        if budget and source_budget and budget != source_budget:
            return "标注预算"
    return None
