"""Shared source-preserving checks used by preparation and validation."""
import re


def expected_sections(skeleton):
    metadata = skeleton.get("metadata") or {}
    paper_title = re.sub(r"\W+", "", str(metadata.get("title") or metadata.get("detected_title") or "")).casefold()
    sections = skeleton.get("sections", [])
    parent_ids = {section.get("parent") for section in sections if section.get("parent")}
    blocks = {block["bid"]: block for block in skeleton.get("blocks", [])}

    def is_title(section):
        title = re.sub(r"\W+", "", section.get("title", "")).casefold()
        return len(title) > 30 and (
            title == paper_title or (title in paper_title and section.get("page_start", 1) <= 2)
        )

    def is_container(section):
        if section.get("is_container"):
            return True
        if section.get("sid") not in parent_ids:
            return False
        text_chars = sum(
            len(blocks[bid].get("text", "")) for bid in section.get("block_ids", [])
            if bid in blocks and blocks[bid].get("kind") not in ("heading", "artifact", "figure_text", "footnote")
        )
        return text_chars < 25

    expected = []
    after_back_matter = False
    for section in sections:
        title = section.get("title", "").strip()
        if re.match(r"^(references|bibliography|参考文献|acknowledg|致谢)", title, re.I):
            after_back_matter = True
            continue
        if after_back_matter and re.fullmatch(r"supplementary materials?", title, re.I):
            continue
        if section.get("sid") != "s0" and not is_container(section) and not is_title(section):
            expected.append(section)
    return expected


def section_alignment_issue(skeleton, body_sections):
    if skeleton.get("heading_method") == "none":
        return "no headings detected (heading_method=none); section alignment is unverified"
    if not body_sections:
        return "no content-bearing body sections detected; section alignment is unverified"
    return None


def decimal_text(text):
    # Keep a multiplication followed by an exponent, including PDF-spaced exponents.
    return re.sub(r"(?<=\d)\s*[·∙]\s*(?=\d)(?!10\s*(?:\^\s*|[+−-]\s*|\s)\d)", ".", text)


def asset_index(skeleton):
    assets = {f["fid"]: f for f in skeleton.get("figures", [])}
    for table in skeleton.get("tables", []):
        tid = table["tid"]
        assets[tid] = {**assets.get(tid, {}), **table, "fid": tid, "kind": "table"}
    return assets



def quantitative_tokens(text):
    text = decimal_text(str(text))
    # Equation labels and confidence levels do not denote outcome measurements.
    text = re.sub(r"\(\d+\.\d+\)|(?:90|95|99)\s*%\s*(?:CI|置信)", "", text, flags=re.I)
    return re.findall(r"(?<![\w.])[+-]?\d+\.\d+(?![\w.])|(?<![\w.])\d+\s*[%‰]", text)


_MEAS_NUMBER = r"[+−-]?(?:\d+(?:\.\d+)?|\.\d+)(?:[eE][+-]?\d+)?"
_MEAS_UNIT = r"个百分点|百分点|百分比|毫秒|微秒|小时|分钟|%|‰|µs|μs|ms|ns|mV|mA|mM|mm|mg|nm|eV|kPa|MPa|GHz|MHz|Hz|K|V|Å|hours?|minutes?|seconds?|percentage points?|h|s"
_MEAS = re.compile(r"(?<![A-Za-z0-9_.])("+_MEAS_NUMBER+r")(?:\s*(±|–|至|到|\bto\b|-)\s*("+_MEAS_NUMBER+r"))?\s*("+_MEAS_UNIT+r")(?![A-Za-z])")
_OUTCOMES = (r"mortality|death|死亡",r"pneumonia|肺炎",r"hyperglyc|高血糖",r"accuracy|准确率",r"latency|延迟",r"\bRMSE\b|均方根误差",r"\bBLEU\b",r"\bF1\b")


