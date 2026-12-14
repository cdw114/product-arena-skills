# 科研绘图：文字修正与中英双语排版 · figure-text-bilingual-layout 1.0

## 好任务

科研论文与学术汇报配图进入投稿、返修或跨语种汇报阶段时，最常见且最容易引发返工的问题之一，是图片中既有文字标签的拼写错误（如 `Flourescence`）、科学符号或上下标退化（如 `10 um`、`25 oC`、`Fe3O4`、`mg/ml-1`），以及将短标签扩展为长标签或改排为中英双语版本后出现的文字重叠、遮挡曲线/箭头和字号失衡。直接让通用生图模型“把文字改对并改成双语”，往往会出现四类典型翻车：重绘或篡改原有曲线与指示关系、丢失科学限定语或把化学式/单位折断、汉字笔画畸形，以及因为任务提示词使用中文而擅自把要求保持英文的图稿汉化。

本 Skill（`figure-text-bilingual-layout`）精准面向「G04｜文字修正与中英双语排版」这一可复核、高频的科研绘图子任务：
- **适用对象与场景**：已有科研插图（曲线图、示意图、机理图、多面板复合图等），需依据给定准确替换文本、已确认中英对照表及字体要求，完成单语错字/符号/单位修正、短标签扩长重排或中英双语排版。
- **典型输入与期望产出**：输入为 `/input/case.json`、`task.md`、原图及目标标签替换/对照说明（运行环境生图工具见 `environment/resources.yaml`）；期望产出为严格对应案例要求语言版本的实际更新图稿（不附带未要求的额外语言版本）、逐标签核对报告（`label_verification.json` 与 `label_verification.md`）以及符合 `output_contract` 的 `/app/output/result.json`。
- **明确不处理的情况**：不自行决定或捏造专业术语翻译、不为了缩短文本而删减括号条件或科学限定语、不替代原始数据重新拟合绘图，也不脱离原图重做全新艺术风格插画。

## 好作品

本 Skill 以 [SKILL.md](SKILL.md) 为统一入口，将“读契约 → 核标签与排版 → 空间锚定与提示词编译 → 调用生图模型 → 放大裁切与像素保真核验 → 契约组装”拆解为清晰分工的模块化组件：

- **入口与领域规范**：
  - `SKILL.md`：提供 Harbor / DeepSeek Harness 可直接按阶段执行的 5 步标准作业流、5 条硬边界铁律（原文给定优先、语言版本硬锁定、非目标图形锁死、必须实际调用生图模型、先实读再放行）以及最小 JSON 契约模板。
  - `references/typography_rules.md`：沉淀科学符号与复合 SI 单位核对表、语言版本锁定矩阵、不可拆分科学单元与中文避头尾折行规则、双语主副字号比例与防遮挡策略。
  - `references/prompt_templates.md`：覆盖单轮精准编辑、高密度分区两阶段编辑、定向缺陷修复及生图参数适配模板。
  - `references/verification_rubric.md`：给出四维验收清单、防自欺目检协议及异常分流恢复矩阵。
- **确定性辅助脚本（`scripts/`，不调用大模型、无需联网、Python 3.9+ 标准库可运行）**：
  - `scripts/env_discover.py`（Stage 0）：解析 `/input/case.json`、`task.md`、`environment/resources.yaml`（仅检查环境变量是否已设，不读取或输出任何凭据值）、原图元数据（纯标准库解析 PNG/JPEG/WEBP/SVG 尺寸，装有 Pillow 时自动增强）、系统字体匹配（`fc-match`）及可用工具清单，输出 `case_manifest.json` 并写入诚实的初始状态 `result.json`。
  - `scripts/label_planner.py`（Stage 1）：对每条目标标签执行语言硬锁定检查（阻断英文锁定图混入汉字、阻断双语顺序不一致）、科学限定语与逐字保真检查、复合 SI 单位与化学式原子化保护、CJK 感知视觉宽比（`expansion_ratio`）与均衡折行计算，以及邻近 `bbox_1000` 碰撞风险预警，输出 `label_plan.json`。
  - `scripts/image_tools.py`（Stage 1 & 3）：纯标准库支持 `inspect`；若容器装有 Pillow 则解锁 `grid`（0–1000 归一化坐标网格参考图，辅助精准定位）、`crops`（逐标签 3× 放大前后对比条与拼图总览，可选调用 `tesseract` 辅助预读）、`diff`（区分目标 ROI 内外的 MAE、变化像素占比与亮度相关性，输出紫红/青色差异热图捕获非目标图形篡改），以及可选的 `guard-composite`（仅当生图结果文字已完全正确但非目标区出现全局色偏/模糊时，用羽化蒙版恢复 ROI 外原图非目标像素并强制要求复验）。
  - `scripts/prompt_builder.py`（Stage 2 & 3）：将 `label_plan.json` 编译为画布锁定、带坐标锚点与难字/科学符号单点强调（Character Spotlight）的精准生图提示词；在 `--mode repair` 修复轮次中自动锁定已通过标签、仅聚焦失败项及其具体视觉缺陷，并支持 `--subset` 分批编辑。
  - `scripts/contract_io.py` 与 `scripts/verify_delivery.py`（Stage 4）：通用解析 Harbor `output_contract`（支持列表、字典与 JSON Schema 形式），拒绝把 `expected_text` 直接复制为 `observed_text`，生成 `label_verification.json`/`.md` 与 `/app/output/result.json`，并最终核查字段完整度、产物可读性、纵横比漂移、未要求的多余语言图稿、状态诚实一致性（`HONESTY_CONFLICT`）及凭据泄露。
