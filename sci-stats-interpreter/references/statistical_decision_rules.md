# 统计方法决策树与口径规范 (Statistical Decision Rules)

本参考文档定义了 `sci-stats-interpreter` Skill 内部固化的统计学决策逻辑、效应量匹配规则、置信区间口径与图表选择矩阵。所有决策均由 `scripts/stats_engine.py`、`scripts/data_audit.py` 与 `scripts/chart_engine.py` 自动执行并输出 `decision_trace` 供第三方复核。

---

## 1. 数据清洗与字段口径规则（执行统计前的强制门禁）

| 情形 | 检测机制 | 默认处置策略 | 严禁行为 |
|---|---|---|---|
| **缺失值 (Missing)** | 识别标准缺失标记（`""`/`NA`/`N/A`/`NaN`/`null`/`?`/`missing`/`-`/`.`/`Inf`）与数据字典声明的 `missing_codes`；同时探测疑似未声明数值哨兵（如 `-999`/`9999` 偏离主分布 >10 IQR） | 保留为 `NA` 并按列/按组精确报告 `n_valid`、`n_missing`、`missing_pct`；疑似哨兵保留原值并写入 `human_confirmation_required`，确认后以 `--missing-sentinels` 转 `NA` | **严禁将缺失值填 0**；严禁不交代样本删减数量 |
| **脏字符串与 SQLite 混合类型** | SQLite 执行 `SELECT typeof(col), COUNT(*)` 审计；数值列解析失败的非数字文本单独归档 `unparseable_records` | 转 `NA` 并逐行记录 `change_records`；保留原始值快照与 SHA-256 | 严禁静默强制转 0 或丢弃整行不留痕 |
| **字段单位与混合单位** | 优先级：数据字典/SQLite 元数据表 > 列名显式单位（如 `(MPa)`、`_cm`） > 单元格内嵌单位（如 `12 mg` vs `5000 ug`） | 同量纲明确 SI 单位自动换算并逐行记录换算因子；**完全缺失单位或量纲不兼容时触发口径守卫，标注 `unspecified (requires human confirmation)`** | 严禁凭猜测补造单位（如猜测 `mg` vs `μg`） |
| **重复记录 (Duplicates)** | 区分“全行完全重复”与“主键 ID 重复（相同值 vs 数值冲突）” | 1) 存在明确 ID 列且全列相同 → 自动去重并留痕；2) 存在 ID 重复但数值冲突 → 保留并强制标红需人工核实；3) **无唯一 ID 列时出现全行重复**（可能是真实仪器分辨率下相同的实验重复，如 Concrete/Iris 真实数据）→ 主表按策略保留且同步导出完全去重表做敏感性对比 | 严禁不看 ID 列就盲目删除所有重复行或完全忽略重复记录 |
| **异常值 (Outliers)** | 双法检测：Tukey IQR 围栏（`1.5×IQR` 温和 / `3.0×IQR` 极端） + 稳健修正 Z 分数（`MAD > 3.5`，`MAD=0` 时自动保护不除零）+ 字典值域硬约束 | **默认保留在主分析中**（除非数据字典明确标为物理不可能值且用户开启 `--drop-domain-impossible`），并强制执行“含异常值 vs 剔除异常值”敏感性分析 | 严禁未经依据静默删除异常值 |

---

## 2. 描述统计汇报口径

- **参数近似正态分布**（`practically_normal == true` 且非零方差）：推荐主报 **Mean ± SD (ddof=1)** + **均值的 95% 置信区间**（基于 $t_{0.975, n-1}$），同时附带 Median 与 IQR 供对照。
- **偏态 / 非正态 / 存在极端异常值 / 小样本**：推荐主报 **Median [Q1, Q3] (IQR)** + **中位数 Bootstrap 95% CI**，同时保留 Mean 与 SD 供复核。
- **分布形态与大样本正态性判据**：
  - 当 $3 \le n \le 5000$：计算 Shapiro-Wilk ($W, p$)，辅以无偏偏度 ($G_1$) 与超额峰度 ($G_2$)。
  - **大样本保护规则（$n > 200$）**：Shapiro-Wilk 在大样本下会对极微小偏离给出 $p < 0.05$；若 $|G_1| < 2$ 且 $|G_2| < 7$，标记为“大样本下实用近似正态（CLT 适用）”，同时仍自动输出非参数敏感性对照。

---

## 3. 推断统计与效应量自动路由表

