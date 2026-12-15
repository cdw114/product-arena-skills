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
| `SKILL.md` | Agent 执行入口：定义 6 条不可违背的科研与工程护栏及 Stage 0–4 标准命令流程 |
| `scripts/run_cleaning.py` | 统一 CLI 入口（支持 `discover`、`compile-rules`、`clean`、`report`、`verify`、`package`、`run`、`check-package`） |
| `scripts/case_discovery.py` | Stage 0：动态扫描 `/input/`、`case.json`、`task.md` 与 `environment/resources.yaml`（不假设 `quality-gold.md` 等未声明文件），无损探测编码/乱码/分隔符/表头表尾与宽长表结构，锁定 `output_contract` 并早写诚实中间态 `result.json` |
| `scripts/encoding_io.py` | 非破坏性多格式读取器（CSV/TSV/TXT/JSON/JSONL、纯标准库 XLSX、只读 SQLite 与纯标准库 YAML 回退解析），实现 BOM/GB18030/CP1252 识别、可逆科学符号乱码修复、表头表尾剥离与 ragged rows 追踪 |
| `scripts/units.py` | 28 位 `decimal.Decimal` 精确单位引擎：覆盖质量、体积、长度、面积、时间、仿射温度（`°C`/`K`/`°F`）、压强、能量、功率、频率、质量浓度、摩尔浓度、质量分数与无量纲比例，支持自定义因子、显式 MW 介导的摩尔-质量换算及逐条反向换算（round-trip）可逆性检验 |
| `scripts/rule_compiler.py` | Stage 1：从数据字典、指标级单位/QC 规则、工单及 Stage 0 清单编译外置 `cleaning_rules.json`，强制校验防擅自填补（`allow_imputation: false`）与防汇总表总体推断护栏 |
| `scripts/clean_engine.py` | Stage 2：确定性清洗主引擎，同时支持宽表列级规则与长表指标级（`metric + value + unit`）规则、10 类缺失/删失语义分级（保护真值 `0`）、两层质控（Layer 1 物理/跨列硬约束 + Layer 2 去重后严格只标记不改值的 IQR/MAD 提示性筛查）、批次安全精确/近似去重与 `pk_conflict` 隔离，输出全量细胞级 `change_log.jsonl` |
| `scripts/quality_report.py` | Stage 2.5：直接重读磁盘上已落盘的清洗表与审计表生成 `quality_report.json` 与 `quality_report.md`，从机制上消除报告与结果表数字漂移 |
| `scripts/verify_reconciliation.py` | Stage 3：独立 8 项磁盘级对账验证器（行分区守恒、报告-清洗表数字全等、细胞级修改日志零遗漏、单位反向可逆、零未授权填补、主键完整与冲突记账、输出 UTF-8/无 BOM/无残留乱码、契约与产物 SHA-256 校验），任一项不通过即退出码 `2` |
| `scripts/result_packager.py` | Stage 4：组装并复核 `/app/output/result.json`，动态对齐 `case.json` 中的 `output_contract` 字段与文件清单，诚实标注 `status`、`uncertainty`、`limitations` 与 `manual_review_items` |
| `references/*.md` | 完整分类学、护栏策略、异常处置矩阵与 `cleaning_rules.json` / 对账契约文档 |
| `examples/minimal_case/` | 独立可运行的最小合成示例（明确标明为示例，非正式测试答案） |

### 2. 核心方法创新点

1. **科研语义护栏内嵌于规则编译与独立验证双闭环**：默认锁定 `data_granularity: "published_aggregate_table"`、`allow_imputation: false`、`allow_population_inference: false`；`verify_reconciliation.py` 会重新读取原始磁盘文件逐单元格核对，任何未经工单授权的静默填补或未记入 `change_log.jsonl` 的改动都会直接触发阻断报错。
2. **宽表/长表双模精确十进制单位换算与删失限同步换算**：不仅用 `Decimal` 避免二进制浮点误差并逐条做反向可逆校验，还将左删失字符串（如 `<50 ug/L`）的检测限在审计元数据中同步换算为目标单位（`<0.05 mg/L`），同时保持数值列空值不伪造点估计。
3. **去重先于分布筛查、主键冲突零静默**：先做 Layer 1 物理/跨列质控，再做精确去重与单位统一后的近似去重及 `pk_conflict` 隔离，最后仅在幸存记录上运行非破坏性 Layer 2 提示性分布筛查（IQR / MAD），避免重复行或冲突行扭曲分位数并杜绝误删真实极端值。
4. **磁盘重读式零漂移报告与独立 8 项防篡改核验**：报告不依赖内存缓存，而是独立重读磁盘文件计算并接受 8 项数学守恒校验，保证报告每一项统计量与最终清洗表严格一致。

