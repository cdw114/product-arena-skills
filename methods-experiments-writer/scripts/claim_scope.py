"""Audit explicitly scoped numeric comparisons without guessing missing context."""
import re
import math
import mew_lib as L


BENCHMARKS = {
    "median": r"中位数|median",
    "best": r"最佳|最好|best|longest[- ]lived",
}
MEASUREMENT_ROLES = {
    "component": "measurement component",
    "joint_inputs": "inputs used jointly for this result",
    "sensitivity": "documented sensitivity",
    "exclusive_constraint": "explicitly established exclusive constraint",
}


def required_evidence(rows, cited):
    """Include explicitly referenced operands and correction/uncertainty sources."""
    by_id = {r["eid"]: r for r in rows}
    required = set(cited)
    pending = list(required)
    while pending:
        row = by_id.get(pending.pop(), {})
        context = row.get("context") or {}
        if not isinstance(context, dict):
            continue
        refs = list(context.get("supersedes", [])) if isinstance(context.get("supersedes"), list) else []
        refs.append(context.get("uncertainty_eid"))
        ratio = context.get("ratio")
        if isinstance(ratio, dict):
            refs.extend(ratio.get(k) for k in ("numerator", "denominator"))
        for eid in refs:
            if isinstance(eid, str) and eid not in required:
                required.add(eid)
                pending.append(eid)
    return required


def validate_context(context):
    """Validate supplied annotations; they are source-review notes, not inferred facts."""
    if not isinstance(context, dict):
        raise ValueError("evidence context must be an object")
    allowed = {"subject", "population", "statistic", "metric", "version", "source_role", "benchmark",
               "scope_terms", "forbidden_scope_terms", "supersedes", "ratio", "uncertainty_eid",
               "measurement_roles"}
    if set(context) - allowed:
        raise ValueError("unknown context fields: " + ", ".join(sorted(set(context) - allowed)))
    for key in ("subject", "population", "statistic", "metric", "version", "source_role", "benchmark"):
        if key in context and not isinstance(context[key], str):
            raise ValueError("context.%s must be text" % key)
    if "measurement_roles" in context:
        roles = context["measurement_roles"]
        if (not isinstance(roles, dict) or not roles or roles.keys() - MEASUREMENT_ROLES.keys()
                or any(not isinstance(value, str) or not value.strip() for value in roles.values())):
            raise ValueError("context.measurement_roles must map known roles to nonempty source notes")
    if context.get("benchmark") not in (None, "best", "median"):
        raise ValueError("context.benchmark must be best or median")
    for key in ("scope_terms", "forbidden_scope_terms", "supersedes"):
        if key in context and (not isinstance(context[key], list) or
                               any(not isinstance(v, str) or not v.strip() for v in context[key])):
            raise ValueError("context.%s must be a list of nonempty strings" % key)
    if any(not re.fullmatch(r"E\d{4}", value) for value in context.get("supersedes", [])):
        raise ValueError("context.supersedes must contain evidence IDs")
    ratio = context.get("ratio")
    if ratio is not None:
        if not isinstance(ratio, dict) or not all(re.fullmatch(r"E\d{4}", str(ratio.get(k, "")))
                                                  for k in ("numerator", "denominator")):
            raise ValueError("context.ratio requires numerator and denominator evidence IDs")
        for key, default in (("relative_tolerance", 0.03), ("scale", 1)):
            value = ratio.get(key, default)
            if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value < 0:
                raise ValueError("context.ratio.%s must be a finite nonnegative number" % key)
        if ratio.get("relative_tolerance", 0.03) > 0.1 or ratio.get("scale", 1) == 0:
            raise ValueError("ratio tolerance must be <= 0.1 and scale must be positive (1 or 100 for fractions/percentages)")
    if context.get("uncertainty_eid") is not None and not re.fullmatch(r"E\d{4}", str(context["uncertainty_eid"])):
        raise ValueError("context.uncertainty_eid must be an evidence ID")


def source_excerpt(row, input_dir, work):
    if row.get("quote"):
        return row["quote"]
    if input_dir and row.get("source_file", "").lower().endswith(".pdf"):
        from pdf_sources import pages_for
        match = re.search(r"#page=(\d+):L(\d+)$", row["source_locator"])
        if match:
            record = pages_for(input_dir, work, row["source_file"])
            page = next((p["text"] for p in record["pages"] if p["page"] == int(match[1])), "")
            line = int(match[2])
            return "\n".join(page.splitlines()[max(0, line-3):line+2])
    return ""


