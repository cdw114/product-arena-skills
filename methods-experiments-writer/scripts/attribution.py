"""Find empirical attributions that outrun the comparison in the source record."""

import json
import os
import re

import mew_lib as L


OUTCOME = re.compile(
    r"误报|漏报|漏检|检出|报警|错误率|准确率|成功率|性能|表现|差异|改善|收益|良率|延迟|吞吐|结果(?:差|下降|改善)|"
    r"\b(?:false (?:alarm|positive)s?|error rates?|accuracy|recall|detection|performance|latency|"
    r"throughput|yield|outcomes?|differences?|improvements?|gains?|reduction)\b", re.I,
)
CAUSE = re.compile(
    r"归(?:因|功|咎)于|归结为|可由[^，。；]{1,32}解释|(?:主要|大多|大部分|多半|基本)[^，。；]{0,9}"
    r"(?:来自|来源于|源于|源自|出自|起因于|是|由|因|解释|得益于|驱动|造成|反映)|"
    r"(?:主导|主要|首要|最大|决定性|关键|根本|唯一)(?:的)?(?:成因|原因|因素|来源|驱动|贡献)|主因|首因|"
    r"导致|促成|造成|引起|带来(?:了|的)|使得|得益于|所致|的功劳|起决定性作用|"
    r"\b(?:(?:primarily|largely|mostly|chiefly|mainly|predominantly)\s+"
    r"(?:came from|due to|arose from|stemmed from|reflects?|driven by|attributable to|explained by|because)|"
    r"(?:primary|main|principal|dominant|decisive|key|underlying|sole|largest)\s+(?:factor|driver|cause|reason|contributor)|"
    r"(?:account(?:s|ed)? for|explain(?:s|ed)?)\s+(?:most|the bulk|a majority)|"
    r"due to|attribut(?:able|ed) to|driven by|caus(?:e[ds]?|ing)|drove|led to|resulted (?:from|in)|cut)\b", re.I,
)
MISSING_CONTROL = re.compile(
    r"(?:没有|无|缺少|缺乏|缺失|未(?:做|进行|记录|保留|提供|设置|有)|不含)[^。；\n]{0,65}"
    r"(?:单因素|同条件|仅(?:改变|切换|替换|调整)|只(?:改变|切换|替换|调整)|受控对照)|"
    r"(?:单因素|匹配|同条件)(?:对照|比较)[^。；\n]{0,16}(?:未|缺失|缺少)|"
    r"(?:条件|因素|变量)[^。；\n]{0,24}(?:同时(?:不同|变化|改变)|混杂|未解耦)|"
    r"(?:同时|一并)(?:改变|变更|更换|变化)(?:了)?[^。；\n]{0,12}(?:条件|因素|变量)|"
    r"\b(?:confound(?:ed|ing)|(?:no|without|lacks?|missing)\b[^.;\n]{0,70}"
    r"(?:single[- ](?:factor|variable)|matched control|controlled comparison)|"
    r"(?:several|multiple|both)\s+(?:factors|conditions|variables)\s+(?:varied|changed|differed))\b", re.I,
)
SINGLE_FACTOR = re.compile(
    r"(?:仅|只)(?:改变|切换|替换|调整)(?:了)?(?P<zh_after>[^，。；]+)|"
    r"(?:仅|只)(?:有)?(?P<zh_before>[^，。；]{1,24}?)(?:不同|发生变化|改变)|"
    r"\bonly\s+(?:the\s+)?(?P<en_before>[^,.;]{1,48}?)\s+(?:changed|differed|varied|was switched)\b|"
    r"\bonly\s+(?:changed|switched|varied)\s+(?:the\s+)?(?P<en_after>[^,.;]{1,48})", re.I,
)
QUALIFIER = re.compile(
    r"不能|无法|不足以|不支持|未能|未(?:做|进行|记录|有)|否定|排除|并非|不是|而非|是否|能否|需要|需(?:要)?补|待(?:补|检验|核实)|"
    r"建议|计划|拟(?:用|做|开展)|(?:可检验的)?假设|猜测|可能|尚待|"
    r"\b(?:cannot|could not|did not|does not|do not|not enough|insufficient|unclear|unknown|"
    r"no evidence|whether|rather than|rule[ds]? out|hypothes[ei]s|may|might|could|"
    r"propos(?:e[ds]?|al)|plan(?:ned)?|future|would test|needs? to)\b", re.I,
)
CITED = re.compile(r"\[((?:E\d{4}|DERIVED[^\]\n]*))\]", re.I)
SENTENCE = re.compile(r"(?<=[。；！？;!?])|(?<=[^\d]\.)\s+|(?<=\d\.)\s+(?=[A-Z])")
PIVOT = re.compile(r"(?:[,，、]\s*)?(?:但(?:是)?|然而|却)|[,，]\s*(?:but|however|although|whereas)\b", re.I)
QUOTE = re.compile(r'“[^”]+”|「[^」]+」|"[^"\n]+"')
REJECTED_QUOTE = re.compile(r"超出|不成立|不应|不能支持|缺乏依据|相反|unsupported|not supported|overstates|opposite", re.I)
NO_CONFOUNDING = re.compile(r"(?:没有|无|不存在)(?:明显)?混杂|\b(?:not confounded|no confounding)\b", re.I)
NONCLAIM_JSON = {"quote", "not_allowed", "unsupported_claim", "rejected_claim", "version_and_boundaries",
                 "fact_source_map", "execution", "change_log", "sources", "deliverables", "audit"}
