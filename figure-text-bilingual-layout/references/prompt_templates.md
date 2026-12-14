# 生图模型调用与提示词工程指南（Image-Edit Prompting Templates）

> **运行原则**：先读取 `environment/resources.yaml` 确认当前 Harbor 容器实际提供的生图/图像编辑工具、模型名称、调用接口（CLI、Python SDK、HTTP API 或 Harness 内置工具）及参数格式；**始终以原图作为参考输入（Image-to-Image / Image-Edit 模式）**，并保持原图纵横比与清晰度。

---

## 1. 标准调用策略选择

| 案例特征 | 推荐策略 | 说明 |
|---|---|---|
| 待改标签 ≤ 8 处，空间宽松 | **单轮全图精准编辑（Single-Pass Edit）** | 运行 `prompt_builder.py --mode edit` 编译完整指令，一次性传入原图与提示词生成 `rev1`。 |
| 待改标签 > 8 处，或密集双语改造（`multi_pass_recommended: true`） | **分区域两阶段编辑（Staged Subset Edit）** | 用 `prompt_builder.py --subset L01,L02,L03,L04` 先改上半区/左侧面板，验收通过后再以 `rev1` 为底图改剩余标签，避免模型注意力分散导致漏改或串位。 |
| 局部出现 1–3 处错字/符号失真/轻度重叠 | **定向缺陷修复（Surgical Repair Pass）** | 在 `observations.json` 中如实记录每处已通过与未通过标签，运行 `prompt_builder.py --mode repair --observations rev1/observations.json`，锁定已通过标签不改动，仅修复失败项。 |
| 运行时生图模型支持显式 Mask 输入 | **带局部 Mask 的精修编辑** | 以 `label_plan.json` 中的 `bbox_1000` 加安全边距生成白底编辑区/黑底锁定区 mask，从机制上保证非目标区域零漂移。 |

---

## 2. 写好生图提示词的 5 条关键纪律

1. **先锁画布，再列修改**：提示词首段必须明确锁死原图纵横比、背景色、所有曲线/分子结构/图标/配色/箭头/图例/非目标文字，禁止重绘风格。
2. **用空间坐标 + 视觉锚点双重定位**：除自然语言位置（如“Panel b 右上角蓝色箭头旁”）外，附带由 `image_tools.py grid` 读出的归一化 `[x1, y1, x2, y2]`（0–1000 网格）坐标，防止模型找错或互换相似标签。
3. **逐行明写折行与双语顺序**：不要只说“做成中英双语并换行”，而要直接给出 `Line 1: "..."`、`Line 2: "..."` 的确定文本。
4. **难字与科学符号单点强调（Character Spotlight）**：对 `μ`、`°C`、`±`、`→`、`⇌`、`CO₂`、`Ca²⁺`、`m²·g⁻¹` 以及易粘连的复杂汉字（如 `磷酸化`、`催化剂`、`荧光`、`微米`、`吸附`），在对应标签下显式点名，显著降低生图模型的字符幻觉率。
5. **明确反面禁令**：显式写出禁止翻译锁定语言（如英文图禁出汉字）、禁止删减括号限定语、禁止遮挡曲线与箭头、禁止改变未列入清单的任何元素。

---

## 3. 常见失败模式的定向修复提示模板

### 场景 A：科学符号或上下标失真（如 `μm` 画成 `um`，`m²·g⁻¹` 丢上标）
在 `observations.json` 的 `notes` 中写入具体视觉纠偏：
> `Rendered 'um' instead of 'μm'; redraw the lowercase Greek letter mu 'μ' with its distinct descending left stroke and clean spacing '10 μm', keeping font size and dark gray color identical.`

### 场景 B：汉字缺笔少画 / 笔画粘连（“鬼画符”）
> `Chinese characters in [L03] ('光催化降解效率') had distorted strokes; re-render each simplified Chinese character cleanly in crisp Noto Sans CJK / Source Han Sans regular weight at slightly higher sharpness on clean white background, zero stroke artifacts.`

### 场景 C：长标签 / 双语标签压到曲线或箭头
> `[L05] overlapped the red curve on the right; shift the 2-line bilingual text block slightly upward-left into the open white area above the curve, reduce secondary English line size to ~85% of primary Chinese line, and preserve the thin black pointer line ending on the exact original node.`

### 场景 D：中文提示词误触发英文图被汉化
> `LANGUAGE LOCK VIOLATION: [L02] was translated into Chinese. Restore strictly to English-only exact text "Specific surface area (BET, N₂ at 77 K)" with ZERO Chinese characters anywhere in the image.`

---

## 4. 调用参数建议（按模型实际支持字段适配）
- **纵横比 / 分辨率**：严格匹配原图（例如原图 `1600×1000` 则传 `16:10` 或原尺寸，避免默认 `1:1` 裁切/拉伸导致整图变形）。
- **输出格式**：优先无损 `PNG`（或严格按 `case.json` 指定扩展名），减少文字边缘 JPEG 振铃伪影。
- **预算控制**：单案例参考预算为 64 次模型请求 / 900 秒；建议生图轮次控制在 **1–4 轮**（第 1 轮全量编辑 + 最多 2–3 轮定向修复），预留充足时间给裁切放大核验、差异分析与最终交付校验。
