# 参赛作品说明：`sci-stats-interpreter`（统计分析与结果解读）

## 一、好任务：这道题解决什么真实科研痛点？

在实验测量记录、临床随访表、化工/材料性能数据库与生态形态观测中，科研人员面对的最核心、最高频问题十分直接：**各组之间有没有差异？差异有多大？估计有多精确？结论能否放心写进报告？**

现有通用大模型（基础 Agent）或零散统计脚本虽然能在几十秒内吐出一串均值和 $p$ 值，但真正阻碍其进入科研流程的致命问题往往发生在“数字之外”：

1. **清洗静默失真**：缺失值被填 0 或静默整行删除且不交代删了多少；未声明的数值哨兵（如 `-999`、`9999`）被当成真实观测拉偏均值；异常值未经识别直接进均值或被未经依据地静默剔除；重复记录未分清“主键重复录入”与“无 ID 下的真实实验重复”。
2. **方法与假设错配**：不做正态性与方差齐性检验就机械套参数检验；三组以上数据被塞进两样本 $t$ 检验；配对数据漏检配对差值正态性或误按独立样本分析；大样本（$n > 500$）机械套 Shapiro-Wilk 导致过度拒绝；异方差回归未启用稳健标准误。
3. **证据链残缺与过度解读**：报告只有孤立 $p$ 值，缺少自由度、匹配效应量、方向说明、单位与 95% 置信区间；多重比较未做校正导致假阳性膨胀；将 $p < 0.05$ 写成“证明有效”，将 $p \ge 0.05$ 写成“证明无差异”，或把 95% 置信区间误读为个体观测取值范围。
4. **数据库与可复现断点**：SQLite 动态类型允许字符串静默混入 `REAL`/`INTEGER` 数值列；字段单位不明（如 `mg` vs `μg`）时模型自行猜测编造；脚本依赖特定包版本且缺少随机种子、输入哈希快照与独立复算入口，换环境即无法复现同一组数字。

本课题聚焦**描述统计、假设驱动推断统计、匹配效应量、置信区间与克制的结果解读**，明确界定能力边界（不越界承担实验方案设计、前瞻性样本量估算或完整论文写作），将上述科研数据分析痛点固化为一套可被 Agent 稳定调用、可第三方一键复核的独立 Skill。

---

## 二、好作品：方案设计、核心创新与调用方式

本作品交付的可复用 Skill 为 **`sci-stats-interpreter` v1.2.0**（共 **20 个**纯 UTF-8 无 BOM LF 文本文件，含 `SKILL.md`、`SUBMISSION.md`、`GITHUB_URL.txt`、`scripts/__init__.py` 及全部引擎、规范、模板与示例，总计约 **347 KB**，无任何二进制文件或凭据），核心架构由 6 个模块化引擎与 1 个统一 CLI 构成：

### 1. 四项核心方法与工程创新

1. **口径守卫与留痕清洗引擎（`scripts/sqlite_audit.py` + `scripts/data_audit.py`）**
   - **SQLite `typeof()` 动态类型审计**：以严格只读模式连接 `.db`/`.sqlite`，不仅读取 `PRAGMA table_info` 与外键，还逐列执行 `SELECT typeof(col), COUNT(*)`，提前拦截数值声明列中混入文本/混合存储类的隐患；对数据库损坏、缺失表、语法错误或非只读语句返回诚实 `failed`/`rejected` 审计记录。
   - **单位溯源与歧义拦截（Unit Ambiguity Gate）**：按“数据字典/SQLite 元数据表 > 列名显式单位 > 单元格内嵌单位”解析单位；对明确同量纲 SI 混合单位（如 `mg/L` 与 `ug/L`）执行逐行留痕换算，对无单位或量纲不兼容列显式标记 `unspecified (requires human confirmation)`，绝不臆造单位。
   - **无 ID 重复记录双口径策略**：存在明确主键 ID 时自动去重全等重复并拦截数值冲突重复；当真实科研表无唯一 ID 列却存在完全相同特征行时，避免盲目删除真实实验重复，主表按策略保留并同步输出去重对照表进入敏感性检验。
   - **绝不静默删改**：禁止缺失值填 0，自动探测疑似未声明数值哨兵（偏离主体 >10 IQR）；双法（Tukey IQR + MAD，含 `MAD=0` 防除零保护）标注异常值并默认保留在主分析中。