def measurement_role_review(block, row, roles):
    notes = "; ".join(f"{label}: {roles[key]}" for key, label in MEASUREMENT_ROLES.items() if key in roles)
    claim = block.strip()
    component = re.escape(roles.get("component", "").strip())
    concerns = []
    if component:
        subject = rf"^(?:the\s+)?{component}\s+"
        estimate = r"(?:estimate[ds]?|fit(?:s|ted)?|derive[ds]?|infer(?:s|red)?)\b"
        if roles.get("joint_inputs") and re.match(subject + r"alone\s+" + estimate, claim, re.I):
            concerns.append("Check attribution of the estimate to the component alone against the joint inputs.")
        target = re.search(r"\b(?:sensitive|responsive)\s+to\s+([^.;!?]+)$", roles.get("sensitivity", "").strip().rstrip("."), re.I)
        if target and "exclusive_constraint" not in roles:
            # Narrow clause forms with an explicit subject or a shared subject
            # after the estimate. Leave looser phrasing to source review.
            exclusive = r"constrain(?:s|ed)?\s+only\s+" + re.escape(target[1].strip()) + r"(?=\s*(?:\[E\d{4}\]|[.!?]|$))"
            coordinated = r"(?:alone\s+)?" + estimate + r"[^,;.!?]*(?:\.\d[^,;.!?]*)*?\s+and\s+"
            if re.match(subject + rf"(?:{coordinated})?{exclusive}", claim, re.I):
                concerns.append("Check whether the source establishes an exclusive constraint on the stated sensitivity target.")
    message = "Compare this claim with the source roles: " + notes
    if concerns:
        message = " ".join(concerns) + " " + message
    elif "exclusive_constraint" not in roles:
        message += "; confirm any exclusivity against the source"
    return {"eid": row["eid"], "kind": "measurement_exclusivity_review" if concerns else "measurement_role_review",
            "message": message, "source_locator": row["source_locator"], "claim": claim}


