"""Prioritize translation passages where token preservation is insufficient."""
from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path

RELATIONS = {
    "pairing": r"\b(?:respectively|correspond(?:s|ing) to)\b",
    "comparison": r"\b(?:than|compared (?:with|to)|versus|increase[ds]?|decreas(?:e[ds]?|ing)|reduc(?:e[ds]?|tion)|significant(?:ly)?)\b",
    "negation_or_qualification": r"\b(?:not|no|without|neither|cannot|only|unless|at (?:least|most)|may|might|suggests?)\b",
    "condition_or_causality": r"\b(?:provided that|if|under the condition|because|due to|therefore|although|whereas|despite)\b",
    "reference": r"\b(?:the former|the latter|these (?:results|effects|values))\b",
    "process_linkage": r"\b(?:algorithm|method|procedure|model)\s+that\s+(?:identif(?:y|ies)|selects?|uses?|estimates?)\b|\b(?:because|as)\s+(?:they|it)\s+(?:require[sd]?|depend[sd]?|lead[s]?\s+to)\b",
}
SENTENCES = re.compile(r"(?<=[.!?。！？])\s+(?=[A-Z(])")
COORDINATED_WINDOW = re.compile(
    r"\b(?:or|and)\s+[A-Za-z][A-Za-z -]{0,60}?\s+within\s+"
    r"(\d+(?:\.\d+)?)\s+(hours?|days?|weeks?|months?|years?)\b", re.I,
)
TIME_UNITS_ZH = {"hour": "小时", "day": "(?:日|天)", "week": "(?:周|星期)", "month": "(?:个?月)", "year": "年"}
SIMPLE_PAIRS = re.compile(
    r"\b([A-Z][0-9]?)\s*(?:,\s*(?:and\s+)?|and\s+)([A-Z][0-9]?)\b.*?"
    r"(?<![\d.])([+−-]?\d+(?:\.\d+)?\s*%)\s*(?:,\s*(?:and\s+)?|and\s+)"
    r"([+−-]?\d+(?:\.\d+)?\s*%)\s*,?\s+respectively\b"
)


_ENTITY_STOP = {"In", "On", "At", "By", "For", "From", "With", "The", "This", "That", "These", "Those",
                "Both", "All", "Models", "Methods", "We", "Our", "Values", "Scores", "Results"}
_VAL_UNIT = r"[+−-]?\d+(?:\.\d+)?(?:\s*(?:[%％]|BLEU|TFLOPS|GFLOPS|FLOPs|ms|mg|kg|s|h|hrs))?"
_ENTITY_TOK = r"[A-Z][A-Za-z0-9\-]{0,20}"
_ENTITY_LIST_RE = re.compile(
    rf"\b({_ENTITY_TOK}(?:\s*,\s*{_ENTITY_TOK}){{0,2}}\s*(?:,\s*and\s+|\s+and\s+){_ENTITY_TOK})\b"
)
_VAL_RESPECTIVELY_RE = re.compile(
    rf"(?<![A-Za-z0-9.])({_VAL_UNIT}(?:\s*,\s*{_VAL_UNIT}){{0,2}}\s*(?:,\s*and\s+|\s+and\s+){_VAL_UNIT})\s*,?\s+respectively\b"
)
_FOR_ENTITY_RESPECTIVELY_RE = re.compile(
    rf"(?:for|on|of)\s+({_ENTITY_TOK}(?:\s*,\s*{_ENTITY_TOK}){{0,2}}\s*(?:,\s*and\s+|\s+and\s+){_ENTITY_TOK})\s*,?\s+respectively\b"
)
_SIGNIFICANCE_COORDINATOR = re.compile(r"\b(?:and|but)\s+(?:statistically\s+)?significantly\b", re.I)
_COMPARISON_PERCENT = re.compile(
    r"\b(?P<comparison>(?:outperform(?:s|ed)?|beat(?:s)?|exceed(?:s|ed)?)\s+[A-Za-z0-9'’\-]+)"
    r"\s+(?:on|in|for)\s+(?P<percent>\d+(?:\.\d+)?)\s*%\s+of\s+"
    r"(?:the\s+)?(?:(?P<count>[\d,]+)\s+)?(?P<population>[A-Za-z]+)\s*(?=[.,;!?)]|$)", re.I,
)
_PERCENTAGE = re.compile(r"(?<![\d.])\d+(?:\.\d+)?\s*[%％]")
_TARGET_SENTENCES = re.compile(r"[。！？；;\n]+|(?<=[.!?])[ \t]+")
_TARGET_PARENTHESES = re.compile(r"（[^（）]*）|\([^()]*\)")


def _split_list(expr: str) -> list[str]:
    parts = re.split(r"\s*(?:,\s*and\s+|\s+and\s+|,)\s*", expr.strip())
    return [p.strip() for p in parts if p.strip()]


