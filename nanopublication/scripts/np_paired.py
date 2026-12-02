"""Check what paired binary margins determine about the observed sample."""
from dataclasses import dataclass, replace
from fractions import Fraction
import re

from np_fidelity import TOTAL_COLUMN, claim_support, event_counts, table_count
from np_table import located_span, table_cell


_PAIRING = re.compile(
    r"\b(?:each|every|the same)\s+[\w -]{1,45}\s+(?:(?:was|were|is|are)\s+)?"
    r"(?:tested|measured|observed|assessed|evaluated|replayed|scored|run|rated|examined|received)"
    r"\s+(?:once\s+)?(?:under|in|with|on|by)\s+(?:both|each|all|the two)\s+[\w-]+"
    r"|\b(?:paired (?:binary )?(?:observations|measurements|design|outcomes|trials|tests|samples)"
    r"|within-subject(?:s)? (?:design|comparison))\b"
    r"|(?:同一批|同一组|每个|每名|每位|每份|每一)[^。；\n]{0,20}(?:在两种|在两组|在各|均在|分别在|均接受|均参加)"
    r"[^。；\n]{0,20}(?:测量|测定|检测|测试|评估|回放|观察|处理|试验)"
    r"|配对(?:二值)?(?:观测|测量|设计|试验|检测|数据)", re.I,
)
_INDEPENDENT = re.compile(
    r"\b(?:unpaired|independent) (?:arms|samples|groups|cohorts|trials|observations|tests)\b"
    r"|\b(?:not (?:a |an? explicitly )?paired|not (?:all )?(?:measured|tested) (?:in|under) both)\b"
    r"|\b(?:different|distinct|disjoint) (?:units|participants|subjects|samples|groups|cohorts)\b"
    r"|独立(?:的)?(?:样本|队列|试验|分组|观测)|非配对|未配对|并非配对|不是配对", re.I,
)
_BINARY = re.compile(
    r"\b(?:success(?:es|ful)?|fail(?:s|ed|ures?)?|pass(?:es|ed)?|locked|"
    r"recover(?:y|ed)?|respond(?:ed|ers?)?|responses?|positive|negative|"
    r"events?|surviv(?:al|ed|ors?)|correct|detected|met the (?:target|threshold)|"
    r"binary|dead|alive|remission)\b|成功|失败|通过|阳性|阴性|检出|达标|恢复|二值|二元|存活",
    re.I,
)
_TABLE = re.compile(r"(?im)^[ \t]*((?:Table\s+|表\s*)[\w.-]+)(?=\s|[.．:：]|$)[^\r\n]*")
_REF = re.compile(r"\[((?:[A-Za-z][\w-]*\d[\w-]*)(?:\s*[,，、]\s*[A-Za-z][\w-]*\d[\w-]*)*)\]")
_SENTENCE = re.compile(r"[。；！？;!?\n]+|\.(?=\s|$)(?!\s*(?:\[|[a-z]\b))")
_SEPARATE_NEGATIVE = re.compile(
    r"[,，](?![^\[\]]*\])\s*|\s+(?:and|but)\s+(?=(?:it\s+)?(?:we\s+)?(?:also\s+)?(?:can(?:not|'t)|is\b))"
    r"|也(?=(?:无法|不能|不可))", re.I,
)
_DENIAL = re.compile(
    r"\b(?:cannot|can['’]t|could not|unable to|impossible to|"
    r"(?:is|are) not (?:possible|identifiable|estimable)|(?:cannot|could not) be)\b"
    r"|无法|不能|不可(?:能|以|推断|计算|识别|确定)|难以确定", re.I,
)
_DELTA = re.compile(
    r"\b(?:(?:mean\s+)?(?:net|paired|within-pair|aggregate|overall)\s+"
    r"(?:(?:success|event|pass|count|rate|mean)[ -]+){0,2}(?:difference|change|gain|effect)"
    r"|difference in (?:the )?(?:success|event|pass|observed) (?:counts|rates)"
    r"|(?:paired|overall) (?:binary )?mean)\b"
    r"|净(?:差|增|减|变化)|(?:配对|总体|总计|合计|整体)(?:平均|成功率|通过率|成功数|通过数)?(?:差(?:值|异|额)?|变化|增益)"
    r"|(?:成功率|通过率|成功数|通过数)(?:之)?差", re.I,
)
_IDENTITIES = re.compile(
    r"\b(?:which (?:particular |individual |specific )?(?:ones?|units?|subjects?|participants?|"
    r"samples?|cases?|trials?|episodes?|records?|instances?|patterns?|items?)|"
    r"(?:each|every|individual|per-unit|per-subject|per-pair|pair-by-pair)\s+(?:[\w-]+\s+){0,2}"
    r"(?:difference|change|gain|identity|identities|outcomes?|results?)|"
    r"(?:for|of) (?:each|every) (?:individual )?[\w-]+|identities|"
    r"variance|standard errors?|confidence intervals?|p[- ]values?|significan\w*|"
    r"(?:paired|mcnemar) test|(?:full|complete|exact) (?:joint|transition|discordance) table)\b"
    r"|哪(?:个|些|名|次|张)|具体(?:是|哪|个体|身份)|逐(?:个|例|对|一|项|场)(?:图)?|"
    r"方差|标准误|置信区间|显著|检验|完整(?:的)?(?:交叉|转移|列联|配对)表",
    re.I,
)
_RESCUE = re.compile(r"\brescu\w*\b|\bsav(?:e|ed|ing)\b|救回|挽救|补救|由失败转为成功|从失败变为成功|失败转成功", re.I)
_CROSSOVER = re.compile(r"\b(?:failed|did not pass|did not succeed)\s+(?:under|in|with)\b.+?"
                        r"\b(?:passed|succeeded|tested positive)\s+(?:under|in|with)\b"
                        r"|(?:未通过|未成功|失败)[、,，\s]*(?:但)?在.{1,28}?(?:通过|成功|达标)", re.I)
