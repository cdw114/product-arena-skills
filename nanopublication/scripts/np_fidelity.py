"""Deterministic checks for common changes in meaning during claim extraction."""
import math
import re
from fractions import Fraction

from np_text import normalized, evidence_text, normalized_quote, date_mentions
from np_table import located_span, table_cell


DECIMAL = r"[+\-−]?(?:\d+(?:,\d{3})*(?:[.·]\d+)?|[.·]\d+)(?:[eE][+\-−]?\d+)?"
NUMBER = re.compile(rf"(?<![A-Za-z0-9_.]){DECIMAL}(?![A-Za-z0-9_]|\.\d|,\d{{3}})")
FORMULA_NUMBER = re.compile(r"(?<![0-9.])[+\-−]?\d+\.\d+(?:[eE][+\-−]?\d+)?")
UNIT = r"(?:%|°\s*[CF]|mg/kg|µg/kg|μg/kg|ug/kg|kg|mg|µg|μg|ug|ng|g|mL|ml|mm|cm|km|(?-i:m)|Mpc|(?:µ|μ|u)as|GHz|mM|µM|μM|uM|nM|ms|days?|hours?|hrs?|(?-i:h)|years?|yrs?|seconds?|BLEU|fold|微角秒|毫米|小时|天|％|个百分点)"
MEASUREMENT = re.compile(rf"(?<![A-Za-z0-9_.])({DECIMAL}(?:\s*[-–]\s*{DECIMAL})?)\s*[-–]?\s*({UNIT})(?![A-Za-z0-9_/]|\.\d)", re.I)
INCREASE = re.compile(r"\b(?:increas(?:e|es|ed|ing)|rose)\b|上升|增加|升高|提高", re.I)
DECREASE = re.compile(r"\b(?:decreas(?:e|es|ed|ing)|fell)\b|下降|减少|降低", re.I)
INEQUALITY = re.compile(rf"(<=|>=|≤|≥|<|>)\s*({DECIMAL})")
COMPARISON_ZH = {"不大于": "<=", "不超过": "<=", "至多": "<=", "小于等于": "<=",
                 "不小于": ">=", "不少于": ">=", "至少": ">=", "大于等于": ">=",
                 "小于": "<", "低于": "<", "大于": ">", "高于": ">"}
VERBAL_INEQUALITY = re.compile(
    rf"(?<![不未非])(?<!没有)({'|'.join(COMPARISON_ZH)})\s*({DECIMAL})")
COMPARISON_EN = {"at most": "<=", "no more than": "<=", "not greater than": "<=",
                 "at least": ">=", "no less than": ">=", "not less than": ">=",
                 "less than": "<", "greater than": ">", "more than": ">"}
ENGLISH_INEQUALITY = re.compile(
    rf"(?<!not )(?<!no )\b({'|'.join(COMPARISON_EN)})\s+({DECIMAL})", re.I)
REPORTED_STATISTIC = re.compile(
    rf"(?:\b(median|mean|average)\b\s*(?:value\s*)?(?:was\b|is\b|[:=])"
    rf"|(中位数|中位值|均值|平均值)\s*(?:为|是|[:：=]))\s*({DECIMAL})(?!\d|\.\d)", re.I)
NEGATION = re.compile(r"\b(?:no|not(?!\s+only\b)|never|without|neither|none|unable(?: to)?|cannot|failed to)\b|并未|没有|无法|不能|无一|无显著|不显著")
HEDGE = re.compile(r"\b(?:may(?!\s+(?:\d{4}\b|\d{1,2}(?:,|\s+\d{4})))|might|could|suggest(?:s|ed)?|unlikely|likely|possibl[ey]|potentially|appear(?:s|ed)?)\b|可能|提示|或许|相关", re.I)
EPISTEMIC_CAN = re.compile(r"\bcan\s+(?:also\s+)?(?:be|become)\s+(?:affected|biased|confounded|contaminated|misleading)\b", re.I)
CAPABILITY_COULD = re.compile(r"\bcould(?=\s+be\s+(?:decided|computed|calculated|represented|implemented)\b)", re.I)
DATA_SPLIT = re.compile(r"\b(train(?:ing)?|test|validation)[\s-]+(?:data(?:set)?s?|sets?|examples?|samples?|inputs?)\b", re.I)
LAYOUT_MATH = re.compile(r"[√¹²³⁴⁵⁶⁷⁸⁹⁰½⅓¼]|\\(?:sqrt|frac)\b")
SCOPE = re.compile(
    rf"\b(?:only (?:when|if|in|under)\s+[^,.;]+|in (?:vitro|vivo)|"
    rf"(?:relative to|compared (?:with|to))\s+[^,.;()]+(?:\([^()]*\)[^,.;()]*)?|"
    rf"(?:at|with|after|for|over)\s+{NUMBER.pattern}\s*{UNIT}(?!\w))",
    re.I,
)
CLAUSE = re.compile(r"(?<=[.!?])\s+(?=[A-Z])|[,，]\s+|[;；]\s*|\s+(?:and|but|while|whereas|versus|vs\.?)\s+", re.I)
RESULT_VERB = (r"(?:scored|reported|recorded|reached|achieved|had|has|were|was|yielded|obtained|maintained|"
               r"produced|showed|gave|contributed|contributing|(?:increased|decreased)\s+(?:to|by))")
