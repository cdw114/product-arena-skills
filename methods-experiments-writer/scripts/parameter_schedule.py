"""Review explicit multiplier schedules against the cited source passage."""
import re
from decimal import Decimal


FACTOR = r"(?:\b(?:factor|multiplier|scaling coefficient|scale factor)s?\b|乘(?:数|子|以)|系数|倍数|倍率|缩放因子)"
THRESHOLD = r"(?:\b(?:threshold|delta)s?\b|阈值|阈限|δ)"
DIRECTION = r"(?:\bfrom\s*|由\s*|从\s*)"
NUMBER = r"([+-]?(?:\d+(?:\.\d+)?|\.\d+)(?:[eE][+-]?\d+)?)"
RANGE = re.compile(r"(?:(?:" + DIRECTION + r")" + NUMBER +
                   r"\s*(?:to\s*|(?:分档|逐步|逐级)?[升降增减]*[到至])|" +
                   NUMBER + r"\s*(?:→|->))\s*" + NUMBER, re.I)
DRIVER = re.compile(r"\b(?:as|while|when|corresponding to)\b|随着?|对应", re.I)
SENTENCES = re.compile(r"[。！？；\n]|\.(?!\d)")
EID = re.compile(r"(?<!\w)E\d{4}(?!\w)")


def ranges(text):
    for match in RANGE.finditer(text.replace("−", "-")):
        first, arrow, last = match.groups()
        yield match, (Decimal(first or arrow), Decimal(last))


def source_schedules(text, file, page=None):
    """Use bounded source clauses. Preserve original line numbers in the index."""
    source = text.replace("\n", " ")
    cursor = 0
    for sentence in SENTENCES.split(source):
        start, cursor = cursor, cursor + len(sentence) + 1
        pairs = list(ranges(sentence))
        if len(pairs) != 2:
            continue
        (first, multiplier), (second, driver) = pairs
        lead, between = sentence[:first.start()], sentence[first.end():second.start()]
        if (re.search(THRESHOLD, lead, re.I) and re.search(FACTOR, lead, re.I)
                and DRIVER.search(between)):
            pass
        elif (DRIVER.search(lead) and re.search(THRESHOLD, between, re.I)
              and re.search(FACTOR, between, re.I)):
            multiplier, driver = driver, multiplier
        else:
            continue
        if multiplier[0] == multiplier[1] or driver[0] == driver[1]:
            continue
        line = text.count("\n", 0, start + len(sentence) - len(sentence.lstrip())) + 1
        end = text.count("\n", 0, cursor - 1) + 1
        locator = "%s#page=%d:L%d" % (file, page, line) if page else "%s:%d" % (file, line)
        yield {"file": file, "page": page, "line": line, "end": end, "locator": locator,
               "quote": " ".join(sentence.split()),
               "multiplier": list(map(str, multiplier)), "driver": list(map(str, driver))}


def cited_passage(row, schedule):
    if row.get("source_file") != schedule["file"]:
        return False
    locator = row.get("source_locator", "")
    match = re.search(r"(?:#page=(\d+):L|:)(\d+)$", locator)
    if not match:
        return False
    page, line = match.groups()
    return (int(page) if page else None) == schedule["page"] and schedule["line"] <= int(line) <= schedule["end"]


def check_schedule(claim, schedule):
    multiplier = tuple(map(Decimal, schedule["multiplier"]))
    driver = tuple(map(Decimal, schedule["driver"]))
    # The same endpoints for both quantities cannot identify the role.
    if set(multiplier) == set(driver):
        return []
    findings = []
    pairs = list(ranges(claim))
    coupled = len(pairs) == 2 and DRIVER.search(claim[:pairs[1][0].start()])
    # Reversing both explicitly coupled traversals preserves the same endpoint pairing.
    reverse_together = coupled and {ends for _, ends in pairs} == {multiplier[::-1], driver[::-1]}
    previous_end = 0
    for match, ends in pairs:
        lead = claim[previous_end:match.start()]
        previous_end = match.end()
        if set(ends) == set(multiplier):
            if re.search(THRESHOLD, lead, re.I) and not re.search(FACTOR, lead, re.I):
                findings.append(("multiplier_as_threshold", "Check whether these endpoints name the multiplier of the threshold."))
            if ends != multiplier and not reverse_together:
                findings.append(("multiplier_direction", "Check the stated order of the multiplier endpoints."))
        if set(ends) == set(driver) and ends != driver and not reverse_together:
            findings.append(("driver_direction", "Check the stated order of the driving variable's endpoints."))
    return findings


def audit_schedules(documents, rows, schedules):
    by_id = {row["eid"]: row for row in rows}
    findings = []
    for name, text in documents:
        for line, raw in enumerate(text.splitlines(), 1):
            if "TO-CONFIRM" in raw or raw.lstrip().startswith(">"):
                continue
            table = raw.lstrip().startswith("|")
            ids = EID.findall(raw) if table else re.findall(r"\[(E\d{4})\]", raw)
            # Compare the claimed cells, excluding a separately quoted source column.
            claim = re.sub(r'\|\s*["“>].*?(?=\|)', "|", raw) if table else raw
            if not ids or not RANGE.search(claim.replace("−", "-")):
                continue
            local = [(eid, schedule) for schedule in schedules for eid in ids
                     if eid in by_id and cited_passage(by_id[eid], schedule)]
            if not local or any(schedule != local[0][1] for _, schedule in local):
                continue
            eid, schedule = local[0]
            for kind, message in dict(check_schedule(claim, schedule)).items():
                findings.append({"eid": eid, "kind": kind, "claim": raw.strip(),
                                 "source_locator": schedule["locator"], "file": name, "line": line,
                                 "message": f"{name}:{line}: {message} {schedule['locator']} — {schedule['quote']}"})
    return findings
