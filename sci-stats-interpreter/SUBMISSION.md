# 参赛作品说明：`sci-stats-interpreter` v3.1.2（统计分析与结果解读）

## 一、好任务：这道题解决什么真实科研痛点？

在实验测量记录、临床随访表、化工/材料性能数据库与生态形态观测中，科研人员面对的核心问题直接而具体：**各组之间有没有差异？差异有多大？估计有多精确？结论能否放心写进报告？**

现有通用大模型（基础 Agent）或零散统计脚本虽然能在几十秒内算出一串均值和 $p$ 值，但真正阻碍其进入科研流程的问题往往出在“数字之外”：

1. **清洗静默失真与无台账**：缺失值被当成 `0` 参与计算，或静默删行却不交代删减数量；脏文本或未声明数值哨兵（如 `-999`）拉偏均值；异常值未经识别或被静默剔除；无唯一主键 ID 的重复记录（如真实实验平行样或公开数据集重复特征向量）被盲目全删或完全忽略，缺乏原始快照与逐行质量台账。
2. **方法错配、凑显著性与口径混淆**：不做正态性与方差齐性前置检验就硬套参数检验；三组以上数据被塞进两样本 $t$ 检验；低基数整数分类列（如 `1/2/3`）被当连续变量；把非参数秩检验（随机占优检验）直接等同于总体中位数相等检验；混淆探索性筛查与验证性计划，缺乏跨结局多重比较校正。
3. **证据链残缺、过度解读与契约失配**：报告只有孤立 $p$ 值而缺自由度、匹配效应量、精确置信区间、方向与物理单位；将 $p < 0.05$ 写成“证明有效”，将 $p \ge 0.05$ 写成“证明无差异”，将参数 95% CI 误读为个体取值范围；SQLite 数值列混入字符串无人察觉；面对定制 `output_contract` 字段要么漏填、要么塞入类型不符的泛化占位字典。

本课题聚焦**数据质量与单位审计、描述统计、假设驱动推断统计、匹配效应量、置信区间与克制的结果解读**，明确界定能力边界（不越界承担实验方案设计、前瞻性样本量估算、观察性数据因果推断或完整论文代写），将上述痛点固化为一套可被 Agent 极简调用、同输入同环境下统计结果与契约终验稳定可复核的独立 Skill。

---

## 二、好作品：v3.1.2 架构设计与五大实质工程创新

本作品交付的可复用 Skill 为 **`sci-stats-interpreter` v3.1.2**（全部为纯 UTF-8 无 BOM LF 文本文件，零二进制、零软链、零 `__pycache__`、零凭据与本机路径），核心创新如下：

### 1. 五大核心方法与工程创新

1. **原生 `case.json` 验证性计划/派生编译器 + 全特征无截断探索总管（`scripts/auto_suite.py`）**
   - **验证性（`confirmatory`）与探索性（`exploratory`）显式分流**：当 `case.json`、`material.json` 或 `--plan` 声明了显式分析操作（`analysis_plan`）时，自动编译为 `confirmatory` 模式并保留假设检验与敏感性参照（必做项缺列或阻断时显式标记 `partial`/`failed`，绝不静默删列或拿探索结果冒充主结论）；单独提供 `group_order` 而未指定 `analysis_plan` 时保留指定对比方向并维持 `exploratory` 全特征筛查模式，覆盖最多 **25 个结局指标**（完整覆盖如 UCI Wine 全部 13 项理化特征）并施加**跨分析家族级 Holm 与 BH-FDR 双重校正（完整保留极小 $p$ 值双精度浮点数）**。
   - **声明式派生与分箱引擎**：原生支持区间/分位数分箱（整数 `quantiles: 4` 或概率向量 `quantiles: [0, 0.25, ...]`，严格对齐 `right` 左右开闭标签）、比值、差值、对数、Z-score 与 AST 白名单安全算术公式派生列，以及多源表内容级比对、内联 JSON 表与只读 SQL 查询纳管。
2. **双轨证据存储 + 类型严格无歧义映射 + 带回滚校验的 `finalize`（`scripts/contract_io.py` + `scripts/run_stat_audit.py`）**
   - 引擎始终先落盘全量证据库 `analysis_evidence.json`（`finalize` 流程只读不改），再生成交付 `result.json`。
   - **杜绝盲猜合成污染与状态/数值篡改**：仅对语义明确且通过 JSON Schema 类型/枚举校验的契约字段执行自动映射；类型冲突的非核心原生字段或定制领域键列入 `pending_contract_keys`，由 Agent 从证据库（或目标 `< 8 KB` 紧凑摘要 `/app/work/evidence_digest.json`，超宽表自动索引至 `stats_summary.json`）提取真实值写入 `contract_values.json` 后调用 `finalize` 校验并替换落盘（双文件替换异常时自动回滚至原文件字节；锁定已计算的统计标量、核心产物清单、三方 `case_id` 与运行状态，且 `verify` 独立校验 `analysis_evidence.json` 结构完整性及报告关键统计量）。
3. **口径守卫、SQLite `typeof()` 审计与 0 基对齐逐行溯源三件套（`scripts/sqlite_audit.py` + `scripts/data_audit.py`）**
   - SQLite 强制只读连接（`?mode=ro` + `PRAGMA query_only = ON`）并逐列执行 `SELECT typeof(col), COUNT(*)` 拦截混合存储类型；支持常见复合单位后缀（如 `ng_ml`、`mg_l`、`kg_m3`）、表头基准内嵌单位归一与配对列同量纲倍率换算/异量纲阻断；
   - 稳定输出原始只读快照 `evidence/raw_snapshot.csv`、**逐行质量标记台账 `audit/row_quality_audit.csv`**（统一使用 **0 基 `_raw_row_index`** 与变更台账及 `Cook's D` 逐行对齐）及执行回执 `run.log`；无唯一 ID 的完全重复行主表保留并同步导出 `cleaned_data_deduplicated.csv` 进入敏感性矩阵。
