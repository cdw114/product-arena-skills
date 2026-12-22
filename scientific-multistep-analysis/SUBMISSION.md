# 参赛作品说明：`scientific-multistep-analysis`（科研多步骤数据分析） · v6.6.1

入口：[SKILL.md](SKILL.md) · 使用说明：[README.md](README.md) · 评审速查：[EVALUATION_NOTES.md](EVALUATION_NOTES.md) · 本地基准：[eval/LOCAL_VALIDATION.md](eval/LOCAL_VALIDATION.md)

---

## 一、好任务

科研数据分析很少是单次脚本计算，而是「多源导入与跨表对账 → 清洗与分母留痕 → 假设校验与敏感性分析 → 同源可视化 → 报告数字回填与可复跑核验」五段串联。实际工作流中反复出现五类会扭曲结论的问题：

1. **镜像漂移与静默膨胀**：CSV 快照与 SQLite 副本行数相同但局部数值不同（如删失改写或版本修订），或关联表右键不唯一导致静默扩充样本。
2. **主键与特殊值口径混用**：把编号列（`mix_id`、`sample_id`、无名索引列）纳入均值标准差；将 `<0.05` / `<0.001`、`ND`、哨兵码 `-999` 与真值 `0` 混算；清洗后各列有效分母变化缺乏逐列记录。
3. **假设校验失配与边界报错**：未检查分布与方差齐性就使用参数检验，或在 `n < 6`、完全分离（`U = 0`）、零方差/退化 IQR、常量 OLS 预测列上产生 `NaN`；单一极值反转主效应方向时缺少行级定位。
4. **图表、正文与清洗表脱节**：报告数字手写回抄、图表样本量与统计口径不一致，缺少独立于统计库的复算链路。
5. **修改参数或中途失败被迫从头重跑**：改报告备注、图题或修复清洗配置报错后无法复用已通过校验的上游阶段产物。

**适用边界**：面向结构化表格（`CSV`/`TSV`/`JSON`/`JSONL`/`XLSX`/`XLS`）与只读 `SQLite` 的五阶段分析闭环，并允许在 `/app/work/` 补充轻量确定性适配脚本以覆盖特殊透视、专项模型或额外附件；不覆盖分布式集群（Spark/Dask）、无要求贝叶斯 MCMC、数据库写运维及原始 PDF/图像 OCR。

---

## 二、好作品

若题目要求比较分组调整前后的估计，给回归配置添加 `adjust_for`，即可在相同观测上拟合两组模型，报告总体与组内相关。可以用 `analysis.questions` 关联问题与所需统计结果。缺少指定证据时会标记未完成。复核器从残差与原始响应重算整体 F 统计量，对简单线性回归另算 HC3 标准误。模型设定与文字结论仍需根据题意核对。

作品由 3 个精简核心脚本及配套文档、模板、最小演示、6 组本地消融脚本与 26 项模块化单元测试组成：

| 模块 | 职责说明 |
|---|---|
| `SKILL.md` / `README.md` / `EVALUATION_NOTES.md` / `LICENSE.txt` | 精简执行入口（第 2 轮即可零配置跑通完整 5 阶段基线；需要定制时使用 `--spec "$WORK/run1/effective_spec.json" --reuse "$WORK/run1"` + `--patch` / `--extra-fields` / `--binding` / `report.extra_files`）、评审速查与 MIT 许可 |
| `scripts/io_contract.py` | 纯标准库多编码检测（UTF-8、UTF-16 LE/BE、GB18030、Shift-JIS、Big5、CP1252）、脏表头归一化、纯标准库 + `openpyxl`（`.xlsx`）与可选 `xlrd`（`.xls`）读取、只读 SQLite `typeof()` 与复合外键审计（隔离损坏视图）、行级 `compare_rows()` 跨源差异定位、50 位精确 `Decimal` 单位换算（覆盖点值与删失限值 `<LOD`/`>ULQ` 区间宽度安全）、10 类值分类与零值哨兵保护、主键 ID 排除、严格 `output_contract` 构建与校验（支持 `additionalProperties: false` 与 `required_keys`，严禁为未绑定必填字段捏造占位值） |
| `scripts/run_analysis.py` | 5 阶段内容寻址检查点引擎（`ingest → clean → analyze → visualize → report`）：**每完成一阶段即落盘 `state.json`**，含发布/校验阶段在内的任意故障均记为 `failed_phase` 并清除残留 `result.json`，修复后 `--reuse` 复用上游阶段；合并 `field_dictionary.json` 列级别名与哨兵规则；复合外键安全且零膨胀的只读 SQLite `LEFT JOIN`；步骤级 `exclusion_ledger.json` 与字段级 `denominator_provenance.json`；双轨假设检验（Shapiro-Wilk + Brown-Forsythe、Holm & BH-FDR、`pairwise_welch_t`/`pairwise_mann_whitney_u` 诚实事后标注、精确 `U=0`/零方差/缺 `scipy` 守卫、多元 OLS + HC3 + VIF + Cook's D 高影响点自动复拟合 + 分类参照组 + 1:1 混杂分组识别）；三轴敏感性与单行/多行异常驱动归因；逐图输出同源 `figures/<id>.data.json` + 300-DPI PNG + 确定性 SVG（含 Matplotlib `< 3.9` 兼容与中文字体回退）；`{{M:...}}` 单源回填（含 `report.extra_files` 复跑附件）、精简 `review` 摘要与便携 `reproduce_analysis.py` |
| `scripts/verify_replay.py` | 不依赖 `numpy`/`scipy` 的纯标准库独立复核器：核查 5 阶段哈希链、输入 SHA-256 与发布产物逐字节一致性、行守恒与完整分母键覆盖、双精度（`rel_tol=1e-9, abs_tol=1e-10`）独立重算各列与分组统计量、逐图核对 `*.data.json` 与 `cleaned_data.csv`（含 OLS 拟合点与原始行号）、校验 `{{M:...}}` 零漂移与 `result.json` 契约合规（区分 `core_passed` 与 `delivery_ready`），并支持 `--other-out` 对核心产物、`result.json`、`*.data.json` 与 `.svg` 做逐字节复跑比对 |
| `assets/` / `references/` / `examples/` / `eval/` / `tests/` | 配置与报告模板、两份精炼参考手册、一键最小示例 `examples/smoke_run.py`、6 组本地消融脚本 `eval/run_local_checks.py` 与 26 项 `unittest` 单元测试（含两项依赖科学计算库的检验） |