CONTRAST = re.compile(r"\b(?i:run|trial|repeat|comparison)\s+([A-Z][A-Z0-9-]*|\d+)\b")
DIRECTIONS = {
    "down": re.compile(r"下降|降低|减(?:少|低)|\b(?:fell|fall|drop(?:ped)?|declin(?:e[ds]?|ing)|reduc(?:tion|ed)|decreas(?:e[ds]?|ing)|lower(?:ed)?)\b", re.I),
    "up": re.compile(r"增加|提高|上升|升高|\b(?:rose|ris(?:e[ns]?|ing)|grew|increas(?:e[ds]?|ing)|higher)\b", re.I),
    "unchanged": re.compile(r"不变|未变|无变化|\b(?:unchanged|did not (?:change|differ))\b", re.I),
}


def segments(text):
    for line_num, line in enumerate(text.splitlines(), 1):
        for sentence in SENTENCE.split(line):
            if sentence.strip():
                yield line_num, sentence.strip()


def narrative_json(value, location="", label=""):
    if isinstance(value, dict):
        for key, item in value.items():
            if key not in NONCLAIM_JSON:
                yield from narrative_json(item, f"{location}/{key}", key)
    elif isinstance(value, list):
        for index, item in enumerate(value):
            yield from narrative_json(item, f"{location}/{index}", label)
    elif isinstance(value, str):
        for line, sentence in segments(value):
            yield location + (f":{line}" if "\n" in value else ""), sentence, label.replace("_", " ")


def statements(name, text):
    if name.lower().endswith(".json"):
        try:
            yield from narrative_json(json.loads(text))
            return
        except ValueError:
            pass
    for line, sentence in segments(text):
        yield line, sentence, ""


def empirical_subject(text, outcome):
    if not outcome:
        return False
    # An algebraic difference in an intermediate parameter does not attribute a measured outcome.
    return not (outcome.group().lower() in ("差异", "difference", "differences")
                and re.search(r"(?:阈值|乘数|系数|参数)(?:的)?差异|\b(?:threshold|multiplier|coefficient|parameter) difference\b|"
                              r"\bdifference in (?:the )?(?:effective )?(?:threshold|multiplier|coefficient|parameter)\b", text, re.I))


def asserted_attribution(sentence, label):
    if "TO-CONFIRM" in sentence or sentence.rstrip().endswith(("?", "？")):
        return None
    if REJECTED_QUOTE.search(sentence) or QUALIFIER.search(QUOTE.sub("", sentence)):
        sentence = QUOTE.sub("", sentence)
    for clause in PIVOT.split(sentence):
        text = CITED.sub("", clause)
        outcome = OUTCOME.search(label + " " + text)
        if not empirical_subject(text, outcome):
            continue
        for cue in CAUSE.finditer(text):
            if QUALIFIER.search(text[:cue.end()]):
                continue
            # Mathematical monotonicity applies under fixed inputs, including to the alarm set.
            if re.search(r"\b(?:holding|keeping|for the same|with identical|with the same)\b|在同一|固定(?:输入|信号|样本|数据)", text, re.I) and re.search(
                    r"单调|只能|只会|只可能|不会|集合|\b(?:monotonic|can only|cannot|can never)\b", text, re.I):
                continue
            return clause.strip(), outcome.group()
    return None


