"""Validate declared outputs and link task completion to current source and PDF evidence."""

import hashlib
import math
from pathlib import Path
import re
import texlib as T


PATH_TYPES = {"file", "path", "file-path", "filepath", "artifact", "directory"}
TYPE_CHECKS = {
    "object": lambda value: isinstance(value, dict),
    "array": lambda value: isinstance(value, list),
    "string": lambda value: isinstance(value, str),
    "integer": lambda value: type(value) is int,
    "number": lambda value: type(value) in (int, float) and math.isfinite(value),
    "boolean": lambda value: type(value) is bool,
    "null": lambda value: value is None,
}


def artifact_path(value, directory):
    if not isinstance(value, str) or not value.strip():
        raise ValueError("expected a nonempty artifact path")
    root = Path(directory).resolve()
    path = (root / value).resolve()
    if path != root and root not in path.parents:
        raise ValueError("artifact path leaves the output directory")
    if not path.exists():
        raise ValueError("artifact does not exist")
    return path


def validate_value(value, spec, field, directory=None):
    """Check the common JSON Schema subset used by output contracts, plus file types."""
    errors = []
    if isinstance(value, dict) and value.get("_status") == "not_produced_by_this_skill":
        return [{"field": field, "message": "required output is a placeholder"}]
    if not isinstance(spec, dict):
        return errors
    declared = spec.get("type")
    types = declared if isinstance(declared, list) else [declared] if declared else []
    matches = [
        isinstance(value, str) and bool(value.strip()) if kind in PATH_TYPES
        else TYPE_CHECKS.get(kind, lambda _: True)(value)
        for kind in types
    ]
    if matches and not any(matches):
        return [{"field": field, "message": "expected type %s" % declared}]
    if "enum" in spec and value not in spec["enum"]:
        errors.append({"field": field, "message": "value is outside the declared enum"})
    if "const" in spec and value != spec["const"]:
        errors.append({"field": field, "message": "value differs from the declared constant"})
    if isinstance(value, str):
        if len(value) < spec.get("minLength", 0):
            errors.append({"field": field, "message": "string is shorter than minLength"})
        if "pattern" in spec and not re.search(spec["pattern"], value):
            errors.append({"field": field, "message": "string does not match the declared pattern"})
    if isinstance(value, list):
        if len(value) < spec.get("minItems", 0):
            errors.append({"field": field, "message": "array has fewer entries than minItems"})
        for index, entry in enumerate(value):
            errors.extend(validate_value(entry, spec.get("items", {}), "%s[%d]" % (field, index), directory))
    if isinstance(value, dict):
        for key in spec.get("required", []):
            if key not in value:
                errors.append({"field": field + "." + key, "message": "required key is missing"})
        for key, child in spec.get("properties", {}).items():
            if key in value:
                errors.extend(validate_value(value[key], child, field + "." + key, directory))
    kind = next((kind for kind in types if kind in PATH_TYPES), None)
    if kind and value is not None and directory is not None:
        try:
            path = artifact_path(value, directory)
            if kind == "directory":
                if not path.is_dir() or not any(path.iterdir()):
                    raise ValueError("expected a nonempty directory")
            elif kind not in {"path", "artifact"} or path.is_file():
                if not path.is_file() or not path.stat().st_size:
                    raise ValueError("expected a nonempty file")
                if path.suffix.lower() == ".pdf" and path.read_bytes()[:5] != b"%PDF-":
                    raise ValueError("file does not have a PDF header")
        except ValueError as exc:
            errors.append({"field": field, "message": str(exc)})
    return errors


def field_value(result, field):
    if field in result:
        return result[field]
    current = result
    for key in field.split("."):
        if not isinstance(current, dict) or key not in current:
            return None
        current = current[key]
    return current


def contract_errors(result, fields, specs, directory=None):
    errors = []
    for field in fields:
        errors.extend(validate_value(field_value(result, field), specs.get(field, {}), field, directory))
    return errors


def check_evidence(evidence, directory):
    if not isinstance(evidence, dict):
        raise ValueError("each evidence item must be an object")
    path = artifact_path(evidence.get("file"), directory)
    if path.parent == Path(directory).resolve() and path.name in {"result.json", "report.md", "acceptance.json"}:
        raise ValueError("cite stable source or log evidence, since summary files are refreshed during acceptance")
    if not path.is_file() or not path.stat().st_size:
        raise ValueError("evidence file is empty")
    data = path.read_bytes()
    if path.suffix.lower() in {".tex", ".ltx", ".cls", ".sty", ".bst", ".md", ".txt",
                               ".log", ".bib", ".json", ".diff"}:
        text = T.read_text(path)[0]
        lines = text.splitlines()
        line = evidence.get("line", 1)
        end = evidence.get("end_line", len(lines))
        if type(line) is not int or type(end) is not int or not 1 <= line <= end <= len(lines):
            raise ValueError("evidence line range is outside the file")
        excerpt = "\n".join(lines[line - 1:end])
        contains = evidence.get("contains", [])
        if not isinstance(contains, list) or not contains or any(
            not isinstance(token, str) or not token or token not in excerpt for token in contains
        ):
            raise ValueError("evidence must provide matching nonempty contains strings")
    else:
        raise ValueError("use source or text evidence with matching contains strings")
    return {"file": str(path.relative_to(Path(directory).resolve())).replace("\\", "/"),
            "sha256": hashlib.sha256(data).hexdigest(), "line": line, "end_line": end,
            "contains": evidence["contains"]}


