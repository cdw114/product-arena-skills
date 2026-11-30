"""Structured observations, claim rendering, and two-sided conflict records."""
from __future__ import annotations

import re

from kg_common import _normalize_math_text, _parse_decimal, evidence_anchor, value_grounded_in_quotes

LABELS = {
    "population": "人群", "group": "组别", "comparator": "对照", "timepoint": "时点",
    "method": "方法", "date": "日期", "outcome": "终点", "denominator_basis": "分母口径",
    "value": "数值", "numerator": "分子", "denominator": "分母", "operator": "比较符",
    "unit": "单位", "effect_type": "效应量类型", "estimate": "效应量",
    "interval_type": "区间类型", "interval": "区间", "p_value": "p 值",
    "dispersion_type": "离散度类型", "dispersion": "离散度",
}
NUMERIC_FIELDS = {"value", "numerator", "denominator", "estimate", "p_value", "dispersion"}
LIMIT_KINDS = {"not_reported", "unreadable", "insufficient_evidence", "out_of_scope", "source_discrepancy"}
OPERATORS = {"≤": "≤", "⩽": "≤", "<=": "≤", "≥": "≥", "⩾": "≥", ">=": "≥",
             "<": "<", ">": ">", "≈": "≈", "~": "≈", "=": "="}
COUNT_TOKENS = re.compile(r"(?<![\w.·])([+-]?\d+(?:[.·]\d+)?)\s*(%?)")


def _words(text):
    return " ".join(str(text).casefold().split())


def _basis_words(text):
    return sorted(word for word in re.findall(r"[\w-]+", _words(text))
                  if word not in {"the", "a", "was", "were", "is", "are"})


