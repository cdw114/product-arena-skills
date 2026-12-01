# intrograph — 引言与相关工作写作 Skill

> 先建四本可核对的账（引用 / 分组 / 空白 / 贡献-证据），再据此成文，最后用 **18 项确定性核对**逐条拦截：
> 编造引用、无来源论断、逐篇摘要拼接、无出处空白、无证据贡献、为写作补数字。

Playground「写作08｜引言与相关工作写作」Skill（v1.4.1）。对应题面四个问题：

| 题面问题 | 本 Skill 的回答 | 落点 |
|---|---|---|
| **立得住** | 背景必须指向具体技术约束；空转句式被点名 | R16、R02、R06 |
| **分得清** | 分组账强制五字段同维度 + 取舍结论；逐篇拼接可识别；转折词不能代替比较 | R07、R08、R09 |
| **说得实** | 空白必须带已引文献与可核对证据；作者判断必须标注 | R10、R11、R02 |
| **对得上** | 贡献必须定位到真实图/表/节/结果；数字可溯源 | R12、R13、R18、R01、R04 |

v1.4.0 的重点是把三个「看起来完成了」的漏点堵上：

1. **必交字段存在但为空不算交付。** 空白字符串、空列表、只有 `file`/`path` 指针的字典、嵌套契约里缺子字段，都记为未完成项，并记录每个字段的来源（`result` / `alias` / `contract_values.json` / `empty`）。未在契约里声明的键不会被注入结果。
2. **定位正确不等于内容为真。** 成稿里出现方法步骤、架构组件、指标、基线或条件时，`review.json` 必须逐条给出 `facts`（claim + dimension + source），脚本把 claim 的实词拿到所指原文里核对；原文只有 decoder 而成稿写 encoder–decoder attention，会被判为与原文对不上。
3. **转折词不能充当比较。** 相关工作每段要么把两项以上工作放进同一维度，要么点出实际差异；只有「相比之下 / however / 但是」却没有共同维度或实际差异的段落会被点名。承接式比较（「前者…后者…」「the first…the second」）仍然算数。

另外，只有账本表格没有正文的交付不能是 `success`：每个要求的部分必须有成文段落，空的或仅有一句占位的部分会让状态停在 `partial`，并在 `status.limits` 说明缺什么。

---

## 1. 快速开始

### 环境
- Python ≥ 3.8，**只用标准库**，无第三方包
- 无网络依赖（不查 Crossref，不做在线核验）
- PDF 抽取为尽力而为：装有 `pypdf` / `PyMuPDF` / `pdfplumber` / `pypdfium2` 或系统 `pdftotext` 时自动使用；都没有时明确记为「无法抽取」，不猜内容

```bash
python3 --version          # 3.8+
SKILL_DIR="${SKILL_DIR:-/skills/weekly-skill}"
python3 "$SKILL_DIR/scripts/run_case.py" --version    # 1.4.1
```

### 三个阶段

```bash
# 1) 建账：读材料 → 文献库 + 稿件索引 + 脚手架 + draft.template.md + 账本 + partial result.json
python3 "$SKILL_DIR/scripts/run_case.py" --input /input --out /app/output --work /app/work --stage plan

# 2) （模型）填 work/ledgers/ledger_*.json，并基于 work/draft.template.md 写 work/draft.md

# 3) 核对（可反复跑；局部改稿可加 --parts related_work,gap）
python3 "$SKILL_DIR/scripts/run_case.py" --input /input --out /app/output --work /app/work --stage audit

# 4) 定稿
python3 "$SKILL_DIR/scripts/run_case.py" --input /input --out /app/output --work /app/work --stage finalize
```

一条命令跑完全流程（有成稿时）：`--stage auto`。

### 产出

```
/app/output/
├── result.json                    契约输出：case_id + output_contract 全部字段 + 状态/四部分/引用映射/核对汇总
├── introduction_related_work.md   可直接进稿的正文（标记及脚手架包装文本已剥离）
├── related_work_table.md          分组比较表：每行一篇，六列同维度 + 每组取舍
├── contribution_table.md          贡献↔证据对照表（含"不主张"）
├── audit_report.json / .md        18 条规则逐条结果 + 按四个问题汇总 + must_fix
├── citation_map.json              每个引用点：部分/段/句、原始标记、解析到的 ref_id
├── refs_cited.bib / .txt          只含正文实际引用的文献，按目标格式与正文编号排序
└── ledger_*.json                  四本账副本（供复核分组依据/空白推导/贡献对照）
```

---

## 2. 核心方法与核对范围