_EXISTENCE = re.compile(r"\b(?:whether|if|any|none|no)\b|是否|有无|没有|无一|至少|存在|发生", re.I)
_SAME_SUCCESSES = re.compile(
    r"\b(?:same|identical)\s+(?:set of\s+)?(?:successful|passing|responding|positive|"
    r"recovered|locked|passing)\s+[\w-]+|"
    r"\b(?:same|identical)\s+[\w-]+\s+(?:succeeded|passed|responded|tested positive|recovered|locked)\b"
    r"|\b(?:success(?:ful)?|passing) (?:sets|identities) (?:were|are) (?:the )?same\b"
    r"|(?:同一批|同一组|相同的|同样的)(?:对象|个体|样本|患者|参与者|记录|单位|观测|场次|场图|试次|成功者|成功样本)?"
    r"(?:都|均|同时|在[^，。；]{1,20})?(?:成功|通过|达标|恢复)"
    r"|(?:成功|通过|达标)(?:对象|个体|样本|患者|记录|单位|场次|场图|试次)(?:完全)?(?:相同|一致)",
    re.I,
)
_QUALIFIED_SAME = re.compile(
    r"\b(?:not|cannot|can't|could|may|might|whether|if|possible|unknown|unclear|assum\w*)\b"
    r"|(?:不能|无法|并不|并非|不一定|未必|可能|是否|假设|无法判断|不能判断|不能说明|不代表)", re.I,
)
_POINTS = re.compile(r"(?P<number>[+−-]?\d+(?:\.\d+)?)\s*(?:percentage points?|pp\b|个百分点)", re.I)
_COUNT = re.compile(
    r"(?<![\d./])(?P<number>[+−-]?\d+)(?![\d./])\s*(?:more\b|fewer\b|successes\b|"
    r"(?:units?|episodes?|cases?|samples?|specimens?|patients?|participants?|trials?|subjects?|records?|observations?)\b"
    r"|[个例名份次张项场])", re.I,
)
_MORE = re.compile(r"\b(?:more|higher|greater|gain|increase)\b|多|较高|高出|增加|净增", re.I)
_FEWER = re.compile(r"\b(?:fewer|lower|less|decrease)\b|少|较低|低于|降低|净减", re.I)
_ONLY = re.compile(r"\bonly\s+(?:under|in|with)\b|\bbut (?:failed|did not succeed)\b|"
                   r"仅在|只在|但在.{0,24}失败|独有", re.I)
_LOWER = re.compile(r"\b(?:at least|minimum of)\b|至少|下界|≥|>=", re.I)
_UPPER = re.compile(r"\b(?:at most|up to|maximum of|no more than)\b|至多|最多|上界|≤|<=", re.I)
_UNCERTAIN = re.compile(r"\b(?:may|might|could|possible|possibly|perhaps|guess|estimate)\b|可能|推测|猜测", re.I)
_EXTRAPOLATED = re.compile(r"\b(?:causal|population[- ](?:mean|wide|level)|future|unobserved)\b|"
                           r"因果|未来|母体|推广|总体参数|总体真值", re.I)
