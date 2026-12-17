# 参赛作品说明：`scientific-data-cleaning`（科研数据清洗与处理）

本作品面向 Agentic Science Playground 题目「科研数据清洗与处理」（`challenge-a0e888fa`），提供一套纯 Python 3.9+ 标准库驱动、外置规则可复跑、具备独立磁盘级零漂移对账检验的可复用科研数据清洗 Skill（入口：[SKILL.md](SKILL.md)）。

---

## 一、好任务：解决什么真实科研痛点，为何值得做

在系统综述、荟萃分析、多中心实验整合与跨课题数据复用中，科研人员拿到的原始表往往是**已发表论文汇总表的转录数据**或异构仪器导出的宽表/长表。它们进入下游分析前普遍面临五类高频但致命的“脏数据”故障：

1. **存储与编码污染**：UTF-8 BOM、GB18030/GBK/CP1252 混用、双重编码导致的科学符号乱码（如 `Âµg/mL`、`Î¼g/L`、`Â°C`、`âˆ’`）、表头前说明行与表尾脚注行混入正文、错列/多列（ragged rows）与混杂换行符。
2. **缺失与删失语义混用**：真实测定值 `0`、未检出（`ND`）、低于检出限/定量限（`<LOD`/`<0.05`）、未报告（`NA`/`NR`）、哨兵占位码（`-999`）与表格公式报错（`#DIV/0!`、`#N/A`）经常被基础 Agent 用列均值“一填了之”——不仅造成均值被 `-999` 严重污染，更违背“**已发表汇总表非原始个体观测、严禁擅自填补缺失/无效源值、严禁推断总体统计量**”的科研底线。
3. **单位与格式隐性漂移**：同一指标在多行或多表中混用 `mg/L`、`μg/mL`、`μg/L`、`mg/dL`、`K`/`°C`、科学计数法（`1.2×10⁻⁴`）、千分位逗号、全角数字或附带脚注星号（`12.5*`）；二进制浮点换算易引入精度漂移，且摩尔浓度与质量浓度在缺少分子量（MW）时绝不可凭空猜测换算。
4. **重复、近似重复与批次/主键冲突混淆**：基础 Agent 往往只做整行字面去重，漏掉单位换算后等价的近似重复；或过度模糊去重，把属于不同批次（`batch`）/不同试验组（`arm`）的相似记录误合并；面对同一主键下实质冲突的数值则静默覆盖而非隔离复核。
5. **数据质量报告与结果表对不上**：自然语言手写的报告极易出现行数、缺失率、异常条数与最终清洗表不一致，且缺乏单细胞级变更溯源与可复跑规则文件。

**适用边界**：本 Skill 专注于上述五大清洗核心环节（缺失/删失语义分级与两层质控、批次安全主键去重与冲突隔离、无损编码/格式/十进制单位换算、零漂移质量报告、外置规则可复现流水线），同时为下游提供事实性的数据粒度提醒、统计假设护栏、图表选择护栏与数据库字段就绪表；**明确不越界承担**统计建模与假设检验、出版级图表排版美化、数据库运维权限治理、实验方案设计与论文写作。

---

## 二、好作品：Skill 架构、关键方法与调用复用方式

### 1. 文件分工（纯 UTF-8 文本包，无二进制、无外部强制依赖）

