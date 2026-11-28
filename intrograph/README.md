# intrograph — 引言与相关工作写作 Skill

> 先建四本可核对的账（引用 / 分组 / 空白 / 贡献-证据），再据此成文，最后用 **18 项确定性核对**逐条拦截：
> 编造引用、无来源论断、逐篇摘要拼接、无出处空白、无证据贡献、为写作补数字。

Playground「写作08｜引言与相关工作写作」Skill（v1.3.0）。对应题面四个问题：

| 题面问题 | 本 Skill 的回答 | 落点 |
|---|---|---|
| **立得住** | 背景必须指向具体技术约束；空转句式被点名 | R16、R02、R06 |
| **分得清** | 分组账强制五字段同维度 + 取舍结论；逐篇拼接可识别 | R07、R08、R09 |
| **说得实** | 空白必须带已引文献与可核对证据；作者判断必须标注 | R10、R11、R02 |
| **对得上** | 贡献必须定位到真实图/表/节/结果；数字可溯源 | R12、R13、R18、R01、R04 |

---

## 1. 快速开始

### 环境
- Python ≥ 3.8，**只用标准库**，无第三方包
- 无网络依赖（不查 Crossref，不做在线核验）

```bash
python3 --version          # 3.8+
SKILL_DIR="${SKILL_DIR:-/skills/weekly-skill}"
python3 "$SKILL_DIR/scripts/run_case.py" --version    # 1.3.0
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

1. **先账后文**：先在 `ledger_refs`、`ledger_groups`、`ledger_gaps`、`ledger_contributions` 中建立文献角色、分组维度、空白证据与稿件定位，再撰写正文。
2. **18 项确定性核对**：覆盖引用真实性（R01）、无来源论断（R02）、引用锚点漂移（R03）、元数据（R04）、必引与近三年覆盖（R05–R06）、分组完整性与双向一致（R07–R09）、空白出处与衔接（R10–R11）、贡献定位与数值语境（R12–R13）、四部分结构与顺序（R14）、拔高边界与空转背景（R15–R16）、格式一致（R17）及摘要数值覆盖（R18）。
3. **中英文与格式支持**：支持 `.md`/`.txt`/`.tex`/`.docx`（内置标准库提取段落与表格）及本地可提取文本的 `.pdf`；支持数字制（IEEE / GB/T 7714—2015）、著者-年份制（中英文括号与叙事型，APA 7 渲染及 `2020a/b` 消歧）、`\cite{}` / `[@key]`。
4. **诚实降级与边界**：无文献库、无稿件或仅完成部分要求时，输出 `status=partial` 并在 `status.limits` 写明未决项；不检索外部文献、不核对无单位裸整数、转述型证据交人工确认。

---

## 3. 最小调用示例（示例素材）

见 [`examples/README.md`](examples/README.md)：示例分子预训练论文（`examples/input/`）与示例账本（`examples/ledgers/`），说明接口与完整使用流程（不是正式评测案例结果）。

---

## 4. 本地自测

运行以下命令在系统临时目录复现全部自测（不污染 Skill 包目录；如需导出结果可加 `--out-dir DIR`）：

```bash
python3 -B src/reproduce.py
```

涵盖 7 个场景：英文干净稿、21 条植入缺陷回归、中文 GB/T 7714 与早落盘、无文献库诚实降级、数值语境与错误定位拦截、局部空白改稿，以及 Harbor 兼容性与解析边界回归。

---

## 5. 目录

```
SKILL.md                        入口：触发条件、Harbor 路径约定、流程、契约、自查
README.md                       使用与方法说明
requirements.txt                依赖（仅 Python 标准库）
scripts/run_case.py             CLI：plan / audit / finalize / auto
scripts/introlib.py             材料发现（含 docx/pdf）、文献库解析去重、稿件索引、引用解析
scripts/audit_rules.py          18 条确定性核对
scripts/evidence.py             稿件定位抽取与数值/指标/方向/标注预算比对
scripts/render.py               标记与脚手架剥离、比较表、贡献表、GB/T·APA7·IEEE·BibTeX 渲染
references/                     ledgers / grouping / gap-derivation / contribution-map / citation-formats / failure-modes
examples/                       最小示例与 21 条植入缺陷回归集
src/reproduce.py                本地回归自测（默认使用临时目录）
```
