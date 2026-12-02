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