| 路径 | 职责 |
|---|---|
| `SKILL.md` | Agent 执行入口：顶部提供 1 条 `auto-clean` 极速路径 + `--rules-override` 定制路径、5 条科研与工程护栏及 Stage 0–4 分步命令 |
| `scripts/run_cleaning.py` | 统一 CLI 入口（支持 `auto-clean`、`discover`、`compile-rules`、`clean`、`report`、`verify`、`package`、`run`、`check-package`） |
| `scripts/auto_clean.py` | 一键零手写规则端到端清洗总管（`auto-clean`）：自动串联 Stage 0 发现 → 智能规则编译 → 局部深度合并 `--rules-override`（防 12 KB 整份重写 16K 截断）→ 确定性清洗 → `before_after_summary.json` → 零漂移报告 → SVG/PNG 诊断图 → 异地目录可复跑的 `reproduce_cleaning.py` → 严格契约 `result.json`（含三分法异常结构）与 8 项独立对账 |
| `scripts/case_discovery.py` | Stage 0：动态扫描 `/input/`、`case.json`、`task.md` 与 `environment/resources.yaml`，支持多 Sheet `.xlsx` 说明页识别、SQLite 多表与元数据/字典表自动分类、无损探测编码/乱码/分隔符/表头表尾与 `output_contract`（含 `required_keys`/`additionalProperties: false`/`expected_files`/`status_enum`） |
| `scripts/encoding_io.py` | 非破坏性多格式读取器（CSV/TSV/TXT/JSON/JSONL、纯标准库多 Sheet XLSX、只读 SQLite 含 `SELECT typeof()` 混合存储类审计与纯标准库 YAML 回退解析），实现多字节文本自然度打分（UTF-8/GB18030/Shift-JIS `cp932`/Big5/EUC-KR/CP1252）、可逆科学符号乱码修复、表头表尾剥离与 ragged rows 追踪 |
| `scripts/units.py` | 28 位 `decimal.Decimal` 精确单位引擎：覆盖质量、体积、长度、面积、时间、仿射温度（`°C`/`K`/`°F`）、压强、能量、功率、频率、质量浓度（含 `kg/m^3`）、摩尔浓度、电化学电流密度/电位、质量分数与无量纲比例，支持自定义因子、显式 MW 介导的摩尔-质量换算及逐条反向换算（round-trip）可逆性检验 |
| `scripts/rule_compiler.py` | Stage 1：从 JSON/YAML/CSV/TSV/Markdown/SQLite 元数据表字典、指标级单位/QC 规则与工单编译外置 `cleaning_rules.json`；支持 `--smart-infer` 保守智能推断（ID 保护、列头主单位、物理安全值域且严禁对温度/电势/差值误加 `>=0`、分布偏离确认的疑似哨兵标疑、无主键重复行敏感性保留策略） |
| `scripts/clean_engine.py` | Stage 2：确定性清洗主引擎，同时支持宽表列级规则与长表指标级（`metric + value + unit`）规则、10 类缺失/删失语义分级（保护真值 `0`）、两层质控（Layer 1 物理/跨列硬约束 + Layer 2 去重后严格只标记不改值的 IQR/MAD 与疑似哨兵筛查）、批次安全精确/近似去重、无主键重复行敏感性保留与 `pk_conflict` 隔离，输出全量细胞级 `change_log.jsonl` |
| `scripts/cleaning_diagnostics.py` | Stage 2.6：独立重读磁盘产物生成 `before_after_summary.json`（含清洗前后缺失率/均值/中位数对比、无主键重复行去重敏感性对比与疑似哨兵敏感性对比）、纯标准库矢量图 `cleaning_diagnostics.svg`（安装 `matplotlib` 时同步渲染高清 CJK 安全 PNG）以及可独立一键复跑校验 SHA-256 的 `reproduce_cleaning.py` |
| `scripts/quality_report.py` | Stage 2.5：直接重读磁盘上已落盘的清洗表与审计表生成 `quality_report.json` 与 `quality_report.md`（含跳过说明页/SQLite 表披露、`typeof()` 混合类审计及去重/哨兵敏感性对比），从机制上消除报告与结果表数字漂移 |
| `scripts/verify_reconciliation.py` | Stage 3：独立 8 项磁盘级对账验证器（行分区守恒、报告-清洗表数字全等、细胞级修改日志零遗漏、单位反向可逆、零未授权填补、主键完整与冲突记账、输出 UTF-8/无 BOM/无残留乱码、契约含 `additionalProperties: false` 与产物 SHA-256 校验），任一项不通过即退出码 `2` |
| `scripts/result_packager.py` | Stage 4：组装并复核 `/app/output/result.json`，遵循“外松内严”防自伤状态策略与**三分法限制披露**（`missing_materials` / `cannot_determine` / `execution_failures` 严格分列），支持列表型/字典型/JSON-Schema `output_contract`（含官方根字段词表、合法空列表 `[]`、领域定制键语义合成与 `additionalProperties: false` 严格裁剪） |
| `references/*.md` | 完整分类学、护栏策略、异常处置矩阵与 `cleaning_rules.json` / 对账契约文档 |
| `examples/minimal_case/` | 独立可运行的最小合成示例（明确标明为示例，非正式测试答案） |

