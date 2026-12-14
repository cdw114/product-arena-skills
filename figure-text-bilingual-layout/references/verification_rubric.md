# 四维验收标准、放大裁切核验与异常处置指南（Verification Rubric）

## 1. 四维逐项检查清单（对应 G04 评分维度）

### 维度 1：文字、数字和符号准确（零容忍）
- [ ] 每个目标标签均通过 **3× 放大局部裁切图**（`crops/label_XX_compare.png`）逐字符核对，未凭缩略全图草率放行。
- [ ] 英文拼写 100% 准确（无漏字母、双写错、形近字母替换）。
- [ ] 中文简体字笔画端正完整（无缺笔、多笔、粘连、错别字、简繁混用）。
- [ ] 数字、小数点、正负号、上下标（`CO₂`, `Ca²⁺`, `m²·g⁻¹`, `10⁻⁶`）、希腊字母（`α, β, γ, Δ, λ, μ, Ω`）、温标与运算符（`°C, ±, ×, ≤, ≥, →, ⇌`）全部准确无缺损。
- [ ] 括号限定语、实验条件、样本量与统计标注（如 `(n = 6, mean ± SD)`, `p < 0.001`, `77 K`, `in vitro`）完整保留，未擅自缩写或删减。

### 维度 2：语言版本严格符合要求
- [ ] 输出图片语言版本与 `label_plan.json` 锁定的 `target_language` 完全一致。
- [ ] 纯英文案例：全图 **0 个汉字/中文标点**（不受中文 `task.md` 干扰）。
- [ ] 纯中文案例：目标中文完整准确，科学符号/化学式/单位/通用缩写规范保留。
- [ ] 双语案例：中英双全，且全图所有双语标签的主次顺序（中上英下 / 英上中下 / 行内括号）严格一致。
- [ ] `/app/output/` 仅交付案例要求的语言版本图片，**不夹带未要求的额外语言版本图稿**。

### 维度 3：文字排版清晰易读
- [ ] 折行位置自然，未拆断单词、数字+单位或化学式，无中文标点违背避头尾，无孤字尾行。
- [ ] 同级兄弟标签字号视觉一致，双语主副字号层级明确（如 100% / 85%），未出现不可读超小字。
- [ ] 文字与相邻曲线、柱体、分子结构、箭头、图框及其他标签之间有清晰安全留白，零重叠、零裁切、零遮挡关键图形。
- [ ] 文本与局部背景对比度充足（浅底深字 / 深底浅字，清晰锐利无明显涂抹污渍）。

### 维度 4：非目标图形与逻辑关系保持原样
- [ ] `image_tools.py diff` 检查：纵横比偏差 `aspect_ratio_delta ≤ 0.02`，无非预期拉伸或裁切。
- [ ] 非目标区域保真度：`outside_roi_changed_pct ≤ 3.5%`、`outside_roi_mae ≤ 6.0`、`outside_roi_luma_corr ≥ 0.96`，且 `diff_heatmap.png` 中非目标区无明显紫红色篡改斑块。
- [ ] 所有曲线走势、数据点、误差条、分子/结构画法、图例配色、坐标刻度、箭头指向与指示关系与原图完全一致。

---

## 2. 视觉核验防自欺协议（Anti-Hallucination Audit）

1. **独立读图后再比对**：检查 `crops/<id>_compare.png` 时，先从图上真实读出 `observed_text` 并写入 `observations.json`，再由 `contract_io.py` 与 `expected_text` 做严格比对——**严禁直接把 `expected_text` 复制进 `observed_text`**。
2. **OCR 仅作辅助**：若容器安装 `tesseract`，可加 `--run-ocr` 作为辅助预读，但 OCR 对上下标、希腊字母及密集科研图易漏读，**必须以 3× 放大图目检为准**。
3. **如实报告不确定性**：若运行环境不支持多模态看图且无 OCR，必须将 `verification_method` 标为 `"unverified_no_vision_or_ocr"` 并如实记录在 `result.json` 的警告字段中，不得伪造 `exact_match: true`。

---

## 3. 异常分流与稳健恢复矩阵

| 检测现象 | 优先处置动作 | 复验要求 |
|---|---|---|
| 1–3 个标签有错字、符号缺失或轻度遮挡 | 在 `observations.json` 写明具体缺陷，运行 `prompt_builder.py --mode repair` 重生下一版 `rev(k+1)` | 重新跑 `crops` + `diff` 并复检全部修复项与邻近项 |
| 目标文字 100% 准确、画布对齐良好，但 `diff_heatmap.png` 显示非目标区有全局色偏/轻度模糊（`NON_TARGET_DRIFT_HIGH`） | 运行 `image_tools.py guard-composite` 用羽化蒙版把目标 ROI 外的非目标像素从原图无损恢复，并在 `provenance.guard_composite_applied` 如实记录 `true` | 必须目检所有 ROI 边缘确认无缝衔接，并重跑 `diff` 确认指标达标 |
| 达到 3–4 轮重试上限后仍残留个别微小瑕疵 | 保留综合质量最高的一版产物交付 `/app/output/`，`status` 如实设为 `"partial"`，在 `label_verification.json` 与 `result.json` 中逐条列出残留瑕疵 | 运行 `verify_delivery.py` 确认无 `HONESTY_CONFLICT` |
| 运行环境中生图模型不可用 / 凭据缺失 / 请求持续失败 | 不伪造图片，写入 `status: "failed"` 及真实错误原因与已完成的 `label_plan` 信息到 `/app/output/result.json` | 满足 Harbor 真实性要求 |