2. **假设-设计-检验-效应量-CI-图表六联自动路由引擎（`scripts/stats_engine.py` + `scripts/chart_engine.py`）**
   - 前置核查每组 Shapiro-Wilk（含大样本 $n > 200$ 实用正态与 $|G_1|<2, |G_2|<7$ 规则）与 Brown-Forsythe Levene（`center=median`）方差齐性，自动路由并记录完整 `decision_trace`：
     - 两组独立：Welch's $t$（附 Student's $t$）/ Mann-Whitney $U$ + 均值差 CI、Hedges' $g$（解析+Bootstrap CI）、Glass's $\Delta$、Cliff's $\delta$、Rank-biserial $r$、Hodges-Lehmann 位移 CI。
     - 两组配对：显式记录丢弃的不完整配对数，检验**配对差值**正态性 → Paired $t$ / Wilcoxon signed-rank + $d_z$、$g_{av}$、伪中位数 CI。
     - 多组独立 ($k \ge 3$)：Classic ANOVA + Tukey-Kramer HSD / Welch's ANOVA + Games-Howell / Kruskal-Wallis + Dunn（同时给 Holm-Bonferroni 与 BH-FDR）+ $\eta^2$、$\omega^2$、$\epsilon^2$ Bootstrap CI。
     - 相关与回归：Pearson $r$（Fisher-$z$ CI）/ Spearman $\rho$（Bootstrap CI）/ Kendall $\tau_b$；多元 OLS 同时计算经典 SE 与 **HC3 异方差稳健 SE**、Breusch-Pagan 异方差检验、VIF 多重共线性与 Cook's $D$。
     - 分类列联表：期望频数核查 → Pearson $\chi^2$ / $2\times 2$ Fisher 精确检验 + Cramér's $V$（含 Bergsma 校正与 CI）、OR、Risk Difference、Wilson 95% CI。
   - **CI 与 $p$ 值一致性自动审计**：逐项核验 95% CI 是否排除零值与 $p < \alpha$ 的一致性。
   - **图表选择决策矩阵与双后端真图渲染**：自动给出图型选择依据并明确否决 Dynamite 柱状图等误用图型，优先以 `matplotlib` 渲染 300 DPI PNG + SVG + PDF，缺失第三方库时自动降级为纯 Python 矢量 SVG + 栅格 PNG 预览。
3. **自动敏感性矩阵（Sensitivity Matrix）**
   - 对每一项主分析自动并列运行“主方法 vs 备选非参数/参数方法”、“含异常值 vs 剔除异常值”、“去重前 vs 去重后”，输出结构化 `robustness_verdict`，从根源杜绝“换方法凑显著性”。
4. **双后端零依赖降级与零漂移契约自检门（`scripts/math_core.py` + `scripts/contract_io.py`）**
   - 优先使用容器内 `scientific-python`（`numpy`/`scipy`/`statsmodels`/`matplotlib`），缺失时无缝回落至高精度纯 Python 标准库分布函数（Lentz 连分数不完全 Beta/Gamma、Acklam 正态逆函数、Royston AS R94 Shapiro-Wilk、24 点 Gauss-Legendre 学生化极差 $Q$ 分布、精确超几何 Fisher 检验与 Gauss-Jordan 多元 OLS/HC3/VIF）。
   - 自动解析 `/input/case.json` 的 `output_contract`，生成 `result.json`、`report.md`、`cleaned_data.csv`、`cleaning_audit.json`、`stats_summary.json`、`reproduce_analysis.py`、`environment_snapshot.json`，并通过 `verify` 门禁核查严格 RFC-8259 JSON、七类情形全覆盖、产物磁盘 SHA-256 完整性及 `report.md` 与 `result.json` 关键数字零漂移。

### 2. 标准调用方式

