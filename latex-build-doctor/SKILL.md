---
name: latex-build-doctor
description: 排版与编译 LaTeX 稿件，处理公式对齐、宽表和跨页表格、期刊或学位模板迁移、交叉引用及编译错误。交付可编辑源码、PDF、可回放补丁、逐项证据和独立复编记录。
---

# LaTeX 写作与编译

令 `SKILL_DIR` 为本文件目录，从任意工作目录调用 `python3 "$SKILL_DIR/scripts/doctor.py"`。Windows 可用 `python`。评测按题面预算执行，当前为 64 次模型请求、900 秒、单次回复含推理最多 16384 tokens。约 48 次请求时转入最终核验，先保存可用产物。模型请求预算与脚本的编译秒数预算分别计算。

## 选择路径

先读任务、`case.json.output_contract` 和目标模板。确认原工程与目标文件，在工作目录建立编辑副本，保留原工程作 `--baseline`。

- **已有编译失败**，先跑一次 `doctor.py --input /input --out /app/output --work /app/work --budget 120`，读取 `brief.json` 中的首要错误，再编辑 `fixed/` 的独立副本。按需读取 [错误目录](references/error-catalog.md) 或 [补丁策略](references/repair-policy.md)。
- **已能编译的排版或模板任务**，直接读取相关源码、模板示例和任务材料，在副本中完成修改，最后统一编译。原稿快照足以用来生成 diff。
- **从 PDF 或实验材料新建稿件、多篇共同交付**，按 [资料写作与证据核对](references/manuscript-workflow.md) 先建证据清单，再写正文。逐篇提取任务配额，共用整轮预算。环境准备使用运行器提供的工具路径，先验证中文最小样例。
- 每轮把相关源码、任务缺项与编译摘要成批查看。先看 `brief.json`，需要证据时按文件和行号读取对应日志片段。

## 修改与编译

依照 [写作与验收](references/writing-workflow.md) 完成公式、表格和模板要求。保留符号、数值、单位、作者材料和引用键，查找已有依赖后明确记录真正缺失的资源。修改完成后写 `output_plan.json`，其中 `fields` 按契约提供内容，`requirements` 逐项列要求和对应源码证据。

```bash
python3 "$SKILL_DIR/scripts/doctor.py" --input /input --project /app/work/edited \
  --baseline /input/paper --out /app/output --work /app/work --max-iter 0 \
  --output-plan /app/work/output_plan.json
```

`--baseline` 指向实际原工程根目录，例如 `/input/paper`。默认渲染全文，也可用 `--preview-pages 2,4-6` 指定受影响页。检查 `brief.json` 给出的错误、缺项和页面路径。编译失败时根据根因修改相关对象，再编译验证。

## 完成交付

查看受影响页面，核对公式及正文引用、表中各行与注释、跨页表头、模板首页。将实际检查结果和当前 PDF 哈希写入计划的 `page_reviews`。然后从导出的源码干净复编一次。

资料写作任务在计划中提供 `manuscript` 检查配置。定稿前运行 `scripts/manuscript.py`，核对正文实际引用和材料配额，并回原页核实比较条件、引文支撑和更正范围。未核实的主张保留未完成状态，依据检查结果修正文稿和引用后再编译。多工程交付汇总各工程的编译、页面、证据与事实检查状态。

```bash
python3 "$SKILL_DIR/scripts/delivery.py" --out /app/output \
  --plan /app/work/output_plan.json --verify-rebuild
```

最终核对 `brief.json`，修完任务和契约错误。未完成项明确标为 pending 或 blocked 并写原因。交付源码、PDF、结果 JSON、报告、可回放 diff、构建日志和复编记录，按用户与契约要求选择范围。[结果契约](references/result-contract.md) 和 [构建配方](references/build-recipes.md) 提供细节。

技能维护时运行 `selftest.py`，实编回归加 `--real-tex`，`check_package.py` 检查提交资源。