_BOUND = re.compile(r"\bbounds?\b|[上下]界|范围", re.I)
_EXACT = re.compile(r"\b(?:exact|specific|precise) (?:count|number)\b|\bhow many\b|"
                    r"确切(?:的)?(?:个数|数量|次数|数目)|精确|多少(?:个|例|次|场)", re.I)
_EXACT_VALUE = re.compile(r"\bexactly\b|恰(?:好|有)?|正好|刚好", re.I)
_GENERAL = re.compile(r"\b(?:always|all|every|consisten\w*|reliab\w*|guarantee\w*|caus\w*)\b"
                      r"|稳定|可靠|保证|因果|必然|一贯|全部|所有|每一次|每个", re.I)
_SPECIMEN_TOTAL = re.compile(r"(?:(?:number of )?specimens(?: per [\w -]+)?)", re.I)
_SCOPED_GROUP = re.compile(r"\b(?:in|for|among|within) (?:the )?[\w -]{1,35} (?:group|subgroup|subset)\b"
                           r"|(?:仅|只限|针对|对于|在)[^，、。；\[\]]{1,14}(?:组|子集|亚组)(?:内|中|上)?", re.I)


@dataclass(frozen=True)
class _Margins:
    table: str
    row: str
    arms: tuple
    totals: tuple
    size: int
    refs: frozenset

    def only(self, index):
        here, other = self.totals[index], self.totals[1 - index]
        return max(0, here - other), min(here, self.size - other)


def _mentions(text, label):
    return bool(re.search(r"(?<![A-Za-z0-9_])" + re.escape(label) + r"(?![A-Za-z0-9_])", text, re.I))


def _refs(text):
    return {ref for group in _REF.findall(text) for ref in re.split(r"\s*[,，、]\s*", group)}


def _table_scope(source_text, offset, table_id):
    captions = list(_TABLE.finditer(source_text, 0, offset))
    if not captions or captions[-1][1].rstrip(".").casefold() != table_id.rstrip(".").casefold():
        return "", ""
    current = captions[-1]
    start = captions[-2].end() if len(captions) > 1 else 0
    return current[0], source_text[start:current.start()]


def prepare_paired_context(assertions, source_text):
    """Recover two comparable event-count columns from located source rows."""
    rows = {}
    prose = {}
    for aid, assertion in assertions.items():
        if assertion.get("claim_type") not in {"result", "observation"}:
            continue
        evidence = assertion.get("evidence") or {}
        locator = evidence.get("locator") or {}
        support = claim_support(assertion)
        table = (locator.get("table") or {}).get("id")
        if not table:
            _prose_margin(prose, aid, assertion, evidence, support, source_text)
            continue
        cell = table_cell(evidence, source_text, support)
        if not cell or not table or not cell.values:
            continue
        caption, method = _table_scope(source_text, cell.row_span[0], table)
        method = re.sub(r"\s+", " ", method)
        if not caption or not _PAIRING.search(method) or _INDEPENDENT.search(method):
            continue
        if not _BINARY.search(caption):
            continue
        columns = [(i, heading) for i, heading in enumerate(cell.headers) if i and heading
                   and not (TOTAL_COLUMN.fullmatch(heading) or _SPECIMEN_TOTAL.fullmatch(heading))]
        if len(columns) != 2 or cell.index not in [i for i, _ in columns]:
            continue
        headers = tuple("n" if _SPECIMEN_TOTAL.fullmatch(heading) else heading for heading in cell.headers)
        pairs = [table_count(replace(cell, index=i, header=heading, value=cell.values[i], headers=headers))
                 for i, heading in columns]
        if any(pair is None for pair in pairs):
            continue
        (left, n_left), (right, n_right) = pairs
        if n_left != n_right or n_left <= 0 or not (0 <= left <= n_left and 0 <= right <= n_left):
            continue
        key = (table, cell.row_span)
        row = _Margins(table, cell.row, tuple(heading for _, heading in columns), (left, right),
                       n_left, frozenset({aid}))
        if key in rows:
            row = replace(row, refs=rows[key].refs | row.refs)
        rows[key] = row
    prose_rows = []
    for (_, endpoint, group, size), arms in prose.items():
        if len(arms) != 2 or any(len({count for count, _ in uses}) != 1 for uses in arms.values()):
            continue
        totals = tuple(uses[0][0] for uses in arms.values())
        refs = frozenset(aid for uses in arms.values() for _, aid in uses)
        prose_rows.append(_Margins("", group or endpoint, tuple(arms), totals, size, refs))
    return (*rows.values(), *prose_rows)