def observation_errors(edge, review_text=None):
    observation = edge.get("observation")
    if not isinstance(observation, dict) or not (observation.keys() & (NUMERIC_FIELDS - {"p_value", "dispersion"})):
        return ["observation requires a structured value, count or estimate"]
    review_text = review_text or {}
    errors, contexts, passages, values = [], {}, {}, {}
    for field, entry in observation.items():
        if field not in LABELS or not isinstance(entry, dict):
            errors.append(f"invalid observation field {field}")
            continue
        raw, context, value = entry.get("raw"), entry.get("context"), entry.get("value")
        if not isinstance(raw, str) or not raw.strip() or value is None:
            errors.append(f"{field} requires value and raw text")
            continue
        if entry.get("visual_id") and not entry.get("paragraph_id"):
            errors.append(f"{field} requires paragraph_id to link its PDF review")
            continue
        context = context if context is not None else raw
        if not isinstance(context, str):
            errors.append(f"{field} context must be text")
            continue
        matches = [
            review_text.get((ev.get("source_id"), ev.get("page"), entry["visual_id"]), "")
            if entry.get("visual_id") else ev["quote"]
            for ev in edge.get("evidence", [])
            if (not entry.get("paragraph_id") or entry["paragraph_id"] == ev["paragraph_id"])
        ]
        passages[field] = [quote for quote in matches if context in quote]
        if raw not in context or not passages[field]:
            errors.append(f"{field} context is not part of its cited passage or visual transcription")
            continue
        if field in NUMERIC_FIELDS:
            number = _parse_decimal(value)
            # Validate the whole token. A hit elsewhere in the row cannot justify a different field.
            valid = (
                number is not None and _parse_decimal(raw) == number
                and re.search(r"(?<!\d)(?<!\d[.·,])" + re.escape(raw) + r"(?!\d|[.·,]\d)", context) is not None
            )
            if field in {"numerator", "denominator"}:
                valid = valid and number == number.to_integral_value() and number >= 0
        elif field == "interval":
            valid = isinstance(value, list) and len(value) == 2
            if valid:
                low, high = map(_parse_decimal, value)
                valid = (low is not None and high is not None and low <= high
                         and value_grounded_in_quotes(f"{low}–{high}", [raw]))
        elif field == "operator":
            valid = value in OPERATORS and OPERATORS.get(raw.strip()) == OPERATORS[value]
        else:
            valid = isinstance(value, str) and " ".join(value.split()) == " ".join(raw.split())
        if not valid:
            errors.append(f"{field} value does not match its raw expression")
        else:
            contexts[field], values[field] = context, value

    if "denominator" in values and "numerator" in values:
        numerator, denominator = (_parse_decimal(values[key]) for key in ("numerator", "denominator"))
        if denominator <= 0 or numerator > denominator:
            errors.append("count exceeds its denominator")
        count_pair = (rf"(?<![\d.]){int(numerator)}\s*(?:\([^()]+%\)\s*)?"
                      rf"(?:/|of|out of)\s*{int(denominator)}(?![\d.])")
        if not any(re.search(count_pair, context, re.I) for context in contexts.values()):
            basis = _words(values.get("denominator_basis", ""))
            group = _words(values.get("group", ""))
            keys = ("numerator", "denominator")
            if not basis or not group or not all(
                group in _words(contexts[key])
                and [_parse_decimal(token) for token, percent in COUNT_TOKENS.findall(contexts[key]) if not percent]
                == [_parse_decimal(values[key])]
                and _basis_words(observation[key].get("basis_raw", basis)) == _basis_words(basis)
                and any(_words(observation[key].get("basis_raw", basis)) in _words(quote) for quote in passages[key])
                for key in keys
            ):
                errors.append("numerator and denominator need one expression or matching group and denominator basis in both contexts")
    if "estimate" in values and "effect_type" not in values:
        errors.append("estimate requires an evidence-backed effect_type")
    if "interval" in values and ("interval_type" not in values or "estimate" not in values):
        errors.append("interval requires its type and estimate")
    if {"interval", "interval_type", "estimate", "effect_type"} <= values.keys() and not any(
        all(str(observation[field]["raw"]) in context
            for field in ("interval", "interval_type", "estimate", "effect_type"))
        for context in contexts.values()
    ):
        errors.append("effect type, estimate and interval must share an evidence context")
    if "dispersion" in values and "value" in values:
        expression = f"{values['value']} ± {values['dispersion']}"
        if not value_grounded_in_quotes(expression, [contexts["value"], contexts["dispersion"]]):
            errors.append("value and dispersion must belong to the same expression")
    if "operator" in values and "value" in values:
        bound = OPERATORS[values["operator"]] + str(values["value"])
        if not value_grounded_in_quotes(bound, [contexts["operator"], contexts["value"]]):
            errors.append("operator and value must be adjacent in the evidence")
    elif "value" in values:
        raw_value = re.escape(_normalize_math_text(observation["value"]["raw"]))
        mentions = [
            match[1]
            for quote in passages["value"]
            for match in re.finditer(r"([<>≤≥≈~]=?\s*)?(?<!\d)(?<!\d[.·,])" + raw_value
                                     + r"(?!\d|[.·,]\d)", _normalize_math_text(quote))
        ]
        if mentions and all(mentions):
            errors.append("value is only reported with a qualifier; record its operator")
    legacy_value = edge.get("value")
    if legacy_value is not None:
        numeric = _parse_decimal(legacy_value)
        same_value = numeric is not None and any(
            _parse_decimal(values.get(field)) == numeric for field in ("value", "numerator", "estimate")
        )
        if not same_value and "value" in values:
            if "operator" in values:
                same_value = value_grounded_in_quotes(legacy_value, [OPERATORS[values["operator"]] + str(values["value"])])
            if "dispersion" in values:
                same_value = same_value or value_grounded_in_quotes(
                    legacy_value, [f"{values['value']} ± {values['dispersion']}"]
                )
        if not same_value:
            errors.append("edge value disagrees with its structured observation")
    if re.search(r"\d", edge.get("conditions", "")):
        errors.append("numeric conditions belong in the anchored observation fields")
    if edge.get("unit") and edge["unit"] != values.get("unit"):
        errors.append("edge unit disagrees with its anchored observation unit")
    return errors


def render_observation(item):
    def display(field):
        val = item["observation"][field]["value"]
        return "–".join(map(str, val)) if isinstance(val, list) else str(val)

    return "；".join(f"{LABELS[field]} {display(field)}"
                    for field in LABELS if field in item["observation"])


