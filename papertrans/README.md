# papertrans — 科研文献翻译 Skill

把论文 PDF 翻成**段落级双语对照**，术语、数字、引用、公式由程序保证一致，每段可回溯到页码与位置。

## 安装

```bash
pip install -r requirements.txt      # 安装固定的 PyMuPDF 版本
```

标准环境使用 Python ≥ 3.10。脚本入口为 `python3 -m papertrans.cli`。缺少 PyMuPDF 时尝试 pypdf 或 pdftotext，具体解析器与版本写入运行记录。

## 三条命令

```bash
# 1. 解析 + 分段 + 术语候选 + 翻译批次（< 3 s；传 --case 时可省略 PDF 路径）
python3 -m papertrans.cli prepare paper.pdf --out out --lang zh --case case.json
#    → out/plan.json  out/glossary_candidates.json  out/batches/B01..Bnn.json

# 2.（模型）审核术语 → out/glossary_reviewed.json，重新 prepare 带上 --reviewed
#    （模型）逐批翻译 out/batches/Bnn.json 的 masked 文本，用 merge-translations 合并
python3 -m papertrans.cli merge-translations out batch_resp.json

# 3. 核验 + 装配（可选 --publish /app/output 发布交付物并自动校验 output_contract）
python3 -m papertrans.cli verify  out
python3 -m papertrans.cli assemble out --case case.json --publish /app/output
#    → out/bilingual.md  out/bilingual.json  out/glossary_used.json  out/verify.json  out/result.json
```

日常操作见 [SKILL.md](SKILL.md)。预算、异常处置和独立验收见 [按需操作](references/operations.md)。

## 输入

- 论文 PDF（有文字层最佳；扫描页需外部 OCR，见 `references/segment-rules.md`）。
- `--lang`：`zh`（默认）/ `en` / `ja` …（也可由 `case.json` 推断）。
- 可选 `case.json` 可提供 `case_id`、`task`、`translation_scope`、`glossary` 与 `output_contract`。局部翻译可按 `--section 3`、`--table 2`、`--figure 4` 或 `--pages 2-4` 选择对象。用 `scope_expectations` 独立核对指定页的对象，格式见 [按需操作](references/operations.md#选区pdf-校正与-ocr)。

## 输出

| 文件 | 内容 |
|-|-|
| `bilingual.md` | 标题 + 作者（原文）+ 统计行 + 每段 `[段号 \| 角色 \| 页 \| bbox \| ✓⚠✗]` + 原文 + 译文 + 核验备注 |
| `bilingual.json` | 同上的结构化形式，含 `marks[]`（每个占位符 原文→译文）与 `issues[]` |
| `glossary_used.json` | 术语表 + 每术语出现次数/泄漏次数/一致性 |
| `verify.json` | 每段核验结论与待语义复核队列 |
| `review.md` | 按严重程度列出原文与译文、页码、问题和修改建议 |
| `references.md` | 参考文献（原文，不翻译；局部范围不含参考文献时不生成，对应 `result.json.result.references` 为 `null`） |
| `result.json` | `case_id, status, summary, evidence, uncertainty, change_records` |
| `plan.json` | 段数/批数/占位符数/术语数/请求预算估计/解析警告 |
| `run_events.jsonl` | 首次 prepare 起计的核验、合并和审核事件，主要指标见 `result.json.run` |
| `segments.json` `doc.json` `batches/` | 中间产物（定位与复现用） |

## 方法

1. **占位符保护**：数字+单位、百分数、`[n]` 引用、图表/公式/章节交叉引用、行内公式、锁定术语 → `⟦NUM#0001⟧` 这类不可翻译标记，模型只能原样复制。
2. **术语锁定回填**：approved 术语译后由程序替换为唯一译名；译文中出现原形即报泄漏。
3. **段落清单即翻译清单**：解析结果直接决定翻译单位，少段/重复译文/错位占位符都能被程序发现。
4. **确定性核验**：占位符完整性、数字多重集、交叉引用与引用一致、单位、否定/限制词数量、长度比、译者不确定标记。
5. **可追溯输出**：每段带页码、bbox、源块 ID；每个占位符带 原文→译文 对照。

## 自检

```bash
bash tests/run_tests.sh /path/to/paper.pdf
```

脚本先运行回归测试，再用模拟译文检查 PDF 解析、装配和报告输出。`tests/sim_translate.py` 也可单独用来注入占位符缺失、漏段、重复译文或术语泄漏，后者需要先启用术语锁定。

## 限制

- 表格可从可抽取且有布局的文字重建行列。提取失败的表体会标在选区未解决项。扫描公式按页核对或校正后原样保留。
- 无字体后端时标题/作者识别较弱（有警告）。
- 否定/限制词检查是计数启发式，产生 warn 不产生 fail，需人工看一眼。
- 中文单位译成汉字（"毫克"）时 `units_missing` 会误报 warn。

## 维护

- 术语表可复用：合并上一份 `glossary_reviewed.json` 的 approved/keep 条目。
- 新领域：改 `glossary.py` 的 `SUFFIX`/`STOP`，或直接在审核阶段补条目。
- 阈值：`verify.LENGTH_BAND`、否定/限制词表、`translate.build_batches(kinds)`。
