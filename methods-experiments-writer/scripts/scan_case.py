#!/usr/bin/env python3
"""scan_case.py - step 1..3 of the methods-experiments-writer skill.

Reads the case contract and every material file, then writes a provenance
ledger: one row per atomic fact, each with a locator a reviewer can re-open.

    python3 scripts/scan_case.py --input /input --work /app/work

Writes
    <work>/contract.json    what the deliverable must contain (from case.json)
    <work>/inventory.json   every input file, class, size, sha256
    <work>/evidence.json    the ledger
    <work>/scan_report.md   what was found, what conflicts, what is missing

Never invents a value. A fact that is not in a file simply has no row, and
appears in the gap list at the end of scan_report.md.
"""

from __future__ import annotations

import argparse
import csv
import io
import json
import os
import re
import shutil
import subprocess
import sys
import xml.etree.ElementTree as ET
import zipfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import mew_lib as L  # noqa: E402
from parameter_schedule import source_schedules  # noqa: E402

DEFAULT_CONTRACT = {
    "methods_section": "markdown text of the Methods and Experiments section",
    "parameter_table": "table of name / value / unit / target / source",
    "evidence_map": "per-fact source locator",
    "coverage_report": "six-element status and gaps",
    "open_questions": "items the author must confirm",
}

HARDWARE_RE = re.compile(
    r"\b(?:NVIDIA\s+|AMD\s+)?(A100|H100|H800|H200|B200|A800|A40|A6000|L40S|V100|P100|K80|T4|L4|A10G?|RTX\s?\d{4}|"
    r"Tesla\s+\w+|GeForce\s+\w+|MI\d{3}|EPYC\s+\w+|Xeon\s+\w+|i[579]-\d{4,5}\w*|TPU\s*v\d+[a-z]?)\b",
    re.I,
)
INSTRUMENT_RE = re.compile(r"\b(?:XRD|SEM|TEM|FTIR|NMR|HPLC|GC-MS|ICP-OES|BET)\b")
# (canonical name, pattern, group index holding the version string)
VERSION_RES = [
    ("torch_version", r"\b(?:torch|pytorch)\s*(?:version)?\s*[=:v ]\s*([0-9]+\.[0-9][0-9A-Za-z.\-]*)", 1),
    ("tensorflow_version", r"\btensorflow\s*(?:version)?\s*[=:v ]\s*([0-9]+\.[0-9][0-9A-Za-z.\-]*)", 1),
    ("python_version", r"\bpython\s*(?:version)?\s*[=:v ]\s*([0-9]+\.[0-9][0-9A-Za-z.\-]*)", 1),
    ("cuda_version", r"\bcuda\s*(?:version)?\s*[=:v ]\s*([0-9]+\.[0-9][0-9A-Za-z.\-]*)", 1),
    ("cudnn_version", r"\bcudnn\s*(?:version)?\s*[=:v ]\s*([0-9]+\.[0-9][0-9A-Za-z.\-]*)", 1),
    ("numpy_version", r"\bnumpy\s*(?:version)?\s*[=:v ]\s*([0-9]+\.[0-9][0-9A-Za-z.\-]*)", 1),
    ("framework_version", r"\b([A-Za-z][A-Za-z0-9_\-]{2,30})\s*==\s*([0-9]+\.[0-9][0-9A-Za-z.\-]*)", 2),
]
TS_RE = re.compile(r"\b(20\d\d[-/]\d\d[-/]\d\d([ T]\d\d:\d\d(:\d\d)?)?)\b")
DUR_RE = re.compile(r"\b(?:elapsed|took|time|wall|duration)\D{0,12}((?:\d+h)?(?:\d+m)?(?:\d+(?:\.\d+)?s))\b", re.I)
EPOCH_RE = re.compile(r"\b(?:epoch|ep)\s*[=: ]?\s*(\d+)\s*(?:/|of)\s*(\d+)\b", re.I)
KV_RE = re.compile(
    r"(?:^|[\s,，;；。\[\{(])(?:"
    r"(?P<k_asc>[A-Za-z][A-Za-z0-9_.\-/]{1,48})\s*(?:=|:|：|\s)\s*"
    r"|(?P<k_zh>[\u4e00-\u9fff][A-Za-z0-9_\u4e00-\u9fff.\-/]{0,32})\s*(?:=|:|：)\s*"
    r")(?P<v>(?:\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?)(?:[eE][-+]?\d+)?%?)(?![0-9])"
)
KV_SYM_RE = re.compile(
    r"(?:^|[\s,，;；。\[\{(])"
    r"(?P<k>optimizer|optim|scheduler|sched|precision|dtype|mixed_precision|metric|eval_metric|solver|arch|model|"
    r"优化器|调度器|混合精度|精度|评价指标|评估指标|求解器)\s*[=:：]\s*"
    r"(?P<v>[A-Za-z0-9_\u4e00-\u9fff.\-/]{2,40})(?=$|[\s,，;；。\]\)}])",
    re.I,
)
OVERRIDE_RES = [
    re.compile(
        r"\s+read from (?:the )?command line,\s+overriding config(?:uration)? value\s+"
        r"(" + L.NUM_RE.pattern + r")(?![\w.])",
        re.I,
    ),
    re.compile(
        r"[^\n]{0,60}?\boverrid(?:ing|es|den)\s+(?:config(?:uration)?|default)\s*(?:value\s*)?(?:from\s+)?"
        r"(" + L.NUM_RE.pattern + r")(?![\w.])",
        re.I,
    ),
    re.compile(
        r"[^\n]{0,40}?(?:覆盖(?:配置|默认)(?:值)?|命令行覆盖)\s*[:：]?\s*"
        r"(" + L.NUM_RE.pattern + r")(?![\w.])",
        re.I,
    ),
]
OVERRIDE_FALLBACK_RE = re.compile(
    r"[^\n]{0,40}?\b(?:was|from)\s+(?:config(?:uration)?\s+)?(" + L.NUM_RE.pattern + r")(?![\w.])",
    re.I,
)
SPLIT_RE = re.compile(
    r"(?:\b(?:split|train|val|valid|validation|test|dev|holdout|calib\w*)\b|划分|切分|训练集|验证集|测试集)"
    r"[^0-9\n]{0,40}?(?<![A-Za-z0-9.\-])"
    r"((?:\d+(?:\.\d+)?\s*(?:%|[kKmMbB])?\s*[:/]\s*){1,4}\d+(?:\.\d+)?\s*(?:%|[kKmMbB])?)",
    re.I,
)
COUNT_RE = re.compile(
    r"(?<![A-Za-z0-9_])(\d[\d,]{2,})\s*(?:samples|records|rows|examples|images|molecules|structures|frames|tokens|documents|entries|items|points)\b"
    r"|(?<![A-Za-z0-9_])(\d[\d,]{1,})\s*(?:条|个|例)?\s*(?:样本|数据|记录|分子|结构|患者|案例)",
    re.I,
)
RUN_CMD_RE = re.compile(
    r"^\s*(?:\$|>|#)?\s*((?:python3?|bash|sh|torchrun|deepspeed|accelerate|mpirun|srun|nohup|conda|pip|docker)\b[^\n]{0,220})",
    re.M,
)
BASELINE_RE = re.compile(r"\b(baseline|baselines|compared with|compared to)\b|对照|基线|对比", re.I)
SPLIT_COUNT_RE = re.compile(
    r"(?:train|training)\s*[=:]\s*(\d[\d,]*)\D{0,24}"
    r"(?:val|valid|validation|dev)\s*[=:]\s*(\d[\d,]*)\D{0,24}"
    r"(?:test)\s*[=:]\s*(\d[\d,]*)",
    re.I,
)
BASELINE_VERSION_RE = re.compile(
    r"(?:\bbaseline\b|基线)[^.\n]{0,40}?(?:"
    r"(\bv\d+\.\d+(?:\.\d+)*\b)"
    r"|(?:\b(?:version|ver\.?|release)\b|版本)\s*[:：=]?\s*(\bv?\d+\.\d+(?:\.\d+)*\b)"
    r"|(\b\d+\.\d+\.\d+\b)"
    r")",
    re.I,
)
GPUMEM_RE = re.compile(r"\b(\d{2,3})\s*GB\b")
GPUCOUNT_RE = re.compile(r"\b(?:count|num_gpus|world_size|devices)\s*[=:]\s*(\d+)")
REPEATS_RE = re.compile(
    r"(?:\b(?:averaged\s+over|over|across|repeated|repeats?|runs?|trials?)\s*"
    r"(?:of\s+)?(\d+)\s*(?:repeats?|independent\s+runs?|runs?|trials?|times|seeds)\b"
    r"|(\d+)\s*次(?:独立)?(?:重复|运行|试验)"
    r"|重复\s*(\d+)\s*次)",
    re.I,
)


def _match_override(line, end_pos):
    for rx in OVERRIDE_RES:
        m = rx.match(line, end_pos)
        if m:
            return m.group(1)
    if "overrid" in line.lower() or "覆盖" in line:
        m = OVERRIDE_FALLBACK_RE.match(line, end_pos)
        if m:
            return m.group(1)
    return None