LIST_SEPARATOR = r"(?:,\s*(?:and\s+)?|\s+and\s+)"
QUANTITY = rf"{DECIMAL}(?:\s*{UNIT}(?![A-Za-z0-9_/]))?"
ORDERED_RESULTS = re.compile(
    rf"^(?P<labels>.+?)\s+(?P<verb>{RESULT_VERB})\s+(?P<values>{QUANTITY}(?:{LIST_SEPARATOR}{QUANTITY})+)"
    rf"(?:\s+of\s+[^,.;]+)?\s*,?\s*respectively\b", re.I,
)
LABELED_VALUES = re.compile(
    rf"(?P<value>{QUANTITY})\s+for\s+(?P<label>[^,;]+?)(?={LIST_SEPARATOR}{DECIMAL}|[.;]|$)",
    re.I,
)
LABELED_CLAUSE = re.compile(
    rf"^(?P<label>(?!(?:when|where|while|after|at|for|in|and)\s)[^,;]{{1,80}}?)"
    rf"\s+{RESULT_VERB}\s+(?={DECIMAL})", re.I,
)


def compact(value):
    """Normalize PDF wrapping while preserving words and numeric precision."""
    value = normalized(value)
    value = re.sub(r"\b(\d+)[ -](days?|hours?|seconds?)\b",
                   lambda m: m[1] + " " + m[2].lower().rstrip("s"), value, flags=re.I)
    return value



def contains(text, phrase):
    phrase = compact(phrase)
    text = compact(text)
    if phrase and re.search(r"(?<!\w)" + re.escape(phrase) + r"(?!\w)", text, re.I):
        return True
    phrase, text = (re.sub(r"(?<=[A-Za-z])-(?=[A-Za-z])", "", value) for value in (phrase, text))
    return bool(phrase and re.search(r"(?<!\w)" + re.escape(phrase) + r"(?!\w)", text, re.I))


def measurements_in(text):
    aliases = {"微角秒": "μas", "µas": "μas", "uas": "μas", "毫米": "mm", "天": "day",
               "％": "%", "days": "day", "hours": "hour", "seconds": "second", "h": "hour",
               "hr": "hour", "hrs": "hour", "小时": "hour", "years": "year", "yr": "year", "yrs": "year"}
    return {(decimal_text(value), aliases.get(unit.casefold(), unit.casefold()))
            for value, unit in MEASUREMENT.findall(compact(text))}


def hedge_kinds(text):
    categories = {
        "may": "possible", "might": "possible", "could": "possible", "possible": "possible",
        "possibly": "possible", "potentially": "possible", "可能": "possible", "或许": "possible",
        "suggests": "suggest", "suggested": "suggest", "提示": "suggest",
        "appears": "appear", "appeared": "appear",
    }
    _, body = date_mentions(text)
    hedges = {categories.get(word.lower(), word.lower()) for word in HEDGE.findall(CAPABILITY_COULD.sub("", body))}
    if EPISTEMIC_CAN.search(body):
        hedges.add("possible")
    return hedges


def inequalities(phrase):
    symbolic = {(op.replace("≤", "<=").replace("≥", ">="), number)
                for op, number in INEQUALITY.findall(phrase)}
    verbal = {(COMPARISON_ZH[op], number) for op, number in VERBAL_INEQUALITY.findall(phrase)}
    return symbolic | verbal | {(COMPARISON_EN[op.lower()], number)
                                for op, number in ENGLISH_INEQUALITY.findall(phrase)}


def numeric_tokens(phrase):
    phrase = re.sub(r"(?<=\d)·(?=\d)", ".", compact(phrase))
    return {value.lstrip("+") for value in set(NUMBER.findall(phrase)) | set(FORMULA_NUMBER.findall(phrase))}


def result_groups(text):
    """Bind only results with explicit labels or an identifiable ordered list."""
    if match := ORDERED_RESULTS.search(text):
        label_text = match["labels"]
        shared, separator, labels = label_text.rpartition(" for ")
        names = re.split(LIST_SEPARATOR, labels if separator else label_text)
        values = re.split(LIST_SEPARATOR, match["values"])
        if len(names) == len(values):
            # A trailing unit applies to earlier values that have no unit.
            unit = re.search(rf"{UNIT}$", values[-1], re.I)
            if unit:
                values = [value if measurements_in(value) else f"{value} {unit[0]}" for value in values]
            return list(zip(names, values)), f"{shared} {match['verb']}", True
    for_values = list(LABELED_VALUES.finditer(text))
    if len(for_values) >= 2:
        return [(m["label"], m["value"]) for m in for_values], text[:for_values[0].start()], False
    groups = []
    for clause in CLAUSE.split(text):
        clause = clause.strip()
        if match := LABELED_CLAUSE.match(clause):
            groups.append((match["label"], clause))
        elif groups:
            label, previous = groups[-1]
            groups[-1] = (label, f"{previous} {clause}")
    return groups, "", False


