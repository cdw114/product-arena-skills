# 来源与双语核对

## 原始摘录与归一化

PDF 摘录保留提取时的字符形式，另记 PDF 文件、物理页、印刷页与段落起止句。`init` 保留基线哈希，生成 `normalization_map.json`，记录可识别的科学计数法原始片段、偏移、等价值和规则。审计识别行内公式、碎片式定界符、乘号与指数排版的等价形式。较复杂公式继续交原有公式审计。遇到未识别的提取碎片，记录具体来源并人工核对，避免修改基线迁就检查。

语言润色、新增事实和作者更正分别登记操作依据。补充材料能支持的数字或条件先进入证据说明。正文新增由任务授权决定。

## 关键条件与证据台账

可在 `ledger.json` 增加 `claim_checks` 数组。每项使用 `source_excerpt`、`revised_excerpt` 和 `required_terms`。两段摘录各自必须唯一定位，`required_terms` 中的原文条件必须在对应改文中保留。例如输入条件 `true blind` 可以成为必查短语。允许等义改写的条件由编辑回读两段摘录确认，避免把所有措辞冻结。逐项核对主体、指标、数值、条件、范围和证据归属。脚本仅核验可定位的片段与声明的条件，语义审核由编辑完成。

更正和补充材料使用可选的 `evidence_records` 数组，每项包含 `path`、`location`、`quote`、`target`、`reason`、`status`。`path` 指向相对于案例目录的本地证据摘录文件，PDF 证据先提取到可读文本并注明原 PDF 页码。脚本核对引文确实出现在该文本中，编辑核对其与原 PDF 一致。

`status` 支持 `already_applied`、`applied`、`unrelated`、`source_supported_addition`。前三者分别表示已吸收更正、本轮应用更正、与目标段无关。有正文对应的记录附 `revised_excerpt`。新增事实同时需要案例中 `allow_fact_additions` 为 `true`。证据记录形成追溯链，数值和公式变动仍接受受保护内容审计，记录本身不豁免检查。

同一材料的旧版与更正版可能在本地并存，按文件内容和更正位置判定适用性。保留平台原报、人工复核和最终计数各自的主语。相同指标符号在不同图、码型或数据集中的结果分别建项。引用方法段日期时说明它属于标准模型还是评测专用模型，来源冲突登记待确认。

## 双语生成和复核

简单任务仍可手写编号双语稿。需要反复编辑时，以最终 `revised.md` 作为主稿，每个空行分隔段对应一个 S/P 编号。将译文存入 `pairs.json` 的 `pairs` 数组，每项包含 `id` 和 `translation`。

运行 `python scripts/delivery_checks.py --manuscript revised.md --pairs pairs.json --output bilingual.md`，从主稿生成双语英文侧。工具在 `pairs.json` 写出每段的 `primary_sha256`。人工回读对应译文后，将该值登记到该项的 `reviewed_primary_sha256`，再次生成双语稿。主稿发生变更时，旧的复核哈希失效，成品标记相应段落需重审。交付前核对段落编号仍与内容对应。

双语验收保留数字、图号和引用的归属检查。显式的“X increases as Y decreases”与“X 随 Y 降低而增加”比较条件和结果方向，允许两种语言调整语序。其他复杂关系遇到告警时对照原句判断，记录尚待核对的位置。保持 `bilingual.md` 主稿侧与 `revised.md` 同步，再逐段确认主体、趋势、否定和因果归属。
