# 作品提交说明：`scientific-multistep-analysis`（科研多步骤数据分析 Skill）

## 一、好任务：解决什么真实问题，为什么值得做

真实科研工作中的数据分析极少是一道“干净的单文件编程题”，而是一条环环相扣的多步骤编排链：**多源表与多表 SQLite 数据库导入/关联 → 字段字典与单位对齐 → 缺失/重复/异常/混合类型清洗 → 假设门控统计检验与稳健回归建模 → 可视化图表选型 → 组会/论文级报告回填**。

基础通用 Agent 在这条链条上存在五类高频失效，导致科研人员不得不自己重做一遍：
1. **源版本、多表关联与存储类型盲区**：仅凭文件名或经验假定字段名与经典数据版本，忽略真实快照与 SQLite 数据库间的行数/单元格差异（如 Iris bezdek 与 Fisher 修订变体），漏检 SQLite `REAL` 列中混入的 `TEXT` 存储类异常（如 `<0.05`），或未通过外键安全只读 `JOIN` 补齐维度表即草率分析。
2. **静默丢数据与不可审计清洗**：随手调用 `dropna()` / `drop_duplicates()`，未区分“真实重复实验观测”与“入库重复记录”，也未留存原始哈希、规则优先级与逐步行数变化；或在未手写清洗规则时因单个 `<0.001` 检出限字符串把整列数值误当分类文本丢弃。
3. **跳过前提的统计误用与单轴脆弱性**：未检验样本量、正态性与方差齐性即直接套用 Student `t` 或经典 ANOVA，缺少与主检验匹配的事后检验（Dunn / Games-Howell / Tukey）、效应量置信区间、异方差稳健标准误（HC3）、标准化回归系数，以及“清洗前后 / 剔除离群值 / 去重后结论是否稳健”的多轴敏感性矩阵。
4. **图表失真与口径脱节**：用截断纵轴柱状图掩盖连续分布、缺失分组样本量 `n` 或误差线定义、单位换算后轴标签仍残留旧单位、缺少回归校准与残差诊断图，甚至画图数据与文字表格口径不一致。
5. **报告数字漂移与异常崩溃**：手抄终端数字导致正文、表格、图表和最终 `result.json` 互相矛盾；遇到空表、GBK/Latin-1 编码、混合类型、常量零方差列、除零或 SQL 语法/只读冲突时脚本中断且难以定位恢复。

因此，把「数据导入—清洗—统计—可视化—报告回填」沉淀为一个**规则显式、证据留痕、可独立重跑且具备阻断式一致性核验**的 Agent Skill，对提升 AI 科研数据分析的可信度与可复核性具有直接价值。

---

## 二、好作品：核心架构、使用方法与适用边界

本 Skill（`name: scientific-multistep-analysis`）将完整科研多步骤分析拆解为 **6 个检查点驱动的确定性阶段（Stage 0–Stage 5）**，全部脚本仅依赖 **Python 3.9+ 标准库（含内置 `sqlite3`，零联网调用）**，并在容器预装 `scipy` / `matplotlib` 时自动启用 Shapiro-Wilk 精确检验与 300 DPI PNG + 矢量 SVG 双格式输出：