def _kv_iter(text):
    for m in KV_RE.finditer(text):
        k = m.group("k_asc") or m.group("k_zh")
        yield k, m.group("v"), m.start("k_asc") if m.group("k_asc") else m.start("k_zh"), m.end("v")

# Keys that look like a parameter but are a counter or an error, not a setting.
# Reading "Epoch 1/120" as epochs=1 is the classic way a results table lies.
LOG_KEY_EXCLUDE = re.compile(
    r"^(epoch|ep|iter|iteration|step)s?$"
    r"|^ver(sion)?$|^loss$|^l$|^val$|^train$|^time$|^elapsed$|^memory$|^mem$"
    r"|^rank$|^pid$|^id$|^n$|^i$|^p$|^k$",
    re.I,
)


# ---------------------------------------------------------------------------
# discovery
# ---------------------------------------------------------------------------

def classify(path):
    base = os.path.basename(path).lower()
    ext = os.path.splitext(base)[1]
    low = path.lower()
    # Only the case controls are excluded from evidence: a README is material,
    # and it is usually where the dataset version and the baseline live.
    if base in ("case.json", "case.yaml", "case.yml", "task.md", "instruction.md", "prompt.md"):
        return "control"
    if ext in L.PAPER_SUFFIXES:
        return "paper"
    if ext in L.CONFIG_SUFFIXES:
        return "config"
    if ext in L.TABLE_SUFFIXES:
        return "table"
    if ext in (".log", ".out", ".err") or any(h in base for h in L.LOG_HINTS) and ext in (".txt", ""):
        return "log"
    if ext in L.CODE_SUFFIXES:
        return "code"
    if any(h in base for h in L.DATA_HINTS):
        return "dataset_doc"
    if ext in (".md", ".rst", ".txt", ".tex", ".docx"):
        return "doc"
    return "other"


def discover(input_dir, work_dir):
    found = []
    work_abs = os.path.abspath(work_dir)
    for root, dirs, files in os.walk(input_dir):
        dirs[:] = [d for d in dirs if d not in L.SKIP_DIRS]
        for name in sorted(files):
            p = os.path.join(root, name)
            if os.path.abspath(p).startswith(work_abs + os.sep):
                continue
            try:
                st = os.stat(p)
            except OSError:
                continue
            found.append({
                "path": p,
                "relpath": os.path.relpath(p, input_dir).replace(os.sep, "/"),
                "bytes": st.st_size,
                "class": classify(p),
            })
    return found


def pick_case_file(input_dir):
    for name in ("case.json", "case.yaml", "case.yml"):
        p = os.path.join(input_dir, name)
        if os.path.isfile(p):
            return p
    return None


def pick_task_text(input_dir):
    for name in ("task.md", "instruction.md", "TASK.md", "prompt.md"):
        p = os.path.join(input_dir, name)
        if os.path.isfile(p):
            return p, L.read_text(p) or ""
    return None, ""


def read_case(path, task_text):
    """Merge case.json/yaml with what task.md says; case metadata wins on conflicts."""
    case = {}
    if path:
        raw_txt = L.read_text(path)
        if raw_txt is not None:
            obj, _parser = L.load_structured(path, raw_txt)
            if isinstance(obj, dict):
                case = obj
    out = {
        "case_file": path,
        "case_id": None,
        "output_contract": None,
        "deliverable_language": None,
        "audience": None,
        "discipline": None,
        "extra": {},
    }
    lang_explicit = None
    if isinstance(case, dict):
        for k in ("case_id", "id", "caseId", "task_id"):
            if isinstance(case.get(k), str) and case[k].strip():
                out["case_id"] = case[k].strip()
                break
        contract = case.get("output_contract") or case.get("outputContract") or case.get("contract")
        parsed_contract = L.parse_output_contract(contract)
        if parsed_contract:
            out["output_contract"] = parsed_contract
        for k in ("deliverable_language", "language", "target_language", "target_lang"):
            norm_lang = L.normalize_language(case.get(k))
            if norm_lang and not lang_explicit:
                lang_explicit = norm_lang
        if isinstance(case.get("audience"), str) and case["audience"].strip():
            out["audience"] = case["audience"].strip()
        if isinstance(case.get("discipline"), str) and case["discipline"].strip():
            out["discipline"] = case["discipline"].strip()
        for k in ("deliverable_language", "language", "target_language", "target_lang",
                  "audience", "discipline", "section", "word_limit", "must_include", "reported_run_logs"):
            if k in case:
                out["extra"][k] = case[k]
    fallback_text = task_text or ""
    if not fallback_text.strip() and isinstance(case, dict):
        fallback_text = " ".join(
            str(case.get(k)) for k in ("task", "prompt", "instruction", "description")
            if isinstance(case.get(k), str)
        )
    if not out["case_id"]:
        heading = re.match(
            r"^(?:#{1,6}[ \t]+)?(?:案例(?:编号|号)?|case(?:[ \t]+(?:id|number))?)"
            r"(?:[ \t]*[:：][ \t]*|[ \t]+)"
            r"([A-Za-z0-9][A-Za-z0-9_-]*)(?=[ \t]*(?:[。.!！](?![A-Za-z0-9])|\r?\n|$))",
            fallback_text.lstrip("\ufeff \t\r\n"), re.I,
        )
        if heading and any(char.isdigit() or char in "_-" for char in heading[1]):
            out["case_id"] = heading[1]
    if lang_explicit:
        out["deliverable_language"] = lang_explicit
    else:
        zh = len(re.findall(r"[\u4e00-\u9fff]", fallback_text))
        en = len(re.findall(r"\b[a-zA-Z]{3,}\b", fallback_text))
        out["deliverable_language"] = "zh" if zh > en * 0.6 else ("en" if en else "unknown")
    out["output_contract_source"] = "case.json" if out["output_contract"] else "default"
    if not out["output_contract"]:
        out["output_contract"] = dict(DEFAULT_CONTRACT)
    if not out["discipline"] and re.search(
        r"数值(?:模拟|仿真|求解|方法)|计算流体力学|\b(?:numerical simulation|computational fluid dynamics|OpenFOAM)\b",
        fallback_text + " " + (out["audience"] or ""), re.I,
    ):
        out["discipline"] = "numerical simulation"
    elif not out["discipline"]:
        has_exp = re.search(
            r"催化剂|制备|合成|煅烧|表征|试剂|溶液|固定床|反应釜|湿实验|"
            r"\b(?:wet[- ]?lab|reagent|synthesis|calcination|characterization|XRD|SEM|TEM)\b",
            fallback_text, re.I,
        )
        has_ml = re.search(
            r"神经网络|机器学习|深度学习|\b(?:neural\s+network|machine\s+learning|deep\s+learning|epoch|batch[-_ ]?size)\b",
            fallback_text, re.I,
        )
        if has_exp and not has_ml:
            out["discipline"] = "experimental"
    return out, case


# ---------------------------------------------------------------------------
# extraction
# ---------------------------------------------------------------------------

def add_config_rows(ledger, path, text, roots):
    obj, parser = L.load_structured(path, text)
    rel = L.norm_path_for_report(path, roots)
    if obj is None:
        return add_raw_line_rows(ledger, path, text, roots, kind="config_value", method="raw_line")
    leaves = L.flatten(obj)
    param_like = []
    plain = []
    for dotted, value, parts in leaves:
        canon, unit = L.canonical_param(dotted)
        row = (dotted, value, parts, canon, unit)
        (param_like if canon else plain).append(row)
    budget = 260
    for dotted, value, parts, canon, unit in (param_like + plain)[:budget]:
        ledger.add(
            kind="config_value",
            name=dotted,
            value=value,
            unit=unit or "",
            applies_to=os.path.splitext(os.path.basename(path))[0],
            source_file=rel,
            source_locator=rel + L.json_pointer(parts),
            method=parser,
            confidence="high" if canon else "medium",
        )


def _locator(rel, lineno, page_num=None, prefix=None):
    if page_num is not None:
        return "%s#page=%d:L%d" % (rel, page_num, lineno)
    if prefix:
        return "%s#%s%d" % (rel, prefix, lineno)
    return "%s:%d" % (rel, lineno)


_AMBIGUOUS_RAW_NOUNS = {"volume", "vol", "mass", "weight", "time", "current", "pressure"}


def add_raw_line_rows(ledger, path, text, roots, kind="raw_line", method="raw_line", page_num=None, prefix=None):
    rel = L.norm_path_for_report(path, roots)
    idx = L.LineIndex(text)
    hits = 0
    for k, v, k_start, v_end in _kv_iter(text):
        between = text[k_start + len(k):v_end - len(v)]
        if k.lower() in _AMBIGUOUS_RAW_NOUNS and not any(ch in between for ch in ("=", ":", "：")):
            continue
        if re.match(r"\s*[/∶:]\s*\d", text[v_end:]):
            continue
        canon, unit = L.canonical_param(k)
        if not canon:
            continue
        lineno = idx.line_of(k_start)
        ledger.add(
            kind=kind,
            name=k,
            value=v,
            unit=unit or "",
            applies_to=os.path.splitext(os.path.basename(path))[0],
            source_file=rel,
            source_locator=_locator(rel, lineno, page_num=page_num, prefix=prefix),
            method=method,
            confidence="medium",
        )
        hits += 1
        if hits >= 120:
            break
    return hits


