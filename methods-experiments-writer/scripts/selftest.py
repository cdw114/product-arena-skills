#!/usr/bin/env python3
"""selftest.py - prove the chain works, on the bundled toy case.

Exercises the public entry points and low-level commands against `examples/input/`
and generated regression fixtures, including interrupted scans and partial deliveries.

  positive   the reference draft passes citation checks and exposes open author questions
  negative   a fabricated number makes the audit block instead of passing quietly
  contract   result.json carries case_id and every field the case's
             output_contract names, plus sources, uncertainty and a change log

    python3 scripts/selftest.py
    python3 scripts/selftest.py --keep ./selftest_out

Exit code 0 means the pipeline works. Anything else means it does not, and the
failing assertion is printed.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
import zipfile

HERE = os.path.dirname(os.path.abspath(__file__))
SKILL_ROOT = os.path.dirname(HERE)
EXAMPLE_INPUT = os.path.join(SKILL_ROOT, "examples", "input")
EXAMPLE_DRAFT = os.path.join(SKILL_ROOT, "examples", "reference", "draft.md")

FABRICATED = "\n\nWe also trained for 9000 epochs on 7 nodes with 512 workers.\n"

# A draft in Chinese, used only to prove the coverage patterns are bilingual.
# Cases arrive in both languages, and an audit that silently scores 0/7 on a
# Chinese draft would look like a broken case rather than a broken skill.
ZH_DRAFT = """# 方法与实验

## 步骤

1. **读取配置。** 输入：config.yaml。操作：解析嵌套配置并校验必需键。输出：配置对象。
   如果缺少训练键则在分配显卡前中止，因此不完整的配置不会进入训练循环。
2. **固定随机性。** 输入：配置对象。操作：设置 Python、NumPy 与 PyTorch 的随机种子 42，
   并在建模之前设置 CUDA 种子。输出：确定性的随机状态。

## 实验设置

硬件：一张 NVIDIA A100-40GB。软件：Python 3.10.13、torch 2.1.2、CUDA 12.1。
随机种子：训练 42，划分 7。重复次数：每个配置训练 3 次，报告中位数与四分位距。

## 参数

| 参数 | 取值 | 单位 | 作用对象 | 来源 |
|---|---|---|---|---|
| 学习率 | 0.0003 | 1 | 优化器 | config.yaml |
| 批大小 | 64 | 样本 | 数据加载器 | config.yaml |
| 轮次 | 120 | 轮 | 训练循环 | config.yaml |

## 数据集与划分

数据集 PolymerSplit 的版本 v1.2 共 10000 条样本。按 0.8 / 0.1 / 0.1 划分为训练集、
验证集与测试集，划分比例为 8000 / 1000 / 1000 条，按骨架划分并使用独立的划分种子。

## 基线对比

基线为 GNN-baseline 的 v0.9 版本。对照时保持预算相同：同一张显卡、同样的轮次、
同样的划分。评价指标为测试集 MAE，报告均值与标准差，区间重叠时不作排序。

## 可复现性

代码通过 commit 7a1f3c9 固定，运行命令为 `python train.py --config config.yaml`。
环境依赖见 requirements.txt 与 docker 镜像。数据可从 https://example.org 下载。

## 限制条件

