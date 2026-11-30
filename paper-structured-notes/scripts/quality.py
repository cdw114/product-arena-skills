"""Shared source-preserving checks used by preparation and validation."""
import re


def expected_sections(skeleton):
    metadata = skeleton.get("metadata") or {}
    paper_title = re.sub(r"\W+", "", str(metadata.get("title") or metadata.get("detected_title") or "")).casefold()

    def is_title(section):
        title = re.sub(r"\W+", "", section.get("title", "")).casefold()
        return len(title) > 30 and title in paper_title and section.get("page_start", 1) <= 2

    return [s for s in skeleton.get("sections", [])
            if s.get("sid") != "s0" and not s.get("is_container") and not is_title(s)
            and not re.match(r"^(references|bibliography|参考文献|acknowledg|致谢)", s.get("title", ""), re.I)]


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


def table_quantity_issues(quantity, skeleton, evidence, normalize, numeric_check):
    """Bind a numeric claim to an actual row and named column in an extracted table."""
    anchors = {e.get("anchor") for e in evidence if e.get("quote_matched")}
    tables = [t for t in skeleton.get("tables", []) if anchors.intersection(t.get("part_anchors") or [t.get("anchor")])]
    if not tables:
        return []
    row_label = quantity.get("source_row")
    column_label = quantity.get("source_column")
    if not row_label or not column_label:
        return ["table quantity needs source_row and source_column"]
    for table in tables:
        rows = table.get("rows") or []
        matching_rows = [row for row in rows if row and normalize(str(row_label)).casefold() == normalize(str(row[0])).casefold()]
        for row in matching_rows:
            for column, cell in enumerate(row):
                # The header may span several rows. Use text above the selected row.
                row_index = rows.index(row)
                header = " ".join(str(r[column]) for r in rows[:row_index] if len(r) > column and r is not row)
                if normalize(str(column_label)).casefold() not in normalize(header).casefold():
                    continue
                errors, _ = numeric_check({**quantity, "review": "supported"},
                                          [{"quote_matched": True, "quote": str(cell)}], {})
                if not errors:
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
