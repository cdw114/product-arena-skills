# 术语一致性（Terminology）

术语漂移是整段重写的第二大事故：引言叫"钙钛矿太阳能电池"，方法里变"钙钛矿电池"，讨论里又成"PeSCs"。读者以为是三个东西。

## 1. 先建表，再编辑

`run_case.py init` 优先读案例的 `glossary` 字段或 `glossary_path`、`glossary_file` 指定的 JSON 文件。其他格式的术语表由编辑人员读入，录成下列结构。材料没有术语表时，脚本会给出词频候选，编辑前按语境确认。

```json
{
  "version": "glossary/v1",
  "lang": "zh",
  "terms": [
    {"preferred": {"zh": "钙钛矿太阳能电池", "en": "perovskite solar cells"},
     "variants": ["钙钛矿电池", "PeSCs", "PSCs", "perovskite solar cell device"],
     "count": 7, "status": "confirmed"}
  ]
}
```

规则：
- 一个概念**只有一条** `preferred`；其他写法全放 `variants`。
- 候选术语只是起点，来自词频，不保证是术语。缩写、方法名、材料名、性能指标优先确认。
- 任务给了术语表/期刊词汇表 → 直接采用，`status: provided`。
- 无法判断两个用法是否指向同一概念时，保留原文用词，标记 `status: conflict`，交作者确认。

## 2. 中英对齐

- 填写原文语言中的首选术语。任务涉及双语且已有可靠对应词时，再填写另一语言的名称。
- 缩写按原文定义或用户提供的术语表展开。学科语境不足时保留缩写，请作者确认。
- 不要把英文缩写"翻译"成中文（DFT → 密度泛函理论 可以，但之后全篇用 DFT 还是中文要统一）。

## 3. 缩写首次出现

格式：中文全称（English full name, ABBR）。例：`密度泛函理论（density functional theory, DFT）`。
首次出现之后只用缩写；摘要与正文各自算一次首次（摘要里定义过，正文第一次仍需再定义，多数期刊如此；以 style guide 为准）。
审计不检查缩写首次出现，需人工看一遍。

## 4. 一致性回扫（编辑后、verify 前）

1. 填好 `glossary.json` 后运行 `verify`，在 `glossary_violations_revised` 中查看残留变体及位置。正式改稿中残留的已确认术语会触发 `partial`。词频候选和歧义项留待编辑判断。
2. 查看上下文，确认变体确实指同一概念，再统一为首选术语。需要台账时记录 `edit_type=terminology`。
3. 对有意保留或存在歧义的用法，按位置说明依据。

预算提示：如果 `verify` 已经跑过两次且预算紧张，残留的 variant 在 `limits` 里列出，`status=partial`。

## 5. 什么算术语、什么不算

算：材料名、方法名、仪器名、性能指标、模型/数据集名、领域专有概念（"缺陷态密度"、"非辐射复合"）。
不算：普通动词名词（"研究表明"、"性能提升"）、连接词、评价词。这些归 register / word_choice。

## 6. 跨章节漂移检测（人工）

英文候选术语由大写短语和全大写缩写组成，中文由 2–6 字重复字串组成。编辑后用 `edit_brief.candidate_terms` 快速扫一遍改文：
- 同一候选在改文中是否出现了大小写不同的变体（`Perovskite` / `perovskite` 在句中位置不同是正常的，句中一律小写）。
- 连字符变体（`thin-film` vs `thin film`）要统一，按 style guide。
- 英文复数/单数（`devices` vs `device`）按语法需要，不算漂移。