ARG_START_RE = re.compile(
    r"""add_argument\(\s*['"]{1,2}(?:-{1,2})?(?P<name>[A-Za-z0-9_\-]+)['"]{1,2}"""
)
DEFAULT_KW_RE = re.compile(r"default\s*=\s*(?P<v>[^,)\n]+)")
ASSIGN_RE = re.compile(
    r"^\s*(?P<k>[A-Za-z_][A-Za-z0-9_]{1,48})\s*(?::[^=\n]+)?=\s*(?P<v>[-+]?\d[\w.+\-]*)\s*(?:#.*)?$",
    re.M,
)
SEED_CALL_RE = re.compile(
    r"(?:manual_seed|np\.random\.seed|random\.seed|seed_everything|set_seed|pl\.seed_everything)"
    r"\(\s*(?P<v>\d+)\s*\)"
)
FUNC_DEFAULT_RE = re.compile(
    r"\b(?:def|function)\s+\w+\s*\((?P<args>[^)]{0,600})\)"
)
REQ_RE = re.compile(r"^\s*([A-Za-z][A-Za-z0-9_.\-]{1,40})\s*(?:==|>=|<=|~=|=)\s*([0-9][0-9A-Za-z.\-*]*)")


def _iter_arg_defaults(text):
    """Yield (name, rest, name_offset) from add_argument(...) using balanced parens."""
    for m in ARG_START_RE.finditer(text):
        depth = 1
        i = m.end()
        in_sq = False
        in_dq = False
        escaped = False
        n = len(text)
        while i < n and depth > 0:
            ch = text[i]
            if escaped:
                escaped = False
            elif (in_sq or in_dq) and ch == "\\":
                escaped = True
            elif ch == "'" and not in_dq:
                in_sq = not in_sq
            elif ch == '"' and not in_sq:
                in_dq = not in_dq
            elif not in_sq and not in_dq:
                if ch == "(":
                    depth += 1
                elif ch == ")":
                    depth -= 1
                    if depth == 0:
                        break
            i += 1
        yield m.group("name"), text[m.end():i], m.start("name")


def add_code_rows(ledger, path, text, roots):
    rel = L.norm_path_for_report(path, roots)
    idx = L.LineIndex(text)
    emitted = 0

    for name, rest, name_off in _iter_arg_defaults(text):
        d = DEFAULT_KW_RE.search(rest or "")
        if not d:
            continue
        canon, unit = L.canonical_param(name)
        if not canon:
            continue
        ledger.add(
            kind="code_default", name=name, value=d.group("v").strip(),
            unit=unit or "", applies_to=os.path.basename(path),
            source_file=rel, source_locator="%s:%d" % (rel, idx.line_of(name_off)),
            method="argparse_default", confidence="high",
        )
        emitted += 1

    for m in SEED_CALL_RE.finditer(text):
        ledger.add(
            kind="code_default", name="seed", value=m.group("v"), unit="",
            applies_to=os.path.basename(path), source_file=rel,
            source_locator="%s:%d" % (rel, idx.line_of(m.start())),
            method="seed_call", confidence="high",
        )
        emitted += 1

    for m in ASSIGN_RE.finditer(text):
        canon, unit = L.canonical_param(m.group("k"))
        if not canon:
            continue
        ledger.add(
            kind="code_default", name=m.group("k"), value=m.group("v").rstrip("+,."),
            unit=unit or "", applies_to=os.path.basename(path),
            source_file=rel, source_locator="%s:%d" % (rel, idx.line_of(m.start("k"))),
            method="module_constant", confidence="high",
        )
        emitted += 1
        if emitted > 120:
            break

    for m in FUNC_DEFAULT_RE.finditer(text):
        for piece in re.split(r",(?![^\[\]()]*[\]\)])", m.group("args")):
            if "=" not in piece:
                continue
            k, _, v = piece.partition("=")
            canon, unit = L.canonical_param(k.strip())
            if not canon:
                continue
            ledger.add(
                kind="code_default", name=k.strip(), value=v.strip(),
                unit=unit or "", applies_to=os.path.basename(path),
                source_file=rel, source_locator="%s:%d" % (rel, idx.line_of(m.start())),
                method="signature_default", confidence="medium",
            )
            emitted += 1

    # the command that actually runs the code: the strongest reproducibility fact
    for m in RUN_CMD_RE.finditer(text):
        cmd = m.group(1).strip()
        if not re.search(r"\.(py|sh|R|jl)\b|train|eval|run|--", cmd):
            continue
        ledger.add(
            kind="code_fact", name="run_command", value=L.snippet(cmd, 200),
            applies_to=os.path.basename(path), source_file=rel,
            source_locator="%s:%d" % (rel, idx.line_of(m.start())),
            method="run_command", confidence="high",
        )
    return emitted


def add_log_rows(ledger, path, text, roots):
    rel = L.norm_path_for_report(path, roots)
    idx = L.LineIndex(text)
    emitted = 0
    lines = text.splitlines()
    scanned_through = 0
    # config dumps usually sit in the first lines; scan early lines with a looser rule
    for n, line in enumerate(lines[:400], start=1):
        if len(line) > 4000:
            continue
        for k, raw_v, _ks, end in _kv_iter(line):
            if LOG_KEY_EXCLUDE.match(k):
                continue
            canon, unit = L.canonical_param(k)
            if not canon:
                continue
            # "torch 2.1.2" -> keep the whole dotted version, not "2.1"
            while re.match(r"\.\d", line[end:end + 2]):
                ext = re.match(r"\.\d+", line[end:])
                raw_v += ext.group(0)
                end += ext.end()
            override = _match_override(line, end)
            ledger.add(
                kind="log_value", name=k, value=raw_v,
                unit=unit or "", applies_to=os.path.basename(path),
                source_file=rel, source_locator="%s:%d" % (rel, n),
                method="log_kv", confidence="high",
                overrides_config_value=override,
            )
            emitted += 1
            if emitted > 200:
                break
        for m in KV_SYM_RE.finditer(line):
            k = m.group("k")
            v = m.group("v")
            if L.norm_number(v) is not None:
                continue
            canon, unit = L.canonical_param(k)
            if not canon:
                continue
            ledger.add(
                kind="log_value", name=k, value=v,
                unit=unit or "", applies_to=os.path.basename(path),
                source_file=rel, source_locator="%s:%d" % (rel, n),
                method="log_kv", confidence="high",
            )
            emitted += 1
        for m in HARDWARE_RE.finditer(line):
            ledger.add(
                kind="log_value", name="gpu_model", value=m.group(0).strip(),
                applies_to=os.path.basename(path), source_file=rel,
                source_locator="%s:%d" % (rel, n), method="hardware_line",
                confidence="high",
            )
            emitted += 1
            mem = GPUMEM_RE.search(line)
            if mem:
                ledger.add(
                    kind="log_value", name="gpu_memory", value=mem.group(1), unit="GB",
                    applies_to=os.path.basename(path), source_file=rel,
                    source_locator="%s:%d" % (rel, n), method="hardware_line",
                    confidence="high",
                )
                emitted += 1
        cnt = GPUCOUNT_RE.search(line)
        if cnt:
            ledger.add(
                kind="log_value", name="num_gpus", value=cnt.group(1), unit="GPUs",
                applies_to=os.path.basename(path), source_file=rel,
                source_locator="%s:%d" % (rel, n), method="hardware_line",
                confidence="high",
            )
            emitted += 1
        for name, rx, gi in VERSION_RES:
            for m in re.finditer(rx, line, re.I):
                ledger.add(
                    kind="log_value", name=name, value=m.group(gi),
                    applies_to=os.path.basename(path),
                    source_file=rel, source_locator="%s:%d" % (rel, n),
                    method="version_line", confidence="high",
                )
                emitted += 1
        scanned_through = n
        if emitted > 220:
            break

    # Overrides are often logged after a run's per-step output.
    for n, line in enumerate(lines, start=1):
        if n <= scanned_through and len(line) <= 4000:
            continue
        low_line = line.lower()
        if "overrid" not in low_line and "覆盖" not in line:
            continue
        for k, raw_v, _ks, end in _kv_iter(line):
            canon, unit = L.canonical_param(k)
            override = _match_override(line, end)
            if canon and override is not None:
                ledger.add(
                    kind="log_value", name=k, value=raw_v, unit=unit or "",
                    applies_to=os.path.basename(path), source_file=rel, source_locator="%s:%d" % (rel, n),
                    method="log_kv", overrides_config_value=override,
                )
                emitted += 1

    seen_epoch_totals = set()
    for m in EPOCH_RE.finditer(text):
        total = m.group(2)
        if total in seen_epoch_totals:
            continue  # "Epoch 3/120" repeated every line is one fact, not 120 facts
        seen_epoch_totals.add(total)
        ledger.add(
            kind="log_value", name="epochs_completed", value=total,
            unit="epochs", applies_to=os.path.basename(path), source_file=rel,
            source_locator="%s:%d" % (rel, idx.line_of(m.start())),
            method="epoch_line", confidence="medium",
        )
    for m in DUR_RE.finditer(text):
        ledger.add(
            kind="log_value", name="wall_time", value=m.group(1),
            applies_to=os.path.basename(path), source_file=rel,
            source_locator="%s:%d" % (rel, idx.line_of(m.start())),
            method="duration_line", confidence="medium",
        )
    stamps = TS_RE.findall(text)
    if stamps:
        first = TS_RE.search(text)
        ledger.add(
            kind="log_value", name="run_started_at", value=first.group(1),
            applies_to=os.path.basename(path), source_file=rel,
            source_locator="%s:%d" % (rel, idx.line_of(first.start())),
            method="timestamp_line", confidence="medium",
        )
    for m in SPLIT_COUNT_RE.finditer(text):
        for label, gi in (("train_count", 1), ("val_count", 2), ("test_count", 3)):
            ledger.add(
                kind="log_value", name=label, value=m.group(gi), unit="samples",
                applies_to=os.path.basename(path), source_file=rel,
                source_locator="%s:%d" % (rel, idx.line_of(m.start())),
                method="split_count_line", confidence="high",
            )
    seen_repeats = set()
    for m in REPEATS_RE.finditer(text):
        v = next((g for g in m.groups() if g), None)
        if not v or v in seen_repeats:
            continue
        seen_repeats.add(v)
        ledger.add(
            kind="log_value", name="repeats", value=v, unit="runs",
            applies_to=os.path.basename(path), source_file=rel,
            source_locator="%s:%d" % (rel, idx.line_of(m.start())),
            method="repeats_line", confidence="medium",
        )
    return emitted


