#!/usr/bin/env python3
"""High-level one-command workflow orchestrators: auto-build and quick-edit.

Compresses the 11-step atomic CLI workflow into 1-2 commands for step-budgeted agents
while preserving 100% of the underlying OOXML guarantees, fact audits, version history,
blast-radius proofs, official runtime input discovery (case.json, material.json,
artifacts/slide-workorder.json, target-template.pptx, starting-deck.pptx), and strict
output_contract compliance (list, flat dict, and JSON Schema contracts).
"""

from __future__ import annotations

import copy
import csv
import datetime
import json
import re
import shutil
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Set, Tuple

from deck_builder import build_deck
from deck_editor import edit_deck
from ooxml_core import inspect_pptx, sha256_file
from render_audit import (
    FIG_REF_RE,
    _normalize_fig_tag,
    audit_revision,
    classify_exception_taxonomy,
    compare_decks,
    probe_environment,
    promote_revision,
    record_revision,
    render_revision,
    rollback_revision,
)
from source_extractor import extract_sources

SYNTHESIS_REMINDER_MSG = (
    "SYNTHESIS_REMINDER: Input plan still carries '_auto_draft_unrefined': true. "
    "Before final submission, read /input/material.json, /input/artifacts/slide-workorder.json, "
    "task.md, and extracted sources to rewrite slide titles/claims/bullets into concise academic "
    "assertions (not raw paragraph excerpts), crop/attach exact paper figures, verify all numbers, "
    "and remove '_auto_draft_unrefined'."
)

DANGLING_END_WORDS = {
    "a", "an", "the", "of", "in", "to", "for", "with", "and", "or", "by", "on",
    "from", "at", "as", "is", "are", "was", "were", "be", "been", "being",
    "that", "which", "who", "whom", "whose", "into", "onto", "upon", "over",
    "under", "between", "through", "during", "without", "within", "about",
    "show", "shows", "showing", "using", "used", "via", "per", "than", "their",
    "this", "these", "those", "its", "our", "we", "they", "but", "not", "nor",
    "both", "either", "neither", "while", "whereas", "where", "when", "if",
}

AXIS_NOISE_RE = re.compile(
    r"^(?:[\d.\-+eE%,\s/:;()\[\]]+|"
    r"(?:epoch|epochs|step|steps|iteration|iterations|time|noise\s+strength|"
    r"log\s+loss|loss|accuracy|test\s+set\s+accuracy|test\s+set\s+log\s+loss|"
    r"classification\s+error|reconstruction\s+error|error\s+rate|training\s+loss|"
    r"validation\s+loss|precision|recall|f1|auc|roc|fpr|tpr|snr|psnr|ssim)"
    r"(?:\s*\([^)]*\))?)$",
    re.IGNORECASE,
)

CAPTION_LINE_RE = re.compile(r"^(?:Fig(?:ure)?\.?|Table|Tab\.?|Algorithm|图|表)\s*S?\d+[A-Za-z]?\s*[:.|]", re.IGNORECASE)


def _utc_now() -> str:
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _next_rev_id(work_root: Path) -> str:
    """Compute the next sequential revNNN identifier under work_root."""
    max_num = 0
    vpath = work_root / "versions.json"
    if vpath.exists():
        try:
            ledger = json.loads(vpath.read_text(encoding="utf-8"))
            for r in ledger.get("revisions", []):
                m = re.match(r"^rev(\d+)$", str(r.get("rev_id", "")))
                if m:
                    max_num = max(max_num, int(m.group(1)))
        except Exception:
            pass
    if work_root.exists():
        for child in work_root.iterdir():
            if child.is_dir():
                m = re.match(r"^rev(\d+)$", child.name)
                if m:
                    max_num = max(max_num, int(m.group(1)))
    return f"rev{max_num + 1:03d}"


def _find_case_json(input_paths: Sequence[Path], case_arg: Optional[str] = None) -> Optional[Path]:
    if case_arg:
        p = Path(case_arg).resolve()
        return p if p.exists() else None
    for inp in input_paths:
        if inp.is_file() and inp.name.lower() == "case.json":
            return inp.resolve()
        if inp.is_dir():
            direct = inp / "case.json"
            if direct.exists():
                return direct.resolve()
            for c in sorted(inp.rglob("case.json")):
                return c.resolve()
    return None


def _find_runtime_json_files(input_paths: Sequence[Path]) -> Tuple[Optional[Path], List[Path]]:
    """Locate /input/material.json and /input/artifacts/slide-workorder.json (plus any *workorder*.json)."""
    material_path: Optional[Path] = None
    workorders: List[Path] = []
    seen: Set[str] = set()

    def _inspect_file(f: Path) -> None:
        nonlocal material_path
        rp = str(f.resolve())
        if rp in seen:
            return
        seen.add(rp)
        nl = f.name.lower()
        if nl == "material.json" and material_path is None:
            material_path = f.resolve()
        elif "workorder" in nl and f.suffix.lower() == ".json":
            workorders.append(f.resolve())

    for inp in input_paths:
        if inp.is_file():
            _inspect_file(inp)
        elif inp.is_dir():
            for child in sorted(inp.rglob("*.json")):
                if child.is_file():
                    _inspect_file(child)

    # Prioritize exact slide-workorder.json first
    workorders.sort(key=lambda p: (0 if p.name.lower() == "slide-workorder.json" else 1, str(p)))
    return (material_path, workorders)


