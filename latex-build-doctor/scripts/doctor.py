#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
doctor — LaTeX build doctor: diagnose, repair, verify, and record a reproducible build.

Run it to diagnose a failed build, or with --max-iter 0 to verify an edited project:

    python3 scripts/doctor.py --input /input --out /app/output --work /app/work

It will (1) find the project and its main file, (2) audit the sources statically, (3) build
with the right engine and bibliography backend, (4) read the log past the first error to the
root causes, (5) apply one minimal patch at a time and verify it in a fresh build,
(6) write the repaired sources, the PDF, the diffs, the
reproducibility record, and result.json.

Nothing here paraphrases the author's text: patches are limited to declarations, delimiters
and escapes, and every patch that removes content is refused by the guard in texlib.
"""

import argparse
import json
import math
import os
import re
import shutil
import sys
import time
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import texlib as T
import checks as C
from build_workspace import build_scratch, has_pdf, stage_sources
import delivery

SKILL_NAME = "latex-build-doctor"
SKILL_VERSION = "1.3.6"
DEFAULT_BUDGET_S = 420.0


# --------------------------------------------------------------------------------------
# input discovery
# --------------------------------------------------------------------------------------

def load_case(input_dir):
    """Read case.json/task.md with tolerant key names. Missing files are reported, not fatal."""
    info = {"case_json": None, "case": {}, "task": None, "task_files": [], "notes": []}
    cj = os.path.join(input_dir, "case.json")
    if os.path.isfile(cj):
        try:
            raw, enc = T.read_text(cj)
            parsed = json.loads(raw)
            if (isinstance(parsed, dict) and isinstance(parsed.get("content"), dict)
                    and "case_id" not in parsed and "output_contract" not in parsed):
                parsed = parsed["content"]
            info["case"] = parsed if isinstance(parsed, dict) else {}
            info["case_json"] = cj
            info["case_encoding"] = enc
        except Exception as exc:  # noqa: BLE001
            info["notes"].append("case.json unreadable: %s" % exc)
    else:
        for name in ("case.json", "case.yaml", "case.yml"):
            p = os.path.join(input_dir, name)
            if os.path.isfile(p):
                info["notes"].append("found %s; only JSON is parsed" % name)
    seen_task = set()
    for name in ("task.md", "task.txt", "TASK.md", "instruction.md", "prompt.md"):
        p = os.path.join(input_dir, name)
        if os.path.isfile(p):
            rp = os.path.realpath(p)
            if rp not in seen_task:
                seen_task.add(rp)
                info["task_files"].append(p)
    if info["task_files"]:
        info["task"] = T.read_text(info["task_files"][0])[0]
    if not info["task"]:
        for k in ("task", "instruction", "prompt", "question"):
            if isinstance(info["case"], dict) and info["case"].get(k):
                info["task"] = str(info["case"][k])
                info["notes"].append("task text taken from case.json:%s" % k)
                break
    return info


def _extract_case_paths(val):
    paths = []
    if isinstance(val, str) and val.strip():
        paths.append(val.strip())
    elif isinstance(val, dict):
        for k in ("local_path", "path", "file", "dir", "directory", "name"):
            v = val.get(k)
            if isinstance(v, str) and v.strip():
                paths.append(v.strip())
                break
    elif isinstance(val, list):
        for item in val:
            paths.extend(_extract_case_paths(item))
    return paths


def _narrow_project_dir(root_dir, exclude_paths=()):
    """Narrow a wrapper directory (e.g. /input) to its single common source subdirectory."""
    proj = T.discover(root_dir, exclude_paths=exclude_paths)
    if not proj.tex_files():
        return None
    src_files = [
        f for f in proj.files
        if f.lower().endswith((".tex", ".ltx", ".bib", ".cls", ".sty"))
    ]
    if src_files and all("/" in f for f in src_files):
        dirs = [os.path.dirname(f) for f in src_files]
        common = os.path.commonpath(dirs).replace("\\", "/")
        if common and common != "." and os.path.isdir(os.path.join(root_dir, common)):
            return os.path.abspath(os.path.join(root_dir, common)), common
    return proj.root, None


def find_project(input_dir, case, exclude_paths=()):
    """Locate the LaTeX project: an explicit path in case.json, else the first tree with .tex."""
    candidates = []
    if isinstance(case, dict):
        for key in ("project", "project_dir", "source_dir", "tex_dir", "root", "path",
                    "manuscript", "manuscript_dir", "files", "materials", "inputs",
                    "attachments", "documents"):
            val = case.get(key)
            for raw in _extract_case_paths(val):
                p = raw if os.path.isabs(raw) else os.path.join(input_dir, raw)
                candidates.append(p)
    candidates.append(input_dir)
    excluded = {os.path.realpath(path) for path in exclude_paths}
    for p in candidates:
        if os.path.realpath(p) in excluded:
            continue
        if os.path.isfile(p) and p.lower().endswith((".tex", ".ltx")):
            return os.path.dirname(os.path.abspath(p)), "case.json points at a single .tex file"
        if os.path.isdir(p):
            narrowed = _narrow_project_dir(p, exclude_paths=excluded)
            if narrowed:
                found_root, common = narrowed
                if os.path.realpath(p) == os.path.realpath(input_dir) and common:
                    return found_root, "narrowed to common source subdirectory %s" % common
                return os.path.abspath(p), "directory contains .tex sources"
    return None, "no .tex file found under %s" % input_dir


# --------------------------------------------------------------------------------------
# patch planning
# --------------------------------------------------------------------------------------

def _statement_end_line(lines, start_idx):
    """Find the ending 1-based line of a possibly multi-line \\usepackage[...]{...} command."""
    b_depth = 0
    c_depth = 0
    seen_brace = False
    for idx in range(start_idx, len(lines)):
        line = lines[idx]
        i = 0
        while i < len(line):
            ch = line[i]
            if ch == "\\":
                i += 2
                continue
            if ch == "[" and not seen_brace and c_depth == 0:
                b_depth += 1
            elif ch == "]" and not seen_brace and c_depth == 0 and b_depth > 0:
                b_depth -= 1
            elif ch == "{" and b_depth == 0:
                c_depth += 1
                seen_brace = True
            elif ch == "}" and c_depth > 0:
                c_depth -= 1
                if c_depth == 0 and seen_brace:
                    return idx + 1
            i += 1
        if seen_brace and c_depth == 0:
            return idx + 1
    return start_idx + 1


def preamble_insert_line(proj, package=None):
    """Return (line, op) where a new \\usepackage belongs inside the preamble."""
    try:
        text = T.strip_comments(proj.text(proj.main))
    except OSError:
        return 2, "insert_after"
    lines = text.split("\n")
    last_pkg_end = None
    docclass = None
    hyperref_start = None
    hyperref_end = None
    for idx, line in enumerate(lines, 1):
        if re.search(r"\\begin\s*\{document\}", line):
            break
        if re.search(r"\\documentclass", line) and docclass is None:
            docclass = idx
        pm = re.search(r"\\(?:usepackage|RequirePackage)\b", line)
        if pm:
            end_ln = _statement_end_line(lines, idx - 1)
            last_pkg_end = max(last_pkg_end or 0, end_ln)
            stmt = "\n".join(lines[idx - 1:end_ln])
            if re.search(r"\{[^}]*\bhyperref\b[^}]*\}", stmt):
                hyperref_start = idx
                hyperref_end = end_ln
    if package == "cleveref" and hyperref_end:
        return hyperref_end, "insert_after"
    if (package and package not in ("hyperref", "cleveref", "glossaries", "glossaries-extra")
            and hyperref_start and last_pkg_end and last_pkg_end >= hyperref_start):
        return hyperref_start, "insert_before"
    if last_pkg_end:
        return last_pkg_end, "insert_after"
    if docclass:
        return docclass, "insert_after"
    return 1, "insert_after"


def already_loaded(proj, package):
    for p in proj.packages:
        if p["name"] == package:
            return True
    return False


def plan_missing_package(proj, diag, package, engines):
    """Build a \\usepackage patch, but only after asking the TeX distribution whether it exists."""
    if not package:
        return None, "no package could be attributed to this error"
    if already_loaded(proj, package):
        return None, "%s is already loaded, so loading it again would not help" % package
    kq = {"checked": False, "found": None}
    if engines and engines.get("kpsewhich", {}).get("available"):
        kq = T.kpsewhich(package + ".sty")
    line, op = preamble_insert_line(proj, package=package)
    patch = T.Patch(
        rule="R-ADD-PACKAGE", file=proj.main, op=op, line=line,
        old=None, new="\\usepackage{%s}" % package,
        reason="%s is required by %s and is not loaded" % (package, diag.rule),
        diag_id=diag.id, confidence="high" if kq.get("found") else "medium",
        risk="low")
    if kq.get("checked") and not kq.get("found"):
        return None, ("%s.sty is not installed in this TeX distribution (kpsewhich found nothing). "
                      "Adding \\usepackage would fail again; the environment needs "
                      "`tlmgr install %s`." % (package, package))
    return patch, "ok"


def _brace_patch_for_file(rel, path, diag):
    text, _ = T.read_text(path)
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    depth, unclosed = T.brace_balance(text)
    if depth > 0 and unclosed:
        line, _off, _snippet = unclosed[0]
        lines = text.split("\n")
        target = lines[line - 1]
        code = T.strip_comments(target).rstrip()
        # A later line, including one starting with a macro, may continue the argument.
        # Infer its end only for simple text before a closing environment or EOF.
        simple_arg = re.fullmatch(
            r"\s*\\(?:caption|chapter|section|subsection|subsubsection|paragraph|title|author|textbf|emph)"
            r"\*?(?:\[[^][{}]*\])?\s*\{(?:[^{}\\]|\\[%&#_{}$])+", code)
        following = ""
        for raw in lines[line:]:
            following = T.strip_comments(raw).strip()
            if following and not re.fullmatch(r"\\label\s*\{[^{}]+\}", following):
                break
            following = ""
        if depth != 1 or not simple_arg or (following and not re.fullmatch(r"\\end\s*\{[^{}]+\}", following)):
            return None, ("unclosed brace at %s:%d; inspect the full argument and place its "
                          "closing brace at the intended end" % (rel, line))
        new = target[:len(code)] + "}" + target[len(code):]
        return T.Patch(
            rule="R-CLOSE-BRACE", file=rel, op="replace_line", line=line,
            old=target, new=new,
            reason="the first brace that is never closed in this file opens on line %d; TeX only "
                   "reports the symptom at end of file" % line,
            diag_id=diag.id, confidence="high", risk="medium"), "ok"
    if depth < 0:
        extra = brace_extra_closes(text)
        if extra:
            line = extra[0]
            lines = text.split("\n")
            target = lines[line - 1]
            idx = _last_unescaped_close(target)
            if idx >= 0:
                new = target[:idx] + target[idx + 1:]
                return T.Patch(
                    rule="R-REMOVE-EXTRA-BRACE", file=rel, op="replace_line", line=line,
                    old=target, new=new,
                    reason="this '}' closes a group that was never opened",
                    diag_id=diag.id, confidence="medium", risk="medium"), "ok"
    return None, None


def plan_brace_repair(proj, diag, tree_dir):
    """Turn 'File ended while scanning' into the brace that is actually missing."""
    rel = diag.file or proj.main
    path = os.path.join(tree_dir, rel.replace("/", os.sep))
    if not os.path.isfile(path):
        return None, "cannot locate %s in the working tree" % rel
    patch, status = _brace_patch_for_file(rel, path, diag)
    if patch or status:
        return patch, status
    # When TeX reports EOF at an \input{child} line in main.tex, check the included child file(s)
    cand_rels = []
    src_line = (diag.context or {}).get("source_line") or ""
    inc_m = T.INCLUDE_RE.search(src_line)
    if inc_m:
        requested = inc_m.group("braced") or inc_m.group("bare") or ""
        resolved = proj.resolve_include(requested, rel)
        if resolved:
            cand_rels.append(resolved)
    for child in proj.includes.get(rel, []) + proj.tex_files():
        if child != rel and child not in cand_rels:
            cand_rels.append(child)
    for cand_rel in cand_rels:
        cand_path = os.path.join(tree_dir, cand_rel.replace("/", os.sep))
        if not os.path.isfile(cand_path):
            continue
        cpatch, cstatus = _brace_patch_for_file(cand_rel, cand_path, diag)
        if cpatch or cstatus:
            return cpatch, cstatus
    return None, "no unbalanced brace found in %s, so the cause is elsewhere" % rel


def brace_extra_closes(text):
    """Lines on which a '}' had no opening brace."""
    src = T.strip_comments(T.mask_verbatim(text))
    stack = 0
    line = 1
    out = []
    i = 0
    while i < len(src):
        ch = src[i]
        if ch == "\n":
            line += 1
        elif ch == "\\":
            i += 2
            continue
        elif ch == "{":
            stack += 1
        elif ch == "}":
            if stack:
                stack -= 1
            else:
                out.append(line)
        i += 1
    return out


def _last_unescaped_close(line):
    idx = -1
    i = 0
    while i < len(line):
        if line[i] == "\\":
            i += 2
            continue
        if line[i] == "}":
            idx = i
        i += 1
    return idx


MATH_ONLY_MACROS = (
    "alpha", "beta", "gamma", "delta", "epsilon", "varepsilon", "zeta", "eta", "theta",
    "vartheta", "iota", "kappa", "lambda", "mu", "nu", "xi", "pi", "varpi", "rho",
    "varrho", "sigma", "varsigma", "tau", "upsilon", "phi", "varphi", "chi", "psi", "omega",
    "Gamma", "Delta", "Theta", "Lambda", "Xi", "Pi", "Sigma", "Upsilon", "Phi", "Psi", "Omega",
    "partial", "nabla", "infty", "sum", "prod", "int", "oint", "frac", "dfrac", "tfrac", "sqrt",
    "pm", "mp", "times", "cdot", "div", "leq", "geq", "neq", "approx", "equiv", "sim", "simeq",
    "propto", "to", "rightarrow", "leftarrow", "Rightarrow", "Leftarrow", "leftrightarrow",
    "in", "notin", "subset", "subseteq", "cup", "cap", "forall", "exists",
    "vec", "hat", "bar", "tilde", "dot", "ddot", "mathbb", "mathcal", "mathbf", "mathrm",
)
MATHISH_RE = re.compile(
    r"(?:[A-Za-z0-9\}\]]\s*[_^]\s*(?:\{[^{}]*\}|[A-Za-z0-9]))|"
    r"(?:\\(?:" + "|".join(MATH_ONLY_MACROS) + r")\b(?:\s*[_^]\s*(?:\{[^{}]*\}|[A-Za-z0-9]))?)"
)
ALIGN_TABLE_ENVS = {
    "tabular", "tabular*", "tabularx", "longtable", "tabu", "longtabu", "array", "supertabular",
    "align", "align*", "aligned", "alignedat", "alignat", "alignat*", "flalign", "flalign*",
    "gather", "gather*", "split", "cases", "matrix", "pmatrix", "bmatrix", "vmatrix", "Bmatrix",
    "smallmatrix", "eqnarray", "eqnarray*",
}


def plan_math_shift(proj, diag, tree_dir):
    """Wrap the math-looking run on the reported line in $...$ (only if the line has no $)."""
    rel = diag.file or proj.main
    path = os.path.join(tree_dir, rel.replace("/", os.sep))
    if not os.path.isfile(path) or not diag.line:
        return None, "no line to repair"
    text, _ = T.read_text(path)
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    lines = text.split("\n")
    if diag.line - 1 >= len(lines):
        return None, "line out of range"
    target = lines[diag.line - 1]
    if "$" in T.strip_comments(target):
        return None, "the line already has math delimiters; the imbalance is elsewhere"
    stripped = T.strip_comments(target)
    m = MATHISH_RE.search(stripped)
    if not m:
        return None, "no math-only token found on the reported line"
    start, end = m.start(), m.end()
    while start > 0 and stripped[start - 1] not in " \t({\n":
        start -= 1
    new = target[:start] + "$" + target[start:end] + "$" + target[end:]
    if new == target:
        return None, "no change"
    return T.Patch(rule="R-WRAP-MATH", file=rel, op="replace_line", line=diag.line,
                   old=target, new=new,
                   reason="math-only material on this line is outside math mode",
                   diag_id=diag.id, confidence="low", risk="medium"), "ok"


def _enclosing_align_env(text, line_no):
    """Return the enclosing table/align environment name at 1-based line_no, or None."""
    src = T.strip_comments(T.mask_verbatim(text))
    lines = src.split("\n")
    prefix = "\n".join(lines[:max(0, min(line_no, len(lines)))])
    stack = []
    for m in re.finditer(r"\\(begin|end)\s*\{([^}]+)\}", prefix):
        kind, env = m.group(1), m.group(2).strip()
        if kind == "begin":
            stack.append(env)
        elif stack:
            for k in range(len(stack) - 1, -1, -1):
                if stack[k] == env:
                    del stack[k:]
                    break
    for env in reversed(stack):
        if env in ALIGN_TABLE_ENVS:
            return env
    return None


def plan_alignment_tab(proj, diag, tree_dir):
    """Escape a stray '&' when the reported line is not inside a tabular/align environment."""
    rel = diag.file or proj.main
    path = os.path.join(tree_dir, rel.replace("/", os.sep))
    if not os.path.isfile(path) or not diag.line:
        return None, "no line to repair"
    text, _ = T.read_text(path)
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    lines = text.split("\n")
    if diag.line - 1 >= len(lines):
        return None, "line out of range"
    enclosing = _enclosing_align_env(text, diag.line)
    if enclosing:
        return None, "line %d is inside a %s environment; the '&' may be a legitimate alignment tab" % (
            diag.line, enclosing
        )
    target = lines[diag.line - 1]
    active_line = T.strip_comments(T.mask_verbatim(text)).split("\n")[diag.line - 1]
    envs = re.findall(r"\\(?:begin|end)\s*\{([^}]+)\}", active_line)
    if any(env in ALIGN_TABLE_ENVS for env in envs) or re.search(r"\\[A-Za-z@]*(?:align|tabular)[A-Za-z@]*", active_line):
        return None, "the '&' may be a legitimate alignment tab; hand this to a human"
    m = re.search(r"(?<!\\)&", active_line)
    if not m:
        return None, "no unescaped '&' on the reported line"
    new = target[:m.start()] + "\\&" + target[m.start() + 1:]
    return T.Patch(rule="R-ESCAPE-AMP", file=rel, op="replace_line", line=diag.line,
                   old=target, new=new,
                   reason="'&' outside a table is an alignment tab to TeX; the literal character "
                          "needs \\&",
                   diag_id=diag.id, confidence="medium", risk="low"), "ok"


def plan_repairs(proj, diags, tree_dir, engines):
    """Ordered (patch, note) candidates for the current diagnostic set."""
    plans = []
    live = [d for d in diags if d.cascade_parent is None]
    live.sort(key=lambda d: (d.fix_order if d.fix_order is not None else 99))
    for d in live:
        if d.rule in ("E-MISSING-PKG", "E-UNDEFINED-CS", "E-ENV-UNDEFINED"):
            rc = d.root_cause or {}
            pkg = rc.get("package")
            patch, why = plan_missing_package(proj, d, pkg, engines)
            if patch:
                plans.append((patch, "add \\usepackage{%s} for %s" % (pkg, d.id)))
            else:
                plans.append((None, "UNRESOLVED %s: %s" % (d.id, why)))
        elif d.rule in ("E-FILE-ENDED-SCANNING", "E-EXTRA-CLOSE-BRACE",
                        "E-RUNAWAY-ARGUMENT"):
            patch, why = plan_brace_repair(proj, d, tree_dir)
            if patch:
                plans.append((patch, "%s: %s" % (patch.rule, d.id)))
            else:
                plans.append((None, "UNRESOLVED %s: %s" % (d.id, why)))
        elif d.rule == "E-MATH-MODE":
            patch, why = plan_math_shift(proj, d, tree_dir)
            if patch:
                plans.append((patch, "wrap math on line %s" % patch.line))
            else:
                plans.append((None, "UNRESOLVED %s: %s" % (d.id, why)))
        elif d.rule == "E-ALIGNMENT-TAB":
            patch, why = plan_alignment_tab(proj, d, tree_dir)
            if patch:
                plans.append((patch, "escape & on line %s" % patch.line))
            else:
                plans.append((None, "UNRESOLVED %s: %s" % (d.id, why)))
        elif d.rule == "E-BIB-MISSING":
            plans.append((None, "BUILD-PLAN %s: the bibliography backend has to run before the "
                                "next engine pass" % d.id))
        elif d.rule == "E-FONT-NOT-FOUND":
            plans.append((None, "UNRESOLVED %s: font is not installed in this image; this is an "
                                "environment gap, not a source defect" % d.id))
        elif d.rule == "E-MISSING-CLASS":
            plans.append((None, "UNRESOLVED %s: the class file is missing from the image and from "
                                "the project; substituting a standard class would change the "
                                "template, so this needs a human decision" % d.id))
        elif d.rule == "E-CAPACITY":
            plans.append((None, "UNRESOLVED %s: resource exhaustion usually means macro recursion; "
                                "the reported line is not the cause" % d.id))
    return plans


# --------------------------------------------------------------------------------------
# build driver
# --------------------------------------------------------------------------------------

BLOCKING_SEVERITIES = {"error", "fatal", "capacity", "missing-file", "font", "bib"}


def blockers(diags):
    return [d for d in diags if d.cascade_parent is None and d.severity in BLOCKING_SEVERITIES]


def verify_repair(patch, before, report, after):
    if not report["checked"]:
        return False, "validation did not finish with a fresh TeX log and a usable result"
    target = next((d for d in blockers(before) if d.id == patch.diag_id), None)
    if not target:
        return False, "the patch has no baseline compiler error to verify"

    def previous_line(diag):
        if diag.file != patch.file or diag.line is None:
            return diag.line
        shift_from = patch.line + (patch.op == "insert_after")
        if patch.op in ("insert_before", "insert_after") and diag.line >= shift_from:
            return diag.line - len(patch.new.splitlines())
        return diag.line

    def matches(new, old):
        return (new.signature() == old.signature() and previous_line(new) == old.line)

    current = blockers(after)
    if any(matches(d, target) for d in current):
        return False, "the targeted compiler error is still present"
    newly_reported = [d for d in current if not any(matches(d, old) for old in blockers(before))]
    if report["success"] and not current:
        return True, "the targeted error disappeared and the build produced a fresh PDF"
    if not current:
        return False, "the build did not produce a usable PDF or a diagnosed compiler error"
    if not newly_reported:
        return True, "the targeted error disappeared without adding another blocker"
    if (len(newly_reported) == 1 and len(current) <= len(blockers(before))
            and target.source == newly_reported[0].source == "log"
            and target.file and newly_reported[0].file
            and newly_reported[0].severity in ("error", "missing-file", "font")):
        cur = newly_reported[0]
        added_pkg_failed = (
            patch.rule == "R-ADD-PACKAGE" and patch.new
            and any(pkg in (cur.message or "")
                    for pkg in re.findall(r"\\usepackage\{([^}]+)\}", patch.new))
        )
        same_line_progress = (
            target.file == cur.file and target.line and cur.line
            and previous_line(cur) == target.line and cur.rule != target.rule
            and not added_pkg_failed
        )
        later_line_progress = (
            target.file == cur.file and target.line and cur.line
            and previous_line(cur) > target.line and cur.severity == "error"
            and not added_pkg_failed
        )
        near_patch = (
            cur.file == patch.file and cur.line is not None and patch.line is not None
            and abs(previous_line(cur) - patch.line) <= 2
        )
        cross_file_progress = (
            target.file != cur.file and not near_patch and not added_pkg_failed
        )
        if same_line_progress or later_line_progress or cross_file_progress:
            return True, "TeX passed the original failure and reached a later source error"
    return False, "validation reported a new blocker without evidence of progress past the target"


class Builder:
    """Build each source state in a fresh copy and keep the logs for that state."""

    def __init__(self, tree, backend, engines, log_dir, budget_s, has_bib_sources=True):
        self.tree = Path(tree)
        self.backend = backend
        self.engines = engines
        self.log_dir = Path(log_dir)
        self.deadline = time.monotonic() + budget_s
        self.has_bib_sources = has_bib_sources
        self.runs = []
        self.log_dir.mkdir(parents=True, exist_ok=True)

    def build(self, plan, label):
        report = {"passes": [], "commands": [], "step_results": [], "bib": None, "stats": {},
                  "timed_out": False, "checked": False, "success": False, "pdf": None}
        with build_scratch(self.log_dir.parent, "tex-") as temporary:
            directory = Path(temporary) / "sources"
            stage_sources(self.tree, directory, plan["job"], self.backend,
                          has_bib_sources=self.has_bib_sources)
            diags = self.run_plan(directory, plan, label, report)
            pdf = directory / (plan["job"] + ".pdf")
            if (report["checked"] and not blockers(diags)
                    and report["passes"] and report["passes"][-1]["returncode"] == 0
                    and has_pdf(pdf)):
                report["pdf"] = self.log_dir.parent / (label + ".pdf")
                shutil.copyfile(pdf, report["pdf"])
                report["success"] = True
            if report["checked"] and not report["success"] and not blockers(diags):
                report["checked"] = False
        return report, diags

    def run_plan(self, directory, plan, label, report):
        job = plan["job"]
        log_path = directory / (job + ".log")
        env = T.tex_subprocess_env(str(directory), plan.get("main_tex") or "")
        diags, bib_diags = [], []
        for idx, step in enumerate(plan["steps"], 1):
            tool = step["tool"]
            is_bib = tool in ("bibtex", "biber")
            remaining = self.deadline - time.monotonic()
            if remaining <= 0:
                report["timed_out"] = True
                report["checked"] = False
                break
            if not self.engines.get(tool, {}).get("available"):
                if is_bib:
                    report["bib"] = {"skipped": True, "returncode": 127, "cmd": tool,
                                     "reason": "%s is not installed" % tool}
                    d = T.Diag("warning", "%s is not installed; bibliography pass skipped" % tool,
                               None, None, [], source="bib")
                    d.rule = "W-BIB-TOOL-MISSING"
                    bib_diags.append(d)
                    continue
                report["bib"] = {"skipped": True, "reason": "%s is not installed" % tool}
                report["checked"] = False
                break
            if not is_bib:
                log_path.unlink(missing_ok=True)
                (directory / (job + ".pdf")).unlink(missing_ok=True)
            command = [tool, *step["args"]]
            res = (
                T.run_command(command, str(directory), timeout=remaining, env=env)
                if env is not None
                else T.run_command(command, str(directory), timeout=remaining)
            )
            self.runs.append(res)
            report["commands"].append(res["cmd"])
            log_file = self.log_dir / ("pass-%s-%d.log" % (label, idx))
            report["step_results"].append({"command": res["cmd"], "exit": res["returncode"],
                                          "log": "build/" + log_file.name})
            console = res.get("output") or ""
            if is_bib:
                report["bib"] = res
                bib_diags = (_parse_biber_log(console) if tool == "biber"
                             else T.parse_bibtex_log(console, str(directory)))
                T.write_text(log_file, console)
            else:
                transcript = T.read_text(log_path)[0] if log_path.is_file() else ""
                T.write_text(log_file, transcript + "\n--- command output ---\n" + console)
                report["passes"].append(res)
                report["stats"] = T.parse_log_stats(transcript)
                report["packages"] = T.parse_listfiles(transcript)
                diags = T.annotate(T.parse_log(transcript or console, str(directory)))
                needs_rerun = bool(re.search(
                    r"Rerun to get cross-references right|Label\(s\) may have changed|"
                    r"Table widths have changed|Please rerun LaTeX", transcript, re.IGNORECASE))
                if needs_rerun:
                    rerun = T.Diag("warning", "TeX requests another pass to settle references or table widths",
                                   None, None, [line for line in transcript.splitlines()
                                                if re.search(r"rerun|changed", line, re.IGNORECASE)][:4])
                    rerun.rule = "W-RERUN"
                    diags.append(rerun)
                if (needs_rerun and tool != "latexmk" and idx == len(plan["steps"])
                        and res["returncode"] == 0
                        and sum(s["tool"] not in ("bibtex", "biber") for s in plan["steps"]) < 6):
                    plan["steps"].append(dict(step))
                report["checked"] = bool(transcript and
                    (res["returncode"] == 0 or blockers(diags)))
            if res.get("timed_out") or res.get("missing") or res.get("error"):
                report["timed_out"] = bool(res.get("timed_out"))
                report["checked"] = False
                break
            if res["returncode"] != 0:
                if is_bib:
                    report["checked"] = False
                break
        return T.annotate(diags + bib_diags)


def _parse_biber_log(text):
    """Biber prefixes every line with a counter and the emitting module, e.g.
    `[44] Biber.pm:4609> WARN - ...`; the level and message are the only stable parts."""
    diags = []
    for line in text.split("\n"):
        s = line.strip()
        m = re.match(r"^(?:\[\d+\]\s+\S+>\s*)?(WARN|ERROR)\s+-\s+(.*)$", s)
        if not m:
            continue
        kind = "error" if m.group(1) == "ERROR" else "warning"
        d = T.Diag(kind, m.group(2), None, None, [s], source="biber")
        d.rule = "E-BIB-BIBER" if kind == "error" else "W-BIB-BIBER"
        diags.append(d)
    return diags


# --------------------------------------------------------------------------------------
# preview rendering
# --------------------------------------------------------------------------------------

PREVIEW_TOOLS = ("pdftoppm", "mutool", "magick", "gs")


def preview_command(tool, pdf, stem, page=None):
    filename = stem + ("-%d.png" % page if page else "-%d.png")
    if tool == "pdftoppm":
        flags = ["-f", str(page), "-l", str(page), "-singlefile"] if page else []
        return [tool, "-png", "-r", "110", *flags, pdf, stem + ("-%d" % page if page else "")]
    if tool == "mutool":
        return [tool, "draw", "-o", filename, "-r", "110", pdf, *([str(page)] if page else [])]
    if tool == "magick":
        return [tool, "-density", "110", pdf + ("[%d]" % (page - 1) if page else ""),
                "-scene", "1", filename]
    flags = ["-dFirstPage=%d" % page, "-dLastPage=%d" % page] if page else []
    return [tool, "-dNOPAUSE", "-dBATCH", "-sDEVICE=png16m", "-r110", *flags,
            "-sOutputFile=" + filename, pdf]


def parse_preview_pages(value):
    if value == "all":
        return None
    pages = set()
    for span in value.split(","):
        match = re.fullmatch(r"([1-9]\d*)(?:-([1-9]\d*))?", span.strip())
        if not match:
            raise argparse.ArgumentTypeError("use all, or positive page numbers such as 2,4-6")
        first = int(match[1])
        last = int(match[2] or match[1])
        if last < first or last > 10000:
            raise argparse.ArgumentTypeError("page ranges must increase and end at or below 10000")
        pages.update(range(first, last + 1))
    return sorted(pages)


def render_previews(pdf_path, out_dir, pages=None, page_count=None):
    """Render every requested page, recording coverage and renderer failures."""
    if not os.path.isfile(pdf_path):
        return {"rendered": False, "reason": "no PDF produced", "pages": []}
    requested = pages if pages is not None else list(range(1, page_count + 1)) if page_count else None
    if requested and page_count and requested[-1] > page_count:
        return {"rendered": False, "pages": [], "reason": "requested page exceeds PDF page count"}
    os.makedirs(out_dir, exist_ok=True)
    failures = []
    for tool in PREVIEW_TOOLS:
        if not T._which(tool):
            continue
        with build_scratch(out_dir, "preview-") as temporary:
            stem = os.path.join(temporary, "page")
            for page in pages if pages is not None else [None]:
                res = T.run_command(preview_command(tool, pdf_path, stem, page),
                                    os.path.dirname(pdf_path), timeout=120)
                if res.get("returncode") != 0:
                    failures.append("%s returned %s" % (tool, res.get("returncode")))
                    break
            else:
                images = {}
                for path in Path(temporary).glob("page-*.png"):
                    match = re.fullmatch(r"page-(\d+)\.png", path.name)
                    if match:
                        images[int(match[1])] = path
                if images and (requested is None or set(requested).issubset(images)):
                    ordered = requested or sorted(images)
                    exported = []
                    for page in ordered:
                        target = Path(out_dir) / ("page-%d.png" % page)
                        shutil.copyfile(images[page], target)
                        exported.append(str(target))
                    return {"rendered": True, "tool": tool, "files": exported,
                            "pages": ordered, "requested_pages": requested, "total_pages": page_count}
                failures.append("%s did not render every requested page" % tool)
    try:
        import pymupdf
    except ImportError:
        try:
            import fitz as pymupdf
        except ImportError:
            pymupdf = None
    if pymupdf is not None:
        try:
            with pymupdf.open(pdf_path) as document:
                requested = pages if pages is not None else list(range(1, document.page_count + 1))
                if any(page > document.page_count for page in requested):
                    raise ValueError("requested page exceeds PDF page count")
                exported = []
                for page in requested:
                    target = Path(out_dir) / ("page-%d.png" % page)
                    document[page - 1].get_pixmap(dpi=110).save(target)
                    exported.append(str(target))
                return {"rendered": True, "tool": "pymupdf", "files": exported,
                        "pages": requested, "requested_pages": requested, "total_pages": document.page_count}
        except Exception as exc:
            failures.append("pymupdf: %s" % exc)
    return {"rendered": False, "pages": [], "requested_pages": requested,
            "reason": "; ".join(failures) or "no supported PDF rasteriser available"}


# --------------------------------------------------------------------------------------
# result.json assembly
# --------------------------------------------------------------------------------------

CONTRACT_META_KEYS = {
    "$schema", "$id", "$defs", "definitions", "type", "properties",
    "required", "required_fields", "fields", "schema", "description",
    "title", "additionalProperties", "artifacts",
}
FILE_SPEC_TYPES = {"file", "path", "file-path", "filepath", "artifact"}

CONTRACT_SYNONYMS = {
    "case_id": "case_id",
    "status": "status",
    "status_reason": "status_reason",
    "diagnostics": "diagnostics",
    "errors": "diagnostics",
    "root_causes": "diagnostics",
    "issues": "diagnostics",
    "warnings": "diagnostics",
    "compile": "build",
    "build": "build",
    "compilation": "build",
    "project": "project",
    "sources": "sources",
    "source_map": "sources",
    "evidence": "sources",
    "fact_source_map": "sources",
    "fact_and_source_mapping": "sources",
    "fixes": "fixes",
    "changes": "fixes",
    "change_log": "change_log",
    "patches": "fixes",
    "uncertainties": "uncertainties",
    "uncertainty": "uncertainties",
    "limitations": "uncertainties",
    "human_review": "human_review",
    "human_confirmation": "human_review",
    "reproducibility": "reproducibility",
    "repro": "reproducibility",
    "environment": "environment",
    "deliverables": "deliverables",
    "artifacts": "deliverables",
    "outputs": "deliverables",
    "checks": "static_checks",
    "static_checks": "static_checks",
    "lints": "static_checks",
    "tex": "project",
    "document": "project",
    "math": "static_checks",
    "tables": "static_checks",
    "citations": "static_checks",
    "references": "static_checks",
    "template": "static_checks",
    "integrity": "integrity",
    "contract": "contract",
    "report": "__report__",
    "summary": "__report__",
    "report_md": "__report__",
    "build_report": "__report__",
    "diagnosis_report": "__report__",
    "pdf": "__pdf__",
    "pdf_path": "__pdf__",
    "compiled_pdf": "__pdf__",
    "fixed_tex": "__main_tex__",
    "main_tex": "__main_tex__",
    "fixed_source": "__main_tex__",
    "tex_source": "__main_tex__",
    "latex_source": "__main_tex__",
    "migrated_tex": "__main_tex__",
    "fixed_sources": "__fixed_sources__",
    "diff": "__diff__",
    "changes_diff": "__diff__",
    "patch_diff": "__diff__",
    "build_log": "__build_logs__",
    "compile_log": "__build_logs__",
    "logs": "__build_logs__",
    "version_and_boundaries": "__version_and_boundaries__",
    "main_result": "__main_result__",
    "result": "__main_result__",
}


def _normalize_contract_spec(val):
    if isinstance(val, dict):
        return val
    if isinstance(val, str):
        low = val.strip().lower()
        if low in ("object", "array", "string", "integer", "number", "boolean", "null",
                   *FILE_SPEC_TYPES):
            return {"type": low}
        return {"description": val}
    return {}


def extract_contract_specs(contract, case=None):
    """Parse list, list-of-dicts, plain map, or JSON Schema output_contract declarations."""
    fields = []
    specs = {}

    def add_field(name, spec=None):
        key = (name or "").strip()
        if not key:
            return
        if key not in fields:
            fields.append(key)
        if spec:
            specs[key] = {**specs.get(key, {}), **spec}

    def collect_list(decl):
        if isinstance(decl, str):
            add_field(decl)
        elif isinstance(decl, list):
            for item in decl:
                if isinstance(item, dict):
                    if item.get("required") is False:
                        continue
                    nm = item.get("name") or item.get("field") or item.get("path")
                    if isinstance(nm, str) and nm.strip():
                        sp = {k: v for k, v in item.items() if k not in ("name", "field", "path")}
                        add_field(nm, sp)
                elif isinstance(item, str):
                    add_field(item)

    def collect_schema(schema):
        if not isinstance(schema, dict):
            return
        props = schema.get("properties") if isinstance(schema.get("properties"), dict) else {}
        req = schema.get("required")
        if not isinstance(req, list):
            req = schema.get("required_fields") if isinstance(schema.get("required_fields"), list) else None
        if isinstance(req, list):
            for k in req:
                if isinstance(k, str) and k.strip():
                    sp = _normalize_contract_spec(props.get(k)) if k in props else {}
                    add_field(k, sp)
        elif props:
            for k, child in props.items():
                if isinstance(k, str) and k.strip():
                    sp = _normalize_contract_spec(child)
                    if sp.get("required") is not False:
                        add_field(k, sp)

    def collect_map(decl):
        if isinstance(decl, dict):
            for k, v in decl.items():
                if not isinstance(k, str) or not k.strip():
                    continue
                sp = _normalize_contract_spec(v)
                if not (isinstance(v, dict) and v.get("required") is False):
                    add_field(k, sp)
        else:
            collect_list(decl)

    if isinstance(contract, dict):
        plain = {k: v for k, v in contract.items() if k not in CONTRACT_META_KEYS}
        if plain:
            collect_map(plain)
        schema = contract.get("schema") if isinstance(contract.get("schema"), dict) else contract
        collect_schema(schema)
        if "fields" in contract:
            collect_map(contract.get("fields"))
    elif contract is not None:
        collect_list(contract)

    if isinstance(case, dict):
        for extra_key in ("output_fields", "required_fields", "expected_fields"):
            if case.get(extra_key) is not None:
                collect_map(case.get(extra_key))
    return fields, specs


def _resolve_virtual_target(target, result, spec, report_text, diff_text):
    delivs = result.get("deliverables")
    has_delivs = isinstance(delivs, dict)
    declared = (spec or {}).get("type", "")
    types = declared if isinstance(declared, list) else [declared]
    is_file = any(kind in FILE_SPEC_TYPES for kind in types)
    if target == "__report__":
        if is_file and has_delivs and "report" in delivs:
            return True, delivs["report"]
        if report_text is not None:
            return True, report_text
        if has_delivs and "report" in delivs:
            return True, delivs["report"]
        return False, None
    if target == "__diff__":
        if is_file and has_delivs and "diff" in delivs:
            return True, delivs["diff"]
        if diff_text is not None:
            return True, diff_text
        if has_delivs and "diff" in delivs:
            return True, delivs["diff"]
        return False, None
    if target == "__pdf__":
        return (True, delivs.get("pdf")) if has_delivs and "pdf" in delivs else (False, None)
    if target == "__main_tex__":
        return (True, delivs.get("main_tex")) if has_delivs and "main_tex" in delivs else (False, None)
    if target == "__fixed_sources__":
        return (True, delivs.get("fixed_sources")) if has_delivs and "fixed_sources" in delivs else (False, None)
    if target == "__build_logs__":
        return (True, delivs.get("build_logs")) if has_delivs and "build_logs" in delivs else (False, None)
    if target == "__version_and_boundaries__":
        if "skill" in result or "reproducibility" in result:
            return True, {
                "skill": result.get("skill"),
                "environment": result.get("environment"),
                "reproducibility": result.get("reproducibility"),
                "uncertainties": result.get("uncertainties", []),
            }
        return False, None
    if target == "__main_result__":
        if "status" in result and has_delivs:
            return True, {
                "status": result.get("status"),
                "status_reason": result.get("status_reason"),
                "main_tex": delivs.get("main_tex"),
                "pdf": delivs.get("pdf"),
                "pages": (result.get("build") or {}).get("pages"),
            }
        return False, None
    return False, None


def _apply_output_plan(result, output_plan):
    """Apply explicit field overrides from --output-plan JSON before contract checks."""
    if not isinstance(output_plan, dict):
        return []
    reserved = {"notes", "uncertainties", "human_review", "requirements", "page_reviews"}
    fields_map = output_plan.get("fields") if isinstance(output_plan.get("fields"), dict) else output_plan
    applied_keys = []
    for k, v in fields_map.items():
        if fields_map is output_plan and k in reserved:
            continue
        if isinstance(k, str) and k.strip():
            if k.strip() in {"status", "status_reason", "build", "project", "environment",
                              "integrity", "diagnostics", "static_checks", "fixes", "sources",
                              "deliverables", "reproducibility", "contract", "acceptance", "skill"}:
                raise ValueError("output-plan cannot override measured result field %r" % k)
            result[k.strip()] = v
            applied_keys.append(k.strip())
    return applied_keys


def satisfy_contract(result, contract, case=None, report_text=None, diff_text=None, out_dir=None):
    """Make sure every declared output_contract field exists in result.json."""
    fields, specs = extract_contract_specs(contract, case=case)
    if not fields:
        return {"declared": [], "satisfied": {}, "missing": [], "note": "no output_contract declared"}
    satisfied, missing = {}, []
    for key in fields:
        target = CONTRACT_SYNONYMS.get(key.lower())
        artifact_type = {"__pdf__": "file", "__main_tex__": "file",
                         "__fixed_sources__": "directory", "__build_logs__": "directory"}.get(target)
        if artifact_type and not specs.get(key, {}).get("type"):
            specs[key] = {**specs.get(key, {}), "type": artifact_type}
        if key in result:
            satisfied[key] = "native"
            continue
        if "." in key:
            cur = result
            ok = True
            for part in key.split("."):
                if isinstance(cur, dict) and part in cur:
                    cur = cur[part]
                else:
                    ok = False
                    break
            if ok:
                satisfied[key] = "native_path"
                continue
        if target and target.startswith("__"):
            ok, val = _resolve_virtual_target(target, result, specs.get(key), report_text, diff_text)
            if ok:
                result[key] = val
                satisfied[key] = "mapped_to:%s" % target.strip("_")
                continue
        if target and target in result:
            result[key] = result[target]
            satisfied[key] = "mapped_to:%s" % target
            continue
        # last resort: a stub that says exactly what is not covered
        result[key] = {"_contract_field": key,
                       "_status": "not_produced_by_this_skill",
                       "_note": "the declared output_contract field %r has no counterpart in this "
                                "LaTeX build case; the closest evidence is under "
                                "'diagnostics', 'build' and 'fixes'" % key}
        satisfied[key] = "stub_declared"
        missing.append(key)
    errors = delivery.contract_errors(result, fields, specs, out_dir)
    return {"declared": fields, "satisfied": satisfied, "missing": missing,
            "errors": errors, "specs": specs}


def findings_to_diags(findings, structural):
    """Express static/structural findings as diagnostics so result.json is never empty.

    Each one keeps its rule id and file:line, and is marked `source: static` so a reader can
    tell apart "a compiler said this" from "the source structure says this".
    """
    diags = []
    for f in structural:
        d = T.Diag("error", f.get("explanation") or f.get("rule"), f.get("file"),
                   (f.get("unclosed") or [{}])[0].get("line") if f.get("unclosed") else None,
                   [json.dumps(f, ensure_ascii=False)[:300]], source="static")
        d.rule = f.get("rule")
        d.root_cause = {"category": f.get("kind", "structure"),
                        "explanation": f.get("explanation", ""),
                        "confidence": "high", "evidence": [f.get("rule")]}
        diags.append(d)
    for f in findings:
        if f.get("severity") not in ("error", "warning"):
            continue
        d = T.Diag(f.get("severity"), f.get("explanation", f.get("rule")), f.get("file"),
                   f.get("line"), [json.dumps(f, ensure_ascii=False)[:300]], source="static")
        d.rule = f.get("rule")
        d.root_cause = {"category": f.get("kind", "static"),
                        "explanation": f.get("explanation", ""),
                        "confidence": "high" if f.get("severity") == "error" else "medium",
                        "evidence": [f.get("rule")]}
        if f.get("suggestion"):
            d.suggestion = f["suggestion"]
        diags.append(d)
    return T.annotate(diags)


def build_sources(proj, diags, findings, patches, build_report):
    """Every number and claim in result.json points at the file:line or log line behind it."""
    sources = []
    for d in diags:
        if d.cascade_parent is not None:
            continue
        sources.append({
            "claim": "%s at %s" % (d.rule, d.message[:110]),
            "evidence": {"bib": "bibliography log", "log": "compiler log"}.get(d.source, d.source),
            "file": d.file, "line": d.line, "rule": d.rule, "severity": d.severity,
            "raw": (d.raw or [""])[0][:160],
        })
    for f in findings[:80]:
        sources.append({
            "claim": f.get("explanation", f.get("rule", ""))[:160],
            "evidence": "static check",
            "file": f.get("file"), "line": f.get("line"), "rule": f.get("rule"),
            "severity": f.get("severity"),
        })
    for p in patches:
        sources.append({
            "claim": "patched %s line %s: %s" % (p["file"], p["line"], p["reason"][:100]),
            "evidence": "source diff",
            "file": p["file"], "line": p["line"], "rule": p["rule"],
            "before": (p.get("old") or "")[:160], "after": (p.get("new") or "")[:160],
            "verified": p.get("verified"),
        })
    if build_report.get("passes"):
        sources.append({
            "claim": "%d engine pass(es) executed" % len(build_report["passes"]),
            "evidence": "build transcripts under build/",
            "file": None, "line": None, "rule": "BUILD", "severity": "info",
        })
    return sources


# --------------------------------------------------------------------------------------
# main
# --------------------------------------------------------------------------------------

def output_filename(name, suffix):
    """A portable filename for a single artifact at the output root."""
    if (not isinstance(name, str) or name.startswith(".") or name.strip() != name
            or not name.lower().endswith(suffix) or re.search(r'[<>:"/\\|?*\x00-\x1f]', name)
            or re.match(r"(?i)^(?:con|prn|aux|nul|conin\$|conout\$|(?:lpt|com)[1-9¹²³])(?:[ .]|$)", name)
            or name.casefold() == "rebuilt.pdf"):
        raise ValueError("expected a plain %s output filename; got %r" % (suffix, name))
    return name


def check_output_target(out, name, suffix):
    name = output_filename(name, suffix)
    path = Path(out) / name
    if path.is_symlink() or (path.exists() and not path.is_file()):
        raise ValueError("output filename is not a regular file: %s" % path)
    if not path.exists() or name == "report.md":
        return path
    previous_path = Path(out) / "result.json"
    previous = json.loads(previous_path.read_text(encoding="utf-8")) if previous_path.is_file() else {}
    record = previous.get("build" if suffix == ".pdf" else "deliverables", {}) if isinstance(previous, dict) else {}
    key = "pdf" if suffix == ".pdf" else "report"
    if not isinstance(record, dict) or record.get(key) != name or record.get(key + "_sha256") != T.sha256_file(path):
        raise ValueError("output filename already exists and is not the last managed export: %s" % path)
    return path


def save_result_report(result, out, name, text):
    path = Path(out) / name
    T.write_text(path, text)
    if name != "report.md":
        result.setdefault("deliverables", {}).update(report=name, report_sha256=T.sha256_file(path))
    T.write_json(os.path.join(out, "result.json"), result)


def clear_previous_pdf(out):
    """Remove a stale export only when the previous result identifies its exact bytes."""
    directory = Path(out).resolve()
    try:
        previous = json.loads((directory / "result.json").read_text(encoding="utf-8"))["build"]
        name = previous.get("pdf")
        if not name or Path(name).name != name or not name.lower().endswith(".pdf"):
            return
        pdf = directory / name
        if (not pdf.is_symlink() and pdf.resolve().parent == directory and pdf.is_file()
                and T.sha256_file(pdf) == previous.get("pdf_sha256")):
            pdf.unlink()
    except (FileNotFoundError, KeyError, ValueError, TypeError, AttributeError):
        pass


def main(argv=None):
    ap = argparse.ArgumentParser(description="LaTeX build doctor")
    ap.add_argument("--input", default="/input", help="Harbor input directory")
    ap.add_argument("--out", default="/app/output", help="output directory")
    ap.add_argument("--work", default="/app/work", help="scratch directory")
    ap.add_argument("--project", default=None, help="override the LaTeX project root")
    ap.add_argument("--case-id", help="case identifier from the task")
    ap.add_argument("--pdf-name", help="filename of the compiled PDF under --out")
    ap.add_argument("--report-name", default="report.md", help="Markdown report filename under --out")
    ap.add_argument("--baseline", default=None,
                    help="unmodified baseline project root for diff/before-checks when --project is edited")
    ap.add_argument("--output-plan", default=None,
                    help="optional JSON file supplying custom output_contract field values")
    ap.add_argument("--engine", default="auto",
                    help="auto|pdflatex|xelatex|lualatex|latexmk")
    ap.add_argument("--max-iter", type=int, default=4, help="repair iterations (default 4)")
    ap.add_argument("--budget", type=float, default=DEFAULT_BUDGET_S,
                    help="wall-clock budget for all compiler passes, seconds")
    ap.add_argument("--no-build", action="store_true", help="static analysis only")
    ap.add_argument("--verify-rebuild", action="store_true",
                    help="verify the exported fixed/ sources using repro/build.py before final delivery")
    ap.add_argument("--preview-pages", type=parse_preview_pages, default=None,
                    help="all pages (default), or affected pages such as 2,4-6")
    ap.add_argument("--quiet", action="store_true")
    args = ap.parse_args(argv)
    if args.max_iter < 0 or not math.isfinite(args.budget):
        ap.error("use a nonnegative iteration count and a finite build budget")

    log = [] if not args.quiet else []

    def say(msg):
        log.append(msg)
        if not args.quiet:
            sys.stderr.write(msg + "\n")

    # ---- resolve the fallback paths used outside Harbor ------------------------------
    if not os.path.isdir(args.input):
        for alt in ("input", os.path.join(os.path.dirname(args.out), "input")):
            if os.path.isdir(alt):
                args.input = alt
                break
    if args.out.startswith("/app/") and not os.path.isdir("/app"):
        args.out = os.path.abspath("output")
    if args.work.startswith("/app/") and not os.path.isdir("/app"):
        args.work = os.path.abspath("work")

    args.out = os.path.abspath(args.out)
    args.work = os.path.abspath(args.work)
    os.makedirs(args.out, exist_ok=True)
    os.makedirs(args.work, exist_ok=True)
    try:
        if args.pdf_name is not None:
            check_output_target(args.out, args.pdf_name, ".pdf")
        check_output_target(args.out, args.report_name, ".md")
    except (ValueError, OSError) as exc:
        ap.error(str(exc))
    if args.case_id is not None and not args.case_id.strip():
        ap.error("--case-id cannot be empty")

    output_plan = {}
    if args.output_plan:
        if not os.path.isfile(args.output_plan):
            ap.error("--output-plan file does not exist: %s" % args.output_plan)
        try:
            output_plan = json.loads(T.read_text(args.output_plan)[0])
        except Exception as exc:  # noqa: BLE001
            ap.error("--output-plan unreadable: %s" % exc)

    inputs = load_case(args.input)
    case = inputs["case"] if isinstance(inputs["case"], dict) else {}
    case_id = args.case_id.strip() if args.case_id else T.guess_case_id(args.input, case)
    contract = case.get("output_contract")
    say("case_id=%s  output_contract=%s" % (case_id, contract))

    # ---- project discovery -----------------------------------------------------------
    generated = (args.out, args.work)
    input_root = Path(args.input).resolve()
    # A project may contain the output and work directories, including results from a prior run.
    root, why = (args.project, "explicit --project") if args.project else find_project(
        args.input, case, tuple(p for p in generated if Path(p).resolve() != input_root))
    if not root:
        fail_reason = ("No LaTeX source was found under %s, so there was nothing to "
                       "diagnose or build." % args.input)
        result = {
            "case_id": case_id, "status": "failed", "generated_at": T.now_iso(),
            "status_reason": fail_reason,
            "skill": {"name": SKILL_NAME, "version": SKILL_VERSION},
            "inputs": {"input_dir": args.input, "notes": inputs["notes"],
                       "files": sorted(os.listdir(args.input))
                       if os.path.isdir(args.input) else []},
            "uncertainties": [fail_reason],
        }
        _apply_output_plan(result, output_plan)
        fail_report = "# LaTeX 编译诊断与修复报告\n\n- 状态：**failed**\n- 原因：%s\n" % fail_reason
        if args.case_id:
            fail_report += "- case_id：%s\n" % case_id
        if args.report_name != "report.md":
            result["deliverables"] = {"report": args.report_name}
        result["contract"] = satisfy_contract(result, contract, case=case, report_text=fail_report)
        clear_previous_pdf(args.out)
        save_result_report(result, args.out, args.report_name, fail_report)
        say("FAILED: no LaTeX sources")
        return 2

    root = Path(root).resolve()
    output = Path(args.out).resolve()
    work = Path(args.work).resolve()
    if output == root:
        ap.error("choose an output directory separate from the source directory")
    baseline_root = None
    if args.baseline:
        baseline_root = Path(args.baseline).resolve()
        if not baseline_root.is_dir():
            ap.error("--baseline directory does not exist: %s" % args.baseline)
        narrowed_base = _narrow_project_dir(
            str(baseline_root),
            exclude_paths=tuple(p for p in generated if Path(p).resolve() != baseline_root),
        )
        if narrowed_base and narrowed_base[1]:
            baseline_root = Path(narrowed_base[0]).resolve()
    proj = T.discover(root, exclude_paths=generated)
    say("project root=%s main=%s files=%d" % (root, proj.main, len(proj.files)))
    if not proj.main:
        fail_reason = "Found .tex files under %s but none that can be an entry point." % root
        result = {
            "case_id": case_id, "status": "failed", "generated_at": T.now_iso(),
            "status_reason": fail_reason,
            "skill": {"name": SKILL_NAME, "version": SKILL_VERSION},
            "project": proj.to_dict(),
            "uncertainties": [fail_reason],
        }
        _apply_output_plan(result, output_plan)
        fail_report = "# LaTeX 编译诊断与修复报告\n\n- 状态：**failed**\n- 原因：%s\n" % fail_reason
        if args.case_id:
            fail_report += "- case_id：%s\n" % case_id
        if args.report_name != "report.md":
            result["deliverables"] = {"report": args.report_name}
        result["contract"] = satisfy_contract(result, contract, case=case, report_text=fail_report)
        clear_previous_pdf(args.out)
        save_result_report(result, args.out, args.report_name, fail_report)
        return 2

    for folder in (output / "fixed", output / "build", output / "preview",
                   output / "repro", output / "fixes"):
        if (folder.resolve() != folder or root == folder or folder in root.parents
                or folder == work or folder in work.parents
                or (baseline_root and (baseline_root == folder or folder in baseline_root.parents))):
            ap.error("project/work directory overlaps with generated output: %s" % folder)
    with build_scratch(work, "doctor-") as temporary:
        return run_case(args, inputs, case, case_id, contract, root, proj, why, log, say,
                        temporary, baseline_root=baseline_root, output_plan=output_plan)


def run_case(args, inputs, case, case_id, contract, root, proj, why, log, say, temporary,
             baseline_root=None, output_plan=None):
    # This run owns its snapshot, editable tree, logs and candidate PDFs.
    snap = os.path.join(temporary, "snapshots")
    tree = os.path.join(temporary, "tree")
    excluded = [temporary, args.out]
    if Path(args.work).resolve() != root:
        excluded.append(args.work)
    if baseline_root is not None:
        base_excluded = [temporary, args.out]
        if Path(args.work).resolve() != baseline_root:
            base_excluded.append(args.work)
        T.copy_tree(baseline_root, snap, exclude_paths=base_excluded)
        proj_orig = T.discover(baseline_root, exclude_paths=base_excluded)
        if not proj_orig.tex_files():
            proj_orig = proj
    else:
        T.copy_tree(root, snap, exclude_paths=excluded)
        proj_orig = proj
    T.copy_tree(root, tree, exclude_paths=excluded)
    run_log_dir = os.path.join(temporary, "build")

    # ---- environment ----------------------------------------------------------------
    engines = T.probe_engines()
    resources = T.read_resources_yaml(args.input)
    say("engines: %s" % ", ".join(c for c in T.ENGINE_COMMANDS if engines.get(c, {}).get("available"))
        or "engines: none installed")

    engine_pick = T.detect_engine(proj)
    latexmk_engine = engine_pick["engine"] if args.engine == "latexmk" else None
    if args.engine != "auto":
        engine_pick = {"engine": args.engine, "reason": "forced by --engine",
                       "evidence": [], "confidence": "high"}
    if latexmk_engine and latexmk_engine not in ("pdflatex", "xelatex", "lualatex"):
        latexmk_engine = "pdflatex"
    if latexmk_engine:
        engine_pick["latexmk_engine"] = latexmk_engine
    backend = T.detect_bib_backend(proj)
    say("engine=%s (%s)  bib=%s" % (engine_pick["engine"], engine_pick["reason"],
                                    backend["backend"]))

    # ---- static checks on the pristine input (or --baseline) -------------------------
    bibs = [T.parse_bib(proj_orig.abs(b)) for b in proj_orig.bib_files]
    static = C.run_static_checks(proj_orig, bibs=bibs, engines=engines)
    structural = T.structural_audit(proj_orig)
    say("static: %d findings (%d errors), %d structural"
        % (static["summary"]["total"], static["summary"]["errors"], len(structural)))

    # ---- build + repair loop ---------------------------------------------------------
    engine = engine_pick["engine"]
    plan = T.build_plan(proj, engine, backend["backend"], latexmk_engine)
    has_bib_sources = bool(proj.bib_files) or backend["backend"] == "biber"
    builder = Builder(tree, backend["backend"], engines, run_log_dir, args.budget,
                      has_bib_sources=has_bib_sources)
    started = time.monotonic()
    iterations = []
    applied, rejected, unresolved = [], [], []
    final_report = {}
    build_attempted = not args.no_build and args.budget > 0 and all(
        engines.get(tool, {}).get("available") for tool in {engine, latexmk_engine} if tool)
    if not build_attempted:
        if args.no_build:
            rule, reason = "STATIC-ONLY", "已选择静态检查。"
        elif args.budget <= 0:
            rule, reason = "BUILD-BUDGET", "编译预算已耗尽。"
        else:
            missing = [tool for tool in (engine, latexmk_engine)
                       if tool and not engines.get(tool, {}).get("available")]
            rule, reason = "ENV-NO-ENGINE", "缺少所选构建工具 %s。" % "、".join(missing)
        unresolved.append({"rule": rule, "severity": "info", "detail": reason})
        final_diags = findings_to_diags(static["findings"], structural)
        say(reason)
    else:
        def build(label):
            report, diags = builder.build(plan, label)
            first_error = next(iter(blockers(diags)), None)
            iterations.append({
                "iteration": len(iterations), "label": label,
                "step_results": report["step_results"],
                "first_error": ({"file": first_error.file, "line": first_error.line,
                                 "message": first_error.message[:200]} if first_error else None),
                "passes": len(report["passes"]), "stats": report["stats"],
                "diag_summary": T.summarize(diags),
                "bib": {k: report["bib"].get(k) for k in ("cmd", "returncode", "reason")}
                       if report["bib"] else None,
                "timed_out": report["timed_out"], "commands": report["commands"],
                "tex_return_codes": [run["returncode"] for run in report["passes"]],
            })
            say("%s: success=%s errors=%d" % (label, report["success"], len(blockers(diags))))
            return report, diags

        final_report, final_diags = build("baseline")
        tried = set()
        for _ in range(args.max_iter):
            if (not final_report["checked"] or not blockers(final_diags)
                    or time.monotonic() >= builder.deadline):
                break
            proj_work = T.discover(tree)
            plans = plan_repairs(proj_work, final_diags, tree, engines)
            accepted = False
            for patch, note in plans:
                if patch is None:
                    observation = {"rule": "NO-PATCH", "severity": "info", "detail": note}
                    if observation not in unresolved:
                        unresolved.append(observation)
                    continue
                key = (patch.rule, patch.file, patch.line, patch.old, patch.new)
                if key in tried or time.monotonic() >= builder.deadline:
                    continue
                tried.add(key)
                patch.id = "P%03d" % (len(applied) + len(rejected) + 1)
                path = (Path(tree) / patch.file).resolve()
                if Path(tree).resolve() not in path.parents or not path.is_file():
                    rejected.append({"patch": patch.to_dict(), "why": "source outside build tree or missing"})
                    continue
                original = path.read_bytes()
                kept = False
                try:
                    ok, message, _, _ = T.apply_patch_to_tree(tree, patch)
                    if ok:
                        report, diags = build(patch.id)
                        kept, message = verify_repair(patch, final_diags, report, diags)
                    entry = dict(patch.to_dict(), verified=kept, verification=message)
                    if kept:
                        applied.append(entry)
                        final_report, final_diags = report, diags
                        accepted = True
                        break
                finally:
                    if not kept:
                        path.write_bytes(original)
                        if T.sha256_file(path) != T.sha256_bytes(original):
                            raise OSError("could not restore %s after rejected patch %s" % (path, patch.id))
                rejected.append({"patch": entry, "why": message,
                                 "restored_sha256": T.sha256_bytes(original)})
            if not accepted:
                break
        bib_run = final_report.get("bib")
        if bib_run and bib_run.get("returncode") != 0:
            unresolved.append({"rule": "BUILD-BIB", "severity": "error",
                               "detail": bib_run.get("reason") or
                                         "%s returned %s" % (bib_run["cmd"], bib_run["returncode"])})

    proj_after = T.discover(tree)
    structural_after = T.structural_audit(proj_after)
    final_stats = final_report.get("stats", {})
    timed_out = any(i["timed_out"] for i in iterations)
    spent = round(time.monotonic() - started, 2)

    # ---- final static checks on whatever we are delivering ---------------------------
    after_bibs = [T.parse_bib(proj_after.abs(b)) for b in proj_after.bib_files]
    static_after = C.run_static_checks(proj_after, bibs=after_bibs, engines=engines)
    integrity = C.anti_cheat(proj_orig, proj_after)

    # ---- assemble deliverables -------------------------------------------------------
    fixed_dir = os.path.join(args.out, "fixed")
    T.copy_tree(tree, fixed_dir)
    build_dir = os.path.join(args.out, "build")
    T.copy_tree(run_log_dir, build_dir)

    pdf_rel = None
    job = plan["job"]
    pdf_path = os.path.join(args.out, args.pdf_name or job + ".pdf")
    clear_previous_pdf(args.out)
    if final_report.get("success"):
        if Path(pdf_path).is_symlink():
            raise OSError("output PDF path is a symbolic link: %s" % pdf_path)
        shutil.copyfile(final_report["pdf"], pdf_path)
        pdf_rel = T.safe_rel(pdf_path, args.out)

    preview_stage = os.path.join(temporary, "preview")
    os.makedirs(preview_stage)
    previews = render_previews(pdf_path, preview_stage, args.preview_pages, final_stats.get("pages")) if pdf_rel else {"rendered": False, "pages": []}
    preview_dir = os.path.join(args.out, "preview")
    if previews.get("files") or os.path.isdir(preview_dir):
        T.copy_tree(preview_stage, preview_dir)
    preview_files = [T.safe_rel(os.path.join(preview_dir, os.path.basename(path)), args.out)
                     for path in previews.get("files", [])]

    # ---- diffs and patches -----------------------------------------------------------
    added, modified, removed = [], [], []
    for rel in sorted(set(proj_after.files)):
        a = os.path.join(snap, rel.replace("/", os.sep))
        b = os.path.join(tree, rel.replace("/", os.sep))
        if not os.path.isfile(b):
            continue
        if not os.path.isfile(a):
            added.append(rel)
        elif T.sha256_file(a) != T.sha256_file(b):
            modified.append(rel)
    for rel in sorted(set(proj_orig.files)):
        if not os.path.isfile(os.path.join(tree, rel.replace("/", os.sep))):
            removed.append(rel)

    diff_chunks = []
    for rel in sorted(set(added + modified + removed)):
        before_path = Path(snap) / rel
        after_path = Path(tree) / rel
        before = before_path.read_bytes() if before_path.is_file() else b""
        after = after_path.read_bytes() if after_path.is_file() else b""
        patch = T.unified_diff_bytes(
            before, after, "/dev/null" if rel in added else "a/" + rel,
            "/dev/null" if rel in removed else "b/" + rel)
        if patch:
            diff_chunks.append(patch)
    diff_bytes = b"\n".join(diff_chunks) if diff_chunks else b"# no source change was required\n"
    diff_text = diff_bytes.decode("utf-8", errors="replace")
    fix_dir = os.path.join(args.out, "fixes")
    os.makedirs(fix_dir, exist_ok=True)
    (Path(fix_dir) / "changes.diff").write_bytes(diff_bytes)
    T.write_json(os.path.join(fix_dir, "patches.json"), {
        "applied": applied, "rejected": rejected, "unresolved": unresolved,
        "files_added": added, "files_modified": modified, "files_removed": removed,
    })

    # ---- reproducibility record ------------------------------------------------------
    versions = {
        "generated_by": "%s %s" % (SKILL_NAME, SKILL_VERSION),
        "generated_at": T.now_iso(),
        "engine_chosen": engine_pick,
        "bib_backend": backend,
        "tool_versions": {k: v for k, v in engines.items()
                          if isinstance(v, dict) and v.get("available")},
        "python": sys.version.split()[0],
    }
    input_hashes = T.tree_hashes(snap)
    source_hashes = T.tree_hashes(fixed_dir)
    pdf_hash = T.sha256_file(pdf_path) if pdf_rel else None
    versions.update({
        "main_tex": proj.main,
        "bib_files": proj_after.bib_files,
        "build_plan": plan,
        "pass_commands": final_report.get("commands", []),
        "packages": final_report.get("packages", []),
        "input_hashes": input_hashes,
        "source_hashes": source_hashes,
        "build_success": bool(pdf_rel),
        "pages": final_stats.get("pages") if pdf_rel else None,
        "pdf_sha256": pdf_hash,
    })
    T.write_build_repro(os.path.join(args.out, "repro"), proj_after,
                        latexmk_engine or engine, backend["backend"], versions)

    # ---- static report artefacts -----------------------------------------------------
    T.write_json(os.path.join(args.out, "diagnostics.json"), {
        "case_id": case_id,
        "engine": engine_pick,
        "bib_backend": backend,
        "iterations": iterations,
        "final_stats": final_stats,
        "items": [d.to_dict() for d in final_diags],
        "summary": T.summarize(final_diags),
        "structural_before": structural,
        "structural_after": structural_after,
    })
    overfull_items = C.analyse_overfull(final_diags, proj=proj_after)
    T.write_json(os.path.join(args.out, "static-checks.json"), {
        "before": static["summary"], "after": static_after["summary"],
        "closure_before": static["closure"], "closure_after": static_after["closure"],
        "findings_after": static_after["findings"],
        "overfull": overfull_items,
    })

    # ---- status ----------------------------------------------------------------------
    live_final = [d for d in final_diags if d.cascade_parent is None]
    unresolved_references = [d for d in live_final if d.rule in ("W-UNDEF-REF", "W-UNDEF-CITE")]
    remaining_errors = [d for d in live_final
                        if d.severity in ("error", "fatal", "capacity", "missing-file",
                                          "font", "bib")]
    compiled = bool(pdf_rel)
    status = "success"
    reasons = []
    bib_run = final_report.get("bib") if build_attempted else None
    bib_failed = bool(bib_run and (bib_run.get("skipped") or bib_run.get("returncode") not in (None, 0)))
    if not build_attempted:
        status = "partial"
        reasons.append(reason + "本次只做了静态诊断与结构审计。")
    elif not compiled:
        status = "partial"
        if remaining_errors:
            reasons.append("编译闭环未收敛到可用的 PDF（剩余 %d 条阻断性错误）。" % len(remaining_errors))
        elif bib_failed:
            reasons.append("参考文献后端未成功完成，未生成经过验证的 PDF。")
        else:
            reasons.append("编译未生成可用的 PDF。")
    if timed_out:
        reasons.append("构建或补丁验证超时，已保留最后一个经核验的源码状态。")
    if remaining_errors and compiled:
        status = "partial"
        reasons.append("仍有 %d 条错误级诊断未解决。" % len(remaining_errors))
    if unresolved_references and compiled:
        status = "partial"
        reasons.append("末轮日志仍有未定义引文或交叉引用。")
    integrity_errors = [f for f in integrity if f.get("severity") == "error"]
    if integrity_errors:
        status = "partial"
        reasons.append("完整性检查发现 %d 处内容被删除/抑制，需人工确认。" % len(integrity_errors))
    if static_after["summary"]["errors"]:
        if status == "success":
            status = "partial"
        reasons.append("静态检查仍有 %d 条 error 级问题（多为无法自动修的引用/表格/字体问题）。"
                       % static_after["summary"]["errors"])
    if bib_failed:
        if status == "success":
            status = "partial"
        reasons.append("参考文献后端失败（%s）。" % (
            bib_run.get("reason") or "%s 返回 %s" % (bib_run.get("cmd"), bib_run.get("returncode"))
        ))
    if not reasons:
        reasons.append("编译通过，静态检查无 error 级问题，留档完整。")

    human_review_items = []
    seen_hr = set()

    def _add_hr(item, file_p, line_no, why_txt):
        key = (item, file_p, line_no)
        if key in seen_hr:
            return
        seen_hr.add(key)
        human_review_items.append({"item": item, "file": file_p, "line": line_no, "why": why_txt})

    for f in static_after["findings"]:
        if f.get("severity") == "error":
            _add_hr(f.get("rule"), f.get("file"), f.get("line"), f.get("explanation"))
    for d in live_final:
        if d.source != "static" and d.severity in BLOCKING_SEVERITIES:
            rc_exp = ((d.root_cause or {}).get("explanation") or d.message or "").strip()
            _add_hr(d.rule, d.file, d.line, rc_exp)
        elif d.rule in ("W-UNDEF-REF", "W-UNDEF-CITE"):
            _add_hr(d.rule, d.file, d.line, d.message)
    if bib_failed:
        _add_hr(
            "E-BIB-BACKEND",
            None,
            None,
            bib_run.get("reason") or "%s returned %s" % (bib_run.get("cmd"), bib_run.get("returncode")),
        )
    severe_overfull = [o for o in overfull_items if o.get("severity") == "error"]
    for o in severe_overfull[:10]:
        _add_hr("W-OVERFULL", o.get("file"), o.get("line"),
                "%s; %s" % (o.get("explanation"), o.get("suggestion")))
    for f in structural_after:
        ln = (f.get("unclosed") or [{}])[0].get("line") if f.get("unclosed") else None
        _add_hr(f.get("rule"), f.get("file"), ln, f.get("explanation"))
    if isinstance(output_plan, dict) and isinstance(output_plan.get("human_review"), list):
        for extra_hr in output_plan["human_review"]:
            if isinstance(extra_hr, dict) and extra_hr.get("item"):
                _add_hr(extra_hr.get("item"), extra_hr.get("file"), extra_hr.get("line"),
                        extra_hr.get("why") or "")

    proj_dict = proj_after.to_dict()
    proj_dict["root"] = str(root)

    result = {
        "case_id": case_id,
        "status": status,
        "status_reason": " ".join(reasons),
        "generated_at": T.now_iso(),
        "skill": {"name": SKILL_NAME, "version": SKILL_VERSION,
                  "scope": "LaTeX 源码诊断—修复—编译验证—可复现构建留档"},
        "inputs": {
            "input_dir": args.input,
            "case_json": inputs["case_json"],
            "task_files": inputs["task_files"],
            "task_excerpt": (inputs["task"] or "")[:1500],
            "notes": inputs["notes"],
        },
        "project": proj_dict,
        "environment": {
            "engines": {k: v for k, v in engines.items() if isinstance(v, dict)},
            "resources_yaml": {"present": resources["present"], "path": resources.get("path")},
            "python": sys.version.split()[0],
        },
        "build": {
            "attempted": build_attempted,
            "engine": engine_pick,
            "bib_backend": backend,
            "plan_steps": ["%s %s" % (s["tool"], " ".join(s["args"])) for s in plan["steps"]],
            "iterations": iterations,
            "final_stats": final_stats,
            "success": compiled,
            "pages": final_stats.get("pages") if compiled else None,
            "pdf": pdf_rel,
            "pdf_sha256": pdf_hash,
            "timed_out": timed_out,
            "budget_seconds": args.budget,
            "spent_seconds": spent,
            "final_commands": final_report.get("commands", []),
            "final_steps": final_report.get("step_results", []),
            "bibliography_run": {k: final_report["bib"].get(k)
                                 for k in ("cmd", "returncode", "reason", "skipped")}
                                if final_report.get("bib") else None,
        },
        "previews": {key: value for key, value in previews.items() if key != "files"},
        "diagnostics": {
            "summary": T.summarize(final_diags),
            "items": [d.to_dict() for d in final_diags],
            "structural": {"before": structural, "after": structural_after},
        },
        "static_checks": {
            "before": static["summary"], "after": static_after["summary"],
            "findings": static_after["findings"][:200],
            "closure_after": static_after["closure"],
        },
        "fixes": {
            "applied": applied,
            "rejected": rejected,
            "unresolved": unresolved,
            "files_modified": modified,
            "files_added": added,
            "files_removed": removed,
            "diff": T.safe_rel(os.path.join(fix_dir, "changes.diff"), args.out),
        },
        "integrity": {"findings": integrity,
                      "clean": not integrity_errors},
        "reproducibility": {
            "engine": engine_pick["engine"],
            "bib_backend": backend["backend"],
            "pass_commands": versions.get("pass_commands", []),
            "input_hashes": input_hashes,
            "source_hashes": source_hashes,
            "pdf_sha256": pdf_hash,
            "repro_dir": T.safe_rel(os.path.join(args.out, "repro"), args.out),
            "note": "复编时核对源码、工具与字体版本、页数及页面版式。TeX 时间戳可能改变 PDF 哈希。",
        },
        "deliverables": {
            "fixed_sources": T.safe_rel(fixed_dir, args.out),
            "main_tex": T.safe_rel(os.path.join(fixed_dir, proj_after.main or proj.main), args.out),
            "pdf": pdf_rel,
            "preview_png": preview_files,
            "build_logs": T.safe_rel(build_dir, args.out),
            "diagnostics": "diagnostics.json",
            "static_checks": "static-checks.json",
            "patches": "fixes/patches.json",
            "diff": "fixes/changes.diff",
            "report": args.report_name,
            "repro": T.safe_rel(os.path.join(args.out, "repro"), args.out),
        },
        "human_review": human_review_items[:60],
        "uncertainties": [], "change_log": [], "log": log[-80:],
    }
    result["sources"] = build_sources(proj_after, final_diags, static_after["findings"],
                                      applied, final_report)
    ts = T.summarize(final_diags)
    if ts["suppressed"]:
        result["uncertainties"].append(
            "日志里还有 %d 条级联错误被归并到根因，未单独修复：修掉第一条后它们通常会消失，"
            "若未消失会在下一轮迭代中出现。" % ts["suppressed"])
    if not build_attempted:
        result["uncertainties"].append(
            "本次未运行编译器，诊断仅来自静态源码检查。")
    if static_after["closure"]["citations_without_entry"]:
        result["uncertainties"].append(
            "有 %d 个 \\cite 键在任何 .bib 里都找不到：%s。这需要作者或文献库补齐，"
            "Skill 不会凭空生成条目。"
            % (len(static_after["closure"]["citations_without_entry"]),
               ", ".join(static_after["closure"]["citations_without_entry"][:6])))
    for u in unresolved[:20]:
        result["uncertainties"].append("%s: %s" % (u["rule"], u["detail"][:200]))
    if severe_overfull:
        worst = severe_overfull[0]
        result["uncertainties"].append(
            "编译日志存在 %d 处严重溢出（>10pt），最严重位于 %s:%s（%.1fpt），建议检查版面并按 %s 调整。"
            % (len(severe_overfull), worst.get("file") or "-", worst.get("line") or "-",
               worst.get("amount_pt") or 0.0, worst.get("kind") or "layout")
        )
    if isinstance(output_plan, dict) and isinstance(output_plan.get("uncertainties"), list):
        for u in output_plan["uncertainties"]:
            if isinstance(u, str) and u.strip() and u not in result["uncertainties"]:
                result["uncertainties"].append(u.strip())
    result["change_log"] = [
        {"step": "snapshot", "what": "本次在临时工作目录保留输入快照，并记录输入哈希"},
        {"step": "discover", "what": "识别主文件 %s（依据：%s）" % (proj.main, why)},
        {"step": "engine", "what": "选定引擎 %s：%s" % (engine_pick["engine"],
                                                       engine_pick["reason"])},
        {"step": "static", "what": "静态检查 %d 条，结构审计 %d 条"
                                   % (static["summary"]["total"], len(structural))},
        {"step": "build", "what": "编译 %d 轮，实际执行 %d 个 pass"
                                  % (len(iterations), sum(i["passes"] for i in iterations))},
        {"step": "repair", "what": "应用补丁 %d 条，回滚 %d 条，未解决 %d 条"
                                   % (len(applied), len(rejected), len(unresolved))},
        {"step": "integrity", "what": "完整性检查 %d 条（%s）"
                                     % (len(integrity),
                                        "通过" if not integrity_errors else "有阻断")},
        {"step": "output", "what": "写出 fixed/、fixes/、build/、repro/、diagnostics.json、"
                                   "static-checks.json、result.json"},
    ]
    finish_delivery(result, args.out, contract, case=case, diff_text=diff_text,
                    output_plan=output_plan, verify_rebuild=args.verify_rebuild)

    say("status=%s  pages=%s  applied=%d rejected=%d"
        % (result["status"], final_stats.get("pages"), len(applied), len(rejected)))
    return 0


def finish_delivery(result, out, contract, case=None, diff_text=None, output_plan=None,
                    verify_rebuild=False):
    """Recheck a delivery without changing the compiled PDF reviewed by the Agent."""
    previous = result.get("acceptance", {}).get("execution")
    if previous:
        result.update(previous)
    execution = {key: result[key] for key in ("status", "status_reason", "uncertainties")}
    execution["uncertainties"] = list(execution["uncertainties"])
    # Drop generated aliases so every validation uses the current measured facts.
    for field, mapping in result.get("contract", {}).get("satisfied", {}).items():
        if mapping.startswith("mapped_to:"):
            result.pop(field, None)
    compiled = result["build"]["success"]
    pdf_hash = result["build"]["pdf_sha256"]
    fixed_dir = os.path.join(out, "fixed")
    build_dir = os.path.join(out, "build")
    source_hashes = result["reproducibility"]["source_hashes"]
    report_path = check_output_target(out, result["deliverables"].get("report", "report.md"), ".md")
    _apply_output_plan(result, output_plan)
    report_text = format_report(result)
    T.write_text(report_path, report_text)
    task = delivery.task_checks(output_plan or {}, out, pdf_hash, result["build"]["pages"],
                                report_name=report_path.name,
                                pdf_path=Path(out) / result["build"]["pdf"] if pdf_hash else None)
    manuscript = None
    if "manuscript" in (output_plan or {}):
        import manuscript as manuscript_checks
        manuscript = manuscript_checks.check_plan(out, output_plan["manuscript"])
        for message in manuscript["errors"] + manuscript["unverified"]:
            task["errors"].append({"field": "manuscript", "message": message})
        if not task["items"] or not task["page_reviews"]:
            task["errors"].append({"field": "manuscript", "message": "manuscript delivery requires task evidence and current PDF page reviews"})
    runtime_errors = []
    for diagnostic in result["diagnostics"]["items"]:
        context = diagnostic.get("context") or {}
        if (diagnostic.get("rule") in {"W-UNDEF-REF", "W-UNDEF-CITE", "W-MISSING-CHAR", "W-RERUN"}
                or (diagnostic.get("rule") == "W-OVERFULL" and context.get("type") == "Overfull"
                    and (context.get("amount_pt") or 0) > 10)):
            runtime_errors.append({"field": "build." + diagnostic["rule"],
                                   "message": diagnostic["message"]})
    rebuild = {"attempted": False, "reason": "use --verify-rebuild for exported source verification"}
    if verify_rebuild and compiled:
        check_path = Path(out) / "repro" / "rebuild-check.json"
        check_path.unlink(missing_ok=True)
        replay = T.run_command([sys.executable, "-B", os.path.join(out, "repro", "build.py"),
                                "--check-report", str(check_path)], out, timeout=90)
        T.write_text(os.path.join(build_dir, "rebuild-check.log"), replay.get("output") or "")
        rebuild = {"attempted": True, "success": False, "returncode": replay["returncode"],
                   "timed_out": bool(replay.get("timed_out")), "log": "build/rebuild-check.log"}
        if replay["returncode"] == 0 and check_path.is_file():
            check = json.loads(T.read_text(check_path)[0])
            rebuild.update(check)
            rebuild["success"] = bool(type(check.get("pages")) is int and check["pages"] > 0
                                      and check["pages"] == result["build"]["pages"]
                                      and T.tree_hashes(fixed_dir) == source_hashes)
            if rebuild["success"]:
                result["deliverables"]["rebuilt_pdf"] = "rebuilt.pdf"
        if not rebuild["success"]:
            task["errors"].append({"field": "rebuild", "message": "exported source rebuild did not verify"})
    elif verify_rebuild:
        rebuild["reason"] = "no verified PDF to compare"
        task["errors"].append({"field": "rebuild", "message": rebuild["reason"]})
    if manuscript is not None and not rebuild.get("success"):
        task["errors"].append({"field": "rebuild", "message": "manuscript delivery requires verified exported-source rebuild"})
    if task["errors"]:
        task["state"] = "incomplete"
    result["acceptance"] = {"contract_errors": [], "runtime_errors": runtime_errors,
                            "task": task, "rebuild": rebuild,
                            "execution": execution}
    if manuscript is not None:
        result["acceptance"]["manuscript"] = manuscript
    result["deliverables"]["acceptance"] = "acceptance.json"
    # Resolve aliases after acceptance files exist, then refresh status and report aliases.
    T.write_json(os.path.join(out, "acceptance.json"), result["acceptance"])
    result["contract"] = satisfy_contract(result, contract, case=case,
        report_text=report_text, diff_text=diff_text, out_dir=out)
    result["acceptance"]["contract_errors"] = result["contract"].get("errors", [])
    missing = result["contract"]["missing"]
    errors = result["contract"].get("errors", []) + task["errors"] + runtime_errors
    if missing or errors:
        result["status"] = "partial"
        messages = ["%s — %s" % (e["field"], e["message"]) for e in errors]
        result["status_reason"] += " 交付验收仍有待完成项。"
        result["uncertainties"].extend(messages)
    report_text = format_report(result)
    for field, mapping in result["contract"]["satisfied"].items():
        if mapping == "mapped_to:report" and isinstance(result.get(field), str) and result[field] != report_path.name:
            result[field] = report_text
        if mapping == "mapped_to:main_result":
            result[field]["status"] = result["status"]
            result[field]["status_reason"] = result["status_reason"]
    T.write_json(os.path.join(out, "acceptance.json"), result["acceptance"])
    result["deliverables"]["brief"] = "brief.json"
    save_result_report(result, out, report_path.name, report_text)
    first_run = next(iter(result["build"]["iterations"]), {})
    T.write_json(os.path.join(out, "brief.json"), {
        "status": result["status"], "reason": result["status_reason"],
        "first_build_error": first_run.get("first_error"),
        "first_build_steps": first_run.get("step_results", []),
        "final_steps": result["build"].get("final_steps", []),
        "pdf_sha256": pdf_hash,
        "main_tex": result["deliverables"]["main_tex"], "pdf": result["deliverables"]["pdf"],
        "pages": result["build"]["pages"], "preview_pages": result.get("previews", {}).get("pages", []),
        "preview_files": result["deliverables"]["preview_png"],
        "preview_issue": result.get("previews", {}).get("reason"),
        "errors": [d for d in result["diagnostics"]["items"]
                   if d["severity"] in BLOCKING_SEVERITIES][:6],
        "contract_missing": result["contract"]["missing"],
        "acceptance_errors": errors,
        "rebuild": rebuild,
    })



def format_report(result):
    """A human reviewer should be able to judge the run from this file alone."""
    b = result["build"]
    d = result["diagnostics"]
    s = result["static_checks"]
    L = []
    L.append("# LaTeX 编译诊断与修复报告")
    L.append("")
    L.append("| 项 | 值 |")
    L.append("|---|---|")
    L.append("| case_id | `%s` |" % result["case_id"])
    L.append("| 状态 | **%s** |" % result["status"])
    L.append("| 主文件 | `%s` |" % (result["project"]["main"] or "-"))
    L.append("| 引擎 | `%s`（%s） |" % (b["engine"]["engine"], b["engine"]["reason"]))
    L.append("| 参考文献后端 | `%s` |" % b["bib_backend"]["backend"])
    L.append("| 是否编译成功 | %s |" % ("是" if b["success"] else "否"))
    L.append("| 页数 | %s |" % (b["pages"] if b["pages"] else "-"))
    L.append("| 编译轮次 | %d |" % len(b["iterations"]))
    L.append("| 补丁：应用 / 回滚 / 未解决 | %d / %d / %d |"
             % (len(result["fixes"]["applied"]), len(result["fixes"]["rejected"]),
                len(result["fixes"]["unresolved"])))
    L.append("")
    L.append("## 状态说明")
    L.append("")
    L.append(result["status_reason"])
    first_run = next(iter(b["iterations"]), {})
    first_steps = first_run.get("step_results", [])
    if first_steps:
        L.extend(["", "## 本轮编译记录", ""])
        attempts = [("初始副本", first_steps)]
        if b.get("final_steps") and b["final_steps"] != first_steps:
            attempts.append(("保留的修复", b["final_steps"]))
        for title, steps in attempts:
            L.append(title)
            L.append("")
            for step in steps:
                L.append("- `%s`，退出码 %s，日志 `%s`" %
                         (step["command"], step["exit"], step["log"]))
        error = first_run.get("first_error")
        if error:
            L.append("")
            L.append("初次编译报错于 `%s:%s`，`%s`。" %
                     (error["file"] or "?", error["line"] or "?", error["message"]))
    acceptance = result.get("acceptance")
    if acceptance:
        L.extend(["", "## 任务与交付验收", ""])
        task = acceptance["task"]
        L.append("任务证据状态为 %s，已核对 %d 项，记录页面检查 %d 项。" %
                 (task["state"], sum(bool(item.get("evidence_checked")) for item in task["items"]),
                  len(task["page_reviews"])))
        for item in task["items"]:
            L.append("- %s — %s" % (item.get("id", "待补证据"), item.get("request")))
        for error in acceptance["contract_errors"] + task["errors"] + acceptance["runtime_errors"]:
            L.append("- %s — %s" % (error["field"], error["message"]))
        for review in task["page_reviews"]:
            L.append("- 物理第 %d 页，%s" % (review["page"], "；".join(review["checks"])))
        if b["success"] and not task["page_reviews"]:
            L.append("当前 PDF 的物理页观察待记录。")
        replay = acceptance["rebuild"]
        L.append("交付源码独立复编%s。" % ("通过" if replay.get("success") else
                                     "未通过" if replay.get("attempted") else "待执行"))
    L.append("")
    L.append("## 诊断：修前 vs 修后")
    L.append("")
    after = d["summary"]
    L.append("| 指标 | 修前 | 修后 |")
    L.append("|---|---|---|")
    L.append("| 结构性问题（大括号/环境/数学定界） | %d | %d |"
             % (len(d["structural"]["before"]), len(d["structural"]["after"])))
    L.append("| 日志诊断条目 | - | %d |" % after["total"])
    L.append("| 其中级联（归并到根因） | - | %d |" % after["suppressed"])
    L.append("| 静态检查 error / warning | %d / %d | %d / %d |"
             % (s["before"]["errors"], s["before"]["warnings"],
                s["after"]["errors"], s["after"]["warnings"]))
    L.append("")
    L.append("### 结构性问题（不需要编译器就能看到）")
    L.append("")
    if not d["structural"]["before"]:
        L.append("无。")
    for f in d["structural"]["before"]:
        loc = "`%s`" % f.get("file", "-")
        if f.get("unclosed"):
            first = f["unclosed"][0]
            loc += " 第 %s 行起" % first.get("line", "?")
        L.append("- **%s** %s — %s" % (f["rule"], loc, f.get("explanation", "")))
        for u in (f.get("unclosed") or [])[:3]:
            L.append("  - 未闭合：第 %s 行 `%s`" % (u.get("line"), (u.get("snippet") or "")[:80]))
    L.append("")
    L.append("### 日志诊断（按修复顺序）")
    L.append("")
    live = [x for x in d["items"] if x.get("cascade_parent") is None]
    if not b["attempted"]:
        L.append("本次未编译（环境无 TeX 引擎），诊断由源码结构推导，见下表与「静态检查明细」。")
    elif not live:
        L.append("编译无诊断。")
    for x in live[:20] if b["attempted"] else []:
        rc = x.get("root_cause") or {}
        L.append("- **%s** `%s:%s` — %s" % (x.get("rule"), x.get("file") or "-",
                                            x.get("line") or "-", x.get("message", "")[:160]))
        if rc.get("explanation"):
            L.append("  - 根因（%s）：%s" % (rc.get("confidence"), rc["explanation"]))
    L.append("")
    L.append("## 补丁（每条都经重新编译验证）")
    L.append("")
    if not result["fixes"]["applied"]:
        L.append("无。")
    for p in result["fixes"]["applied"]:
        L.append("- `%s` **%s** `%s:%s` — %s" % (p.get("id"), p.get("rule"), p.get("file"),
                                                 p.get("line"), p.get("reason")))
        if p.get("new"):
            L.append("  - 改为：`%s`" % p["new"][:160].replace("\n", "\\n"))
    if result["fixes"]["rejected"]:
        L.append("")
        L.append("被回滚的补丁（试过但没让诊断集变好，已还原）：")
        for r in result["fixes"]["rejected"]:
            p = r.get("patch", {})
            L.append("- `%s` %s — %s" % (p.get("rule"), r.get("why"), p.get("file")))
    L.append("")
    L.append("## 完整性（防止“用删除换编译通过”）")
    L.append("")
    if result["integrity"]["clean"]:
        L.append("通过：没有 \\cite/\\ref/\\label/公式/图表被删除，也没有引入 \\sloppy、"
                 "\\iffalse 这类掩盖手段。")
    for f in result["integrity"]["findings"]:
        L.append("- **%s** %s" % (f.get("rule"), f.get("explanation")))
    L.append("")
    L.append("## 静态检查明细（不依赖编译器）")
    L.append("")
    detail = [f for f in result["static_checks"]["findings"]
              if f.get("severity") in ("error", "warning")]
    if not detail:
        L.append("无 error / warning 级问题。")
    else:
        L.append("| 规则 | 级别 | 位置 | 说明 |")
        L.append("|---|---|---|---|")
        for f in detail[:24]:
            loc = "`%s:%s`" % (f.get("file") or "-", f.get("line") or "-")
            desc = (f.get("explanation") or "").replace("|", "/")[:150]
            L.append("| `%s` | %s | %s | %s |" % (f.get("rule"), f.get("severity"), loc, desc))
        if len(detail) > 24:
            L.append("| … | | | 另有 %d 条见 `static-checks.json` |" % (len(detail) - 24))
    L.append("")
    over = result["static_checks"].get("overfull") or []
    if over:
        L.append("### 溢出盒子（Overfull \\hbox，按严重度排序）")
        L.append("")
        for o in over[:10]:
            L.append("- `%s:%s` %.1fpt (%s) — %s" % (o.get("file"), o.get("line"),
                                                     o.get("amount_pt"), o.get("kind"),
                                                     o.get("suggestion")))
        L.append("")
    L.append("## 还需要人确认的（Skill 不猜）")
    L.append("")
    if not result["human_review"]:
        L.append("无。")
    for h in result["human_review"][:20]:
        L.append("- **%s** `%s:%s` — %s" % (h.get("item"), h.get("file") or "-",
                                            h.get("line") or "-", h.get("why")))
    L.append("")
    L.append("## 不确定与限制")
    L.append("")
    if not result["uncertainties"]:
        L.append("无。")
    for u in result["uncertainties"]:
        L.append("- %s" % u)
    L.append("")
    L.append("## 怎么复现这份产物")
    L.append("")
    L.append("在交付目录根下运行：")
    L.append("")
    L.append("```bash")
    L.append("python3 %s/build.py" % result["deliverables"]["repro"])
    L.append("# 或在 Bash 环境下：bash %s/build.sh" % result["deliverables"]["repro"])
    L.append("```")
    L.append("")
    L.append("引擎、宏包版本与每个输入文件的 sha256 记在 `%s/versions.txt`。"
             % result["deliverables"]["repro"])
    return "\n".join(L) + "\n"


def write_report(path, result):
    T.write_text(path, format_report(result))


if __name__ == "__main__":
    sys.exit(main())