DATASET_TAG_RE = re.compile(r"\bv?\d+\.\d+(?:\.\d+)*\b")


_REF_HEADING_RE = re.compile(r"^(?:#{1,6}\s+)?(?:References|Bibliography|参考文献)\s*$", re.I)
_REF_ENTRY_RE = re.compile(r"^\s*\[\d+\]\s+[A-Za-z\u4e00-\u9fff]")


def _body_without_references(text):
    """Blank out bibliography sections and numbered reference lines while keeping line numbers."""
    lines = text.splitlines()
    n = len(lines)
    cut_at = None
    for i, ln in enumerate(lines):
        if i >= n * 0.25 and _REF_HEADING_RE.match(ln.strip()):
            cut_at = i
            break
    out = []
    for i, ln in enumerate(lines):
        if cut_at is not None and i >= cut_at:
            out.append("")
        elif _REF_ENTRY_RE.match(ln):
            out.append("")
        else:
            out.append(ln)
    return "\n".join(out) + ("\n" if text.endswith("\n") else "")


def add_dataset_rows(ledger, path, text, roots, page_num=None, prefix=None):
    rel = L.norm_path_for_report(path, roots)
    idx = L.LineIndex(text)
    emitted = 0
    for m in SPLIT_RE.finditer(text):
        ledger.add(
            kind="dataset_fact", name="split_ratio", value=m.group(1).strip(),
            unit="ratio", applies_to=os.path.basename(path), source_file=rel,
            source_locator=_locator(rel, idx.line_of(m.start()), page_num=page_num, prefix=prefix),
            method="split_line", confidence="medium",
        )
        emitted += 1
    for m in COUNT_RE.finditer(text):
        val = next((g for g in m.groups() if g), None)
        if not val:
            continue
        ledger.add(
            kind="dataset_fact", name="num_samples", value=val,
            unit="samples", applies_to=os.path.basename(path), source_file=rel,
            source_locator=_locator(rel, idx.line_of(m.start()), page_num=page_num, prefix=prefix),
            method="count_line", confidence="medium",
        )
        emitted += 1
    for m in REPEATS_RE.finditer(text):
        val = next((g for g in m.groups() if g), None)
        if not val:
            continue
        ledger.add(
            kind="dataset_fact", name="repeats", value=val, unit="runs",
            applies_to=os.path.basename(path), source_file=rel,
            source_locator=_locator(rel, idx.line_of(m.start()), page_num=page_num, prefix=prefix),
            method="repeats_line", confidence="high",
        )
        emitted += 1
    for n, line in enumerate(text.splitlines(), start=1):
        low = line.lower()
        if BASELINE_RE.search(line) and len(line) < 400:
            bm = BASELINE_VERSION_RE.search(line)
            if bm:
                bver = next((g for g in bm.groups() if g), None)
                if bver:
                    ledger.add(
                        kind="dataset_fact", name="baseline_version", value=bver,
                        applies_to=os.path.basename(path), source_file=rel,
                        source_locator=_locator(rel, n, page_num=page_num, prefix=prefix),
                        method="baseline_line", confidence="high",
                    )
                    emitted += 1
            ledger.add(
                kind="dataset_fact", name="baseline_statement", value=L.snippet(line, 240),
                applies_to=os.path.basename(path), source_file=rel,
                source_locator=_locator(rel, n, page_num=page_num, prefix=prefix),
                method="baseline_line", confidence="medium",
            )
            emitted += 1
        if any(k in low for k in ("dataset", "data set", "corpus", "数据集")) and len(line) < 300:
            if re.search(r"(?:\b(?:v?\d+\.\d+|version|release|20\d\d[-_]\d\d)\b|版本)", low):
                # Store the tag, not the sentence it sat in: a table cell holding
                # a whole line with backticks in it is unreadable and unsortable.
                tag = DATASET_TAG_RE.search(line)
                ledger.add(
                    kind="dataset_fact", name="dataset_version",
                    value=(tag.group(0) if tag else L.snippet(line, 120)),
                    applies_to=os.path.basename(path),
                    source_file=rel, source_locator=_locator(rel, n, page_num=page_num, prefix=prefix),
                    method="version_line", confidence="medium",
                    note="" if tag else "no tag token on the line; the snippet is the surrounding text",
                )
                emitted += 1
        if emitted > 120:
            break
    return emitted


STMT_RE = re.compile(
    r"(?:[^.\n]|\.(?=\d))*"
    r"(?:\bwe\s+(?:use|used|set|train|trained|adopt|adopted|apply|applied|split|run|ran|evaluate|evaluated|measure|measured)\b"
    r"|\b(?:was|were)\s+(?:trained|evaluated|set|heated|calcined|stirred|measured|split|run)\b"
    r"|采用|设置|使用|训练|划分|我们|称取|溶解|配制|搅拌|煅烧|表征|测定|评价|检验)"
    r"(?:[^.\n]|\.(?=\d))*\d(?:[^.\n]|\.(?=\d))*(?:\.(?!\d)|\n|$)",
    re.I,
)

MEASUREMENT_SPECS = [
    ("temperature", re.compile(r"(?<![A-Za-z0-9_.])(-?\d+(?:\.\d+)?)\s*(°C|℃)"), 1, 2),
    ("temperature", re.compile(r"(?<![A-Za-z0-9_.])(\d+(?:\.\d+)?)\s+(K)(?![A-Za-z0-9_])"), 1, 2),
    ("pressure", re.compile(r"(?<![A-Za-z0-9_.])(\d+(?:\.\d+)?)\s*(MPa|kPa|GPa|\bbar\b|\batm\b)"), 1, 2),
    ("concentration", re.compile(r"(?<![A-Za-z0-9_.])(\d+(?:\.\d+)?)\s*(mol/L|mmol/L|mg/mL|μg/mL|ug/mL|wt%|vol%)"), 1, 2),
    ("concentration", re.compile(r"(?<![A-Za-z0-9_.])(\d+(?:\.\d+)?)\s+(M)(?![A-Za-z0-9_/])"), 1, 2),
    ("heating_rate", re.compile(r"(?<![A-Za-z0-9_.])(\d+(?:\.\d+)?)\s*(°C/min|℃/min|K/min)"), 1, 2),
    ("flow_rate", re.compile(r"(?<![A-Za-z0-9_.])(\d+(?:\.\d+)?)\s*(h\^-1|h⁻¹|mL/min|rpm)"), 1, 2),
    ("voltage", re.compile(r"(?<![A-Za-z0-9_.])(\d+(?:\.\d+)?)\s*(kV)\b"), 1, 2),
    ("current", re.compile(r"(?<![A-Za-z0-9_.])(\d+(?:\.\d+)?)\s*(mA)\b"), 1, 2),
    ("mass", re.compile(r"(?<![A-Za-z0-9_.])(\d+(?:\.\d+)?)\s*(mg|kg|g)(?![A-Za-z0-9_/])"), 1, 2),
    ("volume", re.compile(r"(?<![A-Za-z0-9_.])(\d+(?:\.\d+)?)\s*(mL|μL|uL|(?<=\s)L)(?![A-Za-z0-9_/])"), 1, 2),
    ("duration", re.compile(r"(?<![A-Za-z0-9_.])(\d+(?:\.\d+)?)\s*(h|hr|hrs|hours?|min|mins|minutes?|ms)(?![A-Za-z0-9\^/])"), 1, 2),
    ("ph", re.compile(r"\bpH\s*[=:：]?\s*(\d+(?:\.\d+)?)(?![A-Za-z0-9_])"), 1, "1"),
    ("significance_level", re.compile(r"(?:\bp[- ]?value\s*[=:：]\s*|(?<![A-Za-z0-9_])p\s*[<≤]\s*)(0\.\d+|\d+(?:\.\d+)?e-\d+)(?![A-Za-z0-9_])", re.I), 1, "1"),
    ("dropout", re.compile(r"\bdropout(?:\s+(?:rate|probability|with\s+p\s*=|of))?\s*[=:：]?\s*(0\.\d+)(?![A-Za-z0-9_])", re.I), 1, "1"),
    ("purity", re.compile(r"(?:纯度|分析纯|purity)[^0-9\n<>≥≤]{0,12}((?:>=|<=|[≥≤<>])?\s*\d+(?:\.\d+)?%)", re.I), 1, "%"),
    ("epochs", re.compile(r"(?<![A-Za-z0-9_.])(\d[\d,]*)\s*(?:epochs?|训练轮)\b", re.I), 1, "epochs"),
    ("steps", re.compile(r"(?<![A-Za-z0-9_.])(\d[\d,]*)\s*(?:steps?|iterations?|iters?)\b", re.I), 1, "steps"),
]


