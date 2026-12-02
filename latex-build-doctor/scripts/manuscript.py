"""Check manuscript evidence coverage and record the boundary of factual review.

Paths in a plan are relative to --out. This module never edits manuscripts.
"""

import argparse
from decimal import Decimal, InvalidOperation
import hashlib
import json
from pathlib import Path
import re


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def read_utf8(path):
    try:
        text = path.read_text(encoding="utf-8-sig")
    except UnicodeDecodeError as exc:
        raise ValueError(f"{path.name}: invalid UTF-8 at byte {exc.start + 1}") from exc
    bad_character = re.search(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f\ufeff\ufffd]", text)
    if bad_character:
        line = text.count("\n", 0, bad_character.start()) + 1
        raise ValueError(f"{path.name}:{line}: unexpected U+{ord(bad_character[0]):04X}; check source encoding")
    return text


def local_file(root, name):
    if not isinstance(name, str) or not name:
        raise ValueError("a relative file path is required")
    path = (root / name).resolve()
    if root != path and root not in path.parents:
        raise ValueError("file path leaves the output directory")
    if not path.is_file():
        raise ValueError("file does not exist: " + name)
    return path


def visible_source(text):
    blank = lambda match: "\n" * match[0].count("\n")
    text = re.sub(r"\\begin\{(verbatim\*?|lstlisting|minted)\}.*?\\end\{\1\}", blank, text, flags=re.S)
    text = re.sub(r"(?<!\\)%[^\n]*", "", text)
    text = re.sub(r"\A.*?\\begin\{document\}", blank, text, flags=re.S)
    return text.split(r"\end{document}", 1)[0]


def body_source(text):
    text = visible_source(text)
    text = re.split(r"\\(?:section\*?\{参考文献\}|begin\{thebibliography\})", text)[0]
    return re.sub(r"\\begin\{(abstract|table\*?|equation\*?|align\*?|longtable)\}.*?\\end\{\1\}",
                  lambda match: "\n" * match[0].count("\n"), text, flags=re.S)


def han_count(text):
    text = body_source(text)
    text = re.sub(r"\$\$.*?\$\$|\$[^$]*\$|\\\[.*?\\\]|\\\(.*?\\\)", "", text, flags=re.S)
    text = re.sub(r"\\(?:caption|label|evidence|cite|ref|eqref)\{[^{}]*\}", "", text)
    return len(re.findall(r"[\u3400-\u4dbf\u4e00-\u9fff]", text))


def check_differences(records, cited_ids):
    if not isinstance(records, list):
        raise ValueError("difference_checks must be an array")
    checked, errors = [], []
    for record in records:
        if not isinstance(record, dict):
            raise ValueError("difference checks must be objects")
        identifier = record.get("id")
        unit = record.get("unit")
        if not isinstance(identifier, str) or identifier not in cited_ids:
            errors.append("difference check must reference a cited evidence id")
            continue
        if not isinstance(unit, str) or not unit.strip():
            errors.append(f"{identifier}: difference check needs a common unit")
            continue
        try:
            minuend, subtrahend, result, tolerance = (
                Decimal(str(value)) for value in (record.get("minuend"), record.get("subtrahend"),
                                                  record.get("result"), record.get("tolerance", 0)))
        except InvalidOperation:
            errors.append(f"{identifier}: difference check needs decimal inputs, result and optional tolerance")
            continue
        if not all(number.is_finite() for number in (minuend, subtrahend, result, tolerance)) or tolerance < 0:
            errors.append(f"{identifier}: difference check needs finite values and nonnegative tolerance")
            continue
        actual = minuend - subtrahend
        passed = abs(actual - result) <= tolerance
        checked.append({"id": identifier, "actual": str(actual), "result": str(result),
                        "unit": unit, "tolerance": str(tolerance), "status": "pass" if passed else "fail"})
        if not passed:
            errors.append(f"{identifier}: difference is {actual} {unit}, recorded as {result} {unit}")
    return checked, errors