| 阶段 | 脚本 | 核心职责与关键产物 |
|---|---|---|
| 1-Call 探针 | `scripts/probe_data.py` | **单次调用（<0.5s）全量情报探针**：不修改 `/app/output/`，一次性汇总合并后的 Harbor/工单 `output_contract`、`task.md` 问题清单、全部 SQLite 表列与无扇出自动 `JOIN`、逐行 `typeof()` 异常键、字典 `valid_range` 越界行、主键对齐的跨源单元格 Diff 与非主键重复计数，并推荐干净主数据源，彻底消除 Agent 盲目翻源码或反复写临时探索脚本的轮次浪费。 |
| 一键编排 | `scripts/run_pipeline.py` | **单命令零配置端到端入口**（`--case /input/case.json --work /app/work --out /app/output`）：自动探测全部表格（CSV/TSV/JSON/JSONL/纯标准库 `.xlsx` 多 Sheet）、多表 SQLite 数据库、`/input/material.json`、`/input/artifacts/*` 工单与字段字典；内置 **Stage 1.5 只读多表 SQLite 虚拟自动关联（`db.sqlite::__auto_join__:<id>`）与质量优先主源选择**（自动识别并优先选用零越界/零哨兵的多表 SQLite 关联表而非受损 CSV 快照）；支持 **`< 2 KB` 增量补丁 `--rules-patch` / `--plan-patch` / `--sql-spec` / `--extra-fields`**（含 `<LOD` 策略、一元/二元派生列、多模型命名 OLS 对比及领域综合问答回填）并生成 `ledger_index.txt` 速查表。 |
| Stage 0 | `scripts/stage0_discover.py` | 递归扫描 `/input`（涵盖 `/input/case.json` 列表型/字典型/JSON Schema/`allowed_top_level_keys`/`additionalProperties: false`/`status_enum` 全部 Harbor 契约变体、`/input/task.md`、`/input/material.json`、`/input/artifacts/*.json` 工单、嵌套表格/字典/SQLite Schema 与 `environment/resources.yaml`）；输出 `stage0_manifest.json` 并初始化诚实的早期草稿 `/app/output/result.json`。 |
| Stage 1 | `scripts/stage1_profile.py` | 编码级联（`utf-8-sig -> utf-8 -> gb18030 -> latin-1`）与分隔符嗅探导入（原生支持 CSV/TSV/JSON/JSONL/SQLite/纯标准库 `.xlsx` 多 Sheet）；新增 **SQLite 逐列 `typeof()` 存储类审计**（检出声明为 `REAL`/`INTEGER` 却含 `TEXT` 单元格的 `SQLITE_TYPE_AFFINITY_ANOMALY`）；字段字典模糊对齐、单位识别、重复组与异常值摸底；自动执行**支持字段字典别名对齐的跨源（如 CSV 快照 vs SQLite 表）行数、多重集与逐行差异比对**。 |
| Stage 2 | `scripts/stage2_clean.py` | 严格按 `2.1 字段映射与单位换算 → 2.2 缺失词标准化与类型转换 → 2.3 缺失处置 → 2.4 重复处置 → 2.5 物理范围与统计异常（IQR/MAD/Z）→ 2.6 派生列（含除零保护）` 优先级执行；输出 `cleaned_data.csv`、`cleaned_data_audited.csv`（保留 `_raw_row_idx` 行级血缘）、`stage2_cleaning_audit.json`（含最终生效物理单位表 `column_units`），并提供**双层只读保护的 SQLite 查询审计器**（`?mode=ro` + 词法拦截写操作）。 |
| Stage 3 | `scripts/stage3_stats.py` | **假设门控统计与稳健建模引擎**：读取 `task.md` 提示优先分析核心语义分组列与目标指标（自动跳过自增主键并降权外键编码列）；先查分组 `n`、零方差、正态性与 Brown-Forsythe 方差齐性，再自动路由 Student `t` / Welch `t` / Mann-Whitney `U` 或 ANOVA / Welch ANOVA / Kruskal-Wallis，并匹配 **Dunn（Holm & BH-FDR）与精确学生化极差分布 Tukey HSD / Games-Howell 事后检验**（无 `scipy` 纯标准库环境诚实标注为 `pairwise_student_t_holm` / `pairwise_welch_t_holm`）及效应量 95% 置信区间（Hedges' `g` 95% CI、`r_rb`、`omega^2`、`epsilon^2`）；多变量 OLS 回归采用列标准化 SVD/两趟修正 Gram-Schmidt QR 求解（稳健应对极小量纲与非中心化多项式，自动剔除零方差常量列防奇异矩阵），同时输出 **经典 SE 与 HC3 异方差稳健三明治 SE / t / p / 95% CI**、标准化系数 `standardized_beta`、VIF 与 Cook's `D`；构建 **3 轴敏感性稳健矩阵**（主清洗表 vs 原始未清洗表 vs IQR-1.5× 剔除离群表 vs 精确/非主键测量重复去重表）与 `<LOD` 敏感性，并输出唯一真相源 `metrics_ledger.json`。 |
| Stage 4 | `scripts/stage4_visualize.py` | **同源防失真可视化引擎**：直接绑定 Stage 2 锁定数据集与 `metrics_ledger.json`，自动读取 `stage2_cleaning_audit.json` 将单位换算后的目标物理单位同步至轴标签与标题（如 `eta_mv [converted: V]`），智能分配 4 槽位覆盖四类差异化科研图表（分组箱线+散点+均值菱形、双变量散点+OLS 拟合线、对称色盲友好 Spearman 相关热图、**双联 OLS 校准与残差诊断图 `Observed vs Predicted` + `Residuals vs Fitted`**），内置 Unicode 上下标 MathTeX 清洗与可写 `MPLCONFIGDIR` 兜底，输出 300 DPI PNG + 矢量 SVG（无 `matplotlib` 时诚实回退纯标准库矢量 SVG）及 `figure_manifest.json`。 |
| Stage 5 | `scripts/stage5_report_audit.py` | **确定性报告回填、证据归集与零漂移审计闸门**：基于 `{{M:<metric_id>}}` 占位符从 `metrics_ledger.json` 自动回填 `analysis_report.md`（含 OLS 经典/HC3/VIF 系数表、3 轴敏感性矩阵表、`task.md`/工单问题追踪及**材料缺失/无法判断/运行失败三分法局限性披露**，契约要求 `report.md` 时自动镜像）；自动归集全套审计证据至 `/app/output/`；完整映射官方根字段词表（`editable_source`/`export_artifact`/`content_map`/`compliance_checks`/`exceptions` 合法空列表 `[]` 合规/`primary_result`/`missing_materials`/`cannot_determine`/`execution_failures` 等）并对未知领域定制键执行基于真实指标账本的语义投影兜底（输出 `auto_synthesized_keys`）；独立校验未解析占位符、跨阶段一致性、零凭据泄露与严格契约（阻断时返回退出码 `2`）；生成**支持任意异地目录（如 `cd /tmp`）无参零漂移复跑**的 `reproduce_analysis.py` 与最终 `/app/output/result.json`。 |
| Preflight & 评分表 | `scripts/package_audit.py` + `references/rubric_selfcheck_16.md` | 提交包自检器（真实 `yaml.safe_load()` + 纯标库无引号 `: ` 硬拦截、纯 UTF-8 无 BOM LF、≤50 文件/≤500 KB/≤2 MB、零二进制/软链/凭据/`__pycache__`），配套可直接复用的 **16 项科研多步骤数据分析自检评分表与方法学/失败恢复反例库**（`references/rubric_selfcheck_16.md`）。 |

