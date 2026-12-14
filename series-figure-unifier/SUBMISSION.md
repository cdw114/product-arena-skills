# SUBMISSION — series-figure-unifier（科研绘图｜G01 系列图的素材与风格统一）

## 好任务

本 Skill 面向「科研绘图｜G01 系列图的素材与风格统一」中的多图协同出图与增量维护场景，聚焦以下典型需求与任务边界：

- **适用对象与场景**：论文或研究汇报中包含多张关联科研示意图/流程图/机理图/系统架构图（例如实验合成流程、原位表征步骤、催化反应循环、主动学习分支工作流等），需要跨多张图复用同一套科学对象素材，统一画法、图标、配色、线宽、箭头与字体，并在后续新增或替换单张图时继续沿用已确认规则。
- **典型输入与期望产出**：
  - 输入：`/input/case.json`、`/input/task.md`、`environment/resources.yaml`，以及给定的参考样式图（SVG/PNG）、可用素材（SVG/PNG 图标或元件）、待统一的原图稿或结构说明，或在增补/替换场景下已有的锁定配置文件。
  - 产出：实际生成且风格统一的系列图稿（可编辑 SVG 及按需光栅化的 PNG 预览图，或由生图模型生成的统一风格图稿/混合嵌入图）、可继续复用的结构化配置（`config/style_config.json` 与 `config/asset_mapping.json`），以及满足 `output_contract` 全部必填字段的 `/app/output/result.json`。
- **为什么值得做**：在真实科研写作与组会汇报中，纯文本提示词直接调用生图模型制作系列图，最常见的失败模式是“各图配色与线宽漂移、同类对象图标前后不一致、节点数/方向被意外改动、科学标签和化学式/单位被生图模型拼错或截断、新增一张图时无法稳定复现旧样式”。将视觉样式与素材映射显式抽离为可锁定的机器可读配置，再结合确定性矢量排版、受控生图提示词编译和自动化一致性审计，能够直接解决系列科研绘图的一致性与可维护性痛点。
- **明确不处理的情况**：
  - 不自行编造或推演新的科学结论、实验数据或未给出的机理步骤；所有科学内容、对象语义与保留项必须来自输入材料。
  - 不替代定量统计数据绘图软件（如复杂多轴误差棒散点图、热力图或三维体积渲染）去重新拟合原始实验数据。
  - 当运行环境未配置任何生图模型接口且未提供参考/素材文件时，不伪造生图调用记录，而是如实记录运行限制。

## 好作品

本 Skill 采用“精简入口指令 + 零第三方依赖 Python 确定性工具链 + 显式参考规范”的分层架构，便于官方 DeepSeek Harness 在有限步数与上下文预算（64 次请求 / 900 秒）内稳定执行：

- **入口与文档分工**：
  - `SKILL.md`：包含有效 `name` 与 `description` YAML frontmatter 的主入口，定义 6 步端到端执行流（盘点输入与环境 → 锁定样式与素材映射 → 按需调用生图模型 → 渲染统一系列图 → 自动化一致性审计 → 契约投影与校验）。
  - `references/workflow-and-rules.md`：给出三类模式决策树（模式 A 矢量优先统一 SVG+PNG、模式 B 生图模型锚定/混合模式、模式 C 增量增补与替换的不可变继承）及四条硬约束。
  - `references/image-model-protocol.md`：规范生图模型发现顺序（优先 Harness 原生生图工具，其次 `environment/resources.yaml` 与环境变量）、风格锁定提示词编译、多参考图输入与五项视觉质量门禁。
  - `references/style-and-asset-schema.md` 与 `references/harbor-contract.md`：定义可复用配置 schema、6 种布局引擎参数及 Harbor 运行目录与 `output_contract` 校验规则。
  - `templates/`：提供 `style_config.template.json`、`asset_mapping.template.json`、`series_plan.template.json` 三个最小可用模板。
