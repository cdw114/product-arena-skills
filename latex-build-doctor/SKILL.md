---
name: latex-build-doctor
description: 修复、排版或迁移 LaTeX 工程，从材料写稿，交付可复编源码、PDF 和改动证据。
---

# LaTeX 写作与编译

读题面，在案例目录运行（`S` 为 Skill 路径）。题定编号、PDF 或报告名，用 `--case-id`、`--pdf-name`、`--report-name`，重跑沿用。其他参数查 `--help`。

```text
python S/scripts/doctor.py --input input --out output --work work --verify-rebuild
```

先查 `output/brief.json` 的首轮根因和末轮验收，再核对相关源行及 `fixes/changes.diff`。退出码 0 仍有未定义项时，在验收栏列出末轮日志、缺键及待确认项。沿输入链核对文献与标签归属，依据原文或作者确认修正键。仅修题定或实测问题，正常稿零改动。

题面只要替换片段时，直接交付可粘贴的 TeX，已有标题和上下文留在原处。若题面明确由宿主写文件和编译，在回答中交付完整稿件或约定的结构化正文，由宿主回传实际编译结果。按源码核对题定空格、单位与行尾命令。

手改前保存原稿日志和摘要到 `output/original-build/`，复制 `output/fixed/` 到 `work/edited`。改后重跑，加 `--project work/edited --baseline 原工程根目录 --max-iter 0`。排版或迁移查[写作与验收](references/writing-workflow.md)，从材料写稿查[资料写作](references/manuscript-workflow.md)。

打开受影响页，查内容、边界和引用。页审过期时，在待办中写出新版 PDF 哈希、物理页、应读到的改后文字或边界，以及复查后要记录的观察与结论。按实测填 `work/plan.json`，额外契约字段放 `fields`。

```json
{"requirements":[{"id":"r1","request":"题面要求","status":"done","evidence":[{"file":"fixed/实际文件","contains":["源码原文"]}]}],"page_reviews":[{"page":1,"pdf_sha256":"当前哈希","outcome":"pass","checks":["该页具体观察"]}]}
```

```text
python S/scripts/delivery.py --out output --plan work/plan.json --verify-rebuild
```

核对报告的根因源码行、原稿日志、物理页观察及复编结果，未查项保留待办。有改动在原稿副本用 `git -c core.autocrlf=false apply` 回放，与 `fixed/` 逐字节比较。零改动直接比对。