当评测集来自比划分器更细粒度的骨架分布时，验证集不再预测测试集表现，此时的模型选择
优化的是错误的目标。本方法仅适用于骨架划分与训练集同分布的场景，改变有效批大小需要
重新扫描学习率。
"""


class Failed(Exception):
    pass


def run(args, cwd):
    # encoding is pinned: the child writes UTF-8 (it can emit Chinese), while
    # subprocess would otherwise decode with the platform default, which is gbk
    # on a Chinese Windows install and raises UnicodeDecodeError mid-run.
    env = dict(os.environ)
    env["PYTHONIOENCODING"] = "utf-8"
    return subprocess.run([sys.executable, "-B"] + args, cwd=cwd, capture_output=True,
                          text=True, encoding="utf-8", errors="replace", env=env)


def step(label, args, cwd, expect_code=0):
    r = run(args, cwd)
    if r.returncode != expect_code:
        raise Failed("%s: exit %d (expected %d)\nstdout:\n%s\nstderr:\n%s"
                     % (label, r.returncode, expect_code, r.stdout[-3000:], r.stderr[-3000:]))
    print("PASS  %s" % label)
    return r


def load(path):
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def check(cond, label, detail=""):
    if not cond:
        raise Failed("%s%s" % (label, ("\n" + detail) if detail else ""))
    print("PASS  %s" % label)


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--keep", default=None, help="write the work and output dirs here instead of a temp dir")
    args = ap.parse_args(argv)

    if args.keep:
        os.makedirs(args.keep, exist_ok=True)
        base = tempfile.mkdtemp(prefix="mew-selftest-", dir=args.keep)
        return test_pipeline(base)
    with tempfile.TemporaryDirectory(prefix="mew-selftest-") as base:
        return test_pipeline(base)


def test_pipeline(base):
    work = os.path.join(base, "work")
    out = os.path.join(base, "out")
    os.makedirs(work)

    print("selftest root: %s" % base)
    print("fixture input: %s" % EXAMPLE_INPUT)
    if not os.path.isdir(EXAMPLE_INPUT):
        raise Failed("fixture input directory is missing: %s" % EXAMPLE_INPUT)

    # ---- positive run ----------------------------------------------------
    step("scan the fixture", [os.path.join(HERE, "scan_case.py"),
                              "--input", EXAMPLE_INPUT, "--work", work], SKILL_ROOT)

    evidence = load(os.path.join(work, "evidence.json"))
    check(len(evidence["rows"]) >= 30,
          "ledger has at least 30 rows (found %d)" % len(evidence["rows"]))
    check(all(r.get("source_locator") for r in evidence["rows"]),
          "every ledger row carries a source locator")

    conflicts = load(os.path.join(work, "conflicts.json"))
    check(conflicts["count"] == 0, "an explicitly documented override is explained")
    override = conflicts["overrides"][0]
    check((override["parameter"], override["configured_value"], override["runtime_value"])
          == ("weight_decay", "0.01", "0.1"), "the override retains both values and their roles")

    check(os.path.isfile(EXAMPLE_DRAFT), "reference draft exists: %s" % EXAMPLE_DRAFT)
    shutil.copyfile(EXAMPLE_DRAFT, os.path.join(work, "draft.md"))

    step("audit the reference draft", [os.path.join(HERE, "audit_draft.py"),
                                       "--draft", os.path.join(work, "draft.md"),
                                       "--work", work, "--strict"], SKILL_ROOT)
    audit = load(os.path.join(work, "audit.json"))
    check(audit["verdict"] == "needs_revision", "reference draft discloses unfinished methods details",
          json.dumps(audit["must_fix"], ensure_ascii=False))
    check(audit["counts"]["unsourced_numbers"] == 0,
          "reference draft has no unsourced number")
    check(audit["coverage"]["steps"]["status"] == "complete" and audit["coverage"]["steps"]["open_questions"] == 1,
          "a question about checkpoint selection remains visible alongside procedure coverage")

    step("emit the deliverables", [os.path.join(HERE, "emit_outputs.py"),
                                   "--input", EXAMPLE_INPUT, "--work", work, "--out", out], SKILL_ROOT)

    result = load(os.path.join(out, "result.json"))
    case = load(os.path.join(EXAMPLE_INPUT, "case.json"))
    check(result.get("case_id") == case.get("case_id"),
          "result.json carries case_id %r" % case.get("case_id"), repr(result.get("case_id")))
    for key in case["output_contract"]:
        check(key in result["outputs"] and result["outputs"][key],
              "output_contract field %r is filled" % key)
    for key in ("status", "sources", "uncertainty", "change_log", "fact_source_map"):
        check(key in result, "result.json carries %r" % key)
    check(result["status"] == "success", "status is success (got %r)" % result["status"],
          result.get("status_detail", ""))
    check(len(result["fact_source_map"]) == len(evidence["rows"]),
          "fact_source_map carries every ledger row")
    unresolved = [u for u in result["uncertainty"] if u["kind"] == "partial"]
    check(not unresolved, "no unresolved contract field is reported",
          json.dumps(unresolved, ensure_ascii=False))
    questions = load(os.path.join(out, "open_questions.json"))
    questions = json.dumps(questions, ensure_ascii=False)
    check("Does the reported experiment correspond to the run in materials/train-log.txt" in questions,
          "the author is asked to link the logged override to the reported experiment")
    check("Which rule selected the checkpoint used for test evaluation?" in questions,
          "the report carries the draft's specific checkpoint selection question")
    # top-level projection of output_contract fields in result.json
    for key in case["output_contract"]:
        check(result.get(key) == result["outputs"][key],
              "output_contract field %r is projected at top level of result.json" % key)
    evidence_after_audit = load(os.path.join(work, "evidence.json"))
    check(any(r.get("cited_in_draft") is True for r in evidence_after_audit["rows"])
          and any(r.get("cited_in_draft") is False for r in evidence_after_audit["rows"]),
          "audit_draft updates cited_in_draft in work/evidence.json")

    # ---- negative run: a number with no source must block ----------------
    # Run against its own copy of the work directory: writing audit.json over the
    # good run would leave the kept artifacts describing a draft they do not hold.
    neg_work = os.path.join(base, "work_negative")
    shutil.copytree(work, neg_work)
    bad_draft = os.path.join(neg_work, "draft_bad.md")
    with open(os.path.join(neg_work, "draft.md"), encoding="utf-8") as f:
        text = f.read()
    with open(bad_draft, "w", encoding="utf-8") as f:
        f.write(text + FABRICATED)
    r = run([os.path.join(HERE, "audit_draft.py"), "--draft", bad_draft,
             "--work", neg_work, "--strict"], SKILL_ROOT)
    check(r.returncode == 1,
          "a fabricated number makes --strict exit 1 (got %d)" % r.returncode,
          r.stdout[-1500:] + r.stderr[-1500:])
    bad_audit = load(os.path.join(neg_work, "audit.json"))
    check(bad_audit["verdict"] == "blocked", "negative run verdict is blocked")
    check("9000" in json.dumps(bad_audit["must_fix"]),
          "the fabricated value 9000 is named in must_fix",
          json.dumps(bad_audit["must_fix"], ensure_ascii=False))
    check(load(os.path.join(work, "audit.json"))["verdict"] == audit["verdict"],
          "the good run's audit is untouched by the negative run")

    # ---- bilingual: a Chinese draft must reach the same coverage ---------
    sys.path.insert(0, HERE)
    import audit_draft as A  # noqa: E402
    import mew_lib as L  # noqa: E402
    from scan_case import add_log_rows, build_gaps  # noqa: E402

    fixture_ledger = L.Ledger()
    fixture_ledger.rows = [dict(row) for row in evidence["rows"]]
    for row in fixture_ledger.rows:
        row.pop("overrides_config_value", None)
    unresolved, overrides = fixture_ledger.mark_conflicts()
    check(len(unresolved) == 1 and not overrides,
          "the same disagreeing values without an explicit override remain a conflict")
    linked = {"extra": {"reported_run_logs": ["materials/train-log.txt"]}}
    check(not build_gaps([], [override], {}, [], linked),
          "an explicitly linked reported run needs no additional run-link question")
    late_log = L.Ledger()
    add_log_rows(late_log, os.path.join(base, "long.log"), "\n" * 450
                 + "weight_decay=0.1 read from command line, overriding config value 0.01\n", [base])
    check(any(r.get("overrides_config_value") == "0.01" and r["source_locator"].endswith(":451")
              for r in late_log.rows), "a late override is recovered with its exact line locator")

    alt_override = L.Ledger()
    add_log_rows(alt_override, os.path.join(base, "alt.log"),
                 "weight_decay=0.1 overriding config 0.01\n"
                 "learning_rate=0.001 覆盖配置值 0.0003\n", [base])
    check(any(r["name"] == "weight_decay" and r.get("overrides_config_value") == "0.01" for r in alt_override.rows)
          and any(r["name"] == "learning_rate" and r.get("overrides_config_value") == "0.0003" for r in alt_override.rows),
          "alternate English and Chinese override phrasings are captured")

    equal_seeds = L.Ledger()
    for name in ("experiment.seed", "data.split_seed"):
        equal_seeds.add(kind="config_value", name=name, value=42, source_file="settings.json",
                        source_locator="settings.json#/" + name.replace(".", "/"))
    trial = "The run seed was 42 [E0002], and the split seed was 42 [E0001]."
    findings = A.audit_parameter_claims(trial, equal_seeds.rows)
    check([f["candidate_eids"] for f in findings] == [["E0001"], ["E0002"]]
          and all(f["line"] == 1 for f in findings),
          "swapped equal-valued seed citations identify the line and the correct sources")
    check(not A.audit_parameter_claims(
        "训练种子为 42 [E0001]，划分种子为 42 [E0002]。", equal_seeds.rows),
        "correct Chinese seed claims are accepted in the same sentence")
    table = "| Parameter | Value | Unit | Source |\n|---|---|---|---|\n| Split seed | 42 | 1 | [E0001] |\n"
    check(len(A.audit_table(table, equal_seeds.rows)[0]) == 1,
          "a table cannot source the split seed with a same-valued run seed")
    L.write_json(os.path.join(neg_work, "evidence.json"), equal_seeds.to_dict())
    L.write_text(bad_draft, trial)
    step("strict audit rejects swapped seed citations", [os.path.join(HERE, "audit_draft.py"),
         "--draft", bad_draft, "--work", neg_work, "--strict"], SKILL_ROOT, expect_code=1)

    zh_cov = A.audit_coverage(ZH_DRAFT)
    incomplete = {k: v["missing"] for k, v in zh_cov.items() if v["status"] != "complete"}
    check(not incomplete,
          "a Chinese draft covers all %d elements" % len(zh_cov),
          json.dumps(incomplete, ensure_ascii=False, indent=1))
    detect = load(os.path.join(work, "contract.json")).get("deliverable_language")
    check(detect in ("zh", "en"), "language was detected as %r" % detect)

    # ---- a Chinese case: language detection and Chinese contract keys ----
    # Cases arrive in either language, and the output_contract keys may be
    # Chinese. A contract key that fails to resolve becomes a null field, which
    # is honest but scores as a partial deliverable, so it needs a test.
    zh_in = os.path.join(base, "zh_input")
    zh_work = os.path.join(base, "zh_work")
    os.makedirs(os.path.join(zh_in, "materials"), exist_ok=True)
    zh_contract = ["方法与实验章节", "参数表", "证据映射", "覆盖报告", "待确认问题"]
    with open(os.path.join(zh_in, "case.json"), "w", encoding="utf-8") as f:
        json.dump({"case_id": "ZH-0001",
                   "output_contract": {k: k for k in zh_contract}},
                  f, ensure_ascii=False, indent=2)
    with open(os.path.join(zh_in, "task.md"), "w", encoding="utf-8") as f:
        f.write("# 任务\n\n请依据材料撰写方法与实验章节。所有数字都要能追溯到文件。\n")
    with open(os.path.join(zh_in, "materials", "config.json"), "w", encoding="utf-8") as f:
        json.dump({"训练": {"随机种子": 42, "学习率": 0.0003, "批大小": 64,
                           "训练轮次": 120}, "数据": {"名称": "PolymerSplit", "版本": "v1.2"}},
                  f, ensure_ascii=False, indent=2)
    with open(os.path.join(zh_in, "materials", "训练记录.log"), "w", encoding="utf-8") as f:
        f.write("2026-03-02 09:14:02 显卡 NVIDIA A100-SXM4-40GB count=1\n"
                "2026-03-02 09:14:02 torch 2.1.2 CUDA Version: 12.1\n"
                "2026-03-02 09:14:03 学习率=0.0003 批大小=64 训练轮次=120 随机种子=42\n"
                "2026-03-02 13:41:55 训练完成 elapsed 4h27m\n")
    with open(os.path.join(zh_in, "materials", "README.md"), "w", encoding="utf-8") as f:
        f.write("# 数据说明\n\n数据集 PolymerSplit 的版本 v1.2 共 10000 条样本。\n"
                "按 8000 / 1000 / 1000 条划分训练集、验证集与测试集。\n")
    step("scan a Chinese case", [os.path.join(HERE, "scan_case.py"),
                                 "--input", zh_in, "--work", zh_work], SKILL_ROOT)
    zh_ledger = load(os.path.join(zh_work, "evidence.json"))
    zh_contract_out = load(os.path.join(zh_work, "contract.json"))
    check(len(zh_ledger["rows"]) > 0,
          "a Chinese case yields evidence rows (found %d)" % len(zh_ledger["rows"]))
    check(any(r["source_locator"] for r in zh_ledger["rows"]),
          "Chinese-case rows still carry locators")
    check(any(L.canonical_param(r["name"])[0] for r in zh_ledger["rows"] if r.get("name")),
          "a parameter is still recognised under Chinese keys",
          json.dumps([r["name"] for r in zh_ledger["rows"]], ensure_ascii=False))
    check(L.canonical_param("训练.学习率")[0] == "learning_rate"
          and L.canonical_param("训练.批大小")[0] == "batch_size"
          and L.canonical_param("训练.随机种子")[0] == "seed"
          and L.canonical_param("数据.版本")[0] == "dataset_version"
          and L.param_leaf("训练.学习率") != L.param_leaf("训练.批大小"),
          "Chinese keys resolve to canonical params with distinct leaves")
    check(any(r["kind"] == "log_value" and r["name"] == "学习率" and r["display"] == "0.0003"
              for r in zh_ledger["rows"]),
          "Chinese log line 学习率=0.0003 is extracted as log_value")
    check(zh_contract_out.get("deliverable_language") == "zh",
          "a Chinese case is detected as zh (got %r)" % zh_contract_out.get("deliverable_language"))
    check(list(zh_contract_out.get("output_contract", {})) == zh_contract,
          "Chinese output_contract keys survive the scan")

    step("checkpoint emit before draft", [os.path.join(HERE, "emit_outputs.py"),
                                         "--input", zh_in, "--work", zh_work,
                                         "--out", os.path.join(base, "zh_out"), "--checkpoint"], SKILL_ROOT)
    zh_ckpt = load(os.path.join(base, "zh_out", "result.json"))
    check(zh_ckpt["status"] == "partial", "checkpoint before draft has status partial")
    with open(os.path.join(zh_work, "draft.md"), "w", encoding="utf-8") as f:
        f.write(ZH_DRAFT)
    step("emit pre-audit Chinese case",
         [os.path.join(HERE, "emit_outputs.py"), "--input", zh_in, "--work", zh_work,
          "--out", os.path.join(base, "zh_out")], SKILL_ROOT)
    zh_pre = load(os.path.join(base, "zh_out", "result.json"))
    check(zh_pre["status"] == "partial", "unaudited draft stays partial (got %r)" % zh_pre["status"])
    step("audit the Chinese draft", [os.path.join(HERE, "audit_draft.py"),
                                     "--draft", os.path.join(zh_work, "draft.md"),
                                     "--work", zh_work], SKILL_ROOT)
    step("emit for the Chinese case with an audited draft",
         [os.path.join(HERE, "emit_outputs.py"), "--input", zh_in, "--work", zh_work,
          "--out", os.path.join(base, "zh_out")], SKILL_ROOT)
    zh_result = load(os.path.join(base, "zh_out", "result.json"))
    unresolved_zh = [k for k, v in zh_result["field_manifest"].items() if not v.get("deliverable")]
    check(not unresolved_zh,
          "every Chinese contract key resolves to a deliverable", repr(unresolved_zh))
    check(all(zh_result["outputs"].get(k) for k in zh_contract),
          "every Chinese contract field carries content",
          json.dumps({k: bool(zh_result["outputs"].get(k)) for k in zh_contract}, ensure_ascii=False))
    check(zh_result["case_id"] == "ZH-0001", "Chinese case carries its case_id")
    check(zh_result["status"] == "partial" and zh_result["version_and_boundaries"]["audit_verdict"] == "blocked",
          "uncited Chinese draft stays partial when audit blocks (got %r)" % zh_result["status"])

    # ---- a deterministic numerical simulation with no model training ----
    sim_input = os.path.join(base, "simulation_input")
    sim_work = os.path.join(base, "simulation_work")
    sim_out = os.path.join(base, "simulation_out")
    L.ensure_dir(sim_input)
    L.write_text(os.path.join(sim_input, "task.md"), "请根据数值模拟材料撰写方法与实验章节。\n")
    L.write_json(os.path.join(sim_input, "settings.json"), {
        "solver": "显式有限差分", "initial_temperature": 300, "boundary_temperature": 310,
        "time_step": 0.001, "tolerance": 0.0001, "reference": "解析解", "error": "最大绝对误差",
    })
    step("scan the numerical simulation", [os.path.join(HERE, "scan_case.py"),
         "--input", sim_input, "--work", sim_work], SKILL_ROOT)
    sim_rows = load(os.path.join(sim_work, "evidence.json"))["rows"]
    cites = {r["name"]: "[%s]" % r["eid"] for r in sim_rows}
    sim_draft = (
        "采用显式有限差分求解 {solver}。初始条件为全域 300 K {initial_temperature}，"
        "边界条件为恒温 310 K {boundary_temperature}。\n\n"
        "时间步长为 0.001 s {time_step}，以收敛容差 0.0001 {tolerance} 作为停止准则。\n\n"
        "用解析解 {reference} 验证计算结果，以最大绝对误差 {error} 衡量数值解与参考解的偏差。\n\n"
        "**TO-CONFIRM [repro] — 运行环境。** 请根据 settings.json 对应的运行日志确认软件版本和启动命令。\n"
    ).format(**cites)
    sim_draft_path = os.path.join(sim_work, "draft.md")
    L.write_text(sim_draft_path, sim_draft)
    step("audit the numerical simulation", [os.path.join(HERE, "audit_draft.py"),
         "--draft", sim_draft_path, "--work", sim_work, "--strict"], SKILL_ROOT)
    sim_audit = load(os.path.join(sim_work, "audit.json"))
    check(all(sim_audit["coverage"][key]["status"] == "complete"
              for key in ("steps", "datasets", "baselines", "params")),
          "simulation coverage captures the solver, convergence, conditions and validation",
          repr(sim_audit["coverage"]))
    step("emit the numerical simulation reports", [os.path.join(HERE, "emit_outputs.py"),
         "--input", sim_input, "--work", sim_work, "--out", sim_out], SKILL_ROOT)
    with open(os.path.join(sim_out, "coverage_report.md"), encoding="utf-8") as f:
        coverage_report = f.read()
    check("不适用 / N/A — train/validation/test splits" in coverage_report,
          "the delivered report explains which training checks do not apply")

    # ---- audit false-positive & scoping regressions ----------------------
    pct_led = L.Ledger()
    e_pct = pct_led.add(kind="config_value", name="data.train", value=0.8,
                        source_file="c.yaml", source_locator="c.yaml#/data/train")
    check(not A.audit_numbers(f"We use 80% for training [{e_pct}].", pct_led.rows)[0],
          "80% backed by 0.8 passes numeric audit")
    ord_f, _ = A.audit_numbers("第 1 步执行预处理，包含 3 个阶段。", [])
    check(ord_f and all(f["kind"] == "ordinal_or_label" for f in ord_f),
          "Chinese ordinal labels are non-blocking ordinal_or_label")
    drv_f, _ = A.audit_numbers(f"Effective batch size is 128 [DERIVED from {e_pct}].", pct_led.rows)
    check(drv_f and all(f["kind"] == "derived_number" for f in drv_f),
          "[DERIVED] values are non-blocking derived_number")
    id_f, _ = A.audit_numbers("We compare ResNet-50, Llama-3, and GPT-4 (Smith et al., 2024).", [])
    check(not id_f, "hyphenated model IDs and author-year citations do not block", repr(id_f))
    lim_bad = "If data exists, we train.\n\n## Limitations\n\nLimitations exist; future work will explore more."
    check(not A.audit_limitations(lim_bad)["ok"],
          "audit_limitations rejects boilerplate even when Methods has 'if'")

    # ---- JSON-Schema contract, FIELD_RULES, native keys, --only-contract, CWD ----
    import emit_outputs as E  # noqa: E402
    from scan_case import add_code_rows, read_case  # noqa: E402

    rule_map = {
        "experimental_parameters": ("deliverable", "params"),
        "methods_evidence_map": ("deliverable", "evidence"),
        "reproducibility_checklist": ("deliverable", "repro"),
        "实验参数表": ("deliverable", "params"),
        "实验待确认清单": ("deliverable", "questions"),
        "方法可复现性清单": ("deliverable", "repro"),
        "sources": ("native", "sources"),
        "status": ("native", "status"),
    }
    for k, expected in rule_map.items():
        got = E.resolve_field(k, "")
        check(got == expected, "resolve_field(%r) == %r (got %r)" % (k, expected, got))

    schema_in = os.path.join(base, "schema_in")
    schema_work = os.path.join(base, "schema_work")
    schema_out = os.path.join(base, "schema_out")
    L.ensure_dir(os.path.join(schema_in, "materials"))
    L.write_text(os.path.join(schema_in, "case.yaml"),
                 "case_id: YAML-001\n"
                 "deliverable_language: en\n"
                 "audience: computational chemists\n"
                 "discipline: molecular dynamics\n"
                 "output_contract:\n"
                 "  type: object\n"
                 "  required:\n"
                 "    - methods_section\n"
                 "    - experimental_parameters\n"
                 "    - sources\n"
                 "  properties:\n"
                 "    methods_section:\n"
                 "      type: string\n"
                 "    experimental_parameters:\n"
                 "      type: string\n"
                 "    sources:\n"
                 "      type: array\n")
    L.write_text(os.path.join(schema_in, "task.md"), "请根据材料撰写英文方法章节。\n")
    L.write_text(os.path.join(schema_in, "materials", "cfg.yaml"),
                 "train:\n  learning_rate: 3e-4 # inline comment\n  seeds:\n    - 42\n    - 43\n")
    L.write_text(os.path.join(schema_in, "materials", "runs.jsonl"),
                 '{"learning_rate": 0.0003, "batch_size": 32}\n')
    L.write_text(os.path.join(schema_in, "materials", "metrics.csv"),
                 "learning_rate,batch_size,note\n0.0003,32,baseline\n")
    L.write_text(os.path.join(schema_in, "materials", "cli.py"),
                 'p.add_argument("--epochs", help="total epochs (e.g. 10)", default=50)\n')
    docx_path = os.path.join(schema_in, "materials", "notes.docx")
    with zipfile.ZipFile(docx_path, "w") as zf:
        zf.writestr("word/document.xml",
                    '<?xml version="1.0" encoding="UTF-8"?>'
                    '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
                    '<w:body><w:p><w:r><w:t>Dataset PolymerDoc v2.0 has 500 samples.</w:t></w:r></w:p></w:body>'
                    '</w:document>')
    xlsx_path = os.path.join(schema_in, "materials", "hyperparams.xlsx")
    with zipfile.ZipFile(xlsx_path, "w") as zf:
        zf.writestr("xl/sharedStrings.xml",
                    '<?xml version="1.0" encoding="UTF-8"?>'
                    '<sst xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
                    '<si><t>dropout</t></si><si><t>0.25</t></si></sst>')
        zf.writestr("xl/worksheets/sheet1.xml",
                    '<?xml version="1.0" encoding="UTF-8"?>'
                    '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
                    '<sheetData>'
                    '<row r="1"><c r="A1" t="s"><v>0</v></c></row>'
                    '<row r="2"><c r="A2" t="s"><v>1</v></c></row>'
                    '</sheetData></worksheet>')

    # Run from `base` (NOT SKILL_ROOT) to prove CWD independence
    step("scan schema/multiformat case from external cwd", [os.path.join(HERE, "scan_case.py"),
         "--input", schema_in, "--work", schema_work], base)
    sc_contract = load(os.path.join(schema_work, "contract.json"))
    check(sc_contract["deliverable_language"] == "en"
          and sc_contract["audience"] == "computational chemists"
          and sc_contract["discipline"] == "molecular dynamics"
          and list(sc_contract["output_contract"]) == ["methods_section", "experimental_parameters", "sources"],
          "case.yaml metadata precedence and JSON-Schema output_contract parse cleanly",
          repr(sc_contract))
    sc_rows = load(os.path.join(schema_work, "evidence.json"))["rows"]
    check(any(r["name"] == "train.learning_rate" and r["display"] == "0.0003" for r in sc_rows),
          "YAML inline comment is stripped")
    check(any(r["name"] == "train.seeds.0" and r["display"] == "42" for r in sc_rows),
          "YAML block list items are parsed")
    check(any(r["source_file"].endswith("runs.jsonl") and r["method"] == "jsonl" for r in sc_rows),
          "JSONL config is parsed")
    check(any(r["source_file"].endswith("metrics.csv") and r["method"] == "csv_cell" and r["display"] == "32" for r in sc_rows),
          "CSV numeric cell is extracted")
    check(any(r["name"] == "epochs" and r["display"] == "50" for r in sc_rows),
          "add_argument with nested parens in help= is parsed")
    check(any(r["source_file"].endswith("notes.docx") for r in sc_rows),
          "docx text is extracted without external deps")
    check(any(r["source_file"].endswith("hyperparams.xlsx") and r["display"] == "0.25" for r in sc_rows),
          "xlsx cell is extracted without external deps")

    lr_eid = next(r["eid"] for r in sc_rows if r["name"] == "train.learning_rate")
    L.write_text(os.path.join(schema_work, "draft.md"),
                 f"# Methods\n\nWe used learning rate 0.0003 [{lr_eid}].\n")
    step("audit schema case from external cwd", [os.path.join(HERE, "audit_draft.py"),
         "--draft", os.path.join(schema_work, "draft.md"), "--work", schema_work], base)
    step("emit --only-contract from external cwd", [os.path.join(HERE, "emit_outputs.py"),
         "--input", schema_in, "--work", schema_work, "--out", schema_out, "--only-contract"], base)
    out_files = sorted(os.listdir(schema_out))
    check(out_files == ["result.json"], "--only-contract writes only result.json (got %r)" % out_files)
    sc_res = load(os.path.join(schema_out, "result.json"))
    check(sc_res["status"] == "success", "cited schema case status is success (got %r: %s)"
          % (sc_res["status"], sc_res.get("status_detail", "")))
    check(all(k in sc_res and sc_res[k] is not None for k in ("methods_section", "experimental_parameters", "sources")),
          "top-level JSON-Schema contract fields and native sources are populated")

    # ---- post-reproduction regressions: prose decimals, CIFAR, same-file, wet-lab, add_evidence ----
    from scan_case import add_dataset_rows, add_prose_rows  # noqa: E402
    prose_led = L.Ledger()
    add_prose_rows(prose_led, os.path.join(base, "paper.md"),
                   "We used Adam with β₁ = 0.9 and dropout Pdrop = 0.1 (p < 0.05).\n", [base])
    check(any("0.9" in r["display"] and "0.1" in r["display"] for r in prose_led.rows),
          "STMT_RE preserves decimals without truncating at 0.")
    ds_led = L.Ledger()
    add_dataset_rows(ds_led, os.path.join(base, "paper.md"),
                     "We test on CIFAR-10/100 using 11 frames for visualization.\n", [base])
    check(not any(r["name"] in ("split_ratio", "num_samples") for r in ds_led.rows),
          "CIFAR-10/100 and '11 frames' do not false-trigger split_ratio/num_samples",
          repr(ds_led.rows))
    same_led = L.Ledger()
    same_led.add(kind="paper_statement", name="lr", value="1e-3", source_file="paper.md", source_locator="paper.md:10")
    same_led.add(kind="paper_statement", name="lr", value="1e-4", source_file="paper.md", source_locator="paper.md:20")
    same_conf, _ = same_led.mark_conflicts()
    check(not same_conf and len(same_led.same_file_variants) == 1,
          "same-file multi-condition values stay non-blocking same_file_variants")

    # Experimental wet-lab Chinese case + vertical CSV + add_evidence.py + limitations route
    chem_in = os.path.join(base, "chem_in")
    chem_work = os.path.join(base, "chem_work")
    chem_out = os.path.join(base, "chem_out")
    L.ensure_dir(os.path.join(chem_in, "materials"))
    L.write_json(os.path.join(chem_in, "case.json"), {
        "case_id": "CHEM-TEST-01",
        "deliverable_language": "zh",
        "discipline": "chemical engineering",
        "output_contract": ["methods_section", "parameter_table", "limitations_and_gaps", "open_questions"],
    })
    L.write_text(os.path.join(chem_in, "task.md"), "请根据化学工程实验材料撰写方法与实验章节。\n")
    L.write_text(os.path.join(chem_in, "materials", "protocol.md"),
                 "称取 2.5 g 硝酸铜（分析纯，99.0%）溶于 100 mL 去离子水，配制 0.1 mol/L 前驱体溶液。\n"
                 "调节 pH = 7.4，在 80 °C 下搅拌 6 h，450 °C 煅烧 4 h，反应温度 260 °C，压力 2.0 MPa，空速 12000 h^-1。\n"
                 "对照组为商业 Cu/ZnO/Al2O3 催化剂，在相同温度下重复 3 次独立实验（p < 0.05）。\n"
                 "表征采用 Bruker D8 Advance XRD（40 kV，40 mA）和 Micromeritics ASAP 2460 测定 BET。\n")
    L.write_text(os.path.join(chem_in, "materials", "lab_log.txt"),
                 "2026-04-10 实际煅烧温度=500 °C\n2026-04-11 反应温度=260 °C 重复次数=3\n")
    L.write_text(os.path.join(chem_in, "materials", "conditions.csv"),
                 "参数,数值,单位,说明\n煅烧温度,450,°C,马弗炉\n反应压力,2.0,MPa,固定床\n")
    step("scan experimental wet-lab case", [os.path.join(HERE, "scan_case.py"),
         "--input", chem_in, "--work", chem_work], base)
    chem_conflicts = load(os.path.join(chem_work, "conflicts.json"))
    check(chem_conflicts["count"] == 1 and "煅烧温度" in chem_conflicts["conflicts"][0]["parameter"],
          "vertical CSV 煅烧温度=450 conflicts with lab_log 实际煅烧温度=500",
          repr(chem_conflicts))
    chem_rows = load(os.path.join(chem_work, "evidence.json"))["rows"]
    check(any(r["name"] == "ph" and r["display"] == "7.4" for r in chem_rows)
          and any(r["name"] == "pressure" and r["display"] == "2.0" for r in chem_rows)
          and any(r["name"] == "significance_level" and r["display"] == "0.05" for r in chem_rows),
          "physical measurements (pH, pressure, p-value) are extracted")

    # Test add_evidence.py positive and negative verification
    step("add_evidence appends verified fact", [os.path.join(HERE, "add_evidence.py"),
         "--input", chem_in, "--work", chem_work, "--file", "materials/protocol.md",
         "--line", "2", "--name", "calcination_temp_check", "--value", "450", "--unit", "°C"], base)
    bad_add = run([os.path.join(HERE, "add_evidence.py"),
                   "--input", chem_in, "--work", chem_work, "--file", "materials/protocol.md",
                   "--line", "2", "--name", "fake_temp", "--value", "9999"], base)
    check(bad_add.returncode == 1, "add_evidence rejects fabricated value not in source line")

    chem_rows = load(os.path.join(chem_work, "evidence.json"))["rows"]
    by_nv = {(r["name"], r["display"]): "[%s]" % r["eid"] for r in chem_rows}
    c_draft = (
        "# 方法与实验\n\n"
        "称取 2.5 g {mass} 硝酸铜（99.0% {purity}）溶于 100 mL {vol} 去离子水，配制 0.1 mol/L {conc} 前驱体溶液，"
        "调节 pH = 7.4 {ph}，在 80 °C {t80} 下搅拌 6 h {d6}。方案煅烧温度为 450 °C {t450}，记录为 500 °C {t500}，保温 4 h {d4}。"
        "在固定床反应器中于 260 °C {t260}、2.0 MPa {p20}、12000 h^-1 {ghsv} 评价，以商业 Cu/ZnO/Al2O3 为对照组 {ctrl}，"
        "在相同温度下重复 3 次独立实验 {rep}（p < 0.05 {sig}）。采用 XRD {xrd}（40 kV {kv}，40 mA {ma}）和 Micromeritics ASAP 2460 测定 BET {bet}。\n\n"
        "## 局限性\n\n当原料含硫或温度超过 500 °C {t500} 时催化剂失活，本方法仅适用于无硫体系。\n"
    ).format(
        mass=by_nv[("mass", "2.5")],
        purity=by_nv[("purity", "99.0%")],
        vol=by_nv[("volume", "100")],
        conc=by_nv[("concentration", "0.1")],
        ph=by_nv[("ph", "7.4")],
        t80=by_nv[("temperature", "80")],
        d6=by_nv[("duration", "6")],
        t450=by_nv[("煅烧温度", "450")],
        t500=by_nv[("实际煅烧温度", "500")],
        d4=by_nv[("duration", "4")],
        t260=by_nv[("temperature", "260")],
        p20=by_nv[("pressure", "2.0")],
        ghsv=by_nv[("flow_rate", "12000")],
        ctrl="[%s]" % next(r["eid"] for r in chem_rows if r["name"] == "baseline_statement"),
        rep=by_nv[("重复次数", "3")],
        sig=by_nv[("significance_level", "0.05")],
        xrd=by_nv[("instrument", "XRD")],
        kv=by_nv[("voltage", "40")],
        ma=by_nv[("current", "40")],
        bet=by_nv[("instrument", "BET")],
    )
    L.write_text(os.path.join(chem_work, "draft.md"), c_draft)
    step("strict audit passes on cited wet-lab draft", [os.path.join(HERE, "audit_draft.py"),
         "--draft", os.path.join(chem_work, "draft.md"), "--work", chem_work, "--strict"], base)
    chem_audit = load(os.path.join(chem_work, "audit.json"))
    check(chem_audit["counts"]["unsourced_numbers"] == 0
          and chem_audit["coverage"]["steps"]["status"] == "complete"
          and "not_applicable" in chem_audit["coverage"]["setup"]
          and chem_audit["limitations"]["ok"],
          "wet-lab audit passes with zero unsourced numbers and experimental coverage",
          repr(chem_audit))
    step("emit wet-lab case", [os.path.join(HERE, "emit_outputs.py"),
         "--input", chem_in, "--work", chem_work, "--out", chem_out], base)
    chem_res = load(os.path.join(chem_out, "result.json"))
    check(chem_res["status"] == "success"
          and chem_res["field_manifest"]["limitations_and_gaps"]["deliverable"] == "limitations"
          and "催化剂失活" in chem_res["limitations_and_gaps"],
          "limitations_and_gaps resolves to limitations deliverable")

    # ---- precision regressions: bibliography guard, dropout vs p-value, baseline_version, table dedupe ----
    from scan_case import _body_without_references, add_measurement_rows, add_raw_line_rows  # noqa: E402
    bib_text = (
        "We trained for 50 epochs.\n\n"
        "## References\n\n"
        "[40] Author. Title. In ACL (Volume 1: Long Papers), volume 46, 2013.\n"
    )
    cleaned_bib = _body_without_references(bib_text)
    bib_led = L.Ledger()
    add_raw_line_rows(bib_led, os.path.join(base, "paper.md"), cleaned_bib, [base])
    add_measurement_rows(bib_led, os.path.join(base, "paper.md"), cleaned_bib, [base])
    check(not any(r["name"].lower() == "volume" for r in bib_led.rows),
          "bibliography Volume 1 / volume 46 is not extracted as volume (mL)", repr(bib_led.rows))

    drop_led = L.Ledger()
    add_measurement_rows(drop_led, os.path.join(base, "paper.md"),
                         "We use dropout with p = 0.5 and t-test (p < 0.05).\n", [base])
    check(any(r["name"] == "dropout" and r["display"] == "0.5" for r in drop_led.rows)
          and not any(r["name"] == "significance_level" and r["display"] == "0.5" for r in drop_led.rows)
          and any(r["name"] == "significance_level" and r["display"] == "0.05" for r in drop_led.rows),
          "dropout with p = 0.5 is classified as dropout, not significance_level", repr(drop_led.rows))

    bv_led = L.Ledger()
    add_dataset_rows(bv_led, os.path.join(base, "paper.md"),
                     "Our baseline achieved 27.1 on dev, while GNN-baseline v0.9 scored 25.0.\n", [base])
    bvers = [r["display"] for r in bv_led.rows if r["name"] == "baseline_version"]
    check(bvers == ["v0.9"], "metric 27.1 is not misclassified as baseline_version (got %r)" % bvers)

    with open(os.path.join(out, "parameter_table.md"), encoding="utf-8") as f:
        ex_ptable = f.read()
    check("`Split`" not in ex_ptable
          and "`lr`" not in ex_ptable
          and "| `A100` |" not in ex_ptable
          and "| `model.hidden_dim` | `256` | 1 | model |" in ex_ptable,
          "example parameter_table dedupes lr/A100, drops Split=8000, and routes model.hidden_dim to model",
          ex_ptable)

    # ---- resource budget & preflight extension allowlist ----------------
    test_harbor_delivery(base)
    test_compound_claims(base)
    allowed_ext = {".md", ".py", ".json", ".yaml", ".yml", ".txt", ".csv", ".tsv", ".sh"}
    limits = {"max_files": 50, "max_file_bytes": 500 * 1024, "max_total_bytes": 2 * 1024 * 1024}
    EXCLUDE_DIRS = {"work_test", "out_test", "selftest_out", ".mew-selftest", ".git", "__pycache__"}
    text_files = []
    bad_ext = []
    for root, dirs, files in os.walk(SKILL_ROOT):
        dirs[:] = [d for d in dirs if d not in EXCLUDE_DIRS]
        for name in files:
            p = os.path.join(root, name)
            rel = os.path.relpath(p, SKILL_ROOT).replace(os.sep, "/")
            ext = os.path.splitext(name)[1].lower()
            if ext not in allowed_ext:
                bad_ext.append(rel)
            with open(p, "rb") as f:
                head = f.read(8192)
            if b"\x00" in head:
                continue
            text_files.append((rel, os.path.getsize(p)))
    check(not bad_ext, "all skill resources use preflight-allowed extensions", repr(bad_ext))
    total = sum(s for _, s in text_files)
    check(len(text_files) <= limits["max_files"],
          "skill ships %d text files (limit %d)" % (len(text_files), limits["max_files"]))
    biggest = max(text_files, key=lambda t: t[1])
    check(biggest[1] <= limits["max_file_bytes"],
          "largest file is %s at %d bytes (limit %d)" % (biggest[0], biggest[1], limits["max_file_bytes"]))
    check(total <= limits["max_total_bytes"],
          "total text payload is %d bytes (limit %d)" % (total, limits["max_total_bytes"]))

    skill_md = os.path.join(SKILL_ROOT, "SKILL.md")
    check(os.path.isfile(skill_md), "SKILL.md exists")
    with open(skill_md, encoding="utf-8") as f:
        head = f.read(2000)
    check(head.startswith("---"), "SKILL.md starts with YAML frontmatter")
    front = head.split("---", 2)[1] if head.count("---") >= 2 else ""
    check("name:" in front and "description:" in front,
          "SKILL.md frontmatter declares name and description")

    print("\nSELFTEST OK - %d text files, %d bytes total" % (len(text_files), total))
    return 0


def test_compound_claims(base):
    import audit_draft as A
    import mew_lib as L
    import scan_case as S

    source = os.path.join(base, "claim_source")
    L.write_text(os.path.join(source, "reagents.md"), "Reagent A (≥98%)\nReagent B (99.8%)\n")
    ledger = L.Ledger()
    for name, value, kind, file, line in (
        ("purity_A", "98", "paper_statement", "reagents.md", 1),
        ("reagent", "Reagent B (99.8%)", "paper_statement", "reagents.md", 2),
        ("movingWall_velocity", "uniform (1 0 0)", "config_value", "0/U", 25),
    ):
        ledger.add(kind=kind, name=name, value=value, unit="%" if name == "purity_A" else "",
                   source_file=file, source_locator="%s:%d" % (file, line))
    purities = A.purity_values(ledger.rows, source, base)
    good = "Reagent A (≥98%) [E0001], reagent B (99.8%) [E0002].\n\n"
    good += "速度固定为 (1, 0, 0) m/s [E0003]。沿 x 轴的速度为 1 m/s [E0003]。"
    check(not A.audit_numbers(good, ledger.rows, purities)[0],
          "correct cited purity bounds, vectors and axis components pass")
    changed = ["Reagent A (98%) [E0001].", "Reagent B (≥99.8%) [E0002].",
               "Reagent A (≥98%) [E0002], reagent B (99.8%) [E0001].",
               "速度固定为 (0 0 1) m/s [E0003]。", "沿 z 轴的速度为 1 m/s [E0003]。"]
    for draft in changed:
        findings, _ = A.audit_numbers(draft, ledger.rows, purities)
        check(any(f["kind"] == "composite_citation_mismatch" for f in findings),
              "an altered purity citation, bound or axis remains blocked", draft)
    question = "**TO-CONFIRM [repro] — Replicates.** Were 31 runs attempted? The report covered 47 runs."
    findings, _ = A.audit_numbers(A.exempt_questions(question), [])
    check([f["text"] for f in findings] == ["47"], "questions stay open while numeric assertions are audited")
    contract, _ = S.read_case(None, "按 OpenFOAM 顶盖驱动方腔的字典写出数值方法和边界条件。")
    content = "数值方法采用有限体积求解。给出初始条件和边界条件。"
    coverage = A.audit_coverage(content, simulation=L.is_simulation(contract))
    check(coverage["datasets"]["status"] == "complete" and coverage["datasets"]["not_applicable"],
          "numerical cases report their input conditions without requiring dataset splits")


def test_harbor_delivery(base):
    """Exercise installed entry points and failures that must leave a result."""
    import contextlib
    import io
    from unittest.mock import patch
    import emit_outputs as E
    import mew_lib as L
    import run_case as R

    work = os.path.join(base, "runner_work")
    out = os.path.join(base, "runner_out")
    args = ["--input", EXAMPLE_INPUT, "--work", work, "--out", out, "--docx", "none"]
    result_path = os.path.join(out, "result.json")

    def fail_scan(_args):
        initial = load(result_path)
        assert initial["case_id"] == "EXAMPLE-0001"
        assert set(initial["outputs"]) == set(load(os.path.join(EXAMPLE_INPUT, "case.json"))["output_contract"])
        assert initial["status"] == "partial" and not initial["sources"]
        raise RuntimeError("injected material parser failure")

    with patch.object(R.S, "main", side_effect=fail_scan), contextlib.redirect_stderr(io.StringIO()):
        rc = R.main(["--stage", "prepare", *args])
    failed = load(result_path)
    check(rc == 2 and failed["execution"]["stage"] == "scan"
          and failed["execution"]["completed_stages"] == ["initialize"]
          and "injected material parser failure" in failed["execution"]["issues"][0]["message"],
          "a scan failure leaves the actual case checkpoint and failed stage")
    step("retry preparation through the installed entry point",
         [os.path.join(HERE, "run_case.py"), "--stage", "prepare", *args], base)
    shutil.copyfile(EXAMPLE_DRAFT, os.path.join(work, "draft.md"))
    step("finalize the case from an external cwd",
         [os.path.join(HERE, "run_case.py"), "--stage", "finalize", *args], base)
    result = load(result_path)
    check(result["status"] == "success" and os.path.isfile(os.path.join(out, "audit.json"))
          and result["execution"]["completed_stages"][-2:] == ["emit", "validate"],
          "final delivery contains its audit and validated artifacts")
    manifest = load(os.path.join(out, "manifest.json"))
    check(all(L.sha256_file(os.path.join(out, f["path"])) == f["sha256"] for f in manifest["files"]),
          "manifest hashes match the finalized delivery")

    # A formerly valid audit must not approve a changed draft or ledger.
    L.write_text(os.path.join(work, "draft.md"), L.read_text(EXAMPLE_DRAFT) + FABRICATED)
    step("validate rejects a draft changed after delivery",
         [os.path.join(HERE, "run_case.py"), "--stage", "validate", *args], base, expect_code=1)
    check(any(item["kind"] == "stale_audit" for item in load(result_path)["execution"]["issues"]),
          "validation detects the stale delivered draft")
    step("emit after the audited draft changed",
         [os.path.join(HERE, "emit_outputs.py"), *args], base)
    stale = load(result_path)
    check(stale["status"] == "partial"
          and any(item["kind"] == "stale_audit" for item in stale["execution"]["issues"]),
          "a changed draft invalidates its previous audit")
    step("finalize a blocked draft and deliver its diagnostics",
         [os.path.join(HERE, "run_case.py"), "--stage", "finalize", *args], base, expect_code=1)
    blocked = load(result_path)
    check(blocked["status"] == "partial" and os.path.isfile(os.path.join(out, "audit.json"))
          and any(item["kind"] == "audit_blocked" for item in blocked["execution"]["issues"]),
          "blocking audit findings still reach result.json and the delivered report")
    shutil.copyfile(EXAMPLE_DRAFT, os.path.join(work, "draft.md"))
    step("finalize a corrected draft", [os.path.join(HERE, "run_case.py"),
         "--stage", "finalize", *args], base)
    evidence = load(os.path.join(work, "evidence.json"))
    evidence["rows"][0]["note"] = "new source review after the audit"
    L.write_json(os.path.join(work, "evidence.json"), evidence)
    step("validate rejects evidence changed after delivery",
         [os.path.join(HERE, "run_case.py"), "--stage", "validate", *args], base, expect_code=1)
    check(any(item["kind"] == "stale_audit" for item in load(result_path)["execution"]["issues"]),
          "validation detects the stale delivered evidence")
    step("emit after the ledger changed", [os.path.join(HERE, "emit_outputs.py"), *args], base)
    check(load(result_path)["status"] == "partial", "a changed ledger also invalidates the audit")
    step("reaudit the updated ledger", [os.path.join(HERE, "run_case.py"),
         "--stage", "finalize", *args], base)
    with open(os.path.join(out, "parameter_table.md"), "a", encoding="utf-8") as file:
        file.write("\nchanged after delivery\n")
    step("validate a tampered artifact", [os.path.join(HERE, "run_case.py"),
         "--stage", "validate", *args], base, expect_code=1)
    check(any(item["kind"] == "changed_artifact" for item in load(result_path)["execution"]["issues"]),
          "delivery validation detects content changes")
    os.remove(os.path.join(out, "parameter_table.md"))
    step("validate a missing attachment", [os.path.join(HERE, "run_case.py"),
         "--stage", "validate", *args], base, expect_code=1)
    check(load(result_path)["status"] == "partial"
          and any(item["kind"] == "missing_artifact" for item in load(result_path)["execution"]["issues"]),
          "missing attachments keep the delivery partial")
    step("restore the delivery after artifact failure", [os.path.join(HERE, "run_case.py"),
         "--stage", "finalize", *args], base)
    result = load(result_path)
    del result["methods_section"]
    E.save_result(out, result)
    step("validate a missing top-level contract field", [os.path.join(HERE, "run_case.py"),
         "--stage", "validate", *args], base, expect_code=1)
    check(any(item.get("field") == "methods_section" for item in load(result_path)["execution"]["issues"]),
          "a missing required field is identified by name")

    # Before scanning, the emitter can read JSON-Schema contracts from case controls.
    schema_input = os.path.join(base, "bootstrap_input")
    L.write_json(os.path.join(schema_input, "case.json"), {
        "case_id": "BOOTSTRAP", "output_contract": {"type": "object", "properties": {
            "methods_section": {"type": "string"}, "status": {"type": "string"}},
            "required": ["methods_section", "status"]},
    })
    step("emit a checkpoint before any scan", [os.path.join(HERE, "emit_outputs.py"),
         "--input", schema_input, "--work", os.path.join(base, "bootstrap_work"),
         "--out", os.path.join(base, "bootstrap_out"), "--checkpoint"], base)
    boot = load(os.path.join(base, "bootstrap_out", "result.json"))
    check(boot["case_id"] == "BOOTSTRAP" and "methods_section" in boot["outputs"]
          and boot["outputs"]["status"] == boot["status"] == "partial",
          "initial checkpoints carry actual contract keys and native status")


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Failed as exc:
        print("\nSELFTEST FAILED: %s" % exc, file=sys.stderr)
        sys.exit(1)