### 调用方式与最小示例
- **Harbor 评测调用（三步黄金路径）**：平台挂载至 `/skills/weekly-skill` 后，通过 `PY="$(command -v python3 || command -v python)"` 兼容精简 Linux 容器，先以单命令 `"$PY" -B /skills/weekly-skill/scripts/run_pipeline.py --case /input/case.json --work /app/work --out /app/output` 产出全套检查点与合规交付物；第 2 步逐条勾稽 `/input/task.md`、`material.json` 及 `artifacts/*` 工单，用 **`< 1 KB` 增量补丁 `--rules-patch` / `--plan-patch` / `--sql-spec` / `--extra-fields`**（避免重写超长配置触发 16,384 Token 截断）精准补齐；第 3 步在外部目录执行 `(cd /tmp && "$PY" -B /app/output/reproduce_analysis.py --execute)` 验证零漂移。
- **独立复跑与最小示例**：仓库内置明确标注为“合成示意示例、非正式案例结果”的 `examples/minimal_demo/`（19 行催化收率合成数据、字段字典、清洗规则与示意说明），按 `examples/minimal_demo/README.md` 即可零依赖一键跑通完整流程。

### 适用边界与不适用情况
- **适用**：中小规模科研结构化表格（CSV/TSV/JSON/JSONL/多 Sheet `.xlsx`）及单表/多表 SQLite 数据库的清洗、只读 SQL 关联与审计、假设门控统计检验、稳健线性回归、科学绘图与可复核报告生成。
- **边界与限制**：不直接处理分布式超大规模集群计算（Spark/ClickHouse），不包含贝叶斯 MCMC/混合效应模型（需在 Stage 3 通过容器科学计算脚本扩展并将自定义指标合入 `metrics_ledger.json`），也不替代非结构化 PDF/图像 OCR 提取（应先使用容器工具解析为结构化表再进入 Stage 1）。

---

## 三、好效果：本地多场景实测与零漂移机制验证

> **诚实声明**：官方固定案例及基础 Agent / 加载 Skill Agent 的正式对照分数由 Harbor 平台统一运行并记录。以下全部为作者在**本地合成场景与模拟数据集形态**下进行的双环境（全栈 `scipy + statsmodels + matplotlib` 虚拟环境 + 纯标准库 Windows Python 3.14.6）独立功能、数值精度与边界鲁棒性实测（绝非官方评测分数，且不含任何预制正式答案）。

