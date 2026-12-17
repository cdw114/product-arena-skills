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
  - `references/style-and-asset-schema.md` 与 `references/harbor-contract.md`：定义可复用配置 schema、6 种布局引擎参数及 Harbor 运行目录与 `output_contract`（含 `material.json` / `artifacts/*` 与 `additionalProperties: false`）校验规则。
  - `templates/` 与 `examples/minimal_example/`：提供三个最小 JSON 模板，以及仅用于说明接口与调用流程的纯文本合成示意示例（含 `README.md`、`sample_style.json` 与 2 节点水平/竖直草图 SVG，明确声明不冒充正式测试案例结果）。
- **核心脚本分工（均采用 Python 3 标准库为主，不依赖第三方包即可运行）**：
  1. `scripts/common.py`：提供容错 JSON/轻量 YAML 解析、纯标准库 PNG/JPEG/GIF/WEBP 尺寸与头信息读取（可选 Pillow 主色调分析）、SVG XML 与 `<style>` CSS 块解析、累计 2D 仿射变换（CTM：`translate`/`scale`/`matrix`/`rotate`/`skew`）与文本溢框几何估算、色彩归一化与 WCAG 对比度校验、系统字体探测、中英混排自动换行估算、`terms.csv` 幂等词边界及复合术语前后缀重叠去重规范化（如 `qPCR -> RT-qPCR` 不产生 `RT-RT-qPCR`，`状态空间 -> 状态空间对偶（SSD）` 作用在 `状态空间对偶架构` 不产生重复 `对偶`），以及 `apply_plan_patch` 局部计划补丁合并。
  2. `scripts/inspect_case.py`：按文件名优先分类扫描 `/input` 全部文件（覆盖 `case.json`、`material.json`、`task.md`、`environment/resources.yaml` 及 `/input/artifacts/*` 嵌套子目录与工单 JSON），自动识别 `style_spec`（`style.json`）、`asset_map`（`assets_map.json` 及其引用的真实 `.svg`/`.png` 素材）、`terminology`（`terms.csv`）和 `figure_input`，并解析 `output_contract` 策略（含列表型、JSON Schema 型与 `additionalProperties: false` 严格键约束），输出 `/app/work/case_brief.json`。
  3. `scripts/asset_unifier.py`：支持 `--ref` 直接接入扁平 `style.json`（含 `font_sizes.body` 精确档位锁）或参考 SVG/PNG，严格桥接并锁定 `font_family`、`font_sizes`、`stroke_width`、`corner_radius` 与 `strict_palette`；`register-assets` 原生兼容顶层及逐资产内嵌 `stage`/`required_counts` 的字典式 `assets_map.json` 与列表式 `asset_spec.json`，并在声明素材文件缺失时显式报错拒绝静默占位，对 SVG 素材统一内部线宽与严格调色板重着色；`inherit-config` 支持可选 `--mapping` 并不可变继承锁定规则。
  4. `scripts/image_gen_client.py`：从 `environment/resources.yaml` 或环境变量发现生图后端（支持 OpenAI 兼容 `/images/generations` 与 multipart `/images/edits`、多模态 `/chat/completions`、Gemini REST 及本地 CLI），按锁定的 `style_config.json` 与 `asset_mapping.json` 编译确定性提示词（支持 `asset_icon`、`hybrid_panel`、`figure` 三种模式），并如实写入 `/app/work/image_gen_ledger.json`。
  5. `scripts/render_series.py`：提供三类渲染命令——一键批量就地统一 `unify-series`（剥离并内联 `<style>` CSS、统一填充/描边/渐变 `<stop stop-color>`/线宽/圆角/字号锁档与单字体、按 `stage_to_asset` 与 `required_counts` 注入重着色 `<symbol>/<use>` 真实素材、应用 `terms.csv` 规范化、在累计 CTM 下对超长展开术语自动多行 `<tspan>` 居中换行并避让顶部图标防溢框、自动导出 `series_plan.json` 与 `render_manifest.json`）、单图就地统一 `restyle-svg`，以及结构化新建/增量组合引擎 `compose`（支持 6 种科研布局及 `vertical_pipeline`/`top_to_bottom` 别名，并支持 `< 1.5 KB` `--plan-patch` 局部修改单图或单节点文本以规避 16,384 Token 输出截断）；内置 7 级 SVG→PNG 光栅化回退链（`rsvg-convert`、`cairosvg`、`resvg`、`inkscape`、ImageMagick、`pycairo` 及无头浏览器 `chromium`/`google-chrome`/`msedge`）。
  6. `scripts/audit_series.py`：逐图及跨系列定量审计——素材映射与 `required_counts` 精确匹配、`<use>` 符号完整性、节点数与累计 CTM 下布局方向保持、科学文本保留与 `--terms` 术语别名零残留校验、严格色板与渐变 `<stop>` 零杂色、单字体与字号锁档零越档、防重叠/防越界/防文本溢框硬拦截、PNG 预览有效性，以及基于已保存配置的增量复用干跑（dry-run），同样支持 `--plan-patch`。
  7. `scripts/finalize_result.py` 与 `scripts/package_check.py`：前者同步配置文件到输出目录、自动投影官方标准根字段别名（`editable_source`、`export_artifact`、`content_map`、`compliance_checks`、`exceptions`、`primary_result`、`change_records` 等，合法空列表 `[]` 校验通过）、在显式声明 `additionalProperties: false` 时严格裁剪并拦截多余顶层键，并在 `result.json` 中显式区分 `missing_materials`、`cannot_determine`、`execution_failures` 三类限制说明；后者作为 Skill 包提交前自检工具，检查文件类型白名单、文件数与体积上限、凭据泄露和语法完整性。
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

  8. **基于 Wenyon 公开清单（`paper2arm-task-challenge-c6011c12-86d907f2@1`）的跨模型盲测与多轮专项回归验证**：
     - **官方 4 案（`01-01`..`01-04`）**：覆盖双图统一、三图扩增、`assets_map.json` + 真实 SVG 素材精确计数（`2/1/1` 与 `1/1/1`）及 `terms.csv` 幂等规范化，双 Python 环境（`venv` 3.14.6 + 纯标准库 `Python 3.14.6`）均全部 `audit_series` 0 错误、`finalize_result --validate-only` 通过。
     - **对抗几何与配色回归（Round 2）**：验证累计 2D CTM 变换（`translate`/`scale`/`matrix`）方向与碰撞检测、渐变 `<stop stop-color>` 统一与杂色拦截、`font_sizes.body` 严格锁档及 `vertical_pipeline`/`top_to_bottom` 布局别名全部通过。
     - **长术语容器自适应换行与复合术语去重回归（Round 3，AlphaGeometry + SSD 3 图盲测与独立只读复测）**：短别名展开为长规范名（如 `DD+AR`、`GELU`）时自动在 `<rect>`/`<ellipse>`/`<polygon>` 容器内居中 `<tspan>` 换行并避开顶部 `<use>` 图标，3/3 图零溢框、零越档字号、PNG 目视复核无重叠；复合术语 `状态空间 -> 状态空间对偶（SSD）` 作用在 `状态空间对偶架构` 时无重复后缀；负对照未折行溢框 SVG 被 `audit_series.py` 精准拦截（`RC=1`）。
     - **Wenyon 契约接口加固、`--plan-patch` 局部补丁与 `examples/minimal_example/` 独立验证**：验证列表型 `output_contract`（含合法空列表 `exceptions: []`）、`additionalProperties: false` 严格裁剪与负对照拦截、`/input/material.json` 与 `/input/artifacts/*` 递归扫描、`result.json` 三分法限制说明（`missing_materials` / `cannot_determine` / `execution_failures`）、`compose --plan-patch` 单节点/单图增量修改以及 `examples/minimal_example/` 端到端独立跑通，在双 Python 环境下 100% 通过。

