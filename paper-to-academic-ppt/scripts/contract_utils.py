#!/usr/bin/env python3
"""contract_utils.py — Harbor case intake, tool discovery, and output contract projection."""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

_META_KEYS = {
    "$schema", "$id", "$defs", "definitions", "type", "properties",
    "required", "required_fields", "required_keys", "required_top_level_keys",
    "allowed_keys", "allowed_top_level_keys", "fields", "schema",
    "result_json", "result_schema", "expected_files",
    "description", "title", "additionalProperties", "artifacts",
}
_EMPTY_LIST_OK_KEYS = {
    "exceptions", "warnings", "uncertainty", "omissions", "errors", "issues",
    "change_log", "change_records", "missing_materials", "cannot_determine", "execution_failures",
}
_TYPES: dict[str, type | tuple[type, ...]] = {
    "object": dict,
    "array": list,
    "string": str,
    "integer": int,
    "number": (int, float),
    "boolean": bool,
    "null": type(None),
}
_FILE_TYPES = {"file", "path", "file-path", "filepath", "artifact"}
_RESERVED_TOP = {"run_status", "evidence", "uncertainty", "input"}

PAPER_EXTENSIONS = {".pdf", ".xml", ".md", ".txt", ".tex", ".json", ".html", ".htm"}
DECK_EXTENSIONS = {".pptx", ".potx"}
IMAGE_EXTENSIONS = {".png", ".jpg", ".jpeg", ".webp", ".tif", ".tiff", ".bmp"}


def now_utc_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def read_json(path: str | Path) -> Any:
    with open(path, encoding="utf-8-sig") as f:
        return json.load(f)