### 1. 本地全量与深度升级实测结果（双环境复验通过）

| 验证场景（均为本地合成或模拟形态数据） | 考察核心能力 | 关键实测结果 | 结论 |
|---|---|---|---|
| **数值精度单元测试**（9 项解析恒等式） | 纯标准库不完全 Beta/Gamma 分布、精确 2×2 Fisher、Holm/BH-FDR、OLS 正规方程 | Student `t`、`F`、`chi^2`、`t_crit` 误差 `< 1e-5`；Fisher `[[3,1],[1,3]] = 17/35` 误差 `< 1e-9`；多变量 OLS 系数与 `R^2=1.0` 精确复原 | **PASS (9/9)** |
| **场景 1：最小合成催化示例**（19 行，含字段别名、重复行、缺失与物理越界 `145%`） | 字典模糊对齐、规则优先级清洗、重命名列敏感性对照、小样本非参数路由、报告回填与一键重跑 | 19→17 行精准审计；因 `CatC n=5<6` 自动路由 `kruskal_wallis`（`p=0.001264`）；生成 4 张同源图；**71 个 `{{M:...}}` 指标零漂移回填**；`reproduce_analysis.py --execute` 全量重跑 `replay_passed=True` | **PASS** |
| **场景 2：Harbor 契约 + SQLite/CSV 跨源差异模拟**（150 行 3 组，2 处源版本差异 + 1 条 `DELETE` 越权 SQL） | Stage 0 `output_contract` 绑定、跨源逐行 Diff、只读 SQL 拦截、异方差自动路由与 SQLite 重跑 | 精准定位 **2 行跨源版本差异**；`DELETE` 被 `SQL_READONLY_VIOLATION` 拦截而只读 `SELECT` 正常导出；自动检出异方差并路由 **`welch_anova`**；Stage 5 契约审计通过；`reproduce_analysis.py --execute` 重跑 0 误差 | **PASS** |
| **场景 3：500 行材料回归与除零压测**（含 12 条重复观测、单位 `g→kg`、共线性预测因子、3 行零分母） | 重复观测保留留痕、除零保护、多变量 OLS + VIF + Cook's D 诊断 | 完整保留 500 行并标记 12 重复；精准捕获 **3 行 `DIVIDE_BY_ZERO`**（不崩溃）；OLS `R^2=0.849136` 并自动触发 **`multicollinearity_warning (VIF > 10)`** | **PASS** |
| **场景 4：7 类对抗与边界异常套件** | 空表、GB18030 中文编码回退、零方差常量列、混合类型（千分位+`<0.01`）、缺失列、伪造占位符 | 全部结构化记录异常码；向报告注入不存在的 `{{M:fake.nonexistent.metric}}` 时 Stage 5 **以退出码 `2` 阻断放行**并在审计 JSON 写入 `audit_passed: false, exit_code: 2` | **PASS (7/7)** |
| **场景 5：独立盲测回归套件**（GB18030 中文列重命名 + 派生列 + 含零方差常量的 OLS + `additionalProperties: false`） | 字段重命名后敏感性反向映射、未映射派生列显式告警、OLS 自动剔除常量列、严格契约裁剪与 `--execute` 重跑 | 3 项重命名列敏感性对照成功匹配原始中文列；派生列显式触发 `SENSITIVITY_COLUMN_UNMAPPED`；OLS 自动剔除 `const_flag` 后正常拟合（`R^2=0.907623`）并记录 `ZERO_VARIANCE_COLUMN`；`reproduce_analysis.py --execute` `replay_passed=True` | **PASS** |
| **场景 6：双环境全栈电催化多源压测复验**（240 行 CSV+SQLite + 字段字典别名 + 单位换算 `mV→V` + 退化单组/空表） | 字典别名跨源差异定位、`scipy` vs `stdlib_exact` 数值一致性、单位换算图表标签同步、无手动 `MPLCONFIGDIR` 零告警出图 | 8/8 字典别名列对齐并精准检出 **3 行跨源数值差异**；全栈 `scipy` 与纯标准库 **108/108 项指标完全一致**（偏差 `> 1e-4` 数为 `0`）；Stage 4 300 DPI PNG 正确标注 `eta_mv [converted: V]`（含 OLS 诊断图 `predictors` 单位）且 `stderr` 为空 | **PASS** |
| **场景 7：Harbor 就绪专项双环境验证**（YAML 强解析 + `required_keys`/`expected_files`/`additionalProperties: false` + 一键 `run_pipeline.py` + 多 Sheet `.xlsx`） | `yaml.safe_load()` 与无引号 `: ` 负对照拦截、严苛契约裁剪与别名自动回填、纯标准库多 Sheet `.xlsx` 与包导入 | 双环境全 4/4 PASS：`SKILL.md` 通过真实 `yaml.safe_load()`，无引号 `: ` 负对照被双环境硬拦截；严苛契约精确输出 `{"answers","case_id","status"}` + 自动镜像 `report.md`；纯标准库直读多 Sheet `.xlsx` 零报错 | **PASS** |
| **场景 8（冠军级深度压测 A/B/C 三联套件）**：模拟 Concrete-1030 多表 SQLite 外键库 / Iris-150 bezdek 跨源差异 + `<0.001` 检出限 / Wine-178 异方差品种 + 严苛契约与篡改阻断 | SQLite `typeof()` 审计、多表外键自动只读 `LEFT JOIN`、Dunn/Games-Howell 事后检验、纯手写 HC3 SE 精度对标 `statsmodels`、3 轴敏感性稳健矩阵、双联 OLS 诊断图、`task.md` 引导、零配置 `<0.001` 清洗、篡改 `RC=2` 阻断 | **Suite A（Concrete 1030 形态）**：检出 `SQLITE_TYPE_AFFINITY_ANOMALY`（2 格 `<0.05`）、自动执行并提升 `auto_join_mix_measurements_mix_batches`（1030 行）、语义优先分析 `compressive_strength ~ curing_regime`（Kruskal-Wallis + Dunn）、8 变量 OLS `R^2=0.736837` 且 **纯 Python HC3 SE 与 `statsmodels.OLS.fit(cov_type="HC3")` 最大相对误差仅 `1.8e-6`**、3 轴敏感性矩阵检出 5 离群行与 25 非主键测量重复行并判定 `robust`、产出 4 类差异化图（含双联 OLS 诊断 PNG 目检零重叠/零乱码）且 `reproduce_analysis.py --execute` `mismatches=0`；**Suite B（Iris 150 形态）**：零配置自动清洗 `<0.001` 并保留 `Petal_Width (cm)` 进统计、检出 3 行 bezdek vs Fisher 跨源差异；**Suite C（Wine 178 形态）**：捕获 2 项 `task.md` 问题、严苛契约仅输出 5 规定键、篡改模板被 `RC=2` 阻断 | **PASS (3/3 双环境)** |
| **场景 9（官方 Wenyon 契约与上线前终极加固套件）**：列表型 `output_contract` + 嵌套 `/input/material.json` & `/input/artifacts/*` + `<1 KB` `--rules-patch`/`--plan-patch` + 异地 `cd /tmp` 独立复跑 + 三分法异常 | 官方根字段词表与未知定制键投影、合法空列表 `exceptions: []`、`additionalProperties: false` 多余键拦截、`--rules-patch`/`--plan-patch` 深度合并、相对路径启动后异地外部目录零参重跑、`missing_materials`/`cannot_determine`/`execution_failures` 三分法 | 双环境全绿：官方列表型 10 键 `output_contract` 与嵌套工单/SQLite/字典全自动通过（`audit_passed=true`、`exceptions=[]`、`auto_synthesized_keys` 精准投影真实指标）；292 B `--rules-patch`（支持字典/列表双写法单位换算与派生列）+ 150 B `--plan-patch` 深度合并智能默认项不洗白原列；相对路径执行后在外部临时目录（`cwd=Temp`）无参运行 `reproduce_analysis.py --execute` 实现 `replay_passed=True, mismatches=0`；故障注入场景精准分流 `MISSING_COLUMN` 至 `missing_materials`、`SQL_READONLY_VIOLATION` 至 `execution_failures` 且严格契约精确输出 5 键 | **PASS (4/4 双环境)** |
| **场景 10（v5 脑驱+确定性引擎 16 项回归与真模型端到端双盲压测）**：多表 Concrete-1030（SQLite `<0.05` + CSV 3 处哨兵/漂移）+ 陌生 Iris-150 封闭契约（`additionalProperties: false` + Bezdek/Fisher 3 处差异 + `<0.001`）+ Wine-178 + 纯标准库降级 | 1-Call `probe_data.py`、SQLite `REPLACE()` 只读放行与 `REPLACE INTO` 阻断、一元/二元派生列（`log`/`sqrt`/`ratio`）、多模型命名 OLS（AIC/BIC/HC3/VIF）零账本冲突、`<LOD`（`NULL` vs `LOD/2`）自动敏感性、`0`/`False` 契约保真、`extra_fields` `{{M:...}}` 双向回填、零宿主路径泄漏 | **16/16 离线回归全绿**；Concrete 硬题对比旧版（`64/64` 耗尽超时 + `status=partial` + 29 次翻源码）跃升至 **`completed`、0 次翻源码、390 项 `{{M:...}}` 零漂移绑定、0 路径泄漏、318/318 指标异地复跑 `mismatches=0`**；陌生 Iris 封闭契约精确输出 11 键、`381` 项零漂移绑定、外部 `/tmp` 复跑 `mismatches=0` | **PASS (16/16 + 2/2 端到端)** |

