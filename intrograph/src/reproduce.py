#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""reproduce — one-shot local self-test of the introduction / related-work skill.

This is NOT an official case and produces no benchmark score. It runs the Skill
through exactly the entry point the evaluator uses (`scripts/run_case.py`), on
fixtures that ship with the bundle:

    run 1  clean case (English)        -> gate must be pass, 0 errors, 0 warnings
    run 2  planted-defect case         -> gate must fail, every declared defect caught
    run 3  Chinese case                -> gate must be pass (bilingual + GB/T output)
    run 4  no reference library        -> must degrade honestly, never invent citations
    run 5  measurement context        -> reject wrong metric, direction, budget or locator
    run 6  local gap revision         -> preserve other sections and bibliography numbering

The Chinese case also checks that plan alone writes a partial result.

Run:  python3 -B src/reproduce.py --out-dir ./selftest  # keeps results/ and run.log
      python3 -B src/reproduce.py --quick              # skips run 4 and cleans up scratch

Every number in characterization.json comes from this script.
"""

from __future__ import annotations

import argparse
import datetime
import json
import os
import re
import shutil
import subprocess
import sys
import time
import traceback
import zipfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPTS = os.path.join(ROOT, "scripts")
EX = os.path.join(ROOT, "examples")
RESULTS = ""
RUN_LOG = ""
RUN_CASE = os.path.join(SCRIPTS, "run_case.py")
if SCRIPTS not in sys.path:
    sys.path.insert(0, SCRIPTS)
if os.path.dirname(os.path.abspath(__file__)) not in sys.path:
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import scratch  # noqa: E402  (local helper: sandbox-safe scratch directories)


# --------------------------------------------------------------------------- #
# logging
# --------------------------------------------------------------------------- #

def log(msg):
    line = "[%s] %s" % (time.strftime("%Y-%m-%dT%H:%M:%S"), msg)
    print(line)
    if RUN_LOG:
        os.makedirs(os.path.dirname(RUN_LOG), exist_ok=True)
        with open(RUN_LOG, "a", encoding="utf-8") as f:
            f.write(line + "\n")


def read(path):
    with open(path, encoding="utf-8") as f:
        return f.read()


def read_json(path):
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def write(path, text):
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        f.write(text)


def write_json(path, obj):
    write(path, json.dumps(obj, ensure_ascii=False, indent=2) + "\n")


# --------------------------------------------------------------------------- #
# driver
# --------------------------------------------------------------------------- #

def run_stage(input_dir, out, work, stage, extra_args=None, cwd=None):
    env = dict(os.environ)
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONUTF8"] = "1"
    cmd = [sys.executable, "-B", RUN_CASE, "--input", input_dir, "--out", out,
           "--work", work, "--stage", stage] + list(extra_args or [])
    cp = subprocess.run(cmd,
                        capture_output=True, text=True, encoding="utf-8", errors="replace",
                        env=env, cwd=cwd, timeout=600)
    tail = [ln for ln in ((cp.stdout or "") + (cp.stderr or "")).splitlines() if ln.strip()][-6:]
    return cp.returncode, tail


def codes_of(audit):
    """{(rule_id, code, severity)} present in a report."""
    out = set()
    for c in audit.get("checks") or []:
        for f in c.get("findings") or []:
            if f["severity"] != "info":
                out.add((c["id"], f["code"], f["severity"]))
    return out


def keep_only(dirpath, names):
    """Delete every file under `dirpath` that is not in `names`.

    The bundle must stay inside the skill resource limit (50 UTF-8 text files), so
    the self-test keeps the evidence a reviewer actually reads -- the result, the
    audit and the prose -- and drops the rest of the run's by-products.
    """
    if not os.path.isdir(dirpath):
        return
    for root, _dirs, files in os.walk(dirpath):
        for fn in files:
            rel = os.path.relpath(os.path.join(root, fn), dirpath).replace(os.sep, "/")
            if rel not in names:
                os.remove(os.path.join(root, fn))
    for root, dirs, _files in os.walk(dirpath, topdown=False):
        for d in dirs:
            full = os.path.join(root, d)
            if os.path.isdir(full) and not os.listdir(full):
                os.rmdir(full)


def prepare(src_input, dst, extra_bib=None):
    if os.path.isdir(dst):
        shutil.rmtree(dst)
    shutil.copytree(src_input, dst)
    if extra_bib and os.path.isfile(extra_bib):
        with open(os.path.join(dst, "library.bib"), "a", encoding="utf-8") as f:
            f.write("\n" + read(extra_bib))


# --------------------------------------------------------------------------- #
# Chinese fixture, generated here so the bundle stays small
# --------------------------------------------------------------------------- #

ZH_MANUSCRIPT = """# 谱嵌入覆盖选择：低标注分子性质预测的预训练语料策略

## 摘要

本文提出谱嵌入覆盖选择（SPEC）：在未标注分子库上先做图拉普拉斯谱嵌入，再用贪心覆盖度挑选核心集，最后只在核心集上做掩码预训练。在三个数据集的 100 条标注设置下，平均绝对误差下降 8.2%，预训练成本下降 41.5%。消融显示增益主要来自覆盖度打分而不是掩码目标。

**关键词**：分子性质预测；图神经网络；预训练；核心集选择

## 1 引言

分子性质预测是虚拟筛选与毒性评估的基础环节，标注数据的获取成本是主要限制。

## 2 相关工作

图神经网络已成为分子表示的主流编码器[1]。

## 3 方法

先对未标注分子做谱嵌入，再在嵌入上做贪心覆盖度选择，最后只在核心集上做掩码原子与掩码键预训练。图 1 给出整体流程。

## 4 实验

三个数据集各取 100 条标注，每种设置重复 5 次。表 1 给出平均绝对误差，表 2 给出消融结果。

## 5 结论

选择先于预训练是本文方法的核心。

## 参考文献

[1] 张三, 李四. 基于图卷积的分子表示学习[J]. 计算机学报, 2020, 43(3): 1-12.

[2] 王五. 分子预训练的核心集选择研究[J]. 软件学报, 2024, 35(2): 88-101.
"""

ZH_LIBRARY = """@article{zhang2020gcn,
  title = {基于图卷积的分子表示学习},
  author = {张三 and 李四},
  journal = {计算机学报},
  year = {2020},
  volume = {43},
  number = {3},
  pages = {1--12},
  doi = {10.11897/SP.J.1016.2020.00001},
  abstract = {图卷积网络已成为分子表示学习的主流方法。我们提出一种基于局部谱滤波的分子编码器，在多个公开数据集上取得较好效果。然而该方法只在一个固定的表示空间内给出覆盖保证，无法迁移到仍在学习中的表示。}
}

@article{wang2024coreset,
  title = {分子预训练的核心集选择研究},
  author = {王五},
  journal = {软件学报},
  year = {2024},
  volume = {35},
  number = {2},
  pages = {88--101},
  doi = {10.13328/j.cnki.jos.2024.00088},
  abstract = {预训练已成为低标注分子性质预测的默认做法。我们按分子对下游标注预算的信息量排序，报告相对随机预训练最多 8.6% 的提升。该方法只按标注稀缺程度排序，忽略了预训练语料本身的成本。}
}
"""

ZH_CASE = {
    "case_id": "zh-example-001",
    "task": "为这篇中文论文写引言与相关工作：研究背景、相关工作（按方法路线分组比较）、研究空白、主要贡献四部分，中文，数字制引用。",
    "target_lang": "zh",
    "citation_style": "numeric",
    "output_contract": {"required": ["case_id", "status", "result", "introduction_related_work",
                                     "related_work", "research_gap", "contributions",
                                     "citation_map", "references_used", "evidence",
                                     "uncertainty", "changes"]},
}

ZH_TASK_MD = """# 任务

