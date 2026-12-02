#!/usr/bin/env python3
"""emit_outputs.py - step 7 of the methods-experiments-writer skill.

Turns the work directory into the deliverables a reviewer opens, and builds
result.json so that it carries EVERY field the case's output_contract names,
plus case_id, an honest status, sources, uncertainty and a change log.

    python3 scripts/emit_outputs.py --input /input --work /app/work --out /app/output

Automatic mapping from a contract field name to a deliverable, when
work/output_plan.json does not override it:

    methods/section/draft/manuscript/章节/方法/实验 -> the drafted section
    param/参数                                      -> parameter table
    evidence/source/provenance/证据/来源             -> fact -> source map
    coverage/checklist/覆盖                          -> six-element report
    question/gap/confirm/缺口/待确认                 -> author question list
    repro/复现                                       -> reproducibility checklist
    change/changelog/修改                            -> change log

A contract field with no deliverable behind it is written as null and named in
uncertainty. It is never filled with prose that looks finished.
"""

from __future__ import annotations

import argparse
import csv
import datetime as dt
import io
import json
import os
import re
import shutil
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import mew_lib as L  # noqa: E402

SKILL_VERSION = "1.1.1"


def utcnow():
    return dt.datetime.now(dt.timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def save_result(out, result):
    """Atomically replace the result, then refresh any existing manifest."""
    path = os.path.join(out, "result.json")
    L.write_json(path, result)
    manifest_path = os.path.join(out, "manifest.json")
    manifest = L.load_json(manifest_path)
    if isinstance(manifest, dict):
        entry = next((entry for entry in manifest.get("files", []) if entry["path"] == "result.json"), None)
        if entry is not None:
            entry.update(bytes=os.path.getsize(path), sha256=L.sha256_file(path))
            manifest["generated_at"] = result["generated_at"]
            manifest["case_id"] = result.get("case_id")
            L.write_json(manifest_path, manifest)


def initialize_checkpoint(input_dir, work, out):
    """Read only the case controls before creating the initial partial result."""
    import scan_case as S

    case_path = S.pick_case_file(input_dir)
    if case_path and case_path.endswith(".json"):
        with open(case_path, encoding="utf-8-sig") as source:
            if not isinstance(json.load(source), dict):
                raise ValueError("case.json must contain an object")
    task_path, task_text = S.pick_task_text(input_dir)
    contract, _ = S.read_case(case_path, task_text)
    contract["task_path"] = task_path
    outputs = {key: None for key in contract["output_contract"]}
    result = {
        "case_id": contract["case_id"],
        "skill": {"name": "methods-experiments-writer", "version": SKILL_VERSION},
        "status": "partial",
        "status_detail": "case controls read; material scan has not completed",
        "language": contract.get("deliverable_language"),
        "generated_at": utcnow(),
        "output_contract_source": contract["output_contract_source"],
        "outputs": outputs,
        "sources": [],
        "uncertainty": [{"id": "scan_pending", "kind": "gap", "statement": "material scan pending"}],
        "change_log": {"steps": ["read case controls"], "artifact": None},
        "fact_source_map": [],
        "field_manifest": {key: {"deliverable": None, "path": None} for key in outputs},
        "artifacts": {},
        "target_artifacts": {},
        "execution": {"stage": "scan", "state": "pending", "completed_stages": ["initialize"], "issues": []},
    }
    result.update({key: value for key, value in outputs.items() if key not in result})
    for key, spec in contract["output_contract"].items():
        kind, target = resolve_field(key, spec)
        if kind == "native" and target in result:
            result[key] = outputs[key] = result[target]
    save_result(out, result)
    L.write_json(os.path.join(work, "contract.json"), contract)
    return result


def validate_delivery(result, contract, out):
    """Check required values and every declared artifact against real files."""
    issues = []
    for key in contract.get("output_contract", {}):
        value = result.get("outputs", {}).get(key)
        if key not in result or value is None or (isinstance(value, str) and not value.strip()):
            issues.append({"stage": "validate", "kind": "missing_contract_field", "field": key,
                           "message": "required field has no delivered value"})
        elif result[key] != value:
            issues.append({"stage": "validate", "kind": "inconsistent_contract_field", "field": key,
                           "message": "top-level value differs from outputs"})
    if contract.get("case_id") and result.get("case_id") != contract["case_id"]:
        issues.append({"stage": "validate", "kind": "case_mismatch", "message": "case_id differs from the input"})
    for name, path in result.get("artifacts", {}).items():
        if not os.path.isfile(os.path.join(out, path)):
            issues.append({"stage": "validate", "kind": "missing_artifact", "file": path,
                           "message": "declared artifact does not exist"})
    for name, entry in result.get("target_artifacts", {}).items():
        path = entry["path"]
        if not os.path.isfile(path):
            issues.append({"stage": "validate", "kind": "missing_artifact", "file": path,
                           "message": "declared artifact does not exist"})
        elif L.sha256_file(path) != entry["sha256"]:
            issues.append({"stage": "validate", "kind": "changed_artifact", "file": path,
                           "message": "artifact content differs from the recorded hash"})
    for key, entry in result.get("field_manifest", {}).items():
        path = entry.get("path")
        if path and not os.path.isfile(path):
            issues.append({"stage": "validate", "kind": "missing_field_artifact", "field": key,
                           "file": path, "message": "field references a missing artifact"})
    return issues


# ---------------------------------------------------------------------------
# deliverable builders
# ---------------------------------------------------------------------------

def load_work(work):
    g = lambda n: L.load_json(os.path.join(work, n))  # noqa: E731
    return {
        "contract": g("contract.json") or {},
        "inventory": g("inventory.json") or {"files": []},
        "evidence": g("evidence.json") or {"rows": []},
        "conflicts": g("conflicts.json") or {"conflicts": []},
        "gaps": g("gaps.json") or {"gaps": []},
        "audit": g("audit.json") or {},
        "plan": g("output_plan.json") or {},
    }


def read_draft(work, plan):
    path = None
    if isinstance(plan.get("draft"), str):
        path = plan["draft"]
    if not path:
        for cand in ("draft.md", "draft_final.md", "draft_audited.md"):
            p = os.path.join(work, cand)
            if os.path.isfile(p):
                path = p
                break
    if not path or not os.path.isfile(path):
        return None, None
    return path, (L.read_text(path) or "")


def audit_inputs_changed(audit, draft_path, work, input_dir=None):
    ledger_path = os.path.join(work, "evidence.json")
    for file, key in ((draft_path, "draft_sha256"), (ledger_path, "evidence_sha256")):
        if not file or not os.path.isfile(file) or audit.get(key) != L.sha256_file(file):
            return True
    for file, expected in (audit.get("companion_sha256") or {}).items():
        if not os.path.isfile(file) or expected != L.sha256_file(file):
            return True
    rows = (L.load_json(ledger_path) or {}).get("rows", [])
    from claim_scope import required_evidence
    checked = required_evidence(rows, {r["eid"] for r in rows if r.get("cited_in_draft")})
    cited_pdf_files = {r["source_file"] for r in rows if r["eid"] in checked
                       and r.get("source_file", "").lower().endswith(".pdf")}
    if cited_pdf_files - set(audit.get("pdf_source_sha256") or {}):
        return True
    source_hashes = {**(audit.get("scanned_source_sha256") or {}), **(audit.get("pdf_source_sha256") or {})}
    if source_hashes:
        from pdf_sources import source_path
        if not input_dir:
            input_dir = (L.load_json(os.path.join(work, "inventory.json")) or {}).get("input")
        if not input_dir:
            return True
        for rel, expected in source_hashes.items():
            try:
                if not expected or expected != L.sha256_file(source_path(input_dir, rel)):
                    return True
            except (OSError, ValueError):
                return True
    return False


TABLE_KIND_PRIORITY = {"log_value": 0, "config_value": 1, "code_default": 2, "dataset_fact": 3,
                       "table_fact": 4, "paper_statement": 5, "raw_line": 6}
TABLE_SKIP_NAMES = {"column", "row", "prose_claim", "pdf_text_layer"}


VERSION_SUFFIXES = ("_version", "_steps", "_size", "_seed")


def _dedupe_key(name, display):
    """Collapse two spellings of one fact.

    A log line yields both `torch` and `torch_version` for the same 2.1.2, and
    `lr = 3e-4` and `learning_rate = 0.0003` are the same setting. The table is
    for the reader, so it keeps one row per canonical setting & value while
    preserving distinct physical stages and differing values (0.01 vs 0.1).
    """
    leaf = L.param_leaf(name)
    identity = L.parameter_identity(name)
    if identity == "gpu_model":
        norm_gpu = re.sub(r"^(?:nvidia|amd)\s+", "", str(display).lower()).strip()
        return ("gpu_model", norm_gpu)
    canon, _ = L.canonical_param(name)
    num = L.norm_number(display)
    if canon and num is not None:
        if identity in ("temperature", "pressure", "duration", "concentration", "mass", "volume"):
            return (L._conflict_leaf(name), round(num, 12))
        return (identity, round(num, 12))
    if identity in ("seed", "split_seed"):
        return (identity, display)
    for suf in VERSION_SUFFIXES:
        if leaf.endswith(suf) and len(leaf) > len(suf):
            leaf = leaf[: -len(suf)]
            break
    return (leaf, display)


def _cell(value):
    """Make a value safe inside a markdown table cell.

    A pipe splits a cell and a backtick opens a code span that the next backtick
    in a different row will close wrongly, so both are neutralised. The value is
    already wrapped in backticks by the caller.
    """
    s = str(value).replace("|", "\\|").replace("`", "'").replace("*", "")
    s = re.sub(r"\s+", " ", s).strip()
    return s


def _unit_for(row):
    if row.get("unit"):
        return row["unit"]
    leaf = L.param_leaf(row["name"])
    if leaf.endswith("_statement") or leaf == "statement":
        return "text"
    if "version" in leaf:
        return "version"
    return "1" if L.norm_number(row["value"]) is not None else "name"


def build_param_table(rows):
    """One row per parameter, most authoritative source first.

    The table is the section's numeric backbone, so it carries ordinary config
    keys too, not only the ones this skill has a name for: `model.hidden_dim`
    is a parameter a reader needs even though it is not in the vocabulary.
    """
    candidates = []
    for r in rows:
        if r["kind"] not in TABLE_KIND_PRIORITY:
            continue
        if str(r["name"]).lower() in TABLE_SKIP_NAMES:
            continue
        candidates.append(r)
    candidates.sort(key=lambda r: (TABLE_KIND_PRIORITY.get(r["kind"], 9),
                                  0 if L.canonical_param(r["name"])[0] else 1,
                                  r["eid"]))
    seen = set()
    kept = []
    for r in candidates:
        key = (("pdf", r["eid"]) if r.get("source_file", "").lower().endswith(".pdf")
               else _dedupe_key(r["name"], r["display"]))
        context = r.get("context") or {}
        if isinstance(context, dict) and context:
            key = (key, tuple(context.get(k, "") for k in (
                "subject", "population", "metric", "statistic", "version", "source_role")))
        if key in seen:
            continue
        seen.add(key)
        kept.append(r)
    lines = ["| eid | parameter | value | unit | applies to | source | status |",
             "|---|---|---|---|---|---|---|"]
    csv_buf = io.StringIO()
    writer = csv.writer(csv_buf, lineterminator="\n")
    writer.writerow(["eid", "parameter", "value", "unit", "applies_to", "source_locator", "status"])
    for r in kept:
        if r.get("source_file", "").lower().endswith(".pdf"):
            target = r.get("applies_to") or "—"
            if target == os.path.basename(r["source_file"]):
                target = "—"
        else:
            target = L.target_of(r["name"], r.get("applies_to") or "")
        context = r.get("context") or {}
        if isinstance(context, dict):
            scope = "; ".join(str(context[k]) for k in (
                "subject", "population", "metric", "statistic", "version", "source_role") if context.get(k))
            if scope:
                target += " (" + scope + ")"
        unit = (r.get("unit") or "—") if r.get("source_file", "").lower().endswith(".pdf") else _unit_for(r)
        lines.append("| %s | `%s` | `%s` | %s | %s | `%s` | %s |" % (
            r["eid"], _cell(r["name"]), _cell(r["display"]), unit,
            _cell(target), r["source_locator"], r["status"]))
        writer.writerow([r["eid"], r["name"], r["display"], unit, target, r["source_locator"], r["status"]])
    return "\n".join(lines) + "\n", csv_buf.getvalue(), len(kept)


def build_evidence_map(rows):
    lines = ["# Fact-to-source map", "",
             "Locator conventions: a text or log source is `<path>:<line>` (1-based); a JSON",
             "configuration is `<path>#/<json-pointer>`; a PDF is `<path>#page=N:LN`",
             "(physical PDF page and 1-based extracted line). These re-open the place",
             "the value came from.", "",
             "| eid | kind | fact | value | locator | method | confidence |",
             "|---|---|---|---|---|---|---|"]
    for r in rows:
        lines.append("| %s | %s | `%s` | `%s` | `%s` | %s | %s |" % (
            r["eid"], r["kind"], r["name"], r["display"].replace("|", "\\|"),
            r["source_locator"], r["method"], r["confidence"]))
    lines.append("")
    lines.append("Rows with `status: conflict` carry two different values for one parameter;")
    lines.append("both are kept on purpose and neither is chosen silently.")
    for r in rows:
        if "overrides_config_value" in r:
            lines.append("- %s records runtime value `%s` and explicitly overrides configured value "
                         "`%s` at `%s`." % (r["eid"], r["display"],
                                              r["overrides_config_value"], r["source_locator"]))
        if r.get("context") or r.get("quote"):
            lines.append("")
            lines.append("## " + r["eid"] + " source context")
            if r.get("quote"):
                lines.append("> " + r["quote"].replace("\n", "\n> "))
            if r.get("source_sha256"):
                lines.append("PDF SHA-256: `" + r["source_sha256"] + "`")
            if r.get("context"):
                lines.extend(["", "```json", json.dumps(r["context"], ensure_ascii=False, indent=2), "```"])
    return "\n".join(lines) + "\n"


def build_coverage(contract, coverage, open_gaps, resolved_gaps, conflicts, audit):
    zh = contract.get("deliverable_language") == "zh"
    T = (lambda a, b: a + " / " + b) if zh else (lambda a, b: b)
    o = ["# " + T("覆盖与缺口", "Coverage and gaps"), ""]
    o.append("## " + T("六要素", "Six elements"))
    o.append("")
    o.append("| " + T("要素", "element") + " | " + T("状态", "status") + " | " + T("缺口", "missing pieces") + " |")
    o.append("|---|---|---|")
    for k, v in coverage.items():
        details = ", ".join(v.get("missing") or [])
        if v.get("open_questions"):
            details = " · ".join(filter(None, [details, T("待确认", "Open questions") + " %d" % v["open_questions"]]))
        if v.get("not_applicable"):
            details = " · ".join(filter(None, [details, T("不适用", "N/A") + " — " + v["not_applicable"]]))
        o.append("| %s (`%s`) | %s | %s |" % (v["label"], k, v["status"], details or "-"))
    o.append("")
    o.append("## " + T("仍然开放的缺口", "Gaps still open"))
    o.append("")
    if open_gaps:
        for g in open_gaps:
            o.append("- `%s` (%s) — %s" % (g.get("id"), g.get("severity", "important"), g.get("what", "")))
    elif not conflicts:
        o.append(T("没有单独记录的待确认项。", "No open questions were recorded."))
    else:
        o.append(T("除下方来源冲突外无其他缺口。",
                   "None besides the source conflicts listed below."))
    o.append("")
    if resolved_gaps:
        o.append("## " + T("已被草稿回答的扫描缺口", "Scan gaps the draft answered"))
        o.append("")
        o.append(T("扫描阶段标为不完整、成稿覆盖检查中已出现的要素。",
                   "These scan-time prompts were covered by the draft's checklist."))
        o.append("")
        for g in resolved_gaps:
            o.append("- `%s` — %s" % (g.get("id"), g.get("what", "")))
        o.append("")
    o.append("## " + T("来源冲突", "Source conflicts"))
    o.append("")
    if conflicts:
        for c in conflicts:
            o.append("- **%s** — %s" % (c.get("parameter"), c.get("question")))
    else:
        o.append(T("无。", "None."))
    o.append("")
    if audit:
        o.append("## " + T("草稿审计摘要", "Draft audit summary"))
        o.append("")
        c = audit.get("counts", {})
        o.append("- " + T("审计结论", "verdict") + ": `%s`" % audit.get("verdict"))
        o.append("- " + T("无来源数字", "unsourced numbers") + ": %s" % c.get("unsourced_numbers"))
        o.append("- " + T("参数错引", "parameter citation mismatches") + ": %s" %
                 c.get("parameter_citation_mismatches", 0))
        o.append("- " + T("参数表不一致", "table mismatches") + ": %s" % c.get("table_mismatches"))
        o.append("- " + T("要素完成度", "elements complete") + ": %s/%s" % (
            c.get("elements_complete"), c.get("elements_total")))
        o.append("")
    return "\n".join(o) + "\n"


def build_questions(gaps, conflicts):
    o = ["# Questions for the author", "",
         "Each item names the exact file to open and what would settle it. Answer only what",
         "you know: an unanswered question stays open, and the section keeps a TO-CONFIRM",
         "marker where it matters.", ""]
    n = 0
    for c in conflicts:
        n += 1
        o.append("%d. **%s** (blocking — the materials disagree) — %s"
                 % (n, c.get("parameter"), c.get("question")))
    for g in gaps:
        n += 1
        o.append("%d. **%s** (%s) — %s" % (n, g.get("title") or g.get("id"),
                                             g.get("severity", "important"), g.get("what", "")))
        if g.get("resolve_by"):
            o.append("   Resolve by: %s" % g["resolve_by"])
    if not n:
        o.append("No author questions were recorded.")
    o.append("")
    return "\n".join(o) + "\n"


def build_questions_machine(gaps, conflicts):
    items = []
    for c in conflicts:
        items.append({"id": "conflict_%s" % c.get("parameter"), "type": "conflict",
                      "question": c.get("question"), "eids": c.get("eids", [])})
    for g in gaps:
        items.append({"id": g.get("id"), "type": "gap", "severity": g.get("severity"),
                      "question": g.get("what"), "resolve_by": g.get("resolve_by")})
    return items


def build_repro(rows, audit):
    items = (audit or {}).get("repro", [])
    o = ["# Reproducibility checklist", "",
         "A checkbox is ticked only when the section states the item. A tick means a reader",
         "can act on it; it is not a claim that the item is globally correct.", ""]
    for it in items:
        o.append("- [%s] %s" % ("x" if it.get("present") else " ", it.get("item")))
    o.append("")
    cmds = [r for r in rows if r["kind"] == "code_fact" and r["name"] == "run_command"]
    if cmds:
        o.append("## Commands found in the materials")
        o.append("")
        for r in cmds:
            o.append("- `%s` — source `%s`" % (r["display"], r["source_locator"]))
        o.append("")
    else:
        o.append("## Commands found in the materials")
        o.append("")
        o.append("None. No run command could be recovered, so the section must not claim one.")
        o.append("")
    return "\n".join(o) + "\n"


def build_changelog(run_meta, audit, rows):
    o = ["# Change log", "",
         "What this run did, in order. Nothing here is inferred: each line was produced by a",
         "step that left a file behind.", ""]
    for step in run_meta["steps"]:
        o.append("- `%s` %s" % (step["at"], step["what"]))
    o.append("")
    o.append("## Counts")
    o.append("")
    o.append("| item | n |")
    o.append("|---|---|")
    for k, v in run_meta["counts"].items():
        o.append("| %s | %s |" % (k, v))
    o.append("")
    if audit:
        o.append("## Revisions the audit forced")
        o.append("")
        mf = audit.get("must_fix") or []
        if mf:
            for m in mf:
                o.append("- " + m)
        else:
            o.append("- none: the first audited draft already cleared every check")
        o.append("")
    return "\n".join(o) + "\n"


# ---------------------------------------------------------------------------
# office preview (honest about what the image can actually do)
# ---------------------------------------------------------------------------

def try_docx(md_text, out_path):
    try:
        from docx import Document  # type: ignore
        from docx.shared import Pt  # type: ignore
    except Exception as exc:
        return False, "python-docx not importable (%s)" % exc.__class__.__name__
    try:
        doc = Document()
        lines = md_text.splitlines()
        i = 0
        n = len(lines)
        while i < n:
            raw = lines[i]
            line = raw.rstrip()
            if not line.strip():
                i += 1
                continue
            m = re.match(r"^(#{1,6})\s+(.*)$", line)
            if m:
                doc.add_heading(m.group(2).strip(), level=min(len(m.group(1)), 4))
                i += 1
                continue
            if line.strip().startswith("|"):
                table_rows = []
                while i < n and lines[i].strip().startswith("|"):
                    row_s = lines[i].strip()
                    i += 1
                    if set(row_s) <= set("|-: "):
                        continue
                    table_rows.append([c.strip().replace("`", "") for c in row_s.strip("|").split("|")])
                if table_rows:
                    ncols = max(len(r) for r in table_rows)
                    tbl = doc.add_table(rows=len(table_rows), cols=ncols)
                    for r_i, r_vals in enumerate(table_rows):
                        for c_i in range(ncols):
                            cell_txt = r_vals[c_i] if c_i < len(r_vals) else ""
                            p = tbl.cell(r_i, c_i).paragraphs[0]
                            p.text = cell_txt
                            p.paragraph_format.space_after = Pt(2)
                continue
            if re.match(r"^\s*[-*]\s+", line):
                doc.add_paragraph(re.sub(r"^\s*[-*]\s+", "", line), style="List Bullet")
                i += 1
                continue
            if re.match(r"^\s*\d+\.\s+", line):
                doc.add_paragraph(re.sub(r"^\s*\d+\.\s+", "", line), style="List Number")
                i += 1
                continue
            if line.strip().startswith("```"):
                i += 1
                continue
            doc.add_paragraph(line.replace("**", "").replace("`", ""))
            i += 1
        doc.save(out_path)
        return True, "python-docx"
    except Exception as exc:
        return False, "%s: %s" % (exc.__class__.__name__, exc)


def try_pdf(docx_path, out_dir):
    for exe in ("soffice", "libreoffice", "soffice.bin"):
        path = shutil.which(exe)
        if not path:
            continue
        try:
            subprocess.run([path, "--headless", "--convert-to", "pdf", "--outdir", out_dir, docx_path],
                           check=True, timeout=240, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            cand = os.path.join(out_dir, os.path.splitext(os.path.basename(docx_path))[0] + ".pdf")
            if os.path.isfile(cand):
                return True, os.path.basename(path), cand
        except Exception:
            continue
    return False, None, None


def try_png(pdf_path, out_dir):
    stem = os.path.splitext(os.path.basename(pdf_path))[0]
    try:
        import fitz  # type: ignore
        doc = fitz.open(pdf_path)
        if doc.page_count == 0:
            return False, []
        out_paths = []
        for idx in range(min(5, doc.page_count)):
            pix = doc[idx].get_pixmap(dpi=110)
            out = os.path.join(out_dir, "%s_p%d.png" % (stem, idx + 1))
            pix.save(out)
            out_paths.append(out)
        return bool(out_paths), out_paths
    except Exception:
        pass
    pdftoppm = shutil.which("pdftoppm")
    if pdftoppm:
        try:
            prefix = os.path.join(out_dir, "%s_p" % stem)
            subprocess.run([pdftoppm, "-png", "-r", "110", "-f", "1", "-l", "5", pdf_path, prefix],
                           check=True, timeout=120, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            out_paths = sorted(
                os.path.join(out_dir, fn) for fn in os.listdir(out_dir)
                if fn.startswith(stem + "_p") and fn.endswith(".png")
            )
            if out_paths:
                return True, out_paths
        except Exception:
            pass
    return False, []


# ---------------------------------------------------------------------------
# contract resolution
# ---------------------------------------------------------------------------

FIELD_RULES = [
    (r"repro|reproducib|复现", "repro"),
    (r"limitation|caveat|局限|限制|适用范围", "limitations"),
    (r"question|gap|confirm|uncertain|待确认|缺口|追问|不确定", "questions"),
    (r"change|changelog|diff|变更|修改(?:记录|日志|清单)", "changelog"),
    (r"evidence|provenance|mapping|fact_source|证据|溯源|映射", "evidence"),
    (r"coverage|checklist|complete|integrity|覆盖|完整", "coverage"),
    (r"param|parameter|参数|table|表格", "params"),
    (r"method|experiment|section|draft|manuscript|章节|方法|实验|正文|正文草稿", "draft"),
]

NATIVE_KEYS = {
    "case_id": "case_id",
    "status": "status",
    "sources": "sources",
    "uncertainty": "uncertainty",
    "uncertainties": "uncertainty",
    "change_log": "change_log",
    "changes": "change_log",
    "fact_source_map": "fact_source_map",
    "version_and_boundaries": "version_and_boundaries",
    "artifacts": "artifacts",
    "previews": "previews",
}


def resolve_field(key, spec):
    """Return the deliverable id that best matches a contract field key."""
    k = str(key).lower().strip()
    if k in NATIVE_KEYS:
        return ("native", NATIVE_KEYS[k])
    for pattern, target in FIELD_RULES:
        if re.search(pattern, k):
            return ("deliverable", target)
    if isinstance(spec, str):
        s = spec.lower()
        for pattern, target in FIELD_RULES:
            if re.search(pattern, s):
                return ("deliverable", target)
    return (None, None)


def main(argv=None):
    ap = argparse.ArgumentParser(description="Emit the methods/experiments deliverables and result.json.")
    ap.add_argument("--input", default="/input")
    ap.add_argument("--work", default="/app/work")
    ap.add_argument("--out", default="/app/output")
    ap.add_argument("--docx", default="auto", choices=["auto", "none"],
                    help="auto: build a .docx and a PDF/PNG preview when the image supports it")
    ap.add_argument("--only-contract", action="store_true",
                    help="write result.json fields only; do not create extra files")
    ap.add_argument("--checkpoint", action="store_true",
                    help="write an early partial result.json checkpoint even before draft.md exists")
    args = ap.parse_args(argv)

    L.ensure_dir(args.work)
    L.ensure_dir(args.out)
    if args.checkpoint and not os.path.isfile(os.path.join(args.work, "evidence.json")):
        result = initialize_checkpoint(args.input, args.work, args.out)
        print(json.dumps({"status": result["status"], "case_id": result["case_id"],
                          "result_json": os.path.join(args.out, "result.json")}, ensure_ascii=False))
        return 0
    w = load_work(args.work)
    contract = w["contract"]
    rows = w["evidence"].get("rows", [])
    audit = w["audit"]
    plan = w["plan"]
    case_id = contract.get("case_id") or (plan.get("case_id") if isinstance(plan.get("case_id"), str) else None)
    lang = contract.get("deliverable_language") or "en"
    started = utcnow()

    raw_gaps = w["gaps"].get("gaps", [])
    audit_cov = (audit or {}).get("coverage") or {}
    if not audit_cov and isinstance(w["gaps"].get("prefill_coverage"), dict):
        audit_cov = {
            k: {"label": k, "status": v, "missing": []}
            for k, v in w["gaps"]["prefill_coverage"].items()
        }
    draft_path, draft_text = read_draft(args.work, plan)
    stale_audit = bool(audit and audit_inputs_changed(audit, draft_path, args.work, args.input))
    if stale_audit:
        audit = {}
        audit_cov = {}
    # PDF pattern matches are leads. The delivered ledger and its tables carry
    # only page-anchored facts used by the author in the draft or companions.
    cited = set(audit.get("document_eids", []))
    rows = [row for row in rows if not row.get("source_file", "").lower().endswith(".pdf")
            or (row.get("eid") in cited and row.get("source_sha256") and row.get("quote") and row.get("page"))]
    author_questions = L.draft_questions(draft_text)
    author_open_elements = {q["element"] for q in author_questions}

    def answered_by_draft(gap):
        gid = str(gap.get("id") or "")
        if not gid.startswith("coverage_"):
            return False
        element = gid[len("coverage_"):]
        for suffix in ("_partial", "_missing"):
            if element.endswith(suffix):
                element = element[: -len(suffix)]
                break
        return (audit_cov.get(element) or {}).get("status") == "complete"

    resolved_gaps = [g for g in raw_gaps if answered_by_draft(g)]
    open_gaps = [
        g for g in raw_gaps
        if not answered_by_draft(g) and not str(g.get("id") or "").startswith("conflict_")
        and not (str(g.get("id") or "").startswith("coverage_") and g.get("element") in author_open_elements)
    ] + author_questions
    gaps = open_gaps
    conflicts = w["conflicts"].get("conflicts", [])

    steps = [
        {"at": started, "what": "read the case contract from %s" % (contract.get("case_file") or "case.json")},
        {"at": started, "what": "scanned %d material file(s) into %d evidence rows" % (
            len(w["inventory"].get("files", [])), len(rows))},
    ]

    files = {}
    texts = {}

    def put(name, text):
        texts[name] = text
        if not args.only_contract:
            p = os.path.join(args.out, name)
            L.write_text(p, text)
            files[name] = p
            return p
        return None

    if draft_text is not None:
        put("methods_and_experiments.md", draft_text)
        steps.append({"at": utcnow(), "what": "copied the audited draft to methods_and_experiments.md"})

    params_md, params_csv, n_params = build_param_table(rows)
    put("parameter_table.md", params_md)
    put("parameter_table.csv", params_csv)
    put("evidence_map.md", build_evidence_map(rows))
    put("coverage_report.md", build_coverage(contract, audit_cov, open_gaps, resolved_gaps, conflicts, audit))
    put("open_questions.md", build_questions(open_gaps, conflicts))
    put("reproducibility_checklist.md", build_repro(rows, audit))
    lim_lines = ["# Limitations and open boundaries", ""]
    if draft_text:
        in_lim = False
        lim_lvl = 99
        extracted_lim = []
        for blk in re.split(r"\n\s*\n", draft_text):
            s = blk.strip()
            if not s:
                continue
            hm = re.match(r"^(#{1,6})\s+(.+)$", s.splitlines()[0])
            if hm:
                lvl = len(hm.group(1))
                if re.search(r"limitation|caveat|scope|局限|限制|不足|适用范围", hm.group(2), re.I):
                    in_lim = True
                    lim_lvl = lvl
                    extracted_lim.append(s)
                    continue
                elif in_lim and lvl <= lim_lvl:
                    in_lim = False
            if in_lim:
                extracted_lim.append(s)
        if extracted_lim:
            lim_lines.extend(extracted_lim)
            lim_lines.append("")
    if open_gaps:
        lim_lines.append("## Open gaps")
        lim_lines.append("")
        for g in open_gaps:
            lim_lines.append("- `%s` (%s) — %s" % (g.get("id"), g.get("severity", "important"), g.get("what", "")))
        lim_lines.append("")
    if audit and isinstance(audit.get("limitations"), dict):
        al = audit["limitations"]
        lim_lines.append("## Audit check")
        lim_lines.append("")
        lim_lines.append("- status: `%s`, has_failure_condition: `%s`, ok: `%s`" % (
            al.get("status"), al.get("has_failure_condition"), al.get("ok")))
        lim_lines.append("")
    put("limitations_and_gaps.md", "\n".join(lim_lines))
    steps.append({"at": utcnow(), "what": "built parameter table, evidence map, coverage report and question list"})

    run_meta = {
        "steps": steps,
        "counts": {
            "materials": len(w["inventory"].get("files", [])),
            "evidence_rows": len(rows),
            "parameter_rows": n_params,
            "conflicts": len(conflicts),
            "gaps_open": len(open_gaps),
            "gaps_closed_by_draft": len(resolved_gaps),
        },
    }
    put("change_log.md", build_changelog(run_meta, audit, rows))
    if not args.only_contract:
        for name in ("audit.json", "audit.md"):
            source = os.path.join(args.work, name)
            if os.path.isfile(source) and audit:
                put(name, L.read_text(source))
        evidence_path = os.path.join(args.out, "evidence.json")
        questions_path = os.path.join(args.out, "open_questions.json")
        L.write_json(evidence_path, {**w["evidence"], "rows": rows})
        L.write_json(questions_path, {"questions": build_questions_machine(gaps, conflicts)})
        files.update({"evidence.json": evidence_path, "open_questions.json": questions_path})

    previews = {"requested": args.docx, "docx": None, "pdf": None, "png": None, "pngs": [], "notes": []}
    if not args.only_contract and args.docx == "auto" and draft_text:
        docx_path = os.path.join(args.out, "methods_and_experiments.docx")
        ok, how = try_docx(draft_text, docx_path)
        if ok:
            previews["docx"] = "methods_and_experiments.docx"
            files["methods_and_experiments.docx"] = docx_path
            okp, _tool, pdf_path = try_pdf(docx_path, args.out)
            if okp:
                pdf_name = os.path.basename(pdf_path)
                previews["pdf"] = pdf_name
                files[pdf_name] = pdf_path
                okg, png_paths = try_png(pdf_path, args.out)
                if okg and png_paths:
                    png_names = [os.path.basename(pp) for pp in png_paths]
                    previews["png"] = png_names[0]
                    previews["pngs"] = png_names
                    for pp, pn in zip(png_paths, png_names):
                        files[pn] = pp
            else:
                previews["notes"].append(
                    "no LibreOffice/soffice on PATH: the .docx is real but has no PDF preview")
        else:
            previews["notes"].append("docx not produced: %s" % how)

    # ---- result.json -----------------------------------------------------
    outputs = {
        "draft": {"text": draft_text, "path": files.get("methods_and_experiments.md"),
                  "name": "methods_and_experiments.md"} if draft_text else None,
        "params": {"text": texts["parameter_table.md"], "path": files.get("parameter_table.md"),
                   "name": "parameter_table.md", "csv": files.get("parameter_table.csv")},
        "evidence": {"text": texts["evidence_map.md"],
                     "path": files.get("evidence_map.md"), "name": "evidence_map.md"},
        "coverage": {"text": texts["coverage_report.md"],
                     "path": files.get("coverage_report.md"), "name": "coverage_report.md"},
        "questions": {"text": texts["open_questions.md"],
                      "path": files.get("open_questions.md"), "name": "open_questions.md"},
        "repro": {"text": texts["reproducibility_checklist.md"],
                  "path": files.get("reproducibility_checklist.md"), "name": "reproducibility_checklist.md"},
        "limitations": {"text": texts["limitations_and_gaps.md"],
                        "path": files.get("limitations_and_gaps.md"), "name": "limitations_and_gaps.md"},
        "changelog": {"text": texts["change_log.md"],
                      "path": files.get("change_log.md"), "name": "change_log.md"},
    }

    contract_fields = contract.get("output_contract") or {}
    plan_fields = plan.get("fields") if isinstance(plan.get("fields"), dict) else {}
    resolved, unresolved, field_manifest = {}, [], {}
    native_requests = {}
    for key, spec in contract_fields.items():
        kind, target = None, None
        override = plan_fields.get(key)
        if isinstance(override, str) and override in outputs:
            kind, target = "deliverable", override
        elif isinstance(override, dict) and isinstance(override.get("deliverable"), str):
            kind, target = "deliverable", override["deliverable"]
        if target is None:
            kind, target = resolve_field(key, spec)
        if kind == "native":
            native_requests[key] = target
            field_manifest[key] = {"deliverable": "native:" + target, "path": None}
        elif kind == "deliverable" and target and outputs.get(target):
            payload = outputs[target]
            if override and isinstance(override, dict) and isinstance(override.get("text"), str):
                resolved[key] = override["text"]
                field_manifest[key] = {"deliverable": target, "source": "output_plan.json"}
            else:
                resolved[key] = payload.get("text")
                field_manifest[key] = {"deliverable": target, "path": payload.get("path")}
        else:
            resolved[key] = None
            unresolved.append(key)
            field_manifest[key] = {"deliverable": None, "path": None}

    gaps = open_gaps
    uncertainty_by_id = {}

    def note(item):
        prev = uncertainty_by_id.get(item["id"])
        if prev is None or (item["kind"] == "conflict" and prev["kind"] != "conflict"):
            uncertainty_by_id[item["id"]] = item

    for key in unresolved:
        note({
            "id": "unresolved_contract_field_%s" % key,
            "kind": "partial",
            "statement": "output_contract field '%s' has no deliverable behind it in this run" % key,
            "resolve_by": "read the field's requirement in case.json, then set work/output_plan.json fields.%s" % key,
        })
    for g in gaps:
        note({
            "id": g.get("id"), "kind": "gap",
            "statement": g.get("what"),
            "resolve_by": g.get("resolve_by") or "author confirmation required",
        })
    if resolved_gaps:
        note({
            "id": "gaps_closed_by_draft",
            "kind": "observation",
            "statement": ("%d scan-time gap(s) are answered by the finished draft and are no longer "
                          "open: %s" % (len(resolved_gaps), ", ".join(str(g.get("id")) for g in resolved_gaps))),
            "resolve_by": "nothing to confirm; recorded so the open list is not read as the scan list",
        })
    for c in conflicts:
        note({
            "id": "conflict_%s" % c.get("parameter"), "kind": "conflict",
            "statement": c.get("question"), "eids": c.get("eids", []),
            "resolve_by": "author names the authoritative source",
        })
    for i, text in enumerate(previews["notes"]):
        note({"id": "preview_note_%d" % i, "kind": "assumption", "statement": text,
              "resolve_by": "install the renderer in the image, or accept the markdown source"})
    uncertainty = list(uncertainty_by_id.values())

    audit_verdict = audit.get("verdict") or "not_run"
    if args.checkpoint:
        status = "partial"
        status_detail = "material scan completed; final delivery is pending"
    elif not draft_text or not draft_text.strip():
        status = "failed"
        status_detail = "no nonempty draft was written to work/draft.md"
    elif unresolved:
        status = "partial"
        status_detail = "%d of %d contract fields were filled; missing: %s" % (
            len(contract_fields) - len(unresolved), len(contract_fields), ", ".join(unresolved))
    elif audit_verdict == "blocked":
        status = "partial"
        status_detail = "the draft or companion has blocking audit issues; see audit.json must_fix"
    elif audit_verdict == "not_run":
        status = "partial"
        status_detail = "audit is stale; rerun it on the current draft and ledger" if stale_audit else (
            "audit_draft.py has not been run on the draft yet")
    else:
        status = "success"
        status_detail = "every contract field was filled and the draft audit did not block"

    sources = []
    for it in w["inventory"].get("files", []):
        sources.append({
            "path": it.get("relpath"), "class": it.get("class"),
            "bytes": it.get("bytes"), "sha256": it.get("sha256"),
        })

    fact_source_map = [
        {"eid": r["eid"], "fact": r["name"], "value": r["display"],
         "locator": r["source_locator"], "confidence": r["confidence"], "status": r["status"],
         **{key: r[key] for key in ("source_sha256", "quote", "page", "line_start", "line_end", "quote_start", "quote_end", "context") if key in r}}
        for r in rows
    ]
    version_and_boundaries = {
        "materials_read": len(w["inventory"].get("files", [])),
        "evidence_rows": len(rows),
        "parameters_tabled": n_params,
        "open_questions": len(gaps) + len(conflicts),
        "audit_verdict": audit_verdict,
        "audit_counts": audit.get("counts", {}),
        "audit_inputs": {key: audit[key] for key in (
            "draft_sha256", "evidence_sha256", "pdf_source_sha256", "scanned_source_sha256", "companion_sha256", "document_eids") if key in audit} if audit else None,
        "claim_scope": audit.get("claim_scope", {}),
        "gaps_open": len(open_gaps),
        "gaps_closed_by_draft": [str(g.get("id")) for g in resolved_gaps],
        "conflicts": conflicts,
        "recorded_overrides": w["conflicts"].get("overrides", []),
        "same_file_variants": w["conflicts"].get("same_file_variants", []),
        "limitations": [
            "A value present in a config file is what the code would use by default; it is not "
            "proof the run used it. Explicit log overrides describe that execution. "
            "Unexplained disagreements remain open.",
            "Parameters that no file records are absent from the table and appear in "
            "open_questions.md. The section marks those spots TO-CONFIRM instead of filling them.",
            "Prose sentences extracted from a paper are evidence for wording, not for a "
            "machine-checked value; they carry confidence 'low'.",
        ],
    }
    change_log = {
        "steps": [s["what"] for s in run_meta["steps"]],
        "artifact": files.get("change_log.md"),
        "revisions_forced_by_audit": audit.get("must_fix", []),
    }
    artifacts_rel = {name: os.path.relpath(p, args.out).replace(os.sep, "/") for name, p in files.items()}

    native_values = {
        "case_id": case_id,
        "status": status,
        "sources": sources,
        "uncertainty": uncertainty,
        "change_log": change_log,
        "fact_source_map": fact_source_map,
        "version_and_boundaries": version_and_boundaries,
        "artifacts": artifacts_rel,
        "previews": previews,
    }
    for key, nat_key in native_requests.items():
        resolved[key] = native_values.get(nat_key)

    result = {
        "case_id": case_id,
        "skill": {"name": "methods-experiments-writer", "version": SKILL_VERSION},
        "status": status,
        "status_detail": status_detail,
        "language": lang,
        "generated_at": utcnow(),
        "outputs": resolved,
        "output_contract_source": contract.get("output_contract_source"),
        "field_manifest": field_manifest,
        "target_artifacts": {name: {"path": p, "sha256": L.sha256_file(p), "bytes": os.path.getsize(p)}
                             for name, p in files.items()},
        "fact_source_map": fact_source_map,
        "version_and_boundaries": version_and_boundaries,
        "sources": sources,
        "uncertainty": uncertainty,
        "change_log": change_log,
        "previews": previews,
        "artifacts": artifacts_rel,
    }
    for key, val in resolved.items():
        if key not in result:
            result[key] = val

    issues = validate_delivery(result, contract, args.out)
    if stale_audit:
        issues.append({"stage": "audit", "kind": "stale_audit",
                       "message": "draft, companion, evidence or cited PDF changed after the last audit"})
    if audit_verdict == "blocked":
        issues.extend({"stage": "audit", "kind": "audit_blocked", "file": "audit.json", "message": item}
                      for item in audit.get("blocking_issues", audit.get("must_fix", [])))
    if issues and status == "success":
        status = result["status"] = "partial"
        result["status_detail"] = "delivery validation found missing or inconsistent output"
    if "status" in native_requests:
        resolved["status"] = status
    result["execution"] = {
        "stage": "checkpoint" if args.checkpoint else (
            "audit" if stale_audit or audit_verdict == "blocked" else "validate" if issues else "complete"),
        "state": "completed" if status == "success" else "partial",
        "completed_stages": ["initialize", "scan"] + (["audit"] if audit else []) + ([] if args.checkpoint else ["emit", "validate"]),
        "issues": issues,
    }

    result_path = os.path.join(args.out, "result.json")
    save_result(args.out, result)

    extra_written = set()
    if not args.only_contract:
        manifest = {
            "schema": "mew-output-manifest/v1",
            "case_id": case_id,
            "generated_at": result["generated_at"],
            "files": [{"path": os.path.relpath(p, args.out).replace(os.sep, "/"),
                       "bytes": os.path.getsize(p), "sha256": L.sha256_file(p)}
                      for p in sorted(set(files.values()) | extra_written | {result_path})],
        }
        L.write_json(os.path.join(args.out, "manifest.json"), manifest)
        extra_written.add(os.path.join(args.out, "manifest.json"))

    print(json.dumps({
        "status": status,
        "case_id": case_id,
        "result_json": result_path,
        "contract_fields_filled": len(contract_fields) - len(unresolved),
        "contract_fields_total": len(contract_fields),
        "unresolved_fields": unresolved,
        "audit_verdict": audit_verdict,
        "files": sorted(os.path.relpath(p, args.out).replace(os.sep, "/")
                        for p in set(files.values()) | extra_written | {result_path}),
    }, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