def group_labels_match(left, right):
    left, right = (re.sub(r"^(?:the|a|an)\s+", "", value.strip(), flags=re.I) for value in (left, right))
    if not left or not right:
        return False
    if contains(left, right) or contains(right, left):
        return True
    for abbreviation, phrase in ((left, right), (right, left)):
        words = phrase.split()
        if (len(words) > 1 and re.fullmatch(r"[A-Z]{2,}", abbreviation)
                and abbreviation == "".join(word[0] for word in words).upper()):
            return True
    return False


def result_group_scope(source, statement, subject):
    groups, shared, ordered = result_groups(source)
    if len(groups) < 2:
        return source, "", "", []
    scope, issues = source, []
    matched = [value for label, value in groups if group_labels_match(label, subject)]
    claimed, _, claim_ordered = result_groups(statement)
    if len(matched) == 1:
        scope = matched[0]
    if len(claimed) >= 2:
        matching = [[i for i, (label, _) in enumerate(groups) if group_labels_match(label, claimed_label)]
                    for claimed_label, _ in claimed]
        for (claimed_label, values), matches in zip(claimed, matching):
            if len(matches) != 1:
                if ordered and claim_ordered:
                    issues.append(f"ordered result label cannot be matched to the source: {claimed_label.strip()}")
                continue
            label, supported = groups[matches[0]]
            unsupported = numeric_tokens(values) - numeric_tokens(f"{supported} {shared}")
            if unsupported:
                issues.append(f"values do not occur with the claimed subject: {', '.join(sorted(unsupported))} ({label.strip()})")
        if all(len(matches) == 1 for matches in matching) and len({matches[0] for matches in matching}) == len(claimed):
            scope = source
    units_context = " ".join(value for _, value in groups) if ordered else ""
    return scope, shared, units_context, issues


def data_splits(phrase):
    return {role.lower().replace("training", "train") for role in DATA_SPLIT.findall(phrase)}


def formula_issue(assertion, quote):
    expression = "".join(str(assertion.get("object") or "").split())
    visual = assertion.get("formula_evidence")
    if visual is None:
        products = re.findall(r"\d+\s*·\s*\d+", quote)
        if products and (assertion.get("claim_type") == "definition"
                         or re.search(r"\b(?:expression|product|multipl(?:y|ied|ication))\b", quote, re.I)):
            claimed = str(assertion.get("text") or "")
            if any(product not in claimed or product.replace("·", ".") in str(assertion.get("object") or "") for product in products):
                return "mathematical product differs from source; verify page-image transcription"
        if assertion.get("claim_type") == "definition" and LAYOUT_MATH.search(expression) and expression not in "".join(quote.split()):
            return "formula symbols are missing from the extracted quote; provide a page-image transcription"
        return None
    if not isinstance(visual, dict):
        return "formula evidence must be an object"
    bbox = visual.get("bbox")
    page = visual.get("page")
    located = (assertion["evidence"].get("locator") or {}).get("page")
    if (type(page) is not int or page < 1 or page != located or not isinstance(bbox, list) or len(bbox) != 4
            or any(type(n) not in (float, int) or not math.isfinite(n) or n < 0 for n in bbox)
            or not (bbox[0] < bbox[2] and bbox[1] < bbox[3])):
        return "formula evidence needs a valid PDF-point box on the anchored source page"
    transcription = "".join(str(visual.get("transcription") or "").split())
    statement = "".join(str(assertion.get("text") or "").split())
    if not expression or transcription != expression or expression not in statement:
        return "formula transcription differs from the object or assertion text"
    if edits := visual.get("source_edits"):
        raw = evidence_text(assertion["evidence"])
        source_position = transcription_position = 0
        for edit in edits:
            if not isinstance(edit, dict):
                return "formula source edits must identify raw and transcribed text"
            start, end = edit.get("start"), edit.get("end")
            original, replacement = edit.get("original"), edit.get("replacement")
            if (type(start) is not int or type(end) is not int or not source_position <= start < end <= len(raw)
                    or raw[start:end] != original or not isinstance(replacement, str) or not replacement.strip()):
                return "formula source edit does not match the raw quotation"
            replacement = "".join(replacement.split())
            position = transcription.find(replacement, transcription_position)
            if position < 0:
                return "formula source edit does not match the transcription in order"
            source_position, transcription_position = end, position + len(replacement)
    return None


def table_context(quote, evidence, text, supporting=None):
    """Return one selected cell's context, or an explicit failure for a table request."""
    if "table" not in (evidence.get("locator") or {}):
        return None
    cell = table_cell(evidence, text, supporting)
    if cell is None:
        return ""
    unit = re.search(r"\(([^()]+)\)\s*$", cell.header)
    count = table_count(cell)
    total = str(count[1]) if count else ""
    return compact(f"{cell.row} {cell.value} {total} {unit[1] if unit else ''} {cell.header}")


COUNT_WORDS = {word: value for value, word in enumerate(
    "zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen seventeen eighteen nineteen twenty".split())}