def audit_comparisons(draft, rows, input_dir, work):
    issues, review = [], []
    by_id = {r["eid"]: r for r in rows}
    replacements = {}
    for row in rows:
        context = row.get("context")
        if isinstance(context, dict):
            for old_id in context.get("supersedes", []) if isinstance(context.get("supersedes", []), list) else []:
                if isinstance(old_id, str):
                    replacements.setdefault(old_id, []).append(row)
    for block in re.split(r"(?<=[。！？!?])\s*|\n|(?<=\.)\s+(?=[A-Z])", draft):
        if "TO-CONFIRM" in block:
            continue
        cited = [by_id[e] for e in re.findall(r"\[(E\d{4})\]", block) if e in by_id]
        for row in cited:
            context = row.get("context") or {}
            try:
                validate_context(context)
            except ValueError as error:
                issues.append({"eid": row["eid"], "kind": "invalid_context", "message": str(error)})
                continue
            roles = context.get("measurement_roles")
            if roles:
                review.append(measurement_role_review(block, row, roles))
            for newer in replacements.get(row["eid"], []):
                newer_context = newer.get("context") or {}
                required_scope = ("subject", "population", "metric")
                same_scope = (all(context.get(k) and context.get(k) == newer_context.get(k) for k in required_scope)
                              and not (context.get("statistic") and newer_context.get("statistic")
                                       and context["statistic"] != newer_context["statistic"]))
                history = re.search(r"更正前|原先|原始版本|原文曾|原报告|previously|originally|before.{0,12}correction|superseded", block, re.I)
                if same_scope and not history:
                    issues.append({"eid": row["eid"], "kind": "superseded_claim",
                                   "message": "this claim has a source-annotated replacement: " + newer["eid"] + "; use it or explicitly describe the original version"})
                elif not same_scope:
                    review.append({"eid": row["eid"], "kind": "correction_scope_review", "message": "a proposed correction lacks matching subject/population/metric: " + newer["eid"]})
            # Explicit scalar benchmark comparisons: require the benchmark term
            # immediately before this row's value, rather than anywhere in a paragraph.
            value = re.escape(str(row["value"]))
            benchmark_term = "|".join(BENCHMARKS.values())
            descriptor = rf"(?:(?!(?:{benchmark_term}))[A-Za-z\u3400-\u9fff \t-]){{0,42}}?"
            for key, term in BENCHMARKS.items():
                before = r"(?:" + term + r")" + descriptor + value + r"\s*(?:倍|times|fold)"
                after = value + r"\s*(?:倍|times|fold)(?:\s+(?:the|as|long|as|of)|的|于|相比)*\s*(?:" + term + r")"
                if not (re.search(before, block, re.I) or re.search(after, block, re.I)):
                    continue
                try:
                    source = source_excerpt(row, input_dir, work)
                except (OSError, ValueError):
                    source = ""  # The provenance audit records the source failure.
                actual = context.get("benchmark")
                if not actual:
                    candidates = [k for k, pattern in BENCHMARKS.items() if re.search(pattern, source, re.I)]
                    actual = candidates[0] if len(candidates) == 1 else None
                if actual and actual != key:
                    issues.append({"eid": row["eid"], "kind": "benchmark_mismatch",
                                   "message": "comparison uses %s; the source benchmark is %s" % (key, actual)})
                elif not actual:
                    review.append({"eid": row["eid"], "message": "benchmark requires source review"})
            for label in context.get("forbidden_scope_terms", []):
                if re.search(re.escape(label) + r"[^\n。.!?]{0,12}" + value + r"\s*(?:%|倍|/)", block, re.I):
                    issues.append({"eid": row["eid"], "kind": "population_mismatch",
                                   "message": "numeric claim uses an incompatible population: " + label})
            if context.get("scope_terms") and not any(term.casefold() in block.casefold() for term in context["scope_terms"]):
                review.append({"eid": row["eid"], "kind": "scope_not_stated",
                               "message": "check subject/population/metric in this claim; source scope: " +
                                          "; ".join(str(context[k]) for k in ("subject", "population", "metric", "statistic") if context.get(k))})
            uncertainty = context.get("uncertainty_eid")
            if uncertainty and uncertainty not in by_id:
                issues.append({"eid": row["eid"], "kind": "missing_uncertainty_operand", "message": "uncertainty references a missing evidence ID"})
            elif uncertainty and (uncertainty not in block or not re.search(r"±|\+\s*/\s*-|置信区间|confidence interval", block, re.I)):
                review.append({"eid": row["eid"], "kind": "uncertainty_review", "message": "preserve the reported uncertainty, interval and estimator: " + uncertainty})
            for old_id in context.get("supersedes", []):
                old = by_id.get(old_id)
                if old is None:
                    issues.append({"eid": row["eid"], "kind": "missing_superseded_evidence", "message": "supersedes references a missing evidence ID: " + old_id})
                    continue
                if old_id == row["eid"]:
                    issues.append({"eid": row["eid"], "kind": "invalid_correction", "message": "an evidence row cannot supersede itself"})
                    continue
                old_context = old.get("context") or {}
                if not isinstance(old_context, dict):
                    issues.append({"eid": old_id, "kind": "invalid_context", "message": "superseded evidence has invalid context"})
                    continue
                scope_keys = ("subject", "population", "metric", "statistic")
                if any(context.get(k) and old_context.get(k) and context[k] != old_context[k] for k in scope_keys):
                    issues.append({"eid": row["eid"], "kind": "correction_scope_mismatch", "message": "a correction cannot supersede a different population or metric: " + old_id})
                elif not any(context.get(k) and old_context.get(k) for k in scope_keys):
                    review.append({"eid": row["eid"], "kind": "correction_scope_review", "message": "verify which original claim the correction replaces: " + old_id})
            ratio = context.get("ratio")
            if ratio:
                operands = [by_id.get(ratio.get(k)) for k in ("numerator", "denominator")]
                if all(operands):
                    numerator, denominator = [L.norm_number(r["value"]) for r in operands]
                    result = L.norm_number(row["value"])
                    tolerance = ratio.get("relative_tolerance", 0.03)
                    if numerator is None or denominator in (None, 0) or result is None:
                        issues.append({"eid": row["eid"], "kind": "invalid_ratio_operand", "message": "ratio requires numeric values and a nonzero denominator"})
                    elif not L.same_number(numerator / denominator * ratio.get("scale", 1), result, tolerance):
                        issues.append({"eid": row["eid"], "kind": "ratio_mismatch",
                                       "message": "ratio differs from the cited numerator and denominator"})
                else:
                    issues.append({"eid": row["eid"], "kind": "missing_ratio_operand",
                                   "message": "ratio references a missing evidence ID"})
    return ([dict(items) for items in dict.fromkeys(tuple(i.items()) for i in issues)],
            [dict(items) for items in dict.fromkeys(tuple(i.items()) for i in review)])