---

## 三、好效果

> **范围说明**：正式隐藏案例的对照运行与评测分数由平台统一产生。以下结果全部由包内 `eval/run_local_checks.py`、`examples/smoke_run.py` 与 `unittest`（完整环境 26 项通过，纯标准库环境 24 项通过，2 项依赖科学计算库的检验跳过）在本地合成样本上实际执行获得，用于验证流程正确性、检查点复用与失败恢复，不代表正式评测成绩。

### 1. 六组本地合成消融与失败恢复实测（`eval/run_local_checks.py`）

| 场景 | 本地实跑结果 | 验证目标 |
|---|---|---|
| **1. 朴素 `DictReader` + `float()`** | 表前说明破坏表头；跳过后 `-999` 使 `biomarker_conc` 均值漂移至 **`-58.8625`**（净均值 **`3.8133`**），并误算 `sample_id` 均值 `9.5`；无自动核验门禁（`not_executed_under_gate`） | 验证表前剥离、哨兵隔离与主键排除的必要性 |
| **2. 行数对比 vs 行级 `compare_rows()`** | `row_count_match = true`（`4 == 4`），行级对账对齐 `Petal_Width (cm)` ↔ `petal_width`，检出 `exact_multiset_match = false` 并定位差异行 **`[2, 3]`** | 防止 CSV 与 SQLite 镜像行数相同但局部值漂移被漏检 |
| **3. 异常行方向反转定位** | 含极值时均值差 **`+59.3625`**，去离群后反转为 **`-2.1214`**，标出 `direction_flipped_detected = true`、`verdict = direction_reversed` 及单行驱动定位 **`[16]`** | 不静默删行，逐行检验并定位真正反转结论方向的原始记录 |
| **4. 边界守卫（`U=0`、空 IQR、脏表头）** | 归一化无名首列与尾空列并排除 ID；`n < 6` 路由至 Mann-Whitney `U=0`（`rank_biserial_r = -1.0`）；常量列 `primary_test = "constant_no_variance"` 且 `iqr_degenerate = true`；**`6/6`** 通过 | 验证小样本完全分离、零方差列与脏表头的稳定性 |
| **5. 完整 5 阶段与独立复跑** | 净均值 **`3.8133`**、排除 `sample_id`、0 次未授权插补、双精度独立复算 **`6/6`** 通过；`/tmp` 跨目录复现返回 **`passed: true, delivery_ready: true, mismatches: 0`**（含 `result.json`、`*.data.json` 与 `.svg`） | 验证端到端算术可复算性、同源图源与逐字节复现 |
| **6. 中途失败回退与恢复** | Stage 2 因错误主键列名报错终止：`state.json` 记为 `status = "failed"`、`failed_phase = "clean"`，保留 Stage 1（`ingest`），阻止残留 `result.json`；修正配置后 `--reuse` 跑出 **`HRRRR`**，与冷跑逐字节一致（`diffs: []`） | 验证真实中途失败留痕与上游检查点安全恢复 |

### 2. 五阶段内容寻址检查点复用实测（`examples/minimal_demo`，18 行）

| 场景 | 阶段动作 (`ingest/clean/analyze/visualize/report`) | 重算步数 | 本地耗时 | 一致性校验 |
|---|---|---:|---:|---|
| 首次冷跑 | `RRRRR` | 5 / 5 | `990.7 ms` | `6/6` 基线通过 |
| 无改动复跑 | `HHHHH` | 0 / 5 | `370.8 ms`（`2.7×`） | 逐字节全等（`0` diffs，含 `result.json`、`.data.json` 与 `.svg`） |
| 仅改报告备注 | `HHHHR` | 1 / 5 | `413.3 ms`（`2.4×`） | `6/6` 通过 |
| 仅改图标题前缀 | `HHHRR` | 2 / 5 | `1003.4 ms` | `6/6` 通过 |
| 修改分析目标列 | `HHRRR` | 3 / 5 | `1038.9 ms` | `6/6` 通过 |
| 修改清洗去重策略 | `HRRRR` | 4 / 5 | `1025.3 ms` | `6/6` 通过 |
| Stage 2 失败后修复复用 | `HRRRR` | 4 / 5（复用 Stage 1） | 实测通过 | 与冷跑逐字节全等（`0` diffs） |