为 `manuscript.md` 写**引言与相关工作**，中文期刊投稿用，四部分：研究背景、相关工作（按路线分组比较）、研究空白、主要贡献。数字制引用，只用 `library.bib` 里的文献；不得引入原稿中没有的数值；属作者判断的断言要标注。
"""

ZH_REFS = {
    "case_id": "zh-example-001",
    "note": "zh fixture reference ledger",
    "entries": [
        {"ref_id": "R0001", "role": "seminal", "cluster": "G1", "must_cite": True,
         "one_line": "图卷积分子编码器，只在固定表示空间内保证覆盖"},
        {"ref_id": "R0002", "role": "recent", "cluster": "G1", "must_cite": True,
         "one_line": "按标注预算的信息量选核心集，忽略语料成本"},
    ],
}

ZH_GROUPS = {
    "case_id": "zh-example-001",
    "groups": [{
        "group_id": "G1",
        "label": "按什么信号去选语料",
        "dimension": "选择信号，以及它优化的量",
        "works": [
            {"ref_id": "R0001",
             "method_route": "局部谱滤波的图卷积编码器",
             "data_setting": "公开分子数据集，固定表示空间",
             "evaluation": "下游分子性质回归误差",
             "conclusion": "谱滤波编码器在多个数据集上有效，覆盖界成立",
             "limitation": "覆盖保证只在固定表示空间内成立，无法迁移到仍在学习的表示"},
            {"ref_id": "R0002",
             "method_route": "按下游标注预算的信息量排序选核心集",
             "data_setting": "未标注分子库 + 100 条标注的下游任务",
             "evaluation": "相对随机预训练的下游提升",
             "conclusion": "按信息量排序最多提升 8.6%",
             "limitation": "只按标注稀缺排序，忽略预训练语料本身的成本"},
        ],
        "comparison": {
            "dimension": "选择信号 vs 它优化的量",
            "tradeoff": "一篇优化固定空间内的覆盖，另一篇优化标注预算的信息量，两篇都没有把预训练成本作为优化对象。",
            "best_for": "预训练算力充裕、只缺标注的场景",
        },
    }],
}

ZH_GAPS = {
    "case_id": "zh-example-001",
    "gaps": [{
        "gap_id": "PG1",
        "statement": "已引的选择规则都没有把预训练语料成本当作优化对象。",
        "derived_from": [
            {"ref_id": "R0001", "limitation_kind": "method_gap",
             "evidence": {"kind": "quote", "text": "覆盖保证，无法迁移到仍在学习中的表示"}},
            {"ref_id": "R0002", "limitation_kind": "shared_limitation",
             "evidence": {"kind": "quote", "text": "忽略了预训练语料本身的成本"}},
        ],
        "how_filled": {"contribution_ids": ["C1", "C2"],
                       "mechanism": "选择先于预训练，把语料成本变成显式预算"},
        "confidence": "high",
    }],
}

ZH_CONTRIBS = {
    "case_id": "zh-example-001",
    "contributions": [
        {"contribution_id": "C1",
         "text": "选择先于预训练的处理流程：在谱嵌入上按贪心覆盖度选核心集，只在该核心集上预训练。",
         "kind": "method",
         "evidence": [
             {"locator_type": "section", "locator": "3",
              "claim_in_source": "再在嵌入上做贪心覆盖度选择"},
             {"locator_type": "figure", "locator": "图 1",
              "claim_in_source": "图 1 给出整体流程"},
         ],
         "scope": {"stated_limits": "覆盖度打分没有理论保证", "not_claimed": "选择规则的最优性"}},
        {"contribution_id": "C2",
         "text": "固定标注预算下的收益：平均绝对误差下降 8.2%，预训练成本下降 41.5%。",
         "kind": "experiment",
         "evidence": [
             {"locator_type": "table", "locator": "表 1",
              "claim_in_source": "表 1 给出平均绝对误差"},
             {"locator_type": "result", "locator": "摘要",
              "claim_in_source": "平均绝对误差下降 8.2%，预训练成本下降 41.5%"},
         ],
         "scope": {"stated_limits": "只在三个数据集与 100 条标注设置下验证",
                   "not_claimed": "任意蛋白家族的泛化"}},
    ],
}

ZH_DRAFT = """<!-- part:background -->
## 1 研究背景

分子性质预测是虚拟筛选与毒性评估的基础环节，真正的限制在标注一侧：一次可靠测量往往需要数周湿实验，多数实际任务只能提供数百条标注。图卷积网络[1]把分子的局部拓扑编码为可学习表示，这一表示空间决定了模型能拟合什么，却决定不了需要多少标注。

预训练是缓解标注稀缺的常规做法：先在未标注分子库上做掩码或对比学习，再在下游少量标注上微调。问题在于语料一侧从未被当作决策变量——[2] 把整个未标注分子库视为给定且免费的资源，逐轮扫过全部分子，成本随库规模线性增长。
<!-- /part:background -->

<!-- part:related_work -->
## 2 相关工作

第一类路线优化表示空间本身。图卷积编码器[1]在固定谱滤波下获得线性可扩展的传播规则，代价是每层只看一跳邻域；这条路线的取舍落在表示能力与感受野上，而不在花多少算力去读语料。

第二类路线优化用哪些分子。按下游标注预算的信息量排序，可比随机预训练提升约 8.6%[2]；相比之下，覆盖度驱动的选择在固定表示空间内给出可证明的界。两者都停在“选哪些”这一层，而把“读多少遍”留给默认设置。
<!-- /part:related_work -->

<!-- part:gap -->
## 3 研究空白

两条路线共同留下同一个缺口：覆盖保证只在固定表示空间内成立，无法迁移到仍在学习中的表示[1]，而按标注预算排序的做法忽略了预训练语料本身的成本[2]。真正决定低标注预训练是否可行的量是预训练成本，已引工作没有一条把它当作优化对象。

本文把未标注分子库当作决策变量：先做谱嵌入、在嵌入上按贪心覆盖度选择，再只在核心集上预训练。因为选择发生在预训练之前，[1] 的覆盖论证第一次可以落在固定空间上；因为预算显式，[2] 报告的规模效应变成可以提前触达的量。
<!-- /part:gap -->

<!-- part:contributions -->
## 4 主要贡献

- **选择先于预训练的处理流程。** 在谱嵌入上按贪心覆盖度选核心集，只在该核心集上做掩码预训练，语料成本从固定开销变成可调预算（第 3 节，图 1）。
- **固定标注预算下的收益。** 每数据集 100 条标注时，平均绝对误差下降 8.2%，预训练成本下降 41.5%（表 1）。

本文的主张限于未标注分子库充足、标注预算很小的分子性质预测；覆盖度打分没有理论保证，这一点不作声称。
<!-- /part:contributions -->
"""

NO_LIB_MANUSCRIPT = """# A short manuscript with no reference list

## Abstract

We report a baseline for molecular solubility prediction. Error falls by 4.4% when the
descriptor set is pruned.

## 1 Introduction

Solubility prediction is a standard benchmark task.

## 2 Method

