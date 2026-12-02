"""Case input auto-discovery and output_contract projection/validation."""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

_TYPES = {
    "object": dict,
    "array": list,
    "string": str,
    "integer": int,
    "number": (int, float),
    "boolean": bool,
    "null": type(None),
}
_FILE_TYPES = {"file", "path", "file-path", "filepath", "artifact"}
_METADATA = {
    "$schema", "$id", "$defs", "definitions", "type", "properties",
    "required", "fields", "description", "title", "additionalProperties", "artifacts",
}
_PRIMARY_ROLES = {
    "paper", "main", "mainpaper", "primary", "primarypaper", "article",
    "mainarticle", "maindocument", "sourcedocument", "正文", "论文", "原文",
}
_SECONDARY_ROLES = {
    "appendix", "attachment", "supplement", "supplementary",
    "supplementarymaterial", "supplementarymaterials", "supportinginformation",
    "附件", "补充材料", "附录",
}


def _norm(s: str) -> str:
    return "".join(ch.lower() for ch in s if ch.isalnum())


def read_case(path: Path | None) -> dict[str, Any]:
    if not path or not Path(path).is_file():
        return {}
    data = json.loads(Path(path).read_text(encoding="utf-8-sig"))
    if isinstance(data, dict) and isinstance(data.get("content"), dict):
        return {**data, **data["content"]}
    return data if isinstance(data, dict) else {}


def _extract_pdf_field(item: Any) -> str | None:
    if isinstance(item, str) and item.strip().lower().endswith(".pdf"):
        return item.strip()
    if isinstance(item, dict):
        for k in ("local_path", "path", "file", "name", "url"):
            val = item.get(k)
            if isinstance(val, str) and val.strip().lower().endswith(".pdf"):
                return val.strip()
    return None


def resolve_case_inputs(
    case_path: Path | None,
    explicit_pdf: Path | None = None,
    extra_dirs: list[Path] | None = None,
) -> dict[str, Any]:
    """Resolve case metadata, target PDF, target language, translation scope, and case glossary."""
    case = read_case(case_path)
    roots: list[Path] = []
    if case_path and Path(case_path).exists():
        roots.append(Path(case_path).resolve().parent)
    for d in (extra_dirs or []):
        if d and Path(d).is_dir():
            roots.append(Path(d).resolve())
    for default_dir in (Path("/input"), Path("/app/work")):
        if default_dir.is_dir():
            roots.append(default_dir)
    roots = list(dict.fromkeys(roots))

    def _locate(raw_path: str) -> Path | None:
        if "://" in raw_path:
            return None
        cand = Path(raw_path)
        if cand.is_absolute():
            return cand if cand.is_file() else None
        for r in roots:
            p = r / cand
            if p.is_file():
                return p.resolve()
        return None

    pdf_resolved: Path | None = None
    if explicit_pdf is not None:
        p = Path(explicit_pdf)
        if p.is_file():
            pdf_resolved = p.resolve()
        else:
            located = _locate(str(explicit_pdf))
            pdf_resolved = located or p
    else:
        explicit_cands: list[str] = []
        for k in ("pdf", "pdf_path", "file", "file_path", "input", "input_path", "document", "path", "source"):
            val = _extract_pdf_field(case.get(k))
            if val:
                explicit_cands.append(val)
        materials: dict[str, set[str]] = {}
        for k in ("files", "inputs", "materials", "attachments", "artifacts"):
            arr = case.get(k)
            if isinstance(arr, list):
                for item in arr:
                    val = _extract_pdf_field(item)
                    if not val:
                        continue
                    role = _norm(str(item.get("role") or "")) if isinstance(item, dict) else ""
                    materials.setdefault(val, set()).add(role or ("attachment" if k == "attachments" else ""))

        chosen_list = explicit_cands
        if not chosen_list and materials:
            primary = [p for p, roles in materials.items() if roles & _PRIMARY_ROLES]
            ordinary = [p for p, roles in materials.items() if not (roles & _SECONDARY_ROLES)]
            chosen_list = primary or ordinary

        candidates = list(dict.fromkeys(_locate(p) or p for p in chosen_list))
        if len(candidates) > 1:
            raise ValueError(f"multiple candidate PDFs in case: {', '.join(map(str, candidates))}; pass the PDF path explicitly")
        if candidates and isinstance(candidates[0], Path):
            pdf_resolved = candidates[0]
        if pdf_resolved is None and not chosen_list:
            attachments = {_locate(p) for p in materials}
            found_pdfs = sorted({
                p.resolve() for r in roots if r.is_dir()
                for p in r.glob("*.pdf") if p.is_file()
            } - attachments)
            if len(found_pdfs) == 1:
                pdf_resolved = found_pdfs[0]
            elif len(found_pdfs) > 1:
                raise ValueError(
                    f"multiple candidate PDFs found ({', '.join(p.name for p in found_pdfs[:5])}); pass the PDF path explicitly"
                )
        if pdf_resolved is None:
            if chosen_list:
                raise FileNotFoundError(f"input PDF not found from case: {chosen_list[0]}")
            raise FileNotFoundError("no PDF specified or discovered from --case")

    lang = None
    for k in ("target_lang", "lang", "language", "target_language"):
        v = case.get(k)
        if isinstance(v, str) and v.strip():
            lang = v.strip().lower()
            break

    scope_data = case.get("translation_scope")
    if not isinstance(scope_data, dict):
        scope_data = case.get("scope") if isinstance(case.get("scope"), dict) else {}

    return {
        "case": case,
        "pdf": pdf_resolved,
        "lang": lang,
        "scope": scope_data,
    }


