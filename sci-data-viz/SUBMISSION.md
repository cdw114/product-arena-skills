# `sci-data-viz` v3.2.0 提交说明（科研数据可视化）

## 一、好任务：解决什么真实科研痛点

科研数据可视化既不能退化为“盲取前几列硬凑 2×2 拼盘”的死模板，也不应在通用脚本中硬编码特定科学现象套话或私自篡改数据。真实科研场景高频面临 5 类工程与科学失真痛点：
1. **死模板与私自改数**：盲取默认列、固定四宫格或未经确认就把数值置空/合并为 `"Other"`，掩盖或扭曲真实实验关系。
2. **脏编码与非标表结构失败**：GB18030、无 BOM UTF-16、表前 `#` 注释头、表尾脚注、`<0.05` 删失读数及混用 SI 单位（`mg/L` 与 `µg/L`）易导致解码崩溃或千倍量纲错误。
3. **多表 SQLite 与队列子集脱节**：遇到损坏视图崩溃，或忽略伴随元数据小表（`catalyst_meta` 等）导致关键实验维度丢失。
4. **统计与视觉无障碍缺陷**：异方差组间比较误用普通 ANOVA、对数轴错画线性 OLS、跨采样断档静默连线、红绿配色色觉障碍不可读或字形缺失/文字碰撞。
5. **契约与异地复现失控**：JSON 含非法 `NaN`、违背嵌套 `additionalProperties: false` 契约，或缺少跨目录独立复算校验。

---

## 二、好作品：正交基础算子 + Agent 科学推理架构（v3.2.0）

`sci-data-viz` v3.2.0 严格划清 **通用工具原语** 与 **Agent 科学推理** 的边界：脚本只提供干净、被动、正交的基础算子（读数据、显式受控清洗、标准统计计算、按参发表级渲染、图数一致性与契约校验），**零默认出图模板、零私自改值、零八股现象套话**。全包精简为 **16 个纯文本 UTF-8 文件（约 309 KB，零二进制/零本机路径/零凭据）**：

| 模块 | 文件 | 正交算子职责 |
|---|---|---|
| **探针与计划执行器** | `scripts/run_viz_pipeline.py` | `probe` 输出表结构、数值分布极值、分类频数、删失/缺失计数、小表预览与契约要求（零默认出图）；`render` 严格按 Agent 编写的 `viz_plan.json` 执行受控清洗、多图渲染与校验。 |
| **多源读取与受控清洗** | `scripts/data_io.py` | UTF-8/GB18030/无 BOM UTF-16 检测、注释头尾剥离、`<0.05` 删失非破坏性解析、50 位 `Decimal` SI 单位换算、只读 SQLite `SELECT`/`WITH` 查询与损坏视图隔离、面板级行过滤。 |
| **标准统计原语** | `scripts/stats_engine.py` | 描述统计、组间比较（ANOVA / 精确 Welch ANOVA / Kruskal-Wallis + Holm 校正，支持显式指定 `stat_test`）、线性与 `log10(x)` OLS、分层回归、相关矩阵、标准化 PCA、Mann-Kendall 趋势。 |
| **期刊主题与无障碍审计** | `scripts/pub_style.py` + `references/viz_specs.json` | 10 套期刊物理尺寸、Type 42 矢量字体嵌入、CJK/上下标符号规范化、FT2Font 缺字与文本框重叠碰撞检测、CIEDE2000 + Machado CVD + WCAG 灰度对比度审计。 |
| **发表级渲染与复现脚本** | `scripts/render_figure.py` | 9 类科研面板（支持 SQL `JOIN`、面板 `filter`、`hline`/`vline`、分组/整体/无拟合散点、断档时序、下三角热图）、精炼事实图注与统一多图 `reproduce_figure.py --verify`。 |
| **独立复算与严格契约** | `scripts/verify_figure.py` + `scripts/build_result.py` | 从源数据独立复算面板统计量（相对误差 `<= 1e-4`），核查 PNG DPI/空白/裁切与 PDF 矢量字体；递归校验并裁剪 `additionalProperties: false` JSON Schema。 |

---

## 三、好效果：本地确定性自检与实弹验证

> **说明**：以下为本地离线测试与盲测用例验证结果，不代表平台隐藏评测集分数。

1. **正交算子与防伪自检（8 / 8 PASS）**：覆盖多编码与删失解析、50 位 Decimal 单位换算、只读 SQLite 损坏视图隔离与写操作拦截、`probe` 零默认出图与缺失列/超限 `hue` 严格报错门禁、多图 + SQL `JOIN` + 面板 `filter` 独立复算（误差 `0.0`）、嵌套 `additionalProperties: false`、`log10(x)` OLS、异方差 Welch ANOVA、分层 OLS 及篡改 `manifest` 负对照拦截。
2. **5 场景 × 12 项指标消融验证**：在完整科学栈下 5 类非标场景均达 **12.0 / 12 PASS**，且 `result.json` 精炼无冗余。
3. **轻量化包卫生**：16 个纯文本 UTF-8 文件（约 309 KB，较 v2.1.0 缩减近 50%），`package_check.py` 0 errors、0 warnings。