def add_measurement_rows(ledger, path, text, roots, kind="paper_statement", method="measurement_re", page_num=None, prefix=None):
    rel = L.norm_path_for_report(path, roots)
    idx = L.LineIndex(text)
    emitted = 0
    for name, rx, vg, ug in MEASUREMENT_SPECS:
        for m in rx.finditer(text):
            val = m.group(vg)
            unit = m.group(ug) if isinstance(ug, int) else ug
            lineno = idx.line_of(m.start())
            ledger.add(
                kind=kind, name=name, value=val, unit=unit,
                applies_to=os.path.basename(path), source_file=rel,
                source_locator=_locator(rel, lineno, page_num=page_num, prefix=prefix),
                method=method, confidence="medium",
            )
            emitted += 1
            if emitted >= 120:
                return emitted
    for m in HARDWARE_RE.finditer(text):
        lineno = idx.line_of(m.start())
        ledger.add(
            kind=kind, name="gpu_model", value=m.group(0).strip(),
            applies_to=os.path.basename(path), source_file=rel,
            source_locator=_locator(rel, lineno, page_num=page_num, prefix=prefix),
            method="hardware_line", confidence="high",
        )
        emitted += 1
    for m in INSTRUMENT_RE.finditer(text):
        lineno = idx.line_of(m.start())
        ledger.add(
            kind=kind, name="instrument", value=m.group(0).strip(),
            applies_to=os.path.basename(path), source_file=rel,
            source_locator=_locator(rel, lineno, page_num=page_num, prefix=prefix),
            method="instrument_line", confidence="high",
        )
        emitted += 1
    return emitted


def add_prose_rows(ledger, path, text, roots, kind="paper_statement", page_num=None, prefix=None):
    rel = L.norm_path_for_report(path, roots)
    idx = L.LineIndex(text)
    emitted = 0
    for m in STMT_RE.finditer(text):
        s = L.snippet(m.group(0), 260)
        if len(s) < 20:
            continue
        ledger.add(
            kind=kind, name="prose_claim", value=s,
            applies_to=os.path.basename(path), source_file=rel,
            source_locator=_locator(rel, idx.line_of(m.start()), page_num=page_num, prefix=prefix),
            method="prose_sentence", confidence="low",
            note="prose sentence; confirms wording, not a machine-checked value",
        )
        emitted += 1
        if emitted >= 60:
            break
    return emitted


PARAM_COL_RE = re.compile(r"^(?:parameter|param|name|setting|key|item|metric|参数|参数名|名称|条件|指标)$", re.I)
VAL_COL_RE = re.compile(r"^(?:value|val|数值|取值|值)$", re.I)
UNIT_COL_RE = re.compile(r"^(?:unit|units|单位)$", re.I)
NOTE_COL_RE = re.compile(r"^(?:note|notes|desc|description|comment|说明|备注)$", re.I)


def _emit_grid_rows(ledger, rel, base_name, grid, locator_fn, max_rows=50, max_cells=200):
    if not grid:
        return 0
    header = [str(c).strip() for c in grid[0]]
    emitted = 0
    for col in header[:20]:
        if not col:
            continue
        ledger.add(
            kind="table_fact", name="column", value=col,
            applies_to=base_name, source_file=rel,
            source_locator=locator_fn(1), method="csv_header", confidence="medium",
        )
        emitted += 1
    p_col = next((i for i, h in enumerate(header) if PARAM_COL_RE.match(h)), None)
    v_col = next((i for i, h in enumerate(header) if VAL_COL_RE.match(h) and i != p_col), None)
    if p_col is not None and v_col is not None:
        u_col = next((i for i, h in enumerate(header) if UNIT_COL_RE.match(h)), None)
        n_col = next((i for i, h in enumerate(header) if NOTE_COL_RE.match(h)), None)
        for r_idx, row in enumerate(grid[1:1 + max_rows], start=2):
            clean_row = [str(c).strip() for c in row]
            if not any(clean_row):
                continue
            p_name = clean_row[p_col] if p_col < len(clean_row) else ""
            p_val = clean_row[v_col] if v_col < len(clean_row) else ""
            if not p_name or not p_val:
                continue
            p_unit = clean_row[u_col] if (u_col is not None and u_col < len(clean_row)) else ""
            p_note = clean_row[n_col] if (n_col is not None and n_col < len(clean_row)) else ""
            _canon, canon_unit = L.canonical_param(p_name)
            ledger.add(
                kind="table_fact", name=p_name, value=p_val,
                unit=p_unit or canon_unit or "",
                applies_to=base_name, source_file=rel,
                source_locator=locator_fn(r_idx), method="csv_param_row",
                confidence="high", note=p_note,
            )
            emitted += 1
        return emitted

    cells_emitted = 0
    for r_idx, row in enumerate(grid[1:1 + max_rows], start=2):
        clean_row = [str(c).strip() for c in row]
        if not any(clean_row):
            continue
        if r_idx <= 6:
            ledger.add(
                kind="table_fact", name="row", value=L.snippet(", ".join(clean_row), 200),
                applies_to=base_name, source_file=rel,
                source_locator=locator_fn(r_idx), method="csv_row", confidence="medium",
            )
            emitted += 1
        for c_idx, cell in enumerate(clean_row):
            if not cell or cells_emitted >= max_cells:
                continue
            col_name = header[c_idx] if c_idx < len(header) and header[c_idx] else ("col_%d" % (c_idx + 1))
            canon, unit = L.canonical_param(col_name)
            is_num = L.norm_number(cell) is not None
            if not (canon or is_num):
                continue
            ledger.add(
                kind="table_fact", name=col_name, value=cell, unit=unit or "",
                applies_to=base_name, source_file=rel,
                source_locator=locator_fn(r_idx), method="csv_cell",
                confidence="high" if (canon or is_num) else "medium",
            )
            emitted += 1
            cells_emitted += 1
    return emitted


def add_table_rows(ledger, path, text, roots):
    rel = L.norm_path_for_report(path, roots)
    lines = [ln for ln in text.splitlines() if ln.strip()]
    if not lines:
        return 0
    first = lines[0]
    if path.lower().endswith(".tsv") or first.count("\t") > first.count(","):
        delim = "\t"
    elif first.count(";") > first.count(","):
        delim = ";"
    else:
        delim = ","
    reader = csv.reader(io.StringIO("\n".join(lines)), delimiter=delim)
    grid = list(reader)
    return _emit_grid_rows(ledger, rel, os.path.basename(path), grid, lambda r: "%s:%d" % (rel, r))


def _safe_extract_path(work_dir, rel):
    import hashlib
    safe = hashlib.sha256(rel.replace("\\", "/").encode()).hexdigest()[:24]
    return os.path.join(work_dir, "extracted", safe + ".txt")


def _extract_pdf_pages(path):
    """Return (pages, tool) where pages is [(1-based page_num, text), ...]."""
    try:
        import fitz  # PyMuPDF
        doc = fitz.open(path)
        pages = [(i + 1, page.get_text() or "") for i, page in enumerate(doc)]
        return pages, "pymupdf"
    except Exception:
        pass
    try:
        from pypdf import PdfReader  # type: ignore
        reader = PdfReader(path)
        pages = [(i + 1, p.extract_text() or "") for i, p in enumerate(reader.pages)]
        return pages, "pypdf"
    except Exception:
        pass
    pdftotext = shutil.which("pdftotext")
    if pdftotext:
        try:
            proc = subprocess.run(
                [pdftotext, "-layout", path, "-"],
                capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120,
            )
            if proc.returncode == 0 and proc.stdout.strip():
                raw_pages = proc.stdout.split("\x0c")
                if raw_pages and not raw_pages[-1].strip():
                    raw_pages = raw_pages[:-1]
                return [(i + 1, p) for i, p in enumerate(raw_pages)], "pdftotext"
        except Exception:
            pass
    try:
        import pdfminer.high_level as hl  # type: ignore
        raw = hl.extract_text(path) or ""
        raw_pages = raw.split("\x0c")
        if raw_pages and not raw_pages[-1].strip():
            raw_pages = raw_pages[:-1]
        return [(i + 1, p) for i, p in enumerate(raw_pages)], "pdfminer"
    except Exception:
        return [], None


