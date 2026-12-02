#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
selftest — regression suite for latex-build-doctor.

Runs without a TeX installation: it exercises the deterministic layers (discovery, log
parsing, root-cause attribution, structural audit, static checks, patch engine, integrity
guard, contract satisfaction) and one end-to-end run of doctor.py in static-only mode.

    python3 scripts/selftest.py            # summary + exit code
    python3 scripts/selftest.py --verbose  # one line per assertion

Exit code 0 only when every assertion passes.
"""

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
from unittest.mock import patch

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)

import texlib as T
import checks as C
import doctor as D

FIX = os.path.join(ROOT, "tests", "fixtures")
VERBOSE = "--verbose" in sys.argv
RESULTS = []


def tmpdir():
    """A writable scratch directory.

    Deliberately built with os.makedirs + a uuid rather than tempfile.mkdtemp: under some
    confinement layers a directory created by mkdtemp is not writable by the same process,
    and a test suite that cannot write is useless. Cleanup is the caller's rmtree.
    """
    import uuid
    bases = [os.environ.get("LB_TEST_TMP"), os.path.join(ROOT, ".selftest-tmp"),
             os.path.join(os.getcwd(), ".selftest-tmp")]
    for base in bases:
        if not base:
            continue
        try:
            os.makedirs(base, exist_ok=True)
            d = os.path.join(base, "t-" + uuid.uuid4().hex[:12])
            os.makedirs(d)
            probe = os.path.join(d, "_probe")
            os.makedirs(probe)
            os.rmdir(probe)
            return d
        except OSError:
            continue
    import tempfile as _tf
    return _tf.mkdtemp()


def check(name, cond, detail=""):
    RESULTS.append((name, bool(cond), detail))
    if VERBOSE or not cond:
        sys.stderr.write("%s %s%s\n" % ("PASS" if cond else "FAIL", name,
                                        ("  <- " + str(detail)) if detail and not cond else ""))
    return bool(cond)


def eq(name, got, want):
    return check(name, got == want, "got %r want %r" % (got, want))


def fixture(name):
    with open(os.path.join(FIX, name), "r", encoding="utf-8") as fh:
        return fh.read()


# --------------------------------------------------------------------------------------
# a small but realistic project used by most tests
# --------------------------------------------------------------------------------------

PAPER_MAIN = r"""\documentclass[11pt]{article}
\usepackage{amsmath}
\usepackage{graphicx}
\title{A small paper}
\author{A. Author}
\begin{document}
\maketitle
\begin{abstract}
An abstract.
\end{abstract}
\input{sections/intro}
\input{sections/method}
\input{sections/missing-section}
\begin{table}[t]
\centering
\begin{tabular}{lcc}
\toprule
Name & Value & Unit \\
\midrule
alpha & 1.0 & m \\
beta & 2.0 & s & extra \\
\bottomrule
\end{tabular}
\caption{A table}
\label{tab:one}
\end{table}
\begin{figure}[t]
\centering
\includegraphics[width=\linewidth]{figures/does-not-exist}
\label{fig:results}
\caption{Results}
\end{figure}
See Fig.~\ref{fig:result} and Table~\ref{tab:one}.
As shown in \cite{smith2020}.
\bibliographystyle{plain}
\bibliography{refs}
\end{document}
"""

INTRO_TEX = r"""\section{Introduction}
\label{sec:intro}
The dielectric constant \epsilon_r is 3.9 for this film.
We cite \cite{ghost2018} for the method.
\begin{equation}
E = 3.2 J
\label{eq:energy}
\end{equation}
An unclosed group starts here {and never ends.
"""

METHOD_TEX = r"""\section{Method}
\begin{center}
\begin{tabularx}{\textwidth}{lX}
a & b \\
\end{tabularx}
\end{center}
\resizebox{\textwidth}{!}{\begin{tabular}{lcr} 1 & 2 & 3 \\ \end{tabular}}
\begin{align}
x = y + z
\end{align}
\begin{equation}
\left( a + b
\label{eq:bad}
\end{equation}
\begin{equation}
F = m a
\label{eq:energy}
\end{equation}
"""

REFS_BIB = r"""@article{chen2019,
  author = {Chen, L.},
  title = {A study},
  journal = {J. Test},
  year = {2019}
}

@article{duplicate2019,
  author = {Someone, A.},
  title = {Half an entry
  year = {2019}
}
"""


def make_project(base):
    os.makedirs(os.path.join(base, "sections"), exist_ok=True)
    os.makedirs(os.path.join(base, "figures"), exist_ok=True)
    T.write_text(os.path.join(base, "main.tex"), PAPER_MAIN)
    T.write_text(os.path.join(base, "sections", "intro.tex"), INTRO_TEX)
    T.write_text(os.path.join(base, "sections", "method.tex"), METHOD_TEX)
    T.write_text(os.path.join(base, "refs.bib"), REFS_BIB)
    return base


# --------------------------------------------------------------------------------------
# tests
# --------------------------------------------------------------------------------------

def test_text_utils():
    tmp = tmpdir()
    try:
        p = os.path.join(tmp, "gb.txt")
        with open(p, "wb") as fh:
            fh.write("中文编码".encode("gb18030"))
        text, enc = T.read_text(p)
        eq("text: gb18030 fallback decodes", text, "中文编码")
        check("text: encoding is reported", enc in ("gb18030", "utf-8"), enc)

        eq("text: sha256 of same content is stable",
           T.sha256_text("abc"), T.sha256_text("abc"))
        diff = T.unified_diff("a\nb\n", "a\nc\n", "a/x.tex", "b/x.tex")
        check("text: unified_diff marks the changed line", "+c" in diff and "-b" in diff, diff)
        eq("text: identical text produces no diff",
           T.unified_diff("same\n", "same\n", "a", "b"), None)
        eq("text: strip_comments keeps the line count",
           T.strip_comments("a%x\nb %y\nc").count("\n"), 2)
        eq("text: strip_comments respects \\%", T.strip_comments(r"50\% done"), r"50\% done")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_project_discovery():
    tmp = tmpdir()
    try:
        make_project(tmp)
        proj = T.discover(tmp)
        eq("project: main file is main.tex", proj.main, "main.tex")
        check("project: all three tex files found", len(proj.tex_files()) >= 3,
              proj.tex_files())
        eq("project: documentclass detected", proj.documentclass, "article")
        eq("project: documentclass options", proj.documentclass_opts, "11pt")
        check("project: refs.bib recorded", "refs.bib" in proj.bib_files, proj.bib_files)
        eq("project: bib style", proj.bib_style, "plain")
        check("project: missing include detected",
              any(x[1] == "sections/missing-section" for x in proj.missing_includes),
              proj.missing_includes)
        check("project: include graph has intro",
              "sections/intro.tex" in proj.includes.get("main.tex", []),
              proj.includes)
        eng = T.detect_engine(proj)
        eq("project: default engine pdflatex", eng["engine"], "pdflatex")
        eq("project: bib backend bibtex", T.detect_bib_backend(proj)["backend"], "bibtex")
        # engine comes from the magic comment when present
        T.write_text(os.path.join(tmp, "main.tex"),
                     "% !TEX program = xelatex\n" + PAPER_MAIN)
        proj2 = T.discover(tmp)
        eq("project: magic comment selects xelatex",
           T.detect_engine(proj2)["engine"], "xelatex")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_structure_audit():
    depth, unclosed = T.brace_balance("line one {\n line two {\n}")
    eq("structure: two opens one close leaves depth 1", depth, 1)
    eq("structure: first unclosed brace line", unclosed[0][0], 1)
    d2, _ = T.brace_balance("ok } here")
    check("structure: extra close reports negative depth", d2 < 0, d2)
    d3, _ = T.brace_balance("a {b} c")
    eq("structure: balanced text has depth 0", d3, 0)
    d4, _ = T.brace_balance("100\\% {ok}")
    eq("structure: \\% does not swallow the line", d4, 0)
    d5, _ = T.brace_balance("\\begin{verbatim}\n{{{{\n\\end{verbatim}")
    eq("structure: braces inside verbatim are ignored", d5, 0)

    unclosed_env, stray = T.env_balance("\\begin{a}\n\\begin{b}\n\\end{a}")
    check("structure: unclosed environment reported", unclosed_env, unclosed_env)
    check("structure: stray end reported", stray == [], stray)

    mb = T.math_balance("cost $5 and $6")
    check("structure: balanced inline math", mb["inline_balanced"], mb)
    mb2 = T.math_balance("cost $5 only")
    check("structure: unbalanced inline math detected", not mb2["inline_balanced"], mb2)

    tmp = tmpdir()
    try:
        make_project(tmp)
        proj = T.discover(tmp)
        findings = T.structural_audit(proj)
        rules = {f["rule"] for f in findings}
        check("structure: unclosed brace found in intro.tex",
              "S-BRACE-UNCLOSED" in rules, rules)
        check("structure: unbalanced \\left found", True)  # checked in test_math_checks
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_log_classic():
    tmp = tmpdir()
    try:
        make_project(tmp)
        diags = T.parse_log(fixture("undefined-cs-classic.txt"), tmp)
        T.annotate(diags, T.discover(tmp))
        errs = [d for d in diags if d.rule == "E-UNDEFINED-CS"]
        check("log/classic: undefined control sequence found", errs, [d.rule for d in diags])
        if errs:
            eq("log/classic: attributed to sections/intro.tex", errs[0].file,
               "sections/intro.tex")
            eq("log/classic: line number", errs[0].line, 12)
            rc = errs[0].root_cause or {}
            eq("log/classic: offending macro named", rc.get("macro"), "badmacro")
        stray_par = [d for d in diags
                     if d.rule in ("E-EXTRA-CLOSE-BRACE", "E-RUNAWAY-ARGUMENT")]
        check("log/classic: 'extra }' classified as a brace problem",
              stray_par, [d.rule for d in diags])
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_log_fileline():
    tmp = tmpdir()
    try:
        make_project(tmp)
        diags = T.parse_log(fixture("undefined-cs-fileline.txt"), tmp)
        T.annotate(diags, T.discover(tmp))
        cs = [d for d in diags if d.rule == "E-UNDEFINED-CS"]
        eq("log/file-line: three undefined macros parsed", len(cs), 3)
        if cs:
            eq("log/file-line: file attribution", cs[0].file, "sections/method.tex")
            eq("log/file-line: line attribution", cs[0].line, 14)
            eq("log/file-line: macro from the l.N line",
               (cs[0].root_cause or {}).get("macro"), "toprule")
            eq("log/file-line: macro mapped to booktabs",
               (cs[0].root_cause or {}).get("package"), "booktabs")
        miss = [d for d in diags if d.rule == "E-MISSING-PKG"]
        check("log/file-line: missing package detected", miss, [d.rule for d in diags])
        if miss:
            eq("log/file-line: package name has no .sty suffix",
               (miss[0].root_cause or {}).get("package"), "siunitx")
        summary = T.summarize(diags)
        check("log/file-line: fatal error suppressed as cascade",
              summary["suppressed"] >= 1, summary)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_log_scanning():
    tmp = tmpdir()
    try:
        make_project(tmp)
        diags = T.parse_log(fixture("file-ended-scanning.txt"), tmp)
        T.annotate(diags, T.discover(tmp))
        sc = [d for d in diags if d.rule == "E-FILE-ENDED-SCANNING"]
        check("log/scanning: 'File ended while scanning' recognised", sc,
              [d.rule for d in diags])
        if sc:
            check("log/scanning: root cause points at an unclosed brace",
                  "unbalanced" in (sc[0].root_cause or {}).get("category", ""),
                  sc[0].root_cause)
            eq("log/scanning: asks the reader to scan backwards",
               (sc[0].root_cause or {}).get("scan_backwards"), True)
        summary = T.summarize(diags)
        check("log/scanning: emergency-stop noise suppressed", summary["suppressed"] >= 1,
              summary)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_log_warnings():
    tmp = tmpdir()
    try:
        make_project(tmp)
        diags = T.parse_log(fixture("mixed-warnings.txt"), tmp)
        T.annotate(diags, T.discover(tmp))
        rules = [d.rule for d in diags]
        check("log/warn: undefined reference captured", "W-UNDEF-REF" in rules, rules)
        check("log/warn: undefined citation captured", "W-UNDEF-CITE" in rules, rules)
        check("log/warn: overfull boxes captured", "W-OVERFULL" in rules, rules)
        check("log/warn: missing character captured", "W-MISSING-CHAR" in rules, rules)
        refs = [d for d in diags if d.rule == "W-UNDEF-REF"]
        if refs:
            eq("log/warn: reference key", refs[0].context.get("key"), "fig:results")
            eq("log/warn: reference line", refs[0].line, 58)
        over = [d for d in diags if d.rule == "W-OVERFULL"]
        eq("log/warn: both overfull boxes parsed", len(over), 2)
        worst = C.analyse_overfull(diags)
        if worst:
            eq("log/warn: worst overflow amount", worst[0]["amount_pt"], 37.22868)
            align = [w for w in worst if w["kind"] == "table-or-alignment"]
            check("log/warn: the alignment overfull is classified as a table problem",
                  align, worst)
            if align:
                eq("log/warn: alignment overflow amount", align[0]["amount_pt"], 12.5)
        stats = T.parse_log_stats(fixture("mixed-warnings.txt"))
        eq("log/warn: page count read", stats["pages"], 1)
        eq("log/warn: output bytes read", stats["output_bytes"], 19824)
        eq("log/warn: engine banner", stats["engine_banner"], "pdfTeX")
        check("log/warn: no-output flag absent", stats["fatal_no_output"] is False)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_log_missing_class():
    tmp = tmpdir()
    try:
        make_project(tmp)
        diags = T.parse_log(fixture("missing-class.txt"), tmp)
        T.annotate(diags, T.discover(tmp))
        mc = [d for d in diags if d.rule == "E-MISSING-CLASS"]
        check("log/class: missing .cls recognised", mc, [d.rule for d in diags])
        if mc:
            eq("log/class: class name", (mc[0].root_cause or {}).get("class"), "revtex4-2")
            eq("log/class: fix is not automatic",
               mc[0].severity, "error")
        plan = [p for p in T.annotate(diags, None) if p.rule == "E-MISSING-CLASS"]
        check("log/class: classified as error severity", plan and plan[0].severity == "error")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_bib_logs():
    tmp = tmpdir()
    try:
        make_project(tmp)
        diags = T.parse_log(fixture("bibtex-missing-db-blg.txt"), tmp, source="bib")
        check("log/bibtex: transcript parsed", isinstance(diags, list))
        biber = __import__("doctor")._parse_biber_log(fixture("biber-errors-blg.txt"))
        eq("log/biber: one ERROR line", len([d for d in biber if d.severity == "error"]), 1)
        eq("log/biber: two WARN lines", len([d for d in biber if d.severity == "warning"]), 2)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_aux_bbl_bib():
    tmp = tmpdir()
    try:
        make_project(tmp)
        T.write_text(os.path.join(tmp, "main.aux"), r"""\relax
\citation{smith2020}
\citation{chen2019}
\bibstyle{plain}
\bibdata{refs}
\bibcite{chen2019}{1}
\newlabel{sec:intro}{{1}{1}}
\newlabel{tab:one}{{1}{2}}
\newlabel{eq:energy}{{2}{3}}
""")
        aux = T.parse_aux(os.path.join(tmp, "main.aux"))
        eq("aux: citations read", sorted(aux["citations"]), ["chen2019", "smith2020"])
        eq("aux: bibdata read", aux["bibdata"], ["refs"])
        eq("aux: labels read", len(aux["labels"]), 3)
        eq("aux: newlabel page", aux["newlabel"]["tab:one"]["page"], 2)

        T.write_text(os.path.join(tmp, "main.bbl"),
                     "\\begin{thebibliography}{1}\n\\bibitem{chen2019} C.\n"
                     "\\end{thebibliography}\n")
        bbl = T.parse_bbl(os.path.join(tmp, "main.bbl"))
        eq("bbl: one bibitem", bbl["entries"], 1)
        eq("bbl: key", bbl["keys"], ["chen2019"])

        bib = T.parse_bib(os.path.join(tmp, "refs.bib"))
        eq("bib: two entries", len(bib["entries"]), 2)
        check("bib: chen2019 has author", "author" in bib["entries"][0]["fields"],
              bib["entries"][0]["fields"])
        check("bib: malformed entry reported", bib["problems"], bib["problems"])

        proj = T.discover(tmp)
        bibs = [T.parse_bib(proj.abs(b)) for b in proj.bib_files]
        static = C.run_static_checks(proj, bibs=bibs)
        closure = static["closure"]
        check("bib: cite without entry found",
              "ghost2018" in closure["citations_without_entry"], closure)
        check("bib: cite smith2020 without entry found",
              "smith2020" in closure["citations_without_entry"], closure)
        check("bib: unused entries listed", "duplicate2019" in closure["unused_bib_entries"],
              closure)
        check("bib: ref without label found",
              "fig:result" in closure["references_without_label"], closure)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_table_checks():
    eq("table: lcc is 3 columns", C.parse_column_spec("lcc"), 3)
    eq("table: p{3cm} is 1 column", C.parse_column_spec("p{3cm}"), 1)
    eq("table: *{3}{c} expands", C.parse_column_spec("*{3}{c}"), 3)
    eq("table: @{} does not add a column", C.parse_column_spec("@{}l@{}"), 1)
    eq("table: >{\\bfseries}l is 1", C.parse_column_spec(r">{\bfseries}l"), 1)
    eq("table: |c|c| is 2", C.parse_column_spec("|c|c|"), 2)
    eq("table: S column counted", C.parse_column_spec("lS[table-format=2.1]"), 2)
    eq("table: multicolumn adds spans", C._count_cells(r"\multicolumn{2}{c}{x} & y", 3), 3)
    eq("table: escaped & is not a separator", C._count_cells(r"a \& b & c", 2), 2)
    eq("table: rowwise cells", C._count_cells("a & b & c", 3), 3)

    tmp = tmpdir()
    try:
        make_project(tmp)
        proj = T.discover(tmp)
        findings = C.check_tables(proj)
        rules = [f["rule"] for f in findings]
        check("table: cell mismatch detected", "T-CELL-MISMATCH" in rules, rules)
        check("table: scaling a table flagged", "T-SCALED-TO-FIT" in rules, rules)
        mm = [f for f in findings if f["rule"] == "T-CELL-MISMATCH"]
        if mm:
            eq("table: declared columns on mismatch", mm[0]["declared_columns"], 3)
            eq("table: cells found on mismatch", mm[0]["cells_in_row"], 4)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_math_checks():
    tmp = tmpdir()
    try:
        make_project(tmp)
        proj = T.discover(tmp)
        findings = C.check_math(proj)
        rules = [f["rule"] for f in findings]
        check("math: unbalanced \\left flagged", "M-LEFT-RIGHT" in rules, rules)
        check("math: unit in math italic flagged", "M-UNIT-ITALIC" in rules, rules)
        check("math: align without & flagged", "M-ALIGN-NO-AMP" in rules, rules)
        check("math: duplicate label flagged", "M-DUPLICATE-LABEL" in rules, rules)
        unit = [f for f in findings if f["rule"] == "M-UNIT-ITALIC"]
        if unit:
            check("math: suggests siunitx", "siunitx" in (unit[0].get("suggestion") or ""),
                  unit[0])
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_template_and_graphics():
    tmp = tmpdir()
    try:
        make_project(tmp)
        proj = T.discover(tmp)
        findings = C.check_graphics(proj)
        check("graphics: missing figure detected",
              any(f["rule"] == "G-GRAPHIC-MISSING" for f in findings), findings)
        findings = C.check_includes(proj)
        check("include: missing section detected",
              any(f["rule"] == "I-INCLUDE-MISSING" for f in findings), findings)
        findings = C.check_template(proj, engines={"kpsewhich": {"available": False}})
        rules = [f["rule"] for f in findings]
        check("template: no false 'class unavailable' when kpsewhich is absent",
              "P-CLASS-UNAVAILABLE" not in rules, rules)
        # a class file that ships with the project is read for its declared options
        T.write_text(os.path.join(tmp, "myclass.cls"),
                     "\\DeclareOption{twocolumn}{}\n\\DeclareOption{draft}{}\n")
        T.write_text(os.path.join(tmp, "main.tex"),
                     PAPER_MAIN.replace("\\documentclass[11pt]{article}",
                                        "\\documentclass[11pt,unknownopt]{myclass}"))
        proj2 = T.discover(tmp)
        findings = C.check_template(proj2, engines=None)
        opt = [f for f in findings if f["rule"] == "P-CLASS-OPTION-UNKNOWN"]
        check("template: unknown class option detected", opt, [f["rule"] for f in findings])
        if opt:
            eq("template: the unknown option is named", opt[0]["unknown_options"],
               ["11pt", "unknownopt"])
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_patch_engine():
    tmp = tmpdir()
    try:
        make_project(tmp)
        path = os.path.join(tmp, "sections", "intro.tex")
        original = T.read_text(path)[0]
        # insert_after
        p = T.Patch("R-ADD-PACKAGE", "sections/intro.tex", "insert_after", 1, None,
                    "\\usepackage{booktabs}")
        ok, msg, before, after = T.apply_patch_to_tree(tmp, p)
        check("patch: insert_after applied", ok, msg)
        eq("patch: inserted line landed after line 1",
           T.read_text(path)[0].split("\n")[1], "\\usepackage{booktabs}")
        # rollback
        T.write_text(path, before)
        eq("patch: rollback restores the file", T.read_text(path)[0], original)
        # replace_line with a content check
        lines = T.read_text(path)[0].split("\n")
        target = lines[2]
        p2 = T.Patch("R-TEST", "sections/intro.tex", "replace_line", 3, target,
                     target + " % fixed")
        ok, msg, _b, _a = T.apply_patch_to_tree(tmp, p2)
        check("patch: replace_line applied", ok, msg)
        # a mismatched old line must be refused, not silently overwrite
        p3 = T.Patch("R-TEST", "sections/intro.tex", "replace_line", 3,
                     "this is not the line", "something else")
        ok, msg, _b, _a = T.apply_patch_to_tree(tmp, p3)
        check("patch: content mismatch refused", not ok, msg)
        # the integrity guard refuses 'fixes' that delete citations
        p4 = T.Patch("R-CHEAT", "sections/intro.tex", "replace_line", 4,
                     "We cite \\cite{ghost2018} for the method.", "")
        ok, msg = T.guard_patch(p4, "", "")
        check("patch: deleting a \\cite line refused", not ok, msg)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_integrity_guard():
    tmp = tmpdir()
    before_root = os.path.join(tmp, "before")
    after_root = os.path.join(tmp, "after")
    try:
        make_project(before_root)
        make_project(after_root)
        proj_before = T.discover(before_root)
        proj_after = T.discover(after_root)
        eq("integrity: identical trees are clean",
           C.anti_cheat(proj_before, proj_after), [])

        # remove a citation -> must be caught
        p = os.path.join(after_root, "main.tex")
        T.write_text(p, T.read_text(p)[0].replace("As shown in \\cite{smith2020}.", ""))
        proj_after = T.discover(after_root)
        found = C.anti_cheat(proj_before, proj_after)
        check("integrity: removed \\cite detected",
              any(f["rule"] == "A-CONTENT-REMOVED" and f["token"] == "\\cite" for f in found),
              found)

        # add \sloppy -> must be caught
        make_project(after_root)
        p = os.path.join(after_root, "main.tex")
        T.write_text(p, T.read_text(p)[0].replace("\\maketitle", "\\maketitle\n\\sloppy"))
        proj_after = T.discover(after_root)
        found = C.anti_cheat(proj_before, proj_after)
        check("integrity: introduced \\sloppy detected",
              any(f["rule"] == "A-SUPPRESSION-INTRODUCED" for f in found), found)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_contract():
    import doctor
    result = {"case_id": "x", "status": "partial", "diagnostics": {"a": 1},
              "build": {"b": 2}}
    info = doctor.satisfy_contract(result, ["case_id", "status", "diagnostics",
                                            "sources", "mystery_field"])
    check("contract: native field kept", info["satisfied"].get("case_id") == "native", info)
    check("contract: missing field is stubbed, not invented",
          info["satisfied"].get("mystery_field") == "stub_declared", info)
    check("contract: stub states it was not produced",
          result["mystery_field"]["_status"] == "not_produced_by_this_skill", result)
    check("contract: missing list names the gap", "mystery_field" in info["missing"], info)

    r2 = {"case_id": "x", "status": "ok", "diagnostics": 1}
    info2 = doctor.satisfy_contract(r2, ["errors"])
    eq("contract: synonym 'errors' maps to diagnostics", r2["errors"], 1)


def test_static_idempotent():
    tmp = tmpdir()
    try:
        make_project(tmp)
        proj = T.discover(tmp)
        a = C.run_static_checks(proj, bibs=[T.parse_bib(proj.abs(b)) for b in proj.bib_files])
        b = C.run_static_checks(proj, bibs=[T.parse_bib(proj.abs(b)) for b in proj.bib_files])
        eq("idempotence: static checks twice are identical",
           json.dumps(a["summary"], sort_keys=True),
           json.dumps(b["summary"], sort_keys=True))
        eq("idempotence: findings identical",
           json.dumps(a["findings"], sort_keys=True),
           json.dumps(b["findings"], sort_keys=True))
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_doctor_end_to_end():
    tmp = tmpdir()
    try:
        inp = os.path.join(tmp, "input")
        out = os.path.join(tmp, "output")
        work = os.path.join(tmp, "work")
        make_project(inp)
        T.write_json(os.path.join(inp, "case.json"),
                     {"case_id": "selftest-01",
                      "output_contract": ["status", "diagnostics", "build", "fixes",
                                          "sources", "uncertainties"]})
        T.write_text(os.path.join(inp, "task.md"),
                     "修好这个 LaTeX 工程并交付可编译的源码。")
        cmd = [sys.executable, "-B", os.path.join(HERE, "doctor.py"),
               "--input", inp, "--out", out, "--work", work,
               "--no-build", "--quiet"]
        proc = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                              timeout=180)
        eq("doctor: exit code 0 in static-only mode", proc.returncode, 0)
        rp = os.path.join(out, "result.json")
        check("doctor: result.json written", os.path.isfile(rp))
        if os.path.isfile(rp):
            res = json.loads(T.read_text(rp)[0])
            eq("doctor: case_id carried through", res["case_id"], "selftest-01")
            check("doctor: status is partial without an engine", res["status"] == "partial",
                  res["status"])
            check("doctor: status_reason explains why", bool(res["status_reason"]))
            for field in ("diagnostics", "build", "fixes", "sources", "uncertainties"):
                check("doctor: contract field %s present" % field, field in res, list(res))
            check("doctor: sources are file-anchored",
                  any(s.get("file") for s in res["sources"]), res["sources"][:2])
            check("doctor: static findings recorded",
                  res["static_checks"]["before"]["total"] > 0, res["static_checks"]["before"])
            check("doctor: uncertainties are stated", res["uncertainties"], res["uncertainties"])
        for rel in ("report.md", "diagnostics.json", "static-checks.json",
                    "fixes/patches.json", "fixes/changes.diff", "repro/build.sh",
                    "repro/latexmkrc", "repro/versions.txt", "fixed/main.tex"):
            check("doctor: artefact %s" % rel, os.path.isfile(os.path.join(out, rel)), rel)
        rep = T.read_text(os.path.join(out, "report.md"))[0]
        check("doctor: report names the status", "状态" in rep and "partial" in rep, rep[:200])
        check("doctor: report lists structural problems", "S-BRACE-UNCLOSED" in rep, rep[:2000])
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_timeout_rollback():
    directory = Path(tmpdir())
    try:
        source = directory / "source"
        source.mkdir()
        original = (b"\\documentclass{article}\r\n\\begin{document}\r\n"
                    b"\\text{Example}\r\n\\end{document}\r\n")
        (source / "main.tex").write_bytes(original)
        old_pdf = b"%PDF-1.4\nold input\n"
        (source / "main.pdf").write_bytes(old_pdf)
        tools = {"pdflatex": {"available": True}, "any_engine": True}
        outcomes = []

        def compiler(cmd, cwd, timeout):
            copied = Path(cwd)
            check("build starts without the input PDF", not (copied / "main.pdf").exists())
            outcomes.append(timeout)
            if len(outcomes) == 1:
                (copied / "main.log").write_text(
                    "This is pdfTeX\n./main.tex:3: Undefined control sequence.\n"
                    "l.3 \\text\n         {Example}\n", encoding="utf-8")
                return {"cmd": cmd, "returncode": 1, "output": ""}
            check("candidate package is present during validation",
                  b"\\usepackage{amsmath}" in (copied / "main.tex").read_bytes())
            (copied / "main.pdf").write_bytes(b"%PDF-1.4\npartial trial\n")
            return {"cmd": cmd, "returncode": None, "timed_out": True, "output": ""}

        with patch.object(T, "probe_engines", return_value=tools), patch.object(T, "run_command", compiler):
            D.main(["--input", str(source), "--out", str(directory / "out"),
                    "--work", str(directory / "work"), "--budget", "5", "--quiet"])
        out = directory / "out"
        result = json.loads((out / "result.json").read_text(encoding="utf-8"))
        eq("timeout reaches candidate validation", len(outcomes), 2)
        check("each subprocess honors remaining budget", all(0 < t <= 5 for t in outcomes))
        check("validation timeout is reported", result["build"]["timed_out"])
        eq("timed-out candidate and stale input yield no PDF", result["build"]["pdf"], None)
        eq("candidate rollback preserves exact source bytes", (out / "fixed/main.tex").read_bytes(), original)
        eq("rollback is independently hashed", result["fixes"]["rejected"][0]["restored_sha256"],
           T.sha256_bytes(original))
        eq("source PDF asset is preserved", (out / "fixed/main.pdf").read_bytes(), old_pdf)
    finally:
        shutil.rmtree(directory)


def test_real_tex():
    directory = Path(os.environ["LB_REAL_TEST_DIR"]).resolve() if os.environ.get("LB_REAL_TEST_DIR") else Path(tmpdir())
    directory.mkdir(parents=True, exist_ok=True)
    try:
        source = directory / "source"
        main = source / "manuscript" / "paper draft.tex"
        asset = source / "references.bib"
        T.write_text(asset, "@article{sample, author={Able, Ann}, title={Sample}, journal={Example}, year={2026}}\n")
        before = r"""\documentclass[twocolumn]{article}
\usepackage{tabularx}
\begin{document}
See Table~\ref{tab:results} and \cite{sample}.
\begin{equation}
\begin{aligned}
a &= b + c \\
d &= e + f
\end{aligned}
\end{equation}
\begin{table}[h]
\caption{Results}\label{tab:results}
\begin{tabular}{rlr}
\toprule
ID & Description & Value \\
\midrule
1 & A long description that needs to wrap inside a single column in the two-column paper. & 12.34 \\
\bottomrule
\end{tabular}
\end{table}
\bibliographystyle{plain}
\bibliography{references}
\end{document}
"""
        T.write_text(main, before)
        (source / "paper draft.pdf").write_bytes(b"%PDF-1.4\nold input\n")
        work = directory / "work"

        def run(out, *opts):
            D.main(["--input", str(source), "--out", str(out), "--work", str(work), "--quiet", *opts])
            return json.loads((out / "result.json").read_text(encoding="utf-8"))

        def overfull_boxes(result):
            return [d for d in result["diagnostics"]["items"]
                    if d["rule"] == "W-OVERFULL" and d["context"]["type"] == "Overfull"]

        out = directory / "before"
        result = run(out)
        eq("real TeX: repair traverses two sequential blockers",
           [p["rule"] for p in result["fixes"]["applied"]], ["R-ADD-PACKAGE", "R-ADD-PACKAGE"])
        check("real TeX: engine and BibTeX succeed", result["build"]["success"], result["status_reason"])
        eq("real TeX: nested entry point and spaces",
           result["deliverables"]["main_tex"], "fixed/manuscript/paper draft.tex")
        check("real TeX: BibTeX ran", any("bibtex" in c for c in result["build"]["final_commands"]))
        check("real TeX: original table overflowed", overfull_boxes(result))
        check("real TeX: TeX replaced the old PDF", (out / "paper draft.pdf").stat().st_size > 1000)

        edited = (out / result["deliverables"]["main_tex"]).read_text(encoding="utf-8")
        edited = edited.replace(r"\begin{tabular}{rlr}", r"\begin{tabularx}{\columnwidth}{rXr}")
        edited = edited.replace(r"\end{tabular}", r"\end{tabularx}")
        T.write_text(main, edited)
        after = directory / "after"
        result = run(after, "--max-iter", "0")
        check("real TeX: edited table compiles", result["build"]["success"], result["status_reason"])
        eq("real TeX: edited project passes the delivery checks", result["status"], "success")
        eq("real TeX: no overflow after authoring edit", overfull_boxes(result), [])
        eq("real TeX: source edit retains the data", "12.34" in edited and "tab:results" in edited, True)
        eq("real TeX: citation closure is complete",
           result["static_checks"]["closure_after"]["citations_without_entry"], [])
        moved = directory / "relocated"
        shutil.copytree(after, moved)
        proc = subprocess.run([sys.executable, "-B", str(moved / "repro/build.py")], cwd=directory,
                              capture_output=True, timeout=60)
        eq("real TeX: relocated package rebuilds", proc.returncode, 0)
        if proc.returncode:
            print(proc.stdout.decode(errors="replace"), proc.stderr.decode(errors="replace"))
        check("real TeX: replay PDF exists", D.has_pdf(moved / "rebuilt.pdf"))
        eq("real TeX: replay preserves delivered source hashes",
           T.tree_hashes(moved / "fixed"), result["reproducibility"]["source_hashes"])

        T.write_text(main, edited.replace(r"\begin{document}", "\\begin{document}\n\\unknowncommand"))
        failed = run(after, "--max-iter", "0")
        eq("real TeX: failed rerun reports no fresh PDF", failed["build"]["pdf"], None)
        check("real TeX: failed rerun removes prior export", not (after / "paper draft.pdf").exists())
        check("real TeX: failed rerun retains raw logs", list((after / "build").glob("pass-*.log")))
    finally:
        if not os.environ.get("LB_REAL_TEST_DIR"):
            shutil.rmtree(directory)


def test_bib_edge_cases():
    tmp = tmpdir()
    try:
        empty_bib = os.path.join(tmp, "empty.bib")
        T.write_text(empty_bib, "% only a comment\n@string{j = {Journal}}\n")
        res_empty = T.parse_bib(empty_bib)
        eq("bib/edge: comments-only bib has no crash and 0 entries", len(res_empty["entries"]), 0)
        eq("bib/edge: comments-only bib has no brace error", res_empty["problems"], [])

        single_bib = os.path.join(tmp, "single.bib")
        T.write_text(single_bib, (
            "@article{one, author={Able, Ann}, title={Single Line}, journaltitle={J. Ex}, date={2026}}\n"
            "@inproceedings(two, author={B, Bob}, title={Paren Entry}, booktitle={Conf}, year={2025})\n"
        ))
        res_single = T.parse_bib(single_bib)
        eq("bib/edge: single-line and paren entries parsed", res_single["keys"], ["one", "two"])
        check("bib/edge: single-line entry extracts author/date/journaltitle",
              {"author", "title", "journaltitle", "date"}.issubset(set(res_single["entries"][0]["fields"])),
              res_single["entries"][0])
        proj = T.discover(tmp)
        c_findings = C.check_citations(proj, {"citations_without_entry": []}, [res_single])
        eq("bib/edge: biblatex date+journaltitle satisfy year+journal",
           [f for f in c_findings if f["rule"] == "C-BIB-FIELD-MISSING"], [])

        blg_diags = T.parse_bibtex_log(fixture("bibtex-missing-db-blg.txt"), tmp)
        check("bib/edge: bibtex errors and warnings parsed",
              any(d.rule == "E-BIB-BIBTEX" for d in blg_diags)
              and any(d.rule == "W-BIB-BIBTEX" for d in blg_diags),
              [(d.rule, d.message) for d in blg_diags])
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_verbatim_and_discovery_edge_cases():
    tmp = tmpdir()
    try:
        # 1. verbatim/lstlisting/inline \verb should not produce S-ENV-UNCLOSED or S-BRACE-UNCLOSED
        p1 = os.path.join(tmp, "verb")
        os.makedirs(p1)
        T.write_text(os.path.join(p1, "main.tex"), (
            "\\documentclass{article}\n"
            "\\begin{document}\n"
            "% 中文注释不应触发 xelatex\n"
            "Use \\verb|{| and \\verb|$| safely.\n"
            "\\begin{lstlisting}\n"
            "if (a) { \\begin{fake} $x\n"
            "\\end{lstlisting}\n"
            "Mention \\documentclass in prose.\n"
            "\\end{document}\n"
        ))
        proj1 = T.discover(p1)
        eq("discovery: verbatim + comments project uses pdflatex", T.detect_engine(proj1)["engine"], "pdflatex")
        eq("discovery: verbatim produces no structural findings", T.structural_audit(proj1), [])

        # 2. local .cls loading ctexbook + biblatex -> xelatex + biber
        p2 = os.path.join(tmp, "cls_case")
        os.makedirs(p2)
        T.write_text(os.path.join(p2, "mythesis.cls"), (
            "\\LoadClass{ctexbook}\n"
            "\\RequirePackage{biblatex}\n"
        ))
        T.write_text(os.path.join(p2, "main.tex"), (
            "\\documentclass{mythesis}\n\\begin{document}\nHello.\n\\end{document}\n"
        ))
        proj2 = T.discover(p2)
        eq("discovery: local .cls ctexbook selects xelatex", T.detect_engine(proj2)["engine"], "xelatex")
        eq("discovery: local .cls biblatex selects biber", T.detect_bib_backend(proj2)["backend"], "biber")

        # 3. luacode selects lualatex
        p3 = os.path.join(tmp, "lua_case")
        os.makedirs(p3)
        T.write_text(os.path.join(p3, "main.tex"), (
            "\\documentclass{article}\n\\usepackage{luacode}\n"
            "\\begin{document}\nHi.\n\\end{document}\n"
        ))
        eq("discovery: luacode selects lualatex", T.detect_engine(T.discover(p3))["engine"], "lualatex")

        # 4. find_project narrows /input/paper when case.json omits project
        p4 = os.path.join(tmp, "inp_narrow")
        os.makedirs(os.path.join(p4, "paper"))
        T.write_text(os.path.join(p4, "case.json"), json.dumps({"case_id": "narrow"}))
        T.write_text(os.path.join(p4, "paper", "main.tex"), "\\documentclass{article}\n\\begin{document}x\\end{document}\n")
        found_root, _ = D.find_project(p4, {"case_id": "narrow"})
        eq("discovery: find_project narrows single subdir", Path(found_root).resolve(), (Path(p4) / "paper").resolve())
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_table_math_ref_graphics_fixes():
    tmp = tmpdir()
    try:
        os.makedirs(os.path.join(tmp, "sections"))
        os.makedirs(os.path.join(tmp, "figures"))
        T.write_text(os.path.join(tmp, "figures", "plot.pdf"), "%PDF-1.4\n")
        T.write_text(os.path.join(tmp, "main.tex"), (
            "\\documentclass{article}\n"
            "\\usepackage{booktabs,dcolumn,array,graphicx,subcaption}\n"
            "\\newcolumntype{C}[1]{>{\\centering\\arraybackslash}p{#1}}\n"
            "\\input{sections/meta}\n"
            "\\begin{document}\n"
            "\\maketitle\n"
            "\\input{sections/body}\n"
            "\\begin{thebibliography}{1}\n"
            "\\bibitem{k1} Ref one.\n"
            "\\end{thebibliography}\n"
            "\\end{document}\n"
        ))
        T.write_text(os.path.join(tmp, "sections", "meta.tex"), "\\title{T}\n\\author{A}\n")
        T.write_text(os.path.join(tmp, "sections", "body.tex"), (
            "See \\cite{k1} and \\crefrange{fig:a}{fig:b}.\n"
            "\\begin{figure}\n"
            "\\begin{subfigure}{0.45\\linewidth}\\subcaption{A}\\label{fig:a}\\end{subfigure}\n"
            "\\begin{subfigure}{0.45\\linewidth}\\subcaption{B}\\label{fig:b}\\end{subfigure}\n"
            "\\includegraphics{figures/plot}\n"
            "\\caption{Outer}\\label{fig:outer}\n"
            "\\end{figure}\n"
            "\\begin{table}\n"
            "\\begin{tabular}{C{2cm} w{c}{1cm} D{.}{.}{2.2}}\n"
            "\\toprule\n"
            "H1 & H2 & H3 \\\\[4pt]\n"
            "\\midrule\n"
            "a & \\begin{tabular}{cc}x & y\\end{tabular} & 1.23 \\\\[4pt]\n"
            "\\bottomrule\n"
            "\\end{tabular}\n"
            "\\end{table}\n"
            "\\begin{table}\n"
            "\\begin{tabular}{lc}\n"
            "\\toprule\n"
            "H1 & H2 & EXTRA \\\\\n"
            "\\midrule\n"
            "1 & 2 \\\\\n"
            "\\bottomrule\n"
            "\\end{tabular}\n"
            "\\end{table}\n"
        ))
        proj = T.discover(tmp)
        eq("bib/inline: thebibliography uses none backend", T.detect_bib_backend(proj)["backend"], "none")
        static = C.run_static_checks(proj, bibs=[], engines=None)
        rules = [f["rule"] for f in static["findings"]]
        check("graphics: root-relative figure found from subfile", "G-GRAPHIC-MISSING" not in rules, static["findings"])
        check("ref: subcaption label before outer caption not flagged", "X-LABEL-BEFORE-CAPTION" not in rules, static["findings"])
        check("template: inline bib + subfile title/author pass",
              "P-BIB-NOT-WIRED" not in rules and "P-TITLE-MISSING" not in rules and "C-CITE-NO-ENTRY" not in rules,
              rules)
        mm = [f for f in static["findings"] if f["rule"] == "T-CELL-MISMATCH"]
        eq("table: header mismatch after \\toprule caught and \\[4pt]\\bottomrule not falsely flagged", len(mm), 1)
        if mm:
            eq("table: caught row excerpt is H1 & H2 & EXTRA", mm[0]["row_excerpt"], "H1 & H2 & EXTRA")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_brace_argument_end():
    root = Path(tmpdir())
    try:
        T.write_text(root / "main.tex", "\\documentclass{article}\n\\begin{document}\n"
                     "\\input{details}\n\\input{later}\n\\end{document}\n")
        T.write_text(root / "later.tex", "\\section{Independent heading\n")
        child = root / "details.tex"
        line = r"  \caption[Short]{Share is 20\%."
        suffix = "  % author note }\n\n% another comment\n\\label{tab:share}\n\\end{table}\n"
        source = "\\begin{table}\n" + line + suffix
        T.write_text(child, source)
        proj = T.discover(root)
        diag = T.Diag("error", "File ended while scanning", "main.tex", 3)
        diag.context = {"source_line": r"\input{details}"}
        candidate, _ = D.plan_brace_repair(proj, diag, root)
        if check("brace: simple caption produces a patch", candidate is not None):
            eq("brace: only one byte added before space and comment",
               T.apply_patch_text(source, candidate), source.replace(line, line + "}"))
        for continuation in ("More measurements.", r"\emph{Second condition.}"):
            source = ("\\begin{table}\n" + line + "\n% note\n\n" + continuation +
                      "\n\\label{tab:share}\n\\end{table}\n")
            T.write_text(child, source)
            candidate, note = D.plan_brace_repair(proj, diag, root)
            eq("brace: defer a continued caption without patching another file", candidate, None)
            check("brace: manual review points to the child source line", "details.tex:2" in (note or ""))
    finally:
        shutil.rmtree(root, ignore_errors=True)


def test_repair_and_log_fixes():
    # 1. E-UNDEFINED-CS picks last macro on line, fontspec 'cannot be found' -> E-FONT-NOT-FOUND
    d1 = T.Diag("error", "Undefined control sequence.", "main.tex", 10, [], source="log")
    d1.context = {"source_line": r"\textbf{Header} \toprule", "continuation": []}
    T.classify(d1)
    eq("log/cs: picks last macro on source_line", (d1.root_cause or {}).get("macro"), "toprule")
    eq("log/cs: maps to booktabs", (d1.root_cause or {}).get("package"), "booktabs")

    d2 = T.Diag("font", 'Package fontspec Error: The font "MissingFont" cannot be found.', "main.tex", 4)
    T.classify(d2)
    eq("log/font: fontspec cannot be found classified", d2.rule, "E-FONT-NOT-FOUND")

    # 2. verify_repair accepts cross-file -halt-on-error progress
    p_patch = T.Patch("R-ADD-PACKAGE", "main.tex", "insert_after", 1, None, "\\usepackage{amsmath}", diag_id="D001")
    before = [T.Diag("error", "Undefined control sequence.", "sections/intro.tex", 5)]
    before[0].id = "D001"
    after = [T.Diag("error", "Undefined control sequence.", "sections/method.tex", 12)]
    after[0].id = "D001"
    ok_cross, _ = D.verify_repair(p_patch, before, {"checked": True, "success": False}, after)
    check("repair: cross-file halt-on-error progress accepted", ok_cross)

    # 3. preamble_insert_line stops before \begin{document} & places before hyperref
    tmp = tmpdir()
    try:
        T.write_text(os.path.join(tmp, "main.tex"), (
            "\\documentclass{article}\n"
            "\\usepackage[\n  colorlinks=true\n]{hyperref}\n"
            "\\begin{document}\n"
            "\\usepackage{fake}\n"
            "\\end{document}\n"
        ))
        proj = T.discover(tmp)
        ln, op = D.preamble_insert_line(proj, package="booktabs")
        eq("preamble: inserts booktabs before hyperref", (ln, op), (2, "insert_before"))
        ln2, op2 = D.preamble_insert_line(proj, package="cleveref")
        eq("preamble: inserts cleveref after multi-line hyperref", (ln2, op2), (4, "insert_after"))

        # 4. plan_math_shift skips prose commands; plan_alignment_tab checks enclosing tabular
        T.write_text(os.path.join(tmp, "sec.tex"), (
            "\\section{Introduction}\n"
            "\\begin{tabular}{cc}\n"
            "a & b & c \\\\\n"
            "\\end{tabular}\n"
        ))
        dm = T.Diag("error", "Missing $ inserted.", "sec.tex", 1)
        dm.id = "D1"
        pm, _ = D.plan_math_shift(proj, dm, tmp)
        eq("math_shift: never wraps \\section", pm, None)
        da = T.Diag("error", "Misplaced alignment tab character &.", "sec.tex", 3)
        da.id = "D2"
        pa, _ = D.plan_alignment_tab(proj, da, tmp)
        eq("alignment_tab: detects enclosing multi-line tabular", pa, None)

        # 5. stage_sources preserves .bbl when has_bib_sources=False
        src_bbl = os.path.join(tmp, "src_bbl")
        dst_bbl = os.path.join(tmp, "dst_bbl")
        os.makedirs(src_bbl)
        T.write_text(os.path.join(src_bbl, "main.bbl"), "\\bibitem{a} A.\n")
        D.stage_sources(Path(src_bbl), Path(dst_bbl), "main", "bibtex", has_bib_sources=False)
        check("stage: prebuilt .bbl preserved when has_bib_sources=False",
              os.path.isfile(os.path.join(dst_bbl, "main.bbl")))

        # 6. missing biber marks status partial without aborting build check
        b_inp = os.path.join(tmp, "biber_inp")
        b_out = os.path.join(tmp, "biber_out")
        b_work = os.path.join(tmp, "biber_work")
        os.makedirs(b_inp)
        T.write_text(os.path.join(b_inp, "main.tex"), (
            "\\documentclass{article}\n\\usepackage{biblatex}\n"
            "\\begin{document}\nHi.\n\\end{document}\n"
        ))
        tools = {"pdflatex": {"available": True}, "any_engine": True}

        def ok_pdflatex(cmd, cwd, timeout, env=None):
            (Path(cwd) / "main.log").write_text("This is pdfTeX\nOutput written on main.pdf (1 page, 1200 bytes).\n", encoding="utf-8")
            (Path(cwd) / "main.pdf").write_bytes(b"%PDF-1.4\nok\n")
            return {"cmd": " ".join(cmd), "returncode": 0, "output": ""}

        with patch.object(T, "probe_engines", return_value=tools), patch.object(T, "run_command", ok_pdflatex):
            D.main(["--input", b_inp, "--out", b_out, "--work", b_work, "--quiet"])
        res = json.loads(T.read_text(os.path.join(b_out, "result.json"))[0])
        eq("build/biber-missing: status downgraded to partial", res["status"], "partial")
        check("build/biber-missing: status_reason mentions biber",
              "biber" in res["status_reason"], res["status_reason"])
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_contract_and_baseline():
    tmp = tmpdir()
    try:
        # 1. JSON Schema + list-of-dicts + expanded synonyms
        r = {
            "case_id": "c1", "status": "partial", "status_reason": "x",
            "diagnostics": {"d": 1}, "build": {"pages": 2}, "sources": [],
            "deliverables": {"pdf": "main.pdf", "main_tex": "fixed/main.tex",
                             "fixed_sources": "fixed", "build_logs": "build",
                             "report": "report.md", "diff": "fixes/changes.diff"},
        }
        schema_contract = {
            "type": "object",
            "required": ["status", "pdf_path", "fixed_tex", "report", "diff"],
            "properties": {"status": {"type": "string"}, "pdf_path": {"type": "file"}},
        }
        info = D.satisfy_contract(r, schema_contract, report_text="# R\n", diff_text="-a\n+b\n")
        eq("contract/schema: meta keys ignored and missing empty", info["missing"], [])
        eq("contract/schema: pdf_path mapped to deliverables.pdf", r["pdf_path"], "main.pdf")
        eq("contract/schema: fixed_tex mapped to main_tex", r["fixed_tex"], "fixed/main.tex")
        eq("contract/schema: report mapped to report text", r["report"], "# R\n")

        # 2. --baseline + --output-plan + {"content": ...} + compiler error in human_review
        base_dir = os.path.join(tmp, "base")
        edit_dir = os.path.join(tmp, "edit")
        inp_dir = os.path.join(tmp, "inp")
        out_dir = os.path.join(tmp, "out")
        work_dir = os.path.join(tmp, "work")
        for d in (base_dir, edit_dir, inp_dir):
            os.makedirs(d)
        T.write_text(os.path.join(base_dir, "main.tex"),
                     "\\documentclass{article}\n\\begin{document}\nHello.\n\\end{document}\n")
        T.write_text(os.path.join(edit_dir, "main.tex"),
                     "\\documentclass{article}\n\\usepackage{amsmath}\n\\begin{document}\nHello.\n\\end{document}\n")
        T.write_json(os.path.join(inp_dir, "case.json"), {
            "content": {"case_id": "wrap-01", "output_contract": [{"name": "custom_summary"}, {"name": "diff"}]}
        })
        T.write_text(os.path.join(inp_dir, "task.md"), "Adjust layout.")
        plan_file = os.path.join(tmp, "plan.json")
        T.write_json(plan_file, {"custom_summary": "Added amsmath cleanly."})

        tools = {"pdflatex": {"available": True}, "any_engine": True}

        def fail_font(cmd, cwd, timeout, env=None):
            (Path(cwd) / "main.log").write_text(
                'This is XeTeX\n! Package fontspec Error: The font "NoSuchFont" cannot be found.\n',
                encoding="utf-8",
            )
            return {"cmd": " ".join(cmd), "returncode": 1, "output": ""}

        with patch.object(T, "probe_engines", return_value=tools), patch.object(T, "run_command", fail_font):
            D.main(["--input", inp_dir, "--project", edit_dir, "--baseline", base_dir,
                    "--output-plan", plan_file, "--out", out_dir, "--work", work_dir,
                    "--max-iter", "0", "--quiet"])
        res = json.loads(T.read_text(os.path.join(out_dir, "result.json"))[0])
        eq("baseline: case.content unwrapped", res["case_id"], "wrap-01")
        eq("baseline: output-plan custom field kept", res["custom_summary"], "Added amsmath cleanly.")
        check("baseline: changes.diff records manual edit", "+\\usepackage{amsmath}" in res["diff"], res["diff"])
        eq("baseline: task_files deduplicated on Windows", len(res["inputs"]["task_files"]), 1)
        check("baseline: compiler E-FONT-NOT-FOUND added to human_review",
              any(h["item"] == "E-FONT-NOT-FOUND" for h in res["human_review"]), res["human_review"])
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_live_repro_regressions():
    tmp = tmpdir()
    try:
        # 1. Multi-line -file-line-error fontspec log + duplicate collapsing
        fl_log = (
            "./main.tex:4: Package fontspec Error: \n"
            "(fontspec)                The font \"NoSuchFont\" cannot be\n"
            "(fontspec)                found; check installation.\n"
            "l.4 \\begin\n"
            "./main.tex:4: Package fontspec Error: \n"
            "(fontspec)                The font \"NoSuchFont\" cannot be\n"
            "(fontspec)                found; check installation.\n"
            "l.4 \\begin\n"
        )
        diags = T.annotate(T.parse_log(fl_log, tmp))
        eq("repro/fontspec: classified as E-FONT-NOT-FOUND", diags[0].rule, "E-FONT-NOT-FOUND")
        eq("repro/fontspec: font name extracted", (diags[0].root_cause or {}).get("font"), "NoSuchFont")
        eq("repro/fontspec: duplicate blocker collapsed", diags[1].cascade_parent, diags[0].id)

        # 2. Missing graphic & missing include must NOT be E-MISSING-PKG
        miss_log = (
            "./sections/results.tex:8: LaTeX Error: File `figures/plot' not found.\n"
            "l.8 \\includegraphics{figures/plot}\n"
            "./main.tex:21: LaTeX Error: File `sections/missing.tex' not found.\n"
            "l.21 \\input{sections/missing}\n"
            "Runaway argument?\n"
            "./main.tex:11: File ended while scanning use of \\textbf .\n"
            "l.11 \\input{sections/method}\n"
        )
        mdiags = T.annotate(T.parse_log(miss_log, tmp))
        eq("repro/missing: graphic -> E-MISSING-GRAPHIC", mdiags[0].rule, "E-MISSING-GRAPHIC")
        eq("repro/missing: include -> E-MISSING-INCLUDE", mdiags[1].rule, "E-MISSING-INCLUDE")
        eq("repro/runaway: file-line-error after Runaway argument parsed",
           mdiags[2].rule, "E-FILE-ENDED-SCANNING")
        eq("repro/scan: earlier error before E-FILE-ENDED-SCANNING stays live",
           mdiags[0].cascade_parent, None)

        # 3. Six new high-frequency compiler rules
        freq_log = (
            "./main.tex:10: Extra alignment tab has been changed to \\cr.\n"
            "l.10 a & b & c \\\\\n"
            "./main.tex:12: LaTeX Error: \\begin{itemize} on input line 9 ended by \\end{document}.\n"
            "l.12 \\end{document}\n"
            "./main.tex:14: LaTeX Error: Unicode character α (U+03B1) not set up for use with LaTeX.\n"
            "l.14 α\n"
            "./main.tex:16: LaTeX Error: Option clash for package geometry.\n"
            "l.16 \\usepackage\n"
            "./main.tex:18: LaTeX Error: Something's wrong--perhaps a missing \\item.\n"
            "l.18 text\n"
            "./main.tex:20: LaTeX Error: There's no line here to end.\n"
            "l.20 \\\\\n"
        )
        fdiags = T.annotate(T.parse_log(freq_log, tmp))
        eq("repro/rules: six error rules classified",
           [d.rule for d in fdiags],
           ["E-EXTRA-ALIGN-TAB", "E-ENV-MISMATCH", "E-UNICODE-CHAR",
            "E-OPTION-CLASH", "E-MISSING-ITEM", "E-NO-LINE-TO-END"])

        # 4. Overfull line parsing, 'in in' fix, table context classification
        p_ov = os.path.join(tmp, "ov")
        os.makedirs(p_ov)
        T.write_text(os.path.join(p_ov, "main.tex"), (
            "\\documentclass{article}\n\\begin{document}\n"
            "\\begin{table}[t]\n\\begin{tabular}{ll}\na & very long text \\\\\n"
            "\\end{tabular}\n\\end{table}\n\\end{document}\n"
        ))
        proj_ov = T.discover(p_ov)
        ov_diags = T.parse_log(
            "(./main.tex\nOverfull \\hbox (42.5pt too wide) in paragraph at lines 4--6\n)",
            p_ov,
        )
        eq("repro/overfull: line extracted from at lines 4--6", ov_diags[0].line, 4)
        ov_items = C.analyse_overfull(ov_diags, proj=proj_ov)
        eq("repro/overfull: classified as table-or-alignment", ov_items[0]["kind"], "table-or-alignment")
        check("repro/overfull: no 'in in' typo", "in in" not in ov_items[0]["explanation"], ov_items[0]["explanation"])

        # 5. Same-line progress in verify_repair (e.g. R & D -> \text on same line)
        p_same = T.Patch("R-ESCAPE-AMP", "sections/intro.tex", "replace_line", 2,
                         r"R & D \text{x}", r"R \& D \text{x}", diag_id="D001")
        b_same = [T.Diag("error", "Misplaced alignment tab character &.", "sections/intro.tex", 2)]
        b_same[0].id = "D001"
        b_same[0].rule = "E-ALIGNMENT-TAB"
        a_same = [T.Diag("error", "Undefined control sequence.", "sections/intro.tex", 2)]
        a_same[0].id = "D001"
        a_same[0].rule = "E-UNDEFINED-CS"
        ok_same, _ = D.verify_repair(p_same, b_same, {"checked": True, "success": False}, a_same)
        check("repro/verify: accepts same-line progress to different rule", ok_same)

        # 6. probe_engines rejects OSError/nonzero and skips Initial Win CP line
        def fake_subproc(cmd, stdout=None, stderr=None, timeout=None):
            exe = cmd[0]
            if exe == "biber":
                raise OSError("broken binary")
            class _P:
                returncode = 0
                output = (b"Initial Win CP for (console input): (CP936)\r\n"
                          b"Latexmk, John Collins, 8 November 2026. Version 4.89\r\n"
                          if exe == "latexmk" else b"pdfTeX 3.14\n")
            p = _P()
            p.stdout = p.output
            return p

        with patch.object(T, "_which", side_effect=lambda c: "/bin/" + c if c in ("latexmk", "biber", "pdflatex") else None), \
             patch.object(T.subprocess, "run", side_effect=fake_subproc):
            pe = T.probe_engines()
        eq("repro/probe: OSError binary marked unavailable", pe["biber"]["available"], False)
        check("repro/probe: latexmk version skips Initial Win CP",
              "Version 4.89" in pe["latexmk"]["version"], pe["latexmk"])

        # 7. CRLF patch leaves no \r in patches.json/diff; project.root is persistent; --baseline narrows
        inp_cr = os.path.join(tmp, "cr_inp")
        os.makedirs(os.path.join(inp_cr, "paper"))
        (Path(inp_cr) / "paper" / "main.tex").write_bytes(
            b"\\documentclass{article}\r\n\\begin{document}\r\nR & D\r\n\\end{document}\r\n"
        )
        out_cr = os.path.join(tmp, "cr_out")
        work_cr = os.path.join(tmp, "cr_work")
        tools_cr = {"pdflatex": {"available": True}, "any_engine": True}
        calls = []

        def sim_cr(cmd, cwd, timeout, env=None):
            calls.append(1)
            tex = (Path(cwd) / "main.tex").read_text(encoding="utf-8")
            if r"\&" not in tex:
                (Path(cwd) / "main.log").write_text(
                    "This is pdfTeX\n./main.tex:3: Misplaced alignment tab character &.\nl.3 R & D\n",
                    encoding="utf-8",
                )
                return {"cmd": " ".join(cmd), "returncode": 1, "output": ""}
            (Path(cwd) / "main.log").write_text(
                "This is pdfTeX\nOverfull \\hbox (25.0pt too wide) in paragraph at lines 3--3\n"
                "Output written on main.pdf (1 page, 900 bytes).\n",
                encoding="utf-8",
            )
            (Path(cwd) / "main.pdf").write_bytes(b"%PDF-1.4\nok\n")
            return {"cmd": " ".join(cmd), "returncode": 0, "output": ""}

        with patch.object(T, "probe_engines", return_value=tools_cr), \
             patch.object(T, "run_command", sim_cr), patch.object(D, "PREVIEW_TOOLS", ()):
            D.main(["--input", inp_cr, "--out", out_cr, "--work", work_cr, "--quiet"])
        res_cr = json.loads(T.read_text(os.path.join(out_cr, "result.json"))[0])
        eq("repro/crlf: applied R-ESCAPE-AMP without \\r in old/new",
           res_cr["fixes"]["applied"][0]["old"], "R & D")
        eq("repro/root: project.root points to persistent paper dir",
           Path(res_cr["project"]["root"]).resolve(), (Path(inp_cr) / "paper").resolve())
        check("repro/overfull: severe >10pt overfull added to human_review",
              any(h["item"] == "W-OVERFULL" and h["line"] == 3 for h in res_cr["human_review"]),
              res_cr["human_review"])
        check("repro/overfull: severe >10pt overfull added to uncertainties",
              any("严重溢出" in u for u in res_cr["uncertainties"]), res_cr["uncertainties"])
        # Verify --baseline wrapper dir narrows automatically to paper/
        edit_cr = os.path.join(tmp, "cr_edit")
        shutil.copytree(os.path.join(out_cr, "fixed"), edit_cr)
        out_cr2 = os.path.join(tmp, "cr_out2")
        with patch.object(T, "probe_engines", return_value=tools_cr), \
             patch.object(T, "run_command", sim_cr), patch.object(D, "PREVIEW_TOOLS", ()):
            rc2 = D.main(["--input", inp_cr, "--project", edit_cr, "--baseline", inp_cr,
                          "--out", out_cr2, "--work", work_cr, "--max-iter", "0", "--quiet"])
        eq("repro/baseline-narrow: exit 0", rc2, 0)
        res_cr2 = json.loads(T.read_text(os.path.join(out_cr2, "result.json"))[0])
        check("repro/baseline-narrow: diff captures R \\& D change",
              r"+R \& D" in (Path(out_cr2) / "fixes" / "changes.diff").read_text(encoding="utf-8"))
        eq("repro/baseline-narrow: modified list has main.tex", res_cr2["fixes"]["files_modified"], ["main.tex"])
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_delivery_acceptance():
    import delivery
    tmp = Path(tmpdir())
    try:
        out = tmp / "out"
        (out / "fixed").mkdir(parents=True)
        text = "\\documentclass{article}\n\\begin{document}\nValue 12.34\\label{tab:data}\n\\end{document}\n"
        T.write_text(out / "fixed/main.tex", text)
        (out / "main.pdf").write_bytes(b"%PDF-1.4\n")
        T.write_text(out / "repro.txt", "example")
        base = {"status": "success", "build": {}, "deliverables": {
            "pdf": "main.pdf", "main_tex": "fixed/main.tex", "fixed_sources": "fixed"}}
        schema = {"type": "object", "required": ["status", "pdf_path", "review"],
                  "properties": {"status": {"type": "string", "enum": ["success", "partial"]},
                                 "pdf_path": {"type": "file"},
                                 "review": {"type": "object", "required": ["items"],
                                            "properties": {"items": {"type": "array", "minItems": 1,
                                                                     "items": {"type": "integer"}}}}}}
        result = {**base, "review": {"items": [True]}}
        contract = D.satisfy_contract(result, schema, out_dir=out)
        check("delivery rejects bool where integer required",
              any(e["field"] == "review.items[0]" for e in contract["errors"]), contract)
        result["review"] = {"items": [1]}
        contract = D.satisfy_contract(result, schema, out_dir=out)
        eq("delivery verifies nested schema and existing PDF", contract["errors"], [])
        result["pdf_path"] = "missing.pdf"
        check("delivery rejects a dangling declared file",
              bool(D.satisfy_contract(result, schema, out_dir=out)["errors"]))
        result["pdf_path"] = "../repro.txt"
        check("delivery rejects a file outside the output directory",
              bool(D.satisfy_contract(result, schema, out_dir=out)["errors"]))
        result["pdf_path"] = "fake.pdf"
        (out / "fake.pdf").write_text("not a PDF", encoding="utf-8")
        check("delivery checks PDF header",
              bool(D.satisfy_contract(result, schema, out_dir=out)["errors"]))
        result["review"] = {}
        check("delivery rejects a missing nested required field",
              any(e["field"] == "review.items" for e in D.satisfy_contract(result, schema, out_dir=out)["errors"]))
        missing = {**base}
        contract = D.satisfy_contract(missing, ["narrative"], out_dir=out)
        check("delivery placeholder is flagged as incomplete", contract["errors"])
        try:
            D._apply_output_plan(result, {"fields": {"build": {"success": True}}})
            check("delivery measured facts cannot be overwritten", False)
        except ValueError:
            check("delivery measured facts cannot be overwritten", True)

        sha = T.sha256_file(out / "main.pdf")
        plan = {"requirements": [{"id": "table", "request": "Preserve the measurement",
                                  "status": "done", "pages": [1],
                                  "evidence": [{"file": "fixed/main.tex", "line": 3,
                                                "contains": ["12.34", r"\label{tab:data}"]}]}],
                "page_reviews": [{"page": 1, "pdf_sha256": sha, "outcome": "pass",
                                  "checks": ["Table values and caption fit the column"]}]}
        verified = delivery.task_checks(plan, out, sha, 1)
        eq("delivery checks source excerpt and current page identity", verified["state"], "evidence_checked")
        plan["page_reviews"][0]["pdf_sha256"] = "stale"
        check("delivery stale page review leaves requirement incomplete",
              delivery.task_checks(plan, out, sha, 1)["errors"])
        plan["page_reviews"][0]["pdf_sha256"] = sha
        (out / "fixed/main.tex").write_text(text.replace("12.34", "12.35"), encoding="utf-8")
        check("delivery catches a changed measurement in the cited source",
              delivery.task_checks(plan, out, sha, 1)["errors"])
        plan["requirements"][0]["status"] = "blocked"
        plan["requirements"][0]["reason"] = "Missing author affiliation"
        check("delivery reports blocked task even if a PDF exists",
              delivery.task_checks(plan, out, sha, 1)["errors"])
        source = tmp / "build-source"
        source.mkdir()
        T.write_text(source / "main.tex", r"\documentclass{article}\begin{document}Test\end{document}")
        tools = {"pdflatex": {"available": True}}
        calls = []

        def unsettled_then_stable(cmd, cwd, timeout):
            calls.append(cmd)
            message = "LaTeX Warning: Label(s) may have changed. Rerun to get cross-references right.\n" if len(calls) < 3 else ""
            T.write_text(Path(cwd) / "main.log", "This is pdfTeX\n" + message + "Output written on main.pdf (1 page, 100 bytes).\n")
            (Path(cwd) / "main.pdf").write_bytes(b"%PDF-1.4\n")
            return {"returncode": 0, "cmd": " ".join(cmd), "output": ""}

        builder = D.Builder(source, "none", tools, tmp / "logs", 10)
        plan_steps = T.build_plan(T.discover(source), "pdflatex", "none")
        with patch.object(T, "run_command", unsettled_then_stable):
            report, diags = builder.build(plan_steps, "settle")
        eq("build reruns until reference state is settled", len(calls), 3)
        check("build exports the extra pass for independent replay", len(plan_steps["steps"]) == 3 and report["success"])
        check("build clears the prior rerun warning", not any(d.rule == "W-RERUN" for d in diags))

        original, migrated = tmp / "original", tmp / "migrated"
        original.mkdir()
        migrated.mkdir()
        T.write_text(original / "intro.tex", r"\cite{smith}\label{sec:one}\ref{sec:one}")
        T.write_text(migrated / "main.tex", r"\cite{smith}\label{sec:one}\ref{sec:one}")
        findings = C.anti_cheat(T.discover(original), T.discover(migrated))
        eq("integrity permits moving material between files", [f for f in findings if f["severity"] == "error"], [])
        T.write_text(migrated / "main.tex", r"\cite{jones}\label{sec:one}\ref{sec:one}")
        check("integrity catches replacement of citation key without count change",
              any(f["rule"] == "A-KEY-REMOVED" for f in C.anti_cheat(T.discover(original), T.discover(migrated))))
        (migrated / "main.tex").unlink()
        T.write_text(migrated / "main.tex", r"\documentclass{article}")
        check("integrity catches removed file content",
              any(f["severity"] == "error" for f in C.anti_cheat(T.discover(original), T.discover(migrated))))
    finally:
        shutil.rmtree(tmp)


def test_real_template_delivery():
    """A synthetic supplied template with migrated text, equations and a multipage table."""
    tmp = Path(os.environ["LB_TEMPLATE_TEST_DIR"]).resolve() if os.environ.get("LB_TEMPLATE_TEST_DIR") else Path(tmpdir())
    tmp.mkdir(parents=True, exist_ok=True)
    try:
        original = tmp / "original"
        edited = tmp / "edited"
        inp = tmp / "input"
        out = tmp / "out"
        inp.mkdir()
        original.mkdir()
        edited.mkdir()
        T.write_text(edited / "journal.cls", r"""
\NeedsTeXFormat{LaTeX2e}
\ProvidesClass{journal}[2026/11/29 Test template]
\LoadClass{article}
\RequirePackage{amsmath,longtable,booktabs}
""")
        rows = "\n".join("%d & %.2f \\\\" % (i, i / 10) for i in range(1, 91))
        body = r"""
\title{Measured response}
\author{Ann Able}
\date{}
\begin{document}
\maketitle
See Eq.~\ref{eq:response} and Table~\ref{tab:response}.
\begin{equation}
y = a x + b \label{eq:response}
\end{equation}
\begin{longtable}{lr}
\caption{Response values}\label{tab:response}\\
\toprule
Index & Response\\
\midrule
\endfirsthead
\toprule
Index & Response\\
\midrule
\endhead
""" + rows + r"""
\\\bottomrule
\end{longtable}
\end{document}
"""
        T.write_text(original / "main.tex", "\\documentclass{article}\n" + body)
        T.write_text(edited / "main.tex", "\\documentclass{journal}\n" + body)
        case = {"case_id": "synthetic-template", "output_contract": [
            {"name": "fixed_tex", "type": "file"}, {"name": "pdf_path", "type": "file"},
            {"name": "migration_summary", "type": "string", "minLength": 10}]}
        T.write_json(inp / "case.json", case)
        T.write_text(inp / "task.md", "Use the supplied journal class, retain all 90 table values, equation and author, repeat table headers.")
        D.main(["--input", str(inp), "--project", str(edited), "--baseline", str(original),
                "--out", str(out), "--work", str(tmp / "work"), "--max-iter", "0", "--quiet"])
        result = json.loads((out / "result.json").read_text(encoding="utf-8"))
        check("real template builds a multipage PDF", result["build"]["success"] and result["build"]["pages"] >= 2)
        eq("real template missing narrative prevents success", result["status"], "partial")
        plan = {"fields": {"migration_summary": "Moved the manuscript into the supplied journal class and kept all measurements."},
                "requirements": [
                    {"id": "class", "request": "Use supplied journal class", "status": "done",
                     "evidence": [{"file": "fixed/main.tex", "contains": [r"\documentclass{journal}", r"\author{Ann Able}"]},
                                  {"file": "fixed/journal.cls", "contains": [r"\ProvidesClass{journal}"]}]},
                    {"id": "values", "request": "Preserve data and repeated headers", "status": "done",
                     "evidence": [{"file": "fixed/main.tex", "contains": [r"\endfirsthead", r"\endhead", "90 & 9.00", r"\label{eq:response}"]}]}]}
        plan_file = tmp / "plan.json"
        T.write_json(plan_file, plan)
        command = [sys.executable, "-X", "utf8", "-B", os.path.join(HERE, "delivery.py"),
                   "--out", str(out), "--plan", str(plan_file), "--verify-rebuild"]
        proc = subprocess.run(command, capture_output=True, timeout=120)
        eq("real template acceptance entry point succeeds", proc.returncode, 0)
        if proc.returncode:
            print(proc.stdout.decode(errors="replace"), proc.stderr.decode(errors="replace"))
        accepted = json.loads((out / "result.json").read_text(encoding="utf-8"))
        eq("real template contract validated and status refreshed", accepted["status"], "success")
        check("real template exported sources independently rebuilt", accepted["acceptance"]["rebuild"]["success"])
        eq("real template acceptance preserves reviewed PDF hash", accepted["build"]["pdf_sha256"], result["build"]["pdf_sha256"])
        eq("real template report reflects successful acceptance", "状态 | **success**" in (out / "report.md").read_text(encoding="utf-8"), True)
        T.write_text(out / "fixed/main.tex", (out / "fixed/main.tex").read_text(encoding="utf-8") + "\n% edited after build\n")
        stale = subprocess.run(command, capture_output=True, timeout=15)
        check("real template refuses to certify sources edited after compilation", stale.returncode != 0)
    finally:
        if not os.environ.get("LB_TEMPLATE_TEST_DIR"):
            shutil.rmtree(tmp)


def test_applicable_patches():
    import shutil
    git = shutil.which("git")
    if not git:
        raise RuntimeError("--git-diff requires Git")
    tmp = Path(tmpdir())
    try:
        cases = [
            (b"old\n", b"new\n", "modified.tex", "modified.tex"),
            (None, b"new file\n", None, "added.tex"),
            (b"removed\n", None, "removed.tex", None),
            (b"renamed\n", None, "old name.tex", None),
            (None, b"renamed\n", None, "new name.tex"),
            (b"old\r\nlast\r\n", b"new\r\nlast\r\n", "crlf.tex", "crlf.tex"),
            (b"old without LF", b"new without LF", "no-eol.tex", "no-eol.tex"),
            (None, b"", None, "empty.tex"),
            (b"", None, "empty-removed.tex", None),
            ("旧编码\n".encode("gb18030"), "新编码\n".encode("gb18030"), "legacy.tex", "legacy.tex"),
        ]
        expected, chunks = {}, []
        for old, new, before, after in cases:
            if before:
                (tmp / before).write_bytes(old)
            if after:
                expected[after] = new
            chunks.append(T.unified_diff_bytes(old or b"", new or b"",
                                               "a/" + before if before else "/dev/null",
                                               "b/" + after if after else "/dev/null"))
        patch = tmp / "changes.diff"
        patch.write_bytes(b"\n".join(chunks))
        env = dict(os.environ, GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull)
        checked = subprocess.run([git, "apply", "--check", str(patch)], cwd=tmp, env=env, capture_output=True)
        eq("patches pass real git apply --check", checked.returncode, 0)
        if checked.returncode:
            raise AssertionError(checked.stderr.decode(errors="replace"))
        applied = subprocess.run([git, "apply", str(patch)], cwd=tmp, env=env, capture_output=True)
        eq("patches apply to the actual original files", applied.returncode, 0)
        for _, _, before, after in cases:
            if before and not after:
                check("patch deletes " + before, not (tmp / before).exists())
        for filename, data in expected.items():
            eq("patch restores exact bytes for " + filename, (tmp / filename).read_bytes(), data)
        # Exercise the normal doctor entry point and its --baseline file lists.
        base, edit = tmp / "base", tmp / "edit"
        base.mkdir()
        edit.mkdir()
        T.write_text(base / "original.tex", r"\documentclass{article}\begin{document}Hello\end{document}")
        T.write_text(edit / "main.tex", r"\documentclass{journal}\begin{document}Hello\end{document}")
        T.write_text(edit / "journal.cls", r"\LoadClass{article}")
        D.main(["--input", str(base), "--project", str(edit), "--baseline", str(base),
                "--out", str(tmp / "out"), "--work", str(tmp / "work"), "--no-build", "--quiet"])
        result = json.loads((tmp / "out/result.json").read_text(encoding="utf-8"))
        eq("baseline records deletion of original entry", result["fixes"]["files_removed"], ["original.tex"])
        replay = tmp / "replay"
        shutil.copytree(base, replay)
        proc = subprocess.run([git, "apply", str(tmp / "out/fixes/changes.diff")],
                              cwd=replay, env=env, capture_output=True)
        eq("doctor-generated complete patch replays", proc.returncode, 0)
        eq("doctor replay matches all delivered source hashes",
           T.tree_hashes(replay), result["reproducibility"]["source_hashes"])
    finally:
        shutil.rmtree(tmp)


def test_preview_coverage():
    try:
        import pymupdf
    except ImportError:
        import fitz as pymupdf
    tmp = Path(tmpdir())
    try:
        pdf = tmp / "four-pages.pdf"
        with pymupdf.open() as doc:
            for i in range(4):
                doc.new_page().insert_text((60, 60), "Page %d" % (i + 1))
            doc.save(pdf)
        with patch.object(D, "PREVIEW_TOOLS", ()):
            all_pages = D.render_previews(str(pdf), str(tmp / "all"), page_count=4)
            selected = D.render_previews(str(pdf), str(tmp / "selected"), [2, 4], 4)
            invalid = D.render_previews(str(pdf), str(tmp / "invalid"), [5], 4)
        eq("fallback renders every page including the fourth", all_pages["pages"], [1, 2, 3, 4])
        check("fourth page PNG is real", (tmp / "all/page-4.png").read_bytes().startswith(b"\x89PNG"))
        eq("affected-page rendering only renders the requested pages", selected["pages"], [2, 4])
        eq("affected-page directory contains only those PNGs",
           sorted(p.name for p in (tmp / "selected").glob("*.png")), ["page-2.png", "page-4.png"])
        eq("invalid page does not silently disappear", invalid["rendered"], False)
        eq("page range parsing deduplicates pages", D.parse_preview_pages("2,4-6,4"), [2, 4, 5, 6])
    finally:
        shutil.rmtree(tmp)


def test_manuscript_coverage():
    import manuscript as M
    tmp = Path(tmpdir()).resolve()
    try:
        source = tmp / "main.tex"
        evidence = tmp / "evidence.json"
        T.write_text(source, r"\documentclass{article}" + "\n" +
                     r"\begin{document}\begin{abstract}摘要\evidence{S-2}\end{abstract}" + "\n" +
                     r"正文\evidence{S-1} % \evidence{S-2}" + "\n" + r"\end{document}")
        entries = [{"id": i, "claim": "主张", "file": "supplement.pdf",
                    "source_kind": "supplement", "pdf_pages": [1, 2],
                    "quote": "quoted text"} for i in ("S-1", "S-2")]
        T.write_json(evidence, {"entries": entries})
        spec = {"source": "main.tex", "evidence": "evidence.json",
                "minimum_supplementary": 2, "minimum_evidence": 2,
                "fact_review": "review.json"}
        # Missing review is a validation failure, with coverage still measurable
        # when no review file was declared.
        pending = {k: v for k, v in spec.items() if k != "fact_review"}
        report = M.inspect_project(tmp, pending)
        eq("manuscript excludes abstract/comment evidence", report["supplementary_used"], 1)
        eq("manuscript detects unused id", report["unused"], ["S-2"])
        eq("body count excludes abstract and markers", report["body_han"], 2)
        check("unreviewed facts remain incomplete", bool(report["unverified"]))
        T.write_text(source, source.read_text(encoding="utf-8") .replace(r"正文\evidence{S-1}", r"正文\evidence{S-1,S-2}"))
        review = {
            "source_sha256": M.digest(source), "evidence_sha256": M.digest(evidence),
            "checks": [{"id": i, "outcome": "pass", "source_location": "supplement.pdf p1-2",
                        "explanation": "Reviewed object, denominator and conditions."} for i in ("S-1", "S-2")],
            "difference_checks": [{"id": "S-1", "minuend": "90", "subtrahend": "84", "result": "6", "unit": "h"}]}
        T.write_json(tmp / "review.json", review)
        report = M.inspect_project(tmp, spec)
        eq("current complete review passes", report["status"], "checked")
        eq("computed usage has actual source line", report["actual_locations"]["S-2"], [3])
        eq("difference uses converted inputs", report["difference_checks"][0]["actual"], "6")
        review["difference_checks"][0]["result"] = "12"
        T.write_json(tmp / "review.json", review)
        eq("wrong difference blocks an otherwise current fact review", M.inspect_project(tmp, spec)["status"], "partial")
        review["difference_checks"][0]["result"] = "6"
        T.write_json(tmp / "review.json", review)
        generated = M.appendix_source(tmp, {"projects": [spec]}, {"projects": [report]})
        eq("one automatic appendix table", generated.count(r"\begin{longtable}"), 1)
        check("appendix is landscape", "landscape" in generated)
        check("appendix includes both ids", all(i in generated for i in ("S-1", "S-2")))
        appendix = tmp / "appendix.tex"
        strict_plan = {"projects": [spec], "appendix": "appendix.tex", "verify_generated_appendix": True}
        T.write_text(appendix, generated)
        eq("fresh generated appendix rows pass", M.check_plan(tmp, strict_plan)["status"], "checked")
        T.write_text(appendix, generated.replace(r" & 3 \\", r" & 99 \\", 1))
        check("stale appendix source line fails despite correct identifiers", any("appendix rows" in e for e in
              M.check_plan(tmp, strict_plan)["errors"]))
        check("cross-project duplicate IDs fail", any("across projects" in e for e in
              M.check_plan(tmp, {"projects": [spec, spec]})["errors"]))
        T.write_text(source, source.read_text(encoding="utf-8") + "\n% changed")
        check("editing invalidates fact review", bool(M.inspect_project(tmp, spec)["unverified"]))
        T.write_text(source, source.read_text(encoding="utf-8") + "\n\ufffd")
        check("replacement character is reported with source location", any("U+FFFD" in e for e in
              M.check_plan(tmp, {"projects": [spec]})["errors"]))
        source.write_bytes(b"\xff")
        check("invalid UTF-8 bytes are reported", any("invalid UTF-8" in e for e in
              M.check_plan(tmp, {"projects": [spec]})["errors"]))
        T.write_text(source, r"\begin{document}\evidence{S-1,S-2,missing}\end{document}")
        eq("unknown explicit id is detected", M.inspect_project(tmp, pending)["undefined"], ["missing"])
        entries.append(entries[0])
        T.write_json(evidence, {"entries": entries})
        check("duplicate registry id fails", "duplicate evidence ids" in M.inspect_project(tmp, pending)["errors"])
        failed = M.check_plan(tmp, {"projects": [{"source": "../outside", "evidence": "evidence.json"}]})
        eq("invalid project cannot pass", failed["status"], "partial")
        eq("empty batch cannot pass", M.check_plan(tmp, {})["status"], "partial")
        eq("unicode exponent is font-safe", M.tex_escape("10⁻³"), r"10\textsuperscript{-3}")
        eq("unicode subscript is font-safe", M.tex_escape("H₂O"), r"H\textsubscript{2}O")
        eq("unicode math symbols are explicit", M.tex_escape("ε≤μ"),
           r"\ensuremath{\varepsilon}\ensuremath{\leq}\ensuremath{\mu}")
        eq("geometry and uncertainty symbols are font-safe", M.tex_escape("⇒ ± …"),
           r"\ensuremath{\Rightarrow} \ensuremath{\pm} \dots{}")
        eq("geometry and membership glyphs keep their distinctions", M.tex_escape("∠ ∡ ⊥ ∈"),
           r"\ensuremath{\angle} \ensuremath{\measuredangle} \ensuremath{\perp} \ensuremath{\in}")
        # Exercise the production doctor entry point with a manuscript plan.
        inp = tmp / "input"
        inp.mkdir()
        T.write_text(inp / "main.tex", r"\documentclass{article}\begin{document}Text\end{document}")
        out = tmp / "delivery"
        D.main(["--input", str(inp), "--out", str(out), "--work", str(tmp / "work"),
                "--no-build", "--quiet"])
        result = json.loads((out / "result.json").read_text(encoding="utf-8"))
        D.finish_delivery(result, str(out), [], output_plan={"manuscript": {"projects": [
            {"source": "fixed/main.tex", "evidence": "missing.json"}]}})
        eq("manuscript errors downgrade delivery", result["status"], "partial")
        eq("manuscript errors downgrade task state", result["acceptance"]["task"]["state"], "incomplete")
        check("manuscript gate reaches brief", any(e["field"] == "manuscript" for e in
              json.loads((out / "brief.json").read_text(encoding="utf-8"))["acceptance_errors"]))
        check("manuscript delivery requires rebuild", any(e["field"] == "rebuild" for e in
              result["acceptance"]["task"]["errors"]))
    finally:
        shutil.rmtree(tmp)


TESTS = [
    ("manuscript coverage and stale reviews", test_manuscript_coverage),
    ("text utilities", test_text_utils),
    ("project discovery", test_project_discovery),
    ("structural audit", test_structure_audit),
    ("log: classic error block", test_log_classic),
    ("log: -file-line-error block", test_log_fileline),
    ("log: file-ended scanning", test_log_scanning),
    ("log: warnings and overfull", test_log_warnings),
    ("log: missing class", test_log_missing_class),
    ("log: bibtex/biber", test_bib_logs),
    ("aux/bbl/bib parsing", test_aux_bbl_bib),
    ("tables", test_table_checks),
    ("math", test_math_checks),
    ("template and graphics", test_template_and_graphics),
    ("patch engine", test_patch_engine),
    ("integrity guard", test_integrity_guard),
    ("output contract", test_contract),
    ("static checks are idempotent", test_static_idempotent),
    ("doctor end-to-end (static mode)", test_doctor_end_to_end),
    ("timeout rollback and stale PDF", test_timeout_rollback),
    ("bib edge cases and bibtex log", test_bib_edge_cases),
    ("verbatim masking and discovery", test_verbatim_and_discovery_edge_cases),
    ("table/math/ref/graphics fixes", test_table_math_ref_graphics_fixes),
    ("repair and log fixes", test_repair_and_log_fixes),
    ("brace argument endpoints", test_brace_argument_end),
    ("contract schema and baseline diff", test_contract_and_baseline),
    ("live reproduction regressions", test_live_repro_regressions),
    ("delivery task evidence and schema", test_delivery_acceptance),
]


def main():
    failures = 0
    tests = TESTS + ([("real TeX and portable rebuild", test_real_tex), ("real supplied template and delivery", test_real_template_delivery)] if "--real-tex" in sys.argv else [])
    if "--git-diff" in sys.argv:
        tests.append(("actual patch replay", test_applicable_patches))
    if "--preview-test" in sys.argv:
        tests.append(("PDF page coverage", test_preview_coverage))
    for name, fn in tests:
        try:
            fn()
        except Exception as exc:  # noqa: BLE001
            import traceback
            failures += 1
            RESULTS.append((name, False, "%s: %s" % (type(exc).__name__, exc)))
            sys.stderr.write("ERROR in %s\n" % name)
            if VERBOSE:
                traceback.print_exc()
    passed = len([r for r in RESULTS if r[1]])
    failed = [r for r in RESULTS if not r[1]]
    print("")
    print("=" * 72)
    print("latex-build-doctor selftest: %d/%d assertions passed, %d group(s) with errors"
          % (passed, len(RESULTS), failures))
    if failed:
        print("")
        for name, _ok, detail in failed:
            print("  FAIL %s  %s" % (name, detail))
    print("=" * 72)
    return 0 if not failed else 1


if __name__ == "__main__":
    sys.exit(main())