```bash
# 1. 检查输入契约、数据字典与 SQLite 结构
python -B "$SKILL_DIR/scripts/run_stat_audit.py" inspect --input-dir /input --out /app/work/intake_manifest.json

# 2. （可选）执行只读留痕 SQL 查询
python -B "$SKILL_DIR/scripts/run_stat_audit.py" query --db /input/data.sqlite --sql "SELECT ..." --out-csv /app/work/extracted.csv

# 3. 执行端到端清洗、统计、出图、解读与复现包生成
python -B "$SKILL_DIR/scripts/run_stat_audit.py" run \
  --data /input/data.csv --case-json /input/case.json --plan /app/work/plan.json \
  --out /app/output --work /app/work --alpha 0.05 --seed 42

# 4. 独立核验契约与零漂移
python -B "$SKILL_DIR/scripts/run_stat_audit.py" verify --out /app/output --case-json /input/case.json
```

---

## 三、好效果：本地可复核测试、对照分析与双环境实测证据

> **诚实声明**：官方 3 个正式固定案例的基准对照与最终打分由平台 Harbor 评测系统统一执行；本节汇报的均为我们在提交前自行构造的**本地合成验证集与教科书解析金标准实测证据**，不虚构任何平台评测分数。

### 1. 五大本地自动化测试套件全部通过

> 注：v1.0.0 在 Windows Python 3.14.6 与 WSL Ubuntu 24.04 Python 3.12.3 双环境通过 Suite A–D；v1.1.0 针对首轮盲测加固契约解包、斜杠路径脱敏、Zero-Drift 硬阻断与包装键 JSON；v1.2.0 进一步完成 `scipy`/`statsmodels`/`matplotlib` 全栈与纯标准库双后端 56 项真值交叉核验（含小样本精确 Wilcoxon/Mann-Whitney 整数 DP、小 $p$ 值 6 位有效数字保留、2×2 卡方未校正与 Yates 双口径输出、跨平台 CJK 字体探测与 `FT2Font` 字形审计、`MPLCONFIGDIR` 自动兜底及极端哨兵图幅保护），在 `ppt_test_venv` 全栈科学环境与纯标准库 `D:\python\python.exe` 下均全量通过。