COUNT_NUMBER = r"(?:\d+|" + "|".join(COUNT_WORDS) + r")"
EVENT_COUNT = re.compile(rf"(?<![A-Za-z0-9_./])(?P<count>{COUNT_NUMBER})\s*(?:/|\b(?:out\s+)?of\s+(?:(?:the|its|their)\s+)?)"
                         rf"\s*(?P<total>{COUNT_NUMBER})(?![A-Za-z0-9_/%]|\.\d)", re.I)
COUNT_CONTRAST = r"(?:\b(?:versus|vs\.?|compared\s+(?:with|to))\s+|(?:对比|相比|对|比)\s*)"
TOTAL_COLUMN = re.compile(r"(?:n|total|denominator|(?:number of |[\w-]+ )?(?:runs|episodes|cycles|trials|attempts|"
                          r"samples|observations|participants|subjects|cases|replicates)(?: per [\w -]+)?)", re.I)
DURATION_UNIT = r"milliseconds?|ms|seconds?|secs?|s|minutes?|mins?|hours?|hrs?|h|days?|d|毫秒|秒钟?|分钟|小时|天"
DEADLINE = re.compile(
    rf"(?:(?P<op>\b(?:within|by|no later than|at or before|before|less than)\b|<=|≤|<)\s*"
    rf"(?P<value>{DECIMAL})\s*(?P<unit>{DURATION_UNIT})(?![A-Za-z])|"
    rf"(?<![\d.])(?P<cn_value>{DECIMAL})\s*(?P<cn_unit>{DURATION_UNIT})\s*(?P<cn_op>以内|之内|内|之前))", re.I)
DURATION_ALIASES = {"millisecond": "ms", "second": "s", "sec": "s", "minute": "min", "hour": "h",
                    "hr": "h", "day": "d", "毫秒": "ms", "秒": "s", "秒钟": "s",
                    "分钟": "min", "小时": "h", "天": "d"}
DURATION_SECONDS = {"ms": Fraction(1, 1000), "s": 1, "min": 60, "h": 3600, "d": 86400}
_PAGE_PREFIX = re.compile(r"(?m)^=== page \d+ ===$")


def event_counts(text):
    def integer(value):
        return int(value) if value.isdecimal() else COUNT_WORDS[value.lower()]
    return [(integer(m["count"]), integer(m["total"])) for m in EVENT_COUNT.finditer(text)]


def distributed_count(statement, assertion, source_text):
    """A common rate reported per arm still represents separate observations."""
    if re.search(r"\b(?:jointly|simultaneously|combined|pooled|intersection)\b|同时|合并|交集", statement, re.I):
        return False
    if re.search(r"\b(?:in|for|under) each (?:of the (?:two|three) )?(?:arms?|groups?|settings?|modes?|conditions?)\b"
                 r"|\b(?:arms|groups|settings|modes|conditions) (?:each|both) (?:had|recorded|achieved)\b"
                 r"|(?:两|各|不同)(?:种设置|组|种模式|个条件)(?:下)?(?:的[^。；，,]{1,18})?(?:均|各|都|分别)", statement, re.I):
        return True
    ev = assertion.get("evidence") or {}
    cell = table_cell(ev, source_text, assertion.get("supporting_evidence") or []) if source_text else None
    if not cell:
        return False
    # Require a named pair of measured columns. "Both" can also describe a
    # single endpoint that needs two conditions, or one jointly observed count.
    labels = [re.escape(h) for h, value in zip(cell.headers, cell.values)
              if h and (value.isdecimal() or EVENT_COUNT.fullmatch(value)) and not TOTAL_COLUMN.fullmatch(h)]
    if len(labels) < 2:
        return False
    arm = "(?:" + "|".join(sorted(labels, key=len, reverse=True)) + ")"
    pair = re.search(rf"(?:\bboth\s+|\b(?:under|for|in)\s+|在)({arm})\s*(?:和|与|、|\band\b)\s*({arm})"
                     rf"(?:\s+(?:arms?|groups?|modes?|settings?|conditions?))?(?:下)?", statement, re.I)
    return bool(pair and pair[1].casefold() != pair[2].casefold())


NAMED_ARM_COUNT_ZH = re.compile(
    r"((?:算法|设置|模式|条件|台架)\s*[A-Za-z0-9][A-Za-z0-9_-]*|(?:[A-Za-z0-9]+|[甲乙丙丁])组)"
    r"\s*(?:达标|成功|通过)(?:数为|数|为)?\s*\d+\s*(?:枚|个|例|件|次|人|名)")


def independent_counts(assertion, source_text=None):
    if assertion.get("claim_type") not in {"result", "observation"} or assertion.get("result_binding"):
        return False
    statement = assertion.get("text") or ""
    arms = {re.sub(r"\s+", "", label) for label in NAMED_ARM_COUNT_ZH.findall(statement)}
    if len(arms) > 1:
        return True
    counts = event_counts(statement)
    return (len(set(counts)) > 1 or bool(len(counts) > 1 and re.search(COUNT_CONTRAST, statement, re.I))
            or bool(counts and re.search(COUNT_CONTRAST + r"\d+", EVENT_COUNT.sub(" ", statement), re.I))
            or bool(counts and distributed_count(statement, assertion, source_text)))


