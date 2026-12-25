# 参赛作品说明：`sci-stats-interpreter` v3.1.0（统计分析与结果解读）

## 一、好任务：痛点与目标
离线 Linux 容器交付科研统计时常见四类失误：
1. **脏数据与只读容器失真**：无 BOM UTF-16/GB18030 或 SQLite 混存解析失败；只读卷 WAL SQLite 报错；`<LOD`/缺失填 0；`>50%` 缺失或零方差强算 $p$ 值。
2. **方法与估计量错配**：按 $p$ 值切换估计量；缺单样本基准、Friedman 重复测量、交互项、HC3、全量 Cook's $D>4/n$ 重拟合、小样本置换 $p$ 或组内分层相关。
3. **契约与异地复现断裂**：严格嵌套契约写入多余/重复键或错型 `case_id`；额外文件直写输出目录致复跑漏件或跨 `$HOME` 字体列表漂移。
4. **多轮试错与漂移**：探索耗尽轮数，中英文混杂或 Linux 中文图缺字。

## 二、好作品：纯 Linux 闭环架构
1. **容器适配与多源审计**：单线程 BLAS、`Agg`、纯 LF CSV、多编码与无 `openpyxl` `.xlsx` 兜底；50 位 `Decimal` SI 换算、删失/哨兵留痕与 `>50%` 缺失阻断；SQLite `.as_uri()` 只读 + WAL `immutable=1`、`typeof()` 审计、坏视图隔离与跨源对账。
2. **设计优先统计引擎**：支持 `method` 锁、`where` 筛选、单样本（`mu0`/二项 `p0`）、宽/长表配对与 Friedman（重复/单位守卫）、独立组、相关矩阵与组内分层、量纲不变 OLS（哑变量/`a:b` 交互项/BP→HC3/VIF/全量 Cook's $D>4/n$ 重拟合/嵌套对照）及列联表；小样本置换 $p$、Holm/BH-FDR + Bonferroni 同时 CI；敏感性矩阵含 `direction_flip`/`outside_primary_ci`。
3. **双语图表与零漂移复现**：300 DPI 中/英文同步图表 + Linux `.ttc` 字体注册与 `FT2Font` 审计；纯中/英文报告；单次 `--plan-patch` 管 `report_note`/`extra_files`/`$from` `contract_bindings`；`verify` 严核 Schema、重复键、`case_id` 类型与 CI 中点，支持 `/tmp` 跨环境零漂移复跑。

## 三、好效果：真 Linux 验证摘要
> 官方得分以平台实测为准；以下基于 WSL2 Ubuntu 24.04（Python 3.11.15，无 `pandas`/`statsmodels`/`openpyxl`，只读输入卷 + 不可写 `HOME` + `LC_ALL=C`）与同题实弹 PK。
- **8 套纯 Linux 离线套件 100% 通过**：覆盖只读 WAL SQLite、无 `openpyxl` `.xlsx`、`Noto Sans CJK` 纯中文图表、全部统计原语、契约/逆向/对抗探针及纯 LF CSV。
- **同题 `Base vs Skill` 实弹 PK 全过**：完赛率、科学真值准确率、契约合规率与 `/tmp` 跨环境复跑率全面领先，调用次数与耗时显著压缩，零源码翻查与零漂移。