def inspect_project(root, spec):
    errors, unverified = [], []
    source = local_file(root, spec["source"])
    evidence = local_file(root, spec["evidence"])
    data = json.loads(read_utf8(evidence))
    entries = data.get("entries", data.get("items", []))
    if not isinstance(entries, list) or not entries:
        raise ValueError("evidence entries/items must be a nonempty array")
    ids = [e.get("id") for e in entries if isinstance(e, dict)]
    if len(ids) != len(entries) or any(not isinstance(i, str) or not i.strip() for i in ids):
        raise ValueError("each evidence entry needs a nonempty string id")
    if len(set(ids)) != len(ids):
        errors.append("duplicate evidence ids")
    defined = set(ids)
    text = read_utf8(source)
    body = body_source(text)
    # Explicit markers also reveal ids missing from the evidence registry.
    cited = set()
    for match in re.finditer(r"\\evidence\{([^{}]*)\}", body):
        cited.update(i.strip() for i in match[1].split(",") if i.strip())
    # Read historical plain identifiers without counting comments or preambles.
    for identifier in defined:
        if re.search(r"(?<![\w-])" + re.escape(identifier) + r"(?![\w-])", body):
            cited.add(identifier)
    supplementary = set()
    locations = {}
    lines = body.splitlines()
    for entry in entries:
        identifier = entry["id"]
        filename = entry.get("file", entry.get("source_file", ""))
        kind = entry.get("source_kind")
        if kind == "supplement" or (kind is None and (
                "补充材料" in filename or "supplement" in filename.lower())):
            supplementary.add(identifier)
        pages = entry.get("pdf_pages", [entry.get("pdf_page")])
        if (not isinstance(pages, list) or not pages or
                any(type(p) is not int or p < 1 for p in pages)):
            errors.append(identifier + ": valid physical PDF pages are required")
        if not filename or not entry.get("claim") or not entry.get("quote"):
            errors.append(identifier + ": source, claim and quotation are required")
        locations[identifier] = [i + 1 for i, line in enumerate(lines)
                                 if re.search(r"(?<![\w-])" + re.escape(identifier) + r"(?![\w-])", line)] if identifier in cited else []
    unused = sorted(defined - cited)
    if unused:
        errors.append("unused evidence ids: " + ", ".join(unused))
    if cited - defined:
        errors.append("undefined evidence ids: " + ", ".join(sorted(cited - defined)))
    if len(cited & defined) < spec.get("minimum_evidence", 0):
        errors.append("actual evidence usage is below the task minimum")
    if len(cited & supplementary) < spec.get("minimum_supplementary", 0):
        errors.append("actual supplementary evidence usage is below the task minimum")
    count = han_count(text)
    if count < spec.get("minimum_han", 0) or count > spec.get("maximum_han", float("inf")):
        errors.append("body Han character count is outside the task range")
    hashes = {"source_sha256": digest(source), "evidence_sha256": digest(evidence)}
    review, differences = {}, []
    if spec.get("fact_review"):
        review = json.loads(read_utf8(local_file(root, spec["fact_review"])))
    if spec.get("require_fact_review", True):
        checks = review.get("checks", [])
        if any(review.get(key) != value for key, value in hashes.items()):
            unverified.append("fact review is absent or belongs to different source/evidence hashes")
        else:
            reviewed = set()
            if not isinstance(checks, list) or any(not isinstance(c, dict) for c in checks):
                raise ValueError("fact review checks must be an array of objects")
            for check in checks:
                if check.get("id") not in defined:
                    errors.append("fact review references an unknown evidence id")
                elif check.get("outcome") == "pass" and check.get("explanation") and check.get("source_location"):
                    reviewed.add(check["id"])
                elif check.get("outcome") == "fail":
                    errors.append("fact review failed: " + check["id"])
            if defined - reviewed:
                unverified.append("evidence claims still need factual review: " + ", ".join(sorted(defined - reviewed)))
            differences, difference_errors = check_differences(review.get("difference_checks", []), cited & defined)
            errors.extend(difference_errors)
    return {"source": spec["source"], "evidence": spec["evidence"], **hashes,
            "defined": len(defined), "cited": len(cited & defined),
            "supplementary_used": len(cited & supplementary), "unused": unused,
            "undefined": sorted(cited - defined), "actual_locations": locations,
            "body_han": count, "difference_checks": differences, "errors": errors, "unverified": unverified,
            "status": "partial" if errors or unverified else "checked",
            "note": "Coverage and recorded differences are computed. Source interpretation and unit conversion are review judgments."}


