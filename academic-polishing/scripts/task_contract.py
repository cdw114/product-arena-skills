"""Derive checks from explicit deliverables in the supplied task instructions."""
import re


_FILE = re.compile(r"(?<![\w./\\-])(?P<name>[\w.-]+\.(?:markdown|md|json|tex|docx|txt))(?![\w/\\-])", re.I)
_DELIVERY = re.compile(r"^\s*(?:#+\s*)?(?:(?:[-*]|\d+[.)、])\s*)?(?:\*\*)?"
                       r"(?:交付物?|产物|输出(?:要求|文件)?|deliverables?|required outputs?)(?:\*\*)?(?=\s|[:：]|$)", re.I)
_HEADING = re.compile(r"^\s*#{1,6}\s+")


def task_artifacts(task):
    """Read explicit filenames in delivery lines and sections, preserving declared names."""
    names = []
    in_section = False
    in_fence = False
    for line in task.splitlines():
        if line.lstrip().startswith(("\x60\x60\x60", "~~~")):
            in_fence = not in_fence
            continue
        if in_fence:
            continue
        delivery = _DELIVERY.match(line)
        if _HEADING.match(line):
            in_section = bool(delivery)
        if delivery or in_section:
            if re.search(r"可选|optional|(?:不必|无需)提交", line, re.I):
                continue
            names.extend(match["name"] for match in _FILE.finditer(line))
    return list(dict.fromkeys(names))


def artifact_role(name):
    stem = name.rsplit(".", 1)[0].lower()
    if stem in ("bilingual", "bilingual_alignment"):
        return "bilingual"
    if stem in ("correction_check", "correction_evidence", "correction_comparison", "errata_check"):
        return "correction"
    return None


_COLUMNS = {
    "original": re.compile(r"原措辞|原表述|更正前|改前|original|before", re.I),
    "adopted": re.compile(r"采用.*(?:措辞|表述)|更正后|改后|改稿|adopted|revised|after", re.I),
    "evidence": re.compile(r"依据|证据|evidence|basis", re.I),
    "location": re.compile(r"页码|页号|位置|定位|page|location", re.I),
    "item": re.compile(r"^(?:#|id|项|编号|(?:更正)?条目|item|correction id)$", re.I),
}
_PAGE = re.compile(r"\bp{1,2}\.?\s*\d|\bpage\s+\d|\bE\d+\b|第?\s*\d+\s*[页頁]|\b\d+\s*(?:右栏|左栏)", re.I)


def _table_cells(line):
    return [cell.replace(r"\|", "|").strip() for cell in re.split(r"(?<!\\)\|", line.strip().strip("|"))]


def check_correction_table(text, expected_ids=(), *, minimum=1):
    """Check the comparison table, including IDs supplied with the original task."""
    lines = text.splitlines()
    best = None
    for index, line in enumerate(lines[:-1]):
        if "|" not in line:
            continue
        header = _table_cells(line)
        columns = {field: next((i for i, cell in enumerate(header) if pattern.search(cell)), None)
                   for field, pattern in _COLUMNS.items()}
        adopted = next((i for i, cell in enumerate(header) if re.search(r"采用|adopted|改稿", cell, re.I)), None)
        if adopted is not None:
            columns["adopted"] = adopted
        if any(columns[field] is None for field in ("original", "adopted", "evidence")):
            continue
        divider = _table_cells(lines[index + 1])
        if len(divider) != len(header) or not all(re.fullmatch(r":?-{3,}:?", cell) for cell in divider):
            continue
        errors, checked, identifiers = [], 0, set()
        for row, body in enumerate(lines[index + 2:], index + 3):
            if "|" not in body or not body.strip():
                break
            cells = _table_cells(body)
            if len(cells) != len(header):
                errors.append(f"line {row}: correction row has the wrong number of columns")
                continue
            row_fields = {field: cells[column] for field, column in columns.items() if column is not None}
            if not all(row_fields.get(field) for field in ("original", "adopted", "evidence")):
                errors.append(f"line {row}: original, adopted wording, and evidence must all be present")
                continue
            location = row_fields.get("location", "")
            if not location and not _PAGE.search(row_fields["evidence"]):
                errors.append(f"line {row}: supply a page or explicit source location")
                continue
            if row_fields.get("item"):
                item = row_fields["item"].strip("\x60").casefold()
                if item in identifiers:
                    errors.append(f"line {row}: duplicate correction item {item}")
                identifiers.add(item)
            checked += 1
        if not checked:
            errors.append("No complete correction rows.")
        elif checked < minimum:
            errors.append(f"Expected at least {minimum} complete correction rows.")
        missing = {str(item).strip().casefold() for item in expected_ids} - identifiers
        if missing:
            errors.append("Missing correction items: " + ", ".join(sorted(missing)))
        result = {"status": "review" if errors else "pass", "checked": checked, "errors": errors}
        if not errors:
            return result
        if best is None or checked > best["checked"]:
            best = result
    return best or {"status": "review", "checked": 0, "errors": [
        "Expected a Markdown comparison table with original wording, adopted wording, evidence, and page/location."]}