def deadline_mentions(text):
    for m in DEADLINE.finditer(text):
        unit = (m["unit"] or m["cn_unit"]).lower()
        unit = unit.rstrip("s") if len(unit) > 2 else unit
        unit = DURATION_ALIASES.get(unit, unit)
        operator = (m["op"] or m["cn_op"]).lower()
        value = decimal_text(m["value"] or m["cn_value"]).replace(",", "")
        yield m[0], (Fraction(value) * DURATION_SECONDS[unit],
                     operator not in {"<", "before", "less than", "之前"})


def deadlines(text):
    return {window for _, window in deadline_mentions(text)}


def table_count(cell):
    value = compact(cell.value)
    if EVENT_COUNT.fullmatch(value):
        return event_counts(value)[0]
    if not value.isdecimal():
        return None
    denominator = re.search(r"\(n\s*=\s*(\d+)\)", cell.header, re.I)
    if denominator:
        return int(value), int(denominator[1])
    totals = [int(raw) for i, (heading, raw) in enumerate(zip(cell.headers, cell.values))
              if i != cell.index and TOTAL_COLUMN.fullmatch(heading) and raw.isdecimal()]
    return (int(value), totals[0]) if len(totals) == 1 else None


def table_deadline_context(evidence, text, supporting, cell):
    """A selected header and a located caption of that table can scope its cells."""
    locator = evidence.get("locator") or {}
    table = locator.get("table") or {}
    if not cell:
        return ""
    parts = [cell.header]
    if table_id := table.get("id"):
        caption = re.compile(r"^" + re.escape(table_id) + r"(?![\w-])", re.I)
        for item in supporting:
            span = located_span(text, item)
            if (span and span[0] < cell.row_span[0]
                    and (item.get("locator") or {}).get("page") == locator.get("page")
                    and caption.match(item["quote"].splitlines()[0])
                    and not re.search(r"(?im)^Table\s+\w+", text[span[1]:cell.row_span[0]])):
                parts.append(item["quote"].splitlines()[0])
    return " ".join(parts)


def count_deadlines(assertion, source_text, allow_contextual_target=False):
    """Return supported event count pairs and the deadline applied to them."""
    ev = assertion.get("evidence") or {}
    supporting = claim_support(assertion)
    if (ev.get("locator") or {}).get("table"):
        cell = table_cell(ev, source_text, supporting)
        count = table_count(cell) if cell else None
        pairs = [count] if count else []
        context = table_deadline_context(ev, source_text, supporting, cell)
    else:
        context = normalized_quote(ev) or evidence_text(ev)
        pairs = event_counts(context)
    marked = f"{context} {assertion.get('controlling_quote') or ''}"
    windows = deadlines(marked)
    if pairs and not windows and allow_contextual_target and re.search(r"\bthe (?:target|deadline)\b", context, re.I):
        # Older prose claims may refer back to the only preceding same-page table's target.
        if span := located_span(source_text, ev):
            before = _PAGE_PREFIX.split(source_text[:span[0]])[-1]
            captions = re.findall(r"(?im)^Table\s+\d+[^\n]*", before)
            if len(captions) == 1:
                windows = deadlines(captions[0])
    if len(windows) == 1 and pairs:
        return pairs, next(iter(windows))
    return [], None


ARM_VALUE = re.compile(
    rf"(?<![\w.])(?P<events>\d[\d,]*)\s*(?:cases?\s+)?[\[(]\s*(?P<percent>[<>]?\s*{DECIMAL})\s*%\s*[\])]", re.I)
VERSUS = re.compile(r"\b(?:versus|vs\.?)\s+", re.I)
IN_LABEL = re.compile(r"(?:\s+of\s+(?P<total>\d[\d,]*))?(?:\s+patients?)?\s*(?:allocated to|in|for)\s+(.+)", re.I)
CI_RANGE = rf"(?P<lower>{DECIMAL})\s*(?:[-–−]|to)\s*(?P<upper>{DECIMAL})"


def decimal_text(value):
    return re.sub(r"(?<=\d)·(?=\d)", ".", compact(value)).replace("−", "-").replace("–", "-")


def arm_values(text):
    return [(m["events"], m["percent"].replace(" ", "")) for m in ARM_VALUE.finditer(text)]


def arm_label_matches(label, quote, value):
    """Recognize a group's value before its label or after an explicit label separator."""
    first, last = quote[:value.start()].strip(), quote[value.end():].strip()
    above = re.search(r"(?<!\w)" + re.escape(label) + r"\s*[:=]$", first, re.I)
    below = IN_LABEL.match(" " + last)
    return bool(above or (below and re.match(r"(?:the\s+)?" + re.escape(label) + r"(?!\w)", below[2], re.I)))