def _parse_case_meta(
    input_paths: Sequence[Path],
    case_path: Optional[Path],
    probe_data: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Extract normalized task constraints across case.json, material.json, and *workorder*.json."""
    cdata: Dict[str, Any] = {}
    if case_path and case_path.exists():
        try:
            loaded = json.loads(case_path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                cdata = loaded
        except Exception:
            cdata = {}

    material_path, workorder_paths = _find_runtime_json_files(input_paths)
    mdata: Dict[str, Any] = {}
    if material_path and material_path.exists():
        try:
            loaded_m = json.loads(material_path.read_text(encoding="utf-8"))
            if isinstance(loaded_m, dict):
                mdata = loaded_m
        except Exception:
            mdata = {}

    wdata: Dict[str, Any] = {}
    primary_workorder: Optional[Path] = workorder_paths[0] if workorder_paths else None
    for wp in workorder_paths:
        try:
            loaded_w = json.loads(wp.read_text(encoding="utf-8"))
            if isinstance(loaded_w, dict):
                for k, v in loaded_w.items():
                    wdata.setdefault(k, v)
        except Exception:
            pass

    # Merge lookup sources: workorder > case.json > material.json (including nested constraints/requirements dicts)
    def _lookup_sources() -> List[Dict[str, Any]]:
        srcs: List[Dict[str, Any]] = []
        for root_obj in (wdata, cdata, mdata):
            if isinstance(root_obj, dict) and root_obj:
                srcs.append(root_obj)
                for sub_k in ("constraints", "requirements", "budget", "delivery", "specification", "spec"):
                    sub_v = root_obj.get(sub_k)
                    if isinstance(sub_v, dict):
                        srcs.append(sub_v)
        return srcs

    lookup_dicts = _lookup_sources()

    def _first_val(keys: Sequence[str]) -> Any:
        for d in lookup_dicts:
            for k in keys:
                if k in d and d[k] not in (None, ""):
                    return d[k]
        return None

    case_id = str(cdata.get("case_id") or cdata.get("id") or wdata.get("case_id") or mdata.get("case_id") or "academic-ppt-case")
    audience = str(_first_val(("audience", "target_audience")) or "同行评审")
    language = str(_first_val(("language", "lang", "target_language")) or "zh-CN")

    # Requested mode (create vs edit/adapt)
    raw_mode = str(_first_val(("mode", "requested_mode", "task_mode", "request_mode", "operation", "workflow")) or "").strip()
    requested_mode = raw_mode or None

    # Target slide count
    target_count: Optional[int] = None
    for k in ("total_slides", "slide_count", "target_slides", "count", "num_slides", "pages", "page_count"):
        v = _first_val((k,))
        if isinstance(v, int) and v > 0:
            target_count = v
            break
        if isinstance(v, dict):
            hi = v.get("target") or v.get("max") or v.get("min")
            lo = v.get("min") or hi
            if isinstance(hi, int) and isinstance(lo, int) and hi > 0:
                target_count = max(lo, min(hi, (lo + hi) // 2))
                break

    # Target duration seconds
    target_seconds: int = 300
    sec_v = _first_val(("seconds", "duration_seconds", "time_budget_seconds", "talk_seconds"))
    if isinstance(sec_v, (int, float)) and sec_v > 0:
        target_seconds = int(sec_v)
    else:
        min_v = _first_val(("duration_minutes", "talk_minutes", "minutes"))
        if isinstance(min_v, (int, float)) and min_v > 0:
            target_seconds = int(round(float(min_v) * 60))
        else:
            dur_v = _first_val(("duration",))
            if isinstance(dur_v, (int, float)) and dur_v > 0:
                target_seconds = int(dur_v * 60) if dur_v <= 45 else int(dur_v)

    # Source preservation, locked terms/symbols, and template inheritance requirements
    source_preservation = _first_val(("source_preservation", "preserve_sources", "preservation_rules", "preserve_untouched"))
    template_inheritance = _first_val(("template_inheritance", "inherit_template", "preserve_master"))
    locked_terms: List[str] = []
    locked_symbols: List[str] = []
    for d in lookup_dicts:
        for lt in (d.get("locked_terms") or []):
            if str(lt).strip() and str(lt).strip() not in locked_terms:
                locked_terms.append(str(lt).strip())
        for ls in (d.get("locked_symbols") or []):
            if str(ls).strip() and str(ls).strip() not in locked_symbols:
                locked_symbols.append(str(ls).strip())

    # Resolve template vs starting deck (explicitly recognizing target-template.pptx & starting-deck.pptx)
    all_decks: List[Dict[str, Any]] = list((probe_data or {}).get("decks_inspected") or [])
    if not all_decks:
        for inp in input_paths:
            cand_files = [inp] if inp.is_file() else (sorted(inp.rglob("*")) if inp.is_dir() else [])
            for f in cand_files:
                if f.is_file() and f.suffix.lower() in (".pptx", ".potx"):
                    try:
                        di = inspect_pptx(f)
                        all_decks.append({"path": str(f.resolve()), "slide_count": len(di["slides"]), "layouts": di["layouts"]})
                    except Exception:
                        pass

    template_path: Optional[str] = None
    starting_path: Optional[str] = None

    def _resolve_case_file(val: Any) -> Optional[str]:
        if not isinstance(val, str) or not val.strip():
            return None
        p = Path(val)
        if p.is_absolute() and p.exists():
            return str(p.resolve())
        for base_ref in (primary_workorder, case_path, material_path):
            if base_ref:
                rel = (base_ref.parent / p).resolve()
                if rel.exists():
                    return str(rel)
        for inp in input_paths:
            base = inp if inp.is_dir() else inp.parent
            rel = (base / p).resolve()
            if rel.exists():
                return str(rel)
            if inp.is_dir():
                for found in sorted(inp.rglob(p.name)):
                    if found.is_file():
                        return str(found.resolve())
        return None

    for k in ("target_template", "template", "template_path", "template_file", "target_template_pptx"):
        found = _resolve_case_file(_first_val((k,)))
        if found:
            template_path = found
            break
    for k in ("starting_deck", "starting", "starting_pptx", "starting_deck_pptx", "source_deck", "source_pptx"):
        found = _resolve_case_file(_first_val((k,)))
        if found:
            starting_path = found
            break

    if not template_path:
        # Priority 1: exact target-template.pptx/.potx
        for d in all_decks:
            dp = str(d.get("path", ""))
            name_l = Path(dp).name.lower()
            if dp == starting_path:
                continue
            if name_l in ("target-template.pptx", "target-template.potx", "target_template.pptx", "target_template.potx"):
                template_path = dp
                break
    if not template_path:
        # Priority 2: .potx, *template*, *tpl*, or 0-slide .pptx
        for d in all_decks:
            dp = str(d.get("path", ""))
            name_l = Path(dp).name.lower()
            if dp == starting_path:
                continue
            if name_l.endswith(".potx") or "template" in name_l or "tpl" in name_l or d.get("slide_count") == 0:
                template_path = dp
                break

    if not starting_path:
        # Priority 1: exact starting-deck.pptx / starting.pptx
        for d in all_decks:
            dp = str(d.get("path", ""))
            name_l = Path(dp).name.lower()
            if dp == template_path:
                continue
            if name_l in ("starting-deck.pptx", "starting_deck.pptx", "starting.pptx"):
                starting_path = dp
                break
    if not starting_path:
        # Priority 2: *starting*, *draft*, *source*, or non-template .pptx with slides
        for d in all_decks:
            dp = str(d.get("path", ""))
            name_l = Path(dp).name.lower()
            if dp == template_path:
                continue
            if "starting" in name_l or "draft" in name_l or "source" in name_l or d.get("slide_count", 0) > 0:
                starting_path = dp
                break

    # Preserve output_contract natively whether list or dict!
    raw_oc = cdata.get("output_contract")
    if raw_oc is None:
        raw_oc = wdata.get("output_contract")
    oc_dict = raw_oc if isinstance(raw_oc, dict) else {}

    # Default deliverable filenames aligned with official output-contract.md (/app/output/presentation.pptx & presentation.pdf)
    deck_name = "presentation.pptx"
    pdf_name = "presentation.pdf"
    explicit_deck = False
    explicit_pdf = False

    for fname_val in (
        oc_dict.get("output_filename"),
        _first_val(("output_pptx", "deliverable_pptx", "editable_source_filename", "deck_filename")),
    ):
        if isinstance(fname_val, str) and fname_val.lower().endswith(".pptx"):
            deck_name = Path(fname_val).name
            explicit_deck = True
            break

    for ef_key in ("expected_files", "deliverable_paths"):
        ef = oc_dict.get(ef_key) or _first_val((ef_key,))
        if isinstance(ef, list):
            for item in ef:
                s = str(item)
                if s.lower().endswith(".pptx") and not explicit_deck:
                    deck_name = Path(s).name
                    explicit_deck = True
                elif s.lower().endswith(".pdf") and not explicit_pdf:
                    pdf_name = Path(s).name
                    explicit_pdf = True

    if explicit_deck and not explicit_pdf and deck_name != "presentation.pptx":
        pdf_name = Path(deck_name).with_suffix(".pdf").name

    # Decide recommended route cleanly from requested_mode + starting_path
    is_edit_mode = False
    if requested_mode:
        rm_l = requested_mode.lower()
        if any(tok in rm_l for tok in ("edit", "adapt", "revise", "localize", "update", "compress", "modify", "refine", "patch")):
            is_edit_mode = True
    elif starting_path:
        is_edit_mode = True

    return {
        "case_path": str(case_path) if case_path else None,
        "material_path": str(material_path) if material_path else None,
        "workorder_paths": [str(p) for p in workorder_paths],
        "case_data": cdata,
        "material_data": mdata,
        "workorder_data": wdata,
        "case_id": case_id,
        "audience": audience,
        "language": language,
        "requested_mode": requested_mode,
        "is_edit_mode": is_edit_mode,
        "target_count": target_count,
        "target_seconds": target_seconds,
        "source_preservation": source_preservation,
        "template_inheritance": template_inheritance,
        "locked_terms": locked_terms,
        "locked_symbols": locked_symbols,
        "template_path": template_path,
        "starting_path": starting_path,
        "output_contract": raw_oc,
        "deck_name": deck_name,
        "pdf_name": pdf_name,
    }


def _ends_with_dangling_word(text: str) -> bool:
    stripped = text.strip()
    if not stripped:
        return True
    if stripped[-1] in ".!?。！？":
        return False
    tokens = re.findall(r"[A-Za-z]+", stripped)
    if tokens and tokens[-1].lower() in DANGLING_END_WORDS:
        return True
    return False


def _clean_sentence(s: str, max_len: int = 132) -> str:
    """Clean and trim a sentence at a complete sentence/clause/word boundary (never mid-word or dangling)."""
    s = re.sub(r"\s+", " ", s).strip(" -•·|\t\r\n")
    # Strip stray leading figure/panel index prefixes like "2 | "
    s = re.sub(r"^(?:\d+[A-Za-z]?\s*[|｜]\s*)", "", s).strip()
    if len(s) <= max_len:
        return s

    head = s[: max_len + 1]
    cut = ""
    # Prefer true sentence end first, then clause punctuation, then word boundary
    for sep in ("。", "！", "？", ". ", "! ", "? ", "；", "; ", "，", ", ", " "):
        idx = head.rfind(sep)
        if idx >= int(max_len * 0.45):
            include_punct = sep in ("。", "！", "？") or sep.startswith((".", "!", "?"))
            cut = head[: idx + (1 if include_punct else 0)].strip()
            break
    if not cut:
        cut = s[:max_len].strip()
        while cut and (cut[-1].isdigit() or cut[-1] in ".·%eE+-"):
            cut = cut[:-1]

    # Never end on a dangling preposition/conjunction/article or unclosed parenthesis
    if cut.count("(") > cut.count(")"):
        cut = cut[: cut.rfind("(")].rstrip(" ,;:(-–—")
    if cut and cut[-1] not in ".!?。！？":
        words = cut.split()
        while len(words) > 3 and re.sub(r"[^A-Za-z]", "", words[-1]).lower() in DANGLING_END_WORDS:
            words.pop()
        cut = " ".join(words).rstrip(" ,;:(-–—")
        if cut and cut[-1] not in ".!?。！？":
            cut = cut + ("。" if any("\u4e00" <= ch <= "\u9fff" for ch in cut) else ".")
    return cut


def _is_axis_or_chart_noise(line: str) -> bool:
    s = re.sub(r"\s+", " ", line).strip(" -•·\t")
    if not s:
        return True
    if AXIS_NOISE_RE.match(s):
        return True
    # Pure numeric / tick list (e.g. "0 10 20 30 40 50")
    if re.fullmatch(r"[\d.\-+eE%,\s/]+", s):
        return True
    # Short legend / axis-label fragment without sentence punctuation (e.g., "Classification Error (%)", "GELU", "Log Loss (no dropout)")
    has_sent_punct = any(ch in s for ch in ".!?。！？")
    has_cjk = any("\u4e00" <= ch <= "\u9fff" for ch in s)
    if not has_sent_punct:
        if has_cjk:
            if len(s) < 12:
                return True
        else:
            words = re.findall(r"[A-Za-z0-9%]+", s)
            if len(words) <= 5 and len(s) < 48:
                return True
            # Axis label with parenthetical unit/setting like "Log Loss (dropout keep rate = 0.5)"
            if re.search(r"\([^)]*(?:%|rate|lr|dropout|epoch|ms|sec|hz)\b[^)]*\)\s*$", s, re.IGNORECASE) and len(words) <= 8:
                return True
    return False


def _reconstruct_prose_paragraphs(text: str) -> List[str]:
    """Reconstruct wrapped PDF/text lines into clean prose paragraphs while filtering axis labels & captions."""
    paragraphs: List[str] = []
    buf: List[str] = []
    in_caption = False

    def _flush() -> None:
        if not buf:
            return
        joined = ""
        for part in buf:
            if joined.endswith("-") and part and part[0].islower():
                joined = joined[:-1] + part
            elif joined:
                joined = joined + " " + part
            else:
                joined = part
        joined = re.sub(r"\s+", " ", joined).strip()
        if joined:
            paragraphs.append(joined)
        buf.clear()

    for raw_ln in text.splitlines():
        ln = raw_ln.strip()
        if not ln:
            _flush()
            in_caption = False
            continue
        if ln.startswith("===") or ln.startswith("#") or ln.startswith("[TABLE]") or ln.startswith("[FIGURE]"):
            _flush()
            in_caption = False
            continue
        if CAPTION_LINE_RE.match(ln):
            _flush()
            in_caption = True
            continue
        if in_caption:
            # Stay skipping wrapped caption continuation lines until a blank line, heading, or fresh body sentence
            if re.match(r"^\d+(?:\.\d+)*\s+[A-Z]", ln):
                in_caption = False
            else:
                if ln.endswith((".", "。", "!", "?")):
                    in_caption = False
                continue
        if _is_axis_or_chart_noise(ln):
            _flush()
            continue
        # Skip pure reference-list entries
        if re.match(r"^\[\d+\]\s+[A-Z]", ln) or re.match(r"^\d+\.\s+[A-Z][a-z]+,\s+[A-Z]\.", ln):
            _flush()
            continue
        # Skip short section number lines like "3.5" or "4 DISCUSSION"
        if re.fullmatch(r"\d+(?:\.\d+)*", ln) or (len(ln) < 35 and ln.isupper() and not any(ch in ln for ch in ".!?")):
            _flush()
            continue
        buf.append(ln)
    _flush()
    return paragraphs


SENT_SPLIT_RE = re.compile(
    r"(?<!\bet)(?<!\bal)(?<!\bFig)(?<!\bTab)(?<!\bEq)(?<!\bvs)(?<!\bDr)(?<!\bProf)(?<!\be\.g)(?<!\bi\.e)(?<=[.!?。！？])\s+"
)
BACKMATTER_PAGE_RE = re.compile(
    r"(?:^|\n)\s*(?:\d+\s+)?(?:REFERENCES|ACKNOWLEDGMENTS|ACKNOWLEDGEMENTS|BIBLIOGRAPHY|APPENDIX\s+[A-Z]|NOTES\s+AND\s+HISTORY)\b",
    re.IGNORECASE,
)


def _extract_clean_bullets(text: str, max_bullets: int = 4, max_len: int = 130) -> List[str]:
    """Extract complete, non-truncated, verbatim-grounded sentences from reconstructed source prose."""
    paragraphs = _reconstruct_prose_paragraphs(text)
    candidates: List[str] = []

    for para in paragraphs:
        parts = SENT_SPLIT_RE.split(para)
        for pt in parts:
            pt = re.sub(r"\s+", " ", pt).strip(" -•·|")
            pt = re.sub(r"^(?:\d+[A-Za-z]?\s*[|｜]\s*)", "", pt).strip()
            if len(pt) < 26:
                continue
            if _is_axis_or_chart_noise(pt):
                continue
            # Reject mid-sentence continuations (starting with lowercase ASCII or unbalanced parens)
            if pt[0].islower() or pt.count("(") != pt.count(")"):
                continue
            # Reject bibliography / citation lines & acknowledgments
            if re.match(r"^\[\d+\]\s+[A-Z]", pt) or re.match(r"^\d+\.\s+[A-Z][a-z]+,\s+[A-Z]\.", pt):
                continue
            if re.search(r"\b(?:thank\s+NVIDIA|we\s+would\s+like\s+to\s+thank|In\s+(?:Neural\s+Information|ICML|ICLR|CVPR|Proceedings))\b", pt, re.IGNORECASE):
                continue
            # Avoid injecting unbacked figure/table refs into auto-drafted bullets
            if FIG_REF_RE.search(pt):
                continue
            # Require strict sentence-ending punctuation so page-break fragments ("...fashion re") never pass
            if pt[-1] not in ".!?。！？":
                continue
            # Reject citation-only fragments ending with "et." or "al."
            if re.search(r"\b(?:et|al|e\.g|i\.e)\.\s*$", pt, re.IGNORECASE):
                continue
            cleaned = _clean_sentence(pt, max_len=max_len)
            if len(cleaned) >= 22 and not _ends_with_dangling_word(cleaned):
                candidates.append(cleaned)
            if len(candidates) >= max_bullets * 4:
                break
        if len(candidates) >= max_bullets * 4:
            break

    dedup: List[str] = []
    seen: Set[str] = set()
    for c in candidates:
        key = re.sub(r"\W+", "", c.lower())[:44]
        if key and key not in seen:
            seen.add(key)
            dedup.append(c)
        if len(dedup) >= max_bullets:
            break
    return dedup


def _pick_template_layouts(probe_data: Dict[str, Any], template_path: Optional[str]) -> Tuple[Optional[str], Optional[str]]:
    """Return (cover_layout_name, content_layout_name) from inspected template."""
    if not template_path:
        return (None, None)
    tpl_res = str(Path(template_path).resolve())
    deck_meta = next(
        (d for d in probe_data.get("decks_inspected", []) if str(Path(d.get("path", "")).resolve()) == tpl_res),
        None,
    )
    if not deck_meta:
        try:
            di = inspect_pptx(template_path)
            layouts = di.get("layouts", [])
        except Exception:
            layouts = []
    else:
        layouts = deck_meta.get("layouts", [])

    if not layouts:
        return (None, None)

    cover_name: Optional[str] = None
    content_name: Optional[str] = None
    for lay in layouts:
        nm = str(lay.get("name") or "")
        lt = str(lay.get("type") or lay.get("layout_type") or "").lower()
        if cover_name is None and (lt in ("title", "ctrtitle") or "title slide" in nm.lower()):
            cover_name = nm or lay.get("path")
        if content_name is None and (
            lt in ("obj", "tx", "twoobj", "objtx")
            or "title and content" in nm.lower()
            or "content" in nm.lower()
        ):
            content_name = nm or lay.get("path")
    if cover_name is None:
        cover_name = str(layouts[0].get("name") or layouts[0].get("path"))
    if content_name is None:
        idx = 1 if len(layouts) > 1 else 0
        content_name = str(layouts[idx].get("name") or layouts[idx].get("path"))
    return (cover_name, content_name)


def _extract_material_json_chunks(
    mdata: Dict[str, Any], material_name: str
) -> Tuple[Optional[str], List[Dict[str, Any]], List[Dict[str, Any]]]:
    """Extract structured title, section chunks, and tables from runtime /input/material.json."""
    if not isinstance(mdata, dict) or not mdata:
        return (None, [], [])
    title = str(mdata.get("title") or mdata.get("paper_title") or "").strip() or None
    chunks: List[Dict[str, Any]] = []
    tables: List[Dict[str, Any]] = []

    abstract = mdata.get("abstract") or mdata.get("summary")
    if isinstance(abstract, str) and abstract.strip():
        chunks.append({"file": material_name, "page": 1, "source": f"{material_name} abstract", "text": abstract.strip()})

    for sec_key in ("sections", "chapters", "parts", "slides", "topics"):
        secs = mdata.get(sec_key)
        if isinstance(secs, list):
            for idx, item in enumerate(secs, start=1):
                if isinstance(item, dict):
                    heading = str(item.get("title") or item.get("heading") or item.get("section") or f"Section {idx}").strip()
                    body_parts: List[str] = []
                    for bk in ("text", "content", "body", "summary", "findings", "claims", "bullets", "points"):
                        bv = item.get(bk)
                        if isinstance(bv, str) and bv.strip():
                            body_parts.append(bv.strip())
                        elif isinstance(bv, list):
                            for b in bv:
                                if isinstance(b, str) and b.strip():
                                    body_parts.append(b.strip())
                                elif isinstance(b, dict):
                                    t_txt = b.get("text") or b.get("claim") or b.get("summary")
                                    if isinstance(t_txt, str) and t_txt.strip():
                                        body_parts.append(t_txt.strip())
                    page_no = item.get("page") if isinstance(item.get("page"), int) else None
                    src_label = f"{material_name} p.{page_no}" if page_no else f"{material_name} {heading}"
                    if body_parts:
                        chunks.append({"file": material_name, "page": page_no, "source": src_label, "text": "\n".join(body_parts)})
                elif isinstance(item, str) and item.strip():
                    chunks.append({"file": material_name, "page": None, "source": f"{material_name} item {idx}", "text": item.strip()})

    for claim_key in ("key_findings", "claims", "results", "highlights", "conclusions"):
        cv = mdata.get(claim_key)
        if isinstance(cv, list) and cv:
            lines = []
            for item in cv:
                if isinstance(item, str) and item.strip():
                    lines.append(item.strip())
                elif isinstance(item, dict):
                    txt = item.get("claim") or item.get("text") or item.get("finding") or item.get("summary")
                    if isinstance(txt, str) and txt.strip():
                        lines.append(txt.strip())
            if lines:
                chunks.append({"file": material_name, "page": None, "source": f"{material_name} {claim_key}", "text": "\n".join(lines)})

    # Extract tables embedded inside material.json
    tbls = mdata.get("tables")
    if isinstance(tbls, list):
        for ti, tbl in enumerate(tbls, start=1):
            if not isinstance(tbl, dict):
                continue
            rows = tbl.get("rows") or tbl.get("data")
            headers = tbl.get("headers") or tbl.get("columns")
            grid: List[List[str]] = []
            if isinstance(headers, list) and headers:
                grid.append([str(h) for h in headers[:5]])
            if isinstance(rows, list):
                for r in rows[:5]:
                    if isinstance(r, list):
                        grid.append([str(c) for c in r[:5]])
                    elif isinstance(r, dict) and isinstance(headers, list):
                        grid.append([str(r.get(h, "")) for h in headers[:5]])
            if len(grid) >= 2 and len(grid[0]) >= 2:
                lbl = str(tbl.get("label") or tbl.get("id") or f"Table {ti}")
                cap = str(tbl.get("caption") or tbl.get("title") or lbl)
                tables.append({"table": grid, "caption": f"{lbl} · {_clean_sentence(cap, 80)}", "source": f"{material_name} {lbl}"})

    return (title, chunks, tables)


def _draft_plan_from_sources(
    probe_data: Dict[str, Any],
    source_index: Dict[str, Any],
    case_meta: Dict[str, Any],
    work_root: Path,
) -> Tuple[Dict[str, Any], Dict[str, Any]]:
    """Auto-synthesize a source-grounded, non-duplicated plan.draft.json + evidence_ledger.draft.json."""
    pages_chunks: List[Dict[str, Any]] = []
    usable_images: List[Dict[str, Any]] = []
    usable_tables: List[Dict[str, Any]] = []
    materials_list: List[str] = []
    doc_title: Optional[str] = None

    # 1) Consume structured /input/material.json first if present
    if case_meta.get("material_data"):
        m_name = Path(case_meta["material_path"]).name if case_meta.get("material_path") else "material.json"
        m_title, m_chunks, m_tables = _extract_material_json_chunks(case_meta["material_data"], m_name)
        if m_title:
            doc_title = m_title
        pages_chunks.extend(m_chunks)
        usable_tables.extend(m_tables)
        if case_meta.get("material_path"):
            materials_list.append(case_meta["material_path"])

    # 2) Consume extracted PDF / XML / TeX / DOCX / CSV / PNG / MD materials
    for fentry in source_index.get("files", []):
        fpath = Path(fentry["path"])
        fname = fentry["name"]
        fname_l = fname.lower()
        ext = fentry["ext"].lower()
        ex = fentry.get("extracted") or {}
        if fname_l in ("case.json", "material.json", "task.md", "resources.yaml", "resources.yml") or "workorder" in fname_l:
            continue
        if ext in (".pptx", ".potx"):
            continue
        materials_list.append(str(fpath))

        if ext == ".pdf" and ex.get("text_path") and Path(ex["text_path"]).exists():
            raw_txt = Path(ex["text_path"]).read_text(encoding="utf-8", errors="replace")
            parts = re.split(r"=== PAGE (\d+) ===", raw_txt)
            for pi in range(1, len(parts), 2):
                pno = int(parts[pi])
                ptext = parts[pi + 1].strip()
                if not ptext:
                    continue
                if doc_title is None and pno == 1:
                    for ln in ptext.splitlines():
                        cl = re.sub(r"\s+", " ", ln).strip()
                        if 10 <= len(cl) <= 130 and not cl.lower().startswith(("arxiv:", "published", "http", "doi")):
                            doc_title = cl
                            break
                pages_chunks.append({"file": fname, "page": pno, "source": f"{fname} p.{pno}", "text": ptext})
            for img_rec in ex.get("extracted_images") or []:
                px = img_rec.get("pixels") or [0, 0]
                img_p = img_rec.get("path")
                if img_p and Path(img_p).exists() and len(px) == 2 and px[0] >= 180 and px[1] >= 140:
                    usable_images.append(
                        {
                            "file": img_p,
                            "area": int(px[0]) * int(px[1]),
                            "pixels": px,
                            "source": f"{fname} p.{img_rec.get('page', 1)}",
                            "caption": f"Extracted visual · {fname} (p.{img_rec.get('page', 1)})",
                        }
                    )

        elif ext == ".xml" and ex.get("text_path") and Path(ex["text_path"]).exists():
            raw_txt = Path(ex["text_path"]).read_text(encoding="utf-8", errors="replace")
            secs = re.split(r"\n(?=## )", raw_txt)
            for si, sec in enumerate(secs, start=1):
                st = sec.strip()
                if not st:
                    continue
                if doc_title is None and si == 1:
                    first_ln = st.splitlines()[0].lstrip("# ").strip()
                    if first_ln:
                        doc_title = first_ln[:110]
                pages_chunks.append({"file": fname, "page": None, "source": f"{fname} Section {si}", "text": st})
            if ex.get("tables_path") and Path(ex["tables_path"]).exists():
                try:
                    td = json.loads(Path(ex["tables_path"]).read_text(encoding="utf-8"))
                    for tbl in td.get("tables") or []:
                        rows = tbl.get("data") or []
                        if len(rows) >= 2 and len(rows[0]) >= 2:
                            trim = [r[:5] for r in rows[:6]]
                            usable_tables.append(
                                {
                                    "table": trim,
                                    "caption": f"{tbl.get('label', 'Table')} · {_clean_sentence(str(tbl.get('caption') or fname), 80)}",
                                    "source": f"{fname} {tbl.get('label', 'Table')}",
                                }
                            )
                except Exception:
                    pass

        elif ext == ".tex" and ex.get("text_path") and Path(ex["text_path"]).exists():
            raw_txt = Path(ex["text_path"]).read_text(encoding="utf-8", errors="replace")
            pages_chunks.append({"file": fname, "page": None, "source": f"{fname}", "text": raw_txt[:8000]})
            for ti, rows in enumerate(ex.get("tables_preview") or [], start=1):
                if len(rows) >= 2 and len(rows[0]) >= 2:
                    trim = [r[:5] for r in rows[:6]]
                    usable_tables.append(
                        {
                            "table": trim,
                            "caption": f"Table {ti} · {fname}",
                            "source": f"{fname} Table {ti}",
                        }
                    )

        elif ext == ".docx" and ex.get("text_path") and Path(ex["text_path"]).exists():
            raw_txt = Path(ex["text_path"]).read_text(encoding="utf-8", errors="replace")
            if doc_title is None:
                for ln in raw_txt.splitlines():
                    cl = ln.strip("# ").strip()
                    if 8 <= len(cl) <= 120:
                        doc_title = cl
                        break
            pages_chunks.append({"file": fname, "page": None, "source": fname, "text": raw_txt})

        elif ext in (".csv", ".tsv"):
            try:
                delim = "\t" if ext == ".tsv" else ","
                with fpath.open("r", encoding="utf-8", errors="replace", newline="") as fh:
                    rows = list(csv.reader(fh, delimiter=delim))
                if len(rows) >= 2 and len(rows[0]) >= 2:
                    trim = [[c.strip() for c in r[:5]] for r in rows[:6]]
                    usable_tables.append(
                        {
                            "table": trim,
                            "caption": f"Data Summary · {fname}",
                            "source": fname,
                        }
                    )
            except Exception:
                pass

        elif ext in (".png", ".jpg", ".jpeg"):
            px = ex.get("pixels") or [0, 0]
            if len(px) == 2 and px[0] >= 120 and px[1] >= 120:
                usable_images.append(
                    {
                        "file": str(fpath),
                        "area": int(px[0]) * int(px[1]),
                        "pixels": px,
                        "source": fname,
                        "caption": f"Source figure · {fname}",
                    }
                )

        elif ext in (".md", ".txt"):
            raw_txt = fpath.read_text(encoding="utf-8", errors="replace")
            if doc_title is None:
                for ln in raw_txt.splitlines():
                    cl = ln.strip("# ").strip()
                    if 6 <= len(cl) <= 120:
                        doc_title = cl
                        break
            pages_chunks.append({"file": fname, "page": None, "source": fname, "text": raw_txt})

    if not pages_chunks:
        pages_chunks.append(
            {
                "file": "input",
                "page": None,
                "source": "input materials",
                "text": json.dumps(case_meta.get("case_data") or {}, ensure_ascii=False),
            }
        )

    # Exclude backmatter pages (References / Acknowledgments / Appendix) from main slide sampling when main body pages exist
    main_body_chunks: List[Dict[str, Any]] = []
    seen_backmatter = False
    for ch in pages_chunks:
        pno = ch.get("page")
        if pno is not None and pno > 1 and BACKMATTER_PAGE_RE.search(ch.get("text", "")):
            seen_backmatter = True
        if not seen_backmatter:
            main_body_chunks.append(ch)
    if len(main_body_chunks) >= 2:
        pages_chunks = main_body_chunks

    usable_images.sort(key=lambda x: x["area"], reverse=True)
    cover_lay, content_lay = _pick_template_layouts(probe_data, case_meta.get("template_path"))

    n_slides = case_meta.get("target_count") or min(6, max(4, len(pages_chunks) + 1))
    n_slides = max(2, min(15, n_slides))
    total_sec = case_meta.get("target_seconds") or 300
    per_slide_sec = max(15, total_sec // n_slides)

    role_blueprint = ["cover", "motivation", "method", "result", "comparison", "limitation", "conclusion"]
    is_zh = case_meta["language"].lower().startswith("zh")
    role_titles_zh = {
        "cover": doc_title or "学术研究汇报",
        "motivation": "研究背景与核心问题",
        "method": "方法框架与关键设计",
        "result": "核心实验结果与定量发现",
        "comparison": "对比分析与关键数据汇总",
        "limitation": "适用边界与局限讨论",
        "conclusion": "主要结论与后续工作",
    }
    role_titles_en = {
        "cover": doc_title or "Academic Research Presentation",
        "motivation": "Background & Research Motivation",
        "method": "Methodology & Key Design",
        "result": "Main Experimental Results",
        "comparison": "Comparative Analysis & Data Summary",
        "limitation": "Scope, Conditions & Limitations",
        "conclusion": "Conclusions & Outlook",
    }
    role_titles = role_titles_zh if is_zh else role_titles_en

    slides: List[Dict[str, Any]] = []
    ledger_sources: List[Dict[str, Any]] = []
    img_cursor = 0
    tbl_cursor = 0
    used_bullet_keys: Set[str] = set()

    for idx in range(n_slides):
        if idx == 0:
            role = "cover"
        elif idx == n_slides - 1:
            role = "conclusion"
        else:
            role = role_blueprint[min(idx, len(role_blueprint) - 2)]

        chunk_idx = min(len(pages_chunks) - 1, int(idx * len(pages_chunks) / max(1, n_slides)))
        chunk = pages_chunks[chunk_idx]
        raw_bullets = _extract_clean_bullets(chunk["text"], max_bullets=5 if role != "cover" else 2)
        # Prefer fresh non-duplicated sentences across slides
        fresh_bullets = [b for b in raw_bullets if re.sub(r"\W+", "", b.lower())[:40] not in used_bullet_keys]
        bullets = fresh_bullets or raw_bullets
        if not bullets:
            # Fallback from neighboring chunk if current page was purely a figure/chart page
            for alt_idx in range(len(pages_chunks)):
                alt_b = _extract_clean_bullets(pages_chunks[alt_idx]["text"], max_bullets=3)
                if alt_b:
                    chunk = pages_chunks[alt_idx]
                    bullets = alt_b
                    break
        if not bullets:
            bullets = ["Source evidence extracted; refine into concise academic claims before final build."]

        for b in bullets[:4]:
            used_bullet_keys.add(re.sub(r"\W+", "", b.lower())[:40])

        slide_visuals: List[Dict[str, Any]] = []
        slide_sources: List[str] = [chunk["source"]]

        if role in ("method", "result", "comparison"):
            if role == "comparison" and tbl_cursor < len(usable_tables):
                trec = usable_tables[tbl_cursor]
                tbl_cursor += 1
                slide_visuals.append(
                    {
                        "policy": "native_table",
                        "table": trec["table"],
                        "caption": trec["caption"],
                        "source": trec["source"],
                    }
                )
                if trec["source"] not in slide_sources:
                    slide_sources.append(trec["source"])
            elif img_cursor < len(usable_images):
                irec = usable_images[img_cursor]
                img_cursor += 1
                slide_visuals.append(
                    {
                        "policy": "cite_original",
                        "file": irec["file"],
                        "caption": irec["caption"],
                        "source": irec["source"],
                    }
                )
                if irec["source"] not in slide_sources:
                    slide_sources.append(irec["source"])
            elif tbl_cursor < len(usable_tables):
                trec = usable_tables[tbl_cursor]
                tbl_cursor += 1
                slide_visuals.append(
                    {
                        "policy": "native_table",
                        "table": trec["table"],
                        "caption": trec["caption"],
                        "source": trec["source"],
                    }
                )
                if trec["source"] not in slide_sources:
                    slide_sources.append(trec["source"])

        # Keep title, claim, and body strictly distinct (zero claim == body[0] duplication!)
        s_title = role_titles.get(role, f"Section {idx + 1}")
        if role == "cover":
            s_claim = f"受众：{case_meta['audience']} · {n_slides} 页 / {total_sec} 秒" if is_zh else f"Audience: {case_meta['audience']} · {n_slides} slides / {total_sec}s"
            s_body = bullets[:1]
        elif len(bullets) >= 2:
            s_claim = bullets[0]
            s_body = bullets[1:4]
        else:
            s_claim = f"核心依据（{chunk['source']}）" if is_zh else f"Key evidence grounded in {chunk['source']}"
            s_body = bullets[:1]

        # Final guard: ensure no body item duplicates title or claim
        norm_title = re.sub(r"\W+", "", s_title.lower())
        norm_claim = re.sub(r"\W+", "", s_claim.lower())
        dedup_body: List[str] = []
        for b in s_body:
            nb = re.sub(r"\W+", "", b.lower())
            if nb and nb != norm_title and nb != norm_claim:
                dedup_body.append(b)
        if not dedup_body:
            dedup_body = [f"详见原始来源：{', '.join(slide_sources)}。" if is_zh else f"Grounded in primary source: {', '.join(slide_sources)}."]

        slide_obj: Dict[str, Any] = {
            "role": role,
            "title": s_title,
            "claim": s_claim,
            "body": dedup_body,
            "seconds": per_slide_sec,
            "sources": slide_sources,
            "notes": f"Slide {idx + 1} ({per_slide_sec}s): Explain verified points from {', '.join(slide_sources)}.",
        }
        if role == "cover" and cover_lay:
            slide_obj["layout"] = cover_lay
        elif role != "cover" and content_lay:
            slide_obj["layout"] = content_lay
        if slide_visuals:
            slide_obj["visuals"] = slide_visuals

        slides.append(slide_obj)
        ledger_sources.append(
            {
                "id": f"S{idx + 1}",
                "file": chunk["file"],
                "page": chunk["page"],
                "section": role,
                "quote": bullets[0],
                "values": [],
                "units": "",
                "conditions": "Auto-drafted from extracted text; refine before final delivery.",
            }
        )

    plan_draft: Dict[str, Any] = {
        "_auto_draft_unrefined": True,
        "_draft_notice": (
            "Auto-drafted scaffold from extracted sources. Read /input/material.json, "
            "/input/artifacts/slide-workorder.json, task.md, and sources/ to synthesize concise "
            "academic claims, attach exact figure crops/tables, remove '_auto_draft_unrefined', "
            "then run auto-build --plan."
        ),
        "case_id": case_meta["case_id"],
        "materials": materials_list,
        "audience": case_meta["audience"],
        "language": case_meta["language"],
        "count": len(slides),
        "seconds": sum(int(s["seconds"]) for s in slides),
        "slides": slides,
    }
    if case_meta.get("template_path"):
        plan_draft["template"] = case_meta["template_path"]
    if case_meta.get("starting_path"):
        plan_draft["starting"] = case_meta["starting_path"]

    ledger_draft: Dict[str, Any] = {
        "case_id": case_meta["case_id"],
        "generated_at_utc": _utc_now(),
        "sources": ledger_sources,
        "figures": [
            {
                "label": f"Asset {i + 1}",
                "source": v["source"],
                "policy": "cite_original",
                "asset_path": v["file"],
            }
            for i, v in enumerate(usable_images[:8])
        ],
        "derived_calculations": [],
        "locked_terms": list(case_meta.get("locked_terms") or []),
        "locked_symbols": list(case_meta.get("locked_symbols") or []),
    }

    (work_root / "plan.draft.json").write_text(json.dumps(plan_draft, ensure_ascii=False, indent=2), encoding="utf-8")
    (work_root / "evidence_ledger.draft.json").write_text(json.dumps(ledger_draft, ensure_ascii=False, indent=2), encoding="utf-8")
    return (plan_draft, ledger_draft)


def apply_plan_patch(
    base_plan_path: str | Path,
    patch_path: str | Path,
    out_plan_path: Optional[str | Path] = None,
    ledger_path: Optional[str | Path] = None,
    out_ledger_path: Optional[str | Path] = None,
) -> Dict[str, Any]:
    """Losslessly merge a compact (<1.5 KB) plan_patch.json onto plan.draft.json.

    Prevents 16K token truncation by letting an agent override only slide titles,
    claims/subtitles, bullets/body, notes, optional visuals/sources, and evidence_ledger
    entries while preserving template bindings, figure attachments, page anchors, and timing.
    Automatically clears '_auto_draft_unrefined'.
    """
    base_p = Path(base_plan_path).resolve()
    patch_p = Path(patch_path).resolve()
    base_plan = copy.deepcopy(json.loads(base_p.read_text(encoding="utf-8")))
    patch_data = json.loads(patch_p.read_text(encoding="utf-8"))
    if not isinstance(base_plan, dict) or not isinstance(patch_data, dict):
        raise ValueError("Both base plan and plan_patch must be JSON objects.")

    # 1) Top-level metadata overrides
    for top_k in ("case_id", "template", "starting", "audience", "language", "count", "seconds", "omissions", "materials"):
        if top_k in patch_data and patch_data[top_k] is not None:
            base_plan[top_k] = patch_data[top_k]
    if isinstance(patch_data.get("style"), dict):
        merged_style = dict(base_plan.get("style") or {})
        merged_style.update(patch_data["style"])
        base_plan["style"] = merged_style

    # 2) Per-slide lossless overrides (supports list of {index/slide_number/slide/page, ...} OR dict {"1": {...}})
    slides: List[Dict[str, Any]] = list(base_plan.get("slides") or [])
    raw_slide_patches = patch_data.get("slides")
    normalized_patches: List[Tuple[int, Dict[str, Any]]] = []
    if isinstance(raw_slide_patches, list):
        for item in raw_slide_patches:
            if not isinstance(item, dict):
                continue
            s_idx = item.get("index") or item.get("slide_number") or item.get("slide") or item.get("page")
            if isinstance(s_idx, int) and s_idx >= 1:
                normalized_patches.append((s_idx, item))
    elif isinstance(raw_slide_patches, dict):
        for k_str, item in raw_slide_patches.items():
            if isinstance(item, dict):
                try:
                    s_idx = int(k_str)
                    if s_idx >= 1:
                        normalized_patches.append((s_idx, item))
                except ValueError:
                    pass

    patched_indices: List[int] = []
    for s_idx, sp in normalized_patches:
        if s_idx > len(slides):
            continue
        target = slides[s_idx - 1]
        if "title" in sp and sp["title"] is not None:
            target["title"] = str(sp["title"])
        if "claim" in sp and sp["claim"] is not None:
            target["claim"] = str(sp["claim"])
        elif "subtitle" in sp and sp["subtitle"] is not None:
            target["claim"] = str(sp["subtitle"])
        if "body" in sp and isinstance(sp["body"], list):
            target["body"] = [str(x) for x in sp["body"]]
        elif "bullets" in sp and isinstance(sp["bullets"], list):
            target["body"] = [str(x) for x in sp["bullets"]]
        if "notes" in sp and sp["notes"] is not None:
            target["notes"] = str(sp["notes"])
        elif "speaker_notes" in sp and sp["speaker_notes"] is not None:
            target["notes"] = str(sp["speaker_notes"])
        for opt_k in ("role", "layout", "seconds", "uncertainty", "changes", "from", "boxes", "cols"):
            if opt_k in sp and sp[opt_k] is not None:
                target[opt_k] = sp[opt_k]
        # Preserve existing visuals unless explicitly replaced or appended
        if "visuals" in sp and isinstance(sp["visuals"], list):
            target["visuals"] = sp["visuals"]
        if "append_visuals" in sp and isinstance(sp["append_visuals"], list):
            target.setdefault("visuals", [])
            target["visuals"].extend(sp["append_visuals"])
        # Preserve existing sources unless explicitly replaced or appended
        if "sources" in sp and isinstance(sp["sources"], list):
            target["sources"] = [str(x) for x in sp["sources"]]
        if "append_sources" in sp and isinstance(sp["append_sources"], list):
            cur_s = list(target.get("sources") or [])
            for extra in sp["append_sources"]:
                es = str(extra).strip()
                if es and es not in cur_s:
                    cur_s.append(es)
            target["sources"] = cur_s
        patched_indices.append(s_idx)

    # Optional structural additions / removals
    if isinstance(patch_data.get("remove_slides"), list):
        rm_set = {int(x) for x in patch_data["remove_slides"] if isinstance(x, int)}
        slides = [sl for i, sl in enumerate(slides, start=1) if i not in rm_set]
    if isinstance(patch_data.get("add_slides"), list):
        for new_sl in patch_data["add_slides"]:
            if isinstance(new_sl, dict):
                sl_copy = copy.deepcopy(new_sl)
                if "bullets" in sl_copy and "body" not in sl_copy:
                    sl_copy["body"] = sl_copy.pop("bullets")
                if "subtitle" in sl_copy and "claim" not in sl_copy:
                    sl_copy["claim"] = sl_copy.pop("subtitle")
                slides.append(sl_copy)

    base_plan["slides"] = slides
    base_plan["count"] = len(slides)
    base_plan["seconds"] = sum(int(s.get("seconds") or 0) for s in slides)
    # Mark plan as refined (clears unrefined auto-draft marker)
    base_plan.pop("_auto_draft_unrefined", None)
    base_plan.pop("_draft_notice", None)
    base_plan["_patched_from"] = patch_p.name

    dest_plan = Path(out_plan_path).resolve() if out_plan_path else (base_p.parent / "plan.refined.json")
    dest_plan.parent.mkdir(parents=True, exist_ok=True)
    dest_plan.write_text(json.dumps(base_plan, ensure_ascii=False, indent=2), encoding="utf-8")

    # 3) Optional evidence_ledger lossless merge
    ledger_patch = patch_data.get("evidence_ledger") if isinstance(patch_data.get("evidence_ledger"), dict) else {}
    has_ledger_updates = bool(
        ledger_patch
        or patch_data.get("derived_calculations")
        or patch_data.get("locked_terms")
        or patch_data.get("locked_symbols")
    )
    merged_ledger_path: Optional[Path] = None
    if has_ledger_updates:
        src_ledger: Optional[Path] = Path(ledger_path).resolve() if ledger_path else None
        if src_ledger is None:
            for cand in (base_p.parent / "evidence_ledger.json", base_p.parent / "evidence_ledger.draft.json"):
                if cand.exists():
                    src_ledger = cand
                    break
        cur_ledger: Dict[str, Any] = (
            json.loads(src_ledger.read_text(encoding="utf-8"))
            if (src_ledger and src_ledger.exists())
            else {
                "case_id": base_plan.get("case_id", ""),
                "sources": [],
                "figures": [],
                "derived_calculations": [],
                "locked_terms": [],
                "locked_symbols": [],
            }
        )
        for lk in ("sources", "figures", "derived_calculations"):
            add_items = list(ledger_patch.get(lk) or []) + (list(patch_data.get(lk) or []) if lk == "derived_calculations" else [])
            if add_items:
                cur_ledger.setdefault(lk, [])
                cur_ledger[lk].extend(add_items)
        for tk in ("locked_terms", "locked_symbols"):
            add_toks = list(ledger_patch.get(tk) or []) + list(patch_data.get(tk) or [])
            if add_toks:
                cur_list = list(cur_ledger.get(tk) or [])
                for tok in add_toks:
                    ts = str(tok).strip()
                    if ts and ts not in cur_list:
                        cur_list.append(ts)
                cur_ledger[tk] = cur_list
        merged_ledger_path = Path(out_ledger_path).resolve() if out_ledger_path else (dest_plan.parent / "evidence_ledger.json")
        merged_ledger_path.parent.mkdir(parents=True, exist_ok=True)
        merged_ledger_path.write_text(json.dumps(cur_ledger, ensure_ascii=False, indent=2), encoding="utf-8")

    return {
        "status": "patched",
        "base_plan": str(base_p),
        "patch_file": str(patch_p),
        "patch_size_bytes": patch_p.stat().st_size,
        "out_plan": str(dest_plan),
        "out_ledger": str(merged_ledger_path) if merged_ledger_path else None,
        "slide_count": len(slides),
        "patched_slide_indices": sorted(set(patched_indices)),
        "auto_draft_unrefined_cleared": True,
    }


def generate_fix_hints(
    audit_report: Dict[str, Any],
    diff_report: Optional[Dict[str, Any]] = None,
    rollback_target: Optional[str] = None,
    work_root: Optional[Path] = None,
    next_rev: Optional[str] = None,
) -> List[Dict[str, Any]]:
    """Translate audit errors and high-signal warnings into concrete, actionable remediation steps."""
    code_guidance = {
        "unverified_critical_metrics": "Verify each flagged percentage, p-value, or scientific notation against extracted source text, or record its verified Python derivation in evidence_ledger.json (derived_calculations).",
        "metric_not_on_cited_page": "Check whether the metric was misquoted or update slide sources[] to the true physical page (=== PAGE N ===) where the metric appears.",
        "terminology_violation": "Restore every locked term/symbol in the target slide(s) and remove unintended replace_text mutations.",
        "unbacked_figure_or_table_ref": "Attach the referenced figure/table via visuals[] (cite_original / native_table / redraw_from_data), cite its exact source in slide sources[], or remove the unsupported reference.",
        "unverified_numeric_tokens": "Confirm flagged numbers against extracted source files or add exact derivation in evidence_ledger.json.",
        "low_table_contrast": "Rebuild the table via deck_builder/deck_editor adaptive WCAG palette (>=4.5:1) or adjust cell background/text contrast.",
        "low_text_contrast": "Adjust text or container fill hex so body text meets WCAG >=4.5:1 (titles >=3.0:1).",
        "blank_rendered_page": "Inspect slide XML, fonts, and template background: the rendered PNG preview appears blank/monochrome.",
        "edge_clipping_risk": "Inspect preview PNG edge(s) and shorten overflowing lines or shrink visual bounding boxes away from slide borders.",
        "caption_overflow": "Shorten the figure/table caption or increase caption_h so multiline caption text stays inside its box.",
        "body_text_overflow": "Compress bullet text to <=5 concise points or move elaboration into speaker notes.",
        "element_overlap": "Adjust visual/body bounding boxes or switch to a two-column layout to eliminate overlap.",
        "element_out_of_bounds": "Keep all text/visual boxes strictly inside the template canvas dimensions.",
        "unsupported_visual_format": "Convert vector PDF/SVG/EPS figures to 300 DPI PNG (via crop or pymupdf/pdftoppm) before embedding.",
        "master_modified": "Rollback and re-apply localized edit so slideMaster/slideLayout/theme parts remain byte-identical.",
        "untouched_slide_modified": "Rollback and restrict patch operations strictly to intended slide indices.",
        "contract_violation": "Align result.json case_id, required fields, allowed_top_level_keys, status_enum, field types, and existing deliverable paths with case.json output_contract.",
    }
    actionable_warning_codes = {
        "unbacked_figure_or_table_ref",
        "unverified_numeric_tokens",
        "edge_clipping_risk",
        "caption_overflow",
        "body_text_overflow",
        "element_overlap",
        "element_out_of_bounds",
        "low_text_contrast",
    }

    hints: List[Dict[str, Any]] = []
    for err in audit_report.get("errors", []):
        code = str(err.get("code", "error"))
        hints.append(
            {
                "severity": "error",
                "scope": err.get("scope", "global"),
                "code": code,
                "detail": err.get("detail", ""),
                "action": code_guidance.get(code, "Resolve the blocking audit error in a new revision before promoting."),
            }
        )
    for warn in audit_report.get("warnings", []):
        code = str(warn.get("code", "warning"))
        if code in actionable_warning_codes:
            hints.append(
                {
                    "severity": "warning",
                    "scope": warn.get("scope", "global"),
                    "code": code,
                    "detail": warn.get("detail", ""),
                    "action": code_guidance.get(code, "Review and address warning if relevant."),
                }
            )

    if rollback_target and work_root and next_rev and audit_report.get("error_count", 0) > 0:
        hints.append(
            {
                "severity": "recovery",
                "scope": "version_control",
                "code": "one_click_rollback",
                "detail": f"Safe baseline '{rollback_target}' is available for non-destructive restoration.",
                "action": f'python -B scripts/ppt_studio.py rollback --work-root "{work_root}" --to {rollback_target} --as-rev {next_rev} --reason "Revert failed audit revision"',
            }
        )
    return hints


def build_contract_compliant_result(
    out_dir: Path,
    rev_id: str,
    rev_dir: Path,
    promoted_info: Dict[str, Any],
    audit_report: Dict[str, Any],
    case_meta: Dict[str, Any],
    work_root: Path,
    diff_report: Optional[Dict[str, Any]] = None,
) -> Path:
    """Write out_dir/result.json strictly satisfying list, flat-dict, or JSON-Schema output_contract.

    Populates all official Wenyon root fields (case_id, status, editable_source, export_artifact,
    content_map, compliance_checks, exceptions) alongside plan/claim-source/time/change records.
    Never downgrades deliverable status to 'partial' solely because LibreOffice is unavailable.
    """
    raw_oc = case_meta.get("output_contract")
    oc: Dict[str, Any] = raw_oc if isinstance(raw_oc, dict) else {}
    oc_list: Optional[List[str]] = [str(k) for k in raw_oc if isinstance(k, str)] if isinstance(raw_oc, list) else None

    ev_path = rev_dir / "evidence_map.json"
    ev_data = json.loads(ev_path.read_text(encoding="utf-8")) if ev_path.exists() else {}
    ren_path = rev_dir / "render_report.json"
    ren_data = json.loads(ren_path.read_text(encoding="utf-8")) if ren_path.exists() else {}
    vpath = work_root / "versions.json"
    v_data = json.loads(vpath.read_text(encoding="utf-8")) if vpath.exists() else {"revisions": []}

    # Choose honest status matching output_contract enum (never penalize missing LibreOffice)
    status_enum: Optional[List[str]] = None
    if isinstance(oc.get("status_enum"), list):
        status_enum = [str(x) for x in oc["status_enum"]]
    elif isinstance(oc.get("allowed_statuses"), list):
        status_enum = [str(x) for x in oc["allowed_statuses"]]
    elif isinstance(oc.get("properties"), dict) and isinstance(oc["properties"].get("status"), dict) and isinstance(oc["properties"]["status"].get("enum"), list):
        status_enum = [str(x) for x in oc["properties"]["status"]["enum"]]
    elif isinstance(oc.get("status"), dict) and isinstance(oc["status"].get("enum"), list):
        status_enum = [str(x) for x in oc["status"]["enum"]]

    is_failed = audit_report.get("error_count", 0) > 0
    if status_enum:
        if is_failed:
            chosen_status = next((s for s in ("failed", "error", "fail") if s in status_enum), status_enum[-1])
        else:
            chosen_status = next((s for s in ("completed", "ok", "pass", "done", "success") if s in status_enum), status_enum[0])
    else:
        chosen_status = "failed" if is_failed else "completed"

    # Build verified existing deliverables dict
    files_map = promoted_info.get("files") or {}
    deliverables: Dict[str, Any] = {}
    for k, v in files_map.items():
        if isinstance(v, list):
            existing_list = [str(x) for x in v if Path(str(x)).exists()]
            if existing_list:
                deliverables[k] = existing_list
        elif isinstance(v, str) and Path(v).exists():
            deliverables[k] = v

    # Aggregate slide evidence, content_map, time allocation, and sources
    content_map: List[Dict[str, Any]] = []
    time_allocation: List[Dict[str, Any]] = []
    all_sources: List[str] = []
    seen_src: Set[str] = set()
    total_alloc_sec = 0.0
    for s in ev_data.get("slides", []):
        srcs = [str(x) for x in (s.get("sources") or []) if str(x).strip()]
        for sr in srcs:
            if sr not in seen_src:
                seen_src.add(sr)
                all_sources.append(sr)
        sec_val = float(s.get("seconds") or 0.0)
        total_alloc_sec += sec_val
        content_map.append(
            {
                "index": s.get("index"),
                "role": s.get("role", "content"),
                "layout": s.get("layout_name") or s.get("layout_path", ""),
                "title": s.get("title", ""),
                "claim": s.get("claim", ""),
                "sources": srcs,
                "visuals": [
                    {
                        "policy": v.get("policy", ""),
                        "caption": v.get("caption", ""),
                        "source": v.get("source", ""),
                    }
                    for v in (s.get("visuals") or [])
                ],
                "seconds": sec_val,
                "changes": s.get("changes", ""),
                "from_slides": s.get("from_slides", []),
            }
        )
        time_allocation.append({"slide": s.get("index"), "title": s.get("title", ""), "seconds": sec_val})

    # Render status, export_artifact, and honest uncertainties/exceptions
    v_audit = audit_report.get("visual_render_audit") or ren_data.get("visual_render_audit") or {}
    render_status = ren_data.get("status") or ("renderer_unavailable" if v_audit.get("status") == "renderer_unavailable" else "not_run")
    if render_status == "unavailable":
        render_status = "renderer_unavailable"

    deck_path_str = str(deliverables.get("deck") or (rev_dir / "deck.pptx"))
    pdf_path_str = str(deliverables.get("pdf")) if deliverables.get("pdf") else None
    previews_list = list(deliverables.get("previews") or []) if isinstance(deliverables.get("previews"), list) else []

    if pdf_path_str and Path(pdf_path_str).exists():
        export_artifact: Dict[str, Any] = {
            "pdf_path": pdf_path_str,
            "pdf_sha256": ren_data.get("pdf_sha256") or sha256_file(pdf_path_str),
            "pdf_pages": ren_data.get("pdf_pages") or audit_report.get("slide_count", len(content_map)),
            "preview_pngs": previews_list,
            "render_status": render_status,
        }
    else:
        export_artifact = {
            "pdf_path": None,
            "preview_pngs": previews_list,
            "render_status": render_status,
            "reason": (
                v_audit.get("reason")
                or "Office renderer (libreoffice/soffice) unavailable in runtime; native editable PPTX passed structural and factual audits."
            ),
        }

    uncertainties: List[str] = []
    if render_status == "renderer_unavailable":
        uncertainties.append("Office renderer (libreoffice/soffice) unavailable in runtime; PDF/PNG export skipped while PPTX structural/content/fact audits completed.")
    for w in audit_report.get("warnings", []):
        code = str(w.get("code", ""))
        if code not in ("render_unavailable", "render_not_run"):
            uncertainties.append(f"[{code}] {w.get('detail', '')}")

    # Real exceptions list ([] when clean!)
    exceptions_list: List[Dict[str, Any]] = []
    for err in audit_report.get("errors", []):
        exceptions_list.append(
            {
                "scope": err.get("scope", "global"),
                "code": err.get("code", "error"),
                "detail": err.get("detail", ""),
            }
        )

    change_records: List[Dict[str, Any]] = list(v_data.get("revisions") or [])
    if diff_report:
        change_records.append(
            {
                "rev_id": rev_id,
                "mode": "edit",
                "summary": diff_report.get("summary", ""),
                "masters_layouts_themes_preserved": diff_report.get("masters_layouts_themes_preserved"),
                "untouched_slides_preserved": diff_report.get("untouched_slides_preserved"),
                "modified_slides": diff_report.get("actually_modified_slide_paths", []),
            }
        )

    # Explicit 3-way official exception taxonomy: missing_materials, cannot_determine, execution_failures
    exception_breakdown = audit_report.get("exception_breakdown")
    if not isinstance(exception_breakdown, dict):
        exception_breakdown = classify_exception_taxonomy(
            errors=audit_report.get("errors", []),
            warnings=audit_report.get("warnings", []),
            ev_data=ev_data,
            render_data=ren_data,
            visual_render_audit=v_audit,
            sources_dir=(work_root / "sources") if (work_root / "sources").exists() else None,
        )

    compliance_checks: Dict[str, Any] = {
        "template_inheritance": {
            "template_mode": ev_data.get("template_mode") or ("surgical_edit" if diff_report else "template_bound"),
            "template_path": case_meta.get("template_path"),
            "masters_layouts_themes_preserved": diff_report.get("masters_layouts_themes_preserved", True) if diff_report else True,
            "untouched_slides_preserved": diff_report.get("untouched_slides_preserved", True) if diff_report else True,
        },
        "slide_count_and_time": {
            "actual_slides": audit_report.get("slide_count", len(content_map)),
            "target_slides": case_meta.get("target_count"),
            "allocated_seconds": total_alloc_sec,
            "target_seconds": case_meta.get("target_seconds"),
        },
        "factual_and_evidence_audit": {
            "status": audit_report.get("status"),
            "error_count": audit_report.get("error_count", 0),
            "warning_count": audit_report.get("warning_count", 0),
            "unverified_critical_count": sum(len(s.get("unverified_critical_metrics") or []) for s in audit_report.get("slides", [])),
            "unbacked_ref_count": sum(len(s.get("unbacked_refs") or []) for s in audit_report.get("slides", [])),
        },
        "visual_render_audit": {
            "status": v_audit.get("status", "renderer_unavailable"),
            "pages_checked": v_audit.get("pages_checked", 0),
            "blank_pages": v_audit.get("blank_pages", []),
            "edge_clipping_pages": v_audit.get("edge_clipping_pages", []),
        },
        "exception_breakdown": exception_breakdown,
        "output_contract_compliant": not is_failed,
    }

    base_result: Dict[str, Any] = {
        "case_id": case_meta["case_id"],
        "status": chosen_status,
        "editable_source": deck_path_str,
        "export_artifact": export_artifact,
        "content_map": content_map,
        "compliance_checks": compliance_checks,
        "exceptions": exceptions_list,
        "exception_breakdown": exception_breakdown,
        "missing_materials": exception_breakdown.get("missing_materials", []),
        "cannot_determine": exception_breakdown.get("cannot_determine", []),
        "execution_failures": exception_breakdown.get("execution_failures", []),
        "deliverable_rev": rev_id,
        "deck_path": deck_path_str,
        "deliverables": deliverables,
        "slide_count": audit_report.get("slide_count", len(content_map)),
        "summary": (
            f"Promoted {rev_id} ({audit_report.get('slide_count', len(content_map))} slides, "
            f"audit errors={audit_report.get('error_count', 0)}, render_status={render_status})."
        ),
        "evidence_map": content_map,
        "sources": all_sources or [f"rev:{rev_id}"],
        "time_allocation": time_allocation,
        "change_records": change_records,
        "render_status": render_status,
        "visual_render_audit": compliance_checks["visual_render_audit"],
        "uncertainty": uncertainties,
    }
    if pdf_path_str:
        base_result["pdf_path"] = pdf_path_str

    # Contract-aware field synthesis & strict top-level key filtering
    meta_contract_keys = {
        "required_fields", "required", "required_keys", "allowed_top_level_keys",
        "additionalProperties", "properties", "status_enum", "allowed_statuses",
        "description", "format", "notes", "expected_files", "deliverable_paths",
        "output_filename", "schema_version", "type", "title",
    }
    req_fields: List[str] = []
    if oc_list is not None:
        req_fields = list(oc_list)
    elif isinstance(oc.get("required_fields"), list):
        req_fields = [str(k) for k in oc["required_fields"]]
    elif isinstance(oc.get("required"), list):
        req_fields = [str(k) for k in oc["required"]]
    elif isinstance(oc.get("required_keys"), list):
        req_fields = [str(k) for k in oc["required_keys"]]
    elif oc:
        req_fields = [k for k in oc.keys() if k not in meta_contract_keys]

    type_specs: Dict[str, str] = {}
    if isinstance(oc.get("properties"), dict):
        for pk, pv in oc["properties"].items():
            if isinstance(pv, dict) and isinstance(pv.get("type"), str):
                type_specs[pk] = pv["type"].lower()
    for fk, fv in oc.items():
        if fk not in meta_contract_keys and isinstance(fv, str):
            type_specs[fk] = fv.lower()

    empty_list_ok_keys = {
        "exceptions", "warnings", "uncertainty", "uncertainties", "omissions",
        "errors", "issues", "missing_materials", "cannot_determine", "execution_failures",
    }

    for rk in req_fields:
        if rk in meta_contract_keys:
            continue
        if rk in base_result:
            val = base_result[rk]
            if val not in (None, "") and not (isinstance(val, list) and len(val) == 0 and rk.lower() not in empty_list_ok_keys):
                continue
        exp_t = type_specs.get(rk, "")
        rk_l = rk.lower()
        if rk_l in ("pptx_path", "output_pptx", "presentation_path", "deck_file", "output_file", "editable_source"):
            base_result[rk] = deck_path_str
        elif rk_l in ("export_artifact", "pdf_export", "exported_pdf"):
            base_result[rk] = export_artifact
        elif rk_l in ("content_map", "plan", "slide_plan", "claim_source_map", "slides", "slide_summaries", "pages"):
            base_result[rk] = content_map
        elif rk_l in ("compliance_checks", "audit", "audit_summary", "qa", "quality_checks", "validation_checks"):
            base_result[rk] = compliance_checks
        elif rk_l in ("exceptions", "errors"):
            base_result[rk] = exceptions_list
        elif rk_l in ("time_allocation", "timing", "pacing"):
            base_result[rk] = time_allocation
        elif rk_l in ("template_inheritance", "template_fidelity"):
            base_result[rk] = compliance_checks["template_inheritance"]
        elif rk_l in ("notes", "speaker_notes"):
            base_result[rk] = str(deliverables.get("speaker_notes.md") or base_result["summary"])
        elif rk_l in ("warnings", "issues", "omissions"):
            base_result[rk] = uncertainties
        elif exp_t in ("list", "array"):
            base_result[rk] = [base_result["summary"]]
        elif exp_t in ("dict", "object"):
            base_result[rk] = {"rev_id": rev_id, "deck": deck_path_str}
        elif exp_t in ("bool", "boolean"):
            base_result[rk] = not is_failed
        elif exp_t in ("int", "integer"):
            base_result[rk] = int(audit_report.get("slide_count", 0))
        elif exp_t in ("number", "float"):
            base_result[rk] = float(audit_report.get("slide_count", 0))
        else:
            base_result[rk] = base_result["summary"]

    # Coerce types if contract explicitly expects specific JSON types for shared keys
    for fk, exp_t in type_specs.items():
        if fk not in base_result:
            continue
        val = base_result[fk]
        if exp_t in ("dict", "object") and fk == "editable_source" and isinstance(val, str):
            base_result[fk] = {
                "path": deck_path_str,
                "sha256": promoted_info.get("deck_sha256") or sha256_file(deck_path_str),
                "slide_count": audit_report.get("slide_count", len(content_map)),
                "format": "pptx",
            }
        elif exp_t in ("list", "array") and isinstance(val, dict):
            flat: List[str] = []
            for dv in val.values():
                if isinstance(dv, list):
                    flat.extend(str(x) for x in dv)
                else:
                    flat.append(str(dv))
            base_result[fk] = flat
        elif exp_t in ("string", "str") and not isinstance(val, str):
            if fk == "export_artifact" and isinstance(val, dict):
                base_result[fk] = str(val.get("pdf_path") or val.get("render_status") or "renderer_unavailable")
            else:
                base_result[fk] = json.dumps(val, ensure_ascii=False)

    # Enforce allowed_top_level_keys / additionalProperties: false strictly
    allowed_top: Optional[Set[str]] = None
    if isinstance(oc.get("allowed_top_level_keys"), list):
        allowed_top = {str(k) for k in oc["allowed_top_level_keys"]}
    elif oc.get("additionalProperties") is False:
        if isinstance(oc.get("properties"), dict):
            allowed_top = set(oc["properties"].keys())
        else:
            allowed_top = set(req_fields) | {"case_id"}

    if allowed_top is not None:
        final_result = {k: v for k, v in base_result.items() if k in allowed_top}
    else:
        final_result = base_result

    result_path = out_dir / "result.json"
    result_path.write_text(json.dumps(final_result, ensure_ascii=False, indent=2), encoding="utf-8")
    return result_path


def run_auto_build(
    input_paths: Sequence[str | Path],
    work_root: str | Path,
    out_dir: Optional[str | Path] = None,
    plan_path: Optional[str | Path] = None,
    plan_patch_path: Optional[str | Path] = None,
    execute_draft: bool = False,
    sources_dir_arg: Optional[str | Path] = None,
    case_json: Optional[str | Path] = None,
    ledger_json: Optional[str | Path] = None,
    rev_id: Optional[str] = None,
    summary: str = "",
    deck_name: Optional[str] = None,
    pdf_name: Optional[str] = None,
    dpi: int = 180,
    no_promote: bool = False,
    no_result: bool = False,
    skip_render: bool = False,
) -> Tuple[int, Dict[str, Any]]:
    """Compound entry point for greenfield / template-bound deck creation.

    - Without --plan/--plan-patch (and without --execute): runs probe + extract + auto-drafts plan.draft.json & evidence_ledger.draft.json.
    - With --plan <spec.json> and/or --plan-patch <patch.json>: merges compact patch losslessly onto base plan,
      clears '_auto_draft_unrefined', then runs build -> render -> audit -> promote + result.json.
    """
    in_paths = [Path(p).resolve() for p in input_paths]
    work = Path(work_root).resolve()
    work.mkdir(parents=True, exist_ok=True)
    sources_dir = Path(sources_dir_arg).resolve() if sources_dir_arg else (work / "sources")
    probe_path = work / "probe.json"

    probe_target = next((p for p in in_paths if p.is_dir()), in_paths[0].parent if in_paths else Path("."))

    run_discovery = (plan_path is None and plan_patch_path is None) or (not (sources_dir / "source_index.json").exists())
    if run_discovery and any(p.exists() for p in in_paths):
        probe_data = probe_environment(probe_target if probe_target.exists() else None)
        probe_path.write_text(json.dumps(probe_data, ensure_ascii=False, indent=2), encoding="utf-8")
        source_index = extract_sources(in_paths, sources_dir, extract_pdf_images=True)
    else:
        probe_data = json.loads(probe_path.read_text(encoding="utf-8")) if probe_path.exists() else {}
        idx_p = sources_dir / "source_index.json"
        source_index = json.loads(idx_p.read_text(encoding="utf-8")) if idx_p.exists() else {"file_count": 0, "files": []}

    case_path = _find_case_json(in_paths, str(case_json) if case_json else None)
    case_meta = _parse_case_meta(in_paths, case_path, probe_data)

    # Draft mode when neither --plan nor --plan-patch supplied
    draft_plan_path: Optional[Path] = None
    draft_ledger_path: Optional[Path] = None
    if plan_path is None:
        existing_draft = work / "plan.draft.json"
        if plan_patch_path is not None and existing_draft.exists():
            draft_plan_path = existing_draft
            draft_ledger_path = work / "evidence_ledger.draft.json"
        else:
            _draft_plan_from_sources(probe_data, source_index, case_meta, work)
            draft_plan_path = work / "plan.draft.json"
            draft_ledger_path = work / "evidence_ledger.draft.json"
        if not execute_draft and plan_patch_path is None:
            pdf_pages = sum(int(f.get("extracted", {}).get("page_count", 0)) for f in source_index.get("files", []))
            ext_imgs = sum(len(f.get("extracted", {}).get("extracted_images", [])) for f in source_index.get("files", []))
            out_hint = str(Path(out_dir).resolve()) if out_dir else "/app/output"
            rec: Dict[str, Any] = {
                "status": "draft_ready",
                "mode": "auto-build:draft",
                "probe_path": str(probe_path),
                "sources_dir": str(sources_dir),
                "plan_draft_path": str(draft_plan_path),
                "ledger_draft_path": str(draft_ledger_path),
                "detected_case_id": case_meta["case_id"],
                "detected_material_json": case_meta["material_path"],
                "detected_workorders": case_meta["workorder_paths"],
                "detected_requested_mode": case_meta["requested_mode"],
                "detected_template": case_meta["template_path"],
                "detected_starting_deck": case_meta["starting_path"],
                "recommended_route": "quick-edit" if case_meta["is_edit_mode"] else "auto-build",
                "detected_target_slides": case_meta["target_count"],
                "detected_target_seconds": case_meta["target_seconds"],
                "detected_deliverable_pptx": case_meta["deck_name"],
                "detected_deliverable_pdf": case_meta["pdf_name"],
                "detected_locked_terms": case_meta["locked_terms"],
                "extracted_summary": {
                    "file_count": source_index.get("file_count", 0),
                    "pdf_pages": pdf_pages,
                    "pdf_images_extracted": ext_imgs,
                },
                "next_step": "Read material.json, slide-workorder.json, task.md, and sources/, author a compact (<1.5 KB) plan_patch.json refining titles/claims/bullets/notes, then run auto-build --plan-patch.",
                "next_command": f'python -B scripts/ppt_studio.py auto-build --input "{in_paths[0]}" --plan "{draft_plan_path}" --plan-patch "{work / "plan_patch.json"}" --work "{work}" --out "{out_hint}"',
            }
            return (0, rec)

    # Execute mode: optionally apply compact --plan-patch before build -> render -> audit -> promote + result.json
    spec_to_build = Path(plan_path).resolve() if plan_path else draft_plan_path
    assert spec_to_build is not None
    patch_merge_info: Optional[Dict[str, Any]] = None
    if plan_patch_path is not None:
        patch_merge_info = apply_plan_patch(
            base_plan_path=spec_to_build,
            patch_path=plan_patch_path,
            out_plan_path=work / "plan.refined.json",
            ledger_path=ledger_json,
            out_ledger_path=work / "evidence_ledger.json",
        )
        spec_to_build = Path(patch_merge_info["out_plan"])
        if patch_merge_info.get("out_ledger") and ledger_json is None:
            ledger_json = patch_merge_info["out_ledger"]

    synthesis_reminder: Optional[str] = None
    try:
        spec_peek = json.loads(spec_to_build.read_text(encoding="utf-8"))
        if isinstance(spec_peek, dict) and spec_peek.get("_auto_draft_unrefined"):
            synthesis_reminder = SYNTHESIS_REMINDER_MSG
    except Exception:
        pass

    effective_rev = rev_id or _next_rev_id(work)
    rev_dir = work / effective_rev

    build_ev = build_deck(spec_to_build, rev_dir)
    record_revision(work, effective_rev, rev_dir, mode="build", summary=summary or f"auto-build from {spec_to_build.name}")

    render_rep: Optional[Dict[str, Any]] = None
    if not skip_render:
        render_rep = render_revision(rev_dir, deck_name="deck.pptx", dpi=dpi)
        record_revision(work, effective_rev, rev_dir, mode="build", summary=summary or f"auto-build from {spec_to_build.name}")

    eff_ledger: Optional[Path] = Path(ledger_json).resolve() if ledger_json else None
    if eff_ledger is None:
        for cand in (work / "evidence_ledger.json", work / "evidence_ledger.draft.json"):
            if cand.exists():
                eff_ledger = cand
                break

    audit_rep = audit_revision(
        rev_dir,
        case_json=case_path,
        sources_dir=sources_dir if sources_dir.exists() else None,
        ledger_json=eff_ledger,
        deck_name="deck.pptx",
    )
    record_revision(work, effective_rev, rev_dir, mode="build", summary=summary or f"auto-build from {spec_to_build.name}")

    if audit_rep["error_count"] > 0:
        hints = generate_fix_hints(audit_rep)
        out_fail: Dict[str, Any] = {
            "status": "audit_failed",
            "mode": "auto-build:execute",
            "rev_id": effective_rev,
            "rev_dir": str(rev_dir),
            "deck_path": build_ev["deck_path"],
            "deck_sha256": build_ev["deck_sha256"],
            "slide_count": build_ev["slide_count"],
            "render_status": render_rep["status"] if render_rep else "skipped",
            "visual_render_audit": audit_rep.get("visual_render_audit"),
            "error_count": audit_rep["error_count"],
            "warning_count": audit_rep["warning_count"],
            "errors": audit_rep["errors"],
            "warnings": audit_rep["warnings"],
            "fix_hints": hints,
        }
        if synthesis_reminder:
            out_fail["synthesis_reminder"] = synthesis_reminder
        return (1, out_fail)

    promoted_info: Optional[Dict[str, Any]] = None
    result_path: Optional[Path] = None
    final_contract_audit: Optional[Dict[str, Any]] = None

    if out_dir and not no_promote:
        out_p = Path(out_dir).resolve()
        eff_deck_name = deck_name or case_meta["deck_name"]
        eff_pdf_name = pdf_name or case_meta["pdf_name"]
        promoted_info = promote_revision(work, effective_rev, out_p, deck_filename=eff_deck_name, pdf_filename=eff_pdf_name)
        if not no_result:
            result_path = build_contract_compliant_result(
                out_p, effective_rev, rev_dir, promoted_info, audit_rep, case_meta, work
            )
            audit_rep = audit_revision(
                rev_dir,
                case_json=case_path,
                result_json=result_path,
                sources_dir=sources_dir if sources_dir.exists() else None,
                ledger_json=eff_ledger,
                deck_name="deck.pptx",
            )
            final_contract_audit = audit_rep.get("contract_audit")
            shutil.copy2(rev_dir / "audit_report.json", out_p / "audit_report.json")
            record_revision(work, effective_rev, rev_dir, mode="build", summary=summary or f"auto-build from {spec_to_build.name}")
            if (work / "versions.json").exists():
                shutil.copy2(work / "versions.json", out_p / "versions.json")

            if audit_rep["error_count"] > 0:
                return (
                    1,
                    {
                        "status": "contract_failed",
                        "mode": "auto-build:execute",
                        "rev_id": effective_rev,
                        "result_path": str(result_path),
                        "errors": audit_rep["errors"],
                        "contract_audit": final_contract_audit,
                        "fix_hints": generate_fix_hints(audit_rep),
                    },
                )

    out_ok: Dict[str, Any] = {
        "status": "promoted" if promoted_info else "audit_passed",
        "mode": "auto-build:execute",
        "rev_id": effective_rev,
        "rev_dir": str(rev_dir),
        "plan_used": str(spec_to_build),
        "plan_patch_applied": patch_merge_info,
        "deck_path": promoted_info["files"]["deck"] if promoted_info else build_ev["deck_path"],
        "pdf_path": promoted_info["files"].get("pdf") if promoted_info else None,
        "deck_sha256": build_ev["deck_sha256"],
        "slide_count": build_ev["slide_count"],
        "template_mode": build_ev["template_mode"],
        "render_status": render_rep["status"] if render_rep else "skipped",
        "visual_render_audit": audit_rep.get("visual_render_audit"),
        "audit_status": audit_rep["status"],
        "error_count": audit_rep["error_count"],
        "warning_count": audit_rep["warning_count"],
        "promoted": promoted_info,
        "result_path": str(result_path) if result_path else None,
        "contract_audit": final_contract_audit,
        "fix_hints": generate_fix_hints(audit_rep),
    }
    if synthesis_reminder:
        out_ok["synthesis_reminder"] = synthesis_reminder
    return (0, out_ok)


def _ensure_baseline_revision(work: Path, source_pptx: Path) -> Tuple[str, Optional[str]]:
    """Ensure versions.json has a valid parent/baseline revision for one-click rollback."""
    vpath = work / "versions.json"
    src_sha = sha256_file(source_pptx)
    if vpath.exists():
        try:
            ledger = json.loads(vpath.read_text(encoding="utf-8"))
            revs = ledger.get("revisions") or []
            for r in reversed(revs):
                if r.get("deck_sha256") == src_sha and Path(str(r.get("rev_dir", ""))).exists():
                    return (str(r["rev_id"]), str(Path(r["rev_dir"]) / "evidence_map.json"))
        except Exception:
            pass

    base_rev = "rev000_baseline"
    base_dir = work / base_rev
    if not (base_dir / "deck.pptx").exists():
        base_dir.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source_pptx, base_dir / "deck.pptx")
        if (source_pptx.parent / "evidence_map.json").exists():
            shutil.copy2(source_pptx.parent / "evidence_map.json", base_dir / "evidence_map.json")
        record_revision(work, base_rev, base_dir, mode="baseline", summary=f"Immutable baseline snapshot of {source_pptx.name}")
    ev_cand = base_dir / "evidence_map.json"
    return (base_rev, str(ev_cand) if ev_cand.exists() else None)


def _extract_slide_fig_refs_by_path(pptx_path: Path) -> Dict[str, Set[str]]:
    info = inspect_pptx(pptx_path)
    out: Dict[str, Set[str]] = {}
    for s in info.get("slides", []):
        blob = "\n".join(
            [s.get("title", "")]
            + list(s.get("body_paragraphs", []))
            + [" ".join(" ".join(r) for r in t.get("data", [])) for t in s.get("tables", [])]
        )
        out[s["path"]] = {_normalize_fig_tag(m.group(0)) for m in FIG_REF_RE.finditer(blob)}
    return out


def run_quick_edit(
    source_pptx: str | Path,
    patch_json: str | Path,
    work_root: str | Path,
    out_dir: Optional[str | Path] = None,
    sources_dir: Optional[str | Path] = None,
    input_dir: Optional[str | Path] = None,
    case_json: Optional[str | Path] = None,
    ledger_json: Optional[str | Path] = None,
    prev_evidence: Optional[str | Path] = None,
    rev_id: Optional[str] = None,
    parent_rev: Optional[str] = None,
    summary: str = "",
    deck_name: Optional[str] = None,
    pdf_name: Optional[str] = None,
    dpi: int = 180,
    no_promote: bool = False,
    no_result: bool = False,
    skip_render: bool = False,
    auto_rollback: bool = False,
    allow_unbacked_refs: bool = False,
) -> Tuple[int, Dict[str, Any]]:
    """Compound entry point for surgical in-place editing of an existing PPTX.

    Chains: baseline snapshot -> edit -> diff -> render -> audit -> auto-promote (+ result.json)
    OR on failure emits exact fix_hints + one-click rollback command (or executes rollback with --auto-rollback).
    """
    src_p = Path(source_pptx).resolve()
    patch_p = Path(patch_json).resolve()
    work = Path(work_root).resolve()
    work.mkdir(parents=True, exist_ok=True)

    in_paths = [Path(input_dir).resolve()] if input_dir else []
    eff_sources: Optional[Path] = Path(sources_dir).resolve() if sources_dir else None
    if eff_sources is None:
        cand_src = work / "sources"
        if cand_src.exists():
            eff_sources = cand_src
        elif in_paths and in_paths[0].exists():
            extract_sources(in_paths, cand_src, extract_pdf_images=False)
            eff_sources = cand_src

    case_path = _find_case_json(in_paths, str(case_json) if case_json else None)
    case_meta = _parse_case_meta(in_paths, case_path)

    detected_parent, detected_ev = _ensure_baseline_revision(work, src_p)
    eff_parent = parent_rev or detected_parent
    eff_prev_ev = str(Path(prev_evidence).resolve()) if prev_evidence else detected_ev
    effective_rev = rev_id or _next_rev_id(work)
    rev_dir = work / effective_rev

    before_refs_by_path = _extract_slide_fig_refs_by_path(src_p)

    # 1) Surgical edit
    diff_rep = edit_deck(src_p, patch_p, rev_dir, prev_evidence_path=eff_prev_ev)
    eff_summary = summary or diff_rep.get("summary") or f"quick-edit via {patch_p.name}"
    record_revision(work, effective_rev, rev_dir, mode="edit", summary=eff_summary, parent_rev=eff_parent)

    # 2) Independent slide-by-slide & part-hash comparison
    cmp_rep = compare_decks(src_p, rev_dir / "deck.pptx")
    (rev_dir / "compare_diff.json").write_text(json.dumps(cmp_rep, ensure_ascii=False, indent=2), encoding="utf-8")

    # 3) Render QA (+ lightweight pixel visual audit when renderer available)
    render_rep: Optional[Dict[str, Any]] = None
    if not skip_render:
        render_rep = render_revision(rev_dir, deck_name="deck.pptx", dpi=dpi)
        record_revision(work, effective_rev, rev_dir, mode="edit", summary=eff_summary, parent_rev=eff_parent)

    # 4) Full structural, numeric/citation, blast-radius & visual audit
    eff_ledger: Optional[Path] = Path(ledger_json).resolve() if ledger_json else None
    if eff_ledger is None:
        for cand in (work / "evidence_ledger.json", work / "evidence_ledger.draft.json"):
            if cand.exists():
                eff_ledger = cand
                break

    audit_rep = audit_revision(
        rev_dir,
        case_json=case_path,
        sources_dir=eff_sources if (eff_sources and eff_sources.exists()) else None,
        ledger_json=eff_ledger,
        deck_name="deck.pptx",
    )

    # Check if this edit newly introduced an unbacked figure/table reference on an edited slide
    if not allow_unbacked_refs:
        after_info = inspect_pptx(rev_dir / "deck.pptx")
        idx_to_path = {s["index"]: s["path"] for s in after_info.get("slides", [])}
        mod_paths = set(diff_rep.get("actually_modified_slide_paths") or [])
        newly_unbacked: List[Dict[str, Any]] = []
        for sa in audit_rep.get("slides", []):
            spath = idx_to_path.get(sa["index"], "")
            if spath not in mod_paths:
                continue
            prev_refs = before_refs_by_path.get(spath, set())
            new_bad = [r for r in (sa.get("unbacked_refs") or []) if r not in prev_refs]
            if new_bad:
                newly_unbacked.append(
                    {
                        "scope": f"slide_{sa['index']}",
                        "code": "unbacked_figure_or_table_ref",
                        "detail": f"Edited Slide {sa['index']} introduced unsupported figure/table reference(s) {new_bad} not backed by any slide visual or source.",
                    }
                )
        if newly_unbacked:
            audit_rep["errors"].extend(newly_unbacked)
            audit_rep["error_count"] = len(audit_rep["errors"])
            audit_rep["status"] = "fail"
            (rev_dir / "audit_report.json").write_text(json.dumps(audit_rep, ensure_ascii=False, indent=2), encoding="utf-8")

    record_revision(work, effective_rev, rev_dir, mode="edit", summary=eff_summary, parent_rev=eff_parent)

    diff_summary = {
        "source_sha256": diff_rep["source_sha256"],
        "output_sha256": diff_rep["output_sha256"],
        "masters_layouts_themes_preserved": diff_rep["masters_layouts_themes_preserved"],
        "masters_layouts_themes_identical_compare": cmp_rep["masters_layouts_themes_identical"],
        "untouched_slides_preserved": diff_rep["untouched_slides_preserved"],
        "actually_modified_slide_paths": diff_rep["actually_modified_slide_paths"],
        "unexpected_modified_slide_paths": diff_rep["unexpected_modified_slide_paths"],
        "terminology_violations": diff_rep["terminology_violations"],
    }

    # 5) Failure gate -> actionable fix hints + optional one-click auto-rollback
    if audit_rep["error_count"] > 0:
        rb_rev_id = _next_rev_id(work)
        hints = generate_fix_hints(
            audit_rep,
            diff_report=diff_rep,
            rollback_target=eff_parent,
            work_root=work,
            next_rev=rb_rev_id,
        )
        rb_cmd = f'python -B scripts/ppt_studio.py rollback --work-root "{work}" --to {eff_parent} --as-rev {rb_rev_id} --reason "Revert failed quick-edit {effective_rev}"'
        rollback_exec: Optional[Dict[str, Any]] = None
        if auto_rollback and eff_parent:
            rb_ledger = rollback_revision(
                work,
                eff_parent,
                rb_rev_id,
                reason=f"Auto-rollback after quick-edit {effective_rev} failed {audit_rep['error_count']} audit check(s)",
            )
            restored_entry = next((r for r in rb_ledger.get("revisions", []) if r.get("rev_id") == rb_rev_id), {})
            rollback_exec = {
                "rolled_back_to": eff_parent,
                "restored_rev_id": rb_rev_id,
                "restored_rev_dir": restored_entry.get("rev_dir"),
                "restored_deck_sha256": restored_entry.get("deck_sha256"),
                "exact_sha256_match_source": restored_entry.get("deck_sha256") == diff_rep["source_sha256"],
            }
        return (
            1,
            {
                "status": "rolled_back" if rollback_exec else "audit_failed",
                "mode": "quick-edit",
                "rev_id": effective_rev,
                "parent_rev": eff_parent,
                "rev_dir": str(rev_dir),
                "diff_summary": diff_summary,
                "render_status": render_rep["status"] if render_rep else "skipped",
                "visual_render_audit": audit_rep.get("visual_render_audit"),
                "error_count": audit_rep["error_count"],
                "warning_count": audit_rep["warning_count"],
                "errors": audit_rep["errors"],
                "warnings": audit_rep["warnings"],
                "fix_hints": hints,
                "rollback_target": eff_parent,
                "rollback_command": rb_cmd,
                "rollback_executed": rollback_exec,
            },
        )

    # 6) Success gate -> auto-promote + strict contract-compliant result.json
    promoted_info: Optional[Dict[str, Any]] = None
    result_path: Optional[Path] = None
    final_contract_audit: Optional[Dict[str, Any]] = None

    if out_dir and not no_promote:
        out_p = Path(out_dir).resolve()
        eff_deck_name = deck_name or case_meta["deck_name"]
        eff_pdf_name = pdf_name or case_meta["pdf_name"]
        promoted_info = promote_revision(work, effective_rev, out_p, deck_filename=eff_deck_name, pdf_filename=eff_pdf_name)
        if not no_result:
            result_path = build_contract_compliant_result(
                out_p, effective_rev, rev_dir, promoted_info, audit_rep, case_meta, work, diff_report=diff_rep
            )
            audit_rep = audit_revision(
                rev_dir,
                case_json=case_path,
                result_json=result_path,
                sources_dir=eff_sources if (eff_sources and eff_sources.exists()) else None,
                ledger_json=eff_ledger,
                deck_name="deck.pptx",
            )
            final_contract_audit = audit_rep.get("contract_audit")
            shutil.copy2(rev_dir / "audit_report.json", out_p / "audit_report.json")
            record_revision(work, effective_rev, rev_dir, mode="edit", summary=eff_summary, parent_rev=eff_parent)
            if (work / "versions.json").exists():
                shutil.copy2(work / "versions.json", out_p / "versions.json")

            if audit_rep["error_count"] > 0:
                return (
                    1,
                    {
                        "status": "contract_failed",
                        "mode": "quick-edit",
                        "rev_id": effective_rev,
                        "result_path": str(result_path),
                        "errors": audit_rep["errors"],
                        "contract_audit": final_contract_audit,
                        "fix_hints": generate_fix_hints(audit_rep),
                    },
                )

    return (
        0,
        {
            "status": "promoted" if promoted_info else "audit_passed",
            "mode": "quick-edit",
            "rev_id": effective_rev,
            "parent_rev": eff_parent,
            "rev_dir": str(rev_dir),
            "deck_path": promoted_info["files"]["deck"] if promoted_info else str(rev_dir / "deck.pptx"),
            "pdf_path": promoted_info["files"].get("pdf") if promoted_info else None,
            "deck_sha256": diff_rep["output_sha256"],
            "slide_count": diff_rep["slide_count_after"],
            "diff_summary": diff_summary,
            "render_status": render_rep["status"] if render_rep else "skipped",
            "visual_render_audit": audit_rep.get("visual_render_audit"),
            "audit_status": audit_rep["status"],
            "error_count": audit_rep["error_count"],
            "warning_count": audit_rep["warning_count"],
            "promoted": promoted_info,
            "result_path": str(result_path) if result_path else None,
            "contract_audit": final_contract_audit,
            "fix_hints": generate_fix_hints(audit_rep),
        },
    )