- **跨案例复用方式**：新案例只需替换 `/input/case.json`、`task.md` 与原图，依次执行 Stage 0–4 命令即可自动适配任意语种锁定、不同 `output_contract` 字段结构以及 `environment/resources.yaml` 中声明的不同生图模型。

## 好效果

我们在本地构建了包含 4 组覆盖典型与对抗场景的合成科研图测试集（分别在无第三方库的 Windows Python 3.14.6 纯标准库环境，以及装有 Pillow 的 WSL Ubuntu 24.04 Python 3.11.15 环境中执行端到端脚本与像素验证）：

1. **场景 1（中文提示词 + 英文锁定 + 错字/符号/单位修正）**：验证 `env_discover.py` 正确识别 `target_language=en` 而未被中文 `task.md` 误导；故意在英文锁定配置中填入中文标签时，`label_planner.py` 以退出码 `2` 阻断并报 `LANGUAGE_LOCK_VIOLATION`；合法编辑运行后，`image_tools.py diff` 实测非目标区域 `outside_roi_changed_pct = 0.0%`、`outside_roi_luma_corr = 1.0`，`verify_delivery.py --strict` 零错误零警告通过。
2. **场景 2（短标签改长标签 + 中英双语堆叠 + 定向修复循环）**：`label_planner.py` 准确计算出 4.17× 与 7.77× 的 CJK 感知视觉扩张比，并在换行中完整保留了 `77 K`、`3.8 nm`、`125 m²·g⁻¹` 等原子科学单元与括号限定语；模拟第 1 轮 `L02` 丢失上标 `m2g-1` 后，`prompt_builder.py --mode repair` 成功生成锁定已通过项 `[L01] KEEP UNCHANGED`、仅修复 `[L02]` 缺陷的精准修复指令，第 2 轮复验全部通过。
3. **场景 3（非目标图形篡改检测 + 羽化蒙版恢复）**：在目标标题修改同时故意篡改原图蓝曲线走向并叠加红色干扰块，`image_tools.py diff` 立即检出 `NON_TARGET_DRIFT_HIGH`（`outside_roi_changed_pct = 12.234%`、`outside_roi_luma_corr = 0.53338`），并在差异热图中清晰高亮非目标篡改区；运行 `guard-composite` 羽化恢复后，非目标区回归 `outside_roi_changed_pct = 0.0%`、`outside_roi_luma_corr = 1.0`。
4. **场景 4（对抗交付与安全防线）**：验证 `verify_delivery.py` 成功捕获 `HONESTY_CONFLICT`（标签实测未通过却强行声明 `status=completed`）和英文锁定输出目录中夹带的未要求文件 `fig_zh.png`；验证 `contract_io.py` 拦截含模拟密钥模式的字段写入。
5. **实测中发现并修复的真实缺陷**：
   - 修复了 `env_discover.py` 中 `importlib.util.find_spec("google.genai")` 在父包缺失时抛出 `ModuleNotFoundError` 的问题；
   - 修复了 `label_planner.py` 中 Unicode 上标范围遗漏 Latin-1 区 `¹²³`（U+00B9/B2/B3）以及单位正则未按长度降序导致 `50 mg·mL⁻¹` 被提前截断的问题；
   - 在目检 3× 放大裁切图 `crops_sheet.png` 时直接发现测试用 CJK 字体缺失下标字形产生豆腐块的问题，印证了 3× 局部放大核验的必要性，同时增大了裁切条顶部提示字号提升可读性；
   - 优化了 `prompt_builder.py` 中多行标签在修复说明中的单行折叠展示格式。

**当前验证边界与已知限制**：
- 本地环境尚未完成 `bohr` 登录态配置，因此未能拉取组织方 Wenyon 公开样例（`case-G04R01`–`G04R04`）与真实 `environment/resources.yaml`，也未在本地直连平台实际生图模型执行真实多模态生图推理；上述结果仅验证本 Skill 的逻辑契约、排版规划、提示词编译、像素保真检测及交付校验链路，不包含任何官方基线分数。
- 若生图模型在复杂非均匀纹理背景（如显微照片/热力图）上发生大面积几何位移，`guard-composite` 可能在 ROI 边界留下接缝，此时必须回到生图模型定向重绘而非依赖蒙版覆盖；若运行环境既无多模态视觉读图又无 OCR，脚本将诚实标记未目检状态而不会伪造通过。