4. **效应量置信区间与实测敏感性矩阵（`scripts/stats_engine.py` + `scripts/math_core.py`）**
   - 前置 Shapiro–Wilk + D'Agostino–Pearson $K^2$（含大样本实用正态保护）与 Brown–Forsythe Levene + Fligner–Killeen 方差齐性诊断；
   - Hedges' $g$ 与配对 Cohen's $d_z$ 在 SciPy 环境下提供**非中心 $t$ 分布数值反演 95% CI**（Welch 采用近似自由度与比例因子，纯标准库降级采用 Johnson–Welch 解析近似）；Hodges–Lehmann 位置偏移对无并列小样本（$N \le 28$）提供**精确 Mann–Whitney $U$ 次序统计量 95% CI**（大样本或有并列采用正态秩近似，并配分层确定性 Bootstrap CI）；多元 OLS 集成 **Breusch–Pagan 异方差检验 $\to$ HC3 稳健标准误 + VIF 共线性 + Cook's $D$ 强影响点**；2×2 列联表遇实测零频次格自动附带精确 Fisher 补充；
   - 报告置顶 **Section 0 Executive Evidence Summary**，显式区分双侧秩检验（分布/秩差异，非自动一阶随机占优；配对 Wilcoxon 针对差值对称中心）、实测与未触发敏感性场景及缺失机制不可识别边界，并由 Zero-Drift Gate 强制校验报告与 JSON 数值一致。
5. **双后端稳健降级与跨目录可复跑（`scripts/chart_engine.py` + `reproduce_analysis.py`）**
   - 300 DPI PNG/SVG/PDF 图表自动配置可写 `MPLCONFIGDIR` 与跨平台 CJK 字体栈（含 Linux `Noto Sans CJK SC/JP` 字形审计）；缺科学计算库时降级至纯 Python 标准库实现；生成的 `reproduce_analysis.py` 支持切换工作目录（如 `cd /tmp`）一键复跑主流程与 `finalize` 契约收口，保证同输入同环境下统计结果、契约字段与终验结果一致。

### 2. 标准极简 3 步调用流程

```bash
PY="$(command -v python3 || command -v python)"
SKILL_DIR="${SKILL_DIR:-/skills/weekly-skill}"

# Step 1: 一键完成多源/SQLite 审计、内置计划与派生编译、全套统计、图表、逐行台账与证据库
"$PY" -B "$SKILL_DIR/scripts/run_stat_audit.py" auto-suite \
  --input-dir /input --out /app/output --work /app/work --alpha 0.05 --seed 42

# Step 2 (按需): 用 --plan-patch 补充特定子组过滤、哨兵或专项模型
# Step 3 (当存在定制 pending_contract_keys 时): 从 analysis_evidence.json 取真实值原子收口并终验
"$PY" -B "$SKILL_DIR/scripts/run_stat_audit.py" finalize \
  --out /app/output --values /app/work/contract_values.json --case-json /input/case.json
"$PY" -B "$SKILL_DIR/scripts/run_stat_audit.py" verify \
  --out /app/output --case-json /input/case.json
```

---

## 三、好效果：本地可复核验证范围与静态合规

> **诚实边界声明**：官方 3 个固定案例与基础 Agent / 加载 Skill Agent 的正式白板对照及最终得分由平台 Harbor 评测系统统一执行；本仓库不虚构、不预置任何官方案例答案。仓库内置 `examples/minimal_demo/` 为脱敏合成接口演示，公开结构数据集验证通过独立验收脚本离线复核。

### 1. 公开结构与合成反例覆盖要点

- **Concrete 1030 多元异方差回归形态**：自动核验 SQLite 与 CSV 双源内容一致性；8 预测变量 OLS 经 Koenker Breusch–Pagan 检验自动切换 HC3 稳健标准误，输出 VIF、Cook's $D$（`> 4/n`）强影响点、精确去重敏感性与 36 对相关矩阵热图。
- **Iris (`bezdek`, 150) 与 Wine (178, 13 特征) 多组比较形态**：完整覆盖 4 + 13 = 17 个结局指标的假设路由（经典 ANOVA + Tukey–Kramer、Welch ANOVA + Games–Howell、Kruskal–Wallis + Dunn），跨结局家族级 Holm / BH-FDR 极小 $p$ 值零精度截断，Linux / Windows 中文分组图字形审计通过。
- **显式计划、单位与契约反例防护**：覆盖必做协变量缺失/常量阻断、SQLite 显式 `--sql-table` 选择、同行数异内容 CSV 副表保留、`ng/mL` 复合单位与跨倍率配对换算、原生字段类型冲突重放、篡改产物/冲突 $p$ 值拦截及 `additionalProperties: false` 严格白名单终验。

### 2. Harbor 静态提交包合规

- **双后端一致性与近似说明**：主检验统计量与 $p$ 值在科学计算栈（`numpy` + `scipy` + `matplotlib`）与纯 Python 标准库（`python3 -B -S`）下保持一致；非中心 $t$ 效应量区间在 SciPy 下采用精确数值反演，纯标准库降级下显式采用解析近似。
- **静态提交包指标**：`SKILL.md` YAML frontmatter 合法、全部文件纯 UTF-8 无 BOM LF、文件数 ≤ 50、单文件 ≤ 500 KB、总体积 < 800 KB（远低于平台 2 MB 上限）、零二进制、零软链、零本机路径或密钥标识；公开仓库地址记录于 `GITHUB_URL.txt`。