def add_pdf_rows(ledger, path, roots, gaps, work_dir=None, schedules=None):
    """Best-effort PDF text with page-preserving locators. No silent success."""
    rel = L.norm_path_for_report(path, roots)
    if work_dir:
        from pdf_sources import pages_for
        try:
            root = next(r for r in roots if os.path.normcase(os.path.realpath(os.path.join(r, rel))) == os.path.normcase(os.path.realpath(path)))
            record = pages_for(root, work_dir, rel)
            pages, tool = [(p["page"], p["text"]) for p in record["pages"]], record["tool"]
        except (OSError, ValueError, StopIteration):
            pages, tool = [], None
    else:
        pages, tool = _extract_pdf_pages(path)
    joined = "\n".join(t for _, t in pages)
    if not pages or len(joined.strip()) < 40:
        gaps.append({
            "id": "pdf_text_not_extracted",
            "what": "no readable text layer for %s" % rel,
            "why": "a scanned PDF, or no PDF text library in this image",
            "resolve_by": "run a PDF text tool (pdftotext / pdf-text-tool) on %s and re-run scan_case.py with --extra-text" % rel,
        })
        return 0
    if work_dir:
        out_txt = "\n\n".join("=== Page %d ===\n%s" % (p, t) for p, t in pages)
        L.write_text(_safe_extract_path(work_dir, rel), out_txt)
    first_row = len(ledger.rows)
    ledger.add(
        kind="paper_statement", name="pdf_text_layer", value="extracted %d chars across %d pages" % (len(joined), len(pages)),
        source_file=rel, source_locator="%s#page=1:L1" % rel, method=tool, confidence="high",
    )
    emitted = 0
    total_lines = sum(len(pt.splitlines()) for _, pt in pages)
    seen_lines = 0
    in_refs = False
    for page_num, page_text in pages:
        p_lines = page_text.splitlines()
        cleaned = []
        for ln in p_lines:
            if not in_refs and seen_lines >= total_lines * 0.25 and _REF_HEADING_RE.match(ln.strip()):
                in_refs = True
            if in_refs or _REF_ENTRY_RE.match(ln):
                cleaned.append("")
            else:
                cleaned.append(ln)
            seen_lines += 1
        body_page = "\n".join(cleaned)
        if schedules is not None:
            schedules.extend(source_schedules(body_page, rel, page_num))
        emitted += add_dataset_rows(ledger, path, body_page, roots, page_num=page_num)
        emitted += add_raw_line_rows(ledger, path, body_page, roots, kind="paper_statement", method=tool, page_num=page_num)
        emitted += add_measurement_rows(ledger, path, body_page, roots, kind="paper_statement", page_num=page_num)
        emitted += add_prose_rows(ledger, path, body_page, roots, page_num=page_num)
    digest = L.sha256_file(path)
    for row in ledger.rows[first_row:]:
        row["source_sha256"] = digest
    return emitted


def add_docx_rows(ledger, path, roots, gaps, work_dir=None):
    """Read paragraphs and tables from a .docx archive using stdlib zipfile + XML."""
    rel = L.norm_path_for_report(path, roots)
    try:
        with zipfile.ZipFile(path) as zf:
            xml_bytes = zf.read("word/document.xml")
        root = ET.fromstring(xml_bytes)
    except Exception:
        gaps.append({
            "id": "unreadable_%s" % rel.replace("/", "_"),
            "what": "could not read %s as docx" % rel,
            "why": "corrupt or encrypted .docx archive",
            "resolve_by": "export %s to markdown or plain text and re-run scan_case.py" % rel,
        })
        return 0

    def local(tag):
        return tag.rsplit("}", 1)[-1]

    blocks = []
    for elem in root.iter():
        lt = local(elem.tag)
        if lt == "p":
            txt = "".join(t.text or "" for t in elem.iter() if local(t.tag) == "t").strip()
            if txt:
                blocks.append(txt)
        elif lt == "tr":
            cells = []
            for tc in elem:
                if local(tc.tag) == "tc":
                    cells.append("".join(t.text or "" for t in tc.iter() if local(t.tag) == "t").strip())
            if any(cells):
                blocks.append(" | ".join(cells))
    joined = "\n".join(blocks)
    if len(joined.strip()) < 10:
        gaps.append({
            "id": "unreadable_%s" % rel.replace("/", "_"),
            "what": "no readable text in %s" % rel,
            "why": "empty document or image-only .docx",
            "resolve_by": "provide text/markdown content for %s" % rel,
        })
        return 0
    if work_dir:
        L.write_text(_safe_extract_path(work_dir, rel), joined)
    emitted = 0
    emitted += add_dataset_rows(ledger, path, joined, roots, prefix="p")
    emitted += add_raw_line_rows(ledger, path, joined, roots, kind="paper_statement", method="docx_xml", prefix="p")
    emitted += add_measurement_rows(ledger, path, joined, roots, kind="paper_statement", prefix="p")
    emitted += add_prose_rows(ledger, path, joined, roots, prefix="p")
    return emitted


def _col_index(ref):
    letters = "".join(ch for ch in ref if ch.isalpha()).upper()
    idx = 0
    for ch in letters:
        idx = idx * 26 + (ord(ch) - ord("A") + 1)
    return max(0, idx - 1)


def add_xlsx_rows(ledger, path, roots, gaps, work_dir=None):
    """Read sheets and cell values from a .xlsx archive using stdlib zipfile + XML."""
    rel = L.norm_path_for_report(path, roots)
    try:
        with zipfile.ZipFile(path) as zf:
            shared = []
            if "xl/sharedStrings.xml" in zf.namelist():
                sroot = ET.fromstring(zf.read("xl/sharedStrings.xml"))
                for si in sroot:
                    shared.append("".join(t.text or "" for t in si.iter() if t.tag.endswith("}t") or t.tag == "t"))
            sheets = sorted(n for n in zf.namelist() if re.fullmatch(r"xl/worksheets/sheet\d+\.xml", n))[:5]
            if not sheets:
                raise ValueError("no worksheet XML")
            emitted = 0
            extracted_lines = []
            for s_idx, s_name in enumerate(sheets, start=1):
                wroot = ET.fromstring(zf.read(s_name))
                grid = []
                for row_el in wroot.iter():
                    if not (row_el.tag.endswith("}row") or row_el.tag == "row"):
                        continue
                    row_map = {}
                    for c_el in row_el:
                        if not (c_el.tag.endswith("}c") or c_el.tag == "c"):
                            continue
                        ctype = c_el.attrib.get("t", "")
                        cref = c_el.attrib.get("r", "")
                        c_i = _col_index(cref) if cref else len(row_map)
                        val = ""
                        if ctype == "inlineStr":
                            val = "".join(t.text or "" for t in c_el.iter() if t.tag.endswith("}t") or t.tag == "t")
                        else:
                            v_el = next((ch for ch in c_el if ch.tag.endswith("}v") or ch.tag == "v"), None)
                            if v_el is not None and v_el.text is not None:
                                if ctype == "s":
                                    try:
                                        val = shared[int(v_el.text)]
                                    except Exception:
                                        val = v_el.text
                                else:
                                    val = v_el.text
                        row_map[c_i] = val
                    if row_map:
                        width = max(row_map) + 1
                        grid.append([row_map.get(i, "") for i in range(width)])
                    if len(grid) >= 51:
                        break
                if grid:
                    extracted_lines.append("=== Sheet %d ===" % s_idx)
                    extracted_lines.extend("\t".join(r) for r in grid)
                    emitted += _emit_grid_rows(
                        ledger, rel, os.path.basename(path), grid,
                        lambda r, si=s_idx: "%s#sheet%d:R%d" % (rel, si, r),
                    )
            if work_dir and extracted_lines:
                L.write_text(_safe_extract_path(work_dir, rel), "\n".join(extracted_lines))
            return emitted
    except Exception:
        gaps.append({
            "id": "unreadable_%s" % rel.replace("/", "_"),
            "what": "could not read %s as xlsx" % rel,
            "why": "corrupt, encrypted, or unsupported .xlsx archive",
            "resolve_by": "export %s to CSV/TSV and re-run scan_case.py" % rel,
        })
        return 0


def add_ipynb_rows(ledger, path, text, roots):
    rel = L.norm_path_for_report(path, roots)
    try:
        nb = json.loads(text)
    except ValueError:
        return 0
    emitted = 0
    for cell in nb.get("cells", []):
        if cell.get("cell_type") != "code":
            continue
        src = "".join(cell.get("source", []))
        emitted += add_code_rows(ledger, path, src, roots)
    return emitted


# ---------------------------------------------------------------------------
# coverage prefill and gaps
# ---------------------------------------------------------------------------