def _prose_margin(prose, aid, assertion, evidence, support, source_text):
    span = located_span(source_text, evidence)
    arm = assertion.get("subject") or ""
    if not span or not arm:
        return
    quote = evidence["quote"]
    if not _mentions(quote, arm) or not _BINARY.search(quote) or _INDEPENDENT.search(quote):
        return
    counts = event_counts(quote)
    if len(counts) != 1:
        return
    count, size = counts[0]
    if not 0 <= count <= size or size == 0:
        return
    qualifiers = assertion.get("qualifiers") or {}
    group = (qualifiers.get("population") or "").strip()
    endpoint = (qualifiers.get("metric") or assertion.get("predicate") or "").strip().casefold()
    if not endpoint or not _mentions(quote, endpoint) or (group and not _mentions(quote, group)):
        return
    for item in support:
        design = located_span(source_text, item)
        if not design or design[1] > span[0]:
            continue
        method = re.sub(r"\s+", " ", item["quote"])
        if not _PAIRING.search(method) or _INDEPENDENT.search(source_text[design[0]:span[0]]):
            continue
        key = (design, endpoint, group, size)
        prose.setdefault(key, {}).setdefault(arm, []).append((count, aid))


def _candidates(clause, sentence, paragraph, rows, *, broad=False):
    refs = _refs(clause) or _refs(sentence) or _refs(paragraph)
    tables = [row.table for row in rows if row.table and _mentions(sentence, row.table)]
    selected = [row for row in rows if row.refs & refs or row.table in tables]
    named = [row for row in selected if _mentions(clause, row.row)]
    if named:
        return named
    # An explicitly named subgroup from the same table controls the comparison,
    # even if the broader paragraph cites other groups.
    scoped = [row for row in rows if _mentions(clause, row.row)]
    if scoped:
        return [row for row in selected if row in scoped]
    named = [row for row in rows if _mentions(sentence, row.row)]
    if len(named) == 1:
        return [row for row in selected if row in named]
    if broad and not _SCOPED_GROUP.search(clause):
        # A citation for the missing linkage is not a subgroup qualifier.
        # A paragraph that explicitly compares several strata of the same
        # table can refute an unqualified denial via any of those strata.
        paragraph_refs = _refs(paragraph)
        siblings = [row for row in rows if row.table and row.refs & paragraph_refs
                    and any(hit.table == row.table for hit in selected)]
        if len(siblings) > 1:
            return siblings
    if not (refs or tables):
        return [row for row in rows if all(_mentions(clause, arm) for arm in row.arms)]
    return selected


def _linked_support(assertions, source_text, passage, row):
    refs = _refs(passage) or row.refs
    for aid in refs:
        assertion = assertions.get(aid) or {}
        for evidence in [assertion.get("evidence") or {}, *claim_support(assertion)]:
            if not located_span(source_text, evidence):
                continue
            quote = evidence["quote"]
            if (_SAME_SUCCESSES.search(quote) and not _QUALIFIED_SAME.search(quote)
                    and all(_mentions(quote, arm) for arm in row.arms)
                    and (not row.table or _mentions(quote, row.row))):
                return True
    return False


def _crossover_actor(clause, row):
    if match := _RESCUE.search(clause):
        return _actor(clause, match, row)
    order = _arm_order(clause, row)
    if order is not None:
        return 1 - order if _CROSSOVER.search(clause) else order
    return None