| 研究设计 | 前置假设核查 | 自动路由的主检验 | 敏感性对照方法 | 匹配效应量与 95% CI | 事后检验 / 多重校正 |
|---|---|---|---|---|---|
| **两组独立连续变量** | 各组 $n \ge 2$、零方差检查、各组 Shapiro-Wilk、Brown-Forsythe Levene（`center=median`）、方差比 | 实用正态 → **Welch's $t$-test**（默认稳健，附 Student's $t$）；非正态或零方差 → **Mann-Whitney $U$** | Welch's $t$ ↔ Mann-Whitney $U$ | 均值差 $\Delta$ + 95% CI；**Hedges' $g$**（Welch 与 Pooled 双口径 + 解析/Bootstrap CI）；**Glass's $\Delta$**；**Cliff's $\delta$** + Bootstrap CI；**Rank-biserial $r$**；**Hodges-Lehmann 位置偏移** + Bootstrap CI | 单组对无需事后；多结局并行时自动汇总 Holm 与 BH-FDR |
| **两组配对连续变量** | 统计完整配对数与缺失配对数；对**配对差值 $d_i = x_{1i} - x_{2i}$** 检正态性（而非分别检两列！） | 差值实用正态 → **Paired $t$-test**；差值非正态或零方差 → **Wilcoxon signed-rank**（显式报告剔除的零差值数） | Paired $t$ ↔ Wilcoxon signed-rank | 平均差值 + 95% CI；**Cohen's $d_z$** + Bootstrap CI；**Hedges' $g_{av}$**；配对 **Rank-biserial $r$**；**Hodges-Lehmann 伪中位数** + Bootstrap CI | 同上 |
| **多组独立连续变量 ($k \ge 3$)** | 各组 $n \ge 2$、零方差、各组 Shapiro-Wilk、Brown-Forsythe Levene、方差比 | 实用正态且方差齐 → **Classic One-way ANOVA**；实用正态但方差不齐 → **Welch's ANOVA**；非正态或零方差 → **Kruskal-Wallis $H$**（结校正） | ANOVA / Welch ANOVA ↔ Kruskal-Wallis | $\eta^2$、无偏 **$\omega^2$**（+ Bootstrap CI）；Kruskal-Wallis **$\epsilon^2$**（+ Bootstrap CI）与 $\eta^2_H$；每组对附 Hedges' $g$ 或 Cliff's $\delta$ | Classic ANOVA → **Tukey-Kramer HSD**；Welch ANOVA → **Games-Howell**；Kruskal-Wallis → **Dunn's test**（同时给 **Holm-Bonferroni** 与 **BH-FDR**） |
| **双变量连续相关** | 完整配对数、零方差、双变量正态与偏度 | 双变量实用正态 → **Pearson $r$**；任一偏态/非正态 → **Spearman $\rho$**（附 **Kendall $\tau_b$**） | Pearson $r$ ↔ Spearman $\rho$ | Pearson $r$（Fisher-$z$ 95% CI）与 $r^2$；Spearman $\rho$（Bootstrap 95% CI）；Kendall $\tau_b$ | 多变量成对相关自动施加 Holm & BH-FDR |
| **简单 / 多元 OLS 回归** | 完整样本数 ($n > p+2$)、常数列与奇异矩阵防护、残差正态性、**Breusch-Pagan 异方差检验**、**VIF 多重共线性**、**Cook's $D$ 强影响点** | OLS 系数估计；若 Breusch-Pagan $p < \alpha$ 自动推荐 **HC3 异方差稳健标准误与 95% CI**，否则用经典 OLS SE（两者并列输出） | 去异常值 / 去重重跑敏感性对照 | 模型 $R^2$、调整 $R^2$、$F$、RMSE；非标准化 $B$（含原单位）+ 95% CI + 标准化 $\beta$ | 系数表逐项标注 SE 口径、$p$、CI 与 VIF (>5 告警) |
| **分类列联表 ($R \times C$)** | 期望频数审计（检查 $E_{ij} < 5$ 比例与 $E_{ij} < 1$） | $2 \times 2$ 且稀疏（任一 $E_{ij}<5$ 或 $n<40$）→ **Fisher's exact test**；否则 **Pearson $\chi^2$**（若仍稀疏则显式降级提示） | $\chi^2$ 与 Fisher 并列报告（$2\times 2$） | **Cramér's $V$**（含 Bergsma 偏倚校正 + Bootstrap CI）；$2\times 2$ 附 **Odds Ratio**（Woolf / Haldane-0.5 CI）与 **Risk Difference**；行比例附 **Wilson 95% CI** | 独立性检验按设计报告 |

---

## 4. 图表选择决策矩阵

| 分析类型 | 推荐图型 | 明确否决的常见误用图型 | 强制标注要素 |
|---|---|---|---|
| 独立两组 / 多组连续比较 | **箱线图 + 抖动原始散点 + 均值±95% CI 菱形叠加**（$N \ge 300$ 时对散点做固定种子子采样避免过绘） | 柱状图 + SE 误差棒（Dynamite plot：掩盖偏态、双峰、异常值并扭曲零基线）；饼图 | 物理单位、每组精确 $n$、主检验名与 $p$、稳健性结论、Okabe-Ito 色盲友好配色 |
| 配对前后比较 | **配对斜率图（Slopegraph）+ 均值连线** | 非配对并列柱状图（破坏个体配对结构） | 完整配对数 $n$、配对检验结果与单位 |
| 连续双变量相关 | **散点图 + OLS 趋势线** | 将连续变量武断二分后的分组柱状图 | $x/y$ 物理单位、$n$、相关系数与 $p$ |
| 多元 / 简单 OLS 回归 | **观测值 vs 预测值散点图**（辅以残差诊断） | 仅画单个 $R^2$ 条形图 | $R^2$、调整 $R^2$、$F$、$p$、单位 |
| 分类列联表 | **分组比例柱状图 + 95% Wilson CI 误差棒 + `count/total` 标注** | 3D 饼图（扭曲面积感知且缺失不确定性区间） | 每组分子/分母计数、检验方法与 Cramér's $V$ |