- **当前已知限制与未覆盖验证（如实说明）**：
  - 本题 Wenyon 公开数据集 `paper2arm-task-challenge-c6011c12-86d907f2@1` 包含 4 个用例的 `input_manifest.json` 结构清单，具体测评图稿内容在正式 Harbor 评测容器内提供；上述 4 类盲测基于公开清单精确复刻的合成测试集完成，同时辅以早先 5 组独立场景验证。
  - 在完全没有任何外部 SVG 光栅化工具（无 `rsvg-convert` / `cairosvg` / `resvg` / `inkscape` / `pycairo` / headless browser）的极简纯标准库环境中，本 Skill 可完整生成可编辑 SVG、可复用配置、审计报告和 `result.json`，并在 `render_manifest.json` 与 `result.json["limitations"]` 中如实报告 PNG 光栅化限制。
  - `pycairo` 回退渲染器仅覆盖常用基础 SVG 图元与 `<symbol>/<use>` 图标，对于包含复杂滤镜（`<filter>`）、渐变或高级 CSS 的任意外部 SVG，优先依赖容器中的 `rsvg-convert` / `cairosvg` / `resvg` / `inkscape` 或无头浏览器获得完整渲染保真度。
  - 当测试案例要求生图模型直接端到端生成包含大量密集文字的整张位图时，图像中文字拼写和精确数量仍受底层生图模型自身能力限制，需通过 Skill 规定的参考图条件化、混合矢量文字叠加（`hybrid_panel` + SVG）与视觉复核重试机制缓解。