def source_statements(input_dir, inventory, rows, work):
    if not input_dir:
        return
    for item in inventory:
        if item["class"] not in {"doc", "log", "dataset_doc", "paper", "table"}:
            continue
        name = item["relpath"]
        if name.lower().endswith(".pdf"):
            continue
        text = L.read_text(os.path.join(input_dir, name))
        if text:
            yield from ((f"{name}:{line}", sentence) for line, sentence in segments(text))
    if work:
        from pdf_sources import audit_pdf

        pdf_rows = [row for row in rows if row.get("source_file", "").lower().endswith(".pdf") and row.get("quote")
                    and (MISSING_CONTROL.search(row["quote"]) or SINGLE_FACTOR.search(row["quote"]))]
        invalid = {issue["eid"] for issue in audit_pdf(pdf_rows, {row["eid"] for row in pdf_rows}, input_dir, work)}
        for row in pdf_rows:
            if row["eid"] not in invalid:
                yield row["source_locator"], " ".join(row["quote"].split())


def has_matching_control(sentence, outcome, source_lines, rows):
    """Use a cited completed control and its endpoint, not a proposed or unrelated control."""
    ids = {eid for match in CITED.findall(sentence) for eid in re.findall(r"E\d{4}", match, re.I)}
    claim_contrasts = set(CONTRAST.findall(sentence))
    claim_directions = {name for name, terms in DIRECTIONS.items() if terms.search(sentence)}
    cause_clause = next((part for part in re.split(r"[,，|]", sentence) if CAUSE.search(part)), sentence)
    for eid in ids:
        control = source_lines.get(rows.get(eid, {}).get("source_locator"), "")
        source_contrasts = set(CONTRAST.findall(control))
        if claim_contrasts and source_contrasts and not claim_contrasts <= source_contrasts:
            continue
        endpoint = next((part for _, part in segments(control) if re.search(re.escape(outcome), part, re.I)), None)
        if not endpoint:
            continue
        directions = {name for name, terms in DIRECTIONS.items() if terms.search(endpoint)}
        if "unchanged" in directions or directions and claim_directions and not claim_directions <= directions:
            continue
        for _, design in segments(control):
            match = SINGLE_FACTOR.search(design)
            if not match or MISSING_CONTROL.search(design) or QUALIFIER.search(design[:match.end()]):
                continue
            factor = next(value for value in match.groups() if value).strip(" .。；;")
            if factor.casefold() in cause_clause.casefold():
                return True
    return False


def audit_attributions(documents, rows, input_dir, inventory, work=None):
    """Return file/line findings even when the assertion has no inline citation."""
    candidates = [(name, location, sentence, claim) for name, text in documents
                  for location, sentence, label in statements(name, text)
                  if (claim := asserted_attribution(sentence, label))]
    if not candidates:
        return []
    sources = list(source_statements(input_dir, inventory, rows, work))
    # A reviewer may already have described the comparison limits in another deliverable.
    reported_limits = ((f"{name}:{location}", sentence) for name, text in documents
                       for location, sentence, _ in statements(name, text))
    missing = next((loc for loc, text in sources if MISSING_CONTROL.search(NO_CONFOUNDING.sub("", text))), None)
    if not missing:
        missing = next((loc for loc, text in reported_limits if MISSING_CONTROL.search(NO_CONFOUNDING.sub("", text))), None)
    if not missing:
        return []
    source_lines = {}
    for location, text in sources:
        source_lines[location] = (source_lines.get(location, "") + " " + text).strip()
    by_id = {row["eid"]: row for row in rows}
    findings = []
    for file, location, sentence, (claim, outcome) in candidates:
        if has_matching_control(sentence, outcome, source_lines, by_id):
            continue
        findings.append({
            "kind": "unsupported_attribution", "file": file, "line": location,
            "source_locator": missing, "claim": claim,
            "message": f"{file}:{location} attributes an observed result despite the comparison limits in {missing}. "
                       "State the observed difference, label a hypothesis, or cite a completed matching control.",
        })
    return findings