def essential_coverage(ledger, simulation=False, experimental=False):
    names = {(r["name"] or "").lower() for r in ledger.rows}
    kinds = {r["kind"] for r in ledger.rows}
    has = lambda *frags: any(any(f in n for f in frags) for n in names)  # noqa: E731
    cov = {}
    cov["steps"] = "partial" if ("code_fact" in kinds or "code_default" in kinds) else "missing"
    cov["setup"] = "partial" if (has("gpu", "hardware", "cuda", "torch", "python") and has("seed")) else (
        "partial" if has("gpu", "hardware", "cuda", "torch", "python") else "missing")
    cov["params"] = "partial" if any(r["kind"] in ("config_value", "log_value", "code_default")
                                     for r in ledger.rows) else "missing"
    cov["datasets"] = "partial" if has("dataset", "split", "num_samples") else "missing"
    cov["baselines"] = "partial" if any("baseline" in r["name"].lower() or BASELINE_RE.search(r["display"] or "")
                                        for r in ledger.rows) else "missing"
    cov["repro"] = "partial" if has("run_command") else "missing"
    cov["limitations"] = "missing"
    if simulation:
        cov["datasets"] = "partial" if has("initial", "internalfield", "boundary", "movingwall",
                                           "mesh", "初始", "边界", "网格") else "missing"
        cov["baselines"] = "partial" if has("validation", "reference", "验证", "对照") else "missing"
    elif experimental:
        cov["steps"] = "partial" if any(r["kind"] in ("paper_statement", "table_fact", "log_value", "code_fact")
                                        for r in ledger.rows) else "missing"
        cov["setup"] = "partial" if has("instrument", "reactor", "voltage", "current", "xrd", "sem", "tem", "bet") else "missing"
        cov["params"] = "partial" if any(r["kind"] in ("config_value", "log_value", "table_fact", "paper_statement")
                                         and L.canonical_param(r["name"])[0] for r in ledger.rows) else "missing"
        cov["datasets"] = "partial" if has("concentration", "purity", "mass", "volume", "ph", "reagent", "sample") else "missing"
        cov["repro"] = "partial" if has("repeats", "temperature", "pressure", "duration") else "missing"
    return cov


GAP_TEMPLATES = {
    "steps": "Check which operations the source files establish and ask for the missing part of the procedure.",
    "setup": "Check the execution environment and the settings that affect this run. Ask for the relevant missing settings.",
    "params": "Check which parameter values and units the reported run used against its config and run record.",
    "datasets": "Check the input data source, preparation and selection. Ask about splits if the study uses them.",
    "baselines": "Check the comparison protocol, metric and evaluation conditions. Ask for the relevant missing details.",
    "repro": "No run command was found in the materials. Ask the author for the exact command, the commit hash, and how to obtain the data.",
    "limitations": "Check the documented or tested range of applicability. Ask for any boundary that materially affects interpretation.",
}


def build_gaps(conflicts, overrides, coverage, extra_gaps, contract):
    gaps = list(extra_gaps)
    simulation = L.is_simulation(contract)
    experimental = L.is_experimental(contract)
    prompts = dict(GAP_TEMPLATES)
    if simulation:
        prompts.update({
            "steps": "Which solver and numerical procedure produced the reported output, and what stopping or convergence criterion was applied?",
            "datasets": "What initial and boundary conditions were imposed? Check the input configuration and the model notes.",
            "baselines": "What reference solution or convergence study was used to validate the simulation, and how was agreement measured?",
            "repro": "Check the solver version, invocation and available input files needed to rerun the simulation.",
        })
    elif experimental:
        prompts.update({
            "steps": "Confirm the preparation, treatment, and testing sequence and any unrecorded intermediate steps.",
            "setup": "Confirm the reactor/instrument models, operating conditions, and calibration settings used.",
            "params": "Confirm the actual measured process parameters, units, and tolerances against the lab records.",
            "datasets": "Confirm reagent sources, purities, sample preparation, and batch/lot provenance.",
            "baselines": "Confirm the control/reference material, comparable test conditions, repeats, and statistical test.",
            "repro": "Confirm instrument calibration, repeat count, and raw characterization data availability.",
        })
    for element, status in coverage.items():
        if status in ("missing", "partial"):
            sev = "blocking" if status == "missing" and element in ("params", "datasets", "repro") else "important"
            gaps.append({
                "id": "coverage_%s_%s" % (element, status),
                "element": element,
                "severity": sev,
                "what": prompts[element],
                "status": status,
            })
    for c in conflicts:
        gaps.append({
            "id": "conflict_%s" % c["parameter"],
            "element": "params",
            "severity": "blocking",
            "what": c["question"],
            "eids": c["eids"],
        })
    reported_logs = (contract.get("extra") or {}).get("reported_run_logs")
    reported_logs = reported_logs if isinstance(reported_logs, list) else []
    for item in overrides:
        log_path = item["runtime_source"].rsplit(":", 1)[0]
        if log_path in reported_logs:
            continue
        gaps.append({
            "id": "reported_run_" + item["runtime_eid"],
            "element": "params",
            "severity": "important",
            "what": ("Does the reported experiment correspond to the run in {runtime_source}? "
                     "That log records {parameter}={runtime_value}, overriding the configured "
                     "value {configured_value}.").format(**item),
            "resolve_by": "Match the reported result or checkpoint to its run log.",
            "eids": [item["runtime_eid"], *item["config_eids"]],
        })
    return gaps


# ---------------------------------------------------------------------------
# report
# ---------------------------------------------------------------------------

def render_report(contract, inventory, ledger, conflicts, overrides, coverage, gaps, input_dir, work_dir,
                  same_file_variants=None, schedules=()):
    zh = contract.get("deliverable_language") == "zh"
    T = (lambda a, b: ("%s / %s" % (a, b)) if zh else b)
    script_dir = os.path.dirname(os.path.abspath(__file__))
    draft_path = os.path.join(work_dir, "draft.md").replace(os.sep, "/")
    ev_path = os.path.join(work_dir, "evidence.json").replace(os.sep, "/")
    audit_cmd = "python3 %s --draft %s --work %s" % (
        os.path.join(script_dir, "audit_draft.py").replace(os.sep, "/"),
        draft_path, work_dir.replace(os.sep, "/"),
    )
    emit_cmd = "python3 %s --input %s --work %s --out /app/output" % (
        os.path.join(script_dir, "emit_outputs.py").replace(os.sep, "/"),
        input_dir.replace(os.sep, "/"), work_dir.replace(os.sep, "/"),
    )
    out = []
    out.append("# Scan report\n")
    out.append(T("**案例**", "**Case**") + ": `%s`" % (contract.get("case_id") or "(no case_id in case.json)"))
    out.append(T("**输入目录**", "**Input directory**") + ": `%s`" % input_dir)
    out.append(T("**交付契约来源**", "**Output contract source**") + ": `%s`" % contract.get("output_contract_source"))
    out.append("")
    out.append("## " + T("材料清单", "Materials"))
    out.append("")
    out.append("| " + T("文件", "File") + " | " + T("类别", "Class") + " | " + T("字节", "Bytes") + " |")
    out.append("|---|---|---|")
    for it in inventory:
        out.append("| `%s` | %s | %d |" % (it["relpath"], it["class"], it["bytes"]))
    out.append("")
    if schedules:
        out.append("## " + T("阈值乘数与条件端点", "Threshold multipliers and condition endpoints"))
        out.append("")
        labels = "乘数 %s，条件变量 %s" if zh else "multiplier %s, driving variable %s"
        for s in schedules[:8]:
            endpoints = labels % (" → ".join(s["multiplier"]), " → ".join(s["driver"]))
            out.append("- `%s` — %s. %s" % (s["locator"], endpoints, s["quote"]))
        out.append("")
    out.append("## " + T("证据台账", "Evidence ledger"))
    out.append("")
    out.append(T("共 %d 条，按类别：" % len(ledger.rows), "%d rows by kind:" % len(ledger.rows)))
    out.append("")
    by_kind = {}
    for r in ledger.rows:
        by_kind[r["kind"]] = by_kind.get(r["kind"], 0) + 1
    out.append("| kind | n |")
    out.append("|---|---|")
    for k, v in sorted(by_kind.items(), key=lambda kv: -kv[1]):
        out.append("| %s | %d |" % (k, v))
    out.append("")
    out.append("### " + T("参数类证据（可直接写进参数表）", "Parameter-like rows (usable in the parameter table)"))
    out.append("")
    out.append("| eid | name | value | unit | source |")
    out.append("|---|---|---|---|---|")
    shown = 0
    for r in ledger.rows:
        if not L.canonical_param(r["name"])[0]:
            continue
        out.append("| %s | `%s` | `%s` | %s | `%s` |" % (
            r["eid"], r["name"], r["display"], r["unit"] or "-", r["source_locator"]))
        shown += 1
        if shown >= 40:
            out.append("| ... | | | | |")
            break
    out.append("")
    out.append("## " + T("冲突", "Conflicts"))
    out.append("")
    if conflicts:
        for c in conflicts:
            out.append("- **%s** — %s" % (c["parameter"], c["question"]))
    else:
        out.append(T("未发现尚无解释的数值分歧。", "No unexplained parameter disagreements were detected."))
    if overrides:
        out.append("")
        out.append("## " + T("日志有明确说明的覆盖", "Overrides recorded in logs"))
        out.append("")
        for item in overrides:
            out.append("- **{parameter}** — {runtime_source} ({runtime_eid}): "
                       "{configured_value} → {runtime_value}".format(**item))
    if same_file_variants:
        out.append("")
        out.append("## " + T("同文件多工况/多条件取值（非冲突）", "Within-file parameter variants (non-blocking)"))
        out.append("")
        for item in same_file_variants[:20]:
            vals = ", ".join("`%s` (%s)" % (v["value"], v["source"]) for v in item["values"])
            out.append("- **%s** in `%s`: %s" % (item["parameter"], item["source_file"], vals))
    out.append("")
    out.append("## " + T("六要素覆盖（预填）", "Six-element coverage (prefill)"))
    out.append("")
    out.append("| " + T("要素", "Element") + " | " + T("状态", "Status") + " |")
    out.append("|---|---|")
    for k, v in coverage.items():
        out.append("| %s | %s |" % (k, v))
    out.append("")
    out.append("## " + T("缺口与待确认项", "Gaps and author questions"))
    out.append("")
    for g in gaps:
        out.append("- `%s` (%s) — %s" % (g["id"], g.get("severity", "important"), g["what"]))
    out.append("")
    out.append("## " + T("下一步", "Next"))
    out.append("")
    out.append("1. " + T("把 `%s` 读进上下文，只引用其中的 eid；没有 eid 的数字不写进正文。" % ev_path,
                        "Open `%s`. Cite only its eids. A number with no eid does not enter the prose." % ev_path))
    out.append("2. " + T("按 `templates/section_outline.md` 起草到 `%s`，正文用 `[E0001]` 标注来源。" % draft_path,
                        "Draft into `%s` following `templates/section_outline.md`, tagging facts `[E0001]`." % draft_path))
    out.append("3. " + T("运行 `%s`，修到无 unsourced 数字。" % audit_cmd,
                        "Run `%s` until no unsourced number remains." % audit_cmd))
    out.append("4. " + T("运行 `%s`。" % emit_cmd,
                        "Run `%s`." % emit_cmd))
    out.append("")
    return "\n".join(out)