def write_json(path: str | Path, data: Any) -> None:
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    with open(p, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
        f.write("\n")


def read_text(path: str | Path) -> str:
    return Path(path).read_text(encoding="utf-8-sig", errors="replace")


def sha256_file(path: str | Path) -> str | None:
    p = Path(path)
    if not p.is_file():
        return None
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def filled_value(value: Any) -> bool:
    if isinstance(value, str):
        return bool(value.strip())
    if isinstance(value, (list, dict)):
        return bool(value)
    return value is not None


def discover_resources_yaml(extra_roots: list[Path] | None = None) -> dict[str, Any]:
    """Read environment/resources.yaml when present without failing if YAML lib is missing."""
    candidates: list[Path] = [
        Path("/app/environment/resources.yaml"),
        Path("/environment/resources.yaml"),
        Path("environment/resources.yaml"),
    ]
    for root in extra_roots or []:
        candidates.append(root / "environment" / "resources.yaml")
        candidates.append(root.parent / "environment" / "resources.yaml")

    for cand in candidates:
        if cand.is_file():
            raw = read_text(cand)
            parsed: Any = None
            try:
                import yaml  # type: ignore
                parsed = yaml.safe_load(raw)
            except Exception:
                parsed = {"raw_text": raw[:4000]}
            return {"path": str(cand), "content": parsed}
    return {"path": None, "content": None}


def discover_environment(extra_roots: list[Path] | None = None) -> dict[str, Any]:
    """Probe actual preinstalled binaries and Python packages truthfully."""
    bins = {}
    for exe in (
        "soffice", "libreoffice", "pdftoppm", "pdftotext", "pdfinfo",
        "pdfimages", "fc-list", "tesseract", "gs", "xelatex", "pdflatex",
        "chromium", "google-chrome", "playwright",
    ):
        bins[exe] = shutil.which(exe)

    # Also check common non-PATH LibreOffice locations on Linux/Windows
    if not bins["soffice"] and not bins["libreoffice"]:
        for probe in (
            "/usr/bin/soffice",
            "/usr/bin/libreoffice",
            "/usr/local/bin/soffice",
            "C:/Program Files/LibreOffice/program/soffice.exe",
            "C:/Program Files (x86)/LibreOffice/program/soffice.exe",
        ):
            if Path(probe).is_file():
                bins["soffice"] = probe
                break

    modules = {}
    for mod in (
        "pptx", "pymupdf", "pdfplumber", "pypdf", "PIL", "lxml",
        "yaml", "numpy", "matplotlib", "pytesseract",
    ):
        try:
            m = __import__(mod)
            modules[mod] = str(getattr(m, "__version__", "installed"))
        except Exception:
            modules[mod] = None

    return {
        "python_executable": sys.executable,
        "python_version": sys.version.split()[0],
        "binaries": bins,
        "python_modules": modules,
        "resources_yaml": discover_resources_yaml(extra_roots),
    }


def _iter_strings(obj: Any) -> list[str]:
    out: list[str] = []
    if isinstance(obj, str):
        out.append(obj)
    elif isinstance(obj, dict):
        for v in obj.values():
            out.extend(_iter_strings(v))
    elif isinstance(obj, list):
        for item in obj:
            out.extend(_iter_strings(item))
    return out


def _detect_language(case: dict[str, Any], task_md: str) -> str:
    for key in ("language", "output_language", "lang", "slide_language"):
        val = case.get(key)
        if isinstance(val, str) and val.strip():
            low = val.strip().lower()
            if "bilingual" in low or "双语" in low or ("zh" in low and "en" in low):
                return "bilingual"
            if low.startswith("zh") or "chinese" in low or "中文" in low:
                return "zh"
            if low.startswith("en") or "english" in low or "英文" in low:
                return "en"

    constraints = case.get("constraints") if isinstance(case.get("constraints"), dict) else {}
    for key in ("language", "output_language", "lang", "slide_language"):
        val = constraints.get(key)
        if isinstance(val, str) and val.strip():
            low = val.strip().lower()
            if "bilingual" in low or "双语" in low:
                return "bilingual"
            if low.startswith("zh") or "chinese" in low or "中文" in low:
                return "zh"
            if low.startswith("en") or "english" in low or "英文" in low:
                return "en"

    blob = task_md + "\n" + " ".join(
        str(case.get(k, "")) for k in ("prompt", "instruction", "instructions", "task", "description")
    )
    if re.search(r"in\s+english|english\s+slides|英文\s*ppt|全英文", blob, re.I):
        return "en"
    if re.search(r"中英双语|双语\s*ppt|bilingual", blob, re.I):
        return "bilingual"
    cjk_count = len(re.findall(r"[\u4e00-\u9fff]", blob))
    latin_words = len(re.findall(r"[A-Za-z]{3,}", blob))
    if cjk_count >= 20 and cjk_count >= latin_words * 0.25:
        return "zh"
    return "en"


def _extract_numeric_constraint(case: dict[str, Any], task_md: str) -> dict[str, Any]:
    """Extract audience, duration_minutes, and slide_count bounds from case.json & task.md."""
    merged: dict[str, Any] = {}
    for src in (case, case.get("constraints"), case.get("presentation"), case.get("requirements"), case.get("params")):
        if isinstance(src, dict):
            merged.update(src)

    text_blob = task_md + "\n" + "\n".join(
        str(merged.get(k, "")) for k in ("prompt", "instruction", "instructions", "task", "description", "notes")
    )

    audience = None
    for k in ("audience", "target_audience", "venue", "occasion", "presentation_type"):
        v = merged.get(k)
        if isinstance(v, str) and v.strip():
            audience = v.strip()
            break
    if not audience:
        m = re.search(r"(?:听众|受众|面向对象|汇报场景|audience|venue)\s*[:：]\s*([^\n。；;]{2,80})", text_blob, re.I)
        if m:
            audience = m.group(1).strip()

    duration_min: float | None = None
    for k in ("duration_minutes", "duration_min", "time_minutes", "talk_minutes", "time_limit_minutes", "duration"):
        v = merged.get(k)
        if isinstance(v, (int, float)) and v > 0:
            duration_min = float(v)
            break
        if isinstance(v, str):
            m = re.search(r"(\d+(?:\.\d+)?)\s*(?:min|minute|minutes|分钟|分)", v, re.I)
            if m:
                duration_min = float(m.group(1))
                break
    if duration_min is None:
        m = re.search(r"(\d+(?:\.\d+)?)\s*(?:minutes?|mins?|分钟)", text_blob, re.I)
        if m:
            duration_min = float(m.group(1))

    slide_min: int | None = None
    slide_max: int | None = None
    slide_target: int | None = None

    for k in ("min_slides", "slide_count_min", "slides_min"):
        if isinstance(merged.get(k), int) and merged[k] > 0:
            slide_min = merged[k]
    for k in ("max_slides", "slide_count_max", "slides_max", "slide_limit"):
        if isinstance(merged.get(k), int) and merged[k] > 0:
            slide_max = merged[k]
    for k in ("slide_count", "target_slides", "num_slides", "exact_slides", "slides"):
        v = merged.get(k)
        if isinstance(v, int) and v > 0:
            slide_target = v
        elif isinstance(v, dict):
            if isinstance(v.get("min"), int):
                slide_min = v["min"]
            if isinstance(v.get("max"), int):
                slide_max = v["max"]
            if isinstance(v.get("target"), int):
                slide_target = v["target"]
            if isinstance(v.get("exact"), int):
                slide_target = slide_min = slide_max = v["exact"]
        elif isinstance(v, str):
            mr = re.search(r"(\d+)\s*[-–~至到]\s*(\d+)", v)
            if mr:
                slide_min, slide_max = int(mr.group(1)), int(mr.group(2))
            else:
                ms = re.search(r"(\d+)", v)
                if ms:
                    slide_target = int(ms.group(1))

    if slide_min is None and slide_max is None and slide_target is None:
        mr = re.search(r"(\d+)\s*[-–~至到]\s*(\d+)\s*(?:页|张|slides?)", text_blob, re.I)
        if mr:
            slide_min, slide_max = int(mr.group(1)), int(mr.group(2))
        else:
            mmax = re.search(r"(?:不超过|最多|上限|at\s+most|max(?:imum)?|<=|≤)\s*(\d+)\s*(?:页|张|slides?)", text_blob, re.I)
            if mmax:
                slide_max = int(mmax.group(1))
            mmin = re.search(r"(?:不少于|至少|at\s+least|min(?:imum)?|>=|≥)\s*(\d+)\s*(?:页|张|slides?)", text_blob, re.I)
            if mmin:
                slide_min = int(mmin.group(1))
            mexact = re.search(r"(?:共|恰好|严格|exactly|total\s+of)\s*(\d+)\s*(?:页|张|slides?)", text_blob, re.I)
            if mexact and slide_max is None and slide_min is None:
                slide_target = int(mexact.group(1))

    if slide_target is None:
        if slide_min and slide_max:
            slide_target = (slide_min + slide_max) // 2
        elif duration_min:
            # Academic talk pacing: roughly 1.0–1.25 min/slide, bounded cleanly
            est = max(6, min(20, int(round(duration_min / 1.15))))
            if slide_max:
                est = min(est, slide_max)
            if slide_min:
                est = max(est, slide_min)
            slide_target = est
        else:
            slide_target = min(slide_max, 10) if slide_max else max(slide_min or 10, 10)

    if slide_min is None:
        slide_min = max(4, slide_target - 2) if slide_max is None else min(slide_target, max(4, slide_max - 3))
    if slide_max is None:
        slide_max = max(slide_target, slide_min + 4)

    return {
        "audience": audience or "academic peer researchers (general domain conference / lab seminar)",
        "duration_minutes": duration_min or 12.0,
        "slide_count_min": slide_min,
        "slide_count_max": slide_max,
        "slide_count_target": slide_target,
        "language": _detect_language(case, task_md),
    }


def _resolve_input_path(raw: str, base_dirs: list[Path]) -> Path | None:
    if not raw or not isinstance(raw, str):
        return None
    p = Path(raw)
    if p.is_file():
        return p.resolve()
    for base in base_dirs:
        cand = (base / raw).resolve()
        if cand.is_file():
            return cand
        cand2 = (base / Path(raw).name).resolve()
        if cand2.is_file():
            return cand2
    return None


def classify_input_files(case: dict[str, Any], input_dir: Path) -> dict[str, Any]:
    """Identify primary paper(s), supplementary materials, template .pptx, and starting deck .pptx."""
    base_dirs = [input_dir, input_dir.parent, Path("/input"), Path.cwd()]
    declared_papers: list[Path] = []
    declared_templates: list[Path] = []
    declared_starting_decks: list[Path] = []
    declared_assets: list[Path] = []

    def visit(obj: Any, key_hint: str = "") -> None:
        if isinstance(obj, str):
            resolved = _resolve_input_path(obj, base_dirs)
            if not resolved:
                return
            ext = resolved.suffix.lower()
            hint = (key_hint + " " + resolved.name).lower()
            if ext in DECK_EXTENSIONS:
                if any(tok in hint for tok in ("start", "initial", "draft", "existing", "base_deck", "input_deck", "adapt", "edit", "revise", "current")):
                    if resolved not in declared_starting_decks:
                        declared_starting_decks.append(resolved)
                else:
                    if resolved not in declared_templates:
                        declared_templates.append(resolved)
            elif ext in IMAGE_EXTENSIONS:
                if resolved not in declared_assets:
                    declared_assets.append(resolved)
            elif ext in PAPER_EXTENSIONS and resolved.name.lower() not in ("case.json", "task.md", "resources.yaml"):
                if resolved not in declared_papers:
                    declared_papers.append(resolved)
        elif isinstance(obj, list):
            for item in obj:
                visit(item, key_hint)
        elif isinstance(obj, dict):
            for k, v in obj.items():
                if k in ("output_contract", "expected_outputs", "output_fields"):
                    continue
                visit(v, f"{key_hint} {k}")

    visit(case)

    # Scan input_dir for any files not explicitly named in case.json
    discovered_papers: list[Path] = []
    discovered_decks: list[Path] = []
    discovered_images: list[Path] = []
    discovered_materials: list[Path] = []
    discovered_workorders: list[Path] = []
    if input_dir.is_dir():
        for p in sorted(input_dir.rglob("*")):
            if not p.is_file():
                continue
            name_low = p.name.lower()
            if name_low in ("case.json", "task.md", "config.json", "resources.yaml"):
                continue
            rp = p.resolve()
            ext = rp.suffix.lower()
            if ext == ".json" and ("workorder" in name_low or "work_order" in name_low or "work-order" in name_low):
                if rp not in discovered_workorders:
                    discovered_workorders.append(rp)
                continue
            if name_low == "material.json":
                if rp not in discovered_materials:
                    discovered_materials.append(rp)
                continue
            if ext in DECK_EXTENSIONS:
                if rp not in declared_templates and rp not in declared_starting_decks:
                    discovered_decks.append(rp)
            elif ext in IMAGE_EXTENSIONS:
                if rp not in declared_assets:
                    discovered_images.append(rp)
            elif ext in PAPER_EXTENSIONS:
                if rp not in declared_papers:
                    discovered_papers.append(rp)

    # Also visit material.json and slide-workorder.json to discover declared paper/template/starting-deck paths
    for extra_json in (*discovered_materials, *discovered_workorders):
        try:
            ej_data = read_json(extra_json)
            if isinstance(ej_data, (dict, list)):
                visit(ej_data, extra_json.stem)
        except Exception:
            pass

    for d in discovered_decks:
        nl = d.name.lower()
        if any(tok in nl for tok in ("start", "initial", "draft", "existing", "current", "adapt", "edit", "base_deck")):
            if d not in declared_starting_decks:
                declared_starting_decks.append(d)
        elif any(tok in nl for tok in ("template", "master", "theme", "style", "模板")):
            if d not in declared_templates:
                declared_templates.append(d)
        else:
            # Ambiguous pptx: inspect later (0 slides => template; >=1 slides => could be template or starting deck)
            if d not in declared_templates:
                declared_templates.append(d)

    all_papers = [p for p in (declared_papers + discovered_papers) if p not in discovered_workorders]
    # Keep material.json only as fallback paper source if no primary PDF/XML/MD/TXT paper exists
    if not all_papers and discovered_materials:
        all_papers = list(discovered_materials)
    # Prefer PDF > XML > TEX > MD > TXT > JSON for primary paper
    rank = {".pdf": 0, ".xml": 1, ".tex": 2, ".md": 3, ".txt": 4, ".html": 5, ".htm": 5, ".json": 6}
    all_papers_sorted = sorted(all_papers, key=lambda p: (0 if p in declared_papers else 1, rank.get(p.suffix.lower(), 9), p.name))

    return {
        "primary_paper": str(all_papers_sorted[0]) if all_papers_sorted else None,
        "all_papers": [str(p) for p in all_papers_sorted],
        "template_pptx": str(declared_templates[0]) if declared_templates else None,
        "all_templates": [str(p) for p in declared_templates],
        "starting_deck_pptx": str(declared_starting_decks[0]) if declared_starting_decks else None,
        "all_starting_decks": [str(p) for p in declared_starting_decks],
        "input_images": [str(p) for p in (declared_assets + discovered_images)],
        "material_json": str(discovered_materials[0]) if discovered_materials else None,
        "workorder_jsons": [str(p) for p in discovered_workorders],
    }


def detect_expected_pptx_filename(case: dict[str, Any], task_md: str) -> str:
    """Detect whether the case requires a specific output .pptx filename."""
    candidates: list[str] = []
    for key in ("output_contract", "expected_outputs", "deliverables", "output_files"):
        val = case.get(key)
        if val is not None:
            for s in _iter_strings(val):
                for m in re.findall(r"([A-Za-z0-9_./-]+\.pptx)\b", s):
                    candidates.append(Path(m).name)
    for m in re.findall(r"(?:/app/output/|output/)([A-Za-z0-9_.-]+\.pptx)\b", task_md):
        candidates.append(Path(m).name)
    for c in candidates:
        if c.lower() not in ("template.pptx", "starting_deck.pptx", "input.pptx"):
            return c
    return "presentation.pptx"


def normalize_spec(value: Any) -> dict[str, Any]:
    if isinstance(value, dict):
        return value
    if isinstance(value, str):
        low = value.strip().lower()
        if low in _TYPES or low in _FILE_TYPES:
            return {"type": low}
        return {"description": value}
    return {}


def contract_field_specs(case: dict[str, Any] | None) -> tuple[list[str], dict[str, dict[str, Any]]]:
    """Return (required_paths, specs_by_path) from Harbor output_contract declarations."""
    case = case if isinstance(case, dict) else {}
    required_paths: list[str] = []
    specs: dict[str, dict[str, Any]] = {}

    def add_req(path: str, spec: dict[str, Any] | None = None) -> None:
        p = path.strip()
        if not p:
            return
        if p not in required_paths:
            required_paths.append(p)
        if spec:
            specs[p] = {**specs.get(p, {}), **spec}

    def add_spec(path: str, spec: dict[str, Any] | None = None) -> None:
        p = path.strip()
        if p and spec:
            specs[p] = {**specs.get(p, {}), **spec}

    def collect_list(declaration: Any, prefix: str = "") -> None:
        if isinstance(declaration, str) and declaration.strip():
            add_req(prefix + declaration.strip())
        elif isinstance(declaration, list):
            for item in declaration:
                if isinstance(item, dict):
                    if item.get("required") is False:
                        continue
                    name = item.get("name") or item.get("field") or item.get("path")
                    if isinstance(name, str) and name.strip():
                        spec = {k: v for k, v in item.items() if k not in ("name", "field", "path")}
                        add_req(prefix + name.strip(), spec)
                elif isinstance(item, str) and item.strip():
                    add_req(prefix + item.strip())

    def collect_schema(schema: Any, prefix: str = "", include_props_if_no_req: bool = True) -> None:
        if not isinstance(schema, dict):
            return
        props = schema.get("properties") if isinstance(schema.get("properties"), dict) else {}
        req_list: list[Any] | None = None
        for rk in ("required", "required_keys", "required_fields", "required_top_level_keys"):
            if isinstance(schema.get(rk), list):
                req_list = schema.get(rk)
                break

        if isinstance(req_list, list):
            for key in req_list:
                if isinstance(key, str) and key.strip():
                    k = key.strip()
                    child = props.get(k)
                    add_req(f"{prefix}{k}", normalize_spec(child) if child is not None else {})
                    if isinstance(child, dict):
                        collect_schema(child, f"{prefix}{k}.", include_props_if_no_req=False)
        elif include_props_if_no_req and props:
            for key, child in props.items():
                if isinstance(key, str) and key.strip():
                    k = key.strip()
                    cs = normalize_spec(child)
                    if cs.get("required") is not False:
                        add_req(f"{prefix}{k}", cs)
                    if isinstance(child, dict):
                        collect_schema(child, f"{prefix}{k}.", include_props_if_no_req=True)

        for key, child in props.items():
            if isinstance(key, str) and key.strip():
                add_spec(f"{prefix}{key.strip()}", normalize_spec(child))
                if isinstance(child, dict) and not (isinstance(req_list, list) and key in req_list):
                    collect_schema(child, f"{prefix}{key.strip()}.", include_props_if_no_req=False)

    def collect_declared_map(declaration: Any, prefix: str = "") -> None:
        if isinstance(declaration, dict):
            for key, spec in declaration.items():
                if not isinstance(key, str) or not key.strip():
                    continue
                k = key.strip()
                nspec = normalize_spec(spec)
                if not (isinstance(spec, dict) and spec.get("required") is False):
                    add_req(f"{prefix}{k}", nspec)
                else:
                    add_spec(f"{prefix}{k}", nspec)
                if isinstance(spec, dict) and ("properties" in spec or "required" in spec):
                    collect_schema(spec, f"{prefix}{k}.", include_props_if_no_req=False)
        else:
            collect_list(declaration, prefix=prefix)

    contract = case.get("output_contract")
    if isinstance(contract, dict):
        plain = {k: v for k, v in contract.items() if k not in _META_KEYS}
        if plain:
            collect_declared_map(plain)
        for sub_k in ("schema", "result_json", "result_schema"):
            if isinstance(contract.get(sub_k), dict):
                collect_schema(contract[sub_k], "", include_props_if_no_req=True)
        collect_schema(contract, "", include_props_if_no_req=True)
        if "fields" in contract:
            collect_declared_map(contract.get("fields"))
    elif contract is not None:
        collect_list(contract)

    for key in ("output_fields", "required_fields", "expected_fields", "required_keys", "required_top_level_keys"):
        if case.get(key) is not None:
            collect_declared_map(case.get(key))

    return required_paths, specs


def strict_allowed_top_keys(case: dict[str, Any] | None) -> set[str] | None:
    """When output_contract sets additionalProperties: false, return exact allowed top-level key set."""
    if not isinstance(case, dict):
        return None
    contract = case.get("output_contract")
    containers: list[dict[str, Any]] = []
    if isinstance(contract, dict):
        containers.append(contract)
        for sub_k in ("schema", "result_json", "result_schema"):
            if isinstance(contract.get(sub_k), dict):
                containers.append(contract[sub_k])
    if not any(c.get("additionalProperties") is False for c in containers):
        return None

    for c in containers:
        for ak in ("allowed_top_level_keys", "allowed_keys"):
            val = c.get(ak)
            if isinstance(val, list) and val:
                return {str(k).strip() for k in val if isinstance(k, str) and k.strip()}

    req_paths, specs = contract_field_specs(case)
    allowed: set[str] = set()
    for p in list(req_paths) + list(specs.keys()):
        top = p.split(".", 1)[0].strip()
        if top:
            allowed.add(top)
    return allowed or None


def get_nested(obj: dict[str, Any], path: str) -> tuple[bool, Any]:
    cur: Any = obj
    for part in path.split("."):
        if isinstance(cur, dict) and part in cur:
            cur = cur[part]
        else:
            return False, None
    return True, cur


def set_nested(obj: dict[str, Any], path: str, value: Any) -> None:
    parts = path.split(".")
    if parts[0] in _RESERVED_TOP:
        return
    cur = obj
    for part in parts[:-1]:
        nxt = cur.get(part)
        if not isinstance(nxt, dict):
            nxt = {}
            cur[part] = nxt
        cur = nxt
    cur[parts[-1]] = value


def project_contract_aliases(
    result_doc: dict[str, Any],
    case: dict[str, Any] | None,
    case_outputs: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Auto-project canonical presentation fields into any top-level keys required by output_contract."""
    req_paths, specs = contract_field_specs(case)
    all_keys = set(req_paths) | set(specs.keys())

    res = result_doc.get("result", {})
    run_status = result_doc.get("run_status", {})
    ev = result_doc.get("evidence", {})
    render_rec = res.get("render_and_version_record", {})
    ed_pres = res.get("editable_presentation", {})
    render_inner = render_rec.get("render") if isinstance(render_rec.get("render"), dict) else {}

    pptx_path = ed_pres.get("pptx_path")
    pdf_path = render_rec.get("pdf_preview_path")
    preview_pngs = render_rec.get("preview_pngs") or []
    if pdf_path:
        export_art: Any = pdf_path
        if specs.get("export_artifact", {}).get("type") == "object":
            export_art = {
                "pdf_path": pdf_path,
                "preview_pngs": preview_pngs,
                "render_status": render_inner.get("render_status", "ok"),
            }
    else:
        export_art = {
            "pdf_path": None,
            "preview_pngs": preview_pngs,
            "render_status": render_inner.get("render_status") or "renderer_unavailable",
            "reason": render_inner.get("notes") or render_inner.get("error") or "LibreOffice (soffice) unavailable in runtime; no PDF fabricated.",
        }

    editable_src: Any = pptx_path
    if not editable_src:
        editable_src = {
            "pptx_path": None,
            "status": run_status.get("status"),
            "reason": run_status.get("reason") or "editable pptx unavailable",
        }
    elif specs.get("editable_source", {}).get("type") == "object":
        editable_src = ed_pres

    content_map_val = res.get("page_evidence_map") or res.get("slides") or []
    compliance_val = result_doc.get("compliance_checks") or {
        "evidence_audit": ev.get("verification") or {},
        "geometry_audit": render_rec.get("geometry_audit") or {},
        "template_compliance": render_rec.get("template_compliance") or {},
        "png_visual_audit": render_rec.get("png_visual_audit") or {},
        "render_status": render_inner.get("render_status") or "not_run",
    }
    exceptions_val = list(run_status.get("problems") or [])

    slides_list = res.get("slides") or []
    per_slide_sec = []
    for s in slides_list:
        sn = s.get("speaker_notes")
        tsec = sn.get("time_allocation_sec") if isinstance(sn, dict) else None
        per_slide_sec.append({"slide_number": s.get("slide_number"), "time_allocation_sec": tsec})

    alias_map: dict[str, Any] = {
        "status": run_status.get("status"),
        "status_reason": run_status.get("reason"),
        "sources": result_doc.get("sources"),
        "changes": result_doc.get("change_log"),
        "change_log": result_doc.get("change_log"),
        "change_records": result_doc.get("change_log"),
        "paper_title": result_doc.get("input", {}).get("paper_title"),
        "title": res.get("deck_title") or result_doc.get("input", {}).get("paper_title"),
        "deck_title": res.get("deck_title"),
        "summary": res.get("narrative_summary"),
        "narrative_arc": res.get("narrative_arc"),
        "plan": {
            "deck_title": res.get("deck_title"),
            "narrative_summary": res.get("narrative_summary"),
            "narrative_arc": res.get("narrative_arc"),
            "slide_count": res.get("slide_count"),
            "slides": slides_list,
        },
        "editable_source": editable_src,
        "export_artifact": export_art,
        "content_map": content_map_val,
        "claim_source_map": content_map_val,
        "compliance_checks": compliance_val,
        "exceptions": exceptions_val,
        "missing_materials": (result_doc.get("uncertainty") or {}).get("missing_materials", []) if isinstance(result_doc.get("uncertainty"), dict) else [],
        "cannot_determine": (result_doc.get("uncertainty") or {}).get("cannot_determine", []) if isinstance(result_doc.get("uncertainty"), dict) else [],
        "execution_failures": (result_doc.get("uncertainty") or {}).get("execution_failures", []) if isinstance(result_doc.get("uncertainty"), dict) else [],
        "time_allocation": {
            "duration_minutes": (result_doc.get("input", {}).get("constraints") or {}).get("duration_minutes"),
            "per_slide_sec": per_slide_sec,
        },
        "presentation_path": pptx_path,
        "pptx_path": pptx_path,
        "editable_presentation": ed_pres,
        "slides": slides_list,
        "slide_count": res.get("slide_count"),
        "speaker_notes": res.get("speaker_notes"),
        "speaker_notes_path": ed_pres.get("speaker_notes_md"),
        "evidence_map": res.get("page_evidence_map"),
        "page_evidence_map": res.get("page_evidence_map"),
        "evidence_map_path": ed_pres.get("evidence_map_md"),
        "render_record": render_rec,
        "render_and_version_record": render_rec,
        "pdf_preview_path": pdf_path,
        "preview_pdf": pdf_path,
        "preview_images": preview_pngs,
        "preview_pngs": preview_pngs,
        "template_compliance": render_rec.get("template_compliance"),
        "artifacts": render_rec.get("artifacts"),
        "verification": ev.get("verification"),
    }

    # Always keep standard Harbor root keys synchronized
    result_doc["status"] = run_status.get("status")
    result_doc["status_reason"] = run_status.get("reason")

    for path in all_keys:
        if "." in path:
            continue
        if path in _RESERVED_TOP and path != "uncertainty":
            continue
        if path in alias_map and alias_map[path] is not None:
            if path not in result_doc or result_doc[path] is None:
                result_doc[path] = alias_map[path]

    if isinstance(case_outputs, dict):
        for k, v in case_outputs.items():
            if not isinstance(k, str) or not k.strip():
                continue
            if "." in k:
                set_nested(result_doc, k, v)
            elif k not in _RESERVED_TOP or k == "uncertainty":
                result_doc[k] = v

    allowed_top = strict_allowed_top_keys(case)
    if allowed_top is not None:
        result_doc = {k: v for k, v in result_doc.items() if k in allowed_top}

    return result_doc


def _matches_type(value: Any, type_name: str) -> bool:
    tn = type_name.strip().lower()
    if tn in _FILE_TYPES:
        return isinstance(value, str)
    if tn in ("integer", "number") and isinstance(value, bool):
        return False
    expected = _TYPES.get(tn)
    if expected is None:
        return True
    return isinstance(value, expected)


def validate_contract(
    result_doc: dict[str, Any],
    case: dict[str, Any] | None,
    output_dir: Path,
    null_reasons: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Validate result_doc against case output_contract (types, enums, file existence)."""
    req_paths, specs = contract_field_specs(case)
    null_reasons = null_reasons or {}
    missing: list[str] = []
    schema_errors: list[str] = []

    for path in req_paths:
        exists, val = get_nested(result_doc, path)
        if not exists or val is None:
            if path in null_reasons and filled_value(null_reasons[path]):
                continue
            missing.append(path)
        elif isinstance(val, str) and not val.strip():
            missing.append(path)
        elif isinstance(val, list) and not val and path.split(".")[-1].lower() not in _EMPTY_LIST_OK_KEYS:
            # Legitimate empty lists for exceptions/warnings/uncertainty/errors/issues always pass
            pass

    allowed_top = strict_allowed_top_keys(case)
    if allowed_top is not None:
        extra_keys = sorted(k for k in result_doc.keys() if k not in allowed_top)
        if extra_keys:
            schema_errors.append(f"disallowed extra top-level keys (additionalProperties=false): {extra_keys}")

    for path, spec in specs.items():
        exists, val = get_nested(result_doc, path)
        if not exists or val is None:
            continue
        t = spec.get("type")
        if isinstance(t, str) and not _matches_type(val, t):
            schema_errors.append(f"{path}: expected {t}, got {type(val).__name__}")
        elif isinstance(t, list) and not any(_matches_type(val, item) for item in t if isinstance(item, str)):
            schema_errors.append(f"{path}: expected one of {t}, got {type(val).__name__}")
        if "enum" in spec and isinstance(spec["enum"], list) and val not in spec["enum"]:
            schema_errors.append(f"{path}: value {val!r} not in enum {spec['enum']}")
        if isinstance(val, str):
            if isinstance(spec.get("minLength"), int) and len(val) < spec["minLength"]:
                schema_errors.append(f"{path}: length {len(val)} < minLength {spec['minLength']}")
            if any(str(spec.get(k, "")).lower() in _FILE_TYPES for k in ("type", "format")):
                fp = Path(val)
                if not fp.is_file() and not (output_dir / val).is_file():
                    schema_errors.append(f"{path}: declared artifact file not found: {val}")
        if isinstance(val, list):
            if isinstance(spec.get("minItems"), int) and len(val) < spec["minItems"]:
                schema_errors.append(f"{path}: len {len(val)} < minItems {spec['minItems']}")
            if isinstance(spec.get("maxItems"), int) and len(val) > spec["maxItems"]:
                schema_errors.append(f"{path}: len {len(val)} > maxItems {spec['maxItems']}")

    return {
        "required_fields": req_paths,
        "missing_fields": missing,
        "schema_errors": schema_errors,
        "passed": not missing and not schema_errors,
    }


def parse_case_bundle(case_path: Path, task_md_path: Path | None = None) -> dict[str, Any]:
    """Load case.json, optional task.md, material.json, and slide-workorder.json into a unified intake summary."""
    case = read_json(case_path) if case_path.is_file() else {}
    input_dir = case_path.parent
    if task_md_path is None:
        cand = input_dir / "task.md"
        task_md_path = cand if cand.is_file() else None
    task_md = read_text(task_md_path) if (task_md_path and task_md_path.is_file()) else ""

    files = classify_input_files(case, input_dir)

    # Parse optional material.json and artifacts/slide-workorder.json directives and merge into effective constraints
    material_doc: dict[str, Any] = {}
    if files.get("material_json") and Path(files["material_json"]).is_file():
        try:
            raw_m = read_json(Path(files["material_json"]))
            if isinstance(raw_m, dict):
                material_doc = raw_m
        except Exception:
            pass

    workorder_docs: list[dict[str, Any]] = []
    for wp in files.get("workorder_jsons") or []:
        if Path(wp).is_file():
            try:
                raw_w = read_json(Path(wp))
                if isinstance(raw_w, dict):
                    workorder_docs.append(raw_w)
            except Exception:
                pass

    merged_case: dict[str, Any] = dict(case)
    extra_text_parts: list[str] = [task_md]
    workorder_directives: dict[str, Any] = {}
    for src_doc in (material_doc, *workorder_docs):
        if not src_doc:
            continue
        for ck in (
            "audience", "target_audience", "duration_minutes", "duration", "talk_minutes",
            "slide_count", "total_slides", "slide_count_min", "slide_count_max", "slide_count_target",
            "min_slides", "max_slides", "target_slides", "language", "lang", "constraints",
        ):
            if ck in src_doc and ck not in merged_case:
                merged_case[ck] = src_doc[ck]
            elif ck == "constraints" and isinstance(src_doc.get("constraints"), dict):
                merged_case["constraints"] = {**src_doc["constraints"], **(merged_case.get("constraints") if isinstance(merged_case.get("constraints"), dict) else {})}
        for dk in (
            "mode", "requested_mode", "request_mode", "operation", "source_preservation",
            "preserve_slides", "keep_slides", "locked_terms", "terminology", "template_inheritance",
            "required_sections", "total_slide_count", "total_slides",
        ):
            if dk in src_doc:
                workorder_directives[dk] = src_doc[dk]
        if isinstance(src_doc.get("total_slide_count"), int) and "slide_count_target" not in merged_case:
            merged_case["slide_count"] = {"exact": src_doc["total_slide_count"]}
        elif isinstance(src_doc.get("total_slides"), int) and "slide_count_target" not in merged_case:
            merged_case["slide_count"] = {"exact": src_doc["total_slides"]}
        extra_text_parts.append(json.dumps(src_doc, ensure_ascii=False)[:2000])

    case_id = (
        case.get("case_id")
        or case.get("id")
        or material_doc.get("case_id")
        or input_dir.name
        or "unknown-case"
    )
    constraints = _extract_numeric_constraint(merged_case, "\n".join(extra_text_parts))
    expected_pptx = detect_expected_pptx_filename(merged_case, "\n".join(extra_text_parts))
    req_paths, specs = contract_field_specs(case)

    return {
        "case_id": str(case_id),
        "case_json_path": str(case_path.resolve()) if case_path.is_file() else None,
        "task_md_path": str(task_md_path.resolve()) if (task_md_path and task_md_path.is_file()) else None,
        "material_json_path": files.get("material_json"),
        "workorder_paths": files.get("workorder_jsons", []),
        "workorder_directives": workorder_directives,
        "case_raw": case,
        "task_md_excerpt": task_md[:3000],
        "constraints": constraints,
        "files": files,
        "expected_pptx_filename": expected_pptx,
        "output_contract_summary": {
            "required_paths": req_paths,
            "declared_specs_count": len(specs),
            "strict_additional_properties": strict_allowed_top_keys(case) is not None,
        },
    }


FIGURE_PATH_KEYS: tuple[str, ...] = ("image_path", "asset_path", "path", "file_path", "file", "src")
FIGURE_LAYOUT_ROLES: frozenset[str] = frozenset({"text_plus_figure", "figure_focus", "multi_figure"})
_VALID_IMAGE_EXTS: frozenset[str] = frozenset({".png", ".jpg", ".jpeg", ".gif", ".bmp", ".tif", ".tiff", ".webp"})


def _normalize_visual_ref_key(ref_id: str) -> str:
    s = re.sub(r"\s+", " ", str(ref_id or "").strip().lower())
    m = re.match(r"^(?:(doc\d+:)\s*)?(?:(extended\s+data|supplementary|s)\s+)?(?:fig(?:ure)?\.?|图)\s*([a-z]?\d+)$", s)
    if m:
        doc_p = m.group(1) or ""
        pref = (m.group(2) or "").strip()
        return f"{doc_p}{pref + ' ' if pref else ''}fig:{m.group(3)}"
    m2 = re.match(r"^(?:(doc\d+:)\s*)?(?:(extended\s+data|supplementary|s)\s+)?(?:table|tab\.?|表)\s*([a-z]?\d+)$", s)
    if m2:
        doc_p = m2.group(1) or ""
        pref = (m2.group(2) or "").strip()
        return f"{doc_p}{pref + ' ' if pref else ''}tab:{m2.group(3)}"
    return s


def _is_valid_image_file(p: Path) -> bool:
    try:
        if not p.is_file() or p.stat().st_size <= 0:
            return False
        if p.suffix.lower() in _VALID_IMAGE_EXTS:
            return True
        head = p.read_bytes()[:12]
        return head.startswith((b"\x89PNG\r\n\x1a\n", b"\xff\xd8\xff", b"GIF8", b"BM", b"II*\x00", b"MM\x00*", b"RIFF"))
    except Exception:
        return False


def resolve_figure_image_path(
    fspec: dict[str, Any],
    work_dir: Path | None = None,
    visual_registry: list[dict[str, Any]] | None = None,
) -> tuple[Path | None, str | None, str | None]:
    """Resolve a slide figure entry to an existing image file.

    Returns (resolved_path, source_key_or_method, error_reason).
    1. Checks path alias keys in order: image_path, asset_path, path, file_path, file, src.
       Supports both absolute paths and paths relative to work_dir (or work_dir/assets).
       If an explicit non-empty path is given and does not exist / is invalid, fails explicitly.
    2. If no path field is supplied (omitted/empty), looks up ref_id in visual_registry
       (or work_dir/visuals.json / work_dir/paper_index.json).
    """
    explicit_key: str | None = None
    explicit_raw: str | None = None
    for k in FIGURE_PATH_KEYS:
        val = fspec.get(k)
        if isinstance(val, str) and val.strip():
            explicit_key = k
            explicit_raw = val.strip()
            break

    if explicit_raw is not None:
        raw_p = Path(explicit_raw)
        candidates: list[Path] = [raw_p]
        if not raw_p.is_absolute() and work_dir is not None:
            candidates.append(work_dir / raw_p)
            candidates.append(work_dir / "assets" / raw_p)
        for cand in candidates:
            if _is_valid_image_file(cand):
                return cand.resolve(), explicit_key, None
        return None, explicit_key, f"explicit {explicit_key}={explicit_raw!r} does not exist or is not a valid image file"

    rid = str(fspec.get("ref_id") or "").strip()
    if not rid:
        return None, None, "figure entry lacks both image_path (or alias) and ref_id"

    reg = list(visual_registry) if visual_registry else []
    if not reg and work_dir is not None:
        for fname in ("visuals.json", "paper_index.json"):
            jp = work_dir / fname
            if jp.is_file():
                try:
                    data = read_json(jp)
                    if isinstance(data, list):
                        reg = data
                        break
                    if isinstance(data, dict):
                        reg = data.get("visual_registry") or data.get("visuals") or []
                        if reg:
                            break
                except Exception:
                    pass

    want_key = _normalize_visual_ref_key(rid)
    for entry in reg:
        if not isinstance(entry, dict):
            continue
        erid = str(entry.get("ref_id") or "").strip()
        eraw = str(entry.get("raw_ref_id") or "").strip()
        if _normalize_visual_ref_key(erid) == want_key or (eraw and _normalize_visual_ref_key(eraw) == want_key):
            crop = entry.get("crop") if isinstance(entry.get("crop"), dict) else {}
            for ck in ("crop_path", "asset_path", "image_path", "path"):
                cp_val = crop.get(ck) or entry.get(ck)
                if isinstance(cp_val, str) and cp_val.strip():
                    cp = Path(cp_val.strip())
                    cands = [cp]
                    if not cp.is_absolute() and work_dir is not None:
                        cands.extend([work_dir / cp, work_dir / "assets" / cp])
                    for c in cands:
                        if _is_valid_image_file(c):
                            return c.resolve(), f"ref_id_auto_lookup:{erid}", None

    return None, None, f"no image_path/asset_path provided and no cropped asset found for ref_id={rid!r}"