| 验证套件 | 覆盖范围与测试内容 | 实测结果 |
|---|---|---|
| **Suite A：教科书数学金标准校验（8 项）** | Normal/t/F/$\chi^2$ CDF & PPF（精度 $<10^{-6}$）、Studentized Range $Q$（$<2\times 10^{-3}$）、2×2 Fisher 精确检验（`<10^{-7}`）、Holm/BH-FDR 校正、Shapiro-Wilk 正态/偏态判别、Welch/Student $t$ 与 Hedges' $g$、配对 $t$/Wilcoxon、多元 OLS+HC3+VIF(>10)、Wilson CI | **8/8 全部通过** |
| **Suite B：4 类端到端真实形态科研场景** | ① 随附最小临床试点示例（25 行，去重 S016、SI 混合单位 `ug/L -> mg/L`、异常值敏感性、3 分析 + 3 PNG/SVG 图）；<br>② 150 行 3 物种植物形态 SQLite 库（检出 `REAL` 列混入文本 `typeof()` 异常、元数据表读单位 `cm`、自定义 `output_contract` 全满足、**运行生成的 `reproduce_analysis.py` 复算得逐字节一致的 `stats_summary.json`**）；<br>③ 178 行 3 品种化学指标表（异方差指标自动路由 Welch ANOVA + Games-Howell，右偏指标自动路由 Kruskal-Wallis + Dunn Holm/BH-FDR）；<br>④ 1030 行工程材料抗压强度 SQLite 库（多元 OLS 自动检出 Breusch-Pagan 异方差并启用 HC3 稳健 SE，自动执行无 ID 重复批次去重敏感性对比） | **4/4 全部通过** |
| **Suite C：10 类对抗边缘与异常场景压测** | ① 样本量不足（$n=1$）诚实阻断；② 零方差常数列安全切非参数无除零崩溃；③ >50% 与 100% 缺失严重级别告警；④ 未声明 `-999` 哨兵自动拦截标人工确认；⑤ 冲突主键重复 ID 不静默丢弃；⑥ 无单位数值列触发口径守卫；⑦ 跨量纲混合单位（`mg` vs `cm`）停止换算并告警；⑧ 稀疏 2×2 列联表自动切 Fisher 精确检验；⑨ 损坏/缺失 SQLite 库与非法 `DROP TABLE` 注入安全拦截；⑩ 篡改 `result.json` 删漏覆盖字段时 `verify` 门禁准确检出并失败退出（exit 2） | **10/10 全部通过** |
| **Suite E：首轮独立盲测问题回归套件（7 项）** | ① `output_contract.required_keys` 与 `expected_files` 正确解包、不再泄漏配置元键并强制校验 `expected_files` 磁盘存在性；② 含 `/` 与中文字符的列名（如 `产物浓度 (mg/L)`）自动文件名脱敏，图表扁平落在 `figures/` 下；③ 篡改 `report.md` 主检验 $p$ 值时 Zero-Drift Gate 硬阻断（`all_pass=false`, exit 2）；④ 支持 `records` 等常见包装键 JSON 与列式 JSON 的自动发现和读取；⑤ 支持 `_℃` 与全角中文括号单位（如 `产率（%）`）解析；⑥ 相对路径生成的 `reproduce_analysis.py` 跨目录执行仍逐字节复现 | **7/7 全部通过** |
| **双后端真值交叉核验（`crossval_dual_backend.py`，56 项 + CJK SQLite 图表目检）** | 以 `scipy 1.18.1` + `statsmodels 0.15.0` 为独立真值，覆测 2×2 $\chi^2$（未校正 + Yates）、稀疏 Fisher、Welch/Student $t$、Mann-Whitney（含 ties 与小样本精确）、配对 $t$、Wilcoxon（含 0 差与内部 ties 精确 DP）、Classic/Welch ANOVA + Tukey、Kruskal-Wallis（含 ties）、Pearson/Spearman（含 ties）、多元 OLS+HC3+VIF；并在 `matplotlib 3.11.2` 下实渲中文催化 SQLite 图表（无外部 `MPLCONFIGDIR`）目检零豆腐块与 `-999` 哨兵主区间缩放提示 | **`scipy` 56/56 PASS + `stdlib_fallback` 56/56 PASS**（全部相对误差 `< 1e-3`，双后端完全一致；CJK 图 `font_audit_status="pass"`、0 缺字） |
| **Suite D：Harbor 提交包合规审计** | UTF-8 无 BOM LF 纯文本校验、零二进制/零软链/零 `__pycache__`/零敏感凭据、文件数 $\le 50$、单文件 $\le 500$ KB、总大小 $\le 2$ MB、`SKILL.md` YAML frontmatter 与 `SUBMISSION.md` 三要素检查 | **100% 合规**（**20 个文件**，约 **347 KB**） |

### 2. 与无 Skill 通用脚本/基础 Agent 常见输出的结构化能力对照

在相同 4 类合成测试数据上，典型无约束基础脚本/基础 Agent 常见缺陷与加载 `sci-stats-interpreter` 后的实测对比如下：

| 核查维度 | 典型基础 Agent / 通用脚本常见缺陷 | 加载 `sci-stats-interpreter` 实测表现 |
|---|---|---|
| 清洗与缺失/异常/重复 | 易遗漏 SQLite 文本混入数值列、漏检 `-999` 哨兵、对无 ID 重复行缺乏敏感性对照 | 全量留痕输出 `cleaning_audit.json` 与 `change_records`，100% 检出并保留原始 SHA-256 快照 |
| 统计假设与方法匹配 | 易直接套 Classic ANOVA / Student $t$ / 经典 OLS SE，忽略异方差与偏态 | 自动依据 Shapiro-Wilk + Brown-Forsythe Levene + Breusch-Pagan 路由至 Welch/Kruskal/HC3 |
| 效应量、CI 与多重校正 | 常缺效应量置信区间、事后检验漏校正或未核查 CI 与 $p$ 值一致性 | 全部主检验强制绑定匹配效应量 + 95% CI + Tukey/Games-Howell/Dunn(Holm & BH-FDR) + CI-p 核查 |
| 图表与可复核性 | 易用 Dynamite 柱状图掩盖分布，缺乏一键复算脚本与数字零漂移检查 | 输出箱线+原始点+均值CI图（PNG+SVG+可选PDF）、`reproduce_analysis.py` 及 `verify` 零漂移门禁 |