def effect_values(quote, measure, column=""):
    name = re.escape(measure)
    prefix = rf"(?<!\w){name}\s+" if not column else ""
    ci = rf"[\[(]\s*(?:(?P<level>{DECIMAL})\s*%\s*CI\s+)?{CI_RANGE}\s*[\])]"
    pattern = rf"{prefix}(?P<estimate>{DECIMAL})(?P<percent>\s*%)?\s*{ci}(?:\s*[;,]?\s*p\s*=\s*(?P<p>{DECIMAL}))?"
    match = re.search(pattern, quote, re.I)
    if not match or (column and not contains(column, measure)):
        return {}
    values = match.groupdict()
    values["percent"] = bool(values["percent"])
    if column and not values["level"]:
        level = re.search(rf"({DECIMAL})\s*%\s*CI", column, re.I)
        values["level"] = level[1] if level else None
    return values


def binding_issues(assertion, source_text):
    """Verify ordered arm pairs, group labels and statistical attributes."""
    binding = assertion.get("result_binding")
    evidence = assertion["evidence"]
    main = decimal_text(evidence_text(evidence))
    statement = decimal_text(assertion.get("text") or "")
    if binding is None:
        if assertion.get("claim_type") == "result" and VERSUS.search(statement) and len(arm_values(statement)) >= 2:
            return ["two-arm event comparison needs result_binding"], ""
        return [], ""
    if not isinstance(binding, dict) or not isinstance(binding.get("arms"), list) or len(binding["arms"]) < 2:
        return ["result_binding needs at least two arms"], ""
    if any(not isinstance(arm, dict) for arm in binding["arms"]):
        return ["result_binding arms must be objects"], ""

    supporting = claim_support(assertion)
    issues, labels, cells, pairs, contexts = [], [], [], [], []
    descriptions = VERSUS.split(statement)
    for arm in binding["arms"]:
        label = decimal_text(arm.get("label") or "")
        labels.append(label.casefold())
        e = arm.get("evidence") or {}
        table = "table" in (e.get("locator") or {})
        cell = table_cell(e, source_text, supporting) if table else None
        quote = decimal_text(cell.value if cell else evidence_text(e))
        values = list(ARM_VALUE.finditer(quote))
        pair = (str(arm.get("events")), decimal_text(arm.get("percent") or "").replace(" ", ""))
        pairs.append(pair)
        cells.append(cell)
        if cell:
            contexts.append(f"{cell.row} {cell.header} {cell.value}")
            denominator = re.search(r"\bn\s*=\s*(\d[\d,]*)", cell.header, re.I)
            supported = re.match(re.escape(label) + r"(?!\w)", decimal_text(cell.header), re.I)
        else:
            denominator = re.search(r"\bof\s+(\d[\d,]*)", quote, re.I)
            supported = values and arm_label_matches(label, quote, values[0]) and quote in main
        described = False
        for clause in descriptions:
            matches = list(ARM_VALUE.finditer(clause))
            if len(matches) == 1 and arm_values(clause) == [pair] and arm_label_matches(label, clause, matches[0]):
                stated_total = re.search(r"\bof\s+(\d[\d,]*)", clause, re.I)
                described = not stated_total or stated_total[1] == arm.get("total")
                if described:
                    break
        if (not label or (table and cell is None) or not supported or len(values) != 1
                or arm_values(quote) != [pair] or not described
                or (denominator is not None and denominator[1] != arm.get("total"))
                or (denominator is None and arm.get("total") is not None)):
            issues.append(f"trial arm not supported by its source clause or table cell: {label}")
        try:
            events = int(pair[0].replace(",", ""))
            percent = float(pair[1].lstrip("<>"))
            total = arm.get("total")
            if not 0 <= percent <= 100 or events < 0 or (total is not None and not 0 <= events <= int(total.replace(",", ""))):
                raise ValueError
        except (TypeError, ValueError):
            issues.append(f"invalid trial arm counts: {label}")

    from_table = any(cells)
    if len(set(labels)) != len(labels):
        issues.append("trial arm labels must be distinct")
    if from_table:
        if (not all(cells) or len({cell.row_span for cell in cells}) != 1
                or len({cell.index for cell in cells}) != len(cells)
                or not all(contains(main, cell.row) for cell in cells)):
            issues.append("trial arms must identify distinct columns from the same anchored outcome row")
        elif arm_values(main) != [pairs[i] for i in sorted(range(len(cells)), key=lambda i: cells[i].index)]:
            issues.append("body or table evidence does not match the trial arms in source order")
    effect = binding.get("effect")
    if effect:
        e = effect.get("evidence") or {}
        table = "table" in (e.get("locator") or {})
        cell = table_cell(e, source_text, supporting) if table else None
        quote = decimal_text(cell.value if cell else evidence_text(e))
        measure = decimal_text(effect.get("measure") or "")
        expected = {key: decimal_text(effect[key]) if key in effect else None
                    for key in ("estimate", "level", "lower", "upper", "p")}
        actual = effect_values(quote, measure, cell.header if cell else "") if measure else {}
        described = effect_values(statement, measure) if measure else {}
        expected["percent"] = actual.get("percent")
        if (not measure or actual != expected or described != expected
                or (table and (cell is None or not from_table or any(a is None or a.row_span != cell.row_span for a in cells)))
                or (not table and quote not in main)):
            issues.append("effect estimate, CI or p value differs from source")
        if cell:
            contexts.append(f"{cell.header} {cell.value}")
    return issues, " ".join(contexts)