def _norm_val(v: str) -> str:
    return re.sub(r"\s+", "", v).replace("−", "-").replace("％", "%")


def swapped_pairs(source: str, target: str) -> list[dict]:
    """Catch entity-value swaps in 2..4 item `respectively` constructions (percentages or numeric values)."""
    issues = []
    for sentence in SENTENCES.split(source):
        entities: list[str] = []
        raw_vals: list[str] = []
        m_vr = _VAL_RESPECTIVELY_RE.search(sentence)
        if m_vr:
            raw_vals = _split_list(m_vr.group(1))
            prefix = sentence[:m_vr.start()]
            ent_matches = list(_ENTITY_LIST_RE.finditer(prefix))
            for em in reversed(ent_matches):
                cands = _split_list(em.group(1))
                if len(cands) == len(raw_vals) and all(c not in _ENTITY_STOP for c in cands):
                    entities = cands
                    break
        else:
            m_er = _FOR_ENTITY_RESPECTIVELY_RE.search(sentence)
            if m_er:
                cands = _split_list(m_er.group(1))
                if 2 <= len(cands) <= 4 and all(c not in _ENTITY_STOP for c in cands):
                    prefix = sentence[:m_er.start()]
                    m_vals = re.search(
                        rf"({_VAL_UNIT}(?:\s*,\s*{_VAL_UNIT}){{0,2}}\s*(?:,\s*and\s+|\s+and\s+){_VAL_UNIT})\s*$",
                        prefix.strip(),
                    )
                    if m_vals:
                        raw_vals = _split_list(m_vals.group(1))
                        if len(raw_vals) == len(cands):
                            entities = cands
        if not (2 <= len(entities) <= 4) or len(set(entities)) != len(entities):
            continue
        expected = [_norm_val(v) for v in raw_vals]
        if len(set(expected)) != len(expected):
            continue
        alt = "|".join(re.escape(e) for e in sorted(entities, key=len, reverse=True))
        label_matches = list(re.finditer(rf"(?<![A-Za-z0-9\-])(?:{alt})(?![A-Za-z0-9\-])", target))
        labels = [m.group() for m in label_matches]
        if sorted(labels) != sorted(entities):
            continue
        lo = max(0, label_matches[0].start() - 40)
        hi = min(len(target), label_matches[-1].end() + 100)
        window = target[lo:hi]
        is_pct = all("%" in v for v in expected)
        val_pat = (
            r"(?<![\d.])[+−-]?\d+(?:\.\d+)?\s*[%％]"
            if is_pct
            else r"(?<![A-Za-z0-9.])[+−-]?\d+(?:\.\d+)?(?:\s*(?:[%％]|BLEU|TFLOPS|GFLOPS|FLOPs|ms|mg|kg|s|h|hrs))?"
        )
        values = [_norm_val(v) for v in re.findall(val_pat, window)]
        if sorted(values) != sorted(expected):
            values = [_norm_val(v) for v in re.findall(val_pat, target)]
        if sorted(values) != sorted(expected):
            continue
        correct = dict(zip(entities, expected))
        actual = dict(zip(labels, values))
        if actual != correct:
            issues.append({"type": "numeric_pair_mismatch", "severity": "fail", "source_sentence": sentence,
                           "expected_pairs": correct, "target_pairs": actual,
                           "detail": "译文将对象与原文不同的数值或百分比配对。",
                           "suggestion": "按原文恢复对象与数值的对应关系。"})
    return issues