1. **合并题面要求**：`case.json` 与 `task.md` 的要求合并进 `intake.json`，每条记录来源；两处冲突时保留冲突记录并继续完成不受影响的部分。语言、篇幅、修改范围、必交字段分别生效，局部任务只交付要求的部分。
2. **先出完整首稿**：依据题面、原文和 [短起草提示](references/drafting.md) 写齐并保存正文。随后按任务需要查阅证据核对指南，补齐账本与复核。
3. **区分材料角色**：主稿（`case.json.manuscript`）用于核对本文贡献；参考论文保留自己独立的图表与章节编号，别的论文的 Table 2 不会被当成本文的 Table 2；作者笔记只用于理解意图，其中的事实回到科研材料核实。
4. **18 项确定性核对**：覆盖引用真实性（R01）、无来源论断（R02）、引用锚点漂移（R03）、元数据（R04）、必引与近三年覆盖（R05–R06）、分组完整性与双向一致（R07–R09）、空白出处与衔接（R10–R11）、贡献定位与数值语境（R12–R13）、四部分结构与顺序（R14）、拔高边界与空转背景（R15–R16）、格式一致（R17）及摘要数值覆盖（R18）。
5. **独立复核关键文献**：`work/coverage_candidates.json` 从任务点名文献、原稿相关工作、实验基线、最接近的工作生成候选，不受 `must_cite` 限制；漏引的候选要写明理由。
6. **中英文与格式支持**：支持 `.md`/`.txt`/`.tex`/`.docx`（内置标准库提取段落与表格）及本地可提取文本的 `.pdf`；支持数字制（IEEE / GB/T 7714—2015）、著者-年份制（中英文括号与叙事型，APA 7 渲染及 `2020a/b` 消歧）、`\cite{}` / `[@key]`。
7. **编号策略**：新起草的数字制稿件按首次出现重排正文、参考文献与映射；局部改稿或明确要求保留编号时沿用原编号。
   重排后以 `result.json.artifacts.primary_delivery` 指定的 `introduction_with_references.md` 为交付入口，正文和文献表合并在同一文件。盲评导出正文时也提供引用映射和实际产出的文献表。
8. **诚实降级与边界**：无文献库、无稿件、材料读不出或仅完成部分要求时，输出 `status=partial` 并在 `status.limits` 写明未决项；不检索外部文献、不核对无单位裸整数、转述型证据交人工确认。

---

## 3. 最小调用示例（示例素材）

见 [`examples/README.md`](examples/README.md)：示例分子预训练论文（`examples/input/`）与示例账本（`examples/ledgers/`），说明接口与完整使用流程（不是正式评测案例结果）。

---

## 4. 本地自测

运行以下命令在系统临时目录复现全部自测（不污染 Skill 包目录；如需导出结果可加 `--out-dir DIR`）：

```bash
python3 -B src/reproduce.py        # 脚本回归：8 组场景 / 59 项检查 / 21 条植入缺陷
python3 -B src/test_delivery.py    # 交付行为单元测试
```

`src/reproduce.py` 涵盖 8 个场景：英文干净稿、21 条植入缺陷回归、中文 GB/T 7714 与早落盘、无文献库诚实降级、数值语境与错误定位拦截、局部空白改稿、Harbor 兼容性、解析边界回归。

`src/test_delivery.py` 覆盖交付行为，包括重编号后的完整交付、盲评引用证据，以及允许铺垫段而保留全节比较要求。重点检查以下情况：

- 必交字段为 `null`、空白字符串、空列表、只有指针的字典、嵌套契约缺子字段 → 必须记为未完成；
- 契约未声明的键不得被注入结果，每个字段都要记录来源；
- 段落里有架构/步骤/指标/基线/条件断言时，缺 `facts` 或 claim 的实词在原文里找不到 → 复核不通过（含「原文只有 decoder，成稿写 encoder–decoder attention」这一具体错例）；
- 相关工作只有转折词、没有共同维度 → 仍然报警；承接式比较（前者/后者、the first/the second）→ 不报警；
- 账本齐全但正文为空或只有占位句 → 不能是 `success`。

真实成稿的同条件版本对照见 [references/evaluation.md](references/evaluation.md)。

---

## 5. 目录

```
SKILL.md                        入口：触发条件、流程、契约、核对与交付
README.md                       使用与方法说明
requirements.txt                依赖（仅 Python 标准库）
scripts/run_case.py             CLI：plan / audit / finalize / auto
scripts/introlib.py             材料发现（含 docx/pdf）、文献库解析去重、稿件索引、引用解析
scripts/audit_rules.py          18 条确定性核对
scripts/evidence.py             稿件定位抽取、数值/指标比对、比较实质判定
scripts/quality.py              语义复核模板与校验：逐段 verdict、facts、比较、覆盖决策、空白评估、重编号
scripts/render.py               标记与脚手架剥离、比较表、贡献表、GB/T·APA7·IEEE·BibTeX 渲染
references/                     ledgers / grouping / gap-derivation / contribution-map /
                                citation-formats / failure-modes / review / evaluation
examples/                       最小示例与 21 条植入缺陷回归集
src/reproduce.py                脚本回归自测（默认使用临时目录）
src/test_delivery.py            交付行为单元测试
src/compare.py                  真实成稿的同条件版本对照运行器
src/scratch.py                  沙箱友好的临时目录（Windows 受限令牌下可用）
```
