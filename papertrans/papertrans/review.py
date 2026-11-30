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
}
SENTENCES = re.compile(r"(?<=[.!?。！？])\s+(?=[A-Z(])")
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


def candidates(segment: dict, raw: str, target: str) -> dict | None:
    if not target.strip() or segment["role"] not in {"body", "abstract", "caption", "table", "list", "footnote"}:
        return None
    sentences = []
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
    if verdict == "ok":
        return None
    source = response.get("source_sentence")
    target = response.get("target_sentence")
    detail = response.get("reason")
    suggestion = response.get("suggestion")
    if not all(isinstance(v, str) and v.strip() for v in (source, target, detail, suggestion)):
        return "missing_review_fields"
    if _ws_norm(source) not in _ws_norm(candidate["source"]) or _ws_norm(target) not in _ws_norm(candidate["target"]):
        return "unmatched_quote"
    return None


def evaluate(candidate: dict, response: dict) -> tuple[str, dict | None]:
    verdict = response.get("verdict")
    if candidate["revision"] != response.get("revision") or verdict not in ("ok", "uncertain", "error"):
        return "pending", None
    if verdict == "ok":
        return "ok", None
    source = response.get("source_sentence")
    target = response.get("target_sentence")
    detail = response.get("reason")
    suggestion = response.get("suggestion")
    if (not all(isinstance(v, str) and v.strip() for v in (source, target, detail, suggestion))
            or _ws_norm(source) not in _ws_norm(candidate["source"])
            or _ws_norm(target) not in _ws_norm(candidate["target"])):
        return "pending", None
    return verdict, {"type": "semantic_" + verdict, "severity": "fail" if verdict == "error" else "warn",
                     "source_sentence": source, "target_sentence": target, "detail": detail, "suggestion": suggestion}


GUIDANCE = {
    "source_formula_incomplete": ("提取后的公式疑似残缺", "按定位查看原 PDF，确认完整公式后修正源段，再翻译。"),
    "missing_translation": ("应译段落没有译文", "只补译这一段，原样保留占位符。"),
    "placeholder_order_changed": ("保护项次序发生变化", "核对每个数值或公式属于同一个对象。允许正常语序调整。"),
    "numeric_pair_mismatch": ("数值配给了错误的对象", "按原文恢复对象与百分比的对应关系。"),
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
    if not entries and not scope.get("unresolved"):
        lines.append("当前没有需要修改的结构或关系问题。")
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
