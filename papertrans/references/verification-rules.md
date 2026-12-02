# 核验规则（verify.py）

每段独立核验，输出 `pass | warn | fail`；有任一 fail 级问题即 `fail`，否则有 warn 即 `warn`。

| 规则 | 级别 | 判定 | 典型原因 |
|-|-|-|-|
| `missing_translation` | fail | 该段 id 不在 translations.json 或译文为空 | 漏段 |
| `placeholder_missing` | fail | 某个 `⟦K#nnnn⟧` 在译文中出现 0 次 | 模型把占位符"翻译"了、删了 |
| `placeholder_unexpected` | fail | 译文出现不属于本段的占位符编号 | 段落错位、复制了别段 |
| `placeholder_duplicated` | fail | 同一占位符出现 ≥2 次 | 模型重复 |
| `placeholder_order_changed` | warn / info | NUM/CITE/REF/MATH 占位符的相对顺序有变化。与当前译文绑定的语义复核覆盖全部交换对时，记录为 `info` | 查看 `pairs`，逐对确认数字仍属于原对象 |
| `placeholder_leftover` | fail | 装配后仍残留 `⟦..⟧`（编号不存在） | 模型编造了占位符 |
| `numbers_missing` / `numbers_added` | fail / warn | 原文与译文的**数字多重集**比较（兼容 Unicode 上下标、排除嵌在原文标识符中的数字如 newstest2014） | 译错数值；`added` 常由"2 → 两个"之外的补充造成，人工看 |
| `units_missing` | warn | 原文紧跟数字的单位在译文中找不到 | 单位被改写（mg → 毫克 允许：中文字"毫克"不在检查集，会误报 warn，可接受） |
| `xref_mismatch` | fail | 跨语言规范化后的 `Fig. 3 / 图 3 / Table 2 / 表 2 / Eq. (4) / 式 (4) / §2.1 / 第 2.1 节` 多重集不一致 | 交叉引用被改写/丢失 |
| `citation_mismatch` | fail | `[12]`、`(Smith et al., 2020)` 与真引文上标多重集不一致（排除 `10^{-9}`、`mean^{0}` 等数学/零值上标） | 引用编号被改 |
| `term_source_leaked` | warn | TERM 占位符之外，译文里又出现了术语原形（支持 `analysis/analyses`、`loss/losses`、`matrix/matrices` 等词形变化；豁免锁定的双语括注译名如 `随机失活（dropout）`） | 译者绕过术语表 |
| `negation_possibly_dropped` | warn | 原文否定词数 > 回填后译文中目标语否定词数（自动过滤"非线性 / 不同 / 无监督"等固定构词） | 漏译 not/without/failed to |
| `hedging_possibly_dropped` | warn | 原文 ≥1 个模糊限制词、译文 0 个 | may/suggest 被译成肯定句 |
| `numeric_pair_mismatch` | fail | `respectively` 结构中 2–4 个实体与百分比/数值的配对顺序在译文中发生错换 | "A 和 B 分别…"译错对应数值 |
| `numeric_pair_mismatch` / `significance_denominator_ambiguous` | fail / warn | 对共享评估总体的整体占优与显著占优比例，检查数字是否互换，或译文是否以「其中」引入不同的分母 | 显著占优的比例被误译为在整体占优的子集内计算 |
| `quantity_unit_duplicated` | warn | 回填后的数值仍紧跟重复单位或百分号。与保护项完全相邻且可确定的重复后缀由回填去除并记录 | 数值保护项已经包含单位，译文又追加同一单位 |
| `too_short_possible_omission` / `too_long_possible_padding` | warn | 译文/原文长度比超出语言带（zh: 0.22–1.3） | 漏句、加解释 |
| `translator_unsure` | info | `[待确认: …]` / `[UNSURE: …]`（仅 info 级别，不单独使 `verdict` 变为 `warn`；检查数字/引用/单位/术语泄漏/长度比前会自动剥离该注释） | 译者显式标注，计入 `unsure_markers` 进人工清单 |

## 程序核不出来的一类错误

占位符只保证"值不丢、不改、类型不混"，**不保证值贴在正确的名词上**："score of 41.8 after training for 3.5 days" 若译成"训练 41.8 后取得 3.5 days"，占位符完整且顺序一致，所有规则都通过。兜底：prompt 第 7 条要求译者逐个核对 ⟦NUM⟧ 邻接的名词；warn 段进人工清单；`bilingual.json[].marks` 逐项可对照。

## 文档级

| 项 | 说明 |
|-|-|
| `placeholder_integrity` | found/expected，所有段合计 |
| `duplicate_groups` | 译文完全相同（>30 字）的段组，几乎必是复制错误 |
| `term_consistency`（assemble） | 每个 approved 术语：锁定译名出现次数、原形泄漏次数、是否一致；整体 `consistency_rate` |
| `status` | `success`：无 fail、无缺段；`partial`：有 fail/缺段但有译文；`failed`：无译文 |

## 处置顺序

1. 先修 fail（重译该段 → 更新 translations.json → 重新 verify），预算内最多一轮。
2. warn 逐条看：真丢了否定/单位就重译；表达差异就保留并留在 `uncertainty.warn_segments`。
3. `duplicate_groups` 必看，重译其中一段。
4. 仍有 fail 且预算紧张 → 停止，assemble 出 `partial`，fail 段在 `uncertainty.fail_segments` 中逐段可查。

## 阈值可调

- 长度带：`verify.LENGTH_BAND`
- 否定/限制词表：`NEG_SRC / NEG_TGT / HEDGE_SRC / HEDGE_TGT`
- 占位符保护范围：`translate.build_batches(kinds=...)`
