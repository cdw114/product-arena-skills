# paper-structured-notes

一个把论文文档（PDF、Markdown、纯文本、JSON/JSONL、JATS XML）变成**与原文结构对齐、可回溯到页码/文本块**的结构化笔记的 Agent Skill。

问题不是“总结得不够长”，而是三件事经常同时坏掉：

1. **对不上** —— 输出套用通用摘要模板，和论文自己的章节与论证顺序脱节；
2. **找不回** —— 结论只给笼统出处（“见论文”），没有页码/段落，无法复核；
3. **留不住** —— 研究问题、样本条件、对照基线、数值单位和限制条件丢失。

本 Skill 的做法：把**确定性工作交给脚本**（多格式解析、双栏与表格还原、噪声/图轴过滤、锚点与数值一致性校验、契约映射），只把**阅读与措辞交给模型**。

## 目录

```text
SKILL.md                      技能本体（触发条件、工作流、输入输出、异常处理）
references/
  field_dictionary.md         论文卡片、分节字段与知识点的字段字典
  anchor_format.md            锚点格式、归一化与校验语义
  notes_draft_schema.md       notes_draft.json 结构说明
  output_contract.md          result.json 结构与 Harbor/案例契约映射
  troubleshooting.md          扫描件/加密/双栏/超长/非中文/图表与表格处理
  example.md                  完整端到端最小示例（合成数据，非案例答案）
scripts/
  contract_utils.py           output_contract 解析、自动投影与 Schema 校验
  pdf_extract.py              PDF（PyMuPDF/回退后端）及 MD/TXT/JSON/XML → skeleton.json
  prepare.py                  读取 case/task、按角色选主文、抽取骨架、生成脚手架与早期 checkpoint
  inspect_skeleton.py         按节/页/表/图/关键词检索骨架，定位精确 pN:bM 锚点
  build_notes.py              校验 draft（锚点/数值/覆盖率/契约）→ result.json / notes.md / validation.json
  audit.py                    运行后独立审计（check 子命令）
  selftest.py                 离线回归测试（纯标准库）
  run.py                      跨平台一键入口
  run.sh                      Bash 一键入口
```

`run.sh` 与 `run.py` 等价：`prepare` / `extract` / `inspect` / `locate` / `validate` / `check` / `selftest`。

## 安装与依赖

| 组件 | 依赖 | 说明 |
|---|---|---|
| `prepare`（非PDF）/ `inspect` / `locate` / `validate` / `check` / `selftest` | Python 3.9+ | 纯标准库，无需安装任何第三方包 |
| `extract`（PDF 主路径） | `pymupdf` | `pip install pymupdf`；缺失时自动尝试 `pdfplumber`、`pypdf`/`PyPDF2`、`pdftotext` 或内置标准库回退 |
| OCR（可选） | `pytesseract` + `Pillow` + `tesseract` 二进制 | 仅无文字层扫描件需要 |

```bash
python3 scripts/run.py selftest _selftest
```

不需要网络、不需要 API key、不写任何个人路径。

## 快速开始

```bash
# 1) 读题、抽骨架、生成模板并立即落盘一个初始 partial/refused checkpoint
python3 scripts/run.py prepare --case /input/case.json --work /app/work --checkpoint /app/output

# 2) 用 inspect / locate 按需阅读截断章节、结构化表格或反查引文锚点
python3 scripts/run.py inspect /app/work --overview
python3 scripts/run.py inspect /app/work --section s3.1
python3 scripts/run.py inspect /app/work --tables
python3 scripts/run.py locate /app/work "median test set error is 12.57%"

# 3) 基于 /app/work/notes_draft.template.json 填写 /app/work/notes_draft.json

# 4) 校验并生成最终交付
python3 scripts/run.py validate /app/work /app/output /input/case.json /input/task.md

# 5) 独立复核
python3 scripts/run.py check /app/output --case /input/case.json
```

单篇论文无 `case.json` / `task.md` 时：`extract` → `inspect` → 写 `notes_draft.json` → `validate WORK OUT` → `check OUT`。

## 关键方法

1. **多格式与角色选材**：`prepare.py` 区分主文与附录/补充材料，支持 PDF（PyMuPDF 及多后端回退）与 Markdown、纯文本、JSON/JSONL、JATS XML，统一输出同一套 `skeleton.json`。
2. **版面与表格结构**：逐页/跨页一致的多栏阅读顺序修正；提取带线框或无边框表格为 Markdown 与 `skeleton.tables`；识别并折叠页眉页脚、页码与矢量图坐标轴刻度碎片（`artifact` / `figure_text`），避免挤占正文窗口。
3. **锚点与数值双重校验**：`p{page}:b{block}` + 原文引文，归一化弯引号、`µ`/`μ`、中英文换行空格并保留符号与小数精度；同时校验 `review: supported` 发现中的数值是否确实出现在所引段落中。
4. **契约兼容与诚实状态**：自动投影 Harbor 常见字段（`status`、`changes`、`sources` 等）并校验 `type`/`enum`/`minLength`/`minItems`/`file` 等约束；存在锚点失败、数值未落地、漏节、漏题或 `heading_method: none` 时强制保留/降级为 `partial`。

## 失败处理

| 情况 | 行为 |
|---|---|
| 加密 PDF | `refused`，原因写明需要密码 |
| 扫描件 + 无 OCR / 缺 tesseract | `refused`，原因写明；有 OCR 则 `--force-ocr` |
| 无法识别正文分节 | 记录 `section_alignment_issue`，`success` 会降级为 `partial`。将 `inspect --overview` 与 PDF 原页对照，检查标题顺序、层级和出版附页 |
| 图表仅图片不可机读 | 锚点退到图注或最近段落，数值标 `uncertain`，写入 `uncertainty` |
| 预算紧张 | `prepare --checkpoint` 开局即落盘有效 `partial` 产物，分批补全重跑 `validate` |
| 锚点/数值校验失败 | 根据 `validation.json` 中的 `suggested_anchor` 或 `locate` 修正后重跑 |

## 自测

```bash
python3 scripts/run.py selftest _selftest
```

离线回归测试覆盖：基础锚点与正负号保护、中文标题与 CJK 引文、PDF 噪声/图轴过滤、Markdown/JSON/XML 多格式抽提、`prepare` 脚手架与早期 checkpoint、`inspect`/`locate`、数值落地校验、Harbor `output_contract` 自动投影与 Schema 校验以及 `audit.py` 一致性检查。