def resolve_claims(claims, items, query_result, evidence):
    """Use exact item-and-passage citations and return the canonical answer and support IDs."""
    if not isinstance(claims, list) or not claims:
        raise ValueError("claims must be a nonempty array")
    renderings, support = [], []
    for claim in claims:
        citations = claim.get("citations")
        if not isinstance(citations, list) or not citations:
            raise ValueError("each claim requires citations")
        selected = []
        for cite in citations:
            matches = [
                ev for ev in evidence if ev["attached_to"] == cite.get("item")
                and ev["paragraph_id"] == cite.get("paragraph_id")
                and (not cite.get("source_id") or ev["source_id"] == cite["source_id"])
                and (not cite.get("quote") or ev["quote"] == cite["quote"])
            ]
            if len(matches) != 1:
                raise ValueError("claim citation must identify one returned item and exact passage")
            selected.append(matches[0])
        ids = {ev["attached_to"] for ev in selected}
        support.extend(ev["attached_to"] for ev in selected)
        kind = claim.get("kind")
        if kind == "observation":
            item = items.get(claim.get("edge"), {})
            if item.get("type") != "reports_value" or not item.get("observation") or item["id"] not in ids:
                raise ValueError("observation claim must cite a returned reports_value edge with structured fields")
            selected_pages = {ev["paragraph_id"] for ev in selected if ev["attached_to"] == item["id"]}
            for field in item["observation"].values():
                if field.get("paragraph_id") and field["paragraph_id"] not in selected_pages:
                    raise ValueError("observation claim omits a passage used by its fields")
                if not field.get("visual_id") and not any(
                    field.get("context", field.get("raw", "")) in ev["quote"]
                    for ev in selected if ev["attached_to"] == item["id"]
                ):
                    raise ValueError("observation claim omits the exact excerpt used by a field")
            renderings.append(render_observation(item))
        elif kind == "path":
            result = query_result or {}
            routes = result.get("paths")
            index = claim.get("route")
            if routes is not None:
                if type(index) is not int or not 0 <= index < len(routes):
                    raise ValueError("path claim must select a route returned by the query")
                steps = routes[index]["path_steps"]
            else:
                steps = result.get("path_steps", [])
            if not steps or any(step["edge"] not in ids for step in steps):
                raise ValueError("path claim must cite every ordered edge of the executed path")
            renderings.append("；".join(
                f"{step['from']} --{step['type']} [{step['edge']}]--> {step['to']}"
                + (" (reverse traversal)" if step["direction"] == "reverse" else "")
                + (f" ({items[step['edge']]['claim_kind']})" if items[step["edge"]].get("claim_kind") else "")
                for step in steps
            ))
        elif kind == "quote":
            renderings.append("\n".join(ev["quote"] for ev in selected))
        elif kind == "interpretation":
            text = claim.get("text")
            if not isinstance(text, str) or not text.strip():
                raise ValueError("interpretation requires text")
            if re.search(r"(?<![A-Za-z0-9_])\d", text):
                raise ValueError("quote or render numeric assertions from structured observations")
            renderings.append("解释（需复核）：" + text.strip())
        else:
            raise ValueError(f"unknown claim kind {kind!r}")
    return "\n".join(renderings), list(dict.fromkeys(support))


def limitation_errors(limitations):
    if not isinstance(limitations, list):
        return ["limitations must be an array"]
    return ["each limitation requires reason, statement, and a boolean blocking flag"
            for item in limitations if not isinstance(item, dict) or item.get("reason") not in LIMIT_KINDS
            or not isinstance(item.get("statement"), str) or not item["statement"].strip()
            or type(item.get("blocking")) is not bool]


def edge_conflict(edge):
    """Return a conflict only when two distinct quotations support the comparison."""
    if edge.get("type") not in ("contradicts", "conflicts_with"):
        return None
    details = edge.get("conflict") or {}
    evidence = edge.get("evidence", [])
    left = next((e for e in evidence if evidence_anchor(e) == evidence_anchor(details.get("evidence_a", {}))), None)
    right = next((e for e in evidence if evidence_anchor(e) == evidence_anchor(details.get("evidence_b", {}))), None)
    subject = details.get("comparison")
    if not left or not right or evidence_anchor(left) == evidence_anchor(right) or not subject:
        return None
    if any(_words(details.get(key) or subject) not in _words(item["quote"])
           for key, item in (("label_a", left), ("label_b", right))):
        return None
    return {"a": edge["src"], "b": edge["dst"], "edge": edge["id"], "comparison": subject,
            "kind": details.get("kind", "source_discrepancy"), "description": details.get("description") or subject,
            "evidence_a": left, "evidence_b": right, "resolution": "both_statements_kept"}
