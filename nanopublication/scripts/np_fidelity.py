"""Deterministic checks for common changes in meaning during claim extraction."""
import math
import re

from np_text import normalized, evidence_text


DECIMAL = r"[+\-−]?(?:\d+(?:,\d{3})*(?:[.·]\d+)?|[.·]\d+)(?:[eE][+\-−]?\d+)?"
NUMBER = re.compile(rf"(?<![A-Za-z0-9_.]){DECIMAL}(?![A-Za-z0-9_]|\.\d|,\d{{3}})")
FORMULA_NUMBER = re.compile(r"(?<![0-9.])[+\-−]?\d+\.\d+(?:[eE][+\-−]?\d+)?")
UNIT = r"(?:%|°\s*[CF]|mg/kg|µg/kg|μg/kg|ug/kg|kg|mg|µg|μg|ug|ng|g|mL|ml|mm|cm|km|m|mM|µM|μM|uM|nM|ms|days?|hours?|seconds?|BLEU|fold)"
MEASUREMENT = re.compile(rf"(?<![A-Za-z0-9_.])({DECIMAL}(?:\s*[-–]\s*{DECIMAL})?)\s*[-–]?\s*({UNIT})(?![A-Za-z0-9_]|\.\d)", re.I)
INCREASE = re.compile(r"\b(?:increas(?:e|es|ed|ing)|rose)\b|上升|增加|升高|提高", re.I)
DECREASE = re.compile(r"\b(?:decreas(?:e|es|ed|ing)|fell)\b|下降|减少|降低", re.I)
INEQUALITY = re.compile(rf"(<=|>=|≤|≥|<|>)\s*({DECIMAL})")
NEGATION = re.compile(r"\b(?:no|not(?!\s+only\b)|never|without|neither|failed to)\b|并未|没有|无显著|不显著")
HEDGE = re.compile(r"\b(?:may(?!\s+(?:\d{4}\b|\d{1,2}(?:,|\s+\d{4})))|might|could|can|suggest(?:s|ed)?|likely|possibly|potentially|appear(?:s|ed)?)\b|可能|提示|或许|相关", re.I)
DATA_SPLIT = re.compile(r"\b(train(?:ing)?|test|validation)[\s-]+(?:data(?:set)?s?|sets?|examples?|samples?|inputs?)\b", re.I)
LAYOUT_MATH = re.compile(r"[√¹²³⁴⁵⁶⁷⁸⁹⁰½⅓¼]|\\(?:sqrt|frac)\b")
SCOPE = re.compile(
    rf"\b(?:only (?:when|if|in|under)\s+[^,.;]+|in (?:vitro|vivo)|"
    rf"(?:relative to|compared (?:with|to))\s+[^,.;()]+(?:\([^()]*\)[^,.;()]*)?|"
    rf"(?:at|with|after|for|over)\s+{NUMBER.pattern}\s*{UNIT}(?!\w))",
    re.I,
)
CLAUSE = re.compile(r"(?<=[.!?])\s+(?=[A-Z])|[,，]\s+|[;；]\s*|\s+(?:and|but|while|whereas|versus|vs\.?)\s+", re.I)
PAIRED = re.compile(
    rf"^(?P<first>.+?)\s+and\s+(?P<second>.+?)\s+"
    rf"(?:scored|reported|reached|achieved|were|had)\s+(?P<left>{DECIMAL})\s+"
    rf"(?:(?P<left_unit>{UNIT})\s+)?and\s+(?P<right>{DECIMAL})\s*(?P<right_unit>{UNIT})?"
    rf"\s*,?\s*respectively\b", re.I,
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


def inequalities(phrase):
    return {(op.replace("≤", "<=").replace("≥", ">="), number)
            for op, number in INEQUALITY.findall(phrase)}


def numeric_tokens(phrase):
    phrase = re.sub(r"(?<=\d)·(?=\d)", ".", compact(phrase))
    return {value.lstrip("+") for value in set(NUMBER.findall(phrase)) | set(FORMULA_NUMBER.findall(phrase))}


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
    return None


def table_context(quote, evidence, text, supporting=None):
    """Resolve a table cell. An empty string signals an unresolved structured table."""
    locator = evidence.get("locator") or {}
    table = locator.get("table") or {}
    offset = locator.get("char_offset")
    if not table.get("column") or not table.get("row") or not offset:
        return None
    start = text.rfind("\n", 0, offset[0]) + 1
    end = text.find("\n", offset[1] - 1)
    lines = text[start:end if end >= 0 else len(text)].splitlines()
    markdown = bool(lines and lines[0].lstrip().startswith("|"))

    def cells(line):
        line = line.strip()
        if markdown:
            return [v.strip() for v in line.strip("|").split("|")] if line.startswith("|") else []
        return re.split(r"(?: {2,}|\t+)", line)

    if "headers" in table:
        headers = table["headers"]
        if (not isinstance(headers, list) or any(not isinstance(header, str) or not header.strip() for header in headers)
                or len(headers) != len(set(headers)) or table["column"] not in headers):
            return ""
        for item in supporting or []:
            header_locator = item.get("locator") or {}
            span = header_locator.get("char_offset")
            if (header_locator.get("page") != locator.get("page") or not span
                    or not 0 <= span[0] < span[1] <= start or text[span[0]:span[1]] != item["quote"]
                    or compact(item["quote"]) != compact(" ".join(headers))):
                continue
            preceding_rows = [cells(line) for line in text[span[1]:start].splitlines() if line.strip()]
            if any(len(row) != len(headers) for row in preceding_rows) or len(lines) != 1:
                continue
            row = cells(lines[0])
            if len(row) != len(headers) or row[0] != table["row"]:
                continue
            occurrence = 1 + sum(other[0] == row[0] for other in preceding_rows)
            if table.get("row_occurrence", occurrence) != occurrence:
                continue
            value = row[headers.index(table["column"])]
            if contains(compact(quote), value):
                return compact(f"{row[0]} {value} {table['column']}")
        return ""

    rows = [cells(line) for line in lines]
    while start > 0:
        previous = text.rfind("\n", 0, start - 1) + 1
        row = cells(text[previous:start - 1])
        if len(row) < 2:
            break
        rows.insert(0, row)
        start = previous
    if not rows or not (markdown or any(len(row) >= 2 for row in rows)):
        # Some PDF text layers serialize every cell onto its own line.
        for item in supporting or []:
            header = [line.strip() for line in item["quote"].splitlines() if line.strip()]
            if header and re.match(r"^Table\s+\d+", header[0], re.I):
                header = header[1:]
            if table["column"] not in header:
                continue
            column = header.index(table["column"])
            cells_in_quote = [line.strip() for line in quote.splitlines() if line.strip()]
            if len(cells_in_quote) == len(header) and cells_in_quote[0] == table["row"]:
                return compact(f"{cells_in_quote[0]} {cells_in_quote[column]} {table['column']}")
        return None
    if len(rows) < 2 or any(len(row) < 2 for row in rows):
        return ""
    header, *body = rows
    columns = [i for i, cell in enumerate(header) if compact(cell) == compact(table["column"])]
    matches = [row for row in body if compact(row[0]) == compact(table["row"])
               and contains(compact(quote), row[0])]
    # The main quote's offset already selects one occurrence of a repeated row label.
    matches = [row for row in matches if all(contains(compact(quote), cell) for cell in row)]
    if len(columns) == 1 and len(matches) == 1 and len(matches[0]) == len(header):
        row = matches[0]
        cell = row[columns[0]]
        if contains(compact(quote), cell):
            heading = header[columns[0]]
            unit = re.search(r"\(([^()]+)\)\s*$", heading)
            return compact(f"{row[0]} {cell} {unit[1] if unit else ''} {heading}")
    return ""


def binding_issues(assertion):
    """Bind each trial arm and interval to its own located source passage."""
    binding = assertion.get("result_binding")
    if binding is None:
        arm_pattern = rf"{DECIMAL}\s*\(\s*{DECIMAL}\s*%\s*\)\s*of\s*{DECIMAL}"
        if (assertion.get("claim_type") == "result"
                and len(re.findall(arm_pattern, compact(assertion.get("text") or ""))) >= 2):
            return ["two-arm event comparison needs result_binding"]
        return []
    if not isinstance(binding, dict) or not isinstance(binding.get("arms"), list) or len(binding["arms"]) < 2:
        return ["result_binding needs at least two arms"]
    issues, labels = [], []
    main = re.sub(r"(?<=\d)·(?=\d)", ".", compact(evidence_text(assertion["evidence"])))
    for arm in binding["arms"]:
        label = arm.get("label") or ""
        labels.append(label)
        quote = re.sub(r"(?<=\d)·(?=\d)", ".", compact(evidence_text(arm.get("evidence") or {})))
        # A single arm's fragment cannot span the comparator separator.
        pattern = rf"(?P<events>{DECIMAL})\s*\(\s*(?P<percent>{DECIMAL})\s*%\s*\)\s*of\s*(?P<total>{DECIMAL})\s+(?P<label>.+)"
        match = re.fullmatch(pattern, quote, re.I)
        if (not match or re.search(r"\b(?:versus|vs)\b", quote, re.I)
                or not label or not contains(match["label"] if match else "", label)
                or any(str(arm.get(k)) != (match[k] if match else None) for k in ("events", "total", "percent"))
                or quote not in main or not contains(re.sub(r"(?<=\d)·(?=\d)", ".", assertion.get("text", "")), quote)):
            issues.append(f"trial arm not supported by its source clause: {label}")
        try:
            events, total, percent = (float(arm[k]) for k in ("events", "total", "percent"))
            if total <= 0 or not 0 <= events <= total or not 0 <= percent <= 100:
                raise ValueError
        except (KeyError, TypeError, ValueError):
            issues.append(f"invalid trial arm counts: {label}")
        if label and not contains(compact(assertion.get("text", "")), label):
            issues.append(f"trial arm label missing from claim: {label}")
    if len(set(labels)) != len(labels):
        issues.append("trial arm labels must be distinct")
    effect = binding.get("effect")
    if effect:
        quote = re.sub(r"(?<=\d)·(?=\d)", ".", compact(evidence_text(effect.get("evidence") or {})))
        measure = effect.get("measure") or ""
        pattern = (rf"{re.escape(measure)}\s+(?P<estimate>{DECIMAL})\s*"
                   rf"[\[(](?P<level>{DECIMAL})\s*%\s*CI\s+(?P<lower>{DECIMAL})"
                   rf"\s*[-–−]\s*(?P<upper>{DECIMAL})[\])]\s*;\s*p\s*=\s*(?P<p>{DECIMAL})")
        match = re.search(pattern, quote, re.I) if measure else None
        if (not match or quote not in main or not contains(re.sub(r"(?<=\d)·(?=\d)", ".", assertion.get("text", "")), quote)
                or any(str(effect.get(k)) != (match[k] if match else None)
                       for k in ("estimate", "level", "lower", "upper", "p"))):
            issues.append("effect estimate, CI or p value differs from source")
    return issues


def claim_differences(assertion, source_text):
    ev = assertion["evidence"]
    quote = evidence_text(ev)
    if not quote:
        return []
    qualifiers = assertion.get("qualifiers") or {}
    statement = compact(assertion.get("text") or "")
    decimal_style = assertion.get("claim_type") != "definition" and (
        assertion.get("numeric_convention") == "middle_dot_decimal" or bool(assertion.get("result_binding")))
    if decimal_style:
        statement = re.sub(r"(?<=\d)·(?=\d)", ".", statement)
        quote = re.sub(r"(?<=\d)·(?=\d)", ".", quote)
    table = table_context(quote, ev, source_text, assertion.get("supporting_evidence"))
    if table == "":
        return ["table row and column could not be uniquely verified against the source header"]
    main = table or compact(quote)
    controlling = compact(assertion.get("controlling_quote") or "")
    source = " ".join(filter(None, (main, controlling)))
    qualifier_source = compact(source + " " + " ".join(evidence_text(e) for e in assertion.get("supporting_evidence") or []))
    result_scope = main
    clauses = CLAUSE.split(re.sub(r"\b[A-Z][a-z]+ \d{1,2}, \d{4}\b", lambda m: m[0].replace(",", ""), main))
    result_clauses = [clause for clause in clauses if NUMBER.search(clause)]
    subject_clauses = [clause for clause in result_clauses if contains(clause, assertion.get("subject") or "")]
    pairing = PAIRED.search(main)
    if pairing:
        # In ordered parallel lists the last unit can apply to both values.
        left_unit = pairing["left_unit"] or pairing["right_unit"] or ""
        right_unit = pairing["right_unit"] or pairing["left_unit"] or ""
        pairs = [f"{pairing['left']} {left_unit}".strip(), f"{pairing['right']} {right_unit}".strip()]
        source += " " + " ".join(pairs)
        matched = [value for label, value in zip(("first", "second"), pairs)
                   if contains(pairing[label], assertion.get("subject") or "")]
        if len(matched) == 1:
            result_scope = matched[0]
    elif table is None and "respectively" not in main.lower() and len(result_clauses) > 1 and len(subject_clauses) == 1:
        result_scope = subject_clauses[0]

    issues = binding_issues(assertion)
    if assertion.get("result_binding"):
        result_scope = main
    issue = formula_issue(assertion, quote)
    if issue:
        issues.append(issue)
    unsupported_splits = data_splits(statement) - data_splits(qualifier_source)
    if unsupported_splits:
        issues.append(f"dataset split absent from evidence: {', '.join(sorted(unsupported_splits))}")
    direction = (bool(INCREASE.search(result_scope)), bool(DECREASE.search(result_scope)))
    for wording in (statement, compact(assertion.get("predicate") or "")):
        claimed = (bool(INCREASE.search(wording)), bool(DECREASE.search(wording)))
        if direction in ((True, False), (False, True)) and claimed == direction[::-1]:
            issues.append("direction reversed relative to evidence")
            break
    if inequalities(statement) - inequalities(source):
        issues.append("comparison sign or threshold differs from evidence")
    claim_fields = [statement] + [compact(assertion.get(key) or "") for key in ("subject", "predicate", "object")]
    claim_fields.extend(compact(v) for v in qualifiers.values() if v is not None and not isinstance(v, (dict, list)))
    magnitude = compact(qualifiers["magnitude"]) if qualifiers.get("magnitude") is not None else ""
    unit = compact(qualifiers.get("unit") or "")
    if magnitude and unit:
        claim_fields.append(f"{magnitude} {unit}")
    measurements = {measurement for field in claim_fields for measurement in MEASUREMENT.findall(field)}
    source_measurements = set(MEASUREMENT.findall(source))
    actual_numbers = {number for field in claim_fields for number in numeric_tokens(field)}
    actual_numbers.update(value for value, _ in measurements)
    source_numbers = numeric_tokens(source) | {value for value, _ in source_measurements}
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
    subject_measurements = set(MEASUREMENT.findall(result_scope))
    numeric_conditions = set(MEASUREMENT.findall(" ".join(SCOPE.findall(source))))
    if result_scope != main:
        scope_numbers = {number for marker in SCOPE.findall(source) for number in numeric_tokens(marker)}
        subject_numbers = numeric_tokens(result_scope) | {value for value, _ in subject_measurements}
        unbound = (actual_numbers & source_numbers) - subject_numbers - scope_numbers
        unbound -= numeric_tokens(assertion.get("subject") or "")
        unbound -= numeric_tokens(qualifiers.get("comparator") or "")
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
        pair = rf"(?<![A-Za-z0-9_.]){re.escape(magnitude)}\s*-?\s*{re.escape(unit)}(?![A-Za-z0-9_])"
        if not re.search(pair, result_scope):
            issues.append(f"value/unit pair not supported for subject: {magnitude} {unit}")

    for key in ("population", "condition", "timeframe", "metric", "comparator"):
        value = qualifiers.get(key)
        if value and not contains(qualifier_source, value):
            issues.append(f"{key} absent from evidence: {value}")
    claim_scope = " ".join([statement] + [compact(qualifiers.get(key) or "")
                                        for key in ("condition", "timeframe", "population", "comparator")])
    for marker in SCOPE.findall(source):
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
    source_hedges = {word.lower() for word in HEDGE.findall(source)}
    claim_hedges = {word.lower() for word in HEDGE.findall(statement)}
    if source_hedges != claim_hedges:
        issues.append(f"hedging differs: evidence {sorted(source_hedges)}, claim {sorted(claim_hedges)}")
    if source_hedges and assertion.get("confidence") == "high":
        issues.append("hedged evidence requires medium or low confidence")
    return issues