### 3. 标准调用方式

```bash
S=/skills/weekly-skill
python3 -B "$S/scripts/run_cleaning.py" discover --input-dir /input --out-manifest /app/work/case_manifest.json --init-result /app/output/result.json
python3 -B "$S/scripts/run_cleaning.py" compile-rules --manifest /app/work/case_manifest.json --out /app/work/cleaning_rules.json
# Agent 对照 task.md、字典与工单审阅并微调 /app/work/cleaning_rules.json 后校验：
python3 -B "$S/scripts/run_cleaning.py" compile-rules --validate /app/work/cleaning_rules.json
python3 -B "$S/scripts/run_cleaning.py" run --rules /app/work/cleaning_rules.json --out-dir /app/output --work-dir /app/work --case-json /input/case.json
```

他人复跑仅需一条命令：`python3 -B "$S/scripts/run_cleaning.py" run --rules /app/output/cleaning_rules.json --out-dir <new_out_dir>`。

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
| **S8 真数据压测回归套件（多 Sheet `.xlsx` + *Lancet* 中圆点小数 + 电化学电流密度 + 万行规模）** | ① 纯标准库与 `openpyxl` 双路径解析绝对路径 `Target="/xl/worksheets/sheetN.xml"` 多 Sheet `.xlsx` 并自动发现/编译全部非空工作表；② 数字间 *Lancet* 中圆点小数（`1·59`/`0·0012`/`3·7`/`7·4`/`<0·05`）精准规范为标准小数且不误伤单位中点（`mA·cm⁻²`）；③ 电化学复合单位（`mA/cm² ↔ A/m²` 精确因子 `10`、`mV ↔ V`）使 `-2.90 mA/cm2` 与 `-29.0 A/m2` 识别为等价重复而非冲突；④ 对 `10,000` 行长表端到端清洗约 `3.4–3.6 s` 完成并精确拦截单单元格静默篡改（`exit 2`） | 全部通过（8/8 对账全通过，`ppt_test_venv` 与纯标准库 `D:\python\python.exe -B` 输出完全一致） |

### 2. 本地合成案例朴素基线 vs 本 Skill 对照观测（S1：13 条数据行 + 表头表尾）

| 核查指标 | 典型朴素通用脚本（模拟常见基础 Agent 做法） | 加载 `scientific-data-cleaning` Skill |
|---|---|---|
| 表头前说明/表尾脚注 | 默认 CSV 读取器将说明行误读为表头（列错位） | 准确剥离 1 行表前说明与 1 行表尾脚注并记入日志 |
| 缺失/删失/哨兵处置 | 将 `ND`/`<50`/`12.5*` 视作缺失强行均值填补（3 处未授权填补），且 `-999` 未识别导致均值污染为 `1198.863` | 严格分级（真值 `0` 保留，`ND`/`<50 ug/L`/`-999` 规范为空且保留删失界限），**0 处未授权填补** |
| 编码乱码与单位统一 | 6 处单位未统一或残留 `Âµg/mL`/`Â°C` 乱码 | 2 处乱码可逆修复，4 处跨单位换算 100% 通过反向可逆校验 |
| 重复、批次与冲突 | 漏检 2 组单位等价重复；1 组主键冲突（`18.2` vs `24.9`）静默留在表中 | 准确去除 2 条等价重复，保留不同批次 `B2` 记录，隔离 1 组冲突至 `conflicts.csv` |
| 报告与表一致性检验 | 无独立对账校验（0/8） | **8/8 独立磁盘对账校验全通过** |

### 3. 已知限制与诚实说明

- **分子式/分子量依赖**：未在字典或指标规则中给出 `molecular_weight_g_mol` 时，本 Skill 拒绝猜测摩尔浓度与质量浓度的换算，而是如实标记 `requires_molecular_weight` 交由人工或工单补全。
- **歧义日期与欧式小数逗号**：在字典未声明 `date_format` 或 `decimal_mark: ","` 时，对 `03/04/2024`（月日均 ≤ 12）或 `12,34` 等二义写法拒绝臆测，统一标疑并保留原始字符串。
- **PDF 原文交叉核对**：本 Skill 聚焦结构化表清洗与规则核验；若具体案例工单要求对照原始 PDF 论文表格人工核实冲突数值，需由调用 Agent 结合运行环境中的 `pdf-text-tool` 读取实际 PDF 页面后再在工单规则或 `extra_contract_fields.json` 中记录确凿依据。
