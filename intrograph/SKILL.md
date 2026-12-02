---
name: intrograph
description: 基于提供的稿件与文献起草、局部改写或核对论文引言和相关工作，组织文献比较、推导研究空白、核实贡献和引用。
---

# 引言与相关工作

```bash
python -B "$SKILL_DIR/scripts/run_case.py" --input /input --work /app/work --out /app/output --stage plan
```

将 `SKILL_DIR` 设为本文件所在目录，替换示例路径。看 `work/intake.json`，确认主稿、改动范围、语言、篇幅、引文格式及题面必交文件。按 `draft.template.md` 的分部标记填写 `work/draft.md`。需要提纲时查[起草提示](references/drafting.md)，需要找候选文献时看 `coverage_candidates.json`。

成稿后运行 `--stage audit`，按 `work/review.template.json` 填 `work/review.json`。逐条核对机制、空白和贡献。对照写清共同对象及各路线条件所约束的结论。本文的版本与读数定位主稿；架构、前人预测和优先权分句引用，转述标明作品及载体。没有直接依据时，把“前人未做过”改成本文要验证的问题。回查原页、摘录、适用条件、单位和误差。

运行 `--stage finalize`。查看 `result.json` 的主交付、篇幅和未决项。沿正文和证据表的最终编号核对书目作品、年份及 `source-map.json`。按题面交付。若已有规划且只改正文，直接更新 `work/draft.md`，运行 audit，按新模板更新 `work/review.json`，将每条变动事实的成稿原句逐字粘贴到 `claim`，将支持它的来源原文短摘录粘贴到同条 `source.excerpt`，另填页码、图表或段落定位，再 finalize。重新 plan 会把结果状态写回 partial。

按需查[复核字段、PDF 和交付](references/review.md)、[账本](references/ledgers.md)或[引用格式](references/citation-formats.md)。维护用[交接](docs/state/HANDOFF.md)与[回归验收](docs/state/VALIDATE.md)。