- **核心脚本分工（均采用 Python 3 标准库为主，不依赖第三方包即可运行）**：
  1. `scripts/common.py`：提供容错 JSON/轻量 YAML 解析、纯标准库 PNG/JPEG/GIF/WEBP 尺寸与头信息读取（可选 Pillow 主色调分析）、SVG XML 结构解析、色彩归一化与 WCAG 对比度校验、系统 CJK+Latin 字体探测及中英混排自动换行估算。
  2. `scripts/inspect_case.py`：扫描 `/input` 全部文件与 `case.json`、`task.md`、`environment/resources.yaml`，输出 `/app/work/case_brief.json`，汇总输入角色、可用生图后端、SVG 光栅化工具及 `output_contract` 字段定义。
  3. `scripts/asset_unifier.py`：从参考图提取锁定色板（自动过滤深灰正文色与近白底色，提取有效品牌色）、字体与线宽并生成 `style_config.json`；将输入 SVG 素材做内部 ID 冲突隔离和角色色重映射，将 PNG/JPEG 素材安全内联为自包含 `<symbol><image>`，构建 `asset_mapping.json`；提供 `inherit-config` 子命令，在新增/替换图稿时强制校验已锁定规则零漂移，若误覆盖既有 `stage_to_asset` 映射则主动报错拦截。
  4. `scripts/image_gen_client.py`：从 `environment/resources.yaml` 或环境变量发现生图后端（支持 OpenAI 兼容 `/images/generations` 与 multipart `/images/edits`、多模态 `/chat/completions`、Gemini REST 及本地 CLI），按锁定的 `style_config.json` 与 `asset_mapping.json` 编译确定性提示词（支持 `asset_icon`、`hybrid_panel`、`figure` 三种模式），并如实写入 `/app/work/image_gen_ledger.json`。
  5. `scripts/render_series.py`：提供两类生成路径——结构化组合引擎 `compose`（支持 `horizontal`、`vertical`、`grid`、`cyclic`、`branching`、`custom_coords` 六种科研布局，精确放置每个节点指定的素材数量 `count` 并标记 `data-asset-id` / `data-instance`，自动加宽带标签边间距、外绕反馈弧线避免跨卡片遮挡，图例项使用独立 `data-legend-asset` 避免污染计数）与原地重绘引擎 `restyle-svg`（保留原 SVG 几何与文字，统一色板/字体/线宽并替换标记素材槽）；内置多后端 SVG→PNG 预览光栅化器（依次尝试 `rsvg-convert`、`cairosvg`、`resvg`、`inkscape`、ImageMagick 及 `pycairo` 回退，并规避 Windows `System32/convert.exe` 误判）。
  6. `scripts/audit_series.py`：逐图及跨系列定量审计 7 类指标——素材映射与数量精确匹配、节点数与布局方向保持、原始科学文本与保留项逐字留存、跨图字体与色板一致性、节点包围盒防重叠与 `viewBox` 越界检查、PNG 预览有效性，以及基于已保存配置动态生成增补图稿的复用干跑（dry-run）。
  7. `scripts/finalize_result.py` 与 `scripts/package_check.py`：前者同步配置文件到输出目录、自动投影并校验 `/app/output/result.json` 与 `output_contract`；后者作为 Skill 包提交前自检工具，检查文件类型白名单、文件数与体积上限、凭据泄露和语法完整性。
- **如何复用到新案例**：在新案例上只需按 `SKILL.md` 顺序运行 `inspect_case.py` → `asset_unifier.py` →（按需）`image_gen_client.py` → `render_series.py` → `audit_series.py` → `finalize_result.py`；在已有系列上新增或替换图稿时，通过 `asset_unifier.py inherit-config` 直接继承已确认的 `style_config.json` 与 `asset_mapping.json`，即可保证视觉规则与素材对应关系跨图一致。

## 好效果

我们在本地构建了独立于提交包的 5 场景端到端验证套件（位于提交包外的自备测试目录），分别在 **Windows 纯 Python 3.14.6 标准库环境**（零第三方图形依赖）和 **WSL Ubuntu-24.04 Python 3.11.15（含 `pycairo 1.29.1` + `Pillow 12.3.0`）环境** 中执行了完整实测，并人工目视复核了全部渲染出的 PNG 预览图。