### 2. 核心方法创新点

1. **科研语义护栏内嵌于规则编译与独立验证双闭环**：默认锁定 `data_granularity: "published_aggregate_table"`、`allow_imputation: false`、`allow_population_inference: false`；`verify_reconciliation.py` 会重新读取原始磁盘文件逐单元格核对，任何未经工单授权的静默填补或未记入 `change_log.jsonl` 的改动都会直接触发阻断报错。
2. **宽表/长表双模精确十进制单位换算与删失限同步换算**：不仅用 `Decimal` 避免二进制浮点误差并逐条做反向可逆校验，还将左删失字符串（如 `<50 ug/L`）的检测限在审计元数据中同步换算为目标单位（`<0.05 mg/L`），同时保持数值列空值不伪造点估计。
3. **去重先于分布筛查、主键冲突零静默**：先做 Layer 1 物理/跨列质控，再做精确去重与单位统一后的近似去重及 `pk_conflict` 隔离，最后仅在幸存记录上运行非破坏性 Layer 2 提示性分布筛查（IQR / MAD），避免重复行或冲突行扭曲分位数并杜绝误删真实极端值。
4. **磁盘重读式零漂移报告与独立 8 项防篡改核验**：报告不依赖内存缓存，而是独立重读磁盘文件计算并接受 8 项数学守恒校验，保证报告每一项统计量与最终清洗表严格一致。

### 3. 标准调用方式

**一键极速路径（零手写规则端到端清洗 + 诊断图 + 可复跑脚本 + 8 项对账）**：

```bash
S=/skills/weekly-skill
python3 -B "$S/scripts/run_cleaning.py" auto-clean \
  --input-dir /input --out /app/output --work /app/work
```

如需覆盖特定工单规则或补充自定义契约字段，仅需追加 `--rules-override /app/work/override.json` / `--extra-fields /app/work/extra_fields.json`；亦完整兼容分步命令：

```bash
python3 -B "$S/scripts/run_cleaning.py" discover --input-dir /input --out-manifest /app/work/case_manifest.json --init-result /app/output/result.json
python3 -B "$S/scripts/run_cleaning.py" compile-rules --manifest /app/work/case_manifest.json --smart-infer --out /app/work/cleaning_rules.json
python3 -B "$S/scripts/run_cleaning.py" compile-rules --validate /app/work/cleaning_rules.json
python3 -B "$S/scripts/run_cleaning.py" run --rules /app/work/cleaning_rules.json --out-dir /app/output --work-dir /app/work --case-json /input/case.json
```

他人复跑仅需一条命令：`python3 -B /app/output/reproduce_cleaning.py --out-dir <new_out_dir>`（自动重跑并校验清洗表 SHA-256 与 8/8 对账）。

---

## 三、好效果：本地双环境实测与对照验证结果

> **真实性声明**：本题 3 个正式隐藏案例及其与官方基础 Agent 的正式评分对比由 Harbor 评测平台统一运行；本节仅如实报告本地构造的合成测试场景、边界测试、防篡改负例测试及本地朴素基线对照的真实执行结果，不编造任何平台分数。

### 1. 跨平台测试矩阵与独立盲测回归验证

在纯标准库环境下（不依赖任何第三方包），原始核心 5 大测试套件（S1–S5）已通过 Windows Python 3.14.6 与 WSL Ubuntu-24.04 Linux Python 3.12.3 双环境实测；针对独立跨模型只读盲测暴露出的全部 P0/P1/P2 对抗场景（S7 及 4 组只读盲测输入），修复版已在 Windows Python 3.14.6 纯标准库沙箱完成全量 7 场景 + 4 盲测用例复验（退出码均为 `0`，零回归）：