def _outside_crossover(clause, row, assertions, source_text):
    number = list(_COUNT.finditer(clause))
    if len(number) != 1 or not (_LOWER.search(clause) or _UPPER.search(clause) or _EXACT_VALUE.search(clause)):
        return None
    index = _crossover_actor(clause, row)
    if index is None:
        return None
    lo, hi = row.only(index)
    value = int(number[0]["number"].replace("−", "-"))
    lower, upper = _LOWER.search(clause), _UPPER.search(clause)
    if lower and upper:
        return None
    if (lower and 0 <= value <= lo) or (upper and hi <= value <= row.size) or (not lower and not upper and value == lo == hi):
        return None
    # A direct located record count can settle an otherwise unresolved cell.
    # Merely repeating a number, or citing the separate marginal counts,
    # does not provide a matched-cell observation.
    if lo <= value <= hi:
        for aid in _refs(clause):
            assertion = assertions.get(aid) or {}
            for evidence in [assertion.get("evidence") or {}, *claim_support(assertion)]:
                if not located_span(source_text, evidence):
                    continue
                quote = evidence["quote"]
                if (not any(rule.search(quote) for rule in (_DENIAL, _UNCERTAIN, _LOWER, _UPPER))
                        and (_CROSSOVER.search(quote) or _RESCUE.search(quote) or _ONLY.search(quote))
                        and _crossover_actor(quote, row) == index
                        and any(m["number"] == number[0]["number"] for m in _COUNT.finditer(quote))):
                    return None
    return index


def _actor(clause, match, row):
    before = clause[:match.start()]
    # In "A rescued B failures", the closest named condition before the
    # rescue verb is A. Both conditions must be identifiable in the clause.
    positions = [(found.start(), i) for i, arm in enumerate(row.arms)
                 for found in re.finditer(r"(?<![A-Za-z0-9_])" + re.escape(arm)
                                          + r"(?![A-Za-z0-9_])", before, re.I)]
    if positions and all(_mentions(clause, arm) for arm in row.arms):
        return max(positions)[1]
    return None


def _arm_order(clause, row):
    matches = [re.search(r"(?<![A-Za-z0-9_])" + re.escape(arm) + r"(?![A-Za-z0-9_])", clause, re.I)
               for arm in row.arms]
    if all(matches):
        return int(matches[1].start() < matches[0].start())
    return None


def _diagnosis(row, rescue=None, positive=False, unscoped=False):
    left, right = row.arms
    a, b = row.totals
    basis = f"{row.table}, {row.row}" if row.table else row.row
    location = f"{basis} ({left} {a}/{row.size}; {right} {b}/{row.size})"
    interval = row.only(rescue) if rescue is not None else None
    if interval is not None:
        actor, other = row.arms[rescue], row.arms[1 - rescue]
        lo, hi = interval
        count = f"exactly {lo}" if lo == hi else f"{lo}–{hi}"
        return (f"{location}: {count} succeeded only under {actor} (failed under {other}). "
                "State this directional count or bound; qualify unresolved episode identities.")
    if positive:
        if a != b:
            return f"{location}: different success counts rule out identical success sets."
        lo, hi = max(0, a + b - row.size), min(a, b)
        return (f"{location}: equal marginal counts allow {lo}–{hi} successes under both conditions. "
                "Report separate totals; require linked records to claim identical success sets.")
    prefix = "The net difference is identifiable for each verified stratum. For example, " if unscoped else ""
    return (f"{prefix}{location}: the observed net difference {right} minus {left} is {b-a:+d}/{row.size}. "
            "Report the net difference and qualify any missing pair-level variation or identities.")


