---
name: latex-build-doctor
description: 排版与编译 LaTeX 稿件，处理公式对齐、宽表和跨页表格、期刊或学位模板迁移、交叉引用，以及引擎、宏包、字体、BibTeX 或 Biber 编译错误。可交付经验证的源码、PDF、诊断和复编记录。
---

# LaTeX 写作与编译

先读用户任务和实际源码。评测任务另读 `/input/task.md` 与 `/input/case.json`（如果存在），按 `output_contract` 交付。令 `SKILL_DIR` 为本 `SKILL.md` 所在目录（评测环境通常为 `/skills/weekly-skill`），始终使用 `python3 "$SKILL_DIR/scripts/doctor.py"`（Windows 上可用 `python`），不要假设当前工作目录是 `SKILL_DIR`。在 64 次模型请求 / 900 秒 / 单次 ≤16384 tokens 预算内操作。

| 任务 | 操作 |
|---|---|
| 编译失败或需要诊断 | 先跑 `doctor.py` 产出基线与 `/app/output/result.json` 检查点，先看 `report.md`、首个有源码证据的根因与对应日志。疑难错误见 [错误目录](references/error-catalog.md) 和 [补丁策略](references/repair-policy.md)。 |
| 排公式、调表格、迁模板 | 先跑一轮基线拿到 `fixed/` 与 `result.json`；再把 `fixed/` 复制到 `/app/work/edited` 局部编辑，遵循 [写作与排版](references/writing-workflow.md)；最后用 `--project /app/work/edited --baseline <原工程目录> --max-iter 0` 复编、出 diff 并回写 `/app/output`。 |
| 只需验证编辑结果 | 运行 `doctor.py --max-iter 0` 校验并刷新交付目录。引擎、文献与复编见 [构建配方](references/build-recipes.md)。 |

## 编译、手工编辑与验证

```bash
# 1) 基线诊断与自动修复（评测环境首轮早落盘，建议限制首轮预算）
python3 "$SKILL_DIR/scripts/doctor.py" --input /input --out /app/output --work /app/work --budget 180

# 2) 若需手工调公式/表格/迁移模板或补充自定义 output_contract 字段（写入 /app/work/output_plan.json）：
python3 "$SKILL_DIR/scripts/doctor.py" --input /input --project /app/work/edited \
  --baseline /input --out /app/output --work /app/work --max-iter 0 \
  --output-plan /app/work/output_plan.json
```

- 普通工程通过 `--project` 指向源码目录，并把 `--out` 和 `--work` 指向独立目录；若原工程位于 `/input/paper` 等子目录，`--baseline` 指向对应原始目录（可从基线 `result.json` 的 `project.root` 确认），以确保 `fixes/changes.diff` 和 `integrity` 反映相对原稿的全部改动。
- 自动修复限于有源文件或日志证据的声明、定界符和转义。每个候选在新副本里重编验证；超时、缺日志或未消除目标错误时回滚到原字节。
- 缺类、字体、图片、引用条目或模板必填字段时，查验已有材料与 `kpsewhich` 后记录具体缺项与位置，放入 `human_review`。保留作者表述、公式含义、表中数值与引用键；不引入 `\resizebox`、`\sloppy`、`\iffalse` 或删除 `\cite`/`\label`。
- 只做源码静态检查可用 `--no-build`。缺所选引擎时交付静态诊断并置 `status: partial`。成功 PDF 必须来自本轮编译，检查受影响 `preview/` 页面中的表格溢出、公式编号与交叉引用。

## 交付

评测任务按 [结果契约](references/result-contract.md) 在 `/app/output` 交付 `result.json`（覆盖 `output_contract` 全部字段，未覆盖项按规范标明或写入 `output_plan.json`）、`report.md`、`fixed/`、`fixes/`、`build/`、`repro/` 与实编 PDF。交付包根目录下运行 `python3 repro/build.py`（或 `bash repro/build.sh`）可在干净副本中复编 `fixed/`。

维护技能时运行 `python -B "$SKILL_DIR/scripts/selftest.py"`；有真实 TeX 时加 `--real-tex`，并用 `python -B "$SKILL_DIR/scripts/check_package.py"` 检查包限制。