# ---------------------------------------------------------------------------
# main
# ---------------------------------------------------------------------------

def main(argv=None):
    ap = argparse.ArgumentParser(description="Scan a methods/experiments case and build an evidence ledger.")
    ap.add_argument("--input", default="/input", help="case input directory (contains case.json, task.md, materials)")
    ap.add_argument("--work", default="/app/work", help="scratch directory for ledger and draft")
    ap.add_argument("--extra-text", default=None,
                    help="optional file with text you extracted yourself (e.g. from a PDF); merged as prose evidence")
    ap.add_argument("--max-files", type=int, default=400)
    args = ap.parse_args(argv)

    if not os.path.isdir(args.input):
        print(json.dumps({"status": "failed", "error": "input directory not found: %s" % args.input},
                         ensure_ascii=False), file=sys.stderr)
        return 2
    L.ensure_dir(args.work)

    case_path = pick_case_file(args.input)
    task_path, task_text = pick_task_text(args.input)
    contract, raw_case = read_case(case_path, task_text)
    contract["task_path"] = task_path
    roots = [args.input, os.path.dirname(args.input) or "/"]

    inventory = discover(args.input, args.work)[:args.max_files]
    ledger = L.Ledger()
    schedules = []
    extra_gaps = []

    for item in inventory:
        p = item["path"]
        cls = item["class"]
        item["sha256"] = None
        if cls == "control":
            continue
        try:
            item["sha256"] = L.sha256_file(p) if item["bytes"] < 50_000_000 else None
        except OSError:
            pass
        low_p = p.lower()
        if cls == "paper" and low_p.endswith(".pdf"):
            add_pdf_rows(ledger, p, roots, extra_gaps, work_dir=args.work, schedules=schedules)
            continue
        if low_p.endswith(".docx"):
            add_docx_rows(ledger, p, roots, extra_gaps, work_dir=args.work)
            continue
        if low_p.endswith(".xlsx"):
            add_xlsx_rows(ledger, p, roots, extra_gaps, work_dir=args.work)
            continue
        text = L.read_text(p)
        if text is None:
            extra_gaps.append({
                "id": "unreadable_%s" % item["relpath"].replace("/", "_"),
                "what": "could not read %s as text (%d bytes)" % (item["relpath"], item["bytes"]),
                "why": "binary, compressed or over the size limit",
                "resolve_by": "convert it to text (or CSV/JSON) and re-run scan_case.py",
            })
            continue
        item["chars"] = len(text)
        if cls == "config":
            add_config_rows(ledger, p, text, roots)
        elif cls == "code":
            if low_p.endswith(".ipynb"):
                add_ipynb_rows(ledger, p, text, roots)
            else:
                add_code_rows(ledger, p, text, roots)
        elif cls == "log":
            add_log_rows(ledger, p, text, roots)
        elif cls == "table":
            add_table_rows(ledger, p, text, roots)
        elif cls == "dataset_doc":
            add_dataset_rows(ledger, p, text, roots)
            add_raw_line_rows(ledger, p, text, roots, kind="dataset_fact", method="raw_line")
            add_measurement_rows(ledger, p, text, roots, kind="dataset_fact")
            add_prose_rows(ledger, p, text, roots, kind="dataset_fact")
        elif cls in ("doc", "paper"):
            body_text = _body_without_references(text)
            schedules.extend(source_schedules(body_text, L.norm_path_for_report(p, roots)))
            add_dataset_rows(ledger, p, body_text, roots)
            add_raw_line_rows(ledger, p, body_text, roots, kind="paper_statement", method="raw_line")
            add_measurement_rows(ledger, p, body_text, roots, kind="paper_statement")
            add_prose_rows(ledger, p, body_text, roots)
            add_code_rows(ledger, p, body_text, roots)
        elif cls == "other":
            add_raw_line_rows(ledger, p, text, roots, kind="raw_line", method="raw_line")

    if args.extra_text and os.path.isfile(args.extra_text):
        text = L.read_text(args.extra_text) or ""
        add_raw_line_rows(ledger, args.extra_text, text, roots, kind="paper_statement", method="extra_text")
        add_measurement_rows(ledger, args.extra_text, text, roots, kind="paper_statement", method="extra_text")
        add_prose_rows(ledger, args.extra_text, text, roots)

    if not ledger.rows:
        extra_gaps.append({
            "id": "no_evidence_found",
            "what": "no machine-readable fact was recovered from any material file",
            "why": "the materials may be images, scans, or outside the patterns this scanner knows",
            "resolve_by": "read the files yourself in the session and append verified facts via scripts/add_evidence.py",
        })

    conflicts, overrides = ledger.mark_conflicts()
    coverage = essential_coverage(ledger, L.is_simulation(contract), L.is_experimental(contract))
    gaps = build_gaps(conflicts, overrides, coverage, extra_gaps, contract)

    L.write_json(os.path.join(args.work, "contract.json"), contract)
    L.write_json(os.path.join(args.work, "inventory.json"), {
        "input": args.input, "files": inventory, "count": len(inventory),
    })
    evidence = ledger.to_dict()
    if schedules:
        evidence["parameter_schedules"] = schedules
    L.write_json(os.path.join(args.work, "evidence.json"), evidence)
    L.write_json(os.path.join(args.work, "conflicts.json"), {
        "count": len(conflicts), "conflicts": conflicts, "overrides": overrides,
        "same_file_variants": ledger.same_file_variants,
    })
    L.write_json(os.path.join(args.work, "gaps.json"), {
        "count": len(gaps), "gaps": gaps, "prefill_coverage": coverage,
    })
    L.write_text(os.path.join(args.work, "scan_report.md"),
                 render_report(contract, inventory, ledger, conflicts, overrides, coverage, gaps,
                               args.input, args.work, same_file_variants=ledger.same_file_variants,
                               schedules=schedules))

    summary = {
        "status": "ok",
        "case_id": contract.get("case_id"),
        "contract_source": contract.get("output_contract_source"),
        "contract_fields": list(contract.get("output_contract", {}).keys()),
        "materials": len(inventory),
        "evidence_rows": len(ledger.rows),
        "param_rows": sum(1 for r in ledger.rows if L.canonical_param(r["name"])[0]),
        "conflicts": len(conflicts),
        "gaps": len(gaps),
        "coverage": coverage,
        "artifacts": [
            os.path.join(args.work, "evidence.json"),
            os.path.join(args.work, "scan_report.md"),
            os.path.join(args.work, "gaps.json"),
        ],
        "next": "read %s, then draft into %s citing [E####] only" % (
            os.path.join(args.work, "scan_report.md").replace(os.sep, "/"),
            os.path.join(args.work, "draft.md").replace(os.sep, "/"),
        ),
    }
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