def task_checks(plan, directory, pdf_sha256, page_count):
    """Evidence checks support an Agent's checklist, while preserving pending human judgments."""
    requirements = plan.get("requirements", [])
    reviews = plan.get("page_reviews", [])
    errors, checked, pages = [], [], []
    if not isinstance(requirements, list) or not isinstance(reviews, list):
        return {"state": "incomplete", "items": [], "page_reviews": [],
                "errors": [{"field": "requirements", "message": "requirements and page_reviews must be arrays"}]}
    seen = set()
    for index, item in enumerate(requirements):
        field = "requirements[%d]" % index
        try:
            if (not isinstance(item, dict) or not isinstance(item.get("id"), str) or not item["id"]
                    or not isinstance(item.get("request"), str) or not item["request"].strip()):
                raise ValueError("id and the original task request are required")
            if item["id"] in seen:
                raise ValueError("duplicate requirement id")
            seen.add(item["id"])
            if item.get("status") != "done":
                raise ValueError(item.get("reason") or "requirement is pending or blocked")
            evidence = item.get("evidence")
            if not isinstance(evidence, list) or not evidence:
                raise ValueError("completed requirement has no evidence")
            verified = [check_evidence(entry, directory) for entry in evidence]
            checked.append({**item, "evidence": verified, "evidence_checked": True})
        except (ValueError, UnicodeError, OSError, TypeError) as exc:
            errors.append({"field": field, "message": str(exc)})
            checked.append({"request": item, "evidence_checked": False})
    for index, review in enumerate(reviews):
        field = "page_reviews[%d]" % index
        if (not isinstance(review, dict) or review.get("pdf_sha256") != pdf_sha256
                or not pdf_sha256 or type(review.get("page")) is not int
                or not 1 <= review["page"] <= (page_count or 0)
                or review.get("outcome") != "pass"
                or not isinstance(review.get("checks"), list) or not review["checks"]
                or any(not isinstance(c, str) or not c.strip() for c in review["checks"])):
            errors.append({"field": field, "message": "page review needs current PDF hash, valid page and explicit passed checks"})
        else:
            pages.append(review)
    for index, item in enumerate(requirements):
        if isinstance(item, dict) and item.get("pages"):
            if (not isinstance(item["pages"], list) or any(type(p) is not int for p in item["pages"])
                    or not set(item["pages"]).issubset(
                {review["page"] for review in pages}
            )):
                errors.append({"field": "requirements[%d].pages" % index,
                               "message": "affected pages have no current PDF review"})
    return {"state": "incomplete" if errors else "evidence_checked" if checked else "not_recorded",
            "items": checked, "page_reviews": pages, "errors": errors,
            "note": "Request coverage and page judgments are recorded by the Agent. File excerpts and PDF identity are checked by the script."}


def main():
    import argparse
    import json
    import doctor
    import texlib as T

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument("--plan", required=True, type=Path)
    parser.add_argument("--verify-rebuild", action="store_true")
    args = parser.parse_args()
    out = args.out.resolve()
    result = json.loads((out / "result.json").read_text(encoding="utf-8"))
    plan = json.loads(args.plan.read_text(encoding="utf-8"))
    expected = result["reproducibility"]["source_hashes"]
    if T.tree_hashes(out / "fixed") != expected:
        parser.error("fixed/ changed since compilation, rerun doctor.py with the edited sources and baseline")
    if result["build"].get("pdf"):
        pdf = artifact_path(result["build"]["pdf"], out)
        if T.sha256_file(pdf) != result["build"]["pdf_sha256"]:
            parser.error("the compiled PDF changed, rerun doctor.py before recording page reviews")
    contract = result.get("contract", {})
    schema = {"fields": {field: contract.get("specs", {}).get(field, {})
                         for field in contract.get("declared", [])}}
    diff = (out / result["deliverables"]["diff"]).read_text(encoding="utf-8")
    doctor.finish_delivery(result, str(out), schema, diff_text=diff, output_plan=plan,
                           verify_rebuild=args.verify_rebuild)
    errors = (result["acceptance"]["contract_errors"] + result["acceptance"]["task"]["errors"]
              + result["acceptance"]["runtime_errors"])
    print(json.dumps({"status": result["status"], "task_state": result["acceptance"]["task"]["state"],
                      "errors": errors, "rebuild": result["acceptance"]["rebuild"]}, ensure_ascii=False))
    return 1 if errors else 0


if __name__ == "__main__":
    raise SystemExit(main())