def paired_scope_issues(passage, assertions, source_text, *, context=None):
    """Return repairs for overclaims and overbroad denials in answer prose."""
    rows = prepare_paired_context(assertions, source_text) if context is None else context
    if not rows:
        return []
    notices = []
    for paragraph in re.split(r"\n\s*\n", passage):
        for sentence in _SENTENCE.split(paragraph):
            for clause in _SEPARATE_NEGATIVE.split(sentence):
                exclusive = _RESCUE.search(clause) or _CROSSOVER.search(clause)
                if not (_DENIAL.search(clause) or _SAME_SUCCESSES.search(clause) or exclusive or _ONLY.search(clause)):
                    continue
                denial = _DENIAL.search(clause)
                selected = _candidates(clause, sentence, paragraph, rows, broad=bool(exclusive and denial))
                if not selected or _INDEPENDENT.search(clause):
                    continue
                if _SAME_SUCCESSES.search(clause) and not _QUALIFIED_SAME.search(clause):
                    for row in selected:
                        if (row.totals[0] != row.totals[1] or
                                (row.only(0)[1] > 0 and not _linked_support(assertions, source_text, sentence, row))):
                            notices.append(_diagnosis(row, positive=True))
                    continue
                if not denial:
                    if (len(selected) == 1 and not _UNCERTAIN.search(clause)
                            and (exclusive or (_ONLY.search(clause) and _BINARY.search(clause)))):
                        row = selected[0]
                        direction = _outside_crossover(clause, row, assertions, source_text)
                        if direction is not None:
                            notices.append(_diagnosis(row, rescue=direction))
                    continue
                if _IDENTITIES.search(clause) or _EXTRAPOLATED.search(clause):
                    continue
                if _DELTA.search(clause):
                    # A scoped zero difference is determinate too.
                    row = selected[0]
                    unscoped = bool(row.table and not _mentions(clause, row.row) and
                                    any(other.table == row.table and other != row for other in rows))
                    notices.append(_diagnosis(row, unscoped=unscoped))
                elif (exclusive and not _GENERAL.search(clause)
                      and (_EXISTENCE.search(clause) or _BOUND.search(clause) or _EXACT.search(clause))):
                    for row in selected:
                        actor = _crossover_actor(clause, row)
                        if actor is None:
                            continue
                        lo, hi = row.only(actor)
                        if (lo == hi or _BOUND.search(clause)
                                or (_EXISTENCE.search(clause) and not _EXACT.search(clause) and lo > 0)):
                            notices.append(_diagnosis(row, rescue=actor))
                            break
    return list(dict.fromkeys(notices))


def _derived_matches(clause, row):
    actor = _arm_order(clause, row)
    if actor is None:
        return
    delta = row.totals[actor] - row.totals[1 - actor]
    more, fewer = _MORE.search(clause), _FEWER.search(clause)
    if _DENIAL.search(clause) or _UNCERTAIN.search(clause) or (more and fewer):
        return
    for pattern in (_POINTS, _COUNT):
        matches = list(pattern.finditer(clause))
        if len(matches) != 1:
            continue
        for match in matches:
            surface = match["number"]
            value = Fraction(surface.replace("−", "-"))
            signed = surface.startswith(("+", "-", "−"))
            if pattern is _POINTS and (_DELTA.search(clause) or more or fewer or signed):
                expected = Fraction(delta * 100, row.size)
                if not signed:
                    expected = -expected if fewer else expected
                digits = len(surface.partition(".")[2])
                if expected >= 0 or signed:
                    if abs(value - expected) <= Fraction(1, 2 * 10**digits):
                        yield match, "percentage points"
            elif pattern is _COUNT:
                crossover = _CROSSOVER.search(clause)
                if _RESCUE.search(clause) or _ONLY.search(clause) or crossover:
                    lo, hi = row.only(1 - actor if crossover else actor)
                    lower, upper = _LOWER.search(clause), _UPPER.search(clause)
                    if ((lower and not upper and 0 <= value <= lo)
                            or (upper and not lower and hi <= value <= row.size)
                            or (not lower and not upper and value == lo == hi)):
                        yield match, ""
                elif not (_LOWER.search(clause) or _UPPER.search(clause)):
                    if (signed and value == delta and _DELTA.search(clause)
                            or more and value == delta and value > 0
                            or fewer and value == -delta and value > 0
                            or _DELTA.search(clause) and delta == 0 and value == 0):
                        yield match, ""


def _split_offsets(pattern, text):
    start = 0
    for separator in pattern.finditer(text):
        yield start, text[start:separator.start()]
        start = separator.end()
    yield start, text[start:]


def paired_derived_spans(passage, assertions, source_text, *, context=None):
    """Return narrow numeric spans for verified arithmetic in a named comparison.

    Each entry is (number_start, number_end, normalized_unit); an empty unit
    means that the derived value is a count. Offsets refer to the passage.
    """
    rows = prepare_paired_context(assertions, source_text) if context is None else context
    spans = set()
    if not rows:
        return spans
    for paragraph_start, paragraph in _split_offsets(re.compile(r"\n\s*\n"), passage):
        for sentence_start, sentence in _split_offsets(_SENTENCE, paragraph):
            for clause_start, clause in _split_offsets(_SEPARATE_NEGATIVE, sentence):
                selected = _candidates(clause, sentence, paragraph, rows)
                if len(selected) == 1 and not _INDEPENDENT.search(clause):
                    for match, unit in _derived_matches(clause, selected[0]):
                        start = paragraph_start + sentence_start + clause_start
                        left, right = match.span("number")
                        spans.add((start + left, start + right, unit))
    return spans