def significance_percentages(source: str, target: str, lang: str) -> list[dict]:
    """Check paired overall/significant rates when the source repeats the comparison and population."""
    if lang != "zh":
        return []
    issues = []
    for sentence in SENTENCES.split(source):
        parts = _SIGNIFICANCE_COORDINATOR.split(sentence, maxsplit=1)
        if len(parts) != 2:
            continue
        total, significant = (_COMPARISON_PERCENT.search(part) for part in parts)
        if (not total or not significant
                or any(total[k].lower() != significant[k].lower() for k in ("comparison", "population"))
                or total["percent"] == significant["percent"]
                or (significant["count"] and significant["count"] != total["count"])):
            continue
        values = {total["percent"] + "%", significant["percent"] + "%"}
        for translated_sentence in _TARGET_SENTENCES.split(target):
            # Inline P values and sample sizes belong to the comparison clause,
            # and their commas are not boundaries between translated clauses.
            cleaned = _TARGET_PARENTHESES.sub(
                lambda m: m[0] if _PERCENTAGE.search(m[0]) or "显著" in m[0] else "", translated_sentence,
            )
            if sorted(_norm_val(m[0]) for m in _PERCENTAGE.finditer(cleaned)) != sorted(values):
                continue
            clauses = re.split(r"[,，]|并(?=在|显著)|而(?=在|显著)", cleaned)
            labels = [(i, m) for i, clause in enumerate(clauses) if "显著" in clause
                      for m in _PERCENTAGE.finditer(clause)]
            if len(labels) != 1:
                continue
            i, value = labels[0]
            if _norm_val(value[0]) != significant["percent"] + "%":
                issues.append({"type": "numeric_pair_mismatch", "severity": "fail",
                               "source_sentence": sentence, "target_sentence": translated_sentence,
                               "detail": "译文互换了总体占优比例与显著占优比例。",
                               "suggestion": "分别按原文对应总体占优比例和显著占优比例。"})
            elif i and re.search(r"其中[ \t]*$", clauses[i][:value.start()]):
                prior = clauses[i - 1].strip()
                explicitly_global = bool(re.search(r"(?:全部|所有)\s*(?:[\d,]+\s*个?)?\s*目标(?:中|里)?$", prior))
                if not explicitly_global and any(_PERCENTAGE.search(clause) for clause in clauses[:i]):
                    issues.append({"type": "significance_denominator_ambiguous", "severity": "warn",
                                   "source_sentence": sentence, "target_sentence": translated_sentence,
                                   "detail": "「其中」可能把显著占优比例限缩到前句的占优目标子集。原文复用同一目标总体。",
                                   "suggestion": "直接写明两个比例以同一批目标为分母。"})
            break
    return issues


def check_table_windows(source_rows: list, target_rows: list, lang: str) -> tuple[list, list]:
    """Identify and check shared time windows in table cells."""
    checks, issues = [], []
    for row_number, (source, target) in enumerate(zip(source_rows, target_rows), 1):
        for column, (src_cell, tgt_cell) in enumerate(zip(source, target), 1):
            match = COORDINATED_WINDOW.search(src_cell)
            if not match:
                continue
            checks.append({"source_sentence": src_cell, "target_sentence": tgt_cell,
                           "row": row_number, "column": column, "checks": ["shared_time_window"]})
            if lang != "zh":
                continue
            duration = re.escape(match[1]) + r"\s*" + TIME_UNITS_ZH[match[2].lower().rstrip("s")]
            link = "(?:或(?:者)?|和|以及|与|及)"
            window = r"(?:" + duration + r"(?:\s*(?:内|之内))|(?:在|于)\s*" + duration + ")"
            # A time phrase after the coordinator can otherwise appear to
            # limit only the second outcome in a composite endpoint.
            head = re.split(link, tgt_cell, maxsplit=1)[0]
            if re.search(link + r"\s*(?:(?:在|于)\s*)?" + duration + r"\s*(?:内|之内)", tgt_cell) and not re.search(window, head):
                issues.append({"type": "time_window_scope_ambiguous", "severity": "warn",
                               "source_sentence": src_cell, "target_sentence": tgt_cell,
                               "row": row_number, "column": column,
                               "detail": "时间窗可能只修饰连词后的结局。",
                               "suggestion": "把时间窗提到并列结局之前，或明确注明它适用于所有结局。"})
    return checks, issues


def source_checks(segment: dict) -> list[dict]:
    """The source-side review questions are available to both the translator and reviewer."""
    sentences = []
    if segment["role"] not in {"body", "abstract", "caption", "table", "list", "footnote"}:
        return sentences
    for sentence in SENTENCES.split(segment["text"]):
        kinds = [kind for kind, pattern in RELATIONS.items() if re.search(pattern, sentence, re.I)]
        if not kinds:
            continue
        strong = any(k in ("pairing", "reference", "comparison") for k in kinds)
        has_metric_or_num = bool(re.search(r"\d|%|improve|reduc|increas|decreas|accurac|loss|error|outperform|similar|identical", sentence, re.I))
        if not strong:
            if "negation_or_qualification" in kinds and not has_metric_or_num:
                if "condition_or_causality" not in kinds or len(sentence) < 40:
                    continue
            elif "condition_or_causality" in kinds and len(sentence) < 40:
                continue
        sentences.append({"source_sentence": sentence, "checks": kinds})
    return sentences