def answer_quantity_issues(answer):
    """Read physical measurements and intervals from the answer before checking its records."""
    from decimal import Decimal, InvalidOperation
    def number(x):
        try:
            return Decimal(str(x).strip().replace("−","-"))
        except InvalidOperation:
            return None
    aliases={"微秒":"μs","µs":"μs","毫秒":"ms","小时":"h","hour":"h","hours":"h",
             "分钟":"min","minute":"min","minutes":"min","seconds":"s","second":"s",
             "percentage point":"百分点","percentage points":"百分点","个百分点":"百分点","百分比":"%"}
    def unit(x):
        return aliases.get(x,x)
    text=decimal_text(str(answer.get("answer","")))
    text=re.sub(r"(?:90|95|99)\s*%\s*(?=CI|置信)", "", text, flags=re.I)
    quantities=[q for q in answer.get("quantities") or [] if isinstance(q,dict)]
    if answer.get("value") is not None:
        quantities.append(answer)
    required=[]
    for hit in _MEAS.finditer(text):
        if hit[4]=="K" and not re.search(r"温度|开尔文|temperature|kelvin",text[max(0,hit.start()-45):hit.end()+25],re.I):
            continue
        if re.match(r"\s*(?:/\s*[A-Za-z]|(?:cm|m|mol|kg)[⁻−^-])",text[hit.end():]):
            continue  # The complete compound unit requires table/prose review.
        for v in (hit[1],hit[3]):
            if v is not None:
                required.append((v,unit(hit[4]),hit.start()))
        margin=re.match(r"\s*±\s*("+_MEAS_NUMBER+r")(?![.\d])",text[hit.end():])
        if margin: required.append((margin[1],unit(hit[4]),hit.start()))
    # Dimensionless estimates and confidence intervals with explicit metric labels.
    metric_re=r"(?i:\b(?:RR|OR|HR|RMSE|BLEU|F1|KIE)\b|率比|风险比|比值比|置信区间|\bCI\b|(?<![A-Za-z])p(?=\s*=))"
    for hit in re.finditer(metric_re+r"\s*(?:为|是|was|of|=|:|：)?\s*[\[(]?\s*("+_MEAS_NUMBER+r")(?:\s*(?:±|–|至|到|to|-)\s*("+_MEAS_NUMBER+r"))?",text):
        for v in hit.groups():
            if v is not None: required.append((v,"",hit.start()))
    for hit in re.finditer(r"(?<![A-Za-z0-9./])(\d+)\s*/\s*(\d+)(?![A-Za-z0-9./])",text):
        nearby=text[max(0,hit.start()-48):hit.end()+35]
        if re.search(r"patients?|participants?|subjects?|events?|\bdeaths?\b|受试者|患者|死亡|例数|病例|组",nearby,re.I):
            required.extend((v,"",hit.start()) for v in hit.groups())
    issues=[]
    for v,u,pos in required:
        def has_value(q):
            value=q.get("value")
            if number(value)==number(v): return True
            values=value if isinstance(value,list) and len(value)==2 else []
            if isinstance(value,str):
                span=re.fullmatch(r"\s*("+_MEAS_NUMBER+r")\s*(?:to|–|至|-)\s*("+_MEAS_NUMBER+r")\s*",value)
                if span: values=span.groups()
            return any(number(t)==number(v) for t in values)
        matching=[q for q in quantities if has_value(q)]
        if u:
            def matches_unit(q):
                label=str(q.get("unit") or "").strip()
                if label:
                    head=re.match(r"("+_MEAS_UNIT+r")\s*(?:[（(]|每日|\bper day\b)",label)
                    return unit(label)==u or bool(head and unit(head[1])==u)
                # Older drafts used a single scalar answer.value; its own
                # matched passage can fully specify that scalar's printed unit.
                return q is answer and any(unit(m[4])==u and number(v) in [number(m[1]),number(m[3])]
                    for ev in q.get("evidence") or [] if isinstance(ev,dict) and ev.get("quote_matched")
                    for m in _MEAS.finditer(decimal_text(str(ev.get("quote","")))))
            matching=[q for q in matching if matches_unit(q)]
        context=re.split(r"[。；;\n]",text[:pos])[-1]
        outcomes=[rx for rx in _OUTCOMES if re.search(rx,context,re.I)]
        if len(outcomes)==1 and matching:
            def aligns(q):
                label=str(q.get("metric",""))+" "+str(q.get("source_row",""))
                known=[rx for rx in _OUTCOMES if re.search(rx,label,re.I)]
                snippets=" ".join(str(e.get("quote","")) for e in q.get("evidence") or [] if isinstance(e,dict))
                cited=[rx for rx in _OUTCOMES if re.search(rx,snippets,re.I)]
                return (not known or outcomes[0] in known) and (not cited or outcomes[0] in cited)
            if not any(aligns(q) for q in matching):
                issues.append(f"answer measurement {v} {u} is assigned to a different endpoint in quantities")
                continue
        if matching:
            # Reject an explicit unit conflict at the cited value. Tables can
            # supply units through their column headings instead of the cell.
            source_units=set()
            for q in matching:
                for ev in q.get("evidence") or []:
                    if isinstance(ev,dict):
                        for match in _MEAS.finditer(decimal_text(str(ev.get("quote","")))):
                            if number(v) in [number(match[1]),number(match[3])]:
                                source_units.add(unit(match[4]))
            if u and source_units and u not in source_units:
                issues.append(f"answer measurement {v} {u} conflicts with the unit beside its cited value")
            continue
        # Derived values have no source row; verify a displayed calculation on supported operands.
        calc=re.search(r"("+_MEAS_NUMBER+r")\s*([+−×/÷-])\s*("+_MEAS_NUMBER+r")\s*=\s*$",text[:pos])
        if calc and all(any(number(q.get("value"))==number(op) for q in quantities) for op in (calc[1],calc[3])):
            a,b=number(calc[1]),number(calc[3])
            operations={"+":lambda:a+b,"−":lambda:a-b,"-":lambda:a-b,"×":lambda:a*b,"/":lambda:a/b,"÷":lambda:a/b}
            if (b or calc[2] not in "/÷") and operations[calc[2]]()==number(v):
                continue
        problem=f"answer measurement {v} {u} needs its own matching value and unit with evidence".strip()
        if problem not in issues: issues.append(problem)
    return issues