def claim_support(assertion):
    """Return located supporting evidence usable to establish a claim."""
    return [e for e in assertion.get("supporting_evidence") or [] if not e.get("context_only")]


def reported_statistics(text):
    """Map explicitly reported values to mean/median labels; allow either when both occur."""
    by_value = {}
    for english, chinese, value in REPORTED_STATISTIC.findall(text):
        label = "median" if (english or chinese).lower() in {"median", "中位数", "中位值"} else "mean"
        by_value.setdefault(value, set()).add(label)
    return by_value


def claim_differences(assertion, source_text):
    ev = assertion["evidence"]
    quote = normalized_quote(ev)
    if quote is None:
        return ["invalid character-level source normalization"]
    if not quote:
        return []
    qualifiers = assertion.get("qualifiers") or {}
    statement = compact(assertion.get("text") or "")
    decimal_style = assertion.get("claim_type") != "definition" and (
        assertion.get("numeric_convention") == "middle_dot_decimal" or bool(assertion.get("result_binding")))
    if decimal_style:
        statement = re.sub(r"(?<=\d)·(?=\d)", ".", statement)
        quote = re.sub(r"(?<=\d)·(?=\d)", ".", quote)
    supporting = claim_support(assertion)
    table = table_context(quote, ev, source_text, supporting)
    if table == "":
        return ["table row and column could not be uniquely verified against the source header"]
    main = table or compact(quote)
    controlling = compact(assertion.get("controlling_quote") or "")
    issues, bound_context = binding_issues(assertion, source_text)
    if table:
        cell = table_cell(ev, source_text, supporting)
        group = re.compile(r"(.+?)\s*\(n\s*=\s*\d[\d,]*\)$", re.I)
        other_groups = [match[1] for heading in cell.headers if heading != cell.header
                        if (match := group.fullmatch(normalized(heading)))]
        if group.fullmatch(normalized(cell.header)) and any(contains(statement, other) for other in other_groups):
            issues.append("claim names a different trial group from the selected column")
    deadline_context = table_deadline_context(ev, source_text, supporting, cell) if table else ""
    source = " ".join(filter(None, (main, controlling, deadline_context,
                                    decimal_text(bound_context) if decimal_style else bound_context)))
    qualifier_source = compact(source + " " + " ".join(normalized_quote(e) or evidence_text(e)
                                                         for e in supporting))
    result_scope, shared = main, ""
    if table is None and not assertion.get("result_binding"):
        result_scope, shared, units_context, scope_issues = result_group_scope(
            main, statement, assertion.get("subject") or "")
        if units_context:
            source += " " + units_context
        issues.extend(scope_issues)
    issue = formula_issue(assertion, quote)
    if issue:
        issues.append(issue)
    unsupported_splits = data_splits(statement) - data_splits(qualifier_source)
    if unsupported_splits:
        issues.append(f"dataset split absent from evidence: {', '.join(sorted(unsupported_splits))}")
    directed_scope = f"{result_scope} {shared}"
    if assertion.get("claim_type") in {"result", "observation"}:
        source_stats = reported_statistics(qualifier_source)
        for value, labels in reported_statistics(statement).items():
            if value in source_stats and labels - source_stats[value]:
                issues.append(f"reported mean or median for {value} differs from evidence")
    direction = (bool(INCREASE.search(directed_scope)), bool(DECREASE.search(directed_scope)))
    for wording in (statement, compact(assertion.get("predicate") or "")):
        claimed = (bool(INCREASE.search(wording)), bool(DECREASE.search(wording)))
        if direction in ((True, False), (False, True)) and claimed == direction[::-1]:
            issues.append("direction reversed relative to evidence")
            break
    visual = assertion.get("formula_evidence")
    formula = compact(visual["transcription"]) if visual and not issue else ""
    comparison_source = formula if inequalities(formula) else source
    if inequalities(statement) - inequalities(comparison_source):
        issues.append("comparison sign or threshold differs from evidence")
    claim_fields = [statement] + [compact(assertion.get(key) or "") for key in ("subject", "predicate", "object")]
    claim_fields.extend(compact(v) for v in qualifiers.values() if v is not None and not isinstance(v, (dict, list)))
    accepted_deadlines = [label for label, window in deadline_mentions(statement) if window in deadlines(source)]
    if assertion.get("claim_type") in {"result", "observation"} and not assertion.get("result_binding"):
        stated_counts = event_counts(statement)
        if table and (expected := table_count(cell)) and stated_counts and set(stated_counts) != {expected}:
            issues.append("event count or denominator differs from the selected cell and its sample size")
        pairs, window = count_deadlines(assertion, source_text)
        if (pairs and window and (stated_counts or table)
                and window not in deadlines(f"{statement} {qualifiers.get('timeframe') or ''}")):
            issues.append("retain the event count's source deadline and its inclusive or exclusive boundary")
    magnitude = compact(qualifiers["magnitude"]) if qualifiers.get("magnitude") is not None else ""
    unit = compact(qualifiers.get("unit") or "")
    if magnitude and unit:
        claim_fields.append(f"{magnitude} {unit}")
    measurements = set().union(*(measurements_in(field) for field in claim_fields))
    source_measurements = measurements_in(source + " " + formula)
    actual_numbers = {number for field in claim_fields for number in numeric_tokens(field)}
    actual_numbers.update(value for value, _ in measurements)
    source_numbers = numeric_tokens(source) | {value for value, _ in source_measurements}
    for label in accepted_deadlines:
        source_numbers.update(numeric_tokens(label))
        source_measurements.update(measurements_in(label))
    if assertion.get("formula_evidence") and not issue:
        source_numbers.update(numeric_tokens(assertion["formula_evidence"]["transcription"]))
    if assertion.get("claim_type") == "definition":
        source_numbers.update(numeric_tokens(qualifier_source))
    for key in ("population", "condition", "timeframe", "metric", "comparator"):
        value = qualifiers.get(key)
        if value and contains(qualifier_source, value):
            source_numbers.update(numeric_tokens(compact(value)))
    absent = actual_numbers - source_numbers
    if absent:
        issues.append(f"numbers absent from evidence: {', '.join(sorted(absent))}")
    for value, measure_unit in sorted(measurements - source_measurements):
        issues.append(f"measurement not supported: {value} {measure_unit}")
    subject_measurements = measurements_in(result_scope)
    scope_source = source if result_scope == main else f"{directed_scope} {controlling}"
    scope_markers = SCOPE.findall(scope_source)
    numeric_conditions = measurements_in(" ".join(scope_markers))
    if result_scope != main:
        scope_numbers = {number for marker in scope_markers for number in numeric_tokens(marker)}
        scope_numbers.update(numeric_tokens(shared))
        subject_numbers = numeric_tokens(result_scope) | {value for value, _ in subject_measurements}
        unbound = (actual_numbers & source_numbers) - subject_numbers - scope_numbers
        unbound -= numeric_tokens(assertion.get("subject") or "")
        unbound -= numeric_tokens(qualifiers.get("comparator") or "")
        claim_dates, _ = date_mentions(statement)
        source_dates, _ = date_mentions(source)
        unbound -= {str(value) for date in claim_dates & source_dates for value in date if value}
        if unbound:
            issues.append(f"values do not occur with the claimed subject: {', '.join(sorted(unbound))}")
    result_measurements = subject_measurements - numeric_conditions
    for level in re.findall(r"(\d+(?:\.\d+)?)\s*%\s*(?:CI|confidence interval)", main, re.I):
        result_measurements.discard((level, "%"))
    if assertion.get("claim_type") == "result" and len(result_measurements) == 1:
        missing = result_measurements - measurements
        if missing:
            value, unit = next(iter(missing))
            issues.append(f"reported result missing from claim: {value} {unit}")
    if magnitude and unit:
        pair = rf"(?<![A-Za-z0-9_.]){re.escape(magnitude)}\s*-?\s*{re.escape(unit)}(?![A-Za-z0-9_/])"
        if not re.search(pair, result_scope):
            issues.append(f"value/unit pair not supported for subject: {magnitude} {unit}")

    for key in ("population", "condition", "timeframe", "metric", "comparator"):
        value = qualifiers.get(key)
        matching_timeframe = key == "timeframe" and bool(deadlines(f"{value} by {value}") & deadlines(source))
        if value and not matching_timeframe and not contains(qualifier_source, value):
            issues.append(f"{key} absent from evidence: {value}")
    claim_scope = " ".join([statement] + [compact(qualifiers.get(key) or "")
                                        for key in ("condition", "timeframe", "population", "comparator")])
    for marker in scope_markers:
        marker = re.sub(r"\s*\((?:Figure|Table|Fig\.)\s+[^()]+\)$", "", marker, flags=re.I)
        value = re.sub(r"^(?:at|with|after|for|over|relative to|compared (?:with|to))\s+", "", marker,
                       flags=re.I).strip()
        if not contains(claim_scope, value):
            issues.append(f"missing scope: {marker}")
    if bool(NEGATION.search(source.lower())) != bool(NEGATION.search(statement.lower())):
        issues.append("negation differs between claim and evidence")
    if qualifiers.get("negated") is not None and qualifiers["negated"] != bool(NEGATION.search(statement.lower())):
        issues.append("negated qualifier disagrees with claim")
    association = r"\bassociated with\b|相关"
    if bool(re.search(association, source, re.I)) != bool(re.search(association, statement, re.I)):
        issues.append("association wording differs between claim and evidence")
    source_hedges = hedge_kinds(source)
    claim_hedges = hedge_kinds(statement)
    if source_hedges != claim_hedges:
        issues.append(f"hedging differs: evidence {sorted(source_hedges)}, claim {sorted(claim_hedges)}")
    if source_hedges and assertion.get("confidence") == "high":
        issues.append("hedged evidence requires medium or low confidence")
    return issues