- **实际完成的 5 项验证与结果**：
  1. **场景 1（多图系列统一：横排 + 竖排 + 循环 3 图、多数量素材与 `output_contract` 校验）**：使用带 3 种参考主色（`#1D4E89` / `#00A896` / `#E76F51`）的参考 SVG 与 4 个原始配色杂乱的 SVG 素材，自动提取锁定配置并统一生成 3 张图（含 Step 1 精确渲染 3 个纳米颗粒素材及 `Pt/CeO2 (1.5 wt%)`、`350 °C, 2 h` 等保留项）。两套环境下 `audit_series.py` 均通过（3/3 图通过，0 错误），WSL 下全部 3 张 PNG 预览成功光栅化并通过非空白与背景一致性检查，`finalize_result.py --validate-only` 校验通过（含 `--patch-result` 补充的自定义契约字段）。
  2. **场景 2（增量新增与不可变继承：分支 DAG 图与锁定冲突拦截）**：直接继承场景 1 导出的 `style_config.json` 和 `asset_mapping.json`；首先验证故意篡改已锁定 `reaction` 阶段素材映射时 `inherit-config` 正确报错拒绝，随后合法扩展 1 个新对象素材并生成 5 节点分支反馈 DAG 图（`fig4_added_branching.svg/.png`），验证色板、字体、线宽与旧系列完全一致，审计通过。
  3. **场景 3（现有杂乱 SVG 原地统一样式 + 位图 PNG 素材内联嵌入）**：对混用 `Comic Sans MS` / `Times New Roman`、高饱和杂色和待替换占位组的草图 SVG 执行 `restyle-svg`，实测原有科学文本（`HeLa Passage 8`、`37 °C, 5% CO2`）100% 逐字保留，字体统一为单一锁定字体栈，杂色全部映射到锁定色板，PNG 素材以 base64 `<symbol><image>` 正确内联。
  4. **场景 4（生图模型发现、风格锁定提示词编译与本地模拟 `/images/edits` 联调）**：搭建本地临时 HTTP 服务端模拟 `environment/resources.yaml` 声明的 OpenAI 兼容生图接口，实测 `discover` 正确识别后端且不泄露密钥，`build-prompt` 编译出包含锁定十六进制色板、精确节点数与保留文本的提示词，`generate` 成功通过 multipart `/images/edits` 提交参考图并保存返回 PNG，同时在 `image_gen_ledger.json` 如实记录调用元数据。
  5. **场景 5（负向缺陷回归测试）**：向审计与契约校验脚本分别注入 4 类人为缺陷——素材数量偏差（3 vs 2）、缺失保留科学项、节点数偏差（4 vs 5）及 `result.json` 缺失必填契约字段，4 类缺陷均被 `audit_series.py` 和 `finalize_result.py --validate-only` 准确检出并返回非零退出码。
  6. **目视复核与迭代修复**：首次渲染 PNG 目视检查发现 4 处实际问题——`is_neutral_color` 将深灰正文色 `#1E293B` 误选为主色、Windows `System32/convert.exe` 被误识别为 ImageMagick、`pycairo` 回退渲染 `circle`/`line` 前未重置路径导致放大镜图标出现多余斜线、以及分支图反馈弧线穿过下层卡片与循环图间距偏紧；均已修复并重新运行全套验证与 PNG 目视复核确认消除。
  7. **提交包合规自检**：运行 `package_check.py` 验证本 Skill 包仅包含合法 UTF-8 文本文件，无任何 `.png`/`.pdf`/二进制文件或凭据泄露，文件数与体积均远低于 Harbor 上限。

- **当前已知限制与未覆盖验证（如实说明）**：
  - 本次本地开发时因本机尚未执行 `bohr auth login`，未能通过 Wenyon 拉取本题公开数据集 `paper2arm-task-challenge-c6011c12-86d907f2@1`（含 `case-0101-input` 至 `case-0104-input`），因此尚未在平台公开样例数据上实跑，上述验证均基于自建的 5 组合成样例完成。
  - 在完全没有任何外部 SVG 光栅化工具（无 `rsvg-convert` / `cairosvg` / `resvg` / `inkscape` / `pycairo`）的极简纯标准库环境中，本 Skill 可完整生成可编辑 SVG、可复用配置、审计报告和 `result.json`，但无法凭空生成 PNG 预览（会在 `render_manifest.json` 和 `result.json["limitations"]` 中如实报告失败原因）。
  - `pycairo` 回退渲染器仅覆盖常用基础 SVG 图元与 `<symbol>/<use>` 图标，对于包含复杂滤镜（`<filter>`）、渐变或高级 CSS 的任意外部 SVG，优先依赖容器中的 `rsvg-convert` / `cairosvg` / `resvg` / `inkscape` 获得完整渲染保真度。
  - 当测试案例要求生图模型直接端到端生成包含大量密集文字的整张位图时，图像中文字拼写和精确数量仍受底层生图模型自身能力限制，需通过 Skill 规定的参考图条件化、混合矢量文字叠加（`hybrid_panel` + SVG）与视觉复核重试机制缓解。
