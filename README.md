# Product Arena Skills

本仓库收录我在 [Bohrium Playground](https://play.bohrium.com) 产品竞技场各题目中提交的 Skill 作品，共 20 道题。
每个子目录对应一道题。打开其中的 `SKILL.md` 可查看调用方法、输入要求和交付格式。

## 作品索引

| 题目 | Skill | 中文名 | 做什么 |
|-|-|-|-|
| `阅读01` | [`weekly-skill`](./weekly-skill) | 文献文档解析 | 阅读01｜文献文档解析 — 把科学 PDF（论文/试题/中文报告，含扫描件）解析为带页码与坐标定位的结构化结果。 |
| `写作02` | [`academic-polishing`](./academic-polishing) | 学术语言润色 | Polish academic text (Chinese or English; journal paper, thesis, grant application, reviewer respons |
| `阅读03` | [`papertrans`](./papertrans) | 文献翻译 | Translate a scientific paper PDF into a paragraph-aligned bilingual document with enforced terminolo |
| `写作04` | [`refmgr-citations`](./refmgr-citations) | 参考文献与引用管理 | 参考文献与引用管理 Skill——对一份真实稿件 + 一份真实文献库做"挂得对 / 编得顺 / 收得净 / 对得上"四件事：识别需来源支撑的论断句并给出引用插入位置； |
| `写作08` | [`intrograph`](./intrograph) | 引言与相关工作写作 | 引言与相关工作写作——先建四本可核对的账（引用账、分组账、空白账、贡献-证据账），再据此写"研究背景 / 相关工作 / 研究空白 / 主要贡献"，最后用 18 项确定性核对逐条拦截"编造引用、无来源论 |
| `写作09` | [`methods-experiments-writer`](./methods-experiments-writer) | 方法与实验章节写作 | Turn scattered research materials (config files, training logs, code, dataset notes, README, paper)  |
| `阅读10` | [`paper-structured-notes`](./paper-structured-notes) | 文献总结与结构化笔记 | 将论文整理为带有章节、量化结果、证据位置和局限性的笔记。 |
| `写作13` | [`latex-build-doctor`](./latex-build-doctor) | LaTeX 写作与编译 | LaTeX 编译诊断与修复闭环——把「编不过」拆成可验证的根因与最小补丁：递归识别主文件/子文件/宏包/参考文献后端，选对引擎（pdfLaTeX / XeLaTeX / LuaLaTeX / late |
| `阅读14` | [`nanopublication`](./nanopublication) | Nanopublication | Extract atomic scientific claims (nanopublications) from a paper passage. |
| `阅读15` | [`literature-kg`](./literature-kg) | 文献知识图谱构建 | Build an evidence-backed literature knowledge graph from one or more paper corpora (JATS paragraph t |
| `科研绘图G04` | [`figure-text-bilingual-layout`](./figure-text-bilingual-layout) | 文字修正与中英双语排版 | 指导 AI 调用生图模型修正科研图片错字、数字、科学符号与单位并完成中/英/中英双语防遮挡排版，附 3x 放大核验与非目标图形保真检测。 |
| `科研绘图S06` | [`sci-artwork-export-preflight`](./sci-artwork-export-preflight) | 规范导出与文件检查 | 按给定的 JSON 技术规范调用 matplotlib 作图脚本导出 TIFF/PDF/EPS 科研图稿，并对磁盘真实文件执行尺寸、DPI、色彩（含纯 Python CMYK/Grayscale）、字体嵌入、透明度、线宽与完整性预检。 |
| `论文转PPT` | [`paper-to-academic-ppt`](./paper-to-academic-ppt) | 论文转学术 PPT | 将科研论文与伴随 SI/勘误、目标 `.pptx`/`.potx` 模板或起始稿重构为主张-证据式可编辑学术 PPT（v6.4 纯标准库 OOXML 组件引擎）：一步全量探针 300 DPI 无图注切图（兼容 Nature 竖线图注与多 PDF 隔离）、9 类原生视觉组件零静默丢弃排版、母版 SHA-256 严格守恒、页码/图表号/跨工况防拼接与科学红线门禁、非复读机讲稿、WCAG 对比度核验及独立契约审计。 |
| `科研绘图G01` | [`series-figure-unifier`](./series-figure-unifier) | 系列图的素材与风格统一 | 复用科研系列图素材并统一对象画法、图标、配色、线宽与字体，保留原科学内容与拓扑方向：支持长文本自动折行与越界审计、幂等术语表归一化、<1.5KB 增量计划补丁、6 种布局合成与 7 维一致性审计。 |
| `学术PPT生成与编辑` | [`academic-ppt-studio`](./academic-ppt-studio) | 学术 PPT 生成与编辑 | 面向科研汇报的学术 PPT 一键生成（auto-build）、外科式局部改稿（quick-edit）与 <1.5KB 增量补丁精修 Skill：兼容多形态契约与工单、母版与未改动页 SHA-256 零误伤证明、图表三分类闸门、三分法异常分桶及像素级导出自检。 |
| `科研数据清洗` | [`scientific-data-cleaning`](./scientific-data-cleaning) | 科研数据清洗与处理 | 面向已发表论文汇总表与多源科研数据的确定性一键清洗（auto-clean）Skill：支持编码自评分修复、0/ND/<LOD/哨兵零填补分级、列级 <1KB 增量规则覆盖、无主键重复敏感性保留、精确十进制单位换算、诊断图及异地零参复现。 |
| `统计分析与解读` | [`sci-stats-interpreter`](./sci-stats-interpreter) | 统计分析与结果解读 | 面向科研表格与只读 SQLite 数据库的一键端到端统计分析（auto-suite）Skill：留痕清洗与整型分组识别、正态/方差齐性假设自动路由检验与多重校正、显式否决误用方法留痕、<1KB 增量补丁精修、相关性/回归诊断图及异地零参复跑。 |
| `科研数据可视化` | [`sci-data-viz`](./sci-data-viz) | 科研数据可视化 | 面向科研表格与只读 SQLite 数据库的正交算子可验证可视化（v3.2.0 probe → viz_plan → render）Skill：多编码与删失解析、显式受控十进制 SI 单位统一、SQLite 多表 JOIN 与面板级队列过滤、ANOVA/精确 Welch ANOVA/Kruskal + Holm 检验、分层/整体/对数坐标 OLS 回归、CVD/灰度与字形/重叠审计、300DPI PNG/PDF/SVG 导出、1e-4 独立图-数复算及递归 JSON Schema 契约校验。 |
| `多步骤数据分析` | [`scientific-multistep-analysis`](./scientific-multistep-analysis) | 科研多步骤数据分析 | 面向多表科研数据与只读 SQLite 数据库的 6 阶段一键多步骤分析（run_pipeline）Skill：自动安全外键 LEFT JOIN、字典对齐血缘清洗、假设闸门检验与纯标准库 HC3 稳健回归、三路敏感性矩阵、同源四图、<1KB 增量补丁及异地零参复跑。 |
| `学术PPT模板适配` | [`academic-template-fit`](./academic-template-fit) | 学术 PPT 模板与格式适配 | 将学术论文、科研材料与旧稿迁入指定 PPTX/POTX 模板（v6.2 纯 Linux 评测容器适配版）：一步探针 300 DPI 自动无图注切图（含无 PyMuPDF 时 Poppler 降级切图）、跨模板原生可编辑图表与内嵌 .xlsx SHA-256 保真及四象限明暗自适应、9 类原生 OOXML 学术组件与右侧 Logo 障碍避让、真动态页码与零 AutoFit、严格契约裁剪/任意拒答枚举兜底与独立核验。 |

## 怎么用这些 Skill

这些 Skill 采用 Agent Skills 通用格式：一个目录 + 带 `name` / `description` 的 `SKILL.md`。

**方式一：让 AI 直接读**（任何能联网的 AI）
```
读取 https://github.com/cdw114/product-arena-skills/raw/main/<skill>/SKILL.md
```

**方式二：安装到本地 skills 目录**（Claude Code / Cursor / Codex / DSH 等）
```bash
git clone https://github.com/cdw114/product-arena-skills.git
cp -r product-arena-skills/<skill> ~/.claude/skills/
```

**方式三：只取文本**（AI 不能联网时）
直接打开对应目录的 `SKILL.md`，整段粘贴给 AI。

## 目录约定

每个子目录都包含：

- `SKILL.md` —— Skill 入口，YAML frontmatter + 执行流程 + 输出契约 + 失败处理
- `GITHUB_URL.txt` —— 指回本目录的公开链接
- 各技能按需附带处理脚本、参考说明和空白模板。

## 说明

- 各技能的入口指向相应的运行脚本和配套说明。使用时按当前任务提供材料。