def _spec(value: Any) -> dict[str, Any]:
    if isinstance(value, dict):
        return value
    if isinstance(value, str):
        low = value.lower()
        return {"type": low} if (low in _TYPES or low in _FILE_TYPES) else {"description": value}
    return {}


def field_specs(case: dict[str, Any]) -> dict[str, dict[str, Any]]:
    contract = case.get("output_contract")
    specs: dict[str, dict[str, Any]] = {}
    entries: list[Any] = []
    if isinstance(contract, list):
        entries = contract
    elif isinstance(contract, dict):
        for name, schema in contract.items():
            if name not in _METADATA:
                specs[name] = _spec(schema)
        props = contract.get("properties")
        if isinstance(props, dict):
            req = contract.get("required")
            for name, schema in props.items():
                if not isinstance(req, list) or name in req:
                    specs[name] = _spec(schema)
        fields = contract.get("fields")
        if isinstance(fields, dict):
            specs.update((n, _spec(s)) for n, s in fields.items())
        elif isinstance(fields, list):
            entries.extend(fields)
        req = contract.get("required")
        if isinstance(req, list):
            entries.extend(req)
    for entry in entries:
        if isinstance(entry, str):
            specs.setdefault(entry, {})
        elif isinstance(entry, dict) and isinstance(entry.get("name"), str):
            if entry.get("required", True):
                specs[entry["name"]] = {**specs.get(entry["name"], {}), **entry}
    return specs


def _is_file(spec: dict[str, Any]) -> bool:
    return any(isinstance(spec.get(k), str) and spec[k] in _FILE_TYPES for k in ("type", "format"))


def _matches_type(value: Any, name: str) -> bool:
    if name in _FILE_TYPES:
        return isinstance(value, str)
    if name in ("integer", "number") and isinstance(value, bool):
        return False
    return name not in _TYPES or isinstance(value, _TYPES[name])


def _artifact_exists(value: str, out_dir: Path) -> bool:
    try:
        root = out_dir.resolve()
        path = (root / value).resolve()
        return path != root and path.is_relative_to(root) and path.is_file()
    except (OSError, ValueError, RuntimeError):
        return False


def _field_errors(value: Any, spec: dict[str, Any], field: str, out_dir: Path) -> list[str]:
    errs: list[str] = []
    types = spec.get("type")
    if isinstance(types, str):
        types = [types]
    if isinstance(types, list) and types and not any(_matches_type(value, t) for t in types if isinstance(t, str)):
        return [f"{field}: expected {' or '.join(map(str, types))}"]
    if isinstance(spec.get("enum"), list) and value not in spec["enum"]:
        errs.append(f"{field}: value outside permitted enum")
    if "const" in spec and value != spec["const"]:
        errs.append(f"{field}: value differs from required constant")
    if _is_file(spec) and value is not None:
        if not isinstance(value, str) or not _artifact_exists(value, out_dir):
            errs.append(f"{field}: expected existing file under output directory")
    if isinstance(value, dict):
        props = spec.get("properties", {})
        req = spec.get("required", [])
        if isinstance(req, list):
            errs.extend(f"{field}.{k}: missing" for k in req if isinstance(k, str) and k not in value)
        if isinstance(props, dict):
            for k, sub in props.items():
                if k in value:
                    errs.extend(_field_errors(value[k], _spec(sub), f"{field}.{k}", out_dir))
    if isinstance(value, list) and isinstance(spec.get("items"), dict):
        for i, item in enumerate(value):
            errs.extend(_field_errors(item, spec["items"], f"{field}[{i}]", out_dir))
    return errs


def project_and_validate(case: dict[str, Any], result: dict[str, Any], out_dir: Path) -> list[str]:
    """Project standard papertrans deliverables into case-declared contract fields and validate."""
    specs = field_specs(case)
    if not specs:
        return []
    alias_values: dict[str, Any] = {
        "bilingual": result.get("result", {}).get("bilingual"),
        "bilingual_md": result.get("result", {}).get("bilingual"),
        "translation": result.get("result", {}).get("bilingual"),
        "translation_md": result.get("result", {}).get("bilingual"),
        "bilingual_json": result.get("result", {}).get("bilingual_json"),
        "glossary": result.get("result", {}).get("glossary"),
        "glossary_used": result.get("result", {}).get("glossary"),
        "verify": "verify.json" if (out_dir / "verify.json").is_file() else None,
        "verification": "verify.json" if (out_dir / "verify.json").is_file() else None,
        "review": result.get("result", {}).get("review_report"),
        "review_report": result.get("result", {}).get("review_report"),
        "references": result.get("result", {}).get("references"),
        "segments_total": result.get("summary", {}).get("segments_total"),
        "segments_translated": result.get("summary", {}).get("segments_translated"),
        "coverage": result.get("summary", {}).get("coverage"),
        "term_consistency_rate": result.get("summary", {}).get("term_consistency_rate"),
        "scope": result.get("evidence", {}).get("scope"),
        "source_file": result.get("evidence", {}).get("source_file"),
        "n_pages": result.get("evidence", {}).get("n_pages"),
        "artifacts": {k: v for k, v in (result.get("result") or {}).items() if v},
    }
    for name in specs:
        if name not in result and name in alias_values and alias_values[name] is not None:
            result[name] = alias_values[name]

    errors: list[str] = []
    for name, spec in specs.items():
        if name not in result:
            errors.append(f"{name}: missing")
        else:
            errors.extend(_field_errors(result[name], spec, name, out_dir))
    return errors