def table_quantity_issues(quantity, skeleton, evidence, normalize, numeric_check):
    """Bind a numeric claim to an actual row and named column in an extracted table."""
    anchors = {e.get("anchor") for e in evidence if e.get("quote_matched")}
    tables = [t for t in skeleton.get("tables", []) if anchors.intersection(t.get("part_anchors") or [t.get("anchor")])]
    if not tables:
        return []
    row_label = quantity.get("source_row")
    column_label = quantity.get("source_column")
    if not row_label and not column_label:
        # Accept only explicitly labelled coordinates. The cell must still match below.
        labels = re.search(r"\(([^(),]+?) row,\s*([^(),]+?) column\)\s*$", str(quantity.get("metric") or ""), re.I)
        if labels:
            row_label, column_label = (value.strip() for value in labels.groups())
    if not row_label or not column_label:
        return ["table quantity needs source_row and source_column"]
    wanted_row = normalize(str(row_label)).casefold()
    wanted_column = normalize(str(column_label))
    label_pattern = "(?i:" + r"[ \0]+".join(re.escape(word) for word in wanted_column.split()) + ")"
    unit = normalize(str(quantity.get("unit") or ""))
    if unit:
        # A shorter column label can omit an explicit, matching unit suffix.
        label_pattern += r"(?: \(" + re.escape(unit) + r"\))?"
    header_pattern = re.compile(r"(?:^|\0)" + label_pattern + r"(?:\0|$)")
    for table in tables:
        rows = table.get("rows") or []
        width = max(map(len, rows), default=0)
        for row_index, row in enumerate(rows):
            if len(row) != width:
                continue
            for column, cell in enumerate(row):
                # Grouped tables can have a category before the row's actual label.
                if not any(normalize(str(label)).casefold() == wanted_row for label in row[:column]):
                    continue
                # The header may span several rows. Use text above the selected row.
                header_cells = (
                    normalize(str(r[column]))
                    for r in rows[:row_index] if len(r) == width
                )
                # A complete header cell or a concatenated multi-row label
                # matches. Prefixes can identify a different model column.
                header = "\0".join(filter(None, header_cells))
                if not header_pattern.search(header):
                    continue
                errors, _ = numeric_check({**quantity, "review": "supported"},
                                          [{"quote_matched": True, "quote": str(cell)}], {})
                if not errors:
                    quantity.setdefault("source_row", row_label)
                    quantity.setdefault("source_column", column_label)
                    return []
    return ["table value does not match the selected source row and column"]


def review_checks(draft, blocks, has_quote, quote_text):
    """Check explicit visual transcriptions without claiming automated math equivalence."""
    issues = []
    for index, item in enumerate(draft.get("formula_checks") or []):
        label = f"formula_check:{index + 1}"
        if not isinstance(item, dict):
            issues.append(f"{label} must be an object")
            continue
        anchor = item.get("anchor")
        block = blocks.get(anchor, {})
        source = item.get("source_transcription", "")
        target = item.get("used_transcription", "")
        image_path = item.get("image_path", "")
        import os
        if not block or not source or not target:
            issues.append(f"{label} needs anchor and both transcriptions")
        elif quote_text(source) != quote_text(target):
            issues.append(f"{label} transcription differs from the reviewed source")
        answer = next((a for a in draft.get("answers", []) if a.get("qid") == item.get("qid")), None)
        if answer is not None and target and re.sub(r"\s+", "", quote_text(target)) not in re.sub(r"\s+", "", quote_text(str(answer.get("answer", "")))):
            issues.append(f"{label} reviewed transcription is absent from its answer")
        if item.get("review") != "confirmed" or not image_path or not os.path.isfile(image_path):
            issues.append(f"{label} requires confirmed visual review and an existing rendered image")
    return issues