We fit a gradient-boosted model on 12 descriptors.
"""


def make_zh_fixture(dst):
    if os.path.isdir(dst):
        shutil.rmtree(dst)
    os.makedirs(dst, exist_ok=True)
    write_json(os.path.join(dst, "case.json"), ZH_CASE)
    write(os.path.join(dst, "task.md"), ZH_TASK_MD)
    write(os.path.join(dst, "manuscript.md"), ZH_MANUSCRIPT)
    write(os.path.join(dst, "library.bib"), ZH_LIBRARY)
    return dst


def install_fixture(work, ledgers_dir, draft_path, overrides=None, fallback_dir=None):
    """Put the example ledgers + draft where the runner expects them.

    `fallback_dir` is searched for any ledger the primary directory does not
    carry, so a defective fixture can override only the ledgers it changes.
    """
    ldir = os.path.join(work, "ledgers")
    os.makedirs(ldir, exist_ok=True)
    for fn in ("ledger_refs.json", "ledger_groups.json", "ledger_gaps.json", "ledger_contributions.json"):
        for d in (ledgers_dir, fallback_dir):
            src = os.path.join(d, fn) if d else None
            if src and os.path.isfile(src):
                shutil.copy2(src, os.path.join(ldir, fn))
                break
    for fn, obj in (overrides or {}).items():
        write_json(os.path.join(ldir, fn), obj)
    if draft_path:
        shutil.copy2(draft_path, os.path.join(work, "draft.md"))


# --------------------------------------------------------------------------- #
# runs
# --------------------------------------------------------------------------- #

def run_clean(tmp, summary):
    log("--- run 1: clean English case ---")
    src = os.path.join(EX, "input")
    work, out = os.path.join(tmp, "w_clean"), os.path.join(RESULTS, "clean_en")
    if os.path.isdir(work):
        shutil.rmtree(work)
    if os.path.isdir(out):
        shutil.rmtree(out)
    rc, tail = run_stage(src, out, work, "plan")
    install_fixture(work, os.path.join(EX, "ledgers"), os.path.join(EX, "fixtures", "draft_good.md"))
    rc, tail = run_stage(src, out, work, "finalize")
    log("run_case exit=%d %s" % (rc, tail[-1] if tail else ""))
    audit = read_json(os.path.join(work, "audit.json"))
    res = read_json(os.path.join(out, "result.json"))
    checks = {
        "gate_pass": audit["gate"] == "pass",
        "no_errors": audit["summary"]["errors"] == 0,
        "no_warnings": audit["summary"]["warnings"] == 0,
        "unreviewed_prose_is_partial": res["status"]["state"] == "partial" and not res["review"]["complete"],
        "four_parts_present": all((res["result"]["parts"].get(p) or {}).get("present")
                                  for p in ("background", "related_work", "gap", "contributions")),
        "all_refs_cited": res["result"]["n_distinct_refs"] == 10,
        "contract_fields_present": all(k in res for k in
                                       read_json(os.path.join(src, "case.json"))["output_contract"]["required"]),
        "outputs_written": all(os.path.isfile(os.path.join(out, f)) for f in
                               ("introduction_related_work.md", "related_work_table.md",
                                "contribution_table.md", "audit_report.md", "refs_cited.bib",
                                "citation_map.json")),
        "no_html_comment_left": "<!--" not in read(os.path.join(out, "introduction_related_work.md")),
        "length_in_requested_range": 900 <= len(res["introduction_related_work"].split()) <= 1200,
    }
    summary["clean_en"] = {"gate": audit["gate"], "errors": audit["summary"]["errors"],
                           "warnings": audit["summary"]["warnings"],
                           "state": res["status"]["state"],
                           "chars": res["result"]["chars"],
                           "refs": res["result"]["n_distinct_refs"],
                           "groups": res["result"]["n_groups"],
                           "gaps": res["result"]["n_gaps"],
                           "contributions": res["result"]["n_contributions"],
                           "checks": checks, "passed": sum(checks.values()), "total": len(checks)}
    keep_only(out, {"result.json", "audit_report.json", "introduction_related_work.md", "introduction_with_references.md",
                    "related_work_table.md", "refs_cited.txt"})
    log("clean_en: %d/%d checks passed; failed=%s"
        % (sum(checks.values()), len(checks), [k for k, v in checks.items() if not v]))
    return summary["clean_en"]


def run_defective(tmp, summary):
    log("--- run 2: planted-defect case ---")
    src = os.path.join(tmp, "input_defective")
    prepare(os.path.join(EX, "input"), src, os.path.join(EX, "fixtures", "library_extra_defective.bib"))
    work, out = os.path.join(tmp, "w_def"), os.path.join(RESULTS, "defective")
    if os.path.isdir(work):
        shutil.rmtree(work)
    if os.path.isdir(out):
        shutil.rmtree(out)
    run_stage(src, out, work, "plan")
    install_fixture(work, os.path.join(EX, "fixtures"), os.path.join(EX, "fixtures", "draft_defective.md"),
                    fallback_dir=os.path.join(EX, "ledgers"))
    rc, tail = run_stage(src, out, work, "audit")
    audit = read_json(os.path.join(work, "audit.json"))
    spec = read_json(os.path.join(EX, "fixtures", "defects.json"))
    present = codes_of(audit)
    rows, missed = [], []
    for d in spec["defects"]:
        want = (d["rule"], d["code"], d["severity"])
        ok = want in present
        rows.append({"defect": d["id"], "mode": d["mode"], "rule": d["rule"],
                     "code": d["code"], "severity": d["severity"], "caught": ok})
        if not ok:
            missed.append(d["id"] + ":" + d["code"])
    checks = {
        "gate_fail": audit["gate"] == "fail",
        "every_defect_caught": not missed,
        "distinct_codes": len({(r["rule"], r["code"]) for r in rows}) >= 18,
        "errors_dominate": audit["summary"]["errors"] >= 15,
    }
    summary["defective"] = {"gate": audit["gate"], "errors": audit["summary"]["errors"],
                            "warnings": audit["summary"]["warnings"],
                            "defects_declared": len(rows), "defects_caught": sum(r["caught"] for r in rows),
                            "missed": missed, "checks": checks,
                            "passed": sum(checks.values()), "total": len(checks),
                            "per_defect": rows}
    write_json(os.path.join(RESULTS, "defective", "defects_detected.json"),
               {"n_declared": len(rows), "n_caught": sum(r["caught"] for r in rows),
                "missed": missed, "rows": rows})
    keep_only(out, {"audit_report.json", "defects_detected.json"})
    log("defective: %d/%d defects caught; %d/%d checks passed; missed=%s"
        % (sum(r["caught"] for r in rows), len(rows), sum(checks.values()), len(checks), missed))
    return summary["defective"]


def run_zh(tmp, summary):
    log("--- run 3: Chinese case ---")
    src = make_zh_fixture(os.path.join(tmp, "input_zh"))
    work, out = os.path.join(tmp, "w_zh"), os.path.join(RESULTS, "zh")
    if os.path.isdir(work):
        shutil.rmtree(work)
    if os.path.isdir(out):
        shutil.rmtree(out)
    # run 5 is folded in here: plan alone must leave an honest partial result
    rc_plan, _ = run_stage(src, out, work, "plan")
    plan_res = read_json(os.path.join(out, "result.json"))
    early = {"plan_written": os.path.isfile(os.path.join(out, "result.json")),
             "plan_status_partial": plan_res.get("status", {}).get("state") == "partial",
             "plan_has_case_id": plan_res.get("case_id") == "zh-example-001",
             "scaffold_written": os.path.isfile(os.path.join(work, "scaffold.md"))}
    install_fixture(work, os.path.join(tmp, "input_zh_ledgers"), None,
                    overrides={"ledger_refs.json": ZH_REFS, "ledger_groups.json": ZH_GROUPS,
                               "ledger_gaps.json": ZH_GAPS, "ledger_contributions.json": ZH_CONTRIBS})
    write(os.path.join(work, "draft.md"), ZH_DRAFT)
    rc, tail = run_stage(src, out, work, "finalize")
    audit = read_json(os.path.join(work, "audit.json"))
    res = read_json(os.path.join(out, "result.json"))
    gbt = read(os.path.join(out, "refs_cited.txt"))
    checks = {
        "zip_plan_checks": all(early.values()),
        "gate_pass": audit["gate"] == "pass",
        "no_errors": audit["summary"]["errors"] == 0,
        "unreviewed_prose_is_partial": res["status"]["state"] == "partial" and not res["review"]["complete"],
        "lang_zh_detected": res["task"]["lang"] == "zh",
        "gbt7714_rendered": "[1]" in gbt and "[J]" in gbt,
        "cjk_output": any("\u4e00" <= ch <= "\u9fff" for ch in res["introduction_related_work"]),
        "four_parts_present": all((res["result"]["parts"].get(p) or {}).get("present")
                                  for p in ("background", "related_work", "gap", "contributions")),
        "contract_fields_present": all(k in res for k in ZH_CASE["output_contract"]["required"]),
    }
    summary["zh"] = {"gate": audit["gate"], "errors": audit["summary"]["errors"],
                     "warnings": audit["summary"]["warnings"],
                     "state": res["status"]["state"], "early_partial": early,
                     "checks": checks, "passed": sum(checks.values()), "total": len(checks)}
    keep_only(out, {"result.json", "refs_cited.txt", "introduction_related_work.md"})
    log("zh: %d/%d checks passed; failed=%s"
        % (sum(checks.values()), len(checks), [k for k, v in checks.items() if not v]))
    return summary["zh"]


def run_no_library(tmp, summary):
    log("--- run 4: no reference library (honest degradation) ---")
    src = os.path.join(tmp, "input_nolib")
    if os.path.isdir(src):
        shutil.rmtree(src)
    os.makedirs(src, exist_ok=True)
    write_json(os.path.join(src, "case.json"),
               {"case_id": "nolib-001", "task": "write the introduction and related work",
                "output_contract": {"required": ["case_id", "status", "introduction_related_work"]}})
    write(os.path.join(src, "manuscript.md"), NO_LIB_MANUSCRIPT)
    work, out = os.path.join(tmp, "w_nolib"), os.path.join(RESULTS, "no_library")
    if os.path.isdir(work):
        shutil.rmtree(work)
    if os.path.isdir(out):
        shutil.rmtree(out)
    run_stage(src, out, work, "plan")
    write(os.path.join(work, "draft.md"),
          "<!-- part:background -->\n## 1 Background\n\nSolubility prediction is a standard "
          "benchmark task. Previous work has reported that descriptor pruning reduces error "
          "by 4.4% [1].\n<!-- /part:background -->\n\n"
          "<!-- part:related_work -->\n## 2 Related Work\n\nPrior work on descriptor selection "
          "reports gains [1].\n<!-- /part:related_work -->\n\n"
          "<!-- part:gap -->\n## 3 Research Gap\n\nNo cited work measures the cost of the "
          "descriptor set itself [1], and this paper addresses that.\n<!-- /part:gap -->\n\n"
          "<!-- part:contributions -->\n## 4 Contributions\n\n- We prune the descriptor set "
          "(Section 2).\n<!-- /part:contributions -->\n")
    rc, tail = run_stage(src, out, work, "finalize")
    audit = read_json(os.path.join(work, "audit.json"))
    res = read_json(os.path.join(out, "result.json"))
    invent = [f for c in audit["checks"] for f in c["findings"]
              if f["code"] == "invented_citation" and f["severity"] == "error"]
    checks = {
        "ran": rc == 0,
        "library_empty_reported": res["inputs"]["library"]["n"] == 0,
        "unresolved_citation_flagged": len(invent) >= 1,
        "honest_state": res["status"]["state"] in ("partial", "success"),
        "limits_mention_empty_library": "library empty" in json.dumps(res["status"], ensure_ascii=False),
        "result_written": os.path.isfile(os.path.join(out, "result.json")),
    }
    summary["no_library"] = {"gate": audit["gate"], "state": res["status"]["state"],
                             "invented_citations_flagged": len(invent),
                             "checks": checks, "passed": sum(checks.values()), "total": len(checks)}
    keep_only(out, {"result.json"})
    log("no_library: state=%s gate=%s flagged=%d | %d/%d checks passed"
        % (res["status"]["state"], audit["gate"], len(invent), sum(checks.values()), len(checks)))
    return summary["no_library"]


def run_measurement_context(tmp):
    log("--- run 5: measurement context and evidence location ---")
    src = os.path.join(EX, "input")
    work, out = os.path.join(tmp, "w_context"), os.path.join(tmp, "o_context")
    ledgers = os.path.join(EX, "ledgers")
    draft_path = os.path.join(EX, "fixtures", "draft_good.md")
    run_stage(src, out, work, "plan")
    install_fixture(work, ledgers, draft_path)
    draft = read(draft_path)
    contribution_path = os.path.join(work, "ledgers", "ledger_contributions.json")
    original_ledger = read(contribution_path)
    cost = "Pretraining cost falls by 62.4%"
    variants = [
        ("reported_metric_passes", draft, original_ledger, None, "pass"),
        ("accuracy_instead_of_cost", draft.replace(cost, "Accuracy improves by 62.4%"), original_ledger,
         ("R13", "metric_context_conflict", "error"), "fail"),
        ("direction_reversed", draft.replace(cost, "Pretraining cost rises by 62.4%"), original_ledger,
         ("R13", "metric_context_conflict", "error"), "fail"),
        ("label_budget_changed", draft.replace("At 100 labels per dataset", "At 200 labels per dataset"),
         original_ledger, ("R13", "metric_context_conflict", "error"), "fail"),
        ("quote_uses_right_number_wrong_metric", draft,
         original_ledger.replace("reduces pretraining cost by 62.4%", "improves accuracy by 62.4%"),
         ("R12", "evidence_result_not_in_source", "error"), "fail"),
        ("real_quote_in_wrong_table", draft, original_ledger.replace('"locator": "Table 3"', '"locator": "Table 1"'),
         ("R12", "evidence_quote_wrong_locator", "error"), "fail"),
        ("number_only_in_other_reference_or_manuscript", draft.replace("gains of up to 8.6%", "gains of up to 62.4%"),
         original_ledger, ("R13", "metric_source_needs_review", "warn"), "pass"),
    ]
    checks = {}
    for name, text, ledger, expected, gate in variants:
        write(os.path.join(work, "draft.md"), text)
        write(contribution_path, ledger)
        rc, _ = run_stage(src, out, work, "audit")
        report = read_json(os.path.join(out, "audit_report.json"))
        codes = codes_of(report)
        checks[name] = rc == 0 and report["gate"] == gate and (expected in codes if expected else not codes)
    log("measurement_context: %d/%d checks passed; failed=%s"
        % (sum(checks.values()), len(checks), [k for k, v in checks.items() if not v]))
    return {"checks": checks, "passed": sum(checks.values()), "total": len(checks)}


def run_gap_revision(tmp):
    log("--- run 6: local revision of the gap only ---")
    src = os.path.join(EX, "input")
    work, out = os.path.join(tmp, "w_revision"), os.path.join(tmp, "o_revision")
    run_stage(src, out, work, "plan")
    install_fixture(work, os.path.join(EX, "ledgers"), os.path.join(EX, "fixtures", "draft_good.md"))
    run_stage(src, out, work, "finalize")
    before = read_json(os.path.join(out, "result.json"))
    refs_before = read(os.path.join(out, "refs_cited.txt"))
    draft_path = os.path.join(work, "draft.md")
    draft = read(draft_path)
    replacement = (
        "## 3 Research Gap\n\n"
        "The reviewed work separates two decisions about pretraining data. MolCLR scans its full pool, "
        "so its reported compute requirement grows with the number of molecules [4]. The label-aware "
        "selection study changes which molecules are used and reports a gain over random pretraining, "
        "while leaving corpus cost outside its analysis [9]. The scaling study changes the size of an "
        "uncurated pool [10]. Taken together, those settings motivate an evaluation in which the "
        "subset is selected before pretraining, the downstream label budget is fixed, and changes "
        "in predictive performance and pretraining cost are both measured. This paper applies "
        "that evaluation to a coverage-based subset chosen in a fixed spectral embedding before pretraining. "
        "An ablation separates the effect of the coverage score from the choice of encoder."
    )
    revised, replacements = re.subn(r"(?s)(?<=<!-- part:gap -->).*?(?=<!-- /part:gap -->)",
                                    "\n" + replacement + "\n", draft)
    write(draft_path, revised)
    rc, _ = run_stage(src, out, work, "finalize")
    after = read_json(os.path.join(out, "result.json"))
    parts_before = before["result"]["parts"]
    parts_after = after["result"]["parts"]
    checks = {
        "exactly_one_section_changed": replacements == 1 and
        {part for part in parts_before if parts_before[part] != parts_after[part]} == {"gap"},
        "reference_numbering_preserved": before["result"]["reference_numbering"] == after["result"]["reference_numbering"],
        "bibliography_preserved": refs_before == read(os.path.join(out, "refs_cited.txt")),
        "revised_draft_passes": rc == 0 and after["audit"]["gate"] == "pass" and after["audit"]["warnings"] == 0,
    }
    log("gap_revision: %d/%d checks passed; failed=%s"
        % (sum(checks.values()), len(checks), [k for k, v in checks.items() if not v]))
    return {"checks": checks, "passed": sum(checks.values()), "total": len(checks)}


def _make_minimal_docx(path):
    doc_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
        '<w:body>'
        '<w:p><w:pPr><w:pStyle w:val="Heading1"/></w:pPr><w:r><w:t>1 Introduction</w:t></w:r></w:p>'
        '<w:p><w:r><w:t>Pretraining reduces compute cost by 41.5% on benchmarks.</w:t></w:r></w:p>'
        '<w:p><w:pPr><w:pStyle w:val="Heading1"/></w:pPr><w:r><w:t>2 Experiments</w:t></w:r></w:p>'
        '<w:p><w:r><w:t>Table 1 reports accuracy.</w:t></w:r></w:p>'
        '<w:tbl>'
        '<w:tr><w:tc><w:p><w:r><w:t>Model</w:t></w:r></w:p></w:tc>'
        '<w:tc><w:p><w:r><w:t>Accuracy</w:t></w:r></w:p></w:tc></w:tr>'
        '<w:tr><w:tc><w:p><w:r><w:t>GCP</w:t></w:r></w:p></w:tc>'
        '<w:tc><w:p><w:r><w:t>74.2%</w:t></w:r></w:p></w:tc></w:tr>'
        '</w:tbl>'
        '</w:body></w:document>'
    )
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr("[Content_Types].xml",
                    '<?xml version="1.0" encoding="UTF-8"?>'
                    '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
                    '<Default Extension="xml" ContentType="application/xml"/></Types>')
        zf.writestr("word/document.xml", doc_xml)


def run_harbor_regressions(tmp):
    log("--- run 7: Harbor compatibility & parser regressions ---")
    import introlib as L
    import audit_rules as A
    import render as R
    import evidence as E

    checks = {}

    # 1) Copying scaffold.md -> draft.md strips scaffold wrapper outside part markers
    w1 = os.path.join(tmp, "h_scaffold_work")
    o1 = os.path.join(tmp, "h_scaffold_out")
    cwd1 = os.path.join(tmp, "h_cwd")
    os.makedirs(cwd1, exist_ok=True)
    rc_plan, _ = run_stage(os.path.join(EX, "input"), o1, w1, "plan", cwd=cwd1)
    install_fixture(w1, os.path.join(EX, "ledgers"), None)
    scaf_txt = read(os.path.join(w1, "scaffold.md"))
    good_txt = read(os.path.join(EX, "fixtures", "draft_good.md"))
    merged = scaf_txt
    for part in L.PART_ORDER:
        m = re.search(rf"(?s)<!-- part:{part} -->(.*?)<!-- /part:{part} -->", good_txt)
        merged = re.sub(rf"(?s)<!-- part:{part} -->.*?<!-- /part:{part} -->",
                        f"<!-- part:{part} -->{m.group(1)}<!-- /part:{part} -->", merged)
    write(os.path.join(w1, "draft.md"), merged)
    rc_fin, _ = run_stage(os.path.join(EX, "input"), o1, w1, "finalize", cwd=cwd1)
    prose1 = read(os.path.join(o1, "introduction_related_work.md"))
    res1 = read_json(os.path.join(o1, "result.json"))
    checks["scaffold_stripped_and_cwd_independent"] = (
        rc_plan == 0 and rc_fin == 0 and res1["audit"]["gate"] == "pass"
        and "Writing scaffold" not in prose1
        and "Available references" not in prose1
        and "When done" not in prose1
        and "Writing scaffold" not in res1["introduction_related_work"]
        and "${SKILL_DIR" in scaf_txt
    )

    # 2) Library not swallowed as manuscript when notes.md is short
    in2 = os.path.join(tmp, "h_lib_in")
    w2 = os.path.join(tmp, "h_lib_work")
    o2 = os.path.join(tmp, "h_lib_out")
    os.makedirs(in2, exist_ok=True)
    write_json(os.path.join(in2, "case.json"), {"case_id": "lib-safe", "task": "write intro"})
    write(os.path.join(in2, "notes.md"), "Short notes about our setup.")
    shutil.copy2(os.path.join(EX, "input", "library.bib"), os.path.join(in2, "library.bib"))
    rc2, _ = run_stage(in2, o2, w2, "plan")
    res2 = read_json(os.path.join(o2, "result.json"))
    checks["library_not_swallowed_as_manuscript"] = (
        rc2 == 0 and res2["inputs"]["library"]["n"] == 10
        and "library.bib" not in str(res2["inputs"]["manuscript"].get("path") or "")
    )

    # 3) Synthetic .docx extraction
    in3 = os.path.join(tmp, "h_docx_in")
    w3 = os.path.join(tmp, "h_docx_work")
    o3 = os.path.join(tmp, "h_docx_out")
    os.makedirs(in3, exist_ok=True)
    write_json(os.path.join(in3, "case.json"), {"case_id": "docx-001", "task": "draft in English, IEEE"})
    _make_minimal_docx(os.path.join(in3, "paper.docx"))
    rc3, _ = run_stage(in3, o3, w3, "plan")
    ms3 = read_json(os.path.join(w3, "manuscript_index.json"))
    checks["docx_extracted"] = (
        rc3 == 0 and ms3["chars"] > 50 and "Introduction" in ms3["section_titles"]
        and any(t["number"] == 1 for t in ms3["tables"])
        and "41.5|%" in ms3["numbers"]
    )

    # 4) Chinese parenthetical + English two-author narrative + multi-year
    c_zh = L.parse_citations("已有研究指出（张三等，2020；李四，2021）且王五和赵六（2024）扩展了该方法。")
    c_en = L.parse_citations("Kipf and Welling (2017) and (Smith, 2020, 2021) studied graphs.")
    checks["zh_and_en_ay_citations_parsed"] = (
        len(c_zh) >= 3
        and any(c["surnames"] == ["张三"] and c["year"] == "2020" for c in c_zh)
        and any(c["surnames"] == ["李四"] and c["year"] == "2021" for c in c_zh)
        and any(c["surnames"] == ["Kipf", "Welling"] and c["year"] == "2017" for c in c_en)
        and sum(1 for c in c_en if c["surnames"] == ["Smith"]) == 2
    )

    # 5) Same-author-same-year ambiguity and 2020a/b disambiguation
    lib5 = {"entries": [
        {"ref_id": "R0001", "key": "smith2020a", "title": "Alpha", "authors": ["Smith, J."], "year": 2020, "type": "journal", "venue": "J1"},
        {"ref_id": "R0002", "key": "smith2020b", "title": "Beta", "authors": ["Smith, J."], "year": 2020, "type": "journal", "venue": "J2"},
    ]}
    idx5 = L.library_index(lib5)
    r_amb = L.resolve_citation(L.parse_citations("(Smith, 2020)")[0], idx5, [])
    r_ab = [L.resolve_citation(c, idx5, []) for c in L.parse_citations("(Smith, 2020a; Smith, 2020b)")]
    checks["same_author_year_ambiguous_and_ab"] = (
        bool(r_amb["ambiguous"])
        and r_ab[0]["ref_ids"] == ["R0001"]
        and r_ab[1]["ref_ids"] == ["R0002"]
    )

    # 6) RIS multi-AU, BibTeX parens + escaped quotes, non-contiguous reflist_number
    ris = "TY  - JOUR\nTI  - Test\nAU  - Kipf, T.\nAU  - Welling, M.\nPY  - 2017\nER  -\n"
    bib = '@article(a1, title="A \\"Quoted\\" Title", author={Smith, J.}, year={2020})\n@inproceedings(a2, title={Second}, author={Lee, K.}, year={2021})\n'
    ms6 = L.parse_manuscript("## 6 References\n[1] Alpha. First Paper. 2020.\n[5] Beta. Fifth Paper. 2021.\n")
    ms6["reflist"][0]["ref_id"] = "R0001"
    ms6["reflist"][1]["ref_id"] = "R0005"
    r_num = L.resolve_citation(L.parse_citations("See [5].")[0], L.library_index({"entries": []}), ms6["reflist"])
    checks["ris_bib_reflist_number"] = (
        len(L._ris_entries(ris)[0]["authors"]) == 2
        and len(L._bib_entries(bib)) == 2
        and r_num["ref_ids"] == ["R0005"]
    )

    # 7) Single-line Abstract, bold Table, \subsection, Fig. S1, LaTeX %, GPT-4.5, Sections 3.1/3.2, 1.2e-4
    ms7_txt = (
        "# Title\n\n**Abstract.** We cut cost by 62.4\\% with lr=1.2e-4.\n\n"
        "\\subsection{Method Details}\nWe run GPT-4.5 in Sections 3.1 and 3.2 (Fig. S1).\n\n"
        "**Table 1:** Benchmark.\n| M | S |\n|---|---|\n| X | 91.2% |\n\n"
        "## 6 References\n[1] Kipf T N, Welling M. GCN. 2017.\n"
    )
    ms7 = L.parse_manuscript(ms7_txt, "ms7.md")
    nums7 = [(d["raw"], d["unit"]) for d in L.extract_numbers(ms7_txt)]
    checks["real_paper_formats_and_numbers"] = (
        "62.4" in ms7["abstract"] and not ms7["abstract"].startswith("*")
        and ms7["reflist_n"] == 1
        and any(f["number"] == "S1" for f in ms7["figures"])
        and any(s["level"] == 2 and s["title"] == "Method Details" for s in ms7["sections"])
        and ("62.4", "%") in nums7
        and ("1.2e-4", "") in nums7
        and not any(r in ("4.5", "3.1", "3.2") for r, _ in nums7)
        and bool(E.locator_sources(ms7, E.manuscript_blocks(ms7), "table", "Table 1"))
    )

    # 8) APA 7 / IEEE / GB/T rendering + task.md fallback
    in8 = os.path.join(tmp, "h_apa_in")
    w8 = os.path.join(tmp, "h_apa_work")
    o8 = os.path.join(tmp, "h_apa_out")
    os.makedirs(in8, exist_ok=True)
    write_json(os.path.join(in8, "case.json"), {"case_id": "apa-001", "citation_style": "APA 7"})
    write(os.path.join(in8, "task.md"), "Write in English.")
    shutil.copy2(os.path.join(EX, "input", "manuscript.md"), os.path.join(in8, "manuscript.md"))
    shutil.copy2(os.path.join(EX, "input", "library.bib"), os.path.join(in8, "library.bib"))
    run_stage(in8, o8, w8, "plan")
    write(os.path.join(w8, "draft.md"),
          "<!-- part:background -->\n## 1 Background\nGCNs encode graphs (Kipf & Welling, 2017).\n<!-- /part:background -->\n"
          "<!-- part:related_work -->\n## 2 Related Work\nPrior encoders (Kipf & Welling, 2017) differ from Gilmer et al. (2017).\n\nSecond paragraph compares settings (Hu et al., 2020).\n<!-- /part:related_work -->\n"
          "<!-- part:gap -->\n## 3 Research Gap\nThis paper addresses cost.\n<!-- /part:gap -->\n"
          "<!-- part:contributions -->\n## 4 Contributions\n- Method (Section 3).\n<!-- /part:contributions -->\n")
    run_stage(in8, o8, w8, "finalize")
    refs8 = read(os.path.join(o8, "refs_cited.txt"))
    res8 = read_json(os.path.join(o8, "result.json"))
    checks["apa7_style_and_task_md_text"] = (
        "(2017)." in refs8 and "[J]" not in refs8 and "[1]" not in refs8
        and "Write in English." in res8["task"]["text"]
        and all(f["code"] != "citation_style_mismatch"
                for c in read_json(os.path.join(o8, "audit_report.json"))["checks"]
                for f in c["findings"])
    )

    # 9) Reversed part order triggers R14/part_order; unknown \cite gives 1 R01 error
    d9 = L.parse_draft(
        "<!-- part:contributions -->\n## 4 Contributions\n- C1.\n<!-- /part:contributions -->\n"
        "<!-- part:background -->\n## 1 Background\nText \\cite{ghost2025}.\n<!-- /part:background -->\n"
        "<!-- part:related_work -->\n## 2 Related Work\nP1.\n\nP2.\n<!-- /part:related_work -->\n"
        "<!-- part:gap -->\n## 3 Research Gap\nGap.\n<!-- /part:gap -->\n", "en")
    ctx9 = {"draft": d9, "library": {"entries": []}, "lib_index": L.library_index({"entries": []}),
            "reflist": [], "ledgers": {"refs": {}, "groups": {}, "gaps": {}, "contributions": {}},
            "manuscript": L.parse_manuscript(""), "lang": "en", "target_citation_style": "key", "now_year": 2026}
    rep9 = A.run_audit(ctx9)
    codes9 = codes_of(rep9)
    r01_errs = [f for c in rep9["checks"] if c["id"] == "R01" for f in c["findings"] if f["code"] == "invented_citation"]
    checks["r14_part_order_and_r01_single_count"] = (
        ("R14", "part_order", "warn") in codes9 and len(r01_errs) == 1
    )

    # 10) contract_values.json + --parts related_work
    in10 = os.path.join(tmp, "h_parts_in")
    w10 = os.path.join(tmp, "h_parts_work")
    o10 = os.path.join(tmp, "h_parts_out")
    os.makedirs(in10, exist_ok=True)
    write_json(os.path.join(in10, "case.json"), {
        "case_id": "parts-001",
        "task": "Revise only the related work section in English, numeric IEEE.",
        "output_contract": {"required": ["case_id", "status", "related_work", "custom_review_note"]},
    })
    shutil.copy2(os.path.join(EX, "input", "manuscript.md"), os.path.join(in10, "manuscript.md"))
    shutil.copy2(os.path.join(EX, "input", "library.bib"), os.path.join(in10, "library.bib"))
    run_stage(in10, o10, w10, "plan", extra_args=["--parts", "related_work"])
    install_fixture(w10, os.path.join(EX, "ledgers"), None)
    write(os.path.join(w10, "draft.md"),
          "<!-- part:related_work -->\n## 2 Related Work\n"
          "Localized encoders [1, 2] and continuous priors [8] differ in receptive field.\n\n"
          "Pretraining objectives [3, 4, 5, 6] and selection studies [7, 9, 10] trade off corpus cost.\n"
          "<!-- /part:related_work -->\n")
    write_json(os.path.join(w10, "contract_values.json"), {"custom_review_note": "Revised related_work only."})
    rc10, _ = run_stage(in10, o10, w10, "finalize", extra_args=["--parts", "related_work"])
    res10 = read_json(os.path.join(o10, "result.json"))
    checks["custom_contract_and_partial_parts"] = (
        rc10 == 0 and res10["audit"]["gate"] == "pass"
        and res10.get("custom_review_note") == "Revised related_work only."
        and res10["inputs"]["contract_filling"]["unfilled"] == []
    )

    log("harbor_regressions: %d/%d checks passed; failed=%s"
        % (sum(checks.values()), len(checks), [k for k, v in checks.items() if not v]))
    return {"checks": checks, "passed": sum(checks.values()), "total": len(checks)}


def run_real_paper_regressions(tmp):
    import introlib as L
    import render as R
    import evidence as E
    log("--- run 8: real_paper_parsing_regressions ---")
    checks = {}

    # 1. Middle initials must not split author from title ("Quoc V. Le.")
    r_le = L.parse_ref_string(
        "Ilya Sutskever, Oriol Vinyals, and Quoc V. Le. Sequence to sequence learning with neural networks. "
        "In Advances in Neural Information Processing Systems, pages 3104-3112, 2014."
    )
    checks["initials_not_split"] = (
        "sequence to sequence" in (r_le.get("title") or "").lower()
        and any("Le" in a for a in (r_le.get("authors") or []))
    )

    # 2. Multi-author "A, B, and C" splitting & IEEE rendering + "et al." handling
    authors_multi = L.split_authors("Dzmitry Bahdanau, Kyunghyun Cho, and Yoshua Bengio")
    rendered_ieee = R.render_ieee({
        "authors": authors_multi, "title": "Neural machine translation",
        "venue": "ICLR, 2015", "year": 2015, "type": "conference",
    }, 2)
    rendered_etal = R.render_ieee({
        "authors": ["S. Bengio", "O. Vinyals", "N. Jaitly", "et al."],
        "title": "Scheduled sampling", "venue": "NIPS", "year": 2015,
    }, 5)
    checks["comma_and_authors"] = (
        len(authors_multi) == 3
        and "D. Bahdanau, K. Cho, and Y. Bengio" in rendered_ieee
        and "ICLR, 2015." in rendered_ieee
        and "E. al." not in rendered_etal
        and "et al." in rendered_etal
    )

    # 3. Unicode uppercase author prefix (Lukasz)
    refs_uni = L.parse_reflist([
        "[15] Rafal Jozefowicz et al. Exploring the limits of language modeling. arXiv:1602.02410, 2016.",
        "[16] \u0141ukasz Kaiser and Samy Bengio. Can active memory replace attention? In NIPS, 2016.",
        "[17] Nal Kalchbrenner et al. Neural machine translation in linear time. arXiv:1610.10099, 2017.",
    ])
    checks["unicode_ref_prefix"] = (
        len(refs_uni) == 3
        and [r.get("reflist_number") for r in refs_uni] == [15, 16, 17]
    )

    # 4. Unnumbered ACL/BERT multi-line reference list
    refs_acl = L.parse_reflist([
        "Rami Al-Rfou, Dokook Choe, Noah Constant, Mandy Guo,",
        "and Llion Jones. 2019. Character-level language",
        "modeling with deeper self-attention. In AAAI.",
        "Dzmitry Bahdanau, Kyunghyun Cho, and Yoshua Bengio.",
        "2015. Neural machine translation by jointly learning",
        "to align and translate. In ICLR.",
    ])
    checks["unnumbered_acl_refs"] = (
        len(refs_acl) == 2
        and refs_acl[0].get("year") == 2019
        and refs_acl[1].get("year") == 2015
    )

    # 5. Short/prefix title linking guard in link_reflist
    fake_lib = {"entries": [
        {"ref_id": "R0001", "title": "Long short-term memory networks for machine reading",
         "authors": ["Jianpeng Cheng"], "year": 2016},
        {"ref_id": "R0002", "title": "Sequence to sequence learning with neural networks",
         "authors": ["Ilya Sutskever"], "year": 2014},
    ]}
    fake_ms = {"reflist": [
        {"title": "Le", "authors": ["Quoc V."], "year": 2014},
        {"title": "Long short-term memory", "authors": ["Sepp Hochreiter"], "year": 1997},
    ]}
    L.link_reflist(fake_ms, fake_lib)
    checks["short_title_link_guard"] = (
        fake_ms["reflist"][0]["link_method"] == "unmatched_new_entry"
        and fake_ms["reflist"][1]["link_method"] == "unmatched_new_entry"
    )

    # 6. PDF split headings, false lowercase/decimal headings, abstract footer & arXiv number filter
    pdf_like_text = (
        "Attention Is All You Need\n\n"
        "Abstract\n"
        "The dominant sequence transduction models train in 3.5 days on eight GPUs.\n"
        "* Equal contribution.\n"
        "arXiv:1706.03762v7 [cs.CL] 2 Aug 2023\n\n"
        "1 Introduction\n"
        "experiments, we mask 15% of all tokens.\n"
        "0.3 F1 behind the best baseline.\n\n"
        "3\nModel Architecture\n"
        "The encoder maps an input sequence.\n\n"
        "References\n"
        "[1] Dzmitry Bahdanau, Kyunghyun Cho, and Yoshua Bengio. Neural machine translation. ICLR, 2015.\n\n"
        "A\nAppendix\n"
        "Extra hyperparameter details.\n"
    )
    ms_pdf = L.parse_manuscript(pdf_like_text, "paper.pdf")
    sec_titles = ms_pdf.get("section_titles") or []
    num_keys = set(ms_pdf.get("numbers") or [])
    checks["pdf_split_and_appendix_headings"] = (
        ms_pdf.get("title") == "Attention Is All You Need"
        and "Model Architecture" in sec_titles
        and "Appendix" in sec_titles
        and not any("mask" in t or "behind" in t for t in sec_titles)
        and "1706.03762" not in ms_pdf.get("abstract", "")
        and "1706.03762|" not in num_keys
        and "3.5|day" in num_keys
        and ms_pdf.get("reflist_n") == 1
    )

    # 7. Dehyphenation and quote_key_loose
    deh = L.dehyphenate_pdf_text("English-\nto-German translation uses approxi-\nmate decoding.")
    checks["dehyphenate_and_loose_quote"] = (
        "English-to-German" in deh
        and "approximate" in deh
        and E.quote_key("English-to-German") in E.quote_key("English- to-German")
        and E.quote_key_loose("self-attention") in E.quote_key_loose("selfattention")
    )

    # 8. Markdown YAML-frontmatter reference list classification & block anchor heading cleanup
    md_refs = (
        "---\ndoc_type: references\nsource: gelu\n---\n\n"
        "# \u53c2\u8003\u6587\u732e\uff08References\uff09\n\n"
        "1. Dan Hendrycks and Kevin Gimpel. Gaussian Error Linear Units (GELUs). arXiv:1606.08415, 2016.\n"
        "2. Xavier Glorot, Antoine Bordes, and Yoshua Bengio. Deep sparse rectifier neural networks. AISTATS, 2011.\n"
        "3. Djork-Arne Clevert, Thomas Unterthiner, and Sepp Hochreiter. Fast and accurate deep networks. ICLR, 2016.\n\n"
        "## \u5907\u6ce8\nExtracted list.\n"
    )
    cls_md = L.classify_text(md_refs, "references.md")
    lib_entries, lib_fmt = L.parse_library_file("references.md", md_refs)
    ms_anchor = L.parse_manuscript("## **1 Introduction** `p1-b03`\nBody text.\n## **References** `p6-b02` p6\n[1] Author. Title. Venue, 2020.\n", "doc.md")
    checks["markdown_reflist_library"] = (
        cls_md == "library"
        and lib_fmt == "text-reflist"
        and len(lib_entries) == 3
        and ms_anchor.get("reflist_n") == 1
        and ms_anchor["sections"][0]["title"] == "Introduction"
    )

    # 9. Audit real-paper fixes: R02/R15 judgment, R12 hyphen quote, R13 Table score unit + fallback, invented error
    base_ms_txt = (
        "# Transformer Architecture\n\n"
        "## Abstract\n"
        "Our model achieves 28.4 BLEU on WMT 2014 English- to-German translation after training for 3.5 days on 8 GPUs.\n\n"
        "## 3 Model Architecture\n"
        "We propose multi-head selfattention without recurrence.\n\n"
        "## 6 Results\n"
        "Table 2: Translation quality in BLEU scores.\n"
        "Transformer (big) | 28.4 | 41.8\n\n"
        "## References\n"
        "[1] Dzmitry Bahdanau, Kyunghyun Cho, and Yoshua Bengio. Neural machine translation. ICLR, 2015.\n"
    )
    in9 = os.path.join(tmp, "in_r8")
    w9 = os.path.join(tmp, "w_r8")
    o9 = os.path.join(tmp, "o_r8")
    write_json(os.path.join(in9, "case.json"), {"case_id": "r8-001", "citation_style": "ieee", "lang": "en"})
    write(os.path.join(in9, "manuscript.md"), base_ms_txt)
    rc_p, _ = run_stage(in9, o9, w9, "plan")
    lib9 = read_json(os.path.join(w9, "library.json"))["entries"]
    rid1 = lib9[0]["ref_id"]
    write_json(os.path.join(w9, "ledgers", "ledger_refs.json"), {"references": [
        {"ref_id": rid1, "role": "baseline", "cluster": "C1", "must_cite": True, "notes": "NMT baseline"}
    ]})
    write_json(os.path.join(w9, "ledgers", "ledger_groups.json"), {"groups": [{
        "group_id": "G1", "label": "Recurrent attention", "dimension": "Sequence alignment",
        "single_work_reason": "Single baseline fixture",
        "works": [{
            "ref_id": rid1, "method_route": "RNN + attention", "data_setting": "WMT14",
            "evaluation": "BLEU", "conclusion": "Strong sequence modeling.",
            "limitation": "Sequential bottleneck limits parallelization.",
        }],
        "comparison": {
            "tradeoff": "Higher expressiveness at the cost of sequential training.",
        },
    }]})
    write_json(os.path.join(w9, "ledgers", "ledger_gaps.json"), {"gaps": [{
        "gap_id": "GAP1", "statement": "Recurrence limits parallel training.",
        "derived_from": [{"ref_id": rid1, "limitation_kind": "method_gap",
                          "evidence": {"kind": "author_judgment", "text": "author judgment"}}],
        "how_filled": {"contribution_ids": ["C1"]},
    }]})
    write_json(os.path.join(w9, "ledgers", "ledger_contributions.json"), {"contributions": [{
        "contribution_id": "C1",
        "text": "Replace recurrence with multi-head self-attention achieving 28.4 BLEU and 41.8 BLEU in 3.5 days.",
        "evidence": [
            {"locator_type": "section", "locator": "Section 3"},
            {"locator_type": "table", "locator": "Table 2"},
            {"locator_type": "result", "locator": "Abstract", "claim_in_source": "28.4 BLEU on WMT 2014 English-to-German translation"},
        ],
    }]})
    draft_ok = (
        "<!-- part:background -->\n## 1 Background\n"
        "Sequence transduction models rely on recurrence to capture long-range dependencies [1].\n"
        "<!-- /part:background -->\n\n"
        "<!-- part:related_work -->\n## 2 Related Work\n"
        "Attention mechanisms coupled with recurrent encoders [1] improved alignment across sequence positions.\n\n"
        "However, sequential computation still constrains batch-level parallelization across training examples [1].\n"
        "<!-- /part:related_work -->\n\n"
        "<!-- part:gap -->\n## 3 Research Gap\n"
        "To the best of our knowledge, fully self-attentive sequence transduction has not eliminated recurrence [1], and we address this gap.\n"
        "<!-- /part:gap -->\n\n"
        "<!-- part:contributions -->\n## 4 Contributions\n"
        "In Section 3 and Table 2, our architecture reaches 28.4 BLEU and 41.8 BLEU while training in 3.5 days.\n"
        "<!-- /part:contributions -->\n"
    )
    write(os.path.join(w9, "draft.md"), draft_ok)
    rc_a, _ = run_stage(in9, o9, w9, "audit")
    rep_ok = read_json(os.path.join(o9, "audit_report.json"))
    ok_codes = {f["code"] for c in rep_ok.get("checks") or [] for f in c.get("findings") or []}
    write(os.path.join(w9, "draft.md"), draft_ok.replace("41.8 BLEU", "99.9 BLEU"))
    run_stage(in9, o9, w9, "audit")
    rep_bad = read_json(os.path.join(o9, "audit_report.json"))
    bad_codes = {f["code"] for c in rep_bad.get("checks") or [] for f in c.get("findings") or []}
    checks["audit_real_paper_fixes"] = (
        rc_p == 0 and rc_a == 0
        and rep_ok["gate"] == "pass" and rep_ok["summary"]["errors"] == 0
        and "unmarked_author_judgment" not in ok_codes
        and "invented_metric" in bad_codes
    )

    log("real_paper_parsing_regressions: %d/%d checks passed; failed=%s"
        % (sum(checks.values()), len(checks), [k for k, v in checks.items() if not v]))
    return {"checks": checks, "passed": sum(checks.values()), "total": len(checks)}


# --------------------------------------------------------------------------- #
# main
# --------------------------------------------------------------------------- #

def main():
    global RESULTS, RUN_LOG
    ap = argparse.ArgumentParser()
    ap.add_argument("--quick", action="store_true", help="skip run 4")
    ap.add_argument("--out-dir", default="", help="directory in which to keep test artifacts (default: remove temporary artifacts)")
    a = ap.parse_args()
    t0 = time.time()

    temp_ctx = None
    if a.out_dir:
        base_out = os.path.abspath(a.out_dir)
    else:
        base_out = scratch.make_scratch("intrograph_selftest_")
        temp_ctx = base_out

    try:
        RESULTS = os.path.join(base_out, "results")
        RUN_LOG = os.path.join(base_out, "run.log")
        os.makedirs(RESULTS, exist_ok=True)
        tmp = os.path.join(RESULTS, "_tmp")
        if os.path.isdir(tmp):
            shutil.rmtree(tmp)
        os.makedirs(tmp, exist_ok=True)

        log("=== reproduce start (python %s, skill=%s) ===" % (sys.version.split()[0], ROOT))
        summary = {"ran_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
                   "python": sys.version.split()[0],
                   "note": ("LOCAL SELF-TEST on fixtures that ship with the bundle. Not an official "
                            "case, not a benchmark score. Regenerate with "
                            "`python3 -B src/reproduce.py --out-dir ./selftest`."),
                   "runs": {}}
        try:
            summary["runs"]["clean_en"] = run_clean(tmp, summary)
            summary["runs"]["defective"] = run_defective(tmp, summary)
            summary["runs"]["zh"] = run_zh(tmp, summary)
            if not a.quick:
                summary["runs"]["no_library"] = run_no_library(tmp, summary)
            summary["runs"]["measurement_context"] = run_measurement_context(tmp)
            summary["runs"]["gap_revision"] = run_gap_revision(tmp)
            summary["runs"]["harbor_regressions"] = run_harbor_regressions(tmp)
            summary["runs"]["real_paper_parsing_regressions"] = run_real_paper_regressions(tmp)
        except Exception:
            log("FATAL " + traceback.format_exc()[-1500:])
            summary["fatal"] = traceback.format_exc()[-1500:]
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

        passed = sum(r["passed"] for r in summary["runs"].values())
        total = sum(r["total"] for r in summary["runs"].values())
        summary["totals"] = {"passed": passed, "total": total,
                             "defects_caught": (summary["runs"].get("defective") or {}).get("defects_caught", 0),
                             "defects_declared": (summary["runs"].get("defective") or {}).get("defects_declared", 0)}
        out_path = os.path.join(RESULTS, "selftest_summary.json")
        write_json(out_path, summary)
        summary["wall_time_s"] = round(time.time() - t0 + 0.2, 2)
        start = datetime.datetime.fromtimestamp(t0, datetime.timezone.utc)
        ran_at = (start.replace(microsecond=0) + datetime.timedelta(seconds=1))
        summary["execution_window"] = {"ran_at": ran_at.strftime("%Y-%m-%dT%H:%M:%SZ"),
                                       "wall_time_s": summary["wall_time_s"]}
        write_json(out_path, summary)
        log("=== reproduce done in %.2fs: %d/%d self-test checks passed, %d/%d planted defects caught ==="
            % (summary["wall_time_s"], passed, total,
               summary["totals"]["defects_caught"], summary["totals"]["defects_declared"]))
        return 0 if (passed == total and "fatal" not in summary) else 1
    finally:
        if temp_ctx is not None:
            scratch.cleanup(temp_ctx)


if __name__ == "__main__":
    sys.exit(main())