def check_plan(directory, plan):
    root = Path(directory).resolve()
    projects = []
    for spec in plan.get("projects", []):
        try:
            projects.append(inspect_project(root, spec))
        except (OSError, ValueError, KeyError, TypeError) as exc:
            projects.append({"source": spec.get("source"), "status": "partial",
                             "errors": [str(exc)], "unverified": []})
    errors = [message for p in projects for message in p["errors"]]
    unverified = [message for p in projects for message in p["unverified"]]
    if not projects:
        errors.append("manuscript plan needs at least one project")
    identifiers = set()
    for project in projects:
        registered = set(project.get("actual_locations", {}))
        duplicates = identifiers & registered
        if duplicates:
            errors.append("duplicate evidence ids across projects: " + ", ".join(sorted(duplicates)))
        identifiers.update(registered)
    if plan.get("appendix"):
        try:
            appendix = visible_source(read_utf8(local_file(root, plan["appendix"])))
            if plan.get("verify_generated_appendix"):
                _, footer, remaining = appendix.partition(r"\bottomrule\endfoot")
                data, end_table, _ = remaining.partition(r"\end{longtable}")
                actual_rows = [line.strip() for line in data.splitlines() if line.strip()]
                expected_rows = list(appendix_rows(root, plan, projects))
                if not footer or not end_table or actual_rows != expected_rows:
                    errors.append("generated appendix rows differ from current evidence and source lines; regenerate the appendix")
            else:
                missing = [i for i in identifiers if not re.search(r"(?<![\w-])" + re.escape(i) + r"(?![\w-])", appendix)]
                if missing:
                    errors.append("appendix omits evidence ids: " + ", ".join(sorted(missing)))
        except (OSError, ValueError, TypeError, KeyError) as exc:
            errors.append("appendix: " + str(exc))
    return {"status": "partial" if errors or unverified else "checked", "projects": projects,
            "errors": errors, "unverified": unverified,
            "scope": "manuscript coverage and recorded factual review; build and page acceptance are separate required checks"}