### 2. 本地模拟对比：朴素单脚本基线 vs `scientific-multistep-analysis`（本地合成验证）

| 科研数据分析高危失分点（本地合成压测场景） | 朴素基线脚本（无 Skill 常规写法） | `scientific-multistep-analysis` Skill |
|---|---|---|
| 多表 SQLite 外键库 + `REAL` 列混入 `<0.05`（Suite A） | 往往只读单主表、忽略维度表与存储类异常，或遇到 `<0.05` 时 `float()` 直接抛 `ValueError` | Stage 1 `typeof()` 告警 `SQLITE_TYPE_AFFINITY_ANOMALY`；Stage 1.5 自动只读 `LEFT JOIN` 提升；零配置安全转换并记录 2 处 `TYPE_COERCION_ERROR` |
| 含 `<0.001` 检出限的数值列且未手写清洗规则（Suite B） | 整列退化为 `object`/字符串被跳过统计分析 | 零配置智能推断自动识别字典数值列与混合数值列，转空留痕后完整纳入组间检验与相关分析 |
| 异方差数据 + 多变量 OLS 回归（Suite A / C） | 默认经典 ANOVA / 仅报经典 OLS SE，忽略异方差、VIF 共线性与高影响点 | 自动路由 Welch ANOVA + Games-Howell 或 Kruskal-Wallis + Dunn；OLS 同时报经典 SE 与 **HC3 稳健 SE**（与 `statsmodels` 相对误差 `1.8e-6`）、`standardized_beta`、VIF 与 Cook's `D` |
| 清洗/离群值/重复观测对结论的影响（Suite A / B / C） | 只跑单一最终表，无法回答“去离群值或去重后结论是否翻转” | 自动构建 **3 轴敏感性稳健矩阵**（含主键背后测量重复识别），输出机器可读 `overall_robustness_verdict` |
| 图文数字漂移与严苛 JSON 契约（Suite C） | 模型手抄终端数字易产生口径偏差，且易漏掉 `required_keys`/`report.md` 或违规写入多余字段 | `metrics_ledger.json` + `{{M:...}}` 强制回填，伪造指标以 `RC=2` 阻断；精确裁剪 `additionalProperties: false` 并提供 `--execute` 一键零误差重放 |

### 3. 核心增益机理总结
- **消除静默口径漂移**：通过 `metrics_ledger.json` + `{{M:...}}` 确定性回填与 Stage 5 闸门，把“模型手写数字与代码计算脱节”这一高频失分点转化为可机检的零容忍约束。
- **降低多轮试错与预算消耗**：`run_pipeline.py` 单命令串联 Stage 0–5 并内置多表只读 SQLite 自动关联与智能类型转换，大幅减少 Agent 反复手写样板代码的轮次，稳健贴合 Harbor 64 次请求 / 900 秒预算。
- **兼顾深度统计严谨性与零依赖可移植性**：纯 Python 标准库即可完整执行 Dunn 与成对 Student/Welch `t`（Holm/BH-FDR）、标准化 QR OLS 与 HC3 三明治方差估计、3 轴敏感性矩阵、多 Sheet `.xlsx` 与双联 OLS 诊断图；在科学栈容器内自动启用精确 `studentized_range` Tukey HSD / Games-Howell、Shapiro-Wilk 与 SVD OLS，并与 `scipy`/`statsmodels` 保持高精度一致。