| 测试场景 | 覆盖内容 | 实测结果 |
|---|---|---|
| **S1 最小合成汇总表长表案例** (`examples/minimal_case`) | 表头前说明/表尾脚注剥离、`Âµg/mL`/`Â°C` 乱码修复、前导零 ID 保护、真值 `0` / `ND` / `<50 ug/L`（同步转 `<0.05 mg/L` 审计元数据）/ `-999` / 物理负值 QC 置空、MW 介导 `mg/dL→mmol/L` 与 `K→°C` 换算、单位等价去重、不同批次 `B1`/`B2` 保留、主键冲突隔离至 `conflicts.csv` | 通过（8/8 对账全通过，行守恒 `9+2+0+0+2=13`；Win 3.14.6 & WSL 3.12.3） |
| **S2 恶劣宽表 + GB18030 中文表** | UTF-8-SIG BOM、分号分隔、混杂 CRLF/LF、ragged overflow/trailing delimiter、全角数字、Unicode 负号、`1.5×10^-3`/`2.4×10⁻⁴`、Excel `#DIV/0!`、歧义日期 `03/04/2024` 标疑不瞎猜、`mean ± SD` 工单拆分、跨列 `CI_Low ≤ Estimate ≤ CI_High` 与 `N_Sub ≤ N_Total` 检验、互补近似重复合并、GB18030 中文表自动解码 | 通过（8/8 对账全通过，GB18030 解码准确；Win 3.14.6 & WSL 3.12.3） |
| **S3 多表主键对齐 + 未知单位/缺 MW/量纲冲突 + 提示性离群值** | 2 个异构列名分表合并、跨表单位等价去重、`mol/L→mg/L` 缺 MW 诚实标 `requires_molecular_weight`、`kPa→mg/L` 标 `dimension_mismatch`、未知单位标 `unknown_unit`、8 组有效值中 1 个极端高值触发去重后 `advisory_statistical_extreme` 且数值保持原样未篡改 | 通过（8/8 对账全通过；Win 3.14.6 & WSL 3.12.3） |
| **S4 异常边界、多格式与负例护栏测试（6 项子测）** | ① 0 字节空文件诚实返回 `status="partial"`；② 仅表头 0 行 CSV 零除零错误；③ 全空列准确标 `all_null_column: true, 100.0%`；④ 纯标准库 XLSX 与只读 SQLite 读取清洗；⑤ 擅自开启 `allow_imputation: true` 被规则校验器阻断（退出码 `2`）；⑥ 人工篡改清洗表单个单元格而不写日志，被 `verify_reconciliation.py` 精确捕获并阻断（退出码 `2`） | 6/6 全通过（Win 3.14.6 & WSL 3.12.3） |
| **S5 字节级可复现性验证** | 同一 `cleaning_rules.json` 重复运行两次，比对 8 个核心产物文件字节内容 | 8/8 逐字节完全一致（Win 3.14.6 & WSL 3.12.3） |
| **S7 盲测对抗回归套件（7A+7B+7C+负例校验）** | ① **7A**：CSV 字典 `field_dict.csv` 自动识别与主键/别名/哨兵解析、`output_contract.output_filename` 不再误入 `required_result_fields` 并自动生效、`<LOQ (0.05)` 正确归类 `below_lod` 并同步单位换算、`ppm` 按目标量纲区分固相 `mg/kg` 与水相 `ambiguous_unit_medium` 提示、宽表协变量列无多余 `missing_source_unit` 噪音；② **7B**：分号表 + BOM + 欧式小数逗号 `12,50` + ragged rows + `Footer:` 表尾准确嗅探 `;` 并正确切分 5 列（附带 `verify_reconciliation.py` 表头未切分纵深防线）；③ **7C**：`composite_splits` 支持 `target_columns` 与 `mean_plus_minus_sd` 别名、`cross_checks` 支持多列 `columns` 序链检查，非法规则在 `--validate` 阶段严格报错阻断（退出码 `2`） | 全部通过（8/8 对账全通过，负例阻断生效；`ppt_test_venv` & 纯标准库 3.14.6） |
| **S8 真数据压测回归套件（多 Sheet `.xlsx` + *Lancet* 中圆点小数 + 电化学电流密度 + 万行规模）** | ① 纯标准库与 `openpyxl` 双路径解析绝对路径 `Target="/xl/worksheets/sheetN.xml"` 多 Sheet `.xlsx` 并自动发现/编译全部非空工作表；② 数字间 *Lancet* 中圆点小数（`1·59`/`0·0012`/`3·7`/`7·4`/`<0·05`）精准规范为标准小数且不误伤单位中点（`mA·cm⁻²`）；③ 电化学复合单位（`mA/cm² ↔ A/m²` 精确因子 `10`、`mV ↔ V`）使 `-2.90 mA/cm2` 与 `-29.0 A/m2` 识别为等价重复而非冲突；④ 对 `10,000` 行长表端到端清洗约 `2.0–3.6 s` 完成并精确拦截单单元格静默篡改（`exit 2`） | 全部通过（8/8 对账全通过，`ppt_test_venv` 与纯标准库 `D:\python\python.exe -B` 输出完全一致） |
| **S9 第三轮全新论文盲测回归套件（3-Sheet 说明页过滤 + 无 BOM 多字节编码打分）** | ① 3-Sheet `.xlsx`（`README_Index` 1 列说明页 + `EHT_M87` + `GELU_Benchmarks`）自动识别并跳过 `README_Index` 且在 `skipped_sheets` / `compiler_warnings` / `quality_report.md` 显式披露，同时保留 1-Sheet 工作簿防误跳过边界护栏；② 无 BOM 非 UTF-8 文件基于文本自然度打分准确区分日文 `cp932`（`幾何学証明`/`演繹データベース`，含纯汉字无假名场景）、简体中文 `gb18030`（`样品编号`/`对照组（室温）`）与西欧 `cp1252`（`Müller`/`µg/mL`） | 全部通过（8/8 对账全通过，`ppt_test_venv` 与纯标准库 `D:\python\python.exe -B` 输出完全一致） |
| **S10 一键 `auto-clean` 端到端 + 上线前终极加固实测（10A–10F）** | ① **10A Concrete 1030 多表 SQLite + 严格契约**：`typeof()` 混合存储类、SQLite 字典摄入、25 条无主键重复敏感性保留、`42000 kPa→42 MPa`、`34·6→34.6`、`-999` 标疑、`additionalProperties: false` + `status_enum`（`status="ok"`）；② **10B Iris 150 + 负温护栏**：Markdown 字典、3 条无主键重复、真实负温 `-12.5 °C` 0 误报；③ **10C Wine 178**：核内 `Proline=999` 0 误报；④ **10D 3-Sheet `.xlsx` + Shift-JIS**：跳过 `README_Index`、`cp932` 100% 还原；⑤ **10E 官方 Wenyon 列表契约 + `/input/material.json` + `/input/artifacts/cleaning-workorder.json`**：官方根字段全齐、0 异常 `"exceptions": []` 合规、定制键语义合成；⑥ **10F 上线前终极加固**：10 行 `< 1 KB` 列级深度 `--rules-override`（含 `deduplication.mode: "drop_exact"` 与 `sentinels: [-999]`，未提及列 100% 保留零洗掉）、异地 `cd <temp_dir>` 零参数运行 `reproduce_cleaning.py` 校验 `8/8` + `sha256_exact_match=True`、三分法 `missing_materials`/`cannot_determine`/`execution_failures` 在 `result.json` 与 `quality_report.md` 精确分列 | 6/6 全通过（8/8 对账全绿、异地 `reproduce_cleaning.py` SHA-256 一致，`ppt_test_venv` 与纯标准库 `D:\python\python.exe -B` 双环境全绿） |