def tex_escape(value):
    replacements = {"\\": r"\textbackslash{}", "&": r"\&", "%": r"\%", "$": r"\$",
                    "#": r"\#", "_": r"\_", "{": r"\{", "}": r"\}",
                    "~": r"\textasciitilde{}", "^": r"\textasciicircum{}", "…": r"\dots{}",
                    "\r": "", "\n": " "}
    math_symbols = {"≤": r"\leq", "≥": r"\geq", "≈": r"\approx", "∝": r"\propto", "∗": r"\ast",
                    "ε": r"\varepsilon", "μ": r"\mu", "Λ": r"\Lambda", "λ": r"\lambda",
                    "σ": r"\sigma", "Σ": r"\Sigma", "Δ": r"\Delta", "δ": r"\delta",
                    "α": r"\alpha", "β": r"\beta", "γ": r"\gamma", "θ": r"\theta",
                    "π": r"\pi", "τ": r"\tau", "χ": r"\chi", "∞": r"\infty",
                    "⇒": r"\Rightarrow", "⇔": r"\Leftrightarrow", "∼": r"\sim",
                    "≠": r"\neq", "±": r"\pm", "′": r"\prime", "·": r"\cdot",
                    "⊥": r"\perp", "∠": r"\angle", "∡": r"\measuredangle", "∈": r"\in"}
    pieces = []
    for token in re.findall(r"[⁻⁺⁰¹²³⁴⁵⁶⁷⁸⁹]+|[₋₊₀₁₂₃₄₅₆₇₈₉]+|.", str(value), flags=re.S):
        if token[0] in "⁻⁺⁰¹²³⁴⁵⁶⁷⁸⁹":
            digits = token.translate(str.maketrans("⁻⁺⁰¹²³⁴⁵⁶⁷⁸⁹", "-+0123456789"))
            pieces.append(r"\textsuperscript{" + digits + "}")
        elif token[0] in "₋₊₀₁₂₃₄₅₆₇₈₉":
            digits = token.translate(str.maketrans("₋₊₀₁₂₃₄₅₆₇₈₉", "-+0123456789"))
            pieces.append(r"\textsubscript{" + digits + "}")
        elif token in math_symbols:
            pieces.append(r"\ensuremath{" + math_symbols[token] + "}")
        else:
            pieces.append(replacements.get(token, token))
    return "".join(pieces)


def appendix_rows(root, plan, projects):
    for spec, measured in zip(plan["projects"], projects):
        yield r"\multicolumn{6}{l}{" + tex_escape(spec["source"]) + r"} \\"
        data = json.loads(read_utf8(local_file(root, spec["evidence"])))
        for entry in data.get("entries", data.get("items", [])):
            locations = measured.get("actual_locations", {}).get(entry["id"], [])
            fields = [entry["id"], entry["claim"], entry.get("file", entry.get("source_file")),
                      entry.get("pdf_pages", [entry.get("pdf_page")]),
                      str(entry.get("locator", entry.get("location", ""))) + " " + entry["quote"],
                      ", ".join(str(n) for n in locations) if locations else "未在正文引用"]
            yield " & ".join(tex_escape(f) for f in fields) + r" \\"


def appendix_source(root, plan, report):
    rows = [r"\documentclass[10pt,a4paper]{ctexart}",
            r"\usepackage[a4paper,landscape,margin=1.5cm]{geometry}",
            r"\usepackage{longtable,array,booktabs,amssymb}", r"\setlength{\tabcolsep}{2pt}",
            r"\setlength{\emergencystretch}{2em}", r"\begin{document}", r"\small",
            r"\begin{longtable}{@{}p{.07\linewidth}p{.20\linewidth}p{.16\linewidth}p{.07\linewidth}p{.28\linewidth}p{.14\linewidth}@{}}"]
    header = r"编号 & 主张 & 来源 & 物理页 & 定位及原文 & 正文实际位置 \\ \midrule"
    rows.extend([header, r"\endfirsthead", header, r"\endhead", r"\bottomrule\endfoot"])
    rows.extend(appendix_rows(root, plan, report["projects"]))
    rows.extend([r"\end{longtable}", r"\end{document}"])
    return "\n".join(rows) + "\n"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument("--plan", required=True, type=Path)
    parser.add_argument("--report", required=True, type=Path)
    parser.add_argument("--appendix-tex", help="generate a landscape appendix inside --out")
    args = parser.parse_args()
    plan = json.loads(read_utf8(args.plan))
    report = check_plan(args.out, plan)
    if args.appendix_tex:
        root = args.out.resolve()
        target = (root / args.appendix_tex).resolve()
        if root not in target.parents:
            parser.error("appendix path must be inside --out")
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(appendix_source(root, plan, report), encoding="utf-8")
    args.report.parent.mkdir(parents=True, exist_ok=True)
    args.report.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"status": report["status"], "errors": report["errors"],
                      "unverified": report["unverified"]}, ensure_ascii=False))
    return int(report["status"] != "checked")


if __name__ == "__main__":
    raise SystemExit(main())
