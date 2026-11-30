# refmgr-citations — 参考文献与引用管理 Skill

参赛提交：写作04｜参考文献与引用管理。

**安装**：把本目录整体放到 `/skills/weekly-skill/`（Harbor 约定）。入口 `SKILL.md`，脚本 `scripts/run_case.py`，纯 Python ≥ 3.8 标准库，无第三方依赖，无网络依赖（`--online` 可选）。

**快速运行**：
```bash
python scripts/run_case.py --input /input --out /app/output --task "renumber+dedup+convert:gbt7714+verify+consistency"
```

**核心能力**：
- **按任务组合执行**：支持 `verify:doi`、`verify`、`renumber`、`check`、`insert`、`dedup`、`convert:<fmt>`（支持同时导出多格式如 `convert:gbt7714+convert:bibtex`）与 `consistency`，全面支持 `.md`/`.txt`/`.tex`/`.docx`/`.pdf` 稿件及 BibTeX/RIS/JSON/CSV/CNKI 文献库。
- **编号与引用同步**：中英文混排 `word[1]`、叙事/括号著者-出版年、相邻 `[1][2]` 合并、图注与附录同步，支持回读校验。
- **可追溯去重**：arXiv 版本号归一化合并与完整作者补齐，预印本与正式版分离保留并通过 `version_links` 关联。
- **真实性与契约核查**：离线校验 DOI 格式、未来年份、逆序页码、占位符与编造风险，支持 Harbor `case.json` `output_contract` 字段映射与校验。

**目录**：
```text
SKILL.md                       工作流、Harbor 约定、硬规则、交付门禁
scripts/refmgr.py              规范模型：稿件/标记/文献库解析，GB/T 7714、APA 7、BibTeX、RIS 渲染
scripts/engines.py             dedupe / renumber / consistency / convert / verify / claim pairs
scripts/contract.py            Harbor case.json output_contract 解析、语义映射与校验
scripts/run_case.py            CLI：/input → /app/output（支持多格式导出、插入、模型判断合并）
references/rules.md            引用位置与形式规则、去重判据、论断判定标准
references/format-map.md       BibTeX/RIS/JSON/CNKI ↔ Entry 字段映射，GB/T & APA 7 渲染规则
references/failure-modes.md    基础 Agent 常见失败模式 → 本 Skill 处置 → 残余风险
references/surnames_zh_en.json 拼音↔汉字姓氏提示表（支持同音多字集，仅作去重提示）
examples/                      最小示例：输入 / 模型判断示意 / 示意输出
tests/                         离线回归测试集
```

**本地测试**：
```bash
python -B -X utf8 -m unittest discover -s tests -v
```