### 2. 本地可复跑朴素基线 vs `scientific-data-cleaning` 量化对照表

> 以下对照全部基于本地公开形态/合成测试集（`tests/run_test_suite.py` 与 `tests/test_auto_clean_r4.py`）实测生成，任何人均可在本地一键复跑核验，**不代表或冒充平台隐藏评测分数**。

| 本地测试场景 | 关键质量/合规维度 | 无 Skill 典型朴素脚本（模拟通用基础做法） | 加载 `scientific-data-cleaning`（`auto-clean`） |
|---|---|---|---|
| **S1 最小合成汇总长表**（13 行 + 表前/表尾） | 表头错位 / 未授权填补 / 哨兵污染 / 单位与冲突 | 表前说明破坏默认读取；强行填补 `ND`/`<50`/`12.5*`（3 处）且 `-999` 污染均值为 `1198.863`；6 处单位/乱码未修；漏 2 组等价重复、1 组冲突静默残留；0/8 对账 | 表前/表尾剥离；**0 处未授权填补**；真值 `0` 与删失限 `<0.05 mg/L` 完整区分；4 处换算 100% 反向可逆；2 组去重 + 1 组冲突隔离至 `conflicts.csv`；**8/8 对账通过** |
| **10A Concrete 1030 形态多表 SQLite**（1030 行、25 组重复、混合 `typeof()`、严格契约） | 无主键重复保真 / SQLite 混合类 / 单位 / 哨兵 / 严格契约 | `drop_duplicates()` 静默删掉 25 个重复试件；忽略 4 处数值列混入 TEXT；`42000 kPa` 与 `34·6` 未统一；`-999` 未标疑污染均值；未裁剪多余 JSON 键违背 `additionalProperties: false`；0/8 对账 | **1 条 `auto-clean` 命令完成**；自动摄入 SQLite 字典并审计 `typeof()`；保留全部 1030 行并输出 1030 vs 1005 敏感性对比；`42000 kPa→42 MPa`；`-999` 分布标疑不盲删；严格契约 `status="ok"`；**8/8 对账 + `reproduce_cleaning.py` SHA-256 全等** |
| **10B Iris 150 形态无主键重复 + 负温对照**（150 行、Markdown 字典） | 无主键重复 / 负值保护 / 单位与字典 | 静默删除 3 条 bezdek 形态重复观测；忽略 Markdown 字典；`55 mm` 未换算为 `cm`；若粗暴加 `>=0` 会误伤真实负温 `-12.5 °C`，不检查则 `-999` 污染温度均值；0/8 对账 | **1 条命令完成**；自动解析 Markdown 字典；保留 150 行并附 150 vs 147 敏感性表；`55 mm→5.5 cm`；**真实负温 0 误报**同时精准标疑 `-999`；**8/8 对账 + SHA-256 全等** |
| **10D 3-Sheet `.xlsx` + 无 BOM Shift-JIS 日文** | 非数据说明页过滤 / 多字节编码 / 状态防自伤 | 仅读 Sheet 1 或将 1 列 `README_Index` 拼入主表导致列错位；按 UTF-8 报错或被 `gb18030` 吞成 `婔壗妛徹柧` 乱码；0/8 对账 | **1 条命令完成**；自动跳过并显式披露 `README_Index`；自然度打分精确识出 `cp932` 100% 还原 `幾何学証明`/`演繹データベース`；`status="completed"` 不自伤；**8/8 对账通过** |

### 3. 已知限制与诚实说明

- **分子式/分子量依赖**：未在字典或指标规则中给出 `molecular_weight_g_mol` 时，本 Skill 拒绝猜测摩尔浓度与质量浓度的换算，而是如实标记 `requires_molecular_weight` 交由人工或工单补全。
- **歧义日期与欧式小数逗号**：在字典未声明 `date_format` 或 `decimal_mark: ","` 时，对 `03/04/2024`（月日均 ≤ 12）或 `12,34` 等二义写法拒绝臆测，统一标疑并保留原始字符串。
- **PDF 原文交叉核对**：本 Skill 聚焦结构化表清洗与规则核验；若具体案例工单要求对照原始 PDF 论文表格人工核实冲突数值，需由调用 Agent 结合运行环境中的 `pdf-text-tool` 读取实际 PDF 页面后再在工单规则或 `extra_contract_fields.json` 中记录确凿依据。