def candidates(segment: dict, raw: str, target: str, table_checks: list | None = None) -> dict | None:
    if not target.strip() or segment["role"] not in {"body", "abstract", "caption", "table", "list", "footnote"}:
        return None
    sentences = list(table_checks or []) + source_checks(segment)
    if not sentences:
        return None
    data = {"id": segment["id"], "page": segment["page"], "locators": segment.get("locators", []),
            "source": segment["text"], "target": target, "masked_target": raw, "sentences": sentences}
    data["revision"] = hashlib.sha256(json.dumps(data, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
    return data


def read_reviews(path: Path) -> dict:
    if not path.is_file():
        return {}
    reviews = json.loads(path.read_text(encoding="utf-8-sig"))
    if not isinstance(reviews, dict) or any(not isinstance(v, dict) for v in reviews.values()):
        raise ValueError("semantic_review.json must map segment IDs to review objects")
    return reviews


def _ws_norm(s: str) -> str:
    return " ".join(s.split())


def diagnose(candidate: dict, response: dict) -> str | None:
    if not response:
        return None
    verdict = response.get("verdict")
    if candidate["revision"] != response.get("revision"):
        return "stale_revision"
    if verdict not in ("ok", "uncertain", "error"):
        return "invalid_verdict"
    if verdict == "ok" and not any(set(s["checks"]) & {"shared_time_window","process_linkage"} for s in candidate["sentences"]):
        return None
    source = response.get("source_sentence")
    target = response.get("target_sentence")
    detail = response.get("reason")
    suggestion = response.get("suggestion")
    fields = (source, target, detail) if verdict == "ok" else (source, target, detail, suggestion)
    if not all(isinstance(v, str) and v.strip() for v in fields):
        return "missing_review_fields"
    if _ws_norm(source) not in _ws_norm(candidate["source"]) or _ws_norm(target) not in _ws_norm(candidate["target"]):
        return "unmatched_quote"
    if verdict == "ok":
        expected = [s for s in candidate["sentences"] if "shared_time_window" in s["checks"]]
        if not all(_ws_norm(s["source_sentence"]) in _ws_norm(source)
                   and _ws_norm(s["target_sentence"]) in _ws_norm(target) for s in expected):
            return "missing_time_window_evidence"
        if any(_ws_norm(s["source_sentence"]) not in _ws_norm(source) for s in candidate["sentences"]
               if "process_linkage" in s["checks"]):
            return "missing_process_linkage_evidence"
    return None


def evaluate(candidate: dict, response: dict) -> tuple[str, dict | None]:
    verdict = response.get("verdict")
    if not response or diagnose(candidate, response):
        return "pending", None
    if verdict == "ok":
        return "ok", None
    source = response.get("source_sentence")
    target = response.get("target_sentence")
    detail = response.get("reason")
    suggestion = response.get("suggestion")
    return verdict, {"type": "semantic_" + verdict, "severity": "fail" if verdict == "error" else "warn",
                     "source_sentence": source, "target_sentence": target, "detail": detail, "suggestion": suggestion}


GUIDANCE = {
    "source_formula_incomplete": ("提取后的公式疑似残缺", "按定位查看原 PDF，确认完整公式后修正源段，再翻译。"),
    "source_formula_unreviewed": ("扫描件公式或数学符号待复核", "按位置核对公式、上下标和式号。用原文校正文件登记核对结果。"),
    "missing_translation": ("应译段落没有译文", "只补译这一段，原样保留占位符。"),
    "placeholder_order_changed": ("保护项次序发生变化", "核对每个数值或公式属于同一个对象。允许正常语序调整。"),
    "quantity_unit_duplicated": ("数值后的单位或百分号重复", "逐项核对原文并删除额外的单位或百分号。"),
    "numeric_pair_mismatch": ("数值配给了错误的对象", "按原文恢复对象与百分比的对应关系。"),
    "significance_denominator_ambiguous": ("显著占优比例的分母不明确", "核对两个比例对应的目标总体。"),
    "verbatim_modified": ("应原样保留的公式或刻度发生改动", "原样保留该段。"),
}


def write_report(path: Path, verification: dict, scope: dict) -> None:
    pending = len(verification.get("review_queue", []))
    lines = ["# 译文核验", "", f"待语义复核段落 {pending}。", ""]
    for item in scope.get("unresolved", []):
        lines.append(f"- 范围待确认「{item['selector']}」（{item['reason']}）。请回到原 PDF 检查。")
    entries = [(row, issue) for row in verification["segments"] for issue in row["issues"]
               if issue.get("severity") in ("fail", "warn") and not issue["type"].startswith(("too_short", "too_long"))]
    entries.sort(key=lambda x: x[1]["severity"] != "fail")
    for row, issue in entries:
        name, suggestion = GUIDANCE.get(issue["type"], (issue["type"], "对照原文，确认后仅修订该处。"))
        pages = ", ".join(map(str, row.get("pages") or [row.get("page", "?")]))
        lines.extend(["", f"## {row['id']} · 第 {pages} 页 · {name}（{issue['severity']}）", "",
                      f"- 原文　{issue.get('source_sentence') or row.get('source', '')}",
                      f"- 译文　{issue.get('target_sentence') or row.get('target') or '（缺失）'}",
                      f"- 原因　{issue.get('detail', name)}",
                      f"- 建议　{issue.get('suggestion', suggestion)}"])
    if not entries and not scope.get("unresolved") and not pending:
        lines.append("当前没有需要修改的结构或关系问题。")
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
