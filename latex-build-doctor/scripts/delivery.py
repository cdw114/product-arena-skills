"""Validate declared outputs and link task completion to current source and PDF evidence."""

import hashlib
import math
from pathlib import Path
import re
import shutil
import subprocess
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


def check_evidence(evidence, directory, report_name="report.md"):
    if not isinstance(evidence, dict):
        raise ValueError("each evidence item must be an object")
    path = artifact_path(evidence.get("file"), directory)
    if path.parent == Path(directory).resolve() and path.name.casefold() in {
            "result.json", "report.md", "acceptance.json", report_name.casefold()}:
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


ARXIV_ID = re.compile(
    r"\barxiv(?:\s*:\s*|\.org/(?:abs|pdf)/\s*)"
    r"(?P<series>[0-9]{4}\s*\.\s*|[a-z][a-z.-]*\s*/\s*)"
    r"(?P<number>[0-9]{1,6}[^\S\r\n]*\r?\n[^\S\r\n]*[0-9]{1,6}(?=\s*v\s*[0-9])"
    r"|[0-9]{4,7})(?:\s*v\s*(?P<version>[0-9]+))?(?![0-9]|v[0-9])",
    re.IGNORECASE,
)
ARXIV_LINE_WRAP = re.compile(
    r"(\barxiv(?:\s*:\s*|\.org/(?:abs|pdf)/\s*)[0-9]{4}\s*\.\s*[0-9]{1,4})"
    r"[^\S\r\n]*\r?\n[^\S\r\n]*([0-9]{1,4})(?![0-9])",
    re.IGNORECASE,
)
HISTORY = re.compile(r"原稿|旧稿|原先|修复前|更正前|\boriginal(?:ly| draft| version)\b"
                     r"|\bprevious(?:ly| draft| version)\b|\bbefore (?:the )?(?:fix|correction)\b",
                     re.IGNORECASE)
CORRECTION = re.compile(r"更正为|更正成|修正为|改正为|修复为|改为|"
                        r"\b(?:corrected|changed|fixed|updated) to\b|\breplaced with\b",
                        re.IGNORECASE)


def arxiv_ids(text):
    return {("".join(m["series"].lower().split()), "".join(m["number"].split()), m["version"] or "")
            for m in ARXIV_ID.finditer(text) if 4 <= len("".join(m["number"].split())) <= 7}


def wrapped_arxiv_ids(text):
    # A bare numeral on the next line could belong to another item or a footer.
    # Use the joined form to avoid a false mismatch, never as grounds to reject.
    return {identifier for m in ARXIV_LINE_WRAP.finditer(text)
            for identifier in arxiv_ids(m[1] + m[2]) if 4 <= len(identifier[1]) <= 5}


def historical_arxiv_ids(check, observed):
    matches = list(ARXIV_ID.finditer(check))
    historical = set()
    start = 0
    for earlier, later in zip(matches, matches[1:]):
        history = check[start:earlier.start()]
        correction = check[earlier.end():later.start()]
        if (HISTORY.search(history) and CORRECTION.search(correction)
                and arxiv_ids(later[0]) & observed):
            historical.update(arxiv_ids(earlier[0]))
        start = earlier.end()
    return historical


def pdf_page_text(path, page):
    if shutil.which("pdftotext"):
        try:
            result = subprocess.run(
                ["pdftotext", "-f", str(page), "-l", str(page), "-enc", "UTF-8", str(path), "-"],
                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=10,
            )
            if result.returncode == 0 and result.stdout.strip():
                return result.stdout.decode("utf-8", errors="replace")
        except (OSError, subprocess.TimeoutExpired):
            pass
    try:
        import pymupdf
    except ImportError:
        try:
            import fitz as pymupdf
        except ImportError:
            return ""
    try:
        with pymupdf.open(path) as document:
            return document[page - 1].get_text()
    except (AttributeError, OSError, RuntimeError, ValueError, IndexError):
        return ""


def one_digit_edit(left, right):
    if len(left) == len(right):
        return sum(a != b for a, b in zip(left, right)) == 1
    if len(left) > len(right):
        left, right = right, left
    return len(right) == len(left) + 1 and any(
        left == right[:i] + right[i + 1:] for i in range(len(right))
    )


def arxiv_conflict(claim, observed):
    series, number, version = claim
    if any(s == series and n == number and (not version or v == version)
           for s, n, v in observed):
        return None
    # A single close match on this page is evidence of a transcription error.
    # Keep unrelated IDs and ambiguous matches available for manual review.
    candidates = {
        actual for actual in observed
        if actual[0] == series
        and (((not version or version == actual[2]) and one_digit_edit(number, actual[1]))
             or (number == actual[1] and version and actual[2] and version != actual[2]))
    }
    return next(iter(candidates)) if len(candidates) == 1 else None


def format_arxiv(identifier):
    series, number, version = identifier
    return "arXiv:" + series + number + ("v" + version if version else "")


def task_checks(plan, directory, pdf_sha256, page_count, report_name="report.md", pdf_path=None):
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
            verified = [check_evidence(entry, directory, report_name) for entry in evidence]
            checked.append({**item, "evidence": verified, "evidence_checked": True})
        except (ValueError, UnicodeError, OSError, TypeError) as exc:
            errors.append({"field": field, "message": str(exc)})
            checked.append({"request": item, "evidence_checked": False})
    page_ids = {}
    for index, review in enumerate(reviews):
        field = "page_reviews[%d]" % index
        if (not isinstance(review, dict) or review.get("pdf_sha256") != pdf_sha256
                or not pdf_sha256 or type(review.get("page")) is not int
                or not 1 <= review["page"] <= (page_count or 0)
                or review.get("outcome") != "pass"
                or not isinstance(review.get("checks"), list) or not review["checks"]
                or any(not isinstance(c, str) or not c.strip() for c in review["checks"])):
            errors.append({"field": field, "message": "page review needs current PDF hash, valid page and explicit passed checks"})
            continue
        page = review["page"]
        count = len(errors)
        for check_index, check in enumerate(review["checks"]):
            claims = arxiv_ids(check)
            if not claims or pdf_path is None:
                continue
            if page not in page_ids:
                text = pdf_page_text(pdf_path, page)
                page_ids[page] = arxiv_ids(text), wrapped_arxiv_ids(text)
            observed, wrapped = page_ids[page]
            visible = observed | {(*actual[:2], "") for actual in observed} | wrapped
            historical = historical_arxiv_ids(check, visible)
            for claim in sorted(claims - historical):
                if claim in wrapped:
                    continue
                actual = arxiv_conflict(claim, observed)
                if actual:
                    errors.append({
                        "field": "%s.checks[%d]" % (field, check_index),
                        "message": "page %d shows %s, review records %s"
                                   % (page, format_arxiv(actual), format_arxiv(claim)),
                    })
        if len(errors) == count:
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
            "note": "The Agent records coverage and page judgments. The script checks file excerpts, PDF identity and arXiv IDs that can be compared with page text."}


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
