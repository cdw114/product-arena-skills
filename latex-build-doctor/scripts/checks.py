#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
checks — static fidelity checks for a LaTeX project (no TeX installation required).

These checks exist because "it compiles" is not the same as "it is right". A document can
build cleanly while a \\ref points at nothing, a table's last row has one cell too many and
silently overflows the margin, an equation's units are typeset in italic math, or the
template's mandatory \\keywords block is missing.

Every finding carries: rule id, severity, file, line, the evidence it was derived from, and
whether the skill may fix it automatically (`auto_fixable`) or must hand it to a human.
"""

import os
import re

import texlib as T

# --------------------------------------------------------------------------------------
# tables and floats
# --------------------------------------------------------------------------------------

TABULAR_BEGIN_RE = re.compile(
    r"\\begin\s*\{(tabular\*?|tabularx|longtable|tabu|longtabu|array|supertabular)\}"
    r"\s*(?:\[[^\]]*\])?\s*")
RESIZE_WRAP_RE = re.compile(
    r"\\(resizebox|scalebox|adjustbox)\s*[{\[(]")
CAPTION_RE = re.compile(r"\\(?:sub)?caption(?:of)?\*?\s*(?:\[[^\]]*\])?\s*\{")
LABEL_RE = re.compile(r"\\label\s*\{([^}]*)\}")
SECTION_RE = re.compile(r"\\(?:section|subsection|subsubsection|chapter|paragraph)\*?\s*(?:\[[^\]]*\])?\s*\{")
NESTED_TABLE_RE = re.compile(
    r"\\(begin|end)\s*\{(tabular\*?|tabularx|longtable|tabu|longtabu|array|supertabular|"
    r"matrix|pmatrix|bmatrix|vmatrix|Bmatrix|smallmatrix|cases|aligned|split)\}"
)


def read_brace_group(text, pos):
    """Read a balanced {...} starting at or after `pos`. Returns (content, end_pos)."""
    i = pos
    n = len(text)
    while i < n and text[i] in " \t\n":
        i += 1
    if i >= n or text[i] != "{":
        return None, pos
    depth = 1
    j = i + 1
    while j < n and depth:
        if text[j] == "\\":
            j += 2
            continue
        if text[j] == "{":
            depth += 1
        elif text[j] == "}":
            depth -= 1
        j += 1
    if depth:
        return None, pos
    return text[i + 1:j - 1], j


def _skip_brace_group(text, pos):
    _content, end_pos = read_brace_group(text, pos)
    return end_pos if _content is not None else pos


def _collect_custom_column_types(proj):
    """Scan .tex/.cls/.sty files for \\newcolumntype{X}[nargs]{...} declarations."""
    custom = {}
    pat = re.compile(r"\\(?:new|renew)columntype\s*\{([^\s{}])\}\s*(?:\[(\d+)\])?")
    for rel in proj.files:
        if not rel.lower().endswith((".tex", ".ltx", ".cls", ".sty")):
            continue
        if not proj.exists(rel):
            continue
        try:
            txt = T.strip_comments(proj.text(rel))
        except OSError:
            continue
        for m in pat.finditer(txt):
            custom[m.group(1)] = int(m.group(2) or 0)
    return custom


def parse_column_spec_info(spec, custom_cols=None):
    """Return (cols, has_unknown) for a tabular column preamble."""
    cols = 0
    has_unknown = False
    i = 0
    n = len(spec)
    custom_cols = custom_cols or {}
    while i < n:
        ch = spec[i]
        if ch in " \t\r\n":
            i += 1
            continue
        if ch == "[":
            # an option list such as S[table-format=2.1]: its letters are not column types
            depth = 1
            i += 1
            while i < n and depth:
                if spec[i] == "[":
                    depth += 1
                elif spec[i] == "]":
                    depth -= 1
                i += 1
            continue
        if ch in custom_cols:
            cols += 1
            i += 1
            for _ in range(custom_cols[ch]):
                i = _skip_brace_group(spec, i)
            continue
        if ch in "lcrXSYs":
            cols += 1
            i += 1
        elif ch in "pmb":
            i = _skip_brace_group(spec, i + 1)
            cols += 1
        elif ch in "wW":
            i = _skip_brace_group(spec, i + 1)
            i = _skip_brace_group(spec, i)
            cols += 1
        elif ch == "D":
            i = _skip_brace_group(spec, i + 1)
            i = _skip_brace_group(spec, i)
            i = _skip_brace_group(spec, i)
            cols += 1
        elif ch == "*":
            m = re.match(r"\*\{(\d+)\}\{", spec[i:])
            if m:
                times = int(m.group(1))
                j = i + m.end()
                depth = 1
                k = j
                while k < n and depth:
                    if spec[k] == "{":
                        depth += 1
                    elif spec[k] == "}":
                        depth -= 1
                    k += 1
                inner = spec[j:k - 1]
                sub_cols, sub_unk = parse_column_spec_info(inner, custom_cols=custom_cols)
                cols += times * sub_cols
                has_unknown = has_unknown or sub_unk
                i = k
            else:
                i += 1
        elif ch in "|[]":
            i += 1
        elif ch in "@!><":
            i = _skip_brace_group(spec, i + 1)
        elif ch.isalpha():
            has_unknown = True
            i += 1
        else:
            i += 1
    return cols, has_unknown


def parse_column_spec(spec, custom_cols=None):
    """Count the columns a tabular preamble declares. Handles p{..}, *{n}{..}, @{}, >{..}."""
    cols, _ = parse_column_spec_info(spec, custom_cols=custom_cols)
    return cols


def _find_matching_end(txt, env, body_start):
    """Find matching \\end{env} allowing nested instances of the same environment."""
    pat = re.compile(r"\\(begin|end)\s*\{" + re.escape(env) + r"\}")
    depth = 1
    for m in pat.finditer(txt, body_start):
        if m.group(1) == "begin":
            depth += 1
        else:
            depth -= 1
            if depth == 0:
                return m.start()
    return -1


def _split_rows(body):
    """Split a tabular body on unescaped \\\\ or \\tabularnewline outside braces and nested envs."""
    rows, cur, depth, env_depth, i = [], [], 0, 0, 0
    n = len(body)
    while i < n:
        if body[i] == "\\":
            if body.startswith("\\begin", i) or body.startswith("\\end", i):
                nm = NESTED_TABLE_RE.match(body, i)
                if nm:
                    env_depth += 1 if nm.group(1) == "begin" else -1
                    if env_depth < 0:
                        env_depth = 0
                    cur.append(nm.group(0))
                    i = nm.end()
                    continue
            if depth == 0 and env_depth == 0:
                sep_end = None
                if i + 1 < n and body[i + 1] == "\\":
                    sep_end = i + 2
                elif body.startswith("\\tabularnewline", i) and (
                    i + 15 == n or not body[i + 15].isalpha()
                ):
                    sep_end = i + 15
                if sep_end is not None:
                    j = sep_end
                    if j < n and body[j] == "*":
                        j += 1
                    while j < n and body[j] in " \t":
                        j += 1
                    if j < n and body[j] == "[":
                        k = j + 1
                        bdepth = 1
                        while k < n and bdepth:
                            if body[k] == "[":
                                bdepth += 1
                            elif body[k] == "]":
                                bdepth -= 1
                            k += 1
                        j = k
                    rows.append("".join(cur))
                    cur = []
                    i = j
                    continue
            cur.append(body[i:i + 2])
            i += 2
            continue
        ch = body[i]
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
        cur.append(ch)
        i += 1
    if "".join(cur).strip():
        rows.append("".join(cur))
    return rows


_DIRECTIVE_NO_ARG = (
    "toprule", "midrule", "bottomrule", "hline", "endfirsthead", "endhead",
    "endfoot", "endlastfoot", "centering", "small", "footnotesize",
    "scriptsize", "tiny", "normalsize",
)
_DIRECTIVE_ONE_BRACE = (
    "cline", "noalign", "label", "arraystretch",
)


def _strip_leading_table_directives(row):
    """Remove leading rule/formatting macros so header/data rows are checked accurately."""
    s = row.strip()
    while s:
        if not s.startswith("\\"):
            break
        m = re.match(r"^\\([A-Za-z@]+\*?)", s)
        if not m:
            break
        cmd = m.group(1)
        pos = m.end()
        if cmd in _DIRECTIVE_NO_ARG:
            s = s[pos:].lstrip()
            continue
        if cmd in _DIRECTIVE_ONE_BRACE:
            c, endp = read_brace_group(s, pos)
            if c is not None:
                s = s[endp:].lstrip()
                continue
        if cmd in ("cmidrule",):
            p = pos
            while p < len(s) and s[p] in " \t":
                p += 1
            if p < len(s) and s[p] == "(":
                q = s.find(")", p)
                if q != -1:
                    p = q + 1
            c, endp = read_brace_group(s, p)
            if c is not None:
                s = s[endp:].lstrip()
                continue
        if cmd == "addlinespace":
            p = pos
            while p < len(s) and s[p] in " \t":
                p += 1
            if p < len(s) and s[p] == "[":
                q = s.find("]", p)
                if q != -1:
                    p = q + 1
            s = s[p:].lstrip()
            continue
        if cmd in ("rowcolor", "caption", "caption*"):
            p = pos
            while p < len(s) and s[p] in " \t":
                p += 1
            if p < len(s) and s[p] == "[":
                q = s.find("]", p)
                if q != -1:
                    p = q + 1
            c, endp = read_brace_group(s, p)
            if c is not None:
                s = s[endp:].lstrip()
                continue
        if cmd in ("setlength", "renewcommand"):
            c1, end1 = read_brace_group(s, pos)
            c2, end2 = read_brace_group(s, end1) if c1 is not None else (None, pos)
            if c2 is not None:
                s = s[end2:].lstrip()
                continue
        if cmd == "specialrule":
            p = pos
            ok = True
            for _ in range(3):
                c, p = read_brace_group(s, p)
                if c is None:
                    ok = False
                    break
            if ok:
                s = s[p:].lstrip()
                continue
        break
    return s


def _count_cells(row, base_cols):
    """Cells in one row: '&' separators plus the extra columns each \\multicolumn claims."""
    depth = 0
    env_depth = 0
    cells = 1
    i = 0
    n = len(row)
    while i < n:
        ch = row[i]
        if ch == "\\":
            if row.startswith("\\begin", i) or row.startswith("\\end", i):
                nm = NESTED_TABLE_RE.match(row, i)
                if nm:
                    env_depth += 1 if nm.group(1) == "begin" else -1
                    if env_depth < 0:
                        env_depth = 0
                    i = nm.end()
                    continue
            if depth == 0 and env_depth == 0 and row.startswith("\\multicolumn", i):
                m = re.match(r"\\multicolumn\s*\{(\d+)\}", row[i:])
                if m:
                    cells += max(int(m.group(1)) - 1, 0)
            i += 2
            continue
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
        elif ch == "&" and depth == 0 and env_depth == 0:
            cells += 1
        i += 1
    return cells


def check_tables(proj):
    findings = []
    custom_cols = _collect_custom_column_types(proj)
    for rel in proj.tex_files():
        if not proj.exists(rel):
            continue
        try:
            txt = T.strip_comments(T.mask_verbatim(proj.text(rel)))
        except OSError:
            continue
        for m in TABULAR_BEGIN_RE.finditer(txt):
            env = m.group(1)
            # column preamble: tabularx/tabu take a width first, everything else does not
            pos = m.end()
            spec_inner = ""
            if env in ("tabularx", "tabu", "longtabu", "tabular*"):
                _width, pos = read_brace_group(txt, pos)
                spec_inner, pos = read_brace_group(txt, pos)
            else:
                spec_inner, pos = read_brace_group(txt, pos)
            if spec_inner is None:
                spec_inner = ""
            body_start = pos if pos else m.end()
            endtok = "\\end{%s}" % env
            end_idx = _find_matching_end(txt, env, body_start)
            body = txt[body_start:end_idx] if end_idx != -1 else txt[body_start:body_start + 20000]
            ncols, has_unknown = parse_column_spec_info(spec_inner, custom_cols=custom_cols)
            begin_line = T.line_of_offset(txt, m.start())
            if end_idx == -1:
                findings.append({
                    "kind": "table", "rule": "T-UNCLOSED", "severity": "error",
                    "file": rel, "line": begin_line,
                    "explanation": "%s is never closed with %s" % (env, endtok),
                    "auto_fixable": True,
                })
                continue
            if ncols == 0 or has_unknown:
                findings.append({
                    "kind": "table", "rule": "T-NO-COLSPEC", "severity": "warning",
                    "file": rel, "line": begin_line, "spec": spec_inner[:80],
                    "explanation": "column preamble could not be fully parsed, so cell counts cannot be verified",
                    "auto_fixable": False,
                })
                continue
            # row-by-row cell count
            split_rows = _split_rows(body)
            for ri, row in enumerate(split_rows):
                stripped = _strip_leading_table_directives(row)
                if not stripped:
                    continue
                cells = _count_cells(stripped, ncols)
                if cells != ncols:
                    row_off = body.find(stripped)
                    if row_off == -1:
                        row_off = body.find(row)
                    row_line = begin_line + body[:max(row_off, 0) + 1].count("\n") if row_off != -1 else begin_line
                    findings.append({
                        "kind": "table", "rule": "T-CELL-MISMATCH", "severity": "error",
                        "file": rel, "line": row_line,
                        "declared_columns": ncols, "cells_in_row": cells,
                        "row_excerpt": stripped[:120],
                        "explanation": "row %d has %d cells but the preamble declares %d columns; "
                                       "the extra '&' shifts every later column and usually pushes "
                                       "the table past the margin" % (ri + 1, cells, ncols),
                        "auto_fixable": False,
                    })
            # width risk
            longest = max([len(r) for r in split_rows] or [0])
            if ncols >= 9 or (ncols >= 5 and longest > 260):
                findings.append({
                    "kind": "table", "rule": "T-WIDTH-RISK", "severity": "warning",
                    "file": rel, "line": begin_line, "declared_columns": ncols,
                    "longest_row_chars": longest,
                    "explanation": "%d columns with up to %d characters on one row is very likely "
                                   "to exceed \\textwidth" % (ncols, longest),
                    "suggestion": "tabularx with an X column, or \\begin{sidewaystable} for a "
                                  "table that is wider than it is tall",
                    "auto_fixable": False,
                })
            if env == "longtable" and "\\endfirsthead" not in body and "\\endhead" not in body:
                findings.append({
                    "kind": "table", "rule": "T-LONGTABLE-NO-HEAD", "severity": "warning",
                    "file": rel, "line": begin_line,
                    "explanation": "longtable without \\endfirsthead/\\endhead repeats no header "
                                   "on continuation pages",
                    "auto_fixable": False,
                })
    # scaling instead of fixing: the task statement explicitly forbids masking overflow
    for rel in proj.tex_files():
        if not proj.exists(rel):
            continue
        try:
            txt = T.strip_comments(T.mask_verbatim(proj.text(rel)))
        except OSError:
            continue
        for m in RESIZE_WRAP_RE.finditer(txt):
            window = txt[m.start():m.start() + 400]
            if "tabular" in window or "table" in window:
                findings.append({
                    "kind": "table", "rule": "T-SCALED-TO-FIT", "severity": "warning",
                    "file": rel, "line": T.line_of_offset(txt, m.start()),
                    "explanation": "\\%s is scaling a table to fit. The width problem still exists; "
                                   "it has only been hidden, and the font size no longer matches "
                                   "the rest of the document." % m.group(1),
                    "suggestion": "re-flow the table (tabularx / p{} / sideways) instead of scaling",
                    "auto_fixable": False,
                })
    return findings


# --------------------------------------------------------------------------------------
# math
# --------------------------------------------------------------------------------------

UNIT_RE = re.compile(
    r"(?<![\w\\])-?\d+(?:\.\d+)?\s*(?:kg|g|mg|μg|ng|m|cm|mm|μm|nm|km|s|ms|μs|ns|min|h|K|°C|"
    r"mol|mmol|Pa|kPa|MPa|GPa|N|J|kJ|W|kW|V|mV|A|mA|Hz|kHz|MHz|GHz|eV|keV|MeV|GeV|T|mT|"
    r"bar|atm|L|mL|μL|rpm|dB|%)(?![A-Za-z])")
MATH_SPAN_RE = re.compile(r"(?<!\\)\$(.{1,400}?)(?<!\\)\$|\\\[(.{1,2000}?)\\\]", re.S)
MATH_ENVS_RE = re.compile(
    r"\\begin\{(equation\*?|align\*?|gather\*?|multline\*?|eqnarray\*?|displaymath)\}(.*?)"
    r"\\end\{\1\}", re.S)


def check_math(proj):
    findings = []
    label_seen = {}
    for rel in proj.tex_files():
        if not proj.exists(rel):
            continue
        try:
            raw = proj.text(rel)
        except OSError:
            continue
        txt = T.strip_comments(T.mask_verbatim(raw))
        n_left = len(re.findall(r"\\left(?![A-Za-z])", txt))
        n_right = len(re.findall(r"\\right(?![A-Za-z])", txt))
        if n_left != n_right:
            findings.append({
                "kind": "math", "rule": "M-LEFT-RIGHT", "severity": "error", "file": rel,
                "line": None, "left": n_left, "right": n_right,
                "explanation": "\\left and \\right are unbalanced (%d vs %d); TeX reports this as "
                               "'Missing \\right' at the end of the group, not where the pair broke"
                               % (n_left, n_right),
                "auto_fixable": False,
            })
        # units typeset in math italic — unit errors hide in equations as often as in $..$
        math_spans = []
        for m in MATH_SPAN_RE.finditer(txt):
            math_spans.append((m.start(), m.group(1) or m.group(2) or ""))
        for m in MATH_ENVS_RE.finditer(txt):
            math_spans.append((m.start(), m.group(2) or ""))
        for start_off, span in math_spans:
            um = UNIT_RE.search(span)
            if not um:
                continue
            raw_unit = um.group(0).strip()
            num = re.match(r"^(-?\d+(?:\.\d+)?)\s*(.*)$", raw_unit)
            value, unit = (num.group(1), num.group(2)) if num else (raw_unit, "")
            findings.append({
                "kind": "math", "rule": "M-UNIT-ITALIC", "severity": "warning", "file": rel,
                "line": T.line_of_offset(txt, start_off),
                "excerpt": span[max(0, um.start() - 20):um.end() + 10].strip(),
                "explanation": "a number-with-unit appears inside math mode, so the unit is "
                               "typeset in italic math font and the spacing is wrong",
                "suggestion": "\\SI{%s}{%s} (siunitx) or %s\\,\\mathrm{%s}"
                              % (value, unit, value, unit),
                "auto_fixable": False,
            })
        # equations: alignment markers and duplicate labels
        for m in MATH_ENVS_RE.finditer(txt):
            env, body = m.group(1), m.group(2)
            if env.startswith(("align", "eqnarray")) and "&" not in body:
                findings.append({
                    "kind": "math", "rule": "M-ALIGN-NO-AMP", "severity": "warning", "file": rel,
                    "line": T.line_of_offset(txt, m.start()),
                    "explanation": "align without '&' produces one right-aligned column instead of "
                                   "aligned relations",
                    "auto_fixable": False,
                })
            for lm in LABEL_RE.finditer(body):
                key = lm.group(1).strip()
                if key in label_seen:
                    findings.append({
                        "kind": "math", "rule": "M-DUPLICATE-LABEL", "severity": "error",
                        "file": rel, "line": T.line_of_offset(txt, m.start()),
                        "key": key, "first_defined": label_seen[key],
                        "explanation": "the same \\label appears twice; \\ref resolves to whichever "
                                       "one the .aux saw last",
                        "auto_fixable": False,
                    })
                else:
                    label_seen[key] = "%s:%s" % (rel, T.line_of_offset(txt, lm.start()))
    return findings


# --------------------------------------------------------------------------------------
# cross references, citations, graphics, includes
# --------------------------------------------------------------------------------------

def check_references(proj, scan, aux=None):
    findings = []
    label_map = {}
    for l in scan["labels"]:
        label_map.setdefault(l["key"], []).append(l)
    for key, defs in label_map.items():
        if len(defs) > 1:
            findings.append({
                "kind": "reference", "rule": "X-DUPLICATE-LABEL", "severity": "error",
                "key": key, "definitions": defs[:5],
                "explanation": "duplicate \\label{%s}; \\ref cannot be trusted" % key,
                "auto_fixable": False,
            })
    for r in scan["references"]:
        if r["key"] not in label_map:
            findings.append({
                "kind": "reference", "rule": "X-REF-WITHOUT-LABEL", "severity": "error",
                "file": r["file"], "line": r["line"], "key": r["key"],
                "explanation": "\\ref{%s} has no \\label{%s} anywhere in the project, so the "
                               "compiled PDF prints '??'" % (r["key"], r["key"]),
                "auto_fixable": False,
            })
    for l in scan["labels"]:
        if not any(l["key"] == r["key"] for r in scan["references"]):
            findings.append({
                "kind": "reference", "rule": "X-LABEL-UNUSED", "severity": "info",
                "file": l["file"], "line": l["line"], "key": l["key"],
                "explanation": "label is defined but never referenced",
                "auto_fixable": False,
            })
    # a \label before its \caption takes the section number instead of the float number
    subfloat_re = re.compile(r"\\begin\s*\{(subfigure|subtable|minipage)\*?\}.*?\\end\{\1\*?\}", re.S)
    for rel in proj.tex_files():
        if not proj.exists(rel):
            continue
        try:
            txt = T.strip_comments(T.mask_verbatim(proj.text(rel)))
        except OSError:
            continue
        for m in re.finditer(r"\\begin\s*\{(figure|table)\*?\}", txt):
            end = txt.find("\\end{%s" % m.group(1), m.end())
            body = txt[m.end():end if end != -1 else m.end() + 4000]
            outer_body = subfloat_re.sub(lambda sm: "\n" * sm.group(0).count("\n"), body)
            cap = CAPTION_RE.search(outer_body)
            lab = LABEL_RE.search(outer_body)
            if cap and lab and lab.start() < cap.start():
                findings.append({
                    "kind": "reference", "rule": "X-LABEL-BEFORE-CAPTION", "severity": "error",
                    "file": rel,
                    "line": T.line_of_offset(txt, m.start()) + outer_body[:lab.start()].count("\n"),
                    "explanation": "\\label comes before \\caption inside a float, so it captures "
                                   "the enclosing section counter and every \\ref to the figure "
                                   "prints the wrong number",
                    "auto_fixable": False,
                    "fix": "move \\label after \\caption",
                })
    return findings


def check_citations(proj, closure, bibs, scan=None):
    findings = []
    scan = scan or {"citations": [], "references": [], "labels": []}
    first_cite = {}
    for c in scan.get("citations", []):
        first_cite.setdefault(c["key"], c)
    for key in closure["citations_without_entry"]:
        where = first_cite.get(key) or {}
        findings.append({
            "kind": "citation", "rule": "C-CITE-NO-ENTRY", "severity": "error", "key": key,
            "file": where.get("file"), "line": where.get("line"),
            "explanation": "\\cite{%s} but no .bib entry has that key; BibTeX leaves it as [?]" % key,
            "auto_fixable": False,
        })
    for bib in bibs:
        if not bib["exists"]:
            findings.append({
                "kind": "citation", "rule": "C-BIB-MISSING", "severity": "error",
                "path": bib["path"],
                "explanation": "the .bib file named by \\bibliography does not exist",
                "auto_fixable": False,
            })
        for problem in bib.get("problems", []):
            findings.append({
                "kind": "citation", "rule": "C-BIB-MALFORMED", "severity": "error",
                "path": bib["path"], "detail": problem,
                "explanation": "a malformed .bib makes bibtex abort and leaves the bibliography empty",
                "auto_fixable": False,
            })
        for entry in bib.get("entries", []):
            required = {"article": ("author", "title", "journal", "year"),
                        "inproceedings": ("author", "title", "booktitle", "year"),
                        "book": ("author", "title", "publisher", "year"),
                        "phdthesis": ("author", "title", "school", "year"),
                        "misc": ("title",)}.get(entry["type"], ())
            fields_set = set(entry["fields"])
            if "date" in fields_set:
                fields_set.add("year")
            if "journaltitle" in fields_set:
                fields_set.add("journal")
            missing = [f for f in required if f not in fields_set]
            if missing:
                findings.append({
                    "kind": "citation", "rule": "C-BIB-FIELD-MISSING", "severity": "warning",
                    "path": bib["path"], "entry": entry["key"], "missing": missing,
                    "explanation": "entry lacks %s; the formatted reference will have holes"
                                   % ", ".join(missing),
                    "auto_fixable": False,
                })
    if closure["citations_without_entry"] and not proj.bib_files:
        pass  # covered by C-CITE-NO-ENTRY
    return findings


GRAPHICS_RE = re.compile(
    r"\\includegraphics\*?\s*(?:\[[^\]]*\])?\s*\{([^}]*)\}")
GRAPHIC_EXTS = ("", ".pdf", ".png", ".jpg", ".jpeg", ".eps", ".PDF", ".PNG", ".JPG")


def check_graphics(proj):
    findings = []
    search_dirs = [""]
    tex_texts = []
    for rel in proj.tex_files():
        if not proj.exists(rel):
            continue
        try:
            txt = T.strip_comments(T.mask_verbatim(proj.text(rel)))
        except OSError:
            continue
        tex_texts.append((rel, txt))
        gp = re.search(r"\\graphicspath\s*\{((?:\s*\{[^{}]*\})+)\s*\}", txt)
        if gp:
            for d in re.findall(r"\{([^{}]*)\}", gp.group(1)):
                if d.strip() and d.strip() not in search_dirs:
                    search_dirs.append(d.strip())
    main_dir = os.path.dirname(proj.main) if proj.main else ""
    for rel, txt in tex_texts:
        base_dir = os.path.dirname(rel)
        for m in GRAPHICS_RE.finditer(txt):
            name = m.group(1).strip()
            if not name or "\\" in name or "#" in name:
                continue
            candidates = []
            seen = set()

            def _add(p):
                norm = p.replace("\\", "/")
                if norm not in seen:
                    seen.add(norm)
                    candidates.append(norm)

            for ext in GRAPHIC_EXTS:
                _add(name + ext)
                if main_dir:
                    _add(os.path.join(main_dir, name + ext))
                if base_dir:
                    _add(os.path.join(base_dir, name + ext))
                for d in search_dirs:
                    if not d:
                        continue
                    sd = d.rstrip("/\\")
                    _add(os.path.join(sd, name + ext))
                    if main_dir:
                        _add(os.path.join(main_dir, sd, name + ext))
                    if base_dir:
                        _add(os.path.join(base_dir, sd, name + ext))
            if not any(os.path.isfile(proj.abs(c)) for c in candidates):
                findings.append({
                    "kind": "graphics", "rule": "G-GRAPHIC-MISSING", "severity": "error",
                    "file": rel, "line": T.line_of_offset(txt, m.start()), "target": name,
                    "searched": candidates[:6],
                    "explanation": "\\includegraphics{%s} resolves to no file; pdfTeX stops with "
                                   "'File not found'" % name,
                    "auto_fixable": False,
                })
    return findings


def check_includes(proj):
    findings = []
    for from_rel, requested in proj.missing_includes:
        findings.append({
            "kind": "include", "rule": "I-INCLUDE-MISSING", "severity": "error",
            "file": from_rel, "target": requested,
            "explanation": "\\input/\\include{%s} names a file that is neither in the project nor "
                           "on the TeX search path" % requested,
            "auto_fixable": False,
        })
    return findings


# --------------------------------------------------------------------------------------
# template compliance
# --------------------------------------------------------------------------------------

CORE_REQUIRED = [
    ("\\documentclass", r"\\documentclass"),
    ("document environment", r"\\begin\s*\{document\}"),
    ("\\end{document}", r"\\end\s*\{document\}"),
]


def _class_options_from_cls(cls_path):
    """Read \\DeclareOption{...} names out of a class file shipped with the project."""
    if not os.path.isfile(cls_path):
        return None
    text, _ = T.read_text(cls_path)
    text = T.strip_comments(text)
    names = set(re.findall(r"\\DeclareOption\*?\s*\{([^}]*)\}", text))
    names.update(re.findall(r"\\DeclareOption\s*\{([^}]*)\}", text))
    executes = re.findall(r"\\ExecuteOptions\s*\{([^}]*)\}", text)
    for e in executes:
        for n in e.split(","):
            if n.strip():
                names.add(n.strip())
    parents = re.findall(r"\\LoadClass\s*(?:\[[^\]]*\])?\s*\{([^}]*)\}", text)
    return {"options": sorted(names), "loads": parents}


def check_template(proj, engines=None):
    findings = []
    if not proj.main:
        return [{
            "kind": "template", "rule": "P-NO-MAIN", "severity": "error",
            "explanation": "no LaTeX entry point found (no file with \\documentclass)",
            "auto_fixable": False,
        }]
    main_text = T.strip_comments(T.mask_verbatim(proj.text(proj.main)))
    all_parts = [main_text]
    for rel in proj.tex_files():
        if rel != proj.main and proj.exists(rel):
            try:
                all_parts.append(T.strip_comments(T.mask_verbatim(proj.text(rel))))
            except OSError:
                continue
    all_tex_text = "\n".join(all_parts)
    for label, pattern in CORE_REQUIRED:
        if not re.search(pattern, main_text):
            findings.append({
                "kind": "template", "rule": "P-CORE-MISSING", "severity": "error",
                "file": proj.main, "what": label,
                "explanation": "the main file has no %s" % label,
                "auto_fixable": label != "\\documentclass",
            })
    # title block (may be set in an \input preamble/frontmatter file)
    has_maketitle = bool(re.search(r"\\maketitle", all_tex_text))
    for cmd, rule, sev in (("\\title", "P-TITLE-MISSING", "error"),
                           ("\\author", "P-AUTHOR-MISSING", "error")):
        if has_maketitle and not re.search(re.escape(cmd) + r"\s*(?:\[[^\]]*\])?\s*\{", all_tex_text):
            findings.append({
                "kind": "template", "rule": rule, "severity": sev, "file": proj.main,
                "explanation": "\\maketitle is used but %s is never set, so the title block is empty"
                               % cmd,
                "auto_fixable": False,
            })
    if not re.search(r"\\begin\s*\{abstract\}", all_tex_text) and "abstract" in all_tex_text.lower():
        findings.append({
            "kind": "template", "rule": "P-ABSTRACT-NOT-ENV", "severity": "warning",
            "file": proj.main,
            "explanation": "the word 'abstract' appears but there is no abstract environment",
            "auto_fixable": False,
        })
    # bibliography wiring (supports \bibliography, \printbibliography, or inline thebibliography)
    has_bib_cmd = bool(re.search(r"\\(bibliography|printbibliography)\b|\\begin\s*\{thebibliography\}", all_tex_text))
    has_cite = False
    for cm in T.CITE_CMD_RE.finditer(all_tex_text):
        line_start = all_tex_text.rfind("\n", 0, cm.start()) + 1
        if not re.search(r"\\(?:re|provide)?command\*?\s*\{\s*$|\\def\s*$", all_tex_text[line_start:cm.start()]):
            has_cite = True
            break
    if has_cite and not has_bib_cmd:
        findings.append({
            "kind": "template", "rule": "P-BIB-NOT-WIRED", "severity": "error",
            "file": proj.main,
            "explanation": "\\cite is used but there is no \\bibliography, \\printbibliography, or "
                           "thebibliography environment, so no bibliography is generated",
            "auto_fixable": False,
        })
    # class availability
    cls = proj.documentclass
    if cls:
        local = None
        main_dir = os.path.dirname(proj.main) if proj.main else ""
        cands = [proj.abs(cls + ".cls")]
        if main_dir:
            cands.append(proj.abs(os.path.join(main_dir, cls + ".cls")))
        cands.append(proj.abs(os.path.join("tex", cls + ".cls")))
        for f in proj.files:
            if os.path.basename(f).lower() == (cls + ".cls").lower():
                cands.append(proj.abs(f))
        for cand in cands:
            if os.path.isfile(cand):
                local = cand
                break
        if local:
            info = _class_options_from_cls(local)
            if info and proj.documentclass_opts:
                requested = [o.strip() for o in proj.documentclass_opts.split(",") if o.strip()]
                unknown = [o for o in requested if o.split("=")[0] not in info["options"]]
                if unknown:
                    findings.append({
                        "kind": "template", "rule": "P-CLASS-OPTION-UNKNOWN", "severity": "warning",
                        "file": proj.main, "class": cls, "unknown_options": unknown,
                        "declared_options": info["options"][:40],
                        "explanation": "the class file does not declare these options; LaTeX ignores "
                                       "them silently, so the layout silently differs from the "
                                       "template's intent",
                        "auto_fixable": False,
                    })
        else:
            kq = T.kpsewhich(cls + ".cls") if (engines is None or engines.get("kpsewhich", {}).get("available")) else {"checked": False}
            if kq.get("checked") and not kq.get("found"):
                findings.append({
                    "kind": "template", "rule": "P-CLASS-UNAVAILABLE", "severity": "error",
                    "file": proj.main, "class": cls,
                    "explanation": "the class file %s.cls is neither shipped with the project nor "
                                   "installed, which is the single most common reason a template "
                                   "submission cannot build anywhere else" % cls,
                    "auto_fixable": False,
                })
    # required sibling files named by the class
    return findings


# --------------------------------------------------------------------------------------
# anti-cheat: did the repair remove the thing that was being built?
# --------------------------------------------------------------------------------------

FORBIDDEN_INTRODUCTIONS = {
    r"\\sloppy": "\\sloppy hides an overfull line instead of fixing the paragraph",
    r"\\tolerance\s*=\s*[0-9]{4,}": "a huge \\tolerance suppresses badness warnings rather than fixing layout",
    r"\\hbadness\s*=\s*[0-9]{4,}": "\\hbadness is raised to silence under/overfull reports",
    r"\\vfuzz\s*=\s*[0-9]+pt": "\\vfuzz silences box warnings",
    r"\\iffalse": "\\iffalse comments out live content",
    r"\\tracingall": "\\tracingall is a debugging switch, not a fix",
    r"\\nonstopmode": "\\nonstopmode inside the source forces the build past errors",
    r"\\batchmode": "\\batchmode inside the source forces the build past errors",
    r"\\scrollmode": "\\scrollmode inside the source hides the interaction that reveals errors",
}
CONTENT_TOKENS = ("\\cite", "\\ref", "\\eqref", "\\autoref", "\\cref", "\\label",
                  "\\includegraphics", "\\begin{equation", "\\begin{align",
                  "\\section", "\\caption", "\\bibitem")


def _scan_tokens(proj, rel_list):
    out = {t: 0 for t in CONTENT_TOKENS}
    for rel in rel_list:
        if not proj.exists(rel):
            continue
        try:
            txt = T.strip_comments(proj.text(rel))
        except OSError:
            continue
        for t in CONTENT_TOKENS:
            if t in ("\\section",):
                out[t] += len(re.findall(r"\\section\b", txt))
            elif t in ("\\begin{equation", "\\begin{align"):
                out[t] += len(re.findall(re.escape(t) + r"\*?\}", txt))
            else:
                out[t] += len(re.findall(re.escape(t) + r"\b", txt))
    return out


def anti_cheat(proj_before, proj_after, rel_list=None):
    """Compare the repaired tree against the input snapshot: no content may silently vanish."""
    rels = rel_list or sorted(set(proj_before.tex_files()) | set(proj_after.tex_files()))
    before = _scan_tokens(proj_before, rels)
    after = _scan_tokens(proj_after, rels)
    before_keys = T.scan_citations_and_refs(proj_before, rels)
    after_keys = T.scan_citations_and_refs(proj_after, rels)
    findings = []
    for category in ("citations", "references", "labels"):
        removed = {e["key"] for e in before_keys[category]} - {e["key"] for e in after_keys[category]}
        if removed:
            findings.append({"kind": "integrity", "rule": "A-KEY-REMOVED", "severity": "error",
                             "explanation": "%s keys disappeared: %s" % (category, ", ".join(sorted(removed))),
                             "auto_fixable": False})
    for token in CONTENT_TOKENS:
        b, a = before[token], after[token]
        if a < b:
            math_tokens = ("\\begin{equation", "\\begin{align")
            exchanged_math = (token in math_tokens and
                              sum(after[t] for t in math_tokens) >= sum(before[t] for t in math_tokens))
            severity = "warning" if exchanged_math else "error"
            findings.append({
                "kind": "integrity", "rule": "A-CONTENT-REMOVED", "severity": severity,
                "token": token, "before": b, "after": a,
                "explanation": "%d occurrence(s) of %s disappeared during the repair. A build "
                               "that succeeds because the content was deleted is not a fix."
                               % (b - a, token),
                "auto_fixable": False,
            })
    for rel in rels:
        if not proj_after.exists(rel):
            continue
        try:
            txt = T.strip_comments(proj_after.text(rel))
            orig = T.strip_comments(proj_before.text(rel))
        except OSError:
            continue
        for pattern, why in FORBIDDEN_INTRODUCTIONS.items():
            if re.search(pattern, txt) and not re.search(pattern, orig):
                findings.append({
                    "kind": "integrity", "rule": "A-SUPPRESSION-INTRODUCED", "severity": "error",
                    "file": rel, "pattern": pattern, "explanation": why,
                    "auto_fixable": False,
                })
    # net content shrinkage per file (>3% of non-blank characters, excluding comments)
    for rel in rels:
        if not proj_after.exists(rel):
            continue
        try:
            a = T.strip_comments(proj_after.text(rel))
            b = T.strip_comments(proj_before.text(rel))
        except OSError:
            continue
        ca = len(re.sub(r"\s+", "", a))
        cb = len(re.sub(r"\s+", "", b))
        if cb > 200 and ca < cb * 0.97:
            findings.append({
                "kind": "integrity", "rule": "A-TEXT-SHRUNK", "severity": "warning",
                "file": rel, "chars_before": cb, "chars_after": ca,
                "delta_pct": round(100.0 * (ca - cb) / cb, 1),
                "explanation": "the file lost more than 3%% of its non-blank characters",
                "auto_fixable": False,
            })
    return findings


# --------------------------------------------------------------------------------------
# overfull boxes: reported by the compiler, interpreted here
# --------------------------------------------------------------------------------------

def analyse_overfull(diags, max_items=25, proj=None):
    """Turn over/underfull warnings into an actionable list, worst first."""
    items = []
    file_cache = {}

    def _context_kind(file_rel, line_no, line_end):
        if proj is None or not file_rel or not isinstance(line_no, int) or line_no < 1:
            return None
        if file_rel not in file_cache:
            try:
                file_cache[file_rel] = proj.text(file_rel).replace("\r\n", "\n").split("\n")
            except OSError:
                file_cache[file_rel] = None
        lines = file_cache[file_rel]
        if not lines:
            return None
        lo = max(0, line_no - 4)
        hi = min(len(lines), (line_end or line_no) + 2)
        snippet = "\n".join(lines[lo:hi])
        if re.search(r"\\begin\s*\{(tabular\*?|tabularx|longtable|tabu|array|table\*?)\}", snippet):
            return "table-or-alignment"
        if re.search(r"\\begin\s*\{(equation\*?|align\*?|gather\*?|multline\*?|eqnarray\*?)\}", snippet):
            return "math"
        return None

    for d in diags:
        if d.kind != "overfull":
            continue
        ctx = d.context or {}
        amount = ctx.get("amount_pt") or 0.0
        where = (ctx.get("where") or "").lower()
        if "alignment" in where or "longtable" in where:
            kind = "table-or-alignment"
        else:
            kind = _context_kind(d.file, d.line, ctx.get("line_end")) or "paragraph"
        where_suffix = ""
        if where:
            where_suffix = (" " + where) if where.startswith(("in ", "at ")) else (" in " + where)
        if kind == "table-or-alignment":
            sugg = "reduce column count, use tabularx/p{} or rotate the table"
        elif kind == "math":
            sugg = "break the long equation across lines using split/aligned/multline"
        else:
            sugg = "rewrite the sentence or add a hyphenation point; do not scale the box"
        items.append({
            "severity": "error" if amount > 10 else "warning",
            "file": d.file, "line": d.line, "amount_pt": amount, "kind": kind,
            "box": ctx.get("box"), "type": ctx.get("type"),
            "explanation": ("%s \\%s by %.1fpt%s" % (ctx.get("type"), ctx.get("box"), amount,
                                                    where_suffix)),
            "suggestion": sugg,
        })
    items.sort(key=lambda x: -x["amount_pt"])
    return items[:max_items]


# --------------------------------------------------------------------------------------
# aggregate
# --------------------------------------------------------------------------------------

def run_static_checks(proj, bibs=None, engines=None):
    """All checks in one call. Returns findings + the closure summary they were based on."""
    scan = T.scan_citations_and_refs(proj)
    bibs = bibs or []
    closure = T.compute_bib_closure(proj, scan=scan, bib_entries=bibs)
    findings = []
    findings += check_template(proj, engines=engines)
    findings += check_includes(proj)
    findings += check_graphics(proj)
    findings += check_references(proj, scan)
    findings += check_citations(proj, closure, bibs, scan=scan)
    findings += check_tables(proj)
    findings += check_math(proj)
    for f in findings:
        f.setdefault("auto_fixable", False)
    order = {"error": 0, "warning": 1, "info": 2}
    findings.sort(key=lambda f: (order.get(f.get("severity"), 3), f.get("rule", ""),
                                f.get("file") or "", f.get("line") or 0))
    summary = {"total": len(findings),
               "errors": len([f for f in findings if f.get("severity") == "error"]),
               "warnings": len([f for f in findings if f.get("severity") == "warning"]),
               "info": len([f for f in findings if f.get("severity") == "info"]),
               "by_rule": {}}
    for f in findings:
        summary["by_rule"][f["rule"]] = summary["by_rule"].get(f["rule"], 0) + 1
    return {"findings": findings, "summary": summary, "closure": closure, "scan": scan}
